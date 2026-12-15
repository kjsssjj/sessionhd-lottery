"""本文件由 sxhd.recreate 自动生成，请勿手改。"""
import os
import sys
import eventlet
eventlet.monkey_patch()
import eventlet.wsgi
from eventlet.websocket import WebSocketWSGI

_SRV = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_SRV)
for _p in (_SRV, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app import app as flask_app
import ws

HOST = os.environ.get('HOST', '127.0.0.1')
DEFAULT_PORT = 18437
# 端口只认专属变量 SESSIONHD_PORT。通用 PORT 会被宿主/agent 运行时（Hermes 爱马仕、
# IDE、容器、别的项目脚本）随手注入，一旦生效就把服务带偏（C03 的根因）。
# 历史上通用 PORT 就是这么被宿主注入把服务带偏的（C03 的根因）。这里显式忽略并告警。
if os.environ.get('SESSIONHD_PORT'):
    PORT = int(os.environ['SESSIONHD_PORT'])
else:
    PORT = DEFAULT_PORT
    _stray = (os.environ.get('PORT') or '').strip()
    if _stray.isdigit() and int(_stray) != DEFAULT_PORT:
        print(f'[warn] 忽略宿主注入的 PORT={_stray}，固定用 {DEFAULT_PORT}'
              f'（要改端口请设 SESSIONHD_PORT）', flush=True)
ws_app = WebSocketWSGI(ws.handler)


def dispatch(environ, start_response):
    if environ.get('PATH_INFO', '').startswith('/ws/'):
        # ★ 嘉宾端抽奖通道 /ws/winning 的线协议与大屏完全不同，交给独立 handler
        #   （ws_winning 是补充模块，与这里的 try/import 钩子一起保证重新生成不丢）
        try:
            import ws_winning
            _app = ws_winning.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        # ★ 客户端支付结果通道 /ws/customer/recharge/notify（QrcodePay 订阅）：
        #   没有它，「立即购买」的支付弹框永远等不到 status=ok，活动发布不落库。
        try:
            import ws_pay
            _app = ws_pay.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        # ★ 嘉宾端趣味游戏/计分通道 /ws/game /ws/answer /ws/sing /ws/stage
        #   /ws/eliminate /ws/ranking：没有它，趣味游戏 + 积分赛/排行榜嘉宾参与不了，
        #   结束没有成绩（与 ws_winning/ws_pay 同一 try/import 钩子形态，重生成不丢）。
        try:
            import ws_game
            _app = ws_game.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        # ★ 单例玩法嘉宾通道 /ws/box /ws/pachinko（盲盒/幸运100%/弹珠机）。
        try:
            import ws_box
            _app = ws_box.app_if_owns(environ)
            if _app is not None:
                return _app(environ, start_response)
        except Exception:
            pass
        return ws_app(environ, start_response)
    return flask_app(environ, start_response)


if __name__ == '__main__':
    # ★ 端口预检（I2 故障注入判据）：eventlet.listen 默认 SO_REUSEADDR，macOS 允许
    #   两个进程同时监听同一端口 → 双实例各持 SQLite 连接与模块级缓存，判据可能
    #   读错进程（port_guard 记录过的事故形态）。用 connect 探测（有监听必连上），
    #   不用 bind 探测 —— 后者会被上一实例留下的 TIME_WAIT 误伤（实测：无任何
    #   监听进程时普通 bind 仍报 EADDRINUSE，反而把正常启动挡死）。
    import socket as _socket
    _probe = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    _probe.settimeout(0.5)
    try:
        _probe.connect((HOST, PORT))
        _busy = True
    except OSError:
        _busy = False
    finally:
        _probe.close()
    if _busy:
        print(f'[fatal] 端口 {PORT} 已有监听（connect 探测成功）；拒绝双实例并存', flush=True)
        sys.exit(3)
    print(f'SessionHD 复刻服务: http://{HOST}:{PORT}')
    print(f'  后台 /admin/   手机端 /client/   大屏端 /screen/')
    print(f'  WS   ws://{HOST}:{PORT}{ws.WS_PATH}')
    # ★ 访问日志（I9 判据）：默认关（与原站行为一致）；SESSIONHD_ACCESS_LOG=1
    #   时由 eventlet 输出「每请求一行」访问日志，供判据断言可解析。
    _access_mode = (os.environ.get('SESSIONHD_ACCESS_LOG') or '').strip().lower()
    _access = _access_mode in ('1', 'true', 'yes')
    eventlet.wsgi.server(eventlet.listen((HOST, PORT)), dispatch,
                         log_output=(sys.stderr if _access else False))
