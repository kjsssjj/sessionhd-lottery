#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VAL-2 —— 真浏览器验证 lottery 族（listdraw）下行帧能否被原站大屏前端消费。

背景（审计报告 docs/LOTTERY-CHAIN-EQUIVALENCE.md §3/§7）：
  两族下行形状**相反**：
    winning 族  status 帧 data = 裸轮次对象（页面读 data.status）
    lottery 族  status 帧 data = dataKey 信封（页面读 data[dataKey.hudong].status，
                toggleStatus 在 output/screen/js/chunk-332ce0cf:1:4130）
  自建 WS 客户端（e2e_lottery*.py）对两者都无感 —— 它们只验字节，不验前端消费。
  2026-12-05 实测：修前发裸对象，原站页面抛
    TypeError: Cannot read properties of undefined (reading 'status')

判据（分层，不混判）：
  A. 页面能连上 /ws/screen/communication 并收到下行帧
  B. 开始后：frame.listdraw.status 的 data 是信封 {listdraw:{status:'i'},
     rosterIdList:[非空]}; 页面按钮出现「停 止」; 无契约错误
  C. 结束后：**无裸 record 广播**（线上实抓 2026-12-05 只有 status(o) 信封，
     没有任何主动推送的 frame.listdraw.record）；信封记录逐条
     rosterId 命中名单行、content 与轮次「名+副名」逐字节一致
     （线上实抓形如 "一等奖 最强"）；中奖名单弹窗真渲染出姓名
     （修前 rosterId=0 弹窗全空白，data/tmp/val2_over.png 有修前实证）
  D. 全程无 JS 契约错误（TypeError/ReferenceError 等）
  ★ 媒体层错误（<audio>/<video> 「no supported sources」）是素材缺口，
    单独观测打印，**不计入**形状判据。
  ★ 名单是否真渲染成名字，取决于 roster 推送（ws_extra.push_roster_lists）；
    不推则页面抽到空对象（不崩但不可用）。

退出码 0=全过 1=断言失败 2=环境不可用（端口/浏览器/playwright 起不来）。
复现（项目纪律：清 PYTHONPATH，别用 PORT=）：
  env -u PYTHONPATH -u VIRTUAL_ENV \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    scripts/verify_lottery_screen.py
临时库 data/tmp/val2_listdraw.db，端口 5221 —— 不碰主库 data/state.db。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sxhd import crypto  # noqa: E402
from capability.lottery_harness import Api  # noqa: E402
from capability.page_checks import (  # noqa: E402
    js_contract_errors, media_layer_errors, wait_http
)

PORT = 5221
BASE = 'http://127.0.0.1:%d' % PORT
TMP = os.path.join(ROOT, 'data', 'tmp')
DB = os.path.join(TMP, 'val2_listdraw.db')
LOG = os.path.join(TMP, 'val2_listdraw_server.log')
PY = sys.executable

# 名单种子：记录里的 rosterId 必须是**名单行 id**，否则大屏
# messageHandler.<cat>.get(rosterId) 查不到 → 中奖名单弹窗全空白。
ROSTERS = os.path.join(ROOT, 'data', 'lottery_listdraw_rosters.json')
SEED_A, SEED_B = 990001, 990002
SEED_BACKUP = None

CHECKS = []


def seed_rosters():
    """把 listdraw 的 text 桶换成两行确定性名单（VAL2甲/乙）。

    ★ 名单文件是主数据（data/ 零跟踪但磁盘上真实在用），必须备份还原；
      若已含 990001 说明另一路验证在跑 —— 退出 2，绝不覆盖。
    """
    global SEED_BACKUP
    with open(ROSTERS, encoding='utf-8') as f:
        SEED_BACKUP = f.read()
    d = json.loads(SEED_BACKUP)
    ids = [r.get('id') for r in (d.get('text') or []) if isinstance(r, dict)]
    if SEED_A in ids:
        raise RuntimeError('名单已被种子化（另一路验证在跑？），拒绝覆盖')
    d['text'] = [
        {'id': SEED_A, 'name': 'VAL2甲', 'weight': 1, 'groupCode': 'default'},
        {'id': SEED_B, 'name': 'VAL2乙', 'weight': 1, 'groupCode': 'default'},
    ]
    with open(ROSTERS, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False)


def restore_rosters():
    if SEED_BACKUP is not None:
        with open(ROSTERS, 'w', encoding='utf-8') as f:
            f.write(SEED_BACKUP)


def check(cond, label, detail=''):
    CHECKS.append((bool(cond), label, detail))
    print(('  ✓ ' if cond else '  ✗ ') + label + ((' | ' + str(detail)[:160]) if detail else ''))


def post(api, path, body=None):
    return api.data('POST', path, json=body or {})



def main():
    os.makedirs(TMP, exist_ok=True)
    for f in (DB,):
        if os.path.exists(f):
            os.remove(f)
    env = dict(os.environ)
    for k in ('PYTHONPATH', 'VIRTUAL_ENV'):
        env.pop(k, None)
    env.update({'HOST': '127.0.0.1', 'SESSIONHD_PORT': str(PORT),
                'SESSIONHD_STATE_DB': DB})
    try:
        seed_rosters()
    except Exception as e:
        print('  ✗ 名单种子化失败（主数据不动）: %s' % e)
        return 2
    log = open(LOG, 'w')
    proc = subprocess.Popen([PY, '-u', os.path.join(ROOT, 'server', 'run.py')],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        if not wait_http(BASE):
            print('  ✗ 服务 30s 未就绪，日志尾部:')
            print(open(LOG).read()[-1500:])
            return 2
        print('[0] 独立服务已就绪 %s（临时库 data/tmp/val2_listdraw.db）' % BASE)
        api = Api(BASE)

        # ── 造数：listdraw 轮次 + 奖品（形状与 e2e_lottery_family 相同）
        # patternCode 取真实图案（/m/materials?hudongCode=listdraw 里的 code）：
        # 后台建轮必然选图案；缺省时大屏 materials 全空，louderBgmAudio() 对空 src
        # 调 play() 产生未捕获 NotSupportedError（2026-12-05 实测定位）。
        rd = post(api, '/m/activity/lottery/listdraw/texts', {
            'name': 'VAL2名单抽奖', 'subName': 'VAL2奖', 'display': '1',
            'duration': 0, 'odds': 1,
            'maxDrawCount': 1, 'repeatDraw': '2', 'num': 2,
            'patternCode': 'listdraw_classics',
            'winningPrizeList': [{'type': 'other', 'prizeName': 'VAL2奖',
                                  'image': '', 'num': 2}]})
        check(rd.get('id'), '[1] 造数：listdraw 轮次已建 id=%s' % rd.get('id'),
              json.dumps(rd, ensure_ascii=False)[:120])

        # ── 真浏览器
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:
            print('  ✗ playwright 不可用: %s' % e)
            return 2

        frames_in = []
        frames_out = []
        ws_urls = []
        page_errors = []
        console_errors = []

        def dec(raw):
            try:
                if raw == 'heart':
                    return {'router': 'heart'}
                return json.loads(crypto.decrypt_text(raw))
            except Exception:
                return {'raw': str(raw)[:120]}

        with sync_playwright() as p:
            try:
                br = p.chromium.launch(headless=True)
            except Exception as e:
                print('  ✗ chromium 起不来: %s' % e)
                return 2
            page = br.new_page(viewport={'width': 1920, 'height': 1080})
            page.on('pageerror', lambda e: page_errors.append(
                str(e) + ' || stack=' + str(getattr(e, 'stack', '') or '')[:900]))
            page.on('console', lambda m: console_errors.append(m.text)
                    if m.type == 'error' else None)

            def on_ws(ws):
                ws_urls.append(ws.url)
                ws.on('framereceived',
                      lambda payload: frames_in.append(dec(payload)))
                ws.on('framesent',
                      lambda payload: frames_out.append(dec(payload)))

            page.on('websocket', on_ws)
            page.goto(BASE + '/screen/#/listdraw',
                      wait_until='domcontentloaded', timeout=30000)
            page.wait_for_timeout(12000)   # 等 app 挂载 + chunk + WS 握手

            txt0 = page.inner_text('body')
            page.screenshot(path=os.path.join(TMP, 'val2_before.png'))
            routers_in = [f.get('router') for f in frames_in]
            routers_out = [f.get('router') for f in frames_out]
            check(ws_urls, '[2] 大屏已建立 WS 连接', ws_urls[0][:100] if ws_urls else '无')
            check(frames_in, '[2] 已收到服务端下行帧 %d 条' % len(frames_in),
                  str(routers_in[:8]))
            print('    [观测] 上行 router: %s' % str(routers_out[:10]))
            print('    [观测] 页面文本前 120 字: %r' % txt0[:120])

            def bus_handlers(tag):
                try:
                    ks = page.evaluate(
                        "() => { const el=document.querySelector('#app')||document.body.firstElementChild;"
                        " const vm=el&&el.__vue__; const bus=vm&&vm.$bus;"
                        " return bus&&bus.eventHandler?Object.keys(bus.eventHandler):null }")
                except Exception as e:
                    ks = 'EVAL_ERR:%s' % e
                print('    [观测] %s $bus.eventHandler 键=%s' % (tag, ks))
                if isinstance(ks, list) and 'listdraw.status' in ks:
                    try:
                        src = page.evaluate(
                            "() => { const el=document.querySelector('#app')||document.body.firstElementChild;"
                            " const vm=el&&el.__vue__; const bus=vm&&vm.$bus;"
                            " const fn=bus&&bus.eventHandler&&bus.eventHandler['listdraw.status'];"
                            " return fn?Function.prototype.toString.call(fn).slice(0,700):null }")
                    except Exception as e:
                        src = 'EVAL_ERR:%s' % e
                    print('    [观测] %s listdraw.status handler 源码: %s' % (tag, src))
                return ks

            bus_handlers('进页后')

            # ── 触发开始（后台兜底端点，等价于大屏点「开始」）
            n0 = len(frames_in)
            post(api, '/m/activity/winning/listdraw/start')
            page.wait_for_timeout(5000)
            new_in = frames_in[n0:]
            txt1 = page.inner_text('body')
            page.screenshot(path=os.path.join(TMP, 'val2_started.png'))
            st = [f for f in new_in
                  if f.get('router') == 'frame.listdraw.status']
            check(st, '[3] 开始后收到 frame.listdraw.status', str([f.get('router') for f in new_in]))
            if st:
                d = (st[-1].get('result') or {}).get('data')
                view = d.get('listdraw') if isinstance(d, dict) else None
                check(isinstance(view, dict) and view.get('status') == 'i',
                      '[3] status 帧 data.listdraw.status == "i"（信封）',
                      str(d)[:160] if isinstance(d, dict) else d)
                ids = d.get('rosterIdList') if isinstance(d, dict) else None
                check(isinstance(ids, list) and len(ids) > 0,
                      '[3] 信封 rosterIdList 非空（%d 个）' % len(ids or []), str(ids)[:80])
            bus_handlers('开始后')
            started_ui = ('停 止' in txt1) or ('停止' in txt1)
            check(started_ui, '[3] 大屏 UI 进入进行中（按钮出现「停止」）',
                  'before=%r after=%r' % (txt0[:40], txt1[:80]))
            check(not js_contract_errors(page_errors),
                  '[3] 开始动作无 JS 契约错误（TypeError/ReferenceError）',
                  str(js_contract_errors(page_errors)[:2]))

            # ── 触发结束（服务端 settle 开奖）
            n1 = len(frames_in)
            post(api, '/m/activity/winning/listdraw/over')
            page.wait_for_timeout(5000)
            new_in2 = frames_in[n1:]
            # 线上实抓（data/tmp/live_listdraw_end2.json）：结束只有 status(o)
            # 信封应答，**没有任何**主动广播的 frame.listdraw.record —— 裸 record
            # 会让原站页面 onRecord(t) 先 hudongOver 一次、信封到达再 unshift
            # 一次（同批记录塞两遍、名单多一页）。带 result 的应答帧不算广播。
            bare = [f for f in new_in2 if f.get('router') == 'frame.listdraw.record'
                    and 'result' not in f]
            check(not bare, '[4] 结束无裸 record 广播（同线上）',
                  str([f.get('router') for f in new_in2]))
            st2 = [f for f in new_in2 if f.get('router') == 'frame.listdraw.status']
            r2 = []
            if st2:
                d2 = (st2[-1].get('result') or {}).get('data') or {}
                v2 = d2.get('listdraw') or {}
                r2 = d2.get('listdrawRecordList')
                check(isinstance(v2, dict) and v2.get('status') == 'o' and isinstance(r2, list),
                      '[4] 结束时 status(o) 信封带 listdrawRecordList（%d 条）'
                      % len(r2 or []), str(d2)[:160])
            check(len(r2 or []) == 2, '[4] 记录恰 2 条（= 抽中人数）',
                  json.dumps(r2, ensure_ascii=False)[:240])
            roster_ids = sorted(x.get('rosterId') for x in (r2 or [])
                                if isinstance(x, dict))
            check(roster_ids == [SEED_A, SEED_B],
                  '[4] 每条记录 rosterId 命中名单行（大屏按它反查姓名）', str(roster_ids))
            want_content = 'VAL2名单抽奖 VAL2奖'
            contents = [x.get('content') for x in (r2 or []) if isinstance(x, dict)]
            check(contents and all(c == want_content for c in contents),
                  '[4] content == 轮次名+副名、逐字节同线上', str(contents))
            check(all(x.get('listdrawId') == rd.get('id') and isinstance(x.get('id'), int)
                      for x in (r2 or []) if isinstance(x, dict)),
                  '[4] 记录 listdrawId == 轮次 id、id 为整数', str(
                      [(x.get('id'), x.get('listdrawId')) for x in (r2 or [])]))
            print('    [观测] page_errors 完整: %s' % str(page_errors)[:1600])
            txt2 = page.inner_text('body')
            page.screenshot(path=os.path.join(TMP, 'val2_over.png'))
            print('    [观测] 结束后文本前 160 字: %r' % txt2[:160])
            # 终局判据：中奖名单弹窗真渲染出姓名（修前 rosterId=0 →
            # messageHandler.get(0)=undefined → 弹窗全空白）
            check('VAL2甲' in txt2 and 'VAL2乙' in txt2,
                  '[5] 中奖名单弹窗渲染出名单姓名（VAL2甲/乙）',
                  '含甲=%s 含乙=%s' % ('VAL2甲' in txt2, 'VAL2乙' in txt2))
            check(not js_contract_errors(page_errors),
                  '[6] 全程无 JS 契约错误（TypeError/ReferenceError）',
                  str(js_contract_errors(page_errors)[:3]))
            media = media_layer_errors(page_errors)
            print('    [观测] 媒体素材层错误 %d 条（不计入形状判据）: %s'
                  % (len(media), str(media[:2])[:200]))
            br.close()

        # ── 汇总
        bad = [c for c in CHECKS if not c[0]]
        print('\n=== VAL-2：%d/%d 通过 ===' % (len(CHECKS) - len(bad), len(CHECKS)))
        if console_errors:
            print('[观测] console.error 前 3 条: %s' % str(console_errors[:3])[:300])
        return 0 if not bad else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        log.close()
        restore_rosters()


if __name__ == '__main__':
    sys.exit(main())
