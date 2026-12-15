"""core.criteria —— 声明式判据运行器（机器账 M2 原型）。

目的：让判据从「手写 Python 函数」变为「数据规格」：
    rule = {
      "id": "A2",
      "artifacts": [{"key": "manifests", "glob": "data/*_manifest.json",
                     "wrap": "name"}],
      "check": {"expr": "all(... for m in A['manifests'])"},
      "counterexample": {"file_glob": "data/*_manifest.json",
                         "op": "inc", "json_path": ["count"], "by": 1}
    }
运行器负责：装载产物（含 sha256 留证）→ 受限表达式求值 → 反例自证
（把产物复制到临时目录、按 `counterexample` 变异一次，同一表达式必须翻红）。

★ 本模块零站点名词：路径/表达式全部来自 rules 文件（站点知识住 adapters/）。
★ 表达式在**受限命名空间**求值：仅暴露只读 helper（all/any/len/str/
  isinstance/dict/list/set/next + p()/load()），不暴露 __builtins__。
"""
from __future__ import annotations

import glob as _glob
import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_artifacts(root: str, specs: List[dict]):
    """按规格装载产物。返回 (A, evidence)。

    glob（可 wrap='name'）/ dir+pattern：逐文件 JSON；
    text_tree：把 dirs 下 exts 结尾的文本拼成一份（B1 出处扫描用），
    证据记 text_tree:<key> 的 sha256。
    """
    A: Dict[str, Any] = {}
    evid: Dict[str, str] = {}
    for spec in specs:
        key = spec["key"]
        if "glob" in spec:
            items = []
            for p in sorted(_glob.glob(os.path.join(root, spec["glob"]))):
                try:
                    obj = _load_json(p)
                except Exception:
                    continue
                evid[os.path.relpath(p, root)] = _sha(p)
                items.append({"name": os.path.basename(p), "data": obj}
                             if spec.get("wrap") == "name" else obj)
            A[key] = items
        elif "dir" in spec:
            out = {}
            pat = spec.get("pattern", "*.json")
            for p in sorted(_glob.glob(os.path.join(root, spec["dir"], pat))):
                evid[os.path.relpath(p, root)] = _sha(p)
                try:
                    out[os.path.basename(p)] = _load_json(p)
                except Exception:
                    out[os.path.basename(p)] = None
            A[key] = out
        elif "text_tree" in spec:
            exts = tuple(spec.get("exts") or (".js", ".html", ".css"))
            hay = []
            for d in spec["text_tree"]:
                for dirpath, _dd, names in os.walk(os.path.join(root, d)):
                    for n in names:
                        if n.endswith(exts):
                            try:
                                hay.append(open(os.path.join(dirpath, n),
                                                encoding="utf-8",
                                                errors="ignore").read())
                            except OSError:
                                pass
            text = "\n".join(hay)
            A[key] = text
            evid["text_tree:" + key] = hashlib.sha256(
                text.encode("utf-8")).hexdigest()
        else:
            raise ValueError("artifact spec 需要 glob/dir/text_tree: %r" % (spec,))
    return A, evid


def _eval(expr: str, root: str, A: Dict[str, Any]) -> bool:
    # 信任边界：表达式只来自版本库内的规则文件（adapters/*/criteria.json），
    # 不是运行期外部输入；仍禁 dunder 与非受限名字，避免沙箱逃逸。
    if "__" in expr:
        raise ValueError("表达式中禁止 __（dunder）")
    env = {
        "__builtins__": {},
        "A": A,
        "p": lambda rel: os.path.exists(os.path.join(root, rel)),
        "join": os.path.join,
        "all": all, "any": any, "len": len, "str": str, "int": int,
        "isinstance": isinstance, "dict": dict, "list": list, "set": set,
        "next": next, "iter": iter, "sorted": sorted, "bool": bool,
    }
    # 表达式作为 globals 求值：Python 推导式作用域只认 globals，不认 locals。
    return bool(eval(expr, env))


def _http_check(base: str, paths: List[str]) -> Tuple[bool, str]:
    bad = {}
    for p in paths:
        try:
            req = urllib.request.Request(base.rstrip("/") + p, method="GET")
            with urllib.request.urlopen(req, timeout=5) as r:
                code = r.status
        except Exception as e:
            code = type(e).__name__
        if code != 200:
            bad[p] = code
    if bad:
        return False, "非 200: %s" % bad
    return True, "%d/%d 个路径 200" % (len(paths), len(paths))


def run_rule(root: str, rule: dict, base: str = "") -> Tuple[bool, str]:
    check = rule["check"]
    if "http" in check:
        if not base:
            return False, "规则需要 --base 才能跑 HTTP 腿"
        return _http_check(base, check["http"])
    A, _evid = load_artifacts(root, rule["artifacts"])
    try:
        ok = _eval(check["expr"], root, A)
    except Exception as e:
        return False, "表达式异常: %s: %s" % (type(e).__name__, str(e)[:160])
    return ok, "PASS" if ok else "FAIL"


def _copy_inputs(root: str, specs: List[dict], dst: str) -> None:
    import glob as _g
    for spec in specs:
        if "glob" in spec:
            pats = [spec["glob"]]
        elif "dir" in spec:
            pats = [os.path.join(spec["dir"], spec.get("pattern", "*.json"))]
        else:
            # text_tree 只读：软链顶层目录，避免复制数 GB 构建产物。
            for d in spec.get("text_tree") or []:
                src = os.path.join(root, d)
                if not os.path.isdir(src):
                    continue
                out = os.path.join(dst, d)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                try:
                    os.symlink(src, out)
                except FileExistsError:
                    pass
            continue
        for pat in pats:
            for p in _g.glob(os.path.join(root, pat)):
                rel = os.path.relpath(p, root)
                out = os.path.join(dst, rel)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                shutil.copy2(p, out)


def falsify(root: str, rule: dict, base: str = "") -> Tuple[bool, str]:
    """反例自证：同一规则对正常输入必须 PASS、对反例输入必须 FAIL。"""
    ce = rule.get("counterexample")
    if not ce:
        return False, "规则缺 counterexample（判据不可证伪）"
    if "http" in rule["check"]:
        ok_bad, _ = _http_check("http://127.0.0.1:1", rule["check"]["http"])
        if ok_bad:
            return False, "闭合端口竟判 PASS —— HTTP 腿是橡皮图章"
        return True, "闭合端口 127.0.0.1:1 判红"
    ok0, _ = run_rule(root, rule, base)
    if not ok0:
        return False, "基线未通过（%s）——反例无从谈起" % rule["id"]
    tmp = tempfile.mkdtemp(prefix="crit-ce-")
    try:
        _copy_inputs(root, rule["artifacts"], tmp)
        paths = sorted(_glob.glob(os.path.join(tmp, ce["file_glob"])))
        if not paths:
            return False, "反例目标无文件: %s" % ce["file_glob"]
        path = ce.get("json_path") or []
        target = None
        for p in paths:
            try:
                obj = _load_json(p)
            except Exception:
                continue
            if not path:
                target = p
                break
            cur = obj
            for part in path[:-1]:
                cur = cur.get(part) if isinstance(cur, dict) else None
            if isinstance(cur, dict) and path[-1] in cur:
                target = p
                break
        if not target:
            return False, "反例路径不存在: %s" % path
        obj = _load_json(target)
        op = ce.get("op", "set")
        if not path:
            if op == "append" and isinstance(obj, list):
                obj.append(ce.get("value"))
            elif op == "set":
                obj = ce.get("value")
            else:
                return False, "根节点不支持 op=%s" % op
        else:
            cur = obj
            for part in path[:-1]:
                cur = cur[part]
            leaf = path[-1]
            if op == "inc":
                cur[leaf] = cur[leaf] + ce.get("by", 1)
            elif op == "delete":
                cur.pop(leaf, None)
            elif op == "append" and isinstance(cur.get(leaf), list):
                cur[leaf].append(ce.get("value"))
            else:
                cur[leaf] = ce.get("value")
        with open(target, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        ok1, _ = run_rule(tmp, rule)
        if ok1:
            return False, "变异后仍 PASS —— 判据是假的（counterexample 无效）"
        return True, "变异 %s 后翻红" % os.path.relpath(target, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_rules(root: str, rules: List[dict], evidence_dir: Optional[str] = None,
              with_falsify: bool = False, base: str = "") -> Dict[str, Any]:
    rows = []
    for rule in rules:
        if rule["check"].get("http"):
            evid = {"base": base}
        else:
            _A, evid = load_artifacts(root, rule["artifacts"])
        ok, why = run_rule(root, rule, base)
        row = {"id": rule["id"], "ok": ok, "why": why,
               "artifacts": evid}
        if with_falsify:
            f_ok, f_why = falsify(root, rule, base)
            row["falsifier"] = {"ok": f_ok, "why": f_why}
            ok = ok and f_ok
        rows.append(row)
    passed = sum(1 for r in rows if r["ok"])
    out = {"root": root, "rules": len(rows), "passed": passed, "rows": rows}
    print("CRITERIA：%d/%d" % (passed, len(rows)))
    for r in rows:
        bad = []
        if not r["ok"]:
            bad.append(r["why"])
        f = r.get("falsifier")
        if f and not f["ok"]:
            bad.append("反例:" + f["why"])
        print("  %-4s %-4s %s" % (r["id"], "PASS" if r["ok"] else "FAIL",
                                "；".join(bad)[:160]))
    if evidence_dir:
        os.makedirs(evidence_dir, exist_ok=True)
        with open(os.path.join(evidence_dir, "rows.json"), "w",
                  encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print("证据：", os.path.join(evidence_dir, "rows.json"))
    return out


def selftest() -> int:
    tmp = tempfile.mkdtemp(prefix="crit-st-")
    try:
        os.makedirs(os.path.join(tmp, "data"))
        with open(os.path.join(tmp, "data", "admin_manifest.json"), "w") as f:
            json.dump({"count": 2, "files": ["a.js", "b.js"]}, f)
        with open(os.path.join(tmp, "data", "x__env.json"), "w") as f:
            json.dump({"status": "ok", "data": {}}, f)
        os.makedirs(os.path.join(tmp, "output", "admin"))
        for n in ("a.js", "b.js"):
            open(os.path.join(tmp, "output", "admin", n), "w").close()
        rule = {
            "id": "T1",
            "artifacts": [{"key": "manifests",
                           "glob": "data/*_manifest.json", "wrap": "name"}],
            "check": {"expr": "all(m['data']['count'] == len(m['data']['files']) "
                              "and all(p('output/admin/' + x) for x in "
                              "m['data']['files']) for m in A['manifests'])"},
            "counterexample": {"file_glob": "data/*_manifest.json",
                               "op": "inc", "json_path": ["count"], "by": 1},
        }
        ok0, _ = run_rule(tmp, rule)
        f_ok, _ = falsify(tmp, rule)
        bad_rule = dict(rule)
        bad_rule["check"] = {"expr": "True"}
        f_bad, _ = falsify(tmp, bad_rule)
        ok = ok0 and f_ok and not f_bad
        print("CRITERIA-SELFTEST：%s（基线=%s 反例翻红=%s 假判据被识破=%s）"
              % ("PASS" if ok else "FAIL", ok0, f_ok, not f_bad))
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
