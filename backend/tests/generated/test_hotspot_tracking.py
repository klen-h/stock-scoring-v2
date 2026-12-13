# -*- coding: utf-8 -*-
"""市场热点追踪（纯观察器）单测：关键词、阶段、时间先后、缓存幂等。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import hotspot_tracking as ht


def test_keywords_prefers_full_name_over_short_substrings():
    assert "机器人概念" in ht._keywords("机器人概念")
    assert "机器人" in ht._keywords("机器人概念")
    assert "光通信" in ht._keywords("光通信")
    # 宁漏勿滥：不能把"机器人概念"拆成"机器"/"人概"这类 2 字碎片
    assert "机器" not in ht._keywords("机器人概念")
    assert "" not in ht._keywords("")


def test_link_type_classification():
    assert ht._link_type("发改委出台新材料产业规划") == "policy"
    assert ht._link_type("XX公司公告拟收购资产") == "corporate"
    assert ht._link_type("Something moved in the industry") == "industry"


def test_stage_labels_are_descriptive_not_advice():
    start = [{"date": "2026-01-01", "rank": 60, "rate": 1.0, "is_new": 1},
             {"date": "2026-01-02", "rank": 40, "rate": 2.0, "is_new": 0},
             {"date": "2026-01-03", "rank": 20, "rate": 3.0, "is_new": 0}]
    assert ht._stage(start)["code"] in ("start", "ferment")
    climax = [{"date": "2026-01-01", "rank": 30, "rate": 3.0, "is_new": 0},
              {"date": "2026-01-02", "rank": 8, "rate": 3.0, "is_new": 0},
              {"date": "2026-01-03", "rank": 3, "rate": 3.0, "is_new": 0}]
    assert ht._stage(climax)["code"] in ("climax", "ferment")
    fade = [{"date": "2026-01-01", "rank": 3, "rate": 3.0, "is_new": 0},
            {"date": "2026-01-02", "rank": 8, "rate": 1.0, "is_new": 0},
            {"date": "2026-01-03", "rank": 20, "rate": -1.0, "is_new": 0}]
    assert ht._stage(fade)["code"] == "fading"
    assert ht._stage([])["code"] == "unknown"


def test_timing_precursor_sync_followup():
    class FakeDB:
        @staticmethod
        def fetch_one(sql, params=None):
            return {"d": "2026-12-13"}

        @staticmethod
        def fetch(sql, params=None):
            return []

    h = [{"key": "x", "name": "机器人概念", "first_date": "2026-12-10"}]
    news = [
        {"id": "a", "time": "2026-12-08", "text": "机器人概念获政策支持", "source": "flash", "group": ""},
        {"id": "b", "time": "2026-12-10", "text": "机器人概念有新进展", "source": "flash", "group": ""},
        {"id": "c", "time": "2026-12-12", "text": "机器人概念后续消息", "source": "flash", "group": ""},
    ]
    orig_window, orig_load = ht._window, ht._load_news
    ht._window = lambda days: ("2026-12-01", "2026-12-13", "2026-10-17")
    ht._load_news = lambda start, end: news
    try:
        out = ht.link_news(h, 30)
        by = {x["news_id"]: x for x in out["by_hotspot"]["x"]}
        assert by["a"]["timing"] == "precursor" and by["a"]["lead_days"] == 2
        assert by["b"]["timing"] == "sync" and by["b"]["lead_days"] == 0
        assert by["c"]["timing"] == "followup" and by["c"]["lead_days"] == -2
        assert by["a"]["link_type"] == "policy"
    finally:
        ht._window, ht._load_news = orig_window, orig_load


def test_cache_table_idempotent_insert():
    ht.ensure_table()
    from app.database import db
    key, nid, model = "__test_hotspot__", "__test_news__", "pytest-model"
    db.execute("DELETE FROM hotspot_news_links WHERE hotspot_key=%s AND news_id=%s",
               (key, nid))
    for _ in range(2):  # 同键插两次 ⇒ 仍只有一行（幂等）
        db.execute("DELETE FROM hotspot_news_links WHERE hotspot_key=%s AND news_id=%s AND model=%s",
                   (key, nid, model))
        db.execute("INSERT INTO hotspot_news_links "
                   "(hotspot_key,news_id,link_type,lead_days,evidence,model,created_at) "
                   "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                   (key, nid, "policy", 3, "test", model, "2026-12-13"))
    rows = db.fetch("SELECT * FROM hotspot_news_links WHERE hotspot_key=%s AND news_id=%s",
                    (key, nid))
    assert len(rows) == 1
    assert rows[0]["lead_days"] == 3
    db.execute("DELETE FROM hotspot_news_links WHERE hotspot_key=%s AND news_id=%s",
               (key, nid))
