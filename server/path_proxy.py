"""「上次停留页」持久化 + /m/path 写方法 —— 启动落地页的真源（唯一实现）。

能力 / 判据 / 反例
------------------
能力：PUT/POST/DELETE /m/path?path=<页> 把「上次停留页」落
      data/ui_last_path.json（回 {status:'ok',message:'操作成功'}）；
      _read_last_path() 供 /required 与登录落地逻辑读取。index-*.js 启动
      序列：GET /required 取 data.path -> 首次 router.push。
判据：PUT /m/path?path=/activity/game/xxx -> data/ui_last_path.json
      的 path == /activity/game/xxx；再 GET /required 的 data.path 回读
      同值；登录后首次加载落在该页而非「修改密码」。
反例：修前 routes.py 只生成 GET，PUT/POST/DELETE 全 405 —— 后台所有
      保存类操作弹「加载失败」（实测：修改密码页）；且 /required 永远
      回抓包那刻的 /activity/account/pwd，每次首次加载都落「修改密码」
      （184 字 / 3 个密码框，audit_admin_pages 点侧栏所以没发现）。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L333..381（49 行）。_read_last_path 与 extra_m_path_write 被块外
接线引用，经 register() 返回值回导。
"""
import json
import os
from types import SimpleNamespace

from flask import request


def register(app, ctx):
    """挂载 /m/path 写方法（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply

    # ==================================================================
    # /m/path 的**写**方法 —— 泛化配置代理 + 「上次停留页」持久化。
    # 线上 `PUT /m/path?path=/activity/account/pwd` 回
    #   {"status":"ok","message":"操作成功"}（无 data 字段）。
    # routes.py 只生成了 GET，缺 PUT/POST/DELETE 时 Flask 回 **405**
    # -> 后台保存类操作一律弹「加载失败」（实测：修改密码页）。
    #
    # ★ 同一个 PUT 还是**启动落地页**的真源：index-*.js 启动序列是先
    #   GET /required 取 data.path，再拿它做第一次 router.push：
    #     let n=e.path||`/`, r=dt(); Re.push({path:n,query:r}).then(...)
    #   实测线上 m.sessionhd.com/customer：未登录回 data.path=`/`；
    #   登录后回上次停留页（登录成功分支固定 push /activity/setup/hudong）。
    #   本地原先把这个参数整个丢掉，/required 用的是**抓包那一刻**的
    #   data.path=`/activity/account/pwd` —— 于是每次首次加载都落「修改密码」
    #   （实测 184 字 / 3 个密码框 / 只发 5 个接口），点侧栏或页内改 hash 才正常；
    #   audit_admin_pages 走的是点侧栏，所以 119 页全绿也没发现。
    # ==================================================================
    _LAST_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'data', 'ui_last_path.json')

    def _read_last_path():
        """上次停留页；没记录过就回原站登录后的默认落地页。"""
        try:
            with open(_LAST_PATH, encoding='utf-8') as _f:
                _p = (json.load(_f) or {}).get('path') or ''
        except Exception:
            _p = ''
        if isinstance(_p, str) and _p.startswith('/') and not _p.startswith('//'):
            return _p
        return '/activity/setup/hudong'

    def _save_last_path(_p):
        _p = (_p or '').strip()
        if not (_p.startswith('/') and not _p.startswith('//')):
            return
        try:
            _tmp = _LAST_PATH + '.tmp'
            with open(_tmp, 'w', encoding='utf-8') as _f:
                json.dump({'path': _p}, _f, ensure_ascii=False)
            os.replace(_tmp, _LAST_PATH)
        except Exception:
            pass

    @app.route('/m/path', methods=['PUT', 'POST', 'DELETE'],
               endpoint='extra_m_path_write')
    def extra_m_path_write():
        _save_last_path(request.args.get('path'))
        return _reply({'status': 'ok', 'message': '操作成功'}, '/m/path')

    return SimpleNamespace(
        last_path_read=_read_last_path,
        m_path_write=extra_m_path_write)
