# -*- coding: utf-8 -*-
"""Top50 建仓影子选票（top50_tbuild_shadow）：
闸门纯函数各分支 + run() 集成（monkeypatch 数据层）+ 信源白名单登记。
"""
from app import top50_tbuild_shadow as S
from app import pick_signals as ps


def _plan(code="600000", feasible=True, kind="整数位", sup=9.9,
          res=10.4, atr_pct=2.0):
    return {"code": code, "name": "测试" + code, "feasible": feasible,
            "support_type": kind, "support": sup, "resistance": res,
            "price": 10.0, "atr": 0.2, "atr_pct": atr_pct,
            "space_pct": 5.05, "ratio": 0.333}


def test_gate_pass_and_blocks():
    # 通过：真实支撑 + 无警示形态 + 缩量
    item, why = S._gate(_plan(), {"pattern_hit": 0, "vol_ratio": 0.8})
    assert item is not None and why == ""
    assert item["code"] == "600000"
    assert "缩量 0.80" in item["reason"] and "无警示形态" in item["reason"]
    # detail 是可解析 JSON 且带支撑/阻力/量比
    import json
    d = json.loads(item["detail"])
    assert d["support"] == 9.9 and d["vol_ratio"] == 0.8 and d["pattern_hit"] == 0
    # 距支撑 = (price/support-1)% = 1.01
    assert abs(d["dist_pct"] - 1.01) < 0.02
    # 买卖点三元组：买点=support、目标=resistance、止损=support−0.5×ATR=9.8
    assert d["resistance"] == 10.4 and d["stop_loss"] == 9.8
    # rank 缺省 None；run() 里传榜位
    assert d["rank"] is None

    # 拦截各分支（原因标签可断言）
    for fact, exp in (({"pattern_hit": None, "vol_ratio": 0.8}, "pattern_hit"),
                      ({"pattern_hit": 1, "vol_ratio": 0.8}, "pattern_hit"),
                      ({"pattern_hit": 0, "vol_ratio": None}, "vol_ratio"),
                      ({"pattern_hit": 0, "vol_ratio": 1.3}, "vol_ratio"),
                      ({"pattern_hit": 0, "vol_ratio": 0}, "vol_ratio")):
        it2, why2 = S._gate(_plan(), fact)
        assert it2 is None and why2 == exp
    it3, why3 = S._gate(_plan(kind="ATR×0.5"), {"pattern_hit": 0, "vol_ratio": 0.8})
    assert it3 is None and why3 == "atr_support"
    it4, why4 = S._gate(_plan(feasible=False), {"pattern_hit": 0, "vol_ratio": 0.8})
    assert it4 is None and why4 == "not_feasible"


def test_source_registered():
    assert "top50_tbuild" in ps.SOURCES
    assert ps._SOURCE_CN.get("top50_tbuild") == "Top50建仓影子"
    assert S.SOURCE == "top50_tbuild"
    assert S.VOL_RATIO_MAX == 1.2


def _bars(code, n=100):
    return [{"date": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
             "high": 10.1, "low": 9.9, "close": 10.0} for i in range(n)]


def test_run_records_shadow_picks(monkeypatch):
    day = "2026-12-25"
    rows = [{"code": c, "name": "测试" + c, "rank_pos": i + 1, "total_score": 85.0}
            for i, c in enumerate(("600000", "600001", "600002", "600003", "600004"))]
    facts = {c: {"code": c, "pattern_hit": 0, "vol_ratio": 0.8}
             for c in ("600000", "600001", "600002")}
    facts["600003"] = {"code": "600003", "pattern_hit": 1, "vol_ratio": 0.8}
    facts["600004"] = {"code": "600004", "pattern_hit": 0, "vol_ratio": 1.5}

    monkeypatch.setattr(S, "_latest_bar_day", lambda: day)
    monkeypatch.setattr(S, "_load_bars_batch",
                        lambda codes, per_code=120: {c: _bars(c) for c in codes})

    def fake_fetch(sql, params=None):
        if "FROM ranking_live" in sql:
            return rows
        if "FROM stock_facts_wide" in sql:
            return list(facts.values())
        return []

    monkeypatch.setattr(S.db, "fetch", fake_fetch)

    def fake_build_plan(code, name, bars, price=None):
        kind = {"600001": "ATR×0.5"}.get(code, "整数位")
        feas = code != "600002"
        return _plan(code=code, feasible=feas, kind=kind)

    monkeypatch.setattr(S.TT, "build_plan", fake_build_plan)

    calls = []

    def spy_record(d, source, items, expire_date=""):
        calls.append({"day": d, "source": source, "items": items})
        return {"ok": True, "stored": len(items), "skipped": 0}

    monkeypatch.setattr(S.ps, "record", spy_record)

    r = S.run(day=day)
    assert r["ok"] and r["top50"] == 5
    assert len(calls) == 1 and calls[0]["source"] == S.SOURCE and calls[0]["day"] == day
    # 只有 600000 过闸；其余按原因计数
    assert calls[0]["items"][0]["code"] == "600000"
    assert r["recorded"] == 1
    assert r["drop"]["atr_support"] == 1 and r["drop"]["not_feasible"] == 1
    assert r["drop"]["pattern_hit"] == 1 and r["drop"]["vol_ratio"] == 1
    # 幂等：重跑结果一致
    r2 = S.run(day=day)
    assert r2["recorded"] == r["recorded"] and r2["drop"] == r["drop"]


def test_run_skips_on_date_mismatch(monkeypatch):
    monkeypatch.setattr(S, "_latest_bar_day", lambda: "2026-12-24")
    r = S.run(day="2026-12-25")
    assert not r["ok"] and "错位" in (r.get("skipped") or "")


def test_run_skips_when_no_ranking(monkeypatch):
    day = "2026-12-25"
    monkeypatch.setattr(S, "_latest_bar_day", lambda: day)
    monkeypatch.setattr(S.db, "fetch", lambda sql, params=None: [])
    r = S.run(day=day)
    assert not r["ok"] and "无榜单" in (r.get("skipped") or "")


def test_run_drops_on_missing_bars_or_facts(monkeypatch):
    day = "2026-12-25"
    rows = [{"code": "600000", "name": "A", "rank_pos": 1, "total_score": 85.0},
            {"code": "600001", "name": "B", "rank_pos": 2, "total_score": 84.0}]
    monkeypatch.setattr(S, "_latest_bar_day", lambda: day)
    # 600001 只有 50 根（<80 ⇒ bars 分支）；600000 有 K 线但 facts 缺行 ⇒ facts 分支
    monkeypatch.setattr(S, "_load_bars_batch",
                        lambda codes, per_code=120: {"600000": _bars("600000", n=100),
                                       "600001": _bars("600001", n=50)})
    monkeypatch.setattr(S.db, "fetch", lambda sql, params=None:
                        rows if "FROM ranking_live" in sql else
                        [{"code": "600001", "pattern_hit": 0, "vol_ratio": 0.5}])
    monkeypatch.setattr(S.ps, "record",
                        lambda d, src, items, expire_date="":
                        {"ok": True, "stored": len(items), "skipped": 0})
    r = S.run(day=day)
    assert r["ok"] and r["drop"]["bars"] == 1 and r["drop"]["facts"] == 1
    assert r["recorded"] == 0


def test_bars_fallback_merges_kline_cache(monkeypatch):
    """backtest 只有 50 根 ⇒ kline_cache 兜底拼接（backtest 新根覆盖重叠日、脏行清洗）。"""
    import json as _json
    # backtest 只有 50 根（<80 ⇒ 触发兜底）
    monkeypatch.setattr(S, "_load_bars_batch",
                        lambda codes, per_code=120: {"600000": _bars("600000", n=50)})
    # kline_cache 是更老的快照：日期必须早于 backtest 的新根（合并尾部以 backtest 为准）
    kl = [{"date": "2025-%02d-%02d" % (1 + i // 28, 1 + i % 28),
           "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0}
          for i in range(100)]
    kl.append({"date": "bad", "high": None, "low": 1, "close": 1})   # 脏行 ⇒ 清洗丢弃
    monkeypatch.setattr(S.db, "fetch", lambda sql, params=None:
                        [{"code": "600000", "kline_data": _json.dumps(kl)}]
                        if "FROM kline_cache" in sql else [])
    base, fixed = S._bars_with_fallback(["600000"])
    assert fixed == ["600000"] and len(base["600000"]) >= 80
    # 合并尾部 = backtest 的新根（回填数据为准）
    assert base["600000"][-1]["date"] == _bars("600000", n=50)[-1]["date"]
    assert all(isinstance(b["close"], float) and b["close"] > 0 for b in base["600000"])
    # kline_cache 也救不回（返回空）⇒ 保持短 bars，由 run() 按 <80 剔除
    monkeypatch.setattr(S.db, "fetch", lambda sql, params=None: [])
    base2, fixed2 = S._bars_with_fallback(["600000"])
    assert fixed2 == [] and len(base2.get("600000") or []) == 50


def test_list_rows_parses_detail_and_tolerates_bad_json():
    import json as _json
    from app.database import db
    ps.ensure_table()
    db.execute("DELETE FROM pick_signals WHERE source='top50_tbuild'")
    r1 = ps.record("2026-12-20", "top50_tbuild", [{
        "code": "600000", "name": "A", "reason": "r1",
        "detail": _json.dumps({"support": 9.9, "stop_loss": 9.8, "rank": 6})}])
    assert r1["ok"] and r1["stored"] == 1
    r = ps.list_rows(days=30, source="top50_tbuild")
    assert r["ok"] and r["n"] == 1
    row = r["rows"][0]
    assert row["code"] == "600000" and row["detail"]["support"] == 9.9
    assert row["detail"]["stop_loss"] == 9.8 and row["detail"]["rank"] == 6
    # 脏 detail 降级为 _raw，不丢行
    db.execute("UPDATE pick_signals SET detail_json='not-json' "
               "WHERE source='top50_tbuild'")
    r2 = ps.list_rows(days=30, source="top50_tbuild")
    assert r2["ok"] and r2["n"] == 1 and "not-json" in r2["rows"][0]["detail"].get("_raw", "")
    # 未知 source 明确报错
    assert not ps.list_rows(days=10, source="bogus")["ok"]
    # source 过滤
    assert ps.list_rows(days=30, source="")["n"] >= 1
