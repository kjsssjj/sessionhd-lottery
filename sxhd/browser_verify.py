"""sxhd.browser_verify —— 兼容 shim。

唯一实现：`replica-engine/core/browser_verify.py`（浏览器验收）。
本文件只做转发，使既有 `from sxhd.browser_verify import verify_page` 一行不改继续可用。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from core.browser_verify import *                            # noqa: E402,F401,F403
from core.browser_verify import verify_page                  # noqa: E402,F401
