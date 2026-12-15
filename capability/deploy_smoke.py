#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deploy_smoke.py — 可部署 / 可交接判据（矩阵 F1）。

能力 / 判据 / 反例
-------------------
能力：在**只含运行必需物**的临时根（`server/` + `sxhd/` + `output/`，`data/` 为空）
上直接起服务，证明交付包满足 `docs/PURPOSE.md` 用途 b：
  · 不依赖本仓库的绝对路径（换根照跑）；
  · 不依赖预置数据库 / 存量 `data/`（零状态自举）；
  · 新环境能**真写**（密文签到 → 新行可读，不是 200 空壳）。

判据（DEPLOY-SMOKE：6 项，任一失败即退 1；克隆/起服务失败退 2）
  D1 克隆与零状态：临时根只由三目录构成（`cp -al` 硬链接，失败退符号链接并标注）；
     起服务**前** `data/state.db` 不存在。
  D2 七端点：故意注入通用 `PORT`（指向另一个本机空闲端口；run.py 按设计忽略它），
     服务仍只在 `SESSIONHD_PORT` 上应答；`/` `/admin/` `/client/` `/clientapp/`
     `/webapps/` `/screen/` `/m/setup` 全 200，且 `/admin/` 正文 > 1KB（防 200 空壳）。
  D3 状态落位：`state.db` 由服务在**临时根的 data/** 自动创建；原仓库
     `data/state.db` 的 guest 行数不变（防绝对路径把写入带回原仓库）。
  D4 真落库：密文体 `POST /weixin/guest/signin/do`（realName）→ 新行
     `nickname` 与实发值逐字相等。
  D5 运行集最小：克隆内 runtime .py（server/ + sxhd/）不含 `/Users/` 绝对路径，
     也不含本仓库根字符串（否则「换根」是假的）。
  D6 端口纪律：注入的通用 `PORT` 地址必须**拒连**（否则说明服务听错了端口）；
     它与 D2 一起构成「只认 SESSIONHD_PORT」的两端证词。

反例（每条都实测过）：
  · 把 `server/` 里任一仓库路径改成硬编码 `/Users/...` → D3/D5 红；
  · `data/` 预置 state.db 才能起 → D1 红（服务前不得存在）；
  · 写端点被镜像遮蔽 → D4 红（HTTP 200 但行数不变）；
  · 起服务用的仍是原仓库（符号链接指错/路径回退）→ D3 的「原库行数不变」红。

可选 `--docker`：额外做容器烟测（DOCKER-SMOKE：3 项 —— build · 7 端点 ·
密文签到落库）。它不进矩阵 F1（F1 是交付物自身的判据，不依赖本机 Docker），
但交付前应跑一次，证据写进 `docs/DEPLOY.md`。

用法：
    python3 scripts/verify_deploy.py             # 干净根（矩阵 F1）
    python3 scripts/verify_deploy.py --docker    # 追加容器烟测
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
COPY_DIRS = ("server", "sxhd", "output")
ENDS = ("/", "/admin/", "/client/", "/clientapp/", "/webapps/", "/screen/", "/m/setup")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _get(base: str, path: str, timeout: float = 15):
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:                      # 连接拒绝等：调用方按 None 记失败
        return None, str(e).encode()


def _wait_port(port: int, proc, timeout: float = 30) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.25)
    return False


def _wait_http(base: str, path: str = "/m/setup", timeout: float = 60) -> bool:
    """等**应用**就绪，不是等 TCP。

    Docker 的端口代理（docker-proxy / com.docker.backend）在容器进程还在初始化时
    就已经 accept 连接了 —— 只等 TCP 会得到「连得上但请求被重置」的假就绪
    （2026-12-07 实测：七端点全 None、RemoteDisconnected，容器日志还没出启动横幅）。
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, _ = _get(base, path, timeout=3)
        if code == 200:
            return True
        time.sleep(0.5)
    return False


def _clone_root():
    """把运行必需的三目录克隆进临时根；data/ 留空。返回 (tmp, kind)。"""
    tmp = tempfile.mkdtemp(prefix="replica-deploy-")
    kind = "hardlink"
    for d in COPY_DIRS:
        src, dst = os.path.join(ROOT, d), os.path.join(tmp, d)
        r = subprocess.run(["cp", "-al", src, dst], capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(dst):
            kind = "symlink"
            if os.path.exists(dst):
                shutil.rmtree(dst, ignore_errors=True)
            os.symlink(src, dst)
    os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
    return tmp, kind


def _guest_count(db: str):
    """只读打开 guest 表；库/表不存在返回 None（不建库、不写）。"""
    if not os.path.exists(db):
        return None
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            return c.execute("SELECT COUNT(*) FROM guest").fetchone()[0]
        finally:
            c.close()
    except Exception:
        return None


def _codec(path: str):
    """从克隆里加载 sxhd/crypto.py（不 import 原仓库的同名包）。"""
    spec = importlib.util.spec_from_file_location("deploy_smoke_crypto", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _signin(base: str, crypto_path: str, name: str) -> int:
    codec = _codec(crypto_path)
    body = codec.encrypt_text(json.dumps({"realName": name, "checkedPrivacy": True}))
    req = urllib.request.Request(
        base + "/weixin/guest/signin/do", data=body.encode(), method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def _abs_path_offenders(tmp: str):
    """runtime .py 里出现 /Users/ 或仓库根字符串 = 换根是假的。"""
    hits = []
    for d in ("server", "sxhd"):
        for dirpath, _dirs, files in os.walk(os.path.join(tmp, d)):
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                p = os.path.join(dirpath, fn)
                try:
                    txt = open(p, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                if "/Users/" in txt or ROOT in txt:
                    hits.append(os.path.relpath(p, tmp))
    return hits


def clean_root_smoke() -> int:
    print("== DEPLOY-SMOKE（干净根 · 矩阵 F1）")
    print("   仓库根: %s" % ROOT)
    tmp, kind = _clone_root()
    port = _free_port()
    stray_port = _free_port()                 # 通用 PORT 指向另一个空闲端口
    while stray_port == port:
        stray_port = _free_port()
    db = os.path.join(tmp, "data", "state.db")
    pre_db = os.path.exists(db)                # 起服务前的零状态快照
    log_path = os.path.join(tmp, "server.log")
    log = open(log_path, "wb")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    env.update(HOST="127.0.0.1", SESSIONHD_PORT=str(port), PORT=str(stray_port),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([PY, "-u", "server/run.py"], cwd=tmp, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    results = []
    try:
        if not _wait_port(port, proc, 30):
            log.flush()
            tail = open(log_path, "rb").read()[-1200:].decode("utf-8", "replace")
            print("FAIL 启动失败（端口 %d 未就绪）" % port)
            print("---- server.log 尾部 ----")
            print(tail)
            return 2

        base = "http://127.0.0.1:%d" % port
        orig_db = os.path.join(ROOT, "data", "state.db")

        d1_ok = (kind in ("hardlink", "symlink")) and not pre_db
        results.append(("D1 克隆与零状态", d1_ok,
                        "克隆方式=%s；服务前 state.db 不存在=%s"
                        % (kind, not pre_db)))

        bad, admin_len = [], 0
        for p in ENDS:
            code, body = _get(base, p)
            if code != 200:
                bad.append("%s->%r" % (p, code))
            if p == "/admin/":
                admin_len = len(body)
        d2_ok = not bad and admin_len > 1024
        results.append(("D2 七端点（PORT 被忽略）", d2_ok,
                        "坏端点=%s；/admin/ 正文 %d 字节" % (bad or "0", admin_len)))

        created = os.path.exists(db)
        before_orig = _guest_count(orig_db)   # 写入前读数；D4 后再读一次对比

        name = "部署烟测-%d" % os.getpid()
        before = _guest_count(db)
        code = _signin(base, os.path.join(tmp, "sxhd", "crypto.py"), name)
        after = _guest_count(db)
        row = None
        if after is not None and before is not None and after > before:
            c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
            try:
                row = c.execute("SELECT nickname FROM guest ORDER BY id DESC LIMIT 1").fetchone()
            finally:
                c.close()
        d4_ok = (code == 200 and before is not None and after == before + 1
                 and row is not None and row[0] == name)
        results.append(("D4 密文签到真落库", d4_ok,
                        "HTTP %s；guest %s -> %s；落库 nickname=%r（实发 %r）"
                        % (code, before, after, row[0] if row else None, name)))

        offenders = _abs_path_offenders(tmp)
        results.append(("D5 运行集最小（无绝对路径）", not offenders,
                        "违规文件=%s" % (offenders or "0")))

        log.flush()
        try:
            with socket.create_connection(("127.0.0.1", stray_port), timeout=1):
                stray_listening = True
        except OSError:
            stray_listening = False
        d6_ok = not stray_listening
        results.append(("D6 端口纪律（PORT 拒连）", d6_ok,
                        "注入 PORT=%d；该端口监听=%s" % (stray_port, stray_listening)))

        # D3 需等 D4 之后才能判定「原库没被写」；回填到 D2 之后的位置，
        # 保证按 D1..D6 顺序输出。
        after_orig = _guest_count(orig_db)
        orig_untouched = (before_orig is None and after_orig is None) or before_orig == after_orig
        results.insert(2, ("D3 状态落位（原库不被写）", created and orig_untouched,
                           "临时根 state.db 自动创建=%s；原库 guest=%s（写入后 %s）"
                           % (created, "n/a" if before_orig is None else before_orig,
                              "n/a" if after_orig is None else after_orig)))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    passed = 0
    for name, ok, detail in results:
        print("%s %s —— %s" % ("PASS" if ok else "FAIL", name, detail))
        passed += 1 if ok else 0
    total = len(results)
    print("\nDEPLOY-SMOKE：%d/%d 项通过" % (passed, total))
    return 0 if passed == total else 1


# ---------------------------------------------------------------------------
# 可选：容器烟测（交付包按 Dockerfile 构建，再走同样的七端点 + 真落库）
# ---------------------------------------------------------------------------

def docker_smoke() -> int:
    print("== DOCKER-SMOKE（容器化交付路径）")
    if not shutil.which("docker"):
        print("FAIL docker CLI 不存在（容器腿是可选证据，不影响 F1 判据）")
        return 2
    tag = "sessionhd-replica:smoke"
    r = subprocess.run(["docker", "build", "-f", "deploy/Dockerfile", "-t", tag, "."],
                       cwd=ROOT, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        print("FAIL docker build")
        print((r.stderr or r.stdout)[-1500:])
        return 2
    print("PASS docker build（%s）" % tag)

    data_dir = tempfile.mkdtemp(prefix="replica-docker-data-")
    port = _free_port()
    name = "replica-smoke-%d" % os.getpid()
    results = []
    try:
        run = ["docker", "run", "-d", "--rm", "--name", name,
               "-p", "127.0.0.1:%d:18437" % port,
               "-v", os.path.join(ROOT, "output") + ":/app/output:ro",
               "-v", data_dir + ":/app/data", tag]
        r = subprocess.run(run, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            print("FAIL docker run")
            print((r.stderr or r.stdout)[-1200:])
            return 2
        base = "http://127.0.0.1:%d" % port
        if not _wait_http(base, "/m/setup", 60):
            print("FAIL 容器 60s 内应用未就绪（/m/setup 未 200）")
            print(subprocess.run(["docker", "logs", "--tail", "20", name],
                                 capture_output=True, text=True).stdout[-1500:])
            return 2

        bad = []
        for p in ENDS:
            code, _ = _get(base, p)
            if code != 200:
                bad.append("%s->%r" % (p, code))
        results.append(("K1 容器七端点", not bad, "坏端点=%s" % (bad or "0")))

        db = os.path.join(data_dir, "state.db")
        before = _guest_count(db)
        nm = "容器烟测-%d" % os.getpid()
        # 容器内没有本仓库的 sxhd，用镜像里的同一份 codec：取容器内文件落盘
        cp = subprocess.run(["docker", "cp", "%s:/app/sxhd/crypto.py" % name,
                             os.path.join(data_dir, "crypto.py")],
                            capture_output=True, text=True)
        if cp.returncode != 0:
            results.append(("K2 容器密文签到落库", False,
                            "取 codec 失败：%s" % (cp.stderr or "").strip()[-300:]))
        else:
            err = ""
            try:
                code = _signin(base, os.path.join(data_dir, "crypto.py"), nm)
            except Exception as e:              # 连接被服务端关闭等：记失败，不炸脚本
                code, err = None, "%s: %s" % (type(e).__name__, e)
            after = _guest_count(db)
            row = None
            if after is not None and before is not None and after > before:
                c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
                try:
                    row = c.execute("SELECT nickname FROM guest ORDER BY id DESC LIMIT 1").fetchone()
                finally:
                    c.close()
            ok = (code == 200 and after == (before or 0) + 1
                  and row is not None and row[0] == nm)
            detail = ("HTTP %s；guest %s -> %s；nickname=%r%s"
                      % (code, before, after, row[0] if row else None,
                         ("；" + err) if err else ""))
            if not ok:
                logs = subprocess.run(["docker", "logs", "--tail", "15", name],
                                      capture_output=True, text=True)
                detail += "；容器日志尾部=%r" % ((logs.stdout or logs.stderr)[-500:])
            results.append(("K2 容器密文签到落库", ok, detail))
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
        shutil.rmtree(data_dir, ignore_errors=True)

    print()
    passed = 0
    for name, ok, detail in results:
        print("%s %s —— %s" % ("PASS" if ok else "FAIL", name, detail))
        passed += 1 if ok else 0
    print("\nDOCKER-SMOKE：%d/%d 项通过" % (passed, len(results)))
    return 0 if passed == len(results) and results else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docker", action="store_true", help="追加容器烟测（docker build/run）")
    args = ap.parse_args()
    if not sys.executable:
        print("找不到当前 Python 解释器")
        return 2
    rc = clean_root_smoke()
    if args.docker:
        rc_d = docker_smoke()
        rc = max(rc, rc_d)
    return rc


if __name__ == "__main__":
    sys.exit(main())
