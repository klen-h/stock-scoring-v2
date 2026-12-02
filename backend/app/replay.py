# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】历史回放推演 —— 用**已落库的真实信号**主动暴露缺陷（闭环第 1 步）
================================================================================
2026-12-02 立项（用户：系统性压力测试与推演）。

【定位（与已有回测的区别）】
  · `backtest/`     验证**策略规则**的历史收益
  · `edge_verify`   复核**预登记结论**是否仍成立
  · **本文件**      回放**信号产生当刻**的口径，检验「判定逻辑本身」有没有系统性缺陷
                    —— 推演发现 → `defect_registry.register()` 登记 → 修复 → close_loop

【口径（刻意选择，不是妥协）】
  · 指标 = 信号价 → **信号日收盘** 的收益（正 = 信号方向延续到收盘）。
    分钟K线实测不可用（`get_kline(period='1min')` 返回 0 根），日K是唯一可靠基准。
  · ⚠️ 样本量必须显式标注：watch_signal_log 2026-11-30 起才有数据（3 天 / 29 条），
    结论标注「初步」—— 框架的价值在于**样本随运行自动积累**，下周同一函数重跑即扩样。

【第一轮三个推演器】
  ① opening_window ：09:25-09:35 的"开盘窗口"信号（集合竞价撮合价/刚开盘跳动）
  ② limit_identity ：涨停日突破（resistance=昨收 ⇒ 突破是恒等式，12-02 已修，量化历史影响）
  ③ weak_breakout  ：0.3%~1% 的阈值边缘突破（BREAK_PCT 刚过线就推，是否有信息量）
================================================================================
"""
import json
import time
from collections import defaultdict
from typing import Dict, List

from app.database import db
from app import tencent
from app import defect_registry

_T_LOG = "watch_signal_log"


# ── 基础：信号 → 日K 的回放数据 ──────────────────────────────────────────────

def _day_bars(code: str) -> Dict[str, float]:
    """{date: close}（日K，走 tencent 缓存）。"""
    try:
        ks = tencent.get_kline(str(code), period="day", count=20) or []
        return {str(k.get("date") or "")[:10]: float(k.get("close"))
                for k in ks if k.get("date") and k.get("close")}
    except Exception as e:
        print(f"[replay] kline failed {code}: {str(e)[:60]}")            # ASCII（铁律⑥）
        return {}


def _load_signals(kind: str = "breakout") -> List[Dict]:
    """取全部某类信号（date/code/price/pushed_at）。"""
    try:
        return db.fetch(
            f"SELECT date, code, kind, price, detail, pushed_at FROM {_T_LOG} "
            f"WHERE kind=%s ORDER BY date, pushed_at", (kind,)) or []
    except Exception as e:
        print(f"[replay] load signals failed: {str(e)[:60]}")            # ASCII（铁律⑥）
        return []


def _replay(kind: str = "breakout") -> Dict:
    """回放全部突破信号：每条补上「信号日收盘」「是否涨停日」「推送时刻」。"""
    sigs = _load_signals(kind)
    bars_cache: Dict[str, Dict[str, float]] = {}
    rows = []
    for s in sigs:
        code = str(s.get("code"))
        d = str(s.get("date"))[:10]
        hhmm = str(s.get("pushed_at") or "")[11:16]
        price = float(s.get("price") or 0)
        if code not in bars_cache:
            bars_cache[code] = _day_bars(code)
        bars = bars_cache[code]
        close = bars.get(d)
        dates = sorted(bars.keys())
        prev_close = None
        try:
            i = dates.index(d)
            if i > 0:
                prev_close = bars[dates[i - 1]]
        except ValueError:
            pass
        ret = (close / price - 1) * 100 if (close and price) else None
        is_limit = bool(close and prev_close and close >= prev_close * 1.095)
        rows.append({"code": code, "date": d, "hhmm": hhmm, "price": price,
                     "day_close": close, "prev_close": prev_close,
                     "ret_pct": round(ret, 2) if ret is not None else None,
                     "is_limit_day": is_limit})
    return {"n": len(rows), "rows": rows}


def _avg(xs: List[float]) -> float:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


# ── 推演 ①：开盘窗口（09:25-09:35）──────────────────────────────────────────

def replay_opening_window() -> Dict:
    """开盘窗口信号 vs 盘中信号：当日收盘延续率对比。

    背景：12-02 实测 4 条 09:25 信号 —— `_AUCTION_END_HHMM=925` 恰好放行
    09:25-09:30（撮合完成、连续竞价未开的**静态开盘价**窗口）。
    此时「突破昨收」= 跳空高开，不是盘中行为 —— 用户 11-30 反馈的同源问题。
    """
    r = _replay("breakout")
    rows = [x for x in r["rows"] if x["ret_pct"] is not None]
    opening = [x for x in rows if x["hhmm"] < "09:35"]
    intraday = [x for x in rows if x["hhmm"] >= "09:35"]
    res = {
        "n_total": len(rows),
        "opening": {"n": len(opening),
                    "avg_ret": _avg([x["ret_pct"] for x in opening]),
                    "win_rate": round(100 * sum(1 for x in opening
                                                if x["ret_pct"] > 0) / len(opening), 1)
                    if opening else None},
        "intraday": {"n": len(intraday),
                     "avg_ret": _avg([x["ret_pct"] for x in intraday]),
                     "win_rate": round(100 * sum(1 for x in intraday
                                                 if x["ret_pct"] > 0) / len(intraday), 1)
                     if intraday else None},
        "sample_note": "watch_signal_log 自 11-30 起记录（3 天），结论为初步",
    }
    return res


# ── 推演 ②：涨停恒等式（12-02 已修，量化历史影响）────────────────────────────

def replay_limit_identity() -> Dict:
    """涨停日的突破信号：旧口径会推、新口径（12-02 修复）不推 —— 量化误报代价。

    判定：信号日收盘 ≥ 昨收 × 1.095（近似涨停；分位舍入与 20cm 板宽容差）。
    """
    r = _replay("breakout")
    rows = [x for x in r["rows"] if x["ret_pct"] is not None]
    limit_rows = [x for x in rows if x["is_limit_day"]]
    res = {
        "n_total": len(rows),
        "n_limit": len(limit_rows),
        "pct": round(100 * len(limit_rows) / len(rows), 1) if rows else None,
        "limit_detail": [{"code": x["code"], "date": x["date"],
                          "ret": x["ret_pct"]} for x in limit_rows],
        "fixed": "2026-12-02 watch_radar.scan_once 已修（涨停不判突破）",
        "sample_note": "同上，初步样本",
    }
    return res


# ── 推演 ③：阈值边缘的弱突破（0.3%~1%）──────────────────────────────────────

def replay_weak_breakout() -> Dict:
    """BREAK_PCT=0.3% 刚过线就推 —— 边缘突破 vs 强突破的信息量对比。"""
    r = _replay("breakout")
    rows = []
    for x in r["rows"]:
        if x["ret_pct"] is None or not x["prev_close"]:
            continue
        amp = (x["price"] / x["prev_close"] - 1) * 100
        x = dict(x, amp=round(amp, 2))
        rows.append(x)
    weak = [x for x in rows if 0.3 <= x["amp"] < 1.0]
    strong = [x for x in rows if x["amp"] >= 2.0]
    res = {
        "n_total": len(rows),
        "weak": {"n": len(weak), "avg_ret": _avg([x["ret_pct"] for x in weak]),
                 "win_rate": round(100 * sum(1 for x in weak
                                             if x["ret_pct"] > 0) / len(weak), 1)
                 if weak else None},
        "strong": {"n": len(strong), "avg_ret": _avg([x["ret_pct"] for x in strong]),
                   "win_rate": round(100 * sum(1 for x in strong
                                               if x["ret_pct"] > 0) / len(strong), 1)
                   if strong else None},
        "sample_note": "同上，初步样本",
    }
    return res


# ── 回灌口径推演（★ 2026-12-02：样本 32 → 9948，见 signal_backfill.py）──────
#   ⚠️ 口径与实时样本**不同**：信号价 = 当日收盘 ⇒ 收益只能看**次日延续**。
#   所以这些推演器回答的是「信号次日有没有延续」，不是「推送后到收盘还有多少」。

def _bucket_sql(where: str) -> Dict:
    """按涨幅分档统计次日延续（breakout）。"""
    try:
        rows = db.fetch(f"""
            SELECT CASE
                     WHEN close/prev_close-1 < 0.01 THEN 'weak_0.3_1'
                     WHEN close/prev_close-1 < 0.02 THEN 'mid_1_2'
                     ELSE 'strong_2plus' END AS bucket,
                   COUNT(1) n,
                   ROUND(AVG(ret_n1)::numeric, 2) avg1,
                   ROUND(AVG(CASE WHEN ret_n1 > 0 THEN 1.0 ELSE 0 END)::numeric * 100, 1) win1
            FROM signal_backfill
            WHERE kind='breakout' AND prev_close > 0 AND ret_n1 IS NOT NULL {where}
            GROUP BY 1 ORDER BY 1
        """) or []
        return {str(r["bucket"]): {"n": r["n"], "avg_n1": float(r["avg1"] or 0),
                                   "win_n1": float(r["win1"] or 0)} for r in rows}
    except Exception as e:
        print(f"[replay] bucket sql failed: {str(e)[:70]}")               # ASCII（铁律⑥）
        return {}


def replay_backfill_weak() -> Dict:
    """回灌：弱突破（0.3~1%）vs 中（1~2%）vs 强（≥2%）的**次日**延续。"""
    b = _bucket_sql("")
    return {"buckets": b,
            "note": ("回灌样本（信号价=收盘价）⇒ 收益=次日延续；"
                     "与实时样本的当日剩余收益口径不同，不可混算")}


def replay_backfill_limit() -> Dict:
    """回灌：涨停日「突破昨收」的次日表现 —— 量化旧口径误报的代价。

    旧口径：涨停日 close ≥ 昨收×1.1 ⇒ 必然判 breakout（恒等式）。
    新口径（12-02 修）：涨停日不判 breakout。
    ⇒ 剔除这批信号的**代价/收益**就是本推演的答案。
    """
    try:
        row = db.fetch_one("""
            SELECT COUNT(1) n,
                   ROUND(AVG(ret_n1)::numeric, 2) avg1,
                   ROUND(AVG(ret_n3)::numeric, 2) avg3,
                   ROUND(AVG(CASE WHEN ret_n1 > 0 THEN 1.0 ELSE 0 END)::numeric * 100, 1) win1
            FROM signal_backfill WHERE kind='limit_up_day' AND ret_n1 IS NOT NULL
        """) or {}
        base = db.fetch_one("""
            SELECT COUNT(1) n,
                   ROUND(AVG(ret_n1)::numeric, 2) avg1,
                   ROUND(AVG(CASE WHEN ret_n1 > 0 THEN 1.0 ELSE 0 END)::numeric * 100, 1) win1
            FROM signal_backfill WHERE kind='breakout' AND ret_n1 IS NOT NULL
        """) or {}
        n_lim = int(row.get("n") or 0)
        n_bk = int(base.get("n") or 0)
        return {
            "limit_up_day": {"n": n_lim, "avg_n1": float(row.get("avg1") or 0),
                             "avg_n3": float(row.get("avg3") or 0),
                             "win_n1": float(row.get("win1") or 0)},
            "breakout_new": {"n": n_bk, "avg_n1": float(base.get("avg1") or 0),
                             "win_n1": float(base.get("win1") or 0)},
            "old_scope_n": n_lim + n_bk,
            "limit_share_pct": (round(100 * n_lim / (n_lim + n_bk), 2)
                                if (n_lim + n_bk) else None),
        }
    except Exception as e:
        print(f"[replay] backfill limit failed: {str(e)[:70]}")           # ASCII（铁律⑥）
        return {}


def replay_backfill_summary() -> Dict:
    """回灌总览（样本量 + 窗口 + 口径提醒）。"""
    from app import signal_backfill as _sb
    return _sb.stats()


# ── 第一轮总入口：推演 → 登记 → 报告 ────────────────────────────────────────

def run_first_round() -> Dict:
    """跑三个推演器并把发现登记进 defect_registry（幂等，可反复重跑扩样）。"""
    report = {}

    # ① 开盘窗口
    a = replay_opening_window()
    report["opening_window"] = a
    op, itr = a["opening"], a["intraday"]
    # 登记判据：开盘窗口有信号、且收盘延续率明显低于盘中（差 ≥10pt）⇒ 缺陷成立
    if op["n"] > 0 and op["win_rate"] is not None and (itr["win_rate"] is not None):
        if (itr["win_rate"] - op["win_rate"]) >= 10:
            defect_registry.register(
                module="watch_radar",
                title="09:25-09:30 静态开盘价窗口仍判突破（集合竞价边界差 5 分钟）",
                repro=(f"watch_signal_log 中 {op['n']} 条 09:25-09:35 推送的 breakout："
                       f"当日收盘延续率 {op['win_rate']}% vs 盘中 {itr['win_rate']}%"),
                impact="开盘跳空被当『突破』推送 ⇒ 用户在最高点接到信号（11-30 用户反馈同源）",
                severity=4, frequency=5,
                repro_key="watch_radar/auction_end_0925",
                evidence=a)

    # ② 涨停恒等式（已修，登记并记录历史影响 —— 留给 close_loop 补 delta）
    b = replay_limit_identity()
    report["limit_identity"] = b
    if b["n_limit"] > 0:
        defect_registry.register(
            module="watch_radar",
            title="涨停日『突破昨收』是恒等式（resistance=昨收 ⇒ price=昨收×1.1）",
            repro=(f"历史 breakout 中 {b['n_limit']}/{b['n_total']}（{b['pct']}%）"
                   f"发生在涨停日：{json.dumps(b['limit_detail'], ensure_ascii=False)}"),
            impact="连板票天天收到『突破』推送，误把封板读成新信号（002164 连 4 板实例）",
            severity=4, frequency=4,
            repro_key="watch_radar/limit_identity",
            evidence=b, win_before=None)
        # 已于 2026-12-02 修复：把状态推进到 fixed（等下一轮推演验证后 close_loop）
        row = db.fetch_one("SELECT id FROM defect_registry WHERE repro_key=%s",
                           ("watch_radar/limit_identity",))
        if row:
            defect_registry.update(row["id"], status="fixed",
                                   fixed_at="2026-12-02")

    # ③ 弱突破
    c = replay_weak_breakout()
    report["weak_breakout"] = c
    w, s = c["weak"], c["strong"]
    if w["n"] > 0 and w["win_rate"] is not None and (s["win_rate"] is not None):
        if (s["win_rate"] - w["win_rate"]) >= 15:
            defect_registry.register(
                module="watch_radar",
                title="0.3%~1% 边缘突破信息量不足（BREAK_PCT 刚过线即推）",
                repro=(f"弱突破（0.3~1%）{w['n']} 条收盘延续率 {w['win_rate']}% "
                       f"vs 强突破（≥2%）{s['n']} 条 {s['win_rate']}%"),
                impact="低质信号稀释注意力；但阈值调整属『造闸门』，需先积累样本",
                severity=3, frequency=4,
                repro_key="watch_radar/weak_breakout_pct",
                evidence=c)

    # ④ 回灌口径（★ 2026-12-02：样本 32 → 9948，结论从"初步"升级为"可支撑决策"）
    #   ⚠️ 回灌收益 = **次日延续**（信号价=收盘价），与实时样本的当日剩余收益不同源。
    try:
        d = replay_backfill_weak()
        report["backfill_weak"] = d
        bk = d.get("buckets") or {}
        w, s = bk.get("weak_0.3_1"), bk.get("strong_2plus")
        if w and s:
            # 三档几乎相同（-0.31/-0.28/-0.31）⇒ **突破幅度没有预测力**。
            # 原假设「弱突破无信息量、强突破有」被双向否定。
            if abs(w["avg_n1"] - s["avg_n1"]) < 0.3 and abs(w["win_n1"] - s["win_n1"]) < 5:
                defect_registry.register(
                    module="watch_radar",
                    title="突破幅度（0.3%~2%+）对次日延续无区分度",
                    repro=(f"回灌 {w['n']+s['n']} 条 breakout：弱(0.3~1%) 次日 {w['avg_n1']}%/"
                           f"胜率 {w['win_n1']}%；强(≥2%) {s['avg_n1']}%/胜率 {s['win_n1']}%"),
                    impact="按幅度筛信号无效；但也不能据此调阈值（属造闸门）——需换维度（量能/位置）",
                    severity=3, frequency=5,
                    repro_key="watch_radar/breakout_amplitude_useless",
                    evidence=d)

        e = replay_backfill_limit()
        report["backfill_limit"] = e
        lu, nb = e.get("limit_up_day") or {}, e.get("breakout_new") or {}
        if lu.get("n") and nb.get("n"):
            # ★★★ 本轮最重要的发现：**涨停日是全样本里最好的信号**，
            #   而 12-02 的修复把它整条剔除了 ⇒ 语义修正正确，但**丢掉了最有价值的信号**。
            if (lu["avg_n1"] - nb["avg_n1"]) >= 1.0:
                defect_registry.register(
                    module="watch_radar",
                    title="12-02「涨停不判突破」修得过火：涨停日才是最强信号，不该整条丢弃",
                    repro=(f"回灌涨停日 {lu['n']} 条：次日 {lu['avg_n1']}%/T+3 {lu['avg_n3']}%/"
                           f"胜率 {lu['win_n1']}%；普通突破 {nb['n']} 条：次日 {nb['avg_n1']}%/"
                           f"胜率 {nb['win_n1']}%"),
                    impact=(f"剔除后次日均值 {nb['avg_n1']}（比涨停日低 "
                            f"{lu['avg_n1']-nb['avg_n1']:+.2f}pt）⇒ 语义对了但信号变弱。"
                            f"正解：涨停不叫『突破』，但应**单独推 kind=limit_up 信号**"),
                    severity=4, frequency=3,
                    repro_key="watch_radar/limit_up_signal_lost",
                    evidence=e)
            # ★ 系统级：breakout 整体负期望（次日 -0.30% / 胜率 43.9%）
            if nb["avg_n1"] < 0 and nb["win_n1"] < 48:
                defect_registry.register(
                    module="watch_radar",
                    title="breakout 信号整体为负期望（次日 -0.30%、胜率 43.9%）",
                    repro=(f"回灌 {nb['n']} 条 breakout：次日均值 {nb['avg_n1']}%、"
                           f"胜率 {nb['win_n1']}%（<50% = 抛硬币以下）"),
                    impact=("『收盘涨过昨收 0.3%』等价于『今天涨了』⇒ 无 alpha。"
                            "⚠️ 含存活偏差（股池=当前关注池），不能外推全市场；"
                            "但足以说明：**当日推送的『突破』不应被当成买入依据**"),
                    severity=5, frequency=5,
                    repro_key="watch_radar/breakout_negative_expectancy",
                    evidence={"breakout_new": nb, "buckets": bk})
    except Exception as ex:
        print(f"[replay] backfill replay failed: {str(ex)[:80]}")         # ASCII（铁律⑥）

    report["registry_summary"] = defect_registry.summary()
    return report
