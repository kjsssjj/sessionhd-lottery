"""本文件由 sxhd.recreate 自动生成，请勿手改。"""
import os
from flask import Flask, Blueprint, jsonify, request, send_from_directory
import routes
import state

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _static_bp(name, local_dir):
    """把 output/<app>/ 挂到 /<app>/"""
    bp = Blueprint(name, __name__, url_prefix='/' + name)

    @bp.get('/')
    @bp.get('/index.html')
    def index():
        return send_from_directory(os.path.join(ROOT, local_dir), 'index.html')

    @bp.get('/<path:sub>')
    def asset(sub):
        # 主目录没有时，回退到其它端的同名资源（/customer/cdn-res/xxx 实际文件在
        # screen/admin/client 目录下 —— 原站正是多端共用一套 CDN 路径）；cdn-oss
        # 与 cdn-static 之间同名文件也会互相回退。
        base = os.path.join(ROOT, local_dir)
        if not os.path.isfile(os.path.join(base, sub)):
            parts = sub.split('/', 1)
            cands = [sub]
            if parts[0].startswith('cdn-') and len(parts) == 2:
                for pfx in ('cdn-static', 'cdn-res', 'cdn-oss', 'cdn-oss-sz',
                            'cdn-oss-sz-test'):
                    cands.append(pfx + '/' + parts[1])
            for alt in ('output/screen', 'output/admin', 'output/client',
                        'output/clientapp', 'output/webapps'):
                for c in cands:
                    if os.path.isfile(os.path.join(ROOT, alt, c)):
                        return send_from_directory(os.path.join(ROOT, alt), c)
        return send_from_directory(base, sub)

    return bp


def create_app():
    app = Flask(__name__, static_folder=None)

    @app.errorhandler(Exception)
    def _unhandled(err):
        """统一未捕获异常出口：JSON 信封（可解释降级），traceback 只进日志。

        ★ I2 故障注入判据要求：写锁占用 / 只读盘等故障时，客户端收到可读
          message，而不是 Flask 默认的 500 HTML 裸栈。HTTPException（404 等）
          保持原样，不改变既有语义。
        """
        from werkzeug.exceptions import HTTPException
        if isinstance(err, HTTPException):
            return err
        import traceback as _tb
        _tb.print_exc()
        return jsonify({'status': 'error', 'code': 500,
                        'message': f'{type(err).__name__}: {str(err)[:200]}'}), 500

    state.init()
    routes.register(app)
    # 后台管理: /admin/ -> output/admin
    app.register_blueprint(_static_bp('admin', 'output/admin'))
    # 手机端 H5: /client/ -> output/client
    app.register_blueprint(_static_bp('client', 'output/client'))
    # 手机端 H5 主应用: /clientapp/ -> output/clientapp
    app.register_blueprint(_static_bp('clientapp', 'output/clientapp'))
    # 手机端 游戏子应用: /webapps/ -> output/webapps
    app.register_blueprint(_static_bp('webapps', 'output/webapps'))
    # 大屏端: /screen/ -> output/screen
    app.register_blueprint(_static_bp('screen', 'output/screen'))
    # 客户设计器: /customer/designer.html -> output/customer/designer.html
    # （后台「设计…」按钮拼 //host/customer/designer.html#/welcome；
    #   资源在 output/customer/cdn-static/，由 serve_shim 发送时改回站内路径）
    app.register_blueprint(_static_bp('customer', 'output/customer'))
    # 站内 CDN 镜像：把 static.newstartjx.com / res.sessionhd.newstartjx.com
    # 的资源改写成本地 /cdn-mirror/...，首次访问即落盘，之后完全离线可用
    try:
        import cdn_mirror
        cdn_mirror.register(app)
    except Exception as _e:                          # pragma: no cover
        print(f'  ! cdn_mirror 挂载失败: {_e}')
    # 补充接口（routes.py 里没有、但真实前端会调的）——独立模块，重新生成不会丢
    try:
        import extra_routes
        extra_routes.register(app)
    except Exception as _e:                          # pragma: no cover
        print(f'  ! extra_routes 挂载失败: {_e}')
    # 导入抽奖（importcj）原生模块 —— 手写，不进生成器
    try:
        import importcj
        importcj.register(app)
    except Exception as _e:                          # pragma: no cover
        print(f'  ! importcj 挂载失败: {_e}')
    # 证据档案（opt-in）：EVIDENCE=1 时把每个请求/响应归档到 output/evidence/。
    # ★ 原来 evidence.py 只有「读」的调用方（UI），**没有任何写入口** -> 档案永远是空的。
    if os.environ.get('EVIDENCE') == '1':
        try:
            from sxhd.factory import evidence as _ev

            @app.after_request
            def _ev_hook(resp):                      # pragma: no cover
                try:
                    _ev.save_request_log('server',
                                         request.path.strip('/').replace('/', '_') or 'root',
                                         request, resp)
                except Exception:
                    pass
                return resp
            print('  [evidence] 已开启请求归档 -> output/evidence/')
        except Exception as _e:                      # pragma: no cover
            print(f'  ! evidence 挂载失败: {_e}')
    return app


app = create_app()
