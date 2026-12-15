"""自定义图形（pixelGraphs）—— 启动仪式/点亮Logo「选择Logo」的数据源。

能力 / 判据 / 反例
------------------
能力：启动仪式（patternCode=launching_default/launching_palm）与点亮Logo
      编辑页的「选择Logo」字段 pixelGraphId 依赖
          GET /m/activity/pixelGraphs -> 数组
      渲染 PreviewCheckbox（PixelGraph-Chnwwq1T.js: pixelGraphList）。
      列表为空时只渲染 el-empty「列表为空，请点击前往添加」，点保存报
      「请选择Logo」。同接口还承载「自定义图形」tab 的增删：
          POST   /m/activity/pixelGraphs  -> GraphUploader 上传（body 即图形对象）
          DELETE /m/activity/pixelGraphs  -> body 带 id 删除
          GET    /m/avatar/shapes         -> 形状字典（square/circle）
判据：页面 Logo 选择器出现 ≥1 个可选项；选一个后保存抓到 pixelGraphId 写入。
反例：routes.py 桩 stub_m_activity_pixelGraphs 返回 data:{}（对象而非数组）
      -> pixelGraphList 恒空 -> 「请选择Logo」永不过（GUARDED 8 项的根因之一，
      同因还有点亮Logo）。
数据：data/pixel_graphs.json；seed 一条内置透明 PNG 图形（preview 用
      data URI，不依赖外部 CDN，离线可渲染）。
"""
import time

from flask import request

# 64x64 透明背景白色像素方块（data URI，离线自渲染）
_PREVIEW = (
    'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaX'
    'HeAAAAVUlEQVR42u3QAQ0AAAgDoPcvrQkewAkRSAAAijlOgAABAgQIECBAgAABAg'
    'QIECBAgAABAgQIECBAgAABAgQIECBAgAABAgQIECBAgAABAgQIEAAAPLJD8d4OJB'
    '/TOQAAAABJRU5ErkJggg==')

_UNUSED = 0  # 占位说明：preview 为运行时生成，勿手改


def register(app, ctx):
    """挂载自定义图形接口（ctx 字段见 vote_options.py 同款约定）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body

    FILE = 'pixel_graphs.json'

    def _seed():
        return [{'id': 1, 'name': '内置图形', 'preview': _PREVIEW,
                 'pointsContent': '[]', 'pointCount': 0,
                 'shapeCode': 'square', 'imageWidth': 64,
                 'createTime': time.strftime('%Y-%m-%d %H:%M:%S')}]

    def _rows():
        rows = _read_json(FILE, None)
        if not isinstance(rows, list) or not rows:
            rows = _seed()
            _write_json(FILE, rows)
        return rows

    def get_graphs():
        return _reply({'status': 'ok', 'message': '', 'data': _rows()},
                      request.path)

    def create_graph():
        body = _json_body()
        if not isinstance(body, dict):
            body = {}
        rows = _rows()
        ids = [r.get('id') for r in rows
               if isinstance(r, dict) and isinstance(r.get('id'), int)]
        body['id'] = (max(ids) if ids else 0) + 1
        body.setdefault('createTime', time.strftime('%Y-%m-%d %H:%M:%S'))
        rows.append(body)
        _write_json(FILE, rows)
        # GraphUploader: C.post(url, n).then(e => push(e)) —— 需返回带 id 的对象
        return _reply({'status': 'ok', 'message': '', 'data': body},
                      request.path)

    def delete_graph():
        body = _json_body()
        gid = body.get('id') if isinstance(body, dict) else None
        rows = [r for r in _rows()
                if not (isinstance(r, dict) and r.get('id') == gid)]
        _write_json(FILE, rows)
        return _reply({'status': 'ok', 'message': '', 'data': True},
                      request.path)

    def get_shapes():
        return _reply({'status': 'ok', 'message': '', 'data': [
            {'code': 'square', 'name': '方形'},
            {'code': 'circle', 'name': '圆形'}]}, request.path)

    def _ensure_route(path, method, fn, endpoint):
        if ctx.override_route(path, method, fn):
            return
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])

    PATH = '/m/activity/pixelGraphs'
    _ensure_route(PATH, 'GET', get_graphs, 'pixel_graphs_list')
    _ensure_route(PATH, 'POST', create_graph, 'pixel_graphs_create')
    _ensure_route(PATH, 'DELETE', delete_graph, 'pixel_graphs_delete')
    _ensure_route('/m/avatar/shapes', 'GET', get_shapes, 'avatar_shapes')
