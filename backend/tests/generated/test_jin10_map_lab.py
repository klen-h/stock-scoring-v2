# -*- coding: utf-8 -*-
"""消息映射股策略研究：纯函数测试（过滤/选股/裁决/参数冻结）。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import jin10_map_lab as lab  # noqa: E402


def _bars():
    return {
        "2026-12-04": {"date": "2026-12-04", "open": 10.0, "high": 10.2, "low": 9.9,
                       "close": 10.0, "volume": 1000},
        "2026-12-07": {"date": "2026-12-07", "open": 10.2, "high": 10.5, "low": 10.1,
                       "close": 10.4, "volume": 2000},
    }


def test_tradable_reason():
    b = _bars()
    assert lab.tradable_reason(b, "浦发银行", "2026-12-07", "2026-12-04") == ""
    assert lab.tradable_reason(b, "浦发银行", "2026-12-08", "2026-12-07") == "no_bar"
    assert lab.tradable_reason({}, "浦发银行", "2026-12-07", None) == "no_bar"
    assert lab.tradable_reason(b, "ST 某股", "2026-12-07", "2026-12-04") == "st"
    # 停牌
    paused = {"2026-12-07": {"open": 10, "high": 10, "low": 10, "close": 10, "volume": 0}}
    assert lab.tradable_reason(paused, "正常股", "2026-12-07", None) == "paused"
    # 一字涨停买不进
    lim = {
        "2026-12-04": {"close": 10.0, "volume": 1},
        "2026-12-07": {"open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "volume": 1},
    }
    assert lab.tradable_reason(lim, "正常股", "2026-12-07", "2026-12-04") == "limit_up_open"


def test_select_codes_modes():
    valid = ["600001", "600002", "600003", "600004", "600005", "600006"]
    items = {"600001": {"theme_idx": 0, "industry": "银行"},
             "600002": {"theme_idx": 1, "industry": "航运"},
             "600003": {"theme_idx": 0, "industry": "银行"},
             "600004": {"theme_idx": 1, "industry": "港口"},
             "600005": {"theme_idx": 1, "industry": "航运"},
             "600006": {"theme_idx": 0, "industry": "港口"}}
    facts = {"600001": {"flow": 1.0, "score": 70, "industry": "银行"},
             "600002": {"flow": 5.0, "score": 60, "industry": "航运"},
             "600003": {"flow": 3.0, "score": None, "industry": "银行"},
             "600004": {"flow": 4.0, "score": 90, "industry": "港口"},
             "600005": {"flow": 2.0, "score": 80, "industry": "航运"},
             "600006": {"flow": None, "score": 80, "industry": "港口"}}
    assert lab.select_codes({"base": "all"}, "D", items, valid, facts) == valid
    assert lab.select_codes({"base": "theme_first"}, "D", items, valid, facts) == [
        "600001", "600003", "600006"]
    assert lab.select_codes({"base": "flow"}, "D", items, valid, facts) == [
        "600002", "600004", "600003", "600005", "600001"]
    assert lab.select_codes({"base": "score"}, "D", items, valid, facts) == [
        "600004", "600005", "600006", "600001", "600002"]
    # 行业分散：航运取最高 flow(600002)，银行取 600003，港口取 600004
    out = lab.select_codes({"base": "flow_div"}, "D", items, valid, facts)
    assert out[:3] == ["600002", "600004", "600003"] and len(out) == 3
    # 无行业分散的随机：确定且不同 seed 不同
    r1 = lab.select_codes({"base": "random", "seed": 1}, "D", items, valid, facts)
    r1b = lab.select_codes({"base": "random", "seed": 1}, "D", items, valid, facts)
    r2 = lab.select_codes({"base": "random", "seed": 2}, "D", items, valid, facts)
    assert r1 == r1b and len(r1) == 5 and r1 != r2


def test_gap_and_wilson():
    assert lab.gap_exceeded(10.4, 10.0, 0.03) is True
    assert lab.gap_exceeded(10.2, 10.0, 0.03) is False
    assert lab.gap_exceeded(10.2, 0, 0.03) is False
    lo, hi = lab.wilson_ci(19, 35)
    assert 30 < lo < 40 and 65 < hi < 75


def test_screen_and_mapped_verdicts():
    v, _ = lab.screen_verdict(10, 60.0, 1.0, 2.0)
    assert v == "INSUFFICIENT"
    v, _ = lab.screen_verdict(40, 52.0, 0.5, 1.5)
    assert v == "FAIL"
    v, _ = lab.screen_verdict(40, 56.0, -0.1, 1.5)
    assert v == "FAIL"
    v, _ = lab.screen_verdict(40, 56.0, 0.5, 1.2)
    assert v == "PASS"
    assert lab.screen_verdict(40, 60.0, 1.0, 2.0, baseline=True)[0] == "BASELINE"

    all_eq = {"win_rate": 40.0}
    rnd = {"win_rate": 43.0}
    base = {"n": 35, "n_days": 7, "win_rate": 54.3, "profit_factor": 1.48, "avg_ret": 0.42}
    assert lab.mapped_verdict("flow_top5", base, all_eq, rnd)[0] == "NEAR"
    good = dict(base, win_rate=56.0, profit_factor=1.3, avg_ret=0.5)
    assert lab.mapped_verdict("flow_top5", good, all_eq, rnd)[0] == "PASS"
    bad = dict(base, avg_ret=-0.1)
    assert lab.mapped_verdict("flow_top5", bad, all_eq, rnd)[0] == "KILL"
    few = dict(base, n=20, n_days=4)
    assert lab.mapped_verdict("flow_top5", few, all_eq, rnd)[0] == "INSUFFICIENT"
    assert lab.mapped_verdict("all_equal", base, all_eq, rnd)[0] == "BASELINE"


def test_frozen_params():
    assert lab.FORWARD_START == "2026-12-07" and lab.END == "2026-12-18"
    assert lab.HOLD_PRIMARY == 1 and tuple(lab.HOLDS) == (1, 3, 5)
    assert abs(lab.COST_TOTAL_PCT - 0.3) < 1e-6
    assert lab.SCREEN_MIN_TRADES == 30 and lab.SCREEN_MIN_WIN == 55.0
    assert lab.MAPPED_MIN_TRADES == 30 and lab.MAPPED_MIN_DAYS == 6
    keys = [s["key"] for s in lab.MAPPED_STRATEGIES]
    assert "flow_top5" in keys and "all_equal" in keys and "random5" in keys
    assert len(keys) == len(set(keys))
