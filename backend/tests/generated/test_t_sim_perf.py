# -*- coding: utf-8 -*-
"""★ 2026-12-26（用户：「把模拟底仓这套绩效统计（胜率/盈亏比/持有期/target vs stop）
做成页面卡片」）：`_sim_perf_calc` 纯计算单测。"""


def test_sim_perf_calc_basic():
    from app import t_trade_exec as TX

    rows = [
        # 2 笔 target（持有 1 天 / 5 天），2 笔 stop（持有 2 天 / 1 天）
        {"open_date": "2026-12-01", "close_date": "2026-12-02", "close_reason": "target",
         "pnl": 60.0, "pnl_pct": 2.0, "shares": 300, "cost": 10.0, "close_price": 10.2},
        {"open_date": "2026-12-01", "close_date": "2026-12-06", "close_reason": "target",
         "pnl": 180.0, "pnl_pct": 4.0, "shares": 300, "cost": 10.0, "close_price": 10.4},
        {"open_date": "2026-12-01", "close_date": "2026-12-03", "close_reason": "stop",
         "pnl": -90.0, "pnl_pct": -3.0, "shares": 300, "cost": 10.0, "close_price": 9.7},
        {"open_date": "2026-12-01", "close_date": "2026-12-02", "close_reason": "stop",
         "pnl": -30.0, "pnl_pct": -1.0, "shares": 300, "cost": 10.0, "close_price": 9.9},
    ]
    r = TX._sim_perf_calc(rows)
    assert r["n"] == 4 and r["win"] == 2 and r["win_rate"] == 50.0
    assert r["pnl"] == 120.0 and r["avg_pnl"] == 30.0
    assert r["avg_pct"] == 0.5 and r["median_pct"] == 0.5
    assert r["avg_win"] == 120.0 and r["avg_loss"] == -60.0
    assert r["pl_ratio"] == 2.0
    assert r["hold_days"]["one_day"] == 2
    assert r["hold_days"]["two_three"] == 1
    assert r["hold_days"]["four_plus"] == 1
    assert r["hold_days"]["median"] == 1.5
    assert r["by_reason"]["target"]["n"] == 2 and r["by_reason"]["stop"]["n"] == 2
    assert r["by_reason"]["target"]["avg_days"] == 3.0       # (1+5)/2
    assert r["by_reason"]["stop"]["avg_days"] == 1.5         # (2+1)/2
    assert r["fee"] > 0 and round(r["pnl"] - r["fee"], 2) == r["pnl_net"]
    # 空列表安全
    e = TX._sim_perf_calc([])
    assert e["n"] == 0 and e["by_reason"] == {} and e["pl_ratio"] == 0.0
