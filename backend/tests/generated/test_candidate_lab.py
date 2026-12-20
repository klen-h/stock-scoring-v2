# -*- coding: utf-8 -*-
"""候选策略对比实验室（P0）纯函数回归。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import candidate_lab as lab


def _cand(code, conf=None, name=""):
    return {"code": code, "name": name or code, "confidence": conf, "strategies": ["s"]}


def test_select_codes_confidence_top():
    cands = [_cand("000001", 1), _cand("000002", 3), _cand("000003", None),
             _cand("000004", 2)]
    strat = {"mode": "field", "field": "confidence"}
    assert lab.select_codes(strat, cands, {}, "2026-12-18", 2) == ["000002", "000004"]


def test_select_codes_score_none_last():
    cands = [_cand("000001", 3), _cand("000002", 1), _cand("000003", 2)]
    facts = {("2026-12-18", "000001"): {"score_total": None},
             ("2026-12-18", "000002"): {"score_total": 80.0},
             ("2026-12-18", "000003"): {"score_total": 90.0}}
    strat = {"mode": "field", "field": "score_total"}
    assert lab.select_codes(strat, cands, facts, "2026-12-18", 3) == [
        "000003", "000002", "000001"]


def test_select_codes_industry_diversify():
    cands = [_cand("000001", 5), _cand("000002", 4), _cand("000003", 3), _cand("000004", 2)]
    facts = {("2026-12-18", "000001"): {"industry": "银行"},
             ("2026-12-18", "000002"): {"industry": "银行"},
             ("2026-12-18", "000003"): {"industry": "地产"},
             ("2026-12-18", "000004"): {"industry": "地产"}}
    assert lab.select_codes({"mode": "div"}, cands, facts, "2026-12-18", 3) == [
        "000001", "000003"]


def test_simulate_unified_entry_exit_and_cost():
    cal = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]
    days = {"2026-01-05": [_cand("600001", 3)]}
    prices = {"600001": {
        "2026-01-05": {"open": 10.0, "close": 10.2},
        "2026-01-06": {"open": 10.1, "close": 10.5},
        "2026-01-07": {"open": 10.5, "close": 10.6},
        "2026-01-08": {"open": 10.6, "close": 10.8},
        "2026-01-09": {"open": 10.8, "close": 11.0},
    }}
    sim = lab.simulate_strategy(days, prices, cal, {}, {"mode": "all"}, hold_days=3)
    assert len(sim["trades"]) == 1
    t = sim["trades"][0]
    assert t["entry_date"] == "2026-01-06" and t["exit_date"] == "2026-01-08"
    expect = ((10.8 / 10.1) * (1 - lab._TOTAL_COST) - 1) * 100
    assert abs(t["ret"] - round(expect, 2)) < 0.02


def test_simulate_gap_filter_skips():
    cal = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]
    days = {"2026-01-05": [_cand("600001", 3)]}
    prices = {"600001": {
        "2026-01-05": {"open": 10.0, "close": 10.0},
        "2026-01-06": {"open": 10.8, "close": 10.9},   # +8% 高开
        "2026-01-07": {"open": 10.9, "close": 11.0},
        "2026-01-08": {"open": 11.0, "close": 11.1},
    }}
    sim = lab.simulate_strategy(days, prices, cal, {}, {"mode": "all", "gap_filter": 0.03},
                                hold_days=2)
    assert sim["trades"] == [] and sim["skipped"]["gap"] == 1


def test_trade_stats_and_equity_drawdown():
    ts = lab.trade_stats([{"ret": 1.0}, {"ret": -1.0}, {"ret": 2.0}, {"ret": -0.5}])
    assert ts["n"] == 4 and ts["win_rate"] == 50.0
    assert ts["profit_factor"] == 2.0 and ts["max_win"] == 2.0 and ts["max_loss"] == -1.0
    cal = ["2026-01-05", "2026-01-06", "2026-01-07"]
    daily = {"2026-01-05": [1.0], "2026-01-06": [-2.0], "2026-01-07": [0.5]}
    es = lab.equity_stats(daily, cal, "2026-01-05", "2026-01-07")
    assert abs(es["total_return"] - (-0.53)) < 0.01
    assert abs(es["max_drawdown"] - 1.98) < 0.05
