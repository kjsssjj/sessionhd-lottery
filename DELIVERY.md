# sessionhd 抽奖系统 · 交付包（2026-12-12）

解压即用的**离线交付版**：源码 + 五端页面产物 + 861 件公开素材库 + 演示就绪种子库 + 部署脚本。

## 一键启动

```bash
# 前置：Python 3.11，pip install -r requirements.txt（见仓库根）
HOST=0.0.0.0 SESSIONHD_PORT=18437 ./start.sh
```

- 后台：`http://<host>:18437/admin/#/activity/setup/hudong`（102 项互动功能全开）
- 大屏：`http://<host>:18437/screen/index.html#/signin`（场景可切 `#/book` 签到簿、`#/lottery/...`）
- 手机端：`/client/`、`/clientapp/`、`/webapps/`

## 自检

```bash
./verify_delivery.sh http://127.0.0.1:18437   # 8 个路径全 200
python3 scripts/e2e_lottery_all.py --db-path /tmp/lot.db --port 5400   # 24 项全玩法矩阵
python3 scripts/e2e_lottery_all.py --selftest                          # 三端对账判定 7/7
python3 scripts/verify_full_event.py                                   # 完整彩排 16/16（临时实例）
```

## 种演示数据（源码仓/本包均适用）

```bash
./start.sh                                            # 先起服务
BASE=http://127.0.0.1:18437 ./scripts/seed_demo.sh     # 自动等就绪 + PYTHONPATH=engine
```

## 演示数据（就绪态）

- 246 个轮次（全部 `status=w`）、0 条中奖记录、4900 名合成嘉宾（49 类 × 100）
- 获奖/打款/核销流水为空；核销授权未申请
- 重新种演示态：`python3 scripts/config_games_default.py --verify-only`（只验证）或按主仓文档重建

## 内容清单

| 目录 | 说明 |
|---|---|
| `server/ sxhd/ engine/ capability/ scripts/ docs/` | 完整源码（含生成器引擎快照） |
| `output/{admin,screen,client,clientapp,webapps}` | 五端构建产物（离线本地化） |
| `data/material_cache/` | 公开素材库 861 件（png/mp3/jpg/mp4/gif） |
| `data/state.db` + `data/*.json` | 演示种子库与配置（**已剔除**登录凭据/账号表/Cookie） |
| `deploy/` | Dockerfile / compose / Caddy 样例 |
| `avatar/` | 头像池（合成头像） |

## 安全边界

- 交付包内**不含**任何真实账号密码、Cookie、token（已扫描确认；`admin_login.json`/`customers*.json` 未打包）
- 公网部署请设置 `SESSIONHD_ADMIN_TOKEN`（后台/写接口 401 保护），并只暴露 80/443
- 素材库为原站公开素材缓存，仅供研究/学习/交付使用，请勿公开再分发
