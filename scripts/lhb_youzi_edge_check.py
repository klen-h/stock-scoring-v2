# -*- coding: utf-8 -*-
"""
================================================================================
龙虎榜「游资席位」信号 · 预登记检验（`PLAN_LHB_YOUZI_EDGE.md` v1.0）
================================================================================
【假设】池内个股某日龙虎榜中，**游资席位净买入**（买−卖）> 0，
        则此后 **T+10** 相对「同股无条件」+「同时段全池等权」的超额 ≥ **+1.0pp**。

【判据（冻结，见文档 §4，不得在此回改）】
  GO  ：T+10 去超额 ≥ +1.0pp ∧ 按事件日聚类单侧 P≤0.05（B=10000, seed=20261213）
        ∧ T+5 去超额 > 0 ∧ 强度三档（p33/p67）去超额单调递增
  KILL：T+10 去超额 ≤ 0 且 95% 上界 ≤ +0.3pp；或 P(μ<0) ≤ 0.05
  PARTIAL：其余
  INSUFFICIENT：事件日 < 20 或 观测 < 300

【口径】
  · 入场 = 信号日**次日开盘**；出场 = 第 6 / 第 11 个交易日**开盘**
  · 超额 = 个股收益 − 当日全池等权收益（剔 β）
  · 去超额 = 事件组平均超额 − **同股无条件**平均超额（同批股票全部交易日）
  · 统计单元 = **事件日**（同一日多只票共享市场环境，按记录数算会高估显著性）

【数据前提（2026-12-13 实测）】
  · `lhb_history` 20,543 条 / 3,018 条有席位 / 1,148 条含 youzi=true
  · 价格 100% 覆盖（本地 `data/zzshare_daily.db`，code 形如 `000001.SZ`）
  · ⚠️ 上游 `youzi_icon` 自 **2026-07-29 起恒为 null** ⇒ 只能一次性回溯，
    不进 `edge_verify` 月度复检。

【跑法】
  python scripts/lhb_youzi_edge_check.py            # 人类可读
  python scripts/lhb_youzi_edge_check.py --json     # 末尾追加一行 JSON
================================================================================
"""
import argparse
import json
import os
import random
import sqlite3
import sys
from collections import defaultdict
from typing import Dict, List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(HERE, "..", "backend")
ENV_PATH = os.path.join(BACKEND_DIR, ".env")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── 预登记常量（冻结）──────────────────────────────────────────────────
HOLDS = (5, 10)
PRIMARY_HOLD = 10
BOOT_N = 10000
BOOT_SEED = 20261213
GO_EXCESS = 1.0            # T+10 去超额 ≥ +1.00pp
GO_P = 0.05
KILL_UPPER = 0.3           # 95% 上界 ≤ +0.30pp
KILL_P = 0.05
MIN_DAYS = 20
MIN_OBS = 300
PRICE_START = "2025-09-01"  # 略早于事件起点，保证 T+10 有数
MKT_MIN_STOCKS = 50         # 某日全池样本 <50 只 ⇒ 该日基准不可信，剔除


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


# ══════════════════════════════════════════════════════════════════════════
# 事件读取
# ══════════════════════════════════════════════════════════════════════════
def load_events() -> Tuple[List[Dict], Dict[str, int]]:
    """读有席位记录 + 判游资净买。返回 (事件列表, 席位类型统计)。"""
    from app.database import db
    rows = db.fetch("SELECT date, code, seats_json::text s FROM lhb_history "
                    "WHERE seats_json IS NOT NULL ORDER BY date, code") or []
    stat = defaultdict(int)
    events = []
    for r in rows:
        d = dict(r)
        try:
            seats = json.loads(d["s"] or "[]")
        except Exception:
            stat["bad_json"] += 1
            continue
        if not seats:
            continue
        stat["records_with_seats"] += 1
        net = 0.0
        nyz = 0
        for x in seats:
            nm = str(x.get("name") or "")
            if "机构专用" in nm:
                stat["seat_jigou"] += 1
            elif "股通专用" in nm:
                stat["seat_hgt"] += 1
            if x.get("youzi"):
                nyz += 1
                stat["seat_youzi"] += 1
                net += float(x.get("buy") or 0) - float(x.get("sell") or 0)
        if nyz:
            stat["records_with_youzi"] += 1
            if net > 0:                      # ★ 事件定义（§2 冻结）：游资净买 > 0
                events.append({"date": str(d["date"])[:10], "code": d["code"],
                               "net": net, "n_yz": nyz})
    stat["n_total"] = len(rows)
    return events, dict(stat)


# ══════════════════════════════════════════════════════════════════════════
# 价格（本地全市场库；code 后缀式 000001.SZ）
# ══════════════════════════════════════════════════════════════════════════
def zz_db_path() -> str:
    return os.path.join(ROOT, "data", "zzshare_daily.db")


def _rets_from_bars(bars: List[Tuple[str, float]], holds) -> Dict[str, Dict[int, float]]:
    """bars = [(date, open)] 升序 ⇒ {date: {hold: ret}}（次日开盘入场）。"""
    out = {}
    n = len(bars)
    for i, (d, _) in enumerate(bars):
        e = i + 1                              # 次日开盘入场
        if e >= n:
            continue
        entry = bars[e][1]
        if entry <= 0:
            continue
        rec = {}
        for h in holds:
            j = e + h
            if j < n and bars[j][1] > 0:
                rec[h] = (bars[j][1] / entry - 1.0) * 100.0
        if rec:
            out[d] = rec
    return out


def load_prices(codes: List[str]) -> Tuple[Dict[str, List[Tuple[str, float]]],
                                           Dict[str, Dict[int, float]], str]:
    """返回 (全池 bars, 事件股收益表, 错误)。

    全池 bars 只用于市场等权基准；事件股另存收益表。流式按 code 分组读，
    不在内存里同时持有两份收益表。
    """
    p = zz_db_path()
    if not os.path.exists(p):
        return {}, {}, "本地全市场库不存在: %s" % p
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % p.replace("\\", "/"), uri=True)
    except Exception as e:
        return {}, {}, "打开失败: %s" % str(e)[:80]
    try:
        cmap = {}
        for (c,) in conn.execute("SELECT DISTINCT code FROM daily"):
            if c:
                cmap.setdefault(str(c).split(".")[0], str(c))
        want = {c for c in codes if c in cmap}
        cur = conn.execute(
            "SELECT code, date, open FROM daily WHERE date >= ? "
            "AND open IS NOT NULL AND open > 0 ORDER BY code, date", (PRICE_START,))
        all_bars, ev_bars = {}, {}
        cur_code, cur_list = None, []
        for fc, d, o in cur:
            if fc != cur_code:
                if cur_code is not None:
                    all_bars[cur_code] = cur_list
                    bare = str(cur_code).split(".")[0]
                    if bare in want:
                        ev_bars[bare] = cur_list
                cur_code, cur_list = fc, []
            cur_list.append((str(d), float(o)))
        if cur_code is not None:
            all_bars[cur_code] = cur_list
            bare = str(cur_code).split(".")[0]
            if bare in want:
                ev_bars[bare] = cur_list
        ev_rets = {c: _rets_from_bars(b, HOLDS) for c, b in ev_bars.items()}
        return all_bars, ev_rets, ""
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
# 统计
# ══════════════════════════════════════════════════════════════════════════
def market_bench(all_bars, holds) -> Dict[int, Dict[str, float]]:
    """全池等权：{hold: {date: 平均收益}}（与事件同两个端口）。"""
    s = {h: defaultdict(float) for h in holds}
    c = {h: defaultdict(int) for h in holds}
    for bars in all_bars.values():
        for d, rec in _rets_from_bars(bars, holds).items():
            for h, v in rec.items():
                s[h][d] += v
                c[h][d] += 1
    return {h: {d: s[h][d] / c[h][d] for d in s[h] if c[h][d] >= MKT_MIN_STOCKS}
            for h in holds}


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else 0.0


def _pct(xs, p):
    if not xs:
        return 0.0
    ys = sorted(xs)
    k = int(round(p * (len(ys) - 1)))
    return ys[max(0, min(len(ys) - 1, k))]


def _boot_cluster(by_day: Dict[str, List[float]]):
    """按**事件日**重采样 ⇒ (观测均值, P(μ≤0), 2.5%, 97.5%)。"""
    days = list(by_day.keys())
    if not days:
        return 0.0, 1.0, 0.0, 0.0
    obs = _mean([v for vs in by_day.values() for v in vs])
    rnd = random.Random(BOOT_SEED)
    sims = []
    nd = len(days)
    for _ in range(BOOT_N):
        xs = []
        for _ in range(nd):
            xs.extend(by_day[days[rnd.randrange(nd)]])
        if xs:
            sims.append(_mean(xs))
    sims.sort()
    plo = sum(1 for x in sims if x <= 0) / float(max(1, len(sims)))
    return obs, plo, _pct(sims, .025), _pct(sims, .975)


def compute(events, ev_rets, mkt) -> Dict:
    """把事件折成「去超额」并做判据。"""
    # 同股无条件：同一批股票**全部交易日**的 T+10 平均超额（扣"这些票本身"的成分）
    uncond = {}
    for code, rets in ev_rets.items():
        xs = []
        for d, rec in rets.items():
            v = rec.get(PRIMARY_HOLD)
            if v is None:
                continue
            m = mkt[PRIMARY_HOLD].get(d)
            if m is None:
                continue
            xs.append(v - m)
        if xs:
            uncond[code] = _mean(xs)
    uncond_avg = _mean(list(uncond.values()))

    per_hold = {}
    for h in HOLDS:
        rows, by_day = [], defaultdict(list)
        for e in events:
            rec = (ev_rets.get(e["code"]) or {}).get(e["date"])
            if not rec or h not in rec:
                continue
            m = mkt[h].get(e["date"])
            if m is None:
                continue
            ex = rec[h] - m
            rows.append({**e, "ex": ex})
            by_day[e["date"]].append(ex)
        if not rows:
            per_hold[h] = {"n": 0}
            continue
        obs, plo, lo, hi = _boot_cluster(by_day)
        per_hold[h] = {"n": len(rows), "days": len(by_day),
                       "ex": round(obs, 3), "de": round(obs - uncond_avg, 3),
                       "p_le0": round(plo, 4),
                       "ci": (round(lo, 3), round(hi, 3)),
                       "_rows": rows}
    return {"per_hold": per_hold, "uncond_avg": round(uncond_avg, 3),
            "uncond_n": len(uncond)}


def buckets(rows: List[Dict]) -> List[Tuple[str, int, float]]:
    """强度三档（阈值 = 全部事件 net 的 p33 / p67，跑前写死）。"""
    nets = [r["net"] for r in rows]
    a, b = _pct(nets, 1 / 3.0), _pct(nets, 2 / 3.0)
    g = {"low": [], "mid": [], "high": []}
    for r in rows:
        k = "low" if r["net"] <= a else ("mid" if r["net"] <= b else "high")
        g[k].append(r["ex"])
    return [(k, len(v), round(_mean(v), 3)) for k, v in g.items()]


def emit(verdict, n, detail):
    print(json.dumps({"script": "lhb_youzi_edge_check", "verdict": verdict,
                      "n": n, "need": MIN_OBS, "unit": "观测",
                      "detail": detail}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    events, stat = load_events()
    print("=" * 78)
    print("龙虎榜「游资席位」信号检验（预登记 v1.0）")
    print("=" * 78)
    print("lhb_history %d 条 ｜ 有席位 %d ｜ 含游资 %d ｜ 游资净买>0（事件）%d"
          % (stat.get("n_total", 0), stat.get("records_with_seats", 0),
             stat.get("records_with_youzi", 0), len(events)))
    nseat = max(1, stat.get("seat_jigou", 0) + stat.get("seat_hgt", 0)
                + stat.get("seat_youzi", 0))
    print("席位构成：机构 %.1f%% ｜ 股通 %.1f%% ｜ 游资 %.1f%%（陷阱①必须分开）"
          % (100.0 * stat.get("seat_jigou", 0) / nseat,
             100.0 * stat.get("seat_hgt", 0) / nseat,
             100.0 * stat.get("seat_youzi", 0) / nseat))

    if not events:
        print("[数据] 无游资事件 ⇒ INSUFFICIENT")
        emit("INSUFFICIENT", 0, "无 youzi 事件（上游标识可能失效）")
        return

    days = len({e["date"] for e in events})
    codes = len({e["code"] for e in events})
    print("事件日 %d ｜ 个股 %d ｜ 期间 %s ~ %s"
          % (days, codes, min(e["date"] for e in events),
             max(e["date"] for e in events)))
    print("样本闸：事件日 %d/%d ｜ 观测 %d/%d"
          % (days, MIN_DAYS, len(events), MIN_OBS))
    if days < MIN_DAYS or len(events) < MIN_OBS:
        emit("INSUFFICIENT", len(events), "事件日或观测不足")
        return

    all_bars, ev_rets, err = load_prices(sorted({e["code"] for e in events}))
    if err:
        print("[数据]", err)
        emit("INSUFFICIENT", len(events), err)
        return
    hit = len(ev_rets)
    print("价格覆盖 %d/%d = %.1f%%" % (hit, codes, hit * 100.0 / max(1, codes)))
    if hit < codes * 0.7:
        emit("INSUFFICIENT", len(events), "价格覆盖不足: %d/%d" % (hit, codes))
        return

    mkt = market_bench(all_bars, HOLDS)
    res = compute(events, ev_rets, mkt)
    print("同股无条件基准（%d 只，T+10 平均超额）%+.3f pp"
          % (res["uncond_n"], res["uncond_avg"]))
    print()
    for h in HOLDS:
        d = res["per_hold"][h]
        if not d.get("n"):
            print("T+%-2d 无可算样本" % h)
            continue
        print("T+%-2d n=%-4d 日=%-3d 超额 %+.3fpp ｜ 去超额 %+.3fpp ｜ "
              "P(μ≤0)=%.4f ｜ 95%%CI %+.3f ~ %+.3f"
              % (h, d["n"], d["days"], d["ex"], d["de"], d["p_le0"],
                 d["ci"][0], d["ci"][1]))

    p = res["per_hold"][PRIMARY_HOLD]
    if not p.get("n"):
        emit("INSUFFICIENT", len(events), "T+10 无样本")
        return
    bs = buckets(p["_rows"])
    print("\n强度分档（T+10 超额，阈值 p33/p67）：")
    for k, n, v in bs:
        print("  %-4s n=%-4d 超额 %+.3fpp" % (k, n, v))
    mono = bs[0][2] < bs[1][2] < bs[2][2]

    de, plo = p["de"], p["p_le0"]
    t5 = res["per_hold"][5]
    t5_de = t5.get("de", 0.0) if t5.get("n") else 0.0
    print("\n判据：T+10 去超额 %+.3fpp (需 ≥%.1f) ｜ P(μ≤0)=%.4f (需 ≤%.2f) ｜ "
          "T+5 %+.3fpp (需 >0) ｜ 单调 %s"
          % (de, GO_EXCESS, plo, GO_P, t5_de, "✓" if mono else "✗"))

    if de >= GO_EXCESS and plo <= GO_P and t5_de > 0 and mono:
        verdict = "PASS"
        detail = ("T+10 去超额 %+.2fpp、P=%.4f、T+5 同向、强度单调 ⇒ GO"
                  % (de, plo))
    elif (de <= 0 and p["ci"][1] <= KILL_UPPER) or (1 - plo) <= KILL_P:
        verdict = "FAIL"
        detail = ("T+10 去超额 %+.2fpp、95%%上界 %+.2fpp ⇒ KILL（无增量）"
                  % (de, p["ci"][1]))
    else:
        verdict = "PARTIAL"
        detail = ("T+10 去超额 %+.2fpp、P=%.4f、T+5 %+.2fpp、单调 %s ⇒ 不足以 GO"
                  % (de, plo, t5_de, "✓" if mono else "✗"))

    print("\n[判定] %s —— %s" % (verdict, detail))
    print("⚠️ 样本期 2025-10 ~ 2026-07（10 个月，defensive 为主）⇒ 强市况依赖，不可外推")
    print("⚠️ 上游 youzi_icon 自 2026-07-29 恒 null ⇒ 一次性回溯，不进月度复检")
    if args.json:
        emit(verdict, len(events), detail)


if __name__ == "__main__":
    main()
