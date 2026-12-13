# -*- coding: utf-8 -*-
"""
================================================================================
「行业净流入强度」预测力检验（判据冻结于 `PLAN_PLATE_FLOW_EDGE.md` v1.0）
================================================================================
【假设】行业当日净流入强度（net_inflow/trade_money）越高，T+5 行业层超额越高，
        且**控制当日涨幅后仍成立**。

【为什么必须控制涨幅】实测 corr(净流入强度, 当日涨幅) = 0.595。
  不控制的话，测出来的"资金流有效"很可能只是"动量有效"。

【判据（冻结）】
  GO   ：Q5−Q1 的 T+5 超额差 ≥ +1.0pp ∧ 按日聚类 P≤0.05 ∧ 3 个涨幅层里 ≥2/3 同向为正
  KILL ：Q5−Q1 ≤ 0 且 95% 上界 ≤ +0.3pp
  PARTIAL：其余（含"原始有效但控制涨幅后消失" ⇒ 是动量不是资金流）
  INSUFFICIENT：有效观测 < 500 或 有效交易日 < 20

【跑法】
  python scripts/plate_flow_edge_check.py [--json] [--gate-only]
================================================================================
"""
import argparse
import json
import os
import random
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(HERE, "..", "backend")
ENV_PATH = os.path.join(BACKEND_DIR, ".env")

# ── 预登记常量（冻结）──────────────────────────────────────────────
HOLD = 5
Q = 5                 # 资金流分 5 档
CHG_G = 3             # 涨幅分 3 层
BOOT_N = 10000
BOOT_SEED = 20261213
GO_DIFF = 1.0
GO_P = 0.05
KILL_UPPER = 0.3
MIN_OBS = 500
MIN_DAYS = 20


def load_env():
    if not os.path.exists(ENV_PATH):
        return
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
sys.path.insert(0, BACKEND_DIR)


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else 0.0


def _pct(xs, p):
    if not xs:
        return 0.0
    ys = sorted(xs)
    k = int(round(p * (len(ys) - 1)))
    return ys[max(0, min(len(ys) - 1, k))]


def _rank_quintile(vals):
    """横截面排名 → 0..Q-1（0=最低资金流）。返回 {name: q}。"""
    items = sorted(vals.items(), key=lambda kv: kv[1])
    n = len(items)
    if n == 0:
        return {}
    out = {}
    for i, (k, _) in enumerate(items):
        out[k] = min(Q - 1, int(i * Q / n))
    return out


def _rank_tercile(vals):
    items = sorted(vals.items(), key=lambda kv: kv[1])
    n = len(items)
    if n == 0:
        return {}
    out = {}
    for i, (k, _) in enumerate(items):
        out[k] = min(CHG_G - 1, int(i * CHG_G / n))
    return out


def build_dataset():
    """返回 (obs, meta)。obs=[{date, ind, q, g, ret}]，ret=T+HOLD 累计超额。"""
    from app.database import db

    flow_rows = db.fetch("SELECT date, name, change_pct, net_inflow, trade_money "
                         "FROM plate_daily_zz WHERE kind='industry' "
                         "AND trade_money > 0 AND net_inflow IS NOT NULL "
                         "AND change_pct IS NOT NULL ORDER BY date") or []
    ret_rows = db.fetch("SELECT date, plate_name, sum_rate FROM topic_rotation "
                        "WHERE plate_type=14 AND n_days=1") or []

    daily_ret = defaultdict(dict)
    for r in ret_rows:
        d = str(r.get("date"))[:10]
        v = _f(r.get("sum_rate"))
        if v is not None:
            daily_ret[d][str(r.get("plate_name") or "")] = v

    by_date = defaultdict(dict)
    for r in flow_rows:
        d = str(r.get("date"))[:10]
        nm = str(r.get("name") or "")
        inten = _f(r.get("net_inflow"))
        amt = _f(r.get("trade_money"))
        chg = _f(r.get("change_pct"))
        if None in (inten, amt, chg) or amt <= 0:
            continue
        by_date[d][nm] = {"inten": inten / amt * 100.0, "chg": chg}

    days = sorted(by_date.keys())
    if not days:
        return [], {"error": "无资金流数据"}

    obs = []
    for i, d in enumerate(days):
        j = i + HOLD
        if j >= len(days):
            continue
        fwd_days = days[i + 1:j + 1]
        cur = by_date[d]
        if len(cur) < 20:
            continue
        qmap = _rank_quintile({k: v["inten"] for k, v in cur.items()})
        gmap = _rank_tercile({k: v["chg"] for k, v in cur.items()})
        for ind in cur:
            mine, base = [], []
            ok = True
            for fd in fwd_days:
                m = daily_ret.get(fd) or {}
                v = m.get(ind)
                vals = [x for x in m.values() if x is not None]
                if v is None or not vals:
                    ok = False
                    break
                mine.append(v)
                base.append(sum(vals) / len(vals))
            if not ok:
                continue
            obs.append({"date": d, "ind": ind, "q": qmap[ind], "g": gmap[ind],
                        "ret": sum(mine) - sum(base)})
    return obs, {"days": len(days), "industries": len({o["ind"] for o in obs})}


def _boot_by_date(vals_by_day, rnd, n=BOOT_N):
    """按日期整块重采样 ⇒ (均值, P(μ≤0), lo, hi)。"""
    keys = list(vals_by_day.keys())
    flat = [v for k in keys for v in vals_by_day[k]]
    if not flat or not keys:
        return 0.0, 1.0, 0.0, 0.0
    obs = _mean(flat)
    sims, k_n = [], len(keys)
    for _ in range(n):
        xs = []
        for _ in range(k_n):
            xs.extend(vals_by_day[keys[rnd.randrange(k_n)]])
        if xs:
            sims.append(_mean(xs))
    sims.sort()
    p = sum(1 for x in sims if x <= 0) / float(max(1, len(sims)))
    return obs, p, _pct(sims, .025), _pct(sims, .975)


def emit(verdict, n, detail):
    print(json.dumps({"script": "plate_flow_edge_check", "verdict": verdict,
                      "n": n, "need": MIN_OBS, "unit": "行业-日观测",
                      "detail": detail}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--gate-only", action="store_true")
    args = ap.parse_args()

    obs, meta = build_dataset()
    print("=" * 78)
    print("「行业净流入强度」预测力检验（预登记 v1.0）")
    print("=" * 78)
    if meta.get("error"):
        print("[数据]", meta["error"])
        emit("INSUFFICIENT", 0, meta["error"])
        return
    days = len({o["date"] for o in obs})
    print("交易日 %d ｜ 行业 %d ｜ 观测 %d" % (days, meta["industries"], len(obs)))
    print("样本闸：观测 %d/%d ｜ 交易日 %d/%d" % (len(obs), MIN_OBS, days, MIN_DAYS))
    if len(obs) < MIN_OBS or days < MIN_DAYS:
        emit("INSUFFICIENT", len(obs), "样本不足")
        return
    if args.gate_only:
        print("\n[gate-only] 闸门通过，未计算任何收益数字")
        return

    # ① 分档均值（描述性：单调性）
    print("\n【分档】每日横截面资金流强度 5 档 → T+%d 累计超额" % HOLD)
    q_vals = defaultdict(list)
    q_by_day = defaultdict(lambda: defaultdict(list))
    for o in obs:
        q_vals[o["q"]].append(o["ret"])
        q_by_day[o["q"]][o["date"]].append(o["ret"])
    for q in range(Q):
        vs = q_vals.get(q) or []
        print("  Q%d  n=%-5d 超额 %+.3fpp" % (q + 1, len(vs), _mean(vs)))

    # ② 主判据：Q5 − Q1（按日聚类，配对同日）
    rnd = random.Random(BOOT_SEED)
    a = q_by_day[Q - 1]
    b = q_by_day[0]
    hi, lo = _mean([v for k in a for v in a[k]]), _mean([v for k in b for v in b[k]])
    diff = hi - lo
    # 配对差的分层 bootstrap：同日取 Q5 均值 − Q1 均值
    day_diffs = {}
    for d in set(a.keys()) & set(b.keys()):
        day_diffs[d] = _mean(a[d]) - _mean(b[d])
    dd, pv, ci_lo, ci_hi = _boot_by_date({k: [v] for k, v in day_diffs.items()}, rnd)
    print("\n【主判据】Q5 %+.3fpp vs Q1 %+.3fpp ｜ 差 %+.3fpp ｜ "
          "P(差≤0)=%.4f ｜ 95%%CI %+.3f ~ %+.3f"
          % (hi, lo, diff, pv, ci_lo, ci_hi))

    # ③ 控制当日涨幅：3 层内各自的 Q5−Q1
    print("\n【分层】控制当日涨幅（3 层）后，各层内 Q5−Q1：")
    layer = {}
    for g in range(CHG_G):
        ga = defaultdict(list)
        gb = defaultdict(list)
        for o in obs:
            if o["g"] != g:
                continue
            if o["q"] == Q - 1:
                ga[o["date"]].append(o["ret"])
            elif o["q"] == 0:
                gb[o["date"]].append(o["ret"])
        if not ga or not gb:
            continue
        dh = _mean([v for k in ga for v in ga[k]])
        dl = _mean([v for k in gb for v in gb[k]])
        layer[g] = dh - dl
        print("  涨幅层%d  Q5 %+.3f ｜ Q1 %+.3f ｜ 差 %+.3fpp" % (g + 1, dh, dl, dh - dl))
    pos_layers = sum(1 for v in layer.values() if v > 0)
    print("  ⇒ 同向为正的层数: %d/%d" % (pos_layers, len(layer)))

    # ④ 判定
    print("\n判据：差 %+.3fpp (需 ≥%.1f) ｜ P=%.4f (需 ≤%.2f) ｜ 分层同向 %d/%d (需 ≥2/3)"
          % (diff, GO_DIFF, pv, GO_P, pos_layers, len(layer) or CHG_G))
    if diff >= GO_DIFF and pv <= GO_P and pos_layers >= 2:
        v = "PASS"
        d = ("Q5−Q1 %+.2fpp、P=%.4f、分层同向 %d/%d ⇒ GO（仍不进决策链，需前瞻复现）"
             % (diff, pv, pos_layers, len(layer)))
    elif diff <= 0 and ci_hi <= KILL_UPPER:
        v = "FAIL"
        d = "Q5−Q1 %+.2fpp、95%%上界 %+.2fpp ⇒ KILL（资金流无增量）" % (diff, ci_hi)
    else:
        v = "PARTIAL"
        if diff > 0 and pos_layers < 2:
            d = ("原始 Q5−Q1 %+.2fpp（P=%.4f），但控制当日涨幅后仅 %d/%d 层同向 ⇒ "
                 "**是动量不是资金流**" % (diff, pv, pos_layers, len(layer)))
        else:
            d = "Q5−Q1 %+.2fpp、P=%.4f ⇒ 不足以 GO" % (diff, pv)
    print("\n[判定] %s —— %s" % (v, d))
    print("⚠️ corr(净流入强度, 当日涨幅)=0.595 ⇒ 不控制涨幅的数字都不能当「资金流有效」读")
    if args.json:
        emit(v, len(obs), d)


if __name__ == "__main__":
    main()
