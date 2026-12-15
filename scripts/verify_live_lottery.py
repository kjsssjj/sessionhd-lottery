#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VAL-5 —— 线上抓包 ↔ 本地实现，lottery 族四层对照（全部可证伪）。

为什么需要这个脚本
-------------------
docs/LOTTERY-CHAIN-EQUIVALENCE.md 里多处【待验】的结论必须落成判据，
否则「与线上一致」只是叙述。本脚本把 2026-12-05 的线上抓包
（data/tmp/live_*.json）与前端产物、本地实现逐层对上：

  L1 线上 WS 帧存档（listdraw 一轮完整生命周期 + seatdraw 两帧）
     - status(i)/status(o) 的 data 键集（信封两键，不同帧）
     - 结束无裸 record 广播（RECV record 帧全部是应答、无 data）
     - 中奖记录 9 键、content 逐字节（listdraw="名 副名" / seatdraw="名"，
       ★ 两态都**没有**前导空格 —— JSON 的 `": "` 分隔符不是值）
     - 取池来源：record.rosterId ⊂ 名单 id（status(i).rosterIdList /
       listdraw.roster.list 帧）
  L2 线上 REST 存档（data/decrypted/weixin__winning__scan__join.json）
     - 106 服务端原文 message='数据不存在'
     ★ 101-105/200 的线上后端 message 字符串**无存档**（需在线构造 8 种
       活动状态并写线上中奖记录，成本/收益不成立）——本脚本不伪造该层；
       用户可见文案由前端 resultMap 决定，见 L3。
  L3 前端产物
     - scan 页文案 M（102/103/105=参与次数已达上限 + 兜底「很遗憾，未中奖」）
     - W 类 resultMap 8 码（100 空串…200 似乎出了点问题；104 带前导空格）
     - 两套 105 文案不同 → 服务端 message 不是用户可见文案的唯一来源
  L4 本地实现（临时库，不碰 data/state.db）
     - _ENVELOPE 两族键 == 线上
     - lottery_view(i/o) 键集 == 线上两帧
     - _MSG 键集 + 与 W resultMap strip 后逐字一致 + 106 与线上原文一致
     - settle_lottery 落库：content 前导空格、rosterId 来自名单
     - over_round 广播：信封族只推 status（无裸 record）
     - draw 码可达：102/103/106/200（101/104/105/100 由 A9 概率脚本覆盖）

退出码 0=全过 1=断言失败 2=环境不可用（存档缺失/导入失败）。
复现：env -u PYTHONPATH -u VIRTUAL_ENV \
        /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
        scripts/verify_live_lottery.py
"""
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, 'data', 'tmp')
LIVE_LD = os.path.join(TMP, 'live_listdraw_end2.json')
LIVE_LD_ALL = os.path.join(TMP, 'live_listdraw_frames.json')
LIVE_SD = os.path.join(TMP, 'live_seatdraw_frames.json')
SCAN_JOIN = os.path.join(ROOT, 'data', 'decrypted',
                         'weixin__winning__scan__join.json')
VAL5_DB = os.path.join(TMP, 'val5_live_lottery.db')

CHECKS = []


def check(cond, label, detail=''):
    CHECKS.append((bool(cond), label, detail))
    print(('  ✓ ' if cond else '  ✗ ') + label
          + ((' | ' + str(detail)[:200]) if detail else ''))


def load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def recv(frames, router):
    return [fr['frame'] for fr in frames
            if fr.get('dir') == 'RECV'
            and (fr.get('frame') or {}).get('router') == router]


def sent_routers(*lists):
    out = []
    for frames in lists:
        out += [fr['frame'].get('router') for fr in frames
                if fr.get('dir') == 'SENT']
    return out


REC_KEYS = {'activityId', 'id', 'listdrawId', 'content', 'rosterId',
            'status', 'whiteList', 'createTime', 'category'}

# ------------------------------------------------------------------ L1
print('[L1] 线上 WS 帧存档（2026-12-05 实抓）')


def l1():
    try:
        ld, ld_all, sd = load(LIVE_LD), load(LIVE_LD_ALL), load(LIVE_SD)
    except Exception as e:
        print('  ✗ 存档缺失/不可读: %s' % e)
        return False
    check(len(ld) == 9 and len(sd) == 6,
          'L1-1 存档帧数 listdraw=9 / seatdraw=6',
          'ld=%d ld_all=%d sd=%d' % (len(ld), len(ld_all), len(sd)))

    # 上行帧序列（两族对信封形状的入口）
    up = sent_routers(ld, ld_all, sd)
    want_up = {'frame.listdraw.setting', 'frame.listdraw.list',
               'frame.listdraw.display', 'frame.listdraw.record',
               'frame.listdraw.status', 'frame.seatdraw.status',
               'frame.seatdraw.record'}
    check(want_up <= set(up), 'L1-2 上行帧覆盖 setting/list/display/record/status',
          sorted(want_up - set(up)))

    # listdraw status(o)：信封两键，记录 1 条
    st = recv(ld, 'frame.listdraw.status')
    d = ((st[-1].get('result') or {}).get('data') if st else None) or {}
    check(set(d) == {'listdraw', 'listdrawRecordList'},
          'L1-3 listdraw status(o) data 键 == {listdraw, listdrawRecordList}',
          sorted(d))
    check((d.get('listdraw') or {}).get('status') == 'o',
          'L1-4 listdraw 信封内 status == "o"', (d.get('listdraw') or {}).get('status'))
    recs = d.get('listdrawRecordList') or []
    check(len(recs) == 1 and set(recs[0]) == REC_KEYS,
          'L1-5 listdraw 记录 1 条且键集逐项一致（9 键）',
          (len(recs), sorted(set(recs[0]) ^ REC_KEYS) if recs else None))
    r0 = recs[0] if recs else {}
    check(r0.get('id') == 1965267 and r0.get('listdrawId') == 99502
          and r0.get('rosterId') == 5884093,
          'L1-6 listdraw 记录 id/listdrawId/rosterId 与抓包一致',
          (r0.get('id'), r0.get('listdrawId'), r0.get('rosterId')))
    check(r0.get('content') == '一等奖 最强',
          'L1-7 listdraw content == "一等奖 最强"（逐字节）',
          repr(r0.get('content')))

    # seatdraw status(i)：信封 = 轮次 + rosterIdList，**无** recordList
    sti = recv(sd, 'frame.seatdraw.status')
    di = ((sti[0].get('result') or {}).get('data') if sti else None) or {}
    check(set(di) == {'listdraw', 'rosterIdList'},
          'L1-8 seatdraw status(i) data 键 == {listdraw, rosterIdList}',
          sorted(di))
    ids = di.get('rosterIdList') or []
    check(ids == [5913657, 5913656], 'L1-9 status(i).rosterIdList 逐项一致', ids)

    # seatdraw status(o)：记录 2 条，rosterId ⊂ status(i) 候选集（取池来源）
    dto = ((sti[-1].get('result') or {}).get('data') if sti else None) or {}
    recs2 = dto.get('listdrawRecordList') or []
    check(set(dto) == {'listdraw', 'listdrawRecordList'} and len(recs2) == 2,
          'L1-10 seatdraw status(o) 信封两键 + 记录 2 条',
          (sorted(dto), len(recs2)))
    got = sorted(x.get('rosterId') for x in recs2)
    check(got == sorted(ids) and all(x.get('category') == 'seatdraw' for x in recs2),
          'L1-11 取池来源：record.rosterId 全部来自 status(i) 候选名单', got)
    check(all(x.get('content') == 'VAL-LIVE排座' for x in recs2),
          'L1-12 seatdraw 无副名 → content == 轮次名（无前导空格）',
          [repr(x.get('content')) for x in recs2])

    # listdraw 取池：记录 rosterId 出现在 listdraw.roster.list 名单帧
    # ★ 名单分两帧：非空批次 + 空数组完成信号（后者不能把 rows 覆盖没）
    rows = []
    for fr in ld_all:
        f = fr.get('frame') or {}
        if fr.get('dir') == 'RECV' and f.get('router') == 'listdraw.roster.list':
            batch = (f.get('result') or {}).get('data') or []
            rows += [x for x in batch if isinstance(x, dict)]
    row_ids = [x.get('id') for x in rows]
    check(row_ids and r0.get('rosterId') in row_ids,
          'L1-13 取池来源（listdraw）：record.rosterId ∈ 名单行 id',
          (r0.get('rosterId'), row_ids))

    # 线上轮次对象形状（display 帧）：20 键，本地 round_view 需能铺底这些字段
    disp = recv(ld, 'frame.listdraw.display')
    dd = ((disp[-1].get('result') or {}).get('data') if disp else None) or {}
    live_keys = {'name', 'subName', 'num', 'patternCode', 'status', 'display',
                 'redrawAble', 'redrawCount', 'scrollAll', 'complete',
                 'image', 'extraData', 'hudongPrizeList', 'repeatDraw'}
    check(live_keys <= set(dd), 'L1-14 display 帧含 14 个关键字段（线上形状基准）',
          sorted(live_keys - set(dd)))
    check(dd.get('subName') == '最强' and dd.get('name') == '一等奖' and dd.get('num') == 1,
          'L1-15 display 轮次 name/subName/num 逐项一致',
          (dd.get('name'), dd.get('subName'), dd.get('num')))

    # 无裸 record 广播 + 应答无 data
    bare = [fr for frames in (ld, sd) for fr in frames
            if fr.get('dir') == 'RECV'
            and 'record' in str((fr.get('frame') or {}).get('router'))
            and 'result' not in (fr.get('frame') or {})]
    check(not bare, 'L1-16 线上无任何裸 record 广播（RECV record 均为应答）', len(bare))
    rc = recv(ld, 'frame.listdraw.record') + recv(sd, 'frame.seatdraw.record')
    check(rc and all((f.get('result') or {}).get('data') is None for f in rc),
          'L1-17 record 应答无 data（页面 onRecord 走 falsy 分支）',
          [((f.get('result') or {}).get('data')) for f in rc])
    stg = recv(ld, 'frame.listdraw.setting')
    check(stg and (stg[-1].get('result') or {}).get('data') is None
          and (stg[-1].get('result') or {}).get('message') == '操作成功',
          'L1-18 setting 应答无 data、message=操作成功（页面只看 t.mode）')
    return True


# ------------------------------------------------------------------ L2
print('[L2] 线上 REST 存档')


def l2():
    try:
        d = load(SCAN_JOIN)
    except Exception as e:
        print('  ✗ 存档缺失: %s' % e)
        return False
    inner = d.get('data') or {}
    check(inner.get('status') == '106' and inner.get('message') == '数据不存在',
          'L2-1 线上后端 106 原文 == {"status":"106","message":"数据不存在"}',
          json.dumps(inner, ensure_ascii=False))
    check(d.get('status') == 'ok' and d.get('message') == '操作成功',
          'L2-2 外层信封 status=ok / message=操作成功（业务码在内层）',
          (d.get('status'), d.get('message')))
    return True


# ------------------------------------------------------------------ L3
print('[L3] 前端产物文案层')


def texts(s):
    """从 `{100:``,101:`…`}` 形式的片段提取 码->文案。"""
    return {m.group(1): m.group(2)
            for m in re.finditer(r'(\d+):`([^`]*)`', s)}


def l3():
    scan_files = glob.glob(os.path.join(ROOT, 'output', 'clientapp', 'js',
                                        'chunk-22efdbe1*.js'))
    w_files = glob.glob(os.path.join(ROOT, 'output', 'clientapp', 'js',
                                     'chunk-a5b6cdb9*.js'))
    if not scan_files or not w_files:
        print('  ✗ 前端产物缺失（chunk-22efdbe1 / chunk-a5b6cdb9）')
        return False
    scan_src = open(scan_files[0], encoding='utf-8', errors='replace').read()
    w_src = open(w_files[0], encoding='utf-8', errors='replace').read()

    m_scan = re.search(r'M=\{([^}]*)\}', scan_src)
    scan_map = texts('{' + m_scan.group(1) + '}') if m_scan else {}
    check(scan_map.get('102') == '不要着急，还没有开始'
          and scan_map.get('103') == '啊哦，已经结束了哦'
          and scan_map.get('105') == '哦豁，参与次数已达上限',
          'L3-1 scan 页 M 三码逐字（105=参与次数已达上限）', scan_map)
    check('很遗憾，未中奖' in scan_src,
          'L3-2 scan 页兜底文案 == 很遗憾，未中奖（未列码走兜底）')

    m_w = re.search(r'resultMap=t\.tips\|\|\{([^}]*)\}', w_src)
    w_map = texts('{' + m_w.group(1) + '}') if m_w else {}
    want_w = {'100': '', '101': '啊哦，差一点就中奖啦',
              '102': '不要着急，还没有开始', '103': '啊哦，已经结束了哦',
              '104': '手速太慢，就差一点', '105': '哦豁，已达最大中奖次数',
              '106': '啊哦，差一点就中奖啦', '200': '似乎出了点问题'}
    check(w_map == want_w, 'L3-3 W 类 resultMap 8 码逐字一致', w_map)
    check(w_map.get('106') == w_map.get('101'),
          'L3-4 前端 106 与 101 同句（服务端 106 文案另层，见 L4-4）',
          (w_map.get('106'), w_map.get('101')))
    check(scan_map.get('105') != w_map.get('105'),
          'L3-5 两套 105 文案不同 → 服务端 message 不是用户文案唯一来源',
          (scan_map.get('105'), w_map.get('105')))
    return True


# ------------------------------------------------------------------ L4
print('[L4] 本地实现（临时库）')


def l4():
    for f in (VAL5_DB,):
        if os.path.exists(f):
            os.remove(f)
    os.environ['SESSIONHD_STATE_DB'] = VAL5_DB
    sys.path.insert(0, ROOT)
    sys.path.insert(0, os.path.join(ROOT, 'server'))
    try:
        import lottery_state as ls
        import ws_extra as we
    except Exception as e:
        print('  ✗ 本地模块导入失败: %s' % e)
        return False
    ls.init()

    check(we._ENVELOPE.get('listdraw') == ('listdraw', 'rosterIdList',
                                          'listdrawRecordList')
          and we._ENVELOPE.get('seatdraw') == we._ENVELOPE.get('listdraw'),
          'L4-1 _ENVELOPE 两族键名 == 线上', we._ENVELOPE.get('listdraw'))

    vi = we.lottery_view('listdraw', {'status': 'i'}, None)
    vo = we.lottery_view('listdraw', {'status': 'o'}, [{'id': 1}])
    check(set(vi) == {'listdraw', 'rosterIdList'}
          and set(vo) == {'listdraw', 'listdrawRecordList'},
          'L4-2 lottery_view(i/o) 键集 == 线上两帧', (sorted(vi), sorted(vo)))

    # _MSG 文案层
    from_w = {'101': '啊哦，差一点就中奖啦', '102': '不要着急，还没有开始',
              '103': '啊哦，已经结束了哦', '104': '手速太慢，就差一点',
              '105': '哦豁，已达最大中奖次数', '200': '似乎出了点问题'}
    same = {k: (ls._MSG.get(k, '') == v) for k, v in from_w.items()}
    check(set(from_w) <= set(ls._MSG) and all(same.values()),
          'L4-3 _MSG 覆盖 6 码且与 W resultMap 逐字一致（106 另层）', same)
    check(ls._MSG.get('106') == '数据不存在',
          'L4-4 本地 106 message == 线上后端原文（数据不存在）',
          repr(ls._MSG.get('106')))

    # 落库：content 前导空格 + rosterId 来自名单
    roster_ids = [r.get('id') for r in
                  json.load(open(os.path.join(ROOT, 'data',
                                              'lottery_listdraw_rosters.json'),
                                 encoding='utf-8')).get('text') or []]
    rd = ls.save_round('listdraw', {
        'name': 'VAL5名', 'subName': 'VAL5副', 'display': '1', 'num': 1,
        'patternCode': 'listdraw_classics',
        'winningPrizeList': [{'type': 'other', 'prizeName': 'VAL5副',
                              'image': '', 'num': 1}]})
    ls.start_round('listdraw', rd['id'])
    recs = ls.settle_lottery('listdraw', rd['id'])
    check(len(recs) == 1, 'L4-5 settle_lottery 抽出 1 人', len(recs))
    rec = recs[0] if recs else {}
    check(rec.get('content') == 'VAL5名 VAL5副',
          'L4-6 落库 content == "VAL5名 VAL5副"（名+空格+副名）',
          repr(rec.get('content')))
    check(rec.get('rosterId') in roster_ids and rec.get('rosterId'),
          'L4-7 落库 rosterId ∈ 名单行 id（大屏按它反查姓名）',
          (rec.get('rosterId'), roster_ids))
    check(rec.get('listdrawId') == rd['id'] and isinstance(rec.get('id'), int),
          'L4-8 记录 listdrawId == 轮次 id、id 为整数',
          (rec.get('id'), rec.get('listdrawId')))
    # 收尾该轮（否则 draw 的「当前轮次」选中它会到 103 而不是 102）
    ls.over_round('listdraw', rd['id'])

    # 严格名单化（docs/LOTTERY-CHAIN-EQUIVALENCE.md §2 反例②）：
    # 名单非空 + 池/签到有名单外用户，抽数 = 名单人数 + 2（即全部候选）
    #  → 修复前（无条件并集）必然抽出名单外用户；修复后只能抽名单人。
    # 这是确定性可证伪：不靠随机撞车，抽满所有候选就必然暴露并集。
    _rows = [r for r in (json.load(open(
        os.path.join(ROOT, 'data', 'lottery_listdraw_rosters.json'),
        encoding='utf-8')).get('text') or []) if isinstance(r, dict)]
    if not _rows:
        check(False, 'L4-15 严格名单化（名单为空无法验证，L4-7 应已失败）')
    else:
        ls.pool_join('listdraw', 'val5-pool-out')
        with ls._conn() as c:
            # 临时库里没有 guest 表（由 server/state.py:29 的 DDL 建，但它的
            # DB 路径硬编码主库，不能 import）—— 按同一 DDL 就地建，仅造行用。
            c.execute("CREATE TABLE IF NOT EXISTS guest("
                      "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                      "activityId INTEGER, nickname TEXT, name TEXT, mobile TEXT,"
                      "sex TEXT, area TEXT, avatar TEXT, extra TEXT,"
                      "createTime TEXT, status TEXT DEFAULT 'p')")
            c.execute("INSERT INTO guest(activityId,nickname,name,mobile,createTime,status)"
                      " VALUES(?,?,?,?,?,'p')",
                      (ls.ACTIVITY_ID, 'VAL5签到外', 'VAL5签到外', 'val5-signin-out',
                       '2026-12-05 00:00:00'))
            c.commit()
        take = len(_rows) + 2
        rd4 = ls.save_round('listdraw', {
            'name': 'VAL5严格', 'display': '1', 'num': take, 'repeatDraw': '2',
            'patternCode': 'listdraw_classics',
            'winningPrizeList': [{'type': 'other', 'prizeName': 'VAL5严格奖',
                                  'image': '', 'num': take}]})
        ls.start_round('listdraw', rd4['id'])
        recs4 = ls.settle_lottery('listdraw', rd4['id'])
        idents4 = [r.get('identify') for r in recs4]
        rid4 = [r.get('rosterId') for r in recs4]
        check(len(recs4) == len(_rows) and all(x in roster_ids for x in rid4)
              and 'val5-pool-out' not in idents4
              and 'val5-signin-out' not in idents4,
              'L4-15 严格名单化：名单非空时不并入池/签到（抽满也不越界）',
              (len(recs4), len(_rows), idents4[-3:]))
        ls.over_round('listdraw', rd4['id'])

    # over_round 广播：信封族只推 status，无裸 record
    rd2 = ls.save_round('listdraw', {
        'name': 'VAL5广播', 'display': '1', 'num': 1,
        'patternCode': 'listdraw_classics',
        'winningPrizeList': [{'type': 'other', 'prizeName': 'VAL5广播奖',
                              'image': '', 'num': 1}]})
    ls.start_round('listdraw', rd2['id'])
    calls = []
    orig = we.broadcast_screens
    we.broadcast_screens = lambda router, data, status='ok', message='': \
        calls.append((router, data))
    try:
        ok, _ = we.over_round('listdraw', rd2['id'])
    finally:
        we.broadcast_screens = orig
    routers = [c[0] for c in calls]
    check(ok and routers == ['frame.listdraw.status'],
          'L4-9 over_round 只广播 status 帧（无裸 record）', routers)
    bd = calls[0][1] if calls else {}
    check(set(bd) == {'listdraw', 'listdrawRecordList'}
          and len(bd.get('listdrawRecordList') or []) == 1,
          'L4-10 广播信封键集/条数 == 线上', sorted(bd))

    # draw 码可达：102 / 103 / 106 / 200（其余码由 A9 概率脚本覆盖）
    rd3 = ls.save_round('listdraw', {'name': 'VAL5码', 'display': '1', 'num': 1,
                                     'patternCode': 'listdraw_classics'})
    c102 = ls.draw('listdraw', 'val5-u1')
    check(c102.get('status') == '102' and c102.get('message') == '不要着急，还没有开始',
          'L4-11 未开始 → 102', c102)
    ls.start_round('listdraw', rd3['id'])
    # 该轮无奖品配置 → 106（判定顺序：106 在概率之前）
    c106 = ls.draw('listdraw', 'val5-u1')
    check(c106.get('status') == '106' and c106.get('message') == '数据不存在',
          'L4-12 已开始但无奖品 → 106（先于概率）', c106)
    ls.over_round('listdraw', rd3['id'])
    c103 = ls.draw('listdraw', 'val5-u1')
    check(c103.get('status') == '103' and c103.get('message') == '啊哦，已经结束了哦',
          'L4-13 已结束 → 103', c103)
    c200 = ls.draw('nosuch-cat', 'val5-u1')
    check(c200.get('status') == '200' and c200.get('message') == '似乎出了点问题',
          'L4-14 无轮次/异常 → 200', c200)
    return True


ok1 = l1()
ok2 = l2()
ok3 = l3()
ok4 = l4()

bad = [c for c in CHECKS if not c[0]]
print('\n=== VAL-5：%d/%d 通过 ===' % (len(CHECKS) - len(bad), len(CHECKS)))
if bad:
    print('[失败] %s' % [c[1] for c in bad])
sys.exit(0 if not bad and ok1 and ok2 and ok3 and ok4 else 1)
