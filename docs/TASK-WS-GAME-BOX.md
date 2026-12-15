# 任务：补全嘉宾游戏通道 /ws/game 与 /ws/box

> 派发：2026-12-10，用户指定由 Qoder 执行。完成后在本文末尾追加「结果」一节。

## 背景（已核实）

- 全玩法真浏览器整局验收（`scripts/verify_games_e2e.py`，提交 22fc272）结果：53 个玩法里 23 个全绿，**28 个「不可验」**。
- 28 个是：23 个趣味游戏（eliminate、sing、answer、ccard、energybar、horizontal、vertical、money、lrclick、lrslide、circletouch、hecombine、tugofwar、boomy、lightup、shoot、slice、beat、jumping、puzzle、rhythm、sport、cornucopia）、积分赛/排行榜（points、ranking）、盲盒/幸运100%/弹珠机（box、lucky、pachinko）。
- 根因：手机端代码连 `ws/game` 和 `ws/box?hudongCode=box`（在 `output/client/js/` 的 chunk 里，grep `url:"ws/game`、`ws/box`），但 `server/run.py` 的 dispatch 只分流了 `/ws/winning`、`/ws/aloneGrade`、`/ws/aloneVote`、`/ws/chat`（`server/ws_winning.py`）和支付通道（`server/ws_pay.py`），其余 `/ws/*` 都落到大屏协议的 `ws.handler`。嘉宾参与不了，结束没有成绩、不会产生中奖记录。

## 要做的

1. **读线协议**：从手机端 chunk 和大屏 chunk（`output/screen/js/`）读出消息格式、加密信封（参考 `sxhd/crypto.py`、`server/ws_winning.py`）、加入/上报分数/开始/结束/排名的消息名。有原站抓包存档先用存档（`data/tmp/`、`data/real/` 下的 live_*frames*），不要凭空猜。
2. **实现**：照 `ws_winning.app_if_owns` 的模式，写 `server/ws_game.py`（必要时加 `server/ws_box.py`），在 `run.py` 用同样的 try/import 钩子分流。轮次、奖品、中奖记录复用 `server/lottery_state.py` 和 `server/game_family.py`，不另起一套存储。
3. **联动链路**：大屏开始 → 嘉宾收到开始 → 嘉宾上报分数 → 大屏实时排名 → 结束按 rankedTop 选人，写中奖记录、扣奖品余量 → 嘉宾收到结果。**开奖前手机端不能拿到别人的中奖结果。**
4. **验收**：`scripts/verify_games_e2e.py` 原来 28 个「不可验」的，逐个改成真参与（一个大屏页 + 至少 2 个手机页），结束后核对：中奖记录 == 排名前 N == 大屏弹窗。至少要真过：一个个人类（如 shoot）、answer、tugofwar（团队）、box。每个修复要有修前红、修后绿的证据，截图放 `output/evidence/games-e2e/<玩法>/`。
5. **回归保持全绿**：
   - `python3 scripts/verify_games_e2e.py`（原来的 23 个不能变红）
   - `python3 scripts/verify_lamp.py`
   - `python3 scripts/verify_stage_routes.py`、`verify_stage_control.py`、`verify_stage_recovery.py`
   - `python3 scripts/e2e_lottery_all.py`
   - `python3 -m pytest -q scripts/test_stage.py scripts/test_console.py scripts/test_ui_security.py`

## 约束

- **不对常驻服务 127.0.0.1:18437 开抽**，那是用户的真实数据；一律用 `capability/runtime_kit.py` 起临时根（照 `scripts/verify_lamp.py`）。
- 本机内存紧（18GB）：浏览器测试串行，同一时间只开一个 Chromium，测完就关，临时服务全部停掉。开跑前看 `memory_pressure | tail -1`，系统可用内存低于 15% 就暂停。
- 改了 server 代码，要让常驻服务生效只用 `launchctl kickstart -k gui/$(id -u)/com.sessionhd.replica`，不改 launchd 配置；管理口令在 plist 里，不回显、不落盘。
- Git：每个修复单独提交，只提交自己改的文件，快进推 origin main；不 force push，不切分支，提交前看 status/diff。同目录还有 Claude 会话在工作，别人未提交的文件不要一起提交。
- 打款、短信、物流保持本地模拟，不接真实通道。
- 中文汇报，先结论后证据；验不了的写明原因，不许算通过。

## 已知另外两个红灯（不在本任务范围，顺手看到可记录）

- lotdraw：结束后轮次仍是 i、0 条记录，大屏报 `Cannot read properties of undefined (reading 'drawable')`。
- welfare：落库 5 人，但结束画面没显示中奖人。
