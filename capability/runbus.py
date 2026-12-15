#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runbus.py —— M0 机器总线：Run 状态机 + 六类 manifest + runs/<id>/ 唯一事实源。

能力 / 判据 / 反例（三行式）
------------------------------
能力：把「①接入 → ②采集 → ③分析 → ④重建 → ⑤验收 → ⑥交付」六段之间的交接
      收成六类 manifest（site / evidence.lock / specs / build / verdict / release），
      每次推进落成 runs/<id>/state.json + events.ndjson，可回放、可对账。
判据：`python3 capability/runbus.py selftest` 输出 BUS-SELFTEST：N/N（N==M）；
      `python3 scripts/verify_bus.py` 输出 BUS：N/M（N==M≥17）且退出 0。
反例（现在会失败）：跳过 capturing 直接 `advance --to analyzed` → BusError；
      evidence 文件被改而清单未重登记 → check B5 红；specs 无 criteria → put 拒绝；
      verdict 有 fail 行 → advance green 拒绝；上游 hash 变了下游未重建 → stale 非空、
      check B11 红；未记 spec-approval 就进 building → 拒绝；未签收就 released → 拒绝。

设计约束（与 SYSTEM-BLUEPRINT §3/§4 对齐，偏差单独注明）
----------------------------------------------------------
· manifest 用 JSON 而非 YAML：本模块零第三方依赖（与 console/server.py 同口径）。
  文件名保留语义：site.json / evidence.lock.json / specs.json / build.json /
  verdict.json / release.json。
· 每段只写自己的 manifest；下游 manifest 用 `inputs` 声明"我基于哪个上游 hash 造的"。
  上游重登记后输入不再相等 → 该段及全部下游进入 stale —— 防「改了证据没重建」的假绿。
· 证据/产物/交付包的本体不进 run 目录也可以：manifest 里 `root` 声明根（相对 run
  目录或绝对路径），check 只读校验 sha/md5，从不改写。
· `blocked-on-human` 记录 resume_to；resume 只能回到打断时的状态（不许借机跳段）。

用法
----
    python3 capability/runbus.py new --site sessionhd --url https://example.com
    python3 capability/runbus.py put <run> --stage evidence --file /path/evidence.lock.json
    python3 capability/runbus.py intervene <run> --kind spec-approval --who me --note "规格通过"
    python3 capability/runbus.py advance <run> --to building
    python3 capability/runbus.py check <run> [--json]
    python3 capability/runbus.py selftest
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
from datetime import datetime

SCHEMA = 1
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ROOT = os.path.join(ROOT, "output", "runs")

STAGES = ["site", "evidence", "specs", "build", "verdict", "release"]
MANIFEST = {
    "site": "site.json",
    "evidence": "evidence.lock.json",
    "specs": "specs.json",
    "build": "build.json",
    "verdict": "verdict.json",
    "release": "release.json",
}

STATES = ["pending", "capturing", "analyzed", "awaiting-spec-approval",
          "building", "verifying", "green", "released", "rejected",
          "blocked-on-human"]
PROGRESS = {"pending": 0, "capturing": 1, "analyzed": 2,
            "awaiting-spec-approval": 3, "building": 4, "verifying": 5,
            "green": 6, "released": 7, "rejected": 3}
ALLOWED = {
    "pending": {"capturing"},
    "capturing": {"analyzed"},
    "analyzed": {"awaiting-spec-approval"},
    "awaiting-spec-approval": {"building", "rejected"},
    "building": {"verifying"},
    "verifying": {"green"},
    "green": {"released"},
    "released": set(),
    "rejected": {"analyzed"},
    "blocked-on-human": set(),          # resume 走 resume_to 动态判定
}
REQUIRED = {
    "capturing": ["site"],
    "analyzed": ["site", "evidence"],
    "awaiting-spec-approval": ["site", "evidence", "specs"],
    "building": ["site", "evidence", "specs"],
    "verifying": ["site", "evidence", "specs", "build"],
    "green": ["site", "evidence", "specs", "build", "verdict"],
    "released": ["site", "evidence", "specs", "build", "verdict", "release"],
    "rejected": ["site", "evidence", "specs"],
}
KINDS = {"login", "spec-approval", "adjudication", "signoff"}
KIND_STAGE = {"login": "site", "spec-approval": "specs",
              "adjudication": "verdict", "signoff": "verdict"}


class BusError(Exception):
    """契约违反（跳段/缺 manifest/hash 不符/门未过）。"""


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------

def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 16), b""):
            h.update(b)
    return h.hexdigest()


def md5_file(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 16), b""):
            h.update(b)
    return h.hexdigest()


def _is_hex(s, n):
    return isinstance(s, str) and len(s) == n and all(c in "0123456789abcdef" for c in s)


def _write_json(path, obj):
    data = (json.dumps(obj, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)
    return data


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _run_dir(run, root=None):
    if os.path.isdir(run):
        return os.path.abspath(run)
    root = root or DEFAULT_ROOT
    p = os.path.join(root, run)
    if not os.path.isdir(p):
        raise BusError("找不到 run：%s" % run)
    return p


def _manifest_path(run, stage):
    return os.path.join(run, "manifests", MANIFEST[stage])


def _load_state(run):
    p = os.path.join(run, "state.json")
    if not os.path.exists(p):
        raise BusError("缺 state.json：%s" % run)
    st = _read_json(p)
    if st.get("schema") != SCHEMA:
        raise BusError("state schema %r != %d" % (st.get("schema"), SCHEMA))
    return st


def _save_state(run, st):
    st["updated_at"] = _now()
    _write_json(os.path.join(run, "state.json"), st)


def _events_path(run):
    return os.path.join(run, "events.ndjson")


def read_events(run):
    p = _events_path(run)
    out = []
    if not os.path.exists(p):
        return out
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def append_event(run, ev):
    evs = read_events(run)
    seq = (evs[-1]["seq"] + 1) if evs else 1
    rec = {"seq": seq, "ts": _now()}
    rec.update(ev)
    with open(_events_path(run), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


# ---------------------------------------------------------------------------
# manifest 形状校验：写错的东西不许进总线（否则下游读到才炸）
# ---------------------------------------------------------------------------

def validate(stage, obj):
    """返回错误串；None = 合法。校验「形状」，不校验真值（真值在 check）。"""
    if not isinstance(obj, dict):
        return "%s 必须是 JSON 对象" % stage
    if stage == "site":
        if not isinstance(obj.get("site"), str) or not obj["site"].strip():
            return "site.site 非空字符串必填"
        url = obj.get("url")
        if not isinstance(url, str) or not (url.startswith("http://") or url.startswith("https://")):
            return "site.url 必须是 http(s) 地址"
        origins = obj.get("origins")
        if not isinstance(origins, list) or not origins:
            return "site.origins 必须是非空数组（至少一个端）"
        if not all(isinstance(x, str) and x.strip() for x in origins):
            return "site.origins 每项必须是非空字符串"
    elif stage == "evidence":
        files = obj.get("files")
        if not isinstance(files, list) or not files:
            return "evidence.files 必须是非空数组（什么证据都没有=空口）"
        for i, f in enumerate(files):
            if not isinstance(f, dict) or not isinstance(f.get("path"), str):
                return "evidence.files[%d] 缺 path" % i
            if not _is_hex(f.get("sha256"), 64):
                return "evidence.files[%d].sha256 必须是 64 位小写 hex" % i
        if "root" in obj and not isinstance(obj["root"], str):
            return "evidence.root 必须是字符串"
    elif stage == "specs":
        specs = obj.get("specs")
        if not isinstance(specs, list) or not specs:
            return "specs.specs 必须是非空数组"
        for i, s in enumerate(specs):
            if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"].strip():
                return "specs.specs[%d] 缺 id" % i
            crit = s.get("criteria")
            if not isinstance(crit, list) or not crit or not all(
                    isinstance(c, str) and c.strip() for c in crit):
                return "specs.specs[%d].criteria 必须是非空字符串数组（无判据即非规格）" % i
        inputs = obj.get("inputs")
        if not isinstance(inputs, dict) or not _is_hex(inputs.get("evidence"), 64):
            return "specs.inputs.evidence 必须是 64 位 hex（规格必须声明基于哪份证据）"
    elif stage == "build":
        inputs = obj.get("inputs")
        if not isinstance(inputs, dict):
            return "build.inputs 必填"
        for k in ("evidence", "specs"):
            if not _is_hex(inputs.get(k), 64):
                return "build.inputs.%s 必须是 64 位 hex" % k
        outs = obj.get("outputs")
        if not isinstance(outs, list) or not outs:
            return "build.outputs 必须是非空数组（重建了什么？）"
        for i, o in enumerate(outs):
            if not isinstance(o, dict) or not isinstance(o.get("path"), str):
                return "build.outputs[%d] 缺 path" % i
            if not _is_hex(o.get("md5"), 32):
                return "build.outputs[%d].md5 必须是 32 位小写 hex" % i
        if "root" in obj and not isinstance(obj["root"], str):
            return "build.root 必须是字符串"
    elif stage == "verdict":
        inputs = obj.get("inputs")
        if not isinstance(inputs, dict) or not _is_hex(inputs.get("build"), 64):
            return "verdict.inputs.build 必须是 64 位 hex（验收必须指名验的是哪个 build）"
        rows = obj.get("rows")
        if not isinstance(rows, list) or not rows:
            return "verdict.rows 必须是非空数组"
        npass = 0
        for i, r in enumerate(rows):
            if not isinstance(r, dict) or not isinstance(r.get("id"), str):
                return "verdict.rows[%d] 缺 id" % i
            if not isinstance(r.get("ok"), bool):
                return "verdict.rows[%d].ok 必须是布尔" % i
            npass += 1 if r["ok"] else 0
        counts = obj.get("counts")
        if not isinstance(counts, dict) or not isinstance(counts.get("pass"), int) \
                or not isinstance(counts.get("fail"), int):
            return "verdict.counts.pass/fail 必须是整数"
        if counts["pass"] != npass or counts["fail"] != len(rows) - npass:
            return "verdict.counts 与 rows 不符（pass=%d fail=%d rows=%d）" % (
                counts["pass"], counts["fail"], len(rows))
        if not isinstance(obj.get("exit_code"), int):
            return "verdict.exit_code 必须是整数"
    elif stage == "release":
        inputs = obj.get("inputs")
        if not isinstance(inputs, dict) or not _is_hex(inputs.get("verdict"), 64):
            return "release.inputs.verdict 必须是 64 位 hex"
        pkg = obj.get("package")
        if not isinstance(pkg, dict) or not isinstance(pkg.get("path"), str):
            return "release.package.path 必填"
        if not _is_hex(pkg.get("sha256"), 64):
            return "release.package.sha256 必须是 64 位 hex"
        if "root" in obj and not isinstance(obj["root"], str):
            return "release.root 必须是字符串"
    return None


def _rel(root, relpath):
    """root 内相对路径解析（禁 .. 逃逸）。"""
    base = os.path.abspath(root)
    full = os.path.abspath(os.path.join(base, relpath))
    if os.path.commonpath([base, full]) != base:
        raise BusError("路径逃逸 root：%s" % relpath)
    return full


def _check_manifest_files(run, stage, obj, algo="sha256"):
    """按 manifest 校验本体文件（只读）。返回错误串列表。"""
    errs = []
    root = obj.get("root", ".")
    if not os.path.isabs(root):
        root = os.path.join(run, root)
    if stage == "evidence":
        pairs = [(f["path"], f["sha256"]) for f in obj["files"]]
    elif stage == "build":
        pairs = [(o["path"], o["md5"]) for o in obj["outputs"]]
    elif stage == "release":
        pairs = [(obj["package"]["path"], obj["package"]["sha256"])]
    else:
        return errs
    for relpath, want in pairs:
        try:
            full = _rel(root, relpath)
        except BusError as e:
            errs.append(str(e))
            continue
        if not os.path.isfile(full):
            errs.append("缺文件 %s" % relpath)
            continue
        got = sha256_file(full) if algo == "sha256" else md5_file(full)
        if got != want:
            errs.append("%s %s=%s != manifest %s" % (relpath, algo, got[:12], want[:12]))
    return errs


# ---------------------------------------------------------------------------
# Run 生命周期
# ---------------------------------------------------------------------------

def new_run(root, site, url, origins=None):
    if not isinstance(site, str) or not site.strip():
        raise BusError("site 非空必填")
    if not (isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))):
        raise BusError("url 必须是 http(s) 地址")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    run = os.path.join(os.path.abspath(root), run_id)
    os.makedirs(os.path.join(run, "manifests"), exist_ok=False)
    st = {"schema": SCHEMA, "run_id": run_id, "site": site, "url": url,
          "state": "pending", "resume_to": None, "hashes": {}, "stale": [],
          "interventions": [], "created_at": _now(), "updated_at": _now()}
    _save_state(run, st)
    append_event(run, {"type": "run", "site": site, "url": url})
    return run


def put_obj(run, stage, obj, src="<mem>", auto_check=True):
    """登记一段产物：形状校验 → 落 manifests/<file> → 记 hash/事件 → 重算 stale。"""
    if stage not in STAGES:
        raise BusError("未知 stage %r（合法：%s）" % (stage, "/".join(STAGES)))
    if auto_check:
        err = validate(stage, obj)
        if err:
            raise BusError(err)
    run = _run_dir(run)
    data = _write_json(_manifest_path(run, stage), obj)
    sha = _sha256_bytes(data)
    st = _load_state(run)
    st["hashes"][stage] = sha
    _save_state(run, st)
    append_event(run, {"type": "manifest", "stage": stage, "sha256": sha,
                       "src": os.path.basename(src)})
    refresh_stale(run, st)
    return sha


def put_file(run, stage, path):
    if not os.path.isfile(path):
        raise BusError("找不到 manifest 源文件：%s" % path)
    try:
        obj = _read_json(path)
    except Exception as e:
        raise BusError("manifest 不是合法 JSON：%s" % e)
    return put_obj(run, stage, obj, src=path)


def compute_stale(st, run):
    """按 inputs 声明重算过期链；上游 stale 传染全部下游。"""
    stale, upstream_bad, cur = [], False, st.get("hashes") or {}
    for stage in STAGES:
        if stage not in cur:
            continue
        p = _manifest_path(run, stage)
        bad = upstream_bad
        if os.path.exists(p):
            try:
                man = _read_json(p)
            except Exception:
                man = {}
            for k, v in (man.get("inputs") or {}).items():
                if cur.get(k) != v:
                    bad = True
        else:
            bad = True
        if bad:
            stale.append(stage)
            upstream_bad = True
    return stale


def refresh_stale(run, st=None):
    st = st or _load_state(run)
    new = compute_stale(st, run)
    if new != st.get("stale", []):
        st["stale"] = new
        _save_state(run, st)
        append_event(run, {"type": "stale", "stale": new})
    return new


def _need_intervention(st, kind, stage):
    sha = (st.get("hashes") or {}).get(stage)
    for it in reversed(st.get("interventions") or []):
        if it.get("kind") == kind and it.get("sha") == sha and sha:
            return it
    raise BusError("缺人工门：%s（且必须对应当前 %s 的 hash）" % (kind, stage))


def intervene(run, kind, who="human", note="", stage=None):
    if kind not in KINDS:
        raise BusError("未知介入类型 %r（合法：%s）" % (kind, "/".join(sorted(KINDS))))
    run = _run_dir(run)
    st = _load_state(run)
    stage = stage or KIND_STAGE[kind]
    rec = {"ts": _now(), "kind": kind, "who": who, "note": note,
           "stage": stage, "sha": (st.get("hashes") or {}).get(stage)}
    st.setdefault("interventions", []).append(rec)
    _save_state(run, st)
    append_event(run, {"type": "intervention", "kind": kind, "who": who,
                       "stage": stage, "sha": rec["sha"]})
    return rec


def _required_ok(st, run, to):
    for stage in REQUIRED.get(to, []):
        p = _manifest_path(run, stage)
        if not os.path.exists(p):
            raise BusError("目标状态 %s 要求先登记 manifest：%s" % (to, MANIFEST[stage]))
        if st["hashes"].get(stage) != sha256_file(p):
            raise BusError("manifest %s 与 state 记录的 hash 不符（被手改？）" % stage)


def advance(run, to, note=""):
    run = _run_dir(run)
    st = _load_state(run)
    cur = st["state"]
    if to not in STATES:
        raise BusError("未知状态 %r" % to)
    if to == "blocked-on-human":
        if cur in ("released", "blocked-on-human"):
            raise BusError("状态 %s 不能进入 blocked-on-human" % cur)
    elif cur == "blocked-on-human":
        resume_to = st.get("resume_to")
        if to != resume_to:
            raise BusError("blocked 只能 resume 回 %r，不许跳到 %r" % (resume_to, to))
    elif to not in ALLOWED[cur]:
        raise BusError("非法迁移：%s -> %s（允许：%s）"
                       % (cur, to, ",".join(sorted(ALLOWED[cur])) or "无"))
    _required_ok(st, run, to)

    if to == "building":
        _need_intervention(st, "spec-approval", "specs")
    elif to == "verifying":
        build = _read_json(_manifest_path(run, "build"))
        for k in ("evidence", "specs"):
            if build["inputs"][k] != st["hashes"].get(k):
                raise BusError("build.inputs.%s 已过期（上游重登记后未重建）" % k)
    elif to == "green":
        man = _read_json(_manifest_path(run, "verdict"))
        if man["exit_code"] != 0 or man["counts"]["fail"] != 0:
            raise BusError("verdict 未全绿（exit_code=%s fail=%s），不能进 green"
                           % (man["exit_code"], man["counts"]["fail"]))
        if man["inputs"]["build"] != st["hashes"].get("build"):
            raise BusError("verdict 不是对当前 build 的验收")
        if compute_stale(st, run):
            raise BusError("上游已变、下游未重建（stale=%s），不能进 green"
                           % ",".join(compute_stale(st, run)))
    elif to == "released":
        _need_intervention(st, "signoff", "verdict")
        rel = _read_json(_manifest_path(run, "release"))
        if rel["inputs"]["verdict"] != st["hashes"].get("verdict"):
            raise BusError("release 不是对当前 verdict 的封口")
        errs = _check_manifest_files(run, "release", rel)
        if errs:
            raise BusError("release 包校验失败：" + "；".join(errs))

    st["state"] = to
    if cur == "blocked-on-human":
        st["resume_to"] = None
    if to == "blocked-on-human":
        st["resume_to"] = cur
    _save_state(run, st)
    append_event(run, {"type": "transition", "from": cur, "to": to, "note": note})
    return st


def block(run, note=""):
    return advance(run, "blocked-on-human", note=note)


def resume(run, note=""):
    st = _load_state(_run_dir(run))
    if st["state"] != "blocked-on-human":
        raise BusError("只有 blocked-on-human 能 resume（当前 %s）" % st["state"])
    return advance(run, st["resume_to"], note=note)


# ---------------------------------------------------------------------------
# 对账 check：13 项，任何一项红 = 这个 run 不可信
# ---------------------------------------------------------------------------

def check(run):
    run = _run_dir(run)
    st = _load_state(run)
    items = []

    def add(cid, ok, msg):
        items.append({"id": cid, "ok": bool(ok), "msg": msg})

    ok1 = st.get("schema") == SCHEMA and st.get("state") in STATES \
        and bool(st.get("site")) and str(st.get("url", "")).startswith(("http://", "https://"))
    add("B1", ok1, "state=%s site=%s" % (st.get("state"), st.get("site")))

    evs = read_events(run)
    seqs = [e.get("seq") for e in evs]
    ok2 = seqs == list(range(1, len(evs) + 1))
    add("B2", ok2, "events=%d seq=%s" % (len(evs), "连续" if ok2 else seqs[:8]))

    cur, bad_tr = "pending", []
    for e in evs:
        if e.get("type") != "transition":
            continue
        if e.get("from") != cur:
            bad_tr.append("from=%s 期望 %s" % (e.get("from"), cur))
        cur = e.get("to")
    ok3 = not bad_tr and cur == st["state"]
    add("B3", ok3, "迁移链回放终态=%s%s" % (cur, "" if ok3 else "；" + "；".join(bad_tr[:3])))

    req = REQUIRED.get(st["state"], [])
    missing = [MANIFEST[s] for s in req if not os.path.exists(_manifest_path(run, s))]
    drift = []
    for stage, sha in (st.get("hashes") or {}).items():
        p = _manifest_path(run, stage)
        if os.path.exists(p) and sha256_file(p) != sha:
            drift.append(stage)
    add("B4", not missing and not drift,
        "必备 %d 份%s%s" % (len(req), "齐" if not missing else "缺 " + ",".join(missing),
                          "" if not drift else "；手改 " + ",".join(drift)))

    ev_errs = []
    if os.path.exists(_manifest_path(run, "evidence")):
        try:
            ev_errs = _check_manifest_files(run, "evidence",
                                            _read_json(_manifest_path(run, "evidence")))
        except BusError as e:
            ev_errs = [str(e)]
    add("B5", not ev_errs, "证据 hash 锁 %s" % ("全对" if not ev_errs else "；".join(ev_errs[:3])))

    spec_err = ""
    if os.path.exists(_manifest_path(run, "specs")):
        spec_err = validate("specs", _read_json(_manifest_path(run, "specs"))) or ""
    add("B6", not spec_err, "规格判据 %s" % ("齐全" if not spec_err else spec_err))

    build_err = []
    if os.path.exists(_manifest_path(run, "build")):
        b = _read_json(_manifest_path(run, "build"))
        for k in ("evidence", "specs"):
            if b["inputs"].get(k) != st["hashes"].get(k):
                build_err.append("%s 过期" % k)
    add("B7", not build_err, "build inputs %s" % ("与当前上游一致" if not build_err
                                                  else "；".join(build_err)))

    verr = ""
    verdict = None
    if os.path.exists(_manifest_path(run, "verdict")):
        verdict = _read_json(_manifest_path(run, "verdict"))
        verr = validate("verdict", verdict) or ""
        if verdict["inputs"].get("build") != st["hashes"].get("build"):
            verr = verr or "verdict 不是对当前 build 的验收"
    add("B8", not verr, "verdict 形状 %s" % ("一致" if not verr else verr))

    if st["state"] in ("green", "released"):
        ok9 = bool(verdict) and verdict["exit_code"] == 0 and verdict["counts"]["fail"] == 0
        msg9 = "green 门：exit_code=%s fail=%s" % (
            verdict["exit_code"] if verdict else "缺", verdict["counts"]["fail"] if verdict else "-")
    else:
        ok9, msg9 = True, "未到 green（不适用）"
    add("B9", ok9, msg9)

    calc = compute_stale(st, run)
    ok10 = calc == (st.get("stale") or [])
    add("B10", ok10, "stale 台账 %s" % (calc if ok10 else "记录=%s 实算=%s"
                                       % (st.get("stale"), calc)))
    ok11 = not calc
    add("B11", ok11, "无过期产物%s" % ("" if ok11 else "（stale=" + ",".join(calc) + "）"))

    rel_errs = []
    if os.path.exists(_manifest_path(run, "release")):
        rel = _read_json(_manifest_path(run, "release"))
        if rel["inputs"].get("verdict") != st["hashes"].get("verdict"):
            rel_errs.append("inputs.verdict 非当前 verdict")
        rel_errs += _check_manifest_files(run, "release", rel)
    add("B12", not rel_errs, "交付包 %s" % ("哈希对" if not rel_errs else "；".join(rel_errs[:3])))

    gate_errs = []
    prog = PROGRESS.get(st["state"], PROGRESS.get(st.get("resume_to") or "", -1))
    if prog >= PROGRESS["building"]:
        try:
            _need_intervention(st, "spec-approval", "specs")
        except BusError as e:
            gate_errs.append(str(e))
    if st["state"] == "released":
        try:
            _need_intervention(st, "signoff", "verdict")
        except BusError as e:
            gate_errs.append(str(e))
    add("B13", not gate_errs, "人工门 %s" % ("有效" if not gate_errs else "；".join(gate_errs)))

    return all(it["ok"] for it in items), items


def status(run):
    run = _run_dir(run)
    st = _load_state(run)
    evs = read_events(run)
    return {"run": run, "run_id": st["run_id"], "site": st["site"], "url": st["url"],
            "state": st["state"], "stale": st.get("stale") or [],
            "hashes": {k: v[:12] for k, v in (st.get("hashes") or {}).items()},
            "interventions": len(st.get("interventions") or []),
            "events": len(evs)}


# ---------------------------------------------------------------------------
# 自检：正例走完 released + 11 个构造反例（每个都必须照预期失败/红）
# ---------------------------------------------------------------------------

def _mk(root, sub):
    return new_run(os.path.join(root, sub), "demo", "https://demo.test",
                   origins=["demo.test"])


def _site(run):
    put_obj(run, "site", {"schema": SCHEMA, "site": "demo", "url": "https://demo.test",
                          "origins": ["demo.test", "client.demo.test"]})


def _evidence(run, tag="v1"):
    evdir = os.path.join(run, "ev")
    os.makedirs(evdir, exist_ok=True)
    p = os.path.join(evdir, "trace.txt")
    with open(p, "w", encoding="utf-8") as f:
        f.write("evidence-%s\n" % tag)
    put_obj(run, "evidence", {"schema": SCHEMA, "root": ".",
                              "files": [{"path": "ev/trace.txt",
                                         "sha256": sha256_file(p)}]})


def _specs(run):
    st = _load_state(run)
    put_obj(run, "specs", {"schema": SCHEMA,
                           "inputs": {"evidence": st["hashes"]["evidence"]},
                           "specs": [{"id": "R1", "criteria": ["渲染=原站", "写接口真落库"]}]})


def _build(run):
    st = _load_state(run)
    outdir = os.path.join(run, "out")
    os.makedirs(outdir, exist_ok=True)
    p = os.path.join(outdir, "app.txt")
    with open(p, "w", encoding="utf-8") as f:
        f.write("built\n")
    put_obj(run, "build", {"schema": SCHEMA, "root": ".",
                           "inputs": {"evidence": st["hashes"]["evidence"],
                                      "specs": st["hashes"]["specs"]},
                           "outputs": [{"path": "out/app.txt", "md5": md5_file(p)}]})


def _verdict(run, ok=True, exit_code=0):
    st = _load_state(run)
    rows = [{"id": "J1", "ok": True}]
    if not ok:
        rows.append({"id": "J2", "ok": False})
    put_obj(run, "verdict", {"schema": SCHEMA,
                             "inputs": {"build": st["hashes"]["build"]},
                             "rows": rows, "exit_code": exit_code,
                             "counts": {"pass": sum(1 for r in rows if r["ok"]),
                                        "fail": sum(1 for r in rows if not r["ok"])}})


def _release(run, sha=None):
    st = _load_state(run)
    p = os.path.join(run, "pkg.tar")
    with open(p, "w", encoding="utf-8") as f:
        f.write("package\n")
    put_obj(run, "release", {"schema": SCHEMA, "root": ".",
                             "inputs": {"verdict": st["hashes"]["verdict"]},
                             "package": {"path": "pkg.tar",
                                         "sha256": sha or sha256_file(p)}})


def _prefix(root, sub, stop):
    """按状态机走到 stop；返回 run。stop ∈ capturing/analyzed/awaiting/building/verifying/green/released。"""
    run = _mk(root, sub)
    _site(run)
    advance(run, "capturing")
    if stop == "capturing":
        return run
    _evidence(run)
    advance(run, "analyzed")
    if stop == "analyzed":
        return run
    _specs(run)
    advance(run, "awaiting-spec-approval")
    if stop == "awaiting":
        return run
    intervene(run, "spec-approval", who="selftest", note="规格通过")
    advance(run, "building")
    if stop == "building":
        return run
    _build(run)
    advance(run, "verifying")
    if stop == "verifying":
        return run
    _verdict(run)
    advance(run, "green")
    if stop == "green":
        return run
    _release(run)
    intervene(run, "signoff", who="selftest", note="签收")
    advance(run, "released")
    return run


def selftest():
    tmp = tempfile.mkdtemp(prefix="runbus-selftest-")
    cases = []

    def case(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:                     # 未预期异常也算红，不许吞
            ok, detail = False, "%s: %s" % (type(e).__name__, e)
        cases.append((name, ok, detail))

    def s1():
        run = _prefix(tmp, "s1", "released")
        ok, items = check(run)
        return ok and len(items) == 13, "released · check %d/13" % sum(i["ok"] for i in items)

    def s2():
        run = _mk(tmp, "s2")
        try:
            advance(run, "analyzed")
            return False, "pending -> analyzed 竟然被接受"
        except BusError:
            return True, "跳段被拒"

    def s3():
        run = _mk(tmp, "s3")
        try:
            advance(run, "capturing")
            return False, "无 site 也进了 capturing"
        except BusError:
            return True, "缺 site manifest 被拒"

    def s4():
        run = _prefix(tmp, "s4", "analyzed")
        with open(os.path.join(run, "ev", "trace.txt"), "a", encoding="utf-8") as f:
            f.write("tampered\n")
        ok, items = check(run)
        red = {i["id"] for i in items if not i["ok"]}
        return (not ok) and "B5" in red, "篡改证据 → 红项 %s" % (sorted(red) or "无")

    def s5():
        run = _prefix(tmp, "s5", "analyzed")
        st = _load_state(run)
        try:
            put_obj(run, "specs", {"inputs": {"evidence": st["hashes"]["evidence"]},
                                   "specs": [{"id": "R1", "criteria": []}]})
            return False, "无 criteria 的规格被登记"
        except BusError:
            return True, "规格无判据被拒"

    def s6():
        run = _prefix(tmp, "s6", "awaiting")
        try:
            advance(run, "building")
            return False, "未审批也进了 building"
        except BusError:
            return True, "缺 spec-approval 被拒"

    def s7():
        run = _prefix(tmp, "s7", "verifying")
        _verdict(run, ok=False, exit_code=1)
        try:
            advance(run, "green")
            return False, "红 verdict 也进了 green"
        except BusError:
            return True, "红 verdict 被拒"

    def s8():
        run = _prefix(tmp, "s8", "green")
        _evidence(run, tag="v2")                  # 上游重登记，下游未重建
        st = _load_state(run)
        ok, items = check(run)
        red = {i["id"] for i in items if not i["ok"]}
        want = {"specs", "build", "verdict"}
        return (not ok) and want.issubset(set(st["stale"])) and "B11" in red, \
            "stale=%s 红项 %s" % (st["stale"], sorted(red))

    def s9():
        run = _prefix(tmp, "s9", "capturing")
        evs = read_events(run)
        evs[-1]["seq"] += 2                       # 人为断号
        with open(_events_path(run), "w", encoding="utf-8") as f:
            for e in evs:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        ok, items = check(run)
        red = {i["id"] for i in items if not i["ok"]}
        return (not ok) and "B2" in red, "断号 → 红项 %s" % (sorted(red) or "无")

    def s10():
        run = _prefix(tmp, "s10", "building")
        try:
            put_obj(run, "build", {"inputs": {"evidence": "0" * 64},
                                   "outputs": [{"path": "x", "md5": "0" * 32}]})
            return False, "build 缺 specs 输入也被登记"
        except BusError:
            return True, "build.inputs 缺项被拒"

    def s11():
        run = _prefix(tmp, "s11", "green")
        _release(run)
        try:
            advance(run, "released")
            return False, "未签收也 released"
        except BusError:
            return True, "缺 signoff 被拒"

    def s12():
        run = _prefix(tmp, "s12", "green")
        _release(run, sha="f" * 64)               # 包哈希与本体不符
        intervene(run, "signoff", who="selftest")
        try:
            advance(run, "released")
            return False, "坏包也 released"
        except BusError:
            return True, "交付包哈希不符被拒"

    for name, fn in [("S1 全链 released+check", s1), ("S2 跳段拒绝", s2),
                     ("S3 缺 site 拒绝", s3), ("S4 证据篡改检出", s4),
                     ("S5 规格无判据拒绝", s5), ("S6 未审批拒绝", s6),
                     ("S7 红 verdict 拒绝", s7), ("S8 stale 传染", s8),
                     ("S9 事件断号检出", s9), ("S10 build 缺 inputs 拒绝", s10),
                     ("S11 未签收拒绝", s11), ("S12 坏包拒绝", s12)]:
        case(name, fn)

    for name, ok, detail in cases:
        print(" %s %-22s %s" % ("✓" if ok else "✗", name, detail))
    n = sum(1 for _, ok, _ in cases if ok)
    print("BUS-SELFTEST：%d/%d" % (n, len(cases)))
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if n == len(cases) else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _print_check(run, as_json):
    ok, items = check(run)
    if as_json:
        print(json.dumps({"ok": ok, "items": items}, ensure_ascii=False, indent=1))
    else:
        for it in items:
            print(" %s %-3s %s" % ("✓" if it["ok"] else "✗", it["id"], it["msg"]))
        print("BUS-CHECK：%d/%d" % (sum(1 for i in items if i["ok"]), len(items)))
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="M0 机器总线（run 状态机 + manifests）")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="runs 根（默认 output/runs）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new")
    p.add_argument("--site", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--origin", action="append", default=[])
    p = sub.add_parser("put")
    p.add_argument("run")
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--file", required=True)
    p = sub.add_parser("advance")
    p.add_argument("run")
    p.add_argument("--to", required=True, choices=STATES)
    p.add_argument("--note", default="")
    p = sub.add_parser("intervene")
    p.add_argument("run")
    p.add_argument("--kind", required=True, choices=sorted(KINDS))
    p.add_argument("--who", default="human")
    p.add_argument("--note", default="")
    p = sub.add_parser("block")
    p.add_argument("run")
    p.add_argument("--note", default="")
    p = sub.add_parser("resume")
    p.add_argument("run")
    p.add_argument("--note", default="")
    p = sub.add_parser("status")
    p.add_argument("run")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("check")
    p.add_argument("run")
    p.add_argument("--json", action="store_true")
    sub.add_parser("selftest")

    a = ap.parse_args(argv)
    try:
        if a.cmd == "new":
            run = new_run(a.root, a.site, a.url, origins=a.origin or None)
            print("RUN: %s" % run)
            return 0
        if a.cmd == "selftest":
            return selftest()
        if a.cmd == "put":
            sha = put_file(a.run, a.stage, a.file)
            print("PUT: %s %s..." % (a.stage, sha[:12]))
            return 0
        if a.cmd == "advance":
            st = advance(a.run, getattr(a, "to"), note=a.note)
            print("ADVANCE: -> %s" % st["state"])
            return 0
        if a.cmd == "intervene":
            rec = intervene(a.run, a.kind, who=a.who, note=a.note)
            print("INTERVENE: %s @%s" % (rec["kind"], rec["stage"]))
            return 0
        if a.cmd == "block":
            st = block(a.run, note=a.note)
            print("BLOCK: %s (resume_to=%s)" % (st["state"], st["resume_to"]))
            return 0
        if a.cmd == "resume":
            st = resume(a.run, note=a.note)
            print("RESUME: -> %s" % st["state"])
            return 0
        if a.cmd == "status":
            st = status(a.run)
            if a.json:
                print(json.dumps(st, ensure_ascii=False, indent=1))
            else:
                print("run=%s state=%s stale=%s hashes=%s events=%d"
                      % (st["run_id"], st["state"], st["stale"] or "-",
                         st["hashes"], st["events"]))
            return 0
        if a.cmd == "check":
            return _print_check(_run_dir(a.run), a.json)
    except BusError as e:
        print("✗ %s" % e, file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
