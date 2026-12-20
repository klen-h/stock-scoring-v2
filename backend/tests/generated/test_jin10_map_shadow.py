# -*- coding: utf-8 -*-
"""消息映射 flow_top5 独立前瞻影子（预登记）单测 —— 纯函数等价性 + SQLite 端到端。

⚠️ 纪律：假代码（9905xx）+ 2027-02 测试窗口；连到 PostgreSQL（生产库）直接拒绝运行。
核心断言是**与冻结回测同口径**：
  · `mapping_items` ≡ `jin10_map_lab.load_mappings`；`day_plan` 的选股 ≡ `simulate_mapped`；
  · `random5_stats` ≡ `simulate_random_baseline`（逐字段相等）；
  真实数据的样本内等价性（12-07~12-18 逐项复现回测）用 CLI `--action dry-run` 人工核验，见记忆。
"""
import json
import os
import re
import sys
from collections import defaultdict

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import candidate_lab as lab  # noqa: E402
from app import jin10_map_lab as mlab  # noqa: E402
from app import jin10_map_shadow as sh  # noqa: E402
from app.database import db  # noqa: E402

MARK = "_map_shadow_test"
WIN_LO, WIN_HI = "2027-02-01", "2027-02-28"
DAYS = ["2027-02-01", "2027-02-02", "2027-02-03", "2027-02-04", "2027-02-05",
        "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12"]
CODES = ["9905%02d" % i for i in range(1, 13)]
# 纯函数用：落在冻结回测窗口内的 10 个交易日（只是字符串，不碰库）
PCAL = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11",
        "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]
REPO = os.path.join(os.path.dirname(__file__), "..", "..", "..")


# ───────────────────────── 夹具 ─────────────────────────
def _cleanup():
    db.execute("DELETE FROM backtest_prices WHERE name=%s", (MARK,))
    for t in (sh.TABLE, sh.TABLE_DAY, "jin10_stock_map"):
        db.execute(f"DELETE FROM {t} WHERE date BETWEEN %s AND %s", (WIN_LO, WIN_HI))
    ph = ",".join(["%s"] * len(CODES))
    db.execute(f"DELETE FROM stock_facts_wide WHERE code IN ({ph}) AND date BETWEEN %s AND %s",
               tuple(CODES) + (WIN_LO, WIN_HI))
    db.execute("DELETE FROM sync_meta WHERE key IN (%s, %s)", (sh.FINAL_KEY, sh.BATCH_KEY))


@pytest.fixture(autouse=True)
def _sqlite_only():
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    sh.ensure_table()
    from app import jin10_stock_map as jsm
    jsm._ensure()
    db.execute("CREATE TABLE IF NOT EXISTS backtest_prices (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "code TEXT NOT NULL, name TEXT, date TEXT NOT NULL, open REAL, high REAL, low REAL, "
               "close REAL, volume REAL DEFAULT 0, UNIQUE(code, date))")
    db.execute("CREATE TABLE IF NOT EXISTS stock_facts_wide (date TEXT, code TEXT, score_total REAL, "
               "flow5_amt_yi REAL, industry TEXT, created_at TEXT)")
    _cleanup()
    yield
    _cleanup()


def _cal(days=DAYS):
    for i, d in enumerate(days):
        c = 3000 + i
        db.execute("INSERT INTO backtest_prices (code, name, date, open, high, low, close, volume) "
                   "VALUES ('sh000001', %s, %s, %s, %s, %s, %s, 1)", (MARK, d, c, c + 1, c - 1, c))


def _bar(code, d, o, c, h=None, l=None, v=100.0):
    db.execute("DELETE FROM backtest_prices WHERE code=%s AND date=%s AND name=%s", (code, d, MARK))
    db.execute("INSERT INTO backtest_prices (code, name, date, open, high, low, close, volume) "
               "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
               (code, MARK, d, o, h if h is not None else max(o, c),
                l if l is not None else min(o, c), c, v))


def _bars(code, days, o=10.0, c=10.5):
    for d in days:
        _bar(code, d, o, c)


def _mapping(d, codes, name_of=None):
    stocks = [{"code": c, "name": (name_of or {}).get(c, "股" + c[-2:]), "industry": "银行",
               "note": "n"} for c in codes]
    themes = [{"title": "主线A", "direction": "利好", "groups": [
        {"name": "G1", "stocks": stocks[:4]}]},
        {"title": "主线B", "direction": "中性", "groups": [
            {"name": "G2", "stocks": stocks[4:]}]}]
    db.upsert("jin10_stock_map", {
        "date": d, "summary": "测", "themes_json": json.dumps(themes, ensure_ascii=False),
        "n_themes": 2, "n_stocks": len(stocks), "dropped": 0, "raw": "",
        "created_at": d + " 09:10:00"}, ["date"])


def _facts(d, flows):
    for code, flow in flows.items():
        db.execute("INSERT INTO stock_facts_wide (date, code, score_total, flow5_amt_yi, industry, "
                   "created_at) VALUES (%s, %s, %s, %s, %s, %s)",
                   (d, code, 50.0, float(flow), "银行", d + " 19:00:00"))


def _rows(sql, params=()):
    return [dict(r) for r in (db.fetch(sql, params) or [])]


def _bj(day, hm="21:00"):
    from datetime import datetime, timedelta, timezone
    return datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M").replace(
        tzinfo=timezone(timedelta(hours=8)))


# ───────────────────────── 纯函数：与冻结回测同口径 ─────────────────────────
def test_mapping_items_equals_lab_load_mappings():
    d = DAYS[1]
    _mapping(d, CODES[:6], name_of={CODES[0]: "甲"})
    from app import jin10_stock_map as jsm
    mine, n_themes = sh.mapping_items(jsm.load(d))
    theirs, _meta = mlab.load_mappings()
    assert n_themes == 2 and mine == theirs[d]
    assert set(mine) == set(CODES[:6]) and mine[CODES[0]]["name"] == "甲"


def _synthetic():
    """合成数据：每天 6~9 只映射股，其中一只停牌、一只无当日线。"""
    maps, bars = {}, {}
    for k, d in enumerate(PCAL):
        cs = CODES[:(6 + k % 4)]
        maps[d] = {c: {"code": c, "name": "股" + c[-2:], "theme_idx": 0, "theme": "主线A",
                       "direction": "利好", "group": "G1", "industry": "银行", "note": ""}
                   for c in cs}
    for j, c in enumerate(CODES):
        lst = []
        for i, d in enumerate(PCAL):
            if c == CODES[3] and d == PCAL[4]:
                continue                                   # 当日无行情
            o = 10.0 + j * 0.1 + i * 0.05
            chg = ((i * 7 + j * 3) % 11 - 5) / 100.0
            lst.append({"date": d, "open": o, "high": max(o, o * (1 + chg)) + 0.01,
                        "low": min(o, o * (1 + chg)) - 0.01, "close": o * (1 + chg),
                        "volume": 0.0 if (c == CODES[2] and d == PCAL[2]) else 1000.0})
        bars[c] = lst
    facts = {(d, c): {"score": 50.0, "flow": ((i * 13 + j * 7) % 17) / 3.0,
                      "industry": "银行"}
             for i, d in enumerate(PCAL) for j, c in enumerate(maps[d])
             if not (c == CODES[5] and d == PCAL[3])}        # 某票某日无 facts
    return maps, bars, facts


def test_day_plan_selection_equals_simulate_mapped():
    maps, bars, facts = _synthetic()
    valid_by_date, _excl, _p = mlab.prepare_universe(maps, bars, PCAL)
    trades, _dl, _sk = mlab.simulate_mapped(dict(sh.STRATEGY), maps, valid_by_date, bars, PCAL,
                                            facts, 1)
    theirs = sorted((t["date"], t["code"]) for t in trades)
    bars_map = {c: {x["date"]: x for x in lst} for c, lst in bars.items()}
    mine = []
    for d in PCAL:
        pd_ = sh.prev_trading_day(PCAL, d)
        f = {c: facts[(pd_, c)] for c in maps[d] if (pd_, c) in facts}
        plan = sh.day_plan(d, maps[d], bars_map, PCAL, f)
        assert plan["valid"] == list(valid_by_date[d]) and plan["facts_date"] == pd_
        assert [p["rank"] for p in plan["picks"]] == list(range(1, len(plan["picks"]) + 1))
        mine += [(d, p["code"]) for p in plan["picks"]]
    assert sorted(mine) == theirs and len(mine) >= 20
    assert mlab.TOP_N == sh.TOP_N == 5


def test_random5_stats_equals_lab_baseline():
    maps, bars, facts = _synthetic()
    valid_by_date, _excl, _p = mlab.prepare_universe(maps, bars, PCAL)
    theirs, _sk = mlab.simulate_random_baseline(maps, valid_by_date, bars, PCAL, facts, 1)
    tr, _dl, _sk2 = mlab.simulate_mapped(dict(sh.BASELINE_ALL), maps, valid_by_date, bars, PCAL,
                                         facts, 1)
    all_rows = defaultdict(dict)
    for t in tr:
        b = next(x for x in bars[t["code"]] if x["date"] == t["date"])
        all_rows[t["date"]][t["code"]] = {
            "status": "filled", "ret_pct": t["ret"],
            "ret_raw": ((b["close"] / b["open"]) * (1 - mlab.COST_RATE) - 1) * 100}
    mine = sh.random5_stats({d: list(v) for d, v in valid_by_date.items()}, all_rows,
                            PCAL, PCAL[0], PCAL[-1])
    assert theirs["n"] > 0
    for k in ("n", "n_days", "win_rate", "avg_ret", "profit_factor", "total_return",
              "max_drawdown", "sharpe", "win_ci95", "wins", "seed_pooled_n", "seeds"):
        assert mine[k] == theirs[k], f"{k}: {mine[k]} != {theirs[k]}"


def test_resolve_trade_cases():
    cal = PCAL
    idx = {d: i for i, d in enumerate(cal)}
    d, pd_ = cal[3], cal[2]
    pq = {pd_: {"date": pd_, "open": 10, "high": 10.2, "low": 9.9, "close": 10.0, "volume": 1},
          d: {"date": d, "open": 10.0, "high": 10.6, "low": 9.9, "close": 10.5, "volume": 100}}
    st, fill, why = sh.resolve_trade(d, "x", "甲", pq, pd_, idx, len(cal) - 1)
    exp = round(((10.5 / 10.0) * (1 - sh.COST_RATE) - 1) * 100, 2)
    assert st == "filled" and why == "" and fill["ret_pct"] == exp
    assert fill["entry_date"] == d and fill["exit_date"] == d
    assert abs(fill["ret_raw"] - fill["ret_pct"]) < 0.01 and fill["ret_pct"] < 5.0
    # 无价：宽限期内 pending；过了宽限期 skipped(no_price)
    assert sh.resolve_trade(d, "x", "甲", {}, pd_, idx, idx[d])[:2] == ("pending", None)
    assert sh.resolve_trade(d, "x", "甲", {}, pd_, idx, idx[d])[2] == "no_price_yet"
    assert sh.resolve_trade(d, "x", "甲", {}, pd_, idx, idx[d] + sh.MISSING_PRICE_GRACE)[0] == "pending"
    assert sh.resolve_trade(d, "x", "甲", {}, pd_, idx, idx[d] + sh.MISSING_PRICE_GRACE + 1) == (
        "skipped", None, "no_price")
    assert sh.MISSING_PRICE_GRACE == 5
    # 停牌 / ST / 一字涨停开盘（即便有价也买不进）
    paused = {**pq, d: {**pq[d], "volume": 0}}
    assert sh.resolve_trade(d, "x", "甲", paused, pd_, idx, 9) == ("skipped", None, "paused")
    assert sh.resolve_trade(d, "x", "*ST甲", pq, pd_, idx, 9) == ("skipped", None, "st")
    lim = {pd_: pq[pd_], d: {**pq[d], "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0}}
    assert sh.resolve_trade(d, "x", "甲", lim, pd_, idx, 9) == ("skipped", None, "limit_up_open")
    # 不在日历 / 未到期
    assert sh.resolve_trade("2027-01-05", "x", "甲", pq, pd_, idx, 9)[2] == "calendar_gap"
    assert sh.resolve_trade(d, "x", "甲", pq, pd_, idx, idx[d] - 1)[2] == "not_due"


def test_stage_and_conclusion_follow_preregistration():
    assert sh.MIN_TRADES_INTERIM == 30 and sh.MIN_DAYS_INTERIM == 6
    assert sh.MIN_TRADES_PRIMARY == 60 and sh.MIN_DAYS_PRIMARY == 12
    assert (sh.MIN_TRADES_EXTEND, sh.MIN_DAYS_EXTEND) == (120, 24)
    assert sh.stage_for(0, 0) == "collecting" and sh.stage_for(29, 9) == "collecting"
    assert sh.stage_for(30, 5) == "collecting" and sh.stage_for(30, 6) == "interim"
    assert sh.stage_for(59, 30) == "interim" and sh.stage_for(60, 12) == "primary"
    assert sh.stage_for(500, 23) == "primary" and sh.stage_for(120, 24) == "extend"
    # 中期查看：只许 KILL
    assert sh.conclusion_for("interim", "KILL")[0] == "KILL"
    for v in ("PASS", "NEAR", "FAIL", "INSUFFICIENT"):
        assert sh.conclusion_for("interim", v)[0] == "OBSERVING"
    assert sh.conclusion_for("collecting", "PASS")[0] == "OBSERVING"
    # 主判据点：NEAR 触发一次延长；其余终判
    assert sh.conclusion_for("primary", "NEAR")[0] == "OBSERVING"
    assert sh.conclusion_for("primary", "PASS") == ("PASS", "主判据点终判")
    assert sh.conclusion_for("primary", "KILL")[0] == "KILL"
    assert sh.conclusion_for("extend", "NEAR") == ("NEAR", "延长采样后终判")
    # 冻结判据就是回测判据，没有放宽
    assert sh.CRITERIA["verdict"] is mlab.CRITERIA["mapped"]
    assert sh.COST_RATE is mlab.COST_RATE is lab._TOTAL_COST
    assert abs(sh.COST_RATE - 0.003) < 1e-12
    assert sh.HOLD_DAYS == mlab.HOLD_PRIMARY == 1 and sh.FORWARD_START == "2026-12-21"


# ───────────────────────── IO：记录 / 冻结 / 补录 / 回填 / 终判 ─────────────────────────
DAY, PD = DAYS[1], DAYS[0]


def _seed_world(day=DAY, pd=None, with_facts=True):
    pd = pd or sh.prev_trading_day(DAYS, day)
    _cal(DAYS)
    codes = CODES[:8]
    _mapping(day, codes, name_of={CODES[2]: "*ST丙"})
    for c in codes:
        _bars(c, DAYS)
    _bar(CODES[1], day, 10.0, 10.5, v=0.0)                       # 停牌
    _bar(CODES[3], DAYS[DAYS.index(day) - 1], 10.0, 10.0)       # 前收 10
    _bar(CODES[3], day, 11.0, 11.0, h=11.0, l=11.0)             # 一字涨停开盘
    if with_facts:
        _facts(pd, {CODES[0]: 3.0, CODES[1]: 5.0, CODES[2]: 9.0, CODES[3]: 8.0,
                    CODES[4]: 2.0, CODES[5]: 2.0, CODES[6]: 1.0})  # 990508 无 facts
    return codes


def test_record_day_end_to_end_then_frozen():
    _seed_world()
    r = sh.record_day(DAY, now=_bj(DAY), allow_external=False)
    assert r["ok"] and r["rows"] == 9 and r["n_mapped"] == 8 and r["n_valid"] == 5
    assert r["excluded"] == {"paused": 1, "st": 1, "limit_up_open": 1}
    assert r["picks"] == ["990501", "990505", "990506", "990507"]     # 流入降序，同值按代码
    assert r["n_picks"] == 4 and r["filled"] == 9 and r["skipped"] == 0 and r["pending"] == 0
    assert r["facts_date"] == PD and r["facts_missing"] is False and not r["late_recorded"]
    assert r["sources"] == {"db": 9}
    rows = _rows(f"SELECT * FROM {sh.TABLE} WHERE date=%s ORDER BY strategy, code", (DAY,))
    assert len(rows) == 9 and {x["is_forward"] for x in rows} == {1}
    assert all(x["status"] == "filled" and x["entry_date"] == DAY and x["exit_date"] == DAY
               for x in rows)
    exp = round(((10.5 / 10.0) * (1 - sh.COST_RATE) - 1) * 100, 2)
    assert all(abs(x["ret_pct"] - exp) < 1e-9 for x in rows)
    flow = [x for x in rows if x["strategy"] == "flow_top5"]
    assert [x["rank"] for x in sorted(flow, key=lambda z: z["rank"])] == [1, 2, 3, 4]
    assert flow[0]["flow"] is not None and flow[0]["theme"] == "主线A" and flow[0]["direction"] == "利好"
    assert all(x["rank"] is None for x in rows if x["strategy"] == "all_equal")
    dayrec = _rows(f"SELECT * FROM {sh.TABLE_DAY} WHERE date=%s", (DAY,))[0]
    assert dayrec["n_themes"] == 2 and dayrec["n_valid"] == 5 and dayrec["facts_missing"] == 0
    # 首次记录为准：重跑不增不删
    r2 = sh.record_day(DAY, now=_bj(DAY), allow_external=False)
    assert r2["ok"] and r2["rows"] == 0 and r2["frozen"] is True and r2["drift"] == {}
    # D-1 facts 事后被改（990506 的 facts 行消失、990508 补出高流入）⇒ 只披露 drift，行不变
    db.execute("DELETE FROM stock_facts_wide WHERE date=%s AND code=%s", (PD, CODES[5]))
    _facts(PD, {CODES[7]: 50.0})
    r3 = sh.record_day(DAY, now=_bj(DAY), allow_external=False)
    assert r3["rows"] == 0 and r3["drift"]["flow_top5"] == {
        "added": ["990508"], "removed": ["990506"]}
    assert len(_rows(f"SELECT 1 AS x FROM {sh.TABLE} WHERE date=%s", (DAY,))) == 9


def test_record_day_facts_missing_then_backfill():
    _seed_world(with_facts=False)
    r = sh.record_day(DAY, now=_bj(DAY), allow_external=False)
    assert r["ok"] and r["rows"] == 5 and r["facts_missing"] is True and r["picks"] == []
    assert _rows(f"SELECT 1 AS x FROM {sh.TABLE} WHERE date=%s AND strategy='flow_top5'", (DAY,)) == []
    hl = sh.health(now=_bj(DAY, "23:59"))
    assert hl["facts_missing_days"] == [DAY] and hl["missing_record_days"] == []
    assert any(w["code"] == "facts_missing_days" for w in hl["warnings"])
    # facts 两天后才补上 ⇒ 下次日批补记 flow_top5（all_equal 行不动），并披露为补录日
    _facts(PD, {CODES[0]: 3.0, CODES[4]: 2.0, CODES[5]: 2.0, CODES[6]: 0.5})
    later = _bj(DAYS[3])
    b = sh.backfill_missing(now=later, allow_external=False)
    assert b["ok"] and b["days"] == [DAY] and b["failed"] == [] and b["facts_missing"] == []
    flow = _rows(f"SELECT * FROM {sh.TABLE} WHERE date=%s AND strategy='flow_top5' ORDER BY rank", (DAY,))
    assert [x["code"] for x in flow] == ["990501", "990505", "990506", "990507"]
    assert all(x["status"] == "filled" for x in flow)
    assert len(_rows(f"SELECT 1 AS x FROM {sh.TABLE} WHERE date=%s AND strategy='all_equal'", (DAY,))) == 5
    assert int(_rows(f"SELECT facts_missing AS f FROM {sh.TABLE_DAY} WHERE date=%s", (DAY,))[0]["f"]) == 0
    hl = sh.health(now=later)
    assert hl["facts_missing_days"] == [] and hl["late_recorded_days"] == [DAY]
    # 记全之后不再重复补录
    assert sh.backfill_missing(now=later, allow_external=False)["checked"] == 0


def test_record_day_gates(monkeypatch):
    r = sh.record_day("2026-12-18", now=_bj("2026-12-18"), allow_external=False)
    assert r["ok"] is False and r["retryable"] is False and "早于前瞻起点" in r["error"]
    assert _rows("SELECT 1 AS x FROM jin10_map_shadow") == []
    _seed_world()
    # 当日无映射（回退到更早的映射不算当日信号）
    r = sh.record_day(DAYS[4], now=_bj(DAYS[4]), allow_external=False)
    assert r["ok"] and r["no_mapping"] is True and r["rows"] == 0
    # 有映射但当日行情未入库 ⇒ 可重试、不写行
    _mapping(DAYS[5], CODES[:4])
    db.execute("DELETE FROM backtest_prices WHERE code='sh000001' AND date=%s AND name=%s",
               (DAYS[5], MARK))
    r = sh.record_day(DAYS[5], now=_bj(DAYS[5]), allow_external=False)
    assert r["ok"] is False and r["retryable"] is True and "未入库" in r["error"]
    # D-1 事实宽表查询失败 ⇒ 可重试、不写行（≠ 当日缺行）
    _cal([DAYS[5]])
    monkeypatch.setattr(lab, "facts_day_available", lambda day: None)
    r = sh.record_day(DAYS[5], now=_bj(DAYS[5]), allow_external=False)
    assert r["ok"] is False and r["retryable"] is True and "读取失败" in r["error"]
    assert _rows("SELECT 1 AS x FROM jin10_map_shadow") == []
    # 已终判 ⇒ 拒绝记录
    db.upsert("sync_meta", {"key": sh.FINAL_KEY, "updated_at": "x", "rows": 1,
                            "note": json.dumps({"conclusion": "KILL"})}, ["key"])
    r = sh.record_day(DAY, now=_bj(DAY), allow_external=False)
    assert r["ok"] is False and r["finalized"] is True


def test_update_resolves_pending_with_grace_and_fail_closed():
    _cal(DAYS)
    now = _bj(DAYS[9])
    base = {"name": "x", "is_forward": 1, "status": "pending", "created_at": "c", "updated_at": "c"}
    for d, c in ((DAYS[8], CODES[0]), (DAYS[8], CODES[1]), (DAYS[0], CODES[2])):
        db.upsert(sh.TABLE, {"date": d, "strategy": "flow_top5", "code": c, **base},
                  ["date", "strategy", "code"])
    _bars(CODES[0], DAYS)                                    # 有价 ⇒ 成交
    r = sh.update(now=now, allow_external=False)
    assert r["ok"] and r["checked"] == 3 and r["filled"] == 1 and r["pending"] == 1
    assert r["skipped"] == 1 and r["changed"] == 2
    st = {x["code"]: (x["status"], x["skip_reason"]) for x in
          _rows(f"SELECT * FROM {sh.TABLE} ORDER BY code")}
    assert st[CODES[0]] == ("filled", None)
    assert st[CODES[1]] == ("pending", None)                 # 无价但在宽限期内
    assert st[CODES[2]] == ("skipped", "no_price")           # 超过 5 个交易日仍无价
    # 日历不可用 ⇒ 什么都不改（不能把 pending 判死）
    db.execute(f"UPDATE {sh.TABLE} SET status='pending', skip_reason=NULL WHERE code=%s", (CODES[0],))
    b4 = _rows(f"SELECT * FROM {sh.TABLE} ORDER BY code")
    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(sh, "_calendar", lambda start=None: [])
        r = sh.update(now=now, allow_external=False)
    finally:
        mp.undo()
    assert r["ok"] is False and r["retryable"] is True
    assert _rows(f"SELECT * FROM {sh.TABLE} ORDER BY code") == b4


def test_report_only_forward_rows_and_final_freeze():
    _cal(DAYS[:6])
    rows = []
    for d in DAYS[:6]:
        for i in range(5):
            c = CODES[i]
            for sk, ret in (("flow_top5", -1.0), ("all_equal", -2.0)):
                rows.append({"date": d, "strategy": sk, "code": c, "name": "x", "is_forward": 1,
                             "status": "filled", "entry_date": d, "exit_date": d,
                             "ret_pct": ret, "ret_raw": ret, "created_at": d + " 20:00:00",
                             "updated_at": d + " 20:00:00"})
    # 样例行（is_forward=0）：收益再好也不许进统计
    for i in range(5, 8):
        rows.append({"date": DAYS[0], "strategy": "flow_top5", "code": CODES[i], "name": "x",
                     "is_forward": 0, "status": "filled", "ret_pct": 99.0, "ret_raw": 99.0,
                     "created_at": "c", "updated_at": "c"})
    db.upsert_many(sh.TABLE, rows, ["date", "strategy", "code"])
    rep = sh.report(now=_bj(DAYS[6]))
    assert rep["ok"] and rep["n_rows"] == 60 and rep["sample_days"] == 6
    flow = next(x for x in rep["strategies"] if x["key"] == "flow_top5")
    assert (flow["n"], flow["n_days"], flow["avg_ret"]) == (30, 6, -1.0)
    assert flow["verdict"] == "KILL" and rep["stage"] == "interim"
    assert rep["conclusion"] == "KILL" and "冻结" in rep["conclusion_text"]
    assert rep["final"]["conclusion"] == "KILL" and rep["final"]["n"] == 30
    by = {x["key"]: x for x in rep["strategies"]}
    assert by["all_equal"]["verdict"] == "BASELINE" and by["random5"]["verdict"] == "BASELINE"
    assert by["random5"]["n"] > 0
    # 冻结后：拒绝新日期；报告返回冻结的结论；健康报告如实披露
    _mapping(DAYS[6], CODES[:4])
    r = sh.record_day(DAYS[6], now=_bj(DAYS[6]), allow_external=False)
    assert r["ok"] is False and r["finalized"] is True
    rep2 = sh.report(now=_bj(DAYS[6]))
    assert rep2["conclusion"] == "KILL" and rep2["final"]["at"][:10] == DAYS[6]
    assert any(n["code"] == "finalized" for n in rep2["health"]["notices"])
    # 不带样本时：collecting / OBSERVING，不输出结论
    _cleanup()
    rep3 = sh.report(now=_bj("2026-12-20"))
    assert rep3["ok"] and rep3["n_rows"] == 0 and rep3["conclusion"] == "OBSERVING"
    assert rep3["health"]["status"] == "not_started"


def test_health_flags_missing_mapping_days_and_streak():
    _cal(DAYS)
    for d in (DAYS[1], DAYS[2], DAYS[3]):          # 三个映射日都没记
        _mapping(d, CODES[:4])
    now = _bj(DAYS[4], "23:59")
    hl = sh.health(now=now)
    assert hl["status"] == "warn"
    assert hl["missing_record_days"] == [DAYS[1], DAYS[2], DAYS[3]] and hl["missing_streak"] == 3
    assert hl["no_mapping_days"] == [DAYS[0], DAYS[4]]      # 交易日但没有 09:10 映射
    assert any(w["code"] == "missing_streak" for w in hl["warnings"])
    assert hl["progress"]["stage"] == "collecting" and hl["final"] is None
    # 当晚日批还在跑的那天不计入缺记录
    hl2 = sh.health(now=_bj(DAYS[4], "12:00"))
    assert hl2["in_progress_day"] == DAYS[4]


def _seed_verdict_world(ret_flow, ret_all, days=6, per_day=5):
    """直接造前瞻行：每天 per_day 只，flow_top5 收益 ret_flow、all_equal 收益 ret_all。"""
    _cal(DAYS[:days + 1])
    rows = []
    for d in DAYS[:days]:
        for i in range(per_day):
            c = CODES[i]
            for sk, ret in (("flow_top5", ret_flow), ("all_equal", ret_all)):
                rows.append({"date": d, "strategy": sk, "code": c, "name": "x", "is_forward": 1,
                             "status": "filled", "entry_date": d, "exit_date": d,
                             "ret_pct": ret, "ret_raw": ret, "created_at": d + " 20:00:00",
                             "updated_at": d + " 20:00:00"})
    db.upsert_many(sh.TABLE, rows, ["date", "strategy", "code"])


def test_verify_contract_for_monthly_review():
    from app import edge_verify as ev
    meta = next((x for x in ev.SCRIPTS if x[0] == sh.BATCH_KEY), None)
    assert meta is not None and meta[2] == 60 and meta[3] == "已成交笔"
    assert sh.BATCH_KEY not in ev._LOCAL_DB_REQUIRED          # 只读 Postgres，线上不该 SKIPPED
    # ① 仍在采样 ⇒ INSUFFICIENT（样本不足），不是 SKIPPED
    _seed_verdict_world(ret_flow=1.0, ret_all=-3.0, days=2)
    v = sh.verify(now=_bj(DAYS[3]))
    assert v["verdict"] == "INSUFFICIENT" and v["n"] == 10 and v["need"] == 60
    assert v["script"] == sh.BATCH_KEY and v["conclusion"] == "OBSERVING" and v["unit"] == "已成交笔"
    json.dumps(v, ensure_ascii=False, default=str)              # 契约必须可序列化
    # ② 中期查看只许 KILL：即使样本内全胜也只报 INSUFFICIENT（不触发"有结论"推送）
    _cleanup()
    _seed_verdict_world(ret_flow=2.0, ret_all=-3.0)             # 30 笔全胜 / 6 日 ⇒ interim
    v = sh.verify(now=_bj(DAYS[6]))
    assert v["n"] == 30 and v["stage"] == "interim" and v["verdict"] == "INSUFFICIENT"
    # ③ KILL（中期即可）⇒ FAIL，并冻结
    _cleanup()
    _seed_verdict_world(ret_flow=-1.0, ret_all=-3.0)
    v = sh.verify(now=_bj(DAYS[6]))
    assert v["conclusion"] == "KILL" and v["verdict"] == "FAIL" and "不进决策链" in v["detail"]
    # ④ 数据不可读 ⇒ SKIPPED（数据缺失 ≠ 样本不足）
    _cleanup()
    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(sh, "report", lambda now=None: {"ok": False, "error": "读取影子表失败: boom"})
        v = sh.verify(now=_bj(DAYS[3]))
    finally:
        mp.undo()
    assert v["verdict"] == "SKIPPED" and "boom" in v["detail"]
    # ⑤ 结论映射：PASS→PASS；NEAR→PARTIAL；FAIL→FAIL
    for concl, want in (("PASS", "PASS"), ("NEAR", "PARTIAL"), ("FAIL", "FAIL"), ("KILL", "FAIL"),
                        ("OBSERVING", "INSUFFICIENT")):
        mp = pytest.MonkeyPatch()
        try:
            mp.setattr(sh, "report", lambda now=None, c=concl: {
                "ok": True, "stage": "primary", "conclusion": c, "conclusion_text": "t",
                "strategies": [{"key": "flow_top5", "n": 70, "n_days": 14},
                               {"key": "all_equal", "n": 200, "n_days": 14}]})
            assert sh.verify()["verdict"] == want, (concl, want)
        finally:
            mp.undo()


def test_daily_batch_and_cli_are_wired():
    src = open(os.path.join(REPO, "scripts", "daily_batch.py"), encoding="utf-8").read()
    assert '"jin10_map_shadow": (task_jin10_map_shadow' in src
    i0, i1 = src.index("DEFAULT_ORDER = ["), src.index("ALIAS_TASKS = {")
    names = re.findall(r'"([a-z_0-9]+)"', src[i0:i1])
    assert "jin10_map_shadow" in names
    assert names.index("jin10_map_shadow") > names.index("candidate_lab_paper")
    assert names.index("jin10_map_shadow") > names.index("stock_facts_wide")
    assert names.index("jin10_map_shadow") > names.index("backfill")
    assert names.count("jin10_map_shadow") == 1
    cli = open(os.path.join(REPO, "scripts", "jin10_map_shadow.py"), encoding="utf-8").read()
    for a in ("run", "record", "backfill", "update", "report", "health", "dry-run"):
        assert f'"{a}"' in cli
    assert 'default="report"' in cli            # 默认只读：edge_verify 用 `--json` 无参调用
    assert "sh.verify()" in cli
    doc = os.path.join(REPO, "docs", "plans", "PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md")
    text = open(doc, encoding="utf-8").read()
    for must in ("2026-12-21", "0.30%", "≥ 60 笔", "≥ 120 笔", "只允许 **KILL**",
                 "backend/app/jin10_map_shadow.py"):
        assert must in text, must
