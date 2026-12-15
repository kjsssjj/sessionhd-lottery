#!/usr/bin/env python3
"""fill_gaps.py — 补齐 visual_diff 报出的真实资源缺口，并把 admin 的绝对 CDN 引用改写成站内。

为什么需要它
------------
复刻端是**离线站**：所有资源都要能在本机 18437 端口取到。
visual_diff（字节级比对）在 screen/admin 上报出 8 个真实缺口，其余
（clientapp/webapps 的 css/bootstrap.min.css 等）来自线上无会话时的**遗留兜底页**，
是探测假阳性，不补。

落盘位置由**引用文件的位置**决定（这是唯一正确依据）：
  · screen 的 `url(../img/x.png)` 出自 `/screen/css/chunk-*.css`
      → 浏览器解析成 `/screen/img/x.png` → 磁盘 `output/screen/img/x.png`
      → 线上取自 `static.newstartjx.com/screen/app/img/x.png`（该 CSS 来自 CDN 的 app 目录）
  · `/screen/cdn-static/static/x.png` → 磁盘 `output/screen/cdn-static/static/x.png`
      → 线上 `static.newstartjx.com/static/x.png`
  · admin 的 mobile.png 在 CSS 里是**绝对 CDN URL**（collect 的 rewrite 只管
      app 自己的 cdn_prefix，没覆盖 `static.newstartjx.com/static/`），
      浏览器会去线上取 —— 离线站要把它**改写**成 `/admin/cdn-static/static/…` 才自洽。

用法:
    python3 scripts/fill_gaps.py            # 下载 + 改写
    python3 scripts/fill_gaps.py --check    # 只检查不写
"""
import argparse
import os
import ssl
import sys
import urllib.request

ROOT = '/Users/mac/sessionhd-rebuild'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36')
STATIC = 'https://static.newstartjx.com'

# (本地落盘路径, 线上 URL, 说明)
GAPS = [
    # —— screen：CSS 里的相对 `../img/*` ——
    ('output/screen/img/tiger-game-box-bg.png', f'{STATIC}/screen/app/img/tiger-game-box-bg.png', 'CSS ../img'),
    ('output/screen/img/light-bg-sequence.png', f'{STATIC}/screen/app/img/light-bg-sequence.png', 'CSS ../img'),
    ('output/screen/img/fire-sequence.png',     f'{STATIC}/screen/app/img/fire-sequence.png',     'CSS ../img'),
    ('output/screen/img/packet-light.png',      f'{STATIC}/screen/app/img/packet-light.png',      'CSS ../img'),
    # —— screen：/screen/cdn-static/static/* ——
    ('output/screen/cdn-static/static/loading-logo.png',
     f'{STATIC}/static/loading-logo.png', 'cdn-static'),
    ('output/screen/cdn-static/static/image/record-player/film.png',
     f'{STATIC}/static/image/record-player/film.png', 'cdn-static'),
    ('output/screen/cdn-static/static/image/record-player/needle.png',
     f'{STATIC}/static/image/record-player/needle.png', 'cdn-static'),
    # —— admin：CSS 里的绝对 CDN URL，改写到站内 cdn-static ——
    ('output/admin/cdn-static/static/customer/webapp/mobile.png',
     f'{STATIC}/static/customer/webapp/mobile.png', 'admin cdn-static'),
]

# 需要改写的引用（旧绝对 URL → 新站内路径）
REWRITES = [
    (f'{STATIC}/static/customer/webapp/mobile.png',
     '/admin/cdn-static/static/customer/webapp/mobile.png'),
]


def ssl_ctx():
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c


def get(url, timeout=40):
    req = urllib.request.Request(url, headers={'User-Agent': UA,
                                               'Referer': 'https://screen.sessionhd.com/'})
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx()) as r:
        return r.status, r.read()


def fix_rewrites(check):
    """把 CSS/HTML 里的绝对 CDN 引用改写成站内路径（幂等）。"""
    n = 0
    for old, new in REWRITES:
        for dirpath, _, files in os.walk(f'{ROOT}/output'):
            for fn in files:
                if not fn.endswith(('.css', '.html', '.js')):
                    continue
                p = os.path.join(dirpath, fn)
                try:
                    s = open(p, encoding='utf-8', errors='replace').read()
                except OSError:
                    continue
                if old in s:
                    if not check:
                        open(p, 'w', encoding='utf-8').write(s.replace(old, new))
                    print(f"  {'·' if check else '✓'} 改写 {os.path.relpath(p, ROOT)}: {old} → {new}")
                    n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args()

    ok = fail = 0
    for rel, url, why in GAPS:
        dest = f'{ROOT}/{rel}'
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            print(f"  · 已存在 {rel} ({os.path.getsize(dest)}B)")
            ok += 1
            continue
        if a.check:
            print(f"  ? 待补 {rel}  ← {url}")
            fail += 1
            continue
        try:
            st, body = get(url)
        except Exception as e:
            print(f"  ✗ {rel}  ← {url}  取不到: {type(e).__name__}: {str(e)[:60]}")
            fail += 1
            continue
        if st == 200 and body:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            open(dest, 'wb').write(body)
            print(f"  ✓ {rel}  ← {url}  ({len(body)}B, {why})")
            ok += 1
        else:
            print(f"  ✗ {rel}  HTTP {st}")
            fail += 1

    print()
    n = fix_rewrites(a.check)
    print(f"\n资源: 就位 {ok} / 失败 {fail}   引用改写: {n} 处")
    return 0 if fail == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
