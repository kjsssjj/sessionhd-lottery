#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_drill.py — 直播推流开关演练（矩阵 G1 · PURPOSE §3 直播闸门）。

能力 / 判据 / 反例
------------------
能力：后台保存的 data/live_setting.json 是直播开关唯一真值 ——
  · setup.live（/auth/passed/setup 等三处）：pullAddress 非空 = true；
  · GET /weixin/guest/signin/live：on 态回推流地址；off 态逐字原站
    {"status":"warning","message":"直播未开启"}（decrypted 实抓）。
判据（LIVE 3 项，任一失败即退 1；起服失败退 2）
  L1 未配置：setup.live==false 且 live 端点响应（拦截器口径）逐字等于原站。
  L2 配置后：POST 保存 pullAddress 后 setup.live==true 且 live 端点回
     同一地址（同一进程即时生效，无需重启）。
  L3 清空：POST 空 pullAddress 后回到 L1 状态（开关可逆）。
反例（selftest 构造，任一项不翻红即判据失效）：
  · off 态也带出推流地址 → L1 必红；· setup.live 包装没挂 → L2 必红；
  · live 端点仍是罐头桩 → L2 必红；· 清空不即时生效 → L3 必红。

响应口径 = **模拟 clientapp axios 拦截器**（响应解密 → status=='ok' 取
data），与前端真实读取方式一致；判据断言的就是前端拿到的对象。
复用 `capability/deploy_smoke.py` 的临时根工具集（硬链接克隆 + 空 data/）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deploy_smoke as ds                    # noqa: E402

PY = sys.executable
SETUP_PATH = '/auth/passed/setup'
LIVE_PATH = '/weixin/guest/signin/live'
SAVE_PATH = '/m/activity/other/live'
# 原站 off 态逐字（data/decrypted/weixin__guest__signin__live.json，【实测】）
OFF = {'status': 'warning', 'message': '直播未开启'}


# ---------------------------------------------------------------------------
# 判据（纯函数，drill 与 selftest 共用）
# ---------------------------------------------------------------------------

def judge(obs: dict):
    """观测值 → 三项判据 [(名字, ok, 证据行)]。"""
    out = []
    l1 = obs.get('off_setup_live') is False and obs.get('off_live') == OFF
    out.append(("L1 未配置直播（setup.live=false · live 逐字「直播未开启」）",
                l1, "setup.live=%s live=%s"
                % (obs.get('off_setup_live'),
                   json.dumps(obs.get('off_live'), ensure_ascii=False)[:60])))

    l2 = (obs.get('on_setup_live') is True
          and bool(obs.get('marker'))
          and obs.get('on_pull') == obs.get('marker'))
    out.append(("L2 配置后开启（setup.live=true · live 回推流地址）", l2,
                "setup.live=%s pullAddress=%s"
                % (obs.get('on_setup_live'), obs.get('on_pull'))))

    l3 = obs.get('off2_setup_live') is False and obs.get('off2_live') == OFF
    out.append(("L3 清空即关（同一进程即时生效）", l3,
                "setup.live=%s live=%s"
                % (obs.get('off2_setup_live'),
                   json.dumps(obs.get('off2_live'), ensure_ascii=False)[:60])))
    return out


def selftest() -> int:
    """构造观测值喂 judge：正例全绿、四条反例精准翻红。"""
    print("== LIVE-TOGGLE SELFTEST（judge 反例自证）")
    good = {'off_setup_live': False, 'off_live': dict(OFF),
            'on_setup_live': True, 'on_pull': 'LIVE-x', 'marker': 'LIVE-x',
            'off2_setup_live': False, 'off2_live': dict(OFF)}
    cases = [
        ("完美结果（正例）", good, set()),
        ("off 态也带出推流地址",
         dict(good, off_live={'pullAddress': 'x'}), {"L1"}),
        ("setup.live 包装没挂（恒 false）",
         dict(good, on_setup_live=False), {"L2"}),
        ("live 端点仍是罐头桩（on 无地址）",
         dict(good, on_pull=None), {"L2"}),
        ("清空不即时生效（off2 仍 on）",
         dict(good, off2_live={'pullAddress': 'x'}), {"L3"}),
    ]
    passed = 0
    for title, obs, must_red in cases:
        judged = judge(obs)
        reds = {name.split()[0] for name, ok, _d in judged if not ok}
        ok = reds == must_red
        print("%s %-32s 红=%s 期望=%s"
              % ("PASS" if ok else "FAIL", title,
                 sorted(reds) or "无", sorted(must_red) or "无"))
        passed += 1 if ok else 0
    print("\nSELFTEST：%d/%d 项通过" % (passed, len(cases)))
    return 0 if passed == len(cases) else 1


# ---------------------------------------------------------------------------
# 演练本体
# ---------------------------------------------------------------------------

def _unwrap(codec, raw: bytes):
    """模拟 clientapp axios 拦截器：解包形态 → 解密 → status=='ok' 取 data。"""
    txt = raw.decode('utf-8', 'replace').strip()
    obj = None
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, str):
            txt = parsed              # /auth/ 的 "cipher" 包装：先剥引号
        else:
            obj = parsed
    except Exception:
        pass
    if obj is None:
        try:
            txt = codec.decrypt_text(txt)
        except Exception:
            pass
        try:
            obj = json.loads(txt)
        except Exception:
            return {'__raw__': txt[:200]}
    if isinstance(obj, dict) and obj.get('status') == 'ok':
        return obj.get('data')
    return obj


def _post_json(base, path, payload):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(), method='POST',
        headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def _start(tmp, port):
    env = {k: v for k, v in os.environ.items()
           if k not in ('PYTHONPATH', 'VIRTUAL_ENV')}
    env.update(HOST='127.0.0.1', SESSIONHD_PORT=str(port),
               PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
    logf = open(os.path.join(tmp, 'live.log'), 'ab')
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
    print("== LIVE-TOGGLE（三态演练 · 临时根真服务）")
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

        def get_setup_live():
            _s, body = ds._get(base, SETUP_PATH)
            e = _unwrap(codec, body)
            return e.get('live') if isinstance(e, dict) else None

        def get_live():
            _s, body = ds._get(base, LIVE_PATH)
            return _unwrap(codec, body)

        # ---- L1 未配置（克隆根 data/ 为空）----
        obs['off_setup_live'] = get_setup_live()
        obs['off_live'] = get_live()

        # ---- L2 保存推流地址 → on ----
        # 注：live_toggle 的 valid_pull 只收 http(s)/webrtc/rtmp 完整 URL；
        # 裸文件名会被拒（200 但 warning 外壳、不写盘）—— 注入值必须合规。
        marker = 'https://live.local/' + uuid.uuid4().hex[:10] + '.m3u8'
        _post_json(base, SAVE_PATH, {'platform': 'third_party',
                                     'pullAddress': marker,
                                     'status': 'w', 'airtime': ''})
        obs['marker'] = marker
        obs['on_setup_live'] = get_setup_live()
        e = get_live()
        obs['on_pull'] = e.get('pullAddress') if isinstance(e, dict) else None

        # ---- L3 清空 → 回到 off ----
        _post_json(base, SAVE_PATH, {'platform': 'third_party',
                                     'pullAddress': '',
                                     'status': 'w', 'airtime': ''})
        obs['off2_setup_live'] = get_setup_live()
        obs['off2_live'] = get_live()
    finally:
        _stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    results = judge(obs)
    passed = 0
    for name, ok, detail in results:
        print("%s %s —— %s" % ("PASS" if ok else "FAIL", name, detail))
        passed += 1 if ok else 0
    print("\nLIVE：%d/%d 项通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    rc = selftest()
    if rc != 0:
        print("judge 反例自证失败 —— 演练数值不可信")
    sys.exit(max(rc, run_drill()))
