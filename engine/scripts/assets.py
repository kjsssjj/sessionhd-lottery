#!/usr/bin/env python3
"""离线素材台账 CLI（core.assets + core.runtime_sweep）。

    python3 scripts/assets.py --root <项目> --site sessionhd              # 只检查，写台账
    python3 scripts/assets.py --root <项目> --site sessionhd --verify     # + 真解码 & sha256
    python3 scripts/assets.py --root <项目> --site sessionhd --sweep      # + 离线运行时巡检（需本地服务在跑）
    python3 scripts/assets.py --root <项目> --site sessionhd --apply      # 补齐：链接优先，缺才下载
    python3 scripts/assets.py --root <项目> --site sessionhd --apply --all  # 素材库全量
    python3 scripts/assets.py --root <项目> --site sessionhd --find <asset_id|URL片段|玩法|素材库id>
退出码：被引用素材有 错位/缺失/损坏 时为 1。
"""
import argparse
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import assets as A  # noqa: E402


def report(s, rt=None):
    print('被引用素材 %d 个，引用 %d 处；状态 %s' % (s['assets_used'], s['references'], s['status']))
    print('本地已到位 %.1f MB；真解码校验 %d 个' % (s['bytes_used_local'] / 1e6, s['integrity_checked']))
    for d, v in s['by_domain'].items():
        print('  %-6s %3d 个后台配置  %5d 个素材' % (d, v['owners'], v['assets']))
    for p in s['problems'][:40]:
        print('  ✗ %s %-8s %s  %s  (%s) %s' % (p['asset_id'], p['status'], p['should_be'], p['url'],
                                             ','.join(p['games'][:4]), p['note']))
    if len(s['problems']) > 40:
        print('  … 共 %d 个问题' % len(s['problems']))
    if rt:
        r = rt['summary']
        print('运行时巡检 %d 页 %.0fs：素材请求 %d（去重 %d）· 外链 %d · 本地失败 %d（静态 %d）' % (
            rt['pages'], rt['seconds'], r['runtime_asset_refs'], r['distinct_runtime_assets'],
            r['external_urls'], r['local_failed'], r['local_failed_static']))
        for e in rt['external'][:20]:
            print('  外链 %s  (%s)' % (e['url'][:110], ','.join(e['pages'][:3])))
        for e in rt['local_failed_static'][:20]:
            print('  本地失败 %s %s  (%s)' % (e['status'], e['url'][:110], ','.join(e['pages'][:3])))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--root', required=True, help='复刻站项目根目录')
    ap.add_argument('--site', required=True, help='adapters/<site>')
    ap.add_argument('--verify', action='store_true', help='真解码 + sha256（有缓存，重复跑很快）')
    ap.add_argument('--sweep', action='store_true', help='离线运行时巡检')
    ap.add_argument('--base', default='', help='巡检用本地服务地址（默认 site.ASSETS.runtime.base）')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--only', default='')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--delay', type=float, default=0.3)
    ap.add_argument('--find', default='')
    a = ap.parse_args(argv)
    importlib.import_module('adapters.%s' % a.site)
    led = A.Ledger(a.root)
    if a.find:
        led.lookup(a.find)
        return 0
    rt = None
    if a.sweep:
        from core import runtime_sweep
        rt = runtime_sweep.sweep(led, base=a.base or None, limit=a.limit, only=a.only)
    items = led.build(integrity=a.verify)
    if a.apply:
        led.place(items, delay=a.delay, full=a.all)
        items = led.build(integrity=a.verify)
    s = led.write(items)
    report(s, rt)
    print('台账: %s\n明细: %s\n各后台: %s/' % (led.manifest, led.manifest_csv, led.owners_dir))
    return 1 if s['problems'] else 0


if __name__ == '__main__':
    sys.exit(main())
