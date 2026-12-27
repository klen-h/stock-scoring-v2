# -*- coding: utf-8 -*-
"""判断台账（judgment_ledger）：
record 幂等 + 保留已回填收益；update_shadow 前向对账；stats 分组；list_rows；
record_daily 四来源集成（monkeypatch 生产者）。
"""
from app import judgment_ledger as JL
from app.database import db


def _clear():
    JL.ensure_table()
    db.execute("DELETE FROM judgment_ledger")


def test_sources_registered():
    assert JL.SOURCES == ("exit_advice", "stock_tier", "observer_digest",
                          "copper_watch", "tell_watch")
    assert set(JL._SOURCE_CN) == set(JL.SOURCES)
    assert JL.HOLDS == (1, 3, 5, 10)


def test_record_idempotent_and_preserves_returns():
    _clear()
    r = JL.record("2026-12-01", "exit_advice", [{
        "target": "600000", "name": "测试", "verdict": "清仓", "verdict_cn": "清仓",
        "price_code": "600000", "detail": {"reasons": ["跌破止损"]}}])
    assert r["ok"] and r["stored"] == 1
    # 模拟前一晚已回填收益
    db.execute("UPDATE judgment_ledger SET ref_price=10.0, t1_pct=1.23 "
               "WHERE date=%s AND source=%s AND target=%s",
               ("2026-12-01", "exit_advice", "600000"))
    # 重跑：同主键覆盖 verdict，但保留已回填的收益列
    r2 = JL.record("2026-12-01", "exit_advice", [{
        "target": "600000", "name": "测试", "verdict": "持有", "verdict_cn": "持有",
        "price_code": "600000", "detail": {}}])
    assert r2["ok"] and r2["stored"] == 1
    row = db.fetch_one(
        "SELECT * FROM judgment_ledger WHERE date=%s AND source=%s AND target=%s",
        ("2026-12-01", "exit_advice", "600000"))
    assert row["verdict"] == "持有" and row["verdict_cn"] == "持有"
    assert row["ref_price"] == 10.0 and row["t1_pct"] == 1.23
    n = db.fetch_one("SELECT count(*) AS n FROM judgment_ledger WHERE date=%s",
                     ("2026-12-01",))
    assert n["n"] == 1
    # 未知 source 明确报错；非法 target 跳过不写
    assert not JL.record("2026-12-01", "bogus", [])["ok"]
    bad = JL.record("2026-12-01", "exit_advice", [{"target": ""}, {"target": "a b"}])
    assert bad["ok"] and bad["stored"] == 0 and bad["skipped"] == 2


def test_update_shadow_computes_forward_returns(monkeypatch):
    _clear()
    JL.record("2026-12-01", "exit_advice", [{
        "target": "699001", "name": "A", "verdict": "清仓", "verdict_cn": "清仓",
        "price_code": "699001", "detail": {}}])
    cal = {1: "2026-12-02", 3: "2026-12-04", 5: "2026-12-08", 10: "2026-12-15"}
    prices = {"2026-12-01": 10.0, "2026-12-02": 10.5, "2026-12-04": 9.8,
              "2026-12-08": 9.5, "2026-12-15": 11.0}
    monkeypatch.setattr(JL, "_trading_day_after", lambda day, n: cal.get(n))

    def fake_fetch_one(sql, params=None):
        if "FROM backtest_prices" in sql:
            return {"close": prices.get(params[1])} if params[1] in prices else None
        return None

    monkeypatch.setattr(JL.db, "fetch_one", fake_fetch_one)
    r = JL.update_shadow(day="2026-12-20", limit_days=45)
    assert r["ok"] and r["filled"] == 1
    row = db.fetch("SELECT * FROM judgment_ledger WHERE target=%s", ("699001",))[0]
    assert abs(row["ref_price"] - 10.0) < 1e-6
    assert abs(row["t1_pct"] - 5.0) < 0.01
    assert abs(row["t3_pct"] - (-2.0)) < 0.01
    assert abs(row["t5_pct"] - (-5.0)) < 0.01
    assert abs(row["t10_pct"] - 10.0) < 0.01


def test_update_shadow_missing_price_leaves_null(monkeypatch):
    _clear()
    JL.record("2026-12-01", "stock_tier", [{
        "target": "699002", "verdict": "alert", "verdict_cn": "警戒", "detail": {}}])
    monkeypatch.setattr(JL, "_trading_day_after", lambda day, n: None)
    monkeypatch.setattr(JL.db, "fetch_one", lambda sql, params=None: None)
    r = JL.update_shadow(day="2026-12-20", limit_days=45)
    assert r["ok"] and r["filled"] == 0
    row = db.fetch("SELECT * FROM judgment_ledger WHERE target=%s", ("699002",))[0]
    assert row["ref_price"] is None and row["t5_pct"] is None


def test_stats_groups_by_source_and_verdict(monkeypatch):
    _clear()
    monkeypatch.setattr(JL, "_today", lambda: "2026-12-27")
    JL.record("2026-12-01", "exit_advice", [
        {"target": "600001", "verdict": "清仓", "verdict_cn": "清仓", "detail": {}},
        {"target": "600002", "verdict": "清仓", "verdict_cn": "清仓", "detail": {}},
        {"target": "600003", "verdict": "持有", "verdict_cn": "持有", "detail": {}},
    ])
    db.execute("UPDATE judgment_ledger SET t5_pct=2.0 WHERE target=%s", ("600001",))
    db.execute("UPDATE judgment_ledger SET t5_pct=4.0 WHERE target=%s", ("600002",))
    db.execute("UPDATE judgment_ledger SET t5_pct=-1.0 WHERE target=%s", ("600003",))
    r = JL.stats(days=60)
    assert r["ok"] and r["n_rows"] == 3
    g = {(x["source"], x["verdict"]): x for x in r["groups"]}
    clr = g[("exit_advice", "清仓")]
    assert clr["n"] == 2 and clr["label"] == "统一出场建议"
    assert clr["t5"]["n"] == 2 and clr["t5"]["mean"] == 3.0
    assert clr["t5"]["pos_rate"] == 100.0 and clr["t5"]["thin"] is True
    hold = g[("exit_advice", "持有")]
    assert hold["t5"]["mean"] == -1.0 and hold["t5"]["pos_rate"] == 0.0
    assert hold["t1"] is None
    # 未知 source 报错
    assert not JL.stats(days=60, source="bogus")["ok"]


def test_list_rows_parses_detail_and_tolerates_bad_json(monkeypatch):
    _clear()
    monkeypatch.setattr(JL, "_today", lambda: "2026-12-27")
    JL.record("2026-12-20", "observer_digest", [{
        "target": "observer:keyLv", "name": "指数关键位", "verdict": "alert",
        "verdict_cn": "需处理", "price_code": "sh000001", "detail": {"text": "失守"}}])
    r = JL.list_rows(days=30, source="observer_digest")
    assert r["ok"] and r["n"] == 1
    row = r["rows"][0]
    assert row["target"] == "observer:keyLv" and row["detail"]["text"] == "失守"
    db.execute("UPDATE judgment_ledger SET detail_json='not-json'")
    r2 = JL.list_rows(days=30, source="observer_digest")
    assert r2["ok"] and "not-json" in r2["rows"][0]["detail"].get("_raw", "")
    assert not JL.list_rows(days=10, source="bogus")["ok"]


def test_record_daily_collects_four_sources(monkeypatch):
    _clear()
    from app import exit_advice as ea
    from app import stock_tier_watch as tw
    from app import observer_digest as od
    from app import copper_watch as cw
    from app import tell_watch as tw_tell

    monkeypatch.setattr(ea, "build", lambda: {
        "source": "portfolio_radar + exit_alert", "items": [
            {"code": "600000", "name": "A", "action": "清仓", "reasons": ["跌破止损"],
             "sources": ["hard_stop"], "price": 9.5, "pnl_pct": -8.5, "score": 30}]})
    monkeypatch.setattr(tw, "tier_view", lambda **kw: {"ok": True, "items": [
        {"code": "600000", "name": "A", "tier": "alert", "tier_cn": "警戒",
         "tier_reason": "破位", "price": 9.5, "pnl_pct": -8.5,
         "rise": {"verdict": "无数据", "n_bad": 0, "n_good": 0}}]})
    monkeypatch.setattr(od, "digest", lambda day=None, refresh=False: {"items": [
        {"key": "keyLv", "label": "指数关键位", "state": "alert",
         "state_cn": "需处理", "text": "失守"},
        {"key": "rg", "label": "震荡区间", "state": "ok",
         "state_cn": "正常", "text": "区间内"}]})
    monkeypatch.setattr(cw, "snapshot", lambda: {
        "verdict": "supply", "verdict_label": "供给驱动（D1）", "reason": "r",
        "copper": {"us": {"chg": 0.8}}, "oil": {"chg": -2.5},
        "as_of": "2026-12-25 21:00"})
    monkeypatch.setattr(tw_tell, "snapshot", lambda: {
        "level": "pressure", "level_label": "压力扩散", "lit": 2,
        "insufficient": 1, "total": 7, "liq_lit": 0,
        "lit_ids": ["a50_break", "us10y_spike"], "as_of": "2026-12-25 21:00"})

    r = JL.record_daily(day="2026-12-25")
    assert r["ok"] and r["date"] == "2026-12-25"
    s = r["sources"]
    assert s["exit_advice"]["stored"] == 1
    assert s["stock_tier"]["stored"] == 1
    assert s["observer_digest"]["stored"] == 2
    assert s["copper_watch"]["stored"] == 1
    assert s["tell_watch"]["stored"] == 1
    rows = db.fetch("SELECT * FROM judgment_ledger WHERE date=%s", ("2026-12-25",)) or []
    by = {(x["source"], x["target"]): x for x in rows}
    assert by[("exit_advice", "600000")]["verdict"] == "清仓"
    assert by[("stock_tier", "600000")]["verdict"] == "alert"
    assert by[("observer_digest", "observer:keyLv")]["verdict"] == "alert"
    assert by[("observer_digest", "observer:keyLv")]["price_code"] == "sh000001"
    assert by[("copper_watch", "copper")]["verdict"] == "supply"
    assert by[("tell_watch", "tell")]["verdict"] == "pressure"
    assert by[("tell_watch", "tell")]["price_code"] == "sh000001"
    # 幂等：重跑同一天行数不变
    JL.record_daily(day="2026-12-25")
    n = db.fetch_one("SELECT count(*) AS n FROM judgment_ledger WHERE date=%s",
                     ("2026-12-25",))
    assert n["n"] == len(rows)
    # 一个来源抛错不影响其余（copper 抛错时其余照写）
    monkeypatch.setattr(cw, "snapshot", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    r2 = JL.record_daily(day="2026-12-26")
    assert r2["sources"]["copper_watch"]["ok"] is False
    assert r2["sources"]["exit_advice"]["stored"] == 1
