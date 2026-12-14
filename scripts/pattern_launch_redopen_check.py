# -*- coding: utf-8 -*-
"""
================================================================================
「缩量调整 → 放量启动」形态 · **「次日红开」条件分解**（描述性，非判据）
================================================================================
判据冻结于 `PLAN_PATTERN_LAUNCH_EDGE.md` §8 v1.1（2026-12-14）。
★ 本脚本**只做描述性分解，不出 GO/KILL，不进决策链**；不得据此改 `SIGNAL_STATUS`。

【边界】
  · 只用 C5 已冻结的**前瞻样本**（`pattern_scan_daily.date >= 2026-10-15`）；
    §0 已说明历史段看过三次、无检验力 ⇒ **绝不碰 in-sample**。
  · 形态参数、入场/出场、成本、一字板剔除**全部沿用 C5**，本节不加新参数。
  · 唯一新增的是分组变量：gap = open(T+1)/close(T) − 1，红开 = gap > 0。

【★★ 可执行性警告（见 PLAN §8.3）】
  红开是用**开盘价**判定的，而收益也是从**同一个开盘价**起算 ⇒ 同一时点信息，
  严格不可执行（无法保证以开盘价成交）。本脚本只回答"红开与后续收益是否相关"，
  不能当成可上线规则。要可执行需开盘后确认价（如 09:35），项目无分钟级落库 ⇒ 无法验证。

【结构化契约】`--json` ⇒ 末尾追加一行 JSON（只供人工记录，**不注册 edge_verify 月检**）。
用法：python scripts/pattern_launch_redopen_check.py [--json]
================================================================================
"""
import argparse
import json
import os
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
for _line in open(BACKEND / ".env", encoding="utf-8"):
    _line = _line.strip()
    if _line and not _line.startswith("#") and "=" in _line:
        _k, _v = _line.split("=", 1)
        os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from app.database import db                                   # noqa: E402
from pattern_launch_edge_check import (                       # noqa: E402
    pl, FORWARD_START, COST, FWD_MAIN, FWD_ALT,
)

SEED, B_BOOT = 20261214, 4000
GATE_DAYS, GATE_OBS = 20, 120
LIMIT_GAP = 0.098          # 与 C5 同口径（T+1 开盘即涨停 ⇒ 买不进）


def _samples_with_gap(bars_map, fwd):
    """前瞻信号 → (信号日, code, gap, 净收益) + 剔除记账。"""
    rows = db.fetch("SELECT date, code FROM pattern_scan_daily WHERE date >= %s "
                    "ORDER BY date", (FORWARD_START,)) or []
    out, rej = [], {"no_bars": 0, "not_matured": 0, "limit_open": 0}
    for r in rows:
        day, code = str(r["date"])[:10], str(r["code"])
        bars = bars_map.get(code)
        if not bars:
            rej["no_bars"] += 1
            continue
        idx = next((i for i, b in enumerate(bars) if b["date"] == day), None)
        if idx is None or idx + 1 >= len(bars):
            rej["no_bars"] += 1
            continue
        entry_bar = bars[idx + 1]
        prev_close = bars[idx]["close"]
        if prev_close <= 0:
            rej["no_bars"] += 1
            continue
        gap = entry_bar["open"] / prev_close - 1.0
        if gap >= LIMIT_GAP:          # C5 同口径：一字板买不进
            rej["limit_open"] += 1
            continue
        j = idx + 1 + fwd
        if j >= len(bars):
            rej["not_matured"] += 1
            continue
        entry = entry_bar["open"]
        if entry <= 0:
            rej["no_bars"] += 1
            continue
        out.append((day, code, gap, bars[j]["close"] / entry - 1.0 - COST))
    return out, rej, len(rows)


def _boot_diff(red, non, b=B_BOOT, seed=SEED):
    """红开组 − 非红开组的均值差；按**信号日**整块重采样（只作描述）。"""
    cr, cn = defaultdict(list), defaultdict(list)
    for d, _, _, r in red:
        cr[d].append(r)
    for d, _, _, r in non:
        cn[d].append(r)
    kr, kn = list(cr), list(cn)
    if not kr or not kn:
        return None
    nr, nn = sum(len(v) for v in cr.values()), sum(len(v) for v in cn.values())
    rng = random.Random(seed)
    diffs = []
    for _ in range(b):
        sr = sum(sum(cr[rng.choice(kr)]) for _ in range(len(kr))) / nr
        sn = sum(sum(cn[rng.choice(kn)]) for _ in range(len(kn))) / nn
        diffs.append(sr - sn)
    diffs.sort()
    return {"p_le0": sum(1 for x in diffs if x <= 0) / float(b),
            "lo": diffs[int(0.025 * (b - 1))],
            "hi": diffs[int(0.975 * (b - 1))]}


def _describe(tag, rows):
    rets = [r[3] for r in rows]
    days = {r[0] for r in rows}
    if not rets:
        return {"tag": tag, "n": 0, "days": 0}
    return {
        "tag": tag, "n": len(rets), "days": len(days),
        "win": sum(1 for x in rets if x > 0) / float(len(rets)),
        "mean": statistics.mean(rets),
        "median": statistics.median(rets),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="缩量启动 · 次日红开条件分解（描述性）")
    ap.add_argument("--json", action="store_true", help="末尾追加一行 JSON")
    args = ap.parse_args(argv)

    # 只载入前瞻信号涉及的标的（全池 995 只需几十秒，且会让 CLI 长时间无输出被判超时）
    codes = [str(r["code"]) for r in (db.fetch(
        "SELECT DISTINCT code FROM pattern_scan_daily WHERE date >= %s",
        (FORWARD_START,)) or [])]
    print("载入 %d 只前瞻信号标的 bars ..." % len(codes), flush=True)
    bars_map = {c: b for c in codes if (b := pl.load_bars(c))}
    print("# 「缩量调整→放量启动」· 「次日红开」条件分解\n")
    print("> **描述性，不是判据**：判据冻结于 `PLAN_PATTERN_LAUNCH_EDGE.md` §8 v1.1。")
    print("> 前瞻起算 %s ｜ 红开 = open(T+1)/close(T) − 1 > 0 ｜ 成本 %.2f%%\n"
          % (FORWARD_START, COST * 100))
    print("> ⚠️ 红开与成交同用开盘价 ⇒ 同一时点信息，**不可直接当规则**；详见 PLAN §8.3。\n")

    summary = {}
    for fwd in (FWD_MAIN, FWD_ALT):
        obs, rej, n_sig = _samples_with_gap(bars_map, fwd)
        red = [o for o in obs if o[2] > 0]
        non = [o for o in obs if o[2] <= 0]
        d_red, d_non, d_all = _describe("red_open", red), _describe("non_red", non), _describe("all", obs)
        gap_red = statistics.mean([o[2] for o in red]) if red else None
        gap_non = statistics.mean([o[2] for o in non]) if non else None
        diff = _boot_diff(red, non)
        gated = d_all["days"] >= GATE_DAYS and d_all["n"] >= GATE_OBS
        verdict = "DESCRIPTIVE" if gated else "INSUFFICIENT"

        print("## T+%d" % fwd)
        print("- 前瞻信号 %d 条 → 到期观测 **%d**（独立信号日 %d）｜剔除：未到期 %d / 一字板 %d / 无行情 %d"
              % (n_sig, d_all["n"], d_all["days"], rej["not_matured"],
                 rej["limit_open"], rej["no_bars"]))
        for d in (d_all, d_red, d_non):
            if d["n"]:
                print("- %-10s n=%3d / 信号日 %2d ｜ 胜率 **%5.1f%%** ｜ 净均 %+.2f%% ｜ 中位 %+.2f%%"
                      % (d["tag"], d["n"], d["days"], d["win"] * 100,
                         d["mean"] * 100, d["median"] * 100))
            else:
                print("- %-10s n=0（无样本）" % d["tag"])
        print("- 平均 gap：红开 %s ｜ 非红开 %s"
              % (("%+.2f%%" % (gap_red * 100)) if gap_red is not None else "—",
                 ("%+.2f%%" % (gap_non * 100)) if gap_non is not None else "—"))
        if diff:
            print("- 组间差（红开−非红开，按信号日聚类 bootstrap）%+.2fpp ｜ 95%%CI [%+.2f,%+.2f] ｜ P(≤0)=%.3f"
                  % ((d_red["mean"] - d_non["mean"]) * 100,
                     diff["lo"] * 100, diff["hi"] * 100, diff["p_le0"]))
        else:
            print("- 组间差：某组无样本，不可比")
        print("- 样本闸 ≥%d 信号日 ∧ ≥%d 观测 ⇒ **%s**（本项不出 GO/KILL）\n"
              % (GATE_DAYS, GATE_OBS, verdict))
        summary[fwd] = {"verdict": verdict, "all": d_all, "red": d_red,
                        "non": d_non, "diff": diff, "rej": rej, "n_sig": n_sig}

    if args.json:
        print("JSON " + json.dumps({"script": "pattern_launch_redopen_check",
                                    "verdict": summary[FWD_MAIN]["verdict"],
                                    "detail": summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
