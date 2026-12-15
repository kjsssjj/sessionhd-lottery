# 抽奖系统六环节链路审计与线上等价性判定

> 对象：本地复刻站 `/Users/mac/sessionhd-rebuild`（默认 18437） · 审计日 2026-12-03 · **真浏览器补验 2026-12-05**（VAL-2 单页 + VAL-3 全 15 页）
> **线上抓包四层对照 2026-12-05**（VAL-5 `scripts/verify_live_lottery.py`：线上 WS 帧 ↔ REST 存档 ↔ 前端产物 ↔ 本地实现，40 条判据全绿）
> 方法：源码/产物实读 + 临时库独立服务实测 + **原站抓包解密**对照
> 证据等级：每条结论后标【实测】/【产物】/【推断】/【待验】
> 纪律：**不把【推断】写成事实；不用「能渲染」代替「真能用」；尽量给反例**

---

## 0. 现状快照（可复现）

### 0.1 三条 e2e 的退出码

| 脚本 | 退出码 | 输出尾行 | 能否作为本地判据 |
|---|---|---|---|
| `scripts/e2e_lottery.py` | **0** | `✓ 抽奖闭环回归全部通过`（**101 ✓**，2026-12-05 复跑） | 能（独立服务 + 临时库） |
| `scripts/e2e_lottery_family.py` | **0** | `✓ 幸运抽奖族闭环回归全部通过`（**106 ✓**，2026-12-05 复跑） | 能（同上） |
| `scripts/verify_lottery_screen.py` | **0** | `=== VAL-2：16/16 通过 ===`（2026-12-05 最终版） | 能（**真浏览器**驱动原站大屏产物 + 本地服务；临时库 5221；含名单种子化/无裸 record/中奖弹窗姓名断言） |
| `scripts/verify_lottery_pages.py` | **0** | `=== VAL-3：137/137 通过，15 页 ===`（2026-12-05 最终版） | 能（**真浏览器**逐页打开 15 个 lottery 玩法页；临时库 5222；需真实活动前置，见 §3） |
| `scripts/verify_live_lottery.py` | **0** | `=== VAL-5：40/40 通过 ===`（2026-12-05） | 能（**只读存档 + 临时库**：线上 WS 帧/REST 存档/前端产物/本地实现四层；不驱动浏览器） |
| `scripts/e2e_winning.py --run` | **1** | `playwright ... connect_over_cdp: ECONNREFUSED 127.0.0.1:9222` | **不能**：环境不可用（Chrome CDP 未起）；且脚本 `BASE=https://client.sessionhd.com`、`SCREEN_URL=https://screen.sessionhd.com`，**目标为线上站**，`--run` 会真改线上轮次状态，本次未执行【实测/产物】 |

★ **快照的局限**：两条本地 e2e 用的是 `capability/lottery_harness.WS`（自建客户端）。
它们证明的是「服务端 ↔ 自建客户端」自洽，**不能单独证明原站前端能正确消费**。
凡涉及前端消费形状的结论，下文单列证据来源（线上抓包 / 前端产物 / 待验）。

### 0.2 本次补充实测（临时库，不碰主库）

起法：`SESSIONHD_STATE_DB=data/tmp/p4_lottery_rebuild.db SESSIONHD_PORT=5210` + `server/run.py`
（`data/tmp/` 已 gitignore；roster 文件在探针 finally 中还原）

| 编号 | 断言 | 结果 |
|---|---|---|
| P1 | 3 个奖品建轮 → GET 逐字段回读，`level/weight/probability` 经 `winning_prize.extra` 保真 | 通过【实测】 |
| P2 | 库存=1：第 1 次抽奖 `100 中奖`，第 2 次 **`104 奖品抽完`**；`lastNum=0`、记录 1 条；大屏 `frame.<cat>.join` 与嘉宾 `winning.record` 同 `tradeNo` | 通过【实测】 |
| P3 | 名单导入回读：`id` > 导入前 max、姓名==实发值、`totalElements +1` | 通过【实测】 |
| P4-1 | 名单导入 3 人 → `winning_guest` 池 **仍为 0** | 通过【实测】 |
| P4-2 | 2 人经 WS 进池 → 大屏结束 settle 抽 2 人；中奖 identify == WS 进池者，**名单 3 人一个没中**；两人各收自己的 `winning.record` | 通过【实测】 |
| P4-3 | kill 服务 → 同库重启 → 轮次 `status=o`、2 条中奖记录 `tradeNo` 逐条一致 | 通过【实测】 |
| P4-4 | 同分类再开一轮 → DB 中 `status='i'` **仅新轮一行**，旧轮仍 `o` | 通过【实测】 |
| P4-5 | winning 族 `duration=5` 进行中轮次跨重启 → 首条大屏连接后按 `startTime` 补算并自动 `o` | 通过【实测】 |

P3 教训：先前对 `/m/activity/winning/<plural>/entry/list` 发 GET 得 **404** ——
当时该动作只存在于 WS 层（`frame.<cat>.entry.list`）；HTTP 层已于 2026-12-05 补上（见 §7 P3 条），
但教训不变：**判据先问「查的是哪一层」**，否则得出假结论【实测】。

★ 表中 P4-1/P4-2 是**名单→池桥接之前**的快照；2026-12-05 桥接后 `_settle_candidates` 按玩法取源，
「名单 3 人一个没中」不再成立（VAL-2 实测：无 WS 进池仍从名单抽出 2 人）。

### 0.3 真值落点（先分清，避免查错层）

| 数据 | 落点 | 说明 |
|---|---|---|
| 轮次 / 奖品 / 中奖记录 / 参与池 | **`data/state.db` 四表** `winning_round` / `winning_prize` / `winning_record` / `winning_guest` | 抽奖主链真值【产物】 |
| 名单（文字/座位/照片） | `data/lottery_listdraw_rosters.json` | 2026-12-05 起为开奖候选**首选数据源**（listdraw/seatdraw/photodraw，见环节 2）【产物】 |
| 盲盒/弹珠机/幸运100% 配置 | `data/lottery_configs.json`（含 levels/prizes） | 单例，不走轮次表【产物】 |
| 奖券 | `data/lottery_tickets.json` | CRUD + ticketdraw 开奖候选源（有 guestId 的券）【产物】 |
| 活动项设置 | `data/lottery_hudong_settings.json` | 按 hudongCode【产物】 |
| 红包总榜 | `data/lottery_overall.json` | 单例【产物】 |
| 后台访客/签到 | `data/guests_stash.json` + `guest` 表 | 2026-12-05 起为开奖候选兜底（guest 表，见环节 2）【产物】 |

主库现状：`winning_round 196 · winning_prize 196 · winning_record 2 · winning_guest 24005`【产物】。
注意：`winning_record` 只有 2 条 —— 第③层「能承载真实活动」不能被这张表证明。

---

## 1. 抽奖设置（配置层）

### 三行式

**能力**：后台可对 **8 个 winning 族 + 15 个幸运抽奖族** 做轮次 CRUD（新建/保存/排序/展示/暂停/重置/删除/奖品暂存），
外加 3 个单例配置（lucky/box/pachinko）、红包总榜、按 hudongCode 的活动项设置。轮次字段落 `winning_round` 24 列，
未知字段（`level/weight/probability/num/...`）整包进 `payload`，奖品未知字段进 `winning_prize.extra`。

**判据**：`POST /m/activity/winning/<plural>`（或 `/m/activity/lottery/<set>`）带 3 个奖品 →
`GET` 回读逐字段一致、`lastNum==num`、`tradeNo` 以 `O` 开头；`PUT` 轻量保存（只带 `tradeNo/num`）后扩展字段不丢。

**反例（现在会失败）**：① 同一**轮次**双标签并发保存仍是后写覆盖（`_stash_key(base,rid)` 已按轮次分桶，
跨轮次互吞已修，见 §7；同轮覆盖属正常 last-write-wins，无冲突提示）；
② `photodraws` 与 `listdraw/photos` 映射同一 category（`extra_routes.py:1398-1408`），两页并发保存互相覆盖轮次。

### 调用链路

```
admin 产物 WinningEdit-*.js / LotteryEdit-*.js
  └─ POST|PUT /m/activity/winning/<plural>            server/extra_routes.py:624  extra_winning_rounds
     或 POST|PUT /m/activity/lottery/<set>            server/extra_routes.py:1455 _register_lottery
        ├─ _json_body()  明文/密文/引号壳/二次编码     server/extra_routes.py:596
        └─ lottery_state.save_round(cat, body, rid)   server/lottery_state.py:350
             ├─ winning_round  UPSERT（未知字段→payload）
             └─ _replace_prizes() 按 tradeNo 匹配旧行、保留旧 extra
                                                       server/lottery_state.py:415
奖品暂存：/prize → data/lottery_prize_stash.json（按 base 分桶）  extra_routes.py:1496-1518
单例：/m/activity/lottery/{lucky,box,pachinko} → data/lottery_configs.json  extra_routes.py:1855+
      /m/activity/winning/overall → data/lottery_overall.json               extra_routes.py:1362
      /m/activity/hudong/setting?hudongCode= → data/lottery_hudong_settings.json extra_routes.py:2210+
```

### 证据

- 【实测】P1：3 奖品建轮 + 逐字段回读通过；SQLite 3 行、`level/weight/probability` 在 `extra` 列。
- 【产物】后台调用形状（数组 vs 对象、DELETE body=行、双斜杠奖券路径、`/clear` 用 POST）逐条来自 admin 构建产物注释与实读，见 `extra_routes.py:579-591`、`2153-2195`。
- 【产物】`_override_route` 陷阱：routes.py 先注册的同路径桩会遮蔽新路由（Werkzeug 取先注册者），必须在注册后按方法就地替换 `view_function`（`extra_routes.py:692-699`、`1540-1549`）。
- 【产物】线上 `frame.rain.status` 帧内轮次对象 29 键（含 `winningPrizeList/hudongJoinGroup/remainder`），与本地 `_round_to_dict`+`round_view` 字段集同源（见环节 3/6）。

### 等价性：**接口层等价；暂存分桶已修；仍剩双路径同 category 一处边角**

- 后台 16 条轮次路径（13 组 + listdraw 三子集）+ 3 单例 + overall + hudong setting 全部有处理【产物】。
- 暂存桶并发已修（`_stash_key(base,rid)` 按 `hudongId/roundId` 分桶；链路判据 H1-H5 实测通过）；
  仍剩「photodraws 与 listdraw/photos 同 category」一处边角（反例②）【产物】。

---

## 2. 名单管理（listdraw / seatdraw / photodraw）

### 三行式

**能力**：按分组维护名单（文字/座位/照片三套），支持分页筛选、multipart 导入（`listdrawRosterList[i].name/.mobile/.weight`）、
`cover=1` 清空、`uniqueIndex` 覆盖；名单落 `data/lottery_listdraw_rosters.json`，分组落 `lottery_listdraw_groups.json`。

**判据**：导入 3 人 → `GET .../rosters` 回读 `totalElements==3`、姓名逐字、`id` 递增；
导入前后查 `winning_guest WHERE category=<抽奖码>` 计数 **不变**。

**反例（现在会失败）**：①（原反例已消解，2026-12-05）修复前「导入名单后一结算就抽 0 人」——
`settle` 只读 `winning_guest` 池而全仓无代码把 roster 写进池；现由 `_settle_candidates` 按玩法取源修复
（`server/lottery_state.py:1073-1146`）。②（已修，2026-12-05）**候选集曾是并集而非严格名单**：名单行之后
**无条件并入** `winning_guest` 池与 `guest` 签到表，名单外签到用户也能中「名单抽奖」——线上实抓
（VAL-5 L1-11/L1-13：record.rosterId 全部落在 status(i).rosterIdList / roster.list 名单行内）否证并集语义；
现改为**主源非空 → 严格只用主源；主源为空才兜底**（`lottery_state.py:1133-1146`），判据 VAL-5 L4-15
（造名单外池/签到用户 + 抽满全部候选：修复前抽出 6 人含名单外、修复后 4 人全名单 —— 两态自证）。

### 调用链路

```
admin 产物 ListdrawRoster-*.js
  └─ POST .../listdraw/<part>/rosters/import   extra_routes.py:1676 _import
       └─ data/lottery_listdraw_rosters.json   （仅 JSON）
大屏连接（渲染层）
  └─ ws_extra.seed_default_round → push_roster_lists   server/ws_extra.py:302,459-475
       └─ broadcast <cat>.roster.list（末批空数组=完成信号）→ 页面 store
大屏开奖（取人层，2026-12-05 起）
  └─ ws_extra.over_round → ls.settle_lottery → _settle_candidates(c, cat, already)
       ├─ listdraw/seatdraw/photodraw → roster JSON（text/seat/photo）  lottery_state.py:1106-1113
       ├─ ticketdraw → 已领券（guestId 非空）                            lottery_state.py:1114-1119
       ├─ danmaku → barrage_state 弹幕发送者                             lottery_state.py:1120-1132
       └─ 主源为空才兜底：winning_guest 池 + guest 签到表                lottery_state.py:1135-1146
          （主源非空 → strict=True 直接返回，名单外用户不参与）
```

### 证据

- 【实测·修复前】P4-1：导入 3 人后 `winning_guest` 池 = 0；P4-2：名单 3 人在开奖中**一个没中**，中奖者全是 WS 进池者
  （桥接前快照；桥接后同一造数会抽到名单人，见下条与 VAL-2）。
- 【实测·真浏览器】2026-12-05（桥接前）：大屏页拿到 roster（`rosterIdList` 非空、画面滚动「张三/李四」），
  但同一轮 `settle` 仍从空池抽 0 人 —— 渲染层已通、取人层未通，两层分开报数。
  **桥接后（同日）**：VAL-2 临时库无 WS 进池，listdraw 开奖仍抽出 2 人，start 信封 `rosterIdList`
  与 `data/lottery_listdraw_rosters.json` 的文本名单 4 人 id 一致。
- 【产物·桥接前】roster 曾与池无桥接（`grep -rn roster server/*.py | grep -v extra_routes` 无命中）；
  现 roster 读取住在 `lottery_state._roster_rows`（`lottery_state.py:1062`）。`guests_stash.json` 导入/签到
  仍只写 JSON + `guest` 表（`state.signin()`，`server/state.py:39`），桥接方式是把 `guest` 表作为候选兜底并入。
- 【实测·线上，2026-12-05】取池来源已实抓（VAL-5 L1-9/L1-11/L1-13）：线上 seatdraw `status(i).rosterIdList=[5913657,5913656]`
  恰为 seat 名单行 id，且 `status(o).listdrawRecordList[].rosterId` 与它逐项相等；listdraw 的 record.rosterId(5884093)
  ∈ `listdraw.roster.list` 名单帧行 id。→ 线上「名单抽奖从名单取人」成立，本地严格名单化与之对齐【实测】。
  存档：`data/tmp/live_seatdraw_frames.json`、`data/tmp/live_listdraw_frames.json`、`data/tmp/live_listdraw_end2.json`。

### 等价性：**等价（2026-12-05）：取池来源线上实抓吻合，候选集已严格名单化**

本地按「从名单抽」实现（`_settle_candidates`：listdraw/seatdraw/photodraw 读名单，ticketdraw 读已领券，
danmaku 读弹幕发送者），线上抓包证明语义一致（record.rosterId ⊂ status(i).rosterIdList / roster.list 名单行）。
候选集原并集问题已修：主源非空 → 严格只用主源（`ticketdraw`/`danmaku` 的严格化属【推断】——
沿用同一语义但尚未抓线上，见 §7 残余）。判据：VAL-5 L1-11/L1-13/L4-15（两态自证）+ VAL-2 16/16。

---

## 3. 启动 / 激活

### 三行式

**能力**：大屏发 `frame.<cat>.status`（winning 族上行/下行 `data` 均为轮次对象；lottery 族上下行是 dataKey 信封，见下）→ 服务端 `start_round`：
同分类其余 `i` 强制 `o` → 当前置 `i`、`display='1'`、写 `startTime` → 广播 `frame.<cat>.status` + 向嘉宾推 `begin` + 挂 `duration` 计时器。
后台另有 `/m/activity/winning/<cat>/start|over` 兜底入口。
**lottery 族信封**（2026-12-05 修复并**分帧**，`server/ws_extra.py` 的 `lottery_view`）：
`{<dataKey.hudong>: 轮次对象}` + 分帧：**开始(i)帧只带 `<idList>: [候选 id…]`；结束(o)帧只带记录列表**。
两键**不能同帧**——`guestWinningRecordList` 即使为 `[]` 也 truthy，会抢占 `fillPhotodrawData` 的 idList
id→对象转换分支（VAL-3 实测：idList 保持裸 id → 引擎 players=[id] → `t.photo.indexOf` 崩）。
页面 `toggleStatus` 读 `i[dataKey.hudong].status`；`idList` 是抽奖动画候选集（页面 `start(t)` 循环取 `t[e%t.length]`），
`recordList` 是结束后中奖回显。大屏连接时另推 `<cat>.roster.list` 喂名单 store（不推则页面抽到空对象：name/头像空白，不崩但不可用）。

**判据**：发送后 DB `winning_round.status='i'` 且 `startTime` 非空；同分类 `status='i'` 行数恒 ≤ 1；
大屏收到广播 `data.status==='i'`（winning 族）/ `data.listdraw.status==='i'` 且 `listdraw.rosterIdList` 非空（lottery 族）；
嘉宾收到 `begin`；**真浏览器**点开始后按钮变「停 止」、页面渲染出名单人名、控制 台无 `TypeError`；
**VAL-3 全 15 页**：每页「参与池非空 → 开始(i) → 收到 status → 信封分帧 → 无契约错误 → 结束(o) → record 形状」10 条全过。

**反例（现在会失败）**：
①（原反例已消解，2026-12-05）lottery 族 `i` 轮跨重启曾不自愈（`_resume_rounds` 只遍历 `CATEGORIES`）；
现覆盖两族，判据 `scripts/check_lottery_restart.py` 实测 PASS（重启后连大屏 WS → `o`）。
② `frame.<cat>.status` 不带 `id` 时按 `current_round` 启发式选轮（`ws_extra.py:245-255` 一带）；若历史脏数据里同分类有多条 `i`，会操作到非预期那条。
③（原反例已消解，2026-12-05）`activate_lottery.py` 曾把 `status` 写成 `'1'`；现保持草稿 `w`、只改 `display='1'`
（状态机只认 `w/i/o`，见 `scripts/activate_lottery.py` 注释）。

### 调用链路（线上形状已对照）

```
大屏 chunk-f5ccecaa.29936264.js @~36040
  start(): e.status="i"; $bus.sendFrameMessage(hudongCode+".status", e)   ← 整轮次对象
  over():  t.status="o"; t.complete="1"; sendFrameMessage(hudongCode+".status", t)
      └─ index.29936264.js sendMessage(): data = JSON.stringify(e)          ← 上行 data 是字符串
          └─ /ws/screen/communication → server/ws.py:45 _handle
              └─ ws_extra.handle → _handle_inner  act=='status'             server/ws_extra.py:612 / 697-715
                  ├─ P = _as_obj(payload)  ← 字符串 json.loads 成 dict      server/ws_extra.py:572
                  └─ ws_extra.start_round(cat, P['id'])                     server/ws_extra.py:514
                       ├─ ls.start_round   其余 i→o、当前 i、startTime      lottery_state.py:511
                       ├─ broadcast frame.<cat>.status
                       │     winning 族 = 裸轮次对象（线上 IN 帧逐键对照）
                       │     lottery 族 = lottery_view() 信封  ws_extra.py:523,449-456
                       ├─ push_guests(cat,'begin')
                       └─ _arm_timer(duration)（dur>0 才挂）
后台兜底：POST /m/activity/winning/<cat>/start|over   extra_routes.py:2338-2355
```

### 证据

- 【实测】P4-4：同分类同时只有一个 `i`。
- 【产物·线上】`data/real/lottery_trace_start.json` 解密后：
  **OUT** `{"router":"frame.rain.status","data":"{...}"}`（data 是字符串）；
  **IN** `{"router":"frame.rain.status","result":{"status":"ok","data":{...}}}`，data 为**裸轮次对象 29 键**（无包装）。
  → 本地 `_as_obj` 解析字符串上行、广播裸对象下行，与该帧**形状一致**。
- 【产物·本地】`round_view` 补 `remainder`（`lottery_state.py:903`），与线上 IN 帧字段一致。
- 【实测·真浏览器】lottery 族下行**不是**裸对象，而是 dataKey 信封 —— 与 winning 族相反。
  证据链（2026-12-05，`scripts/verify_lottery_screen.py`，本地 5221 临时库）：
  修前发裸轮次对象 → 控制台 `TypeError: Cannot read properties of undefined (reading 'status')`，
  完整堆栈 `at a.toggleStatus (chunk-332ce0cf.29936264.js:1:4130) at e.value (index.js:1:185110) at e.socket.onmessage`；
  `$bus.eventHandler['listdraw.status']` 存在且是 bound function（8a1d 包装版，非裸版）。
  → `.status` 的真实消费者是包装版 `toggleStatus`，它读 `i[this.dataKey.hudong]`；裸版只被 lotdraw/welfare 使用。
- 【实测·真浏览器】修复后同一探针 **12/12 通过**（当时版本；后续扩到 16/16）：`data.listdraw.status=='i'`、`rosterIdList=[62910031,62910032]`、
  大屏按钮出现「停 止」、页面渲染出「张三/李四」、无契约错误；结束帧信封带 `listdrawRecordList`。
  同一脚本修前 8/11 = 判据自证（不是橡皮图章）。截图 `data/tmp/val2_before.png` / `val2_started.png` / `val2_over.png`。
- 【实测·真浏览器 · VAL-3】全 **15 个 lottery 玩法页**（当时 10 判据/页，150/150；最终版判据合并后 137/137，见 §0.1）（`scripts/verify_lottery_pages.py`，
  2026-12-05，退出码 0，输出 `data/tmp/val3_full3.out`）。每页覆盖「造数 / 参与池 / 上行帧 /
  收到 status / 信封分帧 / 无契约错误 ×2 / record 形状 / 结束形状」。本轮据此修掉四处会让原站页面崩溃的形状：
  - **blessdraw `reading 'stop'`**：空 guestIdList → 引擎 `start([])` 早退不建 yoyoTween，`over()` 无条件
    `yoyoTween.stop()`（原站同版 JS 同样会崩）→ 属**真实活动前置**：用 guest WS 进池 3 人（`winning.join.enter`
    → `pool_join`），并以大屏 `entry.list` 回读自查；不改 JS、不绕判据。
  - **photodraw `reading 'indexOf'`**：status 帧同帧带 `guestWinningRecordList:[]`（truthy）抢占 idList 转换 →
    `lottery_view` **分帧**（i 只带 idList、o 只带记录）；清空 photo 桶同理是活动前置，用真实 roster 接口
    （`POST /m/activity/lottery/listdraw/photo/rosters`）种 2 行、跑完逐字节还原。
  - **lotdraw `reading 'signName'` / `e.forEach is not a function`**：奖品行被
    `packetRechargeStatus==='paid'` 过滤（缺则列表空 → 除零 → `reading 'image'`），`createLotdrawElement`
    无兜底读 `t.extraData.signName`（原站后台 LotdrawEdit 保证，缺省从 24 词池随机）；且 `lotdraw.detail`
    期望**中奖记录数组**（回轮次对象即 `e.forEach` 崩）。修法：`_prize_to_dict` 兜 'paid'+extraData 形状、
    `_replace_prizes` 写入时按词池补 signName、detail 分支对 lotdraw+lotdrawId 回 `records_for_round`。
  - 分帧判据不只 VAL-3 自证：VAL-2（listdraw）与两条 e2e 在改后复跑全绿（16/16、101 ✓、106 ✓）。
- 【产物】信封键名来源：`output/screen/js` 各 chunk 反读 dataKey —— listdraw/seatdraw `{hudong:'listdraw',idList:'rosterIdList',recordList:'listdrawRecordList'}`、
  photodraw `{hudong:'photodraw',idList:'photodrawDetailIdList',…}`、ticketdraw `{hudong:'ticketdraw',idList:'ticketIdList',…}`、
  danmaku `{hudong:'luckydraw',idList:'messageIdList',…}`、其余 luckydraw 组 `{hudong:'luckydraw',idList:'guestIdList',…}`；
  `fillListdrawData` 用 `messageHandler.<cat>.get(id)` 把 id 数组换成对象。
- 【实测·线上，2026-12-05】listdraw/seatdraw 的 IN/OUT 帧已抓到（VAL-5 L1-3…L1-12）：
  `status(i)` 信封 = `{listdraw, rosterIdList}`、`status(o)` 信封 = `{listdraw, listdrawRecordList}`，两键**不同帧**；
  结束**无**裸 `frame.<cat>.record` 广播（RECV record 均为应答且无 data）。与本地 `lottery_view` 分帧逐键一致。
  残余：线上帧未覆盖全部 15 个玩法（仅 listdraw/seatdraw 实抓），其余依据前端产物反读 + VAL-3 真浏览器消费。

### 等价性：**winning 族等价；lottery 族 2026-12-05 修复后等价（listdraw 真浏览器 16/16；全 15 页 VAL-3 137/137；跨重启自愈实测 PASS；线上 IN 帧对照 VAL-5 40/40）**

> 这一节是「自测通过 ≠ 真前端可用」的教科书案例：`e2e_lottery.py` 101 项断言在修前全绿，
> 而原站前端在同一形状下必崩。判据必须落在**真前端消费**这一层，HTTP 200 / 自建客户端自洽都不算。

---

## 4. 抽奖执行与中奖判定

### 三行式

**能力**：两条执行路径——
① **winning 族个人点抽**：嘉宾 WS 发 `join` → `draw()` 判定 → 落 `winning_record`、扣 `lastNum`；
② **幸运抽奖族大屏开奖**：大屏结束 → `settle_lottery()` 从参与池随机抽 `num` 人（库存封顶），逐条写记录并回写余量。
判定码：`102 未开始 / 103 已结束 / 105 超次数 / 101|106 概率未中 / 104 奖品抽完 / 100 中奖`。

**判据**：`odds=1` 必中 `100`；库存耗尽返回 `104` 而不是静默成功；`maxDrawCount`/`repeatDraw=0|1` 生效；
`settle` 抽人数 = `min(num, 库存, 池大小)`；中奖记录 `tradeNo` 以 `T` 开头。

**反例（现在会失败）**：
①（已修）`odds>1` 未中码曾本地 101/106 二选一；现固定 `101`（`lottery_state.py:1014-1015`），
`106` 专表「未配奖品」且判定在概率之前。线上后端 101 原文未存档，前端 W resultMap 里 106 与 101 同句
（VAL-5 L3-4）→ 用户可见层一致，后端码层【推断】；
② 随机源是 Python `random`（无种子、不可审计），无法证明与线上概率分布等价【推断】；
③（已消解）名单/签到/奖券/弹幕已接入开奖候选池，且主源非空严格不并池——见环节 2 反例①②。

### 调用链路

```
嘉宾 clientapp chunk-82248a87.29934208.js
  turn 到达 → prepare.join{_identity} → prepare.join.result[票据]
  点击 → join{_identity}
    └─ /ws/winning?hudongCode=<cat>  server/ws_winning.py:160 _serve
        └─ ls.draw(cat, identify)    server/lottery_state.py:750
             ├─ 102/103/105 前置判定
             ├─ odds>1 → 101|106
             ├─ SELECT winning_prize ... lastNum>0 ORDER BY sort,id LIMIT 1 → 无则 104
             └─ INSERT winning_record(T 号) + lastNum-1（同一事务）
        └─ 100 → ws_extra.notify_win → frame.<cat>.join 广播 + 个人 winning.record

大屏结束
  └─ ws_extra.over_round → ls.over_round → is_lottery ? ls.settle_lottery
       ├─ guests = winning_guest WHERE category=?（排除已中）
       ├─ num = payload.num；有奖品时封顶到库存
       ├─ random.shuffle → 逐个 INSERT（奖品按 sort 扣减）
       └─ 余量写回 winning_prize.lastNum        lottery_state.py:830-900
```

### 证据

- 【实测】P2：库存=1 → 第 2 次 `104`；`lastNum=0`；记录 1 条。
- 【实测】P4-2：`settle` 抽 2 人、库存 5→3、两位各 1 条个人记录。
- 【实测】两条 e2e：`odds=1` 必中 100；第二次 105；`repeatDraw=0` 二轮 105 / `=2` 独立轮 100【实测】。
- 【实测·分层，2026-12-05】逐码对照（VAL-5 L2/L3/L4）：① 后端 106 原文 = `{"status":"106","message":"数据不存在"}`
  （`data/decrypted/weixin__winning__scan__join.json`）；② 前端两套 resultMap 逐字：scan 页 `M={102,103,105}`
  + 兜底「很遗憾，未中奖」，W 类 8 码（含 104「手速太慢，就差一点」、106 与 101 同句）；两套 105 文案不同
  → **服务端 message 不是用户可见文案的唯一来源**；③ 本地 `_MSG` 6 码与 W resultMap 逐字一致、106 与后端原文一致。
  残余：101-105/200 的**线上后端 message 字符串无存档**（需在线构造 8 种活动状态并写线上中奖记录，
  成本/收益不成立），仅前端层已对照——层次分开报数，不混判。

### 等价性：**核心判定顺序等价（闭环实测）；逐码文案前端层等价（2026-12-05 实抓对照），后端 101-105/200 原文仍【推断】**

---

## 5. 结果推送与奖品发放

### 三行式

**能力**：中奖即时推 `frame.<cat>.join`（大屏累加 winnerList）；结束推送**按族分形状**（2026-12-05 线上实抓）：
winning 族 = 裸 `frame.<cat>.record`（数组）+ `frame.<cat>.status(o)`；lottery 信封族 = **只推** `status(o)` 信封
（记录住 `listdrawRecordList`/`photodrawDetailList`… 里），**无裸 record 广播**；
嘉宾通道按 `identify` 逐人下发 `winning.record`（不串号）；后台中奖名单分页/统计/核销(got)/白名单；嘉宾端「我的奖品」回**数组**。

**判据**：两位中奖者各收 1 条且 `identify` 匹配；大屏 `frame.<cat>.record` 与嘉宾记录 `tradeNo` 一致；
`POST .../records/got {tradeNo}` 后 `status` 变已核销；`GET /weixin/guest/winning/record` 的 `data` 是数组。

**反例（现在会失败）**：
① **红包/实物没有真实发放渠道**：核销页（`/verify/winning`）与发放流水（pending→sent）已落地，
但中奖 8.88 元红包不会真的打款、实物无物流对接；`packetRechargeType/distributionMethod` 仅作奖品字段透传。
**状态 = 用户调度暂缓（2026-12-05 明示「真实打款/物流/短信渠道先不做」）**——不写成「无解」，
按 PURPOSE §3 属待实现功能；恢复时从「发放流水 → 真实渠道适配器」接入【产物/调度】。
②（已修，2026-12-05）ticketdraw 发券：`/weixin/lottery/ticketdraw/ticket`（我的券）+ `/join`（领券并映射 guestId），
判据 `check_lottery_chain.py` A1-A5；线上存档 `data/decrypted/weixin__lottery__ticketdraw__join.json` 为对照。
③（已修，2026-12-05）`entry.list` 已补 HTTP 层：`/m/activity/{winning,lottery}/<plural>/entry/list` 回真实参与池，
判据 `check_lottery_chain.py` D1-D4。

### 调用链路

```
中奖瞬间
  ws_winning.join.result(status=100) → ws_extra.notify_win(record)
    ├─ broadcast frame.<cat>.join          （大屏 winnerList 累加）
    └─ push_own_records → _push_own_records 按 identify 过滤   ws_winning.py:111
结束
  ws_extra.over_round
    ├─ winning 族：broadcast frame.<cat>.record (数组)
    ├─ 两族：broadcast frame.<cat>.status (o)
    │    信封族 data = lottery_view() 记录帧（线上实抓无裸 record）
    ├─ push_guests('over')
    └─ push_own_records(winners)          ws_extra.py:530-563
后台
  GET /m/activity/guest/winning/records        extra_routes.py:2383
  POST .../records/got  → ls.mark_got          lottery_state.py:683
  POST .../records/whitelist → ls.set_whitelist lottery_state.py:692
嘉宾端
  GET /weixin/guest/winning/record → data=[...] extra_routes.py:2447
```

### 证据

- 【实测】P4-2：两人各收自己的 1 条，`tradeNo` 与库一致；P4-3 重启后仍一致。
- 【产物】clientapp `winningCount=i.length`（`chunk-82248a87`）——前端把 `winning.record` 的 data 当数组消费，本地回数组。
- 【产物】线上奖品字段：`packetRechargeType/packetRechargeStatus/distributionMethod/tradeNo(O)/num/lastNum`
  （`data/real/lottery_trace_start.json` IN 帧）→ 本地仅存字段不执行打款。
- 【产物】`/weixin/lottery/ticketdraw/join` 线上响应存档 `data/decrypted/weixin__lottery__ticketdraw__join.json`（"奖券领取完毕"）。
- 【实测·线上，2026-12-05】结束形状（VAL-5 L1-16/L1-17）：线上 RECV 侧没有任何裸 record 广播；`frame.listdraw.record`
  只有**上行请求**与无 data 的应答（页面 `onRecord` 走 falsy 分支）。本地 `over_round` 信封族只广播 `status` 一帧
  （VAL-5 L4-9/L4-10），修前多推的裸 record 已删——否则页面同一批记录会消费两遍。

### 等价性：**推送等价（含结束形状线上对照）；发放部分等价（发券/核销/流水已本地化；真实渠道按用户调度暂缓）**

按 `docs/PURPOSE.md` §3，付费闸门属「**待实现功能**」，不是「无解」；真实打款/物流/短信渠道用户已明示**暂缓**
（2026-12-05），恢复前第③层「能承载真实活动」在渠道维度不报满——其余维度（核销/流水/状态机）已闭环。

---

## 6. 多轮次与生命周期

### 三行式

**能力**：多轮次（sort/display/reset/delete 级联删除奖品与记录）、暂停（isPaused）、
计时器自动结束、**重启恢复**（两族均按 `startTime` 补算剩余，已超时立即 over）、reset 恢复 `lastNum=num` 并清记录。

**判据**：reset 后 `lastNum==num` 且记录清空；删除轮次级联清奖品/记录；重启后 `o` 轮与记录不丢；
同分类再开新轮，旧轮不被改写；两族进行中轮次重启后都能自动结束（`check_lottery_restart.py`）。

**反例（现在会失败）**：
② `reset_round` 直接清记录（`lottery_state.py:488` 起），**已核销记录一并消失**，审计链断裂；线上是否允许 reset 清核销未证【待验】；
③ 删除轮次级联会物理删除中奖记录，无软删/归档【产物】。
（原反例①「lottery 族跨重启不自动结束」已消解，2026-12-05，判据 `check_lottery_restart.py`。）

### 调用链路

```
PUT <base>/reset    → ls.reset_round      extra_routes.py:654 / 1482 → lottery_state.py:488
POST <base>/sort    → ls.sort_rounds      extra_routes.py:662 → lottery_state.py:471
PUT <base>/status   → ls.set_paused       extra_routes.py:669 → lottery_state.py:481
DELETE <base>       → ls.delete_round     extra_routes.py:642 → lottery_state.py:448（级联）
计时器              → ws_extra._arm_timer / _cancel_timer
重启恢复            → ws.py:96 seed_default_round → ws_extra._resume_rounds  ws_extra.py:297/338
```

### 证据

- 【实测】P4-3（重启后 `o` + 2 条记录 + tradeNo 一致）、P4-4（互斥）、P4-5（winning 族计时器自愈）。
- 【实测】两条 e2e：reset 余量恢复、删除级联、重复 start 不叠加计时器。
- 【产物】`_resume_rounds` 已覆盖两族（`ws_extra.py`）：`tuple(ls.CATEGORIES) + tuple(c for c in ls.LOTTERY_CATEGORIES if c not in ls.CATEGORIES)`，按 startTime 补算剩余或立即 over。
  —— 原缺口「lottery 族 i 轮跨重启不自愈」已消解；判据 `scripts/check_lottery_restart.py`（2026-12-05 实测 PASS）。

### 等价性：**winning 族等价（含跨重启）；lottery 族等价（含跨重启自愈，2026-12-05）**

---

## 7. 等价性总表与缺口排序

| # | 环节 | winning 族（8） | 幸运抽奖族（15） | 根因 / 备注 |
|---|---|---|---|---|
| 1 | 抽奖设置 | 等价 | 等价 | 边角：暂存桶并发（已按 `base@rid` 分桶） |
| 2 | 名单管理 | — | **等价（2026-12-05）**：名单/签到/奖券/弹幕按玩法接入候选池，主源非空严格不并池 | `_settle_candidates`：listdraw=文本名单、seatdraw=排座、photodraw=相册、ticketdraw=已领券、danmaku=弹幕发送者；空主源才兜底池/签到。线上取池来源已实抓吻合（VAL-5 L1-11/L1-13），并集问题判据 L4-15 两态自证 |
| 3 | 启动 / 激活 | 等价（线上 IN/OUT 帧形状已对照） | **等价**（信封分帧 + roster 推送；listdraw 真浏览器 16/16、全 15 页 VAL-3 137/137，2026-12-05）+ **跨重启自愈（同日实测 PASS）** | 见 §3 证据链；反例①③已消解；线上 listdraw/seatdraw IN/OUT 帧逐键对照（VAL-5 L1-3…L1-12） |
| 4 | 执行 / 判定 | 等价（闭环实测） | 等价（闭环实测） | 101/106/104 语义已分离；逐码文案前端层已对照（VAL-5 L3），后端 101-105/200 原文无存档【推断】；概率随机源不可审计【推断】 |
| 5 | 推送 / 发放 | 等价 | 等价（核销页 + 发放流水 + 状态机，2026-12-05；结束形状线上对照） | 真实打款/物流/短信渠道：用户调度暂缓（2026-12-05），属 PURPOSE §3 待实现项，不写成「无解」 |
| 6 | 多轮次 / 生命周期 | 等价（含重启自愈） | **等价（含重启自愈，2026-12-05 实测）** | `_resume_rounds` 已覆盖两族 |

### 缺口排序（按「能否承载真实活动」）

| 优先级 | 缺口（原） | 现状（2026-12-05） | 判据 / 证据 |
|---|---|---|---|
| **P0** | 名单/签到不入参与池 | **已修**：`_settle_candidates` 按玩法取数据源；主源非空严格只用主源，空才兜底池/签到 | 【实测】VAL-2：临时库无 WS 进池，listdraw 开奖仍抽出 2 人；start 信封 rosterIdList=文本名单 4 人。线上取池来源已实抓吻合（VAL-5 L1-11/L1-13）；并集问题判据 VAL-5 L4-15（修复前 6 人含名单外 / 修复后 4 人全名单） |
| **P1** | luckydraw 组 `guestIdList` 与前端 guest store 不同源 | **已修**：`pool_join` 不再写 `100000+gid`，新行落 guest 表 id，旧行能对上就改正 | 【实测】VAL-3 全 15 页 137/137（luckydraw 页在内，guestIdList 走 pool_list）。转盘昵称逐人核对未做【待验】 |
| P1 | ticketdraw 发券接口缺失 | **已修**：`/weixin/lottery/ticketdraw/ticket`（我的券）+ `/join`（领券并映射 guestId），cookie 身份 `sessionhd_identify` | 【实测】`scripts/check_lottery_chain.py` A1-A5（领券→回读→匿名 cookie 粘住） |
| P1 | lottery 族 `i` 轮跨重启不自愈 | **已修**：`_resume_rounds` 覆盖两族，按 startTime 补算剩余/立即 over | 【实测】`scripts/check_lottery_restart.py`：重启后未连 WS 前 `i` → 连大屏 WS 后 `o`，PASS |
| P1 | 真实发放通道 | **部分实现 + 用户调度暂缓**（2026-12-05 明示「真实打款/物流/短信渠先不做」）：核销 url 本地化 + `/verify/winning` 核销页 + 发放流水（pending→sent）+ 领取状态机已落地；真实渠道待恢复时接入 | 【实测】check_lottery_chain B1/C1-C7。【调度】非无解、非缺口催促项；恢复入口 = 发放流水 → 渠道适配器 |
| P2 | 奖品暂存按 base 分桶 | **已修**：`_stash_key(base, rid)` 按 `hudongId/roundId` 分桶；保存轮次只并本桶 | 【实测】check_lottery_chain H1-H5（A/B 桶隔离、全局桶零污染、保存 A 不清 B） |
| P2 | 101/106 语义与概率分布 | **已修（语义）**：固定 101=概率未中 / 106=未配奖品（判定先于概率）/ 104=库存抽完，不再随机二选一 | 【实测】`e2e_lottery.py`（101）、`e2e_lottery_family.py`（106）退出码 0；逐码文案前端层已对照（VAL-5 L3），后端 101-105/200 原文无存档【推断】；随机源不可审计【推断】 |
| P2 | `activate_lottery.py` 写 `status='1'` | **已修**：保持草稿 `w`，只改 display='1'；注释记录状态机只认 w/i/o | 【产物】`scripts/activate_lottery.py` |
| P2 | danmaku 无弹幕消息源 | **已修**：`barrage_state` 落库；ws/chat 上行转信封入流；`_waiting_ids('danmaku')` 走弹幕发送者 | 【实测】check_lottery_chain F1/G1/G2；VAL-3 danmaku 页含在 137/137 |
| P3 | `entry.list` 无 HTTP 层 | **已修**：`/m/activity/{winning,lottery}/<plural>/entry/list` 回真实参与池 | 【实测】check_lottery_chain D1-D4（lottery/winning/danmaku 池 + 未知类别 failure） |
| P3 | 媒体素材层缺 1 条 | **已消解（非素材缺失）**：补采 3 个 mp3；`no supported sources` 真因是造数轮次 `patternCode=''` → materials 全空 → `louderBgmAudio()` 对空 src 调 `play()`（库内无 catch） | 【实测】mp4/mp3 在盘且 200/206；造数补真实图案 code 后 VAL-2 16/16、媒体层 0 条；VAL-3 listdraw 无 media note。线上创建默认 patternCode 待验 |

### 线上验证状态（2026-12-05 已补，VAL-5 40/40）

1. **名单抽奖取池来源** —— ✅ 已抓线上并对照：`seatdraw status(i).rosterIdList` == seat 名单行、
   `status(o).listdrawRecordList[].rosterId` 与之逐项相等；`listdraw` record.rosterId ∈ roster.list 名单行。
   → 「从名单抽」成立。本地已同步改为**严格名单化**（主源非空不并池），判据 VAL-5 L1-9/L1-11/L1-13/L4-15。
   线上副作用（实抓时必须）：listdraw 99502 抽 1 人（record 1965267）；seatdraw 99916 新建并抽 2 人
   （record 1965268/1965269）；seat 名单 +2 行「排座验证甲/乙」（`data/lottery_listdraw_rosters.json`，已还原）。
2. **lottery 族下行形状** —— ✅ 已闭环（本地 + 线上两侧）：真浏览器 VAL-2 16/16、VAL-3 137/137；
   线上 IN/OUT 帧（listdraw/seatdraw）与本地 `lottery_view` 分帧逐键一致（VAL-5 L1-3…L1-12）。
   残余：线上只实抓了 listdraw/seatdraw 两个玩法，其余 13 个依据前端产物反读 + VAL-3 真浏览器消费。
3. **逐码文案** —— 前端层 ✅（scan 页 3 码 + 兜底、W 类 8 码逐字，两套 105 不同）；后端 106 ✅ 原文存档；
   后端 101-105/200 原文无存档【推断】（需在线构造 8 种状态，成本/收益不成立）。

---

## 8. 复现命令

```bash
cd /Users/mac/sessionhd-rebuild

# 现状快照（两条本地判据 + VAL-2 真浏览器）
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  scripts/e2e_lottery.py          # 期望 EXIT=0，101 ✓
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  scripts/e2e_lottery_family.py   # 期望 EXIT=0，106 ✓

# VAL-2 真浏览器（信封 + 名单渲染 + 中奖弹窗姓名 + 无裸 record；临时库 5221；名单种子化后还原）
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  scripts/verify_lottery_screen.py   # 期望末行「=== VAL-2：16/16 通过 ===」

# VAL-3 真浏览器全 15 页（信封族结束 = 无裸 record；临时库 5222；真实活动前置：guest WS 进池 + photo 名册，跑完还原）
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  scripts/verify_lottery_pages.py    # 期望末行「=== VAL-3：137/137 通过，15 页 ===」，退出码 0

# VAL-5 线上抓包四层对照（只读存档 + 临时库；40 条判据，含严格名单化两态自证）
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  scripts/verify_live_lottery.py     # 期望末行「=== VAL-5：40/40 通过 ===」，退出码 0

# 链路等价（跑在主服务 18437 的现库 data/state.db；27 项链路断言，跑完恢复现场）
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  scripts/check_lottery_chain.py     # 期望末行「RESULT 27 / 27」，退出码 0

# 跨重启自愈（新临时库：建轮→start→重启→连大屏 WS→断言自动结束；库与日志保留）
.venv/bin/python scripts/check_lottery_restart.py \
  --db-path /tmp/sessionhd-lottery-restart-run-1.db
# 期望末行「=== RESTART-RESUME: PASS ===」，退出码 0；重复运行请改用新的 db-path

# 本文 P1-P4（临时库，端口 5210，不碰 data/state.db）
env -u PYTHONPATH -u VIRTUAL_ENV /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
  data/tmp/p4_probe.py           # 期望末行「✓ P4 全部断言通过」

# 线上帧对照（只读，不写线上）
env -u PYTHONPATH /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 - <<'PY'
import json
o=json.load(open('data/real/lottery_trace_start.json'))
for f in o['frames']:
    if f.get('router')=='frame.rain.status':
        print(f['dir'], f.get('plain','')[:120])
PY
```

### 判据文件依赖（防漏提交）

| 文件 | git 状态（2026-12-05） | 说明 |
|---|---|---|
| `scripts/e2e_lottery.py` · `scripts/e2e_lottery_family.py` · `scripts/e2e_signin.py` | 已跟踪 | e2e 入口 |
| `scripts/verify_lottery_screen.py` | **新增·未跟踪** | VAL-2 真浏览器判据 |
| `scripts/verify_lottery_pages.py` | **新增·未跟踪** | VAL-3 全 15 页真浏览器判据（含真实活动前置造数/还原） |
| `scripts/verify_live_lottery.py` | **新增·未跟踪** | VAL-5 线上抓包四层对照（L1 WS 帧 / L2 REST 存档 / L3 前端产物 / L4 本地实现） |
| `scripts/check_lottery_chain.py` | **新增·未跟踪** | 27 项链路判据（奖券/核销+流水/entry.list/get-record/chat 历史/ws 弹幕/暂存分桶）；跑前自造缺失数据、跑完恢复现场 |
| `scripts/check_lottery_restart.py` | **新增·未跟踪** | lottery 族跨重启自愈判据（临时库 5227，不碰主库） |
| `capability/lottery_harness.py` · `capability/__init__.py` · `sxhd/crypto.py` | 已跟踪 | 客户端/解密 |
| `capability/lottery_cases.py` | **未跟踪（风险）** | 两条 e2e 都 import 它 —— 不入库则 clone 后判据跑不起来；已核无凭据/手机号/真实 id |

> 下次提交请**精确 add**（勿用 `git add -A`，工作区有非本会话改动）。

---

## 9. 结论（一句话版）

2026-12-05 收口后：抽奖主链「配置 → 启动 → 判定 → 推送 → 多轮」六环节全部有**可证伪的闭环实测**，
winning 族与幸运抽奖族在本地均达到**行为等价**，且 lottery 族关键形状已有**线上抓包逐键对照**（VAL-5 40/40）：

- **名单/签到/奖券/弹幕已入开奖候选池，且主源非空严格不并池**（`_settle_candidates`）：
  VAL-2 真实浏览器 16/16；VAL-5 L4-15 两态自证（修复前抽出名单外用户→失败，修复后全名单）＋
  线上取池来源实抓吻合（L1-11/L1-13）；链路判据 `check_lottery_chain.py` 27/27。
- **结束形状按族分**：信封族只推 `status(o)`，线上无裸 record 广播（VAL-5 L1-16/L1-17 = 本地 L4-9/L4-10）。
- **lottery 族跨重启已自愈**（`_resume_rounds` 覆盖两族）：`check_lottery_restart.py` PASS
  （重启后未连 WS 前 `i` → 连大屏 WS 后 `o`）。
- **媒体告警非素材缺失**：真因是造数 `patternCode=''` → materials 全空 → 库内 `louder()` 对空 src
  调 `play()` 无 catch；补真实图案 code 后 VAL-2 16/16、媒体层 0 条，VAL-3 listdraw 全绿。

仍未证 / 未实现（不夸大）：

- 线上后端 101-105/200 的 **message 原文无存档**【推断】（前端 resultMap 层已逐字对照 VAL-5 L3）；
  概率随机源不可审计【推断】；
- 线上只实抓 listdraw/seatdraw 两玩法，其余 13 个玩法形状依据前端产物反读 + VAL-3 真浏览器消费；
- 真实打款/物流/短信渠道属 `docs/PURPOSE.md` §3 **待实现功能**，用户已明示**暂缓（2026-12-05）**——
  核销页 + 发放流水 + 状态机已落地，渠道未接前第③层在渠道维度不报满。

判据纪律不变：HTTP 200 / 大屏能渲染 / 自建客户端自洽，均不作为等价证据。
本报告的每条结论以「判据查到的层」为准 —— 线上帧对照（`lottery_trace_start.json`）、
真浏览器消费（VAL-2/VAL-3）、落库回读（P1-P4 / check_lottery_chain）三者分开报数，永不相加。
