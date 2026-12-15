#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""capability/admin_probe.py —— admin 端「密文 HTTP」的唯一实现（E4 试点 3）

收编来源（2026-12-02）：同一段 get/send 曾以三份近似副本存在
  · scripts/config_lottery.py   get(_raw 100)/send(method=keyword)   + show
  · scripts/config_hudong.py    get(_raw 120)/send(固定 POST)
  · scripts/activate_lottery.py get(无兜底)/send(method 第一参, 返回 160 字符串)
三份差异只在「失败兜底形状」与「日志截断长度」，业务语义相同：
  Admin 的写接口要求 body = encryptText(JSON)，Content-Type: application/json；
  应答可能是 明文 JSON / 一段 JSON 字符串包着的密文 / 裸密文。

成员
----
BASE       admin 源。默认线上 www.sessionhd.com；`SESSIONHD_ADMIN_BASE`
           可指到本地（http://127.0.0.1:18437），为本地运营铺路。
parse(raw) 宽容解析：明文 JSON → 若是 str 再解一层密文；失败再试「整段当密文」；
           最后 {'_raw': raw[:120]}。截断只影响日志，不影响业务。
get(path)  cli.raw + parse；HTTPError → {'_http': code}（不抛）。
send(path, body=None, method='POST')  写接口；应答按**旧 send 策略**解析
           （json→str→decrypt→{'_raw'}，不把裸密文当可解——三份旧实现都是这样），
           这样 send_text 才能与 activate_lottery 的历史输出逐字一致。
send_text(...)  send + 压成 160 字符单行（activate_lottery 历史输出格式，逐字保留）。

判据（可证伪）
--------------
`python3 scripts/verify_all.py --only E4` 的试点 3 段会跑「两态判据」：
  · parse 对 5 组构造输入与三份旧实现逐组同输出；
  · 3 个消费点的 get/send 与新模块同一对象（is 比较）；
  · py_compile 三脚本 + 本模块。
反例：往任一消费点里再写一份本地 get/send，来源断言即红。

边界
----
本模块**不负责**本地复刻服务端；打 127.0.0.1 需要本地 admin 会话 cookie
（data/admin.cookies.txt），且本地路由是另一套（见 server/extra_routes.py）。
"""
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sxhd.config import BY_NAME, UA  # noqa: E402
from sxhd.http import Client  # noqa: E402
from sxhd import crypto  # noqa: E402

BASE = os.environ.get('SESSIONHD_ADMIN_BASE') or BY_NAME['admin'].origin
cli = Client(BASE, cookie_file=os.path.join(ROOT, 'data', 'admin.cookies.txt'))
opener = cli.opener  # 带 cookie 的 opener

# admin_guard 口令：服务端设了 SESSIONHD_ADMIN_TOKEN 时，管理面**读写**都要带
# 口令（GUARDED_READ_PREFIXES 含 /m/activity/lottery/*，写接口是非 GET /m/*
# 全部要）；本模块统一从同名环境变量取并注入请求头，消费脚本不用自己拼。
# 未设时为空（loopback 放行的旧行为）。
TOKEN = (os.environ.get('SESSIONHD_ADMIN_TOKEN') or '').strip()
AUTH_HEADERS = {'X-Admin-Token': TOKEN} if TOKEN else {}


def parse(raw):
    """明文 JSON / JSON 字符串包密文 / 裸密文 → 对象；全失败 → {'_raw': ...}。"""
    raw = (raw or '').strip()
    try:
        o = json.loads(raw)
        if isinstance(o, str):
            o = json.loads(crypto.decrypt_text(o))
        return o
    except Exception:
        try:
            return json.loads(crypto.decrypt_text(raw))
        except Exception:
            return {'_raw': raw[:120]}


def get(path):
    try:
        raw = cli.raw(path, headers=dict(AUTH_HEADERS) or None).strip()
    except urllib.error.HTTPError as e:
        return {'_http': e.code}
    return parse(raw)


def _parse_reply(raw):
    """写接口应答的旧策略：json.loads → 若是 str 再解一层密文；失败 → {'_raw'}。

    与 parse() 的差别：**不**尝试「整段当密文」。三份旧 send 都是这个策略，
    改它会改变 send_text 的输出（历史格式逐字保留）。
    """
    raw = (raw or '').strip()
    try:
        o = json.loads(raw)
        if isinstance(o, str):
            o = json.loads(crypto.decrypt_text(o))
        return o
    except Exception:
        return {'_raw': raw[:120]}


def send(path, body=None, method='POST'):
    """按后台约定：请求体是 encryptText(JSON)，Content-Type: application/json。"""
    data = None
    hdr = {'User-Agent': UA, 'Referer': BASE + '/customer/index.html'}
    hdr.update(AUTH_HEADERS)
    if body is not None:
        data = crypto.encrypt_text(json.dumps(body, ensure_ascii=False)).encode()
        hdr['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE + path, data=data, headers=hdr, method=method)
    try:
        with opener.open(req, timeout=30) as r:
            raw = r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
    return _parse_reply(raw)


def send_text(path, body=None, method='POST'):
    """send 的历史输出格式：成功 = JSON 单行前 160 字符；失败 = 原始响应前 160 字符。"""
    r = send(path, body, method)
    if isinstance(r, dict) and set(r) == {'_raw'}:
        return r['_raw'][:160]
    return json.dumps(r, ensure_ascii=False)[:160]
