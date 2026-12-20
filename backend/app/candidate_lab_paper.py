# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】P2 候选策略纸面组合（2026-12-20）—— 只有 P1 判据 GO 的策略才建仓
================================================================================
P2 把 P1 影子台账里"如果买会怎样"升级成**有现金、有持仓、有风控约束的纸面账户**，
但仍然**只观察、不进决策链**。

一、准入门槛（红线）
  · 只交易 `candidate_lab_shadow.report()` 当前裁决为 **GO** 的策略；
    样本不足（INSUFFICIENT）/DOWNGRADE/KILL 一律不开新仓。
  · 信号来源只读 `candidate_lab_shadow` 的**前瞻行**（date=当日, is_forward=1）：
    选股在信号日当天已冻结，纸面组合不再重选、不回溯。
  · 每个策略一个独立虚拟账户（本金 100 万，互不抢资金），方便横向对比。
  · 持仓/待确认/已平仓都存在自己的 `candidate_lab_paper_*` 表，不碰生产 `paper_*` 表。

二、撮合口径（与 P0/P1 完全同源）
  · 信号日 D 盘后写入 pending；D+entry_offset（默认 T+1）开盘价入场；
    `gap_filter`（如高开>3%）触发则放弃；持有 `hold_days`（默认 5）个交易日，
    第 5 日收盘价退出（entry_idx + hold_days - 1）；成本 = `candidate_lab._TOTAL_COST`。
  · 股数：`min(账户净值 / MAX_POSITIONS, 可用现金)` 按 100 股向下取整。
  · 已知口径差异（如实披露）：入场日停牌/无价 ⇒ 不成交（`entry_no_price`）；
    **退出日停牌/无价 ⇒ 继续持有，之后第一个有价日收盘平仓**（`exit_reason=hold_expired`，
    报告计入 `n_late_exit`）。P1 影子对同一情形是整笔 skipped 不计统计。

三、风控（镜像 `strategies/paper_trading.py` 的 G1~G4）
  · G1 行业集中度：同 `main_industry` 同时持仓 ≤ 2 只（行业映射缺失不限制）。
  · G2 回撤熔断：净值自峰值回撤 ≥ 5% → 冻结开新仓（人工 `unfreeze` 解锁，
    解锁时把峰值重置为当前净值，避免立刻再次触发）。已有持仓照常到期退出。
  · G3 连亏冷却：最近 3 笔已平仓全部亏损 → **下一个交易日**停开新仓（冷却 1 个交易日）。
  · G4 日亏限额：某交易日平仓亏损合计 ≥ 本金 2% → 下一交易日停开新仓
    （日线撮合无法在开盘前知道当日收盘亏损，故作用于次日）。
  · 其他：单策略最多同时持仓 5 笔；同策略同代码已持仓不重复开仓；
    资金不足 100 股放弃。

四、每日流程（日批任务 `candidate_lab_paper`，排在 `candidate_lab_shadow` 之后）
  ① 读 P1 GO 名单；② 处理昨日 pending 的今日开盘入场；
  ③ 处理持仓的到期收盘退出；④ 刷新净值/回撤/G3；⑤ 用当日影子选股生成新 pending。

五、运行纪律（2026-12-20 加固；不改撮合口径与风控阈值）
  · **P1 裁决不可用 ⇒ 本次不推进**（fail-closed）：旧实现把"读不到裁决"当成"全部非 GO"，
    会把 GO 策略的在途 pending 永久标成 verdict_not_go。
  · **错过的交易日自动补跑**：某晚日批没跑 ⇒ 下次推进先把 (上次推进日, 今天) 之间错过的
    交易日按顺序重放——**只处理"已挂单的入场 + 到期退出"**（各用当天开盘/收盘，无前视）；
    **补跑日不补生成新挂单**（那等于用收盘后才知道的裁决去开盘入场），该日信号不进纸面，
    记事件 `replay_no_new_pending` 供核对。超过 `REPLAY_MAX_DAYS` 的更早漏跑：入场
    `entry_missed`、退出在首个补跑日收盘。补跑日的 GO 状态沿用**当前**裁决（保守：可能少开仓）。
  · **G3 冷却按交易日历生效**：`cooldown_until` 存的是**触发连亏的平仓日**，冷却作用于它的
    **下一个交易日**。（旧实现用 sh000001 未来 bar 推"下一交易日"，推不到就回退自然日 +1
    ⇒ 周五触发的冷却在周一失效。）
  · 报告补 `skip_reasons`（跳过原因分解）/ `n_late_exit`（迟到平仓）/ `n_overdue`（到期未平）。
================================================================================
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app import candidate_lab as lab
from app import candidate_lab_shadow as shadow
from app.database import db

TABLE_ACC = "candidate_lab_paper_account"
TABLE_POS = "candidate_lab_paper_positions"
TABLE_EVT = "candidate_lab_paper_events"
TABLE_STATE = "candidate_lab_paper_state"
_READY = False

INITIAL_CAPITAL = 1_000_000.0
MAX_POSITIONS = 5
MAX_SAME_INDUSTRY = 2
DRAWDOWN_FREEZE_PCT = 5.0
CONSEC_LOSS_COOLDOWN = 3
DAILY_LOSS_LIMIT_PCT = 2.0
COST = lab._TOTAL_COST
REPLAY_MAX_DAYS = 10            # 错过的交易日最多往回补跑 N 个
STATE_LAST_STEP = "last_step_day"


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def _bj_date() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _latest_completed_day() -> str:
    try:
        from app.flash.rules import latest_completed_trading_day
        return str(latest_completed_trading_day())[:10]
    except Exception as e:
        print(f"[lab_paper] latest_completed_trading_day failed: {str(e)[:60]}")
        return _bj_date()


def ensure_tables() -> None:
    global _READY
    if _READY:
        return
    id_pg = "SERIAL PRIMARY KEY"
    id_sq = "INTEGER PRIMARY KEY AUTOINCREMENT"
    id_def = id_pg if getattr(db, "is_postgres", False) else id_sq
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE_ACC} (
            strategy TEXT PRIMARY KEY,
            initial_capital REAL,
            cash REAL,
            realized_pnl REAL DEFAULT 0,
            peak_equity REAL,
            last_equity REAL,
            risk_frozen INTEGER DEFAULT 0,
            cooldown_until TEXT,
            updated_at TEXT
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE_POS} (
            id {id_def},
            strategy TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT,
            signal_date TEXT NOT NULL,
            entry_offset INTEGER DEFAULT 1,
            gap_filter REAL,
            hold_days INTEGER DEFAULT 5,
            entry_date TEXT,
            entry_price REAL,
            shares INTEGER,
            cost_value REAL,
            status TEXT DEFAULT 'pending',
            skip_reason TEXT,
            exit_date TEXT,
            exit_price REAL,
            exit_reason TEXT,
            pnl REAL,
            pnl_pct REAL,
            created_at TEXT,
            updated_at TEXT,
            UNIQUE(strategy, code, signal_date)
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE_EVT} (
            id {id_def},
            time TEXT NOT NULL,
            strategy TEXT,
            event_type TEXT NOT NULL,
            code TEXT,
            message TEXT
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE_STATE} (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT
        )
    """)
    _READY = True


def _get_state(key: str) -> str:
    try:
        r = db.fetch_one(f"SELECT value FROM {TABLE_STATE} WHERE key=%s", (key,))
        return str((r or {}).get("value") or "")[:10]
    except Exception as e:
        print(f"[lab_paper] read state failed: {str(e)[:60]}")
        return ""


def _set_state(key: str, value: str) -> None:
    try:
        db.upsert(TABLE_STATE, {"key": key, "value": str(value)[:10],
                                "updated_at": _now()}, conflict_columns=["key"])
    except Exception as e:
        print(f"[lab_paper] write state failed: {str(e)[:60]}")


def _log_event(strategy: str, event_type: str, message: str, code: str = "") -> None:
    try:
        db.execute(
            f"INSERT INTO {TABLE_EVT} (time, strategy, event_type, code, message) "
            f"VALUES (%s, %s, %s, %s, %s)",
            (_now(), strategy, event_type, code, str(message)[:300]))
    except Exception as e:
        print(f"[lab_paper] log event failed: {str(e)[:60]}")


def _ensure_account(strategy: str) -> Dict:
    row = db.fetch_one(f"SELECT * FROM {TABLE_ACC} WHERE strategy=%s", (strategy,))
    if row:
        return dict(row)
    now = _now()
    db.execute(
        f"INSERT INTO {TABLE_ACC} (strategy, initial_capital, cash, realized_pnl, "
        f"peak_equity, last_equity, risk_frozen, cooldown_until, updated_at) "
        f"VALUES (%s, %s, %s, 0, %s, %s, 0, NULL, %s)",
        (strategy, INITIAL_CAPITAL, INITIAL_CAPITAL,
         INITIAL_CAPITAL, INITIAL_CAPITAL, now))
    return dict(db.fetch_one(f"SELECT * FROM {TABLE_ACC} WHERE strategy=%s", (strategy,)) or {})


def _set_account(strategy: str, fields: Dict) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=%s" for k in fields)
    params = tuple(fields.values()) + (strategy,)
    db.execute(f"UPDATE {TABLE_ACC} SET {cols} WHERE strategy=%s", params)


# ══════════════════════════════════════════════════════════════════════════
#  纯函数（可单测）
# ══════════════════════════════════════════════════════════════════════════

def slot_shares(equity: float, price: float, cash: float,
                max_positions: int = MAX_POSITIONS) -> Tuple[int, float]:
    """等权槽位股数：min(净值/槽位数, 可用现金) → 按 100 股向下取整。"""
    if price <= 0 or equity <= 0 or cash <= 0 or max_positions <= 0:
        return 0, 0.0
    slot = min(equity / max_positions, cash)
    shares = int(slot / price / 100) * 100
    if shares < 100:
        return 0, 0.0
    return shares, round(shares * price, 2)


def entry_reject_reason(risk: Dict, holding_count: int, same_industry: int,
                        industry: str, shares: int, cash: float,
                        cost_value: float, already_open: bool = False) -> str:
    """入场前检查，返回拒绝原因代码；空串表示可入场。"""
    if already_open:
        return "already_open"
    if risk.get("frozen"):
        return "risk_freeze"
    if risk.get("cooldown"):
        return "cooldown"
    if risk.get("daily_stop"):
        return "daily_stop"
    if holding_count >= MAX_POSITIONS:
        return "max_positions"
    if industry and same_industry >= MAX_SAME_INDUSTRY:
        return "industry_limit"
    if shares < 100 or cost_value <= 0 or cost_value > cash + 0.01:
        return "no_capital"
    return ""


def conclude_consec_loss(pnls: List[float]) -> bool:
    """最近 `CONSEC_LOSS_COOLDOWN` 笔是否全部亏损（pnls 按时间倒序/正序均可）。"""
    if len(pnls) < CONSEC_LOSS_COOLDOWN:
        return False
    return all(float(x) < 0 for x in pnls[-CONSEC_LOSS_COOLDOWN:])


def cooldown_active(cooldown_day: Optional[str], prev_day: Optional[str]) -> bool:
    """G3 是否生效：冷却只作用于**触发日的下一个交易日**（`prev_day` = 被检查日的上一交易日）。

    纯函数、与周末/假期无关 —— 旧实现比较 `check_day <= 自然日+1`，周五触发周一就失效。
    """
    c = str(cooldown_day or "")[:10]
    p = str(prev_day or "")[:10]
    return bool(c and p and c == p)


def replay_days(last_step_day: Optional[str], today: str,
                calendar: List[str], max_days: int = REPLAY_MAX_DAYS) -> List[str]:
    """需要补跑的交易日：(上次推进日, 今天) 内的交易日，去掉今天，只保留最近 `max_days` 个。"""
    last = str(last_step_day or "")[:10]
    if not last or last >= str(today)[:10] or not calendar:
        return []
    missed = [d for d in calendar if last < d < str(today)[:10]]
    return missed[-int(max_days):]


def count_late_exits(closed: List[Dict], cal: List[str]) -> int:
    """迟到平仓笔数：实际退出日 晚于 入场日 + hold_days - 1（按交易日历）。纯函数。"""
    idx = {d: i for i, d in enumerate(cal)}
    n = 0
    for c in closed:
        ei = idx.get(str(c.get("entry_date") or "")[:10])
        xi = idx.get(str(c.get("exit_date") or "")[:10])
        if ei is None or xi is None:
            continue
        hold = max(1, int(c.get("hold_days") or lab.HOLD_DAYS_DEFAULT))
        if xi > ei + hold - 1:
            n += 1
    return n


def count_overdue_holdings(holds: List[Dict], cal: List[str]) -> int:
    """到期未平笔数：计划退出日 早于 日历最后一天却仍是 holding（停牌/缺价 ⇒ 继续持有）。纯函数。"""
    if not cal:
        return 0
    idx = {d: i for i, d in enumerate(cal)}
    last_i = len(cal) - 1
    n = 0
    for h in holds:
        ei = idx.get(str(h.get("entry_date") or "")[:10])
        if ei is None:
            continue
        hold = max(1, int(h.get("hold_days") or lab.HOLD_DAYS_DEFAULT))
        if ei + hold - 1 < last_i:
            n += 1
    return n


# ══════════════════════════════════════════════════════════════════════════
#  数据访问
# ══════════════════════════════════════════════════════════════════════════

def _calendar(start: str, end: str) -> List[str]:
    rows = db.fetch(
        "SELECT DISTINCT date FROM backtest_prices WHERE code='sh000001' "
        "AND date >= %s AND date <= %s ORDER BY date", (start, end)) or []
    return [str(r["date"])[:10] for r in rows]


def _load_prices(codes: List[str], start: str, end: str) -> Dict[str, Dict[str, Dict]]:
    codes = sorted({str(c)[:8] for c in codes if c})
    if not codes or not start or not end:
        return {}
    ph = ",".join(["%s"] * len(codes))
    rows = db.fetch(
        f"SELECT code, date, open, high, low, close FROM backtest_prices "
        f"WHERE code IN ({ph}) AND date >= %s AND date <= %s",
        tuple(codes) + (start, end)) or []
    out: Dict[str, Dict[str, Dict]] = {}
    for r in rows:
        c = str(r.get("code") or "")[:8]
        d = str(r.get("date") or "")[:10]
        out.setdefault(c, {})[d] = {
            "open": _num(r.get("open")), "high": _num(r.get("high")),
            "low": _num(r.get("low")), "close": _num(r.get("close")),
        }
    return out


def _industry_map(codes: List[str]) -> Dict[str, str]:
    try:
        from app.sector_industry import get_stock_industry
    except Exception as e:
        print(f"[lab_paper] industry import failed: {str(e)[:50]}")
        return {}
    out: Dict[str, str] = {}
    for c in sorted({str(x)[:8] for x in codes if x}):
        try:
            out[c] = (get_stock_industry(c) or {}).get("main_industry") or ""
        except Exception as e:
            print(f"[lab_paper] industry lookup {c} failed: {str(e)[:50]}")
            out[c] = ""
    return out


def _close_on_or_before(pq: Dict, day: str) -> Optional[float]:
    if not pq:
        return None
    if day in pq and pq[day].get("close"):
        return _num(pq[day]["close"])
    best = None
    for d in sorted(pq):
        if d <= day and pq[d].get("close") is not None:
            best = _num(pq[d]["close"])
    return best


# ══════════════════════════════════════════════════════════════════════════
#  风控状态刷新（G2 回撤 / G3 冷却 / G4 日亏）
# ══════════════════════════════════════════════════════════════════════════

def _refresh_risk(strategy: str, ref_day: str, check_day: str,
                  closed_day: Optional[str], prices: Dict,
                  prev_day: Optional[str] = None) -> Dict:
    acc = _ensure_account(strategy)
    holdings = db.fetch(
        f"SELECT code, shares, entry_price FROM {TABLE_POS} "
        f"WHERE strategy=%s AND status='holding'", (strategy,)) or []
    mv = 0.0
    for h in holdings:
        code = str(h.get("code") or "")[:8]
        px = _close_on_or_before(prices.get(code) or {}, ref_day)
        if not px:
            px = _num(h.get("entry_price")) or 0.0
        mv += float(h.get("shares") or 0) * float(px or 0)
    cash = float(acc.get("cash") or 0)
    initial = float(acc.get("initial_capital") or INITIAL_CAPITAL)
    equity = cash + mv
    # ★ 峰值锚点 = max(已存峰值, 当前净值)。已存峰值在建账户时就等于本金，所以首次熔断口径
    #   与"自本金回撤"一致；人工 unfreeze 会把已存峰值重置为当前净值——旧实现这里还跟
    #   `initial` 取 max，净值低于本金时解锁形同虚设（下一次刷新立刻再熔断）。
    peak = max(float(acc.get("peak_equity") or 0), equity, 0.0)
    drawdown = (peak - equity) / peak * 100 if peak > 0 else 0.0
    frozen = bool(acc.get("risk_frozen"))
    upd: Dict = {}
    if not frozen and drawdown >= DRAWDOWN_FREEZE_PCT:
        frozen = True
        upd["risk_frozen"] = 1
        _log_event(strategy, "risk_freeze",
                   f"净值 {equity:,.0f} 自峰值 {peak:,.0f} 回撤 {drawdown:.1f}% "
                   f"≥ {DRAWDOWN_FREEZE_PCT}%，冻结开新仓")
    if abs(peak - float(acc.get("peak_equity") or 0)) > 0.005:
        upd["peak_equity"] = round(peak, 2)
    if abs(equity - float(acc.get("last_equity") or 0)) > 0.005:
        upd["last_equity"] = round(equity, 2)
    # G3：cooldown_until = 触发连亏的平仓日；只在其下一个交易日生效
    cu = acc.get("cooldown_until")
    cu_day = str(cu)[:10] if cu else ""
    cooldown = cooldown_active(cu_day, prev_day)
    if cu_day and prev_day and cu_day < str(prev_day)[:10]:
        upd["cooldown_until"] = None          # 冷却日已过，清掉
    daily_loss = 0.0
    if closed_day:
        rows = db.fetch(
            f"SELECT pnl FROM {TABLE_POS} WHERE strategy=%s AND status='closed' "
            f"AND exit_date=%s AND pnl < 0", (strategy, closed_day)) or []
        daily_loss = sum(abs(float(r.get("pnl") or 0)) for r in rows)
    daily_stop = daily_loss >= initial * DAILY_LOSS_LIMIT_PCT / 100
    if upd:
        upd["updated_at"] = _now()
        _set_account(strategy, upd)
    return {
        "strategy": strategy, "equity": round(equity, 2),
        "peak_equity": round(peak, 2), "drawdown": round(drawdown, 2),
        "frozen": frozen, "cooldown": cooldown,
        "cooldown_day": (cu_day or None),
        "daily_loss": round(daily_loss, 2), "daily_stop": daily_stop,
    }


# ══════════════════════════════════════════════════════════════════════════
#  每日推进
# ══════════════════════════════════════════════════════════════════════════

def _mark_skipped(pos_id, reason: str) -> None:
    db.execute(
        f"UPDATE {TABLE_POS} SET status='skipped', skip_reason=%s, updated_at=%s "
        f"WHERE id=%s", (str(reason)[:80], _now(), pos_id))


def _process_strategy(strategy: str, day: str, is_go: bool,
                      verdict: str, allow_new_pending: bool = True) -> Dict:
    pending = [dict(r) for r in (db.fetch(
        f"SELECT * FROM {TABLE_POS} WHERE strategy=%s AND status='pending' "
        f"ORDER BY id", (strategy,)) or [])]
    holding = [dict(r) for r in (db.fetch(
        f"SELECT * FROM {TABLE_POS} WHERE strategy=%s AND status='holding' "
        f"ORDER BY id", (strategy,)) or [])]
    if not pending and not holding and not (is_go and allow_new_pending):
        return {"verdict": verdict, "skipped": 0, "filled": 0, "closed": 0,
                "new_pending": 0, "open_positions": 0}

    _ensure_account(strategy)
    starts = [str(x.get("signal_date") or "")[:10] for x in pending]
    starts += [str(x.get("entry_date") or "")[:10] for x in holding]
    start = min([s for s in starts if s] or [day])
    cal = _calendar(start, day)
    if not cal:
        cal = [day]
    cal_idx = {d: i for i, d in enumerate(cal)}
    codes = sorted({str(x.get("code") or "")[:8] for x in pending + holding
                    if x.get("code")})
    prices = _load_prices(codes, start, day)
    ind_map = _industry_map(codes)
    today_i = cal_idx.get(day, len(cal) - 1)
    prev_day = cal[today_i - 1] if today_i > 0 else day

    # 入场前风控状态：用上一交易日收盘净值 / 上一交易日平仓亏损 / 上一交易日是否触发冷却
    risk_pre = _refresh_risk(strategy, prev_day, day, prev_day, prices,
                             prev_day=prev_day)

    filled = skipped = 0
    for p in pending:
        if not is_go:
            _mark_skipped(p.get("id"), "verdict_not_go")
            skipped += 1
            continue
        sig = str(p.get("signal_date") or "")[:10]
        si = cal_idx.get(sig)
        if si is None:
            _mark_skipped(p.get("id"), "non_trading_signal")
            skipped += 1
            continue
        off = max(1, int(p.get("entry_offset") or 1))
        ei = si + off
        if ei >= len(cal) or cal[ei] > day:
            continue                        # 入场日还没到，保留 pending
        if cal[ei] < day:
            _mark_skipped(p.get("id"), "entry_missed")
            skipped += 1
            continue
        code = str(p.get("code") or "")[:8]
        pq = prices.get(code) or {}
        open_p = _num((pq.get(day) or {}).get("open"))
        if not open_p or open_p <= 0:
            _mark_skipped(p.get("id"), "entry_no_price")
            skipped += 1
            continue
        gf = _num(p.get("gap_filter"))
        if gf and ei > 0:
            prev_close = _num((pq.get(cal[ei - 1]) or {}).get("close"))
            if prev_close and prev_close > 0 and (open_p / prev_close - 1) > gf:
                _mark_skipped(p.get("id"), "gap_gt_%g_pct" % (gf * 100))
                skipped += 1
                continue
        acc = _ensure_account(strategy)
        dup = db.fetch_one(
            f"SELECT id FROM {TABLE_POS} WHERE strategy=%s AND code=%s "
            f"AND status='holding'", (strategy, code))
        hold_codes = [str(x.get("code") or "")[:8] for x in (db.fetch(
            f"SELECT code FROM {TABLE_POS} WHERE strategy=%s AND status='holding'",
            (strategy,)) or [])]
        my_ind = ind_map.get(code, "")
        same_ind = sum(1 for hc in hold_codes if my_ind and ind_map.get(hc, "") == my_ind)
        cash = float(acc.get("cash") or 0)
        shares, cost_value = slot_shares(
            float(risk_pre.get("equity") or 0), open_p, cash)
        reason = entry_reject_reason(
            risk_pre, len(hold_codes), same_ind, my_ind,
            shares, cash, cost_value, already_open=bool(dup))
        if reason:
            _mark_skipped(p.get("id"), reason)
            skipped += 1
            continue
        db.execute(
            f"UPDATE {TABLE_POS} SET status='holding', entry_date=%s, "
            f"entry_price=%s, shares=%s, cost_value=%s, skip_reason=NULL, "
            f"updated_at=%s WHERE id=%s",
            (day, round(open_p, 4), shares, round(cost_value, 2), _now(), p.get("id")))
        _set_account(strategy, {"cash": round(cash - cost_value, 2), "updated_at": _now()})
        filled += 1

    # 到期退出（持有 hold_days 个交易日，第 hold_days 日收盘卖）
    closed = 0
    holdings = db.fetch(
        f"SELECT * FROM {TABLE_POS} WHERE strategy=%s AND status='holding' "
        f"ORDER BY id", (strategy,)) or []
    for h in holdings:
        ed = str(h.get("entry_date") or "")[:10]
        eidx = cal_idx.get(ed)
        if eidx is None:
            continue
        hold = max(1, int(h.get("hold_days") or lab.HOLD_DAYS_DEFAULT))
        xi = eidx + hold - 1
        if today_i < xi:
            continue
        code = str(h.get("code") or "")[:8]
        pq = prices.get(code) or {}
        close_p = _num((pq.get(day) or {}).get("close"))
        if not close_p or close_p <= 0:
            continue                        # 停牌/缺价：继续持有，后续补平
        entry_price = float(h.get("entry_price") or 0)
        shares = int(h.get("shares") or 0)
        cost_value = float(h.get("cost_value") or 0) or shares * entry_price
        if shares <= 0 or entry_price <= 0:
            continue
        proceeds = shares * close_p * (1 - COST)
        pnl = proceeds - cost_value
        pnl_pct = ((close_p / entry_price) * (1 - COST) - 1) * 100
        db.execute(
            f"UPDATE {TABLE_POS} SET status='closed', exit_date=%s, exit_price=%s, "
            f"exit_reason='hold_expired', pnl=%s, pnl_pct=%s, updated_at=%s WHERE id=%s",
            (day, round(close_p, 4), round(pnl, 2), round(pnl_pct, 2), _now(), h.get("id")))
        acc = _ensure_account(strategy)
        _set_account(strategy, {
            "cash": round(float(acc.get("cash") or 0) + proceeds, 2),
            "realized_pnl": round(float(acc.get("realized_pnl") or 0) + pnl, 2),
            "updated_at": _now(),
        })
        closed += 1

    risk_post = _refresh_risk(strategy, day, day, day, prices)

    # G3 连亏冷却（最近 3 笔已平仓全亏 → 下一个交易日停开）
    if closed:
        last = db.fetch(
            f"SELECT code, pnl FROM {TABLE_POS} WHERE strategy=%s AND status='closed' "
            f"ORDER BY exit_date DESC, id DESC LIMIT %s",
            (strategy, CONSEC_LOSS_COOLDOWN)) or []
        if conclude_consec_loss([float(x.get("pnl") or 0) for x in last]):
            old_cu = str(_ensure_account(strategy).get("cooldown_until") or "")[:10]
            if not old_cu or old_cu < day:
                _set_account(strategy, {"cooldown_until": day, "updated_at": _now()})
                _log_event(strategy, "cooldown",
                           f"连续 {CONSEC_LOSS_COOLDOWN} 笔亏损 → 下一交易日停开新仓"
                           f"（触发日 {day}）",
                           code=str(last[0].get("code") or ""))

    # 用当日影子台账冻结的选股，生成新的 pending（下一交易日开盘确认）
    # 补跑日不生成：那等于用"收盘后才知道的裁决"去开盘入场（前视）
    new_pending = 0
    if is_go and allow_new_pending:
        srows = db.fetch(
            f"SELECT * FROM {shadow.TABLE} WHERE date=%s AND strategy=%s "
            f"AND is_forward=1 ORDER BY code", (day, strategy)) or []
        for s in srows:
            code = str(s.get("code") or "")[:8]
            if not code:
                continue
            exists = db.fetch_one(
                f"SELECT id FROM {TABLE_POS} WHERE strategy=%s AND code=%s "
                f"AND signal_date=%s", (strategy, code, day))
            if exists:
                continue
            try:
                db.execute(
                    f"INSERT INTO {TABLE_POS} (strategy, code, name, signal_date, "
                    f"entry_offset, gap_filter, hold_days, status, skip_reason, "
                    f"created_at, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,"
                    f"'pending',NULL,%s,%s)",
                    (strategy, code, str(s.get("name") or ""),
                     day, int(s.get("entry_offset") or 1),
                     _num(s.get("gap_filter")),
                     int(s.get("hold_days") or lab.HOLD_DAYS_DEFAULT),
                     _now(), _now()))
                new_pending += 1
            except Exception as e:
                print(f"[lab_paper] insert pending {strategy}/{code} failed: {str(e)[:60]}")

    holds = db.fetch_one(
        f"SELECT COUNT(*) AS c FROM {TABLE_POS} WHERE strategy=%s AND status='holding'",
        (strategy,)) or {}
    acc = _ensure_account(strategy)
    return {
        "verdict": verdict, "filled": filled, "closed": closed,
        "skipped": skipped, "new_pending": new_pending,
        "open_positions": int(holds.get("c") or 0),
        "cash": round(float(acc.get("cash") or 0), 2),
        "equity": risk_post.get("equity"),
        "drawdown": risk_post.get("drawdown"),
        "frozen": risk_post.get("frozen"),
        "cooldown": risk_pre.get("cooldown"),
        "cooldown_day": acc.get("cooldown_until"),
    }


def read_verdicts() -> Tuple[Dict[str, str], List[str], str]:
    """读 P1 裁决 ⇒ (verdicts, go 列表, 错误串)。错误串非空表示**裁决不可用**（≠ 全部非 GO）。"""
    try:
        rep = shadow.report()
    except Exception as e:
        return {}, [], f"P1 裁决读取失败: {str(e)[:70]}"
    if not rep.get("ok"):
        return {}, [], f"P1 裁决不可用（{str(rep.get('error') or '未知错误')[:70]}）"
    verdicts = {str(x.get("key")): str(x.get("verdict"))
                for x in (rep.get("strategies") or [])}
    return verdicts, sorted(k for k, v in verdicts.items() if v == "GO"), ""


def step(day: str = None, strategies: List[str] = None) -> Dict:
    """推进纸面组合一日。

    `strategies` 仅用于单测/人工沙盒（显式指定 GO 名单）；日批不传 ⇒ 必须来自 P1 裁决。
    ★ P1 裁决不可用 ⇒ 返回 `retryable=True` 且**不推进**（绝不把 GO 当非 GO 处理）。
    """
    ensure_tables()
    d = str(day or _latest_completed_day())[:10]
    if strategies is None:
        verdicts, go_set, err = read_verdicts()
        if err:
            return {"ok": False, "retryable": True, "day": d,
                    "error": f"{err} ⇒ 本次不推进（不把 GO 误判为非 GO）"}
    else:
        go_set = {str(k) for k in strategies}
        verdicts = {k: "GO" for k in go_set}
    acc_rows = db.fetch(f"SELECT strategy FROM {TABLE_ACC}") or []
    pos_rows = db.fetch(
        f"SELECT DISTINCT strategy FROM {TABLE_POS} "
        f"WHERE status IN ('pending','holding')") or []
    involved = set(go_set) | {str(r.get("strategy")) for r in acc_rows} \
        | {str(r.get("strategy")) for r in pos_rows}
    if not involved:
        return {"ok": True, "day": d, "go": sorted(go_set), "strategies": {},
                "note": "无 GO 策略（P1 前瞻样本未达标），纸面组合未启动"}
    if not _calendar(d, d):
        return {"ok": True, "day": d, "go": sorted(go_set), "strategies": {},
                "note": f"{d} 非交易日或行情未就绪，跳过"}

    def _verdict(k: str) -> str:
        return "GO" if k in go_set else (verdicts.get(k) or "NOT_GO")

    order = sorted(involved)

    # ① 补跑错过的交易日：只处理已挂单的入场 + 到期退出，不生成新挂单（见模块头 五）
    last = _get_state(STATE_LAST_STEP)
    replayed = replay_days(last, d, _calendar(last or d, d), REPLAY_MAX_DAYS)
    for x in replayed:
        for strat in order:
            is_go = strat in go_set
            try:
                _process_strategy(strat, x, is_go, _verdict(strat),
                                  allow_new_pending=False)
                if is_go:
                    n_sig = db.fetch_one(
                        f"SELECT COUNT(*) AS c FROM {shadow.TABLE} "
                        f"WHERE date=%s AND strategy=%s AND is_forward=1",
                        (x, strat)) or {}
                    if int(n_sig.get("c") or 0):
                        _log_event(strat, "replay_no_new_pending",
                                   f"{x} 为补跑日：{n_sig.get('c')} 条当日信号不进纸面"
                                   "（补跑不生成新挂单，避免用收盘后裁决去开盘入场）")
            except Exception as e:
                _log_event(strat, "replay_error", f"{x} 补跑失败: {str(e)[:80]}")

    # ② 正式推进今天
    out: Dict[str, Dict] = {}
    for strat in order:
        is_go = strat in go_set
        try:
            out[strat] = _process_strategy(strat, d, is_go, _verdict(strat))
        except Exception as e:
            out[strat] = {"verdict": _verdict(strat), "error": str(e)[:120]}
    if not last or last < d:
        _set_state(STATE_LAST_STEP, d)
    res = {"ok": True, "day": d, "go": sorted(go_set), "strategies": out}
    if replayed:
        res["replayed_days"] = replayed
    return res


# ══════════════════════════════════════════════════════════════════════════
#  报告 / 人工解锁
# ══════════════════════════════════════════════════════════════════════════

def unfreeze(strategy: str) -> Dict:
    """人工解除回撤熔断：峰值重置为当前净值，避免立刻再次触发。"""
    ensure_tables()
    acc = _ensure_account(strategy)
    eq = float(acc.get("last_equity") or acc.get("cash") or INITIAL_CAPITAL)
    _set_account(strategy, {"risk_frozen": 0, "peak_equity": round(eq, 2),
                            "updated_at": _now()})
    _log_event(strategy, "unfreeze",
               f"人工解除回撤熔断，净值峰值重置为 {eq:,.0f}")
    return {"ok": True, "strategy": strategy, "message": "已解除熔断"}


def report(as_of: str = None) -> Dict:
    """P2 报告。`as_of`（YYYY-MM-DD）是"截至哪一天"看冷却/迟到平仓/到期未平，默认今天。"""
    ensure_tables()
    verdicts, go_list, p1_error = read_verdicts()
    p1_ok = not p1_error
    as_of = str(as_of or _bj_date())[:10]
    accs = db.fetch(f"SELECT * FROM {TABLE_ACC} ORDER BY strategy") or []
    closed_by = defaultdict(list)
    for c in (db.fetch(
            f"SELECT strategy, code, name, signal_date, entry_date, exit_date, "
            f"hold_days, pnl, pnl_pct FROM {TABLE_POS} "
            f"WHERE status='closed' ORDER BY id") or []):
        closed_by[str(c.get("strategy"))].append(dict(c))
    hold_by = defaultdict(list)
    for h in (db.fetch(
            f"SELECT strategy, code, name, signal_date, entry_date, entry_price, "
            f"shares, cost_value, hold_days FROM {TABLE_POS} "
            f"WHERE status='holding' ORDER BY strategy, entry_date") or []):
        hold_by[str(h.get("strategy"))].append(dict(h))
    skip_by = defaultdict(lambda: defaultdict(int))
    for s in (db.fetch(
            f"SELECT strategy, skip_reason, COUNT(*) AS c FROM {TABLE_POS} "
            f"WHERE status='skipped' GROUP BY strategy, skip_reason") or []):
        skip_by[str(s.get("strategy"))][str(s.get("skip_reason") or "")] += int(s.get("c") or 0)
    counts = defaultdict(dict)
    for r in (db.fetch(
            f"SELECT strategy, status, COUNT(*) AS c FROM {TABLE_POS} "
            f"GROUP BY strategy, status") or []):
        counts[str(r.get("strategy"))][str(r.get("status"))] = int(r.get("c") or 0)
    # 一次日历：算冷却是否生效 / 迟到平仓 / 到期未平
    anchors = [str(a.get("cooldown_until") or "")[:10] for a in accs if a.get("cooldown_until")]
    anchors += [str(c.get("entry_date") or "")[:10] for lst in closed_by.values()
                for c in lst if c.get("entry_date")]
    anchors += [str(h.get("entry_date") or "")[:10] for lst in hold_by.values()
                for h in lst if h.get("entry_date")]
    cal = _calendar(min(anchors), as_of) if anchors else []

    out: List[Dict] = []
    for a in accs:
        strat = str(a.get("strategy") or "")
        closed = closed_by.get(strat) or []
        holds = hold_by.get(strat) or []
        ts = lab.trade_stats([{"ret": x.get("pnl_pct")} for x in closed])
        cnt = counts.get(strat) or {}
        cu_day = str(a.get("cooldown_until") or "")[:10] or None
        cal_idx = {x: i for i, x in enumerate(cal)}
        ci = cal_idx.get(as_of)
        cooldown_now = bool(cu_day and ci is not None and ci > 0
                            and cal[ci - 1] == cu_day)
        peak = float(a.get("peak_equity") or 0)
        eq = float(a.get("last_equity") or 0)
        state = ("frozen" if a.get("risk_frozen")
                 else "cooldown" if cooldown_now else "normal")
        out.append({
            "strategy": strat,
            "verdict": (verdicts.get(strat, "NOT_GO") if p1_ok else "UNKNOWN"),
            "initial_capital": a.get("initial_capital"),
            "cash": round(float(a.get("cash") or 0), 2),
            "realized_pnl": round(float(a.get("realized_pnl") or 0), 2),
            "last_equity": a.get("last_equity"),
            "peak_equity": a.get("peak_equity"),
            "drawdown_pct": (round(max(0.0, (peak - eq) / peak * 100), 2) if peak > 0 else None),
            "risk_frozen": bool(a.get("risk_frozen")),
            "cooldown_day": cu_day,
            "cooldown_active": cooldown_now,
            "cooldown_until": (cu_day if cooldown_now else None),
            "risk_state": state,
            "n_closed": ts.get("n", 0), "win_rate": ts.get("win_rate"),
            "avg_ret": ts.get("avg_ret"), "profit_factor": ts.get("profit_factor"),
            "total_pnl": round(sum(float(x.get("pnl") or 0) for x in closed), 2),
            "n_holding": len(holds), "n_pending": int(cnt.get("pending") or 0),
            "n_skipped": int(cnt.get("skipped") or 0),
            "skip_reasons": dict(skip_by.get(strat) or {}),
            "n_late_exit": count_late_exits(closed, cal),
            "n_overdue": count_overdue_holdings(holds, cal),
            "holdings": holds,
        })
    note = ""
    if not out:
        note = "尚无 GO 策略（P1 前瞻样本未达标），纸面组合未启动"
    if not p1_ok:
        note = ((note + "；") if note else "") + (
            f"P1 裁决暂不可用（{p1_error}）：账户裁决显示 UNKNOWN，纸面组合未推进")
    return {
        "ok": True, "day": as_of, "go": go_list,
        "p1_ok": p1_ok, "p1_error": p1_error,
        "verdicts": verdicts, "accounts": out,
        "last_step_day": _get_state(STATE_LAST_STEP) or None,
        "note": note,
    }
