"""core —— 通用采集引擎（对具体站点一无所知）。

判据：本目录内**不得出现任何目标站点的域名或名号**。
拒绝名单由 examples 之外的检查脚本持有，见 scripts/check_purity.py：

    python3 scripts/check_purity.py        # 应为 0 命中

站点知识只有一处入口：core/context.py —— 由适配器 import 时把
「站点配置 + 传输编解码」注册进来；core 其余部分只认接口。
"""
