"""core.defaults —— 通用默认值（与站点无关）。
"""
import ssl as _ssl

UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')


def ssl_ctx():
    """系统 Python 常缺 CA 证书，优先用 certifi。"""
    try:
        import certifi
        return _ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return _ssl.create_default_context()
