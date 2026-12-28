# -*- coding: utf-8 -*-
"""★ 2026-12-27：模拟底仓股数口径收紧（单只封顶 / 12-28 生效 / 12-25 及之前回退原始股数）。"""
from unittest.mock import patch

from app import t_trade as TT
from app import t_trade_exec as TX


def test_sim_base_shares_caps_amount():
    for price in (2.70, 4.69, 7.38, 8.0, 10.0, 18.71):
        sh = TT.sim_base_shares(price, 1 / 3)
        assert sh >= 100 and sh % 100 == 0, (price, sh)
        assert sh * price <= TT.T_SIM_MAX_POSITION_AMOUNT + 1e-6, (price, sh)
    # 价格 8 元：10000/(8×100)=12.5 → 12 手 = 1200 股
    assert TT.sim_base_shares(8.0, 1 / 3) == 1200
    # 高价股：单只不到 100 股也要给最小手 100 股（否则买不了）
    assert TT.sim_base_shares(90.0, 1 / 3) == 100
    # 非法输入回退旧口径
    assert TT.sim_base_shares(0, 1 / 3) == max(
        300, TT.min_base_shares_for_turnover(0, 1 / 3))
    assert TT.sim_base_shares(10.0, 0) == 300


def test_sim_base_shares_rule_start_gate():
    """12-28 之前 = 旧口径（不追溯放大）；12-28 起 = 封顶新口径。"""
    # 价 20 元：旧口径 600 股（12,000 元）> 封顶，新口径封到 500 股（10,000 元）
    legacy = max(300, TT.min_base_shares_for_turnover(20.0, 1 / 3))
    assert legacy == 600
    assert TT.sim_base_shares(20.0, 1 / 3, day="2026-12-25") == legacy
    new = TT.sim_base_shares(20.0, 1 / 3, day="2026-12-28")
    assert new == 500 and new * 20.0 <= TT.T_SIM_MAX_POSITION_AMOUNT
    assert TT.sim_base_shares(20.0, 1 / 3) == new          # day=None ⇒ 新口径
    # 低仓位比例（0.2）同样被封顶：目标 2500/0.2 = 12,500 元 > 10,000
    assert TT.sim_base_shares(10.0, 0.2, day="2026-12-25") == 1500
    assert TT.sim_base_shares(10.0, 0.2, day="2026-12-28") == 1000


def test_conservative_defaults():
    assert TT.T_MIN_TRADE_AMOUNT == 2500
    assert TT.T_BASE_SAFETY_MULT == 1.0
    assert TT.T_SIM_MAX_POSITION_AMOUNT == 10000
    assert TT.T_SIM_SIZE_RULE_START == "2026-12-28"
    from app import t_sim_review as SR
    assert SR.MAX_EXPOSURE == 80000


def test_plan_auto_build_uses_capped_shares(monkeypatch):
    from app.flash import scheduler
    from app import t_trade_exec as TX
    from app import t_sim_review as SR

    rec = {}
    monkeypatch.setattr(scheduler, "_t_manual_buy_blocked", lambda day: False)
    monkeypatch.setattr(TX, "load_plan", lambda code, day=None: {"ratio": 1 / 3})
    monkeypatch.setattr(SR, "allow_new_position",
                        lambda code, cost, day=None: {"allowed": True, "reasons": []})
    monkeypatch.setattr(TX, "auto_build",
                        lambda code, name, price, shares, **k: rec.update(
                            {"code": code, "shares": shares, "price": price, "k": k})
                        or {"skipped": False, "code": code, "shares": shares,
                            "price": price})

    p = {"id": "tp_size", "code": "600002", "name": "测试", "buy_price": 10.0,
         "stop_loss": 9.5, "target": 11.0, "plan_type": "t_build"}
    # 12-25（旧日期）：旧口径（大股数，不追溯）
    scheduler._plan_auto_build(p, 10.0, "2026-12-25")
    assert rec["shares"] == max(300, TT.min_base_shares_for_turnover(10.0, 1 / 3))
    # 12-28（周一）：新口径封顶
    scheduler._plan_auto_build(p, 10.0, "2026-12-28")
    assert rec["shares"] == 900 and rec["shares"] * 10.0 <= 10000


def test_revert_sim_base_shares():
    rows = [
        {"code": "600001", "name": "A股", "shares": 3500, "open_date": "2026-12-07",
         "plan_id": "tp_a", "cost": 9.12, "old_shares": 500, "new_shares": 3500,
         "old_expected": "建议买 500 股（约 4560 元）", "new_expected": "新文案"},
        {"code": "000902", "name": "新洋丰", "shares": 1300, "open_date": "2026-12-25",
         "plan_id": "tp_b", "cost": 15.23, "old_shares": 300, "new_shares": 1300,
         "old_expected": "建议买 300 股（约 4569 元）", "new_expected": "新文案"},
        {"code": "000989", "name": "已回退", "shares": 300, "open_date": "2026-12-25",
         "plan_id": "tp_c", "cost": 8.17, "old_shares": 300, "new_shares": 300,
         "old_expected": "旧文案", "new_expected": "旧文案"},
    ]
    calls = []

    def fake_exec(sql, params=None):
        calls.append((sql, params))
        return 1

    with patch.object(TX, "ensure_tables"), \
         patch.object(TX.db, "fetch", return_value=rows), \
         patch.object(TX.db, "execute", side_effect=fake_exec):
        dry = TX.revert_sim_base_shares(dry_run=True)
        assert dry["candidates"] == 3 and dry["changed"] == 0
        assert not calls
        assert dry["items"][0]["cur_shares"] == 3500
        assert dry["items"][0]["old_shares"] == 500
        assert dry["items"][0]["old_amount"] == round(500 * 9.12, 2)
        assert dry["items"][2].get("skip") == "already_old"

        res = TX.revert_sim_base_shares()
        assert res["changed"] == 2
        upd = [c for c in calls if "t_sim_positions" in c[0]]
        assert len(upd) == 2
        assert upd[0][1][0] == 500 and upd[0][1][2] == "600001" and upd[0][1][3] == 3500
        assert upd[1][1][0] == 300 and upd[1][1][2] == "000902"
        # 计划文案一并还原（旧文案）
        pex = [c for c in calls if "user_trade_plans" in c[0]]
        assert len(pex) == 2 and pex[0][1][0].startswith("建议买 500 股")

        # 只回退指定代码 + 回退日期边界（12-25 只含 ≤12-25）
        calls.clear()
        r2 = TX.revert_sim_base_shares(day_cutoff="2026-12-25", codes=["600001"])
        assert r2["candidates"] == 1 and r2["items"][0]["code"] == "600001"
