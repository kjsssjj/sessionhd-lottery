#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_winning_pages.py —— winning 族 8 页面真浏览器形状验证（VAL-4）。

背景：winning 族（rain/dice/scratch/voice/hunter/scan/firework/shake）此前只有
e2e_play_family 覆盖 rain/shake/avatar 三条 WS 链路，且**不打开大屏页面** ——
「帧对了」不等于「页面不崩」。本探针对 8 页逐一真开浏览器。

每页同一流程（与 VAL-3 lottery 同骨架，winning 裸对象契约）：
  ① POST /m/activity/winning/<plural> 建轮（odds=1、库存 2）
  → ② 真实嘉宾 WS（/ws/winning?hudongCode=<cat>）发 winning.join.enter 进池 3 人
  → ③ 打开 /screen/#/<cat> 等挂载 + 补一次窗口 resize（画布初始化依赖 $resize）
  → ④ POST /m/activity/winning/<cat>/start → 断言 status 帧形状
  → ⑤ 真实嘉宾 WS 发 join 抽奖 → 断言 join.result status=100（造出真实记录）
  → ⑥ POST /m/activity/winning/<cat>/over → 断言 record 数组 + status(o)
  → ⑦ DELETE 轮次
判据（每页 9 条）：
  W1 建轮成功（id 非空）
  W2 参与池 ≥3 人（真实 guest WS 进池并回读）
  W3 页面上行帧非空（WS 已连）
  W4 开始后收到 frame.<cat>.status
  W5 **裸对象**契约：data.status=='i'（winning 族不套信封；给裸版套信封是 bug）
  W6 嘉宾抽奖 join.result status=='100'（真实记录已落库，后续 record 判据才严格）
  W7 结束后收到 frame.<cat>.record 且 data 是非空数组（有真中奖人）
  W8 结束 status 帧 data.status=='o'
  W9 全程无 JS 契约错误（TypeError/ReferenceError/is not a function/Cannot read）
反例（现在会失败的具体例子）：
  - status 帧给 winning 族套信封 -> W5 失败（页面读 data.status 得 undefined）；
  - over 不广播 record / 广播对象而非数组 -> W7 失败；
  - 大屏页缺 chunk 或配置接线断 -> W3/W9 失败；
  - 抽奖判定被改坏 -> W6 失败。
分层：本判据查**页面 + 帧 + 落库记录**三层闭环；视觉动效等价不在本层。
退出码 0=全过 1=有断言失败 2=环境不可用。
复现：
  env -u PYTHONPATH -u VIRTUAL_ENV \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    scripts/verify_winning_pages.py            # 全部 8 页
    ... scripts/verify_winning_pages.py --only rain,shake
脚本拒绝覆盖既有 DB / 日志 / 测试数据目录；默认创建唯一 /tmp 路径。
缺少 output/screen 时在启动服务前返回 2，不接触项目数据。
"""
import argparse
import json
import os
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from capability.lottery_harness import (  # noqa: E402
    Api, pick_port, spawn_server, tail_log,
)
from capability.page_checks import (  # noqa: E402
    RESULTS, SEEN, check, note, js_contract_errors, media_layer_errors,
    wait_http, dec
)
from capability.winning_harness import (  # noqa: E402
    round_payload, wait_until, seed_participants, draw_once
)

# (route, cat, 建轮 base)；start/over 用单数 /m/activity/winning/<cat>/start|over
PAGES = [
    ('rain', 'rain', '/m/activity/winning/rains'),
    ('dice', 'dice', '/m/activity/winning/dices'),
    ('scratch', 'scratch', '/m/activity/winning/scratchs'),
    ('voice', 'voice', '/m/activity/winning/voices'),
    ('hunter', 'hunter', '/m/activity/winning/hunters'),
    ('scan', 'scan', '/m/activity/winning/scans'),
    ('firework', 'firework', '/m/activity/winning/fireworks'),
    ('shake', 'shake', '/m/activity/winning/shakes'),
]



def payload(cat):
    """与 VAL-3 同构：odds=1 保中、库存 2、num=2 让第二人也有奖（本页只抽 1 人）。"""
    return round_payload(cat, 'VAL4-%s' % cat)


def run_page(br, api, base, ws_base, route, cat, build_base):
    page_errors = []
    frames_in = []
    frames_out = []

    def on_ws(ws):
        ws.on('framereceived', lambda payload: frames_in.append(dec(payload)))
        ws.on('framesent', lambda payload: frames_out.append(dec(payload)))

    page = br.new_page(viewport={'width': 1280, 'height': 720})
    page.on('pageerror', lambda e: page_errors.append(
        str(e) + ' || stack=' + str(getattr(e, 'stack', '') or '')[:600]))
    page.on('websocket', on_ws)

    rid = None
    try:
        rd = api.data('POST', build_base, json=payload(cat))
        rid = rd.get('id')
        check(rid, route, '[W1] 造数：轮次已建 id=%s' % rid,
              json.dumps(rd, ensure_ascii=False)[:100])

        pool = seed_participants(ws_base, cat, prefix='val4-')
        check(len(pool) >= 3, route, '[W2] 参与池：%d 人（真实 guest WS 进池）'
              % len(pool), str([g.get('name') for g in pool[:4]])[:120])

        page.goto(base + '/screen/#/' + route,
                  wait_until='domcontentloaded', timeout=30000)
        # 挂载 + chunk + WS 握手：轮询上行帧（WS 连通即 W3 判据；超时也继续，让 W3 红）
        wait_until(page, lambda: bool(frames_out), 30000)
        # 画布初始化挂 $resize（仅 window resize 触发）——补一次真实窗口调整
        page.set_viewport_size({'width': 1280, 'height': 721})
        page.wait_for_timeout(1500)

        ups = [f.get('router') or '' for f in frames_out]
        check(bool(frames_out), route,
              '[W3] 页面上行帧 %d 条（WS 已连）' % len(frames_out),
              str(ups[:8])[:120])

        page.wait_for_timeout(500)
        n0 = len(frames_in)
        api.data('POST', '/m/activity/winning/%s/start' % cat)
        status_router = 'frame.%s.status' % cat
        wait_until(page, lambda: any(f.get('router') == status_router
                                     for f in frames_in[n0:]), 15000)
        new_in = frames_in[n0:]
        st = [f for f in new_in
              if f.get('router') == 'frame.%s.status' % cat]
        check(bool(st), route, '[W4] 开始后收到 frame.%s.status' % cat,
              str([f.get('router') for f in new_in])[:140])
        if st:
            d = (st[-1].get('result') or {}).get('data')
            ok_shape = isinstance(d, dict) and d.get('status') == 'i'
            check(ok_shape, route, '[W5] 裸对象契约 data.status=i（不套信封）',
                  json.dumps(d, ensure_ascii=False)[:160]
                  if isinstance(d, dict) else str(d)[:80])

        check(not js_contract_errors(page_errors), route,
              '[W6] 开始动作无 JS 契约错误',
              str(js_contract_errors(page_errors)[:2])[:160])

        status, data = draw_once(ws_base, cat, 'val4-%s-winner' % cat)
        check(status == '100', route,
              '[W7] 嘉宾真抽奖 status=%s（造出真实中奖记录）' % status,
              json.dumps(data, ensure_ascii=False)[:140] if data else '')

        n1 = len(frames_in)
        api.data('POST', '/m/activity/winning/%s/over' % cat)
        rec_router = 'frame.%s.record' % cat
        wait_until(page, lambda: any(f.get('router') == rec_router
                                     for f in frames_in[n1:]), 15000)
        new_in2 = frames_in[n1:]
        rec = [f for f in new_in2
               if f.get('router') == 'frame.%s.record' % cat]
        check(bool(rec), route, '[W8] 结束后收到 frame.%s.record' % cat,
              str([f.get('router') for f in new_in2])[:140])
        if rec:
            dr = (rec[-1].get('result') or {}).get('data')
            check(isinstance(dr, list) and len(dr) >= 1, route,
                  '[W8] record 是非空数组（真中奖人）',
                  ('len=%d' % len(dr)) if isinstance(dr, list)
                  else type(dr).__name__)
        st2 = [f for f in new_in2
               if f.get('router') == 'frame.%s.status' % cat]
        if st2:
            d2 = (st2[-1].get('result') or {}).get('data') or {}
            check(isinstance(d2, dict) and d2.get('status') == 'o', route,
                  '[W8] 结束裸版 status=o',
                  json.dumps(d2, ensure_ascii=False)[:160])
        check(not js_contract_errors(page_errors), route,
              '[W9] 全程无 JS 契约错误',
              str(js_contract_errors(page_errors)[:3])[:200])
        m = media_layer_errors(page_errors)
        if m:
            note(route, '媒体素材层错误 %d 条（不计入契约判据）' % len(m))
    except Exception as e:
        check(False, route, '[!] 本页异常中止',
              '%s: %s' % (type(e).__name__, str(e)[:140]))
    finally:
        if rid:
            try:
                api.data('DELETE', build_base, json={'id': rid})
            except Exception as e:
                note(cat, '清理轮次失败: %s' % e)
        try:
            page.close()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', help='逗号分隔的 route 子集（如 rain,shake）')
    ap.add_argument('--db-path', help='独立 SQLite 路径，必须不存在')
    ap.add_argument('--log-path', help='独立日志路径，必须不存在')
    ap.add_argument('--port', type=int, default=5223)
    args = ap.parse_args()
    todo = PAGES
    if args.only:
        want = {s.strip() for s in args.only.split(',') if s.strip()}
        todo = [p for p in PAGES if p[0] in want]

    if not os.path.isdir(os.path.join(ROOT, 'output', 'screen')):
        print('  ✗ 缺少 output/screen 静态产物；未启动服务或写入数据')
        return 2
    tag = uuid.uuid4().hex[:8]
    db_path = os.path.abspath(
        args.db_path or '/tmp/sessionhd-winning-pages-%s.db' % tag)
    log_path = os.path.abspath(args.log_path or db_path + '.log')
    port = pick_port(args.port)
    base = 'http://127.0.0.1:%d' % port
    ws_base = 'ws://127.0.0.1:%d' % port
    proc = log = None
    try:
        proc, log = spawn_server(port, db_path, log_path)
        if not wait_http(base):
            print('  ✗ 服务 30s 未就绪，日志尾部:')
            print(tail_log(log_path))
            return 2
        print('[0] 独立服务已就绪 %s（数据库 %s），共 %d 页'
              % (base, db_path, len(todo)))
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:
            print('  ✗ playwright 不可用: %s' % e)
            return 2
        api = Api(base)
        with sync_playwright() as p:
            try:
                br = p.chromium.launch(headless=True)
            except Exception as e:
                print('  ✗ chromium 起不来: %s' % e)
                return 2
            for route, cat, build_base in todo:
                print('\n── /%s（cat=%s） ──' % (route, cat))
                run_page(br, api, base, ws_base, route, cat, build_base)
            br.close()

        bad = [r for r in RESULTS if not r[1]]
        print('\n=== VAL-4：%d/%d 通过，%d 页 ==='
              % (len(RESULTS) - len(bad), len(RESULTS), len(todo)))
        if SEEN:
            print('--- 观测发现 %d 条 ---' % len(SEEN))
            for s in SEEN:
                print('  · ' + s)
        if bad:
            print('--- 失败 %d 条 ---' % len(bad))
            for r in bad:
                print('  ✗ [%s] %s | %s' % (r[0], r[2], r[3]))
        return 0 if not bad else 1
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        if log:
            log.close()


if __name__ == '__main__':
    sys.exit(main())
