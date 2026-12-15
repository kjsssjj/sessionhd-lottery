#!/usr/bin/env python3
"""动作接口（需参数）逐个打通

参数形状来自 scripts/analyze_action_apis.py 从 clientapp JS 挖出的调用点。
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, '/Users/mac/sessionhd-rebuild')
from sxhd.collect import _fetch, _COOKIES, capture_cookies  # noqa: E402
from sxhd.config import UA, ssl_ctx  # noqa: E402
from sxhd import crypto  # noqa: E402

ROOT = '/Users/mac/sessionhd-rebuild'
BASE = 'https://client.sessionhd.com'
UID = '57b4b7df448e4493bc80e31c58d45bad'
# 打赏名单 id —— 活动内真实 id，不是 1（写死 1 会得「打赏名单不存在」）
ROSTER_ID = 1397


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


def _admin_call(method, path, body=None):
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
    v = _admin_call('GET', '/m/activity/guest/winning/record/verifiers?no=1&size=100')
    rows = ((v.get('data') or {}).get('dataList')) or []
    mine = next((r for r in rows if r.get('userid') == userid), None)
    if not mine:
        return None
    return _admin_call('PUT', '/m/activity/guest/winning/record/verifiers',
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


# (method, path, body) —— 参数来自 JS 调用点
ACTIONS = [
    ('GET',    f'/weixin/dictionaries?groupCode=pa_pattern_type', None),
    ('GET',    f'/weixin/guest/signin/live?uid={UID}', None),
    # 名单 id 是活动内真实 id（1397），不是 1 —— 写死 1 会得「打赏名单不存在」
    ('GET',    f'/weixin/chat/reward/zans?rosterId={ROSTER_ID}&uid={UID}', None),
    ('GET',    f'/weixin/game/pointsGameDetail/personalRankings?no=1&size=3', None),
    ('GET',    f'/weixin/game/pointsGameDetail/teamRankings?no=1&size=3', None),
    ('POST',   '/weixin/game/points/permission', {}),
    ('GET',    '/weixin/lottery/box/permission', None),
    ('GET',    '/weixin/lottery/pachinko/permission', None),
    ('GET',    f'/weixin/guest/address?uid={UID}', None),
    ('GET',    f'/weixin/other/match/list?uid={UID}', None),
    ('POST',   '/weixin/guest/signin/vcode', {'mobile': '13800138000'}),
    # 点赞动作的字段是 targetId（不是 rosterId）—— 从 clientapp 调用点实测
    ('POST',   '/weixin/chat/reward/zan', {'targetId': ROSTER_ID}),
    ('POST',   '/weixin/chat/super_barrage/free', {'content': '复刻测试弹幕'}),
    # voucher 走名单 id + 已登记的 giftCode；缺 quantity 会得「数量不能小于1」
    ('POST',   '/weixin/chat/reward/voucher',
     {'paymentType': 'wechat', 'rosterId': ROSTER_ID, 'rosterName': '测试打赏名单',
      'giftCode': 'starshine', 'giftName': '点亮星光', 'giftUnit': '个',
      'quantity': 1, 'payAmount': 5}),
    # become 已在 fresh_guest 里调过；这里重复调会得「请勿重复申请」（业务态，算过）
    ('POST',   '/verifier/become', {}),
    ('GET',    '/verifier/data', None),
    ('GET',    '/verifier/verify/record', None),
    ('POST',   '/verifier/verify/self', {'tradeNo': 'x'}),
]

# 业务态：原站真实响应，不是错误，同样算「接口打通」
BIZ_OK = {
    '请勿重复申请',      # verifier/become 重复调用
    '直播未开启',        # live：需推流配置，另论
    '没有足够的短信包',  # vcode：付费
    '奖品不存在',        # verify/self：需真实中奖 tradeNo
}


def main():
    g = fresh_guest()
    out = {'uid': UID, 'guest': g, 'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'results': []}
    ok = 0
    for method, path, body in ACTIONS:
        code, resp = call(method, path, body)
        st = resp.get('status') if isinstance(resp, dict) else None
        msg = resp.get('message') if isinstance(resp, dict) else None
        good = code == 200 and (st == 'ok' or msg in BIZ_OK)
        if good:
            ok += 1
        print(f"  {'✓' if good else '·'} [{code:>3}] {method:<6} {path[:58]:<58} "
              f"{json.dumps(resp, ensure_ascii=False)[:90]}")
        out['results'].append({'method': method, 'path': path, 'body': body,
                               'code': code, 'response': resp})
    out['ok'] = ok
    dst = f'{ROOT}/data/real/clientapp__actions_probe.json'
    json.dump(out, open(dst, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(f"\n成功 {ok} / {len(ACTIONS)}")
    print(f"已存档: {dst}")


if __name__ == '__main__':
    main()
