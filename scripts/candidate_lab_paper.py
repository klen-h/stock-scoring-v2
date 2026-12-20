# -*- coding: utf-8 -*-
"""P2 候选策略纸面组合 CLI（只观察，不进决策链）—— 2026-12-20

用法：
    python scripts/candidate_lab_paper.py --action run --date 2026-12-22
    python scripts/candidate_lab_paper.py --action report [--json]
    python scripts/candidate_lab_paper.py --action unfreeze --strategy conf_top5_gap3
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.join(os.path.dirname(_HERE), "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _n(v, nd=2, plus=False):
    if v is None:
        return "—"
    return (f"{v:+.{nd}f}" if plus else f"{v:.{nd}f}")


def _print_report(rep: dict) -> None:
    if not rep.get("ok"):
        print("失败:", rep.get("error"))
        return
    print("=" * 118)
    go = rep.get("go") or []
    print(f"P2 候选策略纸面组合  当前 GO: {', '.join(go) if go else '无'}")
    if rep.get("note"):
        print(rep["note"])
    accs = rep.get("accounts") or []
    if accs:
        print(f"{'策略':<20}{'P1裁决':<12}{'现金':>13}{'已实现':>12}{'最新净值':>14}"
              f"{'持仓':>5}{'待确认':>6}{'已平':>5}{'胜率%':>7}{'均收益%':>8}  冻结/冷却")
        print("-" * 118)
        for a in accs:
            flag = []
            if a.get("risk_frozen"):
                flag.append("回撤冻结")
            if a.get("cooldown_active"):
                flag.append(f"连亏冷却中（{a.get('cooldown_day')} 触发）")
            elif a.get("cooldown_day"):
                flag.append(f"冷却已过（{a.get('cooldown_day')} 触发）")
            if a.get("n_overdue"):
                flag.append(f"到期未平{a['n_overdue']}")
            if a.get("n_late_exit"):
                flag.append(f"迟到平仓{a['n_late_exit']}")
            print(f"{a['strategy']:<20}{str(a.get('verdict')):<12}"
                  f"{_n(a.get('cash')):>13}{_n(a.get('realized_pnl'), 2, True):>12}"
                  f"{_n(a.get('last_equity')):>14}{a.get('n_holding', 0):>5}"
                  f"{a.get('n_pending', 0):>6}{a.get('n_closed', 0):>5}"
                  f"{_n(a.get('win_rate'), 1):>7}{_n(a.get('avg_ret'), 2, True):>8}  {'/'.join(flag)}")
            sr = a.get("skip_reasons") or {}
            if sr:
                print(f"{'':<20}跳过原因: " + " · ".join(f"{k}×{v}" for k, v in sorted(sr.items(), key=lambda kv: -kv[1])))
        print("-" * 118)
        for a in accs:
            if a.get("holdings"):
                print(f"[{a['strategy']}] 持仓:")
                for h in a["holdings"]:
                    print(f"  {h.get('code')} {h.get('name') or ''} "
                          f"入场 {h.get('entry_date')} @{h.get('entry_price')} "
                          f"×{h.get('shares')} 成本 {h.get('cost_value')}")
    print("红线：仅 P1 判据 GO 的策略才能建仓；独立虚拟账户；不碰生产 paper_* 表。")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=("run", "report", "unfreeze"), default="run")
    ap.add_argument("--date", default=None)
    ap.add_argument("--strategy", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from app import candidate_lab_paper as paper
    if args.action == "unfreeze":
        if not args.strategy:
            print("--strategy required")
            return 2
        out = paper.unfreeze(args.strategy)
    elif args.action == "report":
        out = paper.report()
    else:
        out = paper.step(day=args.date)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0 if out.get("ok") else 1
    if args.action == "report":
        _print_report(out)
    elif args.action == "unfreeze":
        print(json.dumps(out, ensure_ascii=False, default=str))
    else:
        print(json.dumps(out, ensure_ascii=False, default=str))
        print()
        _print_report(paper.report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
