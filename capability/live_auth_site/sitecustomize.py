# 仅在 SESSIONHD_LIVE_AUTH=1 时生效：给打本机常驻服务 18437 的 urllib 请求补口令。
# 见 capability/live_auth.py。
import os
import sys

if os.environ.get('SESSIONHD_LIVE_AUTH') == '1':
    _cap = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _cap not in sys.path:
        sys.path.append(_cap)
    try:
        import live_auth
        live_auth.install()
    except Exception:
        pass
