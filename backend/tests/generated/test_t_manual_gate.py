# -*- coding: utf-8 -*-
"""★ 2026-12-26（用户：「或者你加一个按钮…盘前大利空主观上会禁止买入，
你同时保留我的动作和现在的交易逻辑，作为对照」）：
手动「今日禁止买入」按日闸（t_manual_gate）+ 对照影子（t_manual_shadow）单测。"""
from app.database import db


def test_manual_gate_roundtrip_is_per_day():
    """按日开关：开/关持久化；**别的日期不受影响**（次日自动失效）。"""
    from app import t_trade_exec as TX

    d = "2099-01-02"
    try:
        r = TX.manual_gate_set(True, note="test 大利空", day=d)
        assert r["block_buy"] is True and r["note"] == "test 大利空"
        assert TX.manual_buy_blocked(d) is True
        assert TX.manual_buy_blocked("2099-01-03") is False
        r2 = TX.manual_gate_set(False, day=d)
        assert r2["block_buy"] is False
        assert TX.manual_buy_blocked(d) is False
    finally:
        TX.manual_gate_set(False, day=d)


def test_shadow_roundtrip_and_t1():
    """对照影子：开→平记账；幂等；不进 holdings()；今日开当日不平（T+1 同口径）。"""
    from app import t_trade_exec as TX

    pid, pid2 = "test_shadow_plan_A", "test_shadow_plan_B"
    try:
        sh = TX.open_shadow("000001", "测试", 10.0, 600, plan_id=pid,
                            stop_loss=9.5, target=11.0, day="2026-12-20")
        assert sh and sh["status"] == "holding" and sh["shares"] == 600
        # 幂等：同 plan/同一天重复记 → 返回已有行
        assert TX.open_shadow("000001", "测试", 10.0, 600, plan_id=pid,
                              day="2026-12-20")["id"] == sh["id"]
        # 影子是独立对照账本，不进模拟底仓 holdings()
        assert "000001" not in TX.sim_holdings()
        c = TX.close_shadow_by_plan(pid, 11.0, "target")
        assert c and round(c["pnl"], 2) == 600.0 and round(c["pnl_pct"], 2) == 10.0
        assert TX.close_shadow_by_plan(pid, 11.0, "target") is None   # 已平 → 不再重复记账
        # 今日开 → 当日不平（T+1）
        TX.open_shadow("000002", "测试2", 10.0, 300, plan_id=pid2, day=TX._today())
        c2 = TX.close_shadow_by_plan(pid2, 11.0, "target")
        assert c2 and c2.get("skipped") is True
    finally:
        for x in TX.shadow_positions(500):
            if str(x.get("plan_id")) in (pid, pid2):
                db.execute(f"DELETE FROM {TX._T_MANUAL_SHADOW_TABLE} WHERE id=%s",
                           (str(x["id"]),))


def test_plan_auto_build_manual_gate_records_shadow(monkeypatch):
    """手动闸开启：`_plan_auto_build` 不建模拟底仓，改记对照影子（同价/同股数/同计划）。"""
    from app.flash import scheduler
    from app import t_trade_exec as TX

    rec = {}
    called = {"auto_build": 0}
    monkeypatch.setattr(scheduler, "_t_manual_buy_blocked", lambda day: True)
    monkeypatch.setattr(TX, "load_plan", lambda code, day=None: {"ratio": 0.333333})
    monkeypatch.setattr(TX, "open_shadow",
                        lambda *a, **k: rec.update({"a": a, "k": k}) or {"id": "msh|x"})
    monkeypatch.setattr(TX, "auto_build",
                        lambda *a, **k: called.__setitem__("auto_build", called["auto_build"] + 1))

    p = {"id": "tp1", "code": "000001", "name": "测试", "buy_price": 10.0,
         "stop_loss": 9.5, "target": 11.0, "plan_type": "t_build"}
    r = scheduler._plan_auto_build(p, 10.0, "2026-12-28")
    assert r.get("shadow") is True and r.get("built") is False
    assert called["auto_build"] == 0          # 没建真模拟底仓
    assert rec["a"][0] == "000001" and rec["a"][2] == 10.0
    assert rec["k"].get("plan_id") == "tp1" and rec["k"].get("day") == "2026-12-28"
    assert rec["k"].get("stop_loss") == 9.5 and rec["k"].get("target") == 11.0


def test_t_trade_tick_manual_gate_blocks_new_open(monkeypatch):
    """手动闸开启：做T ② 开新分支直接返回（不调 list_plans）。"""
    from datetime import datetime
    from app.flash import scheduler
    from app.flash import wechat

    monkeypatch.setattr(wechat, "notify", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_t_live_price", lambda code: 10.0)
    monkeypatch.setattr(scheduler, "_t_trade_watch_codes", lambda: {"000001"})
    monkeypatch.setattr(scheduler, "_t_index_chg", lambda code="sh000300": None)

    called = {"plans": 0}

    class FakeTX:
        @staticmethod
        def stale_open_trades(day):
            return []

        @staticmethod
        def open_trades(day):
            return []

        @staticmethod
        def manual_buy_blocked(day):
            return True

        @staticmethod
        def list_plans(feasible_only=True):
            called["plans"] += 1
            return []

        @staticmethod
        def holdings():
            return {}

    class FakeTT:
        T_CASH_ASSUMED = 50000

        @staticmethod
        def open_window_ok(t_min):
            return True

    scheduler._t_trade_tick(FakeTT, FakeTX, {}, datetime(2026, 12, 28, 9, 40), 580)
    assert called["plans"] == 0
