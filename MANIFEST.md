# sessionhd-lottery · backup-20261215（一体化部署包）

打包时间：2026-12-15（代码由 deploy.sh 在解包后用 GitHub main 覆盖到最新）
来源：HK 87.83.64.149 `lott.zb-j.com`（复刻站，端口 18437）

## 一键部署

```bash
curl -fsSLO https://github.com/kjsssjj/sessionhd-lottery/releases/download/backup-20261215/deploy.sh
bash deploy.sh        # 下载 3 个分卷(4.4G) → 校验 → 解包 → venv → systemd/nginx → 自检
```

- 目标机：Linux root，`python3`+`python3-venv`；`nginx`/`systemd` 可选
- 解包位置：`/opt/sessionhd-lottery`（旧目录自动改名 `.old-<时间戳>`）
- 解包后自动下载本仓 main 分支，覆盖 `server/ engine/ scripts/ capability/ sxhd/ deploy/ docs/` + `output/screen/importcj/index.html` + `data/importcj_go_initdata.json`（含根路径 `/logout` 修复与 importcj 导入抽奖）
- 自检：10 条 HTTP 路径 + 22 个互动列表有数据

## 资产清单

| 文件 | 大小 | 说明 |
|---|---|---|
| `sessionhd-all-20261215.tar.gz.part-00/01/02` | 4.47G | 一体包（代码+output 静态+素材库+数据+头像），每卷 ≤1.9G |
| `deploy.sh` | 7K | 一键部署脚本 |
| `SHA256SUMS` | — | 上述资产的 sha256 |
| `sessionhd-core.tar.gz` | 2.3M | 核心包（无素材库，快速起站） |
| `restore.sh` | 4K | 核心包还原脚本 |
| `MANIFEST.md` | — | 本文件 |

## 包里内容

```
sessionhd-lottery/
├── server/ engine/ sxhd/ scripts/  代码（含 22 真实列表同步/验收脚本）
├── output/                         3.3G：admin/customer/screen/client/clientapp/webapps + 素材库 cdn-res 2.2G / cdn-static 650M
├── data/                           1.3G：state.db(131 轮次 · 22 类真实记录) + material_cache 796M + cdn_mirror 485M
├── avatar/                         208M 头像库
├── conf/                           nginx 反代 + systemd 单元
├── deploy.sh / restore.sh          一键部署 / 还原
└── README.md
```

## 入口与凭据

- 后台：`http://<IP>/admin/` 账号 `13385075162` 口令 `12345678`
- 大屏：`http://<IP>/screen/`
- 管理口令：`/root/.sessionhd-admin-token`（deploy 自动生成）
