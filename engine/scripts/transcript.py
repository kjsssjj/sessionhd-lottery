#!/usr/bin/env python3
"""scripts/transcript.py —— 录一次双向流量转录（等价性仪器的入口）。

    python3 scripts/transcript.py --app screen
    python3 scripts/transcript.py --app client --actions '[{"click":"立即参与"},{"wait":3000}]'
    python3 scripts/transcript.py --app webapps --url http://127.0.0.1:18437/webapps/#/pages/other/rush
    python3 scripts/transcript.py --app client --methods-out   # 顺带导出 {path: method}

产出：data/real/transcript_<app>.json（含 WS 双向 + HTTP 方法/路径/状态 + 错误）
打印：上行 router / 下行 router / HTTP(方法+路径+状态)

★ 用法约束（踩过）：
  · 钩子必须在「导航之前」注入 —— 本脚本用 playwright 的 add_init_script，已在 goto 前调用
  · 若手工用 CDP，注册后**必须在同一个 target 内 goto**；`new_tab(目标)` 会开新 target，钩子丢失、抓到 0 条
  · 上行/下行都是密文，脚本用 core.context.decrypt_text 解（站点适配器注册）
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adapters.sessionhd  # noqa: F401  —— import 即注册站点 config/codec
from core import context, transcript as T

ACTIONS_FILE_HELP = 'JSON 数组或指向 JSON 文件的路径'
load_cookies = T.load_cookies          # 通用实现住在 core，脚本共用


def main() -> int:
    ap = argparse.ArgumentParser(description='录一次双向流量转录')
    ap.add_argument('--app', help='端名（用于默认 URL / cookie / 输出名）')
    ap.add_argument('--url', help='目标 URL（不给则用 --base + app）')
    ap.add_argument('--base', default='http://127.0.0.1:18437', help='本地基址')
    ap.add_argument('--actions', default='[]', help=ACTIONS_FILE_HELP)
    ap.add_argument('--wait', type=int, default=5000, help='导航后基础等待毫秒')
    ap.add_argument('--out', help='输出路径（默认 data/real/transcript_<app>.json）')
    ap.add_argument('--cookies', help='cookie 文件（默认 data/<app>.cookies.txt）')
    ap.add_argument('--methods-out', action='store_true',
                    help='额外导出 {path: method} 到 data/real/methods_<app>.json')
    ap.add_argument('--headed', action='store_true', help='显示浏览器窗口')
    args = ap.parse_args()

    if not args.url and not args.app:
        ap.error('至少给 --url 或 --app')

    url = args.url or f"{args.base.rstrip('/')}/{args.app}/"
    if args.actions.strip().startswith('['):
        actions = json.loads(args.actions)
    elif os.path.exists(args.actions):
        actions = json.load(open(args.actions, encoding='utf-8'))
    else:
        actions = []

    cookie_path = args.cookies or (f"data/{args.app}.cookies.txt" if args.app else None)
    cookies = load_cookies(cookie_path) if cookie_path else None

    print(f"[transcript] {url}")
    print(f"  钩子: 加载前注入 · 等待 {args.wait}ms · {len(actions)} 个动作 · "
          f"cookie {'有' if cookies else '无'}")
    tr = T.capture(url, actions=actions, wait_ms=args.wait, headless=not args.headed)

    # 存原始转录（含密文原样）
    default_out = f"data/real/transcript_{args.app}.json" if args.app else 'data/real/transcript.json'
    out = T.save(tr, args.out or default_out)

    s = T.summarize(tr)
    print(f"\n  ok={s['ok']}  WS 帧={s['ws_total']}  HTTP={len(s['http'])}  未解码={s['undecoded']}")
    print(f"  上行: {s['up'] or '（无）'}")
    print(f"  下行: {s['down'] or '（无）'}")
    print("  HTTP:")
    for h in s['http']:
        b = f"  body={h['body'][:60]}" if h.get('body') else ''
        print(f"    {h['method']:6} {h['st']}  {h['path']}{b}")
    if s['err']:
        print(f"  错误 {len(s['err'])} 条：")
        for e in s['err'][:5]:
            print(f"    {e.get('msg', e)}")
    if s['steps']:
        print("  步骤:")
        for st in s['steps']:
            print(f"    {st}")
    print(f"\n  已存: {out}")

    if args.methods_out:
        mm = T.method_map(tr)
        mp = (args.out or default_out).replace('transcript_', 'methods_')
        T.save(mm, mp)
        non_get = {k: v for k, v in mm.items() if v != 'GET'}
        print(f"  方法表: {mp}（{len(mm)} 条，其中非 GET {len(non_get)} 条）")
        for k, v in list(non_get.items())[:20]:
            print(f"    {v:6} {k}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
