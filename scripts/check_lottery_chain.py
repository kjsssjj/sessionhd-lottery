"""链路等价回归（跑在主服务 18437 的现库 data/state.db）：
奖券领取 / 核销页+发放流水 / entry.list / lottery get-record / chat 历史 /
ws/chat 弹幕 / 奖品暂存分桶。断言全部走**真实服务 + 加密解密 + 落库回读**，
跑完恢复现场（DB 中奖记录、tickets/grants/stash/messages 文件）。

判据不依赖环境残留：库里无带 tradeNo 的记录时自造一条，finally 删除。

复现：
  env -u PYTHONPATH -u VIRTUAL_ENV \\
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \\
    scripts/check_lottery_chain.py     # 期望 RESULT 27 / 27，退出码 0
"""
import http.cookiejar
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = '/Users/mac/sessionhd-rebuild'
sys.path.insert(0, ROOT)
from sxhd import crypto  # noqa: E402

BASE = 'http://127.0.0.1:18437'
ENC = ('/m/', '/weixin/', '/auth/')
DATA = os.path.join(ROOT, 'data')

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print('%s %s%s' % ('PASS' if cond else 'FAIL', name,
                       '' if cond else '  <<< ' + str(detail)[:400]))


cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def call(path, method='GET', body=None, form=None):
    req = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    elif form is not None:
        req.data = urllib.parse.urlencode(form).encode()
        req.add_header('Content-Type', 'application/x-www-form-urlencoded')
    try:
        r = op.open(req, timeout=15)
        status, text, hdrs = r.status, r.read().decode(), r.headers
    except urllib.error.HTTPError as e:
        status, text, hdrs = e.code, e.read().decode(), e.headers
    obj = None
    if path.startswith(ENC):
        try:
            obj = json.loads(crypto.decrypt_text(text))
        except Exception:
            obj = {'_undecryptable': text[:200]}
    return status, obj, text, hdrs


def snap(name):
    p = os.path.join(DATA, name)
    if os.path.exists(p):
        with open(p, 'rb') as f:
            return (True, f.read())
    return (False, None)


def restore(name, s):
    p = os.path.join(DATA, name)
    if s[0]:
        with open(p, 'wb') as f:
            f.write(s[1])
    elif os.path.exists(p):
        os.remove(p)


db = sqlite3.connect(os.path.join(DATA, 'state.db'))
db.row_factory = sqlite3.Row
trades = [dict(r) for r in db.execute(
    "SELECT tradeNo,status,verifyTime,identify,category FROM winning_record"
    " ORDER BY id DESC LIMIT 3")]
snap_files = {n: snap(n) for n in ('lottery_tickets.json',
                                   'lottery_grants.json',
                                   'lottery_prize_stash.json',
                                   'lottery_danmaku_messages.json')}
seeded_tn = None

try:
    # ── A 奖券领取 ────────────────────────────────────────────────
    s, o, _, _ = call('/weixin/lottery/ticketdraw/ticket?identify=ut-ticket-1')
    check('A1 我的券=空数组', s == 200 and isinstance(o.get('data'), list),
          (s, o))

    s, o, _, _ = call('/weixin/lottery/ticketdraw/join?identify=ut-ticket-1',
                      'POST', {'nickname': '单测嘉宾'})
    mine = o.get('data') or []
    check('A2 领券成功且映射 guestId',
          s == 200 and o.get('status') == 'ok' and mine
          and mine[0].get('identify') == 'ut-ticket-1'
          and int(mine[0].get('guestId') or 0) > 0, (s, o))

    s, o2, _, _ = call('/weixin/lottery/ticketdraw/ticket?identify=ut-ticket-1')
    check('A3 我的券回读一致',
          len(o2.get('data') or []) == 1
          and o2['data'][0].get('id') == mine[0].get('id'), o2)

    s, o3, _, h = call('/weixin/lottery/ticketdraw/ticket')
    sc = h.get_all('Set-Cookie') or []
    check('A4 匿名身份下发 cookie',
          s == 200 and any('sessionhd_identify=anon-' in x for x in sc), sc)

    s, o4, _, _ = call('/weixin/lottery/ticketdraw/join', 'POST',
                       {'nickname': 'cookie嘉宾'})
    row4 = (o4.get('data') or [None])[0]
    s, o5, _, _ = call('/weixin/lottery/ticketdraw/ticket')
    check('A5 cookie 身份粘住',
          bool(row4) and str(row4.get('identify', '')).startswith('anon-')
          and any(t.get('id') == row4.get('id')
                  for t in (o5.get('data') or [])), (row4, o5))

    # ── B 核销链接本地化 ─────────────────────────────────────────
    s, o, _, _ = call('/weixin/guest/winning/record/verifyurl')
    check('B1 核销链接指向本地核销页',
          s == 200 and str(o.get('data', '')).startswith(
              BASE + '/verify/winning?tradeNo='), o)

    # ── C 核销页 + 发放流水 ──────────────────────────────────────
    # 主库可能没有带 tradeNo 的中奖记录 —— 判据不依赖环境残留，自造一条并在 finally 删除。
    trade = next((t for t in trades if t['tradeNo']), None)
    if not trade:
        seeded_tn = 'UTVERIFY%d' % int(time.time())
        db.execute(
            "INSERT INTO winning_record (roundId,category,identify,guestId,"
            "nickname,avatar,prizeId,prizeName,prizeType,prizeImage,tradeNo,"
            "status,amount,whiteList,createTime,verifyTime)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (0, 'ticketdraw', 'ut-verify', 0, '单测核销', '', 0, 'UT奖品',
             'other', '', seeded_tn, '0', 0, '0',
             time.strftime('%Y-%m-%d %H:%M:%S'), ''))
        db.commit()
        trade = {'tradeNo': seeded_tn, 'status': '0', 'verifyTime': '',
                 'identify': 'ut-verify', 'category': 'ticketdraw'}
    if trade:
        tn = trade['tradeNo']
        s, _, text, _ = call('/verify/winning?tradeNo='
                             + urllib.parse.quote(tn))
        check('C1 核销页 GET 显示记录与按钮',
              s == 200 and '确认核销' in text and '订单号' in text, s)

        s, _, text2, _ = call('/verify/winning', 'POST', form={'tradeNo': tn})
        check('C2 核销页 POST 成功', s == 200 and '核销成功' in text2,
              (s, text2[:200]))

        row = db.execute("SELECT status, verifyTime FROM winning_record"
                         " WHERE tradeNo=?", (tn,)).fetchone()
        check('C3 落库 status=1 + verifyTime',
              row and str(row['status']) == '1' and row['verifyTime'],
              dict(row) if row else None)

        gf = json.load(open(os.path.join(DATA, 'lottery_grants.json')))
        check('C4 发放流水落盘', any(g.get('tradeNo') == tn for g in gf),
              gf[-2:])

        s, o, _, _ = call('/m/activity/lottery/grants')
        check('C5 流水接口可查',
              s == 200 and any(g.get('tradeNo') == tn
                               for g in (o.get('data') or [])), o)

        s, o, _, _ = call('/m/activity/lottery/grants/settle', 'POST',
                          {'tradeNo': tn, 'status': 'sent'})
        check('C6 打款状态机 pending->sent',
              s == 200 and (o.get('data') or {}).get('status') == 'sent', o)

        s, _, text3, _ = call('/verify/winning?tradeNo=NOPE999')
        check('C7 无效单号 404', s == 404 and '无效' in text3, s)
    else:
        check('C0 库里有中奖记录可用', False)

    # ── D 参与池 HTTP 层（entry.list）───────────────────────────
    s, o, _, _ = call('/m/activity/lottery/ticketdraws/entry/list')
    check('D1 参与池 lottery',
          s == 200 and isinstance(o.get('data'), list) and o['data']
          and 'identify' in o['data'][0], (s, str(o)[:200]))

    s, o, _, _ = call('/m/activity/winning/rains/entry/list')
    check('D2 参与池 winning',
          s == 200 and isinstance(o.get('data'), list) and o['data'],
          (s, str(o)[:200]))

    s, o, _, _ = call('/m/activity/lottery/danmakus/entry/list')
    check('D3 参与池 danmaku',
          s == 200 and isinstance(o.get('data'), list), (s, str(o)[:200]))

    s, o, _, _ = call('/m/activity/lottery/nosuchcat/entry/list')
    check('D4 未知类别 failure',
          s == 200 and o.get('status') == 'failure', o)

    # ── E lottery 客户端 get / record ───────────────────────────
    s, o, _, _ = call('/weixin/lottery/listdraw/get')
    check('E1 轮次快照（含 remainder）',
          s == 200 and isinstance(o.get('data'), dict)
          and o['data'].get('id') and 'remainder' in o['data'],
          (s, str(o)[:200]))

    if trade and trade.get('identify'):
        s, o, _, _ = call('/weixin/lottery/%s/record?identify=%s'
                          % (trade['category'],
                             urllib.parse.quote(trade['identify'])))
        check('E2 我的中奖记录按身份回读',
              s == 200 and isinstance(o.get('data'), list)
              and any(r.get('tradeNo') == trade['tradeNo']
                      for r in o['data']), (s, str(o)[:300]))
    else:
        s, o, _, _ = call('/weixin/lottery/danmaku/record?identify=x')
        check('E2 中奖记录接口形状（无可用身份，仅形状）',
              s == 200 and isinstance(o.get('data'), list), (s, str(o)[:200]))

    # ── F 聊天历史 ──────────────────────────────────────────────
    s, o, _, _ = call('/weixin/chat/message')
    check('F1 聊天历史=数组', s == 200 and isinstance(o.get('data'), list),
          (s, str(o)[:200]))

    # ── G ws/chat 弹幕端到端 ────────────────────────────────────
    try:
        import websocket
        ws = websocket.create_connection(
            'ws://127.0.0.1:18437/ws/chat?token=rebuildlocaltoken0001',
            timeout=6)
        body = 'UT弹幕-%d' % int(time.time())
        ws.send(json.dumps({'type': 'text', 'content': {'body': body}}))
        got = None
        deadline = time.time() + 6
        while time.time() < deadline:
            raw = ws.recv()
            try:
                msg = json.loads(crypto.decrypt_text(raw))
            except Exception:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
            if isinstance(msg, dict) and msg.get('router') == 'message':
                got = msg
                break
        ws.close()
        data = (got or {}).get('result', {}).get('data') or {}
        check('G1 ws/chat 回推裸对象转信封',
              bool(data) and (data.get('content') or {}).get('body') == body,
              got)
        s, o, _, _ = call('/weixin/chat/message')
        check('G2 弹幕落库可经 HTTP 拉回',
              any((m.get('content') or {}).get('body', '').startswith('UT弹幕')
                  for m in (o.get('data') or [])), (o.get('data') or [])[-2:])
    except Exception as e:
        check('G0 websocket 客户端可用', False, e)

    # ── H 奖品暂存按轮次分桶 ────────────────────────────────────
    s, _, _, _ = call('/m/activity/lottery/ticketdraws/prize', 'POST',
                      {'id': 9001, 'name': 'UT奖品A', 'hudongId': 888801})
    s, _, _, _ = call('/m/activity/lottery/ticketdraws/prize', 'POST',
                      {'id': 9002, 'name': 'UT奖品B', 'hudongId': 888802})
    s, oA, _, _ = call('/m/activity/lottery/ticketdraws/prize?hudongId=888801')
    check('H1 暂存分桶隔离 A',
          [r.get('name') for r in (oA.get('data') or [])] == ['UT奖品A'], oA)
    s, oB, _, _ = call('/m/activity/lottery/ticketdraws/prize?hudongId=888802')
    check('H2 暂存分桶隔离 B',
          [r.get('name') for r in (oB.get('data') or [])] == ['UT奖品B'], oB)
    s, oG, _, _ = call('/m/activity/lottery/ticketdraws/prize')
    check('H3 全局桶未被污染', (oG.get('data') or []) == [], oG)

    s, oR, _, _ = call('/m/activity/lottery/ticketdraws', 'POST',
                       {'id': 888801, 'name': 'UT轮次'})
    rd = oR.get('data') or {}
    names = [p.get('name') for p in (rd.get('winningPrizeList') or [])]
    check('H4 保存轮次并入本桶奖品', 'UT奖品A' in names, names)
    s, oB2, _, _ = call('/m/activity/lottery/ticketdraws/prize?hudongId=888802')
    check('H5 保存 A 不清 B 桶',
          [r.get('name') for r in (oB2.get('data') or [])] == ['UT奖品B'], oB2)
    if rd.get('id'):
        call('/m/activity/lottery/ticketdraws', 'DELETE', {'id': rd['id']})
finally:
    # 恢复现场
    for t in trades:
        db.execute("UPDATE winning_record SET status=?, verifyTime=?"
                   " WHERE tradeNo=?",
                   (t['status'], t['verifyTime'], t['tradeNo']))
    if seeded_tn:
        db.execute("DELETE FROM winning_record WHERE tradeNo=?", (seeded_tn,))
    db.commit()
    db.close()
    for n, s in snap_files.items():
        restore(n, s)
    print('--- 现场已恢复 ---')

print('RESULT', sum(results), '/', len(results))
sys.exit(0 if all(results) else 1)
