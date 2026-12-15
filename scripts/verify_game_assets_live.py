#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_game_assets_live.py — 游戏素材库「大屏真生效」验收（ASSETS-LIVE）。

问题：/game-assets/<game> 能上传、能保存，但原站大屏页从不读取 → 用户换了
背景/音乐，大屏毫无变化。修法见 game_assets.material_overrides（接入原站
`/m/materials` 的 customPatternList 覆盖层）。

本脚本：临时根真服务（一次性管理口令）+ Playwright headless，对每个游戏：
  A1 上传背景图 + 背景音乐并保存 → 打开 /screen/#/<game>：
     materials.screen_bg.src / screen_bgm.src 指向刚上传的文件（页面真读到了）
  A2 页面 DOM 里背景元素（img/video）的地址 = 上传文件（真渲染到画面上）
  A3 恢复默认（reset）后重开：materials 不再指向上传文件（可撤销）
  A4 全程无未捕获 JS 异常
打印 `ASSETS-LIVE：N/M`；退出码 0=全过 1=有失败 2=起服失败。

用法：
    python3 scripts/verify_game_assets_live.py              # 全部游戏
    python3 scripts/verify_game_assets_live.py lamp money   # 指定游戏
    python3 scripts/verify_game_assets_live.py --archive    # 带 data/decrypted 图案存档（本机现状）
"""
from __future__ import annotations

import os
import secrets
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "capability"))

import runtime_kit as rk                      # noqa: E402

PNG = os.path.join(ROOT, "output", "screen", "cdn-res", "yjhdv3", "20241218",
                   "8159d39e82e54839b3d5654aa2fa4100.png")
MP3 = os.path.join(ROOT, "data", "material_cache", "609.mp3")

# 建轮接口（与 e2e_lottery_all / game_family 同一条后台写路径）：大屏只有在
# 该玩法有轮次时才会走 initPatternMaterial → GET /m/materials 取素材。
# ★ eliminate 特例（2026-12-11 实测）：`7c33b2e` 起 eliminate 大屏只消费
#   子玩法 `_e` 轮次（`ws_extra._eliminate_subrounds` 注释：subHudongCode =
#   轮次.category，屏幕据此切子局）；建 category='eliminate' 轮次时
#   `frame.eliminate.list` 仍回空数组 → 页面不取素材（A19 稳定红）。
#   故建第一个组合子项 `energybar_e` 轮次（POST /m/activity/game/energybars_e）。
_ELIM_SUB = '/m/activity/game/energybars_e'
_WIN = ('rain', 'dice', 'scratch', 'voice', 'hunter', 'scan', 'firework', 'shake')
_LOT = {'lamp': 'lamps', 'avatar': 'avatars', 'name': 'names', 'tiger': 'tigers',
        'listdraw': 'listdraw/texts', 'seatdraw': 'listdraw/seats',
        'danmaku': 'danmakus', 'tornado': 'tornados', 'three': 'threes',
        'single': 'singles', 'photodraw': 'photodraws', 'blessdraw': 'blessdraws',
        'lotdraw': 'lotdraws', 'welfare': 'welfares', 'ticketdraw': 'ticketdraws'}
_GAME_RAW = ('points', 'ranking', 'eliminate', 'sing', 'answer', 'ccard')
_GAME = ('energybar', 'horizontal', 'vertical', 'money', 'lrclick', 'lrslide',
         'circletouch', 'hecombine', 'tugofwar', 'boomy', 'lightup', 'shoot',
         'slice', 'beat', 'jumping', 'puzzle', 'rhythm', 'sport', 'cornucopia')


def round_path(game):
    if game == 'eliminate':
        return _ELIM_SUB
    if game in _WIN:
        return '/m/activity/winning/%ss' % game
    if game in _LOT:
        return '/m/activity/lottery/' + _LOT[game]
    if game in _GAME_RAW:
        return '/m/activity/game/' + game
    if game in _GAME:
        return '/m/activity/game/%ss' % game
    return None


def round_payload(game):
    return {'name': 'ASSET-%s' % game, 'display': '1', 'duration': 0,
            'odds': 1, 'maxDrawCount': 1, 'repeatDraw': '2', 'num': 2,
            'winningPrizeList': [{'type': 'other', 'prizeName': '素材验收奖',
                                  'image': '', 'num': 2}]}


sys.path.insert(0, os.path.join(ROOT, "server"))
from game_catalog import LIVE_BG, LIVE_BGM          # noqa: E402

RAW = {}


ARCHIVE = "--archive" in sys.argv
from game_assets import _NEEDS_ARCHIVE                # noqa: E402


def live_bg_pre(game):
    return game in LIVE_BG and (ARCHIVE or game not in _NEEDS_ARCHIVE)


def live_bgm_pre(game):
    return game in LIVE_BGM and (ARCHIVE or game not in _NEEDS_ARCHIVE)


PROBE = """() => {
  const app = document.querySelector('#app');
  const r = app && app.__vue__ && app.__vue__.$route;
  let c = null;
  try { c = r.matched[r.matched.length-1].instances.default; } catch (e) {}
  const m = (c && c.materials) || {};
  const pick = k => (m[k] && typeof m[k].src === 'string') ? m[k].src : '';
  const media = [...document.querySelectorAll('img,video,source')]
      .map(e => e.currentSrc || e.src || '').filter(Boolean);
  const bgs = [...document.querySelectorAll('*')].slice(0, 4000)
      .map(e => getComputedStyle(e).backgroundImage).filter(v => v && v !== 'none');
  const res = performance.getEntriesByType('resource').map(e => e.name);
  return {res, bg: pick('screen_bg'), bgSuffix: (m.screen_bg || {}).suffix || '',
          bgm: pick('screen_bgm'), media, bgs, hasMaterials: !!c && !!c.materials};
}"""


def main(argv) -> int:
    from playwright.sync_api import sync_playwright

    archive = "--archive" in argv
    argv = [a for a in argv if not a.startswith("--")]
    token = secrets.token_urlsafe(24)
    tmp, _k = rk.clone_root()
    if archive:
        # 有图案存档模式（本机现状）：真拷贝 data/decrypted（不入库，只读档）
        shutil.copytree(os.path.join(ROOT, "data", "decrypted"),
                        os.path.join(tmp, "data", "decrypted"))
    port = rk.free_port()
    base = "http://127.0.0.1:%d" % port
    proc, log = rk.spawn(tmp, port, {"SESSIONHD_ADMIN_TOKEN": token})
    hdr = {"X-Admin-Token": token}
    results = []
    try:
        if not rk.wait_http(base, "/m/setup", 60):
            print("✗ 起服失败，日志：%s" % log)
            return 2
        with open(PNG, "rb") as f:
            png = f.read()
        with open(MP3, "rb") as f:
            mp3 = f.read()
        with sync_playwright() as p:
            # 现场大屏是主持人点过的页面（有用户手势）→ 放开自动播放，才测得到背景音乐
            browser = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            ctx = browser.new_context(viewport={"width": 1280, "height": 720})
            api = ctx.request
            games = [g["id"] for g in
                     api.get(base + "/game-assets/catalog").json()["games"]]
            if argv:
                games = [g for g in games if g in argv]
            print("== ASSETS-LIVE（%d 个游戏 · %s · 临时根 %s）"
                  % (len(games), "有图案存档" if archive else "空库（全新部署）", base))
            for game in games:
                up = {}
                for slot, name, data, mime in (
                        ("backgroundImage", "bg.png", png, "image/png"),
                        ("music", "bgm.mp3", mp3, "audio/mpeg")):
                    r = api.post(base + "/game-assets/%s/assets" % game, headers=hdr,
                                 multipart={"slot": slot,
                                            "file": {"name": name, "mimeType": mime,
                                                     "buffer": data}})
                    up[slot] = (r.json() or {}).get("url", "") if r.ok else ""
                r = api.post(base + "/game-assets/%s/config" % game, headers=hdr,
                             data={"settings": {"backgroundImage": up["backgroundImage"],
                                                "music": up["music"]}})
                saved = r.ok
                rp = round_path(game)
                if rp:
                    api.post(base + rp, headers=hdr, data=round_payload(game))
                page = ctx.new_page()
                errors = []
                mat_reqs = []
                page.on("pageerror", lambda e: errors.append(str(e)[:140]))
                all_reqs = []
                page.on("request", lambda q: (all_reqs.append(q.url),
                        mat_reqs.append(q.url) if "/m/materials" in q.url else None))
                page.goto(base + "/screen/index.html#/" + game)
                page.wait_for_timeout(4500)
                on = page.evaluate(PROBE)
                page.close()
                bg_name = up["backgroundImage"].rsplit("/", 1)[-1] or "\0"
                bgm_name = up["music"].rsplit("/", 1)[-1] or "\0"
                a1 = saved and ((not live_bg_pre(game)) or on["bg"].endswith(bg_name)) \
                    and ((not live_bgm_pre(game)) or on["bgm"].endswith(bgm_name))
                bg_drawn = (any(bg_name in u for u in on["media"])
                            or any(bg_name in b for b in on["bgs"]))
                bgm_loaded = any(bgm_name in u for u in on["res"] + all_reqs)
                live_bg = live_bg_pre(game)
                live_bgm = live_bgm_pre(game)
                # A2：声明「大屏生效」的素材位必须真渲染/真加载；声明不生效的
                # 不得被注入（防止对画布玩法注入导致报错，见 slice）
                a2 = ((bg_drawn if live_bg else bg_name not in on["bg"])
                      and (bgm_loaded if live_bgm else bgm_name not in on["bgm"]))
                api.post(base + "/game-assets/%s/reset" % game, headers=hdr, data={})
                page = ctx.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)[:140]))
                page.goto(base + "/screen/index.html#/" + game)
                page.wait_for_timeout(3500)
                off = page.evaluate(PROBE)
                page.close()
                a3 = (bg_name not in off["bg"]) and (bgm_name not in off["bgm"])
                a4 = not errors
                ok = a1 and a2 and a3 and a4
                results.append((game, ok, bool(mat_reqs)))
                RAW[game] = (bg_drawn, bgm_loaded)
                print("%s %-12s A1=%s A2=%s(背景渲染=%s 音乐加载=%s) A3=%s A4=%s%s%s"
                      % ("✓" if ok else "✗", game, "✓" if a1 else "✗", "✓" if a2 else "✗",
                         "✓" if bg_drawn else "·", "✓" if bgm_loaded else "·",
                         "✓" if a3 else "✗", "✓" if a4 else "✗",
                         "" if mat_reqs else "  (页面未请求 /m/materials：%s)"
                         % ("无建轮接口/未配置" if not rp else "建轮后仍未取素材"),
                         "" if a4 else "  异常：" + " | ".join(errors[:2])))
            browser.close()
    finally:
        rk.stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n实测（不看声明）：背景真渲染 %s" % sorted(g for g, v in RAW.items() if v[0]))
    print("实测（不看声明）：音乐真加载 %s" % sorted(g for g, v in RAW.items() if v[1]))
    passed = sum(1 for _g, ok, _m in results if ok)
    print("\nASSETS-LIVE：%d/%d" % (passed, len(results)))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
