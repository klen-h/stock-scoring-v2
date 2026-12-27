# -*- coding: utf-8 -*-
"""
================================================================================
个股分时盯盘（2026-11-28）
================================================================================
【用户需求原文】
  "需要新增个股分时盯盘功能，支持同时实时监控不超过 5 只个股，确保低资源占用与
   稳定运行。核心要求：自动标注每只个股当天的支撑位和阻力位，用于实时交易决策，
   并兼顾做T（日内高抛低吸）功能。需能识别并提示关键盘口信号，例如某价位出现
   大额压单（如几十万手卖单）、突破阻力位或跌破支撑位时及时触发通知，避免出现
   突破关键价位后未收到提醒的情况。"

【例证】京东方Ａ（000725）：11-26 收 4.50、该价位有大量卖单压着；11-27 突破 4.50
  后一路走高（实测收 4.80，最高 4.85，昨收 4.50，卖五档比买五档多 14.8 万手）。
  ⇒ 若「阻力=昨收」的判据在，11-27 早盘就能收到突破 4.50 的推送。

【功能范围（明确边界）】
  ✅ 盘中实时盯盘：突破阻力 / 跌破支撑 / 涨停 / 跌停
     ★ 2026-12-22：压单/托单不再作为提醒信号（过频且阈值未校准），仅展示五档盘口
  ✅ 自动标注当日支撑/阻力（规则见下）
  ✅ 企微推送（每只票每类信号每日至多 1 次；只推 PUSH_KINDS 重要信号）
  ❌ **不给买卖指令**：只陈述"发生了什么"，不说"该买该卖"
  ❌ 不改评分、不进闸门、不碰模拟盘
  ❌ 不做回测验证（阈值是经验值，未校准 —— 与 tier_alert 同纪律，必须写在推送里）

【支撑/阻力标注规则（v1，明确可复现）】
  阻力 R = **昨收价**
    · 依据：昨日收盘是当日最强的心理位；昨日在该价位堆积的卖单会延续到今日
      （京东方Ａ 11-26 收 4.50 且卖压重 → 11-27 的 R 就是 4.50）
  支撑 S = min(昨收, 近 5 日最低)
    · 依据：跌破昨收后，下方要看的是近 5 日低点，而不是凭空画线
  盘口阻力/支撑（实时补充，不落库）
    · 卖五档中**挂单量最大**的档位价 = 盘口阻力
    · 买五档中**挂单量最大**的档位价 = 盘口支撑

【提醒触发条件（明确）】
  · breakout   现价 ≥ R × (1 + 0.3%)            —— 突破阻力
  · breakdown  现价 ≤ S × (1 − 0.3%)            —— 跌破支撑
  · wall_ask   某卖档挂单 ≥ max(20万手, 每分钟均量×3) 且**连续 2 次快照都在**
  · wall_bid   某买档挂单 ≥ 同上阈值            且**连续 2 次快照都在**
  ⚠️ 压单必须连续 2 次快照 —— 盘口挂单随时可撤，单次快照的"几十万手"经常是
     幌骗（spoofing），不设这一条会天天误报。

【低资源约束】
  · 硬上限 20 只（`WATCH_MAX_CODES`，超出拒绝登记）—— ★ 2026-11-29（用户："腾讯限流
     不关只数，别限制最多5个"）从 5 放开到 20：扫描盘口是 **1 个请求拼 N 个 code**
     （`get_depth_batch`），60 秒一轮的请求数不随 N 增长；前端分时每只 1 请求/轮、
     间隔已随只数自适应。20 只是防呆上限（防手滑登记几百只），不是性能边界。
  · ★ 同日（用户："自定义清单和持仓是可以共存的"）：清单语义改为**手动 ∪ 持仓**
    （合并去重、手动优先、总数 ≤ MAX_CODES），替代 11-28 的"手动非空只盯手动"。
  · 单次扫描 = **1 个 HTTP 请求**（多 code 拼一个 `q=`），60 秒一次
  · 关键位每天只算一次并落库；盘中只读表 + 内存比对
================================================================================
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.database import db

_T_TARGET = "watch_target"
_T_LEVEL = "watch_level"
_T_LOG = "watch_signal_log"
# ★★ 2026-12-13（用户："高置信候选值得自动加入盯盘吗？跟现在的区分开，切换 tab 查看"）：
#   候选池**独立通道** —— 不混进 watch_target。
#   理由（实测）：手动清单 20 只已满，其中 5 只就是候选池的票，持仓被挤到 0 只。
#   候选是**事件型**（T+3 到期即失效）/ 手动是**长期型**，混在一起必然互相挤占。
_T_ROTATION = "watch_rotation"
# ★ 2026-12-20（用户："对消息映射的个股添加标记，类似题材轮动的候选池一样"）：
#   金十消息映射独立候选池（T+3 到期、独立名额、可移除/移入手动、进扫描与推送）。
#   与题材候选池一样不挤占手动/持仓名额，但两者是不同通道。
_T_NEWS = "watch_news"
# ★ 2026-12-22（用户："个股盯盘再加一个 tab，内容是日报中的缩量启动形态，最多 15 个，
#   没有过期的说法，我手动移除就行"）：日报形态候选独立池（数据源 = pattern_scan_daily，
#   与盘后简报 `_render_pattern_md` 同源）。**无到期**：不按 T+N 自动移出，只由用户手动移除；
#   不挤占手动/持仓名额，名额独立上限 15。
_T_PATTERN = "watch_pattern"
_BJ = timezone(timedelta(hours=8))
_READY = False
# 清单短缓存（★ 2026-11-29）：`list_targets()` 要查两张表（远程库单次往返 0.3~0.9s），
# 3 秒级价格轮询绝不能每次都查 ⇒ 10 秒兜底；增删时主动失效（见 add/remove_target）。
_TARGET_CACHE = {"ts": 0.0, "data": []}
_TARGET_TTL = 10.0

# ★★ 2026-12-13（用户："现在个股盯盘最多20只，有点不够了"）：20 → 30。
#   原注释已明确 20 只是**防呆上限、不是性能边界**：
#     盘口扫描 1 个请求拼 N 个 code（请求数不随 N 增长）；分时图是浏览器直连腾讯、
#     折叠的卡不挂分时 ⇒ 不吃后端出口流量。
#   仍保留上限（防手滑登记几百只），但 min() 封顶从 20 放宽到 30。
MAX_CODES = max(1, min(30, int(os.environ.get("WATCH_MAX_CODES") or 30)))
# 候选池独立名额（不与手动/持仓抢位）
ROTATION_MAX = max(1, min(20, int(os.environ.get("WATCH_ROTATION_MAX") or 15)))
# 候选有效期：信号日 + N 个**交易日**（回测口径 T+3）
ROTATION_HOLD_DAYS = max(1, min(10, int(os.environ.get("WATCH_ROTATION_HOLD") or 3)))
# 消息映射候选池（独立名额，展示/扫描上限；库内保留当日全部映射记录）
NEWS_MAX = max(1, min(20, int(os.environ.get("WATCH_NEWS_MAX") or 15)))
NEWS_HOLD_DAYS = max(1, min(10, int(os.environ.get("WATCH_NEWS_HOLD") or 3)))
# ★ 2026-12-22：日报「缩量启动形态」候选池上限（无到期，只手动移除）
PATTERN_MAX = max(1, min(20, int(os.environ.get("WATCH_PATTERN_MAX") or 15)))
# ★★ 2026-12-26（用户："交易总览的做对了没有模块…不知道建仓的各个个股的买点与当前涨跌情况，
#   同时加入到个股盯盘，位置放在首 tab，功能跟我的盯盘一样，分时图加多一个该股的已经发生的
#   买卖做t点位标识"）：**建仓个股独立通道** —— 数据源 = t_trade_exec 的模拟底仓
#   `t_sim_positions`（status='holding'），带建仓买点 open_price / 建仓日 / 股数；
#   与手动/持仓、候选池名额独立，不挤占 watch_target。首 tab 展示，卡片功能同「我的盯盘」。
BUILT_MAX = max(1, min(40, int(os.environ.get("WATCH_BUILT_MAX") or 30)))
PUSH_ENABLED = (os.environ.get("WATCH_RADAR_PUSH") or "1").strip() != "0"
CHECK_INTERVAL = max(30, int(os.environ.get("WATCH_RADAR_INTERVAL_SEC") or 60))
# ★★ 2026-12-22（用户："个股盯盘的信息提醒有点频繁了，只需要提醒比较重要的即可"）：
#   只保留**关键价位 / 封板**类实质信号进入去重、落库与企微推送：
#     breakout 突破阻力 / breakdown 跌破支撑 / limit_up 涨停 / limit_down 跌停
#   wall_ask 压单 / wall_bid 托单属盘口挂单噪音（阈值未校准、易幌骗），
#   不再产生信号、不再推送 —— 但五档盘口本身仍在分时面板照常展示，信息不丢。
#   可用 WATCH_RADAR_PUSH_KINDS 逗号分隔覆盖，留空=用默认四类。
_ALL_SIGNAL_KINDS = ("breakout", "breakdown", "limit_up", "limit_down",
                     "wall_ask", "wall_bid")
_DEFAULT_PUSH_KINDS = ("breakout", "breakdown", "limit_up", "limit_down")
_env_kinds = (os.environ.get("WATCH_RADAR_PUSH_KINDS") or "").strip()
PUSH_KINDS = tuple(k.strip() for k in _env_kinds.split(",")
                   if k.strip() in _ALL_SIGNAL_KINDS) or _DEFAULT_PUSH_KINDS

BREAK_PCT = 0.003          # 突破/跌破幅度 0.3%
WALL_ABS = 200000          # 压单绝对阈值：20 万手
WALL_RATIO = 3             # 相对阈值：每分钟均量 × 3

# 压单连续性内存（防幌骗）：{code: {"ask": (价,量), "bid": (价,量)}}
_last_wall: Dict[str, Dict] = {}


def _now() -> str:
    return datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S")


def ensure_tables() -> None:
    global _READY
    if _READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T_TARGET} (
            code TEXT PRIMARY KEY,
            name TEXT,
            added_at TEXT
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T_LEVEL} (
            date TEXT, code TEXT,
            support REAL, resistance REAL,
            s_src TEXT, r_src TEXT,
            detail_json TEXT, created_at TEXT,
            PRIMARY KEY (date, code)
        )
    """)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T_LOG} (
            date TEXT, code TEXT, kind TEXT,
            price REAL, detail TEXT, pushed_at TEXT,
            PRIMARY KEY (date, code, kind)
        )
    """)
    # ★ 2026-12-13：候选池盯盘（独立通道）。带影子跟踪字段 ——
    #   入场价按**信号日次日开盘**（与回测口径一致），到期后记 T+1/T+3 收益，
    #   用来累积分样本、判断是否够格进模拟盘（见 sync_rotation 注释）。
    # ★★ 2026-12-13（用户："进入条件是不是带徽章的？有没有标记，比如启动+吸筹"）：
    #   原表只有 stage（题材阶段）⇒ **"为什么进池"这条信息丢了**：
    #   high_conf 是「题材启动 **或** 主力吸筹」的**并集**，只看 stage 无法分辨
    #   这只票是走启动进来（stage=启动）还是走吸筹进来（stage=主升+phase=吸筹）。
    #   ⇒ 补 phase（主力阶段）+ reason（入选理由，落库时算好，前端直接用）。
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T_ROTATION} (
            date TEXT, code TEXT, name TEXT, plate TEXT,
            stage TEXT, phase TEXT, reason TEXT,
            priority REAL, expire_date TEXT,
            entry_price REAL, latest_price REAL,
            t1_pct REAL, t3_pct REAL,
            created_at TEXT,
            PRIMARY KEY (date, code)
        )
    """)
    # 已有表不会因 CREATE IF NOT EXISTS 自动加列（同 lidaxiao_views 的写法）
    for _col in ("phase", "reason"):
        try:
            db.fetch_one(f"SELECT {_col} FROM {_T_ROTATION} LIMIT 1")
        except Exception:
            try:
                db.execute(f"ALTER TABLE {_T_ROTATION} ADD COLUMN {_col} TEXT")
            except Exception as e:
                print(f"[watch-radar] add column {_col} failed: {str(e)[:70]}")   # ASCII
    # ★ 2026-12-15：用户手动「移除」标记（软删除：同日重新 sync 不会把它复活）
    try:
        db.fetch_one(f"SELECT removed FROM {_T_ROTATION} LIMIT 1")
    except Exception:
        try:
            db.execute(f"ALTER TABLE {_T_ROTATION} ADD COLUMN removed INTEGER DEFAULT 0")
        except Exception as e:
            print(f"[watch-radar] add column removed failed: {str(e)[:70]}")   # ASCII
    # ★ 2026-12-20：消息映射候选池（标记字段：theme/direction/group_name/reason/tags）。
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T_NEWS} (
            date TEXT, code TEXT, name TEXT,
            theme TEXT, direction TEXT, group_name TEXT, industry TEXT, note TEXT,
            reason TEXT, priority REAL, expire_date TEXT,
            removed INTEGER DEFAULT 0, created_at TEXT,
            PRIMARY KEY (date, code)
        )
    """)
    # ★ 2026-12-22：日报缩量启动形态候选池（无到期；软删除只由用户手动移除）。
    #   code 主键 ⇒ 同一只票只保留一份，重复同步更新其形态数据但不复活 removed。
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_T_PATTERN} (
            code TEXT PRIMARY KEY, name TEXT,
            signal_date TEXT, launch_date TEXT,
            launch_pct REAL, vol_ratio REAL, pullback_ret REAL, surge REAL,
            price REAL, board TEXT, industry TEXT, score INTEGER,
            removed INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT
        )
    """)
    _READY = True


# ────────────────────────── 盯盘清单（≤5） ──────────────────────────
def _manual_targets() -> List[Dict]:
    """**只读表**（用户显式添加的），不含持仓兜底。"""
    ensure_tables()
    try:
        rows = db.fetch(f"SELECT * FROM {_T_TARGET} ORDER BY added_at") or []
    except Exception as e:
        print(f"[watch-radar] list targets failed: {str(e)[:80]}")
        return []
    return [dict(r) for r in rows]


def _portfolio_targets(limit: int = None) -> List[Dict]:
    """持仓兜底（★ 2026-11-28，用户："个股盯盘默认取我的持仓"）。

    ⚠️ **必须走 `portfolio_where()`**：`user_portfolio` 是多用户表，
       全表读会把别的账号持仓混进来（`coach/rules.py` 与 `daily_report.py`
       都为此写过注释，属项目已知坑）。
    ⚠️ 按 `created_at ASC`（先建的在前）+ code 去重，最多 `MAX_CODES` 只。
    """
    try:
        from app.portfolio_scope import portfolio_where
        w, p = portfolio_where()
        rows = db.fetch(
            f"SELECT code, name, shares, cost, created_at FROM user_portfolio {w} "
            f"ORDER BY created_at ASC", p) or []
    except Exception as e:
        print(f"[watch-radar] portfolio read failed: {str(e)[:70]}")
        return []
    out, seen = [], set()
    for r in rows:
        c = str(r.get("code") or "").strip()[:6]
        if not c or c in seen:
            continue
        seen.add(c)
        out.append({"code": c, "name": str(r.get("name") or ""),
                    "added_at": r.get("created_at"), "source": "portfolio",
                    # ★★ 2026-12-01（用户："让 AI 像真人盯盘"，持仓视角）：
                    #   成本/股数必须随清单带下去 —— 同一条"跌破支撑"，
                    #   持仓票是"到我成本了"，自选票只是"它跌了"，含义完全不同。
                    "cost": float(r.get("cost") or 0),
                    "shares": float(r.get("shares") or 0)})
        if len(out) >= (limit or MAX_CODES):
            break
    return out


def list_targets() -> List[Dict]:
    """盯盘清单 = **手动清单 ∪ 持仓**（两者共存，手动去重后持仓补位；总数 ≤ MAX_CODES）。

    ★ 2026-11-29（用户："自定义清单和持仓是可以共存的"）：替代 11-28 的
      "手动非空只盯手动" 语义 —— 手动项是"额外重点关注的"，不该把持仓挤出盯盘。
      · 合并去重：同一只票手动清单优先（source=manual）
      · 总数超 MAX_CODES 时**手动项排前**（显式意图优先），持仓按 created_at 补位
      · 手动清单为空 ⇒ 纯持仓（原兜底行为不变）
    ★ 2026-12-13：候选池**不在这个清单里**（见 `rotation_targets`）——
      两套通道独立计数，互不挤占。
    """
    manual = _manual_targets()
    for r in manual:
        r["source"] = "manual"
    seen = {str(r.get("code")) for r in manual}
    port = [p for p in _portfolio_targets() if str(p.get("code")) not in seen]
    return (manual + port)[:MAX_CODES]


# ─────────────────── 候选池盯盘（★ 2026-12-13，独立通道）───────────────────
def _future_trading_days(day: str, n: int) -> List[str]:
    """从 day（含）往后取 n 个已知交易日。用 sh000001 日线日期做日历。"""
    try:
        rows = db.fetch(
            "SELECT DISTINCT date FROM backtest_prices "
            "WHERE code='sh000001' AND date >= %s ORDER BY date LIMIT %s",
            (day, n)) or []
        return [str(r["date"])[:10] for r in rows]
    except Exception:
        return []


def _expire_date_n(day: str, hold_days: int) -> str:
    """到期日 = 信号日**之后**第 hold_days 个交易日。"""
    try:
        base = datetime.strptime(str(day)[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return str(day)[:10]
    from app.flash import rules as _fr
    d, cnt = base, 0
    for _ in range(60):                       # 防死循环（极端假日历失效）
        d += timedelta(days=1)
        try:
            ok = bool(_fr.is_trading_day(d))
        except Exception as e:
            print(f"[watch-radar] calendar failed, weekend fallback: {str(e)[:60]}")
            ok = d.weekday() < 5
        if ok:
            cnt += 1
            if cnt >= max(1, int(hold_days)):
                break
    return d.strftime("%Y-%m-%d")


def _expire_date(day: str) -> str:
    """到期日 = 信号日**之后**第 ROTATION_HOLD_DAYS 个交易日（T+3 收盘口径）。

    ★★ 2026-12-15 修（用户："002277 到期应该是 12-17 而不是 12-20"）：
      旧实现用 `backtest_prices` 里**未来日期**去数；最新交易日之后还没落库 ⇒ 数不够
      ⇒ 退回 `+ HOLD_DAYS*2 自然日`（12-14 + 6 = 12-20，**是周日**）。
      而且 `ds[HOLD-1]` 含信号日本身 ⇒ 实际是 T+2，少一天。
      ⇒ 改为用**交易日历**直接往后数（不依赖日线是否已落库）。
      核验：12-14 → 12-17（12-15/16/17）；12-11 → 12-16（12-14/15/16）。
    """
    return _expire_date_n(day, ROTATION_HOLD_DAYS)


def _resolve_rotation_day(day: str = None) -> str:
    """候选池补跑的**数据日**口径（★ 2026-12-13 修休市日点按钮得到空池）。

    ★ 根因：日批传的是 `latest_completed_trading_day()`（12-11），但前端「↻ 同步当日候选」
      不传 day ⇒ 原实现 `day or datetime.now()` 把**自然日今天**（周日 12-13）喂给题材库
      ⇒ `tr.stage(周日)` 无数据 ⇒ 候选 0 只。实测同一时刻：
          12-13 → 0 只 ｜ 12-11 → 20 只 / 高置信 9 只
      ⇒ 不是"没有候选"，是**日期喂错了**。

    规则：
      1. 缺省 → 最近**已完成交易日**（与日批同口径），不用 `datetime.now()`
      2. 题材库还没落该日（例如交易日当天日批尚未跑）→ 再退到题材库最新日
      3. 调用方**显式**传了更早的历史日 → 尊重，不回退到更新的日期
    """
    try:
        from app.flash.rules import latest_completed_trading_day
        d = str(day or latest_completed_trading_day())[:10]
    except Exception:
        d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    try:
        from app import topic_rotation as tr
        latest_topic = str(tr.latest_day(17, 5) or "")[:10]
        if latest_topic and latest_topic < d:
            d = latest_topic
    except Exception as e:
        # 读不到题材库最新日就沿用已解析的交易日（不静默吞掉）
        print(f"[watch-radar] topic latest_day failed, keep {d}: {str(e)[:60]}")
    return d


def sync_rotation(day: str = None) -> Dict:
    """把**数据日**的高置信候选写入候选池盯盘（按 date+code 幂等，可反复跑）。

    ★ 为什么不直接进 watch_target（用户："跟现在的区分开"）：
      实测手动清单 20 只已满、其中 5 只就是候选票、持仓被挤到 0 只 ——
      候选是**事件型**（T+3 失效）/ 手动是**长期型**，混在一起必然互相挤占。
    ★ 为什么不直接进模拟盘：高置信回测只有 **9 笔样本**（T+3 胜率 77.8%，
      95%CI 约 [45%, 94%])，不足以下自动交易结论。
      这里只做**影子跟踪**（记次日开盘价 + 到期收益），攒够样本再谈。
    """
    ensure_tables()
    today = datetime.now(_BJ).strftime("%Y-%m-%d")
    req = str(day)[:10] if day else today
    d = _resolve_rotation_day(day)
    shifted = d != req
    _shift_note = ("请求日 %s 非数据日（休市/题材库未落库）⇒ 按 %s 补跑"
                   % (req, d)) if shifted else ""
    try:
        from app import rotation_candidates as rc
        cand = rc.candidates(d)
    except Exception as e:
        print(f"[watch-radar] rotation candidates failed: {str(e)[:80]}")   # ASCII
        return {"ok": False, "error": str(e)[:80]}
    items = [x for x in (cand.get("candidates") or []) if x.get("high_conf")]
    if not items:
        return {"ok": True, "date": d, "requested_date": req, "shifted": shifted,
                "stored": 0, "note": ((_shift_note + "；") if _shift_note else "")
                                      + "当日无高置信候选"}
    exp = _expire_date(d)
    stored = 0
    picks: List[Dict] = []          # ★ 同步进 pick_signals 的台账项
    for x in items[:ROTATION_MAX]:
        code = str(x.get("code") or "")[:6]
        if not code:
            continue
        # ★ 入选理由（用户："方便区分，有没有做标记，比如启动+吸筹"）：
        #   high_conf = 题材启动 **或** 主力吸筹（并集）。
        #   ⚠️ **2026-12-13 修正**：此前（11-24/11-27 那 9 条样本）观察到"交集恒为 0"，
        #      但 12-11 实测 002277 友阿股份 = emerging + accumulation **同时满足**
        #      ⇒ 交集**不是恒为 0**，是早先样本太少（n=9）的错觉。
        #      所以 `启动+吸筹` 分支是真实存在的，必须保留并单独标注
        #      （双条件同时成立的票可能比单边更强，但**未单独回测**，不能当结论）。
        _em = str(x.get("plate_stage") or "") == "emerging"
        _ac = str(x.get("phase") or "") == "accumulation"
        _reason = ("启动+吸筹" if (_em and _ac) else
                   "题材启动" if _em else
                   "主力吸筹" if _ac else "")
        try:
            # ★ 2026-12-15：upsert 保留用户「移除」标记（否则同步会把已移除的复活）
            _old = db.fetch_one(
                f"SELECT removed FROM {_T_ROTATION} WHERE date=%s AND code=%s",
                (d, code)) or {}
            db.upsert(_T_ROTATION, {
                "date": d, "code": code, "name": x.get("name") or "",
                "plate": x.get("plate") or "",
                "stage": x.get("plate_stage_cn") or "",
                "phase": x.get("phase_cn") or "",
                "reason": _reason,
                "priority": float(x.get("priority") or 0),
                "expire_date": exp,
                "entry_price": None, "latest_price": None,
                "t1_pct": None, "t3_pct": None,
                "created_at": _now(),
                "removed": int(_old.get("removed") or 0),
            }, ["date", "code"])
            stored += 1
            picks.append({
                "code": code, "name": x.get("name") or "",
                "reason": f"{_reason} · {x.get('plate') or ''}"
                          f"/{x.get('plate_stage_cn') or ''}/{x.get('phase_cn') or ''}",
                "detail": json.dumps({"priority": x.get("priority")},
                                     ensure_ascii=False),
            })
        except Exception as e:
            print(f"[watch-radar] rotation upsert {code} failed: {str(e)[:60]}")
    # ★ 2026-12-15：同日重跑清理「已不在高置信名单」的旧行。（必须在 for 循环**外**，
    #   否则每写一只就地把其余候选删掉 ⇒ 轮到时重建、removed 标记被冲掉）
    _keep = [p["code"] for p in picks]
    if _keep:
        try:
            _ph = ",".join(["%s"] * len(_keep))
            db.execute(f"DELETE FROM {_T_ROTATION} WHERE date=%s AND code NOT IN ({_ph})",
                       tuple([d] + _keep))
        except Exception as e:
            print(f"[watch-radar] prune rotation failed: {str(e)[:70]}")   # ASCII
    # 清单变了 ⇒ 盯盘/价格轮询缓存立刻失效
    _TARGET_CACHE.update({"ts": 0.0, "data": []})
    _STATUS_CACHE.update({"ts": 0.0, "data": None})
    # ★ 2026-12-13：同步进**统一选股台账**（供各信源横向对比，只记账不决策）。
    #   fail-soft：台账写失败绝不影响盯盘清单本身。
    try:
        from app import pick_signals as ps
        ps.record(d, "rotation_high_conf", picks, expire_date=exp)
    except Exception as e:
        print(f"[watch-radar] pick_signals record failed: {str(e)[:70]}")
    return {"ok": True, "date": d, "requested_date": req, "shifted": shifted,
            "expire_date": exp, "stored": stored, "n_high_conf": len(items),
            "note": _shift_note}


def _rotation_rows(day: str = None) -> List[Dict]:
    """有效候选池**全量**（去重 + 剔除用户已移除），按置信度 priority 降序。

    ★ 2026-12-15 用户："期望是置信度高的排在前面，从左到右排序"。
      原实现 `ORDER BY date DESC, priority DESC` ⇒ 日期优先，昨天的低置信反而排在
      今日高置信前面；且先 `break` 在 15 只 ⇒ 排序在截断之后才发生，等于没排。
      现在：先全量去重 → 按 priority 降序（同分按信号日新→旧）→ 截断由调用方做。
    """
    ensure_tables()
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    try:
        rows = db.fetch(
            f"SELECT * FROM {_T_ROTATION} WHERE expire_date >= %s "
            f"AND COALESCE(removed, 0) = 0 ORDER BY date DESC, priority DESC", (d,)) or []
    except Exception as e:
        print(f"[watch-radar] rotation read failed: {str(e)[:70]}")   # ASCII
        return []
    out, seen = [], set()
    for r in rows:
        c = str(r.get("code") or "")
        if not c or c in seen:
            continue
        seen.add(c)
        out.append({
            "code": c, "name": r.get("name") or "",
            "plate": r.get("plate") or "", "stage": r.get("stage") or "",
            # ★ 2026-12-13：入选理由 + 主力阶段（区分"启动进来"还是"吸筹进来"）
            "phase": r.get("phase") or "", "reason": r.get("reason") or "",
            "priority": float(r.get("priority") or 0),
            "signal_date": str(r.get("date") or "")[:10],
            "expire_date": str(r.get("expire_date") or "")[:10],
            "entry_price": r.get("entry_price"),
            "latest_price": r.get("latest_price"),
            "t1_pct": r.get("t1_pct"), "t3_pct": r.get("t3_pct"),
            "source": "rotation",
        })
    # 先按信号日新→旧（第二关键字），再稳定排序按 priority 降序 ⇒ 置信度优先
    out.sort(key=lambda x: x["signal_date"], reverse=True)
    out.sort(key=lambda x: x["priority"], reverse=True)
    return out


def rotation_targets(day: str = None) -> List[Dict]:
    """当日**有效**的候选池标的（expire_date >= 今天）；同一只票取最新信号。"""
    return _rotation_rows(day)[:ROTATION_MAX]


def rotation_capacity(day: str = None) -> Dict:
    """候选池容量（供"超过 15 只"的文字提示 —— 2026-12-15 用户要求）。"""
    n = len(_rotation_rows(day))
    return {"active": n, "shown": min(n, ROTATION_MAX),
            "hidden": max(0, n - ROTATION_MAX), "max": ROTATION_MAX}


def remove_rotation(code: str) -> Dict:
    """从候选池**移除**（软删除 `removed=1` —— 2026-12-15 用户要求）。

    ★ 为什么不物理删除：同日重新「↻ 同步当日候选」/ 日批重跑会 upsert 同样的
      (date,code) ⇒ 物理删会被复活。`sync_rotation` 的 upsert 会保留原 removed 值。
      ⚠️ 新交易日的**新信号**仍会重新入池（那是新的观察机会，不该被旧移除永久拉黑）。
    """
    ensure_tables()
    c = str(code or "").strip()[:6]
    if not c:
        return {"ok": False, "error": "code required"}
    try:
        n = int(db.execute(f"UPDATE {_T_ROTATION} SET removed=1 WHERE code=%s", (c,)) or 0)
        _TARGET_CACHE.update({"ts": 0.0, "data": []})
        _STATUS_CACHE.update({"ts": 0.0, "data": None})
        return {"ok": True, "code": c, "n": n}
    except Exception as e:
        print(f"[watch-radar] remove rotation {c} failed: {str(e)[:70]}")   # ASCII
        return {"ok": False, "error": str(e)[:70]}


# ─────────────────── 消息映射候选池（★ 2026-12-20）───────────────────
def flatten_news_map(mp: Dict) -> List[Dict]:
    """把 `jin10_stock_map.load()` 的 themes 拍平成带标记的候选股（按 code 去重）。

    标记口径（"类似题材轮动的候选池一样"）：
      · `reason` = "消息映射"（主徽标）
      · `theme` / `direction` / `group_name` / `note` 保留 AI 主线与要点
      · `priority` 按主线/分组出现顺序（越靠前越高），用于排序
    """
    out: List[Dict] = []
    seen = set()
    for ti, th in enumerate(mp.get("themes") or []):
        title = str(th.get("title") or "").strip()
        direction = str(th.get("direction") or "").strip()
        for gi, g in enumerate(th.get("groups") or []):
            gname = str(g.get("name") or "").strip()
            for s in (g.get("stocks") or []):
                c = str(s.get("code") or "").strip()[:6]
                if len(c) != 6 or not c.isdigit() or c in seen:
                    continue
                seen.add(c)
                out.append({
                    "code": c, "name": str(s.get("name") or c),
                    "theme": title, "direction": direction,
                    "group_name": gname,
                    "industry": str(s.get("industry") or ""),
                    "note": str(s.get("note") or ""),
                    "reason": "消息映射",
                    "priority": round(100.0 - ti * 10.0 - gi * 0.1, 2),
                })
    return out


def sync_news(day: str = None) -> Dict:
    """把某日金十消息映射写入消息映射候选池（按 date+code 幂等，可反复跑）。

    与 `sync_rotation` 同纪律：独立通道（不挤占手动/持仓名额）、T+3 到期自动移出、
    用户移除软删除（同日重跑不复活）；由交易日 09:10 生产映射成功后自动调用。
    """
    ensure_tables()
    req = str(day)[:10] if day else ""
    try:
        from app import jin10_stock_map as jsm
        mp = jsm.load(day)
    except Exception as e:
        print(f"[watch-radar] news load mapping failed: {str(e)[:70]}")
        return {"ok": False, "error": f"读取消息映射失败: {str(e)[:70]}"}
    d = str(mp.get("date") or req)[:10]
    if not d or not (mp.get("themes") or []):
        return {"ok": True, "date": d, "stored": 0,
                "note": (mp.get("note") or "当日无消息映射")[:100]}
    items = flatten_news_map(mp)
    if not items:
        return {"ok": True, "date": d, "stored": 0, "note": "当日消息映射为空"}
    exp = _expire_date_n(d, NEWS_HOLD_DAYS)
    # ★ 2026-12-20：批量化 —— 原实现每只票 2 次远程库往返（SELECT removed + upsert），
    #   云库 ≈0.5s/次 ⇒ 30 只票要 ~30s，拖慢 09:10 之后的自动任务。
    #   现在 = 1 次读出当日旧行 + 1 次批量 upsert（2 次往返，与票数无关）。
    #   纪律不变：① 保留用户「移除」标记（同日重跑不复活）；
    #           ② `created_at` 保留**首次**入池时间（重跑不刷新，否则"何时入池"失真）。
    _codes = [x["code"] for x in items]
    _old: Dict[str, Dict] = {}
    try:
        _ph = ",".join(["%s"] * len(_codes))
        _old = {str(r.get("code")): r for r in (db.fetch(
            f"SELECT code, removed, created_at FROM {_T_NEWS} "
            f"WHERE date=%s AND code IN ({_ph})", tuple([d] + _codes)) or [])}
    except Exception as e:
        print(f"[watch-radar] news read old failed: {str(e)[:70]}")
    _ts = _now()
    _rows = [{
        "date": d, "code": x["code"], "name": x["name"],
        "theme": x["theme"], "direction": x["direction"],
        "group_name": x["group_name"], "industry": x["industry"],
        "note": x["note"], "reason": x["reason"],
        "priority": float(x["priority"]), "expire_date": exp,
        "removed": int((_old.get(x["code"]) or {}).get("removed") or 0),
        "created_at": (_old.get(x["code"]) or {}).get("created_at") or _ts,
    } for x in items]
    stored = 0
    try:
        stored = int(db.upsert_many(_T_NEWS, _rows, ["date", "code"]) or 0)
    except Exception as e:
        # 批量是单事务：一只票的脏数据会拖垮整批 ⇒ 退回逐条，坏的那只跳过、其余照常入池
        print(f"[watch-radar] news batch upsert failed, per-row fallback: {str(e)[:70]}")
        for _r in _rows:
            try:
                stored += int(db.upsert(_T_NEWS, _r, ["date", "code"]) or 0)
            except Exception as e2:
                print(f"[watch-radar] news upsert {_r['code']} failed: {str(e2)[:60]}")
    _keep = [x["code"] for x in items]
    if _keep:
        try:
            ph = ",".join(["%s"] * len(_keep))
            db.execute(f"DELETE FROM {_T_NEWS} WHERE date=%s AND code NOT IN ({ph})",
                       tuple([d] + _keep))
        except Exception as e:
            print(f"[watch-radar] prune news failed: {str(e)[:70]}")
    _TARGET_CACHE.update({"ts": 0.0, "data": []})
    _STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
    note = str(mp.get("note") or "")
    if mp.get("fallback"):
        note = f"请求日 {req or d} 无映射，按最近映射日 {d} 同步；" + note
    return {"ok": True, "date": d, "requested_date": req,
            "shifted": bool(mp.get("fallback")), "expire_date": exp,
            "stored": stored, "n_mapped": len(items), "note": note[:160]}


def _news_rows(day: str = None) -> List[Dict]:
    """有效消息映射候选池全量（expire_date >= day、排除已移除；同票取最新映射日）。"""
    ensure_tables()
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    try:
        rows = db.fetch(
            f"SELECT * FROM {_T_NEWS} WHERE expire_date >= %s "
            f"AND COALESCE(removed, 0) = 0 ORDER BY date DESC, priority DESC, code ASC",
            (d,)) or []
    except Exception as e:
        print(f"[watch-radar] news read failed: {str(e)[:70]}")
        return []
    out: List[Dict] = []
    seen = set()
    for r in rows:
        c = str(r.get("code") or "").strip()[:6]
        if not c or c in seen:
            continue
        seen.add(c)
        direction = str(r.get("direction") or "")
        theme = str(r.get("theme") or "")
        tags = ["消息映射"]
        if direction:
            tags.append(direction)
        if theme:
            tags.append(theme)
        out.append({
            "code": c, "name": r.get("name") or "",
            "theme": theme, "direction": direction,
            "group": r.get("group_name") or "",
            "industry": r.get("industry") or "",
            "note": r.get("note") or "",
            "reason": r.get("reason") or "消息映射",
            "tags": tags,
            "priority": float(r.get("priority") or 0),
            "signal_date": str(r.get("date") or "")[:10],
            "expire_date": str(r.get("expire_date") or "")[:10],
            "source": "news",
        })
    # 最新映射日优先，其次按主线/分组顺序
    out.sort(key=lambda x: (x["signal_date"], x["priority"]), reverse=True)
    return out


def news_targets(day: str = None) -> List[Dict]:
    """当日有效的消息映射候选（expire_date >= 当天；最多 NEWS_MAX 只）。"""
    return _news_rows(day)[:NEWS_MAX]


def news_capacity(day: str = None) -> Dict:
    """消息映射候选池容量（超过上限时的文字提示；全量见 /jin10-map）。"""
    n = len(_news_rows(day))
    return {"active": n, "shown": min(n, NEWS_MAX),
            "hidden": max(0, n - NEWS_MAX), "max": NEWS_MAX}


def remove_news(code: str) -> Dict:
    """从消息映射候选池移除（软删除 removed=1，同日重跑不复活；新映射日重新入池）。"""
    ensure_tables()
    c = str(code or "").strip()[:6]
    if not c:
        return {"ok": False, "error": "code required"}
    try:
        n = int(db.execute(f"UPDATE {_T_NEWS} SET removed=1 WHERE code=%s", (c,)) or 0)
        _TARGET_CACHE.update({"ts": 0.0, "data": []})
        _STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
        return {"ok": True, "code": c, "n": n}
    except Exception as e:
        print(f"[watch-radar] remove news {c} failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70]}


# ─────────────────── 日报缩量启动形态候选池（★ 2026-12-22）───────────────────
# 数据源 = `pattern_scan_daily`（日报/盘后简报 `_render_pattern_md` 同源），
# 不另算形态、不改判据（C5 预登记中，前瞻样本未到期，**不是买入信号**）。
# 与 rotation/news 的本质差别：**无到期** —— 不按 T+N 自动移出，只由用户手动移除。
def sync_pattern(day: str = None) -> Dict:
    """从日报形态扫描（`pattern_scan_daily`）同步当日命中到独立池（最多 PATTERN_MAX 只）。

    ★ 幂等：按 code 主键 upsert；`removed=1` 的用户移除标记**保留**（同日重跑不复活）；
      `created_at` 保留首次入池时间。无 expire_date —— 新扫描日到来时旧票仍在池里，
      只有用户手动移除才消失。
    """
    ensure_tables()
    try:
        from app import pattern_launch as pl
        data = pl.get_scan(day)
    except Exception as e:
        print(f"[watch-radar] pattern scan read failed: {str(e)[:70]}")   # ASCII
        return {"ok": False, "error": f"读取形态扫描失败: {str(e)[:70]}"}
    d = str(data.get("date") or "")[:10]
    items = list(data.get("items") or [])
    if not d or not items:
        return {"ok": True, "date": d, "stored": 0,
                "note": (data.get("note") or "当日无缩量启动形态候选")[:100]}
    # 按 score 降序（get_scan 已排序），只取前 PATTERN_MAX 只
    items = sorted(items, key=lambda x: -(float(x.get("score") or 0)))[:PATTERN_MAX]
    _codes = [str(x.get("code") or "")[:6] for x in items if x.get("code")]
    _old: Dict[str, Dict] = {}
    try:
        _ph = ",".join(["%s"] * len(_codes))
        _old = {str(r.get("code")): r for r in (db.fetch(
            f"SELECT code, removed, created_at FROM {_T_PATTERN} WHERE code IN ({_ph})",
            tuple(_codes)) or [])}
    except Exception as e:
        print(f"[watch-radar] pattern read old failed: {str(e)[:70]}")   # ASCII
    _ts = _now()
    _rows = [{
        "code": str(x["code"])[:6], "name": x.get("name") or "",
        "signal_date": d, "launch_date": str(x.get("launch_date") or d)[:10],
        "launch_pct": x.get("launch_pct"), "vol_ratio": x.get("vol_ratio"),
        "pullback_ret": x.get("pullback_ret"), "surge": x.get("surge"),
        "price": x.get("price"), "board": x.get("board") or "",
        "industry": x.get("industry") or "", "score": x.get("score"),
        "removed": int((_old.get(str(x["code"])[:6]) or {}).get("removed") or 0),
        "created_at": (_old.get(str(x["code"])[:6]) or {}).get("created_at") or _ts,
        "updated_at": _ts,
    } for x in items if x.get("code")]
    stored = 0
    try:
        stored = int(db.upsert_many(_T_PATTERN, _rows, ["code"]) or 0)
    except Exception as e:
        print(f"[watch-radar] pattern batch upsert failed, per-row fallback: {str(e)[:70]}")
        for _r in _rows:
            try:
                stored += int(db.upsert(_T_PATTERN, _r, ["code"]) or 0)
            except Exception as e2:
                print(f"[watch-radar] pattern upsert {_r['code']} failed: {str(e2)[:60]}")
    _TARGET_CACHE.update({"ts": 0.0, "data": []})
    _STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
    return {"ok": True, "date": d, "stored": stored, "n": len(_rows),
            "note": "来自日报缩量启动形态扫描（预登记中，非买入信号）"}


def _pattern_rows() -> List[Dict]:
    """有效形态候选池（排除已移除；按 signal_date 新→旧、score 高→低）—— **无到期过滤**。"""
    ensure_tables()
    try:
        rows = db.fetch(
            f"SELECT * FROM {_T_PATTERN} WHERE COALESCE(removed, 0) = 0 "
            f"ORDER BY signal_date DESC, score DESC, code ASC") or []
    except Exception as e:
        print(f"[watch-radar] pattern read failed: {str(e)[:70]}")
        return []
    out: List[Dict] = []
    for r in rows:
        c = str(r.get("code") or "").strip()[:6]
        if not c:
            continue
        out.append({
            "code": c, "name": r.get("name") or "",
            "signal_date": str(r.get("signal_date") or "")[:10],
            "launch_date": str(r.get("launch_date") or "")[:10],
            "launch_pct": r.get("launch_pct"), "vol_ratio": r.get("vol_ratio"),
            "pullback_ret": r.get("pullback_ret"), "surge": r.get("surge"),
            "price": r.get("price"), "board": r.get("board") or "",
            "industry": r.get("industry") or "", "score": r.get("score"),
            "reason": "缩量启动", "source": "pattern",
        })
    return out


def pattern_targets() -> List[Dict]:
    """形态候选池（最多 PATTERN_MAX 只；无到期）。"""
    return _pattern_rows()[:PATTERN_MAX]


# ★★ 2026-12-26：建仓个股通道（首 tab「建仓盯盘」；数据源 = t_sim_positions 模拟底仓）
def built_targets(limit: int = None) -> List[Dict]:
    """当前模拟建仓底仓 `status='holding'`（按建仓日新→旧，最多 BUILT_MAX 只）。

    与 `list_targets()`（手动∪真实持仓）、rotation/news/pattern 名额**完全独立** ——
    它是"做对了没有"里建仓个股的盯盘视图，带买点 `buy_price`（= open_price / cost）、
    `buy_date`、`shares`，供前端显示「买点 + 当前涨跌（现价 vs 买点）」。
    纯读、失败静默返回空（不拖垮 status / scan）。
    """
    try:
        rows = db.fetch(
            "SELECT code, name, shares, open_price, cost, open_date, created_at "
            "FROM t_sim_positions WHERE status='holding' "
            "ORDER BY open_date DESC, code ASC") or []
    except Exception as e:
        print(f"[watch-radar] built read failed: {str(e)[:70]}")
        return []
    out: List[Dict] = []
    seen = set()
    for r in rows:
        c = str(r.get("code") or "").strip()[:6]
        if not c or c in seen:
            continue
        seen.add(c)
        buy = r.get("open_price") or r.get("cost")
        out.append({
            "code": c, "name": r.get("name") or "",
            "buy_price": float(buy) if buy else None,
            "buy_date": str(r.get("open_date") or "")[:10],
            "shares": float(r.get("shares") or 0),
            "source": "built",
        })
        if len(out) >= (limit or BUILT_MAX):
            break
    return out


def built_trade_points(codes: List[str], day_from: str = None, limit: int = 500) -> Dict[str, List[Dict]]:
    """按 code 聚合**已发生的买卖/做T点位**（sim_open/sim_close/t_open/t_close）。

    给分时图叠加「该股已经发生的买卖做T点位标识」用：每条含 `ts`（精确到秒）、
    `price`、`kind`、`label`、`shares`、`pnl`。复用 `t_trade_exec.timeline()` 唯一口径，
    不另写 SQL（避免两套口径漂移）。`day_from` 默认近 30 天，足够覆盖分时图当日 + 近期持仓。
    """
    try:
        from app import t_trade_exec as te
        want = set(str(c).strip()[:6] for c in (codes or []) if str(c).strip())
        if not want:
            return {}
        tl = te.timeline(day_from=day_from, limit=limit) or {}
        out: Dict[str, List[Dict]] = {}
        for e in (tl.get("events") or []):
            c = str(e.get("code") or "").strip()[:6]
            if c not in want:
                continue
            k = str(e.get("kind") or "")
            # 买卖方向：建仓=买 / 清仓=卖；做T 按开仓方向 ref（long_t/buy=正T 买开卖平）
            if k == "sim_open":
                side = "buy"
            elif k == "sim_close":
                side = "sell"
            else:
                _is_long = str(e.get("ref") or "") in ("long_t", "buy")
                side = ("buy" if _is_long else "sell") if k == "t_open" \
                    else ("sell" if _is_long else "buy")
            out.setdefault(c, []).append({
                "ts": e.get("ts"), "price": e.get("price"),
                "kind": k, "label": e.get("label"), "side": side,
                "shares": e.get("shares"), "pnl": e.get("pnl"),
            })
        return out
    except Exception as e:
        print(f"[watch-radar] built_trade_points failed: {str(e)[:70]}")
        return {}


def pattern_capacity() -> Dict:
    n = len(_pattern_rows())
    return {"active": n, "shown": min(n, PATTERN_MAX),
            "hidden": max(0, n - PATTERN_MAX), "max": PATTERN_MAX}


def remove_pattern(code: str) -> Dict:
    """从形态候选池移除（软删除 removed=1，同日重跑不复活）。"""
    ensure_tables()
    c = str(code or "").strip()[:6]
    if not c:
        return {"ok": False, "error": "code required"}
    try:
        n = int(db.execute(f"UPDATE {_T_PATTERN} SET removed=1 WHERE code=%s", (c,)) or 0)
        _TARGET_CACHE.update({"ts": 0.0, "data": []})
        _STATUS_CACHE.update({"ts": 0.0, "key": "", "data": None})
        return {"ok": True, "code": c, "n": n}
    except Exception as e:
        print(f"[watch-radar] remove pattern {c} failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70]}


def update_rotation_shadow(day: str = None) -> Dict:
    """候选池**影子跟踪**：补入场价（信号日次日开盘）与到期收益。

    ⚠️ 口径：入场价取 `backtest_prices` 的 open（与回测一致）；
       该表只覆盖约 1149 只，取不到就留 NULL —— **不拿收盘价冒充开盘价**。
    用途：攒前瞻样本（当前 9 笔太少），评估是否够格进模拟盘。
    """
    ensure_tables()
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    try:
        rows = db.fetch(
            f"SELECT * FROM {_T_ROTATION} WHERE entry_price IS NULL AND date <= %s "
            f"ORDER BY date", (d,)) or []
    except Exception as e:
        print(f"[watch-radar] rotation shadow read failed: {str(e)[:70]}")
        return {"ok": False, "error": str(e)[:70]}
    filled = 0
    for r in rows:
        code, sig = str(r.get("code")), str(r.get("date") or "")[:10]
        try:
            ds = _future_trading_days(sig, 2)      # [信号日, 次日]
            if len(ds) < 2:
                continue
            nxt = ds[1]
            q = db.fetch_one(
                "SELECT open FROM backtest_prices WHERE code=%s AND date=%s", (code, nxt))
            if not q or not q.get("open"):
                continue
            entry = float(q["open"])
            # 到期日收盘 → 收益
            t3 = db.fetch_one(
                "SELECT close FROM backtest_prices WHERE code=%s AND date=%s",
                (code, str(r.get("expire_date") or "")[:10]))
            t3p = (float(t3["close"]) / entry - 1) * 100 if (t3 and t3.get("close")) else None
            db.execute(
                f"UPDATE {_T_ROTATION} SET entry_price=%s, t3_pct=%s "
                f"WHERE date=%s AND code=%s", (entry, t3p, sig, code))
            filled += 1
        except Exception as e:
            print(f"[watch-radar] shadow {code} failed: {str(e)[:60]}")
    return {"ok": True, "date": d, "filled": filled, "checked": len(rows)}


def add_target(code: str, name: str = "") -> Dict:
    """加入盯盘清单。**硬上限 5 只**，超出拒绝（低资源是前提，不是建议）。

    ⚠️ 上限判定用**手动清单条数**（`_manual_targets`），不用回退后的 `list_targets`：
       否则持仓 5 只时用户永远加不进自选 —— 而"加自选"本来就意味着
       "我不想只看持仓了"（一旦加，就退出兜底模式）。
    """
    ensure_tables()
    code = str(code or "").strip()[:6]
    if not code:
        return {"ok": False, "error": "code 必填"}
    cur = _manual_targets()
    if any(t.get("code") == code for t in cur):
        return {"ok": True, "code": code, "note": "已在清单中"}
    if len(cur) >= MAX_CODES:
        return {"ok": False,
                "error": f"已达上限 {MAX_CODES} 只（当前 {len(cur)} 只），请先移除再添加"}
    try:
        db.insert(_T_TARGET, {"code": code, "name": name or "", "added_at": _now()})
    except Exception as e:
        return {"ok": False, "error": f"落库失败: {str(e)[:60]}"}
    _TARGET_CACHE.update({"ts": 0.0, "data": []})   # ★ 清单变了 ⇒ 价格轮询立刻看到新标的
    _STATUS_CACHE.update({"ts": 0.0, "data": None})  # ★ status 10 秒缓存同样失效
    # ★ 2026-12-01：新加的票首轮只建基线、不推信号（见 `_FRESH_ADDED` 注释）
    _FRESH_ADDED[str(code)] = datetime.now(_BJ).strftime("%Y-%m-%d")
    return {"ok": True, "code": code, "n": len(cur) + 1,
            "note": "已加入盯盘清单（与持仓共存展示）"}


def remove_target(code: str) -> bool:
    ensure_tables()
    try:
        db.execute(f"DELETE FROM {_T_TARGET} WHERE code=%s", (str(code)[:6],))
        _TARGET_CACHE.update({"ts": 0.0, "data": []})   # ★ 同上：清单变了立刻生效
        _STATUS_CACHE.update({"ts": 0.0, "data": None})  # ★ status 缓存一并失效
        return True
    except Exception as e:
        print(f"[watch-radar] remove target failed: {str(e)[:80]}")
        return False


# ────────────────────────── 关键位 ──────────────────────────
def _kline_context(code: str, day: str) -> Dict:
    """一次取日 K，返回**近5日低点** + **最近一个交易日的收盘价**。

    ★★★ 2026-12-01 修（真 bug，实测 000725）：
      `compute_levels` 原来拿行情快照的 `q["prev_close"]` 当昨收，而快照里的
      `prev_close` 永远是「**再上一个**交易日」的收盘 —— 12-01 凌晨用 11-30 的快照：
        · 快照 `prev_close` = **4.80**（= 11-27 收盘）
        · 12-01 真正的"昨收" = **11-30 收盘 4.76**
      ⇒ 阻力位全天错成 4.80（差 0.84%），突破/跌破判定整体偏移，
        AI 也跟着说「现价 4.76 低于昨收 4.80」——**其实 4.76 就是昨收**。
      ⇒ 阻力必须用**日 K 里 `date < day` 的最后一条 close**。

    ⚠️ 取不到返回 `{}`，调用方沿用传入的 `prev_close`（降级，不猜）。
    """
    try:
        from app import tencent
        ks = tencent.get_kline(code, period="day", count=12) or []
    except Exception as e:
        print(f"[watch-radar] kline ctx failed {code}: {str(e)[:70]}")   # ASCII（铁律⑥）
        return {}
    lows, last_d, last_c = [], None, None
    for k in ks:
        d = str(k.get("date") or k.get("day") or "")[:10]
        if not d or d >= day:          # 只要 day 之前的
            continue
        try:
            lows.append((d, float(k.get("low"))))
        except (TypeError, ValueError):
            pass
        try:
            last_d, last_c = d, float(k.get("close"))   # 循环按日期升序 ⇒ 最后一条最近
        except (TypeError, ValueError):
            pass
    lows.sort(key=lambda x: x[0])
    tail = [f for _, f in lows[-5:]]
    return {"low5": min(tail) if tail else None,
            "last_close": last_c, "last_date": last_d}


def _low_5d(code: str, day: str) -> Optional[float]:
    """近 5 个交易日最低价（日线）。取不到返回 None（降级，不猜）。"""
    return _kline_context(code, day).get("low5")


def compute_levels(code: str, day: str, prev_close: float) -> Dict:
    """算当日支撑/阻力并落库（每天一次，盘中只读）。"""
    if not prev_close or prev_close <= 0:
        return {}
    # ★ 2026-12-01：一次取 K 线，同时拿“近5日低”和“真实昨收”（见 `_kline_context` 注释）
    kc = _kline_context(code, day)
    low5 = kc.get("low5")
    real_prev = kc.get("last_close") or prev_close
    support = min(real_prev, low5) if low5 else real_prev
    resistance = real_prev

    row = {
        "date": day, "code": code,
        "support": round(support, 3), "resistance": round(resistance, 3),
        "s_src": ("近5日低点" if (low5 and low5 < real_prev) else "昨收"),
        "r_src": "昨收",
        "detail_json": json.dumps({
            "prev_close": round(real_prev, 3),
            "low_5d": round(low5, 3) if low5 else None,
            "prev_date": kc.get("last_date"),        # 昨收取自哪一天
            # 快照里的 prev_close（可能是「上上日」）—— 留档，方便以后排查同类偏移
            "snap_prev_close": round(prev_close, 3),
        }, ensure_ascii=False),
        "created_at": _now(),
    }
    try:
        db.upsert(_T_LEVEL, row, conflict_columns=["date", "code"])
    except Exception as e:
        print(f"[watch-radar] save level failed {code}: {str(e)[:70]}")
    return row


def get_levels(code: str, day: str) -> Dict:
    ensure_tables()
    try:
        r = db.fetch_one(f"SELECT * FROM {_T_LEVEL} WHERE date=%s AND code=%s",
                         (day, code))
    except Exception:
        r = None
    return dict(r) if r else {}


def get_levels_batch(codes: List[str], day: str) -> Dict[str, Dict]:
    """批量取关键位（★ 2026-11-29：远程库每往返 ~0.2s，原「每只 1 次查询」
    在 4 只标的时就是 4×0.48s 的纯网络等待；改为 1 次批量往返）。
    缺的标的由调用方回退 compute_levels（盘中现算 + 落库）。"""
    cs = [str(c) for c in (codes or []) if str(c)]
    if not cs:
        return {}
    ensure_tables()
    try:
        rows = db.fetch(f"SELECT * FROM {_T_LEVEL} WHERE date=%s AND code = ANY(%s)",
                        (day, cs)) or []
        return {str(r["code"]): dict(r) for r in rows}
    except Exception:
        return {}


# ────────────────────────── 信号判定 ──────────────────────────
def _wall_threshold(volume, elapsed_min: int) -> float:
    """压单阈值（手）：绝对 20 万手 与 每分钟均量×3 取大。"""
    per_min = (float(volume or 0) / max(elapsed_min, 1))
    return max(WALL_ABS, per_min * WALL_RATIO)


def _elapsed_trading_min(now: datetime = None) -> int:
    """已过的交易分钟数（9:15-11:30 + 13:00-15:00，粗略即可，用于均量估算）。"""
    n = now or datetime.now(_BJ)
    t = n.hour * 60 + n.minute
    am = max(0, min(t, 690) - 570)          # 9:30-11:30
    pm = max(0, min(t, 900) - 780)          # 13:00-15:00
    return max(am + pm, 1)


# ★★ 2026-12-01（用户："09:15 突破阻力这个问题应该是昨天已经突破了，
#   9:15 是 A 股开始有分时数据"）：
#   实测 11-30 `09:15:29` 一口气推了 3 条 breakout —— 那时是**集合竞价**
#   （`flash.rules.get_china_market_status()` 对 09:15-09:25 返回 `is_open=True`），
#   而腾讯在这个时点给的是**虚拟撮合价**：09:15-09:20 还能撤单，价格随时变；
#   09:20-09:25 不能撤单但仍在撮合。此时的"突破昨收 0.3%"根本不算突破 ——
#   大量股票高开 1% 就会被判成三条信号，而集合竞价结束前可能全部撤回。
#   ⇒ **09:25 之前只更新快照、不判信号**（09:25 撮合完成，开盘价才是真的）。
_AUCTION_END_HHMM = 925


def _past_auction(now: datetime = None) -> bool:
    """是否已过集合竞价（09:25）。未过 ⇒ 不该判信号，只能看快照。"""
    n = now or datetime.now(_BJ)
    return (n.hour * 100 + n.minute) >= _AUCTION_END_HHMM


# ★★ 2026-12-01（用户："现在我添加一个，昨天突破的，也被推送到企微了"）：
#   新加入的票，`resistance = 昨收` ⇒ 只要它今天涨着（哪怕昨天就突破了），
#   加入后的**第一轮扫描就立刻命中 breakout**，看起来像"刚发生的新信号"。
#   但用户加票的心理预期是"我开始盯它了"，不是"它现在发生了一件大事"。
#   ⇒ 加票后**首轮只建基线、不推送**（同 `watch_alert._has_baseline` 的思路）。
#   ⚠️ 用进程内 dict 而不是加表字段：只跳过一次，重启丢失的代价是"多推一条"，
#      不值得为此改 `watch_target` 的 schema。
_FRESH_ADDED = {}          # {code: "YYYY-MM-DD"} —— 今天新加的票，首轮不推


def scan_once(day: str = None, push: bool = True) -> Dict:
    """扫一次：1 个 HTTP 请求（手动∪持仓 ∪ 候选池）→ 判信号 → 推送。

    ★ 2026-12-13：候选池并入**同一次扫描**（`get_depth_batch` 是拼 code 的一次请求，
      多 N 只的边际成本≈0，不需要第二轮请求）。两套清单**名额独立**：
      手动∪持仓 ≤ MAX_CODES(30) + 候选池 ≤ ROTATION_MAX(15)。
      信号里带 `tag='rotation'` 用于推送/前端区分来源。
    """
    # ★ 集合竞价期间不判信号（见 `_past_auction` 注释里的实测）
    if push and not _past_auction():
        return {"ok": True, "n": 0, "signals": [], "pushed": 0,
                "note": "集合竞价中（09:25 前价格是虚拟撮合价，不判信号）"}
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    targets = list_targets()
    rot = rotation_targets(d)
    news = news_targets(d)
    patt = pattern_targets()
    # ★★ 2026-12-26：建仓个股也纳入扫描（首 tab「建仓盯盘」要实时价/关键位/信号）
    built = built_targets()
    if not targets and not rot and not news and not patt and not built:
        return {"ok": True, "n": 0, "signals": [], "note": "盯盘清单为空"}
    # 候选池里已在手动清单的票不重复扫（手动项优先，避免同票两条信号）
    _seen = {str(t.get("code")) for t in targets}
    rot_new = [r for r in rot if str(r.get("code")) not in _seen]
    _seen.update(str(r.get("code")) for r in rot_new)
    news_new = [n for n in news if str(n.get("code")) not in _seen]
    _seen.update(str(n.get("code")) for n in news_new)
    patt_new = [p for p in patt if str(p.get("code")) not in _seen]
    _seen.update(str(p.get("code")) for p in patt_new)
    built_new = [b for b in built if str(b.get("code")) not in _seen]
    codes = [str(t["code"]) for t in targets][:MAX_CODES]
    codes += [str(r["code"]) for r in rot_new][:ROTATION_MAX]
    codes += [str(n["code"]) for n in news_new][:NEWS_MAX]
    codes += [str(p["code"]) for p in patt_new][:PATTERN_MAX]
    codes += [str(b["code"]) for b in built_new][:BUILT_MAX]
    # 来源标记：候选池的票在推送里要写明，否则用户会以为是自己加的
    _src = {str(t.get("code")): (t.get("source") or "manual") for t in targets}
    _src.update({str(r["code"]): "rotation" for r in rot_new})
    _src.update({str(n["code"]): "news" for n in news_new})
    _src.update({str(p["code"]): "pattern" for p in patt_new})
    _src.update({str(b["code"]): "built" for b in built_new})
    _rot_map = {str(r["code"]): r for r in rot_new}
    _news_map = {str(n["code"]): n for n in news_new}
    _patt_map = {str(p["code"]): p for p in patt_new}
    _built_map = {str(b["code"]): b for b in built_new}

    from app import tencent
    depth = tencent.get_depth_batch(codes)
    if not depth:
        return {"ok": False, "error": "行情获取失败", "signals": []}

    elapsed = _elapsed_trading_min()
    signals: List[Dict] = []
    snapshots = {}
    # ★★ 2026-12-01：持仓视角 —— `list_targets()` 已合并持仓，但只有 `source`
    #   标记不够用，要把成本和股数映射给每只票（零额外查询，同一次结果里就有）。
    port_map = {str(t.get("code")): t for t in targets
                if str(t.get("source")) == "portfolio"}
    # ★ 2026-11-29：关键位一次批量取（原每只 1 次往返，远程库上 N 只 = N×0.5s 纯等待）
    lv_map = get_levels_batch(codes, d)

    for code in codes:
        q = depth.get(code) or {}
        price = q.get("price") or 0
        prev = q.get("prev_close") or 0
        if price <= 0:
            continue

        lv = lv_map.get(code) or {}
        # ★ 2026-12-01：`detail_json` 里没有 `prev_date` 的是**旧格式坏数据**
        #   （阻力用了「上上日」收盘，见 `_kline_context` 注释）⇒ 读到就重算覆盖。
        #   这是一次性自愈：重算后的记录带 `prev_date`，之后不再触发。
        if not lv or "prev_date" not in str(lv.get("detail_json") or ""):
            lv = compute_levels(code, d, prev)
        R = lv.get("resistance") or 0
        S = lv.get("support") or 0

        _rot = _rot_map.get(code) or {}
        _news = _news_map.get(code) or {}
        _patt = _patt_map.get(code) or {}
        _built = _built_map.get(code) or {}
        base = {"code": code, "name": q.get("name") or "",
                "price": price, "prev_close": prev,
                "resistance": R, "support": S,
                # ★ 2026-12-26：建仓个股买点（首 tab 快照直接带，前端算当前涨跌）
                "buy_price": _built.get("buy_price"),
                # ★ 2026-12-13：来源标记 —— 推送/前端必须能分清"我加的"与"候选池的"
                "tag": _src.get(code) or "manual",
                "plate": _rot.get("plate") or (_news.get("theme") or ""),
                "stage": _rot.get("stage"),
                "phase": _rot.get("phase"),
                "reason": _rot.get("reason") or _news.get("reason"),
                # ★ 2026-12-20：消息映射候选池的标记（方向/主线/分组）
                "theme": _news.get("theme") or _rot.get("plate") or "",
                "direction": _news.get("direction") or "",
                "group": _news.get("group") or "",
                "tags": _news.get("tags") or [],
                # ★ 2026-12-22：形态池标记（缩量启动 + 板块/行业，前端卡徽标用）
                "pattern_board": _patt.get("board") or "",
                "pattern_industry": _patt.get("industry") or "",
                "signal_date": (_rot.get("signal_date") or _news.get("signal_date")
                                or _patt.get("signal_date")),
                "expire_date": _rot.get("expire_date") or _news.get("expire_date"),
                # ★ 2026-11-29（情报行）：均价/涨跌停一并下发，前端「关键价位」悬浮卡用
                "avg_price": q.get("avg_price"),
                "limit_up": q.get("limit_up"), "limit_down": q.get("limit_down"),
                # ★★ 2026-12-01：**量能必须随信号带上** —— 实测 AI 拿不到量比时
                #   会自己编"放量站上阻力"（幻觉）。给它真数字，它才会说"量比 1.12"。
                "volume_ratio": q.get("volume_ratio"),
                "bid_diff": q.get("bid_diff"),
                "amount": q.get("amount"),
                # ★★ 2026-12-01（持仓视角）：成本/股数，非持仓票为 None
                "cost": (port_map.get(code) or {}).get("cost") or None,
                "shares": (port_map.get(code) or {}).get("shares") or None}

        # ★★ 2026-12-02（用户："加一条涨停日不判突破，同时审视阻力=昨收是否合理"）：
        #   【为什么涨停不能判"突破"】`resistance = 昨收` ⇒ 涨停时
        #   `price = 昨收 × 1.1`，「突破昨收」是**恒等式**，零信息量；
        #   更糟的是**连续涨停的票会天天推一条**，实测 002164 宁波东力
        #   19.73 → 21.70 → 23.17 → 25.49 → 26.06 连拉 4 板，天天命中"突破"。
        #   ⇒ 用快照自带的 `limit_up` 判定（**不自己算板幅**：主板 10% /
        #     创业板·科创 20% / 北交所 30% / ST 5%，腾讯直接给价格，用它最准）。
        #   ⚠️ 容差 0.5%：涨停价有分位舍入，`price == limit_up` 常差一分钱。
        #   ⚠️ 跌停同理：`price = 昨收 × 0.9` 必然"跌破支撑"，也是恒等式。
        _lu = float(q.get("limit_up") or 0)
        _ld = float(q.get("limit_down") or 0)
        _at_lu = bool(_lu > 0 and price >= _lu * 0.995)
        _at_ld = bool(_ld > 0 and price <= _ld * 1.005)
        # 供 AI 判断"这是涨停，不是突破"（否则它只会说"大涨站上阻力"）
        if _at_lu or _at_ld:
            base["涨跌停"] = "涨停" if _at_lu else "跌停"

        # ① 突破阻力（涨停时不判 —— 见上方注释）
        if R and not _at_lu and price >= R * (1 + BREAK_PCT):
            signals.append({**base, "kind": "breakout",
                            "detail": "现价 %.2f 突破阻力 %.2f（+%.2f%%）"
                                      % (price, R, (price / R - 1) * 100)})
        # ② 跌破支撑（跌停时不判）
        if S and not _at_ld and price <= S * (1 - BREAK_PCT):
            signals.append({**base, "kind": "breakdown",
                            "detail": "现价 %.2f 跌破支撑 %.2f（%.2f%%）"
                                      % (price, S, (price / S - 1) * 100)})

        # ★★★ 2026-12-02（缺陷 #3「修得过火」的修正，回灌数据推翻了我的判断）：
        #   【12-02 第一版错在哪】「涨停不判突破」语义是对的（`price=昨收×1.1`
        #   ⇒ 突破是恒等式），但我**直接把信号整条丢弃**了。
        #   【回灌 9948 条实测】涨停日是全样本**唯一正期望**的类型：
        #     涨停日   n=224    次日 **+1.28%**  T+3 +0.95%  胜率 **53.1%**
        #     普通突破 n=7102   次日 −0.30%              胜率 43.9%
        #   ⇒ 丢掉涨停 = 丢掉唯一有 alpha 的信号。
        #   【正解】涨停不叫"突破"（语义），但**单独作为一类信号推**（保留价值）。
        #   ⚠️ 去重键仍是 `(date, code, kind)` ⇒ 同一票同日最多推一次；
        #     封板状态下每轮都会命中，靠去重挡住，不会刷屏。
        #   ⚠️ `_FRESH_ADDED`（新加票首轮不推）对它同样生效 —— 合理：
        #     新加的票当天已涨停，不该被当成"我刚加它就出事"。
        if _at_lu:
            signals.append({**base, "kind": "limit_up",
                            "detail": "封涨停 %.2f（昨收 %.2f，+%.2f%%）"
                                      % (price, prev, (price / prev - 1) * 100
                                         if prev > 0 else 0)})
        if _at_ld:
            # 跌停同样单列（对称）。⚠️ 与涨停不同：**没有任何统计支撑**
            #   （回灌样本里跌停日太少，未做结论）⇒ 只作风险提示，不当机会信号。
            signals.append({**base, "kind": "limit_down",
                            "detail": "封跌停 %.2f（昨收 %.2f，%.2f%%）"
                                      % (price, prev, (price / prev - 1) * 100
                                         if prev > 0 else 0)})

        # ③ 大额压单 / 托单（连续 2 次快照才报）
        thr = _wall_threshold(q.get("volume"), elapsed)
        asks = q.get("asks") or []
        bids = q.get("bids") or []
        top_ask = max(asks, key=lambda x: x[1]) if asks else None
        top_bid = max(bids, key=lambda x: x[1]) if bids else None
        last = _last_wall.get(code) or {}
        cur_snap = {}

        if top_ask and top_ask[1] >= thr:
            cur_snap["ask"] = (top_ask[0], top_ask[1])
            if last.get("ask") and abs(last["ask"][0] - top_ask[0]) < 1e-6:
                signals.append({**base, "kind": "wall_ask",
                                "detail": "卖 %.2f 挂单 %.1f 万手（连续 2 次，阈值 %.1f 万手）"
                                          % (top_ask[0], top_ask[1] / 1e4, thr / 1e4)})
        if top_bid and top_bid[1] >= thr:
            cur_snap["bid"] = (top_bid[0], top_bid[1])
            if last.get("bid") and abs(last["bid"][0] - top_bid[0]) < 1e-6:
                signals.append({**base, "kind": "wall_bid",
                                "detail": "买 %.2f 挂单 %.1f 万手（连续 2 次，阈值 %.1f 万手）"
                                          % (top_bid[0], top_bid[1] / 1e4, thr / 1e4)})
        _last_wall[code] = cur_snap

        snapshots[code] = {**base, "kind": "snapshot",
                           "detail": "阻力 %.2f / 支撑 %.2f | 委差 %.0f 手"
                                     % (R, S, q.get("bid_diff") or 0),
                           "asks": asks, "bids": bids,
                           "wall_thr": round(thr, 0)}

    # ★★ 2026-12-22（用户："提醒有点频繁，只需要提醒比较重要的"）：
    #   只保留重要信号进入去重/落库/推送；压单/托单仍照常维护五档盘口与 _last_wall，
    #   但不生成提醒信号（想恢复可设 WATCH_RADAR_PUSH_KINDS 含 wall_ask/wall_bid）。
    signals = [s for s in signals if s.get("kind") in PUSH_KINDS]

    # 去重（每票每类每日一次）
    ensure_tables()
    fresh = []
    for s in signals:
        try:
            exists = db.fetch_one(
                f"SELECT 1 AS x FROM {_T_LOG} WHERE date=%s AND code=%s AND kind=%s",
                (d, s["code"], s["kind"]))
        except Exception:
            exists = None
        if exists:
            continue
        fresh.append(s)

    # ★★ 2026-11-28 审查修（真 bug）：`push=False` 是**页面查看**，绝不能写日志 ——
    #   否则用户打开页面看一眼，信号就被写进 watch_signal_log，
    #   后端的 watch_radar_loop 会判定"今日已推"而**不再推企微**，
    #   正好违背用户"避免突破关键价位后没收到提醒"的初衷。
    if not push:
        return {"ok": True, "date": d, "n": len(codes),
                "n_signal": len(signals), "n_fresh": len(fresh), "pushed": 0,
                "signals": signals, "snapshots": list(snapshots.values()),
                "note": "push=False（仅查看），不写日志、不影响后续推送"}

    # ★★ 2026-12-01（用户："现在我添加一个，昨天突破的，也被推送到企微了"）：
    #   新加入的票首轮**只建基线**。它的"突破"多半是昨天就发生、今天延续的状态，
    #   对用户不是新闻；把它当信号推，等于把"我开始盯它"读成"它刚出事"。
    #   每只票只跳过一次（推送轮清掉标记），下一轮真实变化照常推。
    _new_codes = {c for c, dd in _FRESH_ADDED.items() if dd == d}
    if _new_codes:
        _kept = [s for s in fresh if str(s.get("code")) not in _new_codes]
        _dropped = len(fresh) - len(_kept)
        fresh = _kept
        for _c in list(_new_codes):
            _FRESH_ADDED.pop(_c, None)
        if _dropped:
            print(f"[watch-radar] baseline only (newly added): {_dropped} skipped")

    pushed = 0
    if fresh and push and PUSH_ENABLED:
        # ★★ 2026-12-01（用户："完全让 AI 作为真人实时盯盘"）：
        #   **AI 解读在推送前生成，失败自动回退模板** —— AI 挂了照样推送，
        #   不能因为模型不可用就把信号吞掉（信号的时效性 > 文案的漂亮）。
        #   `ai_comment` 内部已全 try 包住并返回 ""，这里 `or` 是双保险。
        text = format_push(fresh, ai_comment(fresh, d))
        try:
            from app.flash import wechat
            wechat.push_markdown_batched("个股盯盘提醒", text, category="alert")
            pushed = len(fresh)
        except Exception as e:
            print(f"[watch-radar] push failed: {str(e)[:80]}")
    for s in fresh:
        try:
            db.upsert(_T_LOG, {
                "date": d, "code": s["code"], "kind": s["kind"],
                "price": s.get("price"), "detail": str(s.get("detail") or "")[:300],
                "pushed_at": _now(),
            }, conflict_columns=["date", "code", "kind"])
        except Exception as e:
            print(f"[watch-radar] log failed: {str(e)[:70]}")

    return {"ok": True, "date": d, "n": len(codes),
            "n_signal": len(signals), "n_fresh": len(fresh), "pushed": pushed,
            "signals": signals, "snapshots": list(snapshots.values())}


# ────────── 仓位管理指导（★ 2026-12-02 用户："个股盯盘更希望看到仓位管理指导"）──────────
# 【为什么不是新造一套】`coach.position_sizing` 已经是全项目仓位档位的唯一实现
#   （市场层总上限 → 个股档位 → 组合层，A/B/C 三条件全部可解释）。
#   盯盘卡缺的不是算法，是**接线**：那套结果只进了决策卡，没进盯盘页。
#
# 【必须区分的两件事】档位为 0 有两种完全不同的原因（项目对此有明确纪律）：
#   · C✗ 市况禁买（defensive）—— 个股再好也不让买，**换一天可能就能买**
#   · A✗/B✗ 个股自身不行（无主力根据 / 追高）—— 换市况也白搭
#   混成一句"禁止"，用户无法判断该等还是该放弃。
#
# 【性能】冷启动 4~6s（要拉 K 线 + 宏观面板），热态 0.17s/5只（模块内有缓存）
#   ⇒ 本函数自己加 **5 分钟** 缓存，且**绝不放 `quotes()`**（那是 3 秒轮询）。
_POS_CACHE = {"ts": 0.0, "key": "", "data": None}
_POS_TTL = 300.0


def position_guide(codes=None) -> Dict:
    """盯盘清单的**仓位管理指导**（A/B/C 三条件 + 档位 + 被谁压制）。"""
    cs = [str(c) for c in (codes or []) if str(c)][:MAX_CODES]
    if not cs:
        cs = [str(t.get("code")) for t in _cached_targets()][:MAX_CODES]
    if not cs:
        return {"ok": True, "n": 0, "items": {}, "note": "盯盘清单为空"}

    key = ",".join(cs)
    now = time.time()
    if (_POS_CACHE.get("data") is not None and _POS_CACHE.get("key") == key
            and now - float(_POS_CACHE.get("ts") or 0) < _POS_TTL):
        return _POS_CACHE["data"]

    out = {"ok": False, "n": 0, "items": {},
           "note": "仓位指导取不到（position_sizing 失败）"}
    try:
        from app.coach.position_sizing import position_sizing
        r = position_sizing(cs) or {}
        limit = r.get("total_limit_pct")
        items = {}
        for p in (r.get("positions") or []):
            c = str(p.get("code") or "")
            if not c:
                continue
            cond = p.get("conditions") or {}
            _a, _b, _c = (bool(cond.get("A_mainforce")),
                          bool(cond.get("B_not_crowded")),
                          bool(cond.get("C_regime_ok")))
            if not _c:
                blocked = "C"       # 市况禁买（最优先：再好也不让买）
            elif not _a:
                blocked = "A"
            elif not _b:
                blocked = "B"
            else:
                blocked = ""
            items[c] = {
                "label": p.get("position_label") or "",
                "pct": p.get("position_pct"),
                "suggested_pct": p.get("suggested_pct"),
                "conditions": {"A": _a, "B": _b, "C": _c},
                "blocked_by": blocked,
                # 一句人话：**这是本函数存在的意义** —— 区分"只等市况"和"这票自己不行"。
                #   前者：市况一转就能买，值得盯；后者：转档也白搭，可以放弃。
                "verdict": (
                    ("只等市况：个股 A✓B✓ 已就绪，转档即可进入下单流程"
                     if (_a and _b) else
                     "市况禁买；个股自身也有缺口（%s）—— 转档也未必能买"
                     % " ".join(x for x in ("" if _a else "A✗无主力根据",
                                            "" if _b else "B✗追高") if x))
                    if blocked == "C" else
                    ("个股自身不满足（%s）—— 市况允许也没用，先看别的"
                     % ("无主力根据" if blocked == "A" else "追高")
                     if blocked else "三条件齐备（A✓B✓C✓），可进入下单流程")),
                "reasons": (p.get("reasons") or [])[:3],
            }
        out = {"ok": True, "n": len(items), "items": items,
               "market_limit_pct": limit,
               "regime": r.get("regime") or "",
               "note": ("仓位档位来自 coach.position_sizing（A 主力根据 / B 不追高 / "
                        "C 市况）；**观察器输出，非买卖建议**")}
    except Exception as e:
        print(f"[watch-radar] position guide failed: {str(e)[:70]}")    # ASCII（铁律⑥）

    _POS_CACHE.update({"ts": now, "key": key, "data": out})
    return out


# ────────── AI 盯盘解读（★ 2026-12-01 用户："完全让 AI 作为真人实时盯盘"）──────────
# 【架构结论：AI 只能做**解释层**，不能做**触发层**】实测依据：
#   · LLM 单次 ~11s（`sensenova-6.8-flash-lite`），而快照 3s 一刷
#     ⇒ 让 AI 决定"要不要提醒"必然迟到 ⇒ 触发必须留在 `scan_once` 的规则里（毫秒级）
#   · `watch_signal_log` 实测**一天 15 条**（13 只票 / 3 类）
#     ⇒ 15 次/天 × 11s 完全负担得起，**不需要**队列/批量/节流那套复杂设计
#   ⇒ 分工：**规则盯（毫秒）→ 规则判（毫秒）→ AI 说（11s，只在有事时）→ 代码记（去重已在）**
#
# 【为什么 AI 有权"说可以忽略"】真人盯盘的价值不在于把每条异动都念一遍，
#   而在于**筛掉噪音**。所以要允许它否定信号 —— 否则只是把模板换了个说法。
#
# 【纪律】① 只解读给定的数字，禁止自己推算/补全
#        ② 禁止目标价、买卖点、"建议买入"
#        ③ 失败静默 ⇒ 调用方回退 `format_push` 模板（AI 挂了不影响推送到账）
_AI_KIND_CN = {"breakout": "突破阻力", "breakdown": "跌破支撑",
               "wall_ask": "卖盘大额压单", "wall_bid": "买盘大额托单",
               # ★ 2026-12-02（缺陷 #3）：封板是独立一类，不是"突破/跌破"
               "limit_up": "涨停封板", "limit_down": "跌停封板"}

_AI_SYSTEM = """你在帮一个人盯 A 股，角色是"有经验的朋友在旁边看一眼，说句人话"。

【硬规则】
1. 只能使用给你的事实，禁止推算、补全、脑补任何没给的数字。
2. 禁止给目标价、买卖点，禁止说"建议买入/卖出/加仓/减仓"。
3. 禁止"必涨""一定会""大概率"这类确定性表述。
4. 只说 1~2 句，总计不超过 80 个汉字。不要分点、不要标题、不要开场白。
5. 如果信号量级一般（比如挂单刚过阈值、突破幅度很小），直接说"可忽略"并说明理由。
6. 数据里没有的东西一律不要提，特别是：
   · 没给"量比" ⇒ 不许说"放量/缩量/量能配合"（**这是最容易编的地方**）
   · 没给"委差" ⇒ 不许说"买盘强/卖盘重"
   · 没给板块/资金/消息 ⇒ 不许提板块效应、主力意图、有无利好
   · 没给历史K线 ⇒ 不许说"前高/前低/新高/新低/箱体/趋势线/均线"
     （"突破阻力"就只说突破阻力，**阻力=昨收**，不是前高）
7. 位置高低一律用给你的"距涨停%/距支撑%/距阻力%"判断，**不要自己减**。
   例如距涨停 4.7% 就不叫"接近涨停"。
7.1 若事实里有 `涨跌停 = 涨停` 或 `跌停` ⇒ **这是"封板状态"，不是"突破/跌破"**：
   · 涨停 ⇒ 说"涨停"，**不许说"突破阻力/强势站上/放量突破"**（昨收在下方 10%，突破是恒等式）
   · 跌停 ⇒ 说"跌停"，不许说"跌破支撑"
   · 封板时 `距阻力%` 会显示 +10% 这种大数，那是**板幅**不是"突破幅度"，别拿它吹强势
7.2 若信号类型是「涨停封板」或「跌停封板」：
   · 这是**当日状态**，不是走势判断 ⇒ 只说封板本身（价格、板幅、给了量比才说量能）
   · **禁止预测次日**：不许说"明天大概率高开/还要涨/继续跌" —— 个股层面没有数据支持
   · **禁止**把封板说成"值得买/可以追"
   · 跌停封板且是持仓票 ⇒ 按第 9 条**先报盈亏**，这是持仓人最关心的
8. **大盘**（有就给判断用，没有就一个字都别提）：
   · 若"数据已过时"为 true，或根本没有"大盘"字段 ⇒ **完全不要提大盘/指数/涨跌家数**
   · 上涨家数远多于下跌（普涨）⇒ 个股突破大概率随大流，可轻描淡写
   · 下跌家数远多于上涨（普跌）⇒ 个股突破是逆势强度，值得说
   · 指数大跌时的个股跌破 ⇒ 多半是系统性的，不是个股自身问题
9. **持仓票**（事实里有 `持仓` 对象就是持仓；**没有就是自选，不许出现任何持仓字眼**）：
   · ⚠️ **没有 `持仓` 对象的票，一个字都不许提"持仓/浮盈/亏损/成本"**
     （实测：对一只自选票说出"持仓浮盈1.11%"，那其实是涨跌幅 —— 会彻底误导）
   · 有 `持仓` 对象时：**第一个分句必须先说持仓盈亏**，且**只能引用 `持仓.盈亏%`**。
     同层的 `距阻力% / 距支撑% / 距涨停%` 是**价位距离，不是盈亏**，
     混用会出错（实测：浮盈 2.44% 被说成"浮盈 2.67%"，那是距阻力）
   · `持仓.盈亏%` 是**现在**；`持仓.若跌到支撑时盈亏%` 是**假设继续跌到支撑**：
     - 现在浮盈、跌到支撑为负 ⇒ "跌到支撑就转为亏损"
     - 现在已经亏、跌到支撑更亏 ⇒ "继续跌到支撑亏损会扩大到 X%"
     - 见到 `持仓.支撑 = 已跌破` ⇒ 只直说**已跌破**，不许再讲"跌到支撑"
     ⚠️ 不要照抄上面句式，按实际有的字段选；都对不上就只报数字
   · 但**仍然禁止任何买卖建议** —— 不许说加仓/减仓/割肉/补仓/持有/离场
   · 自选票只说走势强弱，不要暗示"可以买"
10. **主线**（当日 AI 归纳的政策/资金主线，可能没有）：
    · **先判断这只票是否落在这几条主线里**（行业/主题对应得上就算）。
      **对得上就必须点出关联**，哪怕个股涨幅很小 —— 关联本身就是信息，
      "属于今天政策点名的板块"比"涨了 1% 可忽略"有用得多
    · 表述成**事实关联**（"今天政策点名券商保险，它属保险板块"），不是推荐
    · 但**绝不许因此说"该买/可以买/值得关注"**：把关联摆出来，决策是用户的事
    · 主线没提到的板块，**不许硬套**；确实对不上就干脆不提
    · 有 `注意` 字段说明主线不是当天生成的 ⇒ 别把它当成今天的政策
11. **今日已发生**（同一只票今天早些时候推过的信号）：
    · 有这个字段 ⇒ 说清先后关系（如"早盘突破过，现在又出现托单承接"），
      **不要当成第一次看到**
    · 结合历史判断是**加强**（同方向反复）还是**抵消**（方向相反，如先突破后跌破）
    · 没有这个字段 ⇒ 就是今天第一次，**一个字都别提"之前/早盘/上周"**

【判断参考】突破/跌破看幅度与位置；压单看它是否挡住上行；托单看是否只托不拉。
但这些都是参考，不要为了凑话说而编理由。宁可只说半句，也不要补一个没根据的形容。"""


# ────────── 大盘背景（★ 2026-12-01：让 AI 从"看个股"变成"看盘面"）──────────
# 【为什么需要】同样的"突破"，在普涨日和普跌日含义完全相反：
#   · 4000 家上涨时的突破 ⇒ 大概率随大流，不值得单独说
#   · 4000 家下跌时的突破 ⇒ 逆势强势，才值得看一眼
#   不给这个上下文，AI 只能孤立地平铺直叙"XX 突破了"，跟模板没区别。
#
# 【为什么必须带 stale 标记】`_cache["stocks"]` 在非盘中是**上一次收盘快照**
#   （实测 12-01 凌晨跑，`as_of=02:00`，其实是 11-30 的收盘数据）。
#   拿隔夜数据当盘中背景**比不给更糟** —— 会让 AI 说出"今天普涨 4469 家"
#   这种彻底错误的话，而用户无从分辨。
#   ⇒ 超过 10 分钟未刷新一律 `数据已过时=True`，prompt 明令此时不准引用大盘。
_MKT_CACHE = {"ts": 0.0, "data": None}
_MKT_TTL = 60.0


def _market_context() -> Dict:
    """大盘背景：指数 + 涨跌家数 + 成交额 + 涨跌停。**复用 `flash_brief._market_section`**。

    零新增数据源：那边已经在给日报/快讯简报算这套东西（含 `limit_stats` 唯一涨跌停口径）。
    TTL 60s：信号一天 15 条，大盘不需要 3 秒级。
    """
    now = time.time()
    c = _MKT_CACHE.get("data")
    if c is not None and now - float(_MKT_CACHE.get("ts") or 0) < _MKT_TTL:
        return c
    out = {}
    try:
        from app.flash_brief import _market_section
        m = _market_section() or {}
        out = {
            "指数": [{"名称": i.get("name"), "涨跌幅%": i.get("chg_pct")}
                     for i in (m.get("indices") or []) if i.get("chg_pct") is not None],
            "上涨家数": m.get("up"), "下跌家数": m.get("down"),
            "涨停": m.get("limit_up"), "跌停": m.get("limit_down"),
            "成交额亿": m.get("amount_yi"),
            "数据时刻": m.get("as_of"),
        }
        # ⚠️ **不能用 `last_update` 判断新鲜度** —— `restore_market_snapshot()`
        #   灌收盘快照时会把 `last_update` 设成**恢复那一刻**，不是数据时刻。
        #   实测 12-01 凌晨：快照是 11-30 收盘的，`last_update` 却是刚刚，
        #   于是 `now - ts ≈ 0` ⇒ 误判"新鲜" ⇒ AI 说出"大盘普涨 4469 家"
        #   （而那是昨天的事）。这个坑正是 `tencent.py` 注释里提示过的同款。
        # ⇒ 改用**是否在交易时段**判断：`_cache` 盘中 120s 刷一次，必然新鲜；
        #   非盘中则一定是上一个收盘快照，一律标过期。
        try:
            from app.flash import rules as _rules
            _is_open = bool(_rules.get_china_market_status().get("is_open"))
        except Exception:
            _is_open = False
        out["数据已过时"] = not _is_open
        if not _is_open:
            out["说明"] = "非交易时段，此大盘是上一收盘数据，**禁止引用**"
    except Exception as e:
        print(f"[watch-radar] market ctx failed: {str(e)[:70]}")    # ASCII（铁律⑥）
        return {}
    _MKT_CACHE.update({"ts": now, "data": out})
    return out


def _today_timeline(codes: List[str], day: str = None) -> Dict[str, List[Dict]]:
    """当日**已推**信号时间线（按 code 分组）—— 给 AI 做"这只票今天发生过什么"的记忆。

    【为什么需要】`scan_once` 的去重键是 `(date, code, kind)`，即
    **同票同类型每天只推一次，但不同类型仍会再推**。实测 11-30：
      `000725 京东方Ａ` 09:15 breakout（突破）→ 10:46 wall_bid（大额托单）
    而 AI 每次调用都是**无状态**的 ⇒ 10:46 那次它不知道早盘突破过，
    只能孤立地说"出现了托单"，说不出"早盘突破之后又出现托单承接"这种连贯判断。

    【为什么一次查全表】实测一天 15 条，按 code 逐个查纯属浪费往返（远程库 0.3~0.9s/次）。
    """
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    try:
        rows = db.fetch(
            f"SELECT code, kind, detail, pushed_at FROM {_T_LOG} "
            f"WHERE date=%s ORDER BY pushed_at", (d,)) or []
    except Exception as e:
        print(f"[watch-radar] timeline read failed: {str(e)[:70]}")     # ASCII（铁律⑥）
        return {}
    want = {str(c) for c in codes}
    out: Dict[str, List[Dict]] = {}
    for r in rows:
        c = str(r.get("code") or "")
        if c not in want:
            continue
        out.setdefault(c, []).append({
            "时间": str(r.get("pushed_at") or "")[11:16],
            "类型": _AI_KIND_CN.get(str(r.get("kind")), str(r.get("kind"))),
            "详情": str(r.get("detail") or "")[:60],
        })
    return out


# ────────── 当日政策主线（★ 2026-12-01：用户"AI 盯盘也应该知道当前的政策情况和所处位置"）──────────
# 【用户的原话与场景】"我看到中国人寿小涨两个点，也看到了 AI 指明了直接利好券商板块
#   及保险，但我还是犹豫，不敢买 —— 这些应该是比较明确的信号。"
#   ⇒ 信息其实都摆在眼前，缺的是**把"个股异动"和"今天市场在交易什么"连起来**的那一步。
#     没有这一层，"保险涨 2%" 和 "钢铁涨 2%" 在 AI 眼里完全一样。
#
# 【数据来源】`jin10_tidy` 的 AI 主线归纳（日报/工作台已在用同一份产物）。
#   ⚠️ **必须用 `load`（读当日已生成结果，~2s）而不是 `summarize`（会再调一次 LLM）**
#      —— 一天 15 条信号，绝不能每条都触发一次主线生成。
_POL_CACHE = {"ts": 0.0, "day": "", "data": None}
_POL_TTL = 600.0        # 10 分钟：主线一天只生成一次，缓存久一点没关系
_POL_MAX_CHARS = 900    # 5 条主线原文 2000+ 字，全塞会把个股事实挤到后面被忽略


def _policy_context(day: str = None) -> Dict:
    """当日 AI 主线归纳（含政策点名的板块）。取不到返回 `{}`，prompt 里就不提政策。"""
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    now = time.time()
    c = _POL_CACHE.get("data")
    if (c is not None and _POL_CACHE.get("day") == d
            and now - float(_POL_CACHE.get("ts") or 0) < _POL_TTL):
        return c
    out = {}
    try:
        from app import jin10_tidy as _jt
        j = _jt.load(day=d) or {}          # ⚠️ 只调一次：`load` 是 DB 查询 ~2s
        s = str(j.get("summary") or "").strip()
        if s:
            # 去掉模型的开场白（实测每次都带"好的，根据您提供的…"）
            for _p in ("好的，根据您提供的消息汇总，我为您归纳出以下几条市场主线：",
                       "好的，根据您提供的", "好的，"):
                if s.startswith(_p):
                    s = s[len(_p):].strip()
                    break
            out["主线"] = s[:_POL_MAX_CHARS]
            nd = str(j.get("date") or "")[:10]
            if nd and nd != d:
                out["注意"] = f"主线生成于 {nd}，不是当天"
    except Exception as e:
        print(f"[watch-radar] policy ctx failed: {str(e)[:70]}")     # ASCII（铁律⑥）
        return {}
    _POL_CACHE.update({"ts": now, "day": d, "data": out})
    return out


def ai_comment(signals: List[Dict], day: str = None) -> str:
    """把盯盘信号解读成一句人话。**失败返回空串**（调用方回退模板）。

    只做解释，不改任何阈值/判定 —— 项目红线：不造未经检验的闸门。
    """
    if not signals:
        return ""
    try:
        # ★ 2026-12-01（对话记忆）：当日该票已推过的信号 —— 一次查全表再分组
        _tl = _today_timeline([str(s.get("code")) for s in signals], day)
        facts = []
        for s in signals:
            prev = float(s.get("prev_close") or 0)
            price = float(s.get("price") or 0)
            it = {
                "代码": s.get("code"), "名称": s.get("name"),
                "类型": _AI_KIND_CN.get(s.get("kind"), s.get("kind")),
                "现价": round(price, 2),
                "昨收": round(prev, 2),
            }
            if prev > 0:
                it["涨跌幅%"] = round((price / prev - 1) * 100, 2)
            if s.get("resistance"):
                it["阻力位"] = round(float(s["resistance"]), 2)
            if s.get("support"):
                it["支撑位"] = round(float(s["support"]), 2)
            if s.get("limit_up"):
                it["涨停价"] = round(float(s["limit_up"]), 2)
                # ★★ 2026-12-01：**凡是需要减法的，代码算好再给**。
                #   实测：只给"涨停价 31.08 / 现价 29.67"，AI 自己减完写成
                #   "已接近涨停"（实际差 4.7%，不算接近）—— 它算错了，且无从核对。
                #   直接给"距涨停%"，这类错误从源头消失。
                if price > 0:
                    it["距涨停%"] = round((float(s["limit_up"]) / price - 1) * 100, 2)
            if s.get("support") and price > 0:
                it["距支撑%"] = round((price / float(s["support"]) - 1) * 100, 2)
            if s.get("resistance") and price > 0:
                it["距阻力%"] = round((price / float(s["resistance"]) - 1) * 100, 2)
            # ★ 2026-12-02：涨停/跌停是一个**状态**，不是"突破"。
            #   不给这个字段，AI 看到 `距阻力 +10%` 只会说"强势突破"，而真相是"涨停封板"。
            if s.get("涨跌停"):
                it["涨跌停"] = s["涨跌停"]
            # ★★ 2026-12-01（持仓视角）：有成本才是持仓票。
            #   同样遵守"需要减法就代码算好"—— 尤其"跌破支撑时盈亏%"，
            #   这是持仓人最关心的那个数（支撑 = min(昨收, 近5日低)），
            #   让 AI 自己拿 support 和 cost 相除，一定会算错。
            _cost = float(s.get("cost") or 0)
            if _cost > 0 and price > 0:
                _pnl = (price / _cost - 1) * 100
                # ⚠️ **必须收进子对象**：原来平铺成 `持仓成本/浮动盈亏%/持仓状态`，
                #   和 `涨跌幅%/距涨停%/距支撑%/距阻力%` 挤在同一层 —— 六个百分比
                #   长得几乎一样，实测 AI 把「距阻力 2.67%」说成「浮盈 2.67%」
                #   （真实浮盈是 2.44%）。结构化以后语义唯一，不会串。
                _hold = {
                    "成本": round(_cost, 2),
                    "盈亏%": round(_pnl, 2),
                    # 只给数字它不看，给结论它就当第一顺位（实测）
                    "状态": ("浮盈" if _pnl > 0.5
                             else ("亏损" if _pnl < -0.5 else "基本持平")),
                }
                # ⚠️ **只在支撑仍在下方的时给这个字段**。`breakdown` 信号意味着
                #   `price <= support`，此时"跌到支撑的盈亏"反而比现价**更好**
                #   ⇒ 实测 AI 说出"已亏 8%，跌破支撑亏损会扩大到 7.1%"（越来越少）。
                _sup = float(s.get("support") or 0)
                if _sup > 0 and price > _sup:
                    _hold["若跌到支撑时盈亏%"] = round((_sup / _cost - 1) * 100, 2)
                elif _sup > 0 and price <= _sup:
                    _hold["支撑"] = "已跌破"
                it["持仓"] = _hold
            # ★ 量能/委差：不给就会编（实测"放量"是幻觉）
            if s.get("volume_ratio") is not None:
                it["量比"] = s["volume_ratio"]
            if s.get("bid_diff") is not None:
                it["委差手数"] = s["bid_diff"]
            if s.get("amount"):
                it["成交额万"] = round(float(s["amount"]) / 1e4, 0) \
                    if float(s["amount"]) > 1e6 else s["amount"]
            # ★★ 2026-12-01（对话记忆）：这只票今天早些时候发生过什么。
            #   排除同类型：`scan_once` 的去重键是 (date, code, kind)，
            #   同类型不会重复推；但手动重复扫描时库里可能已有当前这条 ⇒ 滤掉。
            _hist = [h for h in (_tl.get(str(s.get("code"))) or [])
                     if h.get("类型") != _AI_KIND_CN.get(s.get("kind"))]
            if _hist:
                it["今日已发生"] = _hist[-4:]      # 最多 4 条，避免把 prompt 撑长
            it["规则判定"] = str(s.get("detail") or "")
            facts.append(it)

        # ★ 2026-12-01：带大盘背景（含 stale 标记）。取不到就传 None，
        #   prompt 里明令"没有大盘就不准提大盘" —— 宁可只说个股。
        body = json.dumps({"日期": str(day or ""),
                           "大盘": _market_context() or None,
                           "主线": _policy_context(day) or None,
                           "信号": facts},
                          ensure_ascii=False)
        from app.flash import llm
        # ⚠️ `call_llm` **没有 max_tokens 参数**（签名只有 system/user/
        #   temperature/json_mode/retries/tier）—— 多传会 TypeError，
        #   然后被下面的 except 吞掉 ⇒ 永远回退模板，且日志看起来"AI 没说话"。
        #   输出长度靠 `_AI_SYSTEM` 第 4 条约束 + 下面的 120 字硬截断。
        txt = llm.call_llm(_AI_SYSTEM, body, temperature=0.2, tier="fast")
        if not txt:
            return ""
        # 清洗：去掉模型偶尔加的标题/前缀，压成单段
        t = str(txt).strip().strip("*").strip()
        for _p in ("**解读：**", "解读：", "**结论：**", "结论："):
            if t.startswith(_p):
                t = t[len(_p):].strip()
        t = " ".join(t.split())
        if len(t) > 120:
            t = t[:120].rstrip() + "…"
        return t
    except Exception as e:
        print(f"[watch-radar] ai_comment failed: {str(e)[:80]}")     # ASCII（铁律⑥）
        return ""


def format_push(signals: List[Dict], comment: str = "") -> str:
    """企微文本：**AI 一句判断 + 事实明细**，明确标注"观察器、非买卖建议、阈值未校准"。

    `comment` 是 `ai_comment()` 的产物（★ 2026-12-01）。**两段都要**：
      · 只留 AI 那句 ⇒ 用户看不到具体价格/关键位，无法自己核
      · 只留明细   ⇒ 又退回"念数字"，盯盘价值减半
    """
    ICON = {"breakout": "▲ 突破", "breakdown": "▼ 跌破",
            "wall_ask": "🧱 大额压单", "wall_bid": "🛡 大额托单",
            # ★ 2026-12-02（缺陷 #3）：封板单列，别和"突破"混在一起
            "limit_up": "🔴 涨停封板", "limit_down": "🟢 跌停封板"}
    lines = ["**个股盯盘信号**", ""]
    if comment:
        lines.append("> " + comment)      # 引用样式，一眼区分"判断"与"事实"
        lines.append("")
    for s in signals:
        # ★ 2026-12-01：持仓票标成本 —— 一眼区分"我的票"和"只是看着"
        _tag = ""
        if s.get("cost"):
            _tag = "  `持仓成本 %.2f`" % float(s["cost"])
        # ★ 2026-12-13：候选池的票**必须标出来源与理由** ——
        #   否则用户会以为是自己加进清单的票，误判"我为什么会盯这只"。
        #   理由（启动/吸筹）比题材名更能回答"它为什么在池里"，优先展示。
        if s.get("tag") == "rotation":
            _tag += "  `候选·%s`" % (s.get("reason") or s.get("plate") or "题材池")
        if s.get("tag") == "news":
            _tag += "  `候选·消息映射%s`" % (
                ("·" + str(s.get("theme"))) if s.get("theme") else "")
        lines.append("- **%s %s**  %s%s"
                     % (s.get("name") or "", s.get("code") or "",
                        ICON.get(s.get("kind"), s.get("kind")), _tag))
        lines.append("  ↳ " + str(s.get("detail") or ""))
    lines.append("")
    lines.append("口径：阻力=昨收；支撑=min(昨收, 近5日低点)；"
                 "突破/跌破幅度 0.3%；仅关键位突破/跌破与涨跌停推提醒"
                 "（压单/托单仅页面展示盘口、不推企微）。")
    lines.append("⚠️ 观察器，**不是买卖建议**；阈值未回测校准。")
    # ★ 2026-12-13：候选池纪律 —— 回测样本仅 9 笔，不能读成推荐
    if any(s.get("tag") == "rotation" for s in signals):
        lines.append("📌 「候选」= 题材轮动高置信名单（T+3 到期自动移出，回测仅 9 笔样本），"
                     "只是多盯几只，不是买入推荐。")
    if any(s.get("tag") == "news" for s in signals):
        lines.append("📌 「候选·消息映射」= 当日金十消息面 AI 解读映射个股（T+3 到期自动移出），"
                     "观察素材，不是买入推荐。")
    return "\n".join(lines)


# ★★ 2026-11-30（用户："第 1 项开始动手"）：`status()` 加 **10 秒缓存**。
#   为什么：它要查 4 次库（清单 2 张表 + 关键位批量 + 当日信号），
#   而决策卡的盯盘块与 `/watch-radar` 页**各调一次** ⇒ 同一份数据算两遍。
#   TTL 只有 10 秒（不是分钟级）：清单增删必须立刻可见 —— `add/remove_target`
#   会主动失效本缓存，用户操作后无延迟。
_STATUS_CACHE = {"ts": 0.0, "key": "", "data": None}
_STATUS_TTL = 10.0


def _pf(v) -> Optional[float]:
    """安全转正 float（None/0/负/非法 → None，不编造价位）。"""
    try:
        x = float(v)
        return x if x > 0 else None
    except (TypeError, ValueError):
        return None


def _plan_levels_map(codes: List[str], day: str) -> Dict[str, Dict]:
    """★ 2026-12-27：批量取「建仓计划」价位（口径 = `t_trade.build_plan` / `t_trade_exec`），
    供盯盘卡在「日内提醒线（阻力=昨收 / 支撑=min(昨收,近5日低)）」之外**并列展示**：
      ① `user_trade_plans` 的活跃计划（waiting/holding，取主用户）
         → buy（买点=支撑）/ stop（止损=支撑−0.5×ATR）/ target（目标=阻力）
      ② 无活跃计划的票：`t_plans` 最新 plan_date 的 feasible `build_plan` 位
         → support / resistance；止损按 `build_plan_row` 同式 `support − 0.5×ATR`
      （无 ATR 时回退 support×0.97，同 `build_plan_row`）
    返回 {code: plan}；只读、失败静默（缺 = 不显示，不编造）。
    优先级 ①（建仓/交易计划，含 `t_build`）> ②（当日 feasible 预案）。
    ⚠️ 与日内提醒线是**两套口径**：这里才是「买点/止损/目标」——不要拿昨收当建仓阻力。
    """
    out: Dict[str, Dict] = {}
    cs = list(dict.fromkeys([str(c) for c in (codes or []) if c]))[:80]
    if not cs:
        return out
    ph = ",".join(["%s"] * len(cs))

    # ① 活跃建仓/交易计划（user_trade_plans）
    try:
        uid = None
        try:
            from app.portfolio_scope import primary_user_id
            uid = primary_user_id()
        except Exception:
            uid = None
        sql = ("SELECT id, code, plan_type, buy_price, stop_loss, target, status, created_at "
               "FROM user_trade_plans WHERE code IN (" + ph + ") "
               "AND status IN ('waiting','holding')")
        params: List = list(cs)
        if uid is not None:
            sql += " AND user_id=%s"
            params.append(uid)
        sql += " ORDER BY created_at DESC"
        rows = db.fetch(sql, tuple(params)) or []
        for r in rows:
            c = str(r.get("code") or "")
            if not c or c in out:
                continue
            buy = _pf(r.get("buy_price"))
            stop = _pf(r.get("stop_loss"))
            tgt = _pf(r.get("target"))
            if not (buy or stop or tgt):
                continue
            out[c] = {
                "src": "user_trade_plans",
                "plan_id": str(r.get("id") or ""),
                "plan_type": str(r.get("plan_type") or ""),
                "status": str(r.get("status") or ""),
                "plan_date": str(r.get("created_at") or "")[:10],
                "buy": buy, "stop": stop, "target": tgt,
                "support_type": "", "space_pct": None, "ratio": None,
            }
    except Exception as e:
        print(f"[watch-radar] plan(user_trade_plans) failed: {str(e)[:70]}")     # ASCII

    # ② t_plans 最新 plan_date 的 feasible 预案（build_plan 同口径；缺 ① 的票才补）
    miss = [c for c in cs if c not in out]
    if miss:
        try:
            r = db.fetch_one(
                "SELECT MAX(plan_date) AS d FROM t_plans WHERE plan_date <= %s",
                (str(day or "")[:10],))
            pd = str((r or {}).get("d") or "")[:10]
            if pd:
                ph2 = ",".join(["%s"] * len(miss))
                rows = db.fetch(
                    "SELECT code, plan_date, support, support_type, resistance, atr, "
                    "space_pct, ratio FROM t_plans "
                    "WHERE plan_date=%s AND feasible=1 AND code IN (" + ph2 + ")",
                    (pd,) + tuple(miss)) or []
                for x in rows:
                    c = str(x.get("code") or "")
                    if not c or c in out:
                        continue
                    sup = _pf(x.get("support"))
                    res = _pf(x.get("resistance"))
                    atr = _pf(x.get("atr"))
                    if not (sup or res):
                        continue
                    stop = (round(sup - atr * 0.5, 2) if (sup and atr)
                            else (round(sup * 0.97, 2) if sup else None))
                    out[c] = {
                        "src": "t_plans",
                        "plan_id": "",
                        "plan_type": "",
                        "status": "feasible",
                        "plan_date": str(x.get("plan_date") or pd)[:10],
                        "buy": sup, "stop": stop, "target": res,
                        "support_type": str(x.get("support_type") or ""),
                        "space_pct": _pf(x.get("space_pct")),
                        "ratio": _pf(x.get("ratio")),
                    }
        except Exception as e:
            print(f"[watch-radar] plan(t_plans) failed: {str(e)[:70]}")          # ASCII
    return out


def status(day: str = None) -> Dict:
    """清单 + 当日关键位 + 已触发信号（接口/前端用，**10 秒缓存**）。"""
    ensure_tables()
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    _now = time.time()
    if (_STATUS_CACHE.get("data") is not None
            and _STATUS_CACHE.get("key") == d
            and _now - float(_STATUS_CACHE.get("ts") or 0) < _STATUS_TTL):
        return _STATUS_CACHE["data"]
    targets = list_targets()
    # ★★ 2026-12-20（核对消息映射池时发现，两个池同样受影响）：**先剔除已在手动清单的票，
    #   再截断** —— 原顺序是「先截前 15 → 再剔除手动」：前 15 里有 3 只是手动票时，
    #   页面只列 12 只、却提示"还有 N 只未显示"；而 `scan_once` 是「先去重 → 再截断」
    #   ⇒ 会出现"推送了一只页面上没列出的候选"。现在两处顺序一致，capacity 按
    #   **可展示的**候选数算（手动票本来就在上面的清单里，不该占候选池名额）。
    _seen_codes = {str(t.get("code")) for t in targets}
    # ★ 2026-12-13：候选池独立清单（名额独立，不参与 list_targets 的 30 只上限）
    _rot_all = [r for r in _rotation_rows(d) if str(r.get("code")) not in _seen_codes]
    rot = _rot_all[:ROTATION_MAX]
    # ★ 2026-12-15：容量（供"超过 15 只"的文字提示）—— 按全量去重后的候选数算
    _rot_cap = {"active": len(_rot_all), "shown": min(len(_rot_all), ROTATION_MAX),
                "hidden": max(0, len(_rot_all) - ROTATION_MAX), "max": ROTATION_MAX}
    # ★ 2026-12-20：消息映射候选池（独立通道，T+3 到期；带「消息映射+方向+主线」标记）
    _news_all = [n for n in _news_rows(d) if str(n.get("code")) not in _seen_codes]
    news = _news_all[:NEWS_MAX]
    _news_cap = {"active": len(_news_all), "shown": min(len(_news_all), NEWS_MAX),
                 "hidden": max(0, len(_news_all) - NEWS_MAX), "max": NEWS_MAX}
    # ★ 2026-12-22：日报缩量启动形态候选池（独立通道，**无到期**，只手动移除）
    _patt_all = [p for p in _pattern_rows() if str(p.get("code")) not in _seen_codes]
    patt = _patt_all[:PATTERN_MAX]
    _patt_cap = {"active": len(_patt_all), "shown": min(len(_patt_all), PATTERN_MAX),
                "hidden": max(0, len(_patt_all) - PATTERN_MAX), "max": PATTERN_MAX}
    # ★★ 2026-12-26：建仓个股通道（首 tab「建仓盯盘」，名额独立、带买点）
    #   不剔除已在手动清单的票 —— 建仓个股是"做对了没有"的盯盘视图，即使同一只票
    #   也在手动清单，首 tab 仍要能看到它的买点与已发生买卖做T点位。
    built = built_targets()
    # ★ 2026-11-29：关键位一次批量取（原每只 1 次往返，远程库上 N 只 = N×0.5s 纯等待）
    # ★ 2026-12-20：消息映射也进入「直接盯盘」⇒ 关键位批量必须带上 news 代码（否则卡片无撑/阻）
    lv_map = get_levels_batch(
        [str(t.get("code")) for t in targets]
        + [str(r.get("code")) for r in rot]
        + [str(n.get("code")) for n in news]
        + [str(p.get("code")) for p in patt]
        + [str(b.get("code")) for b in built], d)
    # ★ 2026-12-27：并列下发「建仓计划位」（build_plan 同口径：买点/止损/目标），
    #   与上面的日内提醒线（阻力=昨收/支撑=min(昨收,近5日低)）是两套口径，绝不混用
    _plan_map = _plan_levels_map(
        [str(t.get("code")) for t in targets]
        + [str(r.get("code")) for r in rot]
        + [str(n.get("code")) for n in news]
        + [str(p.get("code")) for p in patt]
        + [str(b.get("code")) for b in built], d)
    out = []
    for t in targets:
        code = str(t.get("code"))
        lv = lv_map.get(code) or {}
        out.append({"code": code, "name": t.get("name") or "",
                    "support": lv.get("support"), "resistance": lv.get("resistance"),
                    "s_src": lv.get("s_src"), "r_src": lv.get("r_src"),
                    "plan": _plan_map.get(code),
                    # ★ source: manual（用户自定义）/ portfolio（默认跟随持仓）
                    "source": t.get("source") or "manual"})
    # 候选池 targets（带题材/到期/影子收益，前端 tab 用）
    rot_out = []
    for r in rot:
        code = str(r.get("code"))
        lv = lv_map.get(code) or {}
        rot_out.append({**r,
                        "support": lv.get("support"),
                        "resistance": lv.get("resistance"),
                        "s_src": lv.get("s_src"), "r_src": lv.get("r_src"),
                        "plan": _plan_map.get(code)})
    # ★ 2026-12-20：消息映射候选池 targets（带「消息映射」/方向/主线标记 + 到期）
    # ★ 同日：与手动/题材卡一样下发撑/阻（WatchChartPane 画线 + 已突破/已跌破/距关键位）
    news_out = []
    for n in news:
        code = str(n.get("code"))
        lv = lv_map.get(code) or {}
        news_out.append({**n,
                         "support": lv.get("support"),
                         "resistance": lv.get("resistance"),
                         "s_src": lv.get("s_src"), "r_src": lv.get("r_src"),
                         "plan": _plan_map.get(code)})
    _news_date = max((x.get("signal_date") or "" for x in news_out), default="")
    # ★ 2026-12-22：形态候选池 targets（带日报形态字段 + 撑/阻），无到期
    patt_out = []
    for p in patt:
        code = str(p.get("code"))
        lv = lv_map.get(code) or {}
        patt_out.append({**p,
                         "support": lv.get("support"),
                         "resistance": lv.get("resistance"),
                         "s_src": lv.get("s_src"), "r_src": lv.get("r_src"),
                         "plan": _plan_map.get(code)})
    # ★★ 2026-12-26：建仓个股 targets（带买点 buy_price/buy_date/shares + 撑/阻）
    built_out = []
    for b in built:
        code = str(b.get("code"))
        lv = lv_map.get(code) or {}
        built_out.append({**b,
                          "support": lv.get("support"),
                          "resistance": lv.get("resistance"),
                          "s_src": lv.get("s_src"), "r_src": lv.get("r_src"),
                          "plan": _plan_map.get(code)})
    try:
        logs = [dict(r) for r in (db.fetch(
            f"SELECT * FROM {_T_LOG} WHERE date=%s ORDER BY pushed_at DESC", (d,)) or [])]
    except Exception:
        logs = []
    # ★ 2026-11-28：告诉前端当前清单是"自定义"还是"持仓默认"（用户："默认取持仓"）
    # ★ 2026-11-29：改从 list_targets 结果里数 —— 原来重复查一次表（多一次远程往返）
    _n_manual = sum(1 for t in targets if t.get("source") == "manual")
    _n_port = sum(1 for t in targets if t.get("source") == "portfolio")
    # ★ 2026-11-29（共存语义）：手动+持仓并存 ⇒ mixed；纯手动/纯持仓/空 各自单列
    _mode = ("mixed" if (_n_manual and _n_port)
             else "manual" if _n_manual
             else "portfolio" if out else "empty")
    # ★★ 2026-12-02（用户："个股盯盘更希望看到仓位管理指导"）：
    #   把 `position_sizing` 的 A/B/C + 档位带进盯盘页。
    #   ⚠️ 冷启动 4~6s（要拉 K 线 + 宏观面板），热态 0s（本模块 5 分钟缓存）；
    #      `status()` 自身还有 10 秒缓存 ⇒ 稳态不影响页面响应。
    _pos = None
    try:
        _pos = position_guide([str(t.get("code")) for t in targets])
    except Exception as e:
        print(f"[watch-radar] status position failed: {str(e)[:70]}")   # ASCII

    res = {"ok": True, "date": d, "max_codes": MAX_CODES, "mode": _mode,
           "n_manual": _n_manual,
           "n": len(out), "targets": out, "signals": logs,
           # ★ 2026-12-13：候选池独立通道（名额独立，T+3 到期自动移出）
           # ★ 2026-12-15：capacity = {active, shown, hidden, max}（超过 15 只时前端提示）
           "rotation": {"max": ROTATION_MAX, "n": len(rot_out),
                        "hold_days": ROTATION_HOLD_DAYS, "targets": rot_out,
                        "capacity": _rot_cap},
           # ★ 2026-12-20：消息映射候选池（标记：消息映射+方向+主线；T+3 到期）
           "news": {"max": NEWS_MAX, "n": len(news_out), "date": _news_date,
                    "hold_days": NEWS_HOLD_DAYS, "targets": news_out,
                    "capacity": _news_cap},
           # ★ 2026-12-22：日报缩量启动形态候选池（无到期；只手动移除；预登记中非买入信号）
           "pattern": {"max": PATTERN_MAX, "n": len(patt_out), "targets": patt_out,
                       "capacity": _patt_cap},
           # ★★ 2026-12-26：建仓个股通道（首 tab「建仓盯盘」，模拟底仓 + 买点 + 已发生买卖做T点位）
           "built": {"max": BUILT_MAX, "n": len(built_out), "targets": built_out},
           # ★ 仓位管理指导（A 主力根据 / B 不追高 / C 市况 → 档位）
           "position": _pos,
           "rules": {
               "resistance": "昨收价",
               "support": "min(昨收, 近5日最低)",
               "break_pct": BREAK_PCT,
               "wall_abs": WALL_ABS, "wall_ratio": WALL_RATIO,
               "interval_sec": CHECK_INTERVAL,
               "push_kinds": list(PUSH_KINDS),
               # ★ 2026-12-27：建仓计划位（与上面日内提醒线是两套口径）
               "plan": ("建仓计划位（build_plan 同口径）：user_trade_plans 活跃计划优先，"
                        "其次 t_plans 最新 feasible；买点=支撑 / 目标=阻力 / "
                        "止损=支撑−0.5×ATR。与日内提醒线（昨收/近5日低）不是一套，"
                        "不要拿昨收当建仓阻力"),
           }}
    _STATUS_CACHE.update({"ts": _now, "key": d, "data": res})
    return res


# ────────── 实时快照（★ 2026-11-29：价格做到 3 秒级，与分时解耦）──────────
# 【用户问】"腾讯的接口做不到类似同花顺官方的秒级吗？一分钟更新一次吗？"
# 【实测】腾讯 `qt.gtimg.cn` 的 `[30]` 字段 = `20261127161500`（**精确到秒**），
#   本身就是 Level-1 三秒一刷 ⇒ **不是腾讯慢，是我们自己降频了**：
#     · 分时接口单只 ⇒ 20 只 × 1 请求/10s = **2.0 请求/秒**
#     · 快照接口可拼 ~100 只 ⇒ 20 只只需 **1 请求/3s = 0.33 请求/秒**
#   ⇒ 价格走快照批量（3 秒），分时图降到 30s 只画线（分钟粒度，刷快也没新点）。
# 【为什么之前没这么做】盯盘卡的价格原本搭在 `scan_once` 的 snapshots 上，
#   而它是**信号判定**（要查关键位 = 远程库往返），只能 60 秒一次；
#   把"取价"从"判信号"里拆出来，才可能 3 秒。
# 【⚠️ 3 秒 TTL 必须多用户共享】否则 10 个人同时开页面 ⇒ 10×0.33 = 3.3 请求/秒，
#   等于拿服务器 IP 去撞 WAF（本项目吃过 501 的亏）。缓存后用户数与上游请求解耦。
_QUOTE_TTL = 3.0
_QUOTE_CACHE = {"ts": 0.0, "key": "", "data": {}}


def _cached_targets() -> List[Dict]:
    """盯盘清单缓存（★ 2026-12-13：**含候选池** —— 前端价格轮询要覆盖两套清单）。"""
    now = time.time()
    got = _TARGET_CACHE.get("data") or []
    if got and (now - float(_TARGET_CACHE.get("ts") or 0) < _TARGET_TTL):
        return got
    t = list_targets()
    seen = {str(x.get("code")) for x in t}
    try:
        t = t + [r for r in rotation_targets() if str(r.get("code")) not in seen]
    except Exception as e:
        print(f"[watch-radar] rotation merge for quotes failed: {str(e)[:60]}")
    try:
        seen2 = {str(x.get("code")) for x in t}
        t = t + [r for r in news_targets() if str(r.get("code")) not in seen2]
    except Exception as e:
        print(f"[watch-radar] news merge for quotes failed: {str(e)[:60]}")
    # ★★ 2026-12-26：建仓个股也纳入 3 秒报价轮询（首 tab 实时价）
    try:
        seen3 = {str(x.get("code")) for x in t}
        t = t + [b for b in built_targets() if str(b.get("code")) not in seen3]
    except Exception as e:
        print(f"[watch-radar] built merge for quotes failed: {str(e)[:60]}")
    _TARGET_CACHE.update({"ts": now, "data": t})
    return t


def quotes(codes: List[str] = None) -> Dict:
    """盯盘清单**实时快照**（1 个 HTTP 请求，3 秒共享缓存）。

    与 `scan_once` 的分工：
      · `quotes()`  —— 只取价（无 SQL、无信号判定），3 秒级，供价格行/五档
      · `scan_once` —— 判突破/跌破/压单（要关键位，必须查库），60 秒级
    返回 `{code: {...}}`；字段与 `scan_once` 的 snapshots 同构（前端直接 merge），
    但**不含 resistance/support**（静态关键位在前端 `status.targets` 里，保留原值）。
    """
    # ★ 2026-12-13：上限 = 手动∪持仓 + 候选池（两套名额独立，不能被 MAX_CODES 截断）
    # ★★ 2026-12-26：再加建仓个股通道 BUILT_MAX
    _cap = MAX_CODES + ROTATION_MAX + BUILT_MAX
    cs = [str(c) for c in (codes or []) if str(c)][:_cap]
    if not cs:
        cs = [str(t.get("code")) for t in _cached_targets()][:_cap]
    if not cs:
        return {"ok": True, "n": 0, "quotes": {}, "note": "盯盘清单为空"}

    key = ",".join(cs)
    now = time.time()
    if (now - float(_QUOTE_CACHE.get("ts") or 0) < _QUOTE_TTL
            and _QUOTE_CACHE.get("key") == key):
        return {"ok": True, "n": len(cs), "quotes": _QUOTE_CACHE["data"],
                "cached": True, "ttl": _QUOTE_TTL}

    from app import tencent
    depth = tencent.get_depth_batch(cs)
    if not depth:
        return {"ok": False, "n": len(cs), "quotes": {},
                "error": "行情获取失败（上游空响应）"}

    # ★ 搭车密集采样涨速：3 秒一个点 ⇒ speed_1min 才算得出来。
    #   原来全市场刷新 ~120s 一个点，`speed_1min` 恒为 None（tencent.py 明写）。
    try:
        tencent._record_speed(
            {c: {"price": (q or {}).get("price")} for c, q in depth.items()},
            min_gap=3, max_points=120)
    except Exception as e:
        print(f"[watch-radar] speed sample failed: {str(e)[:60]}")   # ASCII（铁律⑥）

    elapsed = _elapsed_trading_min()
    out: Dict[str, Dict] = {}
    for c in cs:
        q = depth.get(c) or {}
        price = q.get("price") or 0
        if price <= 0:
            continue
        prev = q.get("prev_close") or 0
        out[c] = {
            "code": c, "name": q.get("name") or "",
            "price": price, "prev_close": prev,
            "chg_pct": round((price / prev - 1) * 100, 2) if prev else None,
            "high": q.get("high"), "low": q.get("low"),
            "open": q.get("open"),
            "avg_price": q.get("avg_price"),
            "limit_up": q.get("limit_up"), "limit_down": q.get("limit_down"),
            "bid_diff": q.get("bid_diff"),
            "volume": q.get("volume"), "amount": q.get("amount"),
            # ★ 量比/换手也随快照下发（3 秒级），分时降到 30s 后这两项不再变慢
            "volume_ratio": q.get("volume_ratio"),
            "turnover_rate": q.get("turnover_rate"),
            "asks": q.get("asks") or [], "bids": q.get("bids") or [],
            "wall_thr": round(_wall_threshold(q.get("volume"), elapsed), 0),
            # 行情时间戳（腾讯 `[30]`，精确到秒）——前端可显示"数据本身几点几秒"
            "qt_ts": q.get("ts") or "",
        }
    _QUOTE_CACHE.update({"ts": now, "key": key, "data": out})
    return {"ok": True, "n": len(out), "quotes": out, "ttl": _QUOTE_TTL,
            "note": "仅取价（不判信号）；突破/压单见 /watch-radar/scan"}


# ────────────────── LLM 盘面解析（★ 2026-11-29，按需触发，不走自动循环） ──────────────────
#  用户："同时加上llm解析功能" —— 盯盘卡上点一次调一次，一次一只；低资源约束不破。
#  数据底座全部现成：盘口（1 请求）+ 分时（1 请求）+ 盯盘关键位 + 做T预案 + 当日信号，
#  拼成紧凑 JSON 喂给 flash.llm.call_llm（免费站→主力站 链路 + 日调用上限全继承）。
_LLM_REVIEW_SYSTEM = (
    "你是中国A股盘面的客观解说员。根据用户给出的【当日客观数据】输出一段不超过250字的盘面解析，"
    "短句、分四段（**每段一行，段与段之间不留空行**）、段首用【盘面】【关键位】【做T】【风险】标注："
    "【盘面】现价相对昨收/VWAP 的位置与量能特征（量比/换手/前30分钟量能占比）；"
    # ★ 2026-12-01 修：原第 2 段写"…与做T预案支撑/阻力的得失"，第 3 段又要求
    #   "没有预案就写「无做T预案，仅盯盘口径」" ⇒ AI 在【关键位】末尾说一遍、
    #   又在【做T】整段说一遍，用户看到同一句话出现两次。
    #   ⇒ 【关键位】**只管盯盘口径**，做T 的事全部归【做T】，各说各的。
    "【关键位】只说盯盘阻力/支撑（口径=昨收、近5日低）的得失，**不要在这里提做T预案**；"
    "【做T】若数据里有 t_plan：说价格相对 T支撑/T阻力 的触发情况与剩余空间；"
    "没有 t_plan 就只写「无做T预案，仅盯盘口径」这一句，不要再解释别的；"
    "【风险】尾盘动量、距涨跌停空间、五档大单等数据可见的客观风险；"
    # ★★ 2026-12-01（用户："AI 盯盘也应该知道当前的政策情况和所处位置"）：
    #   有 policy / holding 就写进去，没有就完全不提（不许编）。
    "若数据里有 policy（当日政策主线）：个股明显属于其中点名板块时，"
    "在【盘面】里点出这层**事实关联**（如「今日政策点名保险，它属其中」），**但绝不许因此说该买**；"
    "若数据里有 holding（持仓成本/股数）：在【风险】里说清**当前盈亏**，"
    "以及「若跌到支撑时盈亏」这类数字（数据里有才写）——"
    "没给 holding 就一个字都不许提持仓/浮盈/亏损/成本。"
    "硬规则：只陈述数据里可见的事实，禁止预测涨跌、禁止给出任何买卖指令或仓位建议；"
    "数字必须原样引用数据里的值，不许自己加减乘除。"
    "结尾固定写一句：⚠️ 观察器输出，非投资建议。"
)


def _minute_stats(code: str) -> Dict:
    """腾讯分时 → 盘面统计（VWAP/高低/尾盘30分钟动量/前30分钟量能占比）。失败返回 {}。

    `intraday_path._fetch` 返回 [HHMM, price, cum_vol(手), cum_amount(元)]，**累计口径**：
      · VWAP = 最后一根 cum_amount / (cum_vol × 100)
      · 前30分钟量能占比 = 第30根的累计量 / 最后一根的累计量
    """
    try:
        from app import intraday_path
        pfx = "sh" if code.startswith(("6", "9")) else ("bj" if code.startswith(("4", "8")) else "sz")
        rows = intraday_path._fetch(pfx + code)
        bars = [r for r in rows if "0930" <= str(r[0]) <= "1500" and r[1] > 0]
        if not bars:
            return {}
        prices = [r[1] for r in bars]
        vols = [r[2] for r in bars]
        amts = [r[3] for r in bars]
        n = len(bars)
        last_vol, last_amt = vols[-1], amts[-1]
        vwap = round(last_amt / (last_vol * 100), 3) if last_vol > 0 else None
        tail_n = min(30, n)
        tail_mom = round((prices[-1] / prices[-tail_n] - 1) * 100, 2) if prices[-tail_n] > 0 else None
        early_vol_pct = round(vols[min(30, n) - 1] / last_vol * 100, 1) if last_vol > 0 else None
        return {"bars": n, "vwap": vwap,
                "high": max(prices), "low": min(prices),
                "tail30m_chg_pct": tail_mom, "early30m_vol_pct": early_vol_pct}
    except Exception as e:
        print(f"[watch-radar] llm_review minute failed: {str(e)[:70]}")
        return {}


def llm_review(code: str, day: str = None) -> Dict:
    """LLM 解析一只盯盘标的的今日盘面（**按需触发**；观察器，非投资建议）。

    任一数据块失败都**降级为缺省**（标 unknown），不因单项缺失让解析整体失败；
    只有 LLM 本身没配置/调用失败才返回 ok=False。
    """
    code = str(code or "").strip()[:6]
    if not code:
        return {"ok": False, "error": "code 必填"}
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]

    from app.flash import llm
    if not llm.llm_configured():
        return {"ok": False, "error": "LLM 未配置（LLM_FREE_* / LLM_API_KEY 均缺失）"}

    # ① 实时盘口（1 请求）
    q = {}
    try:
        from app import tencent
        q = (tencent.get_depth_batch([code]) or {}).get(code) or {}
    except Exception as e:
        print(f"[watch-radar] llm_review depth failed: {str(e)[:70]}")

    # ② 盯盘关键位（库里的当日口径）
    levels = get_levels(code, d) or {}

    # ③ 做T预案（最新一批，可做T参考；没有就 None）
    plan = None
    try:
        from app import t_trade_exec as TX
        plan = TX.load_plan(code, None)
    except Exception as e:
        print(f"[watch-radar] llm_review plan failed: {str(e)[:70]}")

    # ④ 今日已触发信号（盯盘口径落库的）
    try:
        sigs = [dict(r) for r in (db.fetch(
            f"SELECT kind, detail, pushed_at FROM {_T_LOG} WHERE date=%s AND code=%s ORDER BY pushed_at",
            (d, code)) or [])]
    except Exception:
        sigs = []

    # ⑤ 分时统计（1 请求）
    m = _minute_stats(code)

    # ⑥ 持仓（★★ 2026-12-01：用户"AI 盯盘也应该知道…所处位置"）
    #   与 `ai_comment` 同口径：没有持仓就传 None，prompt 里明令此时不许提持仓字眼。
    holding = None
    try:
        from app.portfolio_scope import portfolio_where
        _w, _pp = portfolio_where()
        if _w:
            _row = db.fetch_one(
                f"SELECT shares, cost FROM user_portfolio {_w} AND code=%s",
                tuple(_pp) + (code,))
        else:
            _row = db.fetch_one(
                "SELECT shares, cost FROM user_portfolio WHERE code=%s", (code,))
        _c = float((_row or {}).get("cost") or 0)
        if _c > 0:
            holding = {"cost": round(_c, 2),
                       "shares": float((_row or {}).get("shares") or 0)}
    except Exception as e:
        print(f"[watch-radar] llm_review holding failed: {str(e)[:70]}")   # ASCII

    payload = {
        "date": d, "code": code,
        "name": q.get("name") or "",
        "price": q.get("price"), "prev_close": q.get("prev_close"),
        "high": q.get("high"), "low": q.get("low"),
        "limit_up": q.get("limit_up"), "limit_down": q.get("limit_down"),
        "bid_diff_hand": q.get("bid_diff"),
        # ★ 2026-12-01：`prompt` 让 AI 讲"量比/换手"，但 payload 里一直没有这两项
        #   ⇒ 它每次都老实写"量比未提供，换手未提供"，白占一段字数。
        #   `get_depth_batch` 本来就带（`quotes()` 也在下发），补上即可。
        "volume_ratio": q.get("volume_ratio"),
        "turnover_rate": q.get("turnover_rate"),
        "asks": q.get("asks") or [], "bids": q.get("bids") or [],
        "watch_levels": {"resistance": levels.get("resistance"), "r_src": levels.get("r_src"),
                         "support": levels.get("support"), "s_src": levels.get("s_src")},
        "t_plan": ({k: plan.get(k) for k in ("plan_date", "support", "resistance",
                                             "space_pct", "space_atr_mult", "ratio", "feasible")}
                   if plan else None),
        "today_signals": [{"kind": s.get("kind"), "detail": s.get("detail"),
                           "time": s.get("pushed_at")} for s in sigs],
        "minute": m,
        # ★★ 2026-12-01：与推送用的 `ai_comment` 拉齐三类背景
        #   （大盘 / 政策主线 / 持仓），否则"点开看深度解析"反而比"推送一句话"信息更少。
        "holding": holding,
        "market": _market_context() or None,
        "policy": _policy_context(d) or None,
    }
    user = "【当日客观数据】\n" + json.dumps(payload, ensure_ascii=False, default=str)
    text = llm.call_llm(_LLM_REVIEW_SYSTEM, user, temperature=0.3)
    if not text:
        return {"ok": False, "error": f"LLM 调用失败：{llm.last_llm_error() or '空响应'}"}
    return {"ok": True, "code": code, "date": d, "text": text}


def extras(codes) -> Dict:
    """盯盘卡「情报行」批量数据：消息面（新闻+情绪）+ 主力行为状态（★ 2026-11-29）。

    纯读、逐块降级：主力/新闻哪块挂了就缺哪块，不影响其余。
    · 主力行为：`mainforce_state.load_latest_for_pack`（日批表 + 30min 进程缓存，
      一次批量 SQL）—— 阶段/信号/5日净流入/连续净流入/获利盘/筹码集中度。
    · 消息面：`eastmoney_news.get_stock_news`（东财搜索+快讯双源，300s/只缓存）
      + `news_sentiment.score_stock_news` 情绪汇总（分/等级/逐条明细）。
    """
    cs = [str(c).strip()[:6] for c in (codes or []) if str(c).strip()]
    # ★★ 2026-12-26：首 tab 建仓个股 + 候选池名额独立 ⇒ extras 上限放宽，
    #   否则建仓个股拿不到情报行/做T预案/已发生买卖点位
    cs = list(dict.fromkeys(cs))[:MAX_CODES + BUILT_MAX + ROTATION_MAX + NEWS_MAX + PATTERN_MAX]
    if not cs:
        return {"ok": True, "extras": {}}
    out: Dict[str, Dict] = {c: {} for c in cs}

    # ④ 已发生的买卖/做T点位（★★ 2026-12-26 用户："分时图加多一个该股的已经发生的
    #   买卖做t点位标识"）—— 复用 t_trade_exec.timeline 唯一口径，纯读、失败静默。
    tp_map = built_trade_points(cs)
    for c, pts in tp_map.items():
        out[c]["trade_points"] = pts

    # ① 主力行为
    try:
        from app.mainforce.state import load_latest_for_pack
        mf_map = load_latest_for_pack(cs) or {}
        for c, mf in mf_map.items():
            if not mf:
                continue
            chip = mf.get("chip") or {}
            out[c]["mainforce"] = {
                "date": mf.get("date"),
                "phase_cn": mf.get("phase_cn"),
                "signal_cn": mf.get("signal_cn"),
                "mult": mf.get("mult"),
                "flow5_amt_yuan": mf.get("flow5_amt_yuan"),
                # 占额口径：Σ(每日净流入÷当日成交额×100) 的 5 日累加（ScoreRank「5日主力净流入」同源）
                "flow5_amt": mf.get("flow5_amt"),
                "flow_consec_cn": mf.get("flow_consec_cn"),
                "winner_ratio": mf.get("winner_ratio"),
                "price_pos": mf.get("price_pos"),
                "cost_bias": chip.get("cost_bias"),
                "concentration": chip.get("concentration"),
            }
    except Exception as e:
        print(f"[watch-radar] extras mainforce failed: {str(e)[:70]}")

    # ② 消息面（每只一次东财查询，模块内 300s 缓存；首次冷调用每只约 1~2s）
    from app.eastmoney_news import get_stock_news
    from app.news_sentiment import score_stock_news
    for c in cs:
        try:
            items = get_stock_news(c, limit=8) or []
            agg = score_stock_news(items)
            out[c]["news"] = {
                "count": len(items),
                "score": agg.get("score"),
                "level_text": agg.get("level_text"),
                # 明细已按时间倒序、只留有情绪倾向的（中性条目占版面没意义）
                "items": (agg.get("items") or [])[:6],
            }
        except Exception as e:
            print(f"[watch-radar] extras news {c} failed: {str(e)[:70]}")

    # ③ 做T预案（★ 2026-11-29 用户："/t-trade/plans?limit=500 请求比较慢，盯盘就几只，
    #    做个新接口查询会不会更好" —— 并进 extras 只查这几只：一条 DISTINCT ON SQL，
    #    代替全市场 500 行预案 + 每行补量能/资金检查的慢请求。预案表只存 feasible。）
    try:
        plan_rows = db.fetch("""
            SELECT DISTINCT ON (code) code, plan_date, support, resistance,
                   space_pct, space_atr_mult, ratio
            FROM t_plans WHERE code = ANY(%s) AND feasible = 1
            ORDER BY code, plan_date DESC
        """, (cs,)) or []
        for r in plan_rows:
            out[str(r["code"])]["t_plan"] = dict(r)
    except Exception as e:
        print(f"[watch-radar] extras t_plan failed: {str(e)[:70]}")
    return {"ok": True, "extras": out}
