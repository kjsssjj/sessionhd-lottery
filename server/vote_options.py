"""现场投票选项库 —— VoteOptionDialog 依赖的 4 条接口（唯一实现）。

能力 / 判据 / 反例
------------------
能力：现场投票 → 轮次编辑 → 向导第 2 步「选择选项」弹窗（VoteOptionDialog，
      VoteEdit-*.js）依赖：
        GET  /m/activity/score/vote/options?no&size&txt
             -> 分页对象 {pageable, no, size, totalPages, totalElements
                          [, dataList]}（空库无 dataList，前端
                          `t.dataList = t.dataList||[]` 兜底）
        GET  /m/activity/score/vote/options/list
             -> 全量数组（`E.get($+'/list')` 直接当数组用）
        POST /m/activity/score/vote/options  -> 新增（body 即选项对象）
        PUT  /m/activity/score/vote/options  -> 修改（body 含 id）
      选项字段（VoteEdit-CemMnCXP.js 表单 body 实测）：id / txt（名称）/
      subName（子名称）/ optionType（none|image|audio|video）/ content
      （内容）/ description（描述）。3/5/30 只是勾选到轮次时的映射值，
      不是存储值。
判据：4 条接口 200；空库分页与线上实测同构；POST 后分页 GET 能回读。
反例：拆分前 Flask 直接 404 -> 弹窗空表 + pageerror
      "Request failed with status code 404"（q() 的分页 GET）。
      线上 200（密文）实测：空库 data = {"pageable":true,"no":1,"size":10,
      "totalPages":0,"totalElements":0}（无 dataList 字段）。

来源：现场投票向导实测（2026-12-06）发现的真实缺口；routes.py 桩里
没有这些路径，`_override_route` 对不存在的 rule 会静默返回 False，
必须按 xlsx_import 的 `_ensure_route` 模式 add_url_rule 补挂。
"""
import math
import time

from flask import request


def register(app, ctx):
    """挂载现场投票选项库（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body
    ACTIVITY_ID = ctx.activity_id

    FILE = 'vote_options.json'

    def _rows():
        rows = _read_json(FILE, [])
        return rows if isinstance(rows, list) else []

    def _next_id(rows):
        ids = [r.get('id') for r in rows
               if isinstance(r, dict) and isinstance(r.get('id'), int)]
        return (max(ids) if ids else 0) + 1

    def _page():
        rows = [r for r in _rows() if isinstance(r, dict)]
        try:
            no = max(1, int(request.args.get('no', 1)))
        except (TypeError, ValueError):
            no = 1
        try:
            size = max(1, int(request.args.get('size', 10)))
        except (TypeError, ValueError):
            size = 10
        txt = (request.args.get('txt') or '').strip()
        if txt:
            # 弹窗「查询」按名称（txt 字段）过滤；title/name 兼存兼容。
            rows = [r for r in rows
                    if txt in str(r.get('txt') or r.get('title')
                                  or r.get('name') or '')]
        rows.sort(key=lambda r: r.get('id') or 0, reverse=True)
        total = len(rows)
        data = {'pageable': True, 'no': no, 'size': size,
                'totalPages': int(math.ceil(total / size)) if total else 0,
                'totalElements': total}
        chunk = rows[(no - 1) * size: no * size]
        # 线上空库无 dataList 字段（@JsonInclude NON_NULL 形态），前端兜底；
        # 有数据时才带。
        if chunk:
            data['dataList'] = chunk
        return data

    def get_options():
        return _reply({'status': 'ok', 'message': '', 'data': _page()},
                      request.path)

    def get_options_list():
        return _reply({'status': 'ok', 'message': '', 'data': _rows()},
                      request.path)

    def save_option(method):
        body = _json_body()
        if not isinstance(body, dict):
            body = {}
        rows = _rows()
        if method == 'PUT':
            oid = body.get('id')
            for i, r in enumerate(rows):
                if isinstance(r, dict) and r.get('id') == oid:
                    rows[i] = dict(r, **body)
                    _write_json(FILE, rows)
                    return _reply({'status': 'ok', 'message': '',
                                   'data': rows[i]}, request.path)
            # id 不存在按新增落库，避免前端「保存无响应」
            body['id'] = oid if isinstance(oid, int) else _next_id(rows)
        else:
            body['id'] = _next_id(rows)
        body.setdefault('activityId', ACTIVITY_ID)
        body.setdefault('createTime',
                        time.strftime('%Y-%m-%d %H:%M:%S'))
        rows.append(body)
        _write_json(FILE, rows)
        return _reply({'status': 'ok', 'message': '', 'data': body},
                      request.path)

    def post_option():
        return save_option('POST')

    def put_option():
        return save_option('PUT')

    def _ensure_route(path, method, fn, endpoint):
        # routes.py 桩里没有这些路径时 _override_route 静默返回 False
        # （xlsx_import 同款模式），必须 add_url_rule 补挂。
        if ctx.override_route(path, method, fn):
            return
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])

    PATH = '/m/activity/score/vote/options'
    _ensure_route(PATH, 'GET', get_options, 'vote_options_page')
    _ensure_route(PATH, 'POST', post_option, 'vote_options_create')
    _ensure_route(PATH, 'PUT', put_option, 'vote_options_update')
    _ensure_route(PATH + '/list', 'GET', get_options_list,
                  'vote_options_list')
