"""lottery_cases —— 抽奖闭环用例能力（分类无关，可被任意入口复用）。

从 `scripts/e2e_lottery.py` 沉淀：后台轮次 CRUD -> 大屏 WS 协议 -> 进池/抽奖
-> 中奖名单与核销 -> 结束弹奖 -> 删除级联/重复抽/计时器/重置 全链路断言。

用例只依赖调用方注入的 `Api`/`WS` 客户端与 `Cfg` 配置，不含端口、路径、
CLI 语义 —— 入口脚本（e2e_lottery.py / e2e_lottery_family.py）只负责
拉起服务、注入配置、收集退出码。

Cfg 字段：
  cat    分类码（如 shake；本地回归用没人用的分类，避免污染演示数据）
  plural 复数路径段（如 shakes）
  name   用例数据名前缀；prize 奖品名；ident 嘉宾身份标识
"""
import json
import time
from collections import namedtuple
from urllib.parse import urlsplit

from capability.lottery_harness import WS, check, ok

Cfg = namedtuple('Cfg', 'cat plural name prize ident')

# shake：本地没人用的分类 —— 即使偶尔没清理也不影响 rain 演示数据
DEFAULT = Cfg(cat='shake', plural='shakes', name='E2E回归',
              prize='E2E奖品', ident='e2e-guest-0001')


# ---------------------------------------------------------------- 用例

def case_crud(api, cfg):
    print('[1/7] 后台轮次 CRUD')
    rows = api.data('GET', '/m/activity/winning/%s' % cfg.plural)
    check(isinstance(rows, list), 'GET 轮次列表 data 是数组（GridList 要求）')

    created = api.data('POST', '/m/activity/winning/%s' % cfg.plural, json={
        'name': cfg.name, 'display': '1', 'duration': 0, 'odds': 1,
        'maxDrawCount': 1, 'repeatDraw': '2', 'showNameOnScreen': '1',
        'patternCode': 'rain_zhongq', 'extraData': {'speed': '1'},
        'winningPrizeList': [{'type': 'other', 'prizeName': cfg.prize,
                              'image': '', 'num': 3,
                              'amount': 8.88,
                              'distributionMethod': 'transfer_normal'}],
    })
    rid = created['id']
    check(rid > 0, 'POST 新建轮次 id=%s' % rid)
    check(created['display'] == '1', '新建轮次 display=1（大屏默认选中）')
    prize = (created.get('winningPrizeList') or [{}])[0]
    check(str(prize.get('tradeNo', '')).startswith('O'),
          '奖品自动分配 O 号 tradeNo=%s' % prize.get('tradeNo'))
    check(prize.get('lastNum') == 3, '奖品余量 lastNum=num=3')
    check(float(prize.get('amount') or 0) == 8.88
          and prize.get('distributionMethod') == 'transfer_normal',
          '奖品扩展字段（amount/distributionMethod）保存并回读', str(prize))

    one = api.data('GET', '/m/activity/winning/%s/%s' % (cfg.plural, rid))
    check(one['id'] == rid and one['status'] == 'w',
          'GET 单轮次可用且初始状态 w')

    upd = api.data('PUT', '/m/activity/winning/%s' % cfg.plural, json={
        'id': rid, 'name': cfg.name + '\u00b7\u6539', 'display': '1',
        'duration': 0, 'odds': 1, 'maxDrawCount': 1,
        'winningPrizeList': [{'tradeNo': prize['tradeNo'], 'type': 'other',
                              'prizeName': cfg.prize, 'num': 3}],
    })
    check(upd['name'].endswith('\u00b7\u6539'), 'PUT 带 id 保存生效')
    p2 = (upd.get('winningPrizeList') or [{}])[0]
    check(p2.get('lastNum') == 3, '保存奖品按 tradeNo 匹配、余量不丢')
    check(float(p2.get('amount') or 0) == 8.88,
          '轻量保存（PUT 未带扩展字段）不丢红包金额', str(p2))

    dummy = api.data('POST', '/m/activity/winning/%s' % cfg.plural,
                     json={'name': cfg.name + '\u00b7\u6392\u5e8f'})
    api.data('POST', '/m/activity/winning/%s/sort' % cfg.plural,
             json=[{'id': dummy['id']}, {'id': rid}])
    api.data('PUT', '/m/activity/winning/%s/status' % cfg.plural,
             json={'id': dummy['id'], 'isPaused': '1'})
    api.data('DELETE', '/m/activity/winning/%s' % cfg.plural, json=dummy)
    left = [r['id'] for r in api.data('GET', '/m/activity/winning/%s' % cfg.plural)]
    check(dummy['id'] not in left and rid in left,
          'sort / status(暂停) / DELETE(body=行) 全部生效')

    prizes = api.data('GET', '/m/activity/winning/%s/prize' % cfg.plural)
    check(isinstance(prizes, list), '奖品暂存 GET 是数组')
    return rid


def case_screen(api, base, rid, cfg):
    print('[2/7] 大屏 WS 协议')
    wsb = base.replace('http://', 'ws://').replace('https://', 'wss://')
    screen = WS(wsb + '/ws/screen/communication', 'screen')
    screen.expect('guest.signin.list', timeout=8, note='(初始化握手)')

    screen.send('frame.%s.list' % cfg.cat, {})
    lst = screen.expect('frame.%s.list' % cfg.cat)
    data = lst['result']['data']
    check(isinstance(data, list), 'frame.<cat>.list 回数组')
    check(any(r.get('id') == rid for r in data), '列表里能查到刚建的轮次')

    screen.send('frame.%s.display' % cfg.cat, {'id': rid, 'display': '1'})
    disp = screen.expect('frame.%s.display' % cfg.cat)
    check((disp['result']['data'] or {}).get('id') == rid,
          'frame.<cat>.display 回轮次对象本身')

    screen.send('frame.%s.entry.list' % cfg.cat, {})
    entry = screen.expect('frame.%s.entry.list' % cfg.cat)
    check(isinstance(entry['result']['data'], list), '参与名单 entry.list 回数组')
    return screen, wsb


def round_data(data):
    """status 帧 data 里的「轮次对象」——两种合法形状：
    winning 族 = 裸对象（data.status）；lottery 族 = 信封（data[dataKey.hudong].status，
    2026-12-05 VAL-2 真浏览器实测；见 ws_extra「lottery 族信封」区块）。
    """
    if not isinstance(data, dict):
        return {}
    if 'status' in data:
        return data
    for v in data.values():
        if isinstance(v, dict) and 'status' in v:
            return v
    return {}


def case_join(screen, wsb, rid, cfg):
    print('[3/7] 大屏点开始 -> 嘉宾进池')
    screen.send('frame.%s.status' % cfg.cat, {'id': rid, 'status': 'i'})
    st = screen.expect('frame.%s.status' % cfg.cat,
                       lambda f: round_data(f['result']['data']).get('status') == 'i')
    d = round_data(st['result']['data'])
    check(d.get('id') == rid, '开始广播 status 帧是轮次对象（裸/信封均可）且 status=i')

    guest = WS(wsb + '/ws/winning?hudongCode=%s&token=rebuildlocaltoken0001' % cfg.cat,
               'guest')
    turn = guest.expect('turn')
    check((turn['result']['data'] or {}).get('id') == rid,
          '嘉宾连上即收到 turn（当前轮次）')
    check((turn['result']['data'] or {}).get('status') == 'i', 'turn 里轮次已在进行中')

    # 客户端真实行为：enter 的 payload 被 JSON.stringify 后再作为 data 发送（二次编码）
    guest.send('winning.join.enter',
               json.dumps({'router': 'winning.join.enter'}, ensure_ascii=False))
    je = screen.expect('frame.%s.join.enter' % cfg.cat)
    jd = je['result']['data']
    check(isinstance(jd, list) and jd and jd[0].get('guestId'),
          '进池广播 frame.<cat>.join.enter 带 guestId=%s'
          % ((jd or [{}])[0].get('guestId'),))
    return guest


def case_draw(screen, guest, cfg):
    print('[4/7] 嘉宾抽奖 -> 中奖推送 -> 次数上限')
    guest.send('prepare.join', {'_identity': cfg.ident})
    pr = guest.expect('prepare.join.result')
    check(pr['result']['status'] == '100', 'prepare.join.result 业务码 100')
    tk = (pr['result']['data'] or [{}])[0]
    check(str(tk.get('tradeNo', '')).startswith('O'), '预排号票据是 O 号')

    guest.send('join', {'_identity': cfg.ident})
    res = guest.expect('join.result')
    check(res['result']['status'] == '100', '第一次抽奖 status=100 中奖',
          res['result'].get('message'))
    rec = res['result']['data'] or {}
    trade_no = rec.get('tradeNo') or ''
    check(trade_no.startswith('T'), '中奖记录是 T 号 tradeNo=%s' % trade_no)
    check(rec.get('prizeName') == cfg.prize, '中奖记录带奖品名')

    sj = screen.expect('frame.%s.join' % cfg.cat)
    check((sj['result']['data'] or {}).get('tradeNo') == trade_no,
          '大屏实时收到 frame.<cat>.join')
    wr = guest.expect('winning.record')
    check(((wr['result']['data'] or [{}])[0]).get('tradeNo') == trade_no,
          '嘉宾收到 winning.record 推送')

    guest.send('join', {'_identity': cfg.ident})
    res2 = guest.expect('join.result')
    check(res2['result']['status'] == '105', '第二次抽奖 status=105 超最大次数')
    return trade_no


def case_records(api, trade_no, cfg):
    print('[5/7] 后台中奖名单与核销')
    page = api.data('GET', '/m/activity/guest/winning/records'
                           '?hudongCode=%s&no=1&size=10' % cfg.cat)
    check(page.get('totalElements') >= 1, '中奖名单 totalElements>=1')
    row = [r for r in (page.get('dataList') or []) if r.get('tradeNo') == trade_no]
    check(row and row[0].get('status') == '0', '名单里能查到该记录且未核销')

    cnt = api.data('GET', '/m/activity/guest/winning/records/count')
    check(cnt.get('winningCount') >= 1, '中奖统计 winningCount>=1')

    # 嘉宾端「我的奖品」自助核销：页面领取按钮 POST verifier/verify/self
    # {tradeNo}，必须携带当前嘉宾身份 cookie，服务端拒绝替其他嘉宾核销。
    api.s.cookies.set('sessionhd_identify', 'not-the-winner',
                      domain=urlsplit(api.base).hostname, path='/')
    resp = api.call('POST', '/verifier/verify/self', json={'tradeNo': trade_no})
    check((resp.get('data') or {}).get('status') == 'fail',
          '其他嘉宾不能自助核销此记录')
    still_pending = api.data(
        'GET', '/m/activity/guest/winning/records?tradeNo=%s' % trade_no)
    check((still_pending.get('dataList') or [{}])[0].get('status') == '0',
          '身份不匹配的核销不改变中奖记录')

    api.s.cookies.set('sessionhd_identify', cfg.ident,
                      domain=urlsplit(api.base).hostname, path='/')
    resp = api.call('POST', '/verifier/verify/self', json={'tradeNo': trade_no})
    check(resp.get('status') == 'ok'
          and (resp.get('data') or {}).get('status') == 'ok',
          '嘉宾自助核销 verify/self 返回 data.status=ok')
    after = api.data('GET', '/m/activity/guest/winning/records?tradeNo=%s'
                            % trade_no)
    check((after.get('dataList') or [{}])[0].get('status') == '1',
          '自助核销后记录 status=1')

    resp = api.call('POST', '/m/activity/guest/winning/records/got',
                    json={'tradeNo': trade_no})
    check(resp.get('status') == 'ok', '核销接口 records/got 返回 ok')
    after = api.data('GET', '/m/activity/guest/winning/records?tradeNo=%s' % trade_no)
    check((after.get('dataList') or [{}])[0].get('status') == '1',
          '核销后记录 status=1')

    resp = api.call('POST', '/m/activity/guest/winning/records/whitelist',
                    json={'tradeNo': trade_no, 'whiteList': '1'})
    check(resp.get('status') == 'ok', '白名单开关返回 ok')


def case_over(screen, guest, rid, cfg):
    print('[6/7] 结束轮次 -> 大屏弹奖 + 嘉宾收 over')
    screen.send('frame.%s.status' % cfg.cat, {'id': rid, 'status': 'o'})
    recs = screen.expect('frame.%s.record' % cfg.cat,
                         lambda f: isinstance(f['result']['data'], list)
                         and len(f['result']['data']) >= 1)
    check(len(recs['result']['data']) == 1, '结束广播 frame.<cat>.record 是 1 条中奖数组')
    screen.expect('frame.%s.status' % cfg.cat,
                  lambda f: round_data(f['result']['data']).get('status') == 'o')
    ok('结束广播 status=o')
    over = guest.expect('over')
    check((over['result']['data'] or {}).get('status') == 'o', '嘉宾收到 over')

    screen.send('frame.%s.record' % cfg.cat, {'hudongId': rid})
    rr = screen.expect('frame.%s.record' % cfg.cat)
    check(len(rr['result']['data']) == 1, 'frame.<cat>.record{hudongId} 回中奖数组')

    guest.send('join', {'_identity': cfg.ident})
    res3 = guest.expect('join.result')
    check(res3['result']['status'] == '103', '结束后抽奖 status=103')


def case_delete_cascade(api, rid, cfg):
    print('[6.5/7] 删除轮次 -> 中奖记录级联清理')
    api.data('DELETE', '/m/activity/winning/%s' % cfg.plural, json={'id': rid})
    page = api.data('GET', '/m/activity/guest/winning/records?hudongCode=%s' % cfg.cat)
    check(page.get('totalElements') == 0,
          '删除轮次后该分类中奖记录被级联清空（无孤儿记录）')
    left = api.data('GET', '/m/activity/winning/%s' % cfg.plural)
    check(rid not in [r.get('id') for r in left], '轮次本身已删除')


def case_lottery_settle(api, wsb, screen, cfg):
    print('[6.6/7] lottery 族大屏统一开奖（settle_lottery）')
    cat, base = 'danmaku', '/m/activity/lottery/danmakus'
    created = api.data('POST', base, json={
        'name': cfg.name + '\u00b7\u7ed3\u7b97', 'display': '1',
        'duration': 0, 'odds': 1,
        'maxDrawCount': 1, 'num': 2,
        'winningPrizeList': [{'type': 'other', 'prizeName': '\u7ed3\u7b97\u5956',
                              'image': '', 'num': 2}]})
    rid = created['id']
    screen.send('frame.%s.prize' % cat, {})
    pz = screen.expect('frame.%s.prize' % cat)
    check(isinstance(pz['result']['data'], list)
          and len(pz['result']['data']) == 1,
          'frame.<cat>.prize 回轮次奖品（不再恒空）',
          str(pz['result']['data']))
    screen.send('frame.%s.status' % cat, {'id': rid, 'status': 'i'})
    screen.expect('frame.%s.status' % cat,
                  lambda f: round_data(f['result']['data']).get('status') == 'i')

    guests = []
    for ident in ('settle-g1', 'settle-g2'):
        g = WS(wsb + '/ws/winning?hudongCode=%s' % cat, ident)
        g.expect('turn')
        g.send('prepare.join', {'_identity': ident})
        g.expect('prepare.join.result')
        guests.append(g)

    # leave 只查不建：不存在的身份发 leave 不得反向进池
    ghost = WS(wsb + '/ws/winning?hudongCode=%s' % cat, 'ghost')
    ghost.expect('turn')
    ghost.send('winning.join.leave', {'_identity': 'ghost-leave'})
    time.sleep(0.2)
    ghost.close()
    screen.send('frame.%s.entry.list' % cat, {})
    ent = screen.expect('frame.%s.entry.list' % cat)
    idents = [e.get('identify') for e in (ent['result']['data'] or [])]
    check('ghost-leave' not in idents,
          'leave 不存在的身份不会进池（只查不建）', str(idents))

    # 大屏点结束 -> 服务端 settle_lottery 从参与池一次性抽出 num 名
    screen.send('frame.%s.status' % cat, {'id': rid, 'status': 'o'})
    over = screen.expect(
        'frame.%s.status' % cat,
        lambda f: round_data(
            (f['result']['data'] or {}).get('luckydraw', {})
            if isinstance(f['result']['data'], dict) else {}).get('status') == 'o')
    data = over['result']['data']
    rows = data.get('guestWinningRecordList') or []
    check(len(rows) == 2, 'settle 抽满 2 人（num=2、库存充足）', str(len(rows)))
    check(all(r.get('prizeName') == '\u7ed3\u7b97\u5956' for r in rows),
          '结算记录带奖品名')
    ok('结束仅通过 lottery status 信封广播记录')
    got = 0
    for g in guests:
        try:
            wr = g.expect('winning.record', timeout=3)
            if wr['result']['data']:
                got += 1
        except AssertionError:
            pass
        finally:
            g.close()
    check(got == 2, '两位中奖嘉宾各自收到 winning.record（不串号）', str(got))

    # 清理：删除轮次级联清记录
    api.data('DELETE', base, json={'id': rid})
    left = api.data('GET', base)
    check(rid not in [r.get('id') for r in left], '结算轮次已清理')


def case_repeat_draw(api, wsb, screen, cfg):
    print('[6.7/7] repeatDraw 跨轮次去重')
    base = '/m/activity/winning/%s' % cfg.plural
    ident = 'repeat-g1'

    def make_round(tag, repeat):
        return api.data('POST', base, json={
            'name': cfg.name + tag, 'display': '1', 'duration': 0, 'odds': 1,
            'maxDrawCount': 1, 'repeatDraw': repeat,
            'winningPrizeList': [{'type': 'other', 'prizeName': cfg.prize,
                                  'image': '', 'num': 3}]})

    def start(rid):
        screen.send('frame.%s.status' % cfg.cat, {'id': rid, 'status': 'i'})
        screen.expect('frame.%s.status' % cfg.cat,
                      lambda f: (f['result']['data'] or {}).get('id') == rid
                      and (f['result']['data'] or {}).get('status') == 'i')

    def draw_once(rid, code, note):
        g = WS(wsb + '/ws/winning?hudongCode=%s' % cfg.cat, 'repeat-ws')
        turn = g.expect('turn')
        check((turn['result']['data'] or {}).get('id') == rid,
              '%s：turn 已指向当前轮次' % note)
        g.send('prepare.join', {'_identity': ident})
        g.expect('prepare.join.result')
        g.send('join', {'_identity': ident})
        res = g.expect('join.result')
        g.close()
        check(res['result']['status'] == code,
              '%s：join.result status=%s' % (note, code),
              res['result'].get('message'))

    rounds = []
    r1 = make_round('\u00b7\u91cd\u590d1', '0')
    rounds.append(r1)
    start(r1['id'])
    draw_once(r1['id'], '100', 'repeatDraw=0 首轮可中奖')

    r2 = make_round('\u00b7\u91cd\u590d2', '0')
    rounds.append(r2)
    start(r2['id'])
    draw_once(r2['id'], '105', 'repeatDraw=0 第二轮不再中奖')

    r3 = make_round('\u00b7\u72ec\u7acb', '2')
    rounds.append(r3)
    start(r3['id'])
    draw_once(r3['id'], '100', 'repeatDraw=2 独立轮次仍可中奖')

    for r in rounds:
        api.data('DELETE', base, json={'id': r['id']})
    ok('repeatDraw 用例轮次已清理')


def case_timer_restart(api, screen, cfg):
    print('[6.8/7] 重复开始不叠加计时器')
    base = '/m/activity/winning/%s' % cfg.plural
    created = api.data('POST', base, json={
        'name': cfg.name + '\u00b7\u8ba1\u65f6', 'display': '1', 'duration': 2,
        'odds': 1, 'maxDrawCount': 1, 'repeatDraw': '2',
        'winningPrizeList': [{'type': 'other', 'prizeName': cfg.prize,
                              'image': '', 'num': 1}]})
    rid = created['id']

    def start():
        screen.send('frame.%s.status' % cfg.cat, {'id': rid, 'status': 'i'})
        screen.expect('frame.%s.status' % cfg.cat,
                      lambda f: (f['result']['data'] or {}).get('id') == rid
                      and (f['result']['data'] or {}).get('status') == 'i')

    start()
    time.sleep(1.2)
    start()  # 重新开始：应取消旧 Timer，按新 startTime 重新计时
    time.sleep(1.2)
    mid = api.data('GET', '%s/%s' % (base, rid)).get('status')
    check(mid == 'i', '重启后旧计时器不再提前结束轮次（仍为 i）', mid)

    end = time.time() + 3
    st = 'i'
    while time.time() < end:
        st = api.data('GET', '%s/%s' % (base, rid)).get('status')
        if st == 'o':
            break
        time.sleep(0.2)
    check(st == 'o', '新计时器到期后轮次自动结束（o）', st)
    api.data('DELETE', base, json={'id': rid})
    ok('计时器用例轮次已清理')


def case_reset(api, cfg):
    print('[7/7] 重置')
    api.data('PUT', '/m/activity/winning/%s/reset' % cfg.plural, json={})
    page = api.data('GET', '/m/activity/guest/winning/records?hudongCode=%s' % cfg.cat)
    check(page.get('totalElements') == 0, 'reset 清空该分类中奖记录')
    left = api.data('GET', '/m/activity/winning/%s' % cfg.plural)
    check(all(r.get('status') == 'w' for r in left), 'reset 后轮次回到未开始')
    check(all((p.get('lastNum') == p.get('num'))
              for r in left for p in (r.get('winningPrizeList') or [])),
          'reset 后奖品余量恢复')


# ---------------------------------------------------------------- 清理

def cleanup(api, cfg):
    try:
        api.call('PUT', '/m/activity/winning/%s/reset' % cfg.plural, json={})
        for r in (api.call('GET', '/m/activity/winning/%s' % cfg.plural).get('data') or []):
            if str(r.get('name', '')).startswith(cfg.name):
                api.call('DELETE', '/m/activity/winning/%s' % cfg.plural, json=r)
    except Exception:
        pass


def run_all(api, base, cfg=DEFAULT):
    """跑一遍完整闭环用例。异常原样抛出，由调用方统一收集/报告。"""
    rid = case_crud(api, cfg)
    screen = guest = None
    try:
        screen, wsb = case_screen(api, base, rid, cfg)
        guest = case_join(screen, wsb, rid, cfg)
        trade_no = case_draw(screen, guest, cfg)
        case_records(api, trade_no, cfg)
        case_over(screen, guest, rid, cfg)
        case_delete_cascade(api, rid, cfg)
        case_lottery_settle(api, wsb, screen, cfg)
        case_repeat_draw(api, wsb, screen, cfg)
        case_timer_restart(api, screen, cfg)
        case_reset(api, cfg)
    finally:
        if guest:
            guest.close()
        if screen:
            screen.close()


# ---------------------------------------------------------------- 用例

def run_case(api, base, cat, admin_base, label, num, prize_defs):
    """一种抽奖玩法的完整闭环。prize_defs=[{prizeName,num}]。"""
    print('\n[%s] 后台配置' % label)
    stock = sum(int(p['num']) for p in prize_defs)
    created = api.data('POST', admin_base, json={
        'name': 'E2E-%s' % label, 'display': '1', 'duration': 0,
        'num': num, 'patternCode': '%s_default' % cat,
        'winningPrizeList': [
            {'prizeName': p['prizeName'], 'type': 'other',
             'image': '', 'num': p['num']} for p in prize_defs],
    })
    rid = created['id']
    check(rid > 0, 'POST 轮次 id=%s' % rid)
    prize_rows = created.get('winningPrizeList') or []
    check(len(prize_rows) == len(prize_defs),
          '奖品落库 %d 条' % len(prize_rows))
    for row, want in zip(prize_rows, prize_defs):
        check(row.get('prizeName') == want['prizeName']
              and int(row.get('lastNum') or 0) == int(want['num']),
              '奖品「%s」lastNum=%s' % (row.get('prizeName'), row.get('lastNum')))
    rows = api.data('GET', admin_base)
    check(isinstance(rows, list) and any(r.get('id') == rid for r in rows),
          '列表回数组且含新轮次')

    print('[%s] 大屏 WS 协议' % label)
    wsb = base.replace('http://', 'ws://')
    screen = WS(wsb + '/ws/screen/communication', 'screen')
    screen.expect('guest.signin.list', timeout=8, note='(初始化握手)')
    screen.send('frame.%s.list' % cat, {})
    lst = screen.expect('frame.%s.list' % cat)
    got_list = lst['result']['data']
    check(isinstance(got_list, list) and any(r.get('id') == rid for r in got_list),
          'frame.<cat>.list 回数组且含轮次')
    screen.send('frame.%s.display' % cat, {'id': rid, 'display': '1'})
    disp = screen.expect('frame.%s.display' % cat)
    check((disp['result']['data'] or {}).get('id') == rid,
          'frame.<cat>.display 回轮次对象')

    print('[%s] 嘉宾进池（3 人）' % label)
    guests = []
    try:
        for i in range(3):
            ident = 'e2e-%s-%d' % (cat, i + 1)
            g = WS(wsb + '/ws/winning?hudongCode=%s&token=rebuildlocaltoken0001'
                   % cat, ident)
            turn = g.expect('turn')
            check((turn['result']['data'] or {}).get('id') == rid,
                  '%s 连上收到 turn(id=%s)' % (ident, rid))
            # 客户端 on turn 会自动发 prepare.join 带 _identity（先于 enter）
            g.send('prepare.join', {'_identity': ident})
            g.expect('prepare.join.result')
            g.send('winning.join.enter',
                   json.dumps({'router': 'winning.join.enter'},
                              ensure_ascii=False))
            guests.append(g)
        for _ in range(3):
            je = screen.expect('frame.%s.join.enter' % cat)
            jd = je['result']['data']
            check(isinstance(jd, list) and jd and jd[0].get('guestId'),
                  '进池广播带 guestId=%s' % ((jd or [{}])[0].get('guestId'),))

        print('[%s] 大屏开始 -> 嘉宾 begin' % label)
        screen.send('frame.%s.status' % cat, {'id': rid, 'status': 'i'})
        st = screen.expect('frame.%s.status' % cat,
                           lambda f: round_data(f['result']['data']).get('status') == 'i')
        check(round_data(st['result']['data']).get('id') == rid,
              '开始广播 status=i 且是轮次对象（裸/信封均可）')
        for g in guests:
            b = g.expect('begin')
            check((b['result']['data'] or {}).get('id') == rid,
                  '%s 收到 begin' % g.name)

        print('[%s] 大屏结束 -> 服务端开奖' % label)
        screen.send('frame.%s.status' % cat, {'id': rid, 'status': 'o'})
        record_key = {'single': 'guestWinningRecordList',
                      'listdraw': 'listdrawRecordList'}.get(cat)
        if record_key:
            over_frame = screen.expect(
                'frame.%s.status' % cat,
                lambda f: round_data(f['result']['data']).get('status') == 'o')
            winners = (over_frame['result']['data'] or {}).get(record_key) or []
        else:
            recs = screen.expect('frame.%s.record' % cat,
                                 lambda f: isinstance(f['result']['data'], list))
            winners = recs['result']['data']
            screen.expect('frame.%s.status' % cat,
                          lambda f: round_data(f['result']['data']).get('status') == 'o')
        expect_n = min(num or stock, stock, len(guests))
        check(len(winners) == expect_n,
              '中奖名单 %d 人（num=%s, 库存=%d, 池=%d）'
              % (len(winners), num, stock, len(guests)))
        ok('结束广播 status=o')

        win_idents = {r.get('identify') for r in winners}
        for g in guests:
            over = g.expect('over')
            check((over['result']['data'] or {}).get('status') == 'o',
                  '%s 收到 over' % g.name)
            w = g.got('winning.record', timeout=2.5)
            if g.name in win_idents:
                data = (w or {}).get('result', {}).get('data') or []
                check(len(data) == 1 and data[0].get('identify') == g.name,
                      '%s 收到个人 winning.record（%s）'
                      % (g.name, data[0].get('prizeName') if data else '?'))
            else:
                check(w is None, '%s 未中奖、不应收到 winning.record' % g.name)

        print('[%s] 数据一致性' % label)
        page = api.data('GET', '/m/activity/guest/winning/records'
                               '?hudongCode=%s&no=1&size=20' % cat)
        check(page.get('totalElements') == len(winners),
              '后台中奖名单 totalElements=%s' % page.get('totalElements'))
        for r in page.get('dataList') or []:
            check(str(r.get('tradeNo', '')).startswith('T')
                  and r.get('status') == '0',
                  '记录 tradeNo=%s 未核销' % r.get('tradeNo'))
        rows = api.data('GET', admin_base)
        rd = [r for r in rows if r.get('id') == rid][0]
        left = sum(int(p.get('lastNum') or 0)
                   for p in (rd.get('winningPrizeList') or []))
        check(left == stock - len(winners),
              '奖品库存扣减：剩 %d = %d - %d' % (left, stock, len(winners)))

        wname = winners[0].get('identify') if winners else ''
        mine = api.data('GET',
                        '/weixin/guest/winning/record?identify=%s' % wname)
        check(isinstance(mine, list) and len(mine) == 1,
              '嘉宾端「我的奖品」按 identify 回数组（%d 条）' % len(mine or []))
        loser = [g.name for g in guests if g.name not in win_idents][0]
        none = api.data('GET',
                        '/weixin/guest/winning/record?identify=%s' % loser)
        check(none == [], '未中奖嘉宾「我的奖品」为空数组')
        all_rec = api.data('GET', '/weixin/guest/winning/record')
        check(all_rec == [], '无身份上下文时「我的奖品」不泄露他人记录')
        dbg = api.data('GET', '/m/_debug/ws')
        check((dbg.get('rounds') or {}).get(cat) == 'o',
              '_debug/ws 轮次状态 o')
        check(int((dbg.get('records') or {}).get('winningCount') or 0)
              >= len(winners), '_debug/ws 记录计数正确')

        if cat == 'listdraw':
            rec_page = api.data(
                'GET', '/m/activity/lottery/listdraw/text/records?no=1&size=20')
            check(rec_page.get('totalElements') >= len(winners),
                  '名单抽奖记录页回显 %s 条' % rec_page.get('totalElements'))

        print('[%s] 幂等 + 重置' % label)
        screen.send('frame.%s.status' % cat, {'id': rid, 'status': 'o'})
        time.sleep(1.5)
        page2 = api.data('GET', '/m/activity/guest/winning/records'
                                '?hudongCode=%s&no=1&size=20' % cat)
        check(page2.get('totalElements') == len(winners),
              '重复结束不再新增记录（仍 %d 条）' % len(winners))

        api.data('PUT', admin_base + '/reset', json={})
        rows = api.data('GET', admin_base)
        rd = [r for r in rows if r.get('id') == rid][0]
        check(rd.get('status') == 'w', 'reset 后轮次回 w')
        left = sum(int(p.get('lastNum') or 0)
                   for p in (rd.get('winningPrizeList') or []))
        check(left == stock, 'reset 后奖品余量恢复 %d' % left)
        page3 = api.data('GET', '/m/activity/guest/winning/records'
                                '?hudongCode=%s&no=1&size=20' % cat)
        check(page3.get('totalElements') == 0, 'reset 后中奖记录清空')

        api.data('DELETE', admin_base, json=rd)
        ok('清理轮次 id=%s' % rid)
    finally:
        for g in guests:
            g.close()
        screen.close()
