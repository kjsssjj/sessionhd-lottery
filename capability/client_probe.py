"""线上 client 端调试客户端 —— 「带会话的密文 HTTP + 新访客注册」的唯一实现。

为什么要有这个模块（E4 判据点名的反模式，2026-12-02 收编）
--------------------------------------------------------------
同一能力在 scripts/ 里有**三份实现**：
  · probe_action_apis.py            —— call/parse/_retry/fresh_guest 原件
  · probe_ws.py                     —— exec(probe_action_apis 源码) 取 call/fresh_guest
  · e2e_winning.py                  —— 同上，又 exec 一次
  · probe_clientapp_apis.py         —— 整段复制 call/parse/_retry
`exec` 别人的源码当 import 用，等于没有模块边界：改一处不同步就是静默漂移，
而且脚本之间形成隐式调用图（E4「能力住在脚本里」的活样本）。此处收编为唯一实现。

成员（全部为「打线上」调试用；本地复刻服务不依赖本模块）：
  parse(raw)               密文响应剥壳：
                             空 → {'_empty': True}
                             JSON 字符串（axios 密文被再包一层）→ 再解一层
                             裸密文 → decrypt_text
                             都不是 → {'_raw': 前 200 字符}
  call(method, path, body) 带会话 cookie + 重试的密文 HTTP；返回 (code, dict)
  fresh_guest()            新访客：建会话 → 签到 → 成为核销员并激活
  admin_call(...)          用 admin 会话（data/admin.cookies.txt）调 /m/*
  activate_verifier(userid) 核销员置为启用的正确调用（PUT 完整对象，不是 POST 新建）

判据（迁移自证）：
  · 四个消费点真跑 `python3 -m py_compile` 通过；
  · `parse` 与迁移前逐字节同实现（git show 旧文件 exec 后对同一输入比对输出）；
  · probe_ws / e2e_winning / probe_clientapp_apis 加载成功且 `call` 来自本模块。

反例（本模块现在会失败的具体例子）：
  本模块不负责本地复刻服务 —— 打 `http://127.0.0.1:18437` 会因会话/cookie 不匹配
  得到 `{'_err': ...}` 或业务态响应；它是线上调试工具，不是 e2e 底座。
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = '/Users/mac/sessionhd-rebuild'
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sxhd.collect import _fetch, _COOKIES, capture_cookies  # noqa: E402
from sxhd.config import UA, ssl_ctx  # noqa: E402
from sxhd import crypto  # noqa: E402

BASE = 'https://client.sessionhd.com'
UID = '57b4b7df448e4493bc80e31c58d45bad'


def _retry(fn, tries=4, delay=1.5):
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            time.sleep(delay * (i + 1))
    raise last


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
    h = {'User-Agent': UA, 'Referer': BASE + '/app/index.html'}
    data = None
    if method != 'GET':
        payload = json.dumps(body if body is not None else {}, ensure_ascii=False)
        data = crypto.encrypt_text(payload).encode()
        h['Content-Type'] = 'application/json'
    if _COOKIES:
        h['Cookie'] = '; '.join(f'{k}={v}' for k, v in _COOKIES.items())

    def _go():
        req = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30, context=ssl_ctx()) as r:
                return r.status, parse(r.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            return e.code, parse(e.read().decode('utf-8', 'replace'))

    try:
        return _retry(_go, tries=3, delay=1.2)
    except Exception as e:
        return 0, {'_err': type(e).__name__}


def admin_call(method, path, body=None):
    """用 admin 会话调 /m/* —— 激活核销员等后台动作要用它。"""
    from sxhd.config import BY_NAME, UA as _UA
    from sxhd.http import Client as _C
    from sxhd import crypto as _c
    base = BY_NAME['admin'].origin
    cli = _C(base, cookie_file=f'{ROOT}/data/admin.cookies.txt')
    data = None
    hdr = {'User-Agent': _UA, 'Referer': base + '/customer/index.html'}
    if body is not None:
        data = _c.encrypt_text(json.dumps(body, ensure_ascii=False)).encode()
        hdr['Content-Type'] = 'application/json'
    req = urllib.request.Request(base + path, data=data, headers=hdr, method=method)
    try:
        with cli.opener.open(req, timeout=25) as r:
            raw = r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
    try:
        o = json.loads(raw)
        if isinstance(o, str):
            o = json.loads(_c.decrypt_text(o))
        return o
    except Exception:
        try:
            return json.loads(_c.decrypt_text(raw))
        except Exception:
            return {'_raw': raw[:100]}


def activate_verifier(userid):
    """把关嘉宾的核销员置为启用。

    坑：`POST m/activity/guest/winning/record/verifiers` 是**新建**，
    激活要用 `PUT` 同一路径 + 该核销员完整对象（status='1'）。
    且必须激活**当前这个嘉宾 userid** 的那条 —— 激活别人只会继续「权限不足」。
    """
    v = admin_call('GET', '/m/activity/guest/winning/record/verifiers?no=1&size=100')
    rows = ((v.get('data') or {}).get('dataList')) or []
    mine = next((r for r in rows if r.get('userid') == userid), None)
    if not mine:
        return None
    return admin_call('PUT', '/m/activity/guest/winning/record/verifiers',
                      dict(mine, status='1'))


def fresh_guest():
    _COOKIES.clear()
    capture_cookies(True)
    h = _retry(lambda: _fetch(f'{BASE}/h5/index.html?uid={UID}', timeout=40)).decode('utf-8', 'replace')
    m = re.search(r'value="([0-9a-f]{32})"\s+id="userid"', h)
    g = m.group(1) if m else None
    if not g:
        return None
    _retry(lambda: _fetch(f'{BASE}/h5/index.html?userid={g}', timeout=40))
    code, doc = call('POST', f'/weixin/guest/signin/do?uid={UID}',
                     {'avatar': '', 'originalAvatar': '', 'groupCode': ''})
    print(f"  新嘉宾 {g}  签到=[{code}] {json.dumps(doc, ensure_ascii=False)[:70]}")
    # 成为核销员 + 激活（否则 verifier/verify/record 恒为「权限不足」）
    # 网络抖动常见，这里失败不影响主流程（后面探测会重试）
    try:
        call('POST', '/verifier/become', {})
        if activate_verifier(g):
            print("  核销员已激活 (status=1)")
    except Exception as e:
        print(f"  · 核销员激活跳过（抖动）: {str(e)[:60]}")
    return g
