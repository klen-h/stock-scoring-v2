# -*- coding: utf-8 -*-
from __future__ import annotations
"""
================================================================================
【文件作用】金十消息面 AI 解读 → 个股映射（观察器素材，不进决策链）
================================================================================
背景（2026-12-20，用户）：
  "观察器的金十消息面的 ai 解读的结论你有做保存吗？需求：每天将当天的 ai 解读
   内容做一个对应的个股映射……"

--------------------------------------------------------------------------------
一、AI 解读存在哪（先回答"有没有保存"）
--------------------------------------------------------------------------------
  `jin10_tidy.summarize()` 的产物存在 `jin10_tidy_meta` 表，key = `summary:<date>`，
  纯文本（3~5 条主线）；工作台「观察器 · 金十消息面」直接展示。
  ⚠️ 此前**只有用户点「AI 解读」按钮才会生成**，日批只跑 `compute()` 抓原文
     ⇒ 实测 11 月中到 12 月中约有 6 个交易日没有 summary。

--------------------------------------------------------------------------------
二、本模块做什么
--------------------------------------------------------------------------------
  把当天 `summary:<date>` 交给 LLM，映射成「主线 → 细分方向 → 个股
  （代码 + 名称 + 要点）」，按日存进 `jin10_stock_map` 表。
  日批 `task_jin10_stock_map` 每天自动兜底：没有归纳先归纳，再做映射（都按日缓存）。

--------------------------------------------------------------------------------
三、红线（改动前先读）
--------------------------------------------------------------------------------
  · **纯观察器素材**：不改分、不进闸门、不碰模拟盘 / regime / 决策链；
    删掉本模块系统其余部分照常运行。
  · **不给买卖指令**：只做"这条政策/事件 ↔ 哪些上市公司"的信息关联；
    `tip` 只写节奏/风险提示，展示层必须带 `disclaimer` 免责声明。
  · **代码必须校验**：LLM 会编股票代码 ⇒ 每个 (code, name) 都要对照本地
    `stock_industry`（约 5900 只 A 股名录）核验；核验不过直接丢弃并计数（宁缺勿错）。
    名称命中而代码错的（LLM 常见）以名称为准修正代码。
================================================================================
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app.database import db

_TABLE = "jin10_stock_map"
_READY = False

_MAX_THEMES = 6          # 最多保留几条主线（与 AI 归纳 3~5 条对齐，留 1 条余量）
_MAX_PER_THEME = 12      # 每条主线最多保留几只个股

_DISCLAIMER = ("AI 生成的「主线→个股」信息关联，非投资建议；代码与名称已按本地证券"
               "名录校验（行业取自本地 stock_industry，可能滞后），"
               "业务相关性由 AI 判断、未经核实。")

# LLM 提示词（system 部分独立成常量，便于单测/审阅）
_SYSTEM_PROMPT = """你是 A 股主题研究员。输入是一段当日的金十消息面「AI 主线归纳」，
请把它翻译成可检索的个股映射。

只输出一个 JSON 对象，不要输出任何解释文字或 markdown 代码块。格式：
{"themes":[{"title":"主线名","direction":"利好/利空/中性/分化","logic":"一句话逻辑（≤60字）",
"groups":[{"name":"细分方向","stocks":[{"code":"6位代码","name":"证券简称","note":"要点（≤30字）"}]}],
"tip":"节奏或风险提示（≤50字，可空）"}]}

硬约束：
1. 股票代码必须是 6 位数字的 A 股代码，名称必须与该代码对应的真实证券简称一致。
2. 只输出你确信真实存在的 A 股上市公司；不确定的公司不要输出（宁缺勿错）。
3. ★ 股票必须与其所在细分方向的主营业务**直接相关**：例如"核医疗"只选主营核药、
   核医学影像或放疗设备的公司，禁止用食品、调味品、银行等与方向无关的公司凑数；
   自查一遍：对每只股票问"它的主营业务真的属于这个细分方向吗"，不确定就删掉。
4. 每条主线 3~8 只股票，按细分方向分组（groups，每组 1~4 只，优先各方向公认的龙头/主业公司）；最多 5 条主线。
5. 只描述产业逻辑与关联原因；note 写"该公司与这个方向的具体关联"（如"离岛免税龙头"）。
   不给买卖指令、不做涨跌预测、不编造股价/涨幅/财务数字；tip 只写节奏或风险提示，
   不要写"买入/卖出/追高/抄底"。
6. 只依据输入的主线归纳做映射，不要引入输入之外的新主题。"""

# ★ 2026-12-20 方案 B（本地候选池）：候选池使用规则。两轮实测证明**必须带这三条**：
#   只给候选池会让模型丢掉新闻点名的当事方、并把"重庆港"这类地域不符的候选选进海南主题。
_POOL_RULES = """【本地候选池使用规则】
1. 优先从候选池选股票；候选池之外只有在新闻明确点名当事方时才可提名（必须真实 6 位代码与名称）。
2. 标了【新闻点名·必须纳入】的公司必须写进对应主线的合适分组。
3. 候选池只是范围建议：与主线地域明显不符的候选不要选（例如海南主题不要选重庆港）。
   标了【地域硬约束】的主线，只能选名称含该地域关键词的候选，或新闻点名公司。
4. 每只票必须与所在细分方向的主营业务直接相关；不确定就删。"""

# `hotspot_industry.INDUSTRY_KW` 用申万细分行业名；`stock_industry.main_industry_code`
# 有别名差异（实测 12-18：港口航运↔航运港口等）。别名只放**已实测对不上**的，宁窄勿宽。
_INDUSTRY_ALIAS: Dict[str, List[str]] = {
    "贸易": ["贸易Ⅱ", "贸易"],
    "零售": ["旅游零售Ⅱ", "一般零售", "商业百货"],
    "港口航运": ["航运港口"],
    "机场航运": ["航空机场"],
    "建筑装饰": ["房屋建设Ⅱ", "基础建设"],
    "建筑材料": ["水泥", "建筑材料"],
    "房地产": ["房地产开发"],
    "银行": ["银行Ⅱ"],
    "电力": ["电力"],
    "化学制药": ["化学制药", "生物制药"],
    "半导体": ["半导体"],
    "电子化学品": ["电子化学品Ⅱ"],
    "计算机应用": ["IT服务Ⅱ", "软件开发", "计算机设备"],
    "IT服务": ["IT服务Ⅱ"],
    "旅游及酒店": ["酒店餐饮", "旅游景区"],
}

# 常见主题补充（INDUSTRY_KW 没有的：海南/核技术/中美经贸等）。人工维护，宁窄勿宽。
_THEME_EXTRA: Dict[str, Dict] = {
    "海南": {"name_kw": ["海南"],
             "industries": ["旅游及酒店", "零售", "机场航运", "建筑装饰"]},
    "核技术": {"name_kw": ["核", "辐照"],
               "industries": ["电力", "化学制药", "医疗器械", "专用设备"]},
    "中美经贸": {"industries": ["贸易", "港口航运", "互联网电商", "纺织制造",
                                "白色家电", "消费电子"]},
    "房地产": {"industries": ["房地产", "建筑材料", "家居用品", "银行"]},
    "算力": {"industries": ["半导体", "电子化学品", "IT服务", "计算机设备"]},
    "半导体材料": {"industries": ["半导体", "电子化学品"]},
}

# 明确地域主题：本地候选池直接按名称收口（实测 prompt 只说"地域不符别选"模型仍会选上港集团）
_REGION_KW: Dict[str, List[str]] = {
    "海南": ["海南", "海航", "海峡"],
}

_POOL_PER_GROUP = 8
_POOL_MAX_GROUPS = 6


def _now() -> str:
    """当前 UTC 时间字符串（显式带时区，避免卫生门 naive_now）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _ensure() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            date TEXT PRIMARY KEY,
            summary TEXT,
            themes_json TEXT,
            n_themes INTEGER,
            n_stocks INTEGER,
            dropped INTEGER,
            raw TEXT,
            created_at TEXT
        )
    """)
    _READY = True


# ══════════════════════════════════════════════════════════════════════════
#  证券名录（校验 LLM 输出的代码/名称）
# ══════════════════════════════════════════════════════════════════════════

def _universe() -> Tuple[Dict[str, Dict], Dict[str, str]]:
    """本地 A 股名录：`{code: {name, industry, industry_code}}` + `{name: code}`（名称去空白）。

    ★ `industry_code` = `main_industry_code`（申万细分名）是 2026-12-20 候选池的取数口径；
      `industry` = `main_industry`（49 粗类）只用于展示，二者不可混用
      （`event_targets` 第一版就因粗行业把黄金映成铝股）。
    """
    uni: Dict[str, Dict] = {}
    name_map: Dict[str, str] = {}
    try:
        rows = db.fetch(
            "SELECT code, name, main_industry, main_industry_code FROM stock_industry") or []
    except Exception as e:
        print(f"[jin10_map] universe query failed: {str(e)[:70]}")
        return uni, name_map
    for r in rows:
        c = str(r.get("code") or "").strip()
        nm = str(r.get("name") or "").strip()
        if not c:
            continue
        uni[c] = {"name": nm, "industry": str(r.get("main_industry") or ""),
                  "industry_code": str(r.get("main_industry_code") or "")}
        if nm:
            name_map[re.sub(r"\s+", "", nm)] = c
    return uni, name_map


def _norm_code(raw) -> str:
    """规范化股票代码：接受 `601919` / `sh601919` / `601919.SH` ⇒ 6 位数字；否则空串。"""
    s = str(raw or "").strip().upper()
    if not s:
        return ""
    for pre in ("SH", "SZ", "BJ"):
        if s.startswith(pre):
            s = s[len(pre):]
    for suf in (".SH", ".SZ", ".BJ", ".SS"):
        if s.endswith(suf):
            s = s[:-len(suf)]
    s = s.strip()
    if s.isdigit() and len(s) == 6:
        return s
    return ""


def _match_stock(code: str, name: str, uni: Dict[str, Dict],
                 name_map: Dict[str, str]) -> Tuple[str, str]:
    """核验一个 (code, name) 候选 ⇒ `(6位代码或空, 说明)`。

    ★ 名称优先：LLM 的代码经常写错（把 A 公司代码配给 B 公司），名称通常更准。
      1. 名称精确命中名录 ⇒ 用名录代码（与给的代码不一致 ⇒ `code_fixed`）
      2. 代码命中名录且名称相容（空 / 相等 / 互相包含）⇒ 接受（名称用名录的）
      3. 其余 ⇒ 丢弃（`name_conflict` / `not_found`）
    """
    nm = re.sub(r"\s+", "", str(name or ""))
    if nm and nm in name_map:
        dbc = name_map[nm]
        if not code or code == dbc:
            return dbc, ""
        return dbc, "code_fixed"
    if code and code in uni:
        dbn = re.sub(r"\s+", "", str(uni[code].get("name") or ""))
        if not nm or nm == dbn or nm in dbn or dbn in nm:
            return code, ""
        return "", "name_conflict"
    return "", "not_found"


def validate_themes(raw_themes, uni: Optional[Dict[str, Dict]] = None,
                    name_map: Optional[Dict[str, str]] = None) -> Tuple[List[Dict], List[Dict]]:
    """规整 LLM 输出的 themes 并核验股票代码。返回 `(themes, dropped)`。"""
    if uni is None or name_map is None:
        _u, _n = _universe()
        uni = uni if uni is not None else _u
        name_map = name_map if name_map is not None else _n
    themes: List[Dict] = []
    dropped: List[Dict] = []
    for th in (raw_themes or []):
        if not isinstance(th, dict):
            continue
        title = str(th.get("title") or th.get("theme") or th.get("name") or "").strip()[:60]
        if not title:
            continue
        raw_groups = th.get("groups")
        if not isinstance(raw_groups, list) or not raw_groups:
            # LLM 偶尔直接给 theme.stocks 而不是 groups
            raw_groups = [{"name": "", "stocks": th.get("stocks") or []}]
        groups: List[Dict] = []
        used = set()
        n_theme = 0
        for g in raw_groups:
            if not isinstance(g, dict):
                continue
            gname = str(g.get("name") or "").strip()[:24]
            stocks: List[Dict] = []
            for s in (g.get("stocks") or []):
                if n_theme >= _MAX_PER_THEME:
                    break
                if isinstance(s, str):
                    # 形如 "中远海控(601919)" / "601919"
                    m = re.match(r"^(.*?)[（(]?(\d{6})[）)]?$", s.strip())
                    s = {"name": (m.group(1).strip() if m else s.strip()),
                         "code": (m.group(2) if m else "")}
                if not isinstance(s, dict):
                    continue
                code = _norm_code(s.get("code"))
                nm_raw = str(s.get("name") or "").strip()
                got, why = _match_stock(code, nm_raw, uni, name_map)
                if not got:
                    dropped.append({"title": title, "code": s.get("code"),
                                    "name": nm_raw, "reason": why})
                    continue
                if got in used:
                    continue
                used.add(got)
                info = uni.get(got) or {}
                stocks.append({
                    "code": got,
                    "name": info.get("name") or nm_raw,
                    "industry": info.get("industry") or "",
                    "note": str(s.get("note") or s.get("reason") or "").strip()[:40],
                })
                n_theme += 1
            if stocks:
                groups.append({"name": gname, "stocks": stocks})
            if n_theme >= _MAX_PER_THEME:
                break
        if not groups:
            continue
        themes.append({
            "title": title,
            "direction": str(th.get("direction") or "").strip()[:8],
            "logic": str(th.get("logic") or "").strip()[:120],
            "groups": groups,
            "tip": str(th.get("tip") or "").strip()[:80],
        })
        if len(themes) >= _MAX_THEMES:
            break
    return themes, dropped


def _count_stocks(themes: List[Dict]) -> int:
    n = 0
    for th in themes:
        for g in (th.get("groups") or []):
            n += len(g.get("stocks") or [])
    return n


def _parse_json(text: str):
    """解析 LLM 文本为 JSON（容忍 ```json 围栏 / 前后杂字）；失败返回 None。"""
    t = str(text or "").strip()
    if not t:
        return None
    m = re.search(r"```(?:json)?\s*(.+?)\s*```", t, re.S)
    if m:
        t = m.group(1).strip()
    try:
        return json.loads(t)
    except Exception as e:
        print(f"[jin10_map] json parse failed (direct): {str(e)[:50]}")
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except Exception as e:
            print(f"[jin10_map] json parse failed (brace): {str(e)[:50]}")
    return None


# ══════════════════════════════════════════════════════════════════════════
#  方案 B：本地候选池（主题→行业/关键词 + 新闻点名公司，零 LLM）
# ══════════════════════════════════════════════════════════════════════════

def _parse_summary_blocks(summary: str) -> List[Dict]:
    """把 `1. xxx：...` 形式的归纳拆成主题块；解析失败就整段当一个主题。"""
    blocks: List[Dict] = []
    cur: Optional[Dict] = None
    for ln in str(summary or "").splitlines():
        m = re.match(r"^\s*\d+[.、．]\s*(.+)$", ln)
        if m:
            if cur:
                blocks.append(cur)
            title = re.split(r"[：:]", m.group(1).strip())[0].strip().strip("* ").strip()[:40]
            cur = {"title": title or "当日主线", "text": ln.strip()}
        elif cur:
            cur["text"] += " " + ln.strip()
    if cur:
        blocks.append(cur)
    if not blocks and str(summary or "").strip():
        blocks = [{"title": "当日主线", "text": str(summary).strip()}]
    return blocks[:6]


def _pick_industries(text: str) -> List[str]:
    """主题文本 → 命中的行业名（`hotspot_industry.INDUSTRY_KW` + 常见主题补充表）。"""
    from app.hotspot_industry import INDUSTRY_KW
    out: List[str] = []
    for ind, kws in INDUSTRY_KW.items():
        if any(k and k in text for k in kws):
            out.append(ind)
    for key, spec in _THEME_EXTRA.items():
        if key in text:
            out.extend(spec.get("industries") or [])
    return list(dict.fromkeys(out))


def _candidate_pool(summary: str, uni: Dict[str, Dict]) -> List[Dict]:
    """生成本地候选池：每条主题给若干「行业候选」+「名称关键词候选」+「新闻点名公司」。

    ★ 新闻点名公司靠**本地证券名录反查**（简称出现在解读原文里即命中），不靠人工名单。
      实测 12-18 自动命中 瑞联新材 / 云天励飞-U / 海光信息。
    """
    blocks = _parse_summary_blocks(summary)
    if not blocks:
        return []
    out: List[Dict] = []
    for b in blocks:
        groups: List[Dict] = []
        region = next((k for k in _REGION_KW if k in b["text"]), "")
        rkw = _REGION_KW.get(region, [])
        for ind in _pick_industries(b["text"]):
            codes = set(_INDUSTRY_ALIAS.get(ind, [ind]))
            picked = [{"code": c, "name": str(info.get("name") or ""),
                       "ind": str(info.get("industry_code") or "")}
                      for c, info in sorted(uni.items())
                      if str(info.get("industry_code") or "") in codes][:_POOL_PER_GROUP]
            # 地域主题：整组都不含地域关键词 ⇒ 直接丢掉（上港集团@海南这类噪声）
            if picked and rkw and not any(any(k in s["name"] for k in rkw) for s in picked):
                continue
            if picked:
                groups.append({"name": ind, "stocks": picked})
        nks: List[str] = []
        for key, spec in _THEME_EXTRA.items():
            if key in b["text"]:
                nks.extend(spec.get("name_kw") or [])
        nks = list(dict.fromkeys(nks))
        if nks:
            picked = [{"code": c, "name": str(info.get("name") or ""),
                       "ind": str(info.get("industry_code") or "")}
                      for c, info in sorted(uni.items())
                      if any(k in str(info.get("name") or "") for k in nks)][:_POOL_PER_GROUP]
            if picked:
                groups.append({"name": "名称关键词", "stocks": picked})
        named: List[Dict] = []
        for c, info in sorted(uni.items()):
            nm = str(info.get("name") or "")
            short = nm.replace("-U", "").replace(" ", "")
            if len(short) >= 3 and short in summary and (short in b["text"] or nm in b["text"]):
                named.append({"code": c, "name": nm,
                              "ind": str(info.get("industry_code") or "")})
        out.append({"title": b["title"], "groups": groups[:_POOL_MAX_GROUPS],
                    "named": named[:_POOL_PER_GROUP], "region": region, "region_kw": rkw})
    return out


def _pool_user_text(pool: List[Dict]) -> str:
    """把候选池拼进 user prompt（只放代码/名称/细分行业，不塞评分，避免误导）。"""
    if not pool:
        return ""
    lines = ["", "【本地候选池】（代码 名称 细分行业）"]
    for p in pool:
        lines.append("- 主线：%s" % p["title"])
        if p.get("region"):
            lines.append("  【地域硬约束】%s：只选名称含「%s」的候选或新闻点名公司。"
                         % (p["region"], "/".join(p.get("region_kw") or [])))
        for g in (p.get("groups") or []):
            lines.append("  [%s] %s" % (g["name"], "、".join(
                "%s %s(%s)" % (s["code"], s["name"], s["ind"])
                for s in (g.get("stocks") or []))))
        if p.get("named"):
            lines.append("  【新闻点名·必须纳入】" + "、".join(
                "%s %s(%s)" % (s["code"], s["name"], s["ind"])
                for s in p["named"]))
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════
#  建 / 读
# ══════════════════════════════════════════════════════════════════════════

def _load_themes(row) -> List[Dict]:
    try:
        v = json.loads(str((row or {}).get("themes_json") or "[]"))
        return v if isinstance(v, list) else []
    except Exception as e:
        print(f"[jin10_map] themes_json parse failed: {str(e)[:60]}")
        return []


def build(day: str = None, force: bool = False) -> Dict:
    """把某日的金十 AI 主线归纳映射成个股清单并落库（按日缓存，force=True 重算）。"""
    from app import jin10_tidy as jt

    data = jt.load(day) or {}
    d = str(data.get("date") or "")[:10]
    if not d:
        return {"ok": False, "themes": [], "error": "无金十汇总数据"}
    summary = str(data.get("summary") or "").strip()
    if not summary:
        return {"ok": False, "date": d, "themes": [],
                "error": f"{d} 尚无 AI 主线归纳（请先运行 jin10_tidy.summarize）"}
    _ensure()
    if not force:
        try:
            row = db.fetch_one(f"SELECT * FROM {_TABLE} WHERE date=%s", (d,))
        except Exception as e:
            row = None
            print(f"[jin10_map] cache read failed: {str(e)[:70]}")
        if row:
            themes = _load_themes(row)
            return {"ok": True, "date": d, "themes": themes, "n_themes": len(themes),
                    "n_stocks": int(row.get("n_stocks") or _count_stocks(themes)),
                    "dropped": int(row.get("dropped") or 0),
                    "cached": True, "disclaimer": _DISCLAIMER}

    # ★ 先读证券名录：读不到（DB 抖动）就直接返回，别烧完 LLM 再把结果全判成"校验失败"。
    uni, name_map = _universe()
    if not uni:
        return {"ok": False, "date": d, "themes": [],
                "error": "本地证券名录读取失败（stock_industry），稍后重试"}

    # ★ 2026-12-20 方案 B：本地候选池（行业/关键词 + 名录反查新闻点名公司）喂进 prompt。
    #   实测两轮：只给候选池会丢事件当事方+引入地域噪声 ⇒ 必须带 `_POOL_RULES` 三条。
    pool = _candidate_pool(summary, uni)
    system = _SYSTEM_PROMPT + (("\n\n" + _POOL_RULES) if pool else "")
    user = f"日期：{d}\n当日主线归纳：\n{summary}" + _pool_user_text(pool)
    # ★ 2026-12-20：免费站 lite 模型偶发输出不合法 JSON（实测回填 5 天挂 2 天：
    #   "Expecting ',' delimiter"）⇒ 解析失败时重试 1 次（带纠错提示），仍失败才放弃。
    text = ""
    payload = None
    raw_themes = None
    for attempt in (1, 2):
        try:
            from app.flash import llm
            _u = user if attempt == 1 else (
                user + "\n\n上一次输出不是合法 JSON。请务必只输出一个合法 JSON 对象，"
                       "不要任何其他文字，字符串内不要使用未转义的引号或换行。")
            text = llm.call_llm(system, _u, temperature=0.2,
                                json_mode=True, tier="slow")
        except Exception as e:
            return {"ok": False, "date": d, "themes": [],
                    "error": f"LLM 调用失败: {str(e)[:80]}"}
        if not text:
            return {"ok": False, "date": d, "themes": [], "error": "LLM 返回空（可能限流）"}
        payload = _parse_json(text)
        if isinstance(payload, dict):
            raw_themes = payload.get("themes")
        elif isinstance(payload, list):
            raw_themes = payload
        if isinstance(raw_themes, list):
            break
        print(f"[jin10_map] {d} llm output not json (attempt {attempt}), retrying")
    if not isinstance(raw_themes, list):
        return {"ok": False, "date": d, "themes": [],
                "error": "LLM 返回无法解析为 themes 数组", "raw": str(text)[:300]}
    themes, dropped = validate_themes(raw_themes, uni, name_map)
    if not themes:
        return {"ok": False, "date": d, "themes": [], "dropped": len(dropped),
                "error": "映射为空（股票代码全部校验失败或输出格式不符）"}
    n_stocks = _count_stocks(themes)
    try:
        db.execute(
            f"INSERT INTO {_TABLE} (date, summary, themes_json, n_themes, n_stocks, "
            f"dropped, raw, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
            f"ON CONFLICT (date) DO UPDATE SET summary=EXCLUDED.summary, "
            f"themes_json=EXCLUDED.themes_json, n_themes=EXCLUDED.n_themes, "
            f"n_stocks=EXCLUDED.n_stocks, dropped=EXCLUDED.dropped, "
            f"raw=EXCLUDED.raw, created_at=EXCLUDED.created_at",
            (d, summary[:4000], json.dumps(themes, ensure_ascii=False),
             len(themes), n_stocks, len(dropped), str(text)[:12000], _now()))
    except Exception as e:
        print(f"[jin10_map] save failed: {str(e)[:80]}")
        return {"ok": False, "date": d, "themes": themes,
                "error": f"保存失败: {str(e)[:70]}"}
    return {"ok": True, "date": d, "themes": themes, "n_themes": len(themes),
            "n_stocks": n_stocks, "dropped": len(dropped), "cached": False,
            "disclaimer": _DISCLAIMER}


def missing_days(limit: int = 2) -> List[str]:
    """最近「已有 AI 主线归纳（`summary:<date>`）但还没有个股映射」的日期（降序）。

    用途：日批自愈补跑 —— LLM 失败（JSON 不合法）或 DB 抖动漏掉的那天，
    下次日批自动补上（最多 `limit` 个，避免一次烧太多 LLM）。
    ⚠️ 只统计 summary 已存在的日期：没有解读的日子不该在这里补映射。
    """
    _ensure()
    try:
        rows = db.fetch(
            "SELECT key FROM jin10_tidy_meta WHERE key LIKE %s ORDER BY key DESC",
            ("summary:%",)) or []
    except Exception as e:
        print(f"[jin10_map] missing_days read failed: {str(e)[:70]}")
        return []
    try:
        have = {str(r.get("date") or "")[:10]
                for r in (db.fetch(f"SELECT date FROM {_TABLE}") or [])}
    except Exception as e:
        print(f"[jin10_map] missing_days maps failed: {str(e)[:70]}")
        return []
    out: List[str] = []
    for r in rows:
        d = str(r.get("key") or "").split(":", 1)[-1][:10]
        if not d or d in have or d in out:
            continue
        out.append(d)
        if len(out) >= max(1, int(limit or 2)):
            break
    return out


def load(day: str = None) -> Dict:
    """读取某日的个股映射；指定日无数据时回退到 `date <= 请求日` 的最近一天并标 fallback。"""
    _ensure()
    requested = str(day)[:10] if day else ""
    d = requested
    fallback = False
    row = None
    try:
        if d:
            row = db.fetch_one(f"SELECT * FROM {_TABLE} WHERE date=%s", (d,))
            if not row:
                r = db.fetch_one(
                    f"SELECT date FROM {_TABLE} WHERE date <= %s "
                    f"ORDER BY date DESC LIMIT 1", (d,))
                latest = str((r or {}).get("date") or "")[:10]
                if latest and latest != d:
                    row = db.fetch_one(f"SELECT * FROM {_TABLE} WHERE date=%s", (latest,))
                    if row:
                        fallback, d = True, latest
        else:
            row = db.fetch_one(f"SELECT * FROM {_TABLE} ORDER BY date DESC LIMIT 1")
            d = str((row or {}).get("date") or "")
    except Exception as e:
        return {"date": d, "requested_date": requested, "themes": [], "n_themes": 0,
                "n_stocks": 0, "note": f"读取失败: {str(e)[:80]}"}
    if not row:
        return {"date": requested, "requested_date": requested, "fallback": False,
                "themes": [], "n_themes": 0, "n_stocks": 0,
                "note": "尚无个股映射（日批每日自动生成，或点「生成个股映射」）"}
    themes = _load_themes(row)
    n = _count_stocks(themes)
    note = "AI 主题→个股映射（观察器素材，非投资建议）。"
    if fallback:
        note = f"请求日 {requested} 没有映射，此处显示 {d} 的结果。" + note
    return {"date": d, "requested_date": requested, "fallback": fallback,
            "themes": themes, "n_themes": len(themes),
            "n_stocks": int(row.get("n_stocks") or n),
            "dropped": int(row.get("dropped") or 0),
            "disclaimer": _DISCLAIMER, "note": note}


# ══════════════════════════════════════════════════════════════════════════
#  跟踪个股走势统计（观察器素材；描述性，不做显著性检验、不进决策链）
# ══════════════════════════════════════════════════════════════════════════
_HOLDS = (0, 1, 3, 5, 10)   # 0 = 映射当日 open→close；N = 映射日之后第 N 个交易日收盘
_MAX_TRACK_CODES = 400      # 单次统计最多取多少只不同股票（防一次查询撑爆 pooler）
_STATS_DISCLAIMER = ("描述性统计：基准 = 映射日开盘价（09:10 处理、开盘前可知），"
                     "未扣交易成本、无显著性检验；业务相关性由 AI 判断、未经核实。非投资建议。")


def _f(v) -> Optional[float]:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _calendar(start: str, end: str) -> List[str]:
    """交易日序列（用 sh000001 日线做日历，与 `pick_signals` 同口径）。"""
    try:
        rows = db.fetch(
            "SELECT DISTINCT date FROM backtest_prices WHERE code=%s "
            "AND date>=%s AND date<=%s ORDER BY date", ("sh000001", start, end)) or []
    except Exception as e:
        print(f"[jin10_map] calendar query failed: {str(e)[:70]}")
        return []
    return [str(r.get("date") or "")[:10] for r in rows if r.get("date")]


def _price_bundle(codes: List[str], start: str, end: str) -> Dict[str, Dict[str, Dict]]:
    """一次性取多只票的日线：`{code: {date: {open, close}}}`。"""
    uniq = list(dict.fromkeys(str(c) for c in codes if c))[:_MAX_TRACK_CODES]
    if not uniq:
        return {}
    ph = ",".join(["%s"] * len(uniq))
    try:
        rows = db.fetch(
            f"SELECT code, date, open, close FROM backtest_prices "
            f"WHERE code IN ({ph}) AND date>=%s AND date<=%s ORDER BY date",
            tuple(uniq) + (start, end)) or []
    except Exception as e:
        print(f"[jin10_map] price query failed: {str(e)[:70]}")
        return {}
    out: Dict[str, Dict[str, Dict]] = {}
    for r in rows:
        c, d = str(r.get("code") or ""), str(r.get("date") or "")[:10]
        if not c or not d:
            continue
        out.setdefault(c, {})[d] = {"open": _f(r.get("open")), "close": _f(r.get("close"))}
    return out


def _flat_stocks(maps: List[Dict]) -> List[Dict]:
    """把按日的 themes_json 拍平成个股记录（带日期/主线/分组）。"""
    out: List[Dict] = []
    for m in maps:
        d = str(m.get("date") or "")[:10]
        for th in (m.get("themes") or []):
            for g in (th.get("groups") or []):
                for s in (g.get("stocks") or []):
                    out.append({
                        "date": d, "theme": str(th.get("title") or ""),
                        "group": str(g.get("name") or ""),
                        "code": str(s.get("code") or ""), "name": str(s.get("name") or ""),
                        "note": str(s.get("note") or ""),
                        "industry": str(s.get("industry") or ""),
                    })
    return out


def _ret_of(code: str, day: str, prices: Dict, cal: List[str]) -> Dict:
    """单只票的基准价、各持有期收益与近端收盘序列。"""
    out: Dict = {"base": None, "base_date": None, "returns": {}, "series": []}
    pq = prices.get(code) or {}
    if not pq or not cal:
        return out
    idx = None
    if day in cal:
        idx = cal.index(day)
    else:
        for i, d in enumerate(cal):
            if d > day:
                idx = i
                break
    if idx is None:
        return out
    base_date = cal[idx]
    base = (pq.get(base_date) or {}).get("open")
    if not base:
        return out
    out["base"], out["base_date"] = round(base, 3), base_date
    for n in _HOLDS:
        j = idx + n
        if j >= len(cal):
            continue
        d = cal[j]
        c = (pq.get(d) or {}).get("close") if d else None
        if c:
            out["returns"][str(n)] = round((c / base - 1) * 100, 2)
    for j in range(max(0, idx - 5), min(len(cal), idx + 11)):
        d = cal[j]
        c = (pq.get(d) or {}).get("close")
        if c:
            out["series"].append({"date": d, "close": round(c, 3),
                                  "pct": round((c / base - 1) * 100, 2)})
    return out


def _agg(vals: List[float]) -> Dict:
    vals = [v for v in vals if v is not None]
    n = len(vals)
    if not n:
        return {"n": 0, "mean": None, "median": None, "win_pct": None,
                "best": None, "worst": None}
    sv = sorted(vals)
    return {"n": n, "mean": round(sum(vals) / n, 2),
            "median": round(sv[n // 2], 2),
            "win_pct": round(sum(1 for v in vals if v > 0) / n * 100, 1),
            "best": round(sv[-1], 2), "worst": round(sv[0], 2)}


def _track(stocks: List[Dict], start: str, end: str) -> Tuple[List[Dict], List[str]]:
    cal = _calendar(start, end)
    prices = _price_bundle([s["code"] for s in stocks], start, end)
    out = []
    for s in stocks:
        r = _ret_of(s["code"], s["date"], prices, cal)
        out.append(dict(s, base=r["base"], base_date=r["base_date"],
                        returns=r["returns"], series=r["series"]))
    return out, cal


def stats(days: int = 30) -> Dict:
    """近 N 个自然日映射个股的走势统计（总体 / 分主线 / 分日 / 最好最差）。"""
    _ensure()
    n_days = max(1, min(int(days or 30), 365))
    bj = datetime.now(timezone(timedelta(hours=8)))
    since = (bj - timedelta(days=n_days)).strftime("%Y-%m-%d")
    empty = {"ok": True, "days": n_days, "as_of": "", "overall": {}, "by_theme": [],
             "by_date": [], "top": [], "bottom": [], "n_stocks": 0,
             "disclaimer": _STATS_DISCLAIMER}
    try:
        rows = db.fetch(
            f"SELECT date, themes_json FROM {_TABLE} WHERE date>=%s ORDER BY date DESC",
            (since,)) or []
    except Exception as e:
        return dict(empty, ok=False, error=f"读取映射失败: {str(e)[:70]}")
    maps = [{"date": str(r.get("date") or "")[:10], "themes": _load_themes(r)} for r in rows]
    stocks = _flat_stocks(maps)
    if not stocks:
        return empty
    dates = [m["date"] for m in maps if m["date"]]
    try:
        end = (datetime.strptime(max(dates), "%Y-%m-%d") + timedelta(days=45)).strftime("%Y-%m-%d")
    except ValueError:
        end = since
    tracked, cal = _track(stocks, since, end)
    overall = {f"t{n}": _agg([x["returns"].get(str(n)) for x in tracked]) for n in _HOLDS}
    themes = list(dict.fromkeys(x["theme"] for x in tracked if x["theme"]))
    by_theme = []
    for th in themes:
        sub = [x for x in tracked if x["theme"] == th]
        by_theme.append({"theme": th, "n_stocks": len(sub),
                         **{f"t{n}": _agg([x["returns"].get(str(n)) for x in sub])
                            for n in (1, 3, 5)}})
    by_date = []
    for d in sorted(set(x["date"] for x in tracked), reverse=True):
        sub = [x for x in tracked if x["date"] == d]
        by_date.append({"date": d, "n_stocks": len(sub),
                        **{f"t{n}": _agg([x["returns"].get(str(n)) for x in sub])
                           for n in (0, 1, 3)}})
    ranked = [x for x in tracked if x["returns"].get("1") is not None]
    top = sorted(ranked, key=lambda x: -x["returns"]["1"])[:10]
    bottom = sorted(ranked, key=lambda x: x["returns"]["1"])[:10]
    return {"ok": True, "days": n_days, "as_of": max(cal) if cal else "",
            "overall": overall, "by_theme": by_theme, "by_date": by_date,
            "top": top, "bottom": bottom, "n_stocks": len(tracked),
            "disclaimer": _STATS_DISCLAIMER}


def detail(day: str = None) -> Dict:
    """某日的「AI 解读 + 映射明细 + 个股走势统计」（历史回放用）。"""
    m = load(day)
    d = str(m.get("date") or "")[:10]
    if not d:
        return dict(m, ok=False, summary="", tracked=[], stats={}, as_of="",
                    disclaimer=_STATS_DISCLAIMER)
    summary = ""
    try:
        from app import jin10_tidy as jt
        summary = str((jt.load(d) or {}).get("summary") or "")
    except Exception as e:
        print(f"[jin10_map] detail summary failed: {str(e)[:60]}")
    stocks = _flat_stocks([{"date": d, "themes": m.get("themes") or []}])
    try:
        start = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=40)).strftime("%Y-%m-%d")
        end = (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=45)).strftime("%Y-%m-%d")
    except ValueError:
        start, end = d, d
    tracked, cal = _track(stocks, start, end)
    agg = {f"t{n}": _agg([x["returns"].get(str(n)) for x in tracked]) for n in _HOLDS}
    return dict(m, ok=True, summary=summary, tracked=tracked, stats=agg,
                as_of=max(cal) if cal else "", disclaimer=_STATS_DISCLAIMER)
