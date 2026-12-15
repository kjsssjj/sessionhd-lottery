"""jssdk.py — 微信 JS-SDK 签名（setup 响应内嵌字段，不是独立接口）。

前端契约（output/client/js/index.29872935.js 实读）：
  /auth/passed/setup 的 data.jssdk = {appid, timestamp, nonceStr, signature}
  → wx.config({appId: jssdk.appid, timestamp, nonceStr, signature, jsApiList});
  签名 URL 为当前页面 URL（不含 # 及其后片段）。

两档（配了密钥即真签名，未配也能本地跑通）：
  · 真档：SESSIONHD_WECHAT_APPID + SESSIONHD_WECHAT_APPSECRET
    （或 data/jssdk.json {"appid","appSecret"}）：
      微信官方流程 access_token → jsapi_ticket（缓存 7000s）
      → sha1("jsapi_ticket=..&noncestr=..&timestamp=..&url=..")。
  · 本地档：同形状、同算法（ticket 为空串参与摘要），appid 用
    data/jssdk.json 的 appid，缺省沿用原站抓包值。H5 在普通浏览器 /
    微信开发者工具均可用；真实公众号后台校验需配真密钥。
"""
import hashlib
import json
import os
import secrets
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA = os.path.join(_ROOT, 'data')
_CFG = 'jssdk.json'
_SHARE = 'share.json'
_AUDIT = 'jssdk_audit.jsonl'
_AUDIT_KEEP = 200

DEFAULT_APPID = 'wxc814f42bf3baa233'     # 原站 setup 抓包值（形状占位）
_CACHE_SECONDS = 7000                     # 官方 ticket 有效 7200s，留余量
_HTTP_TIMEOUT = 6
_TOKEN_RETRY_ERRCODES = (40001, 40014, 42001)   # token 失效类：清缓存重取一次
_APPID_ERRCODE = 40013                          # appid 无效：重试无意义

_lock = threading.Lock()
_refresh_lock = threading.Lock()   # 防击穿：同一时刻只允许一个刷新者
_audit_lock = threading.Lock()
_cache = {'ticket': '', 'expireAt': 0, 'token': '', 'tokenExpireAt': 0,
          'lastError': ''}


def _read_cfg():
    cfg = {'appid': DEFAULT_APPID, 'appSecret': ''}
    try:
        with open(os.path.join(_DATA, _CFG), encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            if str(data.get('appid') or '').strip():
                cfg['appid'] = str(data['appid']).strip()
            if str(data.get('appSecret') or '').strip():
                cfg['appSecret'] = str(data['appSecret']).strip()
    except Exception:
        pass
    appid = (os.environ.get('SESSIONHD_WECHAT_APPID') or '').strip()
    secret = (os.environ.get('SESSIONHD_WECHAT_APPSECRET') or '').strip()
    if appid:
        cfg['appid'] = appid
    if secret:
        cfg['appSecret'] = secret
    return cfg


def mode():
    """'wechat' = 有密钥走官方签名；'local' = 本地同形签名。"""
    return 'wechat' if _read_cfg()['appSecret'] else 'local'


def normalize_url(url):
    """微信签名要求页面完整 URL，去掉 # 及之后（含空白）。"""
    url = str(url or '').strip()
    return url.split('#', 1)[0]


def _http_json(url):
    from urllib.request import urlopen
    with urlopen(url, timeout=_HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _errcode(data):
    try:
        return int(data.get('errcode') or 0)
    except Exception:
        return 0


def _access_token(cfg, force=False):
    """官方 access_token；force=True 或缓存失效时刷新（防击穿：单刷新者）。"""
    now = int(time.time())
    with _lock:
        if not force and _cache['token'] and now < _cache['tokenExpireAt']:
            return _cache['token']
    with _refresh_lock:
        with _lock:                        # 双重检查：等锁期间别人可能已刷好
            if not force and _cache['token'] and now < _cache['tokenExpireAt']:
                return _cache['token']
        q = ('https://api.weixin.qq.com/cgi-bin/token'
             '?grant_type=client_credential&appid=%s&secret=%s'
             % (cfg['appid'], cfg['appSecret']))
        data = _http_json(q)
        token = str(data.get('access_token') or '')
        if not token:
            err = 'access_token 失败：errcode=%s %s' % (
                _errcode(data), data.get('errmsg') or data)
            with _lock:
                _cache['lastError'] = err
            raise RuntimeError(err)
        with _lock:
            _cache['token'] = token
            _cache['tokenExpireAt'] = now + int(data.get('expires_in')
                                               or _CACHE_SECONDS)
            _cache['lastError'] = ''
        return token


def _jsapi_ticket(cfg, _retry=True):
    """官方 jsapi_ticket；errcode 失效类清 token 后强制重取一次。"""
    now = int(time.time())
    with _lock:
        if _cache['ticket'] and now < _cache['expireAt']:
            return _cache['ticket']
    with _refresh_lock:
        with _lock:
            if _cache['ticket'] and now < _cache['expireAt']:
                return _cache['ticket']
        token = _access_token(cfg)
        q = ('https://api.weixin.qq.com/cgi-bin/ticket/getticket'
             '?access_token=%s&type=jsapi' % token)
        data = _http_json(q)
        ticket = str(data.get('ticket') or '')
        if not ticket:
            errcode = _errcode(data)
            err = 'jsapi_ticket 失败：errcode=%s %s' % (
                errcode, data.get('errmsg') or data)
            with _lock:
                _cache['lastError'] = err
            if _retry and errcode in _TOKEN_RETRY_ERRCODES:
                with _lock:                # token 失效类：清缓存强制重取
                    _cache['token'] = ''
                    _cache['tokenExpireAt'] = 0
                _access_token(cfg, force=True)
                return _jsapi_ticket(cfg, _retry=False)
            raise RuntimeError(err)
        with _lock:
            _cache['ticket'] = ticket
            _cache['expireAt'] = now + int(data.get('expires_in')
                                           or _CACHE_SECONDS)
            _cache['lastError'] = ''
        return ticket


def _audit(url, mode, appid, ok, error=''):
    """签名审计（环形 jsonl，最多 200 行）；失败不影响主流程。"""
    try:
        path = os.path.join(_DATA, _AUDIT)
        line = json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                           'url': url, 'mode': mode, 'appid': appid,
                           'ok': ok, 'error': error}, ensure_ascii=False)
        with _audit_lock:
            rows = []
            if os.path.isfile(path):
                with open(path, encoding='utf-8') as f:
                    rows = f.read().splitlines()[-(_AUDIT_KEEP - 1):]
            rows.append(line)
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(rows) + '\n')
    except Exception:
        pass


def sign(url):
    """生成 wx.config 所需签名（真档取官方 ticket；异常自动回退本地档）。"""
    cfg = _read_cfg()
    url = normalize_url(url) or 'http://127.0.0.1/'
    ticket = ''
    error = ''
    if cfg['appSecret']:
        try:
            ticket = _jsapi_ticket(cfg)
        except Exception as e:                           # pragma: no cover
            error = str(e)
            with _lock:
                _cache['lastError'] = error
    timestamp = int(time.time())
    noncestr = secrets.token_hex(16)
    raw = ('jsapi_ticket=%s&noncestr=%s&timestamp=%d&url=%s'
           % (ticket, noncestr, timestamp, url))
    signature = hashlib.sha1(raw.encode('utf-8')).hexdigest()
    _audit(url, 'wechat' if cfg['appSecret'] else 'local',
           cfg['appid'], ok=not error, error=error)
    return {'appid': cfg['appid'], 'timestamp': timestamp,
            'nonceStr': noncestr, 'signature': signature}


def share_setting():
    """分享素材（data/share.json）→ setup.share；全空回 None（不启用）。
    前端消费契约（index.29872935.js 实读）：
    updateAppMessageShareData({title, desc:share.description, imgUrl})，
    link 由前端自拼，后端只需下发 title/description/imgUrl。"""
    try:
        with open(os.path.join(_DATA, _SHARE), encoding='utf-8') as f:
            cfg = json.load(f)
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    out = {key: str(cfg.get(key) or '').strip()
           for key in ('title', 'description', 'imgUrl')}
    return out if any(out.values()) else None


def status():
    """档位与缓存状态（排障用）。"""
    cfg = _read_cfg()
    with _lock:
        return {'mode': 'wechat' if cfg['appSecret'] else 'local',
                'appid': cfg['appid'],
                'ticketCached': bool(_cache['ticket']),
                'lastError': _cache['lastError'],
                'shareConfigured': share_setting() is not None}
