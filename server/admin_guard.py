"""admin_guard.py — 公网最小安全闸（矩阵 F4 · 手写模块，不进生成器）。

能力：给「管理面」加一道**应用层**口令 —— 公网暴露时后台 UI 与写接口
不再是人人可用的裸奔状态；未设置口令时完全关闭（零回归，与 F1~F3 判据
和所有既有 E2E 兼容）。

启用方式（部署时二选一）：
  · `SESSIONHD_ADMIN_TOKEN=<长随机串>` 环境变量（推荐，见 docs/DEPLOY.md §7）
  · 反代层再叠一道 basic_auth（deploy/Caddyfile.example 第一道闸）

无 token 时的默认姿态：**本机（loopback）放行、远程 fail-closed**。
判定按请求来源 `remote_addr`，不按绑定地址 `HOST` —— 服务绑 0.0.0.0
（launchd 现状）时本机后台 UI 仍可用，LAN/公网访问仍被拒。

保护面（与 Caddy 层互补）：
  · `/admin` 与 `/admin/*`（后台 UI + 静态资源）→ 401 + WWW-Authenticate:
    Basic —— 浏览器原生弹登录框，**用户名任意、口令即 token**，之后浏览器
    自动对同域所有请求带上凭据；**内容素材前缀放行**（`OPEN_STATIC_PREFIXES`：
    cdn-res / cdn-oss / cdn-oss-sz / cdn-oss-sz-test / cdn-static），因为
    client/screen 页面匿名引用它们；
  · 非 GET 的 `/m/*`（后台写接口与手机端共用前缀；读 GET 保持开放 ——
    手机端/大屏要读）；
  · 白名单不挡：`/m/setup`、`/m/dictionaries`（客户端明文引导接口）、
    `/m/report`（前端 JS 错误上报，原站匿名可写）、
    `/m/customer/*`（手机端支付/查询链）；
  · `/weixin /auth /verifier /alone /required /ws` 一律不动 —— 客户端与
    大屏通道不受影响（G4 判据）。

凭据带法（四种任一）：
  `X-Admin-Token: <token>` ·
  `Authorization: Bearer <token>` ·
  `Authorization: Basic base64(<任意用户名>:<token>)` ·
  `Cookie: admin_token=<token>`

判据与反例见 `capability/admin_guard_drill.py`（ADMIN-GUARD 4/4 +
selftest 3 反例：guard 没挂 / 放行不落盘 / 把客户端也挡了）。
"""
from __future__ import annotations

import base64
import hmac
import os

from flask import jsonify, make_response, redirect, request

ENV_TOKEN = 'SESSIONHD_ADMIN_TOKEN'
ENV_OPEN = 'SESSIONHD_ADMIN_OPEN'  # =1 且未设口令时，管理面对局域网完全开放
COOKIE = 'admin_token'
# `/m/report`：大屏/前端 JS 错误上报（reportError → fetch POST），原站匿名可写；
# 挡了它会让每页的首个 JS 错误变成一个 401（screen/puzzle 实测）。
WHITELIST_EXACT = ('/m/setup', '/m/dictionaries', '/m/report')
WHITELIST_PREFIXES = ('/m/customer/',)
# 内容素材（皮肤/精灵图/头像等）在原站是**匿名可读**的：client/screen 页面
# 直接引用 `/admin/cdn-*` 路径且不带后台凭据。口令闸只保护管理面（UI 与写
# 接口），不能连内容素材一起挡 —— 曾因此让大屏精灵图 401，皮肤全裂、并由
# `url("undefined")` 派生出 /screen/undefined 的 404。
OPEN_STATIC_PREFIXES = (
    '/admin/cdn-res/',
    '/admin/cdn-oss/',
    '/admin/cdn-oss-sz/',
    '/admin/cdn-oss-sz-test/',
    '/admin/cdn-static/',
)
OPEN_METHODS = ('GET', 'HEAD', 'OPTIONS')
# 后台自带登录页（output/admin 的 Login-*.js / VerifyCode-*.js），入口是 SPA
# 静态资源：只要 /admin/ 整个前缀 401，浏览器就会先弹原生 Basic 对话框，登录页
# 永远看不到。故把「静态产物」与「登录相关接口」放行，其余无扩展名的
# /admin/xxx 仍按管理面拦截。
ADMIN_OPEN_EXACT = (
    '/admin', '/admin/',
    '/admin/login', '/admin/register', '/admin/forgot', '/admin/logout',
    '/admin/captcha', '/admin/captcha/check',
    '/admin/vcode/login', '/admin/vcode/status',
    '/admin/vcode/register', '/admin/vcode/forgot',
    '/admin/vcode/m/logoff',
)
ADMIN_OPEN_SUFFIXES = (
    '.html', '.htm', '.js', '.mjs', '.css', '.map',
    '.png', '.jpg', '.jpeg', '.gif', '.svg', '.ico', '.webp', '.bmp',
    '.woff', '.woff2', '.ttf', '.eot', '.otf',
    '.mp3', '.mp4', '.webm', '.json', '.txt',
)
GUARDED_READ_PREFIXES = (
    '/m/activity/lottery/',
    '/m/activity/guest/winning/records',
    # api_gaps.py 补齐的后台明细/记录/导出（含嘉宾信息），设了口令时读也要口令
    '/m/customer/corp',
    '/m/activity/game/ranking/detail',
    '/m/activity/game/points/',
    '/m/activity/other/auction/details/',
    '/m/activity/other/dedicate/details',
    '/m/activity/other/escape/list/progress',
    '/m/activity/other/koi/message',
    '/m/activity/other/richtext/messages',
    '/m/activity/other/wish/records',
    '/m/activity/score/grade/guest/details',
    '/m/activity/setup/push/record',
    '/m/activity/starter/present/records',
)


def _needs_guard(path: str, method: str) -> bool:
    """哪些请求必须带口令。"""
    if path.startswith(GUARDED_READ_PREFIXES):
        return True
    if path == '/admin' or path.startswith('/admin/'):
        if path in ADMIN_OPEN_EXACT:
            return False
        if path.startswith(OPEN_STATIC_PREFIXES):
            return False
        return not path.lower().endswith(ADMIN_OPEN_SUFFIXES)
    if path.startswith('/m/') and method.upper() not in OPEN_METHODS:
        if path in WHITELIST_EXACT or path.startswith(WHITELIST_PREFIXES):
            return False
        return True
    return False


def _supplied_token(req) -> str:
    """四种带法依次取第一个非空的。"""
    t = (req.headers.get('X-Admin-Token') or '').strip()
    if t:
        return t
    auth = req.headers.get('Authorization') or ''
    low = auth.lower()
    if low.startswith('bearer '):
        return auth[7:].strip()
    if low.startswith('basic '):
        try:
            raw = base64.b64decode(auth[6:].strip()).decode('utf-8', 'replace')
        except Exception:
            return ''
        return raw.split(':', 1)[1].strip() if ':' in raw else raw.strip()
    c = (req.cookies.get('admin_token') if req.cookies else '') or ''
    return c.strip()


def _deny(path: str):
    if path == '/admin' or path.startswith('/admin/'):
        r = make_response('需要管理员口令（SESSIONHD_ADMIN_TOKEN）', 401)
        r.headers['WWW-Authenticate'] = 'Basic realm="sessionhd-admin", charset="UTF-8"'
        return r
    return jsonify({'status': 'failure', 'message': '需要管理员口令'}), 401


def admin_open() -> bool:
    """未设口令且 SESSIONHD_ADMIN_OPEN=1：所有管理接口（含舞台/素材/总控台/开奖运维）免口令、局域网放行。"""
    return (not (os.environ.get(ENV_TOKEN) or '').strip()
            and (os.environ.get(ENV_OPEN) or '').strip() == '1')


def _is_loopback(req) -> bool:
    """请求是否来自本机。无口令时只影响「要不要拦」：本机放行（开发/运维），
    远程一律拒绝（fail-closed）。按请求来源判、不按绑定地址判 —— 否则服务
    绑 0.0.0.0（launchd 现状）且无 token 时，连本机后台 UI 也会被 401 锁死。"""
    addr = (req.remote_addr or '').strip().lower()
    return addr in ('127.0.0.1', '::1', '::ffff:127.0.0.1')


def install(app) -> bool:
    """挂 before_request。无口令时：本机 loopback 放行，远程 fail-closed。"""
    token = (os.environ.get(ENV_TOKEN) or '').strip()
    if not token and (os.environ.get(ENV_OPEN) or '').strip() == '1':
        # 显式开放：不设口令、局域网也放行（用户 2026-12-11 要求；仅限可信内网）
        print('  [admin_guard] %s=1 —— 管理面不设口令、局域网放行' % ENV_OPEN, flush=True)
        return False
    if not token:
        @app.before_request
        def _admin_guard_missing_token():
            if _needs_guard(request.path, request.method) and not _is_loopback(request):
                return _deny(request.path)

        print('  [admin_guard] 未设 %s —— 本机 loopback 放行，远程管理面拒绝访问'
              % ENV_TOKEN, flush=True)
        return False

    @app.before_request
    def _admin_signin_redirect():
        """未登录访问后台入口 → 302 到自建登录页。

        后端原用 Basic 弹框，前端 SPA 自带登录路由 `#/signin` 在缺 customer
        应用的情况下渲染不出表单（实测只有「未授权，请登录」），故用
        output/admin/signin.html 作为独立登录页：手机号 + 密码 + 图形码，
        登录成功即下发 admin_token cookie。
        """
        if request.method not in ('GET', 'HEAD'):
            return None
        if request.path not in ('/admin', '/admin/', '/admin/index.html',
                                '/customer', '/customer/', '/customer/index.html'):
            return None
        supplied = _supplied_token(request)
        if supplied and hmac.compare_digest(supplied, token):
            return None
        nxt = request.path if request.path.startswith('/customer') else ''
        target = '/admin/signin.html' + (('?next=' + nxt) if nxt else '')
        return redirect(target)

    @app.before_request
    def _admin_guard():
        if not _needs_guard(request.path, request.method):
            return None
        supplied = _supplied_token(request)
        if supplied and hmac.compare_digest(supplied, token):
            if (request.cookies.get(COOKIE) or '') != supplied:
                request.environ['sessionhd.admin_cookie'] = True
            return None
        return _deny(request.path)

    # 浏览器 Basic 登录只对 /admin/ 目录下的请求自动带凭据；后台页面发往
    # /m/* 的保存请求拿不到 → 401（headless Chromium 实测）。登录成功后
    # 补一个同源 HttpOnly cookie，_supplied_token 的第四种带法即可放行。
    @app.after_request
    def _admin_guard_cookie(resp):
        if request.environ.get('sessionhd.admin_cookie'):
            resp.set_cookie(COOKIE, _supplied_token(request), path='/',
                            httponly=True, samesite='Strict',
                            secure=request.is_secure)
        return resp

    print('  [admin_guard] 管理面口令已开启（/admin* + 非 GET /m/*，'
          '客户端与 WS 不受影响）', flush=True)
    return True

