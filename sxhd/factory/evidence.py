"""
evidence.py — 证据档案
每个分析/采集/复刻/验证步骤保存证据：
  - 请求日志（HTTP + WS 请求/响应）
  - 响应 JSON 快照（头部 + 关键字段）
  - 浏览器截图
  - 错误记录

目录: output/evidence/<timestamp>/<app>/<step>/
"""

import os
import json
import time
import hashlib
import base64
from datetime import datetime

from sxhd.util import ROOT, ensure_dir

EVIDENCE_ROOT = os.path.join(ROOT, 'output', 'evidence')


def _now():
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def _sha1(s: str) -> str:
    return hashlib.sha1(s.encode('utf-8')).hexdigest()[:12]


def init_evidence(app: str) -> str:
    """初始化证据目录"""
    ts = _now()
    ev_dir = os.path.join(EVIDENCE_ROOT, ts, app)
    ensure_dir(ev_dir)
    return ev_dir


def save_request_log(app: str, step: str, req, resp):
    """保存 HTTP 请求/响应日志"""
    ev_dir = init_evidence(app)
    fd = os.path.join(ev_dir, f'{step}.json')
    log = {
        'ts': _now(),
        'step': step,
        'req': {
            'method': req.method,
            'url': req.url,
            'headers': dict(req.headers),
            'body_preview': (req.get_data(as_text=True)[:2000] if req.get_data else ''),
        },
        'resp': {
            'status': resp.status_code,
            'headers': dict(resp.headers),
            'body_preview': (resp.get_data(as_text=True)[:2000] if resp.get_data else ''),
        },
    }
    with open(fd, 'w', encoding='utf-8') as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    return fd


def save_response_snap(app: str, step: str, data: dict, max_keys: int = 50):
    """保存响应 JSON 快照（仅头部 + 关键字段）"""
    ev_dir = init_evidence(app)
    fd = os.path.join(ev_dir, f'{step}_snap.json')
    if not isinstance(data, dict):
        snap = {'raw': str(data)[:2000]}
    else:
        snap = {}
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                snap[k] = json.dumps(v, ensure_ascii=False)[:500]
            else:
                snap[k] = v
        if len(snap) > max_keys:
            snap = dict(list(snap.items())[:max_keys])
    with open(fd, 'w', encoding='utf-8') as f:
        json.dump(snap, f, ensure_ascii=False, indent=2)
    return fd


def save_screenshot(app: str, step: str, b64_data: str, ext: str = 'png'):
    """保存浏览器截图（base64 → 图片）"""
    ev_dir = init_evidence(app)
    fd = os.path.join(ev_dir, f'{step}_shot.{ext}')
    try:
        with open(fd, 'wb') as f:
            f.write(base64.b64decode(b64_data))
    except Exception:
        pass
    return fd


def save_error(app: str, step: str, error: str):
    """保存错误记录"""
    ev_dir = init_evidence(app)
    fd = os.path.join(ev_dir, f'{step}.error')
    with open(fd, 'w', encoding='utf-8') as f:
        json.dump({
            'ts': _now(),
            'step': step,
            'error': str(error)[:2000],
        }, f, ensure_ascii=False, indent=2)
    return fd


def list_evidence(app: str) -> list[str]:
    """列出当前应用的证据文件"""
    ev_dir = os.path.join(EVIDENCE_ROOT, '', app) if os.path.exists(EVIDENCE_ROOT) else None
    if not ev_dir:
        return []
    files = []
    for root, dirs, filenames in os.walk(os.path.join(EVIDENCE_ROOT, '')):
        if os.path.basename(root) == app:
            for fn in filenames:
                if fn.endswith(('.json', '.png', '.jpg', '.error')):
                    files.append(os.path.join(root, fn))
    return files


def get_evidence_summary(app: str) -> dict:
    """证据摘要"""
    files = list_evidence(app)
    return {
        'app': app,
        'count': len(files),
        'files': files,
    }


if __name__ == '__main__':
    # 测试
    import traceback
    try:
        fd = save_response_snap('admin', 'test_step', {'a': 1, 'b': [1, 2, 3]})
        print(f'✅ 证据保存 OK: {fd}')
    except Exception:
        traceback.print_exc()
        print('❌ 证据保存失败')
