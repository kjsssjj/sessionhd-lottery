#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HTTP 客户端 —— 处理原站的「加密封装」协议。

原站接口响应统一是：
    {status:'ok'|'warning'|'201'|'202'|'404'|'invalid', message, data}
且响应体常为**加密字符串**（见 crypto.py）。前端逻辑：
    typeof data === 'string' ? JSON.parse(decryptText(data)) : data
所以本客户端：拿到响应后先判断是否密文，是则解密，再取信封里的 data。
"""
import json
import urllib.parse
import urllib.request
import http.cookiejar
from typing import Any, Dict, Optional

from . import context as crypto
from .defaults import UA, ssl_ctx


class ApiError(Exception):
    pass


class Client:
    """带 cookie 持久化的简单 HTTP 客户端"""

    def __init__(self, base: str, cookie_file: Optional[str] = None):
        self.base = base.rstrip('/')
        self.jar = http.cookiejar.MozillaCookieJar(cookie_file) if cookie_file else http.cookiejar.CookieJar()
        if cookie_file:
            try:
                self.jar.load(ignore_discard=True, ignore_expires=True)  # type: ignore[attr-defined]
            except Exception:
                pass
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl_ctx()),
            urllib.request.HTTPCookieProcessor(self.jar))
        self.cookie_file = cookie_file

    def save_cookies(self):
        if self.cookie_file:
            try:
                self.jar.save(ignore_discard=True, ignore_expires=True)  # type: ignore[attr-defined]
            except Exception:
                pass

    # ---------- 原始请求 ----------
    def raw(self, path: str, method: str = 'GET', data: Any = None,
            headers: Optional[Dict[str, str]] = None, timeout: int = 30) -> str:
        url = path if path.startswith('http') else self.base + path
        body = None
        hdrs = {'User-Agent': UA, 'Accept': '*/*'}
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            hdrs['Content-Type'] = 'application/json'
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        with self.opener.open(req, timeout=timeout) as r:
            raw = r.read()
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            return raw.decode('latin-1')
    # ---------- 信封请求 ----------
    def api(self, path: str, method: str = 'GET', data: Any = None,
            params: Optional[Dict[str, Any]] = None, timeout: int = 30) -> Any:
        """返回信封里的 data（自动解密）；失败抛 ApiError"""
        if params:
            path = path + ('&' if '?' in path else '?') + urllib.parse.urlencode(params)
        txt = self.raw(path, method=method, data=data, timeout=timeout).strip()

        obj = self._decode(txt)
        if not isinstance(obj, dict):
            raise ApiError(f'非信封响应: {txt[:200]}')

        status = obj.get('status')
        if status == 'ok':
            return obj.get('data')
        raise ApiError(f"status={status} message={obj.get('message')}")

    @staticmethod
    def _decode(txt: str) -> Any:
        """尝试 JSON 解析；失败则按密文解密后再解析。

        注意：原站的加密响应体是**带引号的 JSON 字符串**（如 `"vzT4Uy10..."`），
        json.loads 会成功并返回一个 str —— 必须把它当密文解密，
        否则会被误判为"非信封响应"（这个坑吃掉了整个接口采集）。
        """
        if not txt:
            return None
        try:
            obj = json.loads(txt)
            if isinstance(obj, str):          # 带引号的密文
                return json.loads(crypto.decrypt_text(obj))
            return obj
        except json.JSONDecodeError:
            pass
        except Exception:
            pass
        # 可能是未加引号的裸密文
        s = txt.strip().strip('"')
        try:
            return json.loads(crypto.decrypt_text(s))
        except Exception:
            return None
