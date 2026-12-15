#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SCREEN-51：51 个玩法大屏页逐页打开，三通道无 JS 契约错误（headless）。

三通道（任一命中即 FAIL）——页面把错误吞进 toast/UI 时 pageerror 不触发：
  1) pageerror 事件
  2) console.error 消息
  3) 页面可见文本含错误特征（TypeError|Cannot read|is not a function|Uncaught）

判据：51 页全部 PASS -> `SCREEN-51：51/51 通过` 且退出码 0。
反例：12-11 修前 ranking 合成配置缺失 -> toast `TypeError ... reading 'category'`，
      pageerror 不触发；旧判据只看 `text_len>0` 被底栏文字骗过（假绿）。
      负例自证：`--selftest` 构造五态（pageerror / console.error / 文本 TypeError /
      导航异常 / 干净页）——任一坏样本必须判红。

用法：
  env -u PYTHONPATH -u VIRTUAL_ENV python3 scripts/verify_screen_51.py
  ... --only ranking            # 单页复跑（负例/定位）
  ... --base http://127.0.0.1:5222
  ... --selftest                # 只跑判定纯函数构造用例

退出码：0 全 PASS · 1 有 FAIL · 2 环境不可用（服务/playwright/未知 code）
"""
import argparse
import os
import re
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PORT = os.environ.get("SESSIONHD_PORT", "18437")
DEFAULT_BASE = "http://127.0.0.1:%s" % DEFAULT_PORT
SHOT_ROOT = os.path.join(ROOT, "output", "evidence", "screen-open")

CODES = (
    "answer avatar beat blessdraw boomy ccard circletouch cornucopia danmaku "
    "dice eliminate energybar firework hecombine horizontal hunter jumping lamp "
    "lightup listdraw lotdraw lrclick lrslide money name photodraw points puzzle "
    "rain ranking rhythm scan scratch seatdraw shake shoot sing single slice "
    "sport three ticketdraw tiger tornado tugofwar vertical voice welfare "
    "box lucky pachinko"
).split()

ERR_RE = re.compile(r"TypeError|Cannot read|is not a function|Uncaught", re.I)

assert len(CODES) == 51, "清单应为 51，实际 %d" % len(CODES)


def judge_page(errs, text):
    """纯函数：三通道错误判定。返回 (ok, detail)；--selftest 与真跑共用。"""
    if errs:
        return False, "; ".join(str(e) for e in errs[:2])
    m = ERR_RE.search(text or "")
    if m:
        frag = (text or "")[max(0, m.start() - 30):m.end() + 80]
        return False, "页面错误文本: ...%s..." % frag.replace("\n", " ")
    return True, ""


def _selftest():
    cases = [
        ("clean", [], "主页 签到 抽奖", True),
        ("pageerror", ["pageerror: x"], "", False),
        ("console-error", ["console.error: y"], "", False),
        ("text-typeerror", [], "弹窗 TypeError: Cannot read properties", False),
        ("text-is-not-fn", [], "t.forEach is not a function", False),
        ("chinese-only", [], "正常页面 无英文错误", True),
    ]
    bad = 0
    for name, errs, text, want in cases:
        ok, detail = judge_page(errs, text)
        print("%s %-16s ok=%-5s %s" % (
            "PASS" if ok == want else "FAIL", name, ok, detail[:80]))
        bad += 0 if ok == want else 1
    print("SELFTEST：%d/%d" % (len(cases) - bad, len(cases)))
    return 0 if not bad else 1


def reachable(base):
    try:
        with urllib.request.urlopen(base + "/screen/index.html", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE,
                    help="服务根（默认 %s）" % DEFAULT_BASE)
    ap.add_argument("--only", default="",
                    help="逗号分隔的玩法子集（负例自证/定位，如 ranking）")
    ap.add_argument("--shots", default=os.path.join(
        SHOT_ROOT, "verify-51-%s" % time.strftime("%Y%m%d-%H%M%S")),
        help="截图目录（默认带时间戳，不覆盖既有基线）")
    ap.add_argument("--selftest", action="store_true",
                    help="只跑判定纯函数的构造用例（不起浏览器）")
    args = ap.parse_args()

    if args.selftest:
        return _selftest()

    todo = CODES
    if args.only:
        want = {s.strip() for s in args.only.split(",") if s.strip()}
        bad = want - set(CODES)
        if bad:
            print("✗ 未知玩法: %s" % ", ".join(sorted(bad)))
            return 2
        todo = [c for c in CODES if c in want]

    if not reachable(args.base):
        print("✗ 服务不可达: %s/screen/index.html" % args.base)
        return 2

    from playwright.sync_api import sync_playwright

    os.makedirs(args.shots, exist_ok=True)
    base = args.base + "/screen/index.html#/%s"
    fails = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        for code in todo:
            errs = []
            pg = b.new_page(viewport={"width": 1600, "height": 900})
            pg.on("pageerror", lambda e: errs.append("pageerror: %s" % e))
            pg.on("console",
                  lambda m: errs.append("console.error: %s" % m.text)
                  if m.type == "error" else None)
            try:
                pg.goto(base % code, wait_until="load", timeout=20000)
                pg.wait_for_timeout(2500)
                txt = pg.evaluate("document.body.innerText") or ""
                ok, detail = judge_page(errs, txt)
                if not ok:
                    errs = errs or [detail]
                pg.screenshot(path=os.path.join(args.shots,
                                                "verify-%s.png" % code))
            except Exception as e:
                errs.append("导航异常: %s" % str(e)[:200])
            status = "PASS" if not errs else "FAIL"
            if errs:
                fails.append((code, errs))
            print("%s %-12s errors=%d" % (status, code, len(errs)))
            for e in errs[:4]:
                print("      ", e[:220])
            pg.close()
        b.close()

    total = len(todo)
    passed = total - len(fails)
    print("\n合计 %d 页  PASS=%d  FAIL=%d" % (total, passed, len(fails)))
    if fails:
        print("FAIL 清单:", ", ".join(c for c, _ in fails))
    print("SCREEN-51：%d/%d 通过" % (passed, total))
    print("截图目录:", os.path.relpath(args.shots, ROOT))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
