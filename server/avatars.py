"""avatars.py — 嘉宾头像统一兜底（手写模块，不随生成器重生成）。

问题（2026-12-09 只读实测 data/state.db）：
  guest 888 行里 728 行（82%）头像是空串，71 行链回原站
  static.newstartjx.com；winning_guest 24049 行全空。
  前端 <img> 拿到空 src 就是一块空白/裂图。

三层兜底（resolve_avatar）：
  ① 嘉宾自己的头像永远优先（本地路径 / 已本地化 hosted / data: URI）
     —— 但原站「灰色小人」默认占位图不算自己头像（见 PLACEHOLDER_AVATARS），
     实测 171 行 guest 指向它（100 条 cdn-static 原路径 + 71 条 hosted 副本），
     这些人必须继续分到假头像。判断 = 已知路径集合 + 文件 md5 集合 双保险，
     原站同图换路径/换文件名也能拦住。
  ② avatar/ 假头像池按 zlib.crc32(str(guestId)) 确定性分配 —— 不用内置
     hash()（每次进程随机盐，重启换脸）。池按文件名数字序 + md5 去重，
     同 md5 只保留数字最小的一张；内存只存 (文件名, md5) 列表。
  ③ 池缺失 / 目录不存在 → 昵称首字的本地 SVG（/m/avatar-initial.svg）
     —— 不报错、不破图。

外链纪律：原站域名（newstartjx.com）的旧头像由 scripts/backfill_avatars.py
下载到 avatar/hosted/ 并改写库值；未下载成功的在读取层落回 ②。其他外部
http(s) 链接一律不直接透出（防外链 + 防裂图），也落回 ②。

只读路由（防路径穿越：先正则、再 send_from_directory）：
  GET /m/avatar-pool/<avatar_数字.jpg>
  GET /m/avatar-hosted/<hosted_16hex.(jpg|png|jpeg)>
  GET /m/avatar-initial.svg?t=<首字>
漫画头像端点（前端 chunk-6b373faa 实读，原站有、本地曾 404）：
  POST   /weixin|/guest/avatar/effect?cartoon   {imageURL, algoType} → URL
  DELETE /weixin|/guest/avatar/effect?reset     → {}
"""
import hashlib
import json
import os
import re
import threading
import urllib.parse
import zlib

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POOL_DIR = os.path.join(_ROOT, 'avatar')
HOSTED_DIR = os.path.join(POOL_DIR, 'hosted')
_CACHE_FILE = os.path.join(POOL_DIR, '.md5cache.json')

_POOL_RE = re.compile(r'^avatar_(\d+)\.jpg$')
_HOSTED_RE = re.compile(r'^hosted_[0-9a-f]{8,20}\.(?:jpg|jpeg|png)$')

# 原站「灰色小人」默认占位头像 = 没有头像（走池分配）。
# 两条已知形态：cdn-static 原路径（库内 100 行）与下载后的 hosted 副本
# （71 行，同一张图）；PLACEHOLDER_MD5S 是灰人原图（6330B PNG）的 md5，
# 用于拦截「同图换路径/换文件名」的变体（含原站 URL 下载后的 hosted 文件）。
PLACEHOLDER_AVATARS = {
    '/admin/cdn-static/yjhdv3/core/20200731/'
    'deb9b6765f6a458b913b58ee7c9e6924.png',
    '/m/avatar-hosted/hosted_5ed40612a78e.png',
}
PLACEHOLDER_MD5S = {
    'bff8db1c1f0e7c1d4064f5065f8198e5',
}
_PH_BASENAMES = frozenset(n.rsplit('/', 1)[-1] for n in PLACEHOLDER_AVATARS)
_ph_cache = {}   # abspath -> (size, mtime, is_placeholder)

_lock = threading.RLock()   # get_pool 持锁调 _scan_pool，后者内层再 with（可重入）
_pool = None          # [(filename, md5), ...] 数字序 + md5 去重
_hosted = None        # {hash12: filename}


def _md5_file(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(262144), b''):
            h.update(chunk)
    return h.hexdigest()


def _scan_hosted():
    out = {}
    try:
        for n in os.listdir(HOSTED_DIR):
            m = _HOSTED_RE.match(n)
            if m:
                out[n[7:n.rindex('.')]] = n
    except OSError:
        pass
    return out


def _scan_pool():
    """扫描 avatar/：数字序 → md5 → 去重保序。缓存 (size, mtime)→md5。"""
    global _hosted
    try:
        names = [n for n in os.listdir(POOL_DIR) if _POOL_RE.match(n)]
    except OSError:
        print('  [avatars] 目录不存在，头像走首字兜底: %s' % POOL_DIR,
              flush=True)
        return []
    names.sort(key=lambda n: int(_POOL_RE.match(n).group(1)))
    try:
        cache = json.load(open(_CACHE_FILE, encoding='utf-8'))
    except Exception:
        cache = {}
    pool, seen, fresh = [], set(), {}
    for n in names:
        p = os.path.join(POOL_DIR, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        rec = cache.get(n)
        if (isinstance(rec, list) and len(rec) == 3
                and rec[0] == st.st_size
                and abs(float(rec[1]) - st.st_mtime) < 1):
            md5 = rec[2]
        else:
            md5 = _md5_file(p)
        fresh[n] = [st.st_size, st.st_mtime, md5]
        if md5 in seen:
            continue
        seen.add(md5)
        pool.append((n, md5))
    try:
        tmp = _CACHE_FILE + '.tmp'
        json.dump(fresh, open(tmp, 'w', encoding='utf-8'))
        os.replace(tmp, _CACHE_FILE)
    except Exception:
        pass
    with _lock:
        _hosted = _scan_hosted()
    return pool


def get_pool():
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                _pool = _scan_pool()
        print('  [avatars] 池就绪：%d 张（去重后）' % len(_pool),
              flush=True)
    return _pool


def pool_info():
    """验收用：{files, unique, hosted} —— 不暴露 md5 明细。"""
    pl = get_pool()
    return {'files': sum(1 for _ in _iter_all()), 'unique': len(pl),
            'hosted': len(_hosted or {})}


def _iter_all():
    try:
        for n in os.listdir(POOL_DIR):
            if _POOL_RE.match(n):
                yield n
    except OSError:
        return


# ---------------------------------------------------------------- 兜底链

def _field(obj, key):
    try:
        v = obj.get(key)
    except AttributeError:
        try:
            v = obj[key]
        except (KeyError, IndexError, TypeError):
            v = None
    return v


def _first_char(nick):
    nick = str(nick or '').strip()
    if not nick:
        return ''
    ch = nick[0]
    if 0xD800 <= ord(ch) <= 0xDBFF and len(nick) > 1:
        ch += nick[1]
    return ch


def hosted_lookup(url):
    """原站头像 URL → 已下载的本地文件名（未下载 → ''）。"""
    if not url:
        return ''
    key = hashlib.sha1(str(url).encode('utf-8')).hexdigest()[:12]
    global _hosted
    if _hosted is None:
        get_pool()
    f = (_hosted or {}).get(key)
    if f:
        return f
    # 下载脚本可能在服务运行后补了文件：刷新一次（目录 ≤ 百级，代价可忽略）
    _hosted = _scan_hosted()
    return _hosted.get(key, '')


_AVATAR_URL_ROOTS = (
    ('/m/avatar-hosted/', HOSTED_DIR),
    ('/m/avatar-pool/', POOL_DIR),
    ('/admin/', os.path.join(_ROOT, 'output', 'admin')),
)


def _local_file(s):
    """本地 URL → 磁盘路径（只认识头像/后台静态前缀，其余返回 ''）。"""
    for pre, d in _AVATAR_URL_ROOTS:
        if s.startswith(pre):
            p = os.path.normpath(os.path.join(d, s[len(pre):]))
            if '..' not in p.split(os.sep):
                return p
    return ''


def _file_is_placeholder(path):
    """文件内容 md5 ∈ PLACEHOLDER_MD5S → True（带 (size,mtime) 缓存）。"""
    try:
        st = os.stat(path)
    except OSError:
        return False
    rec = _ph_cache.get(path)
    if rec and rec[0] == st.st_size and abs(rec[1] - st.st_mtime) < 1:
        return rec[2]
    try:
        hit = _md5_file(path) in PLACEHOLDER_MD5S
    except OSError:
        return False
    _ph_cache[path] = (st.st_size, st.st_mtime, hit)
    return hit


def is_placeholder(src):
    """原站灰色小人默认图 → True（视为「没有头像」）。

    三层：已知路径精确命中 → 已知文件名（换目录变体）→ 本地文件 md5。
    """
    s = str(src or '').strip()
    if not s:
        return False
    if s.split('?', 1)[0] in PLACEHOLDER_AVATARS:
        return True
    base = s.split('?', 1)[0].rsplit('/', 1)[-1]
    if base in _PH_BASENAMES:
        return True
    p = _local_file(s)
    return bool(p and _file_is_placeholder(p))


def normalize_own(own):
    """把嘉宾自带头像规范成本地可直出 URL；不可用返回 ''（走池）。"""
    s = str(own or '').strip()
    if not s:
        return ''
    if is_placeholder(s):        # 原站灰人默认图 = 没有头像 → 池分配
        return ''
    if s.startswith('data:'):
        return s
    if s.startswith('/'):
        return s                      # /uploads/ /m/avatar-* 等本地路径
    if s.startswith('http://127.0.0.1') or s.startswith('http://localhost'):
        return s
    # 本服务上传链产物（/uploads/…）：嘉宾手机经局域网 IP / 公网域名访问时
    # downloadUrl 带的是那个 host，不是 127.0.0.1 —— 去掉 host 当本地路径，
    # 否则会被当外链丢弃、换成池里的假头像。
    _u = urllib.parse.urlsplit(s)
    if (_u.scheme in ('http', 'https') and _u.path.startswith('/uploads/')
            and 'newstartjx.com' not in _u.netloc):
        return _u.path + (('?' + _u.query) if _u.query else '')
    if 'newstartjx.com' in s:
        f = hosted_lookup(s)
        if not f:
            return ''
        # 同图换名兜底：hosted 副本若 md5 命中占位集 → 也当空
        if _file_is_placeholder(os.path.join(HOSTED_DIR, f)):
            return ''
        return '/m/avatar-hosted/' + f
    # 其他 http(s)/协议相对外链：不直出（A4 外链纪律 + 防裂图）
    return ''


def pool_pick(guest_id):
    pl = get_pool()
    if not pl:
        return ''
    idx = zlib.crc32(str(guest_id or 0).encode('utf-8')) % len(pl)
    return '/m/avatar-pool/' + pl[idx][0]


def initial_url(nick):
    return '/m/avatar-initial.svg?t=' + urllib.parse.quote(_first_char(nick))


def resolve_avatar(obj):
    """统一出口：自己头像 → 池分配 → 首字 SVG。obj 可为 dict / sqlite3.Row。"""
    own = _field(obj, 'avatar') or _field(obj, 'headimgurl') or ''
    gid = _field(obj, 'guestId') or _field(obj, 'id') or 0
    nick = _field(obj, 'nickname') or _field(obj, 'name') or ''
    u = normalize_own(own)
    if u:
        return u
    return pool_pick(gid) or initial_url(nick)


def resolve_avatar_safe(obj, default=''):
    try:
        return resolve_avatar(obj) or default
    except Exception:
        return default


# ---------------------------------------------------------------- 路由

def _initial_svg(ch):
    """首字头像：md5(字) 定色相，200×200 圆底白字（无外部字体依赖）。"""
    ch = _first_char(ch) or '宾'
    hue = int(hashlib.md5(ch.encode('utf-8')).hexdigest()[:8], 16) % 360
    bg = 'hsl(%d,62%%,52%%)' % hue
    fg = '#fff'
    font = ('-apple-system,BlinkMacSystemFont,\'PingFang SC\','
            '\'Microsoft YaHei\',sans-serif')
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"'
        ' viewBox="0 0 200 200">'
        '<rect width="200" height="200" rx="200" fill="%s"/>'
        '<text x="100" y="100" fill="%s" font-size="96" font-family="%s"'
        ' text-anchor="middle" dominant-baseline="central">%s</text>'
        '</svg>' % (bg, fg, font, _esc(ch)))


def _esc(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def register(app):
    from flask import request, send_from_directory, Response, jsonify

    get_pool()   # 启动即扫描（缓存命中时只 stat，快）

    @app.route('/m/avatar-pool/<name>', methods=['GET'])
    def _serve_pool_file(name):
        if not _POOL_RE.match(name):
            return Response('not found', status=404, mimetype='text/plain')
        try:
            return send_from_directory(POOL_DIR, name, max_age=86400)
        except FileNotFoundError:
            return Response('not found', status=404, mimetype='text/plain')

    @app.route('/m/avatar-hosted/<name>', methods=['GET'])
    def _avatar_hosted_file(name):
        if not _HOSTED_RE.match(name):
            return Response('not found', status=404, mimetype='text/plain')
        try:
            return send_from_directory(HOSTED_DIR, name, max_age=86400)
        except FileNotFoundError:
            return Response('not found', status=404, mimetype='text/plain')

    @app.route('/m/avatar-initial.svg', methods=['GET'])
    def _avatar_initial():
        svg = _initial_svg(request.args.get('t') or '')
        return Response(svg, mimetype='image/svg+xml', headers={
            'Cache-Control': 'public, max-age=86400'})

    def _effect_body():
        """前端请求体是传输层密文（AGENTS 坑 4）：get_json 拿不到，必须先解密。
        依次尝试：明文 JSON → 去引号后 crypto.decrypt_text → JSON。"""
        raw = request.get_data(as_text=True) or ''
        cands = [raw]
        try:
            from sxhd import crypto as _c
            cands.append(_c.decrypt_text(raw.strip().strip('"')))
        except Exception:
            pass
        for t in cands:
            try:
                obj = json.loads(t)
                if isinstance(obj, str):
                    obj = json.loads(obj)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
        return {}

    def _effect():
        if request.method == 'DELETE':
            return jsonify({'status': 'ok', 'message': '', 'data': {}})
        body = _effect_body()
        url = body.get('imageURL') or body.get('imageUrl') or ''
        # 前端把 res.sessionhd.newstartjx.com 改写成阿里云内网主机再发来；
        # 本地拿不到内网 OSS，先还原成原站公网主机名，再走下面的本地化。
        url = str(url).replace('sessionhd.oss-cn-shanghai-internal.aliyuncs.com',
                               'res.sessionhd.newstartjx.com')
        # 本地无 AI 卡通化服务：原图直返是诚实降级（前端把返回值当
        # canvas 源 + 叠加已选边框，确认时走上传链落盘）。原站域名可
        # 能已下载 → 给本地 hosted；其余原样（上传链产物本就是本地）。
        if 'newstartjx.com' in str(url):
            f = hosted_lookup(url)
            if f:
                url = '/m/avatar-hosted/' + f
            else:
                url = pool_pick(body.get('guestId') or 0)
        return jsonify({'status': 'ok', 'message': '', 'data': url or ''})

    for p in ('/weixin/guest/avatar/effect', '/guest/avatar/effect'):
        app.add_url_rule(
            p, endpoint='avatar_effect_' + re.sub(r'\W+', '_', p).strip('_'),
            view_func=_effect, methods=['POST', 'DELETE'])
