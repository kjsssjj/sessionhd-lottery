"""结果页/详情页补缺 —— admin assets 字面量巡检挖出的 8 个 404 端点（唯一实现）。

能力 / 判据 / 反例
------------------
能力：这批请求此前 Flask 直接 404，点进「结果」页就弹「加载失败」：
      GET /m/activity/score/grades/<id> / targets/<id> / ballots/<id> /
      votes/<id> -> 对象（GradeResult/TargetResult/BallotResult/VoteResult）；
      GET .../details/count/<type> / judge/details/count / entry -> 数组；
      GET /m/activity/other/sale/orders/count/<type> -> 数组；
      GET /m/activity/game/<gname>/games -> GreenList 分页对象；
      GET /m/activity/other/rushs/<identify> -> RushResult 默认对象。
      结果页都是 `e = {}` 形参直接 Object.assign / 空数组 .map，所以 data
      必须是对象或数组（返回桩的 {} 数组页会 TypeError）。
判据：上述 8 条 GET 全 200 且 data 类型正确（对象 vs _page_of 分页）。
反例：拆分前（无此段）404 -> clientapp 点「结果」页弹「加载失败」。
      extra_game_games 的 _page_of 依赖块外定义 —— 拆分时必须经 ctx 注入
      （曾因 xlsx 拆分带走 _page_of 造成请求期 NameError，见 C19/_page_of）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1651..1757（107 行）。块内函数块外零引用，无回导。
"""
from types import SimpleNamespace

import lottery_state as _ls
from flask import request


def register(app, ctx):
    """挂载结果页/详情页补缺（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    ACTIVITY_ID = ctx.activity_id
    _game_cat = ctx.game_cat
    _page_of = ctx.page_of

    # ==================================================================
    # 结果页 / 详情页补缺（admin assets 字面量巡检）
    # ------------------------------------------------------------------
    # 这批请求此前 Flask 直接 404，点进「结果」页就弹「加载失败」：
    #   GET /m/activity/score/grades/<id>           -> 对象（GradeResult）
    #   GET /m/activity/score/targets/<id>          -> 对象（TargetResult）
    #   GET /m/activity/score/ballots/<id>          -> 对象（BallotResult）
    #   GET /m/activity/score/votes/<id>            -> 对象（VoteResult）
    #   GET /m/activity/score/target/details/count/<type>   -> 数组
    #   GET /m/activity/score/grade/judge/details/count     -> 数组
    #   GET /m/activity/score/grade/judge/details/entry     -> 数组
    #   GET /m/activity/other/sale/orders/count/<type>      -> 数组
    # 结果页都是 `e = {}` 形参直接 Object.assign / 空数组 .map，
    # 所以 data 必须是对象或数组（返回桩的 {} 数组页会 TypeError）。
    # ==================================================================
    def _score_grade_detail(rid):
        g = _read_json('grade_stash.json', {})
        g = g if isinstance(g, dict) else {}
        entries = g.get('entries') if isinstance(g.get('entries'), list) else []
        judges = g.get('judges') if isinstance(g.get('judges'), list) else []
        entry_rows = []
        for e in entries:
            if not isinstance(e, dict):
                continue
            row = dict(e)
            row.setdefault('entryId', e.get('id'))
            row.setdefault('entry', {'id': e.get('id'), 'name': e.get('name', '')})
            entry_rows.append(row)
        judge_rows = []
        for j in judges:
            if not isinstance(j, dict):
                continue
            row = dict(j)
            row.setdefault('judgeId', j.get('id'))
            row.setdefault('judge', {'id': j.get('id'), 'name': j.get('name', '')})
            judge_rows.append(row)
        return {'id': rid, 'activityId': ACTIVITY_ID,
                'title': '年度评选', 'name': '年度评选',
                'judgeType': 'professional', 'scoreSource': 'judge',
                'status': 'o', 'display': '0', 'sort': 1, 'createTime': '',
                'gradeEntryList': entry_rows, 'gradeJudgeList': judge_rows,
                'gradeOptionList': []}

    # 各结果页 setup 里写死的默认对象（缺字段会渲染成 undefined）
    _SCORE_DETAIL_SKELETON = {
        'targets': {'patternCode': 'target_default', 'label': '目标',
                    'type': 'personal', 'duration': 0, 'unit': '万元',
                    'quickList': [], 'status': 'w', 'display': '0'},
        'ballots': {'status': 'o', 'ballotPointList': [],
                    'ballotItemList': []},
        'votes': {'status': 'o', 'voteOptionConfigList': []},
    }

    def _score_detail(kind, rid):
        if kind == 'grades':
            return _score_grade_detail(rid)
        data = dict(_SCORE_DETAIL_SKELETON.get(kind, {}))
        data.update({'id': rid, 'activityId': ACTIVITY_ID, 'name': '',
                     'sort': 1, 'createTime': ''})
        return data

    for _kind in ('grades', 'targets', 'ballots', 'votes'):
        def _detail_view(rid, _k=_kind):
            return _reply({'status': 'ok', 'message': '',
                           'data': _score_detail(_k, rid)}, request.path)
        _detail_view.__name__ = 'extra_score_%s_detail' % _kind
        try:
            app.add_url_rule('/m/activity/score/%s/<int:rid>' % _kind,
                             endpoint=_detail_view.__name__,
                             view_func=_detail_view, methods=['GET'])
        except Exception:
            pass

    # 结果统计明细：页面直接 `.then(e=>[])` / `.reduce`，必须是数组。
    @app.get('/m/activity/score/target/details/count/<kind>',
             endpoint='extra_score_target_count')
    @app.get('/m/activity/score/grade/judge/details/count',
             endpoint='extra_score_judge_count')
    @app.get('/m/activity/score/grade/judge/details/entry',
             endpoint='extra_score_judge_entry')
    @app.get('/m/activity/other/sale/orders/count/<kind>',
             endpoint='extra_sale_order_count')
    def extra_result_count(kind=None):
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    # 组合玩法列表（CombinationList）：GridList 分页对象。
    @app.get('/m/activity/game/<gname>/games', endpoint='extra_game_games')
    def extra_game_games(gname):
        rows = _ls.list_rounds(_game_cat(gname))
        if not rows:
            stash = _read_json('game_rounds_stash.json', {})
            if isinstance(stash, dict):
                rows = (stash.get(gname) or stash.get(_game_cat(gname))
                        or [])
        rows = rows if isinstance(rows, list) else []
        return _reply({'status': 'ok', 'message': '', 'data': _page_of(rows)},
                      request.path)

    # 抢答结果页（RushResult）：Object.assign 到默认对象，字段都要在。
    @app.get('/m/activity/other/rushs/<identify>',
             endpoint='extra_rush_detail')
    def extra_rush_detail(identify):
        data = {'id': identify, 'identify': identify, 'type': 'personal',
                'rushTeamList': [], 'rushQuestionList': [],
                'rushEntrys': [], 'status': 'w'}
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    return SimpleNamespace()
