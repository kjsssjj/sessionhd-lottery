# -*- coding: utf-8 -*-
"""route_render.py — 逐路由真渲染校验（一处实现）。

迁移说明（2026-12-06）：原 `scripts/verify_routes.py` 的 discover_routes
被 audit_guest_pages 消费（脚本当模块）。实现迁入本文件；
原脚本变 CLI shim 并 re-export。

原脚本的能力说明（迁前原文，未改一字）：

verify_routes.py — 逐个渲染本地复刻各端的路由，查「有没有真的画出来」。

为什么需要
----------
字节保真只证明「文件一样」，不证明「路由跑得起来」。各端路由各自的 chunk/组件
是否都在本地、依赖的图片是否都能取到 —— 只有真渲染一次才知道。

判据（每条路由）
  · 页面容器存在且有内容（body.innerText 非空）
  · 无**真** JS 错误（error 事件）—— promise rejection 只记警告，不算失败
    （各端在本地 mock 下接口/WS 失败很常见，线上同理；算失败会 100% 误报）
  · 无破图（img.complete && naturalWidth===0）
  · 原站产物**自身**缺陷（KNOWN_PAGE_SELF_DEFECTS）逐条带证放行：只对该
    app+route 生效、该类错误**每条**都必须匹配、被放行原文记入结果 noise
    字段 —— 永不静默吞掉，出现任何新错误一律照常判失败

★ 必须每条硬重载（about:blank → goto → reload）：
  goto 到只差 hash 的 URL 属**同文档导航**，浏览器不会重新加载，Vue 也不重挂，
  第一条之后会全变空白。

用法:
    python3 scripts/verify_routes.py --app screen
    python3 scripts/verify_routes.py --app clientapp --limit 20
    python3 scripts/verify_routes.py --app all --wait 5
"""

import argparse
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL = 'http://127.0.0.1:18437'

# 各端入口（本地路径）与「路由 hash 前缀」约定
ENTRY = {
    'admin':     '/admin/index.html#',
    'client':    '/client/index.html#',
    'clientapp': '/clientapp/index.html#',
    'webapps':   '/webapps/index.html#',
    'screen':    '/screen/index.html#',
}

HOOK = """(() => {
  if (window.__verr) return;
  window.__verr = [];      // 真 JS 错误（error 事件）
  window.__rej = [];       // promise rejection（多为接口/WS 失败，不算致命）
  window.__bad = [];       // 破图
  window.__failed = [];    // 4xx/5xx 的**接口**请求（静态资源另算）
  window.addEventListener('error', e => window.__verr.push(String(e.message||e.type)));
  window.addEventListener('unhandledrejection', e => {
    let r = e.reason;
    try { r = (r && (r.message || r.msg || r.statusText)) || JSON.stringify(r); } catch (_) { r = String(r); }
    window.__rej.push(String(r).slice(0, 120));
  });
  const _collect = () => {
    document.querySelectorAll('img').forEach(i => {
      // ★ 必须用 getAttribute('src') 判空，**不能用 i.src**：
      //   <img src=""> 时，i.src（解析后的属性）会返回**文档 URL**（即 .../index.html），
      //   非空，于是躲过 i.src 守卫；而 complete===true、naturalWidth===0，
      //   就被 MutationObserver 持续扫描误判成「破图 …/index.html」。
      //   这正是 screen 端 43 条路由全线报「破图 1: index.html」的原因。
      const s = i.getAttribute('src');
      if (s && i.complete && i.naturalWidth === 0 && !window.__bad.includes(s)) window.__bad.push(s);
    });
  };
  const _start = () => {
    try { new MutationObserver(_collect).observe(document.documentElement, {childList:true, subtree:true}); } catch (e) {}
    _collect();
  };
  if (document.documentElement) _start();
  else document.addEventListener('DOMContentLoaded', _start);
  document.addEventListener('load', _collect, true);
  const _of = window.fetch;
  window.fetch = function(...a) {
    const u = (typeof a[0] === 'string') ? a[0] : (a[0] && a[0].url) || '';
    return _of.apply(this, a).then(r => {
      if (r.status >= 400 && !/\\/(js|css|img|fonts|cdn-)/.test(u)) window.__failed.push(r.status + ' ' + u);
      return r;
    });
  };
})()"""


# 原站前端产物**自身**的缺陷白名单（与复刻无关：本地跑的就是原站同一份 JS）。
# 放行条件极窄：
#   1) 只对列出的 app + route + 类别（errs/failed）生效；
#   2) 该类**每一条**都必须匹配 pattern —— 出现任何新错误一律照常判失败；
#   3) 被放行的原文仍写入 rec['noise']，不吞掉。
# 每条必须带可复核证据（chunk:line / 线上实测），否则不许进表。
KNOWN_PAGE_SELF_DEFECTS = [
    {
        'app': 'clientapp', 'route': '/pages/other/faq', 'kind': 'errs',
        'pattern': r'changedTouches is not iterable',
        'reason': ('页面 onMounted 自动连续 dispatchEvent(new MouseEvent('
                   'touchstart/touchmove/touchend))（chunk-10534f3c 1:3576 起）；'
                   'MouseEvent 无 changedTouches 属性，Vant 处理器迭代即崩。'
                   '真实触摸事件自带 changedTouches，不受影响。'),
    },
    {
        'app': 'webapps', 'route': '/pages/brand/tapho', 'kind': 'failed',
        'pattern': r'^404\s*$',
        'reason': ('页面自身 fetch(undefined)（URL 为空串，实际落到 /webapps/undefined）；'
                   '线上 curl 实测 https://client.sessionhd.com/webapps/undefined = 404，'
                   '线上同款。serve_shim 明确要求此处必须真 404（回 200 会让 '
                   'decodeAudioData / signin3d 报错）。'),
    },
    {
        'app': 'webapps', 'route': '/pages/other/rush', 'kind': 'failed',
        'pattern': r'^404\s*$',
        'reason': ('页面音频播放器 chunk-d7692b42 `_loadBuffer(t)`（1:1323 附近）：'
                   '音频字典只有 shake/success/failed/coin-shake 四键，页面传入字典外键 '
                   '→ `t=e[t]` 为 undefined → fetch(undefined) → /webapps/undefined = 404 '
                   '（2026-12-10 运行时栈+URL 实抓）。与 tapho 同款原站产物缺陷，'
                   '同 URL 线上亦 404；页面主流程不受影响（#app 正常挂载 1572B）。'),
    },
]


def _split_self_defects(app, route, kind, items):
    """按白名单拆 (真问题, 原站自身缺陷噪声)。items 非空且全匹配才放行。"""
    for rule in KNOWN_PAGE_SELF_DEFECTS:
        if rule['app'] == app and rule['route'] == route and rule['kind'] == kind:
            noise = [x for x in items if re.search(rule['pattern'], str(x))]
            if items and len(noise) == len(items):
                return [], noise
    return items, []


def discover_routes(app):
    """从该端的构建产物里抽 path:'/xxx' —— 与线上一致的那份真路由表。

    ★ 目录名各端不同：client/clientapp/webapps/screen 用 `js/`，
      **admin（Vite）用 `assets/`** —— 只扫 js/ 会让 admin 永远抽到 0 条。
    """
    routes = set()
    pat = re.compile(r'path:\s*[`\'"](/[a-zA-Z0-9_/\-:]{1,60})[`\'"]')
    for sub in ('js', 'assets', 'static'):
        for f in glob.glob(f'{ROOT}/output/{app}/{sub}/**/*.js', recursive=True):
            try:
                s = open(f, encoding='utf-8', errors='replace').read()
            except OSError:
                continue
            for m in pat.finditer(s):
                routes.add(m.group(1))
    # 去掉纯目录占位
    return sorted(r for r in routes if r not in ('/pages', '/pages/'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--app', default='screen',
                    help='admin/client/clientapp/webapps/screen/all')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--only', default='')
    ap.add_argument('--wait', type=float, default=4.0)
    ap.add_argument('--check', action='store_true',
                    help='只读校验 data/real/routes_render.json 的四数格式与不变量')
    a = ap.parse_args()
    if a.check:
        return check_report()

    apps = list(ENTRY) if a.app == 'all' else [a.app]
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    br = pw.chromium.connect_over_cdp('http://127.0.0.1:9222')
    ctx = br.contexts[0] if br.contexts else br.new_context()
    page = ctx.new_page()
    page.add_init_script(HOOK)

    summary = {}
    for app in apps:
        all_routes = discover_routes(app)
        routes = all_routes
        if a.only:
            want = {x.strip() for x in a.only.split(',') if x.strip()}
            routes = [r for r in routes if r.lstrip('/') in want or r in want]
        if a.limit:
            routes = routes[:a.limit]
        print(f"\n════ {app}（声明 {len(all_routes)} 条 · 本次选中 {len(routes)} 条）════")
        out = []
        for r in routes:
            # read/rendered/interactive 三态各自独立记，永不相加：
            #   read        真打开并读到页面状态（goto/reload/evaluate 都成功）
            #   rendered    挂载且有内容（#app 字节数或 canvas）
            #   interactive 点过交互并断言结果 —— 本脚本不点，永远为 False
            rec = {'app': app, 'route': r, 'read': False, 'rendered': False,
                   'interactive': False, 'ok': False, 'why': ''}
            try:
                page.goto('about:blank', wait_until='commit', timeout=15000)
                page.goto(f'{LOCAL}{ENTRY[app]}{r}', wait_until='domcontentloaded', timeout=45000)
                page.reload(wait_until='domcontentloaded', timeout=45000)
                page.wait_for_timeout(int(a.wait * 1000))
                txt = (page.inner_text('body') or '').strip()
                errs = page.evaluate('window.__verr || []')
                errs, err_noise = _split_self_defects(app, r, 'errs', errs)
                rej = page.evaluate('window.__rej || []')
                bad = page.evaluate('window.__bad || []')
                failed = page.evaluate('window.__failed || []')
                failed, fail_noise = _split_self_defects(app, r, 'failed', failed)
                noise = err_noise + fail_noise
                if noise:
                    rec['noise'] = noise
                canv = page.eval_on_selector_all('canvas', 'e => e.length')
                # ★ 「挂载成功」的正确判据是 #app 里真渲染出了东西，**不是 body 有没有文字**。
                #   很多玩法页在「游戏未开始」时 body 就是空的（只有 canvas / 等待态），
                #   拿 body 文字当判据会把正常页全判成空白。
                mount = page.evaluate("""() => {
                    const a = document.querySelector('#app') || document.querySelector('.app');
                    return a ? a.innerHTML.length : 0;
                }""")
                rec['read'] = True   # 走到了这一步 = 页面状态已真读到
                if errs:
                    rec['why'] = f"JS错误 {len(errs)}: {errs[0][:60]}"
                elif bad:
                    rec['why'] = f"破图 {len(bad)}: {bad[0].split('/')[-1]}"
                elif failed:
                    rec['why'] = f"请求失败 {len(failed)}: {failed[0][:56]}"
                elif mount < 200 and canv == 0:
                    rec['why'] = f'未挂载 (#app={mount} 字节, 无 canvas)'
                else:
                    rec['ok'] = True
                    rec['rendered'] = True
                    rec['why'] = f"ok (#app {mount}B, 文字{len(txt)}, canvas {canv})"
                    if noise:
                        rec['why'] += f" +原站自检噪声{len(noise)}"
                    if rej:
                        rec['warn'] = f"{len(rej)} 个 rejection（非致命）"
                        rec['why'] += f" ⚠{len(rej)}rej"
            except Exception as e:
                rec['why'] = f'{type(e).__name__}: {str(e)[:70]}'
            out.append(rec)
            print(f"  {'✅' if rec['ok'] else '❌'} {r:<38} {rec['why'][:76]}")
        ok = sum(1 for x in out if x['ok'])
        rn = sum(1 for x in out if x['read'])
        iv = sum(1 for x in out if x['interactive'])
        summary[app] = {'declared': len(all_routes), 'selected': len(routes),
                        'read': rn, 'rendered': ok, 'interactive': iv,
                        # 旧消费方兼容别名：total=本次选中，ok=渲染通过
                        'total': len(routes), 'ok': ok, 'results': out}
        print(f"  → {app}: 声明 {len(all_routes)} · 选中 {len(routes)} · "
              f"读到 {rn} · 渲染 {ok} · 交互 {iv}")

    print("\n════ 汇总（四数各自独立，永不相加）════")
    agg = {k: sum(v[k] for v in summary.values())
           for k in ('declared', 'selected', 'read', 'rendered', 'interactive')}
    for k, v in summary.items():
        print(f"  {k:<11} 声明 {v['declared']:>3} · 选中 {v['selected']:>3} · "
              f"读到 {v['read']:>3} · 渲染 {v['rendered']:>3} · 交互 {v['interactive']:>3}")
    print(f"  {'合计':<10} 声明 {agg['declared']:>3} · 选中 {agg['selected']:>3} · "
          f"读到 {agg['read']:>3} · 渲染 {agg['rendered']:>3} · 交互 {agg['interactive']:>3}")
    payload = {
        'schema': 2,
        'explain': '四数各自独立、永不相加：declared 产物里的声明路由 · selected 本次真去打开的 · '
                   'read 真读到页面状态的 · rendered 挂载有内容的 · interactive 点过交互并断言的（本脚本不点，恒 0；'
                   '交互等价在 A10/A12/e2e 判据层）。旧键 total/ok 只是 selected/rendered 的别名。',
        'partial': bool(a.only or a.limit),
        'summary': summary,
        **agg,
        'total': agg['selected'], 'ok': agg['rendered'],   # 兼容旧消费方
    }
    # 部分跑（--only/--limit）写单独文件，不覆盖全量报告
    name = 'routes_render_partial.json' if payload['partial'] else 'routes_render.json'
    dst = f'{ROOT}/data/real/{name}'
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    json.dump(payload, open(dst, 'w'), ensure_ascii=False, indent=2)
    print(f"报告已存 {dst}")
    try:
        page.close()
    except Exception:
        pass
    br.close()
    pw.stop()
    return 0 if agg['rendered'] == agg['selected'] else 1


def check_report(path=None):
    """校验报告四数格式与不变量（可失败，不是意见）。

    判据：schema==2 且 declared >= selected >= read >= rendered >= interactive；
    反例：旧格式 {total,ok} 只有一个数 → schema 缺失，直接红。
    """
    path = path or f'{ROOT}/data/real/routes_render.json'
    try:
        d = json.load(open(path, encoding='utf-8'))
    except Exception as e:
        print(f'  ✗ 读不到 {path}: {e}')
        return 1
    need = ('declared', 'selected', 'read', 'rendered', 'interactive')
    bad = 0
    if d.get('schema') != 2:
        print(f"  ✗ schema={d.get('schema')}（旧格式无法表达「没真跑」——先重跑生成器）")
        return 1
    vals = [int(d.get(k) or 0) for k in need]
    for k, v in zip(need, vals):
        print(f'  · {k:<11} {v}')
    ok = all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))
    print(('  ✓ ' if ok else '  ✗ ') + '不变量 declared>=selected>=read>=rendered>=interactive：%s'
          % ok)
    bad += 0 if ok else 1
    partial = bool(d.get('partial'))
    print('  · partial=%s（部分跑的报告不能当全量覆盖）' % partial)
    print('=== CHECK：%d/2 ===' % (2 - bad))
    return 0 if not bad else 1

