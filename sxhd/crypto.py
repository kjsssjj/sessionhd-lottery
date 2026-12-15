#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sxhd.crypto —— 传输层加解密（实体化副本，服务运行时零外部依赖）。

2026-12-01 引擎抽离（`caiji/` -> `~/replica-engine`）后，本文件从
`replica-engine/adapters/sessionhd/codec.py` 原样内联：服务端
（routes / extra_routes / serve_shim / ws_extra）只依赖本文件即可启动，
符合引擎仓库的边界判据「应用不依赖引擎运行时」。

算法（原站前端 JS 实现，模块 7fcb / CODE_STRING）：
  1. 明文 UTF-8 -> base64
  2. 在 62 字符表上做凯撒位移：每个字母数字字符的索引 +shift (mod 62)
  3. 前缀 1 个字符记录 shift（即 CODE_STRING[shift]）
  decrypt 为其逆过程。

CODE_STRING = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"

用法：
    from sxhd import crypto
    tok = crypto.encrypt_text('{"status":"ok"}')     # 服务端发消息
    obj = json.loads(crypto.decrypt_text(tok))       # 解客户端消息
"""
import base64
import json
import random

CODE_STRING = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
CHAR_MAP = {c: i for i, c in enumerate(CODE_STRING)}
N = len(CODE_STRING)  # 62


def _transform(text: str, shift: int) -> str:
    """在 62 字符表上按 shift 位移（非字母数字字符原样保留）"""
    out = []
    for ch in text:
        idx = CHAR_MAP.get(ch)
        out.append(CODE_STRING[(idx + shift + N) % N] if idx is not None else ch)
    return ''.join(out)


def encrypt_text(plain: str) -> str:
    """明文 -> 密文（对应原站 encryptText）"""
    if not plain:
        return plain
    b64 = base64.b64encode(plain.encode('utf-8')).decode('ascii')
    shift = random.randrange(N)
    return CODE_STRING[shift] + _transform(b64, shift)


def decrypt_text(token: str) -> str:
    """密文 -> 明文（对应原站 decryptText）"""
    if not token:
        return token
    token = token.strip('"')
    shift = CHAR_MAP.get(token[0], 0)
    body = _transform(token[1:], -shift)
    return base64.b64decode(body.encode('ascii')).decode('utf-8')


def envelope(data, status: str = 'ok', message: str = '', encrypt: bool = False):
    """构造原站响应信封 {status, message, data}；encrypt=True 时返回密文字符串"""
    payload = json.dumps({"status": status, "message": message, "data": data}, ensure_ascii=False)
    return encrypt_text(payload) if encrypt else payload


if __name__ == '__main__':
    # 自测：往返
    for s in ['{"a":1}', 'hello 世界 🎉', '{"status":"ok","data":{"n":1}}']:
        assert decrypt_text(encrypt_text(s)) == s, s
    print("往返验证通过")
