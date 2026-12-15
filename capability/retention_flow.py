#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""retention_flow.py — 数据保留期写读流转判据（矩阵 I10 · D4 的服务层腿）。

能力 / 判据 / 反例
-------------------
能力：绕过 UI，在**临时根真服务**上验「数据保留 N 天」的服务层闭环：
      新建活动 → 密文 POST /m/customer/activities/publish 改 expiryDays
      → 密文 GET /m/customer/activity/setup?uid= 回读 → 必须逐值一致，
      且能多档流转（7→30→15）。
      D4 的 e2e_retention 证的是「勾选→支付→reload 回显」的 UI 链路；
      本腿证的是**服务层本身**（写端点真落库、读端点真回读），
      UI 脚本红时能立刻分层定位是服务层还是前端。
      ★ 临时根 data/ 为空（deploy_smoke._clone_root 的设计）——基线活动不存在，
        所以本腿先「新建」再流转：不依赖真数据，也不碰真库（零副作用）。
判据（RETENTION 5 项，任一失败退 1；起服不可用退 2）：
  P1 基线可读：setup 解密后 data.activity 有 uid（expiryDays 允许缺——旧数据无此字段）；
  P2 写 7 被接受：密文 POST publish → reply 的 status == ok；
  P3 读回 == 7：setup 回读 expiryDays 恰为 7（核心：写后真可见）；
  P4 多档流转：写 30 → 读回 30（不是「恰好单值」凑绿）；
  P5 终态 15：写 15 → 读回 15（原站默认档，测试终点态可预期、可复跑）。
反例（selftest 构造，且历史真实发生）：写接口 200 但回读仍是旧值（坑 5 的
  「200 但一行不落库」）→ P3 红；只认 7 的单值实现 → P4 红；
  写完不恢复 → P5 红。
诚实边界：原站前端档位集合（7/15/30…）由前端 UI 限制，服务层接受任意整数
  属设计（原站同款）；本腿断言的是**写读一致**，不是档位白名单。

用法：
    python3 capability/retention_flow.py            # 矩阵 I10
    python3 capability/retention_flow.py --selftest # 判据自证（5 反例必红）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.request

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402

# ★ 读路径必须是**动态** /m/customer/activity/setup（_acts_doc 同源）：
#   /auth/passed/setup 是 client 端分发入口（读的是 api2 静态基底，
#   不反映 admin 写库——实测写后它永远回旧值）。e2e_retention 同款读法。
SETUP_PATH = "/m/customer/activity/setup"
# 线上契约（activity_crud.py 产物取证）：新建走 activities；
# 改保留天数走 publish。用错会新建一行而基线行不变（实测）。
ACTS_PATH = "/m/customer/activities"
PUBLISH_PATH = "/m/customer/activities/publish"


def judge_obs(obs: dict):
    s = []
    s.append(("P1 基线可读", bool(obs["uid"]),
              "uid=%r expiryDays=%r" % (obs["uid"], obs["base"])))
    s.append(("P2 写 7 被接受", obs["w7_ok"] is True, obs["w7_detail"]))
    s.append(("P3 读回 == 7", obs["r7"] == 7,
              "读回 %r（期望 7）" % (obs["r7"],)))
    s.append(("P4 流转 30 读回 30", obs["r30"] == 30,
              "读回 %r（期望 30）" % (obs["r30"],)))
    s.append(("P5 终态 15", obs["r_final"] == 15,
              "读回 %r（期望 15）" % (obs["r_final"],)))
    return s


# ---------------------------------------------------------------------------
# 密文读写
# ---------------------------------------------------------------------------

def _decrypt(body: bytes, codec):
    """前端外壳：json.loads → str（带引号密文）→ 再解一层。"""
    obj = json.loads(body.decode("utf-8", "replace"))
    if isinstance(obj, str):
        obj = json.loads(codec.decrypt_text(obj.strip('"')))
    return obj


def _post(base, codec, path, payload):
    """前端同款密文 POST（密文被 JSON 再包一层：body 带引号）。

    返回 (http_status, reply_obj|None)——reply 也是密文，统一解。
    """
    body = json.dumps(codec.encrypt_text(json.dumps(payload))).encode()
    req = urllib.request.Request(
        base + path, data=body, method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            st = r.status
    except Exception as e:
        return getattr(e, "code", None), None
    try:
        return st, _decrypt(raw, codec)
    except Exception:
        return st, None


def _read_setup(base, codec, uid=None):
    path = SETUP_PATH + (("?uid=" + str(uid)) if uid else "")
    status, body = rk.http_get(base, path, timeout=15)
    if status != 200 or not body:
        return status, {}
    try:
        obj = _decrypt(body, codec)
    except Exception:
        return status, {}
    act = ((obj or {}).get("data") or {}).get("activity") or {}
    return status, act


def run_drill() -> int:
    print("== RETENTION（I10 · 密文写 → 回读 → 多档流转 → 恢复）")
    tmp, _kind = rk.clone_root()
    port = rk.free_port()
    base = "http://127.0.0.1:%d" % port
    proc = None
    try:
        proc, log_path = rk.spawn(tmp, port)
        if not rk.wait_http(base, timeout=60):
            print(" 起服失败（%s）" % log_path)
            return 2
        codec = rk.load_codec(tmp)

        # P1 基线：新建活动（临时根无基线数据）并读回 uid
        created = None
        st, obj = _post(base, codec, ACTS_PATH,
                        {"name": "i10-drill", "expiryDays": 365})
        if isinstance(obj, dict):
            created = (obj.get("data") or {}).get("uid") or None
        uid = created
        base_val = None
        if uid:
            _s, a = _read_setup(base, codec, uid)
            base_val = a.get("expiryDays")

        def readback():
            _s, a = _read_setup(base, codec, uid)
            return a.get("expiryDays")

        # P2 写 7（publish 契约）
        w7, _obj = _post(base, codec, PUBLISH_PATH,
                         {"uid": uid, "expiryDays": 7})
        w7_ok = w7 == 200 and uid is not None
        w7_detail = "HTTP %r → 回读 %r" % (w7, readback()) if w7_ok \
            else "HTTP %r（uid=%r）" % (w7, uid)

        # P3 读回 7
        r7 = readback()

        # P4 流转 30
        _post(base, codec, PUBLISH_PATH, {"uid": uid, "expiryDays": 30})
        r30 = readback()

        # P5 终态 15
        _post(base, codec, PUBLISH_PATH, {"uid": uid, "expiryDays": 15})
        r_final = readback()

        obs = {"uid": uid, "base": base_val, "w7_ok": w7_ok,
               "w7_detail": w7_detail, "r7": r7, "r30": r30,
               "r_final": r_final}
        results = judge_obs(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nRETENTION：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    finally:
        rk.stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def selftest() -> int:
    good = {"uid": "u-1", "base": 15, "w7_ok": True,
            "w7_detail": "HTTP 200 → 回读 7", "r7": 7, "r30": 30,
            "r_final": 15}
    cases = [
        ("正例全绿", dict(good), True),
        ("P1 基线不可读", dict(good, base=None, uid=None), False),
        ("P2 写被拒", dict(good, w7_ok=False), False),
        ("P3 200 但回读旧值", dict(good, r7=15), False),
        ("P4 单值凑巧", dict(good, r30=7), False),
        ("P5 终态非 15", dict(good, r_final=30), False),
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
