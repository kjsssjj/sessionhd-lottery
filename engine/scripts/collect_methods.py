#!/usr/bin/env python3
"""scripts/collect_methods.py —— 提取接口的真实 HTTP 方法 -> data/decrypted/_methods.json

为什么需要：
  `data/decrypted/<path>.json` 只存了**响应体**，没有方法。
  镜像生成器（adapters/<站>/rebuild.py 的 gen_routes）因此只能猜；猜成 GET 时，
  前端用 POST 调 => 405。典型的：guest/signin/do。

方法从哪来（两个来源，可叠加）：
  1. **静态**：前端产物里的请求封装调用 —— `.post("guest/signin/do")` / `.get(...)`
  2. **动态**：转录器导出的 methods_<app>.json（core/transcript.py 的 method_map）

匹配规则：产物里的路径是**相对**的（`guest/signin/do`），镜像路径是**绝对**的
（`/weixin/guest/signin/do`）=> 按**后缀**匹配。匹配不上就留空，由生成器回落
到「GET+POST 都收」（宽松但不会 405）。

    python3 scripts/collect_methods.py            # 静态提取 + 合并转录方法
    python3 scripts/collect_methods.py --dry-run  # 只看结果不写
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # caiji/
REPO = os.path.dirname(ROOT)                                        # 仓库根（output/ 在这）
DEC = os.path.join(ROOT, 'data', 'decrypted')


def _bundle_globs():
    """前端产物的候选位置。caiji/ 下的 output 可能为空，真产物在仓库根。"""
    pats = []
    for base in (ROOT, REPO):
        for sub in (('*', 'js', '*.js'), ('*', 'app', 'js', '*.js'), ('*', 'assets', '*.js')):
            pats.append(os.path.join(base, 'output', *sub))
    return pats

# .get("a/b") / .post('a/b') / .$http.put(`a/b`) ...  —— 请求封装调用
RE_CALL = re.compile(
    r"""\.(get|post|put|delete|patch)\s*\(\s*["'`]([^"'`]{1,120})["'`]""",
    re.I)
# 同族但在 URL 前的形态： post("a/b")  /  post(url, ...)
RE_CALL2 = re.compile(r"""(?:^|[^\w.$(])(get|post|put|delete|patch)\s*\(\s*["'`]([^"'`]{1,120})["'`]""", re.I)
# 显式 url 字段
RE_URL = re.compile(r"""url\s*:\s*["'`]([^"'`]{1,120})["'`]""", re.I)

METHODS = ('GET', 'POST', 'PUT', 'DELETE', 'PATCH')


def mirror_paths() -> list:
    """镜像路由的路径全集 —— 来自 data/decrypted/ 的文件名（生成器的数据源）。"""
    if not os.path.isdir(DEC):
        return []
    out = []
    for fn in os.listdir(DEC):
        if fn.endswith('.json') and not fn.startswith('_'):
            out.append('/' + fn[:-5].replace('__', '/'))
    return sorted(out)


def bundle_methods() -> tuple:
    """扫前端产物 -> (精确表 {rel_path: METHOD}, 全部相对路径集合)"""
    exact, allpath = {}, set()
    files, seen = [], set()
    for pat in _bundle_globs():
        for f in glob.glob(pat):
            if f not in seen:
                seen.add(f)
                files.append(f)
    for f in files:
        try:
            s = open(f, encoding='utf-8', errors='replace').read()
        except Exception:
            continue
        for rx in (RE_CALL, RE_CALL2):
            for m in rx.finditer(s):
                meth, path = m.group(1).upper(), m.group(2)
                if not path or path.startswith(('http', 'data:', 'blob:', '#', '{', '}')):
                    continue
                allpath.add(path)
                if path not in exact or (exact[path] == 'GET' and meth != 'GET'):
                    exact[path] = meth
    return exact, allpath


def match(abs_path: str, exact: dict, allpath: set):
    """绝对镜像路径 -> 方法（按后缀匹配）。返回 (method, how)。"""
    rel = abs_path.lstrip('/')
    if rel in exact:
        return exact[rel], 'exact'
    # 最长的后缀匹配优先
    best, best_len = None, -1
    for cand, meth in exact.items():
        if rel.endswith(cand) and len(cand) > best_len:
            # 避免把 /a/do 匹配到 /x/a/do 的短尾巴：要求边界对齐
            idx = len(rel) - len(cand)
            if idx == 0 or rel[idx - 1] == '/':
                best, best_len = meth, len(cand)
    if best:
        return best, 'suffix'
    for cand in allpath:
        if rel.endswith(cand):
            idx = len(rel) - len(cand)
            if idx == 0 or rel[idx - 1] == '/':
                return 'GET', 'suffix-get'   # 只在产物里出现过 GET 形态
    return None, 'unknown'


def from_transcripts() -> dict:
    """合并转录器导出的方法（动态来源，优先级最高）。"""
    out = {}
    for f in glob.glob(os.path.join(ROOT, 'data', 'real', 'methods_*.json')):
        try:
            obj = json.loads(open(f, encoding='utf-8').read())
        except Exception:
            continue
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(k, str) and isinstance(v, str):
                    out[k if k.startswith('/') else '/' + k] = v.upper()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='提取接口真实 HTTP 方法')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    paths = mirror_paths()
    exact, allpath = bundle_methods()
    dyn = from_transcripts()
    print(f"  镜像路径 {len(paths)} 条 · 产物方法表 {len(exact)} 条 · 转录方法 {len(dyn)} 条")

    result, how_hist = {}, {}
    for p in paths:
        if p in dyn:
            result[p], how = dyn[p], 'transcript'
        else:
            m, how = match(p, exact, allpath)
            if m:
                result[p] = m
        how_hist[how] = how_hist.get(how, 0) + 1

    non_get = {k: v for k, v in result.items() if v != 'GET'}
    print(f"  命中 {len(result)}/{len(paths)}  来源分布: {how_hist}")
    print(f"  其中**非 GET** {len(non_get)} 条：")
    for k, v in sorted(non_get.items()):
        print(f"    {v:6} {k}")

    if args.dry_run:
        print("  --dry-run，未写盘")
        return 0
    # ★ 两棵 data 树：根 data/ 是「线上服务生成器」读的那棵，
    #   caiji/data/（软链）是重构版读的那棵。方法表两处都要落。
    targets = [os.path.join(DEC, '_methods.json')]
    root_dec = os.path.join(REPO, 'data', 'decrypted')
    if os.path.isdir(root_dec) and os.path.abspath(root_dec) != os.path.abspath(DEC):
        targets.append(os.path.join(root_dec, '_methods.json'))
    os.makedirs(DEC, exist_ok=True)
    for out in targets:
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=1, sort_keys=True)
        print(f"  已写: {out}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
