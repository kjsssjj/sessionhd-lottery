#!/usr/bin/env python3
"""带嘉宾会话逐个实测 clientapp 的接口，记录真实响应

用法: python3 scripts/probe_clientapp_apis.py
输出: data/real/clientapp__api_probe.json
"""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, '/Users/mac/sessionhd-rebuild')
from sxhd.collect import load_cookies, _fetch, _COOKIES, capture_cookies  # noqa: E402
from sxhd.config import UA, ssl_ctx  # noqa: E402
from sxhd import crypto  # noqa: E402

ROOT = '/Users/mac/sessionhd-rebuild'
BASE = 'https://client.sessionhd.com'
UID = '57b4b7df448e4493bc80e31c58d45bad'


def _retry(fn, tries=4, delay=1.5):
    """网络抖动（SSL EOF / 超时）很常见，统一重试"""
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            time.sleep(delay * (i + 1))
    raise last


def fresh_guest():
    """新嘉宾 → 建立会话 → **签到**（否则所有接口都回 201）"""
    _COOKIES.clear()
    capture_cookies(True)
    h = _retry(lambda: _fetch(f'{BASE}/h5/index.html?uid={UID}', timeout=40)).decode('utf-8', 'replace')
    m = re.search(r'value="([0-9a-f]{32})"\s+id="userid"', h)
    g = m.group(1) if m else None
    if not g:
        return None
    _retry(lambda: _fetch(f'{BASE}/h5/index.html?userid={g}', timeout=40))
    # 签到
    payload = json.dumps({'avatar': '', 'originalAvatar': '', 'groupCode': ''})
    hd = {'User-Agent': UA, 'Content-Type': 'application/json',
          'Referer': BASE + '/app/index.html'}
    if _COOKIES:
        hd['Cookie'] = '; '.join(f'{k}={v}' for k, v in _COOKIES.items())

    def _do():
        req = urllib.request.Request(
            f'{BASE}/weixin/guest/signin/do?uid={UID}',
            data=crypto.encrypt_text(payload).encode(), headers=hd, method='POST')
        with urllib.request.urlopen(req, timeout=40, context=ssl_ctx()) as r:
            return parse(r.read().decode('utf-8', 'replace'))

    try:
        doc = _retry(_do)
        print(f"  签到: {json.dumps(doc, ensure_ascii=False)[:90]}")
    except Exception as e:
        print(f"  签到失败: {type(e).__name__}")
    return g


def parse(raw):
    s = raw.strip()
    if not s:
        return {'_empty': True}
    try:
        o = json.loads(s)
        if isinstance(o, str):
            return json.loads(crypto.decrypt_text(o))
        return o
    except Exception:
        pass
    try:
        return json.loads(crypto.decrypt_text(s))
    except Exception:
        return {'_raw': s[:200]}


def call(method, path, body=None):
    url = BASE + path
    h = {'User-Agent': UA, 'Referer': BASE + '/app/index.html'}
    data = None
    if method != 'GET':
        payload = json.dumps(body if body is not None else {}, ensure_ascii=False)
        data = crypto.encrypt_text(payload).encode()
        h['Content-Type'] = 'application/json'
    if _COOKIES:
        h['Cookie'] = '; '.join(f'{k}={v}' for k, v in _COOKIES.items())
    req = urllib.request.Request(url, data=data, headers=h, method=method)

    def _go():
        try:
            with urllib.request.urlopen(req, timeout=30, context=ssl_ctx()) as r:
                return r.status, parse(r.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            return e.code, parse(e.read().decode('utf-8', 'replace'))

    try:
        return _retry(_go, tries=3, delay=1.2)
    except Exception as e:
        return 0, {'_err': type(e).__name__}


def main():
    eps = json.load(open(f'{ROOT}/data/clientapp_endpoints.json', encoding='utf-8'))['endpoints']
    g = fresh_guest()
    print(f"嘉宾 userid: {g}\n")

    out = {'uid': UID, 'guest': g, 'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'results': []}
    ok = need = err = 0
    for ep in eps:
        m, p = ep['method'], ep['full']
        if '${' in p:            # 模板占位，跳过
            continue
        q = p + ('&' if '?' in p else '?') + f'uid={UID}' if p.startswith('/weixin/') else p
        code, body = call(m, q)
        s = json.dumps(body, ensure_ascii=False)
        st = body.get('status') if isinstance(body, dict) else None
        if code == 200 and st == 'ok':
            ok += 1; tag = '✓'
        elif code == 200 and st in ('201', '202', '403', '401'):
            need += 1; tag = '·'
        elif code == 200:
            err += 1; tag = '·'
        else:
            err += 1; tag = '✗'
        print(f"  {tag} [{code:>3}] {m:<6} {p[:52]:<52} {s[:80]}")
        out['results'].append({'method': m, 'path': p, 'code': code, 'response': body})

    out['summary'] = {'ok': ok, 'need_or_state': need, 'other': err}
    dst = f'{ROOT}/data/real/clientapp__api_probe.json'
    json.dump(out, open(dst, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(f"\n成功 {ok} | 状态类 {need} | 其它 {err}")
    print(f"已存档: {dst}")


if __name__ == '__main__':
    main()
