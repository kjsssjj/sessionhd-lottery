"""sxhd.visual —— 兼容 shim。
唯一实现：`replica-engine/adapters/sessionhd/visual.py`（字节级保真验证）。
本文件只做转发，使既有 `from sxhd.visual import compare` 一行不改继续可用。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from adapters.sessionhd.visual import *                      # noqa: E402,F401,F403
from adapters.sessionhd.visual import (APPS, LOCAL, compare,  # noqa: E402,F401
                                       normalize, probe_app, rel_to_local,
                                       selftest)
