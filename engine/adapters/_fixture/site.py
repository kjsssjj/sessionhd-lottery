#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
站点配置 —— fixture 站：域名/端/CDN 全部替换（E2 第二站实验）。

实测确认（2026-11）：
  · admin  后台      www.fx.example        入口 assets/index-*.js
  · client 手机端H5  client.fx.example     入口 client/app/js/index.29872935.js
  · screen 大屏端    screen.fx.example     入口 screen/app/js/index.29919122.js

静态资源 CDN: https://static.fx.example/<app>/app/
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
        origin='https://www.fx.example',
        entry='/customer/index.html',
        cdn_prefix='https://static.fx.example/sxhd/website/app/',
        local_dir='output/fx-admin',
        api_prefix='/m/',
        needs_login=True,
    ),
    App(
        name='client', label='手机端 H5',
        origin='https://client.fx.example',
        entry='/',
        cdn_prefix='https://static.fx.example/client/app/',
        local_dir='output/fx-client',
        api_prefix='/',
        ws_path='/ws/client/communication',
    ),
    App(
        # 手机端 H5 主应用（嘉宾端）—— 由 h5/index.html?userid= 进入，
        # 走 /app/index.html#/pages/...；资源在 /sxhd/client/app/
        name='clientapp', label='手机端 H5 主应用',
        origin='https://client.fx.example',
        # ★ 必须用 CDN 上的构建产物作入口：client.fx.example/app/index.html
        #   不带会话回 3266B「操作结果」错误页（发现 0 资源，实测 0.3s 空跑）。
        entry='https://static.fx.example/sxhd/client/app/index.html',
        cdn_prefix='https://static.fx.example/sxhd/client/app/',
        local_dir='output/fx-clientapp',
        api_prefix='/',
    ),
    App(
        # 手机端的「webapps」子应用 —— 由 alone/redirect?uid=&path= 进入，
        # 走 /webapps/index.html#/<path>，资源在 /sxhd/client/webapps/
        name='webapps', label='手机端 游戏子应用',
        origin='https://client.fx.example',
        # 同上：origin 入口是会话壳，真入口在 CDN 构建产物。
        entry='https://static.fx.example/sxhd/client/webapps/index.html',
        cdn_prefix='https://static.fx.example/sxhd/client/webapps/',
        local_dir='output/fx-webapps',
        api_prefix='/',
    ),
    App(
        name='screen', label='大屏端',
        origin='https://screen.fx.example',
        entry='/',
        cdn_prefix='https://static.fx.example/screen/app/',
        local_dir='output/fx-screen',
        api_prefix='/',
        ws_path='/ws/screen/communication',
    ),
]

BY_NAME = {a.name: a for a in APPS}

# 采集时一并抓取的静态资源 CDN 根（非 app 包，如加载图/音频/字体）
EXTRA_CDN_ROOTS = [
    'https://static.fx.example/static/yjhdv2/',
    'https://static.fx.example/static/screen/',
    'https://static.fx.example/static/image/',
    'https://res.fx.example/yjhdv3/',
]

# ── 资源侧声明（core/collect.py 只认这张表，不认识思讯）────────────────

# 外部 CDN -> 本地子目录。**按前缀长度降序**，避免短前缀吃掉长前缀。
CDN_MAP = [
    ('https://res.fx.example/', 'cdn-res/'),
    ('https://static.fx.example/', 'cdn-static/'),
]

# 需要发 Referer 的 origin（原站按 referer 防盗链）
REFERER_PREFIXES = [
    'https://client.fx.example',
    'https://screen.fx.example',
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
ACTIVITY_ID = 7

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
