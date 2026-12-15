#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_lottery_pages.py —— lottery 族**全页面**真浏览器形状验证（VAL-3）。

背景：VAL-2（scripts/verify_lottery_screen.py）只证了 `/screen/#/listdraw` 一页。
但 lottery 族有 15 个 category，dataKey 契约分 5 套（见 ws_extra `_ENVELOPE`），
且 lotdraw/welfare 是**裸对象**页面 —— 任何一套键名写错，对应页面就会
`TypeError: Cannot read properties of undefined (reading 'status')`（VAL-2 实证）。

本探针逐页（共 15 页）做同一件事：
  ① 造一个真轮次（POST <base>）→ ② 打开 `/screen/#/<route>` 等挂载
  → ③ 后台触发开始 → 断言 status 帧形状与页面无 TypeError
  → ④ 触发结束 → 断言 record 是数组 + status(o) 形状 → ⑤ 清理轮次
判据（每页 10 条，编号随 run_page 打印）：
  C1 页面上行帧里出现 `frame.<code>.`（WS 已连、页面已发请求）
  C2 开始后收到 `frame.<code>.status`
  C3 形状：信封类 `data[<key>].status=='i'` 且 `<idKey>` 是数组；
         裸版 `data.status=='i'`（**给裸版套信封同样是 bug**，这里正向回归）
  C4 本页无 JS 契约错误（TypeError/ReferenceError/…）
  C5 结束形状：信封类**无裸 record 广播**（线上实抓 2026-12-05：结束只推
     status(o) 信封，裸 record 会让页面把同一批记录消费两遍——onRecord
     先塞一遍、hudongOver 再 unshift 一遍）；裸版（lotdraw/welfare）仍推
     `frame.<code>.record`，data 是数组
  C6 结束 status 帧形状：status=='o'，信封类带 `<recordKey>` 列表
★ 真浏览器层的前置：luckydraw 组画布只在 `$resize` 回调里初始化（`index.js` 里
  `$resize` **仅在 window resize 时触发**，260ms 防抖），headless 直开页面从不
  resize → `baseBox` 不建 → 结束必抛 `mainSnake.destroy is not a function`
  （lamp 实测 2026-12-05，与信封契约无关）。故每页等挂载后**补一次窗口
  resize**，模拟真实大屏窗口被打开/调整。
★ 页面实际发的 code 与路由名不符时记为「发现」（不是默认等价）。
★ 个别页内层组件由 `patternCode` 选择：缺省时 computed 返回 undefined →
  内层不渲染 → 结束时 `$refs` 为空抛 TypeError（avatar/three 实测 2026-12-05）。
  故建轮 payload 按页带 patternCode（见 PATTERN_CODES）。
★ 两个「真实活动前置」用真实接口造数，不在空库上硬跑：
  · 参与者池 —— 真实活动点开始前嘉宾已扫码进池；空池时 blessdraw 的
    `start([])` 早退不建 yoyoTween，结束 `over()` 无条件 `yoyoTween.stop()`
    必抛 TypeError（原站同版 JS 同样会崩，2026-12-05 VAL-3 实测）。
    本脚本用 guest WS `/ws/winning?hudongCode=<cat>` 发 `winning.join.enter`
    造 3 人（与手机端完全同链路：ws_winning -> ls.pool_join），再用大屏
    `frame.<cat>.entry.list` 回读池子人数（造不上就单独判失败，不冒充页面错）。
  · 照片名册 —— photodraw 的 `photodrawDetailIdList` 来自 photo 名册桶；
    空桶 → `players=[]` → `players[NaN].photo` 抛 TypeError（实测）。
    开跑前用真实后台接口 POST `/m/activity/lottery/listdraw/photo/rosters`
    导 2 行（mobile=大屏内置占位图），写入独立测试数据目录并保留。
★ 媒体层错误单独观测，不计入契约判据（层次分开，见 VAL-2）。
退出码 0=全过 1=有断言失败 2=环境不可用。
复现：
  env -u PYTHONPATH -u VIRTUAL_ENV \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    scripts/verify_lottery_pages.py            # 全部 15 页
    ... scripts/verify_lottery_pages.py --only listdraw,seatdraw
脚本拒绝覆盖既有 DB / 日志 / 测试数据目录；默认创建唯一 /tmp 路径。
缺少 output/screen 时在启动服务前返回 2，不接触项目数据。
"""
import argparse
import json
import os
import re
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from capability.lottery_harness import (  # noqa: E402
    Api, WS, pick_port, spawn_server, tail_log,
)
from capability.page_checks import (  # noqa: E402
    RESULTS, SEEN, check, note, js_contract_errors, media_layer_errors,
    wait_http, dec
)

BASE = ''
WS_BASE = ''
# 大屏内置照片占位图（本地产物实测 200）：照片名册行的 mobile 即照片地址
PHOTO_PLACEHOLDER = ('/screen/cdn-res/yjhdv3/20241203/'
                     '1f7b97cd19f04574bc75ed83ed207d88.png')
# (route, cat, 建轮 base, 信封 key 或 None=裸版)
PAGES = [
    ('lamp', 'lamp', '/m/activity/lottery/lamps', 'luckydraw'),
    ('avatar', 'avatar', '/m/activity/lottery/avatars', 'luckydraw'),
    ('name', 'name', '/m/activity/lottery/names', 'luckydraw'),
    ('tiger', 'tiger', '/m/activity/lottery/tigers', 'luckydraw'),
    ('tornado', 'tornado', '/m/activity/lottery/tornados', 'luckydraw'),
    ('three', 'three', '/m/activity/lottery/threes', 'luckydraw'),
    ('single', 'single', '/m/activity/lottery/singles', 'luckydraw'),
    ('blessdraw', 'blessdraw', '/m/activity/lottery/blessdraws', 'luckydraw'),
    ('danmaku', 'danmaku', '/m/activity/lottery/danmakus', 'luckydraw'),
    ('listdraw', 'listdraw', '/m/activity/lottery/listdraw/texts', 'listdraw'),
    ('seatdraw', 'seatdraw', '/m/activity/lottery/listdraw/seats', 'listdraw'),
    ('photodraw', 'photodraw', '/m/activity/lottery/photodraws', 'photodraw'),
    ('ticketdraw', 'ticketdraw', '/m/activity/lottery/ticketdraws', 'ticketdraw'),
    ('lotdraw', 'lotdraw', '/m/activity/lottery/lotdraws', None),
    ('welfare', 'welfare', '/m/activity/lottery/welfares', None),
]

# 信封类各 cat 的 idList / recordList 键名（与 ws_extra._ENVELOPE 同步维护）
ID_KEYS = {
    'listdraw': 'rosterIdList', 'seatdraw': 'rosterIdList',
    'photodraw': 'photodrawDetailIdList', 'ticketdraw': 'ticketIdList',
    'danmaku': 'messageIdList',
}
REC_KEYS = {
    'listdraw': 'listdrawRecordList', 'seatdraw': 'listdrawRecordList',
    'photodraw': 'guestWinningRecordList', 'ticketdraw': 'guestWinningRecordList',
    'danmaku': 'guestWinningRecordList',
}
LUCKYDRAW_ID = 'guestIdList'
LUCKYDRAW_REC = 'guestWinningRecordList'



def payload(cat):
    body = {'name': 'VAL3-%s' % cat, 'display': '1', 'duration': 0, 'odds': 1,
            'maxDrawCount': 1, 'repeatDraw': '2', 'num': 2,
            'winningPrizeList': [{'type': 'other', 'prizeName': 'VAL3奖',
                                  'image': '', 'num': 2}]}
    if cat in PATTERN_CODES:
        body['patternCode'] = PATTERN_CODES[cat]
    return body


# 内层组件按 patternCode 选择的页面（存档/总表里的真实图案 code，非编造）：
#   avatar  —— `avatarComponent` computed 按 patternCode 匹配图案，空则 undefined
#   three   —— 像素图内层（logo.get → loadCompleted → drawInit → init）
#   listdraw —— 缺省时 materials 全空（无 bgm/bg），louderBgmAudio() 对空 src
#              调 play() 产生未捕获 NotSupportedError（2026-12-05 实测）
PATTERN_CODES = {'avatar': 'avatar_concise', 'three': 'three_default',
                 'listdraw': 'listdraw_classics'}


def seed_participants(cat, n=3):
    """用真实嘉宾链路把 n 个参与者造进池，并回读池子确认。

    链路：guest WS（/ws/winning?hudongCode=<cat>）→ `winning.join.enter`
    → ws_winning → ls.pool_join（winning_guest 表）；随后 status 帧的
    guestIdList 由 `_waiting_ids` 的 pool_list 产出。
    """
    conns = []
    try:
        for i in range(1, n + 1):
            ident = 'val3-%s-%d' % (cat, i)
            g = WS(WS_BASE + '/ws/winning?hudongCode=%s' % cat, ident)
            conns.append(g)
            g.got('turn', timeout=5)   # 连上即收当前轮次（握手帧，可为空）
            g.send('winning.join.enter', {'_identity': ident})
        time.sleep(0.6)
    finally:
        for g in conns:
            g.close()
    scr = WS(WS_BASE + '/ws/screen/communication', 'seed-probe')
    try:
        scr.send('frame.%s.entry.list' % cat, {})
        fr = scr.expect('frame.%s.entry.list' % cat, timeout=6)
        rows = (fr.get('result') or {}).get('data') or []
    finally:
        scr.close()
    return [r for r in rows if isinstance(r, dict) and r.get('id')]


def seed_photo_rosters(api, n=2):
    """用真实后台接口给 photodraw 造照片名册（mobile = 照片地址）。

    与后台「照片名单」页同一条写路径：POST /m/activity/lottery/listdraw/
    photo/rosters 写 lottery_listdraw_rosters.json 的 photo 桶；大屏连接时
    push_roster_lists 以 `photodraw.detail.list` 喂 importDetailMap，
    fillPhotodrawData 再按 id 转成 {id, rosterId, guest, photo, status}。
    """
    out = []
    for i in range(1, n + 1):
        out.append(api.data(
            'POST', '/m/activity/lottery/listdraw/photo/rosters',
            json={'name': 'VAL3照片%d' % i, 'mobile': PHOTO_PLACEHOLDER,
                  'weight': 1}))
        time.sleep(0.02)   # 接口 id 取毫秒时间戳，避免同毫秒撞 id
    return out


def run_page(br, api, route, cat, build_base, env_key):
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
        check(rid, route, '[1] 造数：轮次已建 id=%s' % rid,
              json.dumps(rd, ensure_ascii=False)[:100])

        pool = seed_participants(cat)
        check(len(pool) >= 3, route,
              '[1] 参与池：%d 人（真实 guest WS 进池，空池 blessdraw 必崩）'
              % len(pool),
              str([g.get('name') for g in pool[:4]])[:120])

        page.goto(BASE + '/screen/#/' + route,
                  wait_until='domcontentloaded', timeout=30000)
        page.wait_for_timeout(12000)   # 挂载 + chunk + WS 握手（VAL-2 同参数）
        # ★ 画布初始化挂在 $resize 回调（只在 window resize 触发）——补一次真实
        #   窗口调整，否则 luckydraw 组 baseBox 永不创建，结束必抛 TypeError。
        page.set_viewport_size({'width': 1280, 'height': 721})
        page.wait_for_timeout(1500)

        ups = [f.get('router') or '' for f in frames_out]
        codes = sorted({m.group(1) for r in ups
                        for m in [re.match(r'frame\.([A-Za-z0-9_]+)\.', r)] if m})
        actual = codes[0] if codes else cat
        check(bool(frames_out), route,
              '[2] 页面上行帧 %d 条（WS 已连）' % len(frames_out),
              str(ups[:8])[:120])
        if codes and actual != cat:
            note(route, '页面实际 code=%s，与路由名 %s 不同' % (codes, cat))

        page.wait_for_timeout(500)
        n0 = len(frames_in)
        api.data('POST', '/m/activity/winning/%s/start' % actual)
        page.wait_for_timeout(4000)
        new_in = frames_in[n0:]
        st = [f for f in new_in
              if f.get('router') == 'frame.%s.status' % actual]
        check(bool(st), route, '[3] 开始后收到 frame.%s.status' % actual,
              str([f.get('router') for f in new_in])[:140])

        if st:
            d = (st[-1].get('result') or {}).get('data')
            if env_key:
                key = env_key
                idk = LUCKYDRAW_ID if cat not in ID_KEYS else ID_KEYS[cat]
                ok_shape = (isinstance(d, dict)
                            and isinstance(d.get(key), dict)
                            and d[key].get('status') == 'i'
                            and isinstance(d.get(idk), list))
                check(ok_shape, route,
                      '[3] 信封形状 data.%s.status=i 且 %s 是数组' % (key, idk),
                      json.dumps(d, ensure_ascii=False)[:160] if isinstance(d, dict) else str(d)[:80])
            else:
                ok_shape = isinstance(d, dict) and d.get('status') == 'i'
                check(ok_shape, route, '[3] 裸版形状 data.status=i（不套信封）',
                      json.dumps(d, ensure_ascii=False)[:160] if isinstance(d, dict) else str(d)[:80])

        check(not js_contract_errors(page_errors), route,
              '[4] 开始动作无 JS 契约错误',
              str(js_contract_errors(page_errors)[:2])[:160])

        n1 = len(frames_in)
        api.data('POST', '/m/activity/winning/%s/over' % actual)
        page.wait_for_timeout(4000)
        new_in2 = frames_in[n1:]
        if env_key:
            # 线上实抓（data/tmp/live_listdraw_end2.json 等）：结束只有
            # status(o) 信封，无主动广播的 frame.<cat>.record。带 result
            # 的是「页面 record 请求」的应答，不算广播。
            bare = [f for f in new_in2
                    if f.get('router') == 'frame.%s.record' % actual
                    and 'result' not in f]
            check(not bare, route,
                  '[5] 结束无裸 record 广播（线上只有 status(o) 信封）',
                  str([f.get('router') for f in new_in2])[:140])
        else:
            rec = [f for f in new_in2
                   if f.get('router') == 'frame.%s.record' % actual]
            check(bool(rec), route, '[5] 结束后收到 frame.%s.record（裸版）' % actual,
                  str([f.get('router') for f in new_in2])[:140])
            if rec:
                dr = (rec[-1].get('result') or {}).get('data')
                check(isinstance(dr, list), route,
                      '[5] record 帧 data 是数组（裸版）', type(dr).__name__)

        st2 = [f for f in new_in2
               if f.get('router') == 'frame.%s.status' % actual]
        if st2:
            d2 = (st2[-1].get('result') or {}).get('data') or {}
            if env_key:
                rk = LUCKYDRAW_REC if cat not in REC_KEYS else REC_KEYS[cat]
                ok2 = (isinstance(d2.get(env_key), dict)
                       and d2[env_key].get('status') == 'o'
                       and isinstance(d2.get(rk), list))
                check(ok2, route, '[5] 结束信封 status=o 且 %s 是数组' % rk,
                      json.dumps(d2, ensure_ascii=False)[:160])
            else:
                check(isinstance(d2, dict) and d2.get('status') == 'o', route,
                      '[5] 结束裸版 status=o',
                      json.dumps(d2, ensure_ascii=False)[:160])

        check(not js_contract_errors(page_errors), route,
              '[6] 全程无 JS 契约错误',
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
    global BASE, WS_BASE
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', help='逗号分隔的 route 子集（如 listdraw,seatdraw）')
    ap.add_argument('--db-path', help='独立 SQLite 路径，必须不存在')
    ap.add_argument('--log-path', help='独立日志路径，必须不存在')
    ap.add_argument('--port', type=int, default=5222)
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
        args.db_path or '/tmp/sessionhd-lottery-pages-%s.db' % tag)
    log_path = os.path.abspath(args.log_path or db_path + '.log')
    port = pick_port(args.port)
    BASE = 'http://127.0.0.1:%d' % port
    WS_BASE = 'ws://127.0.0.1:%d' % port
    proc = log = None
    try:
        proc, log = spawn_server(port, db_path, log_path)
        if not wait_http(BASE):
            print('  ✗ 服务 30s 未就绪，日志尾部:')
            print(tail_log(log_path))
            return 2
        print('[0] 独立服务已就绪 %s（数据库 %s），共 %d 页'
              % (BASE, db_path, len(todo)))
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:
            print('  ✗ playwright 不可用: %s' % e)
            return 2
        api = Api(BASE)
        if any(p[1] == 'photodraw' for p in todo):
            rows = seed_photo_rosters(api)
            print('[0] 照片名册已造 %d 行（隔离测试数据目录，运行后保留）'
                  % len(rows))
        with sync_playwright() as p:
            try:
                br = p.chromium.launch(headless=True)
            except Exception as e:
                print('  ✗ chromium 起不来: %s' % e)
                return 2
            for route, cat, build_base, env_key in todo:
                print('\n── /%s（cat=%s%s） ──'
                      % (route, cat, '' if env_key else '，裸版'))
                run_page(br, api, route, cat, build_base, env_key)
            br.close()

        bad = [r for r in RESULTS if not r[1]]
        print('\n=== VAL-3：%d/%d 通过，%d 页 ==='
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
