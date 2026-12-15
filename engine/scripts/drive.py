#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SessionHD 复刻 —— 驱动总入口

把六个驱动串成一条流水线：

    ① login    登录      —— 你本人登录，驱动只导出会话（助手不接触凭据）
    ② analyze  分析      —— 静态提取路由/接口/WS
    ③ collect  采集      —— 递归发现式资源采集（webpack chunk / CSS / JS）
    ④ record   录制      —— 真实浏览器流量里提取 API 清单
    ⑤ harvest  抓取      —— 录到的 + 发现的接口全量抓取（含分页）
    ⑥ report   汇总      —— 整理成 docs/DISCOVERY.md

用法：
    python3 scripts/drive.py login     admin
    python3 scripts/drive.py analyze
    python3 scripts/drive.py collect   client
    python3 scripts/drive.py record    admin
    python3 scripts/drive.py harvest
    python3 scripts/drive.py report
    python3 scripts/drive.py all          # 除 login 外全跑（login 需交互）
"""
import argparse
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DRIVERS = os.path.join(ROOT, 'scripts', 'drivers')

DRIVER_FILES = {
    'login': 'login.py',
    'analyze': 'analyze.py',
    'collect': 'collect.py',
    'record': 'record.py',
    'harvest': 'harvest.py',
    'report': 'report.py',
}

ORDER = ['analyze', 'collect', 'record', 'harvest', 'report']


def load(name):
    p = os.path.join(DRIVERS, DRIVER_FILES[name])
    spec = importlib.util.spec_from_file_location(f'drv_{name}', p)
    if spec is None or spec.loader is None:
        raise SystemExit(f'无法加载驱动: {p}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_one(name, rest) -> int:
    print(f'\n{"#"*62}\n### {name}\n{"#"*62}')
    mod = load(name)
    sys.argv = [DRIVER_FILES[name]] + rest
    try:
        rc = mod.main()
        return int(rc) if isinstance(rc, int) else 0
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 0


def main() -> int:
    ap = argparse.ArgumentParser(description='SessionHD 复刻驱动总入口')
    ap.add_argument('cmd', choices=list(DRIVER_FILES) + ['all', 'list'])
    ap.add_argument('rest', nargs=argparse.REMAINDER,
                    help='透传给具体驱动的参数')
    a = ap.parse_args()

    if a.cmd == 'list':
        for k in ORDER:
            print(f'  {k:<9} {DRIVER_FILES[k]}')
        return 0

    if a.cmd == 'all':
        for name in ORDER:
            run_one(name, a.rest if name == 'analyze' else [])
        return 0

    return run_one(a.cmd, a.rest)


if __name__ == '__main__':
    sys.exit(main())
