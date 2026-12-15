#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把浏览器内 fetch 落盘的 /m/hudong/patterns 密文合并进本地存档。

背景
----
`data/decrypted/m__hudong__patterns.json` 原先只有 ranking / honored 两条
采集记录。复刻端 `extra_routes._pattern_rows(code)` 对没有存档的 hudongCode
合成单条「默认风格」——这正是「年会签到缺羊年/马年风格」「区域签到缺
地图/统计风格」「3D抽奖缺 9 种风格」三处 UI 差异的根因。

线上取证方式（不打扰用户可见浏览器）
------------------------------------
在原站标签内 `fetch('/m/hudong/patterns?hudongCode=X')` 返回密文，
用 Playwright MCP `browser_evaluate` 的 filename 参数落盘到临时目录，
本脚本读回、`sxhd.crypto.decrypt_text` 解密、合并进存档。

用法
----
    python3 scripts/collect_patterns_live.py <密文json文件> [更多文件...]

每个文件是 {hudongCode: 密文字符串} 的 JSON（由 browser_evaluate 产出）。

判据
----
- 输出各 code 的风格条数；annual/area/three 必须分别出现
  羊年风格/马年风格、地图风格/统计风格、默认风格+年会风格等；
- 存档合并后按 hudongCode 去重：线上新数据覆盖同名 code，其余保留。

反例
----
- 文件里混入 'ERR' 或截断密文（浏览器端 slice 过）→ 跳过并打印；
- 存档无 data 列表结构（status/message 响应）→ 视为空，不覆盖已有。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from sxhd import crypto  # noqa: E402

STORE = os.path.join(ROOT, 'data', 'decrypted', 'm__hudong__patterns.json')


def load_rows(path):
    """密文 JSON → {hudongCode: [patternRow...]}；失败项打印并跳过。"""
    out = {}
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    if isinstance(raw, str):
        raw = json.loads(raw)
    for code, enc in raw.items():
        if not enc or enc in ('ERR',) or str(enc).startswith('ERR'):
            print('  skip %-12s ERR' % code)
            continue
        try:
            obj = json.loads(enc)
            if isinstance(obj, str):
                obj = json.loads(crypto.decrypt_text(obj))
        except Exception as e:
            print('  skip %-12s %s' % (code, str(e)[:50]))
            continue
        rows = obj.get('data') if isinstance(obj, dict) else None
        if isinstance(rows, list) and rows:
            out[code] = rows
    return out


def main():
    files = sys.argv[1:]
    if not files:
        print('用法: python3 scripts/collect_patterns_live.py <密文json...>')
        return 1
    merged = {}
    for p in files:
        print('读取', os.path.basename(p))
        merged.update(load_rows(p))
    print('解出 %d 个 hudongCode，共 %d 条风格' %
          (len(merged), sum(len(v) for v in merged.values())))

    old = {'status': 'ok', 'message': '', 'data': []}
    if os.path.exists(STORE):
        with open(STORE, encoding='utf-8') as f:
            old = json.load(f)
    rows = [r for r in (old.get('data') or []) if isinstance(r, dict)]
    keep = [r for r in rows if (r.get('hudongCode') or '') not in merged]
    new = []
    for code, items in merged.items():
        new.extend(items)
    with open(STORE, 'w', encoding='utf-8') as f:
        json.dump({'status': 'ok', 'message': '', 'data': keep + new}, f,
                  ensure_ascii=False, indent=1)
    print('存档：保留 %d 条旧记录 + 写入 %d 条新记录（覆盖 %d 个 code）' %
          (len(keep), len(new), len(merged)))
    for code in ('annual', 'area', 'three'):
        names = [r.get('name') for r in merged.get(code) or []]
        print('  %-8s %d 条：%s' % (code, len(names), names[:6]))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
