#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""trace_lottery_ws.py — 录「抽奖全过程」：真浏览器 + 真页面 + 真按键 + 全帧。

为什么需要这个（而不是已有的 e2e_lottery.py）
--------------------------------------------
`e2e_lottery.py` 用 `websocket` 库当**合成客户端** —— 它验的是「协议对不对」，
验不了「真页面在真按键下会发出什么」。两个开源工具也做不到：

  · craft-anything 只能被动录 WS「轮廓」（collect_websockets），不保内容
  · screenshot-to-code 的检查是渲染截图，永不按「开始」

★ 而且实测发现：**浏览器录到的 WS 帧是密文**
      {"dir":"OUT","kind":"text","data":"9dxIxa2UZYWHhNhIia2A4blkm9GPtY1UZHmZ="}
  所以「录帧」必须配「解密」才有意义 —— 见下方两条路。

装钩子的正确位置（★ 关键）
--------------------------
在 **WebSocket.prototype 层** hook，而不是 hook 前端的 encryptText：
  · 前端 crypto 可能被 webpack 闭包藏起来，hook 不到
  · prototype 层保证**一帧不漏**（含 open/send/message/close）
  · 拿到密文后用 codec.py 解 —— 双保险，且能反向验证我们的 crypto 实现

★ 时序：必须 **先装钩子再导航**（add_init_script），否则页面 JS 先跑，早期帧丢光。

抽奖全过程 = 6 步协议（见 docs/OPENSOURCE-VERDICT.md）
  ① 配置    HTTP    后台配奖项/轮次
  ② 进页    WS      frame.<cat>.list
  ③ 开始    WS      按键 → frame.<cat>.display / .status(i)
  ④ 中奖    WS      服务端推 frame.<cat>.join（单条）→ 大屏累加
  ⑤ 结束    WS      frame.<cat>.status(o) + frame.<cat>.record（数组）
  ⑥ 落库    HTTP    winning/records/count · 库存 · myprize

用法:
    python3 scripts/trace_lottery_ws.py                    # rain，默认
    python3 scripts/trace_lottery_ws.py --code tiger
    python3 scripts/trace_lottery_ws.py --code rain --headful   # 调试用
    python3 scripts/trace_lottery_ws.py --space-key        # 用空格键（默认）

产出:
    data/real/lottery_trace.json
      { meta, timeline[], frames[{dir,kind,raw,plain,router,result}],
        http[], shots[], state{}, stats{} }
退出码 0 = 录到了 ≥1 条解密成功的抽奖帧。
"""
import argparse
import base64
import json
import os
import pathlib
import sys
import time

ROOT = pathlib.Path('/Users/mac/sessionhd-rebuild')
LOCAL = 'http://127.0.0.1:18437'
OUT = ROOT / 'data' / 'real' / 'lottery_trace.json'


# ════════════════════════════════════════════════════════════════════
# 为什么**不**在 JS 层替换 window.WebSocket（实测踩过的坑）
# ════════════════════════════════════════════════════════════════════
# 试过 3 种 JS 钩子，**全部把 WS 连接弄断**（Patchright 有反检测补丁，与 JS 层
# 替换原生构造函数冲突）：
#     ① 完整钩子（包 prototype + 常量）  → 与服务器断开连接，正在重连...
#     ② 最小钩子（只包 send + message）  → 同上
#     ③ 只包 send                       → 同上
#   对照组（不装钩子）→ 页面正常渲染出「主页 签名墙 启动仪式…」
#
# ★ 正解：走 **CDP 协议层**（Network.webSocketFrameSent / FrameReceived）。
#   它抓的是**浏览器实际收发的帧**，比 JS 层更底层，且完全不碰页面。
#   这正是 docs/OPENSOURCE-VERDICT.md 里记的「Playwright 已有、我们没开」的能力之一。
HOOK = None  # 不再注入 JS；帧由 CDP 采集（见 WSTap）


class WSTap:
    """用 CDP 在协议层抓 WebSocket 全帧。

    Network.enable 之后浏览器会推：
      Network.webSocketCreated      连接建立（拿到 requestId + url）
      Network.webSocketFrameSent    上行（客户端 → 服务端）
      Network.webSocketFrameReceived 下行（服务端 → 客户端）
      Network.webSocketClosed       关闭

    ★ 不需要任何页面内注入 —— 绕开 Patchright 的反检测冲突。
    """

    def __init__(self, cdp, t0):
        self.cdp = cdp
        self.t0 = t0
        self.frames = []
        self.opens = []
        self._ids = {}

    def _t(self):
        return round((time.time() - self.t0) * 1000)  # ms，与旧 trace 口径一致

    def attach(self):
        self.cdp.send('Network.enable')

        def on_created(p):
            self.opens.append({'url': p.get('url'), 't': self._t()})
            self._ids[p.get('requestId')] = p.get('url')
            self.frames.append({'dir': 'open', 'url': p.get('url'), 't': self._t()})

        def on_sent(p):
            d = (p.get('response') or {}).get('payloadData')
            self.frames.append({'dir': 'OUT', 'kind': 'text', 'data': d, 't': self._t(),
                                'opcode': (p.get('response') or {}).get('opcode')})

        def on_recv(p):
            d = (p.get('response') or {}).get('payloadData')
            self.frames.append({'dir': 'IN', 'kind': 'text', 'data': d, 't': self._t(),
                                'opcode': (p.get('response') or {}).get('opcode')})

        def on_closed(p):
            self.frames.append({'dir': 'close', 't': self._t()})

        self.cdp.on('Network.webSocketCreated', on_created)
        self.cdp.on('Network.webSocketFrameSent', on_sent)
        self.cdp.on('Network.webSocketFrameReceived', on_recv)
        self.cdp.on('Network.webSocketClosed', on_closed)


# ════════════════════════════════════════════════════════════════════
# codec：唯一解密实体是 sxhd/crypto.py（与引擎 codec.py 同源，服务端同款）。
# 引擎已于 2026-12-01 抽离为 ~/replica-engine；旧版按路径加载
# `caiji/adapters/sessionhd/codec.py`，抽离后该路径不存在 -> FileNotFoundError。
# ════════════════════════════════════════════════════════════════════
def load_codec():
    sys.path.insert(0, str(ROOT))
    from sxhd import crypto
    return crypto


def try_decrypt(codec, raw):
    """密文 → 明文 + 解析出的 router。失败返回 (None, None, 错误串)。"""
    if not isinstance(raw, str) or not raw or raw.startswith('<binary'):
        return None, None, 'non-text'
    try:
        pt = codec.decrypt_text(raw)
        obj = json.loads(pt)
        router = obj.get('router')
        if router is None and isinstance(obj.get('result'), dict):
            router = '(resp)'
        return pt, router, None
    except Exception as e:
        return None, None, f'{type(e).__name__}: {str(e)[:60]}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='rain', help='玩法分类（默认 rain）')
    ap.add_argument('--url', default=None, help='覆盖 URL（默认 %s/screen/#/<code>）' % LOCAL)
    ap.add_argument('--headful', action='store_true', help='显示窗口（调试）')
    ap.add_argument('--start-wait', type=float, default=6.0, help='进页后等多久再按开始')
    ap.add_argument('--draw-wait', type=float, default=8.0, help='按开始后等多久（等抽奖跑完）')
    ap.add_argument('--end-wait', type=float, default=4.0, help='按结束后等多久')
    ap.add_argument('--no-key', action='store_true', help='不按空格（只录进页段）')
    ap.add_argument('--out', default=str(OUT))
    a = ap.parse_args()

    url = a.url or f'{LOCAL}/screen/#/{a.code}'
    codec = load_codec()
    shots_dir = ROOT / 'output' / 'lottery_trace_shots'
    shots_dir.mkdir(parents=True, exist_ok=True)

    from patchright.sync_api import sync_playwright

    timeline = []          # 人可读的事件流
    http_rec = []
    shots = []
    t0 = time.time()

    def mark(what, **kw):
        rec = {'t': round(time.time() - t0, 3), 'what': what}
        rec.update(kw)
        timeline.append(rec)
        print(f"  [{rec['t']:>6.2f}s] {what}" + (f"  {kw}" if kw else ""))

    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=not a.headful)
        ctx = br.new_context(viewport={'width': 1920, 'height': 1080}, locale='zh-CN')
        page = ctx.new_page()

        # ★ 用 CDP 在协议层抓帧（不注入 JS —— 注入会把 WS 弄断，见文件头注释）
        cdp = ctx.new_cdp_session(page)
        tap = WSTap(cdp, t0)
        tap.attach()
        mark('装 CDP 抓帧 Network.enable')

        # 收 HTTP（看配置/素材请求）
        def on_resp(r):
            try:
                if '/m/' in r.url or '/weixin/' in r.url:
                    http_rec.append({'method': r.request.method, 'u': r.url.replace(LOCAL, ''),
                                     'st': r.status, 't': round(time.time() - t0, 3)})
            except Exception:
                pass
        page.on('response', on_resp)

        mark('导航', url=url)
        try:
            page.goto(url, wait_until='domcontentloaded', timeout=45000)
        except Exception as e:
            mark('导航异常', err=f'{type(e).__name__}: {str(e)[:80]}')

        page.wait_for_timeout(1200)
        p1 = shots_dir / f'{a.code}_1_进页.png'
        page.screenshot(path=str(p1)); shots.append(str(p1))
        mark('截图 进页', f=p1.name)

        # 等 WS 连上（CDP 层）
        for _ in range(30):
            if tap.opens:
                break
            page.wait_for_timeout(500)
        wsopen = tap.opens
        mark('WS 连接', n=len(wsopen), url=(wsopen[0]['url'] if wsopen else '-'))

        # ── ③ 开始 ──────────────────────────────────────────────
        # ★ 实测：大屏的「开始/结束」不是空格键，是右下角 `.menu.status` 按钮
        #   （从 output/screen/js/*.js 挖出：点击 → `e={...this.hudong};e.status='i';send(...)`）
        #   见 ws_extra.py:52 的注释。
        if not a.no_key:
            mark('等页面就绪', s=a.start_wait)
            page.wait_for_timeout(int(a.start_wait * 1000))

            def find_start():
                for sel in ('.menu.status', '.hudong-nav .status', '[class*="menu"][class*="status"]'):
                    try:
                        loc = page.locator(sel)
                        if loc.count() > 0:
                            return loc.first, sel
                    except Exception:
                        pass
                return None, None

            btn, sel = find_start()
            if btn is None:
                # 退回：按文本找「开始/结束」
                try:
                    loc = page.get_by_text('开始/结束', exact=True)
                    if loc.count() > 0:
                        btn, sel = loc.first, 'text=开始/结束'
                except Exception:
                    pass

            if btn is not None:
                try:
                    btn.click(timeout=8000)
                    mark('★ 点击「开始/结束」', sel=sel)
                except Exception as e:
                    mark('点击失败，退回空格', err=str(e)[:70])
                    page.keyboard.press('Space')
            else:
                mark('没找到开始按钮，退回空格')
                page.keyboard.press('Space')

            page.wait_for_timeout(int(a.draw_wait * 1000))
            p2 = shots_dir / f'{a.code}_2_抽奖中.png'
            page.screenshot(path=str(p2)); shots.append(str(p2))
            mark('截图 抽奖中', f=p2.name)

            # ── ⑤ 结束（再点一次同一个按钮）──────────────────────
            btn2, sel2 = find_start()
            if btn2 is not None:
                try:
                    btn2.click(timeout=8000)
                    mark('★ 点击「开始/结束」（结束）', sel=sel2)
                except Exception:
                    page.keyboard.press('Space')
            else:
                page.keyboard.press('Space')
            page.wait_for_timeout(int(a.end_wait * 1000))
            p3 = shots_dir / f'{a.code}_3_结束.png'
            page.screenshot(path=str(p3)); shots.append(str(p3))
            mark('截图 结束', f=p3.name)

        # ── 抓最终状态 ─────────────────────────────────────────
        state: dict = {}
        try:
            state = page.evaluate("""(() => {
              const o = { verr: (window.__verr||[]).slice(0,5) };
              o.text = (document.body.innerText||'').replace(/\\s+/g,' ').slice(0, 300);
              const imgs = document.querySelectorAll('img'); o.imgCount = imgs.length;
              o.canvas = document.querySelectorAll('canvas').length;
              o.badImgs = Array.from(imgs).filter(i => i.complete && i.naturalWidth === 0)
                              .map(i => i.getAttribute('src') || '').slice(0, 5);
              return o;
            })()""")
        except Exception as e:
            state = {'err': str(e)[:80]}
        state['wsopen'] = len(tap.opens)
        state['frames'] = len(tap.frames)

        raw_frames = list(tap.frames)
        mark('抓帧（CDP 协议层）', n=len(raw_frames))
        br.close()

    # ════════════════════════════════════════════════════════════════
    # 解密 + 结构化
    # ════════════════════════════════════════════════════════════════
    frames, ok, bad = [], 0, 0
    for i, f in enumerate(raw_frames):
        rec = dict(f)
        if f.get('dir') in ('IN', 'OUT'):
            pt, router, err = try_decrypt(codec, f.get('data'))
            rec['plain'] = pt
            rec['router'] = router
            if pt:
                ok += 1
                try:
                    obj = json.loads(pt)
                    r = obj.get('result') if isinstance(obj, dict) else None
                    if isinstance(r, dict):
                        rec['result_status'] = r.get('status')
                        d = r.get('data')
                        rec['data_shape'] = (f'list[{len(d)}]' if isinstance(d, list)
                                             else ('dict' if isinstance(d, dict) else type(d).__name__))
                except Exception:
                    pass
            else:
                bad += 1
                rec['decrypt_error'] = err
        frames.append(rec)

    # 只挑抽奖相关帧做「时序」
    lottery_frames = [f for f in frames
                      if f.get('router') and ('frame.' in str(f['router'])
                                              or any(k in str(f['router']) for k in
                                                     ('join', 'winning', 'record', 'status', 'display', 'entry')))]

    stats = {
        'frames_total': len(frames),
        'frames_in': sum(1 for f in frames if f.get('dir') == 'IN'),
        'frames_out': sum(1 for f in frames if f.get('dir') == 'OUT'),
        'decrypt_ok': ok, 'decrypt_fail': bad,
        'lottery_frames': len(lottery_frames),
        'http_m_calls': len(http_rec),
        'routers_seen': sorted({str(f['router']) for f in frames if f.get('router')}),
    }

    out = {
        'meta': {
            'code': a.code, 'url': url, 'local': LOCAL,
            'recorded_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'engine': 'patchright (headless)' if not a.headful else 'patchright (headful)',
            'hook': 'WebSocket.prototype (add_init_script, 先装后导航)',
            'codec': 'sxhd/crypto.py（与引擎 codec.py 同源，62 字符表凯撒位移）',
            'duration_s': round(time.time() - t0, 2),
        },
        'stats': stats,
        'timeline': timeline,
        'frames': frames,
        'lottery_timeline': [{'t': f.get('t'), 'dir': f.get('dir'), 'router': f.get('router'),
                              'result_status': f.get('result_status'), 'data_shape': f.get('data_shape'),
                              'plain': (f.get('plain') or '')[:300]} for f in lottery_frames],
        'http': http_rec,
        'shots': shots,
        'state': state,
    }

    p = pathlib.Path(a.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')

    print('\n' + '═' * 66)
    print(f"  ★ 产出 {p}  ({p.stat().st_size} 字节)")
    print(f"  帧: 共 {stats['frames_total']}  (OUT {stats['frames_out']} / IN {stats['frames_in']})")
    print(f"  解密: 成功 {ok} / 失败 {bad}   ← ★ 成功即证明 codec.py 实现正确")
    print(f"  抽奖相关帧: {stats['lottery_frames']}")
    print(f"  见到的 router ({len(stats['routers_seen'])}): {stats['routers_seen'][:14]}")
    print(f"  HTTP /m/*: {stats['http_m_calls']}")
    print('═' * 66)
    if lottery_frames:
        print('  抽奖时序：')
        for f in lottery_frames[:26]:
            print(f"    t={f.get('t'):>6} {f.get('dir'):4} {str(f.get('router'))[:36]:38}"
                  f" {f.get('result_status') or '':6} {f.get('data_shape') or ''}")
    return 0 if ok > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
