#!/usr/bin/env python3
"""「上次停留页」快照 / 还原 —— 工具脚本共用的卫生层（唯一实现）。

能力：读 GET /required 的 data.path（= 下次冷启动落地页）并在脚本退出时
      PUT /m/path 原样写回。真实 SPA 每次导航都会写这个值（afterEach），
      任何「进后台巡检/验收」的脚本不还原，就会把用户下次冷启动带到巡检页。
判据：preserve(base) 后正常退出（含 sys.exit）：GET /required 的 data.path
      与调用前一致；异常退出（未捕获信号除外）同样一致。
反例：修前 audit_admin_full / e2e_retention 等跑完，data/ui_last_path.json
      停在最后一个巡检页（实测曾被电子签约 e2e 留成 /pages/other/contract，
      此后每次冷启动都落签约页，「互动功能」页不加载 → 假象「尚未开启」）。

用法：
    from landing_state import preserve
    preserve(BASE)          # 注册 atexit 还原，无需再写清理代码
"""
import atexit
import json
import os
import sys
import urllib.parse
import urllib.request

_ROOTS = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
for _r in _ROOTS:
    if _r not in sys.path:
        sys.path.insert(0, _r)


def _req(base, path, method='GET'):
    req = urllib.request.Request(base.rstrip('/') + path, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read().decode()


def read(base):
    """当前落地页；读不到返回 None。"""
    try:
        from sxhd.crypto import decrypt_text
        raw = _req(base, '/required').strip()
        if raw[:1] == '"' and raw[-1:] == '"':
            raw = json.loads(raw)
        env = json.loads(decrypt_text(raw))
        p = (env.get('data') or {}).get('path') or ''
        return p if isinstance(p, str) and p.startswith('/') else None
    except Exception:
        return None


def restore(base, path):
    if not (isinstance(path, str) and path.startswith('/')):
        return False
    try:
        _req(base, '/m/path?path=' + urllib.parse.quote(path, safe=''), 'PUT')
        return True
    except Exception:
        return False


def preserve(base):
    """快照当前落地页并注册退出还原；返回快照值（读不到为 None）。"""
    orig = read(base)
    if orig:
        atexit.register(lambda: restore(base, orig))
    return orig
