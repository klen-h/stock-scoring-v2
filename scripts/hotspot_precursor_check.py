# -*- coding: utf-8 -*-
"""
================================================================================
「题材前兆快讯」预测力检验（判据冻结于 `PLAN_HOTSPOT_PRECURSOR.md` v1.0）
================================================================================
【假设】题材当日之前 5 个自然日内有关联快讯（"有前兆"），其 T+5 题材层超额
        高于无前兆题材。

【判据（冻结，不得在此回改）】
  GO   ：T+5 超额差 ≥ +1.0pp ∧ 按题材聚类 bootstrap 单侧 P≤0.05 ∧ T+1 同向>0
  KILL ：差 ≤ 0 且 95% 上界 ≤ +0.3pp
  PARTIAL：其余
  INSUFFICIENT：有前兆独立题材 < 20 或 有前兆观测 < 200 ⇒ **不打任何收益数字**

【口径】
  · 观测 = (date, plate_code)，该题材当日有 n_days=5 记录
  · 分组 = [date-5, date-1] 内是否有 title 命中的快讯（不含当日）
  · 结果 = 该题材 D+1 / D+5 的 n_days=1 涨幅 − 同日全题材均值
  · 统计单元 = **题材**（同题材多日强相关，按观测数算会吹大显著性）

【跑法】
  python scripts/hotspot_precursor_check.py [--json]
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
LEAD_DAYS = 5            # 前兆窗口：观测日前 5 个自然日（不含当日）
HOLDS = (1, 5)
PRIMARY = 5
BOOT_N = 10000
BOOT_SEED = 20261213
GO_DIFF = 1.0
GO_P = 0.05
KILL_UPPER = 0.3
MIN_TOPICS = 20          # 有前兆的独立题材下限
MIN_OBS = 200            # 有前兆观测下限
PLATE_TYPE = 17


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


def _pct(xs, p):
    if not xs:
        return 0.0
    ys = sorted(xs)
    k = int(round(p * (len(ys) - 1)))
    return ys[max(0, min(len(ys) - 1, k))]


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else 0.0


def build_dataset(focus=None):
    """返回 (obs, meta)。obs = [{code, date, has_pre, rets{1:..,5:..}}]。

    `focus`：None=全量口径（v1.0）｜'policy_us'=只看政策+美国/海外（v2.0，用户 2026-12-13 要求）。
    """
    from app.database import db
    from app import hotspot_tracking as ht

    # ① 在榜题材（n_days=5）与它们的名称
    rows = db.fetch("SELECT date, plate_code, plate_name FROM topic_rotation "
                    "WHERE plate_type=%s AND n_days=5 ORDER BY date", (PLATE_TYPE,)) or []
    days = sorted({str(r.get("date"))[:10] for r in rows if r.get("date")})
    inlist = defaultdict(set)
    names = {}
    for r in rows:
        d = str(r.get("date"))[:10]
        c = str(r.get("plate_code"))
        inlist[d].add(c)
        names[c] = str(r.get("plate_name") or c)

    # ② 单日涨幅（n_days=1）⇒ D+1/D+5 的题材收益
    daily = defaultdict(dict)
    for r in (db.fetch("SELECT date, plate_code, sum_rate FROM topic_rotation "
                       "WHERE plate_type=%s AND n_days=1", (PLATE_TYPE,)) or []):
        d = str(r.get("date"))[:10]
        v = _f(r.get("sum_rate"))
        if v is not None:
            daily[d][str(r.get("plate_code"))] = v
    if not daily:
        return [], {"error": "缺少 n_days=1 数据，无法还原题材单日收益"}

    # ③ 快讯（与线上同一口径：只匹配标题、排除汇总类）
    # ★★ 2026-12-13：起点取**两类快讯里最早的那个**，不能只看 flash_news。
    #   `jin10_tidy_news` 已回补到 2026-07-01（上游 `date=` 接口支持历史），
    #   若仍锚在 flash_news 的 10-17，回补的三个月等于没用上。
    news_start = "2026-10-17"
    try:
        cand = []
        for sql in ("SELECT MIN(time) d FROM flash_news",
                    "SELECT MIN(date) d FROM jin10_tidy_news"):
            r = db.fetch_one(sql)
            if r and r.get("d"):
                cand.append(str(r.get("d"))[:10])
        if cand:
            news_start = min(cand)
    except Exception as e:
        # GUARDRAILS #11：except 处理体不允许只有 pass（静默吞错无法排查）
        print(f"[precursor] news start query failed, fallback {news_start}: {str(e)[:60]}")
    end = days[-1]
    all_news = ht._load_news(news_start, end, focus)
    by_day = defaultdict(list)
    for n in all_news:
        t = n.get("title") or ""
        if ht._is_agg_title(t):
            continue
        by_day[str(n.get("time"))[:10]].append(t)
    kws = {c: ht._keywords(nm) for c, nm in names.items()}

    # ④ 组装观测
    from datetime import datetime, timedelta
    def _d(s):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except ValueError:
            return None

    obs = []
    for i, d in enumerate(days):
        if d < news_start:
            continue
        dd = _d(d)
        if not dd:
            continue
        # 前兆窗口 [d-5, d-1]
        texts = []
        for k in range(1, LEAD_DAYS + 1):
            texts.extend(by_day.get((dd - timedelta(days=k)).isoformat(), []))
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
        for c in inlist[d]:
            rets = {}
            for h in HOLDS:
                if h not in base:
                    continue
                j = i + h
                v = (daily.get(days[j]) or {}).get(c)
                if v is not None:
                    rets[h] = v - base[h]
            if not rets:
                continue
            ks = kws.get(c) or []
            has_pre = any(k and k in t for t in texts for k in ks)
            obs.append({"code": c, "date": d, "has_pre": has_pre, "rets": rets})
    return obs, {"news_start": news_start, "days": len(days),
                 "topics": len(names), "news": len(all_news)}


def _cluster_boot(vals_by_topic, rnd, n=BOOT_N):
    """按题材整块重采样 ⇒ (obs_mean, P(μ≤0), lo, hi)。"""
    keys = list(vals_by_topic.keys())
    flat = [v for k in keys for v in vals_by_topic[k]]
    if not flat or not keys:
        return 0.0, 1.0, 0.0, 0.0
    obs = _mean(flat)
    sims = []
    k_n = len(keys)
    for _ in range(n):
        xs = []
        for _ in range(k_n):
            xs.extend(vals_by_topic[keys[rnd.randrange(k_n)]])
        if xs:
            sims.append(_mean(xs))
    sims.sort()
    p = sum(1 for x in sims if x <= 0) / float(max(1, len(sims)))
    return obs, p, _pct(sims, .025), _pct(sims, .975)


def emit(verdict, n, detail):
    print(json.dumps({"script": "hotspot_precursor_check", "verdict": verdict,
                      "n": n, "need": MIN_OBS, "unit": "有前兆观测",
                      "detail": detail}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--focus", default="", help="''=全量口径(v1.0) ｜ policy_us=政策+美国(v2.0)")
    ap.add_argument("--gate-only", action="store_true",
                    help="只打印样本闸、不算收益（预登记前的可用性核查专用）")
    args = ap.parse_args()

    obs, meta = build_dataset(args.focus or None)
    print("=" * 78)
    print("「题材前兆快讯」预测力检验（预登记 v1.0）")
    print("=" * 78)
    if meta.get("error"):
        print("[数据]", meta["error"])
        emit("INSUFFICIENT", 0, meta["error"])
        return
    print("题材 %d ｜ 交易日 %d ｜ 快讯 %d ｜ 快讯起点 %s"
          % (meta["topics"], meta["days"], meta["news"], meta["news_start"]))

    pre = [x for x in obs if x["has_pre"]]
    nopre = [x for x in obs if not x["has_pre"]]
    pre_topics = len({x["code"] for x in pre})
    print("观测：有前兆 %d 条 / %d 个题材 ｜ 无前兆 %d 条 / %d 个题材"
          % (len(pre), pre_topics, len(nopre), len({x["code"] for x in nopre})))
    print("样本闸：题材 %d/%d ｜ 观测 %d/%d"
          % (pre_topics, MIN_TOPICS, len(pre), MIN_OBS))
    if pre_topics < MIN_TOPICS or len(pre) < MIN_OBS:
        # ★ 只报**未达标**的那一项（两项都拼进去会说"40<20"这种假话）
        lacks = []
        if pre_topics < MIN_TOPICS:
            lacks.append("有前兆题材 %d<%d" % (pre_topics, MIN_TOPICS))
        if len(pre) < MIN_OBS:
            lacks.append("有前兆观测 %d<%d" % (len(pre), MIN_OBS))
        print("\n[闸门] ⇒ INSUFFICIENT（**按预登记纪律不打任何收益数字**）")
        emit("INSUFFICIENT", len(pre), "；".join(lacks))
        return

    if args.gate_only:
        # 预登记纪律：跑数之前只允许看可用性，不许看收益
        print("\n[gate-only] 闸门通过（focus=%s），**未计算任何收益数字**"
              % (args.focus or "all"))
        return

    rnd = random.Random(BOOT_SEED)
    res = {}
    for h in HOLDS:
        a = defaultdict(list)
        b = defaultdict(list)
        for x in pre:
            if h in x["rets"]:
                a[x["code"]].append(x["rets"][h])
        for x in nopre:
            if h in x["rets"]:
                b[x["code"]].append(x["rets"][h])
        ma, pa, loa, hia = _cluster_boot(a, rnd)
        mb, pb, lob, hib = _cluster_boot(b, rnd)
        res[h] = {"pre": ma, "nopre": mb, "diff": ma - mb,
                  "p": pa, "ci": (loa, hia), "n": sum(len(v) for v in a.values())}
        print("T+%-2d 有前兆 %+.3fpp ｜ 无前兆 %+.3fpp ｜ 差 %+.3fpp ｜ P(有前兆≤0)=%.4f"
              % (h, ma, mb, ma - mb, pa))

    p = res[PRIMARY]
    t1 = res[1]
    print("\n判据：T+5 差 %+.3fpp (需 ≥%.1f) ｜ P=%.4f (需 ≤%.2f) ｜ T+1 %+.3fpp (需 >0)"
          % (p["diff"], GO_DIFF, p["p"], GO_P, t1["diff"]))
    if p["diff"] >= GO_DIFF and p["p"] <= GO_P and t1["diff"] > 0:
        v = "PASS"
        d = "T+5 差 %+.2fpp、P=%.4f、T+1 同向 ⇒ GO（仍不进决策链）" % (p["diff"], p["p"])
    elif p["diff"] <= 0 and p["ci"][1] <= KILL_UPPER:
        v = "FAIL"
        d = "T+5 差 %+.2fpp、95%%上界 %+.2fpp ⇒ KILL（前兆无预测力）" % (p["diff"], p["ci"][1])
    else:
        v = "PARTIAL"
        d = "T+5 差 %+.2fpp、P=%.4f ⇒ 不足以 GO" % (p["diff"], p["p"])
    print("\n[判定] %s —— %s" % (v, d))
    print("⚠️ 关联≠方向：关键词只认'提到'，不认利好/利空（实测反例：芯片前兆是美股下跌，后续 +81%）")
    if args.json:
        emit(v, len(pre), d)


if __name__ == "__main__":
    main()
