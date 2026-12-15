#!/usr/bin/env python3
"""单进程双端驱动：Playwright 一个进程里同时管「大屏启动」和「嘉宾进池」。

为什么这么做（上一轮的教训）：
  用 browser_exec + terminal 两个工具手工模拟 Playwright，等于跨进程、
  每步重建会话，链条上 6 个易碎环节（admin cookie / UI 交互 / 轮次时序 /
  大屏传输 / 嘉宾会话 / WS），任一抖动全废。把两端塞进**一个进程**后，
  时序窗口自然消失。

架构：
  · Playwright 经 CDP 挂到本地 Chrome（--remote-debugging-port=9222）
  · tab A = screen.sessionhd.com → 点「开始/结束」启动轮次
  · 嘉宾端 = 复用 probe_ws 的 WS 逻辑（token 当凭据，不依赖 cookie）
  · 后台建轮次 = 用 Playwright 走 UI（API 建不出来，服务端回「似乎出了点问题」）

用法：
    python3 scripts/e2e_winning.py --smoke          # 只验 Playwright 连通
    python3 scripts/e2e_winning.py --create         # 只用 UI 建一个 rain 轮次
    python3 scripts/e2e_winning.py --run            # 完整：进池 + 启动 + 收中奖 + 核销
"""
import argparse
import json
import ssl
import sys
import threading
import time

ROOT = '/Users/mac/sessionhd-rebuild'
sys.path.insert(0, ROOT)

CDP = 'http://127.0.0.1:9222'
UID = '57b4b7df448e4493bc80e31c58d45bad'
SCREEN_URL = (f'https://screen.sessionhd.com/screen/index.html?cid=80562&uid={UID}')

# 复用已验证可用的会话 + 加密 + WS 逻辑（实现已沉淀在 capability/client_probe.py）
from capability.client_probe import call
from capability.guest_ws import guest_ws
from sxhd import crypto



# ---------------- Playwright ----------------
def browser():
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    br = pw.chromium.connect_over_cdp(CDP)
    ctx = br.contexts[0] if br.contexts else br.new_context()
    # 注入已导出的会话 cookie —— 免得在无头 Chrome 里重新登录
    try:
        _inject_cookies(ctx)
    except Exception as e:
        print(f"  ! cookie 注入失败: {e}")
    return pw, br, ctx


def _inject_cookies(ctx):
    """从 data/*.cookies.txt（Netscape 格式）注入到 Playwright 上下文。"""
    cookies = []
    for f in ('data/admin.cookies.txt', 'data/client.cookies.txt'):
        try:
            for line in open(f'{ROOT}/{f}'):
                if line.startswith('#') or not line.strip():
                    continue
                dom, _flag, path, sec, _exp, nm, val = line.rstrip('\n').split('\t')[:7]
                cookies.append({'name': nm, 'value': val, 'domain': dom,
                                'path': path or '/',
                                'secure': sec.upper() == 'TRUE',
                                'httpOnly': False,
                                'expires': -1})
        except FileNotFoundError:
            pass
    if cookies:
        ctx.add_cookies(cookies)
        print(f"  已注入 {len(cookies)} 个 cookie")


def open_screen(ctx, code):
    """开大屏页并等它初始化完（约 20s）。返回 page。"""
    page = ctx.new_page()
    page.goto(f'{SCREEN_URL}#/{code}', wait_until='domcontentloaded', timeout=60000)
    for _ in range(8):
        page.wait_for_timeout(4000)
        if page.eval_on_selector_all('.menu', 'e => e.length') > 5:
            break
    return page


def _plural(code):
    """winning 族类别 -> 复数端点名（rain->rains, dice->dices …）。"""
    return {'dice': 'dices', 'scratch': 'scratchs', 'voice': 'voices',
            'hunter': 'hunters', 'scan': 'scans', 'firework': 'fireworks',
            'shake': 'shakes'}.get(code, code + 's')


def click_start(page):
    """点大屏底部「开始/结束」。

    两个实测的坑：
      1. `.menu` **无操作后会自动隐藏** —— 点之前要先把鼠标移到底部唤出来。
      2. **必须每次重新定位**。`query_selector` 抓到的是当时的 ElementHandle，
         大屏 re-render 后它就是失效句柄，click（连 force）都会报
         「Element is not visible」。用 `page.locator(...)` 每次重新查。
    """
    def _nudge_menu():
        try:
            vp = page.viewport_size or {'width': 1920, 'height': 1080}
            page.mouse.move(vp['width'] / 2, vp['height'] - 8)
            page.wait_for_timeout(700)
        except Exception:
            pass

    # 候选选择器：状态键优先，其次按文本
    sels = ['.menu.status', '.menu:has-text("开始/结束")', '.menu:has-text("开始")']
    for sel in sels:
        for attempt in (1, 2):
            _nudge_menu()
            loc = page.locator(sel).first          # ★ 每次新查询，不用旧句柄
            try:
                if loc.count() == 0:
                    break
            except Exception:
                break
            try:
                loc.click(timeout=6000)
                return 'clicked'
            except Exception:
                try:
                    loc.click(force=True, timeout=6000)
                    return 'clicked(force)'
                except Exception:
                    continue
    return 'click failed'


def menu_status_text(page):
    """读大屏「开始/结束」按钮的文本，判断当前该点是开始还是结束。"""
    try:
        loc = page.locator('.menu.status').first
        return (loc.inner_text(timeout=3000) or '').strip()
    except Exception:
        return ''


def create_round_via_ui(ctx, code='rain', name='复刻测试红包雨', duration='180', odds='5'):
    """走后台 UI 建轮次（API 建不出来）。返回 'ok' / 失败原因。

    坑：直接 goto 带 hash 的 URL 会卡在「正在为您加载」——
    必须先到根页，等 SPA 起来，再用 location.hash 切路由。
    """
    page = ctx.new_page()
    page.goto('https://www.sessionhd.com/customer/index.html#/',
              wait_until='domcontentloaded', timeout=60000)
    page.wait_for_timeout(9000)
    page.evaluate(f"location.hash = '#/activity/winning/{code}'")
    # ★ 实测两种布局都要吃下：
    #   · 列表视图：有「添加轮次」按钮，且此刻轮次可能「暂无数据」
    #   · 表单视图：点过「添加轮次」之后，直接渲染出 label「轮次名称」
    #   所以判据是「有 添加轮次 或 有 轮次名称」，再按需点击。
    txt = ''
    for _ in range(8):
        page.wait_for_timeout(3000)
        txt = page.inner_text('body') or ''
        if '添加轮次' in txt or '轮次名称' in txt:
            break
    # 关协议弹窗
    page.evaluate("""() => { Array.from(document.querySelectorAll('button,.el-button,span'))
        .forEach(e => { if ((e.innerText||'').trim()==='同意') e.click(); }); }""")
    page.wait_for_timeout(2500)
    txt = page.inner_text('body') or ''
    if '添加轮次' not in txt and '轮次名称' not in txt:
        page.close()
        return '页面未渲染出轮次列表/表单'
    # 列表视图 → 点「添加轮次」唤出表单。
    # ★ 两个坑：
    #   1. page.click(sel) 在 strict mode 下多匹配就抛异常 → 必须 .first + force
    #   2. **列表视图自己也有 .el-form-item**（筛选项）→ 用 .el-form-item 判「表单开了」
    #      是假阳性。必须判**表单专有 label**（轮次名称）。
    def _form_open():
        return page.evaluate("""() => [...document.querySelectorAll('.el-form-item__label')]
            .some(e => (e.innerText||'').trim() === '轮次名称')""")

    if not _form_open():
        for sel in ('button:has-text("添加轮次")', 'span:has-text("添加轮次")',
                    'button:has-text("添加")', 'span:has-text("添加")'):
            try:
                page.locator(sel).first.click(timeout=5000, force=True)
            except Exception:
                continue
            for _ in range(6):
                page.wait_for_timeout(1000)
                if _form_open():
                    break
            if _form_open():
                break
    if not _form_open():
        page.close()
        return '点「添加轮次」后仍未出现轮次表单'
    page.wait_for_timeout(1500)      # 让入场过渡收尾（后面 fill 要 force）
    # —— 表单填写。★ 用 Playwright 的 fill()，别用裸 evaluate 赋 value：
    #    Element-UI 的 el-input-number 在 blur 时会校验并回滚，裸赋值经常被冲掉
    #    （表现为填了 duration=0 却没切出「中奖几率」，然后一路失败）。
    def _fill_label(label, val):
        try:
            row = page.locator('.el-form-item', has=page.locator(
                '.el-form-item__label', has_text=label)).first
            inp = row.locator('input').first
            # ★ force=True 必须：表单带入场过渡，Playwright 的「元素稳定」可操作性校验
            #   会一直判不通过 → click 5s 超时。而元素本身可见、可编辑、无遮挡
            #   （实测 boundingBox 正常、elementFromPoint 就是它自己）。
            inp.click(timeout=5000, force=True)
            inp.fill(str(val), timeout=5000, force=True)
            inp.press('Tab')          # 让 el-input-number 走完 change/blur
            return True
        except Exception as e:
            print(f"    !! 填「{label}」失败: {type(e).__name__}: {str(e)[:160]}")
            return False

    print('  · 填轮次名称:', _fill_label('轮次名称', name))
    print('  · 填持续时间:', _fill_label('持续时间', duration))
    page.wait_for_timeout(2500)
    # ★ 实测：填完「持续时间=0」后 label 会从「派发速度」**换成「中奖几率」**（约 3s）。
    if str(duration) in ('0', '0.0'):
        for _ in range(8):
            page.wait_for_timeout(1000)
            if page.evaluate("""() => [...document.querySelectorAll('.el-form-item__label')]
                    .some(e => (e.innerText||'').includes('中奖几率'))"""):
                break
        have = page.evaluate("""() => [...document.querySelectorAll('.el-form-item__label')]
                .some(e => (e.innerText||'').includes('中奖几率'))""")
        print(f"  · duration=0 后「中奖几率」字段出现: {have}")
    if str(odds) != '5':
        ok_fill = _fill_label('中奖几率', odds)
        page.wait_for_timeout(1000)
        got = page.evaluate("""() => {
            const row = [...document.querySelectorAll('.el-form-item')].find(r =>
                ((r.querySelector('.el-form-item__label')||{}).innerText||'').includes('几率'));
            return row ? (row.querySelector('input')||{}).value : '(没找到该字段)';
        }""")
        print(f"  · 中奖几率写入: fill={ok_fill} 回读={got}")
    page.wait_for_timeout(1500)
    # 奖品列表 → 「添加其他奖品」。★ 别用裸 text=，它在有同名嵌套节点时找不到/超时；
    #   按 按钮 → span → 文本 依次兜底，命中即停。
    hit = False
    for sel in ('button:has-text("添加其他奖品")', 'span:has-text("添加其他奖品")',
                'text=添加其他奖品'):
        try:
            page.locator(sel).first.click(timeout=6000, force=True)
            hit = True
            break
        except Exception:
            continue
    if not hit:
        page.close()
        return '找不到「添加其他奖品」'
    page.wait_for_timeout(3500)
    page.evaluate("""() => {
        const dlg = Array.from(document.querySelectorAll('.el-dialog')).find(d => d.offsetParent!==null && (d.innerText||'').includes('新增其他奖品'));
        if (!dlg) return;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
        Array.from(dlg.querySelectorAll('.el-form-item')).forEach(row => {
            const lb = ((row.querySelector('.el-form-item__label')||{}).innerText||'').trim();
            const inp = row.querySelector('input'); if (!inp) return;
            if (lb.includes('奖品名称')) { setter.call(inp,'复刻测试奖品'); inp.dispatchEvent(new Event('input',{bubbles:true})); }
            if (lb.includes('奖品数量')) { setter.call(inp,'100'); inp.dispatchEvent(new Event('input',{bubbles:true})); }
        });
    }""")
    page.wait_for_timeout(1500)
    # 弹窗内的「确认」——用 Playwright 的定位器，比手搓 CDP 鼠标稳
    try:
        page.locator('.el-dialog:has-text("新增其他奖品") button:has-text("确认")').first.click(timeout=8000, force=True)
    except Exception as e:
        page.close()
        return f'确认失败: {e}'
    page.wait_for_timeout(3000)
    try:
        page.locator('.el-dialog:has-text("新增其他奖品") button:has-text("取消")').first.click(timeout=5000, force=True)
    except Exception:
        pass
    page.wait_for_timeout(1500)
    page.locator('button:has-text("保存")').first.click(timeout=8000, force=True)
    page.wait_for_timeout(6000)
    ok = '保存成功' in page.inner_text('body')
    page.close()
    return 'ok' if ok else '保存未确认'



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--smoke', action='store_true')
    ap.add_argument('--create', action='store_true')
    ap.add_argument('--run', action='store_true')
    ap.add_argument('--code', default='rain')
    ap.add_argument('--rain-wait', type=int, default=12,
                    help='点「开始」后让雨跑多少秒再点「结束」触发开奖')
    ap.add_argument('--duration', type=int, default=180,
                    help='--create 时新建轮次的持续时间（秒）。调试时给 15 之类的小值。')
    ap.add_argument('--odds', type=int, default=5,
                    help='--create 时轮次的「中奖几率」= 1/odds（默认 5 = 20%%）。设 1 = 必中。')
    a = ap.parse_args()

    if a.smoke:
        pw, br, ctx = browser()
        p = open_screen(ctx, 'tiger')
        print("URL:", p.url, "| 菜单:", p.eval_on_selector_all('.menu', 'e => e.length'))
        p.close(); br.close(); pw.stop()
        return

    pw, br, ctx = browser()

    if a.create:
        # ★ 只信 UI 的「保存成功」提示不够 —— 实测多次「保存未确认」且轮次根本没建出来。
        #   建完立刻用 API 复核；没建成功就重试（UI 保存偶发失败）。
        for attempt in range(1, 4):
            print(f"建轮次（第 {attempt} 次）:", create_round_via_ui(
                ctx, a.code, duration=str(a.duration), odds=str(a.odds)))
            time.sleep(3)
            _c, r = call('GET', f'/m/activity/winning/{_plural(a.code)}?no=1&size=20')
            lst = []
            if isinstance(r, dict):
                d = r.get('data')
                lst = d if isinstance(d, list) else (d or {}).get('content') or []
            fresh = [x for x in lst if str(x.get('duration')) == str(a.duration)
                     and x.get('status') == 'w']
            print(f"  API 复核：共 {len(lst)} 轮，匹配 duration={a.duration} 且 status=w 的 {len(fresh)} 个")
            if fresh:
                print(f"  ✓ 已建出 id={fresh[0].get('id')}")
                break
        br.close(); pw.stop()
        return

    if not a.run:
        print("用 --smoke / --create / --run")
        br.close(); pw.stop()
        return

    msgs, tns, win_tns = [], [], []      # tns=待开奖票据；win_tns=winning.record 里的真中奖

    def on_msg(w, m):
        try:
            txt = crypto.decrypt_text(m)
        except Exception:
            txt = m
        print(f"  ← {str(txt)[:200]}")
        msgs.append(txt)
        try:
            o = json.loads(txt)
        except Exception:
            return
        if not isinstance(o, dict):
            return
        router = o.get('router')
        data = (o.get('result') or {}).get('data')
        for d in (data if isinstance(data, list) else [data]):
            if isinstance(d, dict) and d.get('tradeNo'):
                # ★ 只有 winning.record 里的才是**真中奖记录**（verify/self 要的是它）；
                #   prepare.join 带的是「待开奖奖池票据」，喂给 verify 只会得「奖品不存在」。
                if router == 'winning.record':
                    win_tns.append(d['tradeNo'])
                else:
                    tns.append(d['tradeNo'])

    # 1) 嘉宾先进池（先连上并 join，再启动 —— 顺序反过来就没有时间窗口）
    print("=== ① 嘉宾进池 ===")
    g, sock = guest_ws(a.code, 120, on_msg)
    if not sock:
        print("嘉宾 WS 没连上"); br.close(); pw.stop(); return
    sock.send('winning.join.enter')
    time.sleep(1)
    sock.send('join', {'_identity': g})
    sock._rejoin = True          # 之后断线重连自动重新入池
    time.sleep(1)

    # 2) 大屏启动（同一进程内，毫秒级）
    print("\n=== ② 大屏启动（点「开始」→ 服务端推 begin）===")
    page = open_screen(ctx, a.code)
    print("  ", click_start(page))
    time.sleep(4)
    sock.send('prepare.join', {'_identity': g})

    # 2.5) ★ 关键：让雨跑一会儿，再点「结束」触发 over → 开奖 → winning.record
    #      协议（clientapp handleMessage 的 switch）：
    #        turn → prepare.join（客户端自动发）；begin=雨开始；over=雨结束
    #        → 之后服务端**推送** winning.record（中奖名单）
    #      之前只点了「开始」从没点「结束」，所以永远等不到 winning.record。
    print(f"\n=== ②.5 让雨跑 {a.rain_wait}s，然后点「结束」===")
    for _ in range(a.rain_wait // 3):
        time.sleep(3)
        if any('"begin"' in str(m) or 'begin' in str(m)[:60] for m in msgs[-6:]):
            break
    print("  点结束:", click_start(page))
    time.sleep(3)

    # 3) 等开奖（winning.record 是服务端推的）
    print("\n=== ③ 等开奖（winning.record）===")
    #    ★ 千万别用 `if tns: break` —— prepare.join 拿到的**待开奖票据**也会进 tns，
    #      那样 3 秒就跳出循环，永远等不到真正的 winning.record。
    #      要一直等到 winning.record 出现（或超时）。
    saw_over = False
    for _ in range(30):
        time.sleep(3)
        if any('"over"' in str(m)[:80] for m in msgs):
            saw_over = True
        if any('winning.record' in str(m) for m in msgs):
            break
    print(f"  收 {len(msgs)} 条消息；见过 over={saw_over}；tradeNo {len(tns)} 个")
    for m in msgs:
        if any(k in str(m) for k in ('winning.record', '"over"', '"begin"')):
            print(f"    ★ {str(m)[:220]}")

    # 4) 同一会话立刻核销
    print(f"\n=== ④ verifier/verify/self（同一会话）===")
    print(f"  待开奖票据 {len(tns)} 个 -> {dict.fromkeys(tns) or '无'}")
    print(f"  真中奖记录 {len(win_tns)} 个 -> {dict.fromkeys(win_tns) or '无'}")
    for tn in dict.fromkeys(win_tns or tns):
        c, r = call('POST', '/verifier/verify/self', {'tradeNo': tn})
        print(f"  {tn} -> [{c}] {json.dumps(r, ensure_ascii=False)[:160] if not isinstance(r,str) else r[:160]}")
    print("\n=== 中奖记录 ===")
    for pth in ('/weixin/guest/winning/record?no=1&size=10', '/verifier/verify/record'):
        c, r = call('GET', pth)
        print(f"  {pth.split('?')[0]} [{c}] {json.dumps(r, ensure_ascii=False)[:200] if not isinstance(r,str) else r[:200]}")

    out = f'{ROOT}/data/real/e2e_winning.json'
    json.dump({'code': a.code, 'guest': g, 'tradeNos': tns, 'winTradeNos': win_tns,
               'messages': msgs}, open(out, 'w'), ensure_ascii=False, indent=2)
    print(f"\n已存档 {out}")

    try:
        page.close()
    except Exception:
        pass
    br.close(); pw.stop()

    # ★ 退出码（D4 要求 0/1/2）—— 没有它，本脚本不能被 UI/CI 当判据调用。
    #   0 = 真收到中奖（③ 层闭环成立）
    #   1 = 有票据但一个都没中（链路或概率问题，会翻红）
    #   2 = 无法判定（没有票据 -> 活动没在跑；不该报成「失败」）
    if win_tns:
        print(f"\n★ 退出码 0：真中奖 {len(win_tns)} 张 -> {dict.fromkeys(win_tns)}")
        return 0
    if not tns:
        print("\n★ 退出码 2：没有待开奖票据 —— 活动未在跑，无法判定（不是失败）")
        return 2
    print(f"\n★ 退出码 1：有 {len(tns)} 张票据但 0 张中奖")
    return 1


if __name__ == '__main__':
    sys.exit(main())
