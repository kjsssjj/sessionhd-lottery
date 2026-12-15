"""core.trace_compare —— 轨迹对照器（等价性验收）。

`core.transcript` 负责**录**；本模块负责**判**。

    输入：两份转录（原站 / 复刻，或 复刻的旧版 / 新版）
    输出：逐条判定 —— 一致 / 缺失 / 多出 / 方法不同 / 顺序不同 / 取值不同

★ 为什么这是「等价性验收」而不是「覆盖率」：
  覆盖面只看"采到了多少"；等价性看"**行为是否一致**"。两者正交 ——
  234 资源 / 122 路由全在、日志全 200，签到照样 405。所以必须比**轨迹**。

★ 归一化是关键：两份轨迹来自不同 origin，必须剥掉
  origin / 时间戳 / 载荷取值，只留**结构**：
    WS   -> 方向 + router 序列
    HTTP -> 方法 + 路径 + 状态类（2xx/4xx/5xx）
  这样"原站 vs 复刻"和"旧版 vs 新版"用同一套判据。

★ 本模块不含任何站点专有名词。自检：`python3 scripts/check_purity.py`。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

# 判定类别（与 compare_live 的分类保持一致的语义）
MATCH = 'MATCH'
MISSING = 'MISSING'      # 参考有、被比较对象没有
EXTRA = 'EXTRA'          # 被比较对象多出
METHOD_DIFF = 'METHOD_DIFF'
ORDER_DIFF = 'ORDER_DIFF'
UNKNOWN = 'UNKNOWN'      # 一方没采到，无法判定


def _path_of(u: str) -> str:
    """剥掉 origin，留路径（不带 query）。"""
    if not u:
        return ''
    try:
        return urlsplit(u).path or u.split('?')[0]
    except Exception:
        return u.split('?')[0]


def _status_class(st: Any) -> str:
    try:
        n = int(st)
    except Exception:
        return '?'
    return f'{n // 100}xx'


def normalize(transcript: Dict[str, Any], drop_query: bool = True) -> Dict[str, Any]:
    """把一份转录压成可比结构。

    只保留**协议行为**：方向 + router（WS）、方法 + 路径 + 状态类（HTTP）。
    时间戳、载荷取值、query 一律丢掉 —— 它们在不同运行间本就不该相同。
    """
    from . import transcript as T

    dec = T.decode_ws(transcript)
    up, down, ws_open = [], [], 0
    undecoded = 0
    for f in dec:
        d = f.get('dir')
        if d == 'open':
            ws_open += 1
        elif d in ('IN', 'OUT'):
            r = f.get('router')
            if not r:
                undecoded += 1
                r = f'<undecoded:{f.get("kind")}>'
            (up if d == 'OUT' else down).append(r)

    http = []
    for h in T.http_summary(transcript):
        p = h.get('path') or ''
        if drop_query and '?' in p:
            p = p.split('?')[0]
        http.append({
            'method': h.get('method') or 'GET',
            'path': p,
            'cls': _status_class(h.get('st')),
        })
    return {
        'ok': bool(transcript.get('ok')),
        'ws_open': ws_open,
        'up': up,
        'down': down,
        'http': http,
        'undecoded': undecoded,
        'err': len(transcript.get('err') or []),
    }


def _set_seq_diff(ref: List[str], got: List[str], label: str) -> List[Dict[str, Any]]:
    """集合层面：缺什么、多什么。顺序另判。"""
    out: List[Dict[str, Any]] = []
    rs, gs = set(ref), set(got)
    for x in sorted(rs - gs):
        out.append({'class': MISSING, 'kind': label, 'item': x})
    for x in sorted(gs - rs):
        out.append({'class': EXTRA, 'kind': label, 'item': x})
    return out


def compare(ref: Dict[str, Any], got: Dict[str, Any],
            strict_order: bool = True,
            ignore_http_paths: Optional[List[str]] = None,
            ignore_ws: Optional[List[str]] = None) -> Dict[str, Any]:
    """比较两份转录。`ref` 是参考（原站/旧版），`got` 是被比较（复刻/新版）。

    ignore_ws：协议噪声 router（如心跳 heart）——两侧都可能偶然采样到，
    出现与否取决于窗口时序，不代表行为差异；原始转录仍保留证据。
    """
    a, b = normalize(ref), normalize(got)
    ignore = set(ignore_http_paths or [])
    ign_ws = set(ignore_ws or [])
    if ign_ws:
        for side in (a, b):
            side['up'] = [x for x in side['up'] if x not in ign_ws]
            side['down'] = [x for x in side['down'] if x not in ign_ws]

    findings: List[Dict[str, Any]] = []

    # ---- 采到没采到
    if not b['ok']:
        findings.append({'class': UNKNOWN, 'kind': 'transcript',
                         'item': '被比较方 ok=False（钩子未生效或页面未起）'})

    # ---- 连接数
    if a['ws_open'] != b['ws_open']:
        findings.append({'class': 'DIFF', 'kind': 'ws_open',
                         'item': f"{a['ws_open']} -> {b['ws_open']}"})

    # ---- WS 上下行（协议规格的核心）
    findings += _set_seq_diff(a['up'], b['up'], 'ws.up')
    findings += _set_seq_diff(a['down'], b['down'], 'ws.down')

    if strict_order:
        for label in ('up', 'down'):
            common = [x for x in a[label] if x in set(b[label])]
            bcommon = [x for x in b[label] if x in set(a[label])]
            if common != bcommon:
                findings.append({'class': ORDER_DIFF, 'kind': f'ws.{label}',
                                 'item': f'{" -> ".join(common)}  vs  {" -> ".join(bcommon)}'})

    # ---- HTTP：按 (method, path) 配对
    a_http = {(h['method'], h['path']): h['cls'] for h in a['http'] if h['path'] not in ignore}
    b_http = {(h['method'], h['path']): h['cls'] for h in b['http'] if h['path'] not in ignore}

    b_by_path = {}
    for (m, p), c in b_http.items():
        b_by_path.setdefault(p, []).append((m, c))
    a_by_path = {}
    for (m, p), c in a_http.items():
        a_by_path.setdefault(p, []).append((m, c))

    for p in sorted(set(a_by_path) | set(b_by_path)):
        am = a_by_path.get(p)
        bm = b_by_path.get(p)
        if am is None:
            findings.append({'class': EXTRA, 'kind': 'http',
                             'item': f'{(bm or [["?", "?"]])[0][0]} {p}'})
        elif bm is None:
            findings.append({'class': MISSING, 'kind': 'http',
                             'item': f'{(am or [["?", "?"]])[0][0]} {p}'})
        else:
            ameths = {m for m, _ in am}
            bmeths = {m for m, _ in bm}
            if ameths != bmeths:
                findings.append({'class': METHOD_DIFF, 'kind': 'http',
                                 'item': f'{p}: {sorted(ameths)} -> {sorted(bmeths)}'})
            # 状态类不同也算差异（2xx vs 4xx/5xx 是**行为**差异）
            acls = {c for _, c in am}
            bcls = {c for _, c in bm}
            if acls != bcls:
                findings.append({'class': 'DIFF', 'kind': 'http',
                                 'item': f'{p}: {sorted(acls)} -> {sorted(bcls)}'})

    counts: Dict[str, int] = {}
    for f in findings:
        counts[f['class']] = counts.get(f['class'], 0) + 1

    return {
        'equivalent': not findings,
        'ref': a, 'got': b,
        'findings': findings,
        'counts': counts,
        'summary': {
            'ref_up': len(a['up']), 'got_up': len(b['up']),
            'ref_down': len(a['down']), 'got_down': len(b['down']),
            'ref_http': len(a['http']), 'got_http': len(b['http']),
        },
    }


def format_report(result: Dict[str, Any]) -> str:
    a, b, s = result['ref'], result['got'], result['summary']
    lines = []
    lines.append(f"  参考: WS up={s['ref_up']} down={s['ref_down']} http={s['ref_http']}")
    lines.append(f"  实测: WS up={s['got_up']} down={s['got_down']} http={s['got_http']}")
    if result['equivalent']:
        lines.append("  ✅ 等价 —— 逐条一致（无缺失 / 无多出 / 无方法差 / 无状态差）")
        return '\n'.join(lines)
    lines.append(f"  ✗ 不等价：{result['counts']}")
    for f in result['findings']:
        lines.append(f"    {f['class']:12} {f['kind']:8} {f['item']}")
    return '\n'.join(lines)
