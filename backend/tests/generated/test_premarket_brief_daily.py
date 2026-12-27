# -*- coding: utf-8 -*-
"""盘前研判逐日留档（premarket_brief_daily）+ 调度器自动循环注册（2026-12-27）。"""
from app import premarket_brief as PB
from app.database import db


def _clear():
    PB._ensure_daily_table()
    db.execute("DELETE FROM premarket_brief_daily WHERE date IN (%s,%s,%s)",
               ("2026-12-01", "2026-12-02", "2026-12-03"))


def test_save_load_list_daily(monkeypatch):
    _clear()
    monkeypatch.setattr(PB, "build", lambda day=None, refresh=False: {
        "trade_day": day,
        "verdict": {"bias": "偏多", "confidence": "中", "score": 3.0,
                    "validation": {"action": "keep", "ic": 0.42},
                    "reasons": ["A50 +0.5%"]}})
    r = PB.save_daily("2026-12-01")
    assert r["ok"] and r["bias"] == "偏多" and r["validation_action"] == "keep"
    r2 = PB.save_daily("2026-12-02")
    assert r2["ok"]
    got = PB.load_daily("2026-12-01")
    assert got["date"] == "2026-12-01" and got["verdict"]["bias"] == "偏多"
    assert PB.load_daily()["date"] == "2026-12-02"
    rows = PB.list_daily(10)
    assert rows and rows[0]["date"] == "2026-12-02"
    assert "validation_action" in rows[0] and "verdict_json" not in rows[0]

    # build 失败/无 verdict ⇒ 不写行（缺失 ≠ 中性）
    monkeypatch.setattr(PB, "build", lambda day=None, refresh=False: {"verdict": {}})
    bad = PB.save_daily("2026-12-03")
    assert bad["ok"] is False
    assert PB.load_daily("2026-12-03") == {}
    _clear()


def test_premarket_brief_loop_registered_and_window_valid():
    from app.flash import scheduler as S
    assert S.PREMARKET_BRIEF_WINDOW == (535, 570)
    bad = [b for b in S._validate_windows() if b[0] == "PREMARKET_BRIEF_WINDOW"]
    assert bad == []
    assert callable(getattr(S, "premarket_brief_loop", None))
