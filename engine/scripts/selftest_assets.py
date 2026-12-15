#!/usr/bin/env python3
"""core.assets 两态自检（不联网、不依赖任何真实站点）。

造一个假站点 + 临时项目：
  态 1（补齐前）应判出：ok / 错位 / 缺失 / 损坏 / 素材库未使用 —— 且归属、引用位置正确；
  态 2（--apply 链接后）错位 -> ok，其余不变；损坏文件不会被当作「别处副本」去链接。
"""
import io
import json
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import assets as A, context  # noqa: E402


def png_bytes():
    try:
        from PIL import Image
        b = io.BytesIO()
        Image.new('RGB', (4, 3), (1, 2, 3)).save(b, 'PNG')
        return b.getvalue()
    except ImportError:
        sys.exit('需要 PIL')


def main():
    site = types.ModuleType('fake_site')
    site.ASSETS = {
        'ends': ('admin', 'screen'), 'canonical_end': 'admin',
        'host_dirs': (('cdn.example.test', 'cdn-x'),),
        'text_hints': ('example.test', '/lib/asset/'),
        'sources': {'json_globs': ('data/*.json',)},
        'library': {'file': 'data/lib.json', 'list_path': ('rows',), 'cache_dir': 'data/libcache',
                    'local_url_re': r'/lib/asset/(\d+)(\?kind=preview)?', 'local_url': '/lib/asset/%d'},
    }
    site.asset_context = lambda obj, c: dict(c, game=obj['module']) if 'module' in obj else c
    site.asset_owner = lambda r: ('模块', r.get('game') or '?', '')
    context.register(site, lambda s: s, lambda s: s)

    root = tempfile.mkdtemp(prefix='assets-selftest-')
    W = lambda rel, b: (os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True),
                        open(os.path.join(root, rel), 'wb').write(b))
    W('data/lib.json', json.dumps({'rows': [
        {'id': 1, 'type': 'image', 'src': 'https://cdn.example.test/lib/1.png'},
        {'id': 2, 'type': 'image', 'src': 'https://cdn.example.test/lib/2.png'}]}).encode())
    W('data/conf.json', json.dumps({'items': [
        {'module': 'alpha', 'bg': 'https://cdn.example.test/a/ok.png'},
        {'module': 'alpha', 'bg': 'https://cdn.example.test/a/misplaced.png'},
        {'module': 'beta', 'icon': 'https://cdn.example.test/a/missing.png'},
        {'module': 'beta', 'icon': 'https://cdn.example.test//a/broken.png'},     # 双斜杠也要归一
        {'module': 'beta', 'pick': '/lib/asset/1'},
        {'module': 'beta', 'cfg': json.dumps({'u': '/screen/cdn-x/a/ok.png'})},  # JSON 字符串里的站内路径
    ]}).encode())
    good = png_bytes()
    W('output/admin/cdn-x/a/ok.png', good)
    W('output/screen/cdn-x/a/ok.png', good)
    W('output/screen/cdn-x/a/misplaced.png', good)          # 只在别的端 —— 静态服务不跨端，算错位
    W('output/admin/cdn-x/a/broken.png', b'\x89PNG\r\n\x1a\n' + b'\0' * 400)
    W('output/screen/cdn-x/a/broken.png', b'<Error><Code>NoSuchKey</Code></Error>' + b' ' * 300)
    W('data/libcache/1.png', good)
    W('data/libcache/2.png', good)

    fails = []
    def expect(cond, msg):
        print(('PASS ' if cond else 'FAIL ') + msg)
        cond or fails.append(msg)

    led = A.Ledger(root)
    items = led.build(integrity=True)
    st = {a['url'].rsplit('/', 1)[-1]: a for a in items}
    expect(st['ok.png']['status'] == 'ok' and st['ok.png']['ref_count'] == 1, '态1 ok（admin 端到位）')
    expect(st['misplaced.png']['status'] == '错位', '态1 错位（只在 screen 端）')
    expect(st['missing.png']['status'] == '缺失', '态1 缺失')
    expect(st['broken.png']['status'] == '损坏', '态1 损坏（PNG 头对但解不开）')
    expect(st['broken.png']['url'] == 'https://cdn.example.test/a/broken.png', '双斜杠归一')
    sc = [a for a in items if a['local_path'] == 'output/screen/cdn-x/a/ok.png']
    expect(len(sc) == 1 and sc[0]['status'] == 'ok', 'JSON 字符串里的站内路径按其端定位')
    lib = {a['library']['id']: a for a in items if a['library']}
    expect(lib[1]['status'] == 'ok' and lib[1]['games'] == ['beta'], '素材库选中值 -> 缓存文件，归属 beta')
    expect(lib[2]['status'] == '未被使用（已缓存）', '素材库未选用 -> 未被使用')
    expect(st['ok.png'].get('sha256') and st['ok.png']['decodable'], 'sha256 + 可解码')
    s = led.write(items)
    expect(os.path.exists(os.path.join(root, 'output/offline_assets/模块/alpha.json')), '各后台独立清单')
    expect({p['status'] for p in s['problems']} == {'错位', '缺失', '损坏'}, 'problems 只列被引用的问题')

    # 只补「错位」（链接），不联网
    led.place([a for a in items if a['status'] == '错位'], delay=0, log=lambda *a: None)
    items2 = A.Ledger(root).build(integrity=True)
    st2 = {a['url'].rsplit('/', 1)[-1]: a for a in items2}
    expect(st2['misplaced.png']['status'] == 'ok', '态2 错位 -> ok（硬链接）')
    expect(st2['broken.png']['status'] == '损坏' and st2['missing.png']['status'] == '缺失', '态2 其余不变')
    expect(A.Ledger(root).other_copies('https://cdn.example.test/a/broken.png') and
           not A.check_decodable(os.path.join(root, 'output/screen/cdn-x/a/broken.png'))[0],
           '错误页副本判不可用（不会被当好副本）')
    import shutil
    shutil.rmtree(root, ignore_errors=True)
    print('%d 项失败' % len(fails) if fails else '全部通过')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
