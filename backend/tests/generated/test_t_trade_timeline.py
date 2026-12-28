# -*- coding: utf-8 -*-
"""★ 2026-12-28：交易总览「做对了没有」默认回放日（开盘日=今天，否则最近交易日）。"""
from unittest.mock import patch

from app import t_trade_exec as TX


def _call(monkeypatch, is_open: bool, today: str):
    from app.flash import rules as FR
    from datetime import datetime

    monkeypatch.setattr(
        FR, "beijing_now",
        lambda: datetime.strptime(today + " 13:02:13", "%Y-%m-%d %H:%M:%S"))
    monkeypatch.setattr(FR, "is_trading_day", lambda dt=None: is_open)
    with patch.object(TX, "ensure_tables"), \
         patch.object(TX.db, "fetch", return_value=[]), \
         patch.object(TX.db, "fetch_one", return_value={"d": "2026-12-25"}):
        return TX.timeline(limit=1)


def test_timeline_default_day_on_trading_day(monkeypatch):
    r = _call(monkeypatch, True, "2026-12-28")
    assert r["today"] == "2026-12-28"
    assert r["is_trading_day"] is True
    assert r["latest_day"] == "2026-12-25"      # 盘中日批未写，滞后
    assert r["default_day"] == "2026-12-28"     # 开盘日默认今天


def test_timeline_default_day_on_closed_day(monkeypatch):
    r = _call(monkeypatch, False, "2026-12-27")
    assert r["is_trading_day"] is False
    assert r["latest_day"] == "2026-12-25"
    assert r["default_day"] == "2026-12-25"     # 非交易日回退最近交易日
