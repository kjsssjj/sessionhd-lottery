"""winning_harness.py — winning 族真浏览器验收的共享底座（唯一实现）。

能力 / 判据 / 反例
------------------
能力：verify_winning_pages.py（VAL-4）与 verify_draw_consistency.py（VAL-5）
      共用的四段：造数 payload / 轮询等待 / 真实嘉宾进池 / 真实嘉宾抽奖。
判据：两个消费脚本删掉本地实现后 import 本模块，`--help` 与主流程行为
      不变；VAL-4 复跑通过条数与迁前一致（rain 页 9/9）。
反例：本模块不存在时 wait_until 与 seed_participants 各有一份副本 ——
      修一处不同步，两个判据对「等多久算超时 / 谁算进池」答案不同
      （漂移即静默假绿/假红）。

来源：从 scripts/verify_winning_pages.py 抽出（2026-12-06，E4 能力沉淀）。
调用方通过 `from capability.winning_harness import (...)` 使用同名符号。
"""
import time

from capability.lottery_harness import WS


def round_payload(cat, name=None):
    """建轮 payload：odds=1 保中、库存 2、num=2（与 VAL-3/VAL-4 同构）。"""
    return {'name': name or ('VAL-%s' % cat), 'display': '1', 'duration': 0,
            'odds': 1, 'maxDrawCount': 1, 'repeatDraw': '2', 'num': 2,
            'winningPrizeList': [{'type': 'other', 'prizeName': 'VAL奖',
                                  'image': '', 'num': 2}]}


def wait_until(page, pred, timeout_ms, step_ms=250):
    """轮询等待 pred() 为真，返回是否在超时前满足（超时后再判一次）。

    ★ 只能用 page.wait_for_timeout 让步：playwright sync API 的 WS 帧回调
    只在等待/调用期间被 pump，time.sleep 会让回调停摆 -> 假超时。
    ★ 固定 sleep 是 flaky 的根因（快机器白等、慢机器不够），轮询保持判据
    可失败——条件始终不满足，超时后断言照样红。
    """
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        page.wait_for_timeout(step_ms)
        waited += step_ms
    return pred()


def seed_participants(ws_base, cat, n=3, prefix='val'):
    """真实嘉宾链路进池：guest WS -> winning.join.enter -> ls.pool_join。

    返回大屏 entry.list 回读的池行（只认带 id 的字典）。
    """
    conns = []
    try:
        for i in range(1, n + 1):
            ident = '%s%s-%d' % (prefix, cat, i)
            g = WS(ws_base + '/ws/winning?hudongCode=%s' % cat, ident)
            conns.append(g)
            g.got('turn', timeout=5)   # 握手帧（当前轮次，可为空对象）
            g.send('winning.join.enter', {'_identity': ident})
        time.sleep(0.6)
    finally:
        for g in conns:
            g.close()
    scr = WS(ws_base + '/ws/screen/communication', 'seed-probe-%s' % cat)
    try:
        scr.send('frame.%s.entry.list' % cat, {})
        fr = scr.expect('frame.%s.entry.list' % cat, timeout=6)
        rows = (fr.get('result') or {}).get('data') or []
    finally:
        scr.close()
    return [r for r in rows if isinstance(r, dict) and r.get('id')]


def draw_once(ws_base, cat, ident):
    """真实嘉宾抽奖：join -> ls.draw（status='i'、odds=1 必中 100）。

    返回 (status, data)；data 即落库后的中奖记录（含 tradeNo/identify/nickname）。
    """
    g = WS(ws_base + '/ws/winning?hudongCode=%s' % cat, ident)
    try:
        g.got('turn', timeout=5)
        g.send('winning.join.enter', {'_identity': ident})   # 先确保在池（幂等）
        g.send('join', {'_identity': ident})
        fr = g.expect('join.result', timeout=8)
        res = fr.get('result') or {}
        return res.get('status'), res.get('data')
    finally:
        g.close()


def screen_record(ws_base, cat, rid, timeout=6):
    """大屏名单回读：screen WS 发 frame.<cat>.record {hudongId} -> 记录数组。

    这是大屏「中奖名单」弹窗/榜单的数据来源（ws_extra 的 act=record 分支），
    与结束广播 frame.<cat>.record 是同一份 records_for_round。
    """
    scr = WS(ws_base + '/ws/screen/communication', 'record-probe-%s' % cat)
    try:
        scr.send('frame.%s.record' % cat, {'hudongId': rid})
        fr = scr.expect('frame.%s.record' % cat, timeout=timeout)
        data = (fr.get('result') or {}).get('data')
        return data if isinstance(data, list) else []
    finally:
        scr.close()
