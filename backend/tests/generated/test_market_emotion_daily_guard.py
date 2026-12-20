# -*- coding: utf-8 -*-
"""`market_emotion_daily` 写入纪律（MEMORY §2「写入时刻 ≠ 数据所属时刻」遗留项收口，2026-12-20）。

生产库只读核查（55 行）暴露的三件事，这里逐条锁住：
  ① 行键 = **行情所属交易日**（`_price_date()`），回放日（休市 / 盘前 9:15 前 / 缓存还在昨日）不写；
  ② 数据校验（今日实时、非磁盘快照、宽度有效）对 **预判 / 竞价 / 早盘 / 收盘** 四个分支一视同仁
     —— 此前只有收盘受保护，11-11 09:26 把 11-10 的收盘宽度当"今日预判"写了进去并冻结；
  ③ 竞价：窗口放宽到 [9:15, 9:30)（旧上界把 9:25 定稿值排除在外），**没有开盘数据不写**
     （旧实现落了一堆 '0'，让 edge_verify 的「竞价样本 N/20」把 0 值行当成样本）。
  + 对账页把历史脏行标注并剔除出命中率（数据错了 ≠ 预测错了）。
⚠️ 全部用 2099-02 的假日期在本地 SQLite 上跑；连到 PostgreSQL 直接拒绝。
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app.database import db  # noqa: E402

fastapi_testclient = pytest.importorskip("fastapi.testclient")
from app.routers import market as mk  # noqa: E402

BJ = timezone(timedelta(hours=8))
LO, HI = "2099-02-01", "2099-02-28"
D, PD = "2099-02-03", "2099-02-02"          # 周二 / 周一


def _cleanup():
    db.execute("DELETE FROM market_emotion_daily WHERE date BETWEEN %s AND %s", (LO, HI))
    mk._EMOTION_SAVED["date"] = None


@pytest.fixture(autouse=True)
def _sqlite_only():
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    mk._ensure_emotion_table()
    _cleanup()
    yield
    _cleanup()


def _t(monkeypatch, day, hm, price_day=None):
    dt = datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M").replace(tzinfo=BJ)
    monkeypatch.setattr(mk, "_bj_now", lambda: dt)
    monkeypatch.setattr(mk, "_price_date", lambda: price_day or day)


def _val(day, hm, up, down, verdict="分歧/常态", live=True, qasof=None, snap=False, auction=None):
    return {"as_of": f"{day} {hm}", "trading_day": True, "up": up, "down": down,
            "verdict": verdict, "limit_up": 30, "limit_down": 2, "prev_limit_count": 40,
            "prev_limit_today_pct": 1.2, "max_streak": 5, "leader": "000001", "leader_name": "x",
            "has_live": live, "quote_as_of": (f"{day} {hm}" if qasof is None else qasof),
            "quote_from_snapshot": snap, "auction": auction or {}}


def _row(day=D):
    r = db.fetch_one("SELECT * FROM market_emotion_daily WHERE date=%s", (day,))
    return dict(r) if r else {}


def _put(day, **kw):
    row = {"date": day, "created_at": day + " 09:00:00"}
    row.update(kw)
    db.upsert("market_emotion_daily", row, ["date"])


def test_live_data_trustworthy_four_rules():
    ok = _val(D, "09:26", 1000, 3000)
    assert mk._live_data_trustworthy(ok, D) is True
    assert mk._live_data_trustworthy(_val(D, "09:26", 1000, 3000, live=False), D) is False
    assert mk._live_data_trustworthy(_val(D, "09:26", 1000, 3000, snap=True), D) is False
    assert mk._live_data_trustworthy(_val(D, "09:26", None, 3000), D) is False
    assert mk._live_data_trustworthy(_val(D, "09:26", 1000, None), D) is False
    # 缓存冻结在昨日 ⇒ 拒（这是唯一能识别回放的字段）；字段缺失时不改判
    assert mk._live_data_trustworthy(_val(D, "09:26", 1000, 3000, qasof=f"{PD} 15:00"), D) is False
    assert mk._live_data_trustworthy(_val(D, "09:26", 1000, 3000, qasof=""), D) is True
    # 旧名仍指向同一判据
    assert mk._close_data_trustworthy is mk._live_data_trustworthy


def test_auction_has_data():
    assert mk._auction_has_data({"auction": {"up_open": 0, "down_open": 0}}) is False
    assert mk._auction_has_data({"auction": {}}) is False
    assert mk._auction_has_data({}) is False
    assert mk._auction_has_data({"auction": {"up_open": 279, "down_open": 0}}) is True


def test_preview_rejected_while_cache_still_yesterday_then_written_when_live(monkeypatch):
    # 09:26 行情缓存还停在昨日（11-11 的情形）⇒ 不写；磁盘快照恢复 ⇒ 不写；无行情 ⇒ 不写
    _t(monkeypatch, D, "09:26")
    mk._save_emotion_daily(_val(D, "09:26", 3989, 851, verdict="冰点", qasof=f"{PD} 15:00"))
    mk._save_emotion_daily(_val(D, "09:26", 3989, 851, snap=True))
    mk._save_emotion_daily(_val(D, "09:26", None, None, live=False))
    assert _row() == {}
    # 缓存就绪 ⇒ 写入今日预判
    mk._save_emotion_daily(_val(D, "09:27", 2100, 2600, verdict="分歧/常态"))
    r = _row()
    assert r["verdict"] == "分歧/常态" and r["up"] == "2100" and r["down"] == "2600"
    assert r["as_of"] == f"{D} 09:27" and r["date"] == D
    # 首次记录为准：之后的调用不改预判
    mk._save_emotion_daily(_val(D, "09:40", 1500, 3200, verdict="冰点"))
    assert _row()["verdict"] == "分歧/常态" and _row()["up"] == "2100"


def test_replay_day_is_not_written(monkeypatch):
    # 交易日 00:30：`_price_date()` = 上一交易日（手里的价格是昨日收盘）⇒ 不写（10-24 时钟守卫保持）
    _t(monkeypatch, D, "00:30", price_day=PD)
    mk._save_emotion_daily(_val(D, "00:30", 717, 2245))
    assert _row() == {} and _row(PD) == {}


def test_auction_window_and_no_zero_written(monkeypatch):
    auc0 = {"count": 0, "avg_gap": None, "up_open": 0, "down_open": 0, "avg_gap_all": None,
            "total_amount_wan": None}
    auc1 = {"count": 25, "avg_gap": 1.2, "up_open": 1200, "down_open": 3000,
            "avg_gap_all": 0.4, "total_amount_wan": 880000}
    # 09:20 定稿前：开盘价未出 ⇒ 竞价不写、预判也不写（预判从 9:25 起算）
    _t(monkeypatch, D, "09:20")
    mk._save_emotion_daily(_val(D, "09:20", 500, 2000, auction=auc0))
    assert _row() == {}
    # 09:26 定稿后：同一次调用写竞价 + 预判
    _t(monkeypatch, D, "09:26")
    mk._save_emotion_daily(_val(D, "09:26", 1400, 2800, auction=auc1))
    r = _row()
    assert r["auction_as_of"] == f"{D} 09:26" and r["auction_up_open"] == "1200"
    assert r["auction_down_open"] == "3000" and r["auction_count"] == "25"
    assert r["auction_avg_gap"] == "1.2" and r["auction_total_amount_wan"] == "880000"
    assert r["verdict"] == "分歧/常态" and r["up"] == "1400"            # 预判一并记下
    # 窗口内允许覆盖（取最新）
    auc2 = dict(auc1, up_open=1210)
    _t(monkeypatch, D, "09:28")
    mk._save_emotion_daily(_val(D, "09:28", 1410, 2790, auction=auc2))
    assert _row()["auction_up_open"] == "1210" and _row()["up"] == "1400"
    # 09:30 出窗：竞价不再改
    _t(monkeypatch, D, "09:30")
    mk._save_emotion_daily(_val(D, "09:30", 1500, 2700, auction=dict(auc1, up_open=9999)))
    assert _row()["auction_up_open"] == "1210"
    # 缓存冻结在昨日时即使"有开盘数据"也不写（10-26 / 11-11 的垃圾竞价就是这么来的）
    _cleanup()
    _t(monkeypatch, D, "09:26")
    mk._save_emotion_daily(_val(D, "09:26", 4076, 832, qasof=f"{PD} 15:00", auction=auc1))
    assert _row() == {}


def test_close_still_protected_and_preview_preserved(monkeypatch):
    _t(monkeypatch, D, "09:26")
    mk._save_emotion_daily(_val(D, "09:26", 1200, 2800))
    _t(monkeypatch, D, "16:00")
    mk._save_emotion_daily(_val(D, "16:00", None, None, live=False))            # 缓存为空
    mk._save_emotion_daily(_val(D, "16:00", 1200, 2800, qasof=f"{PD} 15:00"))   # 冻结在昨日
    assert _row().get("close_up") is None
    mk._save_emotion_daily(_val(D, "16:00", 3000, 1200, verdict="亢奋"))
    r = _row()
    assert r["close_up"] == "3000" and r["close_down"] == "1200" and r["close_verdict"] == "亢奋"
    assert r["verdict"] == "分歧/常态" and r["up"] == "1200"                    # 预判原值保留


def test_snapshot_am_guards(monkeypatch):
    live = _val(D, "11:30", 1300, 2700, verdict="分歧/常态")
    live["amount_yi"] = None
    monkeypatch.setattr(mk, "market_emotion", lambda: dict(live))
    # 休市/回放（`_price_date()` ≠ 今天）⇒ 不落
    _t(monkeypatch, D, "11:30", price_day=PD)
    assert mk.snapshot_am()["ok"] is False
    # 磁盘快照恢复 ⇒ 不落（宁可「该日未留存」）
    _t(monkeypatch, D, "11:30")
    snap = dict(live, quote_from_snapshot=True)
    monkeypatch.setattr(mk, "market_emotion", lambda: dict(snap))
    assert mk.snapshot_am()["ok"] is False and _row() == {}
    # 今日实时 ⇒ 落早盘定稿
    monkeypatch.setattr(mk, "market_emotion", lambda: dict(live))
    r = mk.snapshot_am()
    assert r["ok"] is True and r["date"] == D
    row = _row()
    assert row["am_as_of"] == f"{D} 11:30" and row["am_up"] == "1300"
    # 幂等
    assert mk.snapshot_am()["skipped"] is True


def test_emotion_review_flags_dirty_rows_and_excludes_them():
    _put("2099-02-02", as_of="2099-02-02 09:26", up="1000", down="3000", verdict="分歧/常态",
         close_as_of="2099-02-02 15:03", close_up="2000", close_down="2000", close_verdict="分歧/常态")
    _put("2099-02-03", as_of="2099-02-03 09:26", up="2000", down="2000", verdict="分歧/常态",   # = 前一日收盘
         close_as_of="2099-02-03 15:03", close_up="2500", close_down="1500", close_verdict="亢奋")
    _put("2099-02-04", as_of="2099-02-04 15:30", up="900", down="3100", verdict="冰点",        # 预判晚于收盘
         close_as_of="2099-02-04 15:03", close_up="900", close_down="3100", close_verdict="冰点")
    _put("2099-02-05", as_of="2099-02-05 09:26", up="1100", down="2900", verdict="冰点",        # 收盘写于盘中
         close_as_of="2099-02-05 11:31", close_up="2100", close_down="1900", close_verdict="亢奋")
    _put("2099-02-06", as_of="2099-02-06 09:26", up="1200", down="2800", verdict="冰点",
         close_as_of="2099-02-06 15:03", close_up="2200", close_down="1800", close_verdict="亢奋")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(mk.router, prefix="/api/market")
    res = TestClient(app).get("/api/market/emotion-review", params={"days": 200})
    assert res.status_code == 200, res.text[:200]
    out = res.json()
    items = {x["date"]: x for x in out["items"] if LO <= x["date"] <= HI}
    assert set(items) == {"2099-02-02", "2099-02-03", "2099-02-04", "2099-02-05", "2099-02-06"}
    assert items["2099-02-02"]["comparable"] is True and items["2099-02-02"]["relation"] == "一致"
    assert items["2099-02-06"]["comparable"] is True and items["2099-02-06"]["relation"] == "偏保守"
    assert items["2099-02-03"]["comparable"] is False and "回放" in items["2099-02-03"]["flag"]
    assert items["2099-02-04"]["comparable"] is False and "晚于收盘" in items["2099-02-04"]["flag"]
    assert items["2099-02-05"]["comparable"] is False and "写于盘中" in items["2099-02-05"]["flag"]
    for d in ("2099-02-03", "2099-02-04", "2099-02-05"):
        assert items[d]["relation"] is None
    s = out["summary"]
    assert (s["stale_preview"], s["late_preview"], s["close_suspect"]) == (1, 1, 1)
    # 这 5 天里可对账 2 天、命中 1 天 —— 脏行不进命中率
    assert s["comparable"] >= 2 and s["hit"] >= 1 and "已剔除" in (out.get("note") or "")
    mine = [x for x in out["items"] if LO <= x["date"] <= HI]
    assert [x["comparable"] for x in mine].count(True) == 2
    assert [x["relation"] for x in mine if x["comparable"]].count("一致") == 1
    # 展示顺序仍是日期降序
    assert [x["date"] for x in mine] == sorted((k for k in items), reverse=True)
    # 前端消费的字段两边对齐
    vue = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "frontend", "src",
                            "views", "Workbench.vue"), encoding="utf-8").read()
    for f in ("it.flag", "summary.stale_preview", "summary.late_preview", "summary.close_suspect",
              "it.relation", "summary.comparable"):
        assert f in vue, f


def test_edge_verify_auction_sample_counts_only_real_data():
    from app import edge_verify as ev
    base = ev.auction_sample_days()
    _put("2099-02-10", auction_as_of="2099-02-10 09:24", auction_count="0", auction_up_open="0",
         auction_down_open="0")
    _put("2099-02-11", auction_as_of="2099-02-11 09:24", auction_count="", auction_up_open=None)
    _put("2099-02-12", auction_as_of="2099-02-12 09:26", auction_count="25", auction_up_open="1200",
         auction_down_open="3000")
    assert ev.auction_sample_days() == base + 1          # 只有 02-12 是真样本


# ── 09:26 专用快照（`snapshot_auction`，调度器 auction_snapshot_loop 调用）──────────

_AUC = {"count": 25, "avg_gap": 1.2, "up_open": 1200, "down_open": 3000,
        "avg_gap_all": 0.4, "total_amount_wan": 880000}


def _live(hm, up, down, verdict="分歧/常态", auction=None, **kw):
    v = _val(D, hm, up, down, verdict=verdict, auction=_AUC if auction is None else auction, **kw)
    v["amount_yi"] = None
    return v


def test_snapshot_auction_refuses_outside_window_and_replay(monkeypatch):
    monkeypatch.setattr(mk, "market_emotion",
                        lambda: _live("09:20", 1400, 2800, auction={"count": 0, "up_open": 0,
                                                                    "down_open": 0}))
    # 9:15~9:24 定稿前：开盘价未出 ⇒ 竞价不写、预判也不写（预判从 9:25 起算）
    _t(monkeypatch, D, "09:20")
    r = mk.snapshot_auction()
    assert r["ok"] is False and "9:25 定稿前不写" in r["error"] and "竞价" in r["error"]
    assert _row() == {}
    # 回放日（`_price_date()` = 上一交易日）⇒ 不落
    _t(monkeypatch, D, "09:26", price_day=PD)
    monkeypatch.setattr(mk, "market_emotion", lambda: _live("09:26", 1400, 2800))
    r = mk.snapshot_auction()
    assert r["ok"] is False and "行情非当日" in r["error"] and _row() == {} and _row(PD) == {}
    # 9:30 出窗：成交额已混入连续竞价，不再补
    _t(monkeypatch, D, "09:30")
    r = mk.snapshot_auction()
    assert r["ok"] is False and "不在竞价窗口" in r["error"] and _row() == {}
    _t(monkeypatch, D, "09:26")
    assert mk.snapshot_auction()["ok"] is True                     # 窗口内正常落库
    assert _row()["auction_up_open"] == "1200"


def test_snapshot_auction_rejects_frozen_cache_then_records_once(monkeypatch):
    monkeypatch.setattr(mk, "market_emotion", lambda: _live("09:26", 3989, 851, qasof=f"{PD} 15:00"))
    _t(monkeypatch, D, "09:26")
    r = mk.snapshot_auction()                                      # 缓存冻结在昨日（11-11 的情形）
    assert r["ok"] is False and "行情非当日实时" in r["error"] and _row() == {}
    monkeypatch.setattr(mk, "market_emotion", lambda: _live("09:26", 1400, 2800))
    r = mk.snapshot_auction()
    assert r["ok"] is True and r["skipped"] is False and r["date"] == D
    assert r["auction_as_of"] == f"{D} 09:26" and r["as_of"] == f"{D} 09:26"
    assert (r["up"], r["down"], r["verdict"]) == ("1400", "2800", "分歧/常态")
    assert r["auction_up_open"] == "1200" and r["auction_down_open"] == "3000"
    # 当日两项都有 ⇒ 幂等跳过（调度器 mark_done 之前的手工重跑 / 重启也不会再写）
    monkeypatch.setattr(mk, "market_emotion",
                        lambda: pytest.fail("已记录就不该再算行情"))
    r2 = mk.snapshot_auction()
    assert r2["ok"] is True and r2["skipped"] is True and _row()["up"] == "1400"


def test_snapshot_auction_light_cache_paths(monkeypatch):
    """`market_emotion()` 命中 120s 轻缓存时不会自己落库 ⇒ 必须显式再落；定稿前的缓存要作废重算。"""
    monkeypatch.setattr(mk, "_emotion_light", {"ts": 0.0, "val": None})
    calls = []
    pre = _live("09:24", 900, 3100, verdict="冰点",
                auction={"count": 0, "up_open": 0, "down_open": 0})   # 定稿前：开盘价未出
    fresh = _live("09:26", 1400, 2800)

    def emotion():
        calls.append(mk._emotion_light["ts"])
        # 模拟轻缓存：ts 新鲜 ⇒ 返回缓存里的读数；ts 被作废（0.0）⇒ 重算返回 fresh
        return dict(fresh if mk._emotion_light["ts"] == 0.0 else (mk._emotion_light["val"] or pre))

    monkeypatch.setattr(mk, "market_emotion", emotion)
    _t(monkeypatch, D, "09:26")
    mk._emotion_light.update(ts=123.0, val=pre)                     # 决策卡 09:24 刚算过（save=False）
    r = mk.snapshot_auction()
    assert calls == [123.0, 0.0] and len(calls) == 2                # 第二次是作废缓存后的重算
    assert r["ok"] is True and r["as_of"] == f"{D} 09:26" and r["verdict"] == "分歧/常态"
    assert _row()["up"] == "1400" and _row()["auction_up_open"] == "1200"
    # 缓存里已是定稿后的读数（页面 / 决策卡刚算过）⇒ 直接拿它显式落库，不重算
    _cleanup()
    calls.clear()
    mk._emotion_light.update(ts=456.0, val=fresh)
    r = mk.snapshot_auction()
    assert calls == [456.0] and r["ok"] is True and _row()["verdict"] == "分歧/常态"
