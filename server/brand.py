"""brand.py — 品牌配置（名称/域名/logo 槽位）与运行时注入（2026-12-09）。

用户指令：「思讯互动改一个名称，网站改一改，以及后台可以配置logo名称图片」。

能力
----
① 持久化：data/brand.json 存 {name_cn, name_en, domain, copyright,
   logo_square, logo_bar}；缺文件自动回默认「聚光互动 SPOTLIGHT」。
   load() 带 mtime 缓存 —— 改文件/存配置即时生效，无需重启服务。
② 注入：serve_shim.after_request 改写链末尾调用 inject() —— HTML/JS 文本
   里原站品牌名「思讯互动」替换为配置名；槽位配置了自定义 logo 时，把
   13 个内置 logo 的引用路径替换为自定义 URL。**磁盘存档保持原站字节**
   （A13 送达判据口径不变；A6 视觉判据由引擎 normalize 的品牌折价对应）。
③ 管理面（本文件注册，extra_routes 挂载 —— 重新生成不丢）：
     GET  /brand/setting              读配置（明文 JSON）
     POST /brand/setting              存配置（明文 JSON；校验见下）
     POST /brand/logo                 上传 logo（multipart：file + slot，
                                      落 data/uploads/brand/，回 /uploads/ URL）
     GET  /admin/brand-settings.html  配置页（自包含 HTML，断网可用）
   配置页存完即生效（下一次页面请求就是新品牌）。

判据（scripts/verify_all.py A15）
--------------------------------
正向：五端入口 HTML 送达字节不含原站名、admin title 含配置名；
      POST 改名 -> 下一次请求立即变化（运行时生效）；POST 恢复 -> 复原。
负向：POST name_cn 为空 / 等于原站名「思讯互动」-> 400（防注入循环）；
      logo 槽位非 /uploads/ 前缀 -> 400（槽位只收本地上传图）。
反例：GET /brand/setting 404 -> 红（API 没挂上）；改名不生效 -> 红（注入
      没挂链尾或缓存没失效）；磁盘文件被改名改写 -> A13 字节判据红。

logo 槽位（与 scripts/build_brand.py 的 13 个 png 对齐；按 URL 路径后缀
匹配，跨端通用 —— admin 的 /admin/cdn-static/logo/x.png 与 screen 的
/screen/cdn-static/static/loading-logo.png 各自命中）
------------------------------------------------------------------------
logo_square（方形徽章）: logo/login.png · logo/nav-bar.png ·
    logo/nav-wedding.png · static/customer/webapp/logo.png ·
    static/image/hudong_icon/logo.png · static/loading-logo.png
logo_bar（横版字标）  : logo/login-bar.png · logo/login-wedding.png ·
    logo/logo-bar.png · logo/logo-wedding.png ·
    static/screen/webapp/copyright-logo.png · website/designer/img/logo.png
（copyright-logo 在 admin/screen 两端各有一份，同一后缀同时命中 ——
这是有意的：用户一张自定义图替换全端。默认主题与婚礼主题同理。）
"""
import json
import os
import re
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRAND_FILE = os.path.join(ROOT, 'data', 'brand.json')
UPLOAD_ROOT = os.path.join(ROOT, 'data', 'uploads')

# 默认品牌（用户指令 2026-12-09 定名；logo 字标同步在 build_brand.py）
DEFAULTS = {
    'name_cn': '聚光互动',
    'name_en': 'SPOTLIGHT',
    'domain': 'SPOTLIGHT.CN',
    'copyright': 'WWW.SPOTLIGHT.CN',
    'logo_square': '',
    'logo_bar': '',
}

# 磁盘存档里的原站品牌名（发送时替换为配置名）。英文词标（SESSIONHD.COM
# 大写）不存在于 JS/HTML —— 只在图片内嵌，故无需文本替换；小写
# sessionhd.com 268 处全是 URL，不动。
ORIGIN_NAMES = ('思讯互动',)

# logo 槽位 -> 内置资产 URL 路径后缀（长后缀先替换，见 inject()）
SLOT_SUFFIXES = {
    'logo_square': (
        'logo/login.png', 'logo/nav-bar.png', 'logo/nav-wedding.png',
        'static/customer/webapp/logo.png', 'static/image/hudong_icon/logo.png',
        'static/loading-logo.png',
    ),
    'logo_bar': (
        'logo/login-bar.png', 'logo/login-wedding.png',
        'logo/logo-bar.png', 'logo/logo-wedding.png',
        'static/screen/webapp/copyright-logo.png',
        'website/designer/img/logo.png',
    ),
}

_CACHE = {'mtime': None, 'cfg': None}


def load():
    """读当前品牌配置（mtime 缓存；坏文件/缺字段回默认，永不抛异常）。"""
    try:
        st = os.stat(BRAND_FILE)
    except OSError:
        return dict(DEFAULTS)
    if _CACHE['mtime'] != st.st_mtime or _CACHE['cfg'] is None:
        cfg = {}
        try:
            obj = json.load(open(BRAND_FILE, encoding='utf-8'))
            if isinstance(obj, dict):
                cfg = {k: v for k, v in obj.items()
                       if k in DEFAULTS and isinstance(v, str)}
        except Exception:
            cfg = {}
        merged = dict(DEFAULTS)
        merged.update(cfg)
        _CACHE.update(mtime=st.st_mtime, cfg=merged)
    return dict(_CACHE['cfg'])


def save(cfg):
    """原子写 data/brand.json（tmp + os.replace），并让下一次 load 重新读。"""
    os.makedirs(os.path.dirname(BRAND_FILE), exist_ok=True)
    clean = {k: (cfg.get(k) if isinstance(cfg.get(k), str) else DEFAULTS[k])
             for k in DEFAULTS}
    tmp = BRAND_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(clean, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, BRAND_FILE)
    _CACHE.update(mtime=None, cfg=None)


def inject(s):
    """发送时品牌注入（str -> str）。serve_shim 改写链末尾调用。

    ① 文本：原站名 -> 配置名（等字节替换：4 中文字，UTF-8 各 12 字节，
       长度敏感逻辑不受影响 —— 但仍按通用替换处理）。
    ② logo：槽位有自定义 URL 时，把该槽位的内置引用（可带跨端路径前缀）
       整段替换为自定义 URL。默认槽位为空 -> 不动（用 build_brand 内置新图）。
    """
    if not s:
        return s
    cfg = load()
    name = (cfg.get('name_cn') or '').strip()
    if name and name not in ORIGIN_NAMES:
        for old in ORIGIN_NAMES:
            if old in s:
                s = s.replace(old, name)
    for slot, suffixes in SLOT_SUFFIXES.items():
        url = (cfg.get(slot) or '').strip()
        if not url:
            continue
        # 长后缀先替换（logo/login-bar.png 与 login.png 无包含冲突，但保持
        # 「长的先折」惯例与引擎 normalize ④ 一致）。
        for suf in sorted(suffixes, key=len, reverse=True):
            if suf not in s:
                continue
            s = re.sub(r'[A-Za-z0-9_\-./]*' + re.escape(suf),
                       lambda m, u=url: u, s)
    return s


# ---------------------------------------------------------------------------
# 管理 API + 配置页
# ---------------------------------------------------------------------------
_ALLOWED_EXT = {'.png': 'image/png', '.jpg': 'image/jpeg',
                '.jpeg': 'image/jpeg', '.gif': 'image/gif',
                '.webp': 'image/webp'}
_MAGIC = (
    (b'\x89PNG\r\n\x1a\n', '.png'),
    (b'\xff\xd8\xff', '.jpg'),
    (b'GIF87a', '.gif'),
    (b'GIF89a', '.gif'),
)
_MAX_UPLOAD = 5 * 1024 * 1024     # 5MB


def _valid_cfg(body):
    """校验 POST /brand/setting 的入参；返回 (clean, err)。"""
    if not isinstance(body, dict):
        return None, '请求体不是 JSON 对象'
    clean = dict(load())
    for key in ('name_cn', 'name_en', 'domain', 'copyright'):
        if key in body:
            v = body.get(key)
            if not isinstance(v, str):
                return None, '%s 必须是字符串' % key
            clean[key] = v.strip()
    if not clean['name_cn']:
        return None, '中文名称不能为空'
    if len(clean['name_cn']) > 24:
        return None, '中文名称过长（≤24 字）'
    if clean['name_cn'] in ORIGIN_NAMES:
        return None, '新名称不能与原站名相同（会造成注入循环）'
    for key in ('name_en', 'domain', 'copyright'):
        if len(clean[key]) > 64:
            return None, '%s 过长（≤64 字符）' % key
    for slot in ('logo_square', 'logo_bar'):
        if slot in body:
            v = body.get(slot)
            if not isinstance(v, str):
                return None, '%s 必须是字符串' % slot
            v = v.strip()
            if v and not v.startswith('/uploads/'):
                return None, '%s 只接受本地上传图（/uploads/ 前缀）' % slot
            clean[slot] = v
    return clean, None


def _sniff_ext(head):
    for magic, ext in _MAGIC:
        if head.startswith(magic):
            return ext
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return '.webp'
    return None


def register(app):
    """由 extra_routes.register() 调用（手写层，重新生成不丢）。"""
    from flask import Response, jsonify, request

    @app.get('/brand/setting', endpoint='brand_get_setting')
    def brand_get_setting():
        return jsonify({'status': 'ok', 'message': '', 'data': load()})

    @app.post('/brand/setting', endpoint='brand_save_setting')
    def brand_save_setting():
        clean, err = _valid_cfg(request.get_json(silent=True))
        if err:
            return jsonify({'status': 'error', 'message': err}), 400
        save(clean)
        return jsonify({'status': 'ok', 'message': '已保存，即时生效',
                        'data': load()})

    @app.post('/brand/logo', endpoint='brand_upload_logo')
    def brand_upload_logo():
        f = request.files.get('file')
        slot = (request.form.get('slot') or '').strip()
        if slot not in SLOT_SUFFIXES:
            return jsonify({'status': 'error',
                            'message': 'slot 必须是 logo_square / logo_bar'}), 400
        if not f:
            return jsonify({'status': 'error', 'message': '缺文件'}), 400
        head = f.stream.read(16)
        f.stream.seek(0)
        # 魔数优先（防伪扩展名），认不出再看扩展名
        ext = _sniff_ext(head) or \
            os.path.splitext(f.filename or '')[1].lower()
        if ext not in _ALLOWED_EXT:
            return jsonify({'status': 'error',
                            'message': '仅支持 png/jpg/gif/webp 图片'}), 400
        blob = f.stream.read()
        if len(blob) > _MAX_UPLOAD:
            return jsonify({'status': 'error', 'message': '图片超过 5MB'}), 400
        stem = 'square' if slot == 'logo_square' else 'bar'
        key = 'brand/%s-%d%s' % (stem, int(time.time() * 1000), ext)
        dst = os.path.join(UPLOAD_ROOT, key.replace('/', os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, 'wb') as fh:
            fh.write(blob)
        url = '/uploads/' + key
        cfg = load()
        cfg[slot] = url
        save(cfg)
        return jsonify({'status': 'ok', 'message': '已上传并启用',
                        'data': {'slot': slot, 'url': url}})

    @app.get('/admin/brand-settings.html', endpoint='brand_settings_page')
    def brand_settings_page():
        cfg = load()
        html = _PAGE.replace('{{NAME_CN}}', cfg['name_cn'] or '品牌设置')
        return Response(html, mimetype='text/html',
                        headers={'Cache-Control': 'no-store, must-revalidate'})

    return None


# 配置页：自包含（无外链字体/JS/CSS —— 断网可用是本项目的硬约束）。
_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/admin/favicon.ico">
<title>品牌设置 · {{NAME_CN}}</title>
<style>
  :root { --ink:#1f2430; --sub:#6b7280; --line:#e5e7eb; --bg:#f6f7fb;
          --card:#fff; --brand:#3b5bdb; --bad:#d64545; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.6 -apple-system,"PingFang SC","Hiragino Sans GB",
         "Microsoft YaHei",sans-serif; color:var(--ink); background:var(--bg); }
  main { max-width:760px; margin:36px auto 64px; padding:0 20px; }
  h1 { font-size:22px; margin:0 0 6px; }
  .sub { color:var(--sub); margin:0 0 24px; font-size:13px; }
  section { background:var(--card); border:1px solid var(--line);
            border-radius:10px; padding:22px 24px; margin-bottom:18px; }
  h2 { font-size:15px; margin:0 0 16px; }
  .grid { display:grid; grid-template-columns:110px 1fr; gap:12px 16px;
          align-items:center; }
  label { color:var(--sub); }
  input[type=text] { width:100%; padding:8px 10px; border:1px solid var(--line);
          border-radius:6px; font-size:14px; color:var(--ink); }
  input[type=text]:focus { outline:2px solid #c7d2fe; border-color:var(--brand); }
  .slot { display:flex; align-items:center; gap:16px; padding:14px 0;
          border-top:1px dashed var(--line); }
  .slot:first-of-type { border-top:0; padding-top:0; }
  .slot .preview { width:96px; height:56px; border:1px solid var(--line);
          border-radius:8px; background:#eef1f7; display:flex;
          align-items:center; justify-content:center; overflow:hidden;
          flex:0 0 auto; }
  .slot .preview img { max-width:92px; max-height:52px; }
  .slot .meta { flex:1; min-width:0; }
  .slot .meta b { display:block; margin-bottom:2px; }
  .slot .meta span { color:var(--sub); font-size:12px; word-break:break-all; }
  .btn { display:inline-block; padding:7px 14px; border-radius:6px;
         border:1px solid var(--line); background:#fff; color:var(--ink);
         cursor:pointer; font-size:13px; }
  .btn:hover { border-color:var(--brand); color:var(--brand); }
  .btn.primary { background:var(--brand); border-color:var(--brand);
                 color:#fff; }
  .btn.primary:hover { filter:brightness(1.08); color:#fff; }
  .bar { display:flex; align-items:center; gap:14px; }
  #msg { font-size:13px; color:var(--sub); }
  #msg.err { color:var(--bad); }
  .hint { color:var(--sub); font-size:12px; margin:10px 0 0; }
</style>
</head>
<body>
<main>
  <h1>品牌设置</h1>
  <p class="sub">改名 / 换 logo 图片即时生效（下一次页面加载即新品牌）。
     复刻档案磁盘保持线上原字节，注入只发生在发送层。</p>

  <section>
    <h2>名称与文案</h2>
    <div class="grid">
      <label>中文名称 *</label><input type="text" id="name_cn" maxlength="24">
      <label>英文名称</label><input type="text" id="name_en" maxlength="24">
      <label>域名后缀</label><input type="text" id="domain" maxlength="40">
      <label>版权词</label><input type="text" id="copyright" maxlength="40">
    </div>
    <p class="hint">中文名称会把页面里的原站品牌名全端替换（title /
       页脚 / 客服文案等）。英文名与域名用于图片字标语料参照，不参与
       文本注入。</p>
  </section>

  <section>
    <h2>Logo 图片</h2>
    <div class="slot" data-slot="logo_square">
      <div class="preview"><img alt=""></div>
      <div class="meta"><b>方形徽章</b><span>登录页头像 · 后台顶栏 · 加载页 ·
          互动图标</span></div>
      <div>
        <button class="btn" data-pick="logo_square">上传…</button>
        <button class="btn" data-reset="logo_square">恢复内置</button>
      </div>
      <input type="file" accept="image/png,image/jpeg,image/gif,image/webp"
             data-file="logo_square" hidden>
    </div>
    <div class="slot" data-slot="logo_bar">
      <div class="preview"><img alt=""></div>
      <div class="meta"><b>横版字标</b><span>登录页横标 · 版权图 ·
          设计师端 logo</span></div>
      <div>
        <button class="btn" data-pick="logo_bar">上传…</button>
        <button class="btn" data-reset="logo_bar">恢复内置</button>
      </div>
      <input type="file" accept="image/png,image/jpeg,image/gif,image/webp"
             data-file="logo_bar" hidden>
    </div>
    <p class="hint">留空 = 内置新 logo（四芒星火花 · 三主题渐变）。
       上传即启用（<5MB，png/jpg/gif/webp）。</p>
  </section>

  <div class="bar">
    <button class="btn primary" id="save">保存配置</button>
    <span id="msg"></span>
  </div>
</main>
<script>
(function () {
  var cfg = { logo_square: '', logo_bar: '' };
  var $ = function (s) { return document.querySelector(s); };
  function fmt() { return new Date().toLocaleTimeString(); }
  function say(t, err) {
    var m = $('#msg');
    m.textContent = t + ' · ' + fmt();
    m.className = err ? 'err' : '';
  }
  var BUILTIN = {
    logo_square: '/admin/cdn-static/logo/nav-bar.png',
    logo_bar: '/admin/cdn-static/logo/logo-bar.png'
  };
  function paint(slot) {
    var box = document.querySelector('.slot[data-slot="' + slot + '"]');
    var img = box.querySelector('img');
    var span = box.querySelector('.meta span');
    var url = cfg[slot] || BUILTIN[slot];
    img.src = url + (url.indexOf('?') < 0 ? '?v=' + Date.now() : '');
    span.title = cfg[slot] ? cfg[slot] : '内置资产';
  }
  function load() {
    return fetch('/brand/setting', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (j.status !== 'ok') throw new Error(j.message || '读取失败');
        cfg = j.data;
        $('#name_cn').value = cfg.name_cn || '';
        $('#name_en').value = cfg.name_en || '';
        $('#domain').value = cfg.domain || '';
        $('#copyright').value = cfg.copyright || '';
        paint('logo_square'); paint('logo_bar');
        say('已载入当前配置');
      })
      .catch(function (e) { say('读取失败：' + e.message, true); });
  }
  function save() {
    var body = {
      name_cn: $('#name_cn').value,
      name_en: $('#name_en').value,
      domain: $('#domain').value,
      copyright: $('#copyright').value,
      logo_square: cfg.logo_square,
      logo_bar: cfg.logo_bar
    };
    fetch('/brand/setting', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json(); })
      .then(function (j) {
        if (j.status !== 'ok') throw new Error(j.message || '保存失败');
        cfg = j.data;
        paint('logo_square'); paint('logo_bar');
        say('已保存，即时生效');
      })
      .catch(function (e) { say('保存失败：' + e.message, true); });
  }
  function upload(slot, file) {
    var fd = new FormData();
    fd.append('slot', slot);
    fd.append('file', file);
    say('上传中…');
    fetch('/brand/logo', { method: 'POST', body: fd })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (j.status !== 'ok') throw new Error(j.message || '上传失败');
        cfg[slot] = j.data.url;
        paint(slot);
        say('已上传并启用（记得保存其它改动）');
      })
      .catch(function (e) { say('上传失败：' + e.message, true); });
  }
  document.querySelectorAll('[data-pick]').forEach(function (b) {
    b.addEventListener('click', function () {
      document.querySelector('[data-file="' + b.dataset.pick + '"]').click();
    });
  });
  document.querySelectorAll('[data-file]').forEach(function (inp) {
    inp.addEventListener('change', function () {
      if (inp.files && inp.files[0]) upload(inp.dataset.file, inp.files[0]);
      inp.value = '';
    });
  });
  document.querySelectorAll('[data-reset]').forEach(function (b) {
    b.addEventListener('click', function () {
      cfg[b.dataset.reset] = '';
      paint(b.dataset.reset);
      say('已恢复内置（记得保存）');
    });
  });
  $('#save').addEventListener('click', save);
  load();
})();
</script>
</body>
</html>
"""
