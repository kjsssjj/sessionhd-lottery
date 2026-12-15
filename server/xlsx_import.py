"""后台 Excel 导入族 —— 名单/题库/奖品/轮次 的服务端解析入库（唯一实现）。

能力 / 判据 / 反例
------------------
能力：后台所有 el-upload 直传 .xlsx 的导入入口（用户名单、题库、福利矩阵/
      幸运100%/盲盒/弹珠机奖品、listdraw/ticketdraw/starter 轮次、奖券），
      服务端解析 -> 落 data/*.json 暂存 -> 对应列表接口回读；导入成功后
      前端列表真的出现新行（不是「文件传了 200 但列表还是空」）。
判据：对各导入端点 POST 一个构造 .xlsx（field=file），随后 GET 对应列表
      接口，data 里必须含导入行的字段值；cover=1 时旧行被清空。
反例：拆分前旧 routes.py 桩只回 200 而不入库，列表永远空 —— 即
      「HTTP 200 但 data 不新增」为失败态。

来源：从 `extra_routes.register()` 的闭包中迁出（2026-12-06，E4 能力沉淀）。
依赖经 ctx 注入（reply/read_json/write_json/json_body/override_route/
simple_ids/lottery/lottery_sets/tickets_file），本模块不反向 import
extra_routes（避免循环依赖）；注册仍在 extra_routes.register 的原位置调用，
因此同 rule 的匹配优先级与拆分前逐字节一致。
"""
import json
import re
import time
from types import SimpleNamespace

from flask import request

import lottery_state as _ls


def register(app, ctx):
    """挂载 Excel 导入族（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _read_json = ctx.read_json
    _write_json = ctx.write_json
    _json_body = ctx.json_body
    _override_route = ctx.override_route
    _simple_ids = ctx.simple_ids
    _LOTTERY = ctx.lottery
    _LOTTERY_SETS = ctx.lottery_sets
    _TICKETS_FILE = ctx.tickets_file
    # 奖品条目写入/奖券读取的工具函数住在 lottery_settings.py，
    # 经 ctx 注入（2026-12-06 拆分后补；缺失会 NameError）。
    ACTIVITY_ID = ctx.activity_id
    _items_set = ctx.items_set
    _ticket_rows = ctx.ticket_rows

    def _ensure_route(path, method, fn, endpoint):
        """覆盖已存在 rule；rule 缺失或方法缺失就补挂（否则静默失效）。

        ★ `_override_route` 在 rule 不存在时**静默返回 False**。本块迁出时
          实测 13 处这样失效（routes.py 的桩里没有这些路径的 GET/POST：
          名单导入 / 成绩条目 / 评委 / 答题库 stores / 愿望详情）——
          前端这些页面点列表 405、点导入 404。判据：见各调用处路径
          在真实装配（routes.register + extra_routes.register）后
          url_map 里带上了该 method。
        """
        if _override_route(path, method, fn):
            return True
        app.add_url_rule(path, endpoint=endpoint, view_func=fn,
                         methods=[method])
        return True

    # ==================================================================
    # Excel 导入（服务端解析入库）
    # ------------------------------------------------------------------
    # 后台所有「导入」都是 el-upload 直传 .xlsx（field=file）外加表单
    # data 参数（cover/uniqueIndex/...）。on-success 只认 {status:'ok'}，
    # 个别页面（lucky/welfare/award/rush）直接用返回的 data 渲染。
    # routes.py 里这些接口原先全是桩：文件能传（200）但内容不入库，
    # 列表永远是空的。这里逐入口实现「解析 xlsx → 落 data/*.json 暂存
    # → 对应列表接口回读」，与线上行为对齐。
    # xlsx 读取优先 openpyxl；未安装时回退到内置极简读取器
    # （sharedStrings/inlineStr，覆盖导入模板所需）。
    # ==================================================================
    def _xml_unescape(s):
        import html
        return html.unescape(s)

    def _xlsx_light(data):
        """无 openpyxl 时的最小 xlsx 读取：[(sheet名, [[str, ...], ...])]。"""
        import re as _re
        import zipfile
        from io import BytesIO
        try:
            zf = zipfile.ZipFile(BytesIO(data))
            names = set(zf.namelist())
        except Exception:
            return []
        shared = []
        if 'xl/sharedStrings.xml' in names:
            sx = zf.read('xl/sharedStrings.xml').decode('utf-8', 'replace')
            for si in _re.findall(r'<si>(.*?)</si>', sx, _re.S):
                shared.append(_xml_unescape(''.join(
                    _re.findall(r'<t[^>]*>(.*?)</t>', si, _re.S))))
        titles = {}
        if 'xl/workbook.xml' in names:
            wx = zf.read('xl/workbook.xml').decode('utf-8', 'replace')
            for i, m in enumerate(_re.finditer(
                    r'<sheet[^>]*name="([^"]*)"', wx)):
                titles['xl/worksheets/sheet%d.xml' % (i + 1)] = \
                    _xml_unescape(m.group(1))

        def _nat(p):
            m = _re.search(r'sheet(\d+)', p)
            return int(m.group(1)) if m else 0

        out = []
        for path in sorted((p for p in names
                            if p.startswith('xl/worksheets/sheet')
                            and p.endswith('.xml')), key=_nat):
            sx = zf.read(path).decode('utf-8', 'replace')
            rows = []
            for row_xml in _re.findall(r'<row[^>]*>(.*?)</row>', sx, _re.S):
                cells = {}
                for cm in _re.finditer(r'<c([^>]*)>(.*?)</c>', row_xml, _re.S):
                    attrs, inner = cm.group(1), cm.group(2)
                    ref = _re.search(r'r="([A-Z]+)\d+"', attrs)
                    col = 0
                    if ref:
                        for ch in ref.group(1):
                            col = col * 26 + (ord(ch) - 64)
                        col -= 1
                    tm = _re.search(r't="([^"]+)"', attrs)
                    ctype = tm.group(1) if tm else ''
                    if ctype == 'inlineStr':
                        val = _xml_unescape(''.join(
                            _re.findall(r'<t[^>]*>(.*?)</t>', inner, _re.S)))
                    else:
                        vm = _re.search(r'<v>(.*?)</v>', inner, _re.S)
                        val = _xml_unescape(vm.group(1)) if vm else ''
                        if ctype == 's' and val:
                            try:
                                val = shared[int(val)]
                            except Exception:
                                pass
                    cells[col] = val
                width = (max(cells) + 1) if cells else 0
                rows.append([cells.get(i, '') for i in range(width)])
            out.append((titles.get(path, path.rsplit('/', 1)[-1]), rows))
        return out

    def _xlsx_sheets(stream):
        """读 .xlsx → [(sheet名, [[cell, ...], ...]), ...]。"""
        data = stream.read()
        try:
            from openpyxl import load_workbook
        except ImportError:
            return _xlsx_light(data)
        from io import BytesIO
        try:
            wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
        except Exception:
            return []
        out = []
        try:
            for ws in wb.worksheets:
                out.append((ws.title,
                            [list(r) for r in ws.iter_rows(values_only=True)]))
        finally:
            wb.close()
        return out

    def _cell_str(v):
        if v is None:
            return ''
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v).strip()

    def _sheet_rows(sheet_index=0):
        """取上传文件指定 sheet 的原始行（每格转 str）。"""
        f = request.files.get('file')
        if not f:
            return []
        sheets = _xlsx_sheets(f.stream)
        if not sheets or sheet_index >= len(sheets):
            return []
        return [[_cell_str(c) for c in r] for r in sheets[sheet_index][1]]

    def _nonempty(row):
        return any(str(c).strip() for c in (row or []))

    def _form_int(key, default=0):
        try:
            return int(str(request.form.get(key) or '').split(',')[0] or default)
        except Exception:
            return default

    def _page_of(rows):
        """rows 按 ?no=&size= 分页 → GridList 约定的分页对象。"""
        a = request.args
        try:
            no = max(1, int(a.get('no') or 1))
            size = max(1, int(a.get('size') or 10))
        except Exception:
            no, size = 1, 10
        return {'pageable': True, 'no': no, 'size': size,
                'totalPages': (len(rows) + size - 1) // size,
                'totalElements': len(rows),
                'dataList': rows[(no - 1) * size: no * size]}

    # ── 用户名单（GuestList）────────────────────────────────────────
    # GET 列表分页 + keywords/mobile/groupCode/signinStatus 筛选；
    # POST/PUT/DELETE + /<id> + /batchSignin + /signin；
    # /import 解析 Excel（normal/group/advanced 模板）：列名识别
    # 姓名/手机号码/分组，其余列进 extraData；cover=1 先清空；
    # uniqueIndex 指定唯一标识列（重复则覆盖）；groupIndex 指定分组列；
    # headImgMod=assign/random 时把弹窗里配的头像/手机号映射给前 N 人。
    _GUESTS_FILE = 'guests_stash.json'

    def _guest_rows():
        rows = _read_json(_GUESTS_FILE, [])
        return rows if isinstance(rows, list) else []

    def _guest_save(rows):
        _write_json(_GUESTS_FILE, rows)

    def _guest_view():
        if request.method == 'GET':
            rows = _guest_rows()
            a = request.args
            for k in ('mobile', 'groupCode', 'signinStatus'):
                v = (a.get(k) or '').strip()
                if v:
                    rows = [r for r in rows
                            if str(r.get(k) or '') == v]
            kw = (a.get('keywords') or '').strip()
            if kw:
                rows = [r for r in rows
                        if kw in str(r.get('nickname') or '')
                        or kw in str(r.get('realName') or '')]
            return _reply({'status': 'ok', 'message': '',
                           'data': _page_of(rows)}, request.path)
        body = _json_body()
        rows = _guest_rows()
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            body.setdefault('signinStatus', '0')
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:
            ids = _simple_ids(body)
            rows = [r for r in rows if str(r.get('id')) not in ids]
        _guest_save(rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _guest_item(gid):
        row = next((r for r in _guest_rows()
                    if str(r.get('id')) == str(gid)), None)
        if not row:
            return _reply({'status': 'failure', 'message': '用户不存在'},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': row},
                      request.path)

    def _guest_attr(g, colname):
        if not colname:
            return ''
        if '姓名' in colname or '昵称' in colname:
            return g.get('realName') or g.get('nickname') or ''
        if '手机' in colname:
            return g.get('mobile') or ''
        if '分组' in colname:
            return g.get('groupCode') or ''
        return (g.get('extraData') or {}).get(colname) or ''

    def _guest_import():
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure',
                           'message': '未读取到 Excel 数据'}, request.path)
        header = rows[0]
        data_rows = [r for r in rows[1:] if _nonempty(r)]

        def col_of(*names):
            for i, c in enumerate(header):
                if c and any(n in c for n in names):
                    return i
            return -1

        name_col = col_of('姓名', '昵称')
        if name_col < 0:
            name_col = 0
        mobile_col = col_of('手机')
        group_col = col_of('分组')
        cover = (request.form.get('cover') or '0') in ('1', 'true')
        unique = _form_int('uniqueIndex', name_col)
        group_idx = _form_int('groupIndex', -1)
        head_mod = (request.form.get('headImgMod') or 'user').strip()
        imgs = []
        i = 0
        while True:
            url = request.form.get('guestList[%d].headimgurl' % i)
            if url is None:
                break
            imgs.append({'headimgurl': url,
                         'mobile': request.form.get(
                             'guestList[%d].mobile' % i) or ''})
            i += 1

        old = [] if cover else _guest_rows()
        base = int(time.time() * 1000) % 100000000
        added = []
        for n, r in enumerate(data_rows):
            def cell(ci):
                return r[ci] if 0 <= ci < len(r) else ''
            real = cell(name_col)
            if not real:
                continue
            key_val = cell(unique)
            item = {
                'id': base + n,
                'signinStatus': '0',
                'signinTime': None,
                'blacklist': '0',
                'realName': real,
                'mobile': cell(mobile_col) if mobile_col >= 0 else '',
                'groupCode': cell(group_idx) if group_idx >= 0 else '',
                'nickname': real,
                'headimgurl': '',
                'sex': 'u',
                'blessWords': '',
                'extraData': {},
                'bubbleCode': '',
                'signinRanking': None,
            }
            if group_idx < 0 and group_col >= 0:
                item['groupCode'] = cell(group_col)
            for ci, h in enumerate(header):
                if not h or ci in (name_col, mobile_col, group_col,
                                   group_idx):
                    continue
                item['extraData'][h] = cell(ci)
            if key_val:
                hit = next((j for j, o in enumerate(old)
                            if _guest_attr(o, header[unique] if
                                           unique < len(header) else '')
                            == key_val), None)
                if hit is not None:
                    item['id'] = old[hit].get('id')
                    old.pop(hit)
            added.append(item)
        if head_mod in ('assign', 'random') and imgs:
            for j, item in enumerate(added):
                img = imgs[j % len(imgs)]
                item['headimgurl'] = img['headimgurl']
                if head_mod == 'assign' and img['mobile']:
                    item['mobile'] = img['mobile']
        _guest_save(old + added)
        return _reply({'status': 'ok', 'message': '导入成功',
                       'data': {'count': len(added)}}, request.path)

    def _guest_batch_signin():
        body = _json_body(allow_list=True)
        ids = _simple_ids(body) if isinstance(body, dict) else set()
        rows = _guest_rows()
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        for r in rows:
            if str(r.get('id')) in ids:
                r['signinStatus'] = '1'
                r['signinTime'] = now
        _guest_save(rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _guest_signin():
        body = _json_body()
        gid = body.get('id')
        rows = _guest_rows()
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        for r in rows:
            if str(r.get('id')) == str(gid):
                r['signinStatus'] = '1'
                r['signinTime'] = now
        _guest_save(rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _override_route('/m/activity/guests', 'GET', _guest_view)
    _override_route('/m/activity/guests', 'POST', _guest_view)
    _ensure_route('/m/activity/guests/import', 'POST', _guest_import,
                  'extra_guests_import')
    _override_route('/m/activity/guests/batchSignin', 'POST', _guest_batch_signin)
    _override_route('/m/activity/guests/signin', 'POST', _guest_signin)
    app.add_url_rule('/m/activity/guests', endpoint='extra_guests_crud',
                     view_func=_guest_view, methods=['PUT', 'DELETE'])
    app.add_url_rule('/m/activity/guests/<int:gid>',
                     endpoint='extra_guests_item',
                     view_func=_guest_item, methods=['GET'])

    # ── 评分（Grade）：参赛者 / 评委 ───────────────────────────────
    # entries 模板：名称/描述（照片由弹窗里的 FolderUploader 传后按文件名
    # 映射 imageList[i].name/image）；judges 模板：名称/验证码。
    # cover=1 先清空；列表回读分页 + name 筛选。
    _GRADE_FILE = 'grade_stash.json'

    def _grade_all():
        obj = _read_json(_GRADE_FILE, {})
        return obj if isinstance(obj, dict) else {}

    def _grade_rows(key):
        rows = _grade_all().get(key)
        return rows if isinstance(rows, list) else []

    def _grade_save(key, rows):
        obj = _grade_all()
        obj[key] = rows
        _write_json(_GRADE_FILE, obj)

    def _grade_view(key):
        if request.method == 'GET':
            rows = _grade_rows(key)
            a = request.args
            for f in ('name', 'verifyCode'):
                v = (a.get(f) or '').strip()
                if v:
                    rows = [r for r in rows if v in str(r.get(f) or '')]
            return _reply({'status': 'ok', 'message': '',
                           'data': _page_of(rows)}, request.path)
        body = _json_body()
        rows = _grade_rows(key)
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:
            ids = _simple_ids(body)
            rows = [r for r in rows if str(r.get('id')) not in ids]
        _grade_save(key, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _grade_entries_view():
        return _grade_view('entries')

    def _grade_judges_view():
        return _grade_view('judges')

    def _grade_judges_list():
        return _reply({'status': 'ok', 'message': '',
                       'data': _grade_rows('judges')}, request.path)

    def _grade_entries_list():
        # FormCardDialog「选择参赛者」固定拉 ${url}/list（裸数组）。
        return _reply({'status': 'ok', 'message': '',
                       'data': _grade_rows('entries')}, request.path)

    def _grade_import(key):
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure',
                           'message': '未读取到 Excel 数据'}, request.path)
        data_rows = [r for r in rows[1:] if _nonempty(r)]
        cover = (request.form.get('cover') or '0') in ('1', 'true')
        old = [] if cover else _grade_rows(key)
        images = {}
        i = 0
        while True:
            nm = request.form.get('imageList[%d].name' % i)
            if nm is None:
                break
            images[nm] = (request.form.get('imageList[%d].image' % i)
                          or request.form.get('imageList[%d].src' % i) or '')
            i += 1
        base = int(time.time() * 1000) % 100000000
        added = []
        for n, r in enumerate(data_rows):
            name = _cell_str(r[0] if r else '')
            if not name:
                continue
            if key == 'entries':
                added.append({
                    'id': base + n, 'name': name,
                    'description': _cell_str(r[1] if len(r) > 1 else ''),
                    'image': images.get(name, ''),
                })
            else:
                added.append({
                    'id': base + n, 'name': name,
                    'verifyCode': _cell_str(r[1] if len(r) > 1 else ''),
                })
        _grade_save(key, old + added)
        return _reply({'status': 'ok', 'message': '导入成功',
                       'data': {'count': len(added)}}, request.path)

    def _grade_entries_import():
        return _grade_import('entries')

    def _grade_judges_import():
        return _grade_import('judges')

    def _grade_verify_code():
        rows = _grade_rows('judges')
        for i, r in enumerate(rows):
            if not r.get('verifyCode'):
                r['verifyCode'] = str(
                    1000 + (int(time.time() * 1000) + i) % 9000)
        _grade_save('judges', rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _grade_clear_verify():
        rows = _grade_rows('judges')
        for r in rows:
            r['verifyCode'] = ''
        _grade_save('judges', rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _ensure_route('/m/activity/score/grade/entries', 'GET',
                  _grade_entries_view, 'extra_grade_entries_get')
    _ensure_route('/m/activity/score/grade/entries', 'POST',
                  _grade_entries_view, 'extra_grade_entries_post')
    _ensure_route('/m/activity/score/grade/entries/import', 'POST',
                  _grade_entries_import, 'extra_grade_entries_import')
    _ensure_route('/m/activity/score/grade/entries/list', 'GET',
                  _grade_entries_list, 'extra_grade_entries_list')
    _ensure_route('/m/activity/score/grade/judges', 'GET', _grade_judges_view,
                  'extra_grade_judges_get')
    _ensure_route('/m/activity/score/grade/judges', 'POST', _grade_judges_view,
                  'extra_grade_judges_post')
    _ensure_route('/m/activity/score/grade/judges/import', 'POST',
                  _grade_judges_import, 'extra_grade_judges_import')
    app.add_url_rule('/m/activity/score/grade/entries',
                     endpoint='extra_grade_entries_crud',
                     view_func=_grade_entries_view, methods=['PUT', 'DELETE'])
    app.add_url_rule('/m/activity/score/grade/entries/<int:rid>',
                     endpoint='extra_grade_entries_item', methods=['GET'],
                     view_func=lambda rid: _reply(
                         {'status': 'ok', 'message': '', 'data': next(
                             (r for r in _grade_rows('entries')
                              if str(r.get('id')) == str(rid)), {})},
                         request.path))
    app.add_url_rule('/m/activity/score/grade/judges',
                     endpoint='extra_grade_judges_crud',
                     view_func=_grade_judges_view, methods=['PUT', 'DELETE'])
    app.add_url_rule('/m/activity/score/grade/judges/list',
                     endpoint='extra_grade_judges_list',
                     view_func=_grade_judges_list, methods=['GET'])
    app.add_url_rule('/m/activity/score/grade/judges/verifyCode',
                     endpoint='extra_grade_verify_code',
                     view_func=_grade_verify_code, methods=['POST'])
    app.add_url_rule('/m/activity/score/grade/judges/clearVerifyCode',
                     endpoint='extra_grade_clear_verify',
                     view_func=_grade_clear_verify, methods=['DELETE', 'POST'])

    # ── 答题（Answer）：题库 / 题目 ────────────────────────────────
    # 页面：GET stores → 裸数组（左侧题库 tab）；GET questions?storeId=
    # 分页；CRUD 各自独立。导入 Excel 每个 sheet = 一个题库（sheet 名
    # 即题库名），不存在则新建；模板列：题目/类型/分值/选项A-F/
    # 正确答案/注释。
    _ANSWER_FILE = 'answer_stash.json'

    def _answer_all():
        obj = _read_json(_ANSWER_FILE, {})
        return obj if isinstance(obj, dict) else {}

    def _answer_stores():
        rows = _answer_all().get('stores')
        return rows if isinstance(rows, list) else []

    def _answer_save_stores(rows):
        obj = _answer_all()
        obj['stores'] = rows
        _write_json(_ANSWER_FILE, obj)

    def _answer_questions(store_id):
        qs = _answer_all().get('questions')
        rows = qs.get(str(store_id)) if isinstance(qs, dict) else None
        return rows if isinstance(rows, list) else []

    def _answer_save_questions(store_id, rows):
        obj = _answer_all()
        qs = obj.get('questions')
        qs = qs if isinstance(qs, dict) else {}
        qs[str(store_id)] = rows
        obj['questions'] = qs
        _write_json(_ANSWER_FILE, obj)

    def _answer_store_view():
        if request.method == 'GET':
            return _reply({'status': 'ok', 'message': '',
                           'data': _answer_stores()}, request.path)
        body = _json_body()
        rows = _answer_stores()
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000)
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:
            ids = _simple_ids(body)
            rows = [r for r in rows if str(r.get('id')) not in ids]
            for sid in ids:
                _answer_save_questions(sid, [])
        _answer_save_stores(rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _answer_questions_clear_store():
        _answer_save_stores([])
        obj = _answer_all()
        obj['questions'] = {}
        _write_json(_ANSWER_FILE, obj)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _answer_question_view():
        if request.method == 'GET':
            sid = (request.args.get('storeId') or '').strip()
            rows = _answer_questions(sid) if sid else []
            kw = (request.args.get('subject') or '').strip()
            if kw:
                rows = [r for r in rows
                        if kw in str(r.get('subject') or '')]
            return _reply({'status': 'ok', 'message': '',
                           'data': _page_of(rows)}, request.path)
        body = _json_body()
        sid = str(body.get('storeId')
                  or (request.args.get('storeId') or ''))
        rows = _answer_questions(sid)
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000)
            body['storeId'] = sid or body.get('storeId')
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
            if sid:
                for r in rows:
                    if str(r.get('id')) == str(body.get('id')):
                        r['storeId'] = sid
        else:
            ids = _simple_ids(body)
            rows = [r for r in rows if str(r.get('id')) not in ids]
        _answer_save_questions(sid, rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _answer_questions_clear():
        body = _json_body()
        _answer_save_questions(str(body.get('storeId') or ''), [])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    _ANSWER_TYPE = {'单选': '0', '多选': '1', '问答': '2', '排序': '3'}

    def _answer_import():
        f = request.files.get('file')
        if not f:
            return _reply({'status': 'failure',
                           'message': '未读取到 Excel 数据'}, request.path)
        sheets = _xlsx_sheets(f.stream)
        stores = _answer_stores()
        by_name = {str(s.get('name') or ''): s for s in stores}
        base = int(time.time() * 1000) % 100000
        total = 0
        for si, (title, raw) in enumerate(sheets):
            rows = [r for r in ([_cell_str(c) for c in row] for row in raw)
                    if _nonempty(r)]
            if len(rows) < 2:
                continue
            header = rows[0]

            def col_of(*names):
                for ci, h in enumerate(header):
                    if h and any(n in h for n in names):
                        return ci
                return -1

            cols = {
                'subject': col_of('题目'),
                'type': col_of('类型'),
                'score': col_of('分值'),
                'correct': col_of('正确答案', '答案'),
                'note': col_of('注释'),
            }
            opt_cols = {}
            for k in 'ABCDEF':
                opt_cols[k] = col_of('选项' + k, '选项 ' + k)
            store_name = (title or ('题库%d' % (si + 1))).strip()
            store = by_name.get(store_name)
            if not store:
                store = {'id': base + len(stores), 'name': store_name}
                stores.append(store)
                by_name[store_name] = store
            qs = _answer_questions(store['id'])
            for n, r in enumerate(rows[1:]):
                def cell(ci):
                    return r[ci] if 0 <= ci < len(r) else ''

                subject = cell(cols['subject']) if cols['subject'] >= 0 \
                    else ''
                if not subject:
                    continue
                raw_type = cell(cols['type']) if cols['type'] >= 0 else ''
                qtype = _ANSWER_TYPE.get(raw_type, raw_type or '0')
                if qtype not in ('0', '1', '2', '3'):
                    qtype = '0'
                try:
                    score = int(float(cell(cols['score'])
                                      if cols['score'] >= 0 else '') or 10)
                except Exception:
                    score = 10
                item = {
                    'id': base + si * 1000 + n,
                    'storeId': store['id'],
                    'subject': subject,
                    'type': qtype,
                    'score': score,
                    'correct': cell(cols['correct']).replace(' ', '').upper()
                    if cols['correct'] >= 0 else '',
                    'note': cell(cols['note']) if cols['note'] >= 0 else '',
                    'status': 'wait',
                }
                for k, ci in opt_cols.items():
                    item['option' + str('ABCDEF'.index(k) + 1)] = \
                        cell(ci) if ci >= 0 else ''
                qs.append(item)
                total += 1
            _answer_save_questions(store['id'], qs)
        _answer_save_stores(stores)
        return _reply({'status': 'ok', 'message': '导入成功',
                       'data': {'count': total}}, request.path)

    _ensure_route('/m/activity/game/answer/stores', 'GET', _answer_store_view,
                  'extra_answer_stores_get')
    _ensure_route('/m/activity/game/answer/stores', 'POST', _answer_store_view,
                  'extra_answer_stores_post')
    _override_route('/m/activity/game/answer/questions', 'GET',
                    _answer_question_view)
    _override_route('/m/activity/game/answer/questions', 'POST',
                    _answer_question_view)
    _ensure_route('/m/activity/game/answer/questions/import', 'POST',
                  _answer_import, 'extra_answer_questions_import')
    app.add_url_rule('/m/activity/game/answer/stores',
                     endpoint='extra_answer_stores_crud',
                     view_func=_answer_store_view, methods=['PUT', 'DELETE'])
    app.add_url_rule('/m/activity/game/answer/stores/clear',
                     endpoint='extra_answer_stores_clear',
                     view_func=_answer_questions_clear_store, methods=['DELETE'])
    app.add_url_rule('/m/activity/game/answer/questions',
                     endpoint='extra_answer_questions_crud',
                     view_func=_answer_question_view, methods=['PUT', 'DELETE'])
    app.add_url_rule('/m/activity/game/answer/questions/clear',
                     endpoint='extra_answer_questions_clear',
                     view_func=_answer_questions_clear, methods=['PUT', 'POST'])

    # ── 心愿 / 签清单（Wish）─────────────────────────────────────
    # 模板：签内容/能否实现（是/否）；cover=1 先清空。列表分页回读，
    # 筛选 reachable/sticksStatus/status/sourceType；支持审核/可否
    # 实现/删除/清空（页面批量操作）。
    _WISH_FILE = 'wish_stash.json'

    def _wish_rows():
        rows = _read_json(_WISH_FILE, [])
        return rows if isinstance(rows, list) else []

    def _wish_save(rows):
        _write_json(_WISH_FILE, rows)

    def _wish_view():
        if request.method == 'GET':
            rows = _wish_rows()
            a = request.args
            for k in ('reachable', 'sticksStatus', 'status', 'sourceType'):
                v = (a.get(k) or '').strip()
                if v:
                    rows = [r for r in rows if str(r.get(k) or '') == v]
            return _reply({'status': 'ok', 'message': '',
                           'data': _page_of(rows)}, request.path)
        if request.method == 'POST':
            body = _json_body()
            rows = _wish_rows()
            body.setdefault('id', int(time.time() * 1000) % 100000)
            body.setdefault('sourceType', 'input')
            body.setdefault('reachable', '0')
            body.setdefault('sticksStatus', '0')
            body.setdefault('createTime', time.strftime('%Y-%m-%d %H:%M:%S'))
            rows.append(body)
            _wish_save(rows)
            return _reply({'status': 'ok', 'message': '操作成功',
                           'data': body}, request.path)
        body = _json_body()
        ids = _simple_ids(body)
        _wish_save([r for r in _wish_rows()
                    if str(r.get('id')) not in ids])
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _wish_batch(field):
        body = _json_body()
        ids = _simple_ids(body)
        val = str(body.get(field) or '')
        rows = _wish_rows()
        for r in rows:
            if str(r.get('id')) in ids:
                r[field] = val
        _wish_save(rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _wish_status():
        body = _json_body()
        ids = _simple_ids(body)
        status = str(body.get('status') or '')
        rows = _wish_rows()
        for r in rows:
            if str(r.get('id')) in ids:
                r['status'] = status
        _wish_save(rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _wish_import():
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure',
                           'message': '未读取到 Excel 数据'}, request.path)
        header = rows[0]

        def col_of(*names):
            for ci, h in enumerate(header):
                if h and any(n in h for n in names):
                    return ci
            return -1

        content_col = col_of('签内容', '愿望内容', '内容')
        if content_col < 0:
            content_col = 0
        reach_col = col_of('能否实现', '可否实现')
        cover = (request.form.get('cover') or '0') in ('1', 'true')
        old = [] if cover else _wish_rows()
        base = int(time.time() * 1000) % 100000
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        added = []
        for n, r in enumerate(rows[1:]):
            if not _nonempty(r):
                continue
            content = r[content_col] if content_col < len(r) else ''
            if not content:
                continue
            reach_raw = r[reach_col] if 0 <= reach_col < len(r) else ''
            added.append({
                'id': base + n,
                'content': content,
                'reachable': '1' if reach_raw in ('是', '1', 'true', '可')
                else '0',
                'sticksStatus': '0',
                'sourceType': 'import',
                'createTime': now,
            })
        _wish_save(old + added)
        return _reply({'status': 'ok', 'message': '导入成功',
                       'data': {'count': len(added)}}, request.path)

    _ensure_route('/m/activity/other/wish/details', 'GET', _wish_view,
                  'extra_wish_details_get')
    _ensure_route('/m/activity/other/wish/details', 'POST', _wish_view,
                  'extra_wish_details_post')
    _ensure_route('/m/activity/other/wish/details/import', 'POST', _wish_import,
                  'extra_wish_details_import')
    app.add_url_rule('/m/activity/other/wish/details',
                     endpoint='extra_wish_details_crud',
                     view_func=_wish_view, methods=['DELETE'])
    app.add_url_rule('/m/activity/other/wish/details/clear',
                     endpoint='extra_wish_clear', methods=['POST', 'PUT', 'DELETE'],
                     view_func=lambda: (_wish_save([]),
                                        _reply({'status': 'ok',
                                                'message': '操作成功'},
                                               request.path))[1])
    app.add_url_rule('/m/activity/other/wish/details/status',
                     endpoint='extra_wish_status', methods=['POST'],
                     view_func=_wish_status)
    app.add_url_rule('/m/activity/other/wish/details/reachable',
                     endpoint='extra_wish_reachable', methods=['POST'],
                     view_func=lambda: _wish_batch('reachable'))

    # ── 获奖名单（Award）：导入返回行数组（前端直接合并进 awardDetailList）
    # 模板：姓名/岗位；图片按文件名映射 imageList[i].name/src。
    _AWARD_FILE = 'award_stash.json'

    def _award_import():
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure',
                           'message': '未读取到 Excel 数据'}, request.path)
        header = rows[0]

        def col_of(*names):
            for ci, h in enumerate(header):
                if h and any(n in h for n in names):
                    return ci
            return -1

        name_col = col_of('姓名', '名称')
        if name_col < 0:
            name_col = 0
        pos_col = col_of('岗位', '职位', '描述')
        images = {}
        i = 0
        while True:
            nm = request.form.get('imageList[%d].name' % i)
            if nm is None:
                break
            images[nm] = (request.form.get('imageList[%d].src' % i)
                          or request.form.get('imageList[%d].image' % i) or '')
            i += 1
        items = []
        for n, r in enumerate(rows[1:]):
            if not _nonempty(r):
                continue
            name = r[name_col] if name_col < len(r) else ''
            if not name:
                continue
            items.append({
                'id': int(time.time() * 1000) % 100000 + n,
                'name': name,
                'position': r[pos_col] if 0 <= pos_col < len(r) else '',
                'image': images.get(name, ''),
            })
        _write_json(_AWARD_FILE, items)
        return _reply({'status': 'ok', 'message': '导入成功', 'data': items},
                      request.path)

    _override_route('/m/activity/other/awards/detail/import', 'POST',
                    _award_import)
    app.add_url_rule('/m/activity/other/awards/detail/import',
                     endpoint='extra_award_import', methods=['POST'],
                     view_func=_award_import)
    app.add_url_rule('/m/activity/other/awards/detail',
                     endpoint='extra_award_detail', methods=['GET'],
                     view_func=lambda: _reply(
                         {'status': 'ok', 'message': '',
                          'data': _page_of(_read_json(_AWARD_FILE, [])
                                           if isinstance(
                                               _read_json(_AWARD_FILE, []),
                                               list) else [])},
                         request.path))

    # ── 抢答题目（Rush）：导入返回题目数组，前端自己 push 进轮次
    # 模板列：类型/题目/超时时间/分值/选项A-D/正确答案；
    # 类型映射：单选题→radio，多选题→checkbox。
    def _rush_import():
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure',
                           'message': '未读取到 Excel 数据'}, request.path)
        header = rows[0]

        def col_of(*names):
            for ci, h in enumerate(header):
                if h and any(n in h for n in names):
                    return ci
            return -1

        cols = {
            'type': col_of('类型'),
            'subject': col_of('题目'),
            'timeout': col_of('超时'),
            'score': col_of('分值'),
            'correct': col_of('正确答案', '答案'),
        }
        opt_cols = {k: col_of('选项' + k, '选项 ' + k) for k in 'ABCD'}
        items = []
        for n, r in enumerate(rows[1:]):
            if not _nonempty(r):
                continue
            def cell(ci):
                return r[ci] if 0 <= ci < len(r) else ''

            subject = cell(cols['subject']) if cols['subject'] >= 0 else ''
            if not subject:
                continue
            raw_type = cell(cols['type']) if cols['type'] >= 0 else ''
            qtype = 'checkbox' if '多选' in raw_type else 'radio'
            try:
                timeout = int(float(cell(cols['timeout'])
                                    if cols['timeout'] >= 0 else '') or 30)
            except Exception:
                timeout = 30
            try:
                score = int(float(cell(cols['score'])
                                  if cols['score'] >= 0 else '') or 10)
            except Exception:
                score = 10
            item = {
                'subject': subject, 'type': qtype,
                'timeout': timeout, 'score': score,
                'correct': (cell(cols['correct'])
                            if cols['correct'] >= 0 else '')
                .replace(' ', '').upper(),
                'note': '', 'status': 'wait',
            }
            for k, ci in opt_cols.items():
                item['option' + str('ABCD'.index(k) + 1)] = \
                    cell(ci) if ci >= 0 else ''
            items.append(item)
        return _reply({'status': 'ok', 'message': '导入成功', 'data': items},
                      request.path)

    _override_route('/m/activity/other/rushs/question/import', 'POST',
                    _rush_import)
    app.add_url_rule('/m/activity/other/rushs/question/import',
                     endpoint='extra_rush_import', methods=['POST'],
                     view_func=_rush_import)

    # ==================================================================
    # Excel 导入 · 奖品族（福利矩阵 / 幸运100% / 盲盒 / 弹珠机）
    #
    # 前端实读（assets 内 HudongPrizeExcelImport）：
    #   · 福利矩阵  action=lottery/${category}s/prize/import，onSuccess
    #     直接把 data 的 totalRow/totalCol/welfarePrizeList 填进表单矩阵
    #     —— 服务端**不必落库**，回解析结果即可。
    #   · 幸运100%  action=lottery/lucky/prize/import，onSuccess 收到的是
    #     **数组**，前端自己 push 进奖品列表（保存时才落库）。
    #   · 盲盒/弹珠机 action=lottery/{box|pachinko}/prizes/import，模板是
    #     「每个 sheet 一个等级」的多 sheet 表，onSuccess 后页面整体 reload
    #     （levels + prizes），所以这里直接覆盖落 _items_set。
    # ==================================================================
    _PRIZE_TYPE_MAP = {'普通奖品': 'normal', '空白奖品': 'blank',
                       '兜底奖品': 'safety', '内定奖品': 'appoint',
                       '安全奖品': 'safety'}
    _PRIZE_IMAGE = ('https://static.newstartjx.com/files/docs/download/'
                    'ab933733-2a66-4514-bb32-48460afff0fd')

    def _cell_int(v, default=0):
        s = _cell_str(v).replace(',', '').replace('，', '')
        try:
            return int(float(s))
        except Exception:
            return default

    def _cell_at(row, idx):
        if idx is None or idx < 0 or idx >= len(row or []):
            return ''
        return _cell_str(row[idx])

    def _header_index(head, names, default=None):
        """表头找列：先精确匹配再包含匹配，找不到回 default。"""
        cells = [_cell_str(c).replace(' ', '') for c in (head or [])]
        for i, c in enumerate(cells):
            if c and c in names:
                return i
        for i, c in enumerate(cells):
            if c and any(n in c for n in names):
                return i
        return default

    def _tokens(txt):
        """单元格文本按中英文逗号/顿号/分号拆成多个词。"""
        s = _cell_str(txt)
        for ch in ('，', '、', '；', ';', '|', '/'):
            s = s.replace(ch, ',')
        return [x.strip() for x in s.split(',') if x.strip()]

    def _yes_no(txt, default='0'):
        t = _cell_str(txt).replace(' ', '')
        if t in ('是', '有', '1', 'true', 'True', '允许', '开启', '启用'):
            return '1'
        if t in ('否', '无', '0', 'false', 'False', '不允许', '关闭'):
            return '0'
        return default

    def _scroll_val(txt):
        t = _cell_str(txt).replace(' ', '')
        if '组内未中奖' in t:
            return '4'
        if '组内所有' in t:
            return '3'
        if '所有未中奖' in t:
            return '2'
        return '1'

    def _repeat_val(txt):
        t = _cell_str(txt)
        if '独立' in t:
            return '2'
        if '是' in t or t.startswith('允许') or ('重复' in t and '不' not in t):
            return '2'
        return '0'

    def _pick_type(txt):
        return _PRIZE_TYPE_MAP.get(_cell_str(txt).replace(' ', ''), 'normal')

    def _form_bool(key, default=False):
        v = request.form.get(key)
        if v is None:
            return default
        return str(v) in ('1', 'true', 'True', 'on', 'yes')

    def _welfare_prize_import():
        """福利矩阵：整个 sheet 就是总榜格子，回 {totalRow,totalCol,奖品}。"""
        f = request.files.get('file')
        if not f:
            return _reply({'status': 'failure', 'message': '请选择导入文件'},
                          request.path)
        try:
            sheets = _xlsx_sheets(f.stream)
        except Exception:
            return _reply({'status': 'failure', 'message': '文件解析失败'},
                          request.path)
        rows = [r for r in (sheets[0][1] if sheets else []) if _nonempty(r)]
        if not rows:
            return _reply({'status': 'failure', 'message': '文件内容为空'},
                          request.path)
        total_col = max(len(r) for r in rows)
        while total_col > 0 and all(
                not _cell_at(r, total_col - 1) for r in rows):
            total_col -= 1
        if total_col <= 0:
            return _reply({'status': 'failure', 'message': '文件内容为空'},
                          request.path)
        prizes = []
        for r in rows:
            for ci in range(total_col):
                txt = _cell_at(r, ci)
                prizes.append({'name': txt, 'prizeName': txt, 'no': '',
                               'image': '', 'type': 'other'})
        return _reply({'status': 'ok', 'message': '导入成功',
                       'data': {'totalRow': len(rows),
                                'totalCol': total_col,
                                'welfarePrizeList': prizes}}, request.path)

    def _lucky_prize_import():
        """幸运100%：表头 奖品名称/库存/描述/类型/权重 → 回数组。"""
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure', 'message': '文件内容为空'},
                          request.path)
        head = rows[0]
        i_name = _header_index(head, ('奖品名称', '名称'), 0)
        i_stock = _header_index(head, ('奖品库存', '库存'), 1)
        i_desc = _header_index(head, ('奖品描述', '描述', '奖品说明'), 2)
        i_type = _header_index(head, ('类型',), 3)
        i_weight = _header_index(head, ('奖品权重', '权重'), 4)
        items = []
        for r in rows[1:]:
            if not _nonempty(r):
                continue
            name = _cell_at(r, i_name)
            if not name:
                continue
            items.append({
                'name': name,
                'stock': _cell_int(_cell_at(r, i_stock), 0),
                'description': _cell_at(r, i_desc),
                'type': _pick_type(_cell_at(r, i_type)),
                'weight': _cell_int(_cell_at(r, i_weight), 1),
            })
        if not items:
            return _reply({'status': 'failure', 'message': '没有可导入的奖品'},
                          request.path)
        return _reply({'status': 'ok', 'message': '导入成功', 'data': items},
                      request.path)

    def _levels_prize_import(kind):
        """盲盒/弹珠机：多 sheet，每 sheet 一个等级 + 若干奖品。"""

        def _import():
            f = request.files.get('file')
            if not f:
                return _reply({'status': 'failure',
                               'message': '请选择导入文件'}, request.path)
            try:
                sheets = _xlsx_sheets(f.stream)
            except Exception:
                return _reply({'status': 'failure',
                               'message': '文件解析失败'}, request.path)
            levels, prizes = [], []
            seq = int(time.time() * 1000) % 100000000
            for si, (sheet_name, raw_rows) in enumerate(sheets):
                rows = [r for r in raw_rows if _nonempty(r)]
                if not rows:
                    continue
                # 等级表头行（含「等级名称」，容错前导空行）
                head_i = None
                for ri, r in enumerate(rows[:5]):
                    if any('等级名称' in _cell_str(c) for c in r):
                        head_i = ri
                        break
                if head_i is None:
                    continue
                head = rows[head_i]
                val = rows[head_i + 1] if head_i + 1 < len(rows) else []
                i_ln = _header_index(head, ('等级名称',), 0)
                i_ld = _header_index(head, ('等级描述',), 1)
                i_lw = _header_index(head, ('等级权重',), 2)
                i_lg = _header_index(head, ('大奖标识',))
                i_lv = _header_index(head, ('等级级别',))
                lname = _cell_at(val, i_ln) or _cell_str(sheet_name) or \
                    ('等级%d' % (si + 1))
                lid = seq
                seq += 1
                levels.append({
                    'id': lid, 'activityId': ACTIVITY_ID,
                    'name': lname,
                    'description': _cell_at(val, i_ld),
                    'weight': _cell_int(_cell_at(val, i_lw), 1),
                    'grand': _yes_no(_cell_at(val, i_lg), '0'),
                    'level': _cell_int(_cell_at(val, i_lv), si + 1),
                    'sort': si,
                })
                # 奖品表头行（含「奖品名称」，在等级值行之后）
                p_head_i = None
                for ri in range(head_i + 2, len(rows)):
                    if any('奖品名称' in _cell_str(c) for c in rows[ri]):
                        p_head_i = ri
                        break
                if p_head_i is None:
                    continue
                ph = rows[p_head_i]
                ip_name = _header_index(ph, ('奖品名称',), 0)
                ip_stock_status = _header_index(ph, ('库存管理',), 1)
                ip_stock = _header_index(ph, ('奖品库存', '库存'), 2)
                ip_desc = _header_index(ph, ('奖品描述', '描述'), 3)
                ip_type = _header_index(ph, ('类型',), 4)
                ip_weight = _header_index(ph, ('奖品权重', '权重'), 5)
                ip_sort = _header_index(ph, ('排序',), 6)
                for pi, r in enumerate(rows[p_head_i + 1:]):
                    nm = _cell_at(r, ip_name)
                    if not nm:
                        continue
                    prizes.append({
                        'id': seq, 'activityId': ACTIVITY_ID,
                        'levelId': lid, 'name': nm,
                        'image': _PRIZE_IMAGE,
                        'stockStatus': _yes_no(_cell_at(r, ip_stock_status),
                                               '0'),
                        'stock': _cell_int(_cell_at(r, ip_stock), 100),
                        'description': _cell_at(r, ip_desc),
                        'type': _pick_type(_cell_at(r, ip_type)),
                        'weight': _cell_int(_cell_at(r, ip_weight), 1),
                        'guestIdList': [], 'guestList': [],
                        'sort': _cell_int(_cell_at(r, ip_sort), (pi + 1) * 10),
                    })
                    seq += 1
            if not levels:
                return _reply({'status': 'failure',
                               'message': '未识别到等级表，请使用模板文件'},
                              request.path)
            _items_set(kind + '_levels', levels)
            _items_set(kind + '_prizes', prizes)
            return _reply({'status': 'ok',
                           'message': '导入成功 %d 个等级' % len(levels),
                           'data': {}}, request.path)

        return _import

    def _ensure_post(path, fn, endpoint):
        """确保 path 的 POST 落在 fn 上：已有规则就地换，没有再补。"""
        _ensure_route(path, 'POST', fn, endpoint)

    _ensure_post('%s/welfares/prize/import' % _LOTTERY,
                 _welfare_prize_import, 'extra_welfare_prize_import')
    _ensure_post('%s/lucky/prize/import' % _LOTTERY,
                 _lucky_prize_import, 'extra_lucky_prize_import_real')
    for _kind in ('box', 'pachinko'):
        _ensure_post('%s/%s/prizes/import' % (_LOTTERY, _kind),
                     _levels_prize_import(_kind),
                     'extra_%s_prizes_import_real' % _kind)

    # ==================================================================
    # Excel 导入 · 轮次（listdraw / ticketdraw / starter 系列）
    #
    # listdraw-import-template.xlsx / ticketdraw-template.xlsx 实读：
    # 一行 = 一个轮次（显示风格/奖项名称/奖品名称/奖品数量(中奖人数)/
    # 重复中奖/允许重抽/滚动范围/分组类型/参与分组）。导入成功后前端
    # reload 列表（读 lottery_state.list_rounds 的同一缓存），因此逐行
    # _ls.save_round(cat, payload)。
    # starter writing 模板（奖项名称/奖品名称/奖品数量/重复中奖）的轮次
    # 存 data/starter_<hudong>_draws.json，GET 回**裸数组**（Writing 列表
    # 实读 m/activity/starter/writing/draws）。
    # ==================================================================
    def _round_import(cat):
        def _import():
            rows = _sheet_rows()
            if not rows:
                return _reply({'status': 'failure', 'message': '文件内容为空'},
                              request.path)
            head = rows[0]
            i_style = _header_index(head, ('显示风格',), 0)
            i_name = _header_index(head, ('奖项名称',), 1)
            i_prize = _header_index(head, ('奖品名称',), 2)
            i_num = _header_index(head, ('奖品数量', '中奖人数'), 3)
            i_repeat = _header_index(head, ('重复中奖',), 4)
            # 缺列时不能用固定默认，否则会错位取到相邻列的值：
            #   listdraw 模板无「分组类型」、ticketdraw 模板无「允许重抽」。
            i_redraw = _header_index(head, ('允许重抽',))
            i_scroll = _header_index(head, ('滚动范围',))
            i_gtype = _header_index(head, ('分组类型',))
            i_group = _header_index(head, ('参与分组',))
            if _form_bool('cover'):
                for rd in _ls.list_rounds(cat):
                    if rd.get('id'):
                        _ls.delete_round(cat, rd['id'])
            created = 0
            for ri, r in enumerate(rows[1:], 1):
                if not _nonempty(r):
                    continue
                name = _cell_at(r, i_name)
                prize_names = _tokens(_cell_at(r, i_prize))
                if not name and not prize_names:
                    continue
                counts = [int(x) for x in _tokens(_cell_at(r, i_num))
                          if x.isdigit()] or []
                plist = []
                for pi, pn in enumerate(prize_names or ['']):
                    pnum = counts[pi] if pi < len(counts) else \
                        (counts[0] if counts else 0)
                    plist.append({'name': pn, 'prizeName': pn,
                                  'num': pnum, 'image': _PRIZE_IMAGE})
                total = sum(int(p['num'] or 0) for p in plist) or 1
                style = _cell_at(r, i_style)
                payload = {
                    'name': name or ('轮次%d' % ri),
                    'num': total, 'subName': '', 'image': _PRIZE_IMAGE,
                    'status': 'w', 'sort': ri,
                    'repeatDraw': _repeat_val(_cell_at(r, i_repeat)),
                    'redrawAble': _yes_no(_cell_at(r, i_redraw), '0'),
                    'redrawCount': 0,
                    'scrollAll': _scroll_val(_cell_at(r, i_scroll)),
                    'extraData': {'displayStyle': style},
                    'hudongPattern': {'name': style, 'code': ''},
                    'hudongJoinGroup': {
                        'groupType': _cell_at(r, i_gtype) or 'all',
                        'extraData': {'groupCode': _cell_at(r, i_group)},
                    },
                    'hudongPrizeList': plist,
                }
                _ls.save_round(cat, payload)
                created += 1
            return _reply({'status': 'ok',
                           'message': '导入成功 %d 个轮次' % created},
                          request.path)

        return _import

    def _starter_hudong(value=None):
        """从 view 参数（通配路由）或请求路径取出 hudong，并清洗为安全文件名。"""
        name = value
        if not name:
            m = re.search(r'/starter/([^/]+)/draws', request.path)
            name = m.group(1) if m else 'writing'
        return ''.join(ch for ch in str(name)
                       if ch.isalnum() or ch in '_-') or 'writing'

    def _starter_draws_file(hudong):
        return 'starter_%s_draws.json' % hudong

    def _starter_draws_rows(hudong):
        rows = _read_json(_starter_draws_file(hudong), [])
        return rows if isinstance(rows, list) else []

    def _starter_draws_view(hudong=None):
        """starter 各页面的奖项轮次：GET 回信封，data 为裸数组；
        POST/PUT/DELETE 落 stash。"""
        hudong = _starter_hudong(hudong)
        rows = _starter_draws_rows(hudong)
        if request.method == 'GET':
            # 前端 axios 拦截器只认 {status:'ok',data:...}（解包后才是数组）。
            return _reply({'status': 'ok', 'message': '', 'data': rows},
                          request.path)
        body = _json_body()
        if request.method == 'POST':
            body.setdefault('id', int(time.time() * 1000) % 100000000)
            body.setdefault('status', 'w')
            body.setdefault('repeatDraw', '0')
            body.setdefault('sort', len(rows))
            rows.append(body)
        elif request.method == 'PUT':
            rows = [body if str(r.get('id')) == str(body.get('id')) else r
                    for r in rows]
        else:
            ids = set()
            for k in ('id', 'idList'):
                v = body.get(k)
                if isinstance(v, list):
                    ids.update(str(x) for x in v)
                elif v is not None:
                    ids.add(str(v))
            rows = [r for r in rows if str(r.get('id')) not in ids]
        _write_json(_starter_draws_file(hudong), rows)
        return _reply({'status': 'ok', 'message': '操作成功', 'data': body},
                      request.path)

    def _starter_draws_item(identify=None, hudong=None):
        """单条轮次：编辑页 GET 加载（裸对象）/ PUT 保存 / DELETE 删除。"""
        hudong = _starter_hudong(hudong)
        rows = _starter_draws_rows(hudong)
        idx = None
        for i, r in enumerate(rows):
            if str(r.get('id')) == str(identify):
                idx = i
                break
        if idx is None:
            return _reply({'status': 'failure', 'message': '轮次不存在'},
                          request.path)
        if request.method == 'DELETE':
            rows.pop(idx)
            _write_json(_starter_draws_file(hudong), rows)
            return _reply({'status': 'ok', 'message': '操作成功'},
                          request.path)
        if request.method == 'PUT':
            body = _json_body()
            if not isinstance(body, dict):
                body = {}
            new = dict(rows[idx])
            new.update(body)
            new['id'] = rows[idx].get('id')
            rows[idx] = new
            _write_json(_starter_draws_file(hudong), rows)
            return _reply({'status': 'ok', 'message': '操作成功', 'data': new},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': rows[idx]},
                      request.path)

    def _starter_draws_sort(hudong=None):
        """POST /draws/sort：body 为按新顺序排列的整行数组。"""
        hudong = _starter_hudong(hudong)
        body = _json_body(allow_list=True)
        if isinstance(body, list) and body:
            rows = []
            for i, item in enumerate(body, 1):
                if isinstance(item, dict):
                    item = dict(item)
                    item['sort'] = i
                    rows.append(item)
            _write_json(_starter_draws_file(hudong), rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _starter_draws_status(hudong=None):
        """PUT /draws/status：{id, isPaused} 切换开启/暂停。"""
        hudong = _starter_hudong(hudong)
        body = _json_body()
        rows = _starter_draws_rows(hudong)
        for r in rows:
            if str(r.get('id')) == str(body.get('id')):
                r['isPaused'] = str(body.get('isPaused') or '0')
        _write_json(_starter_draws_file(hudong), rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _starter_draws_reset(hudong=None):
        """PUT /draws/reset：重置为未开始。"""
        hudong = _starter_hudong(hudong)
        rows = _starter_draws_rows(hudong)
        for r in rows:
            r['status'] = 'w'
            r['isPaused'] = '0'
        _write_json(_starter_draws_file(hudong), rows)
        return _reply({'status': 'ok', 'message': '操作成功'}, request.path)

    def _starter_draws_import(hudong=None):
        hudong = _starter_hudong(hudong)
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure', 'message': '文件内容为空'},
                          request.path)
        head = rows[0]
        i_name = _header_index(head, ('奖项名称', '名称'), 0)
        i_sub = _header_index(head, ('奖品名称',), 1)
        i_num = _header_index(head, ('奖品数量', '中奖人数'), 2)
        i_repeat = _header_index(head, ('重复中奖',), 3)
        existing = [] if _form_bool('cover') else _starter_draws_rows(hudong)
        base = int(time.time() * 1000) % 100000000
        created = 0
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        for ri, r in enumerate(rows[1:], 1):
            if not _nonempty(r):
                continue
            name = _cell_at(r, i_name)
            sub = _cell_at(r, i_sub)
            if not name and not sub:
                continue
            existing.append({
                'id': base + ri, 'activityId': ACTIVITY_ID,
                'name': name or sub, 'subName': sub,
                'num': _cell_int(_cell_at(r, i_num), 1),
                'image': _PRIZE_IMAGE, 'status': 'w',
                'repeatDraw': _repeat_val(_cell_at(r, i_repeat)),
                'sort': ri, 'signinWritingDrawAppointList': [],
                'createTime': now,
            })
            created += 1
        _write_json(_starter_draws_file(hudong), existing)
        return _reply({'status': 'ok',
                       'message': '导入成功 %d 个轮次' % created},
                      request.path)

    app.add_url_rule('/m/activity/starter/<hudong>/draws',
                     endpoint='extra_starter_draws',
                     view_func=_starter_draws_view,
                     methods=['GET', 'POST', 'PUT', 'DELETE'])
    app.add_url_rule('/m/activity/starter/<hudong>/draws/import',
                     endpoint='extra_starter_draws_import',
                     view_func=_starter_draws_import, methods=['POST'])
    app.add_url_rule('/m/activity/starter/<hudong>/draws/sort',
                     endpoint='extra_starter_draws_sort',
                     view_func=_starter_draws_sort, methods=['POST'])
    app.add_url_rule('/m/activity/starter/<hudong>/draws/status',
                     endpoint='extra_starter_draws_status',
                     view_func=_starter_draws_status, methods=['PUT'])
    app.add_url_rule('/m/activity/starter/<hudong>/draws/reset',
                     endpoint='extra_starter_draws_reset',
                     view_func=_starter_draws_reset, methods=['PUT'])
    app.add_url_rule('/m/activity/starter/<hudong>/draws/<identify>',
                     endpoint='extra_starter_draws_item',
                     view_func=_starter_draws_item,
                     methods=['GET', 'PUT', 'DELETE'])
    # routes.py 里 writing/draws 的具体 GET 桩优先于通配规则，就地换掉
    for _m in ('GET', 'POST'):
        _override_route('/m/activity/starter/writing/draws', _m,
                        _starter_draws_view)

    # listdraw 三个子集合 / ticketdraw 的轮次导入
    for _part, _cat in (('text', 'listdraw'), ('seat', 'seatdraw'),
                        ('photo', 'photodraw')):
        _ensure_post('%s/listdraw/%ss/import' % (_LOTTERY, _part),
                     _round_import(_cat),
                     'extra_round_import_%s' % _part)
    _ensure_post('%s/ticketdraws/import' % _LOTTERY,
                 _round_import('ticketdraw'), 'extra_round_import_ticketdraws')

    # 其余玩法页（弹幕/祝福/单身/三连/龙卷风/头像/灯/名字…）的「导入轮次」
    # 都走同一个 LotteryImport 组件，action = lottery/<hudongCode>s/import；
    # 之前只注册了 ticketdraws 与 listdraw 三个子集，其余点击「立即导入」
    # 会 404。这里按 _LOTTERY_SETS + 八类普适玩法的复数名全量补齐。
    _ROUND_IMPORT_KEYS = dict(_LOTTERY_SETS)
    _ROUND_IMPORT_KEYS.update({
        'rains': 'rain', 'dices': 'dice', 'scratchs': 'scratch',
        'voices': 'voice', 'hunters': 'hunter', 'scans': 'scan',
        'fireworks': 'firework', 'shakes': 'shake'})
    for _key, _cat in _ROUND_IMPORT_KEYS.items():
        _ensure_post('%s/%s/import' % (_LOTTERY, _key),
                     _round_import(_cat),
                     'extra_round_import_%s' % _key)

    def _ticket_import():
        """奖券编号导入：单列「奖券编号」→ 每行一张奖券。"""
        rows = _sheet_rows()
        if not rows:
            return _reply({'status': 'failure', 'message': '文件内容为空'},
                          request.path)
        cover = _form_bool('cover')
        old = [] if cover else _ticket_rows()
        base = int(time.time() * 1000) % 100000000
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        added = 0
        for n, r in enumerate(rows):
            if not _nonempty(r):
                continue
            num = _cell_at(r, 0)
            if not num:
                continue
            if n == 0 and ('编号' in num or '奖券' in num):
                continue  # 表头行
            old.append({'id': base + n, 'number': num,
                        'createTime': now})
            added += 1
        _write_json(_TICKETS_FILE, old)
        return _reply({'status': 'ok',
                       'message': '导入成功 %d 张奖券' % added},
                      request.path)

    _ensure_post('%s/ticketdraw/tickets/import' % _LOTTERY,
                 _ticket_import, 'extra_tickets_import')

    # _page_of（GridList 分页对象）原为 extra_routes 闭包内共用工具，
    # 拆分时随本块迁入；extra_routes 仍有 2 处请求期调用（组合玩法列表、
    # 自定义嘉宾列表），经 register() 返回值回导 —— 否则 NameError。
    return SimpleNamespace(page_of=_page_of)
