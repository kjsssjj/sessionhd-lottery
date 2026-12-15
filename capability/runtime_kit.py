# -*- coding: utf-8 -*-
"""runtime_kit.py — I 面演练公共底座（一条实现，多处复用）。

能力 / 判据 / 反例
-------------------
能力：把「临时根起真服务 + 密文写 + WS 订阅 + RSS 采样」收成一处实现，
      供 I1 soak / I2 fault / I5 tls / I9 accesslog / I10 retention 复用
      （E4 口径：同类需求不再各写各的）。
判据：本模块被 ≥3 个 I 面 drill 导入（grep 计数可证）；每个函数都被
      at least 一个 drill 实际调用（E5 口径：模块有调用方）。
反例：若某 drill 绕过本模块自写 clone/spawn → 同一缺陷要在 N 处修 N 遍；
      2026-12-09 前 deploy_smoke/jssdk_drill/verify_capacity 就各自重复过
      起服五步（clone/free_port/env/Popen/wait），已有一次「PORT 注入」
      只修了其中一处的历史。

依赖：deploy_smoke 的 _clone_root/_free_port/_wait_http（F1 的同一底座），
      websocket-client（已装）、系统 3.11（调用方 PY）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import deploy_smoke as ds                      # noqa: E402

PY = sys.executable
SIGNIN_PATH = "/weixin/guest/signin/do"
WS_PATH = "/ws/screen/communication"


# ---------------------------------------------------------------------------
# 临时根 + 真服务
# ---------------------------------------------------------------------------

def clone_root():
    """硬链接克隆 server/sxhd/output，data/ 留空。返回 (tmp, kind)。"""
    return ds._clone_root()


def free_port() -> int:
    return ds._free_port()


def wait_http(base: str, path: str = "/m/setup", timeout: float = 60) -> bool:
    return ds._wait_http(base, path, timeout)


def spawn(root: str, port: int, extra_env: dict | None = None,
          log_path: str | None = None):
    """在临时根上起真服务（系统 3.11、去 PYTHONPATH/VIRTUAL_ENV）。

    返回 (proc, log_path)。调用方必须 stop(proc) —— 不留孤儿进程
    （port_guard 的教训：孤儿会与下一轮判据抢同一个缓存）。
    """
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    env.update(HOST="127.0.0.1", SESSIONHD_PORT=str(port),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
    if extra_env:
        env.update(extra_env)
    lp = log_path or os.path.join(root, "server-i.log")
    log = open(lp, "wb")
    proc = subprocess.Popen([PY, "-u", "server/run.py"], cwd=root, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    return proc, lp


def stop(proc) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def rss_kb(pid: int):
    """进程 RSS（KB）。macOS `ps -o rss=`；失败返回 None（不伪造数字）。"""
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout
        s = out.strip()
        return int(s.split()[0]) if s else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 状态读取 / 密文写
# ---------------------------------------------------------------------------

def guest_count(db: str):
    """只读数 guest 行；库/表不存在返回 None。"""
    if not os.path.exists(db):
        return None
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            return c.execute("SELECT COUNT(*) FROM guest").fetchone()[0]
        finally:
            c.close()
    except Exception:
        return None


def load_codec(root: str):
    """从临时根加载 sxhd/crypto.py（不 import 原仓库同名包）。"""
    p = os.path.join(root, "sxhd", "crypto.py")
    spec = importlib.util.spec_from_file_location("rk_crypto", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def signin(base: str, codec, name: str, timeout: float = 15.0):
    """密文签到。返回 (status|None, 毫秒)。"""
    body = codec.encrypt_text(json.dumps(
        {"realName": name, "checkedPrivacy": True}))
    req = urllib.request.Request(
        base + SIGNIN_PATH, data=body.encode(), method="POST",
        headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
            return r.status, (time.time() - t0) * 1000.0
    except urllib.error.HTTPError as e:
        try:
            e.read()
        except Exception:
            pass
        return e.code, (time.time() - t0) * 1000.0
    except Exception:
        return None, (time.time() - t0) * 1000.0


def http_get(base: str, path: str, timeout: float = 10.0):
    """GET。返回 (status|None, 字节|空)。"""
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except Exception:
            return e.code, b""
    except Exception:
        return None, b""


# ---------------------------------------------------------------------------
# WS 订阅（websocket-client，已装）
# ---------------------------------------------------------------------------

def ws_connect(port: int, path: str = WS_PATH, timeout: float = 10.0,
               tls: bool = False):
    """建 WS 连接；wss 时 tls=True（自签证书不校验，仅 I5 用）。"""
    import ssl
    import websocket
    url = ("wss://" if tls else "ws://") + "127.0.0.1:%d%s" % (port, path)
    sslopt = {"cert_reqs": ssl.CERT_NONE} if tls else None
    return websocket.create_connection(url, timeout=timeout, sslopt=sslopt)
