#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_drift.py — 换版漂移快检（矩阵 A6 的前置快腿）。

能力 / 判据 / 反例
-------------------
能力：秒级回答「线上入口 HTML 现在引用的构建文件，本地镜像是否齐全」。
      不下载文件、不做字节比对 —— 只把五端 live entry 的 `src|href` 引用
      经 `rel_to_local`（与 A6 同一套映射）落到盘上路径，逐个查存在。

判据（DRIFT：N 缺即红）
  · 每端 live 入口必须探到引用（某端 0 个 = 探针失灵，红，不许静默放行）；
  · 任一端引用数 ≥ 10（单端探针下限；admin 实测 22，最少的 webapps 42）；
  · 全五端合计 ≥ 150（今天实测 844；子集检查时不做合计下限——
    否则 `check(apps=('admin',))` 会因 22<150 误报探针失灵）；
  · 每个引用映射到 `output/<end>/...` 后必须在盘上存在。
反例（两态实测）：
  · 2026-12-08 实况：线上第二次换版（条目引用 index-CnA3iPZb.js），本地还是
    昨日 build（index-YBb1mGiU.js）→ 本检查报 admin 缺 N 个，退 1；
    重镜像（scripts/sync_admin.py）后复跑退 0 —— 同一脚本两态。
  · 把本函数里 want=500 改成 want=2 → 覆盖骤减但不会红？不会：总数 < 150 即红。

分层（硬约束 9）：查的是**镜像层**（线上新 build 的文件有没有落到盘）。
    送达层字节一致性仍归 A6 主体（visual_diff）；交互回归归 D4（e2e_retention）。
    三层分工固定：本检查只回答「该不该重镜像」，不冒充「重镜像后等价」。

边界：只看入口 HTML 的直接引用。深层 chunk 漏采（如 2026-12-07 的
    style-jugad-ri2.js）入口看不见 —— 那类由采集器修复 + e2e 兜底，
    见 AGENTS 坑清单。

用法：
    python3 capability/live_drift.py           # 退 0=无漂移 1=有漂移/探针失灵
    from capability.live_drift import check    # verify_all a6() 前置腿
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sxhd.visual import probe_app, rel_to_local          # noqa: E402

ENDS = ('admin', 'client', 'clientapp', 'webapps', 'screen')
MIN_REFS_ALL = 150      # 五端合计下限（2026-12-08 实测 844）
MIN_REFS_EACH = 10      # 任一被检端下限（admin 实测 22）


def _disk_path(local_url: str) -> str:
    """本地服务 URL -> 盘上路径。

    serve 层 `/<end>/...` 逐段映射 `output/<end>/...`（cdn-static/cdn-res 子目录
    同样在 output/<end>/ 下，A7 的 HEAD 全 200 已实证这层映射）。
    """
    tail = local_url.split('://', 1)[1].split('/', 1)[1]   # 'admin/assets/x.js'
    return os.path.join(ROOT, 'output', *tail.split('/'))


def check(apps=ENDS):
    """返回 (ok, detail, missing)。

    missing: [(app, live_url, local_url)] —— 供调用方展示与 sync 脚本消费。
    """
    missing, per, unreachable = [], [], []
    for app in apps:
        try:
            files, _sha = probe_app(app, want=500)
        except Exception as e:              # 网络栈异常也不许静默放行
            unreachable.append('%s(%s)' % (app, type(e).__name__))
            continue
        if not files:
            unreachable.append(app)         # 入口拉不到 / 探到 0 个
            continue
        miss = 0
        for u, _rel in files:
            lu = rel_to_local(app, u)
            if not os.path.exists(_disk_path(lu)):
                missing.append((app, u, lu))
                miss += 1
        per.append('%s:%d%s' % (app, len(files), ('（缺 %d）' % miss) if miss else ''))

    total = sum(int(p.split(':')[1].split('（')[0]) for p in per)
    bad = []
    if unreachable:
        bad.append('入口不可达/探到 0 个：%s' % ','.join(unreachable))
    thin = [p for p in per if int(p.split(':')[1].split('（')[0]) < MIN_REFS_EACH]
    if thin:
        bad.append('引用数 < %d 的端：%s（探针失灵？）' % (MIN_REFS_EACH, ','.join(thin)))
    if set(apps) >= set(ENDS) and total < MIN_REFS_ALL:
        bad.append('五端入口引用仅 %d < %d（探针失灵？）' % (total, MIN_REFS_ALL))
    if missing:
        head = '；'.join('%s %s' % (m[0], m[1].rsplit('/', 1)[-1])
                         for m in missing[:5])
        bad.append('线上新 build 本地缺 %d 个（首个：%s）'
                   % (len(missing), head))
    detail = '五端入口引用 %d 个（%s）%s' % (
        total, ' · '.join(per) if per else '无',
        '；' + '；'.join(bad) if bad else '，本地镜像齐全')
    return (not bad), detail, missing


def main() -> int:
    ok, detail, missing = check()
    print('%s DRIFT —— %s' % ('PASS' if ok else 'FAIL', detail))
    if missing:
        print('\n缺失明细（前 20）：')
        for app, u, lu in missing[:20]:
            print('  %-5s %s\n        -> %s' % (app, u, lu))
        print('\n处理：python3 scripts/sync_admin.py  （admin 重镜像 SOP）')
    print('\nDRIFT：%s' % ('0 缺' if ok else '%d 缺' % len(missing)))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
