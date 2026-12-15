#!/usr/bin/env python3
"""api_gap.py — 以原站前端产物为规格，找出本地服务端缺失的接口。

做法：扫 output/{admin,screen,client,clientapp,webapps,customer} 的 JS，抽出
`m/...`、`weixin/...`、`verifier/...` 等接口路径，连同调用方法（get/post/...）
和调用点前后文；再对 --base 指向的本地实例逐个发 **GET** 探测（只读），
404 = 本地没有这条路由。路径后紧跟 `${` 的记为「前缀」（模板拼接，不一定是缺口）。

用法：
  python3 api_gap.py --base http://127.0.0.1:18500 [--root 仓库根] [--out gap.json]
  python3 api_gap.py --base ... --show /m/activity/game/ranking/detail   # 看某接口的全部调用点
默认拒绝探测 18437（线上）。
"""
import argparse, collections, json, os, re, sys, urllib.error, urllib.request

APPS = ('admin', 'screen', 'client', 'clientapp', 'webapps', 'customer')
PAT = re.compile(r'(?:\.(get|post|put|delete|patch)\(\s*)?["\'`]/?((?:m|weixin|auth|verifier|alone|required)/[A-Za-z0-9_\-/]+)(\$\{|["\'`?]\+?)')
# 已核实的误报：xlsx 日期格式串 `m/d/yy` 等
IGNORE = {'/m/d/yy', '/m/d/yy h:mm'}


def scan(root):
    eps = collections.defaultdict(lambda: {'apps': set(), 'methods': set(), 'prefix': False, 'sites': []})
    for app in APPS:
        for dp, _, fs in os.walk(os.path.join(root, 'output', app)):
            for f in fs:
                if not f.endswith('.js'):
                    continue
                p = os.path.join(dp, f)
                s = open(p, encoding='utf-8', errors='ignore').read()
                for m in PAT.finditer(s):
                    path = '/' + m.group(2).rstrip('/')
                    if path in IGNORE:
                        continue
                    e = eps[path]
                    e['apps'].add(app)
                    if m.group(1):
                        e['methods'].add(m.group(1).upper())
                    if m.group(3) == '${' or m.group(3).endswith('+'):
                        e['prefix'] = True
                    if len(e['sites']) < 6:
                        e['sites'].append({'file': os.path.relpath(p, root),
                                           'ctx': s[max(0, m.start() - 160):m.end() + 260]})
    return eps


def probe(base, path):
    try:
        urllib.request.urlopen(base + path, timeout=6)
        return 200
    except urllib.error.HTTPError as x:
        return x.code
    except Exception:
        return 'ERR'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', required=True)
    ap.add_argument('--root', required=True, help='被复刻站的仓库根（含 output/<端>/ 前端产物），如 ~/sessionhd-rebuild')
    ap.add_argument('--out')
    ap.add_argument('--show')
    a = ap.parse_args()
    if ':18437' in a.base:
        sys.exit('拒绝探测线上 18437：请对临时实例或 18500 跑')
    eps = scan(a.root)
    if a.show:
        e = eps.get(a.show.rstrip('/'))
        if not e:
            sys.exit('前端里没有这条路径')
        print(json.dumps({**e, 'apps': sorted(e['apps']), 'methods': sorted(e['methods'])},
                         ensure_ascii=False, indent=1))
        return
    rows = []
    for path in sorted(eps):
        e = eps[path]
        code = probe(a.base, path)
        rows.append({'path': path, 'status': code, 'prefix': e['prefix'],
                     'apps': sorted(e['apps']), 'methods': sorted(e['methods'])})
    cnt = collections.Counter(str(r['status']) for r in rows)
    gaps = [r for r in rows if r['status'] == 404 and not r['prefix']]
    pref = [r for r in rows if r['status'] == 404 and r['prefix']]
    print('前端接口 %d 条；本地状态 %s' % (len(rows), dict(cnt)))
    print('真缺口（404 且非前缀）%d 条；前缀型 404 %d 条' % (len(gaps), len(pref)))
    for r in gaps:
        print('  GAP  %-60s %s %s' % (r['path'], ','.join(r['methods']) or '?', ','.join(r['apps'])))
    for r in pref:
        print('  PRE  %-60s %s' % (r['path'], ','.join(r['apps'])))
    if a.out:
        json.dump(rows, open(a.out, 'w'), ensure_ascii=False, indent=1)
    sys.exit(1 if gaps else 0)


if __name__ == '__main__':
    main()
