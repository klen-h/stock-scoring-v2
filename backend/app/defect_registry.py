# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】缺陷登记表 —— 「推演-发现-优化-再验证」闭环的**单一事实源**
================================================================================
2026-12-02 立项（用户：系统性压力测试与推演，主动暴露功能缺陷并逐步优化迭代）。

【为什么需要（盘点出来的真缺口）】
  项目已有「预登记验证」文化（edge_verify / verification / output_feedback），
  但它们验证的是**已上线的结论**；没有一处**集中登记缺陷**：
    · 复现路径 / 影响范围 / 严重程度 / 触发频率
    · 修复前后的**胜率 delta**（数据支撑）
    · 优先级排序（先修什么）
  历史上每个 bug 都是用户撞到才修（09:15 集合竞价、字段平铺、WAF 级联…），
  缺一个**主动暴露 → 排队 → 验证闭环**的机制。

【闭环流程（本表是环的扣子）】
    推演（replay.py 用历史数据回放）
      → 发现（register：登记复现路径/影响/严重度）
        → 优化（status: open → fixing → fixed）
          → 再验证（close_loop：记录 win_before / win_after 的胜率 delta）
            → 下一轮推演（verified 的缺陷不再复发）

【优先级公式（先修什么，不是拍脑袋）】
    priority = severity(1~5) × frequency(1~5) + winrate_impact_bonus
    · severity：影响范围（1=纯展示瑕疵 … 5=数据错/误导决策）
    · frequency：触发频率（1=边缘场景 … 5=每个交易日都触发）
    · bonus：已有胜率 delta 数据且 |delta| ≥ 2pt ⇒ +10（数据说话的加成）
  例：09:25 开盘窗口伪突破 = sev 4（误导开仓决策）× freq 5（每天开盘都有）
      = 20 + 0 = 20 —— 高于"图上标记看不清"（2×2=4）。

【纪律（铁律⑥等）】
  · 日志一律 ASCII、前缀 [defect-registry]
  · `repro_key` UNIQUE ⇒ 同一缺陷重复登记幂等（upsert 只更新不插重）
  · 表自动建（SQLite/PG 双兼容），失败不抛出（登记永远不该把主流程打挂）
================================================================================
"""
import json
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

from app.database import db

_BJ = timezone(timedelta(hours=8))
_T_DEFECT = "defect_registry"

_SEV_DOC = "1=纯展示瑕疵 2=体验受损 3=信息缺失 4=误导决策 5=数据错误"


def _now() -> str:
    return datetime.now(_BJ).isoformat(timespec="seconds")


def ensure_table() -> None:
    """幂等建表（SQLite 不支持 ADD COLUMN IF NOT EXISTS ⇒ 全 try 包住）。"""
    try:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_DEFECT} (
                id          SERIAL PRIMARY KEY,
                created_at  TEXT,
                module      TEXT,
                title       TEXT,
                repro       TEXT,
                impact      TEXT,
                severity    INTEGER,
                frequency   INTEGER,
                win_before  REAL,
                win_after   REAL,
                priority    REAL,
                status      TEXT DEFAULT 'open',
                repro_key   TEXT UNIQUE,
                evidence    TEXT,
                fixed_at    TEXT,
                verified_at TEXT
            )
        """)
    except Exception as e:
        print(f"[defect-registry] create table failed: {str(e)[:80]}")   # ASCII（铁律⑥）


def priority_score(severity: int, frequency: int,
                   win_before: Optional[float] = None,
                   win_after: Optional[float] = None) -> float:
    """优先级 = sev×freq + 胜率加成。公式依据见文件头。"""
    sev = max(1, min(5, int(severity or 1)))
    freq = max(1, min(5, int(frequency or 1)))
    score = sev * freq
    if win_before is not None and win_after is not None:
        delta = abs(float(win_after) - float(win_before))
        if delta >= 2.0:
            score += 10.0
    return float(score)


def register(module: str, title: str, repro: str, impact: str,
             severity: int, frequency: int,
             repro_key: str,
             evidence: Optional[Dict] = None,
             win_before: Optional[float] = None) -> Optional[int]:
    """登记一条缺陷。**幂等**：`repro_key` 已存在 ⇒ 只更新 severity/evidence。

    返回缺陷 id（新插入或已存在的），失败返回 None。
    """
    ensure_table()
    try:
        prio = priority_score(severity, frequency, win_before)
        ev = json.dumps(evidence or {}, ensure_ascii=False)
        existing = db.fetch_one(
            f"SELECT id FROM {_T_DEFECT} WHERE repro_key=%s", (repro_key,))
        if existing:
            db.execute(
                f"UPDATE {_T_DEFECT} SET severity=%s, frequency=%s, priority=%s, "
                f"evidence=%s, module=%s, title=%s, repro=%s, impact=%s "
                f"WHERE id=%s",
                (int(severity), int(frequency), prio, ev, module, title,
                 repro, impact, existing["id"]))
            return existing["id"]
        db.execute(
            f"INSERT INTO {_T_DEFECT} (created_at, module, title, repro, impact, "
            f"severity, frequency, win_before, priority, status, repro_key, evidence) "
            f"VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'open',%s,%s)",
            (_now(), module, title, repro, impact,
             int(severity), int(frequency), win_before, prio, repro_key, ev))
        row = db.fetch_one(
            f"SELECT id FROM {_T_DEFECT} WHERE repro_key=%s", (repro_key,))
        return (row or {}).get("id")
    except Exception as e:
        print(f"[defect-registry] register failed: {str(e)[:80]}")        # ASCII（铁律⑥）
        return None


def update(defect_id: int, **fields) -> bool:
    """状态推进 / 补充字段（open → fixing → fixed → verified）。"""
    if not fields:
        return False
    ensure_table()
    allowed = {"module", "title", "repro", "impact", "severity", "frequency",
               "win_before", "win_after", "status", "evidence",
               "fixed_at", "verified_at"}
    keys, vals = [], []
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "evidence" and isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        keys.append(f"{k}=%s")
        vals.append(v)
    if not keys:
        return False
    vals.append(int(defect_id))
    try:
        db.execute(f"UPDATE {_T_DEFECT} SET {', '.join(keys)} WHERE id=%s", vals)
        return True
    except Exception as e:
        print(f"[defect-registry] update failed: {str(e)[:80]}")          # ASCII（铁律⑥）
        return False


def close_loop(defect_id: int, win_before: float, win_after: float,
               note: str = "") -> bool:
    """再验证闭环：记录修复前后胜率 delta，状态 → verified。

    ★ 这是整个机制的**扣子**：没有这一步，「优化」只是感觉，不是数据。
    """
    ok = update(defect_id, win_before=float(win_before),
                win_after=float(win_after),
                priority=priority_score(5, 5, win_before, win_after),
                status="verified", verified_at=_now(),
                evidence={"note": note} if note else None)
    if ok:
        d = float(win_after) - float(win_before)
        print(f"[defect-registry] close-loop #{defect_id}: "
              f"win {win_before:.1f} -> {win_after:.1f} (delta {d:+.1f}pt)")
    return ok


def list_defects(status: Optional[str] = None, limit: int = 50) -> List[Dict]:
    """按优先级降序列出（先修什么，一目了然）。"""
    ensure_table()
    try:
        q = f"SELECT * FROM {_T_DEFECT}"
        args: tuple = ()
        if status:
            q += " WHERE status=%s"
            args = (status,)
        q += " ORDER BY priority DESC, id ASC LIMIT %s"
        args = args + (int(limit),)
        return db.fetch(q, args) or []
    except Exception as e:
        print(f"[defect-registry] list failed: {str(e)[:80]}")            # ASCII（铁律⑥）
        return []


def summary() -> Dict:
    """一张表看全局：各状态数量 + top3 待修。"""
    ensure_table()
    out = {"open": 0, "fixing": 0, "fixed": 0, "verified": 0,
           "top_pending": [], "sev_doc": _SEV_DOC}
    try:
        rows = db.fetch(f"SELECT status, COUNT(1) n FROM {_T_DEFECT} "
                        f"GROUP BY status") or []
        for r in rows:
            out[str(r.get("status"))] = int(r.get("n") or 0)
        tops = db.fetch(f"SELECT id, module, title, severity, frequency, priority, "
                        f"status FROM {_T_DEFECT} WHERE status IN ('open','fixing') "
                        f"ORDER BY priority DESC LIMIT 3") or []
        out["top_pending"] = [dict(t) for t in tops]
    except Exception as e:
        print(f"[defect-registry] summary failed: {str(e)[:80]}")         # ASCII（铁律⑥）
    return out
