"""嘉宾队伍（teams）—— 拔河「选择队伍」弹窗的数据源。

能力 / 判据 / 反例
------------------
- 拔河轮次表单的「请配置游戏队伍」校验 gameTeamList 长度；修法入口是
  「选择队伍」弹窗（RankedTopFormItem-DJ2w5ghP.js: title=`选择队伍`），
  数据源：
      GET  /m/activity/guest/teams -> 裸数组（前端 k.value 直接遍历）
      POST /m/activity/guest/teams -> 弹窗内「添加」行内新建
  「选择全部」把 k.value 全选进 F.value → 确认回填 gameTeamList。
反例：本地此前完全没注册该路径（HTTP 404）→ 弹窗列表恒空 →
      「选择全部」无对象可选 → 「请配置游戏队伍」永不过（拔河 GUARDED 根因）。
数据：data/guest_teams_stash.json；seed 红队/蓝队两条。
"""
import time

from flask import request


def register(app, ctx):
    """挂载嘉宾队伍接口（ctx 字段见 vote_options.py 同款约定）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body

    FILE = 'guest_teams_stash.json'

    def _seed():
        return [
            {'id': 1, 'name': '红队', 'logo': '',
             'createTime': time.strftime('%Y-%m-%d %H:%M:%S')},
            {'id': 2, 'name': '蓝队', 'logo': '',
             'createTime': time.strftime('%Y-%m-%d %H:%M:%S')}]

    def _rows():
        rows = _read_json(FILE, None)
        if not isinstance(rows, list) or not rows:
            rows = _seed()
            _write_json(FILE, rows)
        return rows

    def _next_id(rows):
        ids = [r.get('id') for r in rows
               if isinstance(r, dict) and isinstance(r.get('id'), int)]
        return (max(ids) if ids else 0) + 1

    def view():
        rows = _rows()
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '', 'data': rows},
                          request.path)
        body = _json_body()
        if not isinstance(body, dict):
            body = {}
        if request.method == 'POST':
            body['id'] = body.get('id') or _next_id(rows)
            body.setdefault('createTime',
                            time.strftime('%Y-%m-%d %H:%M:%S'))
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:  # DELETE
            tid = body.get('id')
            rows = [r for r in rows if str(r.get('id')) != str(tid)]
        _write_json(FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _ensure_route(path, method, fn, endpoint):
        if ctx.override_route(path, method, fn):
            return
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])

    PATH = '/m/activity/guest/teams'
    for _m in ('GET', 'POST', 'PUT', 'DELETE'):
        _ensure_route(PATH, _m, view, 'guest_teams_' + _m.lower())
