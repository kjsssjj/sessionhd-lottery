"""customer_auth.py — 客户账号体系（注册 / 验证码登录 / 找回 / 换绑 / 登出）。

前端实测契约（output/admin/assets/Login-*、VerifyCode-*.js）：
  GET  vcode/status?mobile=<m>[&type=<t>]  → 冷却毫秒（0 = 可立即发送）
  GET  vcode/login?mobile=<m>              → 发登录码（响应记住待验证手机号）
  POST login?vcode=<6位>                   → 验证码登录（无 body）
  POST login   {username,password,captcha} → 密码登录（admin PassLogin 实测形状）
  POST login   {mobile,pwd,captcha}        → 密码登录（本地扩展别名，同校验）
  GET  captcha?_t=<ts>                     → 图形验证码图片（SVG，cookie 关联）
  GET  captcha/check                       → 图形码开关（admin 前端实测）
  POST register {mobile,pwd,surePass,...}  → 注册（admin 一段，captcha 字段为空串）
  POST register?vcode=<6位> {mobile,...}   → 注册二段：校验手机并建立会话
  POST forgot  {mobile,pwd,surePass}       → 改密（凭二段发放的短时重置令牌 cookie）
  POST forgot?vcode=<6位> {mobile}         → 找回二段：校验短信码 → 发重置令牌
  POST forgot  {mobile,pwd,surePass,captcha=<短信码>} → 本地单请求模式：带码直接改密
  GET  vcode/m/mobile/bind?mobile=<m>      → 换绑发码（已登录）
  GET  vcode/m/logoff                      → 注销会话
  GET  m/customer/me                       → 会话开启时按登录态返回账号

安全基线（2026-12-09 顶级化）：
  · 密码登录失败 5 次锁 15 分钟（customers 行 failCount/lockedUntil）；
  · 登录成功轮换会话 token（旧 token 失效）+ cookie HttpOnly/SameSite=Lax；
  · 窗口限流（内存）：发码 60/时/IP + 10/时/手机，登录 60/15分/IP，注册 30/时/IP；
  · 图形验证码：SESSIONHD_CAPTCHA=0 可关，默认开；答案落 captcha_store.json
    （mock 哲学，与 sms_outbox.json 同：测试可读、真实环境不可达）；
  · 找回密码必须先过短信码（修前可直接改密 —— 安全缺陷已修）：admin 两段式
    走「二段验证 → 短时重置令牌 cookie（600s，一次性）→ 改密」；
    本地单请求可带码直改；改密成功作废该账号全部会话；
  · 审计落 login_audit.jsonl（登录/发码/注册/找回，环形 1000 行）。

存储（data/，原子写）：
  customers.json          账号表（pbkdf2_hmac-sha256 密码哈希，手机号唯一）
  customer_sessions.json  会话表（token → customerId / expireAt，30 天）
  captcha_store.json      图形验证码（token → code，300s 一次性）
  password_reset.json     找回重置令牌（token → mobile，600s 一次性）

验证码复用 server/channels/vcode.py（60s 冷却 / 300s 有效 / 5 次尝试，
mock 档位落 data/sms_outbox.json，本地可查收；真实档位走短信 provider）。
发码绑定使用场景（login/register/forgot）：注册的码不能拿去登录或找回。

开关：SESSIONHD_CUSTOMER_AUTH=1（或 data/customer_auth.json
{"enabled": true}）时 m/customer/me 强制会话校验；未开启时保持原桩，
零回归。登录/注册等**新接口永远可用** —— 功能先开发出来，开关只决定
是否强制登录态。
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time

from flask import jsonify, make_response, request

try:
    from sxhd import crypto as _crypto
except Exception:                                        # pragma: no cover
    _crypto = None

try:
    from channels import vcode as _vcode
except Exception:                                        # pragma: no cover
    _vcode = None

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA = os.path.join(_ROOT, 'data')
_CUSTOMERS = 'customers.json'
_SESSIONS = 'customer_sessions.json'
_AUTH_CFG = 'customer_auth.json'

COOKIE_TOKEN = 'customer_token'
COOKIE_PENDING = 'pending_mobile'
COOKIE_CAPTCHA = 'sessionhd_captcha'
SESSION_SECONDS = 30 * 86400
CAPTCHA_TTL = 300
LOCK_THRESHOLD = 5
LOCK_SECONDS = 900
_PBKDF2_ROUNDS = 120000
_MOBILE_RE = re.compile(r'1\d{10}')
_CAPTCHA_STORE = 'captcha_store.json'
_RESET = 'password_reset.json'
_AUDIT = 'login_audit.jsonl'
_CAPTCHA_CHARS = 'abcdefghjkmnpqrstuvwxyz23456789'
RESET_TTL = 600
COOKIE_RESET = 'reset_token'

_lock = threading.Lock()
_audit_lock = threading.Lock()
_rate = {}
_rate_lock = threading.Lock()


def _now_text():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _now():
    return int(time.time())


def _read(name, default):
    try:
        with open(os.path.join(_DATA, name), encoding='utf-8') as f:
            data = json.load(f)
        return data
    except Exception:
        return default


def _write(name, obj):
    os.makedirs(_DATA, exist_ok=True)
    path = os.path.join(_DATA, name)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _client_ip():
    # X-Forwarded-For is client-controlled unless a trusted-proxy layer
    # explicitly sanitizes it. This app does not configure such a layer.
    # 请求上下文外（进程内自测/后台调用）request 不可用 → 回空串，审计照写。
    try:
        return request.remote_addr or ''
    except RuntimeError:
        return ''


def rate_hit(bucket, key, limit, window):
    """滑动窗口限流：命中上限回剩余等待秒（>0），否则记录本次并回 0。

    _rate 常驻内存：桶数超 512 时顺手淘汰 1 小时无命中的死桶
    （NAT/换 IP 场景 key 会持续增长，不淘汰则内存无限涨）。
    """
    now = time.time()
    with _rate_lock:
        if len(_rate) > 512:
            cutoff = now - 3600
            for k in [k for k, v in _rate.items()
                      if not v or v[-1] < cutoff]:
                _rate.pop(k, None)
        rows = [t for t in _rate.get((bucket, key), []) if now - t < window]
        if len(rows) >= limit:
            return int(window - (now - rows[0])) + 1
        rows.append(now)
        _rate[(bucket, key)] = rows
    return 0


def _audit(event, mobile, result, detail=''):
    """审计（环形 jsonl，最多 1000 行）；失败不影响主流程。"""
    try:
        try:
            ua = (request.headers.get('User-Agent') or '')[:120]
        except Exception:
            ua = ''
        line = json.dumps({'at': _now_text(), 'event': event,
                           'mobile': str(mobile or ''), 'result': result,
                           'ip': _client_ip(), 'ua': ua, 'detail': detail},
                          ensure_ascii=False)
        path = os.path.join(_DATA, _AUDIT)
        with _audit_lock:
            rows = []
            if os.path.isfile(path):
                with open(path, encoding='utf-8') as f:
                    rows = f.read().splitlines()[-999:]
            rows.append(line)
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(rows) + '\n')
    except Exception:
        pass


# ------------------------------------------------------------ 图形验证码

def captcha_required():
    """默认启用（admin 前端有图有输入，闭环成立）；SESSIONHD_CAPTCHA=0 关。"""
    flag = (os.environ.get('SESSIONHD_CAPTCHA') or '').strip().lower()
    return flag not in ('0', 'false', 'off', 'no')


def _captcha_new():
    code = ''.join(secrets.choice(_CAPTCHA_CHARS) for _ in range(4))
    token = secrets.token_hex(8)
    now = _now()
    store = _read(_CAPTCHA_STORE, {})
    store = ({k: v for k, v in store.items()
              if isinstance(v, dict) and int(v.get('expireAt') or 0) > now}
             if isinstance(store, dict) else {})
    store[token] = {'code': code, 'expireAt': now + CAPTCHA_TTL}
    _write(_CAPTCHA_STORE, store)
    return token, code


def _captcha_svg(code):
    colors = ('#33475b', '#c0392b', '#1a6b54', '#7d3c98')
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="100" '
             'height="38" viewBox="0 0 100 38">',
             '<rect width="100" height="38" fill="#f2f3f5"/>']
    for i, ch in enumerate(code):
        x, y = 14 + i * 22, 26 + (i % 2) * 4
        parts.append('<text x="%d" y="%d" font-size="22" '
                     'font-family="monospace" font-weight="bold" '
                     'fill="%s" transform="rotate(%d %d %d)">%s</text>'
                     % (x, y, colors[i % len(colors)],
                        (i % 3 - 1) * 9, x, y, ch))
    for i in range(3):
        parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" '
                     'stroke="#aab" stroke-width="1"/>'
                     % (8, 6 + i * 11, 92, 30 - i * 7))
    parts.append('</svg>')
    return ''.join(parts)


def _captcha_verify(given, token=None):
    """一次性校验；token 缺省从 cookie 取（函数级测试可显式传）。"""
    token = (token if token is not None
             else (request.cookies.get(COOKIE_CAPTCHA) or '')).strip()
    given = str(given or '').strip().lower()
    if not token or not given:
        return False, '请输入图形验证码'
    store = _read(_CAPTCHA_STORE, {})
    row = store.get(token) if isinstance(store, dict) else None
    if not isinstance(row, dict) or int(row.get('expireAt') or 0) <= _now():
        return False, '图形验证码已过期，请刷新'
    ok = secrets.compare_digest(given, str(row.get('code') or ''))
    store.pop(token, None)                 # 一次性（成败都消耗）
    _write(_CAPTCHA_STORE, store)
    return (ok, '' if ok else '图形验证码不正确')


# ------------------------------------------------------------ 找回重置令牌

def _reset_new(mobile):
    """二段短信码验证通过后签发短时重置令牌（一次性）。"""
    token = secrets.token_hex(16)
    now = _now()
    store = _read(_RESET, {})
    store = ({k: v for k, v in store.items()
              if isinstance(v, dict) and int(v.get('expireAt') or 0) > now}
             if isinstance(store, dict) else {})
    store[token] = {'mobile': mobile, 'expireAt': now + RESET_TTL}
    _write(_RESET, store)
    return token


def _reset_take(mobile, token=None):
    """消费重置令牌；mobile 不匹配/过期回 False（一律作废）。

    token 缺省从 cookie 取（函数级测试/自检可显式传）。
    """
    if token is None:
        try:
            token = (request.cookies.get(COOKIE_RESET) or '').strip()
        except Exception:                  # 无请求上下文（函数级自检）
            token = ''
    if not token:
        return False
    store = _read(_RESET, {})
    row = store.pop(token, None) if isinstance(store, dict) else None
    _write(_RESET, store if isinstance(store, dict) else {})
    if not isinstance(row, dict) or int(row.get('expireAt') or 0) <= _now():
        return False
    return row.get('mobile') == mobile


def _kill_sessions(cid):
    """作废某账号全部会话（改密后强制全端重新登录）。"""
    with _lock:
        rows = _sessions()
        kept = {t: r for t, r in rows.items()
                if not (isinstance(r, dict)
                        and int(r.get('customerId') or 0) == int(cid or 0))}
        _write(_SESSIONS, kept)


# ------------------------------------------------------------ 登录锁定

def _locked_remaining(c):
    return max(0, int((c or {}).get('lockedUntil') or 0) - _now())


def _bump_fail(mobile):
    with _lock:
        rows = _customers()
        for c in rows:
            if c.get('mobile') == mobile:
                c['failCount'] = int(c.get('failCount') or 0) + 1
                if c['failCount'] >= LOCK_THRESHOLD:
                    c['lockedUntil'] = _now() + LOCK_SECONDS
                    c['failCount'] = 0
                _write(_CUSTOMERS, rows)
                return


def _reset_fail(mobile):
    with _lock:
        rows = _customers()
        changed = False
        for c in rows:
            if c.get('mobile') == mobile and (c.get('failCount')
                                              or c.get('lockedUntil')):
                c['failCount'] = 0
                c['lockedUntil'] = 0
                changed = True
        if changed:
            _write(_CUSTOMERS, rows)


def _customers():
    rows = _read(_CUSTOMERS, [])
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _sessions():
    rows = _read(_SESSIONS, {})
    return rows if isinstance(rows, dict) else {}


def auth_enforced():
    """会话是否强制（部署开关；默认关 = 与既有桩零回归）。"""
    flag = (os.environ.get('SESSIONHD_CUSTOMER_AUTH') or '').strip().lower()
    if flag in ('1', 'true', 'on', 'yes'):
        return True
    if flag in ('0', 'false', 'off', 'no'):
        return False
    cfg = _read(_AUTH_CFG, {})
    return bool(isinstance(cfg, dict) and cfg.get('enabled'))


def valid_mobile(mobile):
    mobile = str(mobile or '').strip()
    return mobile if _MOBILE_RE.fullmatch(mobile) else ''


def _hash_pwd(pwd, salt):
    return hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'),
                               salt.encode('utf-8'), _PBKDF2_ROUNDS).hex()


def _find_by_mobile(mobile):
    for c in _customers():
        if c.get('mobile') == mobile:
            return c
    return None


def _find_by_id(cid):
    for c in _customers():
        if int(c.get('id') or 0) == int(cid or 0):
            return c
    return None


def _public(c):
    return {'id': c.get('id'), 'salesman': 'local',
            'nickname': c.get('nickname') or ('用户' + str(c.get('mobile'))[-4:]),
            'username': c.get('username') or c.get('mobile'),
            'mobile': c.get('mobile'), 'status': '1', 'source': 'local',
            'registerTime': c.get('registerTime') or '',
            'lastLoginTime': c.get('lastLoginTime') or '',
            'mobileVerified': bool(c.get('mobileVerified'))}


def create_customer(mobile, pwd, nickname=''):
    """注册：手机号唯一；返回账号行（调用方负责建立会话）。"""
    with _lock:
        rows = _customers()
        if any(c.get('mobile') == mobile for c in rows):
            return None, '该手机号已注册'
        salt = secrets.token_hex(8)
        cid = max([int(c.get('id') or 0) for c in rows] + [900000]) + 1
        row = {'id': cid, 'mobile': mobile,
               'nickname': nickname or ('用户' + mobile[-4:]),
               'username': mobile, 'salt': salt,
               'pwdHash': _hash_pwd(pwd, salt),
               'mobileVerified': False,
               'registerTime': _now_text(), 'lastLoginTime': ''}
        rows.append(row)
        _write(_CUSTOMERS, rows)
        return row, ''


def check_password(mobile, pwd):
    c = _find_by_mobile(mobile)
    if not c:
        return None
    if secrets.compare_digest(_hash_pwd(str(pwd), c.get('salt') or ''),
                              c.get('pwdHash') or ''):
        return c
    return None


def set_password(mobile, pwd):
    with _lock:
        rows = _customers()
        for c in rows:
            if c.get('mobile') == mobile:
                salt = secrets.token_hex(8)
                c['salt'] = salt
                c['pwdHash'] = _hash_pwd(pwd, salt)
                _write(_CUSTOMERS, rows)
                return c
    return None


def mark_verified(mobile):
    with _lock:
        rows = _customers()
        for c in rows:
            if c.get('mobile') == mobile:
                c['mobileVerified'] = True
                _write(_CUSTOMERS, rows)
                return c
    return None


def open_session(c):
    """签发会话 token（30 天），并清理过期会话。"""
    token = secrets.token_urlsafe(32)
    now = _now()
    with _lock:
        rows = _sessions()
        rows = {t: r for t, r in rows.items()
                if isinstance(r, dict) and int(r.get('expireAt') or 0) > now}
        rows[token] = {'customerId': c.get('id'), 'createTime': _now_text(),
                       'expireAt': now + SESSION_SECONDS}
        _write(_SESSIONS, rows)
        custs = _customers()
        for row in custs:
            if int(row.get('id') or 0) == int(c.get('id') or 0):
                row['lastLoginTime'] = _now_text()
        _write(_CUSTOMERS, custs)
    return token


def current_session():
    """从 cookie 解析当前登录客户；无效返回 None。"""
    token = (request.cookies.get(COOKIE_TOKEN) or '').strip()
    if not token:
        return None
    row = _sessions().get(token)
    if not isinstance(row, dict) or int(row.get('expireAt') or 0) <= _now():
        return None
    return _find_by_id(row.get('customerId'))


def drop_session():
    token = (request.cookies.get(COOKIE_TOKEN) or '').strip()
    if not token:
        return
    with _lock:
        rows = _sessions()
        if token in rows:
            rows.pop(token, None)
            _write(_SESSIONS, rows)


# ------------------------------------------------------------------ 响应

def _ok(data=None):
    return jsonify({'status': 'ok', 'message': '', 'data': data})


def _warn(message):
    return jsonify({'status': 'warning', 'message': message})


def _ok_with_cookies(data, cookies):
    resp = make_response(jsonify({'status': 'ok', 'message': '', 'data': data}))
    secure = request.is_secure
    for name, value, max_age in cookies:
        resp.set_cookie(name, value, max_age=max_age, httponly=True,
                        samesite='Lax', path='/', secure=secure)
    return resp


def _body():
    try:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def status_millis(mobile):
    """VerifyCode 契约：返回「距上次发送已过的毫秒」（前端 t=60−e/1000）。
    冷却中 left 秒 → 已过 60−left 秒；未发送 / 已过冷却 → 0（可发）。
    """
    if _vcode is None:
        return 0
    left = int(_vcode.cooldown_of(str(mobile or '').strip()))
    if left <= 0:
        return 0
    return max(0, (_vcode.COOLDOWN_SECONDS - left)) * 1000


def _issue_code(mobile, kind, cookie_pending=False):
    if _vcode is None:
        return _warn('验证码通道未加载')
    try:
        r = _vcode.issue(mobile, kind=kind, source_ip=_client_ip())
    except Exception as e:
        return _warn(str(getattr(e, 'message', '') or e))
    data = {'cooldown': r.get('cooldown'),
            'expireIn': r.get('expireIn'),
            'messageId': r.get('messageId') or ''}
    if cookie_pending:
        return _ok_with_cookies(data, [(COOKIE_PENDING, mobile, 1800)])
    return _ok(data)


def _verify_code(mobile, code, kind=None):
    if _vcode is None:
        return False, '验证码通道未加载'
    r = _vcode.verify(mobile, code, kind=kind)
    if r.get('ok'):
        return True, ''
    reason = r.get('reason') or ''
    text = {'not_sent': '请先获取验证码', 'expired': '验证码已过期，请重新获取',
            'too_many_attempts': '尝试次数过多，请重新获取',
            'scene': '验证码与当前操作不匹配，请重新获取',
            'mismatch': '验证码不正确'}.get(reason, '验证码校验失败')
    return False, text


# ------------------------------------------------------------------ 路由

def _grant_admin_token(resp, account):
    """后台登录页登录成功 → 同时下发管理口令牌 cookie。

    背景：管理面靠在 Cookie/头里带 SESSIONHD_ADMIN_TOKEN（admin_guard），而
    登录页走的是 customer 会话（cookie sessionhd_token）。两套凭据不互通时，
    登录成功后一调 /m/* 写接口就 401，只能回退到浏览器 Basic 弹框。
    这里在密码/验证码登录成功时补发同源 HttpOnly 的 admin_token，登录页即成为
    唯一入口。账号名单可用 SESSIONHD_ADMIN_MOBILES（逗号分隔）限定，未设置则
    所有可登录账号都视为管理员（本系统是单口令后台，无分权）。
    """
    tok = (os.environ.get('SESSIONHD_ADMIN_TOKEN') or '').strip()
    if not tok:
        return resp
    allow = [m.strip() for m in
             (os.environ.get('SESSIONHD_ADMIN_MOBILES') or '').split(',')
             if m.strip()]
    mob = str((account or {}).get('mobile') or '')
    if allow and mob not in allow:
        return resp
    resp.set_cookie('admin_token', tok, path='/', httponly=True,
                    samesite='Strict', secure=request.is_secure,
                    max_age=SESSION_SECONDS)
    return resp


def register(app):
    """挂账号体系路由（login/register/forgot 为本地原先 404 的新接口）。"""

    # 覆盖既有桩（extra_routes.py `extra_vcode_status`，固定回 0）而非
    # 新增同 rule —— 同 rule 先注册者赢，add_url_rule 会被旧桩遮蔽。
    def _status_view(**kw):
        mobile = valid_mobile(request.args.get('mobile'))
        return _ok(status_millis(mobile))

    if 'extra_vcode_status' in app.view_functions:
        app.view_functions['extra_vcode_status'] = _status_view
    else:                                                # 兜底：桩不存在则新增
        app.add_url_rule('/vcode/status', 'extra_vcode_status',
                         _status_view, methods=['GET'])

    # ------------------------------------------------------ 图形验证码
    # admin 契约（Login-*.js 实读）：<img src="<ctx>captcha?_t=<ts>"> 图片流，
    # cookie 关联、点击刷新；页面在 /admin/ 下时相对 URL 解析到
    # /admin/captcha —— 根 / /admin / /customer 三个前缀都挂。
    # GET captcha/check 经 axios baseURL '/' 打根，拦截器剥壳后直取 [data]
    # 布尔（true=显示输入框），因此必须 _ok(布尔) 信封。
    def _captcha_view(**kw):
        token, code = _captcha_new()
        resp = make_response(_captcha_svg(code))
        resp.mimetype = 'image/svg+xml'
        resp.headers['Cache-Control'] = 'no-store'
        resp.set_cookie(COOKIE_CAPTCHA, token, max_age=CAPTCHA_TTL,
                        httponly=True, samesite='Lax', path='/',
                        secure=request.is_secure)
        return resp

    def _captcha_check_view(**kw):
        return _ok(captcha_required())

    for _i, _prefix in enumerate(('', '/admin', '/customer')):
        _suffix = _prefix.replace('/', '_') or '_root'
        app.add_url_rule(_prefix + '/captcha',
                         'customer_captcha' + _suffix,
                         _captcha_view, methods=['GET'])
        app.add_url_rule(_prefix + '/captcha/check',
                         'customer_captcha_check' + _suffix,
                         _captcha_check_view, methods=['GET'])

    @app.get('/vcode/<kind>')
    def customer_vcode_issue(kind):
        # kind: login / register / forgot（也接受其他流程名）
        mobile = valid_mobile(request.args.get('mobile'))
        if not mobile:
            return _warn('请输入正确的手机号码')
        wait = rate_hit('vcode_ip', _client_ip(), 60, 3600)
        if not wait:
            wait = rate_hit('vcode_mobile', mobile, 10, 3600)
        if wait:
            _audit('vcode', mobile, 'rate_limited',
                   'kind=%s wait=%s' % (kind, wait))
            return _warn('发送过于频繁，请 %d 分钟后再试' % max(1, wait // 60))
        resp = _issue_code(mobile, kind, cookie_pending=(kind == 'login'))
        _audit('vcode', mobile, 'issued', 'kind=%s' % kind)
        return resp

    @app.get('/vcode/m/mobile/bind')
    def customer_vcode_bind():
        c = current_session()
        mobile = valid_mobile(request.args.get('mobile'))
        if not mobile:
            return _warn('请输入正确的手机号码')
        if not c:
            return _warn('请先登录')
        other = _find_by_mobile(mobile)
        if other and int(other.get('id') or 0) != int(c.get('id') or 0):
            return _warn('该手机号已被其他账号绑定')
        return _issue_code(mobile, 'bind', cookie_pending=False)

    @app.get('/vcode/m/logoff')
    @app.post('/vcode/m/logoff')
    def customer_logoff():
        drop_session()
        resp = make_response(jsonify({'status': 'ok', 'message': '',
                                      'data': {'logoff': True}}))
        resp.delete_cookie(COOKIE_TOKEN, path='/')
        resp.delete_cookie(COOKIE_PENDING, path='/')
        return resp

    @app.post('/login')
    def customer_login():
        body = _body()
        ip = _client_ip()
        # 形状归一：admin PassLogin {username,password,captcha}（实读）
        # / 本地 {mobile,pwd} / 验证码登录 ?vcode=（mobile 走 pending cookie）
        mobile = valid_mobile(body.get('mobile') or body.get('username')
                              or request.args.get('mobile')
                              or request.cookies.get(COOKIE_PENDING))
        pwd = str(body.get('password') or body.get('pwd') or '')
        code = str(request.args.get('vcode') or body.get('vcode') or '').strip()

        if pwd and not code:
            # ------------------------------------------ 密码登录
            if not mobile:
                return _warn('请输入正确的手机号码')
            wait = rate_hit('login_ip', ip, 60, 900)
            if wait:
                _audit('login', mobile, 'rate_limited', 'wait=%s' % wait)
                return _warn('尝试过于频繁，请 %d 秒后再试' % wait)
            if captcha_required():
                ok, err = _captcha_verify(body.get('captcha'))
                if not ok:
                    _audit('login', mobile, 'captcha', err)
                    return _warn(err)
            c = _find_by_mobile(mobile)
            remain = _locked_remaining(c) if c else 0
            if remain > 0:
                _audit('login', mobile, 'locked', 'remain=%s' % remain)
                return _warn('账号已锁定，请 %d 分钟后再试'
                             % max(1, (remain + 59) // 60))
            got = check_password(mobile, pwd) if c else None
            if not got:
                if c:
                    _bump_fail(mobile)
                    remain = _locked_remaining(_find_by_mobile(mobile))
                _audit('login', mobile, 'badpwd' if c else 'nouser', '')
                if remain > 0:
                    return _warn('密码错误次数过多，账号已锁定 %d 分钟'
                                 % max(1, (remain + 59) // 60))
                return _warn('手机号或密码不正确')
            _reset_fail(mobile)
            drop_session()                 # 会话轮换：旧 token 立即作废
            token = open_session(got)
            _audit('login', mobile, 'ok', 'mode=pwd')
            return _grant_admin_token(
                _ok_with_cookies(_public(got),
                                 [(COOKIE_TOKEN, token, SESSION_SECONDS)]), got)

        # ---------------------------------------------- 验证码登录
        # admin SmsCaptcha：POST /login?vcode=<6位>，无 body；
        # mobile 来自发码时记住的 pending cookie。
        if not mobile:
            return _warn('请先获取验证码')
        c = _find_by_mobile(mobile)
        if not c:
            _audit('login', mobile, 'nouser', 'mode=vcode')
            return _warn('该手机号尚未注册')
        ok, err = _verify_code(mobile, code, 'login')
        if not ok:
            _audit('login', mobile, 'badcode', err)
            return _warn(err)
        drop_session()
        token = open_session(c)
        _audit('login', mobile, 'ok', 'mode=vcode')
        resp = _ok_with_cookies(_public(c), [(COOKIE_TOKEN, token, SESSION_SECONDS)])
        resp.delete_cookie(COOKIE_PENDING, path='/')
        return _grant_admin_token(resp, c)

    @app.post('/register')
    def customer_register():
        body = _body()
        mobile = valid_mobile(body.get('mobile'))
        # 二段收码：query vcode（admin SmsCaptcha 实测）→ body.vcode
        # → body.captcha（本地表单扩展）；一段的 captcha 为空串不冲突。
        code = str(request.args.get('vcode') or body.get('vcode')
                   or body.get('captcha') or '').strip()
        if code:
            # 二段：校验手机号并建立会话
            if not mobile:
                return _warn('请输入正确的手机号码')
            ok, err = _verify_code(mobile, code, 'register')
            if not ok:
                _audit('register', mobile, 'badcode', err)
                return _warn(err)
            c = mark_verified(mobile) or _find_by_mobile(mobile)
            if not c:
                return _warn('账号不存在')
            drop_session()
            token = open_session(c)
            _audit('register', mobile, 'verified', '')
            return _ok_with_cookies(_public(c),
                                    [(COOKIE_TOKEN, token, SESSION_SECONDS)])
        if not mobile:
            return _warn('请输入正确的手机号码')
        wait = rate_hit('register_ip', _client_ip(), 30, 3600)
        if wait:
            _audit('register', mobile, 'rate_limited', 'wait=%s' % wait)
            return _warn('注册过于频繁，请稍后再试')
        pwd = str(body.get('pwd') or '')
        sure = str(body.get('surePass') or '')
        if len(pwd) < 6:
            return _warn('密码至少 6 位')
        if sure and pwd != sure:
            return _warn('两次输入的密码不一致')
        row, err = create_customer(mobile, pwd)
        if not row:
            return _warn(err)
        _audit('register', mobile, 'ok', '')
        return _ok(_public(row))

    @app.post('/forgot')
    def customer_forgot():
        body = _body()
        mobile = valid_mobile(body.get('mobile'))
        # 收码顺序：query vcode（admin 二段）→ body.vcode → body.captcha
        # （本地单请求表单）。
        code = str(request.args.get('vcode') or body.get('vcode')
                   or body.get('captcha') or '').strip()
        if not mobile:
            return _warn('请输入正确的手机号码')
        if code:
            # 先过短信码（修前可直接改密 —— 安全缺陷已修）
            ok, err = _verify_code(mobile, code, 'forgot')
            if not ok:
                _audit('forgot', mobile, 'badcode', err)
                return _warn(err)
            c = _find_by_mobile(mobile)
            if not c:
                return _warn('该手机号尚未注册')
            pwd = str(body.get('pwd') or '')
            if pwd:
                # 本地单请求模式：带码直接改密
                sure = str(body.get('surePass') or '')
                if len(pwd) < 6:
                    return _warn('密码至少 6 位')
                if sure and pwd != sure:
                    return _warn('两次输入的密码不一致')
                set_password(mobile, pwd)
                _kill_sessions(c.get('id'))          # 全端会话作废
                _audit('forgot', mobile, 'ok', 'reset+code')
                return _ok({'mobile': mobile})
            # admin 两段第一步：只验证 → 签发短时重置令牌
            token = _reset_new(mobile)
            _audit('forgot', mobile, 'verified', '')
            return _ok_with_cookies({'mobile': mobile, 'verified': True},
                                    [(COOKIE_RESET, token, RESET_TTL)])
        # 无码：仅当持有二段验证发放的重置令牌才允许改密
        pwd = str(body.get('pwd') or '')
        sure = str(body.get('surePass') or '')
        if len(pwd) < 6:
            return _warn('密码至少 6 位')
        if sure and pwd != sure:
            return _warn('两次输入的密码不一致')
        if not _reset_take(mobile):
            _audit('forgot', mobile, 'no_code', '')
            return _warn('请先获取验证码并填写')
        c = set_password(mobile, pwd)
        if not c:
            return _warn('该手机号尚未注册')
        _kill_sessions(c.get('id'))
        _audit('forgot', mobile, 'ok', 'reset')
        resp = make_response(jsonify({'status': 'ok', 'message': '',
                                      'data': {'mobile': mobile}}))
        resp.delete_cookie(COOKIE_RESET, path='/')
        resp.delete_cookie(COOKIE_TOKEN, path='/')
        return resp

    # ---------------------------------------------------------- me 覆盖
    # 仅当强制会话开启时覆盖；默认保持 routes.py 原桩（零回归）。
    # m/customer/me 在加密前缀 /m/ 下：成功回密文，失败回明文信封。
    if auth_enforced():
        endpoint = 'real_m_customer_me'
        orig = app.view_functions.get(endpoint)
        if orig is not None and not getattr(orig, '_auth_wrapped', False):

            def me_view(**kw):
                c = current_session()
                if not c:
                    return jsonify({'status': '202', 'message': '登录已过期'})
                payload = {'status': 'ok', 'message': '', 'data': _public(c)}
                if _crypto:
                    return _crypto.encrypt_text(
                        json.dumps(payload, ensure_ascii=False))
                return jsonify(payload)

            me_view._auth_wrapped = True
            app.view_functions[endpoint] = me_view

    # ------------------------------------------- 后台登录页别名（补齐登录页）
    # output/admin 的 Login-*.js 用 `/admin/` 作 axios base（j.post('login')），
    # 只注册 /login 会让后台登录页 POST 到 /admin/login 落空。同一视图补
    # /admin 与 /customer 前缀别名，主路径 /login 保持不变（手机端 H5 在用）。
    for _ap in ('/admin', '/customer'):
        _as = _ap.replace('/', '_')
        for _suffix, _view, _methods in (
                ('/login', customer_login, ['POST']),
                ('/register', customer_register, ['POST']),
                ('/forgot', customer_forgot, ['POST']),
                ('/logout', customer_logoff, ['GET', 'POST']),
        ):
            _name = 'customer_alias_%s_%s' % (_as.strip('_'), _suffix.strip('/'))
            if _name not in app.view_functions:
                app.add_url_rule(_ap + _suffix, _name,
                                 _view, methods=_methods)
    # 后台 SPA 的「退出」调用根路径 /logout（实测 404）；补一条根别名
    if 'customer_alias_root_logout' not in app.view_functions:
        app.add_url_rule('/logout', 'customer_alias_root_logout',
                         customer_logoff, methods=['GET', 'POST'])
