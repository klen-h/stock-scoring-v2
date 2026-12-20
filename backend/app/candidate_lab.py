# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】候选策略对比实验室（P0，2026-12-20）—— 纯研究，不进决策链
================================================================================
背景（用户）：
  "当某一天出现大量符合条件的候选个股时，如何判断是否买入以及何时买入。
   支持多种选股与择时策略并回测，输出收益/风险/胜率/回撤等对比结论。"

P0 只做一件事：**同一批候选、同一套撮合口径下，比较不同"排序/筛选/时点"策略**。

一、统一候选集（同一输入）
  `strategy_results` 当日所有战法命中的并集（按 code 去重）。实测 65 个扫描日，
  日均约 47 只、最多 104 只 —— 正是"候选很多"的场景。

二、统一撮合口径（同一把尺）
  - 信号日 = scan_date（仅保留交易日）
  - 入场 = T+1 开盘（`entry_offset=1` 默认；择时变体可 T+2）
  - 退出 = 固定持有 `hold_days`（默认 5 个交易日，买入日算第 1 天）收盘
  - 成本 = `backtest.engine.DEFAULT_COSTS["stock"]` 双边合计约 0.30%
  - 收益 = 等权：每天策略所选股票当日收益取等权均值，复利成净值
  - 不做止损/止盈（口径统一优先；止损差异留给后续阶段）

三、比较的策略（8 个）
  1. all_equal          全买等权（候选池基准）
  2. random5            随机 5 只（随机基准，按日期固定种子可复现）
  3. conf_top5          置信度 Top5
  4. score_top5         综合评分 Top5（stock_facts_wide.score_total）
  5. flow_top5          主力净流入 Top5（flow5_amt_yi）
  6. conf_div5          置信度 Top5 · 行业分散（每行业最多 1 只）
  7. conf_top5_gap3     置信度 Top5 · 次日高开>3% 放弃（择时）
  8. conf_top5_t2       置信度 Top5 · T+2 开盘买入（择时）

四、红线
  · **纯研究**：只读 `strategy_results` / `stock_facts_wide` / `backtest_prices`，
    不写任何生产表、不改评分/闸门/regime/模拟盘。
  · 结论只是**描述性对比**：没有置信区间、没有多比较校正、没有前瞻样本 ⇒
    不得把"回测第一名"直接接进决策链（要进需按 PLAN_NEXT 预登记纪律走）。
  · 样本量小、日期窗口短时明确标注 `sample_warning`。
================================================================================
"""
import json
import random
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app.backtest.engine import DEFAULT_COSTS
from app.database import db

_COST = DEFAULT_COSTS["stock"]
_TOTAL_COST = (_COST["commission"] * 2 + _COST["slippage"] * 2 + _COST["stamp"])

HOLD_DAYS_DEFAULT = 5
TOP_N_DEFAULT = 5
BENCHMARK_CODE = "sh000001"
DISCLAIMER = ("描述性对比：统一候选/统一入场(T+1开盘)/统一持有/统一成本；"
              "未做显著性检验与多比较校正，样本窗口短时不可当结论。纯研究，不进决策链。"
              "总收益为每日等权组合（含空仓日 0 收益）复利，与「平均单笔收益」的加权口径不同。")

STRATEGIES: List[Dict] = [
    {"key": "all_equal", "label": "全买等权（基准）", "mode": "all"},
    {"key": "random5", "label": "随机5只（基准）", "mode": "random"},
    {"key": "conf_top5", "label": "置信度Top5", "mode": "field", "field": "confidence"},
    {"key": "score_top5", "label": "综合评分Top5", "mode": "field", "field": "score_total"},
    {"key": "flow_top5", "label": "主力净流入Top5", "mode": "field", "field": "flow5_amt_yi"},
    {"key": "conf_div5", "label": "置信度Top5·行业分散", "mode": "div"},
    {"key": "conf_top5_gap3", "label": "置信度Top5·高开>3%放弃", "mode": "field",
     "field": "confidence", "gap_filter": 0.03},
    {"key": "conf_top5_t2", "label": "置信度Top5·T+2开盘", "mode": "field",
     "field": "confidence", "entry_offset": 2},
]


def _bj_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


# ══════════════════════════════════════════════════════════════════════════
#  数据读取
# ══════════════════════════════════════════════════════════════════════════

def _load_scan_rows(start: str, end: str) -> List[Dict]:
    """只取需要的字段（不把 results_json 里的 klines 搬回来）。

    ⚠️ `results_json` 是 text 列，里面含每只票的完整 klines（很大）——
    直接 `SELECT results_json` 会拉爆连接（实测 SSL closed）。
    用 `LATERAL jsonb_array_elements` 在库内拆开只取 code/name/confidence。
    """
    rows = db.fetch(
        """
        SELECT scan_date, strategy_name,
               e->>'code' AS code, e->>'name' AS name,
               (e->>'confidence')::float AS confidence
        FROM strategy_results,
             LATERAL jsonb_array_elements(results_json::jsonb) e
        WHERE scan_date >= %s AND scan_date <= %s
          AND count > 0
          AND jsonb_typeof(results_json::jsonb) = 'array'
        """, (start, end)) or []
    return [dict(r) for r in rows]


def load_candidates(start: str, end: str) -> Tuple[Dict[str, List[Dict]], Dict]:
    """加载并合并候选：`{date: [{code,name,confidence,strategies}]}` + 统计。"""
    rows = _load_scan_rows(start, end)
    by_day: Dict[str, Dict[str, Dict]] = defaultdict(dict)
    for r in rows:
        d = str(r.get("scan_date") or "")[:10]
        code = str(r.get("code") or "").strip()[:6]
        if not d or not code:
            continue
        item = by_day[d].setdefault(code, {
            "code": code, "name": str(r.get("name") or ""), "confidence": None,
            "strategies": [],
        })
        sn = str(r.get("strategy_name") or "")
        if sn and sn not in item["strategies"]:
            item["strategies"].append(sn)
        try:
            cf = float(r.get("confidence")) if r.get("confidence") is not None else None
        except (TypeError, ValueError):
            cf = None
        if cf is not None and (item["confidence"] is None or cf > item["confidence"]):
            item["confidence"] = cf
    days: Dict[str, List[Dict]] = {}
    for d in sorted(by_day):
        days[d] = sorted(by_day[d].values(), key=lambda x: x["code"])
    counts = [len(v) for v in days.values()]
    stats = {
        "days": len(days),
        "avg_per_day": round(sum(counts) / len(counts), 1) if counts else 0,
        "max_per_day": max(counts) if counts else 0,
    }
    return days, stats


def _facts_min_date() -> str:
    try:
        r = db.fetch_one("SELECT MIN(date) AS d FROM stock_facts_wide")
        return str((r or {}).get("d") or "")[:10]
    except Exception as e:
        print(f"[candidate_lab] facts min date failed: {str(e)[:60]}")
        return ""


def facts_day_available(day: str) -> Optional[bool]:
    """`stock_facts_wide` 当日是否有行：True/False；**查询失败返回 None**（≠ 当日没数据）。

    ★ 影子台账靠它区分「事实宽表当日缺日」与「库抖动」——两者都不许把
      score/flow 策略退化成置信度排序后当真记录（2026-12-20 审查）。
    """
    try:
        r = db.fetch_one("SELECT 1 AS x FROM stock_facts_wide WHERE date = %s LIMIT 1", (day,))
        return bool(r)
    except Exception as e:
        print(f"[candidate_lab] facts_day_available failed: {str(e)[:70]}")
        return None


def load_facts(codes: List[str], start: str, end: str,
               strict: bool = False) -> Dict[Tuple[str, str], Dict]:
    """当日评分/资金/行业特征：`{(date, code): {score_total, flow5_amt_yi, industry}}`。

    `strict=True`（影子台账用）：查询失败**抛出**而不是静默返回 `{}` ——
    空 facts 会让 score/flow 排序退化成置信度排序，记进前瞻样本就是污染。
    """
    uniq = list(dict.fromkeys([c for c in codes if c]))
    if not uniq:
        return {}
    ph = ",".join(["%s"] * len(uniq))
    try:
        rows = db.fetch(
            f"SELECT date, code, score_total, flow5_amt_yi, industry "
            f"FROM stock_facts_wide WHERE date >= %s AND date <= %s AND code IN ({ph})",
            (start, end) + tuple(uniq)) or []
    except Exception as e:
        if strict:
            raise
        print(f"[candidate_lab] facts query failed: {str(e)[:70]}")
        return {}
    out: Dict[Tuple[str, str], Dict] = {}
    for r in rows:
        d, c = str(r.get("date") or "")[:10], str(r.get("code") or "")[:6]
        if not d or not c:
            continue
        out[(d, c)] = {
            "score_total": _num(r.get("score_total")),
            "flow5_amt_yi": _num(r.get("flow5_amt_yi")),
            "industry": str(r.get("industry") or ""),
        }
    return out


def load_prices(codes: List[str], start: str) -> Tuple[Dict[str, Dict[str, Dict]], List[str]]:
    """取候选票 + 基准指数的日线：`({code: {date: {open, close}}}, 交易日序列)`。

    日历用 sh000001（与 `pick_signals` 一致）；不设上界 —— 用库里最新日期，便于 T+5 到期判断。
    """
    uniq = list(dict.fromkeys([c for c in codes if c]))
    cal_rows = db.fetch(
        "SELECT DISTINCT date FROM backtest_prices WHERE code=%s AND date >= %s "
        "ORDER BY date", (BENCHMARK_CODE, start)) or []
    cal = [str(r.get("date") or "")[:10] for r in cal_rows if r.get("date")]
    if not uniq:
        return {}, cal
    all_codes = uniq + ([BENCHMARK_CODE] if BENCHMARK_CODE not in uniq else [])
    ph = ",".join(["%s"] * len(all_codes))
    rows = db.fetch(
        f"SELECT code, date, open, close FROM backtest_prices "
        f"WHERE code IN ({ph}) AND date >= %s ORDER BY date",
        tuple(all_codes) + (start,)) or []
    prices: Dict[str, Dict[str, Dict]] = {}
    for r in rows:
        c, d = str(r.get("code") or ""), str(r.get("date") or "")[:10]
        if not c or not d:
            continue
        o, cl = _num(r.get("open")), _num(r.get("close"))
        if o is None and cl is None:
            continue
        prices.setdefault(c, {})[d] = {"open": o, "close": cl}
    return prices, cal


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return f
    except (TypeError, ValueError):
        return None


# ══════════════════════════════════════════════════════════════════════════
#  选股（排序）逻辑
# ══════════════════════════════════════════════════════════════════════════

def _feature(c: Dict, fact: Optional[Dict], field: str) -> Optional[float]:
    if field == "confidence":
        return _num(c.get("confidence"))
    if fact:
        return _num(fact.get(field))
    return None


def select_codes(strat: Dict, cands: List[Dict], facts: Dict, day: str,
                 top_n: int = TOP_N_DEFAULT) -> List[str]:
    """某日按策略选出股票代码列表（不保证未来可成交，只做排序）。"""
    mode = strat.get("mode")
    if not cands:
        return []
    if mode == "all":
        return [c["code"] for c in cands]
    if mode == "random":
        rng = random.Random(f"{day}|{top_n}")
        codes = [c["code"] for c in cands]
        return rng.sample(codes, min(top_n, len(codes)))
    if mode == "div":
        ordered = sorted(
            cands,
            key=lambda c: (_num(c.get("confidence")) is None,
                           -(_num(c.get("confidence")) or 0), c["code"]))
        seen, out = set(), []
        for c in ordered:
            fact = facts.get((day, c["code"])) or {}
            ind = fact.get("industry") or "未知"
            if ind in seen:
                continue
            seen.add(ind)
            out.append(c["code"])
            if len(out) >= top_n:
                break
        return out
    # mode == "field"
    field = strat.get("field") or "confidence"

    def _key(c: Dict):
        fact = facts.get((day, c["code"])) or {}
        v = _feature(c, fact, field)
        return (v is None, -(v or 0), -(c.get("confidence") or 0), c["code"])

    return [c["code"] for c in sorted(cands, key=_key)[:top_n]]


# ══════════════════════════════════════════════════════════════════════════
#  回测（统一撮合）
# ══════════════════════════════════════════════════════════════════════════

def simulate_strategy(days: Dict[str, List[Dict]], prices: Dict[str, Dict[str, Dict]],
                      cal: List[str], facts: Dict, strat: Dict,
                      hold_days: int = HOLD_DAYS_DEFAULT,
                      top_n: int = TOP_N_DEFAULT) -> Dict:
    """单一策略的统一撮合模拟；返回交易列表、每日收益与跳过统计。"""
    cal_idx = {d: i for i, d in enumerate(cal)}
    trades: List[Dict] = []
    daily: Dict[str, List[float]] = defaultdict(list)
    skipped = {"gap": 0, "no_price": 0, "unmatured": 0, "non_trading_day": 0}

    for day in sorted(days):
        if day not in cal_idx:
            skipped["non_trading_day"] += 1
            continue
        codes = select_codes(strat, days[day], facts, day, top_n)
        if not codes:
            continue
        si = cal_idx[day]
        off = int(strat.get("entry_offset") or 1)
        ei = si + off
        if ei >= len(cal):
            skipped["unmatured"] += len(codes)
            continue
        ed = cal[ei]
        for code in codes:
            pq = prices.get(code) or {}
            ev = pq.get(ed) or {}
            eopen = _num(ev.get("open"))
            if eopen is None or eopen <= 0:
                skipped["no_price"] += 1
                continue
            if strat.get("gap_filter"):
                prev_close = _num((pq.get(cal[ei - 1]) or {}).get("close")) if ei > 0 else None
                if prev_close and prev_close > 0 and (eopen / prev_close - 1) > float(strat["gap_filter"]):
                    skipped["gap"] += 1
                    continue
            xi = ei + hold_days - 1
            if xi >= len(cal):
                skipped["unmatured"] += 1
                continue
            xd = cal[xi]
            xclose = _num((pq.get(xd) or {}).get("close"))
            if xclose is None or xclose <= 0:
                skipped["no_price"] += 1
                continue
            net = ((xclose / eopen) * (1 - _TOTAL_COST) - 1) * 100
            trades.append({"date": day, "code": code, "entry_date": ed,
                           "exit_date": xd, "entry": round(eopen, 3),
                           "exit": round(xclose, 3), "ret": round(net, 2)})
            # 逐日收益路径（用于等权净值/回撤）
            for j in range(ei, xi + 1):
                d2 = cal[j]
                cj = _num((pq.get(d2) or {}).get("close"))
                if cj is None or cj <= 0:
                    continue
                if j == ei:
                    r = (cj / eopen - 1) * 100
                else:
                    cprev = _num((pq.get(cal[j - 1]) or {}).get("close"))
                    r = ((cj / cprev - 1) * 100) if cprev and cprev > 0 else 0.0
                if j == xi:
                    r = ((1 + r / 100) * (1 - _TOTAL_COST) - 1) * 100
                daily[d2].append(r)
    return {"trades": trades, "daily": dict(daily), "skipped": skipped}


# ══════════════════════════════════════════════════════════════════════════
#  指标
# ══════════════════════════════════════════════════════════════════════════

def equity_stats(daily: Dict[str, List[float]], cal: List[str],
                 start: str, end: str) -> Dict:
    """按等权组合计算净值/回撤/夏普（区间内无持仓日按 0 收益计入）。"""
    days = [d for d in cal if start <= d <= end]
    if not days:
        return {"total_return": 0.0, "max_drawdown": 0.0, "sharpe": None,
                "vol_annual": None, "trading_days": 0}
    eq, peak, mdd = 1.0, 1.0, 0.0
    rets: List[float] = []
    active = 0
    for d in days:
        vals = daily.get(d) or []
        if vals:
            active += 1
            r = (sum(vals) / len(vals)) / 100.0
        else:
            r = 0.0
        rets.append(r)
        eq *= (1 + r)
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak if peak > 0 else 0.0
        if dd > mdd:
            mdd = dd
    sd = statistics.pstdev(rets) if len(rets) > 1 else 0.0
    sharpe = None
    if sd > 0:
        rf_daily = 0.02 / 244.0
        sharpe = round((statistics.mean(rets) - rf_daily) / sd * (244 ** 0.5), 2)
    return {"total_return": round((eq - 1) * 100, 2),
            "max_drawdown": round(mdd * 100, 2),
            "sharpe": sharpe,
            "vol_annual": round(sd * (244 ** 0.5) * 100, 2) if sd > 0 else None,
            "active_days": active, "trading_days": len(days)}


def trade_stats(trades: List[Dict]) -> Dict:
    rets = [float(t["ret"]) for t in trades if t.get("ret") is not None]
    n = len(rets)
    if not n:
        return {"n": 0, "win_rate": None, "avg_ret": None, "median_ret": None,
                "profit_factor": None, "max_win": None, "max_loss": None,
                "avg_win": None, "avg_loss": None}
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else None
    return {
        "n": n,
        "win_rate": round(len(wins) / n * 100, 1),
        "avg_ret": round(statistics.mean(rets), 2),
        "median_ret": round(statistics.median(rets), 2),
        "profit_factor": pf,
        "max_win": round(max(rets), 2),
        "max_loss": round(min(rets), 2),
        "avg_win": round(statistics.mean(wins), 2) if wins else None,
        "avg_loss": round(statistics.mean(losses), 2) if losses else None,
    }


def _benchmark(prices: Dict[str, Dict[str, Dict]], cal: List[str],
               start: str, end: str) -> Dict:
    """上证指数同期买入持有（等权基准的参照物）。"""
    pq = prices.get(BENCHMARK_CODE) or {}
    days = [d for d in cal if start <= d <= end and _num((pq.get(d) or {}).get("close"))]
    if len(days) < 2:
        return {"name": "上证指数", "total_return": None, "max_drawdown": None}
    c0 = _num(pq[days[0]]["close"])
    c1 = _num(pq[days[-1]]["close"])
    peak, mdd = c0, 0.0
    for d in days:
        c = _num(pq[d]["close"])
        peak = max(peak, c)
        mdd = max(mdd, (peak - c) / peak)
    return {"name": "上证指数", "total_return": round((c1 / c0 - 1) * 100, 2),
            "max_drawdown": round(mdd * 100, 2)}


def run_compare(days: int = 60, hold_days: int = HOLD_DAYS_DEFAULT,
                top_n: int = TOP_N_DEFAULT, start: str = None, end: str = None) -> Dict:
    """P0 主入口：同候选集跑全部策略并返回对比结果（只读）。"""
    days = max(1, min(int(days or 60), 365))
    if not end:
        r = db.fetch_one("SELECT MAX(scan_date) AS d FROM strategy_results")
        end = str((r or {}).get("d") or "")[:10]
    if not end:
        return {"ok": False, "error": "strategy_results 无扫描记录"}
    if not start:
        start = (_bj_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    # 评分/资金特征从 2026-10-23 才有；早于它的日期会让 score/flow 策略退化成空排序
    fmin = _facts_min_date()
    facts_trim = bool(fmin and start < fmin)
    if facts_trim:
        start = fmin

    days_map, cand_stats = load_candidates(start, end)
    if not days_map:
        return {"ok": False, "error": f"{start}~{end} 没有候选记录"}
    all_codes = sorted({c["code"] for lst in days_map.values() for c in lst})
    facts = load_facts(all_codes, start, end)
    prices, cal = load_prices(all_codes, start)
    # 只保留有交易日的信号日（周末扫描记录不算）
    cal_set = set(cal)
    days_map = {d: v for d, v in days_map.items() if d in cal_set}
    if not days_map:
        return {"ok": False, "error": "候选日期均不在交易日历内"}

    last_sig = max(days_map)
    # 统计区间截止到有效信号日（净值 = 策略持仓期间；到期日超出的自然没算）
    rows = []
    for strat in STRATEGIES:
        sim = simulate_strategy(days_map, prices, cal, facts, strat, hold_days, top_n)
        ts = trade_stats(sim["trades"])
        es = equity_stats(sim["daily"], cal, start, last_sig)
        rows.append({
            "key": strat["key"], "label": strat["label"],
            **ts, **es,
            "candidates_per_day": round(cand_stats.get("avg_per_day") or 0, 1),
            "skipped": sim["skipped"],
        })
    bench = _benchmark(prices, cal, start, last_sig)
    warn = ""
    if cand_stats["days"] < 15:
        warn = f"样本仅 {cand_stats['days']} 个候选日，结论不可用；至少需要 30+ 交易日"
    # ★ 2026-12-20：facts 为空时 score/flow/div 三个策略**静默退化**成置信度排序
    #   （此前只在控制台打一行，对比表看起来仍然"合法"）⇒ 显式写进 sample_warning。
    if not facts:
        warn = ((warn + "；") if warn else "") + (
            "stock_facts_wide 区间内无数据 ⇒ score_top5/flow_top5/conf_div5 已退化为"
            "置信度排序，这三行结果不可用")
    return {
        "ok": True,
        "period": {"start": start, "end": last_sig, "requested_days": days,
                   "facts_trimmed": facts_trim},
        "candidates": cand_stats,
        "params": {"hold_days": hold_days, "top_n": top_n,
                   "cost_total_pct": round(_TOTAL_COST * 100, 3)},
        "benchmark": bench,
        "strategies": rows,
        "sample_warning": warn,
        "disclaimer": DISCLAIMER,
    }
