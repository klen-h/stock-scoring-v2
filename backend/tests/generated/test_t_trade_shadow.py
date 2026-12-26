# -*- coding: utf-8 -*-
"""做T 底仓影子榜（2026-12-26）：建仓计划文案刷新 + 新旧对照 + 历史重算（只读）。"""
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app import t_trade as TT
from app import t_trade_exec as TX

OLD_TEXT = ("建议买 300 股（约 2850 元），空间 3.88%（0.98×ATR）；"
            "仓位比例 33%，少于 300 股则不足 100 股，做不了 T")


def test_parse_old_expected():
    p = TX._parse_tbuild_expected(OLD_TEXT)
    assert p["shares"] == 300
    assert p["amount"] == 2850
    assert p["space_pct"] == 3.88
    assert p["space_mult"] == 0.98
    assert p["ratio_pct"] == 33


def test_new_expected_text_has_turnover_rule():
    txt = TX._tbuild_expected_text(1900, 9.5, 0.33, 3.88, 0.98)
    assert "单笔 T" in txt and "≥5000" in txt
    p = TX._parse_tbuild_expected(txt)
    assert p["shares"] == 1900
    assert p["ratio_pct"] == 33
    # 1900 × 33% → 600 股 × 9.5 = 5700 ≥ 5000
    assert TT.calc_shares("long_t", 9.5, 1900, 1900 * 9.5, 0.33) == 600


def test_refresh_tbuild_plan_expected_dry_run_and_apply():
    plans = [{
        "id": "tp_1_603511", "code": "603511", "name": "爱慕股份",
        "buy_price": 9.5, "plan_type": "t_build", "status": "waiting",
        "expected": OLD_TEXT,
    }]
    calls = {"exec": [], "upsert": []}

    def fake_exec(sql, params=None):
        calls["exec"].append((sql, params))
        return 1

    def fake_upsert(table, data, conflict_columns=None):
        calls["upsert"].append((table, data))
        return True

    exp_new = max(300, TT.min_base_shares_for_turnover(9.5, 0.33))
    with patch.object(TX, "ensure_tables"), \
         patch.object(TX.db, "fetch", return_value=plans), \
         patch.object(TX.db, "fetch_one", return_value=None), \
         patch.object(TX.db, "execute", side_effect=fake_exec), \
         patch.object(TX.db, "upsert", side_effect=fake_upsert):
        dry = TX.refresh_tbuild_plan_expected(dry_run=True)
        assert dry["candidates"] == 1 and dry["changed"] == 0
        assert dry["items"][0]["old_shares"] == 300
        assert dry["items"][0]["new_shares"] == exp_new
        assert not calls["exec"] and not calls["upsert"]

        res = TX.refresh_tbuild_plan_expected()
        assert res["changed"] == 1
        assert calls["exec"][0][0].startswith("UPDATE user_trade_plans SET expected")
        assert calls["upsert"][0][0] == TX._T_SHADOW_TABLE
        sh = calls["upsert"][0][1]
        assert sh["old_shares"] == 300 and sh["new_shares"] == exp_new
        assert sh["old_expected"] == OLD_TEXT
        assert "单笔 T" in sh["new_expected"]
        # 二次运行：已是新文案（含「单笔 T」且股数一致）⇒ 幂等跳过
        plans[0]["expected"] = sh["new_expected"]
        again = TX.refresh_tbuild_plan_expected()
        assert again["candidates"] == 0 and again["changed"] == 0


def test_refresh_preserves_first_old_snapshot_on_reapply():
    """复核项 6 后二次刷新：`t_base_shadow` 已有首刷记录 ⇒ 保留最初 old_*（300 股/旧文案）。"""
    refreshed_old = TX._tbuild_expected_text(1900, 9.5, 0.33, 3.88, 0.98)
    plans = [{"id": "tp_1_603511", "code": "603511", "name": "爱慕股份",
              "buy_price": 9.5, "plan_type": "t_build", "status": "waiting",
              "expected": refreshed_old}]
    up = []
    with patch.object(TX, "ensure_tables"), \
         patch.object(TX.db, "fetch", return_value=plans), \
         patch.object(TX.db, "fetch_one",
                      return_value={"old_shares": 300, "old_amount": 2850.0,
                                    "old_expected": OLD_TEXT}), \
         patch.object(TX.db, "execute", return_value=1), \
         patch.object(TX.db, "upsert",
                      side_effect=lambda t, d, conflict_columns=None: up.append(d) or True):
        r = TX.refresh_tbuild_plan_expected()
    assert r["changed"] == 1
    assert up[0]["old_shares"] == 300
    assert up[0]["old_expected"] == OLD_TEXT
    assert up[0]["new_shares"] == max(300, TT.min_base_shares_for_turnover(9.5, 0.33))


def test_shadow_board_recompute_readonly():
    plan_rows = [{
        "id": "tp_x", "code": "600790", "name": "轻纺城", "plan_status": "waiting",
        "buy_price": 3.01, "ratio": 0.33, "old_shares": 300, "old_amount": 903.0,
        "new_shares": 5200, "new_amount": 15652.0,
        "old_expected": OLD_TEXT, "new_expected": "新文案",
        "refreshed_at": "2026-12-26 15:40:00",
    }]
    closed_rows = [
        {"code": "600710", "name": "苏美达", "shares": 300, "cost": 10.0,
         "open_date": "2026-12-03", "close_date": "2026-12-04", "close_price": 10.2,
         "pnl": 60.0, "pnl_pct": 2.0, "close_reason": "target", "plan_id": "tp_a"},
        {"code": "601628", "name": "中国人寿", "shares": 300, "cost": 20.0,
         "open_date": "2026-12-03", "close_date": "2026-12-04", "close_price": 19.9,
         "pnl": -30.0, "pnl_pct": -0.5, "close_reason": "stop", "plan_id": "tp_b"},
    ]
    trade_rows = [
        {"id": "t1", "trade_date": "2026-12-01", "code": "601398", "name": "工商银行",
         "direction": "long_t", "open_price": 9.0, "open_shares": 1000,
         "open_time": "2026-12-01 09:30:15", "close_time": "2026-12-01 10:00:00",
         "pnl": 100.0, "pnl_net": 88.0, "status": "closed"},
        {"id": "t2", "trade_date": "2026-12-02", "code": "000429", "name": "粤高速Ａ",
         "direction": "long_t", "open_price": 9.0, "open_shares": 100,
         "open_time": "2026-12-02 09:31:00", "close_time": "2026-12-02 10:00:00",
         "pnl": -5.0, "pnl_net": -15.0, "status": "closed"},
        {"id": "t3", "trade_date": "2026-12-03", "code": "600546", "name": "山煤国际",
         "direction": "long_t", "open_price": 9.0, "open_shares": 1000,
         "open_time": "2026-12-03 10:35:00", "close_time": "2026-12-03 14:50:00",
         "pnl": -40.0, "pnl_net": -52.0, "status": "stopped"},
    ]
    plan_expect = [{"id": "tp_a", "expected": OLD_TEXT}, {"id": "tp_b", "expected": OLD_TEXT}]

    def fake_fetch(sql, params=None):
        if "t_base_shadow" in sql:
            return plan_rows
        if "user_trade_plans" in sql:
            return plan_expect
        if "t_sim_positions" in sql:
            return closed_rows
        if "t_trades" in sql:
            return trade_rows
        return []

    with patch.object(TX, "ensure_tables"), \
         patch.object(TX.db, "fetch", side_effect=fake_fetch):
        b = TX.shadow_board()

    assert b["plan_compare"]["n"] == 1
    assert b["plan_compare"]["new_amount_total"] == 15652.0
    assert "佣金" in b["rules"]["fee_rule"]["text"]

    base = b["history"]["base"]
    assert base["n"] == 2
    exp1 = max(300, TT.min_base_shares_for_turnover(10.0, 0.33))
    exp2 = max(300, TT.min_base_shares_for_turnover(20.0, 0.33))
    assert base["items"][0]["shadow_shares"] == exp1
    assert base["items"][1]["shadow_shares"] == exp2
    assert base["items"][0]["shadow_pnl"] == round(60.0 * exp1 / 300, 2)
    assert base["items"][1]["shadow_pnl"] == round(-30.0 * exp2 / 300, 2)
    assert base["old_pnl"] == 30.0

    t = b["history"]["t"]
    assert t["n"] == 3
    assert t["kept_n"] == 1 and t["kept_net"] == 88.0
    assert t["dropped_amt_n"] == 1 and t["dropped_amt_net"] == -15.0
    assert t["dropped_time_n"] == 1 and t["dropped_time_net"] == -52.0
    assert t["old_net"] == 21.0
