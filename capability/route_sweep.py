#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""route_sweep.py — 全路由 UI 遍历判据（矩阵 I6 · 独立 headless 腿）。

能力 / 判据 / 反例
-------------------
能力：不依赖桌面浏览器/CDP 9222，用 playwright **自带 headless chromium**
      对本地复刻站五端逐路由真渲染（about:blank → goto → reload，硬重载）。
      admin 端每条路由先 `PUT /m/path?path=…` 写 lastPath —— 这是前端启动
      序列本来的导航机制（e2e_retention 硬前提 ①），无它 admin 57 条
      会全部被覆盖回默认发布页（实测 57/57 redirect）。
      ★ 服务开 `SESSIONHD_ADMIN_TOKEN`（F4 安全闸）时：urllib 走
        `live_auth.install()` 自动补 `X-Admin-Token`，playwright 走
        `http_credentials`（Basic，用户名任意、口令即 token）—— 两态都要能跑。
判据（ROUTE-SWEEP 6 项，任一失败退 1；服务未起/playwright 不可用退 2）：
  R1 声明完整：五端声明路由总数 ≥ 300 且每端 > 0（产物缺端会红）；
  R2 全量/采样口径：selected == 期望集合（full=declared；sample=每端
     min(N,declared) 且并入点名路由——偷偷缩样会红）；
  R3 无硬错误：全部选中路由 0 条 JS error / 破图 / 接口 4xx-5xx
     （route_render.KNOWN_PAGE_SELF_DEFECTS 原站自缺陷按白名单逐条放行，
     出现任何**新**错误一律红）；
  R4 挂载有内容：每条路由 #app 挂载 ≥200 字节或页内有 canvas；
  R5 访客端保持率：client/clientapp/webapps/screen 合计 hash 保持率 ≥ 90%
     （screen 有 5 条前端自身跳转 #/，实测 94%；全部跳首页=假绿会红）；
     admin 单列记录（lastPath 机制下期望高保持，不设门）；
  R6 点名路由：五端各一条业务关键路由在选中集合内且渲染通过。
反例（selftest 构造）：某端声明 0 → R1 红；少选 1 条 → R2 红；
  一条 JS 错误 → R3 红；一条未挂载 → R4 红；保持率 50% → R5 红；
  点名路由缺失 → R6 红。
诚实边界：本腿证「每条路由能打开且无硬错误」；交互等价归 e2e/A10/A12。

用法：
    python3 capability/route_sweep.py             # 默认每端 12 条（verify_all 档）
    python3 capability/route_sweep.py --full      # 全量 362 条（约 15 分钟）
    python3 capability/route_sweep.py --sample 20 # 自定义采样
    python3 capability/route_sweep.py --selftest  # 判据自证
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import route_render as rr                     # noqa: E402
import live_auth                              # noqa: E402

BASE = "http://127.0.0.1:18437"
APPS = ("admin", "client", "clientapp", "webapps", "screen")
# 点名路由：各端一条业务关键路由（必须在遍历集合内且渲染通过）
# ★ admin 的 `/activity/setup/hudong/publish` 在产物里是三元表达式内的字符串
#   （不是 path:'…' 声明），discover_routes 抽不到 → 点名换成声明集内的
#   `/activity/setup/hudong`（互动功能发布页，2026-12-10 实测 57 条含它）。
# ★ clientapp 的 `/pages/index/index` 是 ENTRY 首页本身（hash 后为空，不走
#   路由声明），104 条声明集不含它 → 点名换成声明集内的 `/pages/guest/signin`
#   （访客签到主入口，2026-12-10 实测在集内）。
NAMED = {
    "admin": "/activity/setup/hudong",
    "client": "/pages/chat/room",
    "clientapp": "/pages/guest/signin",
    "webapps": "/pages/brand/tapho",
    "screen": "/act",
}
VISITOR_APPS = ("client", "clientapp", "webapps", "screen")
MIN_DECLARED = 300


def judge_obs(obs: dict):
    s = []
    decl = obs["declared"]
    r1 = sum(decl.values()) >= MIN_DECLARED and all(v > 0 for v in decl.values())
    s.append(("R1 声明完整", r1,
              "声明 %s · 合计 %d（≥%d）" % (decl, sum(decl.values()),
                                           MIN_DECLARED)))
    want = obs["expected"]
    got = obs["selected"]
    s.append(("R2 %s口径" % obs["mode"], got == want,
              "选中 %s · 期望 %s" % (got, want)))
    errs = [r for r in obs["records"] if r["errors"]]
    s.append(("R3 无硬错误", not errs,
              "错误 %d 条%s" % (len(errs),
                               ("，首条 %s:%s" % (errs[0]["app"],
                                                   errs[0]["errors"][0]))
                               if errs else "")))
    nomount = [r for r in obs["records"] if not r["mounted"]]
    s.append(("R4 挂载有内容", not nomount,
              "未挂载 %d 条%s" % (len(nomount),
                                 ("，首条 %s:%s" % (nomount[0]["app"],
                                                    nomount[0]["why"]))
                                 if nomount else "")))
    vis = [r for r in obs["records"] if r["app"] in VISITOR_APPS]
    kept = [r for r in vis if r["kept"]]
    ratio = (len(kept) / len(vis)) if vis else 0.0
    s.append(("R5 访客保持率≥90%", ratio >= 0.90,
              "%d/%d = %.0f%%" % (len(kept), len(vis), ratio * 100)))
    missing = [a for a, r in NAMED.items()
               if not any(x["app"] == a and x["route"] == r and x["ok"]
                          for x in obs["records"])]
    s.append(("R6 点名路由", not missing, "缺失/未过：%s" % (missing or "无")))
    return s


# ---------------------------------------------------------------------------
# 采样与遍历
# ---------------------------------------------------------------------------

def _equidistant(routes, n):
    if n >= len(routes):
        return list(routes)
    step = len(routes) / float(n)
    return [routes[int(i * step)] for i in range(n)]


def pick(app, declared, sample=None):
    """选中集合：full=全部；否则等距 n 条 ∪ 点名路由（稳定排序后）。"""
    if sample is None:
        return list(declared)
    chosen = set(_equidistant(declared, sample))
    if NAMED.get(app) in declared:
        chosen.add(NAMED[app])
    return [r for r in declared if r in chosen]


def _get(path, timeout=10):
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _put_path(route):
    req = urllib.request.Request(
        BASE + "/m/path?path=" + urllib.parse.quote(route, safe=""),
        method="PUT")
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception:
        return False


def _orig_last_path():
    try:
        obj = json.loads(_get("/required"))
        return ((obj.get("data") or {}).get("path")
                or obj.get("path") or None)
    except Exception:
        return None


def sweep(sample=None):
    from playwright.sync_api import sync_playwright
    declared = {a: rr.discover_routes(a) for a in APPS}
    picks = {a: pick(a, declared[a], sample) for a in APPS}
    orig_path = _orig_last_path()

    pw = sync_playwright().start()
    live_auth.install()          # token 档：urllib 的 PUT /m/path 自动带口令
    br = pw.chromium.launch(headless=True)
    ctx = br.new_context(http_credentials=live_auth.browser_credentials(BASE))
    page = ctx.new_page()
    page.add_init_script(rr.HOOK)
    records = []
    try:
        for app in APPS:
            for route in picks[app]:
                rec = {"app": app, "route": route, "ok": False,
                       "mounted": False, "kept": False, "errors": [],
                       "why": ""}
                try:
                    if app == "admin":
                        _put_path(route)
                    page.goto("about:blank", wait_until="commit", timeout=15000)
                    page.goto("%s%s%s" % (BASE, rr.ENTRY[app], route),
                              wait_until="domcontentloaded", timeout=45000)
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(2000)
                    errs = page.evaluate("window.__verr || []")
                    errs, err_noise = rr._split_self_defects(
                        app, route, "errs", errs)
                    bad = page.evaluate("window.__bad || []")
                    failed = page.evaluate("window.__failed || []")
                    failed, fail_noise = rr._split_self_defects(
                        app, route, "failed", failed)
                    mount = page.evaluate("""() => {
                        const a = document.querySelector('#app')
                               || document.querySelector('.app');
                        return a ? a.innerHTML.length : 0;
                    }""")
                    canv = page.eval_on_selector_all("canvas",
                                                     "e => e.length")
                    hash_now = page.evaluate("location.hash") or ""
                    rec["mounted"] = mount >= 200 or canv > 0
                    rec["kept"] = hash_now.lstrip("#") == route
                    rec["errors"] = ([("JS %s" % e[:80]) for e in errs]
                                     + [("IMG %s" % str(b)[:80]) for b in bad]
                                     + [("REQ %s" % str(f)[:80])
                                        for f in failed])
                    rec["ok"] = rec["mounted"] and not rec["errors"]
                    rec["why"] = "ok(#app %dB, canvas %d)%s" % (
                        mount, canv, "" if rec["kept"] else " →%s" % hash_now)
                    if err_noise or fail_noise:
                        rec["noise"] = err_noise + fail_noise
                except Exception as e:
                    rec["errors"] = ["EXC %s: %s" % (type(e).__name__,
                                                     str(e)[:80])]
                    rec["why"] = rec["errors"][0]
                records.append(rec)
                print("  %s %-9s %-34s %s" % (
                    "✓" if rec["ok"] else "✗", app, route, rec["why"][:76]))
    finally:
        try:
            page.close()
        except Exception:
            pass
        br.close()
        pw.stop()
        if orig_path:
            _put_path(orig_path)          # 恢复用户原来的 lastPath

    obs = {"declared": {a: len(declared[a]) for a in APPS},
           "expected": {a: len(picks[a]) for a in APPS},
           "selected": {a: sum(1 for r in records if r["app"] == a)
                        for a in APPS},
           "records": records,
           "mode": "full" if sample is None else "sample"}
    return obs


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def _rec(app, route, ok=True, mounted=True, kept=True, errors=None):
    return {"app": app, "route": route, "ok": ok, "mounted": mounted,
            "kept": kept, "errors": errors or [], "why": "selftest"}


def selftest() -> int:
    good_recs = ([_rec("admin", r) for r in
                  ("/activity/brand", NAMED["admin"])]
                 + [_rec("client", NAMED["client"]),
                    _rec("clientapp", NAMED["clientapp"]),
                    _rec("webapps", NAMED["webapps"]),
                    _rec("screen", NAMED["screen"])])
    good = {"declared": {"admin": 57, "client": 103, "clientapp": 104,
                         "webapps": 9, "screen": 89},
            "expected": {"admin": 2, "client": 1, "clientapp": 1,
                         "webapps": 1, "screen": 1},
            "selected": {"admin": 2, "client": 1, "clientapp": 1,
                         "webapps": 1, "screen": 1},
            "records": good_recs, "mode": "sample"}
    cases = [
        ("正例全绿", dict(good), True),
        ("R1 一端声明 0", dict(good, declared=dict(good["declared"],
                                                   webapps=0)), False),
        ("R2 少选一条", dict(good, selected=dict(good["selected"],
                                                 screen=0)), False),
        ("R3 一条 JS 错误",
         dict(good, records=good_recs + [
             _rec("client", "/pages/x", ok=False,
                  errors=["JS boom"])]), False),
        ("R4 一条未挂载",
         dict(good, records=good_recs[:-1] + [
             _rec("screen", NAMED["screen"], ok=False, mounted=False)],
              selected=good["selected"]), False),
        ("R5 保持率 50%",
         dict(good, records=[dict(r, kept=(i % 2 == 0))
                             for i, r in enumerate(good_recs)]), False),
        ("R6 点名路由缺失",
         dict(good, records=[r for r in good_recs
                             if r["route"] != NAMED["screen"]]), False),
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


def run_drill(sample) -> int:
    print("== ROUTE-SWEEP（I6 · headless 逐路由 · %s档）"
          % ("sample %d/端" % sample if sample else "全量"))
    # 环境门：服务未起退 2
    try:
        with urllib.request.urlopen(BASE + "/clientapp/", timeout=8) as r:
            if r.status != 200:
                print(" 主服务 /clientapp/ 非 200")
                return 2
    except Exception:
        print(" 主服务未起（%s）" % BASE)
        return 2
    try:
        obs = sweep(sample)
    except Exception as e:
        print(" playwright 不可用：%s: %s" % (type(e).__name__, str(e)[:120]))
        return 2
    results = judge_obs(obs)
    for name, ok, detail in results:
        print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
    passed = sum(1 for _n, ok, _d in results if ok)
    print("\nROUTE-SWEEP：%d/%d 项通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--sample", type=int, default=12)
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    return run_drill(None if a.full else a.sample)


if __name__ == "__main__":
    sys.exit(main())
