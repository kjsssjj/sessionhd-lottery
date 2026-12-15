"""客户设计器（customer/designer.html）平台资源与品牌配置接口。

能力 / 判据 / 反例
------------------
能力：designer.html 六个设计器页（#/welcome #/tree #/h5 #/x3d #/contract #/kv）
      中除 welcome（读写闭环在 client_misc.py 的 designer_welcome 表）外的接口：
        GET/POST /m/activity/brand/tree      签到树（GET 回 {activityId,patternCode}，
                                             POST 整树落库 designer_tree 单行表）
        GET/POST /m/activity/other/h5site    H5 微站配置（GET 回已配模板对象，无配置
                                             回无 data；POST 落库 designer_h5site）
        GET      /m/activity/h5site/icons    H5 站点图标库（无参→数组；带 no/size→分页）
        GET      /m/contract/anivideos       电子签约动画视频（系统资源数组）
        GET      /m/activity/fontFamilies    字体族数组（覆盖 routes.py 生成物 stub data:{}）
判据：真浏览器开六页，每页 #app >800B、0 条 pageerror、0 个 >=400 的业务请求；
      #/h5 图标选择器列出图标、#/x3d 图形列表渲染、#/tree 标题不再是 undefined。
反例：修前 tree/icons/anivideos 全 404（#/h5 报错、#/contract 白屏 828B）；
      fontFamilies 回 data:{}（对象）→ #/x3d 抛 "e.filter is not a function"
      （对对象调数组方法）。
数据：data/designer_assets.json —— 线上真值（icons 75 / anivideos 2 / fontFamilies 26 /
      templates 22，2026-12-07 admin cookie 只读抓取）；文件缺失时回最小种子。
      电子签约列表空时回无 data（线上同款），有记录回数组 —— designer `t.filter`
      与 admin GridList（pageable=false：Array.isArray(e)?e:[]）两边契约一致。

消费代码出处（产物实读）：
  index.29895918.js pathMap: icons / contractAnivideo / tree / treeElement /
  fontFamilyPath（本地 mode 前缀 m/）;
  chunk-414597ae: icons 两态消费（带 params → t.dataList||[]；无参 → iconList=数组）;
  h5site 同 chunk @getActivityH5site: GET 对象后按 templateCode 在模板列表里
  find（无 data 时参数 {}，落默认模板）;
  chunk-0b94c630: `contractAnivideoList = e || []`（数组）;
  chunk-d894dd1a: tree GET → `(a&&a.patternCode&&a.extraData)?…:setDefaultAttr()`，
  默认树 patternCode=tree_default；保存 POST 整树。
"""
import json
import sqlite3
import time

import lottery_state as _ls
from flask import request


def register(app, ctx):
    """挂载设计器平台资源接口（ctx 字段见 extra_routes 各模块同款约定）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _json_body = ctx.json_body
    _override_route = ctx.override_route
    _activity_id = getattr(ctx, 'activity_id', None)

    # ---- 平台资源（线上真值种子，文件缺失时最小兜底）----
    _FALLBACK = {
        'icons': [{'id': 1, 'name': '启动仪式', 'code': 'launching', 'image': ''}],
        'anivideos': [{'id': 1, 'code': 'firework', 'name': '烟花',
                       'type': 'system', 'preview': '', 'video': ''}],
        'fontFamilies': [{'id': 1, 'name': '思源黑体',
                          'fontName': '思源黑体 CN Bold Bold',
                          'chargeable': '0', 'ttf': ''}],
    }

    def _assets(kind):
        obj = _read_json('designer_assets.json', None)
        rows = (obj or {}).get(kind) if isinstance(obj, dict) else None
        if not isinstance(rows, list) or not rows:
            rows = _FALLBACK[kind]
        return rows

    # ---- 单行配置表（designer_welcome 同库同模式）：tree / h5site ----
    # table 只接受本模块字面量常量，不来自请求。
    def _single_load(table):
        try:
            with sqlite3.connect(_ls.DB, check_same_thread=False) as c:
                c.execute('CREATE TABLE IF NOT EXISTS %s('
                          'id INTEGER PRIMARY KEY CHECK(id=1), '
                          'payload TEXT NOT NULL, updateTime TEXT)' % table)
                row = c.execute('SELECT payload FROM %s WHERE id=1'
                                % table).fetchone()
            return json.loads(row[0]) if row and row[0] else None
        except Exception:
            return None

    def _single_save(table, payload):
        with sqlite3.connect(_ls.DB, check_same_thread=False) as c:
            c.execute('CREATE TABLE IF NOT EXISTS %s('
                      'id INTEGER PRIMARY KEY CHECK(id=1), '
                      'payload TEXT NOT NULL, updateTime TEXT)' % table)
            c.execute('INSERT INTO %s(id,payload,updateTime) VALUES(1,?,?) '
                      'ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, '
                      'updateTime=excluded.updateTime' % table,
                      (json.dumps(payload, ensure_ascii=False),
                       time.strftime('%Y-%m-%d %H:%M:%S')))
            c.commit()

    # ---- brand/tree：GET 优先读库，POST 整树落库 ----
    def get_tree():
        t = _single_load('designer_tree')
        if not t:
            # 线上真值形状（2026-12-07 实测）：只有 activityId + patternCode；
            # 前端无 extraData 时用 chunk-d894dd1a 内置默认树（tree_default）。
            t = {'activityId': _activity_id, 'patternCode': 'tree_default'}
        return _reply({'status': 'ok', 'message': '', 'data': t}, request.path)

    def post_tree():
        body = _json_body()
        if body:
            _single_save('designer_tree', body)
        return _reply({'status': 'ok', 'message': ''}, request.path)

    # ---- other/h5site：H5 微站活动配置（designer #/h5 页）----
    # 契约出处 chunk-414597ae @getActivityH5site：
    #   this.$http.get($pathMap.h5site).then(e => {
    #     var n = templateList.find(t => t.code === e.templateCode); ... })
    # POST 同路径 body = currTemplate（保存/预览各发一次）。
    # 线上未配置时 GET 回 {"status":"ok","message":""}（无 data，
    # 2026-12-07 实测）——本地同构，修前该 URL 404。
    def get_h5site():
        h = _single_load('designer_h5site')
        if h:
            return _reply({'status': 'ok', 'message': '', 'data': h},
                          request.path)
        return _reply({'status': 'ok', 'message': ''}, request.path)

    def post_h5site():
        body = _json_body()
        if body:
            _single_save('designer_h5site', body)
        return _reply({'status': 'ok', 'message': ''}, request.path)

    # ---- h5site/icons：无参→数组；带 no/size→分页对象（线上两态同款）----
    def get_icons():
        rows = _assets('icons')
        if request.args.get('no') or request.args.get('size'):
            try:
                no = max(int(request.args.get('no') or 1), 1)
                size = max(int(request.args.get('size') or 24), 1)
            except ValueError:
                no, size = 1, 24
            name = (request.args.get('name') or '').strip()
            hit = [r for r in rows
                   if not name or name in str(r.get('name', ''))]
            data = {'pageable': True, 'no': no, 'size': size,
                    'totalPages': (len(hit) + size - 1) // size,
                    'totalElements': len(hit),
                    'dataList': hit[(no - 1) * size: no * size]}
            return _reply({'status': 'ok', 'message': '', 'data': data},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': rows},
                      request.path)

    # ---- contract/anivideos 与 fontFamilies：纯数组 ----
    def get_anivideos():
        return _reply({'status': 'ok', 'message': '',
                       'data': _assets('anivideos')}, request.path)

    def get_fonts():
        return _reply({'status': 'ok', 'message': '',
                       'data': _assets('fontFamilies')}, request.path)

    def get_templates():
        return _reply({'status': 'ok', 'message': '',
                       'data': _assets('templates')}, request.path)

    # ---- 电子签约列表：两方消费契约（产物实读，2026-12-07） ----
    # designer（chunk-0b94c630 @getContractList）：`$http.get(contract)` 无参，
    #   `contractList = e || []` -> `t.filter(...)`，要**纯数组**。
    # admin（HudongList-BxZ7X_A1 -> GridList-CyNWm74r）：`pageable:!1`，无参 GET，
    #   `V.value = Array.isArray(e) ? e : []`，也要**纯数组**。
    #   空时无 data 两边默认值都兼容（线上同款：{"status":"ok","message":""}）。
    # 带 no/size 的调用方（若有）按 GridList pageable=true 契约回分页对象，
    # 与 icons 同款两态分流；当前 admin 侧均为 pageable=false。
    # 两态自证：真界面有记录 rows=1 且含名称、空态 rows=0 0 错（2026-12-07 实测）。
    def get_contracts():
        rows = _read_json('contracts_stash.json', [])
        if not isinstance(rows, list):
            rows = []
        if request.args.get('no') or request.args.get('size'):
            try:
                no = max(int(request.args.get('no') or 1), 1)
                size = max(int(request.args.get('size') or 10), 1)
            except ValueError:
                no, size = 1, 10
            data = {'pageable': True, 'no': no, 'size': size,
                    'totalPages': (len(rows) + size - 1) // size,
                    'totalElements': len(rows),
                    'dataList': rows[(no - 1) * size: no * size]}
            return _reply({'status': 'ok', 'message': '', 'data': data},
                          request.path)
        if not rows:
            return _reply({'status': 'ok', 'message': ''}, request.path)
        return _reply({'status': 'ok', 'message': '', 'data': rows},
                      request.path)

    def get_contract_elements():
        rows = _read_json('contract_elements_stash.json', [])
        if not isinstance(rows, list):
            rows = []
        cid = request.args.get('contractId')
        if cid not in (None, ''):
            rows = [r for r in rows
                    if isinstance(r, dict)
                    and str(r.get('contractId')) == str(cid)]
        if not rows:
            # 线上同款：无记录时回 {"status":"ok","message":""}（无 data），
            # designer 默认参数 [] 兼容。
            return _reply({'status': 'ok', 'message': ''}, request.path)
        return _reply({'status': 'ok', 'message': '', 'data': rows},
                      request.path)

    def _ensure_route(path, method, fn, endpoint):
        if _override_route(path, method, fn):
            return
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])

    _ensure_route('/m/activity/brand/tree', 'GET', get_tree,
                  'designer_tree_get')
    _ensure_route('/m/activity/brand/tree', 'POST', post_tree,
                  'designer_tree_save')
    _ensure_route('/m/activity/other/h5site', 'GET', get_h5site,
                  'designer_h5site_get')
    _ensure_route('/m/activity/other/h5site', 'POST', post_h5site,
                  'designer_h5site_save')
    _ensure_route('/m/activity/h5site/icons', 'GET', get_icons,
                  'designer_h5_icons')
    _ensure_route('/m/contract/anivideos', 'GET', get_anivideos,
                  'designer_anivideos')
    _ensure_route('/m/activity/fontFamilies', 'GET', get_fonts,
                  'designer_fonts')
    _ensure_route('/m/activity/h5site/templates', 'GET', get_templates,
                  'designer_h5_templates')
    _ensure_route('/m/activity/other/contracts', 'GET', get_contracts,
                  'designer_contracts')
    _ensure_route('/m/activity/other/contract/elements', 'GET',
                  get_contract_elements, 'designer_contract_elements')
