# -*- coding: utf-8 -*-
"""candidate_lab（P1 影子 / P2 纸面）单测公用夹具 —— **只允许跑在 SQLite 上**。

★★ 2026-12-20 事故（为什么要有这个文件）：
  有人用一次性脚本直接 import 测试模块并调用夹具，当时没带 `DATABASE_URL=sqlite://...`
  ⇒ `app/__init__` 自动加载 `backend/.env` ⇒ 连到**生产 PostgreSQL**，
  夹具里不带日期的 `DELETE FROM backtest_prices WHERE code=%s` 删掉了生产表的上证指数日线。
  这里的夹具因此：
    ① 每个入口先断言 `not db.is_postgres`；
    ② 行情行统一打 `name='_lab_test'` 标记，清理**只删带标记的行**；
    ③ 其余表按唯一测试键 / 测试日期窗口删除。
  `tests/conftest.py` 另有一道"环境变量兜底成 SQLite"的防线。
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from app import candidate_lab as lab  # noqa: E402
from app import candidate_lab_paper as paper  # noqa: E402
from app import candidate_lab_shadow as shadow  # noqa: E402
from app.database import db  # noqa: E402

BJ = timezone(timedelta(hours=8))
MARK = "_lab_test"                 # 行情行的标记（清理只认它）
TEST_STRAT = "_lab_test_strat"     # 纸面账户的测试策略名
TEST_SCAN = "_lab_test_scan"       # strategy_results 的测试策略名
WIN_LO, WIN_HI = "2027-01-04", "2027-01-31"   # 测试日期窗口（前瞻起点之后）
# 两个完整交易周（周一~周五）
DAYS = ["2027-01-04", "2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08",
        "2027-01-11", "2027-01-12", "2027-01-13", "2027-01-14", "2027-01-15"]
FAKE = [f"9900{i:02d}" for i in range(1, 10)]  # 990001..990009 假代码（不在任何真实池里）


def assert_sqlite():
    assert not getattr(db, "is_postgres", False), \
        "测试夹具禁止连 PostgreSQL（生产库）——见 2026-12-20 事故"


def bj(day: str, hm: str = "10:00") -> datetime:
    """北京时间；`day` 可带时分（'2027-01-06 21:00'），否则用 `hm`。"""
    s = day if len(day) > 10 else f"{day} {hm}"
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=BJ)


def ensure_tables():
    assert_sqlite()
    shadow.ensure_table()
    paper.ensure_tables()
    db.execute("""
        CREATE TABLE IF NOT EXISTS backtest_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL, name TEXT, date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL DEFAULT 0,
            UNIQUE(code, date)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS strategy_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_name TEXT NOT NULL, scan_date TEXT NOT NULL,
            count INTEGER DEFAULT 0, results_json TEXT NOT NULL,
            UNIQUE(strategy_name, scan_date)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS sync_meta (
            key TEXT PRIMARY KEY, updated_at TEXT NOT NULL, rows BIGINT, note TEXT
        )
    """)


def seed_cal(days=DAYS, close0: float = 3000.0):
    """交易日历（sh000001 日线）。行全部带 MARK。"""
    for i, d in enumerate(days):
        c = close0 + i
        db.execute(
            "INSERT INTO backtest_prices (code, name, date, open, high, low, close, volume) "
            "VALUES ('sh000001', %s, %s, %s, %s, %s, %s, 1)", (MARK, d, c, c + 1, c - 1, c))


def seed_stock(code: str, bars: dict, name: str = MARK):
    """个股日线：bars = {date: (open, close)}。行全部带 MARK。"""
    for d, (o, c) in bars.items():
        db.execute(
            "INSERT INTO backtest_prices (code, name, date, open, high, low, close, volume) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, 100)",
            (code, name, d, o, max(o, c), min(o, c), c))


def seed_scan(day: str):
    db.execute("INSERT INTO strategy_results (strategy_name, scan_date, count, results_json) "
               "VALUES (%s, %s, 1, '[]')", (TEST_SCAN, day))


def seed_shadow(strategy: str, code: str, date: str, hold: int = 5, off: int = 1,
                gap=None, is_forward: int = 1, status: str = "pending",
                created: str = None):
    db.execute(
        f"INSERT INTO {shadow.TABLE} (date, strategy, code, name, confidence, hold_days, "
        f"entry_offset, gap_filter, is_forward, status, created_at, updated_at) "
        f"VALUES (%s, %s, %s, %s, 50, %s, %s, %s, %s, %s, %s, %s)",
        (date, strategy, code, "T" + code[-2:], hold, off, gap, is_forward, status,
         created or f"{date} 20:00:00", created or f"{date} 20:00:00"))


def cleanup():
    """只删本夹具写过的行（带标记 / 测试键 / 测试日期窗口）。"""
    assert_sqlite()
    db.execute("DELETE FROM backtest_prices WHERE name=%s", (MARK,))
    db.execute(f"DELETE FROM {shadow.TABLE} WHERE date BETWEEN %s AND %s", (WIN_LO, WIN_HI))
    db.execute(f"DELETE FROM {shadow.TABLE} WHERE strategy=%s AND date < %s",
               (TEST_STRAT, WIN_LO))
    for t in (paper.TABLE_POS, paper.TABLE_EVT, paper.TABLE_ACC):
        db.execute(f"DELETE FROM {t} WHERE strategy=%s", (TEST_STRAT,))
    db.execute(f"DELETE FROM {paper.TABLE_STATE} WHERE key=%s", (paper.STATE_LAST_STEP,))
    db.execute("DELETE FROM strategy_results WHERE strategy_name=%s", (TEST_SCAN,))
    db.execute("DELETE FROM sync_meta WHERE key IN (%s, %s, %s)",
               (MARK, "candidate_lab_shadow", "candidate_lab_paper"))   # 仅本地 SQLite


def cands(n: int = 8):
    """合成候选（990001..），置信度递减。"""
    return [{"code": c, "name": f"T{i + 1}", "confidence": 80.0 - i, "strategies": ["s"]}
            for i, c in enumerate(FAKE[:n])]


def patch_sources(monkeypatch, by_day: dict, avail=True):
    """把 P1 的三个数据入口替换成合成数据（真实 SQL 是 PG 专用，SQLite 跑不了）。

    by_day = {date: [候选...]}；avail = facts_day_available 的返回值（True/False/None=查询失败）。
    """
    def load_candidates(start, end):
        out = {d: c for d, c in by_day.items() if start <= d <= end}
        return out, {"days": len(out), "avg_per_day": 0, "max_per_day": 0}

    def load_facts(codes, start, end, strict=False):
        return {(d, c["code"]): {"score_total": 50.0 + i, "flow5_amt_yi": 1.0 + i,
                                 "industry": f"行业{i}"}
                for d, lst in by_day.items() for i, c in enumerate(lst)}

    monkeypatch.setattr(lab, "load_candidates", load_candidates)
    monkeypatch.setattr(lab, "load_facts", load_facts)
    monkeypatch.setattr(lab, "facts_day_available", lambda day: avail)


def count(sql, params=()):
    return int((db.fetch_one(sql, params) or {}).get("c") or 0)
