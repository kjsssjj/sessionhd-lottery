#!/usr/bin/env python3
"""admin（Vite 构建）递归采集器

Vite 的特点：入口 HTML 只列 20+ 个，其余几百个模块靠 JS 里的
  · import("./X-hash.js")            动态导入
  · "assets/X-hash.js"               预加载清单（__vitePreload 的参数）
  · "./X-hash.css" / "../../assets/" 相对引用
层层引用。所以必须：从入口 BFS，逐个 JS/CSS 解析再展开。
"""
import os
import re
import sys
import json
import time
import urllib.request
import urllib.parse

sys.path.insert(0, '/Users/mac/sessionhd-rebuild')
from sxhd.config import UA, ssl_ctx  # noqa: E402

ROOT = '/Users/mac/sessionhd-rebuild'
APP = 'https://static.newstartjx.com/sxhd/website/app/'
ENTRY = 'https://www.sessionhd.com/customer/index.html'
LOCAL = os.path.join(ROOT, 'output/admin')
MANIFEST = os.path.join(ROOT, 'data/admin_manifest.json')

HASHED = r'[A-Za-z0-9_.\-]+-[A-Za-z0-9_\-]{8}\.(?:js|css)'


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Referer': 'https://www.sessionhd.com/customer/index.html',
    })
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx()) as r:
        return r.read()


APP_ROOT = APP  # https://static.newstartjx.com/sxhd/website/app/


def extract_refs(text, base):
    """从 JS/CSS/HTML 文本里抽出同源资源引用，返回绝对 URL 集合

    注意：JS 里的 "assets/x-hash.js" 是相对 **app 根**（APP_ROOT），
    不是相对文件所在目录 —— 否则会拼成 assets/assets/x.js（403）。
    """
    out = set()

    def add(p):
        if not p or p.startswith(('data:', 'blob:', '#', '//')) or '${' in p:
            return
        if re.match(r'^(?:\.\./)*assets/', p):
            out.add(urllib.parse.urljoin(APP_ROOT, re.sub(r'^(?:\.\./)+', '', p)))
        else:
            out.add(urllib.parse.urljoin(base, p))

    # import("./x.js")  /  import('./x.js')
    for m in re.findall(r'''import\(\s*["']([^"']+)["']\s*\)''', text):
        add(m)
    # __vitePreload(()=>import("./x.js"),["assets/y.js","assets/z.css"])
    for m in re.findall(r'''["']((?:\.\./)*(?:assets/)?%s)["']''' % HASHED, text):
        add(m)
    # CSS: url(...) 和 @import
    for m in re.findall(r'''url\(\s*["']?([^"')]+)["']?\s*\)''', text):
        add(m)
    for m in re.findall(r'''@import\s+["']([^"']+)["']''', text):
        add(m)
    # HTML: src / href
    for m in re.findall(r'''(?:src|href)=["']([^"']+)["']''', text):
        add(m)
    return out


def local_path(url):
    p = urllib.parse.urlparse(url)
    if 'sxhd/website/app' in p.path:
        rel = p.path.split('sxhd/website/app/', 1)[1]
    else:
        # 入口 HTML 在 /customer/index.html —— 落到 output/admin/index.html
        rel = p.path.lstrip('/')
        rel = re.sub(r'^customer/', '', rel) or 'index.html'
    return os.path.join(LOCAL, rel)


def is_ours(url):
    return ('static.newstartjx.com/sxhd/website/app/' in url
            or 'www.sessionhd.com/customer/' in url)


def main():
    seen, queue, ok, fail = set(), [ENTRY], 0, []
    seen.add(ENTRY)
    t0 = time.time()
    rounds = 0
    import concurrent.futures as cf

    def grab(url):
        try:
            return url, fetch(url), None
        except Exception as e:
            return url, None, str(e)[:60]

    while queue:
        rounds += 1
        nxt = []
        with cf.ThreadPoolExecutor(max_workers=12) as ex:
            for url, data, err in ex.map(grab, queue):
                if err or data is None:
                    fail.append((url, err))
                    continue
                dst = local_path(url)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                open(dst, 'wb').write(data)
                ok += 1
                for ref in extract_refs(data.decode('utf-8', 'replace'), url):
                    if ref not in seen and is_ours(ref):
                        seen.add(ref)
                        nxt.append(ref)
        queue = nxt
        print(f"  轮 {rounds}: 累计 {ok} | 待抓 {len(queue)}", flush=True)

    print(f"\n✅ admin 采集：{ok} 个成功 / 失败 {len(fail)} / 用时 {time.time()-t0:.1f}s")
    for u, e in fail[:8]:
        print("   ✗", u[-60:], e)

    files = []
    for dp, _, fs in os.walk(LOCAL):
        for f in fs:
            p = os.path.join(dp, f)
            files.append(os.path.relpath(p, LOCAL))
    json.dump({'entry': ENTRY, 'count': len(files), 'files': sorted(files)},
              open(MANIFEST, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    js = [f for f in files if f.endswith('.js')]
    css = [f for f in files if f.endswith('.css')]
    html = [f for f in files if f.endswith('.html')]
    size = sum(os.path.getsize(os.path.join(LOCAL, f)) for f in files)
    print(f"\n产物: {len(files)} 文件（js {len(js)} / css {len(css)} / html {len(html)}）{size/1e6:.2f} MB")
    print(f"清单: {MANIFEST}")


if __name__ == '__main__':
    main()
