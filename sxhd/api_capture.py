"""sxhd.api_capture —— 兼容 shim。

唯一实现：`replica-engine/core/api_capture.py`（运行时接口捕获）。
本文件只做转发，使既有 `from sxhd.api_capture import collect_apis` 一行不改继续可用。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from core.api_capture import *                               # noqa: E402,F401,F403
from core.api_capture import collect_apis                    # noqa: E402,F401
