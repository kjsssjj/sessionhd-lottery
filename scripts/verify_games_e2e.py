#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_games_e2e.py — 大屏 53 个玩法逐个真浏览器整局验收（GAMES-E2E，临时根）。

模板同 scripts/verify_lamp.py：data/ 复制到临时根（素材缓存/avatar 只读软链），
runtime_kit 起真服务，Playwright 打开 /screen/index.html#/<code>，**点页面底栏
「开始/结束」**走一整局：开始 → 进行中（红包族用 /ws/winning 模拟嘉宾抽奖）
→ 中途刷新大屏 → 结束 → 结果弹窗 → 中奖记录落库。**绝不连常驻服务 18437。**

逐玩法判据（轮次类）：
  E1 开始后轮次=i、大屏收到 status(i) 帧、画面变了
  E2 开奖前手机端（/ws/winning turn、/weixin/lottery/<code>/get）不含预抽名单/中奖人
  E3 中途刷新大屏后无未捕获 JS 异常
  E4 结束后轮次=o，且中奖记录已落库（>0 条）
  E5 结束后画面上显示的就是落库中奖人（全部落库昵称都在可见文字里）
  E6 全程无未捕获 JS 异常（pageerror）；浏览器自动播放策略提示单列不计
签到/上墙：按页面实际流程（嘉宾签到 / 聊天室发言 → 大屏出现 → 落库）。
没有参与通道的玩法（趣味游戏计分、盲盒/弹珠机/幸运100% 嘉宾参与）只做
探针并写明原因，**不计通过**。

用法：python3 scripts/verify_games_e2e.py [玩法 ...] [--min-free-pct 15]
输出逐玩法结果表 + `GAMES-E2E：N/N 真参与通过 · 不可验/未分类 0`；截图 output/evidence/games-e2e/<玩法>/。
内存纪律：同一时间只开一个 Chromium（每玩法起一个、跑完即关）；
每个玩法开跑前看 `memory_pressure` 系统可用内存，低于阈值（默认 15%）就停下并报告；
浏览器被杀（内存）重跑该玩法一次，仍失败记「环境中断」，不记代码失败。
"""
import json, os, re, secrets, sqlite3, subprocess, sys, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'capability'))
sys.path.insert(0, ROOT)
import runtime_kit as rk  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
from verify_lamp import seed  # noqa: E402  复制 data/ 到临时根（同一实现）

EVID = os.path.join(ROOT, 'output', 'evidence', 'games-e2e')

LOTTERY = ('lamp', 'avatar', 'name', 'tiger', 'listdraw', 'seatdraw', 'danmaku',
           'tornado', 'three', 'single', 'photodraw', 'blessdraw', 'lotdraw',
           'welfare', 'ticketdraw')
WINNING = ('rain', 'dice', 'scratch', 'voice', 'hunter', 'scan', 'firework', 'shake')
FUN = ('eliminate', 'sing', 'answer', 'ccard', 'energybar', 'horizontal', 'vertical',
       'money', 'lrclick', 'lrslide', 'circletouch', 'hecombine', 'tugofwar', 'boomy',
       'lightup', 'shoot', 'slice', 'beat', 'jumping', 'puzzle', 'rhythm', 'sport',
       'cornucopia')
AGG = ('points', 'ranking')            # 积分赛 / 排行榜：吃趣味游戏成绩
SINGLES = ('box', 'lucky', 'pachinko')
FLOW = ('signin', 'wall')
ALL = LOTTERY + WINNING + FUN + AGG + SINGLES + FLOW   # 53

# 良性浏览器媒体提示，单列不计（不是功能缺陷）：自动播放策略拦截，以及
# video.play() 与紧随的 pause() 竞态（抢歌/视频类玩法开跑后 onJoin 会 pause）。
AUTOPLAY_KEYS = ('interact with the document', 'initiated by a user gesture',
                 'The play() request was interrupted by a call to pause')


def mem_free_pct():
    out = subprocess.run(['memory_pressure'], capture_output=True, text=True).stdout
    m = re.search(r'free percentage: (\d+)%', out)
    return float(m.group(1)) if m else -1


def _env_killed(exc):
    s = repr(exc)
    return any(k in s for k in ('Target page, context or browser has been closed', 'Browser closed',
                                'browser has disconnected', 'Target closed', 'exitCode=137', 'SIGKILL'))


class Ctx:
    def __init__(self, tmp, base, port):
        self.tmp, self.base, self.port = tmp, base, port
        self.admin_token = None
        from sxhd import crypto
        self.crypto = crypto

    def db(self, sql, *a):
        c = sqlite3.connect(os.path.join(self.tmp, 'data', 'state.db'))
        try:
            r = c.execute(sql, a).fetchall()
            c.commit()
            return r
        finally:
            c.close()

    def dec(self, t):
        for _ in range(3):
            try:
                o = json.loads(t)
            except Exception:
                try:
                    t = self.crypto.decrypt_text(t); continue
                except Exception:
                    return t
            if isinstance(o, str):
                t = o; continue
            return o
        return t

    def http(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status, self.dec(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception as e:
            return None, str(e)

    def admin_post(self, path, body):
        """走后端管理接口写（明文 JSON 即可，服务端 _json_body 兼容明文/密文）。
        非 GET /m/* 受 admin_guard 保护，带 X-Admin-Token 头。"""
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        if self.admin_token:
            headers['X-Admin-Token'] = self.admin_token
        req = urllib.request.Request(self.base + path, data=data, method='POST',
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, self.dec(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception as e:
            return None, str(e)


def ws_probe(ctx, path, router, data, wait=3.0):
    """连一条嘉宾 WS，发一帧，收 wait 秒内的全部下行（解密后）。"""
    import websocket
    out = []
    w = websocket.create_connection('ws://127.0.0.1:%d%s' % (ctx.port, path), timeout=wait)
    try:
        end = time.time() + 0.8
        while time.time() < end:          # 握手帧（turn 等）
            try:
                m = w.recv()
            except Exception:
                break
            if m and m != 'heart':
                out.append(ctx.dec(m))
        if router:
            w.send(ctx.crypto.encrypt_text(json.dumps({'router': router, 'data': data},
                                                      ensure_ascii=False)))
            end = time.time() + wait
            while time.time() < end:
                try:
                    m = w.recv()
                except Exception:
                    break
                if m and m != 'heart':
                    out.append(ctx.dec(m))
    finally:
        w.close()
    return out


def guest_draw(ctx, cat, ident):
    """红包族嘉宾抽奖：/ws/winning join.enter + join → join.result。"""
    frames = ws_probe(ctx, '/ws/winning?hudongCode=%s' % cat, 'winning.join.enter',
                      {'_identity': ident}, wait=0.6)
    turn = next((f for f in frames if isinstance(f, dict) and f.get('router') == 'turn'), None)
    res = ws_probe(ctx, '/ws/winning?hudongCode=%s' % cat, 'join', {'_identity': ident}, wait=3)
    jr = next((f for f in res if isinstance(f, dict) and f.get('router') == 'join.result'), None)
    return turn, ((jr or {}).get('result') or {}).get('status')


# 趣味游戏族通道（chunk 实读）：大多数走 /ws/game，answer/ccard 走 /ws/answer，
# sing 走 /ws/sing，puzzle 走 /ws/stage，eliminate 走 /ws/eliminate，积分赛/排行榜走 /ws/ranking。
_GAME_CHANNEL = {
    'answer': ('/ws/answer', 'answer.join.enter'),
    'ccard': ('/ws/answer', 'answer.join.enter'),
    'sing': ('/ws/sing', 'join'),
    'puzzle': ('/ws/stage', 'game.join.enter'),
    'eliminate': ('/ws/eliminate', 'game.join.enter'),
    'points': ('/ws/ranking', 'game.join.enter'),
    'ranking': ('/ws/ranking', 'game.join.enter'),
}
_SINGLE_CHANNEL = {
    'box': ('/ws/box', 'box.join', {'numList': [1]}),
    'pachinko': ('/ws/pachinko', 'pachinko.join', {}),
    'lucky': ('/ws/box', 'join', {}),
}


def _game_channel(code):
    return _GAME_CHANNEL.get(code, ('/ws/game', 'game.join.enter'))


class GuestConn:
    """一条持久的嘉宾 WS 连接：join.enter / 选队 / 上报分数都在同一连接上。"""

    def __init__(self, ctx, channel, ident):
        import websocket
        self.ctx, self.ident = ctx, ident
        self.frames = []
        self.w = websocket.create_connection(
            'ws://127.0.0.1:%d%s' % (ctx.port, channel), timeout=6)
        self._drain(0.8)

    def _drain(self, sec):
        end = time.time() + sec
        while time.time() < end:
            try:
                m = self.w.recv()
            except Exception:
                return
            if m and m != 'heart':
                try:
                    self.frames.append(self.ctx.dec(m))
                except Exception:
                    pass

    def send(self, router, data=None, wait=0.5):
        d = dict(data or {})
        d['_identity'] = self.ident
        try:
            self.w.send(self.ctx.crypto.encrypt_text(
                json.dumps({'router': router, 'data': d}, ensure_ascii=False)))
        except Exception:
            return
        self._drain(wait)

    def close(self):
        try:
            self.w.close()
        except Exception:
            pass

    def got(self, router):
        return [f for f in self.frames
                if isinstance(f, dict) and f.get('router') == router]


def run_single(p, ctx, code):
    """单例玩法（box/lucky/pachinko）：嘉宾 join 命中即中奖，无轮次生命周期。

    一个大屏页 + ≥2 个手机页（WS 嘉宾）；结束后核对中奖记录落库 + 大屏可见。
    """
    res, notes = {}, []
    path, join_router, join_data = _SINGLE_CHANNEL[code]
    ctx.db("delete from winning_record where category=?", code)
    pg = Page(p, ctx, code)
    guests = []
    try:
        pg.goto()
        pg.shot('1-ready')
        e0 = len(pg.errs)
        guests = [GuestConn(ctx, path + '?hudongCode=%s' % code,
                            'e2e-%s-%d' % (code, i))
                  for i in range(1, 3)]
        for g in guests:
            g.send(join_router, join_data)
        pg.pg.wait_for_timeout(4000)
        pg.shot('2-joined')
        recs = ctx.db("select nickname, guestId, identify, prizeName from winning_record"
                      " where category=? and isVoided=0", code)
        names = [r[0] for r in recs]
        res['S1 嘉宾参与落库（>0 条）'] = (len(recs) > 0,
                                    '记录 %d 条' % len(recs))
        # 嘉宾侧收到结果帧
        got = [g.got('box.result') or g.got('pachinko.result') for g in guests]
        res['S2 嘉宾收到中奖结果'] = (any(got), [len(x) for x in got])
        text = pg.pg.evaluate("()=>document.body.innerText")
        # 大屏弹窗：盲盒记录条显示「恭喜昵称获得奖品」；弹珠机结果卡显示奖品名。
        # 记录条在 seamless-scroll 里（克隆节点会移出视口），故用 raw innerText。
        shown = [n for r in recs for n in (r[0], r[3]) if n and n in text]
        res['S3 大屏弹窗显示中奖结果'] = (bool(names) and len(shown) >= len(names),
                                '落库 %s / 可见 %s' % (names[:8], shown[:8]))
        res['S4 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）: %s'
                         % (len(pg.cerrs), pg.cerrs[:2]))
    finally:
        for g in guests:
            g.close()
        pg.close()
    return res, notes


def run_game(p, ctx, code):
    """趣味游戏/积分赛真参与：大屏开始 → 嘉宾(≥2)加入 → 上报分数 →
    大屏实时排名 → 自动结束按 rankedTop 选人落库 → 大屏弹结果。

    结束由服务端 duration 计时器驱动（大屏「开始/结束」只发开始；游戏无手动结束）。
    """
    res, notes = {}, []
    rid = _round(ctx, code)
    if not rid:
        return {'E0 有可用轮次': (False, '该玩法轮次表为空')}, notes
    channel, enter = _game_channel(code)
    ctx.db("update winning_round set status='w', duration=10 where id=?", rid)
    ctx.db("delete from winning_record where roundId=?", rid)
    ctx.db("delete from game_score where roundId=?", rid)
    ctx.db("delete from winning_guest where category=?", code)
    rd = json.loads(ctx.db("select payload from winning_round where id=?",
                           rid)[0][0] or '{}')
    gtype = rd.get('type') or 'personal'
    ranked_top = int(rd.get('rankedTop') or 1)
    teams = rd.get('gameTeamList') or []
    for t in teams:
        if not t.get('id'):
            t['id'] = t.get('joinTeamId')
    pg = Page(p, ctx, code)
    guests = []
    try:
        pg.goto()
        a = pg.shot('1-ready')
        guests = [GuestConn(ctx, channel + '?hudongCode=%s' % code,
                            'e2e-%s-%d' % (code, i))
                  for i in range(1, 4)]
        for g in guests:
            g.send(enter)
        pg.pg.wait_for_timeout(2500)
        pg.shot('2-joined')
        # 团队游戏：选队（team 路由 = enter 去掉 .join.enter 后缀加 .team）
        if gtype == 'team' and teams:
            team_router = enter.replace('.join.enter', '.team')
            for i, g in enumerate(guests):
                t = teams[i % len(teams)]
                g.send(team_router, {'teamId': t['id']})
            pg.pg.wait_for_timeout(1200)
        if not pg.click_toggle():
            res['E1 开始后轮次=i、画面变了'] = (False, '页面底栏找不到「开始/结束」')
            return res, notes
        pg.pg.wait_for_timeout(3000)
        b = pg.shot('3-running')
        st = ctx.db("select status from winning_round where id=?", rid)[0][0]
        res['E1 开始后轮次=i、画面变了'] = (st == 'i' and a != b,
                                    'status=%s 画面变化=%s' % (st, a != b))
        # E2：开奖前手机端 turn 不含中奖名单
        # ★ 必须带 ?hudongCode：不带参绑定空轮次，turn 恒空也能绿（假绿）。
        turn = ws_probe(ctx, channel + '?hudongCode=%s' % code, None, None)
        leak = _leaks(turn, [])
        turn_frames = [f for f in turn
                       if isinstance(f, dict) and f.get('router') == 'turn']
        res['E2 开奖前手机端不含中奖名单'] = (
            not leak and bool(turn_frames),
            leak[:4] or ('turn帧 %d 个' % len(turn_frames)))
        # 上报分数（分数递减，保证排名唯一且 top1 确定）
        for i, g in enumerate(guests):
            g.send('join', {'score': 100 - i * 30, 'level': 1})
        pg.pg.wait_for_timeout(2500)
        pg.shot('4-scored')
        # 等自动结束（duration=10s）
        waited = 0
        while waited < 22000:
            pg.pg.wait_for_timeout(1000)
            waited += 1000
            if ctx.db("select status from winning_round where id=?", rid)[0][0] == 'o':
                break
        pg.pg.wait_for_timeout(6000)
        pg.shot('5-over')
        st2 = ctx.db("select status from winning_round where id=?", rid)[0][0]
        recs = ctx.db("select nickname, guestId, identify, content from winning_record"
                      " where roundId=? and isVoided=0", rid)
        names = [r[0] for r in recs]
        # 中奖记录 == 排名前 N：settle 按成绩降序写记录直到奖品余量扣完，
        # 所以 N = min(奖品余量, 参与人数)；每写一条扣一件余量。
        stock = ctx.db("select coalesce(sum(lastNum),0) from winning_prize where roundId=?",
                       rid)[0][0]
        if gtype == 'team':
            n_units = ctx.db("select count(distinct teamId) from game_score"
                             " where roundId=? and teamId>0", rid)[0][0]
            n_win = max(1, min(stock, n_units))
            scores = ctx.db("select teamId, sum(score) as s from game_score"
                            " where roundId=? group by teamId order by s desc limit ?",
                            rid, n_win)
            top_teams = [t['name'] for t in teams
                         if t['id'] in [s[0] for s in scores]]
            match = sorted(top_teams) == sorted(names) if names else False
        else:
            n_units = ctx.db("select count(*) from game_score where roundId=?", rid)[0][0]
            n_win = max(1, min(stock, n_units))
            top = [r[0] for r in ctx.db(
                "select identify from game_score where roundId=? order by score desc limit ?",
                rid, n_win)]
            got_id = [r[2] for r in recs]
            match = sorted(top) == sorted(got_id) if recs else False
        res['E4 结束后轮次=o 且中奖记录==排名前N'] = (
            st2 == 'o' and len(recs) > 0 and match,
            'status=%s 记录 %d 条 topN匹配=%s' % (st2, len(recs), match))
        text = pg.visible_text()
        shown = [n for n in names if n and n in text]
        res['E5 结束画面显示落库中奖人'] = (bool(names) and len(shown) == len(names),
                                    '落库 %s / 可见 %s' % (names[:8], shown[:8]))
        res['E6 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）: %s'
                         % (len(pg.cerrs), pg.cerrs[:2]))
        if pg.autoplay:
            notes.append('自动播放策略提示 %d 条（不计）' % len(pg.autoplay))
    finally:
        for g in guests:
            g.close()
        pg.close()
    return res, notes


def run_agg(p, ctx, code):
    """积分赛/排行榜「成绩聚合出榜单」专用 E2E：嘉宾真上报成绩 → 大屏触发榜单 →
    服务端按聚合数据出榜 → 断言大屏榜单显示嘉宾名与分数。不依赖「开始→单人赢家」。"""
    if code == 'points':
        return _run_points(p, ctx)
    return _run_ranking(p, ctx)


def _run_ranking(p, ctx):
    res, notes = {}, []
    rid = _round(ctx, 'ranking')
    if not rid:
        return {'A0 有可聚合轮次': (False, 'ranking 轮次为空')}, notes
    ctx.db("delete from game_score where roundId=?", rid)
    ctx.db("delete from winning_guest where category='ranking'")
    scores = [90, 60, 30]
    guests, pg = [], Page(p, ctx, 'ranking')
    try:
        # 嘉宾经 /ws/ranking 真上报成绩（聚合源；不依赖 round 是否 i）
        for i, s in enumerate(scores):
            g = GuestConn(ctx, '/ws/ranking?hudongCode=ranking', 'agg-rank-%d' % (i + 1))
            g.send('game.join.enter')
            g.send('join', {'score': s})
            guests.append(g)
        pg.goto()
        pg.shot('1-ready')
        # 触发榜单：点 .ranking-btn → handleRanking → getRankingList 发 frame.ranking.detail
        btn = pg.pg.locator('.ranking-btn')
        clicked = btn.count() > 0
        if clicked:
            btn.first.click()
        pg.pg.wait_for_timeout(4000)
        pg.shot('2-ranking')
        rows = ctx.db("select s.identify, s.score, g.nickname from game_score s"
                      " left join winning_guest g on g.category=s.category and g.identify=s.identify"
                      " where s.roundId=? order by s.score desc", rid)
        res['A1 嘉宾成绩已聚合（>0 行）'] = (len(rows) > 0, '成绩 %d 行' % len(rows))
        text = pg.pg.evaluate("()=>document.body.innerText")
        names = [r[2] for r in rows if r and r[2]]
        shown = [n for n in names if n in text]
        shown_scores = [str(s) for s in scores if str(s) in text]
        res['A2 大屏榜单显示嘉宾名+分数'] = (
            bool(clicked and names and shown and shown_scores),
            '按钮=%s 名%s/%s 分数可见=%s' % (clicked, names[:4], shown[:4], shown_scores[:4]))
        res['A3 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）' % len(pg.cerrs))
    finally:
        for g in guests:
            g.close()
        pg.close()
    return res, notes


def _run_points(p, ctx):
    res, notes = {}, []
    rid = _round(ctx, 'points')
    if not rid:
        return {'A0 有可聚合轮次': (False, 'points 轮次为空')}, notes
    # status='i'：points.onGet 见非 'w' 才拉 frame.points.detail 出榜（status='w'
    # 只聚合本地空 detailList → 空榜）。只改临时根库。
    ctx.db("update winning_round set status='i' where id=?", rid)
    ctx.db("delete from game_score where roundId=?", rid)
    ctx.db("delete from winning_guest where category='points'")
    scores = [90, 60, 30]
    guests, pg = [], Page(p, ctx, 'points')
    try:
        for i, s in enumerate(scores):
            g = GuestConn(ctx, '/ws/ranking?hudongCode=points', 'agg-pts-%d' % (i + 1))
            g.send('game.join.enter')
            g.send('join', {'score': s})
            guests.append(g)
        pg.goto()
        pg.shot('1-ready')
        pg.pg.wait_for_timeout(4000)
        pg.shot('2-ranking')
        rows = ctx.db("select s.identify, s.score, g.nickname from game_score s"
                      " left join winning_guest g on g.category=s.category and g.identify=s.identify"
                      " where s.roundId=? order by s.score desc", rid)
        res['A1 嘉宾成绩已聚合（>0 行）'] = (len(rows) > 0, '成绩 %d 行' % len(rows))
        text = pg.pg.evaluate("()=>document.body.innerText")
        names = [r[2] for r in rows if r and r[2]]
        shown = [n for n in names if n in text]
        shown_scores = [str(s) for s in scores if str(s) in text]
        res['A2 大屏榜单显示嘉宾名+分数'] = (
            bool(names and shown and shown_scores),
            '名%s/%s 分数可见=%s' % (names[:4], shown[:4], shown_scores[:4]))
        res['A3 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）' % len(pg.cerrs))
    finally:
        for g in guests:
            g.close()
        pg.close()
    return res, notes


def run_eliminate(p, ctx):
    """组合赛（淘汰赛）「大屏选子玩法 → 嘉宾参与 → 子局开奖 → 赢家上屏」。

    链路：admin 添加子玩法（POST /m/activity/game/<game>s_e → category=<game>_e
    轮次）→ 大屏 Eliminate 的 frame.eliminate.list/display 下发这些 `_e` 轮次 →
    屏幕切 subHudongCode=<game>_e 渲染子局 → 嘉宾走 /ws/game?hudongCode=<game>_e
    参与计分 → 子局结束 settle → 赢家记录 + 上屏。
    """
    res, notes = {}, []
    # 1) 通过后台接口添加子玩法轮次（不是直接改库）
    subs = [('energybars_e', 'energybar_e', '能量条对抗'),
            ('shoots_e', 'shoot_e', '射击对抗')]
    made = []
    for gname, cat, name in subs:
        body = {
            'name': name, 'status': 'w', 'type': 'personal', 'scoreType': 'sum',
            'teamMode': 'free', 'teamLimit': 0, 'repeatDraw': '2',
            'continueJoin': '1', 'duration': 10, 'increment': 1, 'rankedTop': 1,
            'teamRankedTop': 0, 'patternCode': cat[:-2] + '_default',
            'showNameOnScreen': '1', 'gameTeamList': [],
            'hudongPattern': {'name': '默认风格'},
            'gamePrizeList': [{'id': 900 + len(made), 'type': 'other',
                               'prizeName': '组合奖', 'name': '组合奖', 'image': '',
                               'num': 1, 'lastNum': 1, 'sort': 0}],
        }
        st, _obj = ctx.admin_post('/m/activity/game/' + gname, body)
        made.append((gname, cat, st))
    ok_made = bool(made) and all(st == 200 for _g, _c, st in made)
    res['A0 后台接口添加子玩法落库(200)'] = (
        ok_made, [('%s:%s' % (g, st)) for g, _c, st in made])
    if not ok_made:
        return res, notes

    rows = ctx.db("select id from winning_round where category='energybar_e'"
                  " order by sort, id limit 1")
    if not rows:
        res['A0b energybar_e 轮次可查'] = (False, '未查到 energybar_e 轮次')
        return res, notes
    rid = rows[0][0]
    ctx.db("delete from game_score where roundId=?", rid)
    ctx.db("delete from winning_record where roundId=?", rid)
    ctx.db("delete from winning_guest where category='energybar_e'")
    ctx.db("update winning_round set status='w', duration=10 where id=?", rid)

    pg = Page(p, ctx, 'eliminate')
    guests = []
    try:
        pg.goto()
        pg.shot('1-ready')
        t0 = pg.pg.evaluate("()=>document.body.innerText")
        res['A1 大屏切到子玩法(非空白)'] = (
            len(t0.strip()) > 20 and '还没有配置' not in t0,
            '首屏文本 %d 字' % len(t0.strip()))
        guests = [GuestConn(ctx, '/ws/game?hudongCode=energybar_e', 'el-%d' % i)
                  for i in range(1, 4)]
        for g in guests:
            g.send('game.join.enter')
        pg.pg.wait_for_timeout(1800)
        if not pg.click_toggle():
            res['A2 子局开始'] = (False, '底栏找不到「开始/结束」')
            return res, notes
        pg.pg.wait_for_timeout(3000)
        pg.shot('2-running')
        st = ctx.db("select status from winning_round where id=?", rid)[0][0]
        res['A2 子局开始 status=i'] = (st == 'i', 'status=%s' % st)
        for i, g in enumerate(guests):
            g.send('join', {'score': 100 - i * 30, 'level': 1})
        pg.pg.wait_for_timeout(2500)
        waited = 0
        while waited < 22000:
            pg.pg.wait_for_timeout(1000)
            waited += 1000
            if ctx.db("select status from winning_round where id=?", rid)[0][0] == 'o':
                break
        pg.pg.wait_for_timeout(5000)
        pg.shot('3-over')
        st2 = ctx.db("select status from winning_round where id=?", rid)[0][0]
        recs = ctx.db("select nickname, identify from winning_record"
                      " where roundId=? and isVoided=0", rid)
        top = [r[0] for r in ctx.db(
            "select identify from game_score where roundId=? order by score desc limit 1",
            rid)]
        match = bool(recs) and [r[1] for r in recs] == top
        res['A3 子局开奖记录==最高分'] = (
            st2 == 'o' and bool(recs) and match,
            'status=%s 记录%d top=%s' % (st2, len(recs), top[:2]))
        names = [r[0] for r in recs]
        text = pg.pg.evaluate("()=>document.body.innerText")
        shown = [n for n in names if n and n in text]
        res['A4 赢家上屏'] = (bool(names) and len(shown) == len(names),
                         '落库 %s / 可见 %s' % (names[:4], shown[:4]))
        res['A5 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）' % len(pg.cerrs))
    finally:
        for g in guests:
            g.close()
        pg.close()
    return res, notes


class Page:
    """一个玩法一个 Chromium：采集 pageerror / console error / WS 帧。"""

    def __init__(self, p, ctx, code):
        self.ctx, self.code = ctx, code
        self.br = p.chromium.launch()
        self.pg = self.br.new_page(viewport={'width': 1600, 'height': 900})
        self.errs, self.cerrs, self.autoplay, self.frames = [], [], [], []
        self.pg.on('pageerror', lambda e: (self.autoplay if any(k in str(e) for k in AUTOPLAY_KEYS) else self.errs).append(str(e)[:300]))
        self.pg.on('console', lambda m: (self.autoplay if any(k in m.text for k in AUTOPLAY_KEYS) else self.cerrs).append(m.text[:300])
                   if m.type == 'error' else None)

        def on_ws(ws):
            ws.on('framereceived', lambda d: self.frames.append(str(d)[:30000]))
        self.pg.on('websocket', on_ws)
        self.dir = os.path.join(EVID, code)
        os.makedirs(self.dir, exist_ok=True)

    def shot(self, name):
        path = os.path.join(self.dir, name + '.png')
        self.pg.screenshot(path=path)
        return open(path, 'rb').read()

    def goto(self):
        self.pg.goto(self.ctx.base + '/screen/index.html#/' + self.code, wait_until='load', timeout=60000)
        self.pg.wait_for_timeout(5000)

    def reload(self):
        self.pg.reload(wait_until='load', timeout=60000)
        self.pg.wait_for_timeout(5000)

    def click_toggle(self):
        btn = self.pg.get_by_text('开始/结束', exact=True)
        if btn.count() == 0:
            return False
        btn.first.click()
        return True

    def status_frames(self, want):
        out = []
        for raw in self.frames:
            if len(raw) < 40:
                continue
            o = self.ctx.dec(raw)
            if not isinstance(o, dict) or o.get('router') != 'frame.%s.status' % self.code:
                continue
            d = (o.get('result') or {}).get('data')
            s = json.dumps(d, ensure_ascii=False)
            if '"status": "%s"' % want in s:
                out.append(d)
        return out

    def visible_text(self):
        return self.pg.evaluate("""()=>{
          const out=[];const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
          while(w.nextNode()){const n=w.currentNode,e=n.parentElement;const t=n.textContent.trim();
            if(!t||!e)continue;const r=e.getBoundingClientRect();const cs=getComputedStyle(e);
            if(r.width<1||r.height<1||cs.visibility==='hidden'||cs.display==='none'||+cs.opacity===0)continue;
            if(r.bottom<0||r.right<0||r.top>innerHeight||r.left>innerWidth)continue;out.push(t)}
          return out.join('\\n')}""")

    def close(self):
        try:
            self.br.close()
        except Exception:
            pass


def _round(ctx, code):
    r = ctx.db("select id from winning_round where category=? and display='1' order by id limit 1", code) or \
        ctx.db("select id from winning_round where category=? order by sort,id limit 1", code)
    return r[0][0] if r else None


def _leaks(obj, names):
    s = json.dumps(obj, ensure_ascii=False) if not isinstance(obj, str) else obj
    hit = [k for k in ('preGuestIdList', 'guestWinningRecordList', 'listdrawRecordList') if k in s]
    hit += ['昵称:' + n for n in names if n and len(n) >= 2 and n in s]
    return hit


def run_round_game(p, ctx, code, family):
    res, notes = {}, []
    rid = _round(ctx, code)
    if not rid:
        return {'E0 有可用轮次': (False, '该玩法轮次表为空')}, notes
    # 红包族：保中 + 库存充足 + 不让计时器在验收中途自动结束（只改临时根）
    if family == 'winning':
        ctx.db("update winning_round set odds=1, duration=0, maxDrawCount=1 where id=?", rid)
        ctx.db("update winning_prize set lastNum=max(lastNum, 3), num=max(num, 3) where roundId=?", rid)
    ctx.db("update winning_round set status='w' where id=?", rid)
    ctx.db("delete from winning_record where roundId=?", rid)
    pg = Page(p, ctx, code)
    try:
        pg.goto()
        a = pg.shot('1-ready')
        if not pg.click_toggle():
            res['E1 开始后轮次=i、status(i) 帧、画面变了'] = (False, '页面底栏找不到「开始/结束」')
            return res, notes
        pg.pg.wait_for_timeout(4000)
        b = pg.shot('2-running')
        got_i = ctx.db("select id from winning_round where category=? and status='i'", code)
        if got_i:
            rid = got_i[0][0]
        st = ctx.db("select status from winning_round where id=?", rid)[0][0]
        fi = pg.status_frames('i')
        res['E1 开始后轮次=i、status(i) 帧、画面变了'] = (
            st == 'i' and bool(fi) and a != b, 'status=%s i帧=%d 画面变化=%s' % (st, len(fi), a != b))
        # 进行中：红包族嘉宾参与；所有轮次类都查手机端是否提前泄露
        draws = []
        if family == 'winning':
            for i in range(1, 3):
                draws.append(guest_draw(ctx, code, 'e2e-%s-%d' % (code, i))[1])
            notes.append('嘉宾抽奖结果 %s' % draws)
        pre_names = [r[0] for r in ctx.db(
            "select nickname from winning_record where roundId=? and isVoided=0", rid)] if family != 'winning' else []
        turn = ws_probe(ctx, '/ws/winning?hudongCode=%s' % code, None, None)
        sc, get = ctx.http('/weixin/lottery/%s/get' % code)
        leak = _leaks(turn, pre_names) + (_leaks(get, pre_names) if sc == 200 else [])
        res['E2 开奖前手机端不含预抽名单/中奖人'] = (not leak, leak[:4] or 'turn帧%d个 /get=%s' % (len(turn), sc))
        # 中途刷新
        e0 = len(pg.errs)
        pg.reload()
        pg.shot('3-resumed')
        res['E3 中途刷新无未捕获异常'] = (len(pg.errs) == e0, pg.errs[e0:][:2])
        # 结束
        st_now = ctx.db("select status from winning_round where id=?", rid)[0][0]
        if st_now == 'i':
            if not pg.click_toggle():
                notes.append('刷新后底栏找不到「开始/结束」')
        else:
            notes.append('结束前轮次已是 %s（未再点）' % st_now)
        waited = 0
        while waited < 20000:
            pg.pg.wait_for_timeout(1000); waited += 1000
            if ctx.db("select status from winning_round where id=?", rid)[0][0] == 'o' and waited >= 6000:
                break
        pg.pg.wait_for_timeout(6000)        # 等结束动画 → 结果弹窗
        pg.shot('4-over')
        st2 = ctx.db("select status from winning_round where id=?", rid)[0][0]
        recs = ctx.db("select nickname, guestId, identify, content from winning_record where roundId=? and isVoided=0", rid)
        names = [r[0] for r in recs]
        if code == 'ticketdraw':
            # 奖券抽奖的结果卡片显示中奖券号（页面 showTicketList），不是昵称
            names = []
            for r in recs:
                try:
                    names.append(json.loads(r[3] or '{}').get('number') or '')
                except ValueError:
                    names.append('')
        keys = [(r[1] or r[2]) for r in recs]
        dup = len(keys) != len(set(keys))
        res['E4 结束后轮次=o 且中奖记录已落库'] = (st2 == 'o' and len(recs) > 0 and not dup,
                                          'status=%s 记录 %d 条 同人重复中奖=%s' % (st2, len(recs), dup))
        text = pg.visible_text()
        shown = [n for n in names if n and n in text]
        res['E5 结束画面显示的就是落库中奖人'] = (bool(names) and len(shown) == len(names),
                                         '落库 %s / 画面可见 %s' % (names[:8], shown[:8]))
        res['E6 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）: %s' % (len(pg.cerrs), pg.cerrs[:2]))
        if pg.autoplay:
            notes.append('自动播放策略提示 %d 条（不计）' % len(pg.autoplay))
    finally:
        pg.close()
    return res, notes


def _rstatus(ctx, rid):
    return ctx.db("select status from winning_round where id=?", rid)[0][0]


def run_lotdraw(p, ctx):
    """号签抽奖：开始翻牌 → 逐奖品（抽签开始 → 抽签停止 → 揭奖弹窗 → 关弹窗），
    全部奖品抽完页面自己发 status=o。中途在第一个奖品揭晓后刷新一次。"""
    code = 'lotdraw'
    res, notes = {}, []
    rid = _round(ctx, code)
    if not rid:
        return {'E0 有可用轮次': (False, '该玩法轮次表为空')}, notes
    ctx.db("update winning_round set status='w' where id=?", rid)
    ctx.db("delete from winning_record where roundId=?", rid)
    ctx.db("update winning_prize set lastNum=num where roundId=?", rid)
    if len(ctx.db("select id from winning_prize where roundId=?", rid)) < 2:
        # 只在临时根：补第二个奖品，验「逐奖品开抽 + 关弹窗进入下一个」
        ctx.db("insert into winning_prize(roundId,tradeNo,type,prizeName,image,num,lastNum,sort,extra)"
               " select roundId, tradeNo||'-e2e2', type, 'E2E二号签奖品', image, 2, 2, sort+1, extra"
               " from winning_prize where roundId=? order by id limit 1", rid)
    prizes = ctx.db("select id, prizeName, num from winning_prize where roundId=? order by sort,id", rid)
    pg = Page(p, ctx, code)
    try:
        pg.goto()
        a = pg.shot('1-ready')
        pg.click_toggle(); pg.pg.wait_for_timeout(4000)
        b = pg.shot('2-flipped')
        res['L1 开始后轮次=i、画面变了'] = (_rstatus(ctx, rid) == 'i' and a != b,
                                     'status=%s 画面变化=%s' % (_rstatus(ctx, rid), a != b))
        turn = ws_probe(ctx, '/ws/winning?hudongCode=%s' % code, None, None)
        sc, get = ctx.http('/weixin/lottery/%s/get' % code)
        leak = _leaks(turn, []) + (_leaks(get, []) if sc == 200 else [])
        res['L2 手机端不含预抽名单'] = (not leak, leak[:4] or 'turn帧%d个 /get=%s' % (len(turn), sc))
        seen, per_prize, reloaded = set(), [], False
        e_reload = None
        for i, (pid, pname, num) in enumerate(prizes):
            pg.click_toggle(); pg.pg.wait_for_timeout(3500)       # 抽签开始（转动）
            pg.click_toggle(); pg.pg.wait_for_timeout(10000)      # 抽签停止 → 揭牌 → 弹窗
            pg.shot('3-prize%d' % (i + 1))
            got = ctx.db("select nickname from winning_record where roundId=? and prizeId=? and isVoided=0",
                         rid, pid)
            names = [r[0] for r in got]
            text = pg.visible_text()
            vis = [n for n in names if n and n in text]
            seen.update(vis)
            per_prize.append((pname, num, len(names), len(vis)))
            if not reloaded:
                e0 = len(pg.errs)
                pg.reload(); pg.shot('4-resumed')
                e_reload = pg.errs[e0:][:2]
                reloaded = True
            elif _rstatus(ctx, rid) != 'o':
                pg.click_toggle(); pg.pg.wait_for_timeout(3500)   # 关弹窗
        res['L3 每个奖品抽出人数 == 奖品数量'] = (all(n == g for _p, n, g, _v in per_prize),
                                        '%s' % [(p_, n, g) for p_, n, g, _v in per_prize])
        res['L4 中途刷新无未捕获异常'] = (not e_reload, e_reload)
        waited = 0
        while _rstatus(ctx, rid) == 'i' and waited < 15000:
            pg.click_toggle(); pg.pg.wait_for_timeout(4000); waited += 4000
        pg.shot('5-over')
        recs = ctx.db("select nickname, guestId, identify from winning_record where roundId=? and isVoided=0", rid)
        keys = [(r[1] or r[2]) for r in recs]
        total = sum(n for _i, _p, n in prizes)
        res['L5 结束后轮次=o、落库人数==奖品总数、无重复'] = (
            _rstatus(ctx, rid) == 'o' and len(recs) == total and len(keys) == len(set(keys)),
            'status=%s 记录 %d/%d 重复=%s' % (_rstatus(ctx, rid), len(recs), total, len(keys) != len(set(keys))))
        names = [r[0] for r in recs]
        res['L6 揭奖弹窗显示的就是落库中奖人'] = (bool(names) and set(names) <= seen,
                                          '落库 %s / 弹窗见过 %s' % (names[:8], sorted(seen)[:8]))
        res['L7 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.autoplay:
            notes.append('自动播放策略提示 %d 条（不计）' % len(pg.autoplay))
    finally:
        pg.close()
    return res, notes


def run_welfare(p, ctx):
    """福利抽奖（大屏点牌模式）：开始 → 点牌揭奖弹窗 → 刷新后弹窗恢复 →
    关弹窗（牌置已开）→ 结束。页面只展示奖品，不展示中奖人。"""
    code = 'welfare'
    res, notes = {}, []
    rid = _round(ctx, code)
    if not rid:
        return {'E0 有可用轮次': (False, '该玩法轮次表为空')}, notes
    ctx.db("update winning_round set status='w' where id=?", rid)
    ctx.db("delete from winning_record where roundId=?", rid)
    prizes = ctx.db("select id, prizeName from winning_prize where roundId=? order by sort,id", rid)
    pg = Page(p, ctx, code)
    try:
        pg.goto()
        cards = pg.pg.locator('[id^="prize-"]')
        res['W1 牌面按奖品数渲染'] = (cards.count() == len(prizes),
                                  '页面牌 %d / 奖品 %d' % (cards.count(), len(prizes)))
        pg.shot('1-ready')
        pg.click_toggle(); pg.pg.wait_for_timeout(4000)
        res['W2 开始后轮次=i'] = (_rstatus(ctx, rid) == 'i', 'status=%s' % _rstatus(ctx, rid))
        pid, pname = prizes[0]
        pg.pg.locator('#prize-%d' % pid).click(); pg.pg.wait_for_timeout(5000)
        pg.shot('2-chosen')
        text = pg.visible_text()
        res['W3 点牌后弹窗显示该奖品'] = (pname in text and pg.pg.locator('.welfare-result-popup').count() > 0,
                                     '奖品「%s」可见=%s 弹窗=%d' % (pname, pname in text,
                                                             pg.pg.locator('.welfare-result-popup').count()))
        e0 = len(pg.errs)
        pg.reload(); pg.pg.wait_for_timeout(3000)
        pg.shot('3-resumed')
        res['W4 刷新后弹窗恢复且无异常'] = (pg.pg.locator('.welfare-result-popup').count() > 0 and len(pg.errs) == e0,
                                       '弹窗=%d 新异常=%s' % (pg.pg.locator('.welfare-result-popup').count(),
                                                          pg.errs[e0:][:2]))
        btn = pg.pg.locator('.welfare-result-popup-close')
        if btn.count():
            btn.first.click()
        pg.pg.wait_for_timeout(2500)
        pg.shot('4-completed')
        drawed = pg.pg.locator('#prize-%d.drawed' % pid).count()
        res['W5 关弹窗后牌置已开、弹窗收起'] = (pg.pg.locator('.welfare-result-popup').count() == 0 and drawed == 1,
                                          '弹窗=%d 牌已开=%d' % (pg.pg.locator('.welfare-result-popup').count(), drawed))
        pg.click_toggle(); pg.pg.wait_for_timeout(5000)
        pg.shot('5-over')
        res['W6 结束后轮次=o'] = (_rstatus(ctx, rid) == 'o', 'status=%s' % _rstatus(ctx, rid))
        res['W7 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        notes.append('福利抽奖大屏只展示奖品、不展示中奖人；结束时落库 %d 条（随机抽人，语义待定）' %
                     len(ctx.db("select id from winning_record where roundId=?", rid)))
        if pg.autoplay:
            notes.append('自动播放策略提示 %d 条（不计）' % len(pg.autoplay))
    finally:
        pg.close()
    return res, notes


def run_signin(p, ctx):
    res, notes = {}, []
    codec = rk.load_codec(ctx.tmp)
    name = 'E2E签到%s' % secrets.token_hex(2)
    pg = Page(p, ctx, 'signin')
    try:
        pg.goto(); pg.shot('1-ready')
        st, _ms = rk.signin(ctx.base, codec, name)
        pg.pg.wait_for_timeout(5000); pg.shot('2-after-signin')
        rows = ctx.db("select id from guest where name=? or nickname=?", name, name)
        res['S1 嘉宾签到落库'] = (st == 200 and bool(rows), 'http=%s 行=%d' % (st, len(rows)))
        got = any(name in raw or name in json.dumps(ctx.dec(raw), ensure_ascii=False)
                  for raw in pg.frames if len(raw) > 40)
        res['S2 大屏实时收到签到帧'] = (got, '')
        e0 = len(pg.errs)
        pg.reload(); pg.shot('3-resumed')
        res['S3 刷新后无未捕获异常'] = (len(pg.errs) == e0, pg.errs[e0:][:2])
        res['S4 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
        if pg.cerrs:
            notes.append('console.error %d 条（不计）: %s' % (len(pg.cerrs), pg.cerrs[:2]))
    finally:
        pg.close()
    return res, notes


def run_wall(p, ctx):
    import websocket
    res, notes = {}, []
    body = 'E2E上墙%s' % secrets.token_hex(3)
    pg = Page(p, ctx, 'wall')
    try:
        pg.goto(); pg.shot('1-ready')
        w = websocket.create_connection('ws://127.0.0.1:%d/ws/chat?token=e2e' % ctx.port, timeout=5)
        w.send(ctx.crypto.encrypt_text(json.dumps({'type': 'text', 'content': {'body': body}},
                                                  ensure_ascii=False)))
        time.sleep(0.5); w.close()
        pg.pg.wait_for_timeout(6000); pg.shot('2-after-message')
        f = os.path.join(ctx.tmp, 'data', 'lottery_danmaku_messages.json')
        saved = os.path.exists(f) and body in open(f, encoding='utf-8').read()
        res['W1 嘉宾发言落库'] = (saved, f.replace(ctx.tmp, '<tmp>'))
        got = any(body in json.dumps(ctx.dec(raw), ensure_ascii=False) for raw in pg.frames if len(raw) > 40)
        res['W2 大屏收到上墙帧'] = (got, '')
        res['W3 大屏画面出现该条发言'] = (body in pg.visible_text(), '')
        e0 = len(pg.errs)
        pg.reload(); pg.pg.wait_for_timeout(3000); pg.shot('3-resumed')
        res['W4 刷新后仍显示且无异常'] = (len(pg.errs) == e0 and body in pg.visible_text(), pg.errs[e0:][:2])
        res['W5 全程无未捕获 JS 异常'] = (not pg.errs, pg.errs[:3])
    finally:
        pg.close()
    return res, notes


def run_unverifiable(p, ctx, code, family):
    """兜底（family_of 未覆盖）：走到这里说明新增玩法没进族/通道映射。

    判据绝不放行：「不可验」曾是历史口径（/ws/game 落地前），现在任何
    未分类玩法都必须显式补映射后走真参与路径。
    """
    return {'未分类玩法': (
        False,
        'family_of(%r)=%r 未覆盖；请把 %s 加入 FUN/AGG/SINGLES 及通道映射'
        % (code, family, code))}, []


def family_of(code):
    for fam, group in (('lottery', LOTTERY), ('winning', WINNING), ('fun', FUN), ('agg', AGG),
                       ('single', SINGLES), ('flow', FLOW)):
        if code in group:
            return fam


def main():
    from playwright.sync_api import sync_playwright
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    min_free = float(sys.argv[sys.argv.index('--min-free-pct') + 1]) if '--min-free-pct' in sys.argv else 15
    if '--min-free-pct' in sys.argv:
        args = [a for a in args if a != sys.argv[sys.argv.index('--min-free-pct') + 1]]
    codes = [c for c in (args or ALL)]
    bad = [c for c in codes if c not in ALL]
    if bad:
        print('未知玩法:', bad); return 2
    os.makedirs(EVID, exist_ok=True)
    tmp, _ = rk.clone_root()
    seed(tmp)
    port = rk.free_port(); base = 'http://127.0.0.1:%d' % port
    assert port != 18437
    admin_token = secrets.token_urlsafe(16)
    proc, log = rk.spawn(tmp, port, {'SESSIONHD_ADMIN_TOKEN': admin_token})
    table = []
    stopped = None
    try:
        assert rk.wait_http(base, '/m/setup', 90), '起服失败 %s' % log
        ctx = Ctx(tmp, base, port)
        ctx.admin_token = admin_token
        with sync_playwright() as p:
            for code in codes:
                free = mem_free_pct()
                if 0 <= free < min_free:
                    stopped = '%s 前系统可用内存 %.0f%% < %.0f%%，暂停' % (code, free, min_free)
                    print('!!', stopped); break
                fam = family_of(code)
                t0 = time.time()
                for attempt in (1, 2):
                    try:
                        if code == 'lotdraw':
                            res, notes = run_lotdraw(p, ctx)
                        elif code == 'welfare':
                            res, notes = run_welfare(p, ctx)
                        elif fam in ('lottery', 'winning'):
                            res, notes = run_round_game(p, ctx, code, fam)
                        elif code == 'signin':
                            res, notes = run_signin(p, ctx)
                        elif code == 'wall':
                            res, notes = run_wall(p, ctx)
                        elif code == 'eliminate':
                            res, notes = run_eliminate(p, ctx)
                        elif fam == 'fun':
                            res, notes = run_game(p, ctx, code)
                        elif fam == 'agg':
                            res, notes = run_agg(p, ctx, code)
                        elif fam == 'single':
                            res, notes = run_single(p, ctx, code)
                        else:
                            res, notes = run_unverifiable(p, ctx, code, fam)
                        break
                    except Exception as e:
                        if _env_killed(e) and attempt == 1:
                            print('  ! %s 浏览器被杀，按内存问题重跑一次' % code); continue
                        key = '环境中断' if _env_killed(e) else '脚本异常'
                        res, notes = {key: (False, repr(e)[:300])}, []
                        break
                ok = bool(res) and all(v[0] for v in res.values())
                table.append((code, fam, ok, res, notes))
                print('\n== %s [%s] %s  (%.0fs, 开跑前可用内存 %.0f%%)' % (code, fam, 'PASS' if ok else 'FAIL',
                                                                    time.time() - t0, free))
                for k, (v, note) in res.items():
                    print('  %s %s  %s' % ('✓' if v else '✗', k, note))
                for n in notes:
                    print('  · ' + str(n)[:300])
                sys.stdout.flush()
    finally:
        rk.stop(proc)
        print('\ntmp', tmp, 'log', log)
    print('\n玩法        族        结果  未过项')
    for code, fam, ok, res, _n in table:
        miss = [k.split(' ')[0] for k, v in res.items() if not v[0]]
        print('%-11s %-9s %-5s %s' % (code, fam, 'PASS' if ok else 'FAIL', ','.join(miss)))
    n = sum(1 for t in table if t[2])
    n_unv = sum(1 for _c, _f, _o, res, _nt in table
                for k in res if ('不可验' in k or '未分类' in k))
    print('GAMES-E2E：%d/%d 真参与通过 · 不可验/未分类 %d'
          % (n, len(codes), n_unv))
    if stopped:
        print('未跑完：', stopped)
    with open(os.path.join(EVID, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump([{'code': c, 'family': fa, 'ok': o, 'checks': {k: [v[0], str(v[1])] for k, v in r.items()},
                    'notes': [str(x) for x in nt]} for c, fa, o, r, nt in table], f, ensure_ascii=False, indent=1)
    return 0 if n == len(codes) and not stopped else 1


if __name__ == '__main__':
    sys.exit(main())
