"""人数上限解除 —— 试用/标准/企业三档额度调大 + setup 回显覆盖（唯一实现）。

能力 / 判据 / 反例
------------------
能力：后台创建页额度来自 GET /required → data.setup 的
      trial/standard/enterpriseActivityGuestCount（原站抓包 10/300/1000，
      enterprise='0' 时按「试用版 10 人」显示）。routes.py 该接口是
      明文数据，这里包一层：三个额度与 guestLimit/listdrawImportLimit
      统一调到 _GUEST_LIMIT=100000（尾数避 9：嘉宾端 winningAutoRelease
      判据是 guestLimit%10===9）；/m/customer/activity/setup/current
      与 /m/setup 同样覆盖。各接口服务端本就不做人数拦截。
判据：GET /required 回 setup 三档额度均为 100000；
      GET /m/customer/activity/setup/current 同样回 100000；
      GET /m/setup 的 data.activity.guestLimit/listdrawImportLimit
      均为 100000；创建活动后 GET 活动详情 guestLimit=100000。
反例：routes.py 桩回原站 10/300/1000 —— 后台创建页显示「试用版
      10 人」；或只改创建页不覆盖 setup/current —— 已有活动仍按
      旧额度拦截导入。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L2243..2332（90 行）。_GUEST_LIMIT 被块前的嵌套函数
（guestLimit 回显）在请求期引用，经 register() 返回值回导。
"""
from types import SimpleNamespace

import json

from flask import request


def register(app, ctx):
    """挂载人数上限解除（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _crypto = ctx.crypto
    _original_get = ctx.original_get
    _override_route = ctx.override_route
    _read_last_path = ctx.read_last_path

    # 活动「人数上限」全部解除
    #   创建页额度取 GET /required → data.setup 里的
    #   trial/standard/enterpriseActivityGuestCount（原站抓包 10/300/1000，
    #   账户 enterprise='0' 时按「试用版 10 人」显示并作为本场额度）。
    #   routes.py 该接口是明文数据，这里包一层：三个额度调大后重回；
    #   各接口服务端本就不做人数拦截。
    #   （注：/m/tieredGuestsPrices 只回价格区间数组，不含 setup，别包错。）
    #
    #   「全部解除」的其它落点共用同一个额度真值：
    #   · activity.guestLimit —— 后台「人数上限」行、获奖人数上限、
    #     名单抽奖导入上限（listdrawImportLimit）、升级按钮禁用阈值；
    #   · /m/customer/activity/setup/current 与活动列表/详情一起调大；
    #   · 尾数刻意避开 9：嘉宾端 winningAutoRelease 判据是 guestLimit%10===9。
    # ==================================================================
    _GUEST_LIMIT = 100000
    _required_origin = _original_get('/required')

    def _required_unlimited():
        out = _required_origin() if _required_origin else None
        if out is None:
            return _reply({'status': 'ok', 'message': '', 'data': {}},
                          '/required')
        try:
            raw = (out.get_data(as_text=True)
                   if hasattr(out, 'get_data') else str(out))
            text = raw.strip('"')
            if not text.startswith('{'):
                if _crypto:
                    try:
                        text = _crypto.decrypt_text(text)
                    except Exception:
                        pass
            env = json.loads(text)
            setup = (env.get('data') or {}).get('setup')
            if isinstance(setup, dict):
                setup['trialActivityGuestCount'] = _GUEST_LIMIT
                setup['standardActivityGuestCount'] = _GUEST_LIMIT
                setup['enterpriseActivityGuestCount'] = _GUEST_LIMIT
                setup['enterpriseActivityLimit'] = 99
            # 落地页：启动时前端直接 push 这个 path。抓包快照里写死的是
            # /activity/account/pwd，必须换成「上次停留页」——见 /m/path 注释。
            _body = env.get('data')
            if isinstance(_body, dict):
                _body['path'] = _read_last_path()
            return _reply(env, '/required')
        except Exception:
            return out

    if _required_origin:
        _override_route('/required', 'GET', _required_unlimited)

    # 当前活动 setup：activity.guestLimit / listdrawImportLimit 同额度解除
    #   （后台「人数上限」行、获奖人数上限、名单抽奖导入上限都以这里为真值；
    #    routes.py:212 的 data 先经 state.apply_hudongs 处理，包装时保留。）
    _cur_origin = _original_get('/m/customer/activity/setup/current')

    def _current_unlimited():
        out = _cur_origin() if _cur_origin else None
        if out is None:
            return _reply({'status': 'ok', 'message': '', 'data': {}},
                          '/m/customer/activity/setup/current')
        try:
            raw = (out.get_data(as_text=True)
                   if hasattr(out, 'get_data') else str(out))
            text = raw.strip('"')
            if not text.startswith(('{', '[')):
                if _crypto:
                    try:
                        text = _crypto.decrypt_text(text)
                    except Exception:
                        pass
            env = json.loads(text)
            act = (env.get('data') or {}).get('activity')
            if isinstance(act, dict):
                act['guestLimit'] = _GUEST_LIMIT
                act['listdrawImportLimit'] = _GUEST_LIMIT
                # 结构对齐线上快照（data/api2/m_customer_activity_setup_current
                # .json）：线上 activity 子对象含这 4 个键（实测当时值均为
                # 空串），本地缺键 → GET 结构 diff missing=4。前端 Base.js
                # 有默认 '' 兜底，但回显路径依赖键存在。
                for _k in ('compSveIcon', 'qrcodeTips',
                           'qrcodeTipsColor', 'remark'):
                    act.setdefault(_k, '')
            return _reply(env, '/m/customer/activity/setup/current')
        except Exception:
            return out

    if _cur_origin:
        _override_route('/m/customer/activity/setup/current', 'GET',
                        _current_unlimited)

    # 大屏 / 嘉宾端 setup：data.activity.guestLimit / listdrawImportLimit
    #   同额度解除。大屏首页与 clientapp 读 GET /m/setup 的 activity 对象，
    #   快照里是原站试用版 10 —— 不覆盖则端上仍按 10 人显示（2026-12-06
    #   实测：setup/current 已 100000 而 /m/setup 仍 10，用户指出的缺口）。
    _setup_origin = _original_get('/m/setup')

    def _setup_unlimited():
        out = _setup_origin() if _setup_origin else None
        if out is None:
            return _reply({'status': 'ok', 'message': '', 'data': {}},
                          '/m/setup')
        try:
            raw = (out.get_data(as_text=True)
                   if hasattr(out, 'get_data') else str(out))
            text = raw.strip('"')
            if not text.startswith(('{', '[')):
                if _crypto:
                    try:
                        text = _crypto.decrypt_text(text)
                    except Exception:
                        pass
            env = json.loads(text)
            act = (env.get('data') or {}).get('activity')
            if isinstance(act, dict):
                act['guestLimit'] = _GUEST_LIMIT
                act['listdrawImportLimit'] = _GUEST_LIMIT
            return _reply(env, '/m/setup')
        except Exception:
            return out

    if _setup_origin:
        _override_route('/m/setup', 'GET', _setup_unlimited)

    return SimpleNamespace(guest_limit=_GUEST_LIMIT)
