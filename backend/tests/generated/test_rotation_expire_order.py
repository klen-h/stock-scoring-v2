# -*- coding: utf-8 -*-
"""候选池到期日 = 信号日**之后**第 3 个交易日（2026-12-15 用户报障 002277 到期 12-20）。

旧实现依赖 backtest_prices 里的未来日期（最新交易日之后还没落库 ⇒ 退回 +6 自然日
= 12-20 周日），且 ds[HOLD-1] 含信号日本身 ⇒ 少一天。现在改走交易日历。
"""
from app.watch_radar import _expire_date


def _weekday_only(d):
    return d.weekday() < 5


def test_expire_is_three_trading_days_after_signal(monkeypatch):
    from app.flash import rules as fr
    monkeypatch.setattr(fr, "is_trading_day", _weekday_only)
    # 12-14（周一）→ 12-15/16/17
    assert _expire_date("2026-12-14") == "2026-12-17"
    # 12-11（周五）→ 12-14/15/16（跨周末，不数周末）
    assert _expire_date("2026-12-11") == "2026-12-16"


def test_expire_skips_weekend(monkeypatch):
    from app.flash import rules as fr
    monkeypatch.setattr(fr, "is_trading_day", _weekday_only)
    # 周五 +3 交易日必须跳过周六日
    assert _expire_date("2026-12-18") == "2026-12-23"


def test_expire_never_falls_back_to_natural_days(monkeypatch):
    """日历异常时用「只跳周末」兜底，不能出现周末日期。"""
    from app.flash import rules as fr

    def boom(_d):
        raise RuntimeError("calendar down")

    monkeypatch.setattr(fr, "is_trading_day", boom)
    out = _expire_date("2026-12-11")
    assert out == "2026-12-16"        # 非周末
