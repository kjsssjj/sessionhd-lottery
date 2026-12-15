"""sxhd.media —— 兼容 shim。

唯一实现：
  · `replica-engine/core/media.py`              —— 通用递归改写（与站点无关）
  · `replica-engine/adapters/sessionhd/media.py` —— 站点主机映射（5 条）

本文件只做转发，使 `from sxhd.media import localize_media` 一行不改继续可用。
两个 `_reply` 出口（生成物 routes.py 与手写 extra_routes.py）共用这一份。
"""
import os as _os
import sys as _sys

_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

import adapters.sessionhd                                    # noqa: E402,F401  注册站点上下文
from adapters.sessionhd.media import (CSS_URL_RE, MEDIA_HOST_MAP,  # noqa: E402,F401
                                      localize_media, localize_url)
