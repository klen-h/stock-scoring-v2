# -*- coding: utf-8 -*-
"""P1 影子台账 · 采集链路边界（2026-12-20 加固）。

覆盖：首次记录为准/漂移披露、事实宽表缺日不记退化选股、查询失败=可重试、样例行不进前瞻、
日历为空不改任何行、交易日历缺口保持 pending、无价宽限、回填幂等、报告只认前瞻行、
健康诊断（断档/连续缺记录/部分策略缺/久未回填/上游无扫描/补录披露/日批进行中）、自愈补录。
"""
import pytest

import lab_testkit as kit
from app import candidate_lab as lab
from app import candidate_lab_shadow as sh
from app.database import db

DAY = kit.DAYS[0]          # 2027-01-04（前瞻起点之后）
CAL = kit.DAYS


# ───────────────────────── record_day ─────────────────────────

def test_record_first_write_is_frozen_and_drift_reported(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.patch_sources(monkeypatch, {DAY: kit.cands(8)})
        r1 = sh.record_day(DAY)
        assert r1["ok"] and r1["forward"] and r1["complete"]
        # 全买 8 + 其余 7 个策略各 5（行业各不相同 ⇒ 行业分散也是 5）
        assert r1["rows"] == 43
        assert r1["by_strategy"]["all_equal"] == 8 and r1["by_strategy"]["conf_top5"] == 5
        rows = db.fetch(f"SELECT * FROM {sh.TABLE} WHERE date=%s", (DAY,))
        assert len(rows) == 43 and all(int(r["is_forward"]) == 1 for r in rows)
        assert {str(r["status"]) for r in rows} == {"pending"}
        # 模拟"已回填"：再跑记录不能把它冲掉
        db.execute(f"UPDATE {sh.TABLE} SET status='filled', ret_pct=9.99 WHERE date=%s "
                   f"AND strategy='conf_top5' AND code='990001'", (DAY,))
        # 上游候选集晚到：多了一只置信度最高的票 ⇒ 与首次记录不一致
        more = kit.cands(8) + [{"code": "990009", "name": "T9", "confidence": 99.0, "strategies": []}]
        kit.patch_sources(monkeypatch, {DAY: more})
        r2 = sh.record_day(DAY)
        assert r2["ok"] and r2["rows"] == 0 and not r2["complete"]
        assert "990009" in r2["drift"]["conf_top5"]["added"]
        assert "990005" in r2["drift"]["conf_top5"]["removed"]
        assert "conf_top5" in r2["frozen"]
        rows2 = db.fetch(f"SELECT * FROM {sh.TABLE} WHERE date=%s", (DAY,))
        assert len(rows2) == 43                        # 不增不删
        kept = next(r for r in rows2 if r["strategy"] == "conf_top5" and r["code"] == "990001")
        assert kept["status"] == "filled" and float(kept["ret_pct"]) == 9.99
    finally:
        kit.cleanup()


def test_record_facts_missing_day_skips_fact_strategies_then_fills(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.patch_sources(monkeypatch, {DAY: kit.cands(8)}, avail=False)
        r1 = sh.record_day(DAY)
        assert r1["ok"] and not r1["complete"]
        assert r1["facts_missing"] == ["score_top5", "flow_top5", "conf_div5"]
        assert r1["rows"] == 43 - 15 and r1["by_strategy"]["score_top5"] == 0
        assert kit.count(f"SELECT COUNT(*) AS c FROM {sh.TABLE} WHERE date=%s "
                         f"AND strategy='score_top5'", (DAY,)) == 0
        # 事实宽表到位后重跑：只补缺的三个策略，已有策略冻结不动
        kit.patch_sources(monkeypatch, {DAY: kit.cands(8)}, avail=True)
        r2 = sh.record_day(DAY)
        assert r2["ok"] and r2["rows"] == 15 and r2["complete"] and not r2["drift"]
        assert r2["by_strategy"]["conf_top5"] == 5 and not r2["facts_missing"]
        assert kit.count(f"SELECT COUNT(*) AS c FROM {sh.TABLE} WHERE date=%s", (DAY,)) == 43
    finally:
        kit.cleanup()


def test_record_query_failures_are_retryable_not_empty(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.patch_sources(monkeypatch, {DAY: kit.cands(8)}, avail=None)      # 查询失败 ≠ 缺日
        r = sh.record_day(DAY)
        assert not r["ok"] and r["retryable"] and "stock_facts_wide" in r["error"]

        def boom(start, end):
            raise RuntimeError("db down")
        monkeypatch.setattr(lab, "load_candidates", boom)
        r2 = sh.record_day(DAY)
        assert not r2["ok"] and r2["retryable"] and "strategy_results" in r2["error"]

        monkeypatch.setattr(lab, "load_candidates", lambda s, e: ({}, {"days": 0}))
        r3 = sh.record_day(DAY)
        assert not r3["ok"] and not r3["retryable"] and "无候选记录" in r3["error"]
        assert kit.count(f"SELECT COUNT(*) AS c FROM {sh.TABLE} WHERE date=%s", (DAY,)) == 0
    finally:
        kit.cleanup()


def test_record_sample_day_before_forward_start_is_not_forward(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.patch_sources(monkeypatch, {"2026-12-18": kit.cands(8)})
        r = sh.record_day("2026-12-18")
        assert r["ok"] and not r["forward"]
        n = kit.count(f"SELECT COUNT(*) AS c FROM {sh.TABLE} WHERE date='2026-12-18' AND is_forward=0")
        assert n == r["rows"] == 43
    finally:
        db.execute(f"DELETE FROM {sh.TABLE} WHERE date='2026-12-18' AND code LIKE '9900%'")


# ───────────────────────── _resolve_row（纯函数） ─────────────────────────

def _row(date, code, off=1, hold=5, gap=None):
    return {"date": date, "code": code, "entry_offset": off, "hold_days": hold,
            "gap_filter": gap, "status": "pending", "skip_reason": None,
            "entry_date": None, "entry_price": None, "exit_date": None,
            "exit_price": None, "ret_pct": None}


def _px(opens, closes):
    return {CAL[i]: {"open": o, "close": c} for i, (o, c) in enumerate(zip(opens, closes))}


def _resolve(row, prices, n_cal=10):
    cal = CAL[:n_cal]
    return sh._resolve_row(row, prices, cal, {d: i for i, d in enumerate(cal)}, n_cal - 1)


def test_resolve_filled_uses_t1_open_and_hold_close_with_cost():
    px = _px([10.0] * 10, [10.0, 10.5, 10.6, 10.7, 10.8, 11.0, 11.0, 11.0, 11.0, 11.0])
    px[CAL[1]]["open"] = 10.2
    r = _row(CAL[0], "x")
    assert _resolve(r, {"x": px}) == "filled"
    assert r["entry_date"] == CAL[1] and r["exit_date"] == CAL[5]
    want = ((11.0 / 10.2) * (1 - lab._TOTAL_COST) - 1) * 100
    assert abs(r["ret_pct"] - round(want, 2)) < 0.006 and r["status"] == "filled"


def test_resolve_gap_filter_skips_only_the_filtered_row():
    px = _px([10.0] * 10, [10.0, 10.5, 10.6, 10.7, 10.8, 11.0, 11.0, 11.0, 11.0, 11.0])
    px[CAL[1]]["open"] = 10.9                        # 较信号日收盘 10.5 高开 3.8%
    g = _row(CAL[0], "x", gap=0.03)
    assert _resolve(g, {"x": px}) == "skipped" and g["skip_reason"] == "gap_gt_3_pct"
    n = _row(CAL[0], "x")
    assert _resolve(n, {"x": px}) == "filled"        # 同一只票，无过滤的策略照常成交


def test_resolve_missing_price_waits_for_grace_then_skips():
    px = _px([10.0] * 10, [10.0] * 10)
    # 入场日停牌（无 bar）：刚过 1 个交易日 ⇒ 再等等；过了宽限期 ⇒ entry_no_price
    r = _row(CAL[0], "x")
    assert _resolve(r, {"x": {CAL[0]: px[CAL[0]], CAL[2]: px[CAL[2]],
                              CAL[3]: px[CAL[3]]}}, n_cal=3) == "pending"
    assert _resolve(r, {"x": {CAL[0]: px[CAL[0]], CAL[4]: px[CAL[4]],
                              CAL[5]: px[CAL[5]]}}) == "skipped"
    assert r["skip_reason"] == "entry_no_price" and r["entry_price"] is None
    # 退出日停牌（已入场）：退出日就是最新日 ⇒ 等等；过宽限期 ⇒ exit_no_price（整笔不计）
    e = _row(CAL[0], "x")
    filled = {CAL[i]: px[CAL[i]] for i in range(0, 5)}
    assert _resolve(e, {"x": filled}, n_cal=6) == "pending"
    assert _resolve(e, {"x": filled}) == "skipped" and e["skip_reason"] == "exit_no_price"


def test_resolve_immature_and_entry_not_reached_stay_pending():
    px = _px([10.0] * 10, [10.0] * 10)
    r = _row(CAL[0], "x")
    assert _resolve(r, {"x": px}, n_cal=1) == "pending"     # 入场日还没到
    assert _resolve(r, {"x": px}, n_cal=5) == "pending"     # 第 5 日收盘还没到
    t2 = _row(CAL[0], "x", off=2)
    assert _resolve(t2, {"x": px}, n_cal=6) == "pending"    # T+2 入场：退出日顺延
    assert _resolve(t2, {"x": px}, n_cal=7) == "filled" and t2["entry_date"] == CAL[2]


def test_resolve_signal_date_outside_calendar(monkeypatch):
    r = _row("2027-01-09", "x")                       # 周六：真·非交易日
    monkeypatch.setattr(sh, "_is_trading_day", lambda d: False)
    cal = CAL[:5]
    assert sh._resolve_row(r, {}, cal, {d: i for i, d in enumerate(cal)}, 4) == "skipped"
    assert r["skip_reason"] == "non_trading_day"
    g = _row("2027-01-06", "x")                       # 交易日却不在日历 ⇒ 行情缺口
    monkeypatch.setattr(sh, "_is_trading_day", lambda d: True)
    cal2 = [CAL[0], CAL[1], CAL[3]]
    assert sh._resolve_row(g, {}, cal2, {d: i for i, d in enumerate(cal2)}, 2) == "pending"
    assert g["status"] == "pending"


# ───────────────────────── update_shadow（SQLite 端到端） ─────────────────────────

def test_update_shadow_e2e_and_idempotent():
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal()
        flat = {d: (10.0, 10.0) for d in CAL}
        gap = dict(flat)
        gap[CAL[1]] = (10.5, 10.0)                     # 入场日高开 5%
        kit.seed_stock("990001", flat)
        kit.seed_stock("990002", gap)
        kit.seed_shadow("conf_top5", "990001", CAL[0])
        kit.seed_shadow("conf_top5", "990002", CAL[0])
        kit.seed_shadow("conf_top5_gap3", "990002", CAL[0], gap=0.03)
        r = sh.update_shadow(now=kit.bj("2027-01-16"))
        assert r["ok"] and (r["checked"], r["filled"], r["skipped"], r["pending"]) == (3, 2, 1, 0)
        rows = {(x["strategy"], x["code"]): x for x in db.fetch(
            f"SELECT * FROM {sh.TABLE} WHERE date=%s", (CAL[0],))}
        a = rows[("conf_top5", "990001")]
        assert a["status"] == "filled" and a["entry_date"] == CAL[1] and a["exit_date"] == CAL[5]
        assert rows[("conf_top5", "990002")]["status"] == "filled"       # 无过滤的照常成交
        assert rows[("conf_top5_gap3", "990002")]["skip_reason"] == "gap_gt_3_pct"
        first_at = a["updated_at"]
        # 重跑：没有任何 pending ⇒ 不写库，已成交行原样
        r2 = sh.update_shadow(now=kit.bj("2027-01-16"))
        assert r2["ok"] and r2["checked"] == 0 and r2["changed"] == 0
        a2 = db.fetch_one(f"SELECT updated_at FROM {sh.TABLE} WHERE date=%s AND strategy='conf_top5' "
                          f"AND code='990001'", (CAL[0],))
        assert a2["updated_at"] == first_at
    finally:
        kit.cleanup()


def test_update_shadow_empty_calendar_changes_nothing():
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_shadow("conf_top5", "990001", CAL[0])
        r = sh.update_shadow(now=kit.bj("2027-01-16"))          # 没有 sh000001 日线
        assert not r["ok"] and r["retryable"] and "交易日历不可用" in r["error"]
        row = db.fetch_one(f"SELECT status FROM {sh.TABLE} WHERE date=%s", (CAL[0],))
        assert row["status"] == "pending"                       # 旧实现会把它判成 non_trading_day
    finally:
        kit.cleanup()


# ───────────────────────── report ─────────────────────────

def test_report_counts_only_forward_rows():
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal()
        kit.seed_stock("990001", {d: (10.0, 10.0) for d in CAL})
        kit.seed_stock("990002", {d: (10.0, 10.0) for d in CAL})
        kit.seed_shadow("conf_top5", "990001", CAL[0], status="filled", created="2027-01-04 20:00:00")
        db.execute(f"UPDATE {sh.TABLE} SET entry_date=%s, entry_price=10, exit_date=%s, exit_price=10.5, "
                   f"ret_pct=4.7 WHERE date=%s", (CAL[1], CAL[5], CAL[0]))
        # 样例行：日期在前瞻起点之前
        kit.seed_shadow("conf_top5", "990001", "2026-12-18", is_forward=0, status="filled",
                        created="2026-12-18 20:00:00")
        # 脏行：日期在前瞻窗口内却 is_forward=0（正常不会出现）⇒ 也绝不能进裁决
        kit.seed_shadow("conf_top5", "990002", CAL[1], is_forward=0, status="filled",
                        created="2027-01-05 20:00:00")
        db.execute(f"UPDATE {sh.TABLE} SET ret_pct=999 WHERE date=%s AND is_forward=0 AND code='990002'",
                   (CAL[1],))
        rep = sh.report(now=kit.bj("2027-01-16"))
        assert rep["ok"] and rep["n_rows"] == 1 and rep["sample_days"] == 1 and rep["go"] == []
        m = next(x for x in rep["strategies"] if x["key"] == "conf_top5")
        assert m["n"] == 1 and m["n_rows"] == 1 and m["signal_days"] == 1
        assert abs(m["avg_ret"] - 4.7) < 1e-6 and m["verdict"] == "INSUFFICIENT"
        assert sum(x["n_rows"] for x in rep["strategies"]) == 1
    finally:
        db.execute(f"DELETE FROM {sh.TABLE} WHERE date='2026-12-18' AND code LIKE '9900%'")
        kit.cleanup()


# ───────────────────────── health ─────────────────────────

def _codes(hl):
    return [w["code"] for w in hl["warnings"]], [n["code"] for n in hl["notices"]]


def test_health_not_started_and_calendar_unavailable():
    kit.ensure_tables()
    kit.cleanup()
    try:
        h0 = sh.health(now=kit.bj("2026-12-20"))
        assert h0["status"] == "not_started" and h0["forward_rows"] == 0
        h1 = sh.health(now=kit.bj("2027-01-06"))          # 过了起点却没有日历
        w, _ = _codes(h1)
        assert h1["status"] == "warn" and "calendar_unavailable" in w
    finally:
        kit.cleanup()


def test_health_ok_when_every_scan_day_is_recorded(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal(CAL[:2])
        for d in CAL[:2]:
            kit.seed_scan(d)
            kit.patch_sources(monkeypatch, {d: kit.cands(8)})
            assert sh.record_day(d)["ok"]
        h = sh.health(now=kit.bj("2027-01-06 10:00"))
        w, n = _codes(h)
        assert h["status"] == "ok" and not w
        assert h["forward_days"] == 2 and h["forward_rows"] == 86 and h["sample_rows"] == 0
        assert h["scan_days"] == 2 and h["missing_record_days"] == [] and h["missing_streak"] == 0
        assert h["last_record_day"] == CAL[1] and h["trading_days_elapsed"] == 2
        assert h["progress"]["conf_top5"]["signal_days"] == 2
        assert h["est_first_verdict"]["date"] and "not_started" not in n
    finally:
        kit.cleanup()


def test_health_flags_missing_partial_stale_and_late(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        week3 = ["2027-01-18", "2027-01-19", "2027-01-20", "2027-01-21", "2027-01-22"]
        kit.seed_cal(CAL + week3)                          # 15 个交易日
        for d in CAL[:3]:
            kit.seed_scan(d)                               # 只有前 3 天有候选扫描
        kit.patch_sources(monkeypatch, {CAL[0]: kit.cands(8)})
        assert sh.record_day(CAL[0], now=kit.bj(CAL[0], "20:30"))["ok"]
        # 第 2 天当时事实宽表缺行 ⇒ 只记了一部分；第 3 天由次日补录（写入晚于信号日）
        kit.patch_sources(monkeypatch, {CAL[1]: kit.cands(8)}, avail=False)
        assert sh.record_day(CAL[1], now=kit.bj(CAL[1], "20:30"))["ok"]
        kit.patch_sources(monkeypatch, {CAL[2]: kit.cands(8)}, avail=True)
        assert sh.record_day(CAL[2], now=kit.bj(CAL[3], "09:00"))["ok"]
        # 全部回填，只留一行一直 pending ⇒ 久未回填
        db.execute(f"UPDATE {sh.TABLE} SET status='filled' WHERE date <= %s", (CAL[2],))
        db.execute(f"UPDATE {sh.TABLE} SET status='pending' WHERE date=%s "
                   f"AND strategy='conf_top5' AND code='990001'", (CAL[0],))
        h = sh.health(now=kit.bj("2027-01-25 10:00"))
        w, n = _codes(h)
        assert h["status"] == "warn"
        assert h["partial_strategy_days"] == {CAL[1]: ["conf_div5", "flow_top5", "score_top5"]}
        assert "partial_strategy_days" in w and "stale_pending" in w and h["stale_pending"] == 1
        assert "late_recorded" in n and h["late_recorded_days"] == [CAL[2]]
        # 上游 12 个交易日没有扫描 ⇒ 只提示，不算断档
        assert h["no_scan_days"] == CAL[3:] + week3 and "no_scan_days" in n
        assert "missing_record_days" not in w and "missing_streak" not in w
    finally:
        kit.cleanup()


def test_health_consecutive_missing_is_an_explicit_warning(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal(CAL[:3])
        for d in CAL[:3]:
            kit.seed_scan(d)
        kit.patch_sources(monkeypatch, {CAL[0]: kit.cands(8)})
        assert sh.record_day(CAL[0])["ok"]
        h = sh.health(now=kit.bj("2027-01-07 10:00"))
        w, _ = _codes(h)
        assert h["missing_streak"] == 2 and "missing_streak" in w
        text = next(x["text"] for x in h["warnings"] if x["code"] == "missing_streak")
        assert "连续 2 个交易日无前瞻记录" in text
    finally:
        kit.cleanup()


def test_health_todays_batch_in_progress_is_not_a_gap(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal(CAL[:2])
        for d in CAL[:2]:
            kit.seed_scan(d)
        kit.patch_sources(monkeypatch, {CAL[0]: kit.cands(8)})
        assert sh.record_day(CAL[0])["ok"]
        h1 = sh.health(now=kit.bj("2027-01-05 21:00"))     # 当晚日批可能还在跑
        assert h1["in_progress_day"] == CAL[1] and h1["missing_record_days"] == []
        assert not [x for x in h1["warnings"] if x["code"] == "missing_record_days"]
        h2 = sh.health(now=kit.bj("2027-01-06 09:00"))     # 次日仍未记录 ⇒ 明确告警
        assert h2["in_progress_day"] is None and h2["missing_record_days"] == [CAL[1]]
    finally:
        kit.cleanup()


# ───────────────────────── backfill_missing ─────────────────────────

def test_backfill_missing_heals_whole_and_partial_days(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        for d in CAL[:3]:
            kit.seed_scan(d)
        kit.patch_sources(monkeypatch, {CAL[0]: kit.cands(8)})
        assert sh.record_day(CAL[0])["ok"]
        kit.patch_sources(monkeypatch, {CAL[1]: kit.cands(8)}, avail=False)
        assert sh.record_day(CAL[1])["ok"]                 # 部分策略缺
        # CAL[2] 整天没记（当晚任务失败）
        by_day = {CAL[0]: kit.cands(8), CAL[1]: kit.cands(8), CAL[2]: kit.cands(8)}
        kit.patch_sources(monkeypatch, by_day, avail=True)
        assert sh.backfill_missing(now=kit.bj("2026-12-20"))["note"]      # 起点未到 ⇒ 无需补录
        r = sh.backfill_missing(now=kit.bj("2027-01-06"))
        assert r["ok"] and r["missing"] == [CAL[1], CAL[2]] and r["days"] == [CAL[1], CAL[2]]
        assert r["failed"] == [] and r["recorded"] == 15 + 43
        for d in CAL[:3]:
            assert kit.count(f"SELECT COUNT(DISTINCT strategy) AS c FROM {sh.TABLE} WHERE date=%s", (d,)) == 8
        # 再跑一次：没有缺口 ⇒ 不写
        r2 = sh.backfill_missing(now=kit.bj("2027-01-06"))
        assert r2["ok"] and r2["missing"] == [] and r2["recorded"] == 0
    finally:
        kit.cleanup()


def test_backfill_missing_is_capped_to_most_recent(monkeypatch):
    kit.ensure_tables()
    kit.cleanup()
    try:
        for d in CAL:
            kit.seed_scan(d)
        kit.patch_sources(monkeypatch, {d: kit.cands(8) for d in CAL})
        r = sh.backfill_missing(max_run=4, now=kit.bj("2027-01-16"))
        assert r["ok"] and r["missing"] == CAL and r["days"] == CAL[-4:]
        assert r["recorded"] == 4 * 43
    finally:
        kit.cleanup()


def test_backfill_records_are_marked_late_for_review(monkeypatch):
    """补录只发生在信号日之后 ⇒ health 必须把这些日子列出来供人工复核。"""
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal(CAL[:1])
        kit.seed_scan(CAL[0])
        kit.patch_sources(monkeypatch, {CAL[0]: kit.cands(8)})
        r = sh.backfill_missing(now=kit.bj(CAL[1], "09:00"))     # 信号日次日上午补录
        assert r["days"] == [CAL[0]]
        row = db.fetch_one(f"SELECT created_at FROM {sh.TABLE} WHERE date=%s LIMIT 1", (CAL[0],))
        assert str(row["created_at"])[:10] == CAL[1]
        h = sh.health(now=kit.bj(CAL[1], "10:00"))
        assert h["late_recorded_days"] == [CAL[0]]
        assert h["missing_record_days"] == [] and h["status"] == "ok"
    finally:
        kit.cleanup()
