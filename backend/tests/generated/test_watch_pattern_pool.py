# -*- coding: utf-8 -*-
"""个股盯盘「日报缩量启动形态」候选池（2026-12-22）：同步幂等 / 软删除 / 无到期 / 上限。

⚠️ 纪律：全部用假代码（9901xx）+ 未来日期（2099-01），连到 PostgreSQL（生产库）直接拒绝运行。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import watch_radar as wr  # noqa: E402
from app.database import db  # noqa: E402

DAY = "2099-01-12"
CODES = ["990101", "990102", "990103"]
# 上限测试会写 990100..990119 ⇒ 清理覆盖整段，避免污染其他测试
ALL_CODES = ["9901%02d" % i for i in range(20)]


def _cleanup():
    ph = ",".join(["%s"] * len(ALL_CODES))
    db.execute(f"DELETE FROM {wr._T_PATTERN} WHERE code IN ({ph})", ALL_CODES)


@pytest.fixture(autouse=True)
def _sqlite_only():
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    wr.ensure_tables()
    _cleanup()
    wr._STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
    yield
    _cleanup()
    wr._STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})


def test_sync_pattern_idempotent_soft_remove_no_expire(monkeypatch):
    import app.pattern_launch as pl

    items = [{"code": c, "name": "票" + c, "launch_date": DAY,
              "launch_pct": 5.0, "vol_ratio": 0.5, "pullback_ret": -0.1,
              "surge": 2.5, "price": 10.0, "board": "主板", "industry": "测试",
              "score": 80 - i} for i, c in enumerate(CODES)]
    monkeypatch.setattr(pl, "get_scan", lambda d=None: {"date": DAY, "n": len(items), "items": items})

    r1 = wr.sync_pattern(DAY)
    assert r1["ok"] and r1["stored"] == 3
    assert [x["code"] for x in wr.pattern_targets()] == CODES
    # 无到期：任意远期日期仍全部在池（不像 rotation/news 有 expire_date）
    assert len(wr.pattern_targets()) == 3
    assert all("expire_date" not in x for x in wr.pattern_targets())

    # 手动移除 990102 → 软删除；同日重跑不复活
    assert wr.remove_pattern("990102")["ok"]
    assert [x["code"] for x in wr.pattern_targets()] == ["990101", "990103"]
    r2 = wr.sync_pattern(DAY)
    assert r2["ok"] and r2["stored"] == 3
    assert [x["code"] for x in wr.pattern_targets()] == ["990101", "990103"]

    # capacity 按有效数算
    cap = wr.pattern_capacity()
    assert cap["active"] == 2 and cap["shown"] == 2 and cap["hidden"] == 0
    assert cap["max"] == wr.PATTERN_MAX == 15


def test_sync_pattern_respects_max(monkeypatch):
    import app.pattern_launch as pl
    many = [{"code": "9901%02d" % i, "name": "票", "launch_date": DAY,
             "launch_pct": 5.0, "vol_ratio": 0.5, "score": 100 - i}
            for i in range(20)]
    monkeypatch.setattr(pl, "get_scan", lambda d=None: {"date": DAY, "items": many})
    r = wr.sync_pattern(DAY)
    assert r["ok"] and r["stored"] == wr.PATTERN_MAX == 15
    assert len(wr.pattern_targets()) == 15
    _cleanup()
