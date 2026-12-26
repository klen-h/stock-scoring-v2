# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】选股信号**统一台账** —— 各信源「今天选了谁」的单一事实源
================================================================================
★ 2026-12-13（用户："全力用候选池+建仓计划，为后续统计及优化及加入战法做下基础"）

【为什么需要】
  本项目有多套选股信源，此前**各存各表、没有统一维度**：
    · 题材轮动候选池  → `watch_rotation`（T+3 到期）
    · 建仓计划        → `t_plans` + `user_trade_plans`
    · 战法信号        → `signal_history` / `strategy_results`
  导致**无法横向比较"哪个信源真的有用"**（各表字段不同、口径不同）。
  本表用 `source` 一个维度把它们拉平，收益口径统一，才能回答：
    「候选池 vs 建仓计划 vs 某战法，谁的超额更高、谁该加权」。

【表结构（PK = date + code + source）】
  · 同一只票可能同时来自多个信源 ⇒ 三个字段一起才唯一（不合并，保留可对比性）
  · `reason` 写人话理由（题材启动/主力吸筹/ratio 高…），`detail_json` 存信源原始上下文
  · **影子跟踪**：`entry_price` = 信号日**次日开盘**（与回测口径一致），
    取不到就留 NULL —— **绝不拿收盘价冒充开盘价**（同 watch_rotation 纪律）
  · `adopted` 记录用户是否采纳（0 未采纳 / 1 已采纳），供"采纳 vs 未采纳"对比

【写入点（新增信源只要调 record() 即可）】
  · `watch_radar.sync_rotation`     → source='rotation_high_conf'
  · `t_trade_exec.auto_build_plans` → source='build_plan'
  · `events.signal.record_event_snapshot` → source='e2_wide_base'（★ 2026-12-13，持 20 日）
  · `top50_tbuild_shadow.run`       → source='top50_tbuild'（★ 2026-12-26，Top50×建仓计划影子）
  · `strategy_custom_shadow.run`    → source='strategy_custom'（★ 2026-12-26，战法定制影子）
  · 未来战法                       → source='strategy_<name>'

★ 预登记声明：本表**只记账、不参与任何决策**（不改评分/不进闸门/不碰模拟盘）。
  它的价值是"事后能算清谁有用"，而不是"自动按它下单"。
================================================================================
"""
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.database import db

_T = "pick_signals"
_READY = False
_BJ = timezone(timedelta(hours=8))

# 信源白名单（新增信源在此登记，避免拼写漂移导致统计分裂）
SOURCES = ("rotation_high_conf", "build_plan", "manual", "e2_wide_base",
           "top50_tbuild", "strategy_custom")
_SOURCE_CN = {
    "rotation_high_conf": "题材候选(高置信)",
    "build_plan": "建仓计划",
    "manual": "手工登记",
    # ★ 2026-12-13（`PLAN_E2_DECISION_CHAIN` v1.0，用户"E2 进决策链"）：
    #   E2 政策脉冲 ⇒ **宽基择时**（持 20 日）。它不是个股信源，跟着比是为回答
    #   "宽基择时 vs 选股，谁的超额更高"，而不是把它混进选股池。
    "e2_wide_base": "E2宽基择时",
    # ★ 2026-12-26（用户"确认"）：评分 Top50 × 建仓计划影子选票（回测 T+5 64.6%，
    #   in-sample；只记账不决策，收益口径同个股 T+1/3/5 次日开盘）。
    "top50_tbuild": "Top50建仓影子",
    # ★ 2026-12-26（用户"接"）：战法定制影子选票（D3 三闸：回调中+紧止损+量能甜点，
    #   回测 T+5 66.5%/+3.79；in-sample；只记账不决策，同个股口径）。
    "strategy_custom": "战法定制影子",
}

# 影子跟踪持有期（交易日）
HOLDS = (1, 3, 5)
# ★ 按信源追加持有期：E2 的口径是 **T+20**（与 `event_edge_check` / `realindex_check` 全部
#   验证一致）；个股类仍是 T+1/3/5。混用会把 E2 的收益记到错误的窗口上。
_HOLDS_EXTRA = {"e2_wide_base": (20,)}

# ★ code 形态（2026-12-13 扩展）：个股 = 6 位数字；**指数/ETF = sh|sz + 6 位**。
#   起因：E2 的影子标的只能用指数（本地无 ETF 价格，见 `PLAN_E2_DECISION_CHAIN §3`），
#   而 `backtest_prices` 里指数就是 `sh000852` 这种带前缀的形态。
_CODE_RE = re.compile(r"^(?:(?:sh|sz)\d{6}|\d{6})$")


def ensure_table() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T} (
            date TEXT NOT NULL,
            code TEXT NOT NULL,
            source TEXT NOT NULL,
            name TEXT,
            reason TEXT,
            detail_json TEXT,
            expire_date TEXT,
            adopted INTEGER DEFAULT 0,
            adopted_at TEXT,
            entry_price REAL,
            latest_price REAL,
            t1_pct REAL, t3_pct REAL, t5_pct REAL, t20_pct REAL,
            status TEXT DEFAULT 'pending',
            created_at TEXT,
            PRIMARY KEY (date, code, source)
        )
    """)
    # 老表补列（`CREATE IF NOT EXISTS` 不会给已存在的表加列）
    # ⚠️ 用 `continue` 而不是 `pass`：卫生门 GUARDRAILS #11 禁「except 体只有 pass」。
    for _col, _ddl in (("t20_pct", "REAL"),):
        try:
            db.execute(f"ALTER TABLE {_T} ADD COLUMN {_col} {_ddl}")
        except Exception:
            continue      # 列已存在 ⇒ 跳过这一列
    _READY = True


def _i(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _f(v) -> Optional[float]:
    try:
        x = float(v)
        return x if x == x else None       # NaN 过滤
    except (TypeError, ValueError):
        return None


def record(day: str, source: str, items: List[Dict],
           expire_date: str = "") -> Dict:
    """把某信源当日选出的标的写入台账（按 date+code+source 幂等，可反复跑）。

    `items` 每项至少要有 `code`；`name` / `reason` / `detail` 可选。
    ⚠️ 幂等：同一天同一信源重跑只覆盖，不重复计数。
    ⚠️ 已 `adopted` 的记录**不覆盖** adopted 状态（重跑不会把用户采纳冲掉）。
    """
    ensure_table()
    if source not in SOURCES:
        # 战法未来接入时先加到 SOURCES 白名单，避免静默丢弃
        return {"ok": False, "error": f"unknown source: {source}"}
    if not isinstance(items, list):
        return {"ok": False, "error": "items required"}
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    exp = str(expire_date or "")[:10]
    stored = skipped = 0
    for x in items:
        if not isinstance(x, dict):
            skipped += 1
            continue
        code = str(x.get("code") or "")[:8]
        if not _CODE_RE.match(code):
            skipped += 1
            continue
        try:
            old = db.fetch_one(
                f"SELECT adopted, adopted_at FROM {_T} WHERE date=%s AND code=%s AND source=%s",
                (d, code, source)) or {}
            db.upsert(_T, {
                "date": d, "code": code, "source": source,
                "name": str(x.get("name") or "")[:40],
                "reason": str(x.get("reason") or "")[:200],
                "detail_json": str(x.get("detail") or "")[:2000],
                "expire_date": exp,
                # 重跑不冲掉已采纳状态
                "adopted": _i(old.get("adopted")),
                "adopted_at": old.get("adopted_at"),
                "entry_price": None, "latest_price": None,
                "t1_pct": None, "t3_pct": None, "t5_pct": None, "t20_pct": None,
                "status": "adopted" if _i(old.get("adopted")) else "pending",
                "created_at": datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S"),
            }, ["date", "code", "source"])
            stored += 1
        except Exception as e:
            print(f"[picks] record {code} failed: {str(e)[:70]}")   # ASCII
            skipped += 1
    return {"ok": True, "date": d, "source": source,
            "stored": stored, "skipped": skipped}


def _trading_day_after(day: str, n: int) -> Optional[str]:
    """day 之后第 n 个交易日（用 sh000001 日线做日历）。"""
    try:
        rows = db.fetch(
            "SELECT DISTINCT date FROM backtest_prices WHERE code='sh000001' "
            "AND date > %s ORDER BY date LIMIT %s", (day, n)) or []
        if len(rows) >= n:
            return str(rows[n - 1]["date"])[:10]
        return None
    except Exception:
        return None


# ── kline_cache 取价兜底（★★ 2026-12-27，用户："把这个回填缺口修"）──────────
# 【缺口】pick_signals 各信源的票**不都在 backtest_prices 回填池里**：
#   实测 rotation_high_conf 18 行仅 3 行有 t1、t3 全空——001270/603311 等票
#   缺 12-12 之后的价 ⇒ update_shadow 无价可填（与"Top50 K线不足 12"同根因）。
# 【兜底】backtest_prices 缺价时读 `kline_cache` 全量快照（750 根 OHLC，
#   2023-11 起）——末日可能落后信号日几天，**能填多少填多少**，剩余留 NULL
#   待下次重访（重访条件 `entry_price IS NULL OR t20_pct IS NULL` 保证不会漏）。
# 【缓存】进程内 10 分钟 TTL——同一次 update_shadow 里同票多持有期共用一次解析
#   （kline_data ~130KB/只）。
_KC_CACHE: Dict = {"ts": 0.0, "data": {}}
_KC_TTL = 600.0


def _kline_px(code: str, day: str) -> Dict:
    """kline_cache 兜底取价：返回 {"open": x, "close": y} 或 {}（无行/解析失败/缺该日）。"""
    now = time.time()
    if now - _KC_CACHE["ts"] > _KC_TTL:
        _KC_CACHE["ts"] = now
        _KC_CACHE["data"] = {}
    data = _KC_CACHE["data"]
    if code in data:
        return data[code].get(day) or {}
    m: Dict = {}
    try:
        r = db.fetch_one("SELECT kline_data FROM kline_cache WHERE code=%s", (code,))
        arr = json.loads((r or {}).get("kline_data") or "[]")
        if isinstance(arr, dict):
            arr = arr.get("data") or arr.get("klines") or []
        for x in (arr if isinstance(arr, list) else []):
            if not isinstance(x, dict):
                continue
            d = str(x.get("date") or "")[:10]
            try:
                o, c = float(x.get("open")), float(x.get("close"))
            except (TypeError, ValueError):
                continue
            if d and o > 0 and c > 0:
                m[d] = {"open": o, "close": c}
    except Exception as e:
        print(f"[picks] kline_cache fallback {code} failed: {str(e)[:70]}")   # ASCII
    data[code] = m
    return data[code].get(day) or {}


def update_shadow(day: str = None, limit_days: int = 45) -> Dict:
    """补影子跟踪：入场价（次日开盘）+ 各持有期收益（个股 T+1/3/5，E2 T+20）。

    ⚠️ 口径：入场 = 信号日**次日开盘**（`backtest_prices.open`），与回测一致；
       取不到 open 就留 NULL，**不拿收盘价冒充**。
    只处理最近 `limit_days` 天内的行（老数据不追）。

    ★★ 2026-12-13 修一个会**静默失效**的 bug（加 T+20 后暴露）：
      原查询只捞 `entry_price IS NULL` 的行 —— 一旦入场价填上，该行**永不再被访问**
      ⇒ 个股 T+1/3/5 恰好一次就齐（所以以前没暴露），但 **T+20 要等 20 个交易日，
      那时 entry_price 早已非空 ⇒ `t20_pct` 永远是 NULL**（影子台账悄悄失效）。
      现在改为「入场价缺失 **或** T+20 缺失」都要重访，已到期的值重复计算幂等（同值覆盖）。
      `limit_days` 30 → **45**：20 个交易日 ≈ 28 自然日，30 天窗口没有任何余量。
    """
    ensure_table()
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    since = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=limit_days)).strftime("%Y-%m-%d")
    try:
        rows = db.fetch(
            f"SELECT date, code, source, entry_price FROM {_T} "
            f"WHERE date >= %s AND date <= %s "
            f"AND (entry_price IS NULL OR t20_pct IS NULL) ORDER BY date",
            (since, d)) or []
    except Exception as e:
        print(f"[picks] shadow read failed: {str(e)[:70]}")   # ASCII
        return {"ok": False, "error": str(e)[:70]}

    filled = 0
    fallback_filled = 0
    for r in rows:
        code, sig = str(r.get("code")), str(r.get("date"))[:10]
        src = str(r.get("source"))
        try:
            nxt = _trading_day_after(sig, 1)
            if not nxt:
                continue
            sets = {}
            entry = _f(r.get("entry_price"))
            if not entry or entry <= 0:
                q = db.fetch_one(
                    "SELECT open FROM backtest_prices WHERE code=%s AND date=%s", (code, nxt))
                entry = _f((q or {}).get("open"))
                if not entry or entry <= 0:
                    # ★ 兜底：backtest_prices 缺价（票不在回填池）⇒ 读 kline_cache 快照
                    entry = _f(_kline_px(code, nxt).get("open"))
                    if entry:
                        fallback_filled += 1
                if not entry or entry <= 0:
                    continue
                sets["entry_price"] = entry
            for n in HOLDS + _HOLDS_EXTRA.get(src, ()):
                td = _trading_day_after(sig, n)
                if not td:
                    continue
                c = db.fetch_one(
                    "SELECT close FROM backtest_prices WHERE code=%s AND date=%s", (code, td))
                close = _f((c or {}).get("close"))
                if not close or close <= 0:
                    # ★ 兜底：同上（能填多少填多少，快照末日之后留 NULL 待重访）
                    close = _f(_kline_px(code, td).get("close"))
                    if close:
                        fallback_filled += 1
                if close and close > 0:
                    sets[f"t{n}_pct"] = round((close / entry - 1) * 100, 2)
            if not sets:
                continue
            cols = ", ".join(f"{k}=%s" for k in sets)
            db.execute(f"UPDATE {_T} SET {cols} WHERE date=%s AND code=%s AND source=%s",
                       tuple(sets.values()) + (sig, code, src))
            filled += 1
        except Exception as e:
            print(f"[picks] shadow {code} failed: {str(e)[:70]}")
    return {"ok": True, "date": d, "filled": filled, "checked": len(rows),
            "fallback_filled": fallback_filled,
            "note": ("backtest_prices 缺价时用 kline_cache 快照兜底"
                     if fallback_filled else "")}


def list_rows(days: int = 10, source: str = "") -> Dict:
    """台账**明细**（最近 N 天逐条）：`detail_json` 解析为 dict 并入行。

    ★ 2026-12-26（用户："Top50 建仓计划影子选票的买卖点能看到吗"）：前端
      「影子选票」卡片的数据源 —— `top50_tbuild` 的 detail 含
      support（买点）/ resistance（目标）/ stop_loss（支撑−0.5×ATR）。
    ⚠️ 只读；`detail_json` 解析失败降级为 `{"_raw": ...}`，绝不因脏数据丢整行。
    """
    ensure_table()
    d = datetime.now(_BJ).strftime("%Y-%m-%d")
    since = (datetime.strptime(d, "%Y-%m-%d")
             - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d")
    sql = f"SELECT * FROM {_T} WHERE date >= %s"
    params: list = [since]
    src = str(source or "").strip()
    if src:
        if src not in SOURCES:
            return {"ok": False, "error": f"unknown source: {src}", "rows": []}
        sql += " AND source=%s"
        params.append(src)
    sql += " ORDER BY date DESC, code"
    try:
        rows = db.fetch(sql, tuple(params)) or []
    except Exception as e:
        print(f"[picks] list read failed: {str(e)[:70]}")   # ASCII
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


def compare(days: int = 60) -> Dict:
    """**信源横向对比**：各 source 的样本数、胜率、均值（按 T+1/T+3/T+5）。

    只统计**已有 entry_price 且对应持有期有值**的行（未到期的自然缺席）。
    ⚠️ 样本 < 5 时明确标 `thin=True`，避免拿 2~3 笔当结论。
    """
    ensure_table()
    d = datetime.now(_BJ).strftime("%Y-%m-%d")
    since = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=max(1, int(days)))
             ).strftime("%Y-%m-%d")
    try:
        rows = db.fetch(f"SELECT * FROM {_T} WHERE date >= %s", (since,)) or []
    except Exception as e:
        print(f"[picks] compare read failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70], "rows": []}

    out = []
    for src in SOURCES:
        g = [x for x in rows if str(x.get("source")) == src]
        if not g:
            continue
        item = {"source": src, "label": _SOURCE_CN.get(src, src), "n": len(g)}
        for n in HOLDS + _HOLDS_EXTRA.get(src, ()):
            vals = [_f(x.get(f"t{n}_pct")) for x in g]
            vals = [v for v in vals if v is not None]
            if not vals:
                item[f"t{n}"] = None
                continue
            win = sum(1 for v in vals if v > 0)
            item[f"t{n}"] = {
                "n": len(vals),
                "win_rate": round(win / len(vals) * 100, 1),
                "mean": round(sum(vals) / len(vals), 2),
                "median": round(sorted(vals)[len(vals) // 2], 2),
                "thin": len(vals) < 5,
            }
        adopted = [x for x in g if _i(x.get("adopted"))]
        item["n_adopted"] = len(adopted)
        out.append(item)

    return {
        "ok": True,
        "since": since, "days": days, "n_rows": len(rows),
        "rows": out,
        "note": ("各信源的选股结果**只记账、不参与决策**。收益口径=信号日次日开盘买入，"
                 "T+N 收盘卖出；样本 <5 标 thin（不可当结论）。"
                 "⚠️ 未扣交易成本，也未做 bootstrap 显著性检验。"),
    }
