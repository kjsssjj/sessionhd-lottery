"""adapters.sessionhd —— 思讯互动（sessionhd）站点适配器。

四件站点特有的事：
  site.py     五端 origin / CDN 前缀 / 静态资源前缀
  codec.py    传输层 62 字符表凯撒位移（从原站 JS 逆向）
  auth.py     手机号+密码表单登录
  rebuild.py  离线站重建（Vite hash / uni-app / 五端布局 / serve_shim）

★ 本文件在 import 时把「站点配置 + 编解码」注册进 core（core.context），
  这样 core 其余部分对站点一无所知，换站无需改 core。
"""
from core import context as _core_context

from . import codec as _codec
from . import site as _site

_core_context.register(
    config=_site,
    encrypt=_codec.encrypt_text,
    decrypt=_codec.decrypt_text,
)
