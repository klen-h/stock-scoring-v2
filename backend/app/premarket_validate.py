# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】检验盘前研判的 `score` 到底有没有预测力 —— 没有就删掉它
================================================================================
2026-12-02 立项（用户：让 score 更硬；如果没有预测力，就该把 bias 删掉只留事实层）。

【为什么必须做这一步】
  `premarket_brief._verdict()` 的 `score` 是**我拍的权重**（A50=3、纳指期货=2…），
  页面上也写了「规则加权，未回测校准」。但**没被检验的指标比没有指标更糟**：
  它看起来像个结论，实际可能是噪声，而用户无从分辨。
  项目红线「不造未经检验的闸门」同样适用于**展示层结论**。

【方法（先声明判据，避免事后找解释）】
  · 样本：`macro_history` 每日 **09:10 盘前快照**（每日最早一条）× 当日沪深300 涨跌
  · 预测目标：**当日**涨跌（盘前研判说的是"今天会怎样"，不是明天）
  · 指标 1：Spearman 秩相关（IC）—— |IC| < 0.05 视为无预测力
  · 指标 2：分组胜率 —— 因子为正的日子，当日上涨概率；差 < 10pt 视为无实用价值
  · 判据（**预登记**）：
        两项**都**不达标 ⇒ `score` 无预测力 ⇒ 应从 UI 移除（只留事实层）
        仅一项达标     ⇒ 降级为"参考"，不称"倾向"
        两项都达标     ⇒ 可保留，但仍需扩样复核

【口径诚实说明】
  · `macro_history` 覆盖 2026-09-18 起（约 50 个交易日）⇒ 样本小，结论标注「初步」
  · `data_json[k].change` 是该品种**当日涨跌**；09:10 取到的近似"隔夜+盘前"，
    与 `get_overnight_change`（自昨收快照以来）略有差异，方向一致
  · `nikkei/kospi` 在历史快照里多为 None ⇒ 本检验**不覆盖**日韩（如实标注）
================================================================================
"""
import json
import math
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

from app.database import db

_BJ = timezone(timedelta(hours=8))
_IDX = "000300"          # 沪深300（INDEX_MAP: sh000300）


# ── 取数 ────────────────────────────────────────────────────────────────────

def _premarket_panels(limit_days: int = 120) -> List[Tuple[str, Dict]]:
    """每日**最早**一条快照（09:10 盘前）→ [(date, data)]，按日期升序。"""
    try:
        rows = db.fetch("""
            SELECT DISTINCT ON (LEFT(time, 10)) LEFT(time, 10) AS d, time, data_json
            FROM macro_history
            ORDER BY LEFT(time, 10), time
        """) or []
    except Exception as e:
        print(f"[premarket-validate] panels failed: {str(e)[:80]}")       # ASCII（铁律⑥）
        return []
    out = []
    for r in rows[-limit_days:]:
        try:
            out.append((str(r["d"]), json.loads(r.get("data_json") or "{}")))
        except Exception:
            continue
    return out


def _index_returns(code: str = _IDX, days: int = 160) -> Dict[str, float]:
    """{date: 当日涨跌%}（指数日K自算）。"""
    try:
        from app import tencent
        ks = tencent.get_kline(code, period="day", count=days) or []
    except Exception as e:
        print(f"[premarket-validate] kline failed: {str(e)[:70]}")        # ASCII（铁律⑥）
        return {}
    out, prev = {}, None
    for k in ks:
        d = str(k.get("date") or "")[:10]
        try:
            c = float(k.get("close"))
        except (TypeError, ValueError):
            continue
        if prev and prev > 0:
            out[d] = (c / prev - 1) * 100
        prev = c
    return out


# ── 统计工具 ────────────────────────────────────────────────────────────────

def _spearman(xs: List[float], ys: List[float]) -> Optional[float]:
    """秩相关系数（手算，不引 scipy）。"""
    n = len(xs)
    if n < 5:
        return None

    def rank(v):
        order = sorted(range(n), key=lambda i: v[i])
        rk = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1
            for k in range(i, j + 1):
                rk[order[k]] = avg
            i = j + 1
        return rk

    rx, ry = rank(xs), rank(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def _group(xs: List[float], ys: List[float], name: str,
           thr: float = 0.0) -> Dict:
    """按因子符号分组，看当日涨跌的均值与胜率。"""
    pos = [y for x, y in zip(xs, ys) if x > thr]
    neg = [y for x, y in zip(xs, ys) if x < -thr]
    flat = [y for x, y in zip(xs, ys) if abs(x) <= thr]

    def pack(a):
        if not a:
            return {"n": 0}
        return {"n": len(a), "avg": round(sum(a) / len(a), 2),
                "win": round(100 * sum(1 for v in a if v > 0) / len(a), 1)}

    p, ng = pack(pos), pack(neg)
    diff = (round(p.get("win", 0) - ng.get("win", 0), 1)
            if p.get("n") and ng.get("n") else None)
    return {"factor": name, "positive": p, "negative": ng,
            "flat": pack(flat), "win_diff_pt": diff,
            "ic": (round(_spearman(xs, ys), 3) if len(xs) >= 8 else None)}


# ── 主检验 ──────────────────────────────────────────────────────────────────

def run(days: int = 120) -> Dict:
    """检验 score 及单因子的预测力。"""
    panels = _premarket_panels(days)
    rets = _index_returns(days=days + 60)
    if not panels or not rets:
        return {"ok": False, "error": "样本不足（macro_history 或指数日K为空）"}

    # 逐日提取因子 + 重建 score（**用与 premarket_brief 相同的权重与死区**）
    # ⚠️ 只用 `macro_history.data_json` 里**确实存在**的 key ——
    #   实测快照 keys 为 a50/brent/dxy/gold/hstech/lme_copper/nasdaq/
    #   us_dji/us_ixic/us_spx/usdcnh/vix/wti…，**没有费半(sox)** ⇒ 不进权重。
    W = {"a50": 3.0, "nasdaq": 2.0, "hstech": 1.0}
    DEAD = 0.15
    series: Dict[str, List[Tuple[str, float, float]]] = {}
    score_pts: List[Tuple[str, float, float]] = []      # (date, score, ret)

    for d, data in panels:
        ret = rets.get(d)
        if ret is None:
            continue

        def chg(k):
            v = (data.get(k) or {})
            try:
                return float(v.get("change"))
            except (TypeError, ValueError):
                return None

        vals = {k: chg(k) for k in ("a50", "nasdaq", "hstech",
                                    "us_ixic", "us_dji", "us_spx", "vix")}
        for k, v in vals.items():
            if v is not None:
                series.setdefault(k, []).append((d, v, ret))

        # 重建 score（缺失因子跳过，与 build 一致）
        s = 0.0
        for k, w in W.items():
            v = vals.get(k)
            if v is None or abs(v) < DEAD:
                continue
            s += (1 if v > 0 else -1) * w
        score_pts.append((d, s, ret))

    factors = {}
    for k, pts in series.items():
        xs = [p[1] for p in pts]
        ys = [p[2] for p in pts]
        factors[k] = _group(xs, ys, k, thr=(0.0 if k == "vix" else DEAD))

    sc = _group([p[1] for p in score_pts], [p[2] for p in score_pts],
                "score", thr=0.0)

    # ★★★ 稳健性检验（**结果太好时必须先怀疑自己**）
    #   实测 IC=0.42 / 胜率差 57pt —— 对日频预测来说高得反常，必须排除三种可能：
    #     ① 前视偏差：09:10 快照的 change 是否已包含当日 A 股涨跌
    #     ② 单边行情：样本期若有强趋势，隔夜外盘与 A 股自然同向
    #     ③ 少数极端日主导：几根大阳/大阴撑起了全部相关性
    robust: Dict = {}
    score_pts.sort(key=lambda p: p[0])

    # ② 分半检验
    half = len(score_pts) // 2
    if half >= 8:
        h1 = _group([p[1] for p in score_pts[:half]], [p[2] for p in score_pts[:half]],
                    "front", thr=0.0)
        h2 = _group([p[1] for p in score_pts[half:]], [p[2] for p in score_pts[half:]],
                    "back", thr=0.0)
        robust["split_half"] = {
            "front": {"ic": h1.get("ic"), "win_diff": h1.get("win_diff_pt"),
                      "span": [score_pts[0][0], score_pts[half - 1][0]]},
            "back": {"ic": h2.get("ic"), "win_diff": h2.get("win_diff_pt"),
                     "span": [score_pts[half][0], score_pts[-1][0]]},
            "consistent": bool(h1.get("ic") is not None and h2.get("ic") is not None
                               and h1["ic"] > 0.05 and h2["ic"] > 0.05),
        }

    # ③ 截尾检验：剔除 |score| 最大的 20%
    if len(score_pts) >= 20:
        cut = sorted(score_pts, key=lambda p: -abs(p[1]))[:max(1, len(score_pts) // 5)]
        cut_dates = {c[0] for c in cut}
        kept = [p for p in score_pts if p[0] not in cut_dates]
        t = _group([p[1] for p in kept], [p[2] for p in kept], "trimmed", thr=0.0)
        robust["trim_extreme"] = {"removed": len(cut), "kept": len(kept),
                                  "ic": t.get("ic"), "win_diff": t.get("win_diff_pt")}

    # ① 前视偏差探针：同一天 score 对 **次日** 涨跌的 IC。
    #   若"当日强 / 次日弱" ⇒ 它捕捉的是**开盘补涨补跌**（镜像），不是可持续预测。
    nxt = []
    ordered = sorted(rets.items())
    nxt_map = {ordered[i][0]: ordered[i + 1][1] for i in range(len(ordered) - 1)}
    for d, s, _ in score_pts:
        r2 = nxt_map.get(d)
        if r2 is not None:
            nxt.append((s, r2))
    if len(nxt) >= 10:
        t1 = _group([a for a, _ in nxt], [b for _, b in nxt], "next_day", thr=0.0)
        robust["next_day"] = {"ic": t1.get("ic"), "win_diff": t1.get("win_diff_pt"),
                              "n": len(nxt)}

    # ★ 预登记判据（见文件头），不达标就建议移除
    ok_ic = sc.get("ic") is not None and abs(sc["ic"]) >= 0.05
    ok_win = sc.get("win_diff_pt") is not None and abs(sc["win_diff_pt"]) >= 10
    if ok_ic and ok_win:
        verdict = "保留（两项指标均达标，但仍需扩样复核）"
        action = "keep"
    elif ok_ic or ok_win:
        verdict = "降级为「参考」——只有一项达标，不足以称「倾向」"
        action = "downgrade"
    else:
        verdict = "**无预测力 ⇒ 应从 UI 移除 bias，只留事实层**"
        action = "remove"

    return {
        "ok": True,
        "n_days": len(score_pts),
        "span": [panels[0][0], panels[-1][0]] if panels else [],
        "index": _IDX,
        "target": "当日沪深300 涨跌%（盘前研判预测的是『今天』）",
        "score": sc,
        "factors": factors,
        "robustness": robust,
        "criteria": {"ic_thr": 0.05, "win_diff_thr": 10,
                     "rule": "两项都不达标 ⇒ 移除 bias"},
        "verdict": verdict, "action": action,
        "caveat": ("样本仅 %d 个交易日（macro_history 自 2026-09-18 起）；"
                   "nikkei/kospi 历史快照多为空 ⇒ 未覆盖日韩" % len(score_pts)),
    }
