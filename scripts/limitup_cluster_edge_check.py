# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】预登记检验 H1：板块内涨停扎堆 → 次日连板率 / 可执行超额是否更高
================================================================================
判据冻结于 `docs/plans/PLAN_LIMITUP_CLUSTER_EDGE.md` §2~§6（2026-12-13，跑之前写死）。
**本节以下只解释实现，不改判据；判据冲突时以 PLAN 为准。**

【数据】本地 `data/zzshare_daily.db`（4.15GiB，daily 16,804,480 行，2005-01-04~2026-10-23）
  · 涨停用 `high_limit`（交易所涨跌停价）精确判：`high_limit>0 ∧ close>=high_limit*0.999`
    —— 不用 `pct_chg>=9.8`，避免 20cm/30cm/ST 板误判
  · 行业用 `_code_industry`（49 类），code 去 `daily.code` 的 .SZ/.SH 后缀后匹配
  · 一键部署/线上都不跑本脚本（依赖本地大库）⇒ 注册进 edge_verify 时配 `_LOCAL_DB_REQUIRED`

【为什么要"相对口径"】实测（PLAN §1 修正一）：49 行业里最大的桶 电子信息 日均 914 只，
  绝对口径「同行业≥3 只涨停」覆盖 74.7% 的涨停 ⇒ 处理组≈全市场、基准组只剩 1/4，无区分度。
  故主口径 = 「≥3 只 且 行业涨停率≥2×市场涨停率 且 行业有效股票≥10」。
  ⚠️ 这是**冻结前的设计修正**（只看暴露度，未看任何结果变量），已在 PLAN §1 披露。

【现实性处理】次日开盘即涨停（一字板）⇒ 买不到 ⇒ 从**收益**样本剔除，但仍计入**连板率**分子。
  E 日停牌/与上一交易日不连续 ⇒ 收益与连板率**均剔除**（未知 ≠ 失败）。

用法：
  python scripts/limitup_cluster_edge_check.py               # 正式跑
  python scripts/limitup_cluster_edge_check.py --gate-only   # 只核样本闸（**只输出样本量**）
  python scripts/limitup_cluster_edge_check.py --json        # 末行追加结构化结论
================================================================================
"""
import argparse
import io
import json
import os
import random
import sqlite3
import sys
from array import array

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "data", "zzshare_daily.db")

WINDOW = 251          # 最近 251 个交易日
LIMIT_EPS = 0.999     # 涨停价容差
MIN_LU = 3            # 板块内涨停只数下限
REL_MULT = 2.0        # 行业涨停率 / 全市场涨停率 下限
MIN_IND_SIZE = 10     # 行业当日有效股票数下限（防极小行业噪声）
EXCL_IND = {"其它行业"}   # 语义垃圾桶（687 只，占涨停 11.1%）
EXCL_PREFIX = {"9"}       # B 股（实测 146 只涨停，流动性极差）
BOOT_B = 5000
SEED = 20261213


def _code6(c):
    return str(c).split(".")[0]


def load_industry(conn):
    out = {}
    for code, ind in conn.execute("SELECT code, ind FROM _code_industry"):
        out[str(code).strip()] = str(ind).strip()
    return out


def is_limit_up(close, high_limit):
    try:
        c = float(close)
        hl = float(high_limit)
    except (TypeError, ValueError):
        return False
    return hl > 0 and c >= hl * LIMIT_EPS


def build_panel(conn, ind_map, dates):
    """逐日扫描：市场涨停率、各行业涨停数/有效股票数、全市场等权基准。

    只产出**暴露与基准**，不产出任何结果变量（连板/收益在第二步才取）。
    """
    n = len(dates)
    bench_r1 = [None] * n
    bench_r3 = [None] * n
    day_codes = [None] * n
    day_opens = [None] * n
    day_closes = [None] * n
    mkt_lu = [0] * n            # 当日全市场涨停家数（剔除后口径，用于分层）
    lu_by_day = [None] * n      # [(code6, full_code, ind), ...]

    for i, d in enumerate(dates):
        rows = conn.execute(
            "SELECT code, open, close, high_limit, is_st, is_paused FROM daily WHERE date = ?",
            (d,),
        ).fetchall()

        live_by_ind = {}
        lu_by_ind = {}
        lu_list = []
        codes = []
        opens = array("d")
        closes = array("d")
        # 与涨停候选池**完全同口径**的分母：非停牌、非 ST、非 B 股、有行业、非垃圾桶行业
        n_pool = 0

        for code, o, c, hl, st, paused in rows:
            c6 = _code6(code)
            ind = ind_map.get(c6)
            if paused or st:
                continue
            try:
                of = float(o)
                cf = float(c)
            except (TypeError, ValueError):
                of = cf = 0.0
            if of > 0 and cf > 0:
                codes.append(c6)
                opens.append(of)
                closes.append(cf)

            if c6[:1] in EXCL_PREFIX:
                continue
            if not ind or ind in EXCL_IND:
                continue
            n_pool += 1
            live_by_ind[ind] = live_by_ind.get(ind, 0) + 1

            if not hl or float(hl) <= 0:
                continue
            if not is_limit_up(c, hl):
                continue
            lu_by_ind[ind] = lu_by_ind.get(ind, 0) + 1
            # 第 4 位 = **信号日**涨停价（B 打板对照用；不能用 E 日涨停价，那是另一个数）
            lu_list.append((c6, str(code), ind, float(hl)))

        mkt_rate = (len(lu_list) / float(n_pool)) if n_pool else 0.0
        mkt_lu[i] = len(lu_list)
        day_codes[i] = codes
        day_opens[i] = opens
        day_closes[i] = closes

        if len(codes) > 0:
            s = 0.0
            for k in range(len(codes)):
                s += closes[k] / opens[k] - 1.0
            bench_r1[i] = s / len(codes)

        # 供"板块效应"判定使用（不打印，避免暴露判定以外的信息）
        lu_by_day[i] = (lu_list, lu_by_ind, live_by_ind, mkt_rate)

    # 等权 T+3 基准（需跨日对齐，单独一趟，避免常驻大字典）
    for i in range(n - 2):
        codes_i = day_codes[i]
        if not codes_i:
            continue
        pos_j = {}
        for k, c6 in enumerate(day_codes[i + 2]):
            pos_j[c6] = k
        s = 0.0
        cnt = 0
        for k, c6 in enumerate(codes_i):
            j = pos_j.get(c6)
            if j is None:
                continue
            s += day_closes[i + 2][j] / day_opens[i][k] - 1.0
            cnt += 1
        if cnt > 0:
            bench_r3[i] = s / cnt

    return bench_r1, bench_r3, mkt_lu, lu_by_day


def assign_groups(lu_by_day):
    """返回 (treated set per day, control set per day) —— 处理组/对照组的 code 索引。"""
    out = []
    for item in lu_by_day:
        if item is None:
            out.append(([], []))
            continue
        lu_list, lu_by_ind, live_by_ind, mkt_rate = item
        treated_ind = set()
        for ind, cnt in lu_by_ind.items():
            if cnt < MIN_LU:
                continue
            size = live_by_ind.get(ind, 0)
            if size < MIN_IND_SIZE:
                continue
            if mkt_rate > 0 and (cnt / float(size)) < REL_MULT * mkt_rate:
                continue
            treated_ind.add(ind)
        treated = [x for x in lu_list if x[2] in treated_ind]
        control = [x for x in lu_list if x[2] not in treated_ind]
        out.append((treated, control))
    return out


def collect_events(conn, dates, groups, bench_r1, bench_r3):
    """逐事件取前向行情。返回 records: dict(list)"""
    n = len(dates)
    rec = {
        "tr_lb": [], "ct_lb": [],       # (day_idx, 连板 0/1)
        "tr_r1": [], "ct_r1": [],       # (day_idx, 超额 r1)
        "tr_r3": [], "ct_r3": [],
        "tr_b":  [],                    # B 打板对照（不参与判定）
        "unbuyable": 0, "no_forward": 0,
    }

    for i in range(n):
        treated, control = groups[i]
        if not treated and not control:
            continue
        if i + 1 >= n:
            rec["no_forward"] += len(treated) + len(control)
            continue
        e_date = dates[i + 1]
        need3 = dates[i + 3] if i + 3 < n else None

        for group, tag in ((treated, "tr"), (control, "ct")):
            if not group:
                continue
            for c6, full, _ind, sig_hl in group:
                fwd = conn.execute(
                    "SELECT date, open, close, high_limit, is_paused FROM daily "
                    "WHERE code = ? AND date > ? ORDER BY date LIMIT 4",
                    (full, dates[i]),
                ).fetchall()
                if not fwd or str(fwd[0][0]) != e_date:
                    rec["no_forward"] += 1
                    continue
                f_st = fwd[0]
                if f_st[4]:
                    rec["no_forward"] += 1
                    continue

                lb = 1 if is_limit_up(f_st[2], f_st[3]) else 0
                rec["%s_lb" % tag].append((i, lb))

                o = float(f_st[1] or 0)
                c = float(f_st[2] or 0)
                hl = float(f_st[3] or 0)

                # B 打板对照：以**信号日涨停价**成交 → E 日收盘。
                # ⚠️ 不套用 A 的"一字板剔除"：A 的不可买约束不适用于 B（B 在信号日买入），
                #    若在这里剔除 E 日一字板，等于把 B 的赢家剔掉 ⇒ 会系统性低估。
                if tag == "tr" and sig_hl > 0 and c > 0:
                    rec["tr_b"].append((i, c / sig_hl - 1.0))

                if o <= 0 or c <= 0:
                    continue
                one_word = hl > 0 and o >= hl * LIMIT_EPS
                if one_word:
                    rec["unbuyable"] += 1
                    continue
                r1 = c / o - 1.0
                base1 = bench_r1[i + 1]
                if base1 is not None:
                    rec["%s_r1" % tag].append((i, r1 - base1))

                if need3 and len(fwd) >= 3 and str(fwd[2][0]) == need3:
                    c3 = float(fwd[2][2] or 0)
                    base3 = bench_r3[i + 1]
                    if c3 > 0 and base3 is not None:
                        rec["%s_r3" % tag].append((i, c3 / o - 1.0 - base3))

    return rec


def _pool(pairs):
    if not pairs:
        return None, 0
    s = 0.0
    for _, v in pairs:
        s += v
    return s / len(pairs), len(pairs)


def _boot_diff(tr, ct, b=BOOT_B, seed=SEED):
    """按日整块重采样的组间差（处理组 − 对照组）。"""
    if not tr or not ct:
        return None
    by_day_tr = {}
    by_day_ct = {}
    for d, v in tr:
        a = by_day_tr.setdefault(d, [0.0, 0])
        a[0] += v
        a[1] += 1
    for d, v in ct:
        a = by_day_ct.setdefault(d, [0.0, 0])
        a[0] += v
        a[1] += 1

    obs_days = sorted(set(list(by_day_tr.keys()) + list(by_day_ct.keys())))
    if len(obs_days) < 5:
        return None

    def _calc(day_ids):
        st = [0.0, 0]
        sc = [0.0, 0]
        for d in day_ids:
            a = by_day_tr.get(d)
            if a:
                st[0] += a[0]
                st[1] += a[1]
            a = by_day_ct.get(d)
            if a:
                sc[0] += a[0]
                sc[1] += a[1]
        if st[1] == 0 or sc[1] == 0:
            return None
        return st[0] / st[1] - sc[0] / sc[1]

    point = _calc(obs_days)
    if point is None:
        return None

    rnd = random.Random(seed)
    diffs = []
    m = len(obs_days)
    for _ in range(b):
        sample = [obs_days[rnd.randrange(m)] for _ in range(m)]
        v = _calc(sample)
        if v is not None:
            diffs.append(v)
    if not diffs:
        return None
    diffs.sort()
    lo = diffs[int(0.025 * len(diffs))]
    hi = diffs[int(0.975 * len(diffs)) - 1]
    p_le0 = sum(1 for x in diffs if x <= 0) / float(len(diffs))
    return {"diff": point, "lo": lo, "hi": hi, "p": p_le0, "days": m}


def _fmt(v, unit="pp", scale=100.0):
    if v is None:
        return "—"
    return "%.3f%s" % (v * scale, unit)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate-only", action="store_true", help="只核样本闸，不输出任何结果变量")
    ap.add_argument("--json", action="store_true", help="末行输出结构化结论")
    ap.add_argument("--window", type=int, default=WINDOW)
    args = ap.parse_args()

    if not os.path.exists(DB_PATH):
        print("[ERROR] 本地库缺失：%s" % DB_PATH)
        if args.json:
            print(json.dumps({"script": "limitup_cluster_edge_check", "verdict": "SKIPPED",
                              "n": 0, "need": 300, "unit": "板块效应观测",
                              "detail": "本地 zzshare_daily.db 缺失"}, ensure_ascii=False))
        return 2

    conn = sqlite3.connect(DB_PATH)
    ind_map = load_industry(conn)
    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM daily ORDER BY date DESC LIMIT ?", (args.window,))]
    dates.sort()

    print("=" * 78)
    print("H1：板块内涨停扎堆 → 次日连板 / 可执行超额")
    print("判据：docs/plans/PLAN_LIMITUP_CLUSTER_EDGE.md §4（冻结）")
    print("窗口：%s ~ %s（%d 个交易日）｜ 行业 %d 类 / 映射 %d 只"
          % (dates[0], dates[-1], len(dates),
             len(set(ind_map.values())), len(ind_map)))
    print("=" * 78)

    bench_r1, bench_r3, mkt_lu, lu_by_day = build_panel(conn, ind_map, dates)
    groups = assign_groups(lu_by_day)

    n_tr = sum(len(t) for t, _ in groups)
    n_ct = sum(len(c) for _, c in groups)
    days_tr = sum(1 for t, _ in groups if t)
    tot_lu = sum(len(x[0]) if isinstance(x, tuple) else 0 for x in lu_by_day if x is not None)
    print("\n【样本结构】涨停(剔除后) %d 只 ｜ 处理组 %d ｜ 对照组 %d ｜ 处理组覆盖 %d 日"
          % (tot_lu, n_tr, n_ct, days_tr))

    gate_ok = (n_tr >= 300) and (days_tr >= 60)
    print("【样本闸】处理组观测 %d/300 %s ｜ 交易日 %d/60 %s"
          % (n_tr, "OK" if n_tr >= 300 else "FAIL",
             days_tr, "OK" if days_tr >= 60 else "FAIL"))

    if args.gate_only:
        print("\n（--gate-only：按纪律只输出样本量，不计算任何结果变量）")
        if args.json:
            print(json.dumps({"script": "limitup_cluster_edge_check",
                              "verdict": "GATE_ONLY", "n": n_tr, "need": 300,
                              "unit": "板块效应观测",
                              "detail": "处理组 %d / 覆盖 %d 日；闸门%s" % (n_tr, days_tr, "通过" if gate_ok else "未过")},
                             ensure_ascii=False))
        return 0 if gate_ok else 1

    if not gate_ok:
        print("\n【判定】INSUFFICIENT —— 按 §4 不打任何收益/连板率数字。")
        if args.json:
            print(json.dumps({"script": "limitup_cluster_edge_check", "verdict": "INSUFFICIENT",
                              "n": n_tr, "need": 300, "unit": "板块效应观测",
                              "detail": "处理组 %d / 覆盖 %d 日" % (n_tr, days_tr)},
                             ensure_ascii=False))
        return 1

    rec = collect_events(conn, dates, groups, bench_r1, bench_r3)

    lb_tr, n_lb_tr = _pool(rec["tr_lb"])
    lb_ct, n_lb_ct = _pool(rec["ct_lb"])
    r1_tr, n_r1_tr = _pool(rec["tr_r1"])
    r1_ct, n_r1_ct = _pool(rec["ct_r1"])
    r3_tr, n_r3_tr = _pool(rec["tr_r3"])
    r3_ct, n_r3_ct = _pool(rec["ct_r3"])
    b_tr, n_b_tr = _pool(rec["tr_b"])

    boot_lb = _boot_diff(rec["tr_lb"], rec["ct_lb"])
    boot_r1 = _boot_diff(rec["tr_r1"], rec["ct_r1"])
    boot_r3 = _boot_diff(rec["tr_r3"], rec["ct_r3"])

    print("\n【一字板 / 前向缺失】买不到(一字板) %d ｜ 次日停牌/无前向 %d"
          % (rec["unbuyable"], rec["no_forward"]))

    print("\n【结果变量】")
    print("  连板率      处理 %s (n=%d)   对照 %s (n=%d)   差 %s"
          % (_fmt(lb_tr, "%", 100.0), n_lb_tr, _fmt(lb_ct, "%", 100.0), n_lb_ct,
             _fmt((lb_tr - lb_ct) if (lb_tr is not None and lb_ct is not None) else None, "pct", 100.0)))
    print("  r1 超额     处理 %s (n=%d)   对照 %s (n=%d)   差 %s"
          % (_fmt(r1_tr), n_r1_tr, _fmt(r1_ct), n_r1_ct,
             _fmt((r1_tr - r1_ct) if (r1_tr is not None and r1_ct is not None) else None)))
    print("  r3 超额     处理 %s (n=%d)   对照 %s (n=%d)   差 %s  [披露，不判定]"
          % (_fmt(r3_tr), n_r3_tr, _fmt(r3_ct), n_r3_ct,
             _fmt((r3_tr - r3_ct) if (r3_tr is not None and r3_ct is not None) else None)))
    print("  B 打板参考  处理组 %s (n=%d)  [假设涨停价成交，系统性高估，不判定]"
          % (_fmt(b_tr), n_b_tr))

    print("\n【按日聚类 bootstrap（B=%d）】" % BOOT_B)
    for name, bt in (("连板率差", boot_lb), ("r1 超额差", boot_r1), ("r3 超额差", boot_r3)):
        if bt is None:
            print("  %-10s 样本不足，跳过" % name)
            continue
        print("  %-10s 差 %s  95%%CI [%s, %s]  P(差≤0)=%.4f  日数=%d"
              % (name, _fmt(bt["diff"], "pct", 100.0), _fmt(bt["lo"], "pct", 100.0),
                 _fmt(bt["hi"], "pct", 100.0), bt["p"], bt["days"]))

    # 分层：按当日全市场涨停家数三分位
    layers = []
    vals = sorted(mkt_lu)
    if len(vals) >= 9:
        q1 = vals[len(vals) // 3]
        q2 = vals[2 * len(vals) // 3]
        buckets = {"低": [], "中": [], "高": []}
        for i, v in enumerate(mkt_lu):
            buckets["低" if v <= q1 else ("中" if v <= q2 else "高")].append(i)
        print("\n【分层：当日全市场涨停家数】低≤%d ｜ 中≤%d ｜ 高>%d" % (q1, q2, q2))
        for name in ("低", "中", "高"):
            idx = set(buckets[name])
            tr = [x for x in rec["tr_r1"] if x[0] in idx]
            ct = [x for x in rec["ct_r1"] if x[0] in idx]
            bt = _boot_diff(tr, ct, b=2000)
            if bt is None:
                print("  %s热度: 样本不足" % name)
                layers.append(None)
                continue
            print("  %s热度: r1 超额差 %s  95%%CI [%s, %s]  P=%.4f  (处理 %d/对照 %d, %d 日)"
                  % (name, _fmt(bt["diff"]), _fmt(bt["lo"]), _fmt(bt["hi"]),
                     bt["p"], len(tr), len(ct), bt["days"]))
            layers.append(bt["diff"])

    pos_layers = sum(1 for x in layers if x is not None and x > 0)
    valid_layers = sum(1 for x in layers if x is not None)
    layer_ok = valid_layers > 0 and pos_layers * 3 >= valid_layers * 2

    # ---- 判定（严格按 §4）----
    verdict = "PARTIAL"
    reason = []
    d_lb = (lb_tr - lb_ct) if (lb_tr is not None and lb_ct is not None) else None
    d_r1 = (r1_tr - r1_ct) if (r1_tr is not None and r1_ct is not None) else None

    go_lb = d_lb is not None and d_lb >= 0.05
    go_r1 = d_r1 is not None and d_r1 >= 0.010
    go_p = boot_r1 is not None and boot_r1["p"] <= 0.05
    if go_lb and go_r1 and go_p and layer_ok:
        verdict = "GO"
        reason.append("四项 GO 条件全部满足")
    else:
        if not go_lb:
            reason.append("连板率差 %s < +5pct" % _fmt(d_lb, "pct", 100.0))
        if not go_r1:
            reason.append("r1 超额差 %s < +1.0pp" % _fmt(d_r1))
        if not go_p:
            reason.append("P=%s > 0.05" % ("—" if boot_r1 is None else "%.4f" % boot_r1["p"]))
        if not layer_ok:
            reason.append("分层同向 %d/%d < 2/3" % (pos_layers, valid_layers))

        kill_r1 = boot_r1 is not None and boot_r1["hi"] <= 0.003
        kill_lb = boot_lb is not None and boot_lb["hi"] <= 0.05
        if kill_r1 and kill_lb:
            verdict = "KILL"
            reason.append("r1 上界 %s ≤ +0.3pp 且 连板率上界 %s ≤ +5pct"
                          % (_fmt(boot_r1["hi"]), _fmt(boot_lb["hi"], "pct", 100.0)))

    print("\n【判定】%s" % verdict)
    for r in reason:
        print("  · %s" % r)

    if verdict == "KILL":
        print("\n按 §6：SIGNAL_STATUS 写「板块效应→连板 无增量，不得据此做多」；"
              "PLAN_NEXT 标收工；不得再以「打板/连板/板块效应」名义立规则。")
    elif verdict == "GO":
        print("\n按 §6：仍**不得**直接写买入规则；先做前瞻影子跟踪，"
              "攒 ≥20 独立信号日 ∧ ≥120 观测后复检，用户拍板才改 SIGNAL_STATUS。")
    else:
        print("\n按 §6：PARTIAL —— 如实报边界 + 定性，**不得调门槛重跑**；"
              "唯一允许的重开条件 = 换独立数据源（题材层另立项）。")

    if args.json:
        print(json.dumps({
            "script": "limitup_cluster_edge_check",
            "verdict": verdict,
            "n": n_tr,
            "need": 300,
            "unit": "板块效应观测",
            "detail": "; ".join(reason)[:400],
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
