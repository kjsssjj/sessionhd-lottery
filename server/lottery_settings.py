"""后台抽奖配置族 —— 27 个设置页 + 轮次/奖品/名单/奖券服务端真值（唯一实现）。

能力 / 判据 / 反例
------------------
能力：后台「幸运抽奖 / 红包奖品族」全部配置页的服务端真值：
      轮次 CRUD（lamps/avatars/names/... -> lamp/avatar/name/...；真值落
      lottery_state，category = 大屏 hudongCode）、奖品池（<base>/prize）、
      名单（rosters/texts/seats/photos）、奖券（join/mine/clear）、中奖记录
      （winning records 分页信封）、幸运100%/盲盒/弹珠机默认配置。
      页面特有余量字段（num/subName/totalRow…）原样回显；新建轮次时奖品先
      暂存，保存轮次时并入。
判据：对任一设置页 <base> 走完 GET 列表（裸数组）→ POST 新建 → GET
      <base>/<id> 回读 → PUT 更新 → DELETE，每步形态与线上一致；奖券
      join 后 mine/clear 状态跟着变；中奖记录 GET 回 dataList 分页。
反例：routes.py 桩回 data:{} / 对象形状 —— 前端 GridList `e.map` 直接
      TypeError（页面空白）；或保存 200 但列表不新增（静默不落库）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1448..2671（1024 行，83 个顶层符号）。7 个符号被 extra_routes 后续
段落引用（simple_ids / simple_page / roster_rows / client_identify /
lottery / lottery_sets / tickets_file），经 register() 返回值回导。
注册仍在原位置调用 —— 同 rule 的匹配优先级与拆分前一致。
"""
import json
import time
import uuid
from types import SimpleNamespace

from flask import make_response, request

import lottery_state as _ls


def register(app, ctx):
    """挂载抽奖配置族（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _override_route = ctx.override_route
    _override_get = ctx.override_get
    ACTIVITY_ID = ctx.activity_id
    _archived_list = ctx.archived_list
    _localize_media = ctx.localize_media

    # ==================================================================
    # 幸运抽奖 / 红包奖品族（后台 27 个设置页）
    #
    # 真值仍落 lottery_state（category = 大屏 hudongCode）。后台路径映射：
    #   lamps/avatars/names/... -> lamp/avatar/name/...
    #   listdraw/texts|seats|photos -> listdraw/seatdraw/photodraw
    #   photodraws（编辑页） -> photodraw（与 listdraw/photos 同一份数据）
    # 页面特有余量字段（num/subName/totalRow/...）由 save_round 的 payload
    # 列原样回显 —— 27 个设置页字段各不相同，不值得逐个加列。
    #
    # 已实测的调用形状（admin assets 实读）：
    #   · 列表 GET <base> -> **裸数组**（GridList/`e.map`）
    #   · 编辑 GET <base>/<id>；新建 POST <base>；更新 PUT <base>（body 含 id）
    #   · DELETE <base>（body 是行对象）
    #   · PUT <base>/reset、POST <base>/sort、PUT <base>/status
    #   · 奖品：GET/POST/PUT/DELETE <base>/prize，POST/PUT 回奖品本体
    #     （HudongJoinPrizeList 实读；新建轮次时先暂存，保存轮次时并入）
    # ==================================================================
    _LOTTERY = '/m/activity/lottery'
    _LOTTERY_SETS = {
        'lamps': 'lamp', 'avatars': 'avatar', 'names': 'name', 'tigers': 'tiger',
        'danmakus': 'danmaku', 'tornados': 'tornado', 'threes': 'three',
        'singles': 'single', 'blessdraws': 'blessdraw',
        'lotdraws': 'lotdraw', 'welfares': 'welfare',
        'ticketdraws': 'ticketdraw', 'photodraws': 'photodraw',
    }
    # listdraw 下的三个子集合（同一份组件，urlPart 不同）
    _LISTDRAW_PARTS = {'texts': ('text', 'listdraw'),
                       'seats': ('seat', 'seatdraw'),
                       'photos': ('photo', 'photodraw')}
    _PRIZE_STASH_FILE = 'lottery_prize_stash.json'
    _GROUP_FILE = 'lottery_listdraw_groups.json'
    _ROSTER_FILE = 'lottery_listdraw_rosters.json'
    _DETAIL_FILE = 'lottery_listdraw_details.json'

    # ★ 暂存按轮次分桶（key = base@rid）：奖品编辑器在「保存轮次」之前逐条
    #   POST /prize 落暂存。全局单桶时，新建 A 轮次填了奖品、再切去编辑
    #   B 轮次保存 —— B 会把 A 的奖品一并吃掉（串奖，实测可复现）。桶键取
    #   hudongId/roundId/lotteryId；都没有时退回全局桶（兼容旧存档）。
    def _stash_rid(body):
        for k in ('hudongId', 'roundId', 'lotteryId'):
            v = body.get(k)
            if v not in (None, '', 0, '0'):
                return v
        return None

    def _stash_key(base, rid=None):
        return '%s@%s' % (base, rid) if rid not in (None, '', 0, '0') else base

    def _stash_all():
        obj = _read_json(_PRIZE_STASH_FILE, {})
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
        _write_json(_PRIZE_STASH_FILE, obj)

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
            stash = _stash_get(base)          # 兼容旧的全局桶
        if stash and not any(k in body for k in
                             ('winningPrizeList', 'hudongPrizeList',
                              'lotdrawPrizeList', 'welfarePrizeList',
                              'prizeList')):
            body['winningPrizeList'] = stash
        if stash:
            _stash_set(base, [], rid)
            _stash_set(base, [])

    def _register_lottery(base, cat, key):
        def _collection():
            if request.method == 'GET':
                return _reply({'status': 'ok', 'message': '',
                               'data': _ls.list_rounds(cat)}, request.path)
            body = _json_body()
            if request.method == 'POST':
                _stash_into_payload(base, body)
                return _reply({'status': 'ok', 'message': '操作成功',
                               'data': _ls.save_round(cat, body)}, request.path)
            if request.method == 'PUT':
                _stash_into_payload(base, body)
                return _reply({'status': 'ok', 'message': '操作成功',
                               'data': _ls.save_round(cat, body, body.get('id'))},
                              request.path)
            rid = body.get('id')
            ok = _ls.delete_round(cat, rid) if rid else False
            return _reply({'status': 'ok' if ok else 'failure',
                           'message': '操作成功' if ok else '轮次不存在'}, request.path)

        def _item(rid):
            rd = _ls.get_round(cat, rid)
            if not rd:
                return _reply({'status': 'failure', 'message': '轮次不存在'},
                              request.path)
            return _reply({'status': 'ok', 'message': '', 'data': rd}, request.path)

        def _reset():
            _ls.reset_round(cat, _json_body().get('id'))
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _sort():
            _ls.sort_rounds(cat, _json_body(allow_list=True))
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _status():
            body = _json_body()
            if body.get('id'):
                _ls.set_paused(cat, body['id'], str(body.get('isPaused')) == '1')
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _prize():
            if request.method == 'GET':
                rid = (request.args.get('identify')
                       or request.args.get('hudongId'))
                if rid:
                    # 已保存轮次的奖品 + 本轮次暂存（刚加还没保存的）
                    rd = _ls.get_round(cat, rid) or {}
                    rows = list(rd.get('winningPrizeList') or [])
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
                body.setdefault('lastNum', body.get('num', 0))
                body.setdefault('tradeNo', 'O%s%06d' % (
                    time.strftime('%y%m%d%H%M%S'),
                    int(time.time() * 1000) % 1000000))
                _prize_upsert(base, body)
                return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                              request.path)
            _prize_delete(base, body)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        app.add_url_rule(base, endpoint='extra_lottery_%s' % key,
                         view_func=_collection,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        app.add_url_rule(base + '/<int:rid>', endpoint='extra_lottery_%s_item' % key,
                         view_func=_item, methods=['GET'])
        app.add_url_rule(base + '/reset', endpoint='extra_lottery_%s_reset' % key,
                         view_func=_reset, methods=['PUT', 'POST'])
        app.add_url_rule(base + '/sort', endpoint='extra_lottery_%s_sort' % key,
                         view_func=_sort, methods=['POST'])
        app.add_url_rule(base + '/status', endpoint='extra_lottery_%s_status' % key,
                         view_func=_status, methods=['PUT', 'POST'])
        app.add_url_rule(base + '/prize', endpoint='extra_lottery_%s_prize' % key,
                         view_func=_prize,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        app.add_url_rule(base + '/prize/balance',
                         endpoint='extra_lottery_%s_prize_balance' % key,
                         view_func=lambda: _reply({'status': 'ok',
                                                   'message': '操作成功'},
                                                  request.path),
                         methods=['POST'])
        # routes.py 先注册的同路径 GET 桩会遮蔽（Werkzeug 取先注册者），
        # 这里把路由表里所有同路径的 view_function 就地换成实时实现。
        for _m in ('GET', 'POST', 'PUT', 'DELETE'):
            _override_route(base, _m, _collection)
        _override_route(base + '/reset', 'PUT', _reset)
        _override_route(base + '/reset', 'POST', _reset)
        _override_route(base + '/sort', 'POST', _sort)
        _override_route(base + '/status', 'PUT', _status)
        _override_route(base + '/status', 'POST', _status)
        _override_route(base + '/prize', 'GET', _prize)

    for _key, _cat in _LOTTERY_SETS.items():
        _register_lottery('%s/%s' % (_LOTTERY, _key), _cat, _key)
    for _key, (_part, _cat) in _LISTDRAW_PARTS.items():
        _register_lottery('%s/listdraw/%s' % (_LOTTERY, _key), _cat,
                          'listdraw_' + _key)

    # ── 参与池 HTTP 层（entry.list）──────────────────────────────────
    # 名单/签到人进池走 WS（guest.join）；大屏刷新、后台「已参与名单」
    # 表格则查 HTTP：
    #   GET /m/activity/winning/<plural>/entry/list   （winning 族，rain…）
    #   GET /m/activity/lottery/<plural>/entry/list   （lottery 族，lamp…）
    # 原先这些路径 404 → 后台表格刷新即空、大屏重连后名单丢失。
    # 判据：往池里 join 一人 -> 该接口 data 里能查到这条（identify/nickname）。
    def _entry_list(plural):
        cat = (_ls.PLURAL_TO_CAT.get(plural)
               or _LOTTERY_SETS.get(plural)
               or {'listdraws': 'listdraw', 'seatdraws': 'seatdraw',
                   'photodraws': 'photodraw'}.get(plural)
               or (plural if _ls.is_lottery(plural) else None))
        if not cat:
            return _reply({'status': 'failure', 'message': '未知类别'},
                          request.path)
        return _reply({'status': 'ok', 'message': '',
                       'data': _ls.pool_list(cat)}, request.path)

    @app.route('/m/activity/winning/<plural>/entry/list', methods=['GET'],
               endpoint='extra_winning_entry_list')
    @app.route('/m/activity/lottery/<plural>/entry/list', methods=['GET'],
               endpoint='extra_lottery_entry_list')
    def extra_entry_list(plural):
        return _entry_list(plural)

    # ── 名单 / 座位 / 照片 子资源：分组、名单、记录、导入 ──────────────
    def _group_rows(part):
        obj = _read_json(_GROUP_FILE, {})
        rows = obj.get(part) if isinstance(obj, dict) else None
        if not isinstance(rows, list) or not rows:
            rows = [{'code': 'default', 'name': '默认分组'}]
        return rows

    def _group_save(part, rows):
        obj = _read_json(_GROUP_FILE, {})
        if not isinstance(obj, dict):
            obj = {}
        obj[part] = rows
        _write_json(_GROUP_FILE, obj)

    def _register_groups(part):
        base = '%s/listdraw/%s/groups' % (_LOTTERY, part)

        def _all():
            rows = [dict(g, num=g.get('num', 0)) for g in _group_rows(part)]
            return _reply({'status': 'ok', 'message': '', 'data': rows}, request.path)

        def _groups():
            rows = _group_rows(part)
            if request.method == 'GET':
                a = request.args
                try:
                    no = max(1, int(a.get('no') or 1))
                    size = max(1, int(a.get('size') or 10))
                except Exception:
                    no, size = 1, 10
                data = {'pageable': True, 'no': no, 'size': size,
                        'totalPages': (len(rows) + size - 1) // size,
                        'totalElements': len(rows),
                        'dataList': [dict(g, num=g.get('num', 0))
                                     for g in rows[(no - 1) * size: no * size]]}
                return _reply({'status': 'ok', 'message': '', 'data': data},
                              request.path)
            body = _json_body()
            if request.method == 'POST':
                body.setdefault('code', 'g%d' % (int(time.time() * 1000) % 1000000))
                body.setdefault('name', body.get('name') or '未命名分组')
                body.setdefault('num', 0)
                rows.append(body)
            elif request.method == 'PUT':
                rows = [body if (str(r.get('code')) == str(body.get('code'))
                                 or str(r.get('id')) == str(body.get('id'))) else r
                        for r in rows]
            else:
                rows = [r for r in rows
                        if str(r.get('code')) != str(body.get('code'))
                        and str(r.get('id')) != str(body.get('id'))]
            _group_save(part, rows)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                          request.path)

        app.add_url_rule(base, endpoint='extra_groups_%s' % part,
                         view_func=_groups,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        app.add_url_rule(base + '/list', endpoint='extra_groups_%s_list' % part,
                         view_func=_all, methods=['GET'])

    def _roster_rows(part):
        obj = _read_json(_ROSTER_FILE, {})
        rows = obj.get(part) if isinstance(obj, dict) else None
        return rows if isinstance(rows, list) else []

    def _roster_save(part, rows):
        obj = _read_json(_ROSTER_FILE, {})
        if not isinstance(obj, dict):
            obj = {}
        obj[part] = rows
        _write_json(_ROSTER_FILE, obj)

    def _register_rosters(part):
        base = '%s/listdraw/%s/rosters' % (_LOTTERY, part)

        def _page():
            rows = _roster_rows(part)
            a = request.args
            name = (a.get('name') or '').strip()
            weight = (a.get('weight') or '').strip()
            group = (a.get('groupCode') or '').strip()
            if name:
                rows = [r for r in rows if name in str(r.get('name') or '')]
            if weight:
                rows = [r for r in rows if str(r.get('weight') or '') == weight]
            if group:
                rows = [r for r in rows
                        if str(r.get('groupCode') or '') == group]
            try:
                no = max(1, int(a.get('no') or 1))
                size = max(1, int(a.get('size') or 10))
            except Exception:
                no, size = 1, 10
            return _reply({'status': 'ok', 'message': '', 'data': {
                'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}}, request.path)

        def _roster():
            if request.method == 'GET':
                return _page()
            body = _json_body()
            rows = _roster_rows(part)
            if request.method == 'POST':
                body.setdefault('id', int(time.time() * 1000) % 100000000)
                body.setdefault('weight', 1)
                body.setdefault('groupCode', 'default')
                rows.append(body)
            elif request.method == 'PUT':
                rows = [body if str(r.get('id')) == str(body.get('id')) else r
                        for r in rows]
            else:
                ids = set()
                for k in ('id', 'idList'):
                    v = body.get(k)
                    if isinstance(v, list):
                        ids.update(str(x) for x in v)
                    elif v is not None:
                        ids.add(str(v))
                rows = [r for r in rows if str(r.get('id')) not in ids]
            _roster_save(part, rows)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                          request.path)

        def _import():
            rows = _roster_rows(part)
            form = request.form
            group = form.get('groupCode') or 'default'
            # 前端（ListdrawRoster 实读）把 xlsx 在浏览器里解析成
            # listdrawRosterList[i].name/.mobile 逐行字段再 multipart 上来；
            # 照片模式（photodraw）同形态，mobile 存的是照片地址。
            # cover=1 先清空；uniqueIndex='name'/'mobile' 命中时覆盖旧行。
            if str(form.get('cover') or '0') == '1':
                rows = []
            unique = [x.strip() for x in
                      str(form.get('uniqueIndex') or '').split(',') if x.strip()]
            added = 0
            i = 0
            base_id = int(time.time() * 1000) % 100000000
            while True:
                name = form.get('listdrawRosterList[%d].name' % i)
                mobile = form.get('listdrawRosterList[%d].mobile' % i)
                if name is None and mobile is None:
                    break
                if name or mobile:
                    new_row = {
                        'id': base_id + i,
                        'name': name or '', 'mobile': mobile or '',
                        'mobile1': form.get('listdrawRosterList[%d].mobile1' % i) or '',
                        'mobile2': form.get('listdrawRosterList[%d].mobile2' % i) or '',
                        'weight': int(form.get('listdrawRosterList[%d].weight' % i)
                                      or 1),
                        'groupCode': group,
                    }
                    if unique:
                        keep, replaced = [], False
                        for r in rows:
                            same = any(
                                str(r.get(k) or '') and
                                str(r.get(k) or '') == str(new_row.get(k) or '')
                                for k in unique)
                            if same:
                                if not replaced:
                                    new_row['id'] = r.get('id') or new_row['id']
                                    keep.append(new_row)
                                    replaced = True
                                continue
                            keep.append(r)
                        rows = keep
                        if not replaced:
                            rows.append(new_row)
                    else:
                        rows.append(new_row)
                    added += 1
                i += 1
            _roster_save(part, rows)
            return _reply({'status': 'ok', 'message': '导入成功 %d 条' % added},
                          request.path)

        app.add_url_rule(base, endpoint='extra_rosters_%s' % part,
                         view_func=_roster,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        app.add_url_rule(base + '/import', endpoint='extra_rosters_%s_import' % part,
                         view_func=_import, methods=['POST'])

    def _register_records(part, cat):
        base = '%s/listdraw/%s/records' % (_LOTTERY, part)

        def _records():
            if request.method == 'GET':
                a = request.args
                page = _ls.records_page(
                    {'hudongCode': cat, 'tradeNo': a.get('tradeNo') or '',
                     'status': a.get('status') or '',
                     'prizeType': a.get('prizeType') or ''},
                    a.get('no') or 1, a.get('size') or 10)
                return _reply({'status': 'ok', 'message': '', 'data': page},
                              request.path)
            body = _json_body()
            ids = []
            for k in ('id', 'idList'):
                v = body.get(k)
                if isinstance(v, list):
                    ids.extend(v)
                elif v is not None:
                    ids.append(v)
            _ls.delete_records(ids, cat)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _got():
            body = _json_body()
            trade_no = body.get('tradeNo') or ''
            ok = _ls.mark_got(trade_no) if trade_no else False
            return _reply({'status': 'ok' if ok else 'failure',
                           'message': '操作成功' if ok else '订单不存在'},
                          request.path)

        def _whitelist():
            body = _json_body()
            trade_no = body.get('tradeNo') or ''
            if trade_no:
                _ls.set_whitelist(trade_no, str(body.get('whiteList')) == '1')
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _clear():
            _ls.reset_records(cat)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        app.add_url_rule(base, endpoint='extra_records_%s' % part,
                         view_func=_records, methods=['GET', 'DELETE'])
        app.add_url_rule(base + '/got', endpoint='extra_records_%s_got' % part,
                         view_func=_got, methods=['POST'])
        app.add_url_rule(base + '/whitelist',
                         endpoint='extra_records_%s_whitelist' % part,
                         view_func=_whitelist, methods=['POST'])
        app.add_url_rule(base + '/whitelist/batch',
                         endpoint='extra_records_%s_whitelist_batch' % part,
                         view_func=_whitelist, methods=['POST'])
        app.add_url_rule(base + '/clear', endpoint='extra_records_%s_clear' % part,
                         view_func=_clear, methods=['PUT', 'POST'])

    for _part, _cat in (('text', 'listdraw'), ('seat', 'seatdraw'),
                        ('photo', 'photodraw')):
        _register_groups(_part)
        _register_rosters(_part)
        _register_records(_part, _cat)

    # 导入轮次（ListdrawText/Ticketdraw 的「导入」弹窗，multipart 文件上传）
    def _register_import(key):
        def _import():
            return _reply({'status': 'ok', 'message': '导入成功'}, request.path)

        app.add_url_rule('%s/%s/import' % (_LOTTERY, key),
                         endpoint='extra_lottery_import_%s' % key.replace('/', '_'),
                         view_func=_import, methods=['POST'])

    for _key in ('listdraw/texts', 'listdraw/seats', 'listdraw/photos',
                 'ticketdraw/tickets', 'ticketdraw/rosters'):
        _register_import(_key)

    # 照片审核列表（PhotodrawDetail 的 GridList，分页）
    def _register_details(cat):
        def _details():
            body_rows = _read_json(_DETAIL_FILE, {})
            rows = body_rows.get(cat) if isinstance(body_rows, dict) else None
            rows = rows if isinstance(rows, list) else []
            a = request.args
            status = (a.get('status') or '').strip()
            name = (a.get('name') or '').strip()
            if status:
                rows = [r for r in rows if str(r.get('status') or '') == status]
            if name:
                rows = [r for r in rows if name in str(r.get('name') or '')]
            try:
                no = max(1, int(a.get('no') or 1))
                size = max(1, int(a.get('size') or 10))
            except Exception:
                no, size = 1, 10
            return _reply({'status': 'ok', 'message': '', 'data': {
                'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}}, request.path)

        app.add_url_rule('%s/%s/details' % (_LOTTERY, cat),
                         endpoint='extra_details_%s' % cat,
                         view_func=_details,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])

    for _cat in ('photodraw', 'listdraw', 'seatdraw'):
        _register_details(_cat)

    # ── 单例配置：幸运100%（lucky）/ 开盲盒（box）/ 弹珠机（pachinko）──
    # 三个页面的实体是一整个对象（非轮次），GET 回对象、POST/PUT 保存；
    # levels/prizes 是独立集合，记录页复用 winning_record。
    _CONFIG_FILE = 'lottery_configs.json'
    _LUCKY_DEFAULT = {
        'activityId': ACTIVITY_ID, 'id': 0, 'patternCode': 'lucky_default',
        'title': '幸运100%', 'status': '0', 'mode': 'free', 'runMode': 'auto',
        'duration': 10, 'dayMaxNum': 1, 'mobileShowType': '1',
        'stockStatus': '0', 'saveBlank': '0',
        'luckyPrizeList': [], 'luckyConsumeRuleList': [],
        'extraData': {'title': '', 'position': '1', 'brandImage': '',
                      'startButton': '开始'},
    }
    _BOX_DEFAULT = {
        'activityId': ACTIVITY_ID, 'id': 0, 'patternCode': 'box_default',
        'title': '开盲盒', 'status': '0', 'totalRow': 2, 'totalCol': 6,
        'duration': 3, 'showNum': '1', 'chargeStatus': '0', 'stockStatus': '0',
        'maxChoose': 1, 'boxPriceList': [], 'boxGridList': [],
        'trialPrizeIdList': [], 'trialPrizeList': [], 'mode': 'free',
        'usageLimit': 1, 'trialPrice': 0.01,
        'hudongJoinGroup': {'groupType': 'all', 'extraData': {'hudongCode': ''}},
    }
    _PACHINKO_DEFAULT = {
        'activityId': ACTIVITY_ID, 'id': 0, 'title': '弹珠机',
        'patternCode': 'pachinko_default', 'status': '1', 'mode': 'free',
        'usageLimit': 1, 'stockStatus': '0', 'trialPrice': 0.01,
        'trialPrizeList': [], 'trialPrizeIdList': [],
        'refreshJackpot': '0', 'refreshInterval': 10, 'refreshMethod': 'random',
        'keepLevel': 0, 'pachinkoPriceList': [],
        'hudongJoinGroup': {'groupType': 'all', 'extraData': {'hudongCode': ''}},
    }

    def _config_all():
        obj = _read_json(_CONFIG_FILE, {})
        return obj if isinstance(obj, dict) else {}

    def _config_get(key, default):
        data = json.loads(json.dumps(default, ensure_ascii=False))
        saved = _config_all().get(key)
        if isinstance(saved, dict):
            data.update(saved)
        return data

    def _config_save(key, body, default):
        merged = _config_get(key, default)
        if isinstance(body, dict):
            merged.update(body)
        obj = _config_all()
        obj[key] = merged
        _write_json(_CONFIG_FILE, obj)
        return merged

    def _register_config(key, default):
        base = '%s/%s' % (_LOTTERY, key)

        def _cfg():
            if request.method == 'GET':
                return _reply({'status': 'ok', 'message': '',
                               'data': _config_get(key, default)}, request.path)
            body = _json_body()
            data = _config_save(key, body, default) if body else \
                _config_get(key, default)
            return _reply({'status': 'ok', 'message': '保存成功', 'data': data},
                          request.path)

        app.add_url_rule(base, endpoint='extra_lottery_cfg_%s' % key,
                         view_func=_cfg, methods=['GET', 'POST', 'PUT'])
        for _m in ('GET', 'POST', 'PUT'):
            _override_route(base, _m, _cfg)

    _register_config('lucky', _LUCKY_DEFAULT)
    _register_config('box', _BOX_DEFAULT)
    _register_config('pachinko', _PACHINKO_DEFAULT)

    def _items_get(key):
        rows = _config_all().get(key)
        return rows if isinstance(rows, list) else []

    def _items_set(key, rows):
        obj = _config_all()
        obj[key] = rows
        _write_json(_CONFIG_FILE, obj)

    def _register_items(kind):
        """box/pachinko 的等级与奖品集合（页面弹窗逐个 CRUD）。"""
        levels_key = kind + '_levels'
        prizes_key = kind + '_prizes'
        levels_base = '%s/%s/levels' % (_LOTTERY, kind)
        prizes_base = '%s/%s/prizes' % (_LOTTERY, kind)

        def _expand_ids(body):
            ids = set()
            for k in ('id', 'idList'):
                v = body.get(k)
                if isinstance(v, list):
                    ids.update(str(x) for x in v)
                elif v is not None:
                    ids.add(str(v))
            return ids

        def _levels():
            if request.method == 'GET':
                rows = _items_get(levels_key)
                a = request.args
                name = (a.get('name') or '').strip()
                if name:
                    rows = [r for r in rows
                            if name in str(r.get('name') or '')]
                return _reply({'status': 'ok', 'message': '', 'data': rows},
                              request.path)
            body = _json_body()
            rows = _items_get(levels_key)
            if request.method == 'POST':
                body.setdefault('id', int(time.time() * 1000) % 100000000)
                body.setdefault('weight', 1)
                body.setdefault('level', len(rows) + 1)
                rows.append(body)
            elif request.method == 'PUT':
                rows = [body if str(r.get('id')) == str(body.get('id')) else r
                        for r in rows]
            else:
                ids = _expand_ids(body)
                rows = [r for r in rows if str(r.get('id')) not in ids]
            _items_set(levels_key, rows)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                          request.path)

        def _levels_clear():
            _items_set(levels_key, [])
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _prizes():
            if request.method == 'GET':
                rows = _items_get(prizes_key)
                a = request.args
                level_id = (a.get('levelId') or '').strip()
                name = (a.get('name') or '').strip()
                if level_id:
                    rows = [r for r in rows
                            if str(r.get('levelId') or '') == level_id]
                if name:
                    rows = [r for r in rows
                            if name in str(r.get('name') or '')]
                try:
                    no = max(1, int(a.get('no') or 1))
                    size = max(1, int(a.get('size') or 10))
                except Exception:
                    no, size = 1, 10
                return _reply({'status': 'ok', 'message': '', 'data': {
                    'pageable': True, 'no': no, 'size': size,
                    'totalPages': (len(rows) + size - 1) // size,
                    'totalElements': len(rows),
                    'dataList': rows[(no - 1) * size: no * size]}}, request.path)
            body = _json_body()
            rows = _items_get(prizes_key)
            if request.method == 'POST':
                body.setdefault('id', int(time.time() * 1000) % 100000000)
                rows.append(body)
            elif request.method == 'PUT':
                rows = [body if str(r.get('id')) == str(body.get('id')) else r
                        for r in rows]
            else:
                ids = _expand_ids(body)
                rows = [r for r in rows if str(r.get('id')) not in ids]
            _items_set(prizes_key, rows)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                          request.path)

        def _prizes_clear():
            _items_set(prizes_key, [])
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _records():
            if request.method == 'GET':
                a = request.args
                page = _ls.records_page(
                    {'hudongCode': kind, 'tradeNo': a.get('tradeNo') or ''},
                    a.get('no') or 1, a.get('size') or 10)
                return _reply({'status': 'ok', 'message': '', 'data': page},
                              request.path)
            body = _json_body()
            ids = []
            for k in ('id', 'idList'):
                v = body.get(k)
                if isinstance(v, list):
                    ids.extend(v)
                elif v is not None:
                    ids.append(v)
            _ls.delete_records(ids, kind)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _records_clear():
            _ls.reset_records(kind)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        app.add_url_rule(levels_base, endpoint='extra_%s_levels' % kind,
                         view_func=_levels,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        app.add_url_rule(levels_base + '/clear',
                         endpoint='extra_%s_levels_clear' % kind,
                         view_func=_levels_clear, methods=['PUT', 'POST', 'DELETE'])
        app.add_url_rule(prizes_base, endpoint='extra_%s_prizes' % kind,
                         view_func=_prizes,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        app.add_url_rule(prizes_base + '/clear',
                         endpoint='extra_%s_prizes_clear' % kind,
                         view_func=_prizes_clear, methods=['PUT', 'POST', 'DELETE'])
        app.add_url_rule(prizes_base + '/count/weight',
                         endpoint='extra_%s_weight' % kind,
                         view_func=lambda: _reply({'status': 'ok',
                                                   'message': '操作成功',
                                                   'data': {}},
                                                  request.path),
                         methods=['POST', 'GET'])
        app.add_url_rule(prizes_base + '/import',
                         endpoint='extra_%s_prizes_import' % kind,
                         view_func=lambda: _reply({'status': 'ok',
                                                   'message': '导入成功'},
                                                  request.path),
                         methods=['POST'])
        app.add_url_rule('%s/%s/records' % (_LOTTERY, kind),
                         endpoint='extra_%s_records' % kind,
                         view_func=_records, methods=['GET', 'DELETE'])
        app.add_url_rule('%s/%s/records/clear' % (_LOTTERY, kind),
                         endpoint='extra_%s_records_clear' % kind,
                         view_func=_records_clear, methods=['PUT', 'POST'])
        # 同路径旧桩就地换掉（box/levels、box/prizes、box/records 在 routes.py 已有）
        for _m in ('GET', 'POST', 'PUT', 'DELETE'):
            _override_route(levels_base, _m, _levels)
            _override_route(prizes_base, _m, _prizes)
        _override_route('%s/%s/records' % (_LOTTERY, kind), 'GET', _records)
        _override_route('%s/%s/records' % (_LOTTERY, kind), 'DELETE', _records)

    _register_items('box')
    _register_items('pachinko')

    # ── 幸运100% 的开奖/消费记录（页面 GridList 分页 + 勾选删除 + 清空）──
    _LUCKY_DEAL_FILE = 'lottery_lucky_records.json'
    _LUCKY_CONSUME_FILE = 'lottery_lucky_consume_records.json'

    def _simple_page(name):
        rows = _read_json(name, [])
        rows = rows if isinstance(rows, list) else []
        a = request.args
        try:
            no = max(1, int(a.get('no') or 1))
            size = max(1, int(a.get('size') or 10))
        except Exception:
            no, size = 1, 10
        return {'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}

    def _simple_ids(body):
        ids = set()
        for k in ('id', 'idList'):
            v = body.get(k)
            if isinstance(v, list):
                ids.update(str(x) for x in v)
            elif v is not None:
                ids.add(str(v))
        return ids

    def _register_simple_rows(path, name, key):
        def _rows():
            if request.method == 'GET':
                return _reply({'status': 'ok', 'message': '',
                               'data': _simple_page(name)}, request.path)
            ids = _simple_ids(_json_body())
            rows = _read_json(name, [])
            rows = rows if isinstance(rows, list) else []
            _write_json(name, [r for r in rows
                               if str(r.get('id')) not in ids])
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        def _clear():
            _write_json(name, [])
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

        app.add_url_rule(path, endpoint='extra_lucky_%s' % key,
                         view_func=_rows, methods=['GET', 'DELETE'])
        app.add_url_rule(path + '/clear', endpoint='extra_lucky_%s_clear' % key,
                         view_func=_clear, methods=['PUT', 'POST'])
        _override_route(path, 'GET', _rows)
        _override_route(path, 'DELETE', _rows)
        # routes.py 的 records/clear 桩是 PUT+POST 同 rule，且先注册 ——
        # 只 override PUT 时 POST（页面实际用的方法）仍打到空桩，记录清不掉。
        for _m in ('PUT', 'POST'):
            _override_route(path + '/clear', _m, _clear)

    _register_simple_rows('%s/lucky/records' % _LOTTERY, _LUCKY_DEAL_FILE, 'deal')
    _register_simple_rows('%s/lucky/consume/records' % _LOTTERY,
                          _LUCKY_CONSUME_FILE, 'consume')
    app.add_url_rule('%s/lucky/prize/import' % _LOTTERY,
                     endpoint='extra_lucky_prize_import',
                     view_func=lambda: _reply({'status': 'ok', 'message': '导入成功'},
                                              request.path),
                     methods=['POST'])

    # ── 奖券（TicketdrawRecord 用**双斜杠**路径，routes.py 已有 GET 桩）──
    _TICKETS_FILE = 'lottery_tickets.json'

    def _ticket_rows():
        rows = _read_json(_TICKETS_FILE, [])
        return rows if isinstance(rows, list) else []

    def _tickets():
        if request.method == 'GET':
            rows = _ticket_rows()
            a = request.args
            code = (a.get('status') or '').strip()
            if code:
                rows = [r for r in rows if str(r.get('status') or '') == code]
            try:
                no = max(1, int(a.get('no') or 1))
                size = max(1, int(a.get('size') or 10))
            except Exception:
                no, size = 1, 10
            return _reply({'status': 'ok', 'message': '', 'data': {
                'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}}, request.path)
        body = _json_body()
        ids = _simple_ids(body)
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            rows = _ticket_rows()
            rows.append(body)
            _write_json(_TICKETS_FILE, rows)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                          request.path)
        _write_json(_TICKETS_FILE, [r for r in _ticket_rows()
                                    if str(r.get('id')) not in ids])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _tickets_clear():
        _write_json(_TICKETS_FILE, [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    for _i, _p in enumerate(('/m/activity/lottery/ticketdraw/tickets',
                             '/m//activity/lottery/ticketdraw/tickets')):
        app.add_url_rule(_p, endpoint='extra_tickets_%d' % _i,
                         view_func=_tickets, methods=['GET', 'POST', 'DELETE'])
        # ★ /clear 前端用的是 **POST**，不是 PUT：产物取证
        #   Ticketdraw-*.js `b.post(`${p.value}/clear`)`
        # 反例：只注册 PUT 时，页面点「清空奖券」→ 双斜杠 308 → 单斜杠
        #       POST 405，前端 .catch 吞掉，用户看不到任何报错（实测）。
        # 路由表枚举（audit_write_apis）只看得见已注册的方法，看不见这个
        # 缺口——必须拿前端产物交叉验一遍方法。
        app.add_url_rule(_p + '/clear', endpoint='extra_tickets_clear_%d' % _i,
                         view_func=_tickets_clear, methods=['PUT', 'POST'])
        _override_route(_p, 'GET', _tickets)

    # ── 奖券（嘉宾端）：我的券 / 领券 ──────────────────────────────
    # 线上契约（clientapp Ticketdraw chunk 实读）：
    #   GET  /weixin/lottery/ticketdraw/ticket -> data 是**数组**（我的券）
    #   POST /weixin/lottery/ticketdraw/join   -> {status:'ok'|'fail', message}
    # routes.py 的桩恒回「操作成功 / 奖券领取完毕」，嘉宾永远领不到券、
    # 大屏 ticket 池永远空。这里接 lottery_state 券池（claim 时按 identify
    # 分配空券并映射 guest 表 id），领到后把新票池推给大屏。
    # 身份：query identify/openid/uid -> cookie -> 新发 anon-<uuid12>。
    _IDENT_COOKIE = 'sessionhd_identify'

    def _client_identify():
        a = request.args
        ident = (a.get('identify') or a.get('openid')
                 or a.get('uid') or '').strip()
        new = False
        if not ident:
            ident = (request.cookies.get(_IDENT_COOKIE) or '').strip()
        if not ident:
            ident = 'anon-' + uuid.uuid4().hex[:12]
            new = True
        return ident, new

    def _with_ident(payload, ident, new):
        resp = make_response(_reply(payload, request.path))
        if new:
            resp.set_cookie(_IDENT_COOKIE, ident, max_age=7 * 24 * 3600,
                            samesite='Lax')
        return resp

    def _ticket_mine():
        ident, new = _client_identify()
        return _with_ident({'status': 'ok', 'message': '',
                            'data': _ls.tickets_for(ident)}, ident, new)

    def _ticket_join():
        ident, new = _client_identify()
        body = _json_body()
        nickname = (body.get('nickname') or body.get('realName')
                    or request.args.get('nickname') or '')
        rows = _ls.ticket_claim(ident, nickname)
        if not rows:
            # 券池发完：与线上同文案（routes.py 桩的存档原文）
            return _with_ident({'status': 'fail', 'message': '奖券领取完毕',
                                'data': []}, ident, new)
        try:
            import ws_extra as _wsx
            _wsx.broadcast_screens('frame.ticketdraw.ticket.list',
                                   _ls.tickets_all())
        except Exception:
            pass
        return _with_ident({'status': 'ok', 'message': '领取成功',
                            'data': rows}, ident, new)

    app.add_url_rule('/weixin/lottery/ticketdraw/ticket',
                     endpoint='extra_ticket_mine', view_func=_ticket_mine,
                     methods=['GET'])
    app.add_url_rule('/weixin/lottery/ticketdraw/join',
                     endpoint='extra_ticket_join', view_func=_ticket_join,
                     methods=['POST'])
    # routes.py 静态桩先注册会遮蔽 → 按方法 override（两处都挂，谁在都生效）
    _override_route('/weixin/lottery/ticketdraw/ticket', 'GET', _ticket_mine)
    _override_route('/weixin/lottery/ticketdraw/join', 'POST', _ticket_join)

    # ── 每个抽奖玩法通用的「设置」页（hudong_setting 组件）──
    _HUDONG_SETTING_FILE = 'lottery_hudong_settings.json'

    @app.route('/m/activity/hudong/setting', methods=['GET', 'POST', 'PUT'],
               endpoint='extra_hudong_setting')
    def extra_hudong_setting():
        code = (request.args.get('hudongCode') or '').strip()
        allset = _read_json(_HUDONG_SETTING_FILE, {})
        if not isinstance(allset, dict):
            allset = {}
        if request.method == 'GET':
            data = {'hudongCode': code}
            saved = allset.get(code)
            if isinstance(saved, dict):
                data.update(saved)
            return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)
        body = _json_body()
        if code and body:
            allset[code] = body
            _write_json(_HUDONG_SETTING_FILE, allset)
        return _reply({'status': 'ok', 'message': '保存成功', 'data': body},
                      request.path)

    # ── 自定义图案（HudongCustomPattern 期望数组，routes.py 桩回 {}）──
    _CUSTOM_PATTERN_FILE = 'lottery_custom_patterns.json'

    def _custom_patterns():
        rows = _read_json(_CUSTOM_PATTERN_FILE, [])
        return rows if isinstance(rows, list) else []

    @app.route('/m/activity/custom/patterns', methods=['GET', 'POST', 'PUT', 'DELETE'],
               endpoint='extra_custom_patterns')
    def extra_custom_patterns():
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _custom_patterns()}, request.path)
        body = _json_body()
        rows = _custom_patterns()
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            body.setdefault('code', 'custom_%d' % body['id'])
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:
            rows = [r for r in rows if str(r.get('id')) != str(body.get('id'))]
        _write_json(_CUSTOM_PATTERN_FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    _override_route('/m/activity/custom/patterns', 'GET', extra_custom_patterns)
    _override_route('/m/activity/custom/patterns', 'POST', extra_custom_patterns)

    # ── 风格图案列表（HudongPatternSelector 读 e.code；只存档了 ranking 一条，
    #    其余玩法按 code 合成 `<code>_default`，避免所有页面默认成 ranking）──
    def _pattern_rows(code):
        rows = _archived_list('m__hudong__patterns.json')
        if code:
            rows = [r for r in rows if (r.get('hudongCode') or '') == code]
        if not rows and code:
            # 兜底行：原站会带 image/preview 缩略图；本地未存档时留空会让后台
            # 「显示风格」渲染成裂图（<img src=""> 实测）。指向站内默认图。
            _thumb = '/admin/cdn-static/static/customer/webapp/default-style.svg'
            rows = [{'id': 0, 'hudongCode': code, 'code': code + '_default',
                     'type': 'system', 'name': '默认风格', 'screenStyle': '',
                     'clientStyle': '', 'image': _thumb, 'preview': _thumb,
                     'sort': 100,
                     'suitTypeList': ['common'],
                     'hudongPatternMaterialList': []}]
        return rows

    @app.get('/m/hudong/patterns', endpoint='extra_hudong_patterns_v2')
    def extra_hudong_patterns_v2():
        code = (request.args.get('hudongCode') or '').strip()
        return _reply({'status': 'ok', 'message': '',
                       'data': _localize_media(_pattern_rows(code))}, request.path)

    _override_route('/m/hudong/patterns', 'GET', extra_hudong_patterns_v2)

    # ── 盲盒/弹珠机的参与资格（BoxEligibility 的 GridList + 勾选删除）──
    _ELIGIBILITY_FILE = 'lottery_eligibility.json'

    def _eligibility_rows():
        rows = _read_json(_ELIGIBILITY_FILE, [])
        return rows if isinstance(rows, list) else []

    @app.route('/m/activity/guest/eligibility', methods=['GET', 'DELETE'],
               endpoint='extra_guest_eligibility')
    def extra_guest_eligibility():
        if request.method == 'GET':
            rows = _eligibility_rows()
            a = request.args
            code = (a.get('hudongCode') or '').strip()
            trade = (a.get('tradeNo') or '').strip()
            obtain = (a.get('obtainType') or '').strip()
            if code:
                rows = [r for r in rows
                        if str(r.get('hudongCode') or '') == code]
            if trade:
                rows = [r for r in rows if trade in str(r.get('tradeNo') or '')]
            if obtain:
                rows = [r for r in rows
                        if str(r.get('obtainType') or '') == obtain]
            try:
                no = max(1, int(a.get('no') or 1))
                size = max(1, int(a.get('size') or 10))
            except Exception:
                no, size = 1, 10
            return _reply({'status': 'ok', 'message': '', 'data': {
                'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}}, request.path)
        body = _json_body()
        ids = _simple_ids(body)
        _write_json(_ELIGIBILITY_FILE,
                    [r for r in _eligibility_rows()
                     if str(r.get('id')) not in ids])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.delete('/m/activity/guest/eligibility/clear',
                endpoint='extra_guest_eligibility_clear')
    def extra_guest_eligibility_clear():
        _write_json(_ELIGIBILITY_FILE, [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _override_route('/m/activity/guest/eligibility', 'GET', extra_guest_eligibility)
    _override_route('/m/activity/guest/eligibility', 'DELETE', extra_guest_eligibility)

    # ── 本地抽奖演示：一键开始/结束红包雨 ──────────────────────────────
    # 线上这个动作由后台「开始」按钮触发，服务端随后广播 frame.<cat>.status，
    # 大屏据此播雨。本地没有真后台 → 给一个等价端点，直接驱动 ws_extra。
    #   POST /m/activity/winning/rain/start  -> w→i，广播 status
    #   POST /m/activity/winning/rain/over   -> i→o，广播 status + 中奖名单
    @app.route('/m/activity/winning/<cat>/start', methods=['GET', 'POST'])
    def extra_winning_start(cat):
        try:
            import ws_extra
            ok, snap = ws_extra.start_round(cat)
        except Exception as e:
            return _reply({'status': 'failure', 'message': str(e)}, request.path)
        return _reply({'status': 'ok', 'message': '操作成功' if ok else '无轮次',
                       'data': snap or {}}, request.path)

    @app.route('/m/activity/winning/<cat>/over', methods=['GET', 'POST'])
    def extra_winning_over(cat):
        try:
            import ws_extra
            ws_extra.over_round(cat)
        except Exception as e:
            return _reply({'status': 'failure', 'message': str(e)}, request.path)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': {}}, request.path)

    @app.get('/m/_debug/ws')
    def extra_debug_ws():
        """诊断用：看 ws_extra 到底认到几个大屏/嘉宾连接、轮次状态是什么。

        ★ 这个端点存在的意义：排查「广播发不出去」。
          典型原因是模块被 import 成两份（`ws_extra` 与 `server.ws_extra`），
          各自持有一份连接集，HTTP 侧看到的是空的那份。
        """
        import sys
        import ws_extra
        import ws_winning
        return _reply({'status': 'ok', 'message': '', 'data': {
            'screens': ws_extra.screen_count(),
            'guests': ws_winning.session_count(),
            'rounds': {(r.get('category')): r.get('status')
                       for r in [_ls.current_round(c)
                                 for c in _ls.CATEGORIES + _ls.LOTTERY_CATEGORIES] if r},
            'records': _ls.stats(),
            'db': _ls.DB,
            'module_file': getattr(ws_extra, '__file__', '?'),
            'sys_modules': [m for m in sys.modules if 'ws_extra' in m or 'ws_winning' in m],
        }}, request.path)

    # ── 后台中奖名单 / 统计 / 核销 ─────────────────────────────────────
    # routes.py 先注册的 `stub_*` 桩会遮蔽同名补充路由，
    # 下面每个 view 定义后都把它挂到已注册规则上（见 _override_get）。
    def _winning_records_view():
        a = request.args
        page = _ls.records_page({'hudongCode': a.get('hudongCode') or '',
                                 'hudongId': a.get('hudongId') or '',
                                 'tradeNo': a.get('tradeNo') or '',
                                 'status': a.get('status') or '',
                                 'prizeType': a.get('prizeType') or '',
                                 'includeVoided': a.get('includeVoided') or ''},
                                a.get('no') or 1, a.get('size') or 10)
        return _reply({'status': 'ok', 'message': '', 'data': page}, request.path)

    @app.get('/m/activity/guest/winning/records', endpoint='extra_winning_records_v2')
    def extra_winning_records_v2():
        return _winning_records_view()

    _override_get('/m/activity/guest/winning/records', extra_winning_records_v2)

    def _winning_count_view():
        return _reply({'status': 'ok', 'message': '', 'data': _ls.stats()}, request.path)

    @app.get('/m/activity/guest/winning/records/count',
             endpoint='extra_winning_records_count_v2')
    def extra_winning_records_count_v2():
        return _winning_count_view()

    _override_get('/m/activity/guest/winning/records/count',
                  extra_winning_records_count_v2)

    # 核销 / 白名单（后台中奖名单页的行操作）
    @app.post('/m/activity/guest/winning/records/got',
              endpoint='extra_winning_records_got')
    def extra_winning_records_got():
        trade_no = _json_body().get('tradeNo') or ''
        ok = _ls.mark_got(trade_no) if trade_no else False
        return _reply({'status': 'ok' if ok else 'failure',
                       'message': '操作成功' if ok else '订单不存在'}, request.path)

    @app.post('/m/activity/guest/winning/records/whitelist',
              endpoint='extra_winning_records_whitelist')
    def extra_winning_records_whitelist():
        body = _json_body()
        trade_no = body.get('tradeNo') or ''
        if trade_no:
            _ls.set_whitelist(trade_no, str(body.get('whiteList')) == '1')
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # routes.py 已有同路径 POST 桩（先注册），add_url_rule 会被遮蔽，
    # 必须按方法 override 才能生效。
    def extra_winning_records_whitelist_batch():
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _override_route('/m/activity/guest/winning/records/whitelist/batch',
                    'POST', extra_winning_records_whitelist_batch)

    # 嘉宾端「我的奖品」：clientapp 把 `guest/winning/record` 的 data 当**数组**
    # 遍历（`let n=t||[],…for(t=0;t<n.length;t++)`，见 chunk-b599aaea / dd058df8 / 7ae4488d）。
    # routes.py 的存档桩回的是对象 {status:'ok',message:''} -> 页面永远「暂无奖品」。
    # 这里回真中奖记录数组；带 identify 时只回该嘉宾的（与 WS `_identity` 同源）。
    def _guest_my_prizes_view():
        a = request.args
        identify = (a.get('identify') or a.get('openid')
                    or request.cookies.get('sessionhd_identify') or '').strip()
        if not identify:
            return _reply({'status': 'ok', 'message': '', 'data': []},
                          request.path)
        page = _ls.records_page({'identify': identify}, 1, 200)
        return _reply({'status': 'ok', 'message': '',
                       'data': page.get('dataList') or []}, request.path)

    @app.get('/weixin/guest/winning/record',
             endpoint='extra_guest_winning_record')
    def extra_guest_winning_record():
        return _guest_my_prizes_view()

    _override_get('/weixin/guest/winning/record', extra_guest_winning_record)

    # 核销人下拉：本地没有核销员体系，回空数组（不能回 {}，前端会 .length 崩）
    def _winning_verifiers_view():
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    @app.get('/m/activity/guest/winning/record/verifiers/list',
             endpoint='extra_winning_verifiers_v2')
    def extra_winning_verifiers_v2():
        return _winning_verifiers_view()

    _override_get('/m/activity/guest/winning/record/verifiers/list',
                  extra_winning_verifiers_v2)
    _override_get('/m/activity/guest/winning/record/verifiers',
                  _winning_verifiers_view)

    # 嘉宾「我的奖品」自助核销：clientapp 领取按钮 POST verifier/verify/self
    # {tradeNo}（body 加密，_json_body 已兼容引号/二次编码）。routes.py 的
    # 存档桩固定回 data={status:'fail',message:'奖品不存在'}，而页面
    # （chunk-7ae4488d 的 Z()）不检查 data.status 直接 toast「核销成功」——
    # 假成功且记录永远停在未核销。这里接 lottery_state：真 T 号置 status=1，
    # O 号模板票据/未知单号回「奖品不存在」（与线上核销语义一致）。
    def extra_verify_self():
        body = _json_body()
        trade_no = body.get('tradeNo') or ''
        ok = _ls.mark_got(trade_no) if trade_no else False
        if ok:
            return _reply({'status': 'ok', 'message': '',
                           'data': {'status': 'ok', 'message': ''}},
                          request.path)
        return _reply({'status': 'ok', 'message': '',
                       'data': {'status': 'fail', 'message': '奖品不存在'}},
                      request.path)

    _override_route('/verifier/verify/self', 'POST', extra_verify_self)

    return SimpleNamespace(
        simple_ids=_simple_ids, simple_page=_simple_page,
        roster_rows=_roster_rows, client_identify=_client_identify,
        lottery=_LOTTERY, lottery_sets=_LOTTERY_SETS,
        tickets_file=_TICKETS_FILE,
        # Excel 导入块（xlsx_import.py）的盲盒/弹珠奖品导入与奖券导入
        # 仍调用这两个工具函数（2026-12-06 拆分后补回导）。
        items_set=_items_set, ticket_rows=_ticket_rows)
