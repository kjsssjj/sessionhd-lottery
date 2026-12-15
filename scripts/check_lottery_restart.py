"""lottery 族跨重启自愈判据（P1 缺口）：listdraw i 轮，杀进程重启后自动 over。

流程：
  1. 独立临时库（5227）起服务，建 listdraw 轮次 duration=8s，POST start；
  2. 计时器在进程内存里 —— 1s 内杀进程（模拟崩溃/重启）；
  3. 同库同端口重启，连大屏 WS（触发 seed_default_round → _resume_rounds）；
  4. 断言 ~12s 内收到 frame.listdraw.status(status=o)/record，且 /get 回读 status=o。
无 WS 连接时 _resume_rounds 不会跑（它挂在首连），所以必须连一次。
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

sys.path.insert(0, ROOT)
from capability.lottery_harness import Api, WS  # noqa: E402


def boot(port, db_path, log_path):
    app_db_path = db_path + '.app'
    files_dir = db_path + '.files'
    env = dict(os.environ)
    env.update({
        'HOST': '127.0.0.1',
        'SESSIONHD_PORT': str(port),
        'SESSIONHD_STATE_DB': db_path,
        'SESSIONHD_APP_DB': app_db_path,
        'SESSIONHD_TEST_DATA_DIR': files_dir,
    })
    log = open(log_path, 'x')
    bootstrap = (
        "import os,runpy,sys,eventlet;"
        "eventlet.monkey_patch();"
        "root=os.getcwd();"
        "sys.path[:0]=[root+'/server',root];"
        "import state;state.DB=os.environ['SESSIONHD_APP_DB'];"
        "import lottery_state;"
        "lottery_state.DB=os.environ['SESSIONHD_STATE_DB'];"
        "lottery_state._DATA_DIR=os.environ['SESSIONHD_TEST_DATA_DIR'];"
        "runpy.run_path(root+'/server/run.py',run_name='__main__')"
    )
    proc = subprocess.Popen(
        [PY, '-u', '-c', bootstrap], cwd=ROOT, env=env,
        stdout=log, stderr=subprocess.STDOUT)
    base = 'http://127.0.0.1:%d' % port
    if not wait_http(base):
        proc.terminate()
        proc.wait(timeout=5)
        log.close()
        raise SystemExit('server not ready; log: %s' % log_path)
    return proc, log, base


def stop(proc, log):
    if proc:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if log:
        log.close()


def post(api, path, body=None):
    return api.data('POST', path, json=body or {})


def wait_http(base, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(base + '/', timeout=1)
            return True
        except Exception:
            time.sleep(0.3)
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=5227)
    parser.add_argument('--db-path',
                        default=os.path.join(ROOT, 'data', 'tmp',
                                             'check_restart.db'))
    parser.add_argument('--log-path')
    args = parser.parse_args()
    port = args.port
    db_path = os.path.abspath(args.db_path)
    log_path = os.path.abspath(args.log_path or db_path + '.log')
    paths = (db_path, db_path + '.app', db_path + '.files', log_path)
    if any(os.path.exists(path) for path in paths):
        raise FileExistsError('refusing to overwrite existing test data')
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    proc, log, base = boot(port, db_path, log_path)
    guest = None
    try:
        api = Api(base)
        rd = post(api, '/m/activity/lottery/listdraw/texts', {
            'name': 'RESTART', 'display': '1', 'duration': 8, 'odds': 1,
            'maxDrawCount': 1, 'repeatDraw': '2', 'num': 1,
            'patternCode': 'listdraw_classics',
            'winningPrizeList': [{'type': 'other', 'prizeName': 'P',
                                  'image': '', 'num': 1}]})
        rid = rd.get('id')
        print('round full:', json.dumps(rd, ensure_ascii=False)[:300])
        print('round id:', rid, 'duration: 8s')
        wsb = base.replace('http://', 'ws://')
        guest = WS(wsb + '/ws/winning?hudongCode=listdraw',
                   'restart-guest')
        guest.expect('turn')
        ident = 'restart-guest-1'
        guest.send('prepare.join', {'_identity': ident})
        guest.expect('prepare.join.result')
        guest.send('winning.join.enter',
                   json.dumps({'router': 'winning.join.enter'}))
        time.sleep(0.2)
        post(api, '/m/activity/winning/listdraw/start')
        st = api.data('GET', '/weixin/lottery/listdraw/get')
        print('after start get:', json.dumps(st, ensure_ascii=False)[:400])
    finally:
        stop(proc, log)
        if guest:
            guest.close()
    print('--- killed, restarting same db ---')
    time.sleep(1.5)
    restart_log_path = log_path + '.restart'
    if os.path.exists(restart_log_path):
        raise FileExistsError('refusing to overwrite existing test log')
    proc, log, base = boot(port, db_path, restart_log_path)
    api = Api(base)

    def status_now():
        s = api.data('GET', '/weixin/lottery/listdraw/get')
        return s.get('status') if isinstance(s, dict) else None

    pre = status_now()
    print('status after restart (before WS):', pre)
    ok = False
    frames = []
    ws = None
    try:
        import websocket
        ws = websocket.create_connection(
            'ws://127.0.0.1:%d/ws/screen/communication' % port, timeout=15)
        end = time.time() + 14
        while time.time() < end:
            try:
                raw = ws.recv()
            except Exception:
                break
            if not isinstance(raw, str) or not raw:
                continue
            if raw == 'heart':
                frames.append('heart')
                continue
            try:
                sys.path.insert(0, ROOT)
                from sxhd import crypto
                f = json.loads(crypto.decrypt_text(raw))
            except Exception:
                continue
            r = f.get('router')
            frames.append(r)
            if r == 'frame.listdraw.status':
                d = (f.get('result') or {}).get('data') or {}
                if (d.get('listdraw') or {}).get('status') == 'o':
                    ok = True
                    break
            if r == 'frame.listdraw.record':
                ok = True
        ws.close()
    except Exception as e:
        print('WS ERR:', e)
    finally:
        if ws:
            ws.close()
    post_status = status_now()
    records = api.data(
        'GET', '/m/activity/guest/winning/records'
        '?hudongCode=listdraw&hudongId=%s&no=1&size=10' % rid)
    data_list = records.get('dataList') or []
    print('winning records after restart:', len(data_list))
    print('routers seen:', [x for x in frames if x != 'heart'][:12])
    print('status after WS wait:', post_status)
    good = (ok and pre == 'i' and post_status == 'o'
            and len(data_list) == 1
            and data_list[0].get('identify') == ident
            and str(data_list[0].get('tradeNo') or '').startswith('T'))
    print('=== RESTART-RESUME:', 'PASS' if good else 'FAIL', '===')
    stop(proc, log)
    return 0 if good else 1


if __name__ == '__main__':
    sys.exit(main())
