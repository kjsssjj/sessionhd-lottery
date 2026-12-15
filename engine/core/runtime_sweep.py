"""core.runtime_sweep —— 离线运行时巡检：真打开复刻站页面，记下浏览器实际发出的每个请求。

数据扫描只能看到「数据里写着的」素材；前端 JS/CSS 运行时拼出来的路径看不到。
本模块用一个 headless 浏览器逐页打开本地复刻站，并且：
  · **拦掉所有外站请求**（真离线）—— 记为「外链」：离线后这些都会失败；
  · 本地请求 4xx/5xx —— 记为「本地失败」（静态资源与接口分开统计）；
  · 本地请求命中素材路径（台账的 url_re）—— 记为运行时引用，交给 core.assets 台账核对「在不在、能不能用」。

页面清单由站点钩子给出：site.asset_runtime_pages(root) -> [(标签, 路径), ...]
产物：<output>/offline_assets_runtime.json （core.assets 读取其中 refs）
资源：一次只开一个浏览器、一个页面，逐页关闭；内存紧张时用 --limit 分批。
"""
import collections
import json
import os
import time
import urllib.parse

from core import context


def sweep(ledger, base=None, limit=0, only='', wait_ms=6000, log=print):
    site = context.config()
    rt = ledger.cfg.get('runtime') or {}
    base = (base or rt.get('base') or '').rstrip('/')
    if not base:
        raise RuntimeError('site.ASSETS["runtime"]["base"] 未配置')
    hook = getattr(site, 'asset_runtime_pages', None)
    if not hook:
        raise RuntimeError('site.asset_runtime_pages(root) 未声明 —— 不知道要打开哪些页面')
    pages = hook(ledger.root)
    if only:
        keys = set(only.split(','))
        pages = [p for p in pages if p[0] in keys or p[1] in keys]
    if limit:
        pages = pages[:limit]
    local_host = urllib.parse.urlparse(base).netloc

    from playwright.sync_api import sync_playwright
    refs, external, failed, per_page = [], collections.defaultdict(set), [], {}
    t0 = time.time()
    with sync_playwright() as pw:
        br = pw.chromium.launch(args=['--disable-gpu', '--mute-audio'])
        for i, (label, path) in enumerate(pages, 1):
            ctx = br.new_context(viewport={'width': 1280, 'height': 720})
            seen = {'req': 0, 'ext': 0, 'fail': 0, 'asset': 0}

            def route(r, _req=None, label=label, seen=seen):
                u = r.request.url
                host = urllib.parse.urlparse(u).netloc
                if u.startswith(('data:', 'blob:')) or host == local_host:
                    return r.continue_()
                external[u.split('#')[0]].add(label)
                seen['ext'] += 1
                for m in ledger.url_re.findall(u):
                    refs.append({'ref': m, 'source': 'runtime:' + label, 'json_path': '(外链请求)',
                                 'runtime_page': label, 'field': r.request.resource_type})
                return r.abort()

            def on_resp(resp, label=label, seen=seen):
                u = resp.url
                if urllib.parse.urlparse(u).netloc != local_host:
                    return
                seen['req'] += 1
                p = urllib.parse.urlparse(u)
                local = p.path + ('?' + p.query if p.query else '')
                for m in ledger.url_re.findall(local):
                    refs.append({'ref': m, 'source': 'runtime:' + label, 'json_path': '(运行时请求)',
                                 'runtime_page': label, 'field': resp.request.resource_type})
                    seen['asset'] += 1
                if resp.status >= 400:
                    seen['fail'] += 1
                    failed.append({'page': label, 'url': local, 'status': resp.status,
                                   'type': resp.request.resource_type})

            ctx.route('**/*', route)
            page = ctx.new_page()
            page.on('response', on_resp)
            err = ''
            try:
                page.goto(base + path, wait_until='load', timeout=30000)
                try:
                    page.wait_for_load_state('networkidle', timeout=wait_ms)
                except Exception:
                    pass
                page.wait_for_timeout(1500)
            except Exception as e:                       # noqa: BLE001
                err = '%s: %s' % (type(e).__name__, str(e)[:100])
            ctx.close()
            per_page[label] = dict(seen, path=path, error=err)
            log('  [%d/%d] %-28s 请求 %3d  素材 %3d  外链 %2d  失败 %2d %s' % (
                i, len(pages), label[:28], seen['req'], seen['asset'], seen['ext'], seen['fail'], err))
        br.close()

    static_fail = [f for f in failed if f['type'] in ('image', 'media', 'font', 'stylesheet', 'script')
                   or ledger.url_re.search(f['url'])]
    out = {
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'base': base, 'pages': len(pages),
        'seconds': round(time.time() - t0, 1),
        'summary': {
            'runtime_asset_refs': len(refs),
            'distinct_runtime_assets': len({r['ref'] for r in refs}),
            'external_urls': len(external),
            'local_failed': len(failed),
            'local_failed_static': len({f['url'] for f in static_fail}),
        },
        'external': [{'url': u, 'pages': sorted(p)} for u, p in sorted(external.items())],
        'local_failed_static': _group(static_fail),
        'local_failed_api': _group([f for f in failed if f not in static_fail]),
        'per_page': per_page,
        'refs': refs,
    }
    os.makedirs(os.path.dirname(ledger.runtime_file), exist_ok=True)
    with open(ledger.runtime_file, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def _group(fails):
    g = collections.defaultdict(lambda: {'status': set(), 'pages': set(), 'type': ''})
    for f in fails:
        e = g[f['url']]
        e['status'].add(f['status'])
        e['pages'].add(f['page'])
        e['type'] = f['type']
    return [{'url': u, 'status': sorted(e['status']), 'type': e['type'], 'pages': sorted(e['pages'])}
            for u, e in sorted(g.items())]
