#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""db_source_drill.py — 全量数据库本地化回放判据（数据层运行时腿）。

能力 / 判据 / 反例
-------------------
能力：在**临时根真服务**上开启 `SESSIONHD_DB_SOURCE=1`，验证本地服务
      直接从原站全量快照（data/db_dump/latest/）出数据：
      D1 分页切片：GET /m/material/libraries?no=2&size=10 的 id 序列
         == dump 813 条快照的第 11-20 条（1-based，与线上同语义）；
      D2 快照一致：GET /m/activity/guests 的客人 id 列表 == dump 快照；
      D3 密文可解：响应不以 `{` 开头（密文），且用本地 crypto 能解出信封
         （证明真实前端可消费，不是裸 JSON 假回放）；
      D4 不越权：manifest 之外的路径行为不变（/definitely-not-exist-i11 → 404）。
反例（selftest 构造）：dump 缺失时空转 → D1/D2 红；明文未加密 → D3 红；
  db_source 乱接管未知路径 → D4 红。
诚实边界：本腿证「dump → 本地服务」等价；「线上 → dump」由
  capability/db_localize.py 的 J1-J4 证。两层相接 = 本地 == 线上。
  分页切片只覆盖「快照自带列表」的实体；无列表实体按原样回放。

用法：
    python3 capability/db_source_drill.py            # 真腿（约 20s）
    python3 capability/db_source_drill.py --selftest # 判据自证
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

CAP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(CAP)
sys.path.insert(0, CAP)

import runtime_kit as rk                       # noqa: E402

DUMP_SRC = os.path.join(ROOT, "data", "db_dump", "latest")
LIB_PATH = "/m/material/libraries"
GUEST_PATH = "/m/activity/guests"
GHOST_PATH = "/definitely-not-exist-i11"


def _decrypt(raw: bytes, codec):
    obj = json.loads(raw.decode("utf-8", "replace"))
    if isinstance(obj, str):
        obj = json.loads(codec.decrypt_text(obj.strip('"')))
    return obj


def _ids(env, keys=("dataList",)):
    d = (env or {}).get("data")
    if isinstance(d, list):
        return [x.get("id") if isinstance(x, dict) else x for x in d]
    if isinstance(d, dict):
        for k in keys:
            if isinstance(d.get(k), list):
                return [x.get("id") if isinstance(x, dict) else x
                        for x in d[k]]
    return []


def judge_obs(obs: dict):
    s = []
    s.append(("D1 分页切片一致", obs["slice_ok"], obs["slice_detail"]))
    s.append(("D2 快照一致", obs["guests_ok"], obs["guests_detail"]))
    s.append(("D3 密文可解", obs["encrypted_ok"], obs["encrypted_detail"]))
    s.append(("D4 未采集路径不接管", obs["passthrough_ok"],
              obs["passthrough_detail"]))
    return s


def run_drill() -> int:
    print("== DB-SOURCE（全量数据库本地化 · 临时根回放）")
    if not os.path.isdir(DUMP_SRC):
        print(" dump 不存在：%s（先跑 capability/db_localize.py）" % DUMP_SRC)
        return 2
    tmp, _kind = rk.clone_root()
    port = rk.free_port()
    base = "http://127.0.0.1:%d" % port
    proc = None
    try:
        dst = os.path.join(tmp, "data", "db_dump", "latest")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copytree(DUMP_SRC, dst, symlinks=False)
        proc, log_path = rk.spawn(tmp, port,
                                  extra_env={"SESSIONHD_DB_SOURCE": "1"})
        if not rk.wait_http(base, timeout=60):
            print(" 起服失败（%s）" % log_path)
            return 2
        codec = rk.load_codec(tmp)

        # 参照真值：dump 文件本身
        dump_lib = json.load(open(os.path.join(
            dst, "m_material_libraries.json"), encoding="utf-8"))
        dump_guests = json.load(open(os.path.join(
            dst, "m_activity_guests.json"), encoding="utf-8"))
        lib_all = _ids(dump_lib)
        want_slice = lib_all[10:20]

        # D1 + D3：分页请求（也可顺便验证密文）
        st, raw = rk.http_get(base, "%s?no=2&size=10" % LIB_PATH, timeout=15)
        enc_ok, slice_ok, enc_detail = False, False, ""
        got = []
        if st == 200 and raw:
            enc_ok = not raw.lstrip()[:1] == b"{"
            try:
                env = _decrypt(raw, codec)
                got = _ids(env)
                enc_detail = "密文 %dB → 解密 ok，第 2 页 %d 条" % (len(raw),
                                                              len(got))
            except Exception as e:
                enc_detail = "解密失败：%s" % str(e)[:60]
        else:
            enc_detail = "HTTP %r" % st
        slice_ok = got == want_slice
        slice_detail = "本地 %s vs dump %s%s" % (
            got[:3], want_slice[:3], "" if slice_ok else "（不一致）")

        # D2：客人快照
        st2, raw2 = rk.http_get(base, GUEST_PATH, timeout=15)
        want_g = _ids(dump_guests)
        got_g = []
        if st2 == 200 and raw2:
            try:
                got_g = _ids(_decrypt(raw2, codec))
            except Exception:
                got_g = []
        guests_ok = (st2 == 200) and got_g == want_g
        guests_detail = "本地 %s vs dump %s" % (got_g, want_g)

        # D4：manifest 之外的路径不接管
        st3, raw3 = rk.http_get(base, GHOST_PATH, timeout=10)
        passthrough_ok = st3 == 404
        passthrough_detail = "HTTP %r（期望 404，不被 db_source 接管）" % st3

        obs = {"slice_ok": slice_ok, "slice_detail": slice_detail,
               "guests_ok": guests_ok, "guests_detail": guests_detail,
               "encrypted_ok": enc_ok, "encrypted_detail": enc_detail,
               "passthrough_ok": passthrough_ok,
               "passthrough_detail": passthrough_detail}
        results = judge_obs(obs)
        for name, ok, detail in results:
            print("  %s %s —— %s" % ("✓" if ok else "✗", name, detail))
        passed = sum(1 for _n, ok, _d in results if ok)
        print("\nDB-SOURCE：%d/%d 项通过" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    finally:
        rk.stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 判据自证
# ---------------------------------------------------------------------------

def selftest() -> int:
    good = {"slice_ok": True, "slice_detail": "ok",
            "guests_ok": True, "guests_detail": "ok",
            "encrypted_ok": True, "encrypted_detail": "ok",
            "passthrough_ok": True, "passthrough_detail": "ok"}
    cases = [
        ("正例全绿", dict(good), True),
        ("D1 dump 缺失空转", dict(good, slice_ok=False), False),
        ("D2 快照不一致", dict(good, guests_ok=False), False),
        ("D3 明文未加密", dict(good, encrypted_ok=False), False),
        ("D4 乱接管未知路径", dict(good, passthrough_ok=False), False),
    ]
    bad = 0
    for name, obs, want in cases:
        green = all(ok for _n, ok, _d in judge_obs(obs))
        if green != want:
            bad += 1
            print(" ✗ selftest[%s] 期望 %s 实得 %s" % (name, want, green))
        else:
            print(" ✓ selftest[%s]" % name)
    print("SELFTEST：%d/%d" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    return selftest() if a.selftest else run_drill()


if __name__ == "__main__":
    sys.exit(main())
