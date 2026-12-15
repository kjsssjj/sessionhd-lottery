"""抽奖 winning 族 —— 轮次 CRUD + 奖品暂存 + 重置/排序/暂停（唯一实现）。

能力 / 判据 / 反例
------------------
能力：后台配置 / 大屏 / 嘉宾共用 lottery_state 一份真值的轮次接口：
      GET <base> 回数组（GridList pageable:false）、GET <base>/<id>
      编辑页载入、POST 新建 / PUT 保存（body 含 id）/ DELETE（body 是
      行对象）、PUT <base>/reset 重置为未开始、POST <base>/sort 排序、
      PUT <base>/status {id,isPaused}、GET/POST/PUT/DELETE <base>/prize
      奖品暂存（最终随轮次保存并入）；dices 等玩法按 PLURAL_TO_CAT
      映射到轮次表 category（跨端同源）。另提供 _json_body（宽容 JSON
      体，admin 端写接口共用）与 _override_get（就地换 view_function）
      两个工具，被本文件外多段引用。
判据：GET /m/activity/winning/rounds 回数组；POST 新建后列表多一行；
      PUT/status 后大屏 frame.<cat>.status 的 isPaused 同步；reset 后
      轮次回未开始。
反例：routes.py 桩回 {"data": {}} —— 后台轮次页 GridList 对对象报错；
      或后台改轮次大屏不同步（状态未落轮次表）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L417..538（122 行）。_cat_of/_json_body/_override_get 被块外
引用，经 register() 返回值回导；注册仍在原位置调用。
"""
import json
import time
from types import SimpleNamespace

import lottery_state as _ls
from flask import request


def register(app, ctx):
    """挂载抽奖 winning 族（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _crypto = ctx.crypto
    _read_json = ctx.read_json
    _write_json = ctx.write_json

    # ==================================================================
    # 抽奖（winning 族）—— 后台配置 / 大屏 / 嘉宾共用 lottery_state 一份真值。
    #
    # 后台构建产物里的调用形状（admin assets 实读）：
    #   GET    <base>            -> data 必须是**数组**（GridList pageable:false）
    #   GET    <base>/<id>       -> 编辑页载入
    #   POST   <base>            -> 新建（复制走同一路径，body 去掉 id）
    #   PUT    <base>            -> 保存（body 含 id）
    #   DELETE <base>            -> body 是行对象
    #   PUT    <base>/reset      -> 重置为未开始（通常不带 id）
    #   POST   <base>/sort       -> body 是排好序的轮次数组
    #   PUT    <base>/status     -> {id, isPaused}
    #   GET/POST/PUT/DELETE <base>/prize -> 奖品暂存（最终随轮次保存）
    # ==================================================================
    def _cat_of(plural):
        return _ls.PLURAL_TO_CAT.get(plural) or (
            plural if plural in _ls.CATEGORIES else None)

    # ---- 奖品暂存池（与 lottery_settings 同模式，按轮次分桶）----------
    # 奖品编辑器在「保存轮次」之前逐条 POST <base>/prize 落暂存；保存轮次
    # 时并入 payload。原实现「回显即可」只回编造 id/tradeNo、GET 恒空 ——
    # 前端「添加奖品」后列表仍空、校验「请配置奖品列表」永不消失，
    # 语音夺宝等 winning 族页面的主保存因此永远发不出去（写 200 不落库）。
    _STASH_FILE = 'winning_prize_stash.json'

    def _stash_rid(body):
        for k in ('hudongId', 'roundId', 'lotteryId'):
            v = body.get(k)
            if v not in (None, '', 0, '0'):
                return v
        return None

    def _stash_key(base, rid=None):
        return '%s@%s' % (base, rid) if rid not in (None, '', 0, '0') else base

    def _stash_all():
        obj = _read_json(_STASH_FILE, {})
        return obj if isinstance(obj, dict) else {}

    def _stash_get(base, rid=None):
        rows = _stash_all().get(_stash_key(base, rid))
        return rows if isinstance(rows, list) else []

    def _stash_set(base, rows, rid=None):
        obj = _stash_all()
        key = _stash_key(base, rid)
        if rows:
            obj[key] = rows
        else:
            obj.pop(key, None)
        _write_json(_STASH_FILE, obj)

    def _prize_upsert(base, body):
        rid = _stash_rid(body)
        rows = [r for r in _stash_get(base, rid)
                if str(r.get('id')) != str(body.get('id'))
                and (not body.get('tradeNo')
                     or r.get('tradeNo') != body.get('tradeNo'))]
        rows.append(body)
        _stash_set(base, rows, rid)

    def _prize_delete(base, body):
        rid = _stash_rid(body)
        rows = [r for r in _stash_get(base, rid)
                if str(r.get('id')) != str(body.get('id'))
                and (not body.get('tradeNo')
                     or r.get('tradeNo') != body.get('tradeNo'))]
        _stash_set(base, rows, rid)

    def _stash_into_payload(base, body):
        """保存轮次前把暂存奖品并入 payload（页面可能没带奖品字段）。"""
        rid = body.get('id') or _stash_rid(body)
        stash = _stash_get(base, rid)
        if not stash:
            stash = _stash_get(base)          # 兼容无轮次 id 的全局桶
        if stash and not any(k in body for k in
                             ('winningPrizeList', 'hudongPrizeList',
                              'lotdrawPrizeList', 'welfarePrizeList',
                              'prizeList')):
            body['winningPrizeList'] = stash
        if stash:
            _stash_set(base, [], rid)
            _stash_set(base, [])

    def _json_body(allow_list=False):
        """后台非 GET 请求体是 encryptText(JSON) —— 兼容明文/二次编码。

        axios 会先把密文当 JSON 字符串序列化，线上收到的是带引号的 `"cipher"`；
        只处理裸密文会导致 body 解出为 {}，保存静默不落盘。
        """
        raw = request.get_data(as_text=True) or ''
        obj = None
        if raw:
            try:
                obj = json.loads(raw)
            except Exception:
                try:
                    obj = json.loads(_crypto.decrypt_text(raw.strip('"'))) if _crypto else None
                except Exception:
                    obj = None
        if isinstance(obj, str):
            try:
                obj = json.loads(obj)
            except Exception:
                try:
                    obj = json.loads(_crypto.decrypt_text(obj)) if _crypto else None
                except Exception:
                    obj = None
        if allow_list:
            return obj if isinstance(obj, list) else []
        return obj if isinstance(obj, dict) else {}

    @app.route('/m/activity/winning/<plural>', methods=['GET', 'POST', 'PUT', 'DELETE'],
               endpoint='extra_winning_rounds')
    def extra_winning_rounds(plural):
        cat = _cat_of(plural)
        if not cat:
            return _reply({'status': 'failure', 'message': '未知抽奖类别'}, request.path)
        m = request.method
        if m == 'GET':
            return _reply({'status': 'ok', 'message': '', 'data': _ls.list_rounds(cat)},
                          request.path)
        body = _json_body()
        base = '/m/activity/winning/%s' % plural
        if m == 'POST':
            _stash_into_payload(base, body)
            return _reply({'status': 'ok', 'message': '操作成功',
                           'data': _ls.save_round(cat, body)}, request.path)
        if m == 'PUT':
            _stash_into_payload(base, body)
            return _reply({'status': 'ok', 'message': '操作成功',
                           'data': _ls.save_round(cat, body, body.get('id'))}, request.path)
        rid = body.get('id')
        ok = _ls.delete_round(cat, rid) if rid else False
        return _reply({'status': 'ok' if ok else 'failure',
                       'message': '操作成功' if ok else '轮次不存在'}, request.path)

    @app.get('/m/activity/winning/<plural>/<int:rid>', endpoint='extra_winning_round')
    def extra_winning_round(plural, rid):
        cat = _cat_of(plural)
        rd = _ls.get_round(cat, rid) if cat else None
        if not rd:
            return _reply({'status': 'failure', 'message': '轮次不存在'}, request.path)
        return _reply({'status': 'ok', 'message': '', 'data': rd}, request.path)

    @app.put('/m/activity/winning/<plural>/reset', endpoint='extra_winning_reset')
    def extra_winning_reset(plural):
        cat = _cat_of(plural)
        if not cat:
            return _reply({'status': 'failure', 'message': '未知抽奖类别'}, request.path)
        _ls.reset_round(cat, _json_body().get('id'))
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.post('/m/activity/winning/<plural>/sort', endpoint='extra_winning_sort')
    def extra_winning_sort(plural):
        cat = _cat_of(plural)
        if cat:
            _ls.sort_rounds(cat, _json_body(allow_list=True))
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.put('/m/activity/winning/<plural>/status', endpoint='extra_winning_pause')
    def extra_winning_pause(plural):
        cat = _cat_of(plural)
        body = _json_body()
        if cat and body.get('id'):
            _ls.set_paused(cat, body['id'], str(body.get('isPaused')) == '1')
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.route('/m/activity/winning/<plural>/prize',
               methods=['GET', 'POST', 'PUT', 'DELETE'], endpoint='extra_winning_prize')
    def extra_winning_prize(plural):
        """奖品编辑器的暂存池（按轮次分桶，保存轮次时并入 payload）。

        判据：POST 一条奖品 → GET（带 identify/hudongId）能读到同一 id；
        保存轮次时未带奖品字段也能从暂存并入 winningPrizeList。
        反例：GET 恒回 [] 且 POST 只编造 id —— 「添加奖品」后列表弹回空，
        页面校验「请配置奖品列表」永不消，主保存请求永远发不出去。
        """
        base = '/m/activity/winning/%s' % plural
        if request.method == 'GET':
            rid = (request.args.get('identify') or request.args.get('hudongId')
                   or request.args.get('roundId') or request.args.get('lotteryId'))
            if rid:
                cat = _cat_of(plural)
                rd = _ls.get_round(cat, rid) if cat else None
                rows = list((rd or {}).get('winningPrizeList') or [])
                seen = {str(r.get('id')) for r in rows}
                for r in _stash_get(base, rid):
                    if str(r.get('id')) not in seen:
                        rows.append(r)
                return _reply({'status': 'ok', 'message': '',
                               'data': rows}, request.path)
            return _reply({'status': 'ok', 'message': '',
                           'data': _stash_get(base)}, request.path)
        body = _json_body()
        if request.method in ('POST', 'PUT'):
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            body.setdefault('tradeNo', 'O%s%06d' % (time.strftime('%y%m%d%H%M%S'),
                                                   int(time.time() * 1000) % 1000000))
            body.setdefault('lastNum', body.get('num', 0))
            _prize_upsert(base, body)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': body}, request.path)
        _prize_delete(base, body)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # routes.py 先注册的 GET 桩会遮蔽同名补充路由（Werkzeug 同路径同方法取先注册者），
    # 这里把已注册规则的 view_function 就地换成实时实现。
    def _override_get(path, fn):
        for rule in app.url_map.iter_rules():
            if rule.rule == path and 'GET' in (rule.methods or ()):
                app.view_functions[rule.endpoint] = fn

    _override_get('/m/activity/winning/dices', lambda: extra_winning_rounds('dices'))

    return SimpleNamespace(cat_of=_cat_of, json_body=_json_body,
                           override_get=_override_get)
