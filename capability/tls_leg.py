#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tls_leg.py — HTTPS/WSS 自签证书腿（矩阵 I5 · PURPOSE 第三层「公网形态」）。

能力 / 判据 / 反例
-------------------
能力：不改造生成物（run.py 保持原样），用**TLS 终止代理**把临时根真服务
      暴露成 https + wss —— 这是任何反代（Caddy/Nginx/云 LB）的等价形态，
      证明「上了 TLS 之后五端与 WS 全部照常」。
判据（TLS 4 项，任一失败退 1；起服/证书不可用退 2）：
  T1 https 五端 200（/ /admin/ /client/ /clientapp/ /webapps/ /screen/）；
  T2 wss 全链路：TLS 内 WS 握手 101 → 触发一次密文签到 → 收到
     guest.signin.create 帧（证明 WS 不是只「连上」而是真在传业务帧）；
  T3 明文拒连：对同一端口发明文 HTTP → 必须失败（无 TLS 握手就不通，
     证明 T1/T2 真的走了加密，不是明文直通）；
  T4 TLS 证据：协商版本 ∈ {TLSv1.2, TLSv1.3} 且密码套件非空。
反例（selftest 构造）：代理退回明文直通 → T3 红 · 签到不触发 WS 帧 → T2 红 ·
  TLS1.1 → T4 红（逐项可复现）。
诚实边界：自签证书 ≠ 真域名证书链；真公网还需 ① 域名解析 ② CA 签发
  ③ 反代 X-Forwarded-Proto（本腿只证「TLS 层不破坏业务」，真域名=人工门）。

用法：
    python3 capability/tls_leg.py            # 矩阵 I5
    python3 capability/tls_leg.py --selftest # 判据自证（5 反例必红）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402

ENDS = ("/", "/admin/", "/client/", "/clientapp/", "/webapps/", "/screen/")


def judge_obs(obs: dict):
    s = []
    ok = obs["codes"] == [200] * len(ENDS) and len(obs["codes"]) == len(ENDS)
    s.append(("T1 https 五端 200", ok, str(dict(zip(ENDS, obs["codes"])))))
    s.append(("T2 wss 业务帧", bool(obs["wss_frame"]), obs["wss_detail"]))
    s.append(("T3 明文拒连", bool(obs["plain_rejected"]), obs["plain_detail"]))
    s.append(("T4 TLS 版本/套件", bool(obs["tls_ok"]), obs["tls_detail"]))
    return s


# ---------------------------------------------------------------------------
# 自签证书 + TLS 终止代理（TCP 直通，不解析 HTTP）
# ---------------------------------------------------------------------------

def _make_cert(dirpath):
    crt = os.path.join(dirpath, "tls.crt")
    key = os.path.join(dirpath, "tls.key")
    base = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", key, "-out", crt, "-days", "2",
            "-subj", "/CN=127.0.0.1"]
    r = subprocess.run(base + ["-addext", "subjectAltName=IP:127.0.0.1"],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:                      # LibreSSL 老版本无 -addext
        r = subprocess.run(base, capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not (os.path.exists(crt) and os.path.exists(key)):
        return None, None
    return crt, key


class TlsProxy(threading.Thread):
    """TLS 终止 + TCP 直通（https 与 wss 都按字节原样转发）。"""

    def __init__(self, listen_port: int, upstream_port: int, crt: str, key: str):
        super().__init__(daemon=True)
        self.listen_port = listen_port
        self.upstream = ("127.0.0.1", upstream_port)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(crt, key)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", listen_port))
        self.sock.listen(64)
        self._stop = False
        self.plain_rejected = None            # T3 的观测：第一个明文连接的结果

    def run(self):
        self.sock.settimeout(0.5)
        while not self._stop:
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        try:
            tls = self.ctx.wrap_socket(conn, server_side=True)
        except Exception:
            # 明文连接到这里终止 —— 供 T3 观测
            if self.plain_rejected is None:
                self.plain_rejected = True
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            up = socket.create_connection(self.upstream, timeout=10)
        except Exception:
            tls.close()
            return

        def pump(a, b):
            try:
                while True:
                    data = a.recv(65536)
                    if not data:
                        break
                    b.sendall(data)
            except Exception:
                pass
            finally:
                for s in (a, b):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except Exception:
                        pass

        threading.Thread(target=pump, args=(tls, up), daemon=True).start()
        pump(up, tls)

    def shutdown(self):
        self._stop = True
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------

def _https_get(port, path, timeout=10):
    ctx = ssl._create_unverified_context()
    import urllib.request
    try:
        with urllib.request.urlopen("https://127.0.0.1:%d%s" % (port, path),
                                    timeout=timeout, context=ctx) as r:
            r.read()
            return r.status
    except Exception as e:
        code = getattr(e, "code", None)
        return code


def run_drill() -> int:
    print("== TLS（I5 · 自签证书 + TLS 终止代理 + wss 业务帧）")
    tmp, _kind = rk.clone_root()
    up_port = rk.free_port()
    tls_port = rk.free_port()
    proc = None
    proxy = None
    try:
        crt, key = _make_cert(tmp)
        if not crt:
            print(" 证书生成失败（openssl 不可用）")
            return 2
        proc, log_path = rk.spawn(tmp, up_port)
        if not rk.wait_http("http://127.0.0.1:%d" % up_port, timeout=60):
            print(" 起服失败（%s）" % log_path)
            return 2
        proxy = TlsProxy(tls_port, up_port, crt, key)
        proxy.start()
        time.sleep(0.3)

        # ---- T1 五端 ----
        codes = [_https_get(tls_port, p) for p in ENDS]

        # ---- T2 wss 业务帧 ----
        wss_detail = ""
        try:
            import websocket
            codec = rk.load_codec(tmp)
            ws = websocket.create_connection(
                "wss://127.0.0.1:%d%s" % (tls_port, rk.WS_PATH),
                timeout=10, sslopt={"cert_reqs": ssl.CERT_NONE})
            # wss 连上后（经明文 upstream）触发一次签到 → 屏幕通道广播
            rk.signin("http://127.0.0.1:%d" % up_port, codec, "tls-probe")
            frame = None
            t0 = time.time()
            while time.time() - t0 < 10:
                ws.settimeout(2.0)
                try:
                    raw = ws.recv()
                except Exception:
                    continue
                try:
                    msg = json.loads(codec.decrypt_text(str(raw))) \
                        if not str(raw).startswith("{") else json.loads(raw)
                except Exception:
                    msg = None
                if isinstance(msg, dict) and msg.get("router") == "guest.signin.create":
                    frame = msg
                    break
            ws.close()
            wss_ok = frame is not None
            wss_detail = ("收到 guest.signin.create" if wss_ok
                          else "wss 连上但 10s 内无业务帧")
        except Exception as e:
            wss_ok = False
            wss_detail = "wss 失败 %s: %s" % (type(e).__name__, str(e)[:100])

        # ---- T3 明文拒连 ----
        plain_detail = ""
        try:
            s = socket.create_connection(("127.0.0.1", tls_port), timeout=5)
            s.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
            s.settimeout(5)
            data = s.recv(64)
            s.close()
            plain_rejected = not data.startswith(b"HTTP/")
            plain_detail = ("收到非 HTTP 响应（握手被拒）" if plain_rejected
                            else "明文居然拿到 HTTP 响应：%r" % data[:40])
        except Exception as e:
            plain_rejected = True
            plain_detail = "明文连接被断开（%s）" % type(e).__name__

        # ---- T4 TLS 证据 ----
        tls_detail = ""
        try:
            ctx = ssl._create_unverified_context()
            s = socket.create_connection(("127.0.0.1", tls_port), timeout=5)
            tls = ctx.wrap_socket(s, server_hostname="127.0.0.1")
            ver, cipher = tls.version(), tls.cipher()
            tls.close()
            tls_ok = ver in ("TLSv1.2", "TLSv1.3") and bool(cipher)
            tls_detail = "%s · %s" % (ver, cipher[0] if cipher else "无套件")
        except Exception as e:
            tls_ok = False
            tls_detail = "取版本失败 %s" % type(e).__name__

        obs = {"codes": codes, "wss_frame": wss_ok, "wss_detail": wss_detail,
               "plain_rejected": plain_rejected, "plain_detail": plain_detail,
               "tls_ok": tls_ok, "tls_detail": tls_detail}
        results = judge_obs(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nTLS：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    finally:
        if proxy is not None:
            proxy.shutdown()
        rk.stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def selftest() -> int:
    good = {"codes": [200] * len(ENDS), "wss_frame": True,
            "wss_detail": "收到 guest.signin.create", "plain_rejected": True,
            "plain_detail": "明文连接被断开", "tls_ok": True,
            "tls_detail": "TLSv1.3 · TLS_AES_256_GCM_SHA384"}
    cases = [
        ("正例全绿", dict(good), True),
        ("T1 一端 502", dict(good, codes=[200, 200, 200, 200, 200, 502]),
         False),
        ("T2 无业务帧", dict(good, wss_frame=False), False),
        ("T3 明文直通", dict(good, plain_rejected=False), False),
        ("T4 TLS1.1", dict(good, tls_ok=False), False),
    ]
    bad = 0
    for name, obs, want in cases:
        green = all(ok for _n, ok, _d in judge_obs(obs))
        if green != want:
            bad += 1
            print(" ✗ selftest[%s] 期望 %s 实得 %s" % (name, want, green))
        else:
            print(" ✓ selftest[%s]" % name)
    print("SELFTEST：%d/%d" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    return selftest() if a.selftest else run_drill()


if __name__ == "__main__":
    sys.exit(main())
