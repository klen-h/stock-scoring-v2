# -*- coding: utf-8 -*-
"""★ 2026-12-27（P0）：建仓计划绩效复核看板 + 组合风控护栏 + 周快照 + 预登记台账。"""
from app import t_sim_review as SR
from app.database import db


def _closed(code, open_date, close_date, shares, cost, close_price,
            reason="target", pnl=None, pnl_pct=None):
    if pnl is None:
        pnl = round((close_price - cost) * shares, 2)
    if pnl_pct is None:
        pnl_pct = round((close_price / cost - 1) * 100, 2)
    return {
        "code": code, "name": code, "shares": shares, "cost": cost,
        "close_price": close_price, "open_date": open_date,
        "close_date": close_date, "close_reason": reason,
        "pnl": pnl, "pnl_pct": pnl_pct, "status": "closed",
        "closed_at": close_date + " 14:00:00", "open_price": cost,
    }


def _holding(code, open_date, shares, cost, price=None):
    return {
        "code": code, "name": code, "shares": shares, "cost": cost,
        "open_date": open_date, "status": "holding", "open_price": cost,
        "price_ref": price,
    }


# ── 纯计算：聚类 CI ────────────────────────────────────────────────────────
def test_cluster_ci_widens_when_same_day_clustered():
    # 同一天 3 笔全赚 + 另一天 2 笔全亏：同日相关 ⇒ 簇 SE > 朴素 SE
    rows = [
        {"open_date": "2026-12-01", "x": 3.0},
        {"open_date": "2026-12-01", "x": 3.2},
        {"open_date": "2026-12-01", "x": 2.8},
        {"open_date": "2026-12-02", "x": -3.0},
        {"open_date": "2026-12-02", "x": -2.8},
    ]
    r = SR._cluster_ci(rows, lambda x: x["x"])
    assert r["n"] == 5 and r["clusters"] == 2
    assert r["se_cluster"] > r["se_naive"]
    assert r["deff"] > 1
    assert r["ci_low"] < r["naive_ci_low"] and r["ci_high"] > r["naive_ci_high"]
    # 单一开仓日 ⇒ 退回朴素 SE 并说明
    one = SR._cluster_ci([{"open_date": "2026-12-01", "x": 1.0},
                          {"open_date": "2026-12-01", "x": 2.0}], lambda x: x["x"])
    assert one["clusters"] == 1 and one["se_cluster"] == one["se_naive"]
    assert "单一开仓日" in one["cluster_note"]
    # n<2 安全
    e = SR._cluster_ci([], lambda x: 0.0)
    assert e["n"] == 0 and e["ci_low"] is None


# ── 纯计算：复核看板（切片/费用/集中度/组合）────────────────────────────────
def test_review_calc_slices_and_fees():
    closed = [
        _closed("600001", "2026-11-20", "2026-11-23", 300, 10.0, 10.3, "target"),
        _closed("600002", "2026-12-10", "2026-12-11", 300, 10.0, 9.7, "stop"),
        _closed("600003", "2026-12-29", "2026-12-31", 1000, 10.0, 10.3, "target"),
        # 同日第二笔（测试集中度）
        _closed("600004", "2026-12-29", "2026-12-30", 1000, 10.0, 10.2, "target"),
    ]
    holding = [_holding("600005", "2026-12-29", 2000, 10.0, 10.1)]
    regimes = [{"date": "2026-11-01", "state": "defensive"},
               {"date": "2026-12-15", "state": "neutral"}]
    r = SR._review_calc(closed, holding, regimes, "2026-12-31")
    assert r["closed"]["n"] == 4
    # 净期望 < 毛期望（扣费）
    assert r["closed"]["avg_net_pct"] < r["closed"]["avg_pct"]
    assert r["closed"]["fee"] > 0
    assert r["ci"]["net"]["clusters"] == 3
    # 切片
    assert r["slices"]["by_oos"]["pre_oos"]["n"] == 2
    assert r["slices"]["by_oos"]["oos"]["n"] == 2
    assert r["slices"]["by_scale"]["small_300"]["n"] == 2
    assert r["slices"]["by_scale"]["large_gt300"]["n"] == 2
    assert r["slices"]["by_rule"]["v1_space_ratio"]["n"] == 1
    assert r["slices"]["by_rule"]["v2_ratio_space_flow"]["n"] == 1
    assert r["slices"]["by_rule"]["v3_big_position"]["n"] == 2
    assert r["slices"]["by_month"]["2026-11"]["n"] == 1
    assert r["slices"]["by_month"]["2026-12"]["n"] == 3
    assert r["slices"]["by_regime"]["defensive"]["n"] == 2
    assert r["slices"]["by_regime"]["neutral"]["n"] == 2
    # 集中度：3 个开仓日，12-29 有 2 笔
    assert r["concentration"]["open_days"] == 3
    assert r["concentration"]["max_same_day"] == 2
    assert r["concentration"]["top_days"][0] == {"date": "2026-12-29", "n": 2}
    # 组合：持有 1 只、成本 20000
    assert r["portfolio"]["n_holding"] == 1
    assert r["portfolio"]["holding_cost"] == 20000.0
    assert r["oos_n"] == 2


def test_review_calc_empty_safe():
    r = SR._review_calc([], [], [], "2026-12-31")
    assert r["closed"]["n"] == 0 and r["closed"]["avg_net_pct"] == 0
    assert r["portfolio"]["n_holding"] == 0
    assert r["guard"]["allow_new"] is True


# ── 组合风控护栏 ────────────────────────────────────────────────────────────
def test_guard_blocks_holdings_exposure_drawdown(monkeypatch):
    base = {"n_holding": 2, "holding_cost": 10000.0, "max_single_weight_pct": 50.0,
            "cur_dd_pct": 0.0, "cur_dd_yuan": 0.0, "peak_net": 0.0,
            "cur_dd_giveback_pct": 0.0}
    monkeypatch.setattr(SR, "MAX_HOLDINGS", 2)
    g = SR._guard_from_port(base)
    assert not g["allow_new"] and "持仓数" in g["blocked_reasons"][0]

    monkeypatch.setattr(SR, "MAX_HOLDINGS", 5)
    monkeypatch.setattr(SR, "MAX_EXPOSURE", 10000.0)
    g = SR._guard_from_port(base)
    assert not g["allow_new"] and "总敞口" in g["blocked_reasons"][0]

    monkeypatch.setattr(SR, "MAX_EXPOSURE", 0)
    monkeypatch.setattr(SR, "MAX_DRAWDOWN_PCT", 2.0)
    p = dict(base, cur_dd_pct=2.5)
    g = SR._guard_from_port(p)
    assert not g["allow_new"] and "回撤" in g["blocked_reasons"][0]

    p = dict(base, cur_dd_pct=0.0, peak_net=1000.0, cur_dd_giveback_pct=35.0)
    monkeypatch.setattr(SR, "MAX_DD_GIVEBACK_PCT", 30.0)
    g = SR._guard_from_port(p)
    assert not g["allow_new"] and "利润回吐" in g["blocked_reasons"][0]

    # 全放行
    p = dict(base, cur_dd_pct=0.1, peak_net=1000.0, cur_dd_giveback_pct=5.0)
    assert SR._guard_from_port(p)["allow_new"] is True


def test_allow_new_single_weight_only_when_existing(monkeypatch):
    monkeypatch.setattr(SR, "MAX_HOLDINGS", 10)
    monkeypatch.setattr(SR, "MAX_EXPOSURE", 0)
    monkeypatch.setattr(SR, "MAX_DRAWDOWN_PCT", 0)
    monkeypatch.setattr(SR, "MAX_DD_GIVEBACK_PCT", 0)
    monkeypatch.setattr(SR, "MAX_SINGLE_WEIGHT", 0.25)
    # 第一笔没有存量仓 ⇒ 不因"100% 权重"被误杀
    first = {"n_holding": 0, "holding_cost": 0.0, "max_single_weight_pct": 0.0,
             "cur_dd_pct": 0.0, "cur_dd_yuan": 0.0, "peak_net": 0.0,
             "cur_dd_giveback_pct": 0.0}
    assert SR._allow_new_from(first, 20000.0)["allowed"] is True
    # 已有 9000 存量，新仓 4000 ⇒ 占新总敞口 30.8% > 25% ⇒ 拦
    port = dict(first, n_holding=1, holding_cost=9000.0)
    r = SR._allow_new_from(port, 4000.0)
    assert not r["allowed"] and "单只上限" in r["reasons"][0]
    # 新仓 1000 ⇒ 1000/10000 = 10% ⇒ 放行
    assert SR._allow_new_from(port, 1000.0)["allowed"] is True


# ── 预登记台账：到期判定 ────────────────────────────────────────────────────
def test_exp_progress_go_kill_inconclusive():
    metrics = {"n": 10, "avg_net_pct": 1.2,
               "ci_net": {"ci_low": 0.3}, "win_rate": 65.0}
    base = {"exp_id": "e1", "name": "x", "metric": "net_expectation",
            "target_value": 1.0, "min_n": 5, "deadline": "2027-01-31",
            "scope": "oos", "status": "open"}
    # 未到期 ⇒ 进行中
    p = SR._exp_progress(base, metrics, "2027-01-15")
    assert p["status"] == "open" and p["days_left"] == 16
    assert p["progress"]["achieved"] is True
    # 到期达标 ⇒ go
    assert SR._exp_progress(base, metrics, "2027-02-01")["status"] == "go"
    # 到期未达标 ⇒ kill
    bad = dict(base, target_value=2.0)
    assert SR._exp_progress(bad, metrics, "2027-02-01")["status"] == "kill"
    # 到期样本不足 ⇒ inconclusive
    few = dict(base, min_n=20)
    assert SR._exp_progress(few, metrics, "2027-02-01")["status"] == "inconclusive"
    # cluster_ci_low 指标
    ci = dict(base, metric="cluster_ci_low", target_value=0.0)
    assert SR._exp_progress(ci, metrics, "2027-02-01")["status"] == "go"


def _clear_exp_weekly():
    SR.ensure_tables()
    db.execute("DELETE FROM t_sim_experiments")
    db.execute("DELETE FROM t_sim_perf_weekly")


def test_register_and_evaluate_experiments(monkeypatch):
    _clear_exp_weekly()
    assert SR.register_experiment({"name": "", "target_value": 1})["ok"] is False
    assert SR.register_experiment({"name": "x", "metric": "bogus",
                                   "target_value": 1})["ok"] is False
    assert SR.register_experiment({"name": "x", "target_value": 1,
                                   "min_n": 0})["ok"] is False
    assert SR.register_experiment({"name": "x", "target_value": 1,
                                   "deadline": "bad"})["ok"] is False
    r = SR.register_experiment({
        "name": "止损宽度 0.75ATR", "variable": "stop_atr_mult",
        "metric": "net_expectation", "target_value": 1.0,
        "min_n": 2, "deadline": "2026-12-31"})
    assert r["ok"] and r["experiment"]["exp_id"].startswith("exp_")

    rows = [
        _closed("600001", "2026-12-29", "2026-12-30", 1000, 10.0, 10.3),
        _closed("600002", "2026-12-29", "2026-12-31", 1000, 10.0, 10.4),
    ]
    monkeypatch.setattr(SR, "_load_sim_rows", lambda: rows)
    # 未到期不判定
    assert SR.evaluate_experiments("2026-12-30")["decided"] == []
    # 到期：净期望 > 1.0 且 n=2 ⇒ go 并落库
    res = SR.evaluate_experiments("2026-12-31")
    assert len(res["decided"]) == 1 and res["decided"][0]["status"] == "go"
    row = db.fetch_one("SELECT * FROM t_sim_experiments WHERE exp_id=%s",
                       (res["decided"][0]["exp_id"],))
    assert row["status"] == "go" and row["decided_at"]
    # 已判定的不再重复判定
    assert SR.evaluate_experiments("2027-01-01")["decided"] == []


# ── 周快照：每周一条 + 幂等 ────────────────────────────────────────────────
def test_record_weekly_idempotent(monkeypatch):
    _clear_exp_weekly()
    rows = [
        _closed("600001", "2026-12-28", "2026-12-29", 1000, 10.0, 10.3),
        _holding("600002", "2026-12-29", 1000, 10.0),
    ]
    monkeypatch.setattr(SR, "_load_sim_rows", lambda: rows)
    monkeypatch.setattr(SR, "_load_regimes", lambda: [])
    monkeypatch.setattr(SR, "_base_perf_and_holding",
                        lambda: ({"hold_days": {"avg": 1.0}}, {"n": 1}))
    r1 = SR.record_weekly("2026-12-29")
    assert r1["saved"] is True and r1["week_end"] == "2027-01-03"
    # 同周再写 ⇒ 跳过
    r2 = SR.record_weekly("2026-12-30")
    assert r2["saved"] is False and "本周已有快照" in r2["skipped"]
    row = db.fetch_one("SELECT * FROM t_sim_perf_weekly WHERE week_end=%s",
                       ("2027-01-03",))
    assert row["n_closed"] == 1 and row["n_oos"] == 1 and row["n_holding"] == 1
    assert row["holding_cost"] == 10000.0
    # force 覆盖
    r3 = SR.record_weekly("2026-12-31", force=True)
    assert r3["saved"] is True
