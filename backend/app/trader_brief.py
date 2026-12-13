"""
================================================================================
【文件作用】交易员决策简报（PLAN_TRADER_WORKFLOW.md Phase 1）
================================================================================

核心思想：以资深交易员的视角，按一天的时间线（盘前/盘中/盘后）聚合系统已有
数据（矛盾/主线/主力/持仓/候选信号），由 LLM 生成三段式决策简报：
「该关注 / 该做 / 该防」——每条判断必须引用具体数据出处。

原则（见 PLAN_TRADER_WORKFLOW.md，v2 采纳两份外部评审）：
  1. 只聚合已有表的数据，不为简报新建采集任务
  2. AI 出观点，数据给出处（引用校验器对 6 位代码做成员检查，未命中标「待核实」）
  3. LLM 不可用/失败 → 规则骨架简报，绝不用 LLM 常识补写
  4. 「该做」段 = 确定性规则引擎渲染（LLM 永不发明动作），每条带 rule_id
  5. 形态定死：每段 ≤3 条 + 严重度排序；边界：简报=面向动作，日报=面向复盘

调度：Phase 1 先做 API 按需生成（前端加载时触发/手动刷新），
      企微推送（仅盘前 9:10 一次；19:35 不推——与 19:30 日报去重）列入收尾。
================================================================================
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from app.database import db
from app.flash.llm import call_llm, llm_blocked_reason
from app.flash.rules import beijing_now

_BJ = timezone(timedelta(hours=8))

PHASES = {
    "premarket": (0, 570),      # 00:00-09:30
    "intraday": (570, 900),     # 09:30-15:00
    "postmarket": (900, 1440),  # 15:00-24:00
}


MAX_ITEMS_PER_SECTION = 3

# ★ 2026-09-13 P1-6：盘前固定展示「两融 5 日净变化 + 情绪温度计」。
#   两融 2.64 万亿历史高位仍在净增是磨底市常态；**转净减（≤ 该阈值）→
#   触发 sentiment_vs_margin severe（情绪热但杠杆资金撤 → 拉高出货结构）**，
#   是磨底市最关键的变盘领先指标。阈值可配（亿元）。
MARGIN_DRAIN_ALERT = float(os.environ.get("MARGIN_DRAIN_ALERT_YI", "-200") or -200)


def mark_pushed(day: str, phase: str) -> None:
    """标记某日简报已推送（日批补推去重用；失败静默）。"""
    try:
        db.execute("UPDATE trader_briefs SET pushed_at=%s WHERE date=%s AND phase=%s",
                   (beijing_now().isoformat(timespec="seconds"),
                    str(day)[:10], phase))
    except Exception as e:
        print(f"[trader_brief] 标记推送失败: {str(e)[:80]}")


def current_phase() -> str:
    now = beijing_now()
    t = now.hour * 60 + now.minute
    for phase, (lo, hi) in PHASES.items():
        if lo <= t < hi:
            return phase
    return "postmarket"


def init_trader_brief_table():
    db.execute("""
        CREATE TABLE IF NOT EXISTS trader_briefs (
            date TEXT NOT NULL,
            phase TEXT NOT NULL,
            markdown TEXT NOT NULL,
            data_json TEXT,
            pushed_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(date, phase)
        )
    """)
    # ★ 2026-10-23：补列（老表没有 pushed_at）——用于区分"已生成"与"已推送"：
    #   用户在日批前打开页面按需生成时，日批会命中缓存 ⇒ 原先**永远不会推送**。
    try:
        db.execute("ALTER TABLE trader_briefs ADD COLUMN pushed_at TEXT")
    except Exception:
        pass


init_trader_brief_table()


# ================================================================
#  数据聚合（只读已有表）
# ================================================================

def collect_brief_data(phase: str, date: str = None) -> dict:
    """按 phase 聚合决策简报的输入数据（全部来自已有表，缺失静默降级）。

    ★ 2026-09-25（用户批准修 P0）：`date` = **本轮要处理的交易日**，日批补跑时必须传。
      【为什么】日批语义是"处理最近一个**已完成**交易日"，但它可能在跨午夜（或休市日）
      才跑到 ⇒ 若这里用 `beijing_now()`，`data["date"]` 会标成"今天/周六"，
      而数据全部来自上一交易日 ⇒ **简报自我描述错误**（"数据窗口 09-26"却写着 09-25 的事）。
      ⚠️ 本字段只作**标记**：下游取数一律 `MAX(...)` / `ORDER BY DESC` 取最新
        （见 5)/6) 的查询）⇒ **传参不改变取数结果，只修正日期标注**。
      ★ 泛化：凡"以日期为键"的函数，被批处理调用时都要能**接收外部日期**，
        不能自己 `now()` —— 否则跨午夜补跑必然写错日期（本项目已踩过多次）。
    """
    today = date or beijing_now().strftime("%Y-%m-%d")
    data = {"date": today, "phase": phase}

    # 1) 市场状态
    try:
        r = db.fetch_one("SELECT date, state, weights_json FROM market_regime_history "
                         "ORDER BY date DESC LIMIT 1")
        if r:
            data["regime"] = {"date": r["date"], "state": r["state"]}
    except Exception:
        pass

    # 2) 矛盾（最近 2 日未解决 + 最近 3 条）
    try:
        unresolved = db.fetch(
            "SELECT date, level, type, title, severity FROM contradictions "
            "WHERE resolved = 0 ORDER BY date DESC LIMIT 6")
        if unresolved:
            data["contradictions"] = [
                {k: x[k] for k in ("date", "level", "type", "title", "severity")}
                for x in unresolved]
    except Exception:
        pass

    # 3) 主线榜（最近窗口的达标行业 + 趋势）
    try:
        from app.mainline import get_mainline_summary
        s = get_mainline_summary(12)
        if s.get("ok"):
            data["mainlines"] = [
                {"industry": m["industry"], "trend": m["trend"],
                 "recent": m["recent"], "latest_count": m["latest_count"]}
                for m in s["mainlines"][:5]]
            data["switches"] = s.get("switches", [])
    except Exception:
        pass

    # 4) 候选信号（最新快照 Top10，含主力标签）
    try:
        latest = db.fetch_one("SELECT MAX(rank_date) AS d FROM ranking_history")
        d = (latest or {}).get("d")
        if d:
            data["candidates_date"] = d
            data["candidates"] = [
                {k: x[k] for k in ("rank_pos", "code", "name", "total_score",
                                   "signal", "mainforce_signal")}
                for x in db.fetch(
                    "SELECT rank_pos, code, name, total_score, signal, mainforce_signal "
                    "FROM ranking_history WHERE rank_date = %s "
                    "ORDER BY rank_pos LIMIT 10", (d,))]
    except Exception:
        pass

    # 5) 模拟盘持仓（pending 待确认 + holding 在持）
    try:
        holdings = db.fetch(
            "SELECT code, name, strategy_name, signal_date, status, entry_price, "
            "fill_price FROM paper_positions "
            "WHERE status IN ('pending','holding') ORDER BY signal_date DESC LIMIT 15")
        if holdings:
            data["positions"] = [
                {k: x[k] for k in ("code", "name", "strategy_name", "signal_date",
                                   "status", "entry_price", "fill_price")}
                for x in holdings]
    except Exception:
        pass

    # 6) 战法信号（最新一日各战法计数）
    try:
        data["strategy_counts"] = [
            {k: x[k] for k in ("strategy_name", "scan_date", "count")}
            for x in db.fetch(
                "SELECT strategy_name, scan_date, count FROM strategy_results "
                "WHERE scan_date >= %s ORDER BY scan_date DESC LIMIT 8",
                ((datetime.now(_BJ) - timedelta(days=2)).strftime("%Y-%m-%d"),))]
    except Exception:
        pass

    # 7) 持仓风险矩阵（确定性聚合，2026-09-10 自 Phase 2 前移）
    risks = []
    for p in data.get("positions") or []:
        try:
            r = db.fetch_one(
                "SELECT mainforce_signal FROM ranking_history "
                "WHERE code = %s ORDER BY rank_date DESC LIMIT 1", (p["code"],))
            if r and r.get("mainforce_signal") == "distribution":
                risks.append({"code": p["code"], "name": p["name"],
                              "kind": "mainforce_distribution",
                              "detail": "最新评级仍标记出货嫌疑",
                              "severity": "high"})
        except Exception:
            pass
    if risks:
        data["position_risks"] = risks

    # 8) ★ 确定性「该做」清单（规则引擎，LLM 永不发明动作；每条带 rule_id）
    actions = []

    def _add(rule_id, severity, text):
        actions.append({"rule_id": rule_id, "severity": severity, "text": text})

    for c in data.get("contradictions") or []:
        if c.get("severity") == "severe":
            hit = any(p["name"] and p["name"] in (c.get("title") or "")
                      for p in data.get("positions") or [])
            _add("R1", "high",
                f"检查持仓敞口：{c['title']}（{c['date']}）" + ("——命中持仓" if hit else ""))

    for c in data.get("candidates") or []:
        if "买入" in (c.get("signal") or "") and \
                c.get("mainforce_signal") == "distribution":
            _add("R2", "high", f"暂缓买入 {c['name']}({c['code']})：评分买入但主力标记出货（冲突）")

    if phase == "premarket":
        for p in data.get("positions") or []:
            if p.get("status") == "pending":
                _add("R4", "medium", f"9:35 关注确认：{p['name']}({p['code']}) "
                                    f"（{_strategy_cn(p.get('strategy_name'))}，信号日 {p['signal_date']}）")

    for r in risks:
        # ★★ 2026-09-25 修 bug：此处原写作 `add(...)`，但本作用域定义的是 `_add`（见上方 L177）
        #   ⇒ **只要 risks 非空就抛 NameError**（"有持仓被标记主力出货"时），
        #   而 `collect_brief_data` 被 `build_decision_card` 与盘前简报**共用** ⇒ 两者一起失败
        #   （决策卡显示"生成失败"）。⚠️ 平时不触发，正是因为持仓里没有出货标记 —— 典型的
        #   「只在特定数据条件下爆炸」的 bug，靠走查而非运行很难发现。
        _add("R5", "high", f"持仓 {r['name']}({r['code']})：{r['detail']}")

    sev_order = {"high": 0, "medium": 1, "low": 2}
    actions.sort(key=lambda a: sev_order.get(a["severity"], 3))
    data["actions"] = actions          # 全量落库（data_json），渲染时取前 3

    # 9) ★ 2026-09-13 P1-6：两融 5 日净变化 + 情绪温度计（**盘前固定展示**）。
    #    磨底市最关键的变盘领先指标：**转净减（≤ MARGIN_DRAIN_ALERT）→
    #    杠杆资金撤离，警惕拉高出货**。数据已在日报模板里，此处复用到盘前简报。
    #    ★ 仅在盘前采集：金十 mp-api 超时 20s，盘中/盘后简报不渲染这段，
    #      没必要为它们付出可能的等待成本（日报那边已有同样数据）。
    if phase == "premarket":
        try:
            from app.flash.margin_sentiment import (get_margin, margin_line,
                                                    sentiment_line)
            m_line, s_line = margin_line(), sentiment_line()
            if m_line or s_line:
                data["margin_sentiment"] = {"margin": m_line, "sentiment": s_line}
            mg = get_margin() or {}
            if mg.get("fund_bal_chg5") is not None:
                chg5 = float(mg["fund_bal_chg5"])
                data["margin_chg5"] = chg5
                if chg5 <= MARGIN_DRAIN_ALERT:
                    data["margin_alert"] = (
                        f"两融 5 日净减 {abs(chg5):.0f} 亿"
                        f"（≤{abs(MARGIN_DRAIN_ALERT):.0f}）——杠杆资金撤离，"
                        f"警惕拉高出货（sentiment_vs_margin severe 级）")
        except Exception as e:
            print(f"[trader_brief] 两融/情绪采集失败: {e}")

    return data


def _data_to_markdown(data: dict) -> str:
    """聚合数据 → LLM 输入 markdown（紧凑、带小节标题）。"""
    lines = [f"日期: {data.get('date')}  阶段: {data.get('phase')}"]
    if data.get("regime"):
        lines.append(f"市场状态: {data['regime']['state']}（{data['regime']['date']}）")
    if data.get("contradictions"):
        lines.append("未解决矛盾:")
        lines += [f"  - {_cons_tag(c)} {c['title']}（{c['date']}）"
                  for c in data["contradictions"]]
    if data.get("mainlines"):
        lines.append("行业主线（近12日扎堆Top50）:")
        lines += [f"  - {m['industry']}：近日均{m['recent']}只，趋势{m['trend']}，"
                  f"今日{m['latest_count']}只" for m in data["mainlines"]]
    if data.get("switches"):
        lines += [f"  风格切换: {w['industry']} {'流入' if w['action']=='in' else '退出'}"
                  f"（{w['from']}→{w['to']}只）" for w in data["switches"]]
    if data.get("candidates"):
        lines.append(f"评分候选（{data.get('candidates_date')} Top10）:")
        lines += [f"  - #{c['rank_pos']} {c['name']}({c['code']}) {c['total_score']}分 "
                  f"[{c['signal']}]" + (f" 主力:{c['mainforce_signal']}"
                                        if c.get("mainforce_signal") else "")
                  for c in data["candidates"]]
    if data.get("positions"):
        lines.append("模拟盘持仓/待确认:")
        lines += [f"  - {p['name']}({p['code']}) [{p['status']}] "
                  f"策略:{_strategy_cn(p.get('strategy_name'))} 信号日:{p['signal_date']}"
                  for p in data["positions"]]
    if data.get("strategy_counts"):
        lines.append("近2日战法信号数:")
        lines += [f"  - {_strategy_cn(s['strategy_name'])} {s['scan_date']}: {s['count']}只"
                  for s in data["strategy_counts"]]
    # ★ 2026-09-13 P1-6：两融 + 情绪温度计（喂给 LLM 判断"该防"段）
    ms = data.get("margin_sentiment") or {}
    if ms.get("margin") or ms.get("sentiment"):
        lines.append("两融与情绪（磨底市领先指标）:")
        if ms.get("margin"):
            lines.append(f"  - {ms['margin']}")
        if ms.get("sentiment"):
            lines.append(f"  - {ms['sentiment']}")
    if data.get("margin_alert"):
        lines.append(f"  ⚠️ 资金警示: {data['margin_alert']}")
    return "\n".join(lines)


_SYSTEM_PROMPT = (
    "你是一位严谨的A股短线交易员，管理一个模拟盘组合。"
    "只依据用户给出的数据做判断，禁止编造数据没有的信息；"
    "禁止给出任何操作建议（系统会单独渲染操作清单，你只负责观察与风险叙述）；"
    "禁止生成新的数字（引用数字时必须原样抄写输入中的数字）。"
    "输出为中文 markdown，结构固定（顺序不要变）：\n"
    "★ **第一行必须且只能是** `**结论**：<一句话，≤40 字，今天最该关注或最该防的一件事>`"
    "（前端按此把它抽成「结论条」置顶；**缺了这一行，结论就不会被突出显示**）；\n"
    "## 该关注\n（当前最值得注意的 2-3 个信号，按重要性排序，每条点名股票名或矛盾标题）\n"
    "## 该防\n（风险 1-3 条：矛盾信号/主力流出/消息负面/持仓风险，每条点名涉及的股票）\n"
    "语气克制，不喊单，不给确定性承诺。"
)




# ★ 2026-09-25（工作台反馈）：简报不再裸奔英文标识——战法 key/矛盾层级与严重度
#   统一中文渲染（LLM 输入与降级骨架/企微推送三处同源受益）。
_LEVEL_CN = {"L1": "预期差", "L2": "行为背离", "L3": "信息断层"}
_SEVERITY_CN = {"severe": "严重", "warn": "警告", "info": "提示"}


def _strategy_cn(name_en) -> str:
    """战法英文 key → 中文名（注册表查不到时回退原值）。"""
    try:
        from app.strategies.base import get_strategy
        s = get_strategy(str(name_en or ""))
        if s is not None and getattr(s, "name", ""):
            return s.name
    except Exception:
        pass
    return str(name_en or "")


def _cons_tag(c) -> str:
    """矛盾条目 → '[信息断层·严重]' 式中文标签。"""
    lv = _LEVEL_CN.get(str(c.get("level") or ""), str(c.get("level") or ""))
    sv = _SEVERITY_CN.get(str(c.get("severity") or ""), str(c.get("severity") or ""))
    return f"[{lv}·{sv}]" if (lv or sv) else ""


def _render_actions_md(actions: list) -> str:
    """确定性「该做」段：规则引擎输出渲染，≤3 条，严重度排序。"""
    if not actions:
        return "无可执行建议，观望。"
    sev = {"high": "[高]", "medium": "[中]"}
    return "\n".join(f"- {sev.get(a['severity'], '')} {a['text']}"
                     for a in actions[:MAX_ITEMS_PER_SECTION])


def _render_funding_md(data: dict, phase: str) -> str:
    """★ 2026-09-13 P1-6：两融 5 日净变化 + 情绪温度计（**仅盘前**固定展示）。

    磨底市最关键的变盘领先指标：两融高位仍在净增是常态，**转净减（≤阈值）
    意味着杠杆资金撤离 → 拉高出货结构**（sentiment_vs_margin severe）。
    """
    if phase != "premarket":
        return ""
    ms = data.get("margin_sentiment") or {}
    if not (ms.get("margin") or ms.get("sentiment")):
        return ""
    out = ["## 资金与情绪"]
    if ms.get("margin"):
        out.append(f"- {ms['margin']}")
    if ms.get("sentiment"):
        out.append(f"- {ms['sentiment']}")
    if data.get("margin_alert"):
        out.append(f"- ⚠️ **{data['margin_alert']}**")
    return "\n".join(out) + "\n\n"


def _render_pbw_md(data: dict) -> str:
    """市场底确认清单（★ 2026-10-18，**确定性渲染、两阶段都展示**）。

    为什么不交给 LLM：清单是"打勾进度"，数字必须与库内一致；
    交给 LLM 叙述就等于把可核对的进度变成可能被改写的话术（项目既有红线）。
    """
    try:
        from app import policy_bottom_watch as _pbw
        day = str((data or {}).get("date") or "")[:10]
        body = _pbw.render_markdown(_pbw.load(day) if day else None)
        return (body + "\n\n") if body else ""
    except Exception as e:
        print(f"[trader_brief] 市场底清单渲染失败（不影响简报）: {e}")
        return ""


def _render_pattern_md(data: dict) -> str:
    """缩量启动形态候选（★ 2026-11-05，用户："同时把它挪进盘后简报里"）。

    【为什么同时要"独立推送"和"简报一行"】
      · 独立企微推送负责**当天就能看到**（`pattern_launch.push_scan`）；
      · 简报这一段负责**复盘归档**——简报是每天必读、且按日落库的那一份，
        翻旧简报时能查到"那天系统报过哪几只形态"。
      二者**同一数据源**（`pattern_scan_daily`），不重复计算、不重复推送。

    【红线】正文必须带"非买入信号"。本形态研究结论是
      「T+10 净超额 +1.80pp，但胜率 43~45%、中位收益为负、T+5 全负」，
      剥离声明就等于把它包装成选股信号（见 `pattern_launch` 模块头预登记声明）。

    ★ 确定性渲染、失败静默：观察器缺一天不能拖垮简报。
    """
    try:
        from app import pattern_launch as _pl
        day = str((data or {}).get("date") or "")[:10]
        d = _pl.load_scan(day) if day else {"items": []}
        items = d.get("items") or []
        if not items:
            return ""
        out = [f"## 缩量启动形态 · {day}（{len(items)} 只）",
               "> 候选清单，**非买入信号**（研究：T+10 净超额 +1.80pp，"
               "但胜率 43~45%、T+5 全负 ⇒ 正边际但不赚钱）。"]
        for it in items:
            # 数据源偶发带空格（"新 希 望"）⇒ 渲染前清掉
            _nm = str(it.get("name") or "").replace(" ", "")
            seg = [f"`{it.get('code')}` {_nm}".strip()]
            if it.get("board"):
                seg.append(str(it["board"]))
            seg.append(f"启动 {it.get('launch_pct')}%")
            seg.append(f"缩量 {it.get('vol_ratio')}")
            out.append("- " + " ｜ ".join(seg))
        return "\n".join(out) + "\n\n"
    except Exception as e:
        print(f"[trader_brief] 形态候选渲染失败（不影响简报）: {e}")
        return ""


def _fallback_skeleton(data: dict, reason: str) -> str:
    """LLM 不可用/失败时的规则骨架简报（绝不用 LLM 常识补写）。"""
    lines = [f"> AI 暂不可用（{reason}），以下为规则版简报（仅确定性内容）", ""]
    lines.append("## 该关注")
    cons = (data.get("contradictions") or [])[:MAX_ITEMS_PER_SECTION]
    lines += [f"- {_cons_tag(c)} {c['title']}（{c['date']}）"
              for c in cons] or ["- 无未解决矛盾"]
    ml = (data.get("mainlines") or [])[:MAX_ITEMS_PER_SECTION]
    if ml:
        lines.append("- 主线：" + "、".join(
            f"{m['industry']}({m['trend']})" for m in ml))
    return "\n".join(lines)


def _validate_refs(markdown: str, data: dict) -> str:
    """引用校验：叙述中的 6 位代码必须是数据内实体，未命中标「(待核实)」。"""
    known = set()
    for c in data.get("candidates") or []:
        known.add(c["code"])
    for p in data.get("positions") or []:
        known.add(p["code"])

    def _check(m):
        token = m.group(0)
        return token if token in known else f"{token}(待核实)"

    return re.sub(r"\b\d{6}\b", _check, markdown)



def generate_trader_brief(phase: str = None, force: bool = False,
                          reuse_data: bool = False, date: str = None) -> dict:
    """生成（或读取当日已生成的）决策简报。返回 {ok, phase, markdown, data}。

    ★ 2026-09-24 新增 `reuse_data`：**重试时复用已落库的采集结果**（`data_json`），
      不重新采集 —— 采集含金十 mp-api（超时 20s）/两融等慢接口，盘前窗口内重复采集
      既慢又无意义；而 10 分钟内盘前输入（昨收 + 今日事件）基本不变。
      这正是「失败后把内容存起来、等十分钟再触发」里的"内容"。
      ⚠️ 配 `force=True` 使用（否则 `force=False` 会直接返回表里那条**降级**记录，
         根本不会重新调用 LLM —— 这是重试路径必须注意的组合）。

    ★★ 2026-09-25（用户批准修 P0）：新增 `date` = **本轮要处理的交易日**（`YYYY-MM-DD`）。
      【为什么必须加】`today` 是幂等键 + 落库主键，而它原先**硬编码 `beijing_now()`**
      ⇒ 日批跨午夜补跑（周六 00:30 跑周五的批）时会：
        · 于 `is_trading_day` 判断处被跳过（旧日批逻辑）⇒ **周五盘后简报永远补不出来**；
        · 即使放行，也会往 `trader_briefs` 写一条**日期=周六**的错行。
      ⇒ 根治 = 让日期**由调用方传入**（日批传 `_batch_trading_day()`）。
      ⚠️ 不传时行为与原来完全一致（默认 `beijing_now()`）⇒ **纯新增参数，零回归**。
      （落库是 `ON CONFLICT (date, phase) DO UPDATE` ⇒ 补跑写历史日期安全、幂等。）
    """
    init_trader_brief_table()
    phase = phase or current_phase()
    today = date or beijing_now().strftime("%Y-%m-%d")

    if not force:
        row = db.fetch_one("SELECT markdown, data_json FROM trader_briefs "
                           "WHERE date=%s AND phase=%s", (today, phase))
        if row:
            # ★★ 2026-10-23（用户实测："数据窗口 10-22，点重新生成才是 23 日"）：
            #   用户在日批**跑到 score_snapshot 之前**打开页面 ⇒ 按需生成出一份
            #   "日期=今日、候选=昨日"的早产简报并落库；日批 task_trader_brief 随后
            #   `cached`（1s 命中）⇒ 官方简报永远不会生成、也不会推送。
            #   修法：缓存里 data_window < today ⇒ 视为**过期**，不当作已完成。
            stale = False
            _cd = ""
            try:
                _d = json.loads(row.get("data_json") or "{}")
                _cd = str(_d.get("candidates_date") or "")
                stale = bool(phase == "postmarket" and _cd and _cd < today)
            except Exception:
                pass
            if stale:
                print(f"[trader_brief] {today}/{phase} 缓存数据窗口 {_cd} < {today}"
                      f" ⇒ 视为过期，重新生成")
            else:
                return {"ok": True, "date": today, "phase": phase,
                        "markdown": row["markdown"], "cached": True}

    blocked = llm_blocked_reason()
    if reuse_data:
        # ★ 2026-09-24：重试复用已存采集结果（见函数 docstring）。取不到则退化为重新采集。
        data = None
        try:
            row = db.fetch_one("SELECT data_json FROM trader_briefs "
                               "WHERE date=%s AND phase=%s", (today, phase))
            if row and row.get("data_json"):
                data = json.loads(row["data_json"])
        except Exception:
            data = None
        if not isinstance(data, dict) or not data:
            data = collect_brief_data(phase, date=today)
    else:
        data = collect_brief_data(phase, date=today)

    # ★★ 2026-10-23：盘后简报必须等到**当日**评分快照。否则会出现
    #   "日期=今日、数据窗口=昨日"的错位（用户实测），且会污染幂等键。
    _cd = str((data or {}).get("candidates_date") or "")
    if phase == "postmarket" and not force and (not _cd or _cd < today):
        reason = f"评分候选未就绪（candidates_date={_cd or '空'} < {today}）"
        print(f"[trader_brief] {reason} ⇒ 不生成、不落库（避免早产简报）")
        return {"ok": False, "date": today, "phase": phase,
                "premature": True, "reason": reason, "cached": False,
                "markdown": (f"> 数据未就绪：{reason}\n"
                             f"> 日批 `score_snapshot` 完成后会自动生成盘后简报。")}

    actions_md = _render_actions_md(data.get("actions") or [])
    degraded = None
    if blocked:
        narrative = _fallback_skeleton(data, blocked)
        degraded = blocked
    else:
        # ★ 2026-09-13：盘前 9:10 窗口时间敏感 → tier="fast"（LLM_TIMEOUT_FAST 短超时，
        #   免费站思考关闭；慢了立刻降级主力站）；盘后/周报走默认 slow
        narrative = call_llm(_SYSTEM_PROMPT, _data_to_markdown(data), temperature=0.3,
                             tier="fast" if phase == "premarket" else "slow")
        if not narrative:
            # ★ 2026-09-11：原来只说「空响应」，无从判断是模型把 token 全花在思考上、
            #   还是鉴权/网络异常（旧版 call_llm 三种失败都返回空串）。
            #   现在把 call_llm 记录的最近失败原因带出来，前端/日志直接可定位。
            err = ""
            try:
                from app.flash.llm import last_llm_error, LLM_MODEL
                err = last_llm_error() or f"model={LLM_MODEL}"
            except Exception:
                pass
            narrative = _fallback_skeleton(data, f"LLM 调用失败（空响应：{err}）")
            degraded = "llm_empty"

    narrative = _validate_refs(narrative, data)
    funding_md = _render_funding_md(data, phase)   # ★ P1-6：盘前固定展示两融+情绪
    pbw_md = _render_pbw_md(data)                  # ★ 2026-10-18：市场底确认清单（观察器）
    pattern_md = _render_pattern_md(data)          # ★ 2026-11-05：缩量启动形态（与企微推送同源）
    md = (f"{narrative}\n\n## 该做\n{actions_md}\n\n{funding_md}{pbw_md}{pattern_md}"
          f"> 数据窗口：{data.get('candidates_date', today)}")

    data_json = json.dumps(data, ensure_ascii=False)
    db.execute("INSERT INTO trader_briefs (date, phase, markdown, data_json, pushed_at) "
               "VALUES (%s, %s, %s, %s, NULL) ON CONFLICT (date, phase) "
               "DO UPDATE SET markdown=EXCLUDED.markdown, "
               "data_json=EXCLUDED.data_json, created_at=CURRENT_TIMESTAMP, "
               "pushed_at=NULL",
               (today, phase, md, data_json))
    print(f"[trader_brief] {today}/{phase} 简报已生成"
          + (f"（降级: {degraded}）" if degraded else ""))
    items = (data.get("actions") or [])[:MAX_ITEMS_PER_SECTION]
    return {"ok": True, "date": today, "phase": phase, "markdown": md,
            "items": items, "degraded": degraded}


# ══════════════════════════════════════════════════════════════════════════
#  工作台·今日决策卡（2026-09-25 交易方法论 P1，规则引擎确定性输出，无 LLM）
#  回答四问：今日做不做 / 做什么 / 做多少 / 错了怎么办 + 持仓风险扫描
#  只读：不写库、不发推送；数据全部来自 collect_brief_data + 宏观快照 + 情绪快照
# ══════════════════════════════════════════════════════════════════════════

# ★ 2026-09-25：持仓「预案」动作等级（前端按此配色）。
#   用户反馈："持仓联动（目前最弱）——持仓 1 只工行、风险 0、机会 0；盘前应对持仓自动扫描…
#   1 只低波银行在 28.1 分环境下其实是合理的，**这个结论应该由系统说出来**。"
# 市况中文**短**名（用于「不加仓（市况 防御 禁买）」这类行内文案；
# 长版 `_REGIME_CN_SHORT` 带括号解释，放这里会把一行撑成两行）
_REGIME_CN = {"offensive": "进攻", "neutral": "震荡",
              "neutral_bearish": "震荡偏空", "defensive": "防御"}

PLAN_ACT = "act"          # 有风险提示 ⇒ 今天优先处理
PLAN_EXIT = "exit"        # 档位为 0 且**个股自身**不满足 ⇒ 不加仓（不再等于"择机清"，见下）
PLAN_PROTECT = "protect"  # 浮盈较高 ⇒ 保护利润
PLAN_HOLD = "hold"        # 其余 ⇒ 持有观察


def _position_plan(pnl, alerts, suggested_pct, position_label, fit=None,
                   conditions=None, regime=""):
    """把「持仓现状 + 买入档位 + 环境匹配」合成一句 **今天怎么处理它**。

    ★★ 2026-09-25 语义修正（用户反馈："持仓预案一棍子打死…应该根据市场情况决定"）★
    【原问题（实测）】旧逻辑 `suggested_pct == 0 ⇒ 不持有/择机清` 把**买入闸门**当成了
      **持仓处置结论**。而 `trade_gate.evaluate` 的 A/B/C 三条件**全是买入资格**
      （A 主力根据 / B 不追高 / C 市况允许），其中 **C✗（defensive 等禁买状态）会把档位
      压成 0** ⇒ 市况一转防御，**所有持仓**都被判"择机清"。实测：工行 +17.15%、
      中国海油 -0.61% 全部落到这条。更矛盾的是工行的理由 `B✗ 追高（获利盘 97%）`
      —— 那是"**别再追**"的依据，与"该卖出"正交（浮盈 17% 的票因为"涨太多"被判清仓）。
      "禁止**买**"与"必须**卖**"是两个方向相反的决策，不能共用一个字段。
    【修正后的分工】本函数只做**翻译**，不自造结论：
      · **能不能加仓** = `trade_gate`（A/B/C）⇒ 本函数据此只说"**不加仓**"及其**成因**
        （缺主力根据 / 筹码拥挤 / 市况禁买），并明确"**不加仓 ≠ 卖出**"。
      · **要不要减/清** = `portfolio_radar.alerts`（既有阈值：-8%/-12% 止损、冲高回落、
        主力出货…）⇒ **只有 `level=risk` 的 alert 才输出"处理"类动作**（有阈值依据）。
    ⚠️ 刻意**不新增**"档位 0 + 浮亏 ⇒ 减仓"这类判据：无回测依据（C1 解禁事件的教训：
      不造未经检验的闸门），且我们不知道用户成本结构与总资产占比 —— 宁缺勿编。
    ⚠️ 另外修掉一处**短路**：`浮盈 ≥20% 保护利润` 原排在档位判断**之后** ⇒ 永远轮不到
      （实测工行 +17.15% 已接近该阈值却被判清仓）。现提到档位判断之前。

    ★ 设计取舍（不变）：**确定性规则、无 LLM**、**只给纪律提醒不给交易指令**
      （沿用 `coach/monitor.py::POSITION_NOTE` 的口径，别写"系统已自动卖出"这类话）。
    """
    # ① 持仓风险 —— 唯一能说"处理"的依据（持仓视角，与买入档位无关）
    # ★★ 2026-11-08（G4 融合 Step 3）：plan_level 改由 **coach severity** 推导——
    #   只认 alert/warn；radar 独有项（冲高回落/板块点名/浮盈提示）已降 severity="detail"，
    #   不再触发"处理"（与教练卡"唯一出口"定级同源，防两卡告警级别分叉）。
    #   旧 level=='risk' 判定保留为兜底（兼容无 severity 的历史/缓存结构）。
    sev = [a for a in (alerts or [])
           if (a or {}).get("severity") in ("alert", "warn")]
    if sev:
        return {"level": PLAN_ACT,
                "text": f"优先处理：{sev[0].get('text') or '有风险提示'}"}
    risks = [a for a in (alerts or []) if (a or {}).get("level") == "risk"
             and not (a or {}).get("severity")]
    if risks:
        return {"level": PLAN_ACT,
                "text": f"优先处理：{risks[0].get('text') or '有风险提示'}"}

    # ② 高浮盈保护（必须排在③之前，否则被 suggested_pct==0 短路）
    _p_hi = 20.0
    try:
        from app.coach.rules import load_config as _lc
        _p_hi = float((_lc() or {}).get("display", {}).get("profit_high_pct") or 20.0)
    except Exception:  # noqa: except_pass  读配置失败就用 20.0 默认值（上一行已赋值兜底）
        pass
    if pnl is not None and pnl >= _p_hi:
        return {"level": PLAN_PROTECT,
                "text": f"浮盈 {pnl:.1f}% ⇒ 考虑保护利润（上移止盈位或减半）"}

    cond = conditions or {}
    a_ok = bool(cond.get("A_mainforce"))
    b_ok = bool(cond.get("B_not_crowded"))
    c_ok = bool(cond.get("C_regime_ok"))

    # ③ 买入档位 0 ⇒ **只说"不加仓"**（本次修正的核心：措辞上彻底切断"⇒ 卖出"的暗示）
    if suggested_pct == 0:
        why = []
        if not a_ok:
            why.append("暂无主力吸筹根据")
        if not b_ok:
            why.append("筹码拥挤（不追高）")
        if not c_ok:
            why.append(f"市况 {_REGIME_CN.get(regime, regime or '未知')}禁买")
        why_txt = "＋".join(why) if why else (position_label or "档位为 0")
        # 个股自身是否满足（A/B 都满足 ⇒ 0 只可能是市况所致）⇒ 影响尾部提示的分量
        self_ok = a_ok and b_ok
        tail = ""
        if pnl is not None and pnl > 0:
            tail = (f"；浮盈 {pnl:.1f}%，按纪律上移止盈位"
                    + ("（个股加仓条件本已满足，只是市况不允许）" if self_ok else ""))
        elif pnl is not None:
            tail = "；持有观察（跌到止损线会有风险提示）"
        # ⚠️ 配色分级只认**明确的负面证据**：
        #   · `B✗`（筹码拥挤/追高＝已经大涨）是**反证** ⇒ exit（红，提示这只票有不利因素）
        #   · `A✗`（未识别吸筹区）只是**没有证据**（≠ 有反证）⇒ 中性 hold（灰）
        #   ★ 实测教训：两只持仓的 A 全为 False —— "吸筹区"本就是**罕见**的强信号；
        #     若按"A✗ 即负面"着色，绝大多数持仓都会变红 ⇒ **又一版"一棍子打死"**
        #     （只是文案对了、配色又错）。**"缺证据"与"有反证"必须区别对待**。
        negative = (not b_ok)
        return {"level": (PLAN_EXIT if negative else PLAN_HOLD),
                "text": f"不加仓（{why_txt}）{tail}"}

    # ④ 档位 > 0 ⇒ 持有（原语义保留）
    if fit:
        # 环境匹配的结论由系统说出来（用户明确要求）
        return {"level": PLAN_HOLD,
                "text": f"持有（建议仓位 ≤{suggested_pct}%）；{fit}"}
    if suggested_pct is not None:
        return {"level": PLAN_HOLD, "text": f"持有（建议仓位 ≤{suggested_pct}%）"}
    return {"level": None, "text": "—（仓位建议缺失，仅作参考）"}


# ══════════════════════════════════════════════════════════════════════════
#  战法信号 × 行业 交叉表 —— 2026-09-25（用户需求 P2）
# ══════════════════════════════════════════════════════════════════════════
# 【要解决的问题】用户原话：
#   · "决策简报：ma_convergence_breakout 说『需结合行业分布判断』，但页面没给分布 ——
#      **58 只信号的行业交叉表应该直接画出来**。"
#   · "融捷（锂）和焦作万方（电解铝）笼统归入『有色/化工链条』，**分类口径要标注**。"
#
# 【数据源】零新增网络：`strategy_results`（最新扫描日） + `stock_industry`（映射表）。
#   ⚠️ 性能实测（2026-09-25）：最新一日 **10 行共 331 KB**（最大 ma_convergence_breakout 190 KB /
#      single_yang_unbroken 116 KB）。`gate_history.py` 注释里的"读 6 行大 JSON 要 15.7s"是
#      **热路径上叠加查询**所致；本函数单独查 + 30 分钟进程缓存 ⇒ 可忽略。
#
# 【口径标注】`main_industry` 是**归一化后的一级行业**（如"有色"），而
#   `main_industry_code` 保留**原始细分名**（如"锂"/"电解铝"）⇒ 后者正是用户要的"口径"。
#   ⚠️ 但实测发现两种来源**混用**：新浪源存的是 node（`new_dlhy`/`new_dqhy`，**不可读**），
#      东财源存的是原始行业名（`油服工程`/`塑料`，可读）⇒ **必须过滤**（见 _raw_industry_label）。
_SIG_IND_CACHE = {"ts": 0.0, "val": None}
_SIG_IND_TTL = 1800.0        # 30 分钟：信号是日频，缓存半天也无害


def _raw_industry_label(raw: str) -> str:
    """原始行业名的**可读化**：只保留含中文的（行业名一定是中文）。

    ⚠️ 实测（2026-09-25，**真实数据**）：`main_industry_code` 里混着多种**不可读代码** ——
        新浪 node（`new_dlhy`）、东财板块码（**`BK1386`/`BK0440`**）、以及 `-`。
        ⇒ 判据不能只列举前缀（`new_`），改为「**必须含中文**」⇒ 更鲁棒，新增来源也不用再改。
      （打桩测试是发现不了 `BK1386` 的 —— 造不出真实全集 ⇒ **必须真跑一次真实数据**。）
    """
    raw = (raw or "").strip()
    if not raw:
        return ""
    if not any("\u4e00" <= ch <= "\u9fff" for ch in raw):
        return ""
    return raw


def signal_industry_cross(limit: int = 12) -> dict:
    """战法信号 × 行业 交叉表：每个行业有多少信号、由哪些战法贡献、**原始细分口径**是什么。

    返回 `{date, rows: [{industry, count, strategies: {战法: n}, codes, raw}], total_codes, note}`；
    `rows` 按信号数降序、截断 `limit` 条。**失败静默**返回空结构（辅助信息不拖垮调用方）。
    """
    import json as _json
    out = {"date": None, "rows": [], "total_codes": 0, "note": None}
    try:
        r = db.fetch_one("SELECT MAX(scan_date) AS d FROM strategy_results")
        d = str((r or {}).get("d") or "")
        if not d:
            out["note"] = "暂无战法扫描结果"
            return out
        rows = db.fetch(
            "SELECT strategy_name, results_json FROM strategy_results WHERE scan_date = %s", (d,))
        code_map: dict = {}          # code -> {code, name, strategies: [战法名]}
        for x in rows or []:
            sn = x.get("strategy_name") or ""
            try:
                arr = _json.loads(x.get("results_json") or "[]")
            except (ValueError, TypeError):
                continue
            if isinstance(arr, dict):                    # 兼容未来可能的 {signals: []} 结构
                arr = arr.get("signals") or arr.get("data") or []
            for it in (arr or []):
                if not isinstance(it, dict):
                    continue
                c = str(it.get("code") or "").strip()
                if not c:
                    continue
                e = code_map.setdefault(c, {"code": c, "name": it.get("name") or c,
                                            "strategies": []})
                if sn and sn not in e["strategies"]:
                    e["strategies"].append(sn)
        if not code_map:
            out["note"] = "扫描结果里没有可解析的信号明细"
            return out
        # 行业映射：分批 IN（避免单条 SQL 参数过多）
        codes = list(code_map)
        ind: dict = {}
        for i in range(0, len(codes), 500):
            chunk = codes[i:i + 500]
            ph = ",".join(["%s"] * len(chunk))
            for r2 in db.fetch(
                    f"SELECT code, main_industry, main_industry_code FROM stock_industry "
                    f"WHERE code IN ({ph})", chunk) or []:
                ind[str(r2.get("code"))] = (r2.get("main_industry") or "未映射",
                                            _raw_industry_label(r2.get("main_industry_code")))
        agg: dict = {}
        for c, e in code_map.items():
            m, raw = ind.get(c, ("未映射", ""))
            a = agg.setdefault(m, {"industry": m, "count": 0, "codes": [],
                                   "raw": set(), "strategies": {}})
            a["count"] += 1
            a["codes"].append(c)
            if raw:
                a["raw"].add(raw)
            for sn in e["strategies"]:
                # ★ 直接用**中文战法名**做 key（复用 `_strategy_cn` 唯一映射源）——
                #   避免前端再抄一份英文→中文表（那正是项目里"前端写死 vs 后端动态漂移"的老坑）。
                cn = _strategy_cn(sn) or sn
                a["strategies"][cn] = a["strategies"].get(cn, 0) + 1
        out["date"] = d
        out["total_codes"] = len(code_map)
        out["rows"] = sorted(agg.values(), key=lambda x: -x["count"])[:max(1, limit)]
        for a in out["rows"]:
            a["raw"] = sorted(a["raw"])[:4]              # 原始细分名（口径标注，最多 4 个）
            a["top_strategy"] = (max(a["strategies"].items(), key=lambda kv: kv[1])[0]
                                 if a["strategies"] else None)
    except Exception as e:
        # ASCII（项目铁律⑥：本地 GBK 控制台中文 print 会抛 UnicodeEncodeError）
        print(f"[trader_brief] signal x industry cross failed: {e}")
        out["note"] = "计算失败"
    return out


def signal_industry_cached(limit: int = 12) -> dict:
    """`signal_industry_cross` 的 30 分钟进程缓存包装（失败也不写缓存，便于下次重试）。

    ⚠️ `import time` 必须在**函数内**（本模块顶层没有 time）。★ 2026-09-25 踩坑：
      漏了它 ⇒ **调用时**才抛 `NameError`，而 `import app.trader_brief` **抓不到**
      （定义期不求值函数体）⇒ **验证纪律升级：新增函数必须被真实调用一次**，
      仅做 import 冒烟只能挡住"定义期"错误（如缺 `Optional` 的注解）。
    """
    import time
    now = time.time()
    c = _SIG_IND_CACHE.get("val")
    if c is not None and now - _SIG_IND_CACHE["ts"] < _SIG_IND_TTL:
        return c
    val = signal_industry_cross(limit)
    if val.get("rows"):
        _SIG_IND_CACHE.update(ts=now, val=val)
    return val


# ══════════════════════════════════════════════════════════════════════════
#  战法质量 · 「为什么推送静默」—— 2026-09-25（用户需求 A）
# ══════════════════════════════════════════════════════════════════════════
# 【要解决的问题】决策卡"做什么"一栏只写「无白名单战法（推送静默）」，读者**分不清**是：
#     · **市场不对**（战法在防守市天然失效）⇒ 正常，等环境转好，不该改战法
#     · **战法坏了**（真的衰减/失效）      ⇒ 要下架或重调
#     · **系统故障**（重算失败/缓存过期）  ⇒ 要修
#   三者处置完全不同，而界面上长得一模一样。
# 【做法】**零新增计算**：`recommendation._recompute_whitelist()` 早已把这些算好并落库到
#   `whitelist_state`（key='whitelist'，6h TTL），本函数**只读不重算**
#   （重算要 ~30s 且读 strategy_results 全表 + 闸门全历史），再叠加当前 `regime` 让那句"静默"自解释。
# ⚠️ 失败静默返回空结构 —— 辅助信息绝不拖垮决策卡。
_STRAT_Q_CACHE = {"ts": 0.0, "val": None}
_STRAT_Q_TTL = 600              # 10 分钟（数据源自身 6h TTL 且只在盘后重算，无需频繁读库）

_REGIME_CN_SHORT = {"offensive": "进攻型（牛市/强势上涨）",
                    "neutral": "震荡型（盘整/无方向）",
                    "neutral_bearish": "震荡偏空（重心下移，反弹宜减不宜追）",
                    "defensive": "防御型（熊市/弱势下跌）"}


def strategy_quality() -> dict:
    """战法质量 + **「为什么静默」的自解释**。只读 `whitelist_state`，不触发重算。"""
    out = {"available": False, "why": None, "whitelist": [], "rows": [],
           "alerts": [], "regime": None, "criterion": None,
           "computed_at": None, "note": None}
    # 当前市场状态：先读进程内存缓存（零 DB 开销），**空了必须回退落库表**
    #   ⚠️ 实测踩到：`get_regime_cache()` 只是**进程内存**，新进程/当日尚未判定时返回 `{}`
    #   ⇒ 若只靠它，"市场处于防御态"这句**本功能的核心解释会静默消失**
    #   （页面照常渲染、只是少了一行字 —— 这种缺失最难被发现）。
    try:
        rc = {}
        try:
            from app.backtest.market_regime import get_regime_cache
            rc = get_regime_cache() or {}
        except Exception:
            rc = {}
        if not rc.get("state"):
            from app.database import db
            _row = db.fetch_one("SELECT date, state, regime_score, adx, ma_trend "
                                "FROM market_regime_history ORDER BY date DESC LIMIT 1")
            if _row:
                rc = {"date": _row.get("date"), "state": _row.get("state"),
                      "detail": {"regime_score": _row.get("regime_score"),
                                 "adx": _row.get("adx"),
                                 "ma_trend": _row.get("ma_trend")}}
        if rc.get("state"):
            _d = rc.get("detail") or {}
            out["regime"] = {"state": rc.get("state"),
                             "cn": _REGIME_CN_SHORT.get(rc.get("state"), rc.get("state")),
                             "date": rc.get("date"),
                             "score": _d.get("regime_score"),
                             "ma_trend": _d.get("ma_trend")}
    except Exception as e:
        print(f"[trader_brief] regime for strategy quality failed: {e}")   # ASCII（铁律⑥）
    try:
        import json as _json
        from app.database import db
        from app.strategies.recommendation import STRATEGY_ZH
        row = db.fetch_one("SELECT value_json, updated_at FROM whitelist_state "
                           "WHERE key='whitelist'")
        if not row:
            out["note"] = "尚无战法质量统计（盘后重算后落库）"
            return out
        v = row.get("value_json")
        v = _json.loads(v) if isinstance(v, str) else (v or {})
        stats = v.get("stats") or {}
        out["available"] = True
        out["whitelist"] = v.get("list") or []
        out["alerts"] = v.get("alerts") or []
        out["criterion"] = v.get("criterion")
        out["computed_at"] = row.get("updated_at")
        alert_by_key = {str(a).split(":")[0].strip(): a for a in out["alerts"]}
        wl = set(out["whitelist"])
        for k, s in stats.items():
            if not isinstance(s, dict):
                continue
            out["rows"].append({
                "key": k, "cn": STRATEGY_ZH.get(k, k),
                "n": s.get("n"), "wins": s.get("wins"), "losses": s.get("losses"),
                "win_rate": s.get("win_rate"), "avg_ret": s.get("avg_ret"),
                "profit_factor": s.get("profit_factor"), "median_ret": s.get("median_ret"),
                "recent_n": s.get("recent_n"), "recent_win_rate": s.get("recent_win_rate"),
                "recent_avg_ret": s.get("recent_avg_ret"),
                "pass": bool(s.get("pass_all_time")) and bool(s.get("pass_recent")),
                "insufficient": bool(s.get("recent_insufficient")),
                "alert": s.get("half_life_alert") or alert_by_key.get(k),
            })
        # 排序：未达标且样本大的排前面（"问题最大"的先看到）；样本不足的沉底
        out["rows"].sort(key=lambda x: (x["insufficient"] or False,
                                        x["pass"] or False,
                                        -(x["n"] or 0)))
        # ── ★ 核心：把"静默"翻译成人话 ──────────────────────────────
        if out["whitelist"]:
            out["why"] = ("当前可推送：" + "、".join(
                STRATEGY_ZH.get(x, x) for x in out["whitelist"]))
        else:
            reasons = []
            if not any(r["pass"] for r in out["rows"]):
                reasons.append("无战法达到判据（期望值/胜率双轨）")
            st = (out["regime"] or {}).get("state")
            if st in ("defensive", "neutral_bearish"):
                reasons.append("市场处于"
                               + _REGIME_CN_SHORT.get(st, st)
                               + "——形态突破类战法在弱势市天然失效")
            if out["alerts"]:
                reasons.append(f"{len(out['alerts'])} 个战法出现半衰期衰减"
                               "（后半段胜率不足前半段一半）")
            # ⚠️ 这里**不能写 Markdown 的 `**`**：前端是纯文本插值渲染，
            #   星号会原样显示出来（本句是给人读的解释，不是 markdown 消息）。
            out["why"] = ("；".join(reasons) +
                          " ⇒ 按设计静默推送（宁可不推，也不推正在衰减的信号）"
                          if reasons else "白名单为空 ⇒ 静默推送")
    except Exception as e:
        print(f"[trader_brief] strategy quality failed: {e}")              # ASCII（铁律⑥）
        out["note"] = "计算失败"
    return out


def strategy_quality_cached() -> dict:
    """`strategy_quality` 的 10 分钟进程缓存（**失败不写缓存**，便于下次重试）。

    ⚠️ `import time` 在函数内（本模块顶层无 `time`；漏了会在**调用时**抛 NameError
      而 import 冒烟抓不到 —— 2026-09-25 已踩过一次，见 `signal_industry_cached` 注释）。
    """
    import time
    now = time.time()
    c = _STRAT_Q_CACHE.get("val")
    if c is not None and now - _STRAT_Q_CACHE["ts"] < _STRAT_Q_TTL:
        return c
    val = strategy_quality()
    if val.get("available"):
        _STRAT_Q_CACHE.update(ts=now, val=val)
    return val


_REGIME_STANCE = {
    # 市况 → (档位, 总仓上限, 单票上限, 一句话)
    "offensive": ("开仓日", "总仓 ≤60%", "单票 ≤10%",
                  "趋势市，按战法白名单正常开仓"),
    "neutral": ("轻仓试错", "总仓 ≤30%", "单票 ≤10%",
                "震荡市，仅白名单战法、轻仓试错"),
    "neutral_bearish": ("空仓观察", "总仓 ≤30%（但战法入场全禁，实际 0 新仓）", "—",
                        "低波阴跌：战法入场已全禁，存量持仓按剧本管理"),
    "defensive": ("空仓观察", "总仓 ≤10%", "—",
                  "防御市，保留防御性持仓，停止开新仓"),
}


_MERGED_CAP = 10      # 合并买入清单上限


# ★★ 2026-12-13（`PLAN_E2_DECISION_CHAIN` v1.0；用户"E2 进决策链"）：
#   E2 政策脉冲 ⇒ **宽基择时**建议（事件日次日开盘买、持 20 日）。
#
# 【为什么是宽基，不是个股】E2 的全部证据都长在"买宽基持 20 日"这个口径上：
#   中证1000 扣双边 0.3% 成本 **+2.46pp**（P=0.0012，n=143 事件日 / 60 独立簇）。
#   而"防御态内把个股仓位 0.5→1.0"只有 31 簇、效应 0.69pt、噪声 3.35pt ⇒
#   t≈1.1、功效 20% ⇒ 同日已被否决（`PLAN_REGIME_E2_RELEASE`）。
#   把宽基证据挪去背书个股 = 换口径，不成立。
#
# 【硬边界】只解禁**宽基**；不改 regime 状态、不改战法准入、不改个股评分/仓位。
#   个股在防御市**仍然全禁**，这条不能松。
#
# 【数据面】本地无 ETF 价格（`backtest_prices` 无 sh512100），影子跟踪用**指数**
#   `sh000852`（与 `event_realindex_check.py` 算 +2.46pp 的同一标的）；
#   ETF 跟踪误差未扣，展示层必须披露。
_WIDE_BASE_REVIEW_N = 5      # 实盘触发 ≥5 次才够格做实盘复核（PLAN §4.3）

# ETF ↔ 用于影子跟踪的指数（`backtest_prices` 里只存在后者）
_ETF_INDEX = {
    "512100": ("sh000852", "中证1000"),
    "510500": ("sh000905", "中证500"),
    "159915": ("sz399006", "创业板指"),
}


def _e2_live_n() -> int:
    """实盘 E2 触发次数（`market_events`）。失败返回 0 ⇒ 文案标"未复核"（宁保守）。"""
    try:
        from app.database import db
        r = db.fetch_one(
            "SELECT COUNT(*) AS n FROM market_events WHERE e2_policy_surge=1")
        return int((r or {}).get("n") or 0)
    except Exception:
        return 0


def _wide_base_advice(ev: dict) -> dict:
    """E2 触发 ⇒ 宽基择时决策条目；未触发返回 `{}`（前端不渲染该块）。

    ⚠️ 本函数只产出**建议条目**，不修改 regime/准入/评分 —— 见上方硬边界。
    """
    try:
        if not (ev or {}).get("e2_policy_surge"):
            return {}
        from app.events.signal import EXEC_STATS
        targets = []
        for t in (EXEC_STATS.get("targets") or []):
            etf = str(t.get("etf") or "")
            idx = _ETF_INDEX.get(etf)
            if not idx:
                continue
            targets.append({
                "name": t.get("name"), "etf": etf,
                "index_code": idx[0], "index_name": idx[1],
                "net_edge_pp": t.get("net_edge"), "p": t.get("p"), "n": t.get("n"),
            })
        if not targets:
            return {}
        hold = int(EXEC_STATS.get("hold_days") or 20)
        live_n = _e2_live_n()
        _ur = ev.get("up_ratio")
        _ur_s = ("%.0f%%" % (_ur * 100)) if isinstance(_ur, (int, float)) else "—"
        return {
            "active": True,
            "signal": "E2 政策脉冲",
            "trigger": ("涨家数占比 %s · 涨停 %s 家（比例阈值 ≥2.0%%）"
                        % (_ur_s, ev.get("limit_up"))),
            "primary": targets[0],
            "targets": targets,
            "hold_days": hold,
            "cost_pct": EXEC_STATS.get("cost_pct"),
            "action": ("事件日「次日开盘」买入，持有 %d 个交易日，T+%d 收盘卖出"
                       % (hold, hold)),
            "stop_rule": "不设止损（实测 −7% 止损为负贡献 −0.22pp）",
            "scope": "只解禁宽基指数；个股战法准入不变（防御市仍禁新开个股仓）",
            "live_n": live_n,
            "review": (("实盘触发 %d 次（< %d）⇒ 尚未复核，以下为历史统计"
                        % (live_n, _WIDE_BASE_REVIEW_N))
                       if live_n < _WIDE_BASE_REVIEW_N else
                       ("实盘触发 %d 次 ⇒ 已达复核门槛，须按 PLAN §4.3 复核后保留/撤下"
                        % live_n)),
            "disclaimer": ("历史统计参考，非投资建议；ETF 有跟踪误差与申赎价差，"
                           "净超额按指数口径计算、未扣跟踪误差"),
            "plan": "docs/plans/PLAN_E2_DECISION_CHAIN.md",
        }
    except Exception as e:
        print(f"[trader_brief] wide_base failed: {str(e)[:70]}")         # ASCII（铁律⑥）
        return {}


def _merged_buy_list(whitelist_cn: list) -> list:
    """★ 2026-09-27：**合并买入清单** —— 只收「闸门三条件全就绪（ready==3）」的个股。

    ★★ 数据源修正（同日，重要）：
      初版以「白名单战法命中」为入口 ⇒ 但战法已证伪（`get_push_whitelist()` 返回 []）
      ⇒ **清单恒为空**。诊断发现真正的"买入条件"是闸门 `ready == 3`
      （A 主力吸筹 + B 不追高 + C 市况允许），而它比战法可靠得多：
        · A 有回测依据（+1.1pt）
        · C 有 19.5 年四态验证
        · B 为阈值设定
      ⇒ 改为**以 ready==3 为唯一入口**；战法命中降级为**附注**（"两个独立体系同时看中"）。

    数据源（全部既有单一事实源，**零新增判据、零额外网络**）：
      · 闸门快照  `gate_snapshot_history` 最新一条（日批落库；含 ready/仓位/phase/strategies）
      · 战法附注  快照内自带的 `strategies` 字段（缺失则留空，不回退慢查询）

    ⚠️ **为什么不是观察池**：观察池门槛是 `ready >= 2`（候选池，含"差一个条件"的票）。
      `ready == 3` 才等于"确切买入条件"，且它自动蕴含 C 满足（非防御市）⇒ 仓位 > 0。
    ★ **刻意不混入评分** —— 评分未经验证（P0 数据不足）。

    返回 [{code, name, strategies[], gate_ready, gate_label, position_pct, position_label,
           phase_cn, flow5_amt}]，空表示**当前没有符合买入条件的个股**（诚实为空）。
    """
    try:
        import json as _json
        from app.database import db
        row = db.fetch_one("SELECT date, payload FROM gate_snapshot_history "
                           "ORDER BY date DESC LIMIT 1")
        if not row:
            return []
        pay = _json.loads(row.get("payload") or "{}")
        wl_set = set(whitelist_cn or [])
        out = []
        for x in pay.get("candidates") or []:
            if int(x.get("ready") or 0) != 3:
                continue
            hits = [s.get("name") for s in (x.get("strategies") or [])
                    if (s.get("name") or "") in wl_set] if wl_set else []
            out.append({
                "code": x.get("code"),
                "name": x.get("name") or x.get("code"),
                "strategies": hits[:3],
                "gate_ready": 3,
                "gate_label": x.get("label") or "三条件就绪",
                "position_pct": x.get("position_pct"),
                "position_label": x.get("position_label") or "",
                "phase_cn": x.get("phase_cn") or "",
                "flow5_amt": x.get("flow5_amt"),
                "snapshot_date": str(row.get("date"))[:10],
            })
        out.sort(key=lambda x: (-(x.get("position_pct") or 0), x.get("code") or ""))
        return out[:_MERGED_CAP]
    except Exception as e:
        print(f"[trader_brief] 合并买入清单失败（跳过）: {e}")
        return []


# ★★ 2026-11-30（做 ②）：两套市况口径**并存 + 冲突提示**。
#
# 【为什么必须"并存"而不是"换掉"】
#   `market_regime`（沪深300 均线）是 `REGIME_ALLOWED` / `REGIME_POSITION` /
#   评分权重的**唯一事实源**，被评分榜 50 只 + 观察池 + 闸门复用
#   ⇒ 改它会污染全局口径（项目对这条有明确纪律，见下方春节例外注释）。
#
# 【但它确实滞后，且有实证】
#   实测 2026-11-27：104 个板块 avg **+6.32%**、**99% 板块上涨**，
#   而 `market_regime` 判 `defensive` —— 全市场暴涨日说"防御"。
#   这正是 `SIGNAL_STATUS` 里"判市滞后、防御期少赚 10.65pt"的成因。
#   广度口径（`topic_rotation._regime`，104 板块横截面）回答的是
#   "多少板块在涨" ⇒ 更贴近"今天做题材能不能赚钱"
#   （指数被权重拉红、但 80% 板块在跌的日子，做题材是亏钱的）。
#
# ⇒ 决策卡**并列两个读数**，方向相反时明确说"两套口径打架"，让人自己判断，
#   而不是替用户拍板（拍板就要改 gate，那是另一件事，且要重新预登记）。
_BEARISH_REGIMES = ("defensive", "neutral_bearish")


def _regime_conflict(ma_regime: str, breadth=None):
    """两套市况口径是否打架 ⇒ 返回人话说明；一致 / 数据不足返回 None。"""
    if not breadth or breadth.get("level") is None:
        return None
    try:
        lv = int(breadth.get("level") or 0)
    except (TypeError, ValueError):
        return None
    if lv == 0:
        return None
    ma = str(ma_regime or "")
    _up = round((breadth.get("up_ratio") or 0) * 100)
    if ma in _BEARISH_REGIMES and lv > 0:
        return ("均线口径判「%s」，但板块广度是「%s」（%d%% 板块上涨）"
                "⇒ 判市可能滞后于盘面，别只看指数" % (ma, breadth.get("label"), _up))
    if ma == "offensive" and lv < 0:
        return ("均线口径判「%s」，但板块广度是「%s」（仅 %d%% 板块上涨）"
                "⇒ 指数可能被权重拉红，多数板块在跌" % (ma, breadth.get("label"), _up))
    return None


# ★★ 2026-11-30（用户："哪些流程固定，直接固定时间触发即可"）：**决策卡加缓存**。
#   病灶：`/workbench/decision-card` 每次请求都现场算（实测 43~84s 本地跨区），
#     每切一次盘前 tab 就重算一遍，而它 90% 的字段（市况/候选/白名单）当天不变。
#   缓存键用**日期**：决策卡回答的是"今天怎么做"，跨日才需要重算。
#   TTL 3 分钟：持仓扫描里的现价会随时间变，3 分钟内可接受。
#   `refresh=True` 供调度器固定时点预生成 / 前端「重新生成」按钮强制刷新。
_DC_CACHE = {"ts": 0.0, "key": "", "data": None}
_DC_TTL = 180.0


def build_decision_card(refresh: bool = False) -> dict:
    """今日决策卡（确定性规则聚合）：做不做/做什么/做多少/错了怎么办 + 持仓扫描。

    ★ 2026-09-25（交易方法论 P1，工作台盘前）：
      - 无 LLM：全部规则/数据聚合，确定性输出，只读不写库不发推送
      - 档位映射 _REGIME_STANCE；止损规则引用退出 v2 常量（口径单源）
      - 持仓扫描复用 portfolio_radar（alerts/主力阶段），环境匹配一句话
    ★★ 2026-11-30：加 3 分钟缓存（见 `_DC_CACHE` 上方注释）；`refresh=True` 跳过。
    """
    _today = beijing_now().strftime("%Y-%m-%d")
    _now = time.time()
    if (not refresh and _DC_CACHE.get("data") is not None
            and _DC_CACHE.get("key") == _today
            and _now - float(_DC_CACHE.get("ts") or 0) < _DC_TTL):
        return _DC_CACHE["data"]
    from app.flash import rules as flash_rules
    from app.macro import get_macro_panel
    from app.strategies.recommendation import get_push_whitelist
    from app.backtest.strategies import WARFARE_HOLD_DAYS_V2, WARFARE_STOP_PCT_V2

    data = collect_brief_data("premarket")
    reg = (data.get("regime") or {}).get("state") or "unknown"
    stance = _REGIME_STANCE.get(reg) or ("数据不足", "—", "—", "市况未判定，观望")

    # ★ 2026-12-13：E2 宽基择时（**决策链条目**，`PLAN_E2_DECISION_CHAIN` v1.0）
    #   只新增建议条目 + 改防御档**文案**；`how_much` 的百分比一个字不动
    #   （E2 的效应量在宽基口径上才够，个股仓位口径同日已被否决）。
    _ev = {}
    try:
        from app.events.signal import get_event_signal
        _ev = get_event_signal() or {}
    except Exception as e:
        print(f"[trader_brief] event signal failed: {str(e)[:70]}")      # ASCII（铁律⑥）
    wide_base = _wide_base_advice(_ev)
    if wide_base.get("active") and reg in ("defensive", "neutral_bearish"):
        stance = (stance[0], stance[1], stance[2],
                  stance[3] + "；⚠️ E2 政策脉冲已触发 ⇒ 仅宽基可择时建仓（个股仍禁）")

    # 市场环境温度（/market/temperature 同源：全市场实时缓存计算；独立于两融情绪温度计）
    temp = None
    try:
        from app.routers.market import market_temperature as _mtemp
        temp = (_mtemp() or {}).get("temperature")
    except Exception:
        temp = None

    # 情绪快照（涨停/跌停/赚钱效应/连板高度）
    em = None
    try:
        from app.routers.market import market_emotion
        # ★ 2026-11-30：`save=False` —— 决策卡是**只读**聚合，不该顺手写
        #   `market_emotion_daily`（cProfile 实测这一步占 13.5s/次）。
        #   落库仍由 `/market/emotion` 页面与定时任务负责（默认 save=True）。
        em = market_emotion(save=False) or {}
    except Exception:
        em = {}
    emotion_verdict = em.get("verdict")
    # ★ 2026-09-25：两处修订 ——
    #   ① 文案：原"昨日涨停今日 X%"缺"平均"，易被读成"今日大盘涨跌"⇒ 改「昨涨停股今均」+ 股数。
    #   ② ⚠️ 原写法 `em.get('prev_limit_today_pct', '—')` 有坑：`.get(k, default)` **只在 key
    #      缺失时**才用 default，**值为 None 时照样返回 None** ⇒ 简报会打出 "None%"。
    #      且不能用 `or '—'`（会把合法的 **0.0** 也变成"—"，0% 是有效读数）⇒ 显式判 None。
    _pct = em.get("prev_limit_today_pct")
    _cnt = em.get("prev_limit_count")
    emotion_detail = (f"涨停 {em.get('limit_up', '—')}/跌停 {em.get('limit_down', '—')} · "
                      f"连板高度 {em.get('max_streak', '—')} · "
                      f"昨涨停股今均{('（' + str(_cnt) + '只）') if _cnt else ''} "
                      f"{_pct if _pct is not None else '—'}%")

    # 做什么：白名单战法（中文名）+ 评分候选 Top3 + 回避方向（宏观空头标签）
    wl = [_strategy_cn(x) for x in get_push_whitelist()]
    candidates = [
        {"rank": c.get("rank_pos"), "code": c.get("code"), "name": c.get("name"),
         "score": c.get("total_score"), "signal": c.get("signal")}
        for c in (data.get("candidates") or [])[:3]
    ]
    avoid = (data.get("macro") or {}).get("tags_bear") or []
    # ★ 2026-09-27：合并买入清单（解决"买什么"要用户自己脑内合并的问题）。
    merged = _merged_buy_list(wl)
    avoid = [t for t in avoid][:3]

    # 错了怎么办：v2 常量 + 退潮信号（宽度不足且昨涨停溢价为负 → 禁止接力）
    stop_rule = (f"按 v2 纪律：介入价 ×(1−{WARFARE_STOP_PCT_V2:.0%}) 止损、"
                 f"{WARFARE_HOLD_DAYS_V2} 个交易日到期，跌破计划位机械执行")
    retreating = None
    try:
        if (em.get("limit_up") or 0) < 20 and (em.get("prev_limit_today_pct") or 0) < 0:
            retreating = "涨停宽度不足且昨涨停溢价为负 → 禁止接力，降仓"
    except Exception:
        pass

    # 持仓扫描 + 预案（★ 2026-09-25：从"它现在怎样"升级为"**今天怎么处理它**"）
    #   数据全现成、零新增网络：
    #     · portfolio_radar.build()  → 盈亏/主力阶段/alerts（含 -8%/-12%/冲高回落等风险阈值）
    #     · position_sizing_for_portfolio() → 个股档位 suggested_pct（= min(个股档位, 总上限)）
    #   用户原话："持仓联动（目前最弱）…这个结论应该由系统说出来"。
    sizing_by_code = {}
    try:
        from app.coach.position_sizing import position_sizing_for_portfolio
        for s in (position_sizing_for_portfolio().get("positions") or []):
            sizing_by_code[str(s.get("code"))] = s
    except Exception as e:
        # ASCII（项目铁律⑥：本地 GBK 控制台中文 print 会抛 UnicodeEncodeError）
        print(f"[decision-card] position sizing failed: {e}")

    # ★★ 2026-11-30（第 ③ 项）：**高位拥挤**风险名单 —— 必须在持仓扫描**之前**取，
    #   因为下面 `positions_scan` 要按 code 打标（放在 return 前会 NameError）。
    #   判据是「高位堆积 × 环境转弱」（见 `rotation_candidates.crowded_codes` 注释）：
    #     crowded_n>=5 且广度弱势 → high；crowded_n>=5 但广度强势 → watch；否则 low。
    #   ⚠️ 只做标注，**不改评分/排序**（那是 `ranking_history` 的唯一事实源）。
    _crowded = {}
    try:
        from app.rotation_candidates import crowded_codes as _cc
        _cc_res = _cc(day=data.get("date"))
        if (_cc_res or {}).get("ok"):
            _crowded = _cc_res
    except Exception as e:
        print(f"[decision-card] crowded codes failed: {e}")       # ASCII（铁律⑥）

    positions_scan = []
    try:
        from app.portfolio_radar import build as _radar_build
        # ★ 2026-09-25「逆势强度」的对照基准：全市场等权平均涨幅（内存缓存推导，**零网络**）。
        #   用户原话："工商银行和中国海油在昨日的一片绿的行情下是红的" ⇒ 这正是
        #   "个股 vs 全市场"的相对强度。⚠️ 本处**只客观显示差值、不下结论**：
        #   阈值需先回测（C1 解禁事件的教训——不造未经检验的闸门）。取不到则为 None。
        try:
            from app.coach import rules as _cr
            mkt_avg = _cr._market_avg_change_pct()
        except Exception:
            mkt_avg = None
        for it in (_radar_build().get("items") or []):
            fit = None
            try:
                if reg in ("neutral_bearish", "neutral") and (it.get("pnl_pct") or 0) > 0:
                    fit = "防御持仓与偏冷环境匹配"
            except Exception:
                pass
            alerts = it.get("alerts") or []
            _sz = sizing_by_code.get(str(it.get("code"))) or {}
            _sug = _sz.get("suggested_pct")
            # ★ 传入 conditions/regime ⇒ plan 能区分"市况禁买"与"个股自身差"（见 _position_plan）
            plan = _position_plan(it.get("pnl_pct"), alerts, _sug,
                                  _sz.get("position_label"), fit,
                                  _sz.get("conditions"), _sz.get("regime"))
            _day = it.get("day_pct")
            positions_scan.append({
                "code": it.get("code"), "name": it.get("name"),
                "pnl_pct": it.get("pnl_pct"), "phase_cn": it.get("phase_cn"),
                # ★ 2026-09-25：补下传**英文阶段枚举** `phase` —— 前端要用共享配色表
                #   （`displayMeta.PHASE_STYLE`，键=英文枚举）上色；原先只给了 `phase_cn`，
                #   前端只能显示纯灰文本（用户反馈"主力阶段颜色没生效"的直接原因）。
                "phase": it.get("phase"),
                "alerts": alerts, "fit": fit,
                # ★ 预案字段
                "suggested_pct": _sug,
                "position_label": _sz.get("position_label") or "",
                "sizing_reasons": (_sz.get("reasons") or [])[:2],
                "plan": plan.get("text"), "plan_level": plan.get("level"),
                # ★ 当日涨幅与**相对全市场**差值（逆势强度；只显示不下结论，见上）
                #   ⚠️ 同源性：`day_pct` 来自 `portfolio_radar._quotes()`，它**优先读同一份**
                #     tencent 内存行情缓存 ⇒ 与 `mkt_avg` 同源同刻（边界：持仓若不在全市场
                #     缓存里，radar 会**单只补拉一次**，那时两者会有分钟级时刻差）。
                #   实测（2026-09-25 快照）：全市场等权 -0.91%、海油 +1.58%（+2.49pp）、
                #     工行 +0.49%（+1.40pp）—— 正是用户说的"一片绿里它们是红的"。
                "day_pct": _day,
                "rel_pct": (round(_day - mkt_avg, 2)
                            if (_day is not None and mkt_avg is not None) else None),
                "market_avg_pct": mkt_avg,
                # 加仓三条件（A 主力根据 / B 不追高 / C 市况允许）—— 前端展示"为什么不能加仓"
                "conditions": _sz.get("conditions") or {},
                # ★ 2026-11-30（第 ③ 项）：这只票所属的**高位拥挤题材**（空 = 没有）
                "crowded_plates": ((_crowded.get("codes") or {})
                                   .get(str(it.get("code"))) or []),
            })
    except Exception as e:
        print(f"[decision-card] positions scan failed: {e}")       # ASCII（铁律⑥）

    # ★ 2026-09-25：负面清单聚合（用户需求："负面清单和主线推荐同等重要"）。
    #   ⚠️ **零新增数据源** —— 素材早已算好，此前只是散在别处、没有汇总成"今天要避开的"：
    #     · `data["position_risks"]`（L157-172 已聚合：持仓 ∩ 主力出货嫌疑，带 severity）
    #     · `data["candidates"]` 里 `mainforce_signal == "distribution"`
    #       （评分看多 ∩ 主力出货 = 信号冲突，对应 actions 的 R2，但这里能拿到 code 便于点击）
    #     · `data["actions"]` 的 R1（矛盾扫描命中持仓敞口）
    #   覆盖范围说明（诚实标注）：**解禁已于 2026-09-25 接入**（见下方 risk_events，C1）；
    #   **仍不含**减持/质押/停牌/问询/新股 —— 那些暂无结构化数据源（接入后在此追加即可）。
    negatives = []
    for r in (data.get("position_risks") or []):
        negatives.append({"code": r.get("code"), "name": r.get("name"), "level": "high",
                          "scope": "持仓", "reason": r.get("detail") or "主力出货嫌疑"})
    for c in (data.get("candidates") or []):
        if (c.get("mainforce_signal") or "") == "distribution":
            negatives.append({"code": c.get("code"), "name": c.get("name"), "level": "high",
                              "scope": "候选",
                              "reason": (f"评分 {c.get('total_score')} 分看多，但主力标记出货"
                                         "（信号冲突，暂缓买入）")})
    for a in (data.get("actions") or []):
        if a.get("rule_id") == "R1":
            negatives.append({"code": None, "name": None,
                              "level": a.get("severity") or "high", "scope": "矛盾",
                              "reason": a.get("text") or ""})

    # ★★ 2026-09-25（用户需求 C1「风险事件闸门」）—— 补上此前明确标注"无数据源"的那一块。
    #   《专业审视》C2 原话："强势股最典型的死亡路径：大额解禁 / 减持 / 质押 / 商誉 / 立案…
    #   系统目前对这些**零感知** —— 技术面会继续给高分直到崩塌。"
    #   本轮用**限售解禁**（唯一可前瞻的：日期提前数月公开）做闸门，阈值 10% 有回测依据
    #   （见 `risk_events.py` 文件头：≥10% 档前 20 日超额 -2.74%、胜率 40%）。
    #   ⚠️ 只查**决策卡涉及的代码**（用户真实持仓 + 候选）⇒ 不把整张表塞进 payload。
    #   ⚠️ 用 `positions_scan`（用户真实持仓）而不是 `data["positions"]`（模拟盘）。
    try:
        from app.risk_events import upcoming_risks
        _scan = data.get("positions_scan") or []
        _hold = {p.get("code") for p in _scan if p.get("code")}
        _codes = list(_hold) + [c.get("code") for c in (data.get("candidates") or [])
                                if c.get("code")]
        rk = upcoming_risks(codes=_codes)
        for x in (rk.get("high") or []):
            held = x["code"] in _hold
            negatives.append({
                "code": x["code"], "name": x["name"], "level": "high",
                "scope": "持仓" if held else "候选",
                # ⚠️ 前端插值显示 ⇒ 文案不能含 Markdown 标记
                "reason": ("20 日内大额解禁：" + (x.get("detail") or "")
                           + ("（只减不加）" if held else "（暂缓买入）")),
            })
        # 完整结果也放进 payload：前端可显示"已扫描过、今日无命中"（避免"没有 = 没做"的误解）
        data["risk_events"] = {"high": rk.get("high") or [],
                               "watch": rk.get("watch") or [],
                               "scanned": len(_codes), "note": rk.get("note")}
    except Exception as e:
        print(f"[decision-card] risk events failed: {e}")           # ASCII（铁律⑥）

    # ★★ 2026-09-27（P2-a 落地）：春节「日历例外」—— 防御市里唯一被验证过的可用窗口。
    #   为什么需要它：`regime` 只看沪深300 均线 ⇒ **V 型反转处系统性滞后**（2026-09-16
    #     反弹第一天仍是 defensive，三条买入路径全失效）；而 E2 极稀有（2026 年 0 次）。
    #     春节是**唯一「日期提前可知」**的事件 ⇒ 可提前布局（用户所问的"提前预案"）。
    #   验证：`scripts/spring_festival_{effect,returns,falsify,entry,robust}.py`
    #     （判据预登记；22 次春节样本 = 天然独立簇）。
    #   ★ 设计纪律（重要）：**不修改** `trade_gate.evaluate` 的 `条件C`，
    #     也**不修改** `REGIME_ALLOWED`/`REGIME_POSITION` —— 那些是"买入资格/仓位档位"的
    #     **唯一事实源**，被评分榜 50 只与观察池复用，改它们会污染全局口径。
    #     ⇒ 本例外是**叠加在决策卡上的独立提示通道**（与 E2 的落点一致），
    #       是否采纳由用户决定。
    cal_ex = None
    try:
        from app.spring_festival import calendar_exception as _sf_ex
        cal_ex = _sf_ex(regime=reg)
    except Exception as e:
        print(f"[decision-card] spring festival failed: {e}")       # ASCII（铁律⑥）

    # ★★ 2026-11-08（看盘序 A1b，docs/plans/20261108_看盘序信息传递盘点）：
    #   昨日日报的"明日关键观察指标"接入决策卡——日报收盘后产出 `tomorrow_watch`
    #   （结构化，`daily_report_json` 表，A1a 落库），第二天盘前正是它的消费时刻。
    #   只读展示 + 口径日期如实标注；**不参与档位/候选的任何计算**（R2 纪律）。
    #   无结构化产出（LLM 兜底日/11-10 恢复前）⇒ 字段缺省，前端显示空态。
    try:
        from app.daily_report import load_report_json
        _tw = load_report_json()
        if _tw and _tw.get("payload"):
            data["prev_tomorrow_watch"] = {
                "date": _tw["date"],
                "items": (_tw["payload"].get("tomorrow_watch") or [])[:5],
            }
    except Exception as e:
        print(f"[decision-card] tomorrow_watch failed: {e}")        # ASCII（铁律⑥）

    # ★★ 2026-11-28（用户："今天的功能有哪些是可以加到工作台的"）：
    #   把当天新增的三个观察器并入决策卡。全部**只查库、零外呼**，
    #   单块失败只让该块为 None（前端不渲染），绝不拖垮整卡 ——
    #   与工作台既有"单源失败按缺该源处理"同一条纪律。
    #
    # ① 政策脉冲：盘中回答"这是什么级别的利好、影响哪些板块"
    #    只在**真有政策事件 / 期货涨跌停 / 广度极端**时下发，否则每天都有 ⇒ 噪音
    # ★★ 2026-11-30（用户："第 1 项开始动手"）：三块**并发** + 各模块内部缓存。
    #
    # ⚠️ 收益边界必须说清（否则会误以为并发能解决慢）：
    #   PG 走 `_PG_SHARED_LOCK` **进程内串行**（database.py:30-43，11-29 的连接池方案）
    #   ⇒ 三块的 SQL **不会真正并行**。并发只能让三块的非 SQL 部分重叠
    #   （快讯关键词匹配、板块聚合、dict 构造）。
    #
    #   **真正的加速来自缓存**（也是本次改动的重点）：
    #     · policy_pulse.scan       60 秒（原每次 6~8 条远程 SQL，实测 16s）
    #     · watch_radar.status      10 秒（原 4 条 SQL；增删清单会主动失效）
    #     · action_protocol.news_pool 60 秒（原每次 1 条；与 /protocols 页共用）
    #
    #   并发留着是为了将来：若把共享锁换成真连接池，这里自动变成真并行，无需再改。

    def _pulse_block():
        """① 政策脉冲：只在真有政策/期货涨跌停/广度极端/午盘异动时下发。"""
        try:
            from app import policy_pulse as _pp
            _p = _pp.scan(day=data.get("date"), max_events=4)
            _lv = (_p.get("breadth") or {}).get("level")
            # `open_pulse` 是**盘面确认**：政策通稿 12:23 已到，13:00 开盘才表态。
            _ol = (_p.get("open_pulse") or {}).get("level")
            if (_p.get("events") or _p.get("futures_limit")
                    or _lv in ("extreme_up", "extreme_down")
                    or _ol in ("extreme", "strong")):
                return _p
        except Exception as e:
            print(f"[decision-card] policy_pulse failed: {e}")     # ASCII（铁律⑥）
        return None

    def _watch_block():
        """② 个股盯盘：清单为空时自动跟持仓 ⇒ 天然是"持仓关键位"看板。"""
        try:
            from app import watch_radar as _wr
            _w = _wr.status(day=data.get("date"))
            if _w.get("n"):
                return {"mode": _w.get("mode"), "n": _w.get("n"),
                        "items": _w.get("targets") or [],
                        "signals": (_w.get("signals") or [])[:5]}
        except Exception as e:
            print(f"[decision-card] watch_radar failed: {e}")      # ASCII
        return None

    def _proto_block():
        """③ 动作协议：今天有几条重要快讯**没卡可翻**（缺口就是该补的规则）。"""
        try:
            from app import action_protocol as _ap
            _n = _ap.news_pool(day=data.get("date"), limit=200)
            if _n.get("n"):
                return {"n_news": _n.get("n"), "n_matched": _n.get("n_matched"),
                        "n_gap": _n.get("n_gap"),
                        "unmatched": (_n.get("unmatched") or [])[:3]}
        except Exception as e:
            print(f"[decision-card] protocol news failed: {e}")    # ASCII
        return None

    # 三块互不依赖 ⇒ 并发提交；每块内部自带 try，`result()` 不会抛
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="dc") as _ex:
        _f = [_ex.submit(fn) for fn in (_pulse_block, _watch_block, _proto_block)]
        pulse = _f[0].result()
        watch = _f[1].result()
        protos = _f[2].result()

    # ★★ 2026-11-30（做 ②）：并列的第二套市况口径（104 板块广度）。
    #   只查 1 条 SQL（`plate_daily_zz`），且已在 `topic_rotation._regime` 内做过
    #   "取不到就返回 level=0/未知"的降级 ⇒ 失败也只让该字段为 None，不影响整卡。
    _breadth_reg = None
    try:
        from app.topic_rotation import _regime as _tr_regime
        _breadth_reg = _tr_regime(data.get("date"))
    except Exception as e:
        print(f"[decision-card] breadth regime failed: {e}")      # ASCII（铁律⑥）

    # ★★ 2026-12-01（用户："隔夜美股表现、A50、日韩这些数据也用上，日报已经用上了。可以拿过来用"）：
    #   **复用日报/工作台顶栏同一条链路** —— `macro.get_macro_panel()` +
    #   `get_overnight_change()`，不新增任何数据源、不改任何抓取逻辑。
    #   它算的是「自上次 A 股收盘以来各外盘的累计涨跌」（`_OVERNIGHT_KEYS` 14 项：
    #   A50 / 纳指期货 / 道指·纳指·标普现货 / 日经 / KOSPI / 恒生科技 / 费半 /
    #   中国金龙 / 伦铜 / 美元 / 人民币 / 布伦特 / 黄金），按 |涨跌| 降序。
    #   ⚠️ macro 纪律①：**缺失就跳过，绝不填 0** ⇒ 没数据的品种不会出现在结论里。
    _overnight = None
    try:
        from app import macro as _macro
        _panel = _macro.get_macro_panel() or {}
        _ov = _macro.get_overnight_change(_panel) or {}
        if _ov.get("items"):
            # ⚠️ **不要在这里按 |涨跌| 截断**：`items` 是按绝对值降序的，
            #   `[:8]` 会把日经/道指/恒生科技这些"波动小但关键"的品种直接砍掉
            #   （实测踩到：13 项里前 8 项不含 nikkei/us_dji/hstech）。
            #   这里存**全量**，由 `verdict_text` 按「关键品种优先」挑选。
            _overnight = {"base_time": _ov.get("base_time"),
                          "items": _ov.get("items") or []}
    except Exception as e:
        print(f"[decision-card] overnight failed: {e}")            # ASCII（铁律⑥）

    # ★★★ 2026-12-01（回测结论）：把 `regime_score` 暴露出来 —— 它比 `state` 有用得多。
    #
    # 【回测依据（550 日，2024-08-22~2026-12-01）】
    #   · 用 `state` 做择时（defensive 空仓）：贡献 **−16.62%**（负）
    #   · 用 `score` 做风格轮动（>0 成长 / ≤0 红利）：**+303.96%，回撤 −14.99%，
    #     收益/回撤 20.28**（单持成长 2.83、单持红利 1.95）
    #   · `market_regime_history` 建表时就有 `regime_score` 列，但**所有消费方
    #     只读 `state`**，把 −100~+100 的连续值压成三档标签，信息丢了 90%
    #
    # 【为什么不去改判定规则】试过把 ADX_THRESHOLD 从 20 提到 35：
    #   方向确实变对了（score 与未来收益相关系数 −0.1285 → +0.1481），
    #   但轮动收益从 +303.96% 掉到 +92.63% ⇒ **改了更差**，故不动。
    #
    # 【纪律】纯展示，不参与任何闸门/权重计算（gate/评分仍只认 `state`）。
    _style = None
    try:
        from app.database import db as _db
        _r = _db.fetch_one(
            "SELECT date, state, regime_score, adx FROM market_regime_history "
            "ORDER BY date DESC LIMIT 1") or {}
        _sc = _r.get("regime_score")
        if _sc is not None:
            _sc = float(_sc)
            _style = {
                "score": round(_sc, 1),
                "bias": "成长" if _sc > 0 else "红利",
                "state": _r.get("state"),
                "date": _r.get("date"),
                "note": ("score −100~+100：>0 偏成长（进攻），≤0 偏红利（防御）。"
                         "2.4 年回测按此轮动 收益/回撤 20.3（单持成长 2.8）—— "
                         "**样本仅一个风格周期，非承诺、不构成买卖建议**"),
            }
    except Exception as e:
        print(f"[decision-card] style failed: {e}")                 # ASCII（铁律⑥）

    # ★（第 ③ 项的 `_crowded` 已在持仓扫描之前取，见上方注释）

    # ★★★ 2026-12-02（用户："项目功能非常多，但还是不能清晰明了去利用，不知道主线、
    #   题材方向；个股盯盘也是看到有感觉就加进去，完全不知道宏观微观环境"）：
    #   **根因不是"没有主线数据"** —— `mainline.get_mainline_summary()` 早就在算
    #   「近 N 个交易日 Top50 的行业聚类」，但它**只服务 `/mainline` 页面**，
    #   决策卡一个字没引用 ⇒ 用户看到"电子信息 17 只进 Top50"，却不知道这跟自己什么关系，
    #   加自选还是靠"有感觉"。
    #   ⇒ 接进决策卡，并多算一层最关键的东西：**我的持仓落在主线内还是主线外**。
    #   口径提醒（避免误读）：`avg` = 窗口内**日均上榜只数**（不是涨幅）；
    #   `trend` = 后段 vs 前段日均（阈值 0.3 只）⇒ up/down/flat。
    mainline_ctx = None
    try:
        from app import mainline as _ml
        from app.industry_map import get_industry_map as _imap
        _ms = _ml.get_mainline_summary(days=10)
        if _ms.get("ok"):
            _items = [{
                "industry": m.get("industry"),
                "appear": m.get("appear"),          # "10/10" 出现率
                "avg": m.get("avg"),                # 日均上榜只数
                "recent": m.get("recent"),          # 后段日均
                "trend": m.get("trend"),            # up / down / flat
                "latest_count": m.get("latest_count"),
                "crowded": bool(m.get("crowded")),  # 拥挤（只减不加）
                "samples": [x.get("name") for x in (m.get("latest_stocks") or [])
                            if isinstance(x, dict)][:4],
            } for m in (_ms.get("mainlines") or [])[:5]]
            _rank = {it["industry"]: i + 1 for i, it in enumerate(_items)}
            _im = _imap() or {}
            # ★★ 2026-12-02 实测踩点：**「在不在主线榜」这个二分法不够用**。
            #   京东方被归类为「电子器件」（123 只的细分小类），而主线是
            #   「电子信息」（955 只）—— 两个都是同花顺的并列板块，不是上下级。
            #   只输出"不在主线内"，用户会觉得"系统根本没看我的票"。
            #   ⇒ 补上**当日该行业的 Top50 上榜只数**（含没进主线榜的）：
            #     0 只 = 确实没资金关注（这才是有效信息），不是"不知道"。
            _day_cnt = {}
            try:
                _ld = (_ms.get("dates") or [None])[-1]
                if _ld:
                    for _r in db.fetch(
                            "SELECT industry, stock_count FROM industry_mainline "
                            "WHERE date=%s", (_ld,)) or []:
                        _day_cnt[str(_r.get("industry"))] = int(_r.get("stock_count") or 0)
            except Exception:
                pass
            _mine = []
            for p in (positions_scan or []):
                c = str(p.get("code") or "")
                ind = _im.get(c)
                if not ind:
                    continue
                _mine.append({"code": c, "name": p.get("name"), "industry": ind,
                              "in_mainline": ind in _rank, "rank": _rank.get(ind),
                              "day_count": _day_cnt.get(ind, 0)})
            mainline_ctx = {"window": _ms.get("dates"), "items": _items,
                            "switches": (_ms.get("switches") or [])[:4],
                            "mine": _mine}
    except Exception as e:
        print(f"[decision-card] mainline failed: {e}")              # ASCII（铁律⑥）

    res = {
        "date": data.get("date"),
        "prev_tomorrow_watch": data.get("prev_tomorrow_watch"),
        "regime": reg,
        # ★ 2026-11-28：三个新观察器（为 None 时前端整块不渲染）
        "policy_pulse": pulse,
        "watch_radar": watch,
        "protocols": protos,
        "stance": {"level": stance[0], "total_cap": stance[1],
                   "single_cap": stance[2], "why": stance[3]},
        "environment": {"temperature": temp,
                        "emotion_verdict": emotion_verdict,
                        "emotion_detail": emotion_detail,
                        # ★★ 2026-11-30（做 ②）：并列的第二套市况口径 + 冲突说明。
                        #   均线口径（`regime` 字段）仍是 gate/权重的唯一事实源，**没动**；
                        #   这里只是让用户同时看到"指数口径"和"板块广度口径"。
                        "breadth_regime": _breadth_reg,
                        "regime_conflict": _regime_conflict(reg, _breadth_reg),
                        # ★★ 2026-12-01：隔夜外盘（日报/顶栏同源，纯展示不进决策链）
                        "overnight": _overnight,
                        # ★★★ 2026-12-01：连续值风格读数（比 `state` 三档更能用，
                        #   见上方 `_style` 处的回测依据）。纯展示，不进闸门。
                        "style": _style},
        # ★★★ 2026-12-02：今日主线（行业聚类）+ 我的持仓是否在主线内
        "mainline": mainline_ctx,
        # ★★ 2026-11-30（第 ③ 项）：高位拥挤概况（risk=high 时前端要显眼提示）
        "crowded_watch": ({"risk": _crowded.get("risk"),
                           "verdict": _crowded.get("verdict"),
                           "crowded_n": _crowded.get("crowded_n"),
                           "n_codes": _crowded.get("n_codes"),
                           "plates": (_crowded.get("plates") or [])[:6]}
                          if _crowded else None),
        # ★ 2026-09-27：`merged` = 合并买入清单（战法命中个股 × 闸门就绪度）。
        #   与 `whitelist`（仅战法名）/`candidates`（仅评分 Top3）并存，前端可择优渲染。
        # ★ 2026-12-13：`wide_base` = E2 宽基择时（未触发为 None ⇒ 前端不渲染）。
        #   它是**决策链条目**（进"买什么"），不是展示项；口径与回滚见 PLAN_E2_DECISION_CHAIN。
        "do": {"whitelist": wl, "candidates": candidates, "avoid": avoid,
               "merged": merged, "wide_base": (wide_base or None)},
        "how_much": {"total_cap": stance[1], "single_cap": stance[2]},
        "if_wrong": {"stop_rule": stop_rule, "retreating": retreating},
        # ★ 负面清单（今天要避开的）；空数组 ⇒ 前端不渲染该块
        "negatives": negatives,
        # ★ 2026-09-25（C1）：风险事件扫描结果 —— 含"扫过了但无命中"的状态，
        #   避免用户把"没有条目"误解成"没做这件事"。
        "risk_events": data.get("risk_events") or None,
        # ★★ 2026-09-27（P2-a）：春节「日历例外」—— 防御档下唯一有实证的可用窗口。
        #   节后第 1 个交易日收盘买入中证500/1000 ETF、持 3 日
        #   （中证500 扣 0.10% 双边成本 +1.65%，P=0.0144，17/20 为正；中证1000 +2.46%）。
        #   节前 21 天进入 pre 阶段预警（可提前布局）⇒ 解决"V 型反转初期无抓手"。
        #   ⚠️ **不修改**闸门条件 C / 仓位档位，仅为独立提示通道。
        #   `active=False`（非窗口期）时前端不渲染该块。
        "calendar_exception": cal_ex,
        "positions_scan": positions_scan,
        # ★ 2026-09-25（P2）：战法信号 × 行业交叉表 —— 回答"58 只信号分布在哪些行业"，
        #   并附**原始细分口径**（用户："融捷(锂)/焦作万方(电解铝)笼统归入有色/化工链条，
        #   分类口径要标注"）。零新增网络 + 30 分钟缓存；失败返回空结构。
        "signals_industry": signal_industry_cached(),
        # ★ 2026-09-25（用户需求 A）：战法质量 + **"为什么推送静默"的自解释**。
        #   决策卡"做什么"只显示"无白名单战法（推送静默）"⇒ 分不清是市场不对 / 战法坏了 /
        #   系统故障（三者处置完全不同）。此处把 `whitelist_state` 已算好的 stats/alerts
        #   叠加当前 regime 暴露出来。零新增计算 + 10 分钟缓存；失败返回空结构。
        "strategy_quality": strategy_quality_cached(),
    }
    _DC_CACHE.update({"ts": _now, "key": _today, "data": res})
    return res


# ══════════════════════════════════════════════════════════════════════
#  固定时点结论（★★ 2026-11-30）
# ══════════════════════════════════════════════════════════════════════
# 【为什么做】用户："哪些流程固定，直接固定时间触发即可，无需人工操作，
#   直接得出结论及应对策略"。
#   实测：**数据层早齐**（日批 62 任务 + 43 个常驻循环 + 观察器全部落库），
#   缺的是「结论只在决策卡里、且要人打开页面才算」，而午盘/尾盘根本没有结论刷新。
#   ⇒ 本函数把 `build_decision_card()` **已经算好的字段**串成一段话，
#     由 `scheduler.verdict_loop` 在 08:35 / 11:35 / 14:45 推送。
#
# 【纪律·三条】
#   ① **不新造判据**：所有字段来自决策卡，阈值/档位/止损规则都是各模块自己的定义
#      （项目红线：不造未经检验的闸门）
#   ② 必须标注"规则推论、非回测验证" —— 否则会被读成信号
#   ③ 缺字段就**跳过那一段**，绝不填 0 或猜（缺失 ≠ 中性）
_VERDICT_SLOTS = {
    "premarket": ("08:35", "盘前定调"),
    "midday": ("11:35", "午盘复核"),
    "close": ("14:45", "尾盘决断"),
}


def verdict_text(card: dict, slot: str = "premarket") -> str:
    """决策卡 → 一段可执行的结论（**纯规则拼接，无 LLM**）。"""
    if not card or card.get("error"):
        return ""
    hhmm, label = _VERDICT_SLOTS.get(slot, ("", "结论"))
    lines = ["**%s %s**" % (label, hhmm), ""]

    # ① 做不做（核心）
    st = card.get("stance") or {}
    if st.get("level"):
        _w = str(st.get("why") or "").strip()
        lines.append("**结论：%s**%s" % (st["level"], (" — " + _w) if _w else ""))

    # ② 市况：两套口径并列（②的成果）+ 冲突说明
    env = card.get("environment") or {}
    br = env.get("breadth_regime") or {}
    _bl = str(br.get("label") or "")
    if _bl and _bl != "未知" and br.get("up_ratio") is not None:
        lines.append("市况：均线 %s / 板块广度 %s（%d%% 板块上涨）"
                     % (card.get("regime") or "—", _bl,
                        round(float(br["up_ratio"]) * 100)))
    elif _bl or card.get("regime"):
        # ★ 2026-12-01 实测：新交易日**盘前** plate_daily_zz 还没落库 ⇒ 广度=未知。
        #   这时绝不能打"0% 板块上涨" —— 那会被读成"全市场都在跌"（实测踩到）。
        lines.append("市况：均线 %s / 板块广度 **未生成**（当日板块快照未落库）"
                     % (card.get("regime") or "—"))
    if env.get("regime_conflict"):
        lines.append("⚠ " + str(env["regime_conflict"]))

    # ②.5 风格读数（★★★ 2026-12-01 回测：`score` 比 `state` 有用得多）
    #   用 `state` 做"防御期空仓"是 −16.62%；用 `score` 做成长/红利轮动是 +303.96%。
    #   所以这里给**连续值 + 偏向**，让用户知道"该拿什么"，而不是只知道"别拿"。
    _st = env.get("style") or {}
    if _st.get("score") is not None:
        _sc = float(_st["score"])
        lines.append("风格：score %+.0f ⇒ 偏**%s**（%s 判定）"
                     % (_sc, _st.get("bias") or "—", _st.get("date") or "—"))

    # ②.6 今日主线（★★★ 2026-12-02 用户："不知道主线、题材方向；
    #      个股盯盘也是看到有感觉就加进去"）
    #   **这是"今天钱在炒什么"**，也是自选该不该加的依据：
    #   主线内的票才值得盯着，主线外的票涨了多半是随大流。
    #   ⚠️ 只陈述"资金扎堆在哪"，**不推荐买什么**（项目红线）。
    _ml = card.get("mainline") or {}
    _mits = _ml.get("items") or []
    if _mits:
        _arrow = {"up": "↑", "down": "↓", "flat": "→"}
        _seg = " · ".join(
            "%s %s只%s" % (i.get("industry"),
                           i.get("latest_count") or i.get("avg") or 0,
                           _arrow.get(i.get("trend"), ""))
            for i in _mits[:3])
        # 拥挤主线**只减不加**（`mainline` 的口径），必须显式提醒 ——
        # 否则用户看到"最强"就去追，正好接盘。
        _crowded = [i.get("industry") for i in _mits if i.get("crowded")]
        if _crowded:
            _seg += "（⚠ %s 已拥挤，只减不加）" % "、".join(_crowded[:2])
        lines.append("主线：" + _seg)
        # ★ 持仓与主线的关系 —— 用户真正想知道的"我这些票对不对"
        _mine = _ml.get("mine") or []
        if _mine:
            _in = [m for m in _mine if m.get("in_mainline")]
            _out = [m for m in _mine if not m.get("in_mainline")]
            if _in:
                # ★★ 2026-12-02 实测踩点：`in_mainline=True` 但 `day_count=0` 是
                #   **合法且重要**的状态 —— 例：金融行业 `appear=8/10`（近 10 日 8 天
                #   上榜）但**今天 0 只进 Top50** ⇒ 主线**已退潮**，不是在主线里。
                #   混在一起说"在主线内"会把退潮说成强势。
                _hot = [m for m in _in if (m.get("day_count") or 0) > 0]
                _fade = [m for m in _in if not (m.get("day_count") or 0) > 0]
                _parts = []
                if _hot:
                    _parts.append("、".join(
                        "%s·%s(今日%d只)" % (m["name"], m["industry"], m["day_count"])
                        for m in _hot[:3]))
                if _fade:
                    _parts.append("、".join(
                        "%s·%s(今日0只，主线已退潮)" % (m["name"], m["industry"])
                        for m in _fade[:2]))
                lines.append("持仓落点：%d/%d 在主线榜（%s）"
                             % (len(_in), len(_mine), "；".join(_parts)))
            else:
                lines.append("持仓落点：**%d 只全在主线外**" % len(_mine))
            # ★ 「Top50 上榜 N 只」是**有效信息**（0 只 = 确实没资金关注），
            #   而不是"系统不知道" —— 见 `_day_cnt` 处的实测踩点。
            if _out:
                lines.append("主线外：%s" % "、".join(
                    "%s（%s·当日Top50 %d只）"
                    % (m.get("name"), m.get("industry"), m.get("day_count") or 0)
                    for m in _out[:3]))

    # ③ 隔夜外盘（★★ 2026-12-01 用户："隔夜美股表现、A50、日韩这些数据也用上"）
    #   口径 = **自上次 A 股收盘以来**各品种累计涨跌（`macro.get_overnight_change`），
    #   不是"当日涨跌" —— 那才是真正会影响 A 股开盘的那部分。
    #   ★★ 踩点：不能纯按 |涨跌| 取前 5。实测 12-01 的排序是
    #     伦铜 -1.33% / 中国金龙 -1.27% / 纳指现货 +0.91% / 布伦特 -0.79% / 黄金 -0.74%
    #     ⇒ **A50(-0.49%) 和日经(+0.08%) 被挤出**，而 A50 恰恰是对 A 股开盘最直接的。
    #   ⇒ 先按「关键品种」固定取（A50 / 美股 / 日韩 / 恒科），再用异动大的补满。
    _ov = (env.get("overnight") or {}).get("items") or []
    if _ov:
        _by_key = {i.get("key"): i for i in _ov}
        _pick, _seen = [], set()
        for _k in ("a50", "nasdaq", "us_ixic", "us_spx", "us_dji",
                   "nikkei", "kospi", "hstech"):
            _it = _by_key.get(_k)
            if _it and _k not in _seen:
                _pick.append(_it)
                _seen.add(_k)
        for _it in _ov:                      # 异动大的补满（伦铜/人民币等）
            if len(_pick) >= 6:
                break
            if _it.get("key") not in _seen:
                _pick.append(_it)
                _seen.add(_it.get("key"))
        lines.append("外盘（隔夜）：" + " · ".join(
            "%s %+.2f%%" % (i.get("label"), float(i.get("pct") or 0))
            for i in _pick[:6]))

    # ③ 高位拥挤（只在 risk=high 时说，避免天天报警）
    cw = card.get("crowded_watch") or {}
    if cw.get("risk") == "high":
        lines.append("⚠ 高位拥挤：" + str(cw.get("verdict") or ""))

    # ④ 政策（有事件才说）
    for e in ((card.get("policy_pulse") or {}).get("events") or [])[:2]:
        _secs = "、".join(s.get("name") for s in (e.get("sectors") or [])[:4]
                          if s.get("name"))
        lines.append("政策：%s%s%s" % (e.get("actor") or "", e.get("theme") or "",
                                     (" → " + _secs) if _secs else ""))

    # ⑤ 候选（评分 Top3，仅"看什么"不是"买什么"）
    cands = ((card.get("do") or {}).get("candidates") or [])[:3]
    if cands:
        lines.append("候选：" + "、".join(
            ("%s %s" % (c.get("name") or c.get("code") or "",
                        c.get("total_score") or "")).strip() for c in cands))

    # ⑥ 盯盘关键位（前 3 只）
    #   ★ 2026-12-01 实测：新交易日盘前 `watch_level` 还没算 ⇒ R/S 全是 None，
    #     原样拼会输出 "RNone/SNone"（脏读数）。有值的才列，全无值时如实说"未生成"。
    items = ((card.get("watch_radar") or {}).get("items") or [])[:3]
    _with_lv = [i for i in items
                if i.get("resistance") is not None or i.get("support") is not None]
    if _with_lv:
        lines.append("盯盘：" + "；".join(
            "%s R%s/S%s" % (i.get("name") or i.get("code") or "",
                            i.get("resistance") if i.get("resistance") is not None else "—",
                            i.get("support") if i.get("support") is not None else "—")
            for i in _with_lv))
    elif items:
        lines.append("盯盘：%d 只，当日关键位**尚未生成**（等首次扫描）" % len(items))

    # ⑧★ 观察器判读（用户："还是不够，尤其是要结合观察器的内容"）
    #   只列 **alert / warn** 两块（需要动作 / 值得注意），`ok` 汇总成一句，
    #   `unavailable` 单独说明数量 —— 绝不把它当成"正常"（缺失≠中性）。
    try:
        from app.observer_digest import digest as _od
        _d = _od(card.get("date"))
        # ★ 2026-12-01：`info` 也要列 —— "风格分化 -8.3pp ⇒ 创业板强" 是有价值的
        #   判断依据，只汇总 `ok`（无异常）才是对的。
        for x in (_d.get("items") or []):
            if x.get("state") in ("alert", "warn", "info"):
                lines.append("%s%s：%s"
                             % ("⚠ " if x["state"] == "alert" else "· ",
                                x.get("label"), x.get("text")))
        _nok = int(_d.get("n_ok") or 0)
        if _nok:
            lines.append("其余 %d 项观察器正常" % _nok)
        # ★ 2026-12-01：说清**哪几项**取不到 —— "2 项取不到"和"2 项没检查"是两件事，
        #   盘前最常见的成因是当日数据还没落库（等日批/首次扫描），用户要能判断。
        _miss = [str(x.get("label")) for x in (_d.get("items") or [])
                 if x.get("state") == "unavailable"]
        if _miss:
            lines.append("（%s 当日数据未落库，未计入）" % "、".join(_miss))
    except Exception as e:
        print(f"[decision-card] observer digest failed: {e}")     # ASCII（铁律⑥）

    # ⑦ 错了怎么办（纪律，永不可省）
    iw = card.get("if_wrong") or {}
    if iw.get("stop_rule"):
        lines.append("纪律：" + str(iw["stop_rule"]))
    if iw.get("retreating"):
        lines.append("⚠ " + str(iw["retreating"]))

    lines.append("")
    lines.append("⚠️ 规则推论，**非回测验证**；不构成买卖建议。")
    return "\n".join(lines)
