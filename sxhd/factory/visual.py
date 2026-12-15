"""
visual.py — 视觉等价对比（**真做**）

★ 上一版是空壳：数一下 `.js` 个数就写 result='ok'、diff_pct=0.0 —— **硬编码成功**，
  会把「100% 不同」报成「一致」。假成功比没有更糟，所以整段重写。

做法
  1. 截图：线上原站 vs 本地复刻（browser-harness new_tab + capture_screenshot）
  2. 比较：用 **stdlib(zlib)** 解 PNG -> 逐像素差值 -> 差异百分比
  3. 判定：diff <= MAX_DIFF_PIXEL -> 'match'；否则 'mismatch'；
           任一侧取不到图 -> 'unjudgeable'（**不猜**，与 compare_trace 的退出码 2 同一纪律）

用法
  python3 sxhd/factory/visual.py --app screen
  python3 sxhd/factory/visual.py --app screen \
      --online https://screen.sessionhd.com --local http://127.0.0.1:18437/screen/

判据（可证伪）
  · 同一 URL 截两次 -> diff≈0 -> 'match'
  · 两个不同页面   -> diff 大 -> 'mismatch'     （能被证伪，才叫仪器）
"""

import os
import sys
import json
import zlib
import struct
import argparse
import subprocess
from typing import Optional
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from sxhd.util import ensure_dir, ROOT  # noqa: E402

VISUAL_ROOT = os.path.join(ROOT, 'output', 'visual')
MAX_DIFF_PIXEL = 0.005          # 允许 0.5% 像素不同
PIXEL_TOLERANCE = 24            # 单通道差值 <= 此值视为「同色」（抗抗锯齿抖动）
SAMPLE_STEP = 4                 # 每 N 个像素采一个（纯 Python 解滤波器，全量太慢）

DEFAULT_URLS = {
    'admin':     ('https://www.sessionhd.com/admin/',  'http://127.0.0.1:18437/admin/'),
    'client':    ('https://client.sessionhd.com/',     'http://127.0.0.1:18437/client/'),
    'clientapp': ('https://client.sessionhd.com/',     'http://127.0.0.1:18437/clientapp/'),
    'webapps':   ('https://client.sessionhd.com/',     'http://127.0.0.1:18437/webapps/'),
    'screen':    ('https://screen.sessionhd.com/',     'http://127.0.0.1:18437/screen/'),
}


def _now() -> str:
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def decode_png(path: str):
    """解非交错 8bit PNG -> (w, h, channels, bytes)。只用 stdlib。

    只支持 color_type 0/2/4/6、bit_depth 8、非交错 —— 不支持的**直接抛错**，
    绝不「返回个空图然后说一致」。
    """
    raw = open(path, 'rb').read()
    if raw[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('不是 PNG')
    pos, w, h, ctype, idat = 8, None, None, None, b''
    while pos + 8 <= len(raw):
        ln = int.from_bytes(raw[pos:pos + 4], 'big')
        typ = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b'IHDR':
            w, h, depth, ctype, _comp, _filt, inter = struct.unpack('>IIBBBBB', data)
            if depth != 8:
                raise ValueError(f'只支持 8bit（实际 {depth}）')
            if inter:
                raise ValueError('不支持交错 PNG')
        elif typ == b'IDAT':
            idat += data
        elif typ == b'IEND':
            break
    ch = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if ch is None:
        raise ValueError(f'不支持 color_type={ctype}')
    dec = zlib.decompress(idat)
    stride = w * ch
    out = bytearray()
    prev = bytearray(stride)
    p = 0
    for _ in range(h):
        f = dec[p]; p += 1
        line = bytearray(dec[p:p + stride]); p += stride
        if f == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i - ch]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                b = prev[i]
                c = prev[i - ch] if i >= ch else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        out += line
        prev = line
    return w, h, ch, bytes(out)


def pixel_diff(png_a: str, png_b: str) -> dict:
    """逐像素比较，返回 {diff_pct, compared, size_a, size_b}。尺寸不同直接判不可比。"""
    wa, ha, ca, da = decode_png(png_a)
    wb, hb, cb, db = decode_png(png_b)
    info = {'size_a': [wa, ha], 'size_b': [wb, hb]}
    if (wa, ha) != (wb, hb):
        info.update(diff_pct=1.0, compared=0, reason='尺寸不同（视口不一致）')
        return info
    step = max(1, SAMPLE_STEP)
    diff = total = 0
    for y in range(0, ha, step):
        row = y * wa
        for x in range(0, wa, step):
            i = (row + x) * ca
            j = (row + x) * cb
            if (abs(da[i] - db[j]) > PIXEL_TOLERANCE
                    or abs(da[i + 1] - db[j + 1]) > PIXEL_TOLERANCE
                    or abs(da[i + 2] - db[j + 2]) > PIXEL_TOLERANCE):
                diff += 1
            total += 1
    info.update(diff_pct=round(diff / total, 6), compared=total)
    return info


def _shot(url: str, out_dir: str, name: str) -> str:
    """截一张整页图。取不到就抛错（不返回假路径）。"""
    path = os.path.join(out_dir, name + '.png')
    subprocess.run(['browser-harness', 'new_tab', url],
                   capture_output=True, text=True, check=True, timeout=90)
    subprocess.run(['browser-harness', 'capture_screenshot', path],
                   capture_output=True, text=True, check=True, timeout=90)
    if not os.path.exists(path) or os.path.getsize(path) < 100:
        raise RuntimeError(f'截图未生成或过小: {path}')
    return path


def compare(app: str, online: Optional[str] = None, local: Optional[str] = None,
            outdir: Optional[str] = None, shot_online: Optional[str] = None,
            shot_local: Optional[str] = None) -> str:
    d_online, d_local = DEFAULT_URLS.get(app, ('', ''))
    online = online or d_online
    local = local or d_local
    d = outdir or os.path.join(VISUAL_ROOT, _now(), app)
    ensure_dir(d)

    report = {'ts': _now(), 'app': app, 'online': online, 'local': local,
              'result': 'pending', 'diff_pct': None, 'errors': [],
              'policy': {'max_diff': MAX_DIFF_PIXEL, 'tol': PIXEL_TOLERANCE, 'sample_step': SAMPLE_STEP}}
    try:
        if shot_online and shot_local:
            # 已备好图（截图交给别的工具）—— 只做比较，纯函数，可脱离浏览器验证
            report['screenshot_online'] = shot_online
            report['screenshot_local'] = shot_local
        else:
            report['screenshot_online'] = _shot(online, d, 'online')
            report['screenshot_local'] = _shot(local, d, 'local')
    except Exception as e:
        report['result'] = 'unjudgeable'          # ★ 取不到图 -> 不判定，绝不写 ok
        report['errors'].append(f'{type(e).__name__}: {str(e)[:300]}')
    else:
        try:
            info = pixel_diff(report['screenshot_online'], report['screenshot_local'])
            report.update(info)
            report['result'] = 'match' if info['diff_pct'] <= MAX_DIFF_PIXEL else 'mismatch'
        except Exception as e:
            report['result'] = 'unjudgeable'
            report['errors'].append(f'{type(e).__name__}: {str(e)[:300]}')

    fd = os.path.join(d, 'report.json')
    with open(fd, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return fd


def run_all(apps=None, online=None, local=None) -> dict:
    apps = apps or ['admin', 'client', 'screen']
    return {a: compare(a, online, local) for a in apps}


def main():
    ap = argparse.ArgumentParser(description='视觉等价对比（线上 vs 本地）')
    ap.add_argument('--app', default=None, help='只比某端（缺省全比）')
    ap.add_argument('--online', default=None, help='线上 URL（覆盖默认）')
    ap.add_argument('--local', default=None, help='本地 URL（覆盖默认）')
    ap.add_argument('--shot-online', default=None, help='用现成的线上截图，跳过浏览器')
    ap.add_argument('--shot-local', default=None, help='用现成的本地截图，跳过浏览器')
    a = ap.parse_args()
    apps = [a.app] if a.app else ['admin', 'client', 'screen']
    for app in apps:
        fd = compare(app, a.online, a.local,
                     shot_online=a.shot_online, shot_local=a.shot_local) if a.app else compare(app)
        r = json.load(open(fd, encoding='utf-8'))
        print(f"  {app:10} {r['result']:12} diff={r['diff_pct']}  {fd}")
        for e in r['errors']:
            print(f"             ! {e[:120]}")


if __name__ == '__main__':
    main()
