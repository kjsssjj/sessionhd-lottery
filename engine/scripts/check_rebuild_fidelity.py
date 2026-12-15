#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建产物字节保真回归 —— 改 adapters/*/rebuild.py 前后必须跑。

为什么需要它：
  `rebuild.py` 里绝大部分是**模板字符串**，生成 server/{routes,state,ws,app,run}.py。
  这些产物必须逐字节稳定（复刻要求「与线上一模一样」），而
  「把硬编码抽成常量」这种看似无害的改动，很容易多/少一个空格、
  或把一个 f-string 改成普通字符串，从而**静默改变产物**。

用法：
  python3 scripts/check_rebuild_fidelity.py            # 与上次快照比对
  python3 scripts/check_rebuild_fidelity.py --save      # 建立/刷新快照
  python3 scripts/check_rebuild_fidelity.py --against <dir>   # 与指定目录比

比对范围：生成产物的 sha256 + 字节数（不看行号，避免误导）。
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from adapters.sessionhd import rebuild as R          # noqa: E402

FILES = ('routes.py', 'state.py', 'ws.py', 'app.py', 'run.py')
SNAP = os.path.join(ROOT, 'data', 'rebuild_fidelity.json')
# 生成器的输入：换个空 root 也要能跑，所以显式列出依赖
INPUTS = (('data', 'decrypted'), ('output', 'analysis'))


def _stage(root: str) -> None:
    """把生成器需要的输入软链/复制到一个临时 root。"""
    for parts in INPUTS:
        src = os.path.join(ROOT, *parts)
        dst = os.path.join(root, *parts)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)


def _digest(root: str) -> dict:
    out = {}
    for fn in FILES:
        p = os.path.join(root, 'server', fn)
        if not os.path.exists(p):
            out[fn] = None
            continue
        b = open(p, 'rb').read()
        out[fn] = {'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()}
    return out


def generate() -> dict:
    """在临时 root 里生成一次，返回产物指纹（不碰仓库里的 server/）。"""
    tmp = tempfile.mkdtemp(prefix='rbfid_')
    try:
        _stage(tmp)
        # recreate 会 print 一堆 ✓，这里静音以免污染本脚本输出
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            R.recreate(tmp)
        return _digest(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--save', action='store_true', help='把当前指纹写成新快照')
    ap.add_argument('--against', metavar='DIR', help='与某个已有 server/ 目录比对')
    a = ap.parse_args()

    cur = generate()

    if a.against:
        ref = _digest(a.against)
        label = f'目录 {a.against}'
    elif a.save:
        os.makedirs(os.path.dirname(SNAP), exist_ok=True)
        json.dump(cur, open(SNAP, 'w', encoding='utf-8'), indent=1, sort_keys=True)
        print(f'已写快照: {SNAP}')
        for fn, d in cur.items():
            print(f"  {fn:12} {d['bytes']:>8}B  {d['sha256'][:16]}")
        return 0
    elif os.path.exists(SNAP):
        ref = json.load(open(SNAP, encoding='utf-8'))
        label = '快照 ' + os.path.relpath(SNAP, ROOT)
    else:
        print('✗ 没有快照。先跑一次 --save 建基线。')
        return 2

    bad = []
    print(f'比对对象: {label}\n')
    for fn in FILES:
        c, r = cur[fn], ref.get(fn)
        if r is None:
            print(f"  ? {fn:12} 基线里没有")
            continue
        if c is None:
            bad.append(fn)
            print(f"  ✗ {fn:12} 本次没有生成")
            continue
        same = c['sha256'] == r['sha256']
        if not same:
            bad.append(fn)
        print(f"  {'✓' if same else '✗'} {fn:12} {c['bytes']:>8}B  "
              f"{c['sha256'][:16]}  (基线 {r['bytes']:>8}B {r['sha256'][:16]})")

    print()
    if bad:
        print(f'✗ 保真破坏：{len(bad)} 个文件变了 -> {bad}')
        print('  产物必须逐字节稳定。若不是有意的行为变更，请撤回改动。')
        return 1
    print('✅ 重建产物字节完全一致')
    return 0


if __name__ == '__main__':
    sys.exit(main())
