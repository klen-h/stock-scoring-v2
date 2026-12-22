# -*- coding: utf-8 -*-
"""消息映射候选池（2026-12-20）：拍平标记 + 同步/移除/到期/去重排序/来源去重/推送标记。

⚠️ 纪律：全部用**假代码（9901xx~9904xx）+ 未来日期（2099-01）** —— 即使本地门禁库里
   有真实数据也互不影响，清理按日期区间精确删除；连到 PostgreSQL（生产库）直接拒绝运行
   （MEMORY §5 事故记录：旧版夹具对真实代码/真实日期做 DELETE）。
"""
import datetime as _dt
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import watch_radar as wr  # noqa: E402
from app.database import db  # noqa: E402

DAY = "2099-01-12"          # 周一：首个映射日
DAY2 = "2099-01-13"         # 周二：新的映射日
LO, HI = "2099-01-01", "2099-01-31"
FAKE = ("990101", "990102", "990103", "990199", "990301")
THEMES = [
    {"title": "主线A", "direction": "利好", "groups": [
        {"name": "G1", "stocks": [
            {"code": "990101", "name": "甲", "industry": "银行", "note": "受益"},
            {"code": "990102", "name": "乙"}]}]},
    {"title": "主线B", "direction": "中性", "groups": [
        {"name": "G2", "stocks": [{"code": "990103", "name": "丙"}]}]},
]


def _add_weekdays(d: str, n: int) -> str:
    x = _dt.date.fromisoformat(d)
    while n > 0:
        x += _dt.timedelta(days=1)
        if x.weekday() < 5:
            n -= 1
    return x.strftime("%Y-%m-%d")


def _weekday_calendar(mp):
    """测试不依赖外部交易日历（2099 年没有日历数据）。"""
    from app.flash import rules as fr
    mp.setattr(fr, "is_trading_day", lambda d: d.weekday() < 5)


def _cleanup():
    for t in (wr._T_NEWS, wr._T_ROTATION, "jin10_stock_map"):
        db.execute(f"DELETE FROM {t} WHERE date>=%s AND date<=%s", (LO, HI))
    ph = ",".join(["%s"] * len(FAKE))
    db.execute(f"DELETE FROM {wr._T_TARGET} WHERE code IN ({ph})", FAKE)


@pytest.fixture(autouse=True)
def _sqlite_only():
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    wr.ensure_tables()
    _cleanup()
    wr._STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
    yield
    _cleanup()
    wr._STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})


def _put_mapping(date, themes):
    from app import jin10_stock_map as jsm
    jsm._ensure()
    db.upsert(jsm._TABLE, {
        "date": date, "summary": "测", "themes_json": json.dumps(themes, ensure_ascii=False),
        "n_themes": len(themes), "n_stocks": 3, "dropped": 0, "raw": "",
        "created_at": date + " 09:10:00",
    }, ["date"])


def _put_news(date, code, **kw):
    row = {"date": date, "code": code, "name": code, "theme": "", "direction": "",
           "group_name": "", "industry": "", "note": "", "reason": "消息映射",
           "priority": 100.0, "expire_date": _add_weekdays(date, 3),
           "removed": 0, "created_at": date + " 09:10:00"}
    row.update(kw)
    db.upsert(wr._T_NEWS, row, ["date", "code"])


def _put_rot(date, code, **kw):
    row = {"date": date, "code": code, "name": code, "plate": "", "stage": "",
           "phase": "", "reason": "题材启动", "priority": 100.0,
           "expire_date": _add_weekdays(date, 3), "entry_price": None,
           "latest_price": None, "t1_pct": None, "t3_pct": None,
           "created_at": date + " 09:10:00", "removed": 0}
    row.update(kw)
    db.upsert(wr._T_ROTATION, row, ["date", "code"])


def _count_news_calls(mp):
    """统计对 watch_news 表的往返次数（验证批量化：与票数无关）。"""
    calls = {"fetch": 0, "fetch_one": 0, "upsert": 0, "upsert_many": 0}
    for name in calls:
        orig = getattr(db, name)

        def _wrap(n, o):
            def w(*a, **k):
                if a and isinstance(a[0], str) and wr._T_NEWS in a[0]:
                    calls[n] += 1
                return o(*a, **k)
            return w
        mp.setattr(db, name, _wrap(name, orig))
    return calls


# ───────────────────────── 纯函数 ─────────────────────────
def test_flatten_news_map_marks_and_dedup():
    mp = {"themes": [
        {"title": "主线A", "direction": "利好", "groups": [
            {"name": "分组1", "stocks": [
                {"code": "600001", "name": "甲", "industry": "银行", "note": "出口受益"},
                {"code": "bad", "name": "无效"},
            ]},
            {"name": "分组2", "stocks": [{"code": "600002", "name": "乙"}]},
        ]},
        {"title": "主线B", "direction": "利空", "groups": [
            {"name": "分组3", "stocks": [
                {"code": "600001", "name": "甲重复"},      # 跨主题去重
                {"code": "600003", "name": "丙"},
            ]},
        ]},
    ]}
    items = wr.flatten_news_map(mp)
    assert [x["code"] for x in items] == ["600001", "600002", "600003"]
    assert items[0]["reason"] == "消息映射"
    assert items[0]["theme"] == "主线A" and items[0]["direction"] == "利好"
    assert items[0]["group_name"] == "分组1" and items[0]["note"] == "出口受益"
    assert items[0]["priority"] > items[1]["priority"] > items[2]["priority"]


def test_expire_date_n_uses_trading_days(monkeypatch):
    _weekday_calendar(monkeypatch)
    # 周五 12-18 + 3 交易日 ⇒ 12-23（跳过周末）
    assert wr._expire_date_n("2026-12-18", 3) == "2026-12-23"
    assert wr._expire_date_n("2026-12-18", 1) == "2026-12-21"


# ───────────────────────── 同步：幂等 / 批量 / 移除保留 / 重入 ─────────────────────────
def test_sync_news_pool_end_to_end(monkeypatch):
    _weekday_calendar(monkeypatch)
    clock = {"t": DAY + " 09:10:00"}
    monkeypatch.setattr(wr, "_now", lambda: clock["t"])
    _put_mapping(DAY, THEMES)
    # 昨日映射里有、今日名单里没有的票 ⇒ 同日重跑必须被清掉（prune）
    _put_news(DAY, "990199")
    calls = _count_news_calls(monkeypatch)
    exp = _add_weekdays(DAY, 3)

    r = wr.sync_news(DAY)
    assert r["ok"] and r["stored"] == 3 and r["date"] == DAY and r["expire_date"] == exp
    assert r["shifted"] is False and r["n_mapped"] == 3
    # 往返次数与票数无关：1 次读旧行 + 1 次批量写（旧实现是 3×2=6 次）
    # （SQLite 分支的 upsert_many 内部逐条复用 upsert，属本地文件库，无远程往返）
    assert calls["fetch"] == 1 and calls["fetch_one"] == 0 and calls["upsert_many"] == 1
    assert calls["upsert"] == (0 if getattr(db, "is_postgres", False) else 3)
    stale = db.fetch_one(f"SELECT 1 AS x FROM {wr._T_NEWS} WHERE date=%s AND code=%s",
                         (DAY, "990199"))
    assert not stale, "不在当日名单里的旧行应被清理"

    # 幂等重跑：行数不变、created_at 保留首次入池时间（不被刷新）
    clock["t"] = DAY + " 15:00:00"
    r2 = wr.sync_news(DAY)
    assert r2["ok"] and r2["stored"] == 3
    rows = db.fetch(f"SELECT code, created_at FROM {wr._T_NEWS} WHERE date=%s", (DAY,))
    assert len(rows) == 3
    assert {x["created_at"] for x in rows} == {DAY + " 09:10:00"}

    rows = wr._news_rows(DAY)
    assert [x["code"] for x in rows] == ["990101", "990102", "990103"]
    assert rows[0]["reason"] == "消息映射"
    assert rows[0]["tags"] == ["消息映射", "利好", "主线A"]
    assert rows[0]["source"] == "news"
    assert rows[0]["direction"] == "利好" and rows[0]["theme"] == "主线A"
    assert rows[0]["group"] == "G1" and rows[0]["signal_date"] == DAY
    assert rows[0]["expire_date"] == exp

    # 移除（软删除）→ 不再展示；同日重新 sync（走批量路径）不复活
    rm = wr.remove_news("990101")
    assert rm["ok"] and rm["n"] == 1
    assert [x["code"] for x in wr._news_rows(DAY)] == ["990102", "990103"]
    wr.sync_news(DAY)
    assert "990101" not in [x["code"] for x in wr._news_rows(DAY)]

    # 请求日没有映射 ⇒ 回退最近映射日：shifted=True、不产生该日的行
    r3 = wr.sync_news(DAY2)
    assert r3["ok"] and r3["shifted"] is True and r3["date"] == DAY
    assert r3["requested_date"] == DAY2
    n_day2 = db.fetch_one(f"SELECT COUNT(*) AS n FROM {wr._T_NEWS} WHERE date=%s", (DAY2,))
    assert int(n_day2["n"]) == 0

    # 新映射日的新记录仍可入池（不受旧日移除影响）；同一代码取最新映射日
    _put_mapping(DAY2, [{"title": "主线C", "direction": "利好", "groups": [
        {"name": "G3", "stocks": [{"code": "990101", "name": "甲"}]}]}])
    r4 = wr.sync_news(DAY2)
    assert r4["ok"] and r4["stored"] == 1 and r4["date"] == DAY2 and r4["shifted"] is False
    got = [(x["code"], x["signal_date"]) for x in wr._news_rows(DAY2)]
    assert got == [("990101", DAY2), ("990102", DAY), ("990103", DAY)]
    assert wr._news_rows(DAY2)[0]["tags"] == ["消息映射", "利好", "主线C"]


def test_sync_news_batch_failure_falls_back_per_row(monkeypatch):
    """批量是单事务：整批失败时退回逐条写入，不能让一天的消息池整批丢失。"""
    _weekday_calendar(monkeypatch)
    _put_mapping(DAY, THEMES)
    orig = db.upsert_many

    def _boom(table, rows, cols, *a, **k):
        if table == wr._T_NEWS:
            raise RuntimeError("batch dead")
        return orig(table, rows, cols, *a, **k)
    monkeypatch.setattr(db, "upsert_many", _boom)
    calls = _count_news_calls(monkeypatch)
    r = wr.sync_news(DAY)
    assert r["ok"] and r["stored"] == 3
    assert calls["upsert_many"] == 1
    assert calls["upsert"] == 3                                      # 3 只票逐条重试
    assert len(wr._news_rows(DAY)) == 3


def test_sync_news_load_failure_is_reported(monkeypatch):
    from app import jin10_stock_map as jsm
    monkeypatch.setattr(jsm, "load", lambda day=None: (_ for _ in ()).throw(RuntimeError("db down")))
    r = wr.sync_news(DAY)
    assert r["ok"] is False and "读取消息映射失败" in r["error"]


# ───────────────────────── 读取：去重 / 排序 / 到期 / 上限 ─────────────────────────
def test_news_rows_dedupe_latest_date_and_order():
    _put_news("2099-01-09", "990101", priority=100.0, theme="旧主线")   # 旧映射日（高分）
    _put_news(DAY, "990101", priority=50.0, theme="新主线", direction="利空")  # 新映射日 ⇒ 以它为准
    _put_news(DAY, "990102", priority=90.0)
    _put_news("2099-01-09", "990103", priority=100.0)                   # 只有旧日
    _put_news(DAY, "990104", priority=100.0, removed=1)                  # 用户已移除
    _put_news(DAY, "990105", priority=100.0, expire_date="2099-01-09")   # 已到期
    rows = wr._news_rows(DAY)
    # 排序：最新映射日优先 → 同日按 priority（主线/分组出现顺序）降序
    assert [(x["code"], x["signal_date"]) for x in rows] == [
        ("990102", DAY), ("990101", DAY), ("990103", "2099-01-09")]
    assert rows[1]["theme"] == "新主线" and rows[1]["tags"] == ["消息映射", "利空", "新主线"]


def test_news_targets_and_capacity_are_capped(monkeypatch):
    monkeypatch.setattr(wr, "NEWS_MAX", 3)
    for i in range(5):
        _put_news(DAY, "99010%d" % (i + 1), priority=100.0 - i)
    assert [x["code"] for x in wr.news_targets(DAY)] == ["990101", "990102", "990103"]
    assert wr.news_capacity(DAY) == {"active": 5, "shown": 3, "hidden": 2, "max": 3}


# ───────────────────────── status：手动去重先于截断（两个池） ─────────────────────────
def test_status_dedupes_manual_before_cap_for_both_pools(monkeypatch):
    """手动票不占候选池名额：先剔除再截断（与 scan_once 顺序一致），capacity 按可展示数算。"""
    monkeypatch.setattr(wr, "list_targets", lambda: [
        {"code": "990301", "name": "手动", "source": "manual"},
        {"code": "990401", "name": "手动2", "source": "manual"}])
    monkeypatch.setattr(wr, "get_levels_batch", lambda codes, d: {})
    monkeypatch.setattr(wr, "position_guide", lambda codes=None: None)
    for i in range(wr.NEWS_MAX + 2):
        _put_news(DAY, "9903%02d" % (i + 1), priority=float(200 - i))
    for i in range(wr.ROTATION_MAX + 2):
        _put_rot(DAY, "9904%02d" % (i + 1), priority=float(200 - i))
    res = wr.status(DAY)
    assert res["ok"] and res["n"] == 2 and res["mode"] == "manual"

    news = res["news"]
    ncodes = [x["code"] for x in news["targets"]]
    assert "990301" not in ncodes                       # 手动票不重复列出
    assert len(ncodes) == wr.NEWS_MAX == len(set(ncodes))   # 名额被后续候选补齐（不是 MAX-1）
    assert news["n"] == wr.NEWS_MAX and news["date"] == DAY
    assert news["hold_days"] == wr.NEWS_HOLD_DAYS and news["max"] == wr.NEWS_MAX
    assert news["capacity"] == {"active": wr.NEWS_MAX + 1, "shown": wr.NEWS_MAX,
                                "hidden": 1, "max": wr.NEWS_MAX}
    assert {"code", "name", "theme", "direction", "group", "note", "reason", "tags",
            "signal_date", "expire_date", "industry"} <= set(news["targets"][0])

    rot = res["rotation"]
    rcodes = [x["code"] for x in rot["targets"]]
    assert "990401" not in rcodes
    assert len(rcodes) == wr.ROTATION_MAX == len(set(rcodes))
    assert rot["n"] == wr.ROTATION_MAX
    assert rot["capacity"] == {"active": wr.ROTATION_MAX + 1, "shown": wr.ROTATION_MAX,
                               "hidden": 1, "max": wr.ROTATION_MAX}
    assert all(x["support"] is None and x["resistance"] is None for x in rot["targets"])


def test_status_enriches_news_levels_for_direct_watch(monkeypatch):
    """消息映射也直接盯盘：status 必须把 news 代码送入关键位批量，并回填 support/resistance。"""
    monkeypatch.setattr(wr, "list_targets", lambda: [])
    monkeypatch.setattr(wr, "rotation_targets", lambda d=None: [])
    seen = {}

    def fake_levels(codes, d):
        seen["codes"] = [str(c) for c in codes]
        return {"990101": {"support": 9.5, "resistance": 10.5,
                           "s_src": "min(昨收,近5日低)", "r_src": "昨收"}}
    monkeypatch.setattr(wr, "get_levels_batch", fake_levels)
    monkeypatch.setattr(wr, "position_guide", lambda codes=None: None)
    _put_news(DAY, "990101", priority=100.0, theme="固态电池", direction="利好")
    wr._STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
    res = wr.status(DAY)
    assert "990101" in seen["codes"]
    tgt = res["news"]["targets"][0]
    assert tgt["resistance"] == 10.5 and tgt["support"] == 9.5
    assert tgt["r_src"] == "昨收" and tgt["s_src"] == "min(昨收,近5日低)"


# ───────────────────────── scan_once：来源去重 + 推送标记 ─────────────────────────
def test_scan_once_source_dedupe_and_push_tags(monkeypatch):
    from app import tencent
    seen = {}
    exp = _add_weekdays(DAY, 3)
    monkeypatch.setattr(wr, "list_targets", lambda: [
        {"code": "990101", "name": "手动甲", "source": "manual"},
        {"code": "990102", "name": "持仓乙", "source": "portfolio", "cost": 9.0, "shares": 100}])
    monkeypatch.setattr(wr, "rotation_targets", lambda d=None: [
        {"code": "990101", "plate": "机器人", "stage": "启动", "phase": "吸筹",   # 与手动重复 ⇒ 让位
         "reason": "题材启动", "signal_date": DAY, "expire_date": exp},
        {"code": "990401", "plate": "算力", "stage": "启动", "phase": "主升",
         "reason": "题材启动", "signal_date": DAY, "expire_date": exp}])
    monkeypatch.setattr(wr, "news_targets", lambda d=None: [
        {"code": "990401", "theme": "算力", "source": "news",                 # 与候选池重复 ⇒ 让位
         "signal_date": DAY, "expire_date": exp},
        {"code": "990102", "theme": "X", "source": "news",                    # 与手动重复 ⇒ 让位
         "signal_date": DAY, "expire_date": exp},
        {"code": "990501", "name": "丙", "theme": "固态电池", "direction": "利好",
         "group": "G1", "reason": "消息映射", "tags": ["消息映射", "利好", "固态电池"],
         "signal_date": DAY, "expire_date": exp, "source": "news"}])
    px = {"990101": 10.5, "990102": 10.5, "990401": 10.5, "990501": 11.0}   # 990501 涨停

    def _depth(codes):
        seen["codes"] = [str(c) for c in codes]
        return {str(c): {"name": "票" + str(c), "price": px[str(c)], "prev_close": 10.0,
                         "limit_up": 11.0, "limit_down": 9.0, "volume": 1000.0}
                for c in codes}
    monkeypatch.setattr(tencent, "get_depth_batch", _depth)
    monkeypatch.setattr(wr, "get_levels_batch", lambda codes, d: {})
    monkeypatch.setattr(wr, "compute_levels", lambda code, d, prev: {})
    # ★ 2026-12-22：隔离形态池（scan_once 现已并入第四通道），否则库里残留会被一起扫
    monkeypatch.setattr(wr, "pattern_targets", lambda: [])

    res = wr.scan_once(DAY, push=False)
    assert res["ok"] and res["pushed"] == 0
    # 去重后的扫描名单：手动/持仓 → 候选池 → 消息映射，各出现一次
    assert seen["codes"] == ["990101", "990102", "990401", "990501"] and res["n"] == 4
    tags = {s["code"]: s["tag"] for s in res["snapshots"]}
    assert tags == {"990101": "manual", "990102": "portfolio",
                    "990401": "rotation", "990501": "news"}
    assert {s["code"]: s["cost"] for s in res["snapshots"]}["990102"] == 9.0
    assert all(s["cost"] is None for s in res["snapshots"] if s["code"] != "990102")
    n = next(s for s in res["snapshots"] if s["code"] == "990501")
    assert n["theme"] == "固态电池" and n["direction"] == "利好" and n["group"] == "G1"
    assert n["tags"] == ["消息映射", "利好", "固态电池"]
    assert n["signal_date"] == DAY and n["expire_date"] == exp and n["plate"] == "固态电池"

    # 涨停 ⇒ 一条 limit_up 信号，带来源标记；推送文案能分清"消息映射候选"与"我加的"
    assert [(s["code"], s["kind"], s["tag"]) for s in res["signals"]] == [
        ("990501", "limit_up", "news")]
    txt = wr.format_push(res["signals"])
    assert "`候选·消息映射·固态电池`" in txt
    assert "「候选·消息映射」" in txt and "不是买入推荐" in txt
    rot_only = [{**res["snapshots"][0], "tag": "rotation", "theme": "", "reason": "题材启动"}]
    assert "`候选·题材启动`" in wr.format_push(rot_only)
    manual = [{**res["snapshots"][0], "tag": "manual", "theme": "", "reason": ""}]
    assert "候选" not in wr.format_push(manual)


# ───────────────────────── 2026-12-22：提醒只保留重要信号 ─────────────────────────
def test_push_kinds_default_excludes_wall_signals(monkeypatch):
    """压单/托单过频 ⇒ 不再产生提醒信号；关键位突破/跌破与涨跌停仍产生；
    五档盘口照常在 snapshots 里展示（信息不丢）。"""
    from app import tencent
    assert wr.PUSH_KINDS == ("breakout", "breakdown", "limit_up", "limit_down")
    monkeypatch.setattr(wr, "list_targets", lambda: [
        {"code": "990101", "name": "手动甲", "source": "manual"}])
    monkeypatch.setattr(wr, "rotation_targets", lambda d=None: [])
    monkeypatch.setattr(wr, "news_targets", lambda d=None: [])
    monkeypatch.setattr(wr, "get_levels_batch", lambda codes, d: {})
    monkeypatch.setattr(wr, "compute_levels", lambda code, d, prev: {
        "resistance": 10.0, "support": 9.5, "r_src": "昨收", "s_src": "min(昨收,近5日低)"})
    # 普通价 10.5 ⇒ 突破阻力 10.0；卖一挂 30 万手（连续 2 次）本会触发 wall_ask
    big_ask = [[10.05, 300000.0], [10.10, 1000.0], [10.15, 1000.0],
               [10.20, 1000.0], [10.25, 1000.0]]
    big_bid = [[9.95, 300000.0], [9.90, 1000.0], [9.85, 1000.0],
               [9.80, 1000.0], [9.75, 1000.0]]
    depth = {"990101": {"name": "手动甲", "price": 10.5, "prev_close": 10.0,
                        "limit_up": 11.0, "limit_down": 9.0, "volume": 1000000.0,
                        "asks": big_ask, "bids": big_bid}}
    monkeypatch.setattr(tencent, "get_depth_batch", lambda codes: depth)
    monkeypatch.setattr(wr, "pattern_targets", lambda: [])   # 隔离形态池（第四通道）
    # 先预热一轮建 _last_wall，再扫第二轮（wall 需连续 2 次）
    wr.scan_once(DAY, push=False)
    res = wr.scan_once(DAY, push=False)
    assert res["ok"]
    kinds = [s["kind"] for s in res["signals"]]
    assert "breakout" in kinds
    assert "wall_ask" not in kinds and "wall_bid" not in kinds
    # 五档盘口仍在快照里
    snap = next(s for s in res["snapshots"] if s["code"] == "990101")
    assert len(snap["asks"]) == 5 and len(snap["bids"]) == 5

    # 推送契约文案注明压单/托单不推企微
    assert "不推企微" in wr.format_push([])
