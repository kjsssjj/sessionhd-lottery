"""Screen game registry and per-game media slots."""
from __future__ import annotations

import lottery_state as _lottery

_SCREEN_GAMES = (
    'signin', 'wall',
    # 键 = 大屏 hudongCode（单数，与 /screen/#/<code> 路由一致）
    'points', 'ranking', 'eliminate', 'sing', 'answer', 'ccard',
    'energybar', 'horizontal', 'vertical', 'money', 'lrclick',
    'lrslide', 'circletouch', 'hecombine', 'tugofwar', 'boomy',
    'lightup', 'shoot', 'slice', 'beat', 'jumping', 'puzzle', 'rhythm',
    'sport', 'cornucopia', 'box', 'lucky', 'pachinko',
)

# 显示名 = 原站后台活动列表实名（data/real/admin__hudong_list.json；signin 原站无列表项）
_NAMES = {
    'signin': '签到', 'wall': '消息上墙', 'points': '积分游戏', 'ranking': '积分赛',
    'eliminate': '淘汰赛', 'sing': '抢歌游戏', 'answer': '答题闯关', 'ccard': '欢乐棋牌',
    'energybar': '摇一摇', 'horizontal': '横版摇一摇', 'vertical': '竖版摇一摇', 'money': '数钱',
    'lrclick': '左右点击', 'lrslide': '左右滑屏', 'circletouch': '滑屏转圈', 'hecombine': '眼疾手快',
    'tugofwar': '拔河', 'boomy': '好运狂犇', 'lightup': '点亮Logo', 'shoot': '射击游戏',
    'slice': '切切乐', 'beat': '敲敲乐', 'jumping': '跳跳乐', 'puzzle': '拼图',
    'rhythm': '节奏大师', 'sport': '对抗竞技', 'cornucopia': '聚宝盆', 'box': '开盲盒',
    'lucky': '幸运100%', 'pachinko': '弹珠机', 'rain': '红包雨', 'dice': '锦鲤附体',
    'scratch': '刮刮乐', 'voice': '语音夺宝', 'hunter': '欢乐淘宝', 'scan': '码上有礼',
    'firework': '恭喜发财', 'shake': '摇大奖', 'lamp': '跑马灯', 'avatar': '滚动头像',
    'name': '昵称抽奖', 'tiger': '摇奖机', 'listdraw': '名单抽奖', 'seatdraw': '排座抽奖',
    'danmaku': '弹幕抽奖', 'tornado': '炫光抽奖', 'three': '3D抽奖', 'single': '经典抽奖',
    'photodraw': '照片抽奖', 'blessdraw': '祝福抽奖', 'lotdraw': '押宝抽奖', 'welfare': '福利抽奖',
    'ticketdraw': '奖券抽奖',
}

_EXTRA_IMAGE_SLOTS = {
    'rain': (('rainDropImage', '雨滴/红包粒子图'),),
    'dice': (('diceImage', '骰子图'), ('diceFaceAtlas', '骰面图集')),
    'scratch': (('scratchCardImage', '刮奖卡面'), ('scratchSymbolImage', '刮奖符号')),
    'voice': (('microphoneImage', '麦克风图'), ('waveformImage', '声波图')),
    'hunter': (('targetImage', '目标图'),),
    'scan': (('scanFrameImage', '扫码框'), ('scanSuccessImage', '扫码成功图')),
    'firework': (('fireworkSprite', '烟花粒子图'),),
    'shake': (('shakerImage', '摇奖器图'),),
    'lamp': (('lampImage', '灯牌图'),),
    'avatar': (('avatarFrameImage', '头像边框'),),
    'name': (('nameCardImage', '姓名卡片底图'),),
    'tiger': (('reelSymbolAtlas', '转轴符号图集'),),
    'listdraw': (('rosterCardImage', '名单卡片底图'),),
    'seatdraw': (('seatMapImage', '座位图'),),
    'danmaku': (('bulletStyleImage', '弹幕装饰图'),),
    'tornado': (('tornadoSprite', '龙卷风粒子图'),),
    'three': (('selectionCardImage', '抽选卡片图'),),
    'single': (('selectionCardImage', '抽选卡片图'),),
    'photodraw': (('photoFrameImage', '照片边框'),),
    'blessdraw': (('blessingCardImage', '祝福卡片图'),),
    'lotdraw': (('lotteryBoxImage', '抽奖箱图'),),
    'welfare': (('giftBoxImage', '福利礼盒图'),),
    'ticketdraw': (('ticketImage', '奖券底图'),),
    'points': (('rankingBadgeImage', '排行徽章'),),
    'ranking': (('rankingBadgeImage', '排行徽章'),),
    'sing': (('microphoneImage', '麦克风图'),),
    'answer': (('questionCardImage', '题目卡片图'), ('correctImage', '答对图标'),
               ('wrongImage', '答错图标')),
    'ccard': (('cardBackImage', '卡背图'),),
    'pachinko': (('pachinkoBoardImage', '弹珠台底图'),),
    'box': (('boxImage', '盲盒图'),),
    'lucky': (('wheelImage', '幸运转盘图'),),
}

_ASSET_SLOTS = (
    ('backgroundImage', '背景图片', 'image'),
    ('backgroundVideo', '背景视频', 'video'),
    ('music', '背景音乐', 'audio'),
    ('startSound', '开始音效', 'audio'),
    ('endSound', '结束音效', 'audio'),
    ('winSound', '中奖音效', 'audio'),
    ('titleImage', '标题装饰图', 'image'),
    ('characterImage', '角色图', 'image'),
    ('propImage', '道具图', 'image'),
    ('prizeImage', '奖品图', 'image'),
)


# 已接入原站大屏渲染的素材位（game_assets.material_overrides → /m/materials
# customPatternList）。其余素材位只做存档，大屏暂不读取 —— 后台页如实标注。
# 按游戏区分，以 scripts/verify_game_assets_live.py --archive 实测为准
# （2026-12-09：背景真渲染到 DOM 38 个 / 背景音乐真被请求 49 个）。
# 不在集合里的：画布类玩法背景画在 canvas 上（slice 换图会 drawImage 报错）、
# signin 背景取活动设置、rain 素材走另一条链路 —— 这些素材位只存档不注入。
LIVE_BG = frozenset((
    'answer', 'avatar', 'beat', 'blessdraw', 'box', 'ccard', 'danmaku',
    'dice', 'energybar', 'firework', 'hecombine', 'hunter', 'lamp', 'lightup',
    'listdraw', 'lotdraw', 'lucky', 'money', 'name', 'pachinko', 'photodraw',
    'points', 'puzzle', 'scan', 'scratch', 'seatdraw', 'shake', 'shoot',
    'sing', 'single', 'three', 'ticketdraw', 'tiger', 'tornado', 'tugofwar',
    'voice', 'wall', 'welfare',
))
LIVE_BGM = frozenset((
    'answer', 'avatar', 'beat', 'blessdraw', 'boomy', 'box', 'ccard',
    'circletouch', 'cornucopia', 'danmaku', 'dice', 'eliminate', 'energybar',
    'firework', 'hecombine', 'horizontal', 'hunter', 'jumping', 'lamp',
    'lightup', 'listdraw', 'lotdraw', 'lrclick', 'lrslide', 'lucky', 'money',
    'name', 'pachinko', 'photodraw', 'puzzle', 'rhythm', 'scan', 'scratch',
    'seatdraw', 'shake', 'shoot', 'sing', 'single', 'slice', 'sport', 'three',
    'ticketdraw', 'tiger', 'tornado', 'tugofwar', 'vertical', 'voice', 'wall',
    'welfare',
))
_BG_SLOTS = frozenset(('backgroundImage', 'backgroundVideo'))


def slot_live(game, key):
    if key in _BG_SLOTS:
        return game in LIVE_BG
    if key == 'music':
        return game in LIVE_BGM
    return False


def _game(slug):
    extras = _EXTRA_IMAGE_SLOTS.get(slug, ())
    labels = {key: label for key, label, _kind in _ASSET_SLOTS}
    labels.update({key: label for key, label in extras})
    slot_rows = list(_ASSET_SLOTS)
    slot_rows.extend((key, label, 'image') for key, label in extras
                     if key not in labels or key not in {row[0] for row in slot_rows})
    return {
        'id': slug,
        'name': _NAMES.get(slug, slug),
        'slots': [{'key': key, 'label': label, 'kind': kind,
                   'live': slot_live(slug, key)}
                  for key, label, kind in slot_rows],
    }


GAME_IDS = tuple(dict.fromkeys(_SCREEN_GAMES + _lottery.CATEGORIES
                               + _lottery.LOTTERY_CATEGORIES))
GAMES = {slug: _game(slug) for slug in GAME_IDS}


def get_game(slug):
    return GAMES.get(slug)
