#!/usr/bin/env python3
"""把 clientapp 实测成功的接口写成 data/decrypted/ 真值，供 recreate 生成桩"""
import json
import os

ROOT = '/Users/mac/sessionhd-rebuild'
src = json.load(open(f'{ROOT}/data/real/clientapp__api_probe.json', encoding='utf-8'))
out_dir = f'{ROOT}/data/decrypted'
os.makedirs(out_dir, exist_ok=True)

n = 0
for r in src['results']:
    resp = r.get('response')
    if not isinstance(resp, dict) or resp.get('status') != 'ok':
        continue
    path = r['path'].lstrip('/')
    fn = path.replace('/', '__') + '.json'
    json.dump(resp, open(os.path.join(out_dir, fn), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    n += 1
    print(f"  {r['method']:<6} {fn}")

print(f"\n共写出 {n} 条真值")
