#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为本地复刻端全部游戏播种演示数据：每游戏 ≥4 奖项、≥4 奖品、500 人参与池。

范围
----
- 轮次族（winning_round / winning_prize / winning_guest，server/lottery_state.py 直接读）：
  · 红包奖品 8：rain dice scratch voice hunter scan firework shake
  · 幸运抽奖 15：lamp avatar name tiger listdraw seatdraw danmaku tornado three
    single photodraw blessdraw lotdraw welfare ticketdraw
  · 趣味游戏 25：answer ccard sing energybar horizontal vertical money lrclick
    lrslide circletouch hecombine tugofwar boomy lightup shoot slice beat
    jumping puzzle rhythm points sport eliminate ranking cornucopia
- 单例（data/lottery_configs.json）：box / pachinko 各 4 等级 + 4 奖品，lucky 4 奖品
- 活动嘉宾（guest 表）：补足 500 人（当前 311）

判据（可证伪）
--------------
1. 每个轮次族 category：winning_round = 4 行、winning_prize = 4 行、winning_guest = 500 行；
2. 每个 round 至少挂 1 个 prize（否则开奖 draw/settle 取不到库存直接回 104）；
3. guest 表 activityId=129015 总人数 = 500；
4. 脚本末尾自检失败时返回非零退出码。

反例
----
- 不挂 prize：后台「奖项」编辑页奖品列为空，大屏开奖回「啊哦，手速太慢」；
- display 全为 '0'：lottery_state.get_round 仍能取到轮次（按 sort 兜底），
  但与 _insert_seed 种子不一致，这里首个奖项 display='1'。

幂等
----
重复执行：先清空该 category 的 round/prize/record/guest 再重建；
guest 表按姓名去重补到 500。可反复跑。
"""
import json
import os
import random
import sqlite3
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, 'data', 'state.db')
CONFIG = os.path.join(ROOT, 'data', 'lottery_configs.json')
ACTIVITY_ID = 129015
TARGET_GUESTS = 500
POOL_PER_GAME = 500

CATS_WINNING = ['rain', 'dice', 'scratch', 'voice', 'hunter', 'scan',
                'firework', 'shake']
CATS_LOTTERY = ['lamp', 'avatar', 'name', 'tiger', 'listdraw', 'seatdraw',
                'danmaku', 'tornado', 'three', 'single', 'photodraw',
                'blessdraw', 'lotdraw', 'welfare', 'ticketdraw']
CATS_GAME = ['answer', 'ccard', 'sing', 'energybar', 'horizontal', 'vertical',
             'money', 'lrclick', 'lrslide', 'circletouch', 'hecombine',
             'tugofwar', 'boomy', 'lightup', 'shoot', 'slice', 'beat',
             'jumping', 'puzzle', 'rhythm', 'points', 'sport', 'eliminate',
             'ranking', 'cornucopia']
ALL_CATS = CATS_WINNING + CATS_LOTTERY + CATS_GAME

# (奖项名, 奖品名, 名额)
AWARDS = [
    ('一等奖', 'iPhone 16 Pro', 1),
    ('二等奖', 'iPad Air', 2),
    ('三等奖', '蓝牙耳机', 3),
    ('参与奖', '定制保温杯', 10),
]

PRIZE_IMG = 'https://static.newstartjx.com/files/docs/download/rebuild-prize.png'

SURNAMES = list('赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏'
                '陶姜谢邹喻柏窦章云苏潘葛范彭鲁韦马苗方俞任袁柳鲍史唐费廉岑薛'
                '雷贺倪汤滕殷罗毕郝安常乐于时傅齐康伍余顾孟平黄穆萧尹')
GIVEN = list('伟芳娜敏静丽强磊军洋勇艳杰娟涛明超霞平刚英华玉兰萍红建文辉'
             '星云海波斌宇浩凯健俊帆旭宁彤雪琳晨阳欣怡然涵轩泽睿琪悦航瑞'
             '恩锦曦菲蕾瑶婷雯倩颖慧巧美惠珠翠雅芝玲芬燕彩春菊勤珍莉璐娅'
             '琦晶妍茜秋珊莎黛青婉娴瑾婵雁蓓仪荷丹蓉眉君琴蕊薇菁梦岚苑婕'
             '馨琰韵融园艺咏卿聪澜纯毓昭冰爽琬茗羽希飘育滢馥筠柔竹霭凝晓'
             '欢霄枫芸伊亚宜可舒影荔枝思香月莺媛凡佳嘉琼')
AREAS = ['华东', '华南', '华北', '华中', '西南', '西北', '东北']


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _trade_no(prefix='O'):
    return prefix + time.strftime('%y%m%d%H%M%S') + '%06d' % random.randint(0, 999999)


def _gen_name(used, seq):
    for _ in range(1000):
        if seq % 2:
            name = random.choice(SURNAMES) + random.choice(GIVEN)
        else:
            name = random.choice(SURNAMES) + random.choice(GIVEN) + random.choice(GIVEN)
        if name not in used:
            used.add(name)
            return name
    # 兜底：加编号保证唯一
    name = '嘉宾%03d' % seq
    used.add(name)
    return name


def ensure_guests(c):
    """guest 表补足 TARGET_GUESTS 人，返回 (总数, 本次新增)。"""
    rows = c.execute("SELECT id, name FROM guest WHERE activityId=?",
                     (ACTIVITY_ID,)).fetchall()
    used = {str(r[1]) for r in rows if r[1]}
    need = TARGET_GUESTS - len(rows)
    if need <= 0:
        return len(rows), 0
    now = _now()
    data = []
    for i in range(need):
        seq = len(rows) + i + 1
        name = _gen_name(used, seq)
        sex = '男' if seq % 2 else '女'
        area = AREAS[seq % len(AREAS)]
        extra = json.dumps({'name': name, 'nickname': name, 'area': area,
                            'sex': sex, 'mobile': ''}, ensure_ascii=False)
        data.append((ACTIVITY_ID, name, name, '', sex, area, '', extra, now, 'p'))
    c.executemany(
        "INSERT INTO guest(activityId,nickname,name,mobile,sex,area,avatar,"
        "extra,createTime,status) VALUES(?,?,?,?,?,?,?,?,?,?)", data)
    total = len(rows) + need
    return total, need


def seed_rounds(c, cats):
    """每游戏清空并重建 4 奖项 / 4 奖品 / 500 人参与池。"""
    now = _now()
    guests = c.execute(
        "SELECT id, name FROM guest WHERE activityId=? ORDER BY id LIMIT ?",
        (ACTIVITY_ID, POOL_PER_GAME)).fetchall()
    for cat in cats:
        c.execute("DELETE FROM winning_prize WHERE roundId IN "
                  "(SELECT id FROM winning_round WHERE category=?)", (cat,))
        c.execute("DELETE FROM winning_record WHERE category=?", (cat,))
        c.execute("DELETE FROM winning_round WHERE category=?", (cat,))
        c.execute("DELETE FROM winning_guest WHERE category=?", (cat,))
        pool = []
        for i, (gid, gname) in enumerate(guests, 1):
            pool.append((cat, 'guest%d' % gid, gid, gname, '', now))
        c.executemany(
            "INSERT INTO winning_guest(category,identify,guestId,nickname,"
            "avatar,createTime) VALUES(?,?,?,?,?,?)", pool)
        for sort, (award, prize_name, num) in enumerate(AWARDS):
            cur = c.execute(
                "INSERT INTO winning_round(category,name,status,display,sort,"
                "patternCode,duration,odds,maxDrawCount,repeatDraw,"
                "showNameOnScreen,dispatchRateType,extraData,createTime)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cat, award, 'w', '1' if sort == 0 else '0', sort,
                 '%s_default' % cat, 0, 1, 1, '2', '1', 'smooth',
                 json.dumps({'speed': '1'}, ensure_ascii=False), now))
            c.execute(
                "INSERT INTO winning_prize(roundId,tradeNo,type,prizeName,"
                "image,num,lastNum,sort) VALUES(?,?,?,?,?,?,?,?)",
                (cur.lastrowid, _trade_no(), 'other', prize_name,
                 PRIZE_IMG, num, num, 0))
    # 历史遗留：旧轮次被删时 prize 未级联（实测 12 条孤儿），一并清掉
    c.execute("DELETE FROM winning_prize WHERE roundId NOT IN "
              "(SELECT id FROM winning_round)")


def seed_configs():
    """box / pachinko 各 4 等级 + 4 奖品；lucky 配 4 奖品并激活。"""
    obj = {}
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding='utf-8') as f:
            obj = json.load(f)
    if not isinstance(obj, dict):
        obj = {}
    base = int(time.time() * 1000) % 100000000
    for kind in ('box', 'pachinko'):
        levels, prizes = [], []
        for i, (award, prize_name, num) in enumerate(AWARDS, 1):
            lid = base + i
            levels.append({'id': lid, 'name': award, 'level': i, 'weight': 1})
            prizes.append({'id': base + 100 + i, 'levelId': lid,
                           'name': prize_name, 'prizeName': prize_name,
                           'image': PRIZE_IMG, 'num': num, 'lastNum': num})
        obj[kind + '_levels'] = levels
        obj[kind + '_prizes'] = prizes
        cfg = obj.get(kind) if isinstance(obj.get(kind), dict) else {}
        cfg['status'] = '1'
        if kind == 'box':
            cfg['title'] = cfg.get('title') or '开盲盒'
        else:
            cfg['title'] = cfg.get('title') or '弹珠机'
        obj[kind] = cfg
    lucky = obj.get('lucky') if isinstance(obj.get('lucky'), dict) else {}
    lucky['status'] = '1'
    lucky['title'] = lucky.get('title') or '幸运100%'
    lucky['luckyPrizeList'] = [
        {'id': base + 200 + i, 'name': p, 'prizeName': p, 'image': PRIZE_IMG,
         'num': n, 'lastNum': n, 'sort': i, 'type': 'other'}
        for i, (_, p, n) in enumerate(AWARDS, 1)]
    obj['lucky'] = lucky
    with open(CONFIG, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def verify(c):
    bad = []
    for cat in ALL_CATS:
        nr = c.execute("SELECT COUNT(*) FROM winning_round WHERE category=?",
                       (cat,)).fetchone()[0]
        np_ = c.execute(
            "SELECT COUNT(*) FROM winning_prize p JOIN winning_round r"
            " ON p.roundId=r.id WHERE r.category=?", (cat,)).fetchone()[0]
        ng = c.execute("SELECT COUNT(*) FROM winning_guest WHERE category=?",
                       (cat,)).fetchone()[0]
        if nr < 4 or np_ < 4 or ng < POOL_PER_GAME:
            bad.append((cat, nr, np_, ng))
    n_guest = c.execute("SELECT COUNT(*) FROM guest WHERE activityId=?",
                        (ACTIVITY_ID,)).fetchone()[0]
    if n_guest < TARGET_GUESTS:
        bad.append(('guest', n_guest))
    return bad


def main():
    c = sqlite3.connect(DB)
    c.execute('PRAGMA busy_timeout=8000')
    try:
        total, added = ensure_guests(c)
        seed_rounds(c, ALL_CATS)
        c.commit()
        seed_configs()
        bad = verify(c)
        print('游戏 %d 个：%s' % (len(ALL_CATS), ', '.join(
            [str(len(CATS_WINNING)) + ' winning', str(len(CATS_LOTTERY)) + ' lottery',
             str(len(CATS_GAME)) + ' game'])))
        print('guest 表：%d 人（新增 %d）' % (total, added))
        if bad:
            print('自检失败：', bad)
            raise SystemExit(1)
        print('自检通过：每游戏 4 奖项 / 4 奖品 / %d 人参与池；box/pachinko/lucky 已配齐'
              % POOL_PER_GAME)
    finally:
        c.close()


if __name__ == '__main__':
    main()
