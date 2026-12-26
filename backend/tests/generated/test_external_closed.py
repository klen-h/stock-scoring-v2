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
