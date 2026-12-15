"""后台互动消息（chat）组 —— 9 页配置/列表/选项 + 气泡/礼物/PA 模式（唯一实现）。

能力 / 判据 / 反例
------------------
能力：后台「互动消息」组 9 页的服务端真值：chat 配置（对象，默认骨架 +
      data/chat_configs.json 持久化）、消息列表（分页信封 {no,size,
      totalPages,totalElements,dataList}）、行 upsert/delete、选项类接口
      （gifts/rosters/bubbles/pa 模式，裸数组）、欢迎语加载（_welcome_load
      联动 site_prefs）、图片素材列表。默认值取自后台构建产物里各组件的
      初始化 model（admin assets 实读）。
判据：GET 配置回对象（含默认值而非空 {}）→ PUT/POST 保存后回读一致；
      列表 GET 回分页信封；行 POST/DELETE 后列表增减；选项接口是数组。
反例：routes.py 里 27 条 chat/* 桩回 {"data": {}} —— 前端 el-table 的
      data 为 undefined，`a.filter is not a function`（霸屏页实测，
      添加按钮全失灵）；选项接口回对象则 `.forEach is not a function`。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1962..2433（472 行，40 个顶层符号）。无符号被块外引用。
注册仍在原位置调用 —— 同 rule 的匹配优先级与拆分前一致。
"""
import json
import time
from types import SimpleNamespace

from flask import request


def register(app, ctx):
    """挂载互动消息组（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _override_route = ctx.override_route
    ACTIVITY_ID = ctx.activity_id
    _welcome_load = ctx.welcome_load

    # ==================================================================
    # 后台「互动消息」组 9 页 —— /m/activity/chat/* 配置 / 列表 / 选项
    #
    # routes.py 里 27 条 chat/* 全是 `{"data": {}}` 空对象桩。前端拿到配置
    # 直接回填表单/表格，空对象会让页面在保存后崩溃：
    #   · 保存 → 回读 GET 配置 → el-table 的 data 为 undefined →
    #     `TypeError: a.filter is not a function`（霸屏页实测，添加按钮全失灵）
    #   · 选项接口（gifts/rosters/bubbles）回对象 → `.forEach is not a function`
    # 这里统一按「默认骨架 + data/chat_configs.json 持久化」重实现：
    #   配置类 = 对象（GET 回显 / POST·PUT 保存）
    #   列表类 = 分页信封 {no,size,totalPages,totalElements,dataList}
    #   选项类 = 裸数组
    # 默认值取自后台构建产物里各组件的初始化 model（admin assets 实读）。
    # ==================================================================
    _CHAT_FILE = 'chat_configs.json'
    _CHAT_DEFAULTS = {
        'pa': {
            'mode': 'free', 'freeDuration': 10,
            'paQuickList': [], 'paSpecList': [],
            'paRosterList': [], 'paPatternCodeList': [],
        },
        'barrage': {
            'patternCode': 'barrage_default', 'patternName': '气泡',
            'cycle': '1', 'showHeadimg': '1', 'showNickname': '1',
            'position': 'a', 'speed': 3, 'size': ['4'], 'opacity': 1,
            'selectMode': 'free',
            'bubbleList': ['default', 'py_orange', 'ml_red', 'hl_blue',
                           'qc_green', 'cw_gray', 'sj_purple'],
            'groupBubbleMap': {}, 'countLimit': 0,
        },
        'super_barrage': {
            'mode': 'free', 'freeCount': 10,
            'bubbleList': ['super_horse', 'super_purple', 'super_golden',
                           'super_blue', 'super_cloud'],
            'direction': 'r2l', 'speed': 3, 'price': 1,
            'quickList': [], 'rosterList': [],
        },
        'zan': {
            'emoji': ['https://static.newstartjx.com/static/image/skins/icon/'
                      '%d.png' % i for i in range(1, 5)],
            'iconSrc': 'https://static.newstartjx.com/static/image/skins/icon/zan.png',
            # 线上无参探测（clientapp__api_probe）：{activityId,zanCount}；
            # 而前端 `U.get('chat/zan').then(e=>e.emoji...)` 读 emoji。
            # 两种形状并存 → 合并返回（前端读 emoji，其它消费者读 zanCount）。
            'activityId': ACTIVITY_ID,
            'zanCount': 0,
        },
        'reward': {
            'patternCode': 'reward_default', 'mode': 'free',
            'freeVoucher': 10, 'title': '', 'zanStatus': '1', 'zanLimit': 1,
        },
        'grab_packet': {'minAmount': 10, 'blessWords': '恭喜发财，大吉大利'},
        'wall': {
            'patternCode': 'wall_default', 'skinCode': 'default',
            'style': 'center', 'cycle': '1', 'autoScroll': '1',
            'showNickname': '1', 'showHeadimg': '1', 'countLimit': 0,
        },
        'message_setting': {
            'messageVerify': '0', 'paVerify': '0', 'grabPacketVerify': '0',
            'rewardVerify': '0', 'countLimit': 0, 'superBarrageVerify': '0',
        },
    }

    def _chat_all():
        obj = _read_json(_CHAT_FILE, {})
        return obj if isinstance(obj, dict) else {}

    def _chat_get(key):
        data = json.loads(json.dumps(_CHAT_DEFAULTS.get(key, {}),
                                     ensure_ascii=False))
        saved = _chat_all().get(key)
        if isinstance(saved, dict):
            data.update(saved)
        return data

    def _chat_save(key, body):
        data = _chat_get(key)
        if isinstance(body, dict):
            data.update(body)
        obj = _chat_all()
        obj[key] = data
        _write_json(_CHAT_FILE, obj)
        return data

    def _chat_cfg(path, key):
        def _view():
            if request.method == 'GET':
                return _reply({'status': 'ok', 'message': '',
                               'data': _chat_get(key)}, path)
            body = _json_body()
            data = _chat_save(key, body if isinstance(body, dict) else {})
            return _reply({'status': 'ok', 'message': '保存成功',
                           'data': data}, path)
        app.add_url_rule(path, endpoint='extra_chat_cfg_%s' % key,
                         view_func=_view, methods=['GET', 'POST', 'PUT'])
        for _m in ('GET', 'POST', 'PUT'):
            _override_route(path, _m, _view)

    for _path, _key in (
            ('/m/activity/chat/pa', 'pa'),
            ('/m/activity/chat/barrage', 'barrage'),
            ('/m/activity/chat/super_barrage', 'super_barrage'),
            ('/m/activity/chat/zan', 'zan'),
            ('/m/activity/chat/reward', 'reward'),
            ('/m/activity/chat/grab_packet', 'grab_packet'),
            ('/m/activity/chat/wall', 'wall'),
            ('/m/activity/chat/message/setting', 'message_setting')):
        _chat_cfg(_path, _key)

    # ── 列表类：后台表格（分页信封）＋ 行增删改落盘 ──
    def _chat_rows(key):
        rows = _chat_all().get('rows_' + key)
        return rows if isinstance(rows, list) else []

    def _chat_rows_save(key, rows):
        obj = _chat_all()
        obj['rows_' + key] = rows
        _write_json(_CHAT_FILE, obj)

    def _chat_row_upsert(key, body):
        rows = _chat_rows(key)
        rid = body.get('id')
        for i, r in enumerate(rows):
            if rid is not None and r.get('id') == rid:
                merged = dict(r)
                merged.update(body)
                rows[i] = merged
                _chat_rows_save(key, rows)
                return merged
        body.setdefault('id', int(time.time() * 1000) % 100000000)
        body.setdefault('createTime', time.strftime('%Y-%m-%d %H:%M:%S'))
        rows.insert(0, body)
        _chat_rows_save(key, rows)
        return body

    def _chat_row_delete(key, ids):
        if not isinstance(ids, list):
            return
        rows = [r for r in _chat_rows(key) if r.get('id') not in ids]
        _chat_rows_save(key, rows)

    def _chat_page(rows, size=10):
        total = len(rows)
        return {'pageable': True, 'no': 1, 'size': size,
                'totalPages': (total + size - 1) // size,
                'totalElements': total, 'dataList': rows[:size]}

    def _chat_list(path, key):
        def _view():
            if request.method in ('POST', 'PUT'):
                body = _json_body()
                body = body if isinstance(body, dict) else {}
                saved = _chat_row_upsert(key, body)
                return _reply({'status': 'ok', 'message': '操作成功',
                               'data': saved}, path)
            if request.method == 'DELETE':
                body = _json_body()
                if isinstance(body, dict):
                    _chat_row_delete(key, body.get('idList'))
                return _reply({'status': 'ok', 'message': '操作成功'}, path)
            return _reply({'status': 'ok', 'message': '',
                           'data': _chat_page(_chat_rows(key))}, path)
        app.add_url_rule(path, endpoint='extra_chat_list_%s' % key,
                         view_func=_view,
                         methods=['GET', 'POST', 'PUT', 'DELETE'])
        for _m in ('GET', 'POST', 'PUT', 'DELETE'):
            _override_route(path, _m, _view)

    for _path, _key in (
            ('/m/activity/chat/pa/details', 'pa_details'),
            ('/m/activity/chat/reward/details', 'reward_details'),
            ('/m/activity/chat/reward/rosters', 'reward_rosters'),
            ('/m/activity/chat/reward/zans', 'reward_zans'),
            ('/m/activity/chat/grab_packet/details', 'grab_packet_details'),
            ('/m/activity/chat/grab_packet/lucks', 'grab_packet_lucks'),
            ('/m/activity/chat/messages', 'messages'),
            ('/m/activity/chat/virtual/guests', 'virtual_guests'),
            ('/m/activity/chat/virtual/messages', 'virtual_messages')):
        _chat_list(_path, _key)

    # 清空消息（前端 PUT，routes.py 只注册了 GET/POST）
    @app.put('/m/activity/chat/messages/clear',
             endpoint='extra_chat_messages_clear')
    def extra_chat_messages_clear():
        _chat_rows_save('messages', [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.put('/m/activity/chat/virtual/messages/clear',
             endpoint='extra_chat_virtual_clear')
    def extra_chat_virtual_clear():
        _chat_rows_save('virtual_messages', [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # 虚拟角色详情/编辑/删除（前端 GET/PUT/DELETE <base>/<id>）
    @app.route('/m/activity/chat/virtual/guests/<int:rid>',
               methods=['GET', 'PUT', 'DELETE'],
               endpoint='extra_chat_virtual_guest')
    def extra_chat_virtual_guest(rid):
        if request.method == 'GET':
            for r in _chat_rows('virtual_guests'):
                if r.get('id') == rid:
                    return _reply({'status': 'ok', 'message': '', 'data': r},
                                  request.path)
            return _reply({'status': 'ok', 'message': '', 'data': {}},
                          request.path)
        if request.method == 'DELETE':
            _chat_row_delete('virtual_guests', [rid])
            return _reply({'status': 'ok', 'message': '操作成功'}, request.path)
        body = _json_body()
        body = body if isinstance(body, dict) else {}
        body['id'] = rid
        saved = _chat_row_upsert('virtual_guests', body)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': saved},
                      request.path)

    # ── 选项类：裸数组（打赏对象/礼物/霸屏图案）──
    @app.route('/m/activity/chat/reward/rosters/list',
               methods=['GET', 'POST'], endpoint='extra_chat_roster_list')
    def extra_chat_roster_list():
        return _reply({'status': 'ok', 'message': '',
                       'data': _chat_rows('reward_rosters')}, request.path)

    _override_route('/m/activity/chat/reward/rosters/list', 'GET',
                    extra_chat_roster_list)

    _PA_PATTERN_TYPES = (('money', '重金霸屏'), ('birthday', '生日霸屏'),
                         ('friend', '相亲交友'))

    @app.route('/m/activity/chat/pa/pattern', methods=['GET', 'POST'],
               endpoint='extra_chat_pa_pattern')
    def extra_chat_pa_pattern():
        rows = []
        for i, (code, name) in enumerate(_PA_PATTERN_TYPES, 1):
            rows.append({'id': i, 'type': code, 'code': '%s_default' % code,
                         'name': name, 'clientPreview': '',
                         'duration': 10, 'price': 1})
        return _reply({'status': 'ok', 'message': '', 'data': rows},
                      request.path)

    _override_route('/m/activity/chat/pa/pattern', 'GET', extra_chat_pa_pattern)

    @app.route('/m/activity/chat/reward/gifts',
               methods=['GET', 'POST', 'PUT'],
               endpoint='extra_chat_reward_gifts')
    def extra_chat_reward_gifts():
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _chat_rows('reward_gifts')}, request.path)
        body = _json_body()
        if isinstance(body, dict) and isinstance(body.get('rewardGiftList'), list):
            body = body['rewardGiftList']
        if isinstance(body, list):
            _chat_rows_save('reward_gifts', body)
        return _reply({'status': 'ok', 'message': '保存成功'}, request.path)

    _override_route('/m/activity/chat/reward/gifts', 'GET',
                    extra_chat_reward_gifts)

    # ── 全局选项桩：/m/gifts、/m/message/bubbles 也是 data:{} 空对象 ──
    _CHAT_BUBBLES = [
        {'id': i, 'name': n, 'code': c, 'effectsType': t,
         'preview': 'https://static.newstartjx.com/static/yjhdv2/website/'
                    'images/bubble-preview/message-default.jpg'}
        for i, (n, c, t) in enumerate((
            ('橙色气泡', 'py_orange', 'bubble'),
            ('玫瑰红', 'ml_red', 'bubble'),
            ('湖蓝', 'hl_blue', 'bubble'),
            ('青草绿', 'qc_green', 'bubble'),
            ('翠灰', 'cw_gray', 'bubble'),
            ('水晶紫', 'sj_purple', 'bubble'),
            ('霓虹-紫', 'super_purple', 'neon'),
            ('流光-金', 'super_golden', 'neon'),
            ('彩光-蓝', 'super_blue', 'colorful'),
            ('彩光-云', 'super_cloud', 'colorful')), 1)
    ]
    _CHAT_GIFTS = [
        {'id': 1, 'code': 'rose', 'name': '玫瑰花', 'price': 1, 'unit': '朵',
         'preview': ''},
        {'id': 2, 'code': 'beer', 'name': '啤酒', 'price': 2, 'unit': '杯',
         'preview': ''},
        {'id': 3, 'code': 'crown', 'name': '皇冠', 'price': 9, 'unit': '个',
         'preview': ''},
    ]

    @app.route('/m/message/bubbles', methods=['GET', 'POST'],
               endpoint='extra_message_bubbles')
    def extra_message_bubbles():
        charge = (request.args.get('charge') or '').strip()
        rows = [b for b in _CHAT_BUBBLES
                if (b['effectsType'] != 'bubble') == bool(charge)]
        return _reply({'status': 'ok', 'message': '', 'data': rows},
                      request.path)

    _override_route('/m/message/bubbles', 'GET', extra_message_bubbles)

    @app.route('/m/gifts', methods=['GET', 'POST'], endpoint='extra_m_gifts')
    def extra_m_gifts():
        return _reply({'status': 'ok', 'message': '', 'data': _CHAT_GIFTS},
                      request.path)

    _override_route('/m/gifts', 'GET', extra_m_gifts)

    # ── client/clientapp 聊天室 `/weixin/chat/*` 形状修正 ──
    # routes.py 的密文样张多为「保存成功」响应，和页面要的形状不一致：
    #   · GET chat/reward/gifts  打赏弹窗 `i.forEach` 要**裸数组**（chunk-5cc4757c）
    #   · GET chat/grab_packet/grab  开红包弹窗拉详情，线上 GET+POST 双开，
    #     桩只注册了 POST → 405（/pages/chat/grab_packet-luck）
    #   · GET chat/grab_packet/last  要裸数组（t.lastPacketList=e||[]）
    #   · GET chat/message   message-list.loadData 里 `s.length<=0`（chunk-5cc4757c
    #     @69300），随后 `$emit('message:load', s)` 交给 chat/room 的 messageLoad
    #     做 `s.forEach`。桩把**信封自身**写成了 data（{status,message} 对象）
    #     → `t.forEach is not a function`，聊天室整页不渲染。必须回数组。
    #   · 配置类 GET 回真结构（rewardSet.zanLimit / grabPacket.minAmount）
    @app.route('/weixin/chat/reward/gifts', methods=['GET'],
               endpoint='extra_weixin_chat_reward_gifts')
    def extra_weixin_chat_reward_gifts():
        # ⚠ 必须回空数组：打赏页用 **Vuex state.giftList** 做
        # giftCode→gift 映射（chunk-7dcde4a1 @10233 `r[t.giftCode].preview`），
        # 而 setup 存档没有 giftList（线上由别的入口注入，未采到），映射表恒空，
        # 非空礼物列表必定 `reading 'preview'` 崩（/pages/score/reward 实测 P0）。
        # 空数组走空态，是本地唯一不崩的忠实形状。
        return _reply({'status': 'ok', 'message': '', 'data': []},
                      request.path)

    _override_route('/weixin/chat/reward/gifts', 'GET',
                    extra_weixin_chat_reward_gifts)

    @app.route('/weixin/chat/grab_packet/grab', methods=['GET'],
               endpoint='extra_weixin_grab_detail')
    def extra_weixin_grab_detail():
        return _reply({'status': 'ok', 'message': '', 'data': {
            'packetDetail': {'tradeNo': request.args.get('tradeNo') or '',
                             'guest': {}, 'lastNum': 0, 'balance': 0},
            'packetLuck': {'amount': -1}}}, request.path)

    @app.route('/weixin/chat/grab_packet/last', methods=['GET'],
               endpoint='extra_weixin_grab_last')
    def extra_weixin_grab_last():
        return _reply({'status': 'ok', 'message': '', 'data': []},
                      request.path)

    _override_route('/weixin/chat/grab_packet/last', 'GET',
                    extra_weixin_grab_last)

    @app.route('/weixin/chat/message', methods=['GET'],
               endpoint='extra_weixin_chat_message')
    def extra_weixin_chat_message():
        # 聊天室历史：ws/chat 发出的弹幕已由 barrage_state 落库，这里按
        # `id` 向前翻页（进房先拉 chat/message?id=<最早一条>，空数组结束）。
        # 不能回 `{}`：前端 .length 得 undefined，绕过 `<=0` 早退后 forEach 崩。
        try:
            import barrage_state as _bs
            msgs = _bs.list_messages()
        except Exception:
            msgs = []
        mid = (request.args.get('id') or '').strip()
        if mid:
            try:
                msgs = [m for m in msgs if int(m.get('id') or 0) < int(mid)]
            except Exception:
                pass
        return _reply({'status': 'ok', 'message': '',
                       'data': msgs[-20:]}, request.path)

    _override_route('/weixin/chat/message', 'GET', extra_weixin_chat_message)

    def _weixin_chat_cfg(key):
        def _view():
            return _reply({'status': 'ok', 'message': '',
                           'data': _chat_get(key)}, request.path)
        return _view

    for _p, _k in (('/weixin/chat/grab_packet', 'grab_packet'),
                   ('/weixin/chat/reward', 'reward'),
                   ('/weixin/chat/pa', 'pa'),
                   ('/weixin/chat/barrage', 'barrage'),
                   ('/weixin/chat/super_barrage', 'super_barrage'),
                   ('/weixin/chat/zan', 'zan')):
        _override_route(_p, 'GET', _weixin_chat_cfg(_k))

    # ── 其余形状修正（client/clientapp 巡检实测）──
    #   · GET starter/present/get  页面 `t.presentPrizeList.filter` → 必须含数组
    #   · GET other/sale/order     页面把响应当数组（.find/.forEach），桩只有 POST → 405
    @app.route('/weixin/starter/present/get', methods=['GET'],
               endpoint='extra_weixin_present_get')
    def extra_weixin_present_get():
        return _reply({'status': 'ok', 'message': '', 'data': {
            'patternCode': 'present_default', 'gameTitle': '',
            'presentPrizeList': []}}, request.path)

    _override_route('/weixin/starter/present/get', 'GET',
                    extra_weixin_present_get)

    # ── 签到欢迎页（client /pages/guest/signin-welcome 实测）──
    #   前端 chunk-37e1d5b3 @getWelcomeCfg：
    #     `$http.get("guest/signin/welcome").then(t => t ? (isEmpty=!1,
    #      handleWelcomCfg(t)) : isEmpty=!0)`
    #   原站真实响应（data/decrypted/weixin__guest__signin__welcome.json）
    #   只有 `{"status":"ok","message":""}`、**没有 data 键** -> 前端拿到
    #   undefined -> falsy -> 走「未配置签到欢迎页」的 empty 空态（正确）。
    #   生成器把**信封自身**塞进 data -> 前端拿到 {status,message} 是 truthy
    #   -> isEmpty=false，welcomeItemList 兜成 [] -> 渲染一个**空白容器**：
    #   既不是欢迎页、也不是「未配置」提示（实测：签到成功后整页空白）。
    # ★ 2026-12-06 起与客户设计器打通：设计器 POST /m/activity/brand/welcome 落库
    #   （designer_welcome 表，见本文件 brand/welcome 节），这里反读同一份 ——
    #   未设计过时仍回 data:None（empty 空态，与线上未配置同构）；
    #   设计并保存后回 data=welcome 对象，页面渲染真实欢迎页。
    @app.route('/weixin/guest/signin/welcome', methods=['GET'],
               endpoint='extra_weixin_signin_welcome')
    def extra_weixin_signin_welcome():
        w = _welcome_load()
        if w:
            return _reply({'status': 'ok', 'message': '', 'data': w},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': None},
                      request.path)

    _override_route('/weixin/guest/signin/welcome', 'GET',
                    extra_weixin_signin_welcome)

    @app.route('/weixin/other/sale/order', methods=['GET'],
               endpoint='extra_weixin_sale_order_get')
    def extra_weixin_sale_order_get():
        return _reply({'status': 'ok', 'message': '', 'data': []},
                      request.path)

    # ── FAQ 提问列表 / 提交（client /pages/other/faq 实测）──
    #   · GET  other/faq/asks   页面用 **scroll-list 分页组件**（chunk-220912d0
    #     @loadData）：`$http.get(url)` 的 data 直接当**裸数组**用，
    #     `a.length<10` 判有无下一页。之前回分页对象（pageable/dataList）
    #     → `.length` undefined → 不早退 → `setZaned(t)` 里 `t.forEach` 崩。
    #   · GET  other/faq/zans   `faqZanList=e||[]` 后直接 `.filter` → 也得裸数组
    #   · GET  other/faq/asks/me  同样 `e||[]` 直接 v-for
    #   · POST other/faq/join   提问提交（回显 body 即可）
    @app.route('/weixin/other/faq/asks', methods=['GET'],
               endpoint='extra_weixin_faq_asks')
    def extra_weixin_faq_asks():
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    @app.route('/weixin/other/faq/zans', methods=['GET'],
               endpoint='extra_weixin_faq_zans')
    def extra_weixin_faq_zans():
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    @app.route('/weixin/other/faq/asks/me', methods=['GET'],
               endpoint='extra_weixin_faq_asks_me')
    def extra_weixin_faq_asks_me():
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    @app.route('/weixin/other/faq/join', methods=['POST'],
               endpoint='extra_weixin_faq_join')
    def extra_weixin_faq_join():
        body = _json_body()
        return _reply({'status': 'ok', 'message': '操作成功',
                       'data': body if isinstance(body, dict) else {}},
                      request.path)

    _override_route('/weixin/other/faq/asks', 'GET', extra_weixin_faq_asks)
    _override_route('/weixin/other/faq/zans', 'GET', extra_weixin_faq_zans)
    _override_route('/weixin/other/faq/asks/me', 'GET', extra_weixin_faq_asks_me)

    # ── 图片墙列表（client /pages/other/picture 实测）──
    #   scroll-list 的 url 是 `other/picture/items`，data 也当裸数组用
    #   （chunk-e6184dee @loadData → `preLoadImages(t)` 里 `t.forEach`）。
    #   之前把**素材对象**（hudongPatternList）当 data 返回 → 整页崩。
    @app.route('/weixin/other/picture/items', methods=['GET'],
               endpoint='extra_weixin_picture_items')
    def extra_weixin_picture_items():
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    _override_route('/weixin/other/picture/items', 'GET',
                    extra_weixin_picture_items)
