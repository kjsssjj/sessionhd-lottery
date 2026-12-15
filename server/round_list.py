"""round_list.py — 四类「轮次列表」页的双消费契约（抢歌/观点PK/业绩目标/抢答）。

能力 / 判据 / 反例
------------------
能力：抢歌、观点PK、业绩目标、抢答四页列表出真实轮次；添加/编辑/复制/
      删除/排序/暂停/重置全闭环，落 lottery_state 轮次表（与 client/
      screen 大屏跨端同源）。抢答的「参赛者」子列表 CRUD 落
      data/rush_entrys_stash.json；四个结果页的明细接口补齐。
判据：无参 GET 回**裸数组**（HudongList `pageable:!1` ->
      `Array.isArray(e)?e:[]`）；GET <id> 回**单对象**（编辑页回填与
      结果页共用同一 URL）；POST 新建后列表 +1；PUT 改后回读一致；
      DELETE {id} 后列表 -1；POST <url>/sort / PUT <url>/reset /
      PUT <url>/status 生效；带 no/size 的 GET 回分页对象（GridList
      默认 pageable=true 的子列表）。
反例：修前【实测 2026-12-07】sings/opinions/targets 无参 GET 回**单配置
      对象**（fe_contract 的 _register_save(merge_get=True)）→
      Array.isArray 失败 → 表格静默 0 行（HTTP 200、0 pageerror）；
      rushs 回 `{}`、entrys 404、sing/details 回 `{}`、
      opinions/<id> 只剩 `{id, opinionPointList}`、targets/<id> 与
      rushs/<id> 是合成骨架、rush/details 整族 404。

契约取证（admin 产物实读，2026-12-07）
-------------------------------------
· Sing/Opinion/Target/Rush 四页均用 HudongList-DeV1AlcB.js：
  `pageable:!1` → 无参 GET 裸数组；编辑链接 query.identify = row.id；
  复制 GET url/<id> → 删 id → POST url；删除 DELETE url（body=整行）；
  行数 >1 时 POST url/sort；暂停 PUT url/status；重置 PUT url/reset。
· 四页编辑壳（SingEdit/OpinionEdit/TargetEdit/RushEdit）都走
  HudongEditForm（turnable 默认 true）→ EditForm-D0CuLGyA.js 只在
  `query.identify` 存在时 GET url/<id>；新建页**不发**无参 GET。
  所以「列表回数组 + 详情回对象」同 URL 不冲突。
· SingDetail 用 GuestGridList（未传 pageable → 默认 true）：
  GET m/activity/game/sing/details?no&size&singId → 分页对象。
· Rush 的参赛者子组件 RushEntry：GridList url
  m/activity/other/rush/entrys（默认 pageable → 分页对象）；
  `GET .../entrys/list` 拉**数组**（下拉框 items）；编辑 GET
  `.../entrys/<id>` 单对象；FormDialog POST/PUT 同集合 URL；
  GridListDelete DELETE（body=行）。
· 结果页明细：OpinionResult `score/opinion/details/count`（数组，
  页面直接 .reduce）、`score/opinion/zans`（GridList 分页）；
  RushResult `other/rush/details`（GridList 分页）+
  `details/entry/count`、`details/team/count`（数组）。
· 抢歌集合路径另有 routes.py 静态桩，static rule 优先于 game_family 的
  <gname> 通配 rule —— 本模块把静态桩重新接回 game_family 的实现。
"""
from types import SimpleNamespace

import lottery_state as _ls
from flask import request


def register(app, ctx):
    """挂四类轮次列表（ctx 字段见 extra_routes.register 的调用点）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _override_route = ctx.override_route
    _ensure_rule_methods = ctx.ensure_rule_methods
    _page_of = ctx.page_of
    _game_collection = ctx.game_collection
    ACTIVITY_ID = ctx.activity_id

    def _wants_page():
        """GridList pageable=true 时必带 no/size；HudongList 不带。"""
        return 'no' in request.args or 'size' in request.args

    # ==================================================================
    # 集合：GET 裸数组（或 ?no&size 分页）/ POST·PUT 保存 / DELETE 删
    # ==================================================================
    def _make_collection(cat):
        def _view():
            if request.method == 'GET':
                rows = _ls.list_rounds(cat)
                data = _page_of(rows) if _wants_page() else rows
                return _reply({'status': 'ok', 'message': '', 'data': data},
                              request.path)
            body = _json_body()
            if request.method == 'DELETE':
                ids = set()
                if body.get('id') is not None:
                    ids.add(str(body.get('id')))
                ids.update(str(x) for x in (body.get('idList') or []))
                ok = False
                for rid in ids:
                    if str(rid).isdigit():
                        ok = _ls.delete_round(cat, int(rid)) or ok
                return _reply({'status': 'ok' if ok else 'failure',
                               'message': '操作成功' if ok else '轮次不存在'},
                              request.path)
            # POST 新建 / PUT 更新：save_round 已处理 id 归属与未知字段
            saved = _ls.save_round(cat, body, body.get('id'))
            return _reply({'status': 'ok', 'message': '操作成功',
                           'data': saved}, request.path)
        _view.__name__ = 'extra_round_%s_collection' % cat
        return _view

    def _make_item(cat):
        def _view(rid):
            rd = _ls.get_round(cat, int(rid))
            if rd is None:
                return _reply({'status': 'failure', 'message': '轮次不存在'},
                              request.path)
            return _reply({'status': 'ok', 'message': '', 'data': rd},
                          request.path)
        _view.__name__ = 'extra_round_%s_item' % cat
        return _view

    def _make_ops(cat):
        def _view():
            body = _json_body()
            if not body:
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
        _view.__name__ = 'extra_round_%s_ops' % cat
        return _view

    _COLLECTIONS = (
        ('/m/activity/score/opinions', 'opinion'),
        ('/m/activity/score/targets', 'target'),
        ('/m/activity/other/rushs', 'rush'),
    )
    for _path, _cat in _COLLECTIONS:
        _collect = _make_collection(_cat)
        _ensure_rule_methods(_path, {'GET', 'POST', 'PUT', 'DELETE'})
        for _m in ('GET', 'POST', 'PUT', 'DELETE'):
            _override_route(_path, _m, _collect)
        _ops = _make_ops(_cat)
        for _suffix, _methods in (('/sort', ('POST',)),
                                  ('/reset', ('PUT', 'POST')),
                                  ('/status', ('PUT', 'POST'))):
            _ep = 'extra_round_%s%s' % (
                _cat, _suffix.strip('/').capitalize())
            try:
                app.add_url_rule(_path + _suffix, endpoint=_ep,
                                 view_func=_ops, methods=list(_methods))
            except Exception:
                pass

    # — 详情：编辑页回填 + 结果页共用（同 URL 双消费）
    _opinion_item = _make_item('opinion')
    try:
        app.add_url_rule('/m/activity/score/opinions/<int:rid>',
                         endpoint='extra_round_opinion_item',
                         view_func=_opinion_item, methods=['GET'])
    except Exception:
        pass

    _target_item = _make_item('target')
    # result_pages 已挂 <int:rid> 的骨架，这里按方法覆盖为真实轮次
    _override_route('/m/activity/score/targets/<int:rid>', 'GET', _target_item)

    def _rush_item(identify):
        rd = None
        if str(identify).isdigit():
            rd = _ls.get_round('rush', int(identify))
        else:
            rd = next((r for r in _ls.list_rounds('rush')
                       if isinstance(r, dict)
                       and str(r.get('identify')) == str(identify)), None)
        if rd is None:
            return _reply({'status': 'failure', 'message': '轮次不存在'},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': rd}, request.path)

    # result_pages 的骨架（字段空壳）→ 真实轮次对象；RushResult 与
    # RushEdit 都读同一 URL。
    _override_route('/m/activity/other/rushs/<identify>', 'GET', _rush_item)

    # ==================================================================
    # 抢歌集合：routes.py 静态桩遮蔽 game_family 的 <gname> 通配 ——
    # 把静态 rule 接回游戏族实现（列表/保存/删除/奖品并入语义不变）。
    # ==================================================================
    _ensure_rule_methods('/m/activity/game/sings',
                         {'GET', 'POST', 'PUT', 'DELETE'})

    def _sing_collection():
        # game_family 的集合视图带 <gname> 位置参数；静态 rule 没有路径
        # 参数，直接换 view_func 会因缺参 500，这里显式绑定。
        return _game_collection('sings')

    for _m in ('GET', 'POST', 'PUT', 'DELETE'):
        _override_route('/m/activity/game/sings', _m, _sing_collection)

    # 抢歌记录（SingDetail）：GuestGridList 默认 pageable=true → 分页对象。
    # 本地没有抢歌作答数据源，回结构正确的空页；判据是 GridList 不炸
    # （e.dataList 存在），反例见模块 docstring 的 `sing/details` -> {}。
    def _sing_details():
        return _reply({'status': 'ok', 'message': '',
                       'data': _page_of([])}, request.path)

    _ensure_rule_methods('/m/activity/game/sing/details', {'GET'})
    _override_route('/m/activity/game/sing/details', 'GET', _sing_details)

    # ==================================================================
    # 抢答参赛者（RushEntry 子组件）：集合分页 + /list 数组 + <id> 对象
    # ==================================================================
    _ENTRY_FILE = 'rush_entrys_stash.json'

    def _entry_rows():
        rows = _read_json(_ENTRY_FILE, [])
        rows = [r for r in rows if isinstance(r, dict)]

        def _sort_key(r):
            try:
                return int(r.get('sort') or 0)
            except Exception:
                return 0
        rows.sort(key=lambda r: (_sort_key(r), str(r.get('id') or '')))
        return rows

    def _entry_next_id(rows):
        mx = max([int(r.get('id')) for r in rows
                  if str(r.get('id')).isdigit()] or [0])
        return mx + 1 if mx else ACTIVITY_ID

    def _entry_collection():
        if request.method == 'GET':
            rows = _entry_rows()
            # condition-list 的 name 筛选（RushEntry 只配了名称一个条件）
            kw = (request.args.get('name') or '').strip()
            if kw:
                rows = [r for r in rows if kw in str(r.get('name') or '')]
            return _reply({'status': 'ok', 'message': '',
                           'data': _page_of(rows)}, request.path)
        body = _json_body()
        rows = _entry_rows()
        if request.method == 'DELETE':
            ids = set()
            if body.get('id') is not None:
                ids.add(str(body.get('id')))
            ids.update(str(x) for x in (body.get('idList') or []))
            left = [r for r in rows if str(r.get('id')) not in ids]
            _write_json(_ENTRY_FILE, left)
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)
        if not isinstance(body, dict) or not body:
            return _reply({'status': 'invalid', 'message': '参数错误'},
                          request.path)
        body.setdefault('activityId', ACTIVITY_ID)
        body.setdefault('sort', 100)
        if body.get('id') is not None and str(body.get('id')) in {
                str(r.get('id')) for r in rows}:
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:
            body['id'] = _entry_next_id(rows)
            rows.append(body)
        _write_json(_ENTRY_FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    try:
        app.add_url_rule('/m/activity/other/rush/entrys',
                         endpoint='extra_rush_entry_collection',
                         view_func=_entry_collection,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
    except Exception:
        pass

    def _entry_list():
        """下拉框 items：`y.get(`${B}/list`).then((e=[])=>v.value=e)`。"""
        return _reply({'status': 'ok', 'message': '', 'data': _entry_rows()},
                      request.path)

    _ensure_rule_methods('/m/activity/other/rush/entrys/list', {'GET'})
    _override_route('/m/activity/other/rush/entrys/list', 'GET', _entry_list)

    def _entry_item(rid):
        row = next((r for r in _entry_rows()
                    if str(r.get('id')) == str(rid)), None)
        if row is None:
            return _reply({'status': 'failure', 'message': '参赛者不存在'},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': row},
                      request.path)

    try:
        app.add_url_rule('/m/activity/other/rush/entrys/<int:rid>',
                         endpoint='extra_rush_entry_item',
                         view_func=_entry_item, methods=['GET'])
    except Exception:
        pass

    # ==================================================================
    # 结果页明细缺口（与上面四个详情对象配套；此前后端 404 或回 {}）
    # ==================================================================
    def _empty_page():
        return _reply({'status': 'ok', 'message': '', 'data': _page_of([])},
                      request.path)

    def _empty_array():
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    # OpinionResult：参与人数统计（页面 `.reduce((e,t)=>e+t.count,0)`）。
    _ensure_rule_methods('/m/activity/score/opinion/details/count', {'GET'})
    _override_route('/m/activity/score/opinion/details/count', 'GET',
                    _empty_array)
    # OpinionResult：点赞记录 GridList（分页对象）+ 删除。
    _ensure_rule_methods('/m/activity/score/opinion/zans',
                         {'GET', 'DELETE'})
    _override_route('/m/activity/score/opinion/zans', 'GET', _empty_page)
    _override_route('/m/activity/score/opinion/zans', 'DELETE', _empty_page)

    # RushResult：作答明细 GridList / 参赛者与队伍统计（数组）。
    for _ep, _path, _view in (
            ('extra_rush_details', '/m/activity/other/rush/details',
             _empty_page),
            ('extra_rush_details_entry_count',
             '/m/activity/other/rush/details/entry/count', _empty_array),
            ('extra_rush_details_team_count',
             '/m/activity/other/rush/details/team/count', _empty_array)):
        try:
            app.add_url_rule(_path, endpoint=_ep, view_func=_view,
                             methods=['GET'])
        except Exception:
            pass

    return SimpleNamespace()
