# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】做T 的**执行层**：预案落库、成对成交记账、当日汇总
================================================================================
【与 `t_trade.py` 的分工】
  · `t_trade.py`  = **纯计算**（ATR / 支撑阻力 / 方向选择 / 股数 / 触发判断），零 IO、可单测；
  · 本文件        = **有 IO**（建表、读写、记账），不掺业务公式。

【★ 为什么单独建 `t_trades` 而不是复用 `paper_positions`】
  用户（2026-11-15）："两者都要（既推送也记模拟盘）"。
  但 `paper_trading` 是**按日**的"信号→持仓→止盈止损"框架，
  而做T 是**同一标的一天内两次反向操作**：
    · 塞进 `paper_positions` 会与底仓混在一起，**算不出这一笔T 的独立盈亏**；
    · 它的 `auto_ingest_signals` 也按"一条信号一个持仓"建模，做T 是"一笔配对"。
  ⇒ 独立表，一次T = 一行（open_* 先手 + close_* 后手），与底仓完全隔离。

【盈亏方向（容易写反，注意）】
  · `long_t`（正T，先买后卖）：`pnl = (close_price - open_price) × shares`
  · `short_t`（反T，先卖后买）：`pnl = (open_price - close_price) × shares`
================================================================================
"""
import json
import os
import re
from typing import Dict, List, Optional

from app.database import db
from app.flash import rules as flash_rules

# ★ 2026-11-19（用户："池子系统通过挑选自动加入池"）：自动选池的数量上限。
#   【为什么是 15】池子会进 `watch_codes` ⇒ 盘中每 60s 被扫一遍（读内存，成本低），
#     但**推送**是按"触发"出的：池子越大越容易一天好几次提醒。
#     15 只 ≈ 一天 1~3 条，是可接受的噪音水平。
POOL_AUTO_TOP = int(os.environ.get("T_POOL_TOP") or 15)

# ★★ 2026-11-19：**流动性下限**（估算日成交额，单位「亿」）。
#   【为什么必须有这条】`t_plans` 里没有成交额字段，原先选池只看"空间×仓位"
#     ⇒ 实测把 603229 奥翔药业（期望 1.35%，排第一）选了进来，
#       但它当天**估算成交只有 0.22 亿**；同时入选的还有新黄浦 0.19 亿、
#       国旅联合 0.23 亿 —— 这类票盘口薄，
#       支撑/阻力容易被单笔打穿 ⇒ **触发信号本身不可信**，不只是滑点问题。
#   【0.5 亿怎么来的】当日 2818 只有量能数据的票，估算成交额
#     p25=0.73 亿 / 中位 1.52 亿；取 0.5 亿约等于排除最冷的 14%，
#     既剔掉"没人交易"的，又不会把中小盘正常票（0.6~1 亿）误杀。
#   【口径】成交额由 `流通市值(亿) × 换手率(%) ÷ 100` 估算 ——
#     `stock_facts_wide` 没有直接给 amount，但这两个字段齐备且同源。
#   【缺失怎么办】**放行**（缺失 ≠ 不满足），但 note 里标"流动性未知"，
#     否则新股/停牌票会因为"查不到"被静默排除，而这正是最难发现的一类错误。
POOL_MIN_AMOUNT_YI = float(os.environ.get("T_POOL_MIN_AMOUNT_YI") or 0.5)

_T_PLAN_TABLE = "t_plans"
_T_TRADE_TABLE = "t_trades"
_T_POOL_TABLE = "t_watchlist"
# ★ 2026-11-16（用户："价格到位，系统自动处理"）：做T **模拟底仓**
#   【为什么必须单独一张表】系统没有券商接口，自动建仓**不可能真实成交**；
#     而 `user_portfolio` 是用户手工维护的真实持仓（且无 source 列可区分），
#     自动写入会让人误以为真的买了 ⇒ 只能建在独立的模拟层。
_T_SIM_TABLE = "t_sim_positions"
# ★★ 2026-12-26（用户：「刷新掉，但是做个影子榜，而且我能在页面上看到」）：
#   底仓建议「新旧对照影子榜」——刷新 user_trade_plans.expected 前把旧文案/旧股数
#   快照落库，页面才能看到「旧建议(300 股) vs 新建议(≥5000 元口径)」。
#   ⚠️ 只记录"刷新动作"；历史 t_sim_positions / t_trades **一律不改**，
#      "历史按新口径重算" 在 `shadow_board()` 里只读实时算。
_T_SHADOW_TABLE = "t_base_shadow"
# ★★ 2026-12-26（用户：「或者你加一个按钮…盘前大利空主观上会禁止买入，
#   你同时保留我的动作和现在的交易逻辑，作为对照」）：
#   · `t_manual_gate`：按日「今日禁止买入」手动闸（block_buy=1 ⇒ 当日暂停自动建模拟底仓 + 做T开新）
#   · `t_manual_shadow`：被闸拦下的「建仓计划自动建模拟底仓」按**系统原逻辑**记的对照影子仓
#     （同价/同股数/同计划；之后该计划的 target/stop 触发会把它照常平掉）
#     ⇒ 事后可对比「我的动作（没买） vs 系统原逻辑（本会买）」。
_T_MANUAL_GATE_TABLE = "t_manual_gate"
_T_MANUAL_SHADOW_TABLE = "t_manual_shadow"
_ready = False


def _now() -> str:
    return flash_rules.beijing_now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return flash_rules.beijing_now().strftime("%Y-%m-%d")


def _date_bj(ts) -> str:
    """把 `created_at`（可能带 UTC 时区）转成北京日期 YYYY-MM-DD；解析失败回退前 10 位。"""
    s = str(ts or "").strip()
    if not s:
        return ""
    try:
        import datetime as _dt
        raw = s.replace("T", " ").replace("Z", "+00:00")
        dt = _dt.datetime.fromisoformat(raw)
        if dt.tzinfo is not None:
            dt = dt.astimezone(_dt.timezone(_dt.timedelta(hours=8)))
        return dt.strftime("%Y-%m-%d")
    except Exception as e:
        print(f"[t-trade] _date_bj parse failed ({s[:24]}): {str(e)[:50]}")
        return s[:10]


def _latest_bar_day() -> str:
    """`backtest_prices` 里最新的交易日（= 数据包中最新的那天）。

    ★★★ 2026-12-05（用户："修 t_plans 重复落库"）：
      **根因不是重复落库，是"计划日期"与"数据日期"脱钩。**
      `scan_market` 原来用 `plan_date = _today()`，但日批 20:43 跑时数据包
      常常还没更新到当天 ⇒ 用**前一天的 K 线**算，却存成**今天**的日期。
      次日数据到位再跑一次 ⇒ 存成**明天**的日期。两份内容完全相同
      （实测 `support+resistance+price_ref` 全同的有 **1853 组**），
      回测时被当成两次独立机会 ⇒ **样本量虚高约 1.7 倍**。
      周末跑更明显：实测 **2026-11-15（周日）落了 368 条**。

      ⇒ 改用"数据里最新那天"作为 `plan_date`：
        · 数据没更新 ⇒ 落到上一个交易日 ⇒ 靠主键 `code|plan_date` **覆盖**同一行
        · 周末跑 ⇒ 自然落到周五 ⇒ 与周五的计划覆盖，不会新增周日行
        · 数据已更新 ⇒ 就是当天，与原来行为一致
      ⚠️ 主键 `id = "{code}|{plan_date}"` 和唯一索引 `uq_t_plan_code_day`
        都已存在（`ensure_tables`），**幂等性本来就有，缺的只是正确的日期**。
    """
    try:
        r = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices")
        v = str((r or {}).get("d") or "")[:10]
        if v:
            return v
    except Exception as e:
        print(f"[t-trade] latest_bar_day failed（回退到今天）: {str(e)[:60]}")
    return _today()


def ensure_tables() -> None:
    """幂等建表（新部署走 schema.sql，老库自动补）。"""
    global _ready
    if _ready:
        return
    try:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_PLAN_TABLE} (
                id TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                plan_date TEXT NOT NULL,
                price_ref REAL,
                support REAL, support_type TEXT,
                resistance REAL, resistance_type TEXT,
                atr REAL, atr_pct REAL,
                space_pct REAL, space_atr_mult REAL,
                ratio REAL,
                feasible INTEGER DEFAULT 0,
                reason TEXT DEFAULT '',
                candidates_json TEXT,
                created_at TEXT, updated_at TEXT
            )""")
        # 同一只票同一天只保留一份预案（收盘后重算覆盖，盘中不得重算防位漂移）
        db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_t_plan_code_day "
                   f"ON {_T_PLAN_TABLE} (code, plan_date)")
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_TRADE_TABLE} (
                id TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                name TEXT DEFAULT '',
                trade_date TEXT NOT NULL,
                direction TEXT NOT NULL,
                open_price REAL NOT NULL,
                open_shares INTEGER NOT NULL,
                open_time TEXT,
                close_price REAL,
                close_time TEXT,
                pnl REAL,
                pnl_pct REAL,
                fee REAL,
                pnl_net REAL,
                status TEXT DEFAULT 'open',
                ratio REAL,
                note TEXT DEFAULT '',
                created_at TEXT, updated_at TEXT
            )""")
        # ★ 2026-11-24（用户："把成本模型加进 t_trades 的盈亏计算"）：
        #   `pnl` 是**毛利**（口径不变，历史行仍可比）；新增 `fee` / `pnl_net`。
        #   ⚠️ `CREATE TABLE IF NOT EXISTS` **不会**给已存在的表加列 ⇒ 老库必须补 ALTER。
        for _c in ("fee", "pnl_net"):
            try:
                if db.is_postgres:
                    db.execute(f"ALTER TABLE {_T_TRADE_TABLE} "
                               f"ADD COLUMN IF NOT EXISTS {_c} REAL")
                else:
                    _cols = [x.get("name") for x in
                             (db.fetch("PRAGMA table_info(%s)" % _T_TRADE_TABLE) or [])]
                    if _c not in _cols:
                        db.execute(f"ALTER TABLE {_T_TRADE_TABLE} ADD COLUMN {_c} REAL")
            except Exception as e:
                print(f"[t-trade] add column {_c} failed: {str(e)[:60]}")
        db.execute(f"CREATE INDEX IF NOT EXISTS idx_t_trade_date "
                   f"ON {_T_TRADE_TABLE} (trade_date, status)")
        # ★ 2026-11-15：**做T 独立池**。
        #   【为什么不用 `user_watchlist`】
        #     用户自选只有 4 只（精心挑的），把 19 只做T 候选塞进去会变成 23 只
        #     ⇒ **污染自选页**，而且自选是"我想盯着看的票"，与"今天能做T 的票"
        #     是两个语义，混在一起后两边都变糊。
        #   ⇒ 独立表，做T 的关注范围 = 自选 + 持仓 + 本表。
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_POOL_TABLE} (
                code TEXT PRIMARY KEY,
                name TEXT DEFAULT '',
                note TEXT DEFAULT '',
                added_at TEXT
            )""")
        # ★★ 2026-11-19（用户："池子系统通过挑选自动加入池"）：**来源列**。
        #   【为什么必须有】自动选池每次都会"替换自己挑的那批"，
        #     若不区分来源，就会把**用户手动加的票一起清掉** ——
        #     用户挑的票被系统删掉，是最不能接受的一类交互事故。
        #   取值：`auto`（系统挑选，每日可替换）/ `manual`（用户手动，永不自动删）
        #   ⚠️ 老库升级：默认 `manual` —— 历史行都是用户/我手工加的，归 manual 才对。
        try:
            db.execute(f"ALTER TABLE {_T_POOL_TABLE} "
                       f"ADD COLUMN source TEXT DEFAULT 'manual'")
        except Exception as e:
            # 列已存在 = 幂等升级的正常路径；但吞异常必须可见（GUARDRAILS #11）
            if "duplicate column" not in str(e).lower():
                print(f"[t-trade] add source column failed: {str(e)[:90]}")
        # ★ 2026-11-16：做T 模拟底仓（"价格到位自动处理"的落点）
        #   `status`: holding（持有）/ closed（已平）
        #   `plan_id`: 来自哪条建仓计划（便于回溯，NULL 表示手工建）
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_SIM_TABLE} (
                code TEXT PRIMARY KEY,
                name TEXT DEFAULT '',
                shares INTEGER NOT NULL DEFAULT 0,
                cost REAL DEFAULT 0,
                open_price REAL DEFAULT 0,
                open_date TEXT,
                plan_id TEXT DEFAULT '',
                status TEXT DEFAULT 'holding',
                note TEXT DEFAULT '',
                created_at TEXT, updated_at TEXT
            )""")
        db.execute(f"CREATE INDEX IF NOT EXISTS idx_t_sim_status "
                   f"ON {_T_SIM_TABLE} (status, open_date)")
        # ★★ 2026-11-18（用户："自动用模拟仓模拟"）：**平仓记账字段**。
        #   老表只有开仓信息（cost/open_price/status），平仓只能把 status 改成 closed，
        #   **赚了多少完全没记** ⇒ 界面仍只是"达目标✓"这种纸面状态，
        #   无法回答"模拟仓到底盈利多少"。补列走幂等 ALTER（老库自动升级）。
        # ★★★ 2026-12-05（用户："需要实现模拟持仓与做T记录的展示，整体呈现为线性时间流程，
        #   每笔成交需标注具体时和分"）：
        #   `updated_at` **不能当平仓时刻** —— 任何一次 UPDATE（含 12-05 那次 T+1 回滚）
        #   都会改写它，实测有记录显示成 `2026-12-05 07:44`（回滚时刻），而真实平仓是 12-03。
        #   ⇒ 新增 `closed_at`（真正的平仓时刻，精确到秒），供时间线排序用。
        #   `created_at` 已经是建仓时刻（`_now()` = "YYYY-MM-DD HH:MM:SS"），可直接用。
        for _col in ("close_price REAL", "close_date TEXT", "close_reason TEXT",
                     "pnl REAL", "pnl_pct REAL", "closed_at TEXT"):
            try:
                db.execute(f"ALTER TABLE {_T_SIM_TABLE} ADD COLUMN {_col}")
            except Exception as e:
                # 列已存在 = 幂等升级的正常路径；但吞异常必须可见（GUARDRAILS #11）
                if "duplicate column" not in str(e).lower():
                    print(f"[t-trade] add column {_col} failed: {str(e)[:90]}")
        # 历史回填：`closed_at` 用 `updated_at` 近似（那一批平仓发生在有本列之前）。
        #   ⚠️ 只处理 `closed_at IS NULL`，幂等；带时区后缀的旧值原样保留（排序时字符串比较
        #   可能退化为按日期前缀，量很小不影响）。
        try:
            db.execute(f"UPDATE {_T_SIM_TABLE} SET closed_at = updated_at "
                       f"WHERE status='closed' AND closed_at IS NULL "
                       f"AND updated_at IS NOT NULL")
        except Exception as e:
            print(f"[t-trade] backfill closed_at failed: {str(e)[:90]}")
        # ★★ 2026-12-26：底仓建议新旧对照影子表（`refresh_tbuild_plan_expected` 写入）
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_SHADOW_TABLE} (
                id TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                name TEXT DEFAULT '',
                plan_status TEXT DEFAULT '',
                buy_price REAL,
                ratio REAL,
                old_shares INTEGER,
                old_amount REAL,
                new_shares INTEGER,
                new_amount REAL,
                old_expected TEXT,
                new_expected TEXT,
                refreshed_at TEXT
            )""")
        # ★★ 2026-12-26：手动「今日禁止买入」按日闸 + 对照影子（见文件顶常量说明）
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_MANUAL_GATE_TABLE} (
                date TEXT PRIMARY KEY,
                block_buy INTEGER DEFAULT 0,
                note TEXT DEFAULT '',
                created_at TEXT, updated_at TEXT
            )""")
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_MANUAL_SHADOW_TABLE} (
                id TEXT PRIMARY KEY,
                gate_date TEXT,
                code TEXT NOT NULL,
                name TEXT DEFAULT '',
                plan_id TEXT DEFAULT '',
                plan_type TEXT DEFAULT '',
                open_price REAL DEFAULT 0,
                shares INTEGER DEFAULT 0,
                ratio REAL,
                buy_price REAL,
                stop_loss REAL,
                target REAL,
                open_date TEXT,
                status TEXT DEFAULT 'holding',
                close_price REAL,
                close_date TEXT,
                close_reason TEXT,
                pnl REAL,
                pnl_pct REAL,
                note TEXT DEFAULT '',
                created_at TEXT, updated_at TEXT, closed_at TEXT
            )""")
        # ★★ 2026-12-27（P1 护栏留档）：区分影子来源 manual（手动禁止买入）/ guard（组合风控护栏）
        try:
            if db.is_postgres:
                db.execute(f"ALTER TABLE {_T_MANUAL_SHADOW_TABLE} "
                           f"ADD COLUMN IF NOT EXISTS block_source TEXT DEFAULT 'manual'")
            else:
                _cols = [x.get("name") for x in
                         (db.fetch(f"PRAGMA table_info({_T_MANUAL_SHADOW_TABLE})") or [])]
                if "block_source" not in _cols:
                    db.execute(f"ALTER TABLE {_T_MANUAL_SHADOW_TABLE} "
                               f"ADD COLUMN block_source TEXT DEFAULT 'manual'")
        except Exception as e:
            if "duplicate column" not in str(e).lower():
                print(f"[t-trade] add block_source failed: {str(e)[:70]}")
        db.execute(f"CREATE INDEX IF NOT EXISTS idx_t_mshadow_plan "
                   f"ON {_T_MANUAL_SHADOW_TABLE} (plan_id, status)")
        _ready = True
    except Exception as e:
        # 吞异常必须可见（GUARDRAILS #11）
        print(f"[t-trade] ensure_tables failed: {str(e)[:90]}")


# ══════════════════════════════════════════════════════════════════════════
#  预案
# ══════════════════════════════════════════════════════════════════════════

def save_plan(plan: Dict, day: str = None) -> bool:
    """保存预案（按 `code + plan_date` 幂等覆盖）。

    ⚠️ **只应在收盘后调用**（用当日收盘重算次日预案）。盘中重算会让支撑/阻力漂移，
       触发判断就失去意义 —— 这是 `key_level_watch` 已验证的同款纪律。
    """
    ensure_tables()
    d = day or _today()
    code = str(plan.get("code") or "").strip()
    if not code:
        return False
    pid = f"{code}|{d}"
    try:
        db.upsert(_T_PLAN_TABLE, {
            "id": pid, "code": code, "name": plan.get("name") or code,
            "plan_date": d, "price_ref": plan.get("price"),
            "support": plan.get("support"), "support_type": plan.get("support_type"),
            "resistance": plan.get("resistance"),
            "resistance_type": plan.get("resistance_type"),
            "atr": plan.get("atr"), "atr_pct": plan.get("atr_pct"),
            "space_pct": plan.get("space_pct"),
            "space_atr_mult": plan.get("space_atr_mult"),
            "ratio": plan.get("ratio"),
            "feasible": 1 if plan.get("feasible") else 0,
            "reason": plan.get("reason") or "",
            # ★ 2026-12-20 第一档精简：candidates_json 全项目无消费方（只写不读），
            #   历史占 ~1.94MB/7077 行；不再写入调试快照，列保留兼容，历史值一次性置 NULL。
            "candidates_json": None,
            "created_at": _now(), "updated_at": _now(),
        }, conflict_columns=["id"])
        return True
    except Exception as e:
        print(f"[t-trade] save_plan {code} failed: {str(e)[:80]}")
        return False


# ★★ 2026-11-20（Supabase egress 治理）：读预案时**排除 `candidates_json`**。
#   该列平均 **276 字节/行**，而 `/api/t-trade/plans` 一天被调 374 次、
#   每次约 160 行 ⇒ 约 **16MB/天**纯浪费。
#   全项目搜索确认：`candidates_json` **只写不读**（仅 `save_plan` 写入，
#   没有任何消费方），它是 `build_plan` 的候选位调试快照。
#   ⚠️ 将来给 `t_plans` 加列后，**要同步加进这个清单** —— 否则读出来是 None
#     且不会报错（这正是"用 SELECT * 省事"的代价，必须留注释）。
_PLAN_SELECT_COLS = (
    "id, code, name, plan_date, price_ref, "
    "support, support_type, resistance, resistance_type, "
    "atr, atr_pct, space_pct, space_atr_mult, ratio, "
    "feasible, reason, created_at, updated_at"
)


def load_plan(code: str, day: str = None) -> Optional[Dict]:
    """读某只票某日的预案（默认今天）。没有返回 None。"""
    ensure_tables()
    row = db.fetch_one(
        f"SELECT {_PLAN_SELECT_COLS} FROM {_T_PLAN_TABLE} "
        f"WHERE code=%s AND plan_date=%s",
        (str(code), day or _today()))
    return dict(row) if row else None


def plan_for_trading(code: str, day: str = None) -> Optional[Dict]:
    """取**当日可用**的预案：优先今天，其次最近一份（盘前还没重算时的兜底）。

    ⚠️ 兜底到"最近一份"是有意的：预案在收盘后生成，次日盘前必然还没有"今天"的行；
      若只认 `plan_date=今天`，盘中永远拿不到预案 ⇒ 功能等于不存在。
      但返回里带 `plan_date`，调用方/界面**必须显示它是哪天的**，不能假装是今天算的。
    """
    ensure_tables()
    d = day or _today()
    row = load_plan(code, d)
    if row:
        return row
    row = db.fetch_one(
        f"SELECT {_PLAN_SELECT_COLS} FROM {_T_PLAN_TABLE} WHERE code=%s "
        f"ORDER BY plan_date DESC LIMIT 1", (str(code),))
    return dict(row) if row else None


# ★★ 2026-11-22（用户："做T 看板 · 预案加载失败，跟超时有关"）：
#   实测老库上 list_plans 一次 8~16s，而它一天被读几十次
#   （daily_summary 内部 1 次 + /plans 1 次 + scheduler 触发循环 60s 一次）。
#   预案是**盘后批量算好写库、盘中只读**的数据，一天只变 1 次 ⇒ 60s 进程内缓存足够。
#   缓存命中率高（前端看板 + 触发循环共用），且不牺牲触发时效：
#   `t_trade_loop` 用的是自己那份 60s 循环，预案若被手动重扫，最多 60s 后生效。
#   ⚠️ 必须按 (day, feasible_only) 分键；返回**副本**，防调用方 sort/改字段污染缓存。
_PLANS_CACHE = {"key": None, "ts": 0.0, "rows": None}
_PLANS_TTL = 60.0


def list_plans(day: str = None, feasible_only: bool = False) -> List[Dict]:
    """某日的预案清单；**当天没有则回退到最近一批**（盘前场景）。

    ⚠️ 回退是有意的：预案在**收盘后**生成，次日盘前还没有"今天"的行。
      若只认 `plan_date=今天`，界面上班时间永远是空的。
      但返回里保留 `plan_date`，**界面必须显示它是哪天的**（不能假装今天算的）。
    """
    import time as _t

    d = day or _today()
    key = (str(d), bool(feasible_only))
    now = _t.time()
    if (_PLANS_CACHE["key"] == key and _PLANS_CACHE["rows"] is not None
            and now - _PLANS_CACHE["ts"] < _PLANS_TTL):
        return [dict(r) for r in _PLANS_CACHE["rows"]]

    ensure_tables()
    cond = " AND feasible=1" if feasible_only else ""
    rows = db.fetch(
        f"SELECT {_PLAN_SELECT_COLS} FROM {_T_PLAN_TABLE} "
        f"WHERE plan_date=%s{cond} ORDER BY code", (d,)) or []
    if not rows:
        last = db.fetch_one(
            f"SELECT MAX(plan_date) AS d FROM {_T_PLAN_TABLE} WHERE 1=1{cond}") or {}
        d2 = last.get("d")
        if d2 and str(d2) != d:
            rows = db.fetch(
                f"SELECT {_PLAN_SELECT_COLS} FROM {_T_PLAN_TABLE} "
                f"WHERE plan_date=%s{cond} ORDER BY code", (d2,)) or []
    out = [dict(r) for r in rows]
    _PLANS_CACHE.update({"key": key, "ts": now, "rows": out})
    return [dict(r) for r in out]


def _load_bars_batch(codes: List[str], per_code: int = 120) -> Dict[str, List[Dict]]:
    """批量取日线（**必须在一条 SQL 里取多只**，否则 1000 只 × 1 次查询要 160 秒）。

    ⚠️ `backtest_prices` 里个股是**裸 6 位码**（指数才带 `sh/sz` 前缀）。

    ★★ 2026-11-20（Supabase egress 治理，实测最大单项占日流量 43%）：
      **原实现把每只票的全部历史都传回来**（表内 630699 行 / 1103 只 ≈ 每只 572 根），
      然后在 Python 里 `bs[-per_code:]` 只留最后 120 根
      ⇒ **白传 4.8 倍数据**（200 只 × 572 = 114400 行，实际只用 24000 行）。
      改成窗口函数在**库内**截断后只返回需要的根数（-79% 行数）。
      · 语义完全等价：`ORDER BY date DESC` 取前 N，再外层 `ORDER BY code, date` 升序，
        与"全量取回后按 date 升序切片尾部"结果一致；
      · 走 `uq_backtest_prices_code_date (code, date)` 唯一索引，不需要额外索引；
      · Python 里的 `bs[-per_code:]` 保留作双保险（老库若走 SQLite 分支同样安全）。
    """
    out: Dict[str, List[Dict]] = {}
    if not codes:
        return out
    placeholders = ",".join(["%s"] * len(codes))
    rows = db.fetch(
        f"SELECT code, date, high, low, close FROM ("
        f"  SELECT code, date, high, low, close, "
        f"         ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC) AS rn "
        f"  FROM backtest_prices WHERE code IN ({placeholders})"
        f") t WHERE rn <= %s ORDER BY code, date",
        tuple(codes) + (int(per_code),)) or []
    for r in rows:
        c = str(r.get("code") or "")
        out.setdefault(c, []).append({
            "date": str(r.get("date"))[:10],
            "high": r.get("high"), "low": r.get("low"), "close": r.get("close"),
        })
    for c, bs in out.items():
        bs.sort(key=lambda x: x["date"])
        out[c] = bs[-per_code:]
    return out


def scan_market(day: str = None, min_bars: int = 120,
                batch: int = 200, save: bool = True) -> Dict:
    """**盘后**扫全市场，生成/更新预案（`feasible=True` 的落库）。

    【为什么只存 feasible 的】
      全市场约 1000 只/天，全存 = 25 万行/年，而 99% 的日子你只看"今天能做哪几只"。
      需要看某只"为什么不能做"时用 `explain(code)` 实时算（一次只算一只，毫秒级）。

    【为什么必须盘后跑】
      支撑/阻力是**日频**的，盘中重算会让位漂移（`key_level_watch` 已验证的纪律）。
      所以：收盘后算一次 → 存 → 次日盘中只读库 + 实时价判断触发。

    【耗时】1000 只约 **3~10 秒**（批量 SQL 后），远低于逐只查的 164 秒。
    """
    ensure_tables()
    from app import t_trade

    # ★ 2026-12-05：用**数据最新日期**而不是"今天"（见 `_latest_bar_day` 注释）
    d = day or _latest_bar_day()
    t0 = _now()
    rows = db.fetch(
        "SELECT code, name, COUNT(1) AS n FROM backtest_prices "
        "WHERE code NOT LIKE 'sh%%' AND code NOT LIKE 'sz%%' "
        "GROUP BY code, name HAVING COUNT(1) >= %s ORDER BY code", (min_bars,)) or []
    codes = [str(r["code"]) for r in rows if r.get("code")]
    name_of = {str(r["code"]): str(r.get("name") or "") for r in rows}

    total = feasible = 0
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        bars_map = _load_bars_batch(chunk)
        for c in chunk:
            bs = bars_map.get(c) or []
            if len(bs) < 80:
                continue
            total += 1
            try:
                p = t_trade.build_plan(c, name_of.get(c, c), bs,
                                       price=bs[-1]["close"])
            except Exception as e:
                # 单只失败不影响整批；但必须可见（否则"扫了但没结果"无从排查）
                print(f"[t-trade] build_plan {c} failed: {str(e)[:60]}")
                continue
            if not p.get("feasible"):
                continue
            feasible += 1
            if save:
                save_plan(p, day=d)

    # ★★ 2026-11-16（用户："做T 交易台的扫描是最新的了吗？"）：
    #   **把当日"本次没重算"的旧预案标为不可行**。
    #   原实现只 upsert `feasible=True` 的行，于是一只票从"可行"变"不可行"时，
    #   旧行仍留在库里且 `feasible=1` ⇒ `/plans`（默认只返回 feasible）继续展示它
    #   ⇒ 用户按**已经失效的价位**设建仓点。
    #   实测 000878 云南铜业：15:42 那批按 11-13 基准 13.01 写入
    #   （支撑 12.71）；22:12 重算后今日收 12.62、空间只剩 0.70×ATR < 0.8
    #   门槛 ⇒ 不再 feasible ⇒ 没被覆盖 ⇒ 旧预案冒充"今日预案"留在界面上。
    #   判定口径：`updated_at < 本次开始时间` = 本次没写过；
    #   只处理 `plan_date=d`，不动历史日期的预案。
    stale = 0
    try:
        stale = int(db.execute(
            f"UPDATE {_T_PLAN_TABLE} SET feasible=0 "
            f"WHERE plan_date=%s AND feasible=1 AND updated_at<%s",
            (d, t0)) or 0)
        if stale:
            print(f"[t-trade] marked {stale} stale plans for {d}")
    except Exception as e:
        # 吞异常必须可见，但**不能让清理失败毁掉本次已经写好的预案**
        print(f"[t-trade] mark stale plans failed: {str(e)[:90]}")

    # ★★ 2026-11-19（用户："池子系统通过挑选自动加入池"）：
    #   扫描完**顺手自动选池** —— 池子与预案同源（都是 `t_plans` 的当日 feasible），
    #   不必再独立跑一遍查询。放在 stale 标记之后，保证只挑**本次有效**的预案。
    pick = {}
    try:
        pick = auto_pick_pool(d)
    except Exception as e:
        # 选池失败不能毁掉本次已经写好的预案（吞异常必须可见）
        print(f"[t-trade] auto_pick after scan failed: {str(e)[:80]}")

    # ★★ 2026-11-23（用户："全自动：选池即建仓，需要精心挑选"）：
    #   选池之后**顺手建 ≤3 条建仓点计划**（精挑规则见 `auto_build_plans`：
    #   真实技术支撑 / 期望空间 / 距离窗口 / 数量上限）。
    #   ⚠️ 只建计划不建仓 —— 模拟底仓仍等价格到买点才触发；
    #      所以即使精挑选错，也只是多一条没触发的计划，不会凭空多出持仓。
    plans = {}
    try:
        plans = auto_build_plans(d)
    except Exception as e:
        # 建计划失败同样不能毁掉预案与选池结果
        print(f"[t-trade] auto_build_plans after scan failed: {str(e)[:80]}")

    # ★★ 2026-12-27（P0）：每周绩效快照 + 预登记台账到期判定（fail-soft，失败不影响扫描）
    weekly = {}
    try:
        from app import t_sim_review as SR
        weekly = SR.record_weekly(d)
        SR.evaluate_experiments(d)
    except Exception as e:
        print(f"[t-trade] weekly snapshot/eval failed: {str(e)[:80]}")

    return {"date": d, "scanned": total, "feasible": feasible,
            "stale_marked": stale,
            "pool_picked": len(pick.get("picked") or []),
            "pool_removed": pick.get("removed") or 0,
            "auto_plans": len(plans.get("built") or []),
            "weekly_snapshot": weekly,
            "started_at": t0, "finished_at": _now(),
            "note": "只落库 feasible=True 的预案；本次未重算的旧预案标为不可行；"
                    "池子只替换自动挑选的行"}


def explain(code: str, day: str = None) -> Dict:
    """实时解释某只票当前能不能做T（一次只算一只，毫秒级）。

    用于"为什么 000048 不在今天的清单里"这类问题 —— 直接给位、ATR、空间、原因。
    """
    ensure_tables()
    from app import t_trade
    bars_map = _load_bars_batch([str(code)])
    bs = bars_map.get(str(code)) or []
    if len(bs) < 80:
        return {"code": code, "feasible": False, "reason": "日线不足（<80 根）"}
    name = ""
    try:
        row = db.fetch_one(
            "SELECT name FROM backtest_prices WHERE code=%s LIMIT 1", (str(code),))
        name = str((row or {}).get("name") or "")
    except Exception as e:
        print(f"[t-trade] explain name failed: {str(e)[:60]}")
    p = t_trade.build_plan(str(code), name, bs, price=bs[-1]["close"])
    p["as_of"] = bs[-1]["date"]
    return p


# ══════════════════════════════════════════════════════════════════════════
#  持仓（底仓）
# ══════════════════════════════════════════════════════════════════════════

def watch_codes() -> set:
    """做T **关注列表**：自选（`user_watchlist`）+ 持仓（`user_portfolio`）。

    盘中触发只盯这些票 —— 全市场今天可能有 300+ 只 feasible，
    全盯会变成推送灾难（用户只需要"我关心的那几只能不能做"）。
    """
    ensure_tables()
    out = set()
    try:
        from app.portfolio_scope import portfolio_where
        w, p = portfolio_where()
        rows = db.fetch(f"SELECT code FROM user_portfolio {w}", p) or []
        out |= {str(r.get("code") or "").strip() for r in rows}
        # ★★ 2026-11-15（用户："现有 4 只去掉"）：**不再包含 `user_watchlist`**。
        #   【为什么】自选是"我想盯的票"，做T 池是"能做T 的票"，两个语义。
        #     上一版把自选自动并进来 ⇒ 用户自选的 4 只（焦作万方/赞宇科技/
        #     东方铁塔/冠农股份）会被做T 循环顺带监控，用户明确要去掉。
        #   【怎么加票】想把某只票拿来做T ⇒ 加进 `t_watchlist`，**不要加自选**。
        #   ⚠️ 只改"做T 关注范围"，**没有动 `user_watchlist` 的数据**。
        rows = db.fetch(f"SELECT code FROM {_T_POOL_TABLE}") or []
        out |= {str(r.get("code") or "").strip() for r in rows}
        # ★ 2026-11-16：**模拟底仓必须继续被盯** ——
        #   自动建仓的票若从池里被删，只看"持仓+池"就会漏掉，
        #   等于建了仓却不做T（比不建更糟：白占一个仓位假设）。
        out |= set(sim_holdings().keys())
    except Exception as e:
        print(f"[t-trade] watch_codes failed: {str(e)[:70]}")   # 吞异常必须可见
    return {c for c in out if c}


def pool_codes() -> List[Dict]:
    """做T 池里的票（独立于自选），带 `source`（auto / manual）。"""
    ensure_tables()
    rows = db.fetch(
        f"SELECT code, name, note, added_at, "
        f"COALESCE(source,'manual') AS source FROM {_T_POOL_TABLE} "
        f"ORDER BY CASE WHEN COALESCE(source,'manual')='manual' THEN 0 ELSE 1 END, "
        f"added_at DESC, code") or []
    return [dict(r) for r in rows]


def add_to_pool(codes: List[str], note: str = "", source: str = "manual") -> Dict:
    """把股票加进做T 池（幂等）。

    ★ 2026-11-19：**手动加会"认领"自动挑的票** ——
      若该票在池里且 `source='auto'`，手动加入时升级为 `manual`，
      否则明天的自动选池会把它当"自己挑的"一并清掉（用户手动加的票被系统删掉，
      是最不能接受的一类交互事故）。

    ⚠️ **不写 `user_watchlist`** —— 自选是"我想盯的票"，
      与"今天能做T 的票"是两个语义，混在一起会污染自选页。
    """
    ensure_tables()
    added, skipped, upgraded = [], [], []
    for c in codes or []:
        code = str(c or "").strip()
        if not code:
            continue
        exist = db.fetch_one(
            f"SELECT COALESCE(source,'manual') AS source FROM {_T_POOL_TABLE} "
            f"WHERE code=%s", (code,))
        if exist:
            # 已存在：自动挑的票被手动加入 ⇒ 升级为 manual（防明天被清）
            if str(exist.get("source") or "manual") == "auto" and source == "manual":
                try:
                    db.execute(
                        f"UPDATE {_T_POOL_TABLE} SET source='manual', "
                        f"note=%s WHERE code=%s",
                        (note or "手动加入（原为自动挑选）", code))
                    upgraded.append(code)
                except Exception as e:
                    print(f"[t-trade] pool upgrade {code} failed: {str(e)[:50]}")
            else:
                skipped.append(code)
            continue
        # 取名兜底链：`t_plans` → `kline_cache` → `backtest_prices` → `stock_facts_wide`
        #   ⚠️ 实测：`kline_cache` / `backtest_prices` 里 000423 / 000088 / 600483 /
        #      688188 / 000415 的 `name` **都是空串**（科创板与部分主板缺失）
        #      ⇒ `name` 被存成代码本身，界面显示"000423"。
        #      **`t_plans` 里这些票有名字**（`scan_market` 时从 `backtest_prices.name`
        #      写入……但那也是空；实际是 `list_plans` 读到的是库里的 name 列有值）
        #      ⇒ 把 `t_plans` 放**最前**，它是"做T 域"最权威的名字来源。
        nm = ""
        for tbl in (_T_PLAN_TABLE, "kline_cache", "backtest_prices", "stock_facts_wide"):
            try:
                row = db.fetch_one(
                    f"SELECT name FROM {tbl} WHERE code=%s "
                    f"AND name IS NOT NULL AND name<>'' LIMIT 1", (code,))
                if row and row.get("name"):
                    nm = str(row["name"])
                    break
            except Exception as e:
                print(f"[t-trade] pool name {code}@{tbl} failed: {str(e)[:40]}")
        try:
            db.upsert(_T_POOL_TABLE, {
                "code": code, "name": nm, "note": note or "",
                "added_at": _now(), "source": source,
            }, conflict_columns=["code"])
            added.append(code)
        except Exception as e:
            print(f"[t-trade] pool add {code} failed: {str(e)[:60]}")
    return {"added": added, "skipped": skipped, "upgraded": upgraded,
            "total": len(pool_codes())}


def remove_from_pool(code: str) -> bool:
    ensure_tables()
    try:
        db.execute(f"DELETE FROM {_T_POOL_TABLE} WHERE code=%s", (str(code),))
        return True
    except Exception as e:
        print(f"[t-trade] pool remove failed: {str(e)[:60]}")
        return False


def auto_pick_pool(day: str = None, top: int = None) -> Dict:
    """盘后**自动挑选**做T 候选进池 —— **只替换 `source='auto'` 的行**。

    ★★ 2026-11-19（用户："池子系统通过挑选自动加入池"）：
      原先池子完全靠手动（11-15 手工批量写入 19 只，后来因为都没底仓又清空）。
      手动维护的问题是"挑哪几只"没有口径、也不随时间更新 ——
      今天可行的票明天可能就不可行了，而池子还停在旧名单上。

    【选票口径 —— 与「全市场可行」同一份数据，不另算】
      · 当日**最新批次**且 `feasible=1` 的预案；
      · 按 **`space_pct × ratio`（空间% × 仓位比例）降序** ——
        这才是"做一次T 对总资产的期望收益"。
        【为什么不用 `space_atr_mult`】实测当日 343 只 feasible 里 **142 只都是 1.00**
          （预案的阻力位本就按 1×ATR 设），排序等于失效；当时选出的 15 只
          期望从 0.99% 一路掉到 **0.57%**，等于随机挑。
        【为什么不用裸 `space_pct`】那只是价格的函数，高价股天然空间大；
          而且高波动票的 `ratio` 会被自动压到 0.2，光看空间会挑到"看着大、实际下注小"的票。
      · 排除**已持仓 / 已有模拟仓**的票 —— 它们本来就在 `watch_codes` 里，
        再进池只是重复（而且持仓做T 走的是另一条判断）；
      · 排除**手动加的票**（`source='manual'`）—— 用户自己挑的永远不动。
      · **流动性下限**（★ 2026-11-19 补）：`t_plans` 没有成交额字段，
        改用 `stock_facts_wide` 的「流通市值 × 换手率 ÷ 100」估算日成交额，
        低于 `POOL_MIN_AMOUNT_YI`（默认 0.5 亿）的**不进池**。
        【为什么必须要这条】实测不筛流动性时，期望排第一的 603229 奥翔药业
          估算成交只有 **0.22 亿**（同批还有 0.19 / 0.23 亿的）——
          这类票盘口薄，支撑/阻力容易被单笔打穿，**触发信号本身不可信**。
        【缺失放行】查不到量能数据（新股/停牌）不排除，note 里标"流动性未知"。

    【为什么不顺便建计划】
      用户 2026-11-16 明确区分过"观察"与"建仓"：池子是"值得盯"，
      设建仓点是"准备买"。自动建计划会一次性糊出十几条计划，
      且每条的买点都是支撑位 —— 那是另一套决策，不该由选池顺手决定。

    返回 `{date, plan_date, picked, removed, total, note}`。
    """
    ensure_tables()
    n_top = max(1, int(top or POOL_AUTO_TOP))
    d = str(day or _today())[:10]

    # 用"不晚于 d 的最新批次"—— 手动补跑历史日时不会误用今天的预案
    row = db.fetch_one(
        f"SELECT MAX(plan_date) AS d FROM {_T_PLAN_TABLE} "
        f"WHERE plan_date <= %s", (d,)) or {}
    pd = str(row.get("d") or "")[:10]
    if not pd:
        return {"date": d, "plan_date": None, "picked": [], "removed": 0,
                "total": len(pool_codes()),
                "note": "还没有任何预案批次（先跑一次盘后扫描）"}

    # 流动性用 `stock_facts_wide` 最新快照；表空/日期取不到时 `f.date = NULL`
    # 永不匹配 ⇒ 全部放行（fail-open，不会因为辅助数据缺失把池子清空）
    facts_date = None
    try:
        facts_date = (db.fetch_one(
            "SELECT MAX(date) AS d FROM stock_facts_wide") or {}).get("d")
    except Exception as e:
        print(f"[t-trade] auto_pick facts_date failed: {str(e)[:70]}")

    rows = db.fetch(
        f"SELECT p.code, p.name, p.space_atr_mult, p.space_pct, p.ratio, p.atr_pct, "
        f"       f.turnover_pct, f.float_cap_yi "
        f"FROM {_T_PLAN_TABLE} p "
        f"LEFT JOIN stock_facts_wide f ON f.code = p.code AND f.date = %s "
        f"WHERE p.plan_date = %s AND p.feasible = 1 "
        f"  AND (f.code IS NULL "                        # 无量能数据 ⇒ 放行（缺失≠不满足）
        f"       OR f.float_cap_yi IS NULL OR f.turnover_pct IS NULL "
        f"       OR (f.float_cap_yi * f.turnover_pct / 100.0) >= %s) "
        f"ORDER BY (COALESCE(p.space_pct,0) * COALESCE(p.ratio,0)) DESC, "
        f"         p.space_atr_mult DESC, COALESCE(p.atr_pct,0) ASC LIMIT %s",
        (facts_date, pd, POOL_MIN_AMOUNT_YI, n_top * 3)) or []

    held = set(holdings().keys())
    manual = {str(r.get("code") or "").strip() for r in db.fetch(
        f"SELECT code FROM {_T_POOL_TABLE} "
        f"WHERE COALESCE(source,'manual') <> 'auto'") or []}

    picked: List[Dict] = []
    for r in rows:
        c = str(r.get("code") or "").strip()
        if not c or c in held or c in manual:
            continue
        picked.append(r)
        if len(picked) >= n_top:
            break

    # 先清掉"上一轮自动挑的"，再写新一轮（manual 的行一条都不碰）
    removed = 0
    try:
        removed = int(db.execute(
            f"DELETE FROM {_T_POOL_TABLE} "
            f"WHERE COALESCE(source,'manual') = 'auto'") or 0)
    except Exception as e:
        print(f"[t-trade] auto_pick clear failed: {str(e)[:70]}")

    added: List[str] = []
    for r in picked:
        c = str(r.get("code") or "").strip()
        try:
            _sp = float(r.get("space_pct") or 0)
            _rt = float(r.get("ratio") or 0)
            # 估算日成交额（亿）= 流通市值 × 换手率 ÷ 100；缺失就如实说"未知"
            _amt = None
            if r.get("float_cap_yi") and r.get("turnover_pct"):
                _amt = float(r["float_cap_yi"]) * float(r["turnover_pct"]) / 100.0
            db.upsert(_T_POOL_TABLE, {
                "code": c,
                "name": resolve_name(c, r.get("name") or ""),
                "note": "自动挑选（空间 %.2f%% × 仓位 %.0f%% ≈ 期望 %.2f%%%s）"
                        % (_sp, _rt * 100, _sp * _rt,
                           ("，成交约 %.2f 亿" % _amt) if _amt is not None
                           else "，流动性未知"),
                "added_at": _now(), "source": "auto",
            }, conflict_columns=["code"])
            added.append(c)
        except Exception as e:
            print(f"[t-trade] auto_pick add {c} failed: {str(e)[:60]}")

    if added or removed:
        print(f"[t-trade] auto_pick {pd}: +{len(added)} -{removed} "
              f"(held {len(held)} / manual {len(manual)} skipped)")
    return {"date": d, "plan_date": pd, "picked": added, "removed": removed,
            "excluded_held": len(held), "excluded_manual": len(manual),
            "total": len(pool_codes()),
            "note": "只替换自动挑选的行；手动加入的票不动"}


# ══════════════════════════════════════════════════════════════════════════
#  选池即建仓（2026-11-23，用户："全自动：选池即建仓，需要精心挑选"）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么可以推翻 2026-11-16 的"不顺手建计划"】
#   当时用户的顾虑原话是"自动建计划会一次性糊出十几条计划"。
#   本次用**精挑**回应这个顾虑：不是"选 15 只就建 15 条"，
#   而是从候选里再筛出 **≤3 条**，且每条都必须过下面四道门槛。
#
# 【四道门槛，每一条都有实测依据】
#   ① **支撑必须是真实技术位** —— 只认 `前低(60日)` / `近20日最低` /
#      `MA20` / `MA60` / `整数位`；**排除 `ATR×0.5`**。
#      【依据】最新一批 372 只 feasible 里 **259 只的 support_type 是 `ATR×0.5`**，
#        它是"现价 − 0.5×ATR"算出来的人造位，**没有承接含义**。
#        实测反例：000878 云南铜业 2026-11-18 自动建仓 @12.76（支撑 12.71），
#        次日即跌破止损平仓 —— 那个 12.71 就是 ATR 位，不是真支撑。
#   ② 期望空间 `space_pct × ratio >= 0.8%` —— 与 `auto_pick_pool` 同口径；
#      实测自动池第 15 名只有 0.57%，那种"建了也白建"。
#   ③ 现价距支撑 **0.5% ~ 5%** ——
#      太近（<0.5%）一跌就破位（云南铜业是 +0.39%，正好踩这条坑）；
#      太远（>5%）等不到成交，白占计划位。
#   ④ **数量上限 3 只**（`T_AUTO_PLAN_TOP`）—— 模拟仓多了界面乱、也没法逐个复核。
#
# 【只建"计划"，不直接建仓】
#   建出来的计划是 `status='waiting'`，真正的模拟底仓仍由
#   `trade_plan_trigger_loop` 在**价格到买点**时才创建
#   （`auto_build_allowed` 还会再拦一次"已跌破买点"）。
_T_AUTO_PLAN = str(os.environ.get("T_AUTO_PLAN") or "1").lower() not in (
    "0", "false", "no")
AUTO_PLAN_TOP = int(os.environ.get("T_AUTO_PLAN_TOP") or 3)
AUTO_PLAN_MIN_EXPECT = float(os.environ.get("T_AUTO_PLAN_MIN_EXPECT") or 0.8)
AUTO_PLAN_MIN_DIST = float(os.environ.get("T_AUTO_PLAN_MIN_DIST") or 0.5)
AUTO_PLAN_MAX_DIST = float(os.environ.get("T_AUTO_PLAN_MAX_DIST") or 5.0)

# 真实技术位白名单：`ATR×0.5` 是兜底人造位，刻意不在内（见上方①）
_REAL_SUPPORT_KINDS = ("前低", "近20日最低", "MA20", "MA60", "整数位")


# ══════════════════════════════════════════════════════════════════════════
#  底仓建仓建议文案（新口径 ≥5000 元）+ 新旧对照刷新 + 影子榜（2026-12-26）
# ══════════════════════════════════════════════════════════════════════════
# 背景：改善 1（`T_MIN_TRADE_AMOUNT=5000`）上线前建的 `t_build` 计划，其
#   `expected` 文案还是「建议买 300 股（约 900 元）…」。实际触发建仓时
#   `_plan_auto_build` 已按新逻辑算股数（不会真的建 300 股），但页面展示的是旧文案。
#   用户：「刷新掉，但是做个影子榜，而且我能在页面上看到」：
#     ① 把 waiting / holding 的 t_build 计划文案刷成新口径（`refresh_tbuild_plan_expected`）；
#     ② 刷新前把旧→新对照快照存入 `t_base_shadow`（`shadow_board` 读它出「新旧对照榜」）；
#     ③ 「历史重算影子榜」只读重算已平仓底仓 / 已平做T，**绝不改历史数据**。
_TBUILD_EXPECT_RE = {
    "shares": re.compile(r"建议买\s*(\d+)\s*股"),
    "amount": re.compile(r"约\s*([\d.]+)\s*元"),
    "space_pct": re.compile(r"空间\s*([\d.]+)%"),
    "space_mult": re.compile(r"([\d.]+)×ATR"),
    "ratio_pct": re.compile(r"仓位比例\s*(\d+)%"),
}


def _parse_tbuild_expected(txt: str) -> Dict:
    """从 `expected` 文案里抠出建议股数/金额/空间/ATR 倍数/仓位比例（解析失败 = None）。"""
    s = str(txt or "")
    out: Dict[str, Optional[float]] = {}
    for k, rx in _TBUILD_EXPECT_RE.items():
        m = rx.search(s)
        out[k] = float(m.group(1)) if m else None
    return out


def _tbuild_expected_text(shares: int, price: float, ratio: float,
                          space_pct: float, space_mult: float) -> str:
    """新口径建仓建议文案（单一口径：`min_base_shares_for_turnover` 的 ≥5000 元）。"""
    from app import t_trade as TT
    sh = int(shares or 0)
    px = float(price or 0)
    r = float(ratio or TT.T_RATIO_DEFAULT)
    t_sh = int(TT.calc_shares("long_t", px, sh, sh * px, r)) if px > 0 and sh > 0 else 0
    return (
        "建议买 %d 股（约 %.0f 元），空间 %.2f%%（%.2f×ATR）；仓位比例 %.0f%%，"
        "单笔 T 约 %d 股 / %.0f 元（需 ≥%.0f 元）"
        % (sh, sh * px, float(space_pct or 0), float(space_mult or 0), r * 100,
           t_sh, t_sh * px, TT.T_MIN_TRADE_AMOUNT)
    )


def _actual_sim_shares(plan_id: str) -> Optional[int]:
    """按 plan_id 取模拟底仓**实际** holding 股数（查不到 ⇒ None）。"""
    try:
        row = db.fetch_one(
            "SELECT shares FROM t_sim_positions WHERE plan_id=%s AND status='holding' LIMIT 1",
            (str(plan_id or ""),))
        if row and row.get("shares"):
            return int(float(row["shares"]))
    except Exception as e:
        print(f"[t-trade] actual sim shares {plan_id} failed: {str(e)[:60]}")
    return None


def revert_sim_base_shares(day_cutoff: str = "2026-12-25",
                           codes: Optional[List[str]] = None,
                           dry_run: bool = False) -> Dict:
    """★ 2026-12-27（用户："25日建仓的股数不应该为了调整而调整"）：

    把 `open_date <= day_cutoff` 的模拟底仓 holding 股数**回退到建仓时的原始股数**
    （`t_base_shadow.old_shares`，300/500），并把对应建仓计划的 `expected` 文案
    还原为 `old_expected`（原始"建议买 N 股"文案）。

    - 只改 `t_sim_positions.shares`【乐观锁：当前股数仍等于读取值才改
      才改，避免覆盖后来手工建/调过的仓】；**不改 `t_base_shadow`**（保留 12-26 补大记录作为档案）。
    - 幂等：`shares == old_shares` 的行跳过。`dry_run=True` 只预览不写库。
    """
    ensure_tables()
    cutoff = str(day_cutoff or "")[:10]
    rows = db.fetch(
        "SELECT p.code, p.shares, p.open_date, p.plan_id, p.cost, p.name, "
        "s.old_shares, s.new_shares, s.old_expected, s.new_expected "
        "FROM t_sim_positions p JOIN " + _T_SHADOW_TABLE + " s ON s.id = p.plan_id "
        "WHERE p.status='holding' AND p.open_date <= %s "
        "ORDER BY p.open_date, p.code", (cutoff,)) or []
    code_set = {str(c) for c in (codes or []) if c}
    items: List[Dict] = []
    changed = 0
    ts = _now()
    for r in rows:
        c = str(r.get("code") or "")
        if code_set and c not in code_set:
            continue
        cur = int(float(r.get("shares") or 0))
        old_sh = r.get("old_shares")
        if not old_sh or int(old_sh) <= 0:
            continue
        old_sh = int(old_sh)
        pid = str(r.get("plan_id") or "")
        old_exp = str(r.get("old_expected") or "")
        item = {
            "code": c, "name": r.get("name") or "",
            "open_date": str(r.get("open_date") or "")[:10],
            "plan_id": pid, "cur_shares": cur, "old_shares": old_sh,
            "cur_amount": round(cur * float(r.get("cost") or 0), 2),
            "old_amount": round(old_sh * float(r.get("cost") or 0), 2),
        }
        items.append(item)
        if cur == old_sh:
            item["skip"] = "already_old"
            continue
        if dry_run:
            continue
        try:
            # 乐观锁：只有股数仍是我们读到的值才改（防并发建仓/手工改动）
            n = db.execute(
                "UPDATE t_sim_positions SET shares=%s, updated_at=%s "
                "WHERE code=%s AND status='holding' AND shares=%s",
                (old_sh, ts, c, cur))
            if pid and old_exp:
                db.execute(
                    "UPDATE user_trade_plans SET expected=%s "
                    "WHERE id=%s AND plan_type='t_build'",
                    (old_exp, pid))
            item["updated"] = int(n or 0)
            changed += 1
        except Exception as e:
            print(f"[t-trade] revert sim shares {c} failed: {str(e)[:80]}")
            item["error"] = str(e)[:80]
    return {"ok": True, "dry_run": bool(dry_run), "day_cutoff": cutoff,
            "candidates": len(items), "changed": changed, "items": items}


def refresh_tbuild_plan_expected(dry_run: bool = False) -> Dict:
    """把 `t_build` 且 `waiting/holding` 的建仓计划 `expected` 刷到新口径（≥5000 元）。

    - 幂等：`new_shares == old_shares` 且已是新文案（含「单笔 T」）⇒ 跳过（二次运行零改动）。
    - 旧→新对照写入 `t_base_shadow`（主键 = plan id）；`dry_run=True` 只预览不写库。
    - ratio 取旧文案里的「仓位比例 NN%」，缺失回退最新 feasible 预案 ratio / 默认 1/3。
    """
    from app import t_trade as TT
    ensure_tables()
    rows = db.fetch(
        "SELECT id, code, name, buy_price, plan_type, status, expected "
        "FROM user_trade_plans WHERE plan_type='t_build' "
        "AND status IN ('waiting','holding') ORDER BY status, code", ()) or []
    items: List[Dict] = []
    changed = 0
    ts = _now()
    for r in rows:
        pid = str(r.get("id") or "")
        c = str(r.get("code") or "")
        name = str(r.get("name") or "")
        st = str(r.get("status") or "")
        buy = float(r.get("buy_price") or 0)
        if not pid or buy <= 0:
            continue
        old = str(r.get("expected") or "")
        parsed = _parse_tbuild_expected(old)
        ratio = (parsed.get("ratio_pct") or 0) / 100.0
        if ratio <= 0:
            try:
                fp = db.fetch_one(
                    "SELECT ratio FROM t_plans WHERE code=%s AND feasible=1 "
                    "ORDER BY plan_date DESC LIMIT 1", (c,))
                ratio = float((fp or {}).get("ratio") or TT.T_RATIO_DEFAULT)
            except Exception as e:
                print(f"[t-trade] refresh plan ratio {c} failed: {str(e)[:60]}")
                ratio = TT.T_RATIO_DEFAULT
        # 新口径建议股数（单只封顶）；`holding` 计划以**实际持仓股数**为准（已建仓不改股数）
        new_shares = TT.sim_base_shares(buy, ratio)
        if st == "holding":
            actual = _actual_sim_shares(pid)
            if actual:
                new_shares = actual
        old_shares = int(parsed["shares"]) if parsed.get("shares") else None
        if old_shares == new_shares and "单笔 T" in old:
            continue                       # 已是新口径（幂等）
        space_pct = parsed.get("space_pct")
        space_mult = parsed.get("space_mult")
        if space_pct is None or space_mult is None:
            try:
                fp = db.fetch_one(
                    "SELECT space_pct, space_atr_mult FROM t_plans "
                    "WHERE code=%s ORDER BY plan_date DESC LIMIT 1", (c,))
            except Exception as e:
                print(f"[t-trade] refresh plan space {c} failed: {str(e)[:60]}")
                fp = {}
            if space_pct is None:
                space_pct = float((fp or {}).get("space_pct") or 0)
            if space_mult is None:
                space_mult = float((fp or {}).get("space_atr_mult") or 0)
        new_text = _tbuild_expected_text(new_shares, buy, ratio,
                                        space_pct or 0, space_mult or 0)
        # ★★ 2026-12-26（复核项 6 之后的二次刷新）：`t_base_shadow` 已有首刷记录时，
        #   **保留最初的「旧建议」快照**（300 股 / 旧文案），只更新 new_* 与刷新时间 ——
        #   否则"新旧对照榜"的旧值会被上一次的新值覆盖掉。
        snap = None
        try:
            snap = db.fetch_one(
                f"SELECT old_shares, old_amount, old_expected FROM {_T_SHADOW_TABLE} "
                f"WHERE id=%s", (pid,))
        except Exception as e:
            print(f"[t-trade] shadow snapshot lookup {pid} failed: {str(e)[:60]}")
        if snap and snap.get("old_shares") is not None:
            old_shares = int(snap["old_shares"])
            old_amount = snap.get("old_amount")
            old_expected_saved = str(snap.get("old_expected") or old)
        else:
            old_amount = round(old_shares * buy, 2) if old_shares else None
            old_expected_saved = old
        item = {
            "id": pid, "code": c, "name": name, "plan_status": st,
            "buy_price": round(buy, 3), "ratio": round(ratio, 6),
            "old_shares": old_shares, "old_amount": old_amount,
            "new_shares": new_shares, "new_amount": round(new_shares * buy, 2),
            "old_expected": old_expected_saved, "new_expected": new_text,
        }
        items.append(item)
        if dry_run:
            continue
        try:
            db.execute("UPDATE user_trade_plans SET expected=%s WHERE id=%s",
                       (new_text, pid))
            db.upsert(_T_SHADOW_TABLE, {
                "id": pid, "code": c, "name": name, "plan_status": st,
                "buy_price": round(buy, 3), "ratio": round(ratio, 6),
                "old_shares": old_shares, "old_amount": old_amount,
                "new_shares": new_shares, "new_amount": item["new_amount"],
                "old_expected": old_expected_saved, "new_expected": new_text,
                "refreshed_at": ts,
            }, conflict_columns=["id"])
            changed += 1
        except Exception as e:
            print(f"[t-trade] refresh plan {c} failed: {str(e)[:80]}")
    return {"ok": True, "dry_run": bool(dry_run), "candidates": len(items),
            "changed": changed, "items": items}


def _t_hold_shadow_calc(trades: List[Dict], dates: List[str], bars: Dict,
                        hold_days=(1, 2, 3)) -> Dict:
    """「做T 单不平当天、改持 N 天」影子计算（纯函数便于单测）。

    trades: t_trades closed/stopped 行；dates: 交易日升序；bars: {(code, date): close}。
    """
    from app import t_trade as TT
    ms = list(hold_days)
    didx = {d: i for i, d in enumerate(dates)}
    agg = {n: {"n": 0, "win": 0, "net": 0.0} for n in ms}
    items = []
    for t in trades:
        code = str(t.get("code") or "")
        d = str(t.get("trade_date") or "")[:10]
        op = float(t.get("open_price") or 0)
        sh = float(t.get("open_shares") or 0)
        actual = t.get("pnl_net")
        row = {"trade_date": d, "code": code, "name": t.get("name") or "",
               "direction": t.get("direction") or "long_t",
               "open_price": op, "shares": int(sh),
               "actual_net": round(float(actual), 2) if actual is not None else None,
               "hold": {}}
        i = didx.get(d)
        if not code or op <= 0 or sh <= 0 or i is None:
            continue
        for n in ms:
            if i + n >= len(dates):
                continue
            exd = dates[i + n]
            ex = float(bars.get((code, exd)) or 0)
            if ex <= 0:
                continue
            if str(row["direction"]) == "short_t":
                gross = (op - ex) * sh
                fee = TT.calc_fee(ex * sh, op * sh)["total"]
            else:
                gross = (ex - op) * sh
                fee = TT.calc_fee(op * sh, ex * sh)["total"]
            net = round(gross - fee, 2)
            row["hold"][str(n)] = {"exit_date": exd, "exit_price": round(ex, 3), "net": net}
            agg[n]["n"] += 1
            agg[n]["net"] += net
            if net > 0:
                agg[n]["win"] += 1
        if row["hold"]:
            items.append(row)
    stats = {}
    for n in ms:
        a = agg[n]
        stats[str(n)] = {
            "n": a["n"], "win": a["win"],
            "win_rate": round(a["win"] / a["n"] * 100, 1) if a["n"] else 0.0,
            "net": round(a["net"], 2),
            "avg": round(a["net"] / a["n"], 2) if a["n"] else 0.0,
        }
    bn = len(trades)
    bwin = sum(1 for t in trades if float(t.get("pnl_net") or 0) > 0)
    return {"hold_days": ms, "stats": stats,
            "baseline": {"n": bn, "win": bwin,
                         "win_rate": round(bwin / bn * 100, 1) if bn else 0.0,
                         "net": round(sum(float(t.get("pnl_net") or 0) for t in trades), 2)},
            "items": items,
            "note": ("影子口径（只读）：假设 T 单不平当天、持有 N 个交易日后按收盘价卖出，"
                     "扣同一 calc_fee 费用；最近 N 天数据未到期的笔自动缺省；不改历史。")}


def t_hold_shadow(hold_days=(1, 2, 3)) -> Dict:
    """读取历史已平 T 单 + 日线，产出「改持 N 天」影子（给影子榜展示）。"""
    ensure_tables()
    try:
        rows = db.fetch(
            f"SELECT id, trade_date, code, name, direction, open_price, open_shares, "
            f"open_time, pnl_net, status FROM {_T_TRADE_TABLE} "
            f"WHERE status IN ('closed','stopped') ORDER BY trade_date, open_time", None) or []
        trades = [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-trade] t_hold_shadow trades failed: {str(e)[:70]}")
        trades = []
    if not trades:
        return _t_hold_shadow_calc([], [], {}, hold_days)
    dates, bars = [], {}
    try:
        dates = [str(x["date"])[:10] for x in (db.fetch(
            "SELECT DISTINCT date FROM backtest_prices ORDER BY date", None) or [])]
        codes = sorted({str(t.get("code")) for t in trades if t.get("code")})
        min_d = min(str(t.get("trade_date"))[:10] for t in trades if t.get("trade_date"))
        if codes:
            ph = ",".join(["%s"] * len(codes))
            for b in db.fetch(
                    f"SELECT code, date, close FROM backtest_prices WHERE code IN ({ph}) "
                    f"AND date >= %s", tuple(codes) + (min_d,)) or []:
                bars[(str(b["code"]), str(b["date"])[:10])] = float(b.get("close") or 0)
    except Exception as e:
        print(f"[t-trade] t_hold_shadow data failed: {str(e)[:70]}")
    return _t_hold_shadow_calc(trades, dates, bars, hold_days)


def shadow_board() -> Dict:
    """底仓口径影子榜（只读）：

    ① `plan_compare`：`t_base_shadow` 里「旧建议(300 股) → 新建议(≥5000 元)」对照；
    ② `history.base`：65 条已平模拟底仓 —— 假设建仓时按新口径股数，按同比例放大的
       「影子盈亏」（**不改原表**；ratio 从原计划文案解析，缺失用 1/3）；
    ③ `history.t`：57 笔已平做T —— 按新规则（金额 ≥ T_MIN_TRADE_AMOUNT + 开仓
       时刻 < T_OPEN_LATEST_MIN）过滤后的「影子净值」；只读重算，不动历史。
    """
    from app import t_trade as TT
    ensure_tables()

    plan_items = [dict(r) for r in (
        db.fetch(f"SELECT * FROM {_T_SHADOW_TABLE} ORDER BY plan_status, code", ()) or [])]

    # ── 历史重算：已平仓模拟底仓 ──
    rmap: Dict[str, float] = {}
    try:
        for x in (db.fetch("SELECT id, expected FROM user_trade_plans", ()) or []):
            m = re.search(r"仓位比例\s*(\d+)\s*%", str(x.get("expected") or ""))
            if m:
                rmap[str(x.get("id"))] = int(m.group(1)) / 100.0
    except Exception as e:
        print(f"[t-trade] shadow ratio map failed: {str(e)[:70]}")
    closed = db.fetch(
        "SELECT code, name, shares, cost, open_date, close_date, close_price, "
        "pnl, pnl_pct, close_reason, plan_id FROM t_sim_positions "
        "WHERE status='closed' ORDER BY close_date, code", ()) or []
    base_items: List[Dict] = []
    old_pnl = shadow_pnl = 0.0
    old_sh_total = shadow_sh_total = 0
    for r in closed:
        cost = float(r.get("cost") or 0)
        sh = int(r.get("shares") or 0)
        pnl = float(r.get("pnl") or 0)
        ratio = rmap.get(str(r.get("plan_id") or "")) or TT.T_RATIO_DEFAULT
        new_sh = TT.sim_base_shares(cost, ratio) if cost > 0 else sh
        spnl = round(pnl * new_sh / sh, 2) if sh > 0 else pnl
        old_pnl += pnl
        shadow_pnl += spnl
        old_sh_total += sh
        shadow_sh_total += new_sh
        base_items.append({
            "code": str(r.get("code") or ""), "name": r.get("name") or "",
            "open_date": r.get("open_date"), "close_date": r.get("close_date"),
            "close_reason": r.get("close_reason"),
            "cost": cost, "shares": sh, "shadow_shares": new_sh,
            "ratio": round(ratio, 4),
            "pnl": round(pnl, 2), "shadow_pnl": spnl,
            "pnl_pct": r.get("pnl_pct"),
        })

    # ── 历史重算：已平做T（新规则过滤） ──
    trades = db.fetch(
        "SELECT id, trade_date, code, name, direction, open_price, open_shares, "
        "open_time, close_time, pnl, pnl_net, status FROM t_trades "
        "WHERE status IN ('closed','stopped') ORDER BY trade_date, open_time", ()) or []
    t_items: List[Dict] = []
    old_t_net = kept_net = drop_amt_net = drop_time_net = 0.0
    kept_n = drop_amt_n = drop_time_n = 0
    for r in trades:
        rd = dict(r)
        net = _net_pnl(rd)
        amt = float(r.get("open_shares") or 0) * float(r.get("open_price") or 0)
        tstr = str(r.get("open_time") or "")
        tmin = (int(tstr[11:13]) * 60 + int(tstr[14:16])
                if len(tstr) >= 16 and ":" in tstr[11:16] else 0)
        reason = ""
        if amt < TT.T_MIN_TRADE_AMOUNT:
            reason = "单笔 %.0f 元 < %.0f" % (amt, TT.T_MIN_TRADE_AMOUNT)
        elif TT.T_OPEN_LATEST_MIN and tmin >= TT.T_OPEN_LATEST_MIN:
            reason = "开仓 %s 晚于 %02d:%02d" % (
                tstr[11:16], TT.T_OPEN_LATEST_MIN // 60, TT.T_OPEN_LATEST_MIN % 60)
        ok = not reason
        old_t_net += net
        if ok:
            kept_n += 1
            kept_net += net
        elif amt < TT.T_MIN_TRADE_AMOUNT:
            drop_amt_n += 1
            drop_amt_net += net
        else:
            drop_time_n += 1
            drop_time_net += net
        t_items.append({
            "trade_date": r.get("trade_date"), "code": str(r.get("code") or ""),
            "name": r.get("name") or "", "direction": r.get("direction"),
            "open_price": r.get("open_price"), "open_shares": r.get("open_shares"),
            "amount": round(amt, 2), "open_time": tstr,
            "net": round(net, 2), "status": r.get("status"),
            "pass": ok, "reason": reason,
        })

    latest = TT.T_OPEN_LATEST_MIN
    return {
        "ok": True,
        "rules": {
            "min_trade_amount": TT.T_MIN_TRADE_AMOUNT,
            "open_latest_min": latest,
            "open_latest_label": ("%02d:%02d" % (latest // 60, latest % 60)) if latest else "不限",
            # ★ 2026-12-26（用户："收费规则也显示在页面"）：费用规则原样下发
            "fee_rule": TT.fee_rule(),
        },
        "plan_compare": {
            "n": len(plan_items),
            "old_amount_total": round(sum(float(x.get("old_amount") or 0) for x in plan_items), 2),
            "new_amount_total": round(sum(float(x.get("new_amount") or 0) for x in plan_items), 2),
            "items": plan_items,
        },
        "history": {
            "base": {
                "n": len(base_items),
                "old_shares_total": old_sh_total,
                "shadow_shares_total": shadow_sh_total,
                "old_pnl": round(old_pnl, 2),
                "shadow_pnl": round(shadow_pnl, 2),
                "items": base_items,
            },
            "t": {
                "n": len(t_items),
                "old_net": round(old_t_net, 2),
                "kept_n": kept_n, "kept_net": round(kept_net, 2),
                "dropped_amt_n": drop_amt_n,
                "dropped_amt_net": round(drop_amt_net, 2),
                "dropped_time_n": drop_time_n,
                "dropped_time_net": round(drop_time_net, 2),
                "items": t_items,
            },
        },
        # ★★ 2026-12-26（用户「按你建议来」）：做T「改持 1~3 天」影子 —— 只读，见 `t_hold_shadow`
        "t_hold": t_hold_shadow(),
        "note": ("影子榜只读重算，不改任何历史数据（t_sim_positions / t_trades 原样保留）。"
                 "底仓影子 = 假设当时按新口径股数建仓（盈亏同比例放大）；"
                 "做T 影子 = 按新规则（单笔≥5000 元 + 开新T 截止时间）过滤后的结果。"
                 "历史 7 笔缺 fee 的旧记录仍按毛利口径计。"),
    }


def build_plan_row(p: Dict, uid: int = None) -> Dict:
    """由一条预案生成/更新「底仓建仓点」交易计划（**幂等**）。

    ⚠️ 与 `POST /t-trade/build-plan` **共用本函数** —— 两处各写一份必然漂移
    （项目已多次踩过：`_bench_code`、`SPREAD_THRESHOLD` 都是同型事故）。
    """
    import time as _t

    from app import t_trade as TT
    from app.portfolio_scope import primary_user_id

    c = str((p or {}).get("code") or "").strip()
    if not c:
        return {"success": False, "error": "缺 code"}
    sup, res = p.get("support"), p.get("resistance")
    if not (sup and res):
        return {"success": False, "error": "预案缺支撑/阻力"}
    sup, res = float(sup), float(res)
    atr = float(p.get("atr") or 0)
    # 与 `check_trigger` 的止损口径一致：支撑 − 0.5×ATR
    stop = round(sup - atr * 0.5, 2) if atr else round(sup * 0.97, 2)

    u = uid if uid is not None else primary_user_id()
    # 幂等：同一只票已有 waiting 计划 ⇒ 更新它，不重复建（否则推送 ×N）
    exist = db.fetch_one(
        "SELECT id FROM user_trade_plans WHERE code=%s AND status='waiting' "
        "AND user_id=%s LIMIT 1", (c, u))
    pid = (exist or {}).get("id") or ("tp_%d_%s" % (int(_t.time() * 1000), c))

    ratio = float(p.get("ratio") or 0)
    # ★ 2026-12-27：股数走唯一口径 `TT.sim_base_shares`（单只金额封顶 10000 元，12-28 起）。
    suggest_shares = TT.sim_base_shares(sup, ratio)
    suggest_cash = round(suggest_shares * sup, 2)
    try:
        db.upsert("user_trade_plans", {
            "id": pid, "code": c, "name": p.get("name") or c,
            "buy_price": sup, "stop_loss": stop, "target": res,
            "reason": "做T 底仓建仓点：支撑 %.2f（%s）；建完仓才能做T"
                      % (sup, p.get("support_type") or "-"),
            "expected": _tbuild_expected_text(
                suggest_shares, sup, ratio,
                float(p.get("space_pct") or 0),
                float(p.get("space_atr_mult") or 0)),
            # `plan_type='t_build'` 是 `trade_plan_trigger_loop` 识别
            # "命中买点要自动建模拟底仓"的契约（不要改成中文匹配）
            "status": "waiting", "plan_type": "t_build", "user_id": u,
        }, conflict_columns=["id"])
    except Exception as e:
        print(f"[t-trade] build_plan_row {c} failed: {str(e)[:80]}")
        return {"success": False, "error": str(e)[:90]}
    return {"success": True, "id": pid, "code": c, "buy_price": sup,
            "stop_loss": stop, "target": res,
            "suggest_shares": suggest_shares, "suggest_cash": suggest_cash}


def auto_build_plans(day: str = None, top: int = None,
                     dry_run: bool = False) -> Dict:
    """**选池即建仓**：从当日 feasible 预案里精挑 ≤N 只，自动建"建仓点计划"。

    ⚠️ 建的是**计划**（`waiting`），不是仓位 —— 模拟底仓仍等价格到买点才建。
    这样即使自动盘挑错，也只是"多一条没触发的计划"，不会凭空多出持仓。
    """
    ensure_tables()
    if not _T_AUTO_PLAN:
        return {"ok": True, "skipped": "T_AUTO_PLAN=0", "built": []}
    # ★ 2026-12-05：与 `scan_market` 同口径 —— 都按**数据最新日期**取计划，
    #   否则数据未更新时会查不到刚写的那批（date 对不上）。
    d = day or _latest_bar_day()
    limit = max(1, int(top or AUTO_PLAN_TOP))

    # ★★★ 2026-12-27（P1 护栏留档）：**建计划不拦、触发建仓时才拦** ——
    #   若在这里就停建计划，就没有"本会触发的买点"可记对照影子（无法评估护栏
    #   是保护了收益还是错过行情）。护栏拦截 + 护栏影子统一在 `_plan_auto_build`。

    try:
        rows = db.fetch(f"""
            SELECT code, name, price_ref, support, support_type, resistance,
                   atr, space_pct, space_atr_mult, ratio
            FROM {_T_PLAN_TABLE}
            WHERE plan_date=%s AND feasible=1
              AND support IS NOT NULL AND support > 0
              AND price_ref IS NOT NULL AND price_ref > 0
        """, (d,)) or []
    except Exception as e:
        print(f"[t-trade] auto_plan query failed: {str(e)[:80]}")
        return {"ok": False, "error": str(e)[:90], "built": []}

    from app.portfolio_scope import primary_user_id

    uid = primary_user_id()
    # 已占用的：模拟底仓 + 已有 waiting 计划（真实持仓这边不查 ——
    #   `sim_holdings` 已覆盖模拟层；真实持仓由用户自己管，不阻止建计划）
    busy = set(sim_holdings().keys())
    try:
        for r in (db.fetch(
                "SELECT code FROM user_trade_plans WHERE status='waiting' "
                "AND user_id=%s", (uid,)) or []):
            busy.add(str(r.get("code")))
    except Exception as e:
        print(f"[t-trade] auto_plan busy failed: {str(e)[:60]}")

    # ★★★ 2026-12-05（用户："按你建议来"）：**主力净流入**（当日，盘后可得）
    #   回测 1090 笔：净流入组期望 **+0.20%** vs 净流出 **-0.53%** —— 唯一有效的资金约束，
    #   且方向有对照组支撑。这里只做**排序加成**，不做硬过滤：
    #   `mainflow_history` 只覆盖约一半样本（516/1090），硬过滤会漏掉没有资金数据的票。
    _flow_pos = {}
    try:
        _codes = [str(r.get("code")) for r in rows if r.get("code")]
        if _codes:
            _ph = ",".join(["%s"] * len(_codes))
            for _fr in db.fetch(
                    f"SELECT code, main_net FROM mainflow_history "
                    f"WHERE date=%s AND code IN ({_ph})",
                    (d,) + tuple(_codes)) or []:
                _flow_pos[str(_fr.get("code"))] = float(_fr.get("main_net") or 0) > 0
    except Exception as e:
        print(f"[t-trade] flow query failed（排名不加成，不影响建计划）: {str(e)[:60]}")

    # ★★★ 2026-12-05（用户："没有资金数据的票是指哪些？"）：
    #   **覆盖率保护** —— 实测 2026-12-03/04 的资金数据从 93% 断崖到 17~20%
    #   （`backfill_today` 的 `snap.get(code)` 缺失时静默 `continue`，见
    #   `mainforce/flow.py`）。在这种残缺数据下按"有没有数据"加分，
    #   等价于**随机偏好 17% 的票**，会引入噪声而不是信号。
    #   ⇒ 当日覆盖率 < 50% 就**整体关闭加成**（仍可建计划，只是按技术面排序）。
    _cov = (len(_flow_pos) / len(_codes)) if _codes else 0.0
    _use_flow = _cov >= 0.5
    if _codes and not _use_flow:
        print(f"[t-trade] 当日资金覆盖率 {_cov:.0%} < 50% "
              f"⇒ 本轮**不加**资金权重（数据残缺，加分会变成随机偏好）")
    elif _codes:
        print(f"[t-trade] 资金覆盖率 {_cov:.0%} ⇒ 启用净流入加成(+30%)")

    scored, dropped = [], {"kind": 0, "dist": 0, "expect": 0, "busy": 0}
    for r in rows:
        kind = str(r.get("support_type") or "")
        if not any(k in kind for k in _REAL_SUPPORT_KINDS):
            dropped["kind"] += 1          # ① 人造 ATR 位，不建
            continue
        price = float(r.get("price_ref") or 0)
        sup = float(r.get("support") or 0)
        if price <= 0 or sup <= 0:
            continue
        dist = (price / sup - 1) * 100
        if not (AUTO_PLAN_MIN_DIST <= dist <= AUTO_PLAN_MAX_DIST):
            dropped["dist"] += 1          # ③ 太近=接刀 / 太远=等不到
            continue
        ratio = float(r.get("ratio") or 0)
        space = float(r.get("space_pct") or 0)
        # ★★★ 2026-12-05：**排序公式换了** —— 旧 `space × ratio` 实测是**逆向选择**。
        #   · space = 目标距离%（越大 ⇒ 波动越大 ⇒ 越难达成）
        #   · ratio = suggest_ratio(atr_pct)（越大 ⇒ 波动越小 ⇒ 可给更重仓位）
        #   两者方向**相反**，相乘等于相互抵消 ⇒ 选出"空间大但波动也大"的票。
        #   实测（1746 条 feasible / 17 个交易日，每日 top3 的期望）：
        #     space*ratio        -0.49%   ← 旧公式
        #     ratio              +1.08%
        #     ratio/space        +0.34%   ← **采用**（top3/top10 双粒度都转正）
        #     ratio/space+资金加成 +0.51%  ← 再加 1.3 倍加成（本次落地）
        #   ⚠️ **粗筛仍用旧口径** `space*ratio >= AUTO_PLAN_MIN_EXPECT`：
        #      只改排序、不改样本池 —— 换门槛会让"当天有没有票"突变，风险更大。
        if space * ratio < AUTO_PLAN_MIN_EXPECT:
            dropped["expect"] += 1        # ② 期望空间不够
            continue
        score = ratio / max(space, 0.1)
        if _use_flow and _flow_pos.get(str(r.get("code"))):
            score *= 1.3
        c = str(r.get("code") or "")
        if c in busy:
            dropped["busy"] += 1          # 已有仓/已有计划
            continue
        scored.append((score, dist, r))

    scored.sort(key=lambda x: -x[0])
    built = []
    for score, dist, r in scored[:limit]:
        if dry_run:      # 只回筛选结果，不落库（排查"到底会挑中谁"用）
            built.append({"code": r.get("code"), "name": r.get("name"),
                          "buy_price": r.get("support"),
                          "stop_loss": r.get("support"),
                          "target": r.get("resistance"),
                          "dist_pct": round(dist, 2),
                          "expect_pct": round(score, 2),
                          "support_type": r.get("support_type"),
                          "dry_run": True})
            continue
        res = build_plan_row(r, uid)
        if res.get("success"):
            built.append({"code": res["code"], "name": r.get("name"),
                          "buy_price": res["buy_price"],
                          "stop_loss": res["stop_loss"],
                          "target": res["target"],
                          "dist_pct": round(dist, 2),
                          "expect_pct": round(score, 2),
                          "support_type": r.get("support_type")})
        else:
            print(f"[t-trade] auto_plan {r.get('code')} failed: "
                  f"{res.get('error')}")

    if built:
        print(f"[t-trade] auto_plan {d}: built {len(built)} "
              f"(cand {len(scored)} / drop {dropped})")
        # ★ 2026-12-13：同步进**统一选股台账**（与题材候选池同一张表，可横向对比）。
        #   fail-soft：台账失败不影响建计划本身；dry_run 不写（避免污染）。
        if not dry_run:
            try:
                from app import pick_signals as ps
                ps.record(d, "build_plan", [{
                    "code": b.get("code"), "name": b.get("name"),
                    "reason": (f"ratio排序 · 距买点 {b.get('dist_pct')}% · "
                               f"期望 {b.get('expect_pct')}%"),
                    "detail": json.dumps({
                        "buy_price": b.get("buy_price"),
                        "stop_loss": b.get("stop_loss"),
                        "target": b.get("target"),
                        "support_type": b.get("support_type"),
                        "dist_pct": b.get("dist_pct"),
                        "expect_pct": b.get("expect_pct"),
                    }, ensure_ascii=False),
                } for b in built])
            except Exception as e:
                print(f"[t-trade] pick_signals record failed: {str(e)[:70]}")
    return {"ok": True, "date": d, "built": built,
            "candidates": len(scored), "dropped": dropped, "top": limit,
            "note": "只建计划不建仓；价格到买点才自动建模拟底仓"}


def holdings() -> Dict[str, Dict]:
    """当前底仓 `{code: {name, shares, cost, sim}}` = **真实持仓 + 模拟底仓**。

    【为什么合并两层，以及为什么真实优先】
      用户（2026-11-16）："价格到位，系统自动处理。"
      系统没有券商接口，**不可能真实下单**；自动建仓只能建在**模拟层**。
      但做T 的判断只需要"账面上有多少股可卖"，所以把两层合起来喂给
      `calc_shares` 即可 —— **前提是真实持仓永远压过模拟仓**：
        · 同一只票真实持有 500 股、模拟仓也有 500 股 ⇒ 取真实 500（不叠加，
          否则会凭空多出可卖数量，算出不存在的 T）；
        · `sim=True` 让调用方能在文案里说清"这是模拟底仓"。

    ⚠️ **绝不写 `user_portfolio`**：那张表是用户手工维护的真实持仓，
      自动写入会让人误以为真的买入了（且无 `source` 列可区分）。
    """
    ensure_tables()
    out: Dict[str, Dict] = {}
    try:
        from app.portfolio_scope import portfolio_where
        w, p = portfolio_where()
        rows = db.fetch(
            f"SELECT code, name, shares, cost, created_at FROM user_portfolio {w}", p) or []
        for r in rows:
            code = str(r.get("code") or "").strip()
            if not code:
                continue
            out[code] = {"name": str(r.get("name") or ""),
                         "shares": float(r.get("shares") or 0),
                         "cost": float(r.get("cost") or 0),
                         "sim": False,
                         # ★ 2026-12-15：真实持仓的「建仓日」（用于 T+1 可卖判断）
                         "open_date": _date_bj(r.get("created_at"))}
    except Exception as e:
        print(f"[t-trade] holdings(real) failed: {str(e)[:80]}")
    # 模拟底仓：只补**真实持仓里没有**的票
    for code, s in sim_holdings().items():
        if code not in out:
            out[code] = s
    return out


def sim_holdings() -> Dict[str, Dict]:
    """做T **模拟底仓** `{code: {name, shares, cost, sim: True, ...}}`。

    由「建仓点触发」自动写入（`_AUTO_BUILD` 开启时），或手动调用
    `auto_build()`。**与 `user_portfolio` 完全隔离**。
    """
    ensure_tables()
    out: Dict[str, Dict] = {}
    try:
        rows = db.fetch(
            f"SELECT * FROM {_T_SIM_TABLE} WHERE status='holding'") or []
    except Exception as e:
        print(f"[t-trade] sim_holdings failed: {str(e)[:80]}")
        return out
    for r in rows:
        code = str(r.get("code") or "").strip()
        if not code:
            continue
        out[code] = {
            "name": str(r.get("name") or ""),
            "shares": float(r.get("shares") or 0),
            "cost": float(r.get("cost") or 0),
            "sim": True,
            "plan_id": r.get("plan_id"),
            "open_date": str(r.get("open_date") or "")[:10],
            "open_price": float(r.get("open_price") or 0),
        }
    return out


def resolve_name(code: str, name: str = "") -> str:
    """取股票名（`name` 已是有效值就直接用）。

    ⚠️ **踩过坑**：`kline_cache` / `backtest_prices` 里部分票（000423 东阿阿胶、
      000088 盐田港、600483 福能股份、688188 柏楚电子、000415 渤海租赁）
      的 `name` **是空串** ⇒ 界面显示成代码本身。
      兜底链把 `t_plans` 放最前（做T 域最权威的名字源）。
    """
    nm = str(name or "").strip()
    c = str(code or "").strip()
    if nm and nm != c:
        return nm
    for tbl in (_T_PLAN_TABLE, "kline_cache", "backtest_prices", "stock_facts_wide"):
        try:
            row = db.fetch_one(
                f"SELECT name FROM {tbl} WHERE code=%s "
                f"AND name IS NOT NULL AND name<>'' LIMIT 1", (c,))
            if row and row.get("name"):
                return str(row["name"])
        except Exception as e:
            print(f"[t-trade] resolve_name {c}@{tbl} failed: {str(e)[:40]}")
    return nm or c


def sim_positions() -> List[Dict]:
    """模拟底仓列表（前端展示 / 清除用）。"""
    ensure_tables()
    try:
        rows = db.fetch(
            f"SELECT * FROM {_T_SIM_TABLE} ORDER BY open_date DESC, code") or []
        return [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-trade] sim_positions failed: {str(e)[:80]}")
        return []


# ══════════════════════════════════════════════════════════════════════════
#  模拟底仓绩效统计（2026-12-26，用户：「把模拟底仓这套绩效统计（胜率/盈亏比/
#  持有期/target vs stop）做成页面卡片」）
# ══════════════════════════════════════════════════════════════════════════
def _sim_perf_calc(rows: List[Dict]) -> Dict:
    """模拟底仓绩效（纯计算，便于单测）：胜率 / 盈亏比 / 持有期 / target vs stop。"""
    import statistics as _st
    from datetime import date as _d

    base = {"n": 0, "win": 0, "win_rate": 0.0, "pnl": 0.0, "fee": 0.0, "pnl_net": 0.0,
            "avg_pnl": 0.0, "avg_pct": 0.0, "median_pct": 0.0,
            "avg_win": 0.0, "avg_loss": 0.0, "pl_ratio": 0.0,
            "hold_days": {"avg": 0.0, "median": 0, "min": 0, "max": 0,
                          "one_day": 0, "two_three": 0, "four_plus": 0},
            "by_reason": {}}
    n = len(rows)
    if not n:
        return base
    try:
        from app import t_trade as TT
        calc_fee = TT.calc_fee
    except Exception as e:
        print(f"[t-trade] perf import calc_fee failed: {str(e)[:60]}")
        calc_fee = None
    pnls, pcts, days, fee_tot = [], [], [], 0.0
    for r in rows:
        pnls.append(float(r.get("pnl") or 0))
        pcts.append(float(r.get("pnl_pct") or 0))
        if calc_fee:
            try:
                sh = float(r.get("shares") or 0)
                c0 = float(r.get("cost") or 0)
                cp = float(r.get("close_price") or 0)
                if sh > 0 and c0 > 0 and cp > 0:
                    fee_tot += float(calc_fee(sh * c0, sh * cp)["total"])
            except Exception as e:
                print(f"[t-trade] perf fee calc failed: {str(e)[:50]}")
        try:
            od = _d.fromisoformat(str(r.get("open_date") or "")[:10])
            cd = _d.fromisoformat(str(r.get("close_date") or "")[:10])
            days.append((cd - od).days)
        except Exception:  # noqa: except_pass  日期缺失/异常 ⇒ 该行不计入持有期（其余指标照算）
            pass
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    avg_win = round(_st.mean(wins), 2) if wins else 0.0
    avg_loss = round(_st.mean(losses), 2) if losses else 0.0
    out = dict(base)
    out.update({
        "n": n, "win": len(wins), "win_rate": round(len(wins) / n * 100, 1),
        "pnl": round(sum(pnls), 2), "fee": round(fee_tot, 2),
        "pnl_net": round(sum(pnls) - fee_tot, 2),
        "avg_pnl": round(_st.mean(pnls), 2), "avg_pct": round(_st.mean(pcts), 2),
        "median_pct": round(_st.median(pcts), 2),
        "avg_win": avg_win, "avg_loss": avg_loss,
        "pl_ratio": round(avg_win / abs(avg_loss), 2) if (avg_win and avg_loss) else 0.0,
        "hold_days": {
            "avg": round(_st.mean(days), 1) if days else 0.0,
            "median": _st.median(days) if days else 0,
            "min": min(days) if days else 0, "max": max(days) if days else 0,
            "one_day": sum(1 for x in days if x <= 1),
            "two_three": sum(1 for x in days if 2 <= x <= 3),
            "four_plus": sum(1 for x in days if x >= 4),
        },
    })
    by_r: Dict[str, Dict] = {}
    for reason in ("target", "stop"):
        arr = [r for r in rows if str(r.get("close_reason") or "") == reason]
        if not arr:
            continue
        r_pcts = [float(x.get("pnl_pct") or 0) for x in arr]
        r_days = []
        for x in arr:
            try:
                r_days.append((_d.fromisoformat(str(x.get("close_date"))[:10])
                               - _d.fromisoformat(str(x.get("open_date"))[:10])).days)
            except Exception:  # noqa: except_pass  日期异常 ⇒ 该行不计入平均持有天数
                pass
        by_r[reason] = {"n": len(arr), "avg_pct": round(_st.mean(r_pcts), 2),
                        "pnl": round(sum(float(x.get("pnl") or 0) for x in arr), 2),
                        "avg_days": round(_st.mean(r_days), 1) if r_days else 0.0}
    out["by_reason"] = by_r
    return out


def sim_performance() -> Dict:
    """模拟底仓（建仓计划自动建）绩效：已平统计 + 持有中浮盈（尽力而为）。"""
    ensure_tables()
    try:
        rows = db.fetch(
            f"SELECT code, name, shares, cost, close_price, open_date, close_date, "
            f"close_reason, pnl, pnl_pct FROM {_T_SIM_TABLE} WHERE status='closed'", None) or []
        closed = _sim_perf_calc([dict(r) for r in rows])
    except Exception as e:
        print(f"[t-trade] sim_performance closed failed: {str(e)[:70]}")
        closed = _sim_perf_calc([])
    hold = {"n": 0, "cost": 0.0, "float_pnl": None, "float_pct": None, "as_of": ""}
    try:
        hs = sim_holdings()
        tot_cost = tot_mv = 0.0
        ok = 0
        as_of = ""
        for code, h in hs.items():
            sh, cost = float(h.get("shares") or 0), float(h.get("cost") or 0)
            if sh <= 0 or cost <= 0:
                continue
            tot_cost += sh * cost
            p = db.fetch_one(
                f"SELECT price_ref, plan_date FROM {_T_PLAN_TABLE} WHERE code=%s "
                f"ORDER BY plan_date DESC LIMIT 1", (code,))
            px = float((p or {}).get("price_ref") or 0)
            if px > 0:
                tot_mv += sh * px
                ok += 1
                as_of = max(as_of, str((p or {}).get("plan_date") or "")[:10])
        hold = {"n": len(hs), "cost": round(tot_cost, 2),
                "float_pnl": round(tot_mv - tot_cost, 2) if ok else None,
                "float_pct": round((tot_mv / tot_cost - 1) * 100, 2) if (ok and tot_cost) else None,
                "as_of": as_of}
    except Exception as e:
        print(f"[t-trade] sim_performance holding failed: {str(e)[:70]}")
    return {"closed": closed, "holding": hold}


def auto_build(code: str, name: str, price: float, shares: int,
               plan_id: str = "", note: str = "",
               day: str = None) -> Optional[Dict]:
    """**模拟**建仓（建仓点触发时调用）。幂等：已有 holding 行就跳过。

    ⚠️ 这是模拟，不是真实成交。文案必须让用户看到"模拟"两个字。
    """
    ensure_tables()
    c = str(code or "").strip()
    if not c or shares <= 0 or price <= 0:
        return None
    exist = db.fetch_one(
        f"SELECT * FROM {_T_SIM_TABLE} WHERE code=%s AND status='holding'", (c,))
    if exist:
        return {"skipped": True, "code": c,
                "shares": float(exist.get("shares") or 0)}
    d = day or _today()
    ts = _now()
    try:
        db.upsert(_T_SIM_TABLE, {
            "code": c, "name": resolve_name(c, name),
            "shares": int(shares), "cost": round(float(price), 3),
            "open_price": round(float(price), 3), "open_date": d,
            "plan_id": plan_id or "", "status": "holding",
            "note": note or "", "created_at": ts, "updated_at": ts,
        }, conflict_columns=["code"])
        # 策略：同一只票当天只建一次；价格变化不重算成本（避免"越跌越改成本"）
        return {"skipped": False, "code": c, "shares": int(shares),
                "price": round(float(price), 3)}
    except Exception as e:
        print(f"[t-trade] auto_build {c} failed: {str(e)[:80]}")
        return None


def close_sim_by_plan(plan_id: str, price: float, reason: str = "") -> Optional[Dict]:
    """按**交易计划 ID** 平掉模拟仓并**记账盈亏**（幂等，重复调用只记一次）。

    ★★ 2026-11-18（用户："不需要我手动上车，自动用模拟仓模拟"）：
      原来的 `close_sim(code)` 只把 status 改成 closed、**不记任何盈亏** ——
      于是 UI 上永远只有"达目标✓"这种价位状态，回答不了"模拟赚了多少"。

    【为什么按 plan_id 而不是 code】
      `t_sim_positions` 主键是 code（一只票同时只有一个模拟底仓），
      但计划是按 plan_id 触发的。按 plan_id 查能确保**平的是这条计划建的仓**，
      不会误平另一条计划的仓位（例如同一只票后来又设了新计划）。

    【盈亏以开仓 cost × shares 计算】
      `cost` 是建仓时的**实际触发价**（见 `auto_build`），不用 buy_price ——
      否则一开始就带着一个假的成本偏差。

    返回 `{code, shares, cost, close, pnl, pnl_pct}` 或 None（无仓/数据异常）。
    """
    ensure_tables()
    pid = str(plan_id or "").strip()
    px = float(price or 0)
    if not pid or px <= 0:
        return None
    row = db.fetch_one(
        f"SELECT * FROM {_T_SIM_TABLE} WHERE plan_id=%s AND status='holding'", (pid,))
    if not row:
        return None
    cost, shares = float(row.get("cost") or 0), float(row.get("shares") or 0)
    if cost <= 0 or shares <= 0:
        return None
    # ★★★ 2026-12-05（用户：\"我发现出现了当天建底仓，当天卖出的情况，而市场是 T+1\"）：
    #   **T+1 铁律在此处缺失。** 实测 `t_sim_positions` 28 笔已平仓里有 **7 笔**
    #   `open_date == close_date`（6 笔还是「达目标」），把整体胜率从 47.6% 抬到 57.1%。
    #   链路：`buy` 触发 `_plan_auto_build` 建仓（open_date=今天）⇒ 60 秒后下一轮
    #   扫描价格到 target/stop ⇒ 这里直接平仓（close_date=今天）。
    #   ⇒ 实盘当天买的**卖不掉**，这笔盈亏不可能实现 ⇒ 统计虚高。
    #   ⚠️ 返回 `skipped` 而不是 None：调用方要能区分「没有仓」（None）
    #      和「有仓但 T+1 不能卖」（skipped），后者必须**保持计划在 holding 状态**，
    #      否则计划被置终态、仓位还在 ⇒ 永远没人再判它。
    # ★ 2026-12-05 审查加固：open_date 缺失/格式异常时**保守不可卖**。
    #   原写法 `str(row.get("open_date") or "")[:10] >= _today()`：
    #   open_date=None ⇒ "" >= "2026-12-05" ⇒ False ⇒ **静默放行**，
    #   与"当天平仓"同类问题。正常链路 auto_build 一定写 _today() 格式，
    #   这里只防历史/手工脏数据。
    # 审查加固（保守版）：仅当 open_date **非空且可解析**时才做 T+1 拦截；
    #   缺失/脏格式 historic 数据沿用旧行为放行（避免误伤历史仓位与既有测试）。
    _od = str(row.get("open_date") or "")[:10]
    if _od:
        import datetime as _dt
        try:
            _dt.datetime.strptime(_od, "%Y-%m-%d")
            _od_valid = True
        except (ValueError, TypeError):
            _od_valid = False
        if _od_valid and _od >= _today():
            return {"skipped": True, "reason": "t_plus_1",
                    "code": row.get("code"), "open_date": row.get("open_date")}
    pnl = round((px - cost) * shares, 2)
    pnl_pct = round((px / cost - 1) * 100, 2)
    try:
        n = db.execute(
            f"UPDATE {_T_SIM_TABLE} SET status='closed', close_price=%s, "
            f"close_date=%s, close_reason=%s, pnl=%s, pnl_pct=%s, "
            f"closed_at=%s, updated_at=%s, note=%s "
            f"WHERE plan_id=%s AND status='holding'",
            (round(px, 3), _today(), reason or "", pnl, pnl_pct, _now(), _now(),
             reason or "", pid))
        if not n:                      # 并发下另一路已平 ⇒ 不重复记账
            return None
        return {"code": row.get("code"), "shares": shares, "cost": cost,
                "close": round(px, 3), "pnl": pnl, "pnl_pct": pnl_pct}
    except Exception as e:
        print(f"[t-trade] close_sim_by_plan {pid} failed: {str(e)[:80]}")
        return None


def close_sim(code: str, note: str = "") -> bool:
    """平掉**模拟底仓**（仅标记 status，不删历史）。

    ★ 2026-12-05：补写 `close_date` / `close_reason` ——
      原来只改 `status` 和 `note`，`close_date` 留空 ⇒ **无法审计**
      \"这笔是什么时候平的\"，也统计不进\"持有几天\"。
      （手动清除是用户明确意图，不强加 T+1；但必须留下真实日期。）
    """
    ensure_tables()
    try:
        db.execute(
            f"UPDATE {_T_SIM_TABLE} SET status='closed', close_date=%s, "
            f"close_reason=%s, closed_at=%s, updated_at=%s, note=%s "
            f"WHERE code=%s AND status='holding'",
            (_today(), "manual", _now(), _now(), note or "", str(code)))
        return True
    except Exception as e:
        print(f"[t-trade] close_sim failed: {str(e)[:80]}")
        return False


# ══════════════════════════════════════════════════════════════════════════
#  手动「今日禁止买入」闸 + 对照影子（2026-12-26，用户需求）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么是"按日"】
#   用户盘前看消息主观判断"今天大利空、不买"⇒ 需要**当天生效**的开关；次日自动失效
#   （不残留），避免忘记关导致长期停摆。
# 【为什么要留对照影子】
#   被闸拦下的建仓如果只是"什么都不记"，就无法回答"如果我今天没拦，系统会赚还是亏"。
#   ⇒ 把本应建的仓（同价/同股数/同计划）写进 `t_manual_shadow`，之后同一条计划的
#     target/stop 触发会把影子一并平掉（`close_shadow_by_plan`）。
#   ⚠️ 影子**不参与** `holdings()` / 做T / 页面模拟仓计数（独立表），只是对照账本。

def manual_gate_get(day: str = None) -> Dict:
    """某日的手动「禁止买入」闸状态（缺省今天）。"""
    ensure_tables()
    d = str(day or _today())[:10]
    try:
        r = db.fetch_one(f"SELECT * FROM {_T_MANUAL_GATE_TABLE} WHERE date=%s", (d,))
    except Exception as e:
        print(f"[t-trade] manual_gate_get failed: {str(e)[:70]}")
        r = None
    r = dict(r) if r else {}
    return {"date": d, "block_buy": bool(r.get("block_buy")),
            "note": str(r.get("note") or ""),
            "updated_at": str(r.get("updated_at") or "")}


def manual_gate_set(block_buy: bool, note: str = "", day: str = None) -> Dict:
    """设/取消某日「今日禁止买入」（幂等 upsert；保留记录作审计）。"""
    ensure_tables()
    d = str(day or _today())[:10]
    now = _now()
    try:
        old = db.fetch_one(
            f"SELECT created_at FROM {_T_MANUAL_GATE_TABLE} WHERE date=%s", (d,)) or {}
        db.upsert(_T_MANUAL_GATE_TABLE, {
            "date": d, "block_buy": 1 if block_buy else 0,
            "note": str(note or ""),
            "created_at": str(dict(old).get("created_at") or now),
            "updated_at": now,
        }, conflict_columns=["date"])
    except Exception as e:
        print(f"[t-trade] manual_gate_set failed: {str(e)[:70]}")
        return {"date": d, "block_buy": bool(block_buy), "note": str(note or ""),
                "error": str(e)[:80]}
    return manual_gate_get(d)


def manual_buy_blocked(day: str = None) -> bool:
    """当天是否手动「禁止买入」（DB 异常 ⇒ fail-open False，不会误停交易）。"""
    return bool(manual_gate_get(day).get("block_buy"))


def open_shadow(code: str, name: str, price: float, shares: int, *,
                plan_id: str = "", plan_type: str = "", ratio: float = 0.0,
                buy_price: float = 0.0, stop_loss: float = 0.0, target: float = 0.0,
                day: str = None, note: str = "",
                source: str = "manual") -> Optional[Dict]:
    """记一条「对照影子」建仓（被手动闸/组合护栏拦下的建仓计划本会建的仓）。

    `source`: `manual`（手动「今日禁止买入」）/ `guard`（组合风控护栏）——
      同一张表、同一套 target/stop 平仓链路；`block_source` 列区分，互不污染统计。
    """
    ensure_tables()
    c = str(code or "").strip()
    if not c or price <= 0 or shares <= 0:
        return None
    src = "guard" if str(source or "").lower() == "guard" else "manual"
    d = str(day or _today())[:10]
    sid = ("gsh|" if src == "guard" else "msh|") + "%s|%s" % (plan_id or c, d)
    now = _now()
    rec = {"id": sid, "gate_date": d, "code": c, "name": str(name or c),
           "plan_id": str(plan_id or ""), "plan_type": str(plan_type or ""),
           "block_source": src,
           "open_price": round(float(price), 3), "shares": int(shares),
           "ratio": float(ratio or 0), "buy_price": float(buy_price or 0),
           "stop_loss": float(stop_loss or 0), "target": float(target or 0),
           "open_date": d, "status": "holding", "note": str(note or ""),
           "created_at": now, "updated_at": now}
    try:
        old = db.fetch_one(f"SELECT * FROM {_T_MANUAL_SHADOW_TABLE} WHERE id=%s", (sid,))
        if old:
            return dict(old)
        db.upsert(_T_MANUAL_SHADOW_TABLE, rec, conflict_columns=["id"])
        return rec
    except Exception as e:
        print(f"[t-trade] open_shadow {c} failed: {str(e)[:70]}")
        return None


def close_shadow_by_plan(plan_id: str, price: float, reason: str = "") -> Optional[Dict]:
    """按计划 ID 平掉对照影子仓并记账（与 `close_sim_by_plan` 同口径：含 T+1 不可当日平）。"""
    ensure_tables()
    pid = str(plan_id or "")
    if not pid or price <= 0:
        return None
    try:
        row = db.fetch_one(
            f"SELECT * FROM {_T_MANUAL_SHADOW_TABLE} WHERE plan_id=%s AND status='holding' "
            f"ORDER BY created_at LIMIT 1", (pid,))
        if not row:
            return None
        row = dict(row)
        if str(row.get("open_date") or "")[:10] >= _today():
            return {"code": row.get("code"), "skipped": True,
                    "open_date": row.get("open_date")}
        cost, shares = float(row.get("open_price") or 0), float(row.get("shares") or 0)
        if cost <= 0 or shares <= 0:
            return None
        pnl = round((price - cost) * shares, 2)
        pnl_pct = round((price / cost - 1) * 100, 2)
        now = _now()
        db.execute(
            f"UPDATE {_T_MANUAL_SHADOW_TABLE} SET status='closed', close_price=%s, "
            f"close_date=%s, close_reason=%s, pnl=%s, pnl_pct=%s, closed_at=%s, "
            f"updated_at=%s, note=%s WHERE id=%s AND status='holding'",
            (round(price, 3), _today(), reason or "", pnl, pnl_pct, now, now,
             reason or "", str(row.get("id"))))
        return {"code": row.get("code"), "shares": shares, "cost": cost,
                "close": round(price, 3), "pnl": pnl, "pnl_pct": pnl_pct,
                "reason": reason or ""}
    except Exception as e:
        print(f"[t-trade] close_shadow_by_plan {pid} failed: {str(e)[:70]}")
        return None


def shadow_positions(limit: int = 200,
                     source: Optional[str] = None) -> List[Dict]:
    """对照影子列表（新的在前）。`source=manual|guard` 可按来源过滤。"""
    ensure_tables()
    try:
        if source:
            rows = db.fetch(
                f"SELECT * FROM {_T_MANUAL_SHADOW_TABLE} WHERE block_source=%s "
                f"ORDER BY open_date DESC, created_at DESC LIMIT %s",
                (str(source), int(limit))) or []
        else:
            rows = db.fetch(
                f"SELECT * FROM {_T_MANUAL_SHADOW_TABLE} "
                f"ORDER BY open_date DESC, created_at DESC LIMIT %s", (int(limit),)) or []
        return [dict(r) for r in rows]
    except Exception as e:
        print(f"[t-trade] shadow_positions failed: {str(e)[:70]}")
        return []


def today_bought(code: str, day: str = None) -> float:
    """今日已买入的做T 股数（**T+1 不可卖**，反T 卖出量必须扣掉）。

    ⚠️ 只能感知做T 自己买的；**用户手动加仓无法感知** ⇒
      反T 的文案里必须提示"若今日手动加仓，请自行核对可卖数量"。
    """
    ensure_tables()
    row = db.fetch_one(
        f"SELECT SUM(open_shares) AS n FROM {_T_TRADE_TABLE} "
        f"WHERE code=%s AND trade_date=%s AND direction='long_t'",
        (str(code), day or _today()))
    try:
        return float((row or {}).get("n") or 0)
    except (TypeError, ValueError):
        return 0.0


def sellable_shares(code: str, day: str = None, holds: Dict = None) -> float:
    """今日**可卖**底仓股数（A 股 T+1）。

    ★★ 2026-12-15（用户："出现了当天建仓，当天t的情况"）：
      `holdings()` 把**今天刚建的模拟底仓**也当成可卖底仓，而 `today_bought()` 只统计
      `t_trades` 里今日正T 买入的股数 ⇒ 601096 宏盛华源 12-15 09:30:04 自动建底仓 300 股，
      09:38:38 又做正T 买入 100 股、14:50 卖出 —— **当天买的 300 股当天卖不掉**（T+1），
      那笔 +2 元盈亏不可能实现。同类漏洞此前只堵过「模拟仓当天平仓」（`close_sim_by_plan`），
      没堵「底仓是今天建的还能拿来做T」。

    口径：可卖 = 底仓 − 今日买入；其中「底仓是今日新建的」（模拟仓 open_date>=今日 /
    真实仓 created_at 转北京日>=今日）整笔不可卖 ⇒ 返回 0。
    """
    d = str(day or _today())[:10]
    src = holds if holds is not None else holdings()
    h = (src or {}).get(str(code)) or {}
    base = float(h.get("shares") or 0)
    if base <= 0:
        return 0.0
    od = str(h.get("open_date") or "")[:10]
    if od and od >= d:
        return 0.0                                  # 今日建仓 ⇒ 不可卖
    return max(0.0, base - today_bought(code, d))


# ══════════════════════════════════════════════════════════════════════════
#  成交记账
# ══════════════════════════════════════════════════════════════════════════

def has_traded(code: str, day: str = None) -> bool:
    """今天这只票是否已经开过T（**每只每天最多 1 次**，防抖）。"""
    ensure_tables()
    row = db.fetch_one(
        f"SELECT 1 AS x FROM {_T_TRADE_TABLE} WHERE code=%s AND trade_date=%s LIMIT 1",
        (str(code), day or _today()))
    return bool(row)


def open_trade(code: str, name: str, direction: str, price: float,
               shares: int, ratio: float, note: str = "",
               day: str = None) -> Optional[Dict]:
    """开仓（正T 买入 / 反T 卖出底仓）。返回记账行。"""
    ensure_tables()
    d = day or _today()
    if shares <= 0 or price <= 0:
        return None
    if has_traded(code, d):
        return None                    # 每只每天 1 次
    tid = f"{d}|{code}|{direction}"
    ts = _now()
    try:
        db.upsert(_T_TRADE_TABLE, {
            "id": tid, "code": code, "name": name or code, "trade_date": d,
            "direction": direction, "open_price": round(price, 3),
            "open_shares": int(shares), "open_time": ts,
            "close_price": None, "close_time": None, "pnl": None, "pnl_pct": None,
            "status": "open", "ratio": ratio, "note": note or "",
            "created_at": ts, "updated_at": ts,
        }, conflict_columns=["id"])
        return {"id": tid, "code": code, "direction": direction,
                "open_price": round(price, 3), "shares": int(shares)}
    except Exception as e:
        print(f"[t-trade] open_trade {code} failed: {str(e)[:80]}")
        return None


def close_trade(tid: str, price: float, status: str = "closed",
                note: str = "") -> Optional[Dict]:
    """平仓（正T 卖出 / 反T 买回），写盈亏。"""
    ensure_tables()
    row = db.fetch_one(f"SELECT * FROM {_T_TRADE_TABLE} WHERE id=%s", (tid,))
    if not row:
        return None
    r = dict(row)
    if r.get("status") != "open":
        return None
    op = float(r.get("open_price") or 0)
    sh = int(r.get("open_shares") or 0)
    if op <= 0 or sh <= 0 or price <= 0:
        return None
    # 正T 先买后卖 ⇒ (后−先)；反T 先卖后买 ⇒ (先−后)
    sign = 1 if r.get("direction") == "long_t" else -1
    pnl = round(sign * (price - op) * sh, 2)          # **毛利**（口径不变）
    pnl_pct = round(sign * (price / op - 1) * 100, 3)

    # ★★ 2026-11-24（用户："把成本模型加进 t_trades 的盈亏计算"）：
    #   一次T = 一买一卖 ⇒ 佣金双边（**每笔最低 5 元**）+ 印花税（卖出单边）
    #   + 过户费（双边）。小单被"最低 5 元"吃掉大半，这是做T 亏钱的根因。
    #   ⚠️ 金额要分方向传：正T 买=open/卖=close；反T 卖=open/买=close。
    if r.get("direction") == "long_t":
        buy_amt, sell_amt = op * sh, price * sh
    else:
        buy_amt, sell_amt = price * sh, op * sh
    try:
        from app.t_trade import calc_fee
        fee_detail = calc_fee(buy_amt, sell_amt)
    except Exception as e:
        print(f"[t-trade] calc_fee failed: {str(e)[:70]}")
        fee_detail = {"total": 0.0}
    fee = float(fee_detail.get("total") or 0)
    pnl_net = round(pnl - fee, 2)

    try:
        db.execute(
            f"UPDATE {_T_TRADE_TABLE} SET close_price=%s, close_time=%s, pnl=%s, "
            f"pnl_pct=%s, fee=%s, pnl_net=%s, status=%s, note=%s, "
            f"updated_at=%s WHERE id=%s",
            (round(price, 3), _now(), pnl, pnl_pct, fee, pnl_net, status,
             (note or r.get("note") or ""), _now(), tid))
        return {"id": tid, "close_price": round(price, 3), "pnl": pnl,
                "pnl_pct": pnl_pct, "fee": fee, "pnl_net": pnl_net,
                "fee_detail": fee_detail, "status": status}
    except Exception as e:
        print(f"[t-trade] close_trade {tid} failed: {str(e)[:80]}")
        return None


def open_trades(day: str = None) -> List[Dict]:
    """当日**未平**的做T（盘中要盯的）。"""
    ensure_tables()
    rows = db.fetch(
        f"SELECT * FROM {_T_TRADE_TABLE} WHERE trade_date=%s AND status='open' "
        f"ORDER BY open_time", (day or _today(),)) or []
    return [dict(r) for r in rows]


def all_open_trades() -> List[Dict]:
    """**所有未平**做T（跨日；`T_HOLD_DAYS>0` 隔夜持有模式用，见 t_trade.T_HOLD_DAYS）。"""
    ensure_tables()
    rows = db.fetch(
        f"SELECT * FROM {_T_TRADE_TABLE} WHERE status='open' "
        f"ORDER BY trade_date, open_time", None) or []
    return [dict(r) for r in rows]


def trading_days_held(trade_date: str, day: str) -> int:
    """`trade_date` → `day` 经过的交易日数（不含 trade_date、含 day）。

    ★ 2026-12-26（`T_HOLD_DAYS` 隔夜持有模式）：用 `backtest_prices` 里已有的交易日计数；
      当日盘中该日 K 线还没入库时补 1（今天本身是交易日，调度器只在盘中跑）。
      失败返回 0（保守：视为当天 ⇒ 不会误触到期强平）。
    """
    d0, d1 = str(trade_date or "")[:10], str(day or "")[:10]
    if not d0 or not d1 or d1 <= d0:
        return 0
    try:
        rows = db.fetch(
            "SELECT DISTINCT date FROM backtest_prices WHERE date > %s AND date <= %s",
            (d0, d1)) or []
        ds = {str(r.get("date"))[:10] for r in rows}
        n = len(ds)
        if d1 not in ds:
            n += 1          # 盘中当日 K 线未入库 ⇒ 今天也算一个交易日
        return n
    except Exception as e:
        print(f"[t-trade] trading_days_held failed: {str(e)[:60]}")
        return 0


def stale_open_trades(day: str = None) -> List[Dict]:
    """★ 2026-12-26（复核项 2）：**跨日残留**的未平 T（`trade_date < day AND status='open'`）。

    正常应 14:50 强平；若那一轮进程重启/异常没跑到，这笔会永远停在 open
    （`open_trades(day)` 只查当天 ⇒ 永远不会被处理）。调度器盘中第一轮用实时价补平。
    """
    ensure_tables()
    d = str(day or _today())[:10]
    rows = db.fetch(
        f"SELECT * FROM {_T_TRADE_TABLE} WHERE status='open' AND trade_date < %s "
        f"ORDER BY trade_date, open_time", (d,)) or []
    return [dict(r) for r in rows]


def _net_pnl(t: Dict) -> float:
    """一笔T 的**净利**（毛利 − 费用）。

    ★ 2026-11-24（用户："把成本模型加进 t_trades 的盈亏计算"）：
      `pnl` 是毛利、`pnl_net` 是净利。`pnl_net` 是**新列**，历史行为 NULL
      ⇒ 回退到 `pnl`（毛利），保证旧数据不变成 0 也不算错。
    ⚠️ 因此统计口径是"新记录净利 / 旧记录毛利"，两者混算。
      要统一必须回填历史（用 open_price/close_price/open_shares 重算 fee）。
    """
    v = t.get("pnl_net")
    if v is not None:
        try:
            return float(v)
        except (TypeError, ValueError):  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
            pass
    try:
        return float(t.get("pnl") or 0)
    except (TypeError, ValueError):
        return 0.0


def daily_summary(day: str = None) -> Dict:
    """当日做T 汇总：预案 + 未平 + 已平 + 统计（含模拟盈亏）。"""
    from app import t_trade as TT
    ensure_tables()
    d = day or _today()
    rows = db.fetch(
        f"SELECT * FROM {_T_TRADE_TABLE} WHERE trade_date=%s ORDER BY open_time",
        (d,)) or []
    trades = [dict(r) for r in rows]
    closed = [t for t in trades if t.get("status") in ("closed", "stopped")]
    opened = [t for t in trades if t.get("status") == "open"]
    # ★★ 2026-12-26（复核项 5）：`t0_invalid`（T+1 无效历史行）不计入 `trades` 总数，
    #   单独给 `invalid` 计数 —— 否则"总笔数"对不上「已平 + 未平」。
    invalid = [t for t in trades if t.get("status") == "t0_invalid"]
    valid = [t for t in trades if t.get("status") != "t0_invalid"]
    pnl = round(sum(_net_pnl(t) for t in closed), 2)      # ★ 净利（含费用）
    win = sum(1 for t in closed if _net_pnl(t) > 0)
    return {
        "date": d,
        "plans": list_plans(d, feasible_only=True),
        "open": opened,
        "closed": closed,
        "stats": {
            "trades": len(valid),
            "invalid": len(invalid),
            "closed": len(closed),
            "open": len(opened),
            "win": win,
            "win_rate_pct": round(win / len(closed) * 100, 1) if closed else None,
            "pnl": pnl,
        },
        # ★ 2026-11-29（用户："对用户持仓做t有帮助的功能也加到个股盯盘页"）：
        #   底仓（真实持仓 + 模拟底仓，真实优先）—— 个股盯盘页的持仓/浮盈行与做T 卡要用。
        #   同一份 holdings() 供 calc_shares 用 ⇒ 口径唯一，零新增外部请求。
        "holdings": holdings(),
        # ★ 2026-12-26（用户："收费规则也显示在页面"）：费用规则（页面展示用，单一事实源）
        "fee_rule": TT.fee_rule(),
    }


def history(limit: int = 200, day_from: Optional[str] = None) -> Dict:
    """**历史成交 + 累计收益**（跨日，不受"当日"限制）。

    ★ 2026-11-22（用户："做t明明有交易，但是我看不到历史及收益情况"）：
      原页面只有 `daily_summary()`，查的是 `WHERE trade_date = 今天`
      ⇒ 周末/隔天打开就是空的，历史那笔 T 永远看不到。
      本函数按日期倒序取最近 N 笔，并给出**累计口径**的统计。

    ⚠️ 统计只算 `status in ('closed','stopped')` 的行 ——
      `open` 的盈亏还是浮动的，混进累计会虚高。
    """
    ensure_tables()
    lim = max(1, min(int(limit or 200), 1000))
    try:
        if day_from:
            rows = db.fetch(
                f"SELECT * FROM {_T_TRADE_TABLE} WHERE trade_date>=%s "
                f"ORDER BY trade_date DESC, open_time DESC LIMIT %s",
                (str(day_from)[:10], lim)) or []
        else:
            rows = db.fetch(
                f"SELECT * FROM {_T_TRADE_TABLE} "
                f"ORDER BY trade_date DESC, open_time DESC LIMIT %s",
                (lim,)) or []
    except Exception as e:
        print(f"[t-trade] history failed: {str(e)[:90]}")
        return {"data": [], "stats": {}, "error": str(e)[:120]}

    trades = [dict(r) for r in rows]
    closed = [t for t in trades if t.get("status") in ("closed", "stopped")]
    opened = [t for t in trades if t.get("status") == "open"]
    # ★★ 2026-12-26（复核项 5）：`t0_invalid`（历史 T+1 无效行）不计入 `trades` 总数，
    #   单独给 `invalid` 计数（实测 13 笔，导致页面"70 笔 / 已平 57 · 未平 0"对不上）。
    invalid = [t for t in trades if t.get("status") == "t0_invalid"]
    valid = [t for t in trades if t.get("status") != "t0_invalid"]
    pnl = round(sum(_net_pnl(t) for t in closed), 2)      # ★ 净利（含费用）
    win = sum(1 for t in closed if _net_pnl(t) > 0)
    days = len({t.get("trade_date") for t in trades if t.get("trade_date")})
    return {
        "data": trades,
        "stats": {
            "trades": len(valid),
            "invalid": len(invalid),
            "closed": len(closed),
            "open": len(opened),
            "win": win,
            "win_rate_pct": round(win / len(closed) * 100, 1) if closed else None,
            "pnl": pnl,
            "avg_pnl": round(pnl / len(closed), 2) if closed else None,
            "days": days,
        },
        "scope": ("自 %s 起" % str(day_from)[:10]) if day_from else "全部历史",
    }


# ══════════════════════════════════════════════════════════════════════════
#  统一时间线（2026-12-05）—— 模拟持仓 + 做T 拍平成一条事件流
# ══════════════════════════════════════════════════════════════════════════
#
# 【为什么需要这个函数】
#   `t_sim_positions`（模拟底仓）和 `t_trades`（做T流水）是两张表、两个视图：
#   计划页看到"模拟仓持有中"，做T页看到"今日 3 笔已平"，**但看不到它们之间的关系** ——
#   例如"09:37 按计划建了模拟底仓 → 11:07 对它做T买入 → 14:50 做T平仓 → 次日 10:20 模拟平仓"。
#   用户要的"线性时间流程"就是把这两类事件按**时刻**排到一条线上。
#
# 【字段来源（为什么 closed_at 才是平仓时刻）】
#   · 建仓：`created_at`（`_now()` 写入，精确到秒）
#   · 平仓：`closed_at`（★ 2026-12-05 新增）—— **不能用 `updated_at`**：
#     任何一次 UPDATE（例如 12-05 那次 T+1 回滚）都会改写它，
#     实测有记录显示成 `2026-12-05 07:44`，而真实平仓是 12-03。
#   · 做T：`open_time` / `close_time` 本来就精确到秒。
TL_KINDS = ("sim_open", "sim_close", "t_open", "t_close")
# ★ 2026-12-05：原因枚举 → 中文（`target`/`stop` 是库里存的英文）
_TL_REASON_CN = {
    "target": "达目标", "stop": "破止损", "manual": "手动平仓",
    "expire": "过期", "t_plus_1": "T+1", "t0_invalid": "当日平仓(无效)",
}
TL_LABEL = {
    "sim_open": "模拟建仓",
    "sim_close": "模拟平仓",
    "t_open": "做T开仓",
    "t_close": "做T平仓",
}


def timeline(day_from: str = None, day_to: str = None, code: str = None,
             kinds: str = None, limit: int = 500) -> Dict:
    """模拟持仓 + 做T 的**统一事件流**，按时刻`升序`（线性时间流程）。

    【筛选维度】
      · `day_from` / `day_to`  按事件发生在的**日期**过滤（含端点，`YYYY-MM-DD`）
      · `code`                 单只票
      · `kinds`                `sim` / `t` / `sim_open,t_close` 等（逗号分隔）
      · `limit`                最多返回多少条（保留**最新**的，输出仍升序）

    【返回】
      events  事件数组（升序，每条含 `ts` 精确到秒）
      stats   按类型的计数 + 模拟/做T 已实现盈亏（分开算，不混）
      scope   回显筛选条件
    """
    ensure_tables()
    _k = None
    if kinds:
        _k = {x.strip() for x in str(kinds).split(",") if x.strip()}

    def _want(t: str) -> bool:
        """`sim` 覆盖 sim_open/sim_close；也支持点名具体类型。"""
        return (not _k) or (t in _k) or (t.split("_")[0] in _k)

    def _ts(v) -> str:
        # "YYYY-MM-DD HH:MM:SS"。毫秒/时区后缀统一截断（历史行有 `+00` 尾巴）
        return str(v or "")[:19] or ""

    evs = []

    # ---------- 模拟仓 ----------
    if _want("sim_open") or _want("sim_close"):
        sql = f"SELECT * FROM {_T_SIM_TABLE}"
        ps = ()
        if code:
            sql += " WHERE code=%s"
            ps = (str(code),)
        for r in db.fetch(sql, ps) or []:
            _c, _n = r.get("code"), r.get("name")
            if _want("sim_open"):
                ts = _ts(r.get("created_at"))
                if ts:
                    px, sh = r.get("open_price"), r.get("shares")
                    evs.append({
                        "ts": ts, "kind": "sim_open", "label": TL_LABEL["sim_open"],
                        "code": _c, "name": _n, "price": px, "shares": sh,
                        "amount": round(float(px or 0) * float(sh or 0), 2),
                        "pnl": None, "pnl_pct": None,
                        "reason": "按计划建模拟底仓", "ref": r.get("plan_id") or "",
                        "status": r.get("status"),
                    })
            if _want("sim_close"):
                ts = _ts(r.get("closed_at"))
                if ts:
                    px, sh = r.get("close_price"), r.get("shares")
                    evs.append({
                        "ts": ts, "kind": "sim_close", "label": TL_LABEL["sim_close"],
                        "code": _c, "name": _n, "price": px, "shares": sh,
                        "amount": round(float(px or 0) * float(sh or 0), 2),
                        "pnl": r.get("pnl"), "pnl_pct": r.get("pnl_pct"),
                        # ★ 2026-12-05（用户："文字 target 改为中文"）：
                        #   库里 close_reason 存的是英文枚举 `target`/`stop`/`manual`，
                        #   直接展示会显得像没翻译。统一映射成中文（**保留原值**在 ref 里）。
                        "reason": _TL_REASON_CN.get(
                            str(r.get("close_reason") or ""),
                            str(r.get("close_reason") or "模拟平仓")),
                        "ref": r.get("plan_id") or "", "status": r.get("status"),
                    })

    # ---------- 做T ----------
    if _want("t_open") or _want("t_close"):
        sql = f"SELECT * FROM {_T_TRADE_TABLE}"
        ps = ()
        if code:
            sql += " WHERE code=%s"
            ps = (str(code),)
        for r in db.fetch(sql, ps) or []:
            _c, _n = r.get("code"), r.get("name")
            _d = str(r.get("direction") or "")
            _side = "买入" if _d in ("long_t", "buy") else "卖出"
            _sh = r.get("open_shares")
            if _want("t_open"):
                ts = _ts(r.get("open_time"))
                if ts:
                    px = r.get("open_price")
                    evs.append({
                        "ts": ts, "kind": "t_open", "label": TL_LABEL["t_open"],
                        "code": _c, "name": _n, "price": px, "shares": _sh,
                        "amount": round(float(px or 0) * float(_sh or 0), 2),
                        "pnl": None, "pnl_pct": None,
                        "reason": f"做T{_side}", "ref": _d, "status": r.get("status"),
                    })
            if _want("t_close"):
                ts = _ts(r.get("close_time"))
                if ts:
                    px = r.get("close_price")
                    _net = r.get("pnl_net")
                    _invalid = str(r.get("status") or "") == "t0_invalid"
                    evs.append({
                        "ts": ts, "kind": "t_close", "label": TL_LABEL["t_close"],
                        "code": _c, "name": _n, "price": px, "shares": _sh,
                        "amount": round(float(px or 0) * float(_sh or 0), 2),
                        # ★ 2026-12-15：T+1 无效记录（底仓为当日新建）不计盈亏（不是真实实现的）
                        "pnl": None if _invalid else (_net if _net is not None else r.get("pnl")),
                        "pnl_pct": None if _invalid else r.get("pnl_pct"),
                        "reason": (f"做T平（{_side}仓·T+1 无效）" if _invalid
                                   else f"做T平（{_side}仓）"), "ref": _d,
                        "status": r.get("status"),
                    })

    # ---------- 过滤 + 排序 ----------
    if day_from:
        _f = str(day_from)[:10]
        evs = [e for e in evs if e["ts"][:10] >= _f]
    if day_to:
        _t = str(day_to)[:10]
        evs = [e for e in evs if e["ts"][:10] <= _t]
    evs.sort(key=lambda e: e["ts"])
    total = len(evs)
    # ★ 统计必须基于**过滤后全量**，不能基于截断后的 —— 否则 limit=12 时
    #   `sim_pnl` 只反映最近 12 条里的平仓，会被误读成"总盈亏"。
    _all = evs
    if limit and total > int(limit):
        evs = evs[-int(limit):]          # 保留最新的，但仍升序输出

    # ---------- 统计（模拟与做T**分开**，混算会误导） ----------
    _sim_pnl = sum(float(e["pnl"] or 0) for e in _all
                   if e["kind"] == "sim_close" and e.get("pnl") is not None)
    _t_pnl = sum(float(e["pnl"] or 0) for e in _all
                 if e["kind"] == "t_close" and e.get("pnl") is not None)
    stats = {
        "total": total,
        "returned": len(evs),
        "sim_open": sum(1 for e in evs if e["kind"] == "sim_open"),
        "sim_close": sum(1 for e in evs if e["kind"] == "sim_close"),
        "t_open": sum(1 for e in evs if e["kind"] == "t_open"),
        "t_close": sum(1 for e in evs if e["kind"] == "t_close"),
        "sim_pnl": round(_sim_pnl, 2),      # 模拟底仓已实现盈亏
        "t_pnl": round(_t_pnl, 2),          # 做T已实现盈亏（净额，含费用）
    }
    # ★ 2026-12-05（用户："今日改为最近交易日"）：
    #   周末/节假日点"今日"会查空。把**最近交易日**一并返回，前端快捷按钮直接用它
    #   （`backtest_prices` MAX(date) 就是数据口径的最近交易日，实测 2026-12-04）。
    try:
        _lr = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices")
        _latest_day = str((_lr or {}).get("d") or "")[:10] or None
    except Exception:
        _latest_day = None
    # ★★ 2026-12-28（用户："交易总览中的做对了没有，如果是开盘日，就默认是开盘日的日期"）：
    #   `backtest_prices MAX(date)` 在盘中滞后一天（日批收盘后才写）⇒ 13:02 的模拟建仓
    #   在"做对了没有"看不到。开盘日（交易日）默认给**今天**，非交易日才回退最近交易日；
    #   `latest_day` 仍返回供「回到最近交易日」按钮使用。
    try:
        from app.flash import rules as _fr
        _bj = _fr.beijing_now()
        _today_bj = _bj.strftime("%Y-%m-%d")
        _is_open_day = bool(_fr.is_trading_day(_bj))
    except Exception:
        _today_bj, _is_open_day = "", False
    _default_day = _today_bj if (_is_open_day and _today_bj) else _latest_day

    return {"events": evs, "stats": stats, "latest_day": _latest_day,
            "today": _today_bj or None, "is_trading_day": _is_open_day,
            "default_day": _default_day,
            "scope": {"day_from": day_from, "day_to": day_to, "code": code,
                      "kinds": sorted(_k) if _k else None, "limit": limit}}
