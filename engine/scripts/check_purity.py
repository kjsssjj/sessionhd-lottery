#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_purity.py —— 核心纯净度自检。

判据：core/（通用引擎）内**不得出现任何目标站点的域名或名号**。
拒绝名单**只存在于本文件**（在 core/ 之外），因此 core/ 自身不含字面量。

用法：
    cd caiji && python3 scripts/check_purity.py
退出码 0 = 通过；1 = 有命中。
"""
import os
import re
import sys

# 拒绝名单：命中这些词即视为「站点知识泄漏进 core」
DENY = [
    # 站点名号
    r'sessionhd',
    r'newstartjx',
    r'yjhd',
    r'sixunhudong',
    # 业务玩法词 —— core 不该知道任何具体互动形态。
    # 教训：WS_CATS 曾在 core 里硬编码 24 个频道名，换站点后新频道静默丢失。
    r'\blottery\b',
    r'\bwinning\b',
    r'\bbarrage\b',
    r'\bsuperbarrage\b',
    r'\bgrab_packet\b',
    r'\bhudong\b',
    r'\bzan\b',
    r'\bkoi\b',
]
PAT = re.compile('|'.join(DENY), re.I)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, 'core')


def main() -> int:
    hits = []
    for dirpath, _dirs, files in os.walk(TARGET):
        for fn in files:
            if not fn.endswith('.py'):
                continue
            p = os.path.join(dirpath, fn)
            try:
                for i, line in enumerate(open(p, encoding='utf-8', errors='replace'), 1):
                    if PAT.search(line):
                        rel = os.path.relpath(p, ROOT)
                        hits.append(f'{rel}:{i}: {line.strip()[:100]}')
            except Exception as e:                       # noqa: BLE001
                print(f'  ! 读取失败 {p}: {e}')

    if hits:
        print(f'✗ core/ 纯净度检查失败 —— {len(hits)} 处站点知识泄漏：')
        for h in hits:
            print('   ', h)
        print('\n  站点知识应放在 adapters/<站>/，经 core/context.py 注入。')
        return 1

    print('✓ core/ 纯净度通过 —— 0 处站点专有名词')
    return 0


if __name__ == '__main__':
    sys.exit(main())
