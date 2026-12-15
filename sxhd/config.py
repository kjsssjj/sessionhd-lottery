"""sxhd.config —— 兼容 shim。

唯一实现：`replica-engine/adapters/sessionhd/site.py`（站点配置）。
本文件只做转发，使既有 `from sxhd.config import APPS` 一行不改继续可用。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from adapters.sessionhd.site import *                        # noqa: E402,F401,F403
from adapters.sessionhd.site import (APPS, BY_NAME, App,     # noqa: E402,F401
                                     EXTRA_CDN_ROOTS, UA, ssl_ctx)
