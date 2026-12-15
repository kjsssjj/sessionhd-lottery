"""channels/_http.py — 标准库 HTTP 小工具（不引第三方依赖）。

为什么不用 requests
-------------------
全项目只有 server/material_library.py 延迟 import requests，说明
requests 不是硬依赖。三通道请求频率极低（打款/查物流/发短信），
urllib 足够；把「编解码 + 超时 + 错误归一」收敛在这里，各 provider
只关心业务字段。
"""
import json
import urllib.error
import urllib.parse
import urllib.request


def request(method, url, body=None, headers=None, form=None, timeout=10,
            binary=False):
    """发 HTTP 请求，返回 (status, text_or_bytes, headers_dict)。

    body: dict -> JSON 编码；form: dict -> x-www-form-urlencoded；
    binary=True 时返回 bytes（验签/下载用）。
    """
    hdrs = dict(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode('utf-8')
        hdrs.setdefault('Content-Type',
                        'application/x-www-form-urlencoded; charset=utf-8')
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json; charset=utf-8')
    req = urllib.request.Request(url, data=data, headers=hdrs,
                                 method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            text = raw if binary else raw.decode('utf-8', 'replace')
            return resp.status, text, dict(resp.headers or {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        text = raw if binary else raw.decode('utf-8', 'replace')
        return e.code, text, dict(e.headers or {})
    except Exception as e:                       # 网络层错误统一上抛
        raise RuntimeError('HTTP 请求失败: %s %s -> %s' % (method, url, e))
