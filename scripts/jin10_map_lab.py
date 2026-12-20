# -*- coding: utf-8 -*-
"""消息映射股策略筛选与回测 CLI（只读研究）—— 2026-12-20

用法：
    python scripts/jin10_map_lab.py                # 历史初筛 + 映射股回测
    python scripts/jin10_map_lab.py --json         # 输出完整 JSON
    python scripts/jin10_map_lab.py --no-screen    # 只跑映射股回测
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.join(os.path.dirname(_HERE), "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _f(v, nd=1, sign=False, suffix=""):
    if v is None:
        return "—"
    return (f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}") + suffix


def _ci(ci):
    if not ci or ci[0] is None:
        return "—"
    return f"{ci[0]:.1f}~{ci[1]:.1f}"


def _print_screen(sc):
    print("=" * 126)
    print("【一】项目历史初筛（先筛原本胜率较高的策略）")
    print(f"  战法窗口 {sc['periods']['war'][0]} ~ {sc['periods']['war'][1]} · 持 {sc['params']['war_hold_days']} 日；"
          f"候选因子规则窗口 {sc['periods']['factor'][0]} ~ {sc['periods']['factor'][1]} · 持 {sc['params']['factor_hold_days']} 日")
    c = sc["criteria"]
    print(f"  门槛：已平 ≥{c['min_trades']} 笔 · 胜率 ≥{c['min_win_rate_pct']}% · 盈亏比 ≥{c['min_profit_factor']} · "
          f"均收益 >{c['min_avg_ret_pct']}% · 周期 ≥{c['min_period_trading_days']} 交易日")
    for title, rows in (("10 个战法", sc["war"]), ("8 个候选因子规则", sc["factor"])):
        print(f"\n-- {title} --")
        print(f"{'策略':<26}{'笔数':>5}{'胜率%':>7}{'95%CI':>13}{'均收益%':>8}{'盈亏比':>7}"
              f"{'回撤%':>7}{'累计%':>7}  {'结论':<12}说明")
        print("-" * 126)
        for r in rows:
            print(f"{(r.get('label') or r['key'])[:24]:<26}{(r.get('n') or 0):>5}"
                  f"{_f(r.get('win_rate'), 1):>7}{_ci(r.get('win_ci95')):>13}"
                  f"{_f(r.get('avg_ret'), 2, True):>8}{_f(r.get('profit_factor'), 2):>7}"
                  f"{_f(r.get('max_drawdown'), 2):>7}{_f(r.get('total_return'), 2, True):>7}  "
                  f"{str(r.get('verdict')):<12}{str(r.get('verdict_reason'))[:40]}")
    passed = sc.get("passed") or []
    print("\n初筛通过（PASS，排除基准）：" + ("、".join(
        f"{x['label']}({x['key']})" for x in passed) if passed else "无"))
    print("注：候选因子规则中的'置信度'来自战法扫描结果；映射股大多没有战法置信度，"
          "故映射股回测改用项目事实宽表可得的因子/映射规则（见第二部分）。")


def _print_mapped(mp):
    u = mp["universe"]
    print("\n" + "=" * 126)
    print("【二】消息映射股回测（映射日 D 开盘入场 · 主口径 T+1 · 扣 0.30% 双边成本）")
    print(f"  映射日 {u['n_mapping_dates']} 天（{u['mapping_dates'][0] if u['mapping_dates'] else '—'} ~ "
          f"{u['mapping_dates'][-1] if u['mapping_dates'] else '—'}） · 映射股票日 {u['mapped_stock_days']} · "
          f"去重 {u['unique_codes']} 只 · 有效可交易 {u['valid_stock_days']} 股票日 · 排除 {u['excluded']}")
    src = u.get("klines_sources") or {}
    print(f"  行情覆盖 {u.get('klines_loaded')} 只（本地库 {src.get('db', 0)} / 项目源 {src.get('project', 0)} / "
          f"新浪兜底 {src.get('sina', 0)} / 缺失 {len(src.get('missing') or [])}）")
    print("  每日有效池：" + " · ".join(f"{x['date'][5:]} {x['valid']}/{x['mapped']}" for x in u.get("per_date") or []))
    p = mp["params"]
    print(f"  参数：资金 {p['capital']:,.0f} 元/策略等权 · 频率 仅映射日信号 · 入场 {p['entry']} · "
          f"退出 {p['exit_primary']}；敏感性 {', '.join(p['exit_sensitivity'])} · 成本 {p['cost']['round_trip_total_pct']}%")
    c = mp["criteria"]
    print(f"  判据（主口径）：样本 ≥{c['min_trades']} 笔且 ≥{c['min_signal_days']} 映射日；"
          f"PASS 胜率≥{c['pass']['win_rate_pct']}% & 盈亏比≥{c['pass']['profit_factor']} & 跑赢全买≥{c['pass']['beat_all_equal_pp']}pp；"
          f"NEAR 胜率≥{c['near']['win_rate_pct']}% & 盈亏比≥{c['near']['profit_factor']} & 跑赢两基准")
    for hold in ("1", "3", "5"):
        rows = (mp.get("backtest") or {}).get(hold) or []
        if not rows:
            continue
        prim = "（主口径）" if hold == "1" else "（敏感性）"
        print(f"\n-- 持有 {hold} 个交易日{prim} --")
        print(f"{'策略':<28}{'笔数':>5}{'映射日':>6}{'胜率%':>7}{'95%CI':>13}{'均收益%':>8}"
              f"{'盈亏比':>7}{'回撤%':>7}{'累计%':>7}{'夏普':>7}  {'结论':<12}说明")
        print("-" * 126)
        for r in rows:
            print(f"{(r.get('label') or r['key'])[:26]:<28}{(r.get('n') or 0):>5}"
                  f"{r.get('n_days', 0):>6}{_f(r.get('win_rate'), 1):>7}{_ci(r.get('win_ci95')):>13}"
                  f"{_f(r.get('avg_ret'), 2, True):>8}{_f(r.get('profit_factor'), 2):>7}"
                  f"{_f(r.get('max_drawdown'), 2):>7}{_f(r.get('total_return'), 2, True):>7}"
                  f"{_f(r.get('sharpe'), 2):>7}  {str(r.get('verdict')):<12}"
                  f"{str(r.get('verdict_reason'))[:42]}")
    wi = mp.get("war_intersection") or {}
    print(f"\n  项目战法 ∩ 映射股：同日 scan_date 命中 {wi.get('same_day', 0)} 条（{wi.get('same_day_stocks', 0)} 只）；"
          f"前一交易日命中 {wi.get('prev_day', 0)} 条（{wi.get('prev_day_stocks', 0)} 只）"
          " —— 样本不足以单独回测战法，故仅作覆盖度说明。")
    s = mp.get("summary") or {}
    print(f"  主口径结论：PASS={s.get('pass') or '无'} · NEAR={s.get('near') or '无'} · "
          f"KILL={s.get('kill') or '无'} · INSUFFICIENT={s.get('insufficient') or '无'}")
    print("  提示：映射历史仅 8 个交易日（T+3 完整 6 日 / T+5 完整 4 日），置信区间很宽；"
          "本结果是方向线索，不足以作为上线依据。")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-screen", action="store_true")
    ap.add_argument("--no-backtest", action="store_true")
    args = ap.parse_args()
    from app import jin10_map_lab as lab

    out = lab.run(with_screen=not args.no_screen, with_backtest=not args.no_backtest)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 0
    print(f"消息映射股 · 策略筛选与回测  生成于 {out.get('generated_at')}")
    print("范围定义：" + out["definitions"]["universe"])
    if "screen" in out:
        _print_screen(out["screen"])
    if "mapped" in out:
        _print_mapped(out["mapped"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
