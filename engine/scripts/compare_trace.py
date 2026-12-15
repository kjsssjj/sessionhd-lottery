#!/usr/bin/env python3
"""caiji/scripts/compare_trace.py —— 轨迹对照（等价性验收）。判据：退出码 0 = 等价。

    # 一比一：两份转录文件直接比（最快，无需浏览器）
    python3 caiji/scripts/compare_trace.py --ref data/real/transcript_screen.json \
                                     --got data/real/transcript_screen.json

    # 基线模式：录一次当基线，之后每次录完跟基线比（回归检测）
    python3 caiji/scripts/compare_trace.py --app screen --save-baseline
    python3 caiji/scripts/compare_trace.py --app screen

    # 对原站：本地录 + 线上录，两份比（需要线上 cookie；站点不稳，可能 FLAKY）
    python3 caiji/scripts/compare_trace.py --app screen --live

退出码：0 = 等价；1 = 不等价（含 MISSING/EXTRA/METHOD_DIFF/ORDER_DIFF/DIFF）；
        2 = 无法判定（任一方 ok=False）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adapters.sessionhd  # noqa: F401  —— import 即注册站点 config/codec
from core import context, trace_compare as C, transcript as T

# 与等价性无关的噪声路径（favicon / 静态资源等），比对时忽略
IGNORE_HTTP = [
    '/favicon.ico',
    # 桌面端自动更新探测（Electron 壳在本地会查，线上按平台/时序未必查）
    '/cdn-static/apps/releases/sxhd-desktop-app/latest-mac.yml',
    '/cdn-static/releases/yiqudanmu/arm64-mac.yml',
]
# 协议噪声：心跳是否落在采样窗口内属时序，不算行为差异
IGNORE_WS = ['heart']

# 「送达层」本地化归一一：复刻把下列主机改写为站内路径（写盘字节仍保真）。
# 等价性看的是**同一请求**，不是同一字符串 —— 不归一会把每条 CDN 请求
# 判成一 MISSING + 一 EXTRA（client/clientapp 实测全是这类假红）。
_SITE_CANON = (
    ('https://static.newstartjx.com/', '/cdn-static/'),
    ('https://res.sessionhd.newstartjx.com/', '/cdn-res/'),
    ('https://rumt-zh.com/', '/_rumt/'),
)


def _canon_http(tr, app):
    """把两侧 http 的 u 压成同一「站内规范路径」：主机映射 + 剥 /<app> 前缀。"""
    if not isinstance(tr, dict):
        return tr
    ap = ('/' + app) if app else ''
    for h in (tr.get('http') or []):
        u = str(h.get('u') or '')
        for pref, repl in _SITE_CANON:
            if u.startswith(pref):
                u = repl.rstrip('/') + u[len(pref) - 1:]
                break
        if ap and u.startswith(ap + '/'):
            u = u[len(ap):]
        h['u'] = u
    return tr


def load(path: str):
    if not os.path.exists(path):
        return None
    try:
        return json.loads(open(path, encoding='utf-8').read())
    except Exception as e:
        print(f"  读取失败 {path}: {type(e).__name__}")
        return None


def capture(app: str, actions, wait: int, live: bool, base: str):
    """录一份（live=True 时对线上 origin）。"""
    cfg = context.config()
    if live:
        app_obj = cfg.BY_NAME.get(app)
        if not app_obj:
            print(f"  ✗ 未知端 {app}")
            return None
        # ★ 线上真入口用 site.py 的 entry：
        #   clientapp 的 origin 根是 client 壳（请稍后…），真入口在 CDN 构建；
        #   其余端 entry 以 / 开头，回 origin + entry（与根等价）。
        ent = app_obj.entry or '/'
        if ent.startswith('http'):
            # AGENTS-PITFALLS 23：CDN 绝对入口（clientapp）的 API 基址会落在
            # CDN 主机，缺活动上下文/会话，线上页永远 boot 不起来 —— A/B 不可判。
            print("  ⚠ %s 线上真入口是 CDN 绝对地址（缺活动上下文），"
                  "A/B 不可判 —— 见 AGENTS-PITFALLS 23" % app)
            return None
        url = app_obj.origin.rstrip('/') + ent
        cookie = f"data/{app}.cookies.txt"
    else:
        url = f"{base.rstrip('/')}/{app}/"
        cookie = f"data/{app}.cookies.txt"

    cookies = T.load_cookies(cookie)
    print(f"  录制: {'线上' if live else '本地'} {url}  cookie={'有' if cookies else '无'}")
    return T.capture(url, actions=actions, wait_ms=wait, cookies=cookies)


def main() -> int:
    ap = argparse.ArgumentParser(description='轨迹对照（等价性验收）')
    ap.add_argument('--app', help='端名（用于录制/默认路径）')
    ap.add_argument('--ref', help='参考转录文件（给了就不录）')
    ap.add_argument('--got', help='被比较转录文件（给了就不录）')
    ap.add_argument('--base', default='http://127.0.0.1:18437')
    ap.add_argument('--actions', default='[]', help='JSON 动作列表或文件路径')
    ap.add_argument('--wait', type=int, default=5000)
    ap.add_argument('--save-baseline', action='store_true', help='录一份并存为基线')
    ap.add_argument('--live', action='store_true', help='同时对线上录一份并比较')
    ap.add_argument('--no-order', action='store_true', help='跳过顺序比较')
    args = ap.parse_args()

    if args.actions.strip().startswith('['):
        actions = json.loads(args.actions)
    elif os.path.exists(args.actions):
        actions = json.load(open(args.actions, encoding='utf-8'))
    else:
        actions = []

    base_path = f"data/real/trace_baseline_{args.app}.json" if args.app else None

    # ---- 模式 A：直接比两个文件
    if args.ref and args.got:
        ref, got = load(args.ref), load(args.got)
        if not ref or not got:
            return 2
        ref, got = _canon_http(ref, args.app), _canon_http(got, args.app)
        r = C.compare(ref, got, strict_order=not args.no_order,
                      ignore_http_paths=IGNORE_HTTP, ignore_ws=IGNORE_WS)
        print(f"\n[compare] {args.ref}  vs  {args.got}")
        print(C.format_report(r))
        return 0 if r['equivalent'] else 1

    if not args.app:
        ap.error('给 --app，或同时给 --ref 与 --got')

    # ---- 模式 B：存基线
    if args.save_baseline:
        tr = capture(args.app, actions, args.wait, live=False, base=args.base)
        if not tr or not tr.get('ok'):
            print("  ✗ 录制失败，未存基线")
            return 2
        T.save(_canon_http(tr, args.app), base_path)
        print(f"  ✓ 基线已存: {base_path}")
        print(C.format_report(C.compare(tr, tr)))
        return 0

    # ---- 模式 C：录 + 比
    ref = None
    if args.live:
        ref = capture(args.app, actions, args.wait, live=True, base=args.base)
        if ref is None:
            return 2
        if not ref.get('ok'):
            print("  ⚠ 线上录制未拿到钩子数据 —— 无法判定（站点不稳时属正常）")
            return 2
    else:
        if not base_path:
            return 2
        ref = load(base_path)
        if ref is None:
            print(f"  ✗ 没有基线 {base_path} —— 先跑 --save-baseline")
            return 2

    got = capture(args.app, actions, args.wait, live=False, base=args.base)
    if got is None:
        return 2

    ref, got = _canon_http(ref, args.app), _canon_http(got, args.app)
    r = C.compare(ref, got, strict_order=not args.no_order, ignore_http_paths=IGNORE_HTTP, ignore_ws=IGNORE_WS)
    label = '原站 vs 复刻' if args.live else f'基线({base_path}) vs 本次'
    print(f"\n[compare] {label}")
    print(C.format_report(r))
    # ★ 不再覆盖权威转录 data/real/transcript_<app>.json（B5 时序规格读它；
    #   2026-12-11 实测：比较器跑一次就把 frame.* OUT 证据冲掉 → B5 假红）。
    #   被比较方另存 compare_got_<app>.json，供人工复核。
    try:
        T.save(got, f"data/real/compare_got_{args.app}.json")
    except Exception:
        pass
    if r['equivalent']:
        return 0
    return 1 if got.get('ok') else 2


if __name__ == '__main__':
    raise SystemExit(main())
