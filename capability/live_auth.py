# -*- coding: utf-8 -*-
"""capability/live_auth.py —— 本机常驻服务（127.0.0.1:18437）开了管理口令后，
验收/审计脚本打它时自动带上口令。

为什么需要
----------
`SESSIONHD_ADMIN_TOKEN` 开启后，常驻服务的 /admin* 与非 GET /m/* 都要口令；
verify_all 等几十个脚本历史上直接 urllib 打 18437、不带口令 → 一片 401
（2026-12-10 实测 6 行变红：A6/A13/A15/C1/D4/H1），却不是功能坏了。

怎么做
------
口令来源（按序）：环境变量 SESSIONHD_ADMIN_TOKEN → 常驻服务的 launchd plist
（~/Library/LaunchAgents/com.sessionhd.replica.plist，服务真正用的那份）。
`install()` 装一个全局 urllib opener：**只对 127.0.0.1/localhost:18437**、
且请求自己没带凭据时，补 `X-Admin-Token`。临时根（随机端口）不受影响，
所以「无凭据 → 401」一类判据在临时根上照常成立。

子进程：verify_all 把 `capability/live_auth_site` 前置进 PYTHONPATH 并设
SESSIONHD_LIVE_AUTH=1，那里的 sitecustomize 在子进程启动时调用 install()。

口令只放进请求头，不打印、不写日志。
"""
import os
import plistlib
import urllib.request
from urllib.parse import urlsplit

LIVE_PORT = 18437
_PLIST = os.path.expanduser('~/Library/LaunchAgents/com.sessionhd.replica.plist')
_LOCAL = ('127.0.0.1', 'localhost')


def token():
    t = (os.environ.get('SESSIONHD_ADMIN_TOKEN') or '').strip()
    if t:
        return t
    try:
        with open(_PLIST, 'rb') as f:
            env = plistlib.load(f).get('EnvironmentVariables') or {}
        return str(env.get('SESSIONHD_ADMIN_TOKEN') or '').strip()
    except Exception:
        return ''


def _is_live(url):
    u = urlsplit(url)
    return u.hostname in _LOCAL and (u.port or 80) == LIVE_PORT


_INSTALLED = False


def install():
    """在 urllib 的 HTTP 处理层（所有 opener 共用的 do_request_）补口令：
    脚本自建 build_opener / 带 ssl context 的 urlopen 也都覆盖到。
    没有口令时什么都不做。返回是否已装。"""
    global _INSTALLED
    tok = token()
    if not tok:
        return False
    if _INSTALLED:
        return True
    orig = urllib.request.AbstractHTTPHandler.do_request_

    def do_request_(self, request):
        request = orig(self, request)
        if (_is_live(request.full_url)
                and not request.has_header('X-admin-token')
                and not request.has_header('Authorization')
                and not request.has_header('X-Admin-Token')):
            request.add_unredirected_header('X-Admin-Token', tok)
        return request

    urllib.request.AbstractHTTPHandler.do_request_ = do_request_
    urllib.request.HTTPHandler.http_request = do_request_
    urllib.request.HTTPSHandler.https_request = do_request_
    _INSTALLED = True
    return True


def browser_credentials(origin=None):
    """Playwright new_context(http_credentials=...) 用；没有口令返回 None。
    给了 origin 时 Basic 凭据只发往该源，避免页面引用的第三方资源收到口令。"""
    tok = token()
    if not tok:
        return None
    cred = {'username': 'admin', 'password': tok}
    if origin:
        cred['origin'] = origin
    return cred


def child_env(env=None):
    """给子进程用：前置 live_auth_site 到 PYTHONPATH 并打开开关。"""
    env = dict(os.environ if env is None else env)
    site = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'live_auth_site')
    env['PYTHONPATH'] = site + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env['SESSIONHD_LIVE_AUTH'] = '1'
    return env
