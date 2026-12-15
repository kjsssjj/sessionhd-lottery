"""订货会（Sale）商品 CRUD + 轮次保存 —— 「请配置商品列表」闭环的数据源。

能力 / 判据 / 反例
------------------
- 轮次表单「请配置商品列表」字段 saleGoodsList 的选项来自
      GET /m/activity/other/sale/goods/list -> 裸数组
  （SaleEdit-BInFWQtd.js：B.value 直接遍历，value 为整个商品对象，
  value-key=id；返回对象或空数组时选择器无项，「请配置商品列表」永不过）。
- 商品创建走「商品列表」tab 的「添加」弹窗：
      POST/PUT /m/activity/other/sale/goods
  字段（Sale-DaUCYfTR.js form rules）：
      imageList（URL 字符串数组，必填）/ name / unit /
      saleGoodsSpecList（每项 name+price+priceStrategy=fixed）/
      moq（≥1）/ minIncrement（≥1）。
- 轮次保存 POST/PUT /m/activity/other/sales，落 sale_orders_stash.json ——
  与 fe_contract.py:400 的详情 GET /m/activity/other/sales/<id> 同源。
反例：routes.py 桩 goods/list 返回 data:{}（对象非数组）→ 选择器恒空 →
      订货会轮次「请配置商品列表」永不过（GUARDED-MAX-ROUNDS 成员之一）。
数据：data/sale_goods_stash.json；seed 1 个内置商品，图片用本地素材代理
      /m/material/asset/1024（离线可显示）。
"""
import time

from flask import request


def register(app, ctx):
    """挂载订货会商品/轮次接口（ctx 字段见 vote_options.py 同款约定）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body

    GOODS_FILE = 'sale_goods_stash.json'
    ORDERS_FILE = 'sale_orders_stash.json'

    def _seed_goods():
        return [{
            'id': 1, 'activityId': None, 'name': 'E2E商品',
            'description': '', 'imageList': ['/m/material/asset/1024'],
            'unit': '件', 'moq': 1, 'minIncrement': 1,
            'saleGoodsSpecList': [{
                'guid': 'spec-seed-1', 'name': '默认', 'price': 10,
                'priceStrategy': 'fixed', 'saleGoodsStepList': []}],
            'createTime': time.strftime('%Y-%m-%d %H:%M:%S')}]

    def _goods():
        rows = _read_json(GOODS_FILE, None)
        if not isinstance(rows, list) or not rows:
            rows = _seed_goods()
            _write_json(GOODS_FILE, rows)
        return rows

    def _next_id(rows):
        ids = [r.get('id') for r in rows
               if isinstance(r, dict) and isinstance(r.get('id'), int)]
        return (max(ids) if ids else 0) + 1

    def goods_list():
        # 商品选择器：必须是裸数组（前端 e.map / v-for）
        return _reply({'status': 'ok', 'message': '', 'data': _goods()},
                      request.path)

    def goods_view():
        rows = _goods()
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '', 'data': rows},
                          request.path)
        body = _json_body()
        if not isinstance(body, dict):
            body = {}
        if request.method == 'POST':
            body['id'] = body.get('id') or _next_id(rows)
            body.setdefault('createTime',
                            time.strftime('%Y-%m-%d %H:%M:%S'))
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:  # DELETE
            gid = body.get('id')
            rows = [r for r in rows if str(r.get('id')) != str(gid)]
        _write_json(GOODS_FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _orders():
        rows = _read_json(ORDERS_FILE, [])
        return rows if isinstance(rows, list) else []

    def sales_view():
        rows = _orders()
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '', 'data': rows},
                          request.path)
        body = _json_body()
        if not isinstance(body, dict):
            body = {}
        if request.method == 'POST':
            body.setdefault('id', _next_id(rows))
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        elif request.method == 'DELETE':
            rid = body.get('id')
            rows = [r for r in rows if str(r.get('id')) != str(rid)]
        _write_json(ORDERS_FILE, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _ensure_route(path, method, fn, endpoint):
        if ctx.override_route(path, method, fn):
            return
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])

    GOODS = '/m/activity/other/sale/goods'
    SALES = '/m/activity/other/sales'
    _ensure_route(GOODS + '/list', 'GET', goods_list, 'sale_goods_list')
    for _m in ('GET', 'POST', 'PUT', 'DELETE'):
        _ensure_route(GOODS, _m, goods_view, 'sale_goods_' + _m.lower())
    for _m in ('GET', 'POST', 'PUT', 'DELETE'):
        _ensure_route(SALES, _m, sales_view, 'sale_sales_' + _m.lower())
