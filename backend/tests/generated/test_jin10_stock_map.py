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


def test_agg_handles_empty_and_win_rate():
    assert jsm._agg([])["n"] == 0
    a = jsm._agg([1.0, 2.0, 3.0, -1.0])
    assert a["n"] == 4 and a["mean"] == 1.25
    assert a["median"] == 2.0 and a["win_pct"] == 75.0
    assert a["best"] == 3.0 and a["worst"] == -1.0


def test_flat_stocks_keeps_theme_and_group():
    maps = [{"date": "2026-12-18", "themes": [
        {"title": "海南", "groups": [
            {"name": "免税", "stocks": [{"code": "601888", "name": "中国中免", "note": "龙头"}]}]}]}]
    out = jsm._flat_stocks(maps)
    assert out == [{"date": "2026-12-18", "theme": "海南", "group": "免税",
                    "code": "601888", "name": "中国中免", "note": "龙头", "industry": ""}]


def test_ret_of_uses_mapping_day_open_as_base():
    """09:10 处理 ⇒ 基准 = 映射日开盘；T+N 用第 N 个交易日的收盘。"""
    cal = ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-22"]
    prices = {"601919": {
        "2026-12-16": {"open": 10.0, "close": 10.5},
        "2026-12-17": {"open": 10.4, "close": 11.0},
        "2026-12-18": {"open": 11.1, "close": 9.9},
        "2026-12-19": {"open": 10.0, "close": 10.0},
    }}
    r = jsm._ret_of("601919", "2026-12-16", prices, cal)
    assert r["base"] == 10.0 and r["base_date"] == "2026-12-16"
    assert r["returns"]["0"] == 5.0
    assert r["returns"]["1"] == 10.0
    assert r["returns"]["3"] == 0.0          # T+3 = 12-19 收盘 10.0
    assert "5" not in r["returns"]          # 未到期不编数字
    assert r["series"][0]["pct"] == 5.0


def test_ret_of_missing_price_returns_empty():
    assert jsm._ret_of("000000", "2026-12-18", {}, ["2026-12-18"])["returns"] == {}


def test_parse_summary_blocks():
    s = ("1. **中美经贸关系缓和**：商务部确认延期。\n"
         "这对出口链利好。\n\n"
         "2. **国产算力突破**：海光信息签约。\n")
    blocks = jsm._parse_summary_blocks(s)
    assert len(blocks) == 2
    assert blocks[0]["title"] == "中美经贸关系缓和"
    assert "出口链" in blocks[0]["text"]
    assert "海光信息" in blocks[1]["text"]


def test_pick_industries_uses_rule_tables():
    assert "零售" in jsm._pick_industries("海南自贸港免税、旅游利好")
    assert "半导体" in jsm._pick_industries("国产算力与半导体材料突破")
    assert "港口航运" in jsm._pick_industries("中美经贸缓和，航运物流受益")


def test_candidate_pool_finds_named_company_without_manual_list():
    uni = {
        "601888": {"name": "中国中免", "industry": "商业百货", "industry_code": "旅游零售Ⅱ"},
        "688041": {"name": "海光信息", "industry": "电子信息", "industry_code": "半导体"},
        "600018": {"name": "上港集团", "industry": "交通运输", "industry_code": "航运港口"},
        "600515": {"name": "海南机场", "industry": "交通运输", "industry_code": "航空机场"},
    }
    summary = ("1. 海南自贸港政策加码：新增20国免签，免税消费直接利好、航运受益。\n"
               "2. 国产算力突破：海光信息签约。\n"
               "3. 消费复苏：免税零售回暖。\n")
    pool = jsm._candidate_pool(summary, uni)
    assert len(pool) == 3
    named = [x for p in pool for x in p["named"]]
    assert [x["code"] for x in named] == ["688041"]      # 仅第 2 条主线点名
    txt = jsm._pool_user_text(pool)
    assert "【新闻点名·必须纳入】" in txt and "688041 海光信息" in txt
    assert "601888 中国中免" in txt                      # 零售 → 旅游零售Ⅱ 别名命中
    assert pool[0]["region"] == "海南"
    assert "【地域硬约束】" in txt and "600018 上港集团" not in txt   # 地域噪声本地就滤掉
    assert "600515 海南机场" in txt
