"""core.assets —— 离线素材台账：谁在用 / 该放哪 / 在不在 / 是否可用（通用，与具体站点无关）。

采集只把文件抓下来还不够，复刻站离线可用要回答四个问题：
  1. 谁在用      —— 扫描已采集的存档（JSON）与运行数据（SQLite），记录每一处素材引用
                    及其上下文（站点钩子给出：属于哪个后台模块的哪一项配置）；
  2. 该放哪      —— 按「服务端真实取用路径」定位，不按「某个目录里碰巧有」：
                    · 外站地址 -> 送达层会改写到「规范端」目录（host_dirs）
                    · 已是站内路径 /<端>/<子目录>/... -> 必须在该端目录（静态服务不跨端回退）
                    · 素材库选中值（library.local_url_re）-> 素材缓存目录
  3. 在不在      —— ok / 错位（本地别处有、应在处没有，前端实际 404）/ 缺失 /
                    缺失-整页（被引用的是独立 H5 页面，需整目录采集）/ 未被使用；
  4. 是否可用    —— 真解码：图片 PIL、音视频 ffprobe、字体表头、JSON 解析、文本页
                    不是对象存储错误页；记录 sha256（按 大小+mtime 缓存，不重复算）。

站点知识全部来自适配器 site.py：
    ASSETS = {...}                       路径/主机/数据源/素材库配置（见 _cfg 的默认值）
    asset_context(obj, ctx) -> ctx       遍历 JSON 时从当前对象提取上下文（模块/配置项/字段）
    asset_owner(ref) -> (模块, 配置项, 名称)  一处引用归属哪个后台模块的哪一项配置
本模块不含任何站点名号（scripts/check_purity.py）。
"""
import collections
import csv
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import ssl
import struct
import subprocess
import time
import urllib.error
import urllib.request

from core import context

_U = r"[A-Za-z0-9._~%!$&*+,;=:@/-]"        # 只收 URL 合法字符，挡住正文里的中文标点误配
UA = 'Mozilla/5.0 (Macintosh) replica-engine-assets'
_CTX = ssl._create_unverified_context()
PROBLEM = ('错位', '缺失', '缺失-整页', '损坏')
CHECK_VERSION = 2          # check_decodable 规则变了就加 1，哈希缓存随之失效


# ============================================================ 配置
class Ledger:
    """一个项目（已采集的复刻站根目录）的素材台账。"""

    def __init__(self, root):
        site = context.config()
        cfg = getattr(site, 'ASSETS', None)
        if not cfg:
            raise RuntimeError('站点适配器 site.py 未声明 ASSETS —— 无法建立素材台账')
        self.site = site
        self.root = os.path.abspath(root)
        os.environ['ASSETS_PROJECT_ROOT'] = self.root   # 站点钩子读项目内文件（如玩法目录）用
        self.cfg = cfg
        self.ends = tuple(cfg['ends'])
        self.canonical_end = cfg.get('canonical_end', self.ends[0])
        self.host_dirs = tuple(cfg['host_dirs'])
        self.out = os.path.join(self.root, cfg.get('output_dir', 'output'))
        self.manifest = os.path.join(self.out, 'offline_assets_manifest.json')
        self.manifest_csv = os.path.join(self.out, 'offline_assets_refs.csv')
        self.owners_dir = os.path.join(self.out, 'offline_assets')
        self.hash_cache = os.path.join(self.out, 'offline_assets_hashes.json')
        self.runtime_file = os.path.join(self.out, 'offline_assets_runtime.json')
        lib = cfg.get('library') or {}
        self.lib_cfg = lib
        self.lib_file = os.path.join(self.root, lib['file']) if lib.get('file') else None
        self.lib_dir = os.path.join(self.root, lib.get('cache_dir', 'data/material_cache'))
        hosts = '|'.join(re.escape(h) for h, _ in self.host_dirs)
        subs = '|'.join(re.escape(s) for _, s in self.host_dirs)
        ends = '|'.join(re.escape(e) for e in self.ends)
        parts = [r'https?://(?:' + hosts + r')/' + _U + r'+',
                 r'/(?:' + ends + r')/(?:' + subs + r')/' + _U + r'+']
        if lib.get('local_url_re'):
            parts.append(re.sub(r'(?<!\\)\((?!\?)', '(?:', lib['local_url_re']))   # findall 只要外层组
        self.url_re = re.compile('(' + '|'.join(parts) + ')')
        self._hint = tuple(cfg.get('text_hints') or ()) + tuple(s for _, s in self.host_dirs)
        self._lib = None

    # ---------------------------------------------------- 素材库
    def library(self):
        if self._lib is None:
            self._lib = {}
            if self.lib_file and os.path.exists(self.lib_file):
                d = json.load(open(self.lib_file, encoding='utf-8'))
                for k in self.lib_cfg.get('list_path', ()):
                    d = d.get(k, {}) if isinstance(d, dict) else d
                for x in d or []:
                    self._lib[int(x['id'])] = x
        return self._lib

    def library_path(self, item, preview=False):
        """素材库条目 -> (原站 URL, 本地缓存文件)。命名规则由 site.ASSETS['library'] 声明。"""
        L = self.lib_cfg
        t = item.get(L.get('type_key', 'type')) or 'image'
        if preview:
            u = item.get(L.get('preview_key', 'previewSrc')) or ''
            ext = os.path.splitext(u.split('?')[0])[1] or '.png'
            return u, os.path.join(self.lib_dir, '%d.preview%s' % (int(item['id']), ext))
        u = item.get(L.get('src_key', 'src')) or ''
        ext = os.path.splitext(u.split('?')[0])[1] or L.get('ext_by_type', {}).get(t, '.png')
        return u, os.path.join(self.lib_dir, '%d%s' % (int(item['id']), ext))

    def _lib_info(self, item):
        return {k: item.get(k) for k in self.lib_cfg.get('info_keys', ('id', 'type', 'category', 'name', 'tag'))}

    # ---------------------------------------------------- 应在位置
    def canonical(self, ref):
        """引用串 -> (原站 URL, 应在位置, 本地访问 URL, 素材库条目)；无法识别回 None。"""
        s = ref.split('#')[0]
        L = self.lib_cfg
        if L.get('local_url_re'):
            m = re.match(L['local_url_re'], s)
            if m:
                item = self.library().get(int(m.group(1)))
                if not item:
                    return None
                live, path = self.library_path(item, preview=bool(m.lastindex and m.lastindex > 1 and m.group(2)))
                return live or s, path, s, item
        s = s.split('?')[0]
        for host, sub in self.host_dirs:
            m = re.match(r'https?://' + re.escape(host) + r'/+(.+)', s)
            if m:
                rel = m.group(1)
                return ('https://%s/%s' % (host, rel), os.path.join(self.out, self.canonical_end, sub, rel),
                        '/%s/%s/%s' % (self.canonical_end, sub, rel), None)
        m = re.match(r'/([\w-]+)/([\w-]+)/+(.+)', s)
        if m and m.group(1) in self.ends:
            host = {sub: h for h, sub in self.host_dirs}.get(m.group(2))
            if host:
                return ('https://%s/%s' % (host, m.group(3)), os.path.join(self.out, m.group(1), m.group(2), m.group(3)),
                        '/%s/%s/%s' % (m.group(1), m.group(2), m.group(3)), None)
        return None

    def other_copies(self, live, item=None):
        """本地别处已有的同一文件（用于硬链接，免下载）。"""
        out = []
        for host, sub in self.host_dirs:
            m = re.match(r'https?://' + re.escape(host) + r'/(.+)', live or '')
            if m:
                out += [os.path.join(self.out, e, sub, m.group(1)) for e in self.ends]
        if item:
            out += [self.library_path(item)[1], self.library_path(item, True)[1]]
        return out

    # ---------------------------------------------------- 引用收集
    def _walk(self, obj, jpath, ctx, src, sink):
        hook = getattr(self.site, 'asset_context', None)
        if isinstance(obj, dict):
            c = hook(obj, dict(ctx)) if hook else dict(ctx)
            for k, v in obj.items():
                self._walk(v, '%s.%s' % (jpath, k), dict(c, field=k), src, sink)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                self._walk(v, '%s[%d]' % (jpath, i), ctx, src, sink)
        elif isinstance(obj, str) and any(h in obj for h in self._hint):
            if obj[:1] in '{[':                      # 值本身是 JSON 字符串（config / payload）
                try:
                    self._walk(json.loads(obj), jpath + '<json>', ctx, src, sink)
                    return
                except Exception:
                    pass
            for u in self.url_re.findall(obj):
                sink.append(dict(ctx, ref=u, source=src, json_path=jpath))

    def collect_refs(self):
        S = self.cfg.get('sources', {})
        skip = re.compile(S['skip_re']) if S.get('skip_re') else None
        files = []
        for g in S.get('json_globs', ()):
            files += sorted(glob.glob(os.path.join(self.root, g)))
        ctx_hook = getattr(self.site, 'asset_file_context', None)
        sink = []
        for f in files:
            name = os.path.basename(f)
            if (self.lib_file and os.path.samefile(f, self.lib_file)) or (skip and skip.search(name)):
                continue
            try:
                d = json.load(open(f, encoding='utf-8'))
            except Exception:
                continue
            ctx = ctx_hook(name) if ctx_hook else {}
            self._walk(d, '$', ctx, os.path.relpath(f, self.root), sink)
        skip_tables = set(S.get('sqlite_skip_tables', ()))
        for rel in S.get('sqlite', ()):
            db = os.path.join(self.root, rel)
            if not os.path.exists(db):
                continue
            c = sqlite3.connect('file:%s?mode=ro' % db, uri=True)
            pats = ['%' + h + '%' for h in self._hint]
            for (t,) in c.execute("select name from sqlite_master where type='table'"):
                if t in skip_tables:
                    continue
                for col in [r[1] for r in c.execute('pragma table_info("%s")' % t)]:
                    cond = ' or '.join('cast("%s" as text) like ?' % col for _ in pats)
                    try:
                        for rid, v in c.execute('select rowid, "%s" from "%s" where %s' % (col, t, cond), pats):
                            self._walk(str(v), '%s.%s#%s' % (t, col, rid), {'table': t}, rel, sink)
                    except sqlite3.Error:
                        pass
            c.close()
        # 运行时巡检记录的请求（前端拼出来的路径，数据里看不到）
        if os.path.exists(self.runtime_file):
            for r in json.load(open(self.runtime_file, encoding='utf-8')).get('refs', []):
                sink.append(r)
        return sink

    # ---------------------------------------------------- 台账
    @staticmethod
    def asset_id(live):
        return 'A' + hashlib.sha1(live.encode('utf-8')).hexdigest()[:10]

    def build(self, integrity=False):
        lib = self.library()
        owner = getattr(self.site, 'asset_owner', None)
        assets = {}
        for r in self.collect_refs():
            if r['ref'].split('?')[0].endswith('/'):
                continue                              # 目录前缀（端入口 base），不是素材
            c = self.canonical(r['ref'])
            if not c:
                continue
            live, path, url, item = c
            a = assets.get((live, path))
            if not a:
                a = assets[(live, path)] = {'asset_id': self.asset_id(live), 'url': live,
                                            'local_path': os.path.relpath(path, self.root), 'local_url': url,
                                            'bytes': 0, 'status': '', 'library': None, 'refs': []}
            if item:
                a['library'] = self._lib_info(item)
            ref = {k: r.get(k) for k in ('style_id', 'style_code', 'style_name', 'material_id',
                                          'material_type', 'field', 'source', 'json_path')}
            ref['domain'], ref['owner'], ref['owner_name'] = (owner(r) if owner else
                                                              ('其他', os.path.basename(r.get('source', '')), ''))
            a['refs'].append(ref)
        by_src = {}
        for it in lib.values():
            for pv in (False, True):
                u, _ = self.library_path(it, pv)
                if u:
                    by_src[u.split('?')[0]] = it
        for a in assets.values():
            if not a['library'] and a['url'] in by_src:
                a['library'] = self._lib_info(by_src[a['url']])
            self._status(a)
            a['games'] = sorted({x['owner'] for x in a['refs']})
            a['domains'] = sorted({x['domain'] for x in a['refs']})
            a['ref_count'] = len(a['refs'])
        used = {a['library']['id'] for a in assets.values() if a['library']}
        unused = []
        for mid, it in sorted(lib.items()):
            if mid in used:
                continue
            u, p = self.library_path(it)
            ok = _ok(p)
            unused.append({'asset_id': self.asset_id(u or str(mid)), 'url': u,
                           'local_path': os.path.relpath(p, self.root),
                           'local_url': self.lib_cfg.get('local_url', '%d') % mid,
                           'bytes': os.path.getsize(p) if ok else 0,
                           'status': '未被使用' + ('（已缓存）' if ok else ''), 'library': self._lib_info(it),
                           'refs': [], 'games': [], 'domains': ['素材库'], 'ref_count': 0})
        items = sorted(assets.values(), key=lambda a: (a['status'] != 'ok', a['asset_id'])) + unused
        self.verify_integrity(items, compute=integrity)   # 不加 --verify 时也带上已缓存的校验结果
        return items

    def _status(self, a):
        p = os.path.join(self.root, a['local_path'])
        item = self.library().get(a['library']['id']) if a['library'] else None
        if _ok(p):
            a['status'], a['bytes'] = 'ok', os.path.getsize(p)
        elif a['url'].split('?')[0].endswith(('.html', '.htm')):
            a['status'] = '缺失-整页'
        elif any(_ok(x) for x in self.other_copies(a['url'], item)):
            a['status'] = '错位'
        else:
            a['status'] = '缺失'

    # ---------------------------------------------------- 可用性（真解码 + sha256）
    def verify_integrity(self, items, compute=True):
        cache = {}
        if os.path.exists(self.hash_cache):
            try:
                cache = json.load(open(self.hash_cache, encoding='utf-8'))
            except Exception:
                cache = {}
        new = {} if compute else dict(cache)
        for a in items:
            p = os.path.join(self.root, a['local_path'])
            if not _ok(p):
                continue
            st = os.stat(p)
            key = '%s|%d|%d|v%d' % (a['local_path'], st.st_size, int(st.st_mtime), CHECK_VERSION)
            hit = cache.get(key)
            if not hit and not compute:
                continue
            if not hit:
                h = hashlib.sha256()
                with open(p, 'rb') as f:
                    for chunk in iter(lambda: f.read(1 << 20), b''):
                        h.update(chunk)
                ok, why = check_decodable(p)
                hit = {'sha256': h.hexdigest(), 'decodable': ok, 'why': why}
            new[key] = hit
            a['sha256'], a['decodable'], a['decode_note'] = hit['sha256'], hit['decodable'], hit['why']
            if not hit['decodable'] and a['status'].startswith(('ok', '未被使用')):
                a['status'] = '损坏' if a['ref_count'] else '未被使用（损坏）'
        os.makedirs(self.out, exist_ok=True)
        with open(self.hash_cache, 'w', encoding='utf-8') as f:
            json.dump(new, f, ensure_ascii=False)

    # ---------------------------------------------------- 产物
    def write(self, items):
        st = collections.Counter(a['status'] for a in items)
        summary = {
            'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'assets_used': sum(1 for a in items if a['ref_count']),
            'references': sum(a['ref_count'] for a in items),
            'status': dict(st),
            'bytes_used_local': sum(a['bytes'] for a in items if a['ref_count'] and a['status'] == 'ok'),
            'integrity_checked': sum(1 for a in items if 'decodable' in a),
            'problems': [{'asset_id': a['asset_id'], 'status': a['status'], 'should_be': a['local_path'],
                          'url': a['url'], 'games': a['games'], 'note': a.get('decode_note', '')}
                         for a in items if a['status'] in PROBLEM],
        }
        # 运行时巡检：文件可能已在本地，但页面仍直接请求原站 —— 离线即失败（送达层没改写）
        ext = [a for a in items if any(r.get('json_path') == '(外链请求)' for r in a['refs'])]
        summary['runtime_external'] = len(ext)
        summary['problems'] += [{'asset_id': a['asset_id'], 'status': '运行时外链', 'should_be': a['local_path'],
                                 'url': a['url'], 'games': a['games'],
                                 'note': '本地文件%s；页面直接请求原站，需在送达层改写' % (
                                     '已在' if a['status'] == 'ok' else '也' + a['status'])}
                                for a in ext]
        owners = collections.defaultdict(lambda: {'assets': {}, 'refs': 0, 'name': ''})
        for a in items:
            for r in a['refs']:
                o = owners[(r['domain'], r['owner'])]
                o['name'] = r['owner_name']
                o['refs'] += 1
                e = o['assets'].setdefault(a['asset_id'], {
                    k: a.get(k) for k in ('asset_id', 'status', 'local_url', 'local_path', 'url', 'bytes',
                                          'sha256', 'library')})
                e['shared_with'] = sorted(set(a['games']) - {r['owner']})
                e.setdefault('used_as', []).append(
                    {k: r.get(k) for k in ('style_id', 'style_code', 'style_name', 'material_id',
                                           'material_type', 'field', 'source', 'json_path')})
            if not a['refs'] and a['library']:
                L = a['library']
                o = owners[('素材库', L.get('category') or '未分类')]
                o['name'] = '素材库/%s/%s' % (L.get('type'), L.get('category'))
                o['assets'][a['asset_id']] = {k: a.get(k) for k in ('asset_id', 'status', 'local_url',
                                                                    'local_path', 'url', 'bytes', 'sha256', 'library')}
        if os.path.isdir(self.owners_dir):
            shutil.rmtree(self.owners_dir)            # 本模块生成物：整目录重建，避免残留
        index = []
        for (dom, own), o in sorted(owners.items()):
            lst = sorted(o['assets'].values(), key=lambda x: x['asset_id'])
            st2 = dict(collections.Counter(x['status'] for x in lst))
            fn = os.path.join(self.owners_dir, dom, re.sub(r'[^\w.()-]+', '_', own.replace(':', '-')) + '.json')
            os.makedirs(os.path.dirname(fn), exist_ok=True)
            with open(fn, 'w', encoding='utf-8') as f:
                json.dump({'domain': dom, 'owner': own, 'name': o['name'], 'assets': len(lst),
                           'references': o['refs'], 'status': st2, 'items': lst}, f, ensure_ascii=False, indent=1)
            index.append({'domain': dom, 'owner': own, 'name': o['name'], 'assets': len(lst),
                          'references': o['refs'], 'status': st2, 'file': os.path.relpath(fn, self.root)})
        summary['by_domain'] = {d: {'owners': sum(1 for x in index if x['domain'] == d),
                                    'assets': sum(x['assets'] for x in index if x['domain'] == d)}
                                for d in sorted({x['domain'] for x in index})}
        summary['owners'] = index
        os.makedirs(self.out, exist_ok=True)
        with open(self.manifest, 'w', encoding='utf-8') as f:
            json.dump({'summary': summary, 'assets': items}, f, ensure_ascii=False, indent=1)
        cols = ('domain', 'owner', 'owner_name', 'style_id', 'style_code', 'style_name', 'material_id',
                'material_type', 'field', 'source', 'json_path')
        with open(self.manifest_csv, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['asset_id', 'status', 'bytes', 'sha256', 'local_url', 'local_path', 'url', *cols,
                        'library_id', 'library_type', 'library_category', 'library_name'])
            for a in items:
                L = a['library'] or {}
                base = [a['asset_id'], a['status'], a['bytes'], a.get('sha256', ''), a['local_url'],
                        a['local_path'], a['url']]
                tail = [L.get('id', ''), L.get('type', ''), L.get('category', ''), L.get('name', '')]
                for r in a['refs'] or [{'domain': '素材库', 'owner': L.get('category', '')}]:
                    w.writerow(base + ['' if r.get(k) is None else r.get(k) for k in cols] + tail)
        return summary

    # ---------------------------------------------------- 补齐
    def place(self, items, delay=0.3, full=False, log=print):
        todo = [a for a in items if a['ref_count'] and a['status'] in ('错位', '缺失', '损坏')]
        if full:
            todo += [a for a in items if a['status'] in ('未被使用', '未被使用（损坏）') and a['url']]
        log('需要补到位: %d 个（错位 %d / 缺失 %d / 损坏 %d / 素材库未缓存 %d）' % (
            len(todo), *(sum(a['status'] == s for a in todo) for s in ('错位', '缺失', '损坏')),
            sum(a['status'].startswith('未被使用') for a in todo)))
        n = collections.Counter()
        for i, a in enumerate(todo, 1):
            dest = os.path.join(self.root, a['local_path'])
            item = self.library().get(a['library']['id']) if a['library'] else None
            broken = a['status'].endswith('损坏') or a['status'] == '损坏'
            src = None if broken else next(
                (p for p in self.other_copies(a['url'], item)
                 if _ok(p) and p != dest and check_decodable(p)[0]), None)   # 坏副本不拿来链接
            if src:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                try:
                    os.link(src, dest)
                except OSError:
                    shutil.copy2(src, dest)
                n['链接'] += 1
                log('  [%d/%d] 链接 %s <- %s' % (i, len(todo), a['local_path'], os.path.relpath(src, self.root)))
                continue
            ok, msg = fetch(a['url'], dest)
            n['下载' if ok else '失败'] += 1
            log('  [%d/%d] %s %s  %s  (%s)' % (i, len(todo), '下载' if ok else '失败', a['local_path'], msg,
                                              ','.join(a['games'][:4])))
            time.sleep(delay)
        log('链接 %d / 下载 %d / 失败 %d' % (n['链接'], n['下载'], n['失败']))
        return n

    # ---------------------------------------------------- 查询
    def lookup(self, q, log=print):
        if not os.path.exists(self.manifest):
            self.write(self.build())
        items = json.load(open(self.manifest, encoding='utf-8'))['assets']
        hit = [a for a in items if q == a['asset_id'] or q in (a['url'] or '') or q in a['games']
               or (a['library'] and str(a['library'].get('id')) == q)]
        for a in hit[:50]:
            log('%s  %-10s %9dB  %s' % (a['asset_id'], a['status'], a['bytes'], a['local_url']))
            log('    应在: %s' % a['local_path'])
            log('    原站: %s' % a['url'])
            if a.get('sha256'):
                log('    sha256: %s  %s' % (a['sha256'], a.get('decode_note', '')))
            if a['library']:
                L = a['library']
                log('    素材库 id=%s %s/%s「%s」' % (L.get('id'), L.get('type'), L.get('category'), L.get('name')))
            for r in a['refs'][:8]:
                log('    引用: [%s/%s] 样式 %s(%s)「%s」 样式素材 %s/%s 字段 %s @ %s %s' % (
                    r.get('domain'), r.get('owner'), r.get('style_code'), r.get('style_id'), r.get('style_name'),
                    r.get('material_id'), r.get('material_type'), r.get('field'), r.get('source'), r.get('json_path')))
            if len(a['refs']) > 8:
                log('    … 共 %d 处引用' % len(a['refs']))
        log('匹配 %d 个素材' % len(hit))
        return hit


# ============================================================ 工具
def _ok(p):
    return bool(p) and os.path.isfile(p) and os.path.getsize(p) > 0


_KNOWN = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico', '.mp3', '.m4a', '.ogg', '.wav', '.aac',
          '.mp4', '.webm', '.mov', '.flv', '.ttf', '.otf', '.woff', '.woff2', '.json', '.atlas', '.svg', '.glb', '.zip', '.xlsx', '.docx', '.pptx', '.pdf'}


def _sniff(h):
    if h[:8] == b'\x89PNG\r\n\x1a\n':
        return '.png'
    if h[:3] == b'\xff\xd8\xff':
        return '.jpg'
    if h[:4] == b'GIF8':
        return '.gif'
    if h[:4] == b'RIFF' and h[8:12] == b'WEBP':
        return '.webp'
    if h[:4] == b'RIFF' and h[8:12] == b'WAVE':
        return '.wav'
    if h[:3] == b'ID3' or h[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'):
        return '.mp3'
    if h[4:8] == b'ftyp':
        return '.mp4'
    if h[:4] == b'\x1aE\xdf\xa3':
        return '.webm'
    if h[:4] == b'OggS':
        return '.ogg'
    if h[:4] == b'glTF':
        return '.glb'
    if h[:4] == b'PK\x03\x04':
        return '.zip'
    if h[:5] == b'%PDF-':
        return '.pdf'
    if h[:4] in (b'wOFF', b'wOF2', b'OTTO', b'\x00\x01\x00\x00'):
        return '.ttf'
    if h.lstrip()[:1] in (b'{', b'['):
        return '.json'
    if b'<svg' in h[:512]:
        return '.svg'
    return ''


_ERR_PAGE = re.compile(rb'<Error>\s*<Code>|NoSuchKey|AccessDenied|<title>\s*40[34]', re.I)


def check_decodable(p):
    """真解码一次。返回 (是否可用, 说明)。工具缺失时判为可用并注明「未验」，不误报。"""
    ext = os.path.splitext(p)[1].lower()
    try:
        with open(p, 'rb') as f:
            head = f.read(4096)
        if not ext or ext not in _KNOWN:
            ext = _sniff(head) or ext                     # 无扩展名：按文件头认类型
        if ext in ('.zip', '.xlsx', '.docx', '.pptx'):
            import zipfile
            with zipfile.ZipFile(p) as z:
                bad = z.testzip()
                names = z.namelist()
            if bad:
                return False, 'zip 内 %s 损坏' % bad
            kind = 'xlsx' if any(n.startswith('xl/') for n in names) else 'docx' if any(
                n.startswith('word/') for n in names) else 'zip'
            return True, '%s %d 项' % (kind, len(names))
        if ext == '.pdf':
            with open(p, 'rb') as f:
                f.seek(max(0, os.path.getsize(p) - 2048))
                tail = f.read()
            return (b'%%EOF' in tail), 'pdf' + ('' if b'%%EOF' in tail else ' 无 %%EOF（截断）')
        if ext == '.glb':
            if head[:4] != b'glTF':
                return False, 'glb 表头不对'
            ver, total = struct.unpack('<II', head[4:12])
            real = os.path.getsize(p)
            return (total == real), 'glTF v%d %dB%s' % (ver, real, '' if total == real else ' 长度不符(声明 %d)' % total)
        if _ERR_PAGE.search(head) and ext not in ('.html', '.htm', '.js', '.css', '.json', '.txt'):
            return False, '内容是错误页'
        if ext in ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico'):
            try:
                from PIL import Image
            except ImportError:
                return True, '未验(无 PIL)'
            with Image.open(p) as im:
                im.verify()
            with Image.open(p) as im:
                return True, '%s %dx%d' % (im.format, im.width, im.height)
        if ext in ('.mp3', '.m4a', '.ogg', '.wav', '.aac', '.mp4', '.webm', '.mov', '.flv'):
            ffprobe = shutil.which('ffprobe')
            if not ffprobe:
                return True, '未验(无 ffprobe)'
            r = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration,format_name',
                                '-of', 'json', p], capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                return False, 'ffprobe: ' + (r.stderr.strip().splitlines() or ['失败'])[0][:80]
            fmt = json.loads(r.stdout or '{}').get('format', {})
            dur = float(fmt.get('duration') or 0)
            if dur <= 0:
                return False, '时长为 0'
            return True, '%s %.1fs' % (fmt.get('format_name', ''), dur)
        if ext in ('.ttf', '.otf', '.woff', '.woff2'):
            sig = head[:4]
            okf = sig in (b'\x00\x01\x00\x00', b'OTTO', b'true', b'wOFF', b'wOF2', b'ttcf')
            if not okf:
                return False, '字体表头不对'
            if sig in (b'\x00\x01\x00\x00', b'OTTO', b'true'):
                n = struct.unpack('>H', head[4:6])[0]
                if not 0 < n < 100:
                    return False, '字体表数量异常'
                return True, '字体 %d 张表' % n
            return True, '字体 %s' % sig.decode('latin1')
        if ext in ('.json', '.atlas'):
            if ext == '.json':
                json.load(open(p, encoding='utf-8-sig'))
            return True, '文本可解析'
        if ext == '.svg':
            return (b'<svg' in head or b'<?xml' in head), 'svg'
        return True, '未验(类型 %s)' % (ext or '无扩展名')
    except Exception as e:                                # noqa: BLE001
        return False, '%s: %s' % (type(e).__name__, str(e)[:80])


def fetch(url, dest, retries=2):
    """公开 CDN 静态文件下载：原子写、<200 字节视为失败、404/403 不重试、网络抖动退避。"""
    last = ''
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            data = urllib.request.urlopen(req, timeout=40, context=_CTX).read()
            if len(data) < 200:
                return False, 'too small (%dB)' % len(data)
            if _ERR_PAGE.search(data[:4096]) and not url.split('?')[0].endswith(('.html', '.htm')):
                return False, '对象存储错误页'
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + '.tmp'
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, dest)
            return True, '%dB' % len(data)
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                return False, 'HTTP %d' % e.code
            last = 'HTTP %d' % e.code
        except Exception as e:                            # noqa: BLE001
            last = '%s: %s' % (type(e).__name__, str(e)[:60])
        time.sleep(1.5 * (i + 1))
    return False, last
