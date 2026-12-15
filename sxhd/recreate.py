"""sxhd.recreate —— 兼容 shim。

生成器已**唯一化**到 `replica-engine/adapters/sessionhd/rebuild.py`（本仓库唯一的生成实现）。
本文件只做转发，使既有调用 `from sxhd.recreate import recreate` 一行不改继续可用。

★ 之所以能安全替换：搬动是**逐字节**的（只改了 2 行 import 指路到 .site），
  所以产物不变 —— 验收方式是「重新生成后 5 个产物 md5 与搬动前完全相同」。
"""
import os as _os
import sys as _sys

_root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_engine = _os.environ.get('REPLICA_ENGINE') or _os.path.expanduser('~/replica-engine')
if _engine not in _sys.path:
    _sys.path.insert(0, _engine)

from adapters.sessionhd.rebuild import *          # noqa: F401,F403
from adapters.sessionhd.rebuild import recreate    # noqa: F401,E402
