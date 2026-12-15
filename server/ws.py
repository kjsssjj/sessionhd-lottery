"""本文件由 sxhd.recreate 自动生成，请勿手改。"""

"""大屏实时通道。

线协议（从原站 JS 逆向）：
  · 明文心跳：客户端每 35s 发 "heart"，服务端回 "heart"
  · 其余帧：crypto.encrypt_text(JSON)
  · 服务端 -> 客户端: {"router": "<分类.动作>", "result": {"status":"ok","message":"","data":<payload>}}
  · 客户端 -> 服务端: {"router": "<分类.动作>", ...}
"""
import json
import threading
import time

from sxhd import crypto
import state

WS_PATH = '/ws/screen/communication'

# 已连接的大屏
_screens = set()
_lock = threading.Lock()
ACTIVITY_ID = 129015


def _wrap(router, data, status='ok', message=''):
    result = {'status': status, 'message': message}
    # 无数据不带 data 键（线上原样 {status:ok,message:""}）；data:null 会击穿
    # 页面默认参数 `onRecord(e = [])`（默认值只对 undefined 生效）
    if data is not None:
        result['data'] = data
    return json.dumps({'router': router, 'result': result},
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
        g = state.signin(ACTIVITY_ID, payload or {})
        # ★ 大屏两处消费都要**数组**（output/screen/js/index 实读）：guest store
        #   handle('signin.create') → add(e) 里 `t.forEach`；
        #   onFrameSigninCreateMessage(r) 同样 `t.forEach`。发单个对象 → 每次签到
        #   大屏都抛 `t.forEach is not a function`（2026-12-10 GAMES-E2E 实测）。
        broadcast('guest.signin.create', [g])
        return 'guest.signin.create', g
    if short == 'signin.update':
        gid = (payload or {}).get('id') or (payload or {}).get('guestId')
        g = state.update_signin(int(gid), payload or {}) if gid else {}
        broadcast('guest.signin.update', g)
        return 'guest.signin.update', g
    if short == 'signin.delete':
        gid = (payload or {}).get('id') or (payload or {}).get('guestId')
        if gid and state.delete_signin(int(gid)):
            broadcast('guest.signin.delete', {'id': int(gid)})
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
            payload = data.get('data') or data.get('payload') or {}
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
