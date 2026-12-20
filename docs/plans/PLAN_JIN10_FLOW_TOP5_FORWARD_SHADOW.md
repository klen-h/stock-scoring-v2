# PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW —— 消息映射「主力净流入Top5」独立前瞻影子预登记（2026-12-20 起草）

> **状态：判据已冻结，待采样（前瞻起点 2026-12-21）。跑完只允许在 §9 追加结果，不得改 §2~§6。**
> 前置：`backend/app/jin10_map_lab.py` 样本内回测（2026-12-07~12-18，8 个映射日）：
> `flow_top5` = **NEAR**（35 笔 / 胜率 54.3% / 盈亏比 1.48 / 均 +0.42%）。
> 性质：**只观察，不进决策链**（不接 trade_gate / regime / 仓位 / 模拟盘；不做 P3）。
> 实现：`backend/app/jin10_map_shadow.py`（纯函数直接 import `jin10_map_lab`，不复制口径）。

---

## 1. 问题来源（如实披露：这是样本内"事后挑出来的最好的一个"）

2026-12-20 的消息映射股回测在**同一批 8 个映射日**上比较了 5 条规则（第一主线全部、主力净流入 Top5、
综合评分 Top5、主力净流入 Top5·行业分散、次日开盘）：

```
策略                        笔数 日  胜率%      95%CI       均收益% 盈亏比  结论
全买等权（基准）             139  8  40.3  32.5~48.6  -0.16  0.83  BASELINE
随机5·20组均值（基准）        40  8  43.6  28.5~57.8  +0.03  1.03  BASELINE
第一主线全部                  36  8  38.9  24.8~55.1  -0.59  0.44  KILL
主力净流入Top5               35  7  54.3  38.2~69.5  +0.42  1.48  NEAR
综合评分Top5                 34  7  41.2  26.4~57.8  -0.49  0.54  KILL
主力净流入Top5·行业分散       35  7  42.9  28.0~59.1  +0.09  1.09  FAIL
主力净流入Top5·次日开盘       30  6  26.7  14.2~44.4  -0.46  0.51  KILL
```

⚠️ **选择偏差**：5 条规则里挑出最好的 1 条再看它的成绩，成绩天然偏乐观（多重比较）。
⚠️ **样本极小**：35 笔、7 个映射日；胜率 95% 置信区间 **38%~70%**，横跨"KILL 线"到"远超 PASS 线"。
⚠️ **周期敏感**：T+3 胜率降到 40.0%（盈亏比 1.41），T+5 仅 20 笔样本不足 ⇒ 优势（若有）只在 T+1 主口径。

⇒ **样本内数字不能当期望**。真实期望只能看**本预登记之后**的新交易日。这就是本影子存在的唯一理由。

为什么不复用 P1（`candidate_lab_shadow`）：P1 的候选来自 `strategy_results` 战法扫描、T+1 开盘入场、
持有 5 日，与"消息映射股 · D 开盘→D 收盘"是不同的样本空间与周期，不能混在一个台账里。

---

## 2. 主假设（唯一）

> **在预登记之后的映射日上**，`flow_top5`（D 开盘 → D 收盘，扣双边 0.30%）满足 **PASS**：
> 胜率 ≥ 55% ∧ 盈亏比 ≥ 1.1 ∧ 均净收益 > 0 ∧ 胜率高于当日全买等权基准 ≥ 5pp。

---

## 3. 口径（冻结；与 `jin10_map_lab` 样本内回测**逐项相同**，实现上直接调用其纯函数）

| 项 | 口径 | 复用函数 / 常量 |
|---|---|---|
| 样本空间 | 映射日 D 的 `jin10_stock_map.themes_json` 全部主题/分组/个股，按 code 去重 | `load_mappings` 同构（单测断言等价） |
| 可交易过滤 | 6 位 A 股；D 日有日线且成交量 > 0（停牌/无行情剔除）；名称含 ST/退 剔除；D 日一字涨停开盘（开=高=低 且较前收 ≥ 9.5%）剔除 | `tradable_reason` / `prepare_universe` |
| 排序特征 | **D 的前一交易日收盘**的 `stock_facts_wide.flow5_amt_yi`（5 日主力净流入，亿）降序；同值按代码升序；当日无该票 facts ⇒ 不参与排序 | `load_facts_for_mappings` 同构、`select_codes(base="flow")` |
| 入场 | D 开盘价（映射 09:10 盘前生成，开盘可执行） | `simulate_mapped` 同式 |
| 退出 | **D 收盘价（T+1 主口径，唯一口径）** | `HOLD_PRIMARY = 1`、`entry_offset = 0` |
| 成本 | 双边合计 **0.30%**（佣金 0.05%×2 + 滑点 0.05%×2 + 印花税 0.1% 卖出）：`净收益 = (收/开)×(1−0.003)−1` | `COST_RATE`（= `candidate_lab._TOTAL_COST`） |
| 仓位 | 每日最多 5 只各 20% 等权（净值法，不取整手） | `TOP_N = 5` |
| 基准① `all_equal` | 当日全部可交易映射股等权 | `select_codes(base="all")` |
| 基准② `random5` | 20 组固定种子（`map|日期|seed`）各随机 5 只，统计量取 20 组均值 | `select_codes(base="random", seed=k)` + `simulate_random_baseline` 同式（单测断言等价） |
| 无价处理 | 选中的票 D 日取不到开/收盘价 ⇒ 该笔 `skipped(no_price)`，不计入统计（与回测一致），数量在报告中披露 | — |

**时点纪律（无前视）**：选股只用「D 09:10 的映射 + D-1 收盘的 facts + D 日线是否可交易」；
成交回填只用 D 日开/收盘。D 日线未落库 ⇒ 当日**不记录**（等下次日批补录），绝不凭空写行。

**行情来源**：`backtest_prices` → 项目数据层（东财/腾讯）→ 新浪日线兜底；每笔记录 `price_source`。
外部源取到的价格**只用于本影子，不回写 `backtest_prices`**（本模块只写自己的两张表）。

---

## 4. 判据（冻结；阈值 = `jin10_map_lab.CRITERIA["mapped"]`，不放宽）

### 4.1 样本阶段（`flow_top5` 的**已成交**笔数 / 有成交的映射日数）

| 阶段 | 门槛 | 允许宣布的结论 |
|---|---|---|
| 采样中 | < 30 笔 或 < 6 个映射日 | 无（只报进度与运行统计，标注"观察中"） |
| 中期查看 interim | ≥ 30 笔 且 ≥ 6 个映射日 | 只允许 **KILL**（止损式提前终止） |
| 主判据 primary | ≥ 60 笔 且 ≥ 12 个映射日 | PASS / NEAR / FAIL / KILL 全部 |

### 4.2 裁决函数（原样调用 `jin10_map_lab.mapped_verdict`，不改阈值）

- **PASS**：胜率 ≥ 55% ∧ 盈亏比 ≥ 1.1 ∧ 均净收益 > 0 ∧ 胜率 ≥ `all_equal` + 5pp
- **NEAR**：胜率 ≥ 50% ∧ 盈亏比 ≥ 1.2 ∧ 均净收益 > 0 ∧ 胜率高于 `all_equal` 与 `random5`
- **KILL**：均净收益 ≤ 0 或 盈亏比 < 1.0
- **FAIL**：其余；**INSUFFICIENT**：样本未达标；基准恒为 **BASELINE**

### 4.3 停止规则与多重查看

- KILL 可在中期查看宣布（样本达标即成立，不必等到主判据）；PASS / NEAR **只在主判据点**宣布。
- 正式查看最多两次（interim、primary）。每日报告里的运行统计只是进度，**不是**查看点。
- 若 primary 判 NEAR：**允许且仅允许**延长一次到 ≥ 120 笔 且 ≥ 24 个映射日 再做终判
  （只加样本，不改任何阈值）；终判仍为 NEAR ⇒ 记为 NEAR 并停止。
- **任何口径/阈值/过滤/成本的修改**都必须新开预登记并重置前瞻起点；旧样本自此降级为样本内。

---

## 5. 后果（预登记）

| 终判 | 动作 |
|---|---|
| PASS | 记入 MEMORY；可**提议**（不自动执行）进入纸面组合评估；进不进决策链由用户单独决定 |
| NEAR（延长后仍 NEAR） | 记入 MEMORY，停止采样；不提议 |
| FAIL / KILL | 记入 MEMORY §7（已 KILL / 已否决清单），**不再重复研究**；停止采样 |

无论哪种结论，本影子都**不**改变任何生产信号、评分、闸门或仓位。

---

## 6. 边界（不改的东西）

- 不改 `jin10_map_lab` 的 `CRITERIA` / `PARAMS` / 任何纯函数（只 import）。
- 只写 `jin10_map_shadow`（选股与成交行）与 `jin10_map_shadow_day`（每日映射/过滤统计）两张表。
- 不写早于 `FORWARD_START = 2026-12-21` 的行；`is_forward=0` 的行**永远不会**进统计与裁决。
- 不做 P3；不改 `watch_news` 候选池的行为（那是盯盘工具，与本影子无关）。

---

## 7. 采集纪律（不是判据；不改变 §4 的任何阈值）

- **首次记录为准**：同日已有行 ⇒ 重跑不增不删，重算差异只在 `drift` 里披露。
- **D-1 facts 缺日/查询失败**：查询失败 ⇒ 当日不记（可重试）；缺日 ⇒ `all_equal` 当晚照记，
  `flow_top5` 先不记，等 facts 补上后由 `backfill_missing()` 在后续日批补记 —— facts 的内容是 D-1 收盘数据，
  晚到**不引入前视**；与样本内回测的 `no_facts_day` 同口径（该日 flow_top5 无信号）。
  超过 10 个交易日仍缺 ⇒ 不再等待，该日按无信号处理（健康报告降级为提示）。
- **当日无映射**（09:10 的 LLM 映射失败/未生成）⇒ 当日无信号，不造行；健康报告列为 `no_mapping_days`。
- **无价宽限**：选中的票 D 日无价时保持 pending，超过 5 个交易日仍无价才判 `skipped(no_price)`。
- **报告只认前瞻行**：`is_forward=1 AND date >= FORWARD_START`。
- **默认记录日** = `flash.rules.latest_completed_trading_day()`（全项目"数据所属日期"的唯一口径），
  凌晨 / 周末补跑不会把信号日打错。

---

## 8. 实现与验证

- 模块：`backend/app/jin10_map_shadow.py`
  - 纯函数：`mapping_items`（拍平映射）、`day_plan`（可交易过滤 + 选股 + 基准名单）、
    `resolve_trade`（单笔成交/跳过/待定）、`evaluate`（统计 + 两基准 + 裁决 + 阶段）、
    `random5_stats`（与 `simulate_random_baseline` 同式）。
  - IO：`record_day` / `backfill_missing` / `update` / `health` / `report` / `dry_run`。
- CLI：`scripts/jin10_map_shadow.py`（**默认动作 = 只读 `report`**；写库须显式 `--action run|record|backfill|update`；
  另有 `--action health|dry-run`；`--json` 输出月度复核契约）。
- 日批：`jin10_map_shadow`（排在 `candidate_lab_paper` 之后；依赖 backfill 行情 + 09:10 映射 + D-1 facts）；
  已注册 `edge_verify.SCRIPTS`（月末 `task_verify_monthly` 自动复核：PASS→PASS、NEAR→PARTIAL、KILL/FAIL→FAIL、
  采样中→INSUFFICIENT、数据不可读→SKIPPED；有结论才推送）。
- 验证（2026-12-20，前瞻起点之前完成；详见 `.codebuddy/memory/2026-12-20.md` 阶段 2b）：
  1. 单测 13 项（`backend/tests/generated/test_jin10_map_shadow.py`）：`mapping_items` ≡ `load_mappings`、
     `day_plan` 选股 ≡ `simulate_mapped`、`random5_stats` ≡ `simulate_random_baseline`（逐字段相等）、
     成交回填八类边界、阶段与停止规则、记录端到端 + 首次记录为准 + drift 披露、D-1 facts 缺日后补录、
     五类闸门（早于起点 / 无映射 / 行情未入库 / facts 读取失败 / 已终判）、回填宽限与"日历不可用不改行"、
     报告只认前瞻行 + 终判冻结、健康诊断、月度复核契约（含 SKIPPED≠INSUFFICIENT）、日批与 CLI 接线。
  2. **样本内等价性检查已通过**（只读 `dry-run` + 本地 SQLite 全链路实跑，对 12-07~12-18 的 8 个映射日）：
     ```
                     笔数 映射日  胜率%   均收益%  盈亏比  回撤%   累计%   夏普    95%CI
     flow_top5        35    7    54.3   +0.42   1.48   2.00   +2.86   3.31   38.2~69.5   NEAR
     all_equal       139    8    40.3   -0.16   0.83   1.60   -0.35  -1.00   32.5~48.6
     random5          40    8    43.6   +0.03   1.03   2.48   +0.21   0.10   28.5~57.8
     ```
     与 `jin10_map_lab.backtest_mapped()` **每个字段相同**；并复现了 12-17 的 `no_facts_day`
     （生产库 `stock_facts_wide` 缺 2026-12-16 ⇒ 该日 flow_top5 无信号、all_equal 照常 17 笔）。
  3. 检查中发现并修掉的问题：`candidate_lab.load_facts` 与 `jin10_map_lab.select_codes` 的字段名不一致
     （`flow5_amt_yi/score_total` vs `flow/score`），不转换会让选股恒为空 —— 已在 `_facts_for` 转换并加单测。

---

## 9. 结果（跑完追加）

（空。首个中期查看最早约在 ≥30 笔且 ≥6 个映射日之后；按每日 ≤5 只估算，约 2027-01 上旬。）
