#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit_lottery_ui_save.py — 抽奖设置页「真实 UI 保存」巡检（Playwright）。

与 audit_lottery_api.py 的区别：那个验证接口，这里验证**页面层** ——
  进入列表页 -> 点「添加轮次」-> 表单填奖项/奖品/轮次名 -> 点保存
  -> 捕获 POST/PUT -> 解密断言 status=ok -> 接口 GET 复核已落盘
  -> 回列表页确认出现新行 -> 清理。

覆盖：
  · 名单型编辑页（列表 -> 添加轮次 -> 保存）：跑马灯 / 经典抽奖 / 名单抽奖 /
    押宝抽奖 / 福利抽奖 / 奖券抽奖 / 红包雨
  · 单例配置页（直接保存）：开盲盒 / 弹珠机 / 幸运100%
  · 下拉选项：名单抽奖「参与分组」点击后应有选项（默认分组）

用法：python3 scripts/audit_lottery_ui_save.py
退出码 0 = 全绿。
"""
import json
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, '.')
from sxhd import crypto  # noqa: E402

ROOT = '/Users/mac/sessionhd-rebuild'
BASE = 'http://127.0.0.1:18437'
ADMIN = BASE + '/admin/'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
STAMP = 'UI审计'

# (label, list_hash, api_path, fill_fields)
# fill_fields: [(label 包含文本, 填入值)]，页面上找不到该 label 就跳过
LIST_CASES = [
    ('跑马灯', '#/activity/lottery/lamp', '/m/activity/lottery/lamps',
     [('奖项名称', STAMP + '奖项'), ('奖品名称', STAMP + '奖品'),
      ('中奖人数', '1')]),
    ('经典抽奖', '#/activity/lottery/single', '/m/activity/lottery/singles',
     [('奖项名称', STAMP + '奖项'), ('奖品名称', STAMP + '奖品')]),
    ('名单抽奖', '#/activity/lottery/listdraw', '/m/activity/lottery/listdraw/texts',
     [('奖项名称', STAMP + '奖项'), ('奖品名称', STAMP + '奖品'),
      ('中奖数量', '1')]),
    ('押宝抽奖', '#/activity/lottery/lotdraw', '/m/activity/lottery/lotdraws',
     [('轮次名称', STAMP + '押宝轮次')]),
    ('福利抽奖', '#/activity/lottery/welfare', '/m/activity/lottery/welfares',
     [('轮次名称', STAMP + '福利轮次')]),
    ('奖券抽奖', '#/activity/lottery/ticketdraw', '/m/activity/lottery/ticketdraws',
     [('奖项名称', STAMP + '奖项'), ('奖品名称', STAMP + '奖品'),
      ('中奖人数', '1')]),
    ('红包雨', '#/activity/winning/rain', '/m/activity/winning/rains',
     [('轮次名称', STAMP + '红包雨'), ('持续时间', '30')]),
]
# 需要先弹窗添加奖品的页 -> 个数（押宝要求至少 6 个奖品种类）
NEED_PRIZE_DIALOG = {'押宝抽奖': 6, '红包雨': 1}
FORM_CASES = [
    ('开盲盒', '#/activity/lottery/box', '/m/activity/lottery/box',
     [('标题', STAMP + '盲盒')]),
    ('弹珠机', '#/activity/lottery/pachinko', '/m/activity/lottery/pachinko',
     [('标题', STAMP + '弹珠机')]),
    ('幸运100%', '#/activity/lottery/lucky', '/m/activity/lottery/lucky',
     [('标题', STAMP + '幸运')]),
]

FAILS = []
PASS = 0


def ok(msg):
    print('  \u2713 %s' % msg, flush=True)


def check(cond, msg, extra=''):
    global PASS
    if cond:
        PASS += 1
        ok(msg)
        return True
    FAILS.append(msg + ((' | %s' % extra) if extra else ''))
    print('  \u2717 %s %s' % (msg, extra), flush=True)
    return False


# ---------------------------------------------------------------- HTTP（复用审计脚本的形态）

import urllib.error  # noqa: E402
import urllib.request  # noqa: E402


def api_call(method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
    try:
        obj = json.loads(raw)
    except Exception:
        obj = json.loads(crypto.decrypt_text(raw))
    return obj


def api_list(path):
    obj = api_call('GET', path)
    data = obj.get('data')
    return data if isinstance(data, list) else []


def api_cleanup(path):
    """清掉历史遗留的 UI 审计轮次。"""
    for row in api_list(path):
        text = '%s%s' % (row.get('name') or '', row.get('subName') or '')
        if STAMP in text or text.startswith('E2E'):
            api_call('DELETE', path, row)


# ---------------------------------------------------------------- 页面工具

def fill_label(pg, label, val):
    """按 label 文本找最近的 el-form-item，填第一个 input。找不到返回 False。"""
    loc = pg.locator('.el-form-item', has=pg.locator(
        '.el-form-item__label', has_text=label))
    if loc.count() == 0:
        return False
    try:
        inp = loc.first.locator('input').first
        inp.click(timeout=4000, force=True)
        inp.fill(str(val), timeout=4000, force=True)
        inp.press('Tab')
        return True
    except Exception:
        return False


def dialog_fill(pg, pairs):
    """在当前可见 .el-dialog 内按 label 填 input。"""
    js = """(pairs) => {
      const dlg = [...document.querySelectorAll('.el-dialog')]
        .find(d => d.offsetParent !== null);
      if (!dlg) return [];
      const setter = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype, 'value').set;
      const hit = [];
      pairs.forEach(([lb, val]) => {
        [...dlg.querySelectorAll('.el-form-item')].forEach(row => {
          const text = ((row.querySelector('.el-form-item__label')||{}).innerText||'').trim();
          const inp = row.querySelector('input:not([readonly])');
          if (text.includes(lb) && inp) {
            setter.call(inp, val);
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            inp.dispatchEvent(new Event('change', {bubbles: true}));
            hit.push(lb);
          }
        });
      });
      return hit;
    }"""
    return pg.evaluate(js, pairs)


def add_prize_via_dialog(pg, idx=1):
    """点「添加其他奖品」-> 弹窗填签名称/奖品名称/数量 -> 确认 -> 关弹窗。"""
    hit = False
    for sel in ('button:has-text("添加其他奖品")',
                'span:has-text("添加其他奖品")'):
        try:
            pg.locator(sel).first.click(timeout=5000, force=True)
            hit = True
            break
        except Exception:
            continue
    if not hit:
        return False
    pg.wait_for_timeout(2500)
    filled = dialog_fill(pg, [('签名称', '%s签%d' % (STAMP, idx)),
                              ('奖品名称', '%s奖品%d' % (STAMP, idx)),
                              ('奖品数量', '1'),
                              ('奖品金额', '1')])
    try:
        pg.locator('.el-dialog:visible button:has-text("确认")').first \
            .click(timeout=6000, force=True)
    except Exception:
        pass
    pg.wait_for_timeout(2500)
    try:
        pg.locator('.el-dialog:visible button:has-text("取消")').first \
            .click(timeout=2500, force=True)
    except Exception:
        pass
    pg.wait_for_timeout(800)
    return bool(filled)


def click_save(pg):
    pg.get_by_role('button', name='保存', exact=True).first.click(timeout=8000)


def form_errors(pg):
    return pg.eval_on_selector_all(
        '.el-form-item__error', 'e=>e.map(x=>(x.innerText||"").trim())')


def run_list_case(ctx, label, list_hash, path, fills):
    print('\n[%s] 列表 -> 添加轮次 -> 填表 -> 保存' % label)
    api_cleanup(path)
    before = len(api_list(path))
    pg = ctx.new_page()
    captured = {}

    def on_resp(r):
        if r.request.method not in ('POST', 'PUT'):
            return
        u = r.url.split('18437')[-1].split('?')[0]
        if u != path:
            return
        try:
            raw = r.text()
        except Exception:
            raw = ''
        try:
            obj = json.loads(crypto.decrypt_text(raw))
        except Exception:
            try:
                obj = json.loads(raw)
            except Exception:
                obj = {}
        captured['obj'] = obj
        captured['code'] = r.status

    pg.on('response', on_resp)
    try:
        pg.goto(ADMIN, wait_until='domcontentloaded', timeout=30000)
        pg.wait_for_timeout(4200)
        pg.evaluate('location.hash=%s' % json.dumps(list_hash))
        pg.wait_for_timeout(2600)
        body = pg.inner_text('body')
        check('添加轮次' in body, '列表页渲染出「添加轮次」')
        pg.locator('button:has-text("添加轮次")').first.click(timeout=6000, force=True)
        pg.wait_for_timeout(2800)
        check('/edit' in pg.evaluate('location.hash'), '进入编辑页（/edit）')
        filled = []
        for lb, val in fills:
            if fill_label(pg, lb, val):
                filled.append(lb)
        check(bool(filled), '表单可填字段 %s' % filled)
        if label == '名单抽奖':
            # 下拉选项有值：点「参与分组」看下拉项并选中默认分组
            try:
                row = pg.locator('.el-form-item', has=pg.locator(
                    '.el-form-item__label', has_text='参与分组'))
                sel = (row.first if row.count() else pg.locator('.el-select')).first
                sel.locator('.el-select__wrapper, .el-input__inner, input') \
                    .first.click(timeout=4000, force=True)
                pg.wait_for_timeout(800)
                opts = pg.eval_on_selector_all(
                    '.el-select-dropdown__item:visible',
                    'e=>e.map(x=>(x.innerText||"").trim())')
                check(any(opts), '「参与分组」下拉有选项 %s' % opts[:3])
                try:
                    pg.locator('.el-select-dropdown__item:visible').first \
                        .click(timeout=3000, force=True)
                except Exception:
                    pg.keyboard.press('Escape')
            except Exception as e:
                check(False, '「参与分组」下拉可展开', str(e)[:80])
        if label in NEED_PRIZE_DIALOG:
            need = NEED_PRIZE_DIALOG[label]
            done = all(add_prize_via_dialog(pg, i + 1) for i in range(need))
            check(done, '弹窗添加奖品 %d 个' % need)
        click_save(pg)
        for _ in range(20):
            pg.wait_for_timeout(500)
            if captured.get('obj'):
                break
        errs = form_errors(pg)
        if not captured.get('obj'):
            check(False, '保存发出了 POST/PUT', '表单错误: %s' % errs[:3])
            return
        obj = captured['obj']
        check(captured.get('code') == 200 and obj.get('status') == 'ok',
              '保存响应 ok（HTTP %s）' % captured.get('code'))
        saved = obj.get('data') or {}
        rid = saved.get('id')
        check(bool(rid), '保存返回轮次 id=%s' % rid)
        if not rid:
            return
        rows = api_list(path)
        row = [r for r in rows if r.get('id') == rid]
        check(bool(row), '接口回读含 id=%s' % rid)
        check(len(rows) == before + 1, '轮次数量 +1（%d -> %d）' % (before, len(rows)))
        pg.evaluate('location.hash=%s' % json.dumps(list_hash))
        pg.wait_for_timeout(2600)
        n_rows = pg.eval_on_selector_all('.el-table__row', 'e=>e.length')
        check(n_rows >= 1, '回列表页表格出现 %d 行' % n_rows)
        api_call('DELETE', path, row[0])
        check(len(api_list(path)) == before, '清理后轮次数量复原')
    finally:
        pg.close()


def run_form_case(ctx, label, hash_, path, fills):
    print('\n[%s] 单例配置页 -> 填表 -> 保存' % label)
    original = api_call('GET', path).get('data')
    pg = ctx.new_page()
    captured = {}

    def on_resp(r):
        if r.request.method not in ('POST', 'PUT'):
            return
        u = r.url.split('18437')[-1].split('?')[0]
        if u != path:
            return
        try:
            raw = r.text()
        except Exception:
            raw = ''
        try:
            captured['obj'] = json.loads(crypto.decrypt_text(raw))
        except Exception:
            try:
                captured['obj'] = json.loads(raw)
            except Exception:
                captured['obj'] = {}
        captured['code'] = r.status

    pg.on('response', on_resp)
    try:
        pg.goto(ADMIN, wait_until='domcontentloaded', timeout=30000)
        pg.wait_for_timeout(4200)
        pg.evaluate('location.hash=%s' % json.dumps(hash_))
        pg.wait_for_timeout(3200)
        body = pg.inner_text('body')
        check('保存' in body, '页面渲染出保存按钮')
        filled = []
        for lb, val in fills:
            if fill_label(pg, lb, val):
                filled.append(lb)
        check(bool(filled), '表单可填字段 %s' % filled)
        click_save(pg)
        for _ in range(20):
            pg.wait_for_timeout(500)
            if captured.get('obj'):
                break
        errs = form_errors(pg)
        if not captured.get('obj'):
            check(False, '保存发出了 POST/PUT', '表单错误: %s' % errs[:3])
            return
        check(captured.get('code') == 200
              and captured['obj'].get('status') == 'ok',
              '保存响应 ok（HTTP %s）' % captured.get('code'))
        after = api_call('GET', path).get('data')
        check(isinstance(after, dict) and after != {}, '接口回读配置是对象')
        # 幸运100% 的标题落在 extraData.title，box/pachinko 落顶层 title —— 整串找
        check(STAMP in json.dumps(after, ensure_ascii=False),
              '接口回读包含新标题（%s）' % ('extraData.title'
              if 'lucky' in path else 'title'))
        # 还原原配置，保持演示数据干净
        if isinstance(original, dict) and original:
            api_call('POST', path, original)
    finally:
        pg.close()


# ---------------------------------------------------------------- main

def main():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, executable_path=CHROME)
        ctx = b.new_context(viewport={'width': 1600, 'height': 1000})
        try:
            for label, h, path, fills in LIST_CASES:
                run_list_case(ctx, label, h, path, fills)
            for label, h, path, fills in FORM_CASES:
                run_form_case(ctx, label, h, path, fills)
        finally:
            b.close()

    print('\n==== RESULT: %d passed, %d failed ====' % (PASS, len(FAILS)))
    for f in FAILS:
        print(' - ' + f)
    return 0 if not FAILS else 1


if __name__ == '__main__':
    sys.exit(main())
