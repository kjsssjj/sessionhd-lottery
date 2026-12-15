"""extra_routes.py — 补充 routes.py 里没有、但真实前端会调的 Mock 接口。

为什么不写进 routes.py / app.py 本体
------------------------------------
那两个文件由 `sxhd.recreate` 自动生成（首行就写着「请勿手改」），
所以补充接口放在这个独立模块里，由 app.py 末尾一行挂上 —— 重新生成也不会丢。

补的都是**本地 404、线上有**的真实接口（实测发现）：
  · GET  /weixin/token            —— 嘉宾端 WS 拿 token 用；WS 协议依赖它
  · GET  /m/activity/winning/rains —— 抽奖（红包雨）轮次列表

响应必须与线上同构：`/weixin/*` 与 `/m/*` 都是**加密**的
（`ENCRYPT_PREFIXES`），所以这里复用 routes 的 `_reply` 约定。
"""
import json
import os
import re
import threading
import time
import uuid
from urllib.parse import urlencode

from flask import jsonify, make_response, redirect, request

try:
    from sxhd import crypto as _crypto
except Exception:                                    # pragma: no cover
    _crypto = None

import lottery_state as _ls

ACTIVITY_ID = 129015
UID = '57b4b7df448e4493bc80e31c58d45bad'
# 与 routes.py 保持一致：这些前缀的**成功**响应线上是密文，前端 axios
# 拦截器（admin useAppConfig、client/clientapp/webapps index）解出字符串后
# 再 JSON.parse。2026-12-06 直连实测修正旧说法 —— /verifier/*、/alone/*、
# /required **并非明文**：/verifier 与 /alone/<游戏> 是裸 token
# （application/json），/alone/setup、/required 是 `"«cipher»"`（text/plain）。
# 失败信封（status!=ok）线上是明文 JSON（见 routes._reply 的 status 门）。
# /upload/oss 是 el-upload 直传（不经 axios 拦截器），确实明文。
ENCRYPT_PREFIXES = ('/m/', '/weixin/', '/auth/', '/alone/', '/verifier/',
                    '/required')

# 本地 WS 用的一次性 token（原站是随机串且一次性；本地固定一个即可，
# 复刻端 ws 模块认这个值）
LOCAL_WS_TOKEN = 'rebuildlocaltoken0001'


# ---------------------------------------------------------------
# 素材 URL 本地化（**发送时**改写，磁盘存档保真 —— 与 serve_shim.rewrite_cdn
# 同一哲学/同一映射）。实现唯一化在 `sxhd/media.py`：生成物 routes.py 的
# `_reply` 与这里的 `_reply` 共用同一份映射与改写函数。
# ★ 曾各自拷一份：只有本文件挂了本地化，生成接口 setup/skins/categories
#   残留 1013 处原站主机（A7 实测）—— 两份实现必然漂移，故上提引擎层。
# 保留 `_localize_media` 这个名字以不动文件内其余调用点。
# ---------------------------------------------------------------
try:
    from sxhd.media import localize_media as _localize_media
except Exception:                                    # pragma: no cover
    _localize_media = None


def _reply(payload, path=''):
    """按线上约定返回：命中加密前缀且 status==ok 则回裸密文，否则明文 JSON。

    出口先做素材本地化（见 sxhd/media.py）—— 一处改、全接口覆盖。
    引号/裸包装不在这一层，由 serve_shim ①f 按路径族处理。
    """
    if _localize_media:
        payload = _localize_media(payload)
    if (_crypto and path and path.startswith(ENCRYPT_PREFIXES)
            and isinstance(payload, dict) and payload.get('status') == 'ok'):
        return _crypto.encrypt_text(json.dumps(payload, ensure_ascii=False))
    return jsonify(payload)


def register(app):
    """挂补充接口。由 server/app.py 末尾调用。"""

    # 公网最小安全闸（矩阵 F4）—— 手写模块 server/admin_guard.py。
    # 必须在最前挂 before_request：未授权请求不得进入任何业务/加密包装
    # （serve_shim 的 before_request 在后续注册，顺序上排它后面）。
    # 未设 SESSIONHD_ADMIN_TOKEN 时 install() 为 no-op（本地/内网零回归）。
    try:
        import admin_guard
        admin_guard.install(app)
    except Exception as _e:                          # pragma: no cover
        print(f'  ! admin_guard 挂载失败: {_e}')

    import stage
    stage.register(app)
    import game_assets
    game_assets.register(app)
    import lottery_ops
    lottery_ops.register(app)
    # 抽奖游戏管理总后台 /admin/console（手写层 server/console.py）
    import console
    console.register(app)

    # 抽奖状态表（轮次/奖品/中奖记录/参与池）建表 + 种默认轮次，幂等。
    _ls.init()

    # 原站后台入口 URL 的本地别名：采集时入口落盘为 output/admin/index.html
    # （见 scripts/collect_admin_vite.py:80），原站 URL /customer/index.html
    # 在本地也应可达（A2 的 manifest 声明了它）。
    @app.get('/admin/customer/index.html')
    def extra_admin_entry_alias():
        from flask import send_from_directory
        import os as _os
        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        return send_from_directory(_os.path.join(root, 'output', 'admin'), 'index.html')

    # ==================================================================
    # 哨兵资源垫片 —— `url("null")` / `url("undefined")` 的瞬时/裸路由请求
    #   原站前端模板在数据到达前会把图片地址绑成 null/undefined 字符串：
    #     · 大屏首帧：精灵图异步切片未完成时 `url("undefined")`（约 10 个
    #       玩法页共享）；
    #     · 手机端裸路由：留言页 textarea 的 border-image `url("null")`、
    #       抽奖盒/荣誉详情页的 background-image `url("undefined")`。
    #   浏览器把它们解析成同端字面量路径（/screen/undefined、/client/null
    #   ……），五端产物里没有同名文件，原样 404 会被离线巡检记成缺素材。
    #   这些值在视觉上本来就是「没有图」，回 1×1 透明 PNG 与失败加载等价，
    #   且**只登记这 6 条字面量路径**，不掩盖任何真实素材 404。
    #   ★ /webapps/undefined 是 fetch（API 语义），刻意不在垫片内。
    # ==================================================================
    import base64 as _b64
    _sentinel_png = _b64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
        'YAAAAAYAAjCB0C8AAAAASUVORK5CYII=')

    def _sentinel_asset():
        from flask import Response
        return Response(_sentinel_png, mimetype='image/png',
                        headers={'Cache-Control': 'public, max-age=86400'})

    for _end in ('client', 'clientapp', 'screen'):
        for _word in ('undefined', 'null'):
            app.add_url_rule('/%s/%s' % (_end, _word),
                             'extra_sentinel_%s_%s' % (_end, _word),
                             _sentinel_asset)

    # ==================================================================
    # 根路径入口页 —— 五端导航。
    # 没有它时 `http://127.0.0.1:18437/` 直接 404（只有带前缀的五端通），
    # 用户手动输根网址会以为服务没起。
    # ==================================================================
    @app.get('/')
    def extra_index():
        # 三个世界的入口页：?v=manual|console|wayfinding
        # ★ 排版搬到 `portal.py`（手写层，非生成物）——三套完整世界塞进本
        #   文件会让 5300 行再涨 800 行。数据仍由 portal.ends/live 实测。
        from flask import Response
        import portal
        return Response(portal.render(request.args.get('v')),
                        mimetype='text/html; charset=utf-8',
                        headers={'Cache-Control': 'no-store, must-revalidate'})

    # 旧版单世界入口页（深色通道列表）—— 死代码存档，不注册。
    #   已移到 server/legacy_index.py（2026-12-06，E4 能力沉淀，刀 10）；
    #   现行 `/` 由 portal.render 输出。回滚时 import render_legacy_index。

    # ==================================================================
    # /m/path 写方法（上次停留页）—— 已迁出为独立能力模块
    #   server/path_proxy.py（E4 能力沉淀，2026-12-06）
    #   2 符号回导：_read_last_path（guest_limit 接线）、
    #   extra_m_path_write（client_misc 接线）。
    # ==================================================================
    import types as _types
    import path_proxy as _path_proxy
    _pp = _path_proxy.register(app, _types.SimpleNamespace(reply=_reply))
    _read_last_path = _pp.last_path_read
    extra_m_path_write = _pp.m_path_write

    # ==================================================================
    # ==================================================================
    # 素材库 + 字典 —— 已迁出为独立能力模块
    #   server/material_library.py（E4 能力沉淀，2026-12-06）
    #   813 条素材列表 + asset 本地代理 + /dictionaries 字典信封；
    #   extra_material_libraries 被后续 _override_get 引用，回导。
    # ==================================================================
    import types as _types
    import material_library as _mat_lib
    _ml = _mat_lib.register(app, _types.SimpleNamespace(reply=_reply))
    extra_material_libraries = _ml.material_libraries

    @app.get('/weixin/token')
    def extra_weixin_token():
        """嘉宾端 WS 凭据。线上 data 就是 token 原文（见 references/ws-protocol.md）。"""
        return _reply({'status': 'ok', 'message': '', 'data': LOCAL_WS_TOKEN},
                      '/weixin/token')

    # — 验证码发送状态（获取验证码按钮的倒计时）
    # 能力：admin「我的账户」等页挂载时 VerifyCode 组件能拿到 0（无冷却）
    # 判据：GET /vcode/m/status?type=bind_mobile 回 {status:'ok',data:0}
    # 反例：修前本路径 404 → 组件 then 不执行，按钮无倒计时状态；
    #      线上快照 data/api2/vcode_m_status__type.json 实测为 {ok, data:0}。
    # 契约取证（产物）：admin/assets/VerifyCode-*.js
    #   `e = a.path === '/' ? 'vcode/status?type=' : 'vcode/m/status?type='`
    #   `r.get(e + t).then(...)`
    @app.get('/vcode/m/status', endpoint='extra_vcode_m_status')
    def extra_vcode_m_status():
        return _reply({'status': 'ok', 'message': '', 'data': 0}, request.path)

    @app.get('/vcode/status', endpoint='extra_vcode_status')
    def extra_vcode_status():
        return _reply({'status': 'ok', 'message': '', 'data': 0}, request.path)

    # ---- data/ 下 JSON 读写（多个能力模块共用，必须定义在使用之前）----
    _DATA_DIR = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')
    _SIGNIN_SRC = os.path.join(_DATA_DIR, 'api', 'admin', 'm_activity_setup_signin.json')

    def _read_json(name, default):
        try:
            with open(os.path.join(_DATA_DIR, name), encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return default

    def _write_json(name, obj):
        try:
            path = os.path.join(_DATA_DIR, name)
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(obj, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception:
            pass

    # ==================================================================
    # 抽奖 winning 族 —— 已迁出为独立能力模块
    #   server/winning_family.py（E4 能力沉淀，2026-12-06）
    #   _cat_of/_json_body/_override_get 被后续多段引用，全部回导。
    # ==================================================================
    import types as _types
    import winning_family as _winning_family
    _wf = _winning_family.register(app, _types.SimpleNamespace(
        reply=_reply, crypto=_crypto,
        read_json=_read_json, write_json=_write_json))
    _cat_of = _wf.cat_of
    _json_body = _wf.json_body
    _override_get = _wf.override_get
    _override_get('/m/material/libraries', extra_material_libraries)

    # ==================================================================
    # 后台「设置」页（starter/setting GET+PUT）—— 已迁出为独立能力模块
    #   server/starter_pages.py（E4 能力沉淀，2026-12-06，刀 9）
    #   与启动仪式保存同模块；注册在下方 launching 段位置（它用到
    #   _override_route，必须晚于该函数定义）。
    #   PUT /m/activity/setup/signin（皮肤联动签到背景）仍在下文原地。
    # ==================================================================

    # ==================================================================
    # 后台其余设置页 —— 巡检（scripts/audit_admin_pages.py）补齐
    #   405：签到设置/数据展示 GET m/activity/setup/signin（routes 只注册了 PUT）；
    #        图片墙/提问墙/留言墙/美梦成真 GET m/activity/guest/custom/groups（只有 POST）
    #   404：Logo/3D/马赛克签到 m/signin/card、区域签到 m/activity/brand/area/data、
    #        嘉宾展示 m/activity/other/honored
    #   200 但 data 类型不对：对对碰 m/activity/other/matchs（前端按数组 map）
    # ==================================================================

    # ★ routes.py 的桩常常是「同一个 rule 同时挂 GET+POST」。此时按方法
    #   直接换 view_func 会**互相覆盖**：先换 GET、再换 POST，GET 也变成了
    #   POST 的实现（实测直播页 GET 回「保存成功」、16 个保存页 POST 打到
    #   GET 包装器上静默不落盘）。改为「一个 rule 装一个按 method 分发的
    #   view」，各方法的 handler 分开记；没登记的方法回落到原桩。
    _route_handlers = {}
    _route_fallback = {}

    def _make_dispatch(path):
        def _dispatch(**kw):
            fn = _route_handlers.get(path, {}).get(request.method)
            if fn is None:
                fn = _route_fallback.get(path)
            if fn is None:
                return _reply({'status': 'ok', 'message': '操作成功'}, path)
            return fn(**kw)
        _dispatch.__name__ = 'dispatch_' + re.sub(
            r'[^0-9A-Za-z]+', '_', path).strip('_')
        _dispatch._extra_dispatch = True
        return _dispatch

    def _override_route(path, method, fn):
        """按方法覆盖路由实现（同 rule 多方法安全，互不覆盖）。"""
        for rule in app.url_map.iter_rules():
            if rule.rule != path or method not in (rule.methods or ()):
                continue
            ep = rule.endpoint
            cur = app.view_functions.get(ep)
            if (path not in _route_fallback
                    and not getattr(cur, '_extra_dispatch', False)):
                _route_fallback[path] = cur
            _route_handlers.setdefault(path, {})[method] = fn
            app.view_functions[ep] = _make_dispatch(path)
        return bool(_route_handlers.get(path, {}).get(method))

    # ==================================================================
    # ==================================================================
    # 活动 CRUD —— 已迁出为独立能力模块
    #   server/activity_crud.py（E4 能力沉淀，2026-12-06）
    #   8 符号回导：尾段注册（register() 末尾）与支付段 _act_upsert 复用。
    # ==================================================================
    import types as _types
    import activity_crud as _activity_crud
    _ac = _activity_crud.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json,
        # 惰性转发：_setting_patch_for 在下方 admin_settings 段才回导
        setting_patch_for=lambda *a, **k: _setting_patch_for(*a, **k)))
    extra_activities_get = _ac.activities_get
    extra_activities_save = _ac.activities_save
    extra_activities_delete = _ac.activities_delete
    extra_activity_setup = _ac.activity_setup
    extra_activity_setup_time = _ac.activity_setup_time
    extra_activities_publish = _ac.activities_publish
    extra_activities_clone = _ac.activities_clone
    _act_upsert = _ac.act_upsert

    # ==================================================================
    # 支付即发布 + 客户端杂项补缺 —— 已迁出为独立能力模块
    #   server/client_misc.py（E4 能力沉淀，2026-12-06）
    #   37 个端点；4 符号回导（archived_list 被 lottery 接线与 koiStore
    #   引用、welcome_load 被 chat 接线引用、pay_order/pay 尾段注册）。
    # ==================================================================
    import types as _types
    import client_misc as _client_misc
    _cm = _client_misc.register(app, _types.SimpleNamespace(
        reply=_reply, override_route=_override_route,
        read_json=_read_json, write_json=_write_json,
        json_body=_json_body, data_dir=_DATA_DIR,
        localize_media=_localize_media, activity_id=ACTIVITY_ID,
        signin_src=_SIGNIN_SRC, act_upsert=_act_upsert,
        m_path_write=extra_m_path_write))
    _archived_list = _cm.archived_list
    _welcome_load = _cm.welcome_load
    extra_pay_order = _cm.pay_order
    extra_pay = _cm.pay
    # ==================================================================
    # 直播推流开关 —— 独立能力模块
    #   server/live_toggle.py（PURPOSE §3「直播需真实推流」本地实现，
    #   2026-12-09）。setup.live 经 apply_hudongs 包装统一改写；
    #   /weixin/guest/signin/live 按 data/live_setting.json 返回推流
    #   地址或原站同款「直播未开启」。
    # ==================================================================
    import types as _types
    import live_toggle as _live_toggle
    _live_toggle.register(app, _types.SimpleNamespace(
        reply=_reply, override_route=_override_route,
        json_body=_json_body, write_json=_write_json))
    # ==================================================================
    # 幸运抽奖 / 红包奖品族 —— 已迁出为独立能力模块
    #   server/lottery_settings.py（E4 能力沉淀，2026-12-06）
    #   27 个设置页的轮次/奖品/名单/奖券真值经 lottery_state 落库；
    #   下列 7 个符号被本文件后续段落引用，从 register() 返回值回导。
    # ==================================================================
    import types as _types
    import lottery_settings as _lottery_settings
    _lot = _lottery_settings.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, override_route=_override_route,
        override_get=_override_get, activity_id=ACTIVITY_ID,
        archived_list=_archived_list, localize_media=_localize_media))
    _LOTTERY = _lot.lottery
    _LOTTERY_SETS = _lot.lottery_sets
    _TICKETS_FILE = _lot.tickets_file
    _simple_ids = _lot.simple_ids
    _simple_page = _lot.simple_page
    _roster_rows = _lot.roster_rows
    _client_identify = _lot.client_identify
    # Excel 导入块的盲盒/弹珠奖品导入与奖券导入调用它们（2026-12-06 补回导）
    _items_set = _lot.items_set
    _ticket_rows = _lot.ticket_rows

    # ==================================================================
    # ==================================================================
    # 核销链接 + 核销页 + 发放流水 —— 已迁出为独立能力模块
    #   server/verify_winning.py（E4 能力沉淀，2026-12-06）
    #   核销页 POST 落库 winning_record + lottery_grants 流水；无回导符号。
    # ==================================================================
    import types as _types
    import verify_winning as _verify_winning
    _verify_winning.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, override_route=_override_route))

    # ==================================================================
    # 核销授权 —— 独立能力模块
    #   server/verifier_auth.py（PURPOSE §3 核销闸门，2026-12-09）。
    #   data/verifier_auth.json 三态（''未申请/'0'审核中/'1'已授权）；
    #   /verifier/* 六个端点：未授权逐字「权限不足」，授权后
    #   issue_grant() 真落库（winning_record.status + lottery_grants 流水）。
    # ==================================================================
    import types as _types
    import verifier_auth as _verifier_auth
    _verifier_auth.register(app, _types.SimpleNamespace(
        reply=_reply, override_route=_override_route,
        json_body=_json_body))

    # 注：活动直播的 GET/POST 实现在 604 行附近（本文件上部），
    # 这里曾经又注册过一份（extra_activity_live），永远匹配不到，已删。

    # ==================================================================
    # 泛化 Mock —— 已迁出为独立能力模块
    #   server/general_mock.py（E4 能力沉淀，2026-12-06）
    #   101 个缺失端点塌缩成 6 个模式；块内函数块外零引用，无回导。
    # ==================================================================
    import types as _types
    import general_mock as _general_mock
    _general_mock.register(app, _types.SimpleNamespace(
        reply=_reply, override_route=_override_route,
        client_identify=_client_identify, local_ws_token=LOCAL_WS_TOKEN))

    # ==================================================================
    # 后台「互动消息」组 —— 已迁出为独立能力模块
    #   server/chat_config.py（E4 能力沉淀，2026-12-06）
    #   9 页配置/列表/选项 + 气泡/礼物/PA 模式；无符号被后续段落引用。
    # ==================================================================
    import types as _types
    import chat_config as _chat_config
    _chat_config.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, override_route=_override_route,
        activity_id=ACTIVITY_ID, welcome_load=_welcome_load))

    # ==================================================================
    # 趣味游戏族 —— 已迁出为独立能力模块
    #   server/game_family.py（E4 能力沉淀，2026-12-06）
    #   21 类游戏 CRUD + 待分配奖品暂存；_game_cat 被结果页段引用，回导。
    # ==================================================================
    import types as _types
    import game_family as _game_family
    _gf = _game_family.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, override_route=_override_route))
    _game_cat = _gf.game_cat
    # ==================================================================
    # 后台保存 405 族 —— 已迁出为独立能力模块
    #   server/admin_settings.py（E4 能力沉淀，2026-12-06）
    #   9 个符号被后续段落引用（前端契约补漏/活动 CRUD 等），逐个回导。
    # ==================================================================
    import types as _types
    import admin_settings as _admin_settings
    _as = _admin_settings.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, override_route=_override_route,
        route_fallback=_route_fallback, crypto=_crypto,
        simple_ids=_simple_ids))
    _SETTING_FILE = _as.SETTING_FILE
    _has_method = _as.has_method
    _original_get = _as.original_get
    _register_list_crud = _as.register_list_crud
    _register_save = _as.register_save
    _save_setting = _as.save_setting
    _setting_all = _as.setting_all
    _setting_patch_for = _as.setting_patch_for
    _wrap_get_with_patch = _as.wrap_get_with_patch

    # ==================================================================
    # ==================================================================
    # 人数上限全部解除 —— 已迁出为独立能力模块
    #   server/guest_limit.py（E4 能力沉淀，2026-12-06）
    #   三档额度统一 100000 + setup 回显覆盖；_GUEST_LIMIT 被下文契约补漏段
    #   嵌套函数在请求期引用，回导。
    # ==================================================================
    import types as _types
    import guest_limit as _guest_limit
    _gl = _guest_limit.register(app, _types.SimpleNamespace(
        reply=_reply, crypto=_crypto, original_get=_original_get,
        override_route=_override_route, read_last_path=_read_last_path))
    _GUEST_LIMIT = _gl.guest_limit

    # ==================================================================
    # 前端产物契约补漏 —— 已迁出为独立能力模块
    #   server/fe_contract.py（E4 能力沉淀，2026-12-06）
    #   25 条 METHOD-GAP/PATH-GAP；无回导。_GUEST_LIMIT 取自上方
    #   guest_limit 接线（勿调换两段顺序，否则 guestLimit 回显为 null）。
    # ==================================================================
    import types as _types
    import fe_contract as _fe_contract
    _fc = _fe_contract.register(app, _types.SimpleNamespace(
        reply=_reply, override_route=_override_route,
        read_json=_read_json, write_json=_write_json,
        json_body=_json_body, save_setting=_save_setting,
        register_save=_register_save, setting_patch_for=_setting_patch_for,
        wrap_get_with_patch=_wrap_get_with_patch, crypto=_crypto,
        simple_ids=_simple_ids, simple_page=_simple_page,
        roster_rows=_roster_rows, has_method=_has_method,
        original_get=_original_get, setting_all=_setting_all,
        setting_file=_SETTING_FILE, guest_limit=_GUEST_LIMIT,
        activity_id=ACTIVITY_ID))
    # round_list 需要给 routes.py 静态桩补方法（PUT/DELETE 不在 rule.methods
    # 时 Werkzeug 在 405 阶段短路，dispatcher 收不到请求）。
    _ensure_rule_methods = _fc.ensure_rule_methods
    # ==================================================================
    # 文件上传（OSS 直传本地化）—— 已迁出为独立能力模块
    #   server/file_upload.py（E4 能力沉淀，2026-12-06）
    #   policy 回本地 + 落 data/uploads + /uploads 静态回显；无回导符号。
    # ==================================================================
    import types as _types
    import file_upload as _file_upload
    _file_upload.register(app, _types.SimpleNamespace(
        reply=_reply, original_get=_original_get,
        override_route=_override_route))

    # ==================================================================
    # Excel 导入（服务端解析入库）—— 已迁出为独立能力模块
    #   server/xlsx_import.py（E4 能力沉淀，2026-12-06）
    #   依赖经 ctx 注入；含 13 处 _ensure_route 修复（routes.py 桩里没有
    #   这些路径时 _override_route 静默返回 False → 名单/成绩/评委/
    #   答题库 stores/愿望详情 页面 405/404，前端确实在调）。
    # ==================================================================
    import types as _types
    import xlsx_import as _xlsx_import
    _xi = _xlsx_import.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, write_json=_write_json,
        json_body=_json_body, override_route=_override_route,
        simple_ids=_simple_ids, lottery=_LOTTERY,
        lottery_sets=_LOTTERY_SETS, tickets_file=_TICKETS_FILE,
        activity_id=ACTIVITY_ID, items_set=_items_set,
        ticket_rows=_ticket_rows))
    # _page_of 随 Excel 块迁入 xlsx_import；下方组合玩法列表/自定义嘉宾
    # 列表仍请求期调用它，必须回导（2026-12-06 拆分后补）。
    _page_of = _xi.page_of

    # ==================================================================
    # /m/koiStore —— 线上回**数组**（锦鲤素材：code/previewImage/lineImage/
    #   partitionImage），而 routes.py 的桩回 data:{}，Koi 页 `D.value.map`
    #   直接 TypeError。有登录态采集存档（data/decrypted/m__koiStore.json）
    #   时回真实 3 条（fish01~03），缺失回退光晕图桩。
    # ==================================================================
    # routes.py 已有该路由（桩），这里只换实现，避免重复注册同一 rule。
    def extra_koi_store():
        rows = _archived_list('m__koiStore.json')
        if not rows:
            img = '/admin/cdn-res/yjhdv3/20241211/c053ff54e0ff4c6db04f0dd46227536f.png'
            rows = [{'id': i, 'code': 'koi_%d' % i, 'name': '锦鲤 %d' % i,
                     'image': img, 'previewImage': img} for i in (1, 2, 3)]
        return _reply({'status': 'ok', 'message': '',
                       'data': _localize_media(rows)}, request.path)

    _override_route('/m/koiStore', 'GET', extra_koi_store)

    # ==================================================================
    # 结果页/详情页补缺 —— 已迁出为独立能力模块
    #   server/result_pages.py（E4 能力沉淀，2026-12-06）
    #   8 个结果页 404 端点；_page_of 来自 xlsx_import 回导。
    # ==================================================================
    import types as _types
    import result_pages as _result_pages
    _result_pages.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, activity_id=ACTIVITY_ID,
        game_cat=_game_cat, page_of=_page_of))

    # ==================================================================
    # 四类轮次列表（抢歌/观点PK/业绩目标/抢答）—— 双消费契约
    #   server/round_list.py（2026-12-07）
    #   列表无参 GET 必须回**数组**，GET <id> 回单对象（编辑回填 +
    #   结果页共用）；落 lottery_state 轮次表，跨端同源。
    #   必须在 fe_contract / result_pages 之后注册（覆盖它们的旧桩
    #   与骨架）。game_collection 来自 game_family：routes.py 的静态
    #   `/m/activity/game/sings` 桩优先于 <gname> 通配 rule。
    # ==================================================================
    import round_list as _round_list
    _round_list.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, override_route=_override_route,
        ensure_rule_methods=_ensure_rule_methods, page_of=_page_of,
        game_collection=_gf.collection, activity_id=ACTIVITY_ID))

    # ==================================================================
    # 现场投票选项库 —— server/vote_options.py（E4 能力沉淀，2026-12-06）
    #   VoteOptionDialog 的 4 条接口（分页 GET / list / POST / PUT）
    #   本地此前全 404；routes.py 无对应 rule，模块内 _ensure_route
    #   模式 add_url_rule 补挂。落 data/vote_options.json。
    # ==================================================================
    import types as _types
    import vote_options as _vote_options
    _vote_options.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, write_json=_write_json,
        json_body=_json_body, override_route=_override_route,
        activity_id=ACTIVITY_ID))

    # ==================================================================
    # 自定义图形 —— server/pixel_graphs.py（E4 能力沉淀，2026-12-06）
    #   启动仪式/点亮Logo「选择Logo」的 pixelGraphs 数据源；routes.py
    #   桩返回 data:{} 对象导致 pixelGraphList 恒空、「请选择Logo」永不过。
    #   GET/POST/DELETE /m/activity/pixelGraphs + /m/avatar/shapes。
    # ==================================================================
    import pixel_graphs as _pixel_graphs
    _pixel_graphs.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, write_json=_write_json,
        json_body=_json_body, override_route=_override_route))

    # ==================================================================
    # 启动仪式设置/保存 —— server/starter_pages.py（E4 能力沉淀，2026-12-06，刀 9）
    #   starter/setting   GET+PUT（设置页回显/保存，落 data/site_setting.json）
    #   starter/launching GET+PUT（启动页回读/保存，落
    #   data/starter_launching.json；routes.py 桩只挂 GET/POST，PUT 由模块补）
    # ==================================================================
    import starter_pages as _starter_pages
    _starter_pages.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, write_json=_write_json,
        json_body=_json_body, override_get=_override_get,
        override_route=_override_route))

    # ==================================================================
    # 订货会商品/轮次保存 —— server/sale_goods.py（E4 能力沉淀，2026-12-06）
    #   轮次「请配置商品列表」的选项源 GET /m/activity/other/sale/goods/list
    #   被 routes.py 桩写成 data:{}（对象非数组）→ 选择器恒空；商品弹窗
    #   POST/PUT /m/activity/other/sale/goods 也需落库才有列表。补裸数组
    #   + 商品 CRUD + 轮次 POST/PUT /m/activity/other/sales 落盘（与
    #   fe_contract 详情 GET sales/<id> 同源）。
    # ==================================================================
    import sale_goods as _sale_goods
    _sale_goods.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, write_json=_write_json,
        json_body=_json_body, override_route=_override_route))

    # 嘉宾队伍 —— server/guest_teams.py（2026-12-06）
    #   拔河「选择队伍」弹窗数据源 GET /m/activity/guest/teams；本地此前
    #   400/404 完全未注册 → 列表恒空 → 「请配置游戏队伍」永不过。
    import guest_teams as _guest_teams
    _guest_teams.register(app, _types.SimpleNamespace(
        reply=_reply, read_json=_read_json, write_json=_write_json,
        json_body=_json_body, override_route=_override_route))

    # 位置限制保存 —— /m/activity/other/location（2026-12-06）
    #   routes.py 桩 GET+POST 恒回 data:{}（不落盘）→ 定位列表恒空、
    #   「请添加活动定位」永不过（locationList 长度校验，Location-*.js）。
    #   补 POST/PUT 落 admin_settings stash + GET 合并回读。
    #   注：「添加定位」弹窗依赖华为地图 JS SDK（外网 key+瓦片），离线
    #   无法地图选点 —— 该弹窗本身为硬边界，选择/保存链路可验。
    _register_save('/m/activity/other/location', ['POST', 'PUT'],
                   merge_get=True)

    # ==================================================================
    # 客户端入口与鉴权 —— 已迁出为独立能力模块
    #   server/client_entries.py（E4 能力沉淀，2026-12-06）
    #   嘉宾/客户/合作/auth 入口 + before_request 页面网关 + 加密包装；
    #   无回导。注册时机保持在活动 CRUD 尾段注册之前（before_request 时序）。
    # ==================================================================
    import types as _types
    import client_entries as _client_entries
    _client_entries.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, write_json=_write_json,
        override_route=_override_route, page_of=_page_of,
        read_json=_read_json, save_setting=_save_setting,
        setting_patch_for=_setting_patch_for))

    # ==================================================================
    # 活动 CRUD —— **必须在这里（register() 最后）注册**。
    #   上面两处会抢同一个 rule：
    #     · _register_save('/m/customer/activities', ['PUT'])
    #     · _register_list_fill('/m/customer/activities', …, get_keep=True)
    #       （POST 写 activities_extra_stash.json，而保留的 GET 从不读它）
    #     · extra_activity_list（GET 回 api2 静态行）
    #   实测：写在前面 → POST 回「操作成功」、expiryDays 落进无人读的 stash。
    # ==================================================================
    for _m, _fn in (('GET', extra_activities_get),
                    ('POST', extra_activities_save),
                    ('PUT', extra_activities_save),
                    ('DELETE', extra_activities_delete)):
        _override_route('/m/customer/activities', _m, _fn)
    for _m in ('GET', 'POST'):
        _override_route('/m/customer/activity/setup', _m, extra_activity_setup)
        _override_route('/m/customer/activity/setup/time', _m,
                        extra_activity_setup_time)
    for _m in ('POST', 'PUT'):
        _override_route('/m/customer/activities/publish', _m,
                        extra_activities_publish)
    _override_route('/m/customer/activities/clone', 'POST',
                    extra_activities_clone)
    # 支付链两条（routes.py:1526/1530 是 {data:{}} 桩，必须覆盖）
    _override_route('/m/customer/pay/order', 'POST', extra_pay_order)
    _override_route('/m/customer/pay', 'POST', extra_pay)

    # ==================================================================
    # 客户设计器平台资源 —— 独立能力模块
    #   server/designer_api.py（2026-12-07）
    #   brand/tree · h5site/icons · h5site/templates · contract/anivideos ·
    #   fontFamilies · other/contracts · other/contract/elements；
    #   welcome 的读写闭环仍在 client_misc.py（designer_welcome 同库）。
    # ★ 必须注册在 admin_settings（other/contracts 的 _register_list_crud）
    #   之后，否则 GET 覆盖不到已注册的同 rule（会变成两条路由）。
    # ==================================================================
    import types as _types
    import designer_api as _designer_api
    _designer_api.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        override_route=_override_route, activity_id=ACTIVITY_ID))

    # 前端产物引用、本地 404 的后台接口补齐（server/api_gaps.py，2026-12-11）
    import api_gaps as _api_gaps
    _api_gaps.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, register_list_crud=_register_list_crud,
        register_save=_register_save, override_route=_override_route))

    # ==================================================================
    # 三通道适配器（打款/物流/短信）—— server/channels/（2026-12-08）
    #   POST /m/activity/lottery/grants/dispatch  发放流水 pending → 打款
    #   GET  /m/logistics/tracking                物流轨迹
    #   POST /m/sms/send                          短信（mock 落 sms_outbox）
    #   GET  /m/channels/status                   通道档位与配置完成度
    # 默认 mock 档位开箱闭环；env(SESSIONHD_*) / data/channels.json
    # 配齐即切微信商家转账 / 支付宝转账 / 快递100·快递鸟 / 阿里云·腾讯云短信。
    # ==================================================================
    import channels as _channels
    _channels.register(app, _types.SimpleNamespace(
        reply=_reply, json_body=_json_body, read_json=_read_json,
        write_json=_write_json, override_route=_override_route,
        activity_id=ACTIVITY_ID))

    # ==================================================================
    # 平台能力：直播 / 微信 JSSDK / 客户账号 —— server/platform_ext.py
    #   GET  /weixin/guest/signin/live  配置了拉流地址即回 {pullAddress}
    #       （data/live.json 或 SESSIONHD_LIVE_PULL_ADDRESS；未配置保持
    #        原桩「直播未开启」）
    #   vcode/*、login、register、forgot  客户账号体系（验证码走短信通道，
    #       mock 档位落 data/sms_outbox.json；SESSIONHD_CUSTOMER_AUTH=1 时
    #       m/customer/me 强制会话校验）
    #   /auth/passed/setup 出口注入 data.live 与 data.jssdk 四元组
    #       （jssdk.py：配 SESSIONHD_WECHAT_APPID/APPSECRET 走官方真签名）
    # ==================================================================
    try:
        import platform_ext
        platform_ext.register(app)
    except Exception as _e:                              # pragma: no cover
        print(f'  ! platform_ext 挂载失败: {_e}')

    # ==================================================================
    # 全量数据库本地化回放（SESSIONHD_DB_SOURCE=1 时启用；默认零回归）。
    # 数据源 data/db_dump/latest/，采集器 capability/db_localize.py。
    # ==================================================================
    try:
        import db_source
        db_source.register(app)
    except Exception as _e:                              # pragma: no cover
        print(f'  ! db_source 挂载失败: {_e}')

    # ==================================================================
    # 头像专项（2026-12-09）：假头像池 + 统一兑底 + 漫画头像端点。
    #   GET /m/avatar-pool/<avatar_数字.jpg>（只读、防穿越）
    #   GET /m/avatar-hosted/<hosted_hex.jpg>（71 个原站头像下载物）
    #   GET /m/avatar-initial.svg?t=<首字>（池缺失时兑底）
    #   POST/DELETE /weixin|/guest/avatar/effect（前端漫画头像调用，原站有）
    # 缓存 avatar/.md5cache.json 在池目录内（git 已排除 /avatar/）。
    # ==================================================================
    try:
        import avatars
        avatars.register(app)
    except Exception as _e:                              # pragma: no cover
        print(f'  ! avatars 挂载失败: {_e}')

    # ==================================================================
    # 品牌配置 + 运行时注入（2026-12-09 用户指令：改名 + 后台可配 logo/图片）。
    #   data/brand.json 存 {name_cn, logo_square, logo_bar, ...}；
    #   serve_shim 发送 HTML/JS 时把原站名「思讯互动」替换为配置名、
    #   槽位 logo 引用替换为自定义图 —— 磁盘存档保真，配置页即时生效。
    #   API：/brand/setting（GET/POST）· /brand/logo（POST 上传）
    #   页面：/admin/brand-settings.html
    # ==================================================================
    try:
        import brand
        brand.register(app)
    except Exception as _e:                              # pragma: no cover
        print(f'  ! brand 挂载失败: {_e}')

    # ==================================================================
    # 发送时改写 WS 地址（见 server/serve_shim.py）。
    # 磁盘文件保持与线上字节一致，只在响应里把硬编码的
    #   `wss://`+window.location.hostname
    # 换成协议/端口自适应的表达式 —— 否则本地玩法页全部卡在等待态。
    # ==================================================================
    try:
        import serve_shim
        serve_shim.register(app)
    except Exception as _e:                              # pragma: no cover
        print(f'  ! serve_shim 挂载失败: {_e}')
