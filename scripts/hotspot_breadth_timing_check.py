# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】预登记检验：「热点结构（扩散 vs 抱团）」的**择时**价值
================================================================================
判据冻结于 `docs/plans/PLAN_HOTSPOT_BREADTH_TIMING.md` §2~§6（2026-12-13，跑之前写死）。
**本节只解释实现；判据冲突时以 PLAN 为准。**

【与前面四项的区别】前面测的都是**横截面选股**（买哪只/哪个板块），全部收敛到零。
本项测**时间序列择时**：今天涨停的行业分布形状，对**整个市场**未来 20 日有没有信息。
标的必须是等权/指数 —— 个股层那层"次日开盘溢价"在指数层不存在（E2 已证明这条路走得通）。

【为什么主标的是自建等权】`backtest_prices` 的指数只有 617 行（2024-05-30 起）
  ⇒ 20 日非重叠事件两组各 ~15 个，样本根本不够。本地日线有 5,294 天 ⇒ 自建等权。
  ⚠️ `000852` 裸码是**个股**不是中证1000（同码陷阱），只认 `sh000852`。

【关键设计：必须控制热度】E2 用的是"涨停多不多"。本项问"同样多涨停，散着还是挤着"。
  所以 GO 的④条要求在 `lu_ratio` 三分位分层内 ≥2/3 同向 —— 否则本项只是 E2 换件衣服。

用法：
  python scripts/hotspot_breadth_timing_check.py               # 正式跑
  python scripts/hotspot_breadth_timing_check.py --gate-only   # 只核样本闸（**只输出样本量**）
  python scripts/hotspot_breadth_timing_check.py --json        # 末行结构化结论
================================================================================
"""
import argparse
import io
import json
import math
import os
import random
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "data", "zzshare_daily.db")

LIMIT_EPS = 0.999
EXCL_IND = {"其它行业"}
EXCL_PREFIX = {"9", "2"}      # 9=沪B，2=深B（深市 A 股没有 2 开头）
MIN_LIMIT = 20               # 候选日要求
MIN_LU_RATIO = 0.010         # 候选日要求：涨停占比 ≥1.0%
P_LO, P_HI = 0.20, 0.80
COOLDOWN = 20                # 冷却 = 持有期，保证非重叠
HOLD = 20                    # T+1 开盘 → T+20 收盘
BOOT_B = 5000
SEED = 20261213
PERIODS = ((2005, 2014), (2015, 2021), (2022, 2026))


def _code6(c):
    return str(c).split(".")[0]


def load_industry(conn):
    out = {}
    for code, ind in conn.execute("SELECT code, ind FROM _code_industry"):
        out[str(code).strip()] = str(ind).strip()
    return out


def _num(v):
    """宽松数值转换：非法/缺失一律返回 None（**不填 0**）。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build_daily(conn, ind_map):
    """单趟流式扫描 → 每日 (date, n_live, n_limit, hhi, lu_ratio, g, r)。"""
    days = []
    cur_date = None
    n_live = 0
    n_limit = 0
    ind_cnt = {}
    sum_g = 0.0
    n_g = 0
    sum_r = 0.0
    n_r = 0
    scanned = 0

    cur = conn.execute(
        "SELECT date, code, open, close, pct_chg, high_limit, is_st, is_paused "
        "FROM daily ORDER BY date")
    for d, code, o, c, pct, hl, st, paused in cur:
        if d != cur_date:
            if cur_date is not None:
                days.append(_finish(cur_date, n_live, n_limit, ind_cnt, sum_g, n_g, sum_r, n_r))
                scanned += 1
                if scanned % 1000 == 0:
                    print("  ...已扫描 %d 个交易日（%s）" % (scanned, cur_date))
            cur_date = d
            n_live = n_limit = 0
            ind_cnt = {}
            sum_g = n_g = 0
            sum_r = n_r = 0

        c6 = _code6(code)
        if paused or st:
            continue
        ind = ind_map.get(c6)
        if c6[:1] in EXCL_PREFIX or not ind or ind in EXCL_IND:
            continue
        n_live += 1
        of = _num(o) or 0.0
        cf = _num(c) or 0.0
        if of > 0 and cf > 0:
            sum_g += cf / of - 1.0
            n_g += 1
        pv = _num(pct)
        if pv is not None:
            sum_r += pv / 100.0
            n_r += 1
        hlf = _num(hl) or 0.0
        if hlf > 0 and cf >= hlf * LIMIT_EPS:
            n_limit += 1
            ind_cnt[ind] = ind_cnt.get(ind, 0) + 1

    if cur_date is not None:
        days.append(_finish(cur_date, n_live, n_limit, ind_cnt, sum_g, n_g, sum_r, n_r))
    return days


def _finish(d, n_live, n_limit, ind_cnt, sum_g, n_g, sum_r, n_r):
    hhi = None
    if n_limit > 0:
        hhi = sum((v / float(n_limit)) ** 2 for v in ind_cnt.values())
    return {
        "date": d,
        "n_live": n_live,
        "n_limit": n_limit,
        "hhi": hhi,
        "lu_ratio": (n_limit / float(n_live)) if n_live else 0.0,
        "g": (sum_g / n_g) if n_g else 0.0,
        "r": (sum_r / n_r) if n_r else 0.0,
    }


def add_ret20(days):
    """T+1 开盘 → T+20 收盘（等权）：(1+g[t+1]) * Π_{t+2..t+20}(1+r) − 1"""
    n = len(days)
    # 后缀对数累加，避免每次连乘
    log1r = [math.log(max(1e-6, 1.0 + d["r"])) for d in days]
    suf = [0.0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suf[i] = suf[i + 1] + log1r[i]
    for i, d in enumerate(days):
        if i + HOLD >= n:
            d["ret20"] = None
            continue
        # 累乘 r[i+2 .. i+HOLD]
        s = suf[i + 2] - suf[i + HOLD + 1]
        d["ret20"] = (1.0 + days[i + 1]["g"]) * math.exp(s) - 1.0
    return days


def _pct(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    k = int(q * (len(s) - 1))
    return s[k]


def pick_events(days):
    cand = [i for i, d in enumerate(days)
            if d["hhi"] is not None and d["n_limit"] >= MIN_LIMIT
            and d["lu_ratio"] >= MIN_LU_RATIO and d["ret20"] is not None]
    if not cand:
        return [], [], cand, None, None
    hhis = [days[i]["hhi"] for i in cand]
    lo = _pct(hhis, P_LO)
    hi = _pct(hhis, P_HI)

    def _pick(side):
        out = []
        last = -10 ** 9
        for i in cand:
            h = days[i]["hhi"]
            hit = (h <= lo) if side == "A" else (h >= hi)
            if not hit:
                continue
            if i - last < COOLDOWN:
                continue
            out.append(i)
            last = i
        return out

    return _pick("A"), _pick("B"), cand, lo, hi


def _mean(vals):
    return (sum(vals) / float(len(vals))) if vals else None


def _boot(a, b, seed=SEED, bnum=BOOT_B):
    if len(a) < 3 or len(b) < 3:
        return None
    rnd = random.Random(seed)
    diffs = []
    for _ in range(bnum):
        sa = [a[rnd.randrange(len(a))] for _ in range(len(a))]
        sb = [b[rnd.randrange(len(b))] for _ in range(len(b))]
        diffs.append(sum(sa) / len(sa) - sum(sb) / len(sb))
    diffs.sort()
    return {
        "diff": _mean(a) - _mean(b),
        "lo": diffs[int(0.025 * len(diffs))],
        "hi": diffs[int(0.975 * len(diffs)) - 1],
        "p": sum(1 for x in diffs if x <= 0) / float(len(diffs)),
    }


def _pp(v):
    return "—" if v is None else "%+.3fpp" % (v * 100.0)


def _pctf(v):
    return "—" if v is None else "%.2f%%" % (v * 100.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate-only", action="store_true", help="只核样本闸，不输出任何收益")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(DB_PATH):
        print("[ERROR] 本地库缺失：%s" % DB_PATH)
        if args.json:
            print(json.dumps({"script": "hotspot_breadth_timing_check", "verdict": "SKIPPED",
                              "n": 0, "need": 30, "unit": "事件簇",
                              "detail": "本地 zzshare_daily.db 缺失"}, ensure_ascii=False))
        return 2

    conn = sqlite3.connect(DB_PATH)
    ind_map = load_industry(conn)
    print("=" * 78)
    print("热点结构（扩散 vs 抱团）的择时价值")
    print("判据：docs/plans/PLAN_HOTSPOT_BREADTH_TIMING.md §4（冻结）")
    print("行业 %d 类（剔 其它行业）｜ 冷却 %d 日 ｜ 持有 %d 日" % (len(set(ind_map.values())), COOLDOWN, HOLD))
    print("=" * 78)
    print("\n[扫描] 单趟流式读本地日线（约 1,680 万行）…")
    days = build_daily(conn, ind_map)
    days = add_ret20(days)
    print("[扫描] 完成：%d 个交易日（%s ~ %s）" % (len(days), days[0]["date"], days[-1]["date"]))

    A, B, cand, lo, hi = pick_events(days)
    yA = sorted({days[i]["date"][:4] for i in A})
    yB = sorted({days[i]["date"][:4] for i in B})

    print("\n【样本结构】候选日 %d 个（n_limit≥%d ∧ lu_ratio≥%.1f%%）"
          % (len(cand), MIN_LIMIT, MIN_LU_RATIO * 100))
    if lo is not None:
        print("  HHI 分位（候选日总体）：P20=%.4f  P80=%.4f" % (lo, hi))
    print("  事件 A（扩散）%d 簇 ｜ 覆盖 %d 个年份" % (len(A), len(yA)))
    print("  事件 B（抱团）%d 簇 ｜ 覆盖 %d 个年份" % (len(B), len(yB)))

    years_all = set(yA) | set(yB)
    gate_ok = (len(A) >= 30) and (len(B) >= 30) and (len(years_all) >= 10)
    print("【样本闸】A %d/30 %s ｜ B %d/30 %s ｜ 年份 %d/10 %s"
          % (len(A), "OK" if len(A) >= 30 else "FAIL",
             len(B), "OK" if len(B) >= 30 else "FAIL",
             len(years_all), "OK" if len(years_all) >= 10 else "FAIL"))

    if args.gate_only:
        print("\n（--gate-only：按纪律只输出样本量，不计算任何收益）")
        if args.json:
            print(json.dumps({"script": "hotspot_breadth_timing_check", "verdict": "GATE_ONLY",
                              "n": len(A), "need": 30, "unit": "事件簇",
                              "detail": "A=%d/B=%d/年份=%d；闸门%s"
                                        % (len(A), len(B), len(years_all), "通过" if gate_ok else "未过")},
                             ensure_ascii=False))
        return 0 if gate_ok else 1

    if not gate_ok:
        print("\n【判定】INSUFFICIENT —— 按 §4 不打任何收益数字。")
        if args.json:
            print(json.dumps({"script": "hotspot_breadth_timing_check", "verdict": "INSUFFICIENT",
                              "n": len(A), "need": 30, "unit": "事件簇",
                              "detail": "A=%d/B=%d/年份=%d" % (len(A), len(B), len(years_all))},
                             ensure_ascii=False))
        return 1

    ra = [days[i]["ret20"] for i in A]
    rb = [days[i]["ret20"] for i in B]
    base = _mean([d["ret20"] for d in days if d["ret20"] is not None])
    bt = _boot(ra, rb)

    print("\n【结果】ret20 = T+1 开盘买 → T+20 收盘（全市场等权自建）")
    print("  全样本无条件基准 ret20 = %s" % _pctf(base))
    print("  事件 A（扩散） ret20 %s  超额 %s  (n=%d)"
          % (_pctf(_mean(ra)), _pp(_mean(ra) - base), len(ra)))
    print("  事件 B（抱团） ret20 %s  超额 %s  (n=%d)"
          % (_pctf(_mean(rb)), _pp(_mean(rb) - base), len(rb)))
    print("  A − B = %s   95%%CI [%s, %s]   P(差≤0)=%.4f"
          % (_pp(bt["diff"]), _pp(bt["lo"]), _pp(bt["hi"]), bt["p"]))

    # ── ③ 三分期 ──
    print("\n【稳健性③：三分期】")
    signs = []
    for y0, y1 in PERIODS:
        sa = [days[i]["ret20"] for i in A if y0 <= int(days[i]["date"][:4]) <= y1]
        sb = [days[i]["ret20"] for i in B if y0 <= int(days[i]["date"][:4]) <= y1]
        if len(sa) < 3 or len(sb) < 3:
            print("  %d-%d: 样本不足（A=%d/B=%d）" % (y0, y1, len(sa), len(sb)))
            signs.append(None)
            continue
        dif = _mean(sa) - _mean(sb)
        print("  %d-%d: A−B %s  (A=%d/B=%d)" % (y0, y1, _pp(dif), len(sa), len(sb)))
        signs.append(dif)
    valid = [s for s in signs if s is not None]
    pos = sum(1 for s in valid if s > 0)
    period_ok = bool(valid) and pos * 3 >= len(valid) * 2

    # ── ④ 控制热度 ──
    print("\n【稳健性④：控制热度（lu_ratio 三分位分层）】")
    lus = [days[i]["lu_ratio"] for i in cand]
    q1, q2 = _pct(lus, 1 / 3.0), _pct(lus, 2 / 3.0)
    if q2 <= q1:                      # 离散取值可能导致两个边界相等 ⇒ 分层退化
        q2 = q1 + 1e-9
    print("  分层边界: 低≤%.3f%% ｜ 中≤%.3f%%" % (q1 * 100, q2 * 100))

    def _layer(i):
        v = days[i]["lu_ratio"]
        return 0 if v <= q1 else (1 if v <= q2 else 2)

    lsigns = []
    for name, lv in (("低", 0), ("中", 1), ("高", 2)):
        sa = [days[i]["ret20"] for i in A if _layer(i) == lv]
        sb = [days[i]["ret20"] for i in B if _layer(i) == lv]
        if len(sa) < 3 or len(sb) < 3:
            print("  %s热度: 样本不足（A=%d/B=%d）" % (name, len(sa), len(sb)))
            lsigns.append(None)
            continue
        dif = _mean(sa) - _mean(sb)
        print("  %s热度: A−B %s  (A=%d/B=%d)" % (name, _pp(dif), len(sa), len(sb)))
        lsigns.append(dif)
    lvalid = [s for s in lsigns if s is not None]
    lpos = sum(1 for s in lvalid if s > 0)
    layer_ok = bool(lvalid) and lpos * 3 >= len(lvalid) * 2

    # ── 判定 ──
    verdict = "PARTIAL"
    reason = []
    go1 = bt["diff"] >= 0.020
    go2 = bt["p"] <= 0.05
    if go1 and go2 and period_ok and layer_ok:
        verdict = "GO"
        reason.append("四项 GO 条件全部满足")
    else:
        if not go1:
            reason.append("A−B %s < +2.0pp" % _pp(bt["diff"]))
        if not go2:
            reason.append("P=%.4f > 0.05" % bt["p"])
        if not period_ok:
            reason.append("三分期同向 %d/%d < 2/3" % (pos, len(valid)))
        if not layer_ok:
            reason.append("控热度分层同向 %d/%d < 2/3" % (lpos, len(lvalid)))
        if bt["hi"] <= 0.005:
            verdict = "KILL"
            reason.append("95%CI 上界 %s ≤ +0.5pp" % _pp(bt["hi"]))

    print("\n【判定】%s" % verdict)
    for r in reason:
        print("  · %s" % r)

    if verdict == "GO":
        print("\n按 §6：仍**不得**直接写生产规则 ⇒ 必须先补做「滚动 250 日分位」可执行性检验"
              "（§3.3 硬要求）+ 指数口径复核，再谈进决策链。")
    elif verdict == "KILL":
        print("\n按 §6：SIGNAL_STATUS 写「热点结构（扩散/抱团）无择时增量」；"
              "PLAN_NEXT 标收工 —— 热点方向的个股层/板块层/结构层到此全部测完。")
    else:
        print("\n按 §6：PARTIAL —— 如实报边界，不得调门槛重跑。")

    if args.json:
        print(json.dumps({
            "script": "hotspot_breadth_timing_check",
            "verdict": verdict,
            "n": len(A) + len(B),
            "need": 60,
            "unit": "事件簇",
            "detail": "; ".join(reason)[:400],
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
