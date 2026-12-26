# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】战法定制影子选票（D3 三闸）→ 统一选股台账 `pick_signals`
================================================================================
★ 2026-12-26（用户："接"）—— 回测依据（当日 daily）：建仓计划的位置闸对战法无效、
  缩量闸反向，**定制逻辑**（把四道门槛翻译成"事件确认型"语义）在 10-23~12-24
  子样本（981 笔，次日开盘口径）分层结果：
    D1 信号日在回调中（ret5≤0）            → 58.6% / +1.95
    D2 ＋紧止损（战法自带 stop 距 <8%）    → 61.5% / +2.54
    D3 ＋量能甜点（0.8 ≤ vol_ratio ≤ 2）  → **66.5% / +3.79**（n=176，已复刻
                                              建仓计划影子 64.6%，均值更高）
  ⚠️ 全部 in-sample（2 个月窗口/几十次分桶）⇒ **只记账、不进任何决策链**：
    不建计划/不建仓/不改战法扫描/推送白名单；收益复用 `pick_signals.update_shadow`
    （次日开盘 T+1/3/5）。攒 ≥30 交易日再判 GO/KILL。

【三闸（D3，全部缺数=不过闸）】
  ① 回调中：当日 `stock_facts_wide.ret5 ≤ 0`（事件确认但未追高——龙回头/单阳不破
     的原始语义；ret5>0 的追强势组 44.7% 显著更差）；
  ② 紧止损：`entry/stop−1 < 8%`（战法自带 stop=阳线低点/平台/均线，距买点越近
     单笔亏损越小；≥8% 组 45.5%/−0.40）；
  ③ 量能甜点：`0.8 ≤ vol_ratio ≤ 2`（确认但拒爆量——爆量>3 组 44.4%、缩量<0.8 组 45.8%）。

【适用战法】单阳不破 / 龙回头 / 均线回踩（回调确认型，D3 分层 71.4%/65.1%）。
  **均线粘合突破排除**：横盘突破型与"回调中"条件矛盾（D3 下仍 38.9%/−0.72）；
  其余战法（涨停回马枪/老鸭头/仙人指路/进二退一）样本 <25，暂不纳入。

【幂等/日期口径】`pick_signals.record` 按 PK(date,code,source) 覆盖；
  信号日 = `signal_history.signal_date`（TEXT 'YYYY-MM-DD'）= 日批战法扫描当日，
  本任务须排在 `strategy_scan` 与 `stock_facts_wide` 之后（消费当日信号与 facts）。
================================================================================
"""
import json
from typing import Dict, Optional, Tuple

from app.database import db
from app import pick_signals as ps

# 信源标识（已在 pick_signals.SOURCES 白名单登记）
SOURCE = "strategy_custom"
# 适用战法白名单（回调确认型）
STRATS = ("单阳不破", "龙回头", "均线回踩")
# D3 三闸参数（与 2026-12-26 回测口径一致；刻意不做 env 可调——冻结判据防调参漂移）
RET5_MAX = 0.0          # 信号日在回调中：ret5 ≤ 0（%）
STOP_DIST_MAX = 8.0     # 止损距离（entry/stop−1，%）上限
VOL_MIN, VOL_MAX = 0.8, 2.0   # 量比甜点区间


def _num(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _gate(sig: Dict, fact: Optional[Dict]) -> Tuple[Optional[Dict], str]:
    """纯函数：单条战法信号过 D3 三闸判定。

    通过 → (台账 item, "")；不过 → (None, 原因标签)。
    标签：strat_excluded / price_missing / stop_wide / no_facts /
          ret5_missing / not_pullback / vol_missing / vol_out
    """
    strat = str(sig.get("strategy_name") or "")
    if strat not in STRATS:
        return None, "strat_excluded"
    entry, stop = _num(sig.get("entry_price")), _num(sig.get("stop_loss"))
    if not entry or not stop or entry <= 0 or stop <= 0 or stop >= entry:
        return None, "price_missing"
    stop_dist = (entry / stop - 1) * 100
    if stop_dist >= STOP_DIST_MAX:
        return None, "stop_wide"
    if fact is None:
        return None, "no_facts"          # facts 缺数 ⇒ 不过闸（宁缺勿滥）
    ret5 = _num(fact.get("ret5"))
    if ret5 is None:
        return None, "ret5_missing"
    if ret5 > RET5_MAX:
        return None, "not_pullback"
    vol = _num(fact.get("vol_ratio"))
    if vol is None:
        return None, "vol_missing"
    if not (VOL_MIN <= vol <= VOL_MAX):
        return None, "vol_out"

    item = {
        "code": str(sig.get("code") or ""),
        "name": str(sig.get("name") or sig.get("code") or ""),
        "reason": ("%s · 回调中(ret5 %.1f%%) · 止损距 %.1f%% · 量比 %.2f · %s"
                   % (strat, ret5, stop_dist, vol,
                      "grade " + str(sig.get("signal_grade") or "?"))),
        "detail": json.dumps({
            "strategy": strat, "entry": entry, "stop": stop,
            "target": _num(sig.get("target_price")),
            "stop_dist": round(stop_dist, 2), "ret5": ret5,
            "vol_ratio": vol, "grade": sig.get("signal_grade"),
        }, ensure_ascii=False),
    }
    return item, ""


def run(day: str = None) -> Dict:
    """日批入口：当日战法信号过 D3 三闸并写入 `pick_signals`（幂等）。

    无当日信号 ⇒ ok=True 且 recorded=0（战法扫描可能没出信号，属正常）；
    本任务不抛异常，失败不拖垮日批。
    """
    from app.flash.rules import latest_completed_trading_day
    d = str(day or latest_completed_trading_day())[:10]

    sigs = db.fetch(
        "SELECT strategy_name, code, name, entry_price, stop_loss, "
        "target_price, signal_grade FROM signal_history WHERE signal_date=%s",
        (d,)) or []
    facts = {str(r["code"]): r for r in (db.fetch(
        "SELECT code, ret5, vol_ratio FROM stock_facts_wide WHERE date=%s",
        (d,)) or [])}

    items: list = []
    drop = {"strat_excluded": 0, "price_missing": 0, "stop_wide": 0,
            "no_facts": 0, "ret5_missing": 0, "not_pullback": 0,
            "vol_missing": 0, "vol_out": 0}
    for s in sigs:
        code = str(s.get("code") or "")
        item, why = _gate({k: s.get(k) for k in
                           ("strategy_name", "code", "name", "entry_price",
                            "stop_loss", "target_price", "signal_grade")},
                          facts.get(code))
        if item is None:
            drop[why] = drop.get(why, 0) + 1
            continue
        items.append(item)

    res = ps.record(d, SOURCE, items)
    return {"ok": True, "day": d, "signals": len(sigs),
            "recorded": int(res.get("stored") or 0),
            "skipped_rows": int(res.get("skipped") or 0),
            "drop": drop, "n_items": len(items),
            "note": "只记账不决策；收益由 pick_signals.update_shadow 按次日开盘 T+1/3/5 自动跟踪"}
