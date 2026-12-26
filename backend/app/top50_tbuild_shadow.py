# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】评分 Top50 × 建仓计划「影子选票」→ 统一选股台账 `pick_signals`
================================================================================
★ 2026-12-26（用户："确认"）—— 回测依据（当日 daily 两轮）：
  · Top50∩建仓计划(真实支撑) 109 股票日：T+5 收盘口径 胜率 53.2%（vs 全 Top50 43.2%）
  · 叠加影子闸 `pattern_hit=0`（无警示形态）+ `vol_ratio≤1.2`（缩量）→ 48 笔 **64.6% / +1.39%**
  ⚠️ in-sample（45 个交易日 / 单一防御市况 / 多重比较）⇒ **只记账、不进任何决策链**：
    不建 user_trade_plans、不建模拟底仓、不改评分/闸门/模拟盘。
    收益跟踪复用 `pick_signals.update_shadow`（日批已挂）：信号日**次日开盘**入场，
    T+1/3/5 收盘卖出 —— 与回测同口径，攒 ≥30 交易日再判 GO/KILL。

【筛选链（每一环都复用生产同一份代码）】
  ① 榜单 = `ranking_live` 当日 `rank_pos ≤ 50`（= 前端本地榜 / 全量精算榜口径）
  ② 预案 = `t_trade.build_plan`（ATR60 / 支撑带 0.3~min(3%,1.2×ATR%) /
     space≥0.8×ATR 且 ≥1%），K 线 = `backtest_prices`（`_load_bars_batch`，≥80 根）
  ③ 真实支撑位（`t_trade_exec._REAL_SUPPORT_KINDS`，排除 ATR× 人造位）
  ④ 影子闸（当日 `stock_facts_wide`）：`pattern_hit == 0` 且 `0 < vol_ratio ≤ 1.2`。
     **缺数 = 不过闸**（宁缺勿滥 —— 回测里有效的是"=0/≤1.2"，缺数不是"满足"）。

【日期口径（防错位记账）】
  信号日 d = `ranking_live.rank_date` = `stock_facts_wide.date` = `backtest_prices` 最新交易日。
  三者对不齐（数据包未跟上榜单）⇒ **整体跳过**并写明原因，绝不用昨日 K 线配今日榜单。

【幂等】`pick_signals.record` 按 PK(date,code,source) 覆盖，可反复重跑。
================================================================================
"""
import json
from typing import Dict, List, Optional, Tuple

from app.database import db
from app import t_trade as TT
from app import pick_signals as ps
from app.t_trade_exec import (_REAL_SUPPORT_KINDS, _latest_bar_day,
                              _load_bars_batch)

# 信源标识（已在 pick_signals.SOURCES 白名单登记）
SOURCE = "top50_tbuild"
# 影子闸②：量比上限（回测口径 vol_ratio≤1.2 = 缩量回调）
VOL_RATIO_MAX = 1.2


def _gate(plan: Dict, fact: Dict, rank: Optional[int] = None) -> Tuple[Optional[Dict], str]:
    """纯函数：单票过闸判定。

    通过 → (台账 item, "")；不过 → (None, 原因标签)。
    原因标签（供日批日志与测试断言）：not_feasible / atr_support / pattern_hit / vol_ratio
    ★ detail 含**买卖点三元组**（前端「影子选票」卡片直接消费）：
      买点=support（回踩限价，t_build 语义）、目标=resistance、止损=support−0.5×ATR
      （与做T `check_trigger` 破位下界同语义；atr 缺失时 None）。
    """
    if not plan.get("feasible"):
        return None, "not_feasible"
    kind = str(plan.get("support_type") or "")
    if not any(k in kind for k in _REAL_SUPPORT_KINDS):
        return None, "atr_support"          # 人造 ATR 位，无承接含义（回测 ①③ 已证）
    try:
        ph = int(float(fact.get("pattern_hit")))
    except (TypeError, ValueError):
        return None, "pattern_hit"          # 缺数 ⇒ 不过闸（宁缺勿滥）
    if ph != 0:
        return None, "pattern_hit"
    try:
        vol = float(fact.get("vol_ratio"))
    except (TypeError, ValueError):
        return None, "vol_ratio"
    if vol <= 0 or vol > VOL_RATIO_MAX:
        return None, "vol_ratio"

    sup = float(plan.get("support") or 0)
    px = float(plan.get("price") or 0)
    dist = (px / sup - 1) * 100 if (sup > 0 and px > 0) else None
    dist_s = ("%.1f" % dist) if dist is not None else "?"
    atr_abs = float(plan.get("atr") or 0)
    stop = round(sup - 0.5 * atr_abs, 3) if (sup > 0 and atr_abs > 0) else None
    code = str(plan.get("code") or "")
    item = {
        "code": code,
        "name": str(plan.get("name") or code),
        "reason": ("支撑 %s（%s）距 %s%% · 空间 %s%% · ATR%% %s · 缩量 %.2f · 无警示形态"
                   % (sup, kind, dist_s, plan.get("space_pct"),
                      plan.get("atr_pct"), vol)),
        "detail": json.dumps({
            "rank": rank,
            "support": sup, "support_type": kind,
            "resistance": plan.get("resistance"), "stop_loss": stop,
            "atr": atr_abs or None, "atr_pct": plan.get("atr_pct"),
            "space_pct": plan.get("space_pct"),
            "ratio": plan.get("ratio"), "dist_pct": dist,
            "vol_ratio": vol, "pattern_hit": ph,
        }, ensure_ascii=False),
    }
    return item, ""


def _bars_with_fallback(codes: List[str], per_code: int = 120,
                        min_bars: int = 80) -> Tuple[Dict[str, List[Dict]], List[str]]:
    """`_load_bars_batch` + **kline_cache 兜底拼接**（2026-12-26，用户指出项目已迁阿里云 2C2G）。

    【为什么需要】`backtest_prices` 走"近 5 日必补"的回填池 —— **从未进过回填池的老票
      只有零星几根**（12-25 实测 Top50 里 12 根不足：5 只 0 根、7 只 8~37 根，全是
      12-15/12-16 才出现的增量），与服务器算力无关；而 `kline_cache` 是全量 750 根
      OHLC 快照（2023-11 起，12/12 全命中），只是尾部可能落后信号日几天。
    【拼接规则】kline_data 为底、`backtest_prices` 的行**按日期覆盖/追加**（回填的
      新根为准，重叠日不重复），按日期升序取尾部 `per_code` 根 ⇒ ATR60/前低60
      只对零星缺日不敏感。数值清洗：high/low/close 非 >0 数字 ⇒ 丢弃该行。
    返回 (bars_map, 兜底成功的 code 清单)；kline_cache 也救不回的仍由调用方按
      `< min_bars` 剔除（真次新股属物理限制，不是 bug）。
    """
    base = _load_bars_batch(codes, per_code=per_code)
    short = [c for c in codes if len(base.get(c) or []) < min_bars]
    if not short:
        return base, []
    fixed: List[str] = []
    for i in range(0, len(short), 40):        # kline_data 较大（~130KB/只），分块防超时
        part = short[i:i + 40]
        ph = ",".join(["%s"] * len(part))
        try:
            krows = db.fetch(
                f"SELECT code, kline_data FROM kline_cache WHERE code IN ({ph})",
                tuple(part)) or []
        except Exception as e:
            print("[top50-shadow] kline_cache fallback failed: " + str(e)[:70])
            continue
        for kr in krows:
            c = str(kr.get("code") or "")
            try:
                arr = json.loads(kr.get("kline_data") or "[]")
                if isinstance(arr, dict):
                    arr = arr.get("data") or arr.get("klines") or []
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            kbars: Dict[str, Dict] = {}
            for x in arr:
                if not isinstance(x, dict):
                    continue
                d = str(x.get("date") or "")[:10]
                try:
                    h, l, cl = float(x.get("high")), float(x.get("low")), float(x.get("close"))
                except (TypeError, ValueError):
                    continue
                if not (d and h > 0 and l > 0 and cl > 0):
                    continue
                kbars[d] = {"date": d, "high": h, "low": l, "close": cl}
            for b in base.get(c) or []:       # 回填的新根覆盖（同日以 backtest 为准）
                if b.get("date"):
                    kbars[str(b["date"])] = b
            merged = [kbars[k] for k in sorted(kbars)][-per_code:]
            if len(merged) >= min_bars:
                base[c] = merged
                fixed.append(c)
    return base, fixed


def run(day: str = None) -> Dict:
    """日批入口：算当日 Top50 影子选票并写入 `pick_signals`（幂等）。

    返回 {ok, day, top50, recorded, drop{...}, ...}；数据错位/榜单缺失时
    返回 {ok: False, skipped: 原因}（**不抛异常**，失败不拖垮日批）。
    """
    from app.flash.rules import latest_completed_trading_day
    d = str(day or latest_completed_trading_day())[:10]

    try:
        bar_day = _latest_bar_day()
    except Exception as e:
        return {"ok": False, "error": "K线日获取失败: " + str(e)[:60]}
    if bar_day != d:
        return {"ok": False,
                "skipped": ("数据包未跟上榜单日（榜单 %s vs K线 %s）⇒ 跳过以防错位记账"
                            % (d, bar_day))}

    rows = db.fetch(
        "SELECT code, name, rank_pos, total_score FROM ranking_live "
        "WHERE rank_date=%s AND rank_pos<=50 ORDER BY rank_pos", (d,)) or []
    if not rows:
        return {"ok": False, "skipped": "ranking_live %s 无榜单" % d}

    facts = {str(r["code"]): r for r in (db.fetch(
        "SELECT code, pattern_hit, vol_ratio FROM stock_facts_wide WHERE date=%s",
        (d,)) or [])}
    codes = [str(r["code"]) for r in rows]
    bars_map, fb = _bars_with_fallback(codes)

    items: list = []
    drop = {"bars": 0, "facts": 0, "plan": 0, "not_feasible": 0,
            "atr_support": 0, "pattern_hit": 0, "vol_ratio": 0}
    for r in rows:
        code = str(r["code"])
        bs = bars_map.get(code) or []
        if len(bs) < 80:                    # 与 scan_market 同门槛（ATR60 需要 61+）
            drop["bars"] += 1
            continue
        fr = facts.get(code)
        if fr is None:
            drop["facts"] += 1
            continue
        try:
            p = TT.build_plan(code, str(r.get("name") or code), bs,
                              price=bs[-1]["close"])
        except Exception as e:
            print("[top50-shadow] %s build_plan failed: %s" % (code, str(e)[:60]))
            drop["plan"] += 1
            continue
        p.setdefault("code", code)
        p.setdefault("name", str(r.get("name") or code))
        item, why = _gate(p, fr, rank=r.get("rank_pos"))
        if item is None:
            drop[why] = drop.get(why, 0) + 1
            continue
        item["reason"] = ("Top50#%s · " % (r.get("rank_pos") or "?")) + item["reason"]
        items.append(item)

    res = ps.record(d, SOURCE, items)
    return {"ok": True, "day": d, "top50": len(rows),
            "recorded": int(res.get("stored") or 0),
            "skipped_rows": int(res.get("skipped") or 0),
            "drop": drop, "n_items": len(items),
            "bars_fallback": fb,
            "note": "只记账不决策；收益由 pick_signals.update_shadow 按次日开盘 T+1/3/5 自动跟踪"}
