"""素材库 + 字典 —— 后台素材库列表/缩略图代理/分类标签下拉（唯一实现）。

能力 / 判据 / 反例
------------------
能力：① 素材库列表：813 条真素材（image 571 / video 66 / audio 176，
      18 个类别，data/decrypted/m__material__libraries.json），支持
      type / category / name / tag 过滤 + no/size 分页（与线上同形）；
      ② 缩略图/原图本地代理 /m/material/asset/<id>：首次从 CDN 拉一次
      落 data/material_cache，之后完全离线，大屏不依赖外网；
      ③ 字典接口 /dictionaries 与 /m/dictionaries：加密信封里回
      [{configGroup, configName, configValue, remark}]，先读
      data/dicts/<group>.json 缓存，分类字典按素材类型分套
      （material_library_<image|audio|video>_category）。
判据：GET /m/material/libraries 回分页信封且 totalElements=813；
      GET /m/material/asset/<id> 回图片字节（断网后仍 200）；
      GET /dictionaries?groupCode=material_library_audio_category 回数组
      且 configValue 是音频类分类（非 image 套混入）。
反例：routes.py 桩 /m/material/libraries 回 data:{} —— 素材库页
      el-table 的 data 为 undefined，列表全空、添加按钮失灵；
      或 asset 代理直连 CDN —— 断网时素材库与大屏背景全部裂图。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L384..559（176 行）。extra_material_libraries 被 _override_get 引用，
经 register() 返回值回导；注册仍在原位置调用。
"""
import json
import os
from types import SimpleNamespace

from flask import request


def register(app, ctx):
    """挂载素材库+字典（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply

    # 后台「素材库」—— 线上 GET /m/material/libraries 有 **813 条**真素材
    # （image 571 / video 66 / audio 176；18 个类别）。
    # 数据已抓全存 data/decrypted/m__material__libraries.json。
    # 支持 type / category / name / tag 过滤 + no/size 分页（与线上同形）。
    # ==================================================================
    _MAT_LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'data', 'decrypted', 'm__material__libraries.json')
    _MAT_DIR = os.path.join(os.path.dirname(os.path.dirname(_MAT_LIB)),
                            'material_cache')
    _mat_cache = {}

    def _mat_all():
        if 'all' not in _mat_cache:
            try:
                with open(_MAT_LIB, encoding='utf-8') as _f:
                    _mat_cache['all'] = (json.load(_f)
                                         .get('data', {}).get('dataList', []))
            except Exception:
                _mat_cache['all'] = []
        return _mat_cache['all']

    def _mat_find(mid):
        for x in _mat_all():
            if str(x.get('id')) == str(mid):
                return x
        return None

    # 素材库缩略图/原图都走本地代理：首次从 CDN 拉一次并落到 data/material_cache，
    # 之后完全离线。后台选中的背景值就是这个本地 URL，大屏不依赖外网。
    # kind=preview 取 previewSrc（视频封面等缩略图），缓存名 <id>.preview<ext>。
    @app.get('/m/material/asset/<int:mid>', endpoint='extra_material_asset')
    def extra_material_asset(mid):
        from flask import abort, send_file
        item = _mat_find(mid)
        kind = (request.args.get('kind') or '').strip()
        if kind == 'preview':
            url = (item or {}).get('previewSrc') or ''
            suffix = '.preview'
            ext0 = '.png'
        else:
            url = (item or {}).get('src') or ''
            suffix = ''
            ext0 = {'video': '.mp4', 'audio': '.mp3'}.get((item or {}).get('type'), '.png')
        if not url:
            abort(404)
        # 线上部分 URL 无扩展名（OSS /files/docs/download/<uuid>），按素材类型兜底，
        # 否则 send_file 会按错误 mimetype 下发（音频/视频无法播放）。
        ext = os.path.splitext(url.split('?')[0])[1] or ext0
        path = os.path.join(_MAT_DIR, '%d%s%s' % (mid, suffix, ext))
        if not os.path.exists(path):
            try:
                import requests
                r = requests.get(url, timeout=20)
                if r.status_code != 200 or len(r.content) < 200:
                    abort(404)
                os.makedirs(_MAT_DIR, exist_ok=True)
                tmp = path + '.tmp'
                with open(tmp, 'wb') as _f:
                    _f.write(r.content)
                os.replace(tmp, path)
            except Exception:
                abort(404)
        return send_file(path, conditional=True)

    def _mat_localize(rows):
        """把远端 src/previewSrc 换成本地代理 URL（原值保留到 remoteSrc/remotePreviewSrc 供排查）。

        - image：src/previewSrc 都指向原图代理（量级小，可预缓存）；
        - video：src 走代理（懒下载）；previewSrc → ?kind=preview 封面图，
          后台列表缩略图不会触发整段视频下载；
        - audio：src 走代理（懒下载），线上无封面保持空。
        """
        out = []
        for x in rows:
            y = dict(x)
            mid = y.get('id')
            t = y.get('type')
            if y.get('src'):
                y['remoteSrc'] = y['src']
            if y.get('previewSrc'):
                y['remotePreviewSrc'] = y['previewSrc']
            if t in (None, 'image'):
                y['src'] = '/m/material/asset/%s' % mid
                y['previewSrc'] = y['src']
            elif t == 'video':
                y['src'] = '/m/material/asset/%s' % mid
                if y.get('previewSrc'):
                    y['previewSrc'] = '/m/material/asset/%s?kind=preview' % mid
            elif t == 'audio':
                y['src'] = '/m/material/asset/%s' % mid
            out.append(y)
        return out

    @app.get('/m/material/libraries')
    def extra_material_libraries():
        rows = list(_mat_all())
        a = request.args
        if a.get('type'):
            rows = [x for x in rows if x.get('type') == a['type']]
        if a.get('category'):
            rows = [x for x in rows if x.get('category') == a['category']]
        if a.get('tag'):
            rows = [x for x in rows if x.get('tag') == a['tag']]
        if a.get('name'):
            kw = a['name'].lower()
            rows = [x for x in rows if kw in (x.get('name') or '').lower()]
        try:
            no = max(1, int(a.get('no') or 1)); size = max(1, int(a.get('size') or 10))
        except Exception:
            no, size = 1, 10
        total = len(rows)
        return _reply({'status': 'ok', 'message': '', 'data': {
            'pageable': True, 'no': no, 'size': size,
            'totalPages': (total + size - 1) // size, 'totalElements': total,
            'dataList': _mat_localize(rows[(no - 1) * size: no * size])}},
            '/m/material/libraries')

    # 素材库分类/标签下拉：线上 GET /dictionaries?groupCode=... 回加密信封，
    # data 为 [{configGroup, configName, configValue, remark}]（前端 dict store 直接 forEach）。
    _MAT_CAT_NAMES = {
        'screen_bg': '大屏背景', 'screen_poster': '大屏海报', 'screen_track': '大屏赛道',
        'screen_distant': '大屏远景', 'hudong': '互动素材', 'kv': '主视觉',
        'client_bg': '手机端背景', 'client_logo': '手机端LOGO', 'client_banner': '手机端Banner',
        'client_result': '手机端结果页', 'countdown': '倒计时', 'shake': '摇一摇',
        'grand': '盛典', 'dynamic': '动态', 'happy': '欢乐', 'romantic': '浪漫',
        'prize_image': '奖品图', 'others': '其他'}
    _MAT_TAG_NAMES = {'business': '商务', 'concise': '简约', 'festival': '节日',
                      'romantic': '浪漫', 'star': '星空'}

    # scripts/harvest_dicts.py 从原站抓下来的字典缓存（data 数组，含 remark）。
    _DICTS_DIR = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'dicts')

    def _dict_rows(group):
        rows = []
        try:
            with open(os.path.join(_DICTS_DIR, group + '.json'), encoding='utf-8') as f:
                cached = json.load(f)
            if isinstance(cached, list) and cached:
                return cached
        except Exception:
            pass
        # 分类字典按素材类型分套：material_library_<image|audio|video>_category。
        # 线上前端按 material_library_${materialType}_category 取；此前只认 image
        # 一套且未按类型过滤（混入音频/视频分类），audio/video 两套回空。
        if group.startswith('material_library_') and group.endswith('_category'):
            want = group[len('material_library_'):-len('_category')]
            if want in ('image', 'audio', 'video'):
                cats = {x.get('category') for x in _mat_all()
                        if x.get('category') and (x.get('type') or 'image') == want}
                cats = sorted(cats, key=lambda c: (0 if c == 'screen_bg' else 1, c))
                rows = [{'configName': _MAT_CAT_NAMES.get(c, c), 'configValue': c}
                        for c in cats]
        elif group == 'material_library_image_tag':
            tags = sorted({x.get('tag') for x in _mat_all() if x.get('tag')})
            rows = [{'configName': _MAT_TAG_NAMES.get(t, t), 'configValue': t}
                    for t in tags]
        return rows

    @app.get('/dictionaries', endpoint='extra_dictionaries')
    def extra_dictionaries():
        # 原站回的是**加密信封**（密文字符串包着 {status,message,data}）：
        # 后台 axios 拦截器先解密再取 .data；若直接回数组，拦截器会把数组当信封，
        # status 为 undefined → 每次都弹一个空白的红色 toast，字典列表也永远为空。
        # 加密前缀用 /m/dictionaries（与 /m/dictionaries 同构）。
        return _reply({'status': 'ok', 'message': '',
                       'data': _dict_rows((request.args.get('groupCode') or '').strip())},
                      '/m/dictionaries')

    # 后台 axios 的 baseURL 带 /m/ 时实际打的是 /m/dictionaries（加密），两个路径都挂。
    # 与 /dictionaries 同构：同样回信封（大屏那套 ajax 也是取 t.data）。
    @app.get('/m/dictionaries', endpoint='extra_m_dictionaries')
    def extra_m_dictionaries():
        return _reply({'status': 'ok', 'message': '',
                       'data': _dict_rows((request.args.get('groupCode') or '').strip())},
                      request.path)

    return SimpleNamespace(material_libraries=extra_material_libraries)
