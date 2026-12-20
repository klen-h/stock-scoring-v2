# -*- coding: utf-8 -*-
"""金十消息面 AI 解读 → 个股映射：代码校验与解析回归。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import jin10_stock_map as jsm

UNI = {
    "601919": {"name": "中远海控", "industry": "航运港口"},
    "601888": {"name": "中国中免", "industry": "旅游酒店"},
    "002444": {"name": "巨星科技", "industry": "机械行业"},
    "601096": {"name": "宏盛华源", "industry": "其它行业"},
}
NAME_MAP = {v["name"]: k for k, v in UNI.items()}


def test_norm_code_handles_prefix_and_suffix():
    assert jsm._norm_code("601919") == "601919"
    assert jsm._norm_code("sh601919") == "601919"
    assert jsm._norm_code("601919.SH") == "601919"
    assert jsm._norm_code("SZ002444") == "002444"
    assert jsm._norm_code("919") == ""
    assert jsm._norm_code("abc") == ""
    assert jsm._norm_code(None) == ""


def test_validate_accepts_good_and_fixes_by_name():
    raw = [{
        "title": "中美经贸缓和",
        "direction": "利好",
        "logic": "关税悬崖拆除，出口链受益",
        "groups": [
            {"name": "航运物流", "stocks": [
                {"code": "sh601919", "name": "中远海控", "note": "美线货量"},
                # 代码写成不存在 ⇒ 名称命中 ⇒ 自动修正
                {"code": "999999", "name": "巨星科技", "note": "工具出口"},
                # 代码对、名称是简称（包含关系）⇒ 用名录名称
                {"code": "601888", "name": "中免", "note": "免税龙头"},
                # 纯字符串形态 "中远海控(601919)" 去重（不能重复计数）
                "中远海控(601919)",
            ]},
        ],
        "tip": "预期兑现，注意节奏",
    }]
    themes, dropped = jsm.validate_themes(raw, UNI, NAME_MAP)
    assert len(themes) == 1
    th = themes[0]
    assert th["title"] == "中美经贸缓和" and th["direction"] == "利好"
    stocks = th["groups"][0]["stocks"]
    assert [s["code"] for s in stocks] == ["601919", "002444", "601888"]
    assert stocks[0]["name"] == "中远海控" and stocks[0]["industry"] == "航运港口"
    assert stocks[1]["name"] == "巨星科技"
    assert stocks[2]["name"] == "中国中免"
    assert dropped == []


def test_validate_drops_unknown_or_conflicting():
    raw = [{
        "title": "地产政策",
        "groups": [{"name": "开发商", "stocks": [
            {"code": "000000", "name": "不存在的公司"},
            # 代码是 A 公司、名称是 B 公司 ⇒ 名称命中 ⇒ 以名称修代码
            {"code": "601919", "name": "中国中免"},
            # 代码命中名录但名称完全不相干且不在名录 ⇒ 丢弃（不能张冠李戴）
            {"code": "601096", "name": "名字不对的公司"},
        ]}],
    }]
    themes, dropped = jsm.validate_themes(raw, UNI, NAME_MAP)
    codes = [s["code"] for g in themes[0]["groups"] for s in g["stocks"]]
    assert "000000" not in codes and "601096" not in codes
    assert "601888" in codes
    assert {d["reason"] for d in dropped} >= {"not_found", "name_conflict"}


def test_validate_empty_or_bad_shapes():
    assert jsm.validate_themes([], UNI, NAME_MAP) == ([], [])
    assert jsm.validate_themes(None, UNI, NAME_MAP) == ([], [])
    themes, _ = jsm.validate_themes(
        [{"title": "空主题", "groups": [{"name": "x", "stocks": []}]}], UNI, NAME_MAP)
    assert themes == []
    # 上限：每条主线最多 _MAX_PER_THEME 只
    many = [{"title": "多股", "groups": [{"name": "g", "stocks": [
        {"code": c, "name": UNI[c]["name"]} for c in UNI]}]}]
    th, _ = jsm.validate_themes(many, UNI, NAME_MAP)
    n = sum(len(g["stocks"]) for g in th[0]["groups"])
    assert n == min(len(UNI), jsm._MAX_PER_THEME)


def test_parse_json_tolerates_fence_and_prose():
    assert jsm._parse_json('```json\n{"themes": []}\n```') == {"themes": []}
    assert jsm._parse_json('好的：{"themes": [1]} 结束') == {"themes": [1]}
    assert jsm._parse_json("") is None
    assert jsm._parse_json("not json") is None


def test_prompt_has_readonly_guardrails():
    """提示词必须写明：只做信息关联、不给买卖指令、不编造数字。"""
    p = jsm._SYSTEM_PROMPT
    assert "不给买卖指令" in p
    assert "6 位" in p
    assert "宁缺勿错" in p
