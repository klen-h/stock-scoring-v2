# -*- coding: utf-8 -*-
"""
================================================================================
【定位】快讯「马后炮归因」—— **纯探索工具，不产生任何信号 / 不进决策链**
================================================================================
用户 2026-12-13："采用马后炮的方式，反推哪些快讯是有用的"。

【这是什么东西，不是什么】
  ✅ 是：先看哪些行业涨了，回头找"涨之前有哪些相关快讯" —— 用来**生成假设**。
  ❌ 不是：不是"哪条快讯能预测上涨"。因为：
      ① 只在**赢家**身上找解释，天然忽略"同样有这条快讯但没涨"的行业（假阳性）；
      ② 事后总能找到貌似合理的解释（大盘跌了叫"利空出尽"，涨了叫"利好兑现"）。
  ⇒ 所以本工具**强制输出对照**：每条快讯命中的行业，其 T+5 超额 vs **全行业基准**。
     没有对照的数字不要读。

【已知前提（别再自我说服）】
  同一批数据上"快讯→题材/行业"已做三次预登记检验，全部接近零：
    v1 题材名匹配 +0.072pp（P=0.41）｜ v2 政策+美国 +0.057pp（P=0.46）
    v3 行业特征词映射 +0.011pp（P=0.385）
  ⇒ 逐条归因的效果上限就是"零附近"，本工具的价值在**找假设**，不在**找信号**。
    任何从这里挑出来的"有用快讯"，都必须另行前瞻验证才算数。

【跑法】
  python scripts/hotspot_news_attribution.py --days 90
  python scripts/hotspot_news_attribution.py --days 90 --min-hits 3 --top 20
================================================================================
"""
import argparse
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(HERE, "..", "backend")
ENV_PATH = os.path.join(BACKEND_DIR, ".env")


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

HOLD = 5          # 归因用的持有期（与三次检验同一个口径，便于横向比）


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else 0.0


def load_market():
    """返回 (days, daily{date:{ind:ret}}, bars{ind:{date:ret}})。"""
    from app.database import db
    rows = db.fetch("SELECT date, plate_name FROM topic_rotation "
                    "WHERE plate_type=14 AND n_days=5 ORDER BY date") or []
    days = sorted({str(r.get("date"))[:10] for r in rows if r.get("date")})
    daily = defaultdict(dict)
    for r in (db.fetch("SELECT date, plate_name, sum_rate FROM topic_rotation "
                       "WHERE plate_type=14 AND n_days=1") or []):
        d = str(r.get("date"))[:10]
        v = _f(r.get("sum_rate"))
        if v is not None:
            daily[d][str(r.get("plate_name") or "")] = v
    bars = defaultdict(dict)
    for d, m in daily.items():
        for ind, v in m.items():
            bars[ind][d] = v
    return days, daily, bars


def forward_excess(days, daily, ind, date, hold=HOLD):
    """该行业 date 之后 hold 个交易日的**累计**涨幅 − 同日全行业均值累计。"""
    try:
        i = days.index(date)
    except ValueError:
        return None
    if i + hold >= len(days):
        return None
    seq = days[i + 1:i + 1 + hold]
    mine, base = [], []
    for d in seq:
        m = daily.get(d) or {}
        v = m.get(ind)
        if v is None:
            return None
        vals = [x for x in m.values() if x is not None]
        if not vals:
            return None
        mine.append(v)
        base.append(sum(vals) / len(vals))
    return sum(mine) - sum(base)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90, help="回溯交易日数（默认 90）")
    ap.add_argument("--min-hits", type=int, default=3, help="快讯最少命中行业数（默认 3）")
    ap.add_argument("--top", type=int, default=20, help="输出条数")
    ap.add_argument("--winners", type=int, default=10, help="展示几个赢家行业")
    args = ap.parse_args()

    from app import hotspot_tracking as ht
    from app import hotspot_industry as hi

    days, daily, bars = load_market()
    if not days:
        print("[数据] 无行业数据"); return
    days = days[-max(20, args.days):]
    start, end = days[0], days[-1]

    print("=" * 82)
    print("快讯「马后炮归因」 ｜ 纯探索，不产生信号")
    print("=" * 82)
    print("窗口 %s ~ %s（%d 个交易日）｜ 持有期 T+%d" % (start, end, len(days), HOLD))
    print("⚠️ 只归因**赢家**，天然忽略假阳性；每条必须看对照数字（超额而非绝对涨幅）\n")

    # ── 一、赢家回溯 ────────────────────────────────────────────────
    cum = {}
    for ind, m in bars.items():
        vals = [m[d] for d in days if d in m]
        if len(vals) >= len(days) * 0.8:
            cum[ind] = sum(vals)
    winners = sorted(cum.items(), key=lambda kv: -kv[1])[:args.winners]

    news = ht._load_news(start, end)
    print("【一】窗口内最强行业（累计 %d 日涨幅）与它们**爆发日前 5 日**的快讯\n"
          % len(days))
    for ind, total in winners:
        m = bars.get(ind) or {}
        if not m:
            continue
        best_d = max((d for d in days if d in m), key=lambda d: m[d])
        dd = datetime.strptime(best_d, "%Y-%m-%d").date()
        lo = (dd - timedelta(days=5)).isoformat()
        cand = []
        for n in news:
            t = str(n.get("time"))[:10]
            if not (lo <= t < best_d):
                continue
            title = n.get("title") or ""
            if ht._is_agg_title(title):
                continue
            if ind in hi.map_news(title, n.get("text") or ""):
                cand.append((t, title))
        print("· %s ｜ 累计 %+.1f%% ｜ 爆发日 %s（当日 %+.2f%%）｜ 前 5 日相关快讯 %d 条"
              % (ind, total, best_d, m.get(best_d, 0), len(cand)))
        for t, title in sorted(cand)[:4]:
            print("    %s ｜ %s" % (t, title[:70]))
        if not cand:
            print("    （无）")
    print()

    # ── 二、逐条快讯的"命中率"（带对照）─────────────────────────────
    agg = {}
    for n in news:
        title = n.get("title") or ""
        if ht._is_agg_title(title):
            continue
        t = str(n.get("time"))[:10]
        if t < start or t > end:
            continue
        inds = hi.map_news(title, n.get("text") or "")
        if not inds:
            continue
        rec = agg.setdefault(n.get("id"), {"time": t, "title": title,
                                           "source": n.get("source"), "ex": []})
        for ind in inds:
            ex = forward_excess(days, daily, ind, t)
            if ex is not None:
                rec["ex"].append((ind, ex))

    rows = []
    for nid, r in agg.items():
        if len(r["ex"]) < args.min_hits:
            continue
        vals = [x[1] for x in r["ex"]]
        rows.append({"id": nid, "time": r["time"], "title": r["title"],
                     "source": r["source"], "n": len(vals),
                     "mean": _mean(vals),
                     "win": sum(1 for v in vals if v > 0) / float(len(vals)),
                     "best": max(r["ex"], key=lambda x: x[1])})
    rows.sort(key=lambda x: -x["mean"])

    print("【二】命中 ≥%d 个行业、且这些行业 T+%d 平均超额最高的快讯"
          % (args.min_hits, HOLD))
    print("     超额 = 该行业 T+%d 累计涨幅 − **同日全行业均值**（这就是对照）\n" % HOLD)
    print("%-11s %-4s %7s %6s  %s" % ("日期", "命中", "均超额", "胜率", "标题"))
    print("-" * 82)
    for x in rows[:args.top]:
        print("%-11s %-4d %+6.2fpp %5.0f%%  %s"
              % (x["time"], x["n"], x["mean"], x["win"] * 100, x["title"][:44]))
    if not rows:
        print("（无满足条件的快讯）")

    # ── 三、整体分布（提醒：这不是筛选结果）───────────────────────
    allv = [v for r in agg.values() for _, v in r["ex"]]
    if allv:
        pos = sum(1 for v in allv if v > 0) / float(len(allv))
        print("\n【三】全体命中对照：%d 个(快讯,行业)配对 ｜ 均超额 %+.3fpp ｜ 胜率 %.1f%%"
              % (len(allv), _mean(allv), pos * 100))
        print("      ⇒ 若均超额 ≈0、胜率 ≈50%，说明上面 TOP 榜的头部只是**随机波动**，")
        print("        与三次预登记检验（+0.011~+0.072pp、P≥0.38）一致。")

    print("\n" + "=" * 82)
    print("怎么用：把 TOP 榜当**假设清单**（'这类消息可能值得盯'），不要当买入依据。")
    print("要变成信号，必须另立预登记：固定提示词/固定词表 + **前瞻样本** + GO/KILL 判据。")
    print("⚠️ 本工具**不写库、不推送、不改任何生产表**。")


if __name__ == "__main__":
    main()
