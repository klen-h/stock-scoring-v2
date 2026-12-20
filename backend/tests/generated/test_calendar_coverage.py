# -*- coding: utf-8 -*-
"""节假日表（`flash/rules.py: HOLIDAYS`）2027 年录入 + 跨年覆盖告警（2026-12-20）。

一、2027 年放假安排的依据（两处原文逐条一致，星期几已核对）：
      《国务院办公厅关于2027年部分节假日安排的通知》国办发明电〔2026〕10 号（2026-11-05）
      https://www.gov.cn/zhengce/content/202611/content_7085101.htm
      新华网转载：https://www.xinhuanet.com/politics/20261105/69adf4f2f2db490c9fc518874a24d602/c.html
    沪深交易所自己的 2027 年休市通知当时尚未发布（历年与国务院放假安排一致）⇒ 发布后对照复核。
    ⚠️ 本地未启用 fuyao、金十日历缓存里也没有 A 股休市条目 ⇒ 第三来源的机器核对做不了。

二、为什么要有告警：HOLIDAYS 是交易日判定的**兜底表**。跨年后没录入新年份，fuyao 一旦不可用
    就回退手工表 ⇒ 法定假日被当交易日（日批空跑 / 信号打错日期 / 复盘白烧 LLM）。
    BK-54b 的 `_warn_holidays_coverage` 只打一行 stdout，线上没人看 ⇒ 这里锁住：
      ① 表内容与通知逐条一致，2027 年休市的**工作日**恰好是这 18 天（多一天少一天都 fail）；
      ② 调休上班的周末不是交易日；`latest_completed_trading_day` 能跨元旦 / 春节 / 国庆；
      ③ `calendar_coverage()` 纯函数的判定与边界（距年末 45 天）；
      ④ `calendar_guard.check()`：每个 (年份, 阶段) 至多推一次、失败 / 读不到去重表都不标记也不乱推；
      ⑤ 调度器循环 / 日批任务 / `/system/status` 三处接线。

⚠️ 全部在本地 SQLite 上跑（连 PostgreSQL 直接拒绝）；企微一律打桩，不发真实推送。
"""
import ast
import asyncio
import inspect
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

from app.database import db
from app.flash import calendar_guard, rules

TZ8 = timezone(timedelta(hours=8))
REPO = os.path.join(os.path.dirname(__file__), "..", "..", "..")

# 通知原文（逐条）：((起), (止), 名), 起始星期, 结束星期   星期：0=周一 … 6=周日
NOTICE_2027 = [
    ((1, 1), (1, 3), "元旦", 4, 6),         # 1-01（五）~ 1-03（日）共 3 天
    ((2, 5), (2, 13), "春节", 4, 5),        # 2-05 除夕（五）~ 2-13 正月初八（六）共 9 天
    ((4, 3), (4, 5), "清明", 5, 0),         # 4-03（六）~ 4-05（一）共 3 天
    ((5, 1), (5, 5), "劳动节", 5, 2),       # 5-01（六）~ 5-05（三）共 5 天
    ((6, 9), (6, 9), "端午", 2, 2),         # 6-09（三）共 1 天
    ((9, 15), (9, 15), "中秋", 2, 2),       # 9-15（三）共 1 天
    ((10, 1), (10, 7), "国庆", 4, 3),       # 10-01（五）~ 10-07（四）共 7 天
]
# 调休上班日（通知原文）：交易所不开市 ⇒ 必须判非交易日
MAKEUP_WORKDAYS_2027 = ["2027-01-31", "2027-02-14", "2027-05-08", "2027-09-26", "2027-10-09"]
# 2027 年落在假期区间内的**工作日**（= 交易所因法定假日休市的日子）
CLOSED_WEEKDAYS_2027 = [
    "2027-01-01",                                                          # 元旦
    "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11",
    "2027-02-12",                                                          # 春节
    "2027-04-05",                                                          # 清明
    "2027-05-03", "2027-05-04", "2027-05-05",                              # 劳动节
    "2027-06-09",                                                          # 端午
    "2027-09-15",                                                          # 中秋
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",  # 国庆
]


def _manual_only(monkeypatch):
    """禁用外部日历（fuyao）⇒ 只测手工表；同时避免任何网络请求。"""
    import app.trading_calendar as tc
    monkeypatch.setattr(tc, "is_trading_day", lambda d: None)


def _dt(day: str, hm: str = "10:00"):
    return datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M")


def _each_day_of_2027():
    d, out = datetime(2027, 1, 1), []
    while d.year == 2027:
        out.append(d)
        d += timedelta(days=1)
    return out


# ════════════════════════ 一、表内容 ════════════════════════

def test_holidays_2027_matches_official_notice():
    assert 2026 in rules.HOLIDAYS and 2027 in rules.HOLIDAYS
    got = [tuple(x) for x in rules.HOLIDAYS[2027]]
    assert got == [(lo, hi, name) for lo, hi, name, _ws, _we in NOTICE_2027]
    # 起止日的星期几与通知原文一致（录入时抄错日期 ⇒ 这里先炸）
    for lo, hi, _name, ws, we in NOTICE_2027:
        assert datetime(2027, *lo).weekday() == ws, (lo, "start weekday")
        assert datetime(2027, *hi).weekday() == we, (hi, "end weekday")
        assert lo <= hi
    # 区间不重叠且升序
    flat = [(lo, hi) for lo, hi, _n in got]
    assert flat == sorted(flat)
    for (a_lo, a_hi), (b_lo, b_hi) in zip(flat, flat[1:]):
        assert a_hi < b_lo
    assert rules.holidays_covered_through() >= 2027


def test_2027_closed_weekdays_are_exactly_the_notice(monkeypatch):
    """手工兜底下：2027 年每个工作日是否交易日 = 是否落在假期区间。多判 / 漏判一天都会 fail。"""
    _manual_only(monkeypatch)
    closed = [d.strftime("%Y-%m-%d") for d in _each_day_of_2027()
              if d.weekday() < 5 and rules.is_trading_day(d) is False]
    assert closed == CLOSED_WEEKDAYS_2027
    assert len(CLOSED_WEEKDAYS_2027) == 18
    # 调休上班的周末：交易所不开市
    for day in MAKEUP_WORKDAYS_2027:
        assert _dt(day).weekday() >= 5, day                    # 原文就是周末
        assert rules.is_trading_day(_dt(day)) is False, day
    # 假期两端相连的周末也不是交易日
    for day in ("2027-01-02", "2027-02-06", "2027-02-13", "2027-05-01", "2027-10-02"):
        assert _dt(day).weekday() >= 5 and rules.is_trading_day(_dt(day)) is False, day
    # 全年交易日数 = 工作日 261 − 法定假日休市 18 = 243（独立口径复核上面的列表）
    n_open = sum(1 for d in _each_day_of_2027() if rules.is_trading_day(d))
    n_weekdays = sum(1 for d in _each_day_of_2027() if d.weekday() < 5)
    assert (n_weekdays, n_open) == (261, 243)


def test_market_status_uses_2027_table(monkeypatch):
    _manual_only(monkeypatch)
    cases = [("2027-02-08 10:30", False, "春节"),      # 周一，春节假期内
             ("2027-10-01 10:30", False, "国庆"),      # 周五
             ("2027-06-09 10:30", False, "端午"),      # 周三
             ("2027-01-04 10:30", True, "上午交易中"),   # 元旦后首个交易日
             ("2027-01-31 10:30", False, "周末休市")]    # 调休上班的周日
    for stamp, is_open, word in cases:
        monkeypatch.setattr(rules, "beijing_now", lambda s=stamp: _dt(*s.split()))
        st = rules.get_china_market_status()
        assert st["is_open"] is is_open, (stamp, st)
        assert word in st["reason"], (stamp, st)


def test_latest_completed_trading_day_across_2027_holidays(monkeypatch):
    _manual_only(monkeypatch)
    ltd = rules.latest_completed_trading_day
    # 元旦（周五 1-01 休市）
    assert ltd(_dt("2026-12-31", "20:00")) == "2026-12-31"
    assert ltd(_dt("2027-01-01", "20:00")) == "2026-12-31"
    assert ltd(_dt("2027-01-04", "09:00")) == "2026-12-31"      # 盘前：当日 K 线还不存在
    assert ltd(_dt("2027-01-04", "16:00")) == "2027-01-04"
    # 春节（2-05 除夕 ~ 2-13，9 天连休；2-15 周一开市）⇒ 连休前最后一个交易日是 2-04（周四）
    assert ltd(_dt("2027-02-05", "20:00")) == "2027-02-04"
    assert ltd(_dt("2027-02-10", "20:00")) == "2027-02-04"
    assert ltd(_dt("2027-02-12", "16:00")) == "2027-02-04"       # 正月初七（周五）仍休市
    assert ltd(_dt("2027-02-15", "09:00")) == "2027-02-04"
    assert ltd(_dt("2027-02-15", "16:00")) == "2027-02-15"
    # 端午（单日）
    assert ltd(_dt("2027-06-09", "20:00")) == "2027-06-08"
    assert ltd(_dt("2027-06-10", "16:00")) == "2027-06-10"
    # 国庆（10-01 ~ 10-07）
    assert ltd(_dt("2027-10-05", "20:00")) == "2027-09-30"
    assert ltd(_dt("2027-10-08", "09:00")) == "2027-09-30"
    assert ltd(_dt("2027-10-08", "16:00")) == "2027-10-08"


def test_external_calendar_decides_once_year_is_in_table(monkeypatch):
    """`is_trading_day` 的冲突规则：外部判休 + 工作日 + **不在手工表** ⇒ 按交易日处理。
    2027 已入表 ⇒ 假期里的工作日外部说休市就采信（2026-11-13 事故的保护不受影响）。"""
    import app.trading_calendar as tc
    monkeypatch.setattr(tc, "is_trading_day", lambda d: False)
    assert rules.is_trading_day(_dt("2027-02-08")) is False      # 春节：在表里 ⇒ 采信外部
    assert rules.is_trading_day(_dt("2027-02-16")) is True       # 普通周二：冲突 ⇒ 按交易日处理


# ════════════════════════ 二、覆盖自检（纯函数）════════════════════════

def test_calendar_coverage_boundaries(monkeypatch):
    one = [((1, 1), (1, 1), "x")]
    monkeypatch.setattr(rules, "HOLIDAYS", {2026: list(one), 2027: list(one)})
    cov = rules.calendar_coverage
    ok = cov(datetime(2027, 6, 1))
    assert ok["ok"] is True and ok["through"] == 2027 and ok["missing"] == [] and ok["msg"] == ""
    assert ok["days_to_year_end"] == (datetime(2027, 12, 31) - datetime(2027, 6, 1)).days == 213
    # 边界：距年末恰好 45 天不报，44 天起报（预警期 ≈ 11-17 起）
    assert cov(datetime(2027, 11, 16))["ok"] is True
    late = cov(datetime(2027, 11, 17))
    assert late["ok"] is False and late["missing"] == [2028] and "44 天" in late["msg"]
    assert cov(datetime(2027, 12, 31, 23, 59))["days_to_year_end"] == 0
    # aware / naive 结果一致；ahead_days 可调
    assert cov(datetime(2027, 11, 17, tzinfo=TZ8), ahead_days=45) == dict(late)
    assert cov(datetime(2027, 11, 17), ahead_days=0)["ok"] is True
    assert cov(datetime(2027, 1, 5), ahead_days=400)["missing"] == [2028]
    # 已跨年：当年缺失最紧急；次年离得远不重复报
    monkeypatch.setattr(rules, "HOLIDAYS", {2027: list(one)})
    now = cov(datetime(2028, 1, 5))
    assert now["ok"] is False and now["missing"] == [2028] and "2028 年假期不在" in now["msg"]
    assert now["through"] == 2027
    # 当年次年都缺
    both = cov(datetime(2028, 12, 20))
    assert both["missing"] == [2028, 2029]


def test_calendar_coverage_real_table_is_ok_today():
    cov = rules.calendar_coverage()
    assert cov["ok"] is True and cov["through"] >= 2027 and cov["missing"] == []


def test_warn_text_is_dynamic_and_limited_per_year(monkeypatch, capsys):
    """BK-54b 的告警：年份取自表（不再写死 "through 2026 / 2027 list"），每进程每个缺年份一次。"""
    monkeypatch.setattr(rules._warn_holidays_coverage, "_done", set(), raising=False)
    assert rules._warn_holidays_coverage(datetime(2099, 3, 1, 10)) is True
    out = capsys.readouterr().out
    assert "year 2099 not in HOLIDAYS" in out
    assert f"maintained only through {rules.holidays_covered_through()}" in out
    assert "through 2026" not in out and "2027 list" not in out
    assert rules._warn_holidays_coverage(datetime(2099, 7, 1, 10)) is False     # 同年第二次：静默
    assert rules._warn_holidays_coverage(datetime(2098, 7, 1, 10)) is True      # 另一个缺年份
    assert rules._warn_holidays_coverage("abc") is False
    assert capsys.readouterr().out.count("not in HOLIDAYS") == 1
    # 缺表年份的真实后果（告警存在的理由）：法定假日被当交易日
    _manual_only(monkeypatch)
    monkeypatch.setattr(rules._warn_holidays_coverage, "_done", set(), raising=False)
    national = datetime(2099, 10, 1, 10)
    assert national.weekday() < 5                                    # 2099 年国庆是工作日
    assert rules.is_trading_day(national) is True                    # 无表 ⇒ 兜底判开市（错）


# ════════════════════════ 三、告警（去重 + 推送）════════════════════════

class _Notify:
    def __init__(self, ret=True):
        self.calls, self.ret = [], ret

    def __call__(self, category, title, content, force=False, touser=None):
        self.calls.append({"category": category, "title": title, "content": content,
                           "force": force, "touser": touser})
        return self.ret


def _wechat(monkeypatch, ret=True):
    """企微全部打桩并返回桩：本机 .env 配了真实 webhook，测试里绝不能真发。"""
    from app.flash import wechat
    stub = _Notify(ret=ret)
    monkeypatch.setattr(wechat, "notify", stub)
    monkeypatch.setattr(wechat, "WECHAT_WEBHOOK", "https://example.invalid/hook")
    monkeypatch.setattr(wechat, "_hook_for", lambda cat: None)
    return stub


@pytest.fixture()
def _sched():
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    _clean_keys()
    yield
    _clean_keys()


def _clean_keys():
    db.execute("DELETE FROM schedule_state WHERE task LIKE %s", ("calendar_coverage_alert:%",))


def _keys():
    return sorted(r["task"] for r in db.fetch(
        "SELECT task FROM schedule_state WHERE task LIKE %s",
        ("calendar_coverage_alert:%",)) or [])


def _fake_table(monkeypatch, years):
    one = [((1, 1), (1, 1), "x")]
    monkeypatch.setattr(rules, "HOLIDAYS", {y: list(one) for y in years})


def test_guard_ok_touches_nothing(monkeypatch):
    _wechat(monkeypatch)
    monkeypatch.setattr(calendar_guard, "_already_pushed",
                        lambda key: pytest.fail("ok 时不应读去重表"))
    r = calendar_guard.check()
    assert r["ok"] is True and r["pushed"] == [] and r["skipped"] == []


def test_guard_pushes_once_per_year_and_stage(monkeypatch, _sched):
    stub = _wechat(monkeypatch)
    _fake_table(monkeypatch, [2026, 2027])                      # 2099 / 2100 都缺
    nov = datetime(2099, 11, 20)                                # 当年缺（active）+ 距年末 41 天（ahead）
    r = calendar_guard.check(now=nov)
    assert r["ok"] is False and r["missing"] == [2099, 2100]
    assert r["pushed"] == [2099, 2100] and r["failed"] == [] and r["blocked"] is None
    assert [c["category"] for c in stub.calls] == ["alert", "alert"]
    assert all(c["force"] is True for c in stub.calls)          # 关键通知：穿透业务开关
    assert "缺 2099 年" in stub.calls[0]["title"] and "2099 年" in stub.calls[0]["content"]
    assert "2100 年假期尚未录入" in stub.calls[1]["title"] and "41 天" in stub.calls[1]["content"]
    assert "不登记" in stub.calls[0]["content"]                  # 调休上班的周末不开市：写给录入人看
    assert _keys() == ["calendar_coverage_alert:2099:active", "calendar_coverage_alert:2100:ahead"]
    rows = db.fetch("SELECT task, done_date FROM schedule_state WHERE task LIKE %s",
                    ("calendar_coverage_alert:%",))
    assert all(str(x["done_date"])[:4] == str(datetime.now().year) for x in rows)   # done_date = 实际推送日
    # 再跑（调度器 6h 一轮 / 日批每晚）：同一 (年份, 阶段) 不重推
    r2 = calendar_guard.check(now=datetime(2099, 11, 21))
    assert r2["pushed"] == [] and r2["skipped"] == [2099, 2100] and len(stub.calls) == 2
    # 只缺次年（ahead 单独一条）
    _fake_table(monkeypatch, [2026, 2027, 2099])
    db.execute("DELETE FROM schedule_state WHERE task = %s", ("calendar_coverage_alert:2100:ahead",))
    r3 = calendar_guard.check(now=datetime(2099, 12, 1))
    assert r3["pushed"] == [2100] and len(stub.calls) == 3


def test_guard_dry_run_and_push_off_never_write(monkeypatch, _sched):
    stub = _wechat(monkeypatch)
    _fake_table(monkeypatch, [2026, 2027])
    r = calendar_guard.check(now=datetime(2099, 11, 20), dry_run=True)
    assert [x["stage"] for x in r["dry_run"]] == ["active", "ahead"]
    assert r["dry_run"][0]["key"] == "calendar_coverage_alert:2099:active"
    assert all(x["title"] and x["content"] for x in r["dry_run"])
    r = calendar_guard.check(now=datetime(2099, 11, 20), push=False)
    assert len(r["dry_run"]) == 2 and stub.calls == [] and _keys() == []


def test_guard_failure_paths_do_not_mark(monkeypatch, _sched):
    stub = _wechat(monkeypatch, ret=False)                      # 通道未配置 / 发送失败
    _fake_table(monkeypatch, [2026, 2027, 2099])
    now = datetime(2099, 12, 1)
    r = calendar_guard.check(now=now)
    assert r["pushed"] == [] and r["failed"] == [2100] and _keys() == []   # 不标记 ⇒ 下轮重试
    # 去重表读不到：本轮不推（宁缺勿滥）
    orig = calendar_guard._already_pushed
    monkeypatch.setattr(calendar_guard, "_already_pushed", lambda key: None)
    r = calendar_guard.check(now=now)
    assert len(stub.calls) == 1 and r["blocked"] == "dedupe table unreadable"
    monkeypatch.setattr(calendar_guard, "_already_pushed", orig)
    # 未配任何企微通道：不推、不标记，blocked 说明原因
    from app.flash import wechat
    monkeypatch.setattr(wechat, "WECHAT_WEBHOOK", "")
    monkeypatch.setattr(wechat, "_hook_for", lambda cat: None)
    r = calendar_guard.check(now=now)
    assert len(stub.calls) == 1 and "no wechat channel" in r["blocked"] and _keys() == []


# ════════════════════════ 四、接线 ═══════════════════════

def test_scheduler_loop_runs_check_and_survives_errors(monkeypatch, capsys):
    from app.flash import scheduler
    seq = [{"ok": True},
           {"ok": False, "missing": [2099], "through": 2027, "days_to_year_end": 41, "msg": "缺"},
           RuntimeError("boom")]
    seen = []

    def fake_check():
        r = seq[len(seen)]
        seen.append(1)
        if isinstance(r, Exception):
            raise r
        return r

    class _Stop(Exception):
        pass

    async def fake_sleep(sec):
        if len(seen) >= 3:                                      # 三轮都跑完再退出
            raise _Stop()

    monkeypatch.setattr(calendar_guard, "check", fake_check)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        asyncio.run(scheduler.calendar_coverage_loop())
    assert len(seen) == 3                                       # 异常被吞，循环没死
    out = capsys.readouterr().out
    assert "节假日表覆盖告警" in out and "missing=[2099]" in out
    assert "节假日表自检异常: boom" in out
    assert scheduler.CALENDAR_COVERAGE_TICK >= 3600
    body = inspect.getsource(scheduler.start)
    assert "asyncio.create_task(calendar_coverage_loop())," in body      # 直接注册
    assert "_heavy(calendar_coverage_loop)" not in body                   # 只读模式也要跑


def test_daily_batch_task_registered(monkeypatch, _sched):
    stub = _wechat(monkeypatch)
    orig = calendar_guard._already_pushed
    src = open(os.path.join(REPO, "scripts", "daily_batch.py"), encoding="utf-8").read()
    assert '"calendar_coverage": (task_calendar_coverage' in src
    i0, i1 = src.index("DEFAULT_ORDER = ["), src.index("ALIAS_TASKS = {")
    names = re.findall(r'"([a-z_0-9]+)"', src[i0:i1])
    assert names.count("calendar_coverage") == 1
    assert names.index("calendar_coverage") > names.index("data_gap")            # 紧随数据断档自检
    fn = next(n for n in ast.parse(src).body
              if isinstance(n, ast.FunctionDef) and n.name == "task_calendar_coverage")
    ns = {}
    exec(compile(ast.get_source_segment(src, fn), "daily_batch.py", "exec"), ns)
    task = ns["task_calendar_coverage"]
    # 表完整（真实表）⇒ 零 IO、不推送
    monkeypatch.setattr(calendar_guard, "_already_pushed",
                        lambda key: pytest.fail("ok 时不应读去重表"))
    out = task()
    assert out.startswith("节假日表自检: ok（HOLIDAYS 到 ") and "WARN" not in out
    assert stub.calls == []
    # 缺年份 ⇒ 推一条 + 返回串带 WARN（日批摘要里显眼）；日批补跑不重推
    monkeypatch.setattr(calendar_guard, "_already_pushed", orig)
    monkeypatch.setattr(rules, "beijing_now", lambda: datetime(2099, 12, 1))
    _fake_table(monkeypatch, [2026, 2027, 2099])
    assert "WARN 缺 [2100]" in task()
    assert len(stub.calls) == 1
    assert "WARN 缺 [2100]" in task() and len(stub.calls) == 1                   # 幂等


def test_system_status_exposes_calendar_block(monkeypatch):
    _manual_only(monkeypatch)
    pytest.importorskip("fastapi.testclient")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routers import system
    app = FastAPI()
    app.include_router(system.router, prefix="/api/system")
    app.dependency_overrides[system.get_current_user] = lambda: {"user_id": 1, "username": "t"}
    res = TestClient(app).get("/api/system/status")
    assert res.status_code == 200, res.text[:200]
    cal = res.json()["calendar"]
    assert set(cal) >= {"ok", "through", "missing", "days_to_year_end", "msg"}
    assert cal["ok"] is True and cal["through"] >= 2027 and cal["missing"] == []
    # 前端消费的字段两边对齐
    vue = open(os.path.join(REPO, "frontend", "src", "views", "Workbench.vue"),
               encoding="utf-8").read()
    for f in ("data?.calendar", "cal.ok === false", "cal.through", "cal.missing"):
        assert f in vue, f
