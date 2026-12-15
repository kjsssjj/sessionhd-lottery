#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backup_drill.py — 备份/恢复演练判据（矩阵 F3）。

能力 / 判据 / 反例
-------------------
能力：在临时根上完整走一遍 `docs/DEPLOY.md` §6 的「备份 → 灾难 → 恢复」SOP，
      证明恢复的是**业务状态**（关系数据 + stash 配置），而不是「文件复制成功」。

判据（BACKUP-DRILL：5 项，任一失败退 1；克隆/首次起服务失败退 2）
  B1 灾前状态可写可读：临时根起服务 → 密文签到一行（nickname 逐字相等）
     + PUT 配置唯一标记 → GET 回读标记一致（证明灾前确实有状态可丢）。
  B2 备份可制作：按 §6 口径 —— sqlite 在线备份（.backup 同机制）
     + `data/*.json` 打包（cookie 天然不在内）；产物非空、成员数 == 备份时 json 数。
  B3 全量恢复等价：删掉 `state.db` + 顶层 `data/*.json`（模拟灾难，**参考数据目录
     `data/api|dicts|real/...` 属交付包不属状态，保留**）→ 恢复 db + stash →
     重启服务 → 签到行还在 · 配置标记还在 · 七端点 200。
  B4 恢复后可写：再密文签到一行 → 新行落库且 nickname 逐字相等（不是只读壳）。
  B5 db-only 反例腿：同一灾难只恢复 db → 配置标记**必须消失**。
     若「只恢复 db」也能通过 B3 的配置断言，说明 B3 判据是假的 → B5 红。

反例（两态自证）：
  · 负例构造（2026-12-08 实测）：把 B5 的 db-only 腿临时改成「连 stash
    一起还原」→ B5 红、4/5 退 1；TEMP 行还原后 5/5 退 0 —— 同一脚本两态。
  · 同一观测证明「备份漏 `data/*.json`」会红：B5 只恢复 db 时标记=None，
    而 B3 要求标记逐字相等 —— 缺 stash 的恢复过不了 B3。

分层（硬约束 9）：查的是**状态层**（备份产物能否把业务状态原样带回来）。
    服务能否起/能否送达属于 F1/A6 的层，本检查不代劳；数据保护口径
    （`data/` 含真实参与者）由「临时根 + 状态拷贝」保证：演练全程不写原 `data/`。

边界：备份演练不验证「备份文件异地保存/加密」这类操作制度问题，
    那属部署运维规程（`docs/DEPLOY.md` §6 已写明），不是代码判据。

用法：
    python3 capability/backup_drill.py     # 退 0=5/5 1=有失败 2=环境不可用
    python3 scripts/verify_backup.py       # 薄壳入口（同义）
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 复用 deploy_smoke 已验证的临时根/起服务/就绪等待/密文编解码原语。
from capability.deploy_smoke import (               # noqa: E402
    _clone_root, _codec, _free_port, _get, _signin, _wait_http,
)

PY = sys.executable
ENDS = ("/", "/admin/", "/client/", "/clientapp/", "/webapps/", "/screen/", "/m/setup")
SIGNIN_PATH = "/m/activity/setup/signin"


# ---------------------------------------------------------------------------
# 临时服务生命周期
# ---------------------------------------------------------------------------

def _start(tmp: str, port: int):
    """起临时服务并等应用就绪。返回 (proc, base, log) 或 (None, base, log)。"""
    log_path = os.path.join(tmp, "server-%d.log" % port)
    log = open(log_path, "wb")
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    env.update(HOST="127.0.0.1", SESSIONHD_PORT=str(port),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([PY, "-u", "server/run.py"], cwd=tmp, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    if not _wait_http(base, "/m/setup", 60):
        _stop(proc, log)
        return None, base, log
    return proc, base, log


def _stop(proc, log):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    if not log.closed:
        log.close()


def _stage_data(tmp: str) -> str:
    """把本仓库 data/ 铺进临时根：顶层状态文件真拷贝，子目录硬链接（只读使用）。

    顶层（state.db + *.json）是运行时会写的状态，必须独立拷贝；
    子目录（api/ dicts/ real/ ...）是交付包参考数据，演练只读不写。
    *.cookies.txt 属采集期凭据，不进演练。
    """
    src, dst = os.path.join(ROOT, "data"), os.path.join(tmp, "data")
    os.makedirs(dst, exist_ok=True)
    kind = "copy+hardlink"
    for name in sorted(os.listdir(src)):
        if name.endswith(".cookies.txt"):
            continue
        s, d = os.path.join(src, name), os.path.join(dst, name)
        if os.path.isdir(s):
            r = subprocess.run(["cp", "-al", s, d], capture_output=True, text=True)
            if r.returncode != 0:
                shutil.copytree(s, d)
                kind = "copy"
        elif os.path.isfile(s):
            shutil.copy2(s, d)
    return kind


# ---------------------------------------------------------------------------
# 密文读写（与 DEPLOY-SMOKE / e2e 同一套：请求密文、响应可明文可密文）
# ---------------------------------------------------------------------------

def _tolerant_json(raw: bytes, crypto_path: str):
    """响应解析：明文 JSON 或裸密文（可再包一层 JSON 字符串）都接受。"""
    txt = raw.decode("utf-8", "replace").strip()
    try:
        if txt[:1] == '"':
            txt = json.loads(txt)
        if txt[:1] in "{[":
            return json.loads(txt)
        return json.loads(_codec(crypto_path).decrypt_text(txt))
    except Exception:
        return None


def _put_signin(base: str, crypto_path: str, obj: dict) -> int:
    body = _codec(crypto_path).encrypt_text(json.dumps(obj, ensure_ascii=False))
    req = urllib.request.Request(base + SIGNIN_PATH, data=body.encode(), method="PUT",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except Exception as e:                       # HTTPError 也带 code
        return getattr(e, "code", None)


def _get_mark(base: str, crypto_path: str):
    code, body = _get(base, SIGNIN_PATH)
    if code != 200:
        return None
    obj = _tolerant_json(body, crypto_path)
    if not isinstance(obj, dict):
        return None
    data = obj.get("data")
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# 状态与备份原语
# ---------------------------------------------------------------------------

def _guest_exists(db: str, nickname: str) -> bool:
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            return c.execute("SELECT 1 FROM guest WHERE nickname=? LIMIT 1",
                             (nickname,)).fetchone() is not None
        finally:
            c.close()
    except Exception:
        return False


def _backup_db(db: str, out: str) -> int:
    """sqlite 在线备份（与 `sqlite3 .backup` 同一机制，服务运行中也可用）。"""
    src = sqlite3.connect(db, timeout=10)
    dst = sqlite3.connect(out)
    try:
        with dst:
            src.backup(dst)
    finally:
        src.close()
        dst.close()
    return os.path.getsize(out)


def _top_json(data_dir: str):
    return sorted(f for f in os.listdir(data_dir)
                  if f.endswith(".json") and os.path.isfile(os.path.join(data_dir, f)))


def _backup_stash(data_dir: str, tar_path: str):
    """`tar czf ... data/*.json` 的等价物（arcname 以 data/ 开头）。"""
    names = _top_json(data_dir)
    with tarfile.open(tar_path, "w:gz") as tf:
        for fn in names:
            tf.add(os.path.join(data_dir, fn), arcname="data/" + fn)
    return names


def _disaster(data_dir: str) -> int:
    """模拟灾难：删掉全部状态（state.db* + 顶层 *.json），保留交付包参考目录。"""
    n = 0
    for fn in sorted(os.listdir(data_dir)):
        p = os.path.join(data_dir, fn)
        if (fn.startswith("state.db") or fn.endswith(".json")) and os.path.isfile(p):
            os.remove(p)
            n += 1
    return n


def _restore_db(backup_db: str, data_dir: str):
    shutil.copyfile(backup_db, os.path.join(data_dir, "state.db"))


def _restore_stash(tar_path: str, tmp: str) -> int:
    with tarfile.open(tar_path, "r:gz") as tf:
        names = tf.getnames()
        tf.extractall(tmp)
    return len(names)


def _seven_ends(base: str):
    bad = []
    for p in ENDS:
        code, _ = _get(base, p)
        if code != 200:
            bad.append("%s->%r" % (p, code))
    return bad


# ---------------------------------------------------------------------------
# 演练主流程
# ---------------------------------------------------------------------------

def drill() -> int:
    print("== BACKUP-DRILL（备份/恢复演练 · 矩阵 F3）")
    print("   仓库根: %s" % ROOT)
    tmp, clone_kind = _clone_root()
    data_kind = _stage_data(tmp)
    data_dir = os.path.join(tmp, "data")
    db = os.path.join(data_dir, "state.db")
    crypto = os.path.join(tmp, "sxhd", "crypto.py")
    bdir = os.path.join(tmp, "backup")
    os.makedirs(bdir, exist_ok=True)
    backup_db = os.path.join(bdir, "state.db")
    backup_tar = os.path.join(bdir, "stash.tgz")
    name1 = "备份演练-%d" % os.getpid()
    name2 = "恢复写-%d" % os.getpid()
    mark = "DRILL-%d-%d" % (os.getpid(), int(time.time()))
    results = []
    proc = log = None
    try:
        port = _free_port()
        proc, base, log = _start(tmp, port)
        if proc is None:
            tail = open(os.path.join(tmp, "server-%d.log" % port), "rb").read()[-800:]
            print("FAIL 首次起服务失败（端口 %d）" % port)
            print(tail.decode("utf-8", "replace"))
            return 2

        # B1 灾前状态：密文签到一行 + PUT 配置标记，GET 回读一致
        code = _signin(base, crypto, name1)
        put_code = _put_signin(base, crypto, {"drillMark": mark})
        got = _get_mark(base, crypto) or {}
        b1_ok = (code == 200 and put_code == 200
                 and _guest_exists(db, name1) and got.get("drillMark") == mark)
        results.append(("B1 灾前状态可写可读", b1_ok,
                        "签到 HTTP %s；PUT HTTP %s；GET 标记=%r（期望 %r）"
                        % (code, put_code, got.get("drillMark"), mark)))

        # B2 备份：db 在线备份 + data/*.json 打包
        db_size = _backup_db(db, backup_db)
        json_names = _backup_stash(data_dir, backup_tar)
        tar_size = os.path.getsize(backup_tar)
        with tarfile.open(backup_tar, "r:gz") as tf:
            members = tf.getnames()
        b2_ok = (db_size > 0 and tar_size > 0 and len(json_names) > 0
                 and len(members) == len(json_names)
                 and all(n.startswith("data/") and n.endswith(".json") for n in members))
        results.append(("B2 备份可制作（db+stash）", b2_ok,
                        "state.db %d 字节；stash %d 字节 / %d 个 json（成员 %d）"
                        % (db_size, tar_size, len(json_names), len(members))))

        # B3 全量恢复：灾难 → 恢复 db+stash → 重启 → 行 + 标记 + 七端点
        _stop(proc, log)
        removed = _disaster(data_dir)
        _restore_db(backup_db, data_dir)
        n_restored = _restore_stash(backup_tar, tmp)
        port = _free_port()
        proc, base, log = _start(tmp, port)
        if proc is None:
            results.append(("B3 全量恢复等价", False,
                            "恢复后服务起不来（见 %s）" % os.path.basename(log.name)))
            b4_ok = b5_ok = False
            results.append(("B4 恢复后可写", b4_ok, "前置失败：服务未就绪"))
            results.append(("B5 db-only 反例腿", b5_ok, "前置失败：服务未就绪"))
        else:
            bad = _seven_ends(base)
            got3 = _get_mark(base, crypto) or {}
            row3 = _guest_exists(db, name1)
            b3_ok = (not bad and row3 and got3.get("drillMark") == mark)
            results.append(("B3 全量恢复等价", b3_ok,
                            "灾难删除 %d 个状态文件；恢复 db+%d 个 json；坏端点=%s；"
                            "签到行在=%s；标记=%r"
                            % (removed, n_restored, bad or "0", row3,
                               got3.get("drillMark"))))

            # B4 恢复后可写
            code2 = _signin(base, crypto, name2)
            row4 = _guest_exists(db, name2)
            b4_ok = (code2 == 200 and row4)
            results.append(("B4 恢复后可写", b4_ok,
                            "新签到 HTTP %s；nickname=%r 落库=%s" % (code2, name2, row4)))

            # B5 反例腿：同一灾难只恢复 db -> 配置标记必须消失
            _stop(proc, log)
            removed5 = _disaster(data_dir)
            _restore_db(backup_db, data_dir)
            port = _free_port()
            proc, base, log = _start(tmp, port)
            if proc is None:
                b5_ok = False
                results.append(("B5 db-only 反例腿", b5_ok, "db-only 恢复后服务起不来"))
            else:
                got5 = _get_mark(base, crypto) or {}
                row5 = _guest_exists(db, name1)
                b5_ok = (row5 and got5.get("drillMark") != mark)
                results.append(("B5 db-only 反例腿", b5_ok,
                                "只恢复 db 后：签到行在=%s；标记=%r（须消失，否则 B3 判据是假的）"
                                % (row5, got5.get("drillMark"))))
    finally:
        if proc is not None:
            _stop(proc, log)
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    passed = 0
    for name, ok, detail in results:
        print("%s %s —— %s" % ("PASS" if ok else "FAIL", name, detail))
        passed += 1 if ok else 0
    print("\n临时根：%s · data 铺设=%s" % (clone_kind, data_kind))
    print("BACKUP-DRILL：%d/%d 项通过" % (passed, len(results)))
    return 0 if results and passed == len(results) else 1


def main() -> int:
    return drill()


if __name__ == "__main__":
    sys.exit(main())
