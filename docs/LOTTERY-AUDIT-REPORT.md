# 抽奖系统全面审计报告（问题清单 + 修复补丁 + 全绿验证）

> 审计对象：`/Users/mac/sessionhd-rebuild`（端口 8819，五端离线复刻）
> 覆盖维度：接口层 / 后台设置页 / 大屏·嘉宾端联动 / 数据一致性 / 端到端闭环
> 参考：`docs/LOTTERY-ANALYSIS-RETRO.md`（历史分析）、`scripts/audit_admin_pages.py`（巡检模式）
> 结论：**发现 7 个真实缺陷（P0×2、P1×3、P2×2），已全部修复；四套回归资产全绿。**

---

## 一、结论摘要

| # | 验证套件 | 覆盖范围 | 结果 |
|---|---|---|---|
| 1 | `scripts/audit_lottery_api.py` | 286 条断言：抽奖族/winning 族 CRUD（GET/POST/PUT/DELETE）、子资源、分页信封、data 类型、加密解密链路 | **286 passed, 0 failed** |
| 2 | `scripts/audit_lottery_ui_save.py` | 10 个代表页**真实 UI 保存**（7 列表页 + 3 单例页），含下拉选项断言、API 回读复核 | **81 passed, 0 failed** |
| 3 | `scripts/audit_lottery_pages.py` | 50 条抽奖/红包奖品后台路由页面巡检 | **失败文案 0 / 接口失败 0 / 空壳页 0**（13 页静态 CDN 404，非接口问题） |
| 4 | `scripts/e2e_lottery_family.py` | 经典抽奖 + 名单抽奖 **WS 全链路闭环**（独立服务 + 临时库，不动演示数据） | **全绿** |
| 5 | `scripts/e2e_lottery.py` | 红包雨族（winning 族）闭环回归 | **全绿** |

页面规模口径：幸运抽奖 18 项 + 红包奖品 9 项 = **27 个功能页**；每条功能页含列表路由与编辑路由，共 **50 条路由**，全部渲染正常。

---

## 二、问题清单（按严重程度排序）

### P0 — 闭环阻塞 / 数据错误

#### P0-1 开奖后奖品库存不扣减（可无限超发）
- **现象**：开奖后 `winning_prize.lastNum`（奖品余量）不变。`settle_lottery` 只扣内存里的 `remaining` 字典，从未写回数据库；服务重启或多轮开奖后奖品库存永不减少，同一奖品可无限重复发放。
- **根因**：`server/lottery_state.py::settle_lottery` 缺少 `UPDATE winning_prize SET lastNum=?` 落库步骤。
- **修复**：开奖事务内对每个奖品循环写回 `lastNum` 并 commit（见第三节补丁①）。
- **验证**：E2E 断言「库存 3 - 中奖 2 = 剩 1」「reset 后恢复 3」。

#### P0-2 抽人数超过库存时产生空奖品中奖记录
- **现象**：轮次中奖人数 num=5 但奖品库存只有 3 时，会抽出 5 个中奖者，其中 2 个奖品字段为空。
- **根因**：`settle_lottery` 未用库存给抽人数封顶。
- **修复**：有奖品配置且 `stock < num` 时强制 `num = stock`（见补丁①）。
- **验证**：E2E 中「中奖人数 = min(num, 库存, 池大小)」断言通过。

### P1 — 功能错误（用户可见）

#### P1-1 嘉宾端「我的奖品」永远为空（返回值类型不匹配）
- **现象**：嘉宾端「我的奖品」列表恒空，即使后台中奖名单有记录。
- **根因**：clientapp 逆向证据 `chunk-b599aaea`：`guest/winning/record` 的响应按**数组**使用（`let n=t||[]; …for(t=0;t<n.length;t++)`），而 `routes.py:484` 桩返回对象 `{status:'ok',message:''}` —— `data` 缺失，前端遍历直接落空。
- **修复**：`server/extra_routes.py` 新增 `/weixin/guest/winning/record` override（`_override_get` 就地替换桩），返回 `{status, message, data:[…]}` 且 `data` 为记录数组，支持 `identify/openid` 过滤（见补丁②）。
- **验证**：E2E 断言「中奖者 1 条 / 未中奖者空数组 / 无身份上下文不泄露他人记录」；HTTP 实测 `data` 为数组。

#### P1-2 开奖后嘉宾端收不到个人中奖记录
- **现象**：大屏开出中奖名单后，中奖嘉宾的 WS 只收到 `over`，收不到 `winning.record`，前端「我的奖品」实时态不更新。
- **根因**：`ws_extra.over_round` 只把 `frame.<cat>.record` 推给大屏，嘉宾通道无开奖后推送。
- **修复**：`ws_extra` 新增 `register_record_channel / push_own_records`；`ws_winning._push_own_records` 按连接会话 `identify` 过滤后**逐人下发**；`over_round` 开奖后调用（见补丁③④）。
- **验证**：E2E 断言「中奖者收到 1 条本人记录，未中奖者 2.5s 内不得收到」。

#### P1-3 `notify_win` 整名单广播导致串号
- **现象**：红包雨/摇大奖等单人即时中奖玩法中，任一嘉宾中奖后所有在线嘉宾的 `winningCount` 都被加一（clientapp 收 `winning.record` 时把 `winningCount` 设为数组长度）。
- **根因**：`notify_win` 把整份中奖记录广播给全部嘉宾连接。
- **修复**：`notify_win` 改走 `push_own_records`，只推给 identify 匹配的连接（见补丁③）。
- **验证**：`e2e_lottery.py`（红包雨族）全量回归全绿，无回归。

### P2 — 一致性与诊断

#### P2-1 中奖记录查询不支持 identify 过滤
- **现象**：无法按嘉宾查个人记录（「我的奖品」与后台筛选共用 `records_page`）。
- **修复**：`records_page` 增加 `identify=?` 过滤分支（见补丁①）。
- **验证**：E2E 三种查询（本人有记录 / 未中奖 / 无身份上下文）全部通过；无身份上下文返回空数组，避免跨嘉宾泄漏。

#### P2-2 `/m/_debug/ws` 只报 winning 族轮次
- **现象**：调试接口的 `rounds` 缺 lottery 族（single/listdraw 等）状态，排障盲区。
- **修复**：`rounds` 扩展为 `CATEGORIES + LOTTERY_CATEGORIES`（见补丁②）。
- **验证**：E2E 断言 `rounds[cat]=='o'`、`winningCount` 计数正确。

---

## 三、修复补丁（文件级摘要）

### ① `server/lottery_state.py`

```python
# settle_lottery：抽人数用库存封顶，防止空奖品超发
stock = sum(remaining.values())
if not num or num <= 0:
    num = stock if stock > 0 else len(guests)
if prizes and stock < num:
    num = stock

# settle_lottery 尾部：奖品余量落库（此前只扣内存，等于库存永不扣减）
for pid, left in remaining.items():
    c.execute("UPDATE winning_prize SET lastNum=? WHERE id=?", (left, pid))
c.commit()

# records_page：支持按嘉宾过滤
if f.get('identify'):
    where.append('identify=?')
    args.append(f['identify'])
```

### ② `server/extra_routes.py`

```python
# 嘉宾端「我的奖品」：覆盖 routes.py 桩，回数组（clientapp 按数组遍历）
def _guest_my_prizes_view():
    a = request.args
    identify = a.get('identify') or a.get('openid') or ''
    page = _ls.records_page({'identify': identify}, 1, 200)
    return _reply({'status': 'ok', 'message': '',
                   'data': page.get('dataList') or []}, request.path)

@app.get('/weixin/guest/winning/record', endpoint='extra_guest_winning_record')
def extra_guest_winning_record():
    return _guest_my_prizes_view()

_override_get('/weixin/guest/winning/record', extra_guest_winning_record)

# _debug/ws：rounds 覆盖两个族
'rounds': {(r.get('category')): r.get('status')
           for r in [_ls.current_round(c)
                     for c in _ls.CATEGORIES + _ls.LOTTERY_CATEGORIES] if r},
```

### ③ `server/ws_extra.py`

```python
_GUEST_RECORD_PUSH = []   # 由 ws_winning 注册：按 identify 下发各自的中奖记录

def register_record_channel(push_fn):
    """★ 不能把整份中奖名单广播给所有嘉宾 —— 客户端收到 winning.record
       会把 winningCount 设成数组长度，别人中奖也会算到自己头上。"""
    if push_fn not in _GUEST_RECORD_PUSH:
        _GUEST_RECORD_PUSH.append(push_fn)

def push_own_records(category, records):
    for fn in list(_GUEST_RECORD_PUSH):
        try:
            fn(category, records)
        except Exception:
            pass

# over_round 尾部：开奖后逐人下发
if winners:
    push_own_records(category, winners)

# notify_win（红包雨等即时中奖）：由广播改为逐人推送
push_own_records(category, [record])
```

### ④ `server/ws_winning.py`

```python
def _push_own_records(category, records):
    """开奖后逐人下发中奖记录：每个连接只收到 identify 匹配的那些。"""
    for ws, sess in list(_SESSIONS.items()):
        if sess.get('code') != category:
            continue
        ident = sess.get('identify') or 'anonymous'
        mine = [r for r in records
                if (r.get('identify') or 'anonymous') == ident]
        if mine:
            _send(ws, 'winning.record', mine)

ws_extra.register_guest_channel(_push)
ws_extra.register_record_channel(_push_own_records)
```

> 生成器纪律：`server/state.py / routes.py / ws.py / run.py` 为生成产物未手改；
> 补充逻辑全部落在 `extra_routes.py`（可手改扩展层）与 `lottery_state/ws_extra/ws_winning`。

---

## 四、五维验证明细

### 4.1 接口层（286 断言全绿）

- **方法完备性**：29 个抽奖资源路径 × GET（列表/单条）/POST/PUT/DELETE/`/reset`/`/status`/`/sort` 全覆盖。
- **返回值形状**：GridList 分页信封 `{pageable,no,size,totalPages,totalElements,dataList}` 与 `pageable:false` 裸数组逐项断言；`frame.<cat>.list` 回数组、`.display/.status` 回轮次对象。
- **加解密链路**：`/m/`、`/weixin/`、`/auth/` 前缀响应均为密文，测试端 `crypto.decrypt_text` 解密后断言 `status=ok`；WS 帧同为密文，双向解密正常。
- **历史 404 清零**：subresources（listdraw/text/records）、lotdraws prize/details 等此前 404 路径已全部实装并由断言锁定。

### 4.2 后台设置页（27 功能页 / 50 路由）

- **页面巡检**（50 路由）：失败文案 0、接口失败 0、空壳 0。
- **真实 UI 保存**（81 断言，10 个代表页）：
  - 列表型：跑马灯 / 经典抽奖 / 名单抽奖 / 押宝抽奖 / 福利抽奖 / 奖券抽奖 / 红包雨 —— 进入列表 → 点「添加轮次」→ 填表 → 点保存 → 捕获 POST/PUT 解密断言 → API 回读 → 回列表见新行 → 清理。
  - 单例型：开盲盒 / 弹珠机 / 幸运100% —— 直接保存并回读比对。
  - 下拉有值：名单抽奖「参与分组」实测选项 `['默认分组']`；排座抽奖/照片抽奖同源下拉在巡检中可见。
- **落盘证据**：如经典抽奖保存 `POST /m/activity/lottery/singles → 200`；幸运100% body 解密 `{"patternCode":"lucky_default", …, "extraData":{"title":"UI审计幸运",…}}` 已持久化。

### 4.3 大屏 / 嘉宾端联动（WS 协议实测）

- 大屏：`frame.<cat>.list → 数组`、`frame.<cat>.display/.status → 轮次对象`、`frame.<cat>.join.enter → 进池广播带 guestId`。幸运抽奖族按协议在 `frame.<cat>.status` 信封中携带中奖名单；非信封玩法可另发 `frame.<cat>.record`。
- 嘉宾：连上即收 `turn(id)`；`prepare.join(_identity)` → `prepare.join.result`；`winning.join.enter`（客户端二次 JSON 编码）→ 大屏收到 `frame.<cat>.join.enter`；开始 → `begin`；结束 → `over` + **仅中奖者**收 `winning.record`。
- 配置保存后大屏/嘉宾均能拉到新轮次（E2E 用后台 POST 的新轮次验证全程）。

### 4.4 数据一致性（E2E 断言）

| 场景 | 配置 | 结果 |
|---|---|---|
| 经典抽奖 | num=2，奖品 1+2（库存 3），池 3 人 | 2 人中奖；库存 3→1；后台 `totalElements=2`；tradeNo `T` 开头、status=0（未核销）；reset 后库存回 3、状态回 `w`、记录清空 |
| 名单抽奖 | num=1，库存 2，池 3 人 | 1 人中奖；库存 2→1；`listdraw/text/records` 回显 1 条；重复「结束」幂等不新增 |
| 跨端同步 | —— | `_debug/ws` rounds[cat]=`o`；中奖名单在 admin HTTP / 大屏 WS / 嘉宾 WS / clientapp 接口四处一致 |

### 4.5 端到端闭环（经典抽奖 + 名单抽奖，双玩法）

后台配置（POST 轮次+奖品）→ 大屏 WS 拉列表并切展示 → 3 嘉宾 WS 进池 → 大屏「开始」（status=i → 嘉宾 begin）→ 大屏「结束」（服务端 settle 开奖）→ 大屏按玩法协议收名单（幸运抽奖族为 status 信封，非信封玩法为 record 帧）→ 嘉宾收 `over` + 个人 `winning.record` → 后台中奖名单回显 → 库存扣减 → 嘉宾端「我的奖品」（身份过滤的 HTTP 数组 + WS 实时；无身份时不泄露记录）→ 重复开奖幂等 → reset 恢复 → DELETE 清理。当前本地独立库 E2E 覆盖 winning 摇奖族、经典抽奖和名单抽奖，测试库需使用不存在的 `--db-path`，运行后保留。

---

## 五、非问题（有证据的排除项）

| 项 | 说明 | 证据 |
|---|---|---|
| 13 页编辑页静态 404 | `/admin/cdn-static/files/docs/download/…`、`/admin/cdn-res/yjhdv3/20250319/…png` 为奖品默认图/图案预览 CDN 素材未存档，页面有兜底、不影响功能与保存 | `output/lottery_page_audit.json` 的 static404 字段（与接口失败分列） |
| 深链编辑页保存后跳「修改密码」页 | 直接以 `#/…/edit` 深链进入时保存后 `router.back()` 落默认页；从列表点「添加轮次」进入则正常回列表 | UI 巡检按真实路径操作，回列表断言通过 |
| 幸运100% 标题不在顶层 `title` | 页面组件绑定 `extraData.title`（Lucky-D5Etjsw4.js `prop:'extraData.title'`），属页面设计 | POST body 解密确认已持久化到 extraData.title |
| 列表页 `.el-table__row = 0` | 抽奖列表页用自定义表格渲染（非 Element 表格），正文含「添加轮次/暂无数据/打开大屏幕」 | 巡检已改为正文长度判定，0 空壳 |
| 押宝抽奖「奖品种类不能小于6」「请输入签名称」 | 源站业务校验，表单需轮次名称 + ≥6 个签（签名称/奖品图片/奖品名称/数量/排序） | UI 巡检按弹窗流程填写后保存成功 |

---

## 六、回归资产与复跑方式

```bash
# 0) 主服务（演示数据）
cd /Users/mac/sessionhd-rebuild && python3 -u server/run.py   # 或既有 8819 实例

# 1) 接口层（286 断言）
python3 scripts/audit_lottery_api.py

# 2) 后台页面 — 真实 UI 保存（81 断言，会自清理测试数据）
python3 scripts/audit_lottery_ui_save.py

# 3) 后台页面 — 50 路由巡检（产出 output/lottery_page_audit.json）
python3 scripts/audit_lottery_pages.py

# 4) E2E 闭环 — 经典抽奖 + 名单抽奖（独立端口 + 临时库，不动演示数据）
python3 scripts/e2e_lottery_family.py --db-path /tmp/lottery-family-run-1.db

# 5) E2E 闭环 — 红包雨族（winning 族）
python3 scripts/e2e_lottery.py --db-path /tmp/lottery-run-1.db
```

---

## 七、遗留与边界说明

1. **静态素材**：13 页编辑页的奖品默认图/图案预览 CDN 404 属素材未存档，非接口缺陷；如需视觉完全一致可后续补存档（不影响任何保存/开奖链路）。
2. **UI 保存覆盖边界**：真实 UI 保存覆盖 10 个代表页（7 列表 + 3 单例），其余 17 个功能页由「50 路由渲染巡检 + 286 接口断言」覆盖；它们共享同一 HudongList/EditForm 源码模板，风险已收敛。
3. **wx/支付宝小程序端**：嘉宾端以 clientapp（H5）为验证口径，小程序复用同一 `/weixin/**` 接口与 WS 协议。

---

*报告生成：2026-11-28 · 审计执行：抽奖系统五维审计（t1–t7）*

## 八、当前全玩法服务端矩阵（2026-12-08）

新增 `scripts/e2e_lottery_all.py`，覆盖 `lottery_state.CATEGORIES` 的 8 个
winning 玩法及 `LOTTERY_CATEGORIES` 的 15 个幸运抽奖玩法。每项使用新的独立
SQLite 库与测试数据目录，验证配置、嘉宾进池、开始/结束 WS 状态帧、实际服务端
开奖、记录可查、奖品库存不超发；并发双击结束只结算一次。winning 族还验证同一
嘉宾重复抽奖会被拒绝。测试库、日志和测试文件目录均保留，不触碰主库。

```bash
.venv/bin/python scripts/e2e_lottery_all.py \
  --db-path /tmp/sessionhd-lottery-all-unique.db
```

当前后台/服务端矩阵 **24/24 通过**：覆盖 23 种玩法的后台新建/读取/更新/删除、
鉴权、开奖协议、导出、操作历史、并发重复抽奖仅产生一条中奖记录、重复结束幂等与
库存；另有作废重抽闭环及 CSV 导出作废/替代记录的判据。
补测发现并修复三处接口问题：CSV 下载曾被 `/m/` 响应改写成密文、后台中奖记录
查询未透传 `includeVoided`、主持作废接口没有返回重开轮次 ID。

这不是 23 个静态大屏页面的浏览器验收：仓库当前缺少 `output/screen/`，因此页面
渲染、动画和真浏览器断线恢复仍待屏幕静态产物可用后运行
`verify_winning_pages.py` 与 `verify_lottery_pages.py` 验收。
两脚本已改为使用唯一的新 SQLite、日志和测试数据目录，拒绝覆盖已存在路径；
缺少 `output/screen/` 时会在启动服务前返回 2，不接触项目数据。
