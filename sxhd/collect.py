"""sxhd.collect —— 兼容 shim。

唯一实现：`replica-engine/core/collect.py`（五端采集：入口/资源/路径改写）。
本文件只做转发，使既有 `from sxhd import collect as C` 一行不改继续可用。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from core.collect import *                                   # noqa: E402,F401,F403
from core.collect import (_COOKIES, _fetch, capture_cookies,  # noqa: E402,F401
                          collect_app, is_ours, load_cookies, patch_js)
