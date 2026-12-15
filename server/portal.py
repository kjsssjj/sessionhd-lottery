# -*- coding: utf-8 -*-
"""根路径入口页 —— 三个「世界」的同一份真相。

★ 为什么单独一个文件：`extra_routes.py` 已 5300 行，入口页是三套完整排版
  （手册索引 / 播控台 / 机场导视），塞进去会让那个文件失去可读性。
  本文件是**手写层**，不是生成物；`app.py` 由生成器输出，但 `extra_routes`
  是手写模块且已在生成器模板里接线，所以这里只需被 extra_routes 导入。

★ 三套世界共用同一份数据，切换只换渲染：`?v=manual|console|wayfinding`。
  无 JS 也能切（链接就是普通 href）；localStorage 只做「上次选择」的便利。
  默认 manual —— 手册索引的读法最省认知，其余两个是可选的外衣。

★ 数据全部实测，没有装饰性指标：
  - 「在位」= output/<端>/index.html 真的在盘上（删掉产物刷新就变红）。
  - 活动实况 = 只读打开 data/state.db 的聚合数；读不到就返回 None，
    页面写「—」并说明原因。首页不许因为 DB 被写锁或库为空而 500。
"""
import os
import sqlite3
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, 'data', 'state.db')

# 五端：(章号, 名称, 路由, 一句话, output 子目录, 快捷键)
ENDS = [
    ('01', '大屏端', '/screen/', '互动玩法 · 抽奖与游戏', 'screen', '1'),
    ('02', '后台管理', '/admin/', '活动配置 · 需登录态', 'admin', '2'),
    ('03', '手机端', '/client/', '扫码落地 · 嘉宾入口', 'client', '3'),
    ('04', '主应用', '/clientapp/', '嘉宾功能 · 签到与互动', 'clientapp', '4'),
    ('05', '游戏子应用', '/webapps/', '小游戏 · 独立 H5', 'webapps', '5'),
]

# 附录：大屏内的直达玩法（不是第六端，挂在 01 之下）
APPENDIX = ('A1', '红包雨', '/screen/index.html#/rain', '大屏直达 · 抽奖链路')

WORLDS = [
    ('manual', '手册索引'),
    ('console', '播控台'),
    ('wayfinding', '机场导视'),
]

WORLD_KEY = 'portal.world'


def _has(sub):
    return os.path.isfile(os.path.join(ROOT, 'output', sub, 'index.html'))


def ends():
    """返回带实测状态的五端列表。"""
    out = []
    for no, name, href, desc, sub, key in ENDS:
        out.append({
            'no': no, 'name': name, 'href': href, 'desc': desc,
            'sub': sub, 'key': key, 'ok': _has(sub),
        })
    no, name, href, desc = APPENDIX
    return out, {'no': no, 'name': name, 'href': href, 'desc': desc, 'ok': _has('screen')}


def live():
    """只读聚合数。任何失败都返回 None —— 由渲染层写「—」并说明。"""
    if not os.path.isfile(DB):
        return None
    t0 = time.time()
    try:
        # mode=ro：服务在跑，写锁可能存在；只读 + 1s 超时，超时就算了。
        c = sqlite3.connect('file:%s?mode=ro' % DB, uri=True, timeout=1)
        cur = c.cursor()
        guests = cur.execute('select count(*) from guest').fetchone()[0]
        acts = cur.execute('select count(distinct activityId) from guest').fetchone()[0]
        rounds = cur.execute('select count(*) from winning_round').fetchone()[0]
        live_rounds = cur.execute(
            "select count(*) from winning_round where status='o'").fetchone()[0]
        records = cur.execute('select count(*) from winning_record').fetchone()[0]
        prizes = cur.execute(
            'select count(*), coalesce(sum(num),0) from winning_prize').fetchone()
        last = cur.execute('select max(createTime) from guest').fetchone()[0]
        c.close()
    except Exception:
        return None
    if time.time() - t0 > 2.0:          # 读到很慢也算不可信，别拖慢首页
        return None
    return {
        'acts': acts, 'guests': guests,
        'rounds': rounds, 'live_rounds': live_rounds,
        'records': records,
        'prize_kinds': prizes[0], 'prize_units': prizes[1],
        'last': (last or '')[-8:-3],     # HH:MM
        'ms': int((time.time() - t0) * 1000),
    }


# ── 共用外壳：世界切换器 + 键盘 1–5 ────────────────────────────────
_SWITCH = """
<nav class="worlds" aria-label="切换排版世界">
  <span class="worlds-l">世界</span>%s
</nav>"""


def _switch(cur):
    parts = []
    for k, label in WORLDS:
        cls = ' class="on" aria-current="page"' if k == cur else ''
        parts.append('<a href="?v=%s"%s>%s</a>' % (k, cls, label))
    return _SWITCH % ''.join(parts)


_KEYS = """
<script>
(function(){
  var m={};
  document.querySelectorAll('[data-key]').forEach(function(e){m[e.dataset.key]=e.getAttribute('href');});
  document.addEventListener('keydown',function(e){
    if(e.metaKey||e.ctrlKey||e.altKey||e.repeat)return;
    var t=e.target.tagName;
    if(t==='INPUT'||t==='TEXTAREA'||t==='SELECT'||e.target.isContentEditable)return;
    if(m[e.key])location.href=m[e.key];
  });
  // 记住上次选择：仅在 URL 未显式带 ?v= 时跳一次，显式参数永远优先。
  try{
    var cur=document.body.dataset.world||'manual', sav=null;
    try{sav=localStorage.getItem('%s');}catch(e){}
    if(!/[?&]v=/.test(location.search)&&sav&&sav!==cur){
      location.replace('?v='+sav);
    }
    try{localStorage.setItem('%s',cur);}catch(e){}
  }catch(e){}
})();
</script>""" % (WORLD_KEY, WORLD_KEY)

# 三个世界共用的最小底座：重置 + 选择色 + 世界切换器（每个世界再覆盖自己的皮肤）
_BASE = """
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0}
a{color:inherit;text-decoration:none}
.worlds{display:inline-flex;align-items:center;gap:2px;font-size:11px}
.worlds-l{margin-right:8px;opacity:.55;letter-spacing:.14em}
.worlds a{padding:3px 9px}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{transition:none!important;animation:none!important}}
"""


# ══════════════════════════════════════════════════════════════════
# 世界一：技术手册索引页
#   1980s boxed-software 参考手册的目录：章号 + 引导点 + 书口标签。
#   材质是冷纸白与墨，唯一彩色是群青（章节色板），朱红只用于「缺页」。
#   运动纪律：打印机不吃缓动 —— 所有状态切换是 90ms 两帧阶跃。
# ══════════════════════════════════════════════════════════════════
def _manual(items, appx, lv, cur):
    rows = []
    for it in items:
        # 手册的目录行只该有一个终点：路由。状态退成路由后的「印次标记」，
        # 小一号、不占位 —— 它不该和路由抢行尾。
        st = ('<span class="st on" title="output/%s/index.html 在位">在位</span>'
              % it['sub'] if it['ok'] else
              '<span class="st off" title="output/%s/index.html 不存在">缺页</span>'
              % it['sub'])
        rows.append(
            '<li class="ch%s"><a href="%s" data-key="%s">'
            '<span class="no">%s</span>'
            '<span class="ttl">%s</span>'
            '<span class="dots" aria-hidden="true"></span>'
            '<span class="rt">%s</span>%s</a>'
            '<span class="note">%s</span></li>'
            % ('' if it['ok'] else ' is-missing', it['href'], it['key'],
               it['no'], it['name'], it['href'], st, it['desc']))

    a = appx
    appx_row = (
        '<li class="ch ch--sub%s"><a href="%s">'
        '<span class="no">%s</span>'
        '<span class="ttl">%s</span>'
        '<span class="dots" aria-hidden="true"></span>'
        '<span class="rt">%s</span>%s</a>'
        '<span class="note">%s</span></li>'
        % ('' if a['ok'] else ' is-missing', a['href'], a['no'], a['name'],
           a['href'],
           '<span class="st on">在位</span>' if a['ok']
           else '<span class="st off">缺页</span>', a['desc']))
    # A2 品牌设置（手写工具页，非复刻端）：改名/logo 存完即生效
    # （server/brand.py；用户指令 2026-12-09）。只挂在默认「手册索引」世界。
    appx_row += (
        '<li class="ch ch--sub"><a href="/admin/brand-settings.html">'
        '<span class="no">A2</span>'
        '<span class="ttl">品牌设置</span>'
        '<span class="dots" aria-hidden="true"></span>'
        '<span class="rt">/admin/brand-settings.html</span>'
        '<span class="st on">工具</span></a>'
        '<span class="note">改名 · logo 图片 · 即时生效</span></li>')

    if lv is None:
        imp = ('<span class="imp-warn">活动实况不可读</span> '
               '<span class="imp-q">data/state.db 只读打开失败（被占用或不存在）'
               '，不是页面错误</span>')
    else:
        rec = ('%d' % lv['records']) if lv['records'] else '0 <em>（尚未开奖）</em>'
        imp = (
            '活动 <b>%d</b> · 嘉宾 <b>%d</b> · 抽奖轮次 <b>%d</b>'
            '<span class="imp-x">（%d 已启动）</span> · 中奖记录 <b>%s</b>'
            ' · 奖品 <b>%d</b> 种 <b>%d</b> 份'
            ' <span class="imp-x">· 最近签到 %s · 读数 %s</span>'
            % (lv['acts'], lv['guests'], lv['rounds'], lv['live_rounds'],
               rec, lv['prize_kinds'], lv['prize_units'], lv['last'] or '—',
               ('%dms' % lv['ms']) if lv['ms'] else '&lt;1ms'))

    tabs = ''.join(
        '<a class="tab%s" href="%s" title="%s">%s</a>'
        % ('' if it['ok'] else ' is-missing', it['href'], it['name'], it['no'])
        for it in items)

    return """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>目录 · 站点复刻系统</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' fill='%231f3a93'/%3E%3Ctext x='16' y='23' font-size='18' font-family='monospace' fill='%23f2f2ef' text-anchor='middle'%3E01%3C/text%3E%3C/svg%3E">
<style>
:root{
  --paper:#f2f2ef; --ink:#191b1d; --mid:#5c5f63; --low:#8b8e92;
  --rule:#d4d5d1; --ultra:#1f3a93; --errata:#c0392b;
  --sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB",
         "Noto Sans CJK SC","Microsoft YaHei",sans-serif;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
}
""" + _BASE + """
html{color-scheme:light}
body{background:var(--paper);color:var(--ink);font:15px/1.6 var(--sans);
     -webkit-font-smoothing:antialiased;
     padding:0 clamp(20px,5vw,72px) 0 clamp(20px,5vw,72px)}
::selection{background:var(--ultra);color:var(--paper)}
.mono,code{font-family:var(--mono);font-variant-numeric:tabular-nums}

/* 报头：细线 + 刊名，右边是世界切换 */
.mast{display:flex;align-items:baseline;justify-content:space-between;
      gap:16px;flex-wrap:wrap;padding:18px 0 14px;
      border-bottom:1px solid var(--ink)}
.mast-t{font-size:12px;letter-spacing:.26em;color:var(--mid)}
.worlds{color:var(--low)}
.worlds a{color:var(--low);border:1px solid transparent}
.worlds a.on{color:var(--ink);border-color:var(--ink);background:transparent}

.book{max-width:760px;margin:0 auto;padding:clamp(28px,6vh,64px) 0 0}
/* 目录页的标题是小的 —— 手册不会为「目录」两个字排版大海报 */
h1{margin:0;font-size:13px;font-weight:500;letter-spacing:.42em;
   color:var(--ultra)}
.sub{margin:10px 0 0;font-size:13px;color:var(--mid)}
.sub .mono{color:var(--ink)}

/* 目录行：章号 · 标题 · 引导点 · 路由 · 状态 */
.toc{list-style:none;margin:clamp(28px,5vh,52px) 0 0;padding:0;
     border-top:1px solid var(--ink)}
.ch{border-bottom:1px solid var(--rule);position:relative}
.ch>a{display:flex;align-items:baseline;gap:14px;padding:22px 10px 6px;
      transition:background-color 90ms steps(2),color 90ms steps(2)}
.no{font-family:var(--mono);font-size:11px;letter-spacing:.1em;
    color:var(--ultra);flex:none;width:2.2em}
.ttl{font-size:clamp(22px,3.2vw,30px);font-weight:600;letter-spacing:-.02em;
     line-height:1.2;flex:none}
.dots{flex:1 1 24px;border-bottom:1px dotted var(--low);margin-bottom:7px;
      min-width:20px}
.rt{font-family:var(--mono);font-size:12px;color:var(--mid);flex:none}
/* 状态不占列宽：它是路由后的印次标记，不是第二个字段 */
.st{font-size:10.5px;letter-spacing:.12em;color:var(--mid);flex:none;
    margin-left:15px;white-space:nowrap}
.st.on::before{content:"▪";margin-right:6px;font-size:10px;
               vertical-align:1px;color:var(--ultra)}
.st.off{color:var(--errata)}
.st.off::before{content:"▫";margin-right:6px;font-size:10px;
                vertical-align:1px}
.ch.is-missing .rt{text-decoration:line-through;text-decoration-thickness:1px}
.note{display:block;margin:0 0 0 calc(2.2em + 14px);padding:0 10px 20px;
      font-size:12.5px;color:var(--low);letter-spacing:.02em;
      transition:color 90ms steps(2)}

/* 反白块：手册里 hover 是整行上墨，不是淡入 */
.ch>a:hover,.ch>a:focus-visible{background:var(--ultra);color:var(--paper);
      outline:none}
.ch>a:hover .no,.ch>a:hover .rt,.ch>a:hover .st,.ch>a:hover .dots,
.ch>a:focus-visible .no,.ch>a:focus-visible .rt,.ch>a:focus-visible .st,
.ch>a:focus-visible .dots{color:var(--paper);border-color:var(--paper)}
.ch>a:hover .st::before,.ch>a:focus-visible .st::before{color:var(--paper)}
.ch>a:hover+.note,.ch>a:focus-visible+.note{color:var(--ultra)}
.ch>a:focus-visible{outline:2px solid var(--ink);outline-offset:2px}

/* 附录：小一号的同一套语法 */
.appx{margin:clamp(30px,6vh,64px) 0 0}
.appx h2{margin:0 0 14px;font-size:11px;font-weight:500;letter-spacing:.22em;
         color:var(--mid)}
.ch--sub>a{padding-top:16px}
.ch--sub .ttl{font-size:17px;font-weight:500;color:var(--mid)}
.ch--sub:hover .ttl{color:var(--paper)}
.ch--sub .note{padding-bottom:16px}

/* 版权页位置放活动实况 —— 手册的「印数/版本」位 */
.impress{max-width:760px;margin:clamp(48px,9vh,110px) auto 0;
         border-top:1px solid var(--ink);padding:14px 0 40px;
         font-size:12px;line-height:1.9;color:var(--mid)}
.impress b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.impress em{font-style:normal;color:var(--errata)}
.imp-x{color:var(--low)}
.imp-warn{color:var(--errata)}
.imp-q{color:var(--low)}

/* 书口标签：手册装订处凸出的索引块，必须贴着版心右缘而不是视口 */
.edge{position:fixed;right:max(0px,calc(50vw - 430px));top:50%;
      transform:translateY(-50%);display:flex;flex-direction:column;
      gap:3px;z-index:5}
.tab{width:40px;height:34px;display:grid;place-items:center;
     background:var(--ultra);color:var(--paper);font-family:var(--mono);
     font-size:10px;letter-spacing:.08em;
     transform:translateX(5px);transition:transform 90ms steps(2)}
.tab:hover,.tab:focus-visible{transform:translateX(0);outline:none}
.tab.is-missing{background:var(--errata)}

@media (max-width:720px){
  .edge{display:none}
  /* 窄屏改两行式：章号跨两行，标题与路由各占一行，印次标记靠右跨行。
     旧写法把路由撑满一行、状态又被挤到下一行，中间一大片空白。 */
  .ch>a{display:grid;grid-template-columns:2.2em minmax(0,1fr) auto;
        column-gap:12px;row-gap:3px;align-items:baseline;
        grid-template-areas:"no ttl st" "no rt st";padding:16px 8px 4px}
  .no{grid-area:no;align-self:start;padding-top:7px;width:auto}
  .ttl{grid-area:ttl;font-size:21px}
  .dots{display:none}
  .rt{grid-area:rt;font-size:11.5px;overflow-wrap:anywhere}
  .st{grid-area:st;grid-row:1/3;margin-left:0;align-self:start;
      padding-top:6px;font-size:10px}
  .note{margin:0 0 0 calc(2.2em + 12px);padding:0 8px 16px;font-size:12px}
}
</style></head><body data-world="manual">
<header class="mast">
  <span class="mast-t">站点复刻系统</span>
  """ + _switch(cur) + """
</header>

<main class="book">
  <h1>目录</h1>
  <p class="sub">sessionhd.com · 五端复刻 · 本机
     <span class="mono">127.0.0.1:18437</span></p>

  <ol class="toc">
""" + ''.join(rows) + """
  </ol>

  <section class="appx">
    <h2>附录 · 大屏直达</h2>
    <ol class="toc">""" + appx_row + """</ol>
  </section>
</main>

<footer class="impress">""" + imp + """</footer>

<aside class="edge" aria-label="章节索引">""" + tabs + """</aside>
""" + _KEYS + """
</body></html>"""


# ══════════════════════════════════════════════════════════════════
# 世界二：播控台通道条
#   一个人站在控台前确认哪路信号活着。面板是冲压凹槽，左侧贴纸质
#   标签条，右侧是 LED 与 GO 键。没有推子 —— 推子位置只能是假的，
#   而「在位」只有两态，所以这里只有 LED。
# ══════════════════════════════════════════════════════════════════
def _console(items, appx, lv, cur):
    strips = []
    for it in items:
        ok = it['ok']
        led = ('<span class="led is-on" aria-hidden="true"></span>'
               if ok else '<span class="led is-off" aria-hidden="true"></span>')
        # 通道名必须在主体行里 —— 只挂在纸质标签条上时，主体行全是次要
        # 信息，视觉重心被挤到右侧（实测截图）。标签条只留设备编号。
        sig = ('<span class="sigbox is-on">在位</span>' if ok
               else '<span class="sigbox is-off">缺失</span>')
        go = ('<span class="go">GO</span>' if ok
              else '<span class="go is-dead">—</span>')
        strips.append("""
    <a class="ch%s" href="%s" data-key="%s">
      <span class="tape"><i class="hole" aria-hidden="true"></i>CH&nbsp;%s</span>
      <span class="body">
        %s
        <span class="nm">%s</span>
        <span class="rt">%s</span>
        <i class="rule" aria-hidden="true"></i>
        <span class="dsc">%s</span>
        %s
        %s
      </span>
    </a>""" % ('' if ok else ' is-missing', it['href'], it['key'],
               it['no'], led, it['name'], it['href'], it['desc'], sig, go))

    a = appx
    strips.append("""
    <a class="ch ch--sub%s" href="%s">
      <span class="tape"><i class="hole" aria-hidden="true"></i>%s</span>
      <span class="body">
        <span class="nm">%s</span>
        <span class="rt">%s</span>
        <i class="rule" aria-hidden="true"></i>
        <span class="dsc">%s</span>
        <span class="sigbox is-sub">01 附录</span>
        <span class="go">GO</span>
      </span>
    </a>""" % ('' if a['ok'] else ' is-missing', a['href'],
               a['no'], a['name'], a['href'], a['desc']))

    if lv is None:
        scr = ('<span class="lcd-x">NO DATA</span> 活动实况不可读 —— '
               'data/state.db 只读打开失败（被占用或不存在），设备侧无信号')
    else:
        scr = ('ACT <b>%d</b> &nbsp;·&nbsp; GUEST <b>%d</b> &nbsp;·&nbsp; '
               'ROUND <b>%d</b><span class="lcd-x"> · %d live</span>'
               ' &nbsp;·&nbsp; DRAW <b>%d</b>'
               ' &nbsp;·&nbsp; PRIZE <b>%d</b>×<b>%d</b>'
               ' &nbsp;·&nbsp; LAST <b>%s</b> &nbsp;·&nbsp; '
               '<span class="lcd-x">%s</span>'
               % (lv['acts'], lv['guests'], lv['rounds'], lv['live_rounds'],
                  lv['records'], lv['prize_kinds'], lv['prize_units'],
                  lv['last'] or '--:--',
                  ('%dms' % lv['ms']) if lv['ms'] else '&lt;1ms'))

    return """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PROGRAM · 站点复刻系统</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' fill='%2324262a'/%3E%3Ccircle cx='16' cy='16' r='5' fill='%23ffa62b'/%3E%3C/svg%3E">
<style>
:root{
  --case:#121316; --panel:#24262a; --panel-hi:#2d3034; --panel-lo:#1a1c1f;
  --silk:#cfd1cd; --dim:#8a8d8a; --dimmer:#5f6265;
  --amber:#ffa62b; --green:#57a05e; --red:#cf3a2e;
  --tape:#e4e0d5; --tape-ink:#2a2a26;
  --sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB",
         "Noto Sans CJK SC","Microsoft YaHei",sans-serif;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
}
""" + _BASE + """
html{color-scheme:dark}
body{background:var(--case);color:var(--silk);font:14px/1.5 var(--sans);
     -webkit-font-smoothing:antialiased;padding:clamp(16px,4vw,40px) 16px 48px}
::selection{background:var(--amber);color:#121316}
.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}

.panel{max-width:860px;margin:0 auto;background:linear-gradient(180deg,
       var(--panel-hi), var(--panel) 42%, var(--panel-lo));
       border:1px solid #0a0b0c;border-radius:5px;
       box-shadow:inset 0 1px 0 rgba(255,255,255,.07),
                  0 24px 60px -18px rgba(0,0,0,.9);
       padding:0 0 14px}
/* 顶栏：丝印字 + 电源灯 + 世界切换 */
.head{display:flex;align-items:center;gap:14px;flex-wrap:wrap;
      padding:12px 18px 11px;border-bottom:1px solid #0a0b0c;
      box-shadow:0 1px 0 rgba(255,255,255,.05)}
.pwr{width:8px;height:8px;border-radius:50%;background:var(--amber);
     box-shadow:0 0 6px rgba(255,166,43,.55);flex:none}
.tag{font-family:var(--mono);font-size:10.5px;letter-spacing:.28em;
     color:var(--dim)}
.head .rt{margin-left:auto}
.worlds{color:var(--dimmer);font-family:var(--mono);letter-spacing:.06em}
.worlds a{color:var(--dimmer);border:1px solid #33363a;border-radius:2px}
.worlds a.on{color:#121316;background:var(--amber);border-color:var(--amber)}

/* 通道条：面板上冲压出的凹槽 */
.ch{display:block;margin:12px 14px 0;border-radius:3px;
    background:linear-gradient(180deg,#1f2125,#24262a);
    box-shadow:inset 0 1px 3px rgba(0,0,0,.7),
               inset 0 -1px 0 rgba(255,255,255,.05);
    transition:box-shadow 90ms steps(2),background 90ms steps(2)}
.ch:hover,.ch:focus-visible{
    background:linear-gradient(180deg,#26292d,#2b2e33);
    box-shadow:inset 0 1px 3px rgba(0,0,0,.6),
               inset 0 -1px 0 rgba(255,255,255,.09),
               0 0 0 1px rgba(255,166,43,.35);
    outline:none}
.ch:focus-visible{box-shadow:inset 0 1px 3px rgba(0,0,0,.6),
               0 0 0 2px var(--amber)}

/* 纸质标签条：贴在凹槽上方，左端一个定位孔 */
.tape{display:flex;align-items:center;gap:8px;
      margin:0 0 0 10px;padding:3px 12px 3px 9px;
      width:max-content;max-width:calc(100% - 20px);
      background:var(--tape);color:var(--tape-ink);
      font-family:var(--mono);font-size:10.5px;letter-spacing:.1em;
      border-radius:1px;
      box-shadow:0 1px 2px rgba(0,0,0,.55),0 0 0 .5px rgba(0,0,0,.25);
      transform:translateY(-1px)}
.hole{width:5px;height:5px;border-radius:50%;flex:none;
      background:#b9b4a6;box-shadow:inset 0 1px 1px rgba(0,0,0,.5)}

.body{display:flex;align-items:center;gap:14px;padding:11px 16px 12px}
.led{width:9px;height:9px;border-radius:50%;flex:none;position:relative}
.led.is-on{background:radial-gradient(circle at 35% 30%,#9de5a6,var(--green));
           box-shadow:0 0 7px rgba(87,160,94,.55)}
.led.is-off{background:radial-gradient(circle at 35% 30%,#e08b82,var(--red));
            box-shadow:0 0 7px rgba(207,58,46,.5)}
/* 通道名是主体行的主标题 —— 大一号、高对比，其余字段都是它的注脚 */
.nm{font-size:17.5px;font-weight:600;letter-spacing:-.01em;flex:none}
.rule{flex:1 1 20px;height:1px;background:#33363b;min-width:16px}
.sigbox{flex:none;font-size:10.5px;letter-spacing:.16em;color:var(--dim);
        margin-left:8px}
.sigbox.is-on{color:#9ad3a1}
.sigbox.is-off{color:#e3948c}
.sigbox.is-sub{color:var(--dimmer);letter-spacing:.1em}
.rt{font-family:var(--mono);font-size:11.5px;color:var(--dim);flex:none;
    letter-spacing:.02em}
.dsc{font-size:12px;color:var(--dimmer);flex:none}
.go{flex:none;width:50px;height:32px;display:grid;place-items:center;
    background:linear-gradient(180deg,#33363b,#26282c);
    border:1px solid #0b0c0d;border-radius:2px;
    font-family:var(--mono);font-size:10.5px;letter-spacing:.16em;
    color:var(--dimmer);
    box-shadow:inset 0 1px 0 rgba(255,255,255,.1),0 1px 0 rgba(0,0,0,.7);
    transition:color 90ms steps(2),box-shadow 90ms steps(2)}
.ch:hover .go{color:var(--amber);
    box-shadow:inset 0 1px 0 rgba(255,255,255,.14),0 1px 0 rgba(0,0,0,.7),
               0 0 0 1px rgba(255,166,43,.5)}
.ch:hover .nm{color:#fff}
.ch:hover .rt{color:var(--silk)}
.ch:hover .dsc{color:var(--dim)}
.go.is-dead{color:#4a4d50}
.ch.is-missing .rt{text-decoration:line-through;text-decoration-thickness:1px}
.ch.is-missing .tape{background:#d8d3c6;color:#6a6a63}

/* 附录条：小一号 */
.ch--sub{margin-top:6px}
.ch--sub .tape{font-size:10px;opacity:.92}
.ch--sub .body{padding:10px 16px 11px}

/* 底部 LCD：内凹的绿字屏，显示活动实况 */
.screen{margin:14px 14px 0;padding:12px 14px;
        background:#0a0c0a;border:1px solid #000;border-radius:2px;
        box-shadow:inset 0 2px 7px rgba(0,0,0,.9);
        font-family:var(--mono);font-size:11px;line-height:1.9;color:#8fd39a;
        letter-spacing:.04em;overflow-wrap:anywhere}
.screen b{color:#c8f0cc;font-weight:500;
          font-variant-numeric:tabular-nums}
.lcd-x{color:#4c7a53}
.lcd-x:first-child{color:#e0a06a}

/* 机箱螺丝：四角各一枚 */
.screw{position:absolute;width:7px;height:7px;border-radius:50%;
       background:radial-gradient(circle at 40% 35%,#3a3d41,#151618);
       box-shadow:inset 0 0 1px rgba(0,0,0,.9),0 1px 0 rgba(255,255,255,.06)}
.panel{position:relative}
.screw.tl{left:8px;top:8px}.screw.tr{right:8px;top:8px}
.screw.bl{left:8px;bottom:8px}.screw.br{right:8px;bottom:8px}

@media (max-width:680px){
  /* 窄屏三行：灯+名+GO / 路由+状态 / 描述。不允许再往下掉第四行。 */
  .body{display:grid;column-gap:9px;row-gap:3px;align-items:baseline;
        grid-template-columns:auto minmax(0,1fr) auto;
        grid-template-areas:"led nm go" "rt rt sig" "dsc dsc dsc";
        padding:10px 12px 11px}
  .led{grid-area:led;align-self:center}
  .nm{grid-area:nm;font-size:16px}
  .rt{grid-area:rt;padding-left:18px;font-size:11px;
      overflow-wrap:anywhere}
  .rule{display:none}
  .go{grid-area:go;width:42px;height:27px;align-self:center}
  .dsc{grid-area:dsc;padding-left:18px;font-size:11.5px}
  .sigbox{grid-area:sig;margin-left:0;text-align:right;font-size:10px}
  .tape{font-size:10px}
}
</style></head><body data-world="console">
<div class="panel">
  <i class="screw tl"></i><i class="screw tr"></i>
  <i class="screw bl"></i><i class="screw br"></i>
  <div class="head">
    <span class="pwr" aria-hidden="true"></span>
    <span class="tag">PROGRAM</span>
    <span class="tag" style="letter-spacing:.1em;color:var(--dimmer)">
      五端 · 5 通道</span>
    <span class="rt">""" + _switch(cur) + """</span>
  </div>
""" + ''.join(strips) + """
  <div class="screen">""" + scr + """</div>
</div>
""" + _KEYS + """
</body></html>"""


# ══════════════════════════════════════════════════════════════════
# 世界三：机场导视
#   饱和黄横幅挂在黑空间里，黑色人文无衬线，箭头锁在它所指向的边。
#   「缺页」的横幅没有箭头 —— 没有箭头就没有路，这比写「缺失」更物理。
# ══════════════════════════════════════════════════════════════════
_ARROW = ('<svg class="arw" viewBox="0 0 44 16" aria-hidden="true">'
          '<path d="M1 8h36M30 2.2L37.4 8 30 13.8" fill="none" '
          'stroke="currentColor" stroke-width="2.6" stroke-linecap="square"/>'
          '</svg>')


def _wayfinding(items, appx, lv, cur):
    bands = []
    for it in items:
        ok = it['ok']
        side = ('<i class="side is-on" aria-hidden="true"></i>' if ok
                else '<i class="side is-off" aria-hidden="true"></i>')
        seal = ('' if ok else '<span class="seal">缺页 · 无此路</span>')
        bands.append("""
  <a class="band%s" href="%s" data-key="%s">
    %s%s
    <span class="gate">%s</span>
    <span class="txt">
      <span class="nm">%s</span>
      <span class="ds">%s</span>
    </span>
    <span class="lead">
      <span class="code">%s</span>
      %s
    </span>
  </a>""" % ('' if ok else ' is-missing', it['href'], it['key'],
               side, seal, it['no'], it['name'], it['desc'], it['href'],
               _ARROW if ok else ''))

    a = appx
    bands.append("""
  <a class="band band--sub%s" href="%s">
    %s
    <span class="gate">%s</span>
    <span class="txt"><span class="nm">%s</span>
      <span class="ds">%s</span></span>
    <span class="lead"><span class="code">%s</span>%s</span>
  </a>""" % ('' if a['ok'] else ' is-missing', a['href'],
               '<i class="side is-sub" aria-hidden="true"></i>',
               a['no'], a['name'], a['desc'], a['href'],
               _ARROW if a['ok'] else ''))

    if lv is None:
        dep = ('<span class="dep-x">实况不可读</span>'
               'data/state.db 只读打开失败（被占用或不存在）—— 不是页面故障')
    else:
        dep = ('活动 <b>%d</b> 　嘉宾 <b>%d</b> 　轮次 <b>%d</b>'
               '<span class="dep-x">（%d 已启动）</span>'
               ' 　中奖记录 <b>%d</b> 　奖品 <b>%d</b> 种 <b>%d</b> 份'
               ' 　最近签到 <b>%s</b>'
               % (lv['acts'], lv['guests'], lv['rounds'], lv['live_rounds'],
                  lv['records'], lv['prize_kinds'], lv['prize_units'],
                  lv['last'] or '--:--'))

    return """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>五端导视 · 站点复刻系统</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' fill='%23ffd400'/%3E%3C/svg%3E">
<style>
:root{
  --y:#ffd400; --k:#111214; --void:#0c0d0e;
  --sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB",
         "Noto Sans CJK SC","Microsoft YaHei",sans-serif;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
}
""" + _BASE + """
html{color-scheme:dark}
body{background:var(--void);color:var(--y);font:15px/1.5 var(--sans);
     -webkit-font-smoothing:antialiased;
     padding:clamp(18px,4vw,44px) clamp(14px,4vw,44px) 56px}
::selection{background:var(--y);color:var(--k)}
.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}

/* 黑空间里的顶部标识条 */
.top{max-width:1060px;margin:0 auto 14px;display:flex;align-items:baseline;
     justify-content:space-between;gap:14px;flex-wrap:wrap;
     font-size:11px;letter-spacing:.24em;color:#8c8a7a}
.top .worlds{color:#6b6a5e;letter-spacing:.04em}
.top .worlds a{color:#6b6a5e;border:1px solid #3a3a32}
.top .worlds a.on{color:var(--k);background:var(--y);border-color:var(--y)}

.stack{max-width:1060px;margin:0 auto;display:flex;flex-direction:column;
       gap:9px}

/* 横幅：饱和黄面板，带左侧状态边 */
.band{position:relative;display:flex;align-items:center;gap:clamp(14px,3vw,32px);
      background:var(--y);color:var(--k);padding:clamp(16px,2.6vw,24px)
      clamp(18px,3vw,30px) clamp(18px,3vw,30px) clamp(22px,3.4vw,34px);
      transition:transform 90ms steps(2),box-shadow 90ms steps(2)}
.band:hover,.band:focus-visible{transform:translateX(7px);
      box-shadow:-7px 0 0 rgba(255,212,0,.22);outline:none}
.band:focus-visible{outline:2px solid #fff;outline-offset:2px}
.side{position:absolute;left:0;top:0;bottom:0;width:6px}
.side.is-on{background:#157f34}
.side.is-off{background:#a3231a}
.side.is-sub{background:rgba(17,18,20,.35)}

/* 闸口号：纪念碑尺度 */
.gate{font-family:var(--mono);font-size:clamp(38px,7vw,66px);font-weight:700;
      line-height:.82;letter-spacing:-.05em;flex:none;
      font-variant-numeric:tabular-nums;min-width:1.6em}
.txt{display:flex;flex-direction:column;gap:5px;min-width:0;flex:1 1 auto}
.nm{font-size:clamp(22px,3.2vw,33px);font-weight:700;letter-spacing:-.015em;
    line-height:1.1}
.ds{font-size:clamp(12px,1.5vw,14.5px);color:rgba(17,18,20,.72);
    letter-spacing:.01em}

/* 右侧：黑底黄字的登机口牌 + 箭头（箭头锁右边缘） */
.lead{display:flex;align-items:center;gap:14px;flex:none;margin-left:auto}
.code{font-family:var(--mono);font-size:12px;padding:4px 10px;
      background:var(--k);color:var(--y);letter-spacing:.03em;
      white-space:nowrap}
/* 箭头不做动画：整条横幅已经 translateX 表示「往这边走」，
   再拉长箭头是三重表达，而且动 width 会触发 layout thrash。 */
.arw{width:clamp(30px,4vw,44px);height:16px;color:var(--k);flex:none}

/* 缺页：整块牌子失光、没有箭头、贴一张封条 */
.band.is-missing{background:#c9c08f}
.band.is-missing .gate,.band.is-missing .nm{color:rgba(17,18,20,.55)}
.band.is-missing .code{background:transparent;color:rgba(17,18,20,.55);
      text-decoration:line-through}
.seal{position:absolute;right:0;top:0;padding:3px 9px;
      background:#a3231a;color:#fff;font-size:10.5px;letter-spacing:.16em}

/* 附录横幅：高度减半，仍同一套语法 */
.band--sub{padding-top:11px;padding-bottom:11px;background:#e8c400}
.band--sub .gate{font-size:clamp(20px,3vw,26px);min-width:1.9em}
.band--sub .nm{font-size:clamp(15px,2vw,18px);font-weight:600}
.band--sub .ds{font-size:11.5px}

/* 底部航班动态条 */
.dep{max-width:1060px;margin:20px auto 0;border-top:1px solid #3a3a32;
     padding-top:13px;font-size:12px;line-height:2;color:#8c8a7a}
.dep b{color:var(--y);font-weight:500;font-variant-numeric:tabular-nums}
.dep-x{color:#5f5e54;font-size:11px}
.dep-x:first-child{color:#a3231a}

@media (max-width:720px){
  .band{flex-wrap:wrap;row-gap:10px;padding:14px 14px 14px 18px}
  .gate{min-width:auto}
  .txt{flex:1 1 60%}
  .lead{width:100%;margin-left:0;justify-content:space-between}
  .ds{font-size:11.5px}
  .seal{position:static;align-self:flex-start}
}
</style></head><body data-world="wayfinding">
<div class="top">
  <span>站点复刻系统 · 五端导视</span>
  """ + _switch(cur) + """
</div>

<div class="stack">
""" + ''.join(bands) + """
</div>

<div class="dep">""" + dep + """</div>
""" + _KEYS + """
</body></html>"""


# ══════════════════════════════════════════════════════════════════
# 分发
# ══════════════════════════════════════════════════════════════════
_RENDERERS = {'manual': _manual, 'console': _console, 'wayfinding': _wayfinding}


def render(v=None):
    """v 只认三个值，其余一律回 manual —— 不因为错参数 404。"""
    cur = v if v in _RENDERERS else 'manual'
    items, appx = ends()
    return _RENDERERS[cur](items, appx, live(), cur)
