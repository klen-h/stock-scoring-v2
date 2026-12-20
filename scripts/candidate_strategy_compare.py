# -*- coding: utf-8 -*-
"""
候选策略对比实验室 CLI（P0，2026-12-20）—— 纯研究，只读

用法：
    python scripts/candidate_strategy_compare.py
    python scripts/candidate_strategy_compare.py --days 60 --hold 5 --top 5
    python scripts/candidate_strategy_compare.py --json

同一候选集（`strategy_results` 当日并集，按 code 去重）、同一撮合口径
（T+1 开盘 / 持有 N 日收盘 / 扣双边成本 / 等权），比较 8 个排序与择时策略。
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.join(os.path.dirname(_HERE), "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _fmt(v, suffix=""):
    if v is None:
        return "—"
    return f"{v:+.2f}{suffix}" if isinstance(v, (int, float)) else str(v)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--hold", type=int, default=5)
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from app import candidate_lab as lab
    r = lab.run_compare(days=args.days, hold_days=args.hold,
                        top_n=args.top, start=args.start, end=args.end)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, default=str))
        return 0
    if not r.get("ok"):
        print("失败:", r.get("error"))
        return 1
    p = r["period"]
    c = r["candidates"]
    b = r["benchmark"]
    print("=" * 100)
    print(f"候选策略对比（P0）  区间 {p['start']} ~ {p['end']}  "
          f"候选日均 {c['avg_per_day']} 只 / 最多 {c['max_per_day']} 只 / {c['days']} 日")
    _bmdd = (f"{b.get('max_drawdown'):.2f}%" if b.get("max_drawdown") is not None else "—")
    print(f"口径: 入场=T+1开盘 | 持有={r['params']['hold_days']}个交易日收盘 | "
          f"成本={r['params']['cost_total_pct']}% | 等权 | 上证指数同期 "
          f"{_fmt(b.get('total_return'), '%')}（最大回撤 {_bmdd}）")
    print("=" * 100)
    head = (f"{'策略':<22}{'笔数':>5}{'胜率%':>7}{'均收益%':>8}{'中位%':>8}"
            f"{'盈亏比':>7}{'累计%':>8}{'最大回撤%':>9}{'夏普':>6}")
    print(head)
    print("-" * 100)
    for s in r["strategies"]:
        print(f"{s['label']:<22}{s['n']:>5}"
              f"{(s['win_rate'] if s['win_rate'] is not None else float('nan')):>7.1f}"
              f"{(s['avg_ret'] if s['avg_ret'] is not None else float('nan')):>8.2f}"
              f"{(s['median_ret'] if s['median_ret'] is not None else float('nan')):>8.2f}"
              f"{(s['profit_factor'] if s['profit_factor'] is not None else float('nan')):>7.2f}"
              f"{s['total_return']:>8.2f}{s['max_drawdown']:>9.2f}"
              f"{(s['sharpe'] if s['sharpe'] is not None else float('nan')):>6.2f}")
    print("-" * 100)
    print("跳过: " + " | ".join(
        f"{s['label']}: 高开{ s['skipped'].get('gap',0)}/无价{s['skipped'].get('no_price',0)}/"
        f"未到期{s['skipped'].get('unmatured',0)}" for s in r["strategies"]))
    if r.get("sample_warning"):
        print("⚠", r["sample_warning"])
    print(r["disclaimer"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
