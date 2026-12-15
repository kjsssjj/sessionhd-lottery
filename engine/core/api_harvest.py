#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
接口流量采集器 —— 从**真实浏览器的网络流量**里提取 API 清单，再逐个回放抓取。

为什么要它：
  静态分析（analyze.py）只能从 JS 里扫出**字面量**接口路径，
  扫不出拼接出来的、或带分页/查询参数的调用。
  实测真实后台一条活动页就调了 17 个接口，静态分析只认得 12 个里的部分，
  而且**参数完全不同**——例如 `/m/materials` 真身是
      ?category=custom&tag=&name=&type=image&no=1&size=11
  而不是静态分析猜的 ?hudongCode=X（后者永远返回空分页）。

两个阶段：
  1. record()  —— 用浏览器走一遍真实站点，录下所有 XHR/fetch
  2. replay()  —— 用带会话 cookie 的 Client 逐个重放，落盘 raw + 解密
"""
import json
import os
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from .http import ApiError, Client

# 只收这些特征路径（业务接口），滤掉埋点/客服/字典噪声
API_HINT = re.compile(r'/(?:m/|auth/|dictionaries|activity/|customer/)', re.I)
# 明确排除
NOISE = re.compile(r'(?:53kf|kefu|analysis|track|log|report|\.(?:png|jpe?g|gif|svg|ico|css|js|woff2?|ttf|mp4|mp3))', re.I)


def normalize_calls(calls: List[str], origin: str) -> List[Dict[str, Any]]:
    """把原始记录（'GET /m/x?a=1'）去重归一成 [{method,path,params}]"""
    seen = set()
    out = []
    for raw in calls:
        if not raw:
            continue
        parts = raw.strip().split(' ', 1)
        if len(parts) == 2 and parts[0].upper() in ('GET', 'POST', 'PUT', 'DELETE'):
            method, url = parts[0].upper(), parts[1]
        else:
            method, url = 'GET', raw.strip()
        # 只要本站接口
        if url.startswith('http'):
            if not url.startswith(origin):
                continue
            url = url[len(origin):]
        if not url.startswith('/'):
            continue
        if NOISE.search(url) or not API_HINT.search(url):
            continue
        path, _, qs = url.partition('?')
        params = urllib.parse.parse_qs(qs, keep_blank_values=True)
        params = {k: v[0] if len(v) == 1 else v for k, v in params.items()}
        key = (method, path, json.dumps(params, sort_keys=True, ensure_ascii=False))
        if key in seen:
            continue
        seen.add(key)
        out.append({'method': method, 'path': path, 'params': params, 'url': url})
    return out


def _slug(call: Dict[str, Any]) -> str:
    p = re.sub(r'\W+', '_', call['path']).strip('_')
    if call['params']:
        pk = '_'.join(sorted(call['params']))
        p += '__' + re.sub(r'\W+', '_', pk)[:40]
    return p


def replay(origin: str, calls: List[Dict[str, Any]], out_dir: str,
           cookie_file: Optional[str] = None, pause: float = 0.15) -> Dict[str, Any]:
    """逐个重放并落盘"""
    from . import context as crypto
    os.makedirs(out_dir, exist_ok=True)
    cli = Client(origin, cookie_file=cookie_file if cookie_file and os.path.exists(cookie_file) else None)

    res = {'total': len(calls), 'ok': 0, 'empty': 0, 'need_auth': 0,
           'missing': 0, 'error': 0, 'items': {}}

    for c in calls:
        slug = _slug(c)
        try:
            raw = cli.raw(c['url'], method=c['method'])
        except Exception as e:
            res['error'] += 1
            res['items'][c['url']] = f'err {type(e).__name__}'
            continue

        open(os.path.join(out_dir, f'{slug}.raw.json'), 'w', encoding='utf-8').write(raw)

        env = None
        txt = (raw or '').strip()
        try:
            obj = json.loads(txt)
            env = obj if isinstance(obj, dict) else json.loads(crypto.decrypt_text(obj))
        except json.JSONDecodeError:
            try:
                env = json.loads(crypto.decrypt_text(txt.strip('"')))
            except Exception:
                env = None
        except Exception:
            env = None

        if not isinstance(env, dict):
            res['error'] += 1
            res['items'][c['url']] = 'undecodable'
            continue

        json.dump(env, open(os.path.join(out_dir, f'{slug}.json'), 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=1)

        st = env.get('status')
        if st == 'ok':
            res['ok'] += 1
            res['items'][c['url']] = 'ok'
        elif st in ('invalid', '201', '202'):
            res['need_auth'] += 1
            res['items'][c['url']] = 'need_auth'
        else:
            res['error'] += 1
            res['items'][c['url']] = f'status={st}'
        time.sleep(pause)

    cli.save_cookies()
    json.dump(res, open(os.path.join(out_dir, '_summary.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    return res
