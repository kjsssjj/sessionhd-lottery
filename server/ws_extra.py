"""ws_extra.py — 本地大屏 WS 的抽奖（winning 族）扩展。

为什么单独一个模块
-------------------
`server/ws.py` 由 `sxhd.recreate` 自动生成（首行「请勿手改」），它的
`_handle()` 只实现了 `signin.*` / `setting.*` / `barrage.*`。抽奖族放这里，
由 ws.py 里一行「委托」钩子调用 —— 重新生成 ws.py 后只要那钩子还在就不丢。

★ 路由规则（从大屏构建产物里挖出来的，这是最容易踩的坑）
--------------------------------------------------------
大屏 index.js 的消息分发：

    var u = router.split("."), c = u.shift(), h = u.join(".");
    if ("frame" === c) { this.eventHandler[h] && this.eventHandler[h](r) }
    else               { this.messageHandler[c].handle(h, r, this.setup) }

    messageHandler = { guest, listdraw, seatdraw, photodraw, wish, message, copyright }

所以前缀 **必须是**上面 7 个分类之一或 frame，否则 `undefined.handle` 崩。

★ 抽奖页（winning 族）的页面约定（screen chunk-332ce0cf / 33f2f709 实读）
    · 进页发 frame.<cat>.list       -> 回**数组**（currentTurn 挑 display==='1'）
    · 轮到某轮次发 frame.<cat>.display -> 回**轮次对象本身**（toggleDisplay -> get）
    · 开始/结束发 frame.<cat>.status（data 是轮次对象，status 改成 i/o）
      -> 服务端广播 frame.<cat>.status，data 也必须是**轮次对象本身**
         （toggleStatus 直接读 data.status；不能再包一层 {cat:...}）
      ★ 以上「裸对象」**只对 winning 族成立**。lottery 族（listdraw/…）的
        toggleStatus 读的是信封 data[dataKey.hudong]，形状相反 —— 见下方
        「lottery 族信封」区块（2026-12-05 VAL-2 真浏览器实测定案）。
    · 重进进行中轮次发 frame.<cat>.record {hudongId} -> 回**中奖记录数组**
    · 中奖时服务端推 frame.<cat>.join（单条记录），大屏累加 winnerList；
      结束时推 frame.<cat>.record（数组）+ status(o)，大屏弹结果层。

★ 状态真值在 lottery_state（SQLite），本模块只管「大屏连接 + 广播」。
"""
import json
import os
import threading
import time as _time

from sxhd import crypto
import lottery_state as ls
try:
    from sxhd.media import localize_url as _localize_url
except Exception:                                   # pragma: no cover
    def _localize_url(u):
        return u

_SCREENS = set()      # 由 ws.py 注入（同一 set 对象，不能 copy）
_GUEST_PUSH = []      # 由 ws_winning 注册：把下行消息推给该分类的嘉宾连接
_GUEST_RECORD_PUSH = []   # 由 ws_winning 注册：按 identify 下发各自的中奖记录
_GAME_RESULT_PUSH = []    # 由 ws_game 注册：游戏族开奖后按人下发 game.detail
_ROUND_END_LOCK = threading.Lock()


# ---------------------------------------------------------------- 互动项配置
#
# ★ 为什么必须做这件事（红包雨大屏主区不渲染的真因）
#   大屏每个互动项组件的 created() 会发 `<hudongCode>.get` 向服务端要配置：
#       created(){ this.$bus.sendFrameMessage(this.hudongCode+".get", {}) }
#       onGet(t){ this.beforeSetProperties(t); this.hudong = t; ... }
#   收不到应答 -> this.hudong 恒为 {status:null,name:'',patternCode:''}
#   -> 主区不渲染；且点击菜单是 `e={...this.hudong};e.status='i';send(...)`，
#      拿空对象发出去的帧等于空动作 -> 「点击静默无反应」。
#   前缀却是 **hudongCode**（sport/rain/...），不是 frame.<cat>，
#   原先的 _handle_inner 直接 `parts[0]!='frame'` 就 unhandled 了。
#
# 数据源：活动配置里的 activityHudongList（100 项，含每项的 hudong 子对象）。
_HUDONGS = {}
_HUDONGS_LOCK = threading.Lock()


def _load_hudongs():
    """从 data/decrypted/m__setup.json 取 activityHudongList，建 code -> 配置。"""
    global _HUDONGS
    with _HUDONGS_LOCK:
        if _HUDONGS:
            return _HUDONGS
        import os
        srv = os.path.dirname(os.path.abspath(__file__))
        root = os.path.dirname(srv)
        for p in (os.path.join(root, 'data', 'decrypted', 'm__setup.json'),):
            try:
                with open(p, encoding='utf-8') as _f:
                    obj = json.loads(_f.read())
            except Exception:
                continue
            data = obj.get('data') if isinstance(obj, dict) and 'data' in obj else obj
            lst = (data or {}).get('activityHudongList') or []
            for it in lst:
                code = it.get('hudongCode')
                if not code:
                    continue
                sub = it.get('hudong') or {}
                cfg = dict(sub)
                # 大屏读这些字段：status / id / patternCode / category
                cfg.setdefault('category', sub.get('categoryCode', ''))
                cfg['categoryCode'] = sub.get('categoryCode', cfg.get('category', ''))
                cfg['hudongCode'] = code
                cfg['name'] = it.get('name') or sub.get('name') or code
                cfg['icon'] = it.get('icon') or sub.get('icon') or ''
                cfg['id'] = it.get('id') or sub.get('id')
                cfg['status'] = 'w'          # 未开跑（winning 族的常态值）
                cfg['showStatus'] = it.get('showStatus')
                cfg['sort'] = it.get('sort')
                _HUDONGS[code] = cfg
    return _HUDONGS


def hudong_config(code):
    """取某个互动项的大屏配置对象（<code>.get 的应答）。"""
    return _load_hudongs().get(code)


# ------------------------------------------------------- 线上真·玩法配置存档
# ★★★ 数据源铁律：`frame.<code>.get` 必须回「该玩法的业务配置」，
#   绝不能回 activityHudongList 的**目录条目**。
#
# 反例（2026-12-01 实测定案）：过去这里回的是目录条目
#   {categoryCode, name:'启动仪式', icon, sort, currentPrice:1280, shelfStatus…}
# 而目录条目里的 `activityId` 是**活动 id（129015）**，被前端当成「玩法实例 id」
# → 启动仪式判成「已配置」→ 走 toggleStatus 的发送分支 → 后续 init 发现
#   effectVideo 为空 → 弹「请先联系客服进行定制」。
# 线上同一帧 `frame.launching.get` 回的是 `{"status":"ok","message":""}`，
# **不带 data** → 前端 launching.activityId 为 null → 弹「请先配置启动仪式」。
#
# 已配置的玩法（线上 logo/box）回的是业务配置：
#   logo: {activityId, id, cardCodeList}
#   box : {activityId, id, patternCode, boxGridList, totalRow/Col, showNum, status…}
#
# 存档来源：从**线上大屏**逐个玩法页录 `Network.webSocketFrameReceived` 后解密落盘
# （scripts/… 见 docs/WS-GET-CONFIG.md）。没有存档 = 该玩法未配置 = 不带 data。
_FRAME_GET = None


def _frame_get_archive():
    global _FRAME_GET
    if _FRAME_GET is None:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         'data', 'decrypted', 'ws_frame_get.json')
        try:
            _FRAME_GET = json.load(open(p, encoding='utf-8')) or {}
        except Exception:
            _FRAME_GET = {}
    return _FRAME_GET


def get_reply(code):
    """`<code>.get` / `frame.<code>.get` 的应答：线上真配置，没有就 None（不带 data）。"""
    arch = _frame_get_archive()
    v = arch.get('frame.%s.get' % code, arch.get('%s.get' % code))
    if v is None:
        return None
    return json.loads(json.dumps(v, ensure_ascii=False))


def _merge_round(cfg, code):
    """把本地轮次运行态叠到真配置上（status/id 以轮次为准）。"""
    try:
        rd = ls.get_round(code, None) or ls.current_round(code)
        if not rd:
            return cfg
        cfg['id'] = rd.get('id') or cfg.get('id')
        cfg['status'] = rd.get('status') or cfg.get('status')
        for k in ('patternCode', 'duration', 'odds'):
            if rd.get(k) is not None:
                cfg[k] = rd[k]
        if rd.get('winningPrizeList'):
            cfg['prizeList'] = rd['winningPrizeList']
    except Exception:
        pass
    return cfg


_SYNTH_GET_DEFAULTS = {
    'lucky': {'patternCode': 'lucky_wheel', 'showRecord': '1', 'mode': 'free',
              'mobileShowType': '1', 'runMode': 'manual', 'luckyPrizeList': []},
    # points（积分赛）：渲染开关是 `emptyHudong = !activityId`，故必须有真值
    # activityId；personalScoreType 决定聚合口径（sum/max/avg）。status 由轮次
    # 覆盖（_merge_round）；status!=='w' 时页面才会拉 frame.points.detail 出榜。
    'points': {'activityId': 1, 'type': 'personal', 'personalScoreType': 'sum',
               'pointsGameList': [], 'remainderTime': 0},
    # ranking（游戏总排名）：组件 created 发 frame.ranking.get，服务端回无 data
    # 时页面 toggleTurn 对 undefined 解 `.category` 抛 TypeError → 整页黑屏
    # （2026-12-11 实测 5/5 复现；points 有 synth 故正常，ranking 漏登记）。
    # 字段口径与 points 同源：activityId 作渲染开关，scoreType 决定聚合口径。
    'ranking': {'activityId': 1, 'type': 'personal', 'scoreType': 'sum',
                'topLimit': 100, 'remainderTime': 0},
}


def _synth_get_config(code):
    """无线上业务配置存档、但大屏组件以 `<code>.id`/activityId 为渲染开关的玩法，
    合成最小可渲染配置（当前 lucky/幸运100% 与 points/积分赛）。

    默认铁律是「`frame.<code>.get` 只回线上真并存档」；但这些活动在采集画像里
    从未出现过 `frame.<code>.get` 应答（采集会话里未配置/未开），DB dump 全空。
    而大屏组件根模板是 `id ? 内容 : <还没有配置>`，不补一个真值 id 整页恒为空态
    （lucky S3 红，实测）。这里只用**真实目录条目**（activityHudongList 的 hudong
    子对象）+ 稳定 id 作骨架，再补组件自身默认字段，不伪造任何业务数据。
    其余玩法无存档仍回 None，与线上逐字一致。"""
    if code not in _SYNTH_GET_DEFAULTS:
        return None
    cfg = hudong_payload(code)          # 目录骨架 + 稳定 id + image/status
    if not cfg:
        return None
    for k, v in _SYNTH_GET_DEFAULTS[code].items():
        if k not in cfg:
            cfg[k] = list(v) if isinstance(v, list) else v
    return cfg



# 无轮次互动项（box/lucky/name 等非 lottery_state 类目）的本地状态。
# 大屏点「开始/结束」发 frame.<cat>.status，lottery_state 里没有该类轮次时
# 必须仍回一帧带新状态的配置，否则页面的 hudong.status 不变、按钮永远没反馈。
_LOCAL_STATUS = {}


def _stable_id(code):
    """给无 id 的互动项算一个**稳定正数** id。

    ★ 开盲盒的模板是 `t.box.id ? <子组件> : <empty-hudong-prompt「还没有配置」>`，
      而 activityHudongList 里 box 的 id 是 null —— 不回一个真值 id，
      子组件永远不渲染，随后 `box.record` 应答到了 onRecord 就
      `$refs['box-component']` undefined → TypeError。
      不能用内置 hash()（PYTHONHASHSEED 随机，重启就变）。
    """
    v = 0
    for i, ch in enumerate(code):
        v = (v * 31 + ord(ch) * (i + 1)) % 900000
    return v + 1000


_PATTERN_ROWS = None


def _pattern_rows():
    """图案总表（data/decrypted/m__hudong__patterns.json）只读一次。"""
    global _PATTERN_ROWS
    if _PATTERN_ROWS is None:
        p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'data', 'decrypted', 'm__hudong__patterns.json')
        try:
            _PATTERN_ROWS = json.load(open(p, encoding='utf-8')).get('data') or []
        except Exception:
            _PATTERN_ROWS = []
    return _PATTERN_ROWS


def pattern_image(code):
    """该玩法首个图案行的 image（照片抽奖大屏 `this.hudong.image` 来源）。

    ★ chunk-4fd10174 `initPrizeCube`：`n.src = this.hudong.image`；
      缺该字段就渲染出 `<img src="undefined">` 破图（route_render 实测）。
    """
    for r in _pattern_rows():
        if r.get('hudongCode') == code and r.get('image'):
            # ★ WS 不走 HTTP 的 _reply/localize_media —— 原站 CDN 绝对地址
            #   必须在这里本地化，否则大屏拿到外链直连原站（prefetch
            #   --sweep 实测 screen/avatar 外链 1：图案总表 $.data[76].image）。
            return _localize_url(r['image'])
    return ''


def hudong_payload(code):
    """大屏 `frame.<code>.get` 的应答：配置骨架 + 轮次/本地状态合并。

    ★ 为什么集中在这里：大屏 `sendFrameMessage(x)` 内部拼的是 `"frame."+x`
      （index.js 实读），所以页面写的 `<code>.get` 实际发出的是
      `frame.<code>.get` —— 原 `handle_hudong` 按无前缀匹配永远收不到，
      开盲盒就是因此拿不到配置、`$refs` 为空后 record 应答一到
      `initRecordList` 直接 TypeError。
    """
    cfg = hudong_config(code)
    out = (json.loads(json.dumps(cfg, ensure_ascii=False))
           if cfg is not None else {})
    if not out.get('id'):
        out['id'] = _stable_id(code)
    if not out.get('image'):
        _img = pattern_image(code)
        if _img:
            out['image'] = _img
    elif out.get('image'):
        # cfg（m__setup 存档）自带 image 时同样要本地化
        out['image'] = _localize_url(out['image'])
    rd = None
    try:
        rd = ls.get_round(code, None) or ls.current_round(code)
        if rd:
            out['id'] = rd.get('id') or out.get('id')
            out['status'] = rd.get('status') or out.get('status')
            for k in ('patternCode', 'duration', 'odds'):
                if rd.get(k) is not None:
                    out[k] = rd[k]
            # prizeList：round dict 只有 winningPrizeList 等别名，直接取
            # rd['prizeList'] 永远 None —— frame.<cat>.prize 会恒回 []
            # （开盲盒/结果页奖品为空）。这里从轮次奖品补上。
            if rd.get('winningPrizeList'):
                out['prizeList'] = rd['winningPrizeList']
        elif code in _LOCAL_STATUS:
            out['status'] = _LOCAL_STATUS[code]
    except Exception:
        pass
    if cfg is None and rd is None:
        return {}
    return out


def is_hudong_code(seg):
    return seg in _load_hudongs()


def handle_hudong(ws, router, payload):
    """处理 `<hudongCode>.<act>`。返回 (router, data)；不认得就 ('unhandled', None)。"""
    parts = router.split('.')
    if len(parts) < 2:
        return 'unhandled', None
    code, act = parts[0], '.'.join(parts[1:])
    cfg = hudong_config(code)
    if cfg is None:
        return 'unhandled', None
    P = _as_obj(payload)

    # ① 组件创建时向服务端要配置 —— 收到 onGet 才会给 this.hudong 赋值
    #   ★ 只回线上真配置；没有配置就不带 data（与线上一致），绝不回目录条目。
    if act == 'get':
        return '%s.get' % code, get_reply(code)

    # ② 开始/结束：翻译成 frame.<code>.status 走既有的轮次逻辑
    if act == 'status':
        want = P.get('status')
        try:
            rd = ls.get_round(code, P.get('id')) or ls.current_round(code)
            if want == 'i':
                ok, view = start_round(code, P.get('id'))
                if ok:
                    return None, None        # start_round 内部已广播
                return 'frame.%s.status' % code, lottery_view(
                    code, view or ls.round_view({}))
            if want == 'o':
                over_round(code, P.get('id'))
                return None, None
            if rd:
                return 'frame.%s.status' % code, lottery_view(code, ls.round_view(rd))
        except Exception:
            pass
        # 该 code 没有轮次（非抽奖类互动项）：回一个带请求状态的配置，
        # 让大屏至少拿到一致的 status，不至于卡在空对象上。
        out = json.loads(json.dumps(cfg, ensure_ascii=False))
        if want:
            out['status'] = want
        return '%s.status' % code, lottery_view(code, out)

    return 'unhandled', None



# ---------------------------------------------------------------- 注册 / 连接

def register_screens(screens_set):
    """★ 必须持有**同一个 set 对象**（不能 copy）——ws.py 连接/断开时增删它。"""
    global _SCREENS
    _SCREENS = screens_set


def register_guest_channel(push_fn):
    """ws_winning 注册自己的广播函数：push_fn(category, router, data, status, message)。"""
    if push_fn not in _GUEST_PUSH:
        _GUEST_PUSH.append(push_fn)


def register_record_channel(push_fn):
    """ws_winning 注册「逐人下发中奖记录」：push_fn(category, records)。

    ★ 不能把整份中奖名单广播给所有嘉宾 —— 客户端收到 winning.record 会把
      winningCount 设成数组长度，别人中奖也会算到自己头上。
    """
    if push_fn not in _GUEST_RECORD_PUSH:
        _GUEST_RECORD_PUSH.append(push_fn)


def register_game_result_push(push_fn):
    """ws_game 注册「游戏族开奖后逐人下发 game.detail」：push_fn(category, rid, winners)。"""
    if push_fn not in _GAME_RESULT_PUSH:
        _GAME_RESULT_PUSH.append(push_fn)


def seed_default_round():
    """建表 + 种默认轮次（幂等），ws.py 每个大屏连接都会调一次。"""
    ls.init()
    _resume_rounds()
    # 名单/弹幕不再在连接时广播：线上首推为空帧，页面打开时按需请求
    # （frame.<cat>.list / roster.list），见 push_handshake()。


_RESUMED = False

# (category, rid) -> threading.Timer
# 重复开始同一轮次时必须先取消旧计时器：只靠内存里的 Timer 叠加的话，
# 先到期的那一个会把刚重启的轮次提前结束。
_TIMERS = {}


def _arm_timer(category, rid, seconds):
    _cancel_timer(category, rid)
    try:
        seconds = int(seconds or 0)
    except Exception:
        seconds = 0
    if seconds <= 0:
        return
    timer = threading.Timer(seconds, over_round, args=(category, rid))
    timer.daemon = True
    _TIMERS[(category, int(rid))] = timer
    timer.start()


def _cancel_timer(category, rid):
    timer = _TIMERS.pop((category, int(rid)), None)
    if timer is not None:
        try:
            timer.cancel()
        except Exception:
            pass


def _resume_rounds():
    """服务重启后恢复进行中轮次的自动结束（一次性）。

    start_round 的 threading.Timer 活在进程内存里，服务重启后丢失：
    status='i' 且 duration>0 的轮次会永远停在「进行中」，只能大屏
    手动点结束。这里在大屏首次连接时按 startTime 补算剩余时间：
    已超时立即 over，未超时重挂 Timer。
    ★ 两族都要恢复：start_round 对所有 category 都 _arm_timer，若只恢复
      winning 族，lottery 族（listdraw/ticketdraw/…）重启后 status='i'
      永远卡住，按钮状态与计时器不一致（原缺口「lottery 族 i 轮跨重启
      不自愈」）。已超时的 lottery 轮次 over 时会走 settle_lottery，与
      进程未重启时的到期行为一致。
    """
    global _RESUMED
    if _RESUMED:
        return
    _RESUMED = True
    now = _time.time()
    for cat in tuple(ls.CATEGORIES) + tuple(
            c for c in ls.LOTTERY_CATEGORIES if c not in ls.CATEGORIES):
        try:
            for r in ls.list_rounds(cat):
                if r.get('status') != 'i':
                    continue
                dur = int(r.get('duration') or 0)
                if dur <= 0:
                    continue
                elapsed = 0
                try:
                    t0 = _time.mktime(_time.strptime(
                        r.get('startTime') or '', '%Y-%m-%d %H:%M:%S'))
                    elapsed = now - t0
                except Exception:
                    elapsed = 0
                remain = dur - elapsed
                if remain <= 0:
                    over_round(cat, r['id'])
                else:
                    _arm_timer(cat, r['id'], remain)
        except Exception as e:
            print('  [ws_extra] resume rounds(%s) failed: %s' % (cat, e),
                  flush=True)


def screen_count():
    return len(_SCREENS)


def current_round(category):
    """给 ws.py / 诊断用：取当前轮次快照（无则 None）。"""
    return ls.get_round(category, None)


# ---------------------------------------------------------------- lottery 族信封
#
# ★ 两族 status 帧形状**相反**（都实测过，别互相套用）：
#   · winning 族：data = 轮次对象本身（页面读 data.status；线上抓包已证）。
#   · lottery 族：data = **信封**，页面 toggleStatus 读 `i[dataKey.hudong].status`
#     （chunk-332ce0cf:1:4130 实读）。2026-12-05 VAL-2 真浏览器实测：发裸轮次
#     对象 → `Cannot read properties of undefined (reading 'status')`，按钮停在
#     「开 始」—— 这是「自测通过 ≠ 真前端可用」的硬证据。
#
# dataKey 实测（output/screen/js 各 chunk 反读）：
#   listdraw/seatdraw  {hudong:'listdraw',  idList:'rosterIdList',...}
#   photodraw          {hudong:'photodraw', idList:'photodrawDetailIdList',...}
#   ticketdraw         {hudong:'ticketdraw',idList:'ticketIdList',...}
#   danmaku            {hudong:'luckydraw', idList:'messageIdList',...}
#   其余 luckydraw 组   {hudong:'luckydraw', idList:'guestIdList',...}
#   lotdraw / welfare  裸版 toggleStatus（读 data.status），**不套信封**。
#
# idList 是页面起动画的候选集（drawStart → $refs.start(t)；空数组会产出
# undefined 元素），所以给**真实 id 列表**，由前端 fillListdrawData 换成对象
# （它用 messageHandler.<cat>.get(id) 查 —— store 由 push_roster_lists 喂）。
_ENVELOPE = {
    'listdraw': ('listdraw', 'rosterIdList', 'listdrawRecordList'),
    'seatdraw': ('listdraw', 'rosterIdList', 'listdrawRecordList'),
    'photodraw': ('photodraw', 'photodrawDetailIdList', 'guestWinningRecordList'),
    'ticketdraw': ('ticketdraw', 'ticketIdList', 'guestWinningRecordList'),
    'danmaku': ('luckydraw', 'messageIdList', 'guestWinningRecordList'),
}
_LUCKYDRAW = ('luckydraw', 'guestIdList', 'guestWinningRecordList')
_ENVELOPE_CATS = set(ls.LOTTERY_CATEGORIES) - {'lotdraw', 'welfare'}


def _data_file(name):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'data', name)


def _json_list(name, bucket=None):
    try:
        with open(_data_file(name), encoding='utf-8') as f:
            d = json.load(f)
    except Exception:
        return []
    if bucket is not None:
        d = (d or {}).get(bucket) if isinstance(d, dict) else []
    return d if isinstance(d, list) else []


def _waiting_ids(category):
    """lottery 族 status(i) 帧的候选 id 列表（页面 drawStart 的输入）。"""
    if category in ('listdraw', 'seatdraw', 'photodraw'):
        bucket = {'listdraw': 'text', 'seatdraw': 'seat', 'photodraw': 'photo'}[category]
        return [r.get('id') for r in
                _json_list('lottery_listdraw_rosters.json', bucket)
                if isinstance(r, dict) and r.get('id')]
    if category == 'ticketdraw':
        return [t.get('id') for t in _json_list('lottery_tickets.json')
                if isinstance(t, dict) and t.get('id')]
    if category == 'danmaku':
        # messageIdList = 弹幕消息 id 列表（大屏 drawStart 的候选集），
        # 消息源 = data/lottery_danmaku_messages.json（ws/chat 写入）
        try:
            import barrage_state
            return barrage_state.ids()
        except Exception:
            return []
    return [g.get('id') for g in ls.pool_list(category) if g.get('id')]


def _with_pre_ids(category, view):
    """lamp 进行中轮次补 preGuestIdList（只用于发往大屏的帧）。

    页面 drawInit(t) 对 status=i 的轮次读 `t.preGuestIdList` 重建蛇阵 ——
    t 来自 status 帧，也来自刷新后的 display/list 帧；缺了就以空名单开动画，
    结束时既不定位中奖格也不弹记录（2026-12-10 中途刷新实测）。
    手机端拿的是 round_view，不经这里（见 lottery_state.pre_guest_ids）。
    """
    if category == 'lamp' and isinstance(view, dict) and \
            view.get('status') == 'i' and view.get('id'):
        return dict(view, preGuestIdList=ls.pre_guest_ids(view['id']))
    if category == 'lotdraw' and isinstance(view, dict) and view.get('id'):
        return _lotdraw_decorate(view)
    if category == 'welfare' and isinstance(view, dict) and view.get('id'):
        return _welfare_decorate(view)
    return view


# ---------------------------------------------------------------- 福利抽奖 welfare
#
# 翻牌揭奖（chunk-598480ad 页面实读）：每张牌 = welfarePrizeList 一项，
# 状态 close → open → complete（页面模板按 status!='close' 画已翻面）。
#   点牌      → `welfare.choose` {id, welfarePrizeId}；页面 onChoose(t) 用 t.id
#               找牌并 openPrizePanel（弹出奖品）。
#   关闭弹窗  → `welfare.complete` {id, welfarePrizeId}；onComplete(e) 按 e.id
#               把牌置 complete、收起弹窗。
#   刷新恢复  → toggleTurn 找 status=='open' 的牌重新弹出。
# 原来 choose/complete 落到通用兜底回 {} → 点牌没有任何反应。
# 牌状态只在内存（与 lotdraw 转动态同理），重启服务后回到 close。
_WELFARE_CARDS = {}          # rid -> {prizeId: 'open'|'complete'}


def _welfare_decorate(view):
    cards = _WELFARE_CARDS.get(view.get('id'), {})
    prizes = []
    for p in view.get('welfarePrizeList') or []:
        p = dict(p)
        p['status'] = cards.get(p.get('id'), 'close')
        prizes.append(p)
    return _grid_defaults(dict(view, welfarePrizeList=prizes), 'welfarePrizeList')


def welfare_card(rid, prize_id, action):
    """大屏翻牌（choose）/ 收牌（complete），结果广播所有大屏。"""
    cur = ls.get_round('welfare', rid) if rid else ls.current_round('welfare')
    if not cur or not prize_id:
        return False
    ids = {p.get('id') for p in cur.get('welfarePrizeList') or []}
    if prize_id not in ids:
        return False
    cards = _WELFARE_CARDS.setdefault(cur['id'], {})
    if action == 'choose':
        if cur.get('status') != 'i' or cards.get(prize_id) or \
                'open' in cards.values():
            return False
        cards[prize_id] = 'open'
    else:
        if cards.get(prize_id) != 'open':
            return False
        cards[prize_id] = 'complete'
    broadcast_screens('frame.welfare.%s' % action,
                      {'id': prize_id, 'welfarePrizeId': prize_id})
    return True


# ---------------------------------------------------------------- 号签抽奖 lotdraw
#
# 逐奖品开抽（chunk-0efaafc6 页面实读）：
#   开始      → `lotdraw.status` {status:i, drawable:'1'}（翻牌，等抽）
#   抽签开始  → `lotdraw.draw` {id, drawable:'0'}；页面 onDraw 读 t.lotdraw.drawable
#               == '0' → hudongIng 转动
#   抽签停止  → `lotdraw.draw` {id, drawable:'1'}；服务端抽**下一个未抽奖品**，
#               onDraw → hudongOver(t.lotdraw, t.lotdrawPrize) 揭牌 → showRecord：
#               奖品 drawed=='1' 的分组 + recordList 按 lotdrawPrizeId 过滤
#               （recordList 由 `lotdraw.join` 推入）；全部 drawed → 页面发 status=o
#   原来 draw 落到通用兜底回 {} → `reading 'drawable'`，轮次永远停在 i。
#   形状为【推断】（页面消费代码实读，线上抓帧未覆盖本页）。
_LOTDRAW_DRAWABLE = {}       # rid -> '0'（转动中）/'1'（停）


def _grid_defaults(view, key):
    """lotdraw/welfare 页面按 totalRow×totalCol 排牌（welfare 模板 `_l(totalRow)`
    逐行画格子，缺了整盘空白；lotdraw initPrize 用它算坐标）。后台没配时
    按奖品数补：每行最多 5 张。已配置的值原样保留。"""
    n = max(1, len(view.get(key) or []))
    out = dict(view)
    if not out.get('totalCol'):
        out['totalCol'] = min(5, n)
    if not out.get('totalRow'):
        out['totalRow'] = -(-n // int(out['totalCol']))
    return out


def _lotdraw_decorate(view):
    """大屏 lotdraw 轮次：补 drawable 与各奖品 drawed/drawedTime（只发大屏）。"""
    rid = view.get('id')
    first = {}
    for rec in ls.records_for_round(rid):
        pid = rec.get('prizeId')
        t = rec.get('createTime') or ''
        if pid and (pid not in first or t < first[pid]):
            first[pid] = t
    prizes = []
    for p in view.get('lotdrawPrizeList') or []:
        p = dict(p)
        p['drawed'] = '1' if p.get('id') in first else '0'
        p['drawedTime'] = first.get(p.get('id'), '')
        prizes.append(p)
    out = _grid_defaults(dict(view, lotdrawPrizeList=prizes), 'lotdrawPrizeList')
    out['drawable'] = _LOTDRAW_DRAWABLE.get(rid, '1') if view.get('status') == 'i' else '1'
    return out


def _lotdraw_records(recs):
    """lotdraw 记录弹窗读 `item.guest.headimgurl` 与 getGuestInfoByCode(code,
    item.guest)（chunk-0efaafc6 / index 实读）；记录行没有 guest 子对象时
    弹窗是空头像、空名字。只补给大屏，记录本身不改。"""
    out = []
    for r in recs or []:
        nick = r.get('nickname') or ''
        out.append(dict(r, guest={
            'id': r.get('guestId'), 'nickname': nick, 'name': nick,
            'headimgurl': r.get('headimgurl') or r.get('avatar') or ''}))
    return out


def lotdraw_draw(rid, drawable):
    """处理大屏 `lotdraw.draw`：转动 / 停止并抽下一个未抽奖品，结果广播所有大屏。"""
    cur = ls.get_round('lotdraw', rid) if rid else ls.current_round('lotdraw')
    if not cur or cur.get('status') != 'i':
        return False
    rid = cur['id']
    if drawable == '0':
        _LOTDRAW_DRAWABLE[rid] = '0'
        view = _lotdraw_decorate(ls.round_view(ls.get_round('lotdraw', rid)))
        broadcast_screens('frame.lotdraw.draw', {
            'lotdraw': view, 'lotdrawPrizeList': view.get('lotdrawPrizeList') or []})
        return True
    view = _lotdraw_decorate(ls.round_view(cur))
    nxt = next((p for p in view.get('lotdrawPrizeList') or []
                if p.get('drawed') != '1' and p.get('packetRechargeStatus') == 'paid'), None)
    new = []
    if nxt:
        try:
            recs = ls.settle_lottery('lotdraw', rid, hold=True, prize_id=nxt['id'])
            new = [r for r in recs if r.get('prizeId') == nxt['id']]
        except Exception as e:
            print('  [ws_extra] lotdraw settle failed: %s' % e, flush=True)
    _LOTDRAW_DRAWABLE[rid] = '1'
    view = _lotdraw_decorate(ls.round_view(ls.get_round('lotdraw', rid)))
    if new:
        broadcast_screens('frame.lotdraw.join', _lotdraw_records(new))
        push_own_records('lotdraw', new)
    prize = nxt and next((p for p in view['lotdrawPrizeList'] if p.get('id') == nxt['id']), nxt)
    broadcast_screens('frame.lotdraw.draw', {'lotdraw': view, 'lotdrawPrize': prize or {}})
    return True


def lottery_view(category, view, records=None, id_list=None):
    """status 帧的 data：lottery 族套信封；winning 族/裸版页面原样返回。

    ★ 原站形状（各页 fill*Data 分支顺序实读，2026-12-05）：开始(i)帧 =
      轮次 + **只有** idList；结束(o)帧 = 轮次 + 记录列表。两键不能同帧
      同时出现 —— `guestWinningRecordList` 即使为 [] 也 truthy，会抢占
      `photodrawDetailIdList` 的 id→对象转换分支（idList 保持裸 id 数组
      → 引擎 players=[id] → `t.photo.indexOf` 崩，VAL-3 实测）。

    id_list：显式指定 i 帧 idList（lamp 传本轮预抽中奖者 guestId 列表）。
      ★ lamp 的 idList 语义与其他 luckydraw 页不同：页面 drawStart 把
      它**原样传给 SnakeTemplate.start(winnersList)**，setWinnerList 按
      defaultWay 索引写材质 —— 长度超出 defaultWay（实测 100 人候选
      → 最小 ~6 个格子）必炸 `reading 'material'`，动画从不启动。
      原站开局即定结果（drawInit 恢复进行中轮次读 preGuestIdList），
      所以 lamp 必须发预抽名单而不是池全量。
    """
    if category not in _ENVELOPE_CATS:
        return _with_pre_ids(category, view)
    key, id_key, rec_key = _ENVELOPE.get(category, _LUCKYDRAW)
    st = view.get('status') if isinstance(view, dict) else None
    view = _with_pre_ids(category, view)
    out = {key: view}
    if st == 'o':
        out[rec_key] = list(records or [])
    else:
        out[id_key] = list(id_list) if id_list is not None else _waiting_ids(category)
    return out


def push_handshake(guest_rows=None):
    """大屏连接首推序列 —— 逐条对齐线上 screen 根页（2026-12-11 转录实测）。

    线上顺序（18 帧）：guest×2 → message.pa/grab_packet/reward →
    normal×2 → virtual → listdraw×2 → photodraw×2 → seatdraw×2 → wish。
    全部走 messageHandler 的 7 个分类；不推 setting/signin/ticket
    （线上不推；页面按需请求）。
    """
    broadcast_screens('guest.signin.list',
                      guest_rows if guest_rows is not None else [])
    broadcast_screens('guest.signin.list', [])
    for r in ('message.pa.list', 'message.grab_packet.list',
              'message.reward.list'):
        broadcast_screens(r, [])
    try:
        import barrage_state
        broadcast_screens('message.normal.list',
                          barrage_state.list_messages())
    except Exception:
        broadcast_screens('message.normal.list', [])
    broadcast_screens('message.normal.list', [])
    broadcast_screens('message.virtual.list', [])
    for bucket, router in (
            ('text', 'listdraw.roster.list'),
            ('photo', 'photodraw.detail.list'),
            ('seat', 'seatdraw.roster.list')):
        rows = _json_list('lottery_listdraw_rosters.json', bucket)
        broadcast_screens(router, rows)
        broadcast_screens(router, [])
    broadcast_screens('wish.detail.list', [])


def push_roster_lists():
    """大屏连接时同步名单（非 frame 路由 -> messageHandler.<cat>.handle）。

    ★ 协议实读（index.js class b985）：`roster.list` 非空批次 -> add；
      末尾**空数组** = 完成信号（rosterReceiveCompleted）；get(id) 供
      fillListdrawData 把 rosterIdList 的 id 换成对象 —— 不推名单，
      页面抽到的人全是空对象（名字/头像空白，不崩但不可用）。
    ★ 广播而非单发：seed_default_round 由生成物 ws.py 无参调用；重复推送
      在页面侧会 reset 重建，幂等。
    """
    for cat, bucket in (('listdraw', 'text'), ('seatdraw', 'seat')):
        rows = _json_list('lottery_listdraw_rosters.json', bucket)
        broadcast_screens('%s.roster.list' % cat, rows)
        broadcast_screens('%s.roster.list' % cat, [])
    rows = _json_list('lottery_listdraw_rosters.json', 'photo')
    broadcast_screens('photodraw.detail.list', rows)
    broadcast_screens('photodraw.detail.list', [])
    # 奖券池：大屏 ticketdraw 页监听 eventHandler['ticketdraw']['ticket.list']
    #   （index.js 路由表实读：frame.ticketdraw.ticket.list）——不推则票池
    #   永远是空的「已领取 0/0」。
    try:
        broadcast_screens('frame.ticketdraw.ticket.list', ls.tickets_all())
    except Exception as e:
        print('  [ws_extra] push ticket list failed: %s' % e, flush=True)
    # 弹幕历史：message 分类走 messageHandler['message'].handle('normal.list')
    #   → archiveNormalMessage（大屏 index switch 实读，支持
    #   normal.list/send/delete/clear）。不推则 danmaku 页永远没有弹幕。
    try:
        import barrage_state
        broadcast_screens('message.normal.list', barrage_state.list_messages())
    except Exception as e:
        print('  [ws_extra] push danmaku messages failed: %s' % e, flush=True)


# ---------------------------------------------------------------- 下行

def _L(data):
    """WS 下行统一过素材本地化（2026-12-09 离线外链）。

    ★ 实测（305 页巡检剩 12 条外链）：大屏 prize/list/display/record 帧里
      带原站 CDN 地址（奖品图 rebuild-prize.png、图案图 res.../xxx.png），
      前端直接 `<img src>` 加载 —— WS 帧不走 HTTP `_reply`，断网即裂。
      与 HTTP 出口（routes._reply / serve_shim 覆盖出口）同一份实现。
    """
    try:
        from sxhd.media import localize_media
        return localize_media(data)
    except Exception:
        return data


def _wrap(router, data, status='ok', message=''):
    result = {'status': status, 'message': message}
    # 无数据时与线上一致：**不带 data 键**（`{status:ok,message:""}`）。
    # 带 `data: null` 不等价 —— 页面处理器常写默认参数
    # `onRecord(e = [])`，默认值只对 undefined 生效，null 会 `e.length` TypeError
    # （幸运100% / 弹珠机 大屏实测）。
    if data is not None:
        result['data'] = _L(data)
    return json.dumps({'router': router, 'result': result},
                      ensure_ascii=False)


def broadcast_screens(router, data, status='ok', message=''):
    msg = crypto.encrypt_text(_wrap(router, data, status, message))
    for w in list(_SCREENS):
        try:
            w.send(msg)
        except Exception:
            _SCREENS.discard(w)


def push_guests(category, router, data, status='ok', message=''):
    data = _L(data)
    for fn in list(_GUEST_PUSH):
        try:
            fn(category, router, data, status, message)
        except Exception:
            pass


def push_own_records(category, records):
    """把中奖记录按 identify 分发给对应嘉宾连接（每人只拿自己的）。"""
    records = _L(records)
    for fn in list(_GUEST_RECORD_PUSH):
        try:
            fn(category, records)
        except Exception:
            pass


# ---------------------------------------------------------------- 轮次生命周期

def _pre_draw_ids(category, rid, actor='host'):
    """开局预抽（lamp）：落库中奖记录但轮次保持 i，返回 dict / guestId 列表。

    返回 (records, ids)。异常/池空时返回 ([], [])。
    """
    try:
        recs = ls.settle_lottery(category, rid, actor=actor, hold=True)
    except Exception as e:
        print('  [ws_extra] pre-draw(%s) failed: %s' % (category, e), flush=True)
        return [], []
    ids = [r.get('guestId') for r in recs if r.get('guestId')]
    return recs, ids


def start_round(category='rain', rid=None, actor='host'):
    """w/o -> i：广播 frame.<cat>.status + 向该分类嘉宾推 begin。返回 (ok, view)。"""
    cur = ls.get_round(category, rid)
    if not cur:
        return False, None
    snap = ls.start_round(category, cur['id'], actor=actor)
    if not snap:
        return False, None
    # ★ lamp 开局预抽：SnakeTemplate.start(winnersList) 在动画开始时就要
    #   中奖者名单（蛇阵高亮 + 结束时 mainAnimateShow 定位）。预抽与结束
    #   落库同源（winning_record 先写、状态保持 i），保证「动画高亮的人
    #   == 记录弹窗/落库的人」；结束走 settle_lottery 幂等分支置 o。
    id_list = None
    if category == 'lamp':
        id_list = _pre_draw_ids(category, snap['id'], actor=actor)[1]
    _LOTDRAW_DRAWABLE.pop(snap['id'], None)
    _WELFARE_CARDS.pop(snap['id'], None)
    view = ls.round_view(snap)
    broadcast_screens('frame.%s.status' % category,
                      lottery_view(category, view, id_list=id_list))
    push_guests(category, 'begin', view)
    dur = int(snap.get('duration') or 0)
    _arm_timer(category, snap['id'], dur)
    return True, view


def _over_round(category='rain', rid=None, actor='host'):
    """i -> o：广播中奖名单 + status(o)，并给嘉宾推 over。

    幸运抽奖族（listdraw/single/…）的中奖名单在结束时由服务端从参与池
    随机抽出（settle_lottery）—— 大屏只负责动画，名单以 status(o) 信封
    里的 recordList 为准（线上实抓，2026-12-05）。
    """
    cur = ls.get_round(category, rid)
    if not cur:
        return False, None
    # 手动结束/计时器到期都走这里：先摘掉计时器，避免残留的旧 Timer
    # 之后再对同一轮次重复触发 over。
    _cancel_timer(category, cur['id'])
    if cur.get('status') != 'i':
        return False, None
    if ls.is_lottery(category):
        try:
            ls.settle_lottery(category, cur['id'], actor=actor)
        except Exception as e:
            print('  [ws_extra] settle_lottery(%s) failed: %s' % (category, e),
                  flush=True)
            return False, None
        snap = ls.get_round(category, cur['id'])
        if not snap or snap.get('status') != 'o':
            return False, None
    elif ls.is_game_category(category):
        try:
            snap = ls.settle_game(category, cur['id'], actor=actor)
        except Exception as e:
            print('  [ws_extra] settle_game(%s) failed: %s' % (category, e),
                  flush=True)
            return False, None
        if not snap or snap.get('status') != 'o':
            return False, None
    else:
        snap = ls.over_round(category, cur['id'], actor=actor)
        if not snap:
            return False, None
    view = ls.round_view(snap)
    winners = ls.records_for_round(snap['id'])
    # ★ 2026-12-05 线上实抓（data/tmp/live_{listdraw,seatdraw}_frames.json）：
    #   结束只推一帧 `frame.<cat>.status`，data = 信封
    #   {listdraw, listdrawRecordList}；**没有**裸 `frame.<cat>.record` 广播。
    #   页面消费也只认信封（toggleStatus → hudongOver(t, e[dataKey.recordList])，
    #   output/screen/js chunk 实读）；本地曾额外先推裸数组 → onRecord 先塞
    #   一遍 recordList，随后 hudongOver 再 unshift 一遍 → 名单重复/多一页。
    #   非信封族（lotdraw/welfare/…）无线上抓帧，保持原样。
    if category not in _ENVELOPE_CATS:
        broadcast_screens('frame.%s.record' % category, winners)
    broadcast_screens('frame.%s.status' % category,
                      lottery_view(category, view, winners))
    if category == 'ticketdraw':
        # 开奖会改券（置已用；券池无人领取时给中奖人兜底分券），页面票池是
        # 开局时的旧快照。推 ticket.clear：页面 clearTicket 清空后自己再发
        # `ticketdraw.ticket` 重拉（chunk-095a861c 实读）——不直接推 list，
        # getALlTicket 是追加，会重复。★ 必须排在 status(o) **之后**：
        # drawOver→showRecord 同步按 id 在票池里取中奖券，先清空则取到
        # 5 个 undefined，结果卡片全空（2026-12-10 实测）。
        broadcast_screens('frame.ticketdraw.ticket.clear', {})
    push_guests(category, 'over', view)
    if winners:
        push_own_records(category, winners)
    if ls.is_game_category(category):
        for fn in list(_GAME_RESULT_PUSH):
            try:
                fn(category, snap['id'], winners)
            except Exception as e:
                print('  [ws_extra] game result push(%s) failed: %s'
                      % (category, e), flush=True)
    return True, view


def over_round(category='rain', rid=None, actor='host'):
    with _ROUND_END_LOCK:
        return _over_round(category, rid, actor=actor)


def void_and_redraw(category, trade_no, reason, actor='host'):
    """Void one unpaid winner, reopen the round, and resync connected screens."""
    record = ls.void_winner(category, trade_no, reason, actor=actor)
    if not record:
        return False, None
    current = ls.get_round(category, record['roundId'])
    if not current:
        return False, None
    # 作废后轮次回到 i，预抽名单有缺口（voided 已排除）：lamp 重抽补缺，
    # 把补齐后的名单作为 i 帧 idList（否则前端按池全量 100 个高亮越界）。
    id_list = None
    if category == 'lamp':
        id_list = _pre_draw_ids(category, current['id'], actor=actor)[1]
    view = ls.round_view(current)
    broadcast_screens('frame.%s.status' % category,
                      lottery_view(category, view, id_list=id_list))
    push_guests(category, 'begin', view)
    _arm_timer(category, current['id'], current.get('duration') or 0)
    return True, {'record': record, 'round': view}


def notify_win(category, record):
    """有嘉宾中奖：推给大屏累加 winnerList（实时滚动名单）。"""
    broadcast_screens('frame.%s.join' % category, record)
    push_own_records(category, [record])


# ---------------------------------------------------------------- 上行入口

def _as_obj(payload):
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, str):
        try:
            obj = json.loads(payload)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


def handle(ws, router, payload):
    """处理大屏上行。返回 (router, data)；('unhandled', None) 交回 ws.py。"""
    # ★ 大屏 onOpen 三连：copyright.get / barrage.get / superbarrage.get。
    #   ★ 形状一律照抄线上实抓（data/decrypted/ws_frame_get.json）：
    #     copyright.get 线上**不带 data**；barrage.get 回 {patternCode,selectMode,
    #     showHeadimg,showNickname}；superbarrage.get 回 {mode,freeCount,bubbleList}。
    #   过去这三个回的是「目录条目 / {direction,speed,opacity} 硬编码」——与线上不同，
    #   而它们每次开大屏都发一次，是最省力的「行为不等价」污染源。
    if router in ('barrage.get', 'superbarrage.get'):
        return router, _L(get_reply(router.split('.')[0]))
    if router == 'copyright.get':
        return 'copyright.get', _L(get_reply('copyright'))
    r_out, d_out = _handle_inner(ws, router, payload)
    if r_out == 'unhandled':
        # ★ `<hudongCode>.<act>`（不是 frame.<cat>）—— 大屏靠 <code>.get
        #   拿互动项配置；不应答则 this.hudong 恒为空，主区不渲染 + 点击静默。
        r_out, d_out = handle_hudong(ws, router, payload)
    if r_out == 'unhandled':
        return 'unhandled', None
    try:
        if router.startswith('frame.'):
            n = len(d_out) if isinstance(d_out, (list, dict)) else '-'
            print(f'  [ws_extra] {router} -> {r_out} (data={n})', flush=True)
    except Exception:
        pass
    return r_out, _L(d_out)


def _agg_ranking_list(cat):
    """排行榜/积分赛「聚合榜单」：把当前轮次的 game_score 聚成
    [{guestId, score, guest:{name, headimgurl}}]（大屏 Ranking.onDetail 期望形状）。"""
    rd = ls.current_round(cat)
    out = []
    if rd:
        for s in ls.game_scores(rd['id']):
            ident = s.get('identify') or ''
            out.append({
                'guestId': s.get('guestId') or 0,
                'score': s.get('score') or 0,
                'guest': {'name': s.get('nickname') or ('嘉宾%s' % str(ident)[-4:]),
                          'headimgurl': s.get('avatar') or ''},
            })
    return out


def _agg_points_detail(cat):
    """积分赛「聚合明细行」：大屏 points.onDetail 收到非空数组按 (code,guestId)
    合并、空数组才聚合出榜。每行需 code + guestId + sumScore/maxScore/avgScore
    + guest{name,headimgurl}（chunk-5feb2264 getRankingList 实读）。"""
    rd = ls.current_round(cat)
    out = []
    if rd:
        for s in ls.game_scores(rd['id']):
            ident = s.get('identify') or ''
            sc = s.get('score') or 0
            out.append({
                'code': cat, 'guestId': s.get('guestId') or 0,
                'sumScore': sc, 'maxScore': sc, 'avgScore': sc,
                'guest': {'name': s.get('nickname') or ('嘉宾%s' % str(ident)[-4:]),
                          'headimgurl': s.get('avatar') or ''},
            })
    return out


_COMBO_E_CODES = ('energybar', 'horizontal', 'vertical', 'money', 'lrclick',
                  'lrslide', 'circletouch', 'hecombine', 'boomy', 'lightup',
                  'shoot', 'slice', 'beat', 'jumping', 'sport', 'rhythm',
                  'cornucopia', 'shake3d')


def _eliminate_subrounds():
    """组合赛（淘汰赛）子玩法 = 各游戏 `_e` 轮次。

    admin「添加轮次」走组合选择对话框 → 编辑页 `?category=<game>_e` →
    POST /m/activity/game/<game>s_e 落库（category=`<game>_e`，见 admin
    CombinationList 与 server/game_family._game_cat）。大屏 Eliminate 的
    `subHudongCode=j[<轮次.category>]`，故 .list/.display 必须下发 `_e` 轮次，
    屏幕才会切到子局（否则 category='eliminate' → componentName='' → 空白）。
    """
    out = []
    for code in _COMBO_E_CODES:
        try:
            out.extend(ls.list_rounds(code + '_e'))
        except Exception:
            pass
    return out


def _find_eliminate_round(rid):
    try:
        rid = int(rid)
    except Exception:
        return None
    for code in _COMBO_E_CODES:
        try:
            rd = ls.get_round(code + '_e', rid)
        except Exception:
            rd = None
        if rd:
            return rd
    return None


def _handle_inner(ws, router, payload):
    parts = router.split('.')
    if parts[0] != 'frame' or len(parts) < 3:
        return 'unhandled', None
    cat = parts[1]
    act = '.'.join(parts[2:])
    P = _as_obj(payload)

    # ⓪ 配置回显 —— 大屏页组件`created()` 发 `<code>.get`，经
    #   sendFrameMessage 拼接后实际是 `frame.<code>.get`（index.js 实读），
    #   不回配置则 this.hudong 恒空、$refs 不渲染，后续 record/prize
    #   应答一到就 TypeError（开盲盒 `initRecordList` 崩溃即此）。
    #   ★★ 只回**线上真配置**（data/decrypted/ws_frame_get.json）；
    #      没有存档 = 该玩法未配置 = **不带 data**，与线上逐字一致。
    #      绝不能再回 activityHudongList 的目录条目（playbook 反例见 get_reply 注释）。
    if act == 'get':
        cfg = get_reply(cat)
        if cfg is None:
            cfg = _synth_get_config(cat)      # lucky/points：无业务存档时补最小配置
        if cfg is None:
            return 'frame.%s.get' % cat, None
        return 'frame.%s.get' % cat, _merge_round(cfg, cat)

    # ⓪c 积分赛子玩法目录 —— points.onGet 发 `frame.points.pointsGameList`；
    #   应答与 config.pointsGameList 取交集后成 gameList（含「游戏总排名」）。
    #   本地无多游戏配置，回 []，页面只留「游戏总排名」聚合总榜。
    if act == 'pointsGameList':
        return 'frame.%s.pointsGameList' % cat, []

    # ⓪b 像素图案 —— three 默认风格内层组件 `created()` 发 `three.logo.get`
    #   （sendFrameMessage 拼接后实为 `frame.three.logo.get`）。页面回调
    #   `onThreeLogoGet(e){this.pixelGraphData=e||{}; this.loadCompleted=!0; emit}`，
    #   不回则 loadCompleted 永不置真 → 页面级 drawInit 不触发 → `init()` 不执行
    #   → 结束时 `a.stop` 抛 TypeError（2026-12-05 实测，VAL-3 three 页）。
    #   线上抓帧该响应为像素图配置对象；本地无存档，回 `{}` 即可满足契约
    #   （页面 `e||{}` 兜底，只用于 loadCompleted 置真）。
    if act == 'logo.get':
        return 'frame.%s.logo.get' % cat, {}

    # ① 轮次列表 —— 大屏 init() 必发，必须是数组
    if act == 'list':
        if cat == 'eliminate':
            # 组合赛：下发各子玩法 `_e` 轮次，屏幕据此切 subHudongCode。
            return 'frame.%s.list' % cat, [ls.round_view(r)
                                           for r in _eliminate_subrounds()]
        rounds = [_with_pre_ids(cat, ls.round_view(r)) for r in ls.list_rounds(cat)]
        return 'frame.%s.list' % cat, rounds

    # ② 切换展示轮次 —— 回轮次对象本身（大屏据此初始化素材/状态）
    if act == 'display':
        rid = P.get('id')
        if cat == 'eliminate':
            sub = _eliminate_subrounds()
            rd = _find_eliminate_round(rid) if rid else (sub[0] if sub else None)
            if rd:
                if P.get('display') == '1':
                    ls.set_display(rd['category'], rd['id'])
                return 'frame.%s.display' % cat, ls.round_view(rd)
        rd = ls.get_round(cat, rid) if rid else ls.current_round(cat)
        if rd and P.get('display') == '1':
            ls.set_display(cat, rd['id'])
        if rd:
            return 'frame.%s.display' % cat, _with_pre_ids(cat, ls.round_view(rd))
        # 无轮次的互动项（box/lucky/name…）：回配置骨架，
        # 保证页面 `this.hudong` 拿到 category/name/status 而不是空对象。
        cfg = hudong_payload(cat)
        if P.get('patternCode'):
            cfg['patternCode'] = P.get('patternCode')
        return 'frame.%s.display' % cat, cfg

    # ③ 拉取中奖记录（重进进行中/已结束轮次）
    #   ★ 延迟 0.45s：大屏页 created 会连发 get/record/prize 三帧，
    #     get 的应答需要走 ajax→材料加载→onGet 才渲染出子组件（带 $refs）；
    #     record 若即时回来，$refs['box-component'] 还是 undefined，
    #     onRecord 直接 `initRecordList` TypeError（开盲盒实测）。
    #     线上 record 有 DB 查询延迟，本地补上同样的时序特征。
    #     本服务 eventlet.monkey_patch()：sleep 只挂起当前协程，不阻塞其他连接。
    if act == 'record':
        # 线上同一请求回 `{status:ok, message:""}`（无 data）；本地回 []，
        # 两者都走页面 onRecord 的 falsy 分支（`t && 0!==t.length`，实读
        # chunk-4c0f556c），行为等价 —— 保留 [] 是因为 re-entry 时本地用它
        # 带出已有记录（hudongId/id 路径），与线上 listdrawId 请求不冲突。
        _time.sleep(0.45)
        rid = P.get('hudongId') or P.get('id')
        recs = ls.records_for_round(rid) if rid else []
        # 单例玩法（box/lucky/pachinko）无轮次：从 category 维度取即时中奖记录
        if not recs and cat in ls.SINGLE_CATEGORIES:
            recs = ls.records_for_category(cat)
        # 无记录时与线上一致：不带 data（None）。[] 在 JS 里是真值 ——
        # 开盲盒 onRecord 是 `t && $refs['box-component'].initRecordList(t)`，
        # 盒子未配置（子组件 v-if 未渲染）时回 [] 必 TypeError（舞台逐场景验收实测）。
        return 'frame.%s.record' % cat, (recs or None)

    # ③b 奖品/详情 —— 开盲盒发 box.prize，结果页/详情页发 <code>.detail
    if act == 'prize':
        _time.sleep(0.45)
        return 'frame.%s.prize' % cat, (hudong_payload(cat).get('prizeList') or [])
    if act == 'detail':
        _time.sleep(0.20)
        # 排行榜/积分赛「聚合榜单」：大屏 Ranking.onDetail 是**分块**协议 ——
        # 收到非空数组就累加进 detailList，收到空数组才把 detailList 提交成
        # rankingList（chunk-4ba4bd36 onDetail 实读）。故这里推两帧：聚合列表 +
        # 空数组提交；回单个 round 对象会让 `t.forEach` 报错、榜单恒空。
        if cat == 'ranking':
            lst = _agg_ranking_list(cat)
            broadcast_screens('frame.%s.detail' % cat, lst)
            broadcast_screens('frame.%s.detail' % cat, [])
            return None, None
        if cat == 'points':
            lst = _agg_points_detail(cat)
            broadcast_screens('frame.%s.detail' % cat, lst)
            broadcast_screens('frame.%s.detail' % cat, [])
            return None, None
        # lotdraw 大屏 drawInit 发 `{lotdrawId}`，它的 onDetail 期望**中奖记录
        # 数组**（`e.forEach(recordList.push)`，2026-12-05 VAL-3 实测：回轮次
        # 对象 → `e.forEach is not a function`）。与结束广播 winners 同源。
        if cat == 'lotdraw' and P.get('lotdrawId'):
            return 'frame.%s.detail' % cat, _lotdraw_records(
                ls.records_for_round(P.get('lotdrawId')))
        rd = ls.get_round(cat, P.get('id')) if P.get('id') else ls.current_round(cat)
        return 'frame.%s.detail' % cat, (ls.round_view(rd) if rd else hudong_payload(cat))

    # ④ 参与名单
    if act in ('entry.list', 'entry.get'):
        return 'frame.%s.entry.list' % cat, ls.pool_list(cat)

    # ④b 区域签到地图 —— 应答是**GeoJSON 文本**（页面 onData 里
    #     `JSON.parse(t)` 后马上 `e.features.filter(...)`）。
    #     回 {} / [] 都不行（实测 P1「无应答」，大屏空白）。
    #     数据源：data/geo/china_100000.json（阿里 DataV 100000_full，
    #     35 个省级 feature，582KB）；mapType=common 时页面只认它。
    if act == 'data':
        try:
            import os
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            with open(os.path.join(base, 'data', 'geo', 'china_100000.json'),
                      encoding='utf-8') as _f:
                txt = _f.read()
            return 'frame.%s.data' % cat, txt
        except Exception as e:
            print('  [ws_extra] area geo load failed: %s' % e, flush=True)
            return 'frame.%s.data' % cat, json.dumps(
                {'type': 'FeatureCollection', 'features': []})

    # ⑤ 开始 / 结束 —— data 是改好状态的轮次对象
    if act in ('status', 'start', 'status.change', 'startOrOver', 'officialStart'):
        want = P.get('status')
        if act == 'officialStart' and want is None:
            want = 'i'
        if want == 'i' or (want is None and (ls.current_round(cat) or {}).get('status') == 'w'):
            ok, view = start_round(cat, P.get('id'))
            if ok:
                return None, None          # 已在 broadcast 里推给所有大屏
            # 无轮次的互动项：内存态回显，让按钮至少拿到一致的 status
            if want:
                _LOCAL_STATUS[cat] = want
            return 'frame.%s.status' % cat, lottery_view(cat, hudong_payload(cat))
        if want == 'o' or (want is None and (ls.current_round(cat) or {}).get('status') == 'i'):
            over_round(cat, P.get('id'))
            if want:
                _LOCAL_STATUS[cat] = want
            return None, None
        return 'frame.%s.status' % cat, lottery_view(cat, ls.round_view(
            ls.get_round(cat, P.get('id')) if P.get('id') else ls.current_round(cat) or {}))

    # ⑥ 派发模式（红包雨走不到，回空数组让大屏安静）
    if act == 'prize.dispatch':
        return 'frame.%s.prize.dispatch' % cat, []

    # ⑦ 幸运抽奖族页面会发这些帧：设置回显、重新开始、取消/清空、等待入场
    #    （页面对应答多数只做 UI 状态重置，回一张与轮次同构的空对象即可）
    #    ★ 线上 frame.listdraw.setting 回 {status:ok, message:"操作成功"} 且无
    #      data（实抓）；本地回 round_view。页面 onSetting 只看 t.mode（实读
    #      chunk-30ec0897），轮次对象无该键 → 与无 data 同分支，非阻断差异。
    if act in ('setting', 'setting.get'):
        return 'frame.%s.setting' % cat, ls.round_view(ls.current_round(cat) or {})
    if act in ('again', 'cancel', 'record.clear', 'pool.wait', 'join.clear',
               'join.enter', 'join.leave'):
        return 'frame.%s.%s' % (cat, act.split('.')[-1]), {}

    # ⑦b 奖券池 / 弹幕消息 —— 真实数据源，必须排在 ⑧ 的空数组兜底之前
    #   （⑧ 会把 message.list 直接回 []，遮蔽真实消息）。
    if act == 'ticket.list' or (cat == 'ticketdraw' and act == 'ticket'):
        # ★ 大屏 ticketdraw 页 drawInit 发的是 `ticketdraw.ticket`（无 .list，
        #   chunk-095a861c 实读），只监听 `ticketdraw.ticket.list` 收票池
        #   （getALlTicket）；预览拦截器同样把应答挂在 frame.ticketdraw.ticket.list。
        #   原来落到 ⑧ 回 frame.ticketdraw.ticket + {} → 页面票池恒空
        #   （领取奖券 0 / 剩余奖券 0），结束时中奖券在票池里找不到，
        #   中奖名单弹窗是空的（2026-12-10 GAMES-E2E 实测）。连接时的广播
        #   早于页面组件挂监听，收不到。
        return 'frame.%s.ticket.list' % cat, ls.tickets_all()
    if cat == 'danmaku':
        if act in ('message.list', 'message.get'):
            try:
                import barrage_state
                return 'frame.%s.%s' % (cat, act.split('.')[-1]), \
                    barrage_state.list_messages()
            except Exception:
                return 'frame.%s.%s' % (cat, act.split('.')[-1]), []
        if act == 'message.create':
            try:
                import barrage_state
                content = P.get('content')
                body = content.get('body') if isinstance(content, dict) else content
                guest = P.get('guest') if isinstance(P.get('guest'), dict) else {}
                # 头像兑底（avatars）：入站 guest 对象可能无 headimgurl；
                # 存进 barrage_state 的是快照，此处 resolve 后存量也都带头像。
                _av = guest.get('headimgurl') or guest.get('avatar') or ''
                try:
                    import avatars
                    _av = avatars.resolve_avatar({
                        'guestId': P.get('guestId') or guest.get('id') or 0,
                        'nickname': guest.get('nickname') or P.get('nickname') or '',
                        'name': guest.get('name') or '', 'avatar': _av})
                except Exception:
                    pass
                msg = barrage_state.add_message(
                    guest_id=P.get('guestId') or guest.get('id') or 0,
                    nickname=guest.get('nickname') or P.get('nickname') or '',
                    avatar=_av or '',
                    body=body or '', mobile=guest.get('mobile') or '',
                    name=guest.get('name') or '')
                if msg:
                    # 新消息下行路由 = message.normal.send；receiveNormalMessage
                    # 需要**数组**（大屏 index 实读）
                    broadcast_screens('message.normal.send', [msg])
                    return 'frame.%s.message.create' % cat, msg
            except Exception as e:
                print('  [ws_extra] danmaku create failed: %s' % e, flush=True)
            return 'frame.%s.message.create' % cat, {}
        if act == 'message.delete':
            try:
                import barrage_state
                barrage_state.delete_message(P.get('id') or P.get('messageId'))
                # deleteNormalMessage 也收**数组**（大屏 index 实读）
                broadcast_screens('message.normal.delete',
                                  [{'id': P.get('id') or P.get('messageId')}])
            except Exception as e:
                print('  [ws_extra] danmaku delete failed: %s' % e, flush=True)
            return 'frame.%s.message.delete' % cat, {}

    # ⑧ 其余互动项的「动作型」帧 —— 大屏只等 ack 做 UI 重置/进度，
    #    回空对象/空数组都安全；不回会让页面卡在 loading 或按钮无效。
    #    ★ 必须回**数组**的三个（实读大屏 chunk）：
    #      · ask        提问墙 getAsks: `t.reverse()`（chunk-f2df9670）
    #      · eligibility 弹珠机 onEligibility: `i.forEach(...)`（chunk-5b9a01a0）
    #      · create     开盲盒等新增类：`t.forEach/push`
    #    回 {} 会直接 `t.xxx is not a function` 崩溃（实测 P0）。
    #    autograph / autograph.locus 同理：`onAutograph: t.forEach(...)`、
    #    `onAutographLocus: t.forEach(...)`（chunk-c37b3c00 实读）。
    if cat == 'welfare' and act in ('choose', 'complete'):
        try:
            pid = int(P.get('welfarePrizeId'))
        except (TypeError, ValueError):
            pid = None
        welfare_card(P.get('id'), pid, act)
        return None, None
    if cat == 'lotdraw' and act == 'draw':
        lotdraw_draw(P.get('id'), str(P.get('drawable') or '1'))
        return None, None          # 已在 broadcast 里推给所有大屏
    if act in ('create', 'complete', 'completed', 'draw', 'next', 'ticket',
               'order', 'count', 'choose', 'ask', 'cost', 'eligibility',
               'entry.status', 'point.status', 'option.status',
               'current.point', 'current.option', 'current.entry',
               'current.wstore', 'add.detail', 'pointsGameList',
               'consume.record.get', 'consume.record.create',
               'autograph', 'autograph.locus', 'message.create',
               'message.delete', 'message.list'):
        return 'frame.%s.%s' % (cat, act.split('.')[-1]), ([] if act in (
            'pointsGameList', 'message.list', 'create', 'ask',
            'eligibility', 'autograph', 'autograph.locus') else {})

    return 'unhandled', None
