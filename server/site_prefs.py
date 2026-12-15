"""site_prefs.py — 后台「设置」页（大屏/签到/聊天室背景、皮肤、背景音乐）的本地持久化。

线上这些值存在服务端活动配置里；本地复刻端原先只把 starter/setting 回成静态快照，
后台改了保存成功、大屏却不变。这里落到 data/site_setting.json，并让
  · GET /m/activity/starter/setting   —— 后台设置页回显
  · GET /m/setup 的 data.setting       —— 大屏首页实际读的位置
都从这份覆盖里取值（合并点在 state.apply_hudongs，三处路由共用）。
"""
import json
import os
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(_ROOT, 'data', 'site_setting.json')
# 签到设置页整表单（动画/展示字段/默认图等）保存的完整配置，
# 由 extra_routes 的 PUT /m/activity/setup/signin 写入。
SIGNIN_FILE = os.path.join(_ROOT, 'data', 'signin_setting.json')

# 只接管设置页能编辑的字段；其余（客户资料、活动 id 等）永远以静态快照为准
KEYS = ('skinCode', 'homeBgType', 'homeBg', 'homeVideo',
        'signinBgType', 'signinBg', 'signinVideo',
        'clientBg', 'clientBanner', 'pageAni', 'bgmList', 'screenQrBorder')

_lock = threading.RLock()
_cache = None


def load() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            try:
                d = json.load(open(FILE, encoding='utf-8'))
                _cache = d if isinstance(d, dict) else {}
            except Exception:
                _cache = {}
        return dict(_cache)


def save(patch: dict) -> dict:
    """只收 KEYS 里的字段，原子写盘；返回保存后的覆盖集。"""
    global _cache
    with _lock:
        cur = load()
        for k, v in (patch or {}).items():
            if k in KEYS:
                cur[k] = v
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        tmp = FILE + '.tmp'
        json.dump(cur, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        os.replace(tmp, FILE)
        _cache = cur
        return dict(cur)


def merge(base: dict) -> dict:
    """把本地覆盖合并进 setting 字典（返回新 dict，不改入参）。"""
    out = dict(base or {})
    out.update(load())
    return out


def load_signin() -> dict:
    """签到设置页保存的完整配置。

    不加缓存：写入方是 extra_routes（不走 save()），直接读文件避免脏读。
    """
    try:
        d = json.load(open(SIGNIN_FILE, encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def merge_signin(base: dict) -> dict:
    """把签到设置页的覆盖合并进 signin 段（返回新 dict，不改入参）。"""
    out = dict(base or {})
    out.update(load_signin())
    return out
