#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run server-side draw, result, inventory, and WS checks for all 23 rounds."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import sys
import time
import uuid

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from capability.lottery_harness import (  # noqa: E402
    Api, WS, check, pick_port, spawn_server, tail_log, wait_http,
)
from capability.winning_harness import (  # noqa: E402
    draw_once, round_payload, seed_participants,
)

WINNING = (
    ('rain', '/m/activity/winning/rains'),
    ('dice', '/m/activity/winning/dices'),
    ('scratch', '/m/activity/winning/scratchs'),
    ('voice', '/m/activity/winning/voices'),
    ('hunter', '/m/activity/winning/hunters'),
    ('scan', '/m/activity/winning/scans'),
    ('firework', '/m/activity/winning/fireworks'),
    ('shake', '/m/activity/winning/shakes'),
)

LOTTERY = (
    ('lamp', '/m/activity/lottery/lamps', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('avatar', '/m/activity/lottery/avatars', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('name', '/m/activity/lottery/names', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('tiger', '/m/activity/lottery/tigers', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('listdraw', '/m/activity/lottery/listdraw/texts', 'listdraw',
     'rosterIdList', 'listdrawRecordList'),
    ('seatdraw', '/m/activity/lottery/listdraw/seats', 'listdraw',
     'rosterIdList', 'listdrawRecordList'),
    ('danmaku', '/m/activity/lottery/danmakus', 'luckydraw', 'messageIdList',
     'guestWinningRecordList'),
    ('tornado', '/m/activity/lottery/tornados', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('three', '/m/activity/lottery/threes', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('single', '/m/activity/lottery/singles', 'luckydraw', 'guestIdList',
     'guestWinningRecordList'),
    ('photodraw', '/m/activity/lottery/photodraws', 'photodraw',
     'photodrawDetailIdList', 'guestWinningRecordList'),
    ('blessdraw', '/m/activity/lottery/blessdraws', 'luckydraw',
     'guestIdList', 'guestWinningRecordList'),
    ('lotdraw', '/m/activity/lottery/lotdraws', None, None, None),
    ('welfare', '/m/activity/lottery/welfares', None, None, None),
    ('ticketdraw', '/m/activity/lottery/ticketdraws', 'ticketdraw',
     'ticketIdList', 'guestWinningRecordList'),
)


def _frame_data(frame):
    return (frame.get('result') or {}).get('data')


# 三端对账证据（i 预抽集合 / 落库集合 / o 结果集合），跑完落 JSON。
EVIDENCE = []


def _gids(rows):
    """把 [{guestId|id}] / [id] 归一成字符串集合（DB 与帧的 id 类型可能不同）。"""
    out = set()
    for x in rows or []:
        g = x.get('guestId') if isinstance(x, dict) else x
        if g is None and isinstance(x, dict):
            g = x.get('id')
        if g not in (None, ''):
            out.add(str(g))
    return out


def judge_sets(i_ids, db_ids, o_ids, need_i=True):
    """纯函数：三端 id 集合对账判定。

    真实契约（2026-12-11 实测校正）：
      · i 帧 idList 是**候选池**（页面起动画的候选集），不是中奖集；
      · 落库记录 == o 帧记录（中奖集必须逐一对上）；
      · 中奖集 ⊆ 候选池（不得抽出池外的人），且候选池 ≥ 中奖集。
    need_i=False（结果型玩法：i 帧无 idList）只判「落库 == o」。
    --selftest 用构造用例证明该红时必红，真跑与负例共用同一实现。
    """
    if need_i:
        ok = db_ids == o_ids and db_ids <= i_ids and len(i_ids) >= len(db_ids)
    else:
        ok = db_ids == o_ids
    detail = 'i=%s db=%d o=%d' % (
        'n/a' if i_ids is None else len(i_ids), len(db_ids), len(o_ids))
    if not ok:
        if i_ids is not None:
            detail += ' db-o=%s o-db=%s not-in-i=%s' % (
                sorted(db_ids - o_ids)[:3], sorted(o_ids - db_ids)[:3],
                sorted(db_ids - i_ids)[:3])
        else:
            detail += ' db-o=%s o-db=%s' % (
                sorted(db_ids - o_ids)[:3], sorted(o_ids - db_ids)[:3])
    return ok, detail


def _selftest():
    """判定纯函数的 7 组构造用例：候选池超集合法、抽到池外必红。"""
    cases = [
        # 候选池 3、中奖 2（= 真实 luckydraw 形态）→ 过
        ('pool-3-win-2', {'1', '2', '3'}, {'1', '2'}, {'1', '2'}, True, True),
        # 中奖不在候选池 → 必红
        ('winner-outside', {'1', '2'}, {'1', '2', '9'}, {'1', '2'}, True, False),
        # 落库与 o 不一致 → 必红
        ('db-o-diff', {'1', '2', '3'}, {'1', '2'}, {'1'}, True, False),
        # o 多出落库没有的记录 → 必红
        ('o-extra', {'1', '2', '3'}, {'1'}, {'1', '2'}, True, False),
        # 结果型玩法：落库 == o
        ('equal-bare', None, {'5'}, {'5'}, False, True),
        ('bare-diff', None, {'5'}, {'6'}, False, False),
        # 候选池恰好等于中奖集也合法
        ('pool-equals-win', {'7', '8'}, {'7', '8'}, {'7', '8'}, True, True),
    ]
    bad = 0
    for name, i, db, o, need_i, want in cases:
        got, det = judge_sets(i, db, o, need_i)
        print('%s %-16s ok=%-5s %s' % (
            'PASS' if got == want else 'FAIL', name, got, det))
        bad += 0 if got == want else 1
    print('SELFTEST：%d/%d' % (len(cases) - bad, len(cases)))
    return 0 if not bad else 1


def _records(api, category, round_id):
    result = api.data(
        'GET',
        '/m/activity/guest/winning/records?hudongCode=%s&hudongId=%s'
        '&no=1&size=20' % (category, round_id),
    )
    return result.get('dataList') or []


def _concurrent_over(base, category, token):
    path = '/m/activity/winning/%s/over' % category
    headers = {'X-Admin-Token': token}

    def click():
        return Api(base, headers).data('POST', path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: click(), range(2)))
    check(len(results) == 2,
          '%s simultaneous host stops both receive a valid response' % category)


def _concurrent_draw(ws_base, category, identify):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _index: draw_once(ws_base, category, identify), range(2)))
    statuses = sorted(str(status) for status, _record in results)
    check(statuses == ['100', '105'],
          '%s concurrent duplicate guest draws yield one winner only' % category,
          repr(statuses))
    return next(record for status, record in results if str(status) == '100')


def _check_admin_auth(base):
    probes = (
        ('GET', '/m/activity/lottery/singles', None),
        ('POST', '/m/activity/lottery/singles', {}),
        ('GET', '/m/activity/guest/winning/records/export', None),
        ('GET', '/m/activity/guest/winning/actions?category=single', None),
        ('POST', '/stage/control', {'scene': 'shake', 'action': 'start'}),
    )
    with httpx.Client(timeout=8) as client:
        for method, path, body in probes:
            response = client.request(method, base + path, json=body)
            check(response.status_code == 401,
                  'unauthenticated %s %s is rejected' % (method, path),
                  'status=%d' % response.status_code)
        response = client.get(
            base + '/m/activity/lottery/singles',
            headers={'X-Admin-Token': 'incorrect-test-token'},
        )
        check(response.status_code == 401,
              'incorrect admin token is rejected',
              'status=%d' % response.status_code)


def _check_admin_views(api, base, category, round_id, record):
    params = {'category': category, 'roundId': str(round_id)}
    response = api.s.get(base + '/m/activity/guest/winning/actions',
                         params=params, headers=api.headers)
    check(response.status_code == 200, '%s action history is authorized' % category,
          'status=%d' % response.status_code)
    actions = response.json().get('actions') if response.status_code == 200 else []
    names = {action.get('action') for action in (actions or [])}
    check({'start', 'stop'} <= names,
          '%s start/stop actions are audited' % category, repr(names))

    response = api.s.get(
        base + '/m/activity/guest/winning/records/export',
        params={'hudongCode': category, 'hudongId': str(round_id)},
        headers=api.headers,
    )
    body = response.text
    check(response.status_code == 200
          and 'text/csv' in response.headers.get('Content-Type', '')
          and record.get('tradeNo') in body,
          '%s admin CSV export contains the winner' % category,
          'status=%d content-type=%r tradeNo=%r body=%r'
          % (response.status_code, response.headers.get('Content-Type'),
             record.get('tradeNo'), body[:160]))


def _check_crud(api, path, category, round_id, payload):
    detail = api.data('GET', '%s/%s' % (path, round_id))
    check(str(detail.get('id')) == str(round_id),
          '%s admin detail read returns created round' % category)
    updated = dict(payload)
    updated.update({'id': round_id, 'name': 'MATRIX-EDIT-%s' % category})
    saved = api.data('PUT', path, json=updated)
    check(str(saved.get('id')) == str(round_id)
          and saved.get('name') == updated['name'],
          '%s admin update persists round fields' % category,
          repr(saved)[:160])


def _delete_round(api, path, category, round_id):
    api.data('DELETE', path, json={'id': round_id})
    rows = _round_rows(api, path)
    check(not any(str(row.get('id')) == str(round_id) for row in rows),
          '%s admin delete removes round' % category)


def _round_rows(api, path):
    value = api.data('GET', path)
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return value.get('dataList') or value.get('content') or []
    return []


def _make_payload(category, tag):
    body = {
        'name': 'MATRIX-%s-%s' % (category, tag),
        'display': '1',
        'duration': 0,
        'odds': 1,
        'maxDrawCount': 1,
        'repeatDraw': '2',
        'num': 2,
        'winningPrizeList': [{
            'type': 'other',
            'prizeName': 'MATRIX-PRIZE',
            'image': '',
            'num': 2,
        }],
    }
    if category == 'lotdraw':
        # 号签抽奖按「已支付奖品」逐张开抽（ws_extra.lotdraw_draw 过滤 paid）
        body['winningPrizeList'][0].update(
            {'type': 'packet', 'amount': 1.0, 'packetRechargeStatus': 'paid'})
    if category in ('avatar', 'three', 'listdraw'):
        body['patternCode'] = {
            'avatar': 'avatar_concise',
            'three': 'three_default',
            'listdraw': 'listdraw_classics',
        }[category]
    return body


def _check_start_status(screen, category, envelope, id_key):
    frame = screen.expect('frame.%s.status' % category, timeout=8)
    data = _frame_data(frame)
    if envelope:
        nested = data.get(envelope) if isinstance(data, dict) else None
        check(
            isinstance(nested, dict) and nested.get('status') == 'i'
            and isinstance(data.get(id_key), list),
            '%s start frame follows %s envelope' % (category, envelope),
            repr(data)[:180],
        )
    else:
        check(isinstance(data, dict) and data.get('status') == 'i',
              '%s start frame is a bare round object' % category,
              repr(data)[:180])
    return data


def _check_over_status(screen, category, envelope, record_key):
    rows = []
    if not envelope:
        record = screen.expect('frame.%s.record' % category, timeout=5)
        rows = _frame_data(record)
        check(isinstance(rows, list) and len(rows) >= 1,
              '%s bare record frame contains winners' % category,
              repr(rows)[:180])
    frame = screen.expect('frame.%s.status' % category, timeout=8)
    data = _frame_data(frame)
    if envelope:
        nested = data.get(envelope) if isinstance(data, dict) else None
        records = data.get(record_key) if isinstance(data, dict) else None
        check(isinstance(nested, dict) and nested.get('status') == 'o'
              and isinstance(records, list) and len(records) == 2,
              '%s over envelope contains status and two winners' % category,
              repr(data)[:200])
        rows = records or []
    else:
        check(isinstance(data, dict) and data.get('status') == 'o',
              '%s over frame is a bare round object' % category,
              repr(data)[:180])
    return rows


def run_winning(api, base, category, path, tag, token):
    payload = round_payload(category, 'MATRIX-%s-%s' % (category, tag))
    created = api.data('POST', path, json=payload)
    round_id = created.get('id')
    check(round_id, '%s winning round created' % category, repr(created)[:180])
    _check_crud(api, path, category, round_id, payload)
    ws_base = base.replace('http://', 'ws://')
    prefix = 'matrix%s-' % tag
    people = seed_participants(ws_base, category, n=3, prefix=prefix)
    check(len(people) >= 3, '%s has three joined guests' % category,
          repr(people)[:160])

    screen = WS(ws_base + '/ws/screen/communication',
                'matrix-screen-' + category)
    try:
        screen.send('frame.%s.list' % category, {})
        screen.expect('frame.%s.list' % category, timeout=6)
        api.data('POST', '/m/activity/winning/%s/start' % category)
        _check_start_status(screen, category, None, None)

        ident = '%s%s-1' % (prefix, category)
        record = _concurrent_draw(ws_base, category, ident)
        check(isinstance(record, dict) and record.get('identify') == ident,
              '%s server draw returns the joined guest' % category,
              repr(record)[:180])
        again, _ = draw_once(ws_base, category, ident)
        check(str(again) == '105', '%s duplicate draw is rejected' % category,
              str(again))

        _concurrent_over(base, category, token)
        over_rows = _check_over_status(screen, category, None, None)
        records = _records(api, category, round_id)
        check(len(records) == 1 and records[0].get('identify') == ident,
              '%s winning record persisted exactly once' % category,
              repr(records)[:180])
        db_ids, o_ids = _gids(records), _gids(over_rows)
        ok, detail = judge_sets(None, db_ids, o_ids, need_i=False)
        check(ok, '%s three-end id sets equal (db==o)' % category, detail)
        EVIDENCE.append({'category': category, 'kind': 'winning',
                         'db': sorted(db_ids), 'o': sorted(o_ids)})
        _check_admin_views(api, base, category, round_id, records[0])
        rows = _round_rows(api, path)
        saved = next((r for r in rows if str(r.get('id')) == str(round_id)), {})
        prizes = (saved.get('winningPrizeList') or saved.get('hudongPrizeList')
                  or [])
        check(bool(prizes) and int(prizes[0].get('lastNum', -1)) == 1,
              '%s inventory decremented once' % category, repr(prizes)[:180])
        _delete_round(api, path, category, round_id)
    finally:
        screen.close()


def _lotdraw_real_flow(screen, api, path, round_id):
    """号签逐奖品开抽（chunk-0efaafc6 协议）：drawable=0 转动 → =1 停止并揭牌。"""
    screen.send('frame.lotdraw.draw', {'id': round_id, 'drawable': '0'})
    spin = _frame_data(screen.expect('frame.lotdraw.draw', timeout=8)) or {}
    check(((spin.get('lotdraw') or {}).get('drawable')) == '0',
          'lotdraw spin frame is drawable=0', repr(spin)[:160])
    screen.send('frame.lotdraw.draw', {'id': round_id, 'drawable': '1'})
    rows = _frame_data(screen.expect('frame.lotdraw.join', timeout=8)) or []
    check(len(rows) == 2 and all(r.get('guestId') for r in rows),
          'lotdraw settle broadcasts two join rows', repr(rows)[:200])
    stop = _frame_data(screen.expect('frame.lotdraw.draw', timeout=8)) or {}
    prize = stop.get('lotdrawPrize') or {}
    check(bool(prize.get('id')) and str(prize.get('drawed')) == '1',
          'lotdraw stop frame reveals the drawn prize', repr(prize)[:200])
    detail = api.data('GET', '%s/%s' % (path, round_id)) or {}
    plist = detail.get('lotdrawPrizeList') or []
    recs = _records(api, 'lotdraw', round_id)
    # drawed 是大屏装饰字段（_lotdraw_decorate 才加）；后台明细看库存与落库。
    check(bool(plist) and int(plist[0].get('lastNum', -1)) == 0
          and len(recs) == 2,
          'lotdraw prize fully drawn (stock 0, 2 records)',
          'prizes=%r records=%d' % (plist[:1], len(recs)))


def _welfare_real_flow(screen, round_id, start_data):
    """福利翻牌（chunk-598480ad 协议）：未翻先 complete 必须无下行。"""
    cards = (start_data or {}).get('welfarePrizeList') or []
    pid = cards[0].get('id') if cards else None
    check(bool(pid), 'welfare start exposes prize cards', repr(cards)[:160])
    rejected = True
    screen.send('frame.welfare.complete',
                {'id': round_id, 'welfarePrizeId': pid})
    try:
        screen.expect('frame.welfare.complete', timeout=1.5)
        rejected = False
    except AssertionError:
        pass
    check(rejected, 'welfare complete before choose is rejected (no frame)')
    screen.send('frame.welfare.choose',
                {'id': round_id, 'welfarePrizeId': pid})
    ch = _frame_data(screen.expect('frame.welfare.choose', timeout=6)) or {}
    check(str(ch.get('id')) == str(pid),
          'welfare choose opens the card', repr(ch)[:160])
    screen.send('frame.welfare.complete',
                {'id': round_id, 'welfarePrizeId': pid})
    cp = _frame_data(screen.expect('frame.welfare.complete', timeout=6)) or {}
    check(str(cp.get('id')) == str(pid),
          'welfare complete closes the card', repr(cp)[:160])


def run_lottery(api, base, category, path, envelope, id_key, record_key, tag,
                token):
    payload = _make_payload(category, tag)
    created = api.data('POST', path, json=payload)
    round_id = created.get('id')
    check(round_id, '%s lottery round created' % category,
          repr(created)[:180])
    _check_crud(api, path, category, round_id, payload)
    ws_base = base.replace('http://', 'ws://')
    prefix = 'matrix%s-' % tag
    people = seed_participants(ws_base, category, n=3, prefix=prefix)
    check(len(people) >= 3, '%s has three joined guests' % category,
          repr(people)[:160])

    screen = WS(ws_base + '/ws/screen/communication',
                'matrix-screen-' + category)
    try:
        screen.send('frame.%s.list' % category, {})
        screen.expect('frame.%s.list' % category, timeout=6)
        api.data('POST', '/m/activity/winning/%s/start' % category)
        start_data = _check_start_status(screen, category, envelope, id_key)
        if category == 'lotdraw':
            _lotdraw_real_flow(screen, api, path, round_id)
        elif category == 'welfare':
            _welfare_real_flow(screen, round_id, start_data)

        _concurrent_over(base, category, token)
        over_rows = _check_over_status(screen, category, envelope, record_key)
        records = _records(api, category, round_id)
        identities = [r.get('identify') for r in records]
        check(len(records) == 2 and len(set(identities)) == 2,
              '%s awards two distinct guests' % category,
              repr(records)[:200])
        check(all(str(r.get('prizeName')) == 'MATRIX-PRIZE' for r in records),
              '%s results retain the configured prize' % category,
              repr(records)[:180])
        db_ids, o_ids = _gids(records), _gids(over_rows)
        if id_key == 'guestIdList':
            i_ids = _gids((start_data or {}).get(id_key)
                          if isinstance(start_data, dict) else [])
            ok, detail = judge_sets(i_ids, db_ids, o_ids, need_i=True)
            ev_i = sorted(i_ids)
        else:
            # listdraw/ticketdraw/photodraw/danmaku 的 idList 是名单/票/消息 id，
            # 与记录 guestId 不同一 id 空间，只对「落库 == o」。
            ok, detail = judge_sets(None, db_ids, o_ids, need_i=False)
            ev_i = None
        check(ok, '%s three-end id sets equal' % category, detail)
        EVIDENCE.append({'category': category, 'kind': 'lottery',
                         'id_key': id_key, 'i': ev_i,
                         'db': sorted(db_ids), 'o': sorted(o_ids)})
        _check_admin_views(api, base, category, round_id, records[0])

        api.data('POST', '/m/activity/winning/%s/over' % category)
        repeated = _records(api, category, round_id)
        check(len(repeated) == 2, '%s repeated over is idempotent' % category,
              'records=%d' % len(repeated))
        rows = _round_rows(api, path)
        saved = next((r for r in rows if str(r.get('id')) == str(round_id)), {})
        prizes = (saved.get('winningPrizeList') or saved.get('lotdrawPrizeList')
                  or saved.get('welfarePrizeList') or [])
        check(bool(prizes) and int(prizes[0].get('lastNum', -1)) == 0,
              '%s inventory reaches zero without overselling' % category,
              repr(prizes)[:180])
        _delete_round(api, path, category, round_id)
    finally:
        screen.close()


def _stage_control(base, token, scene, action, **extra):
    response = httpx.post(
        base + '/stage/control',
        json={'scene': scene, 'action': action, **extra},
        headers={'X-Admin-Token': token},
        timeout=8,
    )
    check(response.status_code == 200 and response.json().get('ok') is True,
          'stage host %s %s succeeds' % (scene, action),
          'status=%d body=%s' % (response.status_code, response.text[:160]))
    return response.json()


def run_void_redraw_control(api, base, token, tag):
    category = 'shake'
    path = '/m/activity/winning/shakes'
    payload = round_payload(category, 'MATRIX-CONTROL-%s' % tag)
    payload['num'] = 1
    payload['winningPrizeList'][0]['num'] = 1
    created = api.data('POST', path, json=payload)
    round_id = created.get('id')
    check(round_id, 'host-control round created')
    prefix = 'control%s-' % tag
    seed_participants(base.replace('http://', 'ws://'), category,
                      n=3, prefix=prefix)
    screen = WS(base.replace('http://', 'ws://')
                + '/ws/screen/communication', 'matrix-control-screen')
    try:
        screen.send('frame.shake.list', {})
        screen.expect('frame.shake.list', timeout=6)
        _stage_control(base, token, category, 'start')
        _check_start_status(screen, category, None, None)
        first_ident = '%s%s-1' % (prefix, category)
        status, first = draw_once(base.replace('http://', 'ws://'),
                                  category, first_ident)
        check(str(status) == '100' and isinstance(first, dict),
              'first host-control draw creates an unredeemed result',
              repr(first)[:160])
        _stage_control(base, token, category, 'over')
        _check_over_status(screen, category, None, None)

        voided = _stage_control(
            base, token, category, 'void', tradeNo=first.get('tradeNo'),
            reason='matrix redraw test')
        check(str(voided.get('roundId')) == str(round_id),
              'void action reopens the same round')
        all_rows = api.data(
            'GET',
            '/m/activity/guest/winning/records?hudongCode=shake&hudongId=%s'
            '&includeVoided=1&no=1&size=20' % round_id,
        ).get('dataList') or []
        check(len(all_rows) == 1 and all_rows[0].get('isVoided') is True
              and all_rows[0].get('voidReason') == 'matrix redraw test',
              'void record and reason remain auditable', repr(all_rows)[:180])

        second_ident = '%s%s-2' % (prefix, category)
        status, second = draw_once(base.replace('http://', 'ws://'),
                                   category, second_ident)
        check(str(status) == '100' and isinstance(second, dict)
              and second.get('identify') == second_ident,
              'redraw can award a different participant', repr(second)[:160])
        _stage_control(base, token, category, 'over')
        _check_over_status(screen, category, None, None)
        active = _records(api, category, round_id)
        check(len(active) == 1 and active[0].get('identify') == second_ident,
              'active winner query excludes the voided result',
              repr(active)[:160])
        rows = _round_rows(api, path)
        saved = next((r for r in rows if str(r.get('id')) == str(round_id)), {})
        prizes = saved.get('winningPrizeList') or []
        check(bool(prizes) and int(prizes[0].get('lastNum', -1)) == 0,
              'redraw consumes the restored unit exactly once', repr(prizes)[:160])

        response = api.s.get(
            base + '/m/activity/guest/winning/actions',
            params={'category': category, 'roundId': str(round_id)},
            headers=api.headers,
        )
        actions = response.json().get('actions') if response.status_code == 200 else []
        check(any(a.get('action') == 'void_redraw' for a in (actions or [])),
              'void/redraw action is present in host audit history',
              repr(actions)[:180])
        _check_admin_views(api, base, category, round_id, active[0])
        response = api.s.get(
            base + '/m/activity/guest/winning/records/export',
            params={'hudongCode': category, 'hudongId': str(round_id),
                    'includeVoided': '1'},
            headers=api.headers,
        )
        body = response.text
        check(response.status_code == 200 and first.get('tradeNo') in body
              and active[0].get('tradeNo') in body
              and 'matrix redraw test' in body,
              'CSV export can include the voided and replacement winners',
              'status=%d body=%r' % (response.status_code, body[:200]))
    finally:
        screen.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db-path', help='new isolated SQLite path (must not exist)')
    parser.add_argument('--log-path', help='isolated log path (must not exist)')
    parser.add_argument('--port', type=int, default=5400)
    parser.add_argument('--selftest', action='store_true',
                        help='只跑三端集合判定的构造用例（不起服务/不碰库）')
    args = parser.parse_args()
    if args.selftest:
        return _selftest()

    tag = uuid.uuid4().hex[:8]
    db_path = os.path.abspath(args.db_path or
                              '/tmp/sessionhd-lottery-all-%s.db' % tag)
    log_path = os.path.abspath(args.log_path or db_path + '.log')
    port = pick_port(args.port)
    token = secrets.token_urlsafe(24)
    headers = {'X-Admin-Token': token}
    proc = log = None
    failed = []
    try:
        proc, log = spawn_server(port, db_path, log_path, admin_token=token)
        base = 'http://127.0.0.1:%d' % port
        if not wait_http(base, 25):
            raise RuntimeError('独立服务未就绪:\n%s' % tail_log(log_path))
        api = Api(base, headers)
        print('隔离服务：%s；管理 API 已启用测试口令；临时数据保留。'
              % base)
        _check_admin_auth(base)

        for category, path in WINNING:
            print('\n[winning] %s' % category)
            try:
                run_winning(api, base, category, path, tag, token)
            except Exception as exc:
                failed.append((category, str(exc)))
                print('  ✗ %s: %s' % (category, exc))

        for row in LOTTERY:
            category, path, envelope, id_key, record_key = row
            print('\n[lottery] %s' % category)
            try:
                run_lottery(api, base, category, path, envelope, id_key,
                            record_key, tag, token)
            except Exception as exc:
                failed.append((category, str(exc)))
                print('  ✗ %s: %s' % (category, exc))
        try:
            run_void_redraw_control(api, base, token, tag)
        except Exception as exc:
            failed.append(('host-control', str(exc)))
            print('  ✗ host-control: %s' % exc)
    except Exception as exc:
        failed.append(('startup', str(exc)))
        print('✗ %s' % exc)
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        if log:
            log.close()

    print('\n=== 后台/服务端全玩法矩阵：%d/24 ===' % (24 - len(failed)))
    try:
        ev_dir = os.path.join(ROOT, 'output', 'e4')
        os.makedirs(ev_dir, exist_ok=True)
        ev_path = os.path.join(
            ev_dir, 'lottery_sets_%s.json' % time.strftime('%Y%m%d_%H%M%S'))
        with open(ev_path, 'w', encoding='utf-8') as f:
            json.dump({'tag': tag, 'failed': failed, 'evidence': EVIDENCE},
                      f, ensure_ascii=False, indent=1)
        print('三端对账证据:', os.path.relpath(ev_path, ROOT))
    except Exception as exc:
        print('证据写入失败:', exc)
    if failed:
        for category, reason in failed:
            print('  ✗ %s: %s' % (category, reason))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
