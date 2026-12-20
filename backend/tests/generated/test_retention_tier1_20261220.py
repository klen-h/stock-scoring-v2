# -*- coding: utf-8 -*-
"""第一档精简规则（2026-12-20）：保留期配置 + save_plan 不再写 candidates_json。"""
import pytest

from app import db_retention as dr
from app import memory_watch as mw
from app import t_trade_exec as tx


def _policy():
    return {name: days for name, _col, days, _note in dr._TABLES}


def test_retention_policy_tier1():
    p = _policy()
    assert p["mainflow_history"] == 90          # 180 → 90 天
    assert p["egress_stmt_raw"] == 14           # 新增保留期
    assert p["egress_table_raw"] == 14
    assert mw.KEEP_DAYS == 7                    # memory_probe 14 → 7 天


def test_retention_columns_match_real_schema():
    cols = {name: col for name, col, _days, _note in dr._TABLES}
    assert cols["mainflow_history"] == "date"
    assert cols["egress_stmt_raw"] == "day"
    assert cols["egress_table_raw"] == "day"


def test_save_plan_stops_writing_candidates_json(monkeypatch):
    captured = {}

    def fake_upsert(table, row, conflict_columns=None):
        captured["table"] = table
        captured["row"] = row
        return 1

    monkeypatch.setattr(tx, "ensure_tables", lambda: None)
    monkeypatch.setattr(tx.db, "upsert", fake_upsert)
    ok = tx.save_plan({"code": "000001", "name": "平安银行", "price": 10.0,
                       "candidates": {"debug": [1, 2, 3]}}, day="2026-12-20")
    assert ok is True
    assert captured["table"] == "t_plans"
    assert captured["row"]["candidates_json"] is None
