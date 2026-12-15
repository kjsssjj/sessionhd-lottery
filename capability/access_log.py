#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""access_log.py — 访问日志可解析判据（矩阵 I9 · PURPOSE 第三层「可运维」）。

能力 / 判据 / 反例
-------------------
能力：证明服务在**开关档**能输出机器可解析的访问日志（线上排障的最低前提），
      且**默认档保持安静**（不污染 stderr / 不拖慢热路径）。
      开关由生成器 run.py 提供：SESSIONHD_ACCESS_LOG=1|true|yes →
      eventlet wsgi log_output=sys.stderr（格式为 eventlet 默认 access 行）。
判据（ACCESSLOG 5 项，任一失败退 1；起服不可用退 2）：
  L1 默认档安静：不设开关起服 + 3 次请求 → 日志中 0 行访问记录；
  L2 开关档有声：SESSIONHD_ACCESS_LOG=1 起服 + 3 次请求 → ≥3 行访问记录；
  L3 行格式可解析：每一行都匹配
     `IP - - [时间] "METHOD PATH HTTP/x" 状态码 字节数 耗时`
     （L3 要求**全部**访问行可解析，出来一行怪格式就红）；
  L4 状态码准确：200 请求与 404 请求的日志状态码分别对得上；
  L5 字节数证据：200 行 body_length > 1000（/client/ 实测 16919），
     404 行 > 0。
反例（selftest 构造）：默认档也刷日志 → L1 红；开关档无声 → L2 红；
  坏行混入 → L3 红；404 记成 200 → L4 红；字节数 0 → L5 红。
诚实边界：本腿只证「格式可解析 + 数值正确」，不证日志轮转/采集
  （那是部署层，publiс 由反代/系统 journald 承担）。

用法：
    python3 capability/access_log.py            # 矩阵 I9
    python3 capability/access_log.py --selftest # 判据自证（6 反例必红）
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402

# eventlet 默认 access 行：
# 127.0.0.1 - - [09/Dec/2026 03:54:15] "GET /client/ HTTP/1.1" 200 16919 0.034966
LINE_RE = re.compile(
    r'^(?P<ip>\S+) - - \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>\S+) HTTP/[\d.]+" '
    r'(?P<status>\d{3}) (?P<bytes>\d+) (?P<secs>[\d.]+)$')

OK_PATH = "/client/"
MISS_PATH = "/definitely-not-exist-i9"


def parse_lines(text: str):
    """返回 (全部访问行, 不可解析行)。"""
    acc, bad = [], []
    for ln in text.splitlines():
        if '"' not in ln or "HTTP/" not in ln:
            continue                    # 非访问行（启动横幅等）
        m = LINE_RE.match(ln.strip())
        if m:
            acc.append(m.groupdict())
        else:
            bad.append(ln.strip())
    return acc, bad


def judge_obs(obs: dict):
    s = []
    s.append(("L1 默认档安静", obs["quiet_lines"] is not None
              and obs["quiet_lines"] == 0,
              "默认档访问行 %r（期望 0）" % obs["quiet_lines"]))
    s.append(("L2 开关档有声", obs["loud_lines"] is not None
              and obs["loud_lines"] >= 3,
              "开关档访问行 %r（期望 ≥3）" % obs["loud_lines"]))
    s.append(("L3 格式全可解析", bool(obs["parse_bad"]) is False
              and obs["parse_good"] >= 3,
              "可解析 %d 行 · 坏行 %d" % (obs["parse_good"],
                                          len(obs["parse_bad"]))))
    got = {(x["method"], x["path"]): x["status"] for x in obs["rows"]}
    ok200 = got.get(("GET", OK_PATH)) == "200"
    ok404 = got.get(("GET", MISS_PATH)) == "404"
    s.append(("L4 状态码准确", ok200 and ok404,
              "200 行 %r · 404 行 %r" % (got.get(("GET", OK_PATH)),
                                         got.get(("GET", MISS_PATH)))))
    b200 = next((int(x["bytes"]) for x in obs["rows"]
                 if x["path"] == OK_PATH), 0)
    b404 = next((int(x["bytes"]) for x in obs["rows"]
                 if x["path"] == MISS_PATH), 0)
    s.append(("L5 字节数证据", b200 > 1000 and b404 > 0,
              "200 字节 %d（>1000）· 404 字节 %d（>0）" % (b200, b404)))
    return s


# ---------------------------------------------------------------------------
# 真腿：同一临时根起两次服务（默认档 / 开关档）
# ---------------------------------------------------------------------------

def _probe(proc, log_path, base):
    """发 3 个请求，返回日志全文。"""
    rk.http_get(base, OK_PATH)
    rk.http_get(base, MISS_PATH)
    rk.http_get(base, "/m/setup")
    time.sleep(0.8)
    try:
        return open(log_path, "rb").read().decode("utf-8", "replace")
    except OSError:
        return ""


def run_drill() -> int:
    print("== ACCESSLOG（I9 · 默认静默 + 开关可解析 + 数值准确）")
    tmp, _kind = rk.clone_root()
    quiet_lines = loud_lines = None
    rows, parse_bad, parse_good = [], [], 0
    try:
        # ---- 默认档 ----
        port = rk.free_port()
        base = "http://127.0.0.1:%d" % port
        proc, lp = rk.spawn(tmp, port)
        try:
            if not rk.wait_http(base, timeout=60):
                print(" 起服失败（默认档）")
                return 2
            qtext = _probe(proc, lp, base)
            qacc, _qbad = parse_lines(qtext)
            quiet_lines = len(qacc)
        finally:
            rk.stop(proc)

        # ---- 开关档 ----
        port2 = rk.free_port()
        base2 = "http://127.0.0.1:%d" % port2
        proc2, lp2 = rk.spawn(tmp, port2,
                              extra_env={"SESSIONHD_ACCESS_LOG": "1"})
        try:
            if not rk.wait_http(base2, timeout=60):
                print(" 起服失败（开关档）")
                return 2
            ltext = _probe(proc2, lp2, base2)
            rows, parse_bad = parse_lines(ltext)
            parse_good = len(rows)
            loud_lines = len(rows) + len(parse_bad)
        finally:
            rk.stop(proc2)

        obs = {"quiet_lines": quiet_lines, "loud_lines": loud_lines,
               "rows": rows, "parse_bad": parse_bad,
               "parse_good": parse_good}
        results = judge_obs(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nACCESSLOG：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def _mk_rows(status_ok="200", status_miss="404", b_ok=16919, b_miss=350):
    return [
        {"ip": "127.0.0.1", "ts": "09/Dec/2026 04:00:00",
         "method": "GET", "path": OK_PATH, "status": status_ok,
         "bytes": str(b_ok), "secs": "0.03"},
        {"ip": "127.0.0.1", "ts": "09/Dec/2026 04:00:00",
         "method": "GET", "path": MISS_PATH, "status": status_miss,
         "bytes": str(b_miss), "secs": "0.001"},
        {"ip": "127.0.0.1", "ts": "09/Dec/2026 04:00:01",
         "method": "GET", "path": "/m/setup", "status": "200",
         "bytes": "227592", "secs": "0.15"},
    ]


def selftest() -> int:
    good = {"quiet_lines": 0, "loud_lines": 3, "rows": _mk_rows(),
            "parse_bad": [], "parse_good": 3}
    cases = [
        ("正例全绿", dict(good), True),
        ("L1 默认档刷日志", dict(good, quiet_lines=2), False),
        ("L2 开关档无声", dict(good, loud_lines=0), False),
        ("L3 坏行混入", dict(good, parse_bad=["garbage line: ??",
                                             "another broken"]), False),
        ("L4 404 记成 200",
         dict(good, rows=_mk_rows(status_miss="200")), False),
        ("L5 字节为 0", dict(good, rows=_mk_rows(b_ok=0)), False),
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
