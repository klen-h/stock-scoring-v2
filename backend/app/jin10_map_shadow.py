# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】消息映射「主力净流入Top5」独立前瞻影子（2026-12-20 预登记）—— 只观察，不进决策链
================================================================================
预登记文档：docs/plans/PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md（判据以文档为准，本模块是其唯一实现）

一、为什么需要它
  `jin10_map_lab` 的 8 映射日样本内回测（12-07~12-18）里，flow_top5 是 5 条规则中
  "事后挑出来的最好的一个"（NEAR：35 笔 / 54.3% / PF1.48 / +0.42%，胜率 95%CI 38~70%）。
  样本内挑最优 = 选择偏差 ⇒ 真实期望只能看**预登记之后**的新样本。

二、冻结口径（与样本内回测逐项相同：纯函数直接 import `jin10_map_lab`，不复制、不改）
  · 前瞻起点 FORWARD_START = 2026-12-21（12-18 及之前的映射日不进前瞻样本）
  · 映射股（按 code 去重）→ 可交易过滤（无行情/停牌/ST/一字涨停开盘）
    → 按 **D-1 收盘** stock_facts_wide.flow5_amt_yi 降序取前 5（同值按代码升序；无 facts 不参与）
  · D 开盘入场 → D 收盘退出（T+1 主口径，唯一口径）；双边成本 0.30%
  · 基准：all_equal（当日全部可交易映射股等权）/ random5（20 组固定种子均值，由冻结名单重放）
  · 裁决函数 = `jin10_map_lab.mapped_verdict`（阈值不放宽）；样本阶段与停止规则见 CRITERIA

三、写范围（红线）
  · 只写 jin10_map_shadow / jin10_map_shadow_day 两张表 + sync_meta 的两个键（日批 / 终判）；
    不碰任何生产表 / 评分 / 闸门 / regime / 模拟盘；外部源取到的行情**不回写** backtest_prices。
  · 不写早于 FORWARD_START 的行；is_forward=0 的行永远不进统计与裁决。
  · 终判（PASS/NEAR/FAIL/KILL）一旦产生即冻结：之后不再记录新日期（防"一直采样到好看为止"）。

四、采集纪律（不是判据；见预登记 §7）
  · 每个策略各自"首次记录为准"；D-1 facts 缺日 ⇒ flow_top5 先不记，等 facts 补上后补记；
  · 当日无映射 ⇒ 无信号不造行；D 日线未入库 ⇒ 不记录；
  · 选中的票 D 日无价 ⇒ pending，超过 MISSING_PRICE_GRACE 个交易日才判 skipped(no_price)。
================================================================================
"""
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app import candidate_lab as lab
from app import jin10_map_lab as mlab
from app.database import db

TABLE = "jin10_map_shadow"            # 选股与成交行（PK date, strategy, code）
TABLE_DAY = "jin10_map_shadow_day"    # 每日映射/过滤统计（PK date）
FINAL_KEY = "jin10_map_shadow_final"  # sync_meta：终判冻结键
BATCH_KEY = "jin10_map_shadow"        # sync_meta：日批任务键
_READY = False
_BJ = timezone(timedelta(hours=8))

# ── 冻结判据（预登记 §4；改这里必须新开预登记并重置前瞻起点，不许看前瞻结果改）──
FORWARD_START = "2026-12-21"
MIN_TRADES_INTERIM = mlab.MAPPED_MIN_TRADES      # 30（= 样本内回测的最小样本）
MIN_DAYS_INTERIM = mlab.MAPPED_MIN_DAYS          # 6
MIN_TRADES_PRIMARY = 60                          # 主判据点（预登记加严，不放宽）
MIN_DAYS_PRIMARY = 12
MIN_TRADES_EXTEND = 120                          # 主判据点判 NEAR 时允许的一次延长
MIN_DAYS_EXTEND = 24
STRATEGY = {"key": "flow_top5", "label": "主力净流入Top5", "base": "flow"}
BASELINE_ALL = {"key": "all_equal", "label": "全买等权（基准）", "base": "all"}
RANDOM_SEEDS = 20
HOLD_DAYS = mlab.HOLD_PRIMARY       # 1（D 开 → D 收）
COST_RATE = mlab.COST_RATE          # 0.003
TOP_N = mlab.TOP_N                  # 5
FINAL_CONCLUSIONS = ("PASS", "NEAR", "FAIL", "KILL")
CRITERIA = {
    "forward_start": FORWARD_START,
    "horizon": "T+1：映射日 D 开盘 → D 收盘（唯一口径）",
    "cost_round_trip_pct": mlab.COST_TOTAL_PCT,
    "top_n": TOP_N,
    "interim": {"min_trades": MIN_TRADES_INTERIM, "min_mapping_days": MIN_DAYS_INTERIM,
                "allowed": ["KILL"]},
    "primary": {"min_trades": MIN_TRADES_PRIMARY, "min_mapping_days": MIN_DAYS_PRIMARY},
    "extend_once_if_near": {"min_trades": MIN_TRADES_EXTEND,
                            "min_mapping_days": MIN_DAYS_EXTEND},
    "verdict": mlab.CRITERIA["mapped"],
    "final_freezes_sampling": True,
}
DISCLAIMER = ("消息映射 flow_top5 前瞻影子：预登记后的新样本，只观察、不进决策链。"
              "中期查看（≥30 笔且≥6 映射日）只许 KILL；PASS/NEAR 只在主判据点"
              "（≥60 笔且≥12 映射日）宣布。")

# ── 采集纪律 / 健康口径（**不是判据**，不参与裁决）──
BACKFILL_MAX_DAYS = 45        # 自愈补录最多回看 N 个自然日
BACKFILL_MAX_RUN = 10         # 单次补录最多处理 N 个映射日
MISSING_PRICE_GRACE = 5       # D 日无价：再等 N 个交易日仍无价才判 skipped
STALE_PENDING_TDAYS = 10      # 信号日距最近日历日超过 N 个交易日仍 pending ⇒ 久未回填
FACTS_MISSING_WARN_TDAYS = 10 # D-1 facts 缺行超过 N 个交易日 ⇒ 不再当 WARN，该日按无信号处理
EXTERNAL_FETCH_MAX = 60       # 单次运行最多对多少只票走外部行情兜底（防限流）
HEALTH_MISSING_STREAK = 2     # 连续 N 个映射日无记录 ⇒ 明确 warning
_BATCH_CUTOFF_HM = 2330       # 当晚 23:30 后仍未记录 ⇒ 不再当作"日批还在跑"


def _now() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S")


def _bj_date() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d")


def _default_day(now: Optional[datetime] = None) -> str:
    """日批默认记录日 = **最近一个已收盘的交易日**（`flash.rules.latest_completed_trading_day`，
    全项目"数据所属日期"的唯一口径）；凌晨 / 周末跑也不会把信号日打错。
    取不到时退回北京自然日 —— 随后会被"当日行情未入库"挡住，不会错记。"""
    try:
        from app.flash.rules import latest_completed_trading_day
        return str(latest_completed_trading_day(now) or "")[:10] or _bj_date()
    except Exception:
        return _bj_date()


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return f
    except (TypeError, ValueError):
        return None


def _retryable(error: str, **extra) -> Dict:
    return {"ok": False, "retryable": True, "error": error, **extra}


def ensure_table() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            date TEXT NOT NULL,
            strategy TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT, theme TEXT, direction TEXT, industry TEXT,
            flow REAL, rank INTEGER,
            is_forward INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            skip_reason TEXT,
            entry_date TEXT, entry_price REAL,
            exit_date TEXT, exit_price REAL,
            ret_pct REAL, ret_raw REAL, price_source TEXT,
            created_at TEXT, updated_at TEXT,
            PRIMARY KEY (date, strategy, code)
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE_DAY} (
            date TEXT NOT NULL,
            n_themes INTEGER, n_mapped INTEGER, n_valid INTEGER,
            excluded TEXT, facts_date TEXT,
            facts_missing INTEGER DEFAULT 0,
            is_forward INTEGER DEFAULT 0,
            created_at TEXT, updated_at TEXT,
            PRIMARY KEY (date)
        )
    """)
    _READY = True


# ══════════════════════════════════════════════════════════════════════════
#  纯函数（无 IO）：拍平 / 选股 / 成交回填 / 统计裁决
# ══════════════════════════════════════════════════════════════════════════

def mapping_items(mp: Dict) -> Tuple[Dict[str, Dict], int]:
    """把 `jin10_stock_map.load()` 的返回拍平成 {code: item}（与 `mlab.load_mappings` 逐字段相同）。"""
    themes = mp.get("themes") or []
    items: Dict[str, Dict] = {}
    for ti, t in enumerate(themes):
        for g in (t.get("groups") or []):
            for s in (g.get("stocks") or []):
                c = str(s.get("code") or "").strip()[:6]
                if not c or not c.isdigit():
                    continue
                if c in items:
                    continue
                items[c] = {
                    "code": c, "name": str(s.get("name") or c),
                    "theme_idx": ti, "theme": str(t.get("title") or ""),
                    "direction": str(t.get("direction") or ""),
                    "group": str(g.get("name") or ""),
                    "industry": str(s.get("industry") or ""),
                    "note": str(s.get("note") or ""),
                }
    return items, len(themes)


def prev_trading_day(cal: List[str], day: str) -> Optional[str]:
    """`day` 之前（严格小于）的最近一个交易日。"""
    pd = None
    for x in cal or []:
        if x >= day:
            break
        pd = x
    return pd


def day_plan(day: str, items: Dict[str, Dict], bars: Dict[str, Dict[str, Dict]],
             cal: List[str], facts: Dict[str, Dict]) -> Dict:
    """某映射日的选股计划（与 `mlab.simulate_mapped` 的选股**逐步相同**）。

    bars  = {code: {date: bar}}；facts = {code: {flow, score, industry}}（D-1 收盘）。
    `day` 必须在 `cal` 里（调用方保证；否则一字板过滤会因缺前收而漏判）。
    """
    bars_lst = {c: list(m.values()) for c, m in (bars or {}).items()}     # prepare_universe 收列表
    valid_by_date, excl, _ = mlab.prepare_universe({day: items}, bars_lst, cal)
    valid = list(valid_by_date.get(day) or [])
    pd_ = mlab._prev_day(cal, day)
    fday = {c: facts[c] for c in valid if pd_ and c in facts}
    sel = mlab.select_codes(STRATEGY, day, items, valid, fday) if valid else []
    return {"date": day, "facts_date": pd_, "n_mapped": len(items),
            "n_valid": len(valid), "excluded": dict(excl or {}), "valid": valid,
            "picks": [{"code": c, "rank": i + 1,
                       "flow": (fday.get(c) or {}).get("flow")}
                      for i, c in enumerate(sel)]}


def resolve_trade(day: str, code: str, name: str, pq: Optional[Dict[str, Dict]],
                  prev_day: Optional[str], cal_idx: Dict[str, int],
                  latest_i: int) -> Tuple[str, Optional[Dict], str]:
    """单笔回填决策 ⇒ ('filled', 成交明细, '') | ('skipped', None, 原因) | ('pending', None, 原因)。

    与回测同式：净收益 = (收/开) × (1 − COST_RATE) − 1。skipped 只在"确定不可能成交"时才下：
    停牌 / ST / 一字涨停开盘；D 日无价要等满 MISSING_PRICE_GRACE 个交易日才判 no_price。
    """
    i = cal_idx.get(day)
    if i is None:
        return "pending", None, "calendar_gap"          # 交易日却不在日历 ⇒ 等行情补齐
    if i > latest_i:
        return "pending", None, "not_due"
    b = (pq or {}).get(day) or {}
    o, c = _num(b.get("open")), _num(b.get("close"))
    why = mlab.tradable_reason(pq or {}, name, day, prev_day)
    if why == "no_bar" or not o or o <= 0 or not c or c <= 0:
        if latest_i - i <= MISSING_PRICE_GRACE:
            return "pending", None, "no_price_yet"      # 可能只是行情晚到，再等等
        return "skipped", None, "no_price"
    if why:
        return "skipped", None, why                     # paused / st / limit_up_open
    return "filled", {"entry_date": day, "exit_date": day,
                      "entry_price": round(o, 4), "exit_price": round(c, 4),
                      "ret_pct": round(((c / o) * (1 - COST_RATE) - 1) * 100, 2),
                      # 未舍入的净收益：净值曲线/夏普用它（与回测 simulate_mapped 的 daily 同式），
                      # 成交明细统计用舍入后的 ret_pct（与回测的 trades 同式）
                      "ret_raw": round(((c / o) * (1 - COST_RATE) - 1) * 100, 6)}, ""


def stage_for(n: int, n_days: int) -> str:
    """样本阶段（只看 flow_top5 的已成交笔数 / 有成交的映射日数）。"""
    if n >= MIN_TRADES_EXTEND and n_days >= MIN_DAYS_EXTEND:
        return "extend"
    if n >= MIN_TRADES_PRIMARY and n_days >= MIN_DAYS_PRIMARY:
        return "primary"
    if n >= MIN_TRADES_INTERIM and n_days >= MIN_DAYS_INTERIM:
        return "interim"
    return "collecting"


def conclusion_for(stage: str, verdict: str) -> Tuple[str, str]:
    """预登记的结论口径 ⇒ (结论, 说明)。只有终判（PASS/NEAR/FAIL/KILL）会冻结采样。"""
    if stage == "collecting":
        return ("OBSERVING",
                f"样本未达中期查看门槛（≥{MIN_TRADES_INTERIM} 笔且≥{MIN_DAYS_INTERIM} 映射日），只报进度")
    if stage == "interim":
        if verdict == "KILL":
            return "KILL", "中期查看触发 KILL（止损式提前终止）⇒ 停止采样"
        return ("OBSERVING",
                f"中期查看：当前 {verdict}；按预登记此处只允许 KILL 提前终止，"
                f"PASS/NEAR 须等主判据点（≥{MIN_TRADES_PRIMARY} 笔且≥{MIN_DAYS_PRIMARY} 映射日）")
    if stage == "primary" and verdict == "NEAR":
        return ("OBSERVING",
                f"主判据点判 NEAR ⇒ 按预登记延长一次（≥{MIN_TRADES_EXTEND} 笔且≥{MIN_DAYS_EXTEND} 映射日）"
                "后再终判，不改阈值")
    return verdict, ("延长采样后终判" if stage == "extend" else "主判据点终判")


def random5_stats(valid_by_day: Dict[str, List[str]],
                  all_rows_by_day: Dict[str, Dict[str, Dict]],
                  cal: List[str], start: str, end: str,
                  seeds: int = RANDOM_SEEDS) -> Dict:
    """随机5基准 —— 与 `mlab.simulate_random_baseline` **同式**。

    当日可交易名单（= 冻结的 all_equal 行）按与回测相同的固定种子 `map|日期|seed` 重放，
    不落库、可复现；只取已成交（有价）的行，与回测的 no_price 处理一致。
    """
    all_trades: List[Dict] = []
    seed_stats: List[Dict] = []
    for k in range(seeds):
        strat = {"key": "random5", "base": "random", "seed": k}
        trades: List[Dict] = []
        daily: Dict[str, List[float]] = defaultdict(list)
        for d in sorted(valid_by_day):
            valid = valid_by_day[d]
            if not valid:
                continue
            for c in mlab.select_codes(strat, d, {}, valid, {}):
                r = (all_rows_by_day.get(d) or {}).get(c)
                if not r or r.get("status") != "filled" or r.get("ret_pct") is None:
                    continue
                v = float(r["ret_pct"])
                trades.append({"date": d, "code": c, "ret": v})
                daily[d].append(float(r["ret_raw"]) if r.get("ret_raw") is not None else v)
        st = mlab._stats_for(trades, daily, cal, start, end)
        if st.get("n"):
            seed_stats.append(st)
            all_trades.extend(trades)
    if not seed_stats:
        return {"n": 0, "n_days": 0, "win_rate": None, "avg_ret": None,
                "profit_factor": None, "total_return": None, "max_drawdown": None,
                "sharpe": None, "win_ci95": [None, None], "wins": 0,
                "seeds": seeds, "seed_pooled_n": 0}
    ts = lab.trade_stats(all_trades)
    mean_n = sum(s["n"] for s in seed_stats) / len(seed_stats)
    mean_days = sum(s["n_days"] for s in seed_stats) / len(seed_stats)
    wins_est = int(round((ts.get("win_rate") or 0) * mean_n / 100))
    with_sharpe = [s for s in seed_stats if s.get("sharpe") is not None]
    return {
        **ts, "n": int(round(mean_n)), "n_days": int(round(mean_days)),
        "wins": wins_est, "win_ci95": mlab.wilson_ci(wins_est, int(round(mean_n))),
        "total_return": round(sum(s["total_return"] for s in seed_stats) / len(seed_stats), 2),
        "max_drawdown": round(sum(s["max_drawdown"] for s in seed_stats) / len(seed_stats), 2),
        "sharpe": (round(sum(s["sharpe"] for s in with_sharpe) / len(with_sharpe), 2)
                   if with_sharpe else None),
        "seeds": seeds, "seed_pooled_n": ts.get("n"),
    }


def evaluate(rows: List[Dict], cal: List[str], start: str, end: str) -> Dict:
    """纯统计 + 裁决。rows = 前瞻选股行；只统计 status='filled'。

    ⇒ {"strategies": [flow_top5, all_equal, random5], "stage", "conclusion", "conclusion_text"}
    """
    by_s: Dict[str, List[Dict]] = defaultdict(list)
    valid_by_day: Dict[str, List[str]] = defaultdict(list)
    all_rows_by_day: Dict[str, Dict[str, Dict]] = defaultdict(dict)
    for r in rows:
        d, c, sk = str(r.get("date") or "")[:10], str(r.get("code") or "")[:6], str(r.get("strategy") or "")
        by_s[sk].append(r)
        if sk == BASELINE_ALL["key"]:
            valid_by_day[d].append(c)
            all_rows_by_day[d][c] = r
    for d in valid_by_day:
        valid_by_day[d].sort()                 # 回测的可交易名单 = 按代码升序
    out: List[Dict] = []
    for strat in (STRATEGY, BASELINE_ALL):
        rs = by_s.get(strat["key"]) or []
        trades, daily = [], defaultdict(list)
        for r in rs:
            if r.get("status") == "filled" and r.get("ret_pct") is not None:
                d = str(r.get("date") or "")[:10]
                v = float(r["ret_pct"])
                trades.append({"date": d, "code": str(r.get("code") or ""), "ret": v})
                daily[d].append(float(r["ret_raw"]) if r.get("ret_raw") is not None else v)
        sk_reasons: Dict[str, int] = defaultdict(int)
        for r in rs:
            if r.get("status") == "skipped":
                sk_reasons[str(r.get("skip_reason") or "skipped")] += 1
        out.append({**mlab._stats_for(trades, daily, cal, start, end),
                    "key": strat["key"], "label": strat["label"],
                    "signal_days": len({str(r.get("date") or "")[:10] for r in rs}),
                    "n_pending": sum(1 for r in rs if r.get("status") == "pending"),
                    "n_skipped": sum(sk_reasons.values()), "skip_reasons": dict(sk_reasons)})
    rnd = random5_stats(valid_by_day, all_rows_by_day, cal, start, end)
    rnd.update({"key": "random5", "label": "随机5只·20组均值（基准）", "signal_days": len(valid_by_day),
                "n_pending": sum(1 for rs in all_rows_by_day.values() for r in rs.values()
                                 if r.get("status") == "pending"),
                "n_skipped": sum(1 for rs in all_rows_by_day.values() for r in rs.values()
                                 if r.get("status") == "skipped"),
                "skip_reasons": {}})
    out.append(rnd)
    by_key = {x["key"]: x for x in out}
    for m in out:
        v, why = mlab.mapped_verdict(m["key"], m, by_key.get("all_equal"), by_key.get("random5"))
        m["verdict"] = v
        m["verdict_reason"] = why
    flow = by_key[STRATEGY["key"]]
    stage = stage_for(int(flow.get("n") or 0), int(flow.get("n_days") or 0))
    concl, text = conclusion_for(stage, str(flow.get("verdict") or ""))
    return {"strategies": out, "stage": stage, "conclusion": concl,
            "conclusion_text": text}


# ══════════════════════════════════════════════════════════════════════════
#  IO：数据读取
# ══════════════════════════════════════════════════════════════════════════

def _calendar(start: str = None) -> List[str]:
    """交易日历（sh000001 日线日期），不设上界。"""
    lo = start or (datetime.strptime(FORWARD_START, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
    rows = db.fetch(
        "SELECT DISTINCT date FROM backtest_prices WHERE code=%s AND date >= %s "
        "ORDER BY date", (lab.BENCHMARK_CODE, lo)) or []
    return [str(r.get("date") or "")[:10] for r in rows if r.get("date")]


def _mapping(day: str) -> Optional[Dict]:
    """该日的个股映射；当日没有（回退到更早日期 / 空）⇒ None（当日无信号，不造行）。"""
    from app import jin10_stock_map as jsm
    mp = jsm.load(day)
    if str(mp.get("date") or "")[:10] != str(day)[:10] or mp.get("fallback"):
        return None
    if not (mp.get("themes") or []):
        return None
    return mp


def _mapping_days(lo: str, hi: str) -> List[str]:
    try:
        return [str(r.get("date") or "")[:10] for r in (db.fetch(
            "SELECT DISTINCT date FROM jin10_stock_map WHERE date >= %s AND date <= %s "
            "ORDER BY date", (lo, hi)) or []) if r.get("date")]
    except Exception:
        return []


def _facts_for(codes: List[str], pd_: str) -> Tuple[Dict[str, Dict], Optional[bool]]:
    """D-1 事实宽表 → ({code: {flow, score, industry}}, avail)。

    avail：True=当日有行；False=当日缺行（flow_top5 当日无信号）；None=查询失败（瞬时故障）。
    ⚠️ 字段名转换：`candidate_lab.load_facts` 给的是 flow5_amt_yi/score_total，
       而 `jin10_map_lab.select_codes` 读的是 flow/score —— 不转换会让排序特征全空、选股恒为空
       （2026-12-20 样本内等价性检查时发现）。
    """
    avail = lab.facts_day_available(pd_)
    if avail is not True:
        return {}, avail
    raw = lab.load_facts(codes, pd_, pd_, strict=True) or {}
    out: Dict[str, Dict] = {}
    for (_d, c), v in raw.items():
        out[str(c)] = {"flow": (v or {}).get("flow5_amt_yi"),
                       "score": (v or {}).get("score_total"),
                       "industry": (v or {}).get("industry")}
    return out, True


def _external_bars(codes: List[str], start: str) -> Dict[str, List[Dict]]:
    """外部行情兜底（不回写库）：项目数据层（东财/腾讯，先 1 只探路）→ 新浪日线。"""
    from app.backtest import data as bd
    import requests
    got: Dict[str, List[Dict]] = {}
    remaining = list(codes)
    if remaining and not bd.DISABLE_EASTMONEY and time.time() >= bd._tencent_blocked_until:
        first = remaining[0]
        try:
            rr = bd.fetch_history(first, years=1, start=start) or []
        except Exception as e:
            print(f"[map_shadow] project fetch {first} failed: {str(e)[:60]}")
            rr = []
        if rr:
            got[first] = mlab._norm_rows(rr)
            remaining = remaining[1:]
            while remaining and not bd.DISABLE_EASTMONEY and time.time() >= bd._tencent_blocked_until:
                c = remaining[0]
                try:
                    rr = bd.fetch_history(c, years=1, start=start) or []
                except Exception as e:
                    print(f"[map_shadow] project fetch {c} failed: {str(e)[:60]}")
                    rr = []
                if not rr:
                    break
                got[c] = mlab._norm_rows(rr)
                remaining = remaining[1:]
                time.sleep(0.05)
    if remaining:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0",
                             "Referer": "https://finance.sina.com.cn"})
        for c in remaining:
            rr = [x for x in (mlab._fetch_sina(c, sess) or []) if str(x.get("date") or "") >= start]
            if rr:
                got[c] = rr
            time.sleep(0.03)
    return got


def load_bars(codes: List[str], start: str, must_have: str = None,
              allow_external: bool = True) -> Tuple[Dict[str, Dict[str, Dict]], Dict[str, str]]:
    """{code: {date: bar}} + {code: 来源}。`backtest_prices` 优先；缺 `must_have` 当日线的票走外部兜底。"""
    uniq = sorted({str(c)[:6] for c in codes if c})
    out: Dict[str, Dict[str, Dict]] = {}
    src: Dict[str, str] = {}
    if not uniq:
        return out, src
    ph = ",".join(["%s"] * len(uniq))
    rows = db.fetch(
        f"SELECT code, date, open, high, low, close, volume FROM backtest_prices "
        f"WHERE code IN ({ph}) AND date >= %s", tuple(uniq) + (start,)) or []
    by: Dict[str, List[Dict]] = defaultdict(list)
    for r in rows:
        c = str(r.get("code") or "")[:6]
        if c:
            by[c].append(r)
    for c, lst in by.items():
        norm = mlab._norm_rows(lst)
        if norm:
            out[c] = {x["date"]: x for x in norm}
            src[c] = "db"
    # 需要 `must_have` 当日线却没有：库里有该票但当日未入库（晚到），或库里根本没有该票
    #   ⇒ 两种都走外部兜底：外部也没有 ⇒ 真停牌（与回测的 no_bar 一致）
    need = [c for c in uniq
            if not ((out.get(c) or {}).get(must_have) if must_have else out.get(c))]
    need = need[:EXTERNAL_FETCH_MAX]
    if need and allow_external:
        try:
            ext = _external_bars(need, start)
        except Exception as e:
            print(f"[map_shadow] external bars failed: {str(e)[:70]}")
            ext = {}
        for c in need:
            if c not in ext:
                src.setdefault(c, "missing")
                continue
            merged = dict(out.get(c) or {})
            for x in ext[c]:
                merged.setdefault(str(x.get("date") or "")[:10], x)   # 库里的优先，不覆盖
            if merged:
                out[c] = merged
                src[c] = "db+ext" if c in by else "ext"
    for c in uniq:
        src.setdefault(c, "missing")
    return out, src


def _final_state() -> Optional[Dict]:
    try:
        r = db.fetch_one("SELECT updated_at, note FROM sync_meta WHERE key=%s", (FINAL_KEY,))
    except Exception as e:
        print(f"[map_shadow] final state read failed: {str(e)[:60]}")
        return None
    if not r or not r.get("note"):
        return None
    try:
        v = json.loads(str(r.get("note")))
    except (json.JSONDecodeError, TypeError):
        return None
    return {"at": str(r.get("updated_at") or ""), **(v if isinstance(v, dict) else {})}


def _save_final(conclusion: str, stage: str, flow: Dict, now: Optional[datetime] = None) -> bool:
    note = json.dumps({"conclusion": conclusion, "stage": stage,
                       "verdict": flow.get("verdict"), "n": flow.get("n"),
                       "n_days": flow.get("n_days"), "win_rate": flow.get("win_rate"),
                       "profit_factor": flow.get("profit_factor"),
                       "avg_ret": flow.get("avg_ret")}, ensure_ascii=False)
    try:
        db.upsert("sync_meta", {"key": FINAL_KEY,
                                "updated_at": (now or datetime.now(_BJ)).strftime("%Y-%m-%d %H:%M:%S"),
                                "rows": int(flow.get("n") or 0), "note": note}, ["key"])
        return True
    except Exception as e:
        print(f"[map_shadow] final state write failed: {str(e)[:60]}")
        return False


def _est_date(after_day: str, n_trading_days: int) -> Optional[str]:
    """`after_day` 之后再过 n 个交易日（按工作日外推，未扣假期 ⇒ 只是估算，不是判据）。"""
    if n_trading_days <= 0:
        return after_day
    d = datetime.strptime(str(after_day)[:10], "%Y-%m-%d")
    while n_trading_days > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n_trading_days -= 1
    return d.strftime("%Y-%m-%d")


# ══════════════════════════════════════════════════════════════════════════
#  ① 每日记录（信号日当晚写入；每个策略各自"首次记录为准"）
# ══════════════════════════════════════════════════════════════════════════

def _mk_rows(d: str, items: Dict[str, Dict], strategy_key: str, codes: List[str],
             plan: Dict, facts: Dict[str, Dict], ts: str,
             is_forward: int = 1) -> List[Dict]:
    """把某策略某日的选股名单变成待回填的行（flow_top5 带名次与 D-1 流入值）。"""
    picks = {p["code"]: p for p in plan["picks"]}
    rows: List[Dict] = []
    for c in codes:
        it = items.get(c) or {}
        p = picks.get(c) if strategy_key == STRATEGY["key"] else None
        rows.append({
            "date": d, "strategy": strategy_key, "code": c,
            "name": str(it.get("name") or ""), "theme": str(it.get("theme") or ""),
            "direction": str(it.get("direction") or ""),
            "industry": str(it.get("industry") or ""),
            "flow": (p.get("flow") if p else (facts.get(c) or {}).get("flow")),
            "rank": (int(p["rank"]) if p else None), "is_forward": is_forward,
            "status": "pending", "skip_reason": None,
            "entry_date": None, "entry_price": None, "exit_date": None, "exit_price": None,
            "ret_pct": None, "ret_raw": None, "price_source": None,
            "created_at": ts, "updated_at": ts})
    return rows


def _resolve_all(d: str, rows: List[Dict], bars: Dict[str, Dict[str, Dict]],
                 sources: Dict[str, str], pd_: Optional[str],
                 cal_idx: Dict[str, int], latest_i: int) -> Dict[str, int]:
    """就地回填一组行；返回计数 {filled, skipped, pending}。"""
    cnt = {"filled": 0, "skipped": 0, "pending": 0}
    for r in rows:
        st, fill, why = resolve_trade(d, r["code"], r.get("name") or "",
                                      bars.get(r["code"]) or {}, pd_, cal_idx, latest_i)
        r["status"] = st
        r["skip_reason"] = (why or None) if st != "filled" else None
        r["price_source"] = sources.get(r["code"])
        if fill:
            r.update(fill)
        r["updated_at"] = _now()
        cnt[st] += 1
    return cnt


def record_day(day: str = None, now: Optional[datetime] = None,
               allow_external: bool = True) -> Dict:
    """记录某映射日的选股并当场回填（D 开→D 收，当晚日线已入库）。

    幂等 = 每个策略各自**首次记录为准**：已有行 ⇒ 不增不删，重算差异只在 `drift` 里披露。
    · `all_equal`（当日全部可交易映射股）不依赖 facts：映射日当晚即记录并回填；
    · `flow_top5` 依赖 **D-1** 的事实宽表：当晚缺日 ⇒ 先不记（每日统计表 `facts_missing=1`），
      等 facts 补上后由 `backfill_missing` 补记 —— facts 的内容是 D-1 收盘数据，晚到**不引入前视**；
      与样本内回测的 `no_facts_day` 同口径（该日 flow_top5 无信号）。
    返回 `retryable=True` ⇒ 库/行情/facts 瞬时未就绪，调用方应稍后重试。
    """
    ensure_table()
    d = str(day or _default_day(now))[:10]
    ts = (now or datetime.now(_BJ)).strftime("%Y-%m-%d %H:%M:%S")
    if d < FORWARD_START:
        return {"ok": False, "retryable": False, "date": d, "rows": 0,
                "error": f"{d} 早于前瞻起点 {FORWARD_START}，不记录（样本内日期见 jin10_map_lab 回测）"}
    fin = _final_state()
    if fin:
        return {"ok": False, "retryable": False, "date": d, "rows": 0, "finalized": True,
                "error": f"已终判 {fin.get('conclusion')}（{str(fin.get('at') or '')[:10]}），"
                         "按预登记停止采样"}
    try:
        cal = _calendar()
    except Exception as e:
        return _retryable(f"交易日历读取失败: {str(e)[:70]}", date=d)
    if d not in cal:
        return _retryable("当日行情未入库（sh000001 无当日日线）⇒ 不记录", date=d)
    try:
        mp = _mapping(d)
    except Exception as e:
        return _retryable(f"消息映射读取失败: {str(e)[:70]}", date=d)
    if mp is None:
        return {"ok": True, "date": d, "rows": 0, "no_mapping": True,
                "note": f"{d} 无消息映射（09:10 未生成）⇒ 当日无信号，不造行"}
    items, n_themes = mapping_items(mp)
    pd_ = prev_trading_day(cal, d)
    if not pd_:
        return _retryable("无前一交易日", date=d)
    try:
        facts, avail = _facts_for(list(items), pd_)
    except Exception as e:
        return _retryable(f"D-1（{pd_}）事实宽表读取失败: {str(e)[:70]}", date=d, facts_date=pd_)
    if avail is None:
        return _retryable(f"D-1（{pd_}）事实宽表读取失败 ⇒ 当日不记录", date=d, facts_date=pd_)
    try:
        bars, sources = load_bars(list(items), pd_, must_have=d, allow_external=allow_external)
    except Exception as e:
        return _retryable(f"行情读取失败: {str(e)[:70]}", date=d)
    plan = day_plan(d, items, bars, cal, facts)
    try:
        have = [dict(r) for r in (db.fetch(
            f"SELECT strategy, code FROM {TABLE} WHERE date=%s", (d,)) or [])]
        day_rec = db.fetch_one(f"SELECT * FROM {TABLE_DAY} WHERE date=%s", (d,)) or {}
    except Exception as e:
        return _retryable(f"读取已有影子行失败: {str(e)[:70]}", date=d)
    have_all = {str(r.get("code")) for r in have if str(r.get("strategy")) == BASELINE_ALL["key"]}
    have_flow = {str(r.get("code")) for r in have if str(r.get("strategy")) == STRATEGY["key"]}
    cal_idx = {x: i for i, x in enumerate(cal)}
    latest_i = len(cal) - 1
    new_rows: List[Dict] = []
    drift: Dict[str, Dict] = {}
    # ① all_equal：首次记录
    if not day_rec:
        new_rows += _mk_rows(d, items, BASELINE_ALL["key"], plan["valid"], plan, facts, ts)
    elif have_all != set(plan["valid"]):
        drift[BASELINE_ALL["key"]] = {"added": sorted(set(plan["valid"]) - have_all),
                                      "removed": sorted(have_all - set(plan["valid"]))}
    # ② flow_top5：facts 就绪才记；记过一次（或当时 facts 就绪）即冻结
    flow_frozen = bool(have_flow) or (bool(day_rec) and int(day_rec.get("facts_missing") or 0) == 0)
    facts_missing = 0
    new_picks = {p["code"] for p in plan["picks"]}
    if flow_frozen:
        if have_flow != new_picks:
            drift[STRATEGY["key"]] = {"added": sorted(new_picks - have_flow),
                                      "removed": sorted(have_flow - new_picks)}
    elif avail:
        new_rows += _mk_rows(d, items, STRATEGY["key"], [p["code"] for p in plan["picks"]],
                             plan, facts, ts)
    else:
        facts_missing = 1
    cnt = _resolve_all(d, new_rows, bars, sources, pd_, cal_idx, latest_i)
    if new_rows:
        try:
            db.upsert_many(TABLE, new_rows, ["date", "strategy", "code"], page_size=100)
        except Exception as e:
            return _retryable(f"影子行写入失败: {str(e)[:70]}", date=d)
    try:
        db.upsert(TABLE_DAY, {
            "date": d, "n_themes": n_themes, "n_mapped": plan["n_mapped"],
            "n_valid": plan["n_valid"], "excluded": json.dumps(plan["excluded"], ensure_ascii=False),
            "facts_date": pd_, "facts_missing": facts_missing, "is_forward": 1,
            "created_at": str((day_rec or {}).get("created_at") or ts), "updated_at": ts}, ["date"])
    except Exception as e:
        print(f"[map_shadow] day stats write failed: {str(e)[:60]}")
    skip_reasons: Dict[str, int] = defaultdict(int)
    src_cnt: Dict[str, int] = defaultdict(int)
    for r in new_rows:
        if r["status"] == "skipped":
            skip_reasons[str(r.get("skip_reason") or "skipped")] += 1
        src_cnt[str(r.get("price_source") or "missing")] += 1
    return {"ok": True, "date": d, "rows": len(new_rows), "n_mapped": plan["n_mapped"],
            "n_valid": plan["n_valid"],
            "n_picks": len(have_flow) if flow_frozen else len(plan["picks"]),
            "picks": sorted(have_flow) if flow_frozen else [p["code"] for p in plan["picks"]],
            "excluded": plan["excluded"], "facts_date": pd_,
            "facts_missing": bool(facts_missing),
            "frozen": bool(day_rec) and not new_rows, "drift": drift,
            **cnt, "skip_reasons": dict(skip_reasons), "sources": dict(src_cnt),
            "late_recorded": bool(new_rows) and ts[:10] > d}


def backfill_missing(max_days: int = None, max_run: int = None,
                     now: Optional[datetime] = None,
                     allow_external: bool = True) -> Dict:
    """自愈补录：前瞻起点起「有映射、但未记全」的映射日逐日补（只用当日数据，无前视）。

    未记全 = ① 整日没记（当晚任务失败/被跳过）；② 当晚 D-1 事实宽表缺日 ⇒ flow_top5 还没补记。
    """
    ensure_table()
    now_ = now or datetime.now(_BJ)
    today = now_.strftime("%Y-%m-%d")
    lo = max(FORWARD_START, (now_ - timedelta(days=int(max_days or BACKFILL_MAX_DAYS))).strftime("%Y-%m-%d"))
    try:
        mapping_days = _mapping_days(lo, today)
        complete = {str(r.get("date") or "")[:10] for r in (db.fetch(
            f"SELECT date, facts_missing FROM {TABLE_DAY} WHERE date >= %s", (lo,)) or [])
            if int(r.get("facts_missing") or 0) == 0}
    except Exception as e:
        return _retryable(f"补录前读取失败: {str(e)[:70]}", days=[])
    todo = [d for d in mapping_days if d not in complete][:int(max_run or BACKFILL_MAX_RUN)]
    days, failed, still_missing, finalized = [], [], [], False
    for d in todo:
        r = record_day(d, now=now_, allow_external=allow_external)
        if r.get("finalized"):
            finalized = True
            break
        if not r.get("ok"):
            failed.append(d)
            continue
        if r.get("rows"):
            days.append(d)
        if r.get("facts_missing"):
            still_missing.append(d)
    return {"ok": True, "days": days, "failed": failed, "facts_missing": still_missing,
            "finalized": finalized, "checked": len(todo)}


# ══════════════════════════════════════════════════════════════════════════
#  ② 回填遗留的 pending 行
# ══════════════════════════════════════════════════════════════════════════

def update(limit_days: int = 60, now: Optional[datetime] = None,
           allow_external: bool = True) -> Dict:
    """回填 pending 行（行情晚到/外部源当晚失败）；数据未到的保持 pending。

    ★ 任何"读不到数据"的情况都**不写库**（返回 retryable）。
    """
    ensure_table()
    now_ = now or datetime.now(_BJ)
    since = (now_ - timedelta(days=int(limit_days))).strftime("%Y-%m-%d")
    try:
        rows = [dict(r) for r in (db.fetch(
            f"SELECT * FROM {TABLE} WHERE status='pending' AND date >= %s "
            f"ORDER BY date, strategy, code", (since,)) or [])]
    except Exception as e:
        return _retryable(f"读取 pending 失败: {str(e)[:70]}", checked=0)
    if not rows:
        return {"ok": True, "checked": 0, "filled": 0, "skipped": 0, "pending": 0, "changed": 0}
    try:
        cal = _calendar()
    except Exception as e:
        return _retryable(f"交易日历读取失败: {str(e)[:70]}", checked=len(rows))
    if not cal:
        return _retryable("交易日历不可用（sh000001 无日线）⇒ 本次不改任何行", checked=len(rows))
    codes = sorted({str(r.get("code") or "")[:6] for r in rows if r.get("code")})
    lo = min(str(r.get("date") or "")[:10] for r in rows)
    hi = max(str(r.get("date") or "")[:10] for r in rows)
    try:
        bars, sources = load_bars(codes, (datetime.strptime(lo, "%Y-%m-%d") - timedelta(days=10)
                                          ).strftime("%Y-%m-%d"),
                                  must_have=hi, allow_external=allow_external)
    except Exception as e:
        return _retryable(f"行情读取失败: {str(e)[:70]}", checked=len(rows))
    cal_idx = {x: i for i, x in enumerate(cal)}
    latest_i = len(cal) - 1
    cnt = {"filled": 0, "skipped": 0, "pending": 0}
    changed: List[Dict] = []
    for r in rows:
        d = str(r.get("date") or "")[:10]
        code = str(r.get("code") or "")
        st, fill, why = resolve_trade(d, code, r.get("name") or "",
                                      bars.get(code) or {},
                                      prev_trading_day(cal, d), cal_idx, latest_i)
        if st == "pending":
            cnt["pending"] += 1
            continue
        r["status"] = st
        r["skip_reason"] = (why or None) if st != "filled" else None
        r["price_source"] = sources.get(code) or r.get("price_source")
        if fill:
            r.update(fill)
        r["updated_at"] = _now()
        cnt[st] += 1
        changed.append(r)
    if changed:
        try:
            db.upsert_many(TABLE, changed, ["date", "strategy", "code"], page_size=100)
        except Exception as e:
            return {"ok": False, "retryable": True, "error": f"回填写入失败: {str(e)[:70]}",
                    "checked": len(rows), **cnt, "changed": 0}
    return {"ok": True, "checked": len(rows), **cnt, "changed": len(changed)}


# ══════════════════════════════════════════════════════════════════════════
#  ③ 采集健康（只读）
# ══════════════════════════════════════════════════════════════════════════

def _settled_upto(cal: List[str], now: Optional[datetime] = None) -> Tuple[str, Optional[str]]:
    """(已可评估到的交易日, 仍在当晚日批中的交易日或 None)。与 P1 影子台账同口径。"""
    if not cal:
        return "", None
    t = now or datetime.now(_BJ)
    today = t.strftime("%Y-%m-%d")
    cal = [d for d in cal if d <= today]          # 只认"今天及之前"的交易日
    if not cal:
        return "", None
    last = cal[-1]
    if last == today and t.hour * 100 + t.minute < _BATCH_CUTOFF_HM:
        return (cal[-2] if len(cal) >= 2 else ""), last
    return last, None


def health(now: Optional[datetime] = None) -> Dict:
    """前瞻采集健康诊断（只读）：采样链路有没有断、哪些行卡住了、为什么还没结论。

    只用**数据自带日期**判"该不该有记录"：交易日历 = sh000001 日线日期，
    有无信号 = `jin10_stock_map` 的映射日；北京自然日只用作窗口上界，不冒充交易日。
    """
    ensure_table()
    now_ = now or datetime.now(_BJ)
    today = now_.strftime("%Y-%m-%d")
    warns: List[Dict] = []
    notes: List[Dict] = []
    out: Dict = {"today": today, "forward_start": FORWARD_START,
                 "status": "ok", "warnings": warns, "notices": notes}

    # ① 台账自身
    agg: List[Dict] = []
    agg_err = ""
    try:
        agg = [dict(r) for r in (db.fetch(
            f"SELECT date, strategy, status, is_forward, COUNT(*) AS n, "
            f"MIN(created_at) AS c0, MAX(updated_at) AS u1 FROM {TABLE} "
            f"GROUP BY date, strategy, status, is_forward") or [])]
    except Exception as e:
        agg_err = str(e)[:70]
    n_filled = n_pending = n_skipped = sample_rows = 0
    have_by_day: Dict[str, set] = defaultdict(set)
    created_on: Dict[str, str] = {}
    pending_by_day: Dict[str, int] = defaultdict(int)
    flow_n = flow_days = 0
    last_fill_at = ""
    for r in agg:
        d = str(r.get("date") or "")[:10]
        n = int(r.get("n") or 0)
        if int(r.get("is_forward") or 0) != 1:
            sample_rows += n
            continue
        have_by_day[d].add(str(r.get("strategy") or ""))
        c0 = str(r.get("c0") or "")[:10]
        if d and c0 > d and (d not in created_on or c0 > created_on[d]):
            created_on[d] = c0
        st = str(r.get("status") or "")
        if st == "filled":
            n_filled += n
            last_fill_at = max(last_fill_at, str(r.get("u1") or ""))
            if str(r.get("strategy")) == STRATEGY["key"]:
                flow_n += n
                flow_days += 1
        elif st == "skipped":
            n_skipped += n
        elif st == "pending":
            n_pending += n
            pending_by_day[d] += n
    if agg_err:
        warns.append({"code": "table_unreadable", "text": f"影子表不可读：{agg_err}"})
    # 「已记录」以每日统计表为准：当日映射股全部不可交易时选股行为 0，但该日确实记过
    day_marked: Dict[str, Dict] = {}
    try:
        for r in (db.fetch(f"SELECT * FROM {TABLE_DAY} WHERE date >= %s",
                           (FORWARD_START,)) or []):
            day_marked[str(r.get("date") or "")[:10]] = dict(r)
    except Exception as e:
        warns.append({"code": "day_table_unreadable", "text": f"每日统计表不可读：{str(e)[:70]}"})
    last_record_day = max(day_marked) if day_marked else ""

    # ② 日历 / 映射日
    cal: List[str] = []
    cal_err = ""
    try:
        cal = _calendar()
    except Exception as e:
        cal_err = str(e)[:70]
    settled, in_progress = _settled_upto(cal, now_)
    mapping_days = _mapping_days(FORWARD_START, today) if today >= FORWARD_START else []
    mset = set(mapping_days)
    full = {STRATEGY["key"], BASELINE_ALL["key"]}

    missing_days: List[str] = []
    partial_days: Dict[str, List[str]] = {}
    no_mapping_days: List[str] = []
    streak = 0
    if settled:
        missing_days = [d for d in mapping_days if d <= settled and d not in day_marked]
        for d, info in sorted(day_marked.items()):
            if (int((info or {}).get("n_valid") or 0) > 0 and d <= settled
                    and int((info or {}).get("facts_missing") or 0) == 0
                    and have_by_day.get(d, set()) != full):
                partial_days[d] = sorted(full - have_by_day.get(d, set()))
        no_mapping_days = [d for d in cal if FORWARD_START <= d <= settled and d not in mset]
        for d in reversed([x for x in mapping_days if x <= settled]):
            if d in missing_days:
                streak += 1
            else:
                break
    facts_missing_days = sorted(d for d, info in day_marked.items()
                                if int((info or {}).get("facts_missing") or 0) == 1)
    # 缺得太久（上游不会再补）⇒ 不再刷 WARN：该日 flow_top5 按无信号处理，与回测 no_facts_day 同口径
    facts_old_days: List[str] = []
    if cal:
        pos = {d: i for i, d in enumerate(cal)}
        facts_old_days = [d for d in facts_missing_days
                          if d in pos and len(cal) - 1 - pos[d] > FACTS_MISSING_WARN_TDAYS]
        facts_missing_days = [d for d in facts_missing_days if d not in facts_old_days]

    # ③ 久未回填
    stale_pending = 0
    stale_days: List[str] = []
    if cal:
        for d, n in pending_by_day.items():
            i = cal.index(d) if d in cal else -1
            if i < 0 or len(cal) - 1 - i > STALE_PENDING_TDAYS:
                stale_pending += n
                stale_days.append(d)
        stale_days.sort()
    late_days = sorted(created_on)
    fin = _final_state()
    stage = stage_for(flow_n, flow_days)

    # ④ 最近一次日批
    last_batch: Dict = {}
    try:
        r = db.fetch_one("SELECT updated_at, note FROM sync_meta WHERE key=%s", (BATCH_KEY,))
        if r:
            last_batch = {"at": str(r.get("updated_at") or "")[:19],
                          "note": str(r.get("note") or "")}
    except Exception as e:
        last_batch = {"error": str(e)[:60]}

    def _left(need_n: int, need_d: int) -> Dict:
        return {"trades": max(0, need_n - flow_n), "mapping_days": max(0, need_d - flow_days)}

    def _est(need_n: int, need_d: int) -> Optional[str]:
        left = _left(need_n, need_d)
        n_days = max(left["mapping_days"], math.ceil(left["trades"] / float(TOP_N)))
        return _est_date(max(today, cal[-1] if cal else today), n_days)

    out.update({
        "last_record_day": last_record_day or None,
        "last_fill_at": last_fill_at or None,
        "forward_rows": n_filled + n_pending + n_skipped, "sample_rows": sample_rows,
        "forward_days": len(day_marked),
        "forward_filled": n_filled, "forward_pending": n_pending, "forward_skipped": n_skipped,
        "trading_days_elapsed": len([d for d in cal if d >= FORWARD_START]),
        "mapping_days": len(mapping_days),
        "settled_upto": settled or None, "in_progress_day": in_progress,
        "missing_record_days": missing_days, "missing_streak": streak,
        "facts_missing_days": facts_missing_days, "facts_old_days": facts_old_days,
        "partial_strategy_days": partial_days,
        "no_mapping_days": no_mapping_days,
        "stale_pending": stale_pending, "stale_pending_days": stale_days,
        "late_recorded_days": late_days,
        "last_batch": last_batch, "final": fin,
        "progress": {"n_filled": flow_n, "filled_days": flow_days, "stage": stage,
                     "to_interim": _left(MIN_TRADES_INTERIM, MIN_DAYS_INTERIM),
                     "to_primary": _left(MIN_TRADES_PRIMARY, MIN_DAYS_PRIMARY),
                     "to_extend": _left(MIN_TRADES_EXTEND, MIN_DAYS_EXTEND),
                     "est_interim": _est(MIN_TRADES_INTERIM, MIN_DAYS_INTERIM),
                     "est_primary": _est(MIN_TRADES_PRIMARY, MIN_DAYS_PRIMARY)},
    })
    if today < FORWARD_START and not day_marked:
        out["status"] = "not_started"
        notes.append({"code": "not_started",
                      "text": f"前瞻采样自 {FORWARD_START} 起由日批自动开始，当前尚未到前瞻起点"})
    if cal_err:
        warns.append({"code": "calendar_unreadable", "text": f"交易日历读取失败：{cal_err}"})
    elif today >= FORWARD_START and not cal:
        warns.append({"code": "calendar_unavailable",
                      "text": f"交易日历不可用（{lab.BENCHMARK_CODE} 无 {FORWARD_START} 之后的日线）"
                              "⇒ 无法记录与诊断，请检查数据包"})
    if missing_days:
        warns.append({"code": "missing_record_days",
                      "text": f"有映射但无影子记录 {len(missing_days)} 个映射日："
                              f"{', '.join(missing_days[-8:])} ⇒ 下次日批自动补录"
                              "（常见原因：当日行情未入库 / 库抖动）；持续出现请检查"
                              " jin10_map_shadow 任务"})
    if streak >= HEALTH_MISSING_STREAK:
        warns.append({"code": "missing_streak",
                      "text": f"连续 {streak} 个映射日无记录 ⇒ 前瞻采样已断档，请立即检查日批"
                              " jin10_map_shadow 任务"})
    if facts_missing_days:
        warns.append({"code": "facts_missing_days",
                      "text": f"{len(facts_missing_days)} 个映射日的前一日事实宽表仍缺行："
                              f"{', '.join(facts_missing_days[-8:])} ⇒ 这些日子 flow_top5 无信号"
                              "（与回测 no_facts_day 同口径）；facts 补上后下次日批自动补记。"
                              "持续出现请检查 stock_facts_wide 任务"})
    if facts_old_days:
        notes.append({"code": "facts_missing_expired",
                      "text": f"{len(facts_old_days)} 个映射日的前一日事实宽表长期缺行"
                              f"（>{FACTS_MISSING_WARN_TDAYS} 个交易日）：{', '.join(facts_old_days[-8:])} "
                              "⇒ 该日 flow_top5 按无信号处理（与回测 no_facts_day 同口径），不再等待补记"})
    if partial_days:
        shown = "; ".join(f"{d} 缺 {', '.join(v)}" for d, v in sorted(partial_days.items())[-4:])
        warns.append({"code": "partial_strategy_days", "text": f"部分策略缺记录：{shown}"})
    if stale_pending:
        warns.append({"code": "stale_pending",
                      "text": f"{stale_pending} 行超过 {STALE_PENDING_TDAYS} 个交易日仍未回填"
                              f"（{', '.join(stale_days[-6:])}）⇒ 行情缺口，请人工核对"})
    if no_mapping_days:
        notes.append({"code": "no_mapping_days",
                      "text": f"交易日无消息映射 {len(no_mapping_days)} 个：{', '.join(no_mapping_days[-8:])}"
                              "（09:10 的 LLM 映射未生成；当日无信号，不计入样本）"})
    if late_days:
        notes.append({"code": "late_recorded",
                      "text": f"补录日（写入晚于信号日）{len(late_days)} 个：{', '.join(late_days[-8:])}"
                              "（选股仍只用信号日当日数据，无前视；列出供人工复核）"})
    if in_progress:
        notes.append({"code": "batch_in_progress",
                      "text": f"{in_progress} 的日批可能尚未结束，该日暂不计入缺记录判定"})
    if fin:
        notes.append({"code": "finalized",
                      "text": f"已终判 {fin.get('conclusion')}（{str(fin.get('at') or '')[:10]}）："
                              "按预登记停止采样，不再记录新日期"})
    if warns:
        out["status"] = "warn"
    return out


# ══════════════════════════════════════════════════════════════════════════
#  ④ 报告 / 只算不写
# ══════════════════════════════════════════════════════════════════════════

def report(now: Optional[datetime] = None) -> Dict:
    """读取前瞻样本（is_forward=1 且 date≥FORWARD_START）→ 统计 → 按预登记出阶段与结论。

    终判一旦产生即写入 sync_meta 冻结：之后报告始终返回冻结的结论，且 `record_day` 拒绝新日期。
    """
    ensure_table()
    base = {"ok": True, "forward_start": FORWARD_START, "criteria": CRITERIA,
            "disclaimer": DISCLAIMER}
    try:
        rows = [dict(r) for r in (db.fetch(
            f"SELECT * FROM {TABLE} WHERE is_forward=1 AND date >= %s "
            f"ORDER BY date, strategy, code", (FORWARD_START,)) or [])]
    except Exception as e:
        return {**base, "ok": False, "error": f"读取影子表失败: {str(e)[:70]}",
                "n_rows": 0, "strategies": [], "health": health(now)}
    hl = health(now)
    fin = hl.get("final")
    if not rows:
        concl, text = conclusion_for("collecting", "")
        return {**base, "n_rows": 0, "sample_days": 0, "strategies": [], "period": None,
                "stage": "collecting", "conclusion": concl, "conclusion_text": text,
                "final": fin, "health": hl,
                "note": f"尚无前瞻样本（{FORWARD_START} 起日批每日自动记录）"}
    try:
        cal = _calendar()
    except Exception as e:
        return {**base, "ok": False, "error": f"交易日历读取失败: {str(e)[:70]}",
                "n_rows": len(rows), "strategies": [], "health": hl}
    start_eval = max(FORWARD_START, min(str(r.get("date") or "")[:10] for r in rows))
    ends = [str(r.get("exit_date") or "")[:10] for r in rows
            if str(r.get("status")) == "filled" and r.get("exit_date")]
    end_eval = max(ends) if ends else ""
    if cal:
        last_cal = cal[-1]
        end_eval = min(end_eval, last_cal) if end_eval else last_cal
        start_eval = min(start_eval, end_eval)
    else:
        end_eval = start_eval
    ev = evaluate(rows, cal, start_eval, end_eval)
    flow = next(x for x in ev["strategies"] if x["key"] == STRATEGY["key"])
    if fin:
        concl = str(fin.get("conclusion") or "")
        text = (f"已终判（{str(fin.get('at') or '')[:10]}，{fin.get('n')} 笔/{fin.get('n_days')} 日）："
                "按预登记停止采样，以下为冻结时的样本统计")
    else:
        concl, text = ev["conclusion"], ev["conclusion_text"]
        if concl in FINAL_CONCLUSIONS:
            if _save_final(concl, ev["stage"], flow, now):
                hl = health(now)
                fin = hl.get("final")
                text += "；已冻结，停止采样"
    return {**base, "n_rows": len(rows),
            "sample_days": len({str(r.get("date") or "")[:10] for r in rows}),
            "period": {"start": start_eval, "end": end_eval},
            "strategies": ev["strategies"], "stage": ev["stage"],
            "conclusion": concl, "conclusion_text": text,
            "final": fin, "health": hl}


def verify(now: Optional[datetime] = None) -> Dict:
    """月度复核契约（`edge_verify.run_script` 取 `--json` 输出的**最后一行 JSON**）。

    ⇒ {script, verdict, n, need, unit, detail, ...}。verdict 把预登记结论映射到项目统一的复核词汇：
      PASS → PASS；NEAR（延长采样后终判）→ PARTIAL；FAIL / KILL → FAIL；
      仍在采样（OBSERVING）→ INSUFFICIENT（样本不足）；报告因数据不可读而失败 → SKIPPED。
    ★ SKIPPED（数据缺失）≠ INSUFFICIENT（样本不足）—— 二者不要复用（MEMORY §6）。
    """
    rep = report(now=now)
    flow = next((x for x in (rep.get("strategies") or []) if x.get("key") == STRATEGY["key"]), {})
    all_eq = next((x for x in (rep.get("strategies") or []) if x.get("key") == BASELINE_ALL["key"]), {})
    n = int(flow.get("n") or 0)
    days = int(flow.get("n_days") or 0)
    out: Dict = {"script": BATCH_KEY, "n": n, "need": MIN_TRADES_PRIMARY, "unit": "已成交笔",
                 "n_days": days, "need_days": MIN_DAYS_PRIMARY,
                 "stage": rep.get("stage"), "conclusion": rep.get("conclusion"),
                 "conclusion_text": rep.get("conclusion_text"),
                 "forward_start": FORWARD_START, "period": rep.get("period"),
                 "strategies": rep.get("strategies") or [],
                 "health_warnings": [w.get("text") for w in
                                     ((rep.get("health") or {}).get("warnings") or [])]}
    if not rep.get("ok"):
        out.update(verdict="SKIPPED",
                   detail=f"数据不可读，未作结论（不是样本不足）：{str(rep.get('error'))[:120]}")
        return out
    concl = str(rep.get("conclusion") or "")
    out["verdict"] = ("PASS" if concl == "PASS" else "PARTIAL" if concl == "NEAR"
                      else "FAIL" if concl in ("FAIL", "KILL") else "INSUFFICIENT")
    stat = (f"flow_top5 {n} 笔/{days} 映射日，胜率 {flow.get('win_rate')}% 均 {flow.get('avg_ret')}% "
            f"盈亏比 {flow.get('profit_factor')}（{flow.get('verdict')}）；"
            f"同日全买等权基准 胜率 {all_eq.get('win_rate')}% 均 {all_eq.get('avg_ret')}%。"
            if n else "flow_top5 尚无成交样本。")
    out["detail"] = f"{rep.get('conclusion_text')}；{stat}只观察，不进决策链。"
    return out


def dry_run(start: str, end: str, allow_external: bool = True) -> Dict:
    """只算不写：对 [start, end] 内的映射日跑与 `record_day` 相同的纯计算。

    用途 = **样本内等价性检查**：对回测用过的映射日跑一遍，结果应与 `jin10_map_lab` 的
    flow_top5 / all_equal / random5 一致，证明前瞻实现与冻结回测同口径。
    不写任何表、不受前瞻起点与终判冻结限制。
    """
    cal = _calendar((datetime.strptime(str(start)[:10], "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d"))
    days = [d for d in _mapping_days(str(start)[:10], str(end)[:10]) if d in cal]
    rows: List[Dict] = []
    per_day: List[Dict] = []
    for d in days:
        mp = _mapping(d)
        if mp is None:
            per_day.append({"date": d, "note": "无当日映射"})
            continue
        items, _n = mapping_items(mp)
        pd_ = prev_trading_day(cal, d)
        facts, avail = _facts_for(list(items), pd_) if pd_ else ({}, None)
        if avail is None:
            per_day.append({"date": d, "note": f"D-1({pd_}) 事实宽表读取失败"})
            continue
        bars, _src = load_bars(list(items), pd_, must_have=d, allow_external=allow_external)
        plan = day_plan(d, items, bars, cal, facts)
        day_rows = _mk_rows(d, items, BASELINE_ALL["key"], plan["valid"], plan, facts, "", 0)
        if avail:
            day_rows += _mk_rows(d, items, STRATEGY["key"], [p["code"] for p in plan["picks"]],
                                 plan, facts, "", 0)
        _resolve_all(d, day_rows, bars, _src, pd_, {x: i for i, x in enumerate(cal)}, len(cal) - 1)
        rows.extend(day_rows)
        per_day.append({"date": d, "n_mapped": plan["n_mapped"], "n_valid": plan["n_valid"],
                        "picks": [p["code"] for p in plan["picks"]] if avail else [],
                        "facts_missing": not avail, "excluded": plan["excluded"]})
    if not rows:
        return {"ok": False, "error": "区间内无可计算的映射日", "days": per_day, "n_rows": 0}
    cal_idx = {x: i for i, x in enumerate(cal)}
    lo = cal[cal_idx[min(str(r["date"]) for r in rows)]]
    hi = max(str(r.get("exit_date") or r["date"]) for r in rows)
    ev = evaluate(rows, cal, lo, hi)
    return {"ok": True, "start": start, "end": end, "days": per_day, "n_rows": len(rows), **ev}


def run(now: Optional[datetime] = None, allow_external: bool = True) -> Dict:
    """日批入口：记录当日 → 自愈补录 → 回填遗留 → 报告。任一步失败不抛，结果如实返回。"""
    rec = record_day(now=now, allow_external=allow_external)
    back = backfill_missing(now=now, allow_external=allow_external)
    upd = update(now=now, allow_external=allow_external)
    rep = report(now=now)
    return {"record": rec, "backfill": back, "update": upd, "report": rep}
