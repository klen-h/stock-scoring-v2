# -*- coding: utf-8 -*-
"""持仓天数必须按**交易日**算（2026-12-15 用户报障：周五买入、周一被当"持有3日"）。

原 `paper_trading._hold_days()` 用 `(e - f).days` 自然日 ⇒ 周末照计。
修复后 `_count_trading_days()` 从买入日次日起数交易日；`_hold_days()` 走交易日历。
本文件锁住跨周末/跨节假日口径，防止改回自然日。
"""
from datetime import datetime

from app.strategies import paper_trading as pt


def _weekday_only(d):
    return d.weekday() < 5


def _between(a, b):
    """闭区间节假日的假日历（用来验节假日也被跳过）。"""
    def f(d):
        ds = d.strftime("%Y-%m-%d")
        return d.weekday() < 5 and not (a <= ds <= b)
    return f


def test_friday_to_monday_is_one_trading_day():
    f = datetime(2026, 12, 11)     # 周五
    e = datetime(2026, 12, 14)     # 周一（自然日差 3）
    assert pt._count_trading_days(f, e, _weekday_only) == 1


def test_friday_to_wednesday_is_three_trading_days():
    f = datetime(2026, 12, 11)     # 周五
    e = datetime(2026, 12, 16)     # 周三（第 3 个交易日 = 12-16）
    assert pt._count_trading_days(f, e, _weekday_only) == 3


def test_fill_day_not_counted():
    f = datetime(2026, 12, 11)
    assert pt._count_trading_days(f, f, _weekday_only) == 0


def test_holiday_also_skipped():
    # 12-14 ~ 12-15 若被日历判休市 ⇒ 周五买入到周三只算 1 个交易日（12-16）
    f, e = datetime(2026, 12, 11), datetime(2026, 12, 16)
    assert pt._count_trading_days(f, e, _between("2026-12-14", "2026-12-15")) == 1


def test_hold_days_uses_trading_calendar(monkeypatch):
    """端到端：_hold_days 必须走 rules.is_trading_day，而不是自然日。"""
    from app.flash import rules as flash_rules

    monkeypatch.setattr(flash_rules, "is_trading_day", _weekday_only)
    assert pt._hold_days("2026-12-11", "2026-12-14") == 1
    assert pt._hold_days("2026-12-11", "2026-12-16") == 3
