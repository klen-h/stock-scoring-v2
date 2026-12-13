# -*- coding: utf-8 -*-
"""
================================================================================
「题材阶段」预测力检验（判据冻结于 `PLAN_TOPIC_STAGE_EDGE.md` v1.0）
================================================================================
【假设】启动/主升（emerging+leading）的题材，T+5 超额高于高位/退潮（crowded+fading）。

【为什么合并而不是逐档】实测四档极不均：emerging 只有 16 个观测。
  逐档比较没统计效力，且"跑完挑最好的档"是事后选择 ⇒ 判据跑前就把档合并好。

【分档】原样重建 `topic_rotation.stage()` 规则（不另写一套）：
  accel = sum_rate(5) − sum_rate(20)/4
  rank_change = 前一交易日 rank − 当日 rank
  fading  : rank_change ≤ −10 或 (accel ≤ −5 且 rank>30)
  emerging: is_new ∧ accel>0 ∧ rank≤30
  leading : rank≤10 ∧ accel>0 ∧ ¬is_new
  crowded : rank≤10 ∧ accel≤0

【判据（冻结）】
  GO   ：A−B 的 T+5 超额差 ≥ +1.0pp ∧ 按日聚类 P ≤ 0.05
  KILL ：A−B ≤ 0 且 95% 上界 ≤ +0.3pp
  PARTIAL：其余（含 0.02<P≤0.05，因题材内自相关使 P 偏乐观）
  INSUFFICIENT：A<100 或 B<100

【跑法】python scripts/topic_stage_edge_check.py [--json] [--gate-only]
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

HOLD = 5
BOOT_N = 10000
BOOT_SEED = 20261213
GO_DIFF = 1.0
GO_P = 0.05
STRICT_P = 0.02        # 自相关使 P 偏乐观 ⇒ 边缘按不显著
KILL_UPPER = 0.3
MIN_GROUP = 100
PT = 17                # 题材（与 stage() 默认一致）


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


def build_dataset(plate_type=17):
    """返回 (obs, meta)。obs=[{date, plate, stage, ret}]，ret=T+HOLD 累计超额。

    ★ 收益源按 plate_type 分支（这是 v1.0 不可检验的根因所在）：
      · 17 题材：只能取 `topic_rotation.n_days=1`，而它**每天只记前 100 名**
        ⇒ 中途掉榜即消失 ⇒ **生存偏差**（v1.0 因此判 INSUFFICIENT）；
      · 14 行业：取 `plate_daily_zz.change_pct`，**每天 104 个行业全覆盖**
        ⇒ 无生存偏差（v2.0 用它）。
    """
    from app.database import db
    r5 = db.fetch("SELECT date, plate_name, rank, sum_rate, is_new FROM topic_rotation "
                  "WHERE plate_type=%s AND n_days=5", (plate_type,)) or []
    r20 = db.fetch("SELECT date, plate_name, sum_rate FROM topic_rotation "
                   "WHERE plate_type=%s AND n_days=20", (plate_type,)) or []

    days = sorted({str(r.get("date"))[:10] for r in r5 if r.get("date")})
    cur = defaultdict(dict)
    for r in r5:
        d = dict(r)
        cur[str(d["date"])[:10]][str(d["plate_name"])] = d
    lng = defaultdict(dict)
    for r in r20:
        d = dict(r)
        v = _f(d.get("sum_rate"))
        if v is not None:
            lng[str(d["date"])[:10]][str(d["plate_name"])] = v

    daily = defaultdict(dict)
    if plate_type == 14:
        rows = db.fetch("SELECT date, name, change_pct FROM plate_daily_zz "
                        "WHERE kind='industry' AND change_pct IS NOT NULL") or []
        for r in rows:
            d = dict(r)
            v = _f(d.get("change_pct"))
            if v is not None:
                daily[str(d["date"])[:10]][str(d.get("name"))] = v
    else:
        rows = db.fetch("SELECT date, plate_name, sum_rate FROM topic_rotation "
                        "WHERE plate_type=%s AND n_days=1", (plate_type,)) or []
        for r in rows:
            d = dict(r)
            v = _f(d.get("sum_rate"))
            if v is not None:
                daily[str(d["date"])[:10]][str(d.get("plate_name"))] = v

    def _stage(rank, is_new, srate, lv, rc):
        accel = None if (srate is None or lv is None) else srate - lv / 4.0
        if rc is not None and rc <= -10:
            return "fading"
        if accel is not None and accel <= -5 and rank > 30:
            return "fading"
        if accel is None:
            return None
        if is_new and accel > 0 and rank <= 30:
            return "emerging"
        if rank <= 10 and accel > 0 and not is_new:
            return "leading"
        if rank <= 10 and accel <= 0:
            return "crowded"
        return None

    per_day = defaultdict(list)          # date -> [(plate, stage)]
    obs = []
    for i, d in enumerate(days):
        j = i + HOLD
        if j >= len(days):
            break
        prev = days[i - 1] if i > 0 else None
        pv = cur.get(prev) or {}
        fwd = days[i + 1:j + 1]
        for nm, r in cur[d].items():
            rank = int(r.get("rank") or 999)
            srate = _f(r.get("sum_rate"))
            lv = (lng.get(d) or {}).get(nm)
            p = pv.get(nm)
            rc = None if not p else int(p.get("rank") or 0) - rank
            st = _stage(rank, bool(r.get("is_new")), srate, lv, rc)
            if not st:
                continue
            per_day[d].append((nm, st))
            mine, base, ok = [], [], True
            for fd in fwd:
                m = daily.get(fd) or {}
                v = m.get(nm)
                vals = [x for x in m.values() if x is not None]
                if v is None or not vals:
                    ok = False
                    break
                mine.append(v)
                base.append(sum(vals) / len(vals))
            if not ok:
                continue
            obs.append({"date": d, "plate": nm, "stage": st,
                        "ret": sum(mine) - sum(base)})
    return obs, {"days": len(days), "universes": len(cur.get(days[-1], {}))}


def _boot_diff(a, b, rnd, n=BOOT_N):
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
    print(json.dumps({"script": "topic_stage_edge_check", "verdict": verdict,
                      "n": n, "need": MIN_GROUP, "unit": "A组观测",
                      "detail": detail}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--gate-only", action="store_true")
    ap.add_argument("--plate-type", type=int, default=17,
                    help="17=题材（v1.0，有生存偏差）｜14=行业（v2.0，plate_daily_zz 全覆盖）")
    args = ap.parse_args()

    obs, meta = build_dataset(args.plate_type)
    print("=" * 78)
    print("「%s阶段」预测力检验（plate_type=%d）"
          % ("行业" if args.plate_type == 14 else "题材", args.plate_type))
    print("=" * 78)
    print("交易日 %d ｜ 标的 %d ｜ 已归类观测 %d"
          % (meta["days"], meta["universes"], len(obs)))

    by = defaultdict(list)
    days_by = defaultdict(set)
    for o in obs:
        by[o["stage"]].append(o["ret"])
        days_by[o["stage"]].add(o["date"])
    print("\n四档（描述性，emerging 样本极薄）:")
    for k in ("emerging", "leading", "crowded", "fading"):
        vs = by.get(k) or []
        # ★ gate-only 只允许看**样本量**，不许看任何收益数字（预登记纪律）
        tail = "（gate-only 不显示收益）" if args.gate_only else ("超额 %+.3fpp" % _mean(vs))
        print("  %-9s n=%-5d 日=%-3d %s"
              % (k, len(vs), len(days_by.get(k, ())), tail))

    A = [o for o in obs if o["stage"] in ("emerging", "leading")]
    B = [o for o in obs if o["stage"] in ("crowded", "fading")]
    print("\n合并组：A(启动+主升) n=%d / %d 日 ｜ B(高位+退潮) n=%d / %d 日"
          % (len(A), len({o["date"] for o in A}),
             len(B), len({o["date"] for o in B})))
    print("样本闸：A %d/%d ｜ B %d/%d" % (len(A), MIN_GROUP, len(B), MIN_GROUP))
    if len(A) < MIN_GROUP or len(B) < MIN_GROUP:
        print("\n[闸门] ⇒ INSUFFICIENT（不打任何收益数字）")
        emit("INSUFFICIENT", len(A), "A或B组样本不足")
        return
    if args.gate_only:
        print("\n[gate-only] 闸门通过，未计算任何收益数字")
        return

    rnd = random.Random(BOOT_SEED)
    a, b = defaultdict(list), defaultdict(list)
    for o in A:
        a[o["date"]].append(o["ret"])
    for o in B:
        b[o["date"]].append(o["ret"])
    diff, pv, lo, hi = _boot_diff(a, b, rnd)
    ma = _mean([v for k in a for v in a[k]])
    mb = _mean([v for k in b for v in b[k]])
    print("\nA %+.3fpp vs B %+.3fpp ｜ 差 %+.3fpp ｜ P(差≤0)=%.4f ｜ 95%%CI %+.3f ~ %+.3f"
          % (ma, mb, diff, pv, lo, hi))

    print("\n判据：差 %+.3fpp (需 ≥%.1f) ｜ P=%.4f (需 ≤%.2f，且 <%.2f 才按显著处理)"
          % (diff, GO_DIFF, pv, GO_P, STRICT_P))
    if diff >= GO_DIFF and pv <= STRICT_P:
        v = "PASS"
        d = "A−B %+.2fpp、P=%.4f ⇒ GO（仍不进决策链，需前瞻复现）" % (diff, pv)
    elif diff <= 0 and hi <= KILL_UPPER:
        v = "FAIL"
        d = "A−B %+.2fpp、95%%上界 %+.2fpp ⇒ KILL（阶段无增量）" % (diff, hi)
    else:
        v = "PARTIAL"
        d = "A−B %+.2fpp、P=%.4f ⇒ 不足以 GO" % (diff, pv)
        if pv <= GO_P:
            d += "（P 过 0.05 但未过自相关收紧线 %.2f）" % STRICT_P
    print("\n[判定] %s —— %s" % (v, d))
    print("⚠️ 同题材连续多日同档 ⇒ 题材内自相关未完全消除，P 值偏乐观；边缘按不显著")
    print("⚠️ emerging 仅 %d 个观测，任何「启动信号有效」都须先过样本闸" % len(by.get("emerging") or []))
    if args.json:
        emit(v, len(A), d)


if __name__ == "__main__":
    main()
