# -*- coding: utf-8 -*-
"""P1 候选策略影子台账 CLI（只观察，不进决策链）—— 2026-12-20

用法：
    python scripts/candidate_lab_shadow.py --action run          # 记录最新扫描日 + 回填 + 报告
    python scripts/candidate_lab_shadow.py --action record --date 2026-12-21
    python scripts/candidate_lab_shadow.py --action update
    python scripts/candidate_lab_shadow.py --action report [--json]
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.join(os.path.dirname(_HERE), "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _num(v, nd=2, suffix=""):
    return "—" if v is None else f"{v:+.{nd}f}{suffix}" if suffix else f"{v:.{nd}f}"


def _print_report(rep: dict) -> None:
    if not rep.get("ok"):
        print("失败:", rep.get("error"))
        return
    print("=" * 110)
    print(f"P1 候选策略影子台账  前瞻起点 {rep.get('forward_start')}  "
          f"区间 {(rep.get('period') or {}).get('start', '—')} ~ "
          f"{(rep.get('period') or {}).get('end', '—')}  "
          f"影子行 {rep.get('n_rows', 0)} 行 / 样本日 {rep.get('sample_days', 0)}")
    if rep.get("note"):
        print(rep["note"])
    rows = rep.get("strategies") or []
    if rows:
        print(f"{'策略':<22}{'样本日':>6}{'笔数':>6}{'胜率%':>7}{'均收益%':>8}"
              f"{'盈亏比':>7}{'回撤%':>7}  {'结论':<12}说明")
        print("-" * 110)
        for s in rows:
            print(f"{s.get('label', s.get('key')):<22}{s.get('n_days', 0):>6}"
                  f"{s.get('n', 0):>6}{_num(s.get('win_rate'), 1):>7}"
                  f"{_num(s.get('avg_ret'), 2):>8}{_num(s.get('profit_factor'), 2):>7}"
                  f"{_num(s.get('max_drawdown'), 2):>7}  "
                  f"{str(s.get('verdict')):<12}{str(s.get('verdict_reason'))[:60]}")
        print("-" * 110)
    print(rep.get("disclaimer") or "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=("run", "record", "update", "report"),
                    default="run")
    ap.add_argument("--date", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from app import candidate_lab_shadow as sh
    if args.action == "record":
        out = sh.record_day(args.date)
    elif args.action == "update":
        out = sh.update_shadow()
    elif args.action == "report":
        out = sh.report()
    else:
        rec = sh.record_day(args.date)
        upd = sh.update_shadow()
        rep = sh.report()
        out = {"record": rec, "update": upd, "report": rep}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0 if (out.get("ok", True) if isinstance(out, dict) else True) else 1
    if args.action == "report":
        _print_report(out)
        return 0
    if args.action in ("record", "update"):
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0
    print("记录:", {k: out["record"].get(k) for k in ("ok", "date", "forward", "rows", "error")})
    print("回填:", {k: out["update"].get(k) for k in ("ok", "checked", "filled", "skipped", "pending", "error")})
    _print_report(out["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
