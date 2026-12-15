#!/usr/bin/env python3
"""配置抽奖（box / pachinko）与打赏，让游客端 permission 接口放行

admin 密文 HTTP 已收编到 capability/admin_probe.py（2026-12-02 三份副本收编）；
写的是 BASE 指向的站点（默认线上，SESSIONHD_ADMIN_BASE 可指本地）。
★ 业务收在 main() 里：只能在 `__main__` 下执行，import 无副作用（否则 import 即真写线上）。
"""
import json
import sys

sys.path.insert(0, '/Users/mac/sessionhd-rebuild')
from capability.admin_probe import get, send  # noqa: E402


def show(label, path):
    o = get(path)
    print(f"  {label:<34} {json.dumps(o, ensure_ascii=False)[:190]}")


PRIZE = {'name': '一等奖', 'subName': '测试奖品', 'num': 1, 'image': '',
         'probability': 100, 'amount': 0, 'type': 'common'}

def main():
    print("=== box 抽奖 ===")
    print(" 写 box      :", json.dumps(send('/m/activity/lottery/box',
          {'patternCode': 'box_default', 'status': '1', 'display': '1', 'name': '一等奖'}),
          ensure_ascii=False)[:120])
    print(" 写 box 奖品 :", json.dumps(send('/m/activity/lottery/box/prizes', [PRIZE]),
          ensure_ascii=False)[:120])
    show('box', '/m/activity/lottery/box')
    show('box/prizes', '/m/activity/lottery/box/prizes')

    print("\n=== pachinko 抽奖 ===")
    print(" 写 pachinko :", json.dumps(send('/m/activity/lottery/pachinko',
          {'patternCode': 'pachinko_default', 'status': '1', 'display': '1', 'name': '一等奖'}),
          ensure_ascii=False)[:120])
    print(" 写 奖品     :", json.dumps(send('/m/activity/lottery/pachinko/prizes', [PRIZE]),
          ensure_ascii=False)[:120])
    show('pachinko', '/m/activity/lottery/pachinko')

    print("\n=== 打赏名单（补 headimgurl）===")
    print(" 写:", json.dumps(send('/m/activity/chat/reward/rosters', {
        'name': '测试打赏名单', 'status': '1', 'sort': 0,
        'headimgurl': 'https://static.newstartjx.com/yjhdv3/core/avatar/default.png',
        'giftList': [{'giftCode': 'zan', 'giftName': '点赞', 'giftUnit': '个', 'payAmount': 1}],
    }), ensure_ascii=False)[:200])
    show('rosters', '/m/activity/chat/reward/rosters?no=1&size=20')

    print("\n=== 打赏配置 ===")
    show('reward setting', '/m/activity/hudong/setting?hudongCode=reward')


if __name__ == '__main__':
    main()
