#!/usr/bin/env python3
"""嘉宾端 WebSocket 探测 —— 打进抽奖池，拿真实中奖记录（tradeNo）。

调研结论（从 clientapp 打包代码里挖出来的，不是猜的）：

  · WS 基址 = `wss://<页面hostname>`   —— clientapp 的 Re() 最后一行
       function Re(){ ...; e='wss://'+window.location.hostname; return e }
       注意它前面拼的 '/client' 被这一行覆盖掉了，真正生效的是裸 hostname。
  · 通道 = `ws/<name>[?hudongCode=<code>]`
       实测：ws/winning?hudongCode=rain · ws/box?hudongCode=box · ws/dice?hudongCode=dice
             ws/pachinko · ws/chat · ws/ballot · ws/grade · ws/rush · ws/vote ·
             ws/opinion · ws/contract · ws/aloneVote
  · token = `GET /weixin/token`（axios baseURL 前缀是 `weixin/`），连上后拼 `?token=`
       o=function(e,t){ return new Promise(n=>{ r.get('token').then(r=>{
            e.indexOf('?')===-1 ? e+='?' : e+='&'; n(a(e+'token='+r,t)) }) }) }
  · 协议 = 发 `encryptText(JSON.stringify({router, data}))`，收 `decryptText(e.data)`
       心跳字面量 `heart`（**不加密**，唯一例外）
  · 抽奖入池 = `{router:'join', data:{...}}`；`winning.join.enter` / `prepare.join`
       中奖结果里带 `tradeNo`，正是 `verifier/verify/self` 需要的那个。

复用 probe_action_apis 里已经跑通的那套 helper（带重试 + 会话），
自己只加 WS 部分。

用法：
    python3 scripts/probe_ws.py --list                 # 只验 token/连接
    python3 scripts/probe_ws.py --code tiger           # 打 tiger 抽奖
    python3 scripts/probe_ws.py --code box --seconds 40
"""
import argparse
import json
import os
import ssl
import sys
import threading
import time

ROOT = '/Users/mac/sessionhd-rebuild'
sys.path.insert(0, ROOT)

import websocket  # websocket-client

from sxhd import crypto

# 复用跑通 18/18 的那套（exec 掉 main 定义之前的部分，避免它自动跑）
_src = open(os.path.join(ROOT, 'scripts/probe_action_apis.py')).read().split('if __name__')[0]
_H = {}
exec(compile(_src, 'probe_action_apis', 'exec'), _H)

call = _H['call']            # (method, path, body) -> (code, dict)，已带会话+重试
fresh_guest = _H['fresh_guest']
UID = _H['UID']
WS_HOST = 'client.sessionhd.com'


def ws_url(channel, token):
    sep = '&' if '?' in channel else '?'
    return f"wss://{WS_HOST}/{channel}{sep}token={token}"


def connect(channel, on_message, seconds=25, label=''):
    """连上通道并返回 ws（后台线程跑 run_forever）。

    必须等 on_open 真触发再发消息 —— 抢跑会立刻被服务端断开
    （实测：连接还没建好就 send，收到 `Connection to remote host was lost`）。
    """
    code, tok = call('GET', '/weixin/token')
    token = None
    if isinstance(tok, dict):
        d = tok.get('data')
        token = d if isinstance(d, str) else (d or {}).get('token') if isinstance(d, dict) else None
    print(f"  GET token -> [{code}] {json.dumps(tok, ensure_ascii=False)[:150]}")
    if not token:
        print("  ✗ 拿不到 token，连接无法建立")
        return None

    url = ws_url(channel, token)
    print(f"  连 {url[:120]}{label}")

    opened = threading.Event()

    def _open(w):
        print("  ✓ WS 已连接 —— **穿透成功**")
        try:
            w.send('heart')      # 心跳是不加密的（唯一例外）
            print("  → heart")
        except Exception as e:
            print(f"  ! heart 失败: {e}")
        opened.set()

    ws = websocket.WebSocketApp(
        url,
        on_open=_open,
        on_message=lambda w, m: on_message(w, m),
        on_error=lambda w, e: print(f"  ! error: {e}"),
        on_close=lambda w, a, b: print(f"  · closed ({a})"),
    )
    # 原站 SSL 抖动常见（UNEXPECTED_EOF_WHILE_READING），跟 HTTP 一样要重试
    for attempt in range(4):
        threading.Thread(target=ws.run_forever,
                         kwargs={'sslopt': {'cert_reqs': ssl.CERT_NONE}},
                         daemon=True).start()
        if opened.wait(timeout=12):
            time.sleep(1)
            return ws
        if attempt < 3:
            print(f"  · 第 {attempt+1} 次未连上，重试…")
            time.sleep(2)
            ws = websocket.WebSocketApp(
                url, on_open=_open,
                on_message=lambda w, m: on_message(w, m),
                on_error=lambda w, e: print(f"  ! error: {e}"),
                on_close=lambda w, a, b: print(f"  · closed ({a})"),
            )
    print("  ✗ 4 次均未连上")
    return None


def send(ws, router, data=None):
    """发 {router,data}。

    clientapp 的发送逻辑（chunk-45edc1b9）：
        let e = typeof n=='object' ? JSON.stringify(n) : n;
        e !== 'heart' && (e = t.encryptText(JSON.stringify(e)));
    也就是密文的明文是**被再包一层的引号 JSON 字符串**，不是裸 JSON。
    """
    payload = json.dumps({'router': router, 'data': data or {}}, ensure_ascii=False)
    enc = crypto.encrypt_text(json.dumps(payload))     # ← 双重 stringify
    try:
        ws.send(enc)
        print(f"  → {router} {json.dumps(data or {}, ensure_ascii=False)[:70]}")
    except Exception as e:
        print(f"  ! send 失败 {router}: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='tiger', help='抽奖 code（tiger/box/dice/lucky…）')
    ap.add_argument('--list', action='store_true', help='只验 token/连接')
    ap.add_argument('--seconds', type=int, default=25)
    ap.add_argument('--verify', action='store_true',
                    help='拿到 tradeNo 后立刻在同一会话内调 verifier/verify/self')
    a = ap.parse_args()

    g = fresh_guest()
    if not g:
        return

    if a.list:
        connect(f'ws/winning?hudongCode={a.code}', lambda w, m: None, 4)
        return

    got = []
    trade_nos = []

    def on_msg(w, m):
        try:
            txt = crypto.decrypt_text(m)
        except Exception:
            txt = m
        print(f"  ← {str(txt)[:240]}")
        got.append(txt)
        try:
            o = json.loads(txt)
        except Exception:
            return
        # 收集中奖对象里的 tradeNo
        res = o.get('result') if isinstance(o, dict) else None
        data = (res or {}).get('data') if isinstance(res, dict) else None
        if isinstance(data, list):
            for d in data:
                if isinstance(d, dict) and d.get('tradeNo'):
                    trade_nos.append(d['tradeNo'])
        elif isinstance(data, dict) and data.get('tradeNo'):
            trade_nos.append(data['tradeNo'])
        if trade_nos:
            print(f"  ★ tradeNo: {trade_nos[-1]}")

    ws = connect(f'ws/winning?hudongCode={a.code}', on_msg, a.seconds, ' (ws/winning)')
    if ws:
        send(ws, 'winning.join.enter')
        time.sleep(1)
        send(ws, 'join', {'_identity': g})
        time.sleep(1)
        send(ws, 'prepare.join', {'_identity': g})
        time.sleep(max(1, a.seconds - 8))

    print(f"\n收 {len(got)} 条消息，tradeNo {len(trade_nos)} 个")

    # ★ 关键：同一会话内立刻核销
    if a.verify and trade_nos:
        print("\n=== verifier/verify/self（同一会话）===")
        for tn in dict.fromkeys(trade_nos):
            c, r = call('POST', '/verifier/verify/self', {'tradeNo': tn})
            print(f"  tradeNo={tn}")
            print(f"    [{c}] {json.dumps(r, ensure_ascii=False)[:200] if not isinstance(r, str) else r[:200]}")
        print("\n=== 中奖记录 ===")
        for p in (f'/weixin/guest/winning/record?no=1&size=10', f'/verifier/verify/record'):
            c, r = call('GET', p)
            print(f"  {p.split('?')[0]}  [{c}] {json.dumps(r, ensure_ascii=False)[:220] if not isinstance(r, str) else r[:220]}")

    out = os.path.join(ROOT, 'data/real/ws_probe.json')
    with open(out, 'w') as f:
        json.dump({'code': a.code, 'guest': g,
                   'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'tradeNos': trade_nos, 'messages': got},
                  f, ensure_ascii=False, indent=2)
    print(f"已存档 {out}")


if __name__ == '__main__':
    main()
