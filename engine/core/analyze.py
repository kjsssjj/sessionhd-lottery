#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.analyze —— 站点分析引擎（v2）。

v1 的三个硬伤（都被实际踩到过）：
  ① **API 正则只认 `m|api|auth` 前缀** —— 而本项目主力前缀是 `/weixin/`，
     另有 `/alone/` `/verifier/` `/h5/`。v1 把它们全漏了。
  ② **不抽 HTTP 方法** —— `GET /m/path` 与 `PUT /m/path` 在 v1 里长得一样，
     导致「只有 GET、写方法 405」这类缺口要等用户报才发现。
  ③ **不抽参数** —— `?groupCode=` / body 字段全靠人去 JS 里挖，
     于是「参数名猜错」（把 A 写成 B）反复发生。

v2 补上，并额外做两件 v1 没有的事：
  ④ **合并运行时观测**（`data/real/needs_runtime.json`）：静态抽不到的
     （uni-app/webpack 的拼接路径）用运行时补齐，并带上**信封业务态**。
  ⑤ **变更检测**：与上次分析对比，报出**新增/消失**的路由与接口
     —— 站点会重新构建，hash 与接口面都会变。

产出 `output/analysis/<app>.json` + `REPORT.md` + `CHANGES.md`。
"""
import json
import os
import re
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Set

# ── 全部实测见过的前缀（v1 只有 m|api|auth）────────────────────────
API_PREFIXES = ('m', 'weixin', 'auth', 'alone', 'verifier', 'h5', 'api',
                'external', 'client', 'clientapp', 'screen', 'static')

# ── 路由 ───────────────────────────────────────────────────────────
# 单值：path:'/x'  path:"/x"  path:`/x`
RE_ROUTE = re.compile(r"""\bpath\s*:\s*[`'"]([^`'"]{1,80})[`'"]""")
# 数组：path:['/a','/b']（多路径一条记录，v1 完全漏掉）
RE_ROUTE_ARR = re.compile(r"""\b(?:path|to|redirect)\s*:\s*\[([^\]]{2,400})\]""")
RE_STR_IN_ARR = re.compile(r"""[`'"]([^`'"]{1,80})[`'"]""")
RE_PAGES = re.compile(r"""[`'"]((?:\.?/?)(?:pages|views|screens)/[a-zA-Z0-9_/\-]{2,60})[`'"]""")

# ── 接口调用点：带方法（v1 没有）───────────────────────────────────
#   X.get('/path')   X.post(`/path`)   ...
RE_CALL = re.compile(
    r"""\.(get|post|put|delete|patch|head|options)\(\s*[`'"]([^`'"]{1,140})[`'"]""")
#   axios(config): {url:'/x', method:'post'}
RE_AXIOS_URL = re.compile(r"""\burl\s*:\s*[`'"]([^`'"]{1,140})[`'"]""")
RE_AXIOS_METHOD = re.compile(r"""\bmethod\s*:\s*[`'"](get|post|put|delete|patch)[`'"]""")
# 模板字面量拼接： `/weixin/game/${x}/detail` —— 记录**形状**（把 ${..} 换成 {}）
RE_TEMPLATE_API = re.compile(
    r"""[`'"](\/?(?:%s)/[^`'"]*?\$\{[^}]+\}[^`'"]*?)[`'"]""" % '|'.join(API_PREFIXES))

# ── 参数：query key 与常见 body 字段（v1 没有）──────────────────────
RE_QUERY_KEY = re.compile(r"""[?&]([a-zA-Z_][a-zA-Z0-9_]{1,30})=""")

# ── WS ─────────────────────────────────────────────────────────────
RE_WS_ROUTER = re.compile(r"""[`'"]([a-z][a-zA-Z0-9_]*\.[a-zA-Z0-9_]+)[`'"]""")
RE_SEND = re.compile(r"""sendMessage\(\s*[`'"]([^`'"]+)[`'"]""")
RE_HANDLER = re.compile(r"""messageHandler\[["']?([a-zA-Z0-9_]+)["']?]""")
RE_SOCKET_PATH = re.compile(r"""[`'"]([a-z0-9/_\-]*ws/[a-z0-9/_\-]+)[`'"]""")

# WS router 的「头」有两个来源，**都不该写死在 core 里**：
#   ① 从 JS 中发现的 messageHandler 键（handlers，通用信号）
#   ② 适配器声明的 ws_hints（站点补充，可为空）
# 早先这里是一份 24 个业务频道名的硬编码白名单，后果是：换一个目标站，
# 它自己的频道会被静默丢弃 —— 引擎只看得见「被告诉过要看」的东西。


def _norm_api(p: str) -> str:
    """接口路径归一：补前导斜杠；`x/${v}/y` -> `x/{}/y`（形状）。"""
    p = p.strip()
    if not p.startswith('/'):
        p = '/' + p
    p = re.sub(r'\$\{[^}]+\}', '{}', p)
    return p


def _looks_like_api(p: str) -> bool:
    seg = p.strip().lstrip('/').split('?')[0].split('/')[0]
    return seg in API_PREFIXES


def scan_js(js_dir: str, ws_hints: Iterable[str] = ()) -> Dict[str, Any]:
    """扫描 JS 目录，抽路由 / 页面 / 接口 / WS。

    ws_hints：适配器提供的 WS 频道名补充（site-specific），默认为空。
               通用发现（messageHandler 键）优先，hints 只做兜底。
    """
    routes: Set[str] = set()
    pages: Set[str] = set()
    apis: Dict[str, Set[str]] = defaultdict(set)      # path -> {methods}
    qkeys: Dict[str, Set[str]] = defaultdict(set)      # path -> {query keys}
    routers: Set[str] = set()
    sends: Set[str] = set()
    handlers: Set[str] = set()
    ws_paths: Set[str] = set()
    n_files = n_bytes = 0
    n_methodless = 0

    for dp, _, fns in os.walk(js_dir):
        for fn in fns:
            if not fn.endswith('.js'):
                continue
            p = os.path.join(dp, fn)
            try:
                s = open(p, encoding='utf-8', errors='replace').read()
            except OSError:
                continue
            n_files += 1
            n_bytes += len(s)

            # 路由（单值 + 数组）
            routes.update(RE_ROUTE.findall(s))
            for arr in RE_ROUTE_ARR.findall(s):
                routes.update(RE_STR_IN_ARR.findall(arr))
            pages.update(RE_PAGES.findall(s))

            # 接口：带方法的调用点
            for meth, path in RE_CALL.findall(s):
                if _looks_like_api(path):
                    apis[_norm_api(path)].add(meth.upper())
            # axios({url,method}) 配置对象
            for path in RE_AXIOS_URL.findall(s):
                if _looks_like_api(path):
                    m = RE_AXIOS_METHOD.search(s)
                    apis[_norm_api(path)].add(m.group(1).upper() if m else '?')
            # 模板字面量拼接（记录形状）
            for path in RE_TEMPLATE_API.findall(s):
                apis[_norm_api(path)].add('?')
                n_methodless += 1

            # 参数：query key
            for k in RE_QUERY_KEY.findall(s):
                qkeys['_all'].add(k)

            # WS
            sends.update(RE_SEND.findall(s))
            handlers.update(RE_HANDLER.findall(s))
            ws_paths.update(RE_SOCKET_PATH.findall(s))
            for m in RE_WS_ROUTER.findall(s):
                head = m.split('.')[0]
                if head in handlers or head in ws_hints:
                    routers.add(m)

    routes = {r for r in routes if r.startswith('/')}
    return {
        'files': n_files,
        'bytes': n_bytes,
        # 路由按字母序
        'routes': sorted(routes),
        'pages': sorted(pages),
        # 接口：{path: [ METHODS ]}，形状含 {} 的单独标出
        'apis': {k: sorted(v) for k, v in sorted(apis.items())},
        'api_count': len(apis),
        # 按方法分布 —— v1 完全没有这个视角
        'method_hist': dict(Counter(m for v in apis.values() for m in v)),
        # 只见过 GET 的（最可能是漏采的写方法）
        'get_only': sorted(k for k, v in apis.items() if v == ['GET']),
        'templated': sorted(k for k in apis if '{}' in k),
        'query_keys': sorted(qkeys['_all']),
        'ws_routers': sorted(routers),
        'ws_sends': sorted(sends),
        'ws_handler_categories': sorted(handlers),
        'ws_paths': sorted(ws_paths),
        'methodless_hits': n_methodless,
    }


def merge_runtime(res: Dict[str, Any], needs_path: str, app: str) -> Dict[str, Any]:
    """④ 合并运行时观测：静态抽不到的用运行时补齐，并带上信封业务态。"""
    if not os.path.exists(needs_path):
        return {'merged': 0, 'note': '无 needs_runtime.json'}
    try:
        needs = json.load(open(needs_path, encoding='utf-8'))
    except Exception as e:                                  # noqa: BLE001
        return {'merged': 0, 'note': f'读取失败 {e}'}
    seen = []
    for path, v in needs.items():
        if app not in (v.get('apps') or []):
            continue
        bare = '/' + path.lstrip('/')
        # 静态资源与目录页不算「接口」（运行时观测里会混进 mp3/html）
        _b = bare.split('?')[0].lower()
        if _b.endswith(('.js', '.css', '.png', '.jpg', '.jpeg', '.gif', '.svg',
                        '.webp', '.woff', '.woff2', '.ttf', '.mp3', '.wav',
                        '.ogg', '.m4a', '.mp4', '.webm', '.ico')) \
                or _b.endswith('/index.html') or '/#/' in bare:
            continue
        if not _looks_like_api(bare):
            continue
        seen.append({'path': bare, 'http': sorted(v.get('st') or []),
                     'env': sorted(v.get('env') or []), 'n': v.get('n')})
    res['runtime_observed'] = sorted(seen, key=lambda x: x['path'])
    # 运行时见过、静态没抽到的 —— 就是静态分析的盲区
    static_set = {p.split('?')[0] for p in res['apis']}
    res['runtime_only'] = sorted({s['path'].split('?')[0] for s in seen} - static_set)
    return {'merged': len(seen), 'runtime_only': len(res['runtime_only'])}


def diff_prev(res: Dict[str, Any], prev_path: str) -> Dict[str, Any]:
    """⑤ 变更检测：与上次分析对比（站点会重新构建，接口面会变）。"""
    if not os.path.exists(prev_path):
        return {'note': '首次分析，无基线'}
    try:
        prev = json.load(open(prev_path, encoding='utf-8'))
    except Exception:                                       # noqa: BLE001
        return {'note': '基线不可读'}
    pr, cr = set(prev.get('routes') or []), set(res['routes'])
    pa, ca = set((prev.get('apis') or {})), set(res['apis'])
    return {
        'routes_added': sorted(cr - pr),
        'routes_removed': sorted(pr - cr),
        'apis_added': sorted(ca - pa),
        'apis_removed': sorted(pa - ca),
        'prev_files': prev.get('files'),
        'now_files': res['files'],
        'rebuilt': prev.get('bytes') != res['bytes'],
    }


def analyze_app(app, local_dir: str, needs_path: str = '',
                prev_path: str = '',
                ws_hints: Iterable[str] = ()) -> Dict[str, Any]:
    if not os.path.isdir(local_dir):
        return {'app': app.name, 'error': '缺少 %s' % local_dir}
    r = scan_js(local_dir, ws_hints)
    if r['files'] == 0:
        return {'app': app.name, 'error': '未在 %s 下找到 JS' % local_dir}
    r['app'] = app.name
    r['label'] = app.label
    if needs_path:
        r['runtime'] = merge_runtime(r, needs_path, app.name)
    if prev_path:
        r['changes'] = diff_prev(r, prev_path)
    return r


def write_reports(results: List[Dict], out_dir: str) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    paths = {}
    for r in results:
        p = os.path.join(out_dir, '%s.json' % r.get('app', 'unknown'))
        json.dump(r, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        paths[r.get('app', 'unknown')] = p

    md = ['# 全站分析报告（analyze v2）', '', '共 %d 个应用' % len(results), '']
    for r in results:
        md += ['## %s（`%s`）' % (r.get('label', '?'), r.get('app', '?')), '']
        if 'error' in r:
            md += ['⚠️ %s' % r['error'], '']
            continue
        md += [
            '- JS **%d** 个 / %.1f MB' % (r['files'], r['bytes'] / 1e6),
            '- 路由 **%d** · 页面 **%d**' % (len(r['routes']), len(r['pages'])),
            '- 接口 **%d** 条 · 方法分布 `%s`' % (r['api_count'], r['method_hist']),
            '- 只见过 GET 的接口 **%d** 条（写方法可能漏采）' % len(r['get_only']),
            '- 含模板参数的接口形状 **%d** 条' % len(r['templated']),
            '- WS router **%d** · handler 分类 **%d**' % (
                len(r['ws_routers']), len(r['ws_handler_categories'])),
            '',
        ]
        if r.get('runtime'):
            md += ['- 运行时合并：%s' % r['runtime'], '']
        if r.get('changes'):
            c = r['changes']
            md += ['- 变更检测：路由 +%d/-%d · 接口 +%d/-%d · 重新构建 %s' % (
                len(c.get('routes_added', [])), len(c.get('routes_removed', [])),
                len(c.get('apis_added', [])), len(c.get('apis_removed', [])),
                c.get('rebuilt')), '']
        if r.get('runtime_only'):
            md += ['<details><summary>★ 静态盲区（运行时见过、静态没抽到）%d 条</summary>'
                   % len(r['runtime_only']), '']
            md += ['- `%s`' % a for a in r['runtime_only'][:200]]
            md += ['', '</details>', '']
        if r['get_only']:
            md += ['<details><summary>只见过 GET 的接口</summary>', '']
            md += ['- `%s`' % a for a in r['get_only'][:200]]
            md += ['', '</details>', '']
    p = os.path.join(out_dir, 'REPORT.md')
    open(p, 'w', encoding='utf-8').write('\n'.join(md))
    paths['report'] = p

    ch = ['# 变更检测（与上次分析对比）', '']
    any_ch = False
    for r in results:
        c = r.get('changes')
        if not c or c.get('note'):
            continue
        if any(c.get(k) for k in ('routes_added', 'routes_removed',
                                  'apis_added', 'apis_removed')) or c.get('rebuilt'):
            any_ch = True
            ch += ['## %s' % r.get('app'), '']
            for k in ('routes_added', 'routes_removed', 'apis_added', 'apis_removed'):
                if c.get(k):
                    ch += ['- **%s**（%d）：' % (k, len(c[k]))]
                    ch += ['  - `%s`' % x for x in c[k][:80]]
            ch += ['- 重新构建：%s（文件 %s -> %s）' % (
                c.get('rebuilt'), c.get('prev_files'), c.get('now_files')), '']
    if not any_ch:
        ch += ['（无变化）']
    p = os.path.join(out_dir, 'CHANGES.md')
    open(p, 'w', encoding='utf-8').write('\n'.join(ch))
    paths['changes'] = p
    return paths
