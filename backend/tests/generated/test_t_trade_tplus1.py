# -*- coding: utf-8 -*-
"""T+1：底仓是今天建的 ⇒ 今天不可卖 ⇒ 不能做T（2026-12-15 用户报障）。

实测违规：601096 宏盛华源
  09:30:04 自动建模拟底仓 300 股 → 09:38:38 正T 买入 100 股 → 14:50:32 卖出 100 股
  当天买的 300 股当天卖不掉 ⇒ 这笔 +2 元不可能实现。
根因：调度器用 `holdings()` 的**总股数**当底仓，没区分"今日建仓/今日买入不可卖"。
修复：`sellable_shares()` 返回可卖底仓（今日新建 ⇒ 0；否则 底仓 − 今日买入）。
"""
from app import t_trade_exec as TX


def test_sellable_zero_when_base_opened_today():
    """模拟底仓今天建的 ⇒ 今日不可卖 ⇒ 0（违规案例 601096）。"""
    holds = {"601096": {"shares": 300, "sim": True, "open_date": "2026-12-15"}}
    assert TX.sellable_shares("601096", "2026-12-15", holds=holds) == 0


def test_sellable_zero_for_real_holding_opened_today():
    holds = {"002701": {"shares": 5000, "sim": False, "open_date": "2026-12-15"}}
    assert TX.sellable_shares("002701", "2026-12-15", holds=holds) == 0


def test_sellable_old_base_is_full(monkeypatch):
    monkeypatch.setattr(TX, "today_bought", lambda code, day=None: 0.0)
    holds = {"600000": {"shares": 300, "sim": True, "open_date": "2026-12-11"}}
    assert TX.sellable_shares("600000", "2026-12-15", holds=holds) == 300


def test_sellable_deducts_today_bought(monkeypatch):
    monkeypatch.setattr(TX, "today_bought", lambda code, day=None: 100.0)
    holds = {"600000": {"shares": 300, "sim": True, "open_date": "2026-12-11"}}
    assert TX.sellable_shares("600000", "2026-12-15", holds=holds) == 200


def test_sellable_no_holding():
    assert TX.sellable_shares("000001", "2026-12-15", holds={}) == 0
