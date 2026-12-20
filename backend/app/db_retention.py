# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】数据库保留期清理（Supabase 500MB 上限治理）—— 2026-09-24 新增
================================================================================
背景：Supabase 免费档 **500MB/项目**，用户 2026-09-24 实测已用 **231MB（46%）**，
增速 ≈ **2.3MB/交易日**（≈48MB/月）⇒ 约 **4~6 个月**撞线。★ 而**超限后果比 Render
OOM 更严重**：项目进入**只读**（写入全失败）⇒ 日批全挂，且**不会自动恢复**。

真实分表（实测）显示结构是「**大的不涨、涨的不大**」：
  · **存量层**（占 75%）：`backtest_prices` 100MB / `mainflow_history` 22MB /
    `kline_cache` 18MB / `stock_finance_zz` 15MB / `indicator_cache` 7.7MB
    —— 但**日增合计仅 ~0.5MB** ⇒ 它们不威胁撞线，却占着空间（要"迁/裁"才能拿回，
    属**另一类决策**，见 memory 2026-09-24）。
  · **增量层**：`ranking_live` 0.89MB/日、`mainforce_state` 0.67MB/日 … ⇒ **本模块管这层**。
⚠️ 本模块**只处理"已逐一核实过全部读取点、确认只读最新"的表** ⇒ 清理**零功能影响**。
   未核实的表**不要**往 `_TABLES` 里加（宁可留着，也不要误删被回测/信号跟踪依赖的历史）。

⚠️⚠️ **反直觉陷阱（本模块最要紧的设计约束）**：保留期**不是"立刻变小"，而是
「先涨到上限再平」**！例：`mainforce_state` 现在只有 **11 天 = 7.5MB**，若设「保留 90 天」
⇒ 会**先涨到 ~61MB（涨 8 倍）**；`ranking_live` 同理（7.6 天 → 90 天会涨到 ~82MB）。
⇒ **天数必须按"能接受的上限"倒推，宁可短。** 默认 **14 天**（当前数据仅 7~11 天
⇒ **首轮不删任何东西**，零风险）。

✅ **为什么这两张表可以放心裁（2026-09-24 逐一核实全部读取点）**：
  · `mainforce_state` —— 服务侧 6 处读取**全部只读「最新/当天」**：
      `mainforce/state.py:287` 用 `DISTINCT ON (code) ... ORDER BY code, date DESC`（每只取最新）、
      `state.py:208` 只用当天行做断点续传、`routers/system.py:69` 只看 `MAX(date)`（数据新鲜度）、
      `routers/scoring.py:1996` 只取 `code`/`name`、`daily_report.py:425` 与 `:787` 均
      `WHERE date = (SELECT MAX(date) ...)`。
      唯一读历史的是**体检脚本** `scripts/rhythm_profile.py`（统计 `COUNT(DISTINCT date)`，
      天数字变小不影响判定）⇒ 无功能影响。
  · `ranking_live` —— 仅 2 处读取（`scoring/live_ranking.py:287,300`、
    `portfolio_radar.py:172,177`），**都是先 `MAX(rank_date)` 再按该日期查** ⇒ 完全不读历史日期。

不放在 `memory_watch.py` 里：那个盯"进程内存"，本模块盯"库体积"，同为运维哨兵、互不依赖。
================================================================================
"""

import os
from datetime import timedelta
from typing import Dict, List, Optional

from app.database import db

# 保留天数（全局默认）。⚠️ 不要为了"看起来省"而设大 —— 见上方陷阱。
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS") or 14)

# ★ 安全阀：无论保留期怎么设，**至少保留最近 K 个不同日期**。
#   防的场景：日批连挂 N 天 ⇒ 最新日期本身就"超期" ⇒ 单纯 `date < cutoff` 会把
#   **整张表删空**（数据全没、且不可恢复）。有这一层，最多只删到"最近第 3 天"。
KEEP_MIN_DAYS = 3

# (表名, 日期列, 保留天数, 说明)。加表前**必须先核实所有读取点只读最新**（见文件头）。
_TABLES = [
    ("mainforce_state", "date", RETENTION_DAYS,
     "主力行为状态（服务侧只读最新；仅体检脚本统计天数）"),
    ("ranking_live", "rank_date", RETENTION_DAYS,
     "全量精算榜（读取点均先 MAX(rank_date) 再按该日查）"),
    # ★★ 2026-11-16（库到 95%、撞线实测）：
    #   文件头 2026-09-24 写的是「`mainflow_history` 22MB、日增 0.5MB ⇒ 不威胁撞线」。
    #   **那个判断已经过时**：实测 2026-11-16 它已 **79MB / 400,924 行**
    #   （2026-03-16 起），全市场约 **1600 行/天 ⇒ 年增约 45MB**，
    #   是全库**增长最快**的表，已经不是"存量层"而是"增量层"。
    #   读取点核实：`mainflow/state.py` 与 `daily_report.py` 只用近 20~60 天做
    #   "主力动向"，180 天足够有余。
    # ★ 2026-12-20 第一档精简：180 → 90 天（当前 124 日/299,801 行/58MB，
    #   90 天前占 62.1% ≈ 35MB；消费方近 20~60 日，更早历史如研究需要应另归档）。
    ("mainflow_history", "date", 90,
     "主力资金日频（只用于近期 20~60 日动向；2026-12-20 起留 90 天）"),
    # ★ 2026-12-20 第一档精简：egress 原始快照只用于 report() 相邻两日做差，
    #   此前无保留期（10-25 起 38 日/4.3MB）；留 14 天追溯足够。
    ("egress_stmt_raw", "day", 14,
     "数据库流量归因原始语句快照（report 仅对比相邻两日；留 14 天）"),
    ("egress_table_raw", "day", 14,
     "数据库流量归因原始表快照（report 仅对比相邻两日；留 14 天）"),
]


def _cutoff(days: int) -> str:
    """N 天前的**北京时间日期**（ISO `YYYY-MM-DD`）。

    用字符串而非日期类型：项目双库（PG/SQLite）下 `date` 列都是 TEXT，字典序即时间序
    ⇒ 字符串比较两侧一致（同 `memory_watch` 对 `ts` 的处理）。
    """
    from app.flash.rules import beijing_now
    return (beijing_now() - timedelta(days=max(1, int(days)))).date().isoformat()


def _cleanup_one(table: str, col: str, days: int) -> Dict:
    """清理单表。返回 {table, deleted, cutoff, kept_from, retain_days, error}。

    失败**只记录不抛**：清理是"锦上添花"，绝不能反噬日批主流程。
    """
    out: Dict = {"table": table, "retain_days": days, "deleted": 0,
                 "cutoff": None, "kept_from": None, "error": None}
    try:
        # ★ 安全阀：取「最近 KEEP_MIN_DAYS 个不同日期」中最早的那个
        rows = db.fetch(
            f"SELECT MIN(d) AS mn FROM (SELECT DISTINCT {col} AS d FROM {table} "
            f"ORDER BY {col} DESC LIMIT %s) x", (KEEP_MIN_DAYS,))
        keep_from = str((rows[0] or {}).get("mn") or "") if rows else ""
        if not keep_from:
            out["error"] = "表为空或日期列无值，跳过"
            return out
        cutoff = _cutoff(days)
        out["cutoff"] = cutoff
        out["kept_from"] = keep_from[:10]
        # 双条件：既**超过保留期**，又**不属于最近 K 天**（安全阀）
        n = db.execute(f"DELETE FROM {table} WHERE {col} < %s AND {col} < %s",
                       (cutoff, keep_from[:10]))
        out["deleted"] = int(n or 0)
    except Exception as e:
        out["error"] = str(e)[:100]
    return out


# ── A2 数据保全：ranking_live 历史快照紧凑归档（2026-12-20 用户确认）──────────
# 背景：ranking_live 只留 14 天（省体积），而 A2「回避侧反向检验」要 ≥20 个到期日
#   （T+5 还需再等 5 个交易日）⇒ 不归档就永远凑不够样本。归档**只存 A2 需要的
#   5 个字段**（去掉体积最大的 payload/created_at 等），量级从 ~12MB/10 日降到 <1MB。
# 纪律：这是数据保全，不改 A2 判据；达标前仍不实现 `--source=live`、不看任何收益数字。
_ARCHIVE_TABLE = "ranking_live_history"


def archive_ranking_live() -> Dict:
    """把 ranking_live 中尚未归档的 (rank_date, code) 复制到 ranking_live_history。

    幂等；不含 payload；返回 {ok, archived, total, error}。
    清理 ranking_live 前必须先成功调用本函数（失败则跳过清理，绝不丢样本种子）。
    """
    out: Dict = {"ok": True, "archived": 0, "total": 0, "error": None}
    try:
        from app.flash.rules import beijing_now
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_ARCHIVE_TABLE} (
                rank_date TEXT NOT NULL,
                rank_pos INTEGER NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                total_score REAL,
                archived_at TEXT,
                PRIMARY KEY (rank_date, code)
            )
        """)
        now = beijing_now().isoformat(timespec="seconds")
        n = db.execute(f"""
            INSERT INTO {_ARCHIVE_TABLE}
                (rank_date, rank_pos, code, name, total_score, archived_at)
            SELECT l.rank_date, l.rank_pos, l.code, l.name, l.total_score, %s
            FROM ranking_live l
            WHERE NOT EXISTS (
                SELECT 1 FROM {_ARCHIVE_TABLE} h
                WHERE h.rank_date = l.rank_date AND h.code = l.code
            )
            ON CONFLICT (rank_date, code) DO NOTHING
        """, (now,))
        out["archived"] = int(n or 0)
        row = db.fetch_one(f"SELECT COUNT(*) AS n FROM {_ARCHIVE_TABLE}") or {}
        out["total"] = int(row.get("n") or 0)
    except Exception as e:
        out["ok"] = False
        out["error"] = str(e)[:120]
    return out


def cleanup(days: Optional[int] = None, tables: Optional[list] = None) -> List[Dict]:
    """按保留期清理全部受管表，返回逐表结果。

    参数：days 覆盖默认保留天数；tables 覆盖受管表清单（便于测试/一次性清理）。
    ★ ranking_live 清理前先归档到 ranking_live_history；归档失败则跳过删除。
    """
    d = max(1, int(days or RETENTION_DAYS))
    out: List[Dict] = []
    for name, col, d0, note in (tables if tables is not None else _TABLES):
        keep_days = d if days is not None else d0
        if name == "ranking_live":
            ar = archive_ranking_live()
            if not ar.get("ok"):
                out.append({"table": name, "retain_days": keep_days, "deleted": 0,
                            "cutoff": None, "kept_from": None,
                            "error": "归档失败，跳过清理: " + str(ar.get("error") or "")[:80],
                            "note": note})
                continue
            r = _cleanup_one(name, col, keep_days)
            r["archived"] = ar.get("archived", 0)
            r["note"] = note
            out.append(r)
            continue
        r = _cleanup_one(name, col, keep_days)
        r["note"] = note
        out.append(r)
    return out


def summarize(rows: List[Dict]) -> str:
    """一行摘要（日批日志用）。"""
    parts = []
    for r in rows:
        if r.get("error"):
            parts.append(f"{r['table']} 跳过({r['error']})")
        else:
            arch = f"（归档 {r['archived']} 行）" if r.get("archived") else ""
            parts.append(f"{r['table']} 删 {r['deleted']} 行（留 {r['retain_days']} 天）{arch}")
    return "；".join(parts) if parts else "无受管表"
