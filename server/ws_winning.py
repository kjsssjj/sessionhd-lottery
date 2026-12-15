"""ws_winning.py — 嘉宾端抽奖通道 `/ws/winning?hudongCode=<code>`。

为什么要独立 handler
--------------------
`server/run.py` 原来把所有 `/ws/*` 都交给大屏 handler（`ws.handler`）。
嘉宾端的线协议与大屏完全不同：消息 router **没有前缀**（`turn` / `begin` /
`over` / `join.result` / `prepare.join.result`），而且 `join.result` 的
`result.status` 直接是业务码（`100` 中奖 / `101` 差一点 / `105` 超次数 …），
不是大屏那套 `status:'ok'` 信封。硬塞进大屏 handler 会互相污染。

协议依据（clientapp chunk-82248a87 / chunk-013ec032 实读）
----------------------------------------------------------
下行（服务端 -> 嘉宾）：
    {router:'turn',  result:{status:'ok', data:<轮次>}}      进页绑定轮次
    {router:'begin', result:{status:'ok', data:<轮次>}}      轮次开始
    {router:'over',  result:{status:'ok', data:<轮次>}}      轮次结束
    {router:'join.result', result:{status:'100', message:'中奖', data:<记录>}}
    {router:'prepare.join.result', result:{status:'100', message:'', data:[票据]}}
    {router:'winning.record', result:{status:'ok', data:[记录]}}   我的中奖历史
上行（嘉宾 -> 服务端）：
    {router:'winning.join.enter'}                     （客户端会二次 JSON 编码！）
    {router:'join', data:{...payload, _identity}}     点抽奖
    {router:'prepare.join', data:{_identity}}         进页预排号
    {router:'winning.join.leave'}

身份：`_identity` 是客户端本地生成的 UUID，本地复刻没有真实登录态，
按 (category, identity) 落 winning_guest 池，guestId 由池自增分配。
"""
import json

from eventlet.websocket import WebSocketWSGI
from sxhd import crypto

import lottery_state as ls
import ws_extra

WS_PATH = '/ws/winning'

# ws -> {'code': 'rain', 'identify': 'uuid'}
_SESSIONS = {}


# ---------------------------------------------------------------- 入口

# 评委评分 / 投票（webapps `score/grade`、`score/vote`）走各自的嘉宾通道：
#   ws://<host>/ws/aloneGrade?token=…   （客户端 chunk-45edc1b9：t()+`/`+e）
# 页面只有收到 router=wait / turn 才置「已就绪」，否则**整页空白**（P1 实测）。
# 本地没有真实评委/投票轮次，连上先推 wait，让对方进入「主办方未发起」静态态。
_ALONE_PATHS = ('/ws/aloneGrade', '/ws/aloneVote')


def _serve_alone(ws):
    _send(ws, 'wait', {})
    while True:
        msg = ws.wait()
        if msg is None:
            break
        if msg == 'heart':
            continue
        # 上行评分/投票动作本地无业务，不回应（页面保持静态态）


# ---------------------------------------------------------------- 聊天室 / 弹幕源
#
# 嘉宾聊天室（clientapp Room 组件）连 `/ws/chat?token=…`（chunk-45edc1b9 的
# `q('ws/chat', …)` 实读），上行是**裸对象**而不是 {router,data} 信封：
#   {type:'text'|'image', content:{body,barrageSkin}}   （chunk-cc3abcf4 ee() 实读）
# 下行：{router:'message', result:{status:'ok', data:<消息>}}
# 服务端把弹幕存 barrage_state 并广播大屏 `message.normal.send`（数组形态，
# 大屏 messageHandler['message'] 的 receiveNormalMessage 实读）。
# 本地没有真实登录态：发送者按 guest 表轮转分配（序号 % 嘉宾数），保证每条
# 弹幕的 guestId 都能在 guest store 查到人 —— danmaku 抽奖候选集靠这个 id。

CHAT_PATH = '/ws/chat'
_CHAT_SESSIONS = set()


def _chat_guests():
    """聊天室可用发送者：主库 guest 表前 50 个嘉宾（无则空）。"""
    try:
        with ls._conn() as c:
            rows = c.execute(
                "SELECT id,nickname,name,avatar,mobile FROM guest"
                " WHERE activityId=? ORDER BY id LIMIT 50",
                (ls.ACTIVITY_ID,)).fetchall()
        out = [dict(r) for r in rows]
        # 头像统一兜底（avatars）：弹幕发送者头像不能空
        try:
            import avatars
            for g in out:
                u = avatars.resolve_avatar(g)
                if u:
                    g['avatar'] = u
        except Exception:
            pass
        return out
    except Exception:
        return []


def _broadcast_chat(payload_json):
    enc = crypto.encrypt_text(payload_json)
    for w in list(_CHAT_SESSIONS):
        try:
            w.send(enc)
        except Exception:
            _CHAT_SESSIONS.discard(w)


def _serve_chat(ws):
    _CHAT_SESSIONS.add(ws)
    try:
        seq = 0
        while True:
            msg = ws.wait()
            if msg is None:
                break
            if msg == 'heart':
                ws.send('heart')
                continue
            data = _decode(msg)
            if not data or not isinstance(data, dict):
                continue
            typ = data.get('type') or 'text'
            content = data.get('content')
            if isinstance(content, str):
                body = content
            elif isinstance(content, dict):
                body = content.get('body') or ''
            else:
                body = ''
            body = str(body or '').strip()
            if not body or typ == 'zan':
                continue
            guests = _chat_guests()
            guest = guests[seq % len(guests)] if guests else {}
            seq += 1
            import barrage_state
            m = barrage_state.add_message(
                guest_id=guest.get('id') or 0,
                nickname=guest.get('nickname') or guest.get('name') or '',
                avatar=guest.get('avatar') or '', body=body,
                mobile=guest.get('mobile') or '',
                name=guest.get('name') or '')
            if not m:
                continue
            # 大屏：messageHandler['message'].handle('normal.send', [msg])
            ws_extra.broadcast_screens('message.normal.send', [m])
            # 聊天室：所有连接（含发送者）按 router=message 追加一条
            _broadcast_chat(json.dumps(
                {'router': 'message',
                 'result': {'status': 'ok', 'message': '', 'data': _L(m)}},
                ensure_ascii=False))
    finally:
        _CHAT_SESSIONS.discard(ws)


def app_if_owns(environ):
    """run.py 分流用：命中 /ws/winning 返回 WSGI app，否则 None。"""
    path = environ.get('PATH_INFO', '').rstrip('/')
    if path in _ALONE_PATHS:
        return WebSocketWSGI(lambda ws: _serve_alone(ws))
    if path == CHAT_PATH:
        return WebSocketWSGI(lambda ws: _serve_chat(ws))
    if path != WS_PATH:
        return None
    code = _query_arg(environ, 'hudongCode') or 'rain'
    # winning 族（rain/dice/…）与幸运抽奖族（single/lamp/listdraw/…）都
    # 走同一条嘉宾通道；两者之外的 code 才回落到 rain 兜底。
    if code not in ls.CATEGORIES and not ls.is_lottery(code):
        code = 'rain'

    def _handler(ws):
        _serve(ws, code)

    return WebSocketWSGI(_handler)


def _query_arg(environ, name):
    from urllib.parse import parse_qs
    qs = parse_qs(environ.get('QUERY_STRING') or '')
    vals = qs.get(name) or []
    return vals[0] if vals else ''


# ---------------------------------------------------------------- 下行

def _L(data):
    """WS 下行统一过素材本地化（2026-12-09 离线外链）。

    ★ 嘉宾通道同病：中奖记录/奖品帧里的 image 是原站 CDN 地址，
      手机端直接 <img src> 加载，断网即裂。与 ws_extra._L 同一实现。
    """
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


def _push(category, router, data, status='ok', message=''):
    """ws_extra 注册的广播入口：只推给该分类下的嘉宾连接。"""
    for ws, sess in list(_SESSIONS.items()):
        if sess.get('code') == category:
            _send(ws, router, data, status, message)


def _push_own_records(category, records):
    """开奖后逐人下发中奖记录：每个连接只收到 identify 匹配的那些。"""
    for ws, sess in list(_SESSIONS.items()):
        if sess.get('code') != category:
            continue
        ident = sess.get('identify') or 'anonymous'
        mine = [r for r in records if (r.get('identify') or 'anonymous') == ident]
        if mine:
            _send(ws, 'winning.record', mine)


ws_extra.register_guest_channel(_push)
ws_extra.register_record_channel(_push_own_records)


# ---------------------------------------------------------------- 解码

def _decode(msg):
    """兼容三种线上形态：密文 JSON / 明文 JSON / 二次编码的 JSON 字符串。"""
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
    return data if isinstance(data, dict) else None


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


# ---------------------------------------------------------------- 连接生命周期

def _serve(ws, code):
    sess = {'code': code, 'identify': ''}
    _SESSIONS[ws] = sess
    try:
        # 进页先给轮次：客户端 bindWinning 据此设置 odds / 奖品 / 倒计时
        _send(ws, 'turn', ls.round_view(ls.current_round(code)))
        while True:
            msg = ws.wait()
            if msg is None:
                break
            if msg == 'heart':
                ws.send('heart')
                continue
            data = _decode(msg)
            if not data:
                continue
            router = data.get('router') or ''
            payload = _payload_of(data)
            identify = payload.get('_identity') or payload.get('identity') or ''
            if identify:
                sess['identify'] = str(identify)

            if router in ('winning.join.enter', 'join.enter'):
                guest = ls.pool_join(code, sess['identify'] or 'anonymous')
                ws_extra.broadcast_screens('frame.%s.join.enter' % code, [guest])
                continue

            if router in ('winning.join.leave', 'join.leave'):
                # 只查不建：用 pool_join 会把从未进池的身份 INSERT 成新成员
                # （参与者池被「离开」消息反向污染），settle 可能抽中幽灵。
                guest = ls.pool_find(code, sess['identify'] or 'anonymous')
                if guest:
                    ws_extra.broadcast_screens(
                        'frame.%s.join.leave' % code, [guest])
                continue

            if router in ('join', 'winning.join'):
                result = ls.draw(code, sess['identify'] or 'anonymous')
                _send(ws, 'join.result', result.get('data'),
                      status=result['status'], message=result['message'])
                if result['status'] == '100':
                    ws_extra.notify_win(code, result['data'])
                continue

            if router == 'prepare.join':
                ticket = ls.ticket(code, sess['identify'] or 'anonymous')
                _send(ws, 'prepare.join.result', [ticket] if ticket else [],
                      status='100')
                continue

            if router in ('winning.record', 'record'):
                recs = ls.records_for_identity(code, sess['identify'] or 'anonymous')
                _send(ws, 'winning.record', recs)
                continue

            # 其它（如客户端误发的 frame.*）不回应，避免污染
    finally:
        _SESSIONS.pop(ws, None)


# ---------------------------------------------------------------- 诊断

def session_count(code=None):
    if code is None:
        return len(_SESSIONS)
    return sum(1 for s in _SESSIONS.values() if s.get('code') == code)
