# -*- coding: utf-8 -*-
"""建仓个股盯盘通道（2026-12-26，用户："建仓个股买点与当前涨跌…加入个股盯盘首 tab，
分时图加已发生买卖做T点位标识"）。

锁三条契约：
  1. built_targets 取 t_sim_positions holding + 买点 buy_price/buy_date/shares，名额独立；
  2. built_trade_points 复用 t_trade_exec.timeline 唯一口径并下发买卖方向 side；
  3. status 下发 built 通道，extras 带 trade_points。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app import watch_radar as wr


@pytest.fixture(autouse=True)
def _ready(monkeypatch):
    monkeypatch.setattr(wr, "_READY", True)
    yield


def test_built_targets_parses_holding(monkeypatch):
    rows = [
        {"code": "600155", "name": "华创云信", "shares": 300,
         "open_price": 4.69, "cost": 4.69, "open_date": "2026-12-25", "created_at": "x"},
        {"code": "000989", "name": "九芝堂", "shares": 300,
         "open_price": None, "cost": 8.17, "open_date": "2026-12-24", "created_at": "x"},
    ]
    monkeypatch.setattr(wr.db, "fetch", lambda sql, ps=(): rows)
    got = wr.built_targets()
    assert len(got) == 2
    assert got[0]["code"] == "600155" and got[0]["buy_price"] == 4.69
    assert got[0]["buy_date"] == "2026-12-25" and got[0]["shares"] == 300
    assert got[0]["source"] == "built"
    # open_price 缺失回退 cost
    assert got[1]["buy_price"] == 8.17


def test_built_targets_empty_on_db_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(wr.db, "fetch", boom)
    assert wr.built_targets() == []


def test_built_trade_points_side_and_filter(monkeypatch):
    tl = {"events": [
        {"ts": "2026-12-25 09:30:33", "code": "600155", "price": 4.69,
         "kind": "sim_open", "label": "模拟建仓", "shares": 300, "pnl": None, "ref": ""},
        {"ts": "2026-12-25 13:40:18", "code": "600155", "price": 4.79,
         "kind": "t_open", "label": "做T开仓", "shares": 100, "pnl": None, "ref": "long_t"},
        {"ts": "2026-12-25 14:50:32", "code": "600155", "price": 4.82,
         "kind": "t_close", "label": "做T平仓", "shares": 100, "pnl": 3.0, "ref": "long_t"},
        {"ts": "2026-12-25 09:31:00", "code": "999999", "price": 10.0,
         "kind": "sim_open", "label": "模拟建仓", "shares": 100, "pnl": None, "ref": ""},
    ]}
    from app import t_trade_exec as te
    monkeypatch.setattr(te, "timeline", lambda **k: tl)
    got = wr.built_trade_points(["600155"])
    pts = got["600155"]
    assert len(pts) == 3
    assert "999999" not in got
    assert pts[0]["side"] == "buy"        # sim_open 建仓 = 买
    assert pts[1]["side"] == "buy"        # 正T开仓 = 买
    assert pts[2]["side"] == "sell"       # 正T平仓 = 卖
    assert pts[2]["pnl"] == 3.0


def test_status_includes_built(monkeypatch):
    monkeypatch.setattr(wr, "_STATUS_CACHE", {"ts": 0.0, "key": "", "data": None})
    monkeypatch.setattr(wr, "list_targets", lambda: [])
    monkeypatch.setattr(wr, "_rotation_rows", lambda d: [])
    monkeypatch.setattr(wr, "_news_rows", lambda d: [])
    monkeypatch.setattr(wr, "_pattern_rows", lambda: [])
    monkeypatch.setattr(wr, "built_targets", lambda: [
        {"code": "600155", "name": "华创云信", "buy_price": 4.69,
         "buy_date": "2026-12-25", "shares": 300, "source": "built"}])
    monkeypatch.setattr(wr, "get_levels_batch", lambda codes, d: {})
    monkeypatch.setattr(wr, "position_guide", lambda codes: None)
    monkeypatch.setattr(wr.db, "fetch", lambda sql, ps=(): [])
    st = wr.status("2026-12-25")
    assert st["built"]["n"] == 1
    assert st["built"]["targets"][0]["buy_price"] == 4.69
