#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.collect —— 递归发现式采集（通用引擎）。

与「只看入口 HTML 的 src/href」的区别（那样对 SPA 会采到 0 个文件）：

  1. **webpack chunk 发现**：从入口 JS 里提取全部 `chunk-xxxxxxxx` 名，
     结合构建 hash（入口文件名里那串）构造 js/css 的 chunk URL 并抓取。
  2. **CSS 递归**：解析 `url(...)` 与 `@import`，把字体/图片也抓下来。
  3. **JS 资源发现**：扫描 JS 里引用的静态资源路径（字体、图片、音频）。
  4. **BFS 队列**：新发现的资源继续入队，直到收敛（带 visited 去重）。
  5. **重试 + 断点续传**：已存在且非空则跳过；失败重试 N 次。
  6. **覆盖率报告**：declared / fetched / missing 三份清单。

★ 本文件**不得出现任何站点专有名词**（`check_purity.py` 机械检验）。
站点差异全部从 `context.config()` 取：
  · 各端 `origin` / `entry` / `cdn_prefix`（App 自带）
  · `EXTRA_CDN_ROOTS`  额外放行的资源根
  · `CDN_MAP`          外部 CDN -> 本地子目录（前缀降序）
  · `REFERER_PREFIXES` 需发 Referer 的 origin（原站防盗链）
  · `JS_PATCHES`       原站自身 bug 的文本补丁
  · `LOADING_SHIM_HTML`加载层兜底脚本
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Optional, Set, Tuple

from . import context
from .defaults import UA, ssl_ctx

# ---------------- 正则（与站点无关）----------------

RE_ATTR = re.compile(
    r"""(?:src|href|data-src|poster)\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>"'`]+))""", re.I)

RE_CSS_URL = re.compile(r"""url\(\s*['"]?([^'")]+)['"]?\s*\)""", re.I)
RE_CSS_IMPORT = re.compile(r"""@import\s+(?:url\()?\s*['"]?([^'")\s]+)""", re.I)

# webpack chunk 名（构建工具无关的通用形态 chunk-<hex>）
RE_CHUNK_NAME = re.compile(r"""["'](chunk-[0-9a-f]{6,12})["']""")
# 构建 hash：index.<hash>.js
RE_BUILD_HASH = re.compile(r"""/?index\.([0-9a-f]{6,12})\.js""")

# JS 里引用的静态资源（字体/图片/音频/视频）
RE_ASSET_EXT = re.compile(
    r"""["']([^"'\s()]{4,200}?\.(?:woff2?|ttf|eot|otf|png|jpe?g|gif|svg|webp|mp3|mp4|wav|ico))["']""", re.I)


_COOKIES: dict = {}
_CAPTURE = False   # True 时把响应 Set-Cookie 写回 _COOKIES
_HASH: str = ''    # 由 collect_app 注入（构建 hash）


def capture_cookies(on: bool = True) -> None:
    """开启后，_fetch 会把响应里的 Set-Cookie 合并进 _COOKIES。

    取「全新会话」时必须开：服务端会新发一个会话 cookie，
    不接下来就还是老会话。
    """
    global _CAPTURE
    _CAPTURE = on


def load_cookies(path: str) -> int:
    """载入 Netscape 格式 cookie 文件。返回条数。

    有些入口不带会话会直接返回「登录已过期」的 HTML 壳，
    必须带 cookie 才拿得到真资源。
    """
    if not path or not os.path.exists(path):
        return 0
    n = 0
    for line in open(path, encoding='utf-8'):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split('\t')
        if len(parts) >= 7:
            _COOKIES[parts[5]] = parts[6]
            n += 1
    return n


def _referer_for(url: str) -> Optional[str]:
    """该 URL 是否需要 Referer（规则来自适配器）。"""
    for p in context.config().REFERER_PREFIXES:
        if url.startswith(p):
            return url.rsplit('/', 1)[0] + '/'
    return None


def _fetch(url: str, timeout: int = 30) -> bytes:
    h = {'User-Agent': UA}
    if _COOKIES:
        h['Cookie'] = '; '.join(f'{k}={v}' for k, v in _COOKIES.items())
    ref = _referer_for(url)
    if ref:
        h['Referer'] = ref
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx()) as r:
        if _CAPTURE:
            for sc in r.headers.get_all('Set-Cookie') or []:
                kv = sc.split(';', 1)[0].strip()
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    _COOKIES[k.strip()] = v.strip()
        return r.read()


def _abs(u: str, base: str) -> Optional[str]:
    """相对/协议相对 -> 绝对 URL；过滤 data:/blob:/#"""
    if not u or u.startswith(('data:', 'blob:', '#', 'mailto:', 'javascript:')):
        return None
    u = u.strip()
    if u.startswith('//'):
        return 'https:' + u
    if u.startswith('http'):
        return u
    return urllib.parse.urljoin(base, u)


# ---------------- 发现层 ----------------

def build_hash_of(entry_html: str) -> Optional[str]:
    """从入口 HTML 里找 entry JS 的构建 hash。"""
    m = RE_BUILD_HASH.search(entry_html)
    return m.group(1) if m else None


def discover_chunks(js_text: str, base: str, prefix: str) -> Set[str]:
    """从 JS 里提取 chunk 名，构造 js/css 的 chunk URL。"""
    out = set()
    for name in set(RE_CHUNK_NAME.findall(js_text)):
        out.add(f'{prefix}js/{name}.{_HASH}.js')
        out.add(f'{prefix}css/{name}.{_HASH}.css')
    return out


def discover_in_js(js_text: str, base: str) -> Set[str]:
    out = set()
    for u in RE_ASSET_EXT.findall(js_text):
        a = _abs(u, base)
        if a and a.startswith(('http://', 'https://')):
            out.add(a)
    return out


def discover_in_css(css_text: str, base: str) -> Set[str]:
    out = set()
    for u in RE_CSS_URL.findall(css_text) + RE_CSS_IMPORT.findall(css_text):
        a = _abs(u, base)
        if a and a.startswith(('http://', 'https://')):
            out.add(a)
    return out


def is_ours(url: str, app) -> bool:
    """只采本 app CDN 与声明过的资源根，避免把全网抓回来。

    规则全部来自适配器：`app.cdn_prefix` + `config().EXTRA_CDN_ROOTS`。
    **不要**放行裸的 CDN 根——那会把 `<prefix>css/chunk-x.css`
    这类不存在的路径也塞进队列（实测 403）。
    """
    if url.startswith(app.cdn_prefix):
        return True
    return any(url.startswith(r) for r in context.config().EXTRA_CDN_ROOTS)


def local_path_for(url: str, app) -> str:
    """绝对 URL -> 本地落盘路径。

    ★ 先 `urlparse().path` 剥掉 query/fragment —— 否则
      `iconfont.X.woff?t=1783502908293` 会落成含 `?` 的文件名，
      浏览器请求 `/fonts/iconfont.X.woff?t=...` 时服务端找
      `iconfont.X.woff` -> 404。
    """
    bare = urllib.parse.urlparse(url).path
    if url.startswith(app.cdn_prefix):
        rel = bare[len(urllib.parse.urlparse(app.cdn_prefix).path):]
    else:
        rel = None
        for prefix, sub in context.config().CDN_MAP:
            if url.startswith(prefix):
                rel = sub + bare[len(urllib.parse.urlparse(prefix).path):]
                break
        if rel is None:
            rel = 'cdn-other/' + bare.lstrip('/')
    return os.path.join(app.local_dir, rel)


def rewrite(text: str, app) -> str:
    """把 CDN 前缀改写成本地路径（入口 HTML / 后续文本重写共用）。"""
    local = '/' + app.local_dir.replace('output/', '') + '/'
    text = text.replace(app.cdn_prefix, local)
    for prefix, sub in context.config().CDN_MAP:
        text = text.replace(prefix, local + sub)
    return text


def patch_js(text: str) -> str:
    """应用适配器声明的原站 bug 补丁。"""
    for old, new in context.config().JS_PATCHES:
        text = text.replace(old, new)
    return text


def patch_html(html: str) -> str:
    """应用适配器声明的入口 HTML 补丁（原站 bug 修复，重采集不丢）。"""
    for old, new in getattr(context.config(), 'HTML_PATCHES', ()):
        html = html.replace(old, new)
    return html


def patch_loading_shim(html: str) -> str:
    shim = context.config().LOADING_SHIM_HTML
    if 'data-loading-layer-shim' in html or 'progress-val' not in html:
        return html
    return html.replace('</body>', shim + '</body>', 1) if '</body>' in html else html + shim


# ---------------- 主流程 ----------------

def collect_app(app, root: str, workers: int = 8, force: bool = False,
                retries: int = 3, max_pages: int = 4000) -> Dict:
    global _HASH
    os.makedirs(app.local_dir, exist_ok=True)
    # entry 支持**完整 URL**：部分端（clientapp/webapps）的 origin 入口是
    # 运行时错误页（无会话回「操作结果」3266B），真入口在 CDN 构建产物上。
    entry_url = app.entry if app.entry.startswith(('http://', 'https://')) \
                else app.origin + app.entry

    # 带会话：某些入口不带 cookie 只会返回「登录已过期」壳
    ck = os.path.join(root, 'data', f'{app.name}.cookies.txt')
    n_ck = load_cookies(ck)

    stats: Dict = {
        'app': app.name, 'entry': entry_url, 'cookies': n_ck,
        'discovered': 0, 'downloaded': 0, 'skipped': 0, 'failed': 0, 'absent': 0,
        'failed_list': [], 'absent_list': [], 'by_source': {}, 'missing': [],
        '_t0': time.time(),
    }

    # 1) 入口 HTML
    try:
        html = _fetch(entry_url).decode('utf-8', 'replace')
    except Exception as e:                                  # noqa: BLE001
        stats['error'] = f'入口抓取失败: {e}'
        return stats

    _HASH = build_hash_of(html) or ''
    stats['build_hash'] = _HASH

    # 2) 种子：HTML 里的 src/href
    seed: Set[str] = set()
    for m in RE_ATTR.finditer(html):
        u = m.group(1) or m.group(2) or m.group(3)
        a = _abs(u, entry_url)
        if a and is_ours(a, app):
            seed.add(a)
    # 入口 JS 里直接发现 chunk（HTML 可能不列全）
    for u in list(seed):
        if u.endswith('.js'):
            try:
                txt = _fetch(u).decode('utf-8', 'replace')
                if _HASH:
                    seed |= discover_chunks(txt, u, app.cdn_prefix)
            except Exception:                               # noqa: BLE001
                pass

    stats['discovered'] = len(seed)

    # 3) BFS 递归抓取
    visited: Set[str] = set()
    queue: deque = deque(sorted(seed))

    def download_one(u: str) -> Tuple[str, str, Optional[str]]:
        dst = local_path_for(u, app)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst) and os.path.getsize(dst) > 0 and not force:
            return ('skip', u, None)
        last = None
        for attempt in range(retries):
            try:
                data = _fetch(u, timeout=30)
                open(dst, 'wb').write(data)
                try:
                    return ('ok', u, data.decode('utf-8', 'replace'))
                except Exception:                           # noqa: BLE001
                    return ('ok', u, '')
            except urllib.error.HTTPError as e:
                # 403/404/410 = CDN 上没这个文件（如未部署的 chunk），不是错误
                if e.code in (403, 404, 410):
                    return ('absent', u, f'HTTP {e.code}')
                last = f'HTTP {e.code}'
            except Exception as e:                          # noqa: BLE001
                last = str(e)
            time.sleep(0.4 * (attempt + 1))
        return ('fail', u, last)

    rounds = 0
    while queue and len(visited) < max_pages:
        rounds += 1
        batch = []
        while queue and len(batch) < 200:
            u = queue.popleft()
            if u in visited:
                continue
            visited.add(u)
            batch.append(u)

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(download_one, u): u for u in batch}
            for f in as_completed(futs):
                u = futs[f]
                try:
                    kind, url, payload = f.result()
                except Exception as e:                      # noqa: BLE001
                    kind, url, payload = 'fail', u, str(e)
                if kind == 'ok':
                    stats['downloaded'] += 1
                elif kind == 'skip':
                    stats['skipped'] += 1
                elif kind == 'absent':
                    stats['absent'] += 1
                    stats['absent_list'].append(url)
                else:
                    stats['failed'] += 1
                    stats['failed_list'].append(f'{url} :: {payload}')

                # 发现层：从下载到的文本里继续找
                low = url.lower()
                new: Set[str] = set()
                if payload:
                    if low.endswith('.css'):
                        new = discover_in_css(payload, url)
                    elif low.endswith('.js'):
                        new = discover_in_js(payload, url)
                        if _HASH:
                            new |= discover_chunks(payload, url, app.cdn_prefix)
                for n in new:
                    if n not in visited and is_ours(n, app):
                        queue.append(n)

    stats['rounds'] = rounds
    if queue:
        stats['truncated'] = True   # 未收敛（超过 max_pages）

    # 4) 改写入口 HTML（先应用原站 bug 补丁，再改 CDN 前缀）
    entry_html = patch_loading_shim(rewrite(patch_html(html), app))
    open(os.path.join(app.local_dir, 'index.html'), 'w', encoding='utf-8').write(entry_html)

    # 5) 改写 JS/CSS 里的 CDN 前缀（二进制级，避免编码破坏）
    rewritten = 0
    local = '/' + app.local_dir.replace('output/', '') + '/'
    cdn_pairs = [(app.cdn_prefix, local)] + [
        (p, local + sub) for p, sub in context.config().CDN_MAP]
    for dp, _, fns in os.walk(app.local_dir):
        for fn in fns:
            if not fn.endswith(('.js', '.css')):
                continue
            p = os.path.join(dp, fn)
            try:
                b = open(p, 'rb').read()
            except OSError:
                continue
            nb = b
            for cdn, sub in cdn_pairs:
                nb = nb.replace(cdn.encode(), sub.encode())
            if nb != b:
                open(p, 'wb').write(nb)
                rewritten += 1
    stats['rewritten'] = rewritten

    # 6) 兼容补丁（原站 bug，规则来自适配器）
    compat = 0
    for dp, _, fns in os.walk(app.local_dir):
        for fn in fns:
            if not fn.endswith('.js'):
                continue
            p = os.path.join(dp, fn)
            try:
                s = open(p, encoding='utf-8', errors='replace').read()
            except OSError:
                continue
            ns = patch_js(s)
            if ns != s:
                open(p, 'w', encoding='utf-8').write(ns)
                compat += 1
    stats['compat_patched'] = compat

    # 7) 覆盖率
    missing = sorted(u for u in visited if not os.path.exists(local_path_for(u, app)))
    stats['missing'] = missing[:200]
    stats['missing_count'] = len(missing)

    # 8) 资源摘要
    type_sizes: Dict[str, int] = {}
    total = 0
    nfiles = 0
    for dp, _, fns in os.walk(app.local_dir):
        for fn in fns:
            fp = os.path.join(dp, fn)
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            total += sz
            nfiles += 1
            ext = os.path.splitext(fn)[1].lower() or '(none)'
            type_sizes[ext] = type_sizes.get(ext, 0) + sz
    stats['resource_summary'] = {
        'total_bytes': total, 'total_files': nfiles,
        'by_type': {k: v for k, v in sorted(type_sizes.items(), key=lambda x: -x[1])},
    }
    stats['elapsed_s'] = round(time.time() - stats.pop('_t0'), 1)

    mf = os.path.join(app.local_dir, 'collect_manifest.json')
    json.dump(stats, open(mf, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    stats['manifest'] = mf
    return stats
