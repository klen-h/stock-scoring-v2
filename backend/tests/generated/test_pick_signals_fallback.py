# -*- coding: utf-8 -*-
"""update_shadow 的 kline_cache 兜底：backtest_prices 缺价（票不在回填池）时
用 kline_cache 快照回填 entry/T+N 收益；两边都缺 ⇒ 行保持 NULL 待重访。
"""
import json

from app import pick_signals as ps
from app.database import db


def _seed(code):
    ps.ensure_table()
    # 全表清空：① 隔离其他测试行；② 全局 _KC_CACHE 会跨测试命中（同 code）
    db.execute("DELETE FROM pick_signals")
    ps._KC_CACHE["data"] = {}
    db.upsert("pick_signals", {
        "date": "2026-12-11", "code": code, "source": "top50_tbuild",
        "name": "测试", "status": "pending"}, ["date", "code", "source"])


def test_update_shadow_kline_fallback(monkeypatch):
    code = "600999"
    _seed(code)
    monkeypatch.setattr(ps, "_trading_day_after", lambda day, n: {
        "2026-12-11": {1: "2026-12-14", 3: "2026-12-16", 5: "2026-12-18"}}[day][n])
    # backtest_prices 一律缺价（fetch_one None）；kline_cache 快照有价
    kl = [{"date": d, "open": o, "close": c} for d, o, c in
          (("2026-12-14", 10.0, 10.2), ("2026-12-16", 10.2, 10.5),
           ("2026-12-18", 10.5, 10.8))]

    def fake_fetch_one(sql, params=None):
        if "FROM kline_cache" in sql:
            return {"kline_data": json.dumps(kl)}
        return None

    monkeypatch.setattr(ps.db, "fetch_one", fake_fetch_one)
    r = ps.update_shadow(day="2026-12-27", limit_days=45)
    assert r["ok"] and r["checked"] >= 1 and r["fallback_filled"] >= 3
    # 断言查询用 db.fetch（fetch_one 已被本测试 stub 成价格模拟器）
    rows = db.fetch("SELECT * FROM pick_signals WHERE code=%s", (code,)) or []
    row = rows[0] if rows else {}
    assert row.get("entry_price") == 10.0
    assert row.get("t1_pct") == 2.0 and row.get("t3_pct") == 5.0 and row.get("t5_pct") == 8.0


def test_update_shadow_no_price_anywhere(monkeypatch):
    code = "600888"
    _seed(code)
    monkeypatch.setattr(ps, "_trading_day_after", lambda day, n: {
        "2026-12-11": {1: "2026-12-14", 3: "2026-12-16", 5: "2026-12-18"}}[day][n])
    # backtest 与 kline_cache 都没价 ⇒ 行保持 NULL（不写假数据）
    monkeypatch.setattr(ps.db, "fetch_one", lambda sql, params=None:
                        {"kline_data": "[]"} if "FROM kline_cache" in sql else None)
    r = ps.update_shadow(day="2026-12-27", limit_days=45)
    assert r["ok"] and r["fallback_filled"] == 0
    rows = db.fetch("SELECT * FROM pick_signals WHERE code=%s", (code,)) or []
    row = rows[0] if rows else {}
    assert row.get("entry_price") is None and row.get("t1_pct") is None


def test_backfill_pool_includes_pick_signals(monkeypatch):
    """回填池第 4 条：pick_signals 近 45 天的票并入 `_collect_strategy_codes`。"""
    from datetime import datetime, timezone, timedelta
    import backfill_history as bh

    monkeypatch.setattr(bh.rules, "beijing_now", lambda: datetime(
        2026, 12, 27, tzinfo=timezone(timedelta(hours=8))))

    def fake_fetch(sql, params=None):
        sql = (sql or "")
        if "FROM pick_signals" in sql:
            return [{"code": "001270", "name": "铖昌科技"},
                    {"code": "sh000001", "name": "指数应被过滤"},
                    {"code": "", "name": "脏行"}]
        return []       # strategy_results / ranking_history / user_portfolio 空

    monkeypatch.setattr(bh.db, "fetch", fake_fetch)
    items = bh._collect_strategy_codes(days=30)
    codes = {c for c, _ in items}
    assert "001270" in codes
    assert "sh000001" not in codes and "" not in codes
