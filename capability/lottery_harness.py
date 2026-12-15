#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lottery_harness.py — 抽奖 e2e 回归的公共底座。

断言 / 密文 HTTP / WS 等帧 / 独立服务拉起，从
scripts/e2e_lottery.py 与 scripts/e2e_lottery_family.py 的逐行重复段抽出
（2026-12-02，E4「能力沉淀」试点）。

判据（抽取自证）：两脚本改 import 后真跑，退出码仍为 0。

★ 唯一的语义修正：spawn_server 原先传通用 PORT，被 server/run.py 显式忽略
  （C03：宿主会随手注入 PORT），服务实际起在 18437、脚本却等 5099/5199，
  必超时 —— 基线实测两脚本修前 EXIT=1。这里统一改传专属变量 SESSIONHD_PORT。
"""
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time

import httpx
import websocket

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sxhd import crypto  # noqa: E402


# ---------------------------------------------------------------- 断言 / 输出

def ok(msg):
    print('  \u2713 %s' % msg, flush=True)


def check(cond, msg, extra=''):
    if cond:
        ok(msg)
        return
    raise AssertionError(msg + ((' | %s' % (extra,)) if extra else ''))


# ---------------------------------------------------------------- HTTP

class Api:
    """后台 HTTP：/m/* 响应是密文（首字符 = 位移），这里统一解密成 dict。"""

    def __init__(self, base, headers=None):
        self.base = base.rstrip('/')
        self.s = httpx.Client()
        self.headers = dict(headers or {})

    def call(self, method, path, **kw):
        kw.setdefault('timeout', 10)
        headers = dict(self.headers)
        headers.update(kw.pop('headers', {}) or {})
        if headers:
            kw['headers'] = headers
        r = self.s.request(method, self.base + path, **kw)
        r.raise_for_status()
        body = (r.text or '').strip()
        obj = None
        try:
            obj = json.loads(body)
        except Exception:
            obj = None
        # serve_shim 把裸密文包成 JSON 字符串（"cipher"）：剥壳后再解密
        if isinstance(obj, str):
            try:
                obj = json.loads(crypto.decrypt_text(obj))
            except Exception:
                obj = None
        if obj is None:
            obj = json.loads(crypto.decrypt_text(body))
        return obj

    def data(self, method, path, **kw):
        obj = self.call(method, path, **kw)
        check(obj.get('status') == 'ok',
              '%s %s 返回 ok' % (method, path),
              '%s %s' % (obj.get('status'), obj.get('message')))
        return obj.get('data')


# ---------------------------------------------------------------- WS

class WS:
    """读线程入队 + 按 router 等帧。got() 用于「可选帧」（不中奖就不该收到）。"""

    def __init__(self, url, name):
        self.name = name
        self.ws = websocket.create_connection(url, timeout=10,
                                              http_proxy_host=None)
        self.q = queue.Queue()
        self.alive = True
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        while self.alive:
            try:
                m = self.ws.recv()
            except Exception:
                break
            if m in (None, ''):
                continue
            if isinstance(m, bytes):
                m = m.decode('utf-8', 'ignore')
            self.q.put(m)

    def send(self, router, data=None):
        frame = {'router': router, 'data': {} if data is None else data}
        self.ws.send(crypto.encrypt_text(json.dumps(frame, ensure_ascii=False)))

    def _read_one(self, timeout):
        try:
            m = self.q.get(timeout=timeout)
        except queue.Empty:
            return None
        if m == 'heart':
            return 'heart'
        try:
            return json.loads(crypto.decrypt_text(m))
        except Exception:
            return {'raw': str(m)[:80]}

    def expect(self, router, pred=None, timeout=10, note=''):
        seen = []
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                break
            frame = self._read_one(left)
            if frame is None:
                break
            if frame == 'heart':
                continue
            seen.append(frame.get('router') or frame.get('raw'))
            if (frame.get('router') == router
                    and (pred is None or pred(frame))):
                return frame
        raise AssertionError('%s 等不到 %s%s；收到过: %s'
                             % (self.name, router, note, seen[-12:]))

    def got(self, router, pred=None, timeout=2.0):
        """可选帧：超时返回 None 而不抛异常。"""
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                return None
            frame = self._read_one(left)
            if frame is None:
                return None
            if frame == 'heart':
                continue
            if (frame.get('router') == router
                    and (pred is None or pred(frame))):
                return frame

    def close(self):
        self.alive = False
        try:
            self.ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 独立服务拉起

def wait_http(base, timeout):
    end = time.time() + timeout
    while time.time() < end:
        try:
            httpx.get(base + '/', timeout=1)
            return True
        except Exception:
            time.sleep(0.15)
    return False


def pick_port(start):
    for p in range(start, start + 12):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', p)) != 0:
                return p
    raise SystemExit('端口 %d-%d 都被占用' % (start, start + 11))


def spawn_server(port, db_path, log_path, admin_token=None):
    """起独立服务（专属端口变量 + 临时状态库）；返回 (proc, log)。"""
    app_db_path = db_path + '.app'
    files_dir = db_path + '.files'
    if any(os.path.exists(path) for path in (db_path, app_db_path, files_dir, log_path)):
        raise FileExistsError('refusing to overwrite existing lottery test data')
    env = dict(os.environ)
    for key in ('PYTHONPATH', 'VIRTUAL_ENV'):
        env.pop(key, None)
    # ★ 只认 SESSIONHD_PORT：run.py 显式忽略通用 PORT（宿主会随手注入，C03）
    env.update({'HOST': '127.0.0.1', 'SESSIONHD_PORT': str(port),
                'SESSIONHD_STATE_DB': db_path,
                'SESSIONHD_APP_DB': app_db_path,
                'SESSIONHD_TEST_DATA_DIR': files_dir})
    if admin_token is not None:
        env['SESSIONHD_ADMIN_TOKEN'] = admin_token
    log = open(log_path, 'x')
    bootstrap = (
        "import os,runpy,sys,eventlet,pathlib;"
        "eventlet.monkey_patch();"
        "root=os.getcwd();"
        "sys.path[:0]=[root+'/server',root];"
        "import state;state.DB=os.environ['SESSIONHD_APP_DB'];"
        "import lottery_state;"
        "lottery_state.DB=os.environ['SESSIONHD_STATE_DB'];"
        "lottery_state._DATA_DIR=os.environ['SESSIONHD_TEST_DATA_DIR'];"
        "import barrage_state;"
        "barrage_state._FILE=os.path.join(os.environ['SESSIONHD_TEST_DATA_DIR'],"
        "'lottery_danmaku_messages.json');"
        "import stage;"
        "stage._DATA=pathlib.Path(os.environ['SESSIONHD_TEST_DATA_DIR']);"
        "stage._ASSETS=stage._DATA/'stage-assets';"
        "stage._CONFIG=stage._DATA/'stage_config.json';"
        "runpy.run_path(root+'/server/run.py',run_name='__main__')"
    )
    proc = subprocess.Popen(
        [sys.executable, '-u', '-c', bootstrap],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    return proc, log


def tail_log(log_path, n=40):
    try:
        with open(log_path, encoding='utf-8', errors='ignore') as f:
            lines = f.read().splitlines()
        return '\n'.join(lines[-n:])
    except Exception:
        return '(无日志)'
