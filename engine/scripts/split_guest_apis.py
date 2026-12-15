#!/usr/bin/env python3
"""把 data/real/client__guest_flow.json 拆成逐接口的 decrypted 文件

recreate.py 从 data/decrypted/<路径>.json 生成接口桩（/ 换成 __）。
"""
import json
import os
import re
import urllib.parse

ROOT = '/Users/mac/sessionhd-rebuild'
src = json.load(open(f'{ROOT}/data/real/client__guest_flow.json', encoding='utf-8'))
out_dir = f'{ROOT}/data/decrypted'
os.makedirs(out_dir, exist_ok=True)

n = 0
for c in src.get('calls', []):
    path = c['path'].split('?')[0].lstrip('/')
    if not path:
        continue
    fn = path.replace('/', '__') + '.json'
    body = c.get('response')
    if body is None:
        continue
    # 保留原站字段形状；补上信封里缺的
    doc = body if isinstance(body, dict) else {'data': body}
    json.dump(doc, open(os.path.join(out_dir, fn), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print(f"  {fn:<52} {json.dumps(doc, ensure_ascii=False)[:70]}")
    n += 1

print(f"\n共写出 {n} 个接口真值")
