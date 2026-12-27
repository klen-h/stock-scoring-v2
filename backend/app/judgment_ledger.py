# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】判断台账（judgment_ledger）——「带结论的判断」的留档 + 事后对账
================================================================================
★ 2026-12-27（用户："按『L0 全缺』优先挑 3~5 处最高价值的判断补最小闭环
  （留档 + 事后对账表）"）

【为什么需要】
  2026-12-27 全项目审查发现：大量「观察器 / 建议类」输出（统一出场建议、持仓分级、
  观察器判读摘要、铜裁决…）**只给结论、不留痕**——全为实时现算或进程内缓存，
  既回看不了"当时说了什么"，也无法回答"这个判断准不准"。
  本模块给其中 4 个 L0（四环全缺）判断补上**最小闭环**：
    ① 留档：判断日把 (source, target, verdict, 理由) 写进 `judgment_ledger`
    ② 对账：用 `backtest_prices` 收盘价补 T+1/3/5/10 实际收益
    ③ 汇总：`stats()` 按 source × verdict 分组给均值/中位数/正收益占比

【首批登记的判断（来源 → verdict → 对账基准 price_code）】
  · exit_advice      统一出场建议   清仓/减仓½/减仓⅓/关注减仓/持有/可加仓 → 个股本尊
  · stock_tier       持仓分级观察   alert/watch/safe/unknown → 个股本尊
  · observer_digest  观察器判读摘要 alert/warn/info/ok（5 个提取器各一条）→ sh000001
  · copper_watch     铜裁决器       supply/demand/reflation/divergent/mixed/neutral → sh000001
  · tell_watch       危险信号(tell) rotation/pressure/systemic → sh000001（★ 2026-12-27 扩源）

【口径（必须与展示一起披露）】
  · 基准价 = **判断日收盘**（不是盘中价）：所有来源统一，避免同一张表里混两种价；
    exit_advice / stock_tier 的盘中触发价另存在 detail_json 里。
  · T+N 收益 = (T+N 收盘 / 判断日收盘 − 1) × 100；取不到就留 NULL（缺失 ≠ 0）。
  · 价格来源：`backtest_prices`，缺失时兜底读 `kline_cache`（同 pick_signals 口径）。
  · **只记账、不判对错**：verdict 语义各不相同（动作 / 档位 / 状态 / 驱动类型），
    stats 只给「各 verdict 组之后的实际收益」，不做方向性"胜率"打分 ——
    怎么解读交给使用的人（如 清仓组 T+5 均值为负 = 该建议躲跌有效）。
  · 不参与任何决策：不改评分/闸门/模拟盘/不推送；各观察器判据一字不动。

【与 pick_signals 的分工】
  · `pick_signals`：选股类信源（**选哪只票**）的横向对比台账；
  · `judgment_ledger`：判断类输出（**对持仓/大盘怎么说**）的留档 + 事后对账。
================================================================================
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.database import db

_T = "judgment_ledger"
_READY = False
_BJ = timezone(timedelta(hours=8))

# 信源白名单（新增信源在此登记，避免拼写漂移导致统计分裂）
SOURCES = ("exit_advice", "stock_tier", "observer_digest", "copper_watch",
           "tell_watch")
_SOURCE_CN = {
    "exit_advice": "统一出场建议",
    "stock_tier": "持仓分级观察",
    "observer_digest": "观察器判读摘要",
    "copper_watch": "铜裁决器",
    # ★ 2026-12-27 扩源：跨市场危险信号（rotation/pressure/systemic，对账基准上证）
    "tell_watch": "危险信号(tell)",
}

# 前向收益观察窗（交易日）
HOLDS = (1, 3, 5, 10)

# target 允许的字符：个股 6 位码 / 指数 sh000001 / 观察项 key（observer:keyLv）等
_TARGET_RE = re.compile(r"^[A-Za-z0-9:_.\-]{1,40}$")


def _today() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d")


def _now_str() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S")


def _f(v) -> Optional[float]:
    try:
        x = float(v)
        return x if x == x else None       # NaN 过滤
    except (TypeError, ValueError):
        return None


def ensure_table() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T} (
            date TEXT NOT NULL,
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            name TEXT,
            verdict TEXT,
            verdict_cn TEXT,
            price_code TEXT,
            ref_price REAL,
            t1_pct REAL, t3_pct REAL, t5_pct REAL, t10_pct REAL,
            detail_json TEXT,
            created_at TEXT,
            PRIMARY KEY (date, source, target)
        )
    """)
    _READY = True


def record(day: str, source: str, items: List[Dict]) -> Dict:
    """把某来源当日判断写入台账（按 date+source+target 幂等，可反复跑）。

    `items` 每项：target（必填，个股代码或判断对象 key）、name、verdict、
    verdict_cn、price_code（缺省 = target）、detail（dict / str）。
    ⚠️ 已有行重跑时**保留已回填的 ref_price / 收益列**（只更新 verdict/name/detail）
       —— 防止补跑老日期把算好的 T+N 冲成 NULL（pick_signals 重跑重置是选股口径，
          这里是判断口径，重跑同一天不能丢对账结果）。
    """
    ensure_table()
    if source not in SOURCES:
        return {"ok": False, "error": f"unknown source: {source}"}
    if not isinstance(items, list):
        return {"ok": False, "error": "items required"}
    d = str(day or _today())[:10]
    stored = skipped = 0
    for x in items:
        if not isinstance(x, dict):
            skipped += 1
            continue
        target = str(x.get("target") or x.get("code") or "").strip()[:40]
        if not target or not _TARGET_RE.match(target):
            skipped += 1
            continue
        price_code = str(x.get("price_code") or target).strip()[:16]
        try:
            old = db.fetch_one(
                f"SELECT ref_price, t1_pct, t3_pct, t5_pct, t10_pct FROM {_T} "
                f"WHERE date=%s AND source=%s AND target=%s",
                (d, source, target)) or {}
            detail = x.get("detail")
            if not isinstance(detail, str):
                detail = json.dumps(detail or {}, ensure_ascii=False)
            db.upsert(_T, {
                "date": d, "source": source, "target": target,
                "name": str(x.get("name") or "")[:40],
                "verdict": str(x.get("verdict") or "")[:40],
                "verdict_cn": str(x.get("verdict_cn") or x.get("verdict") or "")[:60],
                "price_code": price_code,
                "ref_price": old.get("ref_price"),
                "t1_pct": old.get("t1_pct"), "t3_pct": old.get("t3_pct"),
                "t5_pct": old.get("t5_pct"), "t10_pct": old.get("t10_pct"),
                "detail_json": str(detail)[:2000],
                "created_at": _now_str(),
            }, ["date", "source", "target"])
            stored += 1
        except Exception as e:
            print(f"[judgment] record {source}/{target} failed: {str(e)[:70]}")
            skipped += 1
    return {"ok": True, "date": d, "source": source,
            "stored": stored, "skipped": skipped}


def _trading_day_after(day: str, n: int) -> Optional[str]:
    """day 之后第 n 个交易日（用 sh000001 日线做日历；与 pick_signals 同款）。"""
    try:
        rows = db.fetch(
            "SELECT DISTINCT date FROM backtest_prices WHERE code='sh000001' "
            "AND date > %s ORDER BY date LIMIT %s", (day, n)) or []
        if len(rows) >= n:
            return str(rows[n - 1]["date"])[:10]
        return None
    except Exception:
        return None


def _close_on(code: str, day: str) -> Optional[float]:
    """某代码某日收盘：backtest_prices 优先，缺则 kline_cache 兜底（同 pick_signals 口径）。"""
    try:
        r = db.fetch_one(
            "SELECT close FROM backtest_prices WHERE code=%s AND date=%s", (code, day))
        v = _f((r or {}).get("close"))
    except Exception:
        v = None
    if v and v > 0:
        return v
    try:
        from app.pick_signals import _kline_px
        return _f(_kline_px(code, day).get("close"))
    except Exception:
        return None


def update_shadow(day: str = None, limit_days: int = 45) -> Dict:
    """补事后对账：判断日收盘为基准，回填 T+1/3/5/10 收益（%）。

    ⚠️ `ref_price` 取**判断日收盘**（不是记录时的实时价）—— 统一口径，
       与所有来源可比；取不到就留 NULL（缺失 ≠ 0），下次重访再试。
    ⚠️ 重访条件 `ref_price IS NULL OR t10_pct IS NULL`：T+10 要等 10 个交易日，
       只看 ref_price 会让 t10 永远补不上（pick_signals 踩过的同类坑）。
    """
    ensure_table()
    d = str(day or _today())[:10]
    since = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=max(1, int(limit_days)))
             ).strftime("%Y-%m-%d")
    try:
        rows = db.fetch(
            f"SELECT date, source, target, price_code, ref_price FROM {_T} "
            f"WHERE date >= %s AND date <= %s "
            f"AND (ref_price IS NULL OR t10_pct IS NULL) ORDER BY date",
            (since, d)) or []
    except Exception as e:
        print(f"[judgment] shadow read failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70], "filled": 0, "checked": 0}

    filled = 0
    for r in rows:
        pc = str(r.get("price_code") or r.get("target") or "")
        sig = str(r.get("date"))[:10]
        sets: Dict = {}
        base = _f(r.get("ref_price"))
        if not base or base <= 0:
            base = _close_on(pc, sig)
            if base:
                sets["ref_price"] = base
        if not base or base <= 0:
            continue
        for n in HOLDS:
            td = _trading_day_after(sig, n)
            if not td:
                continue
            close = _close_on(pc, td)
            if close and close > 0:
                sets[f"t{n}_pct"] = round((close / base - 1) * 100, 2)
        if not sets:
            continue
        try:
            cols = ", ".join(f"{k}=%s" for k in sets)
            db.execute(
                f"UPDATE {_T} SET {cols} WHERE date=%s AND source=%s AND target=%s",
                tuple(sets.values()) + (sig, r.get("source"), r.get("target")))
            filled += 1
        except Exception as e:
            print(f"[judgment] shadow {pc} failed: {str(e)[:70]}")
    return {"ok": True, "date": d, "filled": filled, "checked": len(rows)}


def stats(days: int = 60, source: str = "") -> Dict:
    """**对账汇总**：按 source × verdict 分组统计后续 T+N 实际收益。

    只给**实际收益**（mean / median / pos_rate）—— 不做方向性"胜率"打分：
    verdict 语义各异（动作 / 档位 / 状态 / 驱动类型），怎么解读交给使用的人。
    样本 <5 标 `thin=True`，避免拿两三笔当结论。
    """
    ensure_table()
    d = _today()
    since = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=max(1, int(days)))
             ).strftime("%Y-%m-%d")
    src = str(source or "").strip()
    if src and src not in SOURCES:
        return {"ok": False, "error": f"unknown source: {src}", "groups": []}
    sql = f"SELECT * FROM {_T} WHERE date >= %s"
    params: list = [since]
    if src:
        sql += " AND source=%s"
        params.append(src)
    try:
        rows = db.fetch(sql, tuple(params)) or []
    except Exception as e:
        print(f"[judgment] stats read failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70], "groups": []}

    buckets: Dict = {}
    for r in rows:
        key = (str(r.get("source")), str(r.get("verdict") or ""))
        buckets.setdefault(key, []).append(r)

    groups: List[Dict] = []
    for (s, verdict), g in buckets.items():
        item = {
            "source": s,
            "label": _SOURCE_CN.get(s, s),
            "verdict": verdict,
            "verdict_cn": str((g[0] or {}).get("verdict_cn") or verdict),
            "n": len(g),
        }
        for n in HOLDS:
            vals = [_f(x.get(f"t{n}_pct")) for x in g]
            vals = [v for v in vals if v is not None]
            if not vals:
                item[f"t{n}"] = None
                continue
            srt = sorted(vals)
            item[f"t{n}"] = {
                "n": len(vals),
                "mean": round(sum(vals) / len(vals), 2),
                "median": round(srt[len(srt) // 2], 2),
                "pos_rate": round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1),
                "thin": len(vals) < 5,
            }
        groups.append(item)

    order = {s: i for i, s in enumerate(SOURCES)}
    groups.sort(key=lambda x: (order.get(x["source"], 9), x["source"], x["verdict"]))
    return {
        "ok": True, "since": since, "days": days, "source": src,
        "n_rows": len(rows), "groups": groups,
        "note": ("判断日收盘为基准、T+N 收盘算涨跌%；只给实际收益不判对错"
                 "（verdict 语义各异：动作/档位/状态/驱动类型）。"
                 "样本 <5 标 thin；未扣交易成本。"),
    }


def list_rows(days: int = 10, source: str = "") -> Dict:
    """台账明细（最近 N 天逐条）：`detail_json` 解析为 dict 并入行。

    ⚠️ 只读；解析失败降级为 `{"_raw": ...}`，绝不因脏数据丢整行。
    """
    ensure_table()
    d = _today()
    since = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=max(1, int(days)))
             ).strftime("%Y-%m-%d")
    src = str(source or "").strip()
    if src and src not in SOURCES:
        return {"ok": False, "error": f"unknown source: {src}", "rows": []}
    sql = f"SELECT * FROM {_T} WHERE date >= %s"
    params: list = [since]
    if src:
        sql += " AND source=%s"
        params.append(src)
    sql += " ORDER BY date DESC, source, target"
    try:
        rows = db.fetch(sql, tuple(params)) or []
    except Exception as e:
        print(f"[judgment] list read failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70], "rows": []}
    out = []
    for r in rows:
        x = dict(r)
        raw = x.pop("detail_json", None)
        try:
            x["detail"] = json.loads(raw) if raw else {}
        except Exception:
            x["detail"] = {"_raw": str(raw)[:200]}
        out.append(x)
    return {"ok": True, "days": int(days), "source": src,
            "n": len(out), "rows": out}


# ── 当日留档：4 个 L0 来源各自取「当前判断」→ 写台账 ─────────────────────────

def record_daily(day: str = None) -> Dict:
    """跑一轮当日判断留档：把 4 个来源的当日结论写入台账（幂等）。

    每个来源独立 try（与 observer_digest/决策卡同一纪律：一块挂了不影响其余）。
    返回 `{ok, date, sources: {source: {ok, stored, skipped, ...}}}`。
    """
    d = str(day or _today())[:10]
    out: Dict = {"ok": True, "date": d, "sources": {}}

    # ① 统一出场建议（持仓，盘中/收盘现算）
    try:
        from app import exit_advice as ea
        r = ea.build() or {}
        src = str(r.get("source") or "")
        if src in ("disabled", "error") or r.get("warming"):
            out["sources"]["exit_advice"] = {"ok": False, "skipped": src or "warming", "stored": 0}
        else:
            rows = []
            for it in (r.get("items") or []):
                code = str(it.get("code") or "")
                if not code:
                    continue
                rows.append({
                    "target": code, "name": it.get("name") or code,
                    "verdict": it.get("action") or "",
                    "verdict_cn": it.get("action") or "",
                    "price_code": code,
                    "detail": {
                        "reasons": it.get("reasons") or [],
                        "sources": it.get("sources") or [],
                        "price": it.get("price"),
                        "pnl_pct": it.get("pnl_pct"),
                        "score": it.get("score"),
                    },
                })
            res = record(d, "exit_advice", rows)
            res["n"] = len(rows)
            out["sources"]["exit_advice"] = res
    except Exception as e:
        print(f"[judgment] exit_advice daily failed: {str(e)[:70]}")
        out["sources"]["exit_advice"] = {"ok": False, "error": str(e)[:80]}

    # ② 持仓分级观察（EOD 口径：live=False 用 range_watch 收盘，不拉实时行情）
    try:
        from app import stock_tier_watch as tw
        r = tw.tier_view(codes=None, day=d, live=False) or {}
        rows = []
        for it in (r.get("items") or []):
            code = str(it.get("code") or "")
            if not code:
                continue
            rise = it.get("rise") or {}
            rows.append({
                "target": code, "name": it.get("name") or code,
                "verdict": it.get("tier") or "unknown",
                "verdict_cn": it.get("tier_cn") or "",
                "price_code": code,
                "detail": {
                    "tier_reason": it.get("tier_reason") or "",
                    "rise_verdict": rise.get("verdict") or "",
                    "n_bad": rise.get("n_bad"), "n_good": rise.get("n_good"),
                    "pos_in_range": it.get("pos_in_range"),
                    "range_state": it.get("range_state") or "",
                    "pnl_pct": it.get("pnl_pct"),
                },
            })
        res = record(d, "stock_tier", rows)
        res["n"] = len(rows)
        out["sources"]["stock_tier"] = res
    except Exception as e:
        print(f"[judgment] stock_tier daily failed: {str(e)[:70]}")
        out["sources"]["stock_tier"] = {"ok": False, "error": str(e)[:80]}

    # ③ 观察器判读摘要（5 个提取器各一条；对账基准 = 上证指数 sh000001）
    try:
        from app import observer_digest as od
        r = od.digest(day=d) or {}
        rows = []
        for it in (r.get("items") or []):
            key = str(it.get("key") or "")
            if not key:
                continue
            rows.append({
                "target": f"observer:{key}",
                "name": it.get("label") or key,
                "verdict": it.get("state") or "unavailable",
                "verdict_cn": it.get("state_cn") or "",
                "price_code": "sh000001",
                "detail": {"text": it.get("text") or ""},
            })
        res = record(d, "observer_digest", rows)
        res["n"] = len(rows)
        out["sources"]["observer_digest"] = res
    except Exception as e:
        print(f"[judgment] observer_digest daily failed: {str(e)[:70]}")
        out["sources"]["observer_digest"] = {"ok": False, "error": str(e)[:80]}

    # ④ 铜裁决器（对账基准 = 上证指数：D2=需求崩=全面防御 / D1=需求未坏）
    try:
        from app import copper_watch as cw
        r = cw.snapshot() or {}
        v = str(r.get("verdict") or "")
        rows = []
        if v and v != "insufficient":
            cu = (r.get("copper") or {}).get("us") or {}
            oil = r.get("oil") or {}
            rows.append({
                "target": "copper", "name": "铜裁决",
                "verdict": v, "verdict_cn": r.get("verdict_label") or v,
                "price_code": "sh000001",
                "detail": {
                    "reason": r.get("reason") or "",
                    "copper_chg": cu.get("chg"),
                    "oil_chg": oil.get("chg"),
                    "as_of": r.get("as_of") or "",
                },
            })
        res = record(d, "copper_watch", rows)
        res["n"] = len(rows)
        out["sources"]["copper_watch"] = res
    except Exception as e:
        print(f"[judgment] copper_watch daily failed: {str(e)[:70]}")
        out["sources"]["copper_watch"] = {"ok": False, "error": str(e)[:80]}

    # ⑤ 跨市场危险信号（tell）—— rotation/pressure/systemic，对账基准 = 上证指数
    try:
        from app import tell_watch as tw_tell
        r = tw_tell.snapshot() or {}
        lv = str(r.get("level") or "")
        rows = []
        if lv:
            rows.append({
                "target": "tell", "name": "危险信号",
                "verdict": lv, "verdict_cn": r.get("level_label") or lv,
                "price_code": "sh000001",
                "detail": {
                    "lit": r.get("lit"), "insufficient": r.get("insufficient"),
                    "total": r.get("total"), "liq_lit": r.get("liq_lit"),
                    "lit_ids": r.get("lit_ids") or [],
                    "as_of": r.get("as_of") or "",
                },
            })
        res = record(d, "tell_watch", rows)
        res["n"] = len(rows)
        out["sources"]["tell_watch"] = res
    except Exception as e:
        print(f"[judgment] tell_watch daily failed: {str(e)[:70]}")
        out["sources"]["tell_watch"] = {"ok": False, "error": str(e)[:80]}

    return out
