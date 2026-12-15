#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
接口采集 —— 把静态分析扫出的 API 逐个请求，保存**原始响应**和**解密后**两份。

为什么要它：
  现在 `data/decrypted/` 里只有 23 个人工解密出来的接口响应。
  接口的真实结构（字段、嵌套、枚举）只能靠这些样本还原成 Mock。
  API 数量随版本变化，人工补不过来——这个模块让它自动化。

产物：
  data/api/<app>/<slug>.raw.json    原始响应（可能是密文）
  data/api/<app>/<slug>.json        {status, message, data} 解密后的信封
  data/api/<app>/_summary.json      本次采集结果（谁成功/谁需要登录）

用法：
  python3 -c "from sxhd.api_capture import collect_apis; collect_apis('.')"
  # 需要登录态的接口会记 need_auth，不阻塞其余接口
"""
import glob
import json
import os
import re
import urllib.error
from typing import Any, Dict, List, Optional, Tuple

from . import context
from .defaults import ssl_ctx
from .http import ApiError, Client

# 只采 GET 接口；带 {} 的是带参路由，跳过
def _usable(path: str) -> bool:
    return '{' not in path and not path.endswith('/')


def _slug(path: str) -> str:
    return re.sub(r'\W+', '_', path).strip('_')


def _load_apis(root: str, app) -> List[str]:
    """从 output/analysis/<app>.json 读接口清单"""
    p = os.path.join(root, 'output', 'analysis', f'{app.name}.json')
    if not os.path.exists(p):
        return []
    try:
        d = json.load(open(p, encoding='utf-8'))
    except Exception:
        return []
    apis = d.get('apis') or []
    if isinstance(apis, dict):
        apis = list(apis)
    out = []
    for a in apis:
        a = a if a.startswith('/') else '/' + a
        if _usable(a):
            out.append(a)
    return sorted(set(out))


def _decode(raw: str) -> Tuple[Optional[Dict], Optional[str]]:
    """返回 (信封 dict, 错误说明)。只认 dict 信封，其余视为不可用。"""
    from . import context as crypto
    txt = (raw or '').strip()
    if not txt:
        return None, 'empty'

    def _as_env(obj: Any) -> Optional[Dict]:
        return obj if isinstance(obj, dict) and 'status' in obj else None

    try:
        env = _as_env(json.loads(txt))
        if env is not None:
            return env, None
    except json.JSONDecodeError:
        pass

    s = txt.strip('"')
    try:
        obj = json.loads(crypto.decrypt_text(s))
    except Exception as e:
        return None, f'decode failed: {e}'
    env = _as_env(obj)
    if env is None:
        return None, f'not an envelope: {type(obj).__name__}'
    return env, None


def collect_apis(root: str, only: Optional[str] = None,
                 cookie_dir: str = 'data') -> Dict[str, Any]:
    """逐个抓取三端接口。

    only: 限定某一端（admin/client/screen）
    """
    out_dir = os.path.join(root, 'data', 'api')
    os.makedirs(out_dir, exist_ok=True)
    summary: Dict[str, Any] = {}

    for app in context.config().APPS:
        if only and app.name != only:
            continue
        apis = _load_apis(root, app)
        if not apis:
            summary[app.name] = {'total': 0, 'note': 'analysis 里没有接口清单'}
            continue

        # 管理员端要 cookie
        cookie_file = os.path.join(root, cookie_dir, f'{app.name}.cookies.txt')
        cli = Client(app.origin, cookie_file=cookie_file if os.path.exists(cookie_file) else None)

        app_dir = os.path.join(out_dir, app.name)
        os.makedirs(app_dir, exist_ok=True)

        res = {'total': len(apis), 'ok': 0, 'need_auth': 0, 'missing': 0,
               'error': 0, 'items': {}}

        for path in apis:
            slug = _slug(path)
            f_raw = os.path.join(app_dir, f'{slug}.raw.json')
            f_dec = os.path.join(app_dir, f'{slug}.json')
            try:
                raw = cli.raw(path)
            except urllib.error.HTTPError as e:
                body = ''
                try:
                    body = e.read().decode('utf-8', 'replace')
                except Exception:
                    pass
                open(f_raw, 'w', encoding='utf-8').write(body)
                env, err = _decode(body)
                status = (env or {}).get('status')
                if status in ('invalid', '201', '202') or '登录' in str((env or {}).get('message', '')):
                    res['need_auth'] += 1
                    res['items'][path] = 'need_auth'
                else:
                    res['missing'] += 1
                    res['items'][path] = f'HTTP {e.code}'
                continue
            except Exception as e:
                res['error'] += 1
                res['items'][path] = f'err {e}'
                continue

            open(f_raw, 'w', encoding='utf-8').write(raw)
            env, err = _decode(raw)
            if env is None:
                res['error'] += 1
                res['items'][path] = err or 'undecodable'
                continue
            json.dump(env, open(f_dec, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            status = env.get('status')
            if status == 'ok':
                res['ok'] += 1
                res['items'][path] = 'ok'
            elif status in ('invalid', '201', '202'):
                res['need_auth'] += 1
                res['items'][path] = 'need_auth'
            else:
                res['error'] += 1
                res['items'][path] = f'status={status}'

        summary[app.name] = res

    json.dump(summary, open(os.path.join(out_dir, '_summary.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    return summary


if __name__ == '__main__':
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    s = collect_apis(root, only=sys.argv[1] if len(sys.argv) > 1 else None)
    print(json.dumps(s, ensure_ascii=False, indent=1))
