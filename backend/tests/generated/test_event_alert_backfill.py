# -*- coding: utf-8 -*-
"""`events.alert.run_alert_backfill` 回归：E2 **漏推兜底**。

背景（2026-12-13 实测）：
  `market_events` 里 2026-11-27 与 12-08 都 `e2_policy_surge=1`，
  但 `event_alert_log` 只有 12-08 一条 ⇒ 11-27 触发后没送达。
  根因：`scheduler.event_alert_loop` 依赖实时行情缓存，盘后重启/缓存空时
  `available=False` ⇒ 跳过且**不写 mark_done**，次日日期一变就永远补不回来。

本组用例锁住三件事（缺任一条都会让"补推"变成"重复推"或"静默丢"）：
  ① 有 e2 且簇内无推送 ⇒ 推一次并写去重表
  ② 距上次推送 < CLUSTER_GAP_DAYS ⇒ 视为同簇，**不推**
  ③ dry-run 绝不推送；`_build` 拿到的字段必须与 `detect_events()` 同形（防两处渲染漂移）
"""
import app.events.alert as A
from app.database import db


def _setup(monkeypatch, events, last, today="2026-12-11"):
    """把所有外部依赖打桩：库、交易日、企微。"""
    monkeypatch.setattr(A, "ensure_table", lambda: None)
    monkeypatch.setattr(
        "app.flash.rules.latest_completed_trading_day", lambda: today)
    monkeypatch.setattr(db, "fetch", lambda sql, args=None: events)
    monkeypatch.setattr(db, "fetch_one", lambda sql, args=None: last)
    executed = []
    monkeypatch.setattr(db, "execute",
                        lambda sql, args=None: executed.append((sql, args)) or 1)
    return executed


def _patched_wechat(monkeypatch):
    from app.flash import wechat
    pushed = []

    def _push(title, content, force=False):
        pushed.append((title, content, force))
        return True

    monkeypatch.setattr(wechat, "WECHAT_WEBHOOK", "http://stub", raising=False)
    monkeypatch.setattr(wechat, "push_markdown_batched", _push, raising=False)
    return pushed


def _row(day, up_ratio=0.95, limit_up=120, n_up=3000, n_down=150, data_date="same"):
    """`data_date` 默认与 `day` 一致（正常行）；传 None 模拟老行、传别的日期模拟错位行。"""
    return {"date": day, "up_ratio": up_ratio, "limit_up": limit_up,
            "n_up": n_up, "n_down": n_down,
            "data_date": day if data_date == "same" else data_date}


# ── ① 应补推 ────────────────────────────────────────────────────────────────

def test_pushes_and_logs_when_cluster_not_notified(monkeypatch):
    executed = _setup(monkeypatch, [_row("2026-12-09")], last=None)
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill()
    assert "已补推" in out
    assert len(pushed) == 1
    assert pushed[0][2] is True                  # force=True（穿透业务开关）
    assert "补推" in pushed[0][1]                 # 文案必须标明是补发
    assert len(executed) == 1                     # 只写一次去重记录


# ── ② 同簇不重复推 ──────────────────────────────────────────────────────────

def test_skips_when_within_cluster_gap(monkeypatch):
    _setup(monkeypatch, [_row("2026-12-09")], last={"date": "2026-12-08"})
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill()
    assert "无需补" in out
    assert pushed == []


def test_pushes_again_when_beyond_cluster_gap(monkeypatch):
    """2026-11-27 与 12-08 相隔 11 天 ⇒ 同簇；这里换成 60 天前，应判为新簇。"""
    _setup(monkeypatch, [_row("2026-10-09")], last={"date": "2026-08-01"})
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill()
    assert "已补推" in out
    assert len(pushed) == 1


# ── ③ 不推的分支 ────────────────────────────────────────────────────────────

def test_no_e2_snapshot_does_nothing(monkeypatch):
    _setup(monkeypatch, [], last=None)
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill()
    assert "无 E2 快照" in out
    assert pushed == []


def test_dry_run_never_pushes(monkeypatch):
    executed = _setup(monkeypatch, [_row("2026-12-09")], last=None)
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill(dry_run=True)
    assert "dry-run" in out
    assert pushed == []
    assert executed == []


def test_missing_webhook_reports_instead_of_claiming_success(monkeypatch):
    _setup(monkeypatch, [_row("2026-12-09")], last=None)
    from app.flash import wechat
    monkeypatch.setattr(wechat, "WECHAT_WEBHOOK", "", raising=False)
    out = A.run_alert_backfill()
    assert "未配置" in out and "已补推" not in out


# ── ③-b 日期校验：错位行 / 老行一律不补推 ──────────────────────────────────

def test_skips_misdated_row(monkeypatch):
    """`market_events` 曾把上一交易日数据写到今天键下（36 行里 7 行）⇒ 错位行不许补推。

    用错位数据推一条"假 E2"，比漏推更糟。
    """
    _setup(monkeypatch, [_row("2026-12-09", data_date="2026-12-08")], last=None)
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill()
    assert pushed == []
    assert "日期校验不通过" in out


def test_skips_legacy_row_without_data_date(monkeypatch):
    """老行没有 data_date ⇒ 无法确认数据归属 ⇒ 宁缺勿错。"""
    _setup(monkeypatch, [_row("2026-12-09", data_date=None)], last=None)
    pushed = _patched_wechat(monkeypatch)
    out = A.run_alert_backfill()
    assert pushed == []
    assert "日期校验不通过" in out


# ── ④ 字段同形（防"同一数据两处渲染必然漂移"）──────────────────────────────

def test_ev_from_snapshot_matches_build_expectations():
    ev = A._ev_from_snapshot(_row("2026-12-09", limit_up=108, n_up=2000, n_down=200), "2026-12-09")
    assert ev["available"] is True
    assert ev["e2_policy_surge"] is True
    # 涨停占比必须由 n_up+n_down 算出（≈4.9%），不能是 None
    assert ev["limit_up_ratio"] is not None
    assert 0.04 < ev["limit_up_ratio"] < 0.06
    title, content = A._build(ev)
    assert title
    assert "None" not in content                  # 字段缺失会让文案打出 None
    assert "108" in content and "2026-12-09" in content


def test_ev_from_snapshot_handles_missing_counters():
    """老行可能没有 n_up/n_down ⇒ 占比给 None，不能除零。"""
    ev = A._ev_from_snapshot({"date": "2026-01-05", "up_ratio": 0.91,
                              "limit_up": 80, "n_up": None, "n_down": None}, "2026-01-05")
    assert ev["limit_up_ratio"] is None
    assert ev["limit_up"] == 80


# ── ⑤ 根因：`record_event_snapshot` 必须按**数据所属日**落库 ────────────────
#   实测 36 行里 7 行错位（如 10-26 记 82 涨停 = 10-23 的 82，而当日权威是 56）。

import app.events.signal as S  # noqa: E402


def _ev_stub(**kw):
    base = {"available": True, "date": "2026-12-09", "up_ratio": 0.95,
            "limit_up": 120, "limit_down": 3, "n_up": 3000, "n_down": 150,
            "e1_capitulation": False, "e2_policy_surge": True,
            "e4_limit_surge": False, "limit_up_ma20": 70.0}
    base.update(kw)
    return base


def _patch_record(monkeypatch, data_date):
    monkeypatch.setattr(S, "detect_events", lambda force=False: _ev_stub())
    monkeypatch.setattr(S, "_quote_data_date", lambda: data_date)
    monkeypatch.setattr(S, "_ensure_table", lambda: None)
    calls = []
    monkeypatch.setattr(S.db, "execute",
                        lambda sql, args=None: calls.append(args) or 1)
    return calls


def test_record_snapshot_uses_data_date_when_caller_date_is_wrong(monkeypatch):
    """盘前/重启后缓存还是上一交易日 ⇒ 调用方 date 不可信，按 data_date 落库。"""
    calls = _patch_record(monkeypatch, "2026-12-08")
    assert S.record_event_snapshot(date="2026-12-09") == 1
    assert calls and calls[0][0] == "2026-12-08"      # 键 = 数据所属日
    assert calls[0][-1] == "2026-12-08"               # data_date 列同步


def test_record_snapshot_keeps_date_when_consistent(monkeypatch):
    calls = _patch_record(monkeypatch, "2026-12-09")
    assert S.record_event_snapshot(date="2026-12-09") == 1
    assert calls[0][0] == "2026-12-09"


def test_record_snapshot_skips_when_data_date_unknown(monkeypatch):
    """拿不到 data_date ⇒ 不写（宁缺勿错，避免又制造错位行）。"""
    calls = _patch_record(monkeypatch, None)
    assert S.record_event_snapshot(date="2026-12-09") == 0
    assert calls == []
