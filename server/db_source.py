#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""db_source.py — 全量数据库本地化回放（手写模块 · SESSIONHD_DB_SOURCE=1 时启用）。

能力 / 判据 / 反例
-------------------
能力：让本地服务直接从**原站全量数据快照**（`data/db_dump/latest/`，
      capability/db_localize.py 的采集产物）出数据 —— 即「数据库本地化」的
      运行时腿：GET 请求命中 dump 实体时短路既有实现，返回快照明文
      （按 routes._reply 同约定：成功信封加密、失败信封明文、素材 URL 本地化）；
      带 no/size 时按 1-based 真分页切片（与服务端分页语义一致）。
判据：开启态下（scripts/verify_db_source.py）——
  D1 /m/material/libraries?no=2&size=10 返回的 id 序列 == 线上同参切片；
  D2 /m/activity/guests 返回的客人名单 == 线上快照（逐 id）；
  D3 响应仍是**可解密的密文**（真实前端能解），不是裸 JSON；
  D4 未采集路径（不在 manifest）行为不变（走既有实现，不装假数据）。
反例：dump 缺失时开启 → 全部走既有实现（开关即空转，D1/D2 红）；
  返回明文未加密 → D3 红（前端解不出来）；带其它查询参数也硬回放 → D4 红。
诚实边界：只回放 manifest 里 `kind == ok` 且**无参形状**（params 为空）的
  实体；带非分页查询参数（groupCode/hudongCode…）的请求一律放行 —— dump
  只采了无参形状，硬套会装假数据。默认关闭（零回归）；开启由判据/验收
  会话显式设置。
"""
from __future__ import annotations

import json
import os
import time

from flask import Response, jsonify, request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DUMP_DIR = os.path.join(ROOT, "data", "db_dump", "latest")

# 与 routes._reply 保持同一约定（生成物里是常量，这里不 import 生成物）
ENCRYPT_PREFIXES = ("/m/", "/weixin/", "/auth/", "/alone/", "/verifier/",
                    "/required")
LIST_KEYS = ("dataList", "list", "records", "tickets", "items")
PAGE_KEYS = ("no", "size")

_state = {"entries": {}, "cache": {}, "enabled": False, "loaded_at": 0}


def _enabled() -> bool:
    return (os.environ.get("SESSIONHD_DB_SOURCE") or "").strip().lower() \
        in ("1", "true", "yes")


def _load_manifest():
    """加载 latest manifest：只收 status == HTTP 200 且无参形状的静态实体。

    params 非空 = 该快照是补参（activityId/hudongCode…）采到的上下文形状，
    不能拿来回放无参 GET（会装假数据）—— 一律放行给既有实现。
    """
    mf = os.path.join(DUMP_DIR, "manifest.json")
    if not os.path.isfile(mf):
        return {}
    try:
        m = json.load(open(mf, encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for path, it in (m.get("items") or {}).items():
        if it.get("status") != "HTTP 200" or "<" in path:
            continue
        if it.get("params") or it.get("kind", "ok") != "ok":
            continue
        out[path] = it
    return out


def _slug(path):
    import re
    return re.sub(r"\W+", "_", path).strip("_") or "root"


def _load_env(path):
    """按需加载单个实体的 dump 明文（带进程内缓存）。"""
    if path in _state["cache"]:
        return _state["cache"][path]
    fp = os.path.join(DUMP_DIR, _slug(path) + ".json")
    if not os.path.isfile(fp):
        _state["cache"][path] = None
        return None
    try:
        env = json.load(open(fp, encoding="utf-8"))
    except Exception:
        env = None
    _state["cache"][path] = env
    return env


def _list_of(env):
    d = env.get("data") if isinstance(env, dict) else None
    if isinstance(d, list):
        return "__list__", d
    if isinstance(d, dict):
        for k in LIST_KEYS:
            if isinstance(d.get(k), list):
                return k, d[k]
    return None, None


def _slice(env, no, size):
    """1-based 分页切片（与服务端/线上同语义：no=1 为第一页）。"""
    key, items = _list_of(env)
    if key is None:
        return env
    no = max(1, int(no or 1))
    size = max(1, int(size or 10))
    total = len(items)
    page = items[(no - 1) * size: no * size]
    env = json.loads(json.dumps(env))          # 不动缓存本体
    d = env["data"]
    if key == "__list__":
        env["data"] = page
    else:
        d[key] = page
        d["no"] = no
        d["size"] = size
        d["totalElements"] = total
        d["totalPages"] = (total + size - 1) // size
    return env


def _reply_env(env, path):
    """与 routes._reply 同约定：素材本地化 → 成功信封加密 / 失败信封明文。"""
    try:
        from sxhd.media import localize_media
        env = localize_media(env)
    except Exception:
        pass
    if (path.startswith(ENCRYPT_PREFIXES) and isinstance(env, dict)
            and env.get("status") == "ok"):
        try:
            from sxhd import crypto
            return Response(crypto.encrypt_text(
                json.dumps(env, ensure_ascii=False)), mimetype="text/html")
        except Exception:
            pass
    return jsonify(env)


def register(app):
    """挂接线（extra_routes.register 调用；不启用时零开销）。"""
    _state["enabled"] = _enabled()
    if _state["enabled"]:
        _state["entries"] = _load_manifest()
        _state["loaded_at"] = int(time.time())
        print("  [db_source] 已开启 — 全量数据库回放 %d 实体（%s）"
              % (len(_state["entries"]), DUMP_DIR))

    @app.before_request
    def _db_source_short():
        if not _state["enabled"] or request.method != "GET":
            return None
        p = request.path
        if p not in _state["entries"]:
            return None
        q = request.args
        # 非分页参数一律放行：dump 只采了无参形状，硬套会装假数据
        extra = [k for k in q.keys() if k not in PAGE_KEYS]
        if extra:
            return None
        env = _load_env(p)
        if env is None:
            return None
        if "no" in q or "size" in q:
            env = _slice(env, q.get("no", 1), q.get("size", 10))
        return _reply_env(env, p)
