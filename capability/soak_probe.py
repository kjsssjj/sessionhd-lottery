#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""soak_probe.py — 混合负载浸泡（矩阵 I1 · PURPOSE 第三层「承载真实活动」）。

能力 / 判据 / 反例
-------------------
能力：在临时根真服务上连续混合负载（3 路密文写 + 1 路读 + 2 路屏幕 WS 订阅），
      证明「不是跑一次对，是一直跑都对」：无 5xx、无丢行、WS 不掉线、
      内存不涨穿。
判据（SOAK 5 项，任一失败退 1；起服不可用退 2）：
  S1 写成功率 100%（fail==0）且写成功数 ≥ max(30, seconds*1.2) —— 防「没发出去
     所以没失败」的假绿；
  S2 落库增量 == 写成功数（逐条对得上，不是「差不多」）；
  S3 两路 WS 全程存活（无 err、无提前 close）；
  S4 RSS 末值 ≤ 首值 + max(40MB, 首值×25%) —— 缓慢泄漏在短跑里不显现，
     长档（--seconds 7200）才发力，这里先立阈值与采样；
  S5 读请求 0 失败（服务在负载下不是只写不读）。
反例（selftest 构造，逐项必红）：
  · 落库比写成功数少 1 → S2 红 · 写失败 1 个 → S1 红 · WS 断 1 路 → S3 红
  · RSS +100MB → S4 红 · 读失败 1 个 → S5 红 · 写成功数不足下限 → S1 红
诚实边界：单机 eventlet 单进程；90s 档只能证「不在这 90s 内坏」，
  2h 长档（`--seconds 7200`）才是活动前门 —— 两档共用同一 judge，不另算。

用法：
    python3 capability/soak_probe.py                # 90s 快腿（矩阵 I1）
    python3 capability/soak_probe.py --seconds 7200 # 活动前长档
    python3 capability/soak_probe.py --selftest     # 判据自证（6 反例必红）
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402

DEFAULT_SECONDS = 90
WRITERS = 3
WRITE_INTERVAL = 0.3
READ_INTERVAL = 0.5
RSS_ABS_KB = 40 * 1024
RSS_PCT = 0.25


# ---------------------------------------------------------------------------
# 判定（纯函数：selftest 与真跑共用同一 judge）
# ---------------------------------------------------------------------------

def judge(obs: dict):
    """obs 字段：seconds/write_ok/write_fail/db_delta/ws_errs/counts/rss/
    read_fail。返回 [(S1, ok, detail), ...]。"""
    sec = max(1, int(obs.get("seconds") or 1))
    s = []
    floor = max(30, int(sec * 1.2))
    ok1 = obs["write_fail"] == 0 and obs["write_ok"] >= floor
    s.append(("S1 写成功率", ok1,
              "成功 %d（下限 %d）· 失败 %d"
              % (obs["write_ok"], floor, obs["write_fail"])))
    ok2 = obs["db_delta"] == obs["write_ok"]
    s.append(("S2 落库==写成功", ok2,
              "落库增量 %s · 写成功 %d" % (obs["db_delta"], obs["write_ok"])))
    ok3 = len(obs.get("ws_errs") or []) == 0
    s.append(("S3 WS 全程存活", ok3,
              "2 路 · 异常 %s" % (obs.get("ws_errs") or "无")))
    rss = obs.get("rss") or []
    r0, r1 = (rss[0], rss[-1]) if len(rss) >= 2 else (None, None)
    if r0 is None or r1 is None:
        ok4, d4 = False, "RSS 采样不足（%d 个点）" % len(rss)
    else:
        cap = r0 + max(RSS_ABS_KB, int(r0 * RSS_PCT))
        ok4 = r1 <= cap
        d4 = "首 %dMB → 末 %dMB（上限 %dMB）" % (r0 // 1024, r1 // 1024,
                                                 cap // 1024)
    s.append(("S4 RSS 不涨穿", ok4, d4))
    ok5 = obs["read_fail"] == 0
    s.append(("S5 读 0 失败", ok5, "读失败 %d（共 %d 次）"
              % (obs["read_fail"], obs.get("read_total", 0))))
    return s


# ---------------------------------------------------------------------------
# 负载
# ---------------------------------------------------------------------------

def _writer(base, codec, tag, idx, stop_evt, out):
    i = 0
    while not stop_evt.is_set():
        name = "%s-%d-%d" % (tag, idx, i)
        code, _ms = rk.signin(base, codec, name, timeout=20)
        if code == 200:
            with out["lock"]:
                out["write_ok"] += 1
        else:
            with out["lock"]:
                out["write_fail"] += 1
                if len(out["fail_samples"]) < 5:
                    out["fail_samples"].append("%s->%s" % (name, code))
        i += 1
        stop_evt.wait(WRITE_INTERVAL)


def _reader(base, stop_evt, out):
    paths = ["/m/setup", "/client/", "/admin/"]
    i = 0
    while not stop_evt.is_set():
        code, _ = rk.http_get(base, paths[i % len(paths)], timeout=15)
        with out["lock"]:
            out["read_total"] += 1
            if code != 200:
                out["read_fail"] += 1
        i += 1
        stop_evt.wait(READ_INTERVAL)


def _ws_keeper(port, idx, stop_evt, out):
    """一条 WS 订阅：连上后持续收帧（超时不算死）；异常记入 ws_errs。"""
    ws = None
    try:
        ws = rk.ws_connect(port, timeout=10)
        while not stop_evt.is_set():
            try:
                ws.settimeout(1.0)
                ws.recv()
            except Exception as e:
                if type(e).__name__ in ("WebSocketTimeoutException",
                                        "TimeoutError"):
                    continue
                raise
    except Exception as e:
        with out["lock"]:
            out["ws_errs"].append("ws%d:%s" % (idx, str(e)[:80]))
    finally:
        try:
            if ws is not None:
                ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 演练本体
# ---------------------------------------------------------------------------

def run_drill(seconds: int = DEFAULT_SECONDS) -> int:
    print("== SOAK（I1 · 混合负载 %ds：%d 写 + 1 读 + 2 WS）" % (seconds, WRITERS))
    tmp, kind = rk.clone_root()
    port = rk.free_port()
    base = "http://127.0.0.1:%d" % port
    proc = None
    try:
        proc, log_path = rk.spawn(tmp, port)
        if not rk.wait_http(base, timeout=60):
            print(" 起服失败（%s）" % log_path)
            return 2
        codec = rk.load_codec(tmp)
        db = os.path.join(tmp, "data", "state.db")
        db0 = rk.guest_count(db) or 0
        rss0 = rk.rss_kb(proc.pid)
        rss = [rss0] if rss0 else []

        stop_evt = threading.Event()
        out = {"lock": threading.Lock(), "write_ok": 0, "write_fail": 0,
               "fail_samples": [], "read_total": 0, "read_fail": 0,
               "ws_errs": []}
        tag = "soak-%d" % (int(time.time()) % 100000)
        ths = []
        for i in range(WRITERS):
            ths.append(threading.Thread(target=_writer, daemon=True,
                                        args=(base, codec, tag, i, stop_evt, out)))
        ths.append(threading.Thread(target=_reader, daemon=True,
                                    args=(base, stop_evt, out)))
        for i in range(2):
            ths.append(threading.Thread(target=_ws_keeper, daemon=True,
                                        args=(port, i, stop_evt, out)))
        for t in ths:
            t.start()

        t0 = time.time()
        while time.time() - t0 < seconds:
            time.sleep(5)
            r = rk.rss_kb(proc.pid)
            if r:
                rss.append(r)
            with out["lock"]:
                print("  [%3ds] 写 %d/%d · 读 %d(错 %d) · WS 异常 %d · RSS %dMB"
                      % (int(time.time() - t0), out["write_ok"],
                         out["write_ok"] + out["write_fail"],
                         out["read_total"], out["read_fail"],
                         len(out["ws_errs"]), (r or 0) // 1024), flush=True)
        stop_evt.set()
        for t in ths:
            t.join(timeout=10)

        db1 = rk.guest_count(db)
        db_delta = None if (db0 is None or db1 is None) else db1 - db0
        obs = {"seconds": seconds, "write_ok": out["write_ok"],
               "write_fail": out["write_fail"], "db_delta": db_delta,
               "ws_errs": out["ws_errs"], "rss": rss,
               "read_total": out["read_total"], "read_fail": out["read_fail"]}
        results = judge(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        if out["fail_samples"]:
            print("  失败样例: %s" % out["fail_samples"])
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nSOAK：%d/%d 项通过（%ds · 写 %d 行落库 %s）"
              % (passed, len(results), seconds, obs["write_ok"], db_delta))
        return 0 if passed == len(results) else 1
    finally:
        rk.stop(proc)
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def selftest() -> int:
    base = {"seconds": 60, "write_ok": 120, "write_fail": 0, "db_delta": 120,
            "ws_errs": [], "rss": [100 * 1024, 110 * 1024],
            "read_total": 90, "read_fail": 0}
    cases = [
        ("正例全绿", dict(base), True),
        ("落库少 1", dict(base, db_delta=119), False),
        ("写失败 1", dict(base, write_fail=1), False),
        ("WS 断 1", dict(base, ws_errs=["ws0:closed"]), False),
        ("RSS 暴涨", dict(base, rss=[100 * 1024, 300 * 1024]), False),
        ("读失败 1", dict(base, read_fail=1), False),
        ("写量不足", dict(base, write_ok=50, db_delta=50), False),
    ]
    bad = 0
    for name, obs, want in cases:
        results = judge(obs)
        green = all(ok for _n, ok, _d in results)
        if green != want:
            bad += 1
            print(" ✗ selftest[%s] 期望 %s 实得 %s" % (name, want, green))
        else:
            print(" ✓ selftest[%s]" % name)
    print("SELFTEST：%d/%d" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=DEFAULT_SECONDS)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    return run_drill(max(10, a.seconds))


if __name__ == "__main__":
    sys.exit(main())
