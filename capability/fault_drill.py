#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fault_drill.py — 故障注入演练（矩阵 I2 · PURPOSE 第三层「承载真实活动」）。

能力 / 判据 / 反例
-------------------
能力：在临时根真服务上注入三类真实故障，证明服务「坏得可解释、好得能自愈」：
  F1 DB 写锁被外部进程占用（另一个写者 BEGIN IMMEDIATE 不提交）；
  F2 data/ 目录不可写（chmod 500，模拟只读盘/满盘类写失败）；
  F3 端口已被占（起第二个实例）。
判据（FAULT 6 项，任一失败退 1；起服不可用退 2）：
  F1a 锁占用期间签到**不挂死**（<10s 响应）且错误**可解释**（JSON 含 message）；
  F1b 锁释放后下一次签到 200 且真落库（自愈）；
  F2a 只读期间签到可解释降级，且服务仍活（/m/setup 200）；
  F2b 恢复写权限后签到 200 且落库 +1（自愈）；
  F3a 第二实例 10s 内退出（非静默挂起占端口）；
  F3b 其日志含地址占用证据（Address already in use / OSError）。
反例（selftest 构造）：挂死（耗 15s）→ F1a 红 · 500 HTML 裸栈 → F1a 红 ·
  锁释放仍 500 → F1b 红 · 只读后服务死 → F2a 红 · 第二实例挂起 → F3a 红。
诚实边界：F2 用「目录不可写」代表一切写失败（macOS 无 /dev/full，造不出真
  ENOSPC）；错误信封的**形态**由此腿一起判（写失败路径同一条）。

用法：
    python3 capability/fault_drill.py            # 矩阵 I2
    python3 capability/fault_drill.py --selftest # 判据自证（8 反例必红）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import sys
import time

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------

def _explainable(status, body: bytes):
    """错误可解释 = 非 2xx 且 body 是 JSON 且 message 非空。"""
    if status != 500:
        return False, "状态 %s（期望 500 可解释降级）" % status
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return False, "body 非 JSON（裸栈/HTML）：%r" % body[:80]
    msg = str((obj or {}).get("message") or "").strip()
    if not msg:
        return False, "JSON 无 message：%r" % body[:120]
    return True, "500 JSON：%s" % msg[:80]


def judge_obs(obs: dict):
    """obs 键：f1_status/f1_body/f1_ms/f1b_status/f1b_delta/f2_status/f2_body/
    f2_alive/f2b_status/f2b_delta/f3_exited/f3_log。返回 [(名, ok, 说明)]。"""
    s = []
    ok, d = _explainable(obs["f1_status"], obs["f1_body"])
    ok = ok and obs["f1_ms"] < 10000
    s.append(("F1a 锁下可解释降级", ok,
              "%s · 耗时 %dms" % (d, obs["f1_ms"])))
    ok = obs["f1b_status"] == 200 and obs["f1b_delta"] == 1
    s.append(("F1b 锁释放自愈", ok,
              "status %s · 落库 +%s" % (obs["f1b_status"], obs["f1b_delta"])))
    ok, d = _explainable(obs["f2_status"], obs["f2_body"])
    ok = ok and bool(obs["f2_alive"])
    s.append(("F2a 只读可解释+服务活", ok,
              "%s · /m/setup %s" % (d, "200" if obs["f2_alive"] else "死")))
    ok = obs["f2b_status"] == 200 and obs["f2b_delta"] == 1
    s.append(("F2b 权限恢复自愈", ok,
              "status %s · 落库 +%s" % (obs["f2b_status"], obs["f2b_delta"])))
    s.append(("F3a 二实例快速退出", bool(obs["f3_exited"]),
              "10s 内退出" if obs["f3_exited"] else "仍存活（挂起占端口）"))
    log = (obs.get("f3_log") or "").lower()
    ok = ("address already in use" in log or "oserror" in log
          or "errno 48" in log)
    s.append(("F3b 地址占用有证据", ok,
              "日志含占用关键字" if ok else "日志无证据：%r"
              % (obs.get("f3_log") or "")[-100:]))
    return s


# ---------------------------------------------------------------------------
# 三条腿
# ---------------------------------------------------------------------------

def _leg_lock_free(base, codec, db, tag):
    """F1：外部连接 BEGIN IMMEDIATE 占锁 → 写 → 释放 → 写。"""
    hold = sqlite3.connect(db, timeout=2, isolation_level=None)
    f1_status, f1_body, f1_ms = None, b"", 0
    try:
        hold.execute("BEGIN IMMEDIATE")
        hold.execute("INSERT INTO guest(nickname,createTime) VALUES(?,?)",
                     (tag + "-hold", "2000-01-01 00:00:00"))
        t0 = time.time()
        code, body = _post_signin_raw(base, codec, tag + "-locked", timeout=20)
        f1_ms = int((time.time() - t0) * 1000)
        f1_status, f1_body = code, body
    finally:
        try:
            hold.execute("ROLLBACK")
        except Exception:
            pass
        hold.close()
    status2, _ = rk.signin(base, codec, tag + "-free", timeout=15)
    delta = _delta(db, tag)
    return {"f1_status": f1_status, "f1_body": f1_body, "f1_ms": f1_ms,
            "f1b_status": status2, "f1b_delta": delta}


def _post_signin_raw(base, codec, name, timeout=20):
    """带 body 的签到（要读 500 信封，不能用 rk.signin）。"""
    import urllib.error
    import urllib.request
    body = codec.encrypt_text(json.dumps(
        {"realName": name, "checkedPrivacy": True}))
    req = urllib.request.Request(
        base + rk.SIGNIN_PATH, data=body.encode(), method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return None, str(e).encode()


def _delta(db, tag):
    """按 nickname 前缀数本次写入的行（精确到 tag，不取全表末行）。"""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            n = c.execute("SELECT COUNT(*) FROM guest WHERE nickname LIKE ?",
                          (tag + "%",)).fetchone()[0]
            return n
        finally:
            c.close()
    except Exception:
        return None


def run_drill() -> int:
    print("== FAULT（I2 · 锁 / 只读 / 端口占 三腿）")
    tmp, _kind = rk.clone_root()
    port = rk.free_port()
    base = "http://127.0.0.1:%d" % port
    proc = None
    obs = {}
    try:
        proc, log_path = rk.spawn(tmp, port)
        if not rk.wait_http(base, timeout=60):
            print(" 起服失败（%s）" % log_path)
            return 2
        codec = rk.load_codec(tmp)
        db = os.path.join(tmp, "data", "state.db")
        tag = "flt-%d-" % (int(time.time()) % 100000)

        # ---- F1 写锁 ----
        print(" -- F1 写锁占用")
        obs.update(_leg_lock_free(base, codec, db, tag + "f1-"))

        # ---- F2 只读目录 ----
        print(" -- F2 data/ 只读")
        data_dir = os.path.join(tmp, "data")
        try:
            os.chmod(data_dir, 0o500)
            s2, b2 = _post_signin_raw(base, codec, tag + "f2-ro", timeout=20)
            alive = rk.http_get(base, "/m/setup", timeout=8)[0] == 200
        finally:
            os.chmod(data_dir, 0o700)
        s2b, _ = rk.signin(base, codec, tag + "f2-rw", timeout=15)
        obs.update({"f2_status": s2, "f2_body": b2, "f2_alive": alive,
                    "f2b_status": s2b, "f2b_delta": _delta(db, tag + "f2-rw")})

        # ---- F3 端口占 ----
        print(" -- F3 端口占用")
        proc_b, log_b = rk.spawn(tmp, port,
                                 log_path=os.path.join(tmp, "server-b.log"))
        exited = False
        t0 = time.time()
        while time.time() - t0 < 10:
            if proc_b.poll() is not None:
                exited = True
                break
            time.sleep(0.25)
        try:
            blog = open(log_b, encoding="utf-8", errors="replace").read()
        except OSError:
            blog = ""
        if not exited:
            rk.stop(proc_b)
        obs.update({"f3_exited": exited, "f3_log": blog[-800:]})

        results = judge_obs(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nFAULT：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    finally:
        rk.stop(proc)
        try:
            os.chmod(os.path.join(tmp, "data"), 0o700)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def selftest() -> int:
    good = {"f1_status": 500, "f1_body": b'{"message":"database is locked"}',
            "f1_ms": 5000, "f1b_status": 200, "f1b_delta": 1,
            "f2_status": 500,
            "f2_body": b'{"message":"attempt to write a readonly database"}',
            "f2_alive": True, "f2b_status": 200, "f2b_delta": 1,
            "f3_exited": True,
            "f3_log": "OSError: [Errno 48] Address already in use"}
    cases = [
        ("正例全绿", dict(good), True),
        ("F1 挂死 15s", dict(good, f1_ms=15000), False),
        ("F1 裸 HTML 500", dict(good, f1_body=b"<html>traceback</html>"),
         False),
        ("F1 锁释放仍 500", dict(good, f1b_status=500), False),
        ("F2 只读后服务死", dict(good, f2_alive=False), False),
        ("F2 恢复后未落库", dict(good, f2b_delta=0), False),
        ("F3 二实例挂起", dict(good, f3_exited=False), False),
        ("F3 无日志证据", dict(good, f3_log="started ok"), False),
    ]
    bad = 0
    for name, obs, want in cases:
        green = all(ok for _n, ok, _d in judge_obs(obs))
        if green != want:
            bad += 1
            print(" ✗ selftest[%s] 期望 %s 实得 %s" % (name, want, green))
        else:
            print(" ✓ selftest[%s]" % name)
    print("SELFTEST：%d/%d" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    return selftest() if a.selftest else run_drill()


if __name__ == "__main__":
    sys.exit(main())
