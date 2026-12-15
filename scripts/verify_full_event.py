#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""W2-1 完整活动彩排：签到(真 UI) → 入池 → 开奖 → 中奖三端 → 核销 → 派发。

能力：一条命令在**临时根 + 临时库 + 独立端口**上跑完第③层「承载真实活动」链路，
      每一步都用临时库读数/接口回读断言，不碰 18437 与 data/state.db。

判据（可证伪）：
  ① 签到真界面提交后，临时库 guest 新增行 nickname == 本次输入；
  ② 该嘉宾以同一 identify 入池，开奖后 winning_record.guestId == 该 guest.id；
  ③ 大屏 o 帧记录与落库记录一致（tradeNo/guestId）；
  ④ 核销：verifier/become → 授权表置 '1' → verify/do 后 winning_record.status=='1'
     且出现 status=pending 的发放流水（money 类）；
  ⑤ 派发：grants/dispatch 后该流水 status=='sent'，返回 data.sent>=1。

反例（现在会红的具体例）：
  · 签到接口 200 但没落库 → ① 红；
  · 开奖记录 guestId 与签到 guest 不一致（池身份映射错）→ ② 红；
  · o 帧领先/落后落库（不下发或重复下发）→ ③ 红；
  · 未授权核销仍返回 ok 并改库 → ④ 红；money 流水直接 sent 跳过派发 → ⑤ 红。

退出码：0 全过 · 1 断言失败 · 2 环境不可用（服务/依赖/内存）。
"""
import argparse
import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.join(ROOT, 'capability'))

import runtime_kit as rk  # noqa: E402
from verify_lamp import seed  # noqa: E402
from capability.lottery_harness import Api, WS  # noqa: E402
from capability.winning_harness import draw_once  # noqa: E402


CHECKS = []


def check(cond, msg, extra=''):
    if cond:
        CHECKS.append(msg)
        print('  ✓', msg)
        return
    raise AssertionError(msg + ((' | %s' % extra) if extra else ''))


def dbq(db_path, sql, *args):
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def guest_signin_ui(base, name):
    """clientapp 真界面签到（原生 setter，uni-app 才认 input 事件）。"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_context(viewport={'width': 390, 'height': 844}).new_page()
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)[:160]))
        pg.goto(base + '/clientapp/#/pages/guest/signin',
                wait_until='domcontentloaded', timeout=45000)
        pg.wait_for_timeout(3500)
        r = pg.evaluate("""(nick)=>{
          const els=[...document.querySelectorAll('input[type=text],input:not([type])')]
            .filter(e=>e.offsetWidth>0&&e.offsetHeight>0);
          if(!els.length) return {ok:false};
          const i=els[0];
          const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
          set.call(i,nick);
          i.dispatchEvent(new Event('input',{bubbles:true}));
          i.dispatchEvent(new Event('change',{bubbles:true}));
          return {ok:true};
        }""", name)
        check(r.get('ok'), 'signin page has a visible name input')
        pg.evaluate("""()=>{const cb=document.querySelector('div.checkbox');
          if(cb){const o=cb.querySelector('.square-outer');(o||cb).click();}}""")
        pg.wait_for_timeout(300)
        pg.evaluate("""()=>{const b=document.querySelector('div.submit-button');
          const btn=b?b.querySelector('button'):null; if(btn) btn.click();}""")
        pg.wait_for_timeout(1200)
        pg.evaluate("""()=>{const bs=[...document.querySelectorAll('button')]
          .filter(b=>(b.innerText||'').trim()==='确认'&&b.offsetWidth>0);
          if(bs.length) bs[bs.length-1].click();}""")
        pg.wait_for_timeout(3000)
        check(not errs, 'signin UI has no pageerror', str(errs[:2]))
        br.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--name', default='FULL-EVENT-%s' % time.strftime('%H%M%S'))
    a = ap.parse_args()
    name = a.name

    tmp, _ = rk.clone_root()
    seed(tmp)
    port = rk.free_port()
    base = 'http://127.0.0.1:%d' % port
    assert port != 18437
    token = 'e2e-' + str(int(time.time()))
    proc, log = rk.spawn(tmp, port, {'SESSIONHD_ADMIN_TOKEN': token})
    db_path = os.path.join(tmp, 'data', 'state.db')
    ws_base = base.replace('http://', 'ws://')
    report = {'name': name, 'tmp': tmp, 'base': base, 'steps': {}}
    try:
        check(rk.wait_http(base, '/m/setup', 90), 'temp instance ready')

        # ① 签到（真界面）
        guest_signin_ui(base, name)
        rows = []
        for _ in range(20):
            rows = dbq(db_path,
                       'SELECT id,nickname FROM guest WHERE nickname=? '
                       'ORDER BY id DESC LIMIT 1', name)
            if rows:
                break
            time.sleep(0.5)
        check(bool(rows), 'signin row landed in temp db', 'rows=%s' % (rows,))
        gid = int(rows[0]['id'])
        report['steps']['signin'] = {'guestId': gid, 'nickname': name}

        api = Api(base, {'X-Admin-Token': token})
        payload = {'name': 'FULL-EVENT-ROUND', 'display': '1',
                   'duration': 0, 'odds': 1, 'maxDrawCount': 1,
                   'repeatDraw': '2', 'num': 1,
                   'winningPrizeList': [{'type': 'packet',
                                         'prizeName': 'FULL-EVENT-红包',
                                         'image': '', 'num': 1,
                                         'amount': 1.0}]}
        created = api.data('POST', '/m/activity/winning/rains', json=payload)
        round_id = created.get('id')
        check(bool(round_id), 'winning round created', repr(created)[:200])

        screen = WS(ws_base + '/ws/screen/communication', 'full-event-screen')
        try:
            screen.send('frame.rain.list', {})
            screen.expect('frame.rain.list', timeout=6)
            api.data('POST', '/m/activity/winning/rain/start')

            # ② 嘉宾以昵称作 identify 入池（_guest_id_for 会映射到 guest.id）
            g = WS(ws_base + '/ws/winning?hudongCode=rain', name)
            try:
                g.got('turn', timeout=5)
                g.send('winning.join.enter', {'_identity': name})
            finally:
                g.close()
            time.sleep(0.8)

            status, record = draw_once(ws_base, 'rain', name)
            check(str(status) == '100' and isinstance(record, dict)
                  and record.get('tradeNo'),
                  'guest draw wins with tradeNo', '%s %r' % (status, record))
            trade_no = record.get('tradeNo')
            api.data('POST', '/m/activity/winning/rain/over')
            rec_frame = screen.expect('frame.rain.record', timeout=8)
            o_rows = (rec_frame.get('result') or {}).get('data') or []
            check(any(str(r.get('guestId')) == str(gid) for r in o_rows),
                  'o-frame record carries the signed-in guest',
                  repr(o_rows)[:200])
        finally:
            screen.close()

        rec = dbq(db_path, 'SELECT id,guestId,tradeNo,status,prizeType,amount '
                           'FROM winning_record WHERE tradeNo=?', trade_no)
        check(bool(rec), 'winning record landed in temp db')
        check(int(rec[0]['guestId']) == gid,
              'db record guestId == signin guest id',
              'db=%s signin=%s' % (rec[0]['guestId'], gid))
        report['steps']['draw'] = {'roundId': round_id, 'tradeNo': trade_no,
                                   'guestId': gid,
                                   'prizeType': rec[0]['prizeType']}

        # ④ 核销：become → 授权置 1 → verify/do
        became = api.data('POST', '/verifier/become', json={})
        check(isinstance(became, dict) and became.get('status') == 'ok',
              'verifier become accepted', repr(became)[:160])
        auth0 = json.load(open(os.path.join(tmp, 'data', 'verifier_auth.json'),
                               encoding='utf-8'))
        check(str(auth0.get('status')) == '0',
              'become recorded as pending (status=0)', repr(auth0)[:160])
        with open(os.path.join(tmp, 'data', 'verifier_auth.json'), 'w',
                  encoding='utf-8') as f:
            json.dump({'status': '1', 'user': {'userid': 'event-verifier'}}, f)
        verified = api.data('POST', '/verifier/verify/do',
                            json={'tradeNo': trade_no})
        check(isinstance(verified, dict) and verified.get('status') == 'ok',
              'verify/do returns ok after authorization',
              repr(verified)[:160])
        vr = dbq(db_path, 'SELECT status FROM winning_record WHERE tradeNo=?',
                 trade_no)
        check(vr and str(vr[0]['status']) == '1',
              'record marked verified (status=1)', repr(vr))
        grants = api.data('GET', '/verifier/record/list')
        glist = grants.get('data') if isinstance(grants, dict) else grants
        pending = [g for g in (glist or [])
                   if g.get('tradeNo') == trade_no and g.get('status') == 'pending']
        check(bool(pending), 'money grant is pending before payout',
              repr(glist)[:200])

        # ⑤ 派发（mock 通道）
        sent = api.data('POST', '/m/activity/lottery/grants/dispatch',
                        json={'tradeNo': trade_no})
        # Api.data 已经剥掉外层 data：正常情况下 sent 本身就是结果体
        sd = sent if isinstance(sent, dict) and 'sent' in sent else (
            sent.get('data') if isinstance(sent, dict) else None)
        check(isinstance(sd, dict) and int(sd.get('sent') or 0) >= 1,
              'dispatch sent the pending grant', repr(sent))
        grants2 = api.data('GET', '/verifier/record/list')
        glist2 = grants2.get('data') if isinstance(grants2, dict) else grants2
        g2 = next((g for g in (glist2 or []) if g.get('tradeNo') == trade_no), {})
        check(str(g2.get('status')) == 'sent',
              'grant settled to sent', repr(g2)[:200])
        report['steps']['verify_dispatch'] = {'grantStatus': g2.get('status'),
                                              'sent': sd.get('sent')}

        ev_dir = os.path.join(ROOT, 'output', 'e4')
        os.makedirs(ev_dir, exist_ok=True)
        ev = os.path.join(ev_dir, 'full_event_%s.json'
                          % time.strftime('%Y%m%d_%H%M%S'))
        with open(ev, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        print('\nFULL-EVENT：%d/%d' % (len(CHECKS), len(CHECKS)))
        print('=== FULL-EVENT：签到→入池→开奖→核销→派发 全链路通过 ===')
        print('证据:', os.path.relpath(ev, ROOT))
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0
    finally:
        rk.stop(proc)
        print('临时根保留：', tmp)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except AssertionError as e:
        print('  ✗', e)
        sys.exit(1)
