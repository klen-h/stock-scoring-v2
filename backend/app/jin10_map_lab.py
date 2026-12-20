# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】消息映射股 · 策略筛选与回测研究（只读，2026-12-20）
================================================================================
回答：只做「消息映射的个股」，项目里哪些策略胜率较高？统一参数回测结果如何？

一、消息映射的个股（范围定义）
  · 来源：`jin10_stock_map` 每个映射日 D 的 `themes_json` 全部主题/分组/个股，
    按代码去重（同一只票跨主题只算一次）。
  · 时点：映射由日批调度在交易日 09:10（开盘前）生成，D 开盘价可执行；
    本回测**主口径 = D 开盘入场**（信号只用到 D-1 收盘数据 + 当日盘前映射），无前视。
  · 过滤：6 位 A 股；D 日有行情且成交量>0（排除停牌/无数据）；排除 ST/退市；
    排除 D 日一字涨停开盘（买不进；open==high==low 且较前收 ≥9.5%）。
  · 可用样本：`jin10_stock_map` 当前仅 2026-12-07~12-18 共 8 个映射日 / 142 个股日
    （109 只去重代码）。T+1 主口径 8 个映射日全部可评估；T+3 完整 6 日；T+5 完整 4 日。
    ⚠️ 样本很小：结论只能作为方向线索，不能当作"策略已稳"。

二、"胜率较高"判定依据（2026-12-20 冻结，先定口径再看结果）
  A. 项目历史初筛（先用项目 4 个月数据筛"原本胜率就较高"的策略）：
     · 战法：2026-08-20~2026-12-18（81 交易日），持 3 日（对齐 exit_policy v2）
     · 候选因子规则：2026-10-23~2026-12-18（40 交易日，受 stock_facts_wide 起点约束）
     · 门槛：已平笔数 ≥30；胜率 ≥55%（项目白名单 paper_trading.auto_refresh_whitelist 口径）；
       盈亏比 ≥1.1；均净收益 >0；统计周期 ≥30 交易日
  B. 消息映射股回测判定（主口径 T+1，映射日开盘→收盘，扣 0.3% 双边成本）：
     · 样本：已平笔数 ≥30 且覆盖 ≥6 个映射日
     · PASS：胜率 ≥55%、盈亏比 ≥1.1、均净收益 >0，且胜率高于全买等权基准 ≥5pp
     · NEAR（观察区）：胜率 ≥50%、盈亏比 ≥1.2、均净收益 >0，且胜率高于 all_equal 与 random5
     · KILL：均净收益 ≤0 或 盈亏比 <1.0；其余 FAIL
     · 同时给出 T+3 / T+5 敏感性，避免只挑好看的周期。

三、回测参数
  · 资金：每策略独立 1,000,000 元虚拟本金；等权分配（Top5 策略每日最多 5 只，各 20%；
    全买等权按当日有效映射股等权）；不叠加杠杆；不考虑整手取整（等权净值法）。
  · 交易频率：仅在映射日产生信号；主口径 T+1（日内开盘→收盘），另测持有 3/5 交易日。
  · 成本：`backtest.engine.DEFAULT_COSTS["stock"]` 双边合计 0.30%
    （佣金 0.05%×2 + 滑点 0.05%×2 + 印花税 0.1% 卖出）。
  · 行情：本地 `backtest_prices` 优先 → 项目数据层（东财/腾讯）→ 新浪日线兜底；
    统一用当日 open/close（前复权口径的小幅差异只影响形态类策略，本模块主表为因子规则）。

四、比较的策略范围
  1) 映射股基准/映射规则：全买等权、随机5、第一主线全部；
  2) 项目候选因子规则（映射股可执行版）：主力净流入Top5、综合评分Top5、
     主力净流入Top5·行业分散、主力净流入Top5·高开>3%放弃、主力净流入Top5·次日开盘；
  3) 项目 10 个战法：在历史初筛中逐一评估；映射股上与 `strategy_results` 交集极少
     （见 war_intersection），单独回测样本不足，故只做覆盖度说明，不硬凑胜率。
================================================================================
"""
import json
import math
import random
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import requests

from app import candidate_lab as lab
from app.backtest import data as bd
from app.database import db

# ── 冻结参数 ────────────────────────────────────────────────────────────────
FORWARD_START = "2026-12-07"
END = "2026-12-18"
LOOKBACK_START = "2026-09-01"
CAPITAL = 1_000_000.0
COST_RATE = lab._TOTAL_COST          # 0.003（单边佣金+滑点，卖出印花税；双边合计 0.30%）
COST_TOTAL_PCT = round(COST_RATE * 100, 3)
HOLD_PRIMARY = 1
HOLDS = (1, 3, 5)
TOP_N = 5
GAP_FILTER = 0.03

SCREEN_WAR_START = "2026-08-20"
SCREEN_FACTOR_START = "2026-10-23"
SCREEN_END = "2026-12-18"
SCREEN_WAR_HOLD = 3
SCREEN_FACTOR_HOLD = 5
SCREEN_MIN_TRADES = 30
SCREEN_MIN_WIN = 55.0
SCREEN_MIN_PF = 1.1
SCREEN_MIN_AVG = 0.0
SCREEN_MIN_PERIOD_DAYS = 30

MAPPED_MIN_TRADES = 30
MAPPED_MIN_DAYS = 6
MAPPED_PASS_WIN = 55.0
MAPPED_PASS_PF = 1.1
MAPPED_NEAR_WIN = 50.0
MAPPED_NEAR_PF = 1.2
MAPPED_BEAT_ALL_EQUAL_PP = 5.0

BASELINE_KEYS = ("all_equal", "random5")

MAPPED_STRATEGIES: List[Dict] = [
    {"key": "all_equal", "label": "全买等权（基准）", "base": "all"},
    {"key": "random5", "label": "随机5只·20组均值（基准）", "base": "random"},
    {"key": "theme_first", "label": "第一主线全部", "base": "theme_first"},
    {"key": "flow_top5", "label": "主力净流入Top5", "base": "flow"},
    {"key": "score_top5", "label": "综合评分Top5", "base": "score"},
    {"key": "flow_div5", "label": "主力净流入Top5·行业分散", "base": "flow_div"},
    {"key": "flow_top5_gap3", "label": "主力净流入Top5·高开>3%放弃", "base": "flow",
     "gap": GAP_FILTER},
    {"key": "flow_top5_next_open", "label": "主力净流入Top5·次日开盘", "base": "flow",
     "entry_offset": 1},
]

CRITERIA = {
    "screen": {
        "war_period": [SCREEN_WAR_START, SCREEN_END],
        "factor_period": [SCREEN_FACTOR_START, SCREEN_END],
        "min_trades": SCREEN_MIN_TRADES,
        "min_win_rate_pct": SCREEN_MIN_WIN,
        "min_profit_factor": SCREEN_MIN_PF,
        "min_avg_ret_pct": SCREEN_MIN_AVG,
        "min_period_trading_days": SCREEN_MIN_PERIOD_DAYS,
    },
    "mapped": {
        "horizon_primary": HOLD_PRIMARY,
        "horizons": list(HOLDS),
        "min_trades": MAPPED_MIN_TRADES,
        "min_signal_days": MAPPED_MIN_DAYS,
        "pass": {"win_rate_pct": MAPPED_PASS_WIN, "profit_factor": MAPPED_PASS_PF,
                 "avg_ret_pct_gt": 0.0,
                 "beat_all_equal_pp": MAPPED_BEAT_ALL_EQUAL_PP},
        "near": {"win_rate_pct": MAPPED_NEAR_WIN, "profit_factor": MAPPED_NEAR_PF,
                 "avg_ret_pct_gt": 0.0, "beat": ["all_equal", "random5"]},
        "kill": {"avg_ret_pct_le": 0.0, "profit_factor_lt": 1.0},
    },
}

PARAMS = {
    "forward_start": FORWARD_START,
    "end": END,
    "capital": CAPITAL,
    "entry": "映射日 D 开盘价（09:10 盘前映射已知，无前视）",
    "exit_primary": "T+1：映射日 D 收盘价（持有 1 个交易日）",
    "exit_sensitivity": ["T+3：D+2 收盘", "T+5：D+4 收盘"],
    "cost": {"commission_pct_side": 0.05, "slippage_pct_side": 0.05,
             "stamp_sell_pct": 0.10, "round_trip_total_pct": COST_TOTAL_PCT},
    "position_sizing": "等权：Top5 策略每日最多 5 只各 20%；全买按当日有效映射股等权",
    "frequency": "仅映射日产生信号；T+1 主口径，T+3/T+5 敏感性",
    "top_n": TOP_N,
    "gap_filter": GAP_FILTER,
}


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _bj_now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


# ══════════════════════════════════════════════════════════════════════════
#  数据读取
# ══════════════════════════════════════════════════════════════════════════

def load_mappings() -> Tuple[Dict[str, Dict[str, Dict]], List[Dict]]:
    """读取 `jin10_stock_map` → ({date: {code: item}}, meta)。"""
    rows = db.fetch(
        "SELECT date, themes_json, n_themes, n_stocks FROM jin10_stock_map "
        "ORDER BY date") or []
    maps: Dict[str, Dict[str, Dict]] = {}
    meta: List[Dict] = []
    for r in rows:
        d = str(r.get("date") or "")[:10]
        if not d:
            continue
        try:
            themes = json.loads(r.get("themes_json") or "[]") or []
        except (json.JSONDecodeError, TypeError) as e:
            print(f"[map_lab] themes_json parse failed {d}: {str(e)[:60]}")
            themes = []
        items: Dict[str, Dict] = {}
        for ti, t in enumerate(themes):
            for g in (t.get("groups") or []):
                for s in (g.get("stocks") or []):
                    c = str(s.get("code") or "").strip()[:6]
                    if not c or not c.isdigit():
                        continue
                    if c in items:
                        continue
                    items[c] = {
                        "code": c, "name": str(s.get("name") or c),
                        "theme_idx": ti, "theme": str(t.get("title") or ""),
                        "direction": str(t.get("direction") or ""),
                        "group": str(g.get("name") or ""),
                        "industry": str(s.get("industry") or ""),
                        "note": str(s.get("note") or ""),
                    }
        maps[d] = items
        meta.append({"date": d, "n_themes": int(r.get("n_themes") or len(themes)),
                     "n_stocks": len(items)})
    return maps, meta


def _calendar(end: str = END) -> List[str]:
    rows = db.fetch(
        "SELECT DISTINCT date FROM backtest_prices WHERE code='sh000001' "
        "AND date >= %s AND date <= %s ORDER BY date", ("2026-11-01", end)) or []
    cal = [str(r.get("date") or "")[:10] for r in rows if r.get("date")]
    if not cal:
        rows = db.fetch(
            "SELECT DISTINCT date FROM backtest_prices WHERE code='sh000001' "
            "AND date <= %s ORDER BY date", (end,)) or []
        cal = [str(r.get("date") or "")[:10] for r in rows if r.get("date")][-40:]
    return cal


def _prev_day(cal: List[str], day: str) -> Optional[str]:
    try:
        i = cal.index(day)
    except ValueError:
        return None
    return cal[i - 1] if i > 0 else None


def _norm_rows(raw: List[Dict]) -> List[Dict]:
    out = []
    for x in raw or []:
        d = str(x.get("date") or "")[:10]
        if not d:
            continue
        item = {"date": d}
        ok = True
        for k in ("open", "high", "low", "close", "volume"):
            v = _num(x.get(k))
            if v is None:
                if k in ("open", "close"):
                    ok = False
                    break
                v = 0.0
            item[k] = v
        if ok:
            out.append(item)
    out.sort(key=lambda z: z["date"])
    return out


def _fetch_sina(code: str, sess: requests.Session) -> List[Dict]:
    if code.startswith("6"):
        sc = "sh" + code
    elif code.startswith(("0", "3")):
        sc = "sz" + code
    else:
        sc = "bj" + code
    try:
        r = sess.get(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "CN_MarketData.getKLineData",
            params={"symbol": sc, "scale": "240", "ma": "no", "datalen": "120"},
            timeout=8)
        data = r.json() if r.status_code == 200 else []
        rows = [{"date": x.get("day"), "open": x.get("open"), "high": x.get("high"),
                 "low": x.get("low"), "close": x.get("close"), "volume": x.get("volume")}
                for x in (data or []) if isinstance(x, dict) and x.get("day")]
        return _norm_rows(rows)
    except Exception as e:
        print(f"[map_lab] sina fetch {code} failed: {str(e)[:60]}")
        return []


def load_klines(codes: List[str]) -> Tuple[Dict[str, List[Dict]], Dict]:
    """取映射股日线：本地 backtest_prices → 项目数据层（东财/腾讯）→ 新浪兜底。"""
    uniq = sorted({str(c)[:6] for c in codes if c})
    out: Dict[str, List[Dict]] = {}
    sources = {"db": 0, "project": 0, "sina": 0, "missing": []}
    if not uniq:
        return out, sources
    ph = ",".join(["%s"] * len(uniq))
    rows = db.fetch(
        f"SELECT code, date, open, high, low, close, volume FROM backtest_prices "
        f"WHERE code IN ({ph}) AND date >= %s AND date <= %s",
        tuple(uniq) + (LOOKBACK_START, END)) or []
    by_code: Dict[str, List[Dict]] = defaultdict(list)
    for r in rows:
        c = str(r.get("code") or "")[:6]
        if c:
            by_code[c].append(r)
    for c, lst in by_code.items():
        norm = _norm_rows(lst)
        if len(norm) >= 5:
            out[c] = norm
            sources["db"] += 1
    remaining = [c for c in uniq if c not in out]

    # 项目数据层（先用 1 只探路；限流/失败立即切新浪，避免逐只重试拖时间）
    if remaining:
        first = remaining[0]
        try:
            rr = bd.fetch_history(first, years=1) or []
        except Exception as e:
            print(f"[map_lab] project fetch {first} failed: {str(e)[:60]}")
            rr = []
        if rr:
            out[first] = _norm_rows(rr)
            sources["project"] += 1
            remaining = remaining[1:]
            ok_more = True
            while remaining and ok_more:
                if bd.DISABLE_EASTMONEY or time.time() < bd._tencent_blocked_until:
                    break
                c = remaining[0]
                try:
                    rr = bd.fetch_history(c, years=1) or []
                except Exception as e:
                    print(f"[map_lab] project fetch {c} failed: {str(e)[:60]}")
                    rr = []
                if not rr:
                    break
                out[c] = _norm_rows(rr)
                sources["project"] += 1
                remaining = remaining[1:]
                time.sleep(0.05)

    if remaining:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0",
                             "Referer": "https://finance.sina.com.cn"})
        for c in remaining:
            rr = _fetch_sina(c, sess)
            if rr:
                out[c] = rr
                sources["sina"] += 1
            else:
                sources["missing"].append(c)
            time.sleep(0.03)
    return out, sources


def load_facts_for_mappings(maps: Dict[str, Dict[str, Dict]],
                            cal: List[str]) -> Dict[Tuple[str, str], Dict]:
    """读取映射日**前一交易日**的 stock_facts_wide（评分/主力净流入/行业）。"""
    prev_dates = sorted({pd for d in maps for pd in [_prev_day(cal, d)] if pd})
    codes = sorted({c for m in maps.values() for c in m})
    if not prev_dates or not codes:
        return {}
    ph_d = ",".join(["%s"] * len(prev_dates))
    ph_c = ",".join(["%s"] * len(codes))
    rows = db.fetch(
        f"SELECT date, code, score_total, flow5_amt_yi, industry FROM stock_facts_wide "
        f"WHERE date IN ({ph_d}) AND code IN ({ph_c})",
        tuple(prev_dates) + tuple(codes)) or []
    out: Dict[Tuple[str, str], Dict] = {}
    for r in rows:
        d = str(r.get("date") or "")[:10]
        c = str(r.get("code") or "")[:6]
        if d and c:
            out[(d, c)] = {
                "score": _num(r.get("score_total")),
                "flow": _num(r.get("flow5_amt_yi")),
                "industry": str(r.get("industry") or ""),
            }
    return out


# ══════════════════════════════════════════════════════════════════════════
#  纯函数：过滤 / 选股 / 统计 / 裁决
# ══════════════════════════════════════════════════════════════════════════

def tradable_reason(pqr: Dict[str, Dict], name: str, day: str,
                    prev_day: Optional[str]) -> str:
    """映射股当日不可交易原因；空串=可交易。"""
    b = pqr.get(day) if pqr else None
    if not b:
        return "no_bar"
    if float(b.get("volume") or 0) <= 0:
        return "paused"
    if "ST" in str(name or "").upper() or "退" in str(name or ""):
        return "st"
    if prev_day:
        prev = pqr.get(prev_day) or {}
        pc = _num(prev.get("close"))
        o, h, l = _num(b.get("open")), _num(b.get("high")), _num(b.get("low"))
        if pc and pc > 0 and o and h and l and h == l and o == h:
            if (o / pc - 1) >= 0.095:
                return "limit_up_open"
    return ""


def select_codes(strategy: Dict, day: str, items: Dict[str, Dict],
                 valid: List[str], facts_day: Dict[str, Dict]) -> List[str]:
    """按策略从映射股有效池选股；`facts_day` 为 map code -> {flow,score,industry}。"""
    base = strategy.get("base")
    if not valid:
        return []
    if base == "all":
        return list(valid)
    if base == "random":
        seed = strategy.get("seed")
        rng = random.Random(f"map|{day}|{seed}" if seed is not None else f"map|{day}")
        return rng.sample(valid, min(TOP_N, len(valid)))
    if base == "theme_first":
        return [c for c in valid if (items.get(c) or {}).get("theme_idx") == 0]
    if base in ("flow", "score", "flow_div"):
        key = "score" if base == "score" else "flow"
        pool = [(c, (facts_day.get(c) or {}).get(key)) for c in valid]
        pool = [(c, v) for c, v in pool if v is not None]
        pool.sort(key=lambda x: (-x[1], x[0]))
        if base != "flow_div":
            return [c for c, _ in pool[:TOP_N]]
        seen, out = set(), []
        for c, _ in pool:
            ind = ((facts_day.get(c) or {}).get("industry")
                   or (items.get(c) or {}).get("industry") or "未知")
            if ind in seen:
                continue
            seen.add(ind)
            out.append(c)
            if len(out) >= TOP_N:
                break
        return out
    return []


def gap_exceeded(entry_open: Optional[float], prev_close: Optional[float],
                 gap_filter: Optional[float]) -> bool:
    if not gap_filter or not entry_open or not prev_close or prev_close <= 0:
        return False
    return (entry_open / prev_close - 1) > float(gap_filter)


def wilson_ci(wins: int, n: int, z: float = 1.96) -> List[Optional[float]]:
    """二项比例 Wilson 95% 置信区间（百分比）。"""
    if n <= 0:
        return [None, None]
    p = wins / n
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    half = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / den
    return [round(max(0.0, center - half) * 100, 1),
            round(min(1.0, center + half) * 100, 1)]


def screen_verdict(n: int, win_rate: Optional[float], avg_ret: Optional[float],
                   profit_factor: Optional[float], baseline: bool = False) -> Tuple[str, str]:
    """项目历史初筛裁决（只依据冻结门槛）。"""
    if baseline:
        return "BASELINE", "基准（只作对照，不参与筛选）"
    if n < SCREEN_MIN_TRADES:
        return "INSUFFICIENT", f"样本不足（{n} 笔 <{SCREEN_MIN_TRADES}）"
    if win_rate is None:
        return "INSUFFICIENT", "无有效已平收益"
    if win_rate < SCREEN_MIN_WIN:
        return "FAIL", f"胜率 {win_rate}% <{SCREEN_MIN_WIN}%"
    if profit_factor is None or profit_factor < SCREEN_MIN_PF:
        return "FAIL", f"盈亏比 {profit_factor} <{SCREEN_MIN_PF}"
    if avg_ret is None or avg_ret <= SCREEN_MIN_AVG:
        return "FAIL", f"均收益 {avg_ret}% ≤{SCREEN_MIN_AVG}%"
    return "PASS", "样本/胜率/盈亏比/均收益全部达标"


def mapped_verdict(key: str, row: Dict, all_eq: Optional[Dict] = None,
                   rnd: Optional[Dict] = None) -> Tuple[str, str]:
    """消息映射股回测裁决（PASS / NEAR / FAIL / KILL / INSUFFICIENT / BASELINE）。"""
    if key in BASELINE_KEYS:
        return "BASELINE", "基准（只作对照，不参与筛选）"
    n = int(row.get("n") or 0)
    n_days = int(row.get("n_days") or 0)
    if n < MAPPED_MIN_TRADES or n_days < MAPPED_MIN_DAYS:
        return ("INSUFFICIENT",
                f"样本不足（{n} 笔 / {n_days} 个映射日；需 ≥{MAPPED_MIN_TRADES} 笔且 ≥{MAPPED_MIN_DAYS} 日）")
    win = row.get("win_rate")
    pf = row.get("profit_factor")
    avg = row.get("avg_ret")
    if win is None or avg is None:
        return "INSUFFICIENT", "无有效已平收益"
    if avg <= 0 or (pf is not None and pf < 1.0):
        return "KILL", f"均收益 {avg}% ≤0 或 盈亏比 {pf} <1.0"
    pass_reasons: List[str] = []
    if win < MAPPED_PASS_WIN:
        pass_reasons.append(f"胜率 {win}% <{MAPPED_PASS_WIN}%")
    if pf is None or pf < MAPPED_PASS_PF:
        pass_reasons.append(f"盈亏比 {pf} <{MAPPED_PASS_PF}")
    if all_eq and all_eq.get("win_rate") is not None:
        if win - all_eq["win_rate"] < MAPPED_BEAT_ALL_EQUAL_PP:
            pass_reasons.append(f"仅高于全买基准 {round(win - all_eq['win_rate'], 1)}pp")
    else:
        pass_reasons.append("缺 all_equal 基准")
    if not pass_reasons:
        return "PASS", "样本达标且胜率/盈亏比/基准超额全部达标"
    near_reasons: List[str] = []
    if win < MAPPED_NEAR_WIN:
        near_reasons.append(f"胜率 {win}% <{MAPPED_NEAR_WIN}%")
    if pf is None or pf < MAPPED_NEAR_PF:
        near_reasons.append(f"盈亏比 {pf} <{MAPPED_NEAR_PF}")
    if rnd and rnd.get("win_rate") is not None and win < rnd["win_rate"]:
        near_reasons.append(f"胜率低于随机基准 {rnd['win_rate']}%")
    if all_eq and all_eq.get("win_rate") is not None and win < all_eq["win_rate"]:
        near_reasons.append(f"胜率低于全买基准 {all_eq['win_rate']}%")
    if not near_reasons:
        return ("NEAR",
                "进入观察区（胜率≥50%、盈亏比≥1.2、跑赢两基准）；未过 PASS："
                + "；".join(pass_reasons))
    return "FAIL", "未达线：" + "；".join(pass_reasons + near_reasons)


# ══════════════════════════════════════════════════════════════════════════
#  ① 项目历史策略初筛（4 个月，先筛"胜率较高"策略）
# ══════════════════════════════════════════════════════════════════════════

def screen_project_strategies() -> Dict:
    """用项目已有历史样本筛 10 战法 + 8 候选因子规则（只读）。"""
    days_map, cand_stats = lab.load_candidates(SCREEN_WAR_START, SCREEN_END)
    all_codes = sorted({c["code"] for lst in days_map.values() for c in lst})
    prices, cal = lab.load_prices(all_codes, SCREEN_WAR_START)
    names: Dict[str, str] = {}
    try:
        from app.strategies import list_strategies
        for x in list_strategies():
            names[x.get("name_en")] = x.get("name") or x.get("name_en")
    except Exception as e:
        print(f"[map_lab] strategy names load failed: {str(e)[:60]}")
    war_keys = sorted({s for cands in days_map.values() for c in cands
                       for s in (c.get("strategies") or [])})
    war_rows: List[Dict] = []
    for sn in war_keys:
        sd = {d: [c for c in cands if sn in (c.get("strategies") or [])]
              for d, cands in days_map.items()}
        sd = {d: v for d, v in sd.items() if v}
        sim = lab.simulate_strategy(sd, prices, cal, {}, {"key": sn, "mode": "all"},
                                    hold_days=SCREEN_WAR_HOLD)
        ts = lab.trade_stats(sim["trades"])
        es = lab.equity_stats(sim["daily"], cal, SCREEN_WAR_START, SCREEN_END)
        wins = sum(1 for t in sim["trades"] if (t.get("ret") or 0) > 0)
        v, why = screen_verdict(ts.get("n") or 0, ts.get("win_rate"),
                                ts.get("avg_ret"), ts.get("profit_factor"))
        war_rows.append({
            "key": sn, "label": names.get(sn, sn),
            **ts, "n_days": len({t["date"] for t in sim["trades"]}),
            "win_ci95": wilson_ci(wins, ts.get("n") or 0),
            "total_return": es["total_return"], "max_drawdown": es["max_drawdown"],
            "sharpe": es["sharpe"], "verdict": v, "verdict_reason": why,
        })

    days_f = {d: v for d, v in days_map.items()
              if SCREEN_FACTOR_START <= d <= SCREEN_END and d in set(cal)}
    codes_f = sorted({c["code"] for lst in days_f.values() for c in lst})
    facts = lab.load_facts(codes_f, SCREEN_FACTOR_START, SCREEN_END)
    last_f = max(days_f) if days_f else SCREEN_FACTOR_START
    factor_rows: List[Dict] = []
    for strat in lab.STRATEGIES:
        sim = lab.simulate_strategy(days_f, prices, cal, facts, strat,
                                    hold_days=SCREEN_FACTOR_HOLD)
        ts = lab.trade_stats(sim["trades"])
        es = lab.equity_stats(sim["daily"], cal, SCREEN_FACTOR_START, last_f)
        wins = sum(1 for t in sim["trades"] if (t.get("ret") or 0) > 0)
        base = strat["key"] in BASELINE_KEYS
        v, why = screen_verdict(ts.get("n") or 0, ts.get("win_rate"),
                                ts.get("avg_ret"), ts.get("profit_factor"),
                                baseline=base)
        factor_rows.append({
            "key": strat["key"], "label": strat["label"],
            **ts, "n_days": len({t["date"] for t in sim["trades"]}),
            "win_ci95": wilson_ci(wins, ts.get("n") or 0),
            "total_return": es["total_return"], "max_drawdown": es["max_drawdown"],
            "sharpe": es["sharpe"], "verdict": v, "verdict_reason": why,
        })
    passed = ([{"kind": "war", "key": r["key"], "label": r["label"]}
               for r in war_rows if r["verdict"] == "PASS"]
              + [{"kind": "factor", "key": r["key"], "label": r["label"]}
                 for r in factor_rows if r["verdict"] == "PASS"])
    return {
        "periods": {"war": [SCREEN_WAR_START, SCREEN_END],
                    "factor": [SCREEN_FACTOR_START, last_f]},
        "params": {"war_hold_days": SCREEN_WAR_HOLD,
                   "factor_hold_days": SCREEN_FACTOR_HOLD,
                   "candidates": cand_stats},
        "criteria": CRITERIA["screen"],
        "war": war_rows, "factor": factor_rows, "passed": passed,
    }


# ══════════════════════════════════════════════════════════════════════════
#  ② 消息映射股回测
# ══════════════════════════════════════════════════════════════════════════

def prepare_universe(maps: Dict[str, Dict[str, Dict]], bars: Dict[str, List[Dict]],
                     cal: List[str]) -> Tuple[Dict[str, List[str]], Dict[str, int], List[Dict]]:
    bars_map = {c: {x["date"]: x for x in lst} for c, lst in bars.items()}
    valid_by_date: Dict[str, List[str]] = {}
    excl: Dict[str, int] = defaultdict(int)
    per_date: List[Dict] = []
    for d in sorted(maps):
        items = maps[d]
        pd = _prev_day(cal, d)
        valid = []
        for c in sorted(items):
            why = tradable_reason(bars_map.get(c) or {}, (items.get(c) or {}).get("name") or "",
                                  d, pd)
            if why:
                excl[why] += 1
            else:
                valid.append(c)
        valid_by_date[d] = valid
        per_date.append({"date": d, "mapped": len(items), "valid": len(valid)})
    return valid_by_date, dict(excl), per_date


def simulate_mapped(strategy: Dict, maps: Dict[str, Dict[str, Dict]],
                    valid_by_date: Dict[str, List[str]],
                    bars: Dict[str, List[Dict]], cal: List[str],
                    facts: Dict[Tuple[str, str], Dict],
                    hold_days: int) -> Tuple[List[Dict], Dict[str, List[float]], Dict]:
    """映射股策略统一撮合：D 开盘入场（entry_offset=0）/ D+1 开盘（=1），持有 N 日收盘退出。"""
    bars_map = {c: {x["date"]: x for x in lst} for c, lst in bars.items()}
    cal_idx = {d: i for i, d in enumerate(cal)}
    trades: List[Dict] = []
    daily: Dict[str, List[float]] = defaultdict(list)
    skipped: Dict[str, int] = defaultdict(int)
    gap = strategy.get("gap")
    off = int(strategy.get("entry_offset") or 0)
    for d in sorted(maps):
        items = maps[d]
        valid = valid_by_date.get(d) or []
        if not valid:
            continue
        pd = _prev_day(cal, d)
        fday = {c: facts[(pd, c)] for c in valid
                if pd and (pd, c) in facts}
        sel = select_codes(strategy, d, items, valid, fday)
        if not sel:
            if strategy.get("base") in ("flow", "score", "flow_div") and not fday:
                skipped["no_facts_day"] += 1
            continue
        si = cal_idx.get(d)
        if si is None:
            skipped["non_trading_day"] += 1
            continue
        ei = si + off
        if ei >= len(cal):
            skipped["unmatured"] += len(sel)
            continue
        ed = cal[ei]
        xi = ei + hold_days - 1
        if xi >= len(cal):
            skipped["unmatured"] += len(sel)
            continue
        xd = cal[xi]
        for c in sel:
            pqr = bars_map.get(c) or {}
            eb = pqr.get(ed)
            if not eb or not (_num(eb.get("open")) or 0) > 0:
                skipped["no_price"] += 1
                continue
            eopen = float(eb["open"])
            if gap:
                prev = pqr.get(pd) if pd else None
                if prev and gap_exceeded(eopen, _num(prev.get("close")), gap):
                    skipped["gap"] += 1
                    continue
            xb = pqr.get(xd)
            xclose = _num(xb.get("close")) if xb else None
            if not xclose or xclose <= 0:
                skipped["no_price"] += 1
                continue
            net = ((xclose / eopen) * (1 - COST_RATE) - 1) * 100
            trades.append({
                "date": d, "code": c, "name": (items.get(c) or {}).get("name") or c,
                "entry_date": ed, "exit_date": xd,
                "entry": round(eopen, 3), "exit": round(xclose, 3),
                "ret": round(net, 2),
            })
            for j in range(ei, xi + 1):
                d2 = cal[j]
                bb = pqr.get(d2)
                if not bb or not (_num(bb.get("close")) or 0) > 0:
                    continue
                cj = float(bb["close"])
                if j == ei:
                    r = (cj / eopen - 1) * 100
                else:
                    pb = pqr.get(cal[j - 1])
                    pc = _num(pb.get("close")) if pb else None
                    r = ((cj / pc - 1) * 100) if pc and pc > 0 else 0.0
                if j == xi:
                    r = ((1 + r / 100) * (1 - COST_RATE) - 1) * 100
                daily[d2].append(r)
    return trades, dict(daily), dict(skipped)


def _stats_for(trades: List[Dict], daily: Dict[str, List[float]],
               cal: List[str], start: str, end: str) -> Dict:
    ts = lab.trade_stats(trades)
    es = lab.equity_stats(daily, cal, start, end)
    wins = sum(1 for t in trades if (t.get("ret") or 0) > 0)
    return {
        **ts, "n_days": len({t["date"] for t in trades}), "wins": wins,
        "win_ci95": wilson_ci(wins, ts.get("n") or 0),
        "total_return": es.get("total_return"),
        "max_drawdown": es.get("max_drawdown"), "sharpe": es.get("sharpe"),
    }


def count_war_intersection(maps: Dict[str, Dict[str, Dict]], cal: List[str]) -> Dict:
    """映射股 ∩ strategy_results：同日 / 前一日命中数（说明战法在映射股上覆盖度）。"""
    mdates = sorted(maps)
    needed = set(mdates)
    for d in mdates:
        pd = _prev_day(cal, d)
        if pd:
            needed.add(pd)
    if not needed:
        return {"same_day": 0, "prev_day": 0, "same_day_stocks": 0,
                "prev_day_stocks": 0, "details": []}
    ph = ",".join(["%s"] * len(needed))
    rows = db.fetch(
        f"SELECT scan_date, strategy_name, e->>'code' AS code "
        f"FROM strategy_results, LATERAL jsonb_array_elements(results_json::jsonb) e "
        f"WHERE scan_date IN ({ph}) AND jsonb_typeof(results_json::jsonb) = 'array'",
        tuple(sorted(needed))) or []
    by_date: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for r in rows:
        d = str(r.get("scan_date") or "")[:10]
        c = str(r.get("code") or "")[:6]
        if d and c:
            by_date[d].append((str(r.get("strategy_name") or ""), c))
    same: List[Dict] = []
    prev: List[Dict] = []
    for d in mdates:
        cs = set(maps[d])
        for sn, c in by_date.get(d, []):
            if c in cs:
                same.append({"date": d, "strategy": sn, "code": c})
        pd = _prev_day(cal, d)
        if pd:
            for sn, c in by_date.get(pd, []):
                if c in cs:
                    prev.append({"date": d, "scan_date": pd, "strategy": sn, "code": c})
    return {
        "same_day": len(same), "prev_day": len(prev),
        "same_day_stocks": len({x["code"] for x in same}),
        "prev_day_stocks": len({x["code"] for x in prev}),
        "details": (same + prev)[:30],
    }


def simulate_random_baseline(maps: Dict[str, Dict[str, Dict]],
                             valid_by_date: Dict[str, List[str]],
                             bars: Dict[str, List[Dict]], cal: List[str],
                             facts: Dict[Tuple[str, str], Dict],
                             hold_days: int, seeds: int = 20) -> Tuple[Dict, Dict]:
    """随机基准：`seeds` 组固定种子随机组合，取均值（避免单次随机抽样的运气偏差）。"""
    all_trades: List[Dict] = []
    seed_stats: List[Dict] = []
    skipped: Dict[str, int] = defaultdict(int)
    for k in range(seeds):
        strat = {"key": "random5", "base": "random", "seed": k}
        tr, dl, sk = simulate_mapped(strat, maps, valid_by_date, bars, cal, facts, hold_days)
        st = _stats_for(tr, dl, cal, FORWARD_START, END)
        if st.get("n"):
            seed_stats.append(st)
            all_trades.extend(tr)
        for kk, vv in (sk or {}).items():
            skipped[kk] += vv
    if not seed_stats:
        return {"n": 0, "n_days": 0, "win_rate": None, "avg_ret": None,
                "profit_factor": None, "total_return": None, "max_drawdown": None,
                "sharpe": None, "win_ci95": [None, None], "wins": 0,
                "seeds": seeds, "seed_pooled_n": 0}, dict(skipped)
    ts = lab.trade_stats(all_trades)
    mean_n = sum(s["n"] for s in seed_stats) / len(seed_stats)
    mean_days = sum(s["n_days"] for s in seed_stats) / len(seed_stats)
    wins_est = int(round((ts.get("win_rate") or 0) * mean_n / 100))
    return {
        **ts,
        "n": int(round(mean_n)),
        "n_days": int(round(mean_days)),
        "wins": wins_est,
        "win_ci95": wilson_ci(wins_est, int(round(mean_n))),
        "total_return": round(sum(s["total_return"] for s in seed_stats) / len(seed_stats), 2),
        "max_drawdown": round(sum(s["max_drawdown"] for s in seed_stats) / len(seed_stats), 2),
        "sharpe": round(sum(s["sharpe"] for s in seed_stats if s.get("sharpe") is not None)
                        / max(1, len([s for s in seed_stats if s.get("sharpe") is not None])), 2),
        "seeds": seeds,
        "seed_pooled_n": ts.get("n"),
    }, dict(skipped)


def backtest_mapped() -> Dict:
    """在消息映射股范围内回测全部可执行策略（主口径 T+1 + T+3/T+5 敏感性）。"""
    maps_all, map_meta = load_mappings()
    cal = _calendar(END)
    cal_set = set(cal)
    maps = {d: v for d, v in maps_all.items() if d in cal_set and d <= END}
    codes_all = sorted({c for m in maps.values() for c in m})
    bars, sources = load_klines(codes_all)
    valid_by_date, excl, per_date = prepare_universe(maps, bars, cal)
    facts = load_facts_for_mappings(maps, cal)
    universe = {
        "mapping_dates": sorted(maps),
        "n_mapping_dates": len(maps),
        "mapped_stock_days": sum(len(v) for v in maps.values()),
        "unique_codes": len(codes_all),
        "valid_stock_days": sum(len(v) for v in valid_by_date.values()),
        "excluded": excl,
        "per_date": per_date,
        "klines_loaded": len(bars),
        "klines_sources": sources,
        "calendar": [cal[0], cal[-1]] if cal else [],
    }
    by_hold: Dict[str, List[Dict]] = {}
    for hold in HOLDS:
        rows = []
        for strat in MAPPED_STRATEGIES:
            if strat.get("key") == "random5":
                st, skipped = simulate_random_baseline(
                    maps, valid_by_date, bars, cal, facts, hold)
            else:
                trades, daily, skipped = simulate_mapped(
                    strat, maps, valid_by_date, bars, cal, facts, hold)
                st = _stats_for(trades, daily, cal, FORWARD_START, END)
            rows.append({
                "key": strat["key"], "label": strat["label"],
                "hold_days": hold, **st, "skipped": skipped,
            })
        by_key = {r["key"]: r for r in rows}
        for r in rows:
            v, why = mapped_verdict(r["key"], r, by_key.get("all_equal"),
                                    by_key.get("random5"))
            r["verdict"] = v
            r["verdict_reason"] = why
        by_hold[str(hold)] = rows
    war_intersection = count_war_intersection(maps, cal)
    primary = by_hold.get(str(HOLD_PRIMARY)) or []
    summary = {
        "pass": [r["key"] for r in primary if r["verdict"] == "PASS"],
        "near": [r["key"] for r in primary if r["verdict"] == "NEAR"],
        "kill": [r["key"] for r in primary if r["verdict"] == "KILL"],
        "insufficient": [r["key"] for r in primary if r["verdict"] == "INSUFFICIENT"],
        "fail": [r["key"] for r in primary if r["verdict"] == "FAIL"],
    }
    return {
        "universe": universe,
        "params": PARAMS,
        "criteria": CRITERIA["mapped"],
        "backtest": by_hold,
        "war_intersection": war_intersection,
        "summary": summary,
    }


def run(with_screen: bool = True, with_backtest: bool = True) -> Dict:
    out: Dict = {"ok": True, "generated_at": _bj_now(),
                 "definitions": {
                     "universe": "jin10_stock_map 映射日全部个股（按 code 去重）；"
                                 "过滤 ST/停牌/一字涨停；映射日 D 09:10 盘前生成，D 开盘入场",
                     "criteria": CRITERIA, "params": PARAMS,
                 }}
    if with_screen:
        out["screen"] = screen_project_strategies()
    if with_backtest:
        out["mapped"] = backtest_mapped()
    return out
