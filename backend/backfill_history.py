"""
================================================================================
【文件作用】回测历史数据回填：ETF 池 + 沪深300基准 + 战法历史个股 → backtest_prices
================================================================================
运行方式：
  python backfill_history.py --all         # 全部（ETF + 指数 + 个股）
  python backfill_history.py --etf         # 仅 ETF 池（28 只）
  python backfill_history.py --index       # 仅沪深300 基准
  python backfill_history.py --stocks      # 仅战法历史出现过的个股

幂等：按 code+date 去重，已回填的代码跳过（断点续传）。
限速 2 req/s（每请求间隔 0.5s），避免东财限流。
================================================================================
"""

import argparse
import json
import time
from datetime import timedelta

from app.backtest import data
from app.database import db
from app.flash import rules
from app.signals.tracker import HOLDINGS_MAP

RATE_LIMIT = 1.0   # 每请求间隔（秒），东财对连续请求会断连，放慢更稳
DAILY_STOCK_QUOTA = 150  # 每晚个股回填上限：数据源限流下长任务易被打断，分批推进更稳

# ★★ 2026-11-06（日批实测：回测价格回填被框架杀死 "单任务超时（>1800s）"）：
#   单只失败的真实成本 ≈ **32 秒**：
#     东财 fetch_history（timeout=15，Read timed out）
#     → 降级腾讯（WAF 501，快速返回）
#     → `_stale_fail` 里 time.sleep(2)
#     → 换源再试一次（又是 15s 超时）
#   而当晚 `必补 484 只`，源**本身就没有新数据**（日志：002129 最新 10-30 < 基准 11-05）
#   ⇒ 484 × 32s ≈ 4.3 小时，把一个"源没数据"变成了"任务超时"的假故障，
#     还连带 486 只滞后完全没推进。
#   ⇒ 加两道止损：**时间预算** + **连续 STALE 熔断**。
#   为什么不直接调大框架超时：那只是把 30 分钟拖成 1 小时，仍然是空转；
#     而"源不可用"这件事本来就该快速返回、下轮再试。
BACKFILL_BUDGET_SEC = {"fresh": 900, "rest": 600}   # 分段预算（框架上限 1800s，留余量）
CONSEC_STALE_LIMIT = 6      # 连续 N 只 STALE ⇒ 判定源不可用，本轮中止

# ══════════════════════════════════════════════════════════════════════════
# 基准指数池（★ 2026-09-29 P0：基准错配修复的数据底座）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么】全项目对比基准只有沪深300（大盘股），但持仓/信号偏 20–50 亿中小盘 ⇒
#   阴跌市里"跑赢沪深300"仍可能绝对亏损、且超额被风格暴露污染（9/20 审视 B4）。
#   ⇒ 补中证500 / 中证1000，让报表能报「绝对 ｜ 对300 ｜ 对1000」三口径。
# 【约束】① sh000300 保持**主基准**地位（`benchmark` 字段与个股/ETF 滞后检测仍取它，
#   不改变任何既有逻辑）；② 只新增 2 只指数（各 ~750 行 ≈ 0.2MB），且在**配额逻辑之前**
#   回填 ⇒ 不占每晚 150 只个股配额；③ 中证1000 与真实持仓风格最接近 ⇒ 列最后（主展示位）。
# 【可行性（已核）】`data.fetch_history` 东财+腾讯双源均支持指数；腾讯 fqkline 对指数
#   返回 `day`（非 qfqday），`fetch_history_tencent` 已兼容；sh000300 在用即同族证据。
# ══════════════════════════════════════════════════════════════════════════
INDEX_BENCHMARKS = (
    ("sh000300", "沪深300指数"),   # 主基准（大盘股 · 不可删，benchmark 依赖它）
    # ★★ 2026-11-14（用户："需要加入上证50"）：**上证50 此前完全不在池里**
    #   （实测 `backtest_prices` 里 `sh000016` **n=0**），后果：
    #     · 「权重 vs 成长」类分析只能用沪深300 代替，而上证50 才是纯权重代表；
    #       实测同批样本里上证50 -0.83% / 沪深300 -1.85% ⇒ 两者差 1pp，
    #       用沪深300 代权重会**系统性低估**"权重抗跌"的效果；
    #     · `coach._STYLE_WEIGHT_IDX` 之前被迫用 sh000300，正是因为这个。
    #   ⇒ 纳入日批（每个 ~750 行 ≈ 0.2MB，在个股配额之前，不占 DAILY_STOCK_QUOTA）。
    ("sh000016", "上证50指数"),     # 大盘权重（纯权重风格代表）
    ("sh000905", "中证500指数"),   # 中盘
    ("sh000852", "中证1000指数"),  # 小盘（与持仓/信号风格最接近）
    # ★★ 2026-10-28（用户："观察器：待日批（指数截至 2026-10-23）"）：
    #   这几只原本**没有任何日批回填通道**（`backtest_prices` 里查不到），只能靠
    #   `kline_cache` 的实时拉取 —— 腾讯 WAF 冷却 / 东财断连时就直接停更
    #   ⇒ `key_level_watch` 算不出当日关键位 ⇒ `scenario_watch` 显示"待日批"。
    #   纳入日批（在个股配额之前，各 ~750 行 ≈ 0.2MB，不占 150 只配额；主基准不变）。
    ("sh000001", "上证指数"),       # 磨底2.0 推演 / 关键位观察器的锚
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sz399986", "中证银行指数"),
    # ★★ 2026-12-13（用户："做掉"——彻底去掉中证全指的 ETF 代理口径）：
    #   `000985` 此前**从未纳入日批落库** ⇒ `_db_index_kline('000985')` 恒空，
    #   腾讯 WAF + 东财断连同时发生时「强势板块补跌」直接报 K线不足，
    #   只能退到 510300 沪深300ETF 代理（≠中证全指，跑输信号被削弱）。
    #   纳入日批后（~750 行 ≈ 0.2MB，在个股配额之前，不占 DAILY_STOCK_QUOTA），
    #   库内有兜底 ⇒ ETF 代理只在极端情况触发，观察器回到原本语义。
    ("sh000985", "中证全指指数"),   # 全市场宽度基准（与银行配对判"补跌"）
)

_EM_FAIL_STREAK = 0   # 东财连续失败计数，>=3 后全局切换腾讯源（东财可能被临时封 IP）
# ★★ 2026-10-20：目标日期 + STALE 计数（由 `backfill_daily` 传入 benchmark）。
#   起因（实测事故）：10-19 晚回填只写入 **263 只**，其余 **747 只静默停在 10-16**——
#   旧逻辑把"已有数据 + 源返回空"一律当作"已同步到最新"直接 return 0，
#   既不计数也不告警；而当时东财限流、腾讯 WAF 冷却 ⇒ 两个源都返回空。
#   后果：`pattern_launch.latest_trading_date()` 因覆盖不足回退到 10-16，
#         形态扫描连续几天重复扫旧日。
#   ⇒ 现在用「库内最新 < benchmark」显式判定 STALE，计数 + 换源重试一次 + 汇总回报。
_TARGET_DATE = None
_STALE_COUNT = 0


def _stale_fail(code: str, name: str, got, target: str) -> None:
    """已有数据但没拿到基准日：源限流/滞后的**可见化**（不再伪装成"已同步"）。"""
    global _EM_FAIL_STREAK, _STALE_COUNT
    _STALE_COUNT += 1
    _EM_FAIL_STREAK += 1
    if _EM_FAIL_STREAK >= 3 and not data.DISABLE_EASTMONEY:
        data.DISABLE_EASTMONEY = True
        print("  [WARN] 连续 STALE，后续全部切换腾讯源")
    print(f"  [STALE] {code} {name} 最新 {got} < 基准 {target}"
          f"（源无新数据/被限流；连续 {_EM_FAIL_STREAK}）")


FRESH_GAP_DAYS = 5   # 「近 5 个自然日 ≈ 3 个交易日」内的缺口 ⇒ 必补，不占配额


def _needs_now(latest: str, benchmark: str) -> bool:
    """是否属于「今晚必须补上」的新鲜缺口：从无数据，或滞后 ≤ FRESH_GAP_DAYS 天。

    ★ 2026-10-27：这个窗口覆盖快照 T+1/T+5 收益回查、形态扫描、战法 T+1 撮合 ——
      它们是**时钟属性**，晚一天就永久缺一天；而 900 只停在两周前的老缺口可以慢慢追。
    """
    if not latest:
        return True                      # 从无数据（新股/新入池）⇒ 必须补全量
    try:
        from datetime import datetime as _dt
        d0 = _dt.strptime(str(latest)[:10], "%Y-%m-%d").date()
        d1 = _dt.strptime(str(benchmark)[:10], "%Y-%m-%d").date()
        return (d1 - d0).days <= FRESH_GAP_DAYS
    except Exception:
        return False


def _split_fresh(pending: list, benchmark: str) -> tuple:
    """把待补池切成 (必补, 可延后)。`pending` 元素为 `(code, name, latest)`。

    保持各自原有顺序（调用方已按「上榜股 → 无数据 → 越旧越前」排过序）。
    """
    fresh, rest = [], []
    for p in pending:
        (fresh if _needs_now(p[2], benchmark) else rest).append(p)
    return fresh, rest


def _basis_changed(code: str, start: str, rows: list) -> bool:
    """增量数据与库中「重叠日」的收盘价是否不一致（= 库里的旧数据与当前源对不上）。

    ★ 2026-09-18（回测数据体检发现）：**库与源确实会不一致** —— 实测 `603036` 在
      2026-08-21 库中收盘 15.79、源上 15.71（差 −0.51%）。成因是 `qfq` 以"取数时刻的
      最新价"为基准，而 `data.fetch_history(start=...)` 只取该日之后 ⇒ 旧入库数据可能
      是用**当时的旧基准**复权的。跨越这类日期的收益率会偏。

    判据：增量返回里含 `start` 那天（重叠日）时比对其收盘价 —— 不一致即需**全量重拉覆盖**
    （`save_prices` 是 ON CONFLICT 幂等写，全量重拉天然就是覆盖）。重叠日取不到
    （如停牌）时返回 False，避免退化成每天全量。
    ——
    ⚠️ **更正（同日实测否证了一个更激进的归因）**：曾把「|单日涨跌| > 11% 的纯跳变」
      （`603508` 单只 14 处、主板出现 +16.0%/−12.2%）也归因于此，**这是错的**。
      证据：① 对 10 只做全量重拉（单请求、单一基准）后跳变数 **48 → 48 完全未变**；
      ② 直接抓腾讯原始 `qfq` 序列（不经本项目任何代码），`603508` 那几天本身就是
      −12.18% / +16.00%，而同期 `000062` 完全正常（−7.44%）。
      ⇒ **那些跳变在源里就存在，是单只、局部的源数据问题**，与拼接/解析无关；
      既有的 `scripts/audit_backtest_data.py` 第 ⑤ 项可用于持续监测。
      本函数修的只是「库与源不一致」这一件（较小但真实）的事。
    """
    if not start or not rows:
        return False
    try:
        same = next((r for r in rows if str(r.get("date")) == str(start)), None)
        if same is None:
            return False                      # 源上该日无数据 → 无从判断
        cur = db.fetch_one(
            "SELECT close FROM backtest_prices WHERE code = %s AND date = %s",
            (code, start))
        if not cur or cur.get("close") in (None, 0):
            return False
        old, new = float(cur["close"]), float(same.get("close") or 0)
        if new <= 0:
            return False
        # ★ 阈值 0.2%（不是 1e-6）：实测库与源之间存在 **0.01%~0.09% 的系统性精度差**
        #   （几乎每个交易日都有，例 603508 @2023-09-19 库 10.981 vs 拉取 10.98）——
        #   `1e-6` 会把这种精度差误判成"复权基准已变"，导致**每次回填都全量重拉**。
        #   而真正的基准变更（分红/送股）幅度是股息率量级（≥0.5%，实测 603036 为
        #   0.51%）⇒ 取 0.2% 作分界：真的变会触发，精度噪声不会。
        if abs(old - new) / old > 0.002:
            # ★ 只用 GBK 可编码的字符：本项目控制台是 GBK，`→`/`⇒` 会
            #   UnicodeEncodeError 把日常回填打崩（2026-09-18 实测踩到）
            print(f"  [复权] {code} 重叠日 {start} 收盘 {old} -> {new}"
                  f"（{new / old - 1:+.2%}）基准已变，改全量重建")
            return True
    except Exception as e:
        print(f"  [复权] {code} 基准检测异常（按未变处理）: {e}")
    return False


def backfill(code: str, name: str, quiet: bool = False) -> int:
    """增量回填单只：已有数据只补最新日期之后，无数据全量。返回写入行数。

    `quiet=True`（★ 2026-10-27，用户："正常的无需打印，只打印异常的"）：
      日批逐只回填时静默「增量/OK」这类正常行，只保留异常（STALE / FAIL / 复权 / WARN）。
      手动脚本仍默认 quiet=False，排障时看得到逐只明细。
    """
    global _EM_FAIL_STREAK
    latest = db.fetch_one(
        "SELECT MAX(date) AS d FROM backtest_prices WHERE code = %s", (code,))
    start = (latest or {}).get("d")
    if start and not quiet:
        print(f"  增量 {code} {name}（已有数据至 {start}）")
    rows = data.fetch_history(code, start=start)
    _target = str(_TARGET_DATE)[:10] if _TARGET_DATE else ""
    if not rows and start and _target and str(start)[:10] < _target:
        # ★★ 2026-10-20：不再直接当作"已同步"——见文件顶部 `_TARGET_DATE` 说明。
        _stale_fail(code, name, start, _target)
        time.sleep(min(5.0, RATE_LIMIT * 2))
        rows = data.fetch_history(code, start=start)      # 换源后重试一次
        if not rows:
            return 0
    if not rows:
        if start:
            # 已有数据且无新增日期 = 已同步到最新，不是失败。
            # 此前被误计为 [FAIL] 并累计连续失败、触发全局切腾讯源，
            # 掩盖了真正需要补数据的新标的（农业/养殖 ETF 案例）。
            return 0
        _EM_FAIL_STREAK += 1
        if _EM_FAIL_STREAK >= 3 and not data.DISABLE_EASTMONEY:
            data.DISABLE_EASTMONEY = True
            print("  [WARN] 东财连续失败，后续全部切换腾讯源")
        print(f"  [FAIL] {code} {name} 无数据")
        return 0
    _EM_FAIL_STREAK = 0
    # ★ 2026-09-18：复权基准变了 → 全量重拉**覆盖**（否则本次追加会留下接缝，
    #   见 _basis_changed 的完整说明）。
    #   ⚠️ 必须传 `replace=True`：`save_prices` 默认是 `ON CONFLICT DO NOTHING`，
    #      **不会更新已存在的行** —— 只传全量数据而不加 replace 的话，旧价永远改不掉
    #      （这正是方案 C 初版的 bug，2026-09-18 同日发现并修正）。
    if _basis_changed(code, start, rows):
        full = data.fetch_history(code, start=None)
        if full and len(full) >= len(rows):
            rows = full
            n = data.save_prices(code, name, rows, replace=True)
            print(f"  [复权] {code} 已全量重拉并**覆盖** {n} 条")
            if not quiet:
                print(f"  [OK] {code} {name}: {n} 条 ({rows[0]['date']} ~ {rows[-1]['date']})")
            time.sleep(RATE_LIMIT)
            return n
        print(f"  [复权] {code} 全量重拉未取到更长序列，保留增量结果")
    n = data.save_prices(code, name, rows)
    if not quiet:
        print(f"  [OK] {code} {name}: {n} 条 ({rows[0]['date']} ~ {rows[-1]['date']})")
    time.sleep(RATE_LIMIT)
    return n


def backfill_etf() -> int:
    print("── ETF 池 ──")
    total = 0
    for name, code in HOLDINGS_MAP.items():
        total += backfill(code, name)
    print(f"ETF 完成，共写入 {total} 条\n")
    return total


def backfill_index() -> int:
    """基准指数池回填（CLI `--index` 分支；★ P0：从 1 只扩到 3 只）。"""
    print("── 基准指数池 ──")
    total = 0
    for code, name in INDEX_BENCHMARKS:
        total += backfill(code, name)
    print("")
    return total


def _collect_strategy_codes(days: int = 30) -> list:
    """提取需回填的个股代码（含名称，去重）：
    1. strategy_results 中全部战法选股；
    2. 近 days 天 ranking_history 中出现过的评分股票；
    3. ★ 2026-11-13：`user_portfolio` 里的**用户持仓**；
    4. ★ 2026-12-27：`pick_signals` 台账近 45 天的票（各影子信源收益跟踪刚需）。

    评分 TopN 每日变动，很多不在战法池中；若只回填战法个股，
    regime_review 分层复盘会因无行情跳过 90%+ 的评分记录、结论失真，
    因此必须把评分股票一并纳入回填池。

    ★★ 为什么还要并入持仓（第 3 条，2026-11-13）：
      【实测缺口】`backtest_prices` 只覆盖 **1094 只**（`kline_cache` 有 2811），
        而持仓 `000429 粤高速Ａ`、`601398 工商银行` **两个池都不在**
        ⇒ 这两只**永远没有日线** ⇒ 持仓盈亏算不出来（前端显示"—"）。
      【为什么必须修】持仓是用户最关心的那几只；缺价直接影响盈亏展示，
        也影响"持仓 vs 榜单该不该换"这类判断（没有现价就无法比较）。
      【成本】持仓通常个位数；zzshare 按天通道本就是 1 请求拿全市场，
        写入也只是几百行，可忽略。
      ⚠️ 这里**取全部用户**的持仓：回填是数据层动作，与展示层的用户隔离无关，
        多回填几只不构成越权（展示侧仍由 `portfolio_scope` 过滤）。
      ⚠️ `shares > 0` 过滤掉脏行（如 `600150` shares=0 的历史残留）。"""
    codes = {}
    rows = db.fetch("SELECT results_json FROM strategy_results WHERE count > 0")
    for r in rows:
        try:
            items = json.loads(r["results_json"])
        except (json.JSONDecodeError, KeyError):
            continue
        for it in items or []:
            c = str(it.get("code") or "").strip()
            if len(c) == 6:
                codes[c] = it.get("name") or c
    since = (rules.beijing_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = db.fetch(
        "SELECT code, name FROM ranking_history WHERE rank_date >= %s", (since,))
    for r in rows:
        c = str(r["code"] or "").strip()
        if len(c) == 6:
            codes.setdefault(c, r.get("name") or c)
    # ★★ 2026-11-13（第 3 条）：用户持仓并入回填池 —— 见 docstring 的实测缺口说明。
    #   fail-open：持仓表读不到不该阻断整批回填。
    try:
        for r in (db.fetch(
                "SELECT code, name FROM user_portfolio WHERE shares > 0") or []):
            c = str(r["code"] or "").strip()
            if len(c) == 6:
                codes.setdefault(c, r.get("name") or c)
    except Exception as e:
        print(f"[backfill] 持仓并入回填池失败（不影响其余）: {str(e)[:60]}")
    # ★★ 2026-12-27（第 4 条）：pick_signals 台账（各影子信源）并入回填池。
    #   【实测缺口】rotation_high_conf 18 行仅 3 行有 t1、t3 全空——001270/603311/
    #   688322 等 8 只**既不是战法信号、也不在评分上榜/持仓**，backtest_prices 0 行
    #   ⇒ `pick_signals.update_shadow` 无价可填（kline_cache 快照末日也早于信号日）。
    #   台账票是影子收益跟踪（T+1/3/5）的标的，与"上榜股"同级刚需。
    #   ⚠️ 只取近 45 天（= update_shadow 的回访窗口），存量老台账不扩池。
    try:
        _ps_since = (rules.beijing_now() - timedelta(days=45)).strftime("%Y-%m-%d")
        for r in (db.fetch(
                "SELECT code, MAX(name) AS name FROM pick_signals "
                "WHERE date >= %s GROUP BY code", (_ps_since,)) or []):
            c = str(r["code"] or "").strip()
            if len(c) == 6:
                codes.setdefault(c, r.get("name") or c)
    except Exception as e:
        print(f"[backfill] pick_signals 并入回填池失败（不影响其余）: {str(e)[:60]}")
    return list(codes.items())


def _collect_rank_codes(days: int = 7) -> set:
    """近 N 天评分上榜股（排行榜 T+5 绩效轨道的数据保障，2026-09-13）。

    背景：performance 排行榜轨道要求每只上榜股凑满 T+5 日线才计入，
    150 只/晚的配额推进下，上榜股可能排队数日 → 快照日整批缺席
    （08-17~09-01 后 09-02 起全部缺席的实证）。上榜股插队到回填最前，
    保证 T+5 窗口内数据必然就绪。
    """
    try:
        since = (rules.beijing_now() - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = db.fetch(
            "SELECT DISTINCT code FROM ranking_history WHERE rank_date >= %s", (since,))
        return {str(r["code"]).strip() for r in (rows or []) if len(str(r["code"]).strip()) == 6}
    except Exception:
        return set()


def backfill_stocks() -> int:
    print("── 战法历史个股 ──")
    items = _collect_strategy_codes()
    print(f"  共 {len(items)} 只个股")
    total = 0
    for code, name in items:
        total += backfill(code, name)
    print(f"个股完成，共写入 {total} 条\n")
    return total


def _latest_date_map(codes: list) -> dict:
    """一次查完池内所有 code 的最新日期（避免逐只查询，远程库往返很慢）。"""
    if not codes:
        return {}
    placeholders = ",".join(["%s"] * len(codes))
    rows = db.fetch(
        f"SELECT code, MAX(date) AS d FROM backtest_prices "
        f"WHERE code IN ({placeholders}) GROUP BY code", tuple(codes))
    return {r["code"]: r["d"] for r in rows}


def backfill_daily(quota: int = DAILY_STOCK_QUOTA, phase: str = "all") -> dict:
    """每日增量回填（供调度器调用）：基准指数池 + ETF 池 + 战法新个股。
    已回填标的只补最新日期之后，新出现的个股全量。返回统计 dict。

    额外输出 stock_missing：战法个股最新行情日期落后于沪深300基准的清单——
    增量回填对"数据源无返回"只是打印 [FAIL] 不抛异常，若不检测，
    个股行情会静默停更、战法回测无法撮合且无人知晓。

    调度策略（关键）：数据源（东财/腾讯）对连续请求会限流，单晚能成功写入的
    只数有限。若每晚都从池头顺序扫描，前面的股票会占完请求配额，
    池尾股票永远轮不到（实测 400 只池子里 334 只长期 0 数据）。
    因此：①已同步到基准的股票直接跳过不发请求；②无数据的排最前、滞后越久越前；
    ③每晚限量 quota 只（默认 DAILY_STOCK_QUOTA），分批推进。
    ★ 2026-09-13：近 7 天评分上榜股插队到最前（rank_priority）——排行榜 T+5
      绩效轨道依赖上榜股 5 日内日线就绪，普通排队可能让整批快照日缺席。
      quota=None 时不限量（一次性补历史用，见 backfill_lagging）。
    """
    global _TARGET_DATE, _STALE_COUNT
    stats = {"codes": 0, "rows": 0}

    # ① 先回填基准指数池（★ 2026-09-29 P0：沪深300 → +中证500/中证1000，
    #    基准错配修复的数据底座；主基准仍是 sh000300），据此判断"应同步到哪天"。
    #    指数各 ~750 行、共 3 次请求，且在个股**配额逻辑之前** ⇒ 不占 DAILY_STOCK_QUOTA。
    for _code, _name in INDEX_BENCHMARKS:
        stats["codes"] += 1
        stats["rows"] += backfill(_code, _name, quiet=True)

    # 基准日期：个股/ETF 应同步到该日期（★ 仍取 sh000300：主基准地位不变）
    benchmark = (db.fetch_one(
        "SELECT MAX(date) AS d FROM backtest_prices WHERE code='sh000300'") or {}).get("d")
    stats["benchmark"] = benchmark
    # ★ 2026-10-20：STALE 判定基准（个股/ETF 都应同步到这一天）+ 计数清零
    _TARGET_DATE = str(benchmark)[:10] if benchmark else None
    _STALE_COUNT = 0

    # ② ETF 优先队列：无数据/滞后的排最前优先补，已同步的直接跳过（不发请求）
    #    此前按字典顺序全量请求 28 只：新加标的排在池尾，限流/配额下长期 0 数据
    #    （农业ETF/养殖ETF 案例），已同步的也白占请求额度。
    etf_pending, etf_skipped = [], 0
    for name, code in HOLDINGS_MAP.items():
        latest = (db.fetch_one(
            "SELECT MAX(date) AS d FROM backtest_prices WHERE code = %s", (code,))
            or {}).get("d")
        if latest and benchmark and latest >= benchmark:
            etf_skipped += 1
            continue
        etf_pending.append((name, code, latest or ""))
    etf_pending.sort(key=lambda x: x[2])   # ""（无数据）排最前，滞后越久越靠前
    stats["etf_skipped"] = etf_skipped
    stats["etf_pending"] = len(etf_pending)
    for name, code, _ in etf_pending:
        stats["codes"] += 1
        stats["rows"] += backfill(code, name, quiet=True)

    # ETF 滞后检测：ETF 是宏观回测/信号跟踪的数据底座，此前曾全部静默停在
    # 08-24 四个交易日无人发现（战法个股有 missing 检测，ETF 池没有）→ 补上
    stats["etf_missing"] = []
    if benchmark:
        for name, code in HOLDINGS_MAP.items():
            latest = (db.fetch_one(
                "SELECT MAX(date) AS d FROM backtest_prices WHERE code = %s", (code,))
                or {}).get("d")
            if not latest or latest < benchmark:
                stats["etf_missing"].append(f"{name}({code})停于{latest or '无数据'}")

    stock_items = _collect_strategy_codes()
    # ★ 2026-09-18（回测数据体检发现）：**并入「已入库的全部代码」**。
    #   `_collect_strategy_codes` 只取「战法信号 + 近 30 天上榜股」，于是**股票一旦
    #   掉出榜单就永久停更**：实测 73 只漏回填中 **70 只不在池里**（601012 停 08-21、
    #   000027 停 09-11 …）。它们不是停牌（源上明明有数据），而是再也没被轮到 ——
    #   而历史断档会**静默污染回测/撮合**。
    #   已入库的代码必须继续维护（成本只在"确实落后"时才产生，稳态下几乎为零）。
    _known = {r["code"]: (r["name"] or "") for r in db.fetch(
        "SELECT code, MAX(name) AS name FROM backtest_prices GROUP BY code") or []}
    _have = {c for c, _ in stock_items}
    _added = sorted(set(_known) - _have)
    for _c in _added:
        stock_items.append((_c, _known[_c]))
    stats["known_added"] = len(_added)
    stats["stock_pool"] = len(stock_items)
    codes = [c for c, _ in stock_items]
    name_of = dict(stock_items)
    latest_map = _latest_date_map(codes)

    # ★★ 2026-10-27：**zzshare 按天快速通道**（1 天 1 请求拿全市场）
    #   先补最近 5 个交易日，再算「谁还缺」——逐只链路只处理它补不到的
    #   （窗口内有除权的票 / zzshare 不可用 / 池外代码）。
    #   口径已实测（scripts/check_zzshare_qfq.py：close 0.00% 一致、volume 差 100 倍已换算）；
    #   写库走 `save_prices(replace=False)` ⇒ **只补缺失日期，绝不动已有历史**。
    #   fail-open：任何异常都退回纯逐只，不阻断日批。
    try:
        from app.backtest import zz_daily
        _zz = zz_daily.fill_missing(stock_items, benchmark, days=5)
        stats["zz_ok"] = _zz.get("ok")
        stats["zz_days"] = _zz.get("days")
        stats["zz_rows"] = _zz.get("rows")
        stats["zz_codes"] = _zz.get("codes_filled")
        stats["zz_exright_skipped"] = _zz.get("exright_skipped")
        if _zz.get("rows"):
            stats["rows"] += _zz["rows"]
            latest_map = _latest_date_map(codes)      # 补完重查：逐只只跑剩下的
            print(f"  [zz] 按天通道补 {_zz['codes_filled']} 只 / {_zz['rows']} 行"
                  f"（除权跳过 {_zz.get('exright_skipped')} 只 ⇒ 交回逐只）")
    except Exception as e:
        stats["zz_ok"] = False
        print(f"  [WARN] zzshare 快速通道不可用（回退逐只）: {str(e)[:100]}")

    # ①+② 优先队列：跳过已同步的，无数据排最前；近 7 天上榜股插队最优先
    rank_codes = _collect_rank_codes(7)
    pending, skipped = [], 0
    for c in codes:
        latest = latest_map.get(c)
        if latest and benchmark and latest >= benchmark:
            skipped += 1
            continue
        pending.append((c, name_of.get(c) or c, latest or ""))
    # 排序：上榜股(0)优先于普通股(1)，段内 ""（无数据）最前、滞后越久越靠前
    pending.sort(key=lambda x: (0 if x[0] in rank_codes else 1, x[2]))
    stats["stock_skipped"] = skipped
    stats["stock_pending"] = len(pending)
    stats["rank_priority"] = len([c for c in rank_codes
                                  if any(p[0] == c for p in pending)])

    # ③ 分两段推进（★★ 2026-10-27）：
    #   近 5 日缺口 / 从无数据 ⇒ **必补**（不占配额，回测刚需，今晚必须齐）；
    #   其余老缺口 ⇒ 按 quota 限量（默认 150），逐日追平。
    #   旧行为是 `pending[:quota]` 一刀切：配额被最旧缺口占满，当日数据反而补不上。
    fresh, rest = _split_fresh(pending, benchmark)
    # ★★ 2026-11-04（用户："拆回填任务，别让老缺口阻塞"）：
    #   原先把 fresh + rest[:150] 放**同一个循环** ⇒ 老缺口的失败重试把整个任务拖到
    #   实测 **3440 秒（57 分钟）**，而它排在日批 **[1/49]** —— 后面 48 个任务全被堵着。
    #   现在按 phase 分段：
    #     · "fresh"：只补近 5 日缺口（当日刚需，快）→ 排在 [1]
    #     · "rest" ：只补老缺口（慢、可延后）→ 单独一个任务，**排到日批最后**
    #     · "all"  ：原行为（单步手动跑用）
    #   ⚠️ fresh 段**不吃配额**（quota 只作用于 rest），与 2026-10-27 的语义一致。
    if phase == "fresh":
        batch = fresh
    elif phase == "rest":
        batch = (rest if quota is None else rest[:quota])
    else:
        batch = fresh + (rest if quota is None else rest[:quota])
    stats["stock_fresh"] = len(fresh)
    stats["stock_rest"] = len(rest)
    stats["phase"] = phase
    stats["stock_quota"] = quota if quota is not None else "unlimited"
    _run_batch_guarded(batch, phase, stats)

    # 缺失检测：回填后重新取最新日期，仍落后基准的进告警清单
    stats["stock_missing"] = []
    if benchmark:
        after_map = _latest_date_map([c for c, _, _ in pending])
        for c, name, _ in pending:
            latest = after_map.get(c)
            if not latest or latest < benchmark:
                stats["stock_missing"].append(f"{c}({name})")
    stats["stale"] = _STALE_COUNT
    stats["stock_missing_n"] = len(stats.get("stock_missing") or [])
    # ★★ 2026-10-27（用户："正常的无需打印，只打印异常的"）：
    #   原实现 `print(f"...: {stats}")` 会把 904 只 stock_missing 整串刷屏
    #   （实测单次 600+ 行，日志一滚就把真正的异常冲掉）。
    #   现在：只打一行摘要；**有缺口才**列明细（各取前 20 条 + 总数）。
    _miss = stats.get("stock_missing") or []
    _etf_miss = stats.get("etf_missing") or []
    _zz_txt = (f"｜zz按天 {stats.get('zz_codes')} 只/{stats.get('zz_rows')} 行"
               f"（除权跳过 {stats.get('zz_exright_skipped')}）"
               if stats.get("zz_ok") else "｜zz按天 不可用")
    # ★ 2026-11-06：主动中止时写"中止"而不是"完成"——否则日志看起来像补完了，
    #   实际还有几百只没轮（这正是上次"补 9 只却报完成"的误导来源）。
    _ab = stats.get("aborted") or ""
    print(f"[backfill_daily] {'中止' if _ab else '完成'}: {stats['codes']} 只 / {stats['rows']} 行"
          f"（基准 {stats.get('benchmark')}｜必补 {stats.get('stock_fresh')}"
          f" / 老缺口 {stats.get('stock_rest')}｜本轮排队 {len(batch)}"
          f"｜实际 {stats.get('stock_done')}"
          f"{_zz_txt}｜ETF 缺 {len(_etf_miss)}｜STALE {stats.get('stale')}）")
    if _etf_miss:
        print(f"  [WARN] ETF 缺失 {len(_etf_miss)}: " + "、".join(_etf_miss[:20])
              + (" …" if len(_etf_miss) > 20 else ""))
    if _miss:
        print(f"  [WARN] 个股滞后 {len(_miss)}（配额内未轮到，次日继续推进）: "
              + "、".join(_miss[:20]) + (" …" if len(_miss) > 20 else ""))
    _TARGET_DATE = None
    return stats


def _run_batch_guarded(batch: list, phase: str, stats: dict) -> None:
    """逐只回填，带**两道止损**：时间预算 + 连续 STALE 熔断。

    ★★ 2026-11-06（日批实测：被框架按 1800s 杀死）：
      单只失败约 **32 秒**（东财 15s 超时 → 腾讯 WAF → sleep 2s → 再试 15s），
      而当晚 `必补 484 只`、源本身没有新数据 ⇒ 484 × 32s ≈ 4.3 小时。
      加护栏后最多 `CONSEC_STALE_LIMIT × 32s ≈ 3 分钟`就能判断"源不可用"并退出。

    判据用 `_STALE_COUNT` 的**增量**，而不是 `backfill()` 的返回值：
      返回 0 既可能是"源没数据"(STALE)，也可能是"本来就已同步"(正常)，
      用返回值分不开 —— 拿返回值做熔断会把"全部已同步"误判成"源挂了"。

    ★ 抽成独立函数是为了**可单测**：`backfill()` 可 patch 成假函数，
      不用真发 484 次网络请求、也不用连数据库。
    """
    _budget = BACKFILL_BUDGET_SEC.get(phase, BACKFILL_BUDGET_SEC["fresh"])
    # ⚠️ 用 `monotonic` 而不是 `time.time()`：后者会被系统校时/NTP 跳变影响，
    #    而且 Windows 上精度约 15ms —— 单测里 50 次快速循环会落在同一 tick，
    #    导致"预算已用尽"判断不出来（实测踩过）。
    _deadline = time.monotonic() + _budget
    _consec = 0
    _done = 0
    _aborted = ""
    stats["stock_rows"] = 0
    for code, name, _ in batch:
        if _consec >= CONSEC_STALE_LIMIT:
            _aborted = (f"连续 {_consec} 只 STALE ⇒ 判定数据源不可用，"
                        f"剩余 {len(batch) - _done} 只留待下轮")
            break
        if time.monotonic() > _deadline:
            _aborted = (f"时间预算 {_budget}s 用尽，"
                        f"剩余 {len(batch) - _done} 只留待下轮")
            break
        _before = _STALE_COUNT
        stats["codes"] = stats.get("codes", 0) + 1
        stats["stock_rows"] += backfill(code, name, quiet=True)
        _done += 1
        # 只有"这一只新产生了 STALE"才累加；成功一次就清零（偶发失败不该触发熔断）
        _consec = _consec + 1 if _STALE_COUNT > _before else 0
    stats["stock_done"] = _done
    stats["aborted"] = _aborted
    if _aborted:
        # ⚠️ 必须显式打印：否则"只补了 9 只"看起来像 bug，而实际是主动止损
        print(f"  [STOP] 逐只回填中止：{_aborted}")


def backfill_lagging(quota: int = DAILY_STOCK_QUOTA, phase: str = "all") -> dict:
    """补齐滞后个股：**近 5 日缺口无条件全补**，老缺口按 `quota` 限量。

    ★★ 2026-10-27（实测：日批 2936s / 1029 只全试 / 904 只仍滞后）：
      原实现 `quota=None` 每晚把整个滞后池试一遍——1056 次请求 × 1s 限速 + 东财断连 +
      腾讯 WAF 冷却 ⇒ 49 分钟里大半是失败重试，而且**当日真正需要的近几天数据也被挤在后面**。
      现在分两段：① 从无数据 / 滞后 ≤5 天 ⇒ 必补（快照 T+N、形态扫描、战法撮合的刚需）；
      ② 其余老缺口每天推进 `quota` 只（默认 150），慢慢追平。
      需要一次性追平历史时显式传 `quota=None`。
    """
    print(f"── 滞后个股补齐 [phase={phase}]"
          f"（近 5 日必补 + 老缺口 {quota if quota is not None else '不限'} 只）──")
    return backfill_daily(quota=quota, phase=phase)


def check_signal_coverage(days: int = 3) -> dict:
    """
    检查最新信号的"回测可撮合率"：信号股票在价格库中是否有 ≥ 信号日的价格。
    无价格（missing）→ 信号永远无法撮合；价格早于信号日（stale）→ T+1 开盘无从撮合。
    供回填完成后告警——价格库滞后会令回测静默饿死（08-28→08-31 案例的教训）。
    """
    from datetime import timedelta
    since = (rules.beijing_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = db.fetch(
        "SELECT scan_date, results_json FROM strategy_results "
        "WHERE scan_date >= %s AND count > 0 ORDER BY scan_date DESC LIMIT 5", (since,))
    seen, missing, stale = set(), [], []
    for r in rows or []:
        try:
            items = json.loads(r["results_json"]) or []
        except (json.JSONDecodeError, TypeError):
            continue
        scan_date = r["scan_date"]
        for it in items:
            code = str(it.get("code") or "").strip()
            if len(code) != 6 or code in seen:
                continue
            seen.add(code)
            row = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices WHERE code=%s", (code,))
            d = (row or {}).get("d")
            if not d:
                missing.append(code)
            elif d < scan_date:
                stale.append(f"{code}停于{d}")
    return {"total": len(seen), "missing": missing, "stale": stale}


def rebuild_all_full() -> dict:
    """一次性全量重建：对**已入库的每只**全量重拉并覆盖。

    ★ 用途（2026-09-18）：清除历史遗留的「库与源不一致」（见 `_basis_changed`）。
      只重建**已入库**的代码（未入库的不影响现有回测结果）。
      ⚠️ 必须 `replace=True` —— `save_prices` 默认 `ON CONFLICT DO NOTHING`
      **不会更新已有行**，不传 replace 就等于什么都没做。
      749 只 × 1s 限速 ≈ 13 分钟；幂等，可重复跑。
      跑完请再执行 `python scripts/audit_backtest_data.py` 复检。
    """
    global _EM_FAIL_STREAK
    print("── 全量重建（修复前复权接缝）──")
    rows = db.fetch("SELECT code, MAX(name) AS name FROM backtest_prices "
                    "GROUP BY code ORDER BY code") or []
    total, ok, fail = 0, 0, 0
    for i, r in enumerate(rows, 1):
        code, name = r["code"], (r["name"] or "")
        try:
            full = data.fetch_history(code, start=None)
        except Exception as e:
            full = None
            print(f"  [FAIL] {code} {name} 全量拉取异常: {str(e)[:60]}")
        if not full:
            fail += 1
            print(f"  [FAIL] {code} {name} 全量拉取为空")
        else:
            total += data.save_prices(code, name, full, replace=True)
            ok += 1
        if i % 50 == 0:
            print(f"  ... {i}/{len(rows)}（成功 {ok} / 失败 {fail} / 累计 {total} 行）")
        time.sleep(RATE_LIMIT)
    print(f"重建完成：{ok}/{len(rows)} 只，共写入 {total} 行（失败 {fail}）")
    return {"codes": len(rows), "ok": ok, "fail": fail, "rows": total}


def main():
    parser = argparse.ArgumentParser(description="回测历史数据回填")
    parser.add_argument("--all", action="store_true", help="全部回填")
    parser.add_argument("--etf", action="store_true", help="仅 ETF 池")
    parser.add_argument("--index", action="store_true", help="仅沪深300 基准")
    parser.add_argument("--stocks", action="store_true", help="仅战法个股")
    parser.add_argument("--lagging", action="store_true",
                        help="一次性补齐全部滞后个股（不限配额，换库/迁移后用）")
    parser.add_argument("--rebuild", action="store_true",
                        help="一次性全量重建：对已入库每只全量重拉并覆盖（修库与源不一致）")
    args = parser.parse_args()

    if args.rebuild:
        rebuild_all_full()
        return
    if args.lagging:
        backfill_lagging()
        return
    do_all = args.all or not (args.etf or args.index or args.stocks)
    if do_all or args.etf:
        backfill_etf()
    if do_all or args.index:
        backfill_index()
    if do_all or args.stocks:
        backfill_stocks()


if __name__ == "__main__":
    main()
