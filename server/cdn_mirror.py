"""站内 CDN 镜像：把原站外域静态资源落到本地磁盘。

背景：复刻站的产物里写死了 `static.newstartjx.com`（308 处）和
`res.sessionhd.newstartjx.com`（160 处）两个阿里 CDN 域。本机可以直连，
但一来每次首屏都要走外网（单条 3-4 秒），二来这两个域随时可能失效，
届时整站样式、字体、皮肤、素材全废。

做法：
1. 响应改写 —— HTML/CSS/JS 文本里把外域前缀换成本地 `/cdn-mirror/...`；
2. 按需落盘 —— `/cdn-mirror/<origin>/<path>` 首次被请求时下载到
   `data/cdn_mirror/<origin>/<path>`，之后直接读盘；
3. 预热 —— `warm()` 可批量拉取已知清单，供离线前一次性填满。

只镜像白名单里的两个域，其余外域（不可达的 sessionhd.com 等）原样保留。
"""

import mimetypes
import os
import re
import threading
import urllib.error
import urllib.request

from flask import Blueprint, Response, abort

ORIGINS = {
    'static': 'https://static.newstartjx.com',
    'res': 'https://res.sessionhd.newstartjx.com',
}

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(_BASE, 'data', 'cdn_mirror')

# 允许的路径字符：原站文件名是哈希 + 常规扩展名，不会出现奇怪字符
_SAFE = re.compile(r'^[A-Za-z0-9_./@\-]{1,300}$')

_locks = {}
_locks_guard = threading.Lock()


def _lock_for(key):
    with _locks_guard:
        lk = _locks.get(key)
        if lk is None:
            lk = _locks[key] = threading.Lock()
        return lk


def local_path(origin, path):
    p = os.path.normpath(os.path.join(ROOT, origin, path.lstrip('/')))
    if not p.startswith(os.path.join(ROOT, origin)):
        return None
    return p


def _download(url, dest, timeout=30):
    """下载到 dest（原子写：先 .part 再 rename）。返回 (ok, size)。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + '.part'
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (compatible; sessionhd-mirror)',
            'Referer': 'https://lott.zb-j.com/',
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        if not data:
            return False, 0
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, dest)
        return True, len(data)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False, 0


def fetch(origin, path, timeout=30):
    """取本地副本；缺失就下载。返回 (本地路径, 是否新下载) 或 (None, False)。"""
    if origin not in ORIGINS or not _SAFE.match(path):
        return None, False
    dest = local_path(origin, path)
    if not dest:
        return None, False
    if os.path.isfile(dest) and os.path.getsize(dest) > 0:
        return dest, False
    url = '%s/%s' % (ORIGINS[origin], path.lstrip('/'))
    with _lock_for(dest):
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            return dest, False
        ok, _ = _download(url, dest, timeout)
    return (dest, True) if ok else (None, False)


def register(app):
    bp = Blueprint('cdn_mirror', __name__)

    @bp.get('/cdn-mirror/<origin>/<path:sub>')
    def _serve(origin, sub):
        dest, _ = fetch(origin, sub)
        if not dest:
            abort(404)
        mime = mimetypes.guess_type(dest)[0] or 'application/octet-stream'
        with open(dest, 'rb') as f:
            data = f.read()
        return Response(data, mimetype=mime, headers={
            'Cache-Control': 'public, max-age=604800',
            'X-Cdn-Mirror': 'local',
        })

    app.register_blueprint(bp)

    # ---------------------------------------------------------------- 响应改写
    pairs = []
    for key, host in ORIGINS.items():
        pairs.append(('https://%s/' % host.split('://', 1)[1],
                      '/cdn-mirror/%s/' % key))
    # JS 里常见转义斜杠写法：https:\/\/static.newstartjx.com\/path
    extra = []
    for a, b in pairs:
        extra.append((a.replace('/', r'\/'), b))
    pairs = pairs + extra

    P_DEF = [(a.encode(), b.encode()) for a, b in pairs]
    TEXTUAL = ('text/html', 'text/css', 'application/javascript',
               'text/javascript', 'application/json', 'text/plain')

    @app.after_request
    def _cdn_rewrite(resp):
        ctype = (resp.content_type or '').split(';')[0].strip().lower()
        if ctype not in TEXTUAL:
            return resp
        if resp.direct_passthrough or resp.is_streamed:
            return resp
        try:
            body = resp.get_data()
        except Exception:
            return resp
        if b'newstartjx.com' not in body:
            return resp
        out = body
        for a, b in P_DEF:
            if a in out:
                out = out.replace(a, b)
        if out is not body:
            resp.set_data(out)
            if resp.headers.get('Content-Length'):
                resp.headers['Content-Length'] = str(len(out))
        return resp


def warm(urls, workers=8):
    """批量预热：把外域 URL 列表落盘。返回 (成功数, 失败数, 失败样例)。"""
    from concurrent.futures import ThreadPoolExecutor

    def one(u):
        for key, host in ORIGINS.items():
            prefix = host + '/'
            if u.startswith(prefix):
                dest, _ = fetch(key, u[len(prefix):])
                return bool(dest)
        return None

    ok = bad = skip = 0
    fails = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for u, r in zip(urls, ex.map(one, urls)):
            if r is None:
                skip += 1
            elif r:
                ok += 1
            else:
                bad += 1
                if len(fails) < 10:
                    fails.append(u)
    return ok, bad, fails, skip
