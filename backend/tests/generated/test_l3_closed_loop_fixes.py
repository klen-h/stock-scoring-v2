# -*- coding: utf-8 -*-
"""L3 修复回归测试（2026-12-27）：
① output_feedback 白名单补 observer（工作台观察器 AI 解读反馈不再静默丢）；
② premarket_brief._verdict 真正消费 premarket_validate.action（remove/downgrade/keep）；
③ daily_report._llm_interpret 按传入 date 写 prompt / daily_report_json（不再用运行日 _today()）。
"""
from app import output_feedback as OF
from app import premarket_brief as PB
from app.database import db


def test_output_feedback_accepts_observer():
    ref = "observer:2026-12-27"
    r = OF.save_feedback("observer", ref, "acted")
    assert r["ok"] is True and r["source"] == "observer" and r["action"] == "acted"
    try:
        db.execute("DELETE FROM output_feedback WHERE source=%s AND ref=%s",
                   ("observer", ref))
    except Exception:
        pass
    # 非法 source 仍明确拒绝（白名单没有被放宽成"什么都收"）
    bad = OF.save_feedback("nope", "x", "acted")
    assert bad["ok"] is False and "未知" in bad["error"]


def _empty_sections():
    return {"external": {"items": []}, "overseas": {"items": []},
            "domestic": {"items": []}, "evidence": {"items": []}}


def test_premarket_verdict_applies_validation_action():
    base = PB._verdict(_empty_sections())
    assert base["bias"] in ("中性", "偏多", "偏空")
    assert base["validation"] is None

    # remove：预登记判据两项均未达标 ⇒ 不再呈现方向
    rm = PB._verdict(_empty_sections(), {
        "action": "remove", "verdict": "无预测力",
        "score": {"ic": 0.01, "win_diff_pt": 2}, "robustness": {}, "n_days": 10})
    assert rm["bias"].startswith("无倾向") and rm["confidence"] == "—"
    assert "未达标" in rm["score_note"]
    assert rm["validation"]["action"] == "remove" and rm["validation"]["ic"] == 0.01

    # downgrade：仅一项达标 ⇒ 置信度降级为「参考」
    dg = PB._verdict(_empty_sections(), {
        "action": "downgrade", "verdict": "降级",
        "score": {"ic": 0.06, "win_diff_pt": 3}, "robustness": {}, "n_days": 10})
    assert dg["confidence"] == "参考" and "降级" in dg["score_note"]

    # keep：保留，validation 透出 next_day_ic 供前端展示
    kp = PB._verdict(_empty_sections(), {
        "action": "keep", "verdict": "保留",
        "score": {"ic": 0.42, "win_diff_pt": 57},
        "robustness": {"next_day": {"ic": 0.007}}, "n_days": 48})
    assert kp["confidence"] in ("高", "中", "低")
    assert kp["validation"]["action"] == "keep"
    assert kp["validation"]["next_day_ic"] == 0.007


def test_daily_report_llm_interpret_uses_passed_date(monkeypatch):
    from app import daily_report as DR
    from app.flash import llm as FLLM

    day = "2026-12-01"
    captured = {}
    monkeypatch.setattr(DR, "_valid_holdings_codes", lambda: set())
    monkeypatch.setattr(FLLM, "llm_blocked_reason", lambda: "")

    def fake_json(sys_, user, temperature=0.3):
        captured["user"] = user
        return {"mainline": "x"}

    monkeypatch.setattr(FLLM, "_call_json", fake_json)
    monkeypatch.setattr(DR, "_render_llm_json", lambda data, codes: "OK-RENDER")
    try:
        db.execute("DELETE FROM daily_report_json WHERE date=%s", (day,))
    except Exception:
        DR._ensure_report_json_table()
        db.execute("DELETE FROM daily_report_json WHERE date=%s", (day,))

    out = DR._llm_interpret("DATA", day)
    assert "OK-RENDER" in out
    # prompt 里是传入的历史日，不是运行日
    assert day in captured["user"]
    # daily_report_json 写进 date=day 的键（而非 _today()）
    row = db.fetch_one("SELECT date FROM daily_report_json WHERE date=%s", (day,))
    assert row is not None and row["date"] == day
    db.execute("DELETE FROM daily_report_json WHERE date=%s", (day,))

    # markdown 兜底同样用传入 date
    captured2 = {}
    monkeypatch.setattr(DR, "_llm_interpret_markdown",
                        lambda md, d=None: captured2.setdefault("d", d) or "")
    monkeypatch.setattr(FLLM, "_call_json", lambda *a, **k: {})
    DR._llm_interpret("DATA", day)
    assert captured2.get("d") == day
