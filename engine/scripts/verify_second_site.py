#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_second_site.py —— E2「新站只改 4 个文件，core/ 不动」的证伪实验（VAL-6）。

引擎（adapters/__init__.py + README）的承诺：
    加一个新目标站 = 复制一个 adapters/<站>/ 目录 + 改 4 个文件
    （site.py 域名/CDN/端 · codec.py 加解密 · auth.py 登录 · rebuild.py 重建规则），
    core/ 不动。

本脚本用仓库内的第二站夹具 adapters/_fixture/（由 adapters/sessionhd 复制后
只改上述 4 文件）逐项证伪；仓库本身只有 sessionhd 一个真站，夹具即第二站：
  V1 差异集：两站目录之间**恰好** 4 个 .py 不同，其余逐字节相同；
  V2 注册：import 夹具后 core.context.config() 是夹具站（ACTIVITY_ID=7、
     全域 fx.example），夹具 codec 往返成立、换表生效（参考站解不开夹具密文）；
  V3 重建：夹具 recreate() 产出 5 个 server 文件且全部 py_compile 通过；
  V4 站知隔离：产物只含夹具站知识（DEFAULT_PORT=18485 / FIXTURE_PORT /
     fx-admin 挂载 / ACTIVITY_ID=7），无 sessionhd/newstartjx/18437 字样；
  V5 最小运行时：产物 + sxhd shim + 空 data/ 起真服务（FIXTURE_PORT 注入，
    并故意注入通用 PORT 验证被忽略），GET / 与 /admin/ 均 <500 且进程存活；
  V6 引擎零改动：跑完前后 core/ 与 adapters/sessionhd/ 的 .py md5 不变。

输出 `VAL-6：N/6 项通过`；退出码 0=全过 1=有失败 2=环境不可用。
反例两态自证（2026-12-06 实测）：①把 adapters/_fixture/site.py 的 ACTIVITY_ID
改回 129015，V2 立即翻红（V4 不红——产物里的 ACTIVITY_ID 由 rebuild.py 写入，
与 site.py 无传递，这是夹具设计事实，不是判据缺口）；②运行前在 core/ 手改一行
.py，V6 的 git 基线断言翻红（第一版只比运行期间前后 md5，抓不到运行前的人手
修改——已修，基线断言排除 ?? 未跟踪新文件）；③往夹具 rebuild 产物注入
'sessionhd' 字样，V4 翻红。
"""
import hashlib
import os
import py_compile
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ENGINE, "adapters", "_fixture")
REF = os.path.join(ENGINE, "adapters", "sessionhd")
EXPECT_DIFF = {"site.py", "codec.py", "auth.py", "rebuild.py"}
SRV_FILES = ("routes.py", "state.py", "ws.py", "app.py", "run.py")


def md5(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def snapshot():
    snap = {}
    for base in (os.path.join(ENGINE, "core"), REF):
        for dp, _dn, fns in os.walk(base):
            if "__pycache__" in dp:
                continue
            for fn in fns:
                if fn.endswith(".py"):
                    p = os.path.join(dp, fn)
                    snap[p] = md5(p)
    return snap


def git_dirty_py():
    """运行前基线：core/ 与 adapters/sessionhd/ 相对 git HEAD 的已跟踪 .py 改动。

    仅比运行期间前后 md5 只能抓「脚本自身的副作用」，抓不到「运行前人手改过
    core/」——而后者正是 E2 要证伪的（core/ 不动）。故 V6 同时断言基线干净。
    ?? 未跟踪的新模块（如 adapters/sessionhd/visual.py）是合法的站内开发，
    不算「改动」；只抓 M/D 等已跟踪文件的修改。
    """
    r = subprocess.run(["git", "status", "--porcelain", "--", "core",
                        os.path.join("adapters", "sessionhd")],
                       cwd=ENGINE, capture_output=True, text=True)
    out = []
    for ln in (r.stdout or "").splitlines():
        if "__pycache__" in ln:
            continue
        if ln[:2].strip() == "??":
            continue
        if ln.rstrip().endswith(".py"):
            out.append(ln.strip())
    return out


def _get_code(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def _free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def v1():
    """差异集：恰好 4 文件不同，其余逐字节相同。"""
    a = {f for f in os.listdir(FIX) if f.endswith(".py")}
    b = {f for f in os.listdir(REF) if f.endswith(".py")}
    if a != b:
        return False, "两站 .py 文件集合不同：%s" % sorted(a ^ b)
    diff = {f for f in a if md5(os.path.join(FIX, f)) != md5(os.path.join(REF, f))}
    if diff != EXPECT_DIFF:
        return False, "差异集 %s（应恰 %s）" % (sorted(diff), sorted(EXPECT_DIFF))
    return True, "恰 4 文件不同（%s），其余 %d 个逐字节相同" % (
        "/".join(sorted(diff)), len(a) - len(EXPECT_DIFF))


def v2():
    """注册：夹具 import 后 context.config() = 夹具站；codec 换表生效。"""
    if ENGINE not in sys.path:
        sys.path.insert(0, ENGINE)
    from adapters.sessionhd import codec as ref_codec       # noqa: E402  先注册参考站
    from adapters._fixture import codec as fix_codec       # noqa: E402  后注册夹具站（生效）
    import adapters._fixture                               # noqa: E402
    from core import context                               # noqa: E402
    cfg = context.config()
    problems = []
    if getattr(cfg, "ACTIVITY_ID", None) != 7:
        problems.append("ACTIVITY_ID=%r（应 7）" % getattr(cfg, "ACTIVITY_ID", None))
    origins = [a.origin for a in cfg.APPS]
    if not all("fx.example" in o for o in origins):
        problems.append("origin 未全换：%r" % origins)
    plain = '{"status":"ok","data":{"n":1}}'
    if fix_codec.decrypt_text(fix_codec.encrypt_text(plain)) != plain:
        problems.append("夹具 codec 往返失败")
    token = fix_codec.encrypt_text(plain)
    try:
        leaked = ref_codec.decrypt_text(token) == plain
    except Exception:
        leaked = False
    if leaked:
        problems.append("换表未生效：参考站 codec 也能解夹具密文")
    if sorted(fix_codec.CODE_STRING) != sorted(ref_codec.CODE_STRING):
        problems.append("夹具表不是同字符集置换")
    if not problems:
        return True, "context = 夹具站（ACTIVITY_ID=7 · %d 端全 fx.example）· 换表生效" % len(origins)
    return False, "；".join(problems)


def v3(tmp):
    """重建：产出 5 个 server 文件且 py_compile 全过。"""
    if ENGINE not in sys.path:
        sys.path.insert(0, ENGINE)
    from adapters._fixture import rebuild as rb             # noqa: E402
    rb.recreate(tmp)
    srv = os.path.join(tmp, "server")
    missing = [n for n in SRV_FILES if not os.path.exists(os.path.join(srv, n))]
    if missing:
        return False, "缺 %s" % missing
    for n in SRV_FILES:
        try:
            py_compile.compile(os.path.join(srv, n),
                               cfile=os.path.join(srv, n + "c"), doraise=True)
        except py_compile.PyCompileError as e:
            return False, "%s 编译失败：%s" % (n, str(e)[:150])
    return True, "5 文件生成 · py_compile 全过"


def v4(tmp):
    """站知隔离：产物只含夹具站知识，无原站痕迹。"""
    srv = os.path.join(tmp, "server")
    txt = {}
    for n in ("run.py", "app.py", "routes.py", "ws.py"):
        txt[n] = open(os.path.join(srv, n), encoding="utf-8").read()
    problems = []
    if "DEFAULT_PORT = 18485" not in txt["run.py"]:
        problems.append("run.py 无 DEFAULT_PORT=18485")
    if "FIXTURE_PORT" not in txt["run.py"]:
        problems.append("run.py 无 FIXTURE_PORT")
    if "Fixture 复刻服务" not in txt["run.py"]:
        problems.append("run.py 无夹具站名")
    if "output/fx-admin" not in txt["app.py"]:
        problems.append("app.py 未挂 output/fx-admin")
    if "'output/admin'" in txt["app.py"]:
        problems.append("app.py 残留 'output/admin'")
    if "ACTIVITY_ID = 7" not in txt["routes.py"] or "ACTIVITY_ID = 7" not in txt["ws.py"]:
        problems.append("routes/ws 的 ACTIVITY_ID 非 7")
    all_txt = "\n".join(txt.values())
    for bad in ("sessionhd", "newstartjx", "18437"):
        if bad in all_txt:
            problems.append("产物含 %r" % bad)
    if not problems:
        return True, "产物只含夹具站知识（18485 / fx-admin / ACTIVITY_ID=7 · 0 原站痕迹）"
    return False, "；".join(problems[:3])


def v5(tmp):
    """最小运行时：产物 + sxhd shim + 空 data/ 起真服务。"""
    srv = os.path.join(tmp, "server")
    os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
    pkg = os.path.join(tmp, "sxhd")
    os.makedirs(pkg, exist_ok=True)
    open(os.path.join(pkg, "__init__.py"), "w").write("")
    # 生成物 ws.py 硬 import `from sxhd import crypto`；shim 指向夹具 codec，
    # 保证运行时用的就是第二站换过的表（而不是复制原站实体副本）。
    open(os.path.join(pkg, "crypto.py"), "w").write(
        "import sys\n"
        "ENGINE = %r\n"
        "if ENGINE not in sys.path:\n    sys.path.insert(0, ENGINE)\n"
        "from adapters._fixture import codec\n"
        "encrypt_text = codec.encrypt_text\ndecrypt_text = codec.decrypt_text\n" % ENGINE)
    port = _free_port()
    env = dict(os.environ)
    for k in ("PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(k, None)
    env.update(HOST="127.0.0.1", FIXTURE_PORT=str(port), PORT="1")  # PORT=1 故意注入
    log_path = os.path.join(tmp, "server.log")
    log = open(log_path, "w")
    proc = subprocess.Popen([sys.executable, "-u", "run.py"], cwd=srv, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    try:
        codes = {}
        deadline = time.time() + 25
        while time.time() < deadline and proc.poll() is None:
            try:
                codes["/"] = _get_code("http://127.0.0.1:%d/" % port)
                codes["/admin/"] = _get_code("http://127.0.0.1:%d/admin/" % port)
                break
            except (urllib.error.URLError, ConnectionError, socket.timeout, OSError):
                time.sleep(0.4)
        alive = proc.poll() is None
        problems = []
        if len(codes) < 2:
            problems.append("25s 内未响应")
        if any(c >= 500 for c in codes.values()):
            problems.append("5xx：%r" % codes)
        if not alive:
            problems.append("进程已退出（rc=%r）" % proc.poll())
        if not problems:
            return True, "GET / 与 /admin/ 均 <500（%r）· 进程存活 · 通用 PORT 被忽略" % codes
        log.close()
        tail = open(log_path, encoding="utf-8", errors="ignore").read()[-300:]
        return False, "；".join(problems) + ("｜日志尾：%s" % tail.replace("\n", " ")[-200:] if tail else "")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if not log.closed:
            log.close()


def main():
    if not os.path.isdir(FIX) or not os.path.isdir(REF):
        print("环境不可用：缺 adapters/_fixture 或 adapters/sessionhd（先跑 data/tmp/make_fixture.py）")
        return 2
    sys.dont_write_bytecode = True
    dirty_before = git_dirty_py()
    before = snapshot()
    tmp = tempfile.mkdtemp(prefix="val6-")
    results = []
    try:
        for name, fn in (("V1", v1), ("V2", v2)):
            try:
                ok, msg = fn()
            except Exception as e:                          # noqa: BLE001
                ok, msg = False, "异常：%s: %s" % (type(e).__name__, str(e)[:150])
            results.append((name, ok, msg))
        for name, fn in (("V3", v3), ("V4", v4), ("V5", v5)):
            try:
                ok, msg = fn(tmp)
            except Exception as e:                          # noqa: BLE001
                ok, msg = False, "异常：%s: %s" % (type(e).__name__, str(e)[:150])
            results.append((name, ok, msg))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    after = snapshot()
    changed = [p for p in before if after.get(p) != before[p]]
    v6_ok = (not changed) and (not dirty_before)
    if changed:
        v6_msg = "被改（运行期间）：%s" % changed[:3]
    elif dirty_before:
        v6_msg = "基线不干净（运行前 git 脏 .py）：%s" % dirty_before[:3]
    else:
        v6_msg = ("core/ 与 adapters/sessionhd/ 的 .py 零改动 (%d 文件)"
                  " · 运行前 git 基线干净" % len(before))
    results.append(("V6", v6_ok, v6_msg))
    n_ok = sum(1 for _k, ok, _m in results if ok)
    for k, ok, msg in results:
        print("%s %s  %s" % ("PASS" if ok else "FAIL", k, msg))
    print("VAL-6：%d/%d 项通过" % (n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
