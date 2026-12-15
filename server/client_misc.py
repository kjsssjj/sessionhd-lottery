"""支付即发布 + 客户端杂项补缺 —— 37 个端点（唯一实现）。

能力 / 判据 / 反例
------------------
能力：① 支付即发布（前端契约 output/admin/assets/QrcodePay-BTr7cltA.js
      实读）：POST m/customer/pay/order body={rechargeDetailList,
      publish:true, payData:{活动对象含 uid/expiryDays}} -> .orderNo；
      POST m/customer/pay body={orderNo, channel} -> .payBody，并
      _act_upsert 落库（跳转支付成功页即发布活动）；② 打款总览
      /m/activity/winning/overall（GET/POST 落 data 文件）；③ 欢迎词
      品牌页 GET/POST + 直播开播/关播；④ 区域数据 brand/area/data +
      单条；⑤ 头像框/卡通形象列表；⑥ 匹配列表/详情；⑦ 荣誉展示；
      ⑧ 自定义分组 CRUD；⑨ 积分游戏清单；⑩ 充电包套餐。
判据：POST pay/order -> 回 orderNo；POST pay -> 活动真出现在
      activities.json（不只是 200）；GET brand/welcome 回品牌默认对象；
      GET brand/area/data 回数组；分组 POST 后 GET 回读有该行。
反例：修前支付链是 routes.py 的 {data:{}} 桩 —— 前端 QrcodePay 页面
      拿不到 orderNo，点「立即购买」静默失败；欢迎词页 404。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L552..995（444 行）。_archived_list/_welcome_load/extra_pay_order/
extra_pay 被块外引用，经 register() 返回值回导。
"""
import json
import os
import threading
import time
from types import SimpleNamespace

import lottery_state as _ls
import site_prefs as _prefs
from flask import jsonify, request


def register(app, ctx):
    """挂载支付链与客户端杂项补缺（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _override_route = ctx.override_route
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body
    _DATA_DIR = ctx.data_dir
    _localize_media = ctx.localize_media
    ACTIVITY_ID = ctx.activity_id
    _SIGNIN_SRC = ctx.signin_src
    _act_upsert = ctx.act_upsert
    extra_m_path_write = ctx.m_path_write

    # /m/functions（账户可用功能清单）：routes.py 生成桩回 {}，admin「互动功能」页
    #   据此判定"尚未开启任何互动功能"整页空态。改为读线上采集存档真值。
    @app.get('/m/functions', endpoint='extra_m_functions')
    def _m_functions():
        import json as _json, os as _os
        try:
            p = _os.path.join(_DATA_DIR, 'decrypted', 'm__functions.json')
            obj = _json.load(open(p, encoding='utf-8'))
        except Exception:
            obj = {}
        data = obj.get('data') if isinstance(obj, dict) else obj
        if not data:
            return _reply({'status': 'ok', 'message': '', 'data': {}}, request.path)
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)
    _override_route('/m/functions', 'GET', _m_functions)

    # /m/hudong/search（互动功能名称搜索）：routes.py 生成桩回 data={} → admin
    #   搜索下拉永远空。线上契约（2026-12-11 实测）：子串匹配【功能名 / 父功能名 /
    #   任一风格名】；名称命中排前，其余按 id 升序；无匹配 data=null。
    @app.get('/m/hudong/search', endpoint='extra_m_hudong_search')
    def _m_hudong_search():
        import json as _json, os as _os
        q = (request.args.get('name') or '').strip().lower()
        if not q:
            return _reply({'status': 'ok', 'message': '', 'data': None},
                          request.path)

        def _arch(_name):
            try:
                o = _json.load(open(_os.path.join(
                    _DATA_DIR, 'decrypted', _name), encoding='utf-8'))
                return o.get('data') if isinstance(o, dict) else o
            except Exception:
                return []
        cats = _arch('m__hudong__categories.json') or []
        pats = _arch('m__hudong__patterns.json') or []
        by_pat = {}
        for p in pats:
            if isinstance(p, dict) and p.get('hudongCode'):
                by_pat.setdefault(p['hudongCode'], []).append(p)
        recs = {}
        for c in cats:
            for h in (c.get('hudongList') or []):
                if isinstance(h, dict) and h.get('code'):
                    recs[h['code']] = h
        rows = []
        for code, h in recs.items():
            name_hit = q in str(h.get('name') or '').lower()
            par = recs.get(h.get('parentCode') or '') or {}
            other_hit = q in str(par.get('name') or '').lower()
            pl = by_pat.get(code) or []
            if not other_hit:
                other_hit = any(q in str(p.get('name') or '').lower()
                                for p in pl)
            if name_hit or other_hit:
                item = dict(h)
                if pl:
                    item['hudongPatternList'] = pl
                rows.append((0 if name_hit else 1,
                             item.get('id') or 0, item))
        rows.sort(key=lambda t: (t[0], t[1]))
        data = [r[2] for r in rows] or None
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)
    _override_route('/m/hudong/search', 'GET', _m_hudong_search)

    # ==================================================================
    # 支付即发布 —— 「立即购买」的真实落库链路
    #   前端契约（output/admin/assets/QrcodePay-BTr7cltA.js 实读）：
    #     POST m/customer/pay/order  body={rechargeDetailList, publish:true,
    #                                      payData:{<活动对象，含 uid/expiryDays>}}
    #         -> (await post(...)).orderNo
    #     POST m/customer/pay        body={orderNo, channel} -> .payBody
    #     然后订阅 WS ws/customer/recharge/notify，收到 {"status":"ok"} 才 success。
    #   实测（2026-12-02 UI 探针）：有互动项时点「立即购买」**不**调 publish，
    #   只走这条支付链；本地 pay/order 原本是 {data:{}} 桩 -> orderNo undefined ->
    #   弹框永远停在「支付宝扫码支付」，15 天保留天数一步也没落库。
    #   判据：UI 点「立即购买」-> 支付框自动消失并回列表 -> 强制 reload 发布页
    #         回显仍是所选天数（expiryDays 从 activities.json 回读）。
    #   反例：修复前点完 reload，expiryDays 仍是旧值（弹框不关、无 publish 请求）。
    # ==================================================================
    def _push_pay_ok(delay=0.8):
        """延迟推 WS 支付成功：先让前端建连、处理完 pay 响应。"""
        try:
            import ws_pay
        except Exception:
            return

        def _fire():
            try:
                ws_pay.notify_ok()
            except Exception:
                pass

        t = threading.Timer(delay, _fire)
        t.daemon = True
        t.start()

    def extra_pay_order(**kw):
        """下单：本地支付是模拟成功，建单即把 payData（活动对象）落库。

        放在这里而不是 pay 里，是为了「即使支付结果通道不可用，数据也不丢」——
        用户的诉求是勾了 15 天必须保存，不能因为 WS 没连上就退回假成功。
        """
        body = _json_body() or {}
        pay_data = body.get('payData')
        if isinstance(pay_data, dict) and pay_data:
            data = dict(pay_data)
            data.pop('chargeType', None)   # 支付字段，不是活动字段
            _act_upsert(data)
        order_no = 'LOCAL' + time.strftime('%Y%m%d%H%M%S') + \
            os.urandom(3).hex().upper()
        return _reply({'status': 'ok', 'message': '',
                       'data': {'orderNo': order_no}}, request.path)

    def extra_pay(**kw):
        """取支付二维码：回 payBody + 推 WS 支付成功（模拟扫码完成）。"""
        body = _json_body() or {}
        order_no = body.get('orderNo') or ('LOCAL' + os.urandom(6).hex().upper())
        _push_pay_ok()
        return _reply({'status': 'ok', 'message': '',
                       'data': {'payBody': 'sessionhd-local-pay://' + str(order_no)}},
                      request.path)

    # /m/path 的写方法：routes.py 的 real_m_path 是 GET+POST 共用一 rule，
    # 线上写请求要回顶层 {status:'ok'}(不带嵌套 data)。
    for _m in ('POST', 'PUT', 'DELETE'):
        _override_route('/m/path', _m, extra_m_path_write)

    @app.get('/m/activity/setup/signin', endpoint='extra_setup_signin_get')
    def extra_setup_signin_get():
        """签到设置页读取：静态快照 + 页面保存的覆盖 + 设置页皮肤联动覆盖。"""
        try:
            with open(_SIGNIN_SRC, encoding='utf-8') as _f:
                obj = json.load(_f)
            base = obj.get('data', obj) if isinstance(obj, dict) else {}
            base = base if isinstance(base, dict) else {}
        except Exception:
            base = {}
        data = dict(base)
        saved = _read_json('signin_setting.json', {})
        if isinstance(saved, dict):
            data.update(saved)
        p = _prefs.load()
        for k in ('signinBg', 'signinBgType'):
            if p.get(k):
                data[k] = p[k]
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)

    _override_route('/m/activity/setup/signin', 'GET', extra_setup_signin_get)

    @app.put('/m/activity/setup/signin', endpoint='extra_setup_signin_put')
    def extra_setup_signin_put():
        body = _json_body()
        if not isinstance(body, dict):
            body = {}
        if body.get('signinBg'):
            # 尊重页面提交的背景类型：签到背景支持视频（signinBgType='v'），
            # 不能一律钉成图片，否则设置页回显「上传图片」与原站「上传视频」不符。
            patch = {'signinBg': body['signinBg'],
                     'signinBgType': body.get('signinBgType') or 'i'}
            if body.get('signinVideo'):
                patch['signinVideo'] = body['signinVideo']
            _prefs.save(patch)
        saved = _read_json('signin_setting.json', {})
        if isinstance(saved, dict) and body:
            saved.update(body)
            _write_json('signin_setting.json', saved)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # routes.py 里已有一个 PUT 桩（回显 body 不落盘），必须覆盖掉
    _override_route('/m/activity/setup/signin', 'PUT', extra_setup_signin_put)

    # 自定义分组（图片墙/提问墙/留言墙/美梦成真共用的嘉宾分组）
    @app.get('/m/activity/guest/custom/groups', endpoint='extra_custom_groups_get')
    def extra_custom_groups_get():
        groups = _read_json('custom_groups.json', [])
        return _reply({'status': 'ok', 'message': '',
                       'data': groups if isinstance(groups, list) else []}, request.path)

    @app.post('/m/activity/guest/custom/groups', endpoint='extra_custom_groups_post')
    def extra_custom_groups_post():
        body = _json_body()
        groups = _read_json('custom_groups.json', [])
        if not isinstance(groups, list):
            groups = []
        name = body.get('name') if isinstance(body, dict) else None
        if name:
            gid = int(time.time() * 1000) % 100000000
            groups.append({'id': gid, 'name': name, 'code': 'g%d' % gid,
                           'sort': len(groups)})
            _write_json('custom_groups.json', groups)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _override_route('/m/activity/guest/custom/groups', 'POST', extra_custom_groups_post)

    @app.delete('/m/activity/guest/custom/groups', endpoint='extra_custom_groups_delete')
    def extra_custom_groups_delete():
        body = _json_body()
        groups = _read_json('custom_groups.json', [])
        if not isinstance(groups, list):
            groups = []
        ids = set()
        if isinstance(body, dict):
            for k in ('id', 'ids'):
                v = body.get(k)
                if isinstance(v, list):
                    ids.update(v)
                elif v is not None:
                    ids.add(v)
        elif isinstance(body, list):
            for x in body:
                if isinstance(x, dict) and x.get('id') is not None:
                    ids.add(x['id'])
        groups = [g for g in groups if g.get('id') not in ids]
        _write_json('custom_groups.json', groups)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # 签到卡片模板（Logo/3D/马赛克签到页左侧卡片列表，前端按数组 map）
    # 有登录态采集存档（data/decrypted/m__signin__card__<code>.json）时回真实
    # 卡片（红线/0 号卡片等，含 preview/image/style），缺失回退默认桩。
    @app.get('/m/signin/card', endpoint='extra_signin_cards')
    def extra_signin_cards():
        code = (request.args.get('hudongCode') or '').strip()
        if code:
            try:
                with open(os.path.join(_ASSETS_DIR, 'm__signin__card__%s.json' % code),
                          encoding='utf-8') as _f:
                    obj = json.load(_f)
                rows = obj.get('data') if isinstance(obj, dict) else obj
                if isinstance(rows, list) and rows:
                    return _reply({'status': 'ok', 'message': '',
                                   'data': _localize_media(rows)}, request.path)
            except Exception:
                pass
        cards = [{'code': 'default', 'name': '默认卡片', 'type': 'image', 'src': ''}]
        return _reply({'status': 'ok', 'message': '', 'data': cards}, request.path)

    # 区域签到：行政区划签到数据（echarts 地图）
    # ★ data 必须是 **GeoJSON 字符串**，不是对象：前端
    #   `C.get(Iw+'/data',{params:{adcode:e}}).then(a => {
    #        let o = JSON.parse(a); o.features.forEach(...) })`
    #   （产物取证：output/admin/assets/Area-*.js 的 `Oe` 函数）
    # 反例：修前回 data:{} → JSON.parse({}) 抛
    #   「"[object Object]" is not valid JSON」，整页 PAGE-ERR
    _GEO_DIR = os.path.join(_DATA_DIR, 'geo')

    def _geo_text(adcode):
        key = str(adcode or '100000').strip() or '100000'
        f = os.path.join(_GEO_DIR, 'china_%s.json' % key)
        if os.path.exists(f):
            with open(f, encoding='utf-8') as _f:
                return _f.read()
        # 本级无地图数据：回空 FeatureCollection 字符串（前端能 parse，不崩）
        return '{"type":"FeatureCollection","features":[]}'

    @app.get('/m/activity/brand/area/data', endpoint='extra_brand_area_data')
    def extra_brand_area_data():
        return _reply({'status': 'ok', 'message': '',
                       'data': _geo_text(request.args.get('adcode'))},
                      request.path)

    # 客户设计器 /customer/designer.html#/welcome 欢迎页配置的**读写闭环**：
    #   `$http.get($pathMap.welcome)`          -> GET  m/activity/brand/welcome
    #   `$http.post($pathMap.welcome, welcome)` -> POST m/activity/brand/welcome
    #   （保存按钮 chunk-b3c01b14 @save：POST 整个 welcome 对象；body 经 axios
    #     拦截器 encryptText(JSON.stringify) 加密，用 _json_body() 解）
    # welcome 形状（同 chunk data 默认值）：
    #   {bgType,bgImage,bgColor1,bgColor2,bgImageStyle,
    #    welcomeItemList:[{guid,type,content,index,style:{...}}]}
    # 线上未配置时 GET 回 {"status":"ok","message":""}（无 data，实测）。
    # 本地落库到 data/state.db 的 designer_welcome 单行表（SESSIONHD_STATE_DB
    # 可覆盖，与 lottery_state 同库）；client /weixin/guest/signin/welcome
    # 反读同一份 —— 见本文件「签到欢迎页」节。
    import sqlite3 as _sq3

    def _welcome_conn():
        c = _sq3.connect(_ls.DB, check_same_thread=False)
        c.execute('''CREATE TABLE IF NOT EXISTS designer_welcome(
            id INTEGER PRIMARY KEY CHECK(id=1),
            payload TEXT NOT NULL, updateTime TEXT)''')
        return c

    def _welcome_load():
        try:
            with _welcome_conn() as c:
                row = c.execute(
                    'SELECT payload FROM designer_welcome WHERE id=1').fetchone()
            return json.loads(row[0]) if row and row[0] else None
        except Exception:
            return None

    def _welcome_save(payload):
        with _welcome_conn() as c:
            c.execute(
                'INSERT INTO designer_welcome(id,payload,updateTime) VALUES(1,?,?) '
                'ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, '
                'updateTime=excluded.updateTime',
                (json.dumps(payload, ensure_ascii=False),
                 time.strftime('%Y-%m-%d %H:%M:%S')))
            c.commit()

    @app.route('/m/activity/brand/welcome', methods=['GET', 'POST'],
               endpoint='extra_brand_welcome')
    def extra_brand_welcome():
        if request.method == 'POST':
            body = _json_body()
            if body:
                _welcome_save(body)
            return _reply({'status': 'ok', 'message': ''}, request.path)
        w = _welcome_load()
        if w:
            return _reply({'status': 'ok', 'message': '', 'data': w}, request.path)
        return _reply({'status': 'ok', 'message': ''}, request.path)

    # 第三方登录入口 /third/index.html（qw/dd/fs/dy 活动的链接目标）。
    # 它是 Spring 动态端点，不是静态 HTML，采集不到文件；线上实测 2026-12-02：
    #   · 无 uid -> 400 "Required String parameter 'uid' is not present"
    #   · 有 uid（当前活动未配授权应用）-> {"status":"error","message":"授权应用不存在"}
    #   线上这两条响应经网关加密（text/plain 密文，浏览器直开是乱码）；
    #   本地返回**明文**同构 JSON（语义一致，便于核对；字节不追求一致）。
    @app.get('/third/index.html', endpoint='extra_third_index')
    def extra_third_index():
        if not request.args.get('uid'):
            return jsonify({'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
                            'status': 400, 'error': 'Bad Request',
                            'message': "Required String parameter 'uid' is not present",
                            'path': '/third/index.html'}), 400
        return jsonify({'status': 'error', 'message': '授权应用不存在'})

    # 省级下拉：`C.get('m/area/datas').then((e=[]) => { ye.value = e })`
    # 期望**数组** [{adcode,name}]（custom 地图模式选省用）。
    @app.get('/m/area/datas', endpoint='extra_area_datas')
    def extra_area_datas():
        try:
            obj = json.loads(_geo_text('100000'))
        except Exception:
            obj = {}
        rows = []
        for f in (obj.get('features') or []):
            p = f.get('properties') or {}
            if p.get('adcode') and p.get('name'):
                rows.append({'adcode': str(p['adcode']), 'name': p['name']})
        return _reply({'status': 'ok', 'message': '', 'data': rows}, request.path)

    # custom 地图模式的下钻：`C.get('m/area/datas/'+e).then(n => {
    #     let r = JSON.parse(n.jsonData) ... })` —— data.jsonData 是字符串。
    # 本地只有 china_100000 一级，下钻数据缺失 → 回空 children，
    # 保证 JSON.parse 不崩（内容待抓，标【待验】）。
    @app.get('/m/area/datas/<code>', endpoint='extra_area_datas_one')
    def extra_area_datas_one(code):
        return _reply({'status': 'ok', 'message': '',
                       'data': {'jsonData': '{"children":{}}'}}, request.path)

    for _m in ('GET', 'POST'):
        _override_route('/m/area/datas', _m, extra_area_datas)

    # 趣味游戏/积分游戏：可选游戏列表必须是**数组**。
    # 契约（产物取证 output/admin/assets/Points-*.js）：
    #   y.get('m/activity/game/points/pointsGameList').then((t=[]) => {
    #     D.value = t; t.map(e => e.code) })
    # 反例：routes.py:1030 的桩回 data:{} → `t.map is not a function`，
    #       整页 PAGE-ERR（壳已渲染，脚本中断，下拉/表单全废）
    # 真实数据：routes.py:448 的 /weixin 版内嵌了原站捕获的 2 款游戏；
    #          icon 换成本地 /admin/cdn-res/（已补档，离线可用）。
    _POINTS_GAMES = (
        {'id': 1, 'code': 'tyt', 'name': '跳一跳', 'sort': 100,
         'icon': '/admin/cdn-res/yjhdv3/20240919/'
                 '74480e4128c14248934f3ab7906b8a2c.png',
         'link': 'https://static.newstartjx.com/static/games/tyt/index.html'},
        {'id': 2, 'code': 'flappyBird', 'name': '像素鸟', 'sort': 200,
         'icon': '/admin/cdn-res/yjhdv3/20240919/'
                 '053418ce55264a1d9dc6b110f366ce1a.png',
         'link': 'https://static.newstartjx.com/static/games/'
                 'flappyBird/index.html'},
    )

    @app.get('/m/activity/game/points/pointsGameList',
             endpoint='extra_points_gamelist')
    def extra_points_gamelist():
        return _reply({'status': 'ok', 'message': '',
                       'data': [dict(g) for g in _POINTS_GAMES]}, request.path)

    _override_route('/m/activity/game/points/pointsGameList', 'GET',
                    extra_points_gamelist)

    # 嘉宾展示
    @app.get('/m/activity/other/honored', endpoint='extra_other_honored')
    def extra_other_honored():
        return _reply({'status': 'ok', 'message': '', 'data': {}}, request.path)

    # 头像边框 / 漫画头像：素材列表（routes 桩返回 data {} 导致页面空白，前端按数组 map）
    _ASSETS_DIR = os.path.join(_DATA_DIR, 'decrypted')

    def _archived_list(fname):
        try:
            with open(os.path.join(_ASSETS_DIR, fname), encoding='utf-8') as f:
                obj = json.load(f)
            d = obj.get('data', obj) if isinstance(obj, dict) else obj
            return d if isinstance(d, list) else []
        except Exception:
            return []

    # 素材 URL 本地化已上提到模块级（_localize_media / _reply 出口，
    # 全接口覆盖）；下列三处显式调用保留为加固（幂等）。

    @app.get('/m/avatar/frames', endpoint='extra_avatar_frames')
    def extra_avatar_frames():
        data = _archived_list('auth__passed__avatar__frame__list.json')
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)

    _override_route('/m/avatar/frames', 'GET', extra_avatar_frames)

    @app.get('/m/avatar/cartoons', endpoint='extra_avatar_cartoons')
    def extra_avatar_cartoons():
        data = _archived_list('auth__passed__avatar__cartoon__list.json')
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)

    _override_route('/m/avatar/cartoons', 'GET', extra_avatar_cartoons)

    # 充电套餐：HudongSelector 直接 e.filter(...) 消费，必须是数组。
    # ★ 2026-12-06 修正：此前回空数组只是消除了 e.filter 报错，却让发布页
    #   「套餐选择」永远为空、支付链永远不触发 —— 是**改变了行为的数据假修复**。
    #   线上实测 /m/charging/packages = 13 个真套餐（status 0/1 混合，前端按
    #   suitType===domainType && type=='custom' && status=='1' 过滤）；存档
    #   data/api2/m_charging_packages.json。反例：回 [] 时 e2e_retention 的
    #   「POST pay/order」「支付弹框出现」两条必红（发布页无套餐 → packageFee=0
    #   → 免费直发路径），而 b572cbd 时的绿是前端 pageerror 造成的假成功。
    @app.get('/m/charging/packages', endpoint='extra_charging_packages')
    def extra_charging_packages():
        data = _read_json('api2/m_charging_packages.json', None)
        if isinstance(data, dict):
            data = data.get('data')
        if not isinstance(data, list):
            data = []
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    _override_route('/m/charging/packages', 'GET', extra_charging_packages)

    # 推广专题页：admin 背景&音乐页启动时 GET /promotion?promoCode=
    # （无 /m 前缀，线上明文 200 JSON → 未收录会 404 且页面报错）。
    @app.get('/promotion', endpoint='extra_promotion')
    def extra_promotion():
        data = _read_json('promotion.json', None)
        if not isinstance(data, dict):
            data = {}
        return _reply(data, request.path)

    _override_route('/promotion', 'GET', extra_promotion)

    # 对对碰：轮次列表必须是数组（前端 e.map），详情走分页信封
    @app.get('/m/activity/other/matchs', endpoint='extra_match_list')
    def extra_match_list():
        rounds = _read_json('match_rounds.json', [])
        return _reply({'status': 'ok', 'message': '',
                       'data': rounds if isinstance(rounds, list) else []}, request.path)

    _override_route('/m/activity/other/matchs', 'GET', extra_match_list)

    @app.get('/m/activity/other/match/details', endpoint='extra_match_details')
    def extra_match_details():
        rows = _read_json('match_details.json', [])
        if not isinstance(rows, list):
            rows = []
        page = {'pageable': {'pageNumber': 0, 'pageSize': 20}, 'no': 0, 'size': 20,
                'totalPages': 1, 'totalElements': len(rows), 'dataList': rows}
        return _reply({'status': 'ok', 'message': '', 'data': page}, request.path)

    _override_route('/m/activity/other/match/details', 'GET', extra_match_details)

    # 活动直播：GET 要回对象（前端 Object.assign），POST 落盘
    @app.get('/m/activity/other/live', endpoint='extra_other_live_get')
    def extra_other_live_get():
        data = _read_json('live_setting.json', {})
        if not isinstance(data, dict) or not data:
            data = {'platform': 'third_party', 'pullAddress': '',
                    'status': 'w', 'airtime': ''}
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)

    _override_route('/m/activity/other/live', 'GET', extra_other_live_get)

    @app.post('/m/activity/other/live', endpoint='extra_other_live_post')
    def extra_other_live_post():
        body = _json_body()
        if isinstance(body, dict) and body:
            _write_json('live_setting.json', body)
        return _reply({'status': 'ok', 'message': '保存成功'}, request.path)

    _override_route('/m/activity/other/live', 'POST', extra_other_live_post)

    # ── 红包总榜（overall）────────────────────────────────────────────
    # 页面 GET 回对象（合并表单默认值），POST/PUT 保存。
    _OVERALL_FILE = 'lottery_overall.json'

    def _overall_data():
        data = {'activityId': ACTIVITY_ID, 'id': 0, 'name': '红包总榜',
                'patternCode': 'overall_default', 'rankedTop': 10,
                'hudongJoinDisplay': '1', 'status': 'w'}
        saved = _read_json(_OVERALL_FILE, {})
        if isinstance(saved, dict):
            data.update(saved)
        return data

    @app.route('/m/activity/winning/overall', methods=['GET', 'POST', 'PUT'],
               endpoint='extra_winning_overall')
    def extra_winning_overall():
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '', 'data': _overall_data()},
                          request.path)
        body = _json_body()
        if body:
            merged = _overall_data()
            merged.update(body)
            _write_json(_OVERALL_FILE, merged)
        return _reply({'status': 'ok', 'message': '保存成功', 'data': _overall_data()},
                      request.path)

    _override_route('/m/activity/winning/overall', 'GET', extra_winning_overall)


    return SimpleNamespace(
        archived_list=_archived_list,
        welcome_load=_welcome_load,
        pay_order=extra_pay_order,
        pay=extra_pay)
