#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_admin_games.py — 原站后台逐玩法巡检（ADMIN-GAMES，只读）。

在**原站后台**（/admin/，用户实际配置的地方）逐个打开 53 个玩法的设置页，
看「默认配置」是不是真的摆在那里：
  G1 页面能打开、没有失败文案、接口无 4xx/5xx
  G2 轮次类玩法：列表里 ≥4 个轮次，且**每个轮次都挂了奖品**（按该编辑页实读的
     字段核对）；趣味游戏另须有游戏类型、时长>0、选取名次>0、风格名
     盲盒/弹珠机/幸运100%：奖品 ≥4 且已开启；签到/上墙/积分赛：设置页可打开
  G3 玩法在「互动功能」里是开启状态（/m/setup showStatus=1）
  G4 奖品图片都是本地地址（离线可用，不指向外网）
截图存 output/evidence/admin-games/<玩法>.png；打印 `ADMIN-GAMES：N/53`。

默认打本机常驻服务（口令自动从 capability/live_auth 取）；`--base URL` 可改。
只读：不点保存、不改数据。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "capability"))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, ROOT)

import live_auth                               # noqa: E402

BASE = sys.argv[sys.argv.index("--base") + 1] if "--base" in sys.argv else "http://127.0.0.1:18437"
EVID = os.path.join(ROOT, "output", "evidence", "admin-games")

_WIN = ('rain', 'dice', 'scratch', 'voice', 'hunter', 'scan', 'firework', 'shake')
_LOT = {'lamp': 'lamps', 'avatar': 'avatars', 'name': 'names', 'tiger': 'tigers',
        'listdraw': 'listdraw/texts', 'seatdraw': 'listdraw/seats',
        'danmaku': 'danmakus', 'tornado': 'tornados', 'three': 'threes',
        'single': 'singles', 'photodraw': 'photodraws', 'blessdraw': 'blessdraws',
        'lotdraw': 'lotdraws', 'welfare': 'welfares', 'ticketdraw': 'ticketdraws'}
_GAME_RAW = ('points', 'eliminate', 'sing', 'answer', 'ccard')
_SETTING_ONLY = {'signin': '#/activity/setup/signin', 'wall': '#/activity/chat/wall',
                 'ranking': '#/activity/game/ranking'}
_SINGLES = ('box', 'lucky', 'pachinko')
# 趣味游戏（GameEdit 系编辑页）：除奖品外还要有游戏类型/时长/名次/风格
_GAME_KIND = ('eliminate', 'sing', 'answer', 'ccard', 'energybar', 'horizontal',
              'vertical', 'money', 'lrclick', 'lrslide', 'circletouch', 'hecombine',
              'tugofwar', 'boomy', 'lightup', 'shoot', 'slice', 'beat', 'jumping',
              'puzzle', 'rhythm', 'sport', 'cornucopia')


def admin_route(g):
    if g in _SETTING_ONLY:
        return _SETTING_ONLY[g]
    if g in _WIN:
        return '#/activity/winning/' + g
    if g in _LOT or g in _SINGLES:
        return '#/activity/lottery/' + g
    return '#/activity/game/' + g


def api_path(g):
    if g in _WIN:
        return '/m/activity/winning/%ss' % g
    if g in _LOT:
        return '/m/activity/lottery/' + _LOT[g]
    if g in _GAME_RAW:
        return '/m/activity/game/' + g
    if g in _SETTING_ONLY or g in _SINGLES:
        return None
    return '/m/activity/game/%ss' % g


def _get(path):
    from sxhd import crypto
    raw = urllib.request.urlopen(BASE + path, timeout=20).read().decode()
    try:
        d = json.loads(raw)
    except ValueError:
        d = raw
    if isinstance(d, str):
        d = json.loads(crypto.decrypt_text(d))
    return d


def _rows(path):
    d = _get(path + ('&' if '?' in path else '?') + 'no=1&size=100')
    data = d.get('data') if isinstance(d, dict) else None
    rows = data.get('dataList') if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else []


# 后台各编辑页实际读的奖品字段（GameEdit/AnswerEdit/CcardEdit/PuzzleEdit/Eliminate）
_PAGE_KEY = {'answer': 'answerPrizeList', 'ccard': 'answerPrizeList',
             'puzzle': 'stagePrizeList', 'eliminate': 'eliminatePrizeList'}


def _prizes(r, g=None):
    if g in _GAME_KIND:
        v = r.get(_PAGE_KEY.get(g, 'gamePrizeList'))
        return v if isinstance(v, list) else []
    for k in ('winningPrizeList', 'hudongPrizeList', 'gamePrizeList', 'prizeList'):
        if isinstance(r.get(k), list):
            return r[k]
    return []


def _game_params_ok(r):
    hp = r.get('hudongPattern') if isinstance(r.get('hudongPattern'), dict) else {}
    return bool(r.get('type') and int(r.get('duration') or 0) > 0
                and int(r.get('rankedTop') or 0) > 0 and str(hp.get('name') or '').strip())


def check_data(g):
    """返回 (G2 ok, G4 ok, 说明)。"""
    if g in _SINGLES:
        if g == 'lucky':
            cfg = (_get('/m/activity/lottery/lucky').get('data') or {})
            prizes = cfg.get('luckyPrizeList') or []
        else:
            cfg = (_get('/m/activity/lottery/%s' % g).get('data') or {})
            prizes = _rows('/m/activity/lottery/%s/prizes' % g)
        imgs = [str(p.get('image') or '') for p in prizes]
        ok = len(prizes) >= 4 and str(cfg.get('status')) == '1'
        return ok, all(not i.startswith('http') for i in imgs), '奖品 %d · 开启=%s' % (
            len(prizes), cfg.get('status'))
    path = api_path(g)
    if not path:
        return True, True, '设置页'
    rows = _rows(path)
    empty = [r.get('name') or '(无名)' for r in rows if not _prizes(r, g)
             or (g in _GAME_KIND and not _game_params_ok(r))]
    imgs = [str(p.get('image') or '') for r in rows for p in _prizes(r, g)]
    ext = [i for i in imgs if i.startswith('http')]
    ok = len(rows) >= 4 and not empty
    note = '轮次 %d · 奖品 %d' % (len(rows), sum(len(_prizes(r, g)) for r in rows))
    if empty:
        note += ' · 缺奖品或游戏参数的轮次 %s' % empty[:4]
    if ext:
        note += ' · 外网图 %d' % len(ext)
    return ok, not ext, note


def main() -> int:
    from playwright.sync_api import sync_playwright
    import game_catalog

    live_auth.install()
    setup = _get('/m/setup')
    hl = (setup.get('data') or {}).get('activityHudongList') or []
    shown = {h.get('hudongCode'): str(h.get('showStatus')) == '1' for h in hl}
    only = [a for a in sys.argv[1:] if not a.startswith('--') and a != BASE]
    games = [g for g in game_catalog.GAME_IDS if not only or g in only]
    os.makedirs(EVID, exist_ok=True)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                  http_credentials=live_auth.browser_credentials())
        page = ctx.new_page()
        bad = []
        page.on("response", lambda r: bad.append("%s %s" % (r.status, r.url.split('?')[0][-50:]))
                if r.status >= 400 and ("/m/" in r.url or "/weixin/" in r.url) else None)
        page.goto(BASE + "/admin/", wait_until="networkidle")
        for g in games:
            bad.clear()
            page.goto(BASE + "/admin/" + admin_route(g), wait_until="domcontentloaded")
            page.wait_for_timeout(2200)
            text = page.inner_text("body")
            fail_text = [w for w in ("请求地址出错", "加载失败", "系统异常") if w in text]
            page.screenshot(path=os.path.join(EVID, g + ".png"))
            g1 = not fail_text and not bad
            g2, g4, note = check_data(g)
            g3 = shown.get(g, False)
            ok = g1 and g2 and g3 and g4
            results.append(ok)
            print("%s %-12s G1=%s G2=%s G3=%s G4=%s  %s%s" % (
                "✓" if ok else "✗", g, *("✓" if x else "✗" for x in (g1, g2, g3, g4)), note,
                "" if g1 else "  页面问题：%s" % (fail_text + bad[:3])))
        browser.close()
    n = sum(results)
    print("\nADMIN-GAMES：%d/%d" % (n, len(results)))
    return 0 if n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
