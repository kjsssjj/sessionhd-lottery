#!/usr/bin/env python3
"""fetch_missing_assets.py — 遍历各端路由，把浏览器请求到但本地没有的**静态资源**
从线上补齐。

与 scan_missing_apis.py 的分工
----------------------------
  · scan_missing_apis.py  —— 找缺失的**接口**（返回 JSON 的那种）
  · fetch_missing_assets.py —— 找缺失的**静态资源**（js/css/img/fonts/audio/media）
两者都会让页面「看起来不对」，但修法完全不同，所以分开。

映射规则与 sxhd/collect.py:rewrite() 一致（本地路径 -> 线上 URL）：
  /<app>/                -> <app.cdn_prefix>
  /<app>/cdn-static/     -> https://static.newstartjx.com/
  /<app>/cdn-res/        -> https://res.sessionhd.newstartjx.com/

用法:
    python3 scripts/fetch_missing_assets.py --app client            # 只看
    python3 scripts/fetch_missing_assets.py --app all --apply       # 真下载
"""
import argparse
import collections
import json
import os
import ssl
import sys
import urllib.parse
import urllib.request

ROOT = '/Users/mac/sessionhd-rebuild'
LOCAL = 'http://127.0.0.1:18437'
ENTRY = {
    'admin':     '/admin/index.html#',
    'client':    '/client/index.html#',
    'clientapp': '/clientapp/index.html#',
    'webapps':   '/webapps/index.html#',
    'screen':    '/screen/index.html#',
}
# 各端 app 前缀对应的线上主机（与 config.BY_NAME 的 cdn_prefix 一致）
CDN_PREFIX = {
    'admin':     'https://static.newstartjx.com/sxhd/website/app/',
    'client':    'https://static.newstartjx.com/sxhd/website/app/client/',
    'clientapp': 'https://static.newstartjx.com/sxhd/website/app/clientapp/',
    'webapps':   'https://static.newstartjx.com/sxhd/website/app/webapps/',
    'screen':    'https://static.newstartjx.com/sxhd/website/app/screen/',
}
STATIC_EXT = ('.js', '.css', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg',
              '.woff', '.woff2', '.ttf', '.otf', '.eot', '.mp3', '.mp4', '.m4a',
              '.ogg', '.wav', '.json', '.ico', '.cur', '.bin', '.glb', '.gltf',
              '.fbx', '.ktx', '.ktx2', '.basis', '.wasm', '.txt', '.xml')
_CTX = ssl._create_unverified_context()


def local_to_live(app, local_path):
    """本地请求路径 -> 线上 URL。"""
    q = urllib.parse.urlparse(local_path)
    p = q.path
    base = '/' + app
    if not p.startswith(base + '/'):
        return None
    rel = p[len(base) + 1:]
    if rel.startswith('cdn-static/'):
        return 'https://static.newstartjx.com/' + rel[len('cdn-static/'):]
    if rel.startswith('cdn-res/'):
        return 'https://res.sessionhd.newstartjx.com/' + rel[len('cdn-res/'):]
    if rel.startswith('cdn-other/'):
        return None                      # 第三方，不补
    return CDN_PREFIX[app] + rel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--app', default='all')
    ap.add_argument('--wait', type=float, default=4.0)
    ap.add_argument('--apply', action='store_true', help='真下载（默认只报告）')
    a = ap.parse_args()

    sys.path.insert(0, ROOT)
    sys.path.insert(0, f'{ROOT}/scripts')
    from verify_routes import discover_routes

    apps = list(ENTRY) if a.app == 'all' else [a.app]
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    # ★ 用 headless 独立实例，别连 CDP —— 否则会和并行的 verify_routes 抢同一个浏览器
    br = pw.chromium.launch(headless=True)
    ctx = br.new_context()
    page = ctx.new_page()

    missing = collections.Counter()
    for app in apps:
        routes = discover_routes(app)
        print(f"\n════ {app}（{len(routes)} 条路由）════")
        for r in routes:
            hits = []
            def _on(resp, hits=hits):
                if resp.status >= 400:
                    u = urllib.parse.urlparse(resp.url).path
                    if u.lower().endswith(STATIC_EXT):
                        hits.append(u)
            page.on('response', _on)
            try:
                page.goto('about:blank', wait_until='commit', timeout=15000)
                page.goto(f'{LOCAL}{ENTRY[app]}{r}', wait_until='domcontentloaded', timeout=45000)
                page.reload(wait_until='domcontentloaded', timeout=45000)
                page.wait_for_timeout(int(a.wait * 1000))
            except Exception:
                pass
            page.remove_listener('response', _on)
            for u in hits:
                missing[(app, u)] += 1
        n = sum(1 for (ap_, _) in missing if ap_ == app)
        print(f"  该端缺失静态资源: {n} 个")

    print("\n════ 缺失静态资源清单 ════")
    for (app, u), n in missing.most_common(80):
        live = local_to_live(app, u)
        print(f"  {n:>3}× [{app}] {u}")
        print(f"        -> {live or '(第三方，跳过)'}")

    print(f"\n共 {len(missing)} 个")
    dst = f'{ROOT}/data/real/missing_assets.json'
    json.dump({'total': len(missing),
               'items': [{'app': ap_, 'local': u, 'live': local_to_live(ap_, u), 'hits': n}
                         for (ap_, u), n in missing.most_common()]},
              open(dst, 'w'), ensure_ascii=False, indent=2)
    print(f"清单已存 {dst}")

    if a.apply:
        print("\n════ 下载 ════")
        ok = fail = skip = 0
        for (app, u), _n in missing.most_common():
            live = local_to_live(app, u)
            if not live:
                skip += 1
                continue
            rel = urllib.parse.urlparse(u).path
            dest = os.path.join(ROOT, 'output', app, rel[len('/' + app) + 1:])
            if os.path.exists(dest) and os.path.getsize(dest) > 0:
                continue
            try:
                data = urllib.request.urlopen(live, timeout=30, context=_CTX).read()
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                open(dest, 'wb').write(data)
                ok += 1
                print(f"  ✅ {len(data):>8}B  {rel}")
            except Exception as e:
                fail += 1
                print(f"  ❌ {rel}  {type(e).__name__}: {str(e)[:50]}")
        print(f"\n  成功 {ok} / 失败 {fail} / 跳过(第三方) {skip}")

    try:
        page.close()
    except Exception:
        pass
    br.close()
    pw.stop()


if __name__ == '__main__':
    main()
