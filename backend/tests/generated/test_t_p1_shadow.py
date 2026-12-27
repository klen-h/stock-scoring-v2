# -*- coding: utf-8 -*-
"""★ 2026-12-27（P1）：护栏拦截留档（block_source='guard' 对照影子）+ 止损宽度影子 A/B。"""
from app import t_stop_shadow as TS
from app.database import db


def _pos(code="600001", open_date="2026-12-01", cost=10.0, shares=300,
         plan_id="tp1", reason="stop", close_price=9.5, pnl=None, pnl_pct=None):
    if pnl is None:
        pnl = round((close_price - cost) * shares, 2)
    if pnl_pct is None:
        pnl_pct = round((close_price / cost - 1) * 100, 2)
    return {"code": code, "name": "测试", "shares": shares, "cost": cost,
            "open_date": open_date, "close_date": "2026-12-03",
            "close_price": close_price, "close_reason": reason,
            "pnl": pnl, "pnl_pct": pnl_pct, "plan_id": plan_id}


def _bars(rows):
    return {"600001": [{"date": d, "open": o, "high": h, "low": l, "close": c}
                       for d, o, h, l, c in rows]}


# ── 护栏留档 ────────────────────────────────────────────────────────────────
def test_plan_auto_build_guard_records_shadow(monkeypatch):
    from app.flash import scheduler
    from app import t_trade_exec as TX
    from app import t_sim_review as SR

    rec = {}
    called = {"auto_build": 0}
    monkeypatch.setattr(scheduler, "_t_manual_buy_blocked", lambda day: False)
    monkeypatch.setattr(TX, "load_plan", lambda code, day=None: {"ratio": 0.333333})
    monkeypatch.setattr(SR, "allow_new_position",
                        lambda code, cost, day=None: {
                            "allowed": False, "reasons": ["持仓数 15/15 已达上限"],
                            "code": code, "day": day})
    monkeypatch.setattr(TX, "open_shadow",
                        lambda *a, **k: rec.update({"a": a, "k": k}) or {"id": "gsh|x"})
    monkeypatch.setattr(TX, "auto_build",
                        lambda *a, **k: called.__setitem__("auto_build", called["auto_build"] + 1))

    p = {"id": "tp9", "code": "600001", "name": "测试", "buy_price": 10.0,
         "stop_loss": 9.5, "target": 11.0, "plan_type": "t_build"}
    r = scheduler._plan_auto_build(p, 10.0, "2026-12-28")
    assert r["built"] is False and r["blocked"] is True and r["guard_shadow"] is True
    assert r["shadow"] is False
    assert called["auto_build"] == 0
    assert rec["k"].get("source") == "guard"
    assert rec["k"].get("plan_id") == "tp9" and rec["k"].get("day") == "2026-12-28"
    assert rec["k"].get("stop_loss") == 9.5 and rec["k"].get("target") == 11.0
    assert "组合风控护栏拦截" in rec["k"].get("note", "")


def test_open_shadow_source_guard_and_filter():
    from app import t_trade_exec as TX

    pid = "test_guard_shadow_plan"
    try:
        sh = TX.open_shadow("600001", "测试", 10.0, 300, plan_id=pid,
                            stop_loss=9.5, target=11.0, day="2026-12-20",
                            note="组合风控护栏拦截｜测试", source="guard")
        assert sh and sh["id"].startswith("gsh|")
        assert sh["block_source"] == "guard"
        assert TX.shadow_positions(500, source="guard")
        assert all(x["block_source"] == "guard"
                   for x in TX.shadow_positions(500, source="guard"))
        assert not any(x["plan_id"] == pid
                       for x in TX.shadow_positions(500, source="manual"))
        # 平仓链路与手动影子同一条：target/stop 照常平
        c = TX.close_shadow_by_plan(pid, 11.0, "target")
        assert c and round(c["pnl_pct"], 2) == 10.0
    finally:
        db.execute(f"DELETE FROM {TX._T_MANUAL_SHADOW_TABLE} WHERE plan_id=%s", (pid,))


def test_guard_shadow_summary(monkeypatch):
    from app import t_sim_review as SR
    rows = [
        {"code": "600001", "shares": 300, "open_price": 10.0, "status": "closed",
         "close_price": 10.5, "close_date": "2026-12-30", "open_date": "2026-12-28",
         "close_reason": "target", "pnl": 150.0, "pnl_pct": 5.0},
        {"code": "600002", "shares": 300, "open_price": 10.0, "status": "holding",
         "open_date": "2026-12-29", "pnl": None, "pnl_pct": None},
    ]
    monkeypatch.setattr(SR.db, "fetch", lambda sql, params=None: rows)
    r = SR._guard_shadow_summary()
    assert r["n"] == 2 and r["n_closed"] == 1 and r["open_n"] == 1
    assert r["open_cost"] == 3000.0
    assert r["win"] == 1 and r["win_rate"] == 100.0
    assert r["net_pnl"] < r["pnl"]  # 扣费
    # 空表安全
    monkeypatch.setattr(SR.db, "fetch", lambda sql, params=None: [])
    e = SR._guard_shadow_summary()
    assert e["n"] == 0 and e["n_closed"] == 0 and e["ci_net"]["ci_low"] is None


# ── 止损宽度影子 A/B ─────────────────────────────────────────────────────────
def test_stop_width_shadow_calc_three_widths():
    pos = [_pos()]
    plans = {"tp1": {"buy_price": 10.0, "stop_loss": 9.5, "target": 11.0}}
    # 开仓日 12-01（高价/低价都不参与，T+1）
    # 12-02 low 9.4：0.5×ATR stop 9.5 被扫；0.75 stop 9.25 / 1.0 stop 9.0 未破
    # 12-03 high 11.1：0.75/1.0 到目标 11.0
    bars = _bars([
        ("2026-12-01", 10.0, 10.2, 9.0, 10.0),
        ("2026-12-02", 9.8, 9.9, 9.4, 9.6),
        ("2026-12-03", 10.5, 11.1, 10.2, 11.0),
    ])
    r = TS.stop_width_shadow_calc(pos, plans, bars)
    v = r["variants"]
    assert set(v) == {"0.5", "0.75", "1"}
    assert v["0.5"]["stop_n"] == 1 and v["0.5"]["target_n"] == 0
    assert v["0.75"]["target_n"] == 1 and v["0.75"]["stop_n"] == 0
    assert v["1"]["target_n"] == 1 and v["1"]["stop_n"] == 0
    # 0.75 比 0.5 多赚：delta > 0；变盘记录 stop→target
    assert v["0.75"]["delta_avg_net_pct"] > 0
    assert v["0.75"]["transitions"].get("stop_to_target") == 1
    # 实际基线（原表止损）与实际净收益一致
    assert r["baseline_actual"]["n"] == 1
    assert r["reconstruct_check"]["reason_mismatch_n"] == 0


def test_stop_width_gap_and_tie_and_open():
    # 跳空低开：次日 open 8.9 <= 所有止损 ⇒ 按开盘价 8.9 成交
    bars = _bars([("2026-12-01", 10.0, 10.1, 9.9, 10.0),
                  ("2026-12-02", 8.9, 9.1, 8.8, 9.0)])
    r = TS.stop_width_shadow_calc([_pos()],
                                  {"tp1": {"buy_price": 10.0, "stop_loss": 9.5, "target": 11.0}},
                                  bars)
    for k in ("0.5", "0.75", "1"):
        assert r["variants"][k]["stop_n"] == 1
        ex = r["items"][0]["variants"][k]["exit_price"]
        assert abs(ex - 8.9) < 1e-6
    # 同根同时触及止损与目标 ⇒ 保守按止损 + tie 标记
    bars2 = _bars([("2026-12-01", 10.0, 10.1, 9.9, 10.0),
                   ("2026-12-02", 10.0, 11.2, 9.2, 10.8)])
    r2 = TS.stop_width_shadow_calc([_pos()],
                                   {"tp1": {"buy_price": 10.0, "stop_loss": 9.5, "target": 11.0}},
                                   bars2)
    assert r2["variants"]["0.5"]["stop_n"] == 1
    assert r2["items"][0]["variants"]["0.5"]["tie"] is True
    # 从未触及边界 ⇒ status=open，按最后收盘计浮盈（不丢弃）
    bars3 = _bars([("2026-12-01", 10.0, 10.1, 9.9, 10.0),
                   ("2026-12-02", 10.0, 10.2, 9.8, 10.1)])
    r3 = TS.stop_width_shadow_calc([_pos()],
                                   {"tp1": {"buy_price": 10.0, "stop_loss": 9.5, "target": 11.0}},
                                   bars3)
    assert r3["variants"]["0.5"]["open_n"] == 1
    assert r3["items"][0]["variants"]["0.5"]["status"] == "open"
    assert r3["items"][0]["variants"]["0.5"]["net_pct"] > 0


def test_stop_width_shadow_skips_missing_plan():
    r = TS.stop_width_shadow_calc([_pos(plan_id="nope")], {}, {})
    assert r["variants"] == {} or r["skipped"] == 1
    assert r["skipped"] == 1
