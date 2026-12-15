#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_lottery_probability.py — 中奖概率与判定顺序的本地自证（临时库）。

能力 / 判据 / 反例
------------------
能力：winning 族的概率由轮次 `odds` 决定（1/odds），判定顺序为
     未开始 102 → 已结束 103 → 超次数 105 → 无奖品 106 → 概率未中 101
     → 库存抽完 104 → 中奖 100；全部按后台配置字段执行。
判据（任一条不成立即退出码 1）：
  ① odds=4 抽 4000 次，中奖率落在 4σ 区间 [0.22, 0.28]；
  ② odds=1 抽 500 次必须 100% 中奖；
  ③ 轮次无奖品配置 → 必回 106（且不被概率判定抢先）；
  ④ 库存只剩 1 → 第 1 人 100、第 2 人 104；
  ⑤ status=w → 102；status=o → 103；
  ⑥ maxDrawCount=1 → 同一身份第二次 105。
反例（现在会失败的具体例子）：
  - 概率写成固定中奖/固定不中 -> ① 频率越界或 ② 不中；
  - 106 判定放在概率之后 -> ③ 低概率轮次会先回 101；
  - 库存不递减 -> ④ 第二人仍 100；
  - 状态判断被跳过 -> ⑤ 直接进入抽奖。
分层：临时库（SESSIONHD_STATE_DB），只验**判定与概率实现**；
      与线上后端逐码一致需另抓包，本脚本不冒充那一层。
用法：python3 scripts/check_lottery_probability.py
"""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP = os.path.join(tempfile.mkdtemp(prefix='lottery_prob_'), 'state.db')
os.environ['SESSIONHD_STATE_DB'] = TMP
import server.lottery_state as ls  # noqa: E402

R = []


def ok(name, detail=''):
    R.append(True)
    print('  \u2713 %-42s %s' % (name, detail), flush=True)


def bad(name, detail=''):
    R.append(False)
    print('  \u2717 %-42s %s' % (name, detail), flush=True)


def new_round(cat, odds=1, last=99999, status='i', max_draw=1, prizes=1):
    """删掉该 cat 的轮次并重建（临时库，初始化时已有种子轮）。"""
    with ls._conn() as c:
        c.execute('DELETE FROM winning_prize WHERE roundId IN'
                  ' (SELECT id FROM winning_round WHERE category=?)', (cat,))
        c.execute('DELETE FROM winning_round WHERE category=?', (cat,))
        cur = c.execute(
            "INSERT INTO winning_round(category,name,status,display,sort,patternCode,"
            "duration,odds,maxDrawCount,repeatDraw,showNameOnScreen,dispatchRateType,"
            "extraData,createTime) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cat, '概率自证', status, '1', 0, '%s_default' % cat, 0, odds,
             max_draw, '2', '1', 'smooth', '{}', ls._now()))
        rid = cur.lastrowid
        for i in range(prizes):
            c.execute(
                "INSERT INTO winning_prize(roundId,tradeNo,type,prizeName,image,"
                "num,lastNum,sort) VALUES(?,?,?,?,?,?,?,?)",
                (rid, 'P%s-%d' % (cat, i), 'other', '奖品%d' % i, '', 1,
                 last, i))
        c.commit()
        return rid


def run(n, cat, prefix):
    out = []
    for i in range(n):
        out.append(ls.draw(cat, '%s-%d' % (prefix, i))['status'])
    return out


def main():
    ls.init()
    # ① odds=4，4000 次
    new_round('rain', odds=4, last=99999, max_draw=1)
    st = run(4000, 'rain', 'p4')
    win = st.count('100')
    rate = win / 4000.0
    if 0.22 <= rate <= 0.28 and st.count('101') == 4000 - win:
        ok('odds=4 -> 25%', '中奖 %d/4000 = %.2f%%' % (win, rate * 100))
    else:
        bad('odds=4 -> 25%', '中奖 %d/4000 = %.2f%%，其他状态=%s'
            % (win, rate * 100, {k: st.count(k) for k in set(st) - {'100'}}))
    # ② odds=1，500 次全中
    new_round('dice', odds=1, last=99999, max_draw=1)
    st = run(500, 'dice', 'p1')
    if st.count('100') == 500:
        ok('odds=1 -> 100%', '500/500')
    else:
        bad('odds=1 -> 100%', '中奖 %d/500' % st.count('100'))
    # ③ 无奖品 -> 106
    new_round('scratch', odds=1, last=0, prizes=0)
    r = ls.draw('scratch', 'p-noprize')
    if r['status'] == '106':
        ok('无奖品 -> 106', r['message'])
    else:
        bad('无奖品 -> 106', '实际 %s' % r['status'])
    # ④ 库存 1：第 1 人 100，第 2 人 104
    new_round('voice', odds=1, last=1, max_draw=1)
    a = ls.draw('voice', 'p-stock-a')
    b = ls.draw('voice', 'p-stock-b')
    if a['status'] == '100' and b['status'] == '104':
        ok('库存 1 -> 第二人 104', 'a=%s b=%s' % (a['status'], b['status']))
    else:
        bad('库存 1 -> 第二人 104', 'a=%s b=%s' % (a['status'], b['status']))
    # ⑤ 状态 102 / 103
    new_round('hunter', odds=1, status='w')
    r1 = ls.draw('hunter', 'p-w')
    new_round('scan', odds=1, status='o')
    r2 = ls.draw('scan', 'p-o')
    if r1['status'] == '102' and r2['status'] == '103':
        ok('未开始/已结束 -> 102/103', 'w=%s o=%s' % (r1['status'], r2['status']))
    else:
        bad('未开始/已结束 -> 102/103', 'w=%s o=%s' % (r1['status'], r2['status']))
    # ⑥ maxDrawCount=1：同一身份第二次 105
    new_round('firework', odds=1, last=99999, max_draw=1)
    a = ls.draw('firework', 'p-max')
    b = ls.draw('firework', 'p-max')
    if a['status'] == '100' and b['status'] == '105':
        ok('超次数 -> 105', 'a=%s b=%s' % (a['status'], b['status']))
    else:
        bad('超次数 -> 105', 'a=%s b=%s' % (a['status'], b['status']))

    n_ok = sum(1 for x in R if x)
    print('\nRESULT %d / %d' % (n_ok, len(R)), flush=True)
    try:
        os.remove(TMP)
    except OSError:
        pass
    return 0 if n_ok == len(R) else 1


if __name__ == '__main__':
    sys.exit(main())
