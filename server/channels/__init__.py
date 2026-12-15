"""channels — 打款 / 物流 / 短信三通道适配器（PURPOSE §4.3 落地）。

三个真实通道全部实现（微信商家转账 APIv3、支付宝单笔转账、快递100/快递鸟、
阿里云/腾讯云短信），默认档位 mock 保证本地开箱闭环；配置走
env（SESSIONHD_*）或 data/channels.json，改完即生效、无需重启。

接入方式（server/extra_routes.py 末尾）：
    import channels
    channels.register(app, types.SimpleNamespace(
        reply=_reply, json_body=_json_body, override_route=_override_route))
"""
from .routes import register

__all__ = ['register']
