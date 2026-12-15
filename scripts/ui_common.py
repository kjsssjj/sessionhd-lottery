#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原站 UI 自动化公共件（Playwright，走中国代理）"""
import asyncio, json
from playwright.async_api import async_playwright

BASE = 'https://www.sessionhd.com/customer/index.html'
PROXY = 'http://114.249.221.157:8888'
STATE = '/root/.m_sessionhd_state.json'

async def new_pg(p, reqs=None):
    b = await p.chromium.launch(args=['--no-sandbox', '--ignore-certificate-errors'])
    ctx = await b.new_context(viewport={'width': 1500, 'height': 950}, storage_state=STATE,
                              proxy={'server': PROXY}, locale='zh-CN')
    pg = await ctx.new_page()
    if reqs is not None:
        def _h(r):
            reqs.append((r.method, r.url.replace('https://www.sessionhd.com', '')[:90]))
        pg.on('request', _h)
    return b, ctx, pg

async def boot(pg, tries=8):
    """打开 SPA 首页并等互动功能列表就绪（session/current 已加载）"""
    ok = False
    for i in range(tries):
        try:
            await pg.goto(BASE, wait_until='domcontentloaded', timeout=45000); ok = True; break
        except Exception as e:
            print('boot retry', i, str(e)[:50], flush=True); await pg.wait_for_timeout(4000)
    if not ok:
        raise RuntimeError('boot failed')
    for _ in range(4):
        try:
            await pg.wait_for_function("() => document.body.innerText.includes('活动') && document.body.innerText.length>200", timeout=40000)
            break
        except Exception:
            pass
    await pg.wait_for_timeout(1500)

async def nav(pg, cat, code, timeout=60000):
    """SPA 内跳到 /activity/<cat>/<code>?activeTab=index，等到页面含『添加』"""
    h = f'#/activity/{cat}/{code}?activeTab=index'
    await pg.evaluate("(h)=>{location.hash=h}", h)
    try:
        await pg.wait_for_function("(h)=>location.hash.startsWith(h.split('?')[0]) && document.body.innerText.includes('添加')", arg=h, timeout=timeout)
    except Exception:
        print('nav warn', cat, code, '->', pg.url.split('customer/')[-1], flush=True)
    await pg.wait_for_timeout(1500)

async def click_add(pg):
    return await pg.evaluate("""() => {
        const vis=e=>!!(e.offsetParent||e.getClientRects().length);
        const btns=[...document.querySelectorAll('button,.el-button,a')].filter(e=>{
            if(!vis(e)) return false;
            const t=(e.innerText||'').trim().replace(/\\s+/g,'');
            return t.length>0 && t.length<12 && (t.startsWith('添加')||t.startsWith('新增')||t.startsWith('新建'));
        });
        if(!btns.length) return null;
        btns[0].click(); return btns[0].innerText.trim();
    }""")

async def click_save(pg):
    return await pg.evaluate("""() => {
        const vis=e=>!!(e.offsetParent||e.getClientRects().length);
        let btns=[...document.querySelectorAll('button,.el-button')].filter(e=>vis(e) && /^(保存并继续|保存)$/.test((e.innerText||'').trim()));
        if(!btns.length){ const dlg=document.querySelector('.el-dialog'); if(dlg) btns=[...dlg.querySelectorAll('button,.el-button')].filter(e=>/^(确定|保存)$/.test((e.innerText||'').trim())); }
        if(!btns.length) return null;
        btns[0].click(); return btns[0].innerText.trim();
    }""")

async def msgs(pg):
    return await pg.evaluate("""() => [...document.querySelectorAll('.el-message, .el-message-box__message, .el-form-item__error')].map(e=>e.innerText.trim().slice(0,60)).filter(x=>x)""")

async def form_info(pg):
    return await pg.evaluate("""() => {
        const vis=e=>!!(e.offsetParent||e.getClientRects().length);
        return {
          url: location.hash,
          text: document.body.innerText.slice(0,1400),
          inputs: [...document.querySelectorAll('input,textarea')].filter(vis).slice(0,40).map((e,i)=>[i,e.type,e.placeholder,(e.value||'').slice(0,30),(e.className||'').slice(0,36),(e.getAttribute('aria-label')||'')]),
          btns: [...document.querySelectorAll('button,.el-button')].filter(vis).map(e=>e.innerText.trim()).filter(x=>x).slice(0,40)
        };
    }""")
