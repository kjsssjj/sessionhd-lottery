#!/usr/bin/env python3
"""从 clientapp（手机端主应用）静态提取全部接口调用

客户端 axios 调用形如：
    X.get(`guest/signin/do`)
    X.post(`verifier/verify/self`, {...})
    X.get('activity/setup')
baseURL 由拦截器补平台前缀（默认 weixin），所以相对路径要还原成 /weixin/<path>。

输出：data/clientapp_endpoints.json
"""
import glob
import json
import os
import re

ROOT = '/Users/mac/sessionhd-rebuild'
JS = f'{ROOT}/output/clientapp/js'

# 相对路径的接口调用（模板串或引号串）
RE_CALL = re.compile(
    r"""\.(get|post|put|delete|patch|head|options)\(\s*(?:`([^`]{2,120})`|['"]([^'"]{2,120})['"])""",
    re.I)
# 明显的非接口（纯变量、内联样式等）
SKIP = re.compile(r'^[.\w]+$|^(data:|blob:|http|//|\{|\()')

# WS 通道名
RE_WS = re.compile(r"""['"`]([a-z_]+(?:\.[a-z_]+)+)['"`]""")

by_file = {}
for f in sorted(glob.glob(JS + '/*.js')):
    s = open(f, encoding='utf-8', errors='replace').read()
    hits = []
    for m in RE_CALL.finditer(s):
        method = m.group(1).upper()
        path = (m.group(2) or m.group(3) or '').strip()
        if not path or SKIP.match(path) or '{' in path and path.count('{') > 3:
            continue
        # 去掉查询串里的模板
        base = path.split('?')[0].strip('/')
        if not base or '/' not in base and '.' in base:
            continue
        hits.append({'method': method, 'path': '/' + base,
                     'raw': path, 'file': os.path.basename(f)})
    if hits:
        by_file[os.path.basename(f)] = hits

# 去重
uniq = {}
for fn, hits in by_file.items():
    for h in hits:
        k = (h['method'], h['path'])
        if k not in uniq:
            uniq[k] = {'method': h['method'], 'path': h['path'], 'files': [fn]}

# 前缀还原 —— 客户端 axios 的 baseURL 规则（见 index.js 的拦截器）：
#   Vt = ['auth/', 'verifier/']  命中 → 绝对路径
#   其余一律前缀平台名（默认 weixin）→ /weixin/<path>
ABS_PREFIXES = ('auth/', 'verifier/', 'weixin/')


def _full(path: str) -> str:
    p = path.lstrip('/')
    if p.startswith(ABS_PREFIXES):
        return '/' + p
    return '/weixin/' + p


PREFIXED = []
for (m, p), v in uniq.items():
    v['full'] = _full(p)
    PREFIXED.append(v)

PREFIXED.sort(key=lambda x: (x['full'], x['method']))

out = {'count': len(PREFIXED), 'endpoints': PREFIXED}
json.dump(out, open(f'{ROOT}/data/clientapp_endpoints.json', 'w', encoding='utf-8'),
          ensure_ascii=False, indent=1)

print(f"clientapp 静态提取接口 {len(PREFIXED)} 条\n")
for v in PREFIXED:
    print(f"  {v['method']:<5} {v['full']:<46} {','.join(v['files'])[:44]}")
