#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""b5_sequence.py — 大屏帧序活体实验：错序回放使初始化失败（可复现）。

能力 / 判据 / 反例
-------------------
能力：把 `data/real/transcript_screen.json` 里的 **IN 密文原文**（原站真实响应，
本地 crypto 可直接解）回放给一台真浏览器大屏（WS 经 init-script 重定向到回放
端），按三种顺序推帧，观测客户端 OUT 序列：

    pass           真实顺序（对照组）
    no_ws_config   丢掉 WS 推的 setting.get（HTTP 配置仍在）
    early_display  frame.rain.display 抢在活动页挂载之前注入

判据（三场景缺一不可，每条都能失败）：
  ① pass：≤12s 看到客户端 OUT `frame.rain.list`（初始化链走通）；
     list IN 后注入 IN `frame.rain.display`，≤6s 出现 OUT `frame.overall.*`
     或 `frame.rain.record`（同一帧在正确时序下**生效**）。
  ② no_ws_config：丢掉 WS 推的 setting.get，但 HTTP /m/setup 配置正常——
     ≤12s **仍要**看到 OUT `frame.rain.list`。
     ★ 这一条 2026-12-06 实测评翻了旧推断：大屏初始化由 HTTP 拉配置驱动，
       WS setting.get 只是同源镜像，**不是**初始化前提；旧文档写「缺配置
       应答必红」是错的，已改。
  ③ early_display：≤12s **有** OUT `frame.rain.list`（证明装置没坏），
     但注入后 ≤6s **没有** OUT `frame.overall.*`/`frame.rain.record`
     （活动页挂载前到达的 frame.* IN 被 `eventHandler[h] && …` 静默丢弃
       -> 帧消费的时序是因果，两条真实轨迹的顺序约束首次得到活体反例）。

反例：回放端假装成功但客户端从不发 list -> ①红（装置自证，不是橡皮章；
      实测正序发 list、early_display 不发下游，两态由同一脚本产出）。

前端契约依据（output/screen/js/index.<ver>.js 实读）：
    if ("signin.get" === i || "setting.get" === i) {
        "signin.get" === i ? this.setup.signin = r : this.setup.setting = r;
        var o = this.eventHandler[i]; o && o(r)          // <- 初始化入口
    }
    if ("frame" === c) { this.eventHandler[h] && this.eventHandler[h](r) }
`eventHandler["frame.*"]` 由活动页在 setting.get 之后注册；此前到达的
frame 帧会被 `&&` 短路**静默丢弃** —— 这就是顺序约束的机制，也是本实验
要抓的「失败」。

退出码：0 三场景全过 · 1 断言失败 · 2 环境不可用（服务/浏览器/存档缺失）。
"""
import asyncio
import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sxhd import crypto                                    # noqa: E402

ARCHIVE = os.path.join(ROOT, "data", "real", "transcript_screen.json")
BASE = os.environ.get("B5_BASE", "http://127.0.0.1:18437")
WS_PORT = int(os.environ.get("B5_WS_PORT", "18471"))

# 注入钩子：只劫持大屏的通信通道，其余 WebSocket 原样放行。
_HOOK = """
(() => {
  const Orig = window.WebSocket;
  const target = '/ws/screen/communication';
  function Patched(url, protocols) {
    if (String(url).indexOf(target) >= 0) {
      url = 'ws://127.0.0.1:%d' + target;
    }
    return protocols ? new Orig(url, protocols) : new Orig(url);
  }
  Patched.prototype = Orig.prototype;
  Patched.CONNECTING = Orig.CONNECTING;
  Patched.OPEN = Orig.OPEN;
  Patched.CLOSING = Orig.CLOSING;
  Patched.CLOSED = Orig.CLOSED;
  window.WebSocket = Patched;
})();
""" % WS_PORT


def _router_of(cipher):
    try:
        return json.loads(crypto.decrypt_text(cipher)).get("router")
    except Exception:                                      # noqa: BLE001
        return None


def capture_live():
    """实时抓当前服务端的初始化 IN 帧（密文原文 + 真实顺序）。

    ★ 为何不信存档：原站密文与本地前端 JS 解密的兼容性未证，而本实验的
      变量应只有「顺序」。抓当前服务端 = 帧内容与前端 100% 同源。
    """
    import websocket
    ws = websocket.create_connection(
        BASE.replace("http", "ws", 1) + "/ws/screen/communication", timeout=5)
    seq = []
    try:
        t0 = time.time()
        while time.time() - t0 < 4.0:
            try:
                m = ws.recv()
            except Exception:                              # noqa: BLE001
                break
            if isinstance(m, str) and m != "heart":
                seq.append(m)
            if any(_router_of(x) == "setting.get" for x in seq):
                break
        for router in ("copyright.get", "barrage.get", "superbarrage.get"):
            ws.send(crypto.encrypt_text(json.dumps({"router": router})))
        t0 = time.time()
        while time.time() - t0 < 2.0:
            try:
                m = ws.recv()
            except Exception:                              # noqa: BLE001
                break
            if isinstance(m, str) and m != "heart":
                seq.append(m)
    finally:
        ws.close()
    return [x for x in seq if _router_of(x)]


def load_frames():
    """IN 密文原文按 router 归类：基础序 = 实时抓取；list/display 用存档。

    list/display 是「应答帧」：实时服务端只在客户端 OUT 后才回，抓取会话
    里不一定有；存档里有原站真值（Python 已验可解）。
    """
    live = capture_live()
    by = {}
    for data in live:
        router = _router_of(data)
        by.setdefault(router, []).append(data)
    raw = json.load(open(ARCHIVE, encoding="utf-8")).get("ws") or []
    for f in raw:
        if f.get("dir") != "IN":
            continue
        data = f.get("data") or f.get("plain") or ""
        if not isinstance(data, str) or not data:
            continue
        router = _router_of(data)
        if router:
            by.setdefault(router, []).append(data)
    need = ("guest.signin.list", "setting.get", "signin.get",
            "frame.rain.list", "frame.rain.display")
    missing = [r for r in need if not by.get(r)]
    return by, missing, live


class Scenario:
    """一次回放会话的状态：OUT 序列 + 三个信号。"""

    def __init__(self, name):
        self.name = name
        self.out = []
        self.list_ev = threading.Event()
        self.effect_ev = threading.Event()
        self.article_ev = threading.Event()   # 注入点之后是否出现 overall/record
        self.done = threading.Event()
        self.err = None

    def note(self, router):
        self.out.append(router)
        if router == "frame.rain.list":
            self.list_ev.set()
        # 只算 display 的**下游**请求（overall/record）；frame.rain.display
        # 本身是上游（客户端自发挑轮次时会发），不能当生效信号。
        if router and (router.startswith("frame.overall.")
                       or router == "frame.rain.record"):
            self.effect_ev.set()

    def effect_after(self, idx):
        """注入点 idx 之后新出现的 OUT 里，是否有 display 的下游请求。"""
        tail = self.out[idx:]
        return [r for r in tail if r and (
            r.startswith("frame.overall.") or r in
            ("frame.rain.record", "frame.rain.display"))]


async def _wait(ev, timeout, step=0.05):
    """asyncio 里等 threading.Event（不阻塞事件循环）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if ev.is_set():
            return True
        await asyncio.sleep(step)
    return ev.is_set()


async def _handler(ws, st, frames, live, scenario):
    async def recv():
        try:
            async for msg in ws:
                if msg == "heart":
                    continue
                try:
                    router = json.loads(crypto.decrypt_text(msg)).get("router")
                except Exception:                          # noqa: BLE001
                    continue
                if router:
                    st.note(router)
        except Exception:                                  # noqa: BLE001
            pass

    task = asyncio.create_task(recv())
    try:
        if scenario == "early_display":
            await asyncio.sleep(0.3)                       # 让 onOpen 先跑
            await ws.send(frames["frame.rain.display"][0])
            await asyncio.sleep(0.2)
        # 基础序 = 实时抓到的真实顺序（帧原文全真，变量只有顺序）。
        for data in live:
            if scenario == "no_ws_config" and _router_of(data) == "setting.get":
                continue
            await ws.send(data)
            await asyncio.sleep(0.15)
        await _wait(st.list_ev, 12.0)
        if st.list_ev.is_set():
            await ws.send(frames["frame.rain.list"][-1])
            await asyncio.sleep(0.3)
        if scenario == "pass" and st.list_ev.is_set():
            st.effect_ev.clear()                           # 只看注入之后的下游
            await ws.send(frames["frame.rain.display"][0])  # 正确时序注入
            await _wait(st.effect_ev, 6.0)
            st.article_ev.set() if st.effect_ev.is_set() else None
        else:
            await _wait(st.effect_ev, 6.0)
            st.article_ev.set() if st.effect_ev.is_set() else None
    except Exception as e:                                 # noqa: BLE001
        st.err = "%s: %s" % (type(e).__name__, e)
    finally:
        task.cancel()
        st.done.set()


def serve(ready, states):
    """asyncio WS 回放端；set/clear 子通道在独立线程里长驻。"""
    import websockets

    frames = states["frames"]

    async def handler(ws):
        # 绑「当前场景」而不是连接序号：大屏自带重连，重连不能串到下一场景。
        st = states["current"][0]
        await _handler(ws, st, frames, states["live"], st.name)

    async def main():
        async with websockets.serve(handler, "127.0.0.1", WS_PORT):
            states["loop"].append(asyncio.get_running_loop())
            ready.set()
            await asyncio.Future()

    asyncio.run(main())


def run_scenario(browser, st):
    """开一个干净 context，进 /screen/#/rain，等回放端走完。"""
    ctx = browser.new_context(viewport={"width": 1280, "height": 720})
    ctx.add_init_script(_HOOK)
    page = ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:120]))
    try:
        page.goto(BASE + "/screen/#/rain", wait_until="domcontentloaded",
                  timeout=30000)
    except Exception as e:                                 # noqa: BLE001
        st.err = (st.err or "") + " goto:%s" % type(e).__name__
    st.done.wait(25)
    ctx.close()
    return errs


def main():
    if not os.path.exists(ARCHIVE):
        print("SKIP: 缺存档 %s" % ARCHIVE)
        return 2
    frames, missing, live = load_frames()
    if missing or not live:
        print("SKIP: 帧不全 missing=%s live=%d" % (missing, len(live)))
        return 2
    import urllib.request
    try:
        with urllib.request.urlopen(BASE + "/", timeout=3) as r:
            if r.status != 200:
                raise OSError(r.status)
    except Exception:                                      # noqa: BLE001
        print("SKIP: 服务未起 %s" % BASE)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except Exception:                                      # noqa: BLE001
        print("SKIP: 缺 playwright")
        return 2

    names = ["pass", "no_ws_config", "early_display"]
    states = {"frames": frames, "live": live,
              "by_name": {n: Scenario(n) for n in names},
              "current": [None], "loop": []}
    ready = threading.Event()
    threading.Thread(target=serve, args=(ready, states), daemon=True).start()
    if not ready.wait(10):
        print("SKIP: 回放端起不来 :%d" % WS_PORT)
        return 2

    results = []
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as e:                             # noqa: BLE001
            print("SKIP: chromium 起不来（%s）" % type(e).__name__)
            return 2
        try:
            for name in names:
                st = states["by_name"][name]
                states["current"][0] = st
                errs = run_scenario(browser, st)
                st.pageerrors = errs
        finally:
            browser.close()

    def judge(name):
        st = states["by_name"][name]
        out = [r for r in st.out if r]
        if name == "pass":
            ok = st.list_ev.is_set() and st.article_ev.is_set()
            detail = "list=%s effect=%s out=%d" % (
                st.list_ev.is_set(), st.article_ev.is_set(), len(out))
        elif name == "no_ws_config":
            # 实测口径：初始化源是 HTTP /m/setup，缺 WS setting 推送不阻断。
            ok = st.list_ev.is_set()
            detail = "list(HTTP 配置已够, should be present)=%s out=%d" % (
                st.list_ev.is_set(), len(out))
        else:
            ok = st.list_ev.is_set() and not st.article_ev.is_set()
            detail = "list=%s effect(should be absent)=%s out=%d errs=%d" % (
                st.list_ev.is_set(), st.article_ev.is_set(), len(out),
                len(getattr(st, "pageerrors", [])))
        return ok, detail, st

    print("B5 活体帧序实验（回放端 :%d · 真浏览器 /screen/#/rain）" % WS_PORT)
    allok = True
    for name in names:
        ok, detail, st = judge(name)
        allok = allok and ok
        print("  %-14s %s  %s" % (name, "PASS" if ok else "FAIL", detail))
        if st.err:
            print("    err: %s" % st.err[:160])
        if getattr(st, "pageerrors", None):
            print("    pageerror: %s" % st.pageerrors[:2])
        # 便于事后核对的 OUT 序列（只打前 14 个）
        print("    OUT: %s" % ", ".join([r for r in st.out if r][:14]))
    print("B5-LIVE：%d/%d 场景通过" % (sum(1 for n in names if judge(n)[0]), len(names)))
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
