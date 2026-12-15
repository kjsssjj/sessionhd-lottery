# 原站 m.sessionhd.com 全面扫描报告

扫描时间：2026-12-14（UTC）
账号：13385075162（密码登录，已登录成功）
通道：本机直连原站不通（TCP 443 超时），改走中国出口 HTTP 代理 `114.249.221.157:8888`

## 一、范围与结果

- 原站 `/customer/` 后台 Vue Router 路由表：**343 条**（去重后 hash 路由 **267 条**）全部巡检
- 导航错误：0
- 控制台报错：33 条（多数为 404 资源或空数据态，非致命）
- 请求失败：9 条
- 正文长度 <150 的薄页面：34 条（多为 detail/result 类需带活动 id 的页面）
- 采到的接口：**247** 个（全部为 GET）
- 登录页 js/css 资源 79 个：本地复刻仓全部已有，0 缺

## 二、与复刻站（lott.zb-j.com）的差异

菜单项：原站 121 vs 复刻 119，缺 2 项：

| 菜单路由 | 说明 |
| --- | --- |
| `/activity/game/shake3d` | 3D 摇一摇 |
| `/activity/lottery/annualdraw` | 年度抽奖 |

接口比对（把原站扫描采到的 247 个端点拿去打复刻站）：

- 200：222 个
- 404：25 个，其中 24 个是路径含 `undefined` 的扫描工件（无活动 id），**真正缺的只有 1 个**：
  - `GET /m/activity/lottery/annualdraws` → 复刻站 404
- 相关原站端点（原站 200）：`/m/activity/game/shake3d/details`、`/m/activity/game/shake3ds`、`/m/activity/game/shake3ds/prize`（复刻站这几个是 200，只是菜单路由缺）

## 四、结论修正 + 补齐（2026-12-15）

"缺 2 菜单" 的真实原因不是前端缺代码：
- 复刻站前端就是原站同一份 bundle（assets 同哈希、Vue Router 343 条，含 shake3d/annualdraw 路由）
- 菜单来自 `GET /m/customer/activity/setup/current` → `data.activityHudongList`；复刻站这份是旧快照（100 项，缺 annualdraw / shake3d），原站现在是 102 项
- 24 个 `undefined` 404 全部是扫描工件：原站自己对这些 URL 也回 404（26 条 undefined 请求全为 404），两边一致

已做补齐（备份 `server/routes.py.bak-20261215`）：
1. `setup/current` 的 activityHudongList 100 → 102（按 sort 插入 annualdraw 6605 / shake3d 7735，与原站顺序一致）
2. 新增 `GET /m/activity/lottery/annualdraws`（原站回空信封 `{"status":"ok","message":""}`）

验证：菜单 121 项（含 3D摇一摇、年会抽奖）；4 条相关路由 0 报错；接口比对 223/247 200（剩 24 个全是 undefined 占位）。

## 三、产出文件

- `/opt/sessionhd-lottery/data/m_scan_routes.jsonl` — 267 条路由逐条巡检记录
- `/opt/sessionhd-lottery/data/m_scan_apis.json` — 248 行接口清单（状态+方法+URL）
- `/opt/sessionhd-lottery/data/m_replica_api_check.json` — 复刻站接口比对结果
- `/root/.m_sessionhd_state.json` — 原站登录态（Playwright storage_state，可复用）

## 四、脚本

- `scripts/m_login.py` — 密码登录并保存 storage_state
- `scripts/m_menu.py` — 抓菜单 121 项 + Vue Router 343 条
- `scripts/m_scan_routes.py` — 全路由巡检（可断点续跑）
- `scripts/m_check_replica_api.py` — 接口比对

## 五、22 个互动列表补齐真实数据（2026-12-15，方案2）

原站实测：22 个列表各建了 1 条真实记录（energybars 原有 565346 + 新建 584927，共 2 条），复刻站在此之前每个列表是 4 条假种子。

- 新建记录（原站 id）：answers 11796、beats 584908、boomys 584911、circletouchs 584912、cornucopias 584913、energybars 584927、hecombines 584914、horizontals 584915、jumpings 584929、lightups 584969、lrclicks 584917、lrslides 584918、moneys 584920、rhythms 584921、shake3ds 584922、shoots 584923、slices 584924、sports 584925、tugofwars 584956、verticals 584926、lotdraws 576、welfares 763
- 重复记录已删：beats 584910、horizontals 584916（DELETE /m/activity/game/<plural>，加密 body）
- 抓取：`scripts/orig_lists_now.py` → `data/orig_lists_now.json`
- 写入复刻站：`scripts/sync_real_rounds.py`（备份 `data/state.db.bak-20261215-seed`），按 category 清旧种再写真实记录
- 验收：`scripts/verify_sync.py` → same 22 / diff 0（name、patternCode、extraData 全一致）；详情接口 GET /m/activity/game/beats/<id> 可读 43 字段
