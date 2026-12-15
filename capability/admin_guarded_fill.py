# -*- coding: utf-8 -*-
"""admin_guarded_fill.py — 给「guarded」页面补齐必填数据后**真保存**（一处实现）。

迁移说明（2026-12-06）：原 `scripts/audit_guarded_fill.py` 的
load_hash / fill_once / save_btn 被 audit_guarded_nested 消费（脚本当模块）。
实现迁入本文件；原脚本变 CLI shim 并 re-export。
依赖方向：本模块 -> capability.admin_ui + capability.admin_write_audit。

原脚本的能力说明（迁前原文，未改一字）：

audit_guarded_fill.py —— t3：给「guarded」页面补齐必填数据后**真保存**。

背景（为什么要单独一个脚本）
----------------------------
`audit_admin_ui_save.py`（12 项 save-guarded）与 `audit_admin_list_crud_audit.json`
（17 项 guarded）里，有 29 页点保存时被表单校验拦住（「请输入标题」「请选择Logo」…），
写链路根本没被触达。仅凭 200/无报错不能判等价，必须补数据**打到落库层**。

判据（可证伪）
--------------
  能力：打开被校验拦住的页面 → 自动补必填（文本/数字/下拉/开关）→ 点保存
  → 抓前端实发写请求 → 断言 status=ok 且请求真落库（有写请求即视为链路通）
  判据：`write.status == 'ok'`；仍报 el-form-item__error 记为 GUARDED-<msg>
  反例：修前「打赏」页点保存只有「请输入打赏标题」，无任何写请求 —— 本脚本
        必须把它变成「有写请求且 ok」；填不出来的（传图/嵌套列表）如实记
        NEEDS-UPLOAD / NEEDS-NESTED，不伪装成通过。

不可测项（硬约束）
------------------
「我的账户/修改密码」需要输入密码 —— 按项目硬约束（不得自己输入任何密码）
一律跳过，记 SKIP-PASSWORD 并在报告里标【不可测】。

用法：
    python3 scripts/audit_guarded_fill.py            # 跑内置 29 项清单
    python3 scripts/audit_guarded_fill.py --only 打赏
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from playwright.sync_api import sync_playwright

from .admin_ui import (CHROME, SKIP_WORDS, norm, btn_texts, click_btn)
from .admin_write_audit import Rec, body_plain, set_path

BASE = 'http://127.0.0.1:18437'
ADMIN = BASE + '/admin/'
ROUTES = os.path.join(ROOT, 'data', 'live-hudong-routes.json')
OUT = os.path.join(ROOT, 'output', 'admin_guarded_audit.json')

SAVE_WORDS = {'保存', '确定', '提交', '保存设置'}
# 与 audit_admin_ui_save / list_crud 两份旧报告对齐的 29 项（类别, 页面名）
GUARDED = [
    ('活动开场', '启动仪式'), ('活动开场', '倒计时'), ('活动开场', '签到有礼'),
    ('品牌形象', '年会签到'),
    ('互动消息', '霸屏'), ('互动消息', '打赏'),
    ('幸运抽奖', '幸运100%'),
    ('趣味游戏', '积分游戏'),
    ('其他功能', '位置限制'), ('其他功能', '活动流程'), ('其他功能', '活动直播'),
    ('我的账户', '修改密码'),
    ('红包奖品', '语音夺宝'),
    ('幸运抽奖', '排座抽奖'), ('幸运抽奖', '照片抽奖'),
    ('趣味游戏', '答题闯关'), ('趣味游戏', '欢乐棋牌'), ('趣味游戏', '抢歌游戏'),
    ('趣味游戏', '拔河'), ('趣味游戏', '点亮Logo'), ('趣味游戏', '拼图'),
    ('投票评选', '现场投票'), ('投票评选', '观点PK'), ('投票评选', '表决'),
    ('其他功能', '你演我猜'), ('其他功能', '订货会'), ('其他功能', '拍卖会'),
    ('其他功能', '抢答'), ('其他功能', '颁奖典礼'),
]


def load_hash(cat, name):
    d = json.load(open(ROUTES, encoding='utf-8'))
    return (d.get('routes', {}).get(cat) or {}).get(name)


def fill_once(pg, tag):
    """给当前可见表单补一轮值；返回 (fille, blocked)"""
    fille, blocked = 0, []
    js = """(tag) => {
      const out = [];
      const vis = el => el && el.getBoundingClientRect().width > 0;
      // 文本/数字/文本域
      document.querySelectorAll('.el-input__inner, textarea').forEach(el => {
        if (!vis(el) || el.disabled || el.readOnly) return;
        if ((el.value || '').trim()) return;
        const type = (el.type || '').toLowerCase();
        let v = tag;
        if (type === 'number') v = '1';
        const proto = el.tagName === 'TEXTAREA'
          ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        out.push('input:' + (el.placeholder || el.name || ''));
      });
      return out;
    }"""
    try:
        fille += len(pg.evaluate(js, tag) or [])
    except Exception:
        pass

    # 下拉：点开每个空的 el-select，选第一个可选项
    selects = pg.query_selector_all('.el-select')
    for i, sel in enumerate(selects):
        try:
            if not sel.is_visible():
                continue
            holder = sel.query_selector('.el-input__inner')
            if holder and (holder.input_value() or '').strip():
                continue
            # multiple select 选中后 input 仍为空（tag 渲染在 .el-tag 里），
            # 不跳过会导致再次点开+点首项 = 取消选择（toggle）。
            if sel.query_selector('.el-tag, .el-select__tags-text'):
                continue
            sel.click()
            pg.wait_for_timeout(350)
            opt = pg.query_selector(
                '.el-select-dropdown:not([style*="display: none"]) '
                '.el-select-dropdown__item:not(.is-disabled)')
            if opt and opt.is_visible():
                if 'is-selected' in (opt.get_attribute('class') or ''):
                    pg.keyboard.press('Escape')
                    continue
                opt.click()
                fille += 1
                pg.wait_for_timeout(150)
            else:
                pg.keyboard.press('Escape')
                blocked.append('select#%d' % i)
        except Exception:
            blocked.append('select#%d' % i)

    # 必填开关/单选：默认值一般合法，不动。上传类如实记录
    ups = pg.query_selector_all('.el-upload, .material-upload, '
                                '.material-uploader')
    for u in ups:
        try:
            if u.is_visible():
                blocked.append('upload')
                break
        except Exception:
            pass
    return fille, blocked


def save_btn(pg):
    for t in btn_texts(pg):
        n = norm(t)
        if n in SAVE_WORDS or n.replace(' ', '') in SAVE_WORDS:
            return t
    return None


def probe(pg, rec, cat, name, h):
    out = {'category': cat, 'name': name, 'hash': h}
    if '修改密码' in name:
        out['verdict'] = 'SKIP-PASSWORD'
        return out
    pg.wait_for_timeout(600)
    # 列表页先点「添加」开弹窗
    opened = False
    for t in btn_texts(pg):
        n = norm(t)
        if n in ('添加', '新增', '新建', '添加轮次'):
            if click_btn(pg, t):
                opened = True
                pg.wait_for_timeout(800)
                break
    blocker = []
    for rnd in range(4):
        f, b = fill_once(pg, 'E2E%d' % (rnd + 1))
        blocker = b
        if f == 0 and rnd > 0:
            break
        pg.wait_for_timeout(200)
    out['opened_dialog'] = opened
    out['blocked_by'] = sorted(set(blocker))[:6]

    rec.clear()
    btn = save_btn(pg)
    out['btn'] = btn
    if not btn or not click_btn(pg, btn):
        out['verdict'] = 'NO-SAVE-BTN'
        return out
    pg.wait_for_timeout(2600)
    errs = pg.eval_on_selector_all(
        '.el-form-item__error', 'e=>e.map(x=>(x.innerText||"").trim()).slice(0,5)')
    out['errors'] = errs
    writes = rec.writes()
    if writes:
        w = writes[0]
        out['write'] = {'m': w['m'], 'path': w['path'].split('?')[0],
                        'status': w.get('status'), 'msg': w.get('msg'),
                        'payload': (w.get('plain') or '')[:220]}
        if w.get('status') == 'ok':
            out['verdict'] = 'FILLED-OK'
        else:
            out['verdict'] = 'WRITE-NOT-OK'
        return out
    if errs:
        out['verdict'] = 'GUARDED'
        return out
    out['verdict'] = 'NEEDS-NESTED' if opened else 'NO-WRITE'
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='')
    a = ap.parse_args()
    rows = GUARDED
    if a.only:
        keys = [k for k in a.only.split(',') if k]
        rows = [r for r in rows if any(k in (r[0] + r[1]) for k in keys)]

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=CHROME)
        for i, (cat, name) in enumerate(rows, 1):
            h = load_hash(cat, name)
            if not h:
                results.append({'category': cat, 'name': name, 'hash': None,
                                'verdict': 'NO-ROUTE'})
                print('· [%2d/%2d] %-8s %-12s NO-ROUTE' % (i, len(rows), cat, name),
                      flush=True)
                continue
            ctx = browser.new_context(viewport={'width': 1600, 'height': 1000})
            pg = ctx.new_page()
            rec = Rec()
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
            mark = '✓' if r['verdict'] == 'FILLED-OK' else '·'
            print('%s [%2d/%2d] %-8s %-12s %-16s %s'
                  % (mark, i, len(rows), cat, name, r['verdict'],
                     (r.get('write') or {}).get('path', '')), flush=True)
            if r['verdict'] == 'GUARDED':
                print('        errors:', r.get('errors'), flush=True)
        browser.close()

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(results, open(OUT, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    from collections import Counter
    dist = Counter(r['verdict'] for r in results)
    print('\n=== guarded 补数据后写链路：%d 页 ===' % len(results))
    for k, v in sorted(dist.items(), key=lambda kv: -kv[1]):
        print('  %-16s %d' % (k, v))
    print('\n明细:', OUT)
    return 0 if dist.get('FILLED-OK', 0) else 1


