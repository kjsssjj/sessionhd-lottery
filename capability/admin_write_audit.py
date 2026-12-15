# -*- coding: utf-8 -*-
"""admin_write_audit.py — 后台写接口逐字段落库断言（一处实现）。

迁移说明（2026-12-06）：原 `scripts/audit_admin_writes.py` 同时是脚本与
3 个脚本 import 的库（audit_admin_btn_scan / audit_guarded_fill /
audit_guarded_nested，取 Rec / body_plain / set_path）。实现迁入本文件；
原脚本变 CLI shim 并 re-export 全部公共名字。
依赖方向：本模块 -> capability.admin_ui（相对导入），不再反向依赖 scripts/。

原脚本的能力说明（迁前原文，未改一字）：

audit_admin_writes.py — 后台写接口的**逐字段落库断言**。

与 audit_admin_ui_save.py 的差别（为什么另起一个）
--------------------------------------------------
| 脚本 | 回读判据 | 问题 |
|---|---|---|
| audit_admin_ui_save.py | payload 里**任一个**字符串值出现在回读明文里 | `hit=default`/`hit=high`/`hit=#FFFFFF` 这类默认枚举值时几乎必然命中 → **假通过** |
| **本脚本** | payload 的**每个**有效叶子字段，都要在回读里**同 key 同值** | 丢字段、落默认值、静默截断都会被抓出来 |

排除项：`/m/path` 是前端上报「当前停留页」的接口（见 extra_routes._save_last_path），
不是业务写；`id/createTime/updateTime/activityId/customerId` 这类后端生成字段不参与断言。

判据（可证伪）
--------------
  能力：点「保存」→ 抓前端实发 payload → GET 回读 → 逐字段比对后端落库值
  判据：`field_ok == field_total` 且 `field_total >= 1`（至少有一个字段可比）
  反例：payload 里 `realName: "张三"`，回读里只有 `nickname: "访客"` →
        key 缺失 + 值不符，两条 MISS，判 FIELDS-MISSING。

用法：
    python3 scripts/audit_admin_writes.py --limit 5        # 冒烟
    python3 scripts/audit_admin_writes.py                  # 全量（读 OK 页面清单）
    python3 scripts/audit_admin_writes.py --all-pages      # 不筛，全 102 页都试
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from playwright.sync_api import sync_playwright
from sxhd import crypto

from .admin_ui import (CHROME, SAVE_WORDS, SKIP_WORDS, norm,
                       click_btn, btn_texts, dec_resp)

BASE = 'http://127.0.0.1:18437'
ADMIN = BASE + '/admin/'
ROUTES = os.path.join(ROOT, 'data', 'live-hudong-routes.json')
PAGES_OUT = os.path.join(ROOT, 'output', 'admin_full_audit.json')
OUT = os.path.join(ROOT, 'output', 'admin_write_audit.json')

# 前端上报当前页，不是业务写
NON_BIZ = ('/m/path',)
# 后端生成 / 会话相关，不参与逐字段断言
SKIP_KEYS = {'id', 'createTime', 'updateTime', 'activityId', 'customerId',
             'customerid', 'isDelete', 'sort', 'version', 'token', 'mid'}


def set_path(p):
    import urllib.parse
    import urllib.request
    u = BASE + '/m/path?path=' + urllib.parse.quote(p, safe='')
    urllib.request.urlopen(urllib.request.Request(u, data=b'', method='POST'),
                           timeout=10).read()


def body_plain(raw):
    """密文 body → 明文文本。形如 '"X1lw…"'（被 JSON 再包一层）。"""
    if not raw:
        return ''
    s = raw.strip()
    if s.startswith('"') and s.endswith('"'):
        try:
            s = json.loads(s)
        except Exception:
            pass
    try:
        return crypto.decrypt_text(s)
    except Exception:
        return s


def flatten(o, prefix=''):
    """payload → [(点分路径, 叶子值)]。"""
    out = []
    if isinstance(o, dict):
        for k, v in o.items():
            out.extend(flatten(v, (prefix + '.' + str(k)) if prefix else str(k)))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            out.extend(flatten(v, '%s[%d]' % (prefix, i)))
    else:
        out.append((prefix, o))
    return out


def index_by_key(o, acc=None):
    """回读对象 → {key: [所有取值]}（含嵌套与数组）。

    ★ 列表/字典值也要按「其下所有叶子」登记：旧实现只记标量，
      `avatarFrameList:["music"]` 这种**值为列表的字段根本不进索引**，
      payload 里同名字段必然判 key-absent —— 实测头像边框/漫画头像
      两页被误报 FIELDS-MISSING 0/1，就是本函数造成的假阴性。
    """
    if acc is None:
        acc = {}
    if isinstance(o, dict):
        for k, v in o.items():
            if isinstance(v, (dict, list)):
                for _, leaf in flatten(v, str(k)):
                    acc.setdefault(str(k), []).append(leaf)
            else:
                acc.setdefault(str(k), []).append(v)
            index_by_key(v, acc)
    elif isinstance(o, list):
        for v in o:
            index_by_key(v, acc)
    return acc


def loose_eq(a, b):
    sa, sb = str(a).strip(), str(b).strip()
    if sa == sb:
        return True
    try:
        return float(sa) == float(sb)
    except Exception:
        return False


def field_diff(payload_text, readback_obj):
    """payload 的每个有效叶子字段 → 回读里同 key 同值。"""
    try:
        p = json.loads(payload_text)
    except Exception:
        return 0, 0, [('', '', 'payload-not-json')]
    rb = index_by_key(readback_obj)
    total = ok = 0
    miss = []
    for path, v in flatten(p):
        key = path.split('.')[-1].split('[')[0]
        if key in SKIP_KEYS:
            continue
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if isinstance(v, bool):
            continue
        total += 1
        cands = rb.get(key)
        if cands is None:
            miss.append((path, v, 'key-absent'))
        elif not any(loose_eq(v, c) for c in cands):
            miss.append((path, v, 'value-differs: %r' % (cands[:2],)))
        else:
            ok += 1
    return ok, total, miss


class Rec:
    def __init__(self):
        self.ev = []

    def clear(self):
        self.ev.clear()

    def on_response(self, r):
        try:
            u = r.url
            if '18437' not in u:
                return
            path = u.split('18437', 1)[-1]
            if not any(h in path for h in ('/m/', '/auth/', '/weixin/')):
                return
            if any(path.startswith(n) for n in NON_BIZ):
                return
            m = r.request.method
            it = {'m': m, 'path': path, 'code': r.status}
            if m in ('POST', 'PUT', 'DELETE'):
                raw = ''
                try:
                    raw = r.request.post_data or ''
                except Exception:
                    pass
                it['plain'] = body_plain(raw)
                obj = dec_resp(r.text()) if r.status < 500 else {}
                if isinstance(obj, dict):
                    it['status'] = obj.get('status')
                    it['msg'] = (obj.get('message') or obj.get('msg') or '')[:60]
            self.ev.append(it)
        except Exception:
            pass

    def gets(self):
        return [e for e in self.ev if e['m'] == 'GET' and e['code'] < 400]

    def writes(self):
        return [e for e in self.ev if e['m'] in ('POST', 'PUT', 'DELETE')]


def fetch_json(pg, path):
    try:
        r = pg.evaluate(
            """async (p) => {
                const r = await fetch(p, {credentials: 'include'});
                return [r.status, await r.text()];
            }""", path)
        return int(r[0]), dec_resp(r[1] or '')
    except Exception:
        return 0, {}


def load_pages(all_pages=False):
    """优先用逐页巡检的结果（只测渲染 OK 的页）；缺失时回退到路由表。"""
    d = json.load(open(ROUTES, encoding='utf-8'))
    rows = [(c, n, h) for c, items in d['routes'].items()
            for n, h in items.items()]
    if all_pages or not os.path.exists(PAGES_OUT):
        return rows
    ok = {(r['category'], r['name']) for r in
          json.load(open(PAGES_OUT, encoding='utf-8'))
          if r.get('verdict') == 'OK'}
    return [r for r in rows if (r[0], r[1]) in ok] or rows


def probe(pg, rec, cat, name, want_hash):
    out = {'category': cat, 'name': name, 'hash': want_hash}
    pg.wait_for_timeout(800)
    base_gets = rec.gets()

    save = None
    for b in btn_texts(pg):
        nb = norm(b)
        if nb in SAVE_WORDS and nb not in SKIP_WORDS:
            save = b
            break
    out['btn'] = save
    if not save:
        out['verdict'] = 'NO-SAVE-BTN'
        return out

    rec.clear()
    out['clicked'] = click_btn(pg, save)
    pg.wait_for_timeout(2600)
    errors = pg.eval_on_selector_all(
        '.el-form-item__error',
        'e=>e.map(x=>(x.innerText||"").trim()).slice(0,4)')
    writes = rec.writes()
    out['errors'] = errors
    if errors:
        out['verdict'] = 'GUARDED'
        return out
    if not writes:
        out['verdict'] = 'NO-WRITE'
        return out

    w = writes[0]
    out['write'] = {'m': w['m'], 'path': w['path'].split('?')[0],
                    'status': w.get('status'), 'msg': w.get('msg'),
                    'field_total': len(flatten(
                        json.loads(w['plain']) if w.get('plain') else {}))}
    out['payload_head'] = (w.get('plain') or '')[:300]
    if w.get('status') != 'ok':
        out['verdict'] = 'WRITE-FAIL'
        return out

    # —— 回读：写路径 GET 优先，其次页面载入期的 GET ——
    cands = [w['path'].split('?')[0]]
    for g in sorted(base_gets, key=lambda x: -len(x['path']))[:8]:
        cands.append(g['path'])
    seen, best = set(), None
    for p in cands:
        pp = p.split('?')[0]
        if pp in seen:
            continue
        seen.add(pp)
        st, obj = fetch_json(pg, p)
        if st >= 400 or not isinstance(obj, dict) or obj.get('status') != 'ok':
            best = best or {'path': pp, 'code': st, 'per': (0, 0)}
            continue
        ok_n, tot, miss = field_diff(w.get('plain') or '', obj)
        best = {'path': pp, 'code': st, 'per': (ok_n, tot),
                'miss': miss[:6]}
        if tot >= 1 and ok_n == tot:
            out['readback'] = best
            out['verdict'] = 'FIELDS-OK'
            return out
        if tot >= 1:
            out['readback'] = best
            out['verdict'] = 'FIELDS-MISSING'
            return out
    out['readback'] = best or {}
    out['verdict'] = 'NO-COMPARABLE-FIELD'
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--all-pages', action='store_true')
    a = ap.parse_args()

    rows = load_pages(a.all_pages)
    if a.only:
        keys = [k for k in a.only.split(',') if k]
        rows = [r for r in rows if any(k in (r[0] + r[1]) for k in keys)]
    if a.limit:
        rows = rows[:a.limit]
    print('待测 %d 页' % len(rows), flush=True)

    results, rec = [], Rec()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=CHROME)
        for i, (cat, name, h) in enumerate(rows, 1):
            ctx = browser.new_context(viewport={'width': 1600, 'height': 1000})
            pg = ctx.new_page()
            pg.on('response', rec.on_response)
            try:
                set_path(h.lstrip('#'))
                pg.goto(ADMIN, wait_until='domcontentloaded', timeout=40000)
                pg.wait_for_timeout(6000)
                r = probe(pg, rec, cat, name, h)
            except Exception as e:
                r = {'category': cat, 'name': name, 'hash': h,
                     'verdict': 'PROBE-ERROR', 'error': str(e)[:150]}
            finally:
                ctx.close()
            results.append(r)
            mark = '✓' if r['verdict'] == 'FIELDS-OK' else '·'
            per = (r.get('readback') or {}).get('per')
            print('%s [%3d/%3d] %-9s %-10s %-14s %s'
                  % (mark, i, len(rows), cat, name, r['verdict'],
                     ('%s/%s' % per) if per else ''), flush=True)
            if r['verdict'] == 'FIELDS-MISSING':
                for m in (r.get('readback') or {}).get('miss', [])[:3]:
                    print('        miss %s=%r -> %s' % m, flush=True)
        browser.close()

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(results, open(OUT, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)

    from collections import Counter
    dist = Counter(r['verdict'] for r in results)
    print('\n=== 写接口逐字段落库断言：%d 页 ===' % len(results))
    for k, v in sorted(dist.items(), key=lambda kv: -kv[1]):
        print('  %-22s %d' % (k, v))
    print('\n明细:', OUT)
    return 0


