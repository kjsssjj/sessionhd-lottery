"""思讯 sessionhd 的素材主机映射（站点知识）+ core 通用改写的组合入口。

五端页面里的素材 URL 全是原站主机；离线时必须换成本地 `/admin/cdn-*`
（素材只存 output/admin 一份，`/<端>/cdn-*` 是同源绝对路径，任何端页面
都能加载，避免五端各存几千份）。判定不看键名，凡值以登记主机前缀开头
即改写 —— 素材 URL 可能出现在任意键下。

★ 两个 `_reply` 出口必须共用这一份：实测 A7，只有 extra_routes 挂了
  本地化时，生成接口 setup / skins / categories 残留 1013 处原站主机
  （655 / 250 / 108）。
"""
from core.media import CSS_URL_RE, localize
from core.media import localize_url as _localize_url

MEDIA_HOST_MAP = (
    ('https://res.sessionhd.newstartjx.com/', '/admin/cdn-res/'),
    ('https://static.newstartjx.com/', '/admin/cdn-static/'),
    ('https://sessionhd.oss-cn-shanghai.aliyuncs.com/', '/admin/cdn-oss/'),
    # 深圳两桶（2026-12-02 补登）：test 桶放前 —— 名字更长更具体，
    # 虽然与前缀不互相包含，显式顺序可防将来改成聚合匹配时误配。
    ('https://newstartjx-test.oss-cn-shenzhen.aliyuncs.com/',
     '/admin/cdn-oss-sz-test/'),
    ('https://newstartjx.oss-cn-shenzhen.aliyuncs.com/',
     '/admin/cdn-oss-sz/'),
)


def localize_url(url):
    return _localize_url(url, MEDIA_HOST_MAP)


def localize_media(obj):
    return localize(obj, MEDIA_HOST_MAP)
