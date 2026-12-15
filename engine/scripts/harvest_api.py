#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
接口全量采集驱动 —— 合并「真实流量录制」+「静态分析」+「已知关键接口」，
逐个回放抓取，并对分页接口翻页取全。

用法：
    python3 scripts/harvest_api.py            # 全部
    python3 scripts/harvest_api.py admin      # 只采后台
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sxhd.config import BY_NAME                    # noqa: E402
from sxhd.http import Client, ApiError             # noqa: E402
from sxhd.api_harvest import normalize_calls, replay  # noqa: E402

ADMIN = BY_NAME['admin']
OUT = os.path.join(ROOT, 'data', 'api2')

# 真实流量录下来的（浏览器里走一遍后台得到的）
RECORDED_FILE = os.path.expanduser(
    '~/.hermes/cache/browser-use/workspace/'
    'local-bb2ff2f451364ac366003acf0788f3daa2c32295f1a1deee9be60cb2d51e5edb/admin_calls.json')

# 关键接口（真实流量里出现 + 已验证有数据）
KEY_CALLS = [
    '/m/customer/me',
    '/m/customer/account',
    '/m/customer/activities?no=1&size=5',
    '/m/customer/activity/setup/current',
    '/m/customer/platform/share',
    '/m/activity/setup/activity/hudong',
    '/m/activity/setup/signin',
    '/m/activity/starter/setting',
    '/m/activity/starter/myprize',
    '/m/activity/join/types',
    '/m/activity/guest/winning/records/count',
    '/m/hudong/categories',
    '/m/hudong/patterns',
    '/m/material/libraries',
    '/m/materials?category=custom&tag=&name=&type=image&no=1&size=11',
    '/m/tieredGuestsPrices',
    '/m/customer/officeApps/list',
    '/m/keep',
    '/dictionaries?groupCode=activity_join_type',
    '/dictionaries?groupCode=activity_version',
    '/dictionaries?groupCode=activity_status',
    '/vcode/m/status?type=bind_mobile',
]

# 需要翻页取全的（路径 -> 每页大小）
PAGINATED = {'/m/material/libraries': 100}


def main() -> int:
    only = sys.argv[1] if len(sys.argv) > 1 else None
    if only and only != 'admin':
        print('目前只支持 admin（大屏/客户端接口需各自会话）')
        return 0

    calls_raw = list(KEY_CALLS)
    if os.path.exists(RECORDED_FILE):
        try:
            rec = json.load(open(RECORDED_FILE, encoding='utf-8'))
            calls_raw += [r for r in rec if isinstance(r, str)]
            print(f'并入真实流量录制 {len(rec)} 条')
        except Exception as e:
            print(f'录制文件读取失败: {e}')

    calls = normalize_calls(calls_raw, ADMIN.origin)
    print(f'归一后 {len(calls)} 个唯一接口（已滤除埋点/静态资源/客服）\n')

    res = replay(ADMIN.origin, calls, OUT,
                 cookie_file=os.path.join(ROOT, 'data', 'admin.cookies.txt'))

    print(f"回放：成功 {res['ok']} | 需登录 {res['need_auth']} | 错误 {res['error']} / 共 {res['total']}\n")

    # 分页取全
    cli = Client(ADMIN.origin, cookie_file=os.path.join(ROOT, 'data', 'admin.cookies.txt'))
    for path, size in PAGINATED.items():
        agg = []
        page = 1
        while page <= 20:
            try:
                d = cli.api(f'{path}?no={page}&size={size}')
            except Exception as e:
                print(f'  {path} 第 {page} 页失败: {e}')
                break
            items = (d or {}).get('dataList') or (d or {}).get('content') or (d or {}).get('list') or []
            if not items:
                break
            agg += items
            total = (d or {}).get('totalElements')
            print(f'  {path} 第 {page} 页 +{len(items)}（累计 {len(agg)}/{total}）')
            if total and len(agg) >= total:
                break
            page += 1
            time.sleep(0.2)
        if agg:
            fn = os.path.join(OUT, path.strip('/').replace('/', '_') + '__full.json')
            json.dump(agg, open(fn, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print(f'  → 落盘 {fn}（{len(agg)} 条）')
        time.sleep(0.3)

    n = len([f for f in os.listdir(OUT) if f.endswith('.json')])
    print(f'\n完成，{OUT} 共 {n} 个文件')
    return 0


if __name__ == '__main__':
    sys.exit(main())
