# -*- coding: utf-8 -*-
"""E2 进决策链 = **宽基择时**（`PLAN_E2_DECISION_CHAIN` v1.0，2026-12-13）。

本文件锁的是**边界**，不是收益率：
  · E2 未触发 ⇒ 不产出条目（前端不该渲染空块）
  · E2 触发 ⇒ 只给宽基标的，且**不给仓位百分比**、**不设止损**
  · 台账 code 允许 `sh000852` 这种带前缀的指数形态，且 E2 的持有期是 **T+20**
    （若有人把 `_HOLDS_EXTRA` 抄成 T+1/3/5，E2 的收益会被记到错误窗口上）

⚠️ 这些断言都很"硬"是有原因的：E2 的证据**只在宽基口径上成立**
   （中证1000 +2.46pp / P=0.0012），把它挪去背书个股就换了口径 ——
   同日 `PLAN_REGIME_E2_RELEASE` 已证明"防御态个股加半仓"的功效只有 20%。
"""
from app import pick_signals as ps
from app.trader_brief import _wide_base_advice


def _hit():
    return _wide_base_advice({"e2_policy_surge": True, "up_ratio": 0.9665,
                              "limit_up": 458})


def test_inactive_returns_empty():
    assert _wide_base_advice({}) == {}
    assert _wide_base_advice({"e2_policy_surge": False, "available": True}) == {}
    assert _wide_base_advice(None) == {}


def test_active_gives_wide_base_only():
    r = _hit()
    assert r["active"] is True
    # 主标的是中证1000ETF（证据最强的一档），影子跟踪走指数
    assert r["primary"]["etf"] == "512100"
    assert r["primary"]["index_code"] == "sh000852"
    assert r["primary"]["net_edge_pp"] == 2.46
    # ★ 只解禁宽基：文案必须写明个股仍禁
    assert "个股" in r["scope"] and "不变" in r["scope"]
    # ★ 不给仓位百分比、不设止损（止损实测负贡献 −0.22pp）
    assert "止损" in r["stop_rule"] and "不设" in r["stop_rule"]
    assert "仓位" not in r["action"]
    # 实盘样本不足时必须自我披露
    assert isinstance(r["live_n"], int)
    if r["live_n"] < 5:
        assert "尚未复核" in r["review"]


def test_targets_ordered_and_mapped():
    r = _hit()
    etfs = [t["etf"] for t in r["targets"]]
    assert etfs[0] == "512100"          # 主标的排第一
    assert len(etfs) == len(set(etfs))  # 不重复
    # 每个都必须是**指数**代码（本地没有 ETF 价格，见 PLAN §3）
    for t in r["targets"]:
        assert t["index_code"].startswith(("sh", "sz"))


def test_ledger_supports_index_code_and_t20():
    assert "e2_wide_base" in ps.SOURCES
    assert ps._HOLDS_EXTRA.get("e2_wide_base") == (20,)
    # 个股（6 位）与指数（sh/sz + 6 位）都要接受；畸形串要拒绝
    for ok in ("600062", "sh000852", "sz159915"):
        assert ps._CODE_RE.match(ok), ok
    for bad in ("sh12345", "abc", "sh0008521", ""):
        assert not ps._CODE_RE.match(bad), bad
