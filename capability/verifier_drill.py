#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verifier_drill.py — 核销授权演练（矩阵 G2 · PURPOSE §3 核销闸门）。

能力 / 判据 / 反例
------------------
能力：data/verifier_auth.json（''未申请/'0'审核中/'1'已授权）是核销员
      授权唯一真值；/verifier/* 六端点在临时根真服务上的行为：
      · 未授权 verify/do 逐字原站 {"status":"error","message":"权限不足"}；
      · become 落 '0'，重复申请逐字「请勿重复申请」；
      · 授权后 verify/do 走 issue_grant 真落库（winning_record.status='1'
        + lottery_grants.json 流水 channel='verifier'）；
      · verify/record 回单信息、record/list 回流水数组；
      · self 自助通道不需授权：未知单逐字「奖品不存在」，有单真落库。
判据（VERIFIER 4 项，任一失败即退 1；起服失败退 2）
  V1 未授权闸门：data.status=='' 且 user.userid 非空；verify/do 逐字权限
     不足；库零变化（status 仍 '0'、无流水）。
  V2 申请流转：become 后授权表 status='0'、data 端点同步 '0'；再次
     become 逐字「请勿重复申请」。
  V3 授权落库：授权表置 '1' 后 verify/do 成功 → 库 status='1'、
     verifyTime 非空、流水 channel='verifier'；record 回该单、list 数组含它。
  V4 自助通道：self 对第二单真落库（channel='self'）；未知单逐字奖品不存在。
反例（selftest 构造，任一项不翻红即判据失效）：
  · 未授权也落库 → V1 红；· data 三层包装（e.user 缺失）→ V1 红；
  · become 不落盘 → V2 红；· 重复申请不逐字 → V2 红；
  · 授权后不落库 → V3 红；· self 未知单不逐字 → V4 红。

响应口径 = **模拟 clientapp axios 拦截器**（解外层信封 → status=='ok'
取 data）+ **模拟前端请求加密**（POST body 为 encryptText(JSON) 再被
JSON 引号包一层 —— 线上抓包形态，见 AGENTS 坑 4）。
复用 `capability/deploy_smoke.py` 的临时根工具集；复用 live_drill 的
`_unwrap` 解包器（已覆盖 /auth 的引号包装与裸密文两种响应形态）。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deploy_smoke as ds                    # noqa: E402
from live_drill import _unwrap               # noqa: E402

PY = sys.executable

# ---- 原站逐字（data/decrypted/verifier__*.json，【实测】）----
MSG_DENIED = {'status': 'error', 'message': '权限不足'}
MSG_NOT_FOUND = {'status': 'fail', 'message': '奖品不存在'}
MSG_REPEAT = {'status': 'fail', 'message': '请勿重复申请'}


# ---------------------------------------------------------------------------
# 判据（纯函数，drill 与 selftest 共用）
# ---------------------------------------------------------------------------

def judge(obs: dict):
    """观测值 → 四项判据 [(名字, ok, 证据行)]。"""
    out = []
    ud = obs.get('unauth_data') or {}
    u_user = (ud.get('user') or {}) if isinstance(ud, dict) else {}
    v1 = (isinstance(ud, dict) and ud.get('status') == ''
          and bool(u_user.get('userid'))
          and obs.get('unauth_do') == MSG_DENIED
          and obs.get('unauth_db_status') == '0'
          and not obs.get('unauth_grant'))
    out.append(("V1 未授权闸门（data 三态空 · do 逐字权限不足 · 库零变化）", v1,
                "status=%r user=%r do=%s db=%s"
                % (ud.get('status') if isinstance(ud, dict) else None,
                   bool(u_user.get('userid')),
                   json.dumps(obs.get('unauth_do'), ensure_ascii=False)[:52],
                   obs.get('unauth_db_status'))))

    ad = obs.get('after_become_data') or {}
    v2 = (obs.get('become_file_status') == '0'
          and isinstance(ad, dict) and ad.get('status') == '0'
          and obs.get('become_again') == MSG_REPEAT)
    out.append(("V2 申请流转（become 落 '0' · 重复申请逐字请勿重复申请）", v2,
                "file=%r data=%r again=%s"
                % (obs.get('become_file_status'),
                   ad.get('status') if isinstance(ad, dict) else None,
                   json.dumps(obs.get('become_again'), ensure_ascii=False)[:52])))

    au = obs.get('auth_data') or {}
    g = obs.get('auth_grant') or {}
    v3 = (isinstance(au, dict) and au.get('status') == '1'
          and (obs.get('auth_do') or {}).get('status') == 'ok'
          and obs.get('auth_db_status') == '1'
          and bool(obs.get('auth_db_verify_time'))
          and g.get('channel') == 'verifier'
          and (obs.get('auth_record') or {}).get('tradeNo') == obs.get('t1')
          and isinstance(obs.get('auth_list'), list)
          and any(isinstance(r, dict) and r.get('tradeNo') == obs.get('t1')
                  for r in (obs.get('auth_list') or [])))
    out.append(("V3 授权落库（do 成功 · 库 status=1 · 流水 channel=verifier）", v3,
                "auth=%r do=%r db=%s grant=%r"
                % (au.get('status') if isinstance(au, dict) else None,
                   (obs.get('auth_do') or {}).get('status'),
                   obs.get('auth_db_status'), g.get('channel'))))

    sg = obs.get('self_grant') or {}
    v4 = ((obs.get('self_do') or {}).get('status') == 'ok'
          and obs.get('self_db_status') == '1'
          and sg.get('channel') == 'self'
          and obs.get('self_unknown') == MSG_NOT_FOUND
          and obs.get('self_foreign') == MSG_NOT_FOUND
          and obs.get('self_foreign_db') == '0')
    out.append(("V4 自助通道（本人 self 真落库 · 他人/未知单逐字奖品不存在）", v4,
                "foreign=%r/%s self=%r db=%s grant=%r unknown=%s"
                % ((obs.get('self_foreign') or {}).get('message'),
                   obs.get('self_foreign_db'),
                   (obs.get('self_do') or {}).get('status'),
                   obs.get('self_db_status'), sg.get('channel'),
                   json.dumps(obs.get('self_unknown'), ensure_ascii=False)[:52])))
    return out


def selftest() -> int:
    """构造观测值喂 judge：正例全绿、六条反例精准翻红。"""
    print("== VERIFIER SELFTEST（judge 反例自证）")
    good = {
        't1': 'T-1',
        'unauth_data': {'user': {'userid': 'u1'}, 'status': ''},
        'unauth_do': dict(MSG_DENIED), 'unauth_db_status': '0',
        'unauth_grant': None,
        'become_file_status': '0',
        'after_become_data': {'user': {'userid': 'u1'}, 'status': '0'},
        'become_again': dict(MSG_REPEAT),
        'auth_data': {'user': {'userid': 'u1'}, 'status': '1'},
        'auth_do': {'status': 'ok', 'message': '操作成功'},
        'auth_db_status': '1', 'auth_db_verify_time': '2026-12-09 00:00:00',
        'auth_grant': {'tradeNo': 'T-1', 'channel': 'verifier'},
        'auth_record': {'tradeNo': 'T-1'},
        'auth_list': [{'tradeNo': 'T-1', 'channel': 'verifier'}],
        'self_do': {'status': 'ok', 'message': '操作成功'},
        'self_db_status': '1',
        'self_grant': {'tradeNo': 'T-2', 'channel': 'self'},
        'self_unknown': dict(MSG_NOT_FOUND),
        'self_foreign': dict(MSG_NOT_FOUND), 'self_foreign_db': '0',
    }
    cases = [
        ("完美结果（正例）", good, set()),
        ("未授权也落库", dict(good, unauth_db_status='1',
                              unauth_grant={'tradeNo': 'T-1'}), {"V1"}),
        ("/verifier/data 三层包装（e.user 缺失）",
         dict(good, unauth_data={'status': 'ok', 'message': '操作成功',
                                 'data': {'user': {'userid': 'u1'},
                                          'status': ''}}), {"V1"}),
        ("become 不落盘", dict(good, become_file_status=''), {"V2"}),
        ("重复申请不逐字", dict(good, become_again={'status': 'ok'}), {"V2"}),
        ("授权后不落库", dict(good, auth_db_status='0'), {"V3"}),
        ("self 未知单不逐字", dict(good, self_unknown={'status': 'ok'}), {"V4"}),
        ("他人可代自助核销", dict(good, self_foreign={'status': 'ok'},
                                  self_foreign_db='1'), {"V4"}),
    ]
    passed = 0
    for title, obs, must_red in cases:
        judged = judge(obs)
        reds = {name.split()[0] for name, ok, _d in judged if not ok}
        ok = reds == must_red
        print("%s %-36s 红=%s 期望=%s"
              % ("PASS" if ok else "FAIL", title,
                 sorted(reds) or "无", sorted(must_red) or "无"))
        passed += 1 if ok else 0
    print("\nSELFTEST：%d/%d 项通过" % (passed, len(cases)))
    return 0 if passed == len(cases) else 1


# ---------------------------------------------------------------------------
# 演练本体（临时根真服务）
# ---------------------------------------------------------------------------

def _start(tmp, port):
    env = {k: v for k, v in os.environ.items()
           if k not in ('PYTHONPATH', 'VIRTUAL_ENV')}
    env.update(HOST='127.0.0.1', SESSIONHD_PORT=str(port),
               PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
    logf = open(os.path.join(tmp, 'verifier.log'), 'ab')
    proc = subprocess.Popen([PY, '-u', 'server/run.py'], cwd=tmp, env=env,
                            stdout=logf, stderr=subprocess.STDOUT)
    logf.close()
    return proc


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _post(base, path, payload=None, codec=None, cookie=None):
    """模拟前端 POST：body = encryptText(JSON) 再被 JSON 引号包一层（坑 4）。"""
    if payload is not None and codec is not None:
        body = json.dumps(codec.encrypt_text(json.dumps(payload))).encode()
    elif payload is not None:
        body = json.dumps(payload).encode()
    else:
        body = b''
    headers = {'Content-Type': 'application/json'}
    if cookie:
        headers['Cookie'] = cookie
    req = urllib.request.Request(
        base + path, data=body, method='POST', headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception:
        return None, b''


def _db_path(tmp):
    return os.path.join(tmp, 'data', 'state.db')


def _seed_records(tmp, trade_nos):
    """起服后向临时库种中奖单（服务已建表；失败重试等 schema）。"""
    db = _db_path(tmp)
    ok = False
    for _ in range(20):
        try:
            c = sqlite3.connect(db)
            for tn in trade_nos:
                c.execute(
                    "INSERT INTO winning_record(roundId,category,identify,guestId,"
                    "nickname,avatar,prizeId,prizeName,prizeType,prizeImage,tradeNo,"
                    "status,amount,whiteList,rosterId,content,createTime,verifyTime)"
                    " VALUES(0,'listdraw','probe',0,'访客','',1,'一等奖','other',"
                    "'',?,'0',0,'0',0,'一等奖 测试','2026-12-09 00:00:00','')",
                    (tn,))
            c.commit()
            c.close()
            ok = True
            break
        except sqlite3.OperationalError:
            time.sleep(0.5)
    return ok


def _db_row(tmp, trade_no):
    try:
        c = sqlite3.connect(_db_path(tmp))
        c.row_factory = sqlite3.Row
        row = c.execute("SELECT status,verifyTime FROM winning_record"
                        " WHERE tradeNo=?", (trade_no,)).fetchone()
        c.close()
        return dict(row) if row else None
    except Exception:
        return None


def _grants(tmp):
    try:
        with open(os.path.join(tmp, 'data', 'lottery_grants.json'),
                  encoding='utf-8') as f:
            rows = json.load(f)
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def _grant_of(tmp, trade_no):
    for g in _grants(tmp):
        if isinstance(g, dict) and g.get('tradeNo') == trade_no:
            return g
    return None


def _auth_file(tmp):
    return os.path.join(tmp, 'data', 'verifier_auth.json')


def _read_auth(tmp):
    try:
        with open(_auth_file(tmp), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_auth(tmp, obj):
    with open(_auth_file(tmp), 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def run_drill() -> int:
    print("== VERIFIER（核销授权演练 · 临时根真服务）")
    print("   仓库根: %s" % ROOT)
    tmp, kind = ds._clone_root()
    port = ds._free_port()
    base = "http://127.0.0.1:%d" % port
    obs = {}
    proc = _start(tmp, port)
    try:
        if not ds._wait_http(base, '/m/setup', 60):
            print("FAIL 起服失败")
            return 2
        codec = ds._codec(os.path.join(tmp, 'sxhd', 'crypto.py'))
        t1 = 'verifier-' + uuid.uuid4().hex[:12]
        t2 = 'self-' + uuid.uuid4().hex[:12]
        obs.update(t1=t1, t2=t2)
        if not _seed_records(tmp, [t1, t2]):
            print("FAIL 临时库种单失败（winning_record 表未创建）")
            return 2

        def get(path):
            _s, body = ds._get(base, path)
            return _unwrap(codec, body)

        # ---- V1 未授权 ----
        obs['unauth_data'] = get('/verifier/data')
        _s, body = _post(base, '/verifier/verify/do', {'tradeNo': t1}, codec)
        obs['unauth_do'] = _unwrap(codec, body)
        row = _db_row(tmp, t1) or {}
        obs['unauth_db_status'] = row.get('status')
        obs['unauth_grant'] = _grant_of(tmp, t1)

        # ---- V2 申请流转 ----
        _post(base, '/verifier/become', None, codec)
        obs['become_file_status'] = (_read_auth(tmp).get('status'))
        obs['after_become_data'] = get('/verifier/data')
        _s, body = _post(base, '/verifier/become', None, codec)
        obs['become_again'] = _unwrap(codec, body)

        # ---- V3 授权落库（模拟后台审核通过：直接置授权表）----
        auth = _read_auth(tmp)
        auth['status'] = '1'
        _write_auth(tmp, auth)
        obs['auth_data'] = get('/verifier/data')
        _s, body = _post(base, '/verifier/verify/do', {'tradeNo': t1}, codec)
        obs['auth_do'] = _unwrap(codec, body)
        row = _db_row(tmp, t1) or {}
        obs['auth_db_status'] = row.get('status')
        obs['auth_db_verify_time'] = row.get('verifyTime')
        obs['auth_grant'] = _grant_of(tmp, t1)
        obs['auth_record'] = get('/verifier/verify/record?tradeNo=' + t1)
        obs['auth_list'] = get('/verifier/record/list')

        # ---- V4 自助通道（只有中奖本人可自助核销：cookie identify 须与单据一致）----
        _s, body = _post(base, '/verifier/verify/self', {'tradeNo': t2}, codec,
                         cookie='sessionhd_identify=someone-else')
        obs['self_foreign'] = _unwrap(codec, body)
        obs['self_foreign_db'] = (_db_row(tmp, t2) or {}).get('status')
        _s, body = _post(base, '/verifier/verify/self', {'tradeNo': t2}, codec,
                         cookie='sessionhd_identify=probe')
        obs['self_do'] = _unwrap(codec, body)
        row = _db_row(tmp, t2) or {}
        obs['self_db_status'] = row.get('status')
        obs['self_grant'] = _grant_of(tmp, t2)
        _s, body = _post(base, '/verifier/verify/self',
                         {'tradeNo': 'no-such-' + uuid.uuid4().hex[:8]}, codec)
        obs['self_unknown'] = _unwrap(codec, body)
    finally:
        _stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    results = judge(obs)
    passed = 0
    for name, ok, detail in results:
        print("%s %s —— %s" % ("PASS" if ok else "FAIL", name, detail))
        passed += 1 if ok else 0
    print("\nVERIFIER：%d/%d 项通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    rc = selftest()
    if rc != 0:
        print("judge 反例自证失败 —— 演练数值不可信")
    sys.exit(max(rc, run_drill()))
