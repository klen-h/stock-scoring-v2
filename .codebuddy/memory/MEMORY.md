# 长期记忆（stock-scoring-v2）

> ## 接续方式（换账号 / 新会话 / 换机器）
> 上下文 = 本目录 Markdown，与账号无关，已 git 跟踪。
> 新会话第一句：`读 .codebuddy/memory/MEMORY.md + 最近 2 天 daily，复述进展与未完成项再继续`。
> 阅读顺序：本文件 → 最近 1~2 天 daily → `PLAN_NEXT.md` 顶部「开工摘要」。
> ★ 本文件只放**跨会话必须记住的结论与铁律**；完整经过、证据、逐条验证记录在各日 daily 里，此处不重抄。

## 0. 当前状态（2026-10-25）
- 评分分市况重构 **H2'/H3 已开工上线**（§9 用户拍板，详见 daily §148 与方案 §8）：
  等权锚 `eq_anchor_history`（判态=中位口径，当前 bear_slow）+ 日批 `eq_anchor`/`shadow_defensive` +
  两 check 进 edge_verify 月度自动复核。**H2' 影子期自 2026-10-23 起算**，等前瞻阴跌段 ≥10 才可判。
- 未提交：`scripts/daily_batch.py` —— `_batch_already_done()` 判据由 `daily_reports` 改为**自建 `batch_runs` 表**。
  原因：Render 的日报兜底 loop 19:30 就写了 `date=10-19` 的日报，早于日批 20:17 ⇒ 第一版守卫把**当天整批跳过**
  （实测 10-19 只剩 19:31 那条日报，`market_snapshot`/`contradictions`/`gate_snapshot_history` 全停在 10-16）。
  ⇒ **"批次是否完成"必须用只有日批会写的表**，`daily_reports` 有多个写入方。
- 权威待办 = `PLAN_NEXT.md` 顶部「开工摘要」；**B 类待拍板 = 0**。
- 只能等时钟：A1 评分 T+20（≈10-23）、A2 回避侧 / A3 影子榜解冻（≈11 月中）、C4/C5 等前瞻样本、
  H2' 防御影子榜前瞻阴跌段（月度自动）、C6 未立项。

## 1. 架构与运行形态
- ★ **Workbench CLI v1.0.4 已安装**（2026-11-12，阿里云 ECS 命令行工具）：
  路径 `C:\Program Files\workbench\workbench.exe`。
  实测：用户级 PATH **已写入**、`C:\Windows\System32\workbench.cmd` **不存在**
  ⇒ 走的是**普通用户分支**。
  ⚠️ **更正（曾写错过）**：安装脚本里
  `$InstallDir = Join-Path $env:ProgramFiles "workbench"` 是**无条件**的，与 SYSTEM 无关；
  `$IsSystem` 只决定「System32 shim」还是「用户级 PATH」两条分支。
  · 配置写到 `~/.workbench/config.json` = `C:\Users\Administrator\.workbench\config.json`；
   用户终端与 AI 的 shell 是同一账户，**配一次两边都能用**（此前误判为"互不相通"）。
  · 能力：无公网 IP 直连 ECS —— `list / connect / exec / upload / download`，`-o json` + 语义化退出码。
    **`exec` 每次独立 shell**，`cd` 不跨调用 ⇒ 必须用 `&&` 串；默认 timeout 30s，
    部署要 `--timeout 300`（`npm run build:server` 会超时）。
  · 安装脚本已审：官方 OSS + SHA256 校验 + 不提权 + 只改用户级 PATH
  · **仍需用户先跑 `workbench config` 填 AccessKey**（交互式，AI 无法代填）
  · **PATH 要注销重登才生效**；当前会话用绝对路径
    `& "C:\Program Files\workbench\workbench.exe" ...`，或
    `$env:PATH = "C:\Program Files\workbench;$env:PATH"`
- ★★ **Python 版本口径 = 3.11，全项目唯一**（2026-11-12 对齐）：
  `backend/Dockerfile`（`python:3.11-slim`）+ **全部 5 个 workflow**（ci / backend-pack / daily-batch /
  indicator-refresh / kline-data）。事故：`ci.yml` 曾独自留在 **3.9** 漏改，GitHub 把
  `ubuntu-latest` 切到 26.04 后 3.9 从镜像清单移除（3.9 已 2025-10 EOL）⇒ CI 全线红。
  **改版本时机械核对**：`grep -rn "python-version" .github/workflows/` —— 不要只改你以为的那一处。
- 单进程 FastAPI（`backend/app/main.py`）`/api/*` + 前端静态；生产 `uvicorn 0.0.0.0:8000`，**不要 `--reload`**。
- ★★ **生产部署 = 自有服务器**（用户 2026-11-04 确认："确实在用服务器那套，因为 render 会爆内存"）。
  Render 已弃用：512MB 实例一天多次 `Ran out of memory`（11-02 单日 6 次，见 daily）。
  · 路径 `/www/wwwroot/stock-scoring-v2`，服务 `sudo systemctl restart stock-scoring`，
    uvicorn `:8000`，nginx 反代 `/api`（**同源**，不走跨域）。
  · **前端必须 `npm run build:server`** —— 读 `.env.server`（`VITE_BASE=/`、`VITE_API_BASE_URL=/api`）。
    `npm run build` 是 **GitHub Pages 口径**（`base=/stock-scoring-v2/` + API 指 Render）
    ⇒ 传上服务器就是 js/css 全 404、或"页面能开但接口全 CORS 报错"。
    这个坑 2026-11-03 踩过两次，原因写死在 `frontend/vite.config.js` 头部，别再犯。
  · 一键部署：根目录 `./deploy.sh`（Python/venv 自动探测 → 依赖变了才装 → build:server
    → 编译检查 → 重启 → 健康检查 + 打印内存）。内存吃紧时 `--skip-frontend`（本地构建后传 dist）。
  · ★ 给用户回复时：**先确认是服务器那套**，别再默认给 Render 相关步骤。
  · ★★ **"`git pull` + 重启后端" ≠ 部署**（2026-11-19 用户问区别时梳理）：
    它**完全不构建前端**，也不装依赖、不做语法检查、不跑健康检查。
    本项目几乎每轮改动都含前端（`Workbench.vue` / `TTrade.vue` / `TradePlans.vue` /
    `FlashPhaseCard.vue` / `api/modules/*.js`）⇒ 只重启后端的话**页面还是旧的**，
    而用户会以为是"功能没生效"。**给用户部署指令时一律说 `./deploy.sh`，不要再说"pull + 重启"。**
- 另有 GitHub Pages 一套静态站（push `frontend/**` 由 `deploy-preview.yml` 自动，base 子路径），
  **仅供外网预览，不是生产**；两套 base 不同，产物不能互换。
- DB 默认 SQLite，`DATABASE_URL` 走 PG（Supabase 东京）；`app/database.py` 自动转 `%s` 兼容双库。
- 调度器 `flash/scheduler.py` ~30 个 asyncio loop 按日幂等；**`RENDER_READ_ONLY=1` 下所有 `_heavy` 循环不跑 = 死代码**，
  重计算一律迁进日批（`scripts/daily_batch.py`）。★ 反复模式：Render 循环停摆 ⇒ 数据静默断档（已发生 5 次）。
- 盘后链路（北京，实测）：18:00 kline-data → 19:00 backend-pack → 20:17 完成 → 日批 20:17~22:39（`workflow_run` 接棒，日批无自己的 cron）。
- ★★ **重复日批的真因**：`backend-pack.yml` 兜底 `schedule: 0 14 * * 1-5`（UTC=BJ 22:00）常被 GitHub 延迟 3~4h
  到次日 01:50；guard 秒跳过但 run 仍 `success` ⇒ `workflow_run` 把日批**全量跑第二遍**（10-17 01:50~03:25）。
  ⇒ 才有 `_batch_already_done()` 守卫。**别用库里时间戳反推调度时区**（cron 一直是 Asia/Shanghai）。
- ★★ **日期键两派 + 循环守卫铁律**：`*_loop` 必须用 `rules.is_trading_day()`（`weekday()<5` 会把节假日当工作日）
  **且显式传 `latest_completed_trading_day()`**（不传 ⇒ 内部 `_today()` = 运行日 ⇒ 写出"键=假日、正文=上一交易日"的错位行）。
  `scheduler.py` 21 处守卫已统一；**刻意保留**：`_latest_trading_day`（自身即节假日实现）、
  `trade_plan_trigger_loop`/`paper_track_loop`(盘中分支，另有 `get_market_status()["is_open"]`)、
  `zz_finance_sync_loop`(周一)、`backtest_report_loop`(周五/周六) —— **别误改**。
- 同一批日批内日期键也不一致：`ranking_history`/`industry_mainline`/`sector_amount_daily` 用运行日，
  `plate_daily_zz`/`mainforce_state` 用交易日。查"未来日期键"先看这条。
- 节假日键清理：`scripts/cleanup_holiday_keys.py`（分表策略：交易日键类只删「上一交易日已有」的重复行、孤儿行改键；
  **运营计数表 `llm_usage_*`/`push_log` 按自然日统计属设计，显式跳过**）+ 日批兜底 `data_hygiene`。

## 2. 时间 / 日期口径（铁律）
- "数据所属日期"一律 `rules.latest_completed_trading_day()`（15:00 分界 + 跳周末/HOLIDAYS），绝不用北京自然日。
- **凡"落后/停更/过期"一律比交易日**，不比自然日（长假误报）。两把尺子：15:00（业务）vs 22:00（包可用下限）。
- ★★★ **"写入时刻" ≠ "数据所属时刻"** —— 本项目已踩四次，落库前必问一句：
  ① `market_snapshot.saved_at`（≠`data_date`，10-14 修）；② 模拟盘 `exit_date`（10-18 修，改 `exit_price_date`）；
  ③ 行情陈旧巡检比 `data_ts` 的日期（快照态=写入时刻 ⇒ 零告警，10-18 修）；④ `market_emotion_daily.date` 仍用写入日（**未修**）。
  ⇒ 对外展示"行情是哪天的"只能用 `data_date`；`from_snapshot=True` 要带 ⚠ 徽章。
- ★★ `tencent._cache`：显示时点用 `data_ts`+`from_snapshot`，**绝不用 `last_update`**（=填充时刻，快照恢复故意设"现在"）。
  已暴露 `quote_as_of/quote_from_snapshot`；`stock_cache_refresh_loop` 巡检 data_ts。
- ★ **"只在交易时段跑"的循环 + 盘后重启 = 静默陈旧**：非交易时段必须有"库里有没有更新快照"的路径
  （`tencent.sync_snapshot_if_newer()`，10-18 上线）。
- ★ 时区：`datetime.now()` 一律 `flash.rules.beijing_now()`；`fromtimestamp` 不带 tz 走服务器本地（生产 UTC）差 8h。
- 批任务日期由调用方传入（`_batch_trading_day()`）；"连续 N 天"按交易日步进；判任务完成看 `created_at`。
- `routers/scoring.py` 里"榜是否今天"继续用 `_today_bj()` 自然日（新鲜度判据）**不要换**。
- 春节：**每年国务院公告后把次年假期加进 `flash.rules.HOLIDAYS`**（precision 自动升 actual）。

## 3. 数据与缓存
- ★★★ **指数代码与深市个股同码 —— 取 K 线必须区分，否则"指数变个股"**（2026-11-12 根因，藏了 10 天）
  同码实例：`000905` 中证500 ≡ **厦门港务**、`000985` 中证全指 ≡ **大庆华科**、`000001` 上证 ≡ **平安银行**。
  - `tencent.get_kline` 用 `INDEX_MAP` 决定前缀 + 取 `day`（指数）还是 `qfqday`（个股）；**新增指数必须同步加进 `INDEX_MAP`**
  - ⚠️ **WAF 冷却分支绝不能给指数读 `scoring.kline_cache`** —— 那表是**个股级**（只有裸 6 位码）。
    已加 `and not _is_idx`，指数冷却期返回 `[]`（交给东财 `_em_index_kline` / 日批 `backtest_prices` 兜底，两者都验过正确）
  - ⚠️ **另一个坑**：`backtest_prices` 里 `sh000985` **不存在**、只有裸 `000985`（个股）。所以"库里有没有"也要带前缀查
  - 现象识别：指数 `close`/`support` 出现 **< 100** 的点位 ⇒ 一定是串标（主流指数最低也在 1000 上下）
- ★★ 腾讯 qt 快照字段下标实测（勿按文档抄）：`[3]现价 [4]昨收 [6]量(手) [7]外盘 [8]内盘 [9..28]五档
  [31]涨跌额 [32]涨跌幅 [37]成交额(万) [38]换手 [39]PE [41]高 [42]低 [43]振幅 [44]流通市值(亿)
  [45]总市值(亿) [46]PB [47]涨停价 [48]跌停价 [49]量比 [50]委差（买五−卖五，手）[51]均价 [57]成交额(万,重复)`。
- 涨速自算（腾讯无该字段）：`_SPEED_CACHE` + `_record_speed()` **钩在 `refresh_all_stocks` 尾部**（不能在 `_fetch_tencent`，
  否则快照恢复会把收盘价当实时价）。仅 `is_open` 时采样；**数据不足返回 None 不返回 0**；实际间隔≈2min ⇒ `speed_1min` 基本恒 None。
- 竞价落库：`market_emotion_daily` 三组互不覆盖字段（主 / `close_*` / `auction_*`）；只在 10 分钟窗口写；
  `_emotion_daily_row` 必须组装整行（SQLite `INSERT OR REPLACE` 缺列会清空）。
- `kline_cache` 36h；`kline_count∈(0,250)` 视为截断跳过。**`kline_cache`/`indicator_cache` 是生产表**（评分引擎靠它避免回源），不可当缓存清。
- 本机持久缓存统一模式（flow/l3/emotion-closes/ind-dist-src）：进程内 → 本机 gzip/json → 回源；指纹单行查询；取不到指纹不走缓存；空结果不写盘。
- ★ **2026-10-19 起 `app/industry_map.py` = 个股→行业映射的唯一缓存入口**（1h，`get_industry_map()` / `invalidate()`），
  已接 `mainline` / `stock_moves` / `earnings_pressure` / `sector_industry` —— 此前 4 处各自整表读 5932 行。
- ★★ **板块联动筛选（2026-10-19，判据冻结 `PLAN_SECTOR_LINKAGE.md` v1.0）**：
  `app/sector_strength.py` —— 用 `stock_industry` 49 行业 + `backtest_prices` 等权聚合自建行业指数（**不桥接 zzshare 104 板块**：
  与个股行业仅 4 个同名）；强势 = `ret5>0` ∧ 横截面前 30% ∧ 成员≥5；普涨守卫 = 连续 3 日上涨占比≥70% ⇒ 过滤失效；
  任何缺失 ⇒ **fail-open 放行 + 显式 reason**（不产空榜）。
  日批 `sector_strength`（rank_live 前）→ `sector_linkage`（rank_live 后，写平行表 `ranking_history_sector`）。
  `ranking_history` **原版一字不动**；`/score/batch/top` 并列返回 `data_sector` + `sector_filter`（`data` 保持原版）。
  开关 `SECTOR_LINKAGE_MODE=off|shadow|on`（默认 shadow，已登记 `env_check`）；前端 `on` 时才用 `weak_codes` 同步过滤。
  ★ **不要把「单一静态路由」直接挂 `/score/<name>`**：`@router.get("/{symbol}")` 在 L977 ⇒ 晚注册会被吞（200 `{"error":...}`）；
    本次 `/score/batch/sector-strength` 就用两段路径。
- 两条包发布链独立：`kline-data.yml`(18:00)→前端包 + realtime-quotes；`backend-pack.yml`(19:00)→`backend-pack.db.gz`（日批唯一依赖）。
- ★★ `pack_source` 读侧 = 「命中包→用包；**未命中→回退 DB**」⇒ **包的覆盖口径必须 ⊇ 所有消费方池**。
  2026-10-10 修过一次（回测池 129 只 + 基准指数被质量过滤剔掉 ⇒ 43MB/天）。**质量过滤只应筛新增候选，不能筛既有消费方代码**。
- ★ `local` 模式包陈旧 ⇒ 整份静默回退 DB（只 print 一次警告）⇒ 用 `DATA_SOURCE=local` 前先 `python scripts/sync_local.py --force`。
- ★ 排障第一站（公开）：`GET /api/score/kline-cache/status` ⇒ `{total_cached, newest_update, source}`。
- ★ 本地零 egress 历史库：`data/zzshare_daily.db`（4.2GB，`daily` 1672 万行 / 6123 只 / 2005-01-04~2026-09-24，
  含 `high_limit/low_limit/factor/turnover_rate` + `_code_industry` + `meta` 交易日历）；`backend/data/pack/backend-pack.db`（klines/indicators/codes，
  仅沪深主板+创业板，**无 688/北交**、股票池是"当前"的 ⇒ 有幸存者偏差）；`data/rescan.db`（战法重扫）。
  ⚠️ 它们在工作区根，`search_file` 看不到 ⇒ **盘点本地资产用 os.walk**。
- ★★ 两源日线口径：`backtest_prices.close` 与 zzshare `daily.close` **逐日完全一致（原始价）**，可互认但**不能混**。
  zzshare `daily.factor` **不是前复权乘数** ⇒ 算收益用**原始收盘比**（除权跳空未复权，已知简化），需除权后单日收益用 `pct_chg`。

## 4. Supabase 容量 / egress
- ★★ **2026-10-21 1.465GB/天 归因**：三条语句占九成 —— `mainflow_history` 整表 84 次/2 天、
  `backtest_prices` 全历史 IN 76 次（366k 行/次）、`ANY` 分块 748 次；共同驱动 =
  **`gate.gate_states_for_signals`**（每次 1 整表资金流 + 1~2 全历史日线，而
  `_load_prices_map` 的 5 万根字节上限会**每次写缓存即清空** ⇒ 缓存形同虚设）。
  已修：gate 改走 `research_cache.ohlc_for`（新鲜度守卫 + 日期类型统一）与
  `research_cache.flow_map`（24h），再加 30 分钟结果缓存。**不要**用
  `load_flow_map(days=60)` 替代：窗口读先跑 `GROUP BY code` 且不读磁盘缓存，实测 **444s**。
- ★★ **2026-10-22 zzshare 结论**：`daily(trade_date=)` 一天一请求拿全市场，但**复权口径与腾讯不同**
  （`factor` 乘性 vs 腾讯 qfq；近 150 根价位差 0.8~4%，750 根 5~13%）⇒ **不能整包替换**。
  正确用法：历史留腾讯包，只追加新交易日的原始 bar（`scripts/update_pack_incremental.py`，
  重叠校验 + factor 变化检测 + 除权股回退腾讯）；实测 2099 只从 10-19 补到 10-21 约 1 分钟。
  **后端包同法**（`update_backend_pack_incremental.py`：重算 indicators/trend，mainforce/news 继承上一份）；
  2026-10-22 已增量 + 发布三包（kline 2099 / backend 2884 / indicators 2884，date=20261022）。
  ⚠️ zzshare 无 ETF/指数日线 ⇒ 39 只（sh510300 等）保留旧 bar；`mainforce` 标签可能旧 1 天。
  **Actions 已迁移**（2026-10-22）：`kline-data.yml` / `backend-pack.yml` 改跑这两个增量脚本，
  正常前端 3~5 分钟、后端 10~15 分钟；需 `ZZSHARE_TOKEN` secret，且**改动 push 到 main 才生效**。
  ETF/指数（zzshare 无）：`scripts/etf_index_daily.py` 用腾讯**批量行情 1 请求**（39 只当日 OHLCV，
  与包口径一致）+ 新浪历史补多日缺口；增量判据必须用**最后一根 bar 日期**，不能用 `pack_date`
  （后者是生成日，会误判"已是最新"）。
- ★★ **2026-10-22 追加**：只加"缓存过旧 ⇒ 整批回源"会变成新黑洞 —— 信号日=今天、
  本机缓存停在前一天时，**每个新进程**都退化回 366k 行全历史（实测 57 次/4h）。
  正确姿势：**按日期增量补**（`_top_up_bars`：`date >= 各自末根`，常态 ≈1k 行）
  并**写回本机**（`research_cache.upsert_bars`），补完仍不够才整批回源。
  ★ 顺带排除：盘中变化检测器每次只读 `flash_news`（300 行缓存）+ 内存行情，8 档/日，
  与 GB 级流量无关 —— 排查大流量时不要先怀疑它。
- 账号级 5GB/月（本地 + Render + Actions 共用）；2026-10-18 实测 430MB/天。库容已 409→275MB。
- ★★ **2026-10-19 复核（面板 190MB/天）**：探针 `cleanup_20261018`→`today1019`（32h）≈**166MB**
  （按整行宽算的**上限** ⇒ ≈123MB/天）；对照 `now1013`→`cleanup_20261018` 是 **304MB/天**
  ⇒ 10-18 的清理确实见效（`backtest_prices` 从 660 万行/5 天降到 4.9 万行）。
  今日大头（探针口径）：**mainflow 整表读 9 次 31MB**（来自研究脚本/`research_cache`，**不是日批**）、
  `strategy_results` 28MB（战法信号映射，多进程各持缓存）、`coach` 列表+归因 ≈27MB、
  `stock_industry` 12MB、`macro_daily` 8.6MB、`macro_history` 7.2MB。
  ★★ **通用坑 1："只缓存成功"等于没缓存** —— `_usd_5d_change` 在"数据不够/序列过期/异常"分支
  直接 `return None` **不写缓存** ⇒ 每次调用都整表读（32h 实测 515 次 / 4.6k 行）。**降级路径也要缓存**（短 TTL）。
  ★★ **通用坑 2：多个进程各持一份进程内缓存**（Render + 本地后端 + 脚本）⇒ 调大 TTL 的收益按进程数打折；
  判断"某语句为何一天几百次"先问"是不是有 N 个进程"。
  ★ 探针本身：`python scripts/egress_probe.py snapshot --tag X` / `diff --from A --to B` / `top`；
  Windows 先 `$env:PYTHONIOENCODING="utf-8"`（脚本 print 含 ✅，GBK 会崩但快照已落盘）。
- ★★ **研究数据绝不落 PG**（`mf_edge_daily` 曾 134MB，权威副本是本地 `backend/data/mf_edge_daily.db`）⇒ 新研究一律写本地 SQLite。
- ★★ **读 `backtest_prices` 必须带窗口**：批量用 `ROW_NUMBER() OVER (PARTITION BY code)` 一次查询取全池最近 N 根
  （形态扫描 178s→6.4s、45MB→8.6MB/天）；**禁止逐只往返**。`load_flow_map` 生产必须传 `days`（整表读≈8.7MB/次）。
- ★★ 包新鲜度/预热类"靠 Render 循环保活"在只读模式**等于从未生效**（`backtest_preheat` 停在 09-22）。
  已迁日批 `task_backtest_preheat`；消费侧加"陈旧≥6h 且距上次≥30min 才刷新"。
- ★ Actions 每次全新 runner ⇒ `backend/data/` 下所有本机缓存全失效 ⇒ 没进数据包的库表每次整表读。只有两条路：并入包 / 窄化读取。
- ★ Supabase 长查询会 SSL 断连 ⇒ 大表读按 code 分块（120/块）+ 重试 + `db._reset_pg_conn()`。
- 排障：`pg_stat_statements` 按 rows（必查 `stats_reset`）；探针 `scripts/egress_probe.py snapshot/diff`。
  报告里带 `≤` 的是**上限**（按整行宽估，可虚高两个数量级）。
- Render free = 500MB / 0.1CPU；缓存四件套：条数上限 + 单条上限 + 取用时物理删除 + **字节级上限**
  （`strategies._PRICES_BARS_MAX=50000`、`flow._FLOW_MAP_ROWS_MAX=120000`，超限整体清空）。
- `cache_release.py`：盘后 19:00 每日一次 + RSS≥75% 自适应（120min 防抖）；**绝不释放** `tencent._cache`（收盘定稿）、
  `flash.*`、`wechat._token_cache`、`signal_bus`、`sync_meta`。

## 5. 前端纪律
- ★★ **观点输出**（LLM 日报/简报/复盘/矛盾报告/雷达/一页纸/事实问答）一律 `class="md-body"` + `v-html="renderMd(text)"`；
  渲染器 `composables/markdown.js`、样式 `styles/md.css` **全站各只有一份**（`main.js` 引入）。
  **绝不再写 `whitespace-pre-wrap` 裸文本**（会把 `**加粗**` 显示成星号）。
  **刻意例外**：`ScoreRank` 推送时间线用 `contentSegs()` 做「名称(代码)→详情页」分词，保持裸文本；**不要为它开 `html:true`**（安全底线）。
- ★★ **观点卡 + 一句话结论（L2）**：卡片内嵌观点用 `components/InsightBody.vue`（结论置顶为琥珀结论条 + 依据可折叠）；
  整页长文仍用 `md-body`。契约：生成侧首行输出 `**结论**：<一句话>`；解析 `markdown.js::splitInsight` **只认显式标记，
  绝不猜"第一段就是结论"**；**无标记 ⇒ 完全按普通 md 渲染**（旧数据零变化，这是能安全上线的唯一理由）。
- ★★ **结构化结论（L3）**：后端 `app/insight.py::parse_insight` 唯一入口（JSON → 逐字段校验 → `{conclusion, reasons[]}`，
  同时组装 markdown ⇒ 新老通道同源）。**解析失败 = 原文照旧渲染**（`structured=False`），永不比改造前差。
  已接：雷达、一页纸诊断（★ **缓存命中分支也必须带这两个字段**）；纪律：结论 >120 字 ⇒ **丢弃不截断**；越界词 ⇒ 整段失败。
- ★ 重点层级（改前先读 `md.css` 头部注释）：`h2/h3` 左侧色条、`strong` 提亮纯白、**`> 引用块` = 琥珀结论条**。
- ★★ 用色纪律：`rise/fall`（红涨绿跌）+ `displayMeta` 的"绿=机会/红=风险""红=净流入"已占满红绿 ⇒
  **强调不得用红/绿**，只用琥珀/蓝/白灰阶 + 结构；"重点"必须稀缺（单条结论 ≤1~2 处）。
- ★★ **顶栏浮层**：`<Teleport to="body">` + `fixed` + `max-h-[calc(100vh_-_Nrem)]` + `overflow-y-auto overscroll-contain`；
  水平居中 `left-1/2 -translate-x-1/2`。层次三件套：`bg-black/60` 遮罩 + `border-white/15` 亮描边 +
  `shadow-[0_24px_64px_-16px_rgba(0,0,0,0.9)]`（`shadow-2xl` 在深色底无效）。
  滚动容器自带底色 `bg-card` + **显式** `overflow-x-auto`（`overflow-y-auto` 会把另一轴算 auto）。
- ★ 同一组件"内联 vs 浮层"诉求相反 ⇒ prop 分流（`MacroEnvCard.full`）。
- ★★ **前端消费字段必须与后端逐一对照**（此类静默 bug 已 3 次：未 import 却调用、`tags` 恒 undefined）⇒
  **别靠肉眼**，用正则抓 `.vue` 里读的 `xxx.field` 逐个断言 API 有。
- ★ `composables/displayMeta.js` = 前端 helper 唯一共享源（`PHASE_STYLE/phaseCn/STRATEGY_SHORT/readyCls/stockHref/
  xqIndexUrl/pctClass/scoreClass/hhmm/dirColor/levelColor/boardChip`）；新组件 import，不许页面内再定义。
  **指数跳转必须 `xqIndexUrl(prefix,code)`**（`000001` 撞平安银行）。
- ★★ 同一数据两处渲染=必然漂移（教练卡实证）⇒ 共用同一 computed 或只留一处。
  `coach_alerts.alert_time` 是完整 ISO ⇒ 展示一律 `displayMeta.hhmm()`。
- ★ **接口实时 ≠ 页面实时**：新刷新项必须进 `startPolling()` 120s 组，否则盘中静默不更新。
- ★ Vue 模板属性里跨行反引号 ⇒ `Unterminated template`；多行文案放 computed。图表偏好：榜单/分布纯 CSS 条，Workbench 不引 echarts。
- 站内带 tab 跳转统一 `?tab=<key>`；默认 tab 显式排除（否则守卫跳过加载 ⇒ 白屏）。
- 新看板/tab 自带一行定位（是什么/不是什么/下一步）；榜单=候选池+变化监测，非买点清单。

## 6. 路由 / 验证纪律
- ★★★ **一个函数只能挂一个语义的路由**（2026-11-12 事故，藏 4 天）：
  `@router.get("/emotion")` 和 `@router.get("/auction-panel")` 曾被**堆在同一个 `auction_panel()`** 上，
  而真正的 `market_emotion()` **一个装饰器都没有** ⇒ `/api/market/emotion` 一直返回竞价面板结构
  （无 `price_date`/无 `auction`）⇒ 前端常驻"非当日口径 · 属于 —"、看板空白。
  **⚠️ FastAPI 对重复 path 不报错**（两条都注册成功，按顺序命中前者），
  `compileall` / `import app.main` / pyflakes **全部通过** ⇒ 只能靠 `scripts/route_audit.py`（已接 CI）。
  **症状特征**：接口 200、结构"合法但字段全缺" ⇒ 前端显示 `—`/空白，**不报 404**。
  **改路由后务必跑一次 `python scripts/route_audit.py`。**
- FastAPI 按注册顺序：`routers/scoring.py` 的 `@router.get("/{symbol}")` 在 L918 ⇒ 单段静态路由必须注册在其**前**
  （`/score/diag/{symbol}` 必须两段，否则被通配吞掉，返回 200 `{"error":...}` 非静默）。
- `routers/system.py` 挂 `/api/system`；路径错会落 SPA 兜底返回 200 text/html，极难发现（正确路径返回 JSON）。
- 验证三条：① import 调用 ≠ HTTP 验证（必须真起后端 + HTTP/浏览器）；② `pnpm build` 通过 ≠ 功能可用；
  ③ 前端"本地优先"路径单独验（`tryLoadLocalAll`）。
- ★ **临时脚本纪律**：中文引号一律 `「」`（ASCII 引号在 `.py` 里直接语法错）；**先 `python -m py_compile` 再跑**；
  Windows GBK 下 print 别带 emoji/特殊箭头。
- ★ **验证脚本自己也会错** ⇒ 失败先分清"产品错"还是"断言错"；判"是否还有某写法"用 **AST 不用文本匹配**（注释密度极高）。
- 测试脚本 import `app.database` 前设 `DATABASE_URL=sqlite:///...`（否则跑线上 Supabase）。

## 7. 告警与信号纪律
- ★★ **涨/跌停家数只能精确判**，唯一口径 = `app/limit_stats.py`（三层：rt_k 逐票判 high/low_limit → 内存真值限价 →
  `backtest.engine._limit_pct` + 0.3pt 容差；**只读缓存不抓取**）。
  **禁用** `change_pct<=-9.7/>=9.9` 近似（20cm 板会把跌 10% 算成跌停；10-09 事故把 11~13 只放大到 123 只）。
  ★ 判据照抄 `realtime_uplimit.classify`：涨停 `_BREAK_TOL` 0.2% 缓冲、**跌停严格 `close<=low_limit`（不擅自对称化）**。
  用 rt_k 前必须同时满足 `is_intraday` 且 `trading>=3500`；**新股首 5 日/退市整理期 `limit_*=0` ⇒ 不计数**。
  ⚠️ `strategies/*` 用 `change_pct>=9.5` 在历史 K 线认涨停 = **战法定义**，改它作废既有回测证据，须预登记。
- 口径：『跌多少』（绝对涨跌幅）vs『从高点回撤』（路径）是两条规则；高波动标的门槛按倍数加严；一次拉取喂多条规则。
- 新信号上线先做预测力检验（①会不会过吵 ②响了有没有用）；模板 `scripts/reversal_edge_check.py`；**判据预登记写死脚本头**。
- ★ **预登记脚本必须接进周期日批**（`app.edge_verify.SCRIPTS` + 日批 `task_verify_monthly`，幂等 + 分级推送）；
  脚本须支持 `--json`（末行 `{"script","verdict","n","need","unit","detail"}`）。现有 7 个。
- **策略上线三重检验**：block bootstrap 显著性（按信号日分块 B≥10000）+ 复利净值 + 分年分解。
  `均收益为正` ≠ `赚钱`（算术均值被"大赚笔 + 复利损耗"双重欺骗）。
- ★★ **事件类信号进决策链前必须过"次日开盘"这一关**：收盘价入场在 A 股系统性高估（收盘才知道事件，次日开盘已跳空）。
  样板 `scripts/lhb_executability_check.py` / `event_executability_check.py`。
- ★★ **覆盖率缺口若与效应强度相关，会把结论系统性拉平** ⇒ 见"覆盖率门/子样本限制"先问：缺的是随机样本还是与效应相关的样本？
- 推送唯一入口 **`flash.wechat.notify(category, title, content, force=)`**
  （`category ∈ risk/coach/brief/alert`；`push_markdown_batched` 只是它的 webhook 兜底，不是入口）。
  `force=True` = 穿透 `WECHAT_BUSINESS_ALERTS` 开关（稀有/关键通知专用）。
- ★★ **告警出口全图（2026-11-10 盘点，新增告警前必须查这张表，防重复造）**：

  | 出口 | 覆盖什么 | 时机 | 价格源 |
  |---|---|---|---|
  | `coach.stop_loss_hit` | **持仓破止损**（push:true） | 30s | 实时 `market._cache` |
  | `coach.emotion_fuse` | **当日浮亏超阈值**（push:true，11-08 G4 收敛） | 30s | 实时 |
  | `coach.gate_reduce` | 减仓闸门（push:true） | 30s | 实时 |
  | `scheduler.trade_plan_trigger_loop` | **买点到达 / 目标兑现 / 计划止损** | 60s | 实时 |
  | `flash.intraday_alerts` | 指数急跌 / 冲高回落 / 涨跌比 / 跌停潮 | 3min | 实时 |
  | `coach.regime_alert` | 市况转档（defensive 进出） | 日 | — |
  | `events.alert`（`event_alert_loop`） | E2 政策脉冲（簇内只推一次） | 盘后 | — |
  | **`watch_alert`（11-10 新增）** | **关键位破位 + 事件落点新主题** | 20:00-23:59 | 日批产物 |

  ⚠️ **`strategies/exit_alert.py` 有完整逻辑但从未接入调度**（grep `exit_alert` 在 scheduler/main/scripts 全无）——
    它的"跌破止损价"与 `coach.stop_loss_hit` 重复，**不要复活它**，改 `coach` 那条。
  ⚠️ `portfolio_alerts.py` 是**故意停用**的（`portfolio_alert_loop` 在 scheduler 里被注释掉）——
    G4 收敛：当日口径归 `coach.emotion_fuse`。两套并存 = "唯一出口"破功。
  ⚠️ 判定「热点事件主题」**不能用 `event_targets.list_themes()`**：docstring 写"近 7 天"，
    但 SQL 无时间过滤 ⇒ 实际是**全历史累计**（实测 `伊朗局势` 158 条 = 几十天存量）。
    要"当日新增"必须自己按 `time >= now-24h` 统计。
- ★ **推送去重一律落库**（`store.is_schedule_done/mark_schedule_done` → `schedule_state`），
  **不要只用进程内 dict**：`reload=True`/进程重启会清空 ⇒ 当天重推（2026-09-25 用户"一直在发企微"事故）。
- ★ `flow_consec` KILL 曾写成"差≤0 **或** P≥0.20"= 单条件过松 ⇒ **KILL 用双条件**或「95%CI 上界<0」；GO 用「差≥阈值 ∧ CI 下界>0」。

### ★★★ 系统里有**三套** regime，别混（2026-11-13 踩过）

| 来源 | 取值 | 谁在用 |
|---|---|---|
| `macro_regime_state` 表 | `正常` / `滞胀交易` | 宏观面板展示 |
| `macro_regime_class` 表 | `soft` / `stag` / … **概率分布** | 宏观制度分类 |
| **`app.backtest.market_regime`** | **`normal` / `defensive`** | **教练 `coach._regime()`** |

**问"当前是不是防御市"必须看第三套**（技术面）。实测 2026-11-13：
`defensive`，`regime_score=-100`，`ma_trend=down`，`adx=50.47` —— 而宏观那两套分别是
"正常"和 `soft 44%`。**看错表会得出完全相反的结论。**

### 给 `coach` 加新规则：两个"看起来加了其实没生效"的坑

1. **只把 `rule_id` 加进 `_BLOCKING_RULES` 是不够的** ——
   `_arbitrate()` 的 `reasons` 是**逐条手工收集**的，新规则没有对应分支 ⇒
   `reasons` 为空 ⇒ 提前 `return advices` ⇒ 规则求值说"触发"但目标规则没被降级。
2. **SQL 里别用 `LIMIT %d`** —— 与 `db.fetch` 的 `%s` 参数化不兼容 ⇒ 抛异常 ⇒
   被 `except` 静默吞掉 ⇒ 函数恒返回 `None` ⇒ 规则永不触发。用 f-string 拼整数。

⇒ **新规则接入后必须跑一次 `evaluate_all()` 看真实产出**，单元测试通过不代表已生效。

## 8. 信号检验状态（**别重复研究**）
| 假设 | 结论 | 关键数字 |
|---|---|---|
| 评分 Top50 买入含义 | **FAIL/KILL** | T+5 −1.48pt、T+10 −2.68pt、T+20 −4.23pt（vs 可取价池，P<0.0001、三持有期同向；2026-10-25 补跑，见 PLAN_SCORE_EDGE §9） |
| 板块联动筛选（行业 ret5 前 30%） | **PARTIAL（首跑）** | A 段行业强度未来 5 日超额 **+4.09pp**（CI −0.01~+9.30，408 日）；B 段过滤版−原版 **+0.58pt**（CI −0.10~+1.32，30 快照日）⇒ 未 GO，`SECTOR_LINKAGE_MODE` 维持 **shadow** |
| regime 判市减仓 | **FAIL/KILL** | vs 永远满仓 −0.30pt/20 日，95% 上界 +0.24pt；机制=趋势跟随滞后 |
| 主力节奏 H1（吸筹∧三绿） | **PARTIAL** | T+5 +0.19pt(P .25)、T+10 +1.14pt(P .0025) 但子样本 −0.28、T+20 +0.144(P .40) ⇒ **无稳健超额** |
| 消息分（news_score） | **FAIL** | 34 快照日，按日 rank IC 均值 T+2 −0.003 / T+5 +0.004（判据 ≥0.10） |
| 龙虎榜净买强度 | 多头**禁用** / 空头**可用** | close0 +4.29pct；**次日开盘 +1.44pct、CI 跨 0** ⇒ 落地=回避标签 |
| 龙虎榜**游资席位**净买 | **FAIL/KILL**（2026-12-13） | T+5/T+10 去超额 **−3.01/−3.27pp**（673 观测/186 事件日），CI 全负、P(μ≤0)≈0.998，强度三档不单调 ⇒ **游资净买是拖累不是信号，不得据此做多**。★ 拆出游资后比全席位负得更明显 ⇒ 机构/游资混算确实互相抵消。详见 `PLAN_LHB_YOUZI_EDGE.md §7` |
| 缩量启动形态 | **预登记中**（C5） | T+10 净 +0.91~+1.99pp（11/12 组合）、T+5 全负；只对 `date≥2026-10-15` 前瞻样本生效 |
| 现有 6 战法 | **不可交易** | 24 格矩阵 19 负 5 正，正者 bootstrap 全不显著（已砍 `ma_convergence`） |
| E2 涨停潮 | 小盘风险偏好回升信号 | up_ratio≥0.90 ∧ 涨停≥2.0%；中证1000 +2.76pp(P=.0012) 可执行，沪深300 不可执行 |
| 春节效应 | **已进决策链** | 节后 T+1 收盘买持 3 日：中证500 +1.75%、中证1000 +2.56%；国庆/五一双双证伪 |
| 行业动量 / 小盘轮动 / 北向 | 无预测力或不可执行 | 详见 daily 2026-09 段 |

- ★ 方法论铁律（通用）：**状态/区间类信号必须用"进入点"检验**（重叠偏差能翻转符号）；**事件优于状态**；
  样本内发现要换定义重验；**因子显著 ≠ 可交易**；分层收益先分年 + 组分位用中位数 + 必须超额口径剔 β。
- ★ **预登记前只看数据可用性、绝不看结果**（一旦偷看，判据会被无意识调向好看那侧）。
- ★ **形态纪律**：已在全历史看过三次 ⇒ **同一段历史无检验力** ⇒ 判据只对前瞻样本生效，闸门 ≥20 独立信号日 ∧ ≥120 观测，
  **不得放宽参数再试**；GO 且用户拍板才改 `SIGNAL_STATUS`。
- ★★★ **金十 tidy-news 支持按日期回补，实测能回溯到 2026-01（≥11 个月）**（2026-12-13 实测）：
  `GET mp-api.jin10.com/api/tidy-news/details?category_id=xxx&date=YYYY-MM-DD`
  ⇒ `jin10_tidy.compute(days=N, day=D)` **天然支持补历史**（注释里就写着"人工补历史"分支）。
  ⚠️ **不要再把"快讯只有 2 个月"当成不可改变的硬约束** —— 那只是**我们自己的入库起点**
  （`jin10_tidy_news` 10-29 起 / `flash_news` 10-17 起），不是上游的数据边界。
  实测 2026-01-06 / 04-01 / 05-06 / 06-02 / 07-01 / 09-01 / 10-30 / 12-11 全部返回 16~27 条，
  返回 `None` 的日子全是**非交易日**（周日 / 国庆）——不是数据缺失。
  ★ 教训（本人踩过）：**判断"能不能补"要先读抓取函数的参数，而不是看表里最早那行**。
- ★★ **游资标识已停机（2026-12-13 发现，4.5 个月无人察觉）**：`lhb_history.seats_json` 的
  `youzi` 自 **2026-07-29 起恒为 false** —— 上游 `lhb_detail` 的 `youzi_icon` 返回 `null`
  （`group_id`/`group_icon` 同），而代码是 `bool(t.get("youzi_icon"))` ⇒ 对 null 恒 False
  ⇒ **不报错、不告警，只是全站变 false**。属"字段还在但值没了"的静默退化，比字段消失更隐蔽。
  后果：任何游资相关信号**只能回溯、不能前瞻验证**；要恢复须自建营业部名单规则（另立项）。
  ★ 通用教训：**`bool(x.get(k))` 消费外部 API 的布尔标记前，先确认该字段现在真的还有值**。
- 年度维护：`PLAN_*.md` 冻结判据、每月 `edge_verify` 自动复检；`SIGNAL_STATUS` 如实披露到前端。

## 9. 已建成能力（提需求前先查）
- ★★ **风格分化观察器**（2026-11-13，`app/style_spread.py`，**零外部请求**）：
  「近 N 日 沪深300 − 创业板」分化度（pp，正=权重跑赢）。
  `GET /api/market/style-spread` + 工作台折叠块（摘要/状态点/近 20 日柱/必须显示 `as_of`）。
  **教练 `_style_spread()` 委托同一模块 ⇒ 指数代码与算法只有一处，两边数字必然一致。**
  - 实测依据：17 个 `gate_add` 触发日 T+5 —— 上证50 -0.83% / 沪深300 -1.85% /
    中证1000 -2.50% / 创业板 **-4.36%** ⇒ 方向错代价约 5 倍。
  - 阈值 **±3pp**：≥+3pp 时创业板 T+5 -2.46%（胜率 33%，n=6）；
    <+3pp 时 **-5.80%（胜率 0%，n=8）**。
  - ⚠️ 日频（日批回填，当日 15:40 后才含当日收盘）⇒ 盘中不变，**不要挂高频轮询**。
  - ⚠️ `backtest_prices` 里 **`sh000016`（上证50）n=0**（未回填），权重端只能用 `sh000300`。
- ★ **加仓的方向判定**（2026-11-13，`coach.gate_add_weak_direction`）：
  分化度 < +3pp 时否决 `gate_add`（进 `_BLOCKING_RULES`，由 `_arbitrate` 降级为
  "条件满足但今日不执行"）。**只否决、不反向加仓**（每组 6~8 样本）。
  专属评价列 `coach_alerts.outcome_spread_pp`（**不能用 `outcome_bench_pct`**，
  基准跌 ≠ 成长跑输权重）。
- ★ **工作台盘中变化检测器**（2026-10-21，`app/workbench_scan.py`，零 LLM）：交易时段 8 档采样
  （09:45/10:15/10:45/11:15/13:15/13:45/14:15/14:45）→ 规则打分落 `workbench_scan`；
  `GET /api/system/workbench-scan/summary` 的 **worth_rate（分母剔除 stale/baseline）** 用于回答
  "8 档里几个真有料" ⇒ 决定 LLM 盘面分析该"变化触发"还是固定半小时。判据/阈值见 2026-10-21 daily §99。
  2026-10-22 实测已上线（8 档/日、worth_rate 0.55）；前端已接（`Workbench.vue` 主列顶部折叠卡，
  8 档时间轴 + reasons，commit `31628874`，已发 gh-pages）。
- ★ **拥挤赛道 / 指数关键位观察器**（2026-10-23，`app/crowding_watch.py` / `app/key_level_watch.py`）：
  拥挤=行业30日收益中位+高位股占比+回撤，等级 高拥挤/升温/**退潮**（比行业中位回撤差10pp且近5日仍跌）；
  关键位=前低/整数位/年内低点**首次失守**+距支撑。均日批落表 + `/api/system/crowding-watch`、
  `/key-level-watch` + 工作台卡片；纯观察器不进决策链。10-22：退潮5（电子/发电设备等）、6指数全失守年内低点。
- ★ **承接盘/费半/AI篮子**（2026-10-23）：巨潮扫描计全市场「回购/增持」条数（排除注销/激励/被动，
  清单①展示近3日窗口）；macro 加费半 `gb_$sox`；`app/ai_basket_watch.py` 6 只 AI 硬件龙头等权篮子
  （10-22 回撤 -44.5%，新易盛 -57.7%）。均观察器，不进决策链。
- ★ **金十快讯 cluster 已修**（2026-10-23）：`save_raw_data` 原先收到聚类前 items ⇒ cluster 写空；
  现写库侧用 `rules.EVENT_CLUSTERS` 补算，历史 300 行已回填。保留期由 300 条改为
  `FLASH_KEEP_DAYS=7` 天 + 20000 行兜底（300 条原来≈8 天，不是 1~2 天）。
  已接入 `scenario_watch` 第 9 项（升级/缓和 + 硬触发须含"伊朗"，聚合稿与"编造"剔除）。
  `EVENT_CLUSTERS` 已把"中东战争"（空袭/军事行动/布雷/击落…）排到"伊朗局势"之前，
  用于区分**动能 vs 口头**（重分类后 中东战争 0→37、伊朗局势 34→28）。
  近 48h 动能 ≥`SC_GEO_KINETIC`(3) ⇒ `scenario_candidate=熊市加深（地缘候选）`，
  但 `scenario` 仍只按油价/10Y/点位，候选仅是提示、不改仓。
- ★ **指数 K 线/ETF 份额数据缺口**（2026-10-23）：腾讯对 399006/399986 常返回空（且旧代码
  当股票取 qfqday）⇒ 清单③⑥"0 根"。已加东财 push2his 兜底（3 次重试）、key_level 同源；
  ETF 份额 T+1 ⇒ 当日未披露时沿用最近一份 + `backfill(5)`；结构修复改为**连续 2 日** 3674。
  ⚠️ 这些修复在本地**未 push** 时，Actions/Render 仍跑旧代码 —— 必须先推。
- ★★ **快讯解读卡 `app/flash_brief.py`**（2026-10-24）：大盘/板块/个股异动 + 重要快讯规则打分
  + **一次批量 LLM**（conclusion/market/news[{gist,cause,scope,direction}]）；表 `flash_brief`
  按日缓存 + sig 指纹；`GET /flash/brief` 只读、`POST /flash/brief/refresh` 才烧 LLM；
  盘中由 `scheduler.brief_loop` 自动触发（指数±1%/涨跌比极端/30min强快讯≥2，冷却30min、
  日上限 `FLASH_BRIEF_DAILY_MAX`）→ `notified_at` → `/flash/notifications` 弹浏览器通知。
  个股异动必须过滤「退」市股；`direction` 要声明是"对 A 股风险偏好"而非对油价。
- ★ **历史快讯检索 `app/flash_history.py`**（2026-10-24）：异动分析调 LLM 前检索 `flash_news`
  （保留期 120 天），五路打分（代码4/名称3/行业1.5/关键词/强簇）+ 时间衰减，剔聚合稿、去重、Top6；
  命中以 `[n]` 进 prompt（只许引用编号），返回 `news_evidence`/`news_query` 供前端展示原文。
- ★★ **数据包发布纪律**（2026-10-24 事故）：`scripts/publish_packs_local.py` 是 **orphan 重建**
  （force push 整条 gh-pages 只含本地文件）⇒ **本地包旧就会把线上新包整批删掉**（实测：
  把工作流刚发的 10-23 K 线包回滚成 10-22）。前端改动直接 push 走 Actions 部署
  （`keep_files: true` 不动 data/）；只有本地确实有新包才用该脚本，且已加护栏：
  本地日期 < 线上 → 拒绝（`--force` 绕不过，需 `--allow-downgrade`）。
  另：`generate_packs` 的 latest 是**符号链接**，`upload-artifact` 不保留 ⇒ 工作流必须
  先 `cp` 实体化，否则 Pages 的 latest 永远停在上一交易日。
- ★ **早产简报坑**（2026-10-23）：日批前页面按需生成 ⇒ "日期=今日、candidates_date=昨日"落库，
  日批 `cached` 1s 命中 ⇒ 官方简报+推送双丢。已修：缓存 `candidates_date<今日` 视为过期、
  盘后未就绪返回 `premature` 不落库、日批遇 premature 显式失败、新增 `pushed_at` 补推。
  另：`GET /system/trader-brief` **原本只写库不推送**；现 `refresh=true` 会带 `push=true`，
  盘后补推一次/天（按 `pushed_at` 去重），盘前盘中不推。
  ⚠️ 本地 `WECHAT_BUSINESS_ALERTS` 未开（默认 0）；关键补推用 `notify(..., force=True)`
  走分类群（`WECHAT_HOOK_BRIEF` 已配），并手动 `mark_pushed`。
- ★ **3574 锚点 / 银行连续补跌**（2026-10-23）：`SC_SH_LAST/SC_SH_ANCHOR=3574`
  （跌破看 3500/3400，收复 3674–3681 才算结构修复）；`PBW_CATCHDOWN_DAYS=2`
  （单日逆势跌只是风格切换尝试）。**当日无指数收盘时情景必须标"待日批"**，
  不能用单一 10Y 读数翻情景 —— 已实测踩过这个坑。
- ★ **推演证伪记分卡**（2026-10-23，`app/scenario_watch.py`）：组合 pbw/key_level/etf 既有信号，
  8 项验证信号判多空 + 情景倾向（基准/熊市加深/提前修复）+ 日历倒计时 + 点阵图情景映射；
  `key_level_watch` 支持 `KEY_LEVELS_EXTRA` 自定义结构位。均观察器，不进决策链。
- ★ **均线粘合突破回测**（2026-10-23，`scripts/backtest_ma_convergence.py`）：读 backend-pack，
  信号=MA5/10/20/60 间距≤2.5% 连续 3 日 + 站上全部均线 + 量≥1.5×；近 1 年 2439 笔，T+10 均值 0.52%、
  中位数 -0.67%、胜率 44.5%、盈亏比 1.47；**低位组不具备修复价值**（中位数 -1.27%、胜率 38.8%），
  普跌日更差；结论/产物见 `reports/ma_convergence/report.md` 与 2026-10-23 daily §115。
- **个股一页纸诊断** `GET /score/diag/{symbol}`（`app/stock_diagnosis.py`，路径必须两段）：事实先渲染（评分盘后口径/主力/闸门缺哪条/
  龙虎榜风险/财报现金质量），每条带 `source`+`as_of`，缺失如实披露；AI 解读**按需点按钮**（12h 缓存、不进轮询），越界话术整段丢弃。
- **事实问答** `POST /score/ask`（只读、不落库、不做交易动作；输入清洗 + `<<< >>>` 分隔块 + 输出侧机械拦截；3s 限速；首次取事实 11s ⇒ 30min 事实缓存）。
- **个股异动** 唯一口径 `routers/stock.py::_detect_anomaly()`（8 条规则；涨停/跌停用真值限价比价；放量要求量比≥3 **且** |涨跌幅|≥2）。
  单票轻量闸门 `GET /api/stock/anomaly-signals/{symbol}`（毫秒、不调 LLM）⇒ 详情页挂载时调用、折叠标题先标标签；
  LLM 深读 `GET /api/stock/anomaly-analysis/{symbol}`（30 分钟复用窗口、失败不写缓存、结论不进决策链）。
- **观察池入口** `components/AnomalyEntry.vue`（`stockHref(code)+'?anomaly=1'`，两处：工作台 `StockListsCards.vue` + `ScoreRank.vue`）。
- **盘中警示** `flash/intraday_alerts.py`（指数级）；**矛盾扫描** `contradictions/`；**事件信号** `events/signal.py`；
  **组合雷达** `portfolio_radar.py` + `/score/batch/portfolio-radar`；**教练** `coach/`（`rules.yaml` + `paper_positions`/`user_portfolio`）。
- **运维五件套** `/api/system/{status,runtime-files,memory,db-usage}` + `memory_watch.py` + `db_retention.py`。
- **评分榜双模式**：前端本地引擎 `useFrontendScoring`（K 线包入 IndexedDB + 实时行情 + 本地精算）；工作台 `loadTop` 本地优先（5 分钟复用，`topMode` 标记）。
- **板块五层**：① `mainline`/`industry_mainline` = 评分 Top50 的行业扎堆（≠板块涨跌幅）② `sector_daily`（东财，常缺行、**盘后别用**）
  + `plate_daily_zz`（zzshare，可回填，前端"板块分化"用）③ `industry_amount_share`（腾讯内存聚合）
  ④ `app/sector_momentum.py`（板块动量/异动侦测）⑤ `app/stock_moves.py`（个股级放量拉升，按 `stock_industry.main_industry` 聚合）。
  ④⑤ 只进日报/复盘，不推送不进决策链。⚠️ zzshare 104 粗分 与新浪 49 类**仅 4 个同名** ⇒ 板块层不可关联个股。
- **形态扫描（生产）**：`app/pattern_launch.py` + `/api/pattern/*` + 日批 `task_pattern_launch_scan` + 前端「形态扫描」tab。
  表 `pattern_scan_daily` / `pattern_watch`（T+1/5/10/20 追踪）/ `pattern_config`。
  ★ 陷阱：扫描日**不能用 MAX(date)**（逐股回填，当天可能只 150 只）⇒ 取"近 5 日里覆盖 ≥800 只"的最新一日。
- **市场底确认清单（C7）**：`app/policy_bottom_watch.py`，**纯观察器零决策链**，五条（国家队公告/成交<1.3 万亿×3/创业板周线转涨/
  涨跌比>0.8×2/10Y<5% 或布伦特<95），达成 4/5 首次推一次企微；**试错仓明确不做**。
  第①条三层证据：公告提示（`policy_announcements.py`，只提示不打勾）+ ETF 份额异动（连续 2 日 ≥8% 自动打勾）+ 人工覆盖优先。
  日批顺序：`etf_share_watch` → `policy_announcement_watch` → `policy_bottom_watch` → `daily_report`。
  ⚠️ 数据坑：`market_amount_daily` **不存在**（用 `intraday_path` 沪+深末点）；`macro_daily.date` 混 `2026/9/7` 格式（**必须解析 datetime 排序**）；
  `market_emotion_daily.up/down` 是**前一日**宽度、`close_*` 会冻结 ⇒ 判据用 `close_*` + 同双校验，不合法标 `insufficient`（**缺失≠不满足**）。
  ★★ **2026-10-19：这个"混合日期格式"的坑还有两个消费方，已修** —— `flash/store.load_macro_daily_history`
  与 `coach/rules._usd_5d_change` 都写 `ORDER BY date DESC LIMIT N`（文本排序）⇒ 取到 9 月那批；
  后者因此判"序列过期"并 `return None` ⇒ **外部领先预警（纳指隔夜 + 美元 5 日）被无声关闭了两周**。
  修法：`macro_daily` 只有几十行 ⇒ **全量取回 + 按日期对象排序**（别再靠 SQL 文本排序）。
- **数据源实测**：ETF 份额主源 = 上交所 `query.sse.com.cn`（`STAT_DATE` 可查历史、`pageSize=5000` 一次 924 只、`TOT_VOL`=总份额万份）；
  深交所 `CATALOGID=1945` 固定 10 条/页（758 只 = 76 页）⇒ 159915 **有意不纳入**。
  巨潮公告 `searchkey` 是**分词全文匹配**（"汇金"命中"承兑汇票/募集资金"）⇒ **不能当精确判据**，必须按日全量拉 + 本地连续字串过滤。

## 10. 股票池 / 榜单口径（2026-10-11 裁决）
- 快照 / `/batch/top` / 精算榜 = **全市场口径（含 688 + 创业板）**，只剔 ST + 市值≥50 亿 + 价≥3 元
  （`routers/scoring._pool_quality_filter`，三路共用）。**不许用过滤抹平差异**（科创板是机会发现口径）。
- 前端本地榜 `useFrontendScoring.isValidStock` 只剔 ST/亏损（创业板+科创板全放开）；`generate-kline-pack.py` 的 `DISABLED_PREFIXES` 已清空。
- ★★ **腾讯 K 线 WAF（2026-10-21）**：`web.ifzq.gtimg.cn` 是**滑动窗口配额**（本地单请求 200，不代表没被限）；
  2144 只实测被压到 ≈0.4 QPS，前端包 150 分钟 timeout。铁律：**退避必须按"两次 501 的间隔"加码**
  （"冷却期内再 501 才 ×2"在全局门下永不成立）+ **501 不能记成个股失败**（会造成请求正反馈）+
  撞墙同时降速（×0.6，下限 0.25 QPS）。细节见 2026-10-21 daily §100。
  ★ 前端包（18:00）被拖长时会与后端包（19:00）**重叠**，而 GitHub runner 出口 IP 不保证不同 ⇒
  `backend-pack` 已加 `Wait for frontend pack` + **in-progress 守卫**（兜底 schedule 不再双跑），
  timeout 360；两条 job 都打 egress IP 便于判断是否同 IP。
- K 线包已扩 688（`_pack_quality` 撤剔除，包 +2.6MB，RAM 不变）；战法池自身 filter 层仍剔 688 ⇒ 无害。
- ★ 观察池不得混入 ETF/指数：`mainforce_state` 宇宙继承 `backtest_prices`（含基准 ETF，带 sh/sz 前缀）⇒
  `routers/scoring._is_stock_code`（6 位纯数字 + 0/3/6 开头）在 live 重算 + 快照读取**双处过滤**。
- ★ 陷阱：`live_ranking._build_pool` 注释自称"复刻 score_top 的池子"——**"复刻"就是漂移源**；快照（22:43）永远赶不上 Actions 精算榜（次日凌晨）。
- ⚠️ `_pool_quality_filter` 只管批量池，详情页 `score_single` 不经过它。

## 11. 模拟盘 / 决策链事实
- ★★ 平仓价与退出日**必须成对赋值**（`_close_position(..., price_date)`，`exit_price_date` 列；`paper_stats`/`paper_attribution`
  排除 `exit_price_date IS NULL`）。2026-10-18 修：此前 9/46（20%）成交价落在当日 [low,high] 之外。回填 38 对 / 4 校正 / 4 无法归属。
  ⇒ **跑任何模拟盘绩效评估前先看 `scripts/paper_vs_backtest_check.py` 的价格自检**。
- F1（模拟盘 vs 回测引擎，同批 41 笔可信）：胜率 43.9% vs 41.5%、均 −0.311% vs −0.263% ⇒ **撮合假设与实测基本吻合**。
- ★ 防御市（regime=defensive）`is_strategy_admitted()` 对全部战法返回 False ⇒ 入场层全禁（扫描层仍攒样本）。
  **决定：不开影子仓**（避免复现已被回测否决的场景、弄脏"模拟盘"口径；补样本用回测切片快两个数量级）。
- ★ `MAINFORCE_MODE` 定案 **off**（出货乘数 `mult` 自 P1-12 方案A 起**无任何消费方**，只作标签）⇒ auto/off 等价，
  留 auto 会让未来接线把未预登记背书的乘数静默启用。四处配置已统一；Render 控制台若仍 auto，`/api/health.switches_mismatch` 会报。
- ★ 矛盾验证闭环：91 条里 **75 条属非方向性类型（设计上不验证）**，真正有方向的只有 19 条 ⇒ "验证数少"多数是结构限制。
  日批已调 `validate_yesterday()` + `today` 改北京时间 + 跳过原因拆 `非方向性/超龄作废`。
- ★ 通用教训：**"样本不够"要先区分「没在产生」「在产生但没被记录」「在设计上就不产生」**，三者修法完全不同。

## 12. 项目约定 / 用户偏好
- ★★ **推送纪律**：不自行 `git push`；改完先汇报改动 + 验证结果，等指令再推；未明确要求不自动 commit。
- 日报不推企微、只前端 `/report`；主使用习惯 = 每天挂 Top50 看实时行情（主链路 = 后端评分，前端本地计算次要）。
- 本机：Windows GBK；起后端先 `PYTHONIOENCODING=utf-8`（否则 lifespan 直接失败，易误判）；
  HTTP 验证最稳 = 单进程 uvicorn 子线程 + urllib。
- gh-pages 三写入者必须同一 `concurrency.group` + `cancel-in-progress:false` + `keep_files:true`。
- `report_store` **不能被"顺手写"**：`_weekly_due()` 自愈判据是"最新一份报告（不看 tag）的日期"⇒ 新落库报告会破坏周报漏跑自愈。
- 周度闸门别自己写 `weekday()==4`：用 `_batch_trading_day()` + `_week_last_trading_day(d)`。
- 文档：`README.md`（门面 + 红线 + **LLM 外发数据清单**：日报/简报/战法诊断/复盘/盘中异动解读都会把持仓送出网）；
  `开发文档.md`（动手手册，6 条红线 + 架构速查 + 已验证/已证伪清单 + 不做清单）；`Agent知识库_完整操作手册_v3.1.md`（第九章=数据包与迁移，
  **删任何包头/包文件前先查消费者矩阵**）。`CONTEXT.md` 停在 2026-09-06，别再当现状读。
  ★ 维护约定：稳定规则写手册；**易变清单（表结构/任务表/进度）只给入口不给快照**。

## 13. 工程方法论 / 踩坑精华
- ★★ **新增日批任务前先 grep 任务键与函数名**：`task_sector_snapshot` **已存在**（板块每日快照），
  本次同名 `def` **直接覆盖旧函数**、且 TASKS 里两个键指向同一名字 ⇒ 旧任务被静默替换（编译/启动都不报错）。
  ⇒ 新任务命名先 `grep -n "def task_"` + `grep -n '"<key>"'`，并跑一次 `len(TASKS)/DEFAULT_ORDER` 一致性检查（含重复项检测）。
- ★ **`",".join("%s"*n)` 是坑**：join 作用在【字符串】上会逐字符迭代 ⇒ 占位符变成 "%,s"（psycopg2 抛 ValueError；mock 掉 psycopg2 的单测漏过）⇒ 一律 `join(["%s"]*n)`（2026-10-25 实测）。
- **验证**：`py_compile` 查不出 NameError ⇒ 真 import + 真调用 + 独立进程；空数据 0==0 是假绿灯（先校验样本非空）；
  ★★ 同批次不对同一文件连发多编辑（静默丢，分批 + 每批 grep 复验关键行）。
- **数据/字段**：缺数据 `None` 不填 0；`dict.get(k, default)` 对 None 不生效；跨系统按字段名取不按位置；
  同一指标一页一口径；一个字段不回答两个相反问题；改枚举同步硬编码数量。
- **外部源静默失效**：恒 0 比报错危险（被 docstring"属正常"合理化）⇒ 显式 `available/reason/stopped_since` + 保留 falsy 旧字段。
- **SQL/双库**：PG/SQLite 四坑（JSON 列已对象别再 loads / Decimal 显式 float / NULLS LAST 是 PG 专有 / 占位符统一 `%s`）；
  `INSERT OR REPLACE` 整行替换先读合并；加列用 `ALTER TABLE ADD COLUMN`；★ **SQL 里的字面 `%` 必须写 `%%`**（`LIKE '688%'` 会报错，用 `LEFT(code,3)`）。
- **前端**：未 import 却调用 = 静默失效（vite 不查未定义标识符）；"信息只在某阶段看得到"= 先查 `v-if` 在哪个分支。
- **决策/语义**：缺证据 ≠ 反证；完成时刻不确定 ⇒ 事件驱动 > 轮询；展示层与计算层都显式区分 0 与缺失。
- **PowerShell/git**：`git commit -m` 单引号且内容无引号；`python -c` 含中文/%/in 易解析坏 ⇒ 写临时脚本。

## 14. 其他长期事实（细节见对应 daily）
- **主力节奏跟随框架（项目北极星）**：跟对主力节奏但永远慢一步。三层可靠度递减：①状态（有回测背书→可决策）
  ②方向（flow5 倒 U / 两融，看连续趋势）③时点（仅形态参考，永不进决策链）。红线：盘中观察→盘后确认→次日执行。
  ★ flow5 IC / accum-distribution 是**横截面证据（选股）**，"跟节奏"是**时间序列命题（择时）**——横截面 ≠ 时间序列。
- **环境传导链**：`mainforce/confluence.py` 四层合成 宏观±2 + regime±2/±1 + 板块±1 + 个股±2，sum(−7~+7)。
- **LLM**（2026-11-07 更新，原条目写的是已下线的主力站 R1）：主力站已主动下线（`LLM_MODEL` 清空），
  正式链 = 免费站 SenseNova；`LLM_FREE_SHADOW=1` = 影子站**排除出正式链**（名字反直觉易设错）；
  单站连败 2 次→熔断 30min；排障 `/api/system/llm-usage`。`render.yaml` 只是变量清单，不是事实来源。
  ★★ **跨项目铁律**：另一项目 `D:\stock-scoring\xiaopage`（仓库 `klen-h/xiaopage`，
  产出「李大霄视角」卡的上游）**共用同一个 SenseNova Token Plan**；两边各维护一份
  `DEFAULT_MODEL` / `KNOWN_DEAD_MODELS`，对方 `scripts/utils/llm.js` 注释明确要求
  「与 stock-scoring 的 `_MODEL_KNOWN_DEAD` 保持同一份名单，两处要一起改」。
  ⇒ **换模型 / 加 dead 名单，必须同时改 `backend/app/flash/llm.py` 和
  `xiaopage/scripts/utils/llm.js`**；只改一处 ⇒ 那边模型下线后 LLM 全挂，
  本项目「李大霄视角」卡随之静默断更（不报错，只是不再更新）。
  两边都是 **env 优先**（这边 `LLM_FREE_MODEL` / 那边 `LLM_MODEL`）⇒ 正确修法是
  「改默认值 **+** 旧 ID 列入 KNOWN_DEAD 护栏」，不是去各平台改 env。
  当前状态：本项目已切 `glm-5.3` 且把 `glm-5.2` 列入 dead（`b9052a01`）；
  **xiaopage 仍是 `glm-5.2`，待同步**（公告 11-18 下线）。
  ★ 通用铁律（2026-11-07 审查实证）：**跨项目 schema 兼容 ≠ 语义兼容**。
  lite 字段只增不删、push 链路完好，但上游重写提示词让 `sentiment_score`
  改按市场计分、`operation_advice` 变成原话摘录 ⇒ 字段名/类型全没变，
  消费侧却被静默换义，历史与新数据混在一张表且**零报错**。
  上游改提示词/判据时，消费侧必须有 `prompt_version` 一类的口径标记。
- **宏观面板**：`macro.py` 已抓 A50/纳指期货/恒生科技/美债/VIX/美元/离岸在岸人民币/金龙指数/原油/黑色系；
  顶栏外盘四件套 = A50/离岸/布伦特/纳指期货 + 隔夜累计变化（自上次 A 股收盘）。`macro.direction` 早盘锁定（08:55–13:00 一次，当日固定）。
- **coach 外部领先预警**：纳指隔夜 + 美元 5 日，**仅 defensive 市有增量**；⚠️ 纳指隔夜 IC 0.1609 在可交易口径塌陷至 0.0115（已如实标注"解释/风控用途"）。
- **涨停梯队**（zzshare 日批）+ 炸板率/大面率（按板幅分桶、剔一字板）+ 连板断层判读 + 昨日涨停赚钱效应。
- **跨市场因子**：外部因子按"同日"对齐 = 时区前视 ⇒ 评估一律 lag1 / "A 股开盘前已知"口径；价值常非线性 ⇒ 必须分组检验。
- **因子体检周期化**：`subfactor_ic_backtest.py` 每月首个交易日随日批跑；幂等判据必须读库（Actions 每次全新 checkout）。
  企微**不支持 markdown 表格**（自动转列表）。
- **部署**：★ 排查线上异常第一步 `curl /api/health` 看 `build`（=RENDER_GIT_COMMIT 前 7 位）vs `git rev-parse HEAD`。
  数据源告警两道闸：`_NO_WECHAT_SOURCES`（东财板块/主站，封 IP 常态有兜底）+ `WECHAT_SOURCE_ALERTS=0`；
  抑制时日志有 `[health] 已抑制企微推送` ⇒ **收到推送但无此行 = 旧代码**。
  生产 Python 3.9 **禁 PEP 604**；FastAPI 无 await 的路由写 `def`；后端日志 ASCII。OOM 诊断要问"哪个请求一次性灌入"。
- **回测数据质量**：体检 `scripts/audit_backtest_data.py`，源异常日标 `price_anomalies`（集中 2024，源里不可修复）。
  ✅ gate-watch 早已优化：快照读 0.000s（热）/ 1.4~5.5s（冷）vs live 39.8s；快照 >5 天会回退 live（异常态宁慢要真数据）。
  ✅ 盘中 `score_single` vs `batch/top` 不同分 = `_calc_technical` 不用当日半根 ⇒ 已加 `kline_cache.append_intraday_bar()`
  （零网络，**合成序列绝不写回缓存**）；两套指标末根 ≤0.012 系统差 ⇒ 评分统一用 fast。
  ★ `_tencent_cache_key` **只认裸 6 位码**（传 `sh600000` 取不到行情 ⇒ 静默不合成）。
  ✅ `score_snapshot` 已改 22:30-24:00 + 判据改用**数据包日期** + "当日已写不覆盖"；日批 `mainforce_signal`→`mainforce` 键名 bug 已修
  （曾致 BucketStats 吸筹/出货分桶整整一个月零数据）。★ 教训：`_heavy()` 里的循环在 READ_ONLY 下 = 死代码，
  改之前先确认**线上到底哪条路径在跑**（"修在不跑的路径上"已发生两次）。
- **战法池口径**：`backtest_prices` 池 = 战法选股 ∪ 近 30 天上榜 + ETF（≈810~995 只，全主板）⇒ **有选择偏差且自我固化**
  （没选中 ⇒ 无数据 ⇒ 永不可检验）；该表**不是全市场**，由它自算的涨停名单必然偏少。
- **春节效应落点**：`calendar_exception` 独立字段（`app/spring_festival.py` + `trade_brief.py` + Workbench 独立块），
  `overrides` 仅在 `regime∈{defensive, neutral_bearish}` 给出；**不改 `trade_gate.evaluate`/`REGIME_ALLOWED`/`REGIME_POSITION`**。
  定位长假用「当月最长休市缺口」，不硬编码（22/22 吻合）。**未做**：企微推送、日报小节。
- **观察池涨跌幅**：`gate_watch` 接口**不含 `change_pct`**（全池重算会 >30s）⇒ 前端一律 `getBatchPrices` 批量补（榜单页 09-22 起、工作台 09-30 起）。
- 轮询接口必须"裁列 + 截断正文"（`SUBSTR`，SQLite 无 `LEFT()`）；判据：前端定时轮询 + 返回表行 ⇒ 先问"列表需要整行吗"。

## 15. 计划索引
- `PLAN_NEXT.md` = **权威待办**（顶部 5 行开工摘要 / A 等时钟 / B 已清零 / C 立项 / D 不做）。
- `PLAN_SCORE_EDGE.md`（评分 KILL 判据 v1.1 + 结果 §9）、`PLAN_MAINFORCE_EDGE.md`（主力节奏 v1.0）、
  `PLAN_PATTERN_LAUNCH_EDGE.md`（形态 v1.0 预登记）、`PLAN_RESERVE_SIGNALS.md`（储备信号 P0~P2 已落地）、
  `AUDIT_PLAN_2026-09-12.md`（旧看板 36 项审计，**`PLAN_2026-09-12.md` 已退役**）、`EGRESS.md`。


---

# ★ 性能基线（2026-11-01 实测，与上面"架构"并列的硬事实）

- **Supabase 实例在 `ap-southeast-1`（新加坡），每次 SQL 往返固定 ~570ms**
  （连续 12 次 `SELECT 1`：566~576ms 极稳；首连另 +2.8s TLS）。端口 6543 = pooler。
  **不是限速**——限速表现为突发变慢/拒绝，实际是每次查询都稳定多付固定延迟。
  ⚠️ 因此本项目性能第一定律：**优化方向永远是"减少往返次数"，不是"优化计算"**。
  多次点查的端点必然慢；读多写少的数据应进进程缓存/本地包。
- GitHub Actions（欧美 runner）到新加坡同样 100~300ms/往返 ⇒ 产包/日批里的
  DB 查询也慢，同因。
- **数据包（pack）已知缺陷**：增量更新的 `_merge_exdiv` 用一次 zzshare factor
  缩放旧历史近似复权 ⇒ factor 缺失/多次分红累积 ⇒ 复权断层（实测 000807：
  历史与实时差 32~36%，10-30 断层 +37.8%）。已加读侧防线
  `kline_cache._impossible_jump`（末 5 根 >31% 跳变 ⇒ 判不可信走实时）。
  **包不会自愈**（`--backfill` 只补缺失日线）；根治需全量重建或改 `_merge_exdiv`
  （先验证 zzshare 与包的复权口径一致，否则会把全市场改错）。
- 详情页提速后首屏热态 ≈0.2~0.3s（2026-11-01）：本地评分 + `/score/{sym}/context`
  （14ms 带缓存）+ 财报进程缓存 + regime 建表进程标志 + 恢复改 to_thread。
  `/score/{symbol}` 完整精算只在"本地包不可用/包过期（每天 15:00~18:00 窗口）"时走。

- ★★ **Git 推送（2026-11-25 更新，**DOM 污染时代**）**：
  原有 `-p 443 -o HostName=ssh.github.com` 方案**现在也会超时** ——
  `Resolve-DnsName` 把 `github.com` 解析到 **`20.205.243.166`**、`ssh.github.com` 到
  `20.205.243.160`（Azure 段），这两个 IP **完全不通**（TCP 端口测试却是 True，假阳性）。
  ⇒ **必须绕过 DNS 直连真实 IP + 轮换**（IP 成功率随时间波动，别认死一个）：

  ```powershell
  cd 'd:\stock-scoring\stock-scoring-v2'
  foreach ($ip in @('140.82.112.3','20.27.177.113','140.82.113.3','140.82.114.3')) {
    $env:GIT_SSH_COMMAND = "ssh -o HostName=$ip -o HostKeyAlias=github.com " +
      "-o StrictHostKeyChecking=no -o ConnectTimeout=12 -o ServerAliveInterval=10"
    git push origin main 2>&1 | Out-Null
    $n = git rev-list --count origin/main..HEAD
    Write-Output "$ip => 未推=$n"
    if ($n -eq 0) { Write-Output "成功IP=$ip"; break }
  }
  ```

  ⚠️ **`Test-NetConnection :22/:443` 返回 True 不能当可用判据** —— 必须实测
  `ssh -T` 认证 + `git push` 全链路 + `rev-list --count` 校验归零。
  ⚠️ `git -c core.sshCommand=...` 传参有时被 curl/引号吃掉，`$env:GIT_SSH_COMMAND` 更稳。
  服务器侧走 `https://ghfast.top/https://github.com/...` 镜像，**不受此影响**。
  用户反馈浏览器直连 GitHub 也慢/超时 —— 日常浏览建议用 `bgithub.xyz` 等镜像。

---

# ★ 用户推演 / 交易纪律（2026-11-25 用户自订，他明确说"不改规则——那是系统存在的理由"）

这些是**用户的人工执行纪律**，不是要改系统代码。AI 在给建议时必须按这套口径：

1. **隔夜监控集** = 纳指 + SOX 费半 + NVDA + VIX + 布伦特；
   成长腿开盘预估 = `min(纳指跌幅, SOX÷2.5)`；存储链单独用 `MU × 0.6~0.7` 映射。
   （系数是经验初值，待回测校准）
2. ★★ **止损两层架构**（这是他自我修正后定下的，此前是错的）：
   - **腿级止损**（决定各腿出场，**一腿一变量**）：
     红利腿 → 上证收盘破 3500 **或** 银行板块失守 MA20；
     油气腿 → **布油收盘 <86**（催化剂证伪）；
     成长腿 → SOX 次日跌幅继续 >7%，**或**创业板收盘 <2188。
   - **组合总闸**（只决定整体降仓，**不是任何一腿的出场**）：上证收盘 <3500 → 总仓位降到下限。
   - **反例标准答案**：布油 <86 而指数还在 3520 ⇒ **油气腿砍、红利腿不动、成长腿不动、总闸不触发**。
   - ⚠️ 他原先把"组合总闸"当成"各腿出场依据"，自己承认是把两个层级的开关焊在一起。
3. **情绪双口径**：涨停 ≥40（水平）+ 今日/昨日 <0.5（斜率），**斜率优先**。
   绝对数过但斜率 fade ⇒ 按 fade 处理。跃迁卡 `55/146=0.38` 已采纳为标准件。
4. **盘中值=监测，收盘值=决策**；事件变量（油）**9:15 强制重拉**；
   ★★ **开盘首 60 分钟不做任何方向结论**（他 11-24 22:57 在开盘 27 分钟就下结论，自己定性为
   "比加权错误更基础的四律错误"）。
5. **成长腿就绪度 = MA20 距离**：站上 MA20 且当日 ≥1.5% 才触发（800 根回测口径）。
6. **概率校准机制**：核心验证项 miss ≥2 → 基准情景 **-10~15pt** 向证伪方向倾斜；
   连续两晚 miss → 触发"换尺子"评审。
7. **不改规则** —— 那是系统存在的理由。

⚠️ **推演登记节奏**：他要求"只挂预案不动登记" —— 收盘落桶后**一次性**更新概率，
**不要盘中反复修订**（避免制造修订循环）；同一有效期**只能有一条 active 推演**
（11-25 曾出现两条重叠，会让日批推两遍企微）。

⚠️ **识别用户数据的时间差**：他常引用自己拉的数据（比系统早几分钟到几十分钟）。
2026-11-25 实测：他 22:42 说布油 88.07(+1.6%)，00:01 系统已是 86.80(+0.13%)
—— **不是数据源错误，是时间差**。给建议时要先核"现在"而不是采信他引用的"刚才"。

- ★★ **Supabase 大 JSON 表的读取代价**（2026-11-04 实测，`macro_daily`）：
  表只有 **44 行**，但单行 `data_json` 有**几百 KB** ⇒ `SELECT date, data_json` 全表
  要拉十几 MB，国内 **12.7 秒**（`_macro_snapshot` 26.9 秒）。
  两条纪律：
  ① **请求路径上绝不 `SELECT *` / 全表取 JSON 大字段** —— 用 PG 的
     `col::jsonb->'k'->>'f'` 在服务端取值，或只 `LIMIT` 到真正需要的条数；
  ② 只在**日批/后台**做的重活，一旦被搬进"每次请求都算"的路径，必须同时加
     **进程内缓存**（key 用日期）或**落库复用**（如 `policy_bottom_watch` 的 peak）。
  同类风险：`macro_daily` / `macro_history` / 各类 `*_daily.data_json`。
