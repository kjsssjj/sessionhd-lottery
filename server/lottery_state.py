"""lottery_state.py — 抽奖业务状态层（SQLite 持久化）。

为什么要独立一层
----------------
原来轮次只活在 `ws_extra._ROUNDS` 内存里：后台改配置、大屏开奖、嘉宾中奖
各持一份状态，进程一重启全丢，而且 HTTP 侧与 WS 侧可能 import 成两份模块
（`ws_extra` / `server.ws_extra`），看到的世界都不一样。这里把
**轮次 / 奖品 / 参与嘉宾 / 中奖记录** 全部落到 `data/state.db`，
ws_extra（大屏）、ws_winning（嘉宾）、extra_routes（后台）共用同一份真值。

表结构对齐后台接口字段（camelCase 出参由 `_round_to_dict` 负责）：
  · winning_round   轮次（对应 GET /m/activity/winning/<cat>s 的一行）
  · winning_prize   轮次奖品（winningPrizeList）
  · winning_record  中奖记录（后台中奖名单 / 嘉宾我的奖品 / 大屏滚动名单）
  · winning_guest   参与池（join.enter 的嘉宾，按 identity 去重）

状态语义（线上实测，两族不同，这里是 winning 族）：
  w = 未开始（常态草稿）   i = 进行中   o = 已结束
"""
import json
import os
import secrets
import threading
import time

try:
    from sxhd.media import localize_url as _localize_url
except Exception:                                     # pragma: no cover
    def _localize_url(u):
        return u

try:
    import sqlite3
except Exception:                                     # pragma: no cover
    sqlite3 = None

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# SESSIONHD_STATE_DB 允许把抽奖表指到独立库 —— scripts/e2e_lottery.py
# 用它在临时库上跑闭环回归，完全不动 data/state.db 里的现有数据。
DB = os.environ.get('SESSIONHD_STATE_DB') or os.path.join(_ROOT, 'data', 'state.db')
ACTIVITY_ID = 129015
_lock = threading.RLock()

# 后台路由里的 `<category>s` 复数写法并不规则，按线上实测列全
CATEGORIES = ('rain', 'dice', 'scratch', 'voice', 'hunter', 'scan', 'firework', 'shake')
PLURALS = {
    'rain': 'rains', 'dice': 'dices', 'scratch': 'scratchs', 'voice': 'voices',
    'hunter': 'hunters', 'scan': 'scans', 'firework': 'fireworks', 'shake': 'shakes',
}
PLURAL_TO_CAT = {v: k for k, v in PLURALS.items()}

# 幸运抽奖族：后台 27 个设置页里「轮次制」的玩法，category 直接取大屏
# hudongCode（listdraw/texts、listdraw/seats、listdraw/photos 三套后台路径
# 分别映射 listdraw/seatdraw/photodraw，映射在 extra_routes._LOTTERY_SETS）。
# box/pachinko/lucky/overall 是单例配置，不走轮次表。
LOTTERY_CATEGORIES = (
    'lamp', 'avatar', 'name', 'tiger', 'listdraw', 'seatdraw', 'danmaku',
    'tornado', 'three', 'single', 'photodraw', 'blessdraw', 'lotdraw',
    'welfare', 'ticketdraw',
)


def is_lottery(category):
    return category in LOTTERY_CATEGORIES

# 单例配置玩法（不走轮次表）：盲盒/幸运100%/弹珠机，中奖记录直接落 winning_record
# （roundId=0）。大屏 frame.<cat>.record 应答从 category 维度取。
SINGLE_CATEGORIES = ('box', 'lucky', 'pachinko')

# 奖品类型的中文/金额扩展字段默认值（后台编辑器会带过来，这里只做兜底）
_DEFAULT_PRIZE = {
    'type': 'other', 'prizeName': '', 'image': '',
    'num': 0, 'lastNum': 0, 'sort': 0,
}

# lotdraw 奖品「签名称」词池 —— 原站后台 LotdrawEdit 实读（data-6iuI-c52.js
# 的 k()）：编辑器在奖品行缺 extraData 时从这里随机取一个（空格按原样保留）。
# 大屏 createLotdrawElement 直接读 `t.extraData.signName` 无兜底，缺了必抛
# TypeError（2026-12-05 VAL-3 实测）；服务端写入时同样保证，与编辑器等价。
_SIGN_NAMES = (
    '鹏程万里', '蒸蒸日上', '马到成 功', '平平安安', '花好月圆', '财源广进',
    '心想事成', '大展鸿图', '万事如意', '开开心心', '事事顺心', '大吉大利',
    '四季平安', '平安喜乐', '龙马精神', '金玉满堂', '喜气洋洋', ' 恭喜发财',
    '日新月异', '财源滚滚', '笑口常开', '好运连连', '招财进宝', '幸福快乐',
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS winning_round(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    name TEXT DEFAULT '',
    status TEXT DEFAULT 'w',
    display TEXT DEFAULT '0',
    sort INTEGER DEFAULT 0,
    patternCode TEXT DEFAULT '',
    duration INTEGER DEFAULT 0,
    odds INTEGER DEFAULT 5,
    maxDrawCount INTEGER DEFAULT 1,
    repeatDraw TEXT DEFAULT '2',
    showNameOnScreen TEXT DEFAULT '1',
    dispatchRateType TEXT DEFAULT 'smooth',
    onlyBest TEXT DEFAULT '0',
    showDrawAmount TEXT DEFAULT '0',
    isPaused TEXT DEFAULT '0',
    extraData TEXT DEFAULT '{}',
    hudongJoinDisplay TEXT DEFAULT '',
    hudongJoinGroup TEXT DEFAULT '',
    createTime TEXT DEFAULT '',
    startTime TEXT DEFAULT '',
    payload TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS winning_prize(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    roundId INTEGER NOT NULL,
    tradeNo TEXT DEFAULT '',
    type TEXT DEFAULT 'other',
    prizeName TEXT DEFAULT '',
    image TEXT DEFAULT '',
    num INTEGER DEFAULT 0,
    lastNum INTEGER DEFAULT 0,
    sort INTEGER DEFAULT 0,
    extra TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS winning_record(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    roundId INTEGER NOT NULL,
    category TEXT DEFAULT '',
    identify TEXT DEFAULT '',
    guestId INTEGER DEFAULT 0,
    nickname TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    prizeId INTEGER DEFAULT 0,
    prizeName TEXT DEFAULT '',
    prizeType TEXT DEFAULT 'other',
    prizeImage TEXT DEFAULT '',
    tradeNo TEXT DEFAULT '',
    status TEXT DEFAULT '0',
    amount REAL DEFAULT 0,
    whiteList TEXT DEFAULT '0',
    rosterId INTEGER DEFAULT 0,
    content TEXT DEFAULT '',
    createTime TEXT DEFAULT '',
    verifyTime TEXT DEFAULT '',
    isVoided INTEGER DEFAULT 0,
    voidedAt TEXT DEFAULT '',
    voidReason TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS winning_guest(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    identify TEXT NOT NULL,
    guestId INTEGER DEFAULT 0,
    nickname TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    createTime TEXT DEFAULT '',
    UNIQUE(category, identify)
);
CREATE TABLE IF NOT EXISTS lottery_action(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    roundId INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor TEXT DEFAULT '',
    details TEXT DEFAULT '{}',
    createTime TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS game_score(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    roundId INTEGER NOT NULL,
    identify TEXT NOT NULL,
    guestId INTEGER DEFAULT 0,
    teamId INTEGER DEFAULT 0,
    score REAL DEFAULT 0,
    level INTEGER DEFAULT 1,
    updateTime TEXT DEFAULT '',
    UNIQUE(roundId, identify)
);
"""


def _conn():
    if sqlite3 is None:                            # pragma: no cover
        raise RuntimeError('sqlite3 不可用')
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=30, check_same_thread=False)
    c.execute('PRAGMA busy_timeout=30000')
    c.row_factory = sqlite3.Row
    return c


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _json_or(default, raw):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


_DATA_DIR = os.path.join(_ROOT, 'data')
_TICKETS_FILE = 'lottery_tickets.json'
_GRANTS_FILE = 'lottery_grants.json'
_MONEY_TYPES = ('money', 'redpacket', 'red_packet', 'cash', 'hb', 'packet')


def _read_data_file(name, default):
    try:
        with open(os.path.join(_DATA_DIR, name), encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _write_data_file(name, obj):
    os.makedirs(_DATA_DIR, exist_ok=True)
    path = os.path.join(_DATA_DIR, name)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _log_action(c, category, round_id, action, actor='host', details=None):
    c.execute(
        "INSERT INTO lottery_action(category,roundId,action,actor,details,createTime)"
        " VALUES(?,?,?,?,?,?)",
        (category, int(round_id), action, str(actor or '')[:80],
         json.dumps(details or {}, ensure_ascii=False), _now()))


def actions_for_round(category, round_id=None, limit=100):
    with _lock, _conn() as c:
        if round_id is None:
            rows = c.execute(
                "SELECT * FROM lottery_action WHERE category=? ORDER BY id DESC LIMIT ?",
                (category, max(1, min(int(limit), 500)))).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM lottery_action WHERE category=? AND roundId=? ORDER BY id",
                (category, int(round_id))).fetchall()
            return [_action_to_dict(row) for row in rows]
        rows.reverse()
        return [_action_to_dict(row) for row in rows]


def _action_to_dict(row):
    return {
        'id': row['id'], 'category': row['category'], 'roundId': row['roundId'],
        'action': row['action'], 'actor': row['actor'],
        'details': _json_or({}, row['details']), 'createTime': row['createTime'],
    }


def _guest_id_for(c, identify, nickname='', avatar=''):
    """把参与身份映射到 `guest` 表 id 空间（大屏 guest store 的真值）。

    大屏连接初始化推 `state.guest_list()`，它查的是 guest 表（id 1..N）；
    luckydraw 组用 guestIdList 去 messageHandler.guest.get(id) 取人，
    所以参与池里的 guestId 必须落在同一 id 空间。

    映射顺序：纯数字 id / `guestN` → guest.id；identify 命中
    mobile/nickname → 该 id；nickname 命中 → 该 id；都不中则建一行
    guest。临时库（SESSIONHD_STATE_DB 没有 guest 表）返回 0，
    由调用方回落到旧的 `100000+rowid`。
    """
    ident = str(identify or '').strip()
    nick = str(nickname or '').strip()
    try:
        gid = 0
        if ident.isdigit():
            gid = int(ident)
        elif ident.lower().startswith('guest') and ident[5:].isdigit():
            gid = int(ident[5:])
        row = None
        if gid:
            row = c.execute("SELECT id FROM guest WHERE id=?", (gid,)).fetchone()
        if not row and ident:
            row = c.execute(
                "SELECT id FROM guest WHERE activityId=? AND"
                " (mobile=? OR nickname=? OR name=?) ORDER BY id LIMIT 1",
                (ACTIVITY_ID, ident, ident, ident)).fetchone()
        if not row and nick:
            row = c.execute(
                "SELECT id FROM guest WHERE activityId=? AND"
                " (nickname=? OR name=?) ORDER BY id LIMIT 1",
                (ACTIVITY_ID, nick, nick)).fetchone()
        if row:
            return int(row['id'])
        cur = c.execute(
            "INSERT INTO guest(activityId,nickname,name,avatar,createTime)"
            " VALUES(?,?,?,?,?)",
            (ACTIVITY_ID, nick or ident, nick or ident, avatar or '', _now()))
        return int(cur.lastrowid)
    except Exception:
        return 0


def _guest_avatar(c, gid):
    """guest 表里的头像原值（临时库没 guest 表时返回 ''）。

    只给「写入路径补头像」用；读出口的兑底在 avatars.resolve_avatar。
    临时库探针（SESSIONHD_STATE_DB，A9/A10/A12 都这么跑）里 lottery 自己
    建的库里没有 guest 表 —— 裸查询会抛 OperationalError 打断开奖，
    与 _guest_id_for 的临时库约定一致：查不到就当空。
    """
    if not gid:
        return ''
    try:
        row = c.execute("SELECT avatar FROM guest WHERE id=?", (gid,)).fetchone()
        return (row['avatar'] if row else '') or ''
    except Exception:
        return ''


# ---------------------------------------------------------------- 初始化 / 种子

def init():
    """建表 + 每个中奖玩法种一个默认轮次（rain 与旧值完全一致）。"""
    with _lock, _conn() as c:
        c.executescript(_SCHEMA)
        # 老库补 payload 列（页面特有余量字段的 JSON 容器）
        cols = {r[1] for r in c.execute('PRAGMA table_info(winning_round)')}
        if 'payload' not in cols:
            c.execute("ALTER TABLE winning_round ADD COLUMN payload TEXT DEFAULT '{}'")
        # 老库补中奖记录两列（2026-12-05 线上实测报缺）：
        #   rosterId —— 大屏中奖名单按 record.rosterId 反查名单对象
        #     （fillListdrawData 对 listdrawRecordList 逐条 get(rosterId)），
        #     缺它名单项 = {}，名字/座位/奖品全空（VAL-2 截图实证）；
        #   content  —— 线上记录形如 "一等奖 最强"（轮次名 + 副名），
        #     大屏奖品行与奖品图都从它取（record-prize / getPrizeImage）。
        rcols = {r[1] for r in c.execute('PRAGMA table_info(winning_record)')}
        if 'rosterId' not in rcols:
            c.execute('ALTER TABLE winning_record ADD COLUMN rosterId INTEGER DEFAULT 0')
        if 'content' not in rcols:
            c.execute("ALTER TABLE winning_record ADD COLUMN content TEXT DEFAULT ''")
        for column, declaration in (
                ('isVoided', 'INTEGER DEFAULT 0'),
                ('voidedAt', "TEXT DEFAULT ''"),
                ('voidReason', "TEXT DEFAULT ''")):
            if column not in rcols:
                c.execute('ALTER TABLE winning_record ADD COLUMN %s %s'
                          % (column, declaration))
        # 8 个中奖玩法都必须有轮次：嘉宾端 ws/winning?hudongCode=<cat> 进页收
        # turn 后立刻发 prepare.join，票据取不到则回空数组，页面 prizeList=[]，
        # 画布就绪回调里 currPrize.status 必崩（scratch 实测 P0）。
        for _cat in CATEGORIES:
            n = c.execute('SELECT COUNT(*) FROM winning_round WHERE category=?',
                          (_cat,)).fetchone()[0]
            if n == 0:
                _insert_seed(c, _cat)
        c.commit()


def _insert_seed(c, cat='rain'):
    now = _now()
    name = '复刻测试红包雨' if cat == 'rain' else '复刻默认轮次'
    pattern = 'rain_zhongq' if cat == 'rain' else '%s_default' % cat
    cur = c.execute(
        "INSERT INTO winning_round(category,name,status,display,sort,patternCode,duration,odds,"
        "maxDrawCount,repeatDraw,showNameOnScreen,dispatchRateType,extraData,createTime)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cat, name, 'w', '1', 0, pattern,
         0, 1, 1, '2', '1', 'smooth',
         json.dumps({'speed': '1'}, ensure_ascii=False), now))
    rid = cur.lastrowid
    c.execute(
        "INSERT INTO winning_prize(roundId,tradeNo,type,prizeName,image,num,lastNum,sort)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (rid, 'O2611261841493639502', 'other', '复刻测试奖品',
         'https://static.newstartjx.com/files/docs/download/rebuild-prize.png',
         100, 100, 0))


# ---------------------------------------------------------------- 行 -> dict

def _prize_to_dict(row):
    # extra 里是奖品编辑器带过来的扩展字段（amount/packetAmount/
    # distributionMethod/guestId…）：后台保存 -> 回读必须原样带回，
    # 否则红包奖品重新打开编辑页金额就被清空。
    extra = _json_or({}, row['extra']) if 'extra' in row.keys() else {}
    if not isinstance(extra, dict):
        extra = {}
    out = dict(extra)
    out.update({
        'id': row['id'], 'tradeNo': row['tradeNo'], 'type': row['type'],
        'prizeName': row['prizeName'], 'name': row['prizeName'],
        'image': row['image'],
        'num': row['num'], 'lastNum': row['lastNum'], 'sort': row['sort'],
    })
    # 原站大屏/手机端都按 `"paid" === p.packetRechargeStatus` 过滤奖品
    # （screen chunk-0efaafc6 与 client/clientapp 实读）：缺该字段时奖品在
    # 大屏与手机上整体消失；lotdraw 还会因奖品列表为空取模除以 0 →
    # `reading 'image'` TypeError（2026-12-05 VAL-3 实测）。本地没有红包
    # 充值流程，默认按可用处理；extra 里显式带值（如 unpaid）时以 extra 为准。
    out.setdefault('packetRechargeStatus', 'paid')
    # 老行兜底：extraData 可能缺失（lotdraw 大屏读 .signName 无兜底）；
    # 新写入由 _replace_prizes 保证带真实签名称，这里只保证形状不崩。
    ed = out.get('extraData')
    if not isinstance(ed, dict):
        ed = {}
    ed.setdefault('signName', '')
    out['extraData'] = ed
    return out


def _round_to_dict(row, prizes):
    # payload 里是各玩法特有余量字段（listdraw 的 num/subName、lotdraw 的
    # totalRow/totalCol、seatdraw 的分组设置…），先铺底再用表字段覆盖，
    # 保证 27 个设置页保存后都能原样回显。
    extra = _json_or({}, row['payload']) if 'payload' in row.keys() else {}
    if not isinstance(extra, dict):
        extra = {}
    out = dict(extra)
    out.update({
        'activityId': ACTIVITY_ID,
        'id': row['id'],
        'category': row['category'],
        'hudongCode': row['category'],
        'name': row['name'],
        'status': row['status'],
        'display': row['display'],
        'sort': row['sort'],
        'patternCode': row['patternCode'],
        'duration': row['duration'],
        'odds': row['odds'],
        'maxDrawCount': row['maxDrawCount'],
        'repeatDraw': row['repeatDraw'],
        'showNameOnScreen': row['showNameOnScreen'],
        'dispatchRateType': row['dispatchRateType'],
        'onlyBest': row['onlyBest'],
        'showDrawAmount': row['showDrawAmount'],
        'isPaused': row['isPaused'],
        'extraData': _json_or({}, row['extraData']),
        'hudongJoinDisplay': _json_or(row['hudongJoinDisplay'] or '',
                                      row['hudongJoinDisplay']),
        'hudongJoinGroup': _json_or(row['hudongJoinGroup'] or '',
                                    row['hudongJoinGroup']),
        'createTime': row['createTime'],
        'startTime': row['startTime'],
        'winningPrizeList': prizes,
        # 各编辑页读的奖品字段名不同（LotdrawEdit/WelfareEdit/GameEdit 实读），全部给别名
        'hudongPrizeList': prizes,
        'lotdrawPrizeList': prizes,
        'welfarePrizeList': prizes,
        'gamePrizeList': prizes,
        # 趣味游戏编辑页另有自己的字段名（AnswerEdit/CcardEdit 读 answerPrizeList，
        # PuzzleEdit 读 stagePrizeList，Eliminate 读 eliminatePrizeList）——
        # 以奖品表为准，不让 payload 里的旧空数组盖住真实奖品
        'answerPrizeList': prizes,
        'stagePrizeList': prizes,
        'eliminatePrizeList': prizes,
    })
    return out


def _load_round(c, row):
    prizes = [dict(_prize_to_dict(p)) for p in c.execute(
        "SELECT * FROM winning_prize WHERE roundId=? ORDER BY sort,id", (row['id'],))]
    return _round_to_dict(row, prizes)


# ---------------------------------------------------------------- 轮次查询

def list_rounds(category):
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM winning_round WHERE category=? ORDER BY sort,id",
            (category,)).fetchall()
        return [_load_round(c, r) for r in rows]


def get_round(category, rid=None):
    with _lock, _conn() as c:
        if rid is None:
            row = c.execute(
                "SELECT * FROM winning_round WHERE category=? ORDER BY"
                " CASE display WHEN '1' THEN 0 ELSE 1 END, CASE status WHEN 'i' THEN 0 ELSE 1 END,"
                " sort, id LIMIT 1", (category,)).fetchone()
        else:
            row = c.execute("SELECT * FROM winning_round WHERE category=? AND id=?",
                            (category, int(rid))).fetchone()
        return _load_round(c, row) if row else None


def current_round(category):
    return get_round(category, None)


def _round_row(c, category, rid=None):
    if rid is not None:
        return c.execute("SELECT * FROM winning_round WHERE category=? AND id=?",
                         (category, int(rid))).fetchone()
    return c.execute(
        "SELECT * FROM winning_round WHERE category=? ORDER BY"
        " CASE display WHEN '1' THEN 0 ELSE 1 END, CASE status WHEN 'i' THEN 0 ELSE 1 END,"
        " sort, id LIMIT 1", (category,)).fetchone()


# ---------------------------------------------------------------- 轮次写操作

_ROUND_FIELDS = {
    'name': ('name', str), 'display': ('display', str), 'sort': ('sort', int),
    'patternCode': ('patternCode', str), 'duration': ('duration', int),
    'odds': ('odds', int), 'maxDrawCount': ('maxDrawCount', int),
    'repeatDraw': ('repeatDraw', str), 'showNameOnScreen': ('showNameOnScreen', str),
    'dispatchRateType': ('dispatchRateType', str), 'onlyBest': ('onlyBest', str),
    'showDrawAmount': ('showDrawAmount', str), 'isPaused': ('isPaused', str),
    'extraData': ('extraData', 'json'), 'hudongJoinDisplay': ('hudongJoinDisplay', 'json'),
    'hudongJoinGroup': ('hudongJoinGroup', 'json'),
}

# payload 列不重复存放的键：表字段 + 只读字段 + 奖品别名
_ROUND_SKIP = {
    'id', 'category', 'hudongCode', 'activityId', 'createTime', 'startTime',
    'payload', 'winningPrizeList', 'hudongPrizeList', 'lotdrawPrizeList',
    'welfarePrizeList', 'prizeList', 'answerPrizeList', 'stagePrizeList',
    'eliminatePrizeList',
}

# 各玩法编辑页的奖品数组字段名（LotdrawEdit/WelfareEdit/HudongJoinPrizeList 实读）
_PRIZE_LIST_KEYS = ('winningPrizeList', 'hudongPrizeList', 'lotdrawPrizeList',
                    'welfarePrizeList', 'prizeList', 'gamePrizeList',
                    'answerPrizeList', 'stagePrizeList', 'eliminatePrizeList')


def _extract_prizes(payload):
    """从各玩法实体里找奖品数组；没有时用 image/subName/num 合成一条。

    返回 None 表示本次保存没带奖品信息 —— 不动已存奖品
    （否则改个名字就会把奖品清空）。
    """
    for k in _PRIZE_LIST_KEYS:
        v = payload.get(k)
        if isinstance(v, list) and v:
            return v
    if payload.get('image') or payload.get('subName') or payload.get('prizeName'):
        return [{
            'prizeName': (payload.get('prizeName') or payload.get('subName')
                          or payload.get('name') or ''),
            'image': payload.get('image') or '',
            'num': payload.get('num') or 0,
            'type': payload.get('prizeType') or 'other',
        }]
    return None


def save_round(category, payload, rid=None):
    """后台保存：无 id 新建，有 id 更新。返回保存后的轮次 dict。"""
    if rid is None and payload.get('id'):
        rid = int(payload['id'])
    prizes = _extract_prizes(payload)
    with _lock, _conn() as c:
        cols, vals = [], []
        for key, (col, typ) in _ROUND_FIELDS.items():
            if key not in payload:
                continue
            v = payload.get(key)
            if typ is int:
                try:
                    v = int(v or 0)
                except Exception:
                    v = 0
            elif typ == 'json':
                v = json.dumps(v if isinstance(v, (dict, list)) else {},
                               ensure_ascii=False)
            else:
                v = '' if v is None else str(v)
            cols.append(col)
            vals.append(v)
        if rid:
            row = c.execute("SELECT * FROM winning_round WHERE id=?", (rid,)).fetchone()
            if not row:
                rid = None
        # 页面特有余量字段（不落表的）统一进 payload —— 27 个设置页字段各异
        extra = {}
        if rid:
            prow = c.execute("SELECT payload FROM winning_round WHERE id=?",
                             (int(rid),)).fetchone()
            if prow:
                extra = _json_or({}, prow['payload'])
                if not isinstance(extra, dict):
                    extra = {}
        elif isinstance(payload.get('payload'), dict):
            extra = dict(payload['payload'])
        for k, v in payload.items():
            if k in _ROUND_FIELDS or k in _ROUND_SKIP:
                continue
            extra[k] = v
        cols.append('payload')
        vals.append(json.dumps(extra, ensure_ascii=False))
        if rid:
            c.execute("UPDATE winning_round SET %s WHERE id=?" %
                      ','.join('%s=?' % x for x in cols), vals + [rid])
        else:
            cols.append('category')
            vals.append(category)
            cols.append('createTime')
            vals.append(_now())
            cur = c.execute("INSERT INTO winning_round(%s) VALUES(%s)" %
                            (','.join(cols), ','.join('?' * len(cols))), vals)
            rid = cur.lastrowid
        if str(payload.get('display')) == '1':
            c.execute("UPDATE winning_round SET display='0' WHERE category=? AND id<>?",
                      (category, rid))
        if prizes is not None:
            _replace_prizes(c, rid, prizes)
        c.commit()
        row = c.execute("SELECT * FROM winning_round WHERE id=?", (rid,)).fetchone()
        return _load_round(c, row)


def _replace_prizes(c, rid, prizes):
    old = {}
    for p in c.execute("SELECT * FROM winning_prize WHERE roundId=?", (rid,)):
        if p['tradeNo']:
            old[p['tradeNo']] = p
    c.execute("DELETE FROM winning_prize WHERE roundId=?", (rid,))
    for i, p in enumerate(prizes):
        if not isinstance(p, dict):
            continue
        num = int(p.get('num') or 0)
        base = old.get(p.get('tradeNo') or '')
        last = p.get('lastNum')
        if last is None:
            last = base['lastNum'] if base else num
        extra = {k: v for k, v in p.items()
                 if k not in ('id', 'tradeNo', 'type', 'prizeName', 'name',
                              'image', 'num', 'lastNum', 'sort')}
        if base is not None:
            # 部分保存（只带 num/lastNum 等）时保留旧扩展字段，
            # 避免一次轻量更新把红包金额/发放方式清掉。
            base_extra = _json_or({}, base['extra']) if 'extra' in base.keys() else {}
            if isinstance(base_extra, dict):
                # extraData（lotdraw 签名称）嵌套合并：轻量保存不带签名称时
                # 不能把已存值冲掉（与红包金额同一原则）。
                bed = base_extra.get('extraData')
                ned = extra.get('extraData')
                if isinstance(bed, dict) and isinstance(ned, dict):
                    merged = dict(bed)
                    merged.update(ned)
                    extra['extraData'] = merged
                base_extra.update(extra)
                extra = base_extra
        # 与后台编辑器等价：奖品行必须带 extraData.signName（缺则从原站
        # 同款词池取）；已有值（用户填的签名称）一律不覆盖。
        ed = extra.get('extraData')
        if not isinstance(ed, dict):
            ed = {}
        ed.setdefault('signName', secrets.choice(_SIGN_NAMES))
        extra['extraData'] = ed
        c.execute(
            "INSERT INTO winning_prize(roundId,tradeNo,type,prizeName,image,num,lastNum,sort,extra)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (rid, p.get('tradeNo') or _trade_no('O'), p.get('type') or 'other',
             p.get('prizeName') or p.get('name') or '', p.get('image') or '',
             num, int(last or 0), int(p.get('sort') if p.get('sort') is not None else i),
             json.dumps(extra, ensure_ascii=False)))


def delete_round(category, rid):
    with _lock, _conn() as c:
        row = c.execute("SELECT id FROM winning_round WHERE category=? AND id=?",
                        (category, int(rid))).fetchone()
        if not row:
            return False
        c.execute("DELETE FROM winning_prize WHERE roundId=?", (int(rid),))
        # 中奖记录必须随轮次一起清理：否则后台名单按 hudongCode 仍会
        # 显示孤儿记录，而按 roundId 又找不到所属轮次。
        c.execute("DELETE FROM winning_record WHERE roundId=?", (int(rid),))
        c.execute("DELETE FROM winning_round WHERE id=?", (int(rid),))
        c.commit()
        return True


def set_display(category, rid):
    with _lock, _conn() as c:
        c.execute("UPDATE winning_round SET display='0' WHERE category=?", (category,))
        c.execute("UPDATE winning_round SET display='1' WHERE category=? AND id=?",
                  (category, int(rid)))
        c.commit()


def sort_rounds(category, rows):
    """POST <url>/sort：body 是排好序的轮次数组，按数组顺序写 sort。"""
    with _lock, _conn() as c:
        for i, r in enumerate(rows or []):
            if isinstance(r, dict) and r.get('id'):
                c.execute("UPDATE winning_round SET sort=? WHERE category=? AND id=?",
                          (i, category, int(r['id'])))
        c.commit()


def set_paused(category, rid, paused):
    with _lock, _conn() as c:
        c.execute("UPDATE winning_round SET isPaused=? WHERE category=? AND id=?",
                  ('1' if paused else '0', category, int(rid)))
        c.commit()


def reset_round(category, rid=None):
    """重置为未开始：清空中奖记录，奖品余量恢复为 num。

    rid 为空时重置该分类下全部轮次（后台重置按钮不带 id）。
    """
    ids = []
    with _lock, _conn() as c:
        if rid:
            rows = c.execute("SELECT id FROM winning_round WHERE category=? AND id=?",
                             (category, int(rid))).fetchall()
        else:
            rows = c.execute("SELECT id FROM winning_round WHERE category=?",
                             (category,)).fetchall()
        for r in rows:
            ids.append(r['id'])
            c.execute("UPDATE winning_round SET status='w', startTime='', isPaused='0'"
                      " WHERE id=?", (r['id'],))
            c.execute("UPDATE winning_prize SET lastNum=num WHERE roundId=?", (r['id'],))
            c.execute("DELETE FROM winning_record WHERE roundId=?", (r['id'],))
        c.commit()
    return ids


def start_round(category, rid=None, actor='host'):
    """w -> i。同分类只允许一个进行中轮次（其余 i 强制结束）。"""
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = _round_row(c, category, rid)
        if not row:
            return None
        if row['status'] == 'i':
            return _load_round(c, row)
        now = _now()
        previous = c.execute(
            "SELECT id FROM winning_round WHERE category=? AND id<>? AND status='i'",
            (category, row['id'])).fetchall()
        for old in previous:
            _log_action(c, category, old['id'], 'stop', actor,
                        {'reason': 'superseded by another round'})
        c.execute("UPDATE winning_round SET status='o' WHERE category=? AND id<>? AND status='i'",
                  (category, row['id']))
        c.execute("UPDATE winning_round SET status='i', startTime=?, isPaused='0',"
                  " display='1' WHERE id=?", (now, row['id']))
        c.execute("UPDATE winning_round SET display='0' WHERE category=? AND id<>?",
                  (category, row['id']))
        _log_action(c, category, row['id'], 'start', actor)
        c.commit()
        row = c.execute("SELECT * FROM winning_round WHERE id=?", (row['id'],)).fetchone()
        return _load_round(c, row)


def over_round(category, rid=None, actor='host'):
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = _round_row(c, category, rid)
        if not row:
            return None
        changed = c.execute(
            "UPDATE winning_round SET status='o' WHERE id=? AND status='i'",
            (row['id'],)).rowcount
        if changed:
            _log_action(c, category, row['id'], 'stop', actor)
        c.commit()
        row = c.execute("SELECT * FROM winning_round WHERE id=?", (row['id'],)).fetchone()
        return _load_round(c, row)


# ---------------------------------------------------------------- 参与池

def _pool_join(c, category, identify, nickname='', avatar=''):
    identify = (identify or '').strip() or 'anonymous'
    row = c.execute("SELECT * FROM winning_guest WHERE category=? AND identify=?",
                    (category, identify)).fetchone()
    if row:
        if nickname and nickname != row['nickname']:
            c.execute("UPDATE winning_guest SET nickname=? WHERE id=?",
                      (nickname, row['id']))
            row = c.execute("SELECT * FROM winning_guest WHERE id=?",
                            (row['id'],)).fetchone()
        # 旧数据修复：100000+rowid 是历史错映射，能对上 guest 表就改正。
        # 头像专项（2026-12-09）：同时从 guest 表补头像（前端中奖名单读
        # winning_guest.avatar；原本就空的保持空，读时走 resolve_avatar 兜底）。
        if not row['guestId'] or int(row['guestId']) >= 100000:
            gid = _guest_id_for(c, identify, nickname or row['nickname'],
                                row['avatar'])
            if gid:
                gav = _guest_avatar(c, gid)
                c.execute("UPDATE winning_guest SET guestId=?, avatar=? WHERE id=?",
                          (gid, row['avatar'] or gav, row['id']))
                row = c.execute("SELECT * FROM winning_guest WHERE id=?",
                                (row['id'],)).fetchone()
        elif not (row['avatar'] or ''):
            # guestId 正常但头像空的存量行，写入路径顺手补齐
            gav = _guest_avatar(c, row['guestId'])
            if gav:
                c.execute("UPDATE winning_guest SET avatar=? WHERE id=?",
                          (gav, row['id']))
                row = c.execute("SELECT * FROM winning_guest WHERE id=?",
                                (row['id'],)).fetchone()
    else:
        nick = nickname or ('嘉宾%s' % identify[-4:])
        gid = _guest_id_for(c, identify, nick, avatar)
        # 头像专项：入参没带头像时从 guest 表取
        if not avatar and gid:
            avatar = _guest_avatar(c, gid)
        cur = c.execute(
            "INSERT INTO winning_guest(category,identify,guestId,nickname,avatar,createTime)"
            " VALUES(?,?,?,?,?,?)", (category, identify, gid, nick, avatar, _now()))
        if not gid:
            gid = 100000 + cur.lastrowid
            c.execute("UPDATE winning_guest SET guestId=? WHERE id=?",
                      (gid, cur.lastrowid))
        row = c.execute("SELECT * FROM winning_guest WHERE id=?",
                        (cur.lastrowid,)).fetchone()
    return _guest_to_dict(row)


def pool_join(category, identify, nickname='', avatar=''):
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        guest = _pool_join(c, category, identify, nickname, avatar)
        c.commit()
        return guest


def _guest_to_dict(row):
    d = {'id': row['guestId'] or row['id'], 'guestId': row['guestId'] or row['id'],
         'identify': row['identify'], 'nickname': row['nickname'],
         'name': row['nickname'], 'avatar': row['avatar'],
         'headimgurl': row['avatar']}
    # 头像统一兜底（读出口）：winning_guest.avatar 存量 24049 行全空，
    # 评选/中奖名单上屏都经这里 -> avatars.resolve_avatar 三层兜底。
    try:
        import avatars
        _u = avatars.resolve_avatar(d)
        if _u:
            d['avatar'] = _u
            d['headimgurl'] = _u
    except Exception:
        pass
    return d


def pool_list(category):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM winning_guest WHERE category=? ORDER BY id DESC",
                         (category,)).fetchall()
        return [_guest_to_dict(r) for r in rows]


def pool_count(category):
    with _lock, _conn() as c:
        return c.execute("SELECT COUNT(*) FROM winning_guest WHERE category=?",
                         (category,)).fetchone()[0]


def identity_guest(category, identify):
    return pool_join(category, identify)


def pool_find(category, identify):
    """只查不建：leave 等「离开」路径不能因为查不到就 INSERT 新成员。"""
    identify = (identify or '').strip() or 'anonymous'
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM winning_guest WHERE category=? AND identify=?",
                        (category, identify)).fetchone()
        return _guest_to_dict(row) if row else None


# ---------------------------------------------------------------- 中奖记录

def _trade_no(prefix='T'):
    return prefix + time.strftime('%y%m%d%H%M%S') + '%06d' % secrets.randbelow(1000000)


def _unique_trade_no(c, prefix='T'):
    for _ in range(10):
        trade_no = _trade_no(prefix)
        if not c.execute("SELECT 1 FROM winning_record WHERE tradeNo=? LIMIT 1",
                         (trade_no,)).fetchone():
            return trade_no
    raise RuntimeError('无法生成唯一中奖订单号')


def _record_to_dict(row):
    d = {
        'id': row['id'], 'winningRecordId': row['id'],
        'roundId': row['roundId'], 'hudongId': row['roundId'],
        'hudongCode': row['category'], 'category': row['category'],
        'identify': row['identify'], 'guestId': row['guestId'],
        # 线上记录三键（2026-12-05 实抓 listdraw/seatdraw 信封）：
        #   rosterId 供大屏把记录换成名单对象；listdrawId = 轮次 id；
        #   content = 轮次名 + 副名（大屏奖品行/奖品图取词）。
        'rosterId': row['rosterId'] if 'rosterId' in row.keys() else 0,
        'listdrawId': row['roundId'],
        # lotdraw 大屏记录弹窗按 `recordList.filter(t => t.lotdrawPrizeId === 奖品.id)`
        # 分组（chunk-0efaafc6 showRecord 实读）。
        'lotdrawPrizeId': row['prizeId'],
        'content': (row['content'] if 'content' in row.keys() else '') or '',
        'nickname': row['nickname'], 'name': row['nickname'],
        'avatar': row['avatar'], 'headimgurl': row['avatar'],
        # 盲盒/弹珠机大屏记录条读 r.guest.name / r.guest.headimgurl（实读），
        # 中奖记录统一带上 guest 子对象（赢家身份），其余页面不受影响。
        'guest': {'name': row['nickname'], 'headimgurl': row['avatar']},
        'prizeId': row['prizeId'], 'prizeName': row['prizeName'],
        'name': row['prizeName'], 'type': row['prizeType'],
        'prizeType': row['prizeType'], 'image': row['prizeImage'],
        'prizeImage': row['prizeImage'], 'tradeNo': row['tradeNo'],
        'status': row['status'], 'whiteList': row['whiteList'],
        'description': row['amount'], 'amount': row['amount'],
        'createTime': row['createTime'], 'verifyTime': row['verifyTime'],
        'isVoided': bool(row['isVoided']) if 'isVoided' in row.keys() else False,
        'voidedAt': row['voidedAt'] if 'voidedAt' in row.keys() else '',
        'voidReason': row['voidReason'] if 'voidReason' in row.keys() else '',
    }
    # 头像统一兜底（读出口）：中奖结果页/我的奖品都经这里。
    try:
        import avatars
        _u = avatars.resolve_avatar(d)
        if _u:
            d['avatar'] = _u
            d['headimgurl'] = _u
    except Exception:
        pass
    return d


def records_for_round(rid):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM winning_record WHERE roundId=?"
                         " AND isVoided=0 ORDER BY id",
                         (int(rid),)).fetchall()
        return [_record_to_dict(r) for r in rows]


def records_for_category(category):
    """按 category 取中奖记录（单例玩法 box/lucky/pachinko，roundId=0）。"""
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM winning_record WHERE category=?"
                         " AND isVoided=0 ORDER BY id DESC",
                         (category,)).fetchall()
        return [_record_to_dict(r) for r in rows]


def record_instant_win(category, identify, nickname='', avatar='',
                       prize_name='', content='', guest_id=0):
    """单例玩法即时中奖：写一条 winning_record（roundId=0）并返回读出口 dict。

    box.join / pachinko.join / lucky join 命中即中奖，没有轮次生命周期。
    """
    identify = (identify or '').strip() or 'anonymous'
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        guest = _pool_join(c, category, identify, nickname, avatar)
        gid = guest_id or guest['guestId']
        cur = c.execute(
            "INSERT INTO winning_record(roundId,category,identify,guestId,nickname,"
            "avatar,prizeId,prizeName,prizeType,prizeImage,tradeNo,status,amount,"
            "content,createTime) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (0, category, identify, gid, guest['nickname'], guest['avatar'],
             0, prize_name or '', 'other', '', _unique_trade_no(c, 'T'),
             '0', 0, content or '', _now()))
        c.commit()
        rec = c.execute("SELECT * FROM winning_record WHERE id=?",
                        (cur.lastrowid,)).fetchone()
        return _record_to_dict(rec)


def void_winner(category, trade_no, reason, actor='host'):
    """Void one unredeemed result, restore one stock unit, and reopen its round."""
    trade_no = str(trade_no or '').strip()
    reason = str(reason or '').strip()[:200]
    if not trade_no or not reason:
        return None
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute(
            "SELECT * FROM winning_record WHERE category=? AND tradeNo=?",
            (category, trade_no)).fetchone()
        if not row or row['isVoided'] or row['status'] != '0':
            return None
        if any(grant.get('tradeNo') == trade_no for grant in grants_list()):
            return None
        restored = c.execute(
            "UPDATE winning_prize SET lastNum=lastNum+1"
            " WHERE id=? AND lastNum<num", (row['prizeId'],)).rowcount
        if restored != 1:
            return None
        now = _now()
        c.execute(
            "UPDATE winning_record SET isVoided=1,voidedAt=?,voidReason=? WHERE id=?",
            (now, reason, row['id']))
        c.execute(
            "UPDATE winning_round SET status='i',startTime=?,isPaused='0',display='1'"
            " WHERE id=?", (now, row['roundId']))
        _log_action(c, category, row['roundId'], 'void_redraw', actor,
                    {'tradeNo': trade_no, 'reason': reason})
        c.commit()
        updated = c.execute(
            "SELECT * FROM winning_record WHERE id=?", (row['id'],)).fetchone()
        return _record_to_dict(updated)


def records_for_identity(category, identify):
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM winning_record WHERE category=? AND identify=?"
            " AND isVoided=0 ORDER BY id DESC",
            (category, identify)).fetchall()
        return [_record_to_dict(r) for r in rows]


def records_page(filters=None, no=1, size=10):
    f = filters or {}
    where, args = [], []
    if f.get('hudongCode'):
        where.append('category=?')
        args.append(f['hudongCode'])
    if f.get('hudongId'):
        where.append('roundId=?')
        args.append(int(f['hudongId']))
    if f.get('tradeNo'):
        where.append('tradeNo=?')
        args.append(f['tradeNo'])
    if f.get('identify'):
        where.append('identify=?')
        args.append(f['identify'])
    if f.get('status'):
        where.append('status=?')
        args.append(f['status'])
    if f.get('prizeType'):
        where.append('prizeType=?')
        args.append(f['prizeType'])
    if str(f.get('includeVoided') or '') != '1':
        where.append('isVoided=0')
    sql = 'SELECT * FROM winning_record' + (' WHERE ' + ' AND '.join(where) if where else '')
    with _lock, _conn() as c:
        total = c.execute('SELECT COUNT(*) FROM ' + sql.split(' FROM ', 1)[1], args).fetchone()[0]
        try:
            no = max(1, int(no))
            size = max(1, int(size))
        except Exception:
            no, size = 1, 10
        rows = c.execute(sql + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                         args + [size, (no - 1) * size]).fetchall()
        return {'pageable': True, 'no': no, 'size': size,
                'totalPages': (total + size - 1) // size,
                'totalElements': total,
                'dataList': [_record_to_dict(r) for r in rows]}


def stats():
    with _lock, _conn() as c:
        row = c.execute("SELECT COUNT(*) AS n, COALESCE(SUM(amount),0) AS s"
                        " FROM winning_record WHERE isVoided=0").fetchone()
        return {'winningCount': row['n'], 'totalAmount': round(float(row['s']), 2)}


# ---------------------------------------------------------------- 发放流水

def grants_list(filters=None):
    f = filters or {}
    rows = _read_data_file(_GRANTS_FILE, [])
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    if f.get('tradeNo'):
        rows = [r for r in rows if r.get('tradeNo') == f['tradeNo']]
    if f.get('status'):
        rows = [r for r in rows if r.get('status') == f['status']]
    if f.get('category'):
        rows = [r for r in rows if r.get('category') == f['category']]
    return rows


def issue_grant(trade_no, channel='verify'):
    """核销/发放：把中奖记录置已核销，并追加一条发放流水（幂等）。

    线上「核销」= 后台或核销员扫码；本地没有真实支付通道，money 类
    奖品流水落 pending（代表已核销、待打款），实物类直接 sent。
    settle_grant() 负责 pending -> sent/failed 的状态机。
    """
    trade_no = str(trade_no or '').strip()
    if not trade_no:
        return None
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        rows = grants_list()
        for g in rows:
            if g.get('tradeNo') == trade_no:
                return g
        rec = c.execute("SELECT * FROM winning_record WHERE tradeNo=? AND isVoided=0",
                        (trade_no,)).fetchone()
        if not rec:
            return None
        now = _now()
        c.execute("UPDATE winning_record SET status='1', verifyTime=? WHERE id=?",
                  (now, rec['id']))
        money = (str(rec['prizeType'] or '').lower() in _MONEY_TYPES
                 or float(rec['amount'] or 0) > 0)
        grant_id = max([int(r.get('id') or 0) for r in rows] + [0]) + 1
        grant = {
            'id': grant_id, 'tradeNo': trade_no, 'recordId': rec['id'],
            'category': rec['category'], 'identify': rec['identify'],
            'guestId': rec['guestId'], 'nickname': rec['nickname'],
            'prizeName': rec['prizeName'], 'prizeType': rec['prizeType'],
            'amount': rec['amount'], 'channel': channel,
            'status': 'pending' if money else 'sent',
            'createTime': now, 'settleTime': '' if money else now,
        }
        rows.append(grant)
        _write_data_file(_GRANTS_FILE, rows)
        c.commit()
        return grant


def settle_grant(trade_no, status):
    """发放流水状态机：pending -> sent（已打款）/ failed（打款失败）。"""
    status = str(status or '').strip()
    if status not in ('sent', 'failed', 'pending'):
        return None
    trade_no = str(trade_no or '').strip()
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        rows = grants_list()
        for g in rows:
            if g.get('tradeNo') == trade_no:
                if g.get('status') == status:
                    return g
                if g.get('status') != 'pending' or status == 'pending':
                    return None
                g['status'] = status
                g['settleTime'] = '' if status == 'pending' else _now()
                _write_data_file(_GRANTS_FILE, rows)
                c.commit()
                return g
    return None


def attach_grant_logistics(trade_no, logistics):
    """发货录入：给发放流水附加物流单（实物奖品），重复发货覆盖。"""
    trade_no = str(trade_no or '').strip()
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        rows = grants_list()
        for g in rows:
            if g.get('tradeNo') == trade_no:
                g['logistics'] = dict(logistics or {})
                g['shipTime'] = _now()
                _write_data_file(_GRANTS_FILE, rows)
                c.commit()
                return g
    return None


def verify_record(trade_no):
    """核销页查询：按订单号取中奖记录；不存在返回 None。"""
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM winning_record WHERE tradeNo=? AND isVoided=0",
                        (str(trade_no or '').strip(),)).fetchone()
        return _record_to_dict(row) if row else None


def mark_got(trade_no):
    """后台「已领取/核销」：置已核销并写发放流水（幂等）。"""
    return bool(issue_grant(trade_no, 'admin'))


def set_whitelist(trade_no, white):
    """后台「重复中奖白名单」开关。"""
    with _lock, _conn() as c:
        n = c.execute("UPDATE winning_record SET whiteList=? WHERE tradeNo=?",
                      ('1' if white else '0', trade_no)).rowcount
        c.commit()
        return n > 0


def reset_records(category=None):
    """清空中奖记录；带 category 时只清该玩法（后台记录页「清空」）。"""
    with _lock, _conn() as c:
        if category:
            c.execute("DELETE FROM winning_record WHERE category=?", (category,))
        else:
            c.execute("DELETE FROM winning_record")
        c.commit()


def delete_records(ids, category=None):
    """按记录 id 批量删除（后台记录页勾选删除）。"""
    clean = []
    for i in ids or []:
        try:
            clean.append(int(i))
        except Exception:
            pass
    if not clean:
        return 0
    with _lock, _conn() as c:
        marks = ','.join('?' * len(clean))
        sql = 'DELETE FROM winning_record WHERE id IN (%s)' % marks
        args = list(clean)
        if category:
            sql += ' AND category=?'
            args.append(category)
        n = c.execute(sql, args).rowcount
        c.commit()
        return n


# ---------------------------------------------------------------- 开奖核心

_MSG = {
    '102': '不要着急，还没有开始',
    '103': '啊哦，已经结束了哦',
    '104': '手速太慢，就差一点',
    '105': '哦豁，已达最大中奖次数',
    # 106 = 数据不存在（线上抓包 weixin__winning__scan__join.json 原文
    # `{"status":"106","message":"数据不存在"}`）。客户端 resultMap 把
    # 101/106 显示成同一句文案，前端看起来一样，但服务端语义必须分开：
    # 101 = 概率没中；106 = 轮次连奖品都没配（见 draw 的判定）。
    '106': '数据不存在',
    '101': '啊哦，差一点就中奖啦',
    '200': '似乎出了点问题',
}


def _result(status, data=None):
    return {'status': status, 'message': _MSG.get(status, ''), 'data': data}


def draw(category, identify, nickname='', avatar=''):
    """嘉宾点击「抽奖」→ 判定 → 落库 → 返回 join.result 的 result 体。

    判定顺序（与线上业务一致）：
      未开始 102 / 已结束 103 / 超次数 105 / 无奖品配置 106 /
      概率未中 101 / 库存抽完 104 / 中奖 100
    """
    identify = (identify or '').strip() or 'anonymous'
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        rrow = _round_row(c, category, None)
        if not rrow:
            return _result('200')
        if rrow['isPaused'] == '1':
            return _result('102')
        if rrow['status'] == 'w':
            return _result('102')
        if rrow['status'] == 'o':
            return _result('103')
        guest = _pool_join(c, category, identify, nickname, avatar)
        max_draw = int(rrow['maxDrawCount'] or 0)
        if max_draw > 0:
            won = c.execute("SELECT COUNT(*) FROM winning_record"
                            " WHERE roundId=? AND identify=? AND isVoided=0",
                            (rrow['id'], identify)).fetchone()[0]
            if won >= max_draw:
                return _result('105')
        # repeatDraw：0=同玩法后续轮次不重复，1=活动内任何玩法不重复，
        # 2=各轮独立（默认）。
        repeat_draw = str(rrow['repeatDraw'] or '2')
        if repeat_draw in ('0', '1'):
            if repeat_draw == '1':
                won_before = c.execute(
                    "SELECT COUNT(*) FROM winning_record WHERE identify=? AND isVoided=0",
                    (identify,)).fetchone()[0]
            else:
                won_before = c.execute(
                    "SELECT COUNT(*) FROM winning_record"
                    " WHERE category=? AND identify=? AND isVoided=0",
                    (category, identify)).fetchone()[0]
            if won_before:
                return _result('105')
        # 轮次一个奖品都没配 -> 106（数据不存在）。必须放在概率判定**之前**：
        # 没配奖品的轮次无论概率命中与否都不该回 101「差一点」。
        if not c.execute("SELECT COUNT(*) FROM winning_prize WHERE roundId=?",
                         (rrow['id'],)).fetchone()[0]:
            return _result('106')
        # 后台中奖几率输入框 min=1（1/odds）；脏数据 0 按表默认值 5 处理
        odds = int(rrow['odds'] or 5)
        if odds > 1 and secrets.randbelow(odds) != 0:
            return _result('101')
        # 有奖品配置但全部抽完 -> 104
        prize = c.execute("SELECT * FROM winning_prize WHERE roundId=? AND lastNum>0"
                          " ORDER BY sort,id LIMIT 1", (rrow['id'],)).fetchone()
        if not prize:
            return _result('104')
        trade_no = _unique_trade_no(c, 'T')
        now = _now()
        # guest 是 pool_join 返回的读出口对象（avatar 已 resolve，可能是池 URL）；
        # 落库只存真实来源（guest 表原值），兑底留在读层不污染数据。
        avatar_raw = _guest_avatar(c, guest['guestId'])
        cur = c.execute(
            "INSERT INTO winning_record(roundId,category,identify,guestId,nickname,avatar,"
            "prizeId,prizeName,prizeType,prizeImage,tradeNo,status,amount,createTime)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rrow['id'], category, identify, guest['guestId'], guest['nickname'],
             avatar_raw, prize['id'], prize['prizeName'], prize['type'],
             prize['image'], trade_no, '0', 0, now))
        c.execute("UPDATE winning_prize SET lastNum=lastNum-1 "
                  "WHERE id=? AND lastNum>0", (prize['id'],))
        if c.execute('SELECT changes()').fetchone()[0] != 1:
            c.rollback()
            return _result('104')
        c.commit()
        rec = c.execute("SELECT * FROM winning_record WHERE id=?", (cur.lastrowid,)).fetchone()
        data = _record_to_dict(rec)
        return _result('100', data)


def ticket(category, identify=''):
    """prepare.join 的待开奖票据（O... = 模板号，不可核销）。"""
    r = current_round(category)
    if not r:
        return None
    prizes = r.get('winningPrizeList') or []
    prize = prizes[0] if prizes else {}
    try:
        gid = identity_guest(category, identify)['guestId'] if identify else 0
    except Exception:
        gid = 0
    return {
        'id': int(time.time() * 1000) % 100000000,
        'type': prize.get('type', 'other'),
        'tradeNo': prize.get('tradeNo') or _trade_no('O'),
        'prizeName': prize.get('prizeName', ''),
        'image': prize.get('image', ''),
        'guestId': gid,
        'status': '0',
        'milliseconds': 3000,
    }


# ---------------------------------------------------------------- 开奖候选集

def _roster_rows(kind):
    """名单池：后台名单管理（`/m/activity/listdraw/<kind>s`）落盘的名单。

    文件由 extra_routes 的名单 CRUD 维护，键 text/seat/photo 分别对应
    文本名单/排座名单/相册名单；行形状见 data/lottery_listdraw_rosters.json。
    """
    data = _read_data_file('lottery_listdraw_rosters.json', {})
    rows = data.get(kind) if isinstance(data, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict)]


def _settle_candidates(c, category, already):
    """开奖候选集：先接该玩法的**数据源**；主源非空时**严格只从主源取人**。

    原实现只读 winning_guest 池：嘉宾没点过 join.enter 时池是空的，
    后台名单、签到名单、奖券、弹幕全都不进池 -> 大屏点结束「抽不到人」。
    另一个方向同样不等价：名单行之后**无条件并入**池与签到表，会让名单外
    的签到用户也能中「名单抽奖」—— 与线上实测不符（2026-12-05 抓包：
    listdraw/seatdraw 的 record.rosterId 全部落在 status(i).rosterIdList /
    roster.list 名单行内，见 scripts/verify_live_lottery.py L1-11/L1-13）。
    现语义：
      listdraw=文本名单  seatdraw=排座名单  photodraw=相册名单
      ticketdraw=已领取奖券  danmaku=弹幕发送者
      —— 主源非空 → 严格只用主源；主源为空 → 兜底参与池 + 签到表
      （空主源仍兜底，是为了后台没配名单时大屏不至于永远抽 0 人）。
      其余玩法 = 参与池 -> 签到名单。
    ★ ticketdraw/danmaku 的严格化属【推断】：沿用同一语义，但线上取池
      尚未抓包（与 listdraw/seatdraw 的【实测】分级不同）。
    返回 [{identify,nickname,avatar,guestId,rosterId}]，guestId 一律落 guest 表 id 空间；
    rosterId = 名单行 id（仅名单类玩法），开奖时写进中奖记录供大屏反查名单对象。
    """
    cands, seen = [], set()
    strict = False

    def _add(identify, nickname='', avatar='', guest_id=0, roster_id=0,
             detail=None):
        ident = str(identify or '').strip()
        if not ident or ident in seen or ident in already:
            return
        seen.add(ident)
        gid = int(guest_id or 0) or _guest_id_for(c, ident, nickname, avatar)
        cands.append({'identify': ident, 'nickname': nickname or ident,
                      'avatar': avatar or '', 'guestId': gid,
                      'rosterId': int(roster_id or 0), 'detail': detail})

    if category in ('listdraw', 'seatdraw', 'photodraw'):
        kind = {'listdraw': 'text', 'seatdraw': 'seat', 'photodraw': 'photo'}[category]
        rows = _roster_rows(kind)
        strict = bool(rows)          # 判「严格」看主源原始行数，不看 already 过滤后的长度
        for r in rows:
            _add(r.get('mobile') or ('roster%s' % r.get('id')),
                 r.get('name') or '', '', r.get('guestId') or 0,
                 r.get('id') or 0)
    elif category == 'ticketdraw':
        claimed = [t for t in tickets_all() if t.get('guestId')]
        strict = bool(claimed)
        for t in claimed:
            _add(t.get('identify') or ('ticket%s' % t.get('id')),
                 t.get('nickname') or '', '', t.get('guestId') or 0,
                 detail=t)
    elif category == 'danmaku':
        try:
            import barrage_state
            msgs = barrage_state.list_messages()
        except Exception:
            msgs = []
        strict = bool(msgs)
        for m in msgs:
            g = m.get('guest') or {}
            body = m.get('content')
            body = body.get('body') if isinstance(body, dict) else body
            _add(g.get('mobile') or ('guest%s'
                                     % (g.get('id') or m.get('guestId') or '')),
                 g.get('nickname') or g.get('name') or '',
                 g.get('headimgurl') or '', g.get('id') or m.get('guestId') or 0,
                 detail={'id': m.get('id'), 'target': str(body or '')})
    if strict:
        return cands
    # ★ 跑马灯（lamp）与大屏头像/纹理同源：池非空时严格只用池。
    #   大屏 snake 纹理和记录弹窗头像都从 guest store（state.guest_list
    #   按 id 窗口下发）按 guestId 反查；签到表兑底会把窗外历史签到者
    #   抽进来 -> 弹窗卡片空白头像（2026-12-10 lamp 实测 5 张空 3 张）。
    #   池 = 后台配好的参与名单（默认 100 人），全员在窗口内。
    if category == 'lamp':
        pool = c.execute("SELECT * FROM winning_guest WHERE category=? ORDER BY id",
                         (category,)).fetchall()
        if pool:
            for g in pool:
                _add(g['identify'], g['nickname'], g['avatar'], g['guestId'])
            return cands
    for g in c.execute("SELECT * FROM winning_guest WHERE category=? ORDER BY id",
                       (category,)):
        _add(g['identify'], g['nickname'], g['avatar'], g['guestId'])
    try:
        for g in c.execute("SELECT id,nickname,name,avatar,mobile FROM guest"
                           " WHERE activityId=? ORDER BY id", (ACTIVITY_ID,)):
            _add(g['mobile'] or ('guest%s' % g['id']),
                 g['nickname'] or g['name'] or '', g['avatar'] or '', g['id'])
    except Exception:
        pass
    return cands


# ---------------------------------------------------------------- 奖券池（ticketdraw）

def tickets_all():
    rows = _read_data_file(_TICKETS_FILE, [])
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def tickets_for(identify):
    """嘉宾「我的奖券」：GET lottery/ticketdraw/ticket 的返回（数组）。"""
    ident = str(identify or '').strip()
    if not ident:
        return []
    return [t for t in tickets_all() if t.get('identify') == ident]


def ticket_claim(identify, nickname=''):
    """嘉宾点「领取奖券」：已有券直接回；否则从券池分配一张空券。

    券池为空时先补建 300 张（id 4400+i、号码 BH+4 位，与大屏预览 mock
    同构）——后台没建券池时功能也可用，这是本地自带的最小可用券池。
    分配时把持券人写成 guest 表 id（大屏 ticket list 用 guestId 判定已领）。
    无可用空券返回 []。
    """
    ident = str(identify or '').strip()
    if not ident:
        return []
    with _lock:
        rows = tickets_all()
        mine = [t for t in rows if t.get('identify') == ident]
        if mine:
            return mine
        if not rows:
            rows = [{'id': 4400 + i, 'number': 'BH%04d' % (i + 1),
                     'guestId': 0, 'identify': '', 'nickname': '',
                     'status': '0', 'createTime': ''} for i in range(300)]
        for t in rows:
            if t.get('identify') or t.get('guestId'):
                continue
            try:
                with _conn() as c:
                    gid = _guest_id_for(c, ident, nickname)
                    c.commit()
            except Exception:
                gid = 0
            t.update({'guestId': gid, 'identify': ident,
                      'nickname': nickname or '', 'claimTime': _now()})
            _write_data_file(_TICKETS_FILE, rows)
            return [t]
        _write_data_file(_TICKETS_FILE, rows)
        return []


def _mark_ticket_used(identify='', guest_id=0, nickname=''):
    """ticketdraw 开奖：把中奖人的券标记已使用（status='1' + winTime），返回该券。

    中奖人手里没券（券池无人领取时兜底抽的签到嘉宾）→ 从券池给他分一张空券
    再置已用：大屏 drawOver 按 `JSON.parse(record.content).id` 在票池里定位
    中奖券，记录必须对应一张真实存在的券（2026-12-10 GAMES-E2E 实测）。
    """
    with _lock:
        rows = tickets_all()
        if not rows:
            rows = [{'id': 4400 + i, 'number': 'BH%04d' % (i + 1),
                     'guestId': 0, 'identify': '', 'nickname': '',
                     'status': '0', 'createTime': ''} for i in range(300)]
        hit = None
        for t in rows:
            if (identify and t.get('identify') == identify) or \
                    (guest_id and int(t.get('guestId') or 0) == int(guest_id)):
                hit = t
                break
        if hit is None:
            hit = next((t for t in rows if not t.get('identify')
                        and not t.get('guestId')), None)
            if hit is not None:
                hit.update({'guestId': int(guest_id or 0), 'identify': identify,
                            'nickname': nickname or '', 'claimTime': _now()})
        if hit is not None:
            hit['status'] = '1'
            hit['winTime'] = _now()
        _write_data_file(_TICKETS_FILE, rows)
        return hit


def settle_lottery(category, rid=None, num=None, actor='host', hold=False,
                   prize_id=None):
    """幸运抽奖族开奖：从参与池随机抽出 num 名，写中奖记录并扣奖品余量。

    与 draw() 的区别：draw 是嘉宾「点一下抽一次」（winning 族红包雨）；
    lottery 族（名单/经典/排座…）是大屏点「结束」时服务端一次性开奖。
    num 取轮次 payload.num；没配则抽完奖品库存（无奖品时抽全部参与者）。
    返回新增的中奖记录数组（可能为空：池里没人）。

    ★ hold=True = 「开局预抽」：写记录/扣库存但**不**把轮次置 o（保持 i）。
      跑马灯（lamp）大屏的 SnakeTemplate.start(winnersList) 在开始动画时就
      需要本轮中奖者做蛇阵高亮（setWinnerList 按 defaultWay 索引写材质，
      数量超出 defaultWay 长度必炸 `reading 'material'`——实测 100 个候选
      直接崩，startFn 中断导致 mainSnake={}，结束时 `destroy is not a function`）。
      原站同一语义：页面 drawInit 恢复进行中轮次时读 `preGuestIdList`。

    ★ prize_id = 「逐奖品开抽」（号签抽奖 lotdraw）：只抽这一个奖品，
      人数 = 该奖品余量；须配 hold=True（轮次保持 i，直到所有奖品抽完
      大屏自己发 status=o）。已中过本轮的人不再参与。
    """
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = _round_row(c, category, rid)
        if not row:
            return []
        if row['status'] != 'i':
            if row['status'] == 'o':
                existing = c.execute(
                    "SELECT * FROM winning_record WHERE roundId=? AND isVoided=0 ORDER BY id",
                    (row['id'],)).fetchall()
                return [_record_to_dict(rec) for rec in existing]
            return []
        active = c.execute(
            "SELECT * FROM winning_record WHERE roundId=? AND isVoided=0 ORDER BY id",
            (row['id'],)).fetchall()
        voided_count = c.execute(
            "SELECT COUNT(*) FROM winning_record WHERE roundId=? AND isVoided=1",
            (row['id'],)).fetchone()[0]
        if active and not voided_count and prize_id is None:
            if hold:
                # 开局预抽幂等：已有名单原样返回，轮次保持 i
                c.commit()
                return [_record_to_dict(rec) for rec in active]
            c.execute("UPDATE winning_round SET status='o' WHERE id=? AND status='i'",
                      (row['id'],))
            _log_action(c, category, row['id'], 'stop', actor,
                        {'winnerCount': len(active), 'idempotent': True})
            c.commit()
            return [_record_to_dict(rec) for rec in active]
        payload = _json_or({}, row['payload']) if 'payload' in row.keys() else {}
        if not isinstance(payload, dict):
            payload = {}
        if num is None:
            try:
                raw = payload.get('num')
                num = int(raw) if raw not in (None, '') else None
            except Exception:
                num = None
        if prize_id is not None:
            prizes = c.execute("SELECT * FROM winning_prize WHERE roundId=? AND id=?",
                               (row['id'], prize_id)).fetchall()
            if not prizes:
                c.commit()
                return []
        else:
            prizes = c.execute("SELECT * FROM winning_prize WHERE roundId=?"
                               " ORDER BY sort,id", (row['id'],)).fetchall()
        if not prizes:
            c.execute("UPDATE winning_round SET status='o' WHERE id=? AND status='i'",
                      (row['id'],))
            _log_action(c, category, row['id'], 'stop', actor,
                        {'winnerCount': 0, 'reason': 'no prizes'})
            c.commit()
            return []
        remaining = {p['id']: max(0, int(p['lastNum'] or 0)) for p in prizes}
        by_id = {p['id']: p for p in prizes}
        pid_order = [p['id'] for p in prizes]
        already = {r['identify'] for r in active}
        already |= {r['identify'] for r in c.execute(
            "SELECT identify FROM winning_record WHERE roundId=? AND isVoided=1",
            (row['id'],))}
        repeat_draw = str(row['repeatDraw'] or '2')
        if repeat_draw == '1':
            already |= {r['identify'] for r in c.execute(
                "SELECT identify FROM winning_record WHERE isVoided=0")}
        elif repeat_draw == '0':
            already |= {r['identify'] for r in c.execute(
                "SELECT identify FROM winning_record WHERE category=? AND isVoided=0",
                (category,))}
        guests = _settle_candidates(c, category, already)
        stock = sum(remaining.values())
        active_count = len(active)
        target = num
        if not target or target <= 0:
            target = stock + active_count
        # 有奖品配置时不能超发：抽人数封顶到库存
        if prizes:
            target = min(target, stock + active_count)
        draw_count = max(0, target - active_count)
        if prize_id is not None:
            draw_count = stock
        # 线上 content 逐字节实抓两态（2026-12-05，repr 核对过字符码）：
        #   有副名 listdraw  → "一等奖 最强"（名 + 空格 + 副名）
        #   无副名 seatdraw  → "VAL-LIVE排座"（只有名）
        # ★ 不要被 JSON 输出的 `": "` 分隔符骗成前导空格 —— 那是格式不是值。
        # 副名住在 payload（_ROUND_FIELDS 不收 subName）。
        content = str(row['name'] or '')
        _sub = str(payload.get('subName') or '')
        if _sub:
            content = content + ' ' + _sub
        secrets.SystemRandom().shuffle(guests)
        out = []
        pi = 0
        for g in guests[:min(draw_count, stock)]:
            prize = None
            while pi < len(pid_order):
                pid = pid_order[pi]
                if remaining.get(pid, 0) > 0:
                    prize = by_id[pid]
                    remaining[pid] -= 1
                    break
                pi += 1
            if prize is None:
                break
            # ★ 两个大屏页会 JSON.parse(record.content)（output/screen/js 实读）：
            #   danmaku drawOver: t.detail=JSON.parse(t.content||"{}")，卡片显示
            #     detail.target（弹幕原文）；ticketdraw drawOver: JSON.parse(content).id
            #     定位中奖券。content 写纯文本「幸运奖」→ 两页结束即抛
            #     `"幸运奖" is not valid JSON`，不弹中奖名单（2026-12-10 GAMES-E2E 实测）。
            #   形状为【推断】（页面消费代码实读，线上抓帧未覆盖这两页）。
            rec_content = content
            if category == 'danmaku':
                rec_content = json.dumps(g.get('detail') or {'target': ''},
                                         ensure_ascii=False)
            elif category == 'ticketdraw':
                # 抽中的券置已使用；大屏 ticket list 据此区分已用/未用
                tk = _mark_ticket_used(g['identify'], g['guestId'], g['nickname'])
                rec_content = json.dumps(tk or {}, ensure_ascii=False)
            cur = c.execute(
                "INSERT INTO winning_record(roundId,category,identify,guestId,nickname,"
                "avatar,prizeId,prizeName,prizeType,prizeImage,tradeNo,status,amount,"
                "rosterId,content,createTime) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row['id'], category, g['identify'], g['guestId'], g['nickname'],
                 g['avatar'], prize['id'],
                 prize['prizeName'] or '',
                 prize['type'] or 'other',
                 prize['image'] or '',
                 _unique_trade_no(c, 'T'), '0', 0,
                 g.get('rosterId') or 0, rec_content, _now()))
            rec = c.execute("SELECT * FROM winning_record WHERE id=?",
                            (cur.lastrowid,)).fetchone()
            out.append(_record_to_dict(rec))
        # 奖品余量落库（remaining 是内存计数，不写回 lastNum 等于库存永不扣减）
        for pid, left in remaining.items():
            c.execute("UPDATE winning_prize SET lastNum=? WHERE id=?", (left, pid))
        if not hold:
            c.execute("UPDATE winning_round SET status='o' WHERE id=? AND status='i'",
                      (row['id'],))
            if c.execute('SELECT changes()').fetchone()[0] != 1:
                c.rollback()
                return []
        _log_action(c, category, row['id'], 'start' if hold else 'stop', actor,
                    {'winnerCount': active_count + len(out)})
        c.commit()
        return [_record_to_dict(rec) for rec in c.execute(
            "SELECT * FROM winning_record WHERE roundId=? AND isVoided=0 ORDER BY id",
            (row['id'],)).fetchall()]


# ---------------------------------------------------------------- 趣味游戏计分

def is_game_category(category):
    """趣味游戏族（shoot/answer/tugofwar/…）的 category：有轮次、且不属于
    winning 族与 lottery 族。points/ranking 也有轮次，故一并算入。"""
    if category in CATEGORIES or category in LOTTERY_CATEGORIES:
        return False
    return bool(list_rounds(category))


def _norm_team_id(tid):
    try:
        return int(tid or 0)
    except Exception:
        return 0


def game_report_score(category, round_id, identify, score, level=1, team_id=0,
                      nickname='', avatar=''):
    """嘉宾上报游戏成绩：入参与池 + upsert game_score（绝对分，后报覆盖先报）。"""
    identify = (identify or '').strip() or 'anonymous'
    try:
        score = float(score or 0)
    except Exception:
        score = 0.0
    try:
        level = int(level or 1)
    except Exception:
        level = 1
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        guest = _pool_join(c, category, identify, nickname, avatar)
        c.execute(
            "INSERT INTO game_score(category,roundId,identify,guestId,teamId,score,level,updateTime)"
            " VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(roundId,identify) DO UPDATE SET score=excluded.score,"
            " level=excluded.level, teamId=excluded.teamId, updateTime=excluded.updateTime",
            (category, int(round_id), identify, guest['guestId'],
             _norm_team_id(team_id), score, level, _now()))
        c.commit()
        return guest


def game_scores(round_id):
    """本轮成绩（含 guest 昵称/头像），按分数降序。"""
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT s.*, g.nickname, g.avatar FROM game_score s"
            " LEFT JOIN winning_guest g ON g.category=s.category AND g.identify=s.identify"
            " WHERE s.roundId=? ORDER BY s.score DESC, s.id", (int(round_id),)).fetchall()
        return [dict(r) for r in rows]


def _game_teams(payload):
    teams = [dict(t) for t in (payload.get('gameTeamList') or [])
             if isinstance(t, dict)]
    for t in teams:
        if not t.get('id') and t.get('joinTeamId'):
            t['id'] = _norm_team_id(t['joinTeamId'])
    return teams


def settle_game(category, rid=None, actor='host'):
    """趣味游戏族开奖：按成绩排名取前 rankedTop（团队按 teamRankedTop），
    写中奖记录、扣奖品余量、团队游戏回写 gameTeamList 的 score/rank，置 o。

    与 settle_lottery 的区别：候选集是 game_score 的成绩排名，不是随机抽；
    个人类按 score 降序取 topN，团队类按各队总分降序取 topN（每队一条记录）。
    """
    with _lock, _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = _round_row(c, category, rid)
        if not row:
            return None
        if row['status'] == 'o':
            return _load_round(c, row)
        if row['status'] != 'i':
            return None
        payload = _json_or({}, row['payload']) if 'payload' in row.keys() else {}
        if not isinstance(payload, dict):
            payload = {}
        prizes = c.execute("SELECT * FROM winning_prize WHERE roundId=?"
                           " ORDER BY sort,id", (row['id'],)).fetchall()
        scores = c.execute(
            "SELECT s.*, g.nickname, g.avatar FROM game_score s"
            " LEFT JOIN winning_guest g ON g.category=s.category AND g.identify=s.identify"
            " WHERE s.roundId=? ORDER BY s.score DESC, s.id",
            (row['id'],)).fetchall()
        scores = [dict(s) for s in scores]
        gtype = payload.get('type') or 'personal'
        teams = _game_teams(payload) if gtype == 'team' else []
        winners = []          # 每条：{identify,guestId,nickname,avatar,score,rank}

        if gtype == 'team' and teams:
            by_team = {t['id']: {'team': t, 'score': 0.0, 'members': 0}
                       for t in teams if t.get('id')}
            for s in scores:
                tid = _norm_team_id(s['teamId'])
                if tid in by_team:
                    by_team[tid]['score'] += float(s['score'] or 0)
                    by_team[tid]['members'] += 1
            ranked = sorted(by_team.values(), key=lambda x: -x['score'])
            for i, item in enumerate(ranked, 1):
                item['rank'] = i
                item['team']['score'] = item['score']
                item['team']['rank'] = i
            payload['gameTeamList'] = [item['team'] for item in ranked]
            c.execute("UPDATE winning_round SET payload=? WHERE id=?",
                      (json.dumps(payload, ensure_ascii=False), row['id']))
            n = _norm_team_id(payload.get('teamRankedTop')) or \
                _norm_team_id(payload.get('rankedTop')) or len(ranked)
            for item in ranked[:max(1, n)]:
                t = item['team']
                winners.append({
                    'identify': 'team:%s' % t.get('id'),
                    'guestId': t.get('id'),
                    'nickname': t.get('name') or ('队伍%s' % t.get('id')),
                    'avatar': t.get('logo') or '',
                    'score': item['score'], 'rank': item['rank']})
        else:
            n = _norm_team_id(payload.get('rankedTop')) or len(scores)
            for i, s in enumerate(scores[:max(1, n)], 1):
                winners.append({
                    'identify': s['identify'],
                    'guestId': s['guestId'],
                    'nickname': s['nickname'] or ('嘉宾%s' % str(s['identify'] or '')[-4:]),
                    'avatar': s['avatar'] or '',
                    'score': float(s['score'] or 0), 'rank': i})

        out = []
        pi = 0
        for w in winners:
            prize = None
            while pi < len(prizes):
                if (prizes[pi]['lastNum'] or 0) > 0:
                    prize = prizes[pi]
                    prizes[pi] = dict(prizes[pi])
                    prizes[pi]['lastNum'] -= 1
                    break
                pi += 1
            if prize is None:
                break
            content = '%s,%s' % (w['score'], w['rank'])
            cur = c.execute(
                "INSERT INTO winning_record(roundId,category,identify,guestId,nickname,"
                "avatar,prizeId,prizeName,prizeType,prizeImage,tradeNo,status,amount,"
                "content,createTime) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row['id'], category, w['identify'], w['guestId'], w['nickname'],
                 w['avatar'], prize['id'], prize['prizeName'] or '',
                 prize['type'] or 'other', prize['image'] or '',
                 _unique_trade_no(c, 'T'), '0', w['score'], content, _now()))
            out.append(cur.lastrowid)
        for p in prizes:
            c.execute("UPDATE winning_prize SET lastNum=? WHERE id=?",
                      (p['lastNum'], p['id']))
        c.execute("UPDATE winning_round SET status='o' WHERE id=? AND status='i'",
                  (row['id'],))
        _log_action(c, category, row['id'], 'stop', actor,
                    {'winnerCount': len(out)})
        c.commit()
        row2 = c.execute("SELECT * FROM winning_round WHERE id=?",
                         (row['id'],)).fetchone()
        return _load_round(c, row2)


_PATTERN_IMAGES = None


def _pattern_image(code):
    """图案总表里该玩法首个图案的 image（无则空串）。"""
    global _PATTERN_IMAGES
    if _PATTERN_IMAGES is None:
        _PATTERN_IMAGES = {}
        p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'data', 'decrypted', 'm__hudong__patterns.json')
        try:
            with open(p, encoding='utf-8') as _f:
                for row in (json.load(_f).get('data') or []):
                    hc = row.get('hudongCode')
                    if hc and row.get('image') and hc not in _PATTERN_IMAGES:
                        _PATTERN_IMAGES[hc] = row['image']
        except Exception:
            pass
    return _localize_url(_PATTERN_IMAGES.get(code or '', ''))


def round_view(r):
    """下行给大屏/嘉宾的轮次快照：补 remainder（已进行的毫秒数，未开始为 -1）。"""
    if not r:
        return {}
    view = dict(r)
    # 趣味游戏团队：客户端 teamChoose 读 t.id、大屏团队排名读 t.id，而种子/
    # 后台存的 gameTeamList 用 joinTeamId —— 补 id，否则选队发 undefined。
    gtl = view.get('gameTeamList')
    if isinstance(gtl, list):
        for t in gtl:
            if isinstance(t, dict) and not t.get('id') and t.get('joinTeamId'):
                t['id'] = t['joinTeamId']
                t['joinTeamId'] = t['id']
    if not view.get('image'):
        # ★ 大屏照片抽奖 `initPrizeCube`：`n.src = this.hudong.image`，
        #   而这里下发的轮次行就是页面的 `this.hudong`。缺 image 会渲染出
        #   `<img src="undefined">` 破图（route_render 实测）。
        #   线上轮次行自带该字段（页面同码可渲染），本地种子轮次没存，
        #   从图案总表该玩法首行补回。
        _img = _pattern_image(r.get('hudongCode') or r.get('category'))
        if _img:
            view['image'] = _img
    if view.get('image'):
        # WS 下行不过 HTTP 的 _reply 本地化层；轮次行若带原站 CDN 图，
        # 大屏 <img> 会直连外站（prefetch --sweep 判据）。
        view['image'] = _localize_url(view['image'])
    rem = -1
    if r.get('status') == 'i' and r.get('startTime'):
        try:
            t0 = time.mktime(time.strptime(r['startTime'], '%Y-%m-%d %H:%M:%S'))
            rem = max(0, int((time.time() - t0) * 1000))
        except Exception:
            rem = 0
    view['remainder'] = rem
    return view


def pre_guest_ids(rid):
    """开局预抽名单（lamp 恢复路径）：本轮未作废中奖记录的 guestId。

    页面 drawInit 对进行中轮次读 `t.preGuestIdList` 重建蛇阵动画。
    ★ 只给大屏（ws_extra.lottery_view）：round_view 还会经 /weixin 接口
      和 ws_winning 的 turn 消息发给手机端，放进去等于开奖前泄露中奖名单。
    """
    try:
        return [rec.get('guestId') for rec in records_for_round(rid)
                if rec.get('guestId')]
    except Exception:
        return []
