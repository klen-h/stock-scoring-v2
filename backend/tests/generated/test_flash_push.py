# -*- coding: utf-8 -*-
"""快讯诊断流推送（2026-12-27，用户："简化推送，不需要分三个消息，一个消息简单解读即可"）：
锁一条消息（_send 只调用一次）+ 休市/周末静态数据提示。
"""
from app.flash import wechat


def _analysis():
    return {
        "market_mood": "谨慎",
        "dominant_narrative": {"narrative": "油价主导", "fragility": "高"},
        "top_events": [
            {"action": "观望", "target": "黄金ETF", "why": "等待确认", "time_sensitive": True},
            {"action": "减仓", "target": "纳指ETF", "why": "估值偏高"},
            {"action": "加仓", "target": "国债ETF", "why": "第三事件不应出现"},
        ],
        "daily_strategy": {"overall_position": "低仓", "core_logic": "油金分化待验证"},
    }


def test_push_analysis_single_message(monkeypatch):
    sent = []
    monkeypatch.setattr(wechat, "_hook_for", lambda cat: "https://hook.test")
    monkeypatch.setattr(wechat, "BUSINESS_ALERTS_ENABLED", True)
    monkeypatch.setattr(wechat, "_send", lambda content, label, hook=None:
                        sent.append((content, label, hook)) or True)
    # 开市交易日：不出现静态数据提示
    monkeypatch.setattr("app.macro.us_market_closed", lambda day=None:
                        {"day": "2026-12-22", "closed": False, "reason": ""})
    monkeypatch.setattr("app.flash.rules.is_trading_day", lambda *a, **k: True)

    wechat.push_analysis(_analysis(), [])
    assert len(sent) == 1                       # 一条消息，不再三段
    content, label, _ = sent[0]
    assert label == "快讯解读"
    assert "油价主导" in content and "低仓" in content
    assert "等待确认" in content and "估值偏高" in content
    assert "第三事件不应出现" not in content     # 最多 2 条关键事件
    assert "静态数据" not in content


def test_push_analysis_weekend_stale_hint(monkeypatch):
    sent = []
    monkeypatch.setattr(wechat, "_hook_for", lambda cat: "https://hook.test")
    monkeypatch.setattr(wechat, "BUSINESS_ALERTS_ENABLED", True)
    monkeypatch.setattr(wechat, "_send", lambda content, label, hook=None:
                        sent.append((content, label, hook)) or True)
    monkeypatch.setattr("app.macro.us_market_closed", lambda day=None:
                        {"day": "2026-12-26", "closed": True, "reason": "周末"})
    monkeypatch.setattr("app.flash.rules.is_trading_day", lambda *a, **k: False)

    wechat.push_analysis(_analysis(), [])
    assert len(sent) == 1
    content = sent[0][0]
    assert "静态数据" in content and "非今日实时变化" in content


def test_push_analysis_disabled(monkeypatch):
    sent = []
    monkeypatch.setattr(wechat, "_hook_for", lambda cat: "https://hook.test")
    monkeypatch.setattr(wechat, "BUSINESS_ALERTS_ENABLED", False)
    monkeypatch.setattr(wechat, "_send", lambda content, label, hook=None:
                        sent.append(content) or True)
    wechat.push_analysis(_analysis(), [])
    assert sent == []
