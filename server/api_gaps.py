"""api_gaps.py — 前端产物里引用、本地却 404 的后台接口补齐（2026-12-11）。

来源：tools/claude-plugin/spotlight-dev/skills/spotlight-replicate/scripts/api_gap.py
扫 output/ 前端 JS 得到 306 条接口，本地 404 的 31 条里排除误报后逐条补。
每条的契约都取自前端产物（调用方法、子路径、表格列 prop），见各段注释。

三类实现，按数据来源诚实区分：
  A. 有真实数据源 → 从 lottery_state 读（号签/福利抽奖明细、游戏排名/积分记录）
  B. 原站有、本地无数据源的列表/配置页 → 落 data/*_stash.json 的 CRUD 闭环
     （写后回读一致；初始为空，不编造数据）
  C. 依赖微信生态的入口（公众号授权、公众号签到） → 本地等价跳转或明确说明
"""
import csv
import io
import time

from flask import Response, redirect, request

import lottery_state as _ls


def _page(rows, a):
    try:
        no = max(1, int(a.get('no') or 1))
        size = max(1, int(a.get('size') or 10))
    except Exception:
        no, size = 1, 10
    return {'pageable': True, 'no': no, 'size': size,
            'totalPages': (len(rows) + size - 1) // size,
            'totalElements': len(rows),
            'dataList': rows[(no - 1) * size: no * size]}


def _guest_fields(nickname, avatar, identify=''):
    name = nickname or ('嘉宾%s' % str(identify or '')[-4:])
    return {'nickname': name, 'name': name, 'headimgurl': avatar or '',
            'avatar': avatar or '',
            'guest': {'name': name, 'nickname': name, 'headimgurl': avatar or ''}}


def register(app, ns):
    reply, json_body = ns.reply, ns.json_body
    read_json, write_json = ns.read_json, ns.write_json
    crud, save = ns.register_list_crud, ns.register_save

    def ok(data=None, msg=''):
        body = {'status': 'ok', 'message': msg}
        if data is not None:
            body['data'] = data
        return reply(body, request.path)

    def add(rule, view, methods, name):
        app.add_url_rule(rule, endpoint='gap_' + name, view_func=view, methods=methods)
        # routes.py 里同 rule 的空桩（stub_*，回 data:{}）先注册会遮蔽本路由：
        # 按方法覆盖到已有规则上（escape/clear、corp/choice、dedicates/flowers 实测）
        for m in methods:
            ns.override_route(rule, m, view)

    # ── B. 列表页 CRUD（HudongList/GridList 契约：GET 分页、DELETE idList、/<id>、/sort）──
    lists = {
        '/m/activity/other/dedicates': 'dedicates_stash.json',            # 献花：设置列表
        '/m/activity/other/dedicate/details': 'dedicate_details_stash.json',  # 献花记录
        '/m/activity/other/escape': 'escape_questions_stash.json',        # 密室逃脱题库
        '/m/activity/other/escape/list/progress': 'escape_progress_stash.json',  # 闯关记录
        '/m/activity/other/honored/guests': 'honored_guests_stash.json',  # 嘉宾介绍
        '/m/activity/other/koi/message': 'koi_messages_stash.json',       # 锦鲤祝福记录
        '/m/activity/other/richtext/messages': 'richtext_messages_stash.json',
        '/m/activity/other/wish/records': 'wish_records_stash.json',      # 许愿记录
        '/m/activity/score/grade/guest/details': 'grade_guest_details_stash.json',  # 打分明细
        '/m/activity/setup/push/record': 'push_records_stash.json',       # 数据推送记录
        '/m/activity/starter/present/records': 'present_records_stash.json',  # 签到有礼记录
        '/m/customer/corp': 'corps_stash.json',                           # 主办方
        '/m/activity/brand/tree/elements': 'tree_elements_stash.json',    # 设计器签到树元素
    }
    for path, stash in lists.items():
        crud(path, stash)

    # 前端用到的「清空」子路径：dedicate/details DELETE、escape POST、
    # koi/message PUT、richtext/messages PUT、wish/records POST（产物实读）
    def _clear_for(stash):
        def _v():
            write_json(stash, [])
            return ok(msg='操作成功')
        return _v

    for path in ('/m/activity/other/dedicate/details', '/m/activity/other/escape',
                 '/m/activity/other/koi/message', '/m/activity/other/richtext/messages',
                 '/m/activity/other/wish/records', '/m/activity/other/escape/list/progress'):
        add(path + '/clear', _clear_for(lists[path]), ['POST', 'PUT', 'DELETE'],
            'clear_' + path.strip('/').replace('/', '_'))

    # 献花：GET dedicates/flowers（花束目录，独立集合）
    def _flowers():
        rows = read_json('dedicate_flowers_stash.json', [])
        return ok(rows if isinstance(rows, list) else [])
    add('/m/activity/other/dedicates/flowers', _flowers, ['GET'], 'dedicate_flowers')

    # 数据推送：POST push/record/resend（重推）→ 记录重推次数与时间
    def _resend():
        b = json_body() or {}
        ids = {str(x) for x in (b.get('idList') or [b.get('id')]) if x is not None}
        rows = read_json(lists['/m/activity/setup/push/record'], [])
        for r in rows:
            if str(r.get('id')) in ids:
                r['resendCount'] = int(r.get('resendCount') or 0) + 1
                r['updateTime'] = time.strftime('%Y-%m-%d %H:%M:%S')
        write_json(lists['/m/activity/setup/push/record'], rows)
        return ok(msg='操作成功')
    add('/m/activity/setup/push/record/resend', _resend, ['POST'], 'push_resend')

    # 主办方：PUT corp/choice {id} → 选为当前主办方（单选）
    def _choice():
        b = json_body() or {}
        rows = read_json(lists['/m/customer/corp'], [])
        for r in rows:
            r['choice'] = '1' if str(r.get('id')) == str(b.get('id')) else '0'
        write_json(lists['/m/customer/corp'], rows)
        return ok(msg='操作成功')
    add('/m/customer/corp/choice', _choice, ['PUT', 'POST'], 'corp_choice')

    # ── B'. 单对象配置页（GET 回对象，POST/PUT 保存后 GET 合并回显）──
    for path in ('/m/activity/brand/tapho',            # 品牌形象/拍照
                 '/m/activity/other/escape/config',    # 密室逃脱设置
                 '/m/activity/other/richtext',         # 富文本
                 '/m/activity/starter/setting/subject'):  # 设计器主题
        save(path, ['POST', 'PUT'], merge_get=True)

    # ── A. 号签抽奖 / 福利抽奖 中奖明细（真实数据：winning_record + 轮次奖品）──
    # 产物：LotdrawDetail/WelfareDetail GridList url=…/details，
    #   extra-condition {lotdrawId|welfareId}，筛选 lotdrawPrizeId，
    #   列读 e.row.lotdrawPrize.{type,prizeName,amount,minAmount,maxAmount,extraData}
    def _draw_details(cat, id_key, prize_key, list_key):
        def _v():
            a = request.args
            rid = a.get(id_key) or ''
            if not str(rid).isdigit():
                return ok(_page([], a))
            rd = _ls.get_round(cat, int(rid)) or {}
            prizes = {str(p.get('id')): p for p in (rd.get(list_key) or [])}
            rows = []
            for r in _ls.records_for_round(int(rid)):
                p = prizes.get(str(r.get('prizeId'))) or {
                    'id': r.get('prizeId'), 'type': r.get('prizeType') or 'other',
                    'prizeName': r.get('prizeName'), 'amount': r.get('amount')}
                row = dict(r)
                row[prize_key] = p
                row[prize_key + 'Id'] = p.get('id')
                rows.append(row)
            want = a.get(prize_key + 'Id') or ''
            if want:
                rows = [r for r in rows if str(r.get(prize_key + 'Id')) == str(want)]
            return ok(_page(rows, a))
        return _v

    add('/m/activity/lottery/lotdraw/details',
        _draw_details('lotdraw', 'lotdrawId', 'lotdrawPrize', 'lotdrawPrizeList'),
        ['GET'], 'lotdraw_details')
    add('/m/activity/lottery/welfare/details',
        _draw_details('welfare', 'welfareId', 'welfarePrize', 'welfarePrizeList'),
        ['GET'], 'welfare_details')

    # ── A. 游戏总排名 / 积分赛（真实数据：game_score 表，跨全部游戏轮次）──
    # 产物列：ranking/detail → score, ranking + 头像昵称；
    #   points/record → pointsGame.name, gameTeam.name, score, createTime（可 DELETE）；
    #   personalAllRankings → score, ranking；teamAllRankings → teamName, teamNum, score, ranking
    def _score_rows():
        with _ls._lock, _ls._conn() as c:
            rows = c.execute(
                "SELECT s.*, g.nickname, g.avatar FROM game_score s"
                " LEFT JOIN winning_guest g ON g.category=s.category AND g.identify=s.identify"
                " ORDER BY s.id DESC").fetchall()
            return [dict(r) for r in rows]

    def _personal(mode):
        agg = {}
        for s in _score_rows():
            k = s.get('identify') or ''
            a = agg.setdefault(k, {'score': 0.0, 'n': 0,
                                   'guestId': s.get('guestId') or 0,
                                   **_guest_fields(s.get('nickname'), s.get('avatar'), k)})
            sc = float(s.get('score') or 0)
            a['score'] = max(a['score'], sc) if mode == 'max' else a['score'] + sc
            a['n'] += 1
        out = sorted(agg.values(), key=lambda x: -x['score'])
        for i, r in enumerate(out, 1):
            r['ranking'] = i
            r['score'] = int(r['score']) if float(r['score']).is_integer() else r['score']
        return out

    def _ranking_detail():
        return ok(_page(_personal(request.args.get('scoreType') or 'sum'), request.args))
    add('/m/activity/game/ranking/detail', _ranking_detail, ['GET'], 'ranking_detail')

    def _personal_all():
        return ok(_page(_personal('sum'), request.args))
    add('/m/activity/game/points/detail/personalAllRankings', _personal_all, ['GET'],
        'points_personal')

    def _team_all():
        teams = {}
        for s in _score_rows():
            tid = s.get('teamId') or 0
            if not tid:
                continue
            t = teams.setdefault(tid, {'teamId': tid, 'teamName': '队伍%s' % tid,
                                       'teamLogo': '', 'members': set(), 'score': 0.0})
            t['members'].add(s.get('identify'))
            t['score'] += float(s.get('score') or 0)
        out = sorted(teams.values(), key=lambda x: -x['score'])
        for i, t in enumerate(out, 1):
            t['teamNum'] = len(t.pop('members'))
            t['ranking'] = i
        return ok(_page(out, request.args))
    add('/m/activity/game/points/detail/teamAllRankings', _team_all, ['GET'], 'points_team')

    def _points_record():
        if request.method == 'DELETE':
            b = json_body() or {}
            ids = [int(x) for x in (b.get('idList') or []) if str(x).isdigit()]
            if ids:
                with _ls._lock, _ls._conn() as c:
                    c.executemany('DELETE FROM game_score WHERE id=?',
                                  [(i,) for i in ids])
            return ok(msg='操作成功')
        rows = []
        for s in _score_rows():
            r = {'id': s.get('id'), 'score': s.get('score'),
                 'createTime': s.get('createTime') or s.get('updateTime') or '',
                 'pointsGame': {'code': s.get('category'), 'name': s.get('category')},
                 'gameTeam': {'id': s.get('teamId') or 0,
                              'name': ('队伍%s' % s['teamId']) if s.get('teamId') else ''},
                 **_guest_fields(s.get('nickname'), s.get('avatar'), s.get('identify'))}
            rows.append(r)
        return ok(_page(rows, request.args))
    add('/m/activity/game/points/record', _points_record, ['GET', 'DELETE'], 'points_record')

    # ── 拍卖：付款审核 POST details/status {id,status:paid|unpaid}；导出 details/export ──
    # routes.py 的 auction/details 是空桩（data:{}），本地无拍卖出价存档：
    # 审核结果落 auction_details_stash.json；导出按该存档出 CSV（空存档即只有表头）。
    def _auction_status():
        b = json_body() or {}
        if b.get('status') not in ('paid', 'unpaid'):
            return reply({'status': 'invalid', 'message': '请选择付款状态'}, request.path)
        b = {k: b.get(k) for k in ('id', 'status', 'title', 'name', 'nickname',
                                   'price', 'amount', 'createTime') if k in b}
        rows = read_json('auction_details_stash.json', [])
        hit = False
        for r in rows:
            if str(r.get('id')) == str(b.get('id')):
                r.update(b)
                hit = True
        if not hit:
            rows.append(b)
        write_json('auction_details_stash.json', rows)
        return ok(msg='操作成功')
    add('/m/activity/other/auction/details/status', _auction_status, ['POST', 'PUT'],
        'auction_status')

    def _auction_export():
        rows = read_json('auction_details_stash.json', [])
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(['ID', '拍品', '出价人', '出价', '付款状态', '时间'])
        def cell(v):  # 防 CSV 公式注入
            s = '' if v is None else str(v)
            return "'" + s if s[:1] in ('=', '+', '-', '@', '\t', '\r') else s
        for r in rows if isinstance(rows, list) else []:
            w.writerow([cell(x) for x in [r.get('id'), r.get('title') or r.get('name') or '',
                        r.get('nickname') or '', r.get('price') or r.get('amount') or '',
                        {'paid': '已付款', 'unpaid': '未付款'}.get(r.get('status'), ''),
                        r.get('createTime') or '']])
        return Response('﻿' + buf.getvalue(), mimetype='text/csv; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename=auction_details.csv'})
    add('/m/activity/other/auction/details/export', _auction_export, ['GET'], 'auction_export')

    # ── C. 微信生态入口 ──
    # 公众号签到二维码（产物 Signin：pn 类型 = fe(`weixin/guest/signin`)）：原站先走
    # 公众号网页授权再落手机签到页；本地无公众号，直接跳本地手机签到页，参数原样带过去。
    def _wx_signin():
        qs = request.query_string.decode('utf-8', 'ignore')
        return redirect('/clientapp/#/pages/guest/signin' + (('?' + qs) if qs else ''))
    add('/weixin/guest/signin', _wx_signin, ['GET'], 'wx_guest_signin')

    # 核销员扫码页（产物 client：$clientUrl + `verifier/verify?tradeNo=&uid=`）
    # 与核销记录页（MyPrize：B(`verifier/record`)）：原站是公众号内页，本地跳 clientapp。
    def _verifier_page(target):
        def _v():
            qs = request.query_string.decode('utf-8', 'ignore')
            return redirect('/clientapp/#/pages/verifier/' + target + (('?' + qs) if qs else ''))
        return _v
    add('/verifier/verify', _verifier_page('verify'), ['GET'], 'verifier_verify_page')
    add('/verifier/record', _verifier_page('record'), ['GET'], 'verifier_record_page')

    # 添加授权公众号（产物 Copyright：<a href=…m/customer/pns/auth>）= 微信开放平台
    # 第三方授权，本地无法完成，如实告知而不是假装成功。
    def _pns_auth():
        html = ('<!doctype html><meta charset="utf-8"><title>公众号授权</title>'
                '<body style="font-family:sans-serif;padding:40px">'
                '<h3>本地版不支持公众号授权</h3>'
                '<p>原站此处跳转微信开放平台，由公众号管理员扫码授权；本地部署没有接入微信第三方平台，'
                '无法完成授权。签到、互动等功能用手机浏览器扫码即可使用。</p>'
                '<p><a href="javascript:history.back()">返回</a></p></body>')
        return Response(html, mimetype='text/html')
    add('/m/customer/pns/auth', _pns_auth, ['GET'], 'pns_auth')
