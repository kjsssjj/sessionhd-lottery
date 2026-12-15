"""客户端入口与鉴权 —— 嘉宾/客户/合作/auth 入口 + 页面网关 + 加密包装（唯一实现）。

能力 / 判据 / 反例
------------------
能力：① 嘉宾展示（Honored）自定义类别：设置页 GET/POST/PUT +
      嘉宾列表 CRUD + 清空；② 客户绑定/删除 + 红包支付 URL；
      ③ 合作方推送列表；④ auth 入口（微信 OAuth 参数跳转）；
      ⑤ @app.before_request 页面入口网关：把 client/clientapp/webapps/
      screen 的 SPA 深层路径重定向到对应入口页（否则刷新即 404）；
      ⑥ _encrypt_existing：把 /m/keep、/m/activity/signin/count 等 5 条
      GET 响应包成前端要的密文信封（前端 des() 解不开明文的页面会崩）。
判据：GET /m/activity/other/custom 回 {hudongCode:'custom',guests:[…]}；
      POST 嘉宾后 GET 回读有该行；DELETE 清空后为空；
      深层路径（如 /clientapp/#/xxx 的直链刷新）落到 SPA 入口而非 404；
      GET /m/keep 响应是密文串（非明文 JSON）。
反例：无本段时——自定义嘉宾 POST 405（页面按钮死）；/m/keep 回明文，
      前端解密封装直接抛异常。

★ 网关是 before_request 级别：拆出后 register() 内的装饰器注册时机
  必须保持在原位置（在活动 CRUD 尾段注册之前），否则抢 request 时序。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L758..999（242 行）。块内函数块外零代码引用，无回导。
"""
import re
import time
from types import SimpleNamespace
from urllib.parse import urlencode

from flask import redirect, request


def register(app, ctx):
    """挂载客户端入口与鉴权（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _write_json = ctx.write_json
    _override_route = ctx.override_route
    _page_of = ctx.page_of
    _read_json = ctx.read_json
    _save_setting = ctx.save_setting
    _setting_patch_for = ctx.setting_patch_for

    # 嘉宾展示（Honored）自定义类别：设置页 + 嘉宾列表 CRUD。
    _CUSTOM_GUESTS_FILE = 'custom_guests_stash.json'

    def _custom_guest_rows():
        rows = _read_json(_CUSTOM_GUESTS_FILE, [])
        return rows if isinstance(rows, list) else []

    @app.route('/m/activity/other/custom', methods=['GET', 'POST', 'PUT'],
               endpoint='extra_other_custom_setting')
    def extra_other_custom_setting():
        if request.method == 'GET':
            data = {'hudongCode': 'custom', 'name': '嘉宾展示',
                    'guests': _custom_guest_rows()}
            patch = _setting_patch_for('/m/activity/other/custom')
            if isinstance(patch, dict):
                data.update(patch)
            return _reply({'status': 'ok', 'message': '', 'data': data},
                          request.path)
        return _save_setting('/m/activity/other/custom')

    @app.route('/m/activity/other/custom/guests',
               methods=['GET', 'POST', 'PUT', 'DELETE'],
               endpoint='extra_custom_guests')
    def extra_custom_guests():
        rows = _custom_guest_rows()
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _page_of(rows)}, request.path)
        # 单个嘉宾（弹窗）与批量（GridList 多选）都要兼容：
        # _json_body(allow_list=True) 只接受数组，会把单个对象丢成 []。
        obj = _json_body()
        items = [obj] if obj else _json_body(allow_list=True)
        if request.method == 'DELETE':
            drop = {str(b.get('id')) for b in items if isinstance(b, dict)}
            rows = [r for r in rows if str(r.get('id')) not in drop]
        else:
            for b in items:
                if not isinstance(b, dict):
                    continue
                b.setdefault('id', int(time.time() * 1000) % 100000000)
                rows = [r for r in rows
                        if str(r.get('id')) != str(b.get('id'))]
                rows.append(b)
        _write_json(_CUSTOM_GUESTS_FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.post('/m/activity/other/custom/guests/clear',
              endpoint='extra_custom_guests_clear')
    def extra_custom_guests_clear():
        _write_json(_CUSTOM_GUESTS_FILE, [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    # 账号绑定 / 支付二维码 / 删除账号（Info、QrcodePay 页）。
    @app.get('/m/customer/bind/url', endpoint='extra_customer_bind_url')
    def extra_customer_bind_url():
        kind = (request.args.get('type') or '').strip()
        url = '/admin/?bind=%s' % kind if kind else '/admin/'
        return _reply({'status': 'ok', 'message': '', 'data': url},
                      request.path)

    @app.get('/m/customer/pay/packetPayUrl',
             endpoint='extra_customer_packet_pay_url')
    def extra_customer_packet_pay_url():
        no = (request.args.get('tradeNo') or '').strip()
        url = '/client/?tradeNo=%s' % no if no else '/client/'
        return _reply({'status': 'ok', 'message': '', 'data': url},
                      request.path)

    @app.delete('/m/customer', endpoint='extra_customer_delete')
    def extra_customer_delete():
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    @app.get('/m/partner/pns/list', endpoint='extra_partner_pns_list')
    def extra_partner_pns_list():
        return _reply({'status': 'ok', 'message': '', 'data': []},
                      request.path)

    # 登录入口（admin/client 首屏会整页跳 /auth/...，本地没有 OAuth，
    # 直接回后台首页，避免停在 404）。
    @app.get('/auth/passport', endpoint='extra_auth_passport')
    @app.get('/auth/login/<provider>', endpoint='extra_auth_login')
    def extra_auth_entry(provider=None):
        return redirect('/admin/')

    # ── 页面入口网关：原站的「页面」与「API」**同路径**，只能靠 Accept 分流 ──
    # 铁证：client 的「我的奖品」页面自己就调 `$http.get("starter/myprize")`
    #    （axios baseURL='/'+platform -> /weixin/starter/myprize），
    #    而用户扫码打开**页面**也是 /weixin/starter/myprize?uid=X —— 同名同路径。
    #    唯一可区分的信号：浏览器导航发 Accept: text/html，axios 发 application/json。
    #
    # 修前（反例，现在会失败）：
    #   · /weixin/guest/signin?uid=X -> 写死 redirect('/client/')，**uid 丢失**、落首页
    #   · 其余 68 条 /weixin/<cat>/<code> -> 404 或 JSON（页面根本打不开）
    #   · /alone/redirect?path=/pages/starter/writing -> 404
    #   · /h5/index.html?uid=X -> 404
    #   · /screen/convenient/<cid>/<uid>.html -> 404
    #
    # 为什么用 before_request 而不是 @app.route：
    #   Werkzeug 静态段权重高于动态段，`/weixin/starter/myprize` 的精确 API 路由
    #   永远先于 `/weixin/<cat>/<code>` 匹配 -> 路由式网关永不生效。
    #
    # 白名单来源：三端构建产物里的路由字面量（path:"/pages/<cat>/<code>"），
    #   client 103 条 · clientapp 独有 4 条 · webapps 9 条。不在白名单的**不转**，
    #   否则会把纯 API 路径（如 /weixin/chat/barrage）也 302 掉。
    _CLIENT_PAGES = frozenset("""
        chat/grab_packet-luck chat/room
        connect/dingtalk connect/douyin connect/feishu
        game/answer game/answer-detail game/beat game/boomy game/ccard
        game/circletouch game/eliminate game/energybar game/game-detail
        game/hecombine game/horizontal game/jumping game/lightup game/lrclick
        game/lrslide game/money game/points game/points-game game/points-ranking
        game/puzzle game/ranking game/rhythm game/shoot game/sing game/slice
        game/sport game/stage-detail game/tugofwar game/vertical
        guest/signin guest/signin-edit guest/signin-info guest/signin-view
        guest/signin-welcome
        lottery/avatar lottery/blessdraw lottery/box lottery/danmaku lottery/lamp
        lottery/listdraw lottery/listdraw-record lottery/lotdraw
        lottery/luckydraw-record lottery/name lottery/pachinko lottery/photodraw
        lottery/photodraw-join lottery/photodraw-record lottery/seatdraw
        lottery/seatdraw-record lottery/single lottery/three lottery/ticketdraw
        lottery/ticketdraw-record lottery/tiger lottery/tornado lottery/welfare
        message/result
        other/auction other/auction-detail other/dedicate other/escape other/faq
        other/flow other/honored other/honored-detail other/leave other/match
        other/match-detail other/picture other/richtext other/sale
        other/sale-join other/sale-order other/wish
        score/grade score/opinion score/reward score/target score/target-join
        score/vote
        starter/launching starter/myprize starter/present
        user/income-record user/privacy user/withdraw user/withdraw-record
        verifier/become verifier/record verifier/verify
        winning/firework winning/hunter winning/rain winning/scan winning/scratch
        winning/shake winning/voice
    """.split())
    # 只在 clientapp 实现的 4 个（client 端没有，原站链接却会生成）——
    # 这是原站自身的路由不一致，网关把它们送到有声明的端，而不是停在 404。
    _CLIENTAPP_ONLY = frozenset("""
        game/cornucopia game/guess score/ballot winning/dice
    """.split())
    # Pad 页（webapps 子应用），原站用 /alone/redirect?path=/pages/<...> 进入
    _WEBAPPS_PAGES = frozenset("""
        brand/tapho message/result other/contract other/contract-record
        other/koi other/rush score/grade score/vote starter/writing
    """.split())
    _PAGE_2SEG = re.compile(r'^/weixin/([a-z]+)/([A-Za-z0-9_-]+)$')
    # 大屏：原站 screen.sessionhd.com/convenient/<cid>/<uid>.html；本地 $screenUrl
    # 改写后是 /screen/convenient/<cid>/<uid>.html。两种形态都接。
    # ★ 必须把 cid/uid 转成 **query** —— screen 端只从 window.location.search
    #   读（getQuery('cid')/getQuery('uid')），location.pathname 只被轮播组件用。
    #   反例（本轮实测）：重定向到裸 /screen/ 后大屏不知道放哪个活动。
    # ★ 2026-12-01 修：原正则**强制 .html**，而 admin 活动链接给出的形态是
    #   `/screen/convenient/<cid>/<uid>`（无后缀）—— 实测本地 404，用户点链接
    #   看不到大屏。原站证词（curl 实测）：
    #     GET screen.sessionhd.com/convenient/<cid>/<uid>.html
    #       -> 302 /screen/index.html?cid=<cid>&uid=<uid>#logo
    #     GET screen.sessionhd.com/screen/convenient/<cid>/<uid>  -> 404（原站也没有）
    #   所以本地对「有/无 .html」都 302 到原站同款目标（含 #logo，逐字保真）。
    _SCREEN_CONV = re.compile(
        r'^/(?:screen/)?convenient/(\d+)/([0-9a-fA-F]+)(?:\.html)?$')

    @app.before_request
    def _page_entry_gateway():
        """扫码/地址栏打开的**页面**导向对应前端；API 请求一律放行。"""
        if request.method != 'GET':
            return None
        # ★ 判据只有这一个：浏览器导航带 text/html。
        #   axios 发 application/json, text/plain, */* —— 不含 text/html。
        #   一个 API 都不许拦（反例：curl 默认 Accept: */* 必须仍拿到 JSON）。
        if 'text/html' not in (request.headers.get('Accept') or ''):
            return None
        p = request.path
        qs = request.query_string.decode('utf-8', 'ignore')
        tail = ('?' + qs) if qs else ''

        m = _PAGE_2SEG.match(p)
        if m:
            key = '%s/%s' % (m.group(1), m.group(2))
            if key in _CLIENT_PAGES:
                return redirect('/client/#/pages/%s%s' % (key, tail))
            if key in _CLIENTAPP_ONLY:
                return redirect('/clientapp/#/pages/%s%s' % (key, tail))
            if key in _WEBAPPS_PAGES:
                return redirect('/webapps/#/pages/%s%s' % (key, tail))
            return None            # 纯 API 路径：让它走原来的 handler

        if p == '/alone/redirect':
            path = request.args.get('path') or ''
            if not path.startswith('/pages/'):
                return None
            key = path[len('/pages/'):]
            end = 'webapps' if key in _WEBAPPS_PAGES else 'clientapp'
            rest = [(k, v) for k, v in request.args.items() if k != 'path']
            q = '&'.join('%s=%s' % (k, v) for k, v in rest)
            return redirect('/%s/#%s%s' % (end, path, ('?' + q) if q else ''))

        if p in ('/h5/index.html', '/h5/'):
            return redirect('/clientapp/' + tail)

        m = _SCREEN_CONV.match(p)
        if m:
            q = [('cid', m.group(1)), ('uid', m.group(2))]
            for k, v in request.args.items():
                if k not in ('cid', 'uid'):
                    q.append((k, v))
            # 与原站 302 目标逐字对齐（只换 origin）：
            #   /screen/index.html?cid=..&uid=..#logo
            return redirect('/screen/index.html?' + urlencode(q) + '#logo')

        return None

    # ── 心跳 / 签到人数：routes.py 的业务端点直接 jsonify 明文 ──
    # 线上这些都是密文（data/api/admin/m_keep.raw.json 实测为 `"«cipher»"`）。
    # 大屏心跳 m/keep 的回调是**无条件** `JSON.parse(decryptText(t))`
    # （output/screen/js/index.*.js），明文对象会让 decryptText 抛错 →
    # 心跳永远不 init()。这里沿用原实现的数据，再走 _reply 重新加密。
    def _encrypt_existing(path):
        orig = None
        for _r in app.url_map.iter_rules():
            if _r.rule == path and 'GET' in (_r.methods or ()):
                orig = app.view_functions.get(_r.endpoint)
                break
        if orig is None:
            return

        def _wrapped(**kw):
            resp = orig(**kw)
            try:
                payload = resp.get_json(silent=True)
            except Exception:
                payload = None
            if payload is not None:
                return _reply(payload, request.path)
            return resp

        _wrapped.__name__ = 'extra_cipher_' + re.sub(
            r'[^0-9A-Za-z]+', '_', path).strip('_')
        _override_route(path, 'GET', _wrapped)

    for _p in ('/m/keep', '/m/activity/signin/count',
               '/weixin/m/keep', '/weixin/m/activity/signin/count',
               '/weixin/activity/quick/inputs'):
        _encrypt_existing(_p)

    return SimpleNamespace()
