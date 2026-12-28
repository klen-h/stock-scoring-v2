# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】建仓计划（模拟底仓 `t_sim_positions`）绩效复核看板 + 组合风控护栏
            + 周快照 + 预登记台账（2026-12-27，P0）
================================================================================
【为什么需要】
  2026-12-27 对 65 笔已平模拟底仓的复核结论：
    · 方向为正，但按「开仓日」聚类后置信区间下沿 ≈ 0（扣费后 < 0）⇒ 不能称为"稳"；
    · 样本高度聚集（23 个开仓日、top3 日占 29%）、只有 target/stop 两个出口；
    · 12-05 改过排序规则、12-26 补大仓位 ⇒ 样本混了多版规则/两种规模；
    · 补大后同时持有 12 只、敞口约 26.7 万 —— 规模先于证据放大是当前最大实际风险。
  ⇒ P0 先把"尺子"和"护栏"补上（**不改任何策略参数**）：
    ① 绩效看板：主 KPI = 扣费净期望 + 按开仓日聚类的 95% CI + 回撤/集中度；
       切片 = 样本外/规模/规则版本/月份/市况；
    ② 组合风控护栏：同时持有上限 / 总敞口上限 / 单只权重上限 / 组合回撤停开新仓；
    ③ 周快照：每周只记一次累计 N / 净期望 / CI / 回撤（`t_sim_perf_weekly`）；
    ④ 预登记台账：改动前写死「主指标 + 样本量 + 达标线 + 截止日」，到点自动 GO/KILL
       （`t_sim_experiments`）。

【口径（必须与页面一起披露）】
  · 只统计 `t_sim_positions`（建仓计划自动建的模拟底仓），**不含** `t_trades`（做T流水）；
  · 净期望 = (pnl − calc_fee(买额, 卖额)) / (shares × cost) × 100，与 2026-12-26 费用口径一致；
  · 聚类 CI：以 `open_date` 为簇的 cluster-robust SE（同一天开的多笔不是独立样本）；
    K<2 时退回朴素 SE 并在 `cluster_note` 里说明；
  · 规则版本按 `open_date` 切分：< 12-05 为 v1(space×ratio)，12-05~12-25 为
    v2(ratio/space+资金加成)，≥ 12-26 为 v3(同选股 + 补大仓位)；
  · 样本外（OOS）从 `T_SIM_OOS_START`（默认 2026-12-28）起算；12-28 之前一律视为历史；
  · 组合回撤：已平仓按 `close_date` 累计净盈亏曲线的峰值回撤（元），百分比分母用
    「峰值并发敞口」（所有仓位的 shares×cost 按持仓区间并集滚动取峰值）；
  · 周快照/预登记**不参与交易决策**；护栏只拦"新开模拟底仓/新建建仓计划"，不改出场逻辑。
================================================================================
"""
import json
import math
import os
import statistics as st
from collections import Counter, defaultdict
from datetime import date as _date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.database import db

_BJ = timezone(timedelta(hours=8))

# ── 样本分期锚点（默认写死=分析口径；可用 env 覆盖，但改动应同步更新页面披露）──
OOS_START = os.environ.get("T_SIM_OOS_START") or "2026-12-28"
RULE_V2_START = os.environ.get("T_SIM_RULE_V2_START") or "2026-12-05"
RULE_V3_START = os.environ.get("T_SIM_RULE_V3_START") or "2026-12-26"
SMALL_SHARES_MAX = int(os.environ.get("T_SIM_SMALL_SHARES_MAX") or 300)

# ── 组合风控护栏（P0；0/负数 = 关闭对应项）────────────────────────────────
MAX_HOLDINGS = int(os.environ.get("T_SIM_MAX_HOLDINGS") or 15)
# ★ 2026-12-27/28（用户先收紧后手调）：总敞口上限 30 万 → 4 万 → 手改 **8 万**
#   （≈ 假设资金 `T_CASH_ASSUMED` 5 万的 160%），单只由 `T_SIM_MAX_POSITION_AMOUNT`
#   （10000）封顶 ⇒ 满仓约 8 只。
MAX_EXPOSURE = float(os.environ.get("T_SIM_MAX_EXPOSURE") or 80000)
MAX_SINGLE_WEIGHT = float(os.environ.get("T_SIM_MAX_SINGLE_WEIGHT") or 0.25)
MAX_DRAWDOWN_PCT = float(os.environ.get("T_SIM_MAX_DRAWDOWN_PCT") or 2.0)
MAX_DD_GIVEBACK_PCT = float(os.environ.get("T_SIM_MAX_DD_GIVEBACK_PCT") or 30.0)

_T_WEEKLY = "t_sim_perf_weekly"
_T_EXP = "t_sim_experiments"
_READY = False

# 预登记实验允许的指标（与 `_metric_value` 对应；写错直接 400，避免静默不生效）
METRICS = (
    "net_expectation",   # 扣费笔均收益% = avg_net_pct（主 KPI）
    "win_rate",          # 胜率%
    "gross_expectation", # 毛笔均收益%
    "cluster_ci_low",    # 按开仓日聚类 95% CI 下沿（净期望%）
    "total_net_pnl",     # 扣费净盈亏合计（元）
    "pl_ratio",          # 净盈亏比（均盈%/|均亏%|）
)
_METRIC_CN = {
    "net_expectation": "扣费净期望(%)",
    "win_rate": "胜率(%)",
    "gross_expectation": "毛笔均收益(%)",
    "cluster_ci_low": "聚类CI下沿(%)",
    "total_net_pnl": "扣费净盈亏(元)",
    "pl_ratio": "净盈亏比",
}


def _now() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d")


def ensure_tables() -> None:
    """幂等建表（周快照 + 预登记台账）。"""
    global _READY
    if _READY:
        return
    try:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_WEEKLY} (
                week_end TEXT PRIMARY KEY,
                as_of TEXT,
                n_closed INTEGER DEFAULT 0,
                n_oos INTEGER DEFAULT 0,
                n_holding INTEGER DEFAULT 0,
                win_rate REAL DEFAULT 0,
                avg_pct REAL DEFAULT 0,
                avg_net_pct REAL DEFAULT 0,
                net_pnl REAL DEFAULT 0,
                fee REAL DEFAULT 0,
                ci_low REAL,
                ci_high REAL,
                cur_dd_pct REAL DEFAULT 0,
                max_dd_pct REAL DEFAULT 0,
                cur_dd_giveback_pct REAL DEFAULT 0,
                holding_cost REAL DEFAULT 0,
                snapshot_json TEXT,
                created_at TEXT
            )""")
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_EXP} (                exp_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                hypothesis TEXT DEFAULT '',
                variable TEXT DEFAULT '',
                metric TEXT NOT NULL,
                target_value REAL NOT NULL,
                min_n INTEGER NOT NULL DEFAULT 40,
                deadline TEXT NOT NULL,
                scope TEXT DEFAULT 'oos',
                status TEXT DEFAULT 'open',
                result_json TEXT,
                created_at TEXT,
                updated_at TEXT,
                decided_at TEXT
            )""")
        # 老库（本次上线前已建过表）幂等补列
        try:
            if db.is_postgres:
                db.execute(f"ALTER TABLE {_T_WEEKLY} "
                           f"ADD COLUMN IF NOT EXISTS cur_dd_giveback_pct REAL DEFAULT 0")
            else:
                _cols = [x.get("name") for x in
                         (db.fetch(f"PRAGMA table_info({_T_WEEKLY})") or [])]
                if "cur_dd_giveback_pct" not in _cols:
                    db.execute(f"ALTER TABLE {_T_WEEKLY} "
                               f"ADD COLUMN cur_dd_giveback_pct REAL DEFAULT 0")
        except Exception as e:
            if "duplicate column" not in str(e).lower():
                print(f"[t-sim-review] add weekly column failed: {str(e)[:70]}")
        _READY = True
    except Exception as e:
        print(f"[t-sim-review] ensure_tables failed: {str(e)[:90]}")


# ══════════════════════════════════════════════════════════════════════════
#  纯计算层（便于单测；不碰 DB）
# ══════════════════════════════════════════════════════════════════════════
def _fee_of(r: Dict) -> float:
    """单笔已平模拟底仓的买卖费用（元；按现行 calc_fee 口径估算）。"""
    try:
        from app import t_trade as TT
        sh = float(r.get("shares") or 0)
        c0 = float(r.get("cost") or 0)
        cp = float(r.get("close_price") or 0)
        if sh > 0 and c0 > 0 and cp > 0:
            return float(TT.calc_fee(sh * c0, sh * cp).get("total") or 0)
    except Exception as e:
        print(f"[t-sim-review] fee calc failed: {str(e)[:60]}")
    return 0.0


def _normalize_rows(rows: List[Dict]) -> List[Dict]:
    """补 `_fee` / `_net_pnl` / `_net_pct` 三个派生字段（不改原表）。"""
    out = []
    for r0 in rows or []:
        r = dict(r0)
        sh = float(r.get("shares") or 0)
        c0 = float(r.get("cost") or 0)
        gross = float(r.get("pnl") or 0)
        fee = _fee_of(r)
        base_amt = sh * c0
        net = gross - fee
        r["_fee"] = round(fee, 2)
        r["_net_pnl"] = round(net, 2)
        r["_net_pct"] = round(net / base_amt * 100.0, 4) if base_amt > 0 else 0.0
        r["_gross_pct"] = round(float(r.get("pnl_pct") or 0), 4)
        out.append(r)
    return out


def _cluster_ci(rows: List[Dict], getter) -> Dict:
    """均值 + 按 `open_date` 聚类的 95% CI（cluster-robust SE）。

    同一天开的 4~7 笔受同一个大盘日影响，不是独立样本；朴素 SE 会高估显著性。
    簇方差：Var(mean) = K/(K-1) × Σ_j (S_j − n_j·mean)² / n²。
    K<2（只有一个开仓日）无法估簇方差 ⇒ 退回朴素 SE 并标注。
    """
    vals = [float(getter(r)) for r in rows]
    n = len(vals)
    if n < 2:
        m = round(vals[0], 4) if vals else 0.0
        return {"n": n, "mean": m, "sd": 0.0, "se_naive": None, "se_cluster": None,
                "ci_low": None, "ci_high": None,
                "naive_ci_low": None, "naive_ci_high": None,
                "clusters": n, "deff": None,
                "cluster_note": "样本不足（n<2）" if n < 2 else ""}
    mean = sum(vals) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / (n - 1))
    se_naive = sd / math.sqrt(n)
    groups: Dict[str, List[float]] = defaultdict(list)
    for r, x in zip(rows, vals):
        k = str(r.get("open_date") or "")[:10] or "?"
        groups[k].append(x)
    k = len(groups)
    if k >= 2:
        var_c = 0.0
        for arr in groups.values():
            sj = sum(arr)
            nj = len(arr)
            var_c += (sj - nj * mean) ** 2
        var_c = (k / (k - 1)) * var_c / (n * n)
        se_c = math.sqrt(max(var_c, 0.0))
        note = ""
    else:
        se_c = se_naive
        note = "单一开仓日（K=1）无法估簇方差，退回朴素 SE"
    return {
        "n": n,
        "mean": round(mean, 4),
        "sd": round(sd, 4),
        "se_naive": round(se_naive, 4),
        "se_cluster": round(se_c, 4),
        "ci_low": round(mean - 1.96 * se_c, 4),
        "ci_high": round(mean + 1.96 * se_c, 4),
        "naive_ci_low": round(mean - 1.96 * se_naive, 4),
        "naive_ci_high": round(mean + 1.96 * se_naive, 4),
        "clusters": k,
        "deff": round((se_c / se_naive) ** 2, 2) if se_naive > 0 else None,
        "cluster_note": note,
    }


def _summarize(rows: List[Dict]) -> Dict:
    """一组已归一化已平仓行的核心指标（含聚类 CI）。空列表安全。"""
    n = len(rows)
    if not n:
        return {
            "n": 0, "win": 0, "win_rate": 0.0,
            "avg_pct": 0.0, "avg_net_pct": 0.0, "median_net_pct": 0.0,
            "pnl": 0.0, "fee": 0.0, "net_pnl": 0.0,
            "avg_win_pct": 0.0, "avg_loss_pct": 0.0, "pl_ratio": 0.0,
            "target_n": 0, "stop_n": 0,
            "avg_hold_days": 0.0, "one_day_n": 0,
            "ci_net": _cluster_ci([], lambda r: 0.0),
            "ci_win": _cluster_ci([], lambda r: 0.0),
        }
    net_pcts = [float(r.get("_net_pct") or 0) for r in rows]
    gross_pcts = [float(r.get("_gross_pct") or 0) for r in rows]
    net_pnls = [float(r.get("_net_pnl") or 0) for r in rows]
    wins = [x for x in net_pcts if x > 0]
    losses = [x for x in net_pcts if x < 0]
    avg_win = st.mean(wins) if wins else 0.0
    avg_loss = st.mean(losses) if losses else 0.0
    days = []
    for r in rows:
        try:
            od = _date.fromisoformat(str(r.get("open_date") or "")[:10])
            cd = _date.fromisoformat(str(r.get("close_date") or "")[:10])
            days.append((cd - od).days)
        except Exception:  # noqa: except_pass  日期缺失 ⇒ 该行不计入持有期
            pass
    ci_net = _cluster_ci(rows, lambda r: r.get("_net_pct") or 0)
    ci_win = _cluster_ci(rows, lambda r: 1.0 if (r.get("_net_pct") or 0) > 0 else 0.0)
    # 胜率是比例 ⇒ mean/CI 统一换成百分点，并把 CI 夹在 0~100
    for _k in ("mean", "ci_low", "ci_high", "naive_ci_low", "naive_ci_high"):
        if ci_win.get(_k) is not None:
            ci_win[_k] = round(ci_win[_k] * 100, 2)
    for _k in ("ci_low", "naive_ci_low"):
        if ci_win.get(_k) is not None:
            ci_win[_k] = max(0.0, ci_win[_k])
    for _k in ("ci_high", "naive_ci_high"):
        if ci_win.get(_k) is not None:
            ci_win[_k] = min(100.0, ci_win[_k])
    return {
        "n": n,
        "win": len(wins),
        "win_rate": round(len(wins) / n * 100, 2),
        "avg_pct": round(st.mean(gross_pcts), 3),
        "avg_net_pct": round(st.mean(net_pcts), 3),
        "median_net_pct": round(st.median(net_pcts), 3),
        "pnl": round(sum(float(r.get("pnl") or 0) for r in rows), 2),
        "fee": round(sum(float(r.get("_fee") or 0) for r in rows), 2),
        "net_pnl": round(sum(net_pnls), 2),
        "avg_win_pct": round(avg_win, 3),
        "avg_loss_pct": round(avg_loss, 3),
        "pl_ratio": round(avg_win / abs(avg_loss), 2) if (avg_win and avg_loss) else 0.0,
        "target_n": sum(1 for r in rows if str(r.get("close_reason") or "") == "target"),
        "stop_n": sum(1 for r in rows if str(r.get("close_reason") or "") == "stop"),
        "avg_hold_days": round(st.mean(days), 2) if days else 0.0,
        "one_day_n": sum(1 for d in days if d <= 1),
        "ci_net": ci_net,
        "ci_win": ci_win,
    }


def _rule_version(day: str) -> str:
    d = str(day or "")[:10]
    if d < RULE_V2_START:
        return "v1_space_ratio"
    if d < RULE_V3_START:
        return "v2_ratio_space_flow"
    return "v3_big_position"


def _scale_of(r: Dict) -> str:
    sh = float(r.get("shares") or 0)
    return "small_300" if sh <= SMALL_SHARES_MAX else "large_gt300"


def _regime_on(day: str, regimes: List[Dict]) -> str:
    """取 `open_date` 当日或之前最近一个市况状态（regimes 按 date 升序）。"""
    d = str(day or "")[:10]
    state = "unknown"
    for x in regimes or []:
        rd = str(x.get("date") or "")[:10]
        if not rd or rd > d:
            break
        state = str(x.get("state") or "unknown")
    return state


def _group_slices(rows: List[Dict], keyfn) -> Dict[str, Dict]:
    buckets: Dict[str, List[Dict]] = defaultdict(list)
    for r in rows:
        buckets[str(keyfn(r) or "unknown")].append(r)
    return {k: _summarize(v) for k, v in sorted(buckets.items())}


def _concentration(rows: List[Dict]) -> Dict:
    """同日开仓聚集度（open_date 列）。"""
    c = Counter(str(r.get("open_date") or "")[:10] for r in rows)
    c.pop("", None)
    if not c:
        return {"open_days": 0, "max_same_day": 0, "top_days": [], "top3_share_pct": 0.0}
    items = sorted(c.items(), key=lambda x: (-x[1], x[0]))
    n = sum(c.values())
    top3 = sum(v for _, v in items[:3])
    return {
        "open_days": len(c),
        "max_same_day": items[0][1],
        "top_days": [{"date": d, "n": v} for d, v in items[:5]],
        "top3_share_pct": round(top3 / n * 100, 1) if n else 0.0,
    }


def _portfolio(closed: List[Dict], holding: List[Dict]) -> Dict:
    """组合层：已平净盈亏累计曲线回撤 + 并发敞口 + 持有仓权重。"""
    ordered = sorted(closed, key=lambda r: (str(r.get("close_date") or "")[:10],
                                             str(r.get("closed_at") or "")))
    cum = peak = max_dd = 0.0
    for r in ordered:
        cum += float(r.get("_net_pnl") or 0)
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    cur_dd = peak - cum
    events: Dict[str, float] = defaultdict(float)
    for r in list(closed) + list(holding):
        od = str(r.get("open_date") or "")[:10]
        if not od:
            continue
        amt = float(r.get("shares") or 0) * float(r.get("cost") or 0)
        events[od] += amt
        if str(r.get("status") or "") == "closed":
            cd = str(r.get("close_date") or "")[:10]
            if cd:
                events[cd] -= amt
    running = peak_exp = 0.0
    for d in sorted(events):
        running += events[d]
        if running > peak_exp:
            peak_exp = running
    costs = [float(h.get("shares") or 0) * float(h.get("cost") or 0) for h in holding]
    h_cost = sum(costs)
    return {
        "realized_net": round(cum, 2),
        "peak_net": round(peak, 2),
        "cur_dd_yuan": round(cur_dd, 2),
        "max_dd_yuan": round(max_dd, 2),
        "cur_dd_pct": round(cur_dd / peak_exp * 100, 2) if peak_exp > 0 else 0.0,
        "max_dd_pct": round(max_dd / peak_exp * 100, 2) if peak_exp > 0 else 0.0,
        "cur_dd_giveback_pct": round(cur_dd / peak * 100, 2) if peak > 0 else 0.0,
        "max_dd_giveback_pct": round(max_dd / peak * 100, 2) if peak > 0 else 0.0,
        "peak_exposure": round(peak_exp, 2),
        "n_holding": len(holding),
        "holding_cost": round(h_cost, 2),
        "max_single_weight_pct": round(max(costs) / h_cost * 100, 2) if (costs and h_cost > 0) else 0.0,
    }


def _guard_config() -> Dict:
    return {
        "max_holdings": MAX_HOLDINGS,
        "max_exposure": MAX_EXPOSURE,
        "max_single_weight_pct": round(MAX_SINGLE_WEIGHT * 100, 2),
        "max_drawdown_pct": MAX_DRAWDOWN_PCT,
        "max_dd_giveback_pct": MAX_DD_GIVEBACK_PCT,
    }


def _guard_from_port(port: Dict) -> Dict:
    """由组合指标得护栏状态（纯计算）。`allow_new` = 是否允许新开模拟底仓。"""
    reasons: List[str] = []
    if MAX_HOLDINGS > 0 and port["n_holding"] >= MAX_HOLDINGS:
        reasons.append(f"持仓数 {port['n_holding']}/{MAX_HOLDINGS} 已达上限")
    if MAX_EXPOSURE > 0 and port["holding_cost"] >= MAX_EXPOSURE:
        reasons.append(f"总敞口 {port['holding_cost']:.0f}/{MAX_EXPOSURE:.0f} 元已达上限")
    if MAX_DRAWDOWN_PCT > 0 and port["cur_dd_pct"] >= MAX_DRAWDOWN_PCT:
        reasons.append(f"组合回撤 {port['cur_dd_pct']:.2f}% ≥ {MAX_DRAWDOWN_PCT:.1f}%")
    # 利润回吐口径：峰值为正且已有一定利润垫时，回吐 ≥ 阈值也停新仓
    if (MAX_DD_GIVEBACK_PCT > 0 and port.get("peak_net", 0) >= 500
            and port.get("cur_dd_giveback_pct", 0) >= MAX_DD_GIVEBACK_PCT):
        reasons.append(f"利润回吐 {port['cur_dd_giveback_pct']:.1f}% ≥ "
                       f"{MAX_DD_GIVEBACK_PCT:.0f}%")
    return {
        "config": _guard_config(),
        "n_holding": port["n_holding"],
        "holding_cost": port["holding_cost"],
        "max_single_weight_pct": port["max_single_weight_pct"],
        "cur_dd_pct": port["cur_dd_pct"],
        "cur_dd_yuan": port["cur_dd_yuan"],
        "cur_dd_giveback_pct": port.get("cur_dd_giveback_pct", 0.0),
        "allow_new": not reasons,
        "blocked_reasons": reasons,
    }


def _allow_new_from(port: Dict, cost: float) -> Dict:
    """新增一笔拟建仓（cost 元）是否放行（含单只权重检查）。"""
    g = _guard_from_port(port)
    reasons = list(g["blocked_reasons"])
    cost = float(cost or 0)
    new_exp = float(port.get("holding_cost") or 0) + max(cost, 0.0)
    if MAX_EXPOSURE > 0 and cost > 0 and new_exp > MAX_EXPOSURE and not reasons:
        reasons.append(f"新开敞口 {new_exp:.0f} 将超总上限 {MAX_EXPOSURE:.0f} 元")
    if (MAX_SINGLE_WEIGHT > 0 and cost > 0 and port.get("holding_cost", 0) > 0
            and new_exp > 0 and cost / new_exp > MAX_SINGLE_WEIGHT):
        reasons.append(f"新仓权重 {cost / new_exp * 100:.1f}% > 单只上限 "
                       f"{MAX_SINGLE_WEIGHT * 100:.1f}%")
    out = dict(g)
    out["allowed"] = not reasons
    out["reasons"] = reasons
    out["new_cost"] = round(cost, 2)
    return out


def _week_key(day: str) -> str:
    """自然周（周一~周日），返回周日日期作为周键。"""
    d = _date.fromisoformat(str(day)[:10])
    end = d - timedelta(days=d.weekday()) + timedelta(days=6)
    return end.isoformat()


def _metric_value(metrics: Dict, metric: str) -> Optional[float]:
    if metric == "net_expectation":
        return float(metrics.get("avg_net_pct") or 0.0)
    if metric == "win_rate":
        return float(metrics.get("win_rate") or 0.0)
    if metric == "gross_expectation":
        return float(metrics.get("avg_pct") or 0.0)
    if metric == "cluster_ci_low":
        ci = metrics.get("ci_net") or {}
        v = ci.get("ci_low")
        return None if v is None else float(v)
    if metric == "total_net_pnl":
        return float(metrics.get("net_pnl") or 0.0)
    if metric == "pl_ratio":
        return float(metrics.get("pl_ratio") or 0.0)
    return None


def _review_calc(closed: List[Dict], holding: List[Dict],
                 regimes: List[Dict], day: str, base_perf: Dict = None,
                 holding_float: Dict = None) -> Dict:
    """纯计算主体（便于单测）：绩效看板全部字段。"""
    closed = _normalize_rows(closed)
    overall = _summarize(closed)
    oos = [r for r in closed if str(r.get("open_date") or "")[:10] >= OOS_START]
    pre = [r for r in closed if str(r.get("open_date") or "")[:10] < OOS_START]
    port = _portfolio(closed, holding)
    guard = _guard_from_port(port)
    return {
        "as_of": day,
        "rules": {
            "oos_start": OOS_START,
            "rule_v2_start": RULE_V2_START,
            "rule_v3_start": RULE_V3_START,
            "small_shares_max": SMALL_SHARES_MAX,
            "note": "净期望扣费用 calc_fee；聚类 CI 以 open_date 为簇；OOS 自 "
                    + OOS_START + " 起算",
            "freeze_note": OOS_START + " 起冻结 t_build 参数（止损/目标/排序/每日上限不动）",
            "review_trigger": {
                "min_trading_days": 30, "min_trades": 40,
                "net_expectation_le": 0.0, "win_rate_lt": 55.0,
                "note": "OOS 达 30 交易日 / 40 笔后，若扣费净期望 ≤0 或胜率 <55% "
                        "或跨市况失效 ⇒ 才触发底层逻辑评审",
            },
        },
        "closed": overall,
        "ci": {"net": overall["ci_net"], "win": overall["ci_win"]},
        "base": base_perf or {},          # 复用 TX._sim_perf_calc 的持有期/出口明细
        "holding": holding_float or {"n": len(holding), "cost": port["holding_cost"]},
        "portfolio": port,
        "guard": guard,
        "concentration": _concentration(closed),
        "slices": {
            "by_oos": {"pre_oos": _summarize(pre), "oos": _summarize(oos)},
            "by_scale": _group_slices(closed, _scale_of),
            "by_rule": _group_slices(closed, lambda r: _rule_version(r.get("open_date"))),
            "by_month": _group_slices(closed, lambda r: str(r.get("open_date") or "")[:7]),
            "by_regime": _group_slices(
                closed, lambda r: _regime_on(r.get("open_date"), regimes)),
        },
        "oos_n": len(oos),
    }


def _exp_progress(exp: Dict, metrics: Dict, day: str) -> Dict:
    """单个预登记实验的进度 + 到期判定（纯计算）。"""
    metric = str(exp.get("metric") or "")
    val = _metric_value(metrics, metric)
    n = int(metrics.get("n") or 0)
    min_n = int(exp.get("min_n") or 0)
    target = float(exp.get("target_value") or 0.0)
    deadline = str(exp.get("deadline") or "")[:10]
    status = str(exp.get("status") or "open")
    passed_due = bool(deadline and day >= deadline)
    if status == "open":
        if passed_due:
            if n < min_n:
                status = "inconclusive"
            elif val is not None and val >= target:
                status = "go"
            else:
                status = "kill"
        else:
            status = "open"
    return {
        "exp_id": exp.get("exp_id"),
        "name": exp.get("name"),
        "hypothesis": exp.get("hypothesis") or "",
        "variable": exp.get("variable") or "",
        "metric": metric,
        "metric_cn": _METRIC_CN.get(metric, metric),
        "target_value": target,
        "min_n": min_n,
        "deadline": deadline,
        "scope": exp.get("scope") or "oos",
        "stored_status": exp.get("status") or "open",
        "status": status,
        "passed_due": passed_due,
        "days_left": ((_date.fromisoformat(deadline) - _date.fromisoformat(day)).days
                      if deadline else None),
        "progress": {
            "n": n, "min_n": min_n,
            "value": None if val is None else round(val, 3),
            "target_value": target,
            "achieved": bool(val is not None and val >= target),
        },
        "created_at": exp.get("created_at") or "",
        "decided_at": exp.get("decided_at") or "",
    }


# ══════════════════════════════════════════════════════════════════════════
#  DB 访问层
# ══════════════════════════════════════════════════════════════════════════
def _load_sim_rows() -> List[Dict]:
    try:
        from app import t_trade_exec as TX
        TX.ensure_tables()
        rows = db.fetch("SELECT * FROM t_sim_positions ORDER BY open_date DESC, code") or []
        return [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-sim-review] load t_sim_positions failed: {str(e)[:80]}")
        return []


def _load_regimes() -> List[Dict]:
    try:
        rows = db.fetch("SELECT date, state FROM market_regime_history "
                        "ORDER BY date ASC") or []
        return [{"date": str(r.get("date") or "")[:10],
                 "state": str(r.get("state") or "unknown")} for r in rows]
    except Exception as e:
        print(f"[t-sim-review] load regime failed: {str(e)[:60]}")
        return []


def _split_rows(rows: List[Dict]):
    closed = [dict(r) for r in rows if str(r.get("status") or "") == "closed"]
    holding = [dict(r) for r in rows if str(r.get("status") or "") == "holding"]
    return closed, holding


def _base_perf_and_holding():
    """复用既有 `TX.sim_performance()` 的持有期/出口明细 + 持有中浮盈。"""
    try:
        from app import t_trade_exec as TX
        sp = TX.sim_performance() or {}
        return sp.get("closed") or {}, sp.get("holding") or {}
    except Exception as e:
        print(f"[t-sim-review] base perf failed: {str(e)[:70]}")
        return {}, {}


def _load_experiments() -> List[Dict]:
    try:
        rows = db.fetch(f"SELECT * FROM {_T_EXP} ORDER BY created_at DESC, exp_id DESC") or []
        return [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-sim-review] load experiments failed: {str(e)[:70]}")
        return []


def _load_weekly(limit: int = 12) -> List[Dict]:
    try:
        rows = db.fetch(
            f"SELECT week_end, as_of, n_closed, n_oos, n_holding, win_rate, "
            f"avg_pct, avg_net_pct, net_pnl, fee, ci_low, ci_high, "
            f"cur_dd_pct, max_dd_pct, cur_dd_giveback_pct, holding_cost, created_at "
            f"FROM {_T_WEEKLY} ORDER BY week_end DESC LIMIT %s", (int(limit),)) or []
        return [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-sim-review] load weekly failed: {str(e)[:70]}")
        return []


def portfolio_state() -> Dict:
    """当前组合指标（只读 t_sim_positions；供护栏与轻量调用）。"""
    rows = _load_sim_rows()
    closed, holding = _split_rows(rows)
    closed = _normalize_rows(closed)
    return _portfolio(closed, holding)


def guard_status() -> Dict:
    """当前护栏状态（组合风控卡片 + 调度判定）。"""
    return _guard_from_port(portfolio_state())


def allow_new_position(code: str = "", cost: float = 0.0, day: str = None) -> Dict:
    """自动建仓前调用：是否允许新开这一笔模拟底仓（护栏拦截）。"""
    port = portfolio_state()
    r = _allow_new_from(port, cost)
    r["code"] = str(code or "")
    r["day"] = day or _today()
    return r


def _metrics_for_scope(closed_norm: List[Dict], scope: str) -> Dict:
    if scope == "all":
        return _summarize(closed_norm)
    oos = [r for r in closed_norm
           if str(r.get("open_date") or "")[:10] >= OOS_START]
    return _summarize(oos)


def _guard_shadow_summary() -> Dict:
    """护栏对照影子（`t_manual_shadow.block_source='guard'`）汇总（只读）。"""
    empty = {"n": 0, "n_closed": 0, "open_n": 0, "open_cost": 0.0,
             "win": 0, "win_rate": 0.0, "avg_pct": 0.0, "avg_net_pct": 0.0,
             "pnl": 0.0, "fee": 0.0, "net_pnl": 0.0,
             "ci_net": _cluster_ci([], lambda r: 0.0)}
    try:
        rows = db.fetch(
            "SELECT code, name, shares, open_price, open_date, status, close_price, "
            "close_date, close_reason, pnl, pnl_pct FROM t_manual_shadow "
            "WHERE block_source='guard'", None) or []
    except Exception as e:
        print(f"[t-sim-review] load guard shadow failed: {str(e)[:60]}")
        return empty
    hold = [dict(r) for r in rows if str(r.get("status") or "") == "holding"]
    closed_raw = [dict(r) for r in rows if str(r.get("status") or "") == "closed"]
    if not closed_raw and not hold:
        return empty
    norm = _normalize_rows([{
        "shares": r.get("shares"), "cost": r.get("open_price"),
        "close_price": r.get("close_price"), "pnl": r.get("pnl"),
        "pnl_pct": r.get("pnl_pct"), "open_date": r.get("open_date"),
        "close_date": r.get("close_date"), "close_reason": r.get("close_reason"),
        "status": "closed",
    } for r in closed_raw])
    sm = _summarize(norm) if norm else _summarize([])
    out = {"n": len(rows), "n_closed": sm["n"], "open_n": len(hold),
           "open_cost": round(sum(float(r.get("shares") or 0)
                                  * float(r.get("open_price") or 0) for r in hold), 2),
           "win": sm["win"], "win_rate": sm["win_rate"],
           "avg_pct": sm["avg_pct"], "avg_net_pct": sm["avg_net_pct"],
           "pnl": sm["pnl"], "fee": sm["fee"], "net_pnl": sm["net_pnl"],
           "ci_net": sm["ci_net"]}
    return out


def performance(day: str = None, weekly_limit: int = 12) -> Dict:
    """完整绩效复核看板（/perf）。"""
    ensure_tables()
    d = day or _today()
    rows = _load_sim_rows()
    closed, holding = _split_rows(rows)
    regimes = _load_regimes()
    base_perf, hold_float = _base_perf_and_holding()
    out = _review_calc(closed, holding, regimes, d, base_perf=base_perf,
                       holding_float=hold_float)
    # 预登记台账（只读叠加当前进度，不写库）
    closed_norm = _normalize_rows(closed)
    all_m = _summarize(closed_norm)
    oos_m = _summarize([r for r in closed_norm
                        if str(r.get("open_date") or "")[:10] >= OOS_START])
    exps = []
    for e in _load_experiments():
        scope = str(e.get("scope") or "oos")
        m = all_m if scope == "all" else oos_m
        exps.append(_exp_progress(e, m, d))
    out["experiments"] = exps
    out["weekly"] = _load_weekly(weekly_limit)
    out["guard_shadow"] = _guard_shadow_summary()
    out["notice"] = (
        "主 KPI = 扣费净期望 + 按开仓日聚类 95% CI；胜率仅辅助（双阈值竞速下可被参数刷高）。"
        " 65 笔样本按日聚类后均值 CI 下沿≈0 ⇒ 方向为正、尚不能称稳。"
        " 任何候选改动先到「预登记台账」写判据，到截止日自动 GO/KILL。"
    )
    return out


def record_weekly(day: str = None, force: bool = False) -> Dict:
    """写本周绩效快照（每周一条，幂等；`force=True` 覆盖本周）。"""
    ensure_tables()
    d = day or _today()
    wk = _week_key(d)
    try:
        if not force:
            exists = db.fetch_one(
                f"SELECT week_end FROM {_T_WEEKLY} WHERE week_end=%s", (wk,))
            if exists:
                return {"saved": False, "skipped": "本周已有快照", "week_end": wk}
        perf = performance(day=d, weekly_limit=1)
        closed = perf["closed"]
        ci = perf["ci"]["net"]
        port = perf["portfolio"]
        row = {
            "week_end": wk,
            "as_of": d,
            "n_closed": int(closed.get("n") or 0),
            "n_oos": int(perf.get("oos_n") or 0),
            "n_holding": int(port.get("n_holding") or 0),
            "win_rate": float(closed.get("win_rate") or 0),
            "avg_pct": float(closed.get("avg_pct") or 0),
            "avg_net_pct": float(closed.get("avg_net_pct") or 0),
            "net_pnl": float(closed.get("net_pnl") or 0),
            "fee": float(closed.get("fee") or 0),
            "ci_low": ci.get("ci_low"),
            "ci_high": ci.get("ci_high"),
            "cur_dd_pct": float(port.get("cur_dd_pct") or 0),
            "max_dd_pct": float(port.get("max_dd_pct") or 0),
            "cur_dd_giveback_pct": float(port.get("cur_dd_giveback_pct") or 0),
            "holding_cost": float(port.get("holding_cost") or 0),
            "snapshot_json": json.dumps({
                "n": closed.get("n"), "win_rate": closed.get("win_rate"),
                "avg_net_pct": closed.get("avg_net_pct"),
                "ci_net": ci, "guard": perf.get("guard"),
                "slices": {k: {kk: {"n": vv.get("n"),
                                    "avg_net_pct": vv.get("avg_net_pct"),
                                    "win_rate": vv.get("win_rate")}
                               for kk, vv in v.items()}
                           for k, v in (perf.get("slices") or {}).items()},
            }, ensure_ascii=False),
            "created_at": _now(),
        }
        db.upsert(_T_WEEKLY, row, conflict_columns=["week_end"])
        return {"saved": True, "week_end": wk, "as_of": d,
                "n_closed": row["n_closed"], "avg_net_pct": row["avg_net_pct"],
                "ci_low": row["ci_low"], "max_dd_pct": row["max_dd_pct"]}
    except Exception as e:
        print(f"[t-sim-review] record_weekly failed: {str(e)[:80]}")
        return {"saved": False, "error": str(e)[:100], "week_end": wk}


def register_experiment(payload: Dict) -> Dict:
    """预登记一个候选改动（先写判据/样本量/截止日，再谈效果）。"""
    ensure_tables()
    p = payload or {}
    name = str(p.get("name") or "").strip()
    metric = str(p.get("metric") or "net_expectation").strip()
    if not name:
        return {"ok": False, "error": "缺少 name"}
    if metric not in METRICS:
        return {"ok": False, "error": f"metric 必须是 {list(METRICS)} 之一"}
    try:
        target = float(p.get("target_value"))
    except Exception:  # noqa: except_pass  参数校验失败由下面统一返回错误
        return {"ok": False, "error": "target_value 必须是数字"}
    try:
        _mn = p.get("min_n")
        min_n = int(40 if _mn is None else _mn)
    except Exception:  # noqa: except_pass  同上
        return {"ok": False, "error": "min_n 必须是整数"}
    if min_n < 1:
        return {"ok": False, "error": "min_n 必须 ≥ 1"}
    deadline = str(p.get("deadline") or "").strip()[:10]
    if not deadline:
        deadline = (_date.fromisoformat(_today()) + timedelta(days=60)).isoformat()
    try:
        _date.fromisoformat(deadline)
    except Exception:  # noqa: except_pass  同上
        return {"ok": False, "error": "deadline 需为 YYYY-MM-DD"}
    scope = str(p.get("scope") or "oos").strip()
    if scope not in ("oos", "all"):
        return {"ok": False, "error": "scope 必须是 oos 或 all"}
    exp_id = str(p.get("exp_id") or "").strip()
    if not exp_id:
        import uuid
        exp_id = "exp_" + _today().replace("-", "") + "_" + uuid.uuid4().hex[:6]
    now = _now()
    row = {
        "exp_id": exp_id,
        "name": name,
        "hypothesis": str(p.get("hypothesis") or "").strip(),
        "variable": str(p.get("variable") or "").strip(),
        "metric": metric,
        "target_value": target,
        "min_n": min_n,
        "deadline": deadline,
        "scope": scope,
        "status": "open",
        "result_json": None,
        "created_at": str(p.get("created_at") or now),
        "updated_at": now,
        "decided_at": None,
    }
    try:
        db.upsert(_T_EXP, row, conflict_columns=["exp_id"])
    except Exception as e:
        print(f"[t-sim-review] register_experiment failed: {str(e)[:80]}")
        return {"ok": False, "error": str(e)[:100]}
    return {"ok": True, "experiment": row}


def evaluate_experiments(day: str = None) -> Dict:
    """到截止日自动判定 open 实验：达标 GO / 未达标 KILL / 样本不足 INCONCLUSIVE。

    ⚠️ 判定只写回 `t_sim_experiments`，**不改任何策略参数**（GO 也是人工再落地）。
    """
    ensure_tables()
    d = day or _today()
    rows = _load_sim_rows()
    closed = _normalize_rows([r for r in rows if str(r.get("status") or "") == "closed"])
    cache = {"oos": _summarize([r for r in closed
                                if str(r.get("open_date") or "")[:10] >= OOS_START]),
             "all": _summarize(closed)}
    decided = []
    for e in _load_experiments():
        if str(e.get("status") or "open") != "open":
            continue
        scope = str(e.get("scope") or "oos")
        prog = _exp_progress(e, cache.get(scope, cache["oos"]), d)
        if prog["status"] == "open":
            continue
        now = _now()
        try:
            db.execute(
                f"UPDATE {_T_EXP} SET status=%s, result_json=%s, updated_at=%s, "
                f"decided_at=%s WHERE exp_id=%s",
                (prog["status"], json.dumps(prog, ensure_ascii=False),
                 now, now, e.get("exp_id")))
            decided.append({"exp_id": e.get("exp_id"), "name": e.get("name"),
                            "status": prog["status"],
                            "value": prog["progress"]["value"],
                            "n": prog["progress"]["n"]})
        except Exception as ex:
            print(f"[t-sim-review] decide {e.get('exp_id')} failed: {str(ex)[:60]}")
    return {"day": d, "decided": decided}


def list_experiments(day: str = None) -> Dict:
    """预登记台账列表（含当前进度与到期判定预览）。"""
    ensure_tables()
    d = day or _today()
    rows = _load_sim_rows()
    closed = _normalize_rows([r for r in rows if str(r.get("status") or "") == "closed"])
    cache = {"oos": _summarize([r for r in closed
                                if str(r.get("open_date") or "")[:10] >= OOS_START]),
             "all": _summarize(closed)}
    items = []
    for e in _load_experiments():
        scope = str(e.get("scope") or "oos")
        items.append(_exp_progress(e, cache.get(scope, cache["oos"]), d))
    return {"day": d, "metrics": METRICS, "metric_cn": _METRIC_CN,
            "experiments": items}
