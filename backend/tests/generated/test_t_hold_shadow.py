# -*- coding: utf-8 -*-
"""★ 2026-12-26（用户：「按你建议来」→ 把 14:50 强平改成可配 + 先在影子口径里跑）：
- `_t_hold_shadow_calc`：「做T 单改持 N 天」影子计算纯函数单测；
- `T_HOLD_DAYS` 解析（默认 0 现行）；`_t_trade_tick` 隔夜持有模式。"""


def test_parse_hold_days():
    from app import t_trade

    assert t_trade._parse_hold_days("0") == 0
    assert t_trade._parse_hold_days("") == 0
    assert t_trade._parse_hold_days("1") == 1
    assert t_trade._parse_hold_days("3") == 3
    assert t_trade._parse_hold_days("abc") == 0
    assert t_trade._parse_hold_days("-2") == 0
    assert t_trade._parse_hold_days("99") == 10        # 封顶 10


def test_t_hold_shadow_calc():
    from app import t_trade_exec as TX

    trades = [
        {"trade_date": "2026-12-01", "code": "000001", "name": "测试", "direction": "long_t",
         "open_price": 10.0, "open_shares": 100, "pnl_net": -5.0},
        {"trade_date": "2026-12-01", "code": "000002", "name": "测试2", "direction": "long_t",
         "open_price": 20.0, "open_shares": 100, "pnl_net": 10.0},
        {"trade_date": "2026-12-03", "code": "000001", "name": "末日单", "direction": "long_t",
         "open_price": 10.0, "open_shares": 100, "pnl_net": -2.0},   # 无后续 N 日数据
    ]
    dates = ["2026-11-28", "2026-12-01", "2026-12-02", "2026-12-03"]
    bars = {("000001", "2026-12-02"): 10.5, ("000001", "2026-12-03"): 9.5,
            ("000002", "2026-12-02"): 20.5, ("000002", "2026-12-03"): 21.0}
    r = TX._t_hold_shadow_calc(trades, dates, bars, hold_days=(1, 2))
    assert r["baseline"]["n"] == 3 and r["baseline"]["net"] == 3.0
    s1 = r["stats"]["1"]
    assert s1["n"] == 2 and s1["win"] == 2          # 两只次日都涨
    assert 60 < s1["net"] < 100                     # 毛利 100 − 费用 ≈ 78
    s2 = r["stats"]["2"]
    assert s2["n"] == 2 and s2["win"] == 1          # 000001 跌到 9.5；000002 涨到 21
    assert 0 < s2["net"] < 60
    # 没有后续数据的末日单只进 baseline，不进 items
    assert len(r["items"]) == 2
    assert all(x["trade_date"] == "2026-12-01" for x in r["items"])


def test_t_trade_tick_hold_days_closes_on_due_day(monkeypatch):
    """T_HOLD_DAYS=1：隔夜单不走跨日残留清理；次日 09:40 不平、14:55 持有到期平仓。"""
    from datetime import datetime
    from app.flash import scheduler
    from app.flash import wechat

    monkeypatch.setattr(wechat, "notify", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_t_live_price", lambda code: 10.0)

    closed = []
    stale_called = {"n": 0}

    class FakeTX:
        @staticmethod
        def stale_open_trades(day):
            stale_called["n"] += 1
            return []

        @staticmethod
        def open_trades(day):
            return []

        @staticmethod
        def all_open_trades():
            return [{"id": "t_old", "code": "000001", "name": "测试",
                     "trade_date": "2026-12-25", "direction": "long_t"}]

        @staticmethod
        def plan_for_trading(code, day=None):
            return {}

        @staticmethod
        def trading_days_held(trade_date, day):
            return 1

        @staticmethod
        def close_trade(tid, price, status="closed", note=""):
            closed.append((tid, status, note))
            return {"pnl": 1.0, "pnl_pct": 0.1}

        @staticmethod
        def manual_buy_blocked(day):
            return False

    class FakeTT:
        T_CASH_ASSUMED = 50000
        T_HOLD_DAYS = 1

        @staticmethod
        def open_window_ok(t_min):
            return False

        @staticmethod
        def check_trigger(plan, price, open_side=None):
            return None

    # 09:40（未到 14:50）：持有到期但还没到尾盘 ⇒ 不平；且不走跨日残留清理
    scheduler._t_trade_tick(FakeTT, FakeTX, {}, datetime(2026, 12, 28, 9, 40), 580)
    assert closed == []
    assert stale_called["n"] == 0
    # 14:55：持有 1 个交易日到期 ⇒ 平仓
    scheduler._t_trade_tick(FakeTT, FakeTX, {}, datetime(2026, 12, 28, 14, 55), 895)
    assert len(closed) == 1
    tid, st, note = closed[0]
    assert tid == "t_old" and st == "closed" and "持有 1 个交易日到期" in note
