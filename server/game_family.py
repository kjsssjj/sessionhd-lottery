"""趣味游戏族 —— 后台「趣味游戏」页 + 游戏编辑/排名页（唯一实现）。

能力 / 判据 / 反例
------------------
能力：21 类活泼游戏（answers/ccards/energybars/horizontals/verticals/
      moneys/lrclicks/lrslides/circletouchs/hecombines/tugofwars/boomys/
      lightups/shoots/slices/beats/jumpings/puzzles/rhythms/sports/
      cornucopias）的后台 CRUD + 待分配奖品暂存 + 重置/排序/暂停；
      状态直接落 lottery_state 轮次表（category = 大屏 hudongCode），
      后台新建的游戏轮次立刻出现在大屏 `frame.<cat>.list`，跨端同源。
      待分配奖品暂存 data/game_prize_stash.json，保存轮次时并入
      gamePrizeList。
判据：GET /m/activity/game/<plural> 回裸数组；POST 新建后列表多一行；
      PUT 更新后回读一致；DELETE 后列表减少；GET/POST/PUT/DELETE
      <plural>/prize 暂存并并入轮次；大屏 `frame.<cat>.list` 能见到
      后台新建的轮次（跨端同源）。
反例：routes.py 桩回 {"data": {}} —— HudongList 的 v-for 对对象报错，
      21 类游戏编辑页全空；或后台建轮次成功但大屏 frame 收不到
      （状态没落轮次表、各端各存一份）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1975..2192（218 行）。_game_cat 被结果页段引用，经 register()
返回值回导；注册仍在原位置调用，匹配优先级不变。
"""
import time
from types import SimpleNamespace

import lottery_state as _ls
from flask import request


def register(app, ctx):
    """挂载趣味游戏族（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _override_route = ctx.override_route

    # ==================================================================
    # 趣味游戏族（后台「趣味游戏」页 + 游戏编辑/排名页）
    #
    # 线上调用（admin assets 实读）：
    #   · 列表 GET  /m/activity/game/<plural>        -> **裸数组**（HudongList，pageable=false）
    #   · 编辑 GET  /m/activity/game/<plural>/<id>   -> 轮次对象（GameDetail 读 gameTeamList）
    #   · 新建 POST /m/activity/game/<plural>；更新 PUT 同路径（SubmitButton，body 含 id）
    #   · 删除 DELETE 同路径（body 是行对象）
    #   · 待分配奖品 GET/POST/PUT/DELETE /m/activity/game/<plural>/prize
    #     （HudongPrizeEdit：GET 后直接 .map；新建轮次时先暂存，保存并入 gamePrizeList）
    #   · 重置/排序/暂停 PUT|POST <plural>/reset · /sort · /status（与抽奖页共用组件）
    # 巡检 404：answers/ccards/energybars/horizontals/verticals/moneys/lrclicks/
    #   lrslides/circletouchs/hecombines/tugofwars/boomys/lightups/shoots/slices/
    #   beats/jumpings/puzzles/rhythms/sports/cornucopias（21 类 × 2 条）。
    # 状态直接落轮次表（lottery_state，category = 大屏 hudongCode）——
    # 后台新建的游戏轮次立刻出现在大屏 `frame.<cat>.list`，跨端同源。
    # 待分配奖品暂存 data/game_prize_stash.json，保存轮次时并入 gamePrizeList。
    # ==================================================================
    _GAME_PRIZE_FILE = 'game_prize_stash.json'

    def _game_cat(gname):
        """后台复数路径 -> 轮次表 category（大屏 hudongCode 同值）。

        answers -> answer；tugofwars -> tugofwar；
        tugofwars_e / tugofwars_r -> tugofwar_e / tugofwar_r（组合玩法）。
        points/ranking/eliminate 本身就是玩法名（不是复数），原样返回。
        """
        if gname in ('points', 'ranking', 'eliminate', 'sing', 'answer',
                     'ccard'):
            return gname
        sfx = ''
        base = gname or ''
        if base.endswith('_e') or base.endswith('_r'):
            sfx, base = base[-2:], base[:-2]
        if base.endswith('s') and len(base) > 1:
            base = base[:-1]
        return base + sfx

    def _game_prizes(name):
        obj = _read_json(_GAME_PRIZE_FILE, {})
        rows = (obj or {}).get(name) if isinstance(obj, dict) else None
        return rows if isinstance(rows, list) else []

    def _game_set_prizes(name, rows):
        obj = _read_json(_GAME_PRIZE_FILE, {})
        obj = obj if isinstance(obj, dict) else {}
        if rows:
            obj[name] = rows
        else:
            obj.pop(name, None)
        _write_json(_GAME_PRIZE_FILE, obj)

    def _game_default(name, rid=None):
        """空轮次的骨架 —— GameDetail 直接 Object.assign，字段缺了会渲染 undefined。"""
        singular = name[:-1] if name.endswith('s') else name
        return {
            'id': rid or (int(time.time() * 1000) % 100000000),
            'category': singular,
            'name': '',
            'patternCode': singular + '_default',
            'showNameOnScreen': '1',
            'status': 'w',
            'type': 'personal',
            'scoreType': 'sum',
            'teamMode': 'free',
            'teamLimit': 0,
            'repeatDraw': '2',
            'continueJoin': '1',
            'duration': 60,
            'increment': 1,
            'rankedTop': 10,
            'teamRankedTop': 0,
            'gameTeamList': [],
            'gamePrizeList': [],
            'hudongPattern': {'name': ''},
        }

    @app.route('/m/activity/game/<gname>',
               methods=['GET', 'POST', 'PUT', 'DELETE'],
               endpoint='extra_game_collection')
    def extra_game_collection(gname):
        cat = _game_cat(gname)
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _ls.list_rounds(cat)}, request.path)
        body = _json_body()
        if request.method == 'DELETE':
            rid = body.get('id')
            ok = _ls.delete_round(cat, rid) if rid else False
            return _reply({'status': 'ok' if ok else 'failure',
                           'message': '操作成功' if ok else '轮次不存在'},
                          request.path)
        # POST 新建 / PUT 更新：先把后台暂存的待分配奖品并入 gamePrizeList
        if not body.get('gamePrizeList') and _game_prizes(gname):
            body['gamePrizeList'] = _game_prizes(gname)
            _game_set_prizes(gname, [])
        saved = _ls.save_round(cat, body, body.get('id'))
        return _reply({'status': 'ok', 'message': '操作成功', 'data': saved},
                      request.path)

    @app.route('/m/activity/game/<gname>/<int:rid>', methods=['GET'],
               endpoint='extra_game_item')
    def extra_game_item(gname, rid):
        cat = _game_cat(gname)
        rd = _ls.get_round(cat, rid)
        return _reply({'status': 'ok', 'message': '',
                       'data': rd or _game_default(gname, rid)}, request.path)

    @app.route('/m/activity/game/<gname>/prize',
               methods=['GET', 'POST', 'PUT', 'DELETE'],
               endpoint='extra_game_prize')
    def extra_game_prize(gname):
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _game_prizes(gname)}, request.path)
        # ★ 实测 2026-12-05（同 present/prize）：`_json_body(allow_list=True)`
        #   对 dict 返回 [] → 前端发单对象时被吞，POST 回 ok 但一行不落。
        body = _json_body()
        if not body:
            body = _json_body(allow_list=True)
        rows = _game_prizes(gname)
        items = body if isinstance(body, list) else [body]
        if request.method == 'DELETE':
            drop = {(str(b.get('id')), str(b.get('tradeNo'))) for b in items
                    if isinstance(b, dict)}
            rows = [r for r in rows
                    if (str(r.get('id')), str(r.get('tradeNo'))) not in drop]
            _game_set_prizes(gname, rows)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)
        for b in items:
            if not isinstance(b, dict):
                continue
            b.setdefault('id', int(time.time() * 1000) % 100000000)
            rows = [r for r in rows if str(r.get('id')) != str(b.get('id'))]
            rows.append(b)
        _game_set_prizes(gname, rows)
        return _reply({'status': 'ok', 'message': '操作成功',
                       'data': (body if isinstance(body, list) else body)},
                      request.path)

    @app.route('/m/activity/game/<gname>/reset', methods=['PUT', 'POST'],
               endpoint='extra_game_reset')
    @app.route('/m/activity/game/<gname>/sort', methods=['POST'],
               endpoint='extra_game_sort')
    @app.route('/m/activity/game/<gname>/status', methods=['PUT', 'POST'],
               endpoint='extra_game_status')
    def extra_game_ops(gname):
        cat = _game_cat(gname)
        body = _json_body(allow_list=True)
        act = request.path.rstrip('/').rsplit('/', 1)[-1]
        try:
            if act == 'reset':
                _ls.reset_round(cat, (body or {}).get('id')
                                if isinstance(body, dict) else None)
            elif act == 'sort':
                _ls.sort_rounds(cat, body if isinstance(body, list) else [])
            elif act == 'status' and isinstance(body, dict) and body.get('id'):
                _ls.set_paused(cat, body['id'],
                               str(body.get('isPaused')) == '1')
        except Exception:
            pass
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # 排名/明细页：m/activity/game/<plural>/<id>/details 与 <plural>/details
    @app.route('/m/activity/game/<gname>/details', methods=['GET'],
               endpoint='extra_game_details')
    @app.route('/m/activity/game/<gname>/<int:rid>/details', methods=['GET'],
               endpoint='extra_game_item_details')
    def extra_game_details(gname, rid=None):
        return _reply({'status': 'ok', 'message': '',
                       'data': {'pageable': False, 'no': 1, 'size': 10,
                                'totalPages': 0, 'totalElements': 0,
                                'dataList': []}}, request.path)

    def _game_prize_rows(key):
        rows = _game_prizes(key)
        if rows:
            return rows
        rd = _ls.current_round(_game_cat(key))
        return ((rd or {}).get('gamePrizeList')
                or (rd or {}).get('winningPrizeList') or [])

    def _legacy_game_prize():
        """eliminate/points/ranking 的 prize 桩回 data:{}，而页面直接 .map。"""
        key = request.path.rstrip('/').split('/')[-2]
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _game_prize_rows(key)}, request.path)
        body = _json_body()
        if not body:
            body = _json_body(allow_list=True)
        rows = _game_prizes(key)
        items = body if isinstance(body, list) else [body]
        if request.method == 'DELETE':
            drop = {str(b.get('id')) for b in items if isinstance(b, dict)}
            rows = [r for r in rows if str(r.get('id')) not in drop]
        else:
            for b in items:
                if not isinstance(b, dict):
                    continue
                b.setdefault('id', int(time.time() * 1000) % 100000000)
                rows = [r for r in rows if str(r.get('id')) != str(b.get('id'))]
                rows.append(b)
        _game_set_prizes(key, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    for _p in ('/m/activity/game/eliminate/prize',
               '/m/activity/game/points/prize',
               '/m/activity/game/ranking/prize'):
        try:
            app.add_url_rule(_p, endpoint='extra_legacy_prize_'
                             + _p.strip('/').replace('/', '_'),
                             view_func=_legacy_game_prize,
                             methods=['GET', 'POST', 'PUT', 'DELETE'])
        except Exception:
            pass
        for _m in ('GET', 'POST', 'PUT', 'DELETE'):
            _override_route(_p, _m, _legacy_game_prize)


    # collection 回导：routes.py 对 /m/activity/game/sings 另有静态桩，
    # 静态 rule 优先于本模块的 <gname> 通配 rule —— round_list 需要用它
    # 覆盖静态桩（否则抢歌列表仍回 {}）。
    return SimpleNamespace(game_cat=_game_cat,
                           collection=extra_game_collection)
