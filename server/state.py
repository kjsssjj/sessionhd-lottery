"""本文件由 sxhd.recreate 自动生成，请勿手改。"""
import json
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
        raise RuntimeError(f'sqlite3 不可用: {_ERR}')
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
    d = {
        'id': row['id'], 'guestId': row['id'], 'activityId': row['activityId'],
        'nickname': row['nickname'], 'name': row['name'], 'mobile': row['mobile'],
        'sex': row['sex'], 'area': row['area'], 'avatar': row['avatar'],
        'headimgurl': row['avatar'], 'createTime': row['createTime'], 'status': row['status'],
    }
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
        #   前端签名编辑表单发 form{avatar,originalAvatar,groupCode}，旧实现
        #   只更新昵称/地区，改了头像刷新即回退。COALESCE(NULLIF) 保证
        #   本次没带 avatar 时不清空已有头像。
        c.execute("UPDATE guest SET nickname=COALESCE(?,nickname), name=?, mobile=?, sex=?, area=?,"
                  " avatar=COALESCE(NULLIF(?,''),avatar) WHERE id=?",
                  (payload.get('nickname') or payload.get('realName'), payload.get('name') or payload.get('realName', ''), payload.get('mobile', ''),
                   payload.get('sex', ''), payload.get('area', ''), payload.get('avatar') or '', guest_id))
        c.commit()
        row = c.execute("SELECT * FROM guest WHERE id=?", (guest_id,)).fetchone()
    return _row_to_guest(row) if row else {}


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
_HUDONG_TEMPLATE = {
    'activityId': None, 'hudongCode': '', 'name': '', 'icon': '',
    'status': '1', 'showStatus': '1', 'sort': 5000,
    'hudong': {'categoryCode': 'starter', 'subCategoryCode': 'starter', 'name': '',
               'code': '', 'showSide': 'b', 'sort': 5000, 'icon': '', 'display': '1',
               'chargingMethod': 'free', 'originalPrice': 0.0, 'currentPrice': 0.0,
               'drawable': '0', 'classifiable': '0', 'turnable': '0', 'groupable': '0',
               'shelfStatus': '1', 'joinTypeList': ['pn', 'mp', 'oa', 'dd', 'qw', 'fs', 'ma', 'dy']},
}


def enabled_hudongs() -> dict:
    """{code: showStatus}；文件缺失或类型不对都退化为 {}"""
    try:
        d = json.load(open(HUDONG_FILE, encoding='utf-8'))
    except Exception:
        return {}
    if isinstance(d, dict):
        return d
    # 容错：若被写成 list（例如误用同一路径存 code 清单），视为「全部开启」
    if isinstance(d, list):
        return {str(c): '1' for c in d}
    return {}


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
    act_id = (config.get('activity') or {}).get('id')
    by_code = {h.get('hudongCode'): h for h in lst}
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
            _config_cache = obj.get('data', obj) if isinstance(obj, dict) else {}
        except Exception:
            _config_cache = {}
    return _config_cache


def setting() -> dict:
    # 大屏设置改由 HTTP /m/setup 提供（线上转录实测：握手不推 setting.get），
    # 所以这里也必须合并后台设置页保存的覆盖，否则首页背景改不动。
    st = config().get('setting') or {}
    try:
        import site_prefs
        return site_prefs.merge(st)
    except Exception:
        return st


def signin_conf() -> dict:
    # 签到设置页保存的完整配置，以及设置页皮肤联动的签到背景，都以本地覆盖为准。
    st = config().get('signin') or {}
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
