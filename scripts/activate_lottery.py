#!/usr/bin/env python3
"""激活抽奖配置：保持 status='w'（草稿态），只把 display 改成 '1'

后台编辑页保存后落库的是 status='w' + display='0'（草稿、不展示），
所以游客端会看到「请等待主办方配置完成」。激活后才对外生效。

★ 状态机只认 w/i/o（主库实测：winning_round.status 分布只有 w/o，
  没有任何 '1'）。旧脚本写 status='1' 是非法值，大屏 toggleStatus
  读到 '1' 既不算未开始也不算进行中，按钮会卡住。
  正确激活 = 保留 'w'（等待大屏点开始）+ display='1'（对外展示）。

admin 密文 HTTP 已收编到 capability/admin_probe.py（2026-12-02 三份副本收编）。
★ 业务收在 main() 里：只能在 `__main__` 下执行，import 无副作用（否则 import 即真写线上）。
"""
import sys

sys.path.insert(0, '/Users/mac/sessionhd-rebuild')
from capability.admin_probe import get, send_text  # noqa: E402


CODE = 'tiger'


def main():
    o = get(f'/m/activity/lottery/{CODE}s')
    items = o.get('data') or []
    print(f"{CODE} 配置 {len(items)} 条")
    if not items:
        raise SystemExit('没有配置，请先在后台配一个')

    cfg = dict(items[0])
    print(f"  当前 status={cfg.get('status')} display={cfg.get('display')} name={cfg.get('name')}")

    for k in ('hudongPattern', 'createTime', 'updateTime'):
        cfg.pop(k, None)
    cfg['status'] = 'w'
    cfg['display'] = '1'

    for path, method in ((f'/m/activity/lottery/{CODE}s', 'POST'),
                         (f"/m/activity/lottery/{CODE}s/{cfg['id']}", 'PUT'),
                         (f"/m/activity/lottery/{CODE}s/{cfg['id']}", 'POST')):
        print(f"  {method} {path} -> {send_text(path, cfg, method)}")

    o2 = get(f'/m/activity/lottery/{CODE}s')
    it2 = o2.get('data') or []
    if it2:
        print(f"\n复核: status={it2[0].get('status')} display={it2[0].get('display')}")


if __name__ == '__main__':
    main()
