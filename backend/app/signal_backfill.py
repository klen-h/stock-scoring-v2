# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】盯盘信号的历史回灌 —— 把样本从「3 天 32 条」扩到「半年数千条」
================================================================================
2026-12-02 立项（用户：对历史行情做一次回灌）。

【为什么需要】
  `watch_signal_log` 从 2026-11-30 才开始记录 ⇒ 3 天 32 条 breakout，
  `replay.py` 的三个推演器全部只能给"初步"结论，无法支撑优先级排序。

【⚠️ 口径差异（必须写在最前面，否则结论会被误读）】

  实时信号（watch_signal_log）        回灌信号（本模块）
  ─────────────────────────────      ─────────────────────────────
  盘中某时刻首次突破 ⇒ 有推送时刻      每日**收盘**判定一次 ⇒ 无推送时刻
  收益 = 当日收盘 / 信号价            收益 = **次日收盘 / 当日收盘**
  （信号后到收盘的剩余时间）          （信号价就是收盘价 ⇒ 当日收益恒为 0）

  ⇒ 两条硬结论：
    ① **回灌无法验证「开盘窗口 09:25 抢跑」** —— 它没有推送时刻这个概念。
    ② 回灌的收益口径是**次日延续**，与实时样本的"当日剩余收益"**不可混算**。
  ⇒ 所以回灌数据存**独立表** `signal_backfill`，生产表一行不动。

【判定口径（严格对齐 scan_once）】
  · resistance = 昨收（前一交易日 close）
  · support    = min(昨收, 近 5 日最低)（近 5 日 = 之前 5 个交易日，**不含当日**）
  · breakout   : close ≥ resistance × 1.003  且 非涨停日
  · breakdown  : close ≤ support × 0.997     且 非跌停日
  · 涨停判定用**板幅近似**（日K没有 limit_up 字段）：
      300/301/688 → 19.5% ｜ 8/4 开头（北交所）→ 29.5% ｜ 其余 → 9.5%
    ⚠️ ST 股真实涨停 5%，本近似会**漏判**（把 ST 涨停当普通上涨）；
       但 ST 在关注池里占比低，且漏判方向是"多算信号"而非"少算"，不影响结论方向。

【存活偏差（必须标注）】
  股池 = 当前关注池（watch_signal_log ∪ watch_target ∪ user_portfolio ∪ 近月 Top50）。
  这些都是**现在还在关注的票** ⇒ 历史上表现偏差的样本被天然剔除。
  ⇒ 回灌结论只能回答"在这批票上，信号有没有延续性"，
    **不能**外推成"全市场信号胜率"。
================================================================================
"""
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

from app.database import db

_BJ = timezone(timedelta(hours=8))
_T_BF = "signal_backfill"
_BREAK_PCT = 0.003
_FUTURE = (1, 3, 5)          # 次日 / 3 日 / 5 日延续


def ensure_table() -> None:
    try:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_BF} (
                date        TEXT,
                code        TEXT,
                kind        TEXT,
                close       REAL,
                prev_close  REAL,
                low5        REAL,
                resistance  REAL,
                support     REAL,
                is_limit    INTEGER,
                ret_n1      REAL,
                ret_n3      REAL,
                ret_n5      REAL,
                created_at  TEXT,
                PRIMARY KEY (date, code, kind)
            )
        """)
    except Exception as e:
        print(f"[signal-backfill] create failed: {str(e)[:80]}")        # ASCII（铁律⑥）


def _limit_pct(code: str) -> float:
    """板幅近似（日K无 limit_up 字段，见文件头说明）。"""
    c = str(code)
    if c.startswith(("300", "301", "688")):
        return 0.195
    if c.startswith(("8", "4")):
        return 0.295
    return 0.095


def build_pool() -> List[str]:
    """回灌股池 = 当前关注池并集（存活偏差见文件头）。"""
    try:
        rows = db.fetch("""
            SELECT DISTINCT c FROM (
              SELECT code c FROM watch_signal_log
              UNION SELECT code FROM watch_target
              UNION SELECT code FROM user_portfolio
              UNION SELECT code FROM ranking_history
                     WHERE rank_pos <= 50 AND rank_date >= %s
            ) x WHERE c IS NOT NULL
        """, ((datetime.now(_BJ) - timedelta(days=45)).strftime("%Y-%m-%d"),)) or []
        return [str(r["c"]) for r in rows if r.get("c")]
    except Exception as e:
        print(f"[signal-backfill] pool failed: {str(e)[:80]}")          # ASCII（铁律⑥）
        return []


def _replay_one(code: str, days: int) -> List[Dict]:
    """单票回放：逐日按 scan_once 口径判信号，并算 T+1/3/5 延续。"""
    from app import tencent
    try:
        ks = tencent.get_kline(code, period="day", count=days + 15) or []
    except Exception as e:
        print(f"[signal-backfill] kline failed {code}: {str(e)[:60]}")  # ASCII（铁律⑥）
        return []
    bars = []
    for k in ks:
        d = str(k.get("date") or "")[:10]
        try:
            bars.append({"d": d, "o": float(k.get("open")), "h": float(k.get("high")),
                         "l": float(k.get("low")), "c": float(k.get("close"))})
        except (TypeError, ValueError):
            continue
    if len(bars) < 12:
        return []
    # ★★ 2026-12-02 实测踩点：`get_kline(count=135)` **服务端不一定尊重** ——
    #   第一批 60 只票实测回灌出 `2023-10-25 ~ 2026-11-25`（约 3 年），
    #   远超请求的 135 根 ⇒ 各票窗口不一致、样本被久远环境稀释、耗时涨 5 倍。
    #   ⇒ **本地硬截断**：只保留最近 `days + 10` 根
    #     （前 5 根做「近 5 日低」历史，后 5 根做 T+5 未来收益）。
    if len(bars) > days + 10:
        bars = bars[-(days + 10):]
    lim = _limit_pct(code)
    out = []
    # 从第 6 根开始（需要 5 日历史），最后 5 根留作未来收益
    for i in range(6, len(bars) - max(_FUTURE)):
        b = bars[i]
        prev = bars[i - 1]["c"]
        if prev <= 0:
            continue
        low5 = min(x["l"] for x in bars[i - 5:i])      # **不含当日**（对齐 _kline_context）
        R = prev                                        # 阻力 = 昨收
        S = min(prev, low5)
        close = b["c"]
        chg = close / prev - 1
        is_up_limit = chg >= lim
        is_dn_limit = chg <= -lim
        kinds = []
        if close >= R * (1 + _BREAK_PCT) and not is_up_limit:
            kinds.append("breakout")
        if close <= S * (1 - _BREAK_PCT) and not is_dn_limit:
            kinds.append("breakdown")
        rets = {}
        for n in _FUTURE:
            fut = bars[i + n]["c"]
            rets[f"ret_n{n}"] = round((fut / close - 1) * 100, 2)
        # ★★ 2026-12-02 实测踩点（真 bug）：`limit_up_day` 的记录**必须在
        #   `if not kinds: continue` **之前** ——
        #   涨停日时 `breakout` 分支被 `not is_up_limit` 排除，而涨停通常也不满足
        #   `breakdown` ⇒ `kinds` 为空 ⇒ 被 continue 跳过 ⇒ **该分支永远走不到**。
        #   实测第一批 60 只票：`by_kind` 只有 breakout/breakdown，`limit_up_day` 恒为 0。
        if is_up_limit:
            out.append({"date": b["d"], "code": code, "kind": "limit_up_day",
                        "close": round(close, 3), "prev_close": round(prev, 3),
                        "low5": round(low5, 3), "resistance": round(R, 3),
                        "support": round(S, 3), "is_limit": 1, **rets})
        if not kinds:
            continue
        for kd in kinds:
            out.append({"date": b["d"], "code": code, "kind": kd,
                        "close": round(close, 3), "prev_close": round(prev, 3),
                        "low5": round(low5, 3), "resistance": round(R, 3),
                        "support": round(S, 3),
                        "is_limit": 0, **rets})
    return out


def run(days: int = 120, sleep_sec: float = 0.15,
        codes: Optional[List[str]] = None) -> Dict:
    """跑全池回灌（幂等 upsert）。返回统计。"""
    ensure_table()
    pool = codes or build_pool()
    now = datetime.now(_BJ).isoformat(timespec="seconds")
    n_rows, n_codes, failed = 0, 0, 0
    by_kind: Dict[str, int] = {}
    buf: List[Dict] = []

    # ★★ 2026-12-02 实测踩点：**逐行 INSERT 远程 PG 是最大瓶颈** ——
    #   试点 5 只票 323 行耗时 **205s（0.63s/行）**，按此推算全池 162 只
    #   ≈ 1.8 小时，日批根本跑不完。⇒ 改**多行 VALUES 批量提交**（每批 200 行）。
    #   psycopg2 支持多行 VALUES + 参数化；200×13=2600 个占位符，远低于 65535 上限。
    _BATCH = 200

    def _flush() -> int:
        if not buf:
            return 0
        chunk = buf[:]
        buf.clear()
        ph = ",".join(["(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"] * len(chunk))
        flat = []
        for r in chunk:
            flat.extend([r["date"], r["code"], r["kind"], r["close"], r["prev_close"],
                         r["low5"], r["resistance"], r["support"], r["is_limit"],
                         r["ret_n1"], r["ret_n3"], r["ret_n5"], now])
        try:
            db.execute(
                f"INSERT INTO {_T_BF} (date, code, kind, close, prev_close, low5, "
                f"resistance, support, is_limit, ret_n1, ret_n3, ret_n5, created_at) "
                f"VALUES {ph} "
                f"ON CONFLICT (date, code, kind) DO UPDATE SET "
                f"ret_n1=EXCLUDED.ret_n1, ret_n3=EXCLUDED.ret_n3, "
                f"ret_n5=EXCLUDED.ret_n5", tuple(flat))
            return len(chunk)
        except Exception as e:
            print(f"[signal-backfill] batch insert failed: {str(e)[:70]}")   # ASCII
            return 0

    for idx, code in enumerate(pool, 1):
        rows = _replay_one(code, days)
        if not rows:
            failed += 1
            continue
        n_codes += 1
        for r in rows:
            buf.append(r)
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            if len(buf) >= _BATCH:
                n_rows += _flush()
        if sleep_sec:
            time.sleep(sleep_sec)          # ⚠️ 防 WAF（10 次/秒以下）
        if idx % 25 == 0:
            print(f"[signal-backfill] {idx}/{len(pool)} codes, {n_rows} rows")
    n_rows += _flush()
    return {"codes": len(pool), "ok_codes": n_codes, "failed": failed,
            "rows": n_rows, "by_kind": by_kind}


def stats() -> Dict:
    """回灌数据概况（含口径提醒）。"""
    ensure_table()
    out = {"table": _T_BF,
           "caveat": "回灌收益=次日/3日/5日延续；无推送时刻，不能用于验证开盘窗口缺陷"}
    try:
        r = db.fetch_one(f"SELECT COUNT(1) n, MIN(date) mn, MAX(date) mx, "
                         f"COUNT(DISTINCT code) nc FROM {_T_BF}")
        out.update(dict(r or {}))
        ks = db.fetch(f"SELECT kind, COUNT(1) n FROM {_T_BF} GROUP BY kind") or []
        out["by_kind"] = {x["kind"]: x["n"] for x in ks}
    except Exception as e:
        print(f"[signal-backfill] stats failed: {str(e)[:70]}")         # ASCII（铁律⑥）
    return out
