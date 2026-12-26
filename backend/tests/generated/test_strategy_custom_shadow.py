# -*- coding: utf-8 -*-
"""战法定制影子选票（strategy_custom_shadow）：
D3 三闸纯函数各分支 + run() 集成（monkeypatch）+ 信源白名单登记。
"""
import json

from app import strategy_custom_shadow as S
from app import pick_signals as ps


def _sig(code="600000", strat="单阳不破", entry=10.0, stop=9.6, tgt=11.2,
         grade="B"):
    return {"strategy_name": strat, "code": code, "name": "测试" + code,
            "entry_price": entry, "stop_loss": stop, "target_price": tgt,
            "signal_grade": grade}


def _fact(ret5=-1.5, vol=1.4):
    return {"code": "600000", "ret5": ret5, "vol_ratio": vol}


def test_gate_pass_and_blocks():
    item, why = S._gate(_sig(), _fact())
    assert item is not None and why == ""
    assert item["code"] == "600000"
    assert "回调中(ret5 -1.5%)" in item["reason"] and "量比 1.40" in item["reason"]
    d = json.loads(item["detail"])
    assert d["strategy"] == "单阳不破" and d["stop_dist"] == 4.17
    assert d["entry"] == 10.0 and d["stop"] == 9.6 and d["vol_ratio"] == 1.4

    # 各拦截分支
    for sig, fact, exp in (
            (_sig(strat="均线粘合突破"), _fact(), "strat_excluded"),
            (_sig(strat="涨停回马枪"), _fact(), "strat_excluded"),
            (_sig(stop=0), _fact(), "price_missing"),
            (_sig(entry=0), _fact(), "price_missing"),
            (_sig(stop=10.5), _fact(), "price_missing"),        # stop>=entry 异常
            (_sig(stop=9.0), _fact(), "stop_wide"),             # 10/9-1=11.1% ≥8%
            (_sig(), None, "no_facts"),
            (_sig(), {"code": "600000", "ret5": None, "vol_ratio": 1.4}, "ret5_missing"),
            (_sig(), {"code": "600000", "ret5": 1.2, "vol_ratio": 1.4}, "not_pullback"),
            (_sig(), {"code": "600000", "ret5": -1.0, "vol_ratio": None}, "vol_missing"),
            (_sig(), {"code": "600000", "ret5": -1.0, "vol_ratio": 0.5}, "vol_out"),
            (_sig(), {"code": "600000", "ret5": -1.0, "vol_ratio": 2.5}, "vol_out")):
        it, w = S._gate(sig, fact)
        assert it is None and w == exp, f"{sig.get('strategy_name')} {fact} → {w} != {exp}"

    # 边界：ret5=0 与 vol=2.0 都算通过（≤ / 闭区间）
    it2, w2 = S._gate(_sig(), {"code": "600000", "ret5": 0, "vol_ratio": 2.0})
    assert it2 is not None and w2 == ""
    # 龙回头 / 均线回踩 通过
    assert S._gate(_sig(strat="龙回头"), _fact())[1] == ""
    assert S._gate(_sig(strat="均线回踩"), _fact())[1] == ""


def test_source_registered():
    assert "strategy_custom" in ps.SOURCES
    assert ps._SOURCE_CN.get("strategy_custom") == "战法定制影子"
    assert S.SOURCE == "strategy_custom"
    assert "均线粘合突破" not in S.STRATS          # 排除横盘突破型


def test_run_records_and_drops(monkeypatch):
    day = "2026-12-28"
    sigs = [_sig(code="600000"), _sig(code="600001", strat="均线粘合突破"),
            _sig(code="600002", stop=9.0), _sig(code="600003", strat="龙回头",
                                                entry=10.0, stop=9.7),
            _sig(code="600004", strat="均线回踩")]
    facts = {"600000": {"code": "600000", "ret5": -1.5, "vol_ratio": 1.4},
             "600002": {"code": "600002", "ret5": -1.0, "vol_ratio": 1.0},
             "600003": {"code": "600003", "ret5": 2.0, "vol_ratio": 1.4},
             "600004": {"code": "600004", "ret5": -1.0, "vol_ratio": 3.0}}

    def fake_fetch(sql, params=None):
        if "FROM signal_history" in sql:
            return sigs
        if "FROM stock_facts_wide" in sql:
            return list(facts.values())
        return []

    monkeypatch.setattr(S.db, "fetch", fake_fetch)
    calls = []

    def spy_record(d, source, items, expire_date=""):
        calls.append({"day": d, "source": source, "items": items})
        return {"ok": True, "stored": len(items), "skipped": 0}

    monkeypatch.setattr(S.ps, "record", spy_record)

    r = S.run(day=day)
    assert r["ok"] and r["signals"] == 5 and r["recorded"] == 1
    assert len(calls) == 1 and calls[0]["source"] == S.SOURCE
    assert calls[0]["items"][0]["code"] == "600000"
    # drop 计数：粘合突破排除 / 紧止损 / 回调中 / 量比爆量
    assert r["drop"]["strat_excluded"] == 1
    assert r["drop"]["stop_wide"] == 1
    assert r["drop"]["not_pullback"] == 1
    assert r["drop"]["vol_out"] == 1
    # 无当日信号 ⇒ 正常返回 0
    monkeypatch.setattr(S.db, "fetch", lambda sql, params=None: [])
    r2 = S.run(day=day)
    assert r2["ok"] and r2["signals"] == 0 and r2["recorded"] == 0
