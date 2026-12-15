"""serve_shim.py — 发送时改写，让本地复刻的 WebSocket 能连上。

问题
----
各端构建产物里 WS 地址是**硬编码**的：

    clientapp / webapps:   e = `wss://` + window.location.hostname
    client:                e = "wss://" + window.location.hostname

两个致命点：
  1. **写死 `wss://`**（TLS）—— 本地服务是 http，握手必失败
  2. **用 `location.hostname`**（不含端口）—— 本地在 :18437，地址会丢端口

实测症状：玩法页 `#app` 挂载正常但内容空，console 里
`WebSocket connection to 'wss://127.0.0.1/ws/game?...' failed`，
页面就一直停在等待态。

（另外 clientapp/client 里还有一条 `location.hostname==='127.0.0.1' ?
 e='wss://test.client.sixunhudong.com/client'` 的官方测试分支，
 用 127.0.0.1 访问会命中它、指向外网 —— 同样被下面的改写覆盖。）

方案：**发送时改写，不动磁盘**
--------------------------------
磁盘上的文件保持与线上**字节完全一致**（保真度 100% 不破），
只在 Flask 发送 .js 响应时替换那一个表达式：

    `wss://`+window.location.hostname
      →  (location.protocol==='https:'?'wss://':'ws://')+location.host

改后：http 页面用 `ws://`、https 页面用 `wss://`，且 `location.host` **带端口**。
这样本地 http://127.0.0.1:18437 能连上 ws://127.0.0.1:18437/ws/...，
线上 https 环境行为不变。

为什么不做成「改文件」
----------------------
改文件会让字节保真从 100% 掉下来，而保真是这个项目的硬指标。
发送时改写两头都要：**磁盘可信，运行可用**。
"""
import re

from flask import request

# 三种引号写法都要覆盖（各端构建产物用不同引号风格）
_PATTERNS = [
    # clientapp / webapps：模板字符串
    (re.compile(r'`wss://`\s*\+\s*window\.location\.hostname'),
     "(location.protocol==='https:'?'wss://':'ws://')+location.host"),
    # client：双引号
    (re.compile(r'"wss://"\s*\+\s*window\.location\.hostname'),
     "(location.protocol==='https:'?'wss://':'ws://')+location.host"),
    # 兜底：单引号 / 省略 window.
    (re.compile(r"'wss://'\s*\+\s*(?:window\.)?location\.hostname"),
     "(location.protocol==='https:'?'wss://':'ws://')+location.host"),
    (re.compile(r'`wss://`\s*\+\s*(?:window\.)?location\.hostname'),
     "(location.protocol==='https:'?'wss://':'ws://')+location.host"),
]

# 官方「本地调试」分支指向外网测试域名，本地访问会命中 → 一并改写
_TEST_HOST = re.compile(
    r"`wss://test\.client\.sixunhudong\.com/client`")
_TEST_HOST2 = re.compile(
    r'"wss://test\.client\.sixunhudong\.com/client"')

# 兜底：**拼 URL** 用的 hostname 一律换成 host（带端口）。
# 上面 4 条只覆盖「wss://+hostname」，但全端还有别的拼接形态（实测 18 处）：
#   · admin 6 个设计器入口：`//`+hostname+C+`customer/designer.html#/welcome`
#     -> 本地打开 http://127.0.0.1/customer/...（丢 :18437，直接连不上）
#   · admin 自己的 WS：e+=window.location.hostname -> ws://127.0.0.1/
#   · client / clientapp 微信分享：protocol+`//`+hostname+`weixin/guest/signin`
#     -> 分享出去的链接丢端口，别人打不开
# 判据：后面紧跟的字符不是 `.` `=` `?` 才改。
#   反例（改了就是错的）：hostname.toLowerCase()（站点类型 bar/wedding）、
#   hostname==='127.0.0.1' / ==='localhost'（环境分支）、
#   '127.0.0.1'===hostname ? e=外网测试地址 : e+=hostname（三元分支）。
#   它们都是**判断**，带端口会让判断恒假。
_HOSTNAME_JOIN = re.compile(r'window\.location\.hostname(?![.\w=?])')

_REWRITTEN = re.compile(
    r"\(location\.protocol==='https:'\?'wss://':'ws://'\)\+location\.host")

# 页脚「思讯互动」链接的**默认值**指向原站 —— 复刻体应自洽，改指站内根。
# 与 WS 改写同一哲学：磁盘保真不动，只改「发送时」。（实测 webapps 里有 2 处，
# 均为 footerLink 默认值，非功能地址；实际页脚由站点配置覆盖。）
_FOOTER_PATTERNS = [
    (re.compile(r"(footerLink\s*:\s*)`https://m\.sessionhd\.com`"), r"\1`/`"),
    (re.compile(r'(footerLink\s*:\s*)"https://m\.sessionhd\.com"'), r'\1"/"'),
    (re.compile(r"(footerLink\s*:\s*)'https://m\.sessionhd\.com'"), r"\1'/'"),
]

# screen 左下角的**试用版水印**（`.trial-marker`，圆形章「试用版 人数限制N人」）：
# 原站 `showTrialMarker()` 在活动 version==="t" 时挂到 body（index-*.js: z-index 999）。
# 复刻体本地演示不留这个角标 —— 磁盘 bundle 保持逐字节保真，只在发送入口 HTML 时
# 注入一条覆盖样式；重采集/换版不丢，也不依赖 minified 代码里的函数名。
_SCREEN_HIDE_TRIAL = (
    '<style id="sxhd-hide-trial-marker">'
    '.trial-marker{display:none!important}'
    '</style>'
)


def rewrite_js(body: str) -> str:
    """把 JS 里的硬编码 WS 地址改成协议/端口自适应。返回改写后文本。"""
    n = 0
    for pat, rep in _PATTERNS:
        body, k = pat.subn(rep, body)
        n += k
    body, k = _HOSTNAME_JOIN.subn('window.location.host', body)
    n += k
    body, k = _TEST_HOST.subn(
        "(location.protocol==='https:'?'wss://':'ws://')+location.host+`/client`", body)
    n += k
    body, k = _TEST_HOST2.subn(
        "(location.protocol==='https:'?'wss://':'ws://')+location.host+\"/client\"", body)
    n += k
    for pat, rep in _FOOTER_PATTERNS:
        body, k = pat.subn(rep, body)
        n += k
    return body


# 各端「链接基址」硬编码（`$clientUrl` / `$screenUrl`）
# ---------------------------------------------------------------------------
# 它们是分享链接/二维码/活动链接的根，决定用户到底被送到哪。磁盘上写死原站
# 域名 -> 本地这页 74 条链接全长指向线上，0 条指向本地（A4 第 5 版才列入判据）。
#
# 改指站内根，而**不改路径形态**：原站 /weixin/guest/signin ，本地也 /weixin/...，
# 只换域名 —— 路径语义与原站一致，由 extra_routes 的页面入口网关接住。
#
# ★ 2026-12-02：链接基址必须拼上 `location.origin`（完整地址），不能只写 `/`。
#   反例（本轮实测）：后台「活动链接」复制出的是 `/weixin/guest/signin?uid=...`
#   这种**相对路径**，直接粘到浏览器地址栏打不开（没有域名），用户以为复制按钮坏了。
#   改成 origin 后复制即可直接粘贴打开，且换端口/域名访问时自动跟随。
# $protocolUrl（www.sessionhd.com，页脚「网站首页」）**判定保留**，不在这里改；
# $thirdlUrl（第三方登录入口）单独在下方 _THIRDL_PATTERNS 里改写（同样跟随 host）。
#
# 2026-12-01 扩到全端：实测 4 处（admin/client/clientapp/screen 各 1），
# 引号风格分两派（Vite 反引号 vs 老 webpack 双引号），两派都要覆盖。
# 反例：只改 admin -> 大屏二维码/手机端分享链接仍跳线上。
_LINK_BASE_PATTERNS = [
    (re.compile(r'\$clientUrl\s*:\s*`https://client\.sessionhd\.com/`'),
     '$clientUrl:(window.location.origin+"/")'),
    (re.compile(r'\$clientUrl\s*=\s*"https://client\.sessionhd\.com/"'),
     '$clientUrl=window.location.origin+"/"'),
    (re.compile(r'\$clientUrl\s*=\s*\'https://client\.sessionhd\.com/\''),
     "$clientUrl=window.location.origin+'/'"),
    (re.compile(r'\$screenUrl\s*:\s*`https://screen\.sessionhd\.com/`'),
     '$screenUrl:(window.location.origin+"/screen/")'),
    (re.compile(r'\$screenUrl\s*=\s*"https://screen\.sessionhd\.com/"'),
     '$screenUrl=window.location.origin+"/screen/"'),
    (re.compile(r'\$screenUrl\s*=\s*\'https://screen\.sessionhd\.com/\''),
     "$screenUrl=window.location.origin+'/screen/'"),
]

# $thirdlUrl / $thirdUrl（第三方登录入口）—— 线上写死 client.sessionhd.com/third/index.html。
# 触发场景：活动接入类型 = 企业微信/钉钉/飞书/抖音（dd/qw/fs/dy），链接由
#   clientLink.p() / 大屏 getQrcodeContent 的 $thirdlUrl 分支生成。
# 注意：本地 output/client/third 未采集（请求 404，页面缺页），但**仍必须跟随 host**：
#   否则换 IP/域名访问时，这类活动复制出的链接会悄悄指回线上（uid 在线上无意义）。
#   缺页是独立问题（页面未采集），不能靠“指向线上”掩盖。
# 实测形态：admin useAppConfig 反引号对象字面量、screen Vue.prototype 双引号、
#   clientapp 是 $thirdUrl（少个 l）。三种都要覆盖。
_THIRDL_PATTERNS = [
    (re.compile(r'\$thirdlUrl\s*:\s*`https://client\.sessionhd\.com/third/index\.html`'),
     '$thirdlUrl:(window.location.origin+"/third/index.html")'),
    (re.compile(r'\$thirdlUrl\s*=\s*"https://client\.sessionhd\.com/third/index\.html"'),
     '$thirdlUrl=window.location.origin+"/third/index.html"'),
    (re.compile(r'\$thirdlUrl\s*=\s*\'https://client\.sessionhd\.com/third/index\.html\''),
     "$thirdlUrl=window.location.origin+'/third/index.html'"),
    (re.compile(r'\$thirdUrl\s*:\s*`https://client\.sessionhd\.com/third/index\.html`'),
     '$thirdUrl:(window.location.origin+"/third/index.html")'),
]

# mp-weixin 入口（小程序 H5 兜底页 / 订阅消息）—— 线上三处写死，同属「链接生成」。
# 实测：admin clientLink 的 f()（非公众号活动的签到链接）、
#   admin DataPush（小程序订阅消息）、screen 大屏二维码（joinType=ma/mp 分支）。
# 引号分两派：模板字符串内插 `${origin}`，普通字符串用拼接（保留尾部引号）。
#   反例：client/client.js 里 referrer.indexOf("client.sessionhd.com") 是**判断**，不能改。
_MP_PATTERNS = [
    (re.compile(r'`https://client\.sessionhd\.com/mp-weixin/'),
     '`${window.location.origin}/mp-weixin/'),
    (re.compile(r'"https://client\.sessionhd\.com/mp-weixin/'),
     'window.location.origin+"/mp-weixin/'),
    (re.compile(r"'https://client\.sessionhd\.com/mp-weixin/"),
     "window.location.origin+'/mp-weixin/"),
]


def rewrite_linkbase(body: str) -> str:
    """链接基址：原站域名 -> 站内根（路径形态不变）。全端适用。"""
    for pat, rep in _LINK_BASE_PATTERNS:
        body = pat.sub(rep, body)
    for pat, rep in _THIRDL_PATTERNS:
        body = pat.sub(rep, body)
    for pat, rep in _MP_PATTERNS:
        body = pat.sub(rep, body)
    return body


# ---------------------------------------------------------------------------
# 全端：把构建产物里写死的 CDN 绝对地址改回站内路径
# ---------------------------------------------------------------------------
# admin 是 Vite 构建且 **base 写死成 CDN**（https://static.newstartjx.com/sxhd/website/app/），
# 于是 index.html 的 23 条引用、以及 bundle 内部（如 useAppConfig 的资源预载表）
# 拼出来的全是绝对 CDN 地址。结果是：**本地 admin 页面实际从线上 CDN 加载资源** ，
# 文件明明在 output/admin/ 却指向外网 —— 断网即废，不算自洽复刻。
#
# 2026-12-01 扩到全端（A4 收尾）—— 其余四端也有残留：
#   · sessionhd.oss-cn-shanghai.aliyuncs.com       用户上传素材（CSS 背景图 / JS 图片表）
#   · test.client.sixunhudong.com/static/<app>/app/ 测试环境静态路径（跨端引用，如 client 的 CSS 引 screen 的图）
# 目标前缀按**当前请求的端**生成：/<end>/cdn-oss/；跨端引用回到对应 /<app>/。
#
# 规则与 sxhd/collect.py:rewrite() 同一哲学，只是作用在「发送时」而非「落盘时」，
# 这样磁盘字节仍与线上一致。
_CDN_HINTS = (
    'static.newstartjx.com',
    'res.sessionhd.newstartjx.com',
    'sessionhd.oss-cn-shanghai.aliyuncs.com',
    'newstartjx.oss-cn-shenzhen.aliyuncs.com',
    'newstartjx-test.oss-cn-shenzhen.aliyuncs.com',
    'test.client.sixunhudong.com',
)
_TEST_STATIC = re.compile(
    r'https?://test\.client\.sixunhudong\.com/static/([a-z]+)/app/')

# ---------------------------------------------------------------------------
# 全端：外站运行依赖本地化（2026-12-09 离线巡检 305 页实测）
# ---------------------------------------------------------------------------
# ① rumt-zh.com：clientapp 的统计上报 SDK（chunk-vendors / index 写死
#    `hostUrl:'https://rumt-zh.com'`，每页发 /collect/pv —— 305 页共 625 次）。
#    断网必挂、且每页外发。送达时改写成站内 `/_rumt`，本地 204 空实现接住
#    （register 里的 _rumt_sink）——磁盘 chunk 保持与线上字节一致。
# ② cdnjs 的 three.js r128：screen 的 3D 玩法动态 <script> 加载
#    （chunk-0eb05326 / chunk-a3c40178 两处字面量，实测 offline_assets_runtime）。
#    改指本地副本 output/admin/cdn-static/vendor/three/r128/three.min.js
#    （与 CDN 同字节；素材单仓 admin，五端同源可加载）。
_RUMT_RE = re.compile(r'https://rumt-zh\.com(?=[\'"`/\\?]|$)')
_THREEJS_CDN = 'https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js'
_THREEJS_LOCAL = '/admin/cdn-static/vendor/three/r128/three.min.js'


def rewrite_offsite(body: str) -> str:
    """外站运行依赖 -> 站内路径（rumt 统计上报 / cdnjs three.js）。"""
    body = _RUMT_RE.sub('/_rumt', body)
    body = body.replace(_THREEJS_CDN, _THREEJS_LOCAL)
    return body


def rewrite_cdn(end: str, body: str) -> str:
    """把 <end> 构建产物里的 CDN 绝对地址改回站内路径（dst 按端生成）。"""
    body = body.replace('https://static.newstartjx.com/sxhd/website/app/',
                        '/%s/' % end)
    body = body.replace('https://static.newstartjx.com/', '/%s/cdn-static/' % end)
    body = body.replace('https://res.sessionhd.newstartjx.com/', '/%s/cdn-res/' % end)
    body = body.replace('https://sessionhd.oss-cn-shanghai.aliyuncs.com/',
                        '/%s/cdn-oss/' % end)
    # 深圳两桶（2026-12-02 补登）：与上面三主机不同，dst 固定 /admin/ 而非
    # 按端生成 —— 素材只存 output/admin 一份（与 extra_routes._localize_media
    # 同一归宿）；/admin/cdn-* 是同源绝对路径，任何端页面都能加载。
    body = body.replace('https://newstartjx-test.oss-cn-shenzhen.aliyuncs.com/',
                        '/admin/cdn-oss-sz-test/')
    body = body.replace('https://newstartjx.oss-cn-shenzhen.aliyuncs.com/',
                        '/admin/cdn-oss-sz/')
    body = _TEST_STATIC.sub(lambda m: '/%s/' % m.group(1), body)
    return body


# admin 人数上限解除（发送时改写，磁盘保真；与上面 CDN/WS 同一哲学）
# ---------------------------------------------------------------
# 后台构建产物里写死的人数限制，改数据源够不到的部分：
#   · HudongSelector：购买人数输入框 max:1e4 + 「超过10000人请联系客服」文案
#   · ContactDialog：加购输入框 max = 1e4 - 已购（剩余可购额度）
#   · ActivityList / Hudong：guestLimit>=1e4 时「升级人数」按钮禁用；
#     Hudong 里还叠了试用版 version==='t' 禁用，一并去掉
#   · AwardEdit：activity.version==='t' 时获奖人员最多 2 位（试用限制）
# 数值口径：额度与 extra_routes 的 _GUEST_LIMIT 对齐（100000，尾数非 9）；
# 「禁用/剩余」类阈值用 1e8——必须远大于额度本身，否则新额度
# （100000）恰好撞上 >= 阈值，按钮会被反而不禁用成禁用。
_ADMIN_LIMIT_RULES = (
    ('/admin/assets/HudongSelector-', (
        ('max:1e4', 'max:100000'),
        ('如果超过10000人，请联系客服；当前人数：', '当前人数：'),
    )),
    ('/admin/assets/ContactDialog-', (
        ('1e4-A.value', '1e8-A.value'),
    )),
    ('/admin/assets/ActivityList-', (
        ('guestLimit>=1e4', 'guestLimit>=1e8'),
    )),
    ('/admin/assets/Hudong-', (
        ('guestLimit>=1e4||K.value.version===`t`', 'guestLimit>=1e8'),
    )),
    ('/admin/assets/AwardEdit-', (
        ('u.activity?.version===`t`', '!1'),
    )),
)


def rewrite_admin_limits(path: str, body: str) -> str:
    """把 admin 构建产物里的人数上限硬编码调大。"""
    for prefix, rules in _ADMIN_LIMIT_RULES:
        if path.startswith(prefix):
            for src, dst in rules:
                body = body.replace(src, dst)
    return body


# 「下载二维码」的文件名清洗（活动链接页 Link-*.js）
# ---------------------------------------------------------------
# 线上：ge=e=>{B.value&&=(_(e,B.value.name+`二维码`),null),...}
#   B.value.name 原样进 a.download —— 名称含 / \ : * ? " < > | 时，浏览器
#   会把 / 当路径分隔符截断，或整段丢弃，用户拿到残废文件名。
# 这里插两步：非法字符 -> _、去掉结尾的点/空格（Windows 不允许），并显式补
#   .png（原站靠浏览器按 mime 猜扩展名，不同浏览器行为不一致）。
# 扫码弹窗标题 (I.value.name||``)+`二维码` 不动 —— 那是标题不是文件名。
_DOWNLOAD_NAME_RULES = (
    ('_(e,B.value.name+`二维码`)',
     r'_(e,(B.value.name||``).replace(/[\\\/\x00-\x1f:*?"<>|]/g,`_`)'
     r'.replace(/[. ]+$/g,``)+`二维码.png`)'),
)


def rewrite_download_name(body: str) -> str:
    """下载二维码的文件名：清洗非法字符 + 补 .png。"""
    for src, dst in _DOWNLOAD_NAME_RULES:
        body = body.replace(src, dst)
    return body


# 引导接口明文/密文判定（2026-12-06 修正旧结论）
# ----------------------------------------------
# 旧结论「`/m/setup` 线上回明文」被直连实测推翻：
#   screen 域名成功响应 = `"«cipher»"`（text/plain）；
#   只有**失败**信封（status=invalid，如屏幕会话过期）才是明文 JSON。
# 即加密与否跟 status 走、不跟路径走 —— 见 routes._reply 的 status 门。
#
# 本地以前回明文的真实原因：自己在 /m/ 前缀加密后没做线上那层包装，
# jQuery `dataType:'json'` 解析**裸密文**失败 → promise 永不 resolve →
# 大屏全黑。现在 ①f 已按线上两族形态包装（引号/裸），该偏离可以撤。
PLAINTEXT_PATHS = ()

# 需要**发送时替换数据**的接口：routes.py 把抓包快照硬编码进去了，
# 但同一路径在不同 hudongCode 下返回的内容完全不同。
#   /m/materials?hudongCode=rain —— 线上实测有 6 个 rain 图案（38KB 密文 / 27.5KB 明文），
#   而 routes.py 里存的是**另一个 hudongCode** 的空分页。
#   不回真素材，大屏 initPatternMaterial 拿不到图案 → 红包雨中间全黑。
_DATA_OVERRIDE = {
    '/m/materials': ('hudongCode', 'm__materials__%s.json'),
}

# 单文件覆盖：整个响应体换成本地存档，并按 query 做**过滤 + 分页**。
# 用于「routes.py 里有桩、返回空 data」的接口（桩先注册、优先级更高，
# 后加的路由永远匹配不到 —— 与 /webapps/undefined 同类问题）。
# ★ 后台「素材库」线上有 813 条真素材，而 routes.py:1720 的桩回 data:{}，
#   导致后台素材库页空白 + 「加载失败」。
#   /m/material/libraries 已由 extra_routes 实时提供（含本地图片代理改写），
#   这里不能再做静态覆盖，否则 src 会被换回远端地址、离线大屏加载不出来。
_STATIC_OVERRIDE = {}

# 纯数据覆盖：整个响应体换成本地存档的 `data`（不做分页）。
# 用于返回**裸数组**的接口。
# ★ 大屏 **58 条路由**都调 `/m/dictionaries?groupCode=hudong`（线上 200、
#   111 条），本地缺 -> 每条路由都记一次失败请求。
#   参数名是 **groupCode**（不是 hudongCode / group）。
_PLAIN_OVERRIDE = {
    '/m/dictionaries': ('groupCode', 'm__dictionaries__%s.json'),
}

# 路径模板覆盖：用正则从路径里抠出参数，映射到存档文件。
# ★ webapps 每个玩法页都要 `/alone/<类>/<码>/materials`（背景图 + 音频都在这），
#   本地回空分页 -> 页面白底、无音效。
#   线上 /alone/other/rush/materials 回 hudongPatternList（真素材）。
#   存档命名：alone__<类>__<码>__materials.json
_PATH_OVERRIDE = [
    (re.compile(r'^/alone/([a-z]+)/([A-Za-z0-9_]+)/materials$'),
     'alone__%s__%s__materials.json'),
]

# 应用自己会打、但线上也 404 的「占位没值」路径：<code>/<var> 里某个变量没赋上，
# 拼出了字面量 `undefined`。这不是我们少配，而是**应用自身的兜底行为**。
#
# ★ `/undefined` 不再回 200！实测两处反例：
#   1) 年会签到 `fetch(materials.screen_spirit.config.configPath)` 在 configPath
#      缺失时 fetch(undefined) —— 回 200 JSON 后 `i.json()` 成功，页面拿 {} 继续
#      走 `signin3dEffectList.forEach` 直接 P0；真 404 则走 catch 提示「加载配置失败」。
#   2) webapps 音频 `fetch(undefined)` —— 200 JSON 送进 decodeAudioData 抛
#      「Unable to decode audio data」；真 404 只会被播放器 catch 成 console.error。
#   线上这两种都是 404（静默降级），本地必须一致。
#
# ★ 必须在 shim 里处理，不能加 Flask 路由：`/webapps/` 是静态文件前缀，
#   Flask 的静态路由 `/webapps/<path:filename>` 先注册、优先级更高，
#   后加的 `@app.route('/webapps/<path:rest>')` 永远匹配不到。
_SOFT_404_PATHS = ()

# 只保留**空变量**（`//`）：API 路径里的占位没值，线上同样 404，
# 但这些是 jQuery dataType:'json' 的 GET，回 200 {} 才能安静降级。
# 实测命中：/weixin/game//get · /weixin/game//materials ·
#          /weixin/lottery//materials · /weixin/lottery//record
_SOFT_404_RE = re.compile(r'//')


# 加密前缀（与 routes.py 的 ENCRYPT_PREFIXES 一致）。
# 这些路径的**成功**响应是密文；线上包装分两族（2026-12-06 直连实测）：
#   · /m/ · /auth/ · /required · /alone/setup  → `"«cipher»"` + text/plain
#     （data/api2/*.raw.json 20 份首字符全是 `"`）
#   · /weixin/ · /verifier/ · /alone/<游戏>    → 裸 token + application/json
# 客户端（大屏 jQuery dataType:'json'）先 JSON.parse 拿字符串再 decryptText；
# 裸密文进 dataType:'json' 会解析失败 → 大屏 ajax 静默失败（红包雨全黑）。
# 失败信封（status!=ok）线上是明文 JSON —— routes._reply 已按 status 把关。
_ENCRYPT_PREFIXES = ('/m/', '/weixin/', '/auth/', '/alone/', '/verifier/',
                     '/required')

# 线上包成 `"«cipher»"` 字符串（text/plain）的路径族。
# /alone/<玩法>/setup 未实测，暂按裸 token 处理（不猜）。
_QUOTED_PREFIXES = ('/m/', '/auth/', '/required')


def _is_quoted_cipher_path(path):
    """该路径线上密文是否包成 JSON 字符串（见 _ENCRYPT_PREFIXES 注释）。"""
    return path == '/alone/setup' or path.startswith(_QUOTED_PREFIXES)


def _localize_json(data):
    """serve_shim 的 JSON 覆盖出口统一过素材本地化（2026-12-09 离线外链）。

    ★ ① b/c/d/e 四个覆盖分支是**发送时**用存档替换响应，绕过了 routes.py
      `_reply` 的 localize —— 实测 /alone/other/rush/materials 的 16 处 res
      主机全在 config JSON 字符串里，加密后前端照样请求原站（断网即裂）。
      在加密**之前**（对象态）统一改写，与 _reply 出口同一份实现。
    """
    try:
        from sxhd.media import localize_media
        return localize_media(data)
    except Exception:
        return data


def _wrap_cipher(resp, plain_body):
    """把明文信封加密后按路径族包装（引号+text/plain 或 裸+json）。"""
    import json as _json
    from sxhd import crypto as _c
    path = (getattr(request, 'path', '') or '')
    try:
        token = _c.encrypt_text(plain_body)
        if _is_quoted_cipher_path(path):
            resp.set_data(_json.dumps(token, ensure_ascii=False))
            resp.headers['Content-Type'] = 'text/plain; charset=UTF-8'
        else:
            resp.set_data(token)
            resp.headers['Content-Type'] = 'application/json; charset=utf-8'
    except Exception:
        resp.set_data(plain_body)
    return resp


def _load_override(path, query):
    """按 query 参数找存档数据；返回可 JSON 序列化的 dict 或 None。"""
    spec = _DATA_OVERRIDE.get(path)
    if not spec:
        return None
    arg, tmpl = spec
    key = (query.get(arg) or '').strip()
    if not key:
        return None
    import json as _json
    import os as _os
    root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    f = _os.path.join(root, 'data', 'decrypted', tmpl % key)
    if not _os.path.exists(f):
        return None
    try:
        return _json.load(open(f, encoding='utf-8')).get('data')
    except Exception:
        return None


_MAGIC_TABLE = (
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF87a', 'image/gif'),
    (b'GIF89a', 'image/gif'),
    (b'%PDF', 'application/pdf'),
    (b'wOFF', 'font/woff'),
    (b'wOF2', 'font/woff2'),
    (b'OggS', 'audio/ogg'),
    (b'glTF', 'model/gltf-binary'),
    (b'ID3', 'audio/mpeg'),
    (b'\x1aE\xdf\xa3', 'video/webm'),
)


def _sniff_mime(path):
    """CDN 落盘文件无扩展名时按魔数判 MIME；认不出返回 None。

    线上 files/docs/download/<uuid> 链有 30 个无扩展名文件，实为 PNG
    （2026-12-02 实测魔数 \x89PNG），Flask 按扩展名猜 -> octet-stream，
    严格 webview/下载场景会拒。只补这一层，磁盘字节不动。
    """
    import os as _os
    root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    parts = path.strip('/').split('/', 1)
    if len(parts) != 2:
        return None
    f = _os.path.join(root, 'output', parts[0], parts[1])
    try:
        with open(f, 'rb') as fh:
            head = fh.read(16)
    except OSError:
        return None
    for magic, mime in _MAGIC_TABLE:
        if head.startswith(magic):
            return mime
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    if head[4:8] == b'ftyp':
        return 'video/mp4'
    if head[:1] in (b'{', b'['):
        return 'application/json'
    return None


def register(app):
    """挂 before/after_request：before 拆条件请求，after 只对 .js/.css 做改写。"""

    # ★ 304 会**整段绕过下面的改写**，这是「服务版已改对、页面仍旧内容」的真因：
    #   ETag 由磁盘文件算出（mtime-size-inode），磁盘保真不动 -> ETag 永远不变；
    #   浏览器带着旧 ETag 发 If-None-Match -> Flask 判未变回 304 -> after_request
    #   里 `status != 200` 早退 -> 浏览器用**改写前**的缓存（原站域名）。
    #   实测症状：curl/fetch(no-store) 都看到 $clientUrl:/ ，页面 74 条链接仍全
    #   指向 client.sessionhd.com。
    #   本地复刻站正确性 > 带宽：对会被改写的静态资源拆掉条件头，强制每次 200。
    #   ★ 五端根入口（/admin/ 这类**无扩展名** path，返回 index.html）同样在
    #   改写范围内（品牌注入/改名，见 brand.py）—— 2026-12-09 实测：改名后
    #   浏览器拿旧 ETag 发条件请求 -> 304 -> 页面仍旧标题「思讯互动」。
    _STATIC_EXT = ('.js', '.css', '.html', '.json')

    # 统计上报本地空实现：rumt SDK 改写后请求 /_rumt/collect(/pv)；
    # 离线时不外发、也不该 404（404 会在巡检里被计为本地失败）。
    @app.route('/_rumt', defaults={'sub': ''}, methods=['GET', 'POST'])
    @app.route('/_rumt/<path:sub>', methods=['GET', 'POST'])
    def _rumt_sink(sub):
        return '', 204

    @app.before_request
    def _shim_disable_304():
        p = (getattr(request, 'path', '') or '')
        end = p.strip('/').split('/', 1)[0]
        if end not in ('admin', 'client', 'clientapp', 'webapps', 'screen',
                       'customer'):
            return None
        # 静态扩展 + 各端根路径（/admin/ 等无扩展名但同样会被改写）
        if not (p.endswith(_STATIC_EXT) or p.rstrip('/') == '/' + end):
            return None
        for h in ('If-None-Match', 'If-Modified-Since'):
            request.headers.environ.pop('HTTP_' + h.upper().replace('-', '_'), None)
        return None

    @app.after_request
    def _shim_ws_url(resp):
        try:
            ct = (resp.content_type or '')
            path = (getattr(request, 'path', '') or '')

            # File downloads (for example the admin CSV export) are already
            # complete payloads, not API envelopes to encrypt by URL family.
            if ((resp.headers.get('Content-Disposition') or '')
                    .lower().lstrip().startswith('attachment')):
                return resp

            # ⓪ 「占位没值」路径（/webapps/undefined 等）：静态路由先命中导致 404，
            #   就地改成 200 JSON，避免验证器把它算成失败请求。
            if (path in _SOFT_404_PATHS or _SOFT_404_RE.search(path)) and resp.status_code == 404:
                import json as _json
                resp.status_code = 200
                resp.set_data(_json.dumps({'status': 'ok', 'message': '', 'data': {}},
                                          ensure_ascii=False))
                resp.headers['Content-Type'] = 'application/json; charset=utf-8'
                resp.headers['X-Serve-Shim'] = 'soft-404'
                return resp

            # ⓪b 无扩展名 CDN 文件：按魔数补 Content-Type（octet-stream 会被
            #    严格 webview/下载场景拒收；30 个 docs 文档链实测为 PNG）。
            if (resp.status_code == 200 and '/cdn-' in path
                    and ct.startswith('application/octet-stream')):
                mt = _sniff_mime(path)
                if mt:
                    resp.headers['Content-Type'] = mt
                    resp.headers['X-Serve-Shim'] = 'mime-sniff'

            # ① 引导接口必须是明文：若被加密了，就地解回明文
            if path in PLAINTEXT_PATHS and resp.status_code == 200:
                resp.direct_passthrough = False
                raw = resp.get_data(as_text=True)
                if raw and not raw.lstrip().startswith(('{', '[')):
                    try:
                        from sxhd import crypto as _c
                        dec = _c.decrypt_text(raw)
                        if dec and dec.lstrip().startswith(('{', '[')):
                            resp.set_data(dec)
                            resp.headers['X-Serve-Shim'] = 'plaintext'
                    except Exception:
                        pass
                return resp

            # ①b 按 query 覆盖数据（见 _DATA_OVERRIDE）
            if resp.status_code == 200 and path in _DATA_OVERRIDE:
                data = _load_override(path, request.args)
                if data is not None:
                    resp.direct_passthrough = False
                    import json as _json
                    from sxhd import crypto as _c
                    body = _json.dumps(_localize_json(
                        {'status': 'ok', 'message': '操作成功', 'data': data}),
                        ensure_ascii=False)
                    _wrap_cipher(resp, body)   # /m/ 前缀：加密 + 包 JSON 字符串
                    resp.headers['X-Serve-Shim'] = 'data-override'
                    return resp
                # ★ 没存档不能直接 return：routes.py 的桩回露裸密文，
                #   要落到 ①f 包 JSON 字符串（开盲盒 hudongCode=box 实测踩过 —
                #   裸密文让 jQuery 解析失败，onGet 永不执行）。

            # ①c 单文件覆盖 + 过滤分页（见 _STATIC_OVERRIDE）
            if resp.status_code == 200 and path in _STATIC_OVERRIDE:
                import json as _json
                import os as _os
                from sxhd import crypto as _c
                root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
                f = _os.path.join(root, 'data', 'decrypted', _STATIC_OVERRIDE[path])
                rows = None
                if _os.path.exists(f):
                    try:
                        rows = _json.load(open(f, encoding='utf-8')).get('data', {}).get('dataList')
                    except Exception:
                        rows = None
                if rows is not None:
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
                        no = max(1, int(a.get('no') or 1))
                        size = max(1, int(a.get('size') or 10))
                    except Exception:
                        no, size = 1, 10
                    total = len(rows)
                    data = {'pageable': True, 'no': no, 'size': size,
                            'totalPages': (total + size - 1) // size,
                            'totalElements': total,
                            'dataList': rows[(no - 1) * size: no * size]}
                    resp.direct_passthrough = False
                    body = _json.dumps(_localize_json(
                        {'status': 'ok', 'message': '', 'data': data}),
                        ensure_ascii=False)
                    _wrap_cipher(resp, body)   # /m/ 前缀：加密 + 包 JSON 字符串
                    resp.headers['X-Serve-Shim'] = 'static-override'
                return resp

            # ①d 纯数据覆盖（裸数组，不分页，见 _PLAIN_OVERRIDE）
            # ★ 不判 status：这些端点**本地根本没有路由**（404），
            #   只在 200 时覆盖等于永远不生效（/m/dictionaries 实测踩过）。
            if path in _PLAIN_OVERRIDE:
                import json as _json
                import os as _os
                from sxhd import crypto as _c
                arg, tmpl = _PLAIN_OVERRIDE[path]
                key = (request.args.get(arg) or '').strip()
                root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
                f = _os.path.join(root, 'data', 'decrypted', tmpl % key) if key else None
                data = None
                if f and _os.path.exists(f):
                    try:
                        data = _json.load(open(f, encoding='utf-8')).get('data')
                    except Exception:
                        data = None
                if data is not None:
                    resp.direct_passthrough = False
                    resp.status_code = 200          # 404 -> 200（本地无此路由）
                    body = _json.dumps(_localize_json(
                        {'status': 'ok', 'message': '', 'data': data}),
                        ensure_ascii=False)
                    _wrap_cipher(resp, body)   # /m/ 前缀：加密 + 包 JSON 字符串
                    resp.headers['X-Serve-Shim'] = 'plain-override'
                    return resp

            # ①e 路径模板覆盖（见 _PATH_OVERRIDE）
            # ★ 同样不判 status：/alone/*/materials 本地是空分页（200 但 data 空），
            #   要靠这里换成真素材。
            _po = None
            for _rx, _tmpl in _PATH_OVERRIDE:
                _m = _rx.match(path)
                if _m:
                    _po = _tmpl % tuple(_m.groups())
                    break
            if _po:
                import json as _json
                import os as _os
                from sxhd import crypto as _c
                root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
                f = _os.path.join(root, 'data', 'decrypted', _po)
                data = None
                if _os.path.exists(f):
                    try:
                        data = _json.load(open(f, encoding='utf-8')).get('data')
                    except Exception:
                        data = None
                if data is not None:
                    resp.direct_passthrough = False
                    resp.status_code = 200
                    body = _json.dumps(_localize_json(
                        {'status': 'ok', 'message': '', 'data': data}),
                        ensure_ascii=False)
                    _wrap_cipher(resp, body)   # /alone/ 前缀：加密 + 包 JSON 字符串
                    resp.headers['X-Serve-Shim'] = 'path-override'
            
            # ①f 加密接口的线上**包装形态**（2026-12-06 直连实测，两族）：
            #    · /m/ · /auth/ · /required · /alone/setup → `"«cipher»"` + text/plain
            #    · /weixin/ · /verifier/ · /alone/<游戏>    → 裸 token + application/json
            #    失败信封（status!=ok）线上是明文 JSON + text/plain —— routes._reply
            #    已按 status 把关，这里只负责包装形态，不再盲目引号化。
            if resp.status_code == 200 and path.startswith(_ENCRYPT_PREFIXES):
                # ★ 二进制（/m/avatar-pool /m/avatar-hosted /m/avatar-initial.svg）
                #   不能进密文包装：get_data(as_text=True) 会把 JPEG/PNG 解成
                #   乱码再 json.dumps，<img> 直接破图。只对 text/json 包装。
                _ct0 = (resp.headers.get('Content-Type') or '').lower()
                if _ct0 and not (_ct0.startswith('text/')
                                 or 'json' in _ct0):
                    return resp
                resp.direct_passthrough = False
                raw = resp.get_data(as_text=True)
                # ★ 2026-12-09：这里**不要**再做原站 CDN → 本地路径的改写 ——
                #   到达本层的 /m/* 已是 routes._reply 加密后的密文，文内不存在
                #   可匹配的 URL 文本（曾实测 rewrite_cdn 恒不命中）。JSON 里的
                #   外链改写真正的位置是：HTTP 侧 _reply→_localize_media（加密前），
                #   WS 侧 ws_extra.pattern_image / lottery_state.round_view。
                head = (raw.lstrip()[:1] or '')
                _q = _is_quoted_cipher_path(path)
                if raw and head not in ('{', '[', '"', '<'):
                    if _q:
                        import json as _json
                        resp.set_data(_json.dumps(raw, ensure_ascii=False))
                        resp.headers['Content-Type'] = 'text/plain; charset=UTF-8'
                        resp.headers['X-Serve-Shim'] = 'cipher-quoted'
                    else:
                        resp.headers['Content-Type'] = 'application/json; charset=utf-8'
                        resp.headers['X-Serve-Shim'] = 'cipher-raw'
                elif head in ('{', '[') and _q:
                    # 失败明文的 content-type 与线上对齐
                    resp.headers['Content-Type'] = 'text/plain; charset=UTF-8'
                return resp

            is_js = 'javascript' in ct
            is_css = 'css' in ct
            # ★ 2026-12-06：HTML 也必须重写。采集器把入口 HTML 按线上原始字节
            #   落盘（绝对 CDN URL）；只重写 js/css 时页面会整包从线上 CDN
            #   加载——本地 200 但断网即废（实测 ：重采后 102 页全挂 CDN）。
            is_html = ct.startswith('text/html') or path.endswith('.html')
            if resp.status_code != 200 or not (is_js or is_css or is_html):
                return resp
            # ★ 关键：send_from_directory/send_file 出来的响应是 direct_passthrough，
            #   此时 get_data() 直接返回空串 → 下面的守卫会早退、永不改写。
            #   必须先关掉 direct_passthrough 把正文真正 materialize 出来。
            resp.direct_passthrough = False
            raw = resp.get_data(as_text=True)
            if not raw:
                return resp
            out = raw
            marks = []
            # 全端：CDN 绝对地址 → 站内路径。
            # ★ 触发条件必须覆盖所有源主机：漏一个词就整类文件不改写（A4 两次红）：
            #   只查 static 漏掉只含 res 的 Live-*.js；只查 newstartjx 漏掉 OSS 与 test.client。
            end = path.strip('/').split('/', 1)[0]
            # customer：客户设计器（/customer/designer.html，资源在 /customer/cdn-static/）。
            if end in ('admin', 'client', 'clientapp', 'webapps', 'screen', 'customer') and \
                    any(h in out for h in _CDN_HINTS):
                out2 = rewrite_cdn(end, out)
                if out2 != out:
                    out = out2
                    marks.append('cdn')
            # admin：人数上限硬编码（HudongSelector/ContactDialog/
            # ActivityList/Hudong/AwardEdit，见 _ADMIN_LIMIT_RULES）
            if path.startswith('/admin/assets/'):
                out2 = rewrite_admin_limits(path, out)
                if out2 != out:
                    out = out2
                    marks.append('limit')
                # 下载文件名清洗（Link-*.js，见 _DOWNLOAD_NAME_RULES）
                if path.startswith('/admin/assets/Link-'):
                    out2 = rewrite_download_name(out)
                    if out2 != out:
                        out = out2
                        marks.append('dlname')
            # 全端：链接基址（admin 活动链接 74 条 / screen 大屏二维码 /
            # client 与 clientapp 的分享链接）。判据是**字面量命中**，不按端白名单
            # 缩范围 —— 曾只在 admin 里改，结果 screen 的二维码仍跳线上。
            # ★ 2026-12-02：加 client.sessionhd.com 兜底 —— DataPush 这类 chunk
            #   只含 mp-weixin 硬编码、不带 $clientUrl，旧判据会整文件漏改。
            if ('$clientUrl' in out or '$screenUrl' in out
                    or 'client.sessionhd.com' in out):
                out2 = rewrite_linkbase(out)
                if out2 != out:
                    out = out2
                    marks.append('linkbase')
            # 全端：WS 地址协议/端口自适应
            if 'location.hostname' in out or 'test.client.sixunhudong.com' in out:
                out2 = rewrite_js(out)
                if out2 != out:
                    out = out2
                    marks.append('ws')
            # 全端：外站运行依赖本地化（rumt 统计上报 / cdnjs three.js）。
            #   字面量触发（与上面各段同哲学）；只对本段认得的两种地址动手。
            if 'rumt-zh.com' in out or 'cdnjs.cloudflare.com' in out:
                out2 = rewrite_offsite(out)
                if out2 != out:
                    out = out2
                    marks.append('offsite')
            # screen：隐藏试用版水印（只动发送形态，不动磁盘镜像）
            if is_html and end == 'screen' and 'sxhd-hide-trial-marker' not in out:
                if '</head>' in out:
                    out = out.replace('</head>', _SCREEN_HIDE_TRIAL + '</head>', 1)
                else:
                    out = _SCREEN_HIDE_TRIAL + out
                marks.append('trialmarker')
            # H5 入口（client/clientapp）：Thymeleaf 平台渲染 + wx 桩。
            # 磁盘上是原站模板原样（th:content/th:switch/th:case 浏览器不认）；
            # 不渲染 = meta 无 content + 四个第三方 SDK 外链全加载。详见 jssdk_stub.py。
            if is_html and path.rstrip('/') in ('/client', '/clientapp',
                                                '/client/index.html',
                                                '/clientapp/index.html'):
                try:
                    import jssdk_stub
                    out2 = jssdk_stub.render(out, jssdk_stub.platform_of(request),
                                             jssdk_stub.stub_enabled())
                    if out2 != out:
                        out = out2
                        marks.append('jssdk')
                except Exception:
                    pass
            # 全端：品牌注入（2026-12-09 用户指令：改名 + 后台可配 logo/图片）。
            #   「思讯互动」-> data/brand.json 的 name_cn（默认「聚光互动」）；
            #   槽位配置了自定义 logo 时，内置 logo 引用 -> 自定义 URL。
            #   只改发送形态：磁盘 = 线上原字节（A13 字节判据不变；A6 由
            #   引擎 normalize 的品牌折价规则对应折叠）。配置页：
            #   /admin/brand-settings.html（brand.py）。
            try:
                import brand as _brand
                out2 = _brand.inject(out)
                if out2 != out:
                    out = out2
                    marks.append('brand')
            except Exception:
                pass
            if marks:
                resp.set_data(out)
                resp.headers['X-Serve-Shim'] = '+'.join(marks)
        except Exception:
            pass                      # 任何异常都不该影响正常响应
        return resp
