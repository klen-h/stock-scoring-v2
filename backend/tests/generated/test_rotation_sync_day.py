# -*- coding: utf-8 -*-
"""候选池「↻ 同步当日候选」的**数据日**口径（2026-12-13 修复）。

回归的是这个真 bug：日批传 `latest_completed_trading_day()`（12-11，20 只候选 / 9 高置信），
但前端按钮不传 day ⇒ 原实现用 `datetime.now()`（周日 12-13）⇒ 题材库无数据 ⇒ **空池**。
用户看到的"补跑得到空的"不是没有候选，是**把自然日当成了数据日**。

★ 这里只测日期解析，不测 DB 写入（写入是幂等的既有逻辑）。
"""
from app.watch_radar import _resolve_rotation_day


def _patch_day(monkeypatch, completed, topic_latest):
    import app.flash.rules as rules
    import app.topic_rotation as tr

    monkeypatch.setattr(rules, "latest_completed_trading_day", lambda: completed)
    # tr.latest_day(plate_type, n) —— 用 *args/**kwargs 吃掉调用方参数
    monkeypatch.setattr(tr, "latest_day", lambda *a, **k: topic_latest)


def test_default_uses_completed_trading_day_not_now(monkeypatch):
    _patch_day(monkeypatch, "2026-12-11", "2026-12-11")
    assert _resolve_rotation_day(None) == "2026-12-11"


def test_weekend_request_falls_back_to_last_trading_day(monkeypatch):
    _patch_day(monkeypatch, "2026-12-11", "2026-12-11")
    # 前端按钮不传 day；即便显式传了休市日，也要回退（API 调用方同样受益）
    assert _resolve_rotation_day("2026-12-13") == "2026-12-11"


def test_older_explicit_day_is_respected(monkeypatch):
    _patch_day(monkeypatch, "2026-12-11", "2026-12-11")
    # 显式历史日不能被"更新"到最新日 —— 那会静默改变调用方意图
    assert _resolve_rotation_day("2026-11-27") == "2026-11-27"


def test_topic_not_landed_yet_falls_back_again(monkeypatch):
    # 交易日当天日批尚未跑：题材库最新日还停在昨天
    _patch_day(monkeypatch, "2026-12-11", "2026-12-10")
    assert _resolve_rotation_day(None) == "2026-12-10"
