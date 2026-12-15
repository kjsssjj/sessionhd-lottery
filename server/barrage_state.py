"""barrage_state.py — 弹幕消息存储（danmaku 玩法的消息源）。

danmaku 大屏页订阅总线路由 `message.normal.list`（走大屏 index 的
`messageHandler['message'].handle(...)`），嘉宾发弹幕走 WS
`lottery.danmaku.message.create`。原站消息存服务端；本地落在
`data/lottery_danmaku_messages.json`，进程重启不丢，大屏连上后由
ws_extra 的 push_roster_lists 推历史消息。

消息形状（对齐大屏 messageHandler 的消费字段）：
  {id, type:'text', guestId,
   guest:{id, nickname, name, mobile, headimgurl},
   content:{body}, createTime}
"""
import json
import os
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FILE = os.path.join(_ROOT, 'data', 'lottery_danmaku_messages.json')
_lock = threading.RLock()


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _read():
    try:
        with open(_FILE, encoding='utf-8') as f:
            rows = json.load(f)
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    except Exception:
        return []


def _write(rows):
    try:
        os.makedirs(os.path.dirname(_FILE), exist_ok=True)
        tmp = _FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _FILE)
    except Exception:
        pass


def _resolve_guest(guest_id, nickname, avatar, name='', mobile=''):
    """头像统一兜底（avatars）：存量弹幕 snack 头像空 -> 池/首字。"""
    snap = {'guestId': int(guest_id or 0), 'nickname': nickname or '',
            'name': name or nickname or '', 'avatar': avatar or ''}
    try:
        import avatars
        u = avatars.resolve_avatar(snap)
        if u:
            snap['avatar'] = u
    except Exception:
        pass
    return snap


def list_messages(limit=None):
    rows = _read()
    rows.sort(key=lambda r: int(r.get('id') or 0))
    # 读出口兜底：历史消息（或外部写入的存量）guest.headimgurl 可能为空
    for r in rows:
        g = r.get('guest')
        if not isinstance(g, dict):
            continue
        if not (g.get('headimgurl') or ''):
            snap = _resolve_guest(g.get('id') or r.get('guestId'),
                                  g.get('nickname') or '', '',
                                  g.get('name') or '', g.get('mobile') or '')
            g['headimgurl'] = snap.get('avatar') or ''
    if limit:
        try:
            return rows[-int(limit):]
        except Exception:
            pass
    return rows


def add_message(guest_id=0, nickname='', avatar='', body='', mobile='', name=''):
    """新弹幕：id 自增，guest 快照与 guestId 同步落盘。空内容返回 None。"""
    body = str(body or '').strip()
    if not body:
        return None
    with _lock:
        rows = _read()
        mid = max([int(r.get('id') or 0) for r in rows] + [0]) + 1
        snap = _resolve_guest(guest_id, nickname, avatar, name, mobile)
        msg = {
            'id': mid, 'type': 'text', 'guestId': int(guest_id or 0),
            'guest': {'id': snap['guestId'],
                      'nickname': snap['nickname'] or '嘉宾',
                      'name': snap['name'],
                      'mobile': mobile or '',
                      'headimgurl': snap['avatar'] or ''},
            'content': {'body': body},
            'createTime': _now(),
        }
        rows.append(msg)
        _write(rows)
        return msg


def delete_message(mid):
    try:
        mid = int(mid)
    except Exception:
        return False
    with _lock:
        rows = _read()
        keep = [r for r in rows if int(r.get('id') or 0) != mid]
        if len(keep) == len(rows):
            return False
        _write(keep)
        return True


def clear():
    with _lock:
        _write([])


def ids():
    return [m.get('id') for m in list_messages()]
