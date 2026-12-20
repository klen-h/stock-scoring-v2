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
  ⚠️ 实现口径（自 P1 上线起即如此，**不放宽**）：门槛里的"信号日"只数**至少有 1 笔已成交**的
    信号日（`n_days`）；有选股但当日全部被跳过的日子记在 `signal_days` 里，只展示、不计入门槛。

三、写范围（红线）
  · 只写自己的表 `candidate_lab_shadow`，**不碰**任何生产表 / 评分 / 闸门 / regime / 模拟盘。
  · 台账是**前瞻记录**：选股结果在信号日当天写入，之后代码/数据变更不回溯改写选股；
    只允许回填 entry/exit/ret/status 这些"事后结果"字段。

四、采集纪律（2026-12-20 加固；**不是判据**，不改变第二节的任何阈值）
  · **首次记录为准**：同日同策略已有行 ⇒ 重跑不增不删，只在返回值 / 健康报告里披露 `drift`
    （旧实现"只增不删"——上游候选集晚到或重算时，同一天会变成两次结果的并集）。
  · **事实宽表缺日不记退化选股**：`stock_facts_wide` 当日无行时，依赖它的三个策略
    （score_top5 / flow_top5 / conf_div5）当日**不写**，等自愈补录；库查询失败 ⇒ 整次可重试。
  · **自愈补录** `backfill_missing()`：前瞻起点起「有候选扫描、但整日或部分策略缺记录」的
    交易日逐日补（只用信号日当日数据，无前视）；补录行的 `created_at` 晚于信号日 ⇒ 健康报告披露。
  · **日历不可用 ⇒ 什么都不动**：sh000001 无日线时不再把 pending 判成 non_trading_day；
    信号日是交易日却不在日历 ⇒ 保持 pending（`calendar_gap`），等行情补齐。
  · **无价宽限**：入/出场日无价时再等 `MISSING_PRICE_GRACE` 个交易日仍无价才判 skipped
    （防个别票行情晚到被提前判死）。
  · **报告只认前瞻行**：`is_forward=1 AND date >= FORWARD_START` 双条件（样例行绝不进裁决）。
  · 已知口径限制（如实披露，不修）：入场日停牌/无价 ⇒ 该笔不成交（skipped）；
    **退出日停牌/无价 ⇒ 该笔整笔 skipped、不计入统计**（与 P0 一致；P2 纸面账户对同一情形是
    "继续持有到有价日"——两者口径不同，比较 P1/P2 时须知）。
    一字涨停/跌停"挂了但成交不了"未建模（P0 起的统一简化）。
================================================================================
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app import candidate_lab as lab
from app.database import db

TABLE = "candidate_lab_shadow"
_READY = False
_BJ = timezone(timedelta(hours=8))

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

# ── 采集纪律 / 健康口径（2026-12-20 加固；**不是判据**，不参与 GO/KILL）──
BACKFILL_MAX_DAYS = 30        # 自愈补录最多回看 N 个自然日
BACKFILL_MAX_RUN = 10         # 单次补录最多处理 N 个交易日（其余留给下次日批）
MISSING_PRICE_GRACE = 2       # 入/出场日无价：再等 N 个交易日仍无价才判 skipped
STALE_PENDING_TDAYS = 10      # 信号日距今超过 N 个交易日仍 pending ⇒ 久未回填
HEALTH_MISSING_STREAK = 2     # 连续 N 个「有扫描」交易日无前瞻记录 ⇒ 明确 warning
_BATCH_CUTOFF_HM = 2330       # 当晚 23:30 后仍未记录 ⇒ 不再当作"日批还在跑"


def _now() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S")


def _bj_date() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d")


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return f
    except (TypeError, ValueError):
        return None


def _is_trading_day(day: str) -> bool:
    """`flash.rules.is_trading_day`（外部日历优先、手工表兜底）。

    异常时按**交易日**处理：宁可让行多 pending 一天，也不能把真信号判死。
    """
    try:
        from app.flash.rules import is_trading_day
        return bool(is_trading_day(datetime.strptime(str(day)[:10], "%Y-%m-%d")))
    except Exception:
        return True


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


def _needs_facts(strat: Dict) -> bool:
    """该策略的选股是否依赖 `stock_facts_wide`（缺日时会退化 ⇒ 不许记录）。"""
    mode = strat.get("mode")
    return mode == "div" or (mode == "field" and strat.get("field") != "confidence")


# ══════════════════════════════════════════════════════════════════════════
#  ① 每日记录（信号日当天写入）
# ══════════════════════════════════════════════════════════════════════════

def record_day(day: str = None, top_n: int = None,
               now: Optional[datetime] = None) -> Dict:
    """记录某日各策略的选股结果。

    幂等规则 = **首次记录为准**：同日同策略已有行 ⇒ 不增不删（已有 status/entry/exit 原样保留），
    重算结果与首次不同只在 `drift` 里披露；该策略当日一行都没有（上次没记上）⇒ 现在补记。

    返回 `retryable=True` 表示是库/行情瞬时故障，调用方应稍后重试而不是当作"当日无候选"。
    `now` 仅供单测注入写入时间；默认取北京时间当前。
    """
    ensure_table()
    d = str(day or _latest_scan_date() or "")[:10]
    ts = (now or datetime.now(_BJ)).strftime("%Y-%m-%d %H:%M:%S")
    if not d:
        return _retryable("无 scan_date（strategy_results 不可读或为空）", date="")
    try:
        days_map, _st = lab.load_candidates(d, d)
    except Exception as e:
        return _retryable(f"strategy_results 读取失败: {str(e)[:70]}", date=d)
    cands = days_map.get(d) or []
    if not cands:
        return {"ok": False, "retryable": False, "date": d,
                "error": f"{d} 无候选记录（strategy_results 无该日数据）"}
    avail = lab.facts_day_available(d)          # True / False / None(查询失败)
    if avail is None:
        return _retryable("stock_facts_wide 读取失败", date=d)
    try:
        facts = lab.load_facts([c["code"] for c in cands], d, d, strict=True) if avail else {}
    except Exception as e:
        return _retryable(f"stock_facts_wide 读取失败: {str(e)[:70]}", date=d)
    forward = 1 if d >= FORWARD_START else 0
    top = int(top_n or lab.TOP_N_DEFAULT)
    by_code = {c["code"]: c for c in cands}
    try:
        existing_rows = db.fetch(f"SELECT * FROM {TABLE} WHERE date=%s", (d,)) or []
    except Exception as e:
        return _retryable(f"读取已有影子行失败: {str(e)[:70]}", date=d)
    existing = {(str(r.get("strategy")), str(r.get("code"))): dict(r)
                for r in existing_rows}
    have_by_strat: Dict[str, set] = defaultdict(set)
    for (sk, code) in existing:
        have_by_strat[sk].add(code)
    out_rows: List[Dict] = []
    by_strategy: Dict[str, int] = {}
    frozen: List[str] = []
    drift: Dict[str, Dict] = {}
    facts_missing: List[str] = []
    for strat in lab.STRATEGIES:
        key = strat["key"]
        if avail is False and _needs_facts(strat):
            # 事实宽表当日缺行 ⇒ score/flow/div 会退化成置信度排序，宁缺勿错
            facts_missing.append(key)
            by_strategy[key] = 0
            continue
        picked = lab.select_codes(strat, cands, facts, d, top)
        have = have_by_strat.get(key) or set()
        if have:
            by_strategy[key] = len(have)
            if set(picked) != have:
                drift[key] = {"added": sorted(set(picked) - have),
                              "removed": sorted(have - set(picked))}
                frozen.append(key)
            continue
        by_strategy[key] = len(picked)
        for code in picked:
            c = by_code.get(code) or {}
            out_rows.append({
                "date": d, "strategy": key, "code": code,
                "name": str(c.get("name") or ""),
                "confidence": _num(c.get("confidence")),
                "hold_days": lab.HOLD_DAYS_DEFAULT,
                "entry_offset": int(strat.get("entry_offset") or 1),
                "gap_filter": (float(strat["gap_filter"]) if strat.get("gap_filter") else None),
                "is_forward": forward,
                "status": "pending",
                "skip_reason": None,
                "entry_date": None, "entry_price": None,
                "exit_date": None, "exit_price": None, "ret_pct": None,
                "created_at": ts, "updated_at": ts,
            })
    if out_rows:
        try:
            db.upsert_many(TABLE, out_rows, ["date", "strategy", "code"], page_size=100)
        except Exception as e:
            return _retryable(f"影子行写入失败: {str(e)[:70]}", date=d)
    return {"ok": True, "date": d, "forward": bool(forward),
            "n_candidates": len(cands), "rows": len(out_rows),
            "by_strategy": by_strategy, "frozen": frozen, "drift": drift,
            "facts_missing": facts_missing,
            "complete": (not facts_missing and not drift)}


def backfill_missing(max_days: int = None, max_run: int = None,
                     now: Optional[datetime] = None) -> Dict:
    """自愈补录：前瞻起点起「有候选扫描、但整日或部分策略缺记录」的交易日逐日补。

    覆盖三种漏记：① 当晚任务失败/被跳过（整日缺）；② 事实宽表当时未就绪（部分策略缺）；
    ③ 人工漏跑。只用信号日当日数据重算选股，**无前视**；补录行由 `health()` 的
    `late_recorded_days` 披露供复核。样例行（起点之前）不在范围内。
    """
    ensure_table()
    t = now or datetime.now(_BJ)
    today = t.strftime("%Y-%m-%d")
    if today < FORWARD_START:
        return {"ok": True, "days": [], "failed": [], "recorded": 0, "missing": [],
                "note": "前瞻起点未到，无需补录"}
    since = max(FORWARD_START, (t - timedelta(
        days=int(max_days or BACKFILL_MAX_DAYS))).strftime("%Y-%m-%d"))
    try:
        scan_days = [str(r.get("scan_date") or "")[:10] for r in (db.fetch(
            "SELECT DISTINCT scan_date FROM strategy_results "
            "WHERE scan_date >= %s AND scan_date <= %s ORDER BY scan_date",
            (since, today)) or [])]
        have = db.fetch(
            f"SELECT date, strategy FROM {TABLE} WHERE is_forward=1 AND date >= %s",
            (since,)) or []
    except Exception as e:
        return _retryable(f"补录前检查失败: {str(e)[:70]}", days=[], failed=[],
                          recorded=0, missing=[])
    have_by_day: Dict[str, set] = defaultdict(set)
    for r in have:
        have_by_day[str(r.get("date") or "")[:10]].add(str(r.get("strategy") or ""))
    full = {s["key"] for s in lab.STRATEGIES}
    missing = [d for d in scan_days if d and have_by_day.get(d) != full]
    limit = int(max_run or BACKFILL_MAX_RUN)
    todo = missing[-limit:]              # 最新的优先，其余留给下次日批
    done: List[str] = []
    failed: List[str] = []
    recorded = 0
    for d in sorted(todo):
        rec = record_day(d, now=t)
        if rec.get("ok"):
            done.append(d)
            recorded += int(rec.get("rows") or 0)
        else:
            failed.append(d)
    return {"ok": True, "since": since, "missing": missing, "days": done,
            "failed": failed, "recorded": recorded}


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


def _resolve_row(r: Dict, prices: Dict, cal: List[str], cal_idx: Dict,
                 latest_i: int) -> str:
    """单行回填决策（只改传入的行字典）⇒ 'filled' | 'skipped' | 'pending'。

    skipped 只在"确定不可能再成交/退出"时才下：
      · 信号日不是交易日（rules 判定）⇒ non_trading_day
      · 入场日无价且已过宽限期 ⇒ entry_no_price；退出日同理 ⇒ exit_no_price
      · 高开过滤触发 ⇒ gap_gt_N_pct
    其余一律 pending，等下一次日批重访。
    """
    d = str(r.get("date") or "")[:10]
    code = str(r.get("code") or "")[:6]
    si = cal_idx.get(d)
    if si is None:
        if _is_trading_day(d):
            return "pending"                       # 交易日却不在日历 ⇒ 行情缺口，等补齐
        _set_skip(r, "non_trading_day")
        return "skipped"
    off = max(1, int(r.get("entry_offset") or 1))
    ei = si + off
    if ei > latest_i:
        return "pending"                           # 入场日还没到
    ed = cal[ei]
    pq = prices.get(code) or {}
    eopen = _num((pq.get(ed) or {}).get("open"))
    if eopen is None or eopen <= 0:
        if latest_i - ei <= MISSING_PRICE_GRACE:
            return "pending"                       # 可能只是行情晚到，再等等
        _set_skip(r, "entry_no_price")
        return "skipped"
    if r.get("gap_filter"):
        prev = _num((pq.get(cal[ei - 1]) or {}).get("close")) if ei > 0 else None
        if prev and prev > 0 and (eopen / prev - 1) > float(r["gap_filter"]):
            _set_skip(r, "gap_gt_%g_pct" % (float(r["gap_filter"]) * 100))
            return "skipped"
    hold = max(1, int(r.get("hold_days") or lab.HOLD_DAYS_DEFAULT))
    xi = ei + hold - 1
    if xi > latest_i:
        return "pending"                           # 未到期
    xd = cal[xi]
    xclose = _num((pq.get(xd) or {}).get("close"))
    if xclose is None or xclose <= 0:
        if latest_i - xi <= MISSING_PRICE_GRACE:
            return "pending"
        _set_skip(r, "exit_no_price")
        return "skipped"
    _set_filled(r, ed, eopen, xd, xclose)
    return "filled"


def update_shadow(limit_days: int = 45, now: Optional[datetime] = None) -> Dict:
    """回填 pending 行的入场/退出/收益；数据未到的保持 pending。

    ★ 任何"读不到数据"的情况都**不写库**（返回 retryable）：旧实现在日历为空时会把
      全部 pending 判成 non_trading_day——不可逆，等于一次性毁掉在途前瞻样本。
    """
    ensure_table()
    since = ((now or datetime.now(_BJ)) - timedelta(days=limit_days)).strftime("%Y-%m-%d")
    try:
        rows = db.fetch(
            f"SELECT * FROM {TABLE} WHERE status='pending' AND date >= %s "
            f"ORDER BY date, strategy, code", (since,)) or []
    except Exception as e:
        return _retryable(f"读取 pending 失败: {str(e)[:70]}", checked=0)
    rows = [dict(r) for r in rows]
    if not rows:
        return {"ok": True, "checked": 0, "filled": 0, "skipped": 0,
                "pending": 0, "changed": 0, "calendar_gap": 0}
    codes = sorted({str(r.get("code") or "")[:6] for r in rows if r.get("code")})
    start = min(str(r.get("date") or "")[:10] for r in rows if r.get("date"))
    try:
        prices, cal = lab.load_prices(codes, start)
    except Exception as e:
        return _retryable(f"行情读取失败: {str(e)[:70]}", checked=len(rows))
    if not cal:
        return _retryable("交易日历不可用（sh000001 无日线）⇒ 本次不改任何行",
                          checked=len(rows))
    cal_idx = {d: i for i, d in enumerate(cal)}
    latest_i = len(cal) - 1
    filled = skipped = pending = gap = 0
    changed: List[Dict] = []
    for r in rows:
        d = str(r.get("date") or "")[:10]
        res = _resolve_row(r, prices, cal, cal_idx, latest_i)
        if res == "filled":
            filled += 1
            changed.append(r)
        elif res == "skipped":
            skipped += 1
            changed.append(r)
        else:
            pending += 1
            if d not in cal_idx:
                gap += 1
    if changed:
        try:
            db.upsert_many(TABLE, changed, ["date", "strategy", "code"], page_size=100)
        except Exception as e:
            return {"ok": False, "retryable": True,
                    "error": f"回填写入失败: {str(e)[:70]}",
                    "checked": len(rows), "filled": filled, "skipped": skipped,
                    "pending": pending, "changed": 0, "calendar_gap": gap}
    return {"ok": True, "checked": len(rows), "filled": filled,
            "skipped": skipped, "pending": pending, "changed": len(changed),
            "calendar_gap": gap}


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
    signal_days = len({str(r.get("date") or "")[:10] for r in rows})
    daily = _daily_from_filled(filled, prices, cal)
    es = lab.equity_stats(daily, cal, start, end)
    h1, h2 = _halves(filled)

    def _sr(r: Dict) -> str:
        return str(r.get("skip_reason") or "")

    skip_gap = sum(1 for r in rows if _sr(r).startswith("gap"))
    skip_entry = sum(1 for r in rows if _sr(r) == "entry_no_price"
                     or _sr(r) == "non_trading_day")
    skip_exit = sum(1 for r in rows if _sr(r) == "exit_no_price")
    pending = sum(1 for r in rows if str(r.get("status")) == "pending")
    return {
        "key": strat["key"], "label": strat["label"],
        **ts, "n_rows": len(rows), "n_days": n_days, "signal_days": signal_days,
        "total_return": es.get("total_return"), "max_drawdown": es.get("max_drawdown"),
        "sharpe": es.get("sharpe"),
        "halves_first": h1, "halves_second": h2,
        "skipped_gap": skip_gap,
        "skipped_entry_no_price": skip_entry, "skipped_exit_no_price": skip_exit,
        # 兼容字段（前端/CLI 旧读法）：跳过合计里不含高开过滤
        "skipped_no_price": skip_entry + skip_exit,
        "pending_rows": pending,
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


# ══════════════════════════════════════════════════════════════════════════
#  ④ 采集健康诊断（只读；**不是判据**）
# ══════════════════════════════════════════════════════════════════════════

def _settled_upto(cal: List[str],
                  now: Optional[datetime] = None) -> Tuple[str, Optional[str]]:
    """(已可评估到的交易日, 仍在当晚日批中的交易日或 None)。

    最近一个日历日就是今天（说明当日数据包已到），且当晚还没过 `_BATCH_CUTOFF_HM`
    ⇒ 视为"日批可能还在跑"，不参与"缺记录"判定（防日批没跑完就误报）。过了点仍缺 ⇒ 才算缺。
    """
    if not cal:
        return "", None
    last = cal[-1]
    t = now or datetime.now(_BJ)
    if (last == t.strftime("%Y-%m-%d")
            and t.hour * 100 + t.minute < _BATCH_CUTOFF_HM):
        return (cal[-2] if len(cal) >= 2 else ""), last
    return last, None


def _est_first_verdict(cal: List[str]) -> Dict:
    """最早可能出首个结论的日期：第 20 个信号日的笔要到第 25 个交易日收盘后才全部回填。
    日历够长 ⇒ 直接取；不够 ⇒ 从最后一天按工作日外推（未扣假期 ⇒ estimated=True）。"""
    need = MIN_SIGNAL_DAYS + lab.HOLD_DAYS_DEFAULT
    if len(cal) >= need:
        return {"date": cal[need - 1], "estimated": False}
    d = (datetime.strptime(cal[-1], "%Y-%m-%d") if cal
         else datetime.strptime(FORWARD_START, "%Y-%m-%d") - timedelta(days=1))
    n = need - len(cal)
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return {"date": d.strftime("%Y-%m-%d"), "estimated": True}


def health(now: Optional[datetime] = None) -> Dict:
    """前瞻采集健康诊断（只读）。回答"采样链路有没有断、哪些行卡住了、为什么还没结论"。

    只用**数据自带日期**判"该不该有记录"：交易日历 = sh000001 日线日期，
    有无候选 = `strategy_results.scan_date`；北京自然日只用作窗口上界，不冒充交易日。
    `now` 仅供单测注入时间；默认取北京时间当前。
    """
    ensure_table()
    now_ = now or datetime.now(_BJ)
    today = now_.strftime("%Y-%m-%d")
    warns: List[Dict] = []
    notes: List[Dict] = []
    out: Dict = {"today": today, "forward_start": FORWARD_START,
                 "status": "ok", "warnings": warns, "notices": notes}

    # ① 台账自身：一次分组查询拿全（行数 / 状态 / 策略覆盖 / 写入时间）
    agg: List[Dict] = []
    agg_err = ""
    try:
        agg = [dict(r) for r in (db.fetch(
            f"SELECT date, strategy, status, is_forward, COUNT(*) AS n, "
            f"MIN(created_at) AS c0, MAX(updated_at) AS u1 FROM {TABLE} "
            f"GROUP BY date, strategy, status, is_forward") or [])]
    except Exception as e:
        agg_err = str(e)[:70]
    fwd_rows = sample_rows = fwd_filled = fwd_pending = fwd_skipped = 0
    recorded_days = set()
    have_by_day: Dict[str, set] = defaultdict(set)
    created_by_day: Dict[str, str] = {}
    pending_by_day: Dict[str, int] = defaultdict(int)
    last_record_day = ""
    last_fill_at = ""
    for r in agg:
        d = str(r.get("date") or "")[:10]
        n = int(r.get("n") or 0)
        if d > last_record_day:
            last_record_day = d
        if int(r.get("is_forward") or 0) != 1:
            sample_rows += n
            continue
        fwd_rows += n
        recorded_days.add(d)
        have_by_day[d].add(str(r.get("strategy") or ""))
        c0 = str(r.get("c0") or "")
        if d and c0[:10] > d and (d not in created_by_day or c0[:10] > created_by_day[d]):
            created_by_day[d] = c0[:10]
        st = str(r.get("status") or "")
        if st == "filled":
            fwd_filled += n
            last_fill_at = max(last_fill_at, str(r.get("u1") or ""))
        elif st == "skipped":
            fwd_skipped += n
            last_fill_at = max(last_fill_at, str(r.get("u1") or ""))
        elif st == "pending":
            fwd_pending += n
            pending_by_day[d] += n
    if agg_err:
        warns.append({"code": "table_unreadable",
                      "text": f"影子表不可读：{agg_err}"})
    if last_record_day < FORWARD_START:
        last_record_day_fwd = ""
    else:
        last_record_day_fwd = last_record_day
    late_days = sorted(created_by_day)

    # ② 交易日历（前瞻起点起）与上游扫描日
    cal: List[str] = []
    cal_err = ""
    try:
        cal = [str(r.get("date") or "")[:10] for r in (db.fetch(
            "SELECT DISTINCT date FROM backtest_prices WHERE code=%s AND date >= %s "
            "ORDER BY date", (lab.BENCHMARK_CODE, FORWARD_START)) or []) if r.get("date")]
    except Exception as e:
        cal_err = str(e)[:70]
    scan_days: List[str] = []
    scan_err = ""
    if today >= FORWARD_START:
        try:
            scan_days = [str(r.get("scan_date") or "")[:10] for r in (db.fetch(
                "SELECT DISTINCT scan_date FROM strategy_results "
                "WHERE scan_date >= %s AND scan_date <= %s ORDER BY scan_date",
                (FORWARD_START, today)) or []) if r.get("scan_date")]
        except Exception as e:
            scan_err = str(e)[:70]
    settled, in_progress = _settled_upto(cal, now_)
    scan_set = set(scan_days)
    full = {s["key"] for s in lab.STRATEGIES}

    missing_days: List[str] = []
    partial_days: Dict[str, List[str]] = {}
    no_scan_days: List[str] = []
    streak = 0
    if settled:
        missing_days = [d for d in scan_days if d <= settled and d not in recorded_days]
        for d in sorted(recorded_days):
            if d <= settled and have_by_day.get(d) != full:
                partial_days[d] = sorted(full - have_by_day.get(d, set()))
        no_scan_days = [d for d in cal if d <= settled and d not in scan_set]
        for d in reversed([x for x in scan_days if x <= settled]):
            if d in missing_days:
                streak += 1
            else:
                break

    # ③ 久未回填：信号日距最近日历日超过 STALE_PENDING_TDAYS 个交易日（或不在日历里）
    stale_pending = 0
    stale_days: List[str] = []
    if cal:
        cal_idx = {d: i for i, d in enumerate(cal)}
        for d, n in pending_by_day.items():
            i = cal_idx.get(d)
            if i is None or len(cal) - 1 - i > STALE_PENDING_TDAYS:
                stale_pending += n
                stale_days.append(d)
        stale_days.sort()

    # ④ 最近一次日批（sync_meta：日批每个任务成功后写 key=任务名）
    last_batch: Dict[str, Dict] = {}
    try:
        for r in (db.fetch(
                "SELECT key, updated_at, note FROM sync_meta WHERE key IN (%s, %s)",
                ("candidate_lab_shadow", "candidate_lab_paper")) or []):
            last_batch[str(r.get("key"))] = {
                "at": str(r.get("updated_at") or "")[:19],
                "note": str(r.get("note") or "")}
    except Exception as e:
        last_batch["error"] = str(e)[:60]

    # ⑤ 距首个结论还有多远（估算，不是判据）
    est = _est_first_verdict(cal)
    per = defaultdict(lambda: {"signal_days": set(), "filled_days": set(), "n": 0})
    for r in agg:
        if int(r.get("is_forward") or 0) == 1 and str(r.get("strategy")) not in BASELINES:
            k = str(r.get("strategy"))
            d = str(r.get("date") or "")[:10]
            per[k]["signal_days"].add(d)
            if str(r.get("status")) == "filled":
                per[k]["filled_days"].add(d)
                per[k]["n"] += int(r.get("n") or 0)
    progress = {k: {"signal_days": len(v["signal_days"]),
                    "filled_days": len(v["filled_days"]), "n_filled": v["n"]}
                for k, v in sorted(per.items())}
    best = max((len(v["filled_days"]) for v in per.values()), default=0)

    # ⑥ 汇总判定
    out.update({
        "last_record_day": last_record_day_fwd or None,
        "last_fill_at": last_fill_at or None,
        "forward_rows": fwd_rows, "sample_rows": sample_rows,
        "forward_days": len(recorded_days),
        "forward_filled": fwd_filled, "forward_pending": fwd_pending,
        "forward_skipped": fwd_skipped,
        "trading_days_elapsed": len(cal),
        "scan_days": len(scan_days),
        "settled_upto": settled or None, "in_progress_day": in_progress,
        "missing_record_days": missing_days, "missing_streak": streak,
        "partial_strategy_days": partial_days,
        "no_scan_days": no_scan_days,
        "stale_pending": stale_pending, "stale_pending_days": stale_days,
        "late_recorded_days": late_days,
        "last_batch": last_batch,
        "progress": progress,
        "min_signal_days": MIN_SIGNAL_DAYS, "min_trades": MIN_TRADES,
        "signal_days_remaining": max(0, MIN_SIGNAL_DAYS - best),
        "est_first_verdict": est,
    })
    if today < FORWARD_START and not recorded_days:
        out["status"] = "not_started"
        notes.append({"code": "not_started",
                      "text": f"前瞻采集自 {FORWARD_START} 起由日批自动开始，当前尚未到前瞻起点"})
    if cal_err:
        warns.append({"code": "calendar_unreadable",
                      "text": f"交易日历读取失败：{cal_err}"})
    elif today >= FORWARD_START and not cal:
        warns.append({"code": "calendar_unavailable",
                      "text": f"交易日历不可用（{lab.BENCHMARK_CODE} 无 {FORWARD_START} 之后的日线）"
                              "⇒ 无法回填与诊断，请检查数据包"})
    if scan_err:
        notes.append({"code": "scan_source_unreadable",
                      "text": f"strategy_results 读取失败：{scan_err} ⇒ 无法区分「当日无候选」与「未记录」"})
    if missing_days:
        warns.append({"code": "missing_record_days",
                      "text": f"有候选扫描但无影子记录 {len(missing_days)} 个交易日："
                              f"{', '.join(missing_days[-8:])} ⇒ 下次日批自动补录；"
                              "若持续出现请检查日批 candidate_lab_shadow 任务"})
    if streak >= HEALTH_MISSING_STREAK:
        warns.append({"code": "missing_streak",
                      "text": f"连续 {streak} 个交易日无前瞻记录 ⇒ 前瞻采样已断档，"
                              "请立即检查日批 candidate_lab_shadow / strategy_scan"})
    if partial_days:
        shown = "; ".join(f"{d} 缺 {', '.join(v)}" for d, v in sorted(partial_days.items())[-4:])
        warns.append({"code": "partial_strategy_days",
                      "text": f"部分策略缺记录：{shown}（通常因 stock_facts_wide 当日未就绪，"
                              "补录后自愈；持续出现请检查 stock_facts_wide 任务）"})
    if stale_pending:
        warns.append({"code": "stale_pending",
                      "text": f"{stale_pending} 行超过 {STALE_PENDING_TDAYS} 个交易日仍未回填"
                              f"（{', '.join(stale_days[-6:])}）⇒ 行情缺口，请人工核对"})
    if no_scan_days:
        notes.append({"code": "no_scan_days",
                      "text": f"strategy_results 无扫描记录的交易日 {len(no_scan_days)} 个："
                              f"{', '.join(no_scan_days[-8:])}（当日无候选或战法扫描未跑；"
                              "影子台账无从记录，这些日子不计入样本）"})
    if late_days:
        notes.append({"code": "late_recorded",
                      "text": f"补录日（写入晚于信号日）{len(late_days)} 个：{', '.join(late_days[-8:])}"
                              "（选股仍只用信号日当日数据，无前视；列出供人工复核）"})
    if in_progress:
        notes.append({"code": "batch_in_progress",
                      "text": f"{in_progress} 的日批可能尚未结束，该日暂不计入缺记录判定"})
    if warns:
        out["status"] = "warn"
    return out


# ══════════════════════════════════════════════════════════════════════════
#  ⑤ 报告
# ══════════════════════════════════════════════════════════════════════════

def report(now: Optional[datetime] = None) -> Dict:
    """读取前瞻样本（is_forward=1 且 date≥FORWARD_START）→ 统计各策略 → 按冻结判据出结论。"""
    ensure_table()
    base = {"ok": True, "forward_start": FORWARD_START, "criteria": CRITERIA,
            "disclaimer": DISCLAIMER}
    try:
        rows = db.fetch(
            f"SELECT * FROM {TABLE} WHERE is_forward=1 AND date >= %s "
            f"ORDER BY date, strategy, code", (FORWARD_START,)) or []
    except Exception as e:
        return {**base, "ok": False, "error": f"读取影子表失败: {str(e)[:70]}",
                "n_rows": 0, "strategies": [], "go": [], "health": health(now)}
    rows = [dict(r) for r in rows]
    hl = health(now)
    if not rows:
        return {**base, "n_rows": 0, "sample_days": 0, "strategies": [], "go": [],
                "period": None, "health": hl,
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
                "n_rows": len(rows), "strategies": [], "go": [], "health": hl}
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
        "go": [m["key"] for m in out if m["verdict"] == "GO"],
        "health": hl,
    }
