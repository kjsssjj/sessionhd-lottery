#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全部玩法默认配置 + 全部开启 —— 一次配好，之后一直是这个样子。

用户要求（2026-12-09）：
  「把每一个游戏的设置 100 人员（名字/电话/头像）、4 个奖品、4 个奖项、
    多轮抽奖、视频背景，全部一个一个搭配好，保存默认配置以后就不用一直
    配置了；并开启，还有让他们以后都这样。」

本脚本就是那份「默认配置」的可执行定义：重复运行幂等，不产生重复行。
所有写入都落在持久层（data/ 下），重启服务、重进后台、重新生成 server
产物都不会丢：

  目标                         落点
  100 名人员（用户列表）        data/guests_stash.json
  名单抽奖 text/seat/photo      data/lottery_listdraw_rosters.json
  多轮轮次 + 每轮奖品           data/state.db (winning_round/winning_prize)
  参与池（全部玩法 100 人）     data/state.db (winning_guest)
  盲盒/弹珠机奖品               data/lottery_configs.json
  幸运100% 奖品                 data/lottery_configs.json
  4 个奖项（颁奖典礼）          data/award_list_stash.json
  视频背景（首页/签到）         data/site_setting.json
  互动开关（全部开启）          data/hudongs.json

用法（本地复刻服务已启动）：
  env -u PYTHONPATH -u VIRTUAL_ENV \
    SESSIONHD_ADMIN_BASE=http://127.0.0.1:18437 \
    python3 scripts/config_games_default.py [--verify-only]

退出码：0 = 全部判据通过；1 = 有判据失败（逐条打印失败项）。
"""
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault('SESSIONHD_ADMIN_BASE', 'http://127.0.0.1:18437')
from capability.admin_probe import get, send  # noqa: E402

ADMIN = '/m/activity'
PRIZE_IMAGE = '/admin/cdn-static/files/docs/download/rebuild-prize.png'
VIDEO = '/admin/cdn-res/yjhdv3/20211022/59884ddb02e24c6da7a44849cc57d6ef.mp4'
AVATAR = '/m/avatar-pool/avatar_%d.jpg'
GROUP = '默认名单'
ACTIVITY_ID = 129015
POOL_PER_CAT = 100

# 图案总表真实码（来源：output/assets_manifest.json 的 patterns 源，按
# hudong 归属导出）。大屏/客户端按 patternCode 取图案素材；若写成
# `lamps_default` 这类总表里不存在的码，页面找不到图案 ⇒ 空画面/报错。
# lamp 全站唯一图案码是 lamp_snake（后台 LampEdit 只在
# `patternCode === 'lamp_snake'` 时渲染贪吃蛇长度表单）。
#   键 = /m/activity 下的 URL 段；值 = 图案总表 code。
ROUND_PATTERN = {
    'lamps': 'lamp_snake',
    'avatars': 'avatar_classics_technology',
    'names': 'name_default',
    'tigers': 'tiger_default',
    'danmakus': 'danmaku_default',
    'tornados': 'tornado_default',
    'threes': 'three_default',
    'singles': 'single_default',
    'blessdraws': 'blessdraw_default',
    'lotdraws': 'lotdraw_default',
    'welfares': 'welfare_default',
    'ticketdraws': 'ticketdraw_default',
    'photodraws': 'photodraw_default',
    'texts': 'listdraw_umbrella',
    'seats': 'seatdraw_default',
    'photos': 'photodraw_default',
    'rains': 'rain_zhongq',
    'dices': 'dice_default',
    'scratchs': 'scratch_default',
    'voices': 'voice_default',
    'hunters': 'hunter_gold',
    'scans': 'scan_default',
    'fireworks': 'firework_default',
    'shakes': 'shake_',
}

# ── 轮次制玩法（24 个设置页）──────────────────────────────────────────
#   13 个 lottery 集合 + listdraw 三件套 + 8 个 winning 族
ROUND_PATHS = (
    ['%s/lottery/%s' % (ADMIN, k) for k in (
        'lamps', 'avatars', 'names', 'tigers', 'danmakus', 'tornados',
        'threes', 'singles', 'blessdraws', 'lotdraws', 'welfares',
        'ticketdraws', 'photodraws')]
    + ['%s/lottery/listdraw/%s' % (ADMIN, p) for p in ('texts', 'seats', 'photos')]
    + ['%s/winning/%s' % (ADMIN, p) for p in (
        'rains', 'dices', 'scratchs', 'voices', 'hunters', 'scans',
        'fireworks', 'shakes')]
)

# 4 个奖品 = 4 轮各一种；轮次从"幸运奖"倒着建，最后一等奖成为当前轮
ROUNDS = (
    ('一等奖', 'iPhone 16 Pro', 1),
    ('二等奖', 'iPad Air', 2),
    ('三等奖', '智能手环', 3),
    ('幸运奖', '定制保温杯', 5),
)
PRIZES4 = tuple((name, num) for name, _n, num in
                (('特等奖', 'HUAWEI MatePad', 1),) + ROUNDS[1:])

AWARDS4 = (
    ('最佳团队奖', '年度最佳项目团队'),
    ('最佳个人奖', '年度突出贡献个人'),
    ('最佳创意奖', '年度最具创意提案'),
    ('最佳人气奖', '现场投票最高人气'),
)

_SURNAMES = '赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜'
_GIVEN = ('伟', '芳', '娜', '敏', '静', '丽', '强', '磊', '军', '洋',
          '勇', '艳', '杰', '娟', '涛', '明', '超', '秀英', '霞', '平')


def people(n=100):
    """确定性生成 n 名人员：名字（姓+名组合唯一）、手机号、本地头像。"""
    out = []
    for i in range(n):
        name = _SURNAMES[i % len(_SURNAMES)] + _GIVEN[(i // len(_SURNAMES)) % len(_GIVEN)]
        out.append({
            'realName': name,
            'nickname': name,
            'mobile': '139%08d' % (i + 1),          # 13900000001..13900000100
            'headimgurl': AVATAR % (i + 1),         # avatar/ 池 20000 张
        })
    return out


def _ok(r):
    return isinstance(r, dict) and r.get('status') == 'ok'


def _list(path):
    d = get(path).get('data')
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        return d.get('dataList') or []
    return []


def _data(path):
    d = get(path).get('data')
    return d if isinstance(d, dict) else {}


# ── 1. 用户列表 100 人 ────────────────────────────────────────────────
def ensure_guests(log):
    target = people(100)
    rows = _list(ADMIN + '/guests?no=1&size=1000')
    # 清掉全空人员（历史 E2E 残留：名字/昵称/手机号全无）
    blanks = [r.get('id') for r in rows
              if not (str(r.get('realName') or '').strip()
                      or str(r.get('nickname') or '').strip()
                      or str(r.get('mobile') or '').strip())]
    if blanks:
        send(ADMIN + '/guests', {'idList': blanks}, method='DELETE')
        rows = _list(ADMIN + '/guests?no=1&size=1000')
    have = {str(r.get('mobile') or '') for r in rows}
    added = 0
    for p in target:
        if p['mobile'] in have:
            continue
        body = {
            'signinStatus': '0', 'signinTime': None, 'blacklist': '0',
            'realName': p['realName'], 'mobile': p['mobile'],
            'groupCode': GROUP, 'nickname': p['nickname'],
            'headimgurl': p['headimgurl'], 'sex': 'u', 'blessWords': '',
            'extraData': {}, 'bubbleCode': '', 'signinRanking': None,
        }
        if _ok(send(ADMIN + '/guests', body)):
            added += 1
    log('用户列表：新增 %d 人，清除空行 %d（现有 %d）'
        % (added, len(blanks),
           len(_list(ADMIN + '/guests?no=1&size=1000'))))


# ── 2. 名单抽奖三份名单各 100 条 ──────────────────────────────────────
def ensure_rosters(log):
    target = people(100)
    # 名单子资源路径用**单数** part（text/seat/photo）；复数（texts）是
    # 轮次集合路径。fe_contract 里 `lottery/listdraw/<part>/rosters` 的
    # GET-only alias 会吃掉复数路径的 POST（405），单数才是真实 CRUD。
    parts = {
        'text': [(p['realName'], p['mobile']) for p in target],
        'photo': [(p['realName'], p['headimgurl']) for p in target],
        'seat': [('A区%02d排%02d座' % (i // 10 + 1, i % 10 + 1), '')
                 for i in range(100)],
    }
    for part, rows_target in parts.items():
        base = '%s/lottery/listdraw/%s/rosters' % (ADMIN, part)
        rows = _list(base + '?no=1&size=1000')
        have = {(str(r.get('name') or ''), str(r.get('mobile') or ''))
                for r in rows}
        added = 0
        for name, mobile in rows_target:
            if (name, mobile) in have:
                continue
            body = {'name': name, 'mobile': mobile, 'mobile1': '',
                    'mobile2': '', 'weight': 1, 'groupCode': 'default'}
            if _ok(send(base, body)):
                added += 1
        total = len(_list(base + '?no=1&size=1000'))
        log('名单 %-6s：新增 %2d，现有 %3d' % (part, added, total))


# ── 3. 多轮抽奖：24 个玩法 × 4 轮 × 4 奖品 ───────────────────────────
def _prize_obj(name, num, sort):
    return {
        'id': int(time_id(name)), 'tradeNo': 'O%s' % int(time_id(name)),
        'type': 'other', 'prizeName': name, 'name': name,
        'image': PRIZE_IMAGE, 'num': num, 'lastNum': 0, 'sort': sort,
        'packetRechargeStatus': 'paid', 'extraData': {'signName': ''},
    }


def time_id(seed):
    """确定性 id（同一奖品名重跑得到同一 id，避免行重复）。"""
    h = hashlib.md5(('prize:' + seed).encode()).hexdigest()
    return str(int(h[:8], 16) % 90000000 + 10000000)


def ensure_rounds(log):
    for path in ROUND_PATHS:
        cat = path.rstrip('/').split('/')[-1]
        rounds = _list(path)
        # 清掉空名 / E2E 命名的残留轮次（测试写进来的）
        for r in rounds:
            nm = str(r.get('name') or '')
            if not nm.strip() or 'E2E' in nm:
                send(path, {'id': r.get('id')}, method='DELETE')
        rounds = _list(path)
        by_name = {str(r.get('name') or ''): r for r in rounds}
        added, topped = 0, 0
        # 倒序建：幸运奖先建，一等奖最后建 => 一等奖 display=1 成为当前轮
        for name, pname, num in reversed(ROUNDS):
            prize = _prize_obj(pname, num, ROUNDS.index((name, pname, num)))
            row = by_name.get(name)
            if row:
                if row.get('winningPrizeList'):
                    continue
                body = {k: row.get(k) for k in (
                    'id', 'name', 'sort', 'patternCode', 'duration', 'odds',
                    'maxDrawCount', 'repeatDraw', 'showNameOnScreen')}
                body['winningPrizeList'] = [prize]
                if _ok(send(path, body, method='PUT')):
                    topped += 1
                continue
            body = {
                'name': name, 'status': 'w', 'display': '1',
                'sort': ROUNDS.index((name, pname, num)),
                'patternCode': ROUND_PATTERN.get(cat, cat + '_default'),
                'duration': 0, 'odds': 1, 'maxDrawCount': num,
                'repeatDraw': '0', 'showNameOnScreen': '1',
                # 后台列表行绑顶层 image（缩略图）与 num（中奖人数列），
                # 不写会裂图 / 空白（payload 层字段，_round_to_dict 合并回显）
                'image': PRIZE_IMAGE, 'num': num,
                'winningPrizeList': [prize],
            }
            if _ok(send(path, body, method='POST')):
                added += 1
        # 旧 E2E 抽奖把轮次置成「已结束」(status='o')；默认配置应为「未开始」。
        # reset 会清该轮中奖记录并把奖品余量回满 —— 只用于恢复默认态，
        # 活动进行中请用 --verify-only，不要重跑本脚本。
        std = {n for n, _p, _num in ROUNDS} | {'参与奖'}
        reset = 0
        for r in _list(path):
            if str(r.get('status')) == 'o' and \
                    str(r.get('name') or '') in std:
                if _ok(send(path + '/reset', {'id': r.get('id')},
                            method='PUT')):
                    reset += 1
        # 历史轮次没存顶层 image/num -> 列表裂图、中奖人数空白。补写时
        # 必须带原奖品数组：只发 image 会被 _extract_prizes 当成合成奖品，
        # 把真实奖品清掉。
        patched = 0
        for r in _list(path):
            pl = r.get('winningPrizeList') or []
            if not pl:
                continue
            if str(r.get('image') or '').strip() and r.get('num') is not None:
                continue
            body = {'id': r.get('id'), 'image': PRIZE_IMAGE,
                    'num': r.get('num') if r.get('num') is not None
                    else (pl[0].get('num') or 0),
                    'winningPrizeList': pl}
            if _ok(send(path, body, method='PUT')):
                patched += 1
        # patternCode 纠偏：历史种子写过 lamps_default 这类图案总表里没有的
        # 码，大屏取不到图案。补写必须带原奖品数组（理由同上：只发散字段
        # 会被 _extract_prizes 当成合成奖品，把真实奖品清掉）。
        want_pc = ROUND_PATTERN.get(cat)
        pc_fixed = 0
        if want_pc:
            for r in _list(path):
                if str(r.get('name') or '') not in std:
                    continue
                if str(r.get('patternCode') or '') == want_pc:
                    continue
                body = {'id': r.get('id'), 'patternCode': want_pc,
                        'winningPrizeList': r.get('winningPrizeList') or []}
                if _ok(send(path, body, method='PUT')):
                    pc_fixed += 1
        n_rounds = len(_list(path))
        n_prizes = sum(len(r.get('winningPrizeList') or []) for r in _list(path))
        log('轮次 %-14s：新建 %d / 补奖品 %d / 补缩略图 %d / 重置已结束 %d / '
            '纠 patternCode %d，现有 %d 轮 %d 奖品'
            % (path.rsplit('/', 1)[-1], added, topped, patched, reset,
               pc_fixed, n_rounds, n_prizes))


# ── 3b. 趣味游戏 23 个设置页（原站后台「趣味游戏」菜单）───────────────
#   早期种子只给这些轮次写了抽奖式骨架：游戏时长 0、无游戏类型、无风格、
#   答题/棋牌没题、拼图没关卡、部分轮次没奖品 —— 后台打开看着是空的。
#   这里按「同玩法里后台真实建过的轮次」补齐游戏参数，没有就用通用默认。
GAME_PATHS = ['%s/game/%s' % (ADMIN, p) for p in (
    'eliminate', 'sing', 'answer', 'ccard', 'energybars', 'horizontals',
    'verticals', 'moneys', 'lrclicks', 'lrslides', 'circletouchs',
    'hecombines', 'tugofwars', 'boomys', 'lightups', 'shoots', 'slices',
    'beats', 'jumpings', 'puzzles', 'rhythms', 'sports', 'cornucopias')]
# 各编辑页读的奖品字段（GameEdit/AnswerEdit/CcardEdit/PuzzleEdit/Eliminate 实读）
GAME_PRIZE_KEY = {'answer': 'answerPrizeList', 'ccard': 'answerPrizeList',
                  'puzzles': 'stagePrizeList', 'eliminate': 'eliminatePrizeList'}
GAME_PRIZE_BY_ROUND = {'一等奖': ('iPhone 16 Pro', 1), '二等奖': ('iPad Air', 2),
                       '三等奖': ('智能手环', 3)}
GAME_DEFAULTS = {
    'type': 'personal', 'scoreType': 'sum', 'teamMode': 'free', 'teamLimit': 0,
    'increment': 1, 'continueJoin': '1', 'resultType': 'stage',
    'teamRankedTop': 0, 'gameTeamList': [], 'gameAppointList': [],
}
_ROUND_IDENTITY = {'id', 'name', 'sort', 'display', 'status', 'createTime',
                   'startTime', 'activityId', 'category', 'hudongCode',
                   'patternCode', 'image', 'num', 'odds', 'maxDrawCount',
                   'repeatDraw', 'isPaused'}
_PRIZE_KEYS = ('winningPrizeList', 'hudongPrizeList', 'lotdrawPrizeList',
               'welfarePrizeList', 'gamePrizeList', 'answerPrizeList',
               'stagePrizeList', 'eliminatePrizeList', 'prizeList')


def _game_template(rounds):
    """同玩法里后台真实建过的轮次（带游戏类型），取其游戏参数做模板。"""
    real = [r for r in rounds if r.get('type') and
            str(r.get('name') or '') not in GAME_PRIZE_BY_ROUND]
    real.sort(key=lambda r: -len(r))
    return real[0] if real else {}


def _game_body(row, tpl, key):
    body = dict(row)
    for k in _PRIZE_KEYS:
        body.pop(k, None)
    for k, v in tpl.items():
        if k in _ROUND_IDENTITY or k in _PRIZE_KEYS or k in body:
            continue
        body[k] = v
    if isinstance(tpl.get('extraData'), dict):
        ed = dict(tpl['extraData'])
        ed.update(body.get('extraData') or {})
        body['extraData'] = ed
    for k, v in GAME_DEFAULTS.items():
        body.setdefault(k, v)
    if not int(body.get('duration') or 0) > 0:
        body['duration'] = int(tpl.get('duration') or 0) or 30
    hp = body.get('hudongPattern') if isinstance(body.get('hudongPattern'), dict) else {}
    if not str(hp.get('name') or '').strip():
        body['hudongPattern'] = {'name': '默认风格', 'code': body.get('patternCode')}
    prizes = row.get('winningPrizeList') or []
    if not prizes:
        pname, num = GAME_PRIZE_BY_ROUND.get(str(row.get('name') or ''),
                                             ('定制保温杯', 5))
        prizes = [_prize_obj(pname, num, 0)]
        prizes[0]['lastNum'] = num
    if not int(body.get('rankedTop') or 0) > 0:
        body['rankedTop'] = max(1, sum(int(p.get('num') or 0) for p in prizes))
    body[key] = prizes
    body['gamePrizeList'] = prizes
    return body


def _game_ready(r, key):
    hp = r.get('hudongPattern') if isinstance(r.get('hudongPattern'), dict) else {}
    return (r.get(key) and r.get('type') and int(r.get('duration') or 0) > 0
            and int(r.get('rankedTop') or 0) > 0 and str(hp.get('name') or '').strip())


def ensure_game_rounds(log):
    for path in GAME_PATHS:
        plural = path.rsplit('/', 1)[-1]
        key = GAME_PRIZE_KEY.get(plural, 'gamePrizeList')
        rounds = _list(path)
        tpl = _game_template(rounds)
        fixed = 0
        for r in rounds:
            if _game_ready(r, key):
                continue
            if _ok(send(path, _game_body(r, tpl, key), method='PUT')):
                fixed += 1
        log('趣味游戏 %-13s：%d 轮，补齐 %d 轮（模板：%s）'
            % (plural, len(rounds), fixed, tpl.get('name') or '通用默认'))


# ── 4. 单例：盲盒 / 弹珠机 / 幸运100% ────────────────────────────────
def ensure_singletons(log):
    for kind in ('box', 'pachinko'):
        base = '%s/lottery/%s/prizes' % (ADMIN, kind)
        rows = _list(base + '?no=1&size=100')
        have = {str(r.get('name') or '') for r in rows}
        added = 0
        for i, (name, num) in enumerate(PRIZES4):
            if name in have:
                continue
            body = {'name': name, 'image': PRIZE_IMAGE, 'num': num,
                    'weight': 1, 'type': 'normal',
                    'description': name, 'sort': i, 'levelId': 0}
            if _ok(send(base, body)):
                added += 1
        send('%s/lottery/%s' % (ADMIN, kind), {'status': '1'}, method='PUT')
        log('%s 奖品：新增 %d，现有 %d（已置开启）'
            % (kind, added, len(_list(base + '?no=1&size=100'))))

    cur = _data(ADMIN + '/lottery/lucky')
    lp = list(cur.get('luckyPrizeList') or [])
    have = {str(x.get('name') or '') for x in lp}
    for i, (name, num) in enumerate(PRIZES4):
        if name in have:
            continue
        lp.append({'image': PRIZE_IMAGE, 'name': name, 'stock': num,
                   'description': name, 'type': 'normal', 'weight': 5,
                   'sort': i})
    # 标题绑的是 extraData.title（页面输入框读这个），顺带清掉 E2E 残留
    extra = cur.get('extraData') if isinstance(cur.get('extraData'), dict) else {}
    extra['title'] = '幸运100%'
    if _ok(send(ADMIN + '/lottery/lucky',
                {'status': '1', 'luckyPrizeList': lp, 'extraData': extra},
                method='PUT')):
        pass
    now = _data(ADMIN + '/lottery/lucky')
    log('lucky 奖品：现有 %d，标题=%r（已置开启）'
        % (len(now.get('luckyPrizeList') or []),
           (now.get('extraData') or {}).get('title')))


# ── 5. 4 个奖项（颁奖典礼）───────────────────────────────────────────
def ensure_awards(log):
    rows = _list(ADMIN + '/other/awards')
    keep = []
    for r in rows:
        blob = json.dumps(r, ensure_ascii=False)
        if 'E2E' in str(r.get('name') or '') or '127.0.0.1' in blob:
            send(ADMIN + '/other/awards', {'id': r.get('id')}, method='DELETE')
        else:
            keep.append(r)
    have = {str(r.get('name') or '') for r in keep}
    who = people(8)
    added = 0
    for i, (name, desc) in enumerate(AWARDS4):
        if name in have:
            continue
        detail = []
        for j in range(2):
            p = who[i * 2 + j]
            detail.append({
                'name': p['realName'],
                'photo': p['headimgurl'],
                'position': GROUP,
                'sort': j + 1,
                'guid': hashlib.md5(('%s:%d' % (name, j)).encode()).hexdigest(),
            })
        body = {
            'patternCode': 'award_default', 'name': name,
            'mode': 'together', 'openingTagline': desc, 'subtitle': desc,
            'description': desc, 'awardDetailList': detail,
            'extraData': {'duration': 3},
            'hudongJoinDisplay': {'status': '0', 'row': '', 'column': '',
                                  'pattern': 'center', 'pages': '0'},
        }
        if _ok(send(ADMIN + '/other/awards', body)):
            added += 1
    log('奖项：新增 %d，现有 %d' % (added, len(_list(ADMIN + '/other/awards'))))


# ── 6. 视频背景（首页 + 签到）───────────────────────────────────────
def ensure_background(log):
    cur = _data(ADMIN + '/starter/setting')
    patch = dict(cur)
    patch.update({'homeBgType': 'v', 'homeVideo': VIDEO,
                  'signinBgType': 'v', 'signinVideo': VIDEO})
    send(ADMIN + '/starter/setting', patch, method='PUT')
    now = _data(ADMIN + '/starter/setting')
    log('视频背景：homeBgType=%s homeVideo=%s'
        % (now.get('homeBgType'), (now.get('homeVideo') or '')[-40:]))


# ── 7. 全部开启（101 个玩法）────────────────────────────────────────
def ensure_enabled(log):
    codes = json.load(open(os.path.join(ROOT, 'data', 'hudong_codes.json'),
                           encoding='utf-8'))
    for code in codes:
        send(ADMIN + '/setup/activity/hudong/status',
             {'hudongCode': code, 'status': '1'}, method='PUT')
    setup = get('/m/setup')
    lst = ((setup.get('data') or {}).get('activityHudongList')
           if isinstance(setup.get('data'), dict) else None) or []
    on = sum(1 for h in lst if str(h.get('showStatus')) == '1')
    log('互动开关：%d 个 code 已写开启，/m/setup 中开启 %d/%d'
        % (len(codes), on, len(lst)))


# ── 7b. 参与池：全部玩法池 = 默认名单 100 人 ────────────────────────
#   池（winning_guest）是抽奖候选来源：settle 从池里取人，大屏按池里
#   guestId 反查头像纹理。历史 seed_games.py 播过 500 人合成池
#   （guest1..500、无头像），名单外的人大屏取不到头像 → 中奖卡裂图。
#   这里把每个玩法池收敛为「默认名单」100 人：identify=手机号、
#   nickname/avatar 与名单一致、guestId 指向 guest（签到）表行；
#   名单外残留一律清除。幂等：UNIQUE(category, identify) 上 upsert。
def _roster100():
    rows = [g for g in _list(ADMIN + '/guests?no=1&size=1000')
            if str(g.get('groupCode') or '') == GROUP]
    rows.sort(key=lambda g: str(g.get('mobile') or ''))
    return rows[:POOL_PER_CAT]


def _db():
    import sqlite3
    c = sqlite3.connect(os.path.join(ROOT, 'data', 'state.db'),
                        timeout=30)
    c.execute('PRAGMA busy_timeout=30000')
    return c


def _guest_id_by_nick(c):
    out = {}
    for gid, nick in c.execute(
            'SELECT id, nickname FROM guest WHERE activityId=? ORDER BY id',
            (ACTIVITY_ID,)):
        out.setdefault(str(nick or ''), gid)
    return out


def _pool_categories(c):
    cats = {r[0] for r in c.execute(
        "SELECT DISTINCT category FROM winning_round WHERE category<>''")}
    cats |= {r[0] for r in c.execute(
        "SELECT DISTINCT category FROM winning_guest WHERE category<>''")}
    return sorted(cats)


def ensure_pools(log):
    import time as _t
    roster = _roster100()
    if len(roster) < POOL_PER_CAT:
        log('参与池：默认名单仅 %d 人，跳过同步' % len(roster))
        return
    now = _t.strftime('%Y-%m-%d %H:%M:%S')
    c = _db()
    removed = added = fixed = 0
    try:
        # 池的 guestId 必须指向签到表行（大屏 guest store 按它取头像）；
        # 名单里的人若签到表没有，补一行，避免池引用悬空。
        for g in roster:
            nick = str(g.get('realName') or g.get('nickname') or '')
            row = c.execute(
                'SELECT id FROM guest WHERE activityId=? AND nickname=?'
                ' ORDER BY id LIMIT 1', (ACTIVITY_ID, nick)).fetchone()
            if row is None:
                c.execute(
                    'INSERT INTO guest(activityId,nickname,name,mobile,sex,'
                    'area,avatar,extra,createTime,status)'
                    ' VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (ACTIVITY_ID, nick, nick, '', 'u', '',
                     str(g.get('headimgurl') or ''), '{}', now, 'p'))
        gid_by_nick = _guest_id_by_nick(c)
        mobiles = [str(g.get('mobile') or '') for g in roster]
        marks = ','.join('?' * len(mobiles))
        cats = _pool_categories(c)
        for cat in cats:
            cur = c.execute(
                'DELETE FROM winning_guest WHERE category=? AND identify'
                ' NOT IN (%s)' % marks, [cat] + mobiles)
            removed += max(cur.rowcount, 0)
            have = {r[0]: tuple(r[1:]) for r in c.execute(
                'SELECT identify,nickname,avatar,guestId FROM winning_guest'
                ' WHERE category=?', (cat,))}
            for g in roster:
                ident = str(g.get('mobile') or '')
                nick = str(g.get('realName') or g.get('nickname') or '')
                avatar = str(g.get('headimgurl') or '')
                gid = gid_by_nick.get(nick, 0)
                cur_v = have.get(ident)
                if cur_v is None:
                    c.execute(
                        'INSERT INTO winning_guest(category,identify,'
                        'guestId,nickname,avatar,createTime)'
                        ' VALUES(?,?,?,?,?,?)',
                        (cat, ident, gid, nick, avatar, now))
                    added += 1
                elif cur_v != (nick, avatar, gid):
                    c.execute(
                        'UPDATE winning_guest SET nickname=?,avatar=?,'
                        'guestId=? WHERE category=? AND identify=?',
                        (nick, avatar, gid, cat, ident))
                    fixed += 1
        c.commit()
    finally:
        c.close()
    log('参与池：%d 类 × %d 人；清名单外 %d 行，补建 %d 行，纠偏 %d 行'
        % (len(cats), POOL_PER_CAT, removed, added, fixed))


# ── 8. 验证 ─────────────────────────────────────────────────────────
def verify(log):
    fails = []

    def check(cond, msg):
        if not cond:
            fails.append(msg)

    guests = _list(ADMIN + '/guests?no=1&size=1000')
    check(len(guests) >= 100, '用户列表不足 100 人（实际 %d）' % len(guests))
    blanks = [g for g in guests
              if not (str(g.get('realName') or '').strip()
                      or str(g.get('nickname') or '').strip()
                      or str(g.get('mobile') or '').strip())]
    check(not blanks, '仍有 %d 个全空人员' % len(blanks))
    mine = [g for g in guests if str(g.get('groupCode')) == GROUP]
    check(len(mine) >= 100, '默认名单不足 100 人（实际 %d）' % len(mine))
    check(all(g.get('realName') and g.get('mobile') and g.get('headimgurl')
              for g in mine),
          '默认名单里有人缺 名字/电话/头像')
    for part in ('text', 'seat', 'photo'):
        rows = _list('%s/lottery/listdraw/%s/rosters?no=1&size=1000'
                     % (ADMIN, part))
        check(len(rows) >= 100, '名单 %s 不足 100 条（实际 %d）'
              % (part, len(rows)))
    for path in ROUND_PATHS:
        rows = _list(path)
        names = {str(r.get('name') or '') for r in rows}
        got = sum(1 for n, _p, _num in ROUNDS if n in names)
        prizes = sum(len(r.get('winningPrizeList') or []) for r in rows)
        check(got >= 4, '%s 轮次不足 4（实际 %d）' % (path, got))
        check(prizes >= 4, '%s 奖品不足 4（实际 %d）' % (path, prizes))
        dirty = [n for n in names if 'E2E' in n or not n.strip()]
        check(not dirty, '%s 残留脏轮次 %s' % (path, dirty))
        # 后台列表行缩略图绑 row.image：缺了就是裂图
        noimg = [n for n in names
                 if not str(([r for r in rows
                              if str(r.get('name') or '') == n][0]
                             .get('image') or '')).strip()]
        check(not noimg, '%s 有 %d 轮缺缩略图（%s）'
              % (path, len(noimg), ','.join(noimg[:3])))
        # patternCode 必须是图案总表真实码（占位码大屏取不到图案）
        want_pc = ROUND_PATTERN.get(path.rstrip('/').split('/')[-1])
        if want_pc:
            std_names = {n for n, _p, _num in ROUNDS} | {'参与奖'}
            bad_pc = [str(r.get('name') or '') for r in rows
                      if str(r.get('name') or '') in std_names
                      and str(r.get('patternCode') or '') != want_pc]
            check(not bad_pc, '%s 有 %d 轮 patternCode 非真实码 %s（应 %s）'
                  % (path, len(bad_pc), ','.join(bad_pc[:3]), want_pc))
    for path in GAME_PATHS:
        plural = path.rsplit('/', 1)[-1]
        key = GAME_PRIZE_KEY.get(plural, 'gamePrizeList')
        rows = _list(path)
        bad = [str(r.get('name') or r.get('id')) for r in rows
               if not _game_ready(r, key)]
        check(len(rows) >= 4, '%s 轮次不足 4（实际 %d）' % (path, len(rows)))
        check(not bad, '%s 有 %d 轮缺游戏参数或奖品（%s）'
              % (path, len(bad), ','.join(bad[:3])))
    for kind in ('box', 'pachinko'):
        rows = _list('%s/lottery/%s/prizes?no=1&size=100' % (ADMIN, kind))
        check(len(rows) >= 4, '%s 奖品不足 4（实际 %d）' % (kind, len(rows)))
        cfg = _data('%s/lottery/%s' % (ADMIN, kind))
        check(str(cfg.get('status')) == '1', '%s 未开启' % kind)
    lucky = _data(ADMIN + '/lottery/lucky')
    check(len(lucky.get('luckyPrizeList') or []) >= 4,
          'lucky 奖品不足 4（实际 %d）' % len(lucky.get('luckyPrizeList') or []))
    check(str(lucky.get('status')) == '1', 'lucky 未开启')
    ltitle = str((lucky.get('extraData') or {}).get('title') or '')
    check(bool(ltitle) and 'E2E' not in ltitle, 'lucky 标题异常（%r）' % ltitle)
    awards = _list(ADMIN + '/other/awards')
    check(len(awards) >= 4, '奖项不足 4（实际 %d）' % len(awards))
    st = _data(ADMIN + '/starter/setting')
    check(st.get('homeBgType') == 'v' and st.get('homeVideo'),
          '首页视频背景未生效')
    check(st.get('signinBgType') == 'v' and st.get('signinVideo'),
          '签到视频背景未生效')
    codes = json.load(open(os.path.join(ROOT, 'data', 'hudong_codes.json'),
                           encoding='utf-8'))
    on = json.load(open(os.path.join(ROOT, 'data', 'hudongs.json'),
                        encoding='utf-8'))
    missing = [c for c in codes if str(on.get(c)) != '1']
    check(not missing, '仍有 %d 个玩法未开启（如 %s）'
          % (len(missing), ','.join(missing[:5])))

    # 参与池：每个玩法池 == 默认名单 100 人，名单外残留 = 0，
    # guestId 全部指向签到表（否则大屏中奖卡空头像）。
    roster = _roster100()
    if len(roster) >= POOL_PER_CAT:
        c = _db()
        try:
            gid_by_nick = _guest_id_by_nick(c)
            want = {}
            for g in roster:
                nick = str(g.get('realName') or g.get('nickname') or '')
                want[str(g.get('mobile') or '')] = (
                    nick, str(g.get('headimgurl') or ''),
                    gid_by_nick.get(nick, 0))
            for cat in _pool_categories(c):
                rows = c.execute(
                    'SELECT identify,nickname,avatar,guestId FROM'
                    ' winning_guest WHERE category=?', (cat,)).fetchall()
                check(len(rows) == len(want),
                      '%s 池 %d 人（应 %d）' % (cat, len(rows), len(want)))
                stale = [r[0] for r in rows if r[0] not in want]
                check(not stale, '%s 池含 %d 个名单外成员（如 %s）'
                      % (cat, len(stale), ','.join(map(str, stale[:3]))))
                wrong = [r[0] for r in rows if r[0] in want
                         and tuple(r[1:]) != want[r[0]]]
                check(not wrong, '%s 池 %d 行与名单不一致（如 %s）'
                      % (cat, len(wrong), ','.join(map(str, wrong[:3]))))
                nogid = [r[0] for r in rows if int(r[3] or 0) <= 0]
                check(not nogid, '%s 池 %d 行 guestId 悬空（大屏空头像）'
                      % (cat, len(nogid)))
        finally:
            c.close()
    else:
        check(False, '默认名单不足 %d 人，无法校对参与池' % POOL_PER_CAT)

    if fails:
        log('验证失败 %d 项：' % len(fails))
        for f in fails:
            log('  ✗ ' + f)
        return False
    log('验证通过：100 人×名字/电话/头像 · 3 份名单×100 · 24 玩法×4 轮×4 奖品'
        '（含缩略图+真实 patternCode）· 全部玩法池=100 人默认名单 · '
        '23 个趣味游戏每轮有游戏参数+奖品 · box/pachinko/lucky 各 4 奖品 · 4 奖项 · '
        '视频背景 · 101 玩法开启')
    return True


def main():
    verify_only = '--verify-only' in sys.argv
    log = lambda s: print(s, flush=True)
    log('== 全部玩法默认配置（%s）=='
        % ('只验证' if verify_only else '写入 + 验证'))
    if not verify_only:
        ensure_guests(log)
        ensure_rosters(log)
        ensure_rounds(log)
        ensure_game_rounds(log)
        ensure_singletons(log)
        ensure_awards(log)
        ensure_background(log)
        ensure_enabled(log)
        ensure_pools(log)
    sys.exit(0 if verify(log) else 1)


if __name__ == '__main__':
    main()
