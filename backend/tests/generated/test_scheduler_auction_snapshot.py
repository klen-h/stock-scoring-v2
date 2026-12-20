# -*- coding: utf-8 -*-
"""调度器 `auction_snapshot_loop`（2026-12-20）：09:26~09:29 落「竞价定稿 + 盘前预判」。

为什么要有这个循环：`market_emotion_daily` 的竞价 / 预判此前只靠"有人开着页面"顺带落库 ——
09:10 的 `_snapshot_emotion("premarket")` 被 `_price_date()` 守卫拦下（9:15 前是昨日回放），
等于空转。生产库 55 行里 12-11 竞价为空、12-16 首次访问 09:38。
这里锁住循环本身的行为（窗口 / 交易日门 / 幂等 / 失败重试 / 异常不死）与接线（不被 `_heavy` 关掉）；
落库内容的时刻诚实与数据校验在 `test_market_emotion_daily_guard.py::test_snapshot_auction_*`。

⚠️ 不碰库、不发网络：`store` 与 `snapshot_auction` 全部打桩。
"""
import asyncio
import inspect
from datetime import datetime

import pytest

from app.flash import rules, scheduler
from app.routers import market as mk

D = datetime(2099, 2, 3, 9, 26)              # 周二


class _Stop(Exception):
    pass


def _drive(monkeypatch, clock, results):
    """驱动循环若干轮：`clock[i]` = 第 i 轮醒来的时刻；`results[i]` = 第 i 次 snapshot_auction 的返回。"""
    done, marks, calls = set(), [], []
    state = {"tick": 0, "call": 0}

    def fake_now():
        return clock[min(state["tick"], len(clock) - 1)]

    async def fake_sleep(sec):
        state["tick"] += 1
        if state["tick"] >= len(clock):
            raise _Stop()

    def fake_snapshot():
        i = state["call"]
        state["call"] += 1
        r = results[min(i, len(results) - 1)]
        if isinstance(r, Exception):
            raise r
        calls.append(clock[min(state["tick"], len(clock) - 1)])
        return dict(r)

    monkeypatch.setattr(rules, "beijing_now", fake_now)
    monkeypatch.setattr(scheduler.store, "is_schedule_done",
                        lambda task, date_str=None: task in done)
    monkeypatch.setattr(scheduler.store, "mark_schedule_done",
                        lambda task, date_str=None: (done.add(task), marks.append(task)))
    monkeypatch.setattr(mk, "snapshot_auction", fake_snapshot)
    monkeypatch.setattr(scheduler, "status", dict(scheduler.status))
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        asyncio.run(scheduler.auction_snapshot_loop())
    return calls, marks, scheduler.status


def test_window_is_the_tail_of_auction_write_window():
    lo, hi = scheduler.AUCTION_SNAPSHOT_WINDOW
    assert (lo, hi) == (566, 570)                    # 09:26 ~ 09:29
    assert 9 * 60 + 25 <= lo < hi <= 9 * 60 + 30      # 定稿之后、连续竞价之前
    assert scheduler._validate_windows() == []


def test_records_once_then_marks_done(monkeypatch):
    ok = {"ok": True, "skipped": False, "date": "2099-02-03", "auction_as_of": "2099-02-03 09:26",
          "as_of": "2099-02-03 09:26", "up": "1400", "down": "2800", "verdict": "分歧/常态"}
    calls, marks, st = _drive(monkeypatch,
                              [datetime(2099, 2, 3, 9, 26), datetime(2099, 2, 3, 9, 27),
                               datetime(2099, 2, 3, 9, 28), datetime(2099, 2, 3, 9, 29)],
                              [ok])
    assert [c.strftime("%H:%M") for c in calls] == ["09:26"]       # 标记后不再调用
    assert marks == ["auction_snapshot"] and st.get("last_auction_snapshot")


def test_retries_within_window_when_not_ok(monkeypatch):
    bad = {"ok": False, "error": "竞价：无开盘数据或行情非当日实时"}
    ok = {"ok": True, "skipped": False, "date": "2099-02-03", "auction_as_of": "x", "as_of": "y"}
    calls, marks, st = _drive(monkeypatch,
                              [datetime(2099, 2, 3, 9, 26), datetime(2099, 2, 3, 9, 27),
                               datetime(2099, 2, 3, 9, 28)],
                              [bad, bad, ok])
    assert [c.strftime("%H:%M") for c in calls] == ["09:26", "09:27", "09:28"]
    assert marks == ["auction_snapshot"]                           # 失败的两次都没标记


def test_gives_up_after_window_without_marking(monkeypatch):
    """整窗都没落上 ⇒ 不标记、09:30 后不再补（错过是诚实的缺失，不拿开盘后读数冒充）。"""
    bad = {"ok": False, "error": "行情非当日实时"}
    calls, marks, st = _drive(monkeypatch,
                              [datetime(2099, 2, 3, 9, 27), datetime(2099, 2, 3, 9, 29),
                               datetime(2099, 2, 3, 9, 30), datetime(2099, 2, 3, 9, 31),
                               datetime(2099, 2, 3, 15, 30)],
                              [bad])
    assert [c.strftime("%H:%M") for c in calls] == ["09:27", "09:29"]
    assert marks == [] and "last_auction_snapshot" not in st


def test_only_on_trading_days(monkeypatch):
    import app.trading_calendar as tc
    monkeypatch.setattr(tc, "is_trading_day", lambda d: None)      # 只看手工表
    sat = [datetime(2099, 2, 7, 9, h) for h in (26, 27, 28, 29)]     # 周六
    calls, marks, _st = _drive(monkeypatch, sat, [{"ok": True}])
    assert calls == [] and marks == []
    calls, marks, _st = _drive(monkeypatch,                        # 回放日：`snapshot_auction` 自己拒
                               [datetime(2099, 2, 3, 9, 26), datetime(2099, 2, 3, 9, 27)],
                               [{"ok": False, "error": "行情非当日（休市/回放），不落竞价快照"}])
    assert [c.strftime("%H:%M") for c in calls] == ["09:26", "09:27"] and marks == []


def test_exception_does_not_kill_loop(monkeypatch):
    ok = {"ok": True, "skipped": True, "date": "2099-02-03"}
    calls, marks, _st = _drive(monkeypatch,
                               [datetime(2099, 2, 3, 9, 26), datetime(2099, 2, 3, 9, 27),
                                datetime(2099, 2, 3, 9, 28)],
                               [RuntimeError("boom"), ok])
    assert [c.strftime("%H:%M") for c in calls] == ["09:27"] and marks == ["auction_snapshot"]


def test_wired_outside_heavy():
    body = inspect.getsource(scheduler.start)
    assert "asyncio.create_task(auction_snapshot_loop())," in body
    assert "_heavy(auction_snapshot_loop)" not in body
