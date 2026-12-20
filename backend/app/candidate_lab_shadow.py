# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】候选策略影子台账（P1，2026-12-20）—— 只观察，不进决策链
================================================================================
接着 P0（`candidate_lab.py` 的统一回测对比）做 P1：**冻结判据 + 每日影子记录**。

一、为什么需要影子台账
  P0 的 37 日回测已经"看过数据"（10-23~12-18）⇒ 那 8 个策略的成绩只能当**开发样本**；
  真正能不能用，要看**冻结判据之后**的新交易日（前瞻样本）。
  做法：每天日批记录「如果按策略买，会买哪几只」，之后按统一口径回填 T+1/T+2 入场、
  持有 5 日收盘的收益；等样本够了按冻结判据出 GO / DOWNGRADE / KILL。

二、冻结判据（2026-12-20 冻结，之后**不许看结果改**）
  · 前瞻起点：`FORWARD_START = 2026-12-21`（P0 用过的 12-18 及之前只作 is_forward=0 样例）
  · 样本门槛：前瞻信号日 ≥ 20 且已成交笔数 ≥ 60
  · GO：样本达标 ∧ 均收益 > 0 ∧ 胜率 ≥ 50% ∧ 盈亏比 ≥ 1.2
        ∧ 均收益 ≥ 全买等权基准 ∧ 均收益 ≥ 随机5基准
        ∧ 组合最大回撤 ≤ 15% ∧ 前后两段（按信号日中位切）均收益均 > 0
  · KILL：样本达标且（均收益 ≤ 0 或 盈亏比 < 1.0）
  · DOWNGRADE：样本达标但未达 GO 且未触发 KILL
  · INSUFFICIENT：样本未达标（不输出结论）
  ⚠️ 基准（`all_equal`/`random5`）只作为对照，结论恒为 `BASELINE`，不参与 GO/KILL 评审。

三、写范围（红线）
  · 只写自己的表 `candidate_lab_shadow`，**不碰**任何生产表 / 评分 / 闸门 / regime / 模拟盘。
  · 台账是**前瞻记录**：选股结果在信号日当天写入，之后代码/数据变更不回溯改写选股；
    只允许回填 entry/exit/ret/status 这些"事后结果"字段。
================================================================================
"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app import candidate_lab as lab
from app.database import db

TABLE = "candidate_lab_shadow"
_READY = False

# ── 冻结判据（2026-12-20 冻结；改这里必须走预登记纪律，不许看前瞻结果改）──
FORWARD_START = "2026-12-21"
MIN_SIGNAL_DAYS = 20
MIN_TRADES = 60
GO_MIN_WIN_RATE = 50.0
GO_MIN_PROFIT_FACTOR = 1.2
GO_MAX_DRAWDOWN = 15.0
BASELINES = ("all_equal", "random5")
CRITERIA = {
    "forward_start": FORWARD_START,
    "min_signal_days": MIN_SIGNAL_DAYS,
    "min_trades": MIN_TRADES,
    "go": {"mean_ret_gt": 0.0, "win_rate_gte": GO_MIN_WIN_RATE,
           "profit_factor_gte": GO_MIN_PROFIT_FACTOR,
           "beat": ["all_equal", "random5"],
           "max_drawdown_lte": GO_MAX_DRAWDOWN,
           "both_halves_positive": True},
    "kill": {"mean_ret_le": 0.0, "profit_factor_lt": 1.0},
    "downgrade": "样本达标但未达 GO 且未触发 KILL",
}
DISCLAIMER = ("P1 影子台账：每日记录策略选股并按统一口径回填事后收益；"
              "只观察、不进决策链。前瞻样本需 ≥20 信号日且 ≥60 笔才有结论。")


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def _bj_date() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return f
    except (TypeError, ValueError):
        return None


def ensure_table() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            date TEXT NOT NULL,
            strategy TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT,
            confidence REAL,
            hold_days INTEGER,
            entry_offset INTEGER,
            gap_filter REAL,
            is_forward INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            skip_reason TEXT,
            entry_date TEXT,
            entry_price REAL,
            exit_date TEXT,
            exit_price REAL,
            ret_pct REAL,
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (date, strategy, code)
        )
    """)
    _READY = True


def _latest_scan_date() -> str:
    try:
        r = db.fetch_one("SELECT MAX(scan_date) AS d FROM strategy_results")
        return str((r or {}).get("d") or "")[:10]
    except Exception as e:
        print(f"[lab_shadow] latest scan query failed: {str(e)[:60]}")
        return ""


# ══════════════════════════════════════════════════════════════════════════
#  ① 每日记录（信号日当天写入）
# ══════════════════════════════════════════════════════════════════════════

def record_day(day: str = None, top_n: int = None) -> Dict:
    """记录某日各策略的选股结果（幂等；保留已有 entry/exit/status 不被重跑冲掉）。"""
    ensure_table()
    d = str(day or _latest_scan_date() or "")[:10]
    if not d:
        return {"ok": False, "error": "无 scan_date"}
    days_map, _st = lab.load_candidates(d, d)
    cands = days_map.get(d) or []
    if not cands:
        return {"ok": False, "date": d, "error": f"{d} 无候选记录"}
    facts = lab.load_facts([c["code"] for c in cands], d, d)
    forward = 1 if d >= FORWARD_START else 0
    top = int(top_n or lab.TOP_N_DEFAULT)
    by_code = {c["code"]: c for c in cands}
    try:
        existing_rows = db.fetch(f"SELECT * FROM {TABLE} WHERE date=%s", (d,)) or []
    except Exception as e:
        print(f"[lab_shadow] read existing failed: {str(e)[:60]}")
        existing_rows = []
    existing = {(str(r.get("strategy")), str(r.get("code"))): dict(r)
                for r in existing_rows}
    out_rows: List[Dict] = []
    by_strategy: Dict[str, int] = {}
    for strat in lab.STRATEGIES:
        key = strat["key"]
        picked = lab.select_codes(strat, cands, facts, d, top)
        by_strategy[key] = len(picked)
        for code in picked:
            c = by_code.get(code) or {}
            ex = existing.get((key, code)) or {}
            row = {
                "date": d, "strategy": key, "code": code,
                "name": str(c.get("name") or ex.get("name") or ""),
                "confidence": _num(c.get("confidence")),
                "hold_days": lab.HOLD_DAYS_DEFAULT,
                "entry_offset": int(strat.get("entry_offset") or 1),
                "gap_filter": (float(strat["gap_filter"]) if strat.get("gap_filter") else None),
                "is_forward": forward,
                "status": str(ex.get("status") or "pending"),
                "skip_reason": ex.get("skip_reason"),
                "entry_date": ex.get("entry_date"),
                "entry_price": ex.get("entry_price"),
                "exit_date": ex.get("exit_date"),
                "exit_price": ex.get("exit_price"),
                "ret_pct": ex.get("ret_pct"),
                "created_at": str(ex.get("created_at") or _now()),
                "updated_at": _now(),
            }
            out_rows.append(row)
    if out_rows:
        db.upsert_many(TABLE, out_rows, ["date", "strategy", "code"], page_size=100)
    return {"ok": True, "date": d, "forward": bool(forward),
            "n_candidates": len(cands), "rows": len(out_rows),
            "by_strategy": by_strategy}


# ══════════════════════════════════════════════════════════════════════════
#  ② 回填事后结果（统一口径：T+1/T+2 开盘 / 持有 N 日收盘 / 扣成本）
# ══════════════════════════════════════════════════════════════════════════

def _set_skip(row: Dict, reason: str) -> None:
    row["status"] = "skipped"
    row["skip_reason"] = reason[:80]
    row["entry_date"] = row.get("entry_date") or None
    row["updated_at"] = _now()


def _set_filled(row: Dict, entry_date: str, entry_price: float,
                exit_date: str, exit_price: float) -> None:
    ret = ((exit_price / entry_price) * (1 - lab._TOTAL_COST) - 1) * 100
    row["status"] = "filled"
    row["skip_reason"] = None
    row["entry_date"] = entry_date
    row["entry_price"] = round(entry_price, 4)
    row["exit_date"] = exit_date
    row["exit_price"] = round(exit_price, 4)
    row["ret_pct"] = round(ret, 2)
    row["updated_at"] = _now()


def update_shadow(limit_days: int = 45) -> Dict:
    """回填 pending 行的入场/退出/收益；数据未到的保持 pending。"""
    ensure_table()
    since = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=limit_days)
             ).strftime("%Y-%m-%d")
    try:
        rows = db.fetch(
            f"SELECT * FROM {TABLE} WHERE status='pending' AND date >= %s "
            f"ORDER BY date, strategy, code", (since,)) or []
    except Exception as e:
        return {"ok": False, "error": f"读取 pending 失败: {str(e)[:70]}"}
    rows = [dict(r) for r in rows]
    if not rows:
        return {"ok": True, "checked": 0, "filled": 0, "skipped": 0,
                "pending": 0, "changed": 0}
    codes = sorted({str(r.get("code") or "")[:6] for r in rows if r.get("code")})
    start = min(str(r.get("date") or "")[:10] for r in rows if r.get("date"))
    try:
        prices, cal = lab.load_prices(codes, start)
    except Exception as e:
        return {"ok": False, "error": f"行情读取失败: {str(e)[:70]}"}
    cal_idx = {d: i for i, d in enumerate(cal)}
    latest = cal[-1] if cal else ""
    filled = skipped = pending = 0
    changed: List[Dict] = []
    for r in rows:
        d = str(r.get("date") or "")[:10]
        code = str(r.get("code") or "")[:6]
        si = cal_idx.get(d)
        if si is None:
            _set_skip(r, "non_trading_day")
            skipped += 1
            changed.append(r)
            continue
        off = max(1, int(r.get("entry_offset") or 1))
        ei = si + off
        if ei >= len(cal):
            pending += 1
            continue
        ed = cal[ei]
        pq = prices.get(code) or {}
        eopen = _num((pq.get(ed) or {}).get("open"))
        if eopen is None or eopen <= 0:
            if ed >= latest:
                pending += 1
            else:
                _set_skip(r, "entry_no_price")
                skipped += 1
                changed.append(r)
            continue
        if r.get("gap_filter"):
            prev = _num((pq.get(cal[ei - 1]) or {}).get("close")) if ei > 0 else None
            if prev and prev > 0 and (eopen / prev - 1) > float(r["gap_filter"]):
                _set_skip(r, "gap_gt_%g_pct" % (float(r["gap_filter"]) * 100))
                skipped += 1
                changed.append(r)
                continue
        hold = max(1, int(r.get("hold_days") or lab.HOLD_DAYS_DEFAULT))
        xi = ei + hold - 1
        if xi >= len(cal):
            pending += 1
            continue
        xd = cal[xi]
        if xd > latest:
            pending += 1
            continue
        xclose = _num((pq.get(xd) or {}).get("close"))
        if xclose is None or xclose <= 0:
            _set_skip(r, "exit_no_price")
            skipped += 1
            changed.append(r)
            continue
        _set_filled(r, ed, eopen, xd, xclose)
        filled += 1
        changed.append(r)
    if changed:
        try:
            db.upsert_many(TABLE, changed, ["date", "strategy", "code"], page_size=100)
        except Exception as e:
            return {"ok": False, "error": f"回填写入失败: {str(e)[:70]}",
                    "checked": len(rows), "filled": filled, "skipped": skipped,
                    "pending": pending, "changed": 0}
    return {"ok": True, "checked": len(rows), "filled": filled,
            "skipped": skipped, "pending": pending, "changed": len(changed)}


# ══════════════════════════════════════════════════════════════════════════
#  ③ 前瞻统计与冻结判据裁决
# ══════════════════════════════════════════════════════════════════════════

def _daily_from_filled(rows: List[Dict], prices: Dict, cal: List[str]) -> Dict[str, List[float]]:
    """从已成交影子行重建每日等权收益路径（与 P0 同口径：入场价开盘→收盘，退出日扣成本）。"""
    cal_idx = {d: i for i, d in enumerate(cal)}
    daily: Dict[str, List[float]] = defaultdict(list)
    for r in rows:
        if str(r.get("status") or "") != "filled":
            continue
        code = str(r.get("code") or "")[:6]
        ei = cal_idx.get(str(r.get("entry_date") or "")[:10])
        xi = cal_idx.get(str(r.get("exit_date") or "")[:10])
        eopen = _num(r.get("entry_price"))
        if ei is None or xi is None or xi < ei or not eopen or eopen <= 0:
            continue
        pq = prices.get(code) or {}
        for j in range(ei, xi + 1):
            cj = _num((pq.get(cal[j]) or {}).get("close"))
            if cj is None or cj <= 0:
                continue
            if j == ei:
                rp = (cj / eopen - 1) * 100
            else:
                cp = _num((pq.get(cal[j - 1]) or {}).get("close"))
                rp = ((cj / cp - 1) * 100) if (cp and cp > 0) else 0.0
            if j == xi:
                rp = ((1 + rp / 100) * (1 - lab._TOTAL_COST) - 1) * 100
            daily[cal[j]].append(rp)
    return dict(daily)


def _halves(filled: List[Dict]) -> Tuple[Optional[float], Optional[float]]:
    if len(filled) < 2:
        return None, None
    s = sorted(filled, key=lambda x: str(x.get("date") or ""))
    mid = len(s) // 2
    a = [float(x["ret_pct"]) for x in s[:mid] if x.get("ret_pct") is not None]
    b = [float(x["ret_pct"]) for x in s[mid:] if x.get("ret_pct") is not None]
    return (round(sum(a) / len(a), 2) if a else None,
            round(sum(b) / len(b), 2) if b else None)


def _eval_strategy(strat: Dict, rows: List[Dict], prices: Dict, cal: List[str],
                   start: str, end: str) -> Dict:
    filled = [r for r in rows if str(r.get("status")) == "filled"
              and r.get("ret_pct") is not None]
    ts = lab.trade_stats([{"ret": r.get("ret_pct")} for r in filled])
    n_days = len({str(r.get("date") or "")[:10] for r in filled})
    daily = _daily_from_filled(filled, prices, cal)
    es = lab.equity_stats(daily, cal, start, end)
    h1, h2 = _halves(filled)
    skip_gap = sum(1 for r in rows if str(r.get("skip_reason") or "").startswith("gap"))
    skip_px = sum(1 for r in rows if "no_price" in str(r.get("skip_reason") or "")
                  or "non_trading" in str(r.get("skip_reason") or ""))
    pending = sum(1 for r in rows if str(r.get("status")) == "pending")
    return {
        "key": strat["key"], "label": strat["label"],
        **ts, "n_days": n_days,
        "total_return": es.get("total_return"), "max_drawdown": es.get("max_drawdown"),
        "sharpe": es.get("sharpe"),
        "halves_first": h1, "halves_second": h2,
        "skipped_gap": skip_gap, "skipped_no_price": skip_px, "pending_rows": pending,
    }


def verdict_for(strat_key: str, m: Dict, all_eq: Dict = None,
                rnd: Dict = None) -> Tuple[str, str]:
    """按冻结判据给单个策略裁决 ⇒ `(verdict, reason)`。纯函数，可单测。"""
    if strat_key in BASELINES:
        return "BASELINE", "基准（只作对照，不参与 GO/KILL）"
    n_days = int(m.get("n_days") or 0)
    n_trades = int(m.get("n") or 0)
    if n_days < MIN_SIGNAL_DAYS or n_trades < MIN_TRADES:
        return ("INSUFFICIENT",
                f"样本不足：{n_days} 信号日 / {n_trades} 笔（需 ≥{MIN_SIGNAL_DAYS} 日且 ≥{MIN_TRADES} 笔）")
    mean, pf, wr = m.get("avg_ret"), m.get("profit_factor"), m.get("win_rate")
    dd = m.get("max_drawdown")
    if mean is None:
        return "INSUFFICIENT", "无已成交样本"
    if mean <= 0 or (pf is not None and pf < 1.0):
        return "KILL", f"均收益 {mean}% ≤0 或 盈亏比 {pf} <1.0"
    reasons: List[str] = []
    if wr is None or wr < GO_MIN_WIN_RATE:
        reasons.append(f"胜率 {wr}% <{GO_MIN_WIN_RATE}%")
    if pf is None or pf < GO_MIN_PROFIT_FACTOR:
        reasons.append(f"盈亏比 {pf} <{GO_MIN_PROFIT_FACTOR}")
    if not all_eq or all_eq.get("avg_ret") is None:
        reasons.append("缺 all_equal 基准")
    elif mean < all_eq["avg_ret"]:
        reasons.append(f"均收益 {mean}% < 全买基准 {all_eq['avg_ret']}%")
    if not rnd or rnd.get("avg_ret") is None:
        reasons.append("缺 random5 基准")
    elif mean < rnd["avg_ret"]:
        reasons.append(f"均收益 {mean}% < 随机基准 {rnd['avg_ret']}%")
    if dd is None or dd > GO_MAX_DRAWDOWN:
        reasons.append(f"最大回撤 {dd}% >{GO_MAX_DRAWDOWN}%")
    h1, h2 = m.get("halves_first"), m.get("halves_second")
    if h1 is None or h2 is None or h1 <= 0 or h2 <= 0:
        reasons.append(f"前后两段未同为正（{h1}% / {h2}%）")
    if reasons:
        return "DOWNGRADE", "未达 GO：" + "；".join(reasons)
    return "GO", "样本达标且跑赢两基准，胜率/盈亏比/回撤/分段全部达标"


def report() -> Dict:
    """读取前瞻样本（is_forward=1）→ 统计各策略 → 按冻结判据出结论。"""
    ensure_table()
    base = {"ok": True, "forward_start": FORWARD_START, "criteria": CRITERIA,
            "disclaimer": DISCLAIMER}
    try:
        rows = db.fetch(
            f"SELECT * FROM {TABLE} WHERE is_forward=1 ORDER BY date, strategy, code") or []
    except Exception as e:
        return {**base, "ok": False, "error": f"读取影子表失败: {str(e)[:70]}",
                "n_rows": 0, "strategies": []}
    rows = [dict(r) for r in rows]
    if not rows:
        return {**base, "n_rows": 0, "strategies": [],
                "note": f"尚无前瞻样本（{FORWARD_START} 起日批每日自动记录）"}
    by_s: Dict[str, List[Dict]] = defaultdict(list)
    for r in rows:
        by_s[str(r.get("strategy") or "")].append(r)
    codes = sorted({str(r.get("code") or "")[:6] for r in rows
                    if str(r.get("status")) == "filled"})
    start = min(str(r.get("date") or "")[:10] for r in rows)
    start_eval = max(start, FORWARD_START)
    try:
        prices, cal = lab.load_prices(codes, start_eval)
    except Exception as e:
        return {**base, "ok": False, "error": f"行情读取失败: {str(e)[:70]}",
                "n_rows": len(rows), "strategies": []}
    ends = [str(r.get("exit_date") or "")[:10] for r in rows
            if str(r.get("status")) == "filled" and r.get("exit_date")]
    end_eval = max(ends) if ends else ""
    if cal:
        last_cal = cal[-1]
        end_eval = min(end_eval, last_cal) if end_eval else last_cal
    else:
        end_eval = start_eval
    out: List[Dict] = []
    for strat in lab.STRATEGIES:
        m = _eval_strategy(strat, by_s.get(strat["key"]) or [], prices, cal,
                           start_eval, end_eval)
        out.append(m)
    by_key = {x["key"]: x for x in out}
    for m in out:
        v, why = verdict_for(m["key"], m, by_key.get("all_equal"), by_key.get("random5"))
        m["verdict"], m["verdict_reason"] = v, why
    return {
        **base, "n_rows": len(rows),
        "sample_days": len({str(r.get("date") or "")[:10] for r in rows}),
        "period": {"start": start_eval, "end": end_eval},
        "strategies": out,
    }
