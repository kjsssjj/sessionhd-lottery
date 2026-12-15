"""core.transcript —— 双向流量转录器（本系统的等价性仪器）。

补的是这个洞：`probe_ws` 是「直连 WS 回放硬编码帧」，只知道脚本自己发了什么；
它**拿不到「浏览器实际发了什么」**。而上行才是协议真相所在。

本模块在**页面加载前**注入钩子，完整记录：

    WS    上下行双向（方向 / 时间 / 文本或二进制 / 密文原样）
    HTTP  方法 + 路径 + 状态 + 请求体（POST/PUT 的关键）
    ERR   运行时错误

为什么必须「加载前」：WS 是页面启动就连的，握手只有一次机会。
对应 CDP 的 `Page.addScriptToEvaluateOnNewDocument`；本模块用 playwright 的
`add_init_script`（等价能力）—— **关键约束：必须在 `goto` 之前调用**。

★ 本模块不含任何站点专有名词。解密一律走 `core.context.decrypt_text`
  （站点适配器 import 时注册）。自检：`python3 scripts/check_purity.py`。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional

from . import context

# ---------------------------------------------------------------- 钩子（加载前注入）

HOOK_JS = r"""
window.__T = { ws: [], http: [], err: [], t0: Date.now() };
(function () {
  function now() { return Date.now() - window.__T.t0; }
  function brief(d) {
    if (typeof d === 'string') return d;
    if (d && d.byteLength != null) return '[binary ' + d.byteLength + ']';
    return '[' + (typeof d) + ']';
  }

  // ---- WebSocket：构造函数包装，记录 open / IN / OUT ----
  var OW = window.WebSocket;
  function W(url, protocols) {
    var s = new OW(url, protocols);
    window.__T.ws.push({ dir: 'open', url: String(url), t: now() });
    s.addEventListener('message', function (e) {
      window.__T.ws.push({
        dir: 'IN', kind: (typeof e.data === 'string') ? 'text' : 'binary',
        data: brief(e.data), t: now()
      });
    });
    var os = s.send;
    s.send = function (x) {
      window.__T.ws.push({
        dir: 'OUT', kind: (typeof x === 'string') ? 'text' : 'binary',
        data: brief(x), t: now()
      });
      return os.apply(this, arguments);
    };
    return s;
  }
  W.prototype = OW.prototype;
  ['CONNECTING', 'OPEN', 'CLOSING', 'CLOSED'].forEach(function (k) { W[k] = OW[k]; });
  window.WebSocket = W;

  // ---- fetch：记录方法 / 路径 / 状态 / 请求体 ----
  var OF = window.fetch;
  window.fetch = function (input, init) {
    var url = (typeof input === 'string') ? input : (input && input.url);
    var method = (init && init.method) || (input && input.method) || 'GET';
    var body = init && init.body;
    if (body && typeof body !== 'string') { try { body = String(body); } catch (e) { body = '[' + (typeof body) + ']'; } }
    return OF.apply(this, arguments).then(function (r) {
      window.__T.http.push({
        method: String(method).toUpperCase(), u: String(url), st: r.status,
        body: body ? String(body).slice(0, 2000) : null, t: now()
      });
      return r;
    });
  };

  // ---- XHR：同上 ----
  var OX = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (m, u) {
    this.__m = m; this.__u = u; return OX.apply(this, arguments);
  };
  var OS = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (b) {
    var s = this;
    s.__b = b;
    this.addEventListener('load', function () {
      window.__T.http.push({
        method: String(s.__m || 'GET').toUpperCase(), u: String(s.__u), st: s.status,
        body: (typeof s.__b === 'string') ? s.__b.slice(0, 2000) : null, t: now()
      });
    });
    return OS.apply(this, arguments);
  };

  // ---- 运行时错误 ----
  window.addEventListener('error', function (e) {
    window.__T.err.push({ msg: String(e.message).slice(0, 300), t: now() });
  });
  window.addEventListener('unhandledrejection', function (e) {
    window.__T.err.push({ msg: 'unhandledrejection: ' + String(e.reason).slice(0, 300), t: now() });
  });
})();
"""


# ---------------------------------------------------------------- 驱动

def load_cookies(path: Optional[str]):
    """Netscape cookies.txt -> playwright cookie 列表（通用格式，与站点无关）。"""
    if not path or not os.path.exists(path):
        return None
    out: list = []
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = line.split('\t')
            if len(parts) < 7:
                continue
            domain, _flag, cpath, secure, _expiry, name, value = parts[:7]
            c: dict = {'name': name, 'value': value, 'domain': domain, 'path': cpath or '/'}
            if secure == 'TRUE':
                c['secure'] = True
            out.append(c)
    return out or None


def capture(url: str,
            actions: Optional[List[Dict[str, Any]]] = None,
            wait_ms: int = 5000,
            nav_timeout_ms: int = 60000,
            headless: bool = True,
            cookies: Optional[List[Dict[str, Any]]] = None,
            viewport: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """打开 `url`，走 `actions`，返回转录 dict。

    actions 是步骤列表，支持：
        {"click": "<可见文本>"}   按文本点击（含父元素回退）
        {"wait": 1500}            等待毫秒
        {"goto": "<url>"}         同 page 内导航
        {"eval": "<js>"}          执行 JS（返回略）
        {"key": "<键名>"}         按键
    cookies 形如 [{"name":..,"value":..,"domain":..,"path":"/"}]

    ★ 钩子在 `goto` **之前**注入 —— 这是本仪器成立的前提。
    """
    from playwright.sync_api import sync_playwright

    actions = actions or []
    transcript: Dict[str, Any] = {
        'url': url, 'ok': False, 'ws': [], 'http': [], 'err': [], 'steps': []
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(viewport=viewport or {'width': 1920, 'height': 1080})
        page = ctx.new_page()

        # ★ 加载前注入（等价于 CDP addScriptToEvaluateOnNewDocument）
        page.add_init_script(HOOK_JS)

        if cookies:
            try:
                ctx.add_cookies(cookies)
            except Exception as e:                       # 非法 cookie 不该中断采集
                transcript['steps'].append({'cookie_error': str(e)[:200]})

        try:
            page.goto(url, timeout=nav_timeout_ms, wait_until='domcontentloaded')
            page.wait_for_timeout(wait_ms)

            for step in actions:
                rec: Dict[str, Any] = {'step': step}
                # ★ 健壮性：单个动作失败（选择器错 / JS 抛错 / 导航超时）**不得中止整轮** ——
                #   否则一次坏 eval 就让整份转录作废（踩过：点到 type=file 的输入框）。
                try:
                    if 'click' in step:
                        txt = step['click']
                        hit = page.evaluate(
                            """(txt) => {
                                const els = Array.from(document.querySelectorAll('*'))
                                  .filter(x => (x.textContent || '').trim() === txt && x.children.length === 0);
                                if (!els.length) return false;
                                els[0].click();
                                if (els[0].parentElement) els[0].parentElement.click();
                                return true;
                            }""", txt)
                        rec['hit'] = bool(hit)
                    elif 'goto' in step:
                        page.goto(step['goto'], timeout=nav_timeout_ms, wait_until='domcontentloaded')
                    elif 'key' in step:
                        page.keyboard.press(step['key'])
                    elif 'eval' in step:
                        rec['result'] = page.evaluate(step['eval'])
                except Exception as e:
                    rec['error'] = f'{type(e).__name__}: {str(e)[:200]}'
                rec['wait'] = int(step.get('wait', 2500))
                try:
                    page.wait_for_timeout(rec['wait'])
                except Exception:
                    pass
                transcript['steps'].append(rec)

            t = page.evaluate('window.__T || null')
            if t:
                transcript['ws'] = t.get('ws') or []
                transcript['http'] = t.get('http') or []
                transcript['err'] = t.get('err') or []
                transcript['ok'] = True
            else:
                transcript['steps'].append({'note': 'window.__T 不存在 —— 钩子未生效'})
        except Exception as e:
            transcript['steps'].append({'fatal': f'{type(e).__name__}: {str(e)[:300]}'})
        finally:
            try:
                browser.close()
            except Exception:
                pass
    return transcript


# ---------------------------------------------------------------- 解码 / 汇总

def decode_ws(transcript: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 WS 帧解成明文（走站点 codec）。解不开的原样保留，不丢。"""
    out = []
    for f in transcript.get('ws', []):
        row = dict(f)
        if f.get('dir') in ('IN', 'OUT') and f.get('kind') == 'text':
            raw = f.get('data') or ''
            try:
                plain = context.decrypt_text(raw)
                row['plain'] = plain
                try:
                    row['router'] = (json.loads(plain) or {}).get('router')
                except Exception:
                    row['router'] = None
            except Exception as e:
                row['decode_error'] = f'{type(e).__name__}'
        out.append(row)
    return out


def http_summary(transcript: Dict[str, Any]) -> List[Dict[str, Any]]:
    """HTTP 汇总：方法 + 路径 + 状态（方法就是镜像生成器要做对的那个字段）。"""
    rows = []
    for h in transcript.get('http', []):
        rows.append({
            'method': h.get('method') or 'GET',
            'path': (h.get('u') or '').split('?')[0],
            'st': h.get('st'),
            'body': h.get('body'),
            't': h.get('t'),
        })
    return rows


def method_map(transcript: Dict[str, Any]) -> Dict[str, str]:
    """从转录导出 {path: method}。

    ★ 这就是「镜像生成器」缺的那个字段：
      data/decrypted/ 里只有响应体、没有方法 -> 一律被写成 GET -> POST 405。
    """
    m: Dict[str, str] = {}
    for row in http_summary(transcript):
        p, meth = row['path'], row['method']
        if not p:
            continue
        # 同路径多方法时保留「非 GET」的那个（GET 往往是探测/回退）
        if p not in m or (m[p] == 'GET' and meth != 'GET'):
            m[p] = meth
    return m


def save(transcript: Dict[str, Any], path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or '.', exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(transcript, f, ensure_ascii=False, indent=1)
    return os.path.abspath(path)


def summarize(transcript: Dict[str, Any]) -> Dict[str, Any]:
    """一行式摘要（供 CLI 打印）。"""
    dec = decode_ws(transcript)
    up = [d.get('router') for d in dec if d['dir'] == 'OUT' and d.get('router')]
    dn = [d.get('router') for d in dec if d['dir'] == 'IN' and d.get('router')]
    undecoded = [d for d in dec if d['dir'] in ('IN', 'OUT') and d.get('decode_error')]
    return {
        'ok': transcript.get('ok'),
        'ws_total': len(transcript.get('ws', [])),
        'up': up,
        'down': dn,
        'undecoded': len(undecoded),
        'http': http_summary(transcript),
        'err': transcript.get('err', []),
        'steps': transcript.get('steps', []),
    }
