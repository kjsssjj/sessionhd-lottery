#!/usr/bin/env python3
"""export_cookies.py — 从本机可调试 Chrome 导出 Netscape cookie 供 Python 复用。

为什么要这个：
  admin / client / screen 三端的会话都在**本机 Chrome** 里（用户登录的），
  Python 脚本要复用就得把 cookie 落成 Netscape 格式。
  这个站过期会话返回的是 **404 HTML**（不是 JSON 错误），
  所以脚本会把 cookie 写出去后立刻自检一次，避免"看起来成功其实没登录"。

坑（都踩过）：
  · `expires` 必须是**远期时间戳**，不能是 -1/0 —— urllib 会把 -1 当会话 cookie 丢弃，
    表现是 add_cookie_header 返回 None → 全站回"请先登录"/404。
  · Netscape 第 2 列的 TRUE/FALSE 必须与域**是否带前导点**一致，
    否则 MozillaCookieJar 抛 `assert domain_specified == initial_dot`。

用法：
  python3 scripts/export_cookies.py            # 三端都导 + 自检
  python3 scripts/export_cookies.py admin      # 只导 admin
"""
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CDP = 'http://127.0.0.1:9222'
FAR = int(time.time()) + 86400 * 365          # 远期过期，不能被判成会话 cookie

# 端 -> (cookie 文件, 该端域, 自检 URL, 期望「已登录」的正则)
TARGETS = {
    'admin':  ('data/admin.cookies.txt',  'www.sessionhd.com',
               'https://www.sessionhd.com/m/me',         r'"status"|cipher'),
    'client': ('data/client.cookies.txt', 'client.sessionhd.com',
               'https://client.sessionhd.com/weixin/token', r'"data"|"status"'),
    'screen': ('data/screen.cookies.txt', 'screen.sessionhd.com',
               'https://screen.sessionhd.com/',          r'<title>'),
}


def _cdp(path):
    with urllib.request.urlopen(CDP + path, timeout=15) as r:
        return json.load(r)


def all_cookies():
    """走 CDP 把所有目标的 cookie 拿出来（含 httpOnly）。"""
    targets = _cdp('/json/list')
    page = next((t for t in targets if t.get('type') == 'page'), None)
    if not page:
        raise RuntimeError('本机 Chrome 没有可用页面（--remote-debugging-port=9222 还在吗？）')
    # 用 websocket 调 Network.getAllCookies
    import websocket
    ws = websocket.create_connection(page['webSocketDebuggerUrl'], timeout=20,
                                     sslopt={'cert_reqs': 0})
    try:
        ws.send(json.dumps({'id': 1, 'method': 'Network.getAllCookies'}))
        while True:
            m = json.loads(ws.recv())
            if m.get('id') == 1:
                return m.get('result', {}).get('cookies', [])
    finally:
        ws.close()


def write_netscape(path, cookies, domain_suffix):
    """写 Netscape 格式；★ expires 用远期时间戳，第 2 列与域前导点一致。"""
    rows = [c for c in cookies if c.get('domain', '').endswith(domain_suffix)]
    if not rows:
        return 0
    lines = ['# Netscape HTTP Cookie File', '# 由 export_cookies.py 生成', '']
    for c in rows:
        dom = c.get('domain', '')
        dotted = 'TRUE' if dom.startswith('.') else 'FALSE'
        exp = int(c.get('expires') or 0)
        if exp <= 0 or exp < time.time():
            exp = FAR                      # ★ 关键
        secure = 'TRUE' if c.get('secure') else 'FALSE'
        lines.append('\t'.join([dom, dotted, c.get('path', '/'),
                                secure, str(exp), c.get('name', ''), c.get('value', '')]))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    return len(rows)


def selfcheck(url, pattern):
    """写完后立刻验一次 —— 过期会话这个站回 404 HTML，不能只看脚本"成功"。"""
    import re
    import ssl
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                          'AppleWebKit/537.36 Chrome/158.0.0.0 Safari/537.36'})
        with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
            body = r.read().decode('utf-8', 'ignore')
        if '404' in body[:200] and '页面未找到' in body:
            return False, '404（未登录）'
        return bool(re.search(pattern, body)), body[:60].replace('\n', ' ')
    except Exception as e:
        return False, str(e)[:70]


def main():
    want = sys.argv[1:] or list(TARGETS.keys())
    cookies = all_cookies()
    print(f"CDP 取到 {len(cookies)} 个 cookie")
    for app in want:
        if app not in TARGETS:
            print(f"  跳过未知端 {app}")
            continue
        path, dom, url, pat = TARGETS[app]
        n = write_netscape(f'{ROOT}/{path}', cookies, dom)
        ok, msg = selfcheck(url, pat)
        print(f"  {'✅' if ok else '❌'} {app:<7} 写入 {n:>2} 个 -> {path}   自检: {msg}")


if __name__ == '__main__':
    main()
