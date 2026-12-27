# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】建仓计划「止损宽度」影子 A/B（2026-12-27，P1 第一项）
================================================================================
【为什么先做止损宽度】
  2026-12-27 复核：65 笔已平模拟底仓中 **20 笔止损、27/65 是 T+1 就被平**，
  止损均仅持 2.2 天 ⇒ 大量「买入次日被日内噪音扫掉」。
  现行止损 = 支撑 − 0.5×ATR；本模块**只读重算**同一批历史开仓在不同止损宽度
  （0.5 / 0.75 / 1.0×ATR）下会怎样，不改任何缓存/表/生产参数。

【口径（必须与页面一起披露）】
  · 样本：`t_sim_positions` 已平仓（status='closed'）；入场价 = 实际 `cost`（触发价），
    股数 = 实际 `shares`，目标价 = 原计划 `target`（不动），
    原止损/买点取 `user_trade_plans`（缺失时用 `t_plans` 该票 `plan_date<=open_date` 的预案回退）；
  · 隐含 ATR = (买点 − 原止损) / 0.5（即现行 0.5×ATR 的反推）；
    宽度 m 的止损 = 买点 − 隐含ATR × m（m=0.5 即还原原止损）；
  · 日线路径：`backtest_prices` 的 high/low；**T+1**（只从 open_date 之后的交易日开始判）；
    · 同一根 K 线同时触止损与目标 ⇒ **保守按先触止损**（无分时数据，无法判先后）并记 `tie`；
    · 未触发的仓位按数据最后一天收盘价计浮盈（`status='open'`），不丢弃（避免只数已了结的偏差）；
  · 费用：与 `t_sim_review` 同口径 `calc_fee(cost×shares, exit×shares)`；
  · 聚类 CI：以开仓日 `open_date` 为簇（复用 `t_sim_review._cluster_ci`）；
  · 不做任何交易决策、不写库（纯只读重算）。
================================================================================
"""
from typing import Dict, List, Optional

from app.database import db

MULTS = (0.5, 0.75, 1.0)


def _mk(m: float) -> str:
    return ("%g" % float(m))


def _fee_of(cost: float, shares: float, exit_price: float) -> float:
    try:
        from app import t_trade as TT
        if cost > 0 and shares > 0 and exit_price > 0:
            return float(TT.calc_fee(cost * shares, exit_price * shares).get("total") or 0)
    except Exception as e:
        print(f"[t-stop-shadow] fee failed: {str(e)[:60]}")
    return 0.0


def _sim_one(cost: float, shares: float, stop: float, target: float,
             open_date: str, bars: List[Dict], max_bars: int = 60) -> Dict:
    """单笔在给定止损/目标下的路径模拟（只从 open_date 之后交易日开始，T+1）。"""
    rows = [b for b in (bars or []) if str(b.get("date") or "")[:10] > str(open_date)[:10]]
    rows = rows[:max_bars] if max_bars else rows
    tie = False
    for i, b in enumerate(rows):
        d = str(b.get("date"))[:10]
        op = float(b.get("open") or 0)
        hi = float(b.get("high") or 0)
        lo = float(b.get("low") or 0)
        # 跳空穿越：开盘价已在止损下方/目标上方 ⇒ 按开盘价成交（比按阈值成交更接近实盘）
        if op > 0 and op <= stop:
            ex, reason, xd = op, "stop", d
        elif op > 0 and op >= target:
            ex, reason, xd = op, "target", d
        elif lo > 0 and lo <= stop and hi > 0 and hi >= target:
            tie = True
            ex, reason, xd = stop, "stop", d
        elif lo > 0 and lo <= stop:
            ex, reason, xd = stop, "stop", d
        elif hi > 0 and hi >= target:
            ex, reason, xd = target, "target", d
        else:
            continue
        try:
            from datetime import date as _d
            hd = (_d.fromisoformat(xd) - _d.fromisoformat(str(open_date)[:10])).days
        except Exception:  # noqa: except_pass  日期异常 ⇒ 持有天数为 0，其余指标照算
            hd = 0
        fee = _fee_of(cost, shares, ex)
        net = round((ex - cost) * shares - fee, 2)
        net_pct = round(net / (cost * shares) * 100 if cost * shares > 0 else 0.0, 3)
        return {"status": "closed", "reason": reason, "exit_date": xd,
                "exit_price": round(ex, 3), "hold_days": hd, "tie": tie,
                "net_pnl": net, "net_pct": net_pct}
    # 未触及任何边界 ⇒ 按最后一天收盘计浮盈（或最后已了结时点）
    if rows:
        last = rows[-1]
        xd = str(last.get("date"))[:10]
        ex = float(last.get("close") or 0)
        try:
            from datetime import date as _d
            hd = (_d.fromisoformat(xd) - _d.fromisoformat(str(open_date)[:10])).days
        except Exception:  # noqa: except_pass  同上
            hd = 0
        fee = _fee_of(cost, shares, ex)
        net = round((ex - cost) * shares - fee, 2)
        net_pct = round(net / (cost * shares) * 100 if cost * shares > 0 else 0.0, 3)
        return {"status": "open", "reason": "open", "exit_date": xd,
                "exit_price": round(ex, 3), "hold_days": hd, "tie": False,
                "net_pnl": net, "net_pct": net_pct}
    return {"status": "open", "reason": "no_bars", "exit_date": "",
            "exit_price": 0.0, "hold_days": 0, "tie": False,
            "net_pnl": 0.0, "net_pct": 0.0}


def _variant_summary(rows: List[Dict]) -> Dict:
    """一组阴影结果汇总：已了结口径 + 含未了结浮盈口径 + 聚类 CI。"""
    from app import t_sim_review as SR
    import statistics as st
    closed = [x for x in rows if x.get("status") == "closed"]
    opened = [x for x in rows if x.get("status") == "open"]
    wins = [x for x in closed if float(x.get("net_pnl") or 0) > 0]
    avg_net = round(st.mean([float(x.get("net_pct") or 0) for x in closed]), 3) if closed else 0.0
    ci = SR._cluster_ci(closed, lambda x: x.get("net_pct") or 0) if closed else SR._cluster_ci([], lambda x: 0.0)
    net_closed = round(sum(float(x.get("net_pnl") or 0) for x in closed), 2)
    net_open = round(sum(float(x.get("net_pnl") or 0) for x in opened), 2)
    all_rows = closed + opened
    all_net_pcts = [float(x.get("net_pct") or 0) for x in all_rows]
    avg_days = round(st.mean([float(x.get("hold_days") or 0) for x in closed]), 2) if closed else 0.0
    return {
        "n": len(all_rows),
        "closed_n": len(closed),
        "open_n": len(opened),
        "win": len(wins),
        "win_rate": round(len(wins) / len(closed) * 100, 2) if closed else 0.0,
        "avg_net_pct": avg_net,
        "avg_net_pct_all": round(st.mean(all_net_pcts), 3) if all_net_pcts else 0.0,
        "net_pnl": net_closed,
        "open_mtm_pnl": net_open,
        "net_pnl_all": round(net_closed + net_open, 2),
        "target_n": sum(1 for x in closed if x.get("reason") == "target"),
        "stop_n": sum(1 for x in closed if x.get("reason") == "stop"),
        "tie_n": sum(1 for x in closed if x.get("tie")),
        "avg_hold_days": avg_days,
        "ci_net": ci,
    }


def stop_width_shadow_calc(positions: List[Dict], plan_by_id: Dict[str, Dict],
                           bars_by_code: Dict[str, List[Dict]],
                           mults=MULTS, max_bars: int = 60) -> Dict:
    """纯计算：历史已平模拟底仓在多个止损宽度下的影子结果。"""
    ms = [float(x) for x in mults]
    keys = [_mk(m) for m in ms]
    buckets: Dict[str, List[Dict]] = {k: [] for k in keys}
    actual_rows: List[Dict] = []
    items: List[Dict] = []
    skipped = 0
    for r in positions or []:
        code = str(r.get("code") or "")
        pid = str(r.get("plan_id") or "")
        p = plan_by_id.get(pid) or plan_by_id.get(code) or {}
        buy = float(p.get("buy_price") or 0)
        stop0 = float(p.get("stop_loss") or 0)
        target = float(p.get("target") or 0)
        cost = float(r.get("cost") or 0)
        shares = float(r.get("shares") or 0)
        od = str(r.get("open_date") or "")[:10]
        if (not code or cost <= 0 or shares <= 0 or target <= 0 or stop0 <= 0
                or buy <= stop0 or not od):
            skipped += 1
            continue
        atr_impl = (buy - stop0) / 0.5
        bars = bars_by_code.get(code) or []
        item = {
            "code": code, "name": str(r.get("name") or ""),
            "open_date": od, "entry": round(cost, 3), "shares": int(shares),
            "plan_buy": round(buy, 3), "plan_stop": round(stop0, 3),
            "plan_target": round(target, 3),
            "actual_reason": str(r.get("close_reason") or ""),
            "actual_net_pct": round(
                (float(r.get("pnl") or 0)
                 - _fee_of(cost, shares, float(r.get("close_price") or 0)))
                / (cost * shares) * 100, 3) if cost * shares > 0 else 0.0,
            "variants": {},
        }
        for m, k in zip(ms, keys):
            stop = round(buy - atr_impl * m, 3)
            res = _sim_one(cost, shares, stop, target, od, bars, max_bars=max_bars)
            res["stop"] = stop
            item["variants"][k] = res
            buckets[k].append({"open_date": od, "status": res["status"],
                               "reason": res["reason"], "net_pnl": res["net_pnl"],
                               "net_pct": res["net_pct"], "hold_days": res["hold_days"],
                               "tie": res["tie"]})
        # 实际基线（原表口径，用于对照影子是否失真）
        ap = float(r.get("pnl") or 0)
        acp = float(r.get("close_price") or 0)
        afee = _fee_of(cost, shares, acp)
        anet = round(ap - afee, 2)
        actual_rows.append({
            "open_date": od, "status": "closed", "reason": str(r.get("close_reason") or ""),
            "net_pnl": anet,
            "net_pct": round(anet / (cost * shares) * 100 if cost * shares > 0 else 0.0, 3),
            "hold_days": 0, "tie": False,
        })
        items.append(item)

    variants = {}
    for k in keys:
        s = _variant_summary(buckets[k])
        # transitions vs 实际出场（更宽是否救回止损 / 更窄是否误杀）
        trans: Dict[str, int] = {}
        for it in items:
            a = it["actual_reason"] or "other"
            rr = it["variants"][k]["reason"]
            if it["variants"][k]["status"] == "open":
                rr = "open"
            key = f"{a}_to_{rr}"
            trans[key] = trans.get(key, 0) + 1
        s["transitions"] = trans
        variants[k] = s
    baseline_idx = keys[0] if keys else "0.5"
    base_v = variants.get(baseline_idx) or {}
    for k in keys:
        variants[k]["delta_avg_net_pct"] = round(
            float(variants[k]["avg_net_pct"]) - float(base_v.get("avg_net_pct") or 0), 3)
        variants[k]["delta_net_pnl"] = round(
            float(variants[k]["net_pnl"]) - float(base_v.get("net_pnl") or 0), 2)
    actual_sum = _variant_summary(actual_rows)
    mm = sum(1 for it in items if (it["variants"].get(baseline_idx) or {}).get("reason")
             != it.get("actual_reason"))
    return {
        "mults": ms,
        "baseline_actual": actual_sum,
        "variants": variants,
        "items": items,
        "skipped": skipped,
        "reconstruct_check": {
            "baseline_key": baseline_idx,
            "reason_mismatch_n": mm,
            "avg_net_pct_diff": round(
                float(actual_sum.get("avg_net_pct") or 0)
                - float((variants.get(baseline_idx) or {}).get("avg_net_pct") or 0), 3),
            "note": ("重建的 0.5×ATR 基线与实际结果可能有差异：日线影线会触发止损，"
                     "而实盘是 60s 轮询/盘中价触发（可能漏掉瞬时影线），且历史价格存在复权差异；"
                     "A/B 的相对比较用同一路径引擎，绝对水平请以实际基线为准。"),
        },
        "note": ("只读影子：入场价/股数/目标取原计划与实际成交；止损=买点−隐含ATR×宽度，"
                 "T+1 起按日线 open/high/low 判先后（跳空按开盘价；同根同时触及保守按止损）；"
                 "未了结按最新收盘计浮盈；不改任何表/参数。"),
    }


def stop_width_shadow(mults=MULTS) -> Dict:
    """读取历史已平模拟底仓 + 计划位 + 日线，产出止损宽度影子（只读）。"""
    try:
        from app import t_trade_exec as TX
        TX.ensure_tables()
        rows = db.fetch(
            "SELECT code, name, shares, cost, open_price, open_date, close_date, "
            "close_price, close_reason, pnl, pnl_pct, plan_id FROM t_sim_positions "
            "WHERE status='closed' ORDER BY open_date, code", None) or []
        positions = [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-stop-shadow] load positions failed: {str(e)[:70]}")
        return {"mults": list(mults), "variants": {}, "items": [],
                "baseline_actual": {}, "skipped": 0, "error": str(e)[:80]}
    if not positions:
        return stop_width_shadow_calc([], {}, {}, mults)
    pids = [str(r.get("plan_id")) for r in positions if r.get("plan_id")]
    plan_by_id: Dict[str, Dict] = {}
    try:
        if pids:
            ph = ",".join(["%s"] * len(pids))
            for p in db.fetch(
                    f"SELECT id, code, buy_price, stop_loss, target FROM user_trade_plans "
                    f"WHERE id IN ({ph})", tuple(pids)) or []:
                plan_by_id[str(p.get("id"))] = dict(p)
    except Exception as e:
        print(f"[t-stop-shadow] load plans failed: {str(e)[:70]}")
    # 缺计划位回退：t_plans 里该票 open_date 之前最近一条可行预案
    for r in positions:
        pid = str(r.get("plan_id") or "")
        p = plan_by_id.get(pid) or {}
        if p.get("buy_price") and p.get("stop_loss") and p.get("target"):
            continue
        try:
            tp = db.fetch_one(
                "SELECT support, resistance, atr FROM t_plans WHERE code=%s "
                "AND plan_date<=%s ORDER BY plan_date DESC LIMIT 1",
                (str(r.get("code") or ""), str(r.get("open_date") or "")[:10]))
            if tp and tp.get("support") and tp.get("resistance"):
                sup, res, atr = float(tp["support"]), float(tp["resistance"]), float(tp.get("atr") or 0)
                stop = round(sup - 0.5 * atr, 2) if atr else round(sup * 0.97, 2)
                plan_by_id[pid or str(r.get("code"))] = {
                    "id": pid, "buy_price": sup, "stop_loss": stop, "target": res}
        except Exception as e:
            print(f"[t-stop-shadow] fallback plan {r.get('code')} failed: {str(e)[:50]}")
    bars_by_code: Dict[str, List[Dict]] = {}
    try:
        codes = sorted({str(r.get("code")) for r in positions if r.get("code")})
        min_d = min(str(r.get("open_date") or "")[:10] for r in positions
                    if r.get("open_date"))
        if codes:
            ph = ",".join(["%s"] * len(codes))
            for b in db.fetch(
                    f"SELECT code, date, open, high, low, close FROM backtest_prices "
                    f"WHERE code IN ({ph}) AND date >= %s ORDER BY code, date",
                    tuple(codes) + (min_d,)) or []:
                bars_by_code.setdefault(str(b.get("code")), []).append({
                    "date": str(b.get("date"))[:10], "open": b.get("open"),
                    "high": b.get("high"), "low": b.get("low"), "close": b.get("close")})
    except Exception as e:
        print(f"[t-stop-shadow] load bars failed: {str(e)[:70]}")
    out = stop_width_shadow_calc(positions, plan_by_id, bars_by_code, mults)
    try:
        li = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices") or {}
        out["as_of"] = str(li.get("d") or "")[:10]
    except Exception as e:
        print(f"[t-stop-shadow] as_of failed: {str(e)[:50]}")
    return out
