"""活动 CRUD —— 新建/保存/删除/发布/复制 + 保留天数真落库（唯一实现）。

能力 / 判据 / 反例
------------------
能力：线上契约（产物取证：ActivityCreate / ActivityPublish / ActivityList）：
      POST m/customer/activities body=活动对象 → 新建；
      PUT 同路径 → 基础信息保存；DELETE → 删除；
      POST m/customer/activities/publish body 含 uid → 发布（改时间/保留
      天数 expiryDays）；POST .../clone body={fromId,name…} → 复制出新
      活动；GET m/customer/activity/setup?uid= → data.{activity,setting,
      signin,activityAppList,activityHudongList}。存储 data/activities.json；
      _act_upsert 供支付段（支付即发布）复用。
判据：POST publish expiryDays=15 → GET setup?uid= 回读
      activity.expiryDays == 15；POST 新建 → GET 列表多一行；
      DELETE → 列表减少；clone → 出现新 uid。
反例：修复前 POST 落在 activities_extra_stash.json，GET 从不读它 ——
      页面回「操作成功」、回读 expiryDays=None（写后无人读 = 假成功）。

★ 注册必须在 extra_routes.register() 末尾：_register_list_fill(
  '/m/customer/activities') 与 extra_activity_list 都会抢 POST/GET，
  先注册的会被覆盖（实测）。本模块只含函数定义，注册留在原位置。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L531..726（196 行）。8 个符号被尾段注册与支付段引用，经
register() 返回值回导。
"""
import os
import time
from types import SimpleNamespace

from flask import request


def register(app, ctx):
    """挂载活动 CRUD（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _json_body = ctx.json_body
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _setting_patch_for = ctx.setting_patch_for

    # 活动 CRUD —— 「数据保留 15 天」必须真落库（expiryDays）
    #   线上契约（产物取证：ActivityCreate / ActivityPublish / ActivityList）：
    #     POST   m/customer/activities           body=活动对象         -> 新建
    #     PUT    m/customer/activities           body=活动对象         -> 基础信息保存
    #     DELETE m/customer/activities           body=活动对象         -> 删除
    #     POST   m/customer/activities/publish   body=活动对象(含 uid) -> 发布(改时间/保留天数)
    #     POST   m/customer/activities/clone     body={fromId,name…}   -> 复制出新活动
    #     GET    m/customer/activity/setup?uid=  -> data.{activity,setting,signin,
    #                                                activityAppList,activityHudongList}
    #   判据：POST publish expiryDays=15 -> GET setup?uid= 回读 activity.expiryDays == 15
    #   反例：修复前 POST 落在 activities_extra_stash.json，而 GET 从不读它
    #         -> 页面回「操作成功」、回读 expiryDays=None（写后无人读 = 假成功）
    #   ★ 注册必须放 register() 末尾：_register_list_fill('/m/customer/activities')
    #     与 extra_activity_list 都会抢 POST/GET，先注册的会被覆盖（实测）。
    # ==================================================================
    _ACT_DB = 'activities.json'
    _ACT_LIST_SRC = 'api2/m_customer_activities__no_size.json'
    _ACT_SETUP_SRC = 'api2/m_customer_activity_setup_current.json'

    def _acts_doc():
        """活动库：{list:[活动…], deleted:[uid…]}。

        首次从线上真响应（列表 dataList[0]）+ 基础信息页历史保存
        （admin_settings_stash['/m/customer/activities']）合并出基线。
        """
        obj = _read_json(_ACT_DB, None)
        if isinstance(obj, dict) and isinstance(obj.get('list'), list):
            return obj
        src = _read_json(_ACT_LIST_SRC, {}) or {}
        rows = (src.get('data') or {}).get('dataList') or []
        base = dict(rows[0]) if rows else {}
        legacy = _setting_patch_for('/m/customer/activities')
        if isinstance(legacy, dict) and legacy:
            base.update(legacy)
        doc = {'list': [base] if base else [], 'deleted': []}
        _write_json(_ACT_DB, doc)
        return doc

    def _acts_list():
        doc = _acts_doc()
        gone = set(doc.get('deleted') or [])
        return [a for a in doc['list']
                if isinstance(a, dict) and a.get('uid') not in gone]

    def _act_find(uid):
        for a in _acts_list():
            if uid and a.get('uid') == uid:
                return a
        return None

    def _act_normalize(d):
        """日期补时分秒（与线上存法一致：开始 00:00:00 / 结束 23:59:59），天数转 int。"""
        for k, tail in (('startTime', ' 00:00:00'), ('endTime', ' 23:59:59')):
            v = d.get(k)
            if isinstance(v, str) and len(v) == 10:
                d[k] = v + tail
        if 'expiryDays' in d:
            try:
                d['expiryDays'] = int(d['expiryDays'])
            except (TypeError, ValueError):
                pass
        return d

    def _act_body():
        body = _json_body() or {}
        data = body.get('data') if isinstance(body.get('data'), dict) else body
        return data if isinstance(data, dict) else {}

    def _act_upsert(data):
        """按 uid（退化为 id）更新；两者都没有则新建。返回写入后的活动。"""
        doc = _acts_doc()
        lst = doc['list']
        uid = data.get('uid')
        act = next((a for a in lst if uid and a.get('uid') == uid), None)
        if act is None and data.get('id') not in (None, ''):
            act = next((a for a in lst
                        if str(a.get('id')) == str(data.get('id'))), None)
        if act is None:
            act = {'id': max([a.get('id') or 0 for a in lst] or [0]) + 1,
                   'uid': os.urandom(16).hex(),
                   'createTime': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'status': 'i',
                   'version': data.get('version') or 't',
                   'type': data.get('type') or 'common',
                   'joinType': data.get('joinType') or 'pn',
                   'officeApps': [],
                   'expiryDays': 365}
            lst.append(act)
        for k, v in data.items():
            if k in ('id', 'uid', 'customerId'):
                continue
            act[k] = v
        _act_normalize(act)
        doc['deleted'] = [u for u in (doc.get('deleted') or [])
                          if u != act.get('uid')]
        _write_json(_ACT_DB, doc)
        return act

    def extra_activities_get(**kw):
        lst = _acts_list()
        name = (request.args.get('name') or '').strip()
        if name:
            lst = [a for a in lst if name in (a.get('name') or '')]
        for k in ('status', 'version'):
            v = (request.args.get(k) or '').strip()
            if v:
                lst = [a for a in lst if a.get(k) == v]
        try:
            no = max(int(request.args.get('no') or 1), 1)
            size = max(int(request.args.get('size') or 5), 1)
        except (TypeError, ValueError):
            no, size = 1, 5
        chunk = lst[(no - 1) * size: no * size]
        return _reply({'status': 'ok', 'message': '', 'data': {
            'pageable': True,
            'no': no, 'size': size,
            'totalPages': (len(lst) + size - 1) // size,
            'totalElements': len(lst),
            'dataList': chunk}}, request.path)

    def extra_activities_save(**kw):
        act = _act_upsert(_act_body())
        return _reply({'status': 'ok', 'message': '保存成功', 'data': act},
                      request.path)

    def extra_activities_delete(**kw):
        body = _json_body(allow_list=True)
        if not body:
            body = _json_body()
        items = body if isinstance(body, list) else [body]
        uids, ids = set(), set()
        for x in items:
            if not isinstance(x, dict):
                continue
            inner = x.get('data') if isinstance(x.get('data'), dict) else x
            if inner.get('uid'):
                uids.add(inner.get('uid'))
            if inner.get('id') not in (None, ''):
                ids.add(str(inner.get('id')))
        doc = _acts_doc()
        keep, gone = [], list(doc.get('deleted') or [])
        for a in doc['list']:
            if a.get('uid') in uids or str(a.get('id')) in ids:
                gone.append(a.get('uid'))
            else:
                keep.append(a)
        doc['list'] = keep
        doc['deleted'] = sorted({u for u in gone if u})
        _write_json(_ACT_DB, doc)
        return _reply({'status': 'ok', 'message': '删除成功'}, request.path)

    def extra_activity_setup(**kw):
        """活动设置读取/保存。

        data 必须含 activity/setting/signin/activityHudongList —— 前端
        `v.setActivity(n.activity)` 直接解引用，缺 activity 整页停住（实测形状
        取自 api2/m_customer_activity_setup_current.json 的线上真响应）。
        """
        if request.method in ('POST', 'PUT'):
            return _reply({'status': 'ok', 'message': '保存成功',
                           'data': _act_upsert(_act_body())}, request.path)
        act = _act_find(request.args.get('uid')) or (_acts_list() or [None])[0] or {}
        base = _read_json(_ACT_SETUP_SRC, {}) or {}
        data = base.get('data') if isinstance(base, dict) else None
        data = dict(data) if isinstance(data, dict) else {}
        data['activity'] = dict(act)
        data.setdefault('setting', {})
        data.setdefault('signin', {})
        data.setdefault('activityAppList', [])
        data.setdefault('activityHudongList', [])
        return _reply({'status': 'ok', 'message': '', 'data': data}, request.path)

    def extra_activity_setup_time(**kw):
        """可选开始日期 = 今天（线上实测 data 就是 'YYYY-MM-DD' 字符串）。"""
        return _reply({'status': 'ok', 'message': '操作成功',
                       'data': time.strftime('%Y-%m-%d')}, request.path)

    def extra_activities_publish(**kw):
        act = _act_upsert(_act_body())
        return _reply({'status': 'ok', 'message': '发布成功', 'data': act},
                      request.path)

    def extra_activities_clone(**kw):
        data = _act_body()
        from_id = data.get('fromId')
        src = next((a for a in _acts_list()
                    if str(a.get('id')) == str(from_id)
                    or a.get('uid') == from_id), None)
        base = dict(src) if src else {}
        for k in ('id', 'uid', 'createTime', 'fromId'):
            base.pop(k, None)
        base.update({k: v for k, v in data.items() if k != 'fromId'})
        base['status'] = 'i'
        act = _act_upsert(base)
        return _reply({'status': 'ok', 'message': '复制成功', 'data': act},
                      request.path)

    return SimpleNamespace(
        activities_get=extra_activities_get,
        activities_save=extra_activities_save,
        activities_delete=extra_activities_delete,
        activity_setup=extra_activity_setup,
        activity_setup_time=extra_activity_setup_time,
        activities_publish=extra_activities_publish,
        activities_clone=extra_activities_clone,
        act_upsert=_act_upsert)
