"""ws_game.py — 嘉宾端趣味游戏/计分通道（/ws/game · /ws/answer · /ws/sing ·
/ws/stage · /ws/eliminate · /ws/ranking）。

为什么要独立 handler
--------------------
大屏端 `ws.handler` 与红包雨 `/ws/winning` 都已有实现；趣味游戏族（23 个）
的手机端连的是**各自的计分通道**（chunk 实读）：

    ws/game      GameBase（shoot/beat/boomy/money/tugofwar/… 18 个）
    ws/answer    answer / ccard
    ws/sing      sing
    ws/stage     puzzle（StageBase）
    ws/eliminate eliminate（组合赛，game.list 拉子玩法）
    ws/ranking   points / ranking（积分赛/排行榜汇总）

这些通道此前全部落到大屏 handler，嘉宾加入/上报分数都无应答 —— 结束没有
成绩可排、不会产生中奖记录（verify_games_e2e 里 28 个「不可验」的根因）。

线协议（client chunk-2e46aee7 / 4a5c93c6 / 4435f087 / 1a4da5b3 / 16a57304 实读）
-----------------------------------------------------------------------------
上行（嘉宾 -> 服务端，二次 JSON 编码）：
    {router:"game.join.enter"}                         进页加入（answer 族前缀 answer.*）
    {router:"join", data:{score, level, _identity}}    上报分数（绝对分，后报覆盖）
    {router:"game.team", data:{teamId}}                选队伍（团队游戏）
    {router:"game.detail", data:{gameId}}              over 后拉取我的成绩/名次
下行（服务端 -> 嘉宾）：
    {router:"wait"}             无轮次
    {router:"turn", result:{data:轮次}}   绑定轮次（bindGame/bindAnswer）
    {router:"begin"} / {router:"over"}    轮次开始/结束
    {router:"game.detail", result:{data:{score,ranking,…}}}   我的成绩（showDetail 弹结果）

身份：`_identity` 由客户端在 join 帧里携带；本地无真实登录态，按 (category,
identify) 落 winning_guest 池（复用 lottery_state），成绩落 game_score 表。
"""
import json
import uuid

from eventlet.websocket import WebSocketWSGI
from sxhd import crypto

import lottery_state as ls
import ws_extra

# path -> 路由器命名空间（enter / team 上行、detail 下行 / 上行请求）
_CHANNELS = {
    '/ws/game': dict(enter='game.join.enter', team='game.team',
                     detail='game.detail', result='game.detail'),
    '/ws/answer': dict(enter='answer.join.enter', team='answer.team',
                       detail='answer.detail', result='answer.detail',
                       submit='answer.guest.submit'),
    '/ws/stage': dict(enter='game.join.enter', team='stage.team',
                      detail='stage.detail', result='stage.detail'),
    '/ws/eliminate': dict(enter='game.join.enter', team='game.team',
                          detail='game.detail', result='game.detail',
                          list_req='game.list'),
}
# sing 与其它不同：上行只有 join（无 enter/detail），中奖回 join.result
_SING_PATH = '/ws/sing'
_RANKING_PATH = '/ws/ranking'

# ws -> {'code': category, 'identify': uuid, 'teamId': int}
_SESSIONS = {}


# ---------------------------------------------------------------- 入口

def app_if_owns(environ):
    """run.py 分流用：命中游戏族通道返回 WSGI app，否则 None。"""
    path = environ.get('PATH_INFO', '').rstrip('/')
    if path == _SING_PATH:
        code = _query_arg(environ, 'hudongCode') or 'sing'
        return WebSocketWSGI(lambda ws: _serve_sing(ws, code))
    if path == _RANKING_PATH:
        code = _query_arg(environ, 'hudongCode') or 'ranking'
        return WebSocketWSGI(lambda ws: _serve_ranking(ws, code))
    if path not in _CHANNELS:
        return None
    code = _query_arg(environ, 'hudongCode') or ''
    if not code or not ls.is_game_category(code):
        code = code or 'game'
    ch = _CHANNELS[path]
    return WebSocketWSGI(lambda ws: _serve(ws, code, ch))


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


# ---------------------------------------------------------------- 排行 / 名次

def _guest_name(s):
    return s.get('nickname') or ('嘉宾%s' % str(s.get('identify') or '')[-4:])


def _rank_records(category, rid):
    """个人排行记录数组（发大屏 frame.<cat>.join / 手机端回显）。"""
    out = []
    for i, s in enumerate(ls.game_scores(rid), 1):
        out.append({
            'guestId': s['guestId'],
            'score': s['score'],
            'ranking': i,
            'content': '%s,%s' % (s['score'], i),
            'ignore': False,
            'guest': {'name': _guest_name(s), 'headimgurl': s.get('avatar') or ''},
        })
    return out


def _team_records(category, rid):
    """团队排行：{teamId: [成员记录]}，发大屏 frame.<cat>.join.team.detail。"""
    teams = {}
    for i, s in enumerate(ls.game_scores(rid), 1):
        tid = s.get('teamId') or 0
        teams.setdefault(tid, []).append({
            'guestId': s['guestId'],
            'score': s['score'],
            'ranking': i,
            'guest': {'name': _guest_name(s), 'headimgurl': s.get('avatar') or ''},
        })
    return teams


def _team_ranking(category, rid, round_view):
    """团队排行数组（发大屏 frame.<cat>.join），guestId=队 id、guest.name=队名。"""
    teams = round_view.get('gameTeamList') or []
    out = []
    for i, t in enumerate(teams, 1):
        tid = t.get('id', t.get('joinTeamId'))
        out.append({
            'guestId': tid,
            'score': t.get('score', 0),
            'ranking': t.get('rank', i),
            'ignore': True,
            'guest': {'name': t.get('name') or ('队伍%s' % tid),
                      'headimgurl': t.get('logo') or ''},
        })
    out.sort(key=lambda x: x['ranking'])
    return out


def _broadcast_rank(category, rid, view):
    """上报分数后推大屏实时排名（个人 join / 团队 join.team.detail + join）。"""
    if (view or {}).get('type') == 'team':
        ws_extra.broadcast_screens('frame.%s.join.team.detail' % category,
                                   _team_records(category, rid))
        ws_extra.broadcast_screens('frame.%s.join' % category,
                                   _team_ranking(category, rid, view))
    else:
        ws_extra.broadcast_screens('frame.%s.join' % category,
                                   _rank_records(category, rid))


def _detail_for(category, rid, identify, view):
    """构造该嘉宾的 game.detail 成绩（score/ranking/teamId/teamRanking/prizeName）。"""
    scores = ls.game_scores(rid)
    recs = {r['identify']: r for r in ls.records_for_round(rid)}
    detail = {'gameId': rid, 'score': 0, 'ranking': len(scores) + 1, 'level': 1}
    for i, s in enumerate(scores, 1):
        if (s.get('identify') or '') == (identify or ''):
            detail['score'] = s['score']
            detail['ranking'] = i
            detail['level'] = s.get('level') or 1
            if s.get('teamId'):
                detail['teamId'] = s['teamId']
            break
    if (view or {}).get('type') == 'team':
        # 团队游戏：teamRanking 取该嘉宾所在队的名次
        tid = detail.get('teamId')
        teams = view.get('gameTeamList') or []
        for t in teams:
            if (t.get('id', t.get('joinTeamId')) == tid):
                detail['teamRanking'] = t.get('rank')
                detail['team'] = t
                break
    rec = recs.get(identify or '')
    if rec:
        detail['prizeName'] = rec.get('prizeName') or ''
        detail['description'] = rec.get('prizeName') or ''
    return detail


def push_results(category, rid, winners):
    """开奖后逐人下发 game.detail（ws_extra.register_game_result_push 注册）。

    ★ 开奖前手机端拿不到任何人的中奖结果 —— 这里只在 over_round 结算后才调用，
      且只下发**自己**的成绩（不含他人 identify/昵称）。
    """
    view = ls.current_round(category) or {}
    for ws, sess in list(_SESSIONS.items()):
        if sess.get('code') != category:
            continue
        _send(ws, 'game.detail',
              _detail_for(category, rid, sess.get('identify') or '', view))


def _push(category, router, data, status='ok', message=''):
    """ws_extra.register_guest_channel 注册：只推给该分类下的游戏嘉宾连接。"""
    for ws, sess in list(_SESSIONS.items()):
        if sess.get('code') == category:
            _send(ws, router, data, status, message)


ws_extra.register_guest_channel(_push)
ws_extra.register_game_result_push(push_results)


# ---------------------------------------------------------------- 通用游戏通道

def _serve(ws, code, ch):
    sess = {'code': code, 'identify': '', 'teamId': 0}
    _SESSIONS[ws] = sess
    try:
        rd = ls.current_round(code)
        if rd:
            _send(ws, 'turn', ls.round_view(rd))
        else:
            _send(ws, 'wait', {})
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
            if not sess['identify']:
                sess['identify'] = 'g-' + uuid.uuid4().hex[:12]

            # 进页加入 -> 参与池 + 大屏 joinGuestList 实时 +1（团队游戏的选队走
            # game.team 再推 join.enter.team；这里始终推个人 join.enter，否则
            # 大屏 start() 校验 joinGuestList 为空、永远发不出开始）
            if router == ch.get('enter'):
                rd = ls.current_round(code)
                guest = ls.pool_join(code, sess['identify'])
                _broadcast_rank(code, (rd or {}).get('id'), rd or {})
                ws_extra.broadcast_screens('frame.%s.join.enter' % code, [guest])
                continue

            # 选队伍（团队游戏）
            if router == ch.get('team'):
                tid = payload.get('teamId') or payload.get('id')
                sess['teamId'] = ls._norm_team_id(tid)
                rd = ls.current_round(code)
                team = None
                for t in (rd or {}).get('gameTeamList') or []:
                    if (t.get('id', t.get('joinTeamId')) == sess['teamId']):
                        team = t
                        break
                if team is not None:
                    _send(ws, ch['team'], team)
                    # 大屏实时队伍成员（guestEnterTeam 读 t.teamId）
                    ws_extra.broadcast_screens(
                        'frame.%s.join.enter.team' % code,
                        [{'teamId': sess['teamId'],
                          'guestId': (ls.pool_find(code, sess['identify']) or {}).get('guestId') or 0}])
                continue

            # 上报分数
            if router == 'join':
                rd = ls.current_round(code)
                if not rd or rd.get('status') != 'i':
                    continue
                ls.game_report_score(code, rd['id'], sess['identify'],
                                     payload.get('score'),
                                     payload.get('level'),
                                     sess['teamId'])
                _broadcast_rank(code, rd['id'], rd)
                continue

            # 提交（answer.guest.submit）与 join 同义：再广播一次排行
            if router == ch.get('submit'):
                rd = ls.current_round(code)
                if rd and rd.get('status') == 'i':
                    _broadcast_rank(code, rd['id'], rd)
                continue

            # over 后拉取我的成绩/名次
            if router == ch.get('detail'):
                rd = ls.current_round(code)
                rid = payload.get('gameId') or payload.get('answerId') or \
                    payload.get('stageId') or (rd or {}).get('id')
                _send(ws, ch['result'], _detail_for(code, rid, sess['identify'],
                                                    rd or {}))
                continue

            # eliminate：进页拉子玩法列表
            if router == ch.get('list_req'):
                _send(ws, 'game.list', [ls.round_view(r) for r in
                                        ls.list_rounds(code)])
                continue

    finally:
        _SESSIONS.pop(ws, None)


# ---------------------------------------------------------------- sing 通道

def _serve_sing(ws, code):
    sess = {'code': code, 'identify': ''}
    _SESSIONS[ws] = sess
    try:
        rd = ls.current_round(code)
        if rd:
            _send(ws, 'turn', ls.round_view(rd))
        else:
            _send(ws, 'wait', {})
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
            if not sess['identify']:
                sess['identify'] = 'g-' + uuid.uuid4().hex[:12]
            if router == 'join':
                rd = ls.current_round(code)
                # 入池 + 推大屏 join.enter：Sing 大屏 start() 要求 joinGuestList>0，
                # 否则点「开始/结束」只弹「还没有人参与」不启动（实测）。此前只在
                # status=i 才处理 join，导致开票前没人入池、大屏恒空、永远开不了。
                guest = ls.pool_join(code, sess['identify'])
                if guest:
                    ws_extra.broadcast_screens('frame.%s.join.enter' % code, [guest])
                if not rd or rd.get('status') != 'i':
                    continue
                score = payload.get('score')
                ls.game_report_score(code, rd['id'], sess['identify'],
                                     score, payload.get('level'))
                # 抢歌上屏：大屏 onJoin 逐位替换 currentSingDetailList，期望**单个**
                # 嘉宾对象（读 item.guest.name）。此前发排行数组 → guest.name 为
                # undefined、结束后赢家不上屏（E5 红，实测）。
                item = {'guestId': guest['guestId'], 'id': guest['guestId'],
                        'virtual': False, 'score': score if score is not None else 0,
                        'guest': {'name': guest.get('nickname') or
                                          ('嘉宾%s' % str(sess['identify'])[-4:]),
                                  'headimgurl': guest.get('avatar') or ''}}
                ws_extra.broadcast_screens('frame.%s.join' % code, item)
                # sing 中奖是即时 join.result（与 winning 族同形状）
                recs = ls.records_for_identity(code, sess['identify'])
                _send(ws, 'join.result',
                      recs[-1] if recs else {},
                      status='100' if recs else '101',
                      message='中奖' if recs else '')
                continue
    finally:
        _SESSIONS.pop(ws, None)


# ---------------------------------------------------------------- ranking 通道

def _serve_ranking(ws, code):
    """points / ranking 排行榜：进页回 turn；begin/over 沿用通用下行；上行 join 计分。"""
    sess = {'code': code, 'identify': ''}
    _SESSIONS[ws] = sess
    try:
        rd = ls.current_round(code)
        if rd:
            _send(ws, 'turn', ls.round_view(rd))
        else:
            _send(ws, 'wait', {})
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
            if not sess['identify']:
                sess['identify'] = 'g-' + uuid.uuid4().hex[:12]
            if router in ('join', 'game.join.enter'):
                rd = ls.current_round(code)
                if not rd:
                    continue
                guest = ls.pool_join(code, sess['identify'])
                if guest:
                    ws_extra.broadcast_screens('frame.%s.join.enter' % code, [guest])
                # 积分赛/排行榜是聚合展示：成绩随时可上报（不依赖 round 是否 i），
                # 大屏「聚合榜单」直接从 game_score 取值（frame.<cat>.detail 分块）。
                if payload.get('score') is not None:
                    ls.game_report_score(code, rd['id'], sess['identify'],
                                         payload.get('score'))
                continue
    finally:
        _SESSIONS.pop(ws, None)


def session_count(code=None):
    if code is None:
        return len(_SESSIONS)
    return sum(1 for s in _SESSIONS.values() if s.get('code') == code)
