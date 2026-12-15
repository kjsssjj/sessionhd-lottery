#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
站点配置 —— 原站是三个独立应用，不是一个站。

实测确认（2026-11）：
  · admin  后台      www.sessionhd.com        入口 assets/index-*.js
  · client 手机端H5  client.sessionhd.com     入口 client/app/js/index.29872935.js
  · screen 大屏端    screen.sessionhd.com     入口 screen/app/js/index.29919122.js

静态资源 CDN: https://static.newstartjx.com/<app>/app/
"""
from dataclasses import dataclass, field
from typing import List


@dataclass
class App:
    name: str            # admin / client / screen
    label: str           # 中文名
    origin: str          # 站点根
    entry: str           # 入口 HTML 路径（相对 origin）
    cdn_prefix: str      # CDN 前缀（会被改写为本地）
    local_dir: str       # 本地落盘目录（相对项目根）
    api_prefix: str = ''  # 该端的接口前缀
    ws_path: str = ''     # 原生 WebSocket 路径（无则不建 WS）
    needs_login: bool = False


APPS: List[App] = [
    App(
        name='admin', label='后台管理',
        origin='https://www.sessionhd.com',
        entry='/customer/index.html',
        cdn_prefix='https://static.newstartjx.com/sxhd/website/app/',
        local_dir='output/admin',
        api_prefix='/m/',
        needs_login=True,
    ),
    App(
        name='client', label='手机端 H5',
        origin='https://client.sessionhd.com',
        entry='/',
        cdn_prefix='https://static.newstartjx.com/client/app/',
        local_dir='output/client',
        api_prefix='/',
        ws_path='/ws/client/communication',
    ),
    App(
        # 手机端 H5 主应用（嘉宾端）—— 由 h5/index.html?userid= 进入，
        # 走 /app/index.html#/pages/...；资源在 /sxhd/client/app/
        name='clientapp', label='手机端 H5 主应用',
        origin='https://client.sessionhd.com',
        # ★ 必须用 CDN 上的构建产物作入口：client.sessionhd.com/app/index.html
        #   不带会话回 3266B「操作结果」错误页（发现 0 资源，实测 0.3s 空跑）。
        entry='https://static.newstartjx.com/sxhd/client/app/index.html',
        cdn_prefix='https://static.newstartjx.com/sxhd/client/app/',
        local_dir='output/clientapp',
        api_prefix='/',
    ),
    App(
        # 手机端的「webapps」子应用 —— 由 alone/redirect?uid=&path= 进入，
        # 走 /webapps/index.html#/<path>，资源在 /sxhd/client/webapps/
        name='webapps', label='手机端 游戏子应用',
        origin='https://client.sessionhd.com',
        # 同上：origin 入口是会话壳，真入口在 CDN 构建产物。
        entry='https://static.newstartjx.com/sxhd/client/webapps/index.html',
        cdn_prefix='https://static.newstartjx.com/sxhd/client/webapps/',
        local_dir='output/webapps',
        api_prefix='/',
    ),
    App(
        name='screen', label='大屏端',
        origin='https://screen.sessionhd.com',
        entry='/',
        cdn_prefix='https://static.newstartjx.com/screen/app/',
        local_dir='output/screen',
        api_prefix='/',
        ws_path='/ws/screen/communication',
    ),
]

BY_NAME = {a.name: a for a in APPS}

# 采集时一并抓取的静态资源 CDN 根（非 app 包，如加载图/音频/字体）
EXTRA_CDN_ROOTS = [
    'https://static.newstartjx.com/static/yjhdv2/',
    'https://static.newstartjx.com/static/screen/',
    'https://static.newstartjx.com/static/image/',
    'https://res.sessionhd.newstartjx.com/yjhdv3/',
]

# ── 资源侧声明（core/collect.py 只认这张表，不认识思讯）────────────────

# 外部 CDN -> 本地子目录。**按前缀长度降序**，避免短前缀吃掉长前缀。
CDN_MAP = [
    ('https://res.sessionhd.newstartjx.com/', 'cdn-res/'),
    ('https://static.newstartjx.com/', 'cdn-static/'),
]

# 需要发 Referer 的 origin（原站按 referer 防盗链）
REFERER_PREFIXES = [
    'https://client.sessionhd.com',
    'https://screen.sessionhd.com',
]

# 原站自身 bug 的 JS 文本补丁：
#   原站 WS 地址用 location.hostname（不含端口），非 80/443 连不上 -> 换成 host
#   后台 SPA 壳的隐藏占位 <div id="name"> 与各页 <input id="name"> 撞 id，
#   getElementById('name') 命中隐藏 DIV -> select() 抛错 -> 「复制链接」为空
#   （实测 74 个复制按钮全中；HTML 侧对应改动见 HTML_PATCHES，两处必须同步）
JS_PATCHES = [
    ('t+=window.location.hostname', 't+=window.location.host'),
    ('window.location.hostname+this.url', 'window.location.host+this.url'),
    ('getElementById(`name`)', 'getElementById(`boot-name`)'),
]

# 原站自身 bug 的入口 HTML 补丁（落盘 index.html 前应用；重采集不丢）
HTML_PATCHES = [
    ('<div id="name" style="display: none"></div>',
     '<div id="boot-name" style="display: none"></div>'),
]

# 加载层兜底：原站进度到 100% 后那行淡出未生效，页面卡在 loading 层
LOADING_SHIM_HTML = """
<script data-loading-layer-shim="1">
(function () {
  var n = 0;
  var timer = setInterval(function () {
    n++;
    var pv = document.querySelector('.progress-val');
    var done = pv && parseFloat(pv.textContent) >= 100;
    if (done || n > 75) {          /* 75 * 200ms = 15s 硬兜底 */
      clearInterval(timer);
      var el = document.getElementById('loading-layer');
      if (!el) return;
      if (window.$ && window.$.fn && window.$.fn.fadeOut) {
        window.$(el).fadeOut(600);
      } else {
        el.style.transition = 'opacity .6s';
        el.style.opacity = '0';
        setTimeout(function () { el.style.display = 'none'; }, 700);
      }
    }
  }, 200);
})();
</script>
"""

# ── 重建侧声明（adapters/sessionhd/rebuild.py 从这里取，不再散落硬编码）──

# 复刻服务的活动 id（原站真实活动）
ACTIVITY_ID = 129015

# 线上这几类接口的响应是**加密的**（客户端 encryptText/decryptText）。
# 存成「原样字面量」，直接嵌进生成产物以保证字节保真。
ENCRYPT_PREFIXES_LITERAL = '("/m/", "/weixin/", "/auth/")'

# 生成产物里用来加解密的 import（站点特有）
CRYPTO_IMPORT = 'from sxhd import crypto as _crypto'

# 端点别名：某些接口的响应结构记录在另一个文件名下
ENDPOINT_ALIASES = {
    # /m/setup 现在有直接抓到的真值（data/decrypted/m__setup.json），不再借用别名
    '/auth/passed/setup': 'm__customer__activity__setup__current',
    '/m/materials': 'm__materials',
    '/m/activity/join/types': 'm__activity__join__types',
    '/m/hudong/categories': 'm__hudong__categories',
    '/m/hudong/patterns': 'm__hudong__patterns',
    '/m/path': 'm__path',
}

# 额外合并进某个端点 data 的字段
# 客户端有全局 axios 拦截器，命中 status==='ok' 就返回 t.data，
# 所以这里只需把补充字段并进 data 即可。
MERGE_INTO = {
    '/auth/passed/setup': [('share', 'm__activity__setup__share')],
}

# 返回活动配置的端点：返回前应用「互动项开关」（决定大屏渲染哪些组件）
# ★ 业务端点：这些路径**必须由业务逻辑处理**，不能让「原站镜像」的罐头遮蔽。
#   实测坑：处理器原先注册在**无前缀**路径（/guest/signin/do），而前端一律带
#   `/weixin` 前缀（$platform || 'weixin' -> baseURL += 'weixin/'），于是
#   请求全部落在镜像上 —— HTTP 200，但**什么都没落库**。
BIZ_PATHS = {
    '/m/keep',
    '/activity/quick/inputs',
    '/guest/signin/do',
    '/guest/signin/update',
    '/m/activity/signin/count',
}

# 业务端点要额外挂的前缀（前端实际用的那些）
BIZ_PREFIXES = ('/weixin',)


CONFIG_PATHS = {
    '/m/setup',
    '/auth/passed/setup',
    '/m/customer/activity/setup/current',
}

# WS router 的「头」补充名单。
# 引擎侧不再硬编码业务频道名；这里只做「JS 里发现不到 messageHandler 键」时的兜底。
WS_HINTS = (
    'copyright', 'barrage', 'superbarrage', 'message', 'guest', 'frame',
    'wish', 'reward', 'signin', 'award', 'question', 'sale', 'ballot',
    'auction', 'grab_packet', 'virtual', 'detail', 'roster', 'series',
    'zan', 'lottery', 'winning', 'rain', 'hudong',
)

# UA / ssl_ctx 是通用默认值，已下沉到 core.defaults（此处再导出保持旧引用可用）
from core.defaults import UA, ssl_ctx  # noqa: F401


# ============================================================ 离线素材台账（core.assets）
# 站点知识：素材在哪些 CDN、送达层改写到哪个端目录、素材库怎么命名、引用归属哪个后台。
ASSETS = {
    'ends': ('admin', 'screen', 'client', 'clientapp', 'webapps', 'customer'),
    'canonical_end': 'admin',            # 数据里的外站地址由 media.MEDIA_HOST_MAP 改写到 /admin/cdn-*
    'host_dirs': (
        ('res.sessionhd.newstartjx.com', 'cdn-res'),
        ('static.newstartjx.com', 'cdn-static'),
        ('sessionhd.oss-cn-shanghai.aliyuncs.com', 'cdn-oss'),
        ('newstartjx-test.oss-cn-shenzhen.aliyuncs.com', 'cdn-oss-sz-test'),
        ('newstartjx.oss-cn-shenzhen.aliyuncs.com', 'cdn-oss-sz'),
    ),
    'text_hints': ('newstartjx', 'aliyuncs', '/m/material/asset/'),
    'sources': {
        'json_globs': ('data/decrypted/*.json', 'data/*.json', 'data/dicts/*.json'),
        'skip_re': r'(cookies|login|captcha|manifest|_endpoints|\.log$)',
        'sqlite': ('data/state.db',),
        'sqlite_skip_tables': ('material_library',),
    },
    'library': {                          # 与 server/material_library.py 的缓存命名一致
        'file': 'data/decrypted/m__material__libraries.json',
        'list_path': ('data', 'dataList'),
        'cache_dir': 'data/material_cache',
        'local_url_re': r'/m/material/asset/(\d+)(\?kind=preview)?',
        'local_url': '/m/material/asset/%d',
        'ext_by_type': {'video': '.mp4', 'audio': '.mp3'},
    },
    'runtime': {                          # core.runtime_sweep：离线打开这些页面，记下真实请求
        'base': 'http://127.0.0.1:18437',
        'route_globs': ('output/screen/**/index.html',),
    },
}

_GAMES = None


def _games():
    """hudongCode -> (分类名, 玩法名)，来自原站 m__hudong__categories.json（项目根由 core 传入）。"""
    global _GAMES
    if _GAMES is None:
        import json as _j
        import os as _o
        _GAMES = {}
        root = _o.environ.get('ASSETS_PROJECT_ROOT', '.')
        try:
            d = _j.load(open(_o.path.join(root, 'data/decrypted/m__hudong__categories.json'), encoding='utf-8'))
            for c in d.get('data', d):
                for h in c.get('hudongList') or []:
                    _GAMES[h['code']] = (c.get('name'), h.get('name'))
        except Exception:
            pass
    return _GAMES


def asset_file_context(name):
    """文件名 -> 初始上下文（哪个玩法的素材文件）。"""
    import os as _o
    import re as _r
    m = _r.match(r'(?:m__materials|alone__\w+?)__([a-z0-9_]+?)(?:__materials)?\.json$', name)
    if m:
        return {'game': m.group(1)}
    if 'avatar__frame' in name:
        return {'game': 'frame'}
    if 'avatar__cartoon' in name:
        return {'game': 'cartoon'}
    return {'game': '(%s)' % _o.path.splitext(name)[0]}


def asset_context(obj, c):
    """遍历 JSON 时：玩法 / 样式 / 样式素材 上下文。"""
    if obj.get('hudongCode'):
        c['game'] = obj['hudongCode']
    if 'hudongPatternMaterialList' in obj or ('code' in obj and (
            'preview' in obj or 'image' in obj or 'icon' in obj or 'screenBgImage' in obj)):
        c.update(style_id=obj.get('id'), style_code=obj.get('code') or obj.get('patternCode'),
                 style_name=obj.get('name'), material_id=None, material_type=None)
    if 'src' in obj and 'type' in obj and 'hudongPatternMaterialList' not in obj:
        c.update(material_id=obj.get('id'), material_type=obj.get('type'))
        if obj.get('patternCode'):
            c['style_code'] = obj['patternCode']
    return c


# 活动设置（m__setup / auth__passed__setup）里各列表实际属于哪个玩法后台
ASSET_SETUP_KEY_GAME = {
    'wallSkinList': 'wall', 'paPatternList': 'pa', 'rewardGiftList': 'reward',
    'contractAnivideoList': 'contract', 'superBarrageBubbleList': 'super_barrage',
    'signinCardList': 'signin', 'signin': 'signin', 'zanConfig': 'zan', 'cartoon': 'cartoon',
    'frame': 'frame', 'myprize': 'myprize', 'live': 'live', 'avatarShapeList': 'frame',
    'messageBubbleList': 'wall', 'expressionCategoryList': 'wall', 'expressionList': 'wall',
    'chatSetting': 'wall', 'messageSetting': 'wall',
}
# 不带 hudongCode 的配置文件 -> 所属后台（文件名关键字）
ASSET_FILE_OWNER = (
    ('koiStore', ('玩法', 'koi')), ('sale_goods', ('玩法', 'sale')), ('sale_orders', ('玩法', 'sale')),
    ('chat_configs', ('玩法', 'wall')), ('signin_setting', ('玩法', 'signin')),
    ('starter_writing', ('玩法', 'writing')), ('game__points', ('玩法', 'points')),
    ('pointsGame', ('玩法', 'points')), ('present_prize', ('玩法', 'present')),
    ('activities', ('舞台', 'setup')), ('activity__join__types', ('舞台', 'setup')),
    ('site_setting', ('站点', 'site')), ('admin_settings', ('站点', 'site')), ('kefu', ('站点', 'site')),
    ('promotion', ('站点', 'promotion')),
)


def asset_owner(r):
    """一处引用 -> (domain, owner, owner_name)：游戏是游戏、舞台是舞台、素材库是素材库。"""
    import os as _o
    import re as _r
    g = _games()
    src, jp, game = r.get('source') or '', r.get('json_path') or '', r.get('game') or ''
    name = _o.path.basename(src)
    if r.get('runtime_page'):
        return '运行时', r['runtime_page'], '前端运行时请求（数据里看不到）'
    if game in g:
        return '玩法', game, '%s/%s' % g[game]
    if 'skins' in name or '.activitySkinList[' in jp:
        return '舞台', 'skin:%s' % (r.get('style_code') or '?'), '活动皮肤「%s」' % (r.get('style_name') or '')
    if 'setup' in name:
        for key, code in ASSET_SETUP_KEY_GAME.items():
            if _r.search(r'\.%s(\[|\.|$|<)' % _r.escape(key), jp):
                return '玩法', code, '%s/%s' % g.get(code, ('', code))
        return '舞台', 'setup', '活动设置（大屏/手机端整体背景、音乐、主题）'
    if name.startswith('designer') or 'designer_tree' in jp:
        m = _r.match(r'\$\.(\w+)', jp)
        return '设计器', 'designer:%s' % (m.group(1) if m else 'tree'), '设计器素材'
    if 'categories' in name:
        code = r.get('style_code')
        if code in g:
            return '玩法', code, '%s/%s' % g[code]
        return '玩法', '(入口图标)', '互动入口图标'
    for key, (dom, own) in ASSET_FILE_OWNER:
        if key in name:
            if dom == '玩法':
                return dom, own, '%s/%s' % g.get(own, ('', own))
            return dom, own, {'setup': '活动设置（大屏/手机端整体背景、音乐、主题）', 'site': '站点与账户设置',
                              'promotion': '推广页'}.get(own, own)
    if src == 'data/state.db':
        t = jp.split('.', 1)[0]
        return '运行数据', t, {'winning_prize': '奖品图', 'winning_record': '中奖记录', 'guest': '嘉宾头像',
                              'winning_round': '轮次配置', 'designer_tree': '签到树'}.get(t, t)
    return '其他', _o.path.splitext(name)[0], src


def asset_runtime_pages(root):
    """运行时巡检要打开的页面：各端构建产物里的真路由表（path:'/xxx'）。"""
    import glob as _g
    import os as _o
    import re as _r
    pat = _r.compile(r'path:\s*[`\'"](/[a-zA-Z0-9_/\-]{1,60})[`\'"]')
    pages = []
    for end in ('screen', 'client', 'clientapp', 'webapps'):
        routes = set()
        for f in _g.glob(_o.path.join(root, 'output', end, 'js', '**', '*.js'), recursive=True):
            try:
                routes.update(pat.findall(open(f, encoding='utf-8', errors='replace').read()))
            except OSError:
                pass
        for r in sorted(routes - {'/pages', '/pages/'}):
            pages.append(('%s%s' % (end, r), '/%s/index.html#%s' % (end, r)))
    return pages
