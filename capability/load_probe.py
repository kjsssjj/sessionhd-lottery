#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""load_probe.py — 容量/并发探针 + 计量（矩阵 F2）。

能力 / 判据 / 反例
-------------------
能力：对「密文签到」这条**真实写链路**做 N 并发压测，并给出可证伪的
容量判据 —— 不是「服务没崩」就算过，而是「每一份并发压力都变成了一行库
记录、一帧屏幕广播」。

判据（judge 五项，全过才绿）
  L1 HTTP 成功率：N 个密文 POST /weixin/guest/signin/do 全部 200。
  L2 落库完整性：guest 行数增量 == HTTP 成功数（防「200 空壳」，C7 同款病）。
  L3 错误数：无连接错误 / 超时 / 非 200。
  L4 P95 延迟：≤ 阈值（默认 2000ms，实测基线见 docs/CAPACITY.md）。
  L5 WS 帧覆盖：K 路屏幕订阅，每路收到的 guest.signin.create 帧数
     == 成功签到数（签到必须实时上墙，不能压测下丢广播）。

反例（selftest 构造，任一不翻红即判据失效）：
  · 落库 99/100（完整率 99%）→ L2 必红；
  · P95 2500ms（阈值 2000）→ L4 必红；
  · WS 第二路少 1 帧 → L5 必红；
  · 2 个连接错误 → L3 必红；
  · HTTP 全 200 但落库 0（镜像遮蔽形态）→ L2 必红。

诚实边界：单机基线，不是集群容量；N 超过 500 时并发工上限压到 500，
按「请求量档」计（报告里 concurrency 字段如实标注）。
"""
from __future__ import annotations

import importlib.util
import json
import math
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SIGNIN_PATH = "/weixin/guest/signin/do"
WS_PATH = "/ws/screen/communication"
DEFAULT_P95_MS = 2000.0


# ---------------------------------------------------------------------------
# 基础设施
# ---------------------------------------------------------------------------

def load_codec(path: str):
    """从被压测的克隆里加载 sxhd/crypto.py（不用本仓库的副本）。"""
    spec = importlib.util.spec_from_file_location("load_probe_crypto", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def guest_count(db: str):
    """只读打开 guest 表；库/表不存在返回 None（不建库、不写）。"""
    import os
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


def _p95(xs):
    if not xs:
        return None
    ys = sorted(xs)
    k = max(0, int(math.ceil(0.95 * len(ys))) - 1)
    return ys[k]


def _dec(codec, raw):
    if raw == "heart":
        return None
    try:
        return json.loads(codec.decrypt_text(raw))
    except Exception:
        return None


class _WsCounter(threading.Thread):
    """一路屏幕 WS 订阅：数 guest.signin.create 帧。"""

    def __init__(self, url: str, codec):
        super().__init__(daemon=True)
        self.url = url
        self.codec = codec
        self.count = 0
        self.err = None
        self.ready = threading.Event()
        self._stop_evt = threading.Event()      # ★ 不能叫 _stop：Thread 内部有同名方法
        self.ws = None

    def run(self):
        try:
            import websocket
            self.ws = websocket.create_connection(self.url, timeout=10)
            self.ready.set()
            while not self._stop_evt.is_set():
                self.ws.settimeout(1.0)
                try:
                    raw = self.ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception:
                    break
                m = _dec(self.codec, raw)
                if m and m.get("router") == "guest.signin.create":
                    self.count += 1
        except Exception as e:
            self.err = "%s: %s" % (type(e).__name__, str(e)[:100])
            self.ready.set()
        finally:
            try:
                if self.ws is not None:
                    self.ws.close()
            except Exception:
                pass

    def stop(self):
        self._stop_evt.set()
        self.join(timeout=3)


# ---------------------------------------------------------------------------
# 压测本体
# ---------------------------------------------------------------------------

def run_probe(base: str, crypto_path: str, db_path: str, n: int,
              ws_channels: int = 2, timeout: float = 30.0,
              max_workers: int = 0) -> dict:
    """起 K 路 WS 订阅后并发打 N 个密文签到，返回计量结果。

    max_workers<=0 表示并发工 = n；n>500 时调用方可传 500（请求量档）。
    """
    codec = load_codec(crypto_path)
    ws_url = base.replace("http://", "ws://") + WS_PATH
    counters = [_WsCounter(ws_url, codec) for _ in range(ws_channels)]
    for c in counters:
        c.start()
    for c in counters:
        c.ready.wait(10)

    db_before = guest_count(db_path)
    tag = "cap-%d" % (int(time.time()) % 100000)

    def one(i):
        name = "%s-%d" % (tag, i)
        body = codec.encrypt_text(json.dumps(
            {"realName": name, "checkedPrivacy": True}))
        t0 = time.time()
        code, err = 200, ""
        try:
            req = urllib.request.Request(
                base + SIGNIN_PATH, data=body.encode(), method="POST",
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                code = r.status
                r.read()
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                e.read()
            except Exception:
                pass
            err = "HTTP %s" % code
        except Exception as e:
            code = None
            err = "%s: %s" % (type(e).__name__, str(e)[:100])
        return code, (time.time() - t0) * 1000.0, err

    workers = n if max_workers <= 0 else min(n, max_workers)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        raw = list(ex.map(one, range(n)))

    http_ok = sum(1 for c, _dt, _e in raw if c == 200)
    latencies = [dt for c, dt, _e in raw if c == 200]
    errors = [e for c, _dt, e in raw if c != 200 and e]

    # WS 帧收敛：广播发生在签到响应返回前，这里只需等客户端读缓冲排空。
    expect = http_ok
    deadline = time.time() + 20.0
    while time.time() < deadline:
        if all(c.count >= expect for c in counters):
            break
        time.sleep(0.2)
    time.sleep(1.0)                       # 收尾：最后几帧可能在途
    frames = [c.count for c in counters]
    for c in counters:
        c.stop()
    ws_errs = [c.err for c in counters if c.err]
    errors.extend(ws_errs)

    db_after = guest_count(db_path)
    return {"sent": n, "http_ok": http_ok, "errors": errors,
            "db_before": db_before, "db_after": db_after,
            "latencies": latencies, "ws_channels": ws_channels,
            "ws_frames": frames, "ws_errs": ws_errs,
            "concurrency": workers}


# ---------------------------------------------------------------------------
# 判据
# ---------------------------------------------------------------------------

def judge(res: dict, n: int, p95_limit_ms: float = DEFAULT_P95_MS):
    """五项判据；返回 [(名字, ok, 证据行)]。"""
    out = []
    ok_http = res.get("http_ok", 0)
    out.append(("L1 HTTP 成功率", ok_http == n,
                "%d/%d（%.0f%%）" % (ok_http, n, 100.0 * ok_http / n if n else 0)))

    before, after = res.get("db_before"), res.get("db_after")
    delta = (after - before) if (after is not None and before is not None) else None
    out.append(("L2 落库完整性", delta is not None and delta == ok_http,
                "guest 增量 %s / HTTP 成功 %d（%s -> %s）"
                % ("?" if delta is None else delta, ok_http, before, after)))

    errs = res.get("errors") or []
    out.append(("L3 错误数", not errs,
                "0 个" if not errs else "%d 个：%s" % (len(errs), "; ".join(errs[:4]))))

    p95 = _p95(res.get("latencies") or [])
    out.append(("L4 P95 延迟", p95 is not None and p95 <= p95_limit_ms,
                "%s ≤ %dms" % ("无样本" if p95 is None else "%.0fms" % p95,
                               int(p95_limit_ms))))

    frames = res.get("ws_frames") or []
    k = res.get("ws_channels", 0)
    ok_ws = (k > 0 and len(frames) == k
             and all(f == ok_http for f in frames))
    out.append(("L5 WS 帧覆盖", ok_ws,
                "%d 路各 %s 帧 / 成功 %d" % (k, frames, ok_http)))
    return out


def selftest() -> int:
    """构造结果喂 judge：正例全绿、每条反例精准翻红（否则判据是假的）。"""
    print("== LOAD-PROBE SELFTEST（judge 反例自证）")
    good = {"sent": 100, "http_ok": 100, "errors": [],
            "db_before": 0, "db_after": 100,
            "latencies": [50.0] * 100, "ws_channels": 2,
            "ws_frames": [100, 100], "ws_errs": []}
    lat98 = [50.0] * 98
    cases = [
        ("完美结果（正例）", good, set()),
        ("落库 99/100（完整率 99%）", dict(good, db_after=99), {"L2"}),
        ("P95 2500ms（阈值 2000）", dict(good, latencies=[2500.0] * 100), {"L4"}),
        ("WS 第二路少 1 帧", dict(good, ws_frames=[100, 99]), {"L5"}),
        ("2 个连接错误", dict(good, http_ok=98, db_after=98, latencies=lat98,
                              ws_frames=[98, 98],
                              errors=["TimeoutError: t", "ConnectionResetError: r"]),
         # 硬失败必然同时拉低成功率（L1）并计入错误数（L3）—— 有意冗余，防单一判据失效
         {"L1", "L3"}),
        ("HTTP 全 200 但落库 0（镜像遮蔽）", dict(good, db_after=0), {"L2"}),
    ]
    passed = 0
    for title, res, must_red in cases:
        judged = judge(res, 100, 2000.0)
        reds = {name.split()[0] for name, ok, _d in judged if not ok}
        ok = reds == must_red
        detail = "红=%s 期望=%s" % (sorted(reds) or "无", sorted(must_red) or "无")
        print("%s %-34s %s" % ("PASS" if ok else "FAIL", title, detail))
        passed += 1 if ok else 0
    print("\nSELFTEST：%d/%d 项通过" % (passed, len(cases)))
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    import sys
    sys.exit(selftest())
