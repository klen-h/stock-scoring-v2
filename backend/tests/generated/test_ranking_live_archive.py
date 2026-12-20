# -*- coding: utf-8 -*-
"""A2 数据保全：ranking_live 清理前归档到 ranking_live_history（紧凑 5 字段，幂等）。"""
import pytest

from app import db_retention as dr
from app.database import db

FAKE_DATE = "2099-02-02"
FAKE_CODES = ("990901", "990902")


def _cleanup():
    db.execute("DELETE FROM ranking_live WHERE rank_date=%s AND code IN (%s,%s)",
               (FAKE_DATE, FAKE_CODES[0], FAKE_CODES[1]))
    try:
        db.execute("DELETE FROM ranking_live_history WHERE rank_date=%s AND code IN (%s,%s)",
                   (FAKE_DATE, FAKE_CODES[0], FAKE_CODES[1]))
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _sqlite_only():
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    _cleanup()
    yield
    _cleanup()


def test_archive_copies_compact_fields_idempotent():
    # 确保 ranking_live 表存在（测试库可能尚未建）
    db.execute("""CREATE TABLE IF NOT EXISTS ranking_live (
        id INTEGER PRIMARY KEY AUTOINCREMENT, rank_date TEXT, rank_pos INTEGER,
        code TEXT, name TEXT, total_score REAL, signal TEXT, signal_level INTEGER,
        pool_total INTEGER, payload TEXT, created_at TEXT)""")
    db.execute("INSERT INTO ranking_live (rank_date, rank_pos, code, name, total_score, payload) "
               "VALUES (%s,%s,%s,%s,%s,%s)", (FAKE_DATE, 1, FAKE_CODES[0], "甲", 88.5, '{"x":1}'))
    db.execute("INSERT INTO ranking_live (rank_date, rank_pos, code, name, total_score, payload) "
               "VALUES (%s,%s,%s,%s,%s,%s)", (FAKE_DATE, 2, FAKE_CODES[1], "乙", 77.0, '{"x":2}'))

    r1 = dr.archive_ranking_live()
    assert r1["ok"] is True and r1["archived"] >= 2 and r1["total"] >= 2
    rows = db.fetch("SELECT rank_date, rank_pos, code, name, total_score FROM ranking_live_history "
                    "WHERE rank_date=%s ORDER BY rank_pos", (FAKE_DATE,))
    assert [(x["rank_pos"], x["code"], x["name"], float(x["total_score"])) for x in rows] == [
        (1, FAKE_CODES[0], "甲", 88.5), (2, FAKE_CODES[1], "乙", 77.0)]
    # 表结构不含 payload；归档是紧凑字段子集
    cols = {x["name"] for x in db.fetch("PRAGMA table_info(ranking_live_history)")}
    assert {"rank_date", "rank_pos", "code", "name", "total_score"} <= cols
    assert "payload" not in cols

    # 幂等：第二次再跑不重复归档
    r2 = dr.archive_ranking_live()
    assert r2["ok"] is True and r2["archived"] == 0 and r2["total"] == r1["total"]


def test_cleanup_skips_delete_when_archive_fails(monkeypatch):
    called = {"cleanup": 0}

    def _boom(table, col, days):
        called["cleanup"] += 1
        return {}
    monkeypatch.setattr(dr, "archive_ranking_live",
                        lambda: {"ok": False, "archived": 0, "total": 0, "error": "disk full"})
    monkeypatch.setattr(dr, "_cleanup_one", _boom)
    rows = dr.cleanup(tables=[("ranking_live", "rank_date", 14, "x")])
    assert called["cleanup"] == 0, "归档失败时绝不允许删除 ranking_live"
    assert rows[0]["deleted"] == 0 and "归档失败" in rows[0]["error"]


def test_cleanup_reports_archived_and_still_deletes(monkeypatch):
    calls = {"cleanup": []}
    monkeypatch.setattr(dr, "archive_ranking_live",
                        lambda: {"ok": True, "archived": 3, "total": 10, "error": None})

    def _clean(table, col, days):
        calls["cleanup"].append((table, col, days))
        return {"table": table, "retain_days": days, "deleted": 2, "cutoff": "x",
                "kept_from": "y", "error": None}
    monkeypatch.setattr(dr, "_cleanup_one", _clean)
    rows = dr.cleanup(tables=[("ranking_live", "rank_date", 14, "x")])
    assert calls["cleanup"] == [("ranking_live", "rank_date", 14)]
    assert rows[0]["archived"] == 3 and rows[0]["deleted"] == 2
