"""
================================================================================
【文件作用】每日 A 股大盘日报（盘后 16:20 自动生成）
================================================================================

定位：
  与三段"快讯复盘"(run_review)互补——快讯复盘偏事件流；本日报聚焦
  「全市场 + 系统状态 + 用户持仓 + 模拟盘」的体系化复盘。

组成（1-3 部分为硬数据直填 DB，LLM 不参与 → 保证准确；仅第 4 部分 LLM 解读）：
  1. 今日市场脉冲：外围环境 + 指数结构 + ETF + 样本宽度（market_snapshot）
  2. 系统状态：regime 判定与权重 / 评分榜 Top10 及较昨日变化 / 板块资金流 / 战法命中 / 模拟盘
  3. 你的持仓：现价 / 浮盈亏（DB user_portfolio × 实时行情）
  4. LLM 解读：今日主线 → 板块逻辑 → 明日预案 → 持仓观察（R1 单次调用，受日熔断保护）

评审驱动改进（2026-09-03）：
  - 外围环境必须纳入（macro_snapshot 已有）
  - 指数结构 vs 个股结构必须分离（防"指数红=没跌"的误导）
  - 样本范围必须标注（3230 只是有效交易样本，非全 A 5300+）
  - ETF 缺失时明确警示信号可信度下降
  - 模拟盘增加盈亏率/仓位/标的明细
  - LLM 不给买卖指令，但给观察要点+关键位
================================================================================
"""

from __future__ import annotations  # 兼容 Python 3.9（Render/Docker）：允许 -> dict | None 注解

import json
import os
from datetime import datetime

from app import benchmarks
from app.database import db
from app.flash import rules, store

_REVIEWS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reviews")


def ensure_table():
    db.execute("""
        CREATE TABLE IF NOT EXISTS daily_reports (
            date TEXT PRIMARY KEY,
            markdown TEXT,
            created_at TEXT
        )
    """)


def _now() -> str:
    return rules.beijing_now().isoformat()


def _today() -> str:
    return rules.beijing_now().strftime("%Y-%m-%d")


def _yesterday_trading_day() -> str:
    """最近的上一交易日（跳过周末；节假日以 date 字符串近似）。"""
    d = rules.beijing_now().date()
    for _ in range(7):
        d = d - __import__("datetime").timedelta(days=1)
        if d.weekday() < 5:
            return d.strftime("%Y-%m-%d")
    return ""


# ──────────────────────────────────────────────────────────────
#  1. 今日市场脉冲（硬数据：外围 + 指数结构 + ETF + 样本宽度）
# ──────────────────────────────────────────────────────────────
def _macro_snapshot() -> dict:
    """宏观快照（含外围环境），失败返回空 dict。"""
    try:
        from app.macro import get_macro_snapshot
        return get_macro_snapshot() or {}
    except Exception:
        return {}


def _etf_pulse() -> list:
    """关键 ETF 收盘涨跌（跟踪指数代理）。

    ★ 字段修正：get_etf_quotes() 返回的涨跌幅字段是 `change`（不是 change_pct），
      旧代码读 change_pct 恒为 None → ETF 区块一直空。此处优先读 change，兼容 change_pct。
    ★ 盘后兜底：实时源取不到（腾讯盘后偶发空）时回退 store.load_etf_close() 收盘快照。
    """
    from app.signals import tracker
    market = tracker.get_market_data(force=True)
    holdings = market.get("holdings") or []
    if not holdings:
        close = store.load_etf_close()
        holdings = close.get("holdings") or []
    out = []
    for h in holdings:
        p = h.get("price") or 0
        c = h.get("change")
        if c is None:
            c = h.get("change_pct")  # 兼容旧字段
        if p > 0 and c is not None:
            out.append({"name": h.get("name"), "price": p, "change_pct": c})
    return sorted(out, key=lambda x: x["change_pct"], reverse=True)


def _breadth() -> dict:
    """样本宽度：来自收盘行情快照（market_snapshot）。字段缺失自动降级。"""
    snap = store.load_market_snapshot()
    stocks = snap.get("stocks") or {}
    items = list(stocks.values()) if isinstance(stocks, dict) else list(stocks)
    total = len(items)
    if not total:
        return {}
    up = down = flat = 0
    chgs = []
    for s in items:
        if not isinstance(s, dict):
            continue
        c = s.get("change_pct")
        if c is None:
            c = s.get("pct_chg") or s.get("pct")
        if c is None:
            continue
        c = float(c)
        chgs.append(c)
        if c > 0:
            up += 1
        elif c < 0:
            down += 1
        else:
            flat += 1
    return {
        "total": total, "up": up, "down": down, "flat": flat,
        "avg": round(sum(chgs) / len(chgs), 2) if chgs else None,
        "saved_at": snap.get("saved_at", ""),
    }


# ──────────────────────────────────────────────────────────────
#  2. 系统状态（硬数据）
# ──────────────────────────────────────────────────────────────
def _regime() -> dict:
    try:
        from app.backtest.market_regime import (
            get_regime_cache, get_regime_description, restore_regime_cache_from_db)
        c = get_regime_cache()
        if not c or not c.get("state"):
            restore_regime_cache_from_db()
            c = get_regime_cache()
        if not c or not c.get("state"):
            return {}
        detail = c.get("detail") or {}
        return {
            "date": c.get("date"), "state": c.get("state"),
            "desc": get_regime_description(c.get("state")),
            "weights": c.get("weights"),
            "adx": detail.get("adx"), "ma_trend": detail.get("ma_trend"),
            "vol_ratio": detail.get("volume_ratio_20d"),
        }
    except Exception:
        return {}


def _ranking_top(limit: int = 10) -> list:
    """今日 Top N 评分快照 + 昨日同股分差。"""
    out = []
    today = _today()
    yesterday = _yesterday_trading_day()
    rows = db.fetch(
        "SELECT rank_date, code, name, total_score, price, dimensions_json "
        "FROM ranking_history WHERE rank_date = %s AND dimensions_json != '' "
        "ORDER BY rank_pos ASC LIMIT %s", (today, limit))
    prev = {}
    if yesterday:
        ph = ",".join(["%s"] * len([r for r in rows]))
        if rows:
            codes = [r["code"] for r in rows]
            p_rows = db.fetch(
                "SELECT code, total_score FROM ranking_history "
                f"WHERE rank_date = %s AND code IN ({ph})", (yesterday, *codes))
            prev = {r["code"]: r["total_score"] for r in (p_rows or [])}
    for r in rows or []:
        dims = {}
        try:
            dims = json.loads(r.get("dimensions_json") or "{}")
        except Exception:
            pass
        old = prev.get(r["code"])
        out.append({
            "rank": len(out) + 1, "code": r["code"], "name": r.get("name") or r["code"],
            "total": r.get("total_score"), "price": r.get("price"),
            "delta": round((r.get("total_score") or 0) - old, 1) if old is not None else None,
            "quality": dims.get("质量"), "growth": dims.get("成长"),
        })
    return out


def _sector_flow() -> list:
    try:
        from app.eastmoney import get_sector_flow
        rows = get_sector_flow("industry", limit=40) or []
        return [{"name": r.get("name"), "change_pct": r.get("change_pct"),
                 "net_inflow": r.get("net_inflow")} for r in rows]
    except Exception:
        return []


def _strategy_cn_map() -> dict:
    """英文 key → 中文名（唯一映射源 `app.strategies.list_strategies`）。"""
    try:
        from app.strategies import list_strategies
        return {c["name_en"]: (c.get("name") or c["name_en"]) for c in list_strategies()}
    except Exception:
        return {}


def _strategy_scan(day: str = None) -> list:
    """当日各战法的**实际信号数** + 前 3 只样本（中文名）。

    ★★ 2026-10-28（用户："为什么是 advance2retreat1×1…改为中文"）：
      ① 原实现 `COUNT(*)` —— 而 `strategy_results` 是**每战法一行**（`results_json` 存数组）
         ⇒ 计数恒为 1（实测 10-27：dragon_turnaround 实际 10 只却显示 ×1）；
      ② `strategy_name` 直接展示英文 key；
      ③ 0 信号的战法也列出来（10 个里 7 个是 0），把真正的命中淹没了。
      ⇒ 现在：n = `len(results_json)`、中文名、**只列有信号的**、按信号数降序。
      另外 `day` 由调用方传入（`build_data_md(date)`），避免跨午夜时查错日期。
    """
    day = str(day or _today())[:10]
    try:
        rows = db.fetch(
            "SELECT strategy_name, results_json FROM strategy_results WHERE scan_date = %s",
            (day,))
        cn = _strategy_cn_map()
        out = []
        for r in rows or []:
            arr = []
            try:
                arr = json.loads(r.get("results_json") or "[]") or []
            except Exception:
                pass
            if not arr:
                continue                      # 0 信号不展示（不是"没扫"，`skipped_waf` 另有标记）
            names = [str(s["name"]) for s in arr[:3]
                     if isinstance(s, dict) and s.get("name")]
            key = str(r.get("strategy_name") or "")
            out.append({"name": cn.get(key, key), "n": len(arr), "samples": names})
        out.sort(key=lambda x: -x["n"])
        return out
    except Exception:
        return []


def _push_status_md() -> str:
    """战法推送状态 + 静默绩效行（PLAN_2026-09-12 §3b#7：把"不交易"变成可度量绩效）。

    - 白名单空集 = **静默（合法输出）**：报判据 + regime + "空仓 vs 沪深300
      近 5 交易日"对照，让"这周什么都没推"成为可检验的绩效而非沉默。
    - 白名单非空：一行列出当前白名单（非白名单战法只攒样本不推送）。
    任何异常返回 ""，不阻塞日报。
    """
    try:
        from app.strategies.recommendation import whitelist_status
        st = whitelist_status()
        wl = st.get("list") or []
        crit = st.get("criterion") or "win_rate"
        # ★ 2026-09-13 §3b#6：半衰期告警（后半段胜率 < 前半段 50%）随推送状态一并展示
        alerts = st.get("alerts") or []
        alert_txt = ""
        if alerts:
            alert_txt = ("\n- ⚠️ **战法半衰期告警**（后半段胜率 < 前半段 50%）："
                         + "；".join(alerts))
        if wl:
            return (f"- **战法推送白名单**：{'、'.join(wl)}（判据={crit}；"
                    f"非白名单战法信号只攒样本不推送）{alert_txt}")
        # 静默分支：regime + 空仓对照
        regime = ""
        try:
            row = db.fetch_one("SELECT state FROM market_regime_history "
                               "ORDER BY date DESC LIMIT 1")
            regime = (row or {}).get("state") or ""
        except Exception:
            pass
        # ★★ 2026-09-29（P0 基准错配修复）：空仓对照**双基准** —— 只对照沪深300 会
        #   「跑赢大盘仍绝对亏损」（阴跌市里中小盘跌更多）+ 超额被风格暴露污染；
        #   中证1000 更贴近中小盘持仓风格 ⇒ 两个都报，并加防误读。
        #   ★ 口径收敛（同日，用户："做 #1"）：**改走 `app.benchmarks` 唯一事实源** ——
        #     同一"首末收盘算收益"公式原先在日报/周复盘/性能页/归因共 **4 处**各写一份
        #     （当天新造的债）⇒ 抽出统一；本处原为倒序 LIMIT 实现，已由
        #     `benchmarks.recent_dual` 原样保留该取数方式。
        #   ⚠️ 回填完成前 `zz1000` 为 None ⇒ 静默跳过（**缺失 ≠ 0**）。
        _bench = benchmarks.recent_dual(5)
        b300, b1000 = _bench.get("hs300"), _bench.get("zz1000")
        bench_txt = ""
        if b300 is not None or b1000 is not None:
            parts = []
            if b300 is not None:
                parts.append(f"沪深300 {b300:+.2f}%（空仓超额 {-b300:+.2f}）")
            if b1000 is not None:
                parts.append(f"中证1000 {b1000:+.2f}%（空仓超额 {-b1000:+.2f}）")
            bench_txt = (f" · 空仓对照（近 5 交易日）：{' ｜ '.join(parts)}"
                         f" —— ⚠️ 跑赢≠赚钱（可能仍绝对亏损）；"
                         f"中证1000 更贴近中小盘持仓风格")
        regime_txt = f" · regime={regime}" if regime else ""
        return (f"- **战法推送：静默**（动态白名单空集 · 判据={crit}{regime_txt}）"
                f"{bench_txt}{alert_txt}")
    except Exception:
        return ""


def _paper_summary() -> dict:
    try:
        holding = db.fetch_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost), 0) AS cost "
            "FROM paper_positions WHERE status = 'holding'")
        closed = db.fetch_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(pnl_amount), 0) AS pnl "
            "FROM paper_positions WHERE status = 'closed' AND exit_date = %s", (_today(),))
        acc = db.fetch_one("SELECT * FROM paper_account WHERE id = 1")
        nav = (acc or {}).get("nav") or 0
        init = (acc or {}).get("initial_capital") or 1
        # 当日已平仓标的明细
        closed_rows = db.fetch(
            "SELECT code, name, pnl_amount, exit_reason "
            "FROM paper_positions WHERE status = 'closed' AND exit_date = %s", (_today(),))
        return {
            "holding": (holding or {}).get("n") or 0,
            "cost": (holding or {}).get("cost") or 0,
            "closed_today": (closed or {}).get("n") or 0,
            "pnl_today": (closed or {}).get("pnl") or 0,
            "realized": (acc or {}).get("realized_pnl"),
            "nav": nav,
            "nav_pct": round((nav - init) / init * 100, 2) if init else None,
            "closed_list": [{"code": r["code"], "name": r.get("name") or r["code"],
                             "pnl": r.get("pnl_amount"), "reason": r.get("exit_reason") or ""}
                            for r in (closed_rows or [])],
        }
    except Exception:
        return {}


# ──────────────────────────────────────────────────────────────
#  3. 用户持仓（硬数据：DB × 实时行情，按 code 聚合）
# ──────────────────────────────────────────────────────────────
def _portfolio() -> list:
    try:
        # ★ 2026-09-17：user_portfolio 多用户表 —— 此前全表读会让日报混入
        #   **别的账号**的持仓。统一走 portfolio_scope 的主用户口径。
        from app.portfolio_scope import portfolio_where
        _w, _p = portfolio_where()
        rows = db.fetch(
            f"SELECT * FROM user_portfolio {_w} ORDER BY created_at DESC", _p)
        if not rows:
            return []
        codes = [str(r["code"]) for r in rows]
        quotes = {}
        try:
            from app.tencent import get_stocks_batch
            for q in (get_stocks_batch(codes) or []):
                if q and q.get("code"):
                    quotes[str(q["code"])] = q
        except Exception:
            pass
        agg = {}
        for r in rows:
            code = str(r["code"])
            cost = float(r.get("cost") or 0)
            shares = int(r.get("shares") or 0)
            cur = agg.setdefault(code, {"name": r.get("name") or code,
                                        "shares": 0, "total_cost": 0.0, "note": ""})
            cur["shares"] += shares
            cur["total_cost"] += cost * shares
            if r.get("note"):
                cur["note"] = str(r["note"])[:30]
        out = []
        for code, cur in agg.items():
            q = quotes.get(code) or {}
            price = float(q.get("price") or 0)
            cost = cur["total_cost"] / cur["shares"] if cur["shares"] else 0.0
            pnl_pct = round((price - cost) / cost * 100, 2) if cost and price else None
            out.append({
                "code": code, "name": cur["name"], "shares": cur["shares"],
                "cost": round(cost, 3), "price": price, "pnl_pct": pnl_pct,
                "note": cur["note"],
            })
        out.sort(key=lambda x: (x["pnl_pct"] if x["pnl_pct"] is not None else 0))
        return out
    except Exception:
        return []


# ──────────────────────────────────────────────────────────────
#  组装：硬数据 markdown（1-3 部分）
# ──────────────────────────────────────────────────────────────
def _fmt_money(v) -> str:
    try:
        return f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return "-"


def _fmt_pct(v) -> str:
    try:
        return f"{float(v):+.2f}%"
    except (TypeError, ValueError):
        return "-"


def _northbound() -> dict:
    """北向资金当日净流入（收盘后取最终值），失败或**已停止披露**时返回空 dict。

    ★ 2026-09-19：交易所 **2024-05-13 起取消北向盘中/当日净流入披露**，东财接口
      存活但**恒返回 0**（`flash/intraday_alerts.py` 已记载"属死数据"，
      `macro.py` 也已按 `if nb.get("total_net"):` 做真值判断）。
      但日报这里**漏了这一层**：`get_northbound()` 会返回非空 dict ⇒ 走 `if nb:`
      ⇒ 把 0 渲染成「**+0.0亿**」⇒ **看起来像"零流入"，实际是"没有数据"**。
      这不只是难看：`_SYSTEM` 里还写着"北向大幅净流出>5亿时必须指出外资离场风险"，
      而该值**永远不会触发** ⇒ 既误导读者也让 LLM 无据可依。
      ⇒ 这里把「总净流入与序列**全为 0**」判为**不可用**，让上层走"已停止披露"分支。
    """
    try:
        from app.eastmoney import get_northbound
        nb = get_northbound()
        if not nb:
            return {}
        series = nb.get("series") or []
        total = nb.get("total_net") or 0
        # ★ 死数据判定：总量为 0 且序列全 0 ⇒ 判为不可用（而非"零流入"）
        if not total and not any((p.get("total_net") or 0) for p in series):
            return {}
        # 取 series 最后一根作为收盘最终值（休市时也是当日最终）
        if series:
            last = series[-1]
            return {
                "time": last.get("time"),
                "sh_net": last.get("total_net", 0),  # series 里只有 total_net
                "total_net": nb.get("total_net", 0),
                "series_len": len(series),
            }
        return {
            "time": nb.get("time"),
            "sh_net": nb.get("sh_net", 0),
            "sz_net": nb.get("sz_net", 0),
            "total_net": nb.get("total_net", 0),
        }
    except Exception:
        return {}


def _mainforce_summary() -> dict | None:
    """当日主力行为汇总（mainforce_state 日批表，17:30 刷新）。"""
    try:
        from app.database import db
        rows = db.fetch("""
            SELECT code, name, phase, signal, flow5_amt, chip_json,
                   (SELECT MAX(date) FROM mainforce_state) AS snap_date
            FROM mainforce_state
            WHERE date = (SELECT MAX(date) FROM mainforce_state)
        """)
        if not rows:
            return None
        dist, accum = [], []
        for r in rows:
            item = {"code": r["code"], "name": r.get("name") or r["code"],
                    "phase": r.get("phase"), "flow5": r.get("flow5_amt")}
            if r["signal"] == "distribution":
                dist.append(item)
            elif r["signal"] == "accum":
                accum.append(item)
        return {"date": str(rows[0].get("snap_date") or ""),
                "total": len(rows), "dist": dist, "accum": accum}
    except Exception as e:
        print(f"[daily_report] 主力行为汇总失败: {e}")
        return None


def _lhb_summary() -> dict | None:
    """今日龙虎榜（评分池内上榜，zzshare 源 lhb_history）。"""
    try:
        from app.database import db
        rows = db.fetch("""
            SELECT code, name, date, net_buy, quote_change, up_reason
            FROM lhb_history WHERE date = (SELECT MAX(date) FROM lhb_history)
            ORDER BY net_buy DESC
        """)
        if not rows:
            return None
        return {"date": str(rows[0].get("date")),
                "items": [{"code": r["code"], "name": r.get("name") or r["code"],
                           "net_buy": float(r.get("net_buy") or 0),
                           "chg": float(r.get("quote_change") or 0),
                           "reason": (r.get("up_reason") or "")[:24]} for r in rows]}
    except Exception as e:
        print(f"[daily_report] 龙虎榜汇总失败: {e}")
        return None


def _holdings_radar() -> list:
    """
    持仓矛盾影响（先知雷达·持仓顾问）：
    主力行为信号（mainforce_state）× L3 财报断层 × 用户持仓 交叉扫描。
    只输出有信号/预警的持仓（无信号的不占版面）。
    """
    pos = _portfolio()
    if not pos:
        return []
    codes = [p["code"] for p in pos]
    try:
        from app.mainforce.state import load_latest
        mf = load_latest(codes)
    except Exception:
        mf = {}

    # L3 财报断层样本（代码级匹配）
    gap_codes = set()
    try:
        from app.contradictions.store import load_contradictions
        items = load_contradictions(level="L3")
        if items:
            metrics = (items[0].get("evidence") or {}).get("metrics") or {}
            for s in (metrics.get("ocf_ni_gap_samples") or []):
                gap_codes.add(s.get("code"))
            for s in (metrics.get("goodwill_risk_samples") or []):
                gap_codes.add(s.get("code"))
    except Exception:
        pass

    out = []
    for p in pos:
        code = p["code"]
        pnl = p.get("pnl_pct")
        flags, advice = [], "持有观察"
        m = mf.get(code)
        if m and m.get("signal") == "distribution":
            flags.append("⚠️ 出货嫌疑（高位高获利+主力流出）")
            advice = "利用反弹减仓" if (pnl or 0) > 0 else "持有观望，不补仓"
        elif m and m.get("signal") == "accum":
            flags.append("🎯 吸筹区（低位筹码密集+主力净流入）")
            advice = "主力吸筹区，持有跟踪"
        if code in gap_codes:
            flags.append("⚠️ 财报断层（有利润但经营现金流为负）")
            advice = "盈利质量预警，反弹减仓规避财报季"

        # 建议仓位（买入三条件规则化：主力筹码 × regime，mainforce/trade_gate）
        try:
            from app.mainforce.trade_gate import evaluate
            g = evaluate(code, mf=m)
            if g.get("active"):
                advice += f"（建议仓位 {g['position_pct']}%/{g['position_label']}）"
        except Exception:
            pass
        # 环境传导链（宏观→市场→板块→个股）
        try:
            from app.mainforce.confluence import confluence_for_stock, confluence_line
            advice += " " + confluence_line(confluence_for_stock(code, mf=m))
        except Exception:
            pass
        if flags:
            out.append({**p, "flags": flags, "advice": advice})
    return out


def build_data_md(date: str = None) -> str:
    """组装硬数据 markdown。

    ★ 2026-09-27：新增 `date`（**交易日**，由 `run_daily_report` 传入）——
      事件信号小节要按同一日期读 `market_events` **落库行**：日报由日批与
      Render 调度器**双写**（日批会覆盖），而日批环境**无实时行情缓存**
      ⇒ 只能读表，不能调 `get_event_signal()`（否则日批版本会把该小节抹掉）。
    """
    lines = []
    add = lines.append

    # ── 1 市场脉冲 ──
    add("## 一、今日市场脉冲\n")

    # 1a 外围环境（macro_snapshot）
    macro = _macro_snapshot()
    panel = macro.get("panel") or {}
    direction = macro.get("direction") or {}
    derived = macro.get("derived") or {}
    add("### 1.1 外围环境\n")
    if panel:
        brent = panel.get("brent", {})
        nikkei = panel.get("nikkei", {})
        nasdaq = panel.get("nasdaq", {})
        us10 = panel.get("us10y", {})
        us30 = panel.get("us30y", {})
        dxy = panel.get("dxy", {})
        parts = []
        if nikkei.get("change_pct") is not None:
            parts.append(f"日经 {nikkei['change_pct']:+.2f}%")
        # ★ 2026-11-05：**"韩国无直接代码"这句话已经过时** —— 面板早有 `kospi`
        #   （东财 `100.KS11`，见 macro.py 的 `_EM_MAP`），只是没人在这里读。
        #   为什么要放进日报：KOSPI 里三星+海力士占 25~30%，它是**全球存储链最灵敏的
        #   温度计**。11-05 单日 -5.28%、同期 A 股半导体两天 +13% —— 这个背离是当天
        #   最重要的盘面事实，日报不写就等于漏掉了。详见 `cross_market_watch`。
        kospi = panel.get("kospi") or {}
        if kospi.get("change_pct") is not None:
            parts.append(f"韩国KOSPI {kospi['change_pct']:+.2f}%")
        tags = macro.get("tags") or []
        global_bear = [t for t in tags if t.get("group") == "global" and t.get("direction") == "bear"]
        if global_bear:
            parts.append("全球风险偏好承压（" + "、".join(t.get("tag", "") for t in global_bear[:2]) + "）")
        if brent.get("price"):
            parts.append(f"布伦特 ${brent['price']:.2f}（{_fmt_pct(brent.get('change_pct'))}）")
        if us10.get("price"):
            parts.append(f"10Y美债 {us10['price']:.2f}%（{derived.get('us10y_bp_change', 0):+.0f}bp）")
        if us30.get("price"):
            parts.append(f"30Y美债 {us30['price']:.2f}%")
        if dxy.get("price"):
            parts.append(f"美元指数 {dxy['price']:.2f}")
        if parts:
            add("- " + " ｜ ".join(parts))
        else:
            add("- 外围数据暂缺（macro 面板未就绪）")
    else:
        add("- 外围数据暂缺（macro 面板未就绪）")
    # 方向分一句话
    if direction.get("level"):
        add(f"- 宏观方向分：**{direction['level']}**（{direction.get('score', '-')} 分）"
            f"{' → A股承压' if direction.get('score', 0) < 0 else ''}")

    # 1b 指数结构 vs 个股结构（必须分离，防误导）
    add("\n### 1.2 指数与个股结构\n")
    etf = _etf_pulse()
    # 取沪深300/创业板/中证1000代理指数表现
    idx_map = {"沪深300ETF": "沪深300", "创业板ETF": "创业板", "中证1000ETF": "中证1000",
               "中证500ETF": "中证500", "科创板50ETF": "科创50"}
    idx_perf = []
    for e in etf:
        alias = idx_map.get(e["name"])
        if alias:
            idx_perf.append(f"{alias} {e['change_pct']:+.2f}%")
    if idx_perf:
        add(f"- 指数表现：{' ｜ '.join(idx_perf)}")
    else:
        add("- 指数表现：ETF 数据缺失，指数层面无法验证")

    breadth = _breadth()
    if breadth.get("total"):
        ratio = round(breadth["up"] / max(1, breadth["down"]), 2)
        add(f"- 个股样本（有效交易）：{breadth['total']} 只 ｜ "
            f"涨 {breadth['up']} / 跌 {breadth['down']} / 平 {breadth['flat']} "
            f"｜ 涨跌比 {ratio} ｜ 平均 {breadth['avg']:+.2f}%"
            f"（快照 {breadth.get('saved_at', '')[:16]}）")
        # 关键结构判断：指数红 vs 个股绿
        if idx_perf:
            # 简单判断：若任一主要指数微红/涨但个股平均跌 → 权重护盘
            any_up = any("+" in p for p in idx_perf)
            avg_neg = (breadth.get("avg") or 0) < 0
            if any_up and avg_neg:
                add("- ⚠️ **结构失真**：指数红 / 个股平均绿 = 权重股护盘，小票失血。"
                    "这不是健康市场，是磨底期典型特征。")
    else:
        add("- 个股样本数据暂缺（收盘快照未就绪）")

    # 1c 北向资金（收盘最终值）
    add("\n### 1.3 北向资金\n")
    nb = _northbound()
    if nb:
        total = nb.get("total_net") or 0
        sh = nb.get("sh_net") or 0
        sz = nb.get("sz_net") or 0
        sign = "+" if total >= 0 else ""
        add(f"- 当日净流入：**{sign}{total/1e8:.1f}亿**（沪 {sh/1e8:+.1f}亿 / 深 {sz/1e8:+.1f}亿）"
            f"（收盘 {nb.get('time', '-')}）")
        if total > 5e8:
            add("- 北向大幅净流入，外资态度积极")
        elif total < -5e8:
            add("- ⚠️ 北向大幅净流出，外资离场信号")
    else:
        # ★ 2026-09-19：**用户拍板按「已停止披露」处理**，不再尝试接入（附探测依据）。
        #   实测探测确认：北向净流入在**盘中与盘后都不提供了** ——
        #     · kamt.rtmin / kamt.kline（push2his）：净流入列**恒为 0**
        #     · RPT_MUTUAL_DEAL_HISTORY 的 001/003/005（北向）：
        #       FUND_INFLOW / NET_DEAL_AMT / BUY_AMT / SELL_AMT **全部 null**，只剩 DEAL_AMT（成交额）
        #       （对照组：006/002/004 南向的净买入字段**完整保留** ⇒ 南北向被区别对待）
        #     · RPT_MUTUAL_QUOTA_HISTORY：接口已废（空响应）
        #   ⇒ 只剩「北向成交总额」，而**成交额 ≠ 净流入**（买卖各 500 也是大成交额、却零流入）
        #     ⇒ 信息价值不足，不值得为此接新数据源 ⇒ 明确标注"已停止披露"。
        add("- 北向当日净流入：**已停止披露**"
            "（交易所 2024-05-13 起取消该口径；经实测，盘中与盘后的净流入均不再提供，"
            "仅余成交总额，而成交额不等于净流入）。"
            "外资态度请参考 A50 / 离岸人民币 / 恒生科技（更即时），杠杆态度见 1.3b 两融。")

    # 1.3b 两融与情绪（金十：两融明细 + 情绪温度计，数据层补充的"融资+散户情绪"）
    try:
        from app.flash.margin_sentiment import margin_line, sentiment_line
        m_line, s_line = margin_line(), sentiment_line()
        if m_line or s_line:
            add("\n### 1.3b 两融与情绪温度计\n")
            if m_line:
                add(f"- {m_line}")
            if s_line:
                add(f"- {s_line}")
    except Exception as e:
        print(f"[daily_report] 两融/情绪小节失败: {e}")

    # 1d ETF 关键资产 + 缺失警示
    add("\n### 1.4 ETF 关键资产\n")
    if etf:
        add("| 资产(ETF) | 现价 | 涨跌幅 |")
        add("|---|---|---|")
        for e in etf[:10]:
            add(f"| {e['name']} | {e['price']:.3f} | {e['change_pct']:+.2f}% |")
    else:
        add("> ⚠️ **ETF 行情未取到**（可能为休市/数据源暂不可用）。"
            "今日 ETF 相关信号可信度下降，建议以个股层面数据为主。")

    # 1e 事件驱动信号（E2 政策脉冲 / E1 冰点）—— ★ 读 `market_events` 落库行
    #    ⚠️ 不调 `get_event_signal()`：日报双写者中**日批无行情缓存**，若日批后写
    #    会把该小节抹掉（详见 build_data_md docstring）。
    try:
        _d = date or _today()
        row = None
        _used = None
        for _cand in (_d, _yesterday_trading_day()):
            row = db.fetch_one(
                "SELECT date, up_ratio, limit_up, limit_down, "
                "e1_capitulation, e2_policy_surge, e4_limit_surge, limit_up_ma20 "
                "FROM market_events WHERE date = %s",
                (_cand,))
            if row:
                _used = _cand
                break
        # ★★ 2026-11-24（用户指出："日报里的涨停 146 是昨日的"）：
        #   回退到上一交易日时**必须显式标注数据日期** —— 原实现静默回退，
        #   标题却在「一、今日市场脉冲」下，读起来就是当天数据 ⇒ 日期错位。
        #   实测：11-24 日报显示 11-23 的涨停 146，用户一眼看出不对。
        stale = (f"- ⚠️ **数据日期 {_used}**：{_d} 的事件快照尚未落库，"
                 f"以下为上一交易日的信号\n") if (_used and _used != _d) else ""
        if row and row.get("e2_policy_surge"):
            from app.events.signal import E2_STATS, EXEC_STATS
            s = E2_STATS
            _dd = (s.get("by_regime") or {}).get("defensive") or {}
            add("\n### 1.5 事件信号（E2 政策脉冲）\n")
            if stale:
                add(stale)
            add(f"- ⚡ **触发**：涨家数占比 {row.get('up_ratio', 0):.1%}、"
                f"涨停 {row.get('limit_up')} 家")
            add(f"- 历史同态（{s['n']} 天 / {s['n_clusters']} 个独立簇）：后 20 日全市场等权 "
                f"**+{s['h20_mean']}%**（基准 +{s['h20_base']}%，胜率 {s['h20_win']}%）；"
                f"防御期内增量 +{_dd.get('diff')}pp（n={_dd.get('n')}）")
            _t = (EXEC_STATS.get("targets") or [{}])[0]
            if _t:
                add(f"- 历史同态可执行参考（T+1 开盘买、持 20 日、已扣 0.3% 成本）："
                    f"**{_t.get('name')}({_t.get('etf')}) +{_t.get('net_edge')}pp**"
                    f"（P={_t.get('p')}，n={_t.get('n')}）")
            add("- ⚠️ **历史统计参考，非投资建议**；本信号不进决策链（不改市况/仓位/闸门）")
        elif row and row.get("e4_limit_surge"):
            from app.events.signal import E4_STATS as _E4S
            add("\n### 1.5 事件信号（E4 涨停家数激增）\n")
            if stale:
                add(stale)
            add(f"- 🔥 **触发**：涨停 {row.get('limit_up')} 家 > 2.0×滚动20日均值"
                f"（{row.get('limit_up_ma20')}）")
            add(f"- 历史同态（时间切分样本外）：**{_E4S['target']}** 持 {_E4S['hold_days']} 日 "
                f"训练段 +{_E4S['train']['edge_pp']}pp / 样本外 +{_E4S['test']['edge_pp']}pp"
                f"（P={_E4S['test']['p']}）")
            add(f"- ⚠️ **历史统计参考，非投资建议**；本信号不进决策链（不改市况/仓位/闸门）")
        elif row and row.get("e1_capitulation"):
            add("\n### 1.5 事件信号（E1 冰点）\n")
            if stale:
                add(stale)
            add(f"- ❄️ 涨家数占比 {row.get('up_ratio', 0):.1%}、"
                f"跌停 {row.get('limit_down')} 家 —— 历史上无额外 edge"
                f"（已归档，仅作背景提示）")
    except Exception as e:
        print(f"[daily_report] 事件信号小节失败: {e}")

    # ── 2 系统状态 ──
    add("\n## 二、系统状态\n")
    reg = _regime()
    if reg.get("state"):
        w = reg.get("weights") or {}
        add(f"- 市场状态：**{reg['state']}**（{reg.get('desc', '')}）判定日期 {reg.get('date')}")
        add(f"  - ADX={reg.get('adx')}，MA趋势={reg.get('ma_trend')}"
            + (f"，量比20d={reg.get('vol_ratio')}" if reg.get("vol_ratio") is not None else ""))
        add(f"  - 生效权重：技术 {round((w.get('technical') or 0) * 100)} / 资金 "
            f"{round((w.get('capital') or 0) * 100)} / 基本面 {round((w.get('fundamental') or 0) * 100)}"
            f" / 成长 {round((w.get('growth') or 0) * 100)} / 质量 {round((w.get('quality') or 0) * 100)}")
    else:
        add("- 市场状态未判定（regime 缓存缺失）")
    top = _ranking_top()
    if top:
        add("")
        add("**评分榜 Top10（较昨日）**：")
        add("| 排名 | 代码 | 名称 | 综合分 | 日变化 | 质量 | 成长 |")
        add("|---|---|---|---|---|---|---|")
        for t in top:
            d = f"{t['delta']:+.1f}" if t["delta"] is not None else "-"
            add(f"| {t['rank']} | {t['code']} | {t['name']} | {t['total']} | {d} | "
                f"{t['quality'] if t['quality'] is not None else '-'} | "
                f"{t['growth'] if t['growth'] is not None else '-'} |")
    flow = _sector_flow()
    if flow:
        strong = [f for f in flow if (f["net_inflow"] or 0) > 0][:5]
        weak = sorted(flow, key=lambda x: (x["net_inflow"] or 0))[:5]
        add("")
        add("**行业主力净流入 Top5**：" + "、".join(
            f"{f['name']}({f['change_pct']:+.1f}%)" if f.get('change_pct') is not None else str(f['name'])
            for f in strong))
        add("**行业主力净流出 Top5**：" + "、".join(
            f"{f['name']}({f['change_pct']:+.1f}%)" if f.get('change_pct') is not None else str(f['name'])
            for f in weak))

    # 2.x 板块动量与异动（★ 2026-09-30 P1）
    #   【为什么加】用户 09-30 问「前几天的地产、今天的金属拉升，项目似乎察觉不到？」
    #     排查结论：**不是没数据，是没有规则** —— 板块序列（`plate_daily_zz`）早在库，
    #     却只被用来算「分化度」；而「行业主线」走的是**评分 Top50 扎堆**（另一套口径）。
    #   ★ **数据源独立于上面的东财资金流**：本块走 zzshare（日批每晚落库 + `task_data_gap`
    #     自愈）⇒ 东财被封时上面的"行业主力净流入"会空，而本块照常出。
    #   ⚠️ 口径限制：zzshare 104 粗分 与 新浪 49 类 实测**仅 4 个同名** ⇒ 只出板块价格/资金
    #     事实，**不做"板块内个股/上榜数"关联**（强行模糊匹配会给出误导性的 0；缺失 ≠ 0）。
    #     详见 `app/sector_momentum.py` 模块头。
    try:
        from app import sector_momentum
        _sm = sector_momentum.snapshot()
        _lines = sector_momentum.format_lines(_sm)
        if _lines:
            add("")
            add(f"**板块动量与异动**（zzshare {_sm.get('sectors')} 个粗分板块，"
                f"截至 {_sm.get('as_of')}）：")
            for _ln in _lines:
                add(f"- {_ln}")
            if _sm.get("weak"):
                add("- 3 日弱势 Top5：" + "、".join(
                    f"{r['industry']}({r['ret3']:+.1f}%)" for r in _sm["weak"]))
    except Exception as e:
        print(f"[daily_report] 板块动量小节失败: {e}")

    # 2.x 板块 MA20 收复状态（★ 2026-11-24，用户："ma_scan 结果接到日报"）
    #   【为什么加】11-23 用户让验证「缩量企稳 / 放量收复」是否构成反弹起点，
    #     800 根回测结论：**缩量企稳是负向信号**（T+20 -0.76% / 胜率 43%），
    #     而「站上 MA20 且当日涨≥1.5%」是**全场最佳**（T+20 +2.41% / 62%）。
    #   ⇒ 日报直接给这个口径，替掉"缩量企稳"的直觉判断（那是把无人问津误读成抛压衰竭）。
    #   ⚠️ `ma_scan` 首次 5~8 秒（量价聚合下推 SQL），有 5 分钟缓存；
    #      日批本来就要跑几分钟，可接受。调用两次是**故意的**（第二次命中缓存）。
    try:
        from app import sector_zz
        _ma = sector_zz.ma_scan("industry")
        if not _ma.get("ok"):
            # ★ 2026-11-24：`ma_scan` 失败时**返回 ok=False 而不抛异常**
            #   ⇒ 上面的 except 永远不触发 ⇒ 日报静默少一节、无人知晓。
            #   必须显式留痕（本项目"吞异常必须可见"）。
            print(f"[daily_report] 板块 MA20 小节不可用: {_ma.get('error')}")
        _ma_lines = sector_zz.format_lines_ma()
        if _ma_lines:
            add("")
            add(f"**板块 MA20 状态**（zzshare {_ma.get('sectors')} 个板块，"
                f"截至 {_ma.get('date')}）：")
            for _ln in _ma_lines:
                add(f"- {_ln}")
    except Exception as e:
        print(f"[daily_report] 板块 MA20 小节失败: {e}")

    # 2.x 个股级「放量拉升」（★ 2026-09-30，P1 续）
    #   【为什么加】上面板块层用 zzshare 104 **粗分**口径，会**掩盖个股**：实测 09-29
    #     工业金属板块仅 +2.02%，而云铝 +4.34%、赣锋 +3.53% —— 用户感知到的"金属拉升"
    #     在**个股层**。涨停股另有结构出口（工作台「涨停复盘」=连板梯队 + 题材归因），
    #     但该卡实测去重后常只剩个位数 ⇒ **不能替代"完整名录"**，故本块含涨停并标明。
    #   ⚠️ 放量双路径（换手 / 成交额）：大盘股换手天然低（实测大票均值仅 3.5%），
    #     单用换手率会系统性误杀云铝这类票（换手 1.97%、成交额却 17.7 亿）。
    try:
        from app import stock_moves
        _mv = stock_moves.snapshot()
        _mlines = stock_moves.format_lines(_mv)
        if _mlines:
            add("")
            add(f"**个股异动**（扫描 {_mv.get('scanned')} 只 ⇒ 入选 {_mv.get('n')} 只"
                f"（含涨停 {_mv.get('limit_up_n')}），截至 {_mv.get('as_of')}）：")
            for _ln in _mlines:
                add(f"- {_ln}")
    except Exception as e:
        print(f"[daily_report] 个股异动小节失败: {e}")

    # 2.x 主力行为（筹码×资金流组合信号；全池截面回测 10,744 样本验证）
    mf = _mainforce_summary()
    if mf:
        add("")
        add("**主力行为扫描**（全池 "
            f"{mf['total']} 只）：出货嫌疑 **{len(mf['dist'])}** 只、吸筹区 **{len(mf['accum'])}** 只")
        if mf["dist"]:
            names = "、".join(f"{d['name']}({d['flow5']:+.0f}%)" if d.get("flow5") is not None
                              else d["name"] for d in mf["dist"][:8])
            add(f"- ⚠️ 出货嫌疑（高位高获利+主力流出，回测 10 日 -7.5pt）：{names}"
                + (" 等" if len(mf["dist"]) > 8 else ""))
        if mf["accum"]:
            names = "、".join(f"{d['name']}({d['flow5']:+.0f}%)" if d.get("flow5") is not None
                              else d["name"] for d in mf["accum"][:8])
            add(f"- 🎯 吸筹区（低位筹码密集+主力净流入，回测 10 日 +1.1pt）：{names}"
                + (" 等" if len(mf["accum"]) > 8 else ""))

    # 2.x 龙虎榜（评分池内上榜；席位"实名制"交叉验证主力行为）
    lhb = _lhb_summary()
    if lhb and lhb["items"]:
        add("")
        add(f"**龙虎榜**（评分池内 {len(lhb['items'])} 只上榜，{lhb['date']}）：")
        buys = [x for x in lhb["items"] if x["net_buy"] > 0][:3]
        sells = sorted(lhb["items"], key=lambda x: x["net_buy"])[:3]
        if buys:
            add("- 净买前列：" + "、".join(
                f"{x['name']}({x['net_buy']/1e8:+.1f}亿,{x['chg']:+.1f}%)" for x in buys))
        if sells:
            add("- 净卖前列：" + "、".join(
                f"{x['name']}({x['net_buy']/1e8:+.1f}亿,{x['chg']:+.1f}%)" for x in sells))
        hi = [x for x in lhb["items"]
              if x["name"] in {d["name"] for d in (mf or {}).get("dist", [])}]
        if hi:
            add(f"- ⚠️ 出货嫌疑∩龙虎榜（双重预警，撤退提醒强化）："
                + "、".join(x["name"] for x in hi[:5]))

    scan = _strategy_scan(date)
    if scan:
        add("")
        parts = []
        for s in scan:
            seg = f"{s['name']} {s['n']} 只"
            if s.get("samples"):
                seg += "（" + "、".join(s["samples"]) + "）"
            parts.append(seg)
        add("**今日战法扫描命中**：" + "、".join(parts))
    push_line = _push_status_md()
    if push_line:
        add(push_line)
    paper = _paper_summary()
    if paper:
        add("")
        nav_info = f"，NAV {float(paper.get('nav') or 0):,.0f}（{paper.get('nav_pct') or '-'}%）" if paper.get("nav") else ""
        pnl_rate = ""
        if paper.get("cost"):
            try:
                rate = float(paper.get("pnl_today") or 0) / max(1, float(paper["cost"])) * 100
                pnl_rate = f"（{rate:+.3f}%）"
            except Exception:
                pass
        add(f"**模拟盘**：持仓 {paper['holding']} 笔（市值 {_fmt_money(paper['cost'])}）{nav_info}，"
            f"今日平仓 {paper['closed_today']} 笔盈亏 {float(paper.get('pnl_today') or 0):+,.0f} 元{pnl_rate}，"
            f"累计已实现 {float(paper.get('realized') or 0):+,.0f} 元")
        if paper.get("closed_list"):
            add("- 平仓明细：" + "、".join(
                f"{c['name']}({float(c['pnl'] or 0):+,.0f}｜{c['reason']})"
                for c in paper["closed_list"]))

    # ── 3 用户持仓 ──
    pos = _portfolio()
    if pos:
        add("\n## 三、你的持仓\n")
        add("| 代码 | 名称 | 股数 | 成本 | 现价 | 浮盈% | 备注 |")
        add("|---|---|---|---|---|---|---|")
        for p in pos:
            pnl = f"{p['pnl_pct']:+.2f}%" if p["pnl_pct"] is not None else "-"
            add(f"| {p['code']} | {p['name']} | {p['shares']} | {p['cost']} | "
                f"{p['price'] if p['price'] else '-'} | {pnl} | {p['note']} |")

        # 3.x 自我冲突清单：评分≥65 买入信号 ∩ 主力出货嫌疑（层间联动第一例）
        try:
            from app.database import db as _db
            conflict = _db.fetch("""
                SELECT m.code, m.name, m.flow5_amt, r.total_score
                FROM mainforce_state m
                JOIN ranking_history r ON r.code = m.code
                    AND r.rank_date = (SELECT MAX(rank_date) FROM ranking_history)
                WHERE m.date = (SELECT MAX(date) FROM mainforce_state)
                  AND m.signal = 'distribution' AND r.total_score >= 65
                ORDER BY r.total_score DESC
            """)
            if conflict:
                add("")
                add(f"**⚠️ 自我冲突**（评分≥65 看多 ∩ 主力出货，{len(conflict)} 只——信号降权，回避）：")
                for c in conflict:
                    add(f"- {c['name']} 评分 {float(c['total_score']):.1f}｜"
                        f"5日主力净流入 {float(c['flow5_amt'] or 0):+.0f}%")
        except Exception as e:
            print(f"[daily_report] 自我冲突清单失败: {e}")

        # 3.x 持仓矛盾影响（先知雷达·持仓顾问：主力行为 × 财报质量交叉扫描）
        radar = _holdings_radar()
        if radar:
            add("")
            add("**持仓矛盾影响**（先知雷达交叉扫描，仅列有信号者）：")
            for r in radar:
                pnl_txt = f"{r['pnl_pct']:+.2f}%" if r.get("pnl_pct") is not None else "-"
                add(f"- 【{r['name']}】浮盈 {pnl_txt} ｜ "
                    + "；".join(r["flags"]) + f" → **{r['advice']}**")
    else:
        add("\n## 三、你的持仓\n- 暂无持仓记录（user_portfolio 为空）")
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────
#  4. LLM 解读 + 收尾
# ──────────────────────────────────────────────────────────────
_ORDER_WORDS = ("买入", "卖出", "加仓", "减仓", "补仓", "清仓", "止损", "止盈",
                "追涨", "杀跌", "抄底", "做多", "做空", "建仓", "空仓")

_SYSTEM = (
    "你是专业的 A 股投研助手。你只会基于用户提供的结构化数据做复盘解读，"
    "绝不编造数据或数字；数据中未出现的信息一律写 N/A。"
    "你是研究员而非交易顾问：绝不给出\"买入/加仓/补仓/卖出/减仓/止损\"等指令式操作建议，"
    "只给出观察要点、关键位与风险提示。"
    "特别注意：\n"
    "1. 若系统判定为震荡偏空(neutral_bearish)，对\"突破信号\"应指出假突破概率高，而非\"机会\"。\n"
    "2. 对\"涨但资金流出\"的板块，应指出\"拉高出货\"风险，而非\"数据波动\"。\n"
    "3. 同一板块不能同时给出矛盾解读（如既\"利好\"又\"避险\"）；若缩量上涨，优先解读为护盘。\n"
    "4. 持仓点评必须给出具体观察位（如\"跌破X元需警惕\"），不能只说\"关注支撑\"。\n"
    "5. 「北向当日净流入」若标注为**已停止披露**，则不得编造任何北向数字、"
    "也不要据此推断外资动向（交易所 2024-05-13 起取消该口径，实测盘中与盘后均无此值；"
    "外资态度请参考 A50 / 离岸人民币 / 恒生科技）。\n"
    "必须输出合法 JSON，不要输出 Markdown 或围栏。")


def _valid_holdings_codes() -> set:
    """真实持仓 code 集合（防 LLM 编造持仓观察）。"""
    return {str(p["code"]) for p in _portfolio() if p.get("code")}


def _unwrap_llm_text(text: str) -> str:
    """把 LLM 输出外层可能包着的 JSON 解开（`{"output": "…"}` / ```json 围栏）。

    ★★ 2026-10-28（用户："日报四、AI 解读怎么是 json"）：
      免费站（SenseNova）部分调用会把正文包进 `{"output": "..."}`；
      `_render_llm_json` 只认约定字段 ⇒ 返回空 ⇒ 回退 markdown 分支，
      而 markdown 分支拿到的 `call_llm()` 文本**仍是那层 JSON** ⇒ 原样拼进日报。
      这里只做**形状解包**（一层、常见字段），解析失败原样返回
      —— 宁可显示原文，也不吞掉内容。
    """
    t = str(text or "").strip()
    if not t:
        return ""
    if t.startswith("```"):
        parts = t.split("```")
        t = parts[1] if len(parts) >= 2 else t
        if t.lstrip().lower().startswith("json"):
            t = t.lstrip()[4:]
        t = t.strip()
    if not (t.startswith("{") and t.endswith("}")):
        return t
    try:
        obj = json.loads(t)
    except Exception:
        return t
    if isinstance(obj, dict):
        for k in ("output", "content", "text", "markdown", "response", "answer", "result"):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        if len(obj) == 1:
            v = next(iter(obj.values()))
            if isinstance(v, str) and v.strip():
                return v.strip()
    return t


def _render_llm_json(data: dict, valid_codes: set) -> str:
    """把 LLM 结构化 JSON 渲染成 markdown（代码层校验 + 过滤）。"""
    lines = []
    add = lines.append

    mainline = str(data.get("mainline") or "").strip()
    if mainline:
        add("## 今日主线")
        add(mainline)
        add("")

    sector = [str(x).strip() for x in (data.get("sector_notes") or []) if str(x).strip()]
    if sector:
        add("## 板块与资金")
        for n in sector[:5]:
            add(f"- {n}")
        add("")

    system = [str(x).strip() for x in (data.get("system_notes") or []) if str(x).strip()]
    if system:
        add("## 系统信号解读")
        for n in system[:5]:
            add(f"- {n}")
        add("")

    watch = [str(x).strip() for x in (data.get("tomorrow_watch") or []) if str(x).strip()]
    holdings = []
    for h in (data.get("holdings") or []):
        if not isinstance(h, dict):
            continue
        code = str(h.get("code") or "").strip()
        note = str(h.get("note") or "").strip()
        if code not in valid_codes or not note:       # 防幻觉：code 必须在真实持仓里
            continue
        if any(w in note for w in _ORDER_WORDS):       # 防指令：剔除含买卖指令词的点评
            continue
        name = str(h.get("name") or "").strip() or code
        level = h.get("key_level")
        lv = f"（关键位 {level:g}）" if isinstance(level, (int, float)) and level > 0 else ""
        holdings.append(f"- {code} {name}：{note}{lv}")
    # ★ 2026-10-18：市场底确认清单（**纯观察器，非信号**；见 app/policy_bottom_watch.py 模块头）
    #   放在预案之前：读者先看到"底确认到哪一步"，再看具体观察位。
    try:
        from app import policy_bottom_watch as _pbw
        _pbw_md = _pbw.render_markdown()
        if _pbw_md:
            add("## 市场底确认清单")
            add(_pbw_md)
            add("")
    except Exception as e:
        print(f"[daily_report] 市场底清单渲染失败（不影响日报）: {e}")

    if watch or holdings:
        add("## 明日预案与持仓观察")
        if watch:
            add("**关键观察指标**：")
            for i, w in enumerate(watch[:5], 1):
                add(f"{i}. {w}")
        if holdings:
            add("")
            add("**持仓观察位**：")
            add("\n".join(holdings[:10]))
        add("")

    risk = str(data.get("risk") or "").strip()
    if risk and not any(w in risk for w in _ORDER_WORDS):
        add(f"**一句话风险提示**：{risk}")

    return "\n".join(lines).rstrip()


def _llm_interpret(data_md: str, date: str = None) -> str:
    """结构化 JSON 输出 + 代码层校验；JSON 失败回退纯 markdown。

    ★ 2026-12-27 修 bug：此前 prompt 与 `daily_report_json.date` 写死 `_today()`
      （**运行日**）——按历史 `date` 重跑日报时（`run_daily_report(date=...)`）
      prompt 里的日期与落库键都是错的（把旧数据写进运行日键、还错标 prompt 日期）。
      现统一用传入的 `date`（缺省 `_today()`，与 `run_daily_report` 同口径）。
    """
    d = str(date or _today())[:10]
    try:
        from app.flash import llm
        blocked = llm.llm_blocked_reason()
        if blocked:
            print(f"[daily_report] LLM 不可用: {blocked}")
            return f"\n> LLM 解读未生成（{blocked}）"
        valid_codes = _valid_holdings_codes()
        codes_hint = "、".join(sorted(valid_codes)) if valid_codes else "（无持仓）"
        user = (
            f"以下是 {d} A 股收盘后的系统数据。\n\n{data_md}\n\n"
            f"真实持仓代码：{codes_hint}\n\n"
            "请输出 JSON（不要 Markdown），字段：\n"
            "{\n"
            '  "mainline": "一句话定性（区分指数表现与个股表现）",\n'
            '  "sector_notes": ["板块/资金解读 2-5 条"],\n'
            '  "system_notes": ["regime/评分榜/战法/模拟盘解读 2-5 条"],\n'
            '  "tomorrow_watch": ["明日关键观察指标 3-5 条"],\n'
            '  "holdings": [{"code":"600578","name":"京能电力","key_level":5.40,"note":"跌破5.40需警惕"}],\n'
            '  "risk": "一句话风险提示"\n'
            "}\n"
            "holdings 的 code 必须严格取自上面真实持仓代码，不得编造；"
            "note 只能写观察位/风险（如\"跌破X元需警惕\"），不得含买入/卖出/止损等指令词。")
        try:
            data = llm._call_json(_SYSTEM, user, temperature=0.3)
        except Exception as e:
            print(f"[daily_report] _call_json 异常: {e}")
            data = {}
        if data:
            # ★★ 2026-11-08（看盘序 A1a，docs/plans/20261108_看盘序信息传递盘点 §0.1）：
            #   结构化 JSON **落库**——此前只渲染进 markdown，`tomorrow_watch` 等字段
            #   对下游（决策卡/竞价面板）不可读（daily_reports 表只有 date/markdown/created_at）。
            #   独立 try ⇒ 落库失败只打一行日志，**不影响日报主链**；
            #   走纯 markdown 兜底的路径（data 为空）天然不写行——没有结构化数据就不假装有。
            try:
                _ensure_report_json_table()
                db.upsert("daily_report_json", {
                    "date": d,
                    "payload_json": json.dumps(data, ensure_ascii=False),
                    "created_at": rules.beijing_now().strftime("%Y-%m-%d %H:%M:%S"),
                }, conflict_columns=["date"])
            except Exception as e:
                print(f"[daily_report] JSON 落库失败（不影响日报）: {e}")
            md = _render_llm_json(data, valid_codes)
            if md.strip():
                return "\n" + md
            # ★ 2026-10-28：字段不匹配但形状是 {"output": …} ⇒ 直接解包当 markdown 用
            raw = _unwrap_llm_text(json.dumps(data, ensure_ascii=False))
            if raw and not raw.lstrip().startswith("{"):
                return "\n" + raw
        return _llm_interpret_markdown(data_md, d)
    except Exception as e:
        print(f"[daily_report] LLM 解读失败: {e}")
        return "\n> LLM 解读失败（硬数据部分不受影响）"


def _llm_interpret_markdown(data_md: str, date: str = None) -> str:
    """纯 markdown 兜底（结构化 JSON 失败时使用，保留原逻辑）。"""
    d = str(date or _today())[:10]
    try:
        from app.flash import llm
        system = _SYSTEM + "\n输出精炼的 Markdown。"
        user = (
            f"以下是 {d} A 股收盘后的系统数据。\n\n{data_md}\n\n"
            "请输出以下四个小节（每节 2-5 条，简练）:\n"
            "## 今日主线\n"
            "（一句话定性：分化/普跌/权重护盘/磨底等；必须区分\"指数表现\"和\"个股表现\"）\n"
            "## 板块与资金\n"
            "（净流入/流出行业背后的可能逻辑；对涨但资金流出的板块指出拉高出货风险；"
            "对证券Ⅲ等子行业，若缩量上涨则解读为护盘而非市场自发看好）\n"
            "## 系统信号解读\n"
            "（regime/评分榜 Top10 异动/战法命中/模拟盘盈亏的解读；"
            "若 regime=neutral_bearish 且出现突破信号，指出假突破概率高）\n"
            "## 明日预案与持仓观察\n"
            "（列出 3-5 个关键观察指标；对\"你的持仓\"每只给具体观察位/风险，"
            "如\"跌破X元需警惕\"或\"反弹至Y元观察量能\"；不给买卖指令）\n"
            "最后用 **一句话风险提示** 收尾。")
        text = llm.call_llm(system, user, temperature=0.3)
        text = _unwrap_llm_text(text)        # ★ 2026-10-28：解 {"output": …} 外壳
        return "\n" + text if text else ""
    except Exception as e:
        print(f"[daily_report] LLM markdown 兜底失败: {e}")
        return ""


def run_daily_report(push: bool = False, date: str = None) -> dict:
    """
    生成日报：硬数据 + LLM 解读 → 落盘 + 落库（+ 可选推送）。

    企微推送默认关闭：日报已有前端阅读页（/report），每日推送会刷屏。
    需要推送时显式开启：run_daily_report(push=True) 或环境变量 DAILY_REPORT_PUSH=1。
    返回摘要 dict。

    ★★ 2026-09-26：新增 `date` 参数（**由调用方传「本轮交易日」**）。
      【为什么】原先固定 `_today()`（**运行日**）⇒ 跨午夜/休市日跑会写出"键与内容不符"的记录：
        实测 2026-09-25（中秋休市）那次日批跨到 09-26 00:14 ⇒ 库里留下
        `daily_reports.date = 2026-09-26`、标题「# A股日报 2026-09-26」，而正文全是
        上一交易日（09-24）的行情 ⇒ 用户按日期找日报会**找不到 / 找错**。
      【口径】与 `scripts/daily_batch.py::_batch_trading_day()` 同源（交易日）。
      ⚠️ 默认 `None` = 仍用 `_today()` ⇒ **手动脚本 / 前端重算等"就是要当天"的调用不受影响**。
    """
    ensure_table()
    os.makedirs(_REVIEWS_DIR, exist_ok=True)
    date = date or _today()
    data_md = build_data_md(date)
    llm_md = _llm_interpret(data_md, date)
    md = (f"# A股日报 {date}\n> 生成：{_now()}\n\n---\n\n"
          + data_md
          + "\n\n---\n\n## 四、AI 解读\n" + llm_md + "\n")
    fpath = os.path.join(_REVIEWS_DIR, f"daily_{date}.md")
    try:
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(md)
    except Exception as e:
        print(f"[daily_report] 写文件失败: {e}")
    try:
        db.upsert("daily_reports", {"date": date, "markdown": md,
                                    "created_at": _now()}, conflict_columns=["date"])
    except Exception as e:
        print(f"[daily_report] 落库失败: {e}")
    pushed = False
    # 默认不推企微；需推送时 push=True 或 DAILY_REPORT_PUSH=1
    if push or os.environ.get("DAILY_REPORT_PUSH") == "1":
        try:
            from app.flash import wechat
            from app.wechat_fmt import markdown_tables_to_lists
            # ★ 2026-09-15：落库/前端保留表格；**推送前**把表格转成企微友好列表
            #   （企微不支持表格渲染，`| a | b |` 会竖线错位）。
            wechat.push_markdown_batched(f"📋 A股日报 {date}",
                                         markdown_tables_to_lists(md),
                                         category="brief")
            pushed = True
        except Exception as e:
            print(f"[daily_report] 推送失败: {e}")
    return {"date": date, "path": fpath, "len": len(md), "pushed": pushed}


def latest(date: str = None) -> dict:
    """读最近一份日报（供手动脚本/未来路由）。"""
    if not date:
        row = db.fetch_one("SELECT * FROM daily_reports ORDER BY date DESC LIMIT 1")
    else:
        row = db.fetch_one("SELECT * FROM daily_reports WHERE date = %s", (date,))
    return dict(row) if row else {}


# ══════════════════════════════════════════════════════════════════════════
# 结构化 JSON 读口（2026-11-08 看盘序 A1a，docs/plans/20261108_看盘序信息传递盘点 §0.1）
# ══════════════════════════════════════════════════════════════════════════
def _ensure_report_json_table() -> None:
    """`daily_report_json`：`_llm_interpret` 结构化输出的按日落库（date 主键幂等覆盖）。

    ★ 为什么必须有这张表：`daily_reports` 只有 date/markdown/created_at 三列，
      `tomorrow_watch` 等字段此前只渲染进 markdown ⇒ 下游（决策卡/竞价面板）无字段可读。
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS daily_report_json (
            date TEXT PRIMARY KEY,
            payload_json TEXT,
            created_at TEXT
        )
    """)


def load_report_json(day: str = None, max_back: int = 7) -> dict:
    """读某日（默认最近）日报结构化 JSON。

    ★ 日期语义 = **数据所属日**（回退按 `date <= day` 向前找，最多 max_back 天），
      调用方拿到的 `date` 就是产出日，如实标注（不假装是"今天"）。
    返回 {} = 没有结构化产出（LLM 失败走了 markdown 兜底的日子）——缺失 ≠ 0。
    """
    _ensure_report_json_table()
    try:
        if day:
            d = str(day)[:10]
            row = db.fetch_one(
                "SELECT date, payload_json, created_at FROM daily_report_json "
                "WHERE date <= %s ORDER BY date DESC LIMIT 1", (d,))
        else:
            row = db.fetch_one("SELECT date, payload_json, created_at FROM daily_report_json "
                               "ORDER BY date DESC LIMIT 1")
        if not row:
            return {}
        payload = json.loads(row.get("payload_json") or "{}")
        return {"date": row.get("date"), "payload": payload,
                "created_at": row.get("created_at")}
    except Exception as e:
        return {"error": str(e)[:120]}
