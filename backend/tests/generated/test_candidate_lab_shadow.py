# -*- coding: utf-8 -*-
"""P1 影子台账（冻结判据 / 每日收益重建）纯函数回归。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import candidate_lab_shadow as sh


def _good():
    return {"n": 60, "n_days": 20, "avg_ret": 0.8, "win_rate": 55.0,
            "profit_factor": 1.5, "max_drawdown": 10.0,
            "halves_first": 0.5, "halves_second": 0.9}


def test_baseline_verdict():
    assert sh.verdict_for("all_equal", _good(), {"avg_ret": 0.4}, {"avg_ret": 0.5})[0] == "BASELINE"
    assert sh.verdict_for("random5", _good(), {"avg_ret": 0.4}, {"avg_ret": 0.5})[0] == "BASELINE"


def test_insufficient_sample():
    m = _good()
    m["n_days"] = 5
    assert sh.verdict_for("conf_top5", m, {"avg_ret": 0.4}, {"avg_ret": 0.5})[0] == "INSUFFICIENT"
    m = _good()
    m["n"] = 59
    assert sh.verdict_for("conf_top5", m, {"avg_ret": 0.4}, {"avg_ret": 0.5})[0] == "INSUFFICIENT"


def test_kill_and_go_and_downgrade():
    ok = dict(all_eq={"avg_ret": 0.4}, rnd={"avg_ret": 0.5})
    bad = _good()
    bad["avg_ret"] = -0.1
    assert sh.verdict_for("conf_top5", bad, ok["all_eq"], ok["rnd"])[0] == "KILL"
    assert sh.verdict_for("conf_top5", _good(), ok["all_eq"], ok["rnd"])[0] == "GO"
    mid = _good()
    mid["avg_ret"] = 0.3                       # 跑输全买基准
    assert sh.verdict_for("conf_top5", mid, ok["all_eq"], ok["rnd"])[0] == "DOWNGRADE"


def test_go_requires_both_halves_positive():
    m = _good()
    m["halves_second"] = -0.1
    v, why = sh.verdict_for("conf_top5", m, {"avg_ret": 0.4}, {"avg_ret": 0.5})
    assert v == "DOWNGRADE" and "前后两段" in why


def test_halves():
    rows = [{"date": "2026-01-05", "ret_pct": 1.0},
            {"date": "2026-01-06", "ret_pct": 2.0},
            {"date": "2026-01-07", "ret_pct": 3.0},
            {"date": "2026-01-08", "ret_pct": 5.0}]
    a, b = sh._halves(rows)
    assert a == 1.5 and b == 4.0


def test_daily_from_filled_matches_unified_entry_exit():
    cal = ["2026-01-05", "2026-01-06", "2026-01-07"]
    rows = [{"status": "filled", "code": "600001",
             "entry_date": "2026-01-06", "exit_date": "2026-01-07",
             "entry_price": 10.0, "ret_pct": 1.0}]
    prices = {"600001": {
        "2026-01-06": {"open": 10.0, "close": 10.5},
        "2026-01-07": {"open": 10.6, "close": 11.0},
    }}
    daily = sh._daily_from_filled(rows, prices, cal)
    assert sorted(daily) == ["2026-01-06", "2026-01-07"]
    assert abs(daily["2026-01-06"][0] - 5.0) < 0.01
    raw_exit = (11.0 / 10.5 - 1) * 100
    net_exit = ((1 + raw_exit / 100) * (1 - sh.lab._TOTAL_COST) - 1) * 100
    assert abs(daily["2026-01-07"][0] - net_exit) < 0.01


def test_criteria_frozen():
    c = sh.CRITERIA
    assert c["forward_start"] == sh.FORWARD_START
    assert c["min_signal_days"] == 20 and c["min_trades"] == 60
    assert c["go"]["beat"] == ["all_equal", "random5"]
    assert c["go"]["both_halves_positive"] is True
