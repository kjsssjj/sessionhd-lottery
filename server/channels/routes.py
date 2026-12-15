"""channels/routes.py — 三通道 HTTP 路由（挂在 extra_routes.register 之后）。

  POST /m/activity/lottery/grants/dispatch  打款派发（dryRun 可预演）
  POST /m/activity/lottery/grants/reconcile 中间态主动查询收口（微信/支付宝）
  POST /m/activity/lottery/grants/ship      实物奖品发货录入（挂物流单）
  GET  /m/logistics/tracking                物流轨迹（company/number/phone
                                            或 tradeNo 自动取发货单号）
  POST /m/sms/send                          短信发送（mock 落 sms_outbox）
  GET  /m/channels/status                   三通道档位与配置完成度
  POST /weixin/guest/signin/vcode           签到发码（覆盖 routes.py 桩）
  GET  /weixin/guest/signin/vcode/surplus   发码冷却剩余秒数（覆盖桩）

routes.py 里的桩没有这些路径，`_override_route` 对不存在的 rule 静默
返回 False，因此沿用 vote_options / xlsx_import 的 `_ensure_route`
模式 add_url_rule 补挂。失败也走 _reply 信封（status=error），
与 client_misc 的失败形状一致。
"""
from flask import request

from . import service, vcode
from .base import ChannelError


def register(app, ctx):
    _reply = ctx.reply
    _json_body = ctx.json_body

    def _err(e):
        return _reply({'status': 'error', 'message': e.message,
                       'data': e.to_dict()}, request.path)

    def dispatch():
        body = _json_body()
        body = body if isinstance(body, dict) else {}
        try:
            limit = int(body.get('limit') or request.args.get('limit') or 50)
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(limit, 200))
        trade_no = str(body.get('tradeNo') or request.args.get('tradeNo')
                       or '').strip()
        dry = bool(body.get('dryRun')) or \
            str(request.args.get('dryRun') or '').lower() in ('1', 'true', 'yes')
        try:
            data = service.dispatch_payouts(dry_run=dry, limit=limit,
                                            trade_no=trade_no)
        except ChannelError as e:
            return _err(e)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    def reconcile():
        body = _json_body()
        body = body if isinstance(body, dict) else {}
        try:
            limit = int(body.get('limit') or request.args.get('limit') or 100)
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 200))
        try:
            data = service.reconcile_payouts(limit=limit)
        except ChannelError as e:
            return _err(e)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    def ship():
        body = _json_body()
        body = body if isinstance(body, dict) else {}
        try:
            data = service.ship_grant(body.get('tradeNo'),
                                      body.get('company'),
                                      body.get('number'),
                                      body.get('phone') or '')
        except ChannelError as e:
            return _err(e)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    def tracking():
        company = str(request.args.get('company')
                      or request.args.get('com') or '').strip()
        number = str(request.args.get('number')
                     or request.args.get('nu') or '').strip()
        phone = str(request.args.get('phone') or '').strip()
        trade_no = str(request.args.get('tradeNo') or '').strip()
        try:
            data = service.query_logistics(company, number, phone,
                                           trade_no=trade_no)
        except ChannelError as e:
            return _err(e)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    def sms_send():
        body = _json_body()
        body = body if isinstance(body, dict) else {}
        phone = str(body.get('phone') or body.get('phoneNumber')
                    or body.get('mobile') or '').strip()
        content = str(body.get('content') or '')
        template = str(body.get('template')
                       or body.get('templateCode') or '')
        params = body.get('params')
        params = params if isinstance(params, dict) else {}
        try:
            data = service.send_sms(phone, content=content,
                                    template=template, params=params)
        except ChannelError as e:
            return _err(e)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    def channels_status():
        return _reply({'status': 'ok', 'message': '', 'data': service.status()},
                      request.path)

    def signin_vcode():
        body = _json_body()
        body = body if isinstance(body, dict) else {}
        mobile = str(body.get('mobile')
                     or request.args.get('mobile') or '').strip()
        try:
            data = vcode.issue(mobile, source_ip=request.remote_addr or '')
        except ChannelError as e:
            return _err(e)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    def signin_vcode_surplus():
        mobile = str(request.args.get('mobile') or '').strip()
        return _reply({'status': 'ok', 'message': '',
                       'data': vcode.surplus_of(mobile)}, request.path)

    def _ensure_route(path, method, fn, endpoint):
        if ctx.override_route(path, method, fn):
            return
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])

    _ensure_route('/m/activity/lottery/grants/dispatch', 'POST', dispatch,
                  'channels_grants_dispatch')
    _ensure_route('/m/activity/lottery/grants/reconcile', 'POST', reconcile,
                  'channels_grants_reconcile')
    _ensure_route('/m/activity/lottery/grants/ship', 'POST', ship,
                  'channels_grants_ship')
    _ensure_route('/m/logistics/tracking', 'GET', tracking,
                  'channels_logistics_tracking')
    _ensure_route('/m/sms/send', 'POST', sms_send, 'channels_sms_send')
    _ensure_route('/m/channels/status', 'GET', channels_status,
                  'channels_status')
    _ensure_route('/weixin/guest/signin/vcode', 'POST', signin_vcode,
                  'channels_signin_vcode')
    _ensure_route('/weixin/guest/signin/vcode/surplus', 'GET',
                  signin_vcode_surplus, 'channels_signin_vcode_surplus')
