"""ws_pay.py — 客户端支付结果通道 `/ws/customer/recharge/notify`。

为什么需要它
------------
后台「发布活动」页点「立即购买」时，只要活动配置了互动项（`rechargeDetailList`
非空），前端就不直接调 `POST m/customer/activities/publish`，而是走支付：

    POST m/customer/pay/order   -> 取 orderNo
    POST m/customer/pay         -> 取 payBody（二维码内容）
    WS   ws/customer/recharge/notify -> 收到 {"status":"ok"} 才 success -> 导航

（契约实读 `output/admin/assets/QrcodePay-BTr7cltA.js`：
 `D("ws/customer/recharge/notify",{onmessage(e){let{status:t}=JSON.parse(e);
  t==="ok"&&(…E(),I("success")…)}})`）

本地没有这条 WS 时，弹框永远停在「支付宝扫码支付」，发布不落库 ——
用户看到的就是「勾了 15 天却保存不了」。

线协议
------
· 上行心跳：明文 `heart`（客户端每 30s 发一次，原样回 `heart`）
· 下行：客户端 WebSocket 封装先 `decryptText` 再交给 onmessage，
  所以必须发 **crypto.encrypt_text(JSON)**（与 ws.py 同一约定）。
· 业务帧：`{"status":"ok","message":"支付成功"}` —— 只有 status=ok 触发成功。

本地没有真实支付渠道：`POST m/customer/pay/order` 已经把活动 upsert 进
`data/activities.json`，这里只补「支付成功」这一步，让弹框自动关闭并触发
onSuccess 导航 —— 用户可见结果与线上扫码支付成功一致。
"""
import json
import threading
import time

from eventlet.websocket import WebSocketWSGI

from sxhd import crypto

WS_PATH = '/ws/customer/recharge/notify'

# 已连接的客户端（后台发布页的支付弹框）
_CONNS = set()
_LOCK = threading.Lock()
# 尚未被任何连接消费的支付成功事件：[(ts, payload)]
# 用于「先支付成功、WS 后连上」的补偿；超过 _PENDING_TTL 秒丢弃，
# 避免上一次残留让下一次开弹框秒成功（那会是假绿）。
_PENDING = []
_PENDING_TTL = 120


def notify_ok(message='支付成功'):
    """登记一次支付成功：有在线连接立刻推，否则留给下一个连上的客户端。"""
    payload = {'status': 'ok', 'message': message}
    with _LOCK:
        targets = list(_CONNS)
        if not targets:
            now = time.time()
            _PENDING[:] = [(t, p) for (t, p) in _PENDING
                           if now - t < _PENDING_TTL]
            _PENDING.append((now, payload))
            return
    _send_all(targets, payload)


def _send_all(targets, payload):
    frame = crypto.encrypt_text(json.dumps(payload, ensure_ascii=False))
    for ws in targets:
        try:
            ws.send(frame)
        except Exception:
            with _LOCK:
                _CONNS.discard(ws)


def _serve(ws):
    with _LOCK:
        _CONNS.add(ws)
        now = time.time()
        fresh = [p for (t, p) in _PENDING if now - t < _PENDING_TTL]
        _PENDING[:] = []
    try:
        if fresh:
            _send_all([ws], fresh[-1])
        while True:
            msg = ws.wait()
            if msg is None:
                break
            if msg == 'heart':
                ws.send('heart')
            # 客户端上行只有心跳，其余无需处理
    finally:
        with _LOCK:
            _CONNS.discard(ws)


def app_if_owns(environ):
    """run.py 分流用：命中本通道返回 WSGI app，否则 None。"""
    path = (environ.get('PATH_INFO') or '').rstrip('/')
    if path != WS_PATH:
        return None
    return WebSocketWSGI(_serve)
