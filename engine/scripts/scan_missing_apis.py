#!/usr/bin/env python3
"""scan_missing_apis.py — 遍历各端路由，把「页面需要的、本地没有的接口」全扫出来。

为什么需要
----------
路由渲染出「空白」往往不是静态资源缺失，而是**页面挂载了但拿不到数据**。
把每条路由跑一遍、记录所有 4xx/5xx 的接口请求，就得到一份「待补 Mock 清单」，
比逐页肉眼找高效得多。

用法:
    python3 scripts/scan_missing_apis.py                 # 全部端
    python3 scripts/scan_missing_apis.py --app clientapp
    python3 scripts/scan_missing_apis.py --app clientapp --wait 4
"""
import argparse
import collections
import json
import os
import sys
import urllib.parse

ROOT = '/Users/mac/sessionhd-rebuild'
LOCAL = 'http://127.0.0.1:18437'
ENTRY = {
    'admin':     '/admin/index.html#',
    'client':    '/client/index.html#',
    'clientapp': '/clientapp/index.html#',
    'webapps':   '/webapps/index.html#',
    'screen':    '/screen/index.html#',
}
sys.path.insert(0, ROOT)
sys.path.insert(0, f'{ROOT}/scripts')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--app', default='all')
    ap.add_argument('--wait', type=float, default=3.5)
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args()

    from verify_routes import discover_routes
    apps = list(ENTRY) if a.app == 'all' else [a.app]

    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    br = pw.chromium.connect_over_cdp('http://127.0.0.1:9222')
    ctx = br.contexts[0] if br.contexts else br.new_context()
    page = ctx.new_page()

    missing = collections.Counter()          # 端点 -> 命中路由数
    where = collections.defaultdict(set)
    for app in apps:
        routes = discover_routes(app)
        if a.limit:
            routes = routes[:a.limit]
        print(f"\n════ {app}（{len(routes)} 条）════")
        for r in routes:
            hits = []
            def _on_resp(resp, hits=hits):
                if resp.status >= 400:
                    u = resp.url
                    if '/cdn-' in u or '/fonts/' in u or '/js/' in u or '/css/' in u or '/img/' in u:
                        return          # 静态资源另算
                    hits.append((resp.status, urllib.parse.urlparse(u).path))
            page.on('response', _on_resp)
            try:
                page.goto('about:blank', wait_until='commit', timeout=15000)
                page.goto(f'{LOCAL}{ENTRY[app]}{r}', wait_until='domcontentloaded', timeout=45000)
                page.reload(wait_until='domcontentloaded', timeout=45000)
                page.wait_for_timeout(int(a.wait * 1000))
            except Exception:
                pass
            page.remove_listener('response', _on_resp)
            for st, path in hits:
                missing[(st, path)] += 1
                where[(st, path)].add(f"{app}{r}")
            if hits:
                print(f"  {r:<38} {len(hits)} 个缺失接口")
    print("\n════ 待补 Mock 清单（按命中路由数排序）════")
    for (st, path), n in missing.most_common(60):
        print(f"  {n:>3}× [{st}] {path}")
    print(f"\n共 {len(missing)} 个不同端点")
    dst = f'{ROOT}/data/real/missing_apis.json'
    json.dump({'total': len(missing),
               'endpoints': [{'status': st, 'path': p, 'hits': n,
                              'routes': sorted(where[(st, p)])[:8]}
                             for (st, p), n in missing.most_common()]},
              open(dst, 'w'), ensure_ascii=False, indent=2)
    print(f"已存 {dst}")
    try:
        page.close()
    except Exception:
        pass
    br.close()
    pw.stop()


if __name__ == '__main__':
    main()
