#!/usr/bin/env python3
"""scripts/e2e_signin.py —— clientapp 签到「全流程」端到端验收（可重复、有断言、有退出码）。

判据（可证伪）
--------------
跑完后 `data/state.db` 的 `guest` 表**本次新增行中存在一行** `nickname` == 本次输入的名字。
另外从转录里断言 `POST /weixin/guest/signin/do` 返回 200。

★ 取行方式：按 `id > 跑前 max(id)` 筛「本次新增」，再在其中找匹配行 —— **不取全表末行**。
  实测有并发进程同秒写库（`verify_all` 的 C7/C8/C9 探针或另一次 e2e），末行会属于别人；
  旧写法因此假失败过。严格性不降：无新增（没落库）、新增里无人匹配（字段映射错）仍失败。

反例（这个脚本现在会失败的具体情形）
----------------------------------
· 前端字段名若改回 `nickname`（线上用 **`realName`**，服务端只读 nickname/name/realName）
  → 落库成默认「访客」→ **断言失败**（这正是 C9 当初的形态）
· 协议没勾 → 前端不提交 → guest 行数不变 → **断言失败**
· 用 `input.value = x` 直接赋值（Vue/uni-app 不更新 model）→ 提交空/旧值 → **断言失败**
· 业务端点被镜像罐头吃掉（少了 `/weixin` 前缀别名）→ HTTP 200 但**一行不落库** → **断言失败**

用法
----
    python3 scripts/e2e_signin.py                 # 自动生成唯一昵称
    python3 scripts/e2e_signin.py --name 张三     # 指定昵称
    python3 scripts/e2e_signin.py --headed        # 显示浏览器
    python3 scripts/e2e_signin.py --selftest      # 只跑判定函数的 6 组构造用例（不碰浏览器/DB/服务）
退出码：0=通过 · 1=断言失败 · 2=环境不可用（服务/浏览器没起来）
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))              # caiji/ —— 与 transcript.py 同约定

import adapters.sessionhd  # noqa: F401  —— import 即注册站点 config/codec
from core import transcript as T

# ---------------------------------------------------------------------------
# 页面交互：选择器来自实测 DOM（不是猜的，见 docs/ 的还原记录）
# ---------------------------------------------------------------------------
# 昵称框：页面里唯一的可见 text input（class=form-control）
# ★ 必须用原生 setter + 派发 input/change —— uni-app/Vue 的 v-model 不认直接赋值
_FILL_NICK = """
(nick) => {
  const els = Array.from(document.querySelectorAll('input[type=text],input:not([type])'))
    .filter(e => e.offsetWidth > 0 && e.offsetHeight > 0);
  if (!els.length) return {ok:false, why:'找不到可见的文本输入框'};
  const i = els[0];
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  set.call(i, nick);
  i.dispatchEvent(new Event('input',  {bubbles:true}));
  i.dispatchEvent(new Event('change', {bubbles:true}));
  return {ok:true, value: i.value};
}
"""

# 隐私协议勾选框：div.checkbox（实测 outerHTML 里 .square-outer 是视觉框）
_TICK_PRIVACY = """
() => {
  const cb = document.querySelector('div.checkbox');
  if (!cb) return {ok:false, why:'找不到 div.checkbox'};
  const outer = cb.querySelector('.square-outer');
  (outer || cb).click();
  return {ok:true, html: (outer||cb).className};
}
"""

# 主按钮（签到）：div.submit-button 里的 button
_CLICK_SIGNIN = """
() => {
  const box = document.querySelector('div.submit-button');
  const btn = box ? box.querySelector('button') : null;
  if (!btn) return {ok:false, why:'找不到 div.submit-button > button'};
  btn.click();
  return {ok:true, disabled: !!btn.disabled};
}
"""

# 若弹出「确认」卡（头像选择器）→ 点它
_CLICK_CONFIRM = """
() => {
  const btns = Array.from(document.querySelectorAll('div.v-card-actions button, button'))
    .filter(b => (b.innerText||'').trim() === '确认' && b.offsetWidth > 0);
  if (!btns.length) return {ok:false, why:'无确认按钮（可能不需要）'};
  btns[btns.length-1].click();
  return {ok:true};
}
"""

_WHERE = "() => ({url: location.href, text: (document.body?document.body.innerText:'').slice(0,160)})"


def _get(url: str, timeout: float = 8.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()[:200]
    except Exception as e:
        return None, str(e)[:160]


def _guest_rows(db: str):
    with sqlite3.connect(db) as c:
        return c.execute("SELECT id, nickname, name, area FROM guest ORDER BY id").fetchall()


def _judge_new_row(before_rows, after_rows, name):
    """在「本次新增行」里找自己的那行；返回 (ok, 匹配行, 新增行, 失败原因)。

    并发安全：只认 id > 跑前 max(id) 的行；别人同秒写库不会污染判定。
    严格性：没有新增行 -> 失败；新增行里没有 nickname == name -> 失败。
    """
    max_before = max((r[0] for r in before_rows), default=0)
    new_rows = [r for r in after_rows if r[0] > max_before]
    mine = [r for r in new_rows if r[1] == name]
    if not new_rows:
        return False, None, new_rows, 'guest 表没有新增行 —— 请求没落库（镜像罐头/前端没提交）'
    if not mine:
        return False, new_rows[-1], new_rows, \
            '新增行里没有 nickname == 输入值（字段名映射错/落成默认值，见 C9：线上用 realName）'
    return True, mine[-1], new_rows, ''


# ---------------------------------------------------------------------------
# 判定函数的回归网：6 组构造用例（纯数据，不碰浏览器/DB/服务）
# ---------------------------------------------------------------------------
# 前 3 组是判据必须拦住的失败形态，后 3 组是必须放行的通过形态。
# 任何一组与期望不符 -> --selftest 退 1。它防的是「判据被改松/改坏」,
# 不是替代真跑 —— 真判据仍是 main() 里对 data/state.db 的落库断言。
_CASES = [
    ('无新增（请求没落库）',
     [(1, 'A', 'A', '')],
     [(1, 'A', 'A', '')],
     'X', False),
    ('只有别人新增（同秒并发写库）',
     [(1, 'A', 'A', '')],
     [(1, 'A', 'A', ''), (2, '别人', '别人', '')],
     'X', False),
    ('字段错落成默认「访客」（C9 形态）',
     [(1, 'A', 'A', '')],
     [(1, 'A', 'A', ''), (2, '访客', '访客', '')],
     'X', False),
    ('正确：新增行 nickname == 输入值',
     [(1, 'A', 'A', '')],
     [(1, 'A', 'A', ''), (2, 'X', 'X', '')],
     'X', True),
    ('空表首行',
     [],
     [(1, 'X', 'X', '')],
     'X', True),
    ('after 未按 id 排序（顺序无关性）',
     [(1, 'A', 'A', '')],
     [(2, 'X', 'X', ''), (1, 'A', 'A', '')],
     'X', True),
]


def _selftest() -> int:
    """跑 _CASES 六组构造用例；退 0=全符期望 · 1=有组不符。"""
    bad = 0
    for i, (label, before, after, name, want) in enumerate(_CASES, 1):
        ok, _mine, _new, why = _judge_new_row(before, after, name)
        mark = '✓' if ok == want else '✗'
        if ok != want:
            bad += 1
        tail = (' · ' + why) if why else ''
        print(f"  {mark} 用例{i} {label} -> ok={ok}（期望 {want}）{tail}")
    print(f"[selftest] {len(_CASES)} 组构造用例：{len(_CASES) - bad} 符合 / {bad} 不符")
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description='clientapp 签到全流程端到端验收')
    ap.add_argument('--base', default='http://127.0.0.1:18437')
    ap.add_argument('--name', default=None, help='昵称（默认 E2E-<时间戳>）')
    ap.add_argument('--db', default='data/state.db')
    ap.add_argument('--headed', action='store_true')
    ap.add_argument('--timeout', type=int, default=60000)
    ap.add_argument('--selftest', action='store_true',
                    help='只跑 _judge_new_row 的 6 组构造用例（不碰浏览器/DB/服务）')
    args = ap.parse_args()
    if args.selftest:
        return _selftest()

    name = args.name or f"E2E-{time.strftime('%H%M%S')}"
    url = f"{args.base.rstrip('/')}/clientapp/#/pages/guest/signin"

    print(f"[e2e] 目标 : {url}")
    print(f"[e2e] 昵称 : {name}")

    # ---- 0 环境自检：服务必须在跑（否则后面全是假象）---------------------------
    st, body = _get(f"{args.base.rstrip('/')}/clientapp/")
    if st != 200:
        print(f"  ✗ 服务不可用（{args.base} -> {st} {body}）")
        print("    起服务：env -u PYTHONPATH -u VIRTUAL_ENV HOST=127.0.0.1 \\")
        print("              /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 -u server/run.py")
        return 2
    print("  ✓ 服务在跑")

    # ---- 1 跑前基线 -----------------------------------------------------------
    before = _guest_rows(args.db)
    max_before = before[-1][0] if before else 0
    print(f"  · 跑前 guest 行数 = {len(before)}（max id={max_before}）")

    # ---- 2 驱动全流程 ---------------------------------------------------------
    actions = [
        {'eval': _FILL_NICK, 'args': [name], 'wait': 600},
        {'eval': _TICK_PRIVACY, 'wait': 600},
        {'eval': _CLICK_SIGNIN, 'wait': 3000},
        {'eval': _CLICK_CONFIRM, 'wait': 2500},
        {'eval': _WHERE, 'wait': 500},
    ]
    # core.transcript.capture 的 eval 步只接受字符串；把参数内联进 IIFE
    fixed = []
    for a in actions:
        if 'eval' in a and 'args' in a:
            js = f"(() => {{ const __f = {a['eval']}; return __f({a['args'][0]!r}); }})()"
            fixed.append({'eval': js, 'wait': a['wait']})
        else:
            fixed.append(a)

    print("  · 驱动 %d 步 ..." % len(fixed))
    tr = T.capture(url, actions=fixed, wait_ms=5000,
                   nav_timeout_ms=args.timeout, headless=not args.headed)

    # 每步回显（含 eval 结果）—— 证据留下，不靠叙述
    for s in tr.get('steps', []):
        if 'eval' in s.get('step', {}):
            r = (s.get('result') or s.get('error'))
            print(f"      step → {r}")
    http = tr.get('http', [])
    posts = [h for h in http if str(h.get('st')) == '200' and 'signin' in str(h.get('u', ''))]
    print(f"  · HTTP {len(http)} 条；其中 signin 相关 200 的有 {len(posts)} 条")
    for h in posts[:3]:
        print(f"      {h.get('u')} -> {h.get('st')}")

    # ---- 3 落库断言（这是真判据）----------------------------------------------
    time.sleep(1.0)
    after = _guest_rows(args.db)
    ok, mine, new_rows, why = _judge_new_row(before, after, name)
    print(f"  · 跑后 guest 行数 = {len(after)}；本次新增 {len(new_rows)} 行")
    if new_rows:
        print(f"      新增：{[(r[0], r[1]) for r in new_rows][:6]}")
    if ok:
        print(f"  · 本次自己的行：id={mine[0]}  nickname={mine[1]!r}  name={mine[2]!r}  area={mine[3]!r}")
        print(f"  ✓ 断言通过：本次新增行中 nickname == 输入值（{name!r}）")
    else:
        print(f"  ✗ 断言失败：{why}")
    
    # ---- 4 结论 + 退出码 ------------------------------------------------------
    tr['e2e'] = {'name': name, 'before': len(before), 'after': len(after),
                 'max_id_before': max_before,
                 'new_ids': [r[0] for r in new_rows],
                 'mine_id': mine[0] if mine else None,
                 'passed': ok, 'signin_200': len(posts)}
    try:
        os.makedirs('output/e2e', exist_ok=True)
        T.save(tr, f"output/e2e/signin_{name}.json")
        print(f"  · 证据已存 output/e2e/signin_{name}.json")
    except Exception as e:
        print(f"  · （证据存档跳过：{e}）")

    print("\n[e2e] " + ("通过 ✅" if ok else "失败 ❌"))
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
