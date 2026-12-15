#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jssdk_drill.py — JSSDK 平台渲染 + wx 桩演练（矩阵 G3 · PURPOSE §3 JSSDK 闸门）。

能力 / 判据 / 反例
------------------
能力：`server/jssdk_stub.py` 在**发送时**渲染入口 HTML 的平台模板并注入 wx 桩
  （磁盘产物保持原站字节不动）：
  · meta[name=platform] 的 th:content / <tag th:switch> / <script th:case>
    按 `?platform=`（或微信 UA）只保留匹配平台，其余删除；
  · </head> 前注入 window.wx 桩：config 记 __SESSIONHD_WX_CONFIGURED__=true 并
    异步触发 ready 回调 → 前端 `Kt(...).then(() => mount('#app'))` 正常挂载；
  · SESSIONHD_NO_JSSDK_STUB=1 只关桩、渲染照做（两态自证用）。
判据（JSSDK 4 项，任一失败退 1；起服/浏览器不可用退 2）：
  J1 默认渲染：/clientapp/ 零第三方 SDK 外链、meta 无 content、无 th: 模板残留、
     桩在场；且 /client/ 与 /clientapp/ 默认（普通浏览器）都能挂载。
  J2 平台渲染：?platform=weixin 只剩 jweixin 一条外链、meta content=weixin。
  J3 桩接管：?platform=weixin + 所有外部请求 abort（模拟离线/被墙微信）→
     __SESSIONHD_WX_CONFIGURED__===true、#app 挂载、无 'is not defined'/ReferenceError。
  J4 反例自证：同一请求在 NO_STUB=1 服务上 → 桩不在场、meta 仍渲染为 weixin、
     typeof wx==='undefined'、#app 不挂载、出现 'wx is not defined'。
     两态只差「桩」，证明 J3 的挂载确实是桩带来的，不是别的路径兜底。
反例（修前实测）：clientapp 原样输出 Thymeleaf 模板 → 六个平台的外链全部加载
  （飞书 pc bridge / 抖音 scheme / unload policy 三个 console 报错）；平台=weixin
  且 jweixin 不可达时 wx.config 抛 ReferenceError → Kt 的 Promise 永不 resolve
  → #app 停在 loading（白屏）。selftest 逐项翻反例，任一项不翻红即判据失效。

复用 `capability/deploy_smoke.py` 的临时根工具集（硬链接克隆 + 空 data/）；
浏览器用 playwright chromium headless（AGENTS 要求 headless），外部请求全 abort。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deploy_smoke as ds                    # noqa: E402

PY = sys.executable
JWEIXIN = 'https://res2.wx.qq.com/open/js/jweixin-1.4.0.js'
STUB_MARK = 'data-sessionhd-wx-stub'


# ---------------------------------------------------------------------------
# 判据（纯函数，drill 与 selftest 共用）
# ---------------------------------------------------------------------------

def judge(obs: dict):
    """返回 [(名称, 是否通过, 证据串)]。"""
    d = obs

    j1 = (d.get('default_externals') == 0
          and d.get('default_meta') == ''
          and d.get('default_stub') is True
          and d.get('default_tags') == 0
          and d.get('default_mounted') is True)
    j2 = (d.get('weixin_meta') == 'weixin'
          and (d.get('weixin_externals') or []) == [JWEIXIN])
    j3 = (d.get('stub_configured') is True
          and d.get('stub_mounted') is True
          and not (d.get('stub_js_errors') or []))
    nerr = d.get('nostub_errors') or []
    j4 = (d.get('nostub_stub_absent') is True
          and d.get('nostub_meta') == 'weixin'
          and d.get('nostub_wx') == 'undefined'
          and d.get('nostub_mounted') is False
          and any('wx is not defined' in e for e in nerr))

    return [
        ('J1 默认渲染（零外链·meta 无值·无模板残留·桩在场·默认可挂载）', j1,
         '外链=%s meta=%r 桩=%s 模板残留=%s 默认挂载=%s'
         % (d.get('default_externals'), d.get('default_meta'),
            d.get('default_stub'), d.get('default_tags'),
            d.get('default_mounted'))),
        ('J2 平台渲染（weixin 只留 jweixin 一条外链·meta=weixin）', j2,
         'meta=%r 外链=%s' % (d.get('weixin_meta'), d.get('weixin_externals'))),
        ('J3 桩接管（离线微信：config 被调·#app 挂载·无 is not defined）', j3,
         'configured=%s 挂载=%s JS异常=%s'
         % (d.get('stub_configured'), d.get('stub_mounted'),
            d.get('stub_js_errors'))),
        ('J4 反例自证（NO_STUB：wx undefined·不挂载·wx is not defined）', j4,
         '桩不在场=%s meta=%r typeof wx=%r 挂载=%s 报错=%s'
         % (d.get('nostub_stub_absent'), d.get('nostub_meta'),
            d.get('nostub_wx'), d.get('nostub_mounted'),
            [e for e in nerr if 'is not defined' in e][:1])),
    ]


# ---------------------------------------------------------------------------
# HTTP 观测
# ---------------------------------------------------------------------------

def _html(base: str, path: str) -> str:
    code, raw = ds._get(base, path)
    return raw.decode('utf-8', 'replace') if code == 200 else ''


def _externals(html: str):
    """入口 HTML 里的第三方（https 绝对地址）script 外链。"""
    return re.findall(r'<script[^>]+src="(https://[^"]+)"', html)


def _meta_content(html: str):
    """meta[name=platform] 的 content：无 meta→None，无 content→''。"""
    m = re.search(r'<meta name="platform"[^>]*>', html)
    if not m:
        return None
    c = re.search(r'content="([^"]*)"', m.group(0))
    return c.group(1) if c else ''


# ---------------------------------------------------------------------------
# 浏览器观测（playwright chromium headless）
# ---------------------------------------------------------------------------

# 资源加载失败（外链被 abort 必然产生）与 Chrome 自身的 unload 弃用告警
# 都不是页面 JS 逻辑错误；J3 只关心桩是否接管、页面是否报错。
_BENIGN = ('Failed to load resource', 'net::ERR', 'ERR_FAILED', 'ERR_ABORTED',
           'Permissions policy violation', 'unload is not allowed')


def _probe(url: str, abort_external: bool = False,
           wait_ms: int = 15000, need_configured: bool = False) -> dict:
    """打开页面，等 #app 挂载；abort_external=断网模拟（只放行 127.0.0.1）。"""
    from playwright.sync_api import sync_playwright

    obs = {'wx': None, 'mounted': False, 'configured': False,
           'errors': [], 'console': []}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            if abort_external:
                def _route(route):
                    u = route.request.url
                    if '127.0.0.1' in u or u.startswith('data:'):
                        route.continue_()
                    else:
                        route.abort()
                page.route('**/*', _route)
            page.on('pageerror', lambda e: obs['errors'].append(str(e)))
            page.on('console', lambda m: obs['console'].append(m.text)
                    if m.type == 'error' else None)
            page.goto(url, wait_until='domcontentloaded', timeout=30000)
            try:
                if need_configured:
                    page.wait_for_function(
                        '() => window.__SESSIONHD_WX_CONFIGURED__ === true',
                        timeout=wait_ms)
                page.wait_for_function(
                    "() => { const el = document.querySelector('#app');"
                    " return !!el && el.innerHTML.length > 200; }",
                    timeout=wait_ms)
                obs['mounted'] = True
            except Exception:
                obs['mounted'] = False
            obs['wx'] = page.evaluate('() => typeof window.wx')
            obs['configured'] = page.evaluate(
                '() => window.__SESSIONHD_WX_CONFIGURED__ === true')
        finally:
            browser.close()
    return obs


def _js_errors(probe: dict):
    """页面 JS 异常（含 unhandled rejection 的 console.error），滤掉资源加载失败。"""
    out = list(probe.get('errors') or [])
    for c in probe.get('console') or []:
        if any(b in c for b in _BENIGN):
            continue
        out.append(c)
    return out


# ---------------------------------------------------------------------------
# 服务进程（临时根）
# ---------------------------------------------------------------------------

def _start(tmp, port, extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ('PYTHONPATH', 'VIRTUAL_ENV')}
    env.update(HOST='127.0.0.1', SESSIONHD_PORT=str(port),
               PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
    if extra:
        env.update(extra)
    logf = open(os.path.join(tmp, 'jssdk.log'), 'ab')
    proc = subprocess.Popen([PY, '-u', 'server/run.py'], cwd=tmp, env=env,
                            stdout=logf, stderr=subprocess.STDOUT)
    logf.close()
    return proc


def _stop(proc):
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# 演练
# ---------------------------------------------------------------------------

def run_drill() -> int:
    print('== JSSDK（平台渲染 + wx 桩 · 临时根真服务 · 真浏览器）')
    print('   仓库根: %s' % ROOT)
    try:
        import playwright                                # noqa: F401
    except Exception as e:
        print('   环境不可用：playwright 未安装（%s）' % e)
        return 2

    tmp, kind = ds._clone_root()
    obs = {}
    try:
        # ---- 阶段 A：默认服务（桩开）----
        port = ds._free_port()
        base = 'http://127.0.0.1:%d' % port
        print('   [A] 默认服务  %s（克隆方式 %s）' % (base, kind))
        proc = _start(tmp, port)
        try:
            if not ds._wait_http(base, '/m/setup', 60):
                print('FAIL 起服失败（默认服务）')
                return 2
            html = _html(base, '/clientapp/')
            obs['default_externals'] = len(_externals(html))
            obs['default_meta'] = _meta_content(html)
            obs['default_stub'] = STUB_MARK in html
            obs['default_tags'] = (html.count('th:switch') +
                                   html.count('th:case') +
                                   html.count('th:content'))
            hw = _html(base, '/clientapp/?platform=weixin')
            obs['weixin_meta'] = _meta_content(hw)
            obs['weixin_externals'] = _externals(hw)

            print('   [A] 浏览器：默认 /clientapp/ · /client/ 挂载')
            c1 = _probe(base + '/clientapp/')
            c2 = _probe(base + '/client/')
            obs['default_mounted'] = bool(c1['mounted'] and c2['mounted'])
            obs['default_mount_detail'] = (c1['mounted'], c2['mounted'])

            print('   [A] 浏览器：?platform=weixin + 外部请求全断（模拟离线微信）')
            s = _probe(base + '/clientapp/?platform=weixin',
                       abort_external=True, need_configured=True)
            obs['stub_configured'] = s['configured']
            obs['stub_mounted'] = s['mounted']
            obs['stub_js_errors'] = _js_errors(s)
        finally:
            _stop(proc)

        # ---- 阶段 B：同一根，NO_STUB=1（只关桩，渲染照做）----
        port2 = ds._free_port()
        base2 = 'http://127.0.0.1:%d' % port2
        print('   [B] 反例服务  %s（SESSIONHD_NO_JSSDK_STUB=1）' % base2)
        proc2 = _start(tmp, port2, {'SESSIONHD_NO_JSSDK_STUB': '1'})
        try:
            if not ds._wait_http(base2, '/m/setup', 60):
                print('FAIL 起服失败（反例服务）')
                return 2
            hn = _html(base2, '/clientapp/?platform=weixin')
            obs['nostub_stub_absent'] = STUB_MARK not in hn
            obs['nostub_meta'] = _meta_content(hn)
            print('   [B] 浏览器：同一请求（外链仍断）')
            n = _probe(base2 + '/clientapp/?platform=weixin',
                       abort_external=True, wait_ms=12000)
            obs['nostub_wx'] = n['wx']
            obs['nostub_mounted'] = n['mounted']
            obs['nostub_errors'] = _js_errors(n)
        finally:
            _stop(proc2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    results = judge(obs)
    passed = 0
    for name, ok, detail in results:
        print('%s %s —— %s' % ('PASS' if ok else 'FAIL', name, detail))
        passed += 1 if ok else 0
    print('\nJSSDK：%d/%d 项通过' % (passed, len(results)))
    return 0 if passed == len(results) else 1


# ---------------------------------------------------------------------------
# selftest：render 单元 + judge 逐项翻反例
# ---------------------------------------------------------------------------

_OK_OBS = {
    'default_externals': 0, 'default_meta': '', 'default_stub': True,
    'default_tags': 0, 'default_mounted': True,
    'weixin_meta': 'weixin', 'weixin_externals': [JWEIXIN],
    'stub_configured': True, 'stub_mounted': True, 'stub_js_errors': [],
    'nostub_stub_absent': True, 'nostub_meta': 'weixin',
    'nostub_wx': 'undefined', 'nostub_mounted': False,
    'nostub_errors': ['Uncaught (in promise) ReferenceError: wx is not defined'],
}

# 每条：(说明, 覆盖键, 期望翻红的项序号 0-3)
_NEG = [
    ('默认入口仍有 SDK 外链', {'default_externals': 4}, 0),
    ('默认挂载失败', {'default_mounted': False}, 0),
    ('桩没注入', {'default_stub': False}, 0),
    ('weixin 仍带别家外链', {'weixin_externals': [JWEIXIN, 'https://x/dy.js']}, 1),
    ('weixin meta 没渲染', {'weixin_meta': ''}, 1),
    ('桩未接管（config 没被调）', {'stub_configured': False}, 2),
    ('桩态仍报 JS 异常', {'stub_js_errors': ['ReferenceError: foo']}, 2),
    ('NO_STUB 下 wx 仍存在', {'nostub_wx': 'object'}, 3),
    ('NO_STUB 下反而挂载了（差异不在桩）', {'nostub_mounted': True}, 3),
    ('NO_STUB 下没有 wx 报错', {'nostub_errors': []}, 3),
    ('NO_STUB 下 meta 没渲染（差异不是桩）', {'nostub_meta': ''}, 3),
]


def selftest() -> int:
    checks = []

    # ---- ① render() 纯函数（jssdk_stub 本体）----
    sys.path.insert(0, os.path.join(ROOT, 'server'))
    import jssdk_stub as js                          # noqa: E402

    tpl = ('<html><head><meta name="platform" '
           'th:content="&#36;{platform}" />'
           '<tag th:remove="tag" th:switch="&#36;{platform}">'
           '<script th:case="dy" type="text/javascript" '
           'src="https://unpkg.byted-static.com/dy.js"></script>'
           '<script th:case="weixin" type="text/javascript" '
           'src="%s"></script>'
           '</tag></head><body><div id="app"></div></body></html>' % JWEIXIN)

    r0 = js.render(tpl, '')
    checks.append(('[render] 无平台：零外链 + meta 无 content',
                   _externals(r0) == [] and _meta_content(r0) == ''))
    checks.append(('[render] 无平台：无 th: 模板残留 + 桩在场',
                   'th:' not in r0 and STUB_MARK in r0))
    rw = js.render(tpl, 'weixin')
    checks.append(('[render] weixin：只留 jweixin + meta=weixin',
                   _externals(rw) == [JWEIXIN]
                   and _meta_content(rw) == 'weixin'))
    rd = js.render(tpl, 'dy')
    checks.append(('[render] dy：只留抖音外链',
                   _externals(rd) == ['https://unpkg.byted-static.com/dy.js']))
    rx = js.render(tpl, 'zz')
    checks.append(('[render] 未知平台按无平台处理',
                   _externals(rx) == [] and _meta_content(rx) == ''))
    rn = js.render(tpl, 'weixin', stub=False)
    checks.append(('[render] stub=False：不注入桩',
                   STUB_MARK not in rn and _meta_content(rn) == 'weixin'))
    checks.append(('[render] 幂等：重复渲染不重复注入桩',
                   js.render(rw, 'weixin').count(STUB_MARK) == 1))

    # 桩脚本语法：必须能被 JS 引擎解析（2026-12-09 实测过一次多一个 `}`
    # 导致桩整段失效、J3 假失败）。有 node 才查，无 node 不虚报。
    node = shutil.which('node')
    if node:
        body_js = re.sub(r'^<script[^>]*>', '', js._STUB_SCRIPT)
        body_js = re.sub(r'</script>$', '', body_js)
        fd, tmp_js = tempfile.mkstemp(suffix='.js')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(body_js)
            chk = subprocess.run([node, '--check', tmp_js],
                                 capture_output=True, text=True)
        finally:
            os.unlink(tmp_js)
        checks.append(('[stub] 注入脚本语法可解析（node --check %s）'
                       % (chk.stderr.strip().splitlines() or [''])[-1][:60],
                       chk.returncode == 0))

    class _R:                                        # platform_of 的假请求
        def __init__(self, args=None, ua=''):
            self.args = args or {}
            self.headers = {'User-Agent': ua}

    checks.append(('[platform_of] query 白名单内优先 / 微信 UA / 未知为空',
                   js.platform_of(_R({'platform': 'WEIXIN'})) == 'weixin'
                   and js.platform_of(_R({}, 'MicroMessenger/8')) == 'weixin'
                   and js.platform_of(_R({'platform': 'zz'})) == ''
                   and js.platform_of(_R({}, 'Safari')) == ''))

    # ---- ② judge 正例 + 逐项反例 ----
    pos = judge(_OK_OBS)
    checks.append(('[judge] 正例 4/4 全绿', all(ok for _n, ok, _d in pos)))
    for note, patch, idx in _NEG:
        o = dict(_OK_OBS)
        o.update(patch)
        res = judge(o)
        flipped = [i for i, (_n, ok, _d) in enumerate(res) if not ok]
        checks.append(('[judge] 反例「%s」→ 仅 %s 翻红' % (note, 'J%d' % (idx + 1)),
                       flipped == [idx]))

    passed = sum(1 for _n, ok in checks if ok)
    for n, ok in checks:
        print('%s %s' % ('PASS' if ok else 'FAIL', n))
    print('\nSELFTEST：%d/%d' % (passed, len(checks)))
    return 0 if passed == len(checks) else 1


if __name__ == '__main__':
    rc = selftest()
    if rc != 0:
        print('judge 反例自证失败 —— 演练数值不可信')
        sys.exit(1)
    sys.exit(run_drill())
