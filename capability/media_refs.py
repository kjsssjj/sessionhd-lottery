"""media_refs.py —— 素材引用扫描：一处实现，采集端与判据端共用。

能力 / 判据 / 反例
------------------
能力：把「一段文本 / 一棵产物树里的 CDN 媒体 URL」抽成统一口径：
      HOST_RULES（主机→kind，严格等于 serve_shim.rewrite_cdn 的映射）、
      classify(url) -> (kind, 原path, query)、media_wanted(path)、
      scan_text(txt) -> set(剥 query 的 URL)、iter_source_files(root) 三源清单
      （data/decrypted · data/api2 · output/<end> 构建产物 js/css/html）。
判据：verify_all A7 的「数据面+构建面 100%」与 fetch_render_assets.py 的
      补采扫描用同一个 scan_text —— 两侧口径不可能再漂移（修前是两份手写
      循环，A7 只看 decrypted、生成器也不看 api2/构建面，套餐图标与上传
      占位图整类漏采，运行时 404 而两侧都报绿）。
反例：scan_text 删掉 '${' 过滤 -> 6 个 JS 模板串（…${n.skinCode}.png）
      被当真实 URL 抓成 302（实测）；删掉 MEDIA_EXT/docs/yjhdv3 例外 ->
      74 个无扩展名文档对象与海报整类漏采（2026-12-02 实测）。

消费方：output/fetch_render_assets.py（补采+清单）、scripts/verify_all.py（A7）。
来源：2026-12-06 从上述两处抽出（原各一份，口径必须永远一致）。
"""
import os
import re

# 主机 -> (kind, 物理子目录)。顺序即优先级；与 rewrite_cdn / _localize_media
# 一一对应（2026-12-02 补登深圳两桶：构建面 static/client/lost.png + data 面
# files/docs/download/<uuid>.png）。
HOST_RULES = (
    ('res.sessionhd.newstartjx.com', 'cdn-res'),
    ('static.newstartjx.com', 'cdn-static'),
    ('sessionhd.oss-cn-shanghai.aliyuncs.com', 'cdn-oss'),
    ('newstartjx-test.oss-cn-shenzhen.aliyuncs.com', 'cdn-oss-sz-test'),
    ('newstartjx.oss-cn-shenzhen.aliyuncs.com', 'cdn-oss-sz'),
)
MEDIA_EXT = frozenset((
    'png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'ico',
    'mp4', 'webm', 'mp3', 'wav', 'ogg',
    'woff', 'woff2', 'ttf', 'otf', 'eot',
    'glb', 'gltf', 'json', 'pdf',
))
# 反引号/逗号也排除：压缩 JS 的模板串会把多个 URL 粘连成一个长串。
URL_RE = re.compile(r'https?://[^\s"\'<>()`,\\]+')


def classify(url):
    """URL -> (kind, 原path, query)；不属登记主机返回 (None, None, None)。

    query 不落盘（?x-oss-process=style/headimage 是缩略参数，?t=<ts> 是版本号）；
    但保留在记录里供追溯 —— 文件名保真规则只管 path。
    """
    for host, kind in HOST_RULES:
        pre = 'https://' + host + '/'
        if url.startswith(pre):
            rest = url[len(pre):].split('#')[0]
            path, query = (rest.split('?', 1) + [''])[:2]
            return kind, path, query
    return None, None, None


def media_wanted(url):
    """是否素材：MEDIA_EXT / docs 下载链 / yjhdv3 无扩展名对象（线上实测 200）。

    其余扩展名是 API 路径/页面 URL，不是素材。
    """
    path = url.split('?')[0]
    base = path.rsplit('/', 1)[-1]
    ext = base.rsplit('.', 1)[-1].lower() if '.' in base else ''
    return (ext in MEDIA_EXT or 'files/docs/download/' in path
            or 'yjhdv3/' in path)


def scan_text(txt):
    """一段文本里的 CDN 媒体 URL 集合（已剥 query/尾符；排除 ${…} 与 .html）。

    只收 HOST_RULES 登记主机 —— 非登记主机（内网 192.168.*、外部文档站）
    不是本站素材。反例：不加这道闸会把 4 个外部 URL 当成漏采（实测）。
    """
    out = set()
    for m in URL_RE.finditer(txt):
        u = m.group(0).rstrip('.,;`')
        if '${' in u:                     # JS 模板串插值，不是具体 URL
            continue
        kind, path, _q = classify(u)
        if not kind or path.endswith('.html') or not media_wanted(path):
            continue
        out.add(u.split('?')[0])
    return out


def iter_source_files(root):
    """产出 (label, abs_path)：三源 —— decrypted / api2 / 全端构建产物。

    label 供 owner 记账（data/decrypted/<fn>、data/api2/<fn>、
    output/<end>/...）；构建产物只收 .js/.css/.html。目录不存在则跳过。
    """
    for rel in ('data/decrypted', 'data/api2'):
        d = os.path.join(root, *rel.split('/'))
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith('.json'):
                yield rel + '/' + fn, os.path.join(d, fn)
    out = os.path.join(root, 'output')
    for end in ('admin', 'client', 'clientapp', 'webapps', 'screen', 'customer'):
        base = os.path.join(out, end)
        if not os.path.isdir(base):
            continue
        for dp, _dn, files in os.walk(base):
            for fn in sorted(files):
                if fn.endswith(('.js', '.css', '.html')):
                    p = os.path.join(dp, fn)
                    yield os.path.relpath(p, root), p
