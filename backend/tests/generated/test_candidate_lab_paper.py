# -*- coding: utf-8 -*-
"""P2 纸面组合：纯函数 + SQLite 端到端（信号→挂单→入场→到期→平仓）。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import candidate_lab_paper as paper  # noqa: E402
from app import candidate_lab_shadow as shadow  # noqa: E402
from app.database import db  # noqa: E402

S = "_p2_test_strat"
CODES = ["600001", "600002", "600003", "600004"]
DAYS = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
        "2026-12-25", "2026-12-28", "2026-12-29"]


def test_slot_shares_and_reject_reasons():
    sh, cost = paper.slot_shares(1_000_000, 10.0, 1_000_000)
    assert sh == 20000 and abs(cost - 200000.0) < 0.01
    # 现金不足槽位 → 按现金
    sh2, cost2 = paper.slot_shares(1_000_000, 10.0, 150000)
    assert sh2 == 15000 and abs(cost2 - 150000.0) < 0.01
    assert paper.slot_shares(1_000_000, 500.0, 1000) == (0, 0.0)   # 不足 100 股
    ok = {"frozen": False, "cooldown": False, "daily_stop": False}
    assert paper.entry_reject_reason(ok, 0, 0, "银行", sh, 1_000_000, cost) == ""
    assert paper.entry_reject_reason(dict(ok, frozen=True), 0, 0, "", sh, 1_000_000, cost) == "risk_freeze"
    assert paper.entry_reject_reason(dict(ok, cooldown=True), 0, 0, "", sh, 1_000_000, cost) == "cooldown"
    assert paper.entry_reject_reason(dict(ok, daily_stop=True), 0, 0, "", sh, 1_000_000, cost) == "daily_stop"
    assert paper.entry_reject_reason(ok, 5, 0, "", sh, 1_000_000, cost) == "max_positions"
    assert paper.entry_reject_reason(ok, 1, 2, "银行", sh, 1_000_000, cost) == "industry_limit"
    assert paper.entry_reject_reason(ok, 0, 0, "", sh, 1000, cost) == "no_capital"
    assert paper.entry_reject_reason(ok, 0, 0, "", sh, 1_000_000, cost, already_open=True) == "already_open"


def test_consec_loss():
    assert not paper.conclude_consec_loss([-1.0, -2.0])
    assert paper.conclude_consec_loss([-1.0, -2.0, -3.0])
    assert not paper.conclude_consec_loss([-1.0, 2.0, -3.0])


def _setup_db():
    paper.ensure_tables()
    shadow.ensure_table()
    db.execute("""
        CREATE TABLE IF NOT EXISTS backtest_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL, name TEXT, date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL DEFAULT 0,
            UNIQUE(code, date)
        )
    """)


def _cleanup():
    for t in (paper.TABLE_POS, paper.TABLE_EVT, paper.TABLE_ACC, shadow.TABLE):
        db.execute(f"DELETE FROM {t} WHERE strategy=%s", (S,))
    for c in ["sh000001"] + CODES:
        db.execute("DELETE FROM backtest_prices WHERE code=%s", (c,))


def _seed():
    # 交易日历（sh000001）
    for i, d in enumerate(DAYS):
        db.execute(
            "INSERT INTO backtest_prices (code, name, date, open, high, low, close) "
            "VALUES ('sh000001','上证指数',%s,3000,3010,2990,%s)", (d, 3000 + i))
    # 个股日线：12-21 信号日；12-22 入场；12-28 为第 5 个交易日收盘退出
    series = {
        "600001": {"12-21": (10.0, 10.0), "12-22": (10.1, 10.2), "12-23": (10.2, 10.3),
                   "12-24": (10.3, 10.4), "12-25": (10.4, 10.5), "12-28": (10.5, 11.0),
                   "12-29": (11.0, 11.0)},
        "600002": {"12-21": (20.0, 20.0), "12-22": (20.0, 20.5), "12-23": (20.5, 20.8),
                   "12-24": (20.8, 21.0), "12-25": (21.0, 21.2), "12-28": (21.2, 22.0),
                   "12-29": (22.0, 22.0)},
        "600003": {"12-21": (5.0, 5.0), "12-22": (5.0, 5.1), "12-23": (5.1, 5.0),
                   "12-24": (5.0, 4.9), "12-25": (4.9, 4.8), "12-28": (4.8, 4.5),
                   "12-29": (4.5, 4.5)},
        "600004": {"12-21": (10.0, 10.0), "12-22": (10.5, 10.5), "12-23": (10.5, 10.5),
                   "12-24": (10.5, 10.5), "12-25": (10.5, 10.5), "12-28": (10.5, 10.5),
                   "12-29": (10.5, 10.5)},
    }
    for code, m in series.items():
        for md, (o, c) in m.items():
            d = "2026-" + md
            db.execute(
                "INSERT INTO backtest_prices (code, name, date, open, high, low, close) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (code, code, d, o, max(o, c), min(o, c), c))
    # P1 影子台账：12-21 冻结的选股（4 只；600004 设高开>3% 放弃）
    for code in CODES:
        gf = 0.03 if code == "600004" else None
        db.execute(
            f"INSERT INTO {shadow.TABLE} (date, strategy, code, name, confidence, "
            f"hold_days, entry_offset, gap_filter, is_forward, status, created_at, updated_at) "
            f"VALUES ('2026-12-21', %s, %s, %s, 50, 5, 1, %s, 1, 'pending', 'x', 'x')",
            (S, code, code, gf))


def test_p2_end_to_end_flow():
    _setup_db()
    _cleanup()
    _seed()
    try:
        # ① 未传 GO 名单 ⇒ 读 P1 裁决；测试策略不在 GO ⇒ 不建仓、不建账户
        r0 = paper.step("2026-12-21")
        assert r0["ok"] and not (r0.get("strategies") or {})
        assert (db.fetch_one(
            f"SELECT COUNT(*) AS c FROM {paper.TABLE_ACC} WHERE strategy=%s", (S,)) or {}).get("c") == 0

        # ② 指定 GO（沙盒参数）：信号日生成 pending（4 只）
        r1 = paper.step("2026-12-21", strategies=[S])
        s1 = r1["strategies"][S]
        assert s1["new_pending"] == 4 and s1["open_positions"] == 0
        n_pending = db.fetch_one(
            f"SELECT COUNT(*) AS c FROM {paper.TABLE_POS} WHERE strategy=%s AND status='pending'",
            (S,))
        assert n_pending["c"] == 4

        # ③ 12-22 开盘：3 只成交，600004 高开 5% 被 gap_filter 放弃
        r2 = paper.step("2026-12-22", strategies=[S])
        s2 = r2["strategies"][S]
        assert s2["filled"] == 3 and s2["skipped"] == 1 and s2["open_positions"] == 3
        gap = db.fetch_one(
            f"SELECT skip_reason FROM {paper.TABLE_POS} WHERE strategy=%s AND code='600004'", (S,))
        assert gap["skip_reason"].startswith("gap_gt_")
        holds = db.fetch(
            f"SELECT code, shares, entry_date, entry_price FROM {paper.TABLE_POS} "
            f"WHERE strategy=%s AND status='holding' ORDER BY code", (S,))
        assert [h["code"] for h in holds] == ["600001", "600002", "600003"]
        assert all(h["entry_date"] == "2026-12-22" for h in holds)
        assert all(h["shares"] > 0 and h["shares"] % 100 == 0 for h in holds)

        # ④ 12-25 还没到第 5 日 → 继续持有
        r3 = paper.step("2026-12-25", strategies=[S])
        assert r3["strategies"][S]["closed"] == 0
        assert r3["strategies"][S]["open_positions"] == 3

        # ⑤ 12-28 为入场后第 5 个交易日 → 收盘全部平仓
        r4 = paper.step("2026-12-28", strategies=[S])
        s4 = r4["strategies"][S]
        assert s4["closed"] == 3 and s4["open_positions"] == 0
        closed = db.fetch(
            f"SELECT code, exit_date, pnl, pnl_pct FROM {paper.TABLE_POS} "
            f"WHERE strategy=%s AND status='closed' ORDER BY code", (S,))
        assert [c["code"] for c in closed] == ["600001", "600002", "600003"]
        assert all(c["exit_date"] == "2026-12-28" for c in closed)
        assert closed[0]["pnl"] > 0 and closed[1]["pnl"] > 0 and closed[2]["pnl"] < 0

        acc = db.fetch_one(
            f"SELECT * FROM {paper.TABLE_ACC} WHERE strategy=%s", (S,))
        assert acc["peak_equity"] >= 1_000_000
        realized = sum(c["pnl"] for c in closed)
        assert abs(float(acc["realized_pnl"]) - realized) < 0.05

        rep = paper.report()
        row = next(a for a in rep["accounts"] if a["strategy"] == S)
        assert row["n_closed"] == 3 and row["n_holding"] == 0
        assert row["win_rate"] is not None
        assert next(a for a in rep["accounts"] if a["strategy"] == S)["total_pnl"] == round(realized, 2)
    finally:
        _cleanup()


def test_p2_verdict_not_go_stops_pending():
    _setup_db()
    _cleanup()
    _seed()
    try:
        paper.step("2026-12-21", strategies=[S])
        # 次日 P1 不再是 GO ⇒ pending 全部 skipped(verdict_not_go)，不成交
        r = paper.step("2026-12-22", strategies=[])
        s = r["strategies"][S]
        assert s["filled"] == 0 and s["skipped"] == 4
        rows = db.fetch(
            f"SELECT status, skip_reason FROM {paper.TABLE_POS} WHERE strategy=%s", (S,))
        assert all(x["status"] == "skipped" and x["skip_reason"] == "verdict_not_go" for x in rows)
    finally:
        _cleanup()
