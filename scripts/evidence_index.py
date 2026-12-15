#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据目录治理：按 md5 去重（硬链接，不删文件、不改路径） + 批次索引。

判据（可证伪）：
  ① 同一 md5 的内容在 output/evidence 下只占一个 inode（硬链接共享块）；
  ② 文件路径集合与内容 md5 在治理前后**完全不变**（只换链接，不动名字）；
  ③ output/evidence/README.md 给出批次（顶层子目录）索引：文件数 / 唯一 md5 /
     重复组数；旧批不删。
反例：2026-12-11 实测 104 png / 29 组重复 md5（跨轮累积，同一截图存了多份）；
      `--check` 在治理前必须退 1。

用法：
  python3 scripts/evidence_index.py --selftest   # 构造两态（有/无重复）
  python3 scripts/evidence_index.py --check      # 判据：重复内容是否已去重
  python3 scripts/evidence_index.py --apply      # 去重（硬链接；可重复执行）
  python3 scripts/evidence_index.py --index      # 写 README 批次索引

退出码：check/selftest 0=合规 1=不合规；apply/index 0=完成 2=环境不可用。
"""
import argparse
import hashlib
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVID = os.path.join(ROOT, "output", "evidence")
EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def _files(root):
    out = []
    for base, _dirs, names in os.walk(root):
        for n in names:
            if n.startswith(".") or n == "README.md":
                continue
            p = os.path.join(base, n)
            try:
                if os.path.isfile(p) and os.path.getsize(p) > 0:
                    out.append(p)
            except OSError:
                pass
    return sorted(out)


def _md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _groups(root, exts=None):
    exts = exts if exts is not None else EXTS
    by = {}
    for p in _files(root):
        if exts and not p.lower().endswith(exts):
            continue
        by.setdefault(_md5(p), []).append(p)
    return by


def _violations(groups):
    bad = []
    for md5, paths in groups.items():
        inos = {(os.stat(p).st_dev, os.stat(p).st_ino) for p in paths}
        if len(inos) > 1:
            bad.append((md5, paths))
    return bad


def check(root):
    groups = _groups(root)
    bad = _violations(groups)
    total = sum(len(v) for v in groups.values())
    print("EVIDENCE-GOV：%s（文件 %d · 唯一 md5 %d · 重复内容组 %d）"
          % ("PASS" if not bad else "FAIL", total, len(groups), len(bad)))
    for md5, paths in bad[:10]:
        print("  ✗ %s ×%d 份（不同 inode）: %s" % (md5[:12], len(paths),
                                             paths[0]))
    return 0 if not bad else 1


def apply(root):
    groups = _groups(root)
    linked = freed = 0
    for md5, paths in groups.items():
        if len(paths) < 2:
            continue
        canon = paths[0]
        for dup in paths[1:]:
            try:
                if os.stat(dup).st_ino == os.stat(canon).st_ino:
                    continue
                os.unlink(dup)
                os.link(canon, dup)
                linked += 1
            except OSError as e:
                print("  ! 硬链接失败 %s: %s" % (dup, e))
    print("EVIDENCE-GOV-APPLY：硬链接 %d 个文件（内容与路径不变）" % linked)
    return 0


def index(root):
    groups = _groups(root)
    total = sum(len(v) for v in groups.values())
    batches = {}
    for p in _files(root):
        rel = os.path.relpath(p, root)
        top = rel.split(os.sep)[0] if os.sep in rel else "(root)"
        b = batches.setdefault(top, {"files": 0, "md5": set()})
        b["files"] += 1
        try:
            b["md5"].add(_md5(p))
        except OSError:
            pass
    lines = [
        "# output/evidence 索引（自动生成）",
        "",
        "生成时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "",
        "治理口径：同一内容只占一个 inode（硬链接去重），**不删文件、不改路径**；"
        "批次 = 顶层子目录，旧批保留。",
        "",
        "| 批次 | 文件数 | 唯一 md5 |",
        "|---|---|---|",
    ]
    for name in sorted(batches):
        b = batches[name]
        lines.append("| %s | %d | %d |" % (name, b["files"], len(b["md5"])))
    lines += ["", "合计：文件 %d · 唯一 md5 %d" % (total, len(groups)), ""]
    path = os.path.join(root, "README.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("EVIDENCE-GOV-INDEX：%s（文件 %d · 唯一 md5 %d）"
          % (os.path.relpath(path, ROOT), total, len(groups)))
    return 0


def selftest():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="evid-gov-")
    os.makedirs(os.path.join(tmp, "b1"))
    data = b"same-bytes"
    for n in ("a.png", "b.png"):
        with open(os.path.join(tmp, "b1", n), "wb") as f:
            f.write(data)
    with open(os.path.join(tmp, "b1", "c.png"), "wb") as f:
        f.write(b"other-bytes")
    before = sorted(os.path.relpath(p, tmp) for p in _files(tmp))
    rc1 = check(tmp)                 # 有重复 → 必须 1
    rc2 = apply(tmp)
    rc3 = check(tmp)                 # 去重后 → 必须 0
    after = sorted(os.path.relpath(p, tmp) for p in _files(tmp))
    same_names = before == after
    same_bytes = all(open(p, "rb").read() in (data, b"other-bytes")
                     for p in _files(tmp))
    index(tmp)
    ok = (rc1 == 1 and rc2 == 0 and rc3 == 0 and same_names and same_bytes)
    print("SELFTEST：%s（重复态=1 · 去重后=0 · 路径不变=%s · 内容不变=%s）"
          % ("PASS" if ok else "FAIL", same_names, same_bytes))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--index", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not os.path.isdir(EVID):
        print("✗ 缺 output/evidence")
        return 2
    rc = 0
    if a.apply:
        rc |= apply(EVID)
    if a.index:
        rc |= index(EVID)
    if a.check or not (a.apply or a.index):
        rc |= check(EVID)
    return rc


if __name__ == "__main__":
    sys.exit(main())
