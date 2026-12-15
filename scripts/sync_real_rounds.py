#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把原站抓到的 22 个互动功能真实数据写入复刻站（state.db），替换原来的假种子。
用法：python3 scripts/sync_real_rounds.py [--dry]
"""
import json, sys, os
sys.path.insert(0, '/opt/sessionhd-lottery/server')
import lottery_state as ls

SRC = '/opt/sessionhd-lottery/data/orig_lists_now.json'
DRY = '--dry' in sys.argv

def cat_of(path):
    seg = path.split('?')[0].rstrip('/').split('/')[-1]
    if seg == 'lotdraws':
        return 'lotdraw'
    if seg == 'welfares':
        return 'welfare'
    if seg.endswith('s') and len(seg) > 1:
        return seg[:-1]
    return seg

def main():
    d = json.load(open(SRC))
    total = 0
    for path, v in d.items():
        if v.get('status') != 200:
            print('skip(not 200)', path, v.get('status')); continue
        cat = cat_of(path)
        body = json.loads(v['dec'])
        rows = body.get('data')
        if not isinstance(rows, list):
            print('skip(no list)', path); continue
        old = ls.list_rounds(cat)
        print('==', cat, 'old', len(old), '-> new', len(rows), flush=True)
        if DRY:
            continue
        for r in old:
            ls.delete_round(cat, r['id'])
        for it in rows:
            saved = ls.save_round(cat, dict(it))
            total += 1
        now = ls.list_rounds(cat)
        print('   saved', len(now), [x.get('name') for x in now][:5], flush=True)
    print('TOTAL saved', total)

if __name__ == '__main__':
    main()
