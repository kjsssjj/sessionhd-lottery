# sessionhd-lottery（复刻站 · 一体化部署包）

`lott.zb-j.com` 抽奖复刻站：**代码 + 素材库 + 数据** 全在一个发布包里，下载即可一键部署。

## 一键部署（3 步）

在目标机（Linux，root，已装 `python3` + `python3-venv`、最好有 `nginx`/`systemd`）：

```bash
# 1. 只取部署脚本（6KB）
curl -fsSLO https://github.com/kjsssjj/sessionhd-lottery/releases/download/backup-20261215/deploy.sh

# 2. 执行（自动下载 4.4G 分卷 → SHA256 校验 → 解包 → 建 venv → 装 systemd/nginx → 自检）
bash deploy.sh

# 3. 打开
#   后台  http://<IP>/admin/      账号 13385075162 / 12345678
#   大屏  http://<IP>/screen/
```

脚本做的事（可重复执行，旧目录会改名保留）：

1. 从本仓 Release `backup-20261215` 下载 `sessionhd-all-20261215.tar.gz.part-*`（断点续传）
2. 用 `SHA256SUMS` 校验分卷
3. 合并解包到 `/opt/sessionhd-lottery`（代码 + output 静态 + 素材库 + 数据）
4. 再从本仓 `main` 拉最新代码覆盖 `server/ engine/ scripts/` 等（含根路径 `/logout` 修复、`importcj` 导入抽奖）
5. 建 `.venv`、`pip install -r requirements.txt`
6. 生成管理口令 `/root/.sessionhd-admin-token`、写 `sessionhd.service`、配 nginx 反代
7. 自检 10 条路径 + 22 个互动列表数据

> 只想要核心包（2.3MB，无素材库）时：下载 `sessionhd-core.tar.gz`，解包后 `bash restore.sh`。

## 包里有什么

| 内容 | 大小 | 说明 |
|---|---|---|
| `server/ engine/ sxhd/ scripts/` | ~15M | Flask 服务 + 引擎 + 已同步的后端路由（含 `annualdraws`、`importcj` 导入抽奖）|
| `output/` | 3.3G | 原站完整后台 + 简洁后台 + 大屏 + 手机端 + 素材库（cdn-res 2.2G / cdn-static 650M）|
| `data/` | 1.3G | `state.db`（22 个互动列表为原站真实记录）、`material_cache` 796M、`cdn_mirror` 485M |
| `avatar/` | 208M | 头像库 |
| `conf/` | 4K | nginx 配置 + systemd 单元 |
| `deploy.sh` / `restore.sh` | 12K | 一键部署 / 一键还原 |

## 数据说明（2026-12-15）

- 22 个互动玩法列表（20 个游戏 + 上上签 + 红包墙）在 `state.db` 里为**原站真实配置记录**（每类 1 条，能量条 2 条），不再有假种子。
- 互动菜单 102 项（含 annualdraw / shake3d），`GET /m/activity/lottery/annualdraws` 已补。
- 校验脚本：`scripts/verify_sync.py`（22/22 一致）；还原后 `python3 scripts/verify_sync.py` 可复验。

## Release 资产（backup-20261215）

| 文件 | 说明 |
|---|---|
| `sessionhd-all-20261215.tar.gz.part-*` | 一体包分卷（每个 ≤1.9G） |
| `sessionhd-all-20261215.tar.gz.sha256` | 分卷校验（在 `SHA256SUMS` 中） |
| `SHA256SUMS` | 全部资产 sha256 |
| `deploy.sh` | 一键部署脚本 |
| `MANIFEST.md` | 还原说明与资产清单 |
| `sessionhd-core.tar.gz` | 核心包 2.3MB（无素材库，快速起站用）|
| `restore.sh` | core 包的还原脚本 |

## 结构

```
/opt/sessionhd-lottery
├── server/        Flask 服务（app.py / run.py / routes.py）
├── engine/        sxhd 引擎（接口抓取与会话）
├── sxhd/          原站加解密与接口封装
├── scripts/       采集/同步/验收脚本
├── output/        admin / customer / screen / client / clientapp / webapps
├── data/          state.db + 缓存 + 素材
├── avatar/        头像库
└── deploy.sh      一键部署
```
