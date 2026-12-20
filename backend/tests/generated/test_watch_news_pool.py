# -*- coding: utf-8 -*-
"""消息映射候选池（2026-12-20）：拍平标记 + 同步/移除/到期（SQLite 端到端）。"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import watch_radar as wr  # noqa: E402
from app.database import db  # noqa: E402

DAY = "2026-12-18"


def test_flatten_news_map_marks_and_dedup():
    mp = {"themes": [
        {"title": "主线A", "direction": "利好", "groups": [
            {"name": "分组1", "stocks": [
                {"code": "600001", "name": "甲", "industry": "银行", "note": "出口受益"},
                {"code": "bad", "name": "无效"},
            ]},
            {"name": "分组2", "stocks": [{"code": "600002", "name": "乙"}]},
        ]},
        {"title": "主线B", "direction": "利空", "groups": [
            {"name": "分组3", "stocks": [
                {"code": "600001", "name": "甲重复"},      # 跨主题去重
                {"code": "600003", "name": "丙"},
            ]},
        ]},
    ]}
    items = wr.flatten_news_map(mp)
    assert [x["code"] for x in items] == ["600001", "600002", "600003"]
    assert items[0]["reason"] == "消息映射"
    assert items[0]["theme"] == "主线A" and items[0]["direction"] == "利好"
    assert items[0]["group_name"] == "分组1" and items[0]["note"] == "出口受益"
    assert items[0]["priority"] > items[1]["priority"] > items[2]["priority"]


def test_expire_date_n_uses_trading_days(monkeypatch):
    from app.flash import rules as fr

    def _weekday_only(d):
        return d.weekday() < 5

    monkeypatch.setattr(fr, "is_trading_day", _weekday_only)
    # 周五 12-18 + 3 交易日 ⇒ 12-23（跳过周末）
    assert wr._expire_date_n("2026-12-18", 3) == "2026-12-23"
    assert wr._expire_date_n("2026-12-18", 1) == "2026-12-21"


def _cleanup():
    for t in (wr._T_NEWS, wr._T_ROTATION, wr._T_TARGET):
        db.execute(f"DELETE FROM {t} WHERE code IN ('600001','600002','600003')")
    db.execute("DELETE FROM watch_rotation WHERE code IN ('600001')")
    db.execute("DELETE FROM jin10_stock_map WHERE date=%s", (DAY,))


def test_sync_news_pool_end_to_end():
    wr.ensure_tables()
    from app import jin10_stock_map as jsm
    jsm._ensure()
    _cleanup()
    themes = [
        {"title": "主线A", "direction": "利好", "groups": [
            {"name": "G1", "stocks": [
                {"code": "600001", "name": "甲", "industry": "银行", "note": "受益"},
                {"code": "600002", "name": "乙"},
            ]},
        ]},
        {"title": "主线B", "direction": "中性", "groups": [
            {"name": "G2", "stocks": [{"code": "600003", "name": "丙"}]},
        ]},
    ]
    try:
        db.upsert(jsm._TABLE, {
            "date": DAY, "summary": "测", "themes_json": json.dumps(themes, ensure_ascii=False),
            "n_themes": 2, "n_stocks": 3, "dropped": 0, "raw": "",
            "created_at": "2026-12-18 09:10:00",
        }, ["date"])
        r = wr.sync_news(DAY)
        assert r["ok"] and r["stored"] == 3 and r["date"] == DAY
        assert r["expire_date"] == "2026-12-23" or r["expire_date"] >= DAY
        # 幂等重跑
        r2 = wr.sync_news(DAY)
        assert r2["ok"] and r2["stored"] == 3
        rows = wr._news_rows(DAY)
        assert [x["code"] for x in rows] == ["600001", "600002", "600003"]
        assert rows[0]["reason"] == "消息映射"
        assert rows[0]["tags"] == ["消息映射", "利好", "主线A"]
        assert rows[0]["source"] == "news"
        assert rows[0]["direction"] == "利好" and rows[0]["theme"] == "主线A"
        # 移除（软删除）→ 不再展示；同日重新 sync 不复活
        rm = wr.remove_news("600001")
        assert rm["ok"] and rm["n"] >= 1
        codes = [x["code"] for x in wr._news_rows(DAY)]
        assert "600001" not in codes and codes == ["600002", "600003"]
        wr.sync_news(DAY)
        assert "600001" not in [x["code"] for x in wr._news_rows(DAY)]
        # 新映射日的新记录仍可入池（不受旧日移除影响）
        db.upsert(jsm._TABLE, {
            "date": "2026-12-17", "summary": "测2",
            "themes_json": json.dumps([{"title": "主线C", "direction": "利好", "groups": [
                {"name": "G3", "stocks": [{"code": "600001", "name": "甲"}]}]}],
                ensure_ascii=False),
            "n_themes": 1, "n_stocks": 1, "dropped": 0, "raw": "",
            "created_at": "2026-12-17 09:10:00",
        }, ["date"])
        r3 = wr.sync_news("2026-12-17")
        assert r3["ok"] and r3["stored"] == 1
        # 同一代码取最新映射日（12-18 仍被 removed 的旧行不会顶掉 12-17 新行）
        rows2 = wr._news_rows(DAY)
        hit = [x for x in rows2 if x["code"] == "600001"]
        assert len(hit) == 1 and hit[0]["signal_date"] == "2026-12-17"
    finally:
        db.execute("DELETE FROM jin10_stock_map WHERE date=%s", (DAY,))
        db.execute("DELETE FROM jin10_stock_map WHERE date='2026-12-17'")
        _cleanup()
        # 清掉 12-17 新写入的 600001
        db.execute(f"DELETE FROM {wr._T_NEWS} WHERE code='600001'")
