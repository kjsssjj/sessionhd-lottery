"""旧版单世界入口页（深色五端通道列表）—— 死代码存档，不注册（唯一实现）。

能力 / 判据 / 反例
------------------
能力：无（历史实现）。现行 `/` 入口页由 portal.render 输出三套世界；
      本文件是旧版单世界页的原样存档，只为「想回滚时实现还在」。
判据：`grep -rn render_legacy_index server/` 只有本文件定义；app.url_map
      无对应 endpoint（迁前后 url_map diff=0）；本文件可独立 import 并
      渲染出 HTML（只读 output/ 判断灯，无副作用）。
反例：若哪天重新注册它，`/` 会退回旧版单世界列表 —— 与 portal 的三世界
      入口（?v=manual|console|wayfinding）冲突；若删掉本文件，回滚旧版时
      实现已丢（这正是当初「保留可回滚，不再注册」的原意）。

来源：从 extra_routes.register() 闭包迁出（2026-12-06，E4 能力沉淀，刀 10）。
回滚用法：extra_routes 里 `from legacy_index import render_legacy_index`，
把 extra_index 的实现换成它即可（同名参数无）。
"""
import os

from flask import Response

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def render_legacy_index():
    """旧版单世界入口页（深色通道列表）。保留可回滚，不再注册。"""
    from flask import Response
    _root = ROOT

    # 每个入口的状态是**实测**：output/<端>/index.html 在不在盘上。
    # 所以删掉某个产物再刷新，那盏灯会真的变红 —— 不是装饰。
    # (端名, 链接, 说明, output 子目录, 快捷键, 是否次级入口)
    items = [
        ('大屏端', '/screen/', '互动玩法 · 抽奖与游戏', 'screen', '1', False),
        ('红包雨', '/screen/index.html#/rain', '大屏直达 · 抽奖链路', 'screen', '', True),
        ('后台管理', '/admin/', '活动配置 · 需登录态', 'admin', '2', False),
        ('手机端', '/client/', '扫码落地', 'client', '3', False),
        ('主应用', '/clientapp/', '嘉宾功能', 'clientapp', '4', False),
        ('游戏子应用', '/webapps/', '小游戏', 'webapps', '5', False),
    ]

    def _has(d):
        return os.path.isfile(os.path.join(_root, 'output', d, 'index.html'))

    rows = []
    for name, href, desc, d, key, sub in items:
        ok = _has(d)
        miss = '' if ok else '<em class="miss">产物缺失</em>'
        keycell = '' if sub else '<kbd>%s</kbd>' % key
        rows.append(
            '<li class="end%s" data-ok="%d"><a href="%s">'
            '<span class="led" aria-hidden="true"></span>'
            '<span class="name">%s</span>'
            '<span class="path mono">%s</span>'
            '<span class="desc">%s%s</span>'
            '<span class="key">%s</span>'
            '<span class="go" aria-hidden="true">→</span>'
            '</a></li>'
            % (' end--sub' if sub else '', 1 if ok else 0, href,
               name, href, desc, miss, keycell))

    ok_n = sum(1 for it in items if not it[5] and _has(it[3]))
    total = sum(1 for it in items if not it[5])

    html = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>站点复刻系统 · SessionHD</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%230A0A0B'/%3E%3Ccircle cx='16' cy='16' r='5' fill='%236FBFA2'/%3E%3C/svg%3E">
<style>
*,*::before,*::after{box-sizing:border-box}
:root{--bg:#0a0a0b;--line:rgba(255,255,255,.075);--line-2:rgba(255,255,255,.14);
  --fg:#ececee;--mid:#a0a0a8;--low:#7a7a83;--accent:#6fbfa2;--bad:#e5484d;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC","Microsoft YaHei",sans-serif}
html{color-scheme:dark;-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 var(--sans);
 -webkit-font-smoothing:antialiased}
::selection{background:rgba(111,191,162,.26);color:#fff}
.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}

/* 顶栏：设备铭牌 —— 左状态、右来源 */
.rail{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;
  gap:10px 28px;min-height:54px;padding:12px clamp(20px,4vw,48px);
  border-bottom:1px solid var(--line);font-size:12px;color:var(--low)}
.status{display:inline-flex;align-items:center;gap:9px;color:var(--mid)}
.status .mono{font-size:12px;color:var(--low);border-left:1px solid #35353c;
          padding-left:12px;margin-left:4px}
.tag{font-size:12px;letter-spacing:.06em;color:var(--low)}

.led{width:7px;height:7px;border-radius:50%;background:rgba(111,191,162,.42);
 flex:none;transition:background .18s,box-shadow .18s}
.led--live{background:var(--accent);box-shadow:0 0 0 3px rgba(111,191,162,.12);
       animation:breathe 4s ease-in-out infinite}
@keyframes breathe{0%,100%{opacity:1}50%{opacity:.55}}

main{max-width:1160px;margin:0 auto;display:grid;
 grid-template-columns:minmax(0,336px) minmax(0,1fr);
 column-gap:clamp(40px,6vw,84px);row-gap:44px;align-items:start;
 align-content:center;min-height:calc(100svh - 55px);
 padding:clamp(40px,7vh,76px) clamp(20px,4vw,48px) clamp(56px,9vh,100px)}

h1{margin:0;font-size:clamp(32px,3.5vw,44px);font-weight:600;
   letter-spacing:-.035em;line-height:1.16;text-wrap:balance}
.lead{margin:16px 0 0;font-size:14px;line-height:1.75;color:var(--mid);max-width:30ch}

.meta{margin:34px 0 0;padding:0;border-top:1px solid var(--line-2)}
.meta div{display:flex;justify-content:space-between;align-items:baseline;gap:20px;
      padding:10px 0;border-bottom:1px solid var(--line);font-size:12px}
.meta dt{color:var(--low)}
.meta dd{margin:0;color:var(--mid);font-family:var(--mono);font-size:11.5px;
     font-variant-numeric:tabular-nums;text-align:right}
.meta b{font-weight:500;color:var(--fg)}

.note{margin:26px 0 0;font-size:12px;line-height:1.9;color:var(--low);max-width:38ch}
.note kbd{font-family:var(--mono);font-size:11px;color:var(--mid);
      border:1px solid #2a2a30;border-radius:3px;padding:0 4px}
.note .mono{color:var(--mid);font-size:12px}

/* 五端索引：一条一条的通道，不是卡片 */
.ends{list-style:none;margin:8px 0 0;padding:0}
.ends li{border-bottom:1px solid var(--line)}
.ends li:first-child{border-top:1px solid var(--line-2)}
.ends a{display:grid;align-items:center;column-gap:16px;
    grid-template-columns:7px 104px minmax(0,1fr) auto 22px 14px;
    padding:31px 14px;text-decoration:none;color:inherit;
    transition:background .18s cubic-bezier(.22,1,.36,1)}
.ends a:hover,.ends a:focus-visible{background:#121214}
.ends a:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.name{font-size:19px;font-weight:500;letter-spacing:-.015em}
.path{font-size:12.5px;color:var(--low);overflow-wrap:anywhere;transition:color .18s}
.desc{font-size:12px;color:var(--low);white-space:nowrap;justify-self:end;
  text-align:right}
.key{justify-self:end}
kbd{display:inline-block;font-family:var(--mono);font-size:11px;line-height:1.6;
color:var(--low);border:1px solid #26262b;border-radius:4px;padding:0 5px;
transition:color .18s,border-color .18s}
.go{font-size:14px;color:var(--accent);opacity:0;transform:translateX(-4px);
transition:opacity .18s,transform .18s}
.ends a:hover .name{color:#fff}
.ends a:hover .path{color:var(--mid)}
.ends a:hover .go{opacity:1;transform:none}
.ends a:hover kbd{color:var(--mid);border-color:#3a3a41}
.ends a:hover .led{background:var(--accent);box-shadow:0 0 0 3px rgba(111,191,162,.10)}

/* 次级入口：大屏内的直达玩法，用连接线挂到上一行 */
.end--sub a{position:relative;padding:19px 14px 19px 46px}
.end--sub a::before{content:"";position:absolute;left:21px;top:0;height:50%;
                width:1px;background:var(--line-2)}
.end--sub a::after{content:"";position:absolute;left:21px;top:50%;
               width:13px;height:1px;background:var(--line-2)}
.end--sub .led{visibility:hidden}
.end--sub .name{font-size:14px;font-weight:450;color:var(--mid)}
.end--sub .path{font-size:12px}
.end--sub .desc{font-size:12px}

/* 产物缺失：灯变红并写明，不静默 */
.end[data-ok="0"] .led{background:var(--bad);box-shadow:0 0 0 3px rgba(229,72,77,.14)}
.miss{font-style:normal;color:var(--bad);margin-left:7px}

@keyframes arrive{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.rail{animation:arrive .5s cubic-bezier(.22,1,.36,1) both}
header{animation:arrive .55s .05s cubic-bezier(.22,1,.36,1) both}
nav{animation:arrive .55s .12s cubic-bezier(.22,1,.36,1) both}

@media (max-width:920px){
  main{grid-template-columns:1fr;row-gap:40px}
  .lead,.note{max-width:none}
}
@media (max-width:620px){
  .ends a{grid-template-columns:7px minmax(0,1fr) 14px;
      grid-template-areas:"led name go" "led path go" "led desc go";
      row-gap:3px;padding:20px 6px}
  .led{grid-area:led;align-self:start;margin-top:8px}
  .name{grid-area:name}
  .path{grid-area:path}
  .desc{grid-area:desc;white-space:normal;justify-self:start;text-align:left}
  .key{display:none}
  .go{grid-area:go;opacity:1;transform:none}
  .tag{display:none}
  .end--sub a{padding-left:30px}
  .end--sub a::before,.end--sub a::after{display:none}
}
@media (hover:none){
  #keys{display:none}
}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{animation:none!important;transition:none!important}
}
</style>
</head>
<body>
<div class="rail">
  <span class="status">
<span class="led led--live" aria-hidden="true"></span>运行中
<span class="mono">127.0.0.1:18437</span>
  </span>
  <span class="tag">sessionhd.com · 本地复刻</span>
</div>
<main>
<header>
  <h1>站点复刻系统</h1>
  <p class="lead">sessionhd.com 的五个端，在本机等价运行。点开即用。</p>
  <dl class="meta">
<div><dt>端口</dt><dd>18437</dd></div>
<div><dt>产物</dt><dd><b>{{OK}} / {{TOTAL}}</b> 在位</dd></div>
<div><dt>数据</dt><dd>data/ · 不入 git</dd></div>
  </dl>
  <p class="note">五个端是复刻产物，行为以原站为准，不在此改设计。
后台需登录态；无会话时会提示「加载失败」，属正常。
<span id="keys" hidden>按 <kbd>1</kbd>–<kbd>5</kbd> 直达。</span>
玩法直连 <span class="mono">/screen/index.html#/&lt;玩法&gt;</span></p>
</header>
<nav aria-label="五端入口">
  <ul class="ends">
{{ROWS}}
  </ul>
</nav>
</main>
<script>
(function () {
  var map = {}, ks = document.querySelectorAll('.ends kbd');
  for (var i = 0; i < ks.length; i++) {
map[ks[i].textContent] = ks[i].closest('a').href;
  }
  document.addEventListener('keydown', function (e) {
if (e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
var t = e.target.tagName;
if (t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT' || e.target.isContentEditable) return;
var href = map[e.key];
if (href) location.href = href;
  });
  var n = document.getElementById('keys');
  // 快捷键只在有真键盘的设备上提示，触屏不骗人。
  if (n && window.matchMedia && matchMedia('(hover:hover) and (pointer:fine)').matches) n.hidden = false;
})();
</script>
</body>
</html>"""
    html = (html.replace('{{ROWS}}', ''.join(rows))
                .replace('{{OK}}', str(ok_n))
                .replace('{{TOTAL}}', str(total)))
    # 入口页不发强缓存：改完必须立刻可见，别让旧版停在浏览器里。
    return Response(html, mimetype='text/html; charset=utf-8',
                    headers={'Cache-Control': 'no-store, must-revalidate'})
