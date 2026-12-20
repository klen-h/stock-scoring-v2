# -*- coding: utf-8 -*-
"""消息映射「主力净流入Top5」独立前瞻影子 CLI（只观察，不进决策链；2026-12-20 预登记）

预登记：docs/plans/PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md

用法：
    python scripts/jin10_map_shadow.py --action run            # 记录当日 + 自愈补录 + 回填 + 报告（写库）
    python scripts/jin10_map_shadow.py [--json]                # 默认 = report，只读；--json 输出月度复核契约
                                                              # （edge_verify.run_script 就是这样调用的）
    python scripts/jin10_map_shadow.py --action record --date 2026-12-21
    python scripts/jin10_map_shadow.py --action backfill       # 只做自愈补录（漏记的映射日 / 待补的 flow_top5）
    python scripts/jin10_map_shadow.py --action update
    python scripts/jin10_map_shadow.py --action report [--json]
    python scripts/jin10_map_shadow.py --action health [--json]   # 采集健康诊断（只读）
    python scripts/jin10_map_shadow.py --action dry-run --start 2026-12-07 --end 2026-12-18
                                                              # 只算不写：样本内等价性检查
    任何 action 都可加 --no-external：不走东财/腾讯/新浪兜底，只用库内行情（离线/防限流）。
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
    prog = hl.get("progress") or {}
    print(f"采集健康 [{hl.get('status')}]  今天 {hl.get('today')}  前瞻起点 {hl.get('forward_start')}")
    print(f"  最近记录日 {hl.get('last_record_day') or '—'} · 最近回填 {hl.get('last_fill_at') or '—'} · "
          f"前瞻 {hl.get('forward_rows', 0)} 行 / {hl.get('forward_days', 0)} 日 · "
          f"样例行(is_forward=0) {hl.get('sample_rows', 0)}")
    print(f"  前瞻行状态: 已成交 {hl.get('forward_filled', 0)} / 跳过 {hl.get('forward_skipped', 0)} / "
          f"待定 {hl.get('forward_pending', 0)}（久未回填 {hl.get('stale_pending', 0)}）")
    print(f"  前瞻起点后交易日 {hl.get('trading_days_elapsed', 0)} · 有映射 {hl.get('mapping_days', 0)} · "
          f"交易日无映射 {len(hl.get('no_mapping_days') or [])} · "
          f"有映射但缺记录 {len(hl.get('missing_record_days') or [])}"
          f"（连续 {hl.get('missing_streak', 0)}）· "
          f"D-1 事实宽表仍缺 {len(hl.get('facts_missing_days') or [])}")
    for w in hl.get("warnings") or []:
        print(f"  [WARN] {w.get('text')}")
    for n in hl.get("notices") or []:
        print(f"  [提示] {n.get('text')}")
    print(f"  进度: flow_top5 已成交 {prog.get('n_filled', 0)} 笔 / {prog.get('filled_days', 0)} 映射日"
          f" · 阶段 {prog.get('stage')}")
    for k in ("to_interim", "to_primary", "to_extend"):
        left = prog.get(k) or {}
        print(f"    距 {k[3:]}: 还差 {left.get('trades', 0)} 笔 / {left.get('mapping_days', 0)} 映射日")
    print(f"  最早约: 中期查看 {prog.get('est_interim') or '—'} · 主判据点 {prog.get('est_primary') or '—'}"
          "（按工作日外推，未扣假期；估算不是判据）")
    lb = hl.get("last_batch") or {}
    print(f"  最近日批: {lb.get('at') or '—'} | {str(lb.get('note') or lb.get('error') or '')[:110]}")


def _print_report(rep: dict) -> None:
    if not rep.get("ok"):
        print("失败:", rep.get("error"))
        _print_health(rep.get("health") or {})
        return
    p = rep.get("period") or {}
    print("=" * 112)
    print(f"消息映射 flow_top5 前瞻影子  前瞻起点 {rep.get('forward_start')}  "
          f"区间 {p.get('start') or '—'} ~ {p.get('end') or '—'}  "
          f"影子行 {rep.get('n_rows', 0)} / 映射日 {rep.get('sample_days', 0)}")
    if rep.get("note"):
        print(rep["note"])
    print(f"阶段 {rep.get('stage')} · 结论 {rep.get('conclusion')} —— {rep.get('conclusion_text')}")
    rows = rep.get("strategies") or []
    if rows:
        print(f"{'策略':<24}{'笔数':>5}{'映射日':>7}{'胜率%':>7}{'95%CI':>13}{'均收益%':>8}"
              f"{'盈亏比':>7}{'回撤%':>7}{'累计%':>7}{'夏普':>6}  {'裁决':<9}跳过/待定")
        print("-" * 112)
        for s in rows:
            ci = s.get("win_ci95") or [None, None]
            ci_s = f"{ci[0]}~{ci[1]}" if ci[0] is not None else "—"
            print(f"{s.get('label', s.get('key')):<24}{s.get('n', 0):>5}{s.get('n_days', 0):>7}"
                  f"{_num(s.get('win_rate'), 1):>7}{ci_s:>13}"
                  f"{_num(s.get('avg_ret'), 2):>8}{_num(s.get('profit_factor'), 2):>7}"
                  f"{_num(s.get('max_drawdown'), 2):>7}{_num(s.get('total_return'), 2):>7}"
                  f"{_num(s.get('sharpe'), 2):>7}  {str(s.get('verdict')):<9}"
                  f"{s.get('skip_reasons') or ''}/{s.get('n_pending', 0)}")
        print("-" * 112)
        for s in rows:
            print(f"  {s.get('key')}: {s.get('verdict_reason')}")
    _print_health(rep.get("health") or {})
    print(rep.get("disclaimer") or "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=("report", "run", "record", "backfill", "update",
                                         "health", "dry-run"),
                    default="report",
                    help="默认 report（只读）；run/record/backfill/update 才写库")
    ap.add_argument("--date", default=None)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-external", action="store_true",
                    help="不走东财/腾讯/新浪兜底，只用库内行情")
    args = ap.parse_args()
    ext = not args.no_external

    from app import jin10_map_shadow as sh
    if args.action == "record":
        out = sh.record_day(args.date, allow_external=ext)
    elif args.action == "backfill":
        out = sh.backfill_missing(allow_external=ext)
    elif args.action == "update":
        out = sh.update(allow_external=ext)
    elif args.action == "report":
        out = sh.report()
    elif args.action == "health":
        out = sh.health()
    elif args.action == "dry-run":
        if not args.start or not args.end:
            print("--action dry-run 需要 --start 与 --end")
            return 2
        out = sh.dry_run(args.start, args.end, allow_external=ext)
    else:
        rec = sh.record_day(args.date, allow_external=ext)
        back = sh.backfill_missing(allow_external=ext)
        upd = sh.update(allow_external=ext)
        rep = sh.report()
        out = {"record": rec, "backfill": back, "update": upd, "report": rep}
    if args.json:
        if args.action == "report":
            out = sh.verify()                 # 月度复核契约：{script, verdict, n, need, unit, detail, ...}
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0 if (out.get("ok", True) if isinstance(out, dict) else True) else 1
    if args.action == "report":
        _print_report(out)
        return 0
    if args.action == "health":
        _print_health(out)
        return 0 if out.get("status") != "warn" else 1
    if args.action == "dry-run":
        if not out.get("ok"):
            print("失败:", out.get("error"))
            return 1
        for d in out.get("days") or []:
            print(" ", d)
        _print_report({**out, "forward_start": args.start, "n_rows": out.get("n_rows"),
                       "sample_days": len([x for x in out.get("days") or [] if "picks" in x]),
                       "period": {"start": out.get("start"), "end": out.get("end")},
                       "health": None, "disclaimer": "只算不写（dry-run）"})
        return 0
    if args.action in ("record", "update", "backfill"):
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0 if out.get("ok") else 1
    print("记录:", {k: out["record"].get(k) for k in
                    ("ok", "date", "rows", "n_valid", "n_picks", "picks", "frozen", "drift",
                     "facts_missing", "late_recorded", "filled", "skipped", "pending",
                     "finalized", "note", "error")})
    print("补录:", {k: out["backfill"].get(k) for k in
                    ("ok", "days", "failed", "facts_missing", "finalized", "checked", "error")})
    print("回填:", {k: out["update"].get(k) for k in
                    ("ok", "checked", "filled", "skipped", "pending", "changed", "error")})
    _print_report(out["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
