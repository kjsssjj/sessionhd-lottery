"""嘉宾端 WS 会话 —— 一次性 token + 自动重连 + 重连后自动重新入池（唯一实现）。

能力 / 判据 / 反例
------------------
能力：以嘉宾身份连线上抽奖 WS（`wss://client.sessionhd.com/ws/winning`），
      发送加密帧（`{router,data}` 双重 stringify）；连接断开时自动重连，
      且**每次重连换新 token**（原站 token 一次性，旧 token 重连必 400），
      重连成功后自动重发 `winning.join.enter` + `join` 重新入池。
判据：`connect()` 返回真后 `send('heart')` 成功；人为 kill 连接后 2s，
      观察新 token 被请求（`GET /weixin/token` 再出现一次）且 `join`
      被重发；中奖帧 `winning.record` 能继续收到。
反例：用旧 token 重连 —— 握手 400 Bad Request；或重连后不重新入池 ——
      WS 在、但后续轮次收不到（池成员是按连接算的）。

来源：从 `scripts/e2e_winning.py` 迁出（2026-12-06，E4 能力沉淀）。
历史：同一 WS 能力在 scripts/ 曾有 4 份实现（probe_ws 的裸连接、
e2e_signin_ws 的手写 socket 协议、e2e_play_family 的直连、本类的重连版）；
本模块收编的是「嘉宾会话」这一层（重连/换 token/入池），探测层
（probe_ws）与本地帧断言层（lottery_harness.WS）职责不同、不合并。
"""
import json
import ssl
import threading
import time

import websocket  # websocket-client

from .client_probe import call, fresh_guest
from sxhd import crypto

WS_HOST = 'wss://client.sessionhd.com'


class GuestWS:
    """带自动重连的嘉宾 WS。

    两个硬事实：
      1. **token 是一次性的** —— 连过一次就失效，重连前必须重新 `GET /weixin/token`，
         否则握手直接 400 Bad Request（这是之前所有「连接莫名被断」的真因）。
      2. 原站网络抖动极频繁（SSL UNEXPECTED_EOF / Connection to remote host was lost），
         断了要能自愈，否则整条流程被一次抖动废掉。
    """

    def __init__(self, code, on_msg, guest=None):
        self.code = code
        self.on_msg = on_msg
        self.guest = guest          # 重连后要重新入池（池成员是按连接算的）
        self.ws = None
        self.alive = True
        self.token = None
        self._rejoin = False        # 首次连接由 main 显式 join，之后重连才自动 入池
        self._lock = threading.Lock()

    def _do_rejoin(self):
        try:
            self.send('winning.join.enter')
            time.sleep(0.5)
            self.send('join', {'_identity': self.guest})
        except Exception:
            pass

    @staticmethod
    def _fetch_token(tries=5):
        for attempt in range(tries):
            try:
                _c, tok = call('GET', '/weixin/token')
            except Exception:
                tok = None
            if isinstance(tok, dict):
                d = tok.get('data')
                t = d if isinstance(d, str) else (d or {}).get('token') if isinstance(d, dict) else None
                if t:
                    return t
            print(f"  · token 第 {attempt+1} 次为空，重试…")
            time.sleep(3)
        return None

    def _make(self):
        def _open(w):
            print("  ✓ WS 已连接")
            try:
                w.send('heart')
            except Exception:
                pass
            # 重连后自动重新入池
            if self.guest and self._rejoin:
                threading.Timer(1.0, self._do_rejoin).start()

        def _close(w, a, b):
            if self.alive:
                print(f"  · WS 断开({a})，2s 后重连（会换新 token）…")
                threading.Timer(2.0, self._reconnect).start()

        return websocket.WebSocketApp(
            f'{WS_HOST}/ws/winning?hudongCode={self.code}&token={self.token}',
            on_open=_open,
            on_message=lambda w, m: self.on_msg(w, m),
            on_error=lambda w, e: print(f"  ! {e}"),
            on_close=_close)

    def _reconnect(self):
        if not self.alive:
            return
        with self._lock:
            self.token = self._fetch_token()      # ★ 每次重连都换新 token
            if not self.token:
                return
            self.ws = self._make()
            threading.Thread(target=self.ws.run_forever,
                             kwargs={'sslopt': {'cert_reqs': ssl.CERT_NONE}},
                             daemon=True).start()

    def connect(self, tries=5):
        for attempt in range(tries):
            self._reconnect()
            for _ in range(24):
                time.sleep(0.5)
                if self.ws and self.ws.sock and self.ws.sock.connected:
                    return True
            print(f"  · 第 {attempt+1} 次未连上，重试…")
        return False

    def send(self, router, data=None):
        """发 {router,data}；双重 stringify（原站行为）。断了自动等重连。"""
        payload = json.dumps({'router': router, 'data': data or {}}, ensure_ascii=False)
        enc = crypto.encrypt_text(json.dumps(payload))
        for _ in range(25):
            try:
                self.ws.send(enc)
                print(f"  → {router}")
                return True
            except Exception:
                time.sleep(1)
        print(f"  ! {router} 发送失败（连接不可用）")
        return False

    def close(self):
        self.alive = False
        try:
            self.ws.close()
        except Exception:
            pass


def guest_ws(code, seconds, on_msg):
    """新嘉宾 + 带重连的 WS。返回 (guest, GuestWS|None)。"""
    g = fresh_guest()
    sock = GuestWS(code, on_msg, guest=g)
    if not sock.connect():
        return g, None
    return g, sock
