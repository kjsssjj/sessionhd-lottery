# -*- coding: utf-8 -*-
"""
sessionhd 互动配置 · Playwright 驱动器

为什么用它（而不是 browser_harness）：
  - launch_persistent_context 保住登录态（该站 token 在 httpOnly cookie `sid` 里，
    document.cookie 读不到，普通新标签页也带不过来）
  - channel="chrome" 用真 Chrome 内核 —— 只有它能解开 macOS Keychain 加密的 cookie
  - page.on("response") 抓全部接口 —— 102 项的后端接口一次采集完
  - 循环 102 条路由，逐页抽取 + 截图，不会像 SPA 那样中途把选择器清掉

用法:
  python3 playwright_sessionhd.py probe          # 验证登录态是否已带过来
  python3 playwright_sessionhd.py routes         # 抽取 102 项路由图
  python3 playwright_sessionhd.py capture-apis   # 循环 102 条，抓全部接口
  python3 playwright_sessionhd.py one <slug>     # 单页勘察 + 截图
"""
# 迁移说明（2026-12-06）：原 `scripts/playwright_sessionhd.py` 整体迁入本文件
# （单一职责：sessionhd 的持久化浏览器会话）。原脚本变 CLI shim；
# main() 打印的 __doc__ 与本模块 docstring 逐字一致，用法输出不变。
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

# Patchright = Playwright 的 drop-in 替换（2026 基准：headed 100% 通过率）。
# 它补掉了 Playwright 的 CDP 泄漏（Runtime.enable / Target.setAutoAttach），
# 而其他一切（launch_persistent_context / channel="chrome" / page.on）完全不变。
from patchright.sync_api import sync_playwright

HOME = Path.home()
CHROME_SRC = HOME / "Library/Application Support/Google/Chrome/Profile 1"
WORK = HOME / ".hermes/cache/scratch/pw-sessionhd"
PROFILE = WORK / "profile"
OUT = Path("/Users/mac/sessionhd-rebuild/data")
SHOTS = WORK / "shots"
BASE = "https://www.sessionhd.com/customer/index.html"
HASH_HUDONG = "#/activity/setup/hudong"


def clone_profile(force=False):
    """把用户 Chrome 的 Profile 1 复制一份 —— 不锁、不动用户在用的那份。

    注意 skip 集合：**IndexedDB / Service Worker / File System 不能排除**。
    该站的登录态除了 httpOnly cookie `sid`，还有一部分在站点自己的存储里；
    早先排除 IndexedDB 导致「cookie 在、页面却判定未登录」。
    这里只排除纯缓存目录 —— 它们可重建，且占空间最大。
    """
    if PROFILE.exists() and not force:
        return PROFILE
    PROFILE.mkdir(parents=True, exist_ok=True)
    skip = {"Cache", "Code Cache", "GPUCache",
            "DawnGraphiteCache", "DawnWebGPUCache",
            "GrShaderCache", "ShaderCache", "component_crx_cache"}
    cmd = ["rsync", "-a", "--delete"]
    for s in sorted(skip):
        cmd += ["--exclude", s]
    cmd += [str(CHROME_SRC) + "/", str(PROFILE) + "/"]
    subprocess.run(cmd, check=True, capture_output=True)
    return PROFILE


STATE = WORK / "state.json"
FRESH = WORK / "headless-profile"      # 干净 profile，只放 storage_state


def launch(pw, headless=True, use_user_profile=False):
    """默认 headless + storage_state（干净 context）—— 不抢屏幕、不碰用户 Chrome。

    - 有 state.json 且不是 login：`browser.launch()` + `new_context(storage_state=...)`
      （`launch_persistent_context` 不支持 storage_state，所以走这条路）
    - login：用用户 profile 副本 + 可见窗口，好让用户在自己的登录态基础上操作
    """
    if use_user_profile:
        return pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE),
            channel="chrome",          # 真 Chrome 内核 → 能解 Keychain 加密的 cookie
            headless=False,
            viewport={"width": 1600, "height": 1000},
            args=["--disable-blink-features=AutomationControlled"],
        )

    browser = pw.chromium.launch(
        channel="chrome",
        headless=headless,
        args=["--disable-blink-features=AutomationControlled"],
    )
    kw = {"viewport": {"width": 1600, "height": 1000}}
    if STATE.exists():
        kw["storage_state"] = str(STATE)
    return browser.new_context(**kw)


def save_state(ctx):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    ctx.storage_state(path=str(STATE))
    print(f"✓ 登录态已存 {STATE} —— 以后所有命令都免登录")


def cmd_login(pw, phone):
    """一次性：打开可见窗口，手机号我填，口令由用户在窗口里输。之后永久免登录。"""
    ctx = launch(pw, use_user_profile=True)   # 只有这一步要用户 profile + 窗口
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(BASE, wait_until="domcontentloaded")
    time.sleep(3)

    # 切「密码登录」
    try:
        page.click("text=密码登录", timeout=8000)
        time.sleep(1.5)
    except Exception as e:
        print("  (点「密码登录」失败:", str(e)[:80], ")")

    # 手机号我填（非秘密）
    try:
        page.fill("input[placeholder='手机号码']", phone)
        print(f"✓ 手机号已填 {phone}")
    except Exception as e:
        print("  (填手机号失败:", str(e)[:80], ")")

    # 勾协议
    try:
        page.click("span.ai-cbk-off", timeout=5000)
    except Exception:
        pass

    print()
    print("=" * 60)
    print("  👉 请在弹出的 Chrome 窗口里输入口令并点「登录」。")
    print("     口令不经过聊天，只在这个窗口里。")
    print("     脚本会自动等你 —— 登录成功就存下登录态。")
    print("=" * 60)
    print()

    for i in range(180):            # 最多等 6 分钟
        time.sleep(2)
        try:
            txt = page.inner_text("body")[:3000]
        except Exception:
            continue
        if "活动概览" in txt or "互动功能" in txt:
            print(f"✓ 登录成功（等了 {i*2}s）")
            save_state(ctx)
            ctx.close()
            return True
        if i % 15 == 14:
            print(f"   …仍在等（{i*2}s）")
    print("✗ 超时未检测到登录")
    ctx.close()
    return False


def is_logged_in(page):
    """登录态判据：页面里有没有活动侧栏 —— 比猜 cookie 靠谱。"""
    try:
        page.wait_for_load_state("networkidle", timeout=25000)
    except Exception:
        pass
    time.sleep(2.5)
    txt = page.inner_text("body")[:3000] if page.query_selector("body") else ""
    return ("活动概览" in txt or "互动功能" in txt), txt[:400]


def cmd_probe(pw):
    ctx = launch(pw)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(BASE + HASH_HUDONG, wait_until="domcontentloaded")
    ok, head = is_logged_in(page)
    print("URL :", page.url)
    print("登录:", "✓ 已登录" if ok else "✗ 未登录（回落到登录页）")
    print("---- 页面开头 ----")
    print(head)
    # cookie 佐证
    ck = ctx.cookies("https://www.sessionhd.com")
    print(f"\ncookie {len(ck)} 条:", ", ".join(c["name"] for c in ck) or "(无)")
    ctx.close()
    return ok


def cmd_routes(pw):
    ctx = launch(pw)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(BASE + HASH_HUDONG, wait_until="domcontentloaded")
    ok, _ = is_logged_in(page)
    if not ok:
        print("✗ 未登录，先解决登录态")
        ctx.close()
        return
    page.wait_for_selector(".hudong-grid", timeout=30000)
    items = page.eval_on_selector_all(
        ".hudong-grid > *",
        """els => els.map((el, i) => {
            const L = (el.innerText || '').trim().split('\\n').map(s => s.trim()).filter(Boolean);
            const a = [...el.querySelectorAll('a')].find(x =>
                (x.getAttribute('href') || '').includes('/activity/'));
            return { i: i + 1, name: L[0], cat: L[1] || '', on: !/未开启/.test(L[L.length - 1] || ''),
                     href: a ? a.getAttribute('href') : null };
        })""",
    )
    by_cat = {}
    for it in items:
        by_cat.setdefault(it["cat"], {})[it["name"]] = it["href"]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "live-hudong-routes.json").write_text(json.dumps({
        "source": page.url, "total": len(items),
        "route_pattern": "#/activity/<category>/<slug>",
        "routes": by_cat,
    }, ensure_ascii=False, indent=2))
    print(f"✓ {len(items)} 项 → {OUT/'live-hudong-routes.json'}")
    for c, v in by_cat.items():
        print(f"   {c}: {len(v)}")
    ctx.close()


def cmd_capture_apis(pw):
    """循环 102 条路由，记录每页发出的 XHR/fetch —— 这就是各项的后端接口。"""
    routes_file = OUT / "live-hudong-routes.json"
    data = json.loads(routes_file.read_text())
    flat = [(cat, nm, h) for cat, m in data["routes"].items() for nm, h in m.items() if h]

    ctx = launch(pw)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    calls = {}
    pending = []

    def on_response(resp):
        u = resp.url
        if "/m/" not in u and "/api/" not in u and "sessionhd" not in u:
            return
        if any(u.endswith(s) for s in (".js", ".css", ".png", ".jpg", ".gif", ".woff", ".woff2", ".svg", ".ico")):
            return
        pending.append({"url": u, "status": resp.status, "method": resp.request.method})

    page.on("response", on_response)

    SHOTS.mkdir(parents=True, exist_ok=True)
    for n, (cat, nm, h) in enumerate(flat, 1):
        pending.clear()
        try:
            page.goto(BASE + h, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
        except Exception as e:
            calls[nm] = {"cat": cat, "route": h, "error": str(e)[:120]}
            continue
        calls[nm] = {"cat": cat, "route": h,
                     "api": sorted({c["url"].split("?")[0] for c in pending if c["status"] < 400})}
        if n % 10 == 0:
            print(f"   … {n}/{len(flat)}")

    (OUT / "live-hudong-apis.json").write_text(
        json.dumps(calls, ensure_ascii=False, indent=2))
    all_api = sorted({u for v in calls.values() for u in v.get("api", [])})
    print(f"\n✓ 采集 {len(flat)} 页 → {OUT/'live-hudong-apis.json'}")
    print(f"   去重接口 {len(all_api)} 条：")
    for u in all_api[:40]:
        print("     ", u.replace("https://www.sessionhd.com", ""))
    ctx.close()


def cmd_one(pw, slug):
    ctx = launch(pw)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    h = slug if slug.startswith("#") else f"#/activity/game/{slug}"
    page.goto(BASE + h, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    time.sleep(2)
    SHOTS.mkdir(parents=True, exist_ok=True)
    shot = SHOTS / (re.sub(r"\W+", "_", slug) + ".png")
    page.screenshot(path=str(shot), full_page=True)
    print("URL :", page.url)
    print("截图:", shot)
    print("---- 正文 ----")
    print(page.inner_text("body")[:2000])
    ctx.close()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    clone_profile(force=(cmd == "probe" and "--fresh" in sys.argv))
    with sync_playwright() as pw:
        if cmd == "login":
            # ★ 不硬编码手机号（E3 凭据隔离）：从 argv 或环境变量取，缺就报错。
            phone = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("SESSIONHD_PHONE")
            if not phone:
                print("用法: python3 scripts/playwright_sessionhd.py login <手机号>")
                print("  或设环境变量 SESSIONHD_PHONE=<手机号>")
                print("  口令窗口里自己输入 —— 脚本不碰口令。")
                return
            cmd_login(pw, phone)
        elif cmd == "probe":
            cmd_probe(pw)
        elif cmd == "routes":
            cmd_routes(pw)
        elif cmd == "capture-apis":
            cmd_capture_apis(pw)
        elif cmd == "one":
            cmd_one(pw, sys.argv[2])
        else:
            print(__doc__)

