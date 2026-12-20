# -*- coding: utf-8 -*-
"""月度复核脚本边界：空数据须输出 INSUFFICIENT（不抛错、不打印收益），SQL 须兼容 SQLite。

2026-12-20 实测：
  · `regime_edge_check` 空数据时 `min(reg)` 抛 ValueError（edge_verify 折成「运行异常」）；
  · `score_edge_check.load_prices` / `regime_edge_check.pool_daily_returns` 用了 `LEFT()`，
    SQLite 无此函数（线上 PG 不受影响，但本地无法跑通真实链路）。
本文件用空库打桩 + 临时 SQLite 执行原 SQL，锁住这两类回归。
"""
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SCRIPTS = os.path.join(ROOT, "scripts")


def _load(name):
    path = os.path.join(SCRIPTS, name + ".py")
    spec = importlib.util.spec_from_file_location("verify_script_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_main(mod, argv):
    buf = io.StringIO()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sys, "argv", argv)
        with contextlib.redirect_stdout(buf):
            rc = mod.main()
    return rc, buf.getvalue()


def _last_json(text):
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def test_score_edge_check_empty_db_outputs_insufficient_json(monkeypatch):
    mod = _load("score_edge_check")
    monkeypatch.setattr(mod, "trading_days", lambda: [])
    monkeypatch.setattr(mod, "load_top50", lambda: {})
    rc, out = _run_main(mod, ["score_edge_check.py", "--json"])
    assert rc == 0
    obj = _last_json(out)
    assert obj["script"] == "score_edge_check"
    assert obj["verdict"] == "INSUFFICIENT"
    assert obj["n"] == 0 and obj["need"] == 20
    assert "不打印收益数字" in obj["detail"]


def test_regime_edge_check_empty_db_outputs_insufficient_json(monkeypatch):
    mod = _load("regime_edge_check")
    monkeypatch.setattr(mod, "trading_days", lambda: [])
    monkeypatch.setattr(mod, "regime_map", lambda: {})
    rc, out = _run_main(mod, ["regime_edge_check.py", "--json"])
    assert rc == 0
    obj = _last_json(out)
    assert obj["script"] == "regime_edge_check"
    assert obj["verdict"] == "INSUFFICIENT"
    assert obj["n"] == 0 and obj["need"] == 25
    assert obj["unit"] == "20日窗口"
    assert "不打印收益数字" in out or "样本不足" in obj["detail"]


def test_regime_edge_check_no_windows_outputs_insufficient_json(monkeypatch):
    """regime 有值但无有效池数据（windows 为空）也不能在 min()/bootstrap 处崩。"""
    mod = _load("regime_edge_check")
    monkeypatch.setattr(mod, "trading_days", lambda: ["2026-01-02", "2026-01-05"])
    monkeypatch.setattr(mod, "regime_map", lambda: {"2026-01-02": "neutral"})
    monkeypatch.setattr(mod, "pool_daily_returns", lambda start: {})
    rc, out = _run_main(mod, ["regime_edge_check.py", "--json"])
    assert rc == 0
    obj = _last_json(out)
    assert obj["verdict"] == "INSUFFICIENT"
    assert obj["n"] == 0


def _fake_fetch(conn, calls):
    def _fetch(sql, params=None):
        calls.append(sql)
        cur = conn.execute(sql.replace("%s", "?"), tuple(params or ()))
        return [dict(r) for r in cur.fetchall()]
    return _fetch


def test_score_load_prices_runs_on_sqlite(monkeypatch):
    mod = _load("score_edge_check")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE backtest_prices (date TEXT, code TEXT, open REAL, close REAL)")
    conn.executemany(
        "INSERT INTO backtest_prices VALUES (?,?,?,?)",
        [("2026-12-01", "000001", 10.0, 11.0),
         ("2026-12-01", "sh000300", 4000.0, 4010.0),
         ("2026-12-01", "830001", 5.0, 5.1),
         ("2026-12-02", "300001", 20.0, 21.0)])
    from app.database import db
    calls = []
    monkeypatch.setattr(db, "fetch", _fake_fetch(conn, calls))
    out = mod.load_prices(["2026-12-01", "2026-12-02"])
    assert out == {("2026-12-01", "000001"): (10.0, 11.0),
                   ("2026-12-02", "300001"): (20.0, 21.0)}
    assert calls and "LEFT(" not in calls[0].upper()


def test_regime_pool_daily_returns_runs_on_sqlite(monkeypatch):
    mod = _load("regime_edge_check")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE backtest_prices (date TEXT, code TEXT, close REAL)")
    conn.executemany(
        "INSERT INTO backtest_prices VALUES (?,?,?)",
        [("2026-12-01", "000001", 10.0), ("2026-12-02", "000001", 11.0),
         ("2026-12-01", "300001", 20.0), ("2026-12-02", "300001", 18.0),
         ("2026-12-01", "830001", 5.0), ("2026-12-02", "830001", 6.0),
         ("2026-12-01", "sh000300", 4000.0), ("2026-12-02", "sh000300", 4010.0)])
    from app.database import db
    calls = []
    monkeypatch.setattr(db, "fetch", _fake_fetch(conn, calls))
    out = mod.pool_daily_returns("2026-12-01")
    assert calls and "LEFT(" not in calls[0].upper()
    assert set(out) == {"2026-12-02"}
    assert out["2026-12-02"]["n"] == 2
    assert abs(out["2026-12-02"]["r"]) < 1e-12
