#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
复刻 —— 基于采集 + 分析的结果，生成可运行的服务端与页面骨架。

产出：
  server/app.py        Flask 应用：托管三端静态 + 按分析结果生成接口桩
  server/routes.py     由分析结果生成的接口桩（返回真实结构的 mock）
  server/run.py        启动器（eventlet，支持原生 WebSocket）
  server/ws.py         WebSocket 通道（router 协议 + 原站加解密）
"""
import json
import os
import re
from typing import Any, Dict, List, Optional

from .site import APPS, BIZ_PATHS, BIZ_PREFIXES

HEADER = '"""本文件由 sxhd.recreate 自动生成，请勿手改。"""\n'


def _load_analysis(root: str) -> Dict[str, Dict]:
    out = {}
    d = os.path.join(root, 'output', 'analysis')
    if not os.path.isdir(d):
        return out
    for fn in os.listdir(d):
        if fn.endswith('.json'):
            try:
                out[fn[:-5]] = json.load(open(os.path.join(d, fn), encoding='utf-8'))
            except Exception:
                pass
    return out


# 端点别名：某些接口的响应结构记录在另一个文件名下
# （大屏的 /m/setup 与后台的"当前活动配置"结构完全一致）
ENDPOINT_ALIASES = {
    # /m/setup 现在有直接抓到的真值（data/decrypted/m__setup.json），不再借用别名
    '/auth/passed/setup': 'm__customer__activity__setup__current',
    '/m/materials': 'm__materials',
    '/m/activity/join/types': 'm__activity__join__types',
    '/m/hudong/categories': 'm__hudong__categories',
    '/m/hudong/patterns': 'm__hudong__patterns',
    '/m/path': 'm__path',
}

# 额外合并进某个端点 data 的字段
# 客户端有全局 axios 拦截器，命中 status==='ok' 就返回 t.data，
# 所以这里只需把补充字段并进 data 即可。
MERGE_INTO = {
    '/auth/passed/setup': [('share', 'm__activity__setup__share')],
}

# 返回活动配置的端点：返回前应用"互动项开关"（决定大屏渲染哪些组件）
# ★ 业务端点：这些路径**必须由业务逻辑处理**，不能让「原站镜像」的罐头遮蔽。
#   实测坑：处理器原先挂在**无前缀**路径（/guest/signin/do），而前端一律带
#   `/weixin` 前缀（$platform || 'weixin' -> baseURL += 'weixin/'），于是请求
#   全部落在镜像上 —— HTTP 200，但**什么都没落库**。

_NL = chr(10)

# 生成物里的 _payload：入站请求体**是密文**（实测），必须先解密再当 JSON 用。
#
# ★ 形态陷阱（实测踩到，是本项目第 3 个「200 但什么都没发生」）：
#   前端把密文**当 JSON 字符串**发 —— body 形如 `"FJ3eMIRa…"`（**带引号**）。
#   于是 `json.loads(raw)` **成功**返回一个 `str`，`isinstance(obj, dict)` 为假，
#   旧代码就直接 `return {}` —— **解密分支永远走不到**，payload 恒为空。
#   后果：签到能过（前端不校验回包），但名字静默落成默认「访客」，name/area 全空。
#   判据：POST /weixin/guest/signin/do 后 guest 表新行的 nickname 应等于前端发来的 realName。
#   修法：解析结果是 str 时，把它**再当密文解一层**（两个候选都试）。
_PAYLOAD_SRC = r"""
def _payload():
    raw = request.get_data(as_text=True) or ''
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except Exception:
        obj = None
    if isinstance(obj, dict):
        return obj
    cands = [obj] if isinstance(obj, str) else []
    cands.append(raw)
    if _crypto:
        for c in cands:
            try:
                got = json.loads(_crypto.decrypt_text(c))
                if isinstance(got, dict):
                    return got
            except Exception:
                continue
    return {}
"""


CONFIG_PATHS = {
    '/m/setup',
    '/auth/passed/setup',
    '/m/customer/activity/setup/current',
}


def _decrypted_endpoints(root: str) -> Dict[str, Any]:
    """data/decrypted/<path with __>.json -> {'/real/path': 真实 data}"""
    out: Dict[str, Any] = {}
    d = os.path.join(root, 'data', 'decrypted')
    if not os.path.isdir(d):
        return out
    for fn in os.listdir(d):
        if not fn.endswith('.json'):
            continue
        # WS 帧采样存档（b44bf6a）：多 code 聚合 map（barrage.get/frame.logo.get/...），
        # 不是 HTTP 信封。若纳入会生成一条线上**不存在**的 /ws_frame_get 接口桩
        # （实测：routes.py 计数 137->138，C2 字节保真判据翻红）。
        if fn == 'ws_frame_get.json':
            continue
        path = '/' + fn[:-5].replace('__', '/')
        try:
            obj = json.loads(open(os.path.join(d, fn), encoding='utf-8').read())
        except Exception:
            continue
        if isinstance(obj, dict) and 'data' in obj:
            out[path] = obj['data']
        elif obj is not None:
            out[path] = obj
    # 套用别名
    for alias, src in ENDPOINT_ALIASES.items():
        src_path = '/' + src.replace('__', '/')
        if src_path in out and alias not in out:
            out[alias] = out[src_path]
    # 合并补充字段
    for target, extras in MERGE_INTO.items():
        if target not in out or not isinstance(out[target], dict):
            continue
        for key, src in extras:
            src_path = '/' + src.replace('__', '/')
            if src_path in out:
                out[target][key] = out[src_path]
    return out


def _decrypted_methods(root: str) -> Dict[str, str]:
    """data/decrypted/_methods.json -> {'/real/path': 'POST'}

    ★ 为什么需要：`data/decrypted/<path>.json` 只存**响应体**、没有方法。
      缺了方法就**不能断言** —— 一律猜 GET 会把前端的 POST 打成 405。
      （实测：前端 `this.$http.post(this.signinUrl, e)`，signinUrl="guest/signin/do"）
      产地：caiji/scripts/collect_methods.py（静态产物 + 转录器 method_map）。
    """
    p = os.path.join(root, 'data', 'decrypted', '_methods.json')
    if not os.path.isfile(p):
        return {}
    try:
        obj = json.loads(open(p, encoding='utf-8').read())
    except Exception:
        return {}
    out: Dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                out[k if k.startswith('/') else '/' + k] = v.upper()
    for alias, src in ENDPOINT_ALIASES.items():
        sp = '/' + src.replace('__', '/')
        if sp in out and alias not in out:
            out[alias] = out[sp]
    return out


def _route_deco(path: str, methods: Dict[str, str]) -> str:
    """镜像路由的装饰器：已知用已知；未知 ``GET+POST`` 都收。

    错的断言比"不知道"更糟 —— 断言错的 GET 会把**合法的 POST 打成 405**。
    """
    m = methods.get(path)
    if m:
        return f'    @app.route({path!r}, methods=[{m!r}])\n'
    return f"    @app.route({path!r}, methods=['GET', 'POST'])\n"


# --- 凭据脱敏：真实手机号 / 令牌不得进入**被跟踪的**生成物 -------------------------
# ★ 根因（实测）：data/decrypted/ 存的是**原站真实响应**（按设计只在磁盘、不入库），
#   但 gen_routes 会把它整段嵌进 server/routes.py —— 而 routes.py 是被跟踪的。
#   于是「不入库的真实数据」被复制进了 git。改产物没用：重生成会原样写回。
#   脱敏必须发生在**嵌入前**，且只改值、不改结构（前端对这些字段只做展示）。
_CRED_PHONE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
_CRED_TOKEN = re.compile(r'Dxy[0-9A-Za-z]{6,}')

# 敏感键名：值整体掩码。★ 为什么不能只靠上面两条正则：
#   实测 m__customer__me 里除 mobile 外还有 salt（密码盐）、username、
#   accessToken（UUID 形态），E3 的两条正则**一个都拓不到** —— 判据作用域小于
#   「凭据隔离」这个能力名，绿了也不算数。键名是稳定的语义，比猜格式可靠。
#   mobile 不进这里：它用模式掩码能保留「11 位手机号」的形态，前端格式校验仍能过。
_SENSITIVE_KEYS = {'password', 'pwd', 'salt', 'token', 'accessToken',
                   'refreshToken', 'secret', 'username'}


def _scrub(obj):
    """递归把真实凭据掩码：先按敏感键名整体抹，再对剩下字符串做模式扫描。"""
    if isinstance(obj, dict):
        return {k: ('********' if k in _SENSITIVE_KEYS and isinstance(v, str) and v
                    else _scrub(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    if isinstance(obj, str):
        s = _CRED_PHONE.sub(lambda m: m.group(0)[:3] + '****' + m.group(0)[-2:], obj)
        return _CRED_TOKEN.sub(lambda m: m.group(0)[:3] + '*' * (len(m.group(0)) - 3), s)
    return obj


def gen_routes(root: str, analysis: Dict[str, Dict]) -> str:
    """生成接口桩。

    优先级：
      1. data/decrypted/ 里从原站密文解出来的**真实**接口 + 真实响应结构
      2. 静态分析扫出的接口路径（结构未知，返回空 data）
    """
    real = _decrypted_endpoints(root)
    methods = _decrypted_methods(root)
    scraped = set()
    for r in analysis.values():
        for api in r.get('apis', []):
            p = api if api.startswith('/') else '/' + api
            if '{' not in p and not p.endswith('/'):
                scraped.add(p)

    lines = [HEADER,
             'import json\n',
             'from flask import jsonify, request\n',
             'import state\n',
             'import ws\n',
             'try:\n',
             '    from sxhd import crypto as _crypto\n',
             'except Exception:\n',
             '    _crypto = None\n',
             '# 素材 URL 本地化：唯一实现在 sxhd/media.py（与 extra_routes 共用）。\n'
             '# 静态嵌入的真实响应里素材全是原站 CDN 主机，断网即裂图；\n'
             '# 只在 _reply 出口改写，磁盘存档保持与线上字节一致。\n',
             'try:\n',
             '    from sxhd.media import localize_media as _localize_media\n',
             'except Exception:\n',
             '    _localize_media = None\n',
             '\nACTIVITY_ID = 129015\n',
             '\n# 线上这几类接口的响应是**加密的**（客户端 encryptText/decryptText）：\n'
             '#   admin /m/*  ·  client /weixin/* 与 /auth/passed/*  ·  screen /m/*\n'
             '# 复刻必须同样加密，否则真实前端解不出来。\n'
             '# ★ 2026-12-06 直连实测：成功信封才加密；失败信封（status!=ok）\n'
             '#   线上是**明文** JSON（/m/setup、/m/dictionaries、/m/materials 的\n'
             '#   invalid 响应均以 `{` 开头）。故加密与否还要看 status。\n',
             'ENCRYPT_PREFIXES = ("/m/", "/weixin/", "/auth/", '
             '"/alone/", "/verifier/", "/required")\n',
             '\ndef _reply(payload, path=""):\n',
             '    \"\"\"按线上约定返回：先本地化素材 URL，再按前缀+status 决定密文/明文\"\"\"\n',
             '    if _localize_media:\n',
             '        payload = _localize_media(payload)\n',
             '    if (_crypto and path and path.startswith(ENCRYPT_PREFIXES)\n',
             '            and isinstance(payload, dict) and payload.get("status") == "ok"):\n',
             '        return _crypto.encrypt_text(json.dumps(payload, ensure_ascii=False))\n',
             '    return jsonify(payload)\n',
             '\n',
             _PAYLOAD_SRC,
             'def register(app):\n',
             '    """注册接口桩（含原站真实响应结构）"""\n']
    n_real = n_stub = 0

    _biz = set(BIZ_PATHS)
    for _bp in BIZ_PATHS:
        for _pre in BIZ_PREFIXES:
            _biz.add(_pre + _bp)

    for path, data in sorted(real.items()):
        if path in _biz:
            continue
        fn = 'real_' + re.sub(r'\W+', '_', path).strip('_')
        # 嵌成 Python 字符串字面量，运行时 json.loads —— 避免 true/false 被当 Python 关键字
        # _scrub：原站真实响应里的手机号/令牌必须先掩码，见上方根因说明
        payload = json.dumps(json.dumps(_scrub(data), ensure_ascii=False))
        lines += [
            '\n' + _route_deco(path, methods),
            f'    def {fn}():\n',
            f'        # 结构来自原站密文解密（data/decrypted/）\n',
            f'        data = json.loads({payload})\n',
        ]
        if path in CONFIG_PATHS:
            lines.append('        data = state.apply_hudongs(data)  # 应用互动项开关\n')
        lines.append(f'        return _reply({{"status": "ok", "message": "", "data": data}}, {path!r})\n')
        n_real += 1

    for path in sorted(scraped - set(real)):
        if path in _biz:
            continue
        fn = 'stub_' + re.sub(r'\W+', '_', path).strip('_')
        lines += [
            '\n' + _route_deco(path, methods),
            f'    def {fn}():\n',
            f'        return _reply({{"status": "ok", "message": "", "data": {{}}}}, {path!r})\n',
        ]
        n_stub += 1

    if not (n_real or n_stub):
        lines += ['    pass\n']

    # ---------------- 业务端点（签到闭环） ----------------
    lines += [
        '\n    # ---- 业务端点 ----\n',
        '\n    @app.get("/m/keep")\n',
        '    def _keep():\n',
        '        # 大屏发消息时若 socket 已关会探活此接口；必须回 ok，否则界面报"断开连接"\n',
        '        return jsonify({"status": "ok", "message": "", "data": {}})\n',
        '\n    @app.get("/activity/quick/inputs")\n',
        '    def _quick_inputs():\n',
        '        code = request.args.get("hudongCode", "")\n',
        '        if code != "signin":\n',
        '            return jsonify({"status": "ok", "message": "", "data": []})\n',
        '        return jsonify({"status": "ok", "message": "", "data": [\n',
        '            {"code": "name", "fieldName": "姓名", "type": "text", "required": "1", "sort": 0},\n',
        '            {"code": "area", "fieldName": "区域", "type": "select", "required": "1", "sort": 1},\n',
        '            {"code": "sex", "fieldName": "性别", "type": "radio", "required": "1", "sort": 2},\n',
        '            {"code": "mobile", "fieldName": "手机号码", "type": "number", "required": "2", "sort": 3},\n',
        '        ]})\n',
        '\n    @app.post("/guest/signin/do")\n',
        '    def _signin_do():\n',
        '        payload = _payload()  # 线上前端加密上传，先解密\n',
        '        g = state.signin(ACTIVITY_ID, payload)\n',
        '        try:\n',
        '            # 大屏两处消费都要数组（guest store add / onFrameSigninCreateMessage\n',
        '            # 都是 t.forEach），单对象每次签到都抛 TypeError（GAMES-E2E 实测）\n',
        '            ws.broadcast("guest.signin.create", [g])\n',
        '        except Exception:\n',
        '            pass\n',
        '        return jsonify({"status": "ok", "message": "", "data": g})\n',
        '\n    @app.post("/guest/signin/update")\n',
        '    def _signin_update():\n',
        '        payload = _payload()  # 线上前端加密上传，先解密\n',
        '        gid = payload.get("id") or payload.get("guestId")\n',
        '        g = state.update_signin(int(gid), payload) if gid else {}\n',
        '        try:\n',
        '            ws.broadcast("guest.signin.update", g)\n',
        '        except Exception:\n',
        '            pass\n',
        '        return jsonify({"status": "ok", "message": "", "data": g})\n',
        '\n    @app.get("/m/activity/signin/count")\n',
        '    def _signin_count():\n',
        '        return jsonify({"status": "ok", "message": "", "data": state.guest_count(ACTIVITY_ID)})\n',
        '\n    @app.route("/dev/hudong", methods=["GET", "POST"])\n',
        '    def _dev_hudong():\n',
        '        """互动项开关：?code=signin&show=1 —— 决定大屏渲染哪些组件"""\n',
        '        if request.method == "POST":\n',
        '            body = request.get_json(silent=True) or {}\n',
        '            code = body.get("code", "")\n',
        '            show = str(body.get("show", "1")) in ("1", "true", "True")\n',
        '        else:\n',
        '            code = request.args.get("code", "")\n',
        '            show = request.args.get("show", "1") in ("1", "true", "True")\n',
        '        if not code:\n',
        '            return jsonify({"status": "ok", "message": "", "data": state.enabled_hudongs()})\n',
        '        state.set_hudong(code, show)\n',
        '        return jsonify({"status": "ok", "message": "", "data": state.enabled_hudongs()})\n',
    ]

    # ★ 业务端点的**带前缀别名** —— 修「200 但不落库」。
    #   前端 baseURL = '/' + ($platform || 'weixin')，实际调 /weixin/<path>；
    #   原先业务处理器只挂无前缀路径 -> 请求全落镜像罐头。
    _biz_views = [('/m/keep', 'GET', '_keep'),
                  ('/activity/quick/inputs', 'GET', '_quick_inputs'),
                  ('/guest/signin/do', 'POST', '_signin_do'),
                  ('/guest/signin/update', 'POST', '_signin_update'),
                  ('/m/activity/signin/count', 'GET', '_signin_count')]
    lines.append(_NL + '    # ---- 业务端点：带前缀别名（前端实际路径） ----' + _NL)
    for _p, _m, _f in _biz_views:
        for _pre in BIZ_PREFIXES:
            _full = _pre + _p
            lines.append('    app.add_url_rule(' + repr(_full) + ', endpoint="biz_" + ' + repr(_full)
                         + '.strip("/").replace("/", "_"), view_func=' + _f
                         + ', methods=[' + repr(_m) + '])' + _NL)


    lines.append(f'\n# 真实结构接口 {n_real} 条，占位接口 {n_stub} 条，业务端点 5 条\n')
    return ''.join(lines)


def gen_state(root: str) -> str:
    return f'''{HEADER}import json
import os
import threading
import time

_ERR = None
try:
    import sqlite3
except Exception as _e:  # pragma: no cover
    sqlite3 = None
    _ERR = _e

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'state.db')
_lock = threading.Lock()


def _conn():
    if sqlite3 is None:
        raise RuntimeError(f'sqlite3 不可用: {{_ERR}}')
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS guest(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            activityId INTEGER, nickname TEXT, name TEXT, mobile TEXT,
            sex TEXT, area TEXT, avatar TEXT, extra TEXT,
            createTime TEXT, status TEXT DEFAULT 'p')""")
        c.commit()


# ---------------- 访客 / 签到 ----------------

def signin(activity_id: int, payload: dict) -> dict:
    """新增一条签到记录，返回访客对象（大屏 signin.create 的 data）"""
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    # ★ 线上前端用 realName 传名字（实测 payload 键：avatar/area/realName/signinType/
    #   userid/checkedPrivacy/signLocus/groupCode/showBlessWords —— **没有 nickname**）。
    #   少了 realName 这一支，签到的名字会静默落成默认「访客」。
    nick = (payload.get('nickname') or payload.get('name') or payload.get('realName') or '访客')
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO guest(activityId,nickname,name,mobile,sex,area,avatar,extra,createTime)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (activity_id, nick, payload.get('name') or payload.get('realName', ''), payload.get('mobile', ''),
             payload.get('sex', ''), payload.get('area', ''), payload.get('avatar', ''),
             json.dumps(payload, ensure_ascii=False), now))
        c.commit()
        gid = cur.lastrowid
        row = c.execute("SELECT * FROM guest WHERE id=?", (gid,)).fetchone()
    return _row_to_guest(row)


def _row_to_guest(row) -> dict:
    d = {{
        'id': row['id'], 'guestId': row['id'], 'activityId': row['activityId'],
        'nickname': row['nickname'], 'name': row['name'], 'mobile': row['mobile'],
        'sex': row['sex'], 'area': row['area'], 'avatar': row['avatar'],
        'headimgurl': row['avatar'], 'createTime': row['createTime'], 'status': row['status'],
    }}
    # 头像统一兜底（手写模块 avatars）：自己头像 -> 池分配 -> 首字 SVG。
    # guest 表 82% 空头像 + 71 条原站外链都靠这一处收敛，分支里不再各写。
    try:
        import avatars as _ap
        _u = _ap.resolve_avatar(d)
        if _u:
            d['avatar'] = _u
            d['headimgurl'] = _u
    except Exception:
        pass
    return d


def guest_list(activity_id: int, limit: int = 2000) -> list:
    """签到名单（大屏 guest store 的数据源）。

    ★ limit 原为 200（最新窗口），但活动 guest 表有 1108 人：抽奖预抽/
      名单类玩法的中奖者可能落在窗外，大屏 fillGuestData / 记录弹窗用
      guestId 反查 store 得 undefined -> 头像空白（lamp 实测 5 张卡空 3 张）。
      2000 覆盖当前体量，与「参与池/签到名单全员可见」一致。
    """
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM guest WHERE activityId=? ORDER BY id DESC LIMIT ?",
            (activity_id, limit)).fetchall()
    return [_row_to_guest(r) for r in rows]


def guest_count(activity_id: int) -> int:
    with _lock, _conn() as c:
        return c.execute("SELECT COUNT(*) FROM guest WHERE activityId=?", (activity_id,)).fetchone()[0]


def update_signin(guest_id: int, payload: dict) -> dict:
    with _lock, _conn() as c:
        # * avatar 落库（2026-12-09 修「头像边框/漫画头像保存不落盘」）：
        #   前端签名编辑表单发 form{{avatar,originalAvatar,groupCode}}，旧实现
        #   只更新昵称/地区，改了头像刷新即回退。COALESCE(NULLIF) 保证
        #   本次没带 avatar 时不清空已有头像。
        c.execute("UPDATE guest SET nickname=COALESCE(?,nickname), name=?, mobile=?, sex=?, area=?,"
                  " avatar=COALESCE(NULLIF(?,''),avatar) WHERE id=?",
                  (payload.get('nickname') or payload.get('realName'), payload.get('name') or payload.get('realName', ''), payload.get('mobile', ''),
                   payload.get('sex', ''), payload.get('area', ''), payload.get('avatar') or '', guest_id))
        c.commit()
        row = c.execute("SELECT * FROM guest WHERE id=?", (guest_id,)).fetchone()
    return _row_to_guest(row) if row else {{}}


def delete_signin(guest_id: int) -> bool:
    with _lock, _conn() as c:
        n = c.execute("DELETE FROM guest WHERE id=?", (guest_id,)).rowcount
        c.commit()
    return n > 0


# ---------------- 互动项开关 ----------------
# 原站的 activityHudongList 只含"已购买/已配置"的项，且靠 status/showStatus 决定是否上屏。
# 大屏据此决定渲染哪些组件；不在列表里 = 永不渲染。这里允许把任意 hudong 注入并置为展示态。

HUDONG_FILE = os.path.join(os.path.dirname(DB), 'hudongs.json')

# 注入时的默认模板（字段对齐原站结构）
_HUDONG_TEMPLATE = {{
    'activityId': None, 'hudongCode': '', 'name': '', 'icon': '',
    'status': '1', 'showStatus': '1', 'sort': 5000,
    'hudong': {{'categoryCode': 'starter', 'subCategoryCode': 'starter', 'name': '',
               'code': '', 'showSide': 'b', 'sort': 5000, 'icon': '', 'display': '1',
               'chargingMethod': 'free', 'originalPrice': 0.0, 'currentPrice': 0.0,
               'drawable': '0', 'classifiable': '0', 'turnable': '0', 'groupable': '0',
               'shelfStatus': '1', 'joinTypeList': ['pn', 'mp', 'oa', 'dd', 'qw', 'fs', 'ma', 'dy']}},
}}


def enabled_hudongs() -> dict:
    """{{code: showStatus}}；文件缺失或类型不对都退化为 {{}}"""
    try:
        d = json.load(open(HUDONG_FILE, encoding='utf-8'))
    except Exception:
        return {{}}
    if isinstance(d, dict):
        return d
    # 容错：若被写成 list（例如误用同一路径存 code 清单），视为「全部开启」
    if isinstance(d, list):
        return {{str(c): '1' for c in d}}
    return {{}}


def set_hudong(code: str, show: bool) -> dict:
    d = enabled_hudongs()
    d[code] = '1' if show else '0'
    os.makedirs(os.path.dirname(HUDONG_FILE), exist_ok=True)
    json.dump(d, open(HUDONG_FILE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return d


def _apply_site_prefs(config: dict) -> dict:
    """后台「设置」页保存的背景/皮肤等覆盖到 setting（见 site_prefs.py）。"""
    if not isinstance(config, dict):
        return config
    try:
        import site_prefs
    except Exception:
        return config
    st = config.get('setting')
    if isinstance(st, dict):
        config['setting'] = site_prefs.merge(st)
    sg = config.get('signin')
    if isinstance(sg, dict):
        config['signin'] = site_prefs.merge_signin(sg)
    return config


def apply_hudongs(config: dict) -> dict:
    """把开关应用到 activityHudongList：不存在则注入，存在则改 showStatus"""
    config = _apply_site_prefs(config)
    toggles = enabled_hudongs()
    if not toggles or not isinstance(config, dict):
        return config
    lst = config.get('activityHudongList')
    if lst is None:
        return config
    act_id = (config.get('activity') or {{}}).get('id')
    by_code = {{h.get('hudongCode'): h for h in lst}}
    for code, show in toggles.items():
        if code in by_code:
            by_code[code]['showStatus'] = show
            if show == '1':
                by_code[code]['status'] = '1'
        elif show == '1':
            tpl = json.loads(json.dumps(_HUDONG_TEMPLATE))
            tpl['activityId'] = act_id
            tpl['hudongCode'] = code
            tpl['name'] = code
            tpl['hudong']['code'] = code
            tpl['hudong']['name'] = code
            lst.append(tpl)
    return config


# ---------------- 配置片段（供 WS 的 setting.get / signin.get 回包） ----------------

CONFIG_SRC = os.path.join(os.path.dirname(DB), 'decrypted',
                          'm__customer__activity__setup__current.json')
_config_cache = None


def config() -> dict:
    global _config_cache
    if _config_cache is None:
        try:
            obj = json.load(open(CONFIG_SRC, encoding='utf-8'))
            _config_cache = obj.get('data', obj) if isinstance(obj, dict) else {{}}
        except Exception:
            _config_cache = {{}}
    return _config_cache


def setting() -> dict:
    # 大屏设置改由 HTTP /m/setup 提供（线上转录实测：握手不推 setting.get），
    # 所以这里也必须合并后台设置页保存的覆盖，否则首页背景改不动。
    st = config().get('setting') or {{}}
    try:
        import site_prefs
        return site_prefs.merge(st)
    except Exception:
        return st


def signin_conf() -> dict:
    # 签到设置页保存的完整配置，以及设置页皮肤联动的签到背景，都以本地覆盖为准。
    st = config().get('signin') or {{}}
    try:
        import site_prefs
        st = site_prefs.merge_signin(st)
        base = site_prefs.load()
        for k in ('signinBg', 'signinBgType'):
            if base.get(k):
                st[k] = base[k]
        return st
    except Exception:
        return st
'''


def gen_ws(root: str) -> str:
    from .site import BY_NAME
    ws_path = BY_NAME['screen'].ws_path
    return f'''{HEADER}
"""大屏实时通道。

线协议（从原站 JS 逆向）：
  · 明文心跳：客户端每 35s 发 "heart"，服务端回 "heart"
  · 其余帧：crypto.encrypt_text(JSON)
  · 服务端 -> 客户端: {{"router": "<分类.动作>", "result": {{"status":"ok","message":"","data":<payload>}}}}
  · 客户端 -> 服务端: {{"router": "<分类.动作>", ...}}
"""
import json
import threading
import time

from sxhd import crypto
import state

WS_PATH = {ws_path!r}

# 已连接的大屏
_screens = set()
_lock = threading.Lock()
ACTIVITY_ID = 129015


def _wrap(router, data, status='ok', message=''):
    result = {{'status': status, 'message': message}}
    # 无数据不带 data 键（线上原样 {{status:ok,message:""}}）；data:null 会击穿
    # 页面默认参数 `onRecord(e = [])`（默认值只对 undefined 生效）
    if data is not None:
        result['data'] = data
    return json.dumps({{'router': router, 'result': result}},
                      ensure_ascii=False)


def broadcast(router, data):
    """推给所有已连接大屏"""
    msg = crypto.encrypt_text(_wrap(router, data))
    with _lock:
        targets = list(_screens)
    for ws in targets:
        try:
            ws.send(msg)
        except Exception:
            with _lock:
                _screens.discard(ws)


def _handle(ws, router, payload):
    """处理客户端上行消息，返回要回给它的 router/data（None 表示不回）

    注意 router 前缀必须是 messageHandler 里存在的分类
    （guest/listdraw/seatdraw/photodraw/wish/message/copyright），
    否则大屏 `messageHandler[c].handle(...)` 会 undefined 崩溃。
    签到归在 guest 分类下，即 guest.signin.*
    """
    # ★ 抽奖族（winning.*）委托给 ws_extra（独立模块，重新生成本文件也不会丢）。
    #   它返回 'unhandled' 时继续往下走本文件的原逻辑。
    try:
        import ws_extra
        r_out, d_out = ws_extra.handle(ws, router, payload)
        if r_out != 'unhandled':
            return r_out, d_out
    except Exception:
        pass

    short = router[6:] if router.startswith('guest.') else router
    if short in ('signin.get', 'signin.list'):
        return 'guest.signin.list', state.guest_list(ACTIVITY_ID)
    if short == 'signin.create':
        g = state.signin(ACTIVITY_ID, payload or {{}})
        # ★ 大屏两处消费都要**数组**（output/screen/js/index 实读）：guest store
        #   handle('signin.create') → add(e) 里 `t.forEach`；
        #   onFrameSigninCreateMessage(r) 同样 `t.forEach`。发单个对象 → 每次签到
        #   大屏都抛 `t.forEach is not a function`（2026-12-10 GAMES-E2E 实测）。
        broadcast('guest.signin.create', [g])
        return 'guest.signin.create', g
    if short == 'signin.update':
        gid = (payload or {{}}).get('id') or (payload or {{}}).get('guestId')
        g = state.update_signin(int(gid), payload or {{}}) if gid else {{}}
        broadcast('guest.signin.update', g)
        return 'guest.signin.update', g
    if short == 'signin.delete':
        gid = (payload or {{}}).get('id') or (payload or {{}}).get('guestId')
        if gid and state.delete_signin(int(gid)):
            broadcast('guest.signin.delete', {{'id': int(gid)}})
        return None, None
    if short == 'setting.get':
        return 'setting.get', state.setting()
    if short == 'signin.get':
        return 'signin.get', state.signin_conf()
    if short == 'barrage.get':
        return 'barrage.get', []
    return None, None


def handler(ws):
    with _lock:
        _screens.add(ws)
    # ★ 把大屏集合与默认轮次交给 ws_extra（抽奖族）。持有同一 set 对象，广播才有效。
    # ★ 首推序列统一由 ws_extra.push_handshake 负责（逐条对齐线上 18 帧，
    #   2026-12-11 线上 screen 转录实测）：guest×2 → message.pa/grab_packet/
    #   reward → normal×2 → virtual → listdraw/photodraw/seatdraw 各×2 → wish。
    #   不再推 setting.get/signin.get/frame.ticketdraw.ticket.list（线上不推）。
    try:
        import ws_extra
        ws_extra.register_screens(_screens)
        ws_extra.seed_default_round()
        ws_extra.push_handshake(state.guest_list(ACTIVITY_ID))
    except Exception:
        pass
    try:
        # ★ 抽奖轮次**不需要**在这里主动推 —— 大屏自己会发 `frame.rain.list`
        #   （见 ws_extra 的 handle），服务端回它即可。之前我推 `turn` 是错的：
        #   `turn` 不在 messageHandler 的 7 个分类里，会让大屏 `undefined.handle` 崩。
        while True:
            msg = ws.wait()
            if msg is None:
                break
            if msg == 'heart':
                ws.send('heart')
                continue
            try:
                data = json.loads(crypto.decrypt_text(msg))
            except Exception:
                continue
            router = data.get('router', '')
            if not router:
                continue
            payload = data.get('data') or data.get('payload') or {{}}
            try:
                r_out, d_out = _handle(ws, router, payload)
            except Exception as e:
                r_out, d_out = router, None
                ws.send(crypto.encrypt_text(_wrap(router, None, 'failure', str(e))))
                continue
            if r_out and not router.startswith('guest.signin.'):
                ws.send(crypto.encrypt_text(_wrap(r_out, d_out)))
    finally:
        with _lock:
            _screens.discard(ws)
'''


def gen_app(root: str) -> str:
    mounts = '\n'.join(
        f"    # {a.label}: /{a.name}/ -> {a.local_dir}\n"
        f"    app.register_blueprint(_static_bp({a.name!r}, {a.local_dir!r}))"
        for a in APPS)
    # 客户设计器：不进 APPS（它不是自动采集的五端，output/customer 是手工采集的
    # designer 快照），但后台 6 个「设计…」按钮都开 /customer/designer.html#/<页>，
    # 必须可路由。★ 2026-12-06：手改产物 server/app.py 会被 recreate 覆盖（C2 每次
    # 重生成），只有落在生成器里才稳定——曾因忘记这点 designer 404 重现。
    designer_mount = (
        "    # 客户设计器: /customer/designer.html -> output/customer/designer.html\n"
        "    # （后台「设计…」按钮拼 //host/customer/designer.html#/welcome；\n"
        "    #   资源在 output/customer/cdn-static/，由 serve_shim 发送时改回站内路径）\n"
        "    app.register_blueprint(_static_bp('customer', 'output/customer'))")
    return f'''{HEADER}import os
from flask import Flask, Blueprint, jsonify, request, send_from_directory
import routes
import state

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _static_bp(name, local_dir):
    """把 output/<app>/ 挂到 /<app>/"""
    bp = Blueprint(name, __name__, url_prefix='/' + name)

    @bp.get('/')
    @bp.get('/index.html')
    def index():
        return send_from_directory(os.path.join(ROOT, local_dir), 'index.html')

    @bp.get('/<path:sub>')
    def asset(sub):
        return send_from_directory(os.path.join(ROOT, local_dir), sub)

    return bp


def create_app():
    app = Flask(__name__)

    @app.errorhandler(Exception)
    def _unhandled(err):
        """统一未捕获异常出口：JSON 信封（可解释降级），traceback 只进日志。

        ★ I2 故障注入判据要求：写锁占用 / 只读盘等故障时，客户端收到可读
          message，而不是 Flask 默认的 500 HTML 裸栈。HTTPException（404 等）
          保持原样，不改变既有语义。
        """
        from werkzeug.exceptions import HTTPException
        if isinstance(err, HTTPException):
            return err
        import traceback as _tb
        _tb.print_exc()
        return jsonify({{'status': 'error', 'code': 500,
                        'message': f'{{type(err).__name__}}: {{str(err)[:200]}}'}}), 500

    state.init()
    routes.register(app)
{mounts}
{designer_mount}
    # 补充接口（routes.py 里没有、但真实前端会调的）——独立模块，重新生成不会丢
    try:
        import extra_routes
        extra_routes.register(app)
    except Exception as _e:                          # pragma: no cover
        print(f'  ! extra_routes 挂载失败: {{_e}}')
    # 证据档案（opt-in）：EVIDENCE=1 时把每个请求/响应归档到 output/evidence/。
    # ★ 原来 evidence.py 只有「读」的调用方（UI），**没有任何写入口** -> 档案永远是空的。
    if os.environ.get('EVIDENCE') == '1':
        try:
            from sxhd.factory import evidence as _ev

            @app.after_request
            def _ev_hook(resp):                      # pragma: no cover
                try:
                    _ev.save_request_log('server',
                                         request.path.strip('/').replace('/', '_') or 'root',
                                         request, resp)
                except Exception:
                    pass
                return resp
            print('  [evidence] 已开启请求归档 -> output/evidence/')
        except Exception as _e:                      # pragma: no cover
            print(f'  ! evidence 挂载失败: {{_e}}')
    return app


app = create_app()
'''


def gen_run(root: str) -> str:
    return f'''{HEADER}import os
import sys
import eventlet
eventlet.monkey_patch()
import eventlet.wsgi
from eventlet.websocket import WebSocketWSGI

_SRV = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_SRV)
for _p in (_SRV, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app import app as flask_app
import ws

HOST = os.environ.get('HOST', '127.0.0.1')
DEFAULT_PORT = 18437
# 端口只认专属变量 SESSIONHD_PORT。通用 PORT 会被宿主/agent 运行时（Hermes 爱马仕、
# IDE、容器、别的项目脚本）随手注入，一旦生效就把服务带偏（C03 的根因）。
# 历史上通用 PORT 就是这么被宿主注入把服务带偏的（C03 的根因）。这里显式忽略并告警。
if os.environ.get('SESSIONHD_PORT'):
    PORT = int(os.environ['SESSIONHD_PORT'])
else:
    PORT = DEFAULT_PORT
    _stray = (os.environ.get('PORT') or '').strip()
    if _stray.isdigit() and int(_stray) != DEFAULT_PORT:
        print(f'[warn] 忽略宿主注入的 PORT={{_stray}}，固定用 {{DEFAULT_PORT}}'
              f'（要改端口请设 SESSIONHD_PORT）', flush=True)
ws_app = WebSocketWSGI(ws.handler)


def dispatch(environ, start_response):
    if environ.get('PATH_INFO', '').startswith('/ws/'):
        # ★ 嘉宾端抽奖通道 /ws/winning 的线协议与大屏完全不同，交给独立 handler
        #   （ws_winning 是补充模块，与这里的 try/import 钩子一起保证重新生成不丢）
        try:
            import ws_winning
            _app = ws_winning.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        # ★ 客户端支付结果通道 /ws/customer/recharge/notify（QrcodePay 订阅）：
        #   没有它，「立即购买」的支付弹框永远等不到 status=ok，活动发布不落库。
        try:
            import ws_pay
            _app = ws_pay.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        # ★ 嘉宾端趣味游戏/计分通道 /ws/game /ws/answer /ws/sing /ws/stage
        #   /ws/eliminate /ws/ranking：没有它，趣味游戏 + 积分赛/排行榜嘉宾参与不了，
        #   结束没有成绩（与 ws_winning/ws_pay 同一 try/import 钩子形态，重生成不丢）。
        try:
            import ws_game
            _app = ws_game.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        # ★ 单例玩法嘉宾通道 /ws/box /ws/pachinko（盲盒/幸运100%/弹珠机）。
        try:
            import ws_box
            _app = ws_box.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        return ws_app(environ, start_response)
    return flask_app(environ, start_response)


if __name__ == '__main__':
    # ★ 端口预检（I2 故障注入判据）：eventlet.listen 默认 SO_REUSEADDR，macOS 允许
    #   两个进程同时监听同一端口 → 双实例各持 SQLite 连接与模块级缓存，判据可能
    #   读错进程（port_guard 记录过的事故形态）。用 connect 探测（有监听必连上），
    #   不用 bind 探测 —— 后者会被上一实例留下的 TIME_WAIT 误伤（实测：无任何
    #   监听进程时普通 bind 仍报 EADDRINUSE，反而把正常启动挡死）。
    import socket as _socket
    _probe = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    _probe.settimeout(0.5)
    try:
        _probe.connect((HOST, PORT))
        _busy = True
    except OSError:
        _busy = False
    finally:
        _probe.close()
    if _busy:
        print(f'[fatal] 端口 {{PORT}} 已有监听（connect 探测成功）；拒绝双实例并存', flush=True)
        sys.exit(3)
    print(f'SessionHD 复刻服务: http://{{HOST}}:{{PORT}}')
    print(f'  后台 /admin/   手机端 /client/   大屏端 /screen/')
    print(f'  WS   ws://{{HOST}}:{{PORT}}{{ws.WS_PATH}}')
    # ★ 访问日志（I9 判据）：默认关（与原站行为一致）；SESSIONHD_ACCESS_LOG=1
    #   时由 eventlet 输出「每请求一行」访问日志，供判据断言可解析。
    _access_mode = (os.environ.get('SESSIONHD_ACCESS_LOG') or '').strip().lower()
    _access = _access_mode in ('1', 'true', 'yes')
    eventlet.wsgi.server(eventlet.listen((HOST, PORT)), dispatch,
                         log_output=(sys.stderr if _access else False))
'''


def recreate(root: str, app: Optional[str] = None) -> List[str]:
    srv = os.path.join(root, 'server')
    os.makedirs(srv, exist_ok=True)
    analysis = _load_analysis(root)

    written = []
    files = {
        'routes.py': gen_routes(root, analysis),
        'state.py': gen_state(root),
        'ws.py': gen_ws(root),
        'app.py': gen_app(root),
        'run.py': gen_run(root),
    }
    for name, content in files.items():
        p = os.path.join(srv, name)
        open(p, 'w', encoding='utf-8').write(content)
        written.append(p)
        print(f'  ✓ server/{name}')

    # 让 server 能找到 sxhd 包
    init = os.path.join(srv, '__init__.py')
    if not os.path.exists(init):
        open(init, 'w').write('')
    # 把项目根加入 sys.path 的 .pth（供 server 内 import sxhd）
    pth = os.path.join(srv, 'sxhd.pth')
    open(pth, 'w').write(root + '\n')

    n_apis = sum(len(r.get('apis', [])) for r in analysis.values())
    print(f'\n生成完毕：{len(written)} 个文件，接口桩约 {n_apis} 条（去重后见 routes.py）')
    print(f'启动: python3 server/run.py')
    return written
