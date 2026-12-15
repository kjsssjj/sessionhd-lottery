"""泛化 Mock —— 把 101 个缺失端点塌缩成 6 个模式（唯一实现）。

能力 / 判据 / 反例
------------------
能力：单个泛化路由胜过逐条硬编码，新玩法上线不用再补：
      ① /weixin/<cat>/<code>/(materials|items) 与 /weixin/<cat>/(materials|
      items)：玩法素材清单。页面把它当图案表用（reloadMaterials 取
      hudongPatternMap[code].styles，缺 pattern 报 reading 'styles' 崩）；
      有存档回真图案，否则合成最小信封（含 <code>_default / <cat>_default /
      轮次 patternCode 与 _PATTERN_ALIASES 的写死 code）；
      ② /alone/<path> 与 /webapps/<path> 兜底；③ /weixin/<cat>/<code>/record
      与 /get；④ /weixin/lottery/<code>/list；⑤ 空数组/富文本页视图；
      ⑥ 若干零散端点（auth/location、token、nettesting、cartoon、contract、
      user/account|records|withdraw、verifier/record、grab_packet/luck、
      match/detail）。
判据：GET /weixin/client_bg/xxx/materials 回含 default code 的图案信封
      （styles 可取）；GET /weixin/lottery/<code>/list 回数组；
      GET /weixin/other/match/detail 回 {data:{}}。
反例：端点 404 —— client/clientapp 实测 30+ 页在 reloadMaterials 崩
      （缺 .styles）；或缺 patternCode 别名（wish_light/myprize_card/
      picture_ppt）—— 页面 `<code>/get` 取不到素材 P0。

来源：从 extra_routes.register() 的闭包迁出（2026-12-06，E4 能力沉淀）。
原块 L1031..1411（381 行）。块内函数块外零引用，无回导；注册仍在
原位置调用（含块内 4 处 _override_route 动态注册）。
"""
import json
import os
import time
from types import SimpleNamespace

import lottery_state as _ls
from flask import request


def register(app, ctx):
    """挂载泛化 Mock（ctx 字段见模块 docstring）。"""
    _reply = ctx.reply
    _override_route = ctx.override_route
    _client_identify = ctx.client_identify
    LOCAL_WS_TOKEN = ctx.local_ws_token

    # ==================================================================
    # 以下为「泛化 Mock」：实测把 101 个缺失端点塌缩成 6 个模式。
    # 单个泛化路由胜过逐条硬编码 —— 新玩法上线也不用再补。
    # ==================================================================

    # 空分页信封：线上 GET /m/materials 的真实形状（data/decrypted/m__materials.json）
    def _empty_page(size=11):
        return {'pageable': True, 'no': 1, 'size': size,
                'totalPages': 0, 'totalElements': 0}

    # ① /weixin/<类别>/<code>/materials 与 /items（73+1 个）
    #    玩法素材清单。**页面把它当图案表用**：
    #    reloadMaterials(code) 里直接取 hudongPatternMap[code].styles，
    #    缺 pattern 就 `reading 'styles'` 崩（client/clientapp 实测 30+ 页）。
    #    所以：有存档就回真图案（rain/annual/area），否则合成最小信封，
    #    至少包含 `<code>_default` / `<cat>_default` / 当前轮次 patternCode。
    _MATERIAL_TYPES = ('client_bg', 'client_logo', 'client_result',
                       'client_poster', 'screen_bg', 'screen_logo',
                       'screen_result', 'screen_poster')

    # 页面 `<code>/get` 里写死的默认 patternCode（存档实读）：
    #   other/wish/get -> wish_light；starter/myprize -> myprize_card
    # 素材表必须同时含这些 code，否则 reloadMaterials(pc) 取不到 → `i.styles` P0。
    _PATTERN_ALIASES = {
        'wish': ('wish_light',),
        'myprize': ('myprize_card',),
        'picture': ('picture_ppt',),
    }

    def _fallback_patterns(code, cat):
        codes = ['%s_default' % code]
        if cat and ('%s_default' % cat) not in codes:
            codes.append('%s_default' % cat)
        for alias in _PATTERN_ALIASES.get(code, ()):
            if alias not in codes:
                codes.append(alias)
        if not code:
            # 空 code（段合并后的 `/weixin/<cat>/materials`）：不知道页面要哪个
            # 默认图案，把全部别名都放进去，reloadMaterials 才能命中任意一个
            for _vals in _PATTERN_ALIASES.values():
                for _a in _vals:
                    if _a not in codes:
                        codes.append(_a)
        try:
            rd = _ls.current_round(code)
            pc = (rd or {}).get('patternCode')
            if pc and pc not in codes:
                codes.append(pc)
        except Exception:
            pass
        pats = []
        for i, pc in enumerate(codes, 1):
            pats.append({
                'id': i, 'code': pc, 'name': '默认图案',
                'screenStyle': '', 'clientStyle': '',
                'hudongPatternMaterialList': [
                    {'type': t, 'src': '', 'config': '{}'}
                    for t in _MATERIAL_TYPES],
            })
        return {'initDefaultPatternCode': True,
                'defaultPatternCode': codes[0],
                'hudongPatternList': pats,
                'customPatternList': [], 'customTurnsPatternList': []}

    @app.route('/weixin/<cat>/<code>/materials', methods=['GET'])
    @app.route('/weixin/<cat>/<code>/items', methods=['GET'])
    def extra_weixin_materials(cat, code):
        data = _load_pattern_materials(code)
        if not (isinstance(data, dict)
                and isinstance(data.get('hudongPatternList'), list)
                and data['hudongPatternList']):
            data = _fallback_patterns(code, cat)
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      request.path)

    # 空 code 的素材请求：页面 `categoryCode+"/"+hudongCode+"/materials"`，
    # 深链无查询参数时 hudongCode 为空 → `/weixin/lottery//materials`；
    # Werkzeug merge_slashes 会 308 到三段 `/weixin/<cat>/materials`，
    # 没有三段规则就落进 serve_shim 的 soft-404 `data:{}` → hudongPatternMap
    # 为空 → reloadMaterials `i.styles` 崩（clientapp luckydraw-record/picture 实测 P0）。
    @app.route('/weixin/<cat>/materials', methods=['GET'])
    @app.route('/weixin/<cat>/items', methods=['GET'])
    def extra_weixin_materials_empty(cat):
        return _reply({'status': 'ok', 'message': '',
                       'data': _fallback_patterns('', cat)}, request.path)

    # ①c ★ /m/materials?hudongCode=<code> —— **玩法图案素材**，大屏渲染游戏的命脉。
    #
    #  这条是本地红包雨「中间全黑」的**最后一环**，链路：
    #    大屏 currentTurn() -> sendDisplayMessage -> frame.rain.display
    #    -> toggleDisplay -> get(t) -> initPatternMaterial('rain_zhongq')
    #    -> $setup.hudongPattern('rain_zhongq') 取不到（setup 只带 hudong 条目，不带图案）
    #    -> 回落 GET /m/materials?hudongCode=rain   ← 必须回真素材，否则无图无声
    #
    #  线上实测（大屏会话内 fetch，带 cid/uid）：38KB 密文 / 解密后 27550B，
    #  data.hudongPatternList = 6 个 rain 图案（rain_zhongq 等），
    #  每个含 screenStyle/clientStyle + hudongPatternMaterialList(10 项)。
    #  已存档 data/decrypted/m__materials__rain.json。
    _MAT_CACHE = {}

    def _load_pattern_materials(code):
        """按 hudongCode 取已存档的图案素材（无则 None）。"""
        if code in _MAT_CACHE:
            return _MAT_CACHE[code]
        import json as _json
        import os as _os
        f = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                          'data', 'decrypted', 'm__materials__%s.json' % code)
        val = None
        if _os.path.exists(f):
            try:
                with open(f, encoding='utf-8') as _f:
                    val = _json.load(_f).get('data')
            except Exception:
                val = None
        _MAT_CACHE[code] = val
        return val

    def extra_m_materials():
        """玩法图案素材。有存档就回真数据（大屏能出画面），否则回空分页。"""
        code = (request.args.get('hudongCode') or '').strip()
        data = _load_pattern_materials(code)
        if data is None:
            data = _load_catalog_materials(code)
        if data is None:
            data = _empty_page()
        # 游戏素材库（/game-assets/<game>）的背景/音乐上传 → 原站素材覆盖层
        try:
            import game_assets
            data = game_assets.with_material_overrides(code, data)
        except Exception:
            pass
        return _reply({'status': 'ok', 'message': '操作成功', 'data': data},
                      request.path)

    # ①d ★ 图案总表兜底（2026-12-05，three 页实测）：无 `m__materials__<code>`
    #     存档时回空分页 → 大屏 materials.screen_result.src='' → 原站图片加载器
    #     `8fb7.u` 无 onerror，Promise 永不 resolve → `init()` 不执行 →
    #     结束时 `a.stop` 抛 TypeError。总表 `m__hudong__patterns.json` 已覆盖
    #     88 个 hudongCode（含全部 15 个 lottery cat），行形状与
    #     hudongPatternList 一致，按 hudongCode 过滤即得真素材。
    #     只接在 /m/materials（大屏）；/weixin 的合成信封不动，避免回归。
    _CAT_MAT_CACHE = {}

    def _load_catalog_materials(code):
        """图案总表按**请求 code** 过滤（精确 → 最长前缀别名）。

        ★ 请求参数是**图案 code**，不是 hudongCode：大屏 `get()` 里
          `e = hudongCode + defaultPatternCodeSuffix`（index.js 实读；
          108 个组件 suffix='_default'，writing 为 '_bubble'），
          ajax 回落 `m/materials?hudongCode=<图案 code>`。
          旧实现按 hudongCode 精确过滤 → 一律空分页 → style/materials
          全空：hecombine `#hudong-style` 读不到 `.height`、shoot 音频
          config 为空 `fetch(undefined)`、photodraw 图案 `src=undefined`
          （route_render 7 条失败里 4 条即此）。
        做法：精确命中优先；否则取**最长前缀**所属 hudongCode 的行，
        再把首行克隆成请求 code 的别名行（样式/素材均来自真实行）。
        """
        if not code:
            return None
        if code in _CAT_MAT_CACHE:
            return _CAT_MAT_CACHE[code]
        import json as _json
        import os as _os
        f = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                          'data', 'decrypted', 'm__hudong__patterns.json')
        val = None
        if _os.path.exists(f):
            try:
                with open(f, encoding='utf-8') as _f:
                    all_rows = _json.load(_f).get('data') or []
                rows = [r for r in all_rows if r.get('hudongCode') == code]
                base = code
                if not rows:
                    base = ''
                    for r in all_rows:
                        hc = r.get('hudongCode') or ''
                        if hc and code.startswith(hc) and len(hc) > len(base):
                            base = hc
                    if base:
                        rows = [r for r in all_rows
                                if r.get('hudongCode') == base]
                if rows:
                    # ★ 页面查的是 `hudongCode + '_default'`（round.patternCode），
                    #   而请求参数是 hudongCode —— 两者差一个后缀，必须留别名行。
                    #   实测：`?hudongCode=shoot` 回 shoot_rabbit/virus/wedding
                    #   三行时，`$setup.hudongPattern('shoot_default')` 恒空
                    #   → reloadMaterials(undefined) 把 materials 全清空
                    #   → mounted 里 `config.boom` 空 → fetch(undefined) 404。
                    have = {r.get('code') for r in rows}
                    need = [c for c in (code, base + '_default')
                            if c and c != base and c not in have]
                    for c in need:
                        alias = _json.loads(_json.dumps(
                            rows[0], ensure_ascii=False))
                        alias['code'] = c
                        rows = [alias] + rows
                    val = {'hudongPatternList': rows}
            except Exception:
                val = None
        _CAT_MAT_CACHE[code] = val
        return val

    # routes.py 的同路径 GET 桩先注册会遮蔽本实现 → 按方法 override。
    _override_route('/m/materials', 'GET', extra_m_materials)

    # ② /alone/<...>/materials —— webapps 端的同类接口（8 个）
    @app.route('/alone/<path:rest>/materials', methods=['GET'])
    def extra_alone_materials(rest):
        return _reply({'status': 'ok', 'message': '', 'data': _empty_page()},
                      request.path)

    # ②b ★ webapps 端剩余 404 的两类（实测抓出来的）
    #   /alone/brand/tapho/get   —— 品牌页接口，缺 Mock
    #   /webapps/undefined       —— 应用自己拼出来的 URL（某个占位变量没值）。
    #                              注意：这不是「我少配了什么」，而是**应用本身的兜底行为**，
    #                              线上同样会打这个地址；回 200 让它安静即可。
    @app.route('/alone/<path:rest>', methods=['GET', 'POST'])
    def extra_alone_any(rest):
        """webapps 端 /alone/* 泛化兜底（比逐条硬编码稳）。"""
        return _reply({'status': 'ok', 'message': '', 'data': {}}, request.path)

    @app.route('/webapps/<path:rest>', methods=['GET', 'POST'])
    def extra_webapps_any(rest):
        return _reply({'status': 'ok', 'message': '', 'data': {}}, request.path)

    # ③ /weixin/<类别>/<code>/record 与 /get（轮次记录 / 取题）
    #    lottery 族（幸运抽奖）接 lottery_state 真值：
    #      /get    -> 当前轮次快照（round_view 带 remainder）
    #      /record -> 当前身份的中奖记录（原先一律空分页 -> 中奖后刷新即消失）
    #    其余类别保持空分页（没有对应业务态）。
    @app.route('/weixin/<cat>/<code>/record', methods=['GET'])
    @app.route('/weixin/<cat>/<code>/get', methods=['GET'])
    def extra_weixin_record(cat, code):
        if cat == 'lottery' and _ls.is_lottery(code):
            if request.path.endswith('/get'):
                rd = _ls.current_round(code)
                return _reply({'status': 'ok', 'message': '',
                               'data': _ls.round_view(rd) if rd else {}},
                              request.path)
            ident, _ = _client_identify()
            return _reply({'status': 'ok', 'message': '',
                           'data': _ls.records_for_identity(code, ident)},
                          request.path)
        return _reply({'status': 'ok', 'message': '', 'data': _empty_page()},
                      request.path)

    # ③b /weixin/lottery/<code>/list —— 玩法「列表」接口（原先漏采，本地 404）
    #    实测线上：HTTP 200 + 信封 status '202' + data null，
    #    且**已配置玩法（listdraw）与未配置玩法（tiger/name）返回一致**
    #    —— 这是「该玩法当前无列表 / 未开启」的业务态，须原样复刻。
    #    已收录存档的玩法（listdraw/photodraw）另有静态路由，**静态优先于此**。
    @app.route('/weixin/lottery/<code>/list', methods=['GET'])
    def extra_weixin_lottery_list(code):
        # 客户端 `t.listdrawList=a; t.reloadClientBannerList(a)` 直接 a.forEach；
        # 非 ok 信封会被拦截器原样放行成对象 → `e.forEach is not a function`
        # （seatdraw 实测 P0）。统一回空数组，页面走空态。
        return _reply({'status': 'ok', 'message': '', 'data': []}, request.path)

    # ③c 静态列表桩的形状修正 —— routes.py 的密文样张多半是「保存成功」
    #    响应（对象），而页面把它们当**裸数组**：listdraw/photodraw 的
    #    reloadClientBannerList、match/sale/target 的卡片列表全都会
    #    `e.forEach is not a function`（实测 P0）。
    def _empty_array_view():
        return _reply({'status': 'ok', 'message': '', 'data': []},
                      request.path)

    for _p in ('/weixin/lottery/listdraw/list',
               '/weixin/lottery/photodraw/list',
               '/weixin/other/auction/list',
               '/weixin/other/escape/list',
               '/weixin/other/match/list',
               '/weixin/other/sale/list',
               '/weixin/score/target/list',
               # 积分排行页 dataLoaded 直接 JSON 深拷后 .splice —— 必须是数组
               '/weixin/game/pointsGameDetail/personalRankings',
               '/weixin/game/pointsGameDetail/teamRankings'):
        _override_route(_p, 'GET', _empty_array_view)

    # ③d richtext 两接口的线上 data 是**分页对象**，不是裸数组。
    #    clientapp chunk-d7b17945 实证：
    #      `P.get('other/richtext/list',{params:z}).then(e=>{let t=e.dataList||[];
    #       ... B.value=e.totalPages,V.value=e.totalElements,G.value=z.no<B.value})`
    #      `P.get('other/richtext/list/me',...).then(e=>{let t=e.dataList||[];...
    #       B.value=e.totalPages,U.value=z.no<B.value})`
    #    裸数组会让 totalPages/totalElements 读成 undefined（「加载更多」判定恒 false）。
    #    线上样本（clientapp__api_probe）：{pageable,no,size,totalPages,totalElements,
    #    dataList}；list/me 另回显 property/direction —— 按请求参数回显即可。
    def _richtext_page_view():
        def _arg_int(name, default):
            try:
                return int(request.args[name])
            except (KeyError, TypeError, ValueError):
                return default
        # 线上样本（data/decrypted/weixin__other__richtext__list*.json）：
        #   1 条帖子，分页对象 {pageable,no,size,totalPages,totalElements,dataList}。
        # 本地空分页会让「结构对比」死在 data 层（DATA_STATE）：只缺列表元素
        # 内部路径。用快照作数据源（与 materials 同哲学），数据态也对齐。
        _which = 'me' if request.path.endswith('/list/me') else 'all'
        if _which not in _rt_cache:
            _fp = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), '..', 'data',
                'decrypted',
                'weixin__other__richtext__list%s.json'
                % ('__me' if _which == 'me' else ''))
            try:
                with open(_fp, encoding='utf-8') as _f:
                    _rec = json.load(_f).get('data') or {}
            except Exception:
                _rec = {'dataList': []}
            _rt_cache[_which] = _rec
        _rec = _rt_cache[_which]
        _all = _rec.get('dataList') or []
        _no = max(1, _arg_int('no', 1))
        _size = max(1, _arg_int('size', 10))
        view = {'pageable': True, 'no': _no, 'size': _size,
                'totalPages': (len(_all) + _size - 1) // _size,
                'totalElements': len(_all)}
        for _k in ('property', 'direction'):
            if request.args.get(_k):
                view[_k] = request.args[_k]
        if _which == 'me':
            # 线上样本（api_probe）：list/me 回显排序字段，默认 createTime/desc
            view.setdefault('property', 'createTime')
            view.setdefault('direction', 'desc')
        view['dataList'] = _all[(_no - 1) * _size:_no * _size]
        return _reply({'status': 'ok', 'message': '', 'data': view},
                      request.path)

    _rt_cache = {}
    for _p in ('/weixin/other/richtext/list',
               '/weixin/other/richtext/list/me'):
        _override_route(_p, 'GET', _richtext_page_view)

    # ⑤ /auth/passed/location/config —— 未配定位签到时必须回 **null**（falsy）。
    #    client index.js `location()`：
    #      `$http.get('auth/passed/location/config').then(t => t ? (微信 JSSDK
    #       wx.getLocation…取位置) : e())`
    #    `{}` 在 JS 里是 truthy -> 永远走 JSSDK 分支；桌面浏览器里
    #    wx.getLocation 永不回调 -> 签到页永远停在「正在获取位置...」（实测）。
    #    抓包响应本身无 data（该活动没开定位）-> 正确值就是 null。
    @app.route('/auth/passed/location/config', methods=['GET'],
               endpoint='extra_auth_location_config')
    def extra_auth_location_config():
        return _reply({'status': 'ok', 'message': '', 'data': None},
                      request.path)

    _override_route('/auth/passed/location/config', 'GET',
                    extra_auth_location_config)

    # ④ /alone/setup —— webapps 端启动配置（18 次命中，最高频的单个端点）。
    #    与 client 的 /auth/passed/setup 同构，复用已抓到的真实响应。
    @app.get('/alone/setup')
    def extra_alone_setup():
        try:
            with open(os.path.join(os.path.dirname(__file__), '..',
                                   'data', 'decrypted',
                                   'auth__passed__setup.json'), encoding='utf-8') as f:
                real = json.load(f)
        except Exception:
            real = {'status': 'ok', 'message': '', 'data': {}}
        # 2026-12-06 实测：线上成功响应是 `"«cipher»"`（text/plain）
        return _reply(real, request.path)

    @app.get('/alone/token')
    def extra_alone_token():
        return _reply({'status': 'ok', 'message': '', 'data': LOCAL_WS_TOKEN},
                      request.path)

    @app.get('/alone/nettesting')
    def extra_alone_nettesting():
        return _reply({'status': 'ok', 'message': '', 'data': {'ok': True}},
                      request.path)

    @app.route('/alone/avatar/cartoon/list', methods=['GET'])
    def extra_alone_cartoon_list():
        # 线上实测：裸 token + application/json（与 /verifier/* 同族）
        return _reply({'status': 'ok', 'message': '', 'data': []},
                      request.path)

    @app.route('/alone/other/contract/get', methods=['GET'])
    @app.route('/alone/other/contract/element', methods=['GET'])
    def extra_alone_contract():
        return _reply({'status': 'ok', 'message': '', 'data': {}},
                      request.path)

    # ⑤ 用户钱包 / 收益 / 提现
    @app.get('/weixin/user/account')
    def extra_user_account():
        return _reply({'status': 'ok', 'message': '', 'data': {
            'balance': 0.0, 'withdrawBalance': 0.0, 'income': 0.0}},
            '/weixin/user/account')

    @app.get('/weixin/user/income/record')
    @app.get('/weixin/user/withdraw/record')
    def extra_user_records():
        return _reply({'status': 'ok', 'message': '', 'data': _empty_page()},
                      request.path)

    # ★ 提现申请（嘉宾端「我的钱包 → 立即提现」点击直接发这条）：
    #   前端代码是 `$http.post("user/withdraw/do", account).then(()=>{
    #   $toast.ok("提现成功…") })` —— 只认 promise resolve，不读信封；
    #   之前 404 会让点击流程静默失败并抛 pageerror。复刻端余额恒为 0，
    #   不做金额校验，只回成功信封。
    @app.post('/weixin/user/withdraw/do')
    def extra_user_withdraw_do():
        return _reply({'status': 'ok', 'message': '', 'data': None},
                      '/weixin/user/withdraw/do')

    # ⑥ 核销记录 / 聊天抢包 / 对局详情
    @app.get('/verifier/record/list')
    def extra_verifier_record_list():
        return _reply({'status': 'ok', 'message': '', 'data': _empty_page()},
                      '/verifier/record/list')

    @app.get('/weixin/chat/grab_packet/luck')
    def extra_grab_packet_luck():
        return _reply({'status': 'ok', 'message': '', 'data': {'luck': False}},
                      '/weixin/chat/grab_packet/luck')

    @app.get('/weixin/other/match/detail')
    def extra_match_detail():
        return _reply({'status': 'ok', 'message': '', 'data': {}},
                      '/weixin/other/match/detail')

    # ⑦ 页面内错误上报 —— 大屏 index.js `reportError` 直接
    #    `fetch($ctx+'m/report', {method:'POST', body: JSON.stringify({error})})`
    #    body.error 是拼好的长文本（项目/活动/地址/UA/时间/异常描述/详细信息）。
    #    线上该端点是 200；本地原先 404，导致**被页面捕获的 JS 错误**也被
    #    route_render 记成「请求失败」（hecombine/puzzle 的 404 /m/report 即此）。
    #    落盘 data/real/report_errors.log —— 让页面内错误也成可审计证据。
    @app.post('/m/report')
    def extra_m_report():
        try:
            body = request.get_json(silent=True)
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except Exception:
                    body = {'error': body}
            if not isinstance(body, dict):
                body = {}
            err = body.get('error')
            if err is None:
                err = request.get_data(as_text=True)[:4000]
            log_p = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                'data', 'real', 'report_errors.log')
            os.makedirs(os.path.dirname(log_p), exist_ok=True)
            with open(log_p, 'a', encoding='utf-8') as _f:
                _f.write('[%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                         str(err).replace('\n', ' | ')))
        except Exception as e:
            print('  [m/report] write failed: %s' % e, flush=True)
        return _reply({'status': 'ok', 'message': '', 'data': None},
                      request.path)

    return SimpleNamespace()
