"""sxhd.login —— 兼容 shim。

唯一实现：`replica-engine/adapters/sessionhd/auth.py`（手机号+密码表单登录）。
本文件只做转发，使既有 `from sxhd.login import login` 一行不改继续可用。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from adapters.sessionhd.auth import *                        # noqa: E402,F401,F403
from adapters.sessionhd.auth import (ADMIN, discover_login_endpoint,  # noqa: E402,F401
                                     login, login_auto, login_with_file)
