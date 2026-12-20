# -*- coding: utf-8 -*-
"""P1 候选策略影子台账 CLI（只观察，不进决策链）—— 2026-12-20

用法：
    python scripts/candidate_lab_shadow.py --action run          # 记录最新扫描日 + 自愈补录 + 回填 + 报告
    python scripts/candidate_lab_shadow.py --action record --date 2026-12-21
    python scripts/candidate_lab_shadow.py --action backfill      # 只做自愈补录（漏记的交易日/策略）
    python scripts/candidate_lab_shadow.py --action update
    python scripts/candidate_lab_shadow.py --action report [--json]
    python scripts/candidate_lab_shadow.py --action health [--json]   # 采集健康诊断（只读）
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


def _print_health(hl: dict) -> None:
    if not hl:
        return
    est = hl.get("est_first_verdict") or {}
    prog = (hl.get("progress") or {}).values()
    best = max((p.get("filled_days", 0) for p in prog), default=0)
    print(f"采集健康 [{hl.get('status')}]  今天 {hl.get('today')}  前瞻起点 {hl.get('forward_start')}")
    print(f"  最近记录日 {hl.get('last_record_day') or '—'} · 最近回填 {hl.get('last_fill_at') or '—'} · "
          f"前瞻 {hl.get('forward_rows', 0)} 行 / {hl.get('forward_days', 0)} 日 · "
          f"样例行(is_forward=0) {hl.get('sample_rows', 0)}")
    print(f"  前瞻行状态: 已成交 {hl.get('forward_filled', 0)} / 跳过 {hl.get('forward_skipped', 0)} / "
          f"待定 {hl.get('forward_pending', 0)}（久未回填 {hl.get('stale_pending', 0)}）")
    print(f"  前瞻起点后交易日 {hl.get('trading_days_elapsed', 0)} · 有候选扫描 {hl.get('scan_days', 0)} · "
          f"上游无扫描 {len(hl.get('no_scan_days') or [])} · "
          f"有扫描但缺记录 {len(hl.get('missing_record_days') or [])}"
          f"（连续 {hl.get('missing_streak', 0)}）")
    for w in hl.get("warnings") or []:
        print(f"  [WARN] {w.get('text')}")
    for n in hl.get("notices") or []:
        print(f"  [提示] {n.get('text')}")
    print(f"  距首个结论: 最多已成交信号日 {best} / {hl.get('min_signal_days')} · "
          f"最早约 {est.get('date') or '—'}"
          f"{'（按工作日外推，未扣假期）' if est.get('estimated') else ''}")
    lb = hl.get("last_batch") or {}
    for k in ("candidate_lab_shadow", "candidate_lab_paper"):
        v = lb.get(k) or {}
        print(f"  最近日批 {k}: {v.get('at') or '—'} | {str(v.get('note') or '')[:110]}")


def _print_report(rep: dict) -> None:
    if not rep.get("ok"):
        print("失败:", rep.get("error"))
        _print_health(rep.get("health") or {})
        return
    p = rep.get("period") or {}
    print("=" * 110)
    print(f"P1 候选策略影子台账  前瞻起点 {rep.get('forward_start')}  "
          f"区间 {p.get('start') or '—'} ~ {p.get('end') or '—'}  "
          f"影子行 {rep.get('n_rows', 0)} 行 / 样本日 {rep.get('sample_days', 0)}  "
          f"GO {','.join(rep.get('go') or []) or '无'}")
    if rep.get("note"):
        print(rep["note"])
    rows = rep.get("strategies") or []
    if rows:
        print(f"{'策略':<22}{'成交日':>6}{'信号日':>6}{'笔数':>6}{'胜率%':>7}{'均收益%':>8}"
              f"{'盈亏比':>7}{'回撤%':>7}  {'结论':<12}说明")
        print("-" * 110)
        for s in rows:
            print(f"{s.get('label', s.get('key')):<22}{s.get('n_days', 0):>6}"
                  f"{s.get('signal_days', 0):>6}{s.get('n', 0):>6}"
                  f"{_num(s.get('win_rate'), 1):>7}"
                  f"{_num(s.get('avg_ret'), 2):>8}{_num(s.get('profit_factor'), 2):>7}"
                  f"{_num(s.get('max_drawdown'), 2):>7}  "
                  f"{str(s.get('verdict')):<12}{str(s.get('verdict_reason'))[:60]}")
        print("-" * 110)
    _print_health(rep.get("health") or {})
    print(rep.get("disclaimer") or "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=("run", "record", "backfill", "update",
                                         "report", "health"),
                    default="run")
    ap.add_argument("--date", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from app import candidate_lab_shadow as sh
    if args.action == "record":
        out = sh.record_day(args.date)
    elif args.action == "backfill":
        out = sh.backfill_missing()
    elif args.action == "update":
        out = sh.update_shadow()
    elif args.action == "report":
        out = sh.report()
    elif args.action == "health":
        out = sh.health()
    else:
        rec = sh.record_day(args.date)
        back = sh.backfill_missing()
        upd = sh.update_shadow()
        rep = sh.report()
        out = {"record": rec, "backfill": back, "update": upd, "report": rep}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0 if (out.get("ok", True) if isinstance(out, dict) else True) else 1
    if args.action == "report":
        _print_report(out)
        return 0
    if args.action == "health":
        _print_health(out)
        return 0 if out.get("status") != "warn" else 1
    if args.action in ("record", "update", "backfill"):
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0 if out.get("ok") else 1
    print("记录:", {k: out["record"].get(k) for k in
                    ("ok", "date", "forward", "rows", "frozen", "drift",
                     "facts_missing", "error")})
    print("补录:", {k: out["backfill"].get(k) for k in
                    ("ok", "missing", "days", "failed", "recorded", "error")})
    print("回填:", {k: out["update"].get(k) for k in
                    ("ok", "checked", "filled", "skipped", "pending", "calendar_gap", "error")})
    _print_report(out["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
