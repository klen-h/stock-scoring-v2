# -*- coding: utf-8 -*-
"""外围休市/静态旧数据判定（2026-12-26，用户："外围市场25日是休盘的，拿到的是旧数据"）。

锁三条纪律：
  1. 欧美休市日（圣诞/周末）必须判 closed 并给醒目静态数据声明；
  2. 普通交易日不误判；
  3. 只标注、不改数值、不填 0。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app import macro


def test_us_market_closed_christmas():
    r = macro.us_market_closed("2026-12-25")
    assert r["closed"] is True and "圣诞" in r["reason"]


def test_us_market_closed_observed():
    # 2027-12-25 是周六 → 观察日 12-24 周五休市
    assert macro.us_market_closed("2027-12-24")["closed"] is True
    assert macro.us_market_closed("2026-12-24")["closed"] is False   # 平安夜半日市，仍开市


def test_us_market_closed_weekend():
    assert macro.us_market_closed("2026-12-26") == {
        "day": "2026-12-26", "closed": True, "reason": "周末"}


def test_us_market_open_normal_day():
    r = macro.us_market_closed("2026-12-22")
    assert r["closed"] is False and r["reason"] == ""


def test_us_market_unrecorded_year_fails_open():
    # 未录入年份只判周末，不编造假日
    assert macro.us_market_closed("2099-12-25")["closed"] is False   # 2099-12-25 周五
    assert macro.us_market_closed("2099-12-26")["closed"] is True    # 周六


def test_external_stale_note():
    note = macro.external_stale_note("2026-12-25")
    assert "休市" in note and "静态" in note and "并非今日" in note
    assert "严禁" in note
    assert macro.external_stale_note("2026-12-22") == ""


def test_format_macro_snapshot_injects_stale_note(monkeypatch):
    """复盘 prompt 顶部必须出现静态数据声明（休市日），开市日不得出现。"""
    from app.flash import llm as fllm
    monkeypatch.setattr(fllm, "get_trend_context", lambda *a, **k: "")
    panel = {"brent": {"price": 87.91, "prev_close": 88.45, "change_pct": -0.61,
                       "high": 88.0, "low": 87.5, "time": "2026-12-25 03:00:00"}}
    monkeypatch.setattr(macro, "us_market_closed", lambda day=None: {
        "day": str(day or "2026-12-25"), "closed": True, "reason": "圣诞节"})
    # format_macro_snapshot 调 external_stale_note → 内部调用 us_market_closed
    txt = fllm.format_macro_snapshot(panel, [])
    assert txt.startswith("⚠️【外围休市·静态旧数据】")
    assert "圣诞节" in txt
    assert "87.91" in txt          # 数值保留，不填 0、不抹掉


def test_build_diagnosis_prompt_injects_stale_note_and_clock(monkeypatch):
    """快讯诊断流 prompt：休市日顶部注入静态数据声明，且 clock_desc 不误报盘中。"""
    from app.flash import llm as fllm, rules
    monkeypatch.setattr(macro, "us_market_closed", lambda day=None: {
        "day": str(day or "2026-12-25"), "closed": True, "reason": "圣诞节"})
    # 模拟"周末白天 13:02"：is_a_stock_trading 看时刻为 True，但 is_trading_day=False
    monkeypatch.setattr(fllm, "_format_prev_narrative", lambda: "")
    monkeypatch.setattr(fllm, "_internal_context", lambda: "")
    monkeypatch.setattr(fllm, "_calendar_context", lambda n: "")
    monkeypatch.setattr(fllm, "_format_holdings_for_llm", lambda *a, **k: "")
    quality = {
        "data_quality": "充足", "missing_items": [], "activated_steps": [],
        "aborted_steps": [], "overall_confidence": "高",
        "market_clock": {"beijing_time": "13:02", "is_trading_day": False,
                         "is_a_stock_trading": True, "is_hstech_extended": False,
                         "is_nikkei_trading": True, "is_us_trading": False,
                         "is_asia_equity_closed": False},
    }
    prompt = fllm.build_diagnosis_prompt([], {}, [], quality, "")
    assert "⚠️【数据时效声明】" in prompt
    assert "圣诞节" in prompt and "并非今日" in prompt
    assert "A股休市·静态旧数据" in prompt            # 周末 A 股也休市
    assert "A股/港股盘中，ETF实时数据可用" not in prompt  # 不误报盘中
    assert "已收盘或处于休市日" in prompt


def test_build_diagnosis_prompt_open_day_no_stale_note(monkeypatch):
    """开市交易日：不注入静态数据声明，clock_desc 正常报盘中。"""
    from app.flash import llm as fllm
    monkeypatch.setattr(macro, "us_market_closed", lambda day=None: {
        "day": str(day or "2026-12-22"), "closed": False, "reason": ""})
    monkeypatch.setattr(fllm, "_format_prev_narrative", lambda: "")
    monkeypatch.setattr(fllm, "_internal_context", lambda: "")
    monkeypatch.setattr(fllm, "_calendar_context", lambda n: "")
    monkeypatch.setattr(fllm, "_format_holdings_for_llm", lambda *a, **k: "")
    quality = {
        "data_quality": "充足", "missing_items": [], "activated_steps": [],
        "aborted_steps": [], "overall_confidence": "高",
        "market_clock": {"beijing_time": "10:30", "is_trading_day": True,
                         "is_a_stock_trading": True, "is_hstech_extended": False,
                         "is_nikkei_trading": True, "is_us_trading": False,
                         "is_asia_equity_closed": False},
    }
    prompt = fllm.build_diagnosis_prompt([], {}, [], quality, "")
    assert "⚠️【数据时效声明】" not in prompt
    assert "A股/港股盘中，ETF实时数据可用" in prompt
