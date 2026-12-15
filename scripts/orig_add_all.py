#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原站：对 22 个互动功能逐个「点添加 → 用默认值保存」，记录成功/失败原因与接口回包"""
import asyncio, json, sys
from playwright.async_api import async_playwright
sys.path.insert(0, '/opt/sessionhd-lottery/engine')
import adapters.sessionhd  # noqa
from sxhd import crypto as C

OUT = '/opt/sessionhd-lottery/data/orig_add_results.jsonl'
CODES = [('game', c) for c in ['answer', 'beat', 'boomy', 'circletouch', 'cornucopia', 'hecombine',
         'horizontal', 'jumping', 'lightup', 'lrclick', 'lrslide', 'money', 'rhythm', 'shake3d',
         'shoot', 'slice', 'sport', 'tugofwar', 'vertical', 'energybar']] + \
        [('lottery', 'lotdraw'), ('lottery', 'welfare')]

def dec(t):
    t = (t or '').strip()
    if t.startswith('"'):
        try: return C.decrypt_text(json.loads(t))
        except Exception: pass
    return t

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=['--no-sandbox', '--ignore-certificate-errors'])
        ctx = await b.new_context(viewport={'width': 1500, 'height': 950},
                                  storage_state='/root/.m_sessionhd_state.json',
                                  proxy={'server': 'http://114.249.221.157:8888'}, locale='zh-CN')
        pg = await ctx.new_page()
        resp_log = []
        async def on_resp(r):
            if r.request.method != 'GET':
                try:
                    t = await r.text()
                except Exception:
                    t = ''
                resp_log.append((r.request.method, r.url.replace('https://www.sessionhd.com', '')[:80], r.status, dec(t)[:200]))
        pg.on('response', lambda r: asyncio.create_task(on_resp(r)))
        for i in range(8):
            try:
                await pg.goto('https://www.sessionhd.com/customer/index.html#/activity/setup/hudong',
                              wait_until='domcontentloaded', timeout=45000); break
            except Exception:
                await pg.wait_for_timeout(4000)
        f = open(OUT, 'w')
        for cat, code in CODES:
            rec = {'cat': cat, 'code': code}
            try:
                h = f'#/activity/{cat}/{code}?activeTab=index'
                await pg.evaluate("(h) => { location.hash = h }", h)
                await pg.wait_for_function("(h) => location.hash.startsWith(h.split('?')[0]) && document.body.innerText.includes('添加')", arg=h, timeout=60000)
                await pg.wait_for_timeout(2000)
                rec['url1'] = pg.url.split('customer/')[-1]
                clicked = await pg.evaluate("""() => {
                    const vis=e=>!!(e.offsetParent||e.getClientRects().length);
                    const btns=[...document.querySelectorAll('button, .el-button, a')].filter(e=>{ if(!vis(e)) return false; const t=(e.innerText||'').trim().replace(/\s+/g,''); return t.length>0 && t.length<12 && (t.startsWith('添加')||t.startsWith('新增')||t.startsWith('新建')); });
                    if(!btns.length) return null;
                    btns[0].click(); return btns[0].innerText.trim();
                }""")
                rec['add_btn'] = clicked
                await pg.wait_for_timeout(3500)
                rec['url2'] = pg.url.split('customer/')[-1]
                # 编辑页默认值保存
                n_before = len(resp_log)
                saved = await pg.evaluate("""() => {
                    const vis = e => !!(e.offsetParent || e.getClientRects().length);
                    let btns=[...document.querySelectorAll('button, .el-button')].filter(e=>vis(e) && /^(保存并继续|保存)$/.test((e.innerText||'').trim()));
                    if(!btns.length) {
                        const dlg=document.querySelector('.el-dialog');
                        if(dlg) btns=[...dlg.querySelectorAll('button, .el-button')].filter(e=>/^(确定|保存)$/.test((e.innerText||'').trim()));
                    }
                    if(!btns.length) return null;
                    btns[0].click(); return btns[0].innerText.trim();
                }""")
                rec['save_btn'] = saved
                await pg.wait_for_timeout(4500)
                msgs = await pg.evaluate("""() => [...document.querySelectorAll('.el-message, .el-message-box__message, .el-form-item__error')].map(e=>e.innerText.trim().slice(0,60)).filter(x=>x)""")
                rec['msgs'] = msgs[:5]
                rec['non_get'] = resp_log[n_before:][-5:]
                rec['url3'] = pg.url.split('customer/')[-1]
            except Exception as e:
                rec['err'] = str(e)[:120]
            f.write(json.dumps(rec, ensure_ascii=False) + '\n'); f.flush()
            print(code, '|', rec.get('add_btn'), '|', rec.get('save_btn'), '|', rec.get('msgs'), '|', rec.get('err', ''), flush=True)
        f.close()
        await b.close()

asyncio.run(main())
