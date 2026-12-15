# -*- coding: utf-8 -*-
"""admin_ui.py — 后台控件巡检能力：导航/探测/记录三段闭环（一处实现）。

★ 为什么在这里（2026-12-06 迁移）：
  原 `scripts/audit_admin_controls.py` 同时是**可执行脚本**和**被 8 个
  脚本 import 的库**（audit_admin_writes / audit_guarded_fill /
  audit_guarded_nested / audit_admin_list_crud / audit_admin_ui_save /
  audit_admin_btn_scan / verify_activity_links）。「脚本当模块」是一条
  隐式依赖图，E4 度量的正是它。本文件接管全部实现；
  `scripts/audit_admin_controls.py` 变 CLI shim 并 re-export 全部公共
  名字，历史消费方无需同步改动即可继续工作。

原脚本的能力说明（迁前原文，未改一字）：

audit_admin_controls.py — 后台 119 页「交互控件 → API → UI 反馈」三段闭环巡检。

★ 导航必须用「点击左侧菜单」（真实路径）：
  连续给 location.hash 赋值会让 Vue3 在第二次切页时
  卸叀空实例（TypeError: Cannot destructure property 'bum'
  —— 即 unmountComponent 解构 null），页面卡在上一页。
  真实鼠标点击菜单则 100% 正常（实测 8 页连续切换无错）。

对每页：
  · 渲染基线：正文/按钮/下拉/开关/表格行数
  · 下拉探针：点开前 2 个 el-select，断言下拉面板出现、记录选项
  · 保存探针：点「保存/确定/提交」→ 捕获 2.5s 内请求 → 解密断言 status=ok；
              无请求时检查是否有表单校验错误（合理拦截）或成功 toast
  · 添加探针：点「添加/新建/+添加分组」→ 断言出现弹窗或编辑页 → 关闭/返回
  · 删除探针：仅当表格有行时点「删除」→ 断言确认框出现 → 点「取消」
  · 全程记录 console error / API 4xx-5xx / 「加载失败」文案 / 裂图

跳过破坏性按钮：导入/导出/打开大屏幕/重置/清空（点开可能弹文件框/下载/清数据）。

产出 output/admin_controls_audit.json；退出码 0 = 无硬性问题。
用法：
    python3 scripts/audit_admin_controls.py           # 全量 119 页
    python3 scripts/audit_admin_controls.py --only 霸屏,打赏   # 只跑指定页
"""

import argparse
import json
import os
import sys

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = 'http://127.0.0.1:18437'
ADMIN = BASE + '/admin/'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
AUDIT_JSON = os.path.join(ROOT, 'output', 'admin_audit.json')
OUT = os.path.join(ROOT, 'output', 'admin_controls_audit.json')

sys.path.insert(0, ROOT)
from sxhd import crypto  # noqa: E402

API_HINTS = ('/m/', '/auth/', '/weixin/', '/alone/', '/dictionaries',
             '/clientapp', '/screen', '/verifier')
BAD_WORDS = ('请求地址出错', '加载失败', '请求失败', '网络异常', '系统繁忙', '出错了')
SAVE_WORDS = ('保存', '确定', '提交', '完成')
ADD_WORDS = ('添加', '新建', '创建')
SKIP_WORDS = ('导入', '导出', '打开大屏幕', '重置', '清空', '取消', '返回',
              '删除', '批量', '上一页', '下一页', '登录', '退出')

# 左侧菜单全量（与 audit_admin_pages.py 一致）：父项 -> 子项
MENU = [
    ('活动设置', ['活动概览', '基础信息', '活动链接', '活动分享',
                '签到设置', '数据展示', '数据过滤', '数据推送']),
    ('用户管理', ['用户列表', '签到分组', '自定义分组', '互动分组', '中奖名单']),
    ('活动开场', ['背景&音乐', '头像边框', '漫画头像', '签名墙', '启动仪式',
                '倒计时', '签到簿', '我的奖品', '签到有礼']),
    ('品牌形象', ['年会签到', '签到树', '聚光魔方', 'Logo签到', '3D签到',
                '区域签到', '马赛克签到', '签到欢迎页', '版权信息']),
    ('互动消息', ['霸屏', '打赏', '抢红包', '弹幕', '超级弹幕', '赞赞赞',
                '消息上墙', '虚拟角色', '消息记录']),
    ('红包奖品', ['锦鲤附体', '摇大奖', '红包雨', '刮刮乐', '语音夺宝',
                '欢乐淘宝', '码上有礼', '恭喜发财', '红包总榜']),
    ('幸运抽奖', ['跑马灯', '滚动头像', '昵称抽奖', '摇奖机', '名单抽奖', '排座抽奖',
                '弹幕抽奖', '炫光抽奖', '3D抽奖', '经典抽奖', '照片抽奖', '祝福抽奖',
                '押宝抽奖', '福利抽奖', '幸运100%', '奖券抽奖', '开盲盒', '弹珠机']),
    ('趣味游戏', ['答题闯关', '欢乐棋牌', '抢歌游戏', '摇一摇',
                '横版摇一摇', '竖版摇一摇', '数钱', '左右点击', '左右滑屏', '滑屏转圈',
                '眼疾手快', '拔河', '好运狂犇', '点亮Logo', '射击游戏', '切切乐',
                '敲敲乐', '跳跳乐', '拼图', '节奏大师', '积分游戏',
                '对抗竞技', '淘汰赛', '积分赛', '聚宝盆']),
    ('投票评选', ['现场投票', '评委评分', '业绩目标', '观点PK', '表决']),
    ('其他功能', ['你演我猜', '位置限制', '活动流程', '图片墙', '对对碰', '提问墙',
                '留言墙', '活动直播', '活动微站', '美梦成真', '嘉宾展示', '电子签约',
                '订货会', '拍卖会', '抢答', '祝福锦鲤', '颁奖典礼']),
    ('我的账户', ['账户明细', '发票', '授权应用', '个人信息', '修改密码']),
]


def norm(s):
    return ''.join((s or '').split())


def is_api(url):
    return any(h in url for h in API_HINTS)


def dec_resp(raw):
    """解密响应信封。

    ★ /m/* 的响应是**合法 JSON 字符串** `"«cipher»"`（线上字节形态，见
      serve_shim._ENCRYPT_PREFIXES）：json.loads 先拿到的是 str，还要再解一层。
      不剥这层会把所有加密接口的写请求误报成 `status=ok: None`。
    """
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except Exception:
        try:
            obj = json.loads(crypto.decrypt_text(raw))
        except Exception:
            return {}
    if isinstance(obj, str):
        try:
            obj = json.loads(crypto.decrypt_text(obj))
        except Exception:
            return {}
    return obj


def _is_placeholder(path):
    """App 拼出来的占位 URL（/admin/null、//get）—— 线上同样 404，不算缺陷。"""
    p = path.split('?', 1)[0]
    return '/undefined' in p or '/null' in p or p.startswith('//')


class Recorder:
    """收集某页期间的 API 请求/响应。"""

    def __init__(self):
        self.events = []
        self.bad = []          # 非 API 的 4xx/5xx（静态资源/图片/字体）

    def clear(self):
        self.events.clear()
        self.bad.clear()

    def on_response(self, r):
        try:
            u = r.url
            if '18437' not in u:
                return
            path = u.split('18437', 1)[-1]
            if r.status >= 400 and not is_api(path) \
                    and not _is_placeholder(path):
                self.bad.append('%s %s' % (r.status, path.split('?')[0]))
            if not is_api(path):
                return
            item = {'m': r.request.method, 'path': path.split('?')[0],
                    'code': r.status}
            if r.request.method in ('POST', 'PUT', 'DELETE'):
                try:
                    body = r.text()
                except Exception:
                    body = ''
                obj = dec_resp(body)
                if isinstance(obj, dict):
                    item['status'] = obj.get('status')
                    item['msg'] = (obj.get('message') or '')[:60]
            self.events.append(item)
        except Exception:
            pass

    def writes(self):
        return [e for e in self.events if e['m'] in ('POST', 'PUT', 'DELETE')]

    def fails(self):
        return [e for e in self.events if e['code'] >= 400]


def btn_texts(pg):
    try:
        return pg.eval_on_selector_all(
            'button, .el-button',
            'els=>[...new Set(els.map(e=>(e.innerText||"").trim())'
            '.filter(Boolean))]')
    except Exception:
        return []


def click_btn(pg, text):
    """按原始文本点按钮；中文插字空格用 norm 匹配。"""
    try:
        loc = pg.get_by_role('button', name=text, exact=True)
        if loc.count():
            loc.first.click(timeout=4000, force=True)
            return True
    except Exception:
        pass
    try:
        cand = [b for b in btn_texts(pg) if norm(b) == norm(text)]
        if cand:
            pg.get_by_role('button', name=cand[0], exact=True).first \
                .click(timeout=4000, force=True)
            return True
    except Exception:
        pass
    return False


def probe_selects(pg):
    out = []
    try:
        n = min(pg.locator('.el-select').count(), 2)
    except Exception:
        return out
    for i in range(n):
        try:
            el = pg.locator('.el-select').nth(i)
            # 远程搜索型选择器（如「互动功能名称」）：点开只出输入框，
            # 输入后才拉候选项 —— 无下拉面板属预期，不算缺陷。
            filterable = el.locator('.el-select__input').count() > 0
            el.click(timeout=3000, force=True)
            pg.wait_for_timeout(700)
            opts = pg.eval_on_selector_all(
                '.el-select-dropdown__item:visible',
                'e=>e.map(x=>(x.innerText||"").trim()).slice(0,30)')
            box = pg.eval_on_selector_all(
                '.el-select-dropdown:visible', 'e=>e.length')
            out.append({'i': i, 'open': bool(box), 'options': len(opts),
                        'filterable': filterable, 'sample': opts[:3]})
        except Exception as e:
            out.append({'i': i, 'open': False, 'error': str(e)[:80]})
        try:
            pg.keyboard.press('Escape')
            pg.wait_for_timeout(250)
        except Exception:
            pass
    return out


def page_state(pg):
    body = pg.inner_text('body')
    return {
        'badText': [w for w in BAD_WORDS if w in body],
        'buttons': btn_texts(pg)[:20],
        'rows': pg.eval_on_selector_all('.el-table__row', 'e=>e.length'),
        'inputs': pg.eval_on_selector_all('input', 'e=>e.length'),
        'selects': pg.eval_on_selector_all('.el-select', 'e=>e.length'),
        'switches': pg.eval_on_selector_all('.el-switch', 'e=>e.length'),
        'tabs': pg.eval_on_selector_all('.el-tabs__item', 'e=>e.length'),
        'textLen': len(body),
    }


def click_menu(pg, parent, child):
    """点父菜单 -> 点子菜单（真实鼠标路径）。返回是否点击成功。

    ★ 二次点击已展开的父菜单会把它收起，导致子菜单不可见 → 点击失败。
      所以先尝试“子菜单已可见就直接点”，不行再展开父菜单。
    """
    nav = pg.locator('aside')
    try:
        loc = nav.get_by_text(child, exact=True).first
        if loc.is_visible():
            loc.click(timeout=4000)
            pg.wait_for_timeout(2600)
            return True
    except Exception:
        pass
    try:
        nav.get_by_text(parent, exact=True).first.click(timeout=6000)
        pg.wait_for_timeout(900)
        nav.get_by_text(child, exact=True).first.click(timeout=6000)
        pg.wait_for_timeout(2600)
        return True
    except Exception:
        return False


def back_to(pg, parent, child):
    """从弹窗/编辑页出逃：优先 history.back，不行则重点菜单。"""
    try:
        pg.go_back()
        pg.wait_for_timeout(2200)
        return True
    except Exception:
        return click_menu(pg, parent, child)


def probe_page(pg, rec, name, parent, child):
    """当前已由菜单点击进入目标页；本函数只做控件探针，不负责导航。"""
    rec.clear()
    issues = []
    st = page_state(pg)
    cur_hash = pg.evaluate('location.hash')

    # ① 下拉探针
    st['selectProbes'] = probe_selects(pg)
    for s in st['selectProbes']:
        if not s.get('open') and not s.get('error') \
                and not s.get('filterable'):
            issues.append('下拉#%d 点击后面板未出现' % s['i'])

    # ② 保存探针
    save_btn = None
    for b in st['buttons']:
        if norm(b) in SAVE_WORDS and norm(b) not in SKIP_WORDS:
            save_btn = b
            break
    if save_btn:
        rec.clear()
        clicked = click_btn(pg, save_btn)
        pg.wait_for_timeout(2400)
        errors = pg.eval_on_selector_all(
            '.el-form-item__error',
            'e=>e.map(x=>(x.innerText||"").trim()).slice(0,5)')
        toasts = pg.eval_on_selector_all(
            '.el-message', 'e=>e.map(x=>(x.innerText||"").trim()).slice(0,3)')
        writes = rec.writes()
        ok = [w for w in writes if w.get('status') == 'ok']
        st['save'] = {'clicked': clicked, 'writes': writes[:4],
                      'ok': len(ok), 'errors': errors, 'toasts': toasts}
        if clicked and not writes and not errors:
            issues.append('保存按钮点击后无请求也无校验提示')
        if writes and not ok and not errors:
            issues.append('保存请求未返回 status=ok: %s'
                          % (writes[0].get('status'),))
        if errors:
            # 有校验拦截 = 正常行为，只作记录
            st['save']['guarded'] = True
        # 保存可能留在原页或跳走，回原页继续
        if pg.evaluate('location.hash') != cur_hash:
            st['afterSaveUrl'] = pg.evaluate('location.hash')
            back_to(pg, parent, child)
    else:
        st['save'] = None

    # ③ 添加探针
    add_btn = None
    for b in st.get('buttons') or btn_texts(pg):
        nb = norm(b)
        if nb in ('添加分组', '添加轮次', '添加', '新建', '创建') or \
                nb.startswith('+添加') or nb.startswith('添加'):
            add_btn = b
            break
    if add_btn:
        rec.clear()
        # ★ 有些「添加」是在当前页往表格里追加一行（如霸屏价格/赞赞赞图片），
        #   既不弹窗也不跳路由。所以除了弹窗/跳转，还要看表格行数是否增加。
        rows_before = pg.eval_on_selector_all('.el-table__row', 'e=>e.length')
        # 有些列表不是 el-table（如霸屏价格表是自绘卡片行）——拿输入框数当第二信号
        ins_before = pg.eval_on_selector_all('input,textarea', 'e=>e.length')
        html_before = pg.evaluate('document.body.innerHTML.length')
        clicked = click_btn(pg, add_btn)
        pg.wait_for_timeout(2200)
        dlg = pg.eval_on_selector_all(
            '.el-dialog:visible, .el-overlay-dialog:visible, .el-drawer:visible',
            'e=>e.length')
        rows_after = pg.eval_on_selector_all('.el-table__row', 'e=>e.length')
        ins_after = pg.eval_on_selector_all('input,textarea', 'e=>e.length')
        html_after = pg.evaluate('document.body.innerHTML.length')
        hash_changed = 'edit' in pg.evaluate('location.hash')
        st['add'] = {'clicked': clicked, 'dialog': dlg,
                     'hash': pg.evaluate('location.hash'),
                     'rowsBefore': rows_before, 'rowsAfter': rows_after,
                     'inputsBefore': ins_before, 'inputsAfter': ins_after,
                     'htmlDelta': html_after - html_before,
                     'navigated': hash_changed}
        # 第三信号：DOM 大幅增长（弹窗/卡片行渲染）——整合在 body 上的弹窗
        # 可能不匹配 .el-dialog 选择器，实测淘汰赛 div 增长 7206。
        grew = rows_after > rows_before or ins_after > ins_before \
            or (html_after - html_before) > 400
        if clicked and not dlg and not hash_changed and not grew:
            issues.append('「%s」点击后无弹窗/无跳转/无新增行' % add_btn)
        # 清理：关弹窗 / 返回
        try:
            if dlg:
                pg.locator('.el-dialog:visible button:has-text("取消")') \
                    .first.click(timeout=2500, force=True)
        except Exception:
            try:
                pg.keyboard.press('Escape')
            except Exception:
                pass
        if hash_changed:
            back_to(pg, parent, child)

    # ④ 删除探针（仅表格有行时，点后取消）
    if st['rows'] > 0:
        try:
            del_loc = pg.locator(
                '.el-table__row button:has-text("删除"), '
                '.el-table__row .el-button:has-text("删除")')
            if del_loc.count():
                del_loc.first.click(timeout=3000, force=True)
                pg.wait_for_timeout(1200)
                confirms = pg.eval_on_selector_all(
                    '.el-message-box:visible, .el-dialog:visible',
                    'e=>e.length')
                st['deleteProbe'] = {'confirmShown': bool(confirms)}
                if not confirms:
                    issues.append('删除点击后无确认框')
                else:
                    pg.locator(
                        '.el-message-box:visible button:has-text("取消"), '
                        '.el-dialog:visible button:has-text("取消")') \
                        .first.click(timeout=2500, force=True)
            else:
                st['deleteProbe'] = {'button': False}
        except Exception as e:
            st['deleteProbe'] = {'error': str(e)[:80]}

    # ⑤ 页级问题
    if st['badText']:
        issues.append('失败文案: %s' % st['badText'])
    fails = rec.fails()
    if fails:
        issues.append('HTTP 失败: %s' % ['%s %s %s' % (f['code'], f['m'],
                                                     f['path'])
                                        for f in fails[:3]])
    st.update({'name': name, 'hash': cur_hash,
               'apiFails': fails[:6], 'staticFails': rec.bad[:6],
               'apiWrites': rec.writes()[:8], 'issues': issues})
    if rec.bad:
        issues.append('资源 404: %s' % rec.bad[:3])
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='')
    ap.add_argument('--limit', type=int, default=0)
    args = ap.parse_args()

    rows = []
    for parent, children in MENU:
        for child in children:
            name = '%s/%s' % (parent, child)
            if args.only:
                keys = [k for k in args.only.split(',') if k]
                if not any(k in name for k in keys):
                    continue
            rows.append((name, parent, child))
    if args.limit:
        rows = rows[:args.limit]

    results = []
    rec = Recorder()
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, executable_path=CHROME)
        ctx = b.new_context(viewport={'width': 1600, 'height': 1000})
        pg = ctx.new_page()
        state = {'errs': []}
        def _on_console(m):
            if m.type != 'error':
                return
            loc = ''
            try:
                loc = (m.location or {}).get('url', '') or ''
            except Exception:
                pass
            state['errs'].append((m.text[:150] + (' @' + loc[:120] if loc else '')))

        pg.on('response', rec.on_response)
        pg.on('console', _on_console)
        pg.goto(ADMIN, wait_until='domcontentloaded', timeout=30000)
        pg.wait_for_timeout(5000)
        last_parent = None
        for i, (name, parent, child) in enumerate(rows, 1):
            state['errs'].clear()
            if not click_menu(pg, parent, child):
                results.append({'name': name, 'fatal': '菜单点击失败',
                                'issues': ['菜单点击失败']})
                print('✗ [%d/%d] %s 菜单点击失败' % (i, len(rows), name),
                      flush=True)
                continue
            st = probe_page(pg, rec, name, parent, child)
            st['console'] = state['errs'][:3]
            if st['console']:
                real = [c for c in st['console']
                        if 'favicon' not in c]
                if real:
                    st['issues'].append('console error: %s' % real[0][:120])
            results.append(st)
            mark = '✗' if st.get('issues') else '✓'
            print('%s [%d/%d] %s %s' % (mark, i, len(rows), name,
                                        (st.get('issues') or [''])[0][:90]
                                        if st.get('issues') else ''), flush=True)
        b.close()

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(results, open(OUT, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    bad = [r for r in results if r.get('issues') or r.get('fatal')]
    print('\n巡检页面: %d  有问题: %d' % (len(results), len(bad)))
    for r in bad:
        print('- %s' % r['name'])
        for it in (r.get('issues') or [])[:4]:
            print('    %s' % it)
    empty_sel = [r for r in results
                 if any(s.get('open') and s.get('options') == 0
                        for s in (r.get('selectProbes') or []))]
    print('下拉面板可开且选项为空的页: %d %s'
          % (len(empty_sel), [r['name'] for r in empty_sel][:10]))
    print('明细:', OUT)
    return 0 if not bad else 1


