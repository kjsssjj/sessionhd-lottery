"""channels/vcode.py — 签到验证码闭环：发码走短信通道，本地校验。

原站 POST /weixin/guest/signin/vcode 在短信包耗尽时回内嵌 error
（data/decrypted/weixin__guest__signin__vcode.json），本机没有「短信包」
这个概念 —— 发码直接走 channels.service.send_sms：mock 档位落
data/sms_outbox.json（本地收码箱），真实档位走阿里云/腾讯云短信模板
（params={'code': ...} 填模板变量）。

状态存 data/vcode_store.json（一个手机号一条）：
  code / sentAt / expireAt / attempts / messageId / kind
频控：同号 60 秒冷却（与前端 initVcodeInterval(60) 对齐）；
有效期 300 秒；最多尝试 5 次；校验成功即消费（一次性）。
场景绑定：issue 记 kind（login/register/forgot/bind…），verify 给 kind
则必须一致 —— 注册的码不能拿去登录/找回。旧记录无 kind 字段时兼容放行
（升级瞬间的 60s 窗口）；场景不符不消耗尝试次数（不构成对码的猜测面）。

前端契约（output/client/js/chunk-85aee55a…js 实读）：
  · POST {mobile} 成功只需外层 status=ok —— .then 里固定 toast
    「发送成功，请注意查收」+ initVcodeInterval(60)；
  · GET vcode/surplus 返回数字，isNaN 或 <=0 不倒计时 ——
    本实现返回「该号剩余冷却秒数」，无 mobile / 未发送过返回 0。
"""
import json
import os
import re
import secrets
import threading
import time

from . import service
from .base import ChannelError

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_DATA = os.path.join(_ROOT, 'data')
_STORE = 'vcode_store.json'
COOLDOWN_SECONDS = 60
EXPIRE_SECONDS = 300
MAX_ATTEMPTS = 5
_CONTENT_TEMPLATE = '您的验证码是 %s，%d 分钟内有效。'
_MOBILE_RE = re.compile(r'1\d{10}')
_ISSUE_RATE = {}
_ISSUE_RATE_LOCK = threading.Lock()
_ISSUE_RATE_LIMITS = ((60, 3600), (10, 3600))


def _now():
    return int(time.time())


def _read():
    path = os.path.join(_DATA, _STORE)
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write(store):
    os.makedirs(_DATA, exist_ok=True)
    path = os.path.join(_DATA, _STORE)
    # 顺手清理一天前的旧记录，存储不无限涨
    cutoff = _now() - 86400
    store = {m: r for m, r in store.items()
             if isinstance(r, dict) and int(r.get('sentAt') or 0) >= cutoff}
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(store, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def valid_mobile(mobile):
    mobile = str(mobile or '').strip()
    return mobile if _MOBILE_RE.fullmatch(mobile) else ''


def cooldown_of(mobile):
    row = _read().get(str(mobile or '').strip()) or {}
    left = int(row.get('sentAt') or 0) + COOLDOWN_SECONDS - _now()
    return max(0, left)


def surplus_of(mobile=''):
    """前端 surplus 语义：返回 >0 的数字则按钮倒计时这么多秒。"""
    mobile = str(mobile or '').strip()
    return cooldown_of(mobile) if mobile else 0


def _issue_rate_wait(mobile, source_ip, now=None):
    """Return a retry delay when an IP or phone exceeds hourly send limits."""
    now = time.time() if now is None else now
    keys = []
    if source_ip:
        keys.append(('ip', str(source_ip), *_ISSUE_RATE_LIMITS[0]))
    keys.append(('mobile', mobile, *_ISSUE_RATE_LIMITS[1]))
    with _ISSUE_RATE_LOCK:
        if len(_ISSUE_RATE) > 1024:
            cutoff = now - 3600
            for key, times in list(_ISSUE_RATE.items()):
                if not times or times[-1] < cutoff:
                    _ISSUE_RATE.pop(key, None)
        waits = []
        for bucket, key, limit, window in keys:
            rate_key = (bucket, key)
            rows = [t for t in _ISSUE_RATE.get(rate_key, [])
                    if now - t < window]
            if len(rows) >= limit:
                waits.append(max(1, int(window - (now - rows[0])) + 1))
            else:
                rows.append(now)
                _ISSUE_RATE[rate_key] = rows
        return max(waits, default=0)


def issue(mobile, kind='', source_ip=''):
    """发一条验证码短信（冷却期内幂等不重发；kind 绑定使用场景）。"""
    mobile = valid_mobile(mobile)
    if not mobile:
        raise ChannelError('请输入正确的手机号码', code='bad_mobile',
                           provider='vcode')
    wait = _issue_rate_wait(mobile, source_ip)
    if wait:
        raise ChannelError('发送过于频繁，请稍后再试', code='rate_limited',
                           provider='vcode')
    store = _read()
    row = store.get(mobile) or {}
    left = int(row.get('sentAt') or 0) + COOLDOWN_SECONDS - _now()
    if left > 0:
        return {'sent': False, 'cooldown': left,
                'messageId': row.get('messageId') or '',
                'expireIn': max(0, int(row.get('expireAt') or 0) - _now())}
    code = '%06d' % secrets.randbelow(1000000)
    now = _now()
    content = _CONTENT_TEMPLATE % (code, EXPIRE_SECONDS // 60)
    r = service.send_sms(mobile, content=content, params={'code': code})
    store[mobile] = {'code': code, 'sentAt': now,
                     'expireAt': now + EXPIRE_SECONDS, 'attempts': 0,
                     'kind': str(kind or ''),
                     'messageId': r.get('messageId') or ''}
    _write(store)
    return {'sent': True, 'cooldown': COOLDOWN_SECONDS,
            'expireIn': EXPIRE_SECONDS,
            'messageId': r.get('messageId') or ''}


def verify(mobile, code, kind=None):
    """校验验证码（一次性；错误计数达上限后锁死该码）。

    kind 给定时要求与发码场景一致；场景不符不消耗尝试次数。
    """
    mobile = str(mobile or '').strip()
    code = str(code or '').strip()
    store = _read()
    row = store.get(mobile)
    if not row:
        return {'ok': False, 'reason': 'not_sent'}
    if _now() > int(row.get('expireAt') or 0):
        store.pop(mobile, None)
        _write(store)
        return {'ok': False, 'reason': 'expired'}
    if kind and row.get('kind') and str(row.get('kind')) != str(kind):
        return {'ok': False, 'reason': 'scene'}
    if int(row.get('attempts') or 0) >= MAX_ATTEMPTS:
        return {'ok': False, 'reason': 'too_many_attempts'}
    row['attempts'] = int(row.get('attempts') or 0) + 1
    if not code or not secrets.compare_digest(code, str(row.get('code'))):
        store[mobile] = row
        _write(store)
        return {'ok': False, 'reason': 'mismatch',
                'remaining': MAX_ATTEMPTS - row['attempts']}
    store.pop(mobile, None)                     # 一次性消费
    _write(store)
    return {'ok': True, 'reason': ''}
