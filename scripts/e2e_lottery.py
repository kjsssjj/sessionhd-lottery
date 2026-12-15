# -*- coding: utf-8 -*-
"""e2e_lottery.py — 抽奖闭环本地回归。

一条命令跑通「后台配轮次 -> 大屏点开始 -> 嘉宾进池/抽奖 -> 中奖落库
-> 后台名单与核销 -> 大屏弹奖 -> 重置清理」：

  [1] 后台轮次 CRUD   GET(数组) / POST / 单条 GET / PUT(带 id) / sort / status / DELETE(body=行)
  [2] 大屏 WS         frame.<cat>.list 回数组、frame.<cat>.display 回轮次对象、entry.list 回数组
  [3] 开始 + 进池     frame.<cat>.status{i} 广播 status=i；嘉宾连上收 turn；
                      上行 winning.join.enter（二次编码）-> 大屏收 frame.<cat>.join.enter
  [4] 抽奖            prepare.join -> O 号票据；join -> status=100 中奖；
                      大屏收 frame.<cat>.join；嘉宾收 winning.record；再抽 -> 105 超次数
  [5] 中奖名单        records 分页 / records/count / records/got 核销 / whitelist
  [6] 结束            frame.<cat>.status{o} -> 大屏收 record 数组 + status=o；嘉宾收 over；再抽 -> 103
  [7] 重置             PUT <base>/reset -> 记录清空、轮次回 w

★ 默认**不改动现有数据**：自动在 5099 起的空闲端口拉起一个服务，
  并用 SESSIONHD_STATE_DB 把抽奖表指到独立测试库。测试库和日志不会自动删除；
  如需重复运行，请传入一个全新的 --db-path。

用法：
    python3 scripts/e2e_lottery.py                     # 自动起服务 + 临时库
    python3 scripts/e2e_lottery.py --base http://127.0.0.1:18437
    python3 scripts/e2e_lottery.py --port 5188 --db-path /tmp/lottery-run-1.db
退出码 0 = 全绿。
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from capability.lottery_cases import DEFAULT, cleanup, run_all  # noqa: E402
from capability.lottery_harness import (  # noqa: E402
    Api, check, ok, pick_port, spawn_server, tail_log, wait_http)

TMP_DB = os.path.join(ROOT, 'data', 'e2e_lottery.db')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', help='复用已在跑的服务，例如 http://127.0.0.1:18437')
    ap.add_argument('--port', type=int, default=5099, help='自动起服务的起始端口')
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
        run_all(api, base, DEFAULT)
    except AssertionError as e:
        failures.append(str(e))
    except Exception as e:  # noqa: BLE001
        failures.append('%s: %s' % (type(e).__name__, e))
    finally:
        if api:
            cleanup(api, DEFAULT)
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
    print('\u2713 抽奖闭环回归全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
