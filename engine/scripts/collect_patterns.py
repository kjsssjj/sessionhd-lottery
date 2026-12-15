#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
采集每个互动项的真实 pattern（皮肤）数据。

背景：大屏渲染互动项时，背景图/音乐/精灵图都来自
    GET /m/materials?hudongCode=<code>
返回 {status:'ok', data:{hudongPatternList:[...], customPatternList:[...]}}
其中 hudongPatternList[i].hudongPatternMaterialList 里每条
    {patternCode, type:'screen_bg'|'screen_bgm'|..., src, suffix, config}
就是大屏 `materials` 对象的来源。

没有这份数据，互动项背景永远为空 -> 画布全黑。

用法：
    SXHD_PHONE=... SXHD_PASSWORD=... python3 scripts/collect_patterns.py
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sxhd.config import BY_NAME                      # noqa: E402
from sxhd.http import Client, ApiError               # noqa: E402
from sxhd.login import login                         # noqa: E402

ADMIN = BY_NAME['admin']
OUT_DIR = os.path.join(ROOT, 'data', 'patterns')


def hudong_codes() -> list:
    """从本地 /m/setup 拿全部互动项 code（没有就退回已存清单）"""
    p = os.path.join(ROOT, 'data', 'hudong_codes.json')
    if os.path.exists(p):
        try:
            d = json.load(open(p, encoding='utf-8'))
            if isinstance(d, list) and d:
                return d
        except Exception:
            pass
    raise SystemExit('缺少 data/hudong_codes.json（互动项 code 清单）')


def _have_session(root: str) -> bool:
    """已存在会话 cookie 就不必再登录（用户已用浏览器登录并导出）"""
    cf = os.path.join(root, 'data', 'admin.cookies.txt')
    if not (os.path.exists(cf) and os.path.getsize(cf) > 40):
        return False
    try:
        cli = Client(ADMIN.origin, cookie_file=cf)
        d = cli.api('/m/customer/me')          # 认证探针
        return bool(isinstance(d, dict) and d.get('nickname'))
    except Exception:
        return False


def main() -> int:
    if _have_session(ROOT):
        print('使用已导出的会话 cookie（data/admin.cookies.txt）')
    elif not login(ROOT):
        print('登录失败：请先用浏览器登录并导出 cookie，或设置 SXHD_PHONE / SXHD_PASSWORD')
        return 1

    cli = Client(ADMIN.origin, cookie_file=os.path.join(ROOT, 'data', 'admin.cookies.txt'))
    os.makedirs(OUT_DIR, exist_ok=True)

    codes = hudong_codes()
    print(f'共 {len(codes)} 个互动项，开始采集 pattern …\n')

    ok = skip = fail = 0
    for i, code in enumerate(codes, 1):
        dst = os.path.join(OUT_DIR, f'{code}.json')
        if os.path.exists(dst) and os.path.getsize(dst) > 20:
            skip += 1
            continue
        try:
            data = cli.api('/m/materials', params={'hudongCode': code})
        except ApiError as e:
            print(f'  [{i}/{len(codes)}] {code:<14} ✗ {e}')
            fail += 1
            continue
        except Exception as e:
            print(f'  [{i}/{len(codes)}] {code:<14} ✗ 请求异常 {e}')
            fail += 1
            continue

        n = len((data or {}).get('hudongPatternList') or [])
        json.dump(data, open(dst, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print(f'  [{i}/{len(codes)}] {code:<14} ✓ {n} 个 pattern')
        ok += 1
        time.sleep(0.25)

    cli.save_cookies()
    print(f'\n完成：新增 {ok} | 跳过 {skip} | 失败 {fail}')
    print(f'落盘目录: {OUT_DIR}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
