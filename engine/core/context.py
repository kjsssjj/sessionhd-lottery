"""core.context —— 当前站点上下文（注入点）。

本模块是 core 与「具体站点」之间**唯一的桥**。core 只认接口：

    config()        -> 站点配置模块（提供 APPS / BY_NAME / App / EXTRA_CDN_ROOTS）
    encrypt_text(s) -> 站点传输层加密
    decrypt_text(s) -> 站点传输层解密

站点知识由适配器在 **import 时注册**（见 adapters/<站>/__init__.py）。
因此本文件与 core 其余部分**不含任何站点专有名词**。

自检：python3 scripts/check_purity.py   （应为 0 命中）
"""
_cfg = None
_enc = None
_dec = None


def register(config, encrypt, decrypt):
    """由站点适配器调用；重复注册以最后一次为准。"""
    global _cfg, _enc, _dec
    _cfg, _enc, _dec = config, encrypt, decrypt


def config():
    """取当前站点配置模块。"""
    if _cfg is None:
        raise RuntimeError(
            '站点适配器未加载 —— 请先 import adapters.<站>（或设置项目后调用 core.project.load()）')
    return _cfg


def encrypt_text(s: str) -> str:
    if _enc is None:
        raise RuntimeError('站点适配器未加载（codec 未注册）')
    return _enc(s)


def decrypt_text(s: str) -> str:
    if _dec is None:
        raise RuntimeError('站点适配器未加载（codec 未注册）')
    return _dec(s)
