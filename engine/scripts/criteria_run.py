#!/usr/bin/env python3
"""criteria_run.py —— 声明式判据运行器（机器账 M2 原型 CLI）。

用法：
  python3 scripts/criteria_run.py --rules adapters/sessionhd/criteria.json \
      --artifacts /Users/mac/sessionhd-rebuild --falsify \
      --evidence /Users/mac/sessionhd-rebuild/output/e4/m2_<ts>
  python3 scripts/criteria_run.py --selftest      # 引擎构造用例两态
  ... --only A2,A5                                # 只跑指定规则
退出码：0 全过（含反例自证）· 1 有失败 · 2 参数/环境错误
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import criteria as C  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", help="规则文件（JSON）")
    ap.add_argument("--artifacts", help="被检产物根目录")
    ap.add_argument("--only", default="")
    ap.add_argument("--falsify", action="store_true", help="每条规则做反例自证")
    ap.add_argument("--evidence", default="")
    ap.add_argument("--base", default="http://127.0.0.1:18437")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return C.selftest()
    if not (a.rules and a.artifacts):
        ap.error("需要 --rules 与 --artifacts")
    rules = json.load(open(a.rules, encoding="utf-8"))["rules"]
    if a.only:
        want = {x.strip() for x in a.only.split(",") if x.strip()}
        rules = [r for r in rules if r["id"] in want]
    out = C.run_rules(a.artifacts, rules,
                      evidence_dir=(a.evidence or None),
                      with_falsify=a.falsify, base=a.base)
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    return 0 if out["passed"] == out["rules"] else 1


if __name__ == "__main__":
    sys.exit(main())
