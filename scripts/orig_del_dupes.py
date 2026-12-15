#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原站：删除两条重复轮次（beats 584910, horizontals 584916）"""
import asyncio, json, sys
from playwright.async_api import async_playwright
sys.path.insert(0, '/opt/sessionhd-lottery/engine')
import adapters.sessionhd  # noqa
from sxhd import crypto as C

TARGETS = [('/m/activity/game/beats', 584910), ('/m/activity/game/horizontals', 584916)]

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
        for i in range(8):
            try:
                await pg.goto('https://www.sessionhd.com/customer/index.html#/activity/setup/hudong',
                              wait_until='domcontentloaded', timeout=45000); break
            except Exception:
                await pg.wait_for_timeout(4000)
        await pg.wait_for_timeout(6000)
        for path, rid in TARGETS:
            body = C.encrypt_text(json.dumps({'id': rid}))
            res = await pg.evaluate("""async ([path, body]) => {
                const r = await fetch(path, {method:'DELETE', credentials:'include',
                    headers:{'Content-Type':'application/json','Accept':'application/json'}, body});
                return [r.status, (await r.text()).slice(0,400)];
            }""", [path, body])
            print('DEL', path, rid, res[0], str(dec(res[1]))[:200], flush=True)
        await b.close()

asyncio.run(main())
