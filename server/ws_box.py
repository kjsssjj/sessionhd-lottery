"""ws_box.py — 单例玩法嘉宾通道（/ws/box · /ws/pachinko）。

盲盒（box）/ 幸运100%（lucky）/ 弹珠机（pachinko）是「单例配置」玩法，不走
winning_round 轮次表：嘉宾 join 命中即中奖，中奖记录直接落 winning_record
（category = 玩法名，roundId=0，复用 lottery_state.record_instant_win）。

线协议（client chunk-73594176 / 013829ae 实读）
----------------------------------------------
box/lucky 走 /ws/box?hudongCode=<code>：
    上行  box.get / box.join {numList} / box.prize / box.record / join(lucky)
    下行  box.get（配置）/ box.result（中奖结果）/ box.prize（奖级）/ box.record（记录）
pachinko 走 /ws/pachinko：
    上行  pachinko.get / pachinko.join {tradeNo} / pachinko.join.free {num} /
          pachinko.prize / pachinko.eligibility
    下行  pachinko.get / pachinko.eligibility / pachinko.prize /
          pachinko.join|pachinko.join.free（ready ack）/ pachinko.result（中奖结果）
"""
import json
import random
import uuid

from eventlet.websocket import WebSocketWSGI
from sxhd import crypto

import lottery_state as ls
import ws_extra

_BOX_PATH = '/ws/box'
_PACHINKO_PATH = '/ws/pachinko'
_SINGLE_CODES = ('box', 'lucky')

# 盲盒/弹珠机无真实奖池时的兜底奖品名（原站这些玩法奖品由后台配置，本地无存档）
_BOX_PRIZES = ('一等奖', '二等奖', '三等奖', '幸运奖', '谢谢参与')

_SESSIONS = {}


def app_if_owns(environ):
    path = environ.get('PATH_INFO', '').rstrip('/')
    if path == _PACHINKO_PATH:
        return WebSocketWSGI(lambda ws: _serve_pachinko(ws))
    if path == _BOX_PATH:
        code = _query_arg(environ, 'hudongCode') or 'box'
        if code not in _SINGLE_CODES:
            code = 'box'
        return WebSocketWSGI(lambda ws: _serve_box(ws, code))
    return None


def _query_arg(environ, name):
    from urllib.parse import parse_qs
    qs = parse_qs(environ.get('QUERY_STRING') or '')
    vals = qs.get(name) or []
    return vals[0] if vals else ''


# ---------------------------------------------------------------- 下行

def _L(data):
    try:
        from sxhd.media import localize_media
        return localize_media(data)
    except Exception:
        return data


def _wrap(router, data, status='ok', message=''):
    return json.dumps({'router': router,
                       'result': {'status': status, 'message': message,
                                  'data': _L(data)}},
                      ensure_ascii=False)


def _send(ws, router, data, status='ok', message=''):
    try:
        ws.send(crypto.encrypt_text(_wrap(router, data, status, message)))
    except Exception:
        pass


def _decode(msg):
    data = None
    try:
        data = json.loads(crypto.decrypt_text(msg))
    except Exception:
        try:
            data = json.loads(msg)
        except Exception:
            return None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None
    return data if isinstance(data, dict) else {}


def _payload_of(data):
    p = data.get('data')
    if p is None:
        p = data.get('payload')
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except Exception:
            p = {}
    return p if isinstance(p, dict) else {}


def _config(code):
    """单例玩法配置：优先线上存档，没有就回 hudong_payload 骨架。"""
    cfg = ws_extra.get_reply(code)
    if cfg is None:
        cfg = ws_extra.hudong_payload(code)
    if not cfg.get('id'):
        cfg['id'] = ws_extra._stable_id(code)
    if cfg.get('status') is None:
        cfg['status'] = '1'
    return cfg


def _win(code, identify, num):
    """合成一次中奖：写记录并返回读出口 dict。"""
    prize = random.choice(_BOX_PRIZES)
    return ls.record_instant_win(
        code, identify,
        prize_name=prize,
        content=json.dumps({'num': num, 'prize': prize}, ensure_ascii=False))


def _broadcast_win(code, recs):
    """推大屏记录帧。三家订阅的帧名不同（screen chunk 实读，构建 29944997）：

    - box：onJoin→updateRecordList（`hudongCode+".join"`），开箱动画；
    - lucky / pachinko：只绑 onRecord（`hudongCode+".record"`），没有 onJoin。

    发错帧名时嘉宾侧落库/收结果都正常、大屏却一条不弹（S3 红）。
    """
    router = 'frame.%s.join' % code if code == 'box' else 'frame.%s.record' % code
    ws_extra.broadcast_screens(router, recs)


# ---------------------------------------------------------------- box / lucky

def _serve_box(ws, code):
    sess = {'code': code, 'identify': ''}
    _SESSIONS[ws] = sess
    try:
        while True:
            msg = ws.wait()
            if msg is None:
                break
            if msg == 'heart':
                ws.send('heart')
                continue
            data = _decode(msg)
            router = data.get('router') or ''
            payload = _payload_of(data)
            identify = payload.get('_identity') or payload.get('identity') or ''
            if identify:
                sess['identify'] = str(identify)
            if not sess['identify']:
                sess['identify'] = 'b-' + uuid.uuid4().hex[:12]

            if router == 'box.get' or router == '%s.get' % code:
                _send(ws, 'box.get', _config(code))
                continue
            if router == 'box.prize':
                _send(ws, 'box.prize', [])
                continue
            if router == 'box.record':
                _send(ws, 'box.record', ls.records_for_category(code))
                continue
            # box.join {numList:[…]} / lucky 直接 join：命中即中奖
            if router in ('box.join', 'join'):
                num_list = payload.get('numList') or []
                if isinstance(num_list, (int, str)):
                    num_list = [num_list]
                if not num_list:
                    num_list = [1]
                recs = [_win(code, sess['identify'], n) for n in num_list]
                _broadcast_win(code, recs)
                _send(ws, 'box.result', recs)
                continue
    finally:
        _SESSIONS.pop(ws, None)


# ---------------------------------------------------------------- pachinko

def _serve_pachinko(ws):
    code = 'pachinko'
    sess = {'code': code, 'identify': ''}
    _SESSIONS[ws] = sess
    try:
        while True:
            msg = ws.wait()
            if msg is None:
                break
            if msg == 'heart':
                ws.send('heart')
                continue
            data = _decode(msg)
            router = data.get('router') or ''
            payload = _payload_of(data)
            identify = payload.get('_identity') or payload.get('identity') or ''
            if identify:
                sess['identify'] = str(identify)
            if not sess['identify']:
                sess['identify'] = 'p-' + uuid.uuid4().hex[:12]

            if router == 'pachinko.get':
                _send(ws, 'pachinko.get', _config(code))
                continue
            if router == 'pachinko.eligibility':
                _send(ws, 'pachinko.eligibility', [])
                continue
            if router == 'pachinko.prize':
                _send(ws, 'pachinko.prize', [])
                continue
            if router == 'pachinko.record':
                _send(ws, 'pachinko.record', ls.records_for_category(code))
                continue
            if router in ('pachinko.join', 'pachinko.join.free'):
                num = payload.get('num') or 1
                recs = [_win(code, sess['identify'], i)
                        for i in range(1, int(num) + 1)]
                _broadcast_win(code, recs)
                _send(ws, router, [])          # ready ack
                _send(ws, 'pachinko.result', recs)
                continue
    finally:
        _SESSIONS.pop(ws, None)


def session_count(code=None):
    if code is None:
        return len(_SESSIONS)
    return sum(1 for s in _SESSIONS.values() if s.get('code') == code)
