"""启动仪式 —— 后台「设置」页与大屏启动链路（唯一实现）。

能力 / 判据 / 反例
------------------
能力：GET  /m/activity/starter/setting   回显（静态快照 + site_prefs 覆盖）
      PUT  /m/activity/starter/setting   保存（site_prefs.save，落
                                       data/site_setting.json；合并点在
                                       state.apply_hudongs，/m/setup 立即生效）
      GET  /m/activity/starter/launching 回读（落 data/starter_launching.json）
      PUT  /m/activity/starter/launching 保存（routes.py 桩只挂 GET/POST，
                                       前端保存用 PUT -> 405，本模块补 rule）
判据：PUT setting 后 GET /m/setup 的 data.setting 同步；PUT launching 后
      GET 回读同一 payload；两对接口全程 status=ok 且值可回读。
反例：launching 不补 PUT 时前端保存 405（Rec 记 status=null，页面校验已过
      但链路断）；setting 只回静态快照不回 site_prefs 覆盖时，后台保存
      成功、重进页面/大屏仍是旧值。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀，刀 9）。
注册仍在 extra_routes 原 launching 段位置调用（_override_get/_override_route
已在其前定义，故 setting 段随迁）。
"""
import json
import os

from flask import request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 后台设置页线上响应的静态存档（回显基线；site_prefs 覆盖其上）
STARTER_SETTING_SRC = os.path.join(
    ROOT, 'data', 'api', 'admin', 'm_activity_starter_setting.json')


def starter_setting_base():
    """静态快照的 data 段（缺文件/坏 JSON 回空 dict，不抛）。"""
    try:
        with open(STARTER_SETTING_SRC, encoding='utf-8') as f:
            obj = json.load(f)
        data = obj.get('data', obj) if isinstance(obj, dict) else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def register(app, ctx):
    """挂载启动仪式设置/保存（ctx 字段：reply/read_json/write_json/
    json_body/override_get/override_route）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body

    import site_prefs as _prefs

    # ---- 后台「设置」页：背景/皮肤/背景音乐 --------------------------
    @app.get('/m/activity/starter/setting', endpoint='extra_starter_setting_get')
    def extra_starter_setting_get():
        data = _prefs.merge(starter_setting_base())
        data.setdefault('bgmList', [])
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)

    # routes.py 先注册的 GET 桩会遮蔽同名补充路由（Werkzeug 同路径同方法
    # 取先注册者），就地换已注册规则的 view_function。
    ctx.override_get('/m/activity/starter/setting', extra_starter_setting_get)

    @app.put('/m/activity/starter/setting', endpoint='extra_starter_setting_put')
    def extra_starter_setting_put():
        _prefs.save(_json_body())
        return _reply({'status': 'ok', 'message': '保存成功'}, request.path)

    # ---- 启动仪式保存（前端用 PUT；routes.py 桩只有 GET/POST）--------
    def _get_launching():
        return _reply({'status': 'ok', 'message': '',
                       'data': _read_json('starter_launching.json', {})},
                      '/m/activity/starter/launching')

    def _save_launching():
        cur = _read_json('starter_launching.json', {})
        if not isinstance(cur, dict):
            cur = {}
        try:
            payload = _json_body() or {}
        except Exception:
            payload = {}
        if isinstance(payload, dict):
            cur.update(payload)
            _write_json('starter_launching.json', cur)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': cur},
                      '/m/activity/starter/launching')

    ctx.override_route('/m/activity/starter/launching', 'GET', _get_launching)
    if not any(r.rule == '/m/activity/starter/launching'
               and 'PUT' in (r.methods or ())
               for r in app.url_map.iter_rules()):
        app.add_url_rule('/m/activity/starter/launching',
                         endpoint='extra_starter_launching_put',
                         view_func=_save_launching, methods=['PUT'])
