#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""db_localize.py — 全量数据库本地化采集（线上全实体快照 → 本地 dump + manifest）。

能力 / 判据 / 反例
-------------------
能力：把本地复刻站实现的**每一个** GET 业务接口（口径 = Flask url_map 去重，
      实测 386 条：333 静态 + 53 带参），带各端会话对线上原站逐个重放：
      www(admin) 为主，404 时换端重试（clientapp / client / screen）——
      实测 /alone/setup 只在 client 域 200；400 缺参再用
      `activityId=129015`（/m/activity/* 追加 `hudongCode=setting`）补上下文
      重试（纯 GET 查询）。拿到的**解密后明文**全量落盘到
      `data/db_dump/<ts>/<slug>.json`，并生成 `manifest.json`
      （path / status / kind / origin / bytes / totalElements / count /
      pages / sha1 / attempts / at）。分页接口按 totalElements 翻页取全。
      这就是「全量数据库本地化」的采集底座 —— 本地服务随后可用
      `SESSIONHD_DB_SOURCE=1` 开启 dump 回放（server/db_source.py）。
判据（DB-LOCALIZE 5 项，任一失败退 1；cookie 失效/网络不可用退 2）：
  J1 口径完整：实体 ≥ 360（= 实测 386 的 93%，旧 22 条 KEY_CALLS 口径必红）
     且五组前缀（m/activity、m/customer、auth+alone、dictionaries、其余 m/*）
     各有覆盖；
  J2 可采集成功率 ≥ 90%：ok /（ok + error）。排除类（write-only 405 /
     param-required 补参后仍 400 / absent 四端全 404 / nonjson 2xx 非 JSON）
     不进分母 —— 但**每一类排除都必须带机械证据**，由 J5 单独判；
  J3 分页取全：全部分页实体 落盘 count == totalElements（只取第一页会红）；
  J4 快照完整：manifest 行数 == 枚举实体数，json 文件数 == 成功数；
  J5 排除可证伪：write-only 必须有 HTTP 405 记录；param-required 必须多端
     尝试过且至少一次带参重试仍 400；absent 必须四端全部 404；nonjson 必须
     有 2xx 非 JSON 记录 —— 排除不出证据 = J5 红（防「失败就归类」注水）。
反例（selftest 构造，且都有真实原型）：
  · 实体清单只取 22 条 KEY_CALLS（旧 harvest_api 口径）→ J1 红；
  · 网络瞬断导致 12/100 失败 → J2 红（旧 compare_live 首跑曾 3 条瞬断）；
  · 分页只取第 1 页（total 813 / count 100）→ J3 红；
  · manifest 漏记 1 条（枚举了但没写行）→ J4 红；
  · absent 只试 1 端就记「线上没有」→ J5 红（真实教训：/alone/setup 在
    www 404 但在 client 200，只试一端会把 15 条可采实体误判成「不存在」）。
诚实边界：dump 只采 **GET**（线上写接口不碰，避免污染原站数据）；
  带 <参数> 的路由记 dynamic 跳过（参数实例化需要上下文，见 manifest）；
  param-required 实体存的是「补参后」响应（manifest.params 非空），
  回放层（server/db_source.py）跳过带 params 的实体 —— 绝不拿补参快照
  冒充无参形状。本模块不写 `data/decrypted/`（历史单点快照），新快照进
  `data/db_dump/`。

用法：
    python3 capability/db_localize.py                 # 全量采集（约 5-8 分钟）
    python3 capability/db_localize.py --prefix /m/activity
    python3 capability/db_localize.py --selftest      # 判据自证
    python3 capability/db_localize.py --judge-only <dir>  # 只复核既有 dump
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import time
import urllib.parse
import urllib.request
import http.cookiejar

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, ROOT)

ORIGIN = "https://www.sessionhd.com"
COOKIE = os.path.join(ROOT, "data", "admin.cookies.txt")
DUMP_ROOT = os.path.join(ROOT, "data", "db_dump")
# 多端尝试链：同一站点五端，业务 API 分发在不同域（实测 /alone/setup 只在
# client 域 200，www 404）。只发 GET，绝不写。
ORIGINS = (
    ("www", "https://www.sessionhd.com", "data/admin.cookies.txt"),
    ("clientapp", "https://client.sessionhd.com", "data/clientapp.cookies.txt"),
    ("client", "https://client.sessionhd.com", "data/client.cookies.txt"),
    ("screen", "https://screen.sessionhd.com", "data/screen.cookies.txt"),
)
# 线上唯一真实活动（/m/customer/activities 实测 totalElements=1）
ACTIVITY_ID = "129015"
# hudongCode 取值集来自 setup/activity/hudong 的 hudongCode 字段（'setting'=背景&音乐）
CONTEXT_HUDONG = "setting"
MIN_ENTITIES = 360          # = 实测 386 唯一实体的 ~93%
OK_RATE = 0.90
PAUSE = float(os.environ.get("DB_LOCALIZE_PAUSE", "0.12"))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

PREFIXES = ("/m/activity/", "/m/customer/", "/m/hother/")
GROUPS = {
    "activity": "/m/activity/",
    "customer": "/m/customer/",
    "auth_alone": ("/auth/", "/alone/"),
    "dictionaries": "/dictionaries",
}


# ---------------------------------------------------------------------------
# 实体枚举：本地实现了什么，就对线上采什么（口径即判据）
# ---------------------------------------------------------------------------

def entities(prefix=None):
    """枚举本地 Flask url_map 的 GET 业务路由。返回 [{path, dynamic}]。"""
    # app.py 是平铺导入（import routes/state），需 server/ 在 sys.path 上
    srv = os.path.join(ROOT, "server")
    if srv not in sys.path:
        sys.path.insert(0, srv)
    from server.app import app            # 生成物只读引用，不改
    out, seen = [], set()
    for r in app.url_map.iter_rules():
        if "GET" not in r.methods:
            continue
        rule = str(r.rule).split("?")[0]
        if "//" in rule or rule.startswith("/m/_debug"):
            continue
        if not (rule.startswith(("/m/", "/auth/", "/alone/", "/verifier/"))
                or rule in ("/required", "/dictionaries")):
            continue
        if prefix and not rule.startswith(prefix):
            continue
        dyn = "<" in rule
        if not dyn:
            if rule in seen:
                continue
            seen.add(rule)
        out.append({"path": rule, "dynamic": dyn})
    out.sort(key=lambda x: x["path"])
    return out


# ---------------------------------------------------------------------------
# 线上 GET + 解密 + 分页取全
# ---------------------------------------------------------------------------

def _clients():
    """按端构建 opener：www(admin) / clientapp / client / screen。"""
    return {tag: _client(os.path.join(ROOT, ck)) for tag, _o, ck in ORIGINS}


def _client(cookie):
    jar = http.cookiejar.MozillaCookieJar(cookie)
    jar.load(ignore_discard=True, ignore_expires=True)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    op = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=ctx))
    op.addheaders = [("User-Agent", UA)]
    return op


def _unwrap(raw: bytes):
    """信封解包：json.loads → str（带引号密文）→ 再解一层（坑 4）。"""
    from sxhd import crypto
    obj = json.loads(raw.decode("utf-8", "replace"))
    if isinstance(obj, str):
        obj = json.loads(crypto.decrypt_text(obj.strip('"')))
    return obj


def _safe_unwrap(raw):
    try:
        return _unwrap(raw)
    except Exception:
        return None


def _fetch(op, origin, path):
    """GET 一次。返回 {status, env, bytes}；body 非 JSON 时 status 带 nonjson。"""
    try:
        with op.open(origin + path, timeout=25) as r:
            raw = r.read()
            env = _safe_unwrap(raw)
            st = "HTTP %d" % r.status
            if env is None:
                st += " nonjson"
            return {"status": st, "env": env, "bytes": len(raw)}
    except urllib.error.HTTPError as e:
        # 失败信封也是真值（线上 404 带明文 JSON），尽量留档
        try:
            raw = e.read()
            return {"status": "HTTP %d" % e.code, "env": _safe_unwrap(raw),
                    "bytes": len(raw)}
        except Exception:
            return {"status": "HTTP %d" % e.code, "env": None, "bytes": 0}
    except Exception as e:
        return {"status": "ERR %s: %s" % (type(e).__name__, str(e)[:60]),
                "env": None, "bytes": 0}


def _list_key(env):
    """在 data 里找分页列表键（dataList/list/records…），返回 (key, list, total)。"""
    d = env.get("data") if isinstance(env, dict) else None
    if isinstance(d, list):
        return "__list__", d, None
    if not isinstance(d, dict):
        return None, None, None
    total = d.get("totalElements")
    for k in ("dataList", "list", "records", "tickets", "items"):
        if isinstance(d.get(k), list):
            return k, d[k], total
    return None, None, total


def _try_naked(clients, path):
    """无参 GET 按端序尝试；返回 (hit, attempts, last_env)。hit=[tag, origin, res]。"""
    attempts, last_env = [], None
    for tag, origin, _ck in ORIGINS:
        res = _fetch(clients[tag], origin, path)
        attempts.append([tag, "", res["status"]])
        if res["env"] is not None:
            last_env = res["env"]
        if res["status"] == "HTTP 200":
            return [tag, origin, res], attempts, last_env
    return None, attempts, last_env


def _paginate(clients, tag, origin, path, env, meta):
    """分页接口按 totalElements 翻页取全（在命中的那端继续翻）。"""
    key, items, total = _list_key(env)
    if items is None:
        return env
    acc = list(items)
    size = len(acc) or 100
    total = total if isinstance(total, int) else None
    # ★ 线上分页语义：no 从 1 开始（no=0 等价 no=1，实测 material/libraries）。
    #   第一页已无参拉过（==no=1），循环必须从 no=2 继续；从 no=1 重拉
    #   会把第一页再加一遍（实测 813 变 820）。
    last_sig = _items_sig(acc)
    guard = 0
    page = 1
    while total and len(acc) < total and guard < 500:
        guard += 1
        page += 1
        q = urllib.parse.urlencode({"no": page, "size": size})
        res = _fetch(clients[tag], origin, path + "?" + q)
        if res["status"] != "HTTP 200" or res["env"] is None:
            break
        _k2, chunk, _t2 = _list_key(res["env"])
        if not chunk:
            break
        sig = _items_sig(chunk)
        if sig == last_sig:              # 服务端忽略 no → 同页重复，必须停
            break
        last_sig = sig
        acc.extend(chunk)
    if page > 1:
        if key == "__list__":
            env["data"] = acc
        else:
            env["data"][key] = acc
    meta["pages"] = page
    meta["count"] = len(acc)
    meta["total"] = total
    return env


def _classify(attempts):
    """无 200 时按机械证据归类（J5 会逐条复核这些证据）。"""
    sts = [a[2] for a in attempts]
    if any(s == "HTTP 405" for s in sts):
        return "write-only"            # 路由在，但线上没有 GET 处理器
    if any("nonjson" in s for s in sts):
        return "nonjson"               # 2xx 但 body 不是 JSON（页面/流）
    non404 = [s for s in sts if s != "HTTP 404"]
    if non404 and all(s == "HTTP 400" for s in non404):
        return "param-required"        # 补参后仍 400 = 参数不可枚举
    if len(sts) >= len(ORIGINS) and all(s == "HTTP 404" for s in sts):
        return "absent"                # 四端全 404 = 线上真不存在
    return "error"                     # 混合/瞬时错误 → 进 J2 分母


def _collect_one(clients, path):
    """GET 一个实体：多端尝试 → 400 补参重试 → 分类 → 分页取全。
    返回 (meta, env, params)。params 非空 = 快照是补参形状（回放需跳过）。
    """
    meta = {"path": path, "status": "", "kind": "", "origin": "",
            "params": None, "bytes": 0, "pages": 0, "count": 0,
            "total": None, "sha1": "", "at": int(time.time()),
            "attempts": []}
    hit, attempts, last_env = _try_naked(clients, path)
    meta["attempts"] = attempts
    if hit:
        tag, origin, got = hit[0], hit[1], hit[2]
        got_env, params = got["env"], None
    else:
        tag, origin, got, got_env, params = "www", ORIGINS[0][1], None, last_env, None
    # 400 缺参：补上下文重试（纯 GET 查询，不写原站）。
    # ★ 必须打回**给 400 的那一端**：实测 /auth/passed/setup 是 client 端 400、
    #   www 端 404，固定打 www 会让证据变成 404（J5 红）。
    if got is None and any(a[2] == "HTTP 400" for a in attempts):
        b400 = next(a for a in attempts if a[2] == "HTTP 400")
        rtag = b400[0]
        rorigin = {t: o for t, o, _c in ORIGINS}[rtag]
        tries = [{"activityId": ACTIVITY_ID}]
        if path.startswith("/m/activity/"):
            tries.append({"activityId": ACTIVITY_ID,
                          "hudongCode": CONTEXT_HUDONG})
        for qs in tries:
            q = urllib.parse.urlencode(qs)
            res = _fetch(clients[rtag], rorigin, path + "?" + q)
            meta["attempts"].append([rtag, q, res["status"]])
            if res["env"] is not None:
                got_env = res["env"]
            if res["status"] == "HTTP 200":
                got, params = res, qs
                tag, origin = rtag, rorigin
                break
    if got is None:
        meta["kind"] = _classify(meta["attempts"])
        meta["status"] = next((a[2] for a in meta["attempts"]
                               if a[2].split()[1:2] != ["404"]),
                              meta["attempts"][0][2])
        env = got_env
        if env is not None:
            meta["sha1"] = hashlib.sha1(
                json.dumps(env, sort_keys=True).encode()).hexdigest()[:12]
        return meta, env, None
    meta["kind"] = "ok"
    meta["status"] = "HTTP 200"
    meta["origin"] = tag
    meta["params"] = params
    meta["bytes"] = got["bytes"]
    env = _paginate(clients, tag, origin, path, got_env, meta)
    meta["sha1"] = hashlib.sha1(
        json.dumps(env, sort_keys=True).encode()).hexdigest()[:12]
    return meta, env, params


def _slug(path):
    import re
    return re.sub(r"\W+", "_", path).strip("_") or "root"


def _items_sig(items):
    """一页的签名（首尾 3 条的 id 串）——用于发现「服务端忽略 no → 同页重复」。"""
    ids = []
    for x in (items or [])[:3] + (items or [])[-3:]:
        if isinstance(x, dict):
            ids.append(str(x.get("id") or x.get("uid") or x.get("tradeNo") or ""))
        else:
            ids.append(str(x)[:20])
    return "|".join(ids)


def collect(out_dir, prefix=None, cookie=None):
    ents = entities(prefix)
    clients = _clients()
    os.makedirs(out_dir, exist_ok=True)
    import collections
    manifest = {"generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "origins": [o[1] for o in ORIGINS],
                "originTags": [o[0] for o in ORIGINS],
                "enumerated": len(ents), "items": {}}
    counts = collections.Counter()
    for i, e in enumerate(ents, 1):
        p = e["path"]
        if e["dynamic"]:
            counts["dynamic"] += 1
            manifest["items"][p] = {"path": p, "status": "SKIP dynamic",
                                    "kind": "dynamic", "dynamic": True}
            continue
        meta, env, _params = _collect_one(clients, p)
        manifest["items"][p] = meta
        counts[meta["kind"]] += 1
        if env is not None:       # 200 快照 + 失败信封（404/400 也是真值）都留档
            with open(os.path.join(out_dir, _slug(p) + ".json"), "w",
                      encoding="utf-8") as f:
                json.dump(env, f, ensure_ascii=False, indent=1)
        if i % 40 == 0:
            print("  … %d/%d  ok=%d excl=%d err=%d" % (
                i, len(ents), counts["ok"],
                sum(counts[k] for k in ("write-only", "param-required",
                                        "absent", "nonjson")),
                counts["error"]))
        time.sleep(PAUSE)
    manifest.update({"ok": counts["ok"], "fail": counts["error"],
                     "dynamic": counts["dynamic"], "kinds": dict(counts)})
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    return manifest


# ---------------------------------------------------------------------------
# 判据
# ---------------------------------------------------------------------------

EXCLUDED = ("write-only", "param-required", "absent", "nonjson")


def judge(manifest, files=None):
    s = []
    items = manifest.get("items") or {}
    paths = list(items.keys())
    # J1 口径完整
    def _has(prefixes):
        if isinstance(prefixes, str):
            prefixes = (prefixes,)
        return any(p.startswith(prefixes) for p in paths)
    groups = {k: _has(v) for k, v in GROUPS.items()}
    j1 = len(paths) >= MIN_ENTITIES and all(groups.values()) and _has("/m/")
    s.append(("J1 口径完整", j1, "实体 %d（≥%d） 分组覆盖 %s"
              % (len(paths), MIN_ENTITIES,
                 "".join("%s%s" % (k[0].upper(), "✓" if v else "✗")
                         for k, v in groups.items()))))
    # J2 可采集成功率（排除类不进分母；排除本身由 J5 判）
    ok = [m for m in items.values() if m.get("kind") == "ok"]
    err = [m for m in items.values() if m.get("kind") == "error"]
    kinds = {k: sum(1 for m in items.values() if m.get("kind") == k)
             for k in EXCLUDED}
    rate = (len(ok) / (len(ok) + len(err))) if (ok or err) else 0.0
    errs = [m["path"] for m in err]
    s.append(("J2 可采集成功率≥90%", rate >= OK_RATE,
              "%d/(%d+%d) = %.0f%% · 排除 %s%s" % (
                  len(ok), len(ok), len(err), rate * 100,
                  kinds,
                  ("  错误首条 %s(%s)" % (errs[0], items[errs[0]].get("status"))
                   if errs else ""))))
    # J3 分页取全（只看真正采到的）
    paged = [m for m in ok
             if isinstance(m.get("total"), int) and m["total"] > 0
             and m.get("count")]
    short = [m for m in paged if m["count"] < m["total"]]
    s.append(("J3 分页取全", not short,
              "分页实体 %d，未取全 %d%s" % (
                  len(paged), len(short),
                  ("（%s count=%d total=%d）" % (
                      short[0]["path"], short[0]["count"], short[0]["total"]))
                  if short else "")))
    # J4 快照完整
    n_ok = len(ok)
    disk = (len([f for f in os.listdir(files) if f.endswith(".json")
                 and f != "manifest.json"]) if files and os.path.isdir(files)
            else None)
    j4 = len(items) == manifest.get("enumerated")
    if disk is not None:
        j4 = j4 and disk >= n_ok
    s.append(("J4 快照完整", j4,
              "manifest %d 行 vs 枚举 %s · 盘上 json %s vs 成功 %d"
              % (len(items), manifest.get("enumerated"),
                 disk if disk is not None else "—", n_ok)))
    # J5 排除可证伪：每一类排除都必须带机械证据
    bad = None
    for p, m in items.items():
        k = m.get("kind")
        if k not in EXCLUDED:
            continue
        ats = m.get("attempts") or []
        sts = [a[2] for a in ats]
        if k == "write-only" and "HTTP 405" not in sts:
            bad = (p, k, "无 HTTP 405 记录")
        elif k == "param-required" and not (
                len(ats) > len(ORIGINS)
                and any(a[1] for a in ats) and sts[-1] == "HTTP 400"):
            bad = (p, k, "无「多端尝试 + 带参重试仍 400」证据")
        elif k == "absent" and not (
                len(sts) >= len(ORIGINS)
                and all(x == "HTTP 404" for x in sts)):
            bad = (p, k, "非四端全 404（只试 %d 端）" % len(sts))
        elif k == "nonjson" and not any("nonjson" in x for x in sts):
            bad = (p, k, "无 2xx 非 JSON 记录")
        if bad:
            break
    s.append(("J5 排除可证伪", bad is None,
              "排除 %d 条均有机械证据" % sum(kinds.values()) if bad is None
              else "%s 记成 %s 但%s" % bad))
    return s


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def _mini_manifest(n=380, fail_n=2, short=False, drop_row=False,
                   bad_excl=False):
    """构造最小 manifest：静态 n 条 + 4 类排除（带机械证据）。"""
    items = {}
    # 4 类排除的证据形状
    excl = {
        "/m/activity/excl/write": {"kind": "write-only",
                                   "attempts": [["www", "", "HTTP 405"]]},
        "/m/activity/excl/param": {"kind": "param-required",
                                   "attempts": [["www", "", "HTTP 400"],
                                                ["clientapp", "", "HTTP 404"],
                                                ["client", "", "HTTP 404"],
                                                ["screen", "", "HTTP 404"],
                                                ["www", "activityId=129015",
                                                 "HTTP 400"]]},
        "/m/activity/excl/absent": {"kind": "absent",
                                    "attempts": [["www", "", "HTTP 404"],
                                                 ["clientapp", "", "HTTP 404"],
                                                 ["client", "", "HTTP 404"],
                                                 ["screen", "", "HTTP 404"]]},
        "/m/activity/excl/nonjson": {"kind": "nonjson",
                                     "attempts": [["www", "",
                                                   "HTTP 200 nonjson"]]},
    }
    if bad_excl:  # 排除无证据：absent 只试 1 端
        excl["/m/activity/excl/absent"] = {
            "kind": "absent", "attempts": [["www", "", "HTTP 404"]]}
    for p, it in excl.items():
        items[p] = dict(it, path=p)
    for i in range(n):
        p = ["/m/activity/guests", "/m/customer/me", "/auth/passed/setup",
             "/alone/setup", "/dictionaries", "/m/activity/brand/logo",
             "/m/activity/chat/messages", "/m/material/libraries"][i % 8] \
            + ("" if i < 8 else "#%d" % i)
        if i < fail_n:
            items[p] = {"path": p, "kind": "error",
                        "status": "ERR URLError: timeout", "attempts": []}
            continue
        it = {"path": p, "kind": "ok", "status": "HTTP 200",
              "origin": "www", "attempts": [["www", "", "HTTP 200"]],
              "total": 813 if p == "/m/material/libraries" else None,
              "count": 100 if short else 813}
        if it["total"] is None:
            it.pop("total")
        items[p] = it
    if drop_row:
        items.pop(next(iter(items)))
    return {"enumerated": len(items) + (1 if drop_row else 0), "items": items}


def selftest() -> int:
    cases = [
        ("正例全绿（含 4 类排除证据）", _mini_manifest(), None, True),
        ("J1 只有 22 条 KEY_CALLS", _mini_manifest(n=22), None, False),
        ("J2 错误超 10%", _mini_manifest(fail_n=60), None, False),
        ("J3 分页只取第 1 页", _mini_manifest(short=True), None, False),
        ("J4 manifest 漏行", _mini_manifest(drop_row=True), None, False),
        ("J5 absent 只试 1 端", _mini_manifest(bad_excl=True), None, False),
    ]
    bad = 0
    for name, m, files, want in cases:
        green = all(ok for _n, ok, _d in judge(m, files))
        if green != want:
            bad += 1
            print(" ✗ selftest[%s] 期望 %s 实得 %s" % (name, want, green))
        else:
            print(" ✓ selftest[%s]" % name)
    print("SELFTEST：%d/%d" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def run(prefix=None, out=None) -> int:
    if not os.path.exists(COOKIE):
        print("cookie 不存在：%s（先 export_cookies.py）" % COOKIE)
        return 2
    out = out or os.path.join(DUMP_ROOT,
                              time.strftime("%Y%m%d-%H%M%S"))
    print("== DB-LOCALIZE（全量数据库本地化 → %s）"
          % os.path.relpath(out, ROOT))
    t0 = time.time()
    m = collect(out, prefix=prefix)
    results = judge(m, out)
    for name, ok, detail in results:
        print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
    passed = sum(1 for _n, ok, _d in results if ok)
    latest = os.path.join(DUMP_ROOT, "latest")
    try:
        if os.path.islink(latest) or os.path.exists(latest):
            os.unlink(latest)
        os.symlink(os.path.basename(out), latest)
    except OSError:
        pass
    print("\nDB-LOCALIZE：%d/%d 项通过 · 用时 %.1fs · dump=%s"
          % (passed, len(results), time.time() - t0, out))
    return 0 if passed == len(results) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--judge-only", default=None,
                    help="只复核既有 dump 目录的 manifest")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.judge_only:
        m = json.load(open(os.path.join(a.judge_only, "manifest.json")))
        results = judge(m, a.judge_only)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nDB-LOCALIZE：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    return run(prefix=a.prefix, out=a.out)


if __name__ == "__main__":
    sys.exit(main())
