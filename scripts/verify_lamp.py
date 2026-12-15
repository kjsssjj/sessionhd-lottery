#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_lamp.py — 跑马灯（lamp）大屏真浏览器验收（LAMP，临时根，不碰常驻数据）。

复制 data/（不含素材缓存、tmp、备份）到临时根起真服务，Playwright 打开
/screen/#/lamp，点页面底栏「开始/结束」：
  L1 开抽后轮次=i 且预抽已落库        L2 大屏 i 帧带 preGuestIdList
  L3 手机端 /weixin/lottery/lamp/get 不含预抽名单（防开奖前泄露）
  L4 中途刷新大屏无报错（浏览器自动播放策略提示单列不计）
  L5 结束后轮次=o 且中奖人==预抽人    L6 无 material/destroy/TypeError
  L7 结束弹窗显示的就是落库中奖人（中途刷新后同样要弹）
用法：python3 scripts/verify_lamp.py [--no-reload]；截图 output/evidence/lamp/。
"""
import json, os, shutil, sqlite3, sys, time, secrets, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'capability'))
import runtime_kit as rk  # noqa

EVID = os.path.join(ROOT, 'output', 'evidence', 'lamp')
os.makedirs(EVID, exist_ok=True)
SKIP = {'material_cache', 'tmp', 'backups'}


def seed(tmp):
    src, dst = os.path.join(ROOT, 'data'), os.path.join(tmp, 'data')
    os.makedirs(dst, exist_ok=True)
    for n in os.listdir(src):
        if n in SKIP or '.bak' in n or n.startswith('state.db'):
            continue
        s = os.path.join(src, n)
        (shutil.copytree if os.path.isdir(s) else shutil.copy2)(s, os.path.join(dst, n))
    a = sqlite3.connect(os.path.join(src, 'state.db'))
    b = sqlite3.connect(os.path.join(dst, 'state.db'))
    a.backup(b); a.close(); b.close()
    if not os.path.exists(os.path.join(tmp, 'avatar')):
        os.symlink(os.path.join(ROOT, 'avatar'), os.path.join(tmp, 'avatar'))   # 头像池，只读
    mc = os.path.join(dst, 'material_cache')
    if not os.path.exists(mc):
        os.symlink(os.path.join(src, 'material_cache'), mc)   # 只读素材，省拷贝


def db(tmp, sql, *a):
    c = sqlite3.connect(os.path.join(tmp, 'data', 'state.db'))
    try:
        return c.execute(sql, a).fetchall()
    finally:
        c.close()


def main():
    from playwright.sync_api import sync_playwright
    token = secrets.token_urlsafe(16)
    tmp, _ = rk.clone_root()
    seed(tmp)
    port = rk.free_port(); base = 'http://127.0.0.1:%d' % port
    proc, log = rk.spawn(tmp, port, {'SESSIONHD_ADMIN_TOKEN': token})
    res = {}
    try:
        assert rk.wait_http(base, '/m/setup', 60), '起服失败 %s' % log
        rid = db(tmp, "select id from winning_round where category='lamp' and display='1' "
                      "union all select id from winning_round where category='lamp' order by 1 limit 1")[0][0]
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(viewport={'width': 1600, 'height': 900})
            errs, frames, autoplay = [], [], []
            pg.on('pageerror', lambda e: (autoplay if 'interact with the document' in str(e) else errs).append(str(e)))
            # 浏览器自动播放策略（刷新后无用户手势时 play() 被拒）不是页面缺陷，单列不计
            pg.on('console', lambda m: (autoplay if 'interact with the document' in m.text else errs).append(m.text) if m.type == 'error' else None)
            def on_ws(ws):
                ws.on('framesent', lambda d: frames.append(('out', str(d)[:4000])))
                ws.on('framereceived', lambda d: frames.append(('in', str(d)[:20000])))
            pg.on('websocket', on_ws)
            badr = []
            pg.on('response', lambda r: badr.append('%s %s' % (r.status, r.url.replace(base, ''))) if r.status >= 400 else None)
            sys.path.insert(0, ROOT)
            from sxhd import crypto

            def dec(t):
                for _ in range(3):
                    try:
                        o = json.loads(t)
                    except Exception:
                        try:
                            t = crypto.decrypt_text(t); continue
                        except Exception:
                            return t
                    if isinstance(o, str):
                        t = o; continue
                    return o
                return t

            pg.goto(base + '/screen/index.html#/lamp', wait_until='networkidle')
            pg.wait_for_timeout(5000)
            pg.screenshot(path=os.path.join(EVID, '1-ready.png'))
            print('加载失败的请求:', badr[:12])
            if '--probe' in sys.argv:
                print('WS 帧 in/out:', sum(1 for d,_ in frames if d=='in'), sum(1 for d,_ in frames if d=='out'))
                for d, raw in frames[:12]:
                    print(d, str(dec(raw))[:160])
                print(open(log, errors='ignore').read()[-1500:])
                return
            def status_frames():
                out = []
                for d, raw in frames:
                    if d != 'in' or 'lamp' not in raw and len(raw) < 40:
                        pass
                    o = dec(raw)
                    if isinstance(o, dict) and 'frame.lamp.status' in json.dumps(o, ensure_ascii=False)[:200]:
                        out.append(o)
                return out

            def phone_get():
                raw = urllib.request.urlopen(base + '/weixin/lottery/lamp/get', timeout=10).read().decode()
                return dec(raw)

            btn = pg.get_by_text('开始/结束')
            n0 = len(db(tmp, "select * from winning_record where roundId=?", rid))
            btn.click(); pg.wait_for_timeout(4000)
            pg.screenshot(path=os.path.join(EVID, '2-running.png'))
            got_i = db(tmp, "select id from winning_round where category='lamp' and status='i'")
            if got_i:
                rid = got_i[0][0]
            print('开抽轮次 id', rid, '开抽阶段错误:', errs[:])
            st = db(tmp, "select status from winning_round where id=?", rid)[0][0]
            pre = [r[0] for r in db(tmp, "select guestId from winning_record where roundId=? and isVoided=0", rid)]
            res['L1 开抽后轮次=i 且预抽已落库'] = (st == 'i' and len(pre) > 0, 'status=%s 预抽 %d 人' % (st, len(pre)))
            sf = status_frames()
            got = None
            for o in sf:
                txt = json.dumps(o, ensure_ascii=False)
                if 'preGuestIdList' in txt:
                    got = o
            res['L2 大屏 i 帧带 preGuestIdList'] = (got is not None, '收到 status 帧 %d 个' % len(sf))
            ph = phone_get()
            res['L3 手机端 /get 不含预抽名单'] = ('preGuestIdList' not in json.dumps(ph, ensure_ascii=False), str(ph)[:120])
            # 中途刷新大屏（恢复路径）
            errs_before = len(errs)
            fr_mark = len(frames)
            if '--no-reload' not in sys.argv:
                pg.reload(wait_until='networkidle'); pg.wait_for_timeout(5000)
            pg.screenshot(path=os.path.join(EVID, '3-resumed.png'))
            res['L4 中途刷新无报错'] = (len(errs) == errs_before, errs[errs_before:][:3])
            print('刷新后错误:', errs[errs_before:])
            e2 = len(errs)
            pg.get_by_text('开始/结束').click()
            for t in (2, 5, 10, 16):
                pg.wait_for_timeout(1000 * (t - (0 if t == 2 else {5: 2, 10: 5, 16: 10}[t])))
                pg.screenshot(path=os.path.join(EVID, '4-over-%ds.png' % t))
            popup = pg.evaluate("()=>[...document.querySelectorAll('[class*=dialog],[class*=popup],[class*=result],[class*=record],[class*=winner]')].filter(e=>e.offsetParent).map(e=>e.innerText.trim().slice(0,80)).filter(Boolean).slice(0,5)")
            print('结束后弹窗文字:', popup)
            names = [r[0] for r in db(tmp, "select nickname from winning_record where roundId=? and isVoided=0", rid)]
            shown = popup[0].split('\n') if popup else []
            res['L7 结束弹窗显示的就是落库中奖人（不重复）'] = (bool(names) and sorted(n for n in shown if n in names) == sorted(names), '弹窗 %s / 落库 %s' % (shown, names))
            print('结束阶段错误:', errs[e2:])
            def brief(o):
                if not isinstance(o, dict): return str(o)[:100]
                r = o.get('router'); res = o.get('result')
                d = res.get('data') if isinstance(res, dict) else res
                if isinstance(d, dict):
                    keys = {k: (v.get('status') if isinstance(v, dict) and 'status' in v else (len(v) if isinstance(v, list) else '…')) for k, v in d.items()}
                    if isinstance(d.get('preGuestIdList'), list): keys['pre'] = d['preGuestIdList']
                    inner = [v for v in d.values() if isinstance(v, dict)]
                    for v in inner:
                        if 'preGuestIdList' in v: keys['inner.pre'] = v['preGuestIdList']
                        if 'status' in v: keys['inner.status'] = v['status']
                    return '%s %s' % (r, keys)
                return '%s %s' % (r, str(d)[:80])
            for d, raw in frames[fr_mark:]:
                o = dec(raw)
                t = json.dumps(o, ensure_ascii=False) if not isinstance(o, str) else o
                if 'lamp' in t[:300]:
                    print('  ', d, brief(o))
            pg.screenshot(path=os.path.join(EVID, '4-over.png'))
            st2 = db(tmp, "select status from winning_round where id=?", rid)[0][0]
            post = [r[0] for r in db(tmp, "select guestId from winning_record where roundId=? and isVoided=0", rid)]
            res['L5 结束后轮次=o 且中奖人==预抽人'] = (st2 == 'o' and sorted(post) == sorted(pre), 'status=%s 预抽 %s 落库 %s' % (st2, pre, post))
            bad = [e for e in errs if 'material' in e or 'destroy' in e or 'TypeError' in e]
            res['L6 全程无 material/destroy/TypeError'] = (not bad, bad[:3])
            for k, (ok, note) in res.items():
                print('%s %s  %s' % ('✓' if ok else '✗', k, note))
            print('LAMP：%d/%d' % (sum(v[0] for v in res.values()), len(res)))
            print('全部控制台错误(前5):', errs[:5], '｜自动播放策略提示:', len(autoplay))
            print('加载失败的请求:', badr[:8])
            br.close()
    finally:
        rk.stop(proc) if hasattr(rk, 'stop') else proc.terminate()
        print('tmp', tmp, 'log', log)
    return 0 if res and all(v[0] for v in res.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
