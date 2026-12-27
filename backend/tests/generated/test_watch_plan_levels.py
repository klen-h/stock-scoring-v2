# -*- coding: utf-8 -*-
"""盯盘「建仓计划位」挂载（2026-12-27）：
  · `_plan_levels_map`：user_trade_plans 活跃计划优先；缺则 t_plans 最新 feasible
    build_plan 位（止损同式 support − 0.5×ATR；无 ATR 回退 support×0.97）。
  · `status()`：targets 等通道 item 带 `plan`（与日内提醒线两套口径并列下发）。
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
    monkeypatch.setattr("app.portfolio_scope.primary_user_id", lambda: 1)
    yield


def test_plan_levels_map_prefers_plan_and_falls_back_to_t_plans(monkeypatch):
    def fake_fetch(sql, ps=()):
        if "FROM user_trade_plans" in sql:
            return [{"id": "tp_1", "code": "600000", "plan_type": "t_build",
                     "buy_price": 9.5, "stop_loss": 9.2, "target": 10.4,
                     "status": "waiting", "created_at": "2026-12-25 10:00:00"},
                    # 同一只票旧计划在后（状态不同/靠排序去重）：即使多行也只取第一条
                    {"id": "tp_0", "code": "600000", "plan_type": "t_build",
                     "buy_price": 9.0, "stop_loss": 8.8, "target": 10.0,
                     "status": "holding", "created_at": "2026-12-20 10:00:00"}]
        if "FROM t_plans" in sql:
            return [
                {"code": "600000", "plan_date": "2026-12-25", "support": 9.4,
                 "support_type": "MA20", "resistance": 10.0, "atr": 0.2,
                 "space_pct": 6.4, "ratio": 0.3},
                {"code": "600001", "plan_date": "2026-12-25", "support": 8.0,
                 "support_type": "MA20", "resistance": 8.6, "atr": 0.2,
                 "space_pct": 7.5, "ratio": 0.33},
            ]
        return []

    monkeypatch.setattr(wr.db, "fetch", fake_fetch)
    monkeypatch.setattr(wr.db, "fetch_one", lambda sql, ps=None: {"d": "2026-12-25"})
    got = wr._plan_levels_map(["600000", "600001", "600002"], "2026-12-25")
    # ① user_trade_plans 优先（同票取 created_at 最新那条）
    p0 = got["600000"]
    assert p0["src"] == "user_trade_plans" and p0["plan_id"] == "tp_1"
    assert p0["buy"] == 9.5 and p0["stop"] == 9.2 and p0["target"] == 10.4
    assert p0["status"] == "waiting" and p0["plan_type"] == "t_build"
    assert p0["plan_date"] == "2026-12-25"
    # ② 无活跃计划的票 → t_plans feasible（支撑/阻力 + 止损=支撑−0.5×ATR）
    p1 = got["600001"]
    assert p1["src"] == "t_plans" and p1["buy"] == 8.0 and p1["target"] == 8.6
    assert p1["stop"] == 7.9          # 8.0 − 0.5×0.2
    assert p1["support_type"] == "MA20" and p1["space_pct"] == 7.5
    # ③ 两边都无 → 不编造
    assert "600002" not in got


def test_status_attaches_plan_to_targets(monkeypatch):
    monkeypatch.setattr(wr, "_STATUS_CACHE", {"ts": 0.0, "key": "", "data": None})
    monkeypatch.setattr(wr, "list_targets", lambda: [
        {"code": "600000", "name": "测试A", "source": "manual"}])
    monkeypatch.setattr(wr, "_rotation_rows", lambda d: [])
    monkeypatch.setattr(wr, "_news_rows", lambda d: [])
    monkeypatch.setattr(wr, "_pattern_rows", lambda: [])
    monkeypatch.setattr(wr, "built_targets", lambda: [])
    monkeypatch.setattr(wr, "get_levels_batch", lambda codes, d: {
        "600000": {"support": 9.8, "resistance": 10.0,
                   "s_src": "近5日低点", "r_src": "昨收"}})
    monkeypatch.setattr(wr, "position_guide", lambda codes: None)

    def fake_fetch(sql, ps=()):
        if "FROM user_trade_plans" in sql:
            return [{"id": "tp_1", "code": "600000", "plan_type": "t_build",
                     "buy_price": 9.5, "stop_loss": 9.2, "target": 10.4,
                     "status": "waiting", "created_at": "2026-12-25 10:00:00"}]
        return []

    monkeypatch.setattr(wr.db, "fetch", fake_fetch)
    st = wr.status("2026-12-25")
    t0 = st["targets"][0]
    # 日内提醒线保持原样（昨收/近5日低）
    assert t0["support"] == 9.8 and t0["resistance"] == 10.0
    # 建仓计划位并列下发
    assert t0["plan"]["src"] == "user_trade_plans"
    assert t0["plan"]["buy"] == 9.5 and t0["plan"]["stop"] == 9.2
    assert t0["plan"]["target"] == 10.4
    assert "plan" in st["rules"]
