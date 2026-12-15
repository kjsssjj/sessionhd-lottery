#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓原站 22 个列表接口当前内容，存 data/orig_lists_now.json 并打印条数"""
import asyncio, json, sys
from playwright.async_api import async_playwright
sys.path.insert(0, '/opt/sessionhd-lottery/engine')
import adapters.sessionhd  # noqa
from sxhd import crypto as C

OUT = '/opt/sessionhd-lottery/data/orig_lists_now.json'
PATHS = [f'/m/activity/game/{g}?activityId=129015' for g in
         ['answers', 'beats', 'boomys', 'circletouchs', 'cornucopias', 'energybars', 'hecombines',
          'horizontals', 'jumpings', 'lightups', 'lrclicks', 'lrslides', 'moneys', 'rhythms',
          'shake3ds', 'shoots', 'slices', 'sports', 'tugofwars', 'verticals']] + \
        ['/m/activity/lottery/lotdraws?activityId=129015', '/m/activity/lottery/welfares?activityId=129015']

def dec(t):
    t = (t or '').strip()
    if t.startswith('"'):
        try: return C.decrypt_text(json.loads(t))
        except Exception: pass
    return t

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=['--no-sandbox', '--ignore-certificate-errors'])
        ctx = await b.new_context(viewport={'width': 1400, 'height': 900},
                                  storage_state='/root/.m_sessionhd_state.json',
                                  proxy={'server': 'http://114.249.221.157:8888'}, locale='zh-CN')
        pg = await ctx.new_page()
        ok = False
        for i in range(8):
            try:
                await pg.goto('https://www.sessionhd.com/customer/index.html#/activity/setup/hudong',
                              wait_until='domcontentloaded', timeout=45000)
                ok = True; break
            except Exception as e:
                print('retry', i, str(e)[:60], flush=True); await pg.wait_for_timeout(4000)
        if not ok:
            print('goto failed'); await b.close(); return
        await pg.wait_for_timeout(6000)
        res = await pg.evaluate("""async (paths) => {
            const out={};
            for (const p of paths) {
                try { const r = await fetch(p, {credentials:'include'}); out[p]=[r.status, (await r.text()).slice(0,500000)]; }
                catch(e){ out[p]=[0, String(e)]; }
            }
            return out;
        }""", PATHS)
        final = {}
        for pth, v in res.items():
            d = dec(v[1])
            try:
                j = json.loads(d); data = j.get('data') or []
                print(pth.split('/')[-1].split('?')[0], v[0], len(data), [ (x.get('name'), x.get('id')) for x in data][:4])
            except Exception as e:
                data = None; print(pth, v[0], 'parse err', str(e)[:60], d[:100])
            final[pth] = {'status': v[0], 'dec': d}
        json.dump(final, open(OUT, 'w'), ensure_ascii=False)
        await b.close()

asyncio.run(main())
