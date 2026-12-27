# -*- coding: utf-8 -*-
"""
系统状态路由：数据新鲜度仪表盘（GET /api/system/status）

把"每类数据最后更新到什么时候"聚成一个接口——盘后任务链 17 个环节，
哪个环节断了这里一眼可见（2026-09-06 深市两融滞后、东财封禁等问题的运维出口）。

新鲜度判定（交易日感知）：
  ok      数据日期 = 最近交易日（盘后任务当日出即 ok）
  stale   落后最近交易日 1-2 个交易日（可能数据源滞后，如深市两融）
  missing 无数据 或 落后 ≥3 个交易日（任务链断了，需排查）
"""

from collections import deque
from datetime import datetime, timedelta, timezone
from itertools import islice
import os
import sys
import threading
from typing import Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query

from app.auth import get_current_user
from app.database import db

router = APIRouter()


# ══════════════════════════════════════════════════════════════════════════
#  日批完成回调（2026-09-26，用户："我的方案是日批 actions 完成的时候发到企微"）
#  POST /api/system/batch-done   —— **不走 JWT**（调用方是 GitHub Actions，无用户态）
#
#  ★ 为什么是"回调"而不是"后端轮询"：用户明确要求**事件驱动**。
#    演进留档：① 前端页面自己重试 → 用户否决"不要让页面自己等"；
#              ② 后端每 5 分钟轮询三表 → 用户否决"而不是轮询的方式"；
#              ③ 本接口 = 由 `daily-batch.yml` 跑完后主动调用 ⇒ 通知时刻 = 完成时刻、零轮询。
#  ★ 鉴权：共享密钥 `BATCH_CALLBACK_TOKEN`（后端 env 与 GitHub secret 各配一次同一个值）。
#    ⚠️ **未配置该 env 时一律 403**（安全默认）—— 否则任何知道 URL 的人都能刷你的企微。
#  ★ 为什么收到回调还要校验"三源就绪"：Actions 支持 `workflow_dispatch` 指定 `tasks`
#    （只跑局部任务）⇒ 那种回调不该说"复盘就绪"。校验不过**不报错**，只回
#    `ready=false` + 缺失项（Actions 日志里能直接看出原因），且**不标记**，允许补跑后重试。
#  ★ 幂等：`store.mark_schedule_done(task, date_str=day)` 按**日批日**记账
#    ⇒ 同一天补跑多次只推一条（也天然覆盖跨午夜完成的兜底日）。
# ══════════════════════════════════════════════════════════════════════════

_BATCH_TOKEN = os.environ.get("BATCH_CALLBACK_TOKEN", "")
_BJ = timezone(timedelta(hours=8))          # 北京时间（库里的 TEXT 时间列都按它写）

# ★★ 2026-09-26 判据改为「**最新一行是否刚被写入**」（**不再比对日期键**）
#   【为什么必须改】本项目日期键有**两派**（实测确认）：
#     · **运行日派**：`daily_reports.date`（`run_daily_report()` 原用 `_today()`）、
#       `contradictions.date`（`task_contradiction_scan` 原用 `store._today()`）⇒ 休市日也写"当日"；
#     · **交易日派**：`ranking_history.rank_date`（休市日不写）。
#   原判据按**同一个 `day`** 查三表 ⇒ **跨午夜兜底日三表必然对不齐 ⇒ ready=False
#   ⇒ 通知永远发不出**（而兜底日恰恰最需要通知）。
#   ⇒ 改成判"这张表有没有**刚被写入**"：它直接对应"日批刚跑完"，且**完全不依赖日期键语义**。
#   ⚠️ 为什么同时还能挡住"后端自己那条 19:30 日报循环"造成的提前回报：
#     该循环在**读到日报已存在时会跳过**，不会反复写入；且它写的是同一 `daily_reports` 表
#     —— 若它先跑，日批随后会**覆盖**该行（`upsert ... conflict_columns=["date"]`）⇒
#     写入时间随日批刷新 ⇒ 判据仍正确。
_READY_WINDOW_HOURS = float(os.environ.get("BATCH_DONE_WINDOW_HOURS", "6") or 6)

# 判据：三张表各自**最新一行**的写入时间都要落在窗口内（表名/列名硬编码，无注入面）
_READY_CHECKS = (
    ("日报", "daily_reports", "created_at"),
    ("评分快照", "ranking_history", "created_at"),
    ("矛盾扫描", "contradictions", "created_at"),
)


def _to_dt(v):
    """`created_at` → aware datetime。兼容两种列型：TEXT(ISO 带时区) 与 timestamp。"""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=_BJ)
    s = str(v).strip().replace("Z", "+00:00")
    if s.endswith("+00"):              # PostgreSQL timestamptz 输出形如 `…+00`（实测 ranking_history 就是）
        s += ":00"                     # ⚠️ `fromisoformat` 到 3.11 才认 `+00` ⇒ 补成 `+00:00`，兼容更早版本
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=_BJ)
    except Exception:
        return None


def _report_ready_missing() -> list:
    """**尚未就绪**的日批关键项（空列表 = 齐了）。

    判据 = "该表最新一行的写入时间在最近 `_READY_WINDOW_HOURS` 小时内"
    ⇒ **不看日期键**（两派语义都不影响），只回答"日批刚才有没有写这张表"。
    ⚠️ 查询失败按"缺失"处理 —— 宁可晚说"就绪"，也不谎报。
    """
    from app.flash.rules import beijing_now
    cut = beijing_now() - timedelta(hours=_READY_WINDOW_HOURS)
    out = []
    for name, table, col in _READY_CHECKS:
        try:
            row = db.fetch_one(f"SELECT MAX({col}) AS ts FROM {table}")
            ts = _to_dt((row or {}).get("ts"))
            if ts is None or ts < cut:
                out.append(f"{name}(最新写入 {ts or '无'})")
        except Exception as e:
            print(f"[system] batch-done 检查[{name}]失败: {e}")      # ASCII（铁律⑥）
            out.append(name)
    return out


@router.post("/batch-done")
def batch_done(payload: dict = Body(default={}),
               x_batch_token: str = Header(default="")):
    """日批（GitHub Actions）完成回调 ⇒ 推一条企微「复盘已就绪」。当日一次（幂等）。"""
    if not _BATCH_TOKEN or x_batch_token != _BATCH_TOKEN:
        # 不透露细节（不区分"未配置"与"token 不对"，避免探测）
        raise HTTPException(status_code=403, detail="invalid token")
    day = str((payload or {}).get("date") or "").strip()[:10]
    if not day:
        # 兜底日会跨午夜（~00:57 完成）⇒ 用"最近**已完成**交易日"，与日批各任务的日期键同源
        from app.flash.rules import latest_completed_trading_day
        day = str(latest_completed_trading_day())[:10]
    from app.flash import store
    if store.is_schedule_done("batch_done_notify", date_str=day):
        return {"ok": True, "date": day, "skipped": "已在当日通知过"}
    missing = _report_ready_missing()
    if missing:
        # 不推、不标记 ⇒ Actions 日志可见原因，且补跑后仍可重试
        print(f"[system] batch-done 收到但数据未就绪（{day}）缺: {'/'.join(missing)}")  # ASCII
        return {"ok": True, "date": day, "ready": False, "missing": missing}
    md = (f"## 日批完成 · 复盘已就绪（{day}）\n\n"
          "日报 / 评分快照 / 矛盾扫描均已生成 ⇒ 工作台「**复盘**」可以看了：\n"
          "今天什么行情、我做得对不对（执行一致性）、明天要准备什么。\n\n"
          "（本通知由日批跑完后**即时**回调后端发出，不是轮询检测；当日只发这一条。）")
    try:
        from app.flash.wechat import push_markdown_batched
        # force=True：关键通知不受业务推送开关限制；⚠️ 该函数无返回值（内部吞异常）
        push_markdown_batched("日批完成 · 复盘已就绪", md, True)
    except Exception as e:
        print(f"[system] batch-done 推送失败: {e}")                  # ASCII（铁律⑥）
        raise HTTPException(status_code=500, detail=f"推送失败: {e}")
    store.mark_schedule_done("batch_done_notify", date_str=day)
    print(f"[system] 日批完成通知已发（{day}）")                      # ASCII（铁律⑥）
    return {"ok": True, "date": day, "ready": True, "pushed": True}


def _latest_trading_day() -> str:
    """最近交易日（收盘数据 15:30 后才算当日）。"""
    from app.flash.rules import beijing_now
    now = beijing_now()
    d = now.date()
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        d -= timedelta(days=1)
    hol = []
    try:
        from app.flash import rules as _rules
        hol = _rules.HOLIDAYS.get(d.year) or []
    except Exception:
        pass
    while d.weekday() >= 5 or any(s <= (d.month, d.day) <= e for s, e, *_ in hol):
        d -= timedelta(days=1)
    return d.isoformat()


def _trading_days_ago(n: int) -> str:
    d = datetime.strptime(_latest_trading_day(), "%Y-%m-%d").date()
    checked = 0
    while checked < n:
        d -= timedelta(days=1)
        hol = []
        try:
            from app.flash import rules as _rules
            hol = _rules.HOLIDAYS.get(d.year) or []
        except Exception:
            pass
        if d.weekday() < 5 and not any(s <= (d.month, d.day) <= e for s, e, *_ in hol):
            checked += 1
    return d.isoformat()


_SOURCES = [
    # (名称, 查询SQL取最新日期, 预期节奏说明, 容忍滞后交易日数(默认2), sync_meta key(可空))
    #
    # ★★ 2026-10-28（用户："统一改成只认数据自身的 MAX(date)，sync_meta 只作辅助"）：
    #   【铁律】新鲜度**只认数据表自己的日期列**，绝不用 `sync_meta.updated_at` 当"数据新鲜"。
    #     反例（当天真实事故）：`mainflow` 的 sync_meta 写着 `2026-10-27 19:54`（很新），
    #     note 里 `missing=0 / written=0`，而 `mainflow_history` 最新只到 10-23
    #     ⇒ 用 sync_meta 判会显示"新鲜"，用数据自身日期才显示 stale（正确）。
    #   【修一处】`market_snapshot` 原用 `MAX(saved_at)`（**UTC 时间戳**）⇒ `_to_date`
    #     截前 10 位得的是 UTC 日期，北京 00:00-08:00 保存的记录会被算成前一天。
    #     表内本来就有 `data_date`（业务日期）⇒ 改用它。
    #   【sync_key 的用途】只做**反向自检**：今天确实跑过（sync_meta 更新日 = latest），
    #     却查不到今天的数据 ⇒ `suspect`（"跑了但没落库"），比 stale 更能指向真故障。
    ("行情收盘快照", "SELECT MAX(data_date) AS v FROM market_snapshot", "每日 15:05", 2,
     "market_snapshot"),
    ("回测价格库", "SELECT MAX(date) AS v FROM backtest_prices", "每日 15:40", 2, "backfill"),
    ("主力资金流", "SELECT MAX(date) AS v FROM mainflow_history", "日批 mainflow", 2, "mainflow"),
    ("主力行为状态", "SELECT MAX(date) AS v FROM mainforce_state", "日批 19:00 后", 2,
     "mainforce_state"),
    ("龙虎榜", "SELECT MAX(date) AS v FROM lhb_history", "每日 17:45", 2, "lhb"),
    ("评分快照", "SELECT MAX(rank_date) AS v FROM ranking_history", "日批 score_snapshot", 2,
     "score_snapshot"),
    ("消息分快照", "SELECT MAX(snap_date) AS v FROM news_history", "日批 19:20 后", 2,
     "news_snapshot"),
    ("矛盾扫描", "SELECT MAX(date) AS v FROM contradictions", "每日 15:35", 2, "contradiction"),
    ("每日日报", "SELECT MAX(date) AS v FROM daily_reports", "每日 19:30", 2, "daily_report"),
    # ★ 2026-10-28：补两个核心产物（此前**没有任何新鲜度监控**，断了也看不见）
    ("战法扫描", "SELECT MAX(scan_date) AS v FROM strategy_results", "日批 strategy_scan", 2,
     "strategy_scan"),
    ("选股宽表", "SELECT MAX(date) AS v FROM stock_facts_wide", "日批 stock_facts_wide", 2,
     "stock_facts_wide"),
    # 周任务：季度数据周更保活，容忍窗口放宽到 8 个交易日（约两周）
    # ⚠️ 这两项用时间戳而非业务日期：财报/周报本身没有"交易日"语义（周更），
    #    且 `_to_date` 只截日期 ⇒ 容忍窗口 8 天已覆盖时区差，无需改列。
    ("财报扩展(zzshare)", "SELECT MAX(updated_at) AS v FROM stock_finance_zz", "每周一同步", 8,
     "zz_finance"),
    # ★ 2026-09-11：周度回测报告（日批周五生成，正文落库 backtest_reports）
    ("周度回测报告", "SELECT MAX(created_at) AS v FROM backtest_reports", "日批 周五", 8,
     "weekly_report"),
    ("市场状态判定", "SELECT MAX(date) AS v FROM market_regime_history", "每日 15:40", 2,
     "market_regime"),
    # ★ 2026-09-12：交易员决策简报（日批盘后生成 + 企微推送；此前只有前端按需生成）
    ("交易员决策简报", "SELECT MAX(date) AS v FROM trader_briefs", "日批 盘后", 2, "trader_brief"),
    # ★ 2026-10-25：李大霄视角卡（xiaopage LLM 解读**事件推送**落库）。
    # ★ 2026-10-28（用户："盘后也会有更新"）：原按"不定期、滞后 2~7 天常态"给的 15 交易日
    #   容忍，实测基本每交易日都有（10-23 三条 / 10-27 17:00 一条盘后）⇒ 收紧到 5 天，
    #   与 `lidaxiao_views._STALE_DAYS` 同步。断流 = 推送失败（可用卡面「↻ 更新」手动补拉）。
    #   ⚠️ 无 `sync_key`：该表由 prometheus 式的 push/手动 refresh 写入，没有日批任务版本号。
    # ★ 2026-11-22：容忍天数 5 → **3**（与 `lidaxiao_views._STALE_DAYS` 同步）。
    #   用户："李大霄周末会更新视频" ⇒ 用 5 天算，周末断流要等到第 6 天才亮 ⚠；
    #   实测 11-21 之后因 B 站 412 风控断流，按 5 天要拖到 11-26 才告警。
    ("李大霄解读", "SELECT MAX(date) AS v FROM lidaxiao_views", "随B站视频推送/手动补拉", 3,
     None),
    # ★ 2026-10-25：流动性三件套（两融/期指基差/中美利差）日批落库——
    #   两融本身是 T+1 数据（margin_date 列），MAX(date) 取的是落库日
    ("流动性三件套", "SELECT MAX(date) AS v FROM liquidity_daily", "日批 盘后", 2,
     "liquidity_watch"),
]


def _to_date(v) -> Optional[str]:
    if v is None:
        return None
    s = str(v)
    return s[:10] if len(s) >= 10 else s


@router.get("/fuyao-check")
def fuyao_check(user: dict = Depends(get_current_user)) -> Dict:
    """同花顺 fuyao 数据源自检（★ 2026-10-28 接入）。

    【为什么要这个端点】fuyao 是外部依赖，出问题时的第一反应应该是"是它还是我们"。
      本端点逐端点**实测**（tickers / snapshot / 涨停统计 / 交易日历），
      返回可用性、耗时、条数、最近错误与限流冷却剩余秒数 —— 部署后点一次即可确认：
        · 线上从 Render（海外）拉全市场快照要多久（本地实测 2.1s）；
        · Key 是否有效、额度是否被限（`cooldown_left_sec > 0` 说明刚被限流）；
        · 各端点的真实条数（应见 5579 / 5579 / 243）。

    【安全】**不返回 Key**，只回 `key_present`。未配置时给出配置提示，不报 500。
    """
    from app import fuyao
    return fuyao.selfcheck()


@router.get("/runtime-files")
def runtime_files(user: dict = Depends(get_current_user)) -> Dict:
    """运行时「文件型数据」清单与完整性（数据库之外还靠文件的地方）。

    ★ 2026-09-12：浏览器镜像退役（它保护的 9 个文件早已全部迁库、只剩空壳），
      改由本接口 + 启动检查盯着真正还在文件里的数据：
      财经日历 / LLM 用量与日熔断基线 / K线磁盘缓存 / 后端数据包。
      字段：exists 是否存在、ok 内容是否可用、lost（最近 7 天见过但现在没了）、
      last_seen（DB 水位记录的最后一次见到时间）。"""
    from app import data_files
    return data_files.check_all()


@router.get("/status")
def system_status(user: dict = Depends(get_current_user)) -> Dict:
    """数据新鲜度仪表盘：每类数据最后日期 + ok/stale/missing 判定 + 调度器最近运行。"""
    latest = _latest_trading_day()
    t1 = _trading_days_ago(1)
    t2 = _trading_days_ago(2)

    # ★★ 2026-10-28：`sync_meta` 的最近更新日——只作「跑了没落库」的反向自检，
    #   **不参与**新鲜度判定（新鲜度只认数据表自身的日期列，见 `_SOURCES` 注释）。
    #   ⚠️ `updated_at` 列是 **TEXT**（`sync_meta.touch` 写的是**无时区**的 ISO 时间串，
    #      线上 UTC / 本地北京，取决于部署环境）⇒ 两个坑：
    #      ① 不能 `AT TIME ZONE`（text 上无此函数，PG 报 `function timezone(unknown, text)`）；
    #      ② 不能无脑 +8h 转北京（昨天 20:00 会被推成今天 ⇒ **误报** suspect）。
    #      直接取前 10 位最稳：日批在北京 20:xx（UTC 12:xx）跑，前 10 位恒等于当日业务日。
    meta_day = {}
    try:
        for r in db.fetch("SELECT key, substr(updated_at, 1, 10) AS d FROM sync_meta") or []:
            if r.get("key") and r.get("d"):
                meta_day[r["key"]] = str(r["d"])
    except Exception as e:
        print(f"[system_status] sync_meta 自检读取失败（不影响新鲜度判定）: {e}")

    sources = []
    ok_count = 0
    suspect_count = 0
    for name, sql, cadence, *rest in _SOURCES:
        max_lag = rest[0] if rest else 2   # 容忍滞后交易日数（周任务放宽）
        sync_key = rest[1] if len(rest) > 1 else None
        last = None
        try:
            row = db.fetch_one(sql)
            last = _to_date((row or {}).get("v"))
        except Exception as e:
            print(f"[system_status] {name} 查询失败: {e}")
        if not last:
            status, lag = "missing", None
        elif last >= latest:
            status, lag = "ok", 0
        elif max_lag > 2:
            # 低频任务（周同步等）：容忍窗口内一律 ok，不按日频误报 stale
            if last >= _trading_days_ago(max_lag):
                status, lag = "ok", max_lag
            else:
                status = "stale"
                try:
                    lag = (datetime.strptime(latest, "%Y-%m-%d")
                           - datetime.strptime(last, "%Y-%m-%d")).days
                except ValueError:
                    lag = None
        elif last >= t1:
            status, lag = "ok", 1        # 深市两融这类 T+1 滞后属正常
        elif last >= t2:
            status, lag = "stale", 2
        else:
            try:
                lag = (datetime.strptime(latest, "%Y-%m-%d")
                       - datetime.strptime(last, "%Y-%m-%d")).days
            except ValueError:
                lag = None
            status = "stale"

        # ★★ 2026-10-28：「跑了但没落库」的反向自检（今天真实事故的检测器）——
        #   当天 `sync_meta` 已更新（说明任务执行过），数据表却查不到当天
        #   ⇒ 不是"数据源滞后"，是**写库环节失效**（mainflow 曾连续 4 天如此：
        #   note 写着 10-27、`written=0`、表里最新 10-23）。
        #   覆盖 `stale`/`missing` 为 `suspect`（更严重、指向更准），`ok` 不动。
        if status != "ok" and sync_key and meta_day.get(sync_key, "") >= latest:
            status = "suspect"
            suspect_count += 1

        ok_count += 1 if status == "ok" else 0
        sources.append({"name": name, "last": last, "status": status,
                        "lag_days": lag, "cadence": cadence, "sync_key": sync_key})

    # 调度器最近运行时间戳（进程内存，未重启才有）
    sched = {}
    try:
        from app.flash.scheduler import status as sched_status
        raw = dict(sched_status) if sched_status else {}
        sched = {k: v for k, v in raw.items() if k.startswith("last_")}
    except Exception:
        pass

    # ★ 2026-09-28（用户："好几处的时间差 8 小时"）：原 `datetime.now()` 是**服务器本地时间**，
    #   生产上是 **UTC** ⇒ 顶栏「系统状态 · 截至 HH:MM」会少 8 小时（`hhmm(statusTime)`）。
    #   本项目全链路北京时间 ⇒ 改用 `flash.rules.beijing_now`（本文件其它函数已是同样做法）。
    from app.flash.rules import beijing_now, is_trading_day
    # ★ 2026-10-28：`suspect` 必须在摘要里**单独计数**——它和 stale 看起来都是"没数据"，
    #   但成因完全相反（stale=上游没给；suspect=我们跑了却没写进去）⇒ 修复动作也不同。
    summary = f"{ok_count}/{len(sources)} 新鲜"
    if suspect_count:
        summary += f" · {suspect_count} 项跑了没落库"
    # ★ 2026-11-01：今天到底是不是交易日（含法定节假日，走外部交易日历 + 手工兜底）。
    #   前端 `Workbench.isLivePhase()` 用它兜"工作日但休市"——原来只能判周末
    #   ⇒ 国庆/春节期间页面开着仍会 60s/120s 空转轮询（见提交 2da118dd）。
    #   ⚠️ 必须随**首屏**下发：`/system/status` 是顶栏状态条的第一个请求，
    #   而 `/market/emotion` 要等轮询才会有 ⇒ 只用后者会在启动期短暂空转。
    try:
        _td = bool(is_trading_day())
    except Exception as e:
        print(f"[system_status] is_trading_day 失败（回退 None）: {e}")
        _td = None
    # ★ 2026-12-20：手工节假日表的覆盖情况（跨年后缺年份 = 外部日历不可用时兜底判定会把
    #   法定假日当交易日）。纯计算、零 IO；缺年份时调度器 / 日批已另推企微，这里让状态页也看得到。
    try:
        from app.flash.rules import calendar_coverage as _calendar_coverage
        calendar_cov = _calendar_coverage()
    except Exception as e:
        print(f"[system_status] calendar_coverage 失败: {e}")
        calendar_cov = {"ok": None, "through": None, "missing": [], "days_to_year_end": None,
                        "msg": ""}
    return {
        "latest_trading_day": latest,
        "trading_day": _td,
        "generated_at": beijing_now().isoformat(timespec="seconds"),
        "summary": summary,
        "source_total": len(sources),
        "source_ok": ok_count,
        "source_suspect": suspect_count,
        "sources": sources,
        "scheduler": sched,
        "calendar": calendar_cov,
    }


@router.get("/trader-brief")
def trader_brief(phase: str = Query(None), refresh: bool = False,
                 push: bool = False,
                 user: dict = Depends(get_current_user)):
    """交易员决策简报（PLAN_TRADER_WORKFLOW Phase 1）。

    按当前时间自动选 phase（premarket/intraday/postmarket）；
    默认读取当日已生成简报（幂等），refresh=true 强制重新生成（消耗 1 次 LLM 调用）。

    ★ 2026-10-23：`push=true`（前端"重新生成"按钮会带）⇒ 盘后简报生成后**补推企微**。
      用户实测："点重新生成的时候没有自动补上" —— 原先该路由只写库、从不推送，
      推送只发生在日批 `task_trader_brief` 里。
      去重：按 `trader_briefs.pushed_at`，**当天最多推一次**（防反复点击刷屏）。
    """
    from app.trader_brief import generate_trader_brief, current_phase, mark_pushed
    ph = phase or current_phase()
    res = generate_trader_brief(ph, force=refresh)

    if push and ph == "postmarket" and res.get("ok") and not res.get("premature"):
        try:
            from app.database import db
            row = db.fetch_one("SELECT pushed_at FROM trader_briefs "
                               "WHERE date=%s AND phase=%s",
                               (res.get("date"), ph))
            if not (row and row.get("pushed_at")):
                from app.flash import wechat
                if wechat.WECHAT_WEBHOOK and wechat.BUSINESS_ALERTS_ENABLED \
                        and res.get("markdown"):
                    wechat.push_markdown_batched(
                        "🧭 交易员决策简报（盘后·重新生成）", res["markdown"])
                    mark_pushed(res.get("date"), ph)
                    res["pushed"] = True
                else:
                    res["push_skipped"] = "未配置 webhook 或业务推送开关已关"
            else:
                res["push_skipped"] = f"今日已推送过（{row['pushed_at']}）"
        except Exception as e:
            res["push_error"] = str(e)[:80]
    return res


# ══════════════════════════════════════════════════════════════════════════
#  进程内存诊断（GET /api/system/memory）—— 2026-09-23 新增
# ══════════════════════════════════════════════════════════════════════════
# 【背景】Render 实例内存上限 **500MB**（用户 2026-09-23 确认）。监控图显示：
#   内存从 ~10% **缓慢爬升**到 80~90% → **骤降**（进程被杀 + 自动重启），48 小时内
#   反复多次；而 CPU 长期 <5%。⇒ ① 不是算力不足，是内存；② 形态是「几小时内累积
#   爬升」而非瞬时尖峰 ⇒ 需要回答的是「**谁在涨**」，光看总 RSS 曲线做不到。
#
# 【定位】与 `/status`（数据新鲜度）同为运维出口：数据断链看 `/status`，
#   内存爬升/OOM 看这里。
#
# 【怎么用】部署后调一次（基线）→ 隔几小时（或内存又爬高时）再调一次 →
#   看 `diff.growth` 里哪一项在涨。diff 基准是**进程内**上一次调用 ⇒ 若进程已重启，
#   `diff.reset` 会为 true（这本身就是「又 OOM 了一次」的信号）。
#   读法：`caches_total_mb` 与 `unaccounted_mb` 对比 —— 后者大 ⇒ 大头不在已知模块级
#   缓存里（得看 `types` 的类型分布，多半是框架/请求级对象或 RSS 高水位）。
#
# 【成本与安全】纯只读；探针**只读 `sys.modules`**（不主动 import ⇒ 零副作用，且
#   未加载的模块本来就不占内存）；大容器用**采样外推**估算（`islice` 取前 N 项，
#   **不 list() 复制**）；RSS 使用率 >85% 时自动跳过最重的「GC 类型分布」自我保护。
# ══════════════════════════════════════════════════════════════════════════

# 内存上限（MB）。
# ★★ 2026-11-30：改为**自适应真实环境**（原来硬编码 500 = Render 500MB 口径，
#   在 2C2G 服务器上把"占 17%"误判成"70% 高压" ⇒ 行情刷新永久被跳过）。
#   判定顺序：MEM_LIMIT_MB 环境变量 → cgroup 限额 → /proc/meminfo × 0.7 → 500。
#   与 `mem_guard._LIMIT_MB` 同源，避免"诊断说 500、护栏按 1400 算"的口径分裂。
from app.mem_guard import detect_limit_mb as _detect_limit_mb

_MEM_LIMIT_MB = int(_detect_limit_mb())

# 上一次调用的快照（进程内）⇒ 供 diff 计算「谁在涨」。
_MEM_SNAPSHOT: Dict = {"ts": 0.0, "rss_mb": None, "caches": {}}

# 探针清单：(模块路径, 属性名, 说明)。**新增模块级缓存时补一行**（只影响可观测性，
# 漏了不会出错 —— 该项只会在 unaccounted_mb 里被当成「未归类」）。
_CACHE_PROBES = [
    # —— 行情 / K线（最大嫌疑：全市场 + 逐只明细）——
    ("app.tencent", "_cache", "全市场实时行情（stocks 字典）"),
    ("app.tencent", "KLINE_CACHE", "K线缓存（详情页/评分精算）"),
    ("app.tencent", "_CODE_TO_PREFIX", "代码→市场前缀表"),
    ("app.tencent", "_valid_codes", "有效代码列表"),
    # —— 回测价格（历史 bars，按 code+区间）——
    ("app.backtest.data", "_PRICES_CACHE", "回测价格缓存"),
    ("app.backtest.strategies", "_PRICES_CACHE", "回测价格缓存（策略侧）"),
    ("app.backtest.market_regime", "_BARS_CACHE", "市场状态 bars"),
    ("app.backtest.market_regime", "_REGIME_CACHE", "市场状态判定"),
    # —— 主力 / 资金流 ——
    ("app.mainforce.flow", "_FS_CACHE", "资金流分"),
    ("app.mainforce.flow", "_FLOW_MAP_CACHE", "资金流 map（按 codes 组合）"),
    ("app.mainforce.flow", "_FLOW_CACHE", "单只资金流"),
    ("app.mainforce.state", "_latest_cache", "主力行为状态（全池）"),
    ("app.mainforce.gate", "_fs_cache", "闸门资金流"),
    ("app.mainforce.trade_gate", "_contra_cache", "闸门矛盾"),
    ("app.mainforce.confluence", "_env_cache", "合力环境"),
    # —— 评分 / 榜单 ——
    ("app.scoring.engine", "_IND_DIST", "行业分布"),
    ("app.scoring.live_ranking", "_load_cache", "实时榜单"),
    ("app.scoring.ranking_history", "_COMPOSITE_CACHE", "综合分历史"),
    ("app.routers.scoring", "_bt_cache", "回测结果缓存"),
    ("app.routers.scoring", "_bucket_cache", "评分分桶"),
    ("app.routers.scoring", "_composite_cache", "综合分"),
    ("app.routers.scoring", "_GATE_WATCH", "闸门观察"),
    # —— 快讯 / 推送 / 健康 ——
    ("app.flash.store", "_RAW_CACHE", "快讯原始"),
    ("app.flash.store", "_MACRO_CACHE", "宏观快讯"),
    ("app.flash.store", "_SNAP_CACHE", "快讯快照"),
    ("app.flash.signal_bus", "_mem", "信号总线（环形，有上限）"),
    ("app.flash.signal_bus", "_dedup", "信号去重（90s 窗口）"),
    ("app.flash.scheduler", "_news_alerted", "新闻提醒频控"),
    ("app.flash.wechat", "_token_cache", "企微 token"),
    ("app.flash.wechat", "_circuit", "推送熔断分槽"),
    ("app.flash.margin_sentiment", "_margin_cache", "两融"),
    ("app.flash.margin_sentiment", "_sentiment_cache", "情绪"),
    ("app.flash.treasury", "_CACHE", "国债"),
    ("app.health", "_state", "数据源健康（deque 窗口）"),
    ("app.health", "_alerts", "健康告警（最近 20 条）"),
    # —— 教练 / 策略 / 持仓雷达 ——
    ("app.coach.rules", "_config_cache", "教练配置"),
    ("app.coach.rules", "_macro_cache", "宏观（教练）"),
    ("app.coach.rules", "_day_realized_cache", "当日已实现"),
    ("app.coach.rules", "_idx_move_cache", "指数波动"),
    ("app.coach.explainer", "_fuse_cache", "熔断快照"),
    ("app.strategies.recommendation", "_whitelist_cache", "白名单"),
    ("app.strategies.router", "_scan_status", "战法扫描状态"),
    ("app.signals.tracker", "_TRACK_CACHE", "信号跟踪"),
    ("app.contradictions.risk_hook", "_CACHE", "矛盾风险钩子"),
    ("app.portfolio_radar", "_watch_cache", "观察池快照"),
    ("app.portfolio_radar", "_rank_cache", "榜单（持仓雷达）"),
    ("app.portfolio_radar", "_holdings_cache", "持仓（持仓雷达）"),
    ("app.portfolio_radar", "_contra_ctx_cache", "矛盾上下文"),
    # —— 其他 ——
    ("app.macro", "_cache", "宏观数据"),
    ("app.sync_meta", "_VER_CACHE", "版本缓存"),
    ("app.routers.stock", "_news_cache", "个股新闻"),
    ("app.routers.stock", "_news_history_cache", "个股新闻历史"),
]


def _read_rss_mb() -> Optional[float]:
    """当前进程 RSS（MB，常驻物理内存）。

    优先读 `/proc/self/status`（Render = Linux，最准）；回退 `resource.getrusage`
    （注意 **Linux 是 kB、macOS 是 bytes**，单位不同，混用会差 1024 倍）。
    """
    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)      # kB → MB
    except Exception:
        pass
    try:
        import resource
        v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        div = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
        return round(v / div, 1)
    except Exception:
        return None


def _read_container_mem() -> Dict:
    """**容器级**内存（cgroup）—— 平台判 OOM 用的是这个，不是进程 `VmRSS`。

    ★★ 2026-10-29（用户报"今天爆内存"，但库里 RSS 最高只有 155MB / 31%）：
      我们一直在看 `VmRSS`（**进程**常驻内存），而 Render 杀容器看的是
      **容器内存** `memory.current` —— 它包含 **page cache / tmpfs / 共享库**。
      本项目的 `pack_source` 会 mmap 一个 ~126MB 的数据库文件，这部分绝大多数记在
      **page cache** 上（算容器的、不算进程 RSS）⇒ 完全可能出现
      「进程自报 31%，平台判定 100% 被 OOM 杀」。**不读 cgroup 就永远对不上账。**
    返回 `{container_mb, container_limit_mb, container_pct, container_src}`；
    非 Linux / 无 cgroup（本地 Windows）⇒ 全 None，不猜测。
    """
    out: Dict = {"container_mb": None, "container_limit_mb": None,
                 "container_pct": None, "container_src": None}

    def _read(path: str) -> Optional[int]:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read().strip()
            if raw in ("", "max"):
                return None
            return int(raw)
        except Exception:
            return None

    cur = _read("/sys/fs/cgroup/memory.current")                    # cgroup v2
    if cur is not None:
        lim = _read("/sys/fs/cgroup/memory.max")
        out["container_src"] = "cgroup2"
    else:
        cur = _read("/sys/fs/cgroup/memory/memory.usage_in_bytes")  # cgroup v1
        lim = _read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
        if cur is not None:
            out["container_src"] = "cgroup1"
            if lim is not None and lim >= (1 << 62):     # v1 用巨大数表示"无限制"
                lim = None

    if cur is not None:
        out["container_mb"] = round(cur / 1048576.0, 1)
        if lim:
            out["container_limit_mb"] = round(lim / 1048576.0, 1)
            out["container_pct"] = round(cur / lim * 100, 1)
    return out


def _peak_rss_mb() -> Optional[float]:
    """进程生命周期内的**峰值** RSS（MB）—— 与上限对比可知离 OOM 多近。"""
    try:
        import resource
        v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        div = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
        return round(v / div, 1)
    except Exception:
        return None


def _deep_bytes(obj, depth: int = 0, sample: int = 25) -> int:
    """估算容器对象的**深**占用（字节）。大容器**采样外推**，不复制整个容器。

    ★ 为什么不能只用 `sys.getsizeof`：它只算容器壳（dict 装 8 个条目 ≈ 232B），
      而真正的大头在里面 —— 全市场行情字典壳只有几百字节，内容可能几十 MB。
    ★ 为什么要采样：递归整个大容器是 O(n) 且很慢（4000 只 × 每只几十字段）。
      这里取前 sample 项求均值再乘总数（**`islice` 取，不 `list()` 复制** —— 后者
      会让峰值内存翻倍，在 500MB 边缘是致命的）。
    ★ 采样数随深度衰减（25→12→6→3→1）：否则最坏分支数 25^depth 会爆。
    ★★ 采样取「**前 sample 项 + 末尾 sample 项**」而非只取前 N 项。为什么：新增数据
      总是**追加在末尾**（dict 保序、list 用 append），只采头部会把「刚加进去的大条目」
      平均掉 —— 实测（本端点自测）：给 209 条的 K 线缓存追加 1 条 3000 根的 K 线，
      头部采样完全看不见（+43KB，低于 0.5MB 阈值 ⇒ diff 漏报）。末尾采样只多一次
      islice 遍历（不复制容器，只复制 2×sample 项）。
    """
    try:
        base = sys.getsizeof(obj)
    except Exception:
        return 0
    if depth >= 5:
        return base
    nxt = max(1, sample // 2)
    if isinstance(obj, dict):
        n = len(obj)
        if n == 0:
            return base
        if n <= sample:
            return base + sum(_deep_bytes(k, depth + 1, nxt) + _deep_bytes(v, depth + 1, nxt)
                              for k, v in obj.items())
        picked = list(islice(obj.items(), sample))
        if n > sample * 2:                       # 末尾采样：追加的新数据在尾部
            picked += list(islice(obj.items(), n - sample, n))
        tot = sum(_deep_bytes(k, depth + 1, nxt) + _deep_bytes(v, depth + 1, nxt)
                  for k, v in picked)
        return base + int(tot / len(picked) * n)
    if isinstance(obj, (list, tuple, set, frozenset, deque)):
        n = len(obj)
        if n == 0:
            return base
        if n <= sample:
            return base + sum(_deep_bytes(x, depth + 1, nxt) for x in obj)
        picked = list(islice(obj, sample))
        if n > sample * 2:
            picked += list(islice(obj, n - sample, n))
        tot = sum(_deep_bytes(x, depth + 1, nxt) for x in picked)
        return base + int(tot / len(picked) * n)
    return base


def _cache_sizes() -> list:
    """逐个探针取条目数 + 深估算（MB）。

    模块**只从 `sys.modules` 取**（不主动 import）：① 零副作用（不触发模块顶层代码）；
    ② 语义更对 —— 未加载的模块本来就不占内存，报 0 反而误导。
    """
    out = []
    for mod, attr, note in _CACHE_PROBES:
        key = f"{mod}.{attr}"
        m = sys.modules.get(mod)
        if m is None:
            continue                                  # 尚未加载 ⇒ 不占内存，跳过
        obj = getattr(m, attr, None)
        if obj is None:
            continue
        try:
            n = len(obj) if hasattr(obj, "__len__") else None
            out.append({"key": key, "note": note, "items": n,
                        "mb": round(_deep_bytes(obj) / 1048576.0, 2)})
        except Exception as e:
            out.append({"key": key, "note": note, "mb": None, "error": str(e)[:60]})
    out.sort(key=lambda x: (x.get("mb") or 0), reverse=True)
    return out


def _gc_type_top(limit: int = 12) -> list:
    """存活对象按**类型**计数 Top N（找「某种对象异常多」这类泄漏特征）。

    ★ 这是本端点最重的一步（`gc.get_objects()` 会为全部存活对象建临时列表）；
      调用方在 RSS 吃紧时会跳过它。
    """
    import gc
    from collections import Counter
    c: Counter = Counter()
    try:
        for o in gc.get_objects():
            c[type(o).__name__] += 1
    except Exception:
        pass
    return [{"type": k, "count": v} for k, v in c.most_common(limit)]


def collect_memory_snapshot(with_types: bool = False) -> Dict:
    """采集一份进程内存快照（RSS / 峰值 / 全部缓存探针 / 可选类型分布）。

    ★ 抽出来供两处**共用同一实现**（防两套口径漂移）：
      · `GET /api/system/memory` 端点 —— diff 基准用**进程内**上次调用（`_MEM_SNAPSHOT`）
      · `app/memory_watch.py` 定时看护 —— diff 基准用**库里**上一条（⇒ 跨 OOM 重启连续）
    不含 diff、不含摘要（两者的基准与文案诉求不同，见各自的调用点）。
    """
    rss = _read_rss_mb()
    peak = _peak_rss_mb()
    caches = _cache_sizes()
    total = round(sum(c["mb"] or 0 for c in caches), 2)
    used_pct = (round(rss / _MEM_LIMIT_MB * 100, 1)
                if (rss and _MEM_LIMIT_MB) else None)
    # ★★ 2026-10-29：**容器级**内存（见 `_read_container_mem` 注释）——
    #   `used_pct` 是"进程 RSS / 假设上限"，可能与平台判定差很远；
    #   `container_pct` 才是"平台会不会杀我"的真实读数。
    ctr = _read_container_mem()

    # 类型分布（最重的一步）：只在被要求时做；RSS >85% 时**自动跳过**（别把被观测的
    # 进程压垮 —— 观测工具杀死被观测对象是最蠢的失败模式）。
    types_out, types_skipped = [], None
    if not with_types:
        types_skipped = "未请求类型分布（types=0）"
    elif used_pct is not None and used_pct > 85:
        types_skipped = f"RSS 已 {used_pct}%（>85%），跳过以免加重内存压力"
    else:
        types_out = _gc_type_top()

    return {
        "rss_mb": rss, "peak_mb": peak, "used_pct": used_pct,
        # ★ 2026-10-29：容器级读数（进程 RSS + page cache + 共享库）
        "container_mb": ctr["container_mb"],
        "container_limit_mb": ctr["container_limit_mb"],
        "container_pct": ctr["container_pct"],
        "container_src": ctr["container_src"],
        # 容器内存 − 进程 RSS ≈ page cache / tmpfs / 共享库（mmap 的 pack 库多在这里）
        "page_cache_mb": (round(ctr["container_mb"] - rss, 1)
                          if (ctr["container_mb"] is not None and rss is not None) else None),
        "caches": caches, "caches_total_mb": total,
        "unaccounted_mb": (round(rss - total, 1) if rss is not None else None),
        "types": types_out, "types_skipped": types_skipped,
        "threads": threading.active_count(),
    }


def caches_to_map(caches: list) -> Dict:
    """缓存清单 → `{key: {mb, items}}`（快照/存库的统一形态）。"""
    return {c["key"]: {"mb": c["mb"], "items": c["items"]} for c in caches}


def diff_caches(caches: list, prev_map: Optional[Dict], top: int = 15) -> list:
    """当前缓存清单 vs 上一次的 `{key: {mb, items}}` → 增长清单（按幅度降序）。

    ★ 双维度阈值：MB 是**采样估算**（有 ±），条目数是**精确计数** ⇒ 任一明显变化都上报。
      实测两类都要抓：『单个条目变大』（K 线缓存塞进大票）与『条目数暴涨』。
    ★ 同一实现服务两个基准：端点的进程内快照、看护模块的库里上一条。
    """
    growth = []
    for c in caches:
        old = (prev_map or {}).get(c["key"])
        if not isinstance(old, dict) or c["mb"] is None:
            continue
        d = round(c["mb"] - (old.get("mb") or 0), 2)
        di = (c["items"] - old["items"]) if (c["items"] is not None
                                            and old.get("items") is not None) else None
        if abs(d) < 0.5 and not (di is not None and abs(di) >= 20):
            continue                               # 低于噪声阈值
        growth.append({"key": c["key"], "note": c["note"], "mb": c["mb"],
                       "was_mb": old.get("mb"), "delta_mb": d,
                       "items": c["items"], "items_delta": di})
    growth.sort(key=lambda x: (-abs(x["delta_mb"]),
                               -abs(x.get("items_delta") or 0)))
    return growth[:top]


@router.get("/stock-facts/wide")
def stock_facts_wide(date: str = None, order_by: str = "rank_pos",
                     desc: bool = False, limit: int = 100, offset: int = 0,
                     defensive: int = None, lhb_risk: int = None,
                     pattern: int = None, sector_strong: int = None,
                     phase: str = None, min_cap: float = None,
                     strategy: str = None,
                     user: dict = Depends(get_current_user)):
    """选股工作台·事实宽表（只读，分页+单列排序+等值筛选；**不做任何加权**）。

    ★ 徽章/口径由前端 SIGNAL_STATUS 渲染；排序维度须带检验状态展示。
    ★ 2026-10-26（审查 P2）：补 `get_current_user` 鉴权（同文件其余端点一致）；
      `min_cap` 落地（流通市值下限，单位**亿**）。
    """
    from app import stock_facts as sf
    filters = {}
    if defensive is not None:
        filters["defensive_group"] = defensive
    if lhb_risk is not None:
        filters["lhb_big_net_sell"] = lhb_risk
    if pattern is not None:
        # ★ 2026-10-26：`pattern_hit` 现在是 **0/1/NULL** 三态 —— 1=命中、0=当日扫过但没中、
        #   NULL=当日根本没扫描（上游只在 backtest_prices 宇宙扫，且 0 命中旧版不落库）。
        filters["pattern_hit"] = pattern
    if sector_strong is not None:
        filters["sector_top30"] = sector_strong
    # ★ 2026-10-26（用户："还有加个战法命中"）：`strategy_hit` 是**逗号分隔的英文 key**，
    #   等值筛选表达不了 ⇒ 走 where_extra：
    #     `strategy=any`（或 1）→ 任意战法命中（IS NOT NULL）
    #     其它值 → 具体战法 key（如 ma_pullback）模糊匹配
    _extra = []
    _sv = str(strategy or "").strip()
    if _sv:
        if _sv.lower() in ("any", "1"):
            _extra.append(("strategy_hit IS NOT NULL", []))
        else:
            _extra.append(("strategy_hit LIKE %s", [f"%{_sv}%"]))
    if phase:
        # ★ 2026-10-26（实测 bug）：`stock_facts.phase` 落的是 `mainforce_state.phase`
        #   —— **英文枚举**（accumulation/…），而前端下拉曾直接传中文「吸筹」⇒ 等值匹配
        #   恒空，筛选静默返回 0 行。这里做一次**中文→枚举**反向归一，两种写法都收
        #   （旧书签/外部调用不至于踩空）；前端已同步改为传枚举值。
        from app.mainforce.phases import PHASE_CN as _PCN
        _raw = str(phase).strip()
        filters["phase"] = {v: k for k, v in _PCN.items()}.get(_raw, _raw)
    out = sf.latest(day=date, filters=filters or None, order_by=order_by,
                    limit=max(1, min(limit, 300)), offset=max(0, offset), desc=desc,
                    min_cap=min_cap, where_extra=_extra or None)
    out["columns_note"] = "NULL=不在榜/无数据（≠0）；加权综合分不在此表（=新信号须预登记）"
    return out


@router.get("/memory")
def memory_diag(types: int = 1, top: int = 15, history: int = 0,
                user: dict = Depends(get_current_user)) -> Dict:
    """进程内存诊断：RSS / 已知缓存占用 / 对象类型分布 / 与上次调用对比。

    参数：
      types=0    跳过「GC 对象类型分布」（最重的一步；RSS 紧张时自动跳过）
      top=N      缓存与增长清单各返回前 N 项
      history=N  附上最近 N 条**跨重启**采样（来自 `memory_probe` 表，时间正序画趋势用）

    返回要点：
      process.used_pct      当前占上限百分比（>80 需警惕，>90 随时 OOM）
      process.peak_rss_mb   历史峰值（判「是否曾逼近上限」）
      caches                **按占用降序**的已知模块级缓存（含条目数）
      caches_total_mb       已知缓存合计
      unaccounted_mb        RSS − 已知缓存 ⇒ 大头是否在别处（框架/请求对象/高水位）
      diff.growth           与上次调用的增量（**核心用法：看谁在涨**）
      diff.reset            true = 进程重启过（上次快照丢失 = 又 OOM 了一次）
      history               跨重启采样（`app/memory_watch.py`：定时 30 分钟 + 本端点触发，
                            带 5 分钟去抖；RSS ≥80% 上限时**企微告警**且每自然日一次）
    """
    import gc
    import time as _time
    from app.flash.rules import beijing_now
    _tz = beijing_now().tzinfo            # 时间戳一律按北京时间展示（与项目惯例一致）
    _fmt_ts = lambda ts: datetime.fromtimestamp(ts, _tz).isoformat(timespec="seconds")

    snap = collect_memory_snapshot(with_types=bool(types))
    rss, peak, used_pct = snap["rss_mb"], snap["peak_mb"], snap["used_pct"]
    caches, caches_total = snap["caches"], snap["caches_total_mb"]
    types_out, types_skipped = snap["types"], snap["types_skipped"]

    # 与上次调用对比（**进程内**基准）—— 这是定位「谁在涨」的关键
    now = _time.time()
    prev = _MEM_SNAPSHOT
    diff = None
    if prev.get("ts"):
        rss_delta = (round(rss - prev["rss_mb"], 1)
                     if (rss is not None and prev.get("rss_mb") is not None) else None)
        diff = {
            "prev_ts": _fmt_ts(prev["ts"]),
            "elapsed_min": round((now - prev["ts"]) / 60, 1),
            "rss_delta_mb": rss_delta,
            "growth": diff_caches(caches, prev.get("caches"), top),
            "reset": False,
        }

    # 更新快照（供下次对比）
    _MEM_SNAPSHOT.update({"ts": now, "rss_mb": rss, "caches": caches_to_map(caches)})

    # ★ 顺带落一条采样到库（**跨重启**保留趋势）+ 必要时告警；去抖在 record_sample 内部。
    #   传 snap 避免重复采集（一次请求只采一遍）。失败绝不影响端点输出。
    probe = None
    try:
        from app import memory_watch
        probe = memory_watch.record_sample(snap=snap, source="api")
    except Exception as e:
        print(f"[system] 内存采样落库失败（不影响诊断输出）: {e}")

    # 跨重启的采样历史（供前端画趋势）—— 只有显式要求时才读，避免给首页加压
    hist = []
    if history:
        try:
            from app import memory_watch as _mw
            hist = _mw.history(max(1, min(500, history)))
        except Exception as e:
            print(f"[system] 内存历史读取失败: {e}")

    try:
        gc_tracked = len(gc.get_objects()) if types_out else None
    except Exception:
        gc_tracked = None

    # ── 人类可读摘要（markdown 一段）—— curl / 前端 / 告警推送复用同一段文本 ──
    _rss_s = f"{rss}MB" if rss is not None else "未知（非 Linux 无 /proc）"
    _pct_s = f"{used_pct}%" if used_pct is not None else "—"
    _sum = [f"**进程内存 {_rss_s} / {_MEM_LIMIT_MB}MB（{_pct_s}）**"
            + (f"，峰值 {peak}MB" if peak is not None else "")
            + f"，线程 {threading.active_count()}"]
    top_c = [c for c in caches if (c["mb"] or 0) >= 0.5][:5]
    if top_c:
        _sum.append("占用最多：" + "、".join(
            f"{c['key'].split('.')[-1]} {c['mb']}MB({c['items']}条)" for c in top_c))
    _sum.append(f"已知缓存合计 {caches_total}MB"
                + (f"，未归类 {round(rss - caches_total, 1)}MB（大头在框架/请求对象或 RSS 高水位）"
                   if rss is not None else ""))
    if diff is None:
        _sum.append("首次调用 ⇒ 本次是基线，隔一段时间再调一次即可看增长")
    elif diff.get("reset"):
        _sum.append("⚠️ 上次快照已丢失 ⇒ **进程重启过**（很可能就是又 OOM 了一次）")
    elif diff.get("growth"):
        _sum.append(f"较上次（{diff['elapsed_min']}分钟前）增长：" + "、".join(
            f"{g['key'].split('.')[-1]} {g['delta_mb']:+.1f}MB"
            + (f"/{g['items_delta']:+d}条" if g.get("items_delta") else "")
            for g in diff["growth"][:3]))
    else:
        _sum.append(f"较上次（{diff['elapsed_min']}分钟前）无明细增长"
                    + (f"（总 RSS {diff['rss_delta_mb']:+.1f}MB）"
                       if diff.get("rss_delta_mb") is not None else ""))

    return {
        "ok": True,
        "generated_at": beijing_now().isoformat(timespec="seconds"),
        "summary": "\n".join(_sum),
        "process": {
            "rss_mb": rss,
            "peak_rss_mb": peak,
            "limit_mb": _MEM_LIMIT_MB,
            "used_pct": used_pct,
            "threads": threading.active_count(),
            # ★ 2026-11-02：arena 碎片是"缓存只有 45MB、RSS 却 447MB"的元凶，
            #   而这个开关**只能靠环境变量在进程启动前注入**，代码里设无效。
            #   render.yaml 只是清单 ⇒ 必须能看到**实际生效值**，
            #   否则每次只能靠猜"控制台到底配了没有"。
            "malloc_arena_max": os.environ.get("MALLOC_ARENA_MAX"),
            "asyncio_pool_workers": os.environ.get("ASYNCIO_POOL_WORKERS") or 6,
        },
        "python": {
            "version": sys.version.split()[0],
            "allocated_blocks": sys.getallocatedblocks(),
            "gc_counts": list(gc.get_count()),
            "gc_garbage": len(gc.garbage),
            "gc_tracked_objs": gc_tracked,
        },
        "types": types_out,
        "types_skipped": types_skipped,
        "caches": caches[:max(1, top)],
        "caches_total_mb": caches_total,
        "unaccounted_mb": (round(rss - caches_total, 1) if rss is not None else None),
        "diff": diff or {"reset": True, "note": "首次调用（本次为基线，再调一次即可看增长）"},
        # ★ 跨重启的采样历史（`app/memory_watch.py` 落库）—— 只有传 history=N 才读
        "history": hist,
        # 本次调用顺带落的采样（被去抖则 None；去抖窗口 RECORD_DEBOUNCE_SEC）
        "probe": ({k: probe.get(k) for k in ("ts", "note", "source")} if probe else None),
        "note": ("diff.growth = 与上次调用的增量（看谁在涨）；unaccounted_mb 大 ⇒ 大头不在"
                 "已知模块级缓存内。进程重启后 diff 会显示 reset（= 又 OOM 过一次）；"
                 "跨重启的趋势看 history（或库里 memory_probe 表）。"),
    }


@router.post("/cache-release")
def cache_release_api(user: dict = Depends(get_current_user)) -> Dict:
    """手动释放进程内**大缓存**（运维出口；返回释放前后 RSS 与逐项明细）。

    ★ 与自动释放同源（`app/cache_release.py`）：**盘后每日一次** + RSS ≥75% 自适应。
      本端点用于"想立刻降内存 / 验证释放效果 / 排查前先腾地方"。
    ★ 只释放"大且便宜重建"的派生缓存；**绝不碰** 全市场行情（盘后=收盘定稿快照）、
      快讯/推送去重（清掉会重复推送）、元数据类 —— 白名单见该模块 `_RELEASABLE`
      与头注释的"绝不释放"清单。
    ★ 容器清空后 `gc.collect()` 才真正回收 ⇒ 返回的 `freed_mb` 是 RSS 前后差
      （RSS 为采样估算、高水位不一定立刻归还 OS），`caches_*` 更接近真实释放量。
    """
    from app import cache_release
    return cache_release.release("manual")


# ══════════════════════════════════════════════════════════════════════════
#  数据库体积诊断（GET /api/system/db-usage）—— 2026-09-24 新增
# ══════════════════════════════════════════════════════════════════════════
# 【背景】Supabase 免费档 **500MB / 项目**（用户 2026-09-24 读到 **231.13MB = 46%**）。
#   ★ 超限后果**比 Render OOM 更严重**：项目进入**只读**（写入全部失败）⇒ 日批全挂，
#     且**不会自动恢复**（OOM 至少会重启自愈）⇒ 必须能提前看到，不能靠感觉撞线。
#   ⚠️ 为什么要看**分表**而不只看总量：总量只回答"还剩多少"，分表才回答"**该动谁**"
#     —— 本项目十几张表**无任何保留期**（`mainforce_state` ~2098 行/日、`ranking_live`
#     ~1000 行/日、`backtest_prices` 已 82MB…），与内存诊断同一思路：先量再修。
#
# 【怎么用】首页自动调用 ⇒ 平时不用管；**动手清理前先看这里定位大表**。
#   · `dead_ratio` 高（死行比 >1）⇒ 该 VACUUM（**不删任何数据**，零风险）
#   ⚠️ 反直觉但重要：**普通 `VACUUM` 不缩小文件**（只把空间标记为可复用）⇒ dashboard
#      上的数字**只有 `VACUUM FULL` 才会降**（代价：短暂锁表 + 需约等于表大小的临时空间）。
#
# 【成本与安全】纯只读。PG 走 `pg_stat_user_tables`（统计视图，毫秒级）+ 进程内 60s 缓存
#   （首页会频繁刷新）；**SQLite 降级**（本地开发无 `pg_stat_*` ⇒ 改报库文件大小）；
#   任何异常 fail-open 成 `available=false`（看护类接口绝不反噬主流程）。
# ══════════════════════════════════════════════════════════════════════════

# 数据库上限（MB）。Supabase Free = 500MB/项目；换档时用环境变量覆盖，不必改码。
_DB_LIMIT_MB = int(os.environ.get("DB_LIMIT_MB") or 500)
_DB_CACHE: Dict = {"ts": 0.0, "val": None}
_DB_TTL = 60.0          # 秒：库体积以"天"为尺度变化，60s 缓存对判读毫无影响


def _db_num(v) -> Optional[float]:
    """PG 的 bigint/numeric → float（前端与算术都要数字，不是 Decimal 字符串）。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _db_usage_impl(top: int = 12) -> Dict:
    """查一次库体积（PG 分表；SQLite 降级只报文件大小）。异常 ⇒ available=False。"""
    out: Dict = {"available": False,
                 "engine": "postgresql" if db._use_postgres else "sqlite",
                 "total_mb": None, "limit_mb": _DB_LIMIT_MB, "used_pct": None,
                 "remaining_mb": None, "tables": [], "dead_note": None}
    if not db._use_postgres:
        # 本地 SQLite：没有 pg_stat_* ⇒ 只报库文件大小（够本地开发判读）
        try:
            p = getattr(db, "_db_path", None)
            if p and os.path.exists(p):
                out["available"] = True
                out["total_mb"] = round(os.path.getsize(p) / 1048576.0, 1)
        except Exception:
            pass
        return out
    try:
        row = db.fetch_one("SELECT pg_database_size(current_database()) AS bytes")
        total = _db_num((row or {}).get("bytes"))
        rows = db.fetch(
            "SELECT relname AS name, pg_total_relation_size(relid) AS bytes, "
            "       n_live_tup AS live, n_dead_tup AS dead "
            "FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC")
        tables = []
        for r in rows or []:
            b = _db_num(r.get("bytes")) or 0.0
            if b < 1024:                      # <1KB（空表/元数据）不入榜，免得刷屏
                continue
            live = _db_num(r.get("live")) or 0.0
            dead = _db_num(r.get("dead")) or 0.0
            tables.append({"name": r.get("name"), "mb": round(b / 1048576.0, 2),
                           "live": int(live), "dead": int(dead),
                           "dead_ratio": (round(dead / live, 2) if live > 0 else None)})
        out.update({"available": True, "tables": tables[:max(1, top)]})
        if total:
            out["total_mb"] = round(total / 1048576.0, 1)
            out["remaining_mb"] = round(_DB_LIMIT_MB - out["total_mb"], 1)
            out["used_pct"] = round(out["total_mb"] / _DB_LIMIT_MB * 100, 1)
    except Exception as e:
        out["error"] = str(e)[:120]
        return out
    # 死行提示（**只统计入榜的 top N**，文案里写明，别让人误以为是全库）
    live_all = sum(t["live"] for t in out["tables"])
    dead_all = sum(t["dead"] for t in out["tables"])
    if dead_all > 0 and live_all > 0:
        ratio = round(dead_all / live_all, 2)
        out["dead_note"] = (f"Top{len(out['tables'])} 死行 {dead_all:,} / 活行 {live_all:,}"
                            f"（比 {ratio}）⇒ "
                            + ("偏高，建议 VACUUM（不删数据）" if dead_all > live_all * 0.5
                               else "正常"))
    return out


@router.get("/db-usage")
def db_usage(top: int = 12, user: dict = Depends(get_current_user)) -> Dict:
    """数据库体积诊断（Supabase 500MB 上限的运维出口）。

    返回要点：
      total_mb / limit_mb / used_pct / remaining_mb   当前用量
        **>80% 需警惕；≥100% ⇒ 项目只读（写入全失败，且不会自动恢复）**
      tables      **按体积降序**的分表清单（mb / live 行 / dead 死行 / dead_ratio）
      dead_note   死行比 ⇒ 是否该 VACUUM（**不删数据**、零风险）
      summary     人类可读 markdown 一段（curl / 前端 / 未来告警复用同一段文本）

    说明：本地 SQLite 无 `pg_stat_*` ⇒ 只报库文件大小；异常时 fail-open 成
    `available=false`（不抛错、不影响首页其它卡片）。
    """
    import time as _time
    from app.flash.rules import beijing_now
    now = _time.time()
    if _DB_CACHE["val"] is not None and now - _DB_CACHE["ts"] < _DB_TTL:
        return dict(_DB_CACHE["val"], cached=True)

    val = _db_usage_impl(top)
    val["ok"] = True
    val["generated_at"] = beijing_now().isoformat(timespec="seconds")

    if val.get("available") and val.get("total_mb") is not None:
        _s = [f"**数据库 {val['total_mb']}MB / {_DB_LIMIT_MB}MB（{val.get('used_pct')}%）**"
              + (f"，剩余 {val['remaining_mb']}MB"
                 if val.get("remaining_mb") is not None else "")]
        tb = [t for t in (val.get("tables") or []) if t["mb"] >= 1][:5]
        if tb:
            _s.append("占用最多：" + "、".join(
                f"{t['name']} {t['mb']}MB" + (f"（{t['live']:,}行）" if t["live"] else "")
                for t in tb))
        if val.get("dead_note"):
            _s.append("死行：" + val["dead_note"])
        pct = val.get("used_pct") or 0
        if pct >= 100:
            _s.append("🔴 **已超上限 ⇒ 数据库只读、写入会失败**（比 OOM 更严重，不会自动恢复）")
        elif pct >= 80:
            _s.append("⚠️ 已超 80% ⇒ 建议尽快清理（无保留期的大表加保留期 / 迁走历史）")
        val["summary"] = "\n".join(_s)
    else:
        val["summary"] = ("库体积不可用（本地 SQLite 或权限不足）"
                          + (f"：{val.get('error')}" if val.get("error") else ""))

    val["note"] = ("分表体积 = `pg_total_relation_size`（含索引/TOAST）。`dead_ratio` = 死行/活行，"
                   "偏高说明该 VACUUM（**不删数据**）；⚠️ 普通 VACUUM **不缩小文件**，"
                   "只有 `VACUUM FULL` 才会（代价：短暂锁表 + 需临时空间）。"
                   "⚠️ **口径**：这里的总量 = `pg_database_size()`，通常**略小于** Supabase "
                   "dashboard 的 Database size（后者还可能含 WAL/临时/扩展，实测 218 vs 231MB）"
                   "⇒ **判断是否撞线以 dashboard 为准**（限制按它算），本端点用作趋势与分表定位。"
                   "超 500MB ⇒ 项目**只读**，日批会全挂且不会自愈。")
    _DB_CACHE.update({"ts": now, "val": val})
    return val


# ══════════════════════════════════════════════════════════════════════════
#  工作台回放（2026-09-25，工作台开发文档 §6.2）
#  GET /api/workbench/day-index —— 最近 N 天各数据源"有什么"（哪些天可回放）
#  GET /api/workbench/day?date=  —— 指定日期的 Top50/简报/日报/教练卡聚合
#  约束：只读 + 鉴权 + 失败返回空结构（单源失败不影响整体）；
#        铁律：不新增后端文件（挂在本文件）、不碰评分/策略/回测引擎。
# ══════════════════════════════════════════════════════════════════════════

@router.get("/workbench/day-index")
def workbench_day_index(days: int = Query(30, ge=1, le=90),
                        user: dict = Depends(get_current_user)) -> Dict:
    """最近 N 天各回放数据源的有无（工作台日期选择器与回放入口用）。

    只做 DISTINCT/聚合并 LIMIT，全部小查询；任一数据源失败按缺该源处理。
    """
    from app.flash import rules
    today = rules.beijing_now().date()
    start = (today - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    out: Dict = {"days": [], "range": [start, today.strftime("%Y-%m-%d")]}

    top_dates: Dict[str, bool] = {}
    try:
        rows = db.fetch(
            "SELECT DISTINCT rank_date FROM ranking_history "
            "WHERE rank_date >= %s ORDER BY rank_date DESC", (start,))
        top_dates = {str(r.get("rank_date"))[:10]: True for r in (rows or [])}
    except Exception:
        top_dates = {}

    briefs: Dict[str, list] = {}
    try:
        rows = db.fetch(
            "SELECT date, phase FROM trader_briefs WHERE date >= %s "
            "ORDER BY date DESC LIMIT 200", (start,))
        for r in (rows or []):
            briefs.setdefault(str(r.get("date"))[:10], []).append(r.get("phase"))
    except Exception:
        briefs = {}

    reports: Dict[str, bool] = {}
    try:
        rows = db.fetch(
            "SELECT date FROM daily_reports WHERE date >= %s "
            "ORDER BY date DESC LIMIT 200", (start,))
        reports = {str(r.get("date"))[:10]: True for r in (rows or [])}
    except Exception:
        reports = {}

    coach_n: Dict[str, int] = {}
    try:
        rows = db.fetch(
            "SELECT alert_date, COUNT(*) AS n FROM coach_alerts WHERE alert_date >= %s "
            "GROUP BY alert_date ORDER BY alert_date DESC", (start,))
        coach_n = {str(r.get("alert_date"))[:10]: int(r.get("n") or 0) for r in (rows or [])}
    except Exception:
        coach_n = {}

    day_list = []
    for k in range(days - 1, -1, -1):
        d = (today - timedelta(days=k)).strftime("%Y-%m-%d")
        day_list.append({
            "date": d,
            "top50": bool(top_dates.get(d)),
            "briefs": briefs.get(d) or [],
            "report": bool(reports.get(d)),
            "coach_n": int(coach_n.get(d) or 0),
        })
    out["days"] = day_list
    return out


@router.get("/workbench/day")
def workbench_day(date: str = Query(..., description="YYYY-MM-DD"),
                  user: dict = Depends(get_current_user)) -> Dict:
    """指定日期的回放聚合（Top50 / 盘前盘后简报 / 日报 / 教练卡），全部只读。

    每个数据源独立 try——单源失败返回空结构，不影响其余（工作台铁律 11 同款）。
    """
    d = str(date or "")[:10]
    out: Dict = {"date": d, "top50": [], "briefs": {}, "report_md": None, "coach": []}

    try:
        rows = db.fetch(
            "SELECT rank_pos, code, name, total_score, signal FROM ranking_history "
            "WHERE rank_date = %s ORDER BY rank_pos ASC LIMIT 50", (d,))
        out["top50"] = [dict(r) for r in (rows or [])]
    except Exception:
        out["top50"] = []

    try:
        rows = db.fetch(
            "SELECT phase, markdown FROM trader_briefs WHERE date = %s", (d,))
        for r in (rows or []):
            out["briefs"][r.get("phase")] = r.get("markdown")
    except Exception:
        out["briefs"] = {}

    try:
        row = db.fetch_one("SELECT markdown FROM daily_reports WHERE date = %s", (d,))
        out["report_md"] = (row or {}).get("markdown")
    except Exception:
        out["report_md"] = None

    try:
        rows = db.fetch(
            "SELECT id, alert_date, alert_time, rule_id, label, severity, code, name, "
            "message, executed, abandon_reason, outcome_pct, outcome_date "
            "FROM coach_alerts WHERE alert_date = %s ORDER BY id DESC LIMIT 100", (d,))
        out["coach"] = [dict(r) for r in (rows or [])]
    except Exception:
        out["coach"] = []

    return out


@router.get("/timeline")
def timeline_endpoint(user: dict = Depends(get_current_user),
                      day: str = Query(None)) -> Dict:
    """A股全天时间线（★★ 2026-12-02 用户立项）。

    12 个节点 × 「系统自动（轮询/推送）」×「你要做」×「注意」，
    并附当日实例数据（实际信号、宏观快照时刻、各表是否落库）。
    ⚠️ 轮询间隔**全部从代码常量读取**（`watch_radar.CHECK_INTERVAL` 等），
    代码改了本页自动跟随 —— 不会出现「页面说 60 秒、实际 30 秒」的脱节。
    """
    from app.daily_timeline import build
    try:
        return build(day=day)
    except Exception as e:
        return {"error": str(e)[:200]}


@router.get("/premarket/brief")
def premarket_brief_endpoint(user: dict = Depends(get_current_user),
                             refresh: bool = Query(False),
                             day: str = Query(None)) -> Dict:
    """盘前市场研判（★★ 2026-12-02 立项）。

    「无情的检索工具」：四层 = ① 隔夜美股 ② 外部环境 ③ A股自身 ④ 回测证据，
    每条事实带 `source`（来源函数）+ `asof`（抽取时刻），可逐条回溯。
    推演给 `bias / confidence / score` + **失效条件**（不可证伪的结论等于算命）。
    ⚠️ `score` 是规则加权，**未回测校准**，不是胜率。
    5 分钟缓存；`refresh=true` 强制重算（约 30s）。
    """
    from app.premarket_brief import build
    try:
        return build(day=day, refresh=refresh)
    except Exception as e:
        return {"error": str(e)[:200]}


@router.get("/premarket/brief/history")
def premarket_brief_history(user: dict = Depends(get_current_user),
                            days: int = Query(30, ge=1, le=120)) -> Dict:
    """盘前研判**逐日留档**（★ 2026-12-27：scheduler 每交易日 08:55-09:30 自动写入）。

    返回 `{ok, rows: [{date, bias, confidence, score, validation_action, created_at}]}`
    （日期降序；不含 verdict 全文）。
    """
    from app.premarket_brief import list_daily
    return {"ok": True, "rows": list_daily(days)}


@router.get("/premarket/brief/daily")
def premarket_brief_daily(user: dict = Depends(get_current_user),
                          date: str = Query(None)) -> Dict:
    """读某日（缺省最近）留档的完整盘前研判 verdict（含 reasons/actions/validation）。"""
    from app.premarket_brief import load_daily
    return load_daily(date)


@router.get("/defect-registry")
def defect_registry_endpoint(user: dict = Depends(get_current_user),
                             status: str = Query(None)) -> Dict:
    """缺陷登记表（★★ 2026-12-02「推演-发现-优化-再验证」闭环的单一事实源）。

    每日日批 `defect_replay` 用历史信号回放推演 → 达到登记阈值才写本表。
    返回 summary（各状态计数 + top3 待修）；传 ?status=open 看明细。
    """
    from app import defect_registry
    if status:
        return {"items": defect_registry.list_defects(status=status, limit=100)}
    return defect_registry.summary()


@router.get("/workbench/decision-card")
def workbench_decision_card(user: dict = Depends(get_current_user),
                            refresh: bool = Query(False)) -> Dict:
    """今日决策卡（规则引擎确定性聚合：做不做/做什么/做多少/错了怎么办/持仓扫描）。

    只读、无 LLM、无写入；生成失败返回 error 结构（工作台空状态兜底）。

    ★★ 2026-11-30：加 `refresh` 开关 + 3 分钟缓存（用户："哪些流程固定，
      直接固定时间触发即可"）。原来每次请求都现场算（实测 43~84s 本地跨区），
      而 90% 的字段（市况/候选/白名单）当天不变。
      · 前端常规加载不传 ⇒ 命中缓存，秒出
      · 「重新生成」按钮传 `refresh=true` ⇒ 强制重算
      · `scheduler.verdict_loop` 在 08:35/11:35/14:45 用 refresh 预生成并推企微
    """
    try:
        from app.trader_brief import build_decision_card
        return build_decision_card(refresh=refresh)
    except Exception as e:
        return {"error": str(e)[:200]}


# ══════════════════════════════════════════════════════════════════════════
#  工作台盘中变化检测器（2026-10-21）
#  目的：先证明"每 30 分钟有没有料"，再决定是否为 LLM 盘面分析付费。
#  零 LLM、零新增数据源；每档只发 1 次腾讯请求采 3 个核心指数。
# ══════════════════════════════════════════════════════════════════════════

@router.get("/workbench-scan")
def workbench_scan_day(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认今天"),
                       user: dict = Depends(get_current_user)) -> Dict:
    """某日 8 档采样明细（含每档分数、worth、触发原因）。"""
    from app import workbench_scan
    return workbench_scan.day_detail(date)


@router.get("/workbench-scan/summary")
def workbench_scan_summary(days: int = Query(7, ge=1, le=60),
                           user: dict = Depends(get_current_user)) -> Dict:
    """多日统计 —— **这个接口的 worth_rate 就是"要不要上 LLM"的判据**。

    · worth_rate ≤ 0.25 ⇒ 8 档里 ≤2 档有料 ⇒ 应按"变化触发"而非固定半小时；
    · worth_rate ≥ 0.6 ⇒ 每半小时确实在变 ⇒ 固定频率也说得过去。
    """
    from app import workbench_scan
    return workbench_scan.summary(days)


@router.get("/crowding-watch")
def crowding_watch(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                   user: dict = Depends(get_current_user)) -> Dict:
    """拥挤赛道观察器（行业 30 日收益 + 高位股占比 + 回撤；纯观察，不进决策链）。"""
    from app import crowding_watch as cw
    return cw.load(date)


@router.get("/key-level-watch")
def key_level_watch(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                    user: dict = Depends(get_current_user)) -> Dict:
    """指数关键位观察器（前低/整数位/年内低点是否失守；纯观察，不进决策链）。"""
    from app import key_level_watch as kl
    return kl.load(date)


@router.get("/jin10-tidy")
def jin10_tidy(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
               user: dict = Depends(get_current_user)) -> Dict:
    """金十每日汇总（A股盘前/回顾/存储/ETF）。

    ★ 2026-10-30（用户："现在缺国内的消息"）：**原文直出，不经 LLM 改写**。
      这些汇总是被人提炼过的结论，再让 LLM 总结一遍属于信息损耗。
      需要"今日主线归纳"请用 `jin10_tidy.summarize()`（整批一次，见模块注释）。
    ★ 与 `crowding_watch` 同一套回退语义：指定日无数据时回退到最近的
      `date <= 请求日`，并返回 `fallback` + 实际 `date`（前端需如实标注）。
    """
    from app import jin10_tidy as jt
    return jt.load(date)


@router.post("/jin10-tidy/refresh")
def jin10_tidy_refresh(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                       summarize: bool = Query(True, description="是否生成 AI 主线归纳"),
                       force: bool = Query(False, description="强制重算（忽略归纳缓存）"),
                       user: dict = Depends(get_current_user)) -> Dict:
    """手动刷新金十汇总（★ 2026-11-01，用户："30 日拿到的是 29 日的数据，需要手动按钮"）。

    【为什么需要这个按钮】
      日批每天 **22:00** 才跑一次 `task_jin10_tidy`，而金十的「每日汇总」是当天
      陆续发布的 ⇒ **白天打开工作台，拿到的必然是前一日的**（前端标"非当日"）。
      这不是故障，是节奏问题；一次手动扫描就能拿到当天已发布的部分。

    【做两件事】
      1. `compute(days=7)` 按「栏目 × 日期」抓最近 7 天（28 个请求，成本可忽略；
         ★ 2026-11-01 起取代原来的 id 递增扫描，后者对新日期一律返回空
         ★ 2026-11-04：窗口 3 天 → 7 天，避免连休三天后永久补不回来）
      2. `summarize()` 让 LLM 做**跨条目归纳**（1 次调用 ≈1~2k token，按日缓存）
         ⇒ 前端那句"原文未解读"变成真实的「今日主线」

    ★ 与 `observer_review` 同一模式：**只在用户点按钮（或前端惰性检查）时跑**，
      不跑定时器。前端逻辑见 `Workbench.vue` 的 `maybeAutoRefreshJin10()`：
      库里已有当天数据就什么都不做。
    ★ 任一步失败都不影响另一步，`data` 始终回读最新结果。
    """
    from app import jin10_tidy as jt
    out: Dict = {"ok": True}
    try:
        out["compute"] = jt.compute()
    except Exception as e:
        out["compute"] = {"ok": False, "error": str(e)[:120]}
    if summarize:
        try:
            out["summary"] = jt.summarize(date, force=force)
        except Exception as e:
            out["summary"] = {"ok": False, "error": str(e)[:120]}
        # ★ 2026-12-20（用户："每天把当天 AI 解读做对应的个股映射"）：
        #   归纳生成后顺带做「主线→个股映射」（LLM + 代码核验，按日缓存）。
        #   失败不影响主返回（观察器素材）。
        try:
            from app import jin10_stock_map as jsm
            _md = str((out.get("summary") or {}).get("date") or "")[:10]
            if _md:
                out["stock_map"] = jsm.build(_md, force=force)
        except Exception as e:
            out["stock_map"] = {"ok": False, "error": str(e)[:120]}
    try:
        out["data"] = jt.load(date)
    except Exception as e:
        out["data"] = {"sections": [], "note": f"读取失败: {str(e)[:80]}"}
    return out


@router.get("/jin10-stock-map")
def jin10_stock_map(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                    user: dict = Depends(get_current_user)) -> Dict:
    """金十消息面 AI 主线归纳 → 个股映射（观察器素材，不进决策链）。

    ★ 2026-12-20（用户需求）：把每天 `jin10_tidy.summarize()` 的结论（`summary:<date>`）
      映射成「主线 → 细分方向 → 个股（代码+名称+要点）」，按日存 `jin10_stock_map`。
      · 代码已对照本地 `stock_industry` 名录核验过（LLM 编的代码会被丢弃并计数）
      · 指定日无数据时回退到 `date <= 请求日` 的最近一天并标 `fallback`（同 jin10_tidy）
    """
    from app import jin10_stock_map as jsm
    return jsm.load(date)


@router.get("/jin10-stock-map/stats")
def jin10_stock_map_stats(days: int = Query(30, ge=1, le=365,
                                           description="统计窗口（自然日）"),
                          user: dict = Depends(get_current_user)) -> Dict:
    """映射个股的走势统计（近 N 日：总体 / 分主线 / 分日 / 最好最差）。

    ★ 2026-12-20：描述性统计，基准 = 映射日开盘价（09:10 处理时开盘前可知）；
    未扣成本、不做显著性检验，不进决策链。
    """
    from app import jin10_stock_map as jsm
    return jsm.stats(days)


@router.get("/jin10-stock-map/detail")
def jin10_stock_map_detail(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                           user: dict = Depends(get_current_user)) -> Dict:
    """某日的「AI 解读 → 个股映射」明细 + 每只票的收益与近端收盘序列（历史回放用）。"""
    from app import jin10_stock_map as jsm
    return jsm.detail(date)


@router.post("/jin10-stock-map/refresh")
def jin10_stock_map_refresh(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                            force: bool = Query(False, description="强制重算（忽略缓存）"),
                            user: dict = Depends(get_current_user)) -> Dict:
    """手动生成/重算金十个股映射（LLM 1 次，按日缓存）。

    若当日还没有 AI 主线归纳（`summary:<date>`）会先调 `jin10_tidy.summarize()` 补上；
    失败不影响回读（返回 `map` + 最新 `data`）。
    """
    from app import jin10_tidy as jt
    from app import jin10_stock_map as jsm
    out: Dict = {"ok": True}
    try:
        base = jt.load(date) or {}
        d = str(base.get("date") or "")[:10]
        if d and not base.get("summary"):
            out["summary"] = jt.summarize(d)
        out["map"] = jsm.build(d, force=force) if d else {"ok": False, "error": "无金十汇总数据"}
    except Exception as e:
        out["map"] = {"ok": False, "error": str(e)[:120]}
    try:
        out["data"] = jsm.load(date)
    except Exception as e:
        out["data"] = {"themes": [], "note": f"读取失败: {str(e)[:80]}"}
    return out


@router.get("/stagflation")
def stagflation(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                user: dict = Depends(get_current_user)) -> Dict:
    """宏观组合风险档：`滞胀交易` 状态位（2026-10-30，简报第 1 项）。

    ★ **只标注，不覆盖 `direction.score`**。返回里的 `advisory` 就是前端该显示的文案。
    ★ 与 crowding_watch 同一套回退语义（`date <= 请求日` + `fallback`）。
    """
    from app import stagflation as st
    return st.load(date)


@router.get("/ai-basket-watch")
def ai_basket_watch(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                    user: dict = Depends(get_current_user)) -> Dict:
    """AI 硬件主线篮子回撤观察器（纯观察，不进决策链）。"""
    from app import ai_basket_watch as ab
    return ab.load(date)


@router.get("/breadth-divergence")
def breadth_divergence(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                       user: dict = Depends(get_current_user)) -> Dict:
    """广度-指数背离观察器（等权 vs 市值加权，纯观察，不进决策链）。

    ★★ 2026-11-22（用户："可以" —— 承接 11-20 复盘）：
      11-20 沪指 -1.23%，但全市场个股**平均 -4.18%**、92% 在跌。
      指数被权重股拉抬掩盖广度崩塌 ⇒ "沪指跌 3% 才减仓"式的指数风控会完全失效。

    【为什么不读现成指数】项目没有持久化指数日线
      （`market_snapshot` 是个股快照；`market_tail_snapshot.idx_json` 只有当天尾盘）。
      改用 `stock_facts_wide` 的 `chg_pct × float_cap_yi` 自算，
      口径自洽；实测 11-20 算得 -1.44%，与当日沪指 -1.23% 吻合。

    ⚠️ **刻意不**进 `market_regime` / 评分 / 闸门：本端点只输出事实。
    ⚠️ 日频（日批快照）⇒ 收盘后才有当天值，盘中不更新。
    """
    from app import breadth_divergence as bd
    return bd.snapshot(date)


@router.get("/cross-market-watch")
def cross_market_watch(user: dict = Depends(get_current_user)) -> Dict:
    """跨市场异动观察器（外围指数极端异动 + 中国 vs 日韩区域背离）。

    纯观察，**不进决策链**。数据全部来自 `app.macro` 的共享 60s 缓存 ⇒ 零新增请求。

    ★★ 2026-11-05（用户："KOSPI -5.28%、恒科 +5.55%，这样的异常怎么解读"）：
      这组数据的价值是**方向相反** —— 美日韩半导体链跌、中国科技涨。
      若真是"行业景气上升"，两边该同向；反向只能说明是资金再分配。
      ⇒ 系统此前完全看不到：`_external_panic` 只看日经 < -2%（当天 -1.79% 差 0.21 个点），
        KOSPI 面板早就有但没有任何判定读它，更没有"区域背离"这个概念。

    ⚠️ 刻意**不**改 `_external_panic`：那个结果进 `market_regime`，会连锁改
       评分权重 / 准入闸门 / 模拟盘 —— 为一个新阈值让整批股票分数漂移，不划算。
       本端点只输出事实，要不要行动由人决定。
    """
    from app import cross_market_watch as xmw
    return xmw.snapshot()


@router.get("/tell-watch")
def tell_watch(user: dict = Depends(get_current_user)) -> Dict:
    """跨市场危险信号（tell）检测器 —— **纯观察，不进决策链**。

    用户（2026-11-16）：把盘后分析里的那张清单固化成常驻检查
    「黄金 / 人民币 / 美元 / A50 / 涨跌比 / 铜油 / 美债」——
    全灭说明恐慌没有扩散（只是箱体内轮动），点亮越多越像流动性问题。

    ★ 判据是**单日变化率**，不是绝对价位：3850 那种数字会随中枢漂移，
      写死就等于一年后自动失效。

    ⚠️ 刻意**不**改 `market_regime._external_panic()`：它进 regime ⇒
       连锁改评分权重/准入闸门/模拟盘。本端点只输出事实。
    ⚠️ 零新增外部请求：全部读 `app.macro` 的 60s 共享缓存 + 内存宽度。
    """
    from app import tell_watch as tw
    return tw.snapshot()


@router.get("/copper-watch")
def copper_watch(user: dict = Depends(get_current_user)) -> Dict:
    """铜裁决器 —— **纯观察，不进决策链**。

    油价下跌时市场在讲两个相反的故事：**供给驱动**（D1，铜企稳）
    还是**需求驱动**（D2，铜同步暴跌）。**单看油价分不出来，分开它们的正是铜。**

    ★ 本端点把 `flash/llm.py` prompt 里既有的 D1/D2 判据**显式化成确定性输出** ——
      那段判据原本只写给 LLM 看，系统侧无法核对，同一行情可能被解释成两种。
    ⚠️ 判据是单日涨跌 ⇒ `confidence` 恒为 `low`，只作方向提示。
    ⚠️ 零新增外部请求：读 `app.macro` 60s 共享缓存。
    """
    from app import copper_watch as cw
    return cw.snapshot()


@router.get("/event-targets")
def event_targets(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                  themes: Optional[str] = Query(None, description="逗号分隔的主题，不传则自动取前 2"),
                  top: int = Query(3, ge=1, le=10, description="每个行业取前几只"),
                  user: dict = Depends(get_current_user)) -> Dict:
    """事件 → 观察名单落点（主题 → 受益行业 → 具体标的的当前状态）。

    **纯观察，不进决策链**。数据全来自 `stock_facts_wide`（日批产物）⇒ 零新增请求。

    ★★ 2026-11-05（用户："昨天 Kimi 分析出重大利好、创业板 +6.40%，系统却没到能买的
      条件，我错过了。重头做你会加什么？"）：
      信息层已经够满（flash_brief / jin10_tidy / thesis_tracker / scenario_watch），
      缺的是**最后一跳** —— 从"伊朗缓和是利好"到"今天具体看哪只、它什么状态"。
      `flash_brief` 只到板块级（"影响 原油/军工/黄金"），落不到标的。

    ★ 红线：**不给买卖建议**。输出的每条都只是事实（评分/距高点/主力 5 日/筹码位置），
      `risks` 主动标出"贴近高点/主力流出/筹码高位"，就是为了对冲"名单=推荐"的误读。

    ⚠️ 行业口径的坑（第一版实测踩过，详见 `app/event_targets.py` 文件头）：
      只用 49 个粗行业做映射时，"黄金贵金属"会返回云铝股份、"原油能源"会返回锂矿，
      **答非所问比不做还糟** ⇒ 现在改成「粗行业圈范围 + 名称关键词收口」。
    """
    from app import event_targets as et
    tl = [x.strip() for x in (themes or "").split(",") if x.strip()] or None
    return et.build(day=date, themes=tl, top=top)


@router.get("/event-targets/themes")
def event_targets_themes(user: dict = Depends(get_current_user)) -> Dict:
    """可用主题列表（近 7 天快讯条数 + 是否已配行业映射）。"""
    from app import event_targets as et
    return {"themes": et.list_themes()}


@router.get("/range-watch")
def range_watch(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                state: Optional[str] = Query(None, description="下沿/上沿/中部/破位/突破"),
                limit: int = Query(300, ge=1, le=3000),
                user: dict = Depends(get_current_user)) -> Dict:
    """震荡区间识别（每只票的箱体上下沿、位置、持续天数）。

    **纯观察，不进决策链**。读 `range_watch` 表（日批产物），零外部请求。

    ★★ 2026-11-05（用户："底部震荡常匪夷所思、散户易被洗下车"）：
      排查发现**结构性缺陷** —— 系统所有卖出判据都是**幅度**
      （−8% / 回撤 8% / 固定 3 日），**没有"这个跌幅在箱体什么位置"的坐标**。
      在区间下沿，−8% 可能只是日常试探，但规则眼里和"趋势破位"长得一模一样。

    ★ 区间口径（详见 `app/range_watch.py` 文件头）：
      · 上下沿取**前 59 日**高低点（不含当日，否则当日永远在自己区间内）
      · `range_days` = 收盘价连续待在区间内的天数（回溯需 >60 根，见 MIN_BARS）
      · 振幅须在 15%~35%、持续 ≥15 日才算"区间"（太窄是死水，太宽是趋势）

    ★ 返回里 `mine` 是**我的持仓切片** —— 用户最关心"我手上这些在不在箱体里"。
    """
    from app import range_watch as rg
    return rg.load(date, state=state, limit=limit)


@router.get("/tier-watch")
def tier_watch(codes: Optional[str] = Query(None, description="逗号分隔；空=取当前持仓"),
               date: Optional[str] = Query(None, description="箱体日期，默认最新"),
               live: bool = Query(True, description="是否用实时价重算箱体位置"),
               user: dict = Depends(get_current_user)) -> Dict:
    """持仓 / 指定个股的**分级观察**（含「上涨质量」证据）。

    ★ 2026-11-25（用户："每天都要盯好几个股票，顾不过来，也不知道支撑位和阻力位，
      上涨是正常的还是套人的"）：
      · 支撑/阻力 = `range_watch` 的箱体下沿/上沿（日批口径，前 59 日高低点）
      · 位置 `pos_in_range` 用**实时价**重算（箱体本身不重算）
      · **上涨质量**是新能力：`washout_alert` 只回答"跌到下沿是洗盘还是破位"，
        这里是它的镜像——"涨到上沿/上涨途中是正常还是诱多"，四条证据见模块 docstring。

    ⚠️ 观察器：不改评分、不进闸门、不生成买卖指令；四条证据的阈值**未回测校准**。
    """
    from app import stock_tier_watch as tw
    cs = [x.strip() for x in (codes or "").split(",") if x.strip()]
    return tw.tier_view(cs or None, day=date, live=live)


@router.get("/tier-alert/summary")
def tier_alert_summary(date: Optional[str] = Query(None, description="YYYY-MM-DD"),
                       user: dict = Depends(get_current_user)) -> Dict:
    """当天**已推过**的分级提醒（核对用：为什么这只票没再提醒 —— 因为今天推过了）。

    ★ 2026-11-25（用户："需要推送企微"）：推送去重**落库**（`tier_alert_log`，
      主键 `(date, code)`），不用进程内 dict —— 后者在进程重启后会重推
      （项目在 2026-09-25 踩过这个坑："一直在发企微"）。
    """
    from app import tier_alert as ta
    return ta.summary(date)


@router.get("/people-watch")
def people_watch(people: int = Query(83, description="people_org_id，默认 83=特朗普"),
                 days: int = Query(30, ge=1, le=180),
                 limit: int = Query(20, ge=1, le=100),
                 user: dict = Depends(get_current_user)) -> Dict:
    """人物立场时间线（同一人物跨天讲话的原文 + 金十高亮关键句）。

    **纯观察**：只呈现原文与编辑高亮句，**不做立场判断、不做多空解读**。

    ★★ 2026-11-05（用户给出接口并指出"这个不是实时的"）：
      `GET /api/free-flash/list?people_org_id=...` 是编辑**整理后**发布的，
      有延迟（实测 11-05 22:00 时最新一条是 11-05 01:29）。实时只能看快讯流。
      ⇒ 本端点**只负责历史结构化**（T-1 及更早），当日实时归 `flash_brief`。

    ★ 关键发现：金十把重要句标了红色（`rgb(235,69,57)`）+ `<b>` 粗体
      ⇒ 直接取编辑的高亮，**不烧 LLM**，也避免"模型总结损耗原文"。
    """
    from app import people_watch as pww
    return pww.timeline(people, days=days, limit=limit)


@router.get("/people-watch/people")
def people_watch_people(user: dict = Depends(get_current_user)) -> Dict:
    """关注名单 + 各人已落库条数/最新日期。"""
    from app import people_watch as pww
    return {"people": pww.list_people()}


@router.post("/people-watch/refresh")
def people_watch_refresh(days: int = Query(30, ge=1, le=180),
                         user: dict = Depends(get_current_user)) -> Dict:
    """手动拉取（需 `JIN10_X_TOKEN`）。日批也会自动跑一次。"""
    from app import people_watch as pww
    return pww.sync_all(days=days)


@router.get("/observer-review")
def observer_review(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                    refresh: bool = Query(False, description="强制重算（消耗 1 次 LLM）"),
                    user: dict = Depends(get_current_user)) -> Dict:
    """观察器 LLM 解读（反弹/反转定性 + 验证条件）。**只解读，不进决策链**。

    ★ 按日缓存 + 数据指纹：30 分钟内且读数未变 ⇒ 读缓存（免费）；
      `refresh=true` 强制重算。前端默认**点按钮才请求**，避免开页面就烧 LLM。
    """
    from app import observer_review as orv
    r = orv.analyze(date, refresh=refresh)
    if r.get("ok"):
        return r
    return {"ok": False, "date": r.get("date"), "error": r.get("error")}


@router.get("/scenario-watch")
def scenario_watch(date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新"),
                   user: dict = Depends(get_current_user)) -> Dict:
    """磨底 2.0 推演证伪记分卡（纯观察，不进决策链）。"""
    from app import scenario_watch as sw
    return sw.load(date)


@router.get("/workbench-scan/preview")
def workbench_scan_preview(user: dict = Depends(get_current_user)) -> Dict:
    """只读预览：现在采一档、与当日最近一档比，**不写库**（可反复调用）。

    用于上线前验证取数口径/阈值；盘中调用会发 1 次腾讯指数请求。
    """
    from app import workbench_scan
    return workbench_scan.preview()
