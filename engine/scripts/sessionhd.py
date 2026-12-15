#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SessionHD 复刻流水线 —— 统一入口

    python3 scripts/sessionhd.py login      # 登录原站，保存 cookie
    python3 scripts/sessionhd.py collect    # 采集三端（入口 + 资源 + 路径改写）
    python3 scripts/sessionhd.py analyze    # 静态分析（路由 / API / WS router）
    python3 scripts/sessionhd.py recreate   # 生成复刻骨架（Flask + 页面桩）
    python3 scripts/sessionhd.py all        # 依次跑完

    --app admin|client|screen   只处理某端
    --force                     忽略断点，强制重下
    --workers N                 并发数（默认 8）
    --timeout N                 单命令超时时间（秒，默认 300）
    --export-dir DIR            报告导出目录（默认 output/reports）
    --json                      结构化 JSON 输出结果
    --progress                  显示实时进度条
    --quiet                     仅输出最终结果
"""


import argparse
import json
import os
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sxhd.config import APPS, BY_NAME  # noqa: E402
from sxhd import collect as C          # noqa: E402
from core import analyze as A          # noqa: E402  （直接走 core，避免兼容 shim 的静态歧义）

# 适配器声明的 WS 频道补充（站点特定知识住在 adapters/，core 不感知）
try:
    from adapters.sessionhd.site import WS_HINTS  # noqa: E402
except ImportError:                                # 引擎可无适配器运行
    WS_HINTS = ()


def _t():
    return datetime.now().strftime('%H:%M:%S.%f')[:-3]


def _print_progress(msg, total, current, bar_len=30):
    """打印进度条。"""
    pct = current / total if total > 0 else 1.0
    filled = int(bar_len * pct)
    bar = '█' * filled + '░' * (bar_len - filled)
    print(f'\r  [{bar}] {current}/{total} ({pct * 100:.0f}%)  {msg}', end='', flush=True)


def _reset_progress(msg):
    print(f'\r  {" " * 60}  \r', end='', flush=True)


def cmd_collect(args):
    targets = [BY_NAME[args.app]] if args.app else APPS
    results = []
    total = len(targets)
    for i, app in enumerate(targets, 1):
        print(f"\n{'=' * 60}\n=== 采集 {app.label}（{app.name}）\n{'=' * 60}")
        st = C.collect_app(app, ROOT, workers=args.workers, force=args.force)
        if 'error' in st:
            print(f"  ✗ {st['error']}")
            st['success'] = False
        else:
            print(f"  发现 {st['discovered']} 个资源 | 下载 {st['downloaded']} "
                  f"| 跳过 {st['skipped']} | 不存在 {st.get('absent', 0)} "
                  f"| 失败 {st['failed']} | 改写 {st.get('rewritten', st.get('rewritten_js', 0))} "
                  f"| 兼容补丁 {st.get('compat_patched', 0)} | {st.get('elapsed_s', '?')}s")
            st['success'] = st.get('failed', 0) == 0
        results.append(st)
        if args.progress and total > 1:
            _print_progress(f"采集 {app.name}", total, i)
    if args.progress:
        _reset_progress('采集')
    out = os.path.join(ROOT, 'output', 'collect_summary.json')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    merged = {}
    if os.path.exists(out):
        try:
            for r in json.load(open(out, encoding='utf-8')):
                merged[r.get('app')] = r
        except Exception:
            pass
    for r in results:
        merged[r.get('app')] = r
    json.dump(list(merged.values()), open(out, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print(f"\n清单: {out}（共 {len(merged)} 端）")
    return results


def cmd_analyze(args):
    targets = [BY_NAME[args.app]] if args.app else APPS
    an_dir = os.path.join(ROOT, 'output', 'analysis')
    needs = os.path.join(ROOT, 'data', 'real', 'needs_runtime.json')
    results = []
    for app in targets:
        # 变更检测基线 = 上一次分析的同名文件（write_reports 之后才覆盖）
        prev = os.path.join(an_dir, f'{app.name}.json')
        results.append(A.analyze_app(
            app, os.path.join(ROOT, app.local_dir),
            needs_path=needs if os.path.exists(needs) else '',
            prev_path=prev if os.path.exists(prev) else '',
            ws_hints=WS_HINTS))
    paths = A.write_reports(results, an_dir)
    print()
    for r in results:
        if 'error' in r:
            print(f"  ✗ {r['app']}: {r['error']}")
            r['success'] = False
        else:
            print(f"  ✓ {r['app']:8s} 路由 {len(r['routes']):4d} | 页面 {len(r['pages']):4d} "
                  f"| 接口 {len(r['apis']):4d} | WS router {len(r['ws_routers']):3d}")
            r['success'] = True
    print(f"\n报告: {paths['report']}")
    return results


def cmd_login(args):
    from sxhd.login import login
    start = time.time()
    ok = login(ROOT)
    elapsed = time.time() - start
    print('登录成功' if ok else '登录失败')
    return {'success': ok, 'elapsed': elapsed}


def cmd_recreate(args):
    from sxhd.recreate import recreate
    start = time.time()
    written = recreate(ROOT, app=args.app)
    elapsed = time.time() - start
    print(f"\n生成完毕：{len(written)} 个文件")
    return {'success': True, 'elapsed': elapsed, 'files': len(written)}


def cmd_all(args):
    result = {'steps': []}
    r = cmd_login(args)
    result['steps'].append({'name': 'login', 'success': r['success'],
                            'elapsed': r.get('elapsed', 0)})
    r = cmd_collect(args)
    result['steps'].append({'name': 'collect', 'results': r})
    r = cmd_analyze(args)
    result['steps'].append({'name': 'analyze', 'results': r})
    r = cmd_recreate(args)
    result['steps'].append({'name': 'recreate', 'success': r['success'],
                            'elapsed': r.get('elapsed', 0),
                            'files': r.get('files', 0)})
    return result


def cmd_browser(args):
    from sxhd.browser_login import login_auto
    from sxhd.browser_collect import capture_login_page, capture_page
    from sxhd.browser_verify import verify_page

    os.makedirs(f"{ROOT}/output/browser", exist_ok=True)

    # 1. 登录
    print("\n" + "=" * 60)
    print("=== 浏览器登录 ===")
    start = time.time()
    ok = login_auto(
        phone=args.phone,
        password=args.password,
        save_cookies=f"{ROOT}/data/admin.cookies.txt",
        headless=args.headless,
    )
    elapsed = time.time() - start
    print("登录成功" if ok else "登录失败")
    result = {'success': ok, 'elapsed': elapsed}

    # 2. 采集登录页
    print("\n" + "=" * 60)
    print("=== 采集登录页 ===")
    start = time.time()
    capture_login_page(args.phone, args.password, f"{ROOT}/output/browser", "login")
    elapsed = time.time() - start
    result['collect_login'] = {'success': True, 'elapsed': elapsed}

    # 3. 采集主页
    print("\n" + "=" * 60)
    print("=== 采集主页 ===")
    start = time.time()
    for app in APPS:
        capture_page(app.origin, f"{ROOT}/output/browser", app.name)
    elapsed = time.time() - start
    result['collect_pages'] = {'success': True, 'elapsed': elapsed}

    # 4. 验证
    print("\n" + "=" * 60)
    print("=== 浏览器验证 ===")
    start = time.time()
    for app in APPS:
        result_app = verify_page(app.origin, {"title": app.label},
                                 f"{ROOT}/output/browser", app.name)
        status = "✓" if result_app["passed"] else "✗"
        print(f"  [{status}] {app.name}: {result_app['title']}")
        result[app.name] = result_app
    elapsed = time.time() - start
    result['verify'] = {'success': all(
        v.get('passed', False) for v in result.values()
        if isinstance(v, dict) and 'title' in v),
        'elapsed': elapsed}

    return result


def cmd_api(args):
    """采集三端接口的真实响应（原始 + 解密）"""
    from sxhd.api_capture import collect_apis
    s = collect_apis(ROOT, only=args.app)
    print()
    for app_name, r in s.items():
        if 'note' in r:
            print(f"  {app_name:<8} {r['note']}")
            continue
        print(f"  {app_name:<8} 共 {r['total']:>3} | 成功 {r['ok']:>3} "
              f"| 需登录 {r['need_auth']:>3} | 404 {r['missing']:>3} | 错误 {r['error']:>3}")
    print(f"\n落盘: {os.path.join(ROOT, 'data', 'api')}")
    return s


def main():
    ap = argparse.ArgumentParser(description='SessionHD 复刻流水线')
    sub = ap.add_subparsers(dest='cmd', required=True)

    for name, fn in [('login', cmd_login), ('collect', cmd_collect),
                     ('analyze', cmd_analyze), ('recreate', cmd_recreate),
                     ('api', cmd_api),
                     ('browser', cmd_browser), ('all', cmd_all)]:
        p = sub.add_parser(name)
        p.add_argument('--app', choices=[a.name for a in APPS], help='只处理某端')
        p.add_argument('--force', action='store_true', help='强制重下')
        p.add_argument('--workers', type=int, default=8)
        p.add_argument('--timeout', type=int, default=300,
                       help='单命令超时时间（秒，默认 300）')
        p.add_argument('--export-dir', default='output/reports',
                       help='报告导出目录（默认 output/reports）')
        p.add_argument('--json', action='store_true',
                       help='结构化 JSON 输出结果')
        p.add_argument('--progress', action='store_true',
                       help='显示实时进度条')
        p.add_argument('--quiet', action='store_true',
                       help='仅输出最终结果')
        if name == 'browser':
            p.add_argument('--phone', default=None, help='手机号（登录用）')
            p.add_argument('--password', default=None, help='密码（登录用）')
            p.add_argument('--headless', action='store_true', help='无头模式')
        p.set_defaults(func=fn)

    args = ap.parse_args()
    result = args.func(args)

    # 导出报告（所有命令都支持）
    if args.json or args.export_dir:
        export_dir = args.export_dir
        os.makedirs(export_dir, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        if args.json and isinstance(result, dict):
            # 生成完整 JSON 报告
            report_path = os.path.join(export_dir, f'result_{ts}.json')
            json.dump(result, open(report_path, 'w', encoding='utf-8'),
                      ensure_ascii=False, indent=2)
            print(f"\n[导出] JSON 报告: {report_path}")
        # 导出 HTML 报告
        html_path = os.path.join(export_dir, f'result_{ts}.html')
        html = generate_html_report(result, args)
        open(html_path, 'w', encoding='utf-8').write(html)
        print(f"[导出] HTML 报告: {html_path}")

    # 控制台输出格式化
    if not args.quiet and args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def generate_html_report(result, args):
    """生成 HTML 格式的报告。"""
    steps = result.get('steps', []) if isinstance(result, dict) else []
    total_time = sum(s.get('elapsed', 0) for s in steps if isinstance(s, dict) and 'elapsed' in s)

    rows = ''
    for s in steps:
        if isinstance(s, dict):
            name = s.get('name', '?')
            success = s.get('success', False)
            elapsed = s.get('elapsed', 0)
            files = s.get('files', '')
            if name == 'collect':
                results = s.get('results', [])
                files = f"{sum(r.get('downloaded', 0) for r in results)}/{sum(r.get('discovered', 0) for r in results)}"
            elif name == 'analyze':
                files = f"{sum(1 for r in s.get('results', []) if r.get('success'))}/{len(s.get('results', []))}"
            status = '✓ 成功' if success else '✗ 失败'
            rows += f'''<tr>
                <td><strong>{name}</strong></td>
                <td class="{'ok' if success else 'err'}">{status}</td>
                <td class="mono">{elapsed:.2f}s</td>
                <td>{files}</td>
            </tr>'''

    html = f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>SessionHD 复刻结果报告</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans SC', sans-serif;
         background: #0f1115; color: #e1e4ea; padding: 24px; }}
  h1 {{ font-size: 20px; margin-bottom: 8px; }}
  .meta {{ color: #8b90a0; font-size: 12px; margin-bottom: 20px; }}
  .stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .stat {{ background: #1a1d24; border: 1px solid #2d313f; border-radius: 8px; padding: 14px; }}
  .stat .label {{ font-size: 11px; color: #8b90a0; text-transform: uppercase; }}
  .stat .value {{ font-size: 20px; font-weight: 700; margin-top: 4px; }}
  .table {{ width: 100%; border-collapse: collapse; background: #1a1d24; border-radius: 8px; overflow: hidden; }}
  .table th, .table td {{ padding: 10px 12px; border-bottom: 1px solid #2d313f; text-align: left; }}
  .table th {{ background: #232733; color: #8b90a0; font-size: 12px; text-transform: uppercase; }}
  .table tr:last-child td {{ border-bottom: none; }}
  .ok {{ color: #34d399; font-weight: 600; }}
  .err {{ color: #ef4444; font-weight: 600; }}
  .mono {{ font-family: 'JetBrains Mono', monospace; font-size: 11px; }}
  .total {{ font-weight: 700; background: #232733; }}
  .export {{ margin-top: 20px; font-size: 11px; color: #8b90a0; }}
  .export a {{ color: #6366f1; }}
  .footer {{ margin-top: 20px; text-align: center; color: #8b90a0; font-size: 11px; }}
</style>
</head>
<body>
  <h1>📊 SessionHD 复刻结果报告</h1>
  <div class="meta">生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 总耗时: {total_time:.2f}s</div>

  <div class="stats">
    <div class="stat">
      <div class="label">总耗时</div>
      <div class="value">{total_time:.2f}s</div>
    </div>
    <div class="stat">
      <div class="label">成功步骤</div>
      <div class="value">{sum(1 for s in steps if s.get('success'))}/{len(steps)}</div>
    </div>
    <div class="stat">
      <div class="label">失败步骤</div>
      <div class="value">{sum(1 for s in steps if not s.get('success'))}/{len(steps)}</div>
    </div>
    <div class="stat">
      <div class="label">命令行参数</div>
      <div class="value">--app={args.app or 'all'} --force={args.force} --json={args.json}</div>
    </div>
  </div>

  <table class="table">
    <thead>
      <tr>
        <th>步骤</th>
        <th>结果</th>
        <th>耗时</th>
        <th>详情</th>
      </tr>
    </thead>
    <tbody>
      {rows}
    </tbody>
  </table>

  <div class="export">
    报告导出至: <a href="file://{os.path.join(ROOT, args.export_dir, 'result_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.html')}">HTML</a> |
    <a href="file://{os.path.join(ROOT, args.export_dir, 'result_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')}">JSON</a>
  </div>

  <div class="footer">SessionHD 复刻系统 · 控制面板 2026</div>
</body>
</html>'''

    return html


if __name__ == '__main__':
    main()