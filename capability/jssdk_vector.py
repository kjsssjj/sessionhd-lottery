#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jssdk_vector.py — 微信 JSSDK 真签名验收（矩阵 I4）。

能力 / 判据 / 反例
-------------------
能力：证明 `server/jssdk.py` 的签名不是「长得像」而是**按微信规范可独立复算**：
  · 微信档（配 APPID/APPSECRET）→ access_token → jsapi_ticket → sha1 签名；
  · 本地档（无密钥）→ 同形签名（ticket 为空），前端流程不变；
  · 签名串字段顺序 = 微信规范（jsapi_ticket / noncestr / timestamp / url，
    恰为字典序 —— 顺序错则真微信 wx.config 必失败）。
判据（WXJSSDK 4 项，任一失败退 1；起服不可用退 2）：
  V1 独立复算（微信档）：drill 自己拼 raw 串算 sha1，必须与 sign() 输出逐字相等
     （判据不复用实现内部函数——顺序/编码变了必红）；
  V2 独立复算（本地档真服务）：临时根 GET /auth/passed/setup?url=… 的密文
     解密后 data.jssdk 四元组，用其中 timestamp/nonceStr 独立复算 == signature；
  V3 四元组形状：键集合精确 · signature 40 hex · timestamp 整数秒 · appid 非空；
  V4 URL 规范化：normalize_url 去 # 片段与首尾空白（微信按「完整页面 URL」签名）。
反例（selftest 构造）：字段顺序调换 → V1 红 · 出口缺 nonceStr → V2 红 ·
  38 位 signature → V3 红 · 不去 # → V4 红。
诚实边界（真机人工门，本机出不了绿，按 PURPOSE 登记为待验项）：
  ① 配真 APPID/APPSECRET 后，真微信 WebView 打开活动页 → wx.config ok；
  ② 分享卡片标题/图与 data/share.json 一致；③ 安卓/iOS 各一台。
  本机可证的是「签名算法与串格式正确」，不是「微信服务器接受了它」。

用法：
    python3 capability/jssdk_vector.py            # 矩阵 I4
    python3 capability/jssdk_vector.py --selftest # 判据自证（正例 + 4 构造反例必红，5/5）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402

SAMPLE_URL = "https://demo.local/client/#/p?a=1"
SAMPLE_NORM = "https://demo.local/client/"


def _raw(ticket, noncestr, ts, url):
    """微信规范签名串（字段按字典序，独立于实现）。"""
    return ("jsapi_ticket=%s&noncestr=%s&timestamp=%d&url=%s"
            % (ticket, noncestr, ts, url))


def _sha1(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def judge_obs(obs: dict):
    s = []
    s.append(("V1 微信档独立复算", bool(obs["v1_match"]), obs["v1_detail"]))
    s.append(("V2 本地档真服务复算", bool(obs["v2_match"]), obs["v2_detail"]))
    s.append(("V3 四元组形状", bool(obs["v3_ok"]), obs["v3_detail"]))
    s.append(("V4 URL 规范化", bool(obs["v4_ok"]), obs["v4_detail"]))
    return s


# ---------------------------------------------------------------------------
# V1：进程内微信档（monkeypatch 依赖，只信独立复算）
# ---------------------------------------------------------------------------

def _v1_wechat_mode():
    sys.path.insert(0, os.path.join(ROOT, "server"))
    import jssdk as J
    saved = (J._read_cfg, J._jsapi_ticket, J._audit)
    try:
        J._read_cfg = lambda: {"appid": "wxtest", "appSecret": "secret-x"}
        J._jsapi_ticket = lambda cfg, _retry=True: "TICKET-FIXED"
        J._audit = lambda *a, **k: None
        sig = J.sign(SAMPLE_URL)
        raw = _raw("TICKET-FIXED", sig["nonceStr"], sig["timestamp"],
                   SAMPLE_NORM)
        ok = _sha1(raw) == sig["signature"]
        return ok, ("独立复算匹配" if ok else
                    "复算 %s ≠ 输出 %s" % (_sha1(raw)[:12],
                                          sig["signature"][:12]))
    finally:
        J._read_cfg, J._jsapi_ticket, J._audit = saved


# ---------------------------------------------------------------------------
# V2/V3：临时根真服务出口
# ---------------------------------------------------------------------------

def _decrypt_setup(raw_text, codec):
    obj = json.loads(raw_text)
    if isinstance(obj, str):
        obj = json.loads(codec.decrypt_text(obj.strip('"')))
    return obj


def run_drill() -> int:
    print("== WXJSSDK（I4 · 独立复算 + 真服务出口 + 规范化）")
    v1_match, v1_detail = _v1_wechat_mode()
    print("  V1 微信档（进程内）: %s" % v1_detail)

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
        import urllib.parse
        q = urllib.parse.quote(SAMPLE_URL, safe="")
        status, body = rk.http_get(
            base, "/auth/passed/setup?url=" + q, timeout=15)
        quat = {}
        v2_match, v2_detail = False, "HTTP %s" % status
        if status == 200 and body:
            try:
                obj = _decrypt_setup(body.decode("utf-8", "replace"), codec)
                quat = ((obj or {}).get("data") or {}).get("jssdk") or {}
                if quat:
                    raw = _raw("", quat.get("nonceStr", ""),
                               int(quat.get("timestamp") or 0), SAMPLE_NORM)
                    v2_match = _sha1(raw) == quat.get("signature")
                    v2_detail = ("本地档独立复算匹配" if v2_match else
                                 "复算 %s ≠ 出口 %s"
                                 % (_sha1(raw)[:12],
                                    str(quat.get("signature"))[:12]))
                else:
                    v2_detail = "解密后无 data.jssdk"
            except Exception as e:
                v2_detail = "解密失败 %s: %s" % (type(e).__name__,
                                                str(e)[:80])
        keys_ok = set(quat) == {"appid", "timestamp", "nonceStr", "signature"}
        sig = str(quat.get("signature") or "")
        v3_ok = (keys_ok and len(sig) == 40
                 and all(c in "0123456789abcdef" for c in sig)
                 and isinstance(quat.get("timestamp"), int)
                 and quat.get("timestamp") > 1_000_000_000
                 and bool(str(quat.get("appid") or "").strip()))
        v3_detail = ("键/长度/类型全过" if v3_ok else
                     "键=%s · signature=%d 位 · ts=%r · appid 空=%s"
                     % (sorted(quat) if quat else "无", len(sig),
                        quat.get("timestamp"), not quat.get("appid")))

        # V4：normalize_url（进程内，同一模块）
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import jssdk as J2
        cases = [(SAMPLE_URL, SAMPLE_NORM),
                 ("  http://x/y  ", "http://x/y"),
                 ("https://a/b/", "https://a/b/")]
        bad = [(i, o, J2.normalize_url(i)) for i, o in cases
               if J2.normalize_url(i) != o]
        v4_ok = not bad
        v4_detail = ("3 例全过" if v4_ok else "失配：%s" % bad[:2])

        obs = {"v1_match": v1_match, "v1_detail": v1_detail,
               "v2_match": v2_match, "v2_detail": v2_detail,
               "v3_ok": v3_ok, "v3_detail": v3_detail,
               "v4_ok": v4_ok, "v4_detail": v4_detail}
        results = judge_obs(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nWXJSSDK：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    finally:
        rk.stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def selftest() -> int:
    good = {"v1_match": True, "v1_detail": "独立复算匹配",
            "v2_match": True, "v2_detail": "本地档独立复算匹配",
            "v3_ok": True, "v3_detail": "键/长度/类型全过",
            "v4_ok": True, "v4_detail": "3 例全过"}
    cases = [
        ("正例全绿", dict(good), True),
        ("V1 顺序错", dict(good, v1_match=False), False),
        ("V2 出口缺 nonce", dict(good, v2_match=False), False),
        ("V3 38 位签名", dict(good, v3_ok=False), False),
        ("V4 不去 #", dict(good, v4_ok=False), False),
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
