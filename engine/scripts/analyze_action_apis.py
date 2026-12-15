#!/usr/bin/env python3
"""对 probe 未成功的动作接口，从 clientapp JS 里挖出真实调用点（参数形状）"""
import glob
import json
import os
import re

ROOT = '/Users/mac/sessionhd-rebuild'
d = json.load(open(f'{ROOT}/data/real/clientapp__api_probe.json', encoding='utf-8'))

bad = []
for r in d['results']:
    resp = r.get('response')
    ok = isinstance(resp, dict) and resp.get('status') == 'ok'
    if not ok:
        bad.append(r)

print(f"未成功 {len(bad)} 条\n")

files = glob.glob(f'{ROOT}/output/clientapp/js/*.js')
blobs = {os.path.basename(f): open(f, encoding='utf-8', errors='replace').read()
         for f in files}

report = []
for r in bad:
    p = r['path']
    # 在 JS 里找调用点
    seg = None
    where = None
    tail = p.split('/')[-1]
    for fn, s in blobs.items():
        for m in re.finditer(re.escape(tail), s):
            i = m.start()
            ctx = s[max(0, i - 320): i + 320]
            if '.get(' in ctx or '.post(' in ctx or '.delete(' in ctx:
                seg, where = ctx, fn
                break
        if seg:
            break
    report.append({'method': r['method'], 'path': p, 'code': r['code'],
                   'resp': json.dumps(resp, ensure_ascii=False)[:120],
                   'file': where, 'call': seg})

for x in report:
    print("=" * 74)
    print(f"{x['method']:<6} {x['path']}   [{x['code']}] {x['resp'][:60]}")
    if x['call']:
        print(f"  @{x['file']}")
        print("  " + x['call'].replace('\n', ' ')[:600])
    else:
        print("  （JS 里未找到调用点）")
    print()

json.dump(report, open(f'{ROOT}/data/real/clientapp__actions_context.json', 'w', encoding='utf-8'),
          ensure_ascii=False, indent=1)
