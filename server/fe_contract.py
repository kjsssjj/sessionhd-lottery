"""前端产物契约补漏 —— 25 条 METHOD-GAP / PATH-GAP 的真实实现（唯一实现）。

能力 / 判据 / 反例
------------------
能力：routes.py 的自动桩只生成 GET+POST 且 GET 回 data:{}；前端产物里
      大量 DELETE/PUT 调用点进去 405，axios .catch 吞掉错误、页面静默
      无反应（按钮是死的）。本模块补齐：
      ① _ensure_rule_methods：给已有 rule 补 HTTP 方法（含 OPTIONS/HEAD
         语义）；② 留言墙删除、企业选择、各类列表 CRUD 的 DELETE/PUT；
      ③ 互动列表 view/toggle（后台互动开关）、匹配 router/list、奖品
      展示、活动详情、活动列表回显（guestLimit/listdrawImportLimit 与
      _GUEST_LIMIT 同一真值）、个人信息保存 → /m/customer/me 合并回显。
判据：audit_fe_contract.py 对每个 (method,url) 用 werkzeug MapAdapter.
      match 判定，METHOD-GAP / PATH-GAP 归零；写端点判「写后回读有该行」。
反例：修前 `PUT /m/customer/corp/choice` → 405（valid: GET,POST），
      签到页「选择企业」保存无效；`DELETE /m/activity/other/leave/
      messages` 同理，留言墙批量删除无效。

★ _GUEST_LIMIT 来自 guest_limit.register() 返回值（接线已前移至本段
  之前的 L1092..L1102），context 注入时机必须晚于 guest_limit 接线；
  挪动顺序会让本模块拿到 None（guestLimit 回显为 null）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1104..1600（497 行）。块内函数块外零代码引用，无回导。
"""
import json
import time
from types import SimpleNamespace

from flask import abort, request


def register(app, ctx):
    """挂载前端产物契约补漏（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _override_route = ctx.override_route
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body
    _save_setting = ctx.save_setting
    _register_save = ctx.register_save
    _setting_patch_for = ctx.setting_patch_for
    _wrap_get_with_patch = ctx.wrap_get_with_patch
    _crypto = ctx.crypto
    _simple_ids = ctx.simple_ids
    _simple_page = ctx.simple_page
    _roster_rows = ctx.roster_rows
    _has_method = ctx.has_method
    _original_get = ctx.original_get
    _setting_all = ctx.setting_all
    _SETTING_FILE = ctx.setting_file
    _GUEST_LIMIT = ctx.guest_limit
    ACTIVITY_ID = ctx.activity_id

    # ==================================================================
    # 前端产物契约补漏（scripts/audit_fe_contract.py 实测 25 条缺口）
    # ------------------------------------------------------------------
    # 为什么必须补：routes.py 的自动桩只生成 GET+POST，且 GET 回 data:{}；
    # 而前端产物里有大量 **DELETE/PUT** 调用 —— 点击后 405，axios .catch
    # 吞掉错误，页面静默无反应（用户视角：按钮是死的）。路由表角度全绿，
    # 因为缺的方法根本不在表里。
    #
    # 判据：audit_fe_contract.py 对每个 (method,url) 用 werkzeug
    #       MapAdapter.match 判定，METHOD-GAP / PATH-GAP 归零。
    # 反例：修前 `PUT /m/customer/corp/choice` → 405（valid: GET,POST），
    #       签到页「选择企业」保存无效；`DELETE /m/activity/other/leave/
    #       messages` 同理，留言墙批量删除无效。
    # ==================================================================
    def _ensure_rule_methods(path, methods):
        """给 url_map 已存在的 rule 补 HTTP 方法。
        ★ 必须先补方法再挂 handler：方法不在 rule.methods 里时 Werkzeug
          在 405 阶段短路，dispatcher 永远收不到请求（实测）。"""
        for _r in app.url_map.iter_rules():
            if _r.rule != path:
                continue
            try:
                _r.methods = set(_r.methods or ()) | set(methods)
            except Exception:
                pass

    def _register_list_fill(path, stash_name, methods=('DELETE',),
                            get_keep=False):
        """把 routes.py 的 data:{} 桩升级成**真列表**：
        GET → pageable dataList（HudongList 契约，与 contracts 同形）；
        DELETE → body.idList 真删；PUT/POST → 按 id 更新/追加。
        落 data/<stash_name>，每次写后 GET 立即回显 —— 判据是「写后
        回读有该行」，不是 HTTP 200。
        get_keep=True 时保留原 GET（用于已有真实数据源的路径）。"""
        def _rows():
            r = _read_json(stash_name, [])
            return r if isinstance(r, list) else []

        def _view():
            if request.method == 'GET':
                return _reply({'status': 'ok', 'message': '',
                               'data': _simple_page(stash_name)}, path)
            body = _json_body()
            rows = _rows()
            if request.method == 'DELETE':
                ids = _simple_ids(body)
                _write_json(stash_name, [r for r in rows
                                         if str(r.get('id')) not in ids])
                return _reply({'status': 'ok', 'message': '操作成功'}, path)
            if not isinstance(body, dict) or not body:
                return _reply({'status': 'invalid', 'message': '参数错误'}, path)
            if body.get('id') is not None:
                hit = False
                for i, r in enumerate(rows):
                    if str(r.get('id')) == str(body.get('id')):
                        nxt = dict(r)
                        nxt.update(body)
                        rows[i] = nxt
                        hit = True
                        break
                if not hit:
                    rows.append(body)
            else:
                body.setdefault('id', int(time.time() * 1000) % 100000000)
                rows.append(body)
            _write_json(stash_name, rows)
            return _reply({'status': 'ok', 'message': '操作成功',
                           'data': body}, path)

        _ensure_rule_methods(path, set(methods) | {'PUT', 'POST'})
        if not get_keep:
            _override_route(path, 'GET', _view)
        for _m in set(methods) | {'PUT', 'POST'}:
            _override_route(path, _m, _view)

    def _register_dict_fill(path, methods=('PUT',)):
        """单值写（PUT）：落 admin_settings_stash[path]，GET 顶层合并
        回显（_wrap_get_with_patch 已有机制，data:{} 时 update 生效）。"""
        def _view():
            return _save_setting(path)
        _ensure_rule_methods(path, methods)
        for _m in methods:
            _override_route(path, _m, _view)
        if _has_method(path, 'GET'):
            wrapped = _wrap_get_with_patch(path)
            if wrapped is not None:
                _override_route(path, 'GET', wrapped)

    # — 列表型：留言墙 / 订货会订单 / 观点PK详情 / 自定义分组下用户与映射 /
    #   办公应用 / 获奖核销员（GET 是数组，单独 array 形态）
    _register_list_fill('/m/activity/other/leave/messages',
                        'leave_messages_stash.json')
    _register_list_fill('/m/activity/other/sale/orders',
                        'sale_orders_stash.json')
    _register_list_fill('/m/activity/score/opinion/details',
                        'opinion_details_stash.json')
    _register_list_fill('/m/activity/guest/custom/groups/guest',
                        'custom_group_guests_stash.json')
    _register_list_fill('/m/activity/guest/custom/groups/mapping',
                        'custom_group_mapping_stash.json')
    _register_list_fill('/m/customer/officeApps',
                        'office_apps_stash.json')
    # 活动列表 DELETE：保留原 GET（state.db 里是真实活动），删除只作用
    # 于「本地新增的存档行」——不动基线，否则后续 e2e 全崩。
    # 【推断】线上是真删库；本地删基线活动的等价性待验（标待验）。
    _register_list_fill('/m/customer/activities',
                        'activities_extra_stash.json', get_keep=True)

    # — 单值 PUT：评分附加分 / 选择企业 / 收货地址
    _register_dict_fill('/m/activity/score/grade/judge/details/bonusScore')
    _register_dict_fill('/m/customer/corp/choice')
    _register_dict_fill('/m/activity/guest/winning/records/address')

    # — 签到有礼「奖品列表」：/m/activity/starter/present/prize
    # 能力：奖品添加/编辑能落盘，刷新页面后奖品列表保持
    # 判据：POST 单奖品 → GET 数组含同 prizeName/num（同 id 再 POST 则更新）
    # 反例：修前 routes.py 桩回 data:{}（不落盘）——t3 实测弹窗确认后
    #      POST 返回 ok 但 GET presentPrizeList 永远空，奖品白填。
    # 契约取证（产物）：Present-*.js
    #   `b.get('m/activity/starter/present/prize')
    #      .then(t => { e.presentPrizeList = t || [] })`
    def _present_prize():
        if request.method == 'GET':
            rows = _read_json('present_prize_stash.json', [])
            return _reply({'status': 'ok', 'message': '',
                           'data': rows if isinstance(rows, list) else []},
                          request.path)
        # ★ 实测 2026-12-05（audit_write_landing.py）：
        #   `_json_body(allow_list=True)` 只接受 list，**dict 一律吞成 []**
        #   → 前端契约是 POST 单个奖品对象 → body 变 []，POST 回
        #   「操作成功」但一行不落（写落库断言 NOT-LANDED 复现）。
        #   修法同 guest 批量处（6376 行）：先按 dict 解析，空再按 list。
        body = _json_body()
        if not body:
            body = _json_body(allow_list=True)
        rows = _read_json('present_prize_stash.json', [])
        rows = rows if isinstance(rows, list) else []
        if isinstance(body, list):
            rows = body
        elif isinstance(body, dict) and body:
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            for i, r in enumerate(rows):
                same = str(r.get('id')) == str(body.get('id')) or (
                    r.get('tradeNo') and r.get('tradeNo') == body.get('tradeNo'))
                if same:
                    nxt = dict(r)
                    nxt.update(body)
                    rows[i] = nxt
                    break
            else:
                rows.append(body)
        _write_json('present_prize_stash.json', rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': rows},
                      request.path)

    _ensure_rule_methods('/m/activity/starter/present/prize',
                         {'GET', 'POST', 'PUT', 'DELETE'})
    for _m in ('GET', 'POST', 'PUT', 'DELETE'):
        _override_route('/m/activity/starter/present/prize', _m,
                        _present_prize)

    # — 2 条「GET+POST 同 rule 回空对象」桩 → 保存落 stash、GET 回显
    # 能力：倒计时/活动流程 保存后刷新页面配置还在
    # 判据：POST marker → GET 同路径回显 marker（audit_write_landing.py）
    # 反例：修前 5 条实测 POST 回 ok 但 GET data 恒为 {}（写落库断言
    #      NOT-LANDED）——t3 第二轮这些页 FILLED-OK 但刷新后配置丢失。
    # 根因：routes.py 生成的空对象桩吞写请求（与 matchs 同型）。
    # ★ 其余 3 条已移出本循环 —— 它们的消费方是 HudongList 列表页，
    #   无参 GET 必须回**数组**，回单对象会静默空表（见下段 awards；
    #   抢歌/观点PK/业绩目标见 server/round_list.py）。
    for _p in ('/m/activity/starter/countdown',
               '/m/activity/other/flow'):
        _register_save(_p, ['POST', 'PUT'], merge_get=True)

    # — 颁奖典礼 awards：**列表 + 配置双消费**（不是配置回显桩）
    # 能力：奖项列表出 N 行；「添加奖项」新增、「编辑」回填、复制、删除
    #      全部闭环，落 data/award_list_stash.json
    # 判据：无参 GET 回**数组**（GridList `pageable:!1` ->
    #      `Array.isArray(e)?e:[]`）；GET awards/<id> 回**单对象**（编辑页
    #      回填）；POST 新增行 / PUT 按 id 改 / DELETE {id} 删 → 重放 GET
    #      可见（scripts/e2e_admin_award.py）
    # 反例：修前本路径走 _register_save(merge_get=True)，无参 GET 回**单
    #      配置对象** → Array.isArray 失败 → 表格静默 0 行：HTTP 200、
    #      0 pageerror、stash 里有数据（实测 #/activity/other/award）
    # 契约取证（产物实读，2026-12-07）：
    #   · Award-sa4UIEpB.js：列表行字段 row.name / row.hudongPattern.name /
    #     row.mode；编辑链接 query.identify = row.id；useHudongPattern.
    #     dataLoaded 另按 row.patternCode 收集候选风格
    #   · HudongStepForm-BCdPo8ld.js：编辑页 mounted
    #     `identify && G.get(`${url}/${identify}`)`；保存 PUT url（body 带 id）
    #   · HudongList-BxZ7X_A1.js：复制 GET url/<id> -> POST url；删除
    #     DELETE url（body=row）；行数>1 时 POST url/sort
    # 迁移：老的单配置还躺在 admin_settings_stash[/m/activity/other/awards]
    #      —— 仅在列表文件**不存在**时一次性并入；文件存在即唯一来源
    #      （删空不复活，反例：DELETEd 后又冒出来 = 迁移没做幂等）。
    _AWARD_FILE = 'award_list_stash.json'

    def _award_next_id(_rows):
        _mx = max([int(r.get('id')) for r in _rows
                   if isinstance(r, dict) and str(r.get('id')).isdigit()]
                  or [0])
        return _mx + 1 if _mx else ACTIVITY_ID

    # 一次性迁移（register 期完成，GET 无写副作用）
    if _read_json(_AWARD_FILE, None) is None:
        _legacy = _setting_patch_for('/m/activity/other/awards')
        _seed = []
        if isinstance(_legacy, dict) and _legacy:
            _legacy = dict(_legacy)
            _legacy.setdefault('id', ACTIVITY_ID)
            _seed = [_legacy]
        _write_json(_AWARD_FILE, _seed)

    def _award_rows():
        rows = _read_json(_AWARD_FILE, [])
        rows = rows if isinstance(rows, list) else []
        out = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            r = dict(r)
            r.setdefault('id', ACTIVITY_ID)
            if not isinstance(r.get('hudongPattern'), dict):
                # 列表页读 row.hudongPattern.name；本地无风格名表，用真实
                # 存储的 patternCode 兜底（展示真实值，不编造名称）
                pc = r.get('patternCode') or ''
                r['hudongPattern'] = {'code': pc, 'name': pc}
            out.append(r)
        return out

    def _award_list():
        rows = _award_rows()
        a = request.args
        if not (a.get('no') or a.get('size')):
            return _reply({'status': 'ok', 'message': '', 'data': rows},
                          request.path)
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

    def _award_save():
        body = _json_body()
        if not isinstance(body, dict) or not body:
            return _reply({'status': 'invalid', 'message': '参数错误'},
                          request.path)
        rows = _award_rows()
        if request.method == 'PUT' and body.get('id') is not None:
            for i, r in enumerate(rows):
                if str(r.get('id')) == str(body.get('id')):
                    nxt = dict(r)
                    nxt.update(body)
                    rows[i] = nxt
                    break
            else:
                rows.append(body)
        else:
            body.setdefault('id', _award_next_id(rows))
            rows.append(body)
        _write_json(_AWARD_FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _award_delete():
        ids = _simple_ids(_json_body())
        rows = _award_rows()
        _write_json(_AWARD_FILE, [r for r in rows
                                  if str(r.get('id')) not in ids])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _award_one(aid):
        for r in _award_rows():
            if str(r.get('id')) == str(aid):
                return _reply({'status': 'ok', 'message': '', 'data': r},
                              request.path)
        abort(404)  # 与线上 Spring 资源不存在同构（int 转换器已挡非数字）

    def _award_sort():
        body = _json_body(allow_list=True)
        if isinstance(body, list):
            _write_json(_AWARD_FILE, body)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _ensure_rule_methods('/m/activity/other/awards',
                         {'GET', 'POST', 'PUT', 'DELETE'})
    for _m, _fn in (('GET', _award_list), ('POST', _award_save),
                    ('PUT', _award_save), ('DELETE', _award_delete)):
        _override_route('/m/activity/other/awards', _m, _fn)
    try:
        app.add_url_rule('/m/activity/other/awards/<int:aid>',
                         endpoint='extra_award_one',
                         view_func=_award_one, methods=['GET'])
        app.add_url_rule('/m/activity/other/awards/sort',
                         endpoint='extra_award_sort',
                         view_func=_award_sort, methods=['POST', 'PUT'])
    except Exception:
        pass

    # — 互动项开关：**必须写 data/hudongs.json**（大屏 /m/setup 的合并点）
    # 能力：后台「互动功能」页拨开关 → 大屏/手机端启动配置立刻反映新状态
    # 判据：PUT 后 GET /m/setup 的 activityHudongList[code].showStatus == 新值，
    #      且 GET /m/activity/setup/activity/hudong 同一项也回新值
    # 反例：修前本路径走 _register_dict_fill，只写 admin_settings_stash；
    #      /m/setup 读 state.enabled_hudongs()（data/hudongs.json）永远拿不到，
    #      实测 frame 拨到 1 后两处 GET 仍是 0（跨端断链）。
    # 契约取证（产物）：Hudong-*.js
    #   `P.put('m/activity/setup/activity/hudong/status',{hudongCode:t.code,status:e})`
    def _hudong_toggle():
        body = _json_body()
        code = (body.get('hudongCode') or '').strip() \
            if isinstance(body, dict) else ''
        if not code:
            return _reply({'status': 'invalid', 'message': '参数错误'},
                          request.path)
        show = str(body.get('status')) in ('1', 'true', 'True')
        try:
            import state as _state
            _state.set_hudong(code, show)
        except Exception:
            pass
        return _reply({'status': 'ok', 'message': '操作成功',
                       'data': body}, request.path)

    _ensure_rule_methods('/m/activity/setup/activity/hudong/status',
                         {'PUT', 'POST'})
    for _m in ('PUT', 'POST'):
        _override_route('/m/activity/setup/activity/hudong/status', _m,
                        _hudong_toggle)

    # admin 互动功能页的列表 GET：合并开关状态，否则拨完开关刷新页面又回去了
    def _hudong_list_view():
        origin = _original_get('/m/activity/setup/activity/hudong')
        if origin is None:
            return _reply({'status': 'ok', 'message': '', 'data': []},
                          request.path)
        out = origin()
        try:
            raw = (out.get_data(as_text=True)
                   if hasattr(out, 'get_data') else str(out))
            text = raw
            if _crypto:
                try:
                    text = _crypto.decrypt_text(raw.strip('"'))
                except Exception:
                    pass
            env = json.loads(text)
        except Exception:
            return out
        try:
            import state as _state
            toggles = _state.enabled_hudongs()
        except Exception:
            toggles = {}
        items = env.get('data')
        if isinstance(items, list) and toggles:
            for it in items:
                code = it.get('hudongCode') if isinstance(it, dict) else None
                if code in toggles:
                    it['showStatus'] = toggles[code]
                    if toggles[code] == '1':
                        it['status'] = '1'
        return _reply(env, request.path)

    _ensure_rule_methods('/m/activity/setup/activity/hudong', {'GET'})
    _override_route('/m/activity/setup/activity/hudong', 'GET',
                    _hudong_list_view)

    # — 数组型：获奖核销员（GET 是**数组**不是 pageable，前端直接 map）
    def _register_array_fill(path, stash_name, methods=('PUT',)):
        def _rows():
            r = _read_json(stash_name, [])
            return r if isinstance(r, list) else []

        def _view():
            if request.method == 'GET':
                return _reply({'status': 'ok', 'message': '',
                               'data': _rows()}, path)
            body = _json_body()
            rows = _rows()
            items = body if isinstance(body, list) else [body]
            if request.method == 'DELETE':
                ids = _simple_ids(body if isinstance(body, dict) else {})
                _write_json(stash_name, [r for r in rows
                                         if str(r.get('id')) not in ids])
                return _reply({'status': 'ok', 'message': '操作成功'}, path)
            for it in items:
                if not isinstance(it, dict) or not it:
                    continue
                hit = False
                for i, r in enumerate(rows):
                    if it.get('id') is not None \
                            and str(r.get('id')) == str(it.get('id')):
                        nxt = dict(r)
                        nxt.update(it)
                        rows[i] = nxt
                        hit = True
                        break
                if not hit:
                    it.setdefault('id', int(time.time() * 1000) % 100000000)
                    rows.append(it)
            _write_json(stash_name, rows)
            return _reply({'status': 'ok', 'message': '操作成功'}, path)

        _ensure_rule_methods(path, set(methods) | {'POST'})
        # ★ GET 必须一起覆盖：paths 在 2082 行已被 _override_get 装成
        #   「固定回空数组」的视图，不覆盖时 PUT 写进去了、GET 却永远 []
        #   —— 实测 verifiers PUT 后 GET 仍空，就是这个原因。
        _override_route(path, 'GET', _view)
        for _m in set(methods) | {'POST'}:
            _override_route(path, _m, _view)

    _register_array_fill('/m/activity/guest/winning/record/verifiers',
                         'winning_verifiers_stash.json')
    # 核销人下拉读的是 /list 后缀（产物 MyPrize）；与上面同一数据源。
    _override_route('/m/activity/guest/winning/record/verifiers/list',
                    'GET',
                    lambda: _reply({'status': 'ok', 'message': '',
                                    'data': _read_json(
                                        'winning_verifiers_stash.json', [])},
                                   request.path))

    # — 整包 DELETE（body 本身就是匹配条件）：版权号 / 活动二维码
    # 线上契约：`O.delete('…/copyright/pn', {data:E})`、
    #           `g.delete('…/activities/qrcode', {data:{type,code}})` ——
    # 语义是「删这条配置」。本地落 admin_settings_stash：把该 path 的
    # 存档整体置空（等同撤下配置），下次 GET 回基础值。
    def _register_delete_reset(path):
        def _view():
            stash = _setting_all()
            stash.pop(path, None)
            _write_json(_SETTING_FILE, stash)
            return _reply({'status': 'ok', 'message': '操作成功'}, path)
        _ensure_rule_methods(path, {'DELETE'})
        _override_route(path, 'DELETE', _view)

    _register_delete_reset('/m/activity/brand/copyright/pn')
    _register_delete_reset('/m/customer/activities/qrcode')

    # — 清空：留言墙 messages/clear 前端用 **PUT**（产物 _put），
    #   routes.py 桩只有 GET+POST → 405。
    def _leave_clear():
        _write_json('leave_messages_stash.json', [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _ensure_rule_methods('/m/activity/other/leave/messages/clear',
                         {'PUT', 'POST'})
    for _m in ('PUT', 'POST'):
        _override_route('/m/activity/other/leave/messages/clear', _m,
                        _leave_clear)

    # — 路径缺失（3 条）：前端产物里有、本地完全没注册
    # ① 观点PK 结果页：`v.get('m/activity/score/opinions/'+j).then(e=>{
    #      (e?.opinionPointList||[]).forEach(...)})` —— 回**对象**含数组。
    #    已由 server/round_list.py 按轮次表实现（含 opinionPointList 等
    #    全部保存字段）；本文件不再挂 <oid> 规则，避免一份数据两个来源。

    # ② 订货会详情：`S.get('m/activity/other/sales/'+W.value).then(e=>{
    #      G.value[0].items = e.saleGoodsList })` —— 回单对象含 saleGoodsList。
    #    数据源：本地 sale/orders 存档（新） + sale/goods 存档；均空时
    #    回空骨架（结构对，内容空 —— 标待验）。
    @app.get('/m/activity/other/sales/<sid>',
             endpoint='extra_sale_detail')
    def extra_sale_detail(sid):
        orders = _read_json('sale_orders_stash.json', [])
        orders = orders if isinstance(orders, list) else []
        row = next((o for o in orders
                    if str(o.get('id')) == str(sid)), None) or {}
        base = dict(row)
        base.setdefault('id', int(sid) if str(sid).isdigit() else sid)
        base.setdefault('saleGoodsList', [])
        return _reply({'status': 'ok', 'message': '', 'data': base},
                      request.path)

    # ③ 名单抽奖的 `roster` 族：ListdrawText/ListdrawRoster 子组件的
    #    urlPart 只出现 `text` / `roster` 两个字面量（产物取证），而
    #    routes.py 只生成了 text/seat/photo 三族：
    #      GET /listdraw/roster/rosters  、GET /listdraw/rosters（`${u}s`）
    #    均 404。兜底到 text 名单池（同一份名单，【推断】线上 roster
    #    用独立名单 —— 本地无该数据源，标待验）。
    # 静态 rule 优先：text/seat/photo 三族仍走各自的真实 handler。
    @app.get('/m/activity/lottery/listdraw/<part>/rosters',
             endpoint='extra_roster_alias_part')
    def extra_roster_alias_part(part):
        rows = _roster_rows(part if part in ('text', 'seat', 'photo')
                            else 'text')
        a = request.args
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

    @app.get('/m/activity/lottery/listdraw/rosters',
             endpoint='extra_roster_alias_plural')
    def extra_roster_alias_plural():
        return extra_roster_alias_part('text')

    # 列表 CRUD 巡检（audit_admin_list_crud.py）补登：
    #   · 对对碰 POST /m/activity/other/matchs —— routes.py 的 GET+POST
    #     空对象桩吃掉写请求（回「ok」不落盘），GET 永远返回 {}。它的
    #     GET 是**轮次数组**（前端 e.map），不能走 dict 合并，单独包一层
    #     「存档 + 本地保存行」的列表版。
    #   · 业绩目标 /m/activity/score/targets 已移入 server/round_list.py
    #     （列表页双消费：无参 GET 必须回数组，不能走配置回显）。

    def _match_list_with_stash():
        rounds = _read_json('match_rounds.json', [])
        rounds = list(rounds) if isinstance(rounds, list) else []
        patch = _setting_patch_for('/m/activity/other/matchs')
        if isinstance(patch, dict) and patch:
            pid = patch.get('id')
            idx = next((i for i, r in enumerate(rounds)
                        if isinstance(r, dict) and pid
                        and r.get('id') == pid), -1)
            if idx >= 0:
                row = dict(rounds[idx])
                row.update(patch)
                rounds[idx] = row
            else:
                rounds.append(patch)
        return _reply({'status': 'ok', 'message': '', 'data': rounds},
                      '/m/activity/other/matchs')

    # ★ 顺序/方法双重陷阱：routes.py 的 matchs 桩是 GET+POST **同一个 rule**，
    #   _override_route 按 rule 替换 view（不看方法），先换 GET 会把 POST
    #   也换掉；反过来 _register_save 的 POST 覆盖会把 GET 变成 _save_setting
    #  （实测 GET 回 data:{}）。同一 rule 只能用一个 view，内部按 method 分派。
    def _match_router():
        if request.method == 'GET':
            return _match_list_with_stash()
        return _save_setting('/m/activity/other/matchs')

    try:
        app.add_url_rule('/m/activity/other/matchs',
                         endpoint='extra_match_router',
                         view_func=_match_router,
                         methods=['GET', 'POST', 'PUT'])
    except Exception:
        pass
    for _m in ('GET', 'POST', 'PUT'):
        _override_route('/m/activity/other/matchs', _m, _match_router)

    # 活动详情 GET /m/customer/activities/<uid> —— 基础信息页进入就读它。
    #   routes.py 只生成了**精确路径** /m/customer/activities，带 uid 的
    #   直接 404（console: 404 @/m/customer/activities/57b4b7df...），
    #   页面一直停在「加载失败」。
    #   数据源：data/api2/m_customer_activities__no_size.json 的 dataList[0]
    #   （线上真实的 129015 活动对象，55 字段），再叠 PUT 保存的本地改动。
    _ACT_SRC = 'api2/m_customer_activities__no_size.json'

    @app.route('/m/customer/activities/<aid>', methods=['GET', 'PUT', 'POST'],
               endpoint='extra_activity_detail')
    def extra_activity_detail(aid):
        if request.method != 'GET':
            return _save_setting('/m/customer/activities')
        src = _read_json(_ACT_SRC, {}) or {}
        data = src.get('data') if isinstance(src, dict) else {}
        rows = (data or {}).get('dataList') or []
        base = dict(rows[0]) if rows else {}
        patch = _setting_patch_for('/m/customer/activities')
        if isinstance(patch, dict):
            base.update(patch)
        # 人数额度解除（与下方 _GUEST_LIMIT 区块同一真值）
        base['guestLimit'] = _GUEST_LIMIT
        base['listdrawImportLimit'] = _GUEST_LIMIT
        if aid:
            base['uid'] = aid
            base.setdefault('id', ACTIVITY_ID)
        return _reply({'status': 'ok', 'message': '', 'data': base},
                      request.path)

    _override_route('/m/customer/activities/<aid>', 'GET',
                    extra_activity_detail)

    # 活动列表 GET /m/customer/activities —— 基础信息页保存后的回读路径之一。
    #   routes.py 桩回 data:{}，线上回**分页活动列表**（dataList[0] 为当前
    #   活动全字段）。空对象会让「保存→列表回读」断链，也让活动列表类
    #   视图拿不到行。这里回真实形状：存档 dataList + 本地保存 patch 合并。
    @app.route('/m/customer/activities', methods=['GET'],
               endpoint='extra_activity_list')
    def extra_activity_list():
        src = _read_json(_ACT_SRC, {}) or {}
        data = src.get('data') if isinstance(src, dict) else {}
        data = dict(data) if isinstance(data, dict) else {}
        rows = list(data.get('dataList') or [])
        patch = _setting_patch_for('/m/customer/activities')
        if rows:
            base = dict(rows[0])
            if isinstance(patch, dict):
                base.update(patch)
            base['guestLimit'] = _GUEST_LIMIT
            base['listdrawImportLimit'] = _GUEST_LIMIT
            rows[0] = base
        elif isinstance(patch, dict) and patch:
            rows = [dict(patch)]
        data['dataList'] = rows
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    _override_route('/m/customer/activities', 'GET', extra_activity_list)

    # 个人信息保存 → GET /m/customer/me 合并回显
    _me_get = _wrap_get_with_patch('/m/customer/me', '/m/customer/update')
    if _me_get:
        _override_route('/m/customer/me', 'GET', _me_get)


    # _ensure_rule_methods 被 round_list 复用（给 routes.py 静态桩补
    # PUT/DELETE，否则 Werkzeug 在 405 阶段短路，dispatcher 收不到）。
    return SimpleNamespace(ensure_rule_methods=_ensure_rule_methods)
