# -*- coding: utf-8 -*-
"""
================================================================================
「快讯→行业映射」的行业预测力检验（判据冻结于 `PLAN_HOTSPOT_INDUSTRY.md` v3.0）
================================================================================
【假设】某行业当日之前 5 个自然日内有快讯被映射到它，其 T+5 行业层超额高于无快讯行业。

【与 v1/v2 的区别】映射方向反了：不再要求"题材名出现在标题"，而是用**产业特征词**
  把快讯映射到 104 个行业（晶圆→半导体、CPO→通信设备、电解液→电池…）。

【判据（冻结，不得在此回改）】
  GO   ：T+5 差 ≥ +1.0pp ∧ **P ≤ 0.017**（Bonferroni：同一数据第三次构造）∧ T+1 同向 >0
  KILL ：差 ≤ 0 且 95% 上界 ≤ +0.3pp
  PARTIAL：其余（含 0.017<P≤0.05 的"单次显著但校正后不显著"）
  INSUFFICIENT：有快讯行业 < 20 或 观测 < 500

【跑法】
  python scripts/hotspot_industry_check.py [--json] [--gate-only]
================================================================================
"""
import argparse
import json
import os
import random
import sys
from collections import defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(HERE, "..", "backend")
ENV_PATH = os.path.join(BACKEND_DIR, ".env")

# ── 预登记常量（冻结）──────────────────────────────────────────────
LEAD_DAYS = 5
HOLDS = (1, 5)
PRIMARY = 5
BOOT_N = 10000
BOOT_SEED = 20261213
GO_DIFF = 1.0
GO_P = 0.017          # ★ Bonferroni（0.05/3）：同一批数据已试过 v1/v2
GO_P_SINGLE = 0.05    # 仅用于 detail 说明
KILL_UPPER = 0.3
MIN_INDUSTRIES = 20
MIN_OBS = 500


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


def build_dataset():
    """返回 (obs, meta)。obs=[{ind, date, has_news, rets{1:..,5:..}}]。"""
    from app.database import db
    from app import hotspot_tracking as ht
    from app import hotspot_industry as hi

    # ① 行业池 + 每日在榜
    rows = db.fetch("SELECT date, plate_name FROM topic_rotation "
                    "WHERE plate_type=14 AND n_days=5 ORDER BY date") or []
    days = sorted({str(r.get("date"))[:10] for r in rows if r.get("date")})
    inlist = defaultdict(set)
    for r in rows:
        inlist[str(r.get("date"))[:10]].add(str(r.get("plate_name") or ""))

    # ② 行业单日涨幅
    daily = defaultdict(dict)
    for r in (db.fetch("SELECT date, plate_name, sum_rate FROM topic_rotation "
                       "WHERE plate_type=14 AND n_days=1") or []):
        d = str(r.get("date"))[:10]
        v = _f(r.get("sum_rate"))
        if v is not None:
            daily[d][str(r.get("plate_name") or "")] = v
    if not daily:
        return [], {"error": "缺少 n_days=1 行业涨幅"}

    # ③ 快讯 → 行业（按日聚合）
    cand = []
    for sql in ("SELECT MIN(time) d FROM flash_news",
                "SELECT MIN(date) d FROM jin10_tidy_news"):
        r = db.fetch_one(sql)
        if r and r.get("d"):
            cand.append(str(r.get("d"))[:10])
    start = min(cand) if cand else "2026-10-17"
    end = days[-1]
    news = ht._load_news(start, end)
    by_day = defaultdict(set)
    mapped = 0
    for n in news:
        title = n.get("title") or ""
        if ht._is_agg_title(title):
            continue
        inds = hi.map_news(title, n.get("text") or "")
        if not inds:
            continue
        mapped += 1
        by_day[str(n.get("time"))[:10]].update(inds)

    def _d(s):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None

    # ④ 观测
    obs = []
    for i, d in enumerate(days):
        if d < start:
            continue
        dd = _d(d)
        if not dd:
            continue
        recent = set()
        for k in range(1, LEAD_DAYS + 1):
            recent |= by_day.get((dd - timedelta(days=k)).isoformat(), set())
        base = {}
        for h in HOLDS:
            j = i + h
            if j >= len(days):
                continue
            nd = daily.get(days[j]) or {}
            vals = [v for v in nd.values() if v is not None]
            if vals:
                base[h] = sum(vals) / len(vals)
        if not base:
            continue
        for ind in inlist[d]:
            rets = {}
            for h in HOLDS:
                if h not in base:
                    continue
                j = i + h
                v = (daily.get(days[j]) or {}).get(ind)
                if v is not None:
                    rets[h] = v - base[h]
            if not rets:
                continue
            obs.append({"ind": ind, "date": d, "has_news": ind in recent, "rets": rets})
    return obs, {"news_start": start, "days": len(days), "news": len(news),
                 "mapped": mapped, "industries": len({o["ind"] for o in obs})}


def _boot_diff(a, b, rnd, n=BOOT_N):
    """两组各按**行业**整块重采样 ⇒ (差, P(差≤0), 差的 95%CI 下界, 上界)。

    ★ 判据里的"95% 上界"指**差的**上界，不是某一组的均值上界 ——
      算错会把 KILL 判宽/判窄（v1 里就差点写成单组区间）。
    """
    ka, kb = list(a.keys()), list(b.keys())
    if not ka or not kb:
        return 0.0, 1.0, 0.0, 0.0
    obs = _mean([v for k in ka for v in a[k]]) - _mean([v for k in kb for v in b[k]])
    sims = []
    for _ in range(n):
        xa, xb = [], []
        for _ in range(len(ka)):
            xa.extend(a[ka[rnd.randrange(len(ka))]])
        for _ in range(len(kb)):
            xb.extend(b[kb[rnd.randrange(len(kb))]])
        if xa and xb:
            sims.append(_mean(xa) - _mean(xb))
    sims.sort()
    p = sum(1 for x in sims if x <= 0) / float(max(1, len(sims)))
    return obs, p, _pct(sims, .025), _pct(sims, .975)


def emit(verdict, n, detail):
    print(json.dumps({"script": "hotspot_industry_check", "verdict": verdict,
                      "n": n, "need": MIN_OBS, "unit": "有快讯观测",
                      "detail": detail}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--gate-only", action="store_true")
    args = ap.parse_args()

    obs, meta = build_dataset()
    print("=" * 78)
    print("「快讯→行业映射」行业预测力检验（预登记 v3.0）")
    print("=" * 78)
    if meta.get("error"):
        print("[数据]", meta["error"])
        emit("INSUFFICIENT", 0, meta["error"])
        return
    print("行业 %d ｜ 交易日 %d ｜ 快讯 %d（可映射 %d）｜ 快讯起点 %s"
          % (meta["industries"], meta["days"], meta["news"], meta["mapped"],
             meta["news_start"]))

    pre = [x for x in obs if x["has_news"]]
    nopre = [x for x in obs if not x["has_news"]]
    pre_ind = len({x["ind"] for x in pre})
    print("观测：有快讯 %d 条 / %d 行业 ｜ 无快讯 %d 条 / %d 行业"
          % (len(pre), pre_ind, len(nopre), len({x["ind"] for x in nopre})))
    print("样本闸：行业 %d/%d ｜ 观测 %d/%d"
          % (pre_ind, MIN_INDUSTRIES, len(pre), MIN_OBS))
    if pre_ind < MIN_INDUSTRIES or len(pre) < MIN_OBS:
        lacks = []
        if pre_ind < MIN_INDUSTRIES:
            lacks.append("有快讯行业 %d<%d" % (pre_ind, MIN_INDUSTRIES))
        if len(pre) < MIN_OBS:
            lacks.append("有快讯观测 %d<%d" % (len(pre), MIN_OBS))
        print("\n[闸门] ⇒ INSUFFICIENT（不打任何收益数字）")
        emit("INSUFFICIENT", len(pre), "；".join(lacks))
        return
    if args.gate_only:
        print("\n[gate-only] 闸门通过，**未计算任何收益数字**")
        return

    rnd = random.Random(BOOT_SEED)
    res = {}
    for h in HOLDS:
        a, b = defaultdict(list), defaultdict(list)
        for x in pre:
            if h in x["rets"]:
                a[x["ind"]].append(x["rets"][h])
        for x in nopre:
            if h in x["rets"]:
                b[x["ind"]].append(x["rets"][h])
        diff, pv, lo, hi = _boot_diff(a, b, rnd)
        res[h] = {"diff": diff, "p": pv, "ci": (lo, hi),
                  "n": sum(len(v) for v in a.values())}
        print("T+%-2d 差 %+.3fpp ｜ 95%%CI %+.3f ~ %+.3f ｜ P(差≤0)=%.4f"
              % (h, diff, lo, hi, pv))

    p, t1 = res[PRIMARY], res[1]
    print("\n判据：T+5 差 %+.3fpp (需 ≥%.1f) ｜ P=%.4f (需 ≤%.3f Bonferroni) ｜ T+1 %+.3fpp (需 >0)"
          % (p["diff"], GO_DIFF, p["p"], GO_P, t1["diff"]))
    if p["diff"] >= GO_DIFF and p["p"] <= GO_P and t1["diff"] > 0:
        v = "PASS"
        d = ("T+5 差 %+.2fpp、P=%.4f（≤%.3f）⇒ GO，但属三次尝试中唯一成功，须前瞻复现"
             % (p["diff"], p["p"], GO_P))
    elif p["diff"] <= 0 and p["ci"][1] <= KILL_UPPER:
        v = "FAIL"
        d = ("T+5 差 %+.2fpp、95%%上界 %+.2fpp ≤ +%.2fpp ⇒ KILL（无增量）"
             % (p["diff"], p["ci"][1], KILL_UPPER))
    else:
        v = "PARTIAL"
        d = "T+5 差 %+.2fpp、P=%.4f ⇒ 不足以 GO" % (p["diff"], p["p"])
        if GO_P < p["p"] <= GO_P_SINGLE:
            d += "（P 过单次 0.05 但未过 Bonferroni 0.017）"
    print("\n[判定] %s —— %s" % (v, d))
    print("⚠️ 同一批数据的第 3 次构造 ⇒ GO 也须前瞻复现；PARTIAL/KILL 则该方向彻底收工")
    if args.json:
        emit(v, len(pre), d)


if __name__ == "__main__":
    main()
