# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】李大霄评论区情绪风向标 —— xiaopage 抓取结果的接收 / 归一 / 聚合
================================================================================
链路（2026-12-13，用户："爬取李大霄的评论区，整合恶评率和好评率作为市场情绪的风向标"）：

  xiaopage/scripts/fetch-comments.js（B站公开评论 → LLM 三分类 → 只保留聚合计数）
  ⇒ POST /api/market/lidaxiao/comments/push（复用 LIDX_PUSH_TOKEN，与视角卡同一密钥）
  ⇒ 本模块 ingest_items()：防御校验 → 归一 → 按 (date,bvid) 幂等落库
  ⇒ GET /api/market/lidaxiao/comments ← 工作台李大霄卡内的「评论区温度」小节

【隐私红线（预登记，不可事后放宽）】
  · 上游只传聚合计数，本模块只存聚合计数。
    ❌ 不接收 / 不存评论原文、用户名、UID、头像、地区、rpid、时间戳。
    ⚠️ ingest_items 对 payload 做**白名单字段提取**，多传的字段一律丢弃 ——
       防止上游误把原文塞进来落库（这是隐私防线，不是多余校验）。

【口径纪律（预登记）】
  · 分类三档：positive / negative / neutral，比率按**采样数**计算。
  · 同一天多视频时，按各视频 sampled 加权平均，不是简单算术平均
    （否则 1 条 20 样本的视频和 1 条 60 样本的视频权重相同，会失真）。
  · model 字段保留分类口径：LLM 模型名 or 'lexicon-fallback'（降级）。
    降级口径单独标注，前端必须提示，不能与 LLM 口径混看趋势。
  · ❗恶评率高 ≠ 看空信号。散户情绪与大盘的领先/滞后关系**本项目未做预登记回测**。
    本模块只回答"评论区现在多热/多冷"，不产出任何买卖结论。

★ 预登记声明：不改分数、不进闸门、不改 regime、不碰模拟盘、不进任何决策链。
  与 lidaxiao_views.py 同级，是观察器，不是信号源。
================================================================================
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.database import db

_TABLE = "lidaxiao_comment_sentiment"
_READY = False
_BJ = timezone(timedelta(hours=8))

# 白名单：只接受这些字段，多传的一律丢弃（隐私防线）
_FIELDS = (
    "bvid", "video_title", "video_date", "reply_total", "sampled",
    "positive", "negative", "neutral",
    "positive_pct", "negative_pct", "neutral_pct", "model", "fetched_at",
)

_BV_RE = re.compile(r"^BV[0-9A-Za-z]+$")


def ensure_table() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            date TEXT NOT NULL,
            bvid TEXT NOT NULL,
            video_title TEXT,
            video_date TEXT,
            reply_total INTEGER DEFAULT 0,
            sampled INTEGER DEFAULT 0,
            positive INTEGER DEFAULT 0,
            negative INTEGER DEFAULT 0,
            neutral INTEGER DEFAULT 0,
            positive_pct REAL DEFAULT 0,
            negative_pct REAL DEFAULT 0,
            neutral_pct REAL DEFAULT 0,
            model TEXT,
            fetched_at TEXT,
            PRIMARY KEY (date, bvid)
        )
    """)
    _READY = True


def _i(v) -> int:
    try:
        n = int(v)
        return n if n >= 0 else 0
    except (TypeError, ValueError):
        return 0


def _f(v) -> float:
    try:
        x = float(v)
        return round(min(100.0, max(0.0, x)), 1)
    except (TypeError, ValueError):
        return 0.0


def _s(v, n: int = 200) -> str:
    return str(v or "")[:n]


def normalize(item: Dict, day: Optional[str] = None) -> Optional[Dict]:
    """白名单归一 + 防御校验。坏条目返回 None（只 skip，不炸整批）。"""
    if not isinstance(item, dict):
        return None
    bvid = _s(item.get("bvid"), 40).strip()
    if not _BV_RE.match(bvid):
        return None

    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    sampled = _i(item.get("sampled"))
    if sampled <= 0:
        return None

    pos, neg, neu = (_i(item.get(k)) for k in ("positive", "negative", "neutral"))
    # 分类计数之和应等于采样数；不等时以计数之和为准（宁可少算，不凭空补）
    total = pos + neg + neu
    if total <= 0:
        return None
    sampled = min(sampled, total)

    row = {k: item.get(k) for k in _FIELDS}   # ★ 白名单：原文等多余字段到此为止
    return {
        "date": d,
        "bvid": bvid,
        "video_title": _s(row.get("video_title")),
        "video_date": _s(row.get("video_date"), 30),
        "reply_total": _i(row.get("reply_total")),
        "sampled": sampled,
        "positive": pos,
        "negative": neg,
        "neutral": neu,
        # 比率一律**重算**，不信上游传来的值（防口径漂移）
        "positive_pct": round(pos / total * 100, 1),
        "negative_pct": round(neg / total * 100, 1),
        "neutral_pct": round(neu / total * 100, 1),
        "model": _s(row.get("model"), 80),
        "fetched_at": _s(row.get("fetched_at"), 40),
    }


def ingest_items(items: List[Dict], day: Optional[str] = None) -> Dict:
    """按 (date,bvid) 幂等 upsert。同一天同一视频重推只覆盖，不重复计数。"""
    ensure_table()
    if not isinstance(items, list):
        return {"ok": False, "error": "items required"}

    stored = skipped = 0
    for raw in items:
        row = normalize(raw, day)
        if not row:
            skipped += 1
            continue
        try:
            # ★ db.upsert 第三参数 conflict_columns 必填
            db.upsert(_TABLE, row, ["date", "bvid"])
            stored += 1
        except Exception as e:
            print(f"[lidaxiao-comments] upsert failed: {str(e)[:80]}")  # ASCII
            skipped += 1
    return {"ok": True, "stored": stored, "skipped": skipped}


def load(days: int = 7) -> Dict:
    """最近 N 天：按日聚合（采样数加权）+ 趋势序列。"""
    ensure_table()
    days = max(1, min(90, int(days or 7)))
    rows = db.fetch(
        f"SELECT * FROM {_TABLE} ORDER BY date DESC, bvid LIMIT %s",
        (days * 12,),
    ) or []

    by_day: Dict[str, List[Dict]] = {}
    for r in rows:
        d = str(r.get("date") or "")[:10]
        if d:
            by_day.setdefault(d, []).append(r)

    trend = []
    for d in sorted(by_day.keys(), reverse=True)[:days]:
        xs = by_day[d]
        n = sum(_i(x.get("sampled")) for x in xs)
        if not n:
            continue
        # ★ 按采样数加权，不是简单平均
        pos = sum(_i(x.get("positive")) for x in xs)
        neg = sum(_i(x.get("negative")) for x in xs)
        neu = sum(_i(x.get("neutral")) for x in xs)
        models = sorted({str(x.get("model") or "") for x in xs if x.get("model")})
        degraded = any("fallback" in m for m in models)
        trend.append({
            "date": d,
            "n_videos": len(xs),
            "sampled": n,
            "reply_total": sum(_i(x.get("reply_total")) for x in xs),
            "positive": pos, "negative": neg, "neutral": neu,
            "positive_pct": round(pos / n * 100, 1),
            "negative_pct": round(neg / n * 100, 1),
            "neutral_pct": round(neu / n * 100, 1),
            "models": models,
            "degraded": degraded,
        })

    latest = trend[0] if trend else None
    return {
        "ok": True,
        "latest": latest,
        "trend": trend,
        "note": ("评论区三分类情绪（LLM 读公开评论，只存聚合比例）。"
                 "恶评率高代表散户情绪冷，**不是买卖信号**；"
                 "本项目未对该指标做预登记回测，不进任何决策链。"),
    }
