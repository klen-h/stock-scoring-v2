# -*- coding: utf-8 -*-
"""买入入口（ready==3）应用高开>3%放弃 + TopN 过滤（2026-12-22）。

⚠️ 不连 PostgreSQL；纯函数级 monkeypatch 隔离取数，验证口径与 fail-open。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app.routers import scoring as sc  # noqa: E402


def _stub(monkeypatch, items, stocks):
    monkeypatch.setattr(sc, "_gate_watch_from_snapshot",
                        lambda: {"data_date": "2099-01-12", "source": "snapshot",
                                 "regime": "neutral", "items": items})
    from app import tencent
    monkeypatch.setattr(tencent, "get_stocks_batch_cached", lambda codes: stocks)
    monkeypatch.setattr(sc, "_GATE_WATCH", {"ts": 0.0, "val": None})


def test_gap_filter_and_topn(monkeypatch):
    items = [
        {"code": "990101", "name": "平开", "ready": 3, "flow5_amt": 10},
        {"code": "990102", "name": "高开5%", "ready": 3, "flow5_amt": 20},
        {"code": "990103", "name": "高开2%", "ready": 3, "flow5_amt": 5},
        {"code": "990104", "name": "低开", "ready": 3, "flow5_amt": 1},
        {"code": "990105", "name": "仅2条件", "ready": 2, "flow5_amt": 99},
    ]
    stocks = {
        "990101": {"open": 10.0, "prev_close": 10.0, "price": 10.1},
        "990102": {"open": 10.5, "prev_close": 10.0, "price": 10.6},  # +5% 剔除
        "990103": {"open": 10.2, "prev_close": 10.0, "price": 10.3},  # +2% 保留
        "990104": {"open": 9.8, "prev_close": 10.0, "price": 9.9},    # -2% 保留
    }
    _stub(monkeypatch, items, stocks)
    r = sc.gate_watch_entry(top=10, gap_pct=3.0)
    assert r["ok"] and r["ready3"] == 4
    assert r["n_drop_gap"] == 1 and r["n_no_price"] == 0
    codes = [x["code"] for x in r["items"]]
    assert codes == ["990101", "990103", "990104"]

    # TopN 截断（按 flow5_amt 降序）
    r2 = sc.gate_watch_entry(top=2, gap_pct=3.0)
    assert [x["code"] for x in r2["items"]] == ["990101", "990103"]


def test_no_price_fail_open(monkeypatch):
    items = [{"code": "990101", "name": "甲", "ready": 3, "flow5_amt": 10},
             {"code": "990102", "name": "乙", "ready": 3, "flow5_amt": 5}]
    _stub(monkeypatch, items, {})   # 缓存空（收盘后/本地）
    r = sc.gate_watch_entry(top=20, gap_pct=3.0)
    assert r["ok"] and r["n_drop_gap"] == 0 and r["n_no_price"] == 2
    assert len(r["items"]) == 2
    assert all(x["gap_ok"] is None and x["gap_pct"] is None for x in r["items"])
