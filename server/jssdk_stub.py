"""jssdk_stub.py — 微信 JSSDK 平台渲染 + 本地 wx 桩（服务时注入，不动磁盘）。

能力 / 判据 / 反例
------------------
能力：
  ① **平台渲染**（原站 Thymeleaf 行为在本地的最小实现，服务时处理）：
     入口 HTML 里 `th:content="${platform}"` 与 `<tag th:switch>` /
     `<script th:case="X">` 是原站模板语法，浏览器不认 —— 修前原样输出：
     · meta 拿不到 content → 前端 $platform 恒空；
     · 四个第三方 SDK 外链（抖音/飞书/钉钉/企微/jweixin）**全部加载**
       （实测 3 个 console 报错：飞书 cannot find pc bridge、抖音 scheme 未注册）。
     现在按 `?platform=` 或微信 UA 渲染：meta[platform] 写入平台值，th:case
     只保留匹配的 script、其余整段删除；无平台 → meta 无 content 且零 SDK 外链。
  ② **wx 桩**：在入口 HTML 的 `</head>` 前注入（最先于所有 bundle 执行）。
     window.wx 不存在时提供 config/ready/error 与前端实际用到的 API：
     wx.config() 后异步触发 ready 回调 → 前端
     `Kt(...).then(() => $.mount('#app'))` 正常挂载，不因 `wx is not defined`
     永久停在 loading。真 jweixin 若加载成功会覆盖桩（真实微信优先真 SDK）。
  ③ 开关：`SESSIONHD_NO_JSSDK_STUB=1` 跳过桩注入（判据两态自证用；渲染照做）。
判定 platform：`?platform=` 优先（联调可复现），其次微信 UA（MicroMessenger）
  → 'weixin'，否则空。合法值沿用原站 th:case：dy/fs/dd/qw/mp/weixin。
判据（JSSDK 4 项，capability/jssdk_drill.py）：
  J1 默认入口：无平台 → HTML 零第三方 SDK 外链、meta 无 content、桩在场；
  J2 桩生效：?platform=weixin + 外链全断（模拟离线微信）→ 桩接管
     （__SESSIONHD_WX_CONFIGURED__===true）且 #app 挂载、无 wx 报错；
  J3 反例：NO_STUB=1 同条件 → typeof wx undefined、#app 不挂载、
     出现 'wx is not defined'（同一脚本两态）；
  J4 无平台不炸：/client/ 与 /clientapp/ 默认（普通浏览器）都能挂载。
反例：修前 platform=weixin（服务端渲染生效但 SDK 离线）→ wx.config
  ReferenceError → Kt 的 promise 永不 resolve → #app 停在 loading（白屏）。
"""
from __future__ import annotations

import os
import re

# 原站 index.html 的模板语法（采集产物原样保留，服务时渲染）
_META_RE = re.compile(r'\s*th:content="&#36;\{platform\}"')
_SWITCH_RE = re.compile(r'<tag[^>]*th:switch="[^"]*"[^>]*>(.*?)</tag>', re.S)
_CASE_RE = re.compile(r'<script\s+th:case="([^"]*)"[^>]*>\s*</script>')

_STUB_ID = 'data-sessionhd-wx-stub="1"'

# 桩脚本：wx.config 后异步触发 ready（保证 ready(fn) 先注册再回调）；
# __SESSIONHD_WX_STUB__ = 桩已注入，__SESSIONHD_WX_CONFIGURED__ = 前端确实
# 调了 wx.config（判据用它证明桩真的接管了前端 jssdk 流）。
_STUB_SCRIPT = (
    '<script ' + _STUB_ID + '>\n'
    '(function(){\n'
    '  window.__SESSIONHD_WX_STUB__=true;\n'
    '  if(window.wx) return;\n'
    '  var ready=[];\n'
    '  function fail(o){try{o&&o.fail&&o.fail({errMsg:"sessionhd-wx-stub: '
    '\u672c\u5730\u65e0\u5fae\u4fe1\u73af\u5883"});}catch(e){}}\n'
    '  window.wx={\n'
    '    config:function(){window.__SESSIONHD_WX_CONFIGURED__=true;'
    'setTimeout(function(){ready.splice(0).forEach(function(f){'
    'try{f();}catch(e){}});},0);},\n'
    '    ready:function(f){if(typeof f==="function")ready.push(f);},\n'
    '    error:function(){},\n'
    '    checkJsApi:function(o){try{o&&o.success&&o.success('
    '{checkResult:o&&o.jsApiList?o.jsApiList.reduce(function(a,k){'
    'a[k]=false;return a;},{}):{}});}catch(e){}},\n'
    '    getLocation:fail,startRecord:fail,stopRecord:fail,translateVoice:fail,\n'
    '    scanQRCode:fail,chooseImage:fail,previewImage:function(){},\n'
    '    onVoiceRecordEnd:function(){},\n'
    '    updateAppMessageShareData:function(){},updateTimelineShareData:function(){},\n'
    '    onMenuShareTimeline:function(){},onMenuShareAppMessage:function(){},\n'
    '    closeWindow:function(){try{window.close();}catch(e){}},\n'
    '    openLocation:function(){},\n'
    '    miniProgram:{navigateTo:function(){},postMessage:function(){}}\n'
    '  };\n'
    '  if(!window.WeixinJSBridge){window.WeixinJSBridge={invoke:function('
    'n,a,c){try{c&&c({err_msg:n+":ok"});}catch(e){}}};}\n'
    '})();\n'
    '</script>'
)

# 平台白名单（原站 th:case 全集）；未知值视为无平台
PLATFORMS = ('dy', 'fs', 'dd', 'qw', 'mp', 'weixin')


def stub_enabled() -> bool:
    return os.environ.get('SESSIONHD_NO_JSSDK_STUB', '') != '1'


def platform_of(req) -> str:
    """query `platform` 优先（联调可复现），其次微信 UA，否则空。"""
    p = (req.args.get('platform') or '').strip().lower()
    if p:
        return p if p in PLATFORMS else ''
    ua = req.headers.get('User-Agent') or ''
    if 'MicroMessenger' in ua:
        return 'weixin'
    return ''


def render(html: str, platform: str, stub: bool = True) -> str:
    """渲染入口 HTML 的模板语法并注入 wx 桩（纯函数，判据可单测）。"""
    out = html
    platform = platform if platform in PLATFORMS else ''

    # ① meta[name=platform]：有平台写 content，无平台去掉模板属性
    if platform:
        out = _META_RE.sub(' content="%s"' % platform, out, count=1)
    else:
        out = _META_RE.sub('', out, count=1)

    # ② <tag th:switch>：th:case 只留匹配的一支（其余 script 删除），
    #    包装 tag 元素本身去掉（浏览器里是未知元素）。
    m = _SWITCH_RE.search(out)
    if m:
        inner = _CASE_RE.sub(
            lambda mm: mm.group(0) if mm.group(1) == platform else '', m.group(1))
        inner = re.sub(r'<script\s+th:case="[^"]*"', '<script', inner)
        out = out[:m.start()] + inner + out[m.end():]

    # ③ wx 桩注入到 </head> 前（最先于所有 bundle 执行）
    if stub and _STUB_ID not in out and '</head>' in out:
        out = out.replace('</head>', _STUB_SCRIPT + '</head>', 1)
    return out
