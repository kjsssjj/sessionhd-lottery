"""media —— 素材 URL 本地化（通用，与具体站点无关）。

站点侧只提供一张「外部主机前缀 -> 本地站内前缀」映射表；本模块负责按
任意结构递归改写（dict / list / 字符串），并处理 CSS `style` 里的
`url(...)` 形态。判定不看键名：素材 URL 可能出现在 image / avatar /
cover / music / video 等任意键下，凡字符串值命中登记前缀即改写。

为什么在**送达层**改写而不是改磁盘存档
--------------------------------------
磁盘采集产物要与线上**字节一致**（A6 字节保真）。改磁盘会让"存档"与
"原件"不可比；改在发响应时，存档仍是原件、页面拿到站内路径。
"""
import re

# 允许引号与空白：实测原站 style 里有 url("https://...gif") 形态
CSS_URL_RE = re.compile(r'url\(\s*["\']?(https?://[^)"\']+)["\']?\s*\)')


def _is_url(s):
    return s.startswith('http://') or s.startswith('https://')


def localize_url(url, host_map):
    """单条 URL：命中登记主机前缀则改写成站内路径，否则原样返回。"""
    for old, new in host_map:
        if url.startswith(old):
            return new + url[len(old):]
    return url


def localize_text(s, host_map):
    """字符串内部**嵌入**的 URL 也改写（前缀命中即替换，出现几次改几次）。

    ★ 2026-12-09 离线巡检实测：只认「整串是 URL」漏掉一大类 —— 原站把素材
      URL 塞在 JSON 字符串里下发：
        "config": "{\\"music\\":{\\"correct\\":\\"https://res.../a.mp3\\"}}"
      解析后 config 的值以 `{` 开头、不是 URL，整串判定放行 -> 断网即裂。
    实测单个响应可残留上百处主机名，全藏在 config 值里（「运行时外链」
    一类缺陷的根因）。
    ★ 双斜杠：原站数据里有 `https://static...com//static/...` 形态（实测
      rhythm 默认素材视频），替换后成 `/admin/cdn-static//static/...`；
      本地静态路由对 `//` 视作不同路径会 404，就地折成单斜杠（幂等）。
    """
    for old, new in host_map:
        if old not in s:
            continue
        s = s.replace(old, new)
        s = s.replace(new + '/', new)     # `com//static` -> `/admin/cdn-*/static`
    return s


def localize(obj, host_map):
    """递归改写：任意字符串（含内嵌 URL / CSS url() 形态）。

    返回新对象，不修改入参（调用方可能还在用原数据）。
    """
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[k] = localize(v, host_map)
        return out
    if isinstance(obj, list):
        return [localize(x, host_map) for x in obj]
    if isinstance(obj, str):
        return localize_text(obj, host_map)
    return obj


def selftest():
    """判据自证：内嵌 URL / 双斜杠 / 幂等 正例 + 未登记主机 负例。

    负例是本表的立身之本：删掉负例，判据就退化成「永远改」的橡皮图章。
    """
    hm = (('https://res.example.com/', '/admin/cdn-res/'),)
    cases = [
        # (说明, 输入, 期望, 正例?)
        ('整串 URL', 'https://res.example.com/a.png',
         '/admin/cdn-res/a.png', True),
        ('config 内嵌 JSON',
         '{"music":{"src":"https://res.example.com/a.mp3"}}',
         '{"music":{"src":"/admin/cdn-res/a.mp3"}}', True),
        ('CSS url() 双引号',
         'body{background:url("https://res.example.com/a.gif")}',
         'body{background:url("/admin/cdn-res/a.gif")}', True),
        ('双斜杠折叠',
         'https://res.example.com//x/a.mp4', '/admin/cdn-res/x/a.mp4', True),
        ('重复调用幂等', '/admin/cdn-res/a.png', '/admin/cdn-res/a.png', True),
        ('未登记主机', 'https://other.example.com/a.png', None, False),
        ('相似主机不带走', 'https://res.example.com.evil.io/a.png', None, False),
    ]
    fails = 0
    for why, src, want, is_pos in cases:
        got = localize(src, hm)
        ok = (got == want) if is_pos else (got == src)
        fails += 0 if ok else 1
        print('  %s %s' % ('✓' if ok else '✗', why))
        if not ok:
            print('      in  -> %r\n      out -> %r' % (src, got))
    print('用例 %d 条，失败 %d 条' % (len(cases), fails))
    return 0 if fails == 0 else 1


if __name__ == '__main__':
    import sys
    sys.exit(selftest())
