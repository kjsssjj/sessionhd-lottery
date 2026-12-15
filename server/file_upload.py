"""文件上传（OSS 直传本地化）—— 所有上传链路的本地真值（唯一实现）。

能力 / 判据 / 反例
------------------
能力：线上所有上传共用一条链（admin 的 index-Y9Krvl2H.js si() / 嘉宾端
      client、clientapp 的同名函数）：
      ① POST /m/upload/policy?dir=&filename=&rename=（变体 /common、
      /override 用于素材库；嘉宾端 /weixin/upload/policy GET）——
      回 OSS 直传 policy（host/dir/签名样式字段）；
      ② 实际上传落本地 data/uploads/<dir>/<key>，回 {Status:'OK'}；
      ③ 静态回显 /uploads/<path:name>（?x-oss-process 参数忽略）。
      断网可用：不依赖 OSS 签名与回源。
判据：POST /m/upload/policy 回 policy（host 指向本地）；按 policy
      上传后 GET /uploads/<key> 回原字节；嘉宾端 GET /weixin/upload/
      policy 同样回 policy。
反例：routes.py 桩 policy 指向原站 OSS（aliyuncs.com）—— 本地上传
      直发线上、离线环境上传全挂；或 policy 回本地但 /uploads 404
      —— 上传成功却看不到图。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L2256..2365（110 行）。无符号被块外引用；注册仍在原位置调用。
"""
import json
import os
import time
import uuid
from types import SimpleNamespace

from flask import jsonify, request


def register(app, ctx):
    """挂载文件上传（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _original_get = ctx.original_get
    _override_route = ctx.override_route

    # ==================================================================
    # 文件上传（OSS 直传本地化）
    # ------------------------------------------------------------------
    # 线上所有上传共用一条链（admin 的 index-Y9Krvl2H.js si() /
    # 嘉宾端 client、clientapp 的同名函数）：
    #   1) POST /m/upload/policy?dir=&filename=&rename=
    #      （变体 /common、/override 用于素材库；嘉宾端 = /weixin/upload/policy，GET）
    #      → {key, policy, accessid, callback, signature, uploadUrl, downloadUrl}
    #   2) 前端把文件以 FormData POST 到 uploadUrl（阿里云 OSS bucket 直传）
    #   3) OSS 200 + {"Status":"OK"} 后前端 resolve(downloadUrl)，业务只存 URL
    #   —— routes.py 里 /m/upload/policy 桩回 data:{}、/weixin/upload/policy
    #      桩回 {status:error}：key/uploadUrl 全是 undefined，所有上传必失败。
    # 本地化：policy 回本地签名包（uploadUrl → /upload/oss，downloadUrl →
    #   /uploads/<key>），/upload/oss 落盘 data/uploads/，/uploads/* 静态回显。
    #   前端常给图片 URL 追加 ?x-oss-process=style/xxx（缩略图样式），
    #   静态路由忽略 query → 回原图，显示不受影响。
    # ==================================================================
    _UPLOAD_ROOT = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'data', 'uploads')

    def _upload_policy_data():
        q = request.args
        dir_ = (q.get('dir') or '').strip()
        name = (q.get('filename') or '').strip()
        rename = (q.get('rename') or '').lower() in ('1', 'true')
        if not name:
            # 嘉宾端 /weixin/upload/policy?original=true 不带 filename：
            # 以前一律落成固定 key「file」→ 所有嘉宾的头像互相覆盖，
            # 大家显示成最后上传的那张。没给文件名就发唯一 key。
            name = 'guest_%s' % uuid.uuid4().hex
            if not dir_:
                dir_ = 'guest'
        # 路径安全：只保留安全段，防穿越
        safe_dir = '/'.join(p for p in dir_.split('/')
                            if p not in ('', '.', '..'))
        safe_name = name.replace('/', '_').replace('\\', '_')
        if rename:
            stem, dot, ext = safe_name.rpartition('.')
            stamp = '%d%03d' % (int(time.time()),
                                int(time.time() * 1000) % 1000)
            safe_name = (stem + '_' + stamp + dot + ext) if dot \
                else (safe_name + '_' + stamp)
        key = (safe_dir + '/' + safe_name) if safe_dir else safe_name
        host = request.host_url.rstrip('/')
        return {
            'key': key,
            'policy': '',
            'accessid': '',
            'callback': '',
            'signature': '',
            'uploadUrl': host + '/upload/oss',
            'downloadUrl': host + '/uploads/' + key,
        }

    def _upload_policy_view():
        return _reply({'status': 'ok', 'message': '',
                       'data': _upload_policy_data()}, request.path)

    # ★ 实测 2026-12-02：routes.py 里只有 /weixin/upload/policy，**没有**
    #   /m/upload/policy —— 上一版 `if _original_get('/m/upload/policy')`
    #   只认 GET rule（本路径不存在）→ 整个 POST override 被跳过
    #   → admin 所有上传 404（t3「年会签到」实测写请求 = /m/upload/policy
    #   404，页面报「请上传图标」永远不过）。
    #   线上同路径 GET=405 / POST=200（data/api/_summary.json 采集记录），
    #   本地两方法都挂（GET 仅供探测，语义无害）。
    @app.route('/m/upload/policy', methods=['GET', 'POST'],
               endpoint='extra_upload_policy')
    def extra_upload_policy():
        return _reply({'status': 'ok', 'message': '',
                       'data': _upload_policy_data()}, request.path)

    # 素材库的 /common、/override 变体 routes.py 没有路由，直接注册
    @app.route('/m/upload/policy/common', methods=['GET', 'POST'],
               endpoint='extra_upload_policy_common')
    @app.route('/m/upload/policy/override', methods=['GET', 'POST'],
               endpoint='extra_upload_policy_override')
    @app.route('/m/upload/policy/common/override', methods=['GET', 'POST'],
               endpoint='extra_upload_policy_common_override')
    def extra_upload_policy_variants():
        return _reply({'status': 'ok', 'message': '',
                       'data': _upload_policy_data()}, request.path)

    # 嘉宾端（client/clientapp/webapps）的 policy 是 GET，且桩回 {status:error}
    _wx_policy_origin = _original_get('/weixin/upload/policy')

    def _wx_upload_policy_view():
        return _reply({'status': 'ok', 'message': '',
                       'data': _upload_policy_data()},
                      '/weixin/upload/policy')

    if _wx_policy_origin:
        _override_route('/weixin/upload/policy', 'GET', _wx_upload_policy_view)

    # 本地 OSS：前端 FormData POST → 按 key 落盘 data/uploads/
    @app.route('/upload/oss', methods=['POST'], endpoint='extra_upload_oss')
    def extra_upload_oss():
        f = request.files.get('file')
        key = (request.form.get('key') or '').strip().lstrip('/')
        if not f or not key:
            return jsonify({'Status': 'FAIL', 'message': 'missing file'}), 400
        norm = os.path.normpath(key)
        if norm.startswith('..') or os.path.isabs(norm):
            return jsonify({'Status': 'FAIL', 'message': 'bad key'}), 400
        dst = os.path.join(_UPLOAD_ROOT, norm)
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        f.save(dst)
        return jsonify({'Status': 'OK'})

    # 静态回显：/uploads/<key>（?x-oss-process 参数自然被忽略）
    @app.route('/uploads/<path:name>', methods=['GET'],
               endpoint='extra_uploads_file')
    def extra_uploads_file(name):
        from flask import send_from_directory
        return send_from_directory(_UPLOAD_ROOT, name)

    return SimpleNamespace()
