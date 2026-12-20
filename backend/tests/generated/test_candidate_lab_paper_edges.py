# -*- coding: utf-8 -*-
"""P2 纸面组合 · 状态转换与运行纪律（2026-12-20 加固）。

覆盖：P1 裁决不可用即中止（绝不把 GO 误判为非 GO）、G3 冷却按交易日历（周五触发 → 周一生效）、
错过日批的交易日按序补跑（只补已挂单入场 + 到期退出，不补新挂单）、GO→非GO→GO、
G2 回撤熔断与人工 unfreeze（解锁后不得立刻再熔断）、退出日停牌继续持有（到期未平 / 迟到平仓）。
"""
import lab_testkit as kit
from app import candidate_lab_paper as paper
from app import candidate_lab_shadow as shadow
from app.database import db

S = kit.TEST_STRAT
CAL = kit.DAYS
C3 = ["990001", "990002", "990003"]


def _setup(days=CAL):
    kit.ensure_tables()
    kit.cleanup()
    kit.seed_cal(days)


def _flat(codes, days=CAL, price=10.0, **over):
    for c in codes:
        bars = {d: (price, price) for d in days}
        for d, oc in over.items():
            bars[d] = oc
        kit.seed_stock(c, bars)


def _rows(status=None, code=None):
    sql, p = f"SELECT * FROM {paper.TABLE_POS} WHERE strategy=%s", [S]
    if status:
        sql += " AND status=%s"
        p.append(status)
    if code:
        sql += " AND code=%s"
        p.append(code)
    return [dict(r) for r in (db.fetch(sql + " ORDER BY id", tuple(p)) or [])]


def _acc():
    return dict(db.fetch_one(f"SELECT * FROM {paper.TABLE_ACC} WHERE strategy=%s", (S,)) or {})


def _events(event_type):
    return [dict(r) for r in (db.fetch(
        f"SELECT * FROM {paper.TABLE_EVT} WHERE strategy=%s AND event_type=%s ORDER BY id",
        (S, event_type)) or [])]


def _account_row(rep):
    return next(a for a in rep["accounts"] if a["strategy"] == S)


# ───────────────────────── 纯函数 ─────────────────────────

def test_cooldown_active_compares_trigger_day_with_previous_trading_day():
    # 第二个参数 = 被检查日的**上一个交易日**（由调用方从交易日历取），与周末/假期无关
    assert paper.cooldown_active("2026-12-18", "2026-12-18")        # 周一检查：上一交易日 = 周五(触发日)
    assert paper.cooldown_active("2026-12-31", "2026-12-31")        # 元旦后首个交易日检查
    assert not paper.cooldown_active("2026-12-18", "2026-12-21")    # 周二检查：上一交易日 = 周一 ≠ 触发日
    assert not paper.cooldown_active(None, "2026-12-18")
    assert not paper.cooldown_active("2026-12-18", None)


def test_replay_days_window_and_cap():
    assert paper.replay_days(None, CAL[3], CAL) == []
    assert paper.replay_days(CAL[3], CAL[3], CAL) == []            # 同日重跑不补
    assert paper.replay_days(CAL[3], CAL[1], CAL) == []            # 往前跑不补
    assert paper.replay_days(CAL[0], CAL[4], CAL) == CAL[1:4]      # (上次推进日, 今天)，不含今天
    assert paper.replay_days(CAL[0], CAL[9], CAL, max_days=2) == CAL[7:9]   # 只补最近 N 个


def test_late_exit_and_overdue_are_counted_on_calendar():
    closed = [{"entry_date": CAL[1], "exit_date": CAL[5], "hold_days": 5},    # 按期
              {"entry_date": CAL[1], "exit_date": CAL[6], "hold_days": 5}]    # 迟到 1 日
    assert paper.count_late_exits(closed, CAL) == 1
    holds = [{"entry_date": CAL[0], "hold_days": 5}, {"entry_date": CAL[5], "hold_days": 5}]
    assert paper.count_overdue_holdings(holds, CAL) == 1           # 第一笔计划 CAL[4] 退出，已过
    assert paper.count_overdue_holdings(holds, CAL[:5]) == 0       # 退出日就是最新日 ⇒ 今晚才处理
    assert paper.count_overdue_holdings(holds, []) == 0


# ───────────────────────── P1 裁决不可用 ─────────────────────────

def test_p1_unavailable_aborts_step_without_touching_positions(monkeypatch):
    _setup()
    _flat(C3)
    for c in C3:
        kit.seed_shadow(S, c, CAL[0])
    try:
        r = paper.step(CAL[0], strategies=[S])
        assert r["strategies"][S]["new_pending"] == 3
        assert paper._get_state(paper.STATE_LAST_STEP) == CAL[0]
        # 日批真实路径：P1 报告读不到 ⇒ 中止，pending 一条都不能被动
        monkeypatch.setattr(shadow, "report",
                            lambda *a, **k: {"ok": False, "error": "行情读取失败: boom"})
        r1 = paper.step(CAL[1])
        assert not r1["ok"] and r1["retryable"] and "不把 GO 误判为非 GO" in r1["error"]
        assert len(_rows("pending")) == 3 and _rows("skipped") == []
        assert paper._get_state(paper.STATE_LAST_STEP) == CAL[0]        # 推进日不动

        def boom(*a, **k):
            raise RuntimeError("db down")
        monkeypatch.setattr(shadow, "report", boom)
        r2 = paper.step(CAL[1])
        assert not r2["ok"] and r2["retryable"] and len(_rows("pending")) == 3
        # 报告：裁决不可用时账户裁决显示 UNKNOWN（不是 NOT_GO），note 说明未推进
        rep = paper.report()
        row = _account_row(rep)
        assert rep["ok"] and rep["p1_ok"] is False and row["verdict"] == "UNKNOWN"
        assert "P1 裁决暂不可用" in rep["note"] and rep["go"] == []
        # 裁决恢复 ⇒ 上一轮没被误杀的 pending 照常在入场日成交
        monkeypatch.undo()
        r3 = paper.step(CAL[1], strategies=[S])
        assert r3["strategies"][S]["filled"] == 3 and _rows("skipped") == []
        assert paper._get_state(paper.STATE_LAST_STEP) == CAL[1]
    finally:
        kit.cleanup()


# ───────────────────────── G3 冷却 ─────────────────────────

def test_g3_cooldown_blocks_next_trading_day_across_weekend():
    days = ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"]
    _setup(days)
    # 12-17 入场 10 元；12-18（周五）收盘 9.8 元 ⇒ 3 笔同日全亏（亏得小，不触发 G2 熔断）
    _flat(C3, days, **{"2026-12-18": (9.8, 9.8)})
    for c in C3:
        kit.seed_shadow(S, c, "2026-12-16", hold=2)      # 12-17 入场 → 12-18 第 2 日退出
        kit.seed_shadow(S, c, "2026-12-18")              # 周五信号 → 周一应入场
        kit.seed_shadow(S, c, "2026-12-21")              # 周一信号 → 周二入场
    try:
        paper.step("2026-12-16", strategies=[S])
        paper.step("2026-12-17", strategies=[S])
        r = paper.step("2026-12-18", strategies=[S])
        assert r["strategies"][S]["closed"] == 3
        assert _acc()["cooldown_until"] == "2026-12-18"          # 存的是触发日
        assert _events("cooldown") and "下一交易日" in _events("cooldown")[0]["message"]
        # 周一：冷却生效（旧实现按"自然日 +1"推下一交易日，这里会失效）
        r2 = paper.step("2026-12-21", strategies=[S])
        s2 = r2["strategies"][S]
        assert s2["filled"] == 0 and s2["skipped"] == 3 and s2["cooldown"] is True
        assert {x["skip_reason"] for x in _rows("skipped")} == {"cooldown"}
        row = _account_row(paper.report(as_of="2026-12-21"))
        assert row["cooldown_active"] is True and row["risk_state"] == "cooldown"
        assert row["cooldown_day"] == "2026-12-18" and row["cooldown_until"] == "2026-12-18"
        assert row["skip_reasons"] == {"cooldown": 3}
        # 周二：冷却已过，照常入场；触发日字段被清
        r3 = paper.step("2026-12-22", strategies=[S])
        assert r3["strategies"][S]["filled"] == 3 and r3["strategies"][S]["skipped"] == 0
        assert _acc()["cooldown_until"] is None
        assert _account_row(paper.report(as_of="2026-12-22"))["risk_state"] == "normal"
    finally:
        kit.cleanup()


# ───────────────────────── 错过交易日补跑 ─────────────────────────

def test_replay_missed_days_fills_entries_and_exits_but_no_new_pending():
    _setup()
    a, b = C3, ["990004", "990005"]
    _flat(a)
    _flat(b, price=20.0, **{CAL[3]: (21.0, 22.0)})
    for c in a:
        kit.seed_shadow(S, c, CAL[0], hold=5)            # CAL[1] 入场 → CAL[5] 退出
    for c in b:
        kit.seed_shadow(S, c, CAL[1], hold=2)            # CAL[2] 入场 → CAL[3] 退出（这两天日批漏跑）
    for c in a:
        kit.seed_shadow(S, c, CAL[3])                    # 漏跑当天的信号：补跑时不得生成新挂单
    try:
        paper.step(CAL[0], strategies=[S])
        r1 = paper.step(CAL[1], strategies=[S])
        assert r1["strategies"][S]["filled"] == 3 and r1["strategies"][S]["new_pending"] == 2
        assert "replayed_days" not in r1
        # 日批漏跑 CAL[2]、CAL[3]；CAL[4] 恢复 ⇒ 先按序补跑这两天
        r4 = paper.step(CAL[4], strategies=[S])
        assert r4["replayed_days"] == [CAL[2], CAL[3]]
        x = _rows(code="990004")[0]
        assert x["status"] == "closed" and x["entry_date"] == CAL[2] and x["exit_date"] == CAL[3]
        assert float(x["entry_price"]) == 20.0 and float(x["exit_price"]) == 22.0
        assert not [p for p in _rows() if p["signal_date"] == CAL[3] and p["code"] in a]
        assert _events("replay_no_new_pending") and "不进纸面" in _events("replay_no_new_pending")[0]["message"]
        assert paper._get_state(paper.STATE_LAST_STEP) == CAL[4]
        # 同日重跑：不再补跑、状态不变
        r4b = paper.step(CAL[4], strategies=[S])
        assert "replayed_days" not in r4b and len(_rows()) == 5 and len(_rows("closed")) == 2
        # 之后正常推进：a 的 3 笔在 CAL[5] 按期退出
        r5 = paper.step(CAL[5], strategies=[S])
        assert r5["strategies"][S]["closed"] == 3 and "replayed_days" not in r5
        assert all(p["exit_date"] == CAL[5] for p in _rows("closed") if p["code"] in a)
        assert _account_row(paper.report(as_of=CAL[5]))["n_late_exit"] == 0
    finally:
        kit.cleanup()


def test_replay_beyond_window_skips_missed_entries(monkeypatch):
    _setup()
    _flat(C3)
    for c in C3:
        kit.seed_shadow(S, c, CAL[0], hold=5)
    try:
        paper.step(CAL[0], strategies=[S])
        # 一口气漏掉 9 个交易日，只补最近 2 个 ⇒ 更早的入场标 entry_missed，不成交
        monkeypatch.setattr(paper, "REPLAY_MAX_DAYS", 2)
        r = paper.step(CAL[9], strategies=[S])
        assert r["replayed_days"] == CAL[7:9]
        assert {p["skip_reason"] for p in _rows("skipped")} == {"entry_missed"}
        assert _rows("holding") == [] and _rows("closed") == []
    finally:
        kit.cleanup()


# ───────────────────────── GO ↔ 非 GO ─────────────────────────

def test_go_to_not_go_keeps_holdings_exiting_on_schedule_then_go_again():
    _setup()
    _flat(C3)
    for c in C3:
        kit.seed_shadow(S, c, CAL[0], hold=5)
        kit.seed_shadow(S, c, CAL[1])
        kit.seed_shadow(S, c, CAL[6])
    try:
        paper.step(CAL[0], strategies=[S])
        paper.step(CAL[1], strategies=[S])               # 成交 3；新挂单 3（信号 CAL[1]）
        assert len(_rows("holding")) == 3 and len(_rows("pending")) == 3
        r = paper.step(CAL[2], strategies=[])            # 裁决不再是 GO
        s = r["strategies"][S]
        assert s["verdict"] == "NOT_GO" and (s["skipped"], s["filled"], s["new_pending"]) == (3, 0, 0)
        assert {p["skip_reason"] for p in _rows("skipped")} == {"verdict_not_go"}
        assert len(_rows("holding")) == 3                # 已有持仓不强平
        r5 = paper.step(CAL[5], strategies=[])           # 非 GO 期间持仓照常按期退出
        assert r5["strategies"][S]["closed"] == 3
        assert all(p["exit_date"] == CAL[5] for p in _rows("closed"))
        r6 = paper.step(CAL[6], strategies=[S])          # 重新 GO：当日信号重新生成挂单
        assert r6["strategies"][S]["new_pending"] == 3
        r7 = paper.step(CAL[7], strategies=[S])          # 次日开盘入场
        assert r7["strategies"][S]["filled"] == 3
    finally:
        kit.cleanup()


# ───────────────────────── G2 熔断 / unfreeze ─────────────────────────

def test_drawdown_freeze_blocks_entries_and_unfreeze_actually_unlocks():
    _setup()
    _flat(C3, **{CAL[2]: (8.0, 8.0)})                   # 入场后跌 20% ⇒ 净值回撤 12%
    d3, e3 = ["990004", "990005", "990006"], ["990007", "990008", "990009"]
    _flat(d3)
    _flat(e3)
    for c in C3:
        kit.seed_shadow(S, c, CAL[0], hold=9)           # 长持有：熔断期间照常持有
    for c in d3:
        kit.seed_shadow(S, c, CAL[2])                   # 熔断期间的信号
    try:
        paper.step(CAL[0], strategies=[S])
        paper.step(CAL[1], strategies=[S])               # 3 笔成交，动用 60 万
        paper.step(CAL[2], strategies=[S])               # 当日跌 20%：收盘刷新净值时即熔断
        assert _acc()["risk_frozen"] == 1 and _events("risk_freeze")
        r = paper.step(CAL[3], strategies=[S])           # 次日新仓全部被拒
        assert r["strategies"][S]["frozen"] is True and r["strategies"][S]["filled"] == 0
        assert {p["skip_reason"] for p in _rows("skipped")} == {"risk_freeze"}
        assert len(_rows("holding")) == 3                # 冻结只停新仓，持仓不动
        # 人工解锁：峰值重置为当前净值 ⇒ 下一次刷新不得立刻再熔断
        u = paper.unfreeze(S)
        assert u["ok"] and _acc()["risk_frozen"] == 0
        assert abs(float(_acc()["peak_equity"]) - float(_acc()["last_equity"])) < 0.01
        assert _events("unfreeze")
        for c in e3:
            kit.seed_shadow(S, c, CAL[4])
        r4 = paper.step(CAL[4], strategies=[S])
        assert r4["strategies"][S]["new_pending"] == 3 and r4["strategies"][S]["frozen"] is False
        r5 = paper.step(CAL[5], strategies=[S])
        assert r5["strategies"][S]["filled"] == 2                       # 旧 3 + 新 2 = 5 槽上限
        assert {p["skip_reason"] for p in _rows("skipped") if p["signal_date"] == CAL[4]} == {"max_positions"}
        assert len(_rows("holding")) == 5
        row = _account_row(paper.report(as_of=CAL[5]))
        assert row["risk_state"] == "normal" and row["n_holding"] == 5
        assert row["skip_reasons"] == {"risk_freeze": 3, "max_positions": 1}
    finally:
        kit.cleanup()


# ───────────────────────── 退出日停牌 ─────────────────────────

def test_exit_day_suspension_holds_then_exits_late():
    _setup()
    c = "990001"
    _flat([c], **{CAL[3]: (10.0, 10.5)})                 # CAL[2] 停牌：无 bar
    db.execute("DELETE FROM backtest_prices WHERE code=%s AND date=%s", (c, CAL[2]))
    kit.seed_shadow(S, c, CAL[0], hold=2)                # CAL[1] 入场 → 计划 CAL[2] 收盘退出
    try:
        paper.step(CAL[0], strategies=[S])
        paper.step(CAL[1], strategies=[S])
        r2 = paper.step(CAL[2], strategies=[S])          # 退出日无价 ⇒ 继续持有
        assert r2["strategies"][S]["closed"] == 0 and len(_rows("holding")) == 1
        assert _account_row(paper.report(as_of=CAL[2]))["n_overdue"] == 0    # 当晚才到期
        assert _account_row(paper.report(as_of=CAL[3]))["n_overdue"] == 1    # 次日仍未平
        r3 = paper.step(CAL[3], strategies=[S])          # 复牌日收盘平仓
        assert r3["strategies"][S]["closed"] == 1
        x = _rows("closed")[0]
        assert x["exit_date"] == CAL[3] and float(x["exit_price"]) == 10.5
        row = _account_row(paper.report(as_of=CAL[3]))
        assert row["n_late_exit"] == 1 and row["n_overdue"] == 0 and row["n_closed"] == 1
    finally:
        kit.cleanup()
