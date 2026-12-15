#!/usr/bin/env python3
"""运行时需求面采集 —— 跑遍五端所有路由，记录**每一个**请求。

为什么不用静态抽取：uni-app/webpack 的 API 路径是拼接出来的，
正则抓不到（实测 client/clientapp/webapps/screen 全 0 条）。

产出：每条**唯一请求** -> 本地状态 / 线上状态 / 谁在用。
判据：
  local 2xx  -> 本地有
  local 4xx/5xx + live 2xx  -> ★真缺口
  local 4xx/5xx + live 4xx  -> 应用自身（前端容忍）
  第三方 CDN  -> 不判（线上也走外网）

用法: python3 scripts/collect_needs.py --wait 2
输出: data/real/needs_runtime.json
"""
import argparse, json, os, re, sys, time
from collections import defaultdict

BASE = 'http://127.0.0.1:18437'
APPS = {
    'admin':     '/admin/index.html#',
    'client':    '/client/index.html#',
    'clientapp': '/clientapp/index.html#',
    'webapps':   '/webapps/index.html#',
    'screen':    '/screen/index.html#',
}
STATIC_EXT = ('.js', '.css', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp',
              '.woff', '.woff2', '.ttf', '.eot', '.otf', '.ico')
MEDIA_EXT = ('.mp3', '.wav', '.ogg', '.m4a', '.mp4', '.webm')

# 这些前缀的响应是**加密**的：HTTP 200 只说明送到了，结论在解密后信封的 status 里
ENCRYPT_PREFIXES = ('/m/', '/weixin/', '/auth/')


def routes_of(app):
    """从构建产物抽路由（与 audit_all.py 同法）。"""
    d = 'output/' + app
    s = ''
    for root, _, files in os.walk(d):
        for f in files:
            if f.endswith('.js'):
                try:
                    s += open(os.path.join(root, f), encoding='utf-8', errors='replace').read()
                except Exception:
                    pass
    out = set()
    for m in re.finditer(r'path\s*:\s*[`"\']([^`"\']{2,120})[`"\']', s):
        p = m.group(1)
        if p.startswith('/') and '$' not in p and '*' not in p:
            out.add(p)
    for m in re.finditer(r'"(pages/[a-zA-Z0-9_/\-]{2,80})"', s):
        out.add('/' + m.group(1))
    return sorted(out)


def collect(wait):
    from playwright.sync_api import sync_playwright
    # ★ 开跑前自检：服务不在就大声报错，别静默产出 0。
    #   踩过两次 —— 「0 条需求」和「服务没起」在结果里长得一模一样，
    #   是假阴性，比没有工具更坏。
    import urllib.request
    try:
        urllib.request.urlopen(BASE + '/', timeout=6).read(64)
    except Exception as e:
        raise SystemExit(f'  ✗ 服务未运行（{BASE}）：{e}\n'
                         f'    先 cd /Users/mac/sessionhd-rebuild && python3 -u server/run.py')
    needs = {}          # path -> {apps:set, n, st:set}

    pw = sync_playwright().start()
    br = pw.chromium.launch(headless=True)
    ctx = br.new_context(viewport={'width': 1600, 'height': 900})
    page = ctx.new_page()

    def on_resp(r):
        u = r.url
        if not u.startswith(BASE):
            return                      # 第三方 CDN 不判（线上也走外网）
        # ★ 保留 query：剥掉会让「靠 query 取数」的端点对照失真
        #   （实测 /m/dictionaries 不带 ?groupCode 线上确实 404，带上是 200/111 条）。
        p_full = u.replace(BASE, '')
        p_bare = p_full.split('?')[0]   # 仅用于静态后缀判定
        if p_bare.endswith(STATIC_EXT) and '/index.html' not in p_bare:
            return                      # 自己的构建产物不算需求
        e = needs.setdefault(p_full, {'apps': set(), 'n': 0, 'st': set(), 'env': set()})
        e['apps'].add(cur['app']); e['n'] += 1; e['st'].add(r.status)
        # ★ 记录**信封业务态**（HTTP 200 ≠ 可用；结论在解密后信封的 status 里）。
        #   只对加密前缀取样，且失败不影响主流程。
        if p_bare.startswith(ENCRYPT_PREFIXES):
            try:
                from core import context as _cx
                body = (r.text() or '').strip()
                if body:
                    env = json.loads(_cx.decrypt_text(body))
                    if isinstance(env, dict) and 'status' in env:
                        e['env'].add(str(env.get('status')))
            except Exception:
                e['env'].add('?')

    page.on('response', on_resp)
    cur = {'app': ''}

    for app, pre in APPS.items():
        rs = routes_of(app)
        print(f'\n  {app}: {len(rs)} 条路由', flush=True)
        for rt in rs:
            cur['app'] = app
            try:
                page.goto('about:blank')
                page.goto(BASE + pre + rt, wait_until='domcontentloaded', timeout=25000)
                page.wait_for_timeout(int(wait * 1000))
            except Exception:
                pass
    br.close(); pw.stop()
    return {p: {'apps': sorted(v['apps']), 'n': v['n'], 'st': sorted(v['st']),
                'env': sorted(v.get('env') or [])}
            for p, v in sorted(needs.items())}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--wait', type=float, default=2.0)
    a = ap.parse_args()
    n = collect(a.wait)
    os.makedirs('data/real', exist_ok=True)
    json.dump(n, open('data/real/needs_runtime.json', 'w'), ensure_ascii=False, indent=1)

    print(f'\n════ 唯一请求 {len(n)} 条 ════')
    bad = {p: v for p, v in n.items() if any(s >= 400 for s in v['st'])}
    ok = len(n) - len(bad)
    print(f'  本地 2xx: {ok} · 本地有 4xx/5xx: {len(bad)}')
    # ★ 信封业务态分布：HTTP 200 ≠ 可用，结论在解密后信封的 status 里
    from collections import Counter
    ec = Counter()
    for v in n.values():
        for x in (v.get('env') or []):
            ec[x] += 1
    if ec:
        print(f'  信封 status 分布: {dict(ec)}')
    print(f'\n  本地非 2xx 清单（待线上对照）:')
    for p, v in sorted(bad.items(), key=lambda x: -x[1]['n'])[:60]:
        print(f"    {v['n']:3}x {sorted(v['st'])} {p[:76]}  {','.join(v['apps'])}")
    # ★ 非 'ok' 的业务态（HTTP 却是 2xx）—— 最容易被误当成功的一类
    biz = {p: v for p, v in n.items()
           if (v.get('env') and any(e not in ('ok',) for e in v['env']))
           and not any(s >= 400 for s in v['st'])}
    if biz:
        print(f'\n  ★ 2xx 但信封非 ok 的端点 {len(biz)} 条（业务态，不是成功）:')
        for p, v in sorted(biz.items(), key=lambda x: -x[1]['n'])[:40]:
            print(f"    {v['n']:3}x env={sorted(v['env'])} {p[:70]}")
    print('\n  -> data/real/needs_runtime.json')


if __name__ == '__main__':
    main()
