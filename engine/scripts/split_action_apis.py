#!/usr/bin/env python3
"""把动作接口实测到的**全部真实响应**写成 data/decrypted/ 真值

与 split_clientapp_apis.py 的区别：这里不只收 status=ok，
把「业务态」回复（请等待主办方配置完成 / 直播未开启 / 奖品不存在 …）
也一并收进去 —— 它们同样是原站真实响应，复刻要保持一致。
"""
import json
import os

ROOT = '/Users/mac/sessionhd-rebuild'
out_dir = f'{ROOT}/data/decrypted'
os.makedirs(out_dir, exist_ok=True)

# 这些是提取噪声/第三方，不入库
SKIP = {
    '/weixin/content-length', '/weixin/content-type', '/weixin/set-cookie',
    '/weixin/game', '/weixin/other', '/weixin/user/get',
}

srcs = [f'{ROOT}/data/real/clientapp__api_probe.json',
        f'{ROOT}/data/real/clientapp__actions_probe.json']

n = 0
for src in srcs:
    if not os.path.exists(src):
        continue
    doc = json.load(open(src, encoding='utf-8'))
    for r in doc['results']:
        resp = r.get('response')
        if not isinstance(resp, dict) or r.get('code') != 200:
            continue
        path = r['path'].split('?')[0].lstrip('/')
        if not path or ('/' + path) in SKIP:
            continue
        if resp.get('status') in (None,) or '_err' in resp:
            continue
        fn = path.replace('/', '__') + '.json'
        json.dump(resp, open(os.path.join(out_dir, fn), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
        n += 1
        print(f"  {fn:<58} {json.dumps(resp, ensure_ascii=False)[:60]}")

print(f"\n共写出 {n} 条真值")
