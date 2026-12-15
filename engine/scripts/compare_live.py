#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""compare_live.py —— 本地 vs 线上**信封级**对照器（v2）。

为什么要重写：v1 是好几条错结论的源头。它踩过的坑，这里逐条修掉：

  ① **按端选 origin**。v1 只用了 `_admin_call`（写死 admin 域），
     却拿它测 client/clientapp 的路径 → 线上永远 404 → 全部误判成
     「应用自身」。这是「真缺口 0」那条错结论的根因。
     v2：从项目适配器取该端自己的 origin（`BY_NAME[app].origin`）。

  ② **比信封，不比状态码**。`/m/*` `/weixin/*` `/auth/*` 一律加密，
     HTTP 200 只说明「送到了」，结论在**解密后信封的 `status`** 里。
     实例：`/weixin/lottery/tiger/list` 线上 HTTP 200 + 信封 `status:'202'`
     +`data:null`；只比状态码会把它当「有」，只比 404 又会把它当「没有」。

  ③ **重试 + 抖动标记**。该站后端不稳（nginx/Tomcat 反复 404→200→502、
     `SSL: UNEXPECTED_EOF_WHILE_READING`）。一次失败就下结论 = 把瞬时
     故障写成永久事实。v2：每条打 N 次，结果不一致 → 标 `flaky`，**不下结论**。

  ④ **保留 query**。v1 吃的是 `audit_all.json` 的 `fail_apis`，那个键被
     `split('?')[0]` 剥过。对标 `?groupCode=` 取数的端点必然打错。
     v2：吃 `needs_runtime.json`（已保留完整 URL），并原样带上。

  ⑤ **开跑前自检服务在不在**（服务没起时「0 条」与「真没问题」在输出里
     长得一模一样，是假阴性）。

分类：
  MATCH         本地与线上信封一致
  GAP           ★真缺口：本地 404/无，线上 200 + 信封
  BIZ_VARIANCE  本地有存档、线上信封不同（业务态随时间变，不追）
  APP_SELF      本地与线上同缺（应用自身行为）
  LOCAL_ONLY    本地有、线上无
  FLAKY         线上多次结果不一致 —— 抖动，**不下结论**
  ERR*          网络错误

用法：
    cd caiji
    python3 scripts/compare_live.py                 # 只查本地非 2xx 的
    python3 scripts/compare_live.py --all           # 全量对照
    python3 scripts/compare_live.py --only /weixin/lottery/tiger/list
"""
import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LOCAL = 'http://127.0.0.1:18437'
ENCRYPT_PREFIXES = ('/m/', '/weixin/', '/auth/', '/alone/', '/verifier/')
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
ATTEMPTS = 3                      # 线上每条打几次（判抖动）
TIMEOUT = 20


def _ssl_ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


CTX = _ssl_ctx()


# ★ 2026-12-05 实测：v2 的 probe **不带任何 cookie** → admin 域 /m/* 一律回
#   {"status":"invalid","message":"请先登录"}，被误判成「五端 cookie 全部过期」。
#   真相：admin 保活一直在跑（keepalive_admin.py，status=ok），只是对照器没带 sid。
#   修法：按端读 data/<app>.cookies.txt 带会话头；无文件时仍匿名（可对照）。
_SESS = {'admin': 'sid', 'client': 'JSESSIONID', 'clientapp': 'JSESSIONID',
         'webapps': 'JSESSIONID', 'screen': 'JSESSIONID'}


def _data_dir():
    """data/ 定位：优先 cwd（caiji/ 下跑时是软链），再本仓绝对路径。"""
    for c in (os.path.join(os.getcwd(), 'data'),
              os.path.expanduser('~/sessionhd-rebuild/data'),
              os.path.join(os.path.dirname(os.path.dirname(
                  os.path.abspath(__file__))), 'data')):
        if os.path.isdir(c):
            return c
    return 'data'


def cookie_header(app: str) -> str:
    """按端取会话 cookie：admin=sid，其余=JSESSIONID。没有则空串（匿名）。"""
    key = _SESS.get(app, 'JSESSIONID')
    p = os.path.join(_data_dir(), '%s.cookies.txt' % app)
    try:
        for line in open(p, encoding='utf-8', errors='ignore'):
            if line.startswith('#') or not line.strip():
                continue
            q = line.rstrip('\n').split('\t')
            if len(q) >= 7 and q[5] == key:
                return '%s=%s' % (key, q[6])
    except OSError:
        pass
    return ''


def probe(url: str, cookie: str = ''):
    """打一次，返回 (http_status, env_status)。env_status 仅对加密前缀有意义。"""
    h = {'User-Agent': UA}
    if cookie:
        h['Cookie'] = cookie
    req = urllib.request.Request(url, headers=h)
    try:
        r = urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX)
        code, body = r.status, (r.read() or b'').decode('utf-8', 'replace').strip()
    except urllib.error.HTTPError as e:
        code, body = e.code, ''
    except Exception as e:                                # noqa: BLE001
        return None, f'ERR:{type(e).__name__}'
    if code != 200:
        return code, None
    # 形状嗅探：不按路径假定，按响应实际形态判 —— 并**标出传输层**。
    # 判据：env 值 = '<transport>:<status>'；MATCH 要求两端 transport 也被一致，
    # 否则「线上密文 / 本地明文」会被算成一致（曾让 /alone/* 11 条假 MATCH）。
    from core import context
    try:
        o = json.loads(body)
    except Exception:
        o = None
    if isinstance(o, dict):                      # 明文信封
        return code, 'plain:%s' % o.get('status')
    if isinstance(o, str):                       # 带引号 JSON 字符串包一层密文
        try:
            env = json.loads(context.decrypt_text(o))   # 信封：解密后的完整对象
            if isinstance(env, dict):
                return code, 'enc:%s' % env.get('status')
        except Exception:
            pass
    try:                                         # 裸密文
        env = json.loads(context.decrypt_text(body))    # 信封：解密后的完整对象
        if isinstance(env, dict):
            return code, 'enc:%s' % env.get('status')
    except Exception:
        pass
    return code, 'plain'


def probe_live(url: str, cookie: str = ''):
    """按 origin 打 N 次，返回 (结论, 明细)。多次不一致 -> 'FLAKY'。"""
    seen, codes = [], []
    for i in range(ATTEMPTS):
        c, e = probe(url, cookie)
        codes.append(c)
        seen.append((c, e))
        if i < ATTEMPTS - 1:
            time.sleep(0.4 * (i + 1))
    if any(c is None for c in codes):
        if all(c is None for c in codes):
            return 'ERR', seen
        return 'FLAKY', seen
    if len(set(seen)) > 1:
        return 'FLAKY', seen
    return 'OK', seen


def classify(loc, live_ok, live_detail):
    lc, le = loc
    if live_ok == 'ERR':
        return 'ERR_LIVE'
    if live_ok == 'FLAKY':
        return 'FLAKY'
    _, (vc, ve) = 0, live_detail[0]
    l_has = lc == 200
    v_has = vc == 200
    if l_has and v_has:
        return 'MATCH' if le == ve else 'BIZ_VARIANCE'
    if not l_has and v_has:
        return 'GAP'
    if not l_has and not v_has:
        return 'APP_SELF'
    return 'LOCAL_ONLY'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--needs', default='data/real/needs_runtime.json')
    ap.add_argument('--out', default='data/real/live_compare.json')
    ap.add_argument('--all', action='store_true', help='全量，不只非 2xx')
    ap.add_argument('--only', default='', help='只查某个路径')
    a = ap.parse_args()

    # ⑤ 自检：服务不在就大声报错，别静默产出 0
    try:
        urllib.request.urlopen(LOCAL + '/', timeout=6).read(64)
    except Exception as e:                                # noqa: BLE001
        raise SystemExit(f'  ✗ 本地服务未运行（{LOCAL}）：{e}\n'
                         f'    先 cd caiji && python3 -u ../server/run.py')

    if not os.path.exists(a.needs):
        raise SystemExit(f'  ✗ 缺少 {a.needs} —— 先跑 python3 scripts/collect_needs.py')

    # ① 按端取 origin（不是写死 admin）
    import adapters.sessionhd                        # noqa: F401 — 触发注册
    from core import context
    BY_NAME = context.config().BY_NAME

    needs = json.load(open(a.needs, encoding='utf-8'))
    todo = {}
    for p, v in needs.items():
        if a.only and p != a.only:
            continue
        if not a.all and not any(s >= 400 for s in v.get('st', [])):
            continue
        todo[p] = v
    print(f'  待对照 {len(todo)} 条（needs 共 {len(needs)}）\n')

    out = {}
    tally = {}
    for p, v in sorted(todo.items()):
        app = (v.get('apps') or ['client'])[0]
        origin = BY_NAME[app].origin if app in BY_NAME else BY_NAME['client'].origin

        ck = cookie_header(app)

        loc = probe(LOCAL + p)
        live_ok, live_detail = probe_live(origin + p, ck)
        kind = classify(loc, live_ok, live_detail)
        tally[kind] = tally.get(kind, 0) + 1

        out[p] = {'apps': v.get('apps'), 'origin': origin,
                  'local': {'http': loc[0], 'env': loc[1]},
                  'live': {'kind': live_ok,
                           'http': [d[0] for d in live_detail],
                           'env': [d[1] for d in live_detail]},
                  'kind': kind}
        mark = {'GAP': '★真缺口', 'MATCH': '  一致  ', 'BIZ_VARIANCE': '  业务态变',
                'APP_SELF': '  应用自身', 'FLAKY': '  ~抖动  ', 'LOCAL_ONLY': '  本地多',
                'ERR_LIVE': '  线上错'}.get(kind, kind)
        print(f'  {mark}  local={loc[0]}/{loc[1]}  live={live_detail[0][0]}/{live_detail[0][1]}  {p[:64]}')

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(out, open(a.out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    print('\n════ 分类汇总 ════')
    for k in ('GAP', 'BIZ_VARIANCE', 'FLAKY', 'APP_SELF', 'LOCAL_ONLY',
              'MATCH', 'ERR_LIVE'):
        if tally.get(k):
            print(f'  {k:14} {tally[k]}')
    gaps = [p for p, r in out.items() if r['kind'] == 'GAP']
    if gaps:
        print(f'\n  ★ 真缺口 {len(gaps)} 条：')
        for p in gaps:
            print('    ', p)
    print(f'\n  -> {a.out}')


if __name__ == '__main__':
    main()
