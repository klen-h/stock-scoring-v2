# -*- coding: utf-8 -*-
"""
================================================================================
【定位】市场热点追踪 —— **纯观察器 / 零决策链**（2026-12-13）
================================================================================
把两个既有数据源组合成一条可审计的观察结论：
  ① `topic_rotation`  → 识别近期热点题材/概念 + 发酵时间线（**确定性规则**）
  ② `flash_news` + `jin10_tidy_news` → 关键词关联快讯 + 时间先后标注

【为什么热点识别不用 LLM】快讯前兆判断本身有不确定性；热点识别必须可复现、
可审计、零网络 ⇒ 用 topic_rotation 的排名/涨幅/连续天数做确定性规则。

【判据（冻结，改动须在本模块头新开一节）】
  热点入选（n_days=5 口径，窗口内按 plate_code 聚合）：
    · 上榜 ≥ HOTSPOT_MIN_DAYS(=3) 日
    · 最佳 rank ≤ HOTSPOT_PEAK_RANK(=20)
    · 窗口内 sum_rate 之和 > 0
  阶段（只描述状态，不是买卖信号）：
    启动 = 末段 is_new=1 且 rank 上行 ｜ 发酵 = rank 较首现上行
    高潮 = 末段 rank≤5 且累计涨幅 ≥ HOTSPOT_CLIMAX_RATE(=5)
    退潮 = 末段 rank 较峰值回落 ≥ HOTSPOT_FADE_RANK(=10)
  快讯关联（★ 2026-12-13 收紧，宁漏勿滥）：
    · 关键词**只匹配标题**，不匹配正文 —— 正文八成在讲别的事，全文匹配误报率实测 ~50%
    · **汇总类标题整条排除**（「盘前要闻速递」「下周事件预告」同时命中所有题材）
    · 关键词只用「全名 + 去后缀」，不用 2 字子串
  快讯时间先后（日期比较，不做因果推断）：
    早于首现 = precursor ｜ 同日 = sync ｜ 晚于 = followup

【不做什么】
  · 不改评分/闸门/模拟盘，不给买卖/加减仓/止损止盈指令
  · 不自动触发 LLM（analyze_with_llm 只能由用户手动调用）
  · 不复用 event_targets.list_themes()（其 SQL 无时间过滤，实际全历史累计）
  · 缺数据返回 insufficient/空结果，不抛异常拖垮调用方；日志一律 ASCII

【数据边界（2026-12-13 实测，线上 PG）】
  topic_rotation  54,621 行 2026-09-01~12-11
  flash_news      2,193 条 2026-10-17~12-13
  jin10_tidy_news 1,335 条 2026-10-29~12-11
  topic_lib_daily 0 行 ⇒ 阶段只能从 topic_rotation 推导
================================================================================
"""
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional


_TZ_BJ = timezone(timedelta(hours=8))


def _now_iso() -> str:
    """北京时间 ISO 串（★ 铁律：`datetime.now()` 在服务器 UTC 下差 8h，
    落库时间戳一律走 `beijing_now()`；**兜底也必须带 tz**，否则等于没修）。"""
    try:
        from app.flash.rules import beijing_now
        return beijing_now().isoformat()
    except Exception as e:
        print(f"[hotspot] beijing_now 不可用，回退 +08:00: {str(e)[:60]}")
        return datetime.now(_TZ_BJ).isoformat()

# ── 阈值（env 可调，默认值写死在此；改判据须在本文件头新开一节）──────────────
HOTSPOT_MIN_DAYS = int(os.getenv("HOTSPOT_MIN_DAYS", "3"))
HOTSPOT_PEAK_RANK = int(os.getenv("HOTSPOT_PEAK_RANK", "20"))
HOTSPOT_CLIMAX_RATE = float(os.getenv("HOTSPOT_CLIMAX_RATE", "5"))
HOTSPOT_FADE_RANK = int(os.getenv("HOTSPOT_FADE_RANK", "10"))
HOTSPOT_NDAYS = 5                 # 与 topic_rotation.dashboard 同口径
HOTSPOT_MAX = 40                  # 单次最多返回热点数（防前端卡死）
NEWS_MAX_PER_HOTSPOT = 20         # 每热点最多关联快讯数

_TABLE = "hotspot_news_links"
_DDL_DONE = False


def ensure_table() -> None:
    """LLM 精判缓存表（幂等）。主键含 model ⇒ 换模型不冲掉旧结论。"""
    global _DDL_DONE
    if _DDL_DONE:
        return
    from app.database import db
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            hotspot_key TEXT NOT NULL,
            news_id TEXT NOT NULL,
            link_type TEXT,
            lead_days INTEGER,
            evidence TEXT,
            model TEXT NOT NULL,
            created_at TEXT,
            PRIMARY KEY (hotspot_key, news_id, model)
        )
    """)
    _DDL_DONE = True


def _f(v) -> Optional[float]:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _day(s) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _window(days: int) -> tuple:
    """返回 (start, end, 实际覆盖起点)；实际起点由库里最早快讯决定。"""
    days = max(1, min(90, int(days or 30)))
    from app.database import db
    newest = None
    news_start = None
    try:
        r = db.fetch_one("SELECT MAX(date) d FROM topic_rotation WHERE plate_type=17")
        newest = _day(r.get("d")) if r else None
    except Exception as e:
        print(f"[hotspot] newest date query failed: {str(e)[:60]}")
    # ★★ 2026-12-13：取**两类快讯里最早的**，不能只看 flash_news ——
    #   `jin10_tidy_news` 已回补到 2026-07-01（上游 `date=` 接口支持历史），
    #   只锚 flash_news 的 10-17 会让页面窗口说明低估、并浪费已回补的数据。
    try:
        cand = []
        for sql in ("SELECT MIN(time) d FROM flash_news",
                    "SELECT MIN(date) d FROM jin10_tidy_news"):
            r = db.fetch_one(sql)
            if r and r.get("d"):
                cand.append(_day(r.get("d")))
        cand = [x for x in cand if x]
        news_start = min(cand) if cand else None
    except Exception as e:
        print(f"[hotspot] news start query failed: {str(e)[:60]}")
    if not newest:
        return None, None, news_start
    start = newest - timedelta(days=days - 1)
    # ★ 前兆窗口硬上限 = 快讯最早日（库里没有更早的快讯，往前看也没意义）
    if news_start and start < news_start:
        start = news_start
    return start.isoformat(), newest.isoformat(), news_start.isoformat() if news_start else None


def identify_hotspots(days: int = 30, plate_type: int = 17) -> Dict:
    """确定性识别热点 + 构建逐日时间线。返回 {ok, as_of, days, hotspots, window_note}。"""
    start, end, news_start = _window(days)
    if not start or not end:
        return {"ok": False, "insufficient": True, "error": "topic_rotation 无数据",
                "hotspots": [], "as_of": None, "news_start": news_start}
    from app.database import db
    try:
        rows = db.fetch(
            "SELECT date, plate_code, plate_name, rank, sum_rate, is_new "
            "FROM topic_rotation WHERE date>=%s AND date<=%s AND plate_type=%s "
            "AND n_days=%s ORDER BY date ASC",
            (start, end, int(plate_type), HOTSPOT_NDAYS))
    except Exception as e:
        print(f"[hotspot] query failed: {str(e)[:70]}")
        return {"ok": False, "insufficient": True, "error": str(e)[:80],
                "hotspots": [], "as_of": end, "news_start": news_start}

    buckets: Dict[str, Dict] = {}
    for r in rows or []:
        key = str(r.get("plate_code") or "")
        d = str(r.get("date") or "")[:10]
        if not key or not d:
            continue
        g = buckets.setdefault(key, {"key": key, "name": str(r.get("plate_name") or key),
                                     "rows": []})
        g["rows"].append({"date": d, "rank": int(r.get("rank") or 999),
                          "rate": _f(r.get("sum_rate")) or 0.0,
                          "is_new": int(r.get("is_new") or 0)})

    out = []
    for key, g in buckets.items():
        rs = g["rows"]
        dates = sorted({x["date"] for x in rs})
        if len(dates) < HOTSPOT_MIN_DAYS:
            continue
        peak = min(x["rank"] for x in rs)
        if peak > HOTSPOT_PEAK_RANK:
            continue
        total = sum(x["rate"] for x in rs)
        if total <= 0:
            continue
        tl = [_timeline_point(x) for x in rs]
        out.append({
            "key": key, "name": g["name"], "plate_type": int(plate_type),
            "first_date": dates[0], "last_date": dates[-1],
            "days_on": len(dates), "peak_rank": peak, "total_rate": round(total, 2),
            "stage": _stage(rs), "timeline": tl,
        })
    out.sort(key=lambda x: (-x["days_on"], x["peak_rank"], -x["total_rate"]))
    return {
        "ok": True, "insufficient": False, "as_of": end, "start": start,
        "news_start": news_start,
        "window_note": ("快讯库最早 %s ⇒ 前兆判断最早只能从这个日期开始；"
                        "题材可回溯更早，但无快讯可比。" % news_start) if news_start else
                       "快讯库为空 ⇒ 无法判断前兆。",
        "criteria": {"min_days": HOTSPOT_MIN_DAYS, "peak_rank": HOTSPOT_PEAK_RANK,
                     "n_days": HOTSPOT_NDAYS},
        "hotspots": out[:HOTSPOT_MAX],
    }


def _timeline_point(x: Dict) -> Dict:
    return {"date": x["date"], "rank": x["rank"], "rate": round(x["rate"], 2),
            "is_new": bool(x["is_new"])}


def _stage(rs: List[Dict]) -> Dict:
    """末段状态推导（描述性）。返回 {code, label, note}。"""
    if not rs:
        return {"code": "unknown", "label": "未知", "note": "无时间线"}
    by_date = {}
    for x in rs:
        prev = by_date.get(x["date"])
        if prev is None or x["rank"] < prev["rank"]:
            by_date[x["date"]] = x
    seq = [by_date[d] for d in sorted(by_date)]
    last = seq[-1]
    peak = min(x["rank"] for x in seq)
    first = seq[0]
    tail = seq[-3:]
    # rank 数字越大＝名次越靠后 ⇒ 末位 rank 减最佳 rank = 回落位数
    fade = last["rank"] - peak
    if len(seq) >= 3 and fade >= HOTSPOT_FADE_RANK:
        return {"code": "fading", "label": "退潮",
                "note": "排名较峰值回落 %d 位" % fade}
    if last["rank"] <= 5 and sum(x["rate"] for x in tail) >= HOTSPOT_CLIMAX_RATE:
        return {"code": "climax", "label": "高潮",
                "note": "末段 rank≤5 且累计涨幅 ≥%.0f%%" % HOTSPOT_CLIMAX_RATE}
    if any(x["is_new"] for x in tail) and last["rank"] <= first["rank"]:
        return {"code": "start", "label": "启动",
                "note": "末段有新进且排名未走低"}
    if last["rank"] < first["rank"]:
        return {"code": "ferment", "label": "发酵",
                "note": "排名较首现提升 %d 位" % (first["rank"] - last["rank"])}
    return {"code": "ferment", "label": "发酵", "note": "持续在榜"}


# ══════════════════════════════════════════════════════════════════════════
# 快讯关联（关键词倒排，零网络）
# ══════════════════════════════════════════════════════════════════════════
_POLICY_KW = ("政策", "国务院", "央行", "证监会", "发改委", "工信部", "财政部",
              "监管", "规划", "补贴", "通知", "意见", "会议", "部署", "指导意见")
_CORP_KW = ("公告", "拟", "中标", "业绩", "回购", "增持", "减持", "收购",
            "合并", "披露", "签署", "订单", "调研", "机构调研")


def _keywords(name: str) -> List[str]:
    """宁漏勿滥：只用全名 + 去常见后缀，不用 2 字子串（会大量误报）。"""
    n = str(name or "").strip()
    if not n:
        return []
    out = {n}
    for suf in ("概念", "题材", "板块", "产业链", "产业", "方向"):
        if n.endswith(suf) and len(n) > len(suf) + 1:
            out.add(n[:-len(suf)])
    return [x for x in out if len(x) >= 2]


def _link_type(text: str) -> str:
    if any(k in text for k in _POLICY_KW):
        return "policy"
    if any(k in text for k in _CORP_KW):
        return "corporate"
    return "industry"


# 汇总类标题：一条塞几十条新闻，几乎必然命中任何题材关键词 ⇒ 噪音重灾区，直接排除。
# ★ 2026-12-13 实测依据：全文匹配时"零售/农业/华为概念"各有 6~7 条"前兆"，
#   全部来自「盘前要闻速递」「下周事件预告」「社会消费品零售总额」这类文本；
#   改为**只匹配标题**后这三个热点直接归零（误报），而 PCB/光通信/算力 的真前兆全部保留。
_AGG_TITLE_KW = ("汇总", "速递", "预告", "要闻", "盘点", "一览", "早报", "晚报",
                 "整理", "重点关注", "财经数据与事件")

# ══════════════════════════════════════════════════════════════════════════
# 快讯焦点筛选（★ 2026-12-13，用户："快讯类别缩小到内容是美国的对 A 股题材的影响，
# 政策对 A 股题材的影响"）
# ══════════════════════════════════════════════════════════════════════════
# 为什么用「内容词 + 栏目 + 已有 tags」三重判定，而不是只挑栏目：
#   · `政策` 不是一个独立栏目，它散落在六个栏目里（`jin10_tidy._TAGS` 里已有 708 条打了该标签）；
#   · `欧美汇总`(50023) / `昨日今晨`(50022) 是**栏目级**的海外来源，可直接用；
#   · `flash_news`（金十快讯流）没有栏目和标签 ⇒ 只能靠内容词。
# ⚠️ 这是"关注面"筛选，不是"利好/利空"筛选 —— 命中只代表"讲的是美国/政策"。
_US_KW = ("美国", "美股", "美联储", "纳指", "纳斯达克", "标普", "道指", "英伟达",
          "特斯拉", "苹果公司", "微软", "谷歌", "亚马逊", "Meta", "台积电",
          "关税", "降息", "加息", "美元指数", "美债", "非农", "CPI")
_POLICY_KW_FOCUS = ("国务院", "发改委", "商务部", "央行", "财政部", "证监会",
                    "四部门", "工信部", "政策性金融工具", "专项债", "以旧换新",
                    "政策", "监管", "规划", "补贴", "指导意见", "试点")
_FOCUS_US_CATS = (50022, 50023)      # 昨日今晨 / 欧美汇总


def match_focus(title: str, text: str, tags: str, category_id, focus=None) -> bool:
    """焦点筛选。focus 为 None/"" ⇒ 全放行；否则按 'policy' / 'us' 任一命中即收。"""
    if not focus:
        return True
    f = str(focus)
    blob = "%s %s" % (title or "", text or "")
    if "policy" in f:
        if "政策" in str(tags or "") or any(k in blob for k in _POLICY_KW_FOCUS):
            return True
    if "us" in f:
        if category_id in _FOCUS_US_CATS or any(k in blob for k in _US_KW):
            return True
    return False


def _title_of(text: str) -> str:
    """flash_news 正文形如 `【标题】正文`；无【】时取首句。"""
    t = str(text or "").strip()
    m = re.match(r"^【([^】]{4,60})】", t)
    return m.group(1) if m else t.split("。")[0][:60]


def _is_agg_title(title: str) -> bool:
    return any(k in str(title or "") for k in _AGG_TITLE_KW)


def _load_news(start: str, end: str, focus=None) -> List[Dict]:
    """读两类快讯（只读、有界）。失败返回空列表，不抛异常。

    ★ 每条都单独保留 `title` —— 关键词**只匹配标题**（见 link_news 的判据说明）。
    ★ `focus`（None / 'policy_us'）：只保留"政策"或"美国/海外"相关的快讯（见 match_focus）。
    """
    from app.database import db
    out = []
    try:
        for r in (db.fetch("SELECT id, content, time, cluster, hot, important "
                           "FROM flash_news WHERE time>=%s AND time<=%s ORDER BY time",
                           (start + " 00:00:00", end + " 23:59:59")) or []):
            text = str(r.get("content") or "")
            title = _title_of(text)
            if not match_focus(title, text, "", None, focus):
                continue
            out.append({"id": str(r.get("id")), "time": str(r.get("time")),
                        "title": title, "text": text, "cat": None,
                        "source": ("flash:" + str(r.get("hot") or "")),
                        "group": str(r.get("cluster") or "")})
    except Exception as e:
        print(f"[hotspot] flash_news query failed: {str(e)[:60]}")
    try:
        for r in (db.fetch("SELECT date, category_id, group_name, title, content, tags, seq "
                           "FROM jin10_tidy_news WHERE date>=%s AND date<=%s ORDER BY date, seq",
                           (start, end)) or []):
            nid = "j10_%s_%s_%s" % (r.get("date"), r.get("category_id"), r.get("seq"))
            title = str(r.get("title") or "")
            content = str(r.get("content") or "")
            tags = str(r.get("tags") or "")
            cat = r.get("category_id")
            if not match_focus(title, content, tags, cat, focus):
                continue
            out.append({"id": nid, "time": str(r.get("date")),
                        "title": title, "text": (title + " " + content),
                        "cat": cat,
                        "source": str(r.get("group_name") or "jin10"),
                        "group": tags})
    except Exception as e:
        print(f"[hotspot] jin10_tidy_news query failed: {str(e)[:60]}")
    return out


def link_news(hotspots: List[Dict], days: int = 30, focus=None) -> Dict:
    """关键词倒排关联；返回 {ok, news_count, by_hotspot:{key:[link...]}}。

    ★★ **只匹配标题，不匹配正文**（2026-12-13 收紧，宁漏勿滥）：
      正文里八成是在讲别的事（政策原文长、汇总稿塞几十条），全文匹配的误报率实测 ~50%。
      同一批数据下改成标题匹配：零售 7→0、农业 6→0、华为概念 2→0（全是误报），
      而 PCB 7→2、光通信 5→2、算力 4→1、芯片 36→15（真前兆全部保留）。
    ★ 汇总类标题（「盘前要闻速递」「下周事件预告」）整条排除 —— 它们同时命中所有题材。
    """
    start, end, news_start = _window(days)
    if not start or not end:
        return {"ok": False, "insufficient": True, "news_count": 0, "by_hotspot": {}}
    news = _load_news(start, end, focus)
    by_hotspot: Dict[str, List[Dict]] = {}
    for h in hotspots:
        kws = _keywords(h.get("name"))
        hday = _day(h.get("first_date"))
        links = []
        for n in news:
            title = n.get("title") or ""
            if _is_agg_title(title):
                continue
            hit = [k for k in kws if k and k in title]
            if not hit:
                continue
            nday = _day(n["time"])
            lead = (hday - nday).days if (hday and nday) else None
            if lead is None:
                timing = "unknown"
            elif lead > 0:
                timing = "precursor"
            elif lead == 0:
                timing = "sync"
            else:
                timing = "followup"
            # 正文去掉标题前缀（正文本身以标题开头，前端重复展示没意义）
            body = str(n.get("text") or "")
            if title and body.startswith(title):
                body = body[len(title):].strip()
            links.append({"news_id": n["id"], "time": n["time"], "source": n["source"],
                          "group": n["group"], "title": title,
                          "text": body[:160],
                          "link_type": _link_type(title),
                          "timing": timing, "lead_days": lead,
                          "keyword": hit[0], "origin": "keyword"})
        links.sort(key=lambda x: (x["lead_days"] is None, -(x["lead_days"] or 0), x["time"]))
        by_hotspot[str(h.get("key"))] = links[:NEWS_MAX_PER_HOTSPOT]
    return {"ok": True, "insufficient": False, "news_count": len(news),
            "news_start": news_start, "by_hotspot": by_hotspot}


def load(days: int = 30, plate_type: int = 17, sort: str = "heat", focus=None) -> Dict:
    """GET 主入口：热点识别 + 关键词关联 + LLM 缓存合并（不触发 LLM）。

    `focus`（None / 'policy_us'）：只看"政策 + 美国/海外"的快讯（用户 2026-12-13 要求）。
    """
    hs = identify_hotspots(days, plate_type)
    if not hs.get("hotspots"):
        return {**hs, "news_count": 0, "links": {}}
    links = link_news(hs["hotspots"], days, focus)
    try:
        ensure_table()
        from app.database import db
        cached = db.fetch(f"SELECT hotspot_key, news_id, link_type, lead_days, evidence, model "
                          f"FROM {_TABLE}") or []
    except Exception as e:
        print(f"[hotspot] cache read failed: {str(e)[:60]}")
        cached = []
    cm = {}
    for r in cached:
        cm.setdefault(str(r.get("hotspot_key")), {})[str(r.get("news_id"))] = r
    out = {}
    for h in hs["hotspots"]:
        key = str(h["key"])
        items = links["by_hotspot"].get(key, [])
        for x in items:
            c = cm.get(key, {}).get(x["news_id"])
            if c:
                x.update({"link_type": str(c.get("link_type") or x["link_type"]),
                          "evidence": str(c.get("evidence") or ""),
                          "origin": "llm", "model": str(c.get("model") or "")})
        h["news"] = items
        h["pre_hinted"] = any(x["timing"] == "precursor" for x in items)
        out[key] = items
    if sort == "precursor":
        hs["hotspots"].sort(key=lambda x: (-int(bool(x.get("pre_hinted"))),
                                           -len(x.get("news") or []), x["peak_rank"]))
    elif sort == "first_date":
        hs["hotspots"].sort(key=lambda x: (x["first_date"], x["peak_rank"]))
    return {**hs, "news_count": links.get("news_count", 0), "links": out,
            "llm_cached": len(cached), "sort": sort}


def analyze_with_llm(days: int = 30, plate_type: int = 17, limit: int = 10,
                     focus=None) -> Dict:
    """手动触发：一次 call_llm 批量精判关联，结构化 JSON 落缓存。"""
    data = load(days, plate_type, focus=focus)
    if not data.get("hotspots"):
        return {"ok": False, "error": "no hotspots", "analyzed": 0}
    payload = []
    for h in data["hotspots"][:max(1, min(20, int(limit)))]:
        for x in (h.get("news") or [])[:6]:
            if x.get("origin") == "llm":
                continue
            payload.append({"hotspot_key": h["key"], "hotspot": h["name"],
                            "news_id": x["news_id"], "text": x["text"][:160]})
    if not payload:
        return {"ok": True, "analyzed": 0, "note": "all links already analyzed"}
    system = ("你是 A 股题材研究助手。判断每条快讯与题材的关联是否成立、属于哪一类。"
              "只输出 JSON 数组，元素含 hotspot_key/news_id/link_type/evidence 四个字段；"
              "link_type 只能是 policy(政策动向)/corporate(公司公告)/industry(行业消息)/none(无关联)；"
              "evidence 用不超过 30 字说明依据。不确定就标 none，不要猜测，不给买卖建议。")
    user = "题材与快讯：\n" + "\n".join(
        "- %s | %s | %s" % (p["hotspot_key"], p["news_id"], p["text"].replace("\n", " "))
        for p in payload)
    try:
        from app.flash import llm
        text = llm.call_llm(system, user, temperature=0.1, json_mode=True, tier="slow")
    except Exception as e:
        return {"ok": False, "error": "LLM failed: %s" % str(e)[:80], "analyzed": 0}
    try:
        import json
        arr = json.loads(text or "[]")
    except Exception as e:
        return {"ok": False, "error": "LLM JSON invalid: %s" % str(e)[:60], "analyzed": 0}
    if not isinstance(arr, list):
        return {"ok": False, "error": "LLM output not a list", "analyzed": 0}
    valid = {p["news_id"]: p for p in payload}
    ensure_table()
    from app.database import db
    model = getattr(llm, "LLM_MODEL", "unknown")
    n = 0
    for x in arr:
        if not isinstance(x, dict):
            continue
        nid = str(x.get("news_id") or "")
        p = valid.get(nid)
        if not p:
            continue
        lt = str(x.get("link_type") or "none")
        if lt not in ("policy", "corporate", "industry", "none"):
            lt = "none"
        if lt == "none":
            continue
        hday = _day(next((h.get("first_date") for h in data["hotspots"]
                          if h["key"] == p["hotspot_key"]), None))
        nday = _day(next((z["time"] for h in data["hotspots"] for z in (h.get("news") or [])
                          if z["news_id"] == nid), None))
        lead = (hday - nday).days if (hday and nday) else None
        db.execute(f"DELETE FROM {_TABLE} WHERE hotspot_key=%s AND news_id=%s AND model=%s",
                   (p["hotspot_key"], nid, model))
        db.execute(f"INSERT INTO {_TABLE} (hotspot_key, news_id, link_type, lead_days, "
                   f"evidence, model, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                   (p["hotspot_key"], nid, lt, lead,
                    str(x.get("evidence") or "")[:80], model, _now_iso()))
        n += 1
    print(f"[hotspot] LLM analyzed={n} model={model}")
    return {"ok": True, "analyzed": n, "model": model,
            "note": "LLM 结果已缓存；刷新页面后生效，未自动重跑"}
