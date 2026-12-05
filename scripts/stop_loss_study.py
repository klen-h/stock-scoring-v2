#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
================================================================================
止损档位研究（stop-loss width study）—— 2026-12-05
================================================================================

【为什么有这个脚本】
2026-12-05 用 **16 笔**（有模拟仓的）样本得出「-3.5% 是质变点，期望 +0.81%」；
扩到 **34 个**（全部触发建仓点的交易计划）后变成「-2% 就已经是 +1.03%」——
**小样本结论被推翻**。为避免第二次拿噪声去改实盘逻辑，把研究固化成脚本。

【两个数据源，口径不同，必须分开看】
  plans   = `user_trade_plans`（约 55 个，目标 +3.5%，止损 -2%）—— 短线/做T
  signals = `signal_history`（约 2497 条干净样本，目标 +10.3%，止损 -7.1%）—— 战法/中线
混在一起算会得出错误结论：**最优止损宽度由目标距离决定**，
目标 +3.5% 配 -2%~-5% 都行；目标 +10.3% 时放宽止损只会亏更多。

【方法】
  · 交易计划：先判建仓点是否触发（计划创建日之后 `low <= buy_price`），
    触发后从**次日**（T+1）开始判止盈损；
  · 战法信号：`signal_date` 之后直接回放（信号价即成本，不模拟建仓点）；
  · 逐日：`low <= 止损价` ⇒ 止损出局（跳空按 open 成交，比理想价更差）；
          `high >= 目标价` ⇒ 达目标出局；
  · 同日两者都触发 ⇒ **保守按止损**（日内顺序不可知，不给自己留乐观偏差）；
  · 都没触发 ⇒ 按第 N 个交易日收盘价计（timeout）。

【已知局限（务必随结论一起引用）】
  · 未剔除涨停一字（开盘即涨停实际买不到，会**高估**收益）；
  · 未计手续费/滑点（双层印花税+佣金约 0.15%，对 +3.5% 目标影响约 4%）；
  · `signal_history` 中 `stop_loss >= entry_price` 的 979 条脏数据已剔除；
  · 样本仍偏小（plans 约 34 个触发 / signals 约 2447 条），
    **结论随样本变化，不要把某一次的结果当定论**。

【用法】
  python scripts/stop_loss_study.py                    # 两个源都跑
  python scripts/stop_loss_study.py --source plans     # 只看交易计划
  python scripts/stop_loss_study.py --stops 2,3,4,5
  python scripts/stop_loss_study.py --hold 20 --limit 500
  python scripts/stop_loss_study.py --json             # 机器可读（留档/前后对比）
================================================================================
"""
import argparse
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from app.database import db  # noqa: E402

DATE_MAX = "2099-12-31"
BATCH = 60           # IN 子句分批。★ 别调大：200 个 code 的 IN + 数年历史实测会
#                      把 Supabase 连接拖到 60s 超时（本地→东京区域网络慢）。60 稳定。


def _d(v) -> str:
    """统一日期为 `YYYY-MM-DD` 字符串（DB 里可能是 date / timestamp / text）。"""
    return str(v or "")[:10]


def _plus_days(date_str: str, days: int) -> str:
    """`YYYY-MM-DD` 加自然日（用于把查询上界收到"最后一个信号 + 持有期"附近）。"""
    from datetime import date, timedelta
    try:
        return (date.fromisoformat(_d(date_str)) + timedelta(days=days)).isoformat()
    except Exception:
        return DATE_MAX


def _load_bars(codes, date_from: str, date_to: str = DATE_MAX) -> dict:
    """批量取 K 线 → `{code: [(date, open, high, low, close), ...]}`（按日期升序）。

    ★ 一次批量而不是逐条查：2447 条样本逐条 `db.fetch` 实测要 160s，
      批量后 <15s。这是本脚本唯一需要操心的性能点。
    ★ `date_to` **必须传**一个收紧的上界（调用方用 `_plus_days(dmax, hold*2+30)`）：
      原来只给 `date >= date_from`，等于把每只票的**全部历史**都拉出来，
      实测直接把连接拖到 60s 超时。
    """
    out = {}
    uniq = [c for c in dict.fromkeys(codes) if c]
    for i in range(0, len(uniq), BATCH):
        chunk = uniq[i:i + BATCH]
        ph = ",".join(["%s"] * len(chunk))
        rows = db.fetch(
            "SELECT code, date, open, high, low, close FROM backtest_prices "
            f"WHERE code IN ({ph}) AND date >= %s AND date <= %s "
            "ORDER BY code, date",
            tuple(chunk) + (date_from, date_to)) or []
        for r in rows:
            out.setdefault(r["code"], []).append((
                _d(r["date"]),
                float(r["open"] or 0), float(r["high"] or 0),
                float(r["low"] or 0), float(r["close"] or 0),
            ))
    return out


def _sim(bars, entry: float, tgt: float, stop_pct: float):
    """回放一组 K 线，返回 `(结局, 收益率%)`。见文件头「方法」。"""
    sp = entry * (1 - stop_pct / 100.0)
    for _dt, op, hi, lo, _cl in bars:
        if lo > 0 and lo <= sp:
            # 跳空低开：成交价按更差的 open（比按 sp 成交更保守）
            fill = op if (op > 0 and op < sp) else sp
            return ("stop", (fill / entry - 1) * 100)
        if hi >= tgt:
            return ("target", (tgt / entry - 1) * 100)
    if bars:
        return ("timeout", (bars[-1][4] / entry - 1) * 100)
    return ("timeout", 0.0)


def _after(bars, date_from: str, hold: int):
    """取 `date > date_from` 的前 hold 根（`>` 而非 `>=`：T+1 才可卖）。"""
    sel = [b for b in bars if b[0] > date_from]
    return sel[:hold]


def _agg(results):
    """把 `{stop_pct: [(结局, 收益), ...]}` 汇成可打印的行。"""
    rows = []
    for c in sorted(results):
        rs = results[c]
        if not rs:
            continue
        n = len(rs)
        st = sum(1 for r in rs if r[0] == "stop")
        tg = sum(1 for r in rs if r[0] == "target")
        win = sum(1 for r in rs if r[1] > 0)
        rows.append({
            "stop_pct": c, "n": n, "stopped": st, "targeted": tg,
            "timeout": n - st - tg,
            "win_rate": round(win / n * 100, 1),
            "expectancy": round(sum(r[1] for r in rs) / n, 2),
        })
    return rows


def _print_rows(title, rows, note=""):
    print(title)
    if note:
        print(note)
    if not rows:
        print("  （无有效样本）\n")
        return
    print("%-8s %-6s %-7s %-6s %-8s %-10s" % (
        "止损", "样本", "止损数", "达目标", "胜率", "期望/笔"))
    print("-" * 52)
    best = max(rows, key=lambda r: r["expectancy"])
    for r in rows:
        mark = "  <= 最优" if r is best else ""
        print("%-8s %-6d %-7d %-6d %5.1f%%  %+8.2f%%%s" % (
            "-%.1f%%" % r["stop_pct"], r["n"], r["stopped"],
            r["targeted"], r["win_rate"], r["expectancy"], mark))
    print()


def study_plans(stops, hold, limit):
    """交易计划口径（目标 ~+3.5%）。"""
    sql = ("SELECT code, buy_price, target, created_at FROM user_trade_plans "
           "WHERE buy_price > 0 AND target > 0 AND stop_loss > 0 "
           "AND target > buy_price AND stop_loss < buy_price "
           "ORDER BY created_at")
    plans = db.fetch(sql) or []
    if limit:
        plans = plans[:limit]
    if not plans:
        return {"error": "no plans", "rows": [], "triggered": 0}

    dmin = min(_d(p["created_at"]) for p in plans if p.get("created_at"))
    dmax = max(_d(p["created_at"]) for p in plans if p.get("created_at"))
    bars_map = _load_bars([p["code"] for p in plans], dmin, _plus_days(dmax, 60))

    res = {c: [] for c in stops}
    triggered = 0
    no_bars = 0
    for p in plans:
        bars = bars_map.get(p["code"]) or []
        if len(bars) < 3:
            no_bars += 1
            continue
        start = _d(p.get("created_at"))
        buy = float(p["buy_price"])
        tgt = float(p["target"])
        # 建仓点触发：起始日之后 first bar with low <= buy
        ti = None
        for i, b in enumerate(bars):
            if b[0] < start:
                continue
            if b[3] > 0 and b[3] <= buy:
                ti = i
                break
        if ti is None:
            continue
        after = bars[ti + 1: ti + 1 + hold]     # T+1 起
        if len(after) < 2:
            continue
        triggered += 1
        for c in stops:
            res[c].append(_sim(after, buy, tgt, c))

    return {"rows": _agg(res), "triggered": triggered,
            "total": len(plans), "no_bars": no_bars}


def study_signals(stops, hold, limit):
    """战法信号口径（目标 ~+10.3%，止损原始 -7.1%）。"""
    sql = ("SELECT code, signal_date, entry_price, target_price FROM signal_history "
           "WHERE entry_price > 0 AND stop_loss > 0 AND target_price > 0 "
           "AND stop_loss < entry_price AND target_price > entry_price "
           "ORDER BY signal_date")
    sigs = db.fetch(sql) or []
    if limit:
        sigs = sigs[:limit]
    if not sigs:
        return {"error": "no signals", "rows": [], "used": 0}

    dmin = min(_d(s["signal_date"]) for s in sigs if s.get("signal_date"))
    dmax = max(_d(s["signal_date"]) for s in sigs if s.get("signal_date"))
    # 上界收到「最后一个信号 + 持有期×2（自然日宽松）+ 30 天」
    bars_map = _load_bars([s["code"] for s in sigs], dmin,
                          _plus_days(dmax, hold * 2 + 30))

    res = {c: [] for c in stops}
    used = 0
    for s in sigs:
        bars = _after(bars_map.get(s["code"]) or [], _d(s.get("signal_date")), hold)
        if len(bars) < 3:
            continue
        entry = float(s["entry_price"])
        tgt = float(s["target_price"])
        used += 1
        for c in stops:
            res[c].append(_sim(bars, entry, tgt, c))

    return {"rows": _agg(res), "used": used, "total": len(sigs)}


def main():
    ap = argparse.ArgumentParser(
        description="止损档位研究（交易计划 / 战法信号两套口径分开跑）")
    ap.add_argument("--source", choices=["plans", "signals", "both"],
                    default="both", help="数据源（默认 both）")
    ap.add_argument("--stops", default="2,2.5,3,3.5,4,5,6,8",
                    help="止损档位，逗号分隔（百分数，默认 2,2.5,3,3.5,4,5,6,8）")
    ap.add_argument("--hold", type=int, default=20,
                    help="最长持有交易日（默认 20）")
    ap.add_argument("--limit", type=int, default=0,
                    help="限制样本数（0=不限；调试时用 300 即可）")
    ap.add_argument("--json", action="store_true", help="输出 JSON（供留档/对比）")
    args = ap.parse_args()

    try:
        stops = sorted({float(x) for x in args.stops.split(",") if x.strip()})
    except ValueError:
        print("::error::--stops 解析失败，示例：--stops 2,3,4,5")
        return 2
    stops = [s for s in stops if 0 < s < 50]
    if not stops:
        print("::error::--stops 为空")
        return 2

    payload = {"hold": args.hold, "stops": stops, "sources": {}}

    if args.source in ("plans", "both"):
        r = study_plans(stops, args.hold, args.limit)
        payload["sources"]["plans"] = r
        if not args.json:
            _print_rows(
                "=== 交易计划（目标 ~+3.5%）===",
                r.get("rows") or [],
                "  触发建仓点 %d / 共 %d 个（无K线 %d）" % (
                    r.get("triggered", 0), r.get("total", 0), r.get("no_bars", 0)))
            print("  ⚠ 这组是**短线口径**（目标近），止损放宽能提升；")
            print("    但 -2% 到 -5% 的差异很小，改之前先看样本量。\n")

    if args.source in ("signals", "both"):
        r = study_signals(stops, args.hold, args.limit)
        payload["sources"]["signals"] = r
        if not args.json:
            _print_rows(
                "=== 战法信号（目标 ~+10.3%）===",
                r.get("rows") or [],
                "  有效回放 %d / 共 %d 条" % (r.get("used", 0), r.get("total", 0)))
            print("  ⚠ 这组目标远（+10%），**放宽止损只会亏更多** ——")
            print("    问题不在止损宽度，在目标可达性（20 日内达成率个位数）。\n")

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("提示：样本积累后重跑本脚本（建议 plans >= 100 个触发再定论）；")
        print("      --json 可留档，便于两次结果直接对比。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
