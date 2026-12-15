# -*- coding: utf-8 -*-
"""e2e_lottery_family.py — 幸运抽奖族（经典抽奖 / 名单抽奖）端到端闭环回归。

覆盖用户要求的完整链路：
  后台配置（POST 轮次+奖品）-> 大屏 WS 拉列表/切展示 -> 嘉宾 WS 进池
  -> 大屏开始 -> 大屏结束（服务端开奖 settle_lottery）
  -> 大屏收中奖名单 frame.<cat>.record、嘉宾收 over + 个人 winning.record
  -> 后台中奖名单回显 / 奖品库存扣减 / 嘉宾端「我的奖品」HTTP 接口
  -> 重复开奖幂等 / 重置恢复库存与状态

★ 默认不改动演示数据：自动在 5199 起的空闲端口拉起服务，
  用 SESSIONHD_STATE_DB 把抽奖表指到独立测试库。测试库和日志不会自动删除；
  如需重复运行，请传入一个全新的 --db-path。

用法：
    python3 scripts/e2e_lottery_family.py            # 全量（single + listdraw）
    python3 scripts/e2e_lottery_family.py --db-path /tmp/lottery-family-run-1.db
退出码 0 = 全绿。
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from capability.lottery_cases import run_case  # noqa: E402
from capability.lottery_harness import (  # noqa: E402
    Api, check, ok, pick_port, spawn_server, tail_log, wait_http)

TMP_DB = os.path.join(ROOT, 'data', 'e2e_lottery_family.db')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', help='复用已在跑的服务（会污染其数据，慎用）')
    ap.add_argument('--port', type=int, default=5199, help='自动起服务的起始端口')
    ap.add_argument('--db-path', default=TMP_DB,
                    help='独立测试库路径，必须不存在（默认: %(default)s）')
    ap.add_argument('--log-path',
                    help='服务日志路径，默认在测试库路径后追加 .log')
    ap.add_argument('--keep-db', action='store_true',
                    help='兼容旧调用；测试库现在总是保留')
    args = ap.parse_args()

    db_path = os.path.abspath(args.db_path)
    server_log = os.path.abspath(args.log_path or db_path + '.log')
    proc = log = None
    api = None
    failures = []
    try:
        if args.base:
            base = args.base.rstrip('/')
            check(wait_http(base, 3), '复用服务可访问 %s' % base)
        else:
            port = pick_port(args.port)
            proc, log = spawn_server(port, db_path, server_log)
            base = 'http://127.0.0.1:%d' % port
            if not wait_http(base, 25):
                raise AssertionError('服务 25s 内没起来，日志尾部:\n%s'
                                     % tail_log(server_log))
            ok('独立服务已就绪 %s（临时库 %s）'
               % (base, os.path.basename(db_path)))

        api = Api(base)
        run_case(api, base, 'single', '/m/activity/lottery/singles',
                 '经典抽奖', 2,
                 [{'prizeName': 'E2E一等奖', 'num': 1},
                  {'prizeName': 'E2E二等奖', 'num': 2}])
        run_case(api, base, 'listdraw', '/m/activity/lottery/listdraw/texts',
                 '名单抽奖', 1,
                 [{'prizeName': 'E2E名单奖', 'num': 2}])
    except AssertionError as e:
        failures.append(str(e))
    except Exception as e:  # noqa: BLE001
        failures.append('%s: %s' % (type(e).__name__, e))
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        if log:
            log.close()

    print('')
    if failures:
        print('\u2717 失败 %d 项' % len(failures))
        for f in failures:
            print('  - %s' % f)
        if proc:
            print('\n服务日志尾部:\n%s' % tail_log(server_log, 30))
        return 1
    print('\u2713 幸运抽奖族闭环回归全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
