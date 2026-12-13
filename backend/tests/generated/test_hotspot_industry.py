# -*- coding: utf-8 -*-
"""快讯→行业映射（纯观察器辅助）单测：命中、多命中、泛词排除。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import hotspot_industry as hi


def test_map_news_hits_industry():
    assert "半导体" in hi.map_news("台积电发布先进制程进展")
    assert "通信设备" in hi.map_news("光模块厂商上调 1.6T 出货指引")
    assert "电池" in hi.map_news("固态电池量产时间表提前")
    assert "贵金属" in hi.map_news("现货黄金跌破 4000 美元关口")


def test_map_news_can_hit_multiple():
    """一条快讯可同时命中多个行业（不强行单选）。"""
    got = hi.map_news("半导体设备与光模块需求共振")
    assert "半导体" in got
    assert "通信设备" in got
    assert len(got) >= 2


def test_map_news_no_hit_returns_empty():
    assert hi.map_news("今天天气不错，适合出门") == []
    assert hi.map_news("") == []


def test_generic_words_are_excluded():
    """★ 泛词必须不在词表里：它们会把无关快讯吸进来（实测"综合"134 条、"IP"命中 IPO）。"""
    all_kw = {k for kws in hi.INDUSTRY_KW.values() for k in kws}
    assert "综合" not in all_kw
    assert "IP" not in all_kw
    # "综合来看" 这类虚词不该映射到任何行业
    assert hi.map_news("综合来看，市场情绪偏弱") == []


def test_industry_names_match_topic_rotation_pool():
    """词表的行业名必须与 plate_type=14 的行业池一致（错名 ⇒ 永远匹配不上）。"""
    from app.database import db
    rows = db.fetch("SELECT DISTINCT plate_name FROM topic_rotation "
                    "WHERE plate_type=14 AND n_days=5") or []
    pool = {str(r["plate_name"]) for r in rows}
    if not pool:
        return          # 空库时跳过（CI 上可能无数据）
    bad = [k for k in hi.INDUSTRY_KW if k not in pool]
    assert not bad, "词表里这些键对不上行业池: %s" % bad
