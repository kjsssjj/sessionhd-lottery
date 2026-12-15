"""后台设置保存族 —— 「保存」按钮的 PUT/POST 落库 + GET 回显合并（唯一实现）。

能力 / 判据 / 反例
------------------
能力：后台各「活动设置」页保存链路的服务端真值（activity controls 巡检
      实测的 405 族）：PUT/POST 保存落 data/admin_settings_stash.json，
      GET 回显时把已保存的补丁合并回桩数据（_setting_patch_for /
      _wrap_get_with_patch）；_register_save / _register_list_crud 是
      两类通用注册器（保存类端点、列表 CRUD 类端点，后者用于
      电子签约等 routes=0 的新数据源）。
判据：对每个保存端点 POST/PUT 任意 body → 200 {status:ok}，随后 GET
      回显含刚保存的值（补丁生效）；_register_list_crud 端点 GET 列表 →
      POST 新增 → DELETE 后列表减少。
反例：routes.py 桩只生成 GET+POST 且 GET 回 data:{} —— 点「保存」405；
      或保存 200 但 GET 回显还是旧值（写入未合并，静默不落库）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L2194..2523（330 行）。9 个符号被 extra_routes 后续段落引用，
经 register() 返回值回导；注册仍在原位置调用，匹配优先级不变。
"""
import json
import time
from types import SimpleNamespace

from flask import abort, request


def register(app, ctx):
    """挂载后台设置保存族（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _override_route = ctx.override_route
    _route_fallback = ctx.route_fallback
    _crypto = ctx.crypto
    _simple_ids = ctx.simple_ids

    # ==================================================================
    # 后台保存 405 族（activity controls 巡检实测）
    #   · PUT  /m/customer/activities      活动设置/基础信息「保存」
    #   · POST /m/activity/setup/share     活动设置/活动分享「保存」
    #   · POST /m/activity/starter/myprize 活动开场/我的奖品「保存」
    #   · POST /m/activity/brand/area      品牌形象/区域签到「保存」
    #   · POST /m/activity/other/honored   其他功能/嘉宾展示「保存」
    #   · PUT  /m/customer/update          我的账户/个人信息「保存」
    # 保存内容落 data/admin_settings_stash.json，GET 侧就地合并回显
    # （只在 routes.py 提供的静态 GET 上包一层，覆盖存档后刷新不丢）。
    # ==================================================================
    _SETTING_FILE = 'admin_settings_stash.json'

    def _setting_all():
        obj = _read_json(_SETTING_FILE, {})
        return obj if isinstance(obj, dict) else {}

    def _setting_patch_for(path):
        return _setting_all().get(path) or {}

    def _save_setting(path):
        body = _json_body()
        # ★ 剥掉「整包信封」污染：巡检脚本曾把 GET 回读的完整响应
        #   {status:'ok', message:..., data:{...}} 原样 POST 回去，于是
        #   业务字段里混进了 status='ok' / message=''（实测 brand/area）。
        #   判据只能同时满足两条件——真实的业务 status 是 'i'/'0'/'1'
        #   （实测 customer/activities='i'、setup/share='0'），不会等于 'ok'。
        if isinstance(body, dict) and body.get('status') == 'ok' \
                and 'message' in body:
            body = {k: v for k, v in body.items()
                    if k not in ('status', 'message')}
        stash = _setting_all()
        cur = stash.get(path)
        if isinstance(cur, dict) and isinstance(body, dict):
            nxt = dict(cur)
            nxt.update(body)
        else:
            nxt = body
        if isinstance(nxt, dict) and nxt:
            stash[path] = nxt
        _write_json(_SETTING_FILE, stash)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      path)

    def _original_get(path):
        # 已经在 _override_route 里装过分发器时，原桩函数在 fallback 表里；
        # 否则遍历 rule 取。绝不能把分发器自己当成 origin（会无限递归）。
        if path in _route_fallback:
            return _route_fallback[path]
        for rule in app.url_map.iter_rules():
            if rule.rule == path and 'GET' in (rule.methods or ()):
                fn = app.view_functions.get(rule.endpoint)
                if not getattr(fn, '_extra_dispatch', False):
                    return fn
        return None

    def _wrap_get_with_patch(path, patch_key=None):
        """静态 GET 结果 + 本地保存覆盖（顶层 data 字段合并）。"""
        origin = _original_get(path)
        if origin is None:
            return None

        def _view():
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
            patch = _setting_patch_for(patch_key or path)
            if isinstance(patch, dict) and patch:
                data = env.get('data')
                if isinstance(data, dict):
                    data.update(patch)
                elif data is None:
                    env['data'] = dict(patch)
            return _reply(env, path)
        return _view

    def _has_method(path, method):
        """该 rule 是否真的注册了某个 HTTP 方法。"""
        return any(rule.rule == path and method in (rule.methods or ())
                   for rule in app.url_map.iter_rules())

    def _stash_only_get(path):
        """routes.py 里**没有**该路径 GET 桩时的兜底读接口。

        实测 2026-12-01：`_register_save(..., merge_get=True)` 的 21 个路径里有
        **11 个**在 routes.py 只有 POST/PUT（生成物把它们归类成「保存接口」），
        于是 `_wrap_get_with_patch` 拿不到 origin -> 返回 None -> 上一版
        `if wrapped:` 直接跳过 -> **GET 根本没注册** -> admin 打开这些页时
        `GET /m/activity/...` 得到 405，页面数据取不到。

        证据链：
          · perf 基线探针：method=GET url=/m/activity/starter/frame status=405
            （admin 首屏「恢复上次路径」正好落在这页，所以每次都撞）
          · 原站同路径 GET → HTTP 200 + 应用层信封 `{"status":"invalid",
            "message":"请先登录"}`（当时会话已过期，但**不是 405** = 路由接受 GET）
          · 前端契约（产物取证，Frame-Bz3Z5xs7.js）：
            `u.get('m/activity/starter/frame').then(e=>{l(e,b)})`，
            默认 `b={avatarFrameList:[]}` -> 回 `{}` 安全，字段由默认值兜底

        所以回 `{status:'ok', data: <本地保存值 or {}>}`：不猜原站默认结构，
        但保证「能读、保存后能回显」。
        """
        def _view():
            patch = _setting_patch_for(path)
            data = dict(patch) if isinstance(patch, dict) else {}
            return _reply({'status': 'ok', 'message': '', 'data': data}, path)
        return _view

    def _register_save(path, methods, merge_get=False):
        def _view():
            return _save_setting(path)
        _view.__name__ = 'extra_save_' + path.strip('/').replace('/', '_')
        app.add_url_rule(path, endpoint=_view.__name__, view_func=_view,
                         methods=methods)
        # ★ routes.py 可能已有同路径同方法的「保存成功」桩（不落盘）——
        #   必须把旧 view 换掉，否则写请求打到旧桩、stash 永远为空。
        #   实测：数据推送/版权信息两页保存后 GET 回读拿不到任何保存值。
        for _m in methods:
            _override_route(path, _m, _view)
        if merge_get:
            # ★ 判据必须是「这个 path 真的注册了 GET 方法」，不能用
            #   `_wrap_get_with_patch(path) is None`：上面 `_override_route` 已把
            #   该 path 写进 `_route_fallback`，而 `_original_get` 对
            #   `path in _route_fallback` 直接返回那个 **POST/PUT 桩**，
            #   于是 wrapped 不是 None -> 走进 else -> `_override_route(path,
            #   'GET', ...)` 因该 rule 的 methods 不含 GET 而什么都不做。
            #   实测：改前 11 条全 405，改后仍 405，就是这个原因。
            if _has_method(path, 'GET'):
                wrapped = _wrap_get_with_patch(path)
                if wrapped is not None:
                    _override_route(path, 'GET', wrapped)
            else:
                # routes.py 无 GET 桩 -> 自建一个（否则 405，见 _stash_only_get）
                wrapped = _stash_only_get(path)
                app.add_url_rule(
                    path,
                    endpoint='extra_getfill_'
                             + path.strip('/').replace('/', '_'),
                    view_func=wrapped, methods=['GET'])

    _register_save('/m/activity/setup/share', ['POST', 'PUT'], merge_get=True)
    _register_save('/m/activity/starter/myprize', ['POST', 'PUT'], merge_get=True)
    _register_save('/m/activity/brand/area', ['POST', 'PUT'], merge_get=True)
    _register_save('/m/activity/other/honored', ['POST', 'PUT'], merge_get=True)
    _register_save('/m/customer/activities', ['PUT'])
    _register_save('/m/customer/update', ['PUT'])

    # 趣味游戏/积分赛：保存桩只回 3 个已知字段（activityId/patternCode/
    # repeatDraw）且不落盘 —— 实测 POST 带 continueJoin='0' +
    # hudongJoinGroup={groupType:'all'} 后 GET 回读两键全缺（点击层
    # 逐字段断言 FIELDS-MISSING 2/4）。补成真落盘 + GET 合并。
    _register_save('/m/activity/game/ranking', ['POST', 'PUT'], merge_get=True)

    # 保存回读巡检（audit_admin_ui_save.py）补登：这 16 页的保存桩原先
    # 直接回「保存成功」而不落盘，GET 也不回显 —— 现统一「写落 stash +
    # GET 顶部字段合并」，与上面 4 个页同机制。
    for _p in ('/m/activity/setup/push',
               '/m/activity/guest/signin/groups',
               '/m/activity/starter/frame',
               '/m/activity/starter/cartoon',
               '/m/activity/starter/writing',
               '/m/activity/starter/book',
               '/m/activity/brand/naked3d',
               '/m/activity/brand/logo',
               '/m/activity/brand/3d',
               '/m/activity/brand/mosaic',
               '/m/activity/brand/copyright',
               '/m/activity/other/picture',
               '/m/activity/other/faq',
               '/m/activity/other/leave',
               '/m/activity/other/wish',
               '/m/activity/other/koi',
               # —— 逐页渲染巡检（audit_admin_full.py）2026-12-02 实测 404 补登 ——
               # 能力：品牌形象/年会签到、活动开场/签到有礼 两页能读能存
               # 判据：GET 这两个路径不再是 404（回 status=ok），保存后 GET 回显
               # 反例：修前 `404 /m/activity/brand/annual`、
               #       `404 /m/activity/starter/present`，页面报
               #       「Request failed with status code 404」
               # 对照：brand/naked3d 同样是 routes.py=0 纯手写覆盖，页面正常
               '/m/activity/brand/annual',
               '/m/activity/starter/present'):
        _register_save(_p, ['POST', 'PUT'], merge_get=True)

    # ── 列表型后台页的通用 CRUD（HudongList 组件契约）──────────────
    # 能力：签约项目这类「列表页」能读列表/单条、增、改、删、排序、
    #      切状态、重置，全部落 data/<stash>.json
    # 判据：POST 后 GET 列表里出现同 id 行；PUT 后同 id 字段变更；
    #      DELETE 后同 id 消失；POST /sort 后顺序变；PUT /status 后
    #      isPaused 翻转
    # 反例：修前 GET /m/activity/other/contracts 直接 404 → 电子签约页
    #      console 报「Failed to load resource: 404」，表格永远「暂无数据」
    # 契约取证（产物）：output/admin/assets/HudongList-*.js
    #   G = e => { V.value = e?.dataList || [] }   ← 必须回 dataList 数组
    #   k.post(`${url}/sort`, V.value)             ← 排序 body 是数组
    #   k.put(`${url}/status`, {id, isPaused})     ← 状态
    #   k.put(`${url}/reset`)                      ← 重置
    #   k.get(`${url}/${id}`)                      ← 单条
    def _register_list_crud(path, stash_name):
        def _rows():
            r = _read_json(stash_name, [])
            return r if isinstance(r, list) else []

        def _next_id(rows):
            mx = max([int(x.get('id') or 0) for x in rows
                      if isinstance(x, dict)] or [0])
            return mx + 1 if mx else int(time.time() * 1000) % 100000000

        def _list_view():
            rows = _rows()
            a = request.args
            # 两态分流（产物 + 线上抓包铁证，2026-12-07）：
            # - 无参：admin 列表页 GridList `pageable:!1`
            #   （GridList-CyNWm74r.js）-> `Array.isArray(e)?e:[]`，
            #   必须回**纯数组**；线上无参接口同样回数组
            #   （data/api2/m_activity_setup_activity_hudong.json）。
            # - 带 no/size：分页对象（dataList/totalElements）；线上
            #   m_customer_activities__no_size.json 同款。
            # 反例：只回分页对象时 award 页有数据但表格 0 行（实测）。
            if not (a.get('no') or a.get('size')):
                return _reply({'status': 'ok', 'message': '', 'data': rows},
                              path)
            try:
                no = max(1, int(a.get('no') or 1))
                size = max(1, int(a.get('size') or 10))
            except Exception:
                no, size = 1, 10
            return _reply({'status': 'ok', 'message': '', 'data': {
                'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}}, path)

        def _one_view(cid):
            # 复刻线上 Spring：@PathVariable Long 对非数字 id 直接 404，不走
            # 业务体。designer 在签约列表为空时会发 `contracts/undefined`——
            # 线上该 URL = 404 HTML，且 #/contract 正常渲染（APP 25KB，实测）；
            # 本地若回 200+invalid，axios 拦截器把它 reject 成**对象**，Vue 抛
            # Object -> 整页白屏 828B（同一脚本两态 = 判据自证）。
            if not str(cid).isdigit():
                abort(404)
            for r in _rows():
                if str(r.get('id')) == str(cid):
                    return _reply({'status': 'ok', 'message': '', 'data': r},
                                  path)
            return _reply({'status': 'invalid', 'message': '记录不存在'}, path)

        def _write_view():
            """GET 列表 / POST 新增 / PUT 改 / DELETE 删（body 可为对象或 id 组）。"""
            if request.method == 'GET':
                return _list_view()
            body = _json_body()
            rows = _rows()
            if request.method == 'POST':
                if isinstance(body, dict):
                    body.setdefault('id', _next_id(rows))
                    rows.append(body)
                    _write_json(stash_name, rows)
                    return _reply({'status': 'ok', 'message': '操作成功',
                                   'data': body}, path)
                return _reply({'status': 'invalid', 'message': '参数错误'}, path)
            if request.method == 'PUT':
                if isinstance(body, dict) and body.get('id') is not None:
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
                    _write_json(stash_name, rows)
                    return _reply({'status': 'ok', 'message': '操作成功',
                                   'data': body}, path)
                ids = _simple_ids(body)
                _write_json(stash_name, [r for r in rows
                                         if str(r.get('id')) not in ids])
                return _reply({'status': 'ok', 'message': '操作成功'}, path)
            ids = _simple_ids(body)
            _write_json(stash_name, [r for r in rows
                                     if str(r.get('id')) not in ids])
            return _reply({'status': 'ok', 'message': '操作成功'}, path)

        def _del_one(cid):
            _write_json(stash_name, [r for r in _rows()
                                     if str(r.get('id')) != str(cid)])
            return _reply({'status': 'ok', 'message': '操作成功'}, path)

        def _sort_view():
            body = _json_body()
            if isinstance(body, list):
                _write_json(stash_name, body)
            return _reply({'status': 'ok', 'message': '操作成功'}, path)

        def _status_view():
            body = _json_body()
            rows = _rows()
            for i, r in enumerate(rows):
                if str(r.get('id')) == str((body or {}).get('id')):
                    nxt = dict(r)
                    nxt.update(body or {})
                    rows[i] = nxt
            _write_json(stash_name, rows)
            return _reply({'status': 'ok', 'message': '操作成功'}, path)

        def _reset_view():
            _write_json(stash_name, [])
            return _reply({'status': 'ok', 'message': '操作成功'}, path)

        tag = path.strip('/').replace('/', '_')
        for _suffix, _fn, _methods in (
                (None, _write_view, ['GET', 'POST', 'PUT', 'DELETE']),
                ('/<cid>', None, ['GET', 'DELETE']),
                ('/sort', _sort_view, ['POST', 'PUT']),
                ('/status', _status_view, ['PUT', 'POST']),
                ('/reset', _reset_view, ['PUT', 'POST'])):
            ep = 'extra_crud_%s%s' % (tag, ('' if not _suffix else
                                            '_' + _suffix.strip('/<>')))
            try:
                if _suffix == '/<cid>':
                    app.add_url_rule(
                        path + _suffix, endpoint=ep,
                        view_func=lambda cid: (_one_view(cid)
                                               if request.method == 'GET'
                                               else _del_one(cid)),
                        methods=['GET', 'DELETE'])
                else:
                    app.add_url_rule(
                        path + (_suffix or ''), endpoint=ep,
                        view_func=_fn, methods=_methods)
            except Exception:
                pass

    # 电子签约：routes.py=0、extra=0、stash=0 —— 页面 GET 列表直接 404。
    # 数据源缺口：data/decrypted/ 与 data/api2/ 均无 contracts 列表捕获，
    # 因此本地从空列表起，只保证 CRUD 闭环自洽（真实数据待从线上抓取）。
    _register_list_crud('/m/activity/other/contracts',
                        'contracts_stash.json')

    return SimpleNamespace(
        SETTING_FILE=_SETTING_FILE, has_method=_has_method,
        original_get=_original_get, register_list_crud=_register_list_crud,
        register_save=_register_save, save_setting=_save_setting,
        setting_all=_setting_all, setting_patch_for=_setting_patch_for,
        wrap_get_with_patch=_wrap_get_with_patch)
