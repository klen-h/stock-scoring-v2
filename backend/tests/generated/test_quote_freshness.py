# -*- coding: utf-8 -*-
"""`quote_freshness` 回归：「行情缓存**日内**停更」必须能被识别出来。

背景（2026-12-13 查明）：
  原巡检（`scheduler.stock_cache_refresh_loop`）只比 **日期**
  （`_cache["data_date"]` vs 期望交易日）⇒ 只要没跨日，**同一天内冻结数小时也不告警**。
  实测 2026-11-27：8 个采样点 `data_as_of` 全卡在 `09:37`，`up/down` 恒定，
  而 `data_date` 一直是 11-27 ⇒ 巡检通过、零告警；E2 就在冻结宽度上判了一次。

口径（写死，别混）：
  · **交易日盘中** ⇒ 比"分钟年龄"（> QUOTE_STALE_MIN 即停更）
  · **盘后**（交易日 15:00 后）⇒ 比"是否已更新到当日收盘"
  两者的判据不同：收盘后分钟年龄必然持续增长，用它判停更会天天误报。
"""
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.routers import market as M

_BJ = timezone(timedelta(hours=8))


def _bj(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=_BJ)


def _setup(monkeypatch, now, age_min=2.0, is_open=True, is_td=True):
    """装缓存 + 交易状态。`age_min` = 数据年龄（分钟），以**打桩的 now** 为基准。

    ⚠️ 不能用 `time.time() - age*60`：`now` 是假日期（2026-11-27），
    而真实时钟是别的日期 ⇒ `data_ts` 与 `now` 不同日，测出来的"停更"是测试自身造的。
    """
    ts = now.timestamp() - age_min * 60.0
    monkeypatch.setattr(M, "_cache", {"stocks": {"000001": {}}, "data_ts": ts,
                                      "data_date": now.strftime("%Y-%m-%d"),
                                      "from_snapshot": False})
    monkeypatch.setattr("app.flash.rules.beijing_now", lambda: now, raising=False)
    monkeypatch.setattr("app.flash.rules.get_china_market_status",
                        lambda: {"is_open": is_open}, raising=False)
    monkeypatch.setattr("app.flash.rules.is_trading_day",
                        lambda _d=None: is_td, raising=False)
    return ts


# ── 盘中：比分钟年龄 ────────────────────────────────────────────────────────

def test_intraday_fresh_is_not_stale(monkeypatch):
    _setup(monkeypatch, _bj(2026, 11, 27, 10, 30), age_min=2.0)
    fr = M.quote_freshness()
    assert fr["stale"] is False
    assert fr["age_min"] == pytest.approx(2.0, abs=0.2)


def test_intraday_frozen_is_stale(monkeypatch):
    """11-27 的形态：10:30 时数据还停在 09:37 ⇒ 年龄 53 分钟 ⇒ 停更。"""
    _setup(monkeypatch, _bj(2026, 11, 27, 10, 30), age_min=53.0)
    fr = M.quote_freshness()
    assert fr["stale"] is True
    assert "盘中数据年龄" in fr["reason"]


def test_intraday_threshold_boundary(monkeypatch):
    _setup(monkeypatch, _bj(2026, 11, 27, 10, 30), age_min=M.QUOTE_STALE_MIN + 1)
    assert M.quote_freshness()["stale"] is True
    _setup(monkeypatch, _bj(2026, 11, 27, 10, 30), age_min=1.0)
    assert M.quote_freshness()["stale"] is False


# ── 盘后：比"是否已更新到当日收盘" ──────────────────────────────────────────

def test_after_close_with_intraday_freeze_is_stale(monkeypatch):
    """收盘 3 小时后，数据仍停在 09:37 ⇒ 停更（这才是 11-27 晚上 E2 的真实处境）。"""
    _setup(monkeypatch, _bj(2026, 11, 27, 18, 0), age_min=503.0, is_open=False)
    fr = M.quote_freshness()
    assert fr["stale"] is True
    assert "收盘未更新" in fr["reason"] or "未拿到当日数据" in fr["reason"]


def test_after_close_with_close_data_is_not_stale(monkeypatch):
    """收盘后年龄很大是**正常**的（数据停在 15:00），不能误判为停更。"""
    _setup(monkeypatch, _bj(2026, 11, 27, 22, 0), age_min=420.0, is_open=False)
    fr = M.quote_freshness()
    assert fr["stale"] is False


def test_after_close_with_previous_day_data_is_stale(monkeypatch):
    _setup(monkeypatch, _bj(2026, 11, 30, 20, 0), age_min=3 * 1440.0, is_open=False)
    fr = M.quote_freshness()
    assert fr["stale"] is True


def test_non_trading_day_is_not_judged(monkeypatch):
    _setup(monkeypatch, _bj(2026, 11, 28, 20, 0), age_min=60.0,
           is_open=False, is_td=False)
    assert M.quote_freshness()["stale"] is False


# ── 边界 ────────────────────────────────────────────────────────────────────

def test_empty_cache_is_not_stale(monkeypatch):
    """缓存为空 ⇒ 不可判定，不能报"停更"（否则重启瞬间就误报）。"""
    monkeypatch.setattr(M, "_cache", {})
    assert M.quote_freshness()["stale"] is False


def test_workbench_judge_treats_stale_quotes_as_no_score():
    """`workbench_scan._judge()` 必须把停更档判为"不计分"，否则会污染 8 档统计。"""
    from app.workbench_scan import _judge
    score, worth, reasons, bias, verdict = _judge(
        {"quotes_stale": True, "quotes_freshness_note": "盘中数据年龄 53 分钟"}, {})
    assert score == 0 and worth is False and verdict == "none"
    assert reasons[0]["tag"] == "stale"
    assert "停更" in reasons[0]["text"]
