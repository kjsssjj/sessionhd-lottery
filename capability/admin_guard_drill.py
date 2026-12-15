#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""admin_guard_drill.py — 公网安全闸演练（矩阵 F4）。

能力 / 判据 / 反例
-------------------
能力：管理面口令 `SESSIONHD_ADMIN_TOKEN` 的两态演练 ——
  · 未设置：一切照旧（本地开发/既有 E2E 零回归）；
  · 设置后：后台 UI、写接口与中奖/抽奖管理读取要口令，
    **手机端/大屏/WS 完全不受影响**。
判据（ADMIN-GUARD 4 项，任一失败即退 1；起服失败退 2）
  G1 零回归：无 token 起服 → GET /admin/ 200 · POST /m/activity/other/live 200。
  G2 无凭据 401：设 token 起服 → GET /admin/ 401 且 WWW-Authenticate 含 Basic
     （浏览器会弹原生登录框，用户名任意、口令即 token）· POST /m/* 401。
  G3 带凭据放行且真落盘：X-Admin-Token / Basic / Bearer / Cookie 四种带法
     各 200；POST /m/activity/other/live 后 data/live_setting.json 的
     pullAddress 逐字等于本次注入值（不是「200 空壳」）。
  G4 客户端不受影响：密文 POST /weixin/guest/signin/do（无凭据）200 且
     guest 表增量 == 1。
反例（selftest 构造，任一项不翻红即判据失效）：
  · guard 没挂（管理面全 200）→ G2 必红；
  · 放行但写接口没落盘 → G3 必红；
  · 连客户端签到也挡了（401）→ G4 必红。

复用 `capability/deploy_smoke.py` 的临时根工具集（硬链接克隆 + 空 data/
+ 独立 SESSIONHD_PORT），先后起「无 token / 有 token」两次真服务。
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deploy_smoke as ds                    # noqa: E402

PY = sys.executable
LIVE_PATH = '/m/activity/other/live'


# ---------------------------------------------------------------------------
# 判据（纯函数，drill 与 selftest 共用）
# ---------------------------------------------------------------------------

def judge(obs: dict):
    """观测值 → 四项判据 [(名字, ok, 证据行)]。"""
    out = []
    g1 = obs.get('g1_admin') == 200 and obs.get('g1_write') == 200
    out.append(("G1 零回归（无 token 全放行）", g1,
                "admin=%s write=%s" % (obs.get('g1_admin'), obs.get('g1_write'))))

    g2 = (obs.get('g2_admin') == 401 and obs.get('g2_write') == 401
          and obs.get('g2_sensitive_read') == 401
          and bool(obs.get('www_auth')))
    out.append(("G2 无凭据 401", g2,
                "admin=%s write=%s WWW-Authenticate=%s"
                % (obs.get('g2_admin'), obs.get('g2_write'),
                   'Basic' if obs.get('www_auth') else '缺')))

    g3 = (obs.get('g3_admin_x') == 200 and obs.get('g3_admin_basic') == 200
          and obs.get('g3_admin_bearer') == 200
          and obs.get('g3_admin_cookie') == 200
          and bool(obs.get('g3_persisted')))
    out.append(("G3 带凭据放行且真落盘", g3,
                "X-Token=%s Basic=%s Bearer=%s Cookie=%s 落盘=%s"
                % (obs.get('g3_admin_x'), obs.get('g3_admin_basic'),
                   obs.get('g3_admin_bearer'), obs.get('g3_admin_cookie'),
                   obs.get('g3_persisted'))))

    g4 = obs.get('g4_signin') == 200 and obs.get('g4_db_delta') == 1
    out.append(("G4 客户端不受影响", g4,
                "密文签到=%s 落库增量=%s"
                % (obs.get('g4_signin'), obs.get('g4_db_delta'))))
    return out


def selftest() -> int:
    """构造观测值喂 judge：正例全绿、三条反例精准翻红。"""
    print("== ADMIN-GUARD SELFTEST（judge 反例自证）")
    good = {'g1_admin': 200, 'g1_write': 200,
            'g2_admin': 401, 'g2_write': 401,
            'g2_sensitive_read': 401, 'www_auth': True,
            'g3_admin_x': 200, 'g3_admin_basic': 200,
            'g3_admin_bearer': 200, 'g3_admin_cookie': 200,
            'g3_persisted': True,
            'g4_signin': 200, 'g4_db_delta': 1}
    cases = [
        ("完美结果（正例）", good, set()),
        ("guard 没挂（管理面全 200）",
         dict(good, g2_admin=200, g2_write=200, www_auth=False), {"G2"}),
        ("中奖管理读取未鉴权",
         dict(good, g2_sensitive_read=200), {"G2"}),
        ("放行但写接口没落盘",
         dict(good, g3_persisted=False), {"G3"}),
        ("客户端签到也被挡（401）",
         dict(good, g4_signin=401, g4_db_delta=0), {"G4"}),
    ]
    passed = 0
    for title, obs, must_red in cases:
        judged = judge(obs)
        reds = {name.split()[0] for name, ok, _d in judged if not ok}
        ok = reds == must_red
        print("%s %-30s 红=%s 期望=%s"
              % ("PASS" if ok else "FAIL", title,
                 sorted(reds) or "无", sorted(must_red) or "无"))
        passed += 1 if ok else 0
    print("\nSELFTEST：%d/%d 项通过" % (passed, len(cases)))
    return 0 if passed == len(cases) else 1


# ---------------------------------------------------------------------------
# 演练本体
# ---------------------------------------------------------------------------

def _req(base, path, method='GET', data=None, headers=None, timeout=10):
    """返回 (status, headers_dict, body)；连接失败 status=None。"""
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except Exception as e:
        return None, {}, str(e).encode()


def _post_live(base, headers=None, pull=''):
    body = json.dumps({'platform': 'third_party', 'pullAddress': pull,
                       'status': 'w', 'airtime': ''}).encode()
    h = {'Content-Type': 'application/json'}
    h.update(headers or {})
    return _req(base, LIVE_PATH, method='POST', data=body, headers=h)


def _start(tmp, port, token=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ('PYTHONPATH', 'VIRTUAL_ENV')}
    env.pop('SESSIONHD_ADMIN_TOKEN', None)
    if token:
        env['SESSIONHD_ADMIN_TOKEN'] = token
    env.update(HOST='127.0.0.1', SESSIONHD_PORT=str(port),
               PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
    logf = open(os.path.join(tmp, 'guard.log'), 'ab')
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


def run_drill() -> int:
    print("== ADMIN-GUARD（两态演练 · 临时根真服务）")
    print("   仓库根: %s" % ROOT)
    tmp, kind = ds._clone_root()
    token = 'guard-' + uuid.uuid4().hex[:20]      # 一次性演练口令，不落盘不打印全文
    # 沿用 deploy_smoke 的同一套克隆（副本在临时根内；deploy_smoke.clean_root_smoke
    # 也会调用 _clone_root，但本演练独立起停，互不干扰 —— 后者按需在 verify_all 跑）。
    obs = {}
    try:
        # ---- 态 A：未设 token（零回归）----
        port = ds._free_port()
        proc = _start(tmp, port)
        base = "http://127.0.0.1:%d" % port
        try:
            if not ds._wait_http(base, '/m/setup', 60):
                print("FAIL 态A（无 token）起服失败")
                return 2
            obs['g1_admin'] = _req(base, '/admin/')[0]
            obs['g1_write'] = _post_live(
                base, pull='https://guard.local/g1-%s.m3u8'
                % uuid.uuid4().hex[:6])[0]
        finally:
            _stop(proc)

        # ---- 态 B：token 开启 ----
        port2 = ds._free_port()
        proc2 = _start(tmp, port2, token=token)
        base2 = "http://127.0.0.1:%d" % port2
        try:
            if not ds._wait_http(base2, '/m/setup', 60):
                print("FAIL 态B（有 token）起服失败")
                return 2

            # G2 无凭据
            s, h, _b = _req(base2, '/admin/')
            obs['g2_admin'] = s
            # header 名大小写随 WSGI/HTTPMessage 实现而变（Werkzeug 可能回
            # 'Www-Authenticate'），按小写归一化再查。
            hdrs = {k.lower(): v for k, v in h.items()}
            obs['www_auth'] = 'basic' in (hdrs.get('www-authenticate') or '').lower()
            obs['g2_write'] = _post_live(base2)[0]
            obs['g2_sensitive_read'] = _req(
                base2, '/m/activity/guest/winning/records')[0]

            # G3 四种带法 + 真落盘
            basic = base64.b64encode(('admin:' + token).encode()).decode()
            obs['g3_admin_x'] = _req(
                base2, '/admin/', headers={'X-Admin-Token': token})[0]
            obs['g3_admin_basic'] = _req(
                base2, '/admin/', headers={'Authorization': 'Basic ' + basic})[0]
            obs['g3_admin_bearer'] = _req(
                base2, '/admin/', headers={'Authorization': 'Bearer ' + token})[0]
            obs['g3_admin_cookie'] = _req(
                base2, '/admin/', headers={'Cookie': 'admin_token=' + token})[0]
            # 注：live_toggle 的 valid_pull 只收 http(s)/webrtc/rtmp 完整 URL；
            # 裸标记会被拒（200 但 warning 外壳、不写盘）—— 注入值必须合规。
            marker = 'https://guard.local/live/%s.m3u8' % uuid.uuid4().hex[:8]
            s3, _h3, _b3 = _post_live(base2, headers={'X-Admin-Token': token},
                                      pull=marker)
            saved = {}
            try:
                with open(os.path.join(tmp, 'data', 'live_setting.json'),
                          encoding='utf-8') as f:
                    saved = json.load(f)
            except Exception:
                pass
            obs['g3_persisted'] = (s3 == 200
                                   and isinstance(saved, dict)
                                   and saved.get('pullAddress') == marker)

            # G4 客户端密文签到（无凭据）
            db = os.path.join(tmp, 'data', 'state.db')
            before = ds._guest_count(db)
            obs['g4_signin'] = ds._signin(
                base2, os.path.join(tmp, 'sxhd', 'crypto.py'),
                'guard-signin-%d' % int(time.time() * 1000 % 10 ** 9))
            after = ds._guest_count(db)
            obs['g4_db_delta'] = ((after - before)
                                  if (after is not None and before is not None)
                                  else None)
        finally:
            _stop(proc2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    results = judge(obs)
    passed = 0
    for name, ok, detail in results:
        print("%s %s —— %s" % ("PASS" if ok else "FAIL", name, detail))
        passed += 1 if ok else 0
    print("\nADMIN-GUARD：%d/%d 项通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    rc = selftest()
    if rc != 0:
        print("judge 反例自证失败 —— 演练数值不可信")
    sys.exit(max(rc, run_drill()))
