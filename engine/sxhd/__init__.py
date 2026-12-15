"""sxhd —— 兼容层。

引擎已按「通用 / 站点特有」拆分：
  通用      -> core/
  站点特有  -> adapters/sessionhd/

本包把**旧名**映射到新位置，使既有脚本 `import sxhd.xxx` 与
`from sxhd.xxx import y` **一行不改**继续可用（sys.modules 别名在
文件系统查找之前生效，因此 `from sxhd.http import X` 也能命中）。

新代码请直接 import 新位置；本层仅作过渡，勿在此追加逻辑。
"""
import importlib as _il
import sys as _sys

_ALIAS = {
    # ── 通用 -> core ──
    'http':            'core.http',
    'util':            'core.util',
    'analyze':         'core.analyze',
    'collect':         'core.collect',
    'api_capture':     'core.api_capture',
    'api_harvest':     'core.api_harvest',
    'browser':         'core.browser',
    'browser_collect': 'core.browser_collect',
    'browser_verify':  'core.browser_verify',
    # ── 站点特有 -> adapters/sessionhd ──
    'site':    'adapters.sessionhd.site',
    'codec':   'adapters.sessionhd.codec',
    'auth':    'adapters.sessionhd.auth',
    'rebuild': 'adapters.sessionhd.rebuild',
    # ── 旧名（拆分前的叫法）──
    'config':   'adapters.sessionhd.site',
    'crypto':   'adapters.sessionhd.codec',
    'login':    'adapters.sessionhd.auth',
    'recreate': 'adapters.sessionhd.rebuild',
}

_FAILED = {}
_this = _sys.modules[__name__]
for _old, _new in _ALIAS.items():
    try:
        _mod = _il.import_module(_new)
    except Exception as _e:                      # noqa: BLE001 — 记录而非静默
        _FAILED[_old] = f'{type(_e).__name__}: {_e}'
        continue
    _sys.modules[f'{__name__}.{_old}'] = _mod
    # 同时挂到包对象上 —— `from sxhd import X` 走的是 getattr，只设 sys.modules 不够
    setattr(_this, _old, _mod)

# 本包内仍有实体文件（browser_login / factory），由文件系统正常解析。
