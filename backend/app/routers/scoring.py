"""
================================================================================
【文件作用】评分路由（核心业务接口）
================================================================================

注册到 main.py 后，URL 前缀 /api/score：
  GET /api/score/{symbol}           → 单只股票完整评分 ★
  GET /api/score/batch/top          → 评分最高的 N 只（推荐买入）
  GET /api/score/batch/bottom       → 评分最低的 N 只（建议回避）
  GET /api/score/batch/signal       → 按信号筛选（强烈买入/买入/观望/卖出/强烈卖出）

这个文件是"数据层 → 评分引擎 → 接口"的组装层：
  从 tencent.py 拿数据 → 喂给 engine.py 算分 → 包装成 JSON 返回前端
================================================================================
"""

from fastapi import APIRouter, Depends, Query, BackgroundTasks, Body, HTTPException
from app.auth import get_current_user
import asyncio
import math
from functools import partial
import os
import time
from types import SimpleNamespace
from typing import Optional
from app.scoring.engine import ScoreEngine
from app.tencent import get_stock, get_kline, _cache, get_stocks_batch

router = APIRouter()
# 全局单例：评分引擎只创建一次，复用（它内部无状态）
engine = ScoreEngine()

# ── 动态权重：盘后按市场状态切换三维权重（与回测 regime 引擎同源）──
# 调度器每日盘后计算市场状态并缓存（app.backtest.market_regime），评分入口在此
# 按缓存切换引擎权重。权重在盘后锁定当日状态、盘中不变，与「宏观方向分每日锁定」理念一致。
_engine_weights_applied = {"date": None, "state": None}

# ── nb 市组合分排序（2026-09-15）──
# 回测背书（scripts/rate_hike_weight_backtest.py，252 条 nb 快照/持有5日）：
#   现行 nb 权重总分 IC +0.020，top30% 收益 -1.02% 反而 < bottom30% +0.63%
#   （分离 -1.65 → 高分票补跌，排行榜前列在跌的根因）；
#   组合分 rank(基本面)+rank(资金面)-rank(技术面) IC +0.259、分离 +4.32。
# 仅在 neutral_bearish 市况生效（其它市况组合分未验证，保持总分排序）。
# 设 NB_COMPOSITE_RANK=off 回滚为纯总分排序。
NB_COMPOSITE_RANK_ENABLED = os.environ.get("NB_COMPOSITE_RANK", "on").strip() != "off"

_COMPOSITE_DIM_KEYS = ("基本面", "资金面", "技术面")


def _use_composite_rank() -> bool:
    """nb 市 + 开关开启 → 排行榜用组合分排序（否则总分）。"""
    if not NB_COMPOSITE_RANK_ENABLED:
        return False
    try:
        from app.backtest.market_regime import get_regime_cache
        return (get_regime_cache() or {}).get("state") == "neutral_bearish"
    except Exception:
        return False


def _rank_mode() -> str:
    """排行榜口径标签（与排序键同源，供前端决定是否渲染组合分列/banner）。

    ★ 2026-09-16：所有返回路径统一走这里。此前并发防重分支漏返回该字段，
      前端 `d.rank_mode` 取到 undefined → 回落 'total_score' → nb 市下
      「组合分」列会在并发/自动刷新窗口内「时有时无」（市况仍是 nb 也不显示）。
    """
    return "composite" if _use_composite_rank() else "total_score"


def _sort_by_composite(final: list) -> list:
    """候选池内组合分排序：三因子秩归一化后 (基本面+资金面-技术面) 降序。

    缺任一维度的股票排到末尾（用 -1.0 兜底），不参与头部竞争。
    """
    n = len(final)
    if n < 2:
        return final
    ranks = {}
    for k in _COMPOSITE_DIM_KEYS:
        idx_vals = [(i, (final[i].dimensions or {}).get(k)) for i in range(n)
                    if isinstance((final[i].dimensions or {}).get(k), (int, float))]
        order = sorted(idx_vals, key=lambda x: x[1])
        m = len(order)
        r = {}
        for pos, (i, _v) in enumerate(order):
            r[i] = pos / (m - 1) if m > 1 else 0.5
        ranks[k] = r
    scored = []
    for i in range(n):
        f, c, t = ranks["基本面"].get(i), ranks["资金面"].get(i), ranks["技术面"].get(i)
        comp = (f + c - t) / 3.0 if (f is not None and c is not None and t is not None) else -1.0
        scored.append((comp, final[i]))
    scored.sort(key=lambda x: -x[0])
    return [x[1] for x in scored]


def _composite_raw(dims: dict):
    """原始组合分（基本面+资金面-技术面），缺任一维度返回 None（供前端展示）。"""
    try:
        if all(isinstance(dims.get(k), (int, float)) for k in _COMPOSITE_DIM_KEYS):
            return round(dims["基本面"] + dims["资金面"] - dims["技术面"], 2)
    except Exception:
        pass
    return None


def _sync_regime_weights() -> None:
    """读取市场状态缓存，缓存日期变化时切换引擎三维权重（幂等，失败静默回退静态权重）。

    ★ 2026-09-13 P1-4：缓存为空时**先从历史表恢复**——日批（Actions）是独立进程，
      `_REGIME_CACHE` 内存缓存为空；不恢复则 `engine.regime` 恒 None →
      「换手率 nb 钳制」等市况规则在日批全量精算榜里不生效。
    """
    try:
        from app.backtest.market_regime import (get_regime_cache,
                                                restore_regime_cache_from_db)
        cache = get_regime_cache()
        if not cache or not cache.get("date"):
            restore_regime_cache_from_db()
            cache = get_regime_cache() or {}
        if not cache or not cache.get("date"):
            return
        if (_engine_weights_applied.get("date") == cache["date"]
                and _engine_weights_applied.get("state") == cache["state"]):
            return
        engine.set_weights(regime=cache["state"])
        _engine_weights_applied["date"] = cache["date"]
        _engine_weights_applied["state"] = cache["state"]
        # ★ 审查 P1-6：判重 key 由 date 改为 (date, state)——同日 state 变化
        #   （如 force 重算切档）也要重切权重并作废排行缓存。
        # 权重切换后，旧排行缓存作废（下次访问重新精算）
        _rank_result_cache["top"]["data"] = None
        print(f"[scoring] 应用市场状态权重 {cache['date']} {cache['state']}: {cache['weights']}")
    except Exception as e:
        print(f"[scoring] 同步市场状态权重失败: {e}")

# ── 亏损股过滤开关 ──
# True：PE ≤ 0 的股票（亏损/无盈利）不进入「买入推荐榜单」(score_top)。
#       注意：仅在 Top 榜单过滤，Bottom(回避榜) 和按信号筛选不过滤
#       （亏损股本就该出现在回避榜；详情页仍可查评分，只是不推荐买入）。
# 设为 False 即可恢复，无需改其他代码。
EXCLUDE_LOSS_MAKING = True

# ── 股票池质量门槛（与前端/数据包生成脚本一致）──
# 流通市值 > 50 亿、股价 > 3 元（成交额门槛已移除：盘中早盘时段当日成交额未累积到位，会误杀大量股票）
MIN_FLOAT_CAP = 50 * 10000   # 单位：万元（50 亿）
MIN_PRICE = 3.0              # 单位：元


def _pool_quality_filter(stock: dict) -> bool:
    """批量池统一过滤：ST + 流通市值/股价。

    ★★ 2026-10-11（**两次裁决，同日**）—— 上午版曾把"前端 isValidStock"的板块规则
      （剔 688/300/301）并进来，**已撤销**，理由（用户："如果过滤了，是不是不太好"）：
      ① **创业板**：项目主流口径是**保留** —— 战法池 filter_stock_pool 2026-09-06 专门
         裁决"保留创业板与亏损股"、generate_backend_pack 同口径（保留 300/301/302）、
         精算榜实有 185 只 ⇒ 剔掉与三处既有口径相抵（pack 里创业板指标白算）。
      ② **科创板**：快照是"全市场机会发现"口径，**决策简报靠它产出有效信号**
         （"科创板软件/数据类密集上榜——与电子信息主线呼应"，用户实测确认有价值）
         ⇒ 保留。前端本地榜原先因**数据包不覆盖 688** 而天然没有 —— 用户随后拍板
         **K 线包扩容**（generate_backend_pack / generate-kline-pack 均已放开）⇒
         前后端口径就此**完全对齐**；板块归属用 `boardChip` 行内标注。
      ST 过滤保留（全口径一致）；市值/价门槛不变。
      ⚠️ 只用于**批量池**：详情页 score_single 不经过此处。
    """
    name = (stock.get("name") or "").replace(" ", "").upper()
    if name.startswith(("ST", "*ST", "SST")):
        return False
    if (stock.get("float_cap", 0) or 0) < MIN_FLOAT_CAP:
        return False
    if (stock.get("price", 0) or 0) < MIN_PRICE:
        return False
    return True


def _is_stock_code(code: str) -> bool:
    """个股判定：6 位纯数字 + 沪深 A 股号段（0/3/6 开头）。

    ★ 2026-10-11（用户报"观察池出现 sh588000"）—— `mainforce_state` 的宇宙继承自
      `backtest_prices`，而后者含**基准/持仓 ETF**（sh588000 科创50ETF、sh510300 等
      31 个带 sh/sz 前缀的符号）⇒ 主力日批为它们算状态、观察池又按码捞取 ⇒ ETF 混进
      买入闸门（主力阶段/筹码/闸门对 ETF **语义不成立**）。本判定同时排除：
      ① 带前缀符号（shXXXXXX，7 位）；② 基金号段（5/1 开头，588000/159915 等）。
      消费方：观察池 live 重算 + 快照读取（旧快照已含 ETF ⇒ 读取处兜底）。
    """
    return (bool(code) and len(code) == 6 and code.isdigit()
            and code[0] in ("0", "3", "6"))


def _compute_top5_extras(code: str) -> dict:
    """
    为 Top 5 股票单独计算买入时机 + 趋势健康度。
    批量精算时跳过了这两项（避免100只并发拉K线触发WAF）。
    排序确定后单独拉K线计算，此时并发压力小，成功率高。
    如果 K 线已在缓存中（批量精算时拉过），直接复用，无需重新请求。
    """
    # ★★★ 优先读预计算指标数组（零网络 + 零指标计算）
    from app.scoring.indicator_cache import get_cached_technical
    tech = get_cached_technical(code)
    
    if tech is None:
        # 回退到 K 线缓存 + numpy 计算
        from app.scoring.kline_cache import (
            MIN_SCORING_KLINE_COUNT, get_cached_klines)
        klines = get_cached_klines(code)
        # ★ 截断缓存门槛（与 _precise_score_sync 同口径）：短缓存不采信，回退实时
        if klines is not None and len(klines) < MIN_SCORING_KLINE_COUNT:
            klines = None
        if not klines:
            klines = get_kline(code, period="day", count=500)
        if len(klines) >= 30:
            tech = _calc_technical_fast(klines)
    
    if tech and len(tech) >= 30:
        return {
            "buy_point": engine._calc_buy_point(tech),
            "trend_health": engine._calc_trend_health(tech),
        }
    return {"buy_point": {}, "trend_health": {}}


def _precise_score_sync(stock_info: dict, preloaded: Optional[list] = None,
                        fin: Optional[dict] = None) -> dict:
    """
    对单只股票执行「完整评分」的同步实现（与 /api/score/{symbol} 完全一致）。
    用于批量列表的 Top N 精算，保证列表分数 == 详情页分数。

    注意：本函数是同步的（内部 get_kline 是阻塞网络调用）。
    在 _batch_with_precise_top 里通过 asyncio.to_thread 放到线程池并发执行，
    并用 Semaphore 限制并发数，避免压垮腾讯接口。

    输入：stock_info（来自实时缓存的行情 dict）
    返回：与 /api/score/{symbol} 同结构的 dict；若数据不足则回退到简化分。
    """
    code = stock_info.get("code", "")
    name = stock_info.get("name", "")

    # ★★ 2026-10-11（用户："score_single vs batch/top 盘中不同分"）——
    #   **盘中一律不用"预计算指标"**（`preloaded` / `get_cached_technical`）：
    #   它们来自数据包，只到**上一交易日**收盘（无当日 bar），而详情页 `score_single`
    #   盘中用**实时 K 线（含当日半根）** ⇒ 同一只票「榜单分 ≠ 详情分」
    #   （这就是既有认知里的"盘中技术面昨收"，两个待修项实为同一根因）。
    #   盘中改走「缓存 K 线 + 实时行情合成当日 bar」(`kline_cache.append_intraday_bar`)
    #   ⇒ 与详情页**同口径**，且合成本身**零额外网络请求**（只读内存行情，不触发 WAF）。
    #   盘后行为**完全不变**（`preloaded` 照旧，日批/精算榜路径不受影响）。
    _intraday = False
    try:
        from app.tencent import _is_trading_hours
        _intraday = bool(_is_trading_hours())
    except Exception:
        _intraday = False

    # ★★★ 终极快速路径：优先用预加载的指标数组（批量读入，零 DB 往返）
    technical_data = None if _intraday else preloaded

    if technical_data is None and not _intraday:
        # 回退：逐只读预计算指标缓存
        from app.scoring.indicator_cache import get_cached_technical
        technical_data = get_cached_technical(code)

    if technical_data is None:
        # 指标缓存未命中，回退到 K 线缓存 + numpy 计算
        from app.scoring.kline_cache import (
            MIN_SCORING_KLINE_COUNT, get_cached_klines)
        klines = get_cached_klines(code)
        _synth = False
        if _intraday and klines:
            # 盘中：补当日半根 bar，让技术面与详情页同基准（零网络请求）
            from app.scoring.kline_cache import append_intraday_bar
            _n0 = len(klines)
            klines = append_intraday_bar(klines, code)
            _synth = bool(klines) and len(klines) > _n0

        # ★ 截断缓存门槛：战法扫描/撤退提醒的短拉取曾把缓存覆盖成 30 根，
        #   截断数据算出的指标严重失真（KDJ 未收敛/MA60 缺失，000833 实测
        #   技术面 57.3 vs 真值 60.3）→ 不足最小可信根数就回退实时拉全量
        if klines is not None and len(klines) < MIN_SCORING_KLINE_COUNT:
            klines = None
        if not klines:
            klines = get_kline(code, period="day", count=500)
        if len(klines) >= 30:
            technical_data = _calc_technical_fast(klines)
            # ★ 拉取成功的 K 线/指标顺手写回缓存：下次精算直接命中，
            #   避免同一只股票反复实时拉腾讯 K 线（触发 WAF → 技术面0分掉榜）
            # ★★ 2026-10-11（盘中口径对齐的**安全边界**）：含"当日半根"的**合成序列
            #   绝不写回缓存** —— 否则 36h 的 kline_cache 会在盘后把半根 bar 当**真 bar**
            #   采信（`expected_kline_date()` 只看最后一根日期 ⇒ 误判"缓存已到当日"）
            #   ⇒ 静默污染当日/次日所有读取方（战法扫描、日批快照、撤退提醒…）。
            if not _synth:
                try:
                    from app.scoring.kline_cache import save_kline_cache
                    from app.scoring.indicator_cache import (
                        save_indicator_cache, compute_latest_indicators)
                    market_cap = stock_info.get("market_cap", 0) or 0
                    save_kline_cache(code, name, klines, market_cap)
                    _ind = compute_latest_indicators(klines)
                    if _ind:
                        save_indicator_cache(code, name, _ind, len(klines), market_cap)
                except Exception:
                    pass
        else:
            # ★ 数据不足（如腾讯 WAF 冷却导致 K 线拉取失败）：回退简化分兜底。
            #   此前实现用空技术面硬算，技术面 0 分 → 假低分 → 股票被挤出榜单
            #   （如 600508 反复掉榜），docstring 承诺的「数据不足回退简化分」没落地。
            rough = engine._score_from_realtime(code, name, stock_info)
            return {
                "code": code, "name": name,
                "total_score": rough.total_score,
                "signal": rough.signal, "signal_level": rough.signal_level,
                "change_pct": stock_info.get("change_pct", 0),
                "factors_up": rough.factors_up,
                "buy_point": {},
                "trend_health": {},
                "dimensions": {d["name"]: d["score"] for d in rough.dimensions},
                "degraded": True,
            }
    # 组装基本面（与 score_single 一致）
    fundamental = {
        "valuation": {
            "市盈率(动态)": stock_info.get("pe", 0),
            "市净率": stock_info.get("pb", 0),
            "总市值(亿)": round(stock_info.get("market_cap", 0) / 10000, 2),
            "流通市值(亿)": round(stock_info.get("float_cap", 0) / 10000, 2),
        },
        "financial": {"换手率": stock_info.get("turnover_rate", 0)},
    }
    # ★ 成长 / 质量（东财季度财报，见 app/finance.py）
    #   fin 为 None = 该股无财报数据 → 引擎会让对应维度【不参与加权】，
    #   而不是记 0 分（否则"未披露"会被当成"业绩崩盘"而莫名掉榜）。
    if fin:
        fundamental["growth"] = {
            "revenue_yoy": fin.get("revenue_yoy"),
            "profit_yoy": fin.get("profit_yoy"),
        }
        fundamental["quality"] = {
            "roe": fin.get("roe"),
            "debt_ratio": fin.get("debt_ratio"),
            "gross_margin": fin.get("gross_margin"),
        }
    result = engine.score_stock(
        code=code, name=name,
        technical_data=technical_data,
        stock_info=stock_info,
        fundamental=fundamental,
    )
    return {
        "code": result.code, "name": result.name,
        "total_score": result.total_score,
        "signal": result.signal, "signal_level": result.signal_level,
        "change_pct": stock_info.get("change_pct", 0),
        # 买入原因（加分因素），供 Top 50 列表展示。最多 5 个，如「均线多头排列」「量价齐升」
        "factors_up": result.factors_up,
        # 批量模式跳过买入时机计算（避免100只股票同时拉K线触发WAF）
        # Top 5 的 buy_point 会在排序后单独计算
        "buy_point": {},
        # 趋势健康度（5维度诊断：洗盘 vs 真跌）
        "trend_health": result.trend_health,
        # 各维度得分（用于权重优化分析）
        "dimensions": {d["name"]: d["score"] for d in result.dimensions},
    }


async def _batch_with_precise_top(
    stocks: list,
    pick_indices,
    limit: int = 50,
    side: str = "both",
    margin: int = 50,
    extra_codes: Optional[set] = None,
) -> list:
    """
    批量评分的两阶段策略，【保证】返回的每一行都与详情页 /api/score/{symbol}
    评分完全一致（列表分 == 详情分）。

      阶段1：用简化算法对全部股票快速评分排序（几千只，毫秒级）
      阶段2：取候选池（覆盖要展示的范围 + 安全余量），对池内每只用完整算法精算
      最终：只从【精算结果】里取要展示的子集——绝不把简化分混进返回值

    为什么不能混入简化分：简化分（单维度：动量+换手+PE）与完整分（三维度：
    技术40%+资金25%+基本面35%）尺度完全不同，混在一起排序会导致「排行页分数
    ≠ 详情页分数」。所以这里只返回精算过的股票。

    参数：
      stocks:       全量股票列表
      pick_indices: 函数，入参为「精算后并按分排序的 results」，返回要展示的子集
      limit:        要展示的行数（与候选池大小直接相关）
      side:         候选池取哪一段：'top'(头部) / 'bottom'(尾部) / 'both'(头尾都取)
                    top 榜只需头部候选、bottom 榜只需尾部候选，可少算一半；signal 取两端
      margin:       候选池在 limit 之外的安全余量，吸收「精算后排名重排」导致的偏移

    并发策略：Semaphore(5) 限流，配合 KLINE_CACHE（5分钟TTL），兼顾速度与接口压力。
    """
    if not stocks:
        return []

    _sync_regime_weights()  # 盘后按当日市场状态切换引擎权重（幂等）

    # ★ 批量预加载财务数据（提前到阶段1 之前，两阶段共用）：
    #   按评分池的代码过滤（剔除创业板/科创板/ST 后约 1550 只，非全表 6236 只），
    #   1-4 条 SQL + 30 分钟进程缓存。逐只查在远程云库上要 0.5s/只，不可接受。
    #   ★ 必须在阶段1 之前加载：否则会出现"用三维度分数筛选、用五维度分数
    #     展示"的错位 —— 财务优质但技术平平的股票在筛选阶段就被错杀掉榜。
    fin_map = {}
    try:
        from app.finance import get_finance_batch
        all_codes = [s.get("code") for s in stocks if s.get("code")]
        fin_map = await asyncio.to_thread(get_finance_batch, all_codes)
    except Exception as e:
        print(f"财务数据批量预加载失败（成长/质量维度将不参与加权）: {e}")

    # 阶段1：简化评分 + 排序（简化分只用于挑选候选池，绝不直接展示）
    rough = engine.score_batch(stocks, fin_map=fin_map)

    # 阶段2：候选池 = 简化榜头部 / 尾部，覆盖「要展示的范围 + 余量」
    pool_size = limit + margin
    candidate_codes = set()
    if side in ("top", "both"):
        candidate_codes |= {r.code for r in rough[:pool_size]}
    if side in ("bottom", "both") and len(rough) > pool_size:
        candidate_codes |= {r.code for r in rough[-pool_size:]}
    if extra_codes:
        # ★ 2026-09-11（002452 案例）：并入「全量精算榜」的代码。简化分只算
        #   动量/换手/PE，基本面/质量型股票可能排在几百名开外 → 永不进候选池、
        #   永不入榜（002452 简化 61.6/352 名 vs 精算 69.8）。把上一版全量榜的
        #   代码并进来，这些股票盘中也能被重新精算。
        _all = {s.get("code") for s in stocks}
        candidate_codes |= (set(extra_codes) & _all)

    # 候选池的 stock_info 映射
    info_map = {s.get("code"): s for s in stocks}

    # ★★★ 批量预加载指标缓存：一条 SQL 读取全部候选股（1 次 DB 往返，而非 N 次）
    from app.scoring.indicator_cache import get_cached_technical_batch_sql
    try:
        preloaded_map = await asyncio.to_thread(
            get_cached_technical_batch_sql, list(candidate_codes)
        )
    except Exception as e:
        print(f"指标批量预加载失败: {e}")
        preloaded_map = {}

    # （财务数据已在阶段1 之前批量预加载，这里直接复用 fin_map）

    # 限流并发精算：最多 3 个并发（降低对腾讯接口的压力，避免触发WAF）
    # 如果K线数据库缓存已启用，可以提高并发数并跳过延迟
    from app.scoring.kline_cache import get_cache_status
    cache_status = get_cache_status()
    use_db_cache = cache_status.get("total_cached", 0) > 50 or len(preloaded_map) > len(candidate_codes) // 2
    
    sem = asyncio.Semaphore(10 if use_db_cache else 3)  # DB缓存时提高并发

    async def precise_one(code):
        info = info_map.get(code)
        if not info:
            return None
        async with sem:
            try:
                # 传入预加载的指标数组 + 财务数据（命中则零 DB 往返）
                result = await asyncio.to_thread(
                    _precise_score_sync, info, preloaded_map.get(code),
                    fin_map.get(code)
                )
                # 只有使用腾讯API时才需要延迟（DB缓存无需延迟）
                if not use_db_cache:
                    await asyncio.sleep(0.3)  # 避免突发流量触发WAF
                return result
            except Exception as e:
                print(f"精算失败 {code}: {e}")
                return None

    tasks = [precise_one(c) for c in candidate_codes]
    results = await asyncio.gather(*tasks)

    # ★ 只用精算结果构造返回列表，不再混入简化分——这是保证「列表分==详情分」的关键
    final = [
        SimpleNamespace(
            code=r["code"], name=r["name"],
            total_score=r["total_score"],
            signal=r["signal"], signal_level=r["signal_level"],
            change_pct=r.get("change_pct", 0),
            factors_up=r.get("factors_up", []),
            buy_point=r.get("buy_point", {}),
            trend_health=r.get("trend_health", {}),
            dimensions=r.get("dimensions", {}),
            degraded=r.get("degraded", False),
        )
        for r in results if r
    ]
    # ★ nb 市组合分排序（2026-09-15）：neutral_bearish 下总分排序失效（IC≈0、
    #   高分票补跌），改用组合分 rank(基本面)+rank(资金面)-rank(技术面)。
    #   其它市况保持总分排序。开关 NB_COMPOSITE_RANK=off 可回滚。
    if _use_composite_rank():
        final = _sort_by_composite(final)
    else:
        final.sort(key=lambda r: r.total_score, reverse=True)

    # ── Top 5 单独计算买入时机 + 趋势健康度 ──
    # 批量精算时跳过了这两项（避免100只并发拉K线触发WAF）
    # 排序确定后，只对 Top 5 单独拉K线计算，此时并发压力小，成功率高
    top_n_for_extras = 5
    for item in final[:top_n_for_extras]:
        try:
            extras = await asyncio.to_thread(_compute_top5_extras, item.code)
            item.buy_point = extras["buy_point"]
            # 仅当批量精算时 trend_health 为空才覆盖（避免重复计算）
            if not getattr(item, 'trend_health', None):
                item.trend_health = extras["trend_health"]
        except Exception as e:
            print(f"Top5 extras 计算失败 {item.code}: {e}")

    return pick_indices(final)


@router.get("/batch-prices")
def batch_prices(codes: str = Query(..., description="逗号分隔的股票代码"),
                 cached: int = Query(0, ge=0, le=1,
                                     description="1=只读后端行情内存缓存（零上游请求）")):
    """
    批量获取股票当前价格（用于前端快照/胜率回查/选股台盘中刷新）。

    - `cached=0`（默认，老行为）：**直连腾讯**取最新，返回 `[{code,name,price,change_pct}]`
      —— 每次调用都是一次外部请求，高频轮询会撞 WAF（项目有前车之鉴）⇒ 新代码优先用 1。
    - `cached=1`（★ 2026-10-26）：只读调度器维护的**全市场内存缓存**
      （`stock_cache_refresh_loop` 每 ~120s 刷新），**上游请求 = 0**；返回
      `{ok, cached, rows:[…], as_of, data_ts, data_date, from_snapshot, age_sec, n}`。

    ★ 为什么 `cached=1` 单独一种返回结构（对象而非数组）：必须把**行情时刻/是否快照**
      一起给前端 —— 休市日缓存里是**上一交易日收盘快照**（`from_snapshot=true`），
      直接当"今日现价"渲染就是谎报（本项目踩过 09-24 快照事故）。
    """
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        return ({"ok": True, "cached": True, "rows": [], "n": 0} if cached else [])

    if cached:
        from app.tencent import get_stocks_batch_cached, cache_meta
        m = get_stocks_batch_cached(code_list)
        meta = cache_meta()
        rows = []
        for c in code_list:
            s = m.get(c)
            if not s:
                continue
            rows.append({
                "code": c,
                "name": s.get("name", ""),
                "price": s.get("price", 0),
                "change_pct": s.get("change_pct", 0),
                # ★ 2026-11-08（盯盘计划 G2）：量比/换手/成交额随行返回——字段快照已解析
                #   （tencent.py:454 等），自选/持仓表加列零新增请求
                "volume_ratio": s.get("volume_ratio"),
                "turnover_rate": s.get("turnover_rate"),
                "amount_wan": s.get("amount_wan"),
            })
        as_of = ""
        if meta.get("data_ts"):
            try:
                from datetime import datetime, timedelta, timezone
                as_of = datetime.fromtimestamp(
                    float(meta["data_ts"]),
                    timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
            except (TypeError, ValueError, OSError):
                as_of = ""
        return {"ok": True, "cached": True, "rows": rows, "as_of": as_of, **meta}

    stocks = get_stocks_batch(code_list)
    return [{
        "code": s.get("code", c),
        "name": s.get("name", ""),
        "price": s.get("price", 0),
        "change_pct": s.get("change_pct", 0),
    } for c, s in zip(code_list, stocks)]


_bt_cache = {}          # {(top_n, days, periods): (ts, result)} 回测结果缓存
_BT_CACHE_TTL = 1800    # 30 分钟：计算量大（每日×每只重算指标），同参数直接复用


@router.get("/backtest")
async def backtest(
    top_n: int = Query(default=10, ge=5, le=30),
    days: int = Query(default=60, ge=20, le=120),
    hold_periods: str = Query(default="1,3,5,10"),
):
    """
    历史回测：用过去 N 天的技术面评分模拟选股，计算持有 M 天后的收益。
    仅基于技术面（40%权重），不含基本面（历史数据不可得）。
    返回：各持有期的胜率、平均收益、总回测天数。
    """
    periods = [int(p) for p in hold_periods.split(",") if p.strip().isdigit()]
    if not periods:
        periods = [1, 3, 5, 10]

    # 同参数直接复用结果：小算力环境下单次计算要几十秒，避免每次点击重算
    _key = (top_n, days, tuple(periods))
    _c = _bt_cache.get(_key)
    if _c and time.time() - _c[0] < _BT_CACHE_TTL:
        cached = dict(_c[1])
        cached["cached"] = True
        return cached

    # 回测池：优先用内存实时行情（按市值取前 100）；服务重启/休眠后内存缓存为空时
    # 从 DB K线缓存兜底取池，避免直接报"行情数据未就绪"
    stocks = list(_cache.get("stocks", {}).values())
    if len(stocks) >= 20:
        stocks.sort(key=lambda s: s.get("market_cap", 0) or 0, reverse=True)
        pool_codes = [s["code"] for s in stocks[:100]]
    else:
        from app.scoring.kline_cache import get_cache_codes
        pool_codes = get_cache_codes(100)
    if len(pool_codes) < 20:
        return {"error": "行情数据未就绪，请稍后再试"}

    # K线：优先读 DB 缓存（批量一次，快且不触发WAF），未命中的才实时拉取
    from app.scoring.kline_cache import get_cached_klines_batch
    klines_map = {c: kl for c, kl in get_cached_klines_batch(pool_codes).items()
                  if len(kl) >= 30}
    miss = [c for c in pool_codes if c not in klines_map]

    if miss:
        # 并发拉取（限制 3 并发 + 请求间隔，避免触发WAF）
        sem = asyncio.Semaphore(3)

        async def fetch_kline(code):
            async with sem:
                try:
                    result = await asyncio.to_thread(get_kline, code, "day", 500)
                    await asyncio.sleep(0.3)  # 请求间隔，降低WAF风险
                    return result
                except Exception:
                    return None

        results = await asyncio.gather(*[fetch_kline(c) for c in miss])
        for code, kl in zip(miss, results):
            if kl and len(kl) >= 30:
                klines_map[code] = kl

    codes = list(klines_map.keys())
    if len(codes) < 10:
        return {"error": "有效K线数据不足，请稍后再试"}

    # 确定回测窗口
    # ★ 不能直接对全部股票取最短K线：一只新股/一条被截断的短缓存就会把
    #   min_len 拖到阈值以下，整体误报"历史数据不足"（前端本地回测已修过同款坑）。
    #   先剔除长度不足的股票，再对剩余样本取最短。
    need = 30 + max(periods) + 35
    usable = [c for c in codes if len(klines_map[c]) >= need]
    if len(usable) < 10:
        return {"error": f"历史数据不足以完成回测（K线超过 {need} 根的股票只有 {len(usable)} 只）"}
    min_len = min(len(klines_map[c]) for c in usable)
    bt_days = min(days, min_len - max(periods) - 35)  # 30 指标预热 + 前瞻天数
    if bt_days < 10:
        return {"error": "历史数据不足以完成回测"}
    start_idx = min_len - bt_days - max(periods)

    # 逐日回测
    period_stats = {p: {"wins": 0, "total_return": 0.0, "count": 0, "returns": []}
                    for p in periods}
    daily_records = []

    # 指标序列每只只算一次、按日切片评分——与逐日重算数学等价
    # （MA/MACD/RSI/KDJ/BOLL 均为递推/前缀指标，第 i 天只依赖 i 之前的数据，无未来函数），
    # 但免去 30 天 × 97 只的全量重算（纯 Python 需数分钟，前端请求 120s 会超时）
    tech_map = {code: (_calc_technical(klines_map[code])
                       if len(klines_map[code]) >= 30 else klines_map[code])
                for code in usable}

    for day_offset in range(bt_days):
        idx = start_idx + day_offset
        day_scores = []

        for code in usable:
            tech = tech_map[code]
            if idx >= len(tech) - 1:
                continue
            hist = tech[:idx + 1]
            if len(hist) < 30:
                continue
            # 仅技术面评分（回测无基本面数据）
            dim = engine._score_technical(hist)
            day_scores.append({"code": code, "score": dim.score})

        if len(day_scores) < top_n:
            continue

        day_scores.sort(key=lambda x: x["score"], reverse=True)
        top = day_scores[:top_n]

        # 计算各持有期收益
        day_result = {"day": day_offset, "stocks": []}
        for stock in top:
            code = stock["code"]
            kl = klines_map[code]
            buy_price = kl[idx]["close"]
            entry = {"code": code, "score": stock["score"], "price": buy_price}

            for p in periods:
                fwd_idx = idx + p
                if fwd_idx < len(kl):
                    sell_price = kl[fwd_idx]["close"]
                    ret = round((sell_price - buy_price) / buy_price * 100, 2)
                    entry[f"r{p}"] = ret
                    period_stats[p]["returns"].append(ret)
                    period_stats[p]["count"] += 1
                    period_stats[p]["total_return"] += ret
                    if ret > 0:
                        period_stats[p]["wins"] += 1

            day_result["stocks"].append(entry)
        daily_records.append(day_result)

    # 汇总统计
    summary = {}
    for p in periods:
        s = period_stats[p]
        if s["count"] > 0:
            summary[p] = {
                "win_rate": round(s["wins"] / s["count"] * 100),
                "avg_return": round(s["total_return"] / s["count"], 2),
                "total": s["count"],
            }
        else:
            summary[p] = {"win_rate": 0, "avg_return": 0, "total": 0}

    result = {
        "summary": summary,
        "backtest_days": bt_days,
        "stock_pool_size": len(codes),
        "top_n": top_n,
        "periods": periods,
        "cached": False,
    }
    _bt_cache[_key] = (time.time(), result)
    return result


@router.get("/rank-history/{code}")
def rank_history(code: str, days: int = Query(default=30, ge=7, le=90)):
    """单股历史评分 vs 价格 + 未来5日收益（评分有效性个股级验证）。
    ★ 同步 DB 查询（跨区 RTT），必须跑线程池，不能占事件循环。"""
    from app.scoring.ranking_history import get_rank_history
    return get_rank_history(code, days=days)


# 分桶胜率统计缓存（计算涉及批量价格加载，10 分钟复用）
_bucket_cache = {"ts": 0.0, "data": None, "key": None}
_BUCKET_CACHE_TTL = 600


@router.get("/weight-preset")
def weight_preset():
    """当前生效的评分权重方案（**用于确认 `SCORE_WEIGHT_PRESET` 有没有生效**）。

    【为什么需要这个接口】
      权重试跑开关是环境变量，改 `backend/.env` + 重启才生效。
      "重启了但改的是别的文件"、"env 没被读到"这类问题**没有出口可查**——
      用户只能靠观察榜单分数变化去猜。
      本接口把 `preset` / `state` / 实际权重一次返回，一眼就能确认。

    返回：
      `preset`  空字符串 = 用内置默认表（未启用试跑）
      `state`   当前市况
      `weights` 实际生效的五维权重
    """
    from app.backtest.market_regime import active_weight_preset, get_regime_weights
    from app.scoring.decay import resolve_weights

    preset = active_weight_preset()
    try:
        state, weights = resolve_weights()
    except Exception as e:
        # 吞异常必须可见（GUARDRAILS #11）
        print(f"[score] resolve_weights failed: {str(e)[:80]}")
        state, weights = None, None

    # `resolve_weights` 取不到时退回状态无关的默认表，保证接口永远有值
    if not weights:
        weights = get_regime_weights(state or "neutral")

    return {
        "preset": preset,
        "preset_active": bool(preset),
        "state": state,
        "weights": {k: round(float(v), 4) for k, v in (weights or {}).items()},
        "note": ("未启用试跑（用内置默认表）" if not preset
                 else "试跑已生效：%s" % preset),
    }


@router.get("/bucket-stats")
def bucket_stats(days: int = Query(default=120, ge=30, le=365)):
    """
    评分分桶 × 持有期胜率统计（全局验证"评分越高，未来收益越好吗"）。

    数据源：ranking_history 每日 Top50 快照 + kline_cache/backtest_prices 价格序列。
    输出：每个评分桶（90-100/80-90/70-80/60-70/<60）持有 1/5/10 个交易日后的
    胜率、平均收益、中位数收益（全部记录 + 仅买入信号两套口径）+ baseline 对照。
    """
    import time as _time
    now = _time.time()
    # ★ 2026-10-24（BK-10）：缓存键必须含 days——旧实现单槽无键，改 days 参数
    #   返回的是上一参数的旧缓存（口径漂移）
    key = "days=%s" % days
    if (_bucket_cache["data"] is not None and _bucket_cache["key"] == key
            and now - _bucket_cache["ts"] < _BUCKET_CACHE_TTL):
        data = dict(_bucket_cache["data"])
        data["cached"] = True
        return data
    from app.scoring.ranking_history import get_bucket_stats
    result = get_bucket_stats(days=days)
    result["cached"] = False
    _bucket_cache["ts"] = now
    _bucket_cache["data"] = result
    _bucket_cache["key"] = key
    return result


# 组合因子前瞻统计缓存（复用 bucket-stats 模式：批量价格加载较重，10 分钟复用）
_composite_cache = {"ts": 0.0, "data": None, "key": None}


@router.get("/composite-stats")
def composite_stats(days: int = Query(default=90, ge=30, le=365),
                    horizon: int = Query(default=5, ge=1, le=20)):
    """组合因子前瞻统计（2026-09-13 v1 对照实验）。

    背景：引擎体检发现 total_score IC≈0（排序失效），组合因子
    rank(基本面)+rank(资金面)-rank(技术面) in-sample IC=+0.195。
    本接口是**前瞻对照实验**：组合分 vs 总分在同样本上按 30/40/30 分位
    对照固定 T+horizon 收益，每天现算随快照积累自动扩样。
    组合分前瞻持续优于总分 → 才谈进选股链路；否则丢弃，零沉没成本。
    附带当日快照的组合分 Top15（展示用）。
    """
    import time as _time
    now = _time.time()
    # ★ 2026-10-24（BK-10）：缓存键含 days/horizon（同 bucket_stats 的单槽无键问题）
    key = "days=%s,horizon=%s" % (days, horizon)
    if (_composite_cache["data"] is not None and _composite_cache["key"] == key
            and now - _composite_cache["ts"] < _BUCKET_CACHE_TTL):
        data = dict(_composite_cache["data"])
        data["cached"] = True
        return data
    from app.scoring.ranking_history import get_composite_stats
    result = get_composite_stats(days=days, horizon=horizon)
    result["cached"] = False
    _composite_cache["ts"] = now
    _composite_cache["data"] = result
    _composite_cache["key"] = key
    return result


@router.get("/snapshots")
def score_snapshots(days: int = Query(default=30, ge=1, le=90)):
    """最近 N 天评分排行快照（含维度分/快照价/现价收益），供前端「胜率回查」面板。
    数据由调度器每天盘后自动落库（ranking_history），也可前端手动保存触发。"""
    from app.scoring.ranking_history import get_daily_rankings
    return {"data": get_daily_rankings(days)}


@router.post("/snapshots/capture")
async def capture_score_snapshot(_user: dict = Depends(get_current_user)):
    """立即记录当日 Top 50 快照（含维度分+快照价格）到 ranking_history，同日幂等覆盖。
    日常由调度器每天 15:15 自动执行；此接口供前端「保存快照」按钮手动触发。"""
    from datetime import datetime as _dt, timezone as _tz
    from app.scoring.ranking_history import _is_trading_date
    if not _is_trading_date(_dt.now(_tz(_dt.timedelta(hours=8)))):
        # 周末/节假日明确报错（而非 recorded=0），前端收到 error 不会回落本地兜底
        return {"error": "今日非A股交易日（周末/节假日休市），无需保存快照"}
    result = await score_top(limit=50)
    data = result.get("data") or []
    if not data:
        return {"error": "评分数据未就绪（行情缓存加载中），请稍后再试"}
    from app.scoring.ranking_history import record_daily_ranking
    from app.tencent import _cache as _t_cache
    stocks_map = _t_cache.get("stocks", {})
    stocks = [
        {"code": r["code"], "name": r["name"], "total_score": r["total_score"],
         "signal": r["signal"], "rank": i + 1,
         "dimensions": r.get("dimensions") or {},
         "price": (stocks_map.get(r["code"]) or {}).get("price") or 0,
         # ★ 2026-09-11：这条路径（前端保存快照/自动保存）此前漏写主力行为标签，
         #   而它每天 15:10 先写、日批晚间再 replace_day 覆盖 —— 一旦日批中断，
         #   当天快照就是无标签版本 → BucketStats 的吸筹/出货分桶恒为空（实测
         #   850 行 mainforce_signal 全 NULL）。补齐后与日批口径一致。
         # ★ 2026-09-13 体检报告发现 09-11 修复未生效：键名传了 "mainforce_signal"，
         #   但 record_daily_ranking 读的是 "mainforce"（兼容 dict/扁平字符串）→
         #   静默丢弃。改传原始 mainforce dict，由 record 端统一解析。09-04/07/09
         #   三天有标签是当时日批中断、前端旧路径写入了带标签版本的残留。
         "mainforce": r.get("mainforce")}
        for i, r in enumerate(data)
    ]
    # 手动保存 = 当日权威快照：清空当天已有记录再写入，保证每日固定 Top50
    count = record_daily_ranking(stocks, replace_day=True)
    today = _dt.now(_tz(_dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    return {"recorded": count, "date": today, "total": len(data)}


@router.get("/industry-dist")
def score_industry_dist():
    """行业指标分布 + code→行业映射（**供前端本地评分对齐分位逻辑**）。

    ★★ 2026-11-16（用户："评分排行榜的后端计算和前端本地计算差很大"）实测：

        工商银行  资产负债率：后端 **75.0**  vs  前端 **26.95**
        三一重工  毛利率：    后端 **52.3**  vs  前端 **64.79**
        （其余 all 维度完全相同）

      根因：后端 `_score_quality` / `_score_pe` / `_score_pb` 都是
      **行业内分位优先**（外加金融行业特判），而前端只有**绝对曲线**
      ⇒ 同一只票两边系统性漂移，权重越高、行业越特殊，差得越多。

      「把同样的分布发给前端」是唯一能让两边**逐项一致**的做法：
      阈值写死两份必然再漂，而分位依赖的是**当期全市场数据**，只能下发。

    【体积】实测约 300~500 KB（33251 个数值 + 5720 条映射）。
       ⇒ 前端只在**本地计算模式**下拉一次并按日期缓存，不要每次进页面都拉。
       ⚠️ `dist.pe` / `dist.pb` 依赖实时行情缓存，**服务刚重启时为空**
          （此时后端自己也降级到绝对曲线，两边反而一致）——
          所以前端必须**容忍空分布**（空 ⇒ 走绝对曲线）。

    路由位置：必须放在 `/{symbol}` 之前（否则被当成股票代码）。
    """
    from app.scoring.engine import IND_METRICS, ScoreEngine
    try:
        cache = ScoreEngine._industry_dist()
    except Exception as e:
        print(f"[scoring] industry-dist 生成失败: {str(e)[:80]}")
        return {"dist": {}, "code_ind": {}, "code_sub": {}, "metrics": [],
                "error": str(e)[:120]}

    dist = {m: {} for m in IND_METRICS}
    for m in IND_METRICS:
        for bucket, vals in (cache.get("dist", {}).get(m) or {}).items():
            dist[m][bucket] = [round(float(v), 3) for v in vals]
    return {
        "dist": dist,
        "code_ind": dict(cache.get("code_ind") or {}),
        "code_sub": dict(cache.get("code_sub") or {}),
        "metrics": list(IND_METRICS),
        "buckets": {m: len(dist[m]) for m in IND_METRICS},
        "note": "行业分位分布：前端据此复现后端 _industry_pct_score（bisect 左界/长度）",
    }


@router.get("/weights")
def score_weights():
    """
    当前评分引擎生效的维度权重 + 市场状态。

    ★ 前端本地评分引擎需同步该权重（2026-09-03：前端 scoringEngine.js 曾写死
    静态 32/20/18/18/12，而引擎会随 regime 动态切到 27/23/23/17/11 等 →
    同一股票前后端分数系统性漂移）。返回英文键 weights，前端注入 scoreStock。
    """
    _sync_regime_weights()   # 幂等：确保 engine 已切到当前 regime 的权重
    from app.backtest.market_regime import get_regime_cache, get_regime_description
    cache = get_regime_cache()
    state = cache.get("state")
    # ★ 2026-09-18：带上「买入条件就绪」的判据参数 —— 前端本地计算模式要镜像
    #   trade_gate.summarize（评分榜 item.gate），阈值/档位由后端唯一提供，
    #   避免前端硬编码导致口径漂移（同 weights/regime_state 的既有理由）。
    #   取不到时给 None，前端自动隐藏该列（fail-safe，不影响评分）。
    try:
        from app.mainforce.trade_gate import rules as _gate_rules
        gate = _gate_rules()
    except Exception as e:
        print(f"[scoring] gate 判据参数下发失败（前端本地模式将隐藏该列）: {e}")
        gate = None
    return {
        "weights": dict(engine.weights),
        "regime_state": state,
        "regime_date": cache.get("date"),
        "description": (get_regime_description(state) if state
                        else "市场状态未判定（引擎用默认静态权重）"),
        "gate": gate,
    }


@router.post("/weight-advice")
def weight_advice(data: dict):
    """
    权重优化分析：根据历史快照+实际收益，分析各维度预测力，建议权重调整。

    两种模式：
      A. 后端自动模式（推荐，统一后默认）：不传 snapshots，后端从 ranking_history
         每日快照（含维度分+快照价）自动计算收益并分析，无需人工点击验证。
      B. 兼容模式：前端传已验证快照（含 returnPct + dimensions）。
    """
    snapshots = data.get("snapshots") or []
    snapshot_count = len(snapshots)
    if snapshots:
        # B. 兼容模式：前端传入已验证快照
        if len(snapshots) < 3:
            return {"error": "快照数据不足，至少需要 3 天快照才能分析（当前 %d 天）" % len(snapshots)}
        records = []
        for snap in snapshots:
            for s in snap.get("stocks", []):
                if s.get("returnPct") is not None and s.get("dimensions"):
                    records.append(s)
    else:
        # A. 后端自动模式：从每日快照（保存 ≥ 2 天）读取已验证记录
        #    ★ 固定 5 交易日窗口（2026-09-09）：混合窗口被短期反转主导，
        #      会显示"观望胜率反超买入"的假象（1日 39.7% vs 5日 53.6%）
        from app.scoring.ranking_history import get_verified_records
        records = get_verified_records(min_age_days=2, horizon_days=5)
        if records:
            snapshot_count = len({r["date"] for r in records})

    if len(records) < 20:
        hint = ("快照每天盘后自动落库，保存满 2 天即自动参与分析。"
                if not snapshots else
                "继续积累快照并点击「查询当前收益」验证。")
        return {"error": "已验证记录不足（需要至少 20 条，当前 %d 条）。%s" % (len(records), hint)}

    # ── 1. 按信号等级统计胜率 ──
    signal_stats = {}
    for r in records:
        sig = r.get("signal", "观望")
        if sig not in signal_stats:
            signal_stats[sig] = {"wins": 0, "total": 0, "sum_return": 0}
        signal_stats[sig]["total"] += 1
        signal_stats[sig]["sum_return"] += r["returnPct"]
        if r["returnPct"] > 0:
            signal_stats[sig]["wins"] += 1

    signal_analysis = {}
    for sig, s in signal_stats.items():
        if s["total"] > 0:
            signal_analysis[sig] = {
                "count": s["total"],
                "win_rate": round(s["wins"] / s["total"] * 100),
                "avg_return": round(s["sum_return"] / s["total"], 2),
            }

    # ── 2. 按维度分析预测力（维度分与实际收益的相关性）──
    dim_names = ["技术面", "资金面", "基本面"]
    dim_correlation = {}
    for dim in dim_names:
        pairs = []
        for r in records:
            dim_score = r.get("dimensions", {}).get(dim)
            ret = r.get("returnPct")
            if dim_score is not None and ret is not None:
                pairs.append((dim_score, ret))

        if len(pairs) >= 10:
            # 计算皮尔逊相关系数
            n = len(pairs)
            sum_x = sum(p[0] for p in pairs)
            sum_y = sum(p[1] for p in pairs)
            sum_xy = sum(p[0] * p[1] for p in pairs)
            sum_x2 = sum(p[0] ** 2 for p in pairs)
            sum_y2 = sum(p[1] ** 2 for p in pairs)
            denom = math.sqrt((n * sum_x2 - sum_x ** 2) * (n * sum_y2 - sum_y ** 2))
            corr = (n * sum_xy - sum_x * sum_y) / denom if denom > 0 else 0
            dim_correlation[dim] = round(corr, 3)
        else:
            dim_correlation[dim] = None

    # ── 3. 建议权重 ──
    # 当前权重：跟随生产评分实际生效的动态权重（盘后按市场状态切换），而非硬编码默认值
    current_weights = {
        "技术面": round(engine.w_technical, 2),
        "资金面": round(engine.w_capital, 2),
        "基本面": round(engine.w_fundamental, 2),
        "成长": round(getattr(engine, "w_growth", 0), 2),
        "质量": round(getattr(engine, "w_quality", 0), 2),
    }
    suggested_weights = dict(current_weights)  # 默认不变

    # 如果有足够相关性数据，按相关性比例调整
    valid_corrs = {k: v for k, v in dim_correlation.items() if v is not None}
    if len(valid_corrs) >= 2:
        # 将相关性转为正数（取绝对值 + 0.1 保底）
        abs_corrs = {k: abs(v) + 0.1 for k, v in valid_corrs.items()}
        total_corr = sum(abs_corrs.values())
        if total_corr > 0:
            # 按相关性比例分配权重，但与当前权重做加权平均（避免样本少时剧变）
            confidence = min(len(records) / 100, 1.0)  # 样本越多越敢调
            optimal = {k: v / total_corr for k, v in abs_corrs.items()}
            for dim in optimal:
                # 新旧加权平均：70% 当前 + 30% 最优（受置信度调节）
                blended = current_weights.get(dim, 0.33) * (1 - 0.3 * confidence) + optimal[dim] * (0.3 * confidence)
                suggested_weights[dim] = round(blended, 2)
            # 归一化确保总和 = 1
            total_w = sum(suggested_weights.values())
            if total_w > 0:
                suggested_weights = {k: round(v / total_w, 2) for k, v in suggested_weights.items()}

    # ── 4. 生成建议文字 ──
    advice = []
    for dim in dim_names:
        cur = current_weights[dim]
        sug = suggested_weights.get(dim, cur)
        corr = dim_correlation.get(dim)
        if corr is not None and abs(sug - cur) >= 0.03:
            direction = "↑" if sug > cur else "↓"
            advice.append(f"{dim}：当前 {cur:.0%} → 建议 {sug:.0%} {direction}（预测力相关系数 {corr:+.3f}）")
        elif corr is not None:
            advice.append(f"{dim}：当前 {cur:.0%} 合理（相关系数 {corr:+.3f}）")
        else:
            advice.append(f"{dim}：数据不足，暂无法分析")

    return {
        "signal_analysis": signal_analysis,
        "dim_correlation": dim_correlation,
        "current_weights": current_weights,
        "suggested_weights": suggested_weights,
        "advice": advice,
        "sample_size": len(records),
        "snapshot_count": len(snapshots),
        # ★ 收益口径：后端自动模式=固定 5 交易日窗口（信号质量口径）；
        #   前端传快照的兼容模式=快照价→现价（混合窗口，仅供参考）
        "horizon_days": (None if snapshots else 5),
    }


def _rank_context(code: str) -> dict:
    """该股在全量精算榜（ranking_live，每日前 1000）中的最新定位（两次点查，失败返回空）。

    ★ 内部辅助函数（score_single 调用，结果挂 rank_context 字段）——无路由。
      2026-10-25 修复：本函数曾被插在 `@router.get("/{symbol}")` 装饰器与
      score_single 之间，装饰器被抢走 ⇒ `/score/{symbol}` 详情页评分 422
      （code 被当成必填 query 参数）、score_single 无路由。
    """
    from app.database import db
    try:
        row = db.fetch_one(
            "SELECT rank_date, rank_pos, pool_total FROM ranking_live "
            "WHERE code = %s ORDER BY rank_date DESC LIMIT 1", (code,))
        if row:
            return {"covered": True, "rank_pos": row.get("rank_pos"),
                    "pool_total": row.get("pool_total"),
                    "date": str(row.get("rank_date"))[:10]}
        cut = db.fetch_one(
            "SELECT rank_date, total_score FROM ranking_live "
            "ORDER BY rank_date DESC, rank_pos DESC LIMIT 1")
        if cut:
            return {"covered": False, "cutoff_score": cut.get("total_score"),
                    "date": str(cut.get("rank_date"))[:10]}
    except Exception as e:
        # ★ 2026-10-25（卫生门 #11）：辅助信息失败不该中断评分，但要留痕（否则"没定位"永远查不出原因）
        print(f"[scoring] rank_context 查询失败（返回空）: {str(e)[:80]}")
    return {}


@router.get("/{symbol}")
def score_single(symbol: str):
    """
    ★ 单只股票综合评分（最完整的评分，前端"个股详情页"调用）。

    流程：
      1. 拉取实时行情 stock_info
      2. 拉 K线 → 算技术指标 technical_data
      3. 组装基本面 fundamental
      4. 喂给 engine.score_stock() 算综合分
      5. 返回完整评分结果（含三维度明细、加分扣分因素、摘要）

    ★ 2026-09-06：函数体无任何 await 却声明 async，会在事件循环上直接执行
      同步的腾讯拉取/DB 查询/numpy 重算，把整个进程卡死（详情页并发请求
      全部 502 → 前端误报 CORS）。改为普通 def，FastAPI 自动放线程池。

    ⚠️ 本函数是**单段通配路由**（`/{symbol}`）——未注册的单段静态路径会落到这里
      （2026-09-22：观察池 `/score/gate-watch` 就是这么被吞掉的，返回 200+error
      ⇒ 前端不抛错 ⇒ **静默空列表**）。股票代码不含 `-`/`_` ⇒ 命中即说明是
      "端点不存在"，明确 404 让错误尽早暴露，而不是伪装成"股票找不到"。
    """
    if "-" in symbol or "_" in symbol:
        raise HTTPException(status_code=404,
                            detail=f"未知的评分端点: {symbol}（也未注册为股票代码）")
    _sync_regime_weights()  # 盘后按当日市场状态切换引擎权重（幂等）
    # 1. 实时行情
    stock_info = get_stock(symbol)
    if not stock_info:
        return {"error": f"未找到股票 {symbol}"}

    # ★ 资金面第 5 因子（主力 5 日净流入）：与榜单路径（score_top）同源注入。
    #   2026-09-11 排查 002452 发现：榜单注入了 flow5、详情没注入 → 同一只股票
    #   在「详情页」与「榜单」拿到两个资金面分（资金面 4 因子 vs 5 因子）。
    if stock_info.get("flow5_amt") is None:
        try:
            from app.mainforce.state import load_latest as _mf_load
            _m = (_mf_load([symbol]) or {}).get(symbol)
            if _m and _m.get("flow5_amt") is not None:
                stock_info["flow5_amt"] = _m["flow5_amt"]
        except Exception as _e:
            print(f"[score] flow5 注入失败 {symbol}（资金面退回 4 因子）: {_e}")

    # 2. K线 + 技术指标
    # ★ 2026-09-03：详情每次实时拉腾讯 count=500 实测 90s 卡死（腾讯慢/超时），
    #   且失败时降级导致分数与盘后快照不一致（成长/质量等维度表现异常）。
    #   改为：非盘中优先读 kline_cache（读侧含当日 bar 合成与过期校验），
    #   盘中实时拉取优先（腾讯日线含当日半根 bar），失败再兜缓存。
    technical_data = None
    try:
        from app.tencent import _is_trading_hours
        _trading_now = _is_trading_hours()
    except Exception:
        _trading_now = False
    if not _trading_now:
        try:
            from app.scoring.kline_cache import get_cached_klines
            technical_data = get_cached_klines(symbol)
        except Exception:
            pass
    if not technical_data or len(technical_data) < 30:
        technical_data = get_kline(symbol, period="day", count=500)
    if (not technical_data or len(technical_data) < 30) and _trading_now:
        try:
            from app.scoring.kline_cache import append_intraday_bar, get_cached_klines
            technical_data = get_cached_klines(symbol)
            # ★ 2026-10-11：盘中**降级**走缓存时同样补"当日半根"，与榜单/批量精算
            #   口径一致（否则实时拉取恰好失败的那几只票又会与榜单分叉）。
            technical_data = append_intraday_bar(technical_data, symbol)
        except Exception:
            pass
    # 数据足够时，复用技术指标计算逻辑（_calc_technical 在本文件底部）
    # ★ 保留原始 K 线：主力行为叠加（筹码分布）需要 OHLCV，_calc_technical 后只剩指标行
    raw_bars = technical_data if technical_data and len(technical_data) >= 120 else None
    if technical_data and len(technical_data) >= 30:
        # ★ 2026-10-11（同一项修复的第二半）：改用 numpy 版 `_calc_technical_fast`
        #   —— 与**数据包预计算 / 批量精算 `_precise_score_sync` / 日批**同一套实现。
        #   实测两套实现的末根指标有 **≤0.012 的系统性小差**（ma20/ma60/rsi/k/d/j/
        #   boll 都略有不同；8 只 × 746 根样本）⇒ 那是"详情页分 ≠ 榜单分"的**残余来源**：
        #   远小于口径差（那是分数量级），但既然目标是"同一只票同一个分"，就该一致到底。
        #   `_calc_technical`（纯 Python 版）保留给 `stock.py` 的 /technical 图表端点，
        #   那里口径不变、也不参与评分排序。
        technical_data = _calc_technical_fast(technical_data)

    # 3. 基本面（从实时数据提取估值指标）
    fundamental = {
        "valuation": {
            "市盈率(动态)": stock_info.get("pe", 0),
            "市净率": stock_info.get("pb", 0),
            # market_cap 单位万元，÷10000 转亿元
            "总市值(亿)": round(stock_info.get("market_cap", 0) / 10000, 2),
            "流通市值(亿)": round(stock_info.get("float_cap", 0) / 10000, 2),
        },
        "financial": {
            "换手率": stock_info.get("turnover_rate", 0),
        },
    }
    # ★ 成长 / 质量：读本地财报库（东财季度数据，app/finance.py）。
    #   无数据时不写这两个 key → 引擎让对应维度不参与加权（不是记 0 分）。
    try:
        from app.finance import get_finance
        fin = get_finance(symbol)
        if fin:
            fundamental["growth"] = {
                "revenue_yoy": fin.get("revenue_yoy"),
                "profit_yoy": fin.get("profit_yoy"),
            }
            fundamental["quality"] = {
                "roe": fin.get("roe"),
                "debt_ratio": fin.get("debt_ratio"),
                "gross_margin": fin.get("gross_margin"),
            }
    except Exception as e:
        print(f"[score] 财务数据读取失败 {symbol}（成长/质量维度跳过）: {e}")

    # 4. 调用引擎算分
    result = engine.score_stock(
        code=symbol,
        name=stock_info.get("name", ""),
        technical_data=technical_data,
        stock_info=stock_info,
        fundamental=fundamental,
    )

    # 5. 返回（把 dataclass 字段拍平成 dict 给前端）
    # ★ 主力行为叠加：优先日批表（快，且仅当其日期与最新K线一致才算新鲜），
    #   无新鲜记录时用原始 K 线现算（单股 ~100ms）
    mainforce = None
    try:
        from app.mainforce.state import load_latest as _mf_load
        mf = (_mf_load([symbol]) or {}).get(symbol)
        if mf and mf.get("date") == _latest_bar_date(raw_bars):
            mainforce = mf
    except Exception:
        mainforce = None
    if mainforce is None and raw_bars:
        try:
            from app.mainforce.flow import load_flow as _mf_flow
            from app.mainforce.overlay import mainforce_overlay
            fs = None
            fc = stock_info.get("float_cap") or 0
            px = stock_info.get("price") or 0
            if fc > 0 and px > 0:
                fs = fc * 1e4 / px
            mainforce = mainforce_overlay(raw_bars, flow_rows=_mf_flow(symbol),
                                          float_shares=fs)
        except Exception as e:
            print(f"[mainforce] 详情页叠加失败 {symbol}: {e}")

    # 6. ★ 2026-09-17：买入条件就绪摘要（**状态展示**，非买入信号：不改总分、
    #    不参与排序、不新增网络请求）。语义 = "准备好了吗 / 还没到出手时候"，
    #    对应北极星「不猜时点、不抢跑未发生的节奏」。口径见 trade_gate.summarize。
    gate = None
    if mainforce:
        try:
            from app.mainforce.trade_gate import evaluate as _tg_eval
            from app.mainforce.trade_gate import summarize as _tg_sum
            gate = _tg_sum(_tg_eval(symbol, mf=mainforce))
        except Exception as e:
            print(f"[trade_gate] 详情页就绪摘要失败 {symbol}: {e}")

    # ★ 2026-10-10（P1-2）：龙虎榜「候选信号」标签（**纯展示，不进决策链**）。
    #   只查近 10 个自然日的 date/net_buy 两列（小字段，见 lhb.recent_summary 注释）；
    #   无上榜记录 ⇒ None（前端不渲染，不留空壳）。
    lhb = None
    try:
        from app.mainforce.lhb import recent_summary as _lhb_sum
        lhb = _lhb_sum(symbol, days=10) or None
        if lhb and not lhb.get("n"):
            lhb = None
    except Exception as e:
        print(f"[lhb] 详情页上榜汇总失败 {symbol}: {e}")

    return {
        "code": result.code,
        "name": result.name,
        "total_score": result.total_score,
        "signal": result.signal,
        "signal_level": result.signal_level,
        "dimensions": result.dimensions,
        "factors_up": result.factors_up,
        "factors_down": result.factors_down,
        "summary": result.summary,
        "buy_point": result.buy_point,
        "trend_health": result.trend_health,
        "mainforce": mainforce,
        "gate": gate,
        "lhb": lhb,
        # ★ 2026-10-25（B）：精算榜定位——回答"这只股在榜单什么位置/为什么没有快照"。
        #   两次单行点查（该股最新行 + 同日门槛行），零缓存零额外加载。
        "rank_context": _rank_context(symbol),
        # ★ 2026-10-26（H4·用户批注④）：防御属性事实标签（纯展示零决策链）
        #   数据支撑=方案 §7 终裁：阴跌段 vs 典型股 +0.18pt/日(2/3口径显著)、
        #   牛市段 −0.19pt/日(P≤0.01)、当前 vs 沪深300 +0.30pt/日(§1.3)。
        "defensive_attr": ("银行/高股息防御属性：阴跌段历史跑赢典型股 +0.18pt/日；"
                           "牛市段跑输全池 −0.19pt/日（详见评分重构方案 §7）"
                           if "银行" in (result.name or "") else None),
    }


# ★★ 2026-11-01：`rank_context` / `lhb` 的进程级缓存。
#   【为什么必须加】实测 `score_context` **裸查反而要 1.75 秒**（完整评分 1.69 秒），
#   因为这 3 次点查各自要走一次 Supabase 往返（本机实测 **~570ms/次**）。
#   ⇒ **本项目真正的性能瓶颈是"往返次数"，不是"计算量"** ——
#     拆端点本身不省时间，只有砍掉往返才省。
#   这两个字段都是**日频**：`ranking_history` 是日批快照、`lhb_history` 每日盘后落库，
#   同一天内反复查同一只股票毫无意义。缓存 30 分钟（跨日自然失效，不需显式清）。
_CTX_CACHE: dict = {}
_CTX_TTL = 1800


@router.get("/{symbol}/context")
def score_context(symbol: str, name: str = ""):
    """个股评分的**附加上下文**（供"评分已在本地算好"的调用方补齐字段）。

    ★★ 2026-11-01（详情页提速 A 的第二半）：`/score/{symbol}` 一次要做
      `get_stock` + 750 根 K 线 + numpy 指标 + `score_stock`
      （**实测冷 13.2s / 热 1.9~2.7s**），但本地评分
      （`useFrontendScoring.computeLocalScore`，与后端**同一份 `scoreStock` 移植**、
      同一份权重、同一份指标包）已经覆盖了
      `total_score / dimensions / factors_up / factors_down / summary /
       mainforce / trend_health` —— **后端那 2 秒里 99% 是在重算本地已经算过的东西**。
      真正本地拿不到的只有下面这几个**纯点查**字段 ⇒ 单开本端点（约 50ms）。

    返回 `{code, rank_context, lhb, defensive_attr}`：

    ⚠️ **不返回 `gate`**：前端 `scoringEngine.buildGate` 已镜像
      `mainforce.trade_gate.summarize`（源码注释自述"本地镜像"），
      判据由 `/score/weights` 的 `gate` 字段下发 ⇒ 本地就能算，不必多跑后端。

    ⚠️ 路径是**两段**（`/{symbol}/context`）：与单段通配 `/{symbol}` 形状不同，
      天然不冲突（同 `/diag/{symbol}` 的既有理由）。
    """
    import time as _t
    _now = _t.time()
    _hit = _CTX_CACHE.get(symbol)
    if _hit and _now - _hit[0] < _CTX_TTL:
        out = dict(_hit[1])
    else:
        out = {"code": symbol, "rank_context": _rank_context(symbol), "lhb": None}
        try:
            from app.mainforce.lhb import recent_summary as _lhb_sum
            lhb = _lhb_sum(symbol, days=10) or None
            # 与 `score_single` 同口径：无上榜记录返回 None（前端不渲染，不留空壳）
            out["lhb"] = lhb if (lhb and lhb.get("n")) else None
        except Exception as e:
            print(f"[lhb] context 上榜汇总失败 {symbol}: {e}")
        # 防无界增长：本项目进程长期运行，全市场几千只票会撑爆内存。
        # 直接清空是安全做法（缓存只是加速，丢了下次重查）。
        if len(_CTX_CACHE) > 3000:
            _CTX_CACHE.clear()
        _CTX_CACHE[symbol] = (_now, dict(out))
    # ★ `defensive_attr` 依赖调用方传入的 `name`（不同调用方可能传不同串），
    #   不进缓存，每次现算（纯字符串判断，零成本）。
    #   防御属性只依赖股票名（"银行"）；前端已有 name 就传，省一次外呼。
    _name = name or ""
    if not _name:
        try:
            from app.tencent import get_stock
            _name = (get_stock(symbol) or {}).get("name") or ""
        except Exception:
            _name = ""
    out["defensive_attr"] = (
        "银行/高股息防御属性：阴跌段历史跑赢典型股 +0.18pt/日；"
        "牛市段跑输全池 −0.19pt/日（详见评分重构方案 §7）"
        if "银行" in _name else None)
    return out


# ★★ 2026-10-11（P1）：个股「一页纸诊断」—— 把既有结构化事实聚合成可读结论。
#   ⚠️ 路径**必须两段**（`/diag/{symbol}`）：本文件早先注册的 `/{symbol}` 单段通配路由会吞掉
#   单段静态路径（2026-09-22 观察池 `/score/gate-watch` 就被吞成 200 + {"error": "未找到股票"}，
#   前端静默空列表）。两段路径与 `/{symbol}` 形状不同，天然不冲突。
@router.get("/diag/{symbol}")
def score_diag(symbol: str, ai: bool = True, refresh: bool = False):
    """个股一页纸诊断（P1）。

    返回 {code, name, facts[], gaps[], signal_status[], disclaimer,
          narrative, llm, llm_note, generated_at}
      · `facts` **永远返回**（标签 + 值 + **来源** + 数据日期 ⇒ 可追溯）；
      · `narrative` = LLM 对**编号事实**的聚合表述（**不产生新信号**）；LLM 未配置 / 失败 /
        **输出含买卖话术（越界）** ⇒ `null`（`llm_note` 说明原因，页面降级为纯事实）；
      · 只读、不落库、不触发重算；同 (code, 事实指纹) 12h 进程内缓存。
    参数：`ai=false` 只取事实（前端"先渲染事实、AI 按需点按钮"用）；`refresh=true` 绕缓存。
    """
    if "-" in symbol or "_" in symbol:
        raise HTTPException(status_code=404, detail=f"未知端点: {symbol}")
    from app.stock_diagnosis import diagnose
    return diagnose(symbol, use_llm=bool(ai), refresh=bool(refresh))


@router.post("/ask")
def score_ask(payload: dict = Body(...), _user: dict = Depends(get_current_user)):
    """个股「事实问答」（P2）：对**当前标的**的自然语言问询。

    请求体：`{"code": "600000", "q": "现在处于什么阶段？还差什么条件？", "ai": true}`
    返回：`{code,name,question,facts[],gaps[],signal_status[],disclaimer,answer,llm,llm_note}`

    ★ 为什么用 **POST** 而不是 GET：
      ① 问题文本是**用户输入**，GET 会把它写进 URL 与访问日志（隐私）；
      ② POST 不会撞上本文件早先注册的 `@router.get("/{symbol}")` 单段通配路由
         （那条只在 GET 上生效，2026-09-22 观察池被吞的坑同源）。
    ★ 边界（与 `app.stock_diagnosis.ask` 同一处定义）：**只读**（不落库、不改状态、不触发任务）；
      **股票域限定**（只答当前标的事实范围内的问题）；**输入清洗 + 输出侧机械拦截**双保险。
    """
    import re as _re
    code = _re.sub(r"[^0-9a-zA-Z]", "", str((payload or {}).get("code") or ""))[:12]
    if not code:
        raise HTTPException(status_code=400, detail="缺少 code（个股代码）")
    from app.stock_diagnosis import ask
    return ask(code, (payload or {}).get("q") or "",
               use_llm=bool((payload or {}).get("ai", True)))


def _latest_bar_date(bars) -> Optional[str]:
    """原始 K 线最后一根的日期（判断日批表新鲜度）。"""
    try:
        return bars[-1].get("date")
    except (AttributeError, IndexError, TypeError):
        return None


def _record_ranking(result_data: list):
    """后台记录当日排行数据（含维度分+快照价，用于连续上榜天数 + 权重优化分析）。
    仅兜底：当天已有快照（盘后调度器/手动保存）则跳过，避免盘中反复追加导致每日快照膨胀。"""
    try:
        from app.scoring.ranking_history import record_daily_ranking
        from app.tencent import _cache as _t_cache
        stocks_map = _t_cache.get("stocks", {})
        stocks = [
            {"code": r["code"], "name": r["name"], "total_score": r["total_score"], 
             "signal": r["signal"], "rank": i + 1,
             "dimensions": r.get("dimensions") or {},
             "price": (stocks_map.get(r["code"]) or {}).get("price") or 0}
            for i, r in enumerate(result_data)
        ]
        record_daily_ranking(stocks, only_if_empty=True)
    except Exception as e:
        print(f"[ranking] 后台记录排行失败: {e}")


# ★ 排行榜结果短期缓存（防重复计算：多次访问直接返回缓存）
_rank_result_cache = {
    "top": {"data": None, "ts": 0},
    "computing": False,
}
_rank_cache_lock = asyncio.Lock()
_RANK_CACHE_TTL = 180  # 缓存有效期 3 分钟


def _batch_news_scores(codes: list) -> dict:
    """用 7×24 快讯源批量算消息分（1 次全局快讯请求 + 内存过滤，90s 缓存），
    返回 {code: news_score}。仅快讯源（排行榜标注够用），避免逐只拉搜索接口
    拖慢榜单。消息分独立展示，不参与综合评分。"""
    try:
        from app.eastmoney_news import get_global_news
        from app.news_sentiment import score_stock_news
        items = get_global_news()
        by_code = {}
        for it in items:
            for c in it.get("stocks", []):
                by_code.setdefault(c, []).append(it)
        out = {}
        for code in codes:
            its = by_code.get(code, [])
            out[code] = score_stock_news(its).get("score", 0) if its else 0
        return out
    except Exception as e:
        print(f"[scoring] 批量消息分计算失败: {e}")
        return {}


@router.get("/batch/top")
async def score_top(
    limit: int = Query(default=50, ge=10, le=200),   # ge/le 限制取值范围 10~200
    background_tasks: BackgroundTasks = None,
):
    """
    评分最高的 N 只股票（用于“推荐榜单”）。

    两阶段策略：先简化评分排序几千只，再对候选池用完整算法精算，
    保证 Top N 的分数与详情页 /api/score/{symbol} 一致。
    
    性能优化：结果短期缓存 3 分钟，多次访问直接返回缓存，避免重复精算。
    """
    stocks = _cache.get("stocks", {})
    if not stocks:
        # 缓存未就绪 → 后台触发刷新，先返回 loading
        if background_tasks:
            from app.tencent import refresh_all_stocks
            background_tasks.add_task(refresh_all_stocks)
        return {"data": [], "total": 0, "cache_status": "loading"}
    
    # ★★★ 结果短期缓存：3 分钟内直接返回，避免重复精算
    import time as _time
    entry = _rank_result_cache["top"]
    if entry["data"] is not None and _time.time() - entry["ts"] < _RANK_CACHE_TTL:
        cached_data = entry["data"]
        # 若请求的 limit 不同，截取前 limit 只
        sliced = cached_data[:limit]
        return {
            "data": sliced,
            "data_sector": (entry.get("sector_data") or [])[:limit],
            "sector_filter": entry.get("sector_meta"),
            "total": entry.get("total", len(cached_data)),
            "cache_status": "ready",
            "cached": True,
            "cache_age_seconds": int(_time.time() - entry["ts"]),
            "rank_mode": entry.get("rank_mode") or _rank_mode(),
        }
    
    # 防并发重复计算：若已在计算中，直接返回旧缓存（即使过期）
    async with _rank_cache_lock:
        if _rank_result_cache["computing"]:
            # ★ 2026-09-16：此前该分支两个 return 均漏 rank_mode → 前端回落
            #   total_score，nb 市下组合分列在此窗口「闪一下就没了」。
            _rm = entry.get("rank_mode") or _rank_mode()
            if entry["data"]:
                return {"data": entry["data"][:limit],
                        "data_sector": (entry.get("sector_data") or [])[:limit],
                        "sector_filter": entry.get("sector_meta"),
                        "total": entry.get("total", 0),
                        "cache_status": "ready", "cached": True, "stale": True,
                        "rank_mode": _rm}
            return {"data": [], "total": 0, "cache_status": "computing",
                    "rank_mode": _rm}
        _rank_result_cache["computing"] = True
    
    try:
        stock_list = list(stocks.values())
        _sync_regime_weights()  # ★ 组合分排序依赖 regime；路径1（命中精算榜）不走 _batch_with_precise_top，须在此恢复
        # 过滤掉停牌/异常（price<=0 或 change_pct 为 None）
        valid = [s for s in stock_list if s.get("price", 0) > 0 and s.get("change_pct") is not None]
        # 过滤亏损股（PE ≤ 0）：买入推荐榜不应包含无盈利能力的公司
        if EXCLUDE_LOSS_MAKING:
            valid = [s for s in valid if (s.get("pe", 0) or 0) > 0]
        # 质量门槛：流通市值 > 50 亿、股价 > 3 元
        valid = [s for s in valid if _pool_quality_filter(s)]

        # ★ 主力5日净流入预载（2026-09-09）：资金面第 5 因子的数据源，
        #   mainforce_state 批量读一次塞进行情 dict（评分线程直接取用）。
        try:
            from app.mainforce.state import load_latest as _mf_load
            _mf_map = _mf_load([s["code"] for s in valid])
            for s in valid:
                m = _mf_map.get(s["code"])
                if m and m.get("flow5_amt") is not None:
                    s["flow5_amt"] = m["flow5_amt"]
        except Exception:
            pass  # 无数据时资金面退回 4 因子（兼容）

        # ★★ 全量精算榜优先（2026-09-11，002452 案例）：日批已在 Actions 里对
        #    「全部股票」做过完整精算并落库 ranking_live。当日榜单在库 → 直接服务
        #    （零计算、零腾讯请求，且与前端本地榜同口径）；否则退化为在线两阶段，
        #    但把库里那份榜的代码并进候选池，修掉"简化分盲区"。
        _total = len(valid)
        _stored = {"date": None, "data": []}
        _cand_full = []          # 过滤版榜单的候选全池（有当日 rank_live 时 ≈1000 行）
        try:
            from app.scoring.live_ranking import load as _load_live_ranking
            # ★ 2026-10-26（BK-04b）：同步 DB 读（1000 行 payload）挪线程池
            #   ★ 用 partial 传**关键字**：签名若改名/加参数，位置传参会静默错位（审查 P3）
            _stored = await asyncio.to_thread(
                partial(_load_live_ranking, limit=1000))  # 组合分排序需更大池
            # ★★ 2026-10-25（egress 归因后的修复）：原判据 `_stored.date == _today_bj()`
            #   在**周末/节假日/盘前**必然为 False（库里是上一交易日，自然日是今天）
            #   ⇒ 每次缓存过期（3 分钟）都跑一遍**在线全市场精算**（读 backtest_prices /
            #   kline_cache，单次数 MB~十几 MB）。页面挂着过周末就能烧掉几百 MB。
            #   改为：库内榜 == `latest_completed_trading_day()` 且**当前不在交易时段**
            #   ⇒ 直接服务（零计算、只读 1000 行 ≈1MB）。盘中仍在线精算（当日榜还没产出）。
            _serve_stored = False
            try:
                from app.flash.rules import beijing_now as _bj_now
                from app.flash.rules import is_trading_day as _is_td
                from app.flash.rules import latest_completed_trading_day as _lctd
                _now = _bj_now()
                _hm = (_now.hour, _now.minute)
                _in_session = _is_td(_now) and (9, 15) <= _hm <= (15, 5)
                _serve_stored = (str(_stored.get("date") or "")[:10] == str(_lctd(_now))
                                 and not _in_session)
            except Exception as _e:
                print(f"[rank] 交易时段判定失败（按在线精算）: {str(_e)[:60]}")
                _serve_stored = False
            if (_stored.get("data") or []) and _serve_stored:
                _cand = [SimpleNamespace(**r) for r in _stored["data"]]
                _cand_full = _cand
                # ★ nb 市组合分重排（2026-09-15）：同 _batch_with_precise_top 口径
                if _use_composite_rank():
                    _cand = _sort_by_composite(_cand)
                top = _cand[:limit]
                _total = _stored.get("pool_total") or len(valid)
                print(f"[rank] 命中全量精算榜 {_stored['date']}"
                      f"（{len(_stored['data'])} 行，池 {_total}）")
            else:
                top = await _batch_with_precise_top(
                    valid, lambda results: results[:limit], limit=limit, side="top",
                    extra_codes={r["code"] for r in (_stored.get("data") or [])},
                )
                # ★ 2026-10-20：板块联动版的**递补池**允许用「最近已完成交易日」的全量精算榜
                #   （盘中/日批前，当日 rank_live 还不存在；而"这套规则在最新完整榜上会选出什么"
                #    正是前端「板块联动」tab 要展示的内容）。`data`（主榜）口径**不受影响**。
                try:
                    from app.flash.rules import latest_completed_trading_day as _lctd
                    if ((_stored.get("data") or [])
                            and str(_stored.get("date"))[:10] == str(_lctd())[:10]):
                        _cand_full = [SimpleNamespace(**r) for r in _stored["data"]]
                except Exception:
                    pass
        except Exception as _e:
            print(f"[rank] 全量精算榜不可用（回退在线两阶段）: {_e}")
            top = await _batch_with_precise_top(
                valid, lambda results: results[:limit], limit=limit, side="top",
            )

        def _rank_item(r):
            """榜单行（原版/过滤版共用同一构造，避免两套字段漂移）。"""
            return {
                "code": r.code,
                "name": r.name,
                "total_score": r.total_score,
                "signal": r.signal,
                "signal_level": r.signal_level,
                "change_pct": getattr(r, 'change_pct', 0) or 0,
                # Top 50 专属：买入原因（加分因素标签），其他批量接口不返回此字段
                "factors_up": getattr(r, 'factors_up', []) or [],
                # 买入时机指标
                "buy_point": getattr(r, 'buy_point', {}) or {},
                # 各维度得分（用于权重优化分析）
                "dimensions": getattr(r, 'dimensions', {}) or {},
                # nb 市组合分（基本面+资金面-技术面），排序键；非 nb 市为 None
                "composite_score": _composite_raw(getattr(r, 'dimensions', {}) or {}),
            }

        result_data = [_rank_item(r) for r in top]

        # ★★ 2026-10-19 板块联动筛选（判据冻结于 `PLAN_SECTOR_LINKAGE.md` v1.0）：
        #   `data` **保持原版**（ranking_history / 日报 / 观察池 / 既有回查零影响），
        #   过滤版并列在 `data_sector`；前端在 `on` 模式改用它。
        #   候选全池优先用当日 ranking_live（≈1000 行）⇒ 排除后能递补满员；
        #   回退路径只有 top N ⇒ 可能 short（显式标记，不静默）。
        sector_data, sector_meta = [], {"mode": "off", "active": False,
                                       "reason": "off", "excluded_n": 0,
                                       "backfilled_n": 0, "unmapped_n": 0,
                                       "short": False, "strong_n": 0, "as_of": None}
        try:
            from app import sector_strength as _ss
            if _ss.mode() != "off":
                _picked, sector_meta = _ss.filter_ranked(_cand_full or top, limit=limit)
                sector_data = []
                for _i, _r in enumerate(_picked):
                    _it = _rank_item(_r)
                    _it["rank"] = _i + 1
                    _it["sector_rank"] = _i + 1
                    sector_data.append(_it)
        except Exception as _e:
            print(f"[rank] 板块联动过滤失败（回退原榜）: {_e}")
            sector_data, sector_meta = [], {"mode": "off", "active": False,
                                            "reason": "error", "excluded_n": 0,
                                            "backfilled_n": 0, "unmapped_n": 0,
                                            "short": False, "strong_n": 0, "as_of": None}

        # ★ 排行榜标注：批量算消息面情绪分（快讯源 1 次请求），不参与综合分，仅作参考
        # ★ 2026-10-19：标注对象 = 原版 + 过滤版（两份可能大部分重合，重复标注无副作用）。
        _ann_items = result_data + sector_data
        # ★ 2026-10-26（BK-04b）：东财同步 HTTP（miss 时 ~22s）挪线程池，不占事件循环
        news_scores = await asyncio.to_thread(
            _batch_news_scores, [x["code"] for x in _ann_items])
        for item in _ann_items:
            item["news_score"] = news_scores.get(item["code"], 0)

        # ★ 主力行为标注（mainforce_state 日批表）：出货嫌疑/吸筹区标签 + 乘数字段。
        #   ★ 2026-10-18：**这里只拼标签，不乘分**（乘数由 P1-12 方案A 移除，见下方 1439 行
        #   的裁决注释）。`mult` 字段仅作展示/透出，**全库无消费方**；配置已定案 `off`
        #   （`mainforce/overlay.py` 模块头有定案依据）。要恢复"出货降权"须重新预登记。
        #   信号判定与排序同用 raw total（与拥挤度同不变量）。
        try:
            from app.mainforce.overlay import DISTRIBUTION_MULT, GATE_REGIMES
            from app.mainforce.overlay import _mode as _mf_mode
            from app.mainforce.state import load_latest as _mf_load
            _regime = ""
            try:
                from app.backtest.market_regime import get_regime_cache
                _regime = (get_regime_cache() or {}).get("state") or ""
            except Exception:
                pass
            _mf_eff = (_mf_mode() == "auto" and _regime in GATE_REGIMES)
            _mf = _mf_load([x["code"] for x in _ann_items])
            # ★ 2026-09-17：买入条件就绪摘要（**状态展示**：不参与排序、不改总分、
            #   不产生买入信号）。复用上面已批量加载的 _mf → 零额外 DB 查询
            #   （evaluate 内部的"当日矛盾"计数已加 30s 进程缓存）。口径见
            #   trade_gate.summarize（唯一事实源，前端不得自行推导）。
            try:
                from app.mainforce.trade_gate import evaluate as _tg_eval
                from app.mainforce.trade_gate import summarize as _tg_sum
            except Exception:
                _tg_eval = _tg_sum = None
            for item in _ann_items:
                m = _mf.get(item["code"])
                if m:
                    item["mainforce"] = {
                        "date": m["date"], "phase": m["phase"],
                        # ★ 2026-10-25：把 `phase_cn` 与「资金流是否缺失」一起下发 ——
                        #   signal 为空时前端不再只显示 "-"，而是显示阶段 + 说明原因
                        #   （无 flow ⇒ 永远判不出吸筹/出货；有 flow 但条件不满足是另一回事）。
                        "phase_cn": m.get("phase_cn") or "",
                        "flow_missing": m.get("flow5_amt") is None,
                        "signal": m["signal"],
                        "mult": DISTRIBUTION_MULT
                        if (_mf_eff and m["signal"] == "distribution") else 1.0,
                        "flow5_amt": m["flow5_amt"],
                        "flow5_amt_yuan": m.get("flow5_amt_yuan"),
                        "price_pos": (m.get("chip") or {}).get("price_pos"),
                        "winner_ratio": (m.get("chip") or {}).get("winner_ratio"),
                    }
                    if _tg_sum:
                        try:
                            item["gate"] = _tg_sum(_tg_eval(item["code"], mf=m))
                        except Exception:
                            pass
            # ★ 2026-09-13 审查 P1-12（×0.85 语义裁决 = 方案A「只挂标签不动分」）：
            #   移除排序乘法。此前仅此处（score_top 排序）乘 mult，详情页/live_ranking/
            #   前端本地计算均 raw total → 四个面三个口径互相矛盾。现统一为：
            #   mult 只作 mainforce 标签字段展示，排序/分数全用 raw total
            #   （与 useFrontendScoring.js「后端排行保持 raw total 口径」注释一致）。
            #   信号判定与排序同不变量，出货嫌疑股不再被静默降位。
        except Exception as e:
            print(f"[mainforce] 排行标注失败: {e}")

        # ★ 写入短期缓存（原版 + 过滤版一起缓存，两者同源同批计算）
        _rank_result_cache["top"] = {
            "data": result_data,
            "sector_data": sector_data,
            "sector_meta": sector_meta,
            "ts": _time.time(),
            "total": _total,
            "rank_mode": _rank_mode(),
        }

        # 后台记录当日排行（用于计算连续上榜天数）
        # ⚠️ 仍写**原版** ⇒ `ranking_history` 口径一字不动；过滤版由日批写平行表。
        if background_tasks:
            background_tasks.add_task(_record_ranking, result_data)

        return {
            "data": result_data,
            "data_sector": sector_data,
            "sector_filter": sector_meta,
            "total": _total,
            "cache_status": "ready",
            "rank_mode": _rank_mode(),
        }
    finally:
        _rank_result_cache["computing"] = False


# ⚠️ 路径必须是**两段**（`/batch/sector-strength`）—— 同 `/batch/gate-watch` 的教训：
#   本文件 `@router.get("/{symbol}")` 在 L977，晚注册的**单段**静态路由会被它吞掉
#   ⇒ 返回 200 `{"error":"未找到股票 sector-strength"}`，前端 axios 不报错、静默失效。
@router.get("/batch/sector-strength")
def sector_strength_status(date: str = None):
    """板块联动筛选：当日**行业强度表** + 强势板块清单 + 过滤状态（只读）。

    数据由日批 `task_sector_strength` 预计算（`sector_strength_daily`），本接口只读；
    前端本地榜在 `on` 模式用 `strong` 清单做同步过滤（避免两端口径漂移）。
    """
    from app.sector_strength import load as _load_ss, mode as _ss_mode
    st = _load_ss(date)
    out = {"mode": _ss_mode(), "date": date or st.get("as_of"), **st}
    # ★ 前端本地榜对齐（避免"后端过滤、前端不过滤"的两套口径）：
    #   下发**弱势代码清单**（行业已映射但不在强势板块）⇒ 前端规则 = 命中 weak 才排除；
    #   映射缺失的代码不在清单里 ⇒ 自动 fail-open（与后端 `unmapped_n` 语义一致）。
    #   只在 on 模式且过滤生效时下发，避免无谓流量（~5k 个 6 位码 ≈ 50KB）。
    if out.get("mode") == "on" and out.get("active") and out.get("strong"):
        try:
            from app.industry_map import get_industry_map
            strong = set(out["strong"])
            out["weak_codes"] = sorted(c for c, ind in get_industry_map().items()
                                       if ind not in strong)
        except Exception as e:
            print(f"[rank] 弱势代码清单生成失败: {e}")
            out["weak_codes"] = []
    return out


@router.get("/batch/defensive-group")
def defensive_group_api(day: str = Query(None, description="YYYY-MM-DD，默认最新")):
    """宽防御组（方案 A：银行 ∪ 高股息代理 ∪ 低波）—— **对照用，未定参、不进判定**。

    ★ 2026-10-25（用户："把银行组扩成高股息/低波组"）：日批算一次落
      `defensive_group_daily`（≈120 行），本接口只读小表 ⇒ **≈15KB**。
      ⚠️ 前端「本地实时」用它做**组名单**，逐只精算在浏览器完成（零后端 egress）；
      官方影子榜（`variant='defensive'`，银行组 δ=0.80）仍是判定口径，本组不改它。
    返回 `{ok, date, n, counts{bank,dividend_proxy,low_vol}, items[{code,name,grp,vol60,mktcap,industry}]}`。
    """
    from app.scoring import defensive_group as _dg
    try:
        return _dg.load(day)
    except Exception as e:
        print(f"[defensive_group] 读取失败: {e}")
        return {"ok": False, "date": None, "items": [], "reason": str(e)[:120]}


@router.get("/batch/shadow-defensive")
async def shadow_defensive(limit: int = Query(default=50, ge=10, le=100),
                           live: bool = Query(False, description="盘中实时重排（预览；官方影子榜仍以日批为准）")):
    """H2' **阴跌防御影子榜**（官方 = `shadow_rank_daily.variant='defensive'` 日批快照）。

    ★ 2026-10-25（用户："新增阴跌防御影子榜独立标签页 / 工作台防御 Top10"）：
      官方榜**只读日批快照** —— 判定（`defensive_edge_check` 按前瞻阴跌段对比）必须
      一天一版，否则同一天多个版本无法审计。
    ★★ 2026-10-25（用户："想让它在盘中变动"）：新增 `live=1` 的**实时预览版** ——
      用**当前** `/batch/top` 的全市场精算结果（含盘中实时行情、3 分钟缓存）代入
      **同一冻结公式**（阴跌段内银行组 ×(1+δ)、δ 取落库 meta=0.80）重排。
      ⇒ 口径没变，只是输入更新；结果标 `live=true`，**不进判定、不改生产排序**。
    ★ 定位：旁路影子榜；生产榜仍由 `/batch/top` 供给。
    返回 `{ok, live, date, gate, eq_state, eq_date, group, delta, items[]}`；无数据时
    `ok=false` + `note`（前端如实显示，不伪造空榜）。
    """
    import json as _json

    from app.database import db as _db

    # ── 官方日批快照（live=False 的唯一来源；live 时仅借用其 meta 参数）──
    _d = ""
    _items = []
    meta = {}
    try:
        _row = _db.fetch_one(
            "SELECT MAX(rank_date) AS d FROM shadow_rank_daily WHERE variant = 'defensive'")
        _d = str((_row or {}).get("d") or "")
        if _d:
            _rows = _db.fetch(
                "SELECT rank_pos, code, name, total_score, dimensions_json "
                "FROM shadow_rank_daily WHERE variant = 'defensive' AND rank_date = %s "
                "ORDER BY rank_pos", (_d,))
            for r in _rows or []:
                dims = {}
                try:
                    dims = _json.loads(r.get("dimensions_json") or "{}")
                except (TypeError, ValueError):
                    dims = {}
                if not meta:
                    meta = dims.get("_defensive") or {}
                _items.append({
                    "rank_pos": r.get("rank_pos"),
                    "code": r.get("code"),
                    "name": r.get("name") or "",
                    "total_score": r.get("total_score"),
                    "boosted": bool(meta.get("gate")) and "银行" in (r.get("name") or ""),
                })
    except Exception as e:
        print(f"[shadow_defensive] 读取失败: {e}")
        if not live:
            return {"ok": False, "live": False, "date": None, "items": [],
                    "reason": f"读取影子榜失败：{str(e)[:100]}"}

    # δ / 组：唯一事实源是落库 meta（冻结定参）；缺失才回落到方案默认 0.80
    try:
        delta = float(meta.get("delta")) if meta.get("delta") is not None else 0.80
    except (TypeError, ValueError):
        delta = 0.80
    group = meta.get("group") or "bank"

    if not live:
        if not _d:
            return {"ok": False, "live": False, "date": None, "items": [],
                    "note": "尚无 defensive 影子榜（等日批 task_shadow_defensive 产出）"}
        return {
            "ok": True, "live": False, "date": _d, "gate": bool(meta.get("gate")),
            "eq_state": meta.get("eq_state") or "", "eq_date": meta.get("eq_date") or "",
            "group": group, "delta": meta.get("delta"),
            "n": len(_items), "items": _items[:int(limit)],
        }

    # ── 实时预览：当前精算榜 + 同一冻结公式 ──
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    from app.backtest.eq_anchor import STATE_BEAR_SLOW, latest_state
    _eq = latest_state() or {}
    _gate = _eq.get("state") == STATE_BEAR_SLOW
    try:
        _res = await score_top(limit=1000, background_tasks=BackgroundTasks())
    except Exception as e:
        print(f"[shadow_defensive] 实时重排失败: {e}")
        return {"ok": False, "live": True, "items": [],
                "reason": f"实时重排失败：{str(e)[:100]}"}
    _data = (_res or {}).get("data") or []
    if not _data:
        return {"ok": False, "live": True, "items": [],
                "note": "实时榜尚未就绪（首次全市场精算约 1 分钟，稍后重试）"}
    _recs = []
    for r in _data:
        _sc = float(r.get("total_score") or 0)
        _is_grp = (group == "bank" and "银行" in (r.get("name") or ""))
        _boost = bool(_gate and _is_grp)
        _recs.append({
            "code": r.get("code"), "name": r.get("name") or "",
            "total_score": round(_sc * (1 + delta) if _boost else _sc, 1),
            "raw_score": round(_sc, 1), "boosted": _boost,
            "change_pct": r.get("change_pct"),
        })
    _recs.sort(key=lambda x: x["total_score"], reverse=True)
    _top = [dict(x, rank_pos=i + 1) for i, x in enumerate(_recs[:int(limit)])]
    _bj = _dt.now(_tz(_td(hours=8)))
    return {
        "ok": True, "live": True, "date": _d,
        "as_of": _bj.strftime("%Y-%m-%d %H:%M"),
        "gate": _gate,
        "eq_state": _eq.get("state") or "", "eq_date": str(_eq.get("anchor_date") or ""),
        "group": group, "delta": delta,
        "n": len(_top), "items": _top,
        "note": "实时预览：用当前精算榜代入同一冻结公式（银行组 ×%.2f）重排；"
                "不是官方影子榜，不改生产排序、不进判定" % (1 + delta),
    }


@router.get("/batch/shadow-rank")
async def shadow_rank(limit: int = Query(default=50, ge=10, le=100)):
    """影子榜：生产 / 公告后衰减（两种口径）三套 top N，实时读 ranking_live 精算结果重加权。

    ★ 2026-09-17：从「读盘后快照 shadow_rank_daily」改为「实时计算」——衰减对象
      （成长/质量）是季频、公告龄按自然日算，盘中不变；与技术/资金/基本面（三套榜
      共通、日间波动）无关，故「准实时」足够，无需盘中重跑全量精算。
    返回 {date, base, zero, grad, overlap}：
      · base 生产总分排序
      · zero 公告后 ≤25 天成长/质量分 ×0（对照，语义"判 0 分"）
      · grad 公告龄梯度降权（0-5 天剔除、6-20 天权重 ×0.5，主版本）
      · overlap {zero, grad} = 各自与 base 的榜内重叠数
    """
    from datetime import date, datetime, timedelta, timezone
    from app.finance import get_finance_batch
    from app.scoring.live_ranking import load as _load_live
    from app.scoring.decay import (decay_total as _calc_decay, resolve_weights,
                                   VARIANT_BASE, VARIANT_ZERO, VARIANT_GRAD)

    st = _load_live(limit=1000, use_cache=False)
    data = st.get("data") or []
    if not data:
        return {"date": None, "base": [], "zero": [], "grad": [], "overlap": {},
                "note": "ranking_live 为空（等日批先产出全量精算榜）"}
    codes = [r["code"] for r in data]
    # ★ 2026-10-26（BK-04b）：每请求必打的同步 DB（财报批查+权重解析）挪线程池
    def _load_fin_w():
        return get_finance_batch(codes) or {}, resolve_weights()
    # ★ 审查 P3：`(__, weights)` 的 `__` 占位可读性差 ⇒ 命名 `_name`
    fin, (_name, weights) = await asyncio.to_thread(_load_fin_w)

    _bj = timezone(timedelta(hours=8))
    today = datetime.now(_bj).strftime("%Y-%m-%d")
    rows = []
    for r in data:
        nd = (fin.get(r["code"]) or {}).get("notice_date")
        age = None
        if nd:
            try:
                age = (date.fromisoformat(today) - date.fromisoformat(str(nd)[:10])).days
            except ValueError:
                age = None
        dims = r.get("dimensions") or {}
        rows.append({
            "code": r["code"], "name": r.get("name") or "",
            VARIANT_BASE: r.get("total_score") or 0,
            VARIANT_ZERO: _calc_decay(dims, weights, age, mode=VARIANT_ZERO),
            VARIANT_GRAD: _calc_decay(dims, weights, age, mode=VARIANT_GRAD),
            "age": age,
            "change_pct": r.get("change_pct"),
        })

    # 主力行为标签（日频，mainforce_state 表）—— 与 score_top / 主榜同源
    try:
        from app.mainforce.state import load_latest as _mf_load
        _mf = _mf_load([x["code"] for x in rows]) or {}
    except Exception:
        _mf = {}

    def _fmt(variant):
        ranked = sorted(rows, key=lambda x: (x[variant] is not None, x[variant] or 0),
                        reverse=True)[:limit]
        out = []
        for i, x in enumerate(ranked):
            m = _mf.get(x["code"]) or {}
            out.append({"code": x["code"], "name": x["name"], "rank_pos": i + 1,
                        "total_score": x[variant], "decay_age": x["age"],
                        "change_pct": x.get("change_pct"),
                        "mainforce_signal": m.get("signal"),
                        "mainforce_phase": m.get("phase")})
        return out

    base = _fmt(VARIANT_BASE)
    zero = _fmt(VARIANT_ZERO)
    grad = _fmt(VARIANT_GRAD)
    b_codes = {x["code"] for x in base}
    overlap = {"zero": len(b_codes & {x["code"] for x in zero}),
               "grad": len(b_codes & {x["code"] for x in grad})}
    return {"date": st.get("date"), "base": base, "zero": zero, "grad": grad,
            "overlap": overlap}


@router.get("/batch/bottom")
async def score_bottom(
    limit: int = Query(default=50, ge=10, le=200),
):
    """
    评分最低的 N 只（适合做空/回避）。
    
    优化：使用简化评分（不精算 K 线指标），速度提升 10 倍+。
    倒数股票用户不关心精确分数，只需大致排序即可。
    """
    stocks = _cache.get("stocks", {})
    if not stocks:
        return {"data": [], "total": 0, "cache_status": "loading"}

    _sync_regime_weights()  # 盘后按当日市场状态切换引擎权重（幂等）
    stock_list = [s for s in stocks.values() if s.get("price", 0) > 0]
    # 质量门槛：流通市值 > 50 亿、股价 > 3 元（与推荐榜一致）
    stock_list = [s for s in stock_list if _pool_quality_filter(s)]
    
    # ★ 使用简化评分（不拉 K 线，只用动量+换手+PE 快速排序）
    rough = engine.score_batch(stock_list)
    rough.sort(key=lambda r: r.total_score)
    
    # 取倒数 limit 只，反转顺序（最差的在前面）
    bottom = rough[:limit][::-1]

    return {
        "data": [{
            "code": r.code,
            "name": r.name,
            "total_score": r.total_score,
            "signal": r.signal,
            "signal_level": r.signal_level,
            "change_pct": getattr(r, 'change_pct', 0) or 0,
        } for r in bottom],
        "total": len(stock_list),
        "cache_status": "ready",
        "note": "简化评分（未精算 K 线指标）",
    }


@router.get("/batch/signal")
async def score_by_signal(
    # description 会显示在 /docs 接口文档里
    signal: str = Query(default="买入", description="信号类型：强烈买入/买入/观望/卖出/强烈卖出"),
    limit: int = Query(default=50, ge=10, le=200),
):
    """
    按信号类型筛选股票（如只看"强烈买入"的股票）。

    注意：信号依赖完整评分，但全量精算太慢。这里对候选池（top+bottom 各 limit+margin 只）
    精算后筛选；若目标信号集中在中间分段，可能漏掉部分，因此 total 取精算池内匹配数。
    返回结果全部为精算分，与详情页 /api/score/{symbol} 一致。
    """
    stocks = _cache.get("stocks", {})
    if not stocks:
        return {"data": [], "total": 0, "signal": signal}

    stock_list = [s for s in stocks.values() if s.get("price", 0) > 0]
    all_precise = await _batch_with_precise_top(
        stock_list, lambda results: results, limit=limit, side="both",
    )
    filtered = [r for r in all_precise if r.signal == signal][:limit]

    return {
        "data": [{
            "code": r.code,
            "name": r.name,
            "total_score": r.total_score,
            "signal": r.signal,
            "signal_level": r.signal_level,
            "change_pct": getattr(r, 'change_pct', 0) or 0,
        } for r in filtered],
        "total": len([r for r in all_precise if r.signal == signal]),   # 该信号的总数
        "signal": signal,
    }


# ================================================================
#  内部技术指标计算（复用 stock.py 的逻辑）
# ================================================================
# 注意：这段代码和 stock.py 的 /technical/ 端点逻辑几乎完全一致。
# 理想做法是抽成公共函数共享，但这里为了"减少跨模块依赖"复制了一份。
# 详细的指标公式解释请参考 stock.py 的注释。

def _calc_technical(klines: list) -> list:
    """从K线计算技术指标（与 stock.py 的 /technical/ 端点逻辑一致）"""
    if len(klines) < 30:
        return klines

    closes = [k["close"] for k in klines]
    highs = [k["high"] for k in klines]
    lows = [k["low"] for k in klines]
    volumes = [k["volume"] for k in klines]
    n = len(closes)

    def ma(data, window):
        result = [None] * (window - 1)
        for i in range(window - 1, len(data)):
            result.append(round(sum(data[i - window + 1:i + 1]) / window, 3))
        return result

    def ema(data, span):
        result = [data[0]]
        k = 2 / (span + 1)
        for i in range(1, len(data)):
            result.append(data[i] * k + result[-1] * (1 - k))
        return result

    ma5 = ma(closes, 5)
    ma10 = ma(closes, 10)
    ma20 = ma(closes, 20)
    ma60 = ma(closes, 60)

    ema12 = ema(closes, 12)
    ema26 = ema(closes, 26)
    dif = [round(ema12[i] - ema26[i], 4) for i in range(n)]
    dea_raw = ema(dif, 9)
    dea = [round(v, 4) for v in dea_raw]
    macd_hist = [round((dif[i] - dea[i]) * 2, 4) for i in range(n)]

    delta = [closes[i] - closes[i - 1] for i in range(1, n)]
    rsi_vals = [None] * n
    for i in range(14, n):
        # 窗口 = delta[i-14 : i]，即以当日变化结尾的 14 个变化量（与 _calc_technical_fast / 前端一致）
        gains = [d for d in delta[i - 14:i] if d > 0]
        losses = [-d for d in delta[i - 14:i] if d < 0]
        avg_gain = sum(gains) / 14
        avg_loss = sum(losses) / 14
        rsi_vals[i] = round(100 - 100 / (1 + avg_gain / avg_loss), 2) if avg_loss > 0 else 100.0

    k_list, d_list = [None] * n, [None] * n
    k_list[18], d_list[18] = 50.0, 50.0
    for i in range(19, n):
        low9 = min(lows[i - 8:i + 1])
        high9 = max(highs[i - 8:i + 1])
        rsv = (closes[i] - low9) / (high9 - low9) * 100 if high9 != low9 else 50
        k_list[i] = round(2 / 3 * (k_list[i - 1] or 50) + 1 / 3 * rsv, 2)
        d_list[i] = round(2 / 3 * (d_list[i - 1] or 50) + 1 / 3 * k_list[i], 2)
    j_list = [round(3 * (k_list[i] or 50) - 2 * (d_list[i] or 50), 2) for i in range(n)]

    boll_mid_raw = ma(closes, 20)
    boll_mid = [v if v is not None else closes[i] for i, v in enumerate(boll_mid_raw)]
    boll_upper, boll_lower = [], []
    for i in range(n):
        if i >= 19:
            std = (sum((closes[j] - boll_mid[i]) ** 2 for j in range(i - 19, i + 1)) / 20) ** 0.5
            boll_upper.append(round(boll_mid[i] + 2 * std, 3))
            boll_lower.append(round(boll_mid[i] - 2 * std, 3))
        else:
            boll_upper.append(None)
            boll_lower.append(None)

    result = []
    for i in range(n):
        result.append({
            "date": klines[i]["date"],
            "close": closes[i],
            "open": klines[i]["open"],
            "high": highs[i],
            "low": lows[i],
            "volume": volumes[i],
            "ma5": ma5[i], "ma10": ma10[i], "ma20": ma20[i], "ma60": ma60[i],
            "dif": dif[i], "dea": dea[i], "macd": macd_hist[i],
            "rsi": rsi_vals[i],
            "k": k_list[i], "d": d_list[i], "j": j_list[i],
            "boll_upper": boll_upper[i], "boll_mid": boll_mid[i], "boll_lower": boll_lower[i],
        })
    return result


def _calc_technical_fast(klines: list) -> list:
    """
    Numpy 向量化版本，速度提升 50-100 倍。
    
    优化点：
      - MA: cumsum 差分，O(n) C 速度
      - EMA: 仍需循环但用 numpy 数组原地操作
      - RSI: 向量化 diff + where
      - KDJ: 滑动窗口用 numpy 的 stride_tricks
      - BOLL: 向量化 std
    """
    import numpy as np
    
    n = len(klines)
    if n < 30:
        return klines
    
    # 一次性转 numpy 数组（O(n) 但 C 速度）
    closes = np.array([k["close"] for k in klines], dtype=np.float64)
    highs = np.array([k["high"] for k in klines], dtype=np.float64)
    lows = np.array([k["low"] for k in klines], dtype=np.float64)
    volumes = np.array([k["volume"] for k in klines], dtype=np.float64)
    
    # ── MA：cumsum 差分，O(n) C 速度 ──
    def np_ma(data, window):
        cumsum = np.cumsum(np.insert(data, 0, 0))
        ma_vals = (cumsum[window:] - cumsum[:-window]) / window
        # 前面补 NaN 对齐原数组长度
        return np.concatenate([np.full(window - 1, np.nan), ma_vals])
    
    ma5 = np_ma(closes, 5)
    ma10 = np_ma(closes, 10)
    ma20 = np_ma(closes, 20)
    ma60 = np_ma(closes, 60)
    
    # ── EMA：向量化递推（仍需循环但用 numpy 数组） ──
    def np_ema(data, span):
        alpha = 2.0 / (span + 1)
        ema = np.empty_like(data)
        ema[0] = data[0]
        for i in range(1, len(data)):
            ema[i] = data[i] * alpha + ema[i-1] * (1 - alpha)
        return ema
    
    ema12 = np_ema(closes, 12)
    ema26 = np_ema(closes, 26)
    dif = ema12 - ema26
    dea = np_ema(dif, 9)
    macd_hist = (dif - dea) * 2
    
    # ── RSI：向量化 ──
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    # 用 convolve 计算滑动平均
    rsi_vals = np.full(n, np.nan)
    if len(gains) >= 14:
        kernel = np.ones(14) / 14.0
        avg_gains = np.convolve(gains, kernel, mode='valid')
        avg_losses = np.convolve(losses, kernel, mode='valid')
        # 避免除零：当 avg_losses 为 0 时，RSI 设为 100
        with np.errstate(divide='ignore', invalid='ignore'):
            rs = np.where(avg_losses > 0, avg_gains / avg_losses, 100.0)
        rsi_vals[14:] = 100.0 - 100.0 / (1.0 + rs)
    
    # ── KDJ：滑动窗口 + 递推 ──
    k_vals = np.full(n, np.nan)
    d_vals = np.full(n, np.nan)
    k_vals[18] = 50.0
    d_vals[18] = 50.0
    
    # 预计算 9 日滑动窗口的高低点
    for i in range(19, n):
        low9 = np.min(lows[i-8:i+1])
        high9 = np.max(highs[i-8:i+1])
        rsv = (closes[i] - low9) / (high9 - low9) * 100.0 if high9 != low9 else 50.0
        k_vals[i] = 2.0/3.0 * k_vals[i-1] + 1.0/3.0 * rsv
        d_vals[i] = 2.0/3.0 * d_vals[i-1] + 1.0/3.0 * k_vals[i]
    j_vals = 3.0 * k_vals - 2.0 * d_vals
    
    # ── BOLL：向量化 std ──
    boll_mid = ma20.copy()
    boll_upper = np.full(n, np.nan)
    boll_lower = np.full(n, np.nan)
    
    # 用 stride_tricks 创建滑动窗口视图
    if n >= 20:
        window_shape = (n - 19, 20)
        strides = (closes.strides[0], closes.strides[0])
        windows = np.lib.stride_tricks.as_strided(closes, shape=window_shape, strides=strides)
        stds = np.std(windows, axis=1)
        boll_upper[19:] = boll_mid[19:] + 2 * stds
        boll_lower[19:] = boll_mid[19:] - 2 * stds
    
    # ── 组装结果 ──
    # 将 NaN 转为 None（与原实现兼容）
    def to_py_list(arr):
        return [None if np.isnan(v) else round(float(v), 4) for v in arr]
    
    result = []
    ma5_list = to_py_list(ma5)
    ma10_list = to_py_list(ma10)
    ma20_list = to_py_list(ma20)
    ma60_list = to_py_list(ma60)
    dif_list = to_py_list(dif)
    dea_list = to_py_list(dea)
    macd_list = to_py_list(macd_hist)
    rsi_list = to_py_list(rsi_vals)
    k_list = to_py_list(k_vals)
    d_list = to_py_list(d_vals)
    j_list = to_py_list(j_vals)
    boll_upper_list = to_py_list(boll_upper)
    boll_mid_list = to_py_list(boll_mid)
    boll_lower_list = to_py_list(boll_lower)
    
    for i in range(n):
        result.append({
            "date": klines[i]["date"],
            "close": closes[i],
            "open": klines[i]["open"],
            "high": highs[i],
            "low": lows[i],
            "volume": volumes[i],
            "ma5": ma5_list[i], "ma10": ma10_list[i], "ma20": ma20_list[i], "ma60": ma60_list[i],
            "dif": dif_list[i], "dea": dea_list[i], "macd": macd_list[i],
            "rsi": rsi_list[i],
            "k": k_list[i], "d": d_list[i], "j": j_list[i],
            "boll_upper": boll_upper_list[i], "boll_mid": boll_mid_list[i], "boll_lower": boll_lower_list[i],
        })
    return result


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 排行榜可信度（连续上榜天数）
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.post("/ranking-persistence")
def ranking_persistence(codes: list = Body(...)):
    """
    查询多只股票的排行榜连续上榜天数 + 可信度。

    请求体：["000001", "600519", ...]
    返回：[{code, consecutive_days, trust_score, trust_grade, advice}, ...]
    """
    from app.scoring.ranking_history import get_ranking_persistence
    try:
        result = get_ranking_persistence(codes)
        return {"data": result}
    except Exception as e:
        # 错误透传给前端（否则前端只显示"-"，真实原因被吞掉）
        import traceback
        traceback.print_exc()
        return {"data": [], "error": f"{type(e).__name__}: {e}"}


@router.post("/ranking-record")
def ranking_record(stocks: list = Body(...), _user: dict = Depends(get_current_user)):
    """
    手动记录当日排行榜（供调试或定时任务调用）。
    
    请求体：[{code, name, total_score, signal, rank}, ...]
    """
    from app.scoring.ranking_history import record_daily_ranking
    count = record_daily_ranking(stocks)
    return {"recorded": count}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# K线数据库缓存
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/kline-cache/status")
def kline_cache_status():
    """
    获取K线数据库缓存状态。
    
    返回：缓存股票数、最新/最旧更新时间、过期数量等。
    """
    from app.scoring.kline_cache import get_cache_status
    return {"data": get_cache_status()}


@router.post("/kline-cache/refresh")
def kline_cache_refresh(background_tasks: BackgroundTasks,
                        _user: dict = Depends(get_current_user)):
    """
    触发K线缓存刷新（后台执行）。
    
    从腾讯API拉取市值前200只股票的K线数据，存入数据库。
    每天盘后调用一次即可，后续排行榜直接从数据库读取。
    """
    background_tasks.add_task(_do_refresh_kline_cache)
    return {"message": "K线缓存刷新已启动，请稍后查询状态"}


def _do_refresh_kline_cache():
    """后台执行 K 线缓存刷新"""
    try:
        from app.scoring.kline_cache import refresh_kline_cache
        result = refresh_kline_cache()
        print(f"[kline_cache] 后台刷新完成: {result}")
    except Exception as e:
        print(f"[kline_cache] 后台刷新失败: {e}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 指标层缓存（预计算技术指标）
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/indicator-cache/status")
def indicator_cache_status():
    """
    获取指标数据库缓存状态。
    
    返回：缓存股票数、最新/最旧更新时间、过期数量等。
    """
    from app.scoring.indicator_cache import get_indicator_cache_status
    return {"data": get_indicator_cache_status()}


@router.post("/indicator-cache/refresh")
def indicator_cache_refresh(background_tasks: BackgroundTasks,
                            _user: dict = Depends(get_current_user)):
    """
    触发指标缓存刷新（后台执行）。
    
    从 K 线缓存计算技术指标（MA/MACD/RSI/KDJ/BOLL），存入数据库。
    每天盘后调用一次即可，评分时直接从数据库读取预计算指标。
    """
    background_tasks.add_task(_do_refresh_indicator_cache)
    return {"message": "指标缓存刷新已启动，请稍后查询状态"}


def _do_refresh_indicator_cache():
    """后台执行指标缓存刷新"""
    try:
        from app.scoring.indicator_cache import refresh_indicator_cache
        result = refresh_indicator_cache()
        print(f"[indicator_cache] 后台刷新完成: {result}")
    except Exception as e:
        print(f"[indicator_cache] 后台刷新失败: {e}")


@router.post("/indicator-cache/incremental")
def indicator_incremental_update(data: dict = Body(...),
                                 _user: dict = Depends(get_current_user)):
    """
    增量更新指标（盘中只拉最新价，无需重算 500 根 K 线）。
    
    请求体：{code, price, high?, low?}
    返回：更新后的指标值
    
    用于盘中实时更新指标，速度比全量计算快 100 倍+。
    """
    code = data.get("code", "")
    price = data.get("price", 0)
    high = data.get("high")
    low = data.get("low")
    
    if not code or not price:
        return {"error": "missing code or price"}
    
    from app.scoring.indicator_cache import incremental_update, save_incremental_update
    
    # 增量更新
    indicators = incremental_update(code, price, high, low)
    if not indicators:
        return {"error": "no cached indicators found, need full refresh first"}
    
    # 保存到数据库
    save_incremental_update(code, indicators)

    # 返回指标值（去掉内部状态）
    result = {k: v for k, v in indicators.items() if k != "_state"}
    return {"data": result}


# ══════════════════════════════════════════════════════════════════════════════
#  买入闸门「观察池」（2026-09-22）
# ══════════════════════════════════════════════════════════════════════════════
# 定位（用户痛点直接驱动）：三绿（gate 3/3）是**低频出手条件** —— 实测 2196 只
#   在防御市为 0 只、市况允许时也仅约 2~6%。「每天盯榜单却不知买哪个」的根源是
#   把低频条件当日常产出 ⇒ 低频事件的可视化应做**候池**（"还差一步"的池子，
#   让注意力提前埋伏），而不是天天期待出票。
# 口径：就绪度只由 `trade_gate.summarize` 产出（唯一事实源，前端不自行推导）；
#   零新增网络（读 mainforce_state 落库快照）；5 分钟进程缓存（2196 只纯计算）。
_GATE_WATCH = {"ts": 0.0, "val": None}


# ⚠️⚠️ 路径必须是**两段**（`/batch/gate-watch`）—— 2026-09-22 踩坑实锤：
#   本端点原先注册为单段 `/gate-watch`，但 FastAPI/Starlette **按注册顺序**匹配，
#   而 `@router.get("/{symbol}")` 在本文件 L918（远早于本处）⇒ `/score/gate-watch`
#   会先命中通配路由、被当成股票代码 ⇒ 返回 `200 {"error":"未找到股票 gate-watch"}`
#   ⇒ 前端 axios 不报错 ⇒ **观察池永远显示空**（查了三层才定位：前端契约 / 后端未部署 /
#     路由顺序）。本文件其它单段静态路由（`/weights`、`/snapshots`、`/backtest` 等）
#   都注册在 L918 **之前**才幸免；`/batch/*` 系列是两段路径、不与单段通配冲突。
#   ★ 纪律：新增**单段**静态路由必须注册在 `/{symbol}` 之前，或直接用多段路径。
_INDUSTRY_CACHE = {"ts": 0.0, "map": {}}


def _industry_map(codes) -> dict:
    """{code: {"industry": 细分主行业, "chain": [层级链]}}（批量 + 10 分钟进程缓存）。

    ★ 2026-09-23（用户要求榜单三 tab 显示板块）：数据源 `stock_industry`
      （code → 东财**细分**主行业 + 层级链，实测 5932 行）；行业是**慢变数据**
      ⇒ 缓存安全；只查缺失的 code ⇒ 延迟/额度可忽略。
    """
    import json as _json
    now = time.time()
    if now - _INDUSTRY_CACHE["ts"] > 600:
        _INDUSTRY_CACHE.update(ts=now, map={})
    m = _INDUSTRY_CACHE["map"]
    want = [c for c in dict.fromkeys(codes or []) if c and c not in m]
    if want:
        try:
            from app.database import db
            ph = ",".join(["%s"] * len(want))
            rows = db.fetch("SELECT code, main_industry, industry_chain "
                            f"FROM stock_industry WHERE code IN ({ph})", tuple(want))
            for r in rows or []:
                chain = r.get("industry_chain")
                if isinstance(chain, str):
                    try:
                        chain = _json.loads(chain)
                    except (ValueError, TypeError):
                        chain = [chain] if chain else []
                m[r["code"]] = {"industry": r.get("main_industry") or "",
                                "chain": chain or []}
        except Exception as e:
            print(f"[industry] 批量查行业失败（降级为无板块）: {e}")
    return {c: m.get(c) for c in (codes or [])}


# ★ 2026-09-23：战法信号映射的**进程内缓存**（10 分钟）。
#   本函数是实测最慢的一处（单次 16.9~20.7s：`strategy_results` 大 JSON + 无可用索引），
#   而战法是**日频**数据 ⇒ 缓存安全、收益极大（观察池 live 与持仓雷达共用）。
_SIG_MAP_CACHE = {"ts": 0.0, "val": ({}, None)}
# ★ 2026-10-19（egress 实测）：战法扫描是**日频**（每天一份，见 `strategy_results.scan_date`），
#   600s 在"多个进程各持一份缓存"时仍会叠出 ~25 次/小时（探针 32h 实测 805 次调用 /
#   4.5k 行 ≈ 28MB，按大 JSON 行宽估）。⇒ 放宽到 30 分钟：新扫描最多延迟半小时进观察池标签，
#   不影响任何决策（战法本身已证伪、只作标签）。失败路径不写缓存（原逻辑保留）。
_SIG_MAP_TTL = 1800.0


def _load_signal_map():
    """最新战法扫描 → ({code: [{name, conf}]}, scan_date)。失败返回 ({}, None)。

    ★ 抽成公共函数（2026-09-22）：实时路径与"读快照"路径都要做**双信号交叉**，
      两处各写一份必然漂移（今日已踩过同类坑）。战法数据**不进快照** —— 它的扫描日
      可能比闸门快照更新，实时 join 才不错位。

    ★★ 2026-09-23 **加进程内缓存（10 分钟）** —— 本函数是实测最慢的一处：
      本地实测**单次 16.9~20.7s**（`strategy_results` 每个战法一行、`results_json`
      是当天全部信号的**大 JSON**，且查询无可用索引）⇒ 观测池 live 路径与持仓雷达
      都被它拖垮（用户 9-23 报「持仓雷达 40s」就是它 + 矛盾表读取）。
      为什么缓存**安全**：战法是**日频**数据（每交易日扫描一次，写在固定时点），
      10 分钟 TTL 远小于数据更新周期 ⇒ 不会读到过期结果；而它被"每请求都要 join"
      的路径反复调用 ⇒ 缓存收益极大。
      ⚠️ 只在**成功**（拿到 scan_date）时写缓存 —— 失败不缓存，避免一次抖动把
      "无战法信号"钉住 10 分钟。
    """
    import json as _json
    from app.database import db
    now = time.time()
    ts, cached = _SIG_MAP_CACHE["ts"], _SIG_MAP_CACHE["val"]
    if ts and now - ts < _SIG_MAP_TTL:
        return cached
    sig_map, sig_date = {}, None
    try:
        latest = db.fetch_one("SELECT MAX(scan_date) AS d FROM strategy_results")
        sig_date = (latest or {}).get("d")
        if sig_date:
            srows = db.fetch(
                "SELECT strategy_name, results_json FROM strategy_results "
                "WHERE scan_date = %s AND count > 0", (sig_date,))
            for sr in srows or []:
                for it in _json.loads(sr.get("results_json") or "[]"):
                    c2 = it.get("code")
                    if c2:
                        sig_map.setdefault(c2, []).append(
                            {"name": sr["strategy_name"],
                             "conf": it.get("confidence")})
    except Exception as e:
        print(f"[gate-watch] 战法信号读取失败（不影响闸门数据）: {e}")
    if sig_date:
        _SIG_MAP_CACHE.update({"ts": now, "val": (sig_map, sig_date)})
    return sig_map, sig_date


def _gate_watch_live(limit: int = 500):
    """【实时全池重算】观察池数据的唯一口径源（日批落库与端点兜底都用它）。

    ⚠️ **慢**：遍历全市场 ~2200 只、每只跑 `trade_gate.evaluate` ⇒ 本地实测 **39.8s**、
      线上 Render（0.1 CPU）分钟级 ⇒ **不能挂在 HTTP 请求主路径上**（2026-09-22 用户报
      "本地接不通"＝ 前端 20s 超时，实测其实要 39.8s 才出）。主路径见
      `_gate_watch_from_snapshot()`，本函数只在「快照缺失/过期」或显式 `live=true` 时兜底。

    ⚠️ 日批写快照（`gate_history.snapshot`）**必须**调本函数、而不是调端点 —— 端点的
      主路径是"读快照"，否则会把读到的旧快照原样写进当天，快照永久停在旧数据。
    """
    now = time.time()
    if _GATE_WATCH["val"] and now - _GATE_WATCH["ts"] < 300:
        data = _GATE_WATCH["val"]
    else:
        import json as _json
        from app.database import db
        from app.mainforce.state import load_latest
        from app.mainforce import trade_gate
        # ⚠️ `load_latest` 返回的键是 `chip`（已解析 dict）且**不含 name**
        #   ⇒ 名字单独取一次（code→name 映射，MAX 兼容 PG/SQLite）。
        rows = db.fetch("SELECT code, MAX(name) AS name FROM mainforce_state GROUP BY code")
        # ★ 2026-10-11：只留个股 —— mainforce_state 继承 backtest_prices 的宇宙，
        #   含 31 个 ETF/指数（sh588000 等）⇒ 闸门语义不成立，绝不能进观察池
        codes = [r["code"] for r in (rows or []) if _is_stock_code(r["code"])]
        names = {r["code"]: r.get("name") for r in (rows or [])}
        mf = load_latest(codes) or {}
        # ★ 双信号交叉（2026-09-22，用户决策「接受静默 + 用双信号交叉」）：
        #   战法信号不推送（白名单空——实测单阳不破等负期望），但与闸门 ready 交叉
        #   的票是**两个独立体系同时看中**（闸门看主力/筹码/市况，战法看图形）
        #   ⇒ 在观察池里标注 + 支持「只看双信号」筛选。
        #   ⚠️ 走公共 `_load_signal_map()`（"读快照"路径也用它 ⇒ 避免两份实现漂移）
        sig_map, sig_date = _load_signal_map()

        items, n3, regime = [], 0, ""
        counts = {0: 0, 1: 0, 2: 0, 3: 0}      # ★ 全市场 ready 分布（gate 落库用）
        for c in codes:
            m = mf.get(c)
            if not m:
                continue
            try:
                s = trade_gate.summarize(trade_gate.evaluate(c, mf=m))
            except Exception:
                continue
            # ★ 分布统计必须在 `continue` **之前**（否则只统计到候选，全市场口径失真）
            counts[int(s.get("ready") or 0)] = counts.get(int(s.get("ready") or 0), 0) + 1
            if s.get("ready", 0) < 2:
                continue
            regime = s.get("regime") or regime
            if s["ready"] == 3:
                n3 += 1
            chip = m.get("chip") or {}
            if isinstance(chip, str):
                try:
                    chip = _json.loads(chip)
                except (ValueError, TypeError):
                    chip = {}
            items.append({
                "code": c, "name": names.get(c) or c,
                "ready": s["ready"], "label": s.get("label") or "",
                "hint": s.get("hint") or "",
                "missing": [i["label"] for i in s.get("items") or [] if not i["ok"]],
                "position_pct": s.get("position_pct"),
                "position_label": s.get("position_label") or "",
                "phase": m.get("phase"),
                # 阶段中文名 —— 直接取 `load_latest` 的输出（它内部用唯一映射源
                # `phases.PHASE_CN` 补好；2026-09-22 修「显示英文 sideways」时统一到那一层）
                "phase_cn": m.get("phase_cn") or "",
                "flow5_amt": m.get("flow5_amt"),
                # ★ 2026-10-10（P1-2）：连续净流入分档标签（此前 flow_consec 是孤儿字段，
                #   只有详情页"现场算 overlay"路径才有、且前端不渲染）。
                #   ⚠️ 只传分档与中文标签，**不传精确天数**——精确值受日批读取窗口封顶，
                #   详见 `mainforce/state.py` 的 `flow_consec` 列注释。
                "flow_consec_tier": m.get("flow_consec_tier") or "",
                "flow_consec_cn": m.get("flow_consec_cn") or "",
                # ★ 极端流入警示（2026-09-22）：阈值取自倒U曲线（`engine._score_flow5`）——
                #   >5 过峰值开始降分、>20 进打 0 分区（"散户陷阱"假设）。
                #   动机：闸门 A 条件（吸筹区）看"筹码结构 × 流入方向"，与倒U看"流入强度"
                #   是两个口径 ⇒ 强度 >20% 的票在观察池被列为"有根据"、在榜单却被降分，
                #   用户看到 +74% 容易误当利好 ⇒ 显式标注，避免误读。
                "flow5_level": ("" if m.get("flow5_amt") is None
                                else "extreme" if m["flow5_amt"] > 20
                                else "over" if m["flow5_amt"] > 5 else ""),
                "price_pos": chip.get("price_pos"),
                "winner_ratio": chip.get("winner_ratio"),
                "strategies": sig_map.get(c) or [],     # 双信号交叉（战法命中）
            })
        # 排序：就绪度优先，其次 5 日主力占额（资金强度）
        items.sort(key=lambda x: (-x["ready"],
                                  -(x["flow5_amt"] if x["flow5_amt"] is not None else -999)))
        data = {"regime": regime, "total": len(items), "ready3": n3,
                "counts": counts, "evaluated": sum(counts.values()),
                "strategy_date": str(sig_date)[:10] if sig_date else None,
                "strategy_hits": sum(1 for x in items if x["strategies"]),
                "items": items}
        _GATE_WATCH.update(ts=now, val=data)
    return data


def _snapshot_max_age_days() -> int:
    """快照可接受的最大陈旧度（自然日）—— 超过则回退实时重算。"""
    try:
        return max(1, int(os.environ.get("GATE_SNAPSHOT_MAX_AGE_DAYS", "5") or 5))
    except (TypeError, ValueError):
        return 5


# 读快照路径的进程内缓存（60s）—— 快照是**日频**数据，60s 内复用完全安全；
# 日批写库时会主动失效（`gate_history.snapshot` 末尾清本缓存）。
_SNAP_CACHE = {"ts": 0.0, "val": None}


def _gate_watch_from_snapshot():
    """【主路径】读 `gate_snapshot_history` 最新快照 ⇒ 毫秒级返回（2026-09-22）。

    为什么成立：就绪度与主力阶段都是**日频**数据（`mainforce_state` 日更）⇒ 盘中读
    「最近已完成交易日」的快照语义完全够；而实时重算要 ~40s（线上 Render 分钟级）。
    ★ 兼容：旧结构快照缺 `name/label/hint/missing/仓位` 时逐项降级（不报错）；
      `flow5_level` / `phase_cn` 由快照里的 `flow5_amt` / `phase` 现算（纯函数）；
      `strategies`（双信号）**实时 join** —— 战法扫描日可能比闸门快照更新。
    返回 None = 不可用（无快照 / 过期 / 异常）⇒ 调用方回退 `_gate_watch_live()`。
    """
    now = time.time()
    if _SNAP_CACHE["val"] and now - _SNAP_CACHE["ts"] < 60:
        return _SNAP_CACHE["val"]
    try:
        import json as _json
        from datetime import datetime as _dt

        import app.flash.rules as _rules
        from app.database import db
        from app.mainforce.phases import PHASE_CN as _PHASE_CN

        row = db.fetch_one("SELECT date, payload FROM gate_snapshot_history "
                           "ORDER BY date DESC LIMIT 1")
        if not row:
            return None
        snap_date = str(row.get("date"))[:10]
        # 新鲜度校验（口径与日批写入同源：最近已完成交易日）
        try:
            expect = str(_rules.latest_completed_trading_day())[:10]
            lag = (_dt.strptime(expect, "%Y-%m-%d").date()
                   - _dt.strptime(snap_date, "%Y-%m-%d").date()).days
            if lag > _snapshot_max_age_days():
                print(f"[gate-watch] 快照过期（{snap_date}，应至 {expect}）⇒ 回退实时重算")
                return None
        except (ValueError, TypeError):
            pass                       # 日期解析异常不阻断（按"可用"处理）
        pay = _json.loads(row.get("payload") or "{}")
        # 战法（双信号）：**优先用快照自带**（2026-09-22 起随快照写入）⇒ 零额外查询；
        #   仅旧结构快照（无 strategies 字段）才回退实时 join —— 实测那次查询要 **15.7s**
        #   （6 行大 JSON、无索引），是"读快照仍要 25s"的真凶 ⚠️
        cands = pay.get("candidates") or []
        if cands and any("strategies" in (x or {}) for x in cands[:3]):
            sig_map, sig_date = {}, pay.get("strategy_date")
        else:
            sig_map, sig_date = _load_signal_map()
        items = []
        for x in pay.get("candidates") or []:
            code = x.get("code")
            if not code:
                continue
            # ★ 2026-10-11：旧快照（修复前落库）可能已含 ETF（sh588000 等）⇒ 读取兜底
            if not _is_stock_code(code):
                continue
            flow5 = x.get("flow5_amt")
            phase = x.get("phase")
            items.append({
                "code": code,
                "name": x.get("name") or code,          # 旧结构无 name ⇒ 降级为代码
                "ready": x.get("ready"),
                "label": x.get("label") or "",
                "hint": x.get("hint") or "",
                "missing": x.get("missing") or [],
                "position_pct": x.get("position_pct"),
                "position_label": x.get("position_label") or "",
                "phase": phase,
                "phase_cn": x.get("phase_cn") or _PHASE_CN.get(phase or "", ""),
                "flow5_amt": flow5,
                "flow5_level": ("" if flow5 is None
                                else "extreme" if flow5 > 20
                                else "over" if flow5 > 5 else ""),
                "price_pos": x.get("price_pos"),
                "winner_ratio": x.get("winner_ratio"),
                # 快照自带优先；旧结构缺该字段时回退实时 join 的结果
                "strategies": (x.get("strategies")
                               if isinstance(x.get("strategies"), list)
                               else (sig_map.get(code) or [])),
            })
        items.sort(key=lambda z: (-(z.get("ready") or 0),
                                  -(z.get("flow5_amt")
                                    if z.get("flow5_amt") is not None else -999)))
        counts = {int(k): v for k, v in (pay.get("counts") or {}).items()
                  if str(k).isdigit()}
        result = {
            "regime": pay.get("regime") or "",
            "total": len(items),
            "ready3": sum(1 for z in items if z.get("ready") == 3),
            "counts": counts or {0: 0, 1: 0, 2: 0, 3: 0},
            "evaluated": pay.get("evaluated"),
            "strategy_date": str(sig_date)[:10] if sig_date else None,
            "strategy_hits": sum(1 for z in items if z["strategies"]),
            "source": "snapshot",
            "data_date": snap_date,
            "items": items,
        }
        _SNAP_CACHE.update(ts=now, val=result)
        return result
    except Exception as e:
        print(f"[gate-watch] 读快照失败，回退实时重算: {e}")
        return None


@router.get("/batch/gate-watch")
def gate_watch(limit: int = 80, live: bool = False):
    """买入闸门观察池：ready≥2（主力有根据 + 不追高，等市况/时机）的票 + 当前市况。

    返回 {regime,total,ready3,counts,evaluated,strategy_date,strategy_hits,
          source:'snapshot'|'live', data_date, items:[{code,name,ready,label,hint,
          missing,position_pct,position_label,phase,phase_cn,flow5_amt,flow5_level,
          price_pos,winner_ratio,strategies}]}

    ★ 2026-09-22 性能改造：主路径**读日批快照**（毫秒）；快照缺失/过期、或显式
      `live=true` 时才实时重算（~40s）。此前每个请求都全池重算 ⇒ 前端 20s 超时 ⇒
      用户看到"接口接不通 / 观察池空"（实测要 39.8s 才出）。
    ⚠️ 路径必须是**两段**（`/batch/gate-watch`）—— 单段会被本文件早先注册的
      `/{symbol}` 通配路由吞掉（返回 `200 {"error":"未找到股票 gate-watch"}`），
      详见 `_gate_watch_live` 上方的前身注释。
    """
    data = _gate_watch_from_snapshot() if not live else None
    if data is None:
        now = time.time()
        if _GATE_WATCH["val"] and now - _GATE_WATCH["ts"] < 300:
            data = _GATE_WATCH["val"]
        else:
            data = _gate_watch_live()
            data["source"] = "live"
            data["data_date"] = None
            _GATE_WATCH.update(ts=now, val=data)
    return {**data, "items": (data.get("items") or [])[:limit]}


@router.get("/batch/gate-watch/entry")
def gate_watch_entry(top: int = 20, gap_pct: float = 3.0):
    """买入入口（闸门 ready==3）应用**回测最高胜率策略**的择时过滤（只读观察）。

    ★ 2026-12-22（用户："数量有点多了，应用高胜率策略过滤 ready==3"）：
      `candidate_lab.py` 8 策略同候选集回测（2026-10-23~12-21，T+1 开盘/持 5 日/
      成本 0.3%）中「置信度Top5·高开>3%放弃」胜率最高 **56.8%**，也是唯一累计
      正收益（+2.73%、盈亏比 1.26、夏普 0.57）—— 相对「置信度Top5」基准
      （55.6%/−1.56%）的增量正来自**「高开>3%放弃」**这条择时规则。
      ⇒ 把该规则迁移到 ready==3：入场日（次日）开盘相对昨收高开 > gap_pct% 即剔除。

    【口径】高开 = 实时行情 `open / prev_close - 1`（与回测
      `candidate_lab.py:321-325` 的「入场日 open / 前一日 close − 1」同源）；
      无实时价（停牌/未开盘）⇒ 不填 0、不判通过，`gap_ok=None` 单列。
    【纪律】纯只读观察，**不进决策链、不推送、不改闸门**；描述性对比无显著性检验，
      样本窗口短，不可当结论（同 candidate_lab 红线）。
    """
    data = _gate_watch_from_snapshot()
    if data is None:
        now = time.time()
        if _GATE_WATCH["val"] and now - _GATE_WATCH["ts"] < 300:
            data = _GATE_WATCH["val"]
        else:
            data = _gate_watch_live()
            data["source"] = "live"
            data["data_date"] = None
    ready3 = [x for x in (data.get("items") or []) if int(x.get("ready") or 0) == 3]
    def _num(v):
        try:
            f = float(v)
            return f if f > 0 else None
        except (TypeError, ValueError):
            return None
    # 实时行情只读内存缓存（零外部请求；盘中由调度器每 ~120s 刷新）
    from app import tencent
    stocks = tencent.get_stocks_batch_cached([str(x.get("code")) for x in ready3])
    gap = max(0.0, min(20.0, float(gap_pct)))
    top_n = max(1, min(100, int(top)))
    out = []
    for x in ready3:
        c = str(x.get("code"))
        q = stocks.get(c) or {}
        op, pc = _num(q.get("open")), _num(q.get("prev_close"))
        gap_v = (round((op / pc - 1) * 100, 2)
                 if (op and pc and op > 0 and pc > 0) else None)
        gap_ok = None if gap_v is None else (gap_v <= gap)
        out.append({**x, "gap_pct": gap_v, "gap_ok": gap_ok,
                    "live_price": _num(q.get("price")),
                    "live_prev_close": pc, "live_open": op})
    # 高开过滤：明确超阈值的剔除；无实时价（收盘后/停牌/缓存空）**不误杀**，
    #   保留并按主力占额排序截断，单独计数 n_no_price（fail-open + 诚实标注）。
    kept = [x for x in out if x["gap_ok"] is not False]
    # 排序沿用 gate_watch（ready 降序 → flow5_amt 降序），取前 top_n
    return {
        "ok": True,
        "data_date": data.get("data_date"),
        "source": data.get("source"),
        "regime": data.get("regime"),
        "ready3": len(ready3),
        "gap_pct": gap, "top": top_n,
        "n_pass": len(kept),
        "n_drop_gap": sum(1 for x in out if x["gap_ok"] is False),
        "n_no_price": sum(1 for x in kept if x["gap_ok"] is None),
        "items": kept[:top_n],
        "basis": ("高开>3%放弃（candidate_lab 8 策略回测最高胜率 56.8%、唯一正累计 +2.73%）；"
                  "只读观察、非买入信号，无显著性检验，样本窗口短不可当结论"),
    }


@router.get("/batch/portfolio-radar")
def portfolio_radar_api():
    """持仓雷达：把散落各处的状态**按用户持仓聚合**（2026-09-23 用户提出）。

    动机：系统此前所有看板以**全市场**为主语（榜单/观察池/矛盾/盘中警示），持仓只在
    LLM prompt 与教练止损里出现 ⇒ 能答「156 只候选」，答不出「我手里那几只怎么样」。

    返回 {as_of, regime, strategy_date, watch_date, summary, market, items:[...]}
    `items[].alerts` 是核心：**每条都指向某个既有模块的既有结论**（闸门就绪 / 主力阶段 /
    战法命中 / 观察池 / 矛盾点名板块 / 涨跌），不引入新判据（防"第五套口径"）。

    ★ 定位：**状态展示与提示聚合**，不是买卖信号（同 `trade_gate.summarize` 的纪律）。
    ★ 路径两段（`/batch/*`）：避开本文件早先注册的 `/{symbol}` 单段通配（9-22 踩坑）。
    ★ 性能：全部读既有落库数据，不重算全市场；进程内缓存 + 后台预热
      （`flash.scheduler.portfolio_radar_warm_loop`）⇒ 热缓存实测 **1.3s**。
    """
    from app import portfolio_radar
    return portfolio_radar.build()


@router.get("/batch/industry-map")
def batch_industry_map(codes: str = Query(..., description="逗号分隔的股票代码")):
    """批量查所属行业（细分主行业 + 层级链）—— 2026-09-23 榜单三 tab 展示「板块」用。

    ★ 为什么单独开一个端点，而不塞进 batch/top、gate-watch、shadow-rank 的返回：
      三处返回结构各异（且 gate-watch 主路径读的是**日批快照**）⇒ 散点插入既要改
      快照结构、又会引入回归风险。行业是**慢变数据**（东财映射，随日批更新），
      前端页面级缓存一份即可 ⇒ 用一次轻请求（50~200 只 ≈ 1KB）换零改动风险。
    ★ 路径必须是**两段**（`/batch/industry-map`）：单段会被本文件早先注册的
      `/{symbol}` 通配路由吞掉（2026-09-22 踩坑实锤，见 `_gate_watch_live` 上方注释）。
    返回 {code: {industry: 主行业, chain: [层级链]}}
    """
    code_list = [c.strip() for c in (codes or "").split(",") if c.strip()]
    if not code_list:
        return {}
    return {c: v for c, v in _industry_map(code_list[:400]).items() if v}
