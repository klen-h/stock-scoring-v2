# 长期记忆（stock-scoring-v2）· 核心铁律版

> **接续方式**：上下文 = 本目录 Markdown（已 git 跟踪）。新会话第一句：
> `读 .codebuddy/memory/MEMORY.md + 最近 2 天 daily，复述进展与未完成项再继续`。
> 顺序：本文件 → 最近 1~2 天 daily → `docs/plans/PLAN_NEXT.md` 顶部「开工摘要」。
> ★ 本文件 = **跨会话必须记住的结论与铁律**（压缩版）。完整经过/证据/逐条验证在各日 daily，**要细节先 grep daily**。

## 0. 当前状态（2026-12-20）
- ★★ **前瞻采样自 2026-12-21（周一晚日批）起自动开始**，三条都**只观察、不进决策链**，判据已冻结、不许看结果改：
  ① P1 候选策略影子（`candidate_lab_shadow`，≥20 信号日且≥60 笔才出 GO/KILL，最早约 2027-01-22；P2 纸面组合 GO=0 未启动）；
  ② **消息映射 flow_top5 前瞻影子**（`jin10_map_shadow`，预登记 `PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md`，
     中期查看 ≥30 笔且≥6 映射日**只许 KILL**，主判据点 ≥60/≥12 约 2027-01-05，终判即冻结采样；月末 `verify_monthly` 自动复核）；
  ③ `pick_signals` 统一选股台账（攒数据中）。
- **周一（12-21）要人工看一眼**：日批日志有 `候选策略影子: 2026-12-21 记录 N 行（前瞻）` 与
  `消息映射影子: 2026-12-21 映射 N/可交易 M · flow_top5 5 只 · 新增 K 行`；CLI `scripts/candidate_lab_shadow.py --action health`、
  `scripts/jin10_map_shadow.py --action health`。首次运行会在生产库自动建 `jin10_map_shadow` / `jin10_map_shadow_day` 两张表。
- **服务器需 `./deploy.sh` 后才是新版**（候选策略实验台只读页 `/candidate-lab`、6 条补鉴权接口、盯盘消息池、
  情绪对账剔除说明）；GitHub Actions 日批用 main 分支代码，推送后即生效。
- **上游数据缺口（未修）**：生产 `stock_facts_wide` 缺 **2026-12-16**（`strategy_results` 同日缺扫描）⇒ 12-17 映射日
  flow_top5 无信号；要补请人工重跑 `stock_facts_wide` 任务，影子会在下次日批自动补记。
- `market_emotion_daily` 历史脏行**未改**（8 条预判=前一日收盘、10-26/11-11 两条垃圾竞价、11-09 收盘写于 11:31）：
  对账页已自动标注剔除、B1 竞价样本计数已只认真数据；清理 SQL 见 2026-12-20 daily「阶段 3b」，清不清由用户定。
- **2026-12-20 事故**：调试脚本没带 `DATABASE_URL` 误连生产库，删了 `backtest_prices` 的 sh000001（已恢复 622 行；
  残留仅成交量口径为精确手数）。防线：`backend/tests/conftest.py` + `lab_testkit` + 开发文档 §3.8 ——
  **一次性脚本先设 `DATABASE_URL=sqlite:///...`**。
- **研究侧三条线全部封闭，结论都是"无预测力"，别重复挖**（§7）：消息面（快讯→题材/行业 3 构造 + 马后炮）、
  资金面（行业净流入）、阶段（题材层不可测 / 行业层 KILL）。
- `pick_signals` 统一选股台账已建（`app/pick_signals.py`，`GET /api/market/pick-signals/compare`）；
  **2026-12-26 新增信源 `top50_tbuild`**（评分 Top50×建仓计划影子选票：真实支撑 + `pattern_hit=0`+`vol_ratio≤1.2`；
  日批任务 `top50_tbuild_shadow` 紧随 stock_facts_wide；**只记账不决策**，收益由 update_shadow 次日开盘
  T+1/3/5 跟踪；12-25 首记 3 只（002517/300358/600884）；攒 ≥30 交易日再判，模块 `app/top50_tbuild_shadow.py`）。
- **判断台账 `judgment_ledger`（2026-12-27）**：给 5 个「L0 全缺」判断补最小闭环（留档+事后对账）——
  `exit_advice`(清仓/减仓½/减仓⅓/关注减仓/持有/可加仓)、`stock_tier`(alert/watch/safe/unknown)、
  `observer_digest`(5 提取器 alert/warn/info/ok)、`copper_watch`(supply/demand/reflation/…)、
  `tell_watch`(rotation/pressure/systemic，12-27 扩源)；
  表 PK(date,source,target)，基准=**判断日收盘**、T+1/3/5/10 收盘收益；`stats()` 按 source×verdict 分组只给实际收益不判对错；
  日批任务 `judgment_ledger`（排 policy_watch/scenario_watch 之后）；接口 `GET /market/judgment-ledger/{stats,list}`；
  12-25 首记 22 行。模块 `app/judgment_ledger.py`。
- `lidaxiao_comment_sentiment` 已接（跨仓 xiaopage → 本项目），0 行，等每日 21:00 首跑。
- 评分分市况 H2'/H3 已上线；**H2' 影子期自 2026-10-23**，需前瞻阴跌段 ≥10 才可判（月度自动）。
- 评分排序权重**不动**（V0/V1/V2 全 KILL，根因在池构造不在权重）。
- 权威待办 = `docs/plans/PLAN_NEXT.md` 顶部「开工摘要」；**B 类待拍板 = 0**。
- ★★ **C1（regime 框架检验）2026-10-11 就跑完了 = KILL，别再当"未检验假设"重新立项**：
  `scripts/regime_edge_check.py` 存在、已注册 `edge_verify.SCRIPTS`（月度自动复检）、
  `SIGNAL_STATUS`「判市框架」已披露「跟随减仓无增量（防御期少赚 10.65pt，判市滞后）」。
  结果：34 个不重叠 20 日窗口，vs 永远满仓 **−0.297pt**、95% 上界 +0.241pt ≤ +0.50 ⇒ KILL。
  ⚠️ 本条曾写成"讨论稿 v0、判据未冻结、未跑"，与本文 §7 表自相矛盾 —— **2026-12-13 纠正**。
  后续只剩 `PLAN_NEXT` 附 A 末尾三个候选：① 判市**滞后修偏** —— ★ 其实 **E2 就是那个"更快的代理"**
  （计划原文："对均线滞后的候选对冲"）；**2026-12-13 已处置**：接进 regime（个股仓位解禁）被功效否决，
  但 E2 自身以**宽基择时**形式进了决策链（`PLAN_E2_DECISION_CHAIN`，见 §8）；
  ② 定位（"regime 只作叙事与状态展示、不做择时"）✅ **2026-12-13 已写进 `开发文档.md §4` 表**；
  ③ 月度复检（已自动）。
- **① 已否决 = 不立项（2026-12-13，功效分析否决，未跑、未看任何收益）**：
  `docs/plans/PLAN_REGIME_E2_RELEASE.md` 记录了完整算术。要点：
  defensive 1,531 天中 E2 命中 **115 天 / 31 簇**（20 年全部）；加仓 0.5 的期望增量 = 1.37pp×0.5 = **0.69pt/簇**，
  而全市场等权 20 日波动 6.7%×0.5 = 3.35pt ⇒ n=31 时 **SE 0.60pt** ⇒ **t≈1.1、功效≈20%**。
  要 t=2 需 **94 簇**（还要 ~40 年）⇒ **任何可预见时间尺度上都无功效**。
  且 0.69pt **本身低于 GO 门槛 +1.0pt** ⇒ 跑出来只能写 PARTIAL（项目明令避免的"月月推没结论"）。
  ⇒ **C1 候选①「判市滞后修偏」永久关闭**：任何"更快的代理"只要仍是稀有事件（E2 21 年 60 簇），都撞同一天花板。
  正当出路只剩两条（都不是新检验）：regime 只作叙事（已写进 `开发文档.md §4`）；E2 作**独立**择时信号、不依附 regime（属产品决策）。
- ~~非阻塞遗留~~ `market_emotion_daily.date` 写入日问题已于 2026-12-20 收口（见 §2）；`eq_anchor_history.updated_at` 全 NULL（无害）。
- **A2/A3 复核（2026-12-20 生产只读）**：A3（影子榜权重解冻）= **PARTIAL**，到期快照日 56 个，zero 超额差 +0.13pt（P=0.0198）低于 GO 门槛 +0.30pt、grad +0.02pt（P=0.3034）⇒ 继续攒样本、**不支持解冻**（本地旧快照 PASS +0.32pt/n=26 不采信）。A2（回避侧）样本闸**未到**：`ranking_live` 仅剩 10 个快照日（12-04~12-18，缺 12-16）、T+5 到期 5 日（需 ≥20），根因是 `db_retention` 对 `ranking_live` 默认保留 14 天（当前 12MB，库 431MB）⇒ 不改保留/归档永远到不了 20 日；达标前不实现 `--source=live`、不看数字。
- **A2 归档已落地（2026-12-20，用户确认）**：`ranking_live_history` 紧凑表（字段 rank_date/rank_pos/code/name/total_score/archived_at，无 payload）；`db_retention.cleanup` 清理 ranking_live 前自动归档、失败则跳过删除；生产已回填 10,000 行 / 10 日 = 1.6MB（库 376MB）；A2 仍 5/20 到期日，预计 2027-01 中旬达标；达标前不实现 `--source=live`、不看收益数字。
- **第一档数据精简（2026-12-20）**：生产库 **431→374 MB**；`mainflow_history` 留 90 天（113,570 行，58→17.3MB）、`egress_*` 14 天、`memory_probe` 7 天、`t_plans` 去重+删旧+清空 `candidates_json`（4.84→0.94MB）；`lhb_history` 留 400 天；主状态/ranking_live 真空回收 bloat；`backtest_prices` >900d 未动。备份在 `backend/data/archive/tier1_20261220/`（gitignore）。规则已写入 `db_retention` / `memory_watch` / `t_trade_exec`，**未 push/deploy**（生效前旧服务器仍会写 candidates_json）。

## 1. 架构与部署
- ★★ **生产 = 自有服务器**（Render 已弃用，512MB 一天多次 OOM）。`/www/wwwroot/stock-scoring-v2`，
  `systemctl restart stock-scoring`，uvicorn `:8000`，nginx 同源反代 `/api`。**一键部署 = `./deploy.sh`**。
- ★★ **"`git pull` + 重启后端" ≠ 部署**：不构建前端/不装依赖/不查语法/不跑健康检查。本项目几乎每轮都改前端
  ⇒ 只重启后端页面还是旧的。**给部署指令一律说 `./deploy.sh`。**
- ★★ **前端两套 base 不可互换**：`npm run build:server` = 生产（`VITE_BASE=/`、`API=/api`）；
  `npm run build` = Pages 预览（`base=/stock-scoring-v2/` + API 指 Render）。搞反 ⇒ 全 404 或全 CORS。
- ★★ **Python 3.11 全项目唯一**（Dockerfile + 5 个 workflow）。改版本机械核对 `grep -rn "python-version" .github/workflows/`。
- 单进程 FastAPI（`app/main.py`）`/api/*` + 前端静态；生产 uvicorn **不要 `--reload`**。
- ★ **Workbench CLI**（阿里云 ECS，`C:\Program Files\workbench\workbench.exe`）：**`exec` 每次独立 shell**（`cd` 用 `&&` 串），
  默认 timeout 30s、部署要 `--timeout 300`。配置在 `~/.workbench/config.json`，AI 与用户同账户共用。
- 调度器 `flash/scheduler.py` ~30 个 loop 按日幂等；**`RENDER_READ_ONLY=1` 下 `_heavy` 循环全不跑 = 死代码**
  ⇒ 重计算一律进日批。★ 循环停摆 ⇒ 数据静默断档（已 5 次）。
- 盘后链路（北京）：18:00 kline-data → 19:00 backend-pack → 20:17 → 日批 20:17~22:39（`workflow_run` 接棒，日批无 cron）。
- ★★ **重复日批真因**：backend-pack 兜底 cron 常被延迟到次日，guard 秒跳过但 run 仍 success ⇒ `workflow_run` 全量跑第二遍。
  ⇒ `_batch_already_done()` 必须用**只有日批写的表**（`batch_runs`），`daily_reports` 有多个写入方。
  **别用库里时间戳反推调度时区**（cron 一直 Asia/Shanghai）。
- ★★ **循环守卫铁律**：`*_loop` 必须用 `rules.is_trading_day()`（`weekday()<5` 会把节假日当工作日）**且显式传
  `latest_completed_trading_day()`**（不传 ⇒ 内部 `_today()`=运行日 ⇒ 写出"键=假日、正文=上一交易日"）。
  **刻意保留**：`_latest_trading_day`、`trade_plan_trigger_loop`/`paper_track_loop`（盘中另有 `is_open`）、
  `zz_finance_sync_loop`（周一）、`backtest_report_loop`（周五/六）——别误改。
- 同批日批内日期键不一致：`ranking_history`/`industry_mainline`/`sector_amount_daily` 用运行日；`plate_daily_zz`/`mainforce_state` 用交易日。
- 节假日键清理 `scripts/cleanup_holiday_keys.py`（**`llm_usage_*`/`push_log` 按自然日统计属设计，跳过**）+ 日批 `data_hygiene`。
- DB 默认 SQLite，`DATABASE_URL` 走 PG；`app/database.py` 自动转 `%s`。
- **「评分排行榜 TopN」回测默认口径 = `ranking_live`（日批全量精算 ≈2000 只，= 前端本地榜 / `/api/score/batch/top`）**。`ranking_history` 是 `score_top` 在线两阶段「简化分(动量+换手+PE)排序→只精算头部 limit+margin=100」的 Top50 快照，会系统性漏掉基本面/质量型票（002452 案例），**两表 Top10 实测 12-22~24 交集为 0，绝不可混用**（2026-12-24 回测踩坑并更正）。

## 2. 时间 / 日期口径（铁律）
- "数据所属日期"一律 `rules.latest_completed_trading_day()`（15:00 分界 + 跳周末/HOLIDAYS），**绝不用北京自然日**。
- **凡"落后/停更/过期"一律比交易日**。两把尺子：15:00（业务）vs 22:00（包可用下限）。
- ★★★ **"写入时刻" ≠ "数据所属时刻"** —— 已踩六次：`market_snapshot.saved_at`≠`data_date`；模拟盘 `exit_date`→`exit_price_date`；
  陈旧巡检比 `data_ts`；`market_emotion_daily`（★ 2026-12-20 收口：行键=`_price_date()` 行情所属交易日，预判/竞价/早盘/收盘四分支统一走 `_live_data_trustworthy`——今日实时、非磁盘快照、宽度有效、`quote_as_of` 日==行键；竞价窗口 [9:15,9:30) 且**无开盘数据不写**。历史脏行未改：8 条预判=前一日收盘、1 条收盘写于 11:31，对账页 `emotion_review` 已标注 `flag` 并剔除出命中率；`auction_*` 历史行绝大多数是 '0'，B1 竞价样本只认 `auction_up_open>0`（`edge_verify.auction_sample_days`，真实 2/20 而不是旧计数 40/20）；是否清理这两类历史行由用户决定）；`eq_anchor_history.updated_at` 全 NULL；
  **`market_events` 日期键错位（2026-12-13 修，36 行里 7 行）**——写入侧用调用方给的 date 当键、
  不校验行情缓存的 `data_date`，盘前/重启后就把上一交易日数据写到今天键下。
  ⇒ **新落库一律以"数据自带的时间字段"为准，不以调用方传的键为准**；两者不符要改键 + 告警，未知就不写。
  ⇒ 对外展示"行情是哪天的"只能用 `data_date`；`from_snapshot=True` 带 ⚠ 徽章。
- ★★ `tencent._cache`：显示时点用 `data_ts`+`from_snapshot`，**绝不用 `last_update`**（=填充时刻）。
- ★ "只在交易时段跑"的循环 + 盘后重启 = 静默陈旧 ⇒ 非交易时段必须有 `sync_snapshot_if_newer()` 路径。
- ★ `datetime.now()` 一律 `beijing_now()`；`fromtimestamp` 不带 tz 走服务器本地（生产 UTC）差 8h。
- 批任务日期由调用方传入；"连续 N 天"按交易日步进；`routers/scoring.py` 的"榜是否今天"继续用自然日**不要换**。
- 春节：每年国务院公告后把次年假期加进 `flash.rules.HOLIDAYS`。

## 3. 数据 / 缓存 / egress
- ★★★ **指数与深市个股同码**：`000905`≡厦门港务、`000985`≡大庆华科、`000001`≡平安银行。`get_kline` 用 `INDEX_MAP` 决定
  前缀 + `day`/`qfqday`；**新增指数必须同步加 `INDEX_MAP`**。⚠️ WAF 冷却分支**绝不能给指数读 `kline_cache`**（个股级，已加 `and not _is_idx`）。
  ⚠️ `backtest_prices` 里 `sh000985` 不存在、只有裸 `000985`（个股）。现象：指数 `close` **<100** ⇒ 一定串标。
- ★★ **腾讯 qt 快照下标（实测）**：`[3]现价 [4]昨收 [6]量 [7]外盘 [8]内盘 [9..28]五档 [31]涨跌额 [32]涨跌幅 [37]成交额(万)
  [38]换手 [39]PE [41]高 [42]低 [43]振幅 [44]流通市值 [45]总市值 [46]PB [47]涨停价 [48]跌停价 [49]量比 [50]委差 [51]均价`。
- 涨速自算钩在 `refresh_all_stocks` 尾部（不能在 `_fetch_tencent`，否则快照恢复把收盘价当实时价）；**数据不足返回 None 不返回 0**。
- 竞价：`market_emotion_daily` 三组互不覆盖字段（主 / `close_*` / `auction_*`）；`_emotion_daily_row` 必须组装整行
  （SQLite `INSERT OR REPLACE` 缺列会清空）。
- `kline_cache` 36h；`kline_count∈(0,250)` 视为截断。**`kline_cache`/`indicator_cache` 是生产表**，不可当缓存清。
- 本机持久缓存统一模式：进程内 → 本机 gzip/json → 回源；指纹单行查询；空结果不写盘。
- ★ `app/industry_map.py` = 个股→行业映射唯一缓存入口（1h），已接 mainline/stock_moves/earnings_pressure/sector_industry。
- ★★ **板块联动**（`PLAN_SECTOR_LINKAGE.md` v1.0）：`app/sector_strength.py` 用 `stock_industry` 49 行业自建行业指数
  （**不桥接 zzshare 104 板块**，与个股行业仅 4 同名）；强势 = `ret5>0` ∧ 前 30% ∧ 成员≥5；普涨守卫 ⇒ 过滤失效；
  缺失 ⇒ **fail-open + 显式 reason**。开关 `SECTOR_LINKAGE_MODE=off|shadow|on`（默认 shadow）。
  ★ **单一静态路由别挂 `/score/<name>`**（会被 `/{symbol}` 吞），用两段路径。
- ★★ 包链：`kline-data.yml`(18:00)→前端包；`backend-pack.yml`(19:00)→`backend-pack.db.gz`（日批唯一依赖）。
  `pack_source` =「命中包→用包；未命中→回退 DB」⇒ **包覆盖口径必须 ⊇ 所有消费方池**；**质量过滤只能筛新增候选**。
- ★ 本地零 egress 库：`data/zzshare_daily.db`（4.2GB）、`backend/data/pack/backend-pack.db`（**无 688/北交、池是"当前"的 ⇒ 幸存者偏差**）、
  `data/rescan.db`。⚠️ 在工作区根，`search_file` 看不到 ⇒ **盘点本地资产用 os.walk**。
- ★★ 两源日线：`backtest_prices.close` 与 zzshare `daily.close` **逐日一致（原始价）**，可互认但**不能混**。
  zzshare `factor` 不是前复权乘数 ⇒ 算收益用**原始收盘比**。
- ★★ **Supabase 在 ap-southeast-1，每次 SQL 往返 ~570ms** ⇒ 性能第一定律：**减少往返次数**，不是优化计算。
- ★★ `gate.gate_states_for_signals` 曾单日吃掉 1.4GB（`_load_prices_map` 5 万根字节上限每次写缓存即清空 ⇒ 缓存失效）。
  已改 `research_cache.ohlc_for`/`flow_map`(24h)+30min 结果缓存。**不要**用 `load_flow_map(days=60)` 替代（实测 444s）。
- ★★ **读 `backtest_prices` 必须带窗口**：`ROW_NUMBER() OVER (PARTITION BY code)` 一次取全池最近 N 根；**禁止逐只往返**。
- ★★ **研究数据绝不落 PG**（一律本地 SQLite）。**大 JSON 表别全表取**（`macro_daily` 44 行但单行几百 KB ⇒ 12.7 秒）；
  请求路径用 `col::jsonb->'k'->>'f'` 或 LIMIT，重活必须缓存/落库复用。
- ★★ **坑 1："只缓存成功"等于没缓存**（降级/异常分支 `return None` 不写缓存 ⇒ 每次整表读，实测 515 次/32h）。
- ★★ **坑 2：多进程各持一份进程内缓存**（服务器 + 本地 + 脚本）⇒ 调大 TTL 收益按进程数打折。
- ★★★ **zzshare「题材」比 49 行业**不**更细，而且重叠到无法分组**（2026-12-13 实测 100 个在榜题材）：
  ```
  plate_type=17 题材 271 个（每日在榜 100）；plate_type=15 概念 481 个；plate_type=14 行业 104 个
  成分数（100 个在榜题材，plates_stocks 全拉）：min 8 ｜ **median 124** ｜ mean 242 ｜ max 1313
      <50 只 20 个 ｜ 50-99 24 ｜ 100-199 17 ｜ 200-499 23 ｜ **>=500 只 16 个**
      最宽：机器人概念 1313 / 芯片 1144 / 汽车类 1006 / 汽车零部件 1004 / 低价股 846
      最窄：保险 8 / 宁夏 13 / eSIM 16 / 石英材料 16
  重叠：覆盖 5722 只，**只有 15.7% 属于 1 个题材，84.3% 属于 ≥2 个**（中位 3~4 个，最多 18 个）
  ```
  ⇒ **中位宽度 124 ≈ 49 行业均值 121，并没有更细**；分布双峰（20 个极窄 + 16 个比行业最宽的还宽）。
  ⇒ 更致命的是**不互斥**：一只票同属十几个题材 ⇒ 处理/对照无法干净划分，观测会被重复计数。
  ⇒ 且 `plates_stocks` **只有当前成分**（无历史快照）⇒ 回溯 251 天 = 前视偏差。
  **结论：题材口径不适合做"板块效应"分组**（"更细所以更纯"是个错误直觉）。
- ★★★ **"个股→行业"的粒度陷阱：`stock_industry.main_industry` 号称东财"最细层"，实测仍是 49 类**
  （电子信息 955 / 其它行业 687 / 机械 / 化工…，与 `data/zzshare_daily.db::_code_industry` 完全同一套）。
  `sector_daily` 有 496 行业 + **570 个概念板块**，但**只存板块行情、没存成分股** ⇒ 项目里**没有**比 49 类更细的个股映射。
  要做题材级必须新建 `板块→成分股` 表（东财 `fs=b:BKxxxx` 或 `topic_rotation.constituents`），
  且只能拿"当前成分"回溯 ⇒ 前视偏差。细分题材库 `topic_table` 的个股只给**中文名不给代码**、且是精选核心标的 ⇒ 不能用于全市场聚类。
- ★ Actions 每次全新 runner ⇒ `backend/data/` 本机缓存全失效 ⇒ 没进包的库表每次整表读。只有两条路：并入包 / 窄化读取。
- ★ Supabase 长查询会 SSL 断连 ⇒ 大表读按 code 分块（120/块）+ 重试 + `db._reset_pg_conn()`。
- ★★ zzshare `daily(trade_date=)` 一天一请求拿全市场，但**复权口径与腾讯不同**（750 根差 5~13%）⇒ **不能整包替换**。
  正确用法：历史留腾讯包，只追加新交易日原始 bar（`update_pack_incremental.py`：重叠校验 + factor 变化检测 + 除权股回退腾讯）。
  ⚠️ zzshare 无 ETF/指数日线 ⇒ 走 `scripts/etf_index_daily.py`；增量判据必须用**最后一根 bar 日期**，不能用 `pack_date`。
- ★★ **zzshare 有历史个股分钟线**：`DataApi.stk_mins(ts_code, trade_time='YYYY-MM-DD', freq='1min'|'5min')`
  ⇒ 1min **240 根/日**（OHLC+vol+amount），5min 48 根；实测 2026-10-16 / 10-20 / 10-22 / 11-27 / 12-14 都有，
  `ZZSHARE_TOKEN` 已配置。⇒ 要做「09:35 确认价」这类**可执行入场价**检验时别再说"没有分钟数据"。
  ⚠️ 本地 `intraday_path` 只有 5 个**指数**（无个股）—— **本地表缺 ≠ 数据源缺**，判断可行性前先查 SDK 能力。
- ★★ 只加"缓存过旧⇒整批回源"会变黑洞 ⇒ **按日期增量补**（`_top_up_bars`）+ **写回本机**，仍不够才整批回源。
- 探针 `scripts/egress_probe.py snapshot/diff/top`（带 `≤` 的是上限）；Windows 先 `$env:PYTHONIOENCODING="utf-8"`。
- 包缺陷：`_merge_exdiv` 用一次 factor 缩放旧历史 ⇒ 复权断层（000807 差 32~36%）。读侧防线 `_impossible_jump`
  （末 5 根 >31% 跳变 ⇒ 走实时）。**包不会自愈**。
- `cache_release.py`：盘后 19:00 + RSS≥75%；**绝不释放** `tencent._cache`（收盘定稿）、`flash.*`、`wechat._token_cache`、`signal_bus`。

## 4. 前端纪律
- ★★ **观点输出**一律 `class="md-body"` + `v-html="renderMd(text)"`；渲染器/样式**全站各只有一份**。
  **绝不写 `whitespace-pre-wrap` 裸文本**（会把 `**加粗**` 显示成星号）。**刻意例外**：`ScoreRank` 推送时间线用 `contentSegs()`，
  **不要为它开 `html:true`**。
- ★★ **L2** `components/InsightBody.vue`（结论置顶琥珀条 + 依据折叠）；契约：首行 `**结论**：<一句话>`；
  `splitInsight` **只认显式标记，不猜**；**无标记 ⇒ 完全按普通 md 渲染**（这是能安全上线的唯一理由）。
- ★★ **L3** `app/insight.py::parse_insight` 唯一入口；**解析失败 = 原文照旧渲染**（`structured=False`）。
  已接雷达、一页纸（★ **缓存命中分支也必须带这两个字段**）；结论 >120 字 ⇒ **丢弃不截断**。
- ★ 重点层级：`h2/h3` 左侧色条、`strong` 提亮、**`> 引用块` = 琥珀结论条**。
- ★★ 用色：`rise/fall`（红涨绿跌）+ "绿=机会/红=风险""红=净流入"已占满红绿 ⇒ **强调不得用红/绿**，只用琥珀/蓝/白灰阶；
  "重点"必须稀缺（单条结论 ≤1~2 处）。
- ★★ **顶栏浮层**：`<Teleport to="body">` + `fixed` + `max-h-[calc(100vh_-_Nrem)]` + `overflow-y-auto overscroll-contain`；
  居中 `left-1/2 -translate-x-1/2`；层次 = `bg-black/60` 遮罩 + `border-white/15` 描边 +
  `shadow-[0_24px_64px_-16px_rgba(0,0,0,0.9)]`（`shadow-2xl` 深色底无效）；滚动容器自带底色 + **显式** `overflow-x-auto`。
- ★★ **前端消费字段必须与后端逐一对照**（静默 bug 已 3 次）⇒ **别靠肉眼**，用正则抓 `.vue` 里读的 `xxx.field` 逐个断言。
- ★ `composables/displayMeta.js` = helper 唯一共享源（`stockHref/xqIndexUrl/pctClass/scoreClass/hhmm/dirColor/levelColor…`）；
  **指数跳转必须 `xqIndexUrl(prefix,code)`**（`000001` 撞平安银行）。
- ★★ **个股展示唯一组件 `StockName.vue`**：名称→`stockHref` 本地详情、代码→`xqUrl` 雪球（含 SH/SZ/BJ 前缀）。
  **不要在外面再包 `<a>`/`<router-link>`**（2026-12-20 实测 `<a>` 嵌套会让代码点击跳本地页而非雪球），
  也不要自己拼 `{{ code }}` 纯文本 —— 直接用 `<StockName :code :name>`。
- ★★ 同一数据两处渲染=必然漂移 ⇒ 共用 computed 或只留一处；`alert_time` 是完整 ISO ⇒ 用 `hhmm()`。
- ★ **接口实时 ≠ 页面实时**：新刷新项必须进 `startPolling()` 120s 组；站内 tab 跳转统一 `?tab=<key>`，默认 tab 显式排除。
- ★ 模板属性里跨行反引号 ⇒ `Unterminated template`（多行文案放 computed）；图表用纯 CSS 条，Workbench 不引 echarts。
- 新看板/tab 自带一行定位（是什么/不是什么/下一步）；榜单=候选池+变化监测，非买点清单。

## 5. 路由 / 验证纪律
- ★★★ **一个函数只能挂一个语义的路由**（2026-11-12 事故藏 4 天）：`/emotion` 与 `/auction-panel` 曾堆在同一函数，
  真正的 `market_emotion()` 一个装饰器都没有 ⇒ 接口一直返回竞价结构。**⚠️ FastAPI 对重复 path 不报错**，
  `compileall`/`import app.main`/pyflakes **全通过** ⇒ 只能靠 `scripts/route_audit.py`（已接 CI）。
  **症状**：接口 200、结构"合法但字段全缺" ⇒ 前端 `—`/空白。**改路由后必跑 `route_audit.py`。**
- FastAPI 按注册顺序：`routers/scoring.py` 的 `@router.get("/{symbol}")` 会吞单段静态路由。路径错会落 SPA 兜底（200 text/html）。
- 验证三条：① import 调用 ≠ HTTP 验证（必须真起后端）；② build 通过 ≠ 功能可用；③ 前端"本地优先"路径单独验。
- ★ 临时脚本：中文引号一律 `「」`；**先 `python -m py_compile` 再跑**；Windows GBK 下 print 别带 emoji。
- ★ **验证脚本自己也会错** ⇒ 先分清"产品错"还是"断言错"；判"还有没有某写法"用 **AST 不用文本匹配**。
- ★★★ **任何会 `import app` 的进程必须先设 `DATABASE_URL=sqlite://...`**（2026-12-20 事故）：
  `app/__init__.py` 在 import 时自动加载 `backend/.env`，本机 `.env` 里是**生产 PostgreSQL** ⇒ 忘带环境变量
  就直连生产库（当天测试夹具的 `DELETE FROM backtest_prices WHERE code=...` 真的删了生产表的上证指数日线，
  已重拉恢复）。`app.database.Database` 对一切非 `postgresql://` 的 URL 都用本地 `backend/data/app.db`。
  防线：`backend/tests/conftest.py`（pytest 兜底 SQLite + 连上 PG 直接抛错）、`tests/generated/lab_testkit.py`
  （夹具自检拒绝 PG、行情行打 `_lab_test` 标记只删带标记的行）。**绝不从一次性脚本里调用 tests/ 的夹具；
  测试里的 DELETE 必须带日期/主键条件。**
- 测试 import `app.database` 前设 `DATABASE_URL=sqlite:///...`。门禁基线（2026-12-20）：**`480 passed ·
  route 348 · check_stock_display ✓ · 卫生门 ✓ · check_frontend_exports ✓ · build ~15s`**。

## 6. 告警与信号纪律
- ★★ **涨/跌停家数唯一口径 `app/limit_stats.py`**（rt_k 逐票 → 内存真值限价 → `_limit_pct`+0.3pt 容差；**只读缓存不抓取**）。
  **禁用** `change_pct<=-9.7/>=9.9` 近似（20cm 板会把跌 10% 算成跌停，曾把 11~13 只放大到 123 只）。
  涨停 `_BREAK_TOL` 0.2%、**跌停严格 `close<=low_limit`（不擅自对称化）**；须 `is_intraday` ∧ `trading>=3500`；新股/退市整理期不计数。
  ⚠️ `strategies/*` 的 `change_pct>=9.5` 是**战法定义**，改须预登记。
- 新信号上线先做预测力检验（①过吵吗 ②响了有用吗）；模板 `scripts/reversal_edge_check.py`；**判据预登记写死脚本头**。
- ★ 预登记脚本必须接进日批（`edge_verify.SCRIPTS` + `task_verify_monthly`，幂等 + 分级推送）；须支持 `--json`。
  第四种 verdict **`SKIPPED`**（本地数据缺失）≠ `INSUFFICIENT`（样本不足）——**不要复用**。
- **策略上线三重检验**：block bootstrap（按信号日分块 B≥10000）+ 复利净值 + 分年分解。`均收益为正` ≠ `赚钱`。
- ★★ **事件类信号进决策链前必须过"次日开盘"这一关**（收盘价入场在 A 股系统性高估）。
- ★★ **覆盖率缺口若与效应强度相关，会把结论系统性拉平** ⇒ 先问"缺的是随机样本还是与效应相关的样本"。
- 推送唯一入口 **`flash.wechat.notify(category,title,content,force=)`**；**去重一律落库**（`schedule_state`），
  **不要只用进程内 dict**（重启 ⇒ 当天重推）。
- ★★ **告警出口（新增前必查，防重复造）**：`coach.stop_loss_hit`/`emotion_fuse`/`gate_reduce`（30s）、
  `trade_plan_trigger_loop`（60s）、`flash.intraday_alerts`（3min）、`coach.regime_alert`（日）、`events.alert`（盘后）、
  `watch_alert`（20:00-23:59）。
  ⚠️ `strategies/exit_alert.py` 从未接入调度且与 `coach.stop_loss_hit` 重复 ⇒ **不要复活**；
  `portfolio_alerts.py` **故意停用**（G4 收敛）；
  判"热点主题"**不能用 `event_targets.list_themes()`**（docstring 写"近 7 天"但 SQL 无时间过滤 = 全历史累计）。
- ★ `flow_consec` KILL 曾写成"差≤0 **或** P≥0.20"过松 ⇒ **KILL 用双条件**或「95%CI 上界<0」；GO 用「差≥阈值 ∧ CI 下界>0」。
- ★ `coach` 加新规则两坑：① 只加进 `_BLOCKING_RULES` 不够（`_arbitrate()` 的 `reasons` 逐条手工收集，缺分支 ⇒ 提前 return）；
  ② SQL 别用 `LIMIT %d`（与 `%s` 参数化不兼容 ⇒ 抛异常被吞 ⇒ 恒 None），用 f-string。
  ⇒ **必须跑 `evaluate_all()` 看真实产出**。
- ★★★ **三套 regime 别混**：`macro_regime_state`（正常/滞胀交易，面板展示）｜ `macro_regime_class`（soft/stag **概率**）｜
  **`app.backtest.market_regime`（normal/defensive，教练 `coach._regime()` 用）**。
  **问"当前是不是防御市"必须看第三套**（实测第三套 defensive 而宏观两套是"正常"/"soft 44%" ⇒ 看错表结论相反）。

## 7. 信号检验状态（**别重复研究**）
| 假设 | 结论 | 关键数字 |
|---|---|---|
| 评分 Top50 买入含义 | **KILL** | T+5 −1.48pt / T+10 −2.68pt / T+20 −4.23pt（三持有期同向） |
| 建仓计划逻辑×评分Top50（12-26 探索，详见当日 daily） | **位置有效·选股无增量；胜率优势依赖出场口径** | 开盘追买 43.2%→真实支撑过滤 53.2%→+无警示形态+缩量 **64.6%**（T+5 收盘，48 笔）；回踩限价成交 57.5% vs 追买 42.5%（入场折价 −1.09%）**但加路径止损后优势消失**（回踩 40~52% vs 追买 55.5%：止损距离不对称+逆向选择，折价被止损距离吃掉）⇒ 回踩改善成本不改善胜率结构；全池同过滤无差别；pick_signals 影子候选未落地 |
| 评分权重可救性 V0/V1/V2 | **全 KILL** | −1.64 / −1.16 / −1.40pp，CI 全不含 0 ⇒ **根因在池构造（2224→Top50）** |
| 评分"资金面"维度 IC | **≈0** | spearman 均值 −0.0012，IC>0 占 47% ⇒ 不携带选股信息 |
| 板块联动筛选 | **PARTIAL** | 行业强度 5 日超额 +4.09pp（CI −0.01~+9.30）；过滤版−原版 +0.58pt ⇒ 维持 **shadow** |
| regime 判市减仓 | **KILL** | vs 永远满仓 −0.30pt/20 日（趋势跟随滞后） |
| 主力节奏 H1 | **PARTIAL** | T+10 +1.14pt 但子样本 −0.28、T+5/T+20 P≥.25 ⇒ 无稳健超额 |
| 消息分 news_score | **FAIL** | rank IC T+2 −0.003 / T+5 +0.004（判据 ≥0.10） |
| 龙虎榜净买强度 | 多头**禁用** | close0 +4.29pct 但**次日开盘 +1.44pct、CI 跨 0** ⇒ 只能当回避标签 |
| 龙虎榜**游资**净买 | **KILL** | 去超额 −3.01/−3.27pp（673 观测/186 事件日）、CI 全负、三档不单调 ⇒ **不得据此做多** |
| **快讯→题材/行业（3 构造）** | **三次 PARTIAL，收敛到零** | v1 题材名 +0.072pp(.41) ｜ v2 政策+美国 +0.057pp(.46) ｜ **v3 行业特征词 +0.011pp(.385, 上界 +0.087, 2,569 观测/87 行业)**。样本最大的 v3 最弱 ⇒ 排除"匹配太窄" |
| 快讯**马后炮**归因 | 全体为负 | 1,764 配对均超额 **−0.144pp**、胜率 46.7%；赢家 TOP10 有 6 个爆发前 0 条相关快讯 |
| **行业净流入强度** | **PARTIAL（零）** | Q5−Q1 **+0.048pp**、P=.368、分档 U 形 ⇒ 当日资金流不预示次日超额 |
| **题材/行业阶段** | 题材**不可测**/行业 **KILL** | 题材层：`n_days=1` 每天只记前 100 名 ⇒ 掉榜即消失（生存偏差）。行业层：A−B **−0.476pp**；**主升档 −0.697pp 四档最差**（差仅 −0.48pp 且不显著，**不能反向用**） |
| **板块内涨停扎堆→次日连板** | **KILL（连板率↑但赚不到）** | 3,588 观测/245 日（251 日窗口，`high_limit` 精确判涨停）：连板率 20.99% vs 18.90%（**+2.09pct, P=.012**，确实更高）；但**次日开盘买/当日收盘卖**超额差 **−0.227pp**（P=.91）、T+3 **−0.975pp**（CI 全负）⇒ **溢价在次日开盘定价完**，典型的「信号显著 ≠ 可交易」。★ 强度分档（相对强度 行业涨停率÷市场）给出**更硬的机制证据**：连板率 18.39%→22.78% 单调升，开盘溢价同步 +0.45pp（≈4.4pct×10% 的期望增益，**分毫不差被定价**），而开盘后收益 −0.14%→**−1.20%** 单调恶化，`≥10x` 档合计 0.989% 是六档最差 ⇒ **换成更细的题材分类只会落到更差的一档，不必建映射**。★ 49 行业粒度下草案「同行业≥3只涨停」覆盖 74.7% ⇒ 冻结前改相对口径 |
| **热点结构（扩散/抱团）择时** | **PARTIAL（赚"热"不赚"结构"）** | 5,294 日 / 候选日 2,834 / 扩散 132 簇 / 抱团 157 簇：两组 T+20 超额**都正**（+0.98 / +0.81pp），**组间差仅 +0.167pp**（CI[−2.80,+3.11]，P=.46），三分期与控热度分层均 1/3 同向 ⇒ 结构在热度之上**无增量**，反而**加固了 E2** |
| 缩量启动形态 | **预登记中**（C5） | 只对 `date≥2026-10-15` 前瞻样本生效。**2026-12-14 追加红开分解（§8 v1.1，描述性）**：T+10 红开 n=7/5日 胜率 71.4% 组间差 +8.15pp(P=.015) 看着漂亮，但 **T+20 红开掉到 20% / 净均 −8.67%、组间差 CI 全跨 0** ⇒ 只是"弹得快"、无持续超额；样本闸远不够（17日/33观测 vs 20日/120）。⚠️ 红开与成交同用开盘价 = 同一时点信息、**不可执行**。⇒ 不立项、不进决策链；C5 状态不变 |

| 现有 6 战法 | **不可交易** | 24 格矩阵 19 负 5 正，正者 bootstrap 全不显著 |
| E2 涨停潮 | **已进决策链（仅「宽基择时」）** | 中证1000 ETF 扣 0.3% 成本 **+2.46pp**(P=.0012, n=143)；见 `PLAN_E2_DECISION_CHAIN` |
| 春节效应 | **已进决策链** | 节后 T+1 收盘买持 3 日：中证500 +1.75%、中证1000 +2.56% |
| 行业动量/小盘轮动/北向 | 无预测力或不可执行 | 见 daily 2026-09 段 |

- ★★★ **总结论（2026-12-13 定稿）**：**题材/行业短期涨幅既不被快讯预示，也不被当日资金流预示，也不能由阶段/热度推断**；
  且**「板块内涨停扎堆」抬高的只是次日连板率（+2.09pct），不是你能拿到的收益**（次日开盘买 r1 超额 −0.227pp）。
  ⇒ **不得再以"阶段/轮动/热度/消息面/打板/连板/板块效应/跟随"名义立信号**。
  唯一保留用途：消息面**生成假设**（现只剩"政策密集期"，须另立预登记 + 前瞻）。
  ★ 反复出现的同一模式（已第五次）：**收盘/竞价口径看着有效 → 次日开盘那一下塌陷**。任何事件类信号先过这一关。
- ★★★ **"想跟热点"该怎么落地（用户反复提这个诉求，这里给一次定论）**：把"跟热点"拆成三层，
  项目对三层的结论**完全不同**，混为一谈就会重做已证伪的东西：
  | 层 | 做法 | 项目结论 |
  |---|---|---|
  | 个股层 | 追正在涨停/正在涨的那只 | **全负**：板块效应→连板 KILL、评分 Top50 KILL、快讯/资金/阶段全 KILL。机制是**次日开盘把溢价定价完** |
  | 板块/题材层 | 追哪个板块最热（行业/题材/概念、在榜、连板） | **全负**：三类分组（49 行业 / 104 行业 / zzshare 271 题材）都试过 |
  | **市场/风格层** | **热点全面开花时买小盘指数** | ★ **E2 是唯一 PASS 的事件信号**：`up_ratio≥0.90 ∧ 涨停占比≥2.0%` ⇒ T+1 开盘买、持 20 日，全市场等权 +5.62% vs 基准 +3.15%（差 **+2.47pp**，331 天/60 簇，P=0.000，胜率 70.4%）；**指数层可执行**：中证1000 +2.76pp（P=.0012），沪深300 不可执行 |

  ★ **可行的正是"降维"**：同一件事在个股层被开盘溢价吃掉，在**指数层**却拿得到 —— 因为指数没有"个股次日跳空"这一层套利。
  ⇒ 跟热点的正解 = **用它做"现在该不该加仓 / 该配小盘还是权重"的择时**，不是"买哪只"。
  ★★ 市场层内部再细分一层：**「热度」有增量（E2 PASS）、「结构」没有**（2026-12-13 PARTIAL，
  `PLAN_HOTSPOT_BREADTH_TIMING`）：5,294 日 / 扩散 132 簇 / 抱团 157 簇，
  两组 T+20 超额**都为正**（+0.98pp / +0.81pp），**组间差仅 +0.167pp**（CI[−2.80,+3.11]，P=.46），
  三分期与控热度分层均只 1/3 同向（高热度层"扩散"反而 −2.52pp）。
  ⇒ **只能问"今天够不够热"，不能问"是散着涨还是挤着涨"。** 这条结果**反向加固了 E2**（热度效应是真的）。
  ★ 至此热点方向**三层（个股/板块/结构）全部测完**，都别再重开。
  ⚠️ **E2 已于 2026-12-13 进决策链，但入口只有「宽基择时」**（`PLAN_E2_DECISION_CHAIN` v1.0）：
  事件日次日开盘买 **512100 中证1000ETF**、持 20 日、**不设止损**（−7% 止损实测 −0.22pp 负贡献）。
  落地 `trader_brief.do.wide_base`（**`how_much` 一个字没动**）+ 影子台账 `pick_signals:e2_wide_base`（T+20 自动结算）。
  ★★ **个股一律不解禁**：把宽基证据稀释成"防御态个股加半仓"后 31 簇 × 0.5 权重 ⇒ t≈1.1、功效 20%
  （`PLAN_REGIME_E2_RELEASE` 同日否决）。影子跟踪走**指数** `sh000852`——本地**没有 ETF 价格**
  （`backtest_prices` 无 sh512100、zzshare 日线纯个股），ETF 跟踪误差未扣已在展示层披露。
  ★ 涨停口径：`limit_stats.counts_best`（rt_k 精确优先 → 真值限价 → 板幅容差），**不是** `change_pct>=9.9` 近似
  （后者 2026-10-10 已废弃；记忆里若有"9.9 近似"的表述都过期了）。
  ★ E2 的**出口**：企微 = `scheduler.event_alert_loop`（每日 16:00-23:59 窗口、`force=True` 穿透业务开关、
  簇内只推一次 `CLUSTER_GAP_DAYS=28` 自然日≈20 交易日、去重落 `event_alert_log`）+ 日报 `/report` 的「1.5 事件信号」小节。
  **教练不涉及 E2**（`coach/` 里零引用；E2 只挂 `regime.detail.event` 供展示，不改仓位/闸门）。
  ★★ **实测：簇首日没送达、簇仍靠后续触发日覆盖**（2026-12-13 查证）：`market_events` 里
  2026-11-27（up_ratio .9665、涨停 458、E2+E4 均=1）与 2026-12-08（.944、109）都触发，
  但 `event_alert_log` **只有 12-08 16:02 一条**。
  ⚠️ **但这两次按簇定义属同一簇**（11 自然日 ≈ 7 交易日 < `CLUSTER_GAP=20`）⇒ 按"簇内只推一次"，
  **簇被 12-08 覆盖了，不算丢信号**。真正的风险场景是**簇内只有那一天触发**且当晚缓存不可用 ⇒ 彻底丢。
  ⇒ **别假设这个出口 100% 可靠**；触发≠送达。同时证明**服务器 scheduler 循环确实在跑**（12-08 推了）。
  ★★ **已补兜底（2026-12-13）**：`app/events/alert.py::run_alert_backfill()` + 日批任务
  `event_alert_backfill`（紧跟 `regime_alert`，回看 **5 自然日**）。读**已落库**的 `market_events.e2_policy_surge`
  （不依赖实时缓存），**只补送达、不重算 E2**；沿用同一套簇去重（距上次推送 <28 自然日跳过）+ 文案标注"补推"。
  8 个单测锁住：应补推 / 同簇不推 / 跨簇补推 / 无 E2 不动 / dry-run 不推 / 无 webhook 如实报 / 字段同形 / 缺计数不除零。
  ★ 口径警告（已用权威源核过）：11-27 生产报「涨停 458」vs **zzshare `ban_info` 权威 420**（高估 9%）；
  12-08 报 109 vs 权威 108。⇒ 近似口径约 **+9%**，不是数量级放大，**E2 判定成立**。
  `zz_daily_snapshots.payload.uplimit_hot.ban_info` 是**权威涨停家数**（按连板高度分档），
  `review_uplimit_reason[].stocks[]` 去重 = 全量涨停名单（实测与 ban_info 完全一致）——核涨停家数用它，别用近似。
- ★★ **「E2 当天买」值不值得？（2026-12-13 实测，答案：不值得，且做不到）**
  ```
  本地精确口径 5,294 日 / E2 277 天 / 56 簇 ｜ 标的=自建全市场等权 T+20
  全样本基准:  A(收盘买) 2.98%   B(开盘买) 3.03%
  E2 事件:   A 6.29%（超额 +3.31pp）   B 5.97%（超额 +2.94pp）
  A − B = +0.315pp   95%CI [−0.004, +0.453]  ⇒ **跨 0，不显著**
  次日跳空: 事件日 +0.292% vs 全样本 −0.083%（差 +0.374pp）⇒ **A−B 百分之百是跳空**
  事件日次日跳空为正 64.3%（1/3 是低开）
  ```
  ⇒ E2 年均约 3 簇 ⇒ 增量 ≈ **0.3pp×3 ≈ 0.95pp/年**，为它承担"判错"风险不划算。
  ★★★ **真正的原因不是"口径不一致"，是 `market_events` 日期键错位（已修）**：
  `record_event_snapshot(date=cache["date"])` **无条件**用调用方给的日期做键，从不校验
  `_cache["data_date"]`。盘前 / 重启后（行情缓存还是上一交易日收盘）被调用 ⇒ **上一交易日的数据写到今天键下**。
  实测 36 行 **7 行错位**（与 zzshare 权威 `ban_info` 比对）：10-26 记 82 涨停 = 10-23 的 82（精确）、
  11-04 记 48 = 11-03 的 50、11-18 记 40 = 11-17 的 40 …… 而当日权威是 56 / 119 / 43。
  ⇒ **`workbench_scan` 的盘中宽度一直是对的**，别去改它；错的是落库的收盘快照。
  **修法**：① `market_events` 加 `data_date` 列；② `record_event_snapshot` **以 `_cache["data_date"]` 为准**
  （不符则改键并告警，拿不到就不写）；③ `run_alert_backfill` 只接受 `data_date == date` 的行（老行 NULL ⇒ 跳过）。
  5 个新单测锁住。★ 这是「写入时刻 ≠ 数据所属时刻」的**第 5 次**复发。
  ★★ **撤回一个错误结论**：我一度以为"盘中 14:45 判定不可信"。剔除 7 个错位日 + 4 个缓存冻结日后，
  **24 个干净样本：14:45 vs 收盘 中位偏差 1.49pct、最大 4.15pct、E2 阈值(.90) 上假阳性/假阴性均 0**
  ⇒ **盘中判定在数据上是可行的**；不可行的是"缓存冻结时仍拿它当实时"。
  ★★ **第二因（也已修）：行情缓存「日内停更」零告警**。11-27 **全天 8 档 `data_as_of` 都卡在 `09:37`**
  （`up=2854/down=1858` 恒定，只有走 rt_k 的 `limit_up` 在变：33→435）；11-13/11-26/11-30 滞后 96~310 分钟。
  **根因不是没巡检，而是巡检粒度错**：`scheduler.stock_cache_refresh_loop` 的陈旧巡检只比 **`data_date` 的"日"**
  （vs 期望交易日）⇒ 11-27 的 `data_date` 一直是 `11-27`，**同日冻结永远通过**。
  ⇒ 新增 `routers/market.py::quote_freshness()`：**盘中比分钟年龄（>15min ⇒ stale），盘后比"是否已更新到当日收盘"**
  （两者不可互换：收盘后年龄必然增长，用它判停更会天天误报）；`detect_events()` 输出
  `data_age_min`/`quotes_stale`/`quotes_freshness_note`；`workbench_scan._judge()` 把停更档与"收盘快照"
  一样**不计分**；scheduler 日内停更**按小时去重**推企微（`force=True`）。9 个单测覆盖
  （盘中新鲜/冻结/阈值边界、盘后三种、非交易日、空缓存、`_judge` 归零）。
  ★ 通用教训：**"只比日期"的陈旧巡检挡不住"同日停更"**；巡检口径必须与故障形态同粒度。
  ⚠️ 纪律：E2 的 +2.47pp 是 **T+1 开盘口径**标定的；改 T 日收盘买 = 新执行假设，**须重新预登记**。
- ★★ **"进决策链"要先问"进哪个口径"**（2026-12-13 E2 实证）：同一批事件、同样的历史，
  **宽基全仓择时 60 簇 ⇒ t≈2.4 能测**；换成"防御态个股加半仓"（31 簇 × 0.5 权重）⇒ **t≈1.1 测不出**。
  ⇒ 证据强度是**绑定在口径上**的；"把 A 口径的结论挪去背书 B 用法"= 换口径，不是延伸。
  落地时必须**保持原口径的最小改动**（E2 就只解禁宽基、个股照旧全禁）。
- ★ 影子/台账类加**长窗口**时，必查"待处理"判据是否只认第一次
  （`pick_signals` 只捞 `entry_price IS NULL` ⇒ T+20 永远填不上，2026-12-13 修）。
- ★ 方法论：**状态/区间类信号必须用"进入点"检验**（重叠偏差能翻转符号）；**事件优于状态**；**因子显著 ≠ 可交易**；
  分层先分年 + 组分位用中位数 + 必须超额口径剔 β；**归因必须带对照**（只报"赢家前有这条"而不报"全体命中平均超额"
  = 把随机波动包装成发现）。
- ★ **预登记前只看数据可用性、绝不看结果**。⚠️ 已犯一次：`--gate-only` 首版误打印档位均值 ⇒ 现强制**只输出样本量**。
- ★★★ **冻结判据之前先做「功效分析」——这是比样本闸更前置的一关**（2026-12-13 实证，省掉一整项无用检验）：
  只需三个**现成**量：**期望效应 × 噪声尺度 ÷ 可用簇数**。
  ```
  PLAN_REGIME_E2_RELEASE（regime 防御态内用 E2 解除）：
    期望 1.37pp×0.5 = 0.69pt/簇 ｜ 噪声 6.7%×0.5 = 3.35pt ｜ 20 年只有 31 簇
    ⇒ SE = 0.60pt、t ≈ 1.1、功效 ≈ 20% ⇒ 跑出来必然 PARTIAL
    且 0.69pt **本身就低于 GO 门槛** ⇒ 无论真实效应对错都判不出 GO
    要 t=2 需 94 簇 ⇒ 还要 ~40 年 ⇒ **数学上不可能有结论**
  ```
  ⇒ **期望值低于门槛、或所需簇数远超可得簇数 ⇒ 直接不立项**，别写脚本。
  ★ 反例警示：稀有事件（E2 21 年 60 簇）× regime 交叉 ⇒ 样本必然被除到不可用；
  "换个更快的代理"救不了，因为天花板来自**事件频率**，不是代理质量。
- ★ **形态纪律**：同一段历史看三次以上 ⇒ 无检验力 ⇒ 判据只对前瞻样本生效，闸门 ≥20 独立信号日 ∧ ≥120 观测，
  **不得放宽参数再试**；GO 且用户拍板才改 `SIGNAL_STATUS`。
- ★ **多重比较**：同一批数据第 N 次换构造 ⇒ GO 用 **Bonferroni P ≤ 0.05/N**，且 GO 也只能算"须前瞻复现的线索"。
- ★★★ **"分类太粗所以测不出来"这个辩解，必须用「开盘溢价 vs 开盘后收益」分解来证伪**（2026-12-13 实证）：
  把次日收益拆成 `溢价 = E日开盘/信号日收盘 −1` 与 `开盘后 = E日收盘/E日开盘 −1`，**按效应强度分档**看。
  · 连板案例：连板率 18.39%→22.78% 单调升（效应真实、被粗分类稀释），但**溢价同步 +0.45pp ≈ 4.4pct×10% 的期望增益，分毫不差被定价掉**，
  开盘后 −0.14%→−1.20% 单调恶化，最强档合计收益最差 ⇒ **更细的分类 = 更高的强度 = 更差的净值** ⇒ 不值得建映射。
  · 判别口诀：**溢价随强度上升 ⇒ 别细化了（市场已定价）；溢价不随强度变 ⇒ 强度可能真是瓶颈。**
  这条比 "P 值不显著" 有用得多：它回答"该不该继续投入去把信号做纯"，而 P 值只回答"这次测到没有"。
- ★ **分组粒度是设计变量，必须在冻结前量暴露度**：阈值型定义（"同板块 ≥K 只"）在粗分类下会被规模大的桶吞掉
  （49 类里 ≥3 只涨停覆盖 74.7% 的样本）⇒ 先用"覆盖率/组合数"诊断，再决定要不要改成相对口径。
- ★ 判据边界：v3 的 KILL 写成"差 ≤0 **且** 上界 ≤+0.3pp"，结果差 +0.011（等效零）却落 PARTIAL
  ⇒ **将来立新判据 KILL 只写"上界 ≤ +0.3pp"**。
- ★★★ **金十 tidy-news 能按日期回补，实测回溯到 2026-01（≥11 个月）**：
  `tidy-news/details?category_id=xxx&date=YYYY-MM-DD` ⇒ `jin10_tidy.compute(days=N, day=D)` 支持补历史；返回 `None` 全是**非交易日**。
  ⚠️ **别再把"快讯只有 2 个月"当硬约束**（那只是本项目入库起点）。★ **判断"能不能补"要先读抓取函数的参数，不是看表里最早那行**。
  工具 `scripts/backfill_jin10_tidy.py`（逐日节流 + 每栏一次多行 INSERT 防 pooler 断连）。
- ★★ **游资标识已停机（4.5 个月无人察觉）**：`seats_json.youzi` 自 2026-07-29 恒 false（上游 `youzi_icon` 返 null，
  代码 `bool(t.get(...))` 对 null 恒 False，**不报错不告警**）⇒ 游资信号**只能回溯不能前瞻**。
  ★ 通用教训：**`bool(x.get(k))` 前先确认该字段现在真的还有值**。
- 年度维护：`PLAN_*.md` 冻结判据、每月 `edge_verify` 自动复检；`SIGNAL_STATUS` 如实披露到前端。

## 8. 已建成能力（提需求前先查）
- **观察器**（零决策链）：`style_spread`（沪深300−创业板，±3pp；⚠️ `sh000016` 在库 n=0，权重端只能用 `sh000300`）、
  `crowding_watch`、`key_level_watch`、`ai_basket_watch`、`workbench_scan`（盘中 8 档 + `worth_rate`）、
  `policy_bottom_watch`（C7 五条，达成 4/5 推一次，**试错仓不做**）、`hotspot_tracking` + `hotspot_industry`、
  `lidaxiao_comments`（**只存聚合不存原文/UID**）、
  `jin10_stock_map`（2026-12-20：金十 AI 主线归纳 → 个股映射；见下条）。
- **金十消息面**：原文 `jin10_tidy_news`（6 栏）；AI 主线归纳存 `jin10_tidy_meta` 的
  `key='summary:<date>'`（**此前只有点按钮才生成**，日批只 compute 原文）。
  **2026-12-20 起** 交易日 **09:10** `flash/scheduler.py::jin10_stock_map_loop` 处理
  （窗口 09:10-11:30，`is_trading_day` + `schedule_state` 幂等；**已从日批移除**）：
  compute → summarize → build → 补 1 个缺失日；`jin10_stock_map` 表（date PK，themes_json：
  主线→细分方向→个股 code/name/industry/note）。LLM 输出逐只对照 `stock_industry`
  （5932 只）校验——名称命中优先修代码、名实不符/不存在直接丢弃计数；JSON 非法重试 1 次。
  **2026-12-20 已并入方案 B**：`hotspot_industry.INDUSTRY_KW` + 人工别名/主题表生成本地候选池
  （代码/名称/申万细分码）喂进 prompt；**本地名录反查新闻点名公司**（简称出现在解读原文即命中，
  标「必须纳入」）；地域主题（海南）本地按名称收口 + prompt 硬约束（软约束不够稳，实测会选上港集团）。
  仍是 1 次 LLM。
  API：`GET /system/jin10-stock-map`、`POST /refresh`、`GET /stats?days=`、`GET /detail?date=`。
  前端：工作台观察器「金十消息面」块 + **个股盯盘第三 Tab「消息映射」（上限 12 只）** +
  独立页 `/jin10-map`（App.vue「市场 → 消息映射」；历史查询 + 走势统计）。
  统计口径：基准 = **映射日开盘价**（09:10 可知），T+0/1/3/5/10 收盘收益，描述性、未扣成本、无显著性检验。
  **候选池（2026-12-20）**：`watch_news` 表（独立通道，T+3 到期，`NEWS_MAX=15`），
  `watch_radar.sync_news` 在 scheduler `_jin10_map_try` 映射成功后自动写池（幂等、保留 removed）；
  `news_targets` 带标记 `reason="消息映射"` + `tags=["消息映射",direction,theme]`；
  status 返回 `news`，scan_once 并入扫描（tag="news"，推送「候选·消息映射·主线」），
  /market/watch-radar/news GET/sync/DELETE；个股盯盘「消息映射」Tab 用 status.news 候选池卡片
  （徽标/方向/主线/到期/移除/移入手动/同步）。当前生产已回填 8 个映射日。
  ⚠️ 业务相关性是 AI 判断（弱模型会错，如 12-18 把泰格医药列进核医疗）⇒ disclaimer 必须展示。
- **`candidate_lab.py`**（2026-12-20 P0）= 候选策略对比实验室（纯研究，不进决策链）：
  统一候选集 = `strategy_results` 当日并集（jsonb 拆取，**别 SELECT results_json**——含 klines 会拉爆连接）；
  统一口径 = T+1 开盘 / 持有 5 日收盘 / 成本 0.3% / 每日等权组合；8 策略（全买、随机5、
  置信度Top5、评分Top5、主力净流入Top5、行业分散Top5、高开>3%放弃、T+2开盘）；
  CLI `scripts/candidate_strategy_compare.py --days 60 --json`；默认区间受 `stock_facts_wide`
  起点（10-23）约束。⚠️ 累计收益与单笔均值加权口径不同；37 日样本只作方向线索。
- **`candidate_lab_shadow.py`**（2026-12-20 P1）= 影子台账（只观察，写 `candidate_lab_shadow`）：
  日批任务 `candidate_lab_shadow`：record 当日 8 策略选股 → **backfill 自愈补录** → update 回填 T+1/T+2 开盘/
  5 日收盘收益 → report。**冻结判据**：前瞻起点 `FORWARD_START=2026-12-21`；样本≥20 信号日且≥60 笔
  （"信号日"只数至少有 1 笔已成交的日子）；GO 需均收益>0、胜率≥50%、盈亏比≥1.2、跑赢 all_equal 与 random5、
  回撤≤15%、前后两段均>0；KILL=均收益≤0 或 PF<1；否则 DOWNGRADE；不足=INSUFFICIENT。
  **采集纪律（同日加固）**：首次记录为准（重跑不增不删，`drift` 披露）；`stock_facts_wide` 当日缺行 ⇒
  score/flow/div 不记退化选股；日历为空一行不动；无价宽限 2 交易日；报告 `is_forward=1 AND date>=起点`。
  `health()`：断档/连续缺记录（≥2 明确 warning）/部分策略缺/久未回填/上游无扫描/补录披露/最近日批。
  CLI `scripts/candidate_lab_shadow.py --action run|record|backfill|update|report|health`。
- **`candidate_lab_paper.py`**（2026-12-20 P2）= 候选策略纸面组合（只观察，不动生产 `paper_*`）：
  日批任务 `candidate_lab_paper`：只交易 P1 裁决 **GO** 的策略，信号只读影子台账前瞻行；每策略独立 100 万账户
  （`candidate_lab_paper_account`）、持仓表 `candidate_lab_paper_positions`；T+1/T+2 开盘入场、5日收盘退出、
  成本 `_TOTAL_COST`；G1 同行业≤2 / G2 回撤≥5%冻结（人工 unfreeze）/ G3 连亏3笔**下一交易日**停开
  / G4 日亏≥2%次日停开。**运行纪律（同日加固）**：P1 裁决不可用 ⇒ 不推进（绝不把 GO 当非 GO）；
  错过的交易日按序补跑（只补已挂单入场+到期退出，不补新挂单）；`cooldown_until` 存触发日。
  当前 GO=0 ⇒ 未启动；CLI `scripts/candidate_lab_paper.py --action run|report|unfreeze --strategy`。
- **候选策略实验台（只读页）**：`GET /api/candidate-lab/shadow|paper`（`routers/candidate_lab.py`，挂鉴权、只读）；
  前端 `/candidate-lab`（`CandidateLabView.vue`）：⓪ 前瞻采集健康（告警/断档/最近日批）+ ① 为什么没有结论
  （冻结判据 + 各策略距门槛进度）+ P1 影子台账表 + P2 纸面账户表（跳过原因/状态徽标/持仓）。
  ★ 前后端字段由 `test_candidate_lab_view_fields.py` 用正则逐一对齐（新增字段两边一起改，否则测试失败）。
- **`jin10_map_lab.py`**（2026-12-20）= 消息映射股策略筛选/回测研究（只读；CLI `scripts/jin10_map_lab.py`）：
  映射日 D 09:10 盘前 → D 开盘入场；过滤 ST/停牌/一字涨停；主口径 T+1（D 收），敏感性 T+3/T+5；
  100 万等权、成本 0.30%。判定：历史初筛 已平≥30/胜率≥55%/PF≥1.1/均>0/周期≥30日；
  映射回测 样本≥30 且≥6 日；PASS 胜率≥55%&PF≥1.1&跑赢全买≥5pp；NEAR 胜率≥50%&PF≥1.2&跑赢两基准。
  当前样本仅 8 映射日/141 股票日（T+1 完整 8 日、T+3 6 日、T+5 4 日）。
  ⚠️ 东财/腾讯会被限流（RemoteDisconnected / 501），`load_klines` 降级新浪日线（与 DB 价一致）；
  随机基准用 20 组固定种子均值（单 seed 会抽到运气组合）。
- **`jin10_map_shadow.py`**（2026-12-20）= 消息映射「主力净流入Top5」**独立前瞻影子**（只观察，不进决策链）：
  预登记 `docs/plans/PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md`；纯函数 import `jin10_map_lab`（口径不改）。
  D-1 `flow5_amt_yi` 前 5 → D 开→D 收（唯一口径）→ 0.30%；基准 all_equal / random5（冻结名单重放）；
  裁决 `mapped_verdict`。中期查看 ≥30 笔且≥6 映射日**只许 KILL**；主判据点 ≥60/≥12；NEAR 只延长一次到 ≥120/≥24；
  **终判写入 `sync_meta:jin10_map_shadow_final` 即冻结采样**。只写 `jin10_map_shadow`/`_day` 两表；
  每策略首次记录为准；D-1 facts 缺日 ⇒ flow 先不记、补上后补录（= 回测 `no_facts_day`）；外部行情不回写。
  CLI `scripts/jin10_map_shadow.py`（**默认只读 report**；`--json` = 月度复核契约；写库要 `--action run`）；
  日批任务 `jin10_map_shadow`；已注册 `edge_verify.SCRIPTS`。样本内等价性已过（12-07~12-18 逐字段复现回测）。
  ⚠️ `candidate_lab.load_facts` 的字段名（flow5_amt_yi/score_total）≠ `jin10_map_lab.select_codes` 读的（flow/score）。
- **`pick_signals.py`** = 选股台账（PK `(date,code,source)`；source `rotation_high_conf`/`build_plan`/`manual`；
  影子 entry=次日开盘 + t1/t3/t5；`adopted` 重跑不被冲掉；`compare()` 样本<5 标 `thin`）。
  ⚠️ 两条链是"同一台账横向对比"，**不是"候选池喂给建仓计划"**。
- **教练** `coach/`：外部领先预警（纳指隔夜 + 美元 5 日）**仅 defensive 有增量**（纳指隔夜 IC 可交易口径塌陷 0.1609→0.0115）；
  `gate_add_weak_direction` 分化度 <+3pp 否决 `gate_add`（只否决不反向），评价列 `outcome_spread_pp`。
- **一页纸诊断** `GET /score/diag/{symbol}`（两段路径，事实先渲染 + `source`/`as_of`，AI 按需点，12h 缓存）；
  **事实问答** `POST /score/ask`（只读、不落库、输入清洗 + 机械拦截、3s 限速）。
- **个股异动** 唯一口径 `routers/stock.py::_detect_anomaly()`（8 条；放量=量比≥3 ∧ |涨跌|≥2）；轻量闸门毫秒级、
  LLM 深读 30min 复用；入口 `AnomalyEntry.vue`（`stockHref(code)+'?anomaly=1'`）。
- **快讯**：`flash_brief`（解读卡，一次批量 LLM，`POST /refresh` 才烧 token）、`flash_history`（五路打分 + 时间衰减，Top6 以 `[n]` 进 prompt）。
- 其余：`intraday_alerts`、`contradictions/`、`events/signal`、`portfolio_radar`、`edge_verify`、
  运维五件套 `/api/system/{status,runtime-files,memory,db-usage}`、`pattern_launch`（★ 扫描日**不能用 MAX(date)**，
  取"近 5 日覆盖 ≥800 只"的最新一日）、`sector_momentum`、`stock_moves`、涨停梯队 + 炸板率/大面率。
- **评分榜双模式**：前端本地引擎（K 线包进 IndexedDB + 实时行情）；工作台 `loadTop` 本地优先（5 分钟复用）。
- **板块五层**：① `mainline`/`industry_mainline`=Top50 行业扎堆（≠板块涨跌幅）② `sector_daily`（东财常缺行、**盘后别用**）
  + `plate_daily_zz` ③ `industry_amount_share` ④ `sector_momentum` ⑤ `stock_moves`；④⑤ 只进日报/复盘。
  ⚠️ zzshare 104 粗分与新浪 49 类**仅 4 同名** ⇒ 板块层不可关联个股。
- **C7 日批顺序** `etf_share_watch` → `policy_announcement_watch` → `policy_bottom_watch` → `daily_report`。
  ⚠️ `market_amount_daily` **不存在**（用 `intraday_path` 沪+深末点）；`macro_daily.date` 混 `2026/9/7` 格式
  （**必须解析 datetime 排序**；曾致外部领先预警静默关闭两周）；`market_emotion_daily.up/down` 是**前一日**宽度、
  `close_*` 会冻结 ⇒ 用 `close_*` + 双校验，不合法标 `insufficient`（**缺失≠不满足**）。
- **数据源**：ETF 份额主源上交所 `query.sse.com.cn`（`pageSize=5000`、`TOT_VOL`=万份）；深交所固定 10 条/页 ⇒ 159915 不纳入。
  巨潮 `searchkey` 是**分词全文匹配**（"汇金"命中"承兑汇票"）⇒ 不能当精确判据。

## 9. 股票池 / 榜单口径
- 快照 / `/batch/top` / 精算榜 = **全市场口径（含 688 + 创业板）**，只剔 ST + 市值≥50 亿 + 价≥3 元
  （`_pool_quality_filter`，三路共用）。**不许用过滤抹平差异**。前端本地榜只剔 ST/亏损。
- ★★ **腾讯 K 线 WAF**：滑动窗口配额。铁律：**退避按"两次 501 的间隔"加码**（"冷却期内再 501 才 ×2"在全局门下永不成立）
  + **501 不能记成个股失败** + 撞墙同时降速（×0.6，下限 0.25 QPS）。
- ★ 观察池不得混入 ETF/指数：`_is_stock_code`（6 位纯数字 + 0/3/6）在 live 重算 + 快照读取**双处过滤**。
- ★ `live_ranking._build_pool` 注释自称"复刻 score_top"——**"复刻"就是漂移源**；`_pool_quality_filter` 只管批量池，
  `score_single` 不经过它。
- **战法池**：`backtest_prices` = 战法选股 ∪ 近 30 天上榜 + ETF（≈810~995 只，全主板）⇒ **有选择偏差且自我固化**，**不是全市场**。

## 10. 模拟盘 / 决策链
- ★★ 平仓价与退出日**必须成对赋值**（`exit_price_date`）；`paper_stats` 排除 `exit_price_date IS NULL`。
  曾 9/46（20%）成交价落在 [low,high] 外。⇒ **跑绩效前先看 `scripts/paper_vs_backtest_check.py`**。
- F1（41 笔）：胜率 43.9% vs 41.5%、均 −0.311% vs −0.263% ⇒ 撮合假设基本吻合。
- ★ 防御市 `is_strategy_admitted()` 全 False ⇒ 入场层全禁。**决定：不开影子仓**。
- ★ `MAINFORCE_MODE` 定案 **off**（出货乘数无消费方、只作标签）。★ 矛盾验证 91 条里 75 条属**非方向性**（设计上不验证）。
- ★ **"样本不够"要先区分「没在产生」「在产生但没被记录」「在设计上就不产生」**，三者修法完全不同。

## 11. 项目约定 / 用户偏好
- ★★ **不自行 `git push`**；改完先汇报改动 + 验证结果，等指令再推；未明确要求不自动 commit。
- 日报不推企微、只前端 `/report`；主使用习惯 = 每天挂 Top50 看实时行情（主链路 = 后端评分）。
- 本机 Windows GBK；起后端先 `PYTHONIOENCODING=utf-8`；HTTP 验证最稳 = 单进程 uvicorn 子线程 + urllib。
- gh-pages 三写入者必须同一 `concurrency.group` + `cancel-in-progress:false` + `keep_files:true`。
- `report_store` **不能被"顺手写"**（`_weekly_due()` 自愈判据 = 最新一份报告的日期）；周度闸门用 `_batch_trading_day()` +
  `_week_last_trading_day(d)`，别自己写 `weekday()==4`。
- 文档：`README.md`（门面 + 红线 + LLM 外发清单）；`开发文档.md`（动手手册）；`Agent知识库_完整操作手册_v3.1.md`
  （第九章 = 数据包与迁移，**删包文件前先查消费者矩阵**）。`CONTEXT.md` 停在 2026-09-06，**别再当现状读**。
- ★★ **Git 推送（DOM 污染时代）**：`github.com` 解析到 Azure 段 IP（`20.205.243.166`）**完全不通**，
  `Test-NetConnection :22/:443` 返回 True 是假阳性。必须绕过 DNS 直连 + **轮换 IP**：

  ```powershell
  cd 'd:\stock-scoring\stock-scoring-v2'
  foreach ($ip in @('140.82.112.3','20.27.177.113','140.82.113.3','140.82.114.3')) {
    $env:GIT_SSH_COMMAND = "ssh -o HostName=$ip -o HostKeyAlias=github.com -o StrictHostKeyChecking=no -o ConnectTimeout=12"
    git push origin main 2>&1 | Out-Null
    if ((git rev-list --count origin/main..HEAD) -eq 0) { Write-Output "成功IP=$ip"; break }
  }
  ```

  ~~服务器侧走 `https://ghfast.top/...` 镜像~~ ⚠️ **2026-12-20 实测 ghfast.top 已无 DNS 解析** ⇒ 服务器 `git pull` 报 `Could not resolve host: ghfast.top`。修复：在服务器把 origin 切回直连 `https://github.com/klen-h/stock-scoring-v2.git`（本机实测直连可用），失败再试 `https://ghproxy.net/https://github.com/...` 或 `https://gh-proxy.com/...`，或本地 `git archive` 打包 scp 后用 `./deploy.sh --skip-pull`。

## 12. 用户推演 / 交易纪律（用户自订，"不改规则——那是系统存在的理由"）
1. **隔夜监控集** = 纳指 + SOX + NVDA + VIX + 布伦特；成长腿开盘预估 = `min(纳指跌幅, SOX÷2.5)`；存储链 `MU × 0.6~0.7`。
2. ★★ **止损两层架构**（用户自我修正后定下）：
   - **腿级**（一腿一变量）：红利腿 → 上证收盘破 3500 **或** 银行板块失守 MA20；油气腿 → **布油收盘 <86**；
     成长腿 → SOX 次日跌幅继续 >7% **或** 创业板收盘 <2188。
   - **组合总闸**（只决定整体降仓，**不是任何一腿的出场**）：上证收盘 <3500 → 总仓位降到下限。
   - **反例标准答案**：布油 <86 而指数还在 3520 ⇒ 油气腿砍、红利腿不动、成长腿不动、总闸不触发。
3. **情绪双口径**：涨停 ≥40（水平）+ 今日/昨日 <0.5（斜率），**斜率优先**。
4. **盘中值=监测，收盘值=决策**；油 **9:15 强制重拉**；★★ **开盘首 60 分钟不做任何方向结论**。
5. **成长腿就绪度**：站上 MA20 且当日 ≥1.5% 才触发。
6. **概率校准**：核心验证项 miss ≥2 ⇒ 基准情景 −10~15pt；连续两晚 miss ⇒ "换尺子"评审。7. **不改规则**。
- ⚠️ **推演登记**：收盘落桶后**一次性**更新概率，不要盘中反复修订；同一有效期**只能一条 active 推演**。
- ⚠️ **用户常引用自己拉的数据（早几分钟）** ⇒ 给建议先核"现在"，别采信"刚才"。

## 13. 工程方法论 / 踩坑精华
- ★★ **新增日批任务前先 grep 任务键与函数名**（同名 `def` 会静默覆盖旧函数，编译/启动都不报错）：
  `grep -n "def task_"` + `grep -n '"<key>"'` + 跑一次 `len(TASKS)/DEFAULT_ORDER` 一致性检查。
- ★ `",".join("%s"*n)` 是坑（逐字符迭代 ⇒ "%,s"）⇒ 一律 `join(["%s"]*n)`。
- **验证**：`py_compile` 查不出 NameError ⇒ 真 import + 真调用 + 独立进程；空数据 0==0 是假绿灯；
  ★★ 同批次不对同一文件连发多编辑（静默丢）。
- **数据/字段**：缺数据 `None` 不填 0；`dict.get(k,default)` 对 None 不生效；跨系统按字段名取不按位置；
  一个字段不回答两个相反问题；改枚举同步硬编码数量。
- **外部源静默失效**：恒 0 比报错危险（被 docstring"属正常"合理化）⇒ 显式 `available/reason/stopped_since`。
  ★ 跨项目 schema 兼容 ≠ 语义兼容（上游改提示词 ⇒ 字段名/类型不变而含义静默改变，需 `prompt_version`）。
- **SQL/双库**：JSON 列已对象别再 loads / Decimal 显式 float / NULLS LAST 是 PG 专有 / 占位符统一 `%s`；
  `INSERT OR REPLACE` 整行替换先读合并；加列用 `ALTER TABLE ADD COLUMN`；★ **SQL 字面 `%` 必须写 `%%`**。
- **前端**：未 import 却调用 = 静默失效（vite 不查未定义标识符）；先查 `v-if` 在哪个分支。
- **决策/语义**：缺证据 ≠ 反证；完成时刻不确定 ⇒ 事件驱动 > 轮询；显式区分 0 与缺失。
  ★ **不要把 n<20 的"全都没有"写成"恒为 0"**（反例：候选池"启动∧吸筹交集恒为 0"已被推翻）。
- **PowerShell/git**：`git commit -m` 单引号且内容无引号；`python -c` 含中文/%/in 易解析坏 ⇒ 写临时脚本。
- ★★ **大 JSON 精简走字节级，别 `json.load`**（137MB 解析成对象树 >1GB ⇒ MemoryError）：原始字节上正则剔除；
  先确认**真实字节格式**（`"extra": "..."` 冒号后有空格）；必须限定 `,"field":` 结构而非裸搜；做完**条目数守恒校验**。
  ⇒ 已固化为 skill `.codebuddy/skills/compress-conversation-archive/`。
- ★ **LLM 结构化输出解析必须做形态兼容**（可能返回 `["negative",...]` 而非 `[{...}]`，`x.get()` 直接抛 ⇒ 曾整批作废）。

## 14. 其他长期事实
- **主力节奏框架（北极星）**：跟对主力节奏但永远慢一步。①状态（有回测背书→可决策）②方向（flow5 倒 U / 两融，看连续趋势）
  ③时点（仅形态参考，永不进决策链）。红线：盘中观察→盘后确认→次日执行。
  ★ flow5 IC / accum-distribution 是**横截面证据（选股）**，"跟节奏"是**时间序列命题（择时）**。
- **环境传导链** `mainforce/confluence.py`：宏观±2 + regime±2/±1 + 板块±1 + 个股±2，sum(−7~+7)。
- **LLM**：正式链 = 免费站 SenseNova；`LLM_FREE_SHADOW=1` = 影子站**排除出正式链**；单站连败 2 次→熔断 30min。
  ★★ **跨项目 `D:\stock-scoring\xiaopage` 共用同一 Token Plan** ⇒ **换模型/加 dead 名单必须同时改
  `backend/app/flash/llm.py` 与 `xiaopage/scripts/utils/llm.js`**。
  ✅ 2026-12-13 复核：两边**已一致**，默认都是 `sensenova-6.8-flash-lite`，
  dead 名单同为 `deepseek-v4-flash / deepseek-v4.1-flash / glm-5.2 / glm-5.3 / sensenova-6.8-flash`
  （**glm-5.3 不能当默认**：长提示词下 reasoning 吃光 max_tokens、content 只剩 1 字符）。
- **宏观面板** `macro.py`：A50/纳指期货/恒生科技/美债/VIX/美元/离岸在岸人民币/金龙/原油/黑色系；顶栏四件套 +
  隔夜累计；`macro.direction` 早盘锁定（08:55–13:00 一次）。
- **跨市场因子**：按"同日"对齐 = 时区前视 ⇒ 一律 lag1 / "A 股开盘前已知"口径；非线性 ⇒ 必须分组检验。
- **因子体检** 每月首个交易日随日批跑；幂等判据必须**读库**。企微**不支持 markdown 表格**。
- **部署排障第一步** `curl /api/health` 看 `build` vs `git rev-parse HEAD`；数据源告警两道闸；
  抑制时日志有 `[health] 已抑制企微推送` ⇒ 收到推送但无此行 = 旧代码。生产 3.11、无 await 路由写 `def`、后端日志 ASCII。
- **回测数据质量** `scripts/audit_backtest_data.py`；✅ gate-watch 快照读 0.000s（热）vs live 39.8s，快照 >5 天回退 live。
- ★★★ **20 年 regime 轴只有 `data/nb_history.json` 这一份**（4,736 行，2007-04-05 ~ 2026-09-24，四态 +
  每日 `up_ratio/limit_up/limit_down`；分布 neutral 1509 / offensive 1405 / defensive 1531 / nb 291）。
  ⚠️ **`backtest_prices.sh000300` 现在只有 617 行（2024-05-30 起）** ⇒ `regime_edge_check.regime_map()`
  只能判 **558 天**；C1 当年（2026-10-11）能跑 696 天是因为那时还有 755 根（**已被截断**）。
  ⇒ 任何"要长历史 regime 分组"的检验，**别用 `backtest_prices` 算 regime，用 `nb_history.json`**
  （`event_edge_check._load_regime_map()` 就是读它，`state_4 or state_3`）。
- ✅ 盘中 `score_single` vs `batch/top` 差异 = `_calc_technical` 不用当日半根 ⇒ 已加 `append_intraday_bar()`
  （**合成序列绝不写回缓存**）。★ `_tencent_cache_key` **只认裸 6 位码**。
- ✅ `score_snapshot` 改 22:30-24:00 + 判据用**数据包日期** + "当日已写不覆盖"。★ 教训：`_heavy()` 里的循环在 READ_ONLY
  下 = 死代码，改前先确认**线上哪条路径在跑**（"修在不跑的路径上"已发生两次）。
- **春节效应**：`calendar_exception` 独立字段，`overrides` 仅 `regime∈{defensive,neutral_bearish}`；
  **不改 `trade_gate.evaluate`/`REGIME_ALLOWED`/`REGIME_POSITION`**；长假用「当月最长休市缺口」。**未做**：企微推送、日报小节。
- **观察池涨跌幅**：`gate_watch` 接口**不含 `change_pct`**（全池重算 >30s）⇒ 前端一律 `getBatchPrices` 批量补。
  轮询接口必须"裁列 + 截断正文"（`SUBSTR`）。
- **数据包发布纪律**：`publish_packs_local.py` 是 **orphan 重建** ⇒ 本地包旧会把线上新包整批删掉（已加护栏）；
  前端改动直接 push 走 Actions（`keep_files:true`）。`generate_packs` 的 latest 是**符号链接** ⇒ 工作流必须先 `cp` 实体化。
- **早产简报坑**：`candidates_date<今日` 视为过期、盘后未就绪返回 `premature` 不落库、`pushed_at` 补推。
- **3574 锚点** `SC_SH_ANCHOR=3574`（跌破看 3500/3400，收复 3674–3681 才算结构修复）；`PBW_CATCHDOWN_DAYS=2`；
  **当日无指数收盘时情景必须标"待日批"**。

## 15. 计划索引
- `docs/plans/PLAN_NEXT.md` = **权威待办**（顶部摘要 / A 等时钟 / B 已清零 / C 立项 / D 不做）。
- 研究类：`PLAN_SCORE_EDGE.md`(+`_V2`) / `PLAN_MAINFORCE_EDGE.md` / `PLAN_PATTERN_LAUNCH_EDGE.md` / `PLAN_RESERVE_SIGNALS.md` /
  `PLAN_SECTOR_LINKAGE.md` / `PLAN_LHB_YOUZI_EDGE.md` / `PLAN_HOTSPOT_PRECURSOR.md`(+`_V2`/`_INDUSTRY`) /
  `PLAN_PLATE_FLOW_EDGE.md` / `PLAN_TOPIC_STAGE_EDGE.md`(+`PLAN_PLATE_STAGE_EDGE.md`) / `PLAN_LHB_BACKFILL.md` / `EGRESS.md`。
- ⚠️ 预登记纪律：判据先冻结（§2~§6）再跑，跑完只追加 §7 不回改；失败也要留痕 + 执行预登记的后果。
