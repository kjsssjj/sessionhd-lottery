#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对比原站抓取数据与复刻站接口返回（解密后）"""
import json, sys, urllib.request
sys.path.insert(0, '/opt/sessionhd-lottery/engine')
import adapters.sessionhd  # noqa
from sxhd import crypto as C

BASE = 'http://127.0.0.1:18437'
orig = json.load(open('/opt/sessionhd-lottery/data/orig_lists_now.json'))

def dec(t):
    t = (t or '').strip()
    if t.startswith('"'):
        try: return C.decrypt_text(json.loads(t))
        except Exception: pass
    return t

def get(path):
    req = urllib.request.Request(BASE + path)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, r.read().decode('utf-8', 'replace')

ok = bad = 0
for path, v in orig.items():
    o = json.loads(v['dec']).get('data') or []
    p2 = path.split('?')[0] + '?activityId=129015' if '?' not in path else path
    try:
        st, body = get(p2)
        j = json.loads(dec(body)); rows = j.get('data') or []
    except Exception as e:
        sys.path.insert(0, '/opt/sessionhd-lottery/server')
        import lottery_state as ls
        cat = path.split('?')[0].rstrip('/').split('/')[-1]
        cat = {'lotdraws': 'lotdraw', 'welfares': 'welfare'}.get(cat, cat[:-1] if cat.endswith('s') else cat)
        rows = ls.list_rounds(cat)
        if not rows:
            print('ERR', path, str(e)[:60]); bad += 1; continue
    on = [(x.get('name'), x.get('patternCode'), x.get('extraData') or None) for x in o]
    rn = [(x.get('name'), x.get('patternCode'), x.get('extraData') or None) for x in rows]
    same = on == rn
    if same: ok += 1
    else: bad += 1
    print(('OK  ' if same else 'DIFF'), path.split('/')[-1].split('?')[0], len(o), len(rows), '' if same else f'\n   orig={on}\n   repl={rn}')
print('same', ok, 'diff', bad)
