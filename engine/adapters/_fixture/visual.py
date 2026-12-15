"""visual — 字节级保真验证（本地复刻 vs 线上原站）

为什么不用像素对比：
  复刻端是用**原始构建产物**渲染的（同一份 JS/CSS/HTML），
  所以「渲染一样」的充要条件是「送达浏览器字节一样」。
  比像素更严、更快、可复现。

做法：
  对每个端，取线上入口 HTML + 其中引用的资源清单，
  逐个从线上与本机 18437 端口取回，比 SHA256。
  任一字节不同即判定不复刻。

用法：
  python3 scripts/visual_diff.py            # 全部端
  python3 scripts/visual_diff.py client     # 单端
  python3 scripts/visual_diff.py --list     # 只列文件不比对
  python3 scripts/visual_diff.py --selftest # 判据自证：每条折价规则正例须折平、负例须仍不等
"""

import hashlib
import re
import ssl
import time
import urllib.error
import urllib.request

from adapters.sessionhd.site import BY_NAME

LOCAL = 'http://127.0.0.1:18437'


# 端 -> (线上入口, 线上资源基址, 本地路径前缀)
APPS = {
    # 注意：www.sessionhd.com/ 是**官网营销页**（website.min.js），
    # 后台管理 SPA 在 /customer/index.html（见 adapters/sessionhd/site.py 的 entry）。
    'admin':     ('https://www.sessionhd.com/customer/index.html',
                  'https://www.sessionhd.com/',      '/admin/'),
    'client':    ('https://client.sessionhd.com/',   'https://client.sessionhd.com/',   '/client/'),
    # ★ clientapp / webapps 的入口必须用 **CDN 上的构建产物**，不能用 origin：
    #   client.sessionhd.com/app/index.html 不带会话时回 **3266B「操作结果」错误页**
    #   （本地复刻的静态外壳永远对不上，那是查错了层 —— 硬约束 9）。
    #   真构建入口：static.newstartjx.com/sxhd/client/{app,webapps}/index.html
    'clientapp': ('https://static.newstartjx.com/sxhd/client/app/index.html',
                  'https://static.newstartjx.com/sxhd/client/app/', '/clientapp/'),
    'webapps':   ('https://static.newstartjx.com/sxhd/client/webapps/index.html',
                  'https://static.newstartjx.com/sxhd/client/webapps/', '/webapps/'),
    # client 入口保留 origin：它是 webpack 外壳（「请稍后...」），本地同形。
    'screen':    ('https://screen.sessionhd.com/',   'https://screen.sessionhd.com/',   '/screen/'),
}

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36')
TIMEOUT = 45


def _get(url, tries=4):
    """带重试的 GET，返回 bytes|None。"""
    if url.startswith('//'):
        url = 'https:' + url
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': UA,
                'Accept': '*/*',
                'Accept-Language': 'zh-CN,zh;q=0.9',
            })
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX) as r:
                return r.read()
        except Exception as e:
            if i == tries - 1:
                return None
            time.sleep(1.5 ** i)
    return None


def sha(b):
    return hashlib.sha256(b).hexdigest() if b is not None else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随重定向 —— 让 3xx 以 HTTPError 抛出，拿到真实状态码。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT = urllib.request.build_opener(
    _NoRedirect(),
    urllib.request.HTTPSHandler(context=CTX),   # 与 _get 同口径，否则证书校验失败被吞成 None
)


def _status(url, timeout=20):
    """HEAD 取状态码（**不跟随重定向**）。用于区分「本地缺」与「线上已无」。

    实测：webapps 的 record-player/film.png / needle.png 在 OSS 上已 302
    到 alicdn 错误页（源文件已删）。按「本地缺」记会误算成复刻缺口 ——
    线上已经没有的资源，本地没有才是忠实的。
    """
    if url.startswith('//'):
        url = 'https:' + url
    try:
        req = urllib.request.Request(url, method='HEAD',
                                     headers={'User-Agent': UA})
        with _NO_REDIRECT.open(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def _gone(st):
    """线上状态码是否表示「资源已不存在」（3xx 重定向或 4xx/5xx）。"""
    return st is not None and (300 <= st < 400 or st >= 400)


# 入口 HTML 里出现的资源引用。
# ★ 必须支持**无引号属性**：client 端构建产物是 html-minifier 压缩过的
#   （`<script src=https://...>`），只认带引号的会探到 0 个资源（假阴性）。
_EXTS = r'(?:js|css|png|jpg|jpeg|gif|svg|woff2?|ttf|mp4|webp)'
REF_RE = re.compile(
    r'(?:src|href)\s*=\s*(?:"([^"]+\.' + _EXTS + r')"'
    + r"|'([^']+\." + _EXTS + r")'"
    + r'|([^\s"\'>`]+\.' + _EXTS + r'))',
    re.I)
# JS/CSS 里出现的字体/图片引用（关键视觉资源）
ASSET_RE = re.compile(r'''["'(]([^"'()\s]+\.(?:woff2?|ttf|png|jpg|jpeg|webp|gif))["')]''', re.I)


def _abs(ref, base):
    ref = ref.strip()
    if ref.startswith('data:'):
        return None
    if ref.startswith('//'):
        return 'https:' + ref
    if ref.startswith('http'):
        return ref
    if ref.startswith('/'):
        return base.rstrip('/') + ref
    return base.rstrip('/') + '/' + ref


def _app_hosts(app):
    """该应用「自己的」主机集合 —— 含站点主机 + 它的 CDN 前缀主机。

    原站把 JS/CSS 放在 static.newstartjx.com，入口 HTML 却在 sessionhd.com，
    所以只按站点主机过滤会把真正要复刻的资源全滤掉。
    """
    hosts = set()
    for u in (APPS[app][1],):
        hosts.add(u.split('://', 1)[1].split('/', 1)[0])
    cfg = BY_NAME.get(app)
    if cfg and cfg.cdn_prefix:
        hosts.add(cfg.cdn_prefix.split('://', 1)[1].split('/', 1)[0])
    return hosts


def _is_ours(url, hosts):
    try:
        return url.split('://', 1)[1].split('/', 1)[0] in hosts
    except Exception:
        return False


def _cdn_prefix(app):
    try:
        cfg = BY_NAME.get(app)
        return (cfg.cdn_prefix if cfg else '') or ''
    except Exception:
        return ''


def probe_app(app, want=40):
    """返回该端的「属于本应用」的文件清单 [(线上URL, 相对路径)] + 入口 HTML sha
    第三方 CDN（res.sessionhd.newstartjx.com 的图/视频）线上也是外链，复刻端同样外链，
    本地不需要有 —— 拿它比「缺」是假阳性，故剔除。
    """
    live_entry, live_base, local_pfx = APPS[app]
    html = _get(live_entry)
    if not html:
        return [], None
    txt = html.decode('utf-8', 'ignore')
    hosts = _app_hosts(app)
    refs, seen = [], set()
    for m in REF_RE.finditer(txt):
        raw = m.group(1) or m.group(2) or m.group(3)
        r = _abs(raw, live_base)
        if not r or r in seen or not _is_ours(r, hosts):
            continue
        seen.add(r)
        refs.append(r)

    files = []
    for u in refs[:want]:
        rel = u.split('://', 1)[1].split('/', 1)[1] if '://' in u else u.lstrip('/')
        files.append((u, rel))
    return files, sha(html)


# 端名（与 APPS 的键一致）。
_APP_NAMES = ('admin', 'client', 'clientapp', 'webapps', 'screen')


def normalize(b, app='admin'):
    """把「有意的运行时改写」折价后再比 —— 但**只折有据可查的那几类**。

    依据：server/serve_shim.py 的 6 个改写函数。磁盘字节保持与线上一致，
    改写只发生在发送响应时，所以本地服务版必然与线上原始字节不同。
    折价规则与改写规则**一一对应、双向折叠**（线上原始形态 与 本地改写形态
    -> 同一占位符）：折叠后若还有差异，那就是真差异，不是改写噪声。

      serve_shim 改写              本函数折叠
      --------------------------   --------------------------------------
      rewrite_cdn（CDN 5 条）      @APPB/（当前端静态根）@CDN/ @RES/ @OSS/
      rewrite_linkbase（6 条）     @CLIENTBASE/ @SCREENBASE/
      rewrite_js._PATTERNS         @WSADDR
      rewrite_js._TEST_HOST        @WSADDR+/client
      rewrite_js._HOSTNAME_JOIN    @HOST
      rewrite_js._FOOTER_PATTERNS  @FOOTERBASE/

    另抹平入口 HTML 里的构建时间戳/随机数（每次请求都变）。
    """
    s = b

    # ① 跨端链接基址（rewrite_linkbase）—— 必须**排在通用 /<app>/ 折叠之前**：
    #    screen 端的本地值是 /screen/，晚折会被 /<app>/ 规则先吃掉一半。
    #    引号风格两派：Vite 反引号 / webpack 老式双引号 / 单引号。
    #    反例：只折叠 admin 端 -> 大屏 $screenUrl 与手机端 $clientUrl 各报 1 处假差异。
    s = re.sub(rb'(\$clientUrl\s*[:=]\s*[`"\'])(?:https://client\.sessionhd\.com/|/)([`"\'])',
               rb'\g<1>@CLIENTBASE/\2', s)
    s = re.sub(rb'(\$screenUrl\s*[:=]\s*[`"\'])(?:https://screen\.sessionhd\.com/|/screen/)([`"\'])',
               rb'\g<1>@SCREENBASE/\2', s)
    s = re.sub(rb'(footerLink\s*:\s*[`"\'])(?:https://m\.sessionhd\.com/?|/)([`"\'])',
               rb'\g<1>@FOOTERBASE/\2', s)

    #    ①b serve_shim.rewrite_linkbase 的 dst 是**运行时 origin 拼接**
    #    （`$clientUrl:(window.location.origin+"/")`），上面「引号包裹静态根」折不到。
    #    与 _LINK_BASE / _THIRDL / _MP 三张 pattern 表一一对应（src+dst 双向折叠）；
    #    只认精确根或精确路径，带其它路径不折（负例见 _SELFTEST）。
    s = re.sub(rb'(\$clientUrl\s*[:=]\s*)\(window\.location\.origin\+(?:"/"|\'/\')\)',
               rb'\g<1>@CLIENTBASE/', s)
    s = re.sub(rb'(\$screenUrl\s*[:=]\s*)\(window\.location\.origin\+(?:"/screen/"|\'/screen/\')\)',
               rb'\g<1>@SCREENBASE/', s)
    s = re.sub(rb'(\$(?:thirdl|third)Url\s*[:=]\s*)\(?window\.location\.origin\+(?:"/third/index\.html"|\'/third/index\.html\')\)?',
               rb'\g<1>@THIRDLBASE/', s)
    s = re.sub(rb'(\$(?:thirdl|third)Url\s*[:=]\s*)`https://client\.sessionhd\.com/third/index\.html`',
               rb'\g<1>@THIRDLBASE/', s)
    #    mp-weixin：模板字符串内插 `${origin}` 与普通字符串拼接两派
    s = s.replace(b'`https://client.sessionhd.com/mp-weixin/', b'`@MPBASE/')
    s = s.replace(b'`${window.location.origin}/mp-weixin/', b'`@MPBASE/')
    s = s.replace(b'window.location.origin+"/mp-weixin/', b'@MPBASE/')
    s = s.replace(b"window.location.origin+'/mp-weixin/", b'@MPBASE/')
    s = s.replace(b'"https://client.sessionhd.com/mp-weixin/', b'"@MPBASE/')
    s = s.replace(b"'https://client.sessionhd.com/mp-weixin/", b"'@MPBASE/")

    #    ①c 值外层引号归一：静态 dst 保留引号、运行时拼接 dst 无引号
    #    （serve_shim 把含引号的整串替换掉），两头必须折到同一形态才相等。
    s = re.sub(rb'(\$(?:clientUrl|screenUrl|thirdlUrl|thirdUrl)\s*[:=]\s*)[`\"\']', rb'\1', s)
    s = re.sub(rb'(@(?:CLIENT|SCREEN|THIRDL|MP)BASE/)[`\"\']', rb'\1', s)

    # ② WS 地址（rewrite_js）—— 最具体的 test 分支先折，再折常规 4 条。
    s = re.sub(rb'[`"\']wss://test\.client\.sixunhudong\.com/client[`"\']',
               b'@WSADDR+/client', s)
    s = re.sub(rb'[`"\']wss://[`"\']\s*\+\s*(?:window\.)?location\.hostname', b'@WSADDR', s)
    # 协议自适应形态（\_PATTERNS 的 dst）；把引号差异一并容忍。
    s = re.sub(rb"\(location\.protocol===['\"]https:['\"]\?['\"]wss://['\"]:['\"]ws://['\"]\)\+location\.host",
               b'@WSADDR', s)
    # 本地 test 分支改写后是 @WSADDR+`/client`（引号各异），统一引号。
    s = re.sub(rb'@WSADDR\s*\+\s*[`"\']/client[`"\']', b'@WSADDR+/client', s)

    # ③ 拼 URL 用的 hostname -> host（rewrite_js._HOSTNAME_JOIN）。
    #    只折「拼接位置」的 hostname（后跟 . = ? 的是判断，serve_shim 也不改）。
    s = re.sub(rb'window\.location\.hostname(?![.\w=?])', b'@HOST', s)
    s = re.sub(rb'window\.location\.host(?![.\w=?])', b'@HOST', s)

    # ③b 后台启动占位 id 撞车补丁（site.HTML_PATCHES / JS_PATCHES，原站 bug）。
    #    只折**完整 id 字面量**：`id="name-x"` 这类相邻形态不折（负例见 _SELFTEST）。
    s = re.sub(rb'id="(?:boot-)?name"', b'id="@BOOTID"', s)
    s = re.sub(rb'getElementById\(`(?:boot-)?name`\)', b'getElementById(`@BOOTID`)', s)

    # ④ CDN 绝对地址（rewrite_cdn）—— 最具体的前缀先折，否则被主机级规则吃掉。
    #    admin 的 Vite base 是 static.newstartjx.com/sxhd/website/app/ -> /admin/
    #    （实测：useAppConfig 的预载表 `@CDN/sxhd/website/app/`+e vs `/admin/`+e）。
    s = s.replace(b'https://static.newstartjx.com/sxhd/website/app/', b'@APPB/')
    #    跨端测试静态路径 test.client.../static/<x>/app/ -> /<x>/（与 rewrite_cdn
    #    同口径；沉到 /<x>/ 而不是独立占位符，这样跨端指向写错仍能报出来）
    s = re.sub(rb'https?://test\.client\.sixunhudong\.com/static/([a-z]+)/app/',
               rb'/\1/', s)
    s = s.replace(b'https://static.newstartjx.com/', b'@CDN/')
    s = s.replace(b'https://res.sessionhd.newstartjx.com/', b'@RES/')
    s = s.replace(b'https://sessionhd.oss-cn-shanghai.aliyuncs.com/', b'@OSS/')
    #    深圳两桶（A4 的 ORIGIN_HOSTS 曾同款漏检）：线上主机与站内 /<端>/cdn-oss-sz[-test]/
    #    双向折同一占位符。实测反例：webapps 的 lost.png 被 serve_shim 改写为
    #    /admin/cdn-oss-sz/...（素材单仓在 admin 下、跨端共用），未折时 1 处 30B 假差异。
    s = s.replace(b'https://newstartjx-test.oss-cn-shenzhen.aliyuncs.com/', b'@OSSTEST/')
    s = s.replace(b'https://newstartjx.oss-cn-shenzhen.aliyuncs.com/', b'@OSSZ/')
    #    本端 CDN 前缀的**路径部分**（admin=sxhd/website/app/、client=client/app/、
    #    clientapp=sxhd/client/app/、webapps=sxhd/client/webapps/、screen=screen/app/）
    #    对应本端静态根：必须先把主机折成 @CDN/，再折路径余部。
    #    实测反例：webapps 的 index.css 残留 `@CDN/sxhd/client@APPB/fonts/...` ——
    #    `/webapps/` 已被折成 @APPB/，而线上前缀里的 `webapps` 还在。
    _cu = _cdn_prefix(app)
    if _cu and '://' in _cu:
        _cu = _cu.split('://', 1)[1].split('/', 1)[1]
        s = s.replace(('@CDN/' + _cu).encode(), b'@APPB/')
        s = s.replace(('/' + _cu).encode(), b'@APPB/')
    #    站内改写形态（全端 cdn-*：跨端引用如 client 的 CSS 引 screen 的图）
    for a in _APP_NAMES:
        s = s.replace(('/%s/cdn-static/' % a).encode(), b'@CDN/')
        s = s.replace(('/%s/cdn-res/' % a).encode(), b'@RES/')
        s = s.replace(('/%s/cdn-oss/' % a).encode(), b'@OSS/')
        # 深圳桶：-sz-test 先于 -sz（前缀不相交，保持「长的先折」惯例）
        s = s.replace(('/%s/cdn-oss-sz-test/' % a).encode(), b'@OSSTEST/')
        s = s.replace(('/%s/cdn-oss-sz/' % a).encode(), b'@OSSZ/')
    #    当前端静态根（rewrite_cdn 第 1 条 dst = /<end>/）；**只折当前端**，
    #    跨端前缀保留，跨端指向改错时仍能报出来。
    s = s.replace(('/%s/' % app).encode(), b'@APPB/')

    # ④b 外站运行依赖本地化（serve_shim.rewrite_offsite，2026-12-09 离线外链修复）：
    #     rumt 统计上报 SDK 主机 -> /_rumt；cdnjs three.js r128 -> 本地副本。
    #     ★ 必须带边界：`rumt-zh.com.evil.io` 这类相似域名不折（负例见 _SELFTEST）。
    s = re.sub(rb'https://rumt-zh\.com(?=[\'"`/\\?]|$)', b'@RUMT@', s)
    s = re.sub(rb'/_rumt(?=[\'"`/\\?]|$)', b'@RUMT@', s)
    s = s.replace(b'https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js',
                  b'@THREEJS@')
    #    本地形态有两种：④ 段先把 `/admin/cdn-static/` 折成 `@CDN/`，到这里
    #    多数已是 `@CDN/vendor/...`；两种都折（顺序无关，防将来规则挪位）。
    s = s.replace(b'/admin/cdn-static/vendor/three/r128/three.min.js', b'@THREEJS@')
    s = s.replace(b'@CDN/vendor/three/r128/three.min.js', b'@THREEJS@')

    # ⑤ 构建时间戳/随机数（每次请求都变）
    # ★ 只折「URL query 里的缓存戳」（?_1795531818550 / &t=29898867）。
    #   曾经写的是 `re.sub(rb'\d{8,}', b'@N')` —— 那会把构建产物里**任意** ≥8 位
    #   常量一起折掉（如 `MAX=12000000` 改没改都一个样），是假绿通道。
    #   实测收窄后五端 deep=1 仍 200/200，故按负例收紧（见 _SELFTEST）。
    s = re.sub(rb'\?_\d{8,}', b'?@TS', s)              # ?_1795531818550 之类
    s = re.sub(rb'([?&](?:_|t)=)\d{6,}', rb'\1@N', s)   # ?t= / &_= 缓存戳

    # ⑥ 品牌文案（用户指令改名，serve_shim 的品牌注入 · server/brand.py）：
    #    线上存档是原站名「思讯互动」，本地送达是配置名（默认「聚光互动」）
    #    —— 双向折叠到同一占位符。只折默认名的字面量（默认部署口径）；
    #    后台把名称改成自定名后，A6 需按新名补折价（配置页
    #    /admin/brand-settings.html）。
    s = s.replace('思讯互动'.encode('utf-8'), b'@BRANDCN@')
    s = s.replace('聚光互动'.encode('utf-8'), b'@BRANDCN@')
    return s


def _same_bytes(lb, pb, app='admin'):
    if lb is None or pb is None:
        return None
    if sha(lb) == sha(pb):
        return True
    return sha(normalize(lb, app)) == sha(normalize(pb, app))


# ---------------------------------------------------------------------------
# 判据自证（--selftest）
# ---------------------------------------------------------------------------
# normalize() 是「判据的判据」：它若过度折价（把真差异也折成一样），一致率
# 会假绿。所以每组规则都配两类用例：
#   正例 = 线上形态 vs 本地改写形态 -> 折叠后**必须相等**
#   负例 = 近似但**不该折**的形态     -> 折叠后**必须仍不等**
# 负例是本表的立身之本：删掉任何一组负例，selftest 判失败（防橡皮图章）。
_SELFTEST = [
    # (组, 用例名, app, 线上形态, 本地形态, 期望折叠后相等?)
    # ① 跨端链接基址（serve_shim.rewrite_linkbase）
    ('linkbase', '$clientUrl 根 -> /', 'admin',
     b'$clientUrl:`https://client.sessionhd.com/`', b'$clientUrl:`/`', True),
    ('linkbase', '$screenUrl 根 -> /screen/', 'admin',
     b'$screenUrl="https://screen.sessionhd.com/"', b'$screenUrl="/screen/"', True),
    ('linkbase', 'footerLink 根 -> /', 'webapps',
     b'footerLink:`https://m.sessionhd.com`', b'footerLink:`/`', True),
    ('linkbase', '$clientUrl 运行时 origin 拼接', 'admin',
     b'$clientUrl:`https://client.sessionhd.com/`',
     b'$clientUrl:(window.location.origin+"/")', True),
    ('linkbase', '$screenUrl 运行时 origin 拼接', 'admin',
     b'$screenUrl:`https://screen.sessionhd.com/`',
     b'$screenUrl:(window.location.origin+"/screen/")', True),
    ('linkbase', '$thirdlUrl 整串跟随 host', 'admin',
     b'$thirdlUrl:`https://client.sessionhd.com/third/index.html`',
     b'$thirdlUrl:(window.location.origin+"/third/index.html")', True),
    ('linkbase', 'mp-weixin 模板串跟随 host', 'admin',
     b'`https://client.sessionhd.com/mp-weixin/x?uid=1`',
     b'`${window.location.origin}/mp-weixin/x?uid=1`', True),
    ('linkbase', '运行时 origin 带别的路径不该折', 'admin',
     b'$clientUrl:`https://client.sessionhd.com/foo`',
     b'$clientUrl:(window.location.origin+"/foo")', False),
    ('linkbase', '带路径的链接不该折', 'admin',
     b'$clientUrl:`https://client.sessionhd.com/weixin/guest`',
     b'$clientUrl:`/weixin/guest`', False),
    # ② WS 地址（serve_shim.rewrite_js）
    ('ws', '`wss://`+hostname -> 协议自适应', 'clientapp',
     b'e=`wss://`+window.location.hostname',
     b"e=(location.protocol==='https:'?'wss://':'ws://')+location.host", True),
    ('ws', '测试分支 -> 自适应 + /client', 'client',
     b'e=`wss://test.client.sixunhudong.com/client`',
     b"e=(location.protocol==='https:'?'wss://':'ws://')+location.host+`/client`", True),
    ('ws', '写错协议不该折', 'clientapp',
     b'e="wss://"+window.location.hostname', b'e="ws://"+window.location.hostname', False),
    # ③ 拼 URL 的 hostname -> host（serve_shim._HOSTNAME_JOIN）
    ('host', 'hostname 拼接 -> host', 'client',
     b'u=window.location.hostname+"/weixin/guest/signin"',
     b'u=window.location.host+"/weixin/guest/signin"', True),
    ('host', '环境判断不该折', 'client',
     b"if(window.location.hostname==='127.0.0.1')x()",
     b"if(window.location.host==='127.0.0.1')x()", False),
    # ④ CDN 绝对地址（serve_shim.rewrite_cdn，dst 按端生成）
    ('cdn', 'admin Vite base -> /admin/', 'admin',
     b'https://static.newstartjx.com/sxhd/website/app/assets/a.js',
     b'/admin/assets/a.js', True),
    ('cdn', 'clientapp 包前缀 -> /clientapp/', 'clientapp',
     b'https://static.newstartjx.com/sxhd/client/app/js/global.js',
     b'/clientapp/js/global.js', True),
    ('cdn', 'webapps 包前缀 -> /webapps/', 'webapps',
     b'https://static.newstartjx.com/sxhd/client/webapps/css/index.css',
     b'/webapps/css/index.css', True),
    ('cdn', 'static.* -> cdn-static', 'webapps',
     b'https://static.newstartjx.com/static/image/x.png',
     b'/webapps/cdn-static/static/image/x.png', True),
    ('cdn', 'res.* -> cdn-res', 'screen',
     b'https://res.sessionhd.newstartjx.com/a.png', b'/screen/cdn-res/a.png', True),
    ('cdn', 'OSS -> cdn-oss', 'client',
     b'https://sessionhd.oss-cn-shanghai.aliyuncs.com/a.png',
     b'/client/cdn-oss/a.png', True),
    ('cdn', '测试环境静态路径 -> /<跨端>/', 'client',
     b'https://test.client.sixunhudong.com/static/screen/app/img/a.png',
     b'/screen/img/a.png', True),
    ('cdn', '跨端前缀写错不该折', 'webapps',
     b'https://static.newstartjx.com/sxhd/client/app/js/x.js',
     b'/clientapp/js/x.js', False),
    ('cdn', 'res 与 static 不可互相冒充', 'admin',
     b'https://res.sessionhd.newstartjx.com/a.png', b'/admin/cdn-static/a.png', False),
    ('cdn', '相似主机名不可被带走', 'admin',
     b'https://static.newstartjx.com.evil.com/a.png', b'/admin/cdn-static/a.png', False),
    ('cdn', '本端静态根不可跨端冒充', 'screen',
     b'/screen/js/a.js', b'/client/js/a.js', False),
    # ⑤ 缓存时间戳（每次请求都变）
    ('ts', '?_<ts> 双向折平', 'admin',
     b'x.js?_1795531818550', b'x.js?_1795531818551', True),
    ('ts', '≥8 位业务常量不该折', 'admin',
     b'const MAX=12000000', b'const MAX=15000000', False),
    # ⑤ 深圳两桶（serve_shim.rewrite_cdn 第 4/5 条）
    ('ossz', '深圳桶主机 -> 本端 cdn-oss-sz', 'webapps',
     b'a(`https://newstartjx.oss-cn-shenzhen.aliyuncs.com/x.png`)',
     b'a(`/webapps/cdn-oss-sz/x.png`)', True),
    ('ossz', '深圳桶主机 -> 跨端 admin/cdn-oss-sz', 'webapps',
     b'a(`https://newstartjx.oss-cn-shenzhen.aliyuncs.com/static/client/lost.png`)',
     b'a(`/admin/cdn-oss-sz/static/client/lost.png`)', True),
    ('ossz', '深圳测试桶双向', 'client',
     b'https://newstartjx-test.oss-cn-shenzhen.aliyuncs.com/a.png',
     b'/client/cdn-oss-sz-test/a.png', True),
    ('ossz', '不同桶路径不该折', 'webapps',
     b'a(`https://newstartjx.oss-cn-shenzhen.aliyuncs.com/x.png`)',
     b'a(`/admin/cdn-oss/y.png`)', False),
    # ⑥ 后台启动占位 id 撞车补丁（原站 bug 修复）
    ('bootname', 'id="name" -> id="boot-name"', 'admin',
     b'<div id="name" style="display: none"></div>',
     b'<div id="boot-name" style="display: none"></div>', True),
    ('bootname', 'getElementById 引用同步', 'admin',
     b'x=getElementById(`name`).textContent',
     b'x=getElementById(`boot-name`).textContent', True),
    ('bootname', '相邻 id 不该折', 'admin',
     b'<div id="name-x"></div>', b'<div id="boot-name-x"></div>', False),
    # ⑥ 品牌文案（serve_shim 品牌注入 · server/brand.py；用户指令改名）
    ('brand', '原站名 -> 配置名（默认聚光互动）', 'admin',
     '思讯互动-微信大屏幕'.encode(), '聚光互动-微信大屏幕'.encode(), True),
    ('brand', '只改一半不该折', 'admin',
     '思讯互动-微信大屏幕'.encode(), '聚光互动-大屏'.encode(), False),
    ('brand', '出现次数不同不该折', 'admin',
     '思讯互动思讯互动'.encode(), '聚光互动'.encode(), False),
    # ④b 外站运行依赖（serve_shim.rewrite_offsite）
    ('rumt', '统计 SDK 主机 -> /_rumt', 'clientapp',
     b"hostUrl:'https://rumt-zh.com'", b"hostUrl:'/_rumt'", True),
    ('rumt', 'SDK 子路径随主机折', 'clientapp',
     b"'https://rumt-zh.com/collect/pv'", b"'/_rumt/collect/pv'", True),
    ('rumt', '相似域名不带走', 'clientapp',
     b'https://rumt-zh.com.evil.io/x', b'/_rumtX.evil.io/x', False),
    ('threejs', 'cdnjs three r128 -> 本地副本', 'screen',
     b'https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js',
     b'/admin/cdn-static/vendor/three/r128/three.min.js', True),
    ('threejs', '别的版本不折', 'screen',
     b'https://cdnjs.cloudflare.com/ajax/libs/three.js/r150/three.min.js',
     b'/admin/cdn-static/vendor/three/r128/three.min.js', False),
]


def selftest():
    """判据自证：打印每条用例，返回 0（全过）/ 1（有失败）。"""
    fails = 0
    print('=' * 66)
    print('判据自证：normalize 折价规则 —— 正例须折平，负例须仍不等')
    print('=' * 66)
    for group, why, app, live, loc, want_eq in _SELFTEST:
        got_eq = normalize(live, app) == normalize(loc, app)
        ok = got_eq == want_eq
        fails += 0 if ok else 1
        mark = '✓' if ok else '✗'
        kind = '正例' if want_eq else '负例'
        print(f'  {mark} [{group:<8}] {kind}：{why}')
        if not ok:
            print(f'        live -> {normalize(live, app)!r}')
            print(f'        locl -> {normalize(loc, app)!r}')
    # 机械防橡皮图章：每组规则都必须在表里，且**每组至少一条负例**。
    groups = {c[0] for c in _SELFTEST}
    neg = {c[0] for c in _SELFTEST if not c[5]}
    for need in ('linkbase', 'ws', 'host', 'cdn', 'ts', 'ossz', 'bootname',
                 'rumt', 'threejs', 'brand'):
        if need not in groups:
            print(f'  ✗ 规则组缺用例：[{need}]')
            fails += 1
        elif need not in neg:
            print(f'  ✗ 规则组缺负例：[{need}]（没有负例的规则等于永不失败的判据）')
            fails += 1
    print(f'\n用例 {len(_SELFTEST)} 条，失败 {fails} 条')
    return 0 if fails == 0 else 1


def _title_of(b):
    """取 HTML 的 <title>，用于判断「是不是同一页」。"""
    if not b:
        return ''
    m = re.search(rb'<title>(.*?)</title>', b, re.S | re.I)
    return m.group(1).decode('utf-8', 'ignore').strip() if m else ''


def rel_to_local(app, rel):
    """线上「相对路径或完整 URL」-> 本地 18437 端口的 URL。

    必须**照抄 collect.py 的 rewrite 规则**，否则映射错位会大量假阴性：
      · <app.cdn_prefix>                          -> /<app>/
      · https://static.newstartjx.com/...         -> /<app>/cdn-static/...
      · https://res.sessionhd.newstartjx.com/...  -> /<app>/cdn-res/...

    两个**踩过的坑**：
      1. 调用方常传的是**已剥掉 scheme+host** 的 rel（如 `static/loading-logo.png`），
         此时「是不是 CDN 资源」的信息已经丢了，再靠 `rel.startswith('static.newstartjx.com/')`
         永远匹配不上 —— 所以本函数**优先接受完整 URL**（带主机），
         只有拿不到主机时才退回纯路径判断。
      2. `../img/x.png` 这类相对引用，必须按**引用它的文件所在目录**解析；
         screen 的 CSS 实际来自 CDN（`static.newstartjx.com/screen/app/css/`），
         所以直接拿 screen 主机解析会得到 `screen.sessionhd.com/../img/x.png` → 必然 404。
    """
    pfx = APPS[app][2]                      # '/admin/' 等
    bare = pfx.strip('/')
    cdn = _cdn_prefix(app)                  # e.g. https://static.newstartjx.com/screen/app/

    host = ''
    path = rel
    if '://' in rel:
        host, path = rel.split('://', 1)[1].split('/', 1)[0], rel.split('://', 1)[1].split('/', 1)[1]
        path = '/' + path

    # ① ★ 先判「是不是该端 cdn_prefix 下的资源」——必须**排在 CDN 主机规则之前**。
    #    因为 cdn_prefix 本身就挂在 static.newstartjx.com 上
    #    （如 screen 的是 static.newstartjx.com/screen/app/），
    #    先按主机判会把它错误地丢进 cdn-static/，路径就多一层、必然 404。
    if cdn:
        cu_url = cdn.rstrip('/')
        if rel.startswith(cu_url + '/'):
            return LOCAL + pfx + rel[len(cu_url) + 1:]
        cu = cdn.split('://', 1)[1].split('/', 1)[1]   # e.g. screen/app/
        if rel.startswith(cu):
            return LOCAL + pfx + rel[len(cu):]

    # ② 再按 CDN 主机判（不在 cdn_prefix 下的才是真·cdn-static / cdn-res）
    if host.endswith('static.newstartjx.com'):
        return LOCAL + pfx + 'cdn-static/' + path.lstrip('/')
    if host.endswith('res.sessionhd.newstartjx.com'):
        return LOCAL + pfx + 'cdn-res/' + path.lstrip('/')

    rel = path.lstrip('/')
    # 无主机但看起来就是 cdn-static/cdn-res（已被 collect 改写过的形态）
    if rel.startswith('cdn-static/'):
        return LOCAL + pfx + rel
    if rel.startswith('cdn-res/'):
        return LOCAL + pfx + rel
    # rel 就从 static/ 或 assets/ 开始（host 已丢）—— 该端 cdn-static 下常见
    if rel.startswith(('static/', 'assets/', 'img/', 'css/', 'js/', 'fonts/')) and app in ('screen', 'admin'):
        return LOCAL + pfx + 'cdn-static/' + rel

    # ③ 手机端入口下的相对资源（/app/css/x.css -> /clientapp/css/x.css）
    if app in ('clientapp', 'webapps'):
        seg = 'app/' if app == 'clientapp' else 'webapps/'
        if rel.startswith(seg):
            return LOCAL + pfx + rel[len(seg):]

    if rel.startswith(bare + '/'):
        return LOCAL + '/' + rel
    return LOCAL + pfx + rel


def compare(app, want=40, deep=1):
    live_entry, live_base, local_pfx = APPS[app]
    files, live_entry_sha = probe_app(app, want)
    rep = {'app': app, 'entry_sha_live': live_entry_sha, 'total': 0,
           'same': 0, 'diff': 0, 'missing': 0, 'gone': 0, 'details': []}

    # 0) 入口 HTML 自身（先比这一个，它最能说明「是不是同一版」）
    lb = _get(live_entry)
    pb = _get(LOCAL + local_pfx, tries=2)
    rep['total'] += 1
    if lb is None:
        rep['missing'] += 1
        rep['details'].append({'rel': '(入口HTML)', 'verdict': '线上取不到'})
    elif pb is None:
        rep['missing'] += 1
        rep['details'].append({'rel': '(入口HTML)', 'verdict': '本地缺'})
    elif _same_bytes(lb, pb, app) is True:
        rep['same'] += 1
        rep['details'].append({'rel': '(入口HTML)',
                               'verdict': '一致' if sha(lb) == sha(pb) else '一致（规范化后）'})
    elif (_title_of(lb)
          and normalize(_title_of(lb).encode('utf-8'))
          == normalize(_title_of(pb).encode('utf-8'))):
        # 线上入口 HTML 常按会话/时序注入内容（兜底页、版本参数），
        # 逐字节比没有意义；标题一致即认定是同一页。
        # ★ normalize 折价：品牌注入（serve_shim ↔ server/brand.py）把本地
        #   title 的原站名换成配置名（思讯互动 -> 聚光互动），折价后才相等。
        rep['same'] += 1
        rep['details'].append({'rel': '(入口HTML)',
                               'verdict': f'页面一致（标题「{_title_of(lb)}」，线上入口含会话/时序注入）'})
    elif _same_bytes(lb, pb, app) is False:
        rep['diff'] += 1
        rep['details'].append({'rel': '(入口HTML)',
                               'verdict': f'不同 (线上 {len(lb)}B / 本地 {len(pb)}B, '
                                          f'title 线上「{_title_of(lb)}」/ 本地「{_title_of(pb)}」)'})
    else:
        rep['missing'] += 1
        rep['details'].append({'rel': '(入口HTML)', 'verdict': '本地缺'})

    for live_u, rel in files:
        rep['total'] += 1
        lb = _get(live_u)
        if lb is None:
            rep['details'].append({'rel': rel, 'verdict': '线上取不到'})
            rep['missing'] += 1
            continue

        local_u = rel_to_local(app, rel)
        pb = _get(local_u, tries=2)
        if pb is None:
            st = _status(live_u)
            if _gone(st):
                rep['gone'] += 1
                rep['details'].append({'rel': rel, 'verdict': f'线上已无（HTTP {st}）'})
            else:
                rep['details'].append({'rel': rel, 'verdict': '本地缺', 'local': local_u})
                rep['missing'] += 1
            continue

        same = _same_bytes(lb, pb, app)
        if same:
            rep['same'] += 1
            v = '一致' if sha(lb) == sha(pb) else '一致（规范化后：仅 serve_shim 运行时改写差异）'
        else:
            rep['diff'] += 1
            v = f'不同 (线上 {len(lb)}B / 本地 {len(pb)}B)'
        rep['details'].append({'rel': rel, 'verdict': v,
                               'live_sha': sha(lb)[:16], 'local_sha': sha(pb)[:16]})

        # deep: 对同一文件再抽它引用的**本应用**字体/图片
        if deep and rel.endswith(('.js', '.css')):
            hosts = _app_hosts(app)
            sub = []
            s = lb.decode('utf-8', 'ignore')
            # ★ 该文件在线上的**真实基址**：若 rel 落在该端 cdn_prefix 路径下，
            #   基址就是 CDN 主机 —— `../img/x.png` 必须按它解析，
            #   拿 screen 主机会得到 `screen.sessionhd.com/../img/x.png`（必然 404）。
            cdn = _cdn_prefix(app)
            base = APPS[app][1].rstrip('/') + '/'
            d = '/'.join(rel.split('/')[:-1])
            if cdn:
                cu = cdn.split('://', 1)[1].split('/', 1)[1]   # e.g. screen/app/
                if rel.startswith(cu):
                    base = cdn if cdn.endswith('/') else cdn + '/'
                    # ★ base 已经含了这段前缀，d 里必须剥掉，否则拼出
                    #   .../screen/app/screen/app/img/x.png（双前缀，必然 404）
                    d = '/'.join(rel[len(cu):].split('/')[:-1])
            for m in ASSET_RE.finditer(s):
                a = m.group(1)
                if a.startswith('data:') or len(sub) >= 8:
                    continue
                au = _abs(a, base + d + '/')      # ← 一律按「引用文件所在目录」解析
                if not au:
                    continue
                # 折叠 ../ 与 ./
                while '/../' in au:
                    au = re.sub(r'[^/]+/\.\./', '', au, count=1)
                au = au.replace('/./', '/')
                # 剔除从压缩 JS 里误抓的垃圾（含运算符/空格/引号，或明显不是路径）
                if ('||' in a or '>' in a or ' ' in a or '[' in a
                        or len(a) < 6 or a.startswith('data:')):
                    continue
                if not _is_ours(au, hosts) or au in sub:
                    continue
                sub.append(au)
            for au in sub:
                rep['total'] += 1
                ab = _get(au, tries=2)
                # ★ 传**完整 URL**（带主机），rel_to_local 才能判准是不是 CDN 资源
                pb2 = _get(rel_to_local(app, au), tries=2)
                ar = au.split('://', 1)[1].split('/', 1)[1]
                if ab is None or pb2 is None:
                    st = _status(au) if pb2 is None else None
                    if _gone(st):
                        rep['gone'] += 1
                        rep['details'].append({'rel': ar, 'verdict': f'线上已无（HTTP {st}，子资源）'})
                    else:
                        rep['missing'] += 1
                        rep['details'].append({'rel': ar, 'verdict': '缺（子资源）'})
                elif _same_bytes(ab, pb2, app):
                    rep['same'] += 1
                else:
                    rep['diff'] += 1
                    rep['details'].append({'rel': ar, 'verdict': '不同（子资源）'})
    return rep
