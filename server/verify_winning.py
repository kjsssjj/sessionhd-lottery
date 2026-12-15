"""核销链接 + 核销页 + 发放流水 —— 扫码核销的真实落库链路（唯一实现）。

能力 / 判据 / 反例
------------------
能力：① GET /weixin/guest/winning/record/verifyurl 回「核销站前缀」，
      本地指到自带核销页（routes.py 罐头桩里是原站外链）；
      ② GET/POST /verify/winning?tradeNo= 明文 HTML 核销页（扫码直达）：
      显示奖品/中奖人/状态，POST 置已核销并写发放流水；
      ③ GET /m/activity/lottery/grants 发放流水（后台可查）；
      ④ POST/PUT /m/activity/lottery/grants/settle 打款状态机
      pending→sent/failed。
判据：对一条真实中奖单 POST 核销页 → winning_record.status='1'，
      data/lottery_grants.json 出现同 tradeNo 流水；再次 POST 幂等；
      settle 后流水状态变为 sent/failed 且不可再 settle。
反例：routes.py 桩 verifyurl 指回原站外链 —— 本地扫码跳线上、核销
      写不进本地库；或核销页 200 但 winning_record.status 不变
      （页面是静态示意，没有落库）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1304..1407（104 行）。无符号被块外引用；注册仍在原位置调用。
"""
from types import SimpleNamespace

import lottery_state as _ls
import verifier_auth as _verifier_auth
from flask import request


def register(app, ctx):
    """挂载核销族（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _override_route = ctx.override_route

    # 核销链接 + 核销页 + 发放流水
    #   GET /weixin/guest/winning/record/verifyurl  线上回「核销站前缀」，
    #        routes.py 罐头桩里是原站外链 → 本地指到自带核销页。
    #   GET/POST /verify/winning?tradeNo=  明文 HTML 核销页（扫码直达）：
    #        显示奖品/中奖人/状态，POST 置已核销并写发放流水。
    #   GET  /m/activity/lottery/grants            发放流水（后台可查）
    #   POST/PUT /m/activity/lottery/grants/settle 打款状态机 pending→sent/failed
    # 判据：对一条真实中奖单 POST 本页 -> winning_record.status='1'，
    #       data/lottery_grants.json 出现同 tradeNo 流水。
    # ==================================================================
    import html as _html

    def _winning_verifyurl():
        return _reply({'status': 'ok', 'message': '',
                       'data': request.host_url.rstrip('/')
                       + '/verify/winning?tradeNo='}, request.path)

    app.add_url_rule('/weixin/guest/winning/record/verifyurl',
                     endpoint='extra_winning_verifyurl',
                     view_func=_winning_verifyurl, methods=['GET'])
    _override_route('/weixin/guest/winning/record/verifyurl', 'GET',
                    _winning_verifyurl)

    _VERIFY_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>奖品核销</title>
<style>
body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
     background:#f5f6f8;margin:0;min-height:100vh;display:flex;
     align-items:center;justify-content:center}
.card{background:#fff;border-radius:14px;padding:26px 22px;
      width:min(420px,86vw);box-shadow:0 8px 28px rgba(0,0,0,.08)}
h1{font-size:18px;margin:0 0 14px}
table{width:100%;border-collapse:collapse;font-size:14px}
td{padding:8px 0;border-bottom:1px solid #eee;word-break:break-all}
td:first-child{color:#888;width:84px;white-space:nowrap}
button{width:100%;margin-top:18px;padding:12px;border:0;border-radius:10px;
       background:#2f6bff;color:#fff;font-size:15px}
.ok{color:#0a7d33;margin-top:14px}.err{color:#c02626;margin-top:14px}
</style></head><body><div class="card"><h1>奖品核销</h1>{{CONTENT}}</div></body></html>"""

    def _verify_page(trade_no='', message=''):
        rec = _ls.verify_record(trade_no) if trade_no else None
        if not rec:
            content = '<p class="err">奖品不存在或核销链接无效</p>'
        else:
            rows = (('奖品', rec.get('prizeName') or ''),
                    ('中奖人', rec.get('nickname') or ''),
                    ('订单号', rec.get('tradeNo') or ''),
                    ('玩法', rec.get('category') or ''),
                    ('中奖时间', rec.get('createTime') or ''))
            content = '<table>%s</table>' % ''.join(
                '<tr><td>%s</td><td>%s</td></tr>'
                % (_html.escape(str(k)), _html.escape(str(v)))
                for k, v in rows)
            if message:
                content += '<p class="ok">%s</p>' % _html.escape(message)
            elif str(rec.get('status') or '') == '1':
                content += '<p class="ok">已核销（%s）</p>' % _html.escape(
                    str(rec.get('verifyTime') or ''))
            else:
                content += ('<form method="post"><input type="hidden"'
                            ' name="tradeNo" value="%s">'
                            '<button type="submit">确认核销</button></form>'
                            % _html.escape(str(rec.get('tradeNo') or '')))
        return _VERIFY_PAGE.replace('{{CONTENT}}', content)

    @app.route('/verify/winning', methods=['GET', 'POST'],
               endpoint='extra_verify_winning_page')
    def extra_verify_winning_page():
        if not _verifier_auth.authorized():
            return '需要已授权的核销员账号', 403
        trade_no = (request.args.get('tradeNo')
                    or request.form.get('tradeNo') or '').strip()
        if request.method == 'POST':
            grant = _ls.issue_grant(trade_no, 'verify') if trade_no else None
            if not grant:
                return _verify_page(trade_no), 404
            return _verify_page(trade_no, '核销成功')
        if trade_no and not _ls.verify_record(trade_no):
            return _verify_page(trade_no), 404
        return _verify_page(trade_no)

    def _grants():
        a = request.args
        rows = _ls.grants_list({'tradeNo': a.get('tradeNo') or '',
                                'status': a.get('status') or '',
                                'category': a.get('category') or ''})
        return _reply({'status': 'ok', 'message': '', 'data': rows},
                      request.path)

    def _grants_settle():
        body = _json_body()
        grant = _ls.settle_grant(body.get('tradeNo') or '',
                                 body.get('status') or '')
        if not grant:
            return _reply({'status': 'failure', 'message': '流水不存在'},
                          request.path)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': grant},
                      request.path)

    app.add_url_rule('/m/activity/lottery/grants',
                     endpoint='extra_lottery_grants', view_func=_grants,
                     methods=['GET'])
    app.add_url_rule('/m/activity/lottery/grants/settle',
                     endpoint='extra_lottery_grants_settle',
                     view_func=_grants_settle, methods=['POST', 'PUT'])

    return SimpleNamespace()
