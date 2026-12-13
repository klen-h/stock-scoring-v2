# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】市场底确认清单（policy bottom watch）—— **纯观察器，不产生任何买卖信号**
================================================================================
背景（2026-10-18，用户提供研判 + 拍板落地）：
  "政策底轮廓已立，但市场底通常滞后 1~3 个月；确认要看放量、赚钱效应重建。"
  ⇒ 把"等市场底"这件拍脑袋的事，变成**每天可打勾的 5 条清单**。

★★ 预登记声明（红线，改之前先读）
  1. 本模块是**观察器**：不改分数、不参与排序、不进闸门、不改 regime 四态、不碰模拟盘准入。
     删掉本模块，系统其余部分照常运行。
  2. 它**不产生买卖信号**。`position_hint` 只是一句**提示文案**（"建议总仓位上限 30%"），
     **不自动执行**任何仓位动作。
  3. ★ 原始需求里"用试错仓介入防御主线"**本项目不做**：与 2026-10-18 已拍板
     "不开影子仓、防御市禁入场"直接冲突。若将来要做，须以"清单达成日的前瞻收益"为对象
     **另行预登记**（Phase 2），不得直接接进模拟盘/仓位。

六条判据（阈值全部 env 可调，见下方常量）：
  ① 汇金/国新等国家队新公告        —— **三层证据**（2026-10-19 起）：
      a) `app/policy_announcements.py` 扫巨潮公告 → 标题/链接挂在本条下，**只提示不参与打勾**
         （"有公告"是事实，"构成国家队入场"是判断）；
      b) `app/etf_share_watch.py` 算宽基 ETF 份额 → **单日 ≥8% 且连续 2 日 ⇒ 自动打勾**
         （用户 2026-10-19 指定："连续 2 日放大就是第①项该自动打勾的条件"）；
      c) **人工一旦点过打勾/取消（`manual_at` 非空），以人工为准**（自动可被覆盖）。
      两层抓取失败都显示"不可用"，**不等于没有公告/没有异动**。
  ② 两市成交连续地量 < 13000 亿      —— 自动（market_amount_daily → intraday_path 回退）
  ③ 创业板指周线止跌（周线转涨）      —— 自动（指数日 K 聚合周线）
  ④ 涨跌比连续 2 日 > 0.8           —— 自动（market_emotion_daily.close_up/close_down）
  ⑤ 10Y 美债 < 5.0% **且**（布伦特 < 100 或自高点回落 > 15%）—— 自动（macro_daily 最新快照）
     ★ 2026-10-30 改口径（docs/kimi/20261030_fed_chair_speech_brief.md 第 2 项）：
       原为「10Y < 5.0% **或** 布伦特 < 95」。`或` 让步过大 —— 油价便宜就能抵掉长端利率，
       而"油价高 + 长端高"正是滞胀组合，该组合下判"市场底成立"是误判。
       `且` 才是简报要求的严格口径；当前（2026-10-29：10Y 5.031 / 布伦特 110.67）**不打勾**，
       清单维持 2/6，仓位上限不变。
  ⑥ 强势板块（银行）补跌日           —— 自动（★ 2026-10-23，用户提供 2018 年底剧本：
      "下跌末段的最后一个信号往往是强势板块的补跌（2018 年底的银行、2024 年初的中字头）。
       工行在普跌日创新高 = 磨底没到最后一段。银行指数单日跌幅超过中证全指时记 1。"）
      · 数据：中证银行 399986 / 中证全指 000985 的指数日 K
        （腾讯 → 东财 → 日批库，**最后一级 ETF 兜底**：512800 银行ETF / 510300 沪深300ETF；
         ★ 2026-12-13 实测 000985 从未纳入日批落库 ⇒ 前两级实时源同时挂时原本直接归零，
         现退到 ETF。用 ETF 时 detail 会写明"代理"，且标 `degraded=True`）；
      · checked = 银行当日收跌 **且** 跑输全指（滞后 pp > `PBW_CATCHDOWN_LAG`，默认 0）；
      · 近 20 日超额一并展示（正 = 此前强势，"补跌"语义才成立），**不参与判定**；
      · ⚠️ 2026-10-22 实测口径：工行新高当日银行板块大概率跑赢 ⇒ 本条不勾 = 磨底未到最后段。
      n_total 变为 6；PBW_PASS 仍为 4（env 可调）。

★★ 数据口径的坑（实现时踩到，后续别改回去）
  · `market_emotion_daily.up/down` 记录于 **00:0x / 09:10**（当日开盘前）⇒ 实际是**前一交易日**的宽度，
    **不能**当"当日收盘涨跌比"。要用 `close_up/close_down`。
  · `close_up/close_down` 还会**冻结**（实测 10-15 与 10-16 都是 388/4607，10-16 盘后没刷新）
    ⇒ 必须校验 `close_as_of` 的日期 == 行日期，且不得与前一行完全相同，否则该日标 `insufficient`
    （**缺失 ≠ 不满足**，不许当 false 处理）。
  · `market_amount_daily` 是懒建表（`market_amount.save_daily()` 首次写入才建），当前库**还没有**；
    一级源缺失时回退 `intraday_path`（`sh000001` + `sz399001` 末点 `cum_amount` 相加），起 2026-10-09。
  · `macro_daily.date` 是 TEXT 且**混着 `2026/9/7` 斜杠格式** ⇒ 不能字符串排序，按 replace('/','-') 排。
================================================================================
"""

import json
import os
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from app.database import db

# ── 阈值（env 可调；改阈值请在文档里留痕，别静默调） ─────────────────────────
PBW_AMOUNT_YI = float(os.environ.get("PBW_AMOUNT_YI") or 13000)   # 两市全天成交额"地量"门槛（亿元）
PBW_AMOUNT_DAYS = int(os.environ.get("PBW_AMOUNT_DAYS") or 3)      # 连续几个交易日均低于门槛
PBW_RATIO = float(os.environ.get("PBW_RATIO") or 0.8)              # 涨跌比门槛
PBW_RATIO_DAYS = int(os.environ.get("PBW_RATIO_DAYS") or 2)        # 连续几个交易日
PBW_US10Y = float(os.environ.get("PBW_US10Y") or 5.0)              # 美债 10Y 水平门槛（%）
# ★ 2026-10-30（docs/kimi/20261030_fed_chair_speech_brief.md 第 2 项）：
#   ⑤ 从「10Y<5% **或** 布伦特<95」改为「10Y<5% **且** （布伦特<100 **或** 自高点回落>15%）」。
#   【为什么】原来的`或`让步太大：只要油价便宜就能抵掉长端利率，而"油价高+长端高"
#     恰恰是滞胀组合（2026-10-29 实测 10Y 5.031 / 布伦特 110.67，两条同时不满足）。
#   【为什么加"自高点回落"】油价从 118 跌到 99 与从 60 涨到 99 是两件事，
#     单看绝对水平会把"已经见顶回落"误判成"仍然很贵"。
#   ⚠️ 阈值改动按本模块纪律**在此留痕**（原 PBW_BRENT=95）。
PBW_BRENT = float(os.environ.get("PBW_BRENT") or 100.0)            # 布伦特门槛（美元）
PBW_BRENT_PEAK_DAYS = int(os.environ.get("PBW_BRENT_PEAK_DAYS") or 60)   # 取近 N 条快照的高点
PBW_BRENT_DRAWDOWN = float(os.environ.get("PBW_BRENT_DRAWDOWN") or 15.0)  # 自高点回落 >N% 亦可
PBW_PASS = int(os.environ.get("PBW_PASS") or 4)                    # 清单达成数（含）即"确认"
PBW_POSITION_CAP = float(os.environ.get("PBW_POSITION_CAP") or 30)  # 未达成时的**提示**仓位上限（%）
# ── ⑥ 强势板块补跌（2026-10-23）──
PBW_BANK_IDX = os.environ.get("PBW_BANK_IDX") or "399986"   # 中证银行
PBW_MKT_IDX = os.environ.get("PBW_MKT_IDX") or "000985"     # 中证全指
# ★★ 2026-12-13（用户："K线不足（银行 40/全指 0，需 ≥22），拿不到可以使用银行etf代替"）：
#   指数实时源（腾讯/东财）偶发 WAF/断连，**且 000985 从未纳入日批落库**
#   ⇒ 库内兜底 `_db_index_kline('000985')` 恒空，两路实时源一挂就是 0 根。
#   ETF 走东财 push2his 稳定（实测 512800/510300 各 60 根），作为最后一级兜底。
#   ⚠️ 语义差异必须写进 detail：
#     · 512800 银行ETF ≈ 中证银行（几乎等价）
#     · 510300 沪深300ETF ≠ 中证全指（300 只大盘 vs 全市场 ~5000 只；
#       银行本身是沪深300权重股 ⇒ "银行跑输"信号会被削弱，只当降级观测）
PBW_BANK_ETF = os.environ.get("PBW_BANK_ETF") or "512800"   # 银行ETF
PBW_MKT_ETF = os.environ.get("PBW_MKT_ETF") or "510300"     # 沪深300ETF（宽基代理）
PBW_CATCHDOWN_LAG = float(os.environ.get("PBW_CATCHDOWN_LAG") or 0.0)  # 银行至少跑输多少 pp 才记 1
# ★ 2026-10-23：单日逆势跌不算补跌（当天可能只是风格切换尝试），要**连续 2 日**
PBW_CATCHDOWN_DAYS = int(os.environ.get("PBW_CATCHDOWN_DAYS") or 2)

# ★ 2026-11-13：`close_up/close_down` 的**近似冻结**容差（只）。
#   背景：2026-11-06 = 638/4321 与 2026-11-09 = 639/4321 只差 1 只，
#   原判据要求"完全相等"⇒ 漏检 ⇒ 脏行进入判据④（涨跌比连暖）。
#   ⚠️ 必须与"比值差 < 0.02"**同时**成立才判冻结，见 `_breadth_series`。
_FROZEN_TOL = 3

_TABLE_READY = False


def _default_day() -> str:
    """默认交易日 = **最近已完成交易日**（与 `routers/market._price_date` 同口径）。

    ★ 不能用"今天"：周日/节假日跑批时"今天"没有任何行情，会把清单算在空日上，
      展示出来就是"今天的清单"（实际数据是上一交易日的）—— 与本项目反复修的
      "写入时刻冒充数据时刻"是同一类错误。
    """
    try:
        from app.flash.rules import latest_completed_trading_day
        return str(latest_completed_trading_day())[:10]
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


# ────────────────────────────────────────────────────────────────
#  建表
# ────────────────────────────────────────────────────────────────
def ensure_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    db.execute("""
        CREATE TABLE IF NOT EXISTS policy_bottom_watch (
            date TEXT PRIMARY KEY,
            checklist_json TEXT NOT NULL,
            n_checked INTEGER,
            n_total INTEGER,
            crossed_4 INTEGER DEFAULT 0,
            manual_nation_team INTEGER DEFAULT 0,
            manual_note TEXT,
            manual_at TEXT,
            created_at TEXT
        )
    """)
    _TABLE_READY = True


# ────────────────────────────────────────────────────────────────
#  数据读取（全部读既有表，零外部请求）
# ────────────────────────────────────────────────────────────────
def _num(v) -> Optional[float]:
    try:
        f = float(str(v).strip())
        return f
    except (TypeError, ValueError):
        return None


def _amount_series(limit: int = 12, as_of: str = None) -> Tuple[List[Tuple[str, float]], str]:
    """两市全天成交额序列 [(date, 亿元)]，升序。返回 (序列, 来源说明)。

    一级源 `market_amount_daily`（懒建表，可能不存在）；二级源 `intraday_path`
    （沪指 + 深成指分时末点 `cum_amount` 相加，2026-10-09 起）。

    ★ `as_of`：只取 **该日及之前**的数据 —— 回放历史日时绝不能用到"未来"的成交额
      （前视偏差）；不给则取最新。
    """
    cutoff = str(as_of or "")[:10] or None
    rows = []
    try:
        if cutoff:
            rows = db.fetch("SELECT date, amount_yi FROM market_amount_daily "
                            f"WHERE date <= %s ORDER BY date DESC LIMIT {int(limit)}",
                            (cutoff,)) or []
        else:
            rows = db.fetch("SELECT date, amount_yi FROM market_amount_daily "
                            f"ORDER BY date DESC LIMIT {int(limit)}") or []
        out = [(str(r["date"])[:10], _num(r["amount_yi"])) for r in rows]
        out = [(d, v) for d, v in out if d and v]
        if out:
            return sorted(out), "market_amount_daily"
    except Exception:
        pass
    # 回退：指数分时末点累计成交额
    try:
        if cutoff:
            rows = db.fetch(
                "SELECT date, path_json FROM intraday_path "
                "WHERE code IN ('sh000001','sz399001') AND date <= %s "
                "ORDER BY date DESC", (cutoff,))
        else:
            rows = db.fetch(
                "SELECT date, path_json FROM intraday_path "
                "WHERE code IN ('sh000001','sz399001') "
                "ORDER BY date DESC")
    except Exception:
        return [], "none"
    agg: Dict[str, float] = {}
    for r in rows:
        d = str(r["date"])[:10]
        p = r.get("path_json")
        try:
            if isinstance(p, str):
                p = json.loads(p)
            last = p[-1]
            amt = float(last[3])          # [HHMM, price, cum_vol, cum_amount]
        except Exception:
            continue
        agg[d] = agg.get(d, 0.0) + amt
    out = sorted((d, v / 1e8) for d, v in agg.items())
    return out[-limit:], ("intraday_path" if out else "none")


def _breadth_series(limit: int = 10, as_of: str = None) -> Tuple[List[Tuple[str, float]], List[str]]:
    """收盘涨跌比序列 [(date, up/down)]，升序；同时返回"被剔除的无效日"清单。

    ★ 有效性校验（见模块头"数据口径的坑"）：
      · `close_as_of` 的日期必须等于行日期（否则是别的时点写的）；
      · 不得与前一行 `close_up/close_down` 完全相同（冻结检测）。
    无效日**不进序列**（调用方据此判 insufficient），**不当作 0**。
    """
    cutoff = str(as_of or "")[:10] or None
    try:
        if cutoff:
            rows = db.fetch(
                "SELECT date, close_as_of, close_up, close_down FROM market_emotion_daily "
                f"WHERE date <= %s ORDER BY date DESC LIMIT {int(limit) + 4}",
                (cutoff,)) or []
        else:
            rows = db.fetch(
                "SELECT date, close_as_of, close_up, close_down FROM market_emotion_daily "
                f"ORDER BY date DESC LIMIT {int(limit) + 4}") or []
    except Exception:
        return [], ["market_emotion_daily 不可读"]
    out, bad = [], []
    prev = None
    for r in reversed(rows):                     # 升序处理，便于冻结检测
        d = str(r["date"])[:10]
        asof = str(r.get("close_as_of") or "")[:10]
        up, down = _num(r.get("close_up")), _num(r.get("close_down"))
        if not up or not down or down <= 0:
            bad.append(f"{d}(close 缺失)")
            prev = (up, down)
            continue
        if asof != d:
            bad.append(f"{d}(close_as_of={asof or '空'})")
            prev = (up, down)
            continue
        if prev == (up, down):
            bad.append(f"{d}(与前一日完全相同=疑似冻结)")
            continue
        # ★★ 2026-11-13：**近似相同也算冻结**。
        #   【为什么】原来的判据是"`prev == (up, down)` 完全相等"，而实测
        #     2026-11-06 = 638/4321、2026-11-09 = **639**/4321 —— **up 只差 1 只**
        #     就绕过了检测，把"沿用上一日"的脏行当成有效数据喂进判据④。
        #   【证据链】`close_as_of=2026-11-09 23:26`（深夜补写，行情缓存已回滚到
        #     周五）；同时 `am_up/am_down=2320/2520`（11:31 定稿）说明当天是**均衡**
        #     而非普跌；`kline_cache` 重算比值 0.66 亦证 0.15 不可能。
        #   【阈值】差 ≤ `_FROZEN_TOL` 只 **且** 比值差 < 0.02 ——
        #     只比数值不比比值会误杀（例如连续两日都接近 2500/2500），
        #     两个条件同时成立才能认定是同一份数据的轻微扰动。
        if (prev and prev[0] and prev[1] and down
                and abs(up - prev[0]) <= _FROZEN_TOL
                and abs(down - prev[1]) <= _FROZEN_TOL
                and abs(up / down - prev[0] / prev[1]) < 0.02):
            bad.append(f"{d}(与前一日近似相同，疑似冻结)")
            continue
        out.append((d, round(up / down, 3)))
        prev = (up, down)
    return out[-limit:], bad


def _chinext_weekly(as_of: str = None) -> Dict:
    """创业板指周线止跌：**只用已收盘的周**比较（周线转涨）。

    ★★ 2026-11-02（用户："因为今天是星期一，这样算是止跌吗？"）——**不算**。
      旧实现对"最后一周"一视同仁，于是**周一**会拿"周一收盘 vs 上周五收盘"
      当作"本周 +1.87%"，并打勾 ✅。那不是周线止跌，是**单日涨幅**：
      一根阳线就能让一个"周线转涨"的清单项成立，属于**误判**（且方向偏乐观）。
      ⇒ 现在先判断该周是否**已走完**（末根日 K 是不是周五）：
        · 已走完  → 用它 vs 上一周（原语义）
        · 未走完  → **跳过它**，用"上一个已收盘周 vs 再上一周"判定，
                    并把未走完那周的进度写进 detail（供参考，不参与打勾）。
    ★ `as_of`：只取该日及之前的 K 线（回放历史日时不许看未来）。
    """
    try:
        from app.contradictions.scanner import _load_index_kline
        bars = _load_index_kline("399006", count=80) or []
    except Exception as e:
        return {"checked": False, "insufficient": True, "detail": f"取数失败: {str(e)[:60]}"}
    cutoff = str(as_of or "")[:10]
    if cutoff:
        bars = [b for b in bars if str(b.get("date") or "")[:10] <= cutoff]
    if len(bars) < 15:
        return {"checked": False, "insufficient": True,
                "detail": f"日K不足（{len(bars)} 根，需 ≥15）"}
    weeks: List[Tuple[str, float]] = []
    # ★ 2026-11-02：同时记下每周的**交易日数**与**末根日K的星期几**（1=周一…5=周五）
    wdays: Dict[str, int] = {}
    wlast_wd: Dict[str, int] = {}
    cur_key, cur_close = None, None
    for b in bars:
        d = str(b.get("date") or "")[:10]
        try:
            dt = datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            continue
        key = f"{dt.isocalendar()[0]}-W{dt.isocalendar()[1]:02d}"
        if key != cur_key:
            if cur_key is not None:
                weeks.append((cur_key, cur_close))
            cur_key, cur_close = key, float(b["close"])
        else:
            cur_close = float(b["close"])
        wdays[key] = wdays.get(key, 0) + 1
        wlast_wd[key] = dt.isoweekday()
    if cur_key is not None:
        weeks.append((cur_key, cur_close))
    if len(weeks) < 3:
        return {"checked": False, "insufficient": True, "detail": f"周线不足（{len(weeks)} 周）"}

    # 最后一周是否**已走完**：末根日 K 落在周五（含节假日提前收盘的近似）
    last_key = weeks[-1][0]
    last_done = wlast_wd.get(last_key) == 5
    if last_done:
        (w0, c0), (w1, c1), (w2, c2) = weeks[-3], weeks[-2], weeks[-1]
        chg_prev = (c1 / c0 - 1) * 100
        chg_now = (c2 / c1 - 1) * 100
        detail = (f"{w2} 收 {c2:.1f} vs {w1} 收 {c1:.1f}（{chg_now:+.2f}%）；"
                  f"再前周 {chg_prev:+.2f}%")
        return {"checked": c2 > c1, "insufficient": False,
                "detail": detail, "value": round(chg_now, 2)}

    # 最后一周未走完（例如周一/周二）：**不参与判定**，退到上一个已收盘周
    (w0, c0), (w1, c1) = weeks[-3], weeks[-2]
    chg_judged = (c1 / c0 - 1) * 100
    pend_days = wdays.get(last_key, 0)
    pend_chg = (weeks[-1][1] / c1 - 1) * 100
    detail = (f"{w1} 收 {c1:.1f} vs {w0} 收 {c0:.1f}（{chg_judged:+.2f}%，已收盘周）；"
              f"{last_key} 未走完（{pend_days} 个交易日，暂 {pend_chg:+.2f}%，"
              f"仅供参考不判定）")
    return {"checked": c1 > c0, "insufficient": False,
            "detail": detail, "value": round(chg_judged, 2),
            "pending_week": last_key, "pending_days": pend_days,
            "pending_chg": round(pend_chg, 2)}


def _db_etf_kline(code: str, count: int) -> List[Dict]:
    """从 `backtest_prices` 读 **日批已落库** 的 ETF 日线（零外呼、最可靠一级兜底）。

    ★ 2026-12-13 实测：东财 push2his 对 510300 也会偶发
    "Remote end closed connection" ⇒ 只靠实时 ETF 兜底仍会归零。
    而 `backtest_prices.sh510300 / sh512800` 各有 617 根（日批维护），
    所以库内 ETF 才是最后一可靠的兜底。
    """
    full = ("sh" if str(code)[:1] in ("5", "6") else "sz") + str(code)
    try:
        from app.database import db
        rows = db.fetch(
            "SELECT date, open, high, low, close, volume FROM backtest_prices "
            "WHERE code=%s ORDER BY date DESC LIMIT %s", (full, int(count))) or []
    except Exception as e:
        print(f"[pbw] ETF 库内兜底失败 {full}: {str(e)[:60]}")   # ASCII
        return []
    return [{"date": str(r["date"])[:10], "open": r["open"], "high": r["high"],
             "low": r["low"], "close": r["close"], "volume": r["volume"]}
            for r in reversed(rows)]


def _load_catchdown_bars(idx: str, etf: str, count: int) -> Tuple[List[Dict], str, bool]:
    """取一条指数的日K；**不足 22 根时退到对应 ETF**，四级兜底（2026-12-13）。

    链路：指数实时（腾讯→东财→日批库）→ ETF 实时 → **ETF 日批库**。
    实测 000985 从未纳入日批落库，前两级实时源同时挂时原本直接归零；
    现在至少能从库内 ETF 拿到上一交易日收盘，不再显示"K线不足"。

    返回 `(bars, 实际使用的代码, 是否用了ETF兜底)`。
    ⚠️ ETF 是降级口径，调用方必须把 `是否用了ETF` 写进 detail，不能悄悄替换。
    """
    bars: List[Dict] = []
    try:
        from app.contradictions.scanner import _load_index_kline
        bars = _load_index_kline(idx, count=count) or []
    except Exception as e:
        print(f"[pbw] {idx} 指数K线失败: {str(e)[:60]}")   # ASCII
    if len(bars) >= 22:
        return bars, idx, False
    if etf:
        # 第二级：ETF 实时（腾讯→东财）
        try:
            from app.contradictions.scanner import _load_index_kline
            alt = _load_index_kline(etf, count=count) or []
            if len(alt) >= 22:
                print(f"[pbw] {idx} 指数K线仅 {len(bars)} 根 → ETF实时 {etf} 兜底 {len(alt)} 根")
                return alt, etf, True
        except Exception as e:
            print(f"[pbw] ETF {etf} 实时兜底失败: {str(e)[:60]}")   # ASCII
        # 第三级：ETF 日批库（零外呼，最可靠）
        alt = _db_etf_kline(etf, count)
        if len(alt) >= 22:
            print(f"[pbw] {idx} 指数/ETF实时均失败 → ETF库内 {etf} 兜底 {len(alt)} 根")
            return alt, etf, True
    return bars, idx, False


def _bank_catchdown(as_of: str = None) -> Dict:
    """⑥ 强势板块（银行）补跌日（2026-10-23，用户提供 2018 年底剧本）。

    · checked = 银行**连续 PBW_CATCHDOWN_DAYS（默认 2）日收跌** 且每日跑输中证全指
      （lag > PBW_CATCHDOWN_LAG，默认 0pp）——单日逆势跌只算"风格切换尝试"，不算补跌；
    · 近 20 日超额一并展示（正 = 此前强势，"补跌"语义才成立），**不参与判定**；
    · `as_of`：回放历史日时只取该日及之前的 K 线（防前视）；两指数最新日期必须
      一致且等于本日（防"一只更新一只滞后"的错位比较）。
    """
    # ★ 2026-12-13：两路实时源偶发全挂（且 000985 库内无兜底）⇒ ETF 最后一级兜底。
    bank, bank_code, bank_etf = _load_catchdown_bars(PBW_BANK_IDX, PBW_BANK_ETF, 40)
    mkt, mkt_code, mkt_etf = _load_catchdown_bars(PBW_MKT_IDX, PBW_MKT_ETF, 40)
    cutoff = str(as_of or "")[:10]
    if cutoff:
        bank = [b for b in bank if str(b.get("date") or "")[:10] <= cutoff]
        mkt = [b for b in mkt if str(b.get("date") or "")[:10] <= cutoff]
    if len(bank) < 22 or len(mkt) < 22:
        return {"checked": False, "insufficient": True,
                "detail": (f"K线不足（银行 {len(bank)}/{bank_code} / "
                           f"全指 {len(mkt)}/{mkt_code}，需 ≥22；指数与ETF兜底均未达标）")}
    bd = str(bank[-1].get("date") or "")[:10]
    md = str(mkt[-1].get("date") or "")[:10]
    if bd != md:
        return {"checked": False, "insufficient": True,
                "detail": f"两指数最新日期不齐（银行 {bd} / 全指 {md}）"}
    if cutoff and bd != cutoff:
        return {"checked": False, "insufficient": True,
                "detail": f"最新K线为 {bd}（非本日 {cutoff}），疑似数据滞后"}
    try:
        b_chg = float(bank[-1]["close"]) / float(bank[-2]["close"]) - 1
        m_chg = float(mkt[-1]["close"]) / float(mkt[-2]["close"]) - 1
        b20 = float(bank[-1]["close"]) / float(bank[-21]["close"]) - 1
        m20 = float(mkt[-1]["close"]) / float(mkt[-21]["close"]) - 1
    except (KeyError, TypeError, ZeroDivisionError, ValueError):
        return {"checked": False, "insufficient": True, "detail": "K线字段异常"}
    lag = (m_chg - b_chg) * 100
    rs20 = (b20 - m20) * 100
    # ★ 连续天数：按**日期对齐**逐日回溯（bank/mkt 可能有一侧缺行，不能靠索引）
    bmap = {str(b.get("date"))[:10]: float(b["close"]) for b in bank if b.get("close")}
    mmap = {str(m.get("date"))[:10]: float(m["close"]) for m in mkt if m.get("close")}
    dates = sorted(set(bmap) & set(mmap))
    streak = 0
    for i in range(len(dates) - 1, 0, -1):
        d0, d1 = dates[i - 1], dates[i]
        if not (bmap[d0] and mmap[d0]):
            break
        bc = bmap[d1] / bmap[d0] - 1
        mc = mmap[d1] / mmap[d0] - 1
        if bc < 0 and (mc - bc) * 100 > PBW_CATCHDOWN_LAG:
            streak += 1
        else:
            break
    checked = bool(streak >= PBW_CATCHDOWN_DAYS)
    strong = "此前强势" if rs20 > 0 else "此前不强（补跌语义弱）"
    # ★ 2026-12-13：ETF 兜底是**降级口径**，必须显式写进 detail ——
    #   不能让用户以为"银行 vs 中证全指"，实际是"银行 vs 沪深300ETF"。
    src = []
    if bank_etf:
        src.append(f"银行用ETF {bank_code} 代理")
    if mkt_etf:
        src.append(f"全指用ETF {mkt_code} 代理（≠中证全指，跑输信号偏保守）")
    source_note = "；".join(src)
    return {
        "checked": checked, "insufficient": False,
        "value": round(b_chg * 100, 2), "unit": "%",
        "bank_chg": round(b_chg * 100, 2), "mkt_chg": round(m_chg * 100, 2),
        "lag_pp": round(lag, 2), "rs20_pp": round(rs20, 2), "kline_date": bd,
        "streak": streak, "need_days": PBW_CATCHDOWN_DAYS,
        "bank_source": bank_code, "mkt_source": mkt_code,
        "degraded": bool(src), "source_note": source_note,
        "detail": (f"银行 {b_chg * 100:+.2f}% vs 全指 {m_chg * 100:+.2f}%"
                   # ★ 2026-11-09：去掉 `**` —— 前端用 `{{ }}` 转义渲染，markdown 粗体只会裸露成
            #   字面星号（用户实测看到"连续逆势跌 **0** 日"）。文案一律纯文本。
            f"（跑输 {lag:+.2f}pp）；连续逆势跌 {streak} 日"
                   f"（门槛 ≥{PBW_CATCHDOWN_DAYS}）；"
                   f"近20日超额 {rs20:+.2f}pp（{strong}）"
                   + (f" · ⚠ {source_note}" if source_note else "")),
    }


def _parse_macro_date(s) -> Optional[datetime]:
    """`macro_daily.date` 兼容 `2026-10-16` / `2026/9/7` 两种写法。

    ★★ 只 `replace('/','-')` **不够**：`2026-9-7` 与 `2026-10-16` 按字符串比时
      `'2026-1' < '2026-9'` ⇒ **10 月排在 9 月前面**（实测因此取到了 09-07 的陈旧快照，
      us10y 4.78 被当成"最新"）。必须解析成 datetime 再排。
    """
    s = str(s or "").strip()[:10].replace("/", "-")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


_snapshot_cache: Dict = {"key": None, "val": None}


def _macro_snapshot(as_of: str = None) -> Dict:
    """macro_daily 最新一条的 us10y / brent（读库，零外部请求）。

    ★ `date` 是 TEXT 且混着 `2026/9/7` 斜杠格式 ⇒ **解析成 datetime 后排序**（见上）。
      逐条尝试直到解析出需要的键（有些行 data_json 可能不完整）。

    ★★ 2026-11-04（实测）：整表扫描 + 逐行解析 `data_json` 单次 **26.9 秒**
      —— 表只有 44 行，但单行 JSON 有几百 KB（整份 macro 快照），国内拉 Supabase 慢。
      本函数是 `_live_macro()` 的**降级路径**，正常走不到；但一旦上游抖动，
      每 120s 轮询都会卡 27 秒 ⇒ 必须缓存。key = 截止日（当天内容只变一次）。
    """
    ck = str(as_of or "")[:10]
    if _snapshot_cache["key"] == ck:
        return _snapshot_cache["val"]
    try:
        # ★ 2026-11-04：加 LIMIT —— 只要最近 6 条，没必要把整表 + 全部 data_json 拉回来
        #   （同 `_brent_peak` 的 16.5 秒问题，见其注释）
        rows = db.fetch("SELECT date, data_json FROM macro_daily "
                        "ORDER BY date DESC LIMIT 400") or []
    except Exception as e:
        return {"ok": False, "detail": f"macro_daily 不可读: {str(e)[:60]}"}
    cutoff = str(as_of or "")[:10]
    cut_dt = None
    if cutoff:
        try:
            cut_dt = datetime.strptime(cutoff, "%Y-%m-%d")
        except ValueError:
            cut_dt = None
    parsed = []
    for r in rows:
        dt = _parse_macro_date(r.get("date"))
        if dt is None:
            continue
        if cut_dt is not None and dt > cut_dt:
            continue
        parsed.append((dt, r))
    parsed.sort(key=lambda x: x[0], reverse=True)
    for dt, r in parsed[:6]:
        try:
            d = json.loads(r.get("data_json") or "{}")
        except (ValueError, TypeError):
            continue
        panel = d.get("panel") or {}
        us10y = _num((panel.get("us10y") or {}).get("price"))
        brent = _num((panel.get("brent") or {}).get("price"))
        if us10y is not None or brent is not None:
            res = {"ok": True, "us10y": us10y, "brent": brent,
                   "date": dt.strftime("%Y-%m-%d"),
                   "generated_at": d.get("generated_at")}
            _snapshot_cache["key"] = ck
            _snapshot_cache["val"] = res
            return res
    return {"ok": False, "detail": "macro_daily 近 6 条都解析不出 us10y/brent"}


def _live_macro() -> Optional[Dict]:
    """实时宏观两项（10Y / 布伦特）—— 读 `app.macro` 的**共享 60s 缓存**，零边际请求。

    ★★ 2026-11-04（用户："观察器我想实时，尤其是市场底确认清单"）：
      第⑤条此前只读 `macro_daily`（**日频落库**，日批写一次）⇒ 盘中看到的分明是
      昨天的 10Y / 布伦特，而这两项恰恰是整张清单里唯一"分钟级会变、用户会盯着看"
      的数据（东财 `171.US10Y` / 布伦特都是实时的，早就有）。
      ⇒ 优先读 `get_macro_panel()`：工作台的宏观面板每轮都在刷它，`TTL_QUOTES=60`
        内命中缓存 ⇒ **不新增任何外部请求**；冷缓存时最多一次真实抓取。

      ⚠️ 失败返回 None，由调用方**回退 `macro_daily`** —— 宁可显示旧值并标注，
        也不能因为上游抖动整条变"不可用"（那是把故障放大给用户看）。
    """
    try:
        from app.macro import get_macro_panel
        panel = get_macro_panel() or {}
    except Exception as e:
        print(f"[pbw] 实时宏观不可用，回退 macro_daily: {str(e)[:80]}")
        return None
    us = _num((panel.get("us10y") or {}).get("price"))
    br = _num((panel.get("brent") or {}).get("price"))
    if us is None and br is None:
        return None
    return {"ok": True, "us10y": us, "brent": br, "live": True,
            "generated_at": (panel.get("generated_at") or panel.get("as_of")
                             or datetime.now().strftime("%Y-%m-%d %H:%M")),
            "detail": "实时面板"}


def _item_us10y_oil(as_of: str = None, use_live: bool = True,
                    peak_override: float = None) -> Dict:
    """第⑤条：10Y 美债 < 门槛 **且**（布伦特 < 门槛 或 自高点回落 > N%）。

    `use_live=True`（默认）优先实时面板，失败回退 `macro_daily`。
    ★ 抽成独立函数是为了让 `load()` 也能**现读现重算**这一条（见 `load` 内注释）。

    ★★ 2026-11-04（实测踩到）：`peak_override` 参数是为 `load()` 准备的。
      `_brent_peak()` 要读 `macro_daily` 的 `data_json` —— 那张表只有 **44 行**，
      但单行 JSON 有几百 KB（整份 macro 快照），国内到 Supabase 拉一次要 **12.7 秒**。
      `load()` 每次请求都重算第⑤条 ⇒ 每 2 分钟卡 12 秒，必然超时。
      ⇒ 历史峰值**一天只变一次**，落库时就存在条目里了
        （`evaluate()` 算的那份 `items.us10y_or_oil.peak`）⇒ `load()`
        直接把它传进来，**完全跳过扫库**。
      ⚠️ 老数据（改造前落的行）没有 `peak` 字段 ⇒ 传 None → 回退查库一次，
        之后日批重写就带上了。
    """
    m = (_live_macro() if use_live else None) or _macro_snapshot(as_of=as_of)
    if not m.get("ok"):
        return {"checked": False, "source": "auto", "insufficient": True,
                "live": False, "detail": m.get("detail") or "宏观快照不可用"}

    us, br = m.get("us10y"), m.get("brent")
    peak = peak_override if peak_override is not None else _brent_peak(as_of=as_of)
    # ★ 实时价要参与峰值 —— 否则"今天创新高、自高点回落算成 0%"是自相矛盾的
    if peak is not None and br is not None:
        peak = max(peak, br)
    dd = round((peak - br) / peak * 100, 1) if (peak and br and peak > 0) else None
    ok_us = (us is not None and us < PBW_US10Y)
    # 油价侧两种"便宜"都算：绝对值 < 门槛，或已从近 N 条高点回落 > N%
    ok_oil = ((br is not None and br < PBW_BRENT)
              or (dd is not None and dd > PBW_BRENT_DRAWDOWN))
    parts = []
    if us is not None:
        parts.append(f"10Y {us:.2f}%（需 <{PBW_US10Y:g}%）")
    if br is not None:
        _oil = (f"布伦特 {br:.1f}（需 <{PBW_BRENT:g}"
                f" 或自高点回落 >{PBW_BRENT_DRAWDOWN:g}%")
        if dd is not None:
            _oil += f"，当前自高点 {peak:.1f} 已回落 {dd:g}%"
        parts.append(_oil + "）")
    return {
        # ★★ 2026-10-30：**`或` 改成 `且`**（简报第 2 项）。
        #   原 `ok_us or ok_oil` 的问题：只要油价便宜就能抵掉长端利率，
        #   而"油价高 + 长端高"恰恰是滞胀组合 —— 该组合下"市场底成立"是误判。
        #   ⚠️ key 仍叫 `us10y_or_oil`（改了会破坏前端与历史行的一致性），
        #      但语义已是 and，见本条 detail。
        "checked": bool(ok_us and ok_oil),
        "source": "auto:live" if m.get("live") else "auto",
        "live": bool(m.get("live")),
        "insufficient": (us is None and br is None),
        "us10y": us, "brent": br, "peak": peak, "drawdown_pct": dd,
        "ok_us": ok_us, "ok_oil": ok_oil,
        "detail": "；".join(parts) or "无数据",
        "as_of": m.get("generated_at") or m.get("date"),
    }


def _position_hint(n_checked: int, n_total: int) -> str:
    """仓位提示文案（**不自动执行**）。`evaluate` 与 `load` 共用，避免两处文案漂移。"""
    if n_checked >= PBW_PASS:
        return (f"清单 {n_checked}/{n_total} 已达 {PBW_PASS} 条门槛 ⇒ "
                "市场底**候选确认**（仍属观察结论，不自动改仓位）")
    return (f"清单 {n_checked}/{n_total} 未达 {PBW_PASS} 条 ⇒ "
            f"建议总仓位上限 {PBW_POSITION_CAP:g}%（提示，不自动执行）")


_peak_cache: Dict = {"key": None, "val": None}


def _brent_peak(as_of: str = None, days: int = None) -> Optional[float]:
    """近 N 条快照里布伦特的**最高价**，用于"自高点回落"判据。

    ★ 2026-10-30（简报第 2 项）：单看绝对水平不够 —— 油价从 118 跌到 99
      和从 60 涨到 99 是两件事，前者是"风险已释放"，后者是"正在变贵"。
      回落幅度 = (peak - 当前) / peak，与绝对门槛是**并集**关系（任一满足即可）。
    ★ 数据源仍是 `macro_daily`（零外部请求）；窗口按**条数**而非日历天，
      因为快照本身可能有缺口（实测 10-24/25 周末无数据）。

    ★★ 2026-11-04（实测踩到）：旧实现 `SELECT date, data_json FROM macro_daily`
      —— **全表**取回再逐行 `json.loads`，单次耗时 **16.5 秒**。以前只在日批跑一次
      还看不出问题；改成"第⑤条每次请求都重算"之后，前端每 2 分钟卡 16 秒必然超时。
      ⇒ 两处一起修：
        ① SQL 加 `LIMIT`：历史峰值只需要最近 N 条，取 400 条足够覆盖 60 个交易日
           （即使 `date` 混着 `2026/9/7` 斜杠格式导致字符串排序不准，条数余量也够）；
        ② 进程内缓存（key = 截止日 + 条数）：峰值来自历史，**一天只变一次**，
           没必要每次请求都重新扫库。
    """
    n = int(days or PBW_BRENT_PEAK_DAYS)
    ck = (str(as_of or "")[:10], n)
    if _peak_cache["key"] == ck:
        return _peak_cache["val"]
    # ★★ 2026-11-04（实测 12.7 秒）：根因不是行数（`macro_daily` 只有 44 行），
    #   而是**单行 `data_json` 有几百 KB**（整份 macro 快照）—— 44 行就是十几 MB，
    #   国内拉 Supabase 只能 1MB/s 上下。⇒ 在**服务端**用 PG 的 JSON 操作符
    #   取出那一个数字，传输量从 MB 级降到 KB 级。
    #   ⚠️ 测试跑 SQLite（不支持 `::jsonb`）⇒ 语法错误被捕获后走旧语法，
    #      结果完全一致，只是慢（测试数据量小，无所谓）。
    slim = True
    try:
        rows = db.fetch(
            "SELECT date, (data_json::jsonb->'panel'->'brent'->>'price') AS brent "
            "FROM macro_daily ORDER BY date DESC LIMIT 400") or []
    except Exception:
        slim = False
        rows = []
    if slim and not rows:
        slim = False          # 有些驱动静默返回空（不抛异常）⇒ 不能据此认定"没有数据"
    if not slim:
        try:
            rows = db.fetch("SELECT date, data_json FROM macro_daily "
                            "ORDER BY date DESC LIMIT 400") or []
        except Exception:
            return None
    cut = _parse_macro_date(as_of) if as_of else None
    parsed = []
    for r in rows:
        dt = _parse_macro_date(r.get("date"))
        if dt is None:
            continue
        if cut is not None and dt > cut:
            continue
        parsed.append((dt, r))
    parsed.sort(key=lambda x: x[0], reverse=True)
    vals: List[float] = []
    for _, r in parsed[:n]:
        if slim:
            p = _num(r.get("brent"))
        else:
            try:
                d = json.loads(r.get("data_json") or "{}")
            except (ValueError, TypeError):
                continue
            p = _num(((d.get("panel") or {}).get("brent") or {}).get("price"))
        if p is not None:
            vals.append(p)
    peak = max(vals) if vals else None
    _peak_cache["key"] = ck
    _peak_cache["val"] = peak
    return peak


# ────────────────────────────────────────────────────────────────
#  判定
# ────────────────────────────────────────────────────────────────
def _manual_of(day: str) -> Dict:
    ensure_table()
    try:
        r = db.fetch_one("SELECT manual_nation_team, manual_note, manual_at "
                         "FROM policy_bottom_watch WHERE date = %s", (day,))
    except Exception:
        return {}
    if not r:
        return {}
    return {"checked": bool(r.get("manual_nation_team")), "note": r.get("manual_note") or "",
            "ts": str(r.get("manual_at") or "")}


def nation_hint(day: str) -> Dict:
    """第①条的**自动提示**字段（读日批写入的公告扫描结果，一次小 SELECT）。

    ★ 与"人工打勾"严格分离：本函数只产出展示用字段，**绝不改 checked**。
    ★ 历史行兼容：2026-10-19 之前落库的 `checklist_json` 没有这些字段
      ⇒ 必须在 `load()` 里**现读现合并**，否则老行永远显示不出提示
      （本次实测踩到：接口返回的 ① 全是 None）。
    """
    aw = None
    hint_text = ""
    try:
        from app import policy_announcements as pa
        aw = pa.load(day)
        if aw:
            hint_text = pa.summarize(aw)
        else:
            # ★ 2026-11-09（用户实测："自动检查：尚未运行"其实是假象）：
            #   原来当日没数据就一律报"尚未运行（日批上线后自动填充）"，
            #   但实测表里**已有历史数据**（11-06 的 15 条）⇒ 用户以为自动检查从没跑过。
            #   现区分三种：当日有 / 当日无但历史有 / 真的从未跑过，
            #   与 `etf_hint`（"当日尚未披露，沿用 X"）口径对齐。
            _latest = pa.latest_day()
            if _latest:
                hint_text = (f"当日（{day}）无公告扫描结果；最近一次 {_latest}"
                             "（日批每个交易日扫描，非交易日不跑）")
            else:
                hint_text = "自动检查：尚未运行（日批上线后自动填充）"
    except Exception:
        aw = None
    hints = (aw or {}).get("hits") or []
    if aw is None:
        status = "none"          # 日批还没跑过 → 中性，不报错
    elif not aw.get("ok"):
        status = "unavailable"   # ★ 抓取失败 ≠ 没有公告
    else:
        status = "found" if hints else "clear"
    # ★ 2026-10-23：回购/增持公告密度（承接盘强度；只展示，不参与打勾）
    flow5 = {}
    flow_text = ""
    try:
        from app import policy_announcements as pa
        flow5 = pa.density(5)
        if flow5.get("to"):
            w = (f"{flow5.get('from', '')[5:]}~{flow5.get('to', '')[5:]}"
                 if flow5.get("from") else "")
            flow_text = (f"近{flow5.get('window_days', 3)}日（{w}）"
                         f"回购 {flow5['buyback']} 条 / 增持 {flow5['increase']} 条"
                         "（承接盘强度，仅参考）")
    except Exception:
        flow5 = {}
    return {
        "hints": hints,
        "hint_count": len(hints),
        "hint_status": status,
        "hint_text": hint_text,
        "hint_scanned": (aw or {}).get("scanned") if aw else None,
        "flow5": flow5,
        "flow_text": flow_text,
    }


def etf_hint(day: str) -> Dict:
    """第①条的**份额异动证据**（宽基 ETF 申购；读日批写入的 `etf_share_watch`）。

    ★ 与公告提示不同：这一层**参与** checked 计算（见 evaluate 里的 `auto_checked`）——
      因为用户 2026-10-19 明确："连续 2 日放大升级为确认信号，这正是第①项该自动打勾的条件"。
      但仍保留**人工覆盖**：一旦有人点过打勾/取消（`manual_at` 非空），以人工为准。
    """
    ew = None
    text = ""
    try:
        from app import etf_share_watch as ew_mod
        ew = ew_mod.load(day)
        text = ew_mod.summarize(ew) if ew else "份额异动：尚未运行（日批上线后自动填充）"
    except Exception:
        ew = None
    rows = (ew or {}).get("rows") or []
    sus = [r for r in rows if r.get("suspicious")]
    if ew is None:
        status = "none"
    else:
        status = "confirmed" if ew.get("confirmed") else ("watch" if sus else "clear")
    return {
        "etf_rows": rows,
        "etf_hits": sus,
        "etf_status": status,                       # confirmed / watch / clear / none
        "etf_confirmed": bool((ew or {}).get("confirmed")),
        "etf_text": text,
        # 用真实数据日（T+1 未披露时是最近一份，见 etf_share_watch.load）
        "etf_date": (ew or {}).get("data_date") or (ew or {}).get("date") or "",
    }


def evaluate(day: str = None, manual: Dict = None) -> Dict:
    """计算某日清单。`manual` 不传时读库中该日的人工打勾记录。

    返回结构见模块头/计划（items + n_checked + crossed_4 + position_hint）。
    """
    ensure_table()
    day = str(day or _default_day())[:10]
    manual = manual if manual is not None else _manual_of(day)

    items: Dict[str, Dict] = {}

    # ① 国家队公告（**人工打勾** + 公告自动提示 + 份额异动证据）
    #   三层证据严格分开：
    #     · 公告提示 = 事实（"标题里有汇金/国新/诚通"）→ **不参与 checked**
    #     · 份额异动 = 行为证据（"宽基 ETF 份额连续 2 日放大"）→ **参与 checked**（用户指定）
    #     · 人工打勾 = 结论；**一旦人工做过判断（manual_at 非空），以人工为准**（可覆盖自动）
    hint = nation_hint(day)
    etf = etf_hint(day)
    m = manual or {}
    manual_decided = bool(m.get("ts"))
    auto_checked = bool(etf.get("etf_confirmed"))
    checked = bool(m.get("checked")) if manual_decided else auto_checked
    if manual_decided:
        source = "manual"
    elif auto_checked:
        source = "auto:etf_share"
    else:
        source = "manual"
    items["nation_team_ann"] = {
        "checked": checked,
        "source": source,
        "auto_checked": auto_checked,
        "manual_decided": manual_decided,
        "auto_reason": (etf.get("etf_text") if auto_checked else ""),
        "note": m.get("note") or ("自动：宽基 ETF 份额连续放大" if auto_checked
                                  else "未确认（有公告请人工打勾）"),
        "ts": m.get("ts") or "",
        # ── 公告提示（只展示，不参与 checked 计算） ──
        **hint,
        # ── 份额异动（参与 checked） ──
        **etf,
    }

    # ② 成交连续地量
    series, src = _amount_series(limit=max(PBW_AMOUNT_DAYS + 2, 6), as_of=day)
    last_n = [v for _, v in series[-PBW_AMOUNT_DAYS:]]
    if len(series) < PBW_AMOUNT_DAYS:
        items["amount_dry_up"] = {
            "checked": False, "source": "auto", "insufficient": True,
            "value": round(series[-1][1], 0) if series else None, "unit": "亿",
            "detail": (f"历史不足（{len(series)}/{PBW_AMOUNT_DAYS} 个交易日，源={src}）"
                       " ⇒ 从上线日起积累，不猜"),
        }
    else:
        items["amount_dry_up"] = {
            "checked": all(v < PBW_AMOUNT_YI for v in last_n),
            "source": "auto", "insufficient": False,
            "value": [round(v, 0) for v in last_n], "unit": "亿",
            "window": f"近{PBW_AMOUNT_DAYS}日", "source_detail": src,
            "detail": (f"近{PBW_AMOUNT_DAYS}日 {'/'.join(f'{v:.0f}' for v in last_n)} 亿"
                       f"（门槛 <{PBW_AMOUNT_YI:.0f} 亿，源={src}）"),
        }

    # ③ 创业板周线止跌
    cw = _chinext_weekly(as_of=day)
    items["chinext_weekly"] = {"source": "auto", **cw}

    # ④ 涨跌比连续 2 日 > 0.8
    bseries, bbad = _breadth_series(limit=max(PBW_RATIO_DAYS + 3, 5), as_of=day)
    last_r = [v for _, v in bseries[-PBW_RATIO_DAYS:]]
    if len(bseries) < PBW_RATIO_DAYS:
        items["breadth_ratio_2d"] = {
            "checked": False, "source": "auto", "insufficient": True,
            "values": last_r,
            "detail": (f"有效历史不足（{len(bseries)}/{PBW_RATIO_DAYS} 日）"
                       + (f"；剔除 {', '.join(bbad[-3:])}" if bbad else "")),
        }
    else:
        items["breadth_ratio_2d"] = {
            "checked": all(v > PBW_RATIO for v in last_r),
            "source": "auto", "insufficient": False,
            "values": last_r,
            "detail": (f"近{PBW_RATIO_DAYS}日 涨跌比 {'/'.join(f'{v:.2f}' for v in last_r)}"
                       f"（门槛 >{PBW_RATIO:g}）"
                       + (f"；剔除 {', '.join(bbad[-2:])}" if bbad else "")),
        }

    # ⑤ 10Y / 油价（★ 2026-11-04：抽到 `_item_us10y_oil`，默认读**实时面板**）
    items["us10y_or_oil"] = _item_us10y_oil(day)

    # ⑥ 强势板块（银行）补跌日（2026-10-23）
    items["bank_catchdown"] = {"source": "auto", **_bank_catchdown(as_of=day)}

    n_checked = sum(1 for v in items.values() if v.get("checked"))
    n_total = len(items)
    prev_n = _prev_checked(day)
    crossed = bool(n_checked >= PBW_PASS and (prev_n is None or prev_n < PBW_PASS))

    hint = _position_hint(n_checked, n_total)

    return {"date": day, "items": items, "n_checked": n_checked, "n_total": n_total,
            "crossed_4": crossed, "position_hint": hint,
            "prev_n_checked": prev_n}


def _prev_checked(day: str) -> Optional[int]:
    try:
        r = db.fetch_one("SELECT n_checked FROM policy_bottom_watch WHERE date < %s "
                         "ORDER BY date DESC LIMIT 1", (day,))
        return int(r["n_checked"]) if r and r.get("n_checked") is not None else None
    except Exception:
        return None


# ────────────────────────────────────────────────────────────────
#  落库 / 读取 / 人工打勾
# ────────────────────────────────────────────────────────────────
def save(data: Dict) -> bool:
    """幂等落库（同日覆盖，但**保留人工打勾**）。"""
    ensure_table()
    day = str(data.get("date"))[:10]
    manual = _manual_of(day)
    try:
        db.upsert("policy_bottom_watch", {
            "date": day,
            "checklist_json": json.dumps(
                {k: v for k, v in data.items() if k != "date"}, ensure_ascii=False),
            "n_checked": int(data.get("n_checked") or 0),
            "n_total": int(data.get("n_total") or 5),
            "crossed_4": 1 if data.get("crossed_4") else 0,
            "manual_nation_team": 1 if manual.get("checked") else 0,
            "manual_note": manual.get("note") or "",
            "manual_at": manual.get("ts") or "",
            "created_at": datetime.now().isoformat(),
        }, conflict_columns=["date"])
        return True
    except Exception as e:
        print(f"[pbw] 落库失败: {str(e)[:100]}")      # ASCII（铁律⑥）
        return False


def load(day: str = None) -> Optional[Dict]:
    ensure_table()
    day = str(day or _default_day())[:10]
    try:
        r = db.fetch_one("SELECT * FROM policy_bottom_watch WHERE date = %s", (day,))
    except Exception:
        return None
    if not r:
        return None
    d = dict(r)
    try:
        body = json.loads(d.get("checklist_json") or "{}")
    except (ValueError, TypeError):
        body = {}
    body["date"] = day
    body["manual"] = {"checked": bool(d.get("manual_nation_team")),
                      "note": d.get("manual_note") or "", "ts": str(d.get("manual_at") or "")}
    # ★★ 2026-10-19：**现读现合并**自动提示。
    #   原因：旧行（10-19 之前落库）的 `checklist_json` 里没有 hints 字段，
    #   而接口优先返回落库行 ⇒ 不合并的话老行永远显示不出提示（实测踩到）。
    #   只覆盖提示字段，**不动 checked / n_checked**（打勾仍以库里的人工记录为准）。
    try:
        it = body.setdefault("items", {}).setdefault("nation_team_ann", {})
        it.update(nation_hint(day))
        it.update(etf_hint(day))
    except Exception:
        pass
    # ★★ 2026-11-04（用户："观察器我想实时，尤其是市场底确认清单"）：
    #   **第⑤条现读现重算** —— `macro_daily` 是日频（日批写一次），落库快照里的
    #   10Y / 布伦特盘中**必然是旧值**，而这一条恰恰是整张清单里唯一
    #   分钟级会变、又最常被盯着的（东财 171.US10Y / 布伦特早就是实时的）。
    #   ⚠️ **只重算这一条**：其余五条是日频量（成交额/涨跌比/周线/银行补跌），
    #      重算要打外部请求，而它们一天只变一次 —— 为"实时"付这个代价不值。
    #   ⚠️ 只在"看最近交易日"时重算：回放历史日必须用当天口径，
    #      否则会把今天的实时价贴到历史清单上（"写入时刻冒充数据时刻"的老毛病）。
    try:
        if body.get("items") and day == str(_default_day())[:10]:
            _old = body["items"].get("us10y_or_oil") or {}
            # ★ 峰值用**落库那份**（历史高点一天只变一次）⇒ 这里不扫 macro_daily，
            #   否则每次请求要拉 12.7 秒的大 JSON（见 `_item_us10y_oil` 注释）
            _new = _item_us10y_oil(day, peak_override=_old.get("peak"))
            body["items"]["us10y_or_oil"] = _new
            if bool(_new.get("checked")) != bool(_old.get("checked")):
                # 勾选状态真的变了 ⇒ 必须同步重算汇总，
                # 否则顶部 "N/6" 与条目**自相矛盾**（这类不一致比旧值更难排查）
                n = sum(1 for v in body["items"].values() if v.get("checked"))
                total = int(body.get("n_total") or len(body["items"]))
                body["n_checked"] = n
                body["position_hint"] = _position_hint(n, total)
                _prev = body.get("prev_n_checked")
                body["crossed_4"] = bool(
                    n >= PBW_PASS and (_prev is None or int(_prev) < PBW_PASS))
            body["live_checked_at"] = _new.get("as_of") or ""
    except Exception as e:
        print(f"[pbw] 第⑤条实时重算失败（返回落库快照）: {str(e)[:80]}")
    return body


def confirm_nation_team(day: str, checked: bool, note: str = "") -> Dict:
    """第①条人工打勾（唯一人工项）。打勾后**立即重算**当日清单并落库。"""
    ensure_table()
    day = str(day or _default_day())[:10]
    ts = datetime.now().isoformat()
    manual = {"checked": bool(checked), "note": note or "", "ts": ts}
    data = evaluate(day, manual=manual)
    # evaluate 已带 manual；save 会从库里读旧 manual ⇒ 先把 manual 写进去
    try:
        db.upsert("policy_bottom_watch", {
            "date": day,
            "checklist_json": json.dumps(
                {k: v for k, v in data.items() if k != "date"}, ensure_ascii=False),
            "n_checked": int(data.get("n_checked") or 0),
            "n_total": int(data.get("n_total") or 5),
            "crossed_4": 1 if data.get("crossed_4") else 0,
            "manual_nation_team": 1 if checked else 0,
            "manual_note": note or "",
            "manual_at": ts,
            "created_at": ts,
        }, conflict_columns=["date"])
    except Exception as e:
        print(f"[pbw] 人工打勾落库失败: {str(e)[:100]}")
        return {"ok": False, "error": str(e)[:100]}
    return {"ok": True, **data}


# ────────────────────────────────────────────────────────────────
#  渲染（日报 / 简报共用同一份文案，避免漂移）
# ────────────────────────────────────────────────────────────────
_ITEM_CN = (
    ("nation_team_ann", "国家队新公告"),
    ("amount_dry_up", "成交连续地量"),
    ("chinext_weekly", "创业板周线止跌"),
    ("breadth_ratio_2d", "涨跌比连续转暖"),
    ("us10y_or_oil", "美债/油价缓和"),
    ("bank_catchdown", "强势板块补跌"),
)


def render_markdown(data: Dict = None, prefix: str = "") -> str:
    data = data or load()
    if not data:
        return f"{prefix}- 市场底清单：暂无（当日未计算）"
    lines = [f"{prefix}**市场底确认清单 {data.get('n_checked')}/{data.get('n_total')}**"]
    for key, cn in _ITEM_CN:
        it = (data.get("items") or {}).get(key) or {}
        if it.get("checked"):
            mark = "✅"
        elif it.get("insufficient"):
            mark = "⬜(数据不足)"
        else:
            mark = "⬜"
        lines.append(f"{prefix}- {mark} {cn}：{it.get('detail') or it.get('note') or '—'}")
        if key == "nation_team_ann":
            # ★ 2026-10-19：三层证据分开写 —— 公告=事实、份额=行为证据、打勾=结论
            if it.get("hint_text"):
                lines.append(f"{prefix}  {it['hint_text']}")
            if it.get("etf_text"):
                lines.append(f"{prefix}  {it['etf_text']}")
            if it.get("flow_text"):
                lines.append(f"{prefix}  {it['flow_text']}")
    lines.append(f"{prefix}- {data.get('position_hint') or ''}")
    return "\n".join(lines)


def run_daily(day: str = None) -> Dict:
    """日批入口：算 + 落库 + 返回（异常不外抛，避免拖垮日批）。

    ★ 幂等：同一天重跑时，若当日行**已经**标记过 crossed_4，则不再触发推送
      （否则补跑/重试会把"跨过 4/5"重复推企微 —— 与本项目"告警脱敏"纪律冲突）。
    """
    try:
        day = str(day or _default_day())[:10]
        prev_today = load(day) or {}
        already_crossed = bool(prev_today.get("crossed_4"))
        data = evaluate(day)
        # ★ 2026-10-25（BK-59，审查 P0）：crossed_4 **只置 True 不回写 False**——
        #   旧实现"已跨过就强制改 False 落库"，而落库值恰是下次 already_crossed 的
        #   判据 ⇒ 第 1 次重跑抹掉标记、第 2 次重跑重新判定跨越并再次返回 True
        #   ⇒ ≥2 次重跑**重复推企微**。语义改为"当日一旦跨过，当日恒为跨过"
        #   （"首次跨过当日推一次"的口径不变）；推送信号改用独立的 **first_cross**
        #   （= 本次评估跨过 ∧ 此前当日未标记），调用方（daily_batch）按它推送。
        first_cross = bool(data.get("crossed_4")) and not already_crossed
        data["crossed_4"] = bool(data.get("crossed_4")) or already_crossed
        save(data)
        return {"ok": True, "date": data["date"], "n_checked": data["n_checked"],
                # ★ 2026-11-04：**必须回传 n_total** —— 日批侧原来写死 `/5`，
                #   而 10-23 加上第⑥条（银行补跌）后已是 **6 条** ⇒ 日志/推送
                #   一直显示 "2/5"，与页面上的 "2/6" 对不上（用户会以为是两个数）。
                "n_total": data.get("n_total"),
                # crossed_4 = 首次跨过（推送信号，与日批调用方的历史键名兼容）
                "crossed_4": first_cross, "first_cross": first_cross,
                "today_crossed": data["crossed_4"],
                "already_crossed": already_crossed}
    except Exception as e:
        print(f"[pbw] 每日计算失败: {str(e)[:120]}")
        return {"ok": False, "error": str(e)[:120]}
