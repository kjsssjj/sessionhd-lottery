> 本文件从 AGENTS.md 迁出（2026-12-10 瘦身，内容原样未删改）。

## 必须知道的坑（每条都踩过）

1. **`/m/setup` 线上成功响应是「引号密文」（text/plain）**，不是明文（2026-12-06 直连实测
   推翻旧结论）。前端 axios 拦截器解包后才 resolve；只有**失败信封（status!=ok）才是明文 JSON**。
   本地由 `serve_shim` ①f 按路径族包装（`/m/` `/auth/` `/required` `/alone/setup` = 引号密文；
   `/weixin/` `/verifier/` `/alone/<游戏>` = 裸 token+application/json）。改之前大屏验收
   `verify_screen_routes.py` 3/3 + `audit_screen.py` 0 问题两态自证。旧结论「必须明文」是
   把「本地未做包装」误当成线上事实。
2. **WS 地址**：原站用 `location.hostname`（不含端口），本地必须补丁成 `location.host`。
3. **大屏启动命令真身 = `frame.<cat>.status`** —— 漏了 `status` 就永不启动。
4. **前端请求体是密文**（`X1lw…`）：业务端点必须 `_payload()` 先明文后解密，否则 `get_json()` 得空 `{}`。
   **★ 而且密文是被 JSON 再包一层的** —— body 形如 `"X1lw…"`（**带引号**）。
   `json.loads` 对它会**成功**返回一个 `str`，老代码随即 `return {}` → **解密分支永远走不到**。
   这正是 **C8 的隐形失效**（修前签到名字静默落「访客」）。判据只能是**落库值 == 前端实发值**，
   绝不是「HTTP 200」。修法：解析结果是 `str` 时，把它**再当密文解一层**。
5. **写端点不能被镜像遮蔽**：业务处理器挂**无前缀**路径，前端一律带 `/weixin` 前缀
   （`baseURL='/'+($platform||'weixin')`）→ 会落镜像罐头 → **200 但一行不落库**。
6. **字段名**：线上用 `realName`（**没有 `nickname`**）；少映射就静默落默认「访客」。
7. **`browser-harness` 是从 stdin 读 Python 的**，不是子命令 CLI。
   它的硬前提：扫各浏览器 profile 目录找 `DevToolsActivePort`，找不到就报
   `fatal: DevToolsActivePort not found`。修法（实测可用）：
   ```bash
   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
     --remote-debugging-port=9222 --user-data-dir=/tmp/bu-chrome --no-first-run about:blank
   BU_CDP_WS=$(curl -s http://127.0.0.1:9222/json/version \
     | python3 -c "import sys,json;print(json.load(sys.stdin)['webSocketDebuggerUrl'])")
   ```
   ★ 但 `~/replica-engine/core/transcript.py` 与 E2E 脚本走的是 **playwright**，**不需要**它。
8. **`crypto.py`**：明文 → base64 → 62 字符表凯撒位移，前缀 1 字符记 shift。
9. 转录器：钩子必须在**导航之前**注入；CDP 手工必须**同 target** `goto`（`new_tab` 会丢钩子）。
10. **长会话 + 快模型会退化**；且**余额不足会让整轮零输出**（`grep -iE '404|credits' ~/.hermes/logs/errors.log`）。
    长活应放**新会话/独立进程**，并靠本文件接手。
11. **别在大生成物里 grep 泛词**：`grep nickname server/routes.py` 会吐出 **24 万字符**的嵌入 JSON
    （里面是原站真实响应），把上下文冲爆。用 `search_files` 精确定位，或先看 `total_lines`。
12. **复核脚本自己也会骗人**：判据**两端**都要对（键名 + 数据）。曾用错帧键 `up`/`down`
    得出「WS 一处都没有」的假结论，改用 `dir: open|IN|OUT` 才对。
13. **真凭据会被生成器搬进 git**：`data/decrypted/` 是原站真实响应（零跟踪），但 `gen_routes`
    会把它整段嵌进**被跟踪的** `server/routes.py`。所以脱敏必须在**生成器嵌入前**做
    （`rebuild.py` 的 `_scrub`），改产物会被下次重生成原样写回。
    ★ 而且 E3 原判据只看手机号 + 密码前缀，**漏掉 `accessToken`/`salt`/`password`** —— 能力名叫
    「凭据隔离」而判据只盖一个子集，绿了也不算数。现按**键名**扩展，并排除 `token_xxx` 这类占位符。
    ★ 判断「泄露」先问层次：`/m/customer/me` 运行时回真号是**设计行为**（从 `data/*_stash.json`
    合并，那层零跟踪）；E3 查的是 **git 跟踪层**，两者不矛盾。
14. **`--only C2` / 全量跑 C2 会重生成并写盘**（`recreate()` 两次），把 `server/*.py` 收敛为
    生成器输出。若工作树里 `routes.py` 有并行工作流未提交的手改，**会被覆盖**。
    2026-12-02 实发：C2 首次红（磁盘 md5 与生成器输出不符）→ 重生成后转绿；
    覆盖掉的 2 行是嵌入数据长度变化（重采的 `data/decrypted` 快照），非代码逻辑。
    跑全量前先 `git status server/`，有未提交产物改动就先问/先备份。
15. **抽奖两族下行形状相反**：winning 族 status 帧 `data` = 裸轮次对象（页面读 `data.status`）；
    lottery 族（listdraw/seatdraw/photodraw/ticketdraw/danmaku/luckydraw 各组）= **dataKey 信封**
    `{<hudong>: 轮次}` + **分帧**（页面读 `data[dataKey.hudong].status`，`toggleStatus` 在
    `chunk-332ce0cf:1:4130`）。修在 `server/ws_extra.py` 的 `lottery_view`。
    ★ **i 帧只带 idList、o 帧只带记录列表，两键不能同帧**：`guestWinningRecordList` 即使为 `[]`
    也 truthy，会抢占 `fillPhotodrawData` 的 id→对象转换分支（idList 保持裸 id → 引擎
    `t.photo.indexOf` 崩，VAL-3 实测）。「同帧带两键」曾让 photodraw / lotdraw 双双挂掉。
    ★ 取人（settle）与动画候选（idList）同源但不同层：`_settle_candidates` 按玩法取源
    （listdraw=文本名单 · seatdraw=排座 · photodraw=相册 · ticketdraw=已领券 · danmaku=弹幕发送者），
    **主源非空严格只用主源，空才兜底池/签到**（2026-12-05 修；并集会把名单外签到用户抽进「名单抽奖」，
    与线上实抓不符）。
    ★ 大屏还须收到 `<cat>.roster.list`（末批空数组=完成信号，`push_roster_lists`），否则抽到空对象。
    ★ 判据只能落在**真浏览器消费原站大屏产物不报 TypeError**（`scripts/verify_lottery_screen.py`
    16/16；`scripts/verify_lottery_pages.py` 全 15 页 137/137）；e2e 101 项全绿 + 五端 200 都曾放过它。

16. **lottery 页面崩溃源不止 status 帧（VAL-3 修四处，都是「原站后台会保证、本地形状没给」）**：
    ① lotdraw 奖品行被 `packetRechargeStatus==='paid'` 过滤 —— 缺了列表空 → 除零 → `reading 'image'`；
    ② `createLotdrawElement` 无兜底读 `t.extraData.signName`（原站后台 LotdrawEdit 缺省从 24 词池随机）；
    ③ lotdraw 大屏 `drawInit` 发 `{lotdrawId}` 的 `.detail` 要**中奖记录数组**，回轮次对象即
    `e.forEach is not a function`；④ blessdraw 空池必崩（`start([])` 早退不建 yoyoTween，`over()` 无条件
    `stop`，原站同版 JS 同样崩）——④ 属**真实活动前置**，不是代码缺口。
    ★ 造数必须走真实接口：guest WS `winning.join.enter` 进池（大屏 `entry.list` 回读自查）、
    photo 名册走 `POST /m/activity/lottery/listdraw/photo/rosters`；结束后逐字节还原。
    ★ 造不上就单独判失败，别让它冒充页面 JS 错误。

17. **JSON 打印的 `": "` 是分隔符，不是值** —— 线上帧里 `"content": " 一等奖 最强"` 看起来有前导空格，
    实抓 repr 核对字符码后是 `'一等奖 最强'`（无前导）；W resultMap 的 104 文案同样被误读过。
    凡「逐字节一致」判据，必须用 `repr()`/字符码核对，不能凭肉眼看 JSON 输出。

18. **Vite/Webpack 的懒加载 chunk 不在采集清单里** —— 采集器只沿入口链抓，路由级
    `import("./Xxx-hash.js")` 只在真访问该路由时才请求。线上换版后 **A6 可能绿（清单内全一致）
    而页面实际 404 崩**（2026-12-05 admin 实证 112 个缺，e2e_retention 因此红）。
    修法：`scripts/fetch_missing_assets.py --app <app> --apply`（真浏览器逐路由抓 404），
    五端 CDN 前缀以 `~/replica-engine/adapters/sessionhd/site.py` 为准（旧表只对 admin 对）；
    admin 57 路由 · client 103 · clientapp 104 · webapps 9 · screen 89。
    ★ 同一类坑的泛化：**任何「清单内一致」判据都不能代替「真实首页可跑」**（A6 与 D4 分层）。

19. **重跑 `collect_admin_vite.py` 会把 index.html 还原成绝对 CDN URL** —— BFS 采集器
    按线上原始字节落盘，而 serve_shim 原本只对 js/css 做 CDN→站内重写 → 页面整包从
    线上 CDN 加载，**audit 仍能得 91/102 OK 的假成功**（2026-12-06 实发）。已两层修：
    ① 落盘相对化 `output/admin/index.html`；② serve_shim after_request 加 `is_html` 分支。
    判据只能是：Playwright request 监控下 `static.newstartjx.com|res.sessionhd` 请求数 = **0**。
    同轮补齐：当前版路由表引用但磁盘缺的 **240 个懒加载 chunk**（新旧两代 hash 混装）；
    重采后本地扫描缺集 = 0（残留 1 个 `style-DsL9_UBS2.js` 单独补）。

20. **禁止用 SearchReplace 改 6.7k 行的 `server/extra_routes.py`** —— 2026-12-06 连续两次
    误删 ~1.5k 行（工具报「+N/-1491」即事故征兆；实际 6789→5312）。改这个文件一律用
    **python 锚点手术**（读 HEAD 基线 + 逐处 `assert text.count(old)==1` + replace），
    脚本模式见 `output/restore_extra.py`。**任何改完必须立即** `wc -l` + `py_compile` +
    `git diff --stat` 三连验证；恢复路径 = `git show HEAD:server/extra_routes.py` + 精确重放。

21. **`e.filter is not a function` 类 pageerror 的普查值**：生成器的占位桩固定回 `data:{}`，
    而前端有些消费点直接 `e.filter/e.map`（如 HudongSelector 消费 `m/charging/packages`）。
    已知补过：`charging/packages`→`[]`、`matchs`→`[]`、`pointsGameList` 排行类→`[]`。
    发现手段：`audit_admin_full.py` 的 page_errors 字段（非仅看 HTTP 码）。

22. **巡检与造数脚本禁止并发**：`verify_lottery_pages.py` 会真实建/删轮次、写名单，
    同刻跑 `audit_admin_full.py` 的抽奖相关页会撞中间态（NAV-MISS / 图片 404），
    串行复跑即绿（2026-12-06 实证：弹幕抽奖页一次 NAV-MISS，单页复测 OK）。
    同理：`compare_live` 首跑 3 条 GAP 全是本地瞬断，二次干净全量 GAP 0。
    判据：**"非 OK"时先看同刻有无别的脚本在写 data/**，再定性为缺陷。

23. **clientapp 线上真入口 = `client.sessionhd.com/` 根**（壳引 `static.newstartjx.com/client/app/client.js`）。
    `/app/index.html`（200）是「操作结果」页、`/clientapp/` 与 `/clientapp/index.html` 线上 404。
    且线上**裸访问根路径也卡「请稍后...」**（appLen=0，有无 hash 同，2026-12-06 实测）——
    启动需真实活动上下文。所以 clientapp 的线上 A/B 对照通常**不可行**，别把「线上空白」当对照证据；
    定性只能靠产物级证据（chunk:line + 本地实渲染）。

24. **`route_render` 有「原站自身缺陷」白名单**（`capability/route_render.py` 的
    `KNOWN_PAGE_SELF_DEFECTS`）：只对列出的 app+route+类别（errs/failed）生效，该类**每条**
    必须匹配才放行，放行原文写入结果 `noise` 字段（永不吞），出现任何新错误照常判红。
    现 2 条：faq（onMounted 自 dispatch MouseEvent touch 系列 → Vant `changedTouches` 崩，
    `chunk-10534f3c` 1:3576）、tapho（页面自身 `fetch(undefined)` → `/webapps/undefined` 404，
    线上 curl 实测同 404）。**新增条目必须带 chunk:line 或线上 curl 实测**，报告里 noise 必须可见。

25. **Qoder 工作台税（每轮固税）有物理开关，会话压缩后靠这一条接续**：MCP server 在
    `~/.qoder/mcp.json`（删 `mcpServers` 条目）；插件开关在 `~/.qoder/plugins/installed_plugins_v2.json`
    （`plugins.<name>[0].enabled=false`；**disable ≠ 卸载**，目录不动、恢复无需重下载）。
    2026-12-10 已删 5 个 MCP（github/context7/slack/gdrive/redis）、关 37 个零用途插件
    （改前固税 ≈55k/轮、总占用 132.4k）。★ 改开关要**重启 Qoder** 才进新会话，当前会话已加载的工具不会热卸载。
    审计 `python3 scripts/context_audit.py`（退出码 0=合规/1=超预算）；回滚
    `python3 scripts/context_rollback.py --check|--all|--enable <name>`；
    台账与预算门禁 `docs/CONTEXT-BUDGET.md`；原件备份 `*.bak-20261210`。

