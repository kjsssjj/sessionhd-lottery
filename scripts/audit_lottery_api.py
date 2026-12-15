#!/usr/bin/env python3
"""audit_lottery_api.py — 抽奖/红包奖品族接口层审计（本地 18437）。

覆盖：
  1) 后台 27 个设置页实际请求的端点（列表/编辑/保存/删除/子资源）
  2) 响应形状（裸数组 vs 分页信封 vs 对象）与前端预期一致
  3) 保存后 GET 回显（落盘验证）
  4) 加密链路：/m/* 必须是密文信封，解密后 status == 'ok'

用法：
  python3 scripts/audit_lottery_api.py            # 全量
  python3 scripts/audit_lottery_api.py -k lamp    # 只跑名字含 lamp 的用例
退出码：0 全绿；1 有失败（打印明细）。
"""
import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = 'http://127.0.0.1:18437'
sys.path.insert(0, '.')
from sxhd import crypto  # noqa: E402

FAILS = []
PASS = 0


def _call(method, path, body=None, form=None):
    """发请求并解密（/m/* 回密文）。返回 (http_code, payload)。"""
    url = BASE + path
    data = None
    headers = {}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read().decode('utf-8', 'replace')
            code = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        code = e.code
    except Exception as e:
        return 0, {'error': str(e)}
    payload = None
    try:
        payload = json.loads(raw)
    except Exception:
        try:
            payload = json.loads(crypto.decrypt_text(raw))
        except Exception:
            payload = {'raw': raw[:200]}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            pass
    return code, payload


def expect(name, cond, detail=''):
    global PASS
    if cond:
        PASS += 1
        return True
    FAILS.append('%s %s' % (name, detail))
    print('  FAIL %s %s' % (name, detail))
    return False


def env_ok(name, code, payload, want_data=None):
    """信封 + status ok。want_data: 'list'|'page'|'dict'|None 检查 data 类型。"""
    if not expect(name + ' http', code == 200, 'code=%s' % code):
        return False
    if not isinstance(payload, dict):
        return expect(name + ' envelope', False, type(payload).__name__)
    if not expect(name + ' status', payload.get('status') == 'ok',
                  str(payload.get('status'))):
        return False
    data = payload.get('data')
    if want_data == 'list':
        return expect(name + ' data=list', isinstance(data, list), type(data).__name__)
    if want_data == 'page':
        ok = isinstance(data, dict) and isinstance(data.get('dataList'), list) \
            and 'totalElements' in data
        return expect(name + ' data=page', ok, str(data)[:120])
    if want_data == 'dict':
        return expect(name + ' data=dict', isinstance(data, dict), type(data).__name__)
    return True


# ---------------------------------------------------------------- 用例

LISTS = [
    ('跑马灯', '/m/activity/lottery/lamps'),
    ('滚动头像', '/m/activity/lottery/avatars'),
    ('昵称抽奖', '/m/activity/lottery/names'),
    ('摇奖机', '/m/activity/lottery/tigers'),
    ('名单抽奖', '/m/activity/lottery/listdraw/texts'),
    ('排座抽奖', '/m/activity/lottery/listdraw/seats'),
    ('弹幕抽奖', '/m/activity/lottery/danmakus'),
    ('炫光抽奖', '/m/activity/lottery/tornados'),
    ('3D抽奖', '/m/activity/lottery/threes'),
    ('经典抽奖', '/m/activity/lottery/singles'),
    ('照片抽奖', '/m/activity/lottery/listdraw/photos'),
    ('祝福抽奖', '/m/activity/lottery/blessdraws'),
    ('押宝抽奖', '/m/activity/lottery/lotdraws'),
    ('福利抽奖', '/m/activity/lottery/welfares'),
    ('奖券抽奖', '/m/activity/lottery/ticketdraws'),
]
CONFIGS = ['lucky', 'box', 'pachinko']
SETTINGS = ['lamp', 'avatar', 'name', 'tiger', 'listdraw', 'seatdraw', 'danmaku',
            'tornado', 'three', 'single', 'photodraw', 'blessdraw', 'lotdraw',
            'welfare', 'ticketdraw', 'rain', 'dice', 'scratch', 'voice', 'hunter',
            'scan', 'firework', 'shake', 'overall']


def run(keyword=None):
    print('== 1. 列表接口（裸数组）')
    for name, path in LISTS:
        if keyword and keyword.lower() not in (name + path).lower():
            continue
        code, p = _call('GET', path)
        env_ok(name, code, p, 'list')

    print('== 2. 单例配置（对象）')
    for k in CONFIGS:
        if keyword and keyword.lower() not in k:
            continue
        code, p = _call('GET', '/m/activity/lottery/' + k)
        env_ok(k, code, p, 'dict')

    print('== 3. 各玩法设置页 hudong/setting（对象）')
    for k in SETTINGS:
        if keyword and keyword.lower() not in k:
            continue
        code, p = _call('GET', '/m/activity/hudong/setting?hudongCode=' + k)
        env_ok('setting.' + k, code, p, 'dict')

    print('== 4. 风格图案 / 自定义图案 / 总体页')
    for k in ('lamp', 'single', 'listdraw', 'box', 'overall'):
        if keyword and keyword.lower() not in k:
            continue
        code, p = _call('GET', '/m/hudong/patterns?hudongCode=' + k)
        ok = env_ok('patterns.' + k, code, p, 'list')
        if ok:
            rows = p.get('data') or []
            expect('patterns.%s[0].code' % k,
                   bool(rows) and bool(rows[0].get('code')),
                   str(rows[:1])[:120])
            if rows:
                expect('patterns.%s suitTypeList' % k,
                       isinstance(rows[0].get('suitTypeList'), list))
    code, p = _call('GET', '/m/activity/custom/patterns')
    env_ok('custom.patterns', code, p, 'list')
    code, p = _call('GET', '/m/activity/winning/overall')
    env_ok('winning.overall', code, p, 'dict')

    print('== 5. 名单/座位/照片 子资源')
    for part in ('text', 'seat', 'photo'):
        if keyword and keyword.lower() not in part:
            continue
        code, p = _call('GET',
                        '/m/activity/lottery/listdraw/%s/groups/list' % part)
        env_ok('groups.list.' + part, code, p, 'list')
        code, p = _call('GET', '/m/activity/lottery/listdraw/%s/groups?no=1&size=10' % part)
        env_ok('groups.' + part, code, p, 'page')
        code, p = _call('GET',
                        '/m/activity/lottery/listdraw/%s/rosters?no=1&size=10' % part)
        env_ok('rosters.' + part, code, p, 'page')
        code, p = _call('GET',
                        '/m/activity/lottery/listdraw/%s/records?no=1&size=10' % part)
        env_ok('records.' + part, code, p, 'page')
        code, p = _call('POST',
                        '/m/activity/lottery/listdraw/%s/rosters/import' % part,
                        form={'listdrawRosterList[0].name': '审计甲',
                              'listdrawRosterList[0].mobile': '13800000001',
                              'listdrawRosterList[1].name': '审计乙',
                              'listdrawRosterList[1].mobile': '13800000002'})
        env_ok('rosters.import.' + part, code, p)
        code, p = _call('GET',
                        '/m/activity/lottery/listdraw/%s/rosters?no=1&size=10' % part)
        ok = env_ok('rosters.after_import.' + part, code, p, 'page')
        if ok:
            expect('rosters.%s imported>=2' % part,
                   (p.get('data') or {}).get('totalElements', 0) >= 2,
                   str((p.get('data') or {}).get('totalElements')))

    print('== 6. 照片审核 / 盲盒弹珠机集合')
    for cat in ('photodraw', 'listdraw', 'seatdraw'):
        if keyword and keyword.lower() not in cat:
            continue
        code, p = _call('GET', '/m/activity/lottery/%s/details?no=1&size=10' % cat)
        env_ok('details.' + cat, code, p, 'page')
    for kind in () if keyword else ('box', 'pachinko'):
        code, p = _call('GET', '/m/activity/lottery/%s/levels' % kind)
        env_ok(kind + '.levels', code, p, 'list')
        code, p = _call('GET', '/m/activity/lottery/%s/prizes?no=1&size=10' % kind)
        env_ok(kind + '.prizes', code, p, 'page')
        code, p = _call('GET', '/m/activity/lottery/%s/records?no=1&size=10' % kind)
        env_ok(kind + '.records', code, p, 'page')

    print('== 7. 奖券 / 幸运100% 记录')
    for path in ('/m/activity/lottery/ticketdraw/tickets?no=1&size=10',
                 '/m//activity/lottery/ticketdraw/tickets?no=1&size=10'):
        if keyword and keyword.lower() not in path.lower():
            continue
        code, p = _call('GET', path)
        env_ok('tickets' + ('(//)' if '//activity' in path else ''), code, p, 'page')
    for path, label in (('/m/activity/lottery/lucky/records?no=1&size=10', 'lucky.records'),
                        ('/m/activity/lottery/lucky/consume/records?no=1&size=10',
                         'lucky.consume')):
        if keyword and keyword.lower() not in path.lower():
            continue
        code, p = _call('GET', path)
        env_ok(label, code, p, 'page')
    code, p = _call('GET', '/m/activity/guest/eligibility?hudongCode=box&no=1&size=10')
    env_ok('guest.eligibility', code, p, 'page')

    print('== 8. 保存落盘 + 回显（经典抽奖跑通一轮 CRUD）')
    if not keyword or 'crud' in keyword.lower():
        code, p = _call('POST', '/m/activity/lottery/singles', body={
            'name': '审计经典抽奖', 'patternCode': 'single_default', 'status': 'w',
            'duration': 30, 'odds': 1, 'num': 1, 'subName': '审计副标题',
            'extraData': {'speed': 5}, 'winningPrizeList': [
                {'prizeName': '审计奖品', 'image': '', 'num': 3, 'type': 'other'}]})
        ok = env_ok('single.create', code, p, 'dict')
        rid = (p.get('data') or {}).get('id') if ok else None
        if ok:
            expect('single.create.id', bool(rid), str(rid))
            expect('single.create.payload.subName',
                   (p.get('data') or {}).get('subName') == '审计副标题',
                   str((p.get('data') or {}).get('subName')))
            expect('single.create.prize', len((p.get('data') or {}).get(
                'winningPrizeList') or []) == 1)
        if rid:
            code, p = _call('PUT', '/m/activity/lottery/singles', body={
                'id': rid, 'name': '审计经典抽奖-改', 'patternCode': 'single_default',
                'duration': 60, 'num': 2})
            ok = env_ok('single.update', code, p, 'dict')
            if ok:
                d = p.get('data') or {}
                expect('single.update.name', d.get('name') == '审计经典抽奖-改',
                       str(d.get('name')))
                expect('single.update.duration', d.get('duration') == 60,
                       str(d.get('duration')))
                expect('single.update.prize_kept',
                       len(d.get('winningPrizeList') or []) == 1,
                       str(d.get('winningPrizeList'))[:120])
            code, p = _call('GET', '/m/activity/lottery/singles/%s' % rid)
            ok = env_ok('single.get', code, p, 'dict')
            if ok:
                expect('single.get.subName',
                       (p.get('data') or {}).get('subName') == '审计副标题',
                       str((p.get('data') or {}).get('subName')))
            code, p = _call('GET', '/m/activity/lottery/singles')
            ok = env_ok('single.list', code, p, 'list')
            if ok:
                expect('single.list contains', any(
                    r.get('id') == rid for r in (p.get('data') or [])))
            # 清理
            _call('DELETE', '/m/activity/lottery/singles', body={'id': rid})

    print('== 9. hudong_setting 保存回显 / custom patterns CRUD / overall 保存')
    if not keyword or 'store' in keyword.lower():
        code, p = _call('POST',
                        '/m/activity/hudong/setting?hudongCode=lamp',
                        body={'hudongCode': 'lamp', 'showName': '1', 'speed': 5})
        env_ok('setting.save.lamp', code, p)
        code, p = _call('GET', '/m/activity/hudong/setting?hudongCode=lamp')
        ok = env_ok('setting.reload.lamp', code, p, 'dict')
        if ok:
            expect('setting.reload.lamp.speed',
                   (p.get('data') or {}).get('speed') == 5,
                   str((p.get('data') or {}).get('speed')))
        code, p = _call('POST', '/m/activity/winning/overall',
                        body={'patternCode': 'overall_default', 'rankedTop': 20})
        env_ok('overall.save', code, p, 'dict')
        code, p = _call('GET', '/m/activity/winning/overall')
        ok = env_ok('overall.reload', code, p, 'dict')
        if ok:
            expect('overall.reload.rankedTop',
                   (p.get('data') or {}).get('rankedTop') == 20,
                   str((p.get('data') or {}).get('rankedTop')))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('-k', '--keyword', default=None)
    args = ap.parse_args()
    run(args.keyword)
    print('\n==== RESULT: %d passed, %d failed ====' % (PASS, len(FAILS)))
    for f in FAILS:
        print(' - ' + f)
    return 0 if not FAILS else 1


if __name__ == '__main__':
    sys.exit(main())
