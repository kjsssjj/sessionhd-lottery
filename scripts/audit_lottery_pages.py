#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit_lottery_pages.py — 抽奖/红包奖品 50 条后台路由的页面巡检。

对每条路由记录：
  · badText     页面出现「请求地址出错/加载失败」等失败文案
  · apiFails    /m/、/weixin/ 等接口的 4xx/5xx（真正的接口问题）
  · static404   静态资源/CDN 素材缺失（不算接口失败，单独归类）
  · console     控制台 error
  · rows/inputs/selects  控件数量（判断是否空壳）

产出 output/lottery_page_audit.json；退出码 0 = 无接口失败且无失败文案。
用法：python3 scripts/audit_lottery_pages.py
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = 'http://127.0.0.1:18437/admin/'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
OUT = os.path.join(ROOT, 'output', 'lottery_page_audit.json')

ROUTES = [
    ('红包总榜', '#/activity/winning/overall'),
    ('摇大奖', '#/activity/winning/shake'),
    ('摇大奖-编辑', '#/activity/winning/shake/edit?identify=1'),
    ('红包雨', '#/activity/winning/rain'),
    ('红包雨-编辑', '#/activity/winning/rain/edit?identify=1'),
    ('刮刮乐', '#/activity/winning/scratch'),
    ('刮刮乐-编辑', '#/activity/winning/scratch/edit?identify=1'),
    ('语音夺宝', '#/activity/winning/voice'),
    ('语音夺宝-编辑', '#/activity/winning/voice/edit?identify=1'),
    ('欢乐淘宝', '#/activity/winning/hunter'),
    ('欢乐淘宝-编辑', '#/activity/winning/hunter/edit?identify=1'),
    ('码上有礼', '#/activity/winning/scan'),
    ('码上有礼-编辑', '#/activity/winning/scan/edit?identify=1'),
    ('恭喜发财', '#/activity/winning/firework'),
    ('恭喜发财-编辑', '#/activity/winning/firework/edit?identify=1'),
    ('锦鲤附体', '#/activity/winning/dice'),
    ('锦鲤附体-编辑', '#/activity/winning/dice/edit?identify=1'),
    ('滚动头像', '#/activity/lottery/avatar'),
    ('滚动头像-编辑', '#/activity/lottery/avatar/edit'),
    ('跑马灯', '#/activity/lottery/lamp'),
    ('跑马灯-编辑', '#/activity/lottery/lamp/edit'),
    ('昵称抽奖', '#/activity/lottery/name'),
    ('昵称抽奖-编辑', '#/activity/lottery/name/edit'),
    ('摇奖机', '#/activity/lottery/tiger'),
    ('摇奖机-编辑', '#/activity/lottery/tiger/edit'),
    ('名单抽奖', '#/activity/lottery/listdraw'),
    ('名单抽奖-编辑', '#/activity/lottery/listdraw/edit'),
    ('排座抽奖', '#/activity/lottery/seatdraw'),
    ('排座抽奖-编辑', '#/activity/lottery/seatdraw/edit'),
    ('弹幕抽奖', '#/activity/lottery/danmaku'),
    ('弹幕抽奖-编辑', '#/activity/lottery/danmaku/edit'),
    ('炫光抽奖', '#/activity/lottery/tornado'),
    ('炫光抽奖-编辑', '#/activity/lottery/tornado/edit'),
    ('3D抽奖', '#/activity/lottery/three'),
    ('3D抽奖-编辑', '#/activity/lottery/three/edit'),
    ('经典抽奖', '#/activity/lottery/single'),
    ('经典抽奖-编辑', '#/activity/lottery/single/edit'),
    ('照片抽奖', '#/activity/lottery/photodraw'),
    ('照片抽奖-编辑', '#/activity/lottery/photodraw/edit'),
    ('祝福抽奖', '#/activity/lottery/blessdraw'),
    ('祝福抽奖-编辑', '#/activity/lottery/blessdraw/edit'),
    ('押宝抽奖', '#/activity/lottery/lotdraw'),
    ('押宝抽奖-编辑', '#/activity/lottery/lotdraw/edit'),
    ('福利抽奖', '#/activity/lottery/welfare'),
    ('福利抽奖-编辑', '#/activity/lottery/welfare/edit'),
    ('幸运100%', '#/activity/lottery/lucky'),
    ('奖券抽奖', '#/activity/lottery/ticketdraw'),
    ('奖券抽奖-编辑', '#/activity/lottery/ticketdraw/edit'),
    ('开盲盒', '#/activity/lottery/box'),
    ('弹珠机', '#/activity/lottery/pachinko'),
]

API_HINTS = ('/m/', '/weixin/', '/auth/', '/alone/', '/dictionaries',
             '/clientapp', '/screen', '/verifier')
BAD_WORDS = ('请求地址出错', '加载失败', '请求失败', '网络异常', '系统繁忙', '出错了')
# 主内容区应出现的 UI 标志：列表页有「添加轮次/暂无数据/打开大屏幕」，
# 单例配置页有「保存」。一个都没有才可能是真白屏。
UI_MARKERS = ('保存', '添加轮次', '暂无数据', '打开大屏幕', '重置轮次', '启用')


def is_api(url):
    return any(h in url for h in API_HINTS)


def main():
    results = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, executable_path=CHROME)
        ctx = b.new_context(viewport={'width': 1600, 'height': 1000})
        pg = ctx.new_page()
        cur = {'fails': [], 'errs': []}

        def on_resp(r):
            try:
                if r.status >= 400:
                    cur['fails'].append((r.status, r.url))
            except Exception:
                pass

        pg.on('response', on_resp)
        pg.on('console', lambda m: cur['errs'].append(m.text[:200])
              if m.type == 'error' else None)
        pg.goto(BASE, wait_until='domcontentloaded', timeout=30000)
        pg.wait_for_timeout(4500)

        for name, h in ROUTES:
            cur['fails'].clear()
            cur['errs'].clear()
            pg.evaluate('location.hash=%s' % json.dumps(h))
            pg.wait_for_timeout(2800)
            body = pg.inner_text('body')
            api_fails, static_404, seen = [], [], set()
            for status, url in cur['fails']:
                key = (status, url.split('?')[0])
                if key in seen:
                    continue
                seen.add(key)
                if is_api(url):
                    api_fails.append('%s %s' % (status, url))
                else:
                    static_404.append('%s %s' % (status, url.split('18437')[-1]))
            results.append({
                'name': name, 'hash': h,
                'badText': [w for w in BAD_WORDS if w in body],
                'apiFails': api_fails[:8],
                'static404': static_404[:8],
                'console': cur['errs'][:3],
                # ★ 中后台列表页多为自定义表格，rows=0 属正常；
                #   空壳判定改用「正文 + UI 标志」，这里仅留作参考。
                'rows': pg.eval_on_selector_all('.el-table__row', 'e=>e.length'),
                'inputs': pg.eval_on_selector_all('input', 'e=>e.length'),
                'selects': pg.eval_on_selector_all('.el-select', 'e=>e.length'),
                'uiMarkers': [w for w in UI_MARKERS if w in body],
                'textLen': len(body),
            })
        b.close()

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(results, open(OUT, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)

    bad_text = [r for r in results if r['badText']]
    api_fail = [r for r in results if r['apiFails']]
    static = [r for r in results if r['static404']]
    # 真白屏：正文极短（侧边栏菜单本身约 150 字符，正文字符 <180 即未渲染主内容）
    # ★ 中后台按钮文案存在「保 存」这类插字分词，不能拿关键字当硬条件。
    empty = [r for r in results if r['textLen'] < 180]
    print('巡检路由: %d' % len(results))
    print('失败文案: %d  接口失败: %d  空壳页: %d  有静态 404: %d'
          % (len(bad_text), len(api_fail), len(empty), len(static)))
    for r in bad_text + api_fail + empty:
        print('- %s %s badText=%s api=%s markers=%s'
              % (r['name'], r['hash'], r['badText'],
                 r['apiFails'][:2], r.get('uiMarkers')))
    print('UI 标志页数: %d/%d  （保存/添加轮次/暂无数据/打开大屏幕等）'
          % (len([r for r in results if r['uiMarkers']]), len(results)))
    for r in static[:5]:
        print('  static404: %s -> %s' % (r['name'], r['static404'][0][:110]))
    print('明细:', OUT)
    return 0 if not bad_text and not api_fail else 1


if __name__ == '__main__':
    sys.exit(main())
