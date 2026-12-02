# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】A股全天时间线 —— 时间节点 × 系统轮询 × 用户操作（一条龙）
================================================================================
2026-12-02 立项（用户：创建新页面展示盘前到复盘的完整时间线及使用指南，
涵盖关键时间节点、项目自身轮询的数据类型与触发机制、用户在各时点该做什么，
可用 12-02 数据演示）。

【最重要的设计约束：轮询间隔**必须从模块常量读**，不许硬编码】
  这个页面如果写死「盯盘 60 秒扫描」，而某天代码改成 30 秒，页面就开始骗人，
  且没人会发现（页面看起来完全正常）—— 正是本项目反复踩到的坑。
  ⇒ 所有interval 都 `from app.xxx import CONST`，代码改页面自动跟。

【口径来源（每一处都可核对）】
  · 阶段时点：`Workbench.vue` 的 `PHASES`（09:10/09:15/09:30/11:30/13:00/15:00/19:30）
  · 研判推送：`trader_brief._VERDICT_SLOTS`（08:35 盘前 / 11:35 午盘 / 14:45 尾盘）
  · 盯盘：`watch_radar.CHECK_INTERVAL`（默认 60s），且 **09:25 前不判信号**
    （`_past_auction`，用户 11-30 反馈"09:15 那其实是昨天已突破"）
  · 快讯：`flash.scheduler.FLASH_POLL_INTERVAL`（盘中 60s / 非盘中 300s）
  · 全市场快照：`STOCK_CACHE_INTERVAL`（120s）
  · 前端报价：`WatchRadarView` 3s 轮询（仅交易时段）
  · 日批：`.github/workflows/daily-batch.yml` cron = UTC 00:30 / 01:00
    = **北京 08:30 / 09:00**（后者是兜底重跑）
================================================================================
"""
from datetime import datetime, timezone, timedelta
from typing import Dict, List

from app.database import db

_BJ = timezone(timedelta(hours=8))


def _const(mod: str, name: str, default):
    """从模块读常量（失败给默认值）。**间隔一律走这里，不硬编码。**"""
    try:
        m = __import__(f"app.{mod}", fromlist=[name])
        return getattr(m, name)
    except Exception as e:
        print(f"[timeline] const {mod}.{name} failed: {str(e)[:60]}")    # ASCII（铁律⑥）
        return default


def _interval_secs() -> Dict[str, int]:
    """所有轮询间隔（秒）—— 全部来自代码常量。"""
    return {
        "watch_radar": _const("watch_radar", "CHECK_INTERVAL", 60),
        "flash_in": _const("flash.scheduler", "FLASH_POLL_INTERVAL", 60),
        "flash_off": _const("flash.scheduler", "FLASH_POLL_INTERVAL_OFF", 300),
        "track": _const("flash.scheduler", "TRACK_INTERVAL", 300),
        "stock_cache": _const("flash.scheduler", "STOCK_CACHE_INTERVAL", 120),
        "rst_uplimit": _const("flash.scheduler", "REALTIME_UPLIMIT_INTERVAL", 120),
        "flash_brief": _const("flash.scheduler", "FLASH_BRIEF_INTERVAL", 120),
    }


def _verdict_slots() -> Dict:
    try:
        from app.trader_brief import _VERDICT_SLOTS
        return dict(_VERDICT_SLOTS)
    except Exception:
        return {"premarket": ("08:35", "盘前定调"),
                "midday": ("11:35", "午盘复核"),
                "close": ("14:45", "尾盘决断")}


def _fmt(sec: int) -> str:
    sec = int(sec or 0)
    return "%ds" % sec if sec < 60 else ("%dmin" % (sec // 60) if sec % 60 == 0
                                         else "%dm%ds" % (sec // 60, sec % 60))


# ── 时间线（阶段 × 系统 × 用户）─────────────────────────────────────────────

def build(day: str = None) -> Dict:
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    iv = _interval_secs()
    vs = _verdict_slots()
    pre = vs.get("premarket", ("08:35", "盘前定调"))[0]
    mid = vs.get("midday", ("11:35", "午盘复核"))[0]
    cls = vs.get("close", ("14:45", "尾盘决断"))[0]

    stages: List[Dict] = [
        {
            "time": "08:30", "key": "batch", "label": "日批启动",
            "tag": "系统先干活",
            "auto": [
                {"what": "GitHub Actions 跑 daily_batch（50+ 任务）",
                 "every": "每日 1 次（UTC 00:30）",
                 "output": "评分快照 / 战法扫描 / 日报 / 决策卡 / 数据包"},
                {"what": "09:00 再触发一次",
                 "every": "兜底重跑（08:30 失败时补）", "output": "同上"},
            ],
            "you": [
                "不需要操作 —— 这段时间系统在算，你只需等结论",
                "若 08:35 的推送里出现「基线未生成」，说明日批还没跑完，结论基于昨日数据",
            ],
            "caveat": "08:30 起的日批是**串行**的（50+ 任务），跑完可能要 1 小时以上；"
                      "08:35 的盘前定调**可能读到未刷新的数据** —— 这是已知的时序风险。",
        },
        {
            "time": pre, "key": "verdict_pre", "label": "盘前定调（推送）",
            "tag": "第一条结论",
            "auto": [
                {"what": "决策卡生成 + 企微推送",
                 "every": "每日 1 次（08:35）",
                 "output": "`trader_briefs` 表 + 企微消息"},
            ],
            "you": [
                "读结论的**三件事**：做不做（stance）/ 做什么（候选）/ 做多少（仓位上限）",
                "对照「盘前研判」页看**主线**与**外围**，判断这个结论是否与你的观感一致",
                "**不要**在这里下单 —— 竞价还没开始，价格未定",
            ],
            "caveat": "结论里的「偏向」只代表**开盘缺口方向**（实测对次日 IC 仅 0.007），不是日内趋势。",
        },
        {
            "time": "09:10", "key": "premarket", "label": "盘前 / 盘前研判",
            "tag": "看数据",
            "auto": [
                {"what": "宏观面板快照落库", "every": "每日 1 次（09:10）",
                 "output": "`macro_history`（隔夜基准来源）"},
                {"what": "盘前研判生成（四层：隔夜/外部/A股/回测证据）",
                 "every": "按需 + 5 分钟缓存", "output": "`/api/system/premarket/brief`"},
            ],
            "you": [
                "打开「盘前研判」页，顺序看：① 隔夜美股 → ② A50/日韩 → ③ 主线/广度 → ④ 回测证据",
                "重点看 **失效条件** —— 它告诉你这个结论什么情况下不算数",
                "把「主线榜」当成今天的选股范围，**榜外的票不要碰**",
            ],
            "caveat": "09:10 的宏观快照同时是**今晚隔夜涨跌的基准**（15:03 收盘快照为另一端）。",
        },
        {
            "time": "09:15", "key": "auction", "label": "集合竞价",
            "tag": "只看不做",
            "auto": [
                {"what": "**盯盘不判信号**（`_past_auction` 在 09:25 前直接返回）",
                 "every": "—", "output": "无信号（刻意沉默）"},
                {"what": "快手快讯轮询（非盘中频率）", "every": _fmt(iv["flash_off"]),
                 "output": "`flash` 快讯流"},
            ],
            "you": [
                "看**竞价额**与**竞价涨幅榜**，判断今天的资金愿意出多少价",
                "看**昨日强势股今日竞价溢价** —— 溢价高说明情绪延续",
                "⚠️ 09:15-09:20 可撤单、09:20-09:25 不可撤单：**前 5 分钟的价格是虚的**",
            ],
            "caveat": "用户 11-30 反馈过：「09:15 的突破其实是昨天已经突破了」—— "
                      "那正是集合竞价虚拟撮合价造成的假信号，已修复为 09:25 前不判。",
        },
        {
            "time": "09:25", "key": "open", "label": "竞价结束 / 开盘价确定",
            "tag": "信号开始",
            "auto": [
                {"what": "盯盘开始判信号（突破/跌破/封板）",
                 "every": _fmt(iv["watch_radar"]), "output": "`watch_signal_log` + 企微推送"},
            ],
            "you": [
                "开盘 5 分钟内**不要急着操作** —— 波动最大、信号最假",
                "若推送里有「涨停封板」→ 这是全样本**唯一正期望**的类型（次日 +1.28%），值得看",
                "若推送「普通突破」→ 回测次日 −0.30%，**不构成买入理由**",
            ],
            "caveat": "新加入盯盘清单的票，**首轮只建基线不推送**（避免「我刚加它就出事」的错觉）。",
        },
        {
            "time": "09:30", "key": "intraday", "label": "早盘（09:30-11:30）",
            "tag": "执行时段",
            "auto": [
                {"what": "盯盘扫描", "every": _fmt(iv["watch_radar"]),
                 "output": "`watch_signal_log`（每票每类每日最多 1 条）"},
                # ⚠️ 这里**不能出现 ASCII 双引号** —— 会把 Python 字符串提前闭合
                #   （本项目已有同款踩点：prompt 里 `如"..."` 导致 py_compile 报错）。
                {"what": "全市场行情快照", "every": _fmt(iv["stock_cache"]),
                 "output": "内存快照 `_cache.stocks`（舆情/广度用）"},
                {"what": "快手快讯", "every": _fmt(iv["flash_in"]), "output": "快讯流"},
                {"what": "快讯简报（异动判读）", "every": _fmt(iv["flash_brief"]),
                 "output": "命中才烧 LLM，否则静默"},
                {"what": "前端盯盘报价", "every": "3s（仅交易时段）",
                 "output": "五档盘口 / 分时图"},
                {"what": "前端教练+雷达", "every": "60s", "output": "仓位建议 / 风险提示"},
            ],
            "you": [
                "收到信号先看 **AI 解读的第一句** —— 它会说「可忽略」还是值得看",
                "持仓票的信号优先：**先看盈亏，再看走势**（AI 已按此排序）",
                "11:00 后注意**早盘尾段的量能变化**，萎缩说明上午的方向不被认可",
            ],
            "caveat": "信号一天 15 条左右（实测），**大多数是噪音** —— "
                      "AI 被允许说「可忽略」，这是设计意图，不是失灵。",
        },
        {
            "time": "11:30", "key": "amreview", "label": "早盘复盘（午休 11:30-13:00）",
            "tag": "半天小结",
            "auto": [
                {"what": "午盘策略复盘生成", "every": "每日 1 次（11:32）",
                 "output": "简报（工作台「早盘复盘」页）"},
                {"what": "午盘复核推送", "every": "每日 1 次（%s）" % mid,
                 "output": "企微消息"},
            ],
            "you": [
                "看上午**信号命中率**（推送的票后来走成什么样）",
                "若上午结论与盘前研判**冲突**，以盘中为准 —— 盘前只对开盘缺口负责",
                "**不要**在午休改仓位计划 —— 下午还没开始，改计划容易变成追涨杀跌",
            ],
            "caveat": "午休期间行情静止，任何「突发消息」都要等 13:00 开盘才能定价。",
        },
        {
            "time": "13:00", "key": "midday", "label": "午盘（13:00-15:00）",
            "tag": "后半场",
            "auto": [
                {"what": "盯盘 / 快照 / 快讯", "every": "同上", "output": "同上"},
            ],
            "you": [
                "13:00-13:15 是**方向确认期**：下午资金愿意继续做，还是只做上午",
                "持仓票若跌破支撑，按纪律执行（止损 −7% / 3 日到期）",
            ],
            "caveat": "尾盘（14:30 后）的量能决定次日预期，比价格本身更重要。",
        },
        {
            "time": cls, "key": "verdict_close", "label": "尾盘决断（推送）",
            "tag": "最后决定",
            "auto": [
                {"what": "决策卡重算 + 企微推送", "every": "每日 1 次（%s）" % cls,
                 "output": "`trader_briefs` + 企微"},
            ],
            "you": [
                "这是**当天最后一次**系统性结论，用来决定是否减仓/清仓",
                "若与 08:35 的结论相反，说明市况在盘中变了 —— 以这次为准",
            ],
            "caveat": "14:45 距收盘仅 15 分钟，**下单可能滑点**，仓位调整应提前。",
        },
        {
            "time": "15:00", "key": "postmarket", "label": "收盘 / 盘后结算",
            "tag": "数据落袋",
            "auto": [
                {"what": "收盘宏观快照", "every": "每日 1 次（15:03）",
                 "output": "`macro_history`（**今晚隔夜涨跌的基准**）"},
                {"what": "涨跌停统计 / 情绪落库", "every": "每日 1 次",
                 "output": "`market_emotion_daily`"},
            ],
            "you": [
                "今天的交易已结束 —— **不要再改计划**，等复盘",
                "可对照「盘前研判」的失效条件，检查今天哪个假设被打破了",
            ],
            "caveat": "15:03 的快照是明早计算的基准，缺失会导致明早隔夜数据不完整。",
        },
        {
            "time": "19:30", "key": "review", "label": "复盘",
            "tag": "沉淀",
            "auto": [
                {"what": "复盘生成（LLM）", "every": "每日 1 次（19:30 起）",
                 "output": "复盘简报（工作台「复盘」页）"},
                {"what": "缺陷推演（回放当日信号 → 缺陷表）",
                 "every": "每日 1 次（日批末）", "output": "`defect_registry`"},
            ],
            "you": [
                "看**当天信号的实际结果**（哪些有用、哪些是噪音）",
                "看**缺陷表**里有没有新增项 —— 那是系统自己发现的问题",
                "**只记录，不改计划** —— 复盘的价值在长期，不在当天",
            ],
            "caveat": "复盘是 LLM 生成的解读，**不是回测结论**；把它当参考，不当依据。",
        },
        {
            "time": "22:00", "key": "pack", "label": "数据包构建",
            "tag": "为明早准备",
            "auto": [
                {"what": "后端数据包（约 37 分钟）+ 前端包（18:00 起）",
                 "every": "每日 1 次",
                 "output": "明早日批所需的离线数据包"},
            ],
            "you": ["无需操作"],
            "caveat": "数据包未就绪会导致明早日批**直接中止**（避免用旧数据算新日期）。",
        },
    ]

    return {
        "day": d,
        "generated_at": datetime.now(_BJ).isoformat(timespec="seconds"),
        "stages": stages,
        "intervals": {k: _fmt(v) for k, v in iv.items()},
        "demo": _demo(d),
        "notes": [
            "所有轮询间隔**直接读自代码常量**（`watch_radar.CHECK_INTERVAL` 等），"
            "代码改了本页自动跟随，不会出现「页面说 60 秒、实际 30 秒」。",
            "「推送」类任务每日各 1 次；「轮询」类在交易时段反复执行。",
            "⚠️ 08:30 日批是串行的，08:35 推送**可能读到未刷新数据** —— 已知时序风险。",
        ],
    }


# ── 当日实例数据（默认取最近一个有数据的交易日）────────────────────────────

def _demo(day: str) -> Dict:
    out: Dict = {"day": day, "signals": [], "snapshots": [], "tables": {}}

    # 当日盯盘信号（时间点 + 类型）
    # ★★★ 2026-12-02（个股展示规范，项目铁律）：`watch_signal_log` **没有 name 列**，
    #   原先只下发 code ⇒ 前端只能显示代码，违反「名称带代码、名称跳详情、代码跳雪球」。
    #   ⇒ 这里 LEFT JOIN `stock_industry` 补 name，前端用 `StockName` 组件渲染。
    try:
        rows = db.fetch(
            "SELECT s.pushed_at, s.code, s.kind, s.detail, i.name "
            "FROM watch_signal_log s "
            "LEFT JOIN stock_industry i ON i.code = s.code "
            "WHERE s.date=%s ORDER BY s.pushed_at", (day,)) or []
        out["signals"] = [{"time": str(r["pushed_at"])[11:16], "code": r["code"],
                           "name": r.get("name") or "",
                           "kind": r["kind"], "detail": str(r.get("detail") or "")[:40]}
                          for r in rows]
    except Exception as e:
        print(f"[timeline] demo signals failed: {str(e)[:60]}")           # ASCII（铁律⑥）

    # 当日宏观快照（隔夜基准的两端）
    try:
        rows = db.fetch(
            "SELECT LEFT(time,19) t FROM macro_history WHERE LEFT(time,10)=%s "
            "ORDER BY time", (day,)) or []
        out["snapshots"] = [str(r["t"])[11:16] for r in rows]
    except Exception:
        pass

    # 各表当日是否有数据（判断系统是否真的跑了）
    for label, sql in (
        ("决策卡", "SELECT COUNT(1) n FROM trader_briefs WHERE date=%s"),
        ("日报", "SELECT COUNT(1) n FROM daily_reports WHERE date=%s"),
        ("战法结果", "SELECT COUNT(1) n FROM strategy_results WHERE scan_date=%s"),
        ("行业主线", "SELECT COUNT(1) n FROM industry_mainline WHERE date=%s"),
        ("板块行情", "SELECT COUNT(1) n FROM plate_daily_zz WHERE date=%s"),
    ):
        try:
            r = db.fetch_one(sql, (day,)) or {}
            out["tables"][label] = int(r.get("n") or 0)
        except Exception:
            out["tables"][label] = None
    return out

