"""
================================================================================
【文件作用】内置定时调度器（FastAPI lifespan 启动的 asyncio 后台任务）
================================================================================

循环（时间均为北京时间；下列为主要几条，完整清单见文件末尾 start()）：
  快讯轮询  flash_loop   每 10 分钟全天（无新事件近零成本）
  信号跟踪  track_loop   每 15 分钟，仅 A 股交易时段实际执行
  三段复盘  review_loop  每分钟检查时间窗（09:10/11:32/15:03），每日各一次
              ★ 2026-09-25：盘前/盘后两段会**顺带落一次情绪快照**（`_snapshot_emotion`）
                —— 供「盘前预判 vs 当日实际」对账（P3），使该闭环不依赖用户是否在线。
  盘中告警  intraday_alert_loop  交易时段每 3 分钟（9:40-11:30 / 13:00-15:00）
              ★ 2026-09-25：14:30 窗口**顺带落一次尾盘基线**（`_snapshot_tail_baseline`）
                —— 供「14:30 承接（回封/抢筹/跳水）」对比（C2）。⚠️ 内存行情只有当前值，
                不在当时记就无法事后还原（本项目无分时数据）⇒ 必须在窗口内落库。

时间窗 + "今日已跑"标记（schedule_state.json）共同保证幂等：
错过窗口（如服务重启）会在窗口后补跑一次，同一天不会重复跑。
所有同步网络/LLM 工作通过 asyncio.to_thread 放线程池，不阻塞事件循环。
================================================================================
"""

import asyncio
import os
# ★ 2026-11-08：`time` 原来**没导入**，但第 296 行（health_loop 的缓存陈旧巡检）用了
#   `time.strftime` / `time.gmtime`。那条分支只在 `data_date` 缺失时才走（有 data_date 就短路），
#   所以一直没炸——但一旦腾讯快照缺 `data_date`，这里会 `NameError`，
#   而它处在 `try/except Exception` 里 ⇒ **巡检静默失效**（行情陈旧也不再告警）。
#   由 pyflakes `undefined name` 检出（与 `etf_quote_loop` 同批）。
import time

from app.flash import service, store, rules, calendar, wechat
from app.flash.source import FLASH_COOKIE
from app.flash.llm import llm_configured
from app.flash.wechat import WECHAT_WEBHOOK

# 调度参数（可用环境变量覆盖；轮询便宜——LLM 只在新事件簇时才触发，收紧间隔不加 token 成本）
#   FLASH_POLL_INTERVAL_SEC  快讯轮询间隔，默认 300（5分钟）。再小要留意金十限流/Cookie 风险。
#   TRACK_INTERVAL_SEC       信号跟踪间隔，默认 300（5分钟），仅盘中执行。
# ★★ 2026-11-10（用户："快讯解读延迟比较严重，交易时段改到 60，其余保持 300s"）：
#   **分时段轮询** —— 盘中快讯价值最高（开盘/异动/突发），60s；
#   非盘中 5 分钟足够（金十全天都有内容，但夜里 5 分钟与 1 分钟对判断无差别，
#   且能显著降低请求数、避开金十风控）。
#   ⚠️ 下限**护栏**：原实现 `int(os.environ.get(...))` 无下限，误设 `5` 会让金十
#     每秒被请求一次（免费接口 + Cookie 鉴权，极易被限流/封）。现 `max(30, ...)`。
#   ⚠️ env 语义变化：`FLASH_POLL_INTERVAL_SEC` 现在指**盘中**间隔（原为唯一间隔）；
#     若线上仍配着 300，等价于"盘中/非盘中都 300"（即退化为原行为），不会突然提速。
FLASH_POLL_INTERVAL = max(30, int(os.environ.get("FLASH_POLL_INTERVAL_SEC", "60")))
FLASH_POLL_INTERVAL_OFF = max(60, int(os.environ.get(
    "FLASH_POLL_INTERVAL_OFF_SEC", "300")))
TRACK_INTERVAL = int(os.environ.get("TRACK_INTERVAL_SEC", "300"))
REVIEW_WINDOWS = {               # 复盘窗口：任务名 → (开始分钟, 结束分钟)（北京时间）
    # 窗口刻意加宽以支持"错过补跑"：本机部署的电脑不是 24 小时开机，
    # 只要当天窗口内开机（结合"当日已跑"标记），错过的复盘会自动补上。
    "premarket":  (550, 690),    # 09:10-11:30（上午任意时刻开机都能补盘前）
    "lunchbreak": (692, 780),    # 11:32-13:00（午休任意时刻开机都能补午盘）
    "postmarket": (903, 1439),   # 15:03-23:59（晚上开机也能补盘后）
}

# ★ 2026-09-24：**失败重试间隔**（复盘 & 盘前简报共用语义）。
#   为什么必须拉开：`llm.py` 的 provider 熔断判据是「**连续失败 2 次 → 熔断 30 分钟**」，
#   而循环原先每 60s / 120s 就重试一次 ⇒ 真失败会在**几分钟内**把 30 分钟熔断触发掉，
#   之后窗口内剩余时间全部空转（盘前窗口只有 140 分钟）⇒ 用户看到"一直失败/又失败"。
#   10 分钟间隔可显著减缓累积速度，也让每次重试都是**真实尝试**而非空转。
RETRY_INTERVAL_SEC = int(os.environ.get("SCHED_RETRY_INTERVAL_SEC", "600") or 600)
_review_last_try = {}            # {phase: ts} 上次尝试时间（进程内；重启后立即重试，可接受）

# 运行状态（/api/flash/status 读取）
status = {
    "running": False,
    "started_at": None,
    "last_flash_poll": None,
    "last_track": None,
    "last_reviews": {},          # {phase: 时间}
    "last_backtest_backfill": None,
    "last_backtest_preheat": None,
    "last_score_snapshot": None,
    "last_market_snapshot": None,
    "last_am_snapshot": None,          # ★ 2026-11-01：11:30 早盘定稿落库时刻
    "last_workbench_scan": None,
    "last_open_confirm": None,
    "last_news_alert": None,
    "last_news_history": None,
    "config": {
        "flash_interval_sec": FLASH_POLL_INTERVAL,
        "flash_interval_off_sec": FLASH_POLL_INTERVAL_OFF,   # ★ 2026-11-10 分时段
        "track_interval_sec": TRACK_INTERVAL,
        "flash_cookie_configured": bool(FLASH_COOKIE),
        "llm_configured": llm_configured(),
        "wechat_configured": bool(WECHAT_WEBHOOK),
    },
}


# 任务失败企微提醒：当天每任务最多一次（防刷屏）
_failure_notified = set()


def _notify_failure(task: str, err: str):
    """核心定时任务失败 → 企微推送。当天同一任务只提醒一次。"""
    today = rules.beijing_now().strftime("%Y-%m-%d")
    key = f"{task}|{today}"
    if key in _failure_notified:
        return
    _failure_notified.add(key)
    try:
        from app.flash.wechat import push_markdown_batched
        push_markdown_batched(
            f"⚠️ {task}失败",
            f"> **任务：** {task}\n> **时间：** {rules.beijing_now().strftime('%H:%M')}\n"
            f"> **错误：** {err}\n\n请查看后端日志排查（数据源可能临时不可用，次日窗口内自动重试）。",
            force=True, category="alert")
    except Exception as e:
        print(f"[scheduler] 企微通知失败: {e}")


async def _run_sync(fn, *args):
    """把同步阻塞工作丢线程池执行，异常吞掉（循环不能死）。

    ★ 2026-11-29 审查修正：原实现在 `finally` 里调 `db._reset_pg_conn()`，
      但 `database.py` 已改为**共享单连接 + 进程内锁串行**（a4ff6988）。
      共享连接下，调度器任务结束就 reset 会把**别的线程正在用的连接**关掉
      ⇒ 并发事故。连接生命周期已由 database 自己管理，这里不要再碰。
    """
    try:
        return await asyncio.to_thread(fn, *args)
    except Exception as e:
        print(f"[scheduler] 任务异常 {fn.__name__}: {e}")
        return None


async def flash_loop():
    """快讯轮询循环。"""
    while True:
        result = await _run_sync(service.poll_flash_once)
        if result:
            status["last_flash_poll"] = result
        # ★ 2026-11-10：分时段 —— 盘中快、其余慢（见 FLASH_POLL_INTERVAL 上方注释）。
        #   判据用 `rules.get_china_market_status()["is_open"]`（与 track_loop /
        #   portfolio_alert_loop 同一口径，含午休与集合竞价的判定）
        try:
            _open = bool(rules.get_china_market_status().get("is_open"))
        except Exception:
            _open = False          # 状态取不到 ⇒ 按"非盘中"走慢档（宁可慢，不滥发请求）
        await asyncio.sleep(FLASH_POLL_INTERVAL if _open else FLASH_POLL_INTERVAL_OFF)


async def track_loop():
    """信号跟踪循环（仅 A 股交易时段执行实际工作）。"""
    while True:
        market = rules.get_china_market_status()
        if market["is_open"]:
            result = await _run_sync(service.track_signals_once)
            if result:
                status["last_track"] = result
        await asyncio.sleep(TRACK_INTERVAL)

async def portfolio_alert_loop():
    """持仓双口径提醒（盯盘计划 G4）：交易时段 60s 一查（读行情缓存，零外呼）。

    失败不抛（提醒层，绝不影响主链）；只读模式不跑（同 track_loop 语义）。"""
    from app.portfolio_alerts import check_once
    while True:
        try:
            m = rules.get_china_market_status()
            if m.get("is_open"):
                await asyncio.to_thread(check_once)
        except Exception as e:
            print(f"[scheduler] portfolio_alert: {e}")
        await asyncio.sleep(60)


async def tier_alert_loop():
    """★★ 2026-11-25（用户："需要推送企微"）：持仓**分级观察**的盘中提醒。

    与 `portfolio_alert_loop`（已停用）的分工：
      · 那条是**当日浮亏**口径（-8% 之类）；
      · 本条是**箱体位置 + 上涨质量**口径（顶到上沿/缩量上涨/主力流出/长上影）。
    两者判据不同、可能同时命中 —— 那是信息冗余不是 bug。

    ⚠️ 推送频率由 `tier_alert.check_once` 内部收紧：
      只在 tier=alert 时推、每只票每天最多一次（落库主键去重）、多次合并成一条。
      **绝不能**跟着前端 30s 轮询的频率推。
    ⚠️ 检查间隔 5 分钟（`TIER_ALERT_INTERVAL_SEC`）：`tier_view` 会调 `get_stock`
      取实时价（60s 缓存），10 只票 5 分钟一次 ≈ 2 次/分钟，成本可忽略。
    """
    from app import tier_alert
    while True:
        try:
            m = rules.get_china_market_status()
            if m.get("is_open"):
                await asyncio.to_thread(tier_alert.check_once)
        except Exception as e:
            print(f"[scheduler] tier_alert: {e}")      # ASCII（铁律⑥）
        await asyncio.sleep(tier_alert.CHECK_INTERVAL)



async def watch_radar_loop():
    """★★ 2026-11-28（用户："个股分时盯盘，最多 5 只，突破/压单要即时提醒"）。

    盘中每 60 秒扫一次；≤5 只拼**一个** HTTP 请求（低资源是硬要求）。
    与 `tier_alert_loop` 分工：那条看**持仓**箱体位置，本条看**用户自选清单**
    的关键位突破/跌破 + 盘口大单 —— 判据不同，可能同时命中，属信息冗余。
    """
    from app import watch_radar
    while True:
        try:
            m = rules.get_china_market_status()
            if m.get("is_open"):
                await asyncio.to_thread(watch_radar.scan_once)
                # ★ 2026-12-02（用户："个股盯盘更希望看到仓位管理指导"）：
                #   预热仓位指导 —— `position_sizing` 冷启动 **5.87s**（拉 K 线+宏观面板），
                #   不预热的话用户**打开盯盘页要干等 6 秒**。
                #   本函数自带 5 分钟缓存 ⇒ 每 60 秒调一次实际只算 1/5 的次数。
                await asyncio.to_thread(watch_radar.position_guide)
        except Exception as e:
            print(f"[scheduler] watch_radar: {e}")      # ASCII（铁律⑥）
        await asyncio.sleep(watch_radar.CHECK_INTERVAL)


_emotion_snap_day = {}           # {phase: "YYYY-MM-DD"} —— 进程内"今天已落快照"标记


async def _snapshot_emotion(phase: str) -> None:
    """顺手落一次「情绪快照」（P3 对账闭环的数据来源）。**失败静默、绝不影响复盘**。

    ★ 为什么挂在这里（2026-09-25，用户批准「加日批定时落库」）：
      `emotion_review` 对账需要每天的「预判」（盘前）+「实际」（收盘后）两个时点，
      而原先落库**只靠"有人访问 `/api/market/emotion`"触发**（前端 120s 轮询 / 日批
      `trader_brief`）⇒ 某天没打开工作台 ⇒ **那天就没有预判**，对账缺一格。
      挂在**已有的**复盘窗口里（09:10 / 15:03）⇒ 不再依赖用户在线。
    ★ 为什么不另起一个定时循环：`market._save_emotion_daily` **自身幂等**
      （盘前已有预判则不写、盘后同一 `as_of` 则不写）⇒ 本循环失败重试时重复调用**无害**，
      也不必新增 `start()` 注册与 `READ_ONLY` 开关判断（本循环在只读模式下本就保留）。
    ⚠️ 窗口是**宽的**（premarket 09:10-11:30 / postmarket 15:03-23:59，为支持"错过补跑"）
      ⇒ `as_of` 可能是 10:30 或 20:00，**不等于窗口起点** ⇒ 对账页已逐条显示时刻，不假装。
    """
    if phase not in ("premarket", "postmarket"):
        return          # 午休那次跳过：中午既不是"预判"也不是"收盘实际"
    # ⚠️ 用**进程内**标记而不是往 `schedule_state` 写一行：本函数在 `run_review` **之前**调用，
    #   若那行写失败会抛异常 ⇒ 被 review_loop 的外层 except 兜住 ⇒ **当天复盘被整个跳过**
    #   （"落个快照"的小事拖垮复盘，代价完全不对等）。进程内标记零 DB 依赖 ⇒ 无此风险。
    #   重启后窗口内会再落一次 —— 无害，`market._save_emotion_daily` 自身幂等。
    day = rules.beijing_now().strftime("%Y-%m-%d")
    if _emotion_snap_day.get(phase) == day:
        return
    try:
        from app.routers.market import market_emotion
        val = await _run_sync(market_emotion)
        # ⚠️⚠️ 必须判 `val` 非空才记标记：`_run_sync`（本文件）**自己吞异常并返回 None**
        #   （"循环不能死"的设计）⇒ 上面那个 `except` 基本不会触发 ⇒ 若不判 val，
        #   `market_emotion` 真失败时会被当成功**记上标记** ⇒ 当天不再重试 ⇒ **丢失当天快照**。
        if val:
            _emotion_snap_day[phase] = day      # 成功才记（失败留给下一轮重试）
        print(f"[scheduler] emotion snapshot ({phase}): "
              f"verdict={(val or {}).get('verdict')}, recorded={bool(val)}")   # ASCII
    except Exception as e:
        print(f"[scheduler] emotion snapshot failed ({phase}, non-fatal): {e}")


async def review_loop():
    """三段复盘循环：交易日 + 到窗口 + 当日未跑 → 执行并标记。"""
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            # 非交易日不跑：REVIEW_WINDOWS 只按"一天中的时刻"判断，周末/节假日开机
            # 同样会命中 postmarket 的 15:03-23:59，白烧 LLM token 还会往复盘历史
            # 里写入无意义的记录（此前周六照跑三段复盘就是这个原因）
            if not rules.is_trading_day(now):
                await asyncio.sleep(60)
                continue
            for phase, (start, end) in REVIEW_WINDOWS.items():
                task_key = f"review_{phase}"
                if start <= t < end and not store.is_schedule_done(task_key):
                    # ★★ 2026-09-25：**先**落情绪快照（与复盘成败解耦）。
                    #   放在节流判断**之前**：万一 LLM 复盘持续失败，快照也能先落地
                    #   （若放在 `run_review` 之后，复盘失败就永远轮不到快照）。
                    #   自带幂等（进程内标记 + `market._save_emotion_daily` 自身幂等）⇒
                    #   这里不必再加判断，也不会重复落。
                    await _snapshot_emotion(phase)
                    # ★ 2026-09-24：失败重试间隔（原为每 60s 重试 ⇒ 几分钟就撞 30 分钟熔断）
                    if now.timestamp() - (_review_last_try.get(phase) or 0.0) < RETRY_INTERVAL_SEC:
                        continue
                    _review_last_try[phase] = now.timestamp()
                    print(f"[scheduler] 触发复盘: {phase}")
                    result = await _run_sync(service.run_review, phase)
                    # 只有成功（无 error）才标记完成；失败则允许窗口内重试
                    if result and not result.get("error"):
                        store.mark_schedule_done(task_key)
                        status["last_reviews"][phase] = result.get("time")
                        print(f"[scheduler] 复盘 {phase} 完成")
                    else:
                        err = result.get("error") if result else "任务异常（返回 None）"
                        print(f"[scheduler] 复盘 {phase} 失败，未标记完成（允许重试）: {err}")
                        # 推送失败提醒到企微（force=True：任务失败告警不受业务推送开关限制，
                        # 与 _notify_failure 语义一致；此前缺 force 导致复盘失败永远推不出去）
                        try:
                            from app.flash import wechat
                            wechat.push_markdown_batched(
                                f"⚠️ {phase} 复盘失败",
                                f"复盘阶段 **{phase}** 执行失败，将在窗口内重试。\n\n错误：{err}",
                                force=True, category="alert")
                        except Exception as e:
                            print(f"[scheduler] 推送失败提醒异常: {e}")
        except Exception as e:
            # ★ 循环保命（2026-09-08 实测）：循环体内的 is_schedule_done 是裸的
            #   Supabase 查询，一旦抛错整个任务静默死亡 → 当天三段复盘全不触发
            #   （窗口开着、其它循环一切正常、也无失败告警，极难排查）
            print(f"[scheduler] review_loop 单轮异常（循环继续）: {e}")
        await asyncio.sleep(60)


HEALTH_PROBE_INTERVAL = 300     # 健康探针：空闲时段也定期采样各数据源
# ★★ 2026-10-26（用户："找出 cpu/内存猛增的原因"）：两个高频循环改为**环境变量可调**。
#   实测（memory_probe）：早盘 09:18/09:31 threads 10→17、rss 144→193MB ——
#   每次全市场刷新都是一次"4000+ 只字典构建 + 上百次上游请求"，CPU 打满数秒；
#   Render 免费实例只有 0.1~0.5 核 ⇒ 刷新还没跑完下一轮又到，线程/内存叠高。
#   调大间隔（如 300）可直接降低峰值频率，不影响"看盘近似实时"（3~5 分钟一档）。
STOCK_CACHE_INTERVAL = int(os.environ.get("STOCK_CACHE_INTERVAL_SEC", "120"))


async def stock_cache_refresh_loop():
    """
    盘中行情缓存自动刷新（供评分排行 /score/batch/top 使用）。
    仅 A 股交易时段执行：refresh_all_stocks() 内部有 60 秒冷却，
    这里每 3 分钟触发一次，保证评分排行始终用近实时数据。
    非交易时段不执行（休市数据无意义，且浪费接口配额）。
    """
    fails = 0
    last_warn = ""
    last_intraday_warn = ""      # ★ 日内停更告警的去重键（按小时）
    while True:
        market = rules.get_china_market_status()
        if market["is_open"]:
            try:
                from app.tencent import refresh_all_stocks
                await asyncio.to_thread(refresh_all_stocks)
                fails = 0
            except Exception as e:
                fails += 1
                print(f"[scheduler] 行情缓存刷新失败(连续 {fails} 次): {e}")
            # ★★ 2026-12-13：**日内停更**巡检 —— 补下面那条"只比日期"的巡检的洞。
            #   实测 2026-11-27：缓存全天冻结在 09:37（8 个采样点 data_as_of 全一样），
            #   而 `data_date` 一直是 11-27 ⇒ 原巡检通过、零告警，E2 就在冻结宽度上判了一次。
            #   ⇒ 同日冻结必须单独喊出来（按小时去重，避免刷屏）。
            try:
                from app.routers.market import quote_freshness
                _fr = quote_freshness() or {}
                if _fr.get("stale"):
                    _ikey = rules.beijing_now().strftime("%Y-%m-%d %H")
                    if _ikey != last_intraday_warn:
                        last_intraday_warn = _ikey
                        _imsg = (f"行情缓存**日内停更**：{_fr.get('reason')}"
                                 f"（本轮前已连续失败 {fails} 次）"
                                 f" —— 宽度/涨停/评分都在用旧价，E2 事件判定可能失准")
                        print(f"[scheduler] [WARN] {_imsg}")
                        from app.flash.wechat import notify as _inotify
                        _inotify("alert", "⚠️ 行情缓存日内停更", _imsg, force=True)
            except Exception as _ie:
                print(f"[scheduler] 日内停更巡检失败: {str(_ie)[:90]}")
        else:
            # ★★ 2026-10-18（用户报"最新的快照有问题：行情 10-16 03:10 · 快照"）：
            #   本循环原先**只在盘中刷新**，非交易时段什么都不做 ⇒ 若进程在**盘后/夜间**
            #   重启（启动时恢复了当时那份快照），而**次日日批**又写了更新的快照，
            #   进程内存就永远停在那份旧快照上 —— 实测：内存 `data_date=10-15`、
            #   库里已是 `10-16`（10-17 02:53 写入），整个周末都在服务旧数据。
            #   ⇒ 非交易时段每次醒来都问一句「库里有没有更新的快照」，有就采纳。
            #   代价：一次只取两列的小 SELECT / 2 分钟（比用户看到错数据便宜得多）。
            try:
                from app.tencent import sync_snapshot_if_newer
                await asyncio.to_thread(sync_snapshot_if_newer)
            except Exception as e:
                print(f"[scheduler] 快照同步失败: {e}")
        # ★★ 2026-09-29：**行情缓存陈旧巡检**（每次醒来都查，同一天只告警一次）。
        #   为什么必须加（真实事故）：线上缓存冻结在 **09-24 收盘快照**、09-28 整个交易日
        #   的刷新都没成功，而失败路径只有一行 print（日志一滚就没了）⇒ 两天后是**用户
        #   肉眼**发现"中国海油盈亏一直 -0.61% 没变"才暴露。本项目最贵的故障类型就是
        #   **静默失效** ⇒ 让"停更"主动喊出来。
        #   期望值口径与 `routers.market._price_date()` 一致：交易日 9:15 后 ⇒ 今天；
        #   否则 ⇒ 最近已完成交易日（两者不可互换，盘中"已完成日"是昨天）。
        try:
            from app.tencent import _cache as _tq
            from app.flash.rules import (beijing_now as _bj_now, is_trading_day as _is_td,
                                         latest_completed_trading_day as _lctd)
            _ts = float(_tq.get("data_ts") or 0)
            #   时区：+8h 后走 gmtime ⇒ **与服务器时区无关**（Render 上是 UTC，别用 localtime）
            # ★★ 2026-10-18：**必须优先用 `data_date`（数据所属交易日）**。原先用 data_ts 的日期，
            #   而快照路径下 data_ts = saved_at（**写入时刻**）—— 实测线上 data_ts=10-16 03:10
            #   格式化后正好 == 期望日 10-16 ⇒ **巡检通过、零告警**，而内容其实是 10-15 收盘。
            #   （同一个坑的第三种形态：写入时刻冒充数据时刻。）
            _day = (str(_tq.get("data_date") or "").strip()[:10]
                    or (time.strftime("%Y-%m-%d", time.gmtime(_ts + 8 * 3600)) if _ts else "?"))
            _now = _bj_now()
            _expect = (_now.strftime("%Y-%m-%d")
                       if (_is_td(_now) and (_now.hour, _now.minute) >= (9, 15))
                       else str(_lctd())[:10])
            if _day != _expect and _day != last_warn:
                last_warn = _day
                _msg = (f"行情缓存陈旧: 数据 {_day} / 期望 {_expect}"
                        f"（快照={_tq.get('from_snapshot')}，本轮前已连续失败 {fails} 次）"
                        f"—— 现价/涨跌幅/持仓盈亏都会偏旧，检查腾讯源与上面的刷新失败日志")
                print(f"[scheduler] [WARN] {_msg}")
                # ★★ 2026-11-12（用户报"11 日的盘面速览显示的是 10 日的盘中实时，
                #   重新部署才正常"）：**本条告警原来只有 print** ⇒ 日志一滚就没了，
                #   用户只能靠肉眼发现"数据怎么不动"（2026-09-24 也是这么暴露的）。
                #   本项目最贵的故障就是静默失效 ⇒ 推一条企微，让"停更"主动喊出来。
                #   频次由 `last_warn` 兜住（同一天只推一次），不会刷屏。
                try:
                    from app.flash.wechat import notify as _notify
                    _notify("alert", "⚠️ 行情缓存陈旧", _msg, force=True)
                except Exception as _e:
                    print(f"[scheduler] 陈旧告警推送失败: {str(_e)[:70]}")
        except Exception as e:
            # ★ 2026-11-12：原来这里是 `except Exception: pass` —— 陈旧巡检**自身**
            #   出问题会被静默吞掉，于是"巡检失效"和"数据正常"在日志里长得一样。
            #   与本项目 11-08 修的 `edge_verify.clock_lines` 是同一个病。
            print(f"[scheduler] 行情陈旧巡检失败: {str(e)[:90]}")
        await asyncio.sleep(STOCK_CACHE_INTERVAL)


REALTIME_UPLIMIT_INTERVAL = int(os.environ.get("REALTIME_UPLIMIT_INTERVAL_SEC", "120"))
# ↑ 盘中实时涨停/炸板统计预热（默认与行情缓存同频；同理由 `*_SEC` 调大降 CPU）


async def realtime_uplimit_loop():
    """盘中实时涨停/炸板统计预热循环（2026-09-29）。

    ★ 为什么必须后台预热、不能在接口里现拉：全市场 3 批 `rt_k` 实测 **14s**
      ⇒ 接口内同步拉会阻塞事件循环（铁律④）且首访必超时。
      预热后 `/api/market/uplimit-realtime` 只读进程缓存（60s TTL）⇒ 秒回。
    ★ 仅交易时段执行（休市无意义且浪费 token 配额）；与 `stock_cache_refresh_loop`
      同为「用户交互路径依赖」⇒ 不受 READ_ONLY 约束（纯只读外部行情 + 内存缓存）。
    """
    while True:
        try:
            if (rules.get_china_market_status() or {}).get("is_open"):
                from app import realtime_uplimit
                await asyncio.to_thread(realtime_uplimit.refresh)
        except Exception as e:
            print(f"[scheduler] 实时涨停预热失败: {e}")      # ASCII（铁律⑥）
        await asyncio.sleep(REALTIME_UPLIMIT_INTERVAL)


FLASH_BRIEF_INTERVAL = 120      # 盘中异动判读检查（轻：只读缓存，命中才烧 LLM）


def _brief_tick():
    from app import flash_brief
    return flash_brief.maybe_auto_run()


async def brief_loop():
    """★★ 2026-10-24（用户："盘中变化异动的可直接触发 LLM，并浏览器通知"）。

    **系统级**自动解读：每 2 分钟醒一次，交易时段内若命中异动阈值
    （指数 |涨跌| ≥1% / 涨跌比极端 / 30min 内强快讯 ≥2 条）且冷却与日上限允许，
    就生成一次解读 → `/flash/notifications` 会把它变成浏览器通知。
    闸门全在 `flash_brief.maybe_auto_run()` 内部（交易时段 + 冷却 + 日上限）。
    """
    while True:
        try:
            await _run_sync(_brief_tick)
        except Exception as e:
            print(f"[scheduler] brief_loop error: {str(e)[:100]}")
        await asyncio.sleep(FLASH_BRIEF_INTERVAL)


async def health_loop():
    """
    健康探针循环：定期调用各数据源（内部自带埋点），保证健康状态持续刷新——
    没有它，安静的交易日里宏观/东财源只在 LLM 触发时才被采样，健康状态会失真。
    顺带预热缓存。每个源一次轻量请求，成本可忽略。
    """
    def _probe():
        try:
            from app.macro import get_macro_panel
            get_macro_panel()
        except Exception:
            pass
        try:
            from app.eastmoney import get_sector_flow
            get_sector_flow("industry", limit=5)
        except Exception:
            pass
        try:
            from app.signals import tracker
            tracker.get_etf_quotes()
        except Exception:
            pass
    while True:
        await _run_sync(_probe)
        await asyncio.sleep(HEALTH_PROBE_INTERVAL)


# 宏观每日快照：工作日早盘锁定（08:55-13:00 窗口生成一次，跨重启幂等）
# 窗口放宽到午休前：窄窗口（08:55-10:00）曾导致电脑未开机就整天错过，宏观回测无数据
MACRO_DAILY_WINDOW = (535, 780)   # 北京时间分钟：08:55-13:00

async def macro_daily_loop():
    """
    宏观快照每日锁定：工作日早盘前生成一次并落盘（macro_daily），
    当日方向分从此固定不漂移；错过窗口（>10:00）当天不再补。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "macro_daily"
        if (rules.is_trading_day(now)
                and MACRO_DAILY_WINDOW[0] <= t < MACRO_DAILY_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            print("[scheduler] 触发宏观每日快照锁定")
            try:
                from app.macro import get_macro_snapshot
                snap = await asyncio.to_thread(get_macro_snapshot)
                store.save_macro_daily(snap)
                store.mark_schedule_done(task_key)
                d = snap.get("direction", {})
                print(f"[scheduler] 宏观每日快照已锁定: {d.get('level')} {d.get('score')} "
                      f"(数据截至 {snap.get('data_time')})")
            except Exception as e:
                print(f"[scheduler] 宏观每日快照生成失败: {e}")
                _notify_failure("宏观每日快照", str(e))
        await asyncio.sleep(60)


# ── 人物立场时间线（金十「重要人物讲话」整理版）──
# ★★ 2026-11-06 补齐：`people_watch.sync_all` **此前只有
#   `POST /system/people-watch/refresh` 一个调用点，日批 / 调度器里从未注册** ——
#   而前端卡片却写着"等日批拉取（约 22:00）"，于是那张卡**永远是 0 条且无任何报错**。
#   这是最坏的一种失败：静默（看起来像"今天没人讲话"，实际是根本没去拉）。
#
# 时点为什么是 22:00：金十这个接口是**编辑整理后**发布的，有延迟 ——
#   实测 11-05 22:00 时，最新一条是 11-05 01:29。太早拉等于白跑（当天稿还没整理完）。
#   `days=30` 每次全量 + `ON CONFLICT DO NOTHING` ⇒ 当天漏的次日自动补，不会丢。
#
# 不加 `is_trading_day`：周末 / 节假日照样有人讲话（央行行长周末访谈很常见）。
PEOPLE_WINDOW = (1320, 1439)   # 北京时间 22:00-23:59


async def people_watch_loop():
    """每日 22:00 后拉一次「人物立场」（历史结构化，T-1 及更早）。

    当日实时**不在这里**：这个接口本身有延迟，实时归 `flash_brief` / 快讯流。
    """
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (PEOPLE_WINDOW[0] <= t < PEOPLE_WINDOW[1]
                    and not store.is_schedule_done("people_watch")):
                from app import people_watch as pww
                res = await asyncio.to_thread(pww.sync_all, 30)
                items = res.get("items") or []
                ok_n = sum(1 for x in items if x.get("ok"))
                if ok_n:
                    store.mark_schedule_done("people_watch")
                    print(f"[scheduler] 人物立场已拉取: 新增 {res.get('saved') or 0} 条 "
                          f"（{ok_n}/{len(items)} 人成功）")
                else:
                    # ★ 全部失败（多半是 JIN10_X_TOKEN 失效）**不记账**：
                    #   记账就把"一次 token 过期"变成"一整天空白"，而且没人知道。
                    #   不记账 ⇒ 5 分钟后自动重试，日志里也能看到原因。
                    errs = "；".join(
                        f"{x.get('name')}: {str(x.get('error'))[:40]}" for x in items[:3])
                    print(f"[scheduler] 人物立场全部失败（不记账，稍后重试）: {errs}")
        except Exception as e:
            print(f"[scheduler] 人物立场拉取失败: {e}")
            _notify_failure("人物立场", str(e))
        await asyncio.sleep(300)


# ── K线数据库缓存每日刷新 ──
KLINE_CACHE_REFRESHED_TODAY = False

async def kline_cache_refresh_loop():
    """
    每日盘后 15:30 自动刷新 K 线数据库缓存。
    刷新完成后当天不再重复。
    """
    global KLINE_CACHE_REFRESHED_TODAY

    while True:
        now = rules.beijing_now()
        h, m = now.hour, now.minute
        today = now.strftime("%Y-%m-%d")
        # ★ 2026-10-11：局部 `weekday = now.weekday()` 改为统一交易日判定（含 HOLIDAYS）
        #   —— 见文件末尾 `_heavy` 上方的"清扫 ②"留档。
        _is_td = rules.is_trading_day(now)
        
        # 工作日 15:30-23:59 触发刷新
        # ★ DATA_SOURCE=pack/local：K 线由 Actions 打包分发（kline-data 工作流），
        #   本进程不再逐只拉腾讯写库（读侧 get_cached_klines 已直读数据包）
        _pack_mode = False
        try:
            from app import pack_source as _ps
            _pack_mode = _ps.enabled()
        except Exception:
            pass
        if (_is_td and h >= 15 and m >= 30
                and not KLINE_CACHE_REFRESHED_TODAY and not _pack_mode):
            try:
                print(f"[scheduler] 开始每日 K 线缓存刷新...")
                from app.scoring.kline_cache import refresh_kline_cache
                result = await asyncio.to_thread(refresh_kline_cache)
                print(f"[scheduler] K 线缓存刷新完成: {result}")
                # 成功率过低告警：9/2、9/3 曾静默失败到只剩 18/44 只（应 ~500），
                # 读侧 36h 过期会让次日排行榜回退实时拉取（变慢且易触发WAF掉榜）
                _total = result.get("total") or 0
                _ok = result.get("refreshed") or 0
                if _total and _ok < _total * 0.8:
                    _notify_failure("K线缓存刷新",
                                    f"成功率仅 {_ok}/{_total}（{_ok / _total:.0%}），"
                                    f"明日评分将回退实时拉K线")
                KLINE_CACHE_REFRESHED_TODAY = True
            except Exception as e:
                print(f"[scheduler] K 线缓存刷新失败: {e}")
        
        # 跨天重置标记
        if h == 0 and m < 5:
            KLINE_CACHE_REFRESHED_TODAY = False
        
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 指标数据库缓存每日刷新 ──
# ★ 重活已外迁 GitHub Actions（.github/workflows/indicator-refresh.yml，北京 16:40）：
#   指标刷新是纯 CPU 活（300 只 × 500 根 K 线算 MA/MACD/RSI/KDJ/BOLL），且只读数据库
#   里的 kline_cache、不需要外网行情源，放 Actions（4 核）跑更合适。
#   本进程只需"读表算分"，设 ENABLE_HEAVY_JOBS=0 即可关闭本循环（默认开启，向后兼容）。
ENABLE_HEAVY_JOBS = os.environ.get("ENABLE_HEAVY_JOBS", "1").strip() != "0"

# ★ 只读模式（2026-09-07 崩溃循环对策）：
#   Render 免费实例仅 512MB 内存 + 临时磁盘（重启即清空）。每次重启都要重新
#   下载 31MB 数据包并解压成 126MB SQLite，再叠加十几个定时任务（战法扫描
#   2063 只、回测回填、资金流、主力行为…）→ 必然 OOM 崩溃 → 重启 → 重新下载
#   解压 → 再次 OOM 的死循环（日志特征：Started server process [1] 反复出现）。
#   RENDER_READ_ONLY=1 时只保留「API 服务 + 快讯 + 持仓跟踪 + 模拟盘」等必需
#   循环，其余全部关闭（重活交给 GitHub Actions 的定时任务）。
#   默认 0 = 行为完全不变，向后兼容。
# ★ 2026-09-09 迁移腾讯云：变量名新增通用别名 DEPLOY_READ_ONLY（RENDER_READ_ONLY
#   在自建服务器上语义别扭）。两个变量任一为 1 即进入只读模式。
READ_ONLY = (os.environ.get("RENDER_READ_ONLY", "0").strip() == "1"
             or os.environ.get("DEPLOY_READ_ONLY", "0").strip() == "1")
INDICATOR_CACHE_REFRESHED_TODAY = False

async def indicator_cache_refresh_loop():
    """
    每日盘后 16:00 自动刷新指标数据库缓存（在 K 线缓存刷新之后）。
    从 K 线缓存计算技术指标（MA/MACD/RSI/KDJ/BOLL），存入数据库。
    刷新完成后当天不再重复。
    """
    global INDICATOR_CACHE_REFRESHED_TODAY

    while True:
        now = rules.beijing_now()
        h, m = now.hour, now.minute
        # ★ 2026-10-11：局部 `weekday` 已废弃（统一用 `rules.is_trading_day(now)`，含 HOLIDAYS）
        
        # 工作日 16:00-23:59 触发刷新（确保 K 线缓存已刷新）
        # ★ 2026-10-11：`weekday < 5` → `rules.is_trading_day(now)`（节假日里有工作日；
        #   本循环是 **light（线上真跑）**，节假日跑会往 indicator_cache 写错位键）。
        if rules.is_trading_day(now) and h >= 16 and m >= 0 \
                and not INDICATOR_CACHE_REFRESHED_TODAY:
            try:
                print(f"[scheduler] 开始每日指标缓存刷新...")
                from app.scoring.indicator_cache import refresh_indicator_cache
                result = await asyncio.to_thread(refresh_indicator_cache)
                print(f"[scheduler] 指标缓存刷新完成: {result}")
                INDICATOR_CACHE_REFRESHED_TODAY = True
            except Exception as e:
                print(f"[scheduler] 指标缓存刷新失败: {e}")
        
        # 跨天重置标记
        if h == 0 and m < 5:
            INDICATOR_CACHE_REFRESHED_TODAY = False
        
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 每日 A 股大盘日报（19:30 起）──
# ★ 必须晚于「评分快照(18:00)」：日报要读 ranking_history，先落库才能取到当日榜单。
DAILY_REPORT_WINDOW = (1170, 1440)   # 北京时间 19:30-23:59


async def daily_report_loop():
    """盘后自动生成 A 股大盘日报（硬数据直填 + LLM 解读，见 app/daily_report.py）。

    ★★ 2026-10-08 修「**休市日写出假日键日报**」（实测事故，用户报"假期日批照跑"时挖出）：
      【现象】`daily_reports` 里躺着 6 个休市日的行 —— `09-25`（中秋）、
        `10-01/02/05/06/07`（国庆）；实测 `date=2026-10-01` 那行**标题写 10-01、
        正文却是 09-30 的行情**（"市场状态…判定日期 2026-09-30"）⇒ 键与内容不符，
        用户按日期翻日报会看到**错的**那一天。
      【两处根因（缺一不可）】
        ① 守卫只有 `now.weekday() < 5`（**只看星期，不认 A 股节假日**）——
           本项目**自己有** `rules.is_trading_day()`（含全年 `HOLIDAYS`），这条循环没用它；
        ② `run_daily_report()` **不传 `date`** ⇒ 内部 `date = _today()`（**运行日**）。
      【为什么以前以为修过了】2026-09-26 给"日批调用点"补了 `date=` 参数
        （`scripts/daily_batch.py::task_daily_report`），**漏掉这条 Render 路径**
        —— `run_daily_report` 的 docstring 还写着"默认 None ⇒ 手动/前端重算不受影响"。
      【口径】现在与本项目唯一口径对齐：`rules.is_trading_day()` + `latest_completed_trading_day()`
        （窗口在 15:00 后且已过交易日守卫 ⇒ 二者都等于"今天"）。
      ⚠️ 仍存的重复：本循环 19:32 先写、日批 20:43 再覆盖（**键相同**故只看得到一行，
         但**日报 LLM 每天烧两次**）。要根治得把本循环挪到日批之后当兜底，或加
         "日批已写则跳过"判据 —— 属独立议题，未在本轮处理（已记入记忆）。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now) and DAILY_REPORT_WINDOW[0] <= t < DAILY_REPORT_WINDOW[1]
                and not store.is_schedule_done("daily_report")):
            try:
                from app.daily_report import run_daily_report
                # ★ 必须显式传「交易日」：休市日/跨午夜时它 ≠ `_today()`
                #   （本项目反复踩过的"日期键两派"，见 routers/system.py 顶部注释）
                res = await asyncio.to_thread(
                    run_daily_report, date=rules.latest_completed_trading_day())
                if res and res.get("date"):
                    store.mark_schedule_done("daily_report")
                    status["last_daily_report"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 每日日报已生成: {res['date']} len={res.get('len')} "
                          f"pushed={res.get('pushed')}")
                else:
                    print("[scheduler] 每日日报生成异常")
            except Exception as e:
                print(f"[scheduler] 每日日报生成失败: {e}")
                _notify_failure("每日日报", str(e))
        await asyncio.sleep(120)


# ── 盘前研判逐日留档（★ 2026-12-27：定时生成 + 落库，补「逐日 bias 无留档」）──
#   此前 premarket_brief 只被 `GET /system/premarket/brief`（打开页面才现算、5 分钟缓存）
#   调用 ⇒ 没人开页面 = 当天没有判断、也回查不了历史。
#   窗口 = 08:55-09:30（与 macro_daily_loop 同起点，须在 09:30 开盘前）：
#     · 纯计算 + 行情/宏观读取，不调 LLM ⇒ 与 macro_daily 同类，不受 READ_ONLY 约束
#     · 非交易日跳过（build 会把休市日当"今天"生成错位记录）；schedule_state 跨重启幂等
#     · 失败不标记完成 ⇒ 窗口内下一轮（60s）重试
PREMARKET_BRIEF_WINDOW = (535, 570)     # 北京时间 08:55-09:30


async def premarket_brief_loop():
    """交易日盘前自动生成「盘前研判」并写 `premarket_brief_daily`（每日一次）。"""
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (rules.is_trading_day(now)
                    and PREMARKET_BRIEF_WINDOW[0] <= t < PREMARKET_BRIEF_WINDOW[1]
                    and not store.is_schedule_done("premarket_brief")):
                from app import premarket_brief as _pb
                d = now.strftime("%Y-%m-%d")
                r = await asyncio.to_thread(_pb.save_daily, d, True)
                if r.get("ok"):
                    store.mark_schedule_done("premarket_brief")
                    status["last_premarket_brief"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 盘前研判已留档: {d} {r.get('bias')} "
                          f"({r.get('confidence')}) score={r.get('score')} "
                          f"判定={r.get('validation_action') or '—'}")
                else:
                    print(f"[scheduler] 盘前研判留档失败（窗口内重试）: {r.get('error')}")
        except Exception as e:
            print(f"[scheduler] premarket_brief_loop 异常: {e}")         # ASCII（铁律⑥）
        await asyncio.sleep(60)


# ── 日批完成通知：**已改为事件驱动**（2026-09-26 二次修正）──
#   ★ 用户原话："我的方案是日批 actions 完成的时候发到企微，**而不是轮询的方式**"。
#   演进留档（防止日后有人"好心补回"轮询）：
#     ① 最初：**前端页面每 5 分钟自己重试**（拉）⇒ 用户否决"不要让页面自己等"；
#     ② 我改成：**后端每 5 分钟轮询三张表**判断齐了再推 ⇒ 用户再次否决"而不是轮询的方式"；
#     ③ 现方案：`daily-batch.yml` 跑完**主动** `POST /api/system/batch-done` ⇒ 后端收到即推
#        （**事件驱动**：通知时刻 = 完成时刻，零轮询）。
#   ⇒ 实现见 `app/routers/system.py` 的同名接口（含"三源就绪"校验，防止 Actions 提前回报）。
#   ⚠️ 本文件**不再保留任何相关循环** —— 请不要在这里重新添加轮询。


# ── 交易员决策简报·盘前（9:10 起，只读模式保留：只调 LLM + 一次推送）──
#   为什么放这里：简报要"开盘前"给出今日该关注/该防/该做；盘后那份由日批（Actions）
#   生成并推送（scripts/daily_batch.py 的 trader_brief 任务），两者以 (date, phase)
#   分别落库、互不覆盖。
#   窗口放宽到 11:30：本机/免费实例不是 24 小时开机，上午任意时刻醒来都能补上
#   （与 REVIEW_WINDOWS 的 premarket 同宽），配合 schedule_state 跨重启幂等。
TRADER_BRIEF_PREMARKET_WINDOW = (550, 690)   # 北京时间 09:10-11:30
TRADER_BRIEF_GIVEUP_MIN = 660                # 11:00 起：仍降级就推降级版兜底，不再等 LLM
_brief_try = {"ts": 0.0, "n": 0}             # 进程内：上次尝试时间 + 尝试次数（重启即重试，可接受）


async def trader_brief_premarket_loop():
    """工作日盘前生成决策简报并推企微（当日一次，跨重启幂等）。

    非交易日跳过：generate_trader_brief 以"当天日期"为键，周末跑会写出一条没有
    数据支撑的错日期简报，推了只会刷屏。

    ★★ 2026-09-24 重写失败处理（用户反馈「盘前 LLM 分析**又**失败」）：
      改前：`if md: mark_schedule_done(...)` —— 而 **LLM 失败时生成的是"规则骨架"，
            正文同样非空** ⇒ 照样标记当日完成 ⇒ **当天彻底失去 LLM 分析**（不再重试）。
            且循环每 2 分钟一轮、失败就立刻再来 ⇒ 快速触发 provider 熔断
            （`llm.py`：同一 provider 连续失败 2 次 ⇒ **熔断 30 分钟**），而盘前窗口
            只有 140 分钟 ⇒ 熔断后剩余时间全部空转 —— 这就是"又失败"的机制。
      改后：① **降级/失败都不标记完成**（窗口内可重试）；只有真拿到 LLM 正文才算成功；
            ② 重试间隔 `RETRY_INTERVAL_SEC`（默认 **10 分钟**）：减缓"连续失败"累积、
               避免把 30 分钟熔断触发在窗口前段，且每次重试都是**真实尝试**；
            ③ 第 2 次起 `reuse_data=True` ⇒ **复用已落库的采集结果**，不重新采集
               （采集含金十 mp-api 超时 20s / 两融等慢接口）—— 即用户说的
               「把内容存起来，等十分钟再触发」；
            ④ **窗口末兜底**：到 `TRADER_BRIEF_GIVEUP_MIN`（11:00）仍降级 ⇒ 推降级版
               并标记完成（保证每天至少有一条，不会因一直等 LLM 而整天没有简报）。
    """
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (rules.is_trading_day(now)
                    and TRADER_BRIEF_PREMARKET_WINDOW[0] <= t < TRADER_BRIEF_PREMARKET_WINDOW[1]
                    and not store.is_schedule_done("trader_brief_premarket")):
                st = _brief_try
                # ② 间隔未到就跳过（不空转；首次 n=0 时立即执行）
                if st["n"] and now.timestamp() - st["ts"] < RETRY_INTERVAL_SEC:
                    await asyncio.sleep(120)
                    continue
                st["n"] += 1
                attempt = st["n"]
                st["ts"] = now.timestamp()
                from app.trader_brief import generate_trader_brief
                # ★ force=True 必须：否则 force=False 会直接返回表里那条**降级**记录，
                #   根本不会重新调用 LLM（重试路径的关键组合，见 generate_trader_brief）
                # ★ ③ 第 2 次起复用已存内容（第 1 次是正常采集）
                res = await asyncio.to_thread(
                    generate_trader_brief, "premarket", True, attempt > 1)
                md = (res or {}).get("markdown") or ""
                degraded = (res or {}).get("degraded")
                give_up = t >= TRADER_BRIEF_GIVEUP_MIN
                if md and (not degraded or give_up):
                    # ① 只有真成功（无降级）或 ④ 窗口末兜底 才标记完成
                    store.mark_schedule_done("trader_brief_premarket")
                    status["last_trader_brief"] = rules.beijing_now().isoformat()
                    note = "（降级兜底：LLM 未恢复）" if degraded else ""
                    st.update({"n": 0, "ts": 0.0})
                    if wechat.BUSINESS_ALERTS_ENABLED and (
                            wechat.WECHAT_WEBHOOK or wechat._hook_for("brief")):
                        await asyncio.to_thread(
                            wechat.push_markdown_batched,
                            f"🧭 交易员决策简报（盘前）{note}", md, category="brief")
                    print(f"[scheduler] 盘前决策简报已生成{note}: {res.get('date')} "
                          f"{len(md)} 字（降级={degraded}；第 {attempt} 次尝试）")
                elif md:
                    print(f"[scheduler] 盘前决策简报降级（{degraded}）⇒ **不标记完成**，"
                          f"{RETRY_INTERVAL_SEC // 60} 分钟后重试（第 {attempt} 次尝试、"
                          f"正文 {len(md)} 字）")
                else:
                    print(f"[scheduler] 盘前决策简报正文为空 ⇒ {RETRY_INTERVAL_SEC // 60} "
                          f"分钟后重试（第 {attempt} 次尝试）")
        except Exception as e:
            print(f"[scheduler] 盘前决策简报失败: {e}")
            _notify_failure("盘前决策简报", str(e))
        await asyncio.sleep(120)


# ── 金十消息面 AI 解读 → 个股映射（交易日 09:10 起）──
# 2026-12-20 用户："在开盘日 9:10 开始处理消息（而非在日批阶段）"。
# 9:05 金十「A股盘前」才发布 ⇒ 9:10 抓当天第一批汇总，归纳 + 映射各 1 次 LLM。
# 窗口放宽到 11:30（与盘前简报同款：本机不保证 9:10 一定开机），用 schedule_state 跨重启幂等。
JIN10_MAP_WINDOW = (550, 690)      # 北京时间 09:10-11:30
_jin10_map_try = {"ts": 0.0, "n": 0}


def _run_jin10_stock_map(day: str, days: int = 7) -> dict:
    """同步：抓汇总 → 当日归纳 → 个股映射（to_thread 里跑，不阻塞事件循环）。"""
    from app import jin10_tidy as jt
    from app import jin10_stock_map as jsm
    cr = jt.compute(days=days)
    if cr.get("error") and not cr.get("saved"):
        return {"ok": False, "error": str(cr.get("error"))[:80]}
    data = jt.load(day) or {}
    if str(data.get("date") or "")[:10] != day:
        return {"ok": False, "error": "当日汇总尚未发布（不拿前一日冒充）"}
    if not data.get("summary"):
        sm = jt.summarize(day)
        if not sm.get("ok"):
            return {"ok": False, "error": f"AI 解读失败: {sm.get('error')}"}
    mp = jsm.build(day)
    if not mp.get("ok"):
        return {"ok": False, "error": f"个股映射失败: {mp.get('error')}"}
    # ★ 2026-12-20（用户："对消息映射的个股添加标记，类似题材轮动的候选池一样"）：
    #   映射成功后同步写入消息映射候选池（带「消息映射 + 方向 + 主线」标记，T+3 到期）。
    #   失败不阻塞映射主流程（观察器性质）。
    try:
        from app import watch_radar as wr
        wr.sync_news(day)
    except Exception as e:
        print(f"[scheduler] 消息映射候选池同步失败（忽略）: {str(e)[:70]}")
    # ★ 自愈补跑（原日批任务已移除）：顺带补 1 个「有解读但没映射」的最近日期，
    #   每次最多 1 天，避免一次烧太多 LLM。
    try:
        for md in jsm.missing_days(limit=1):
            if md != day:
                jsm.build(md)
    except Exception as e:
        print(f"[scheduler] 金十映射补跑失败（忽略）: {str(e)[:70]}")
    return {"ok": True, "themes": mp.get("n_themes"), "stocks": mp.get("n_stocks"),
            "dropped": mp.get("dropped"), "cached": mp.get("cached")}


async def jin10_stock_map_loop():
    """交易日盘前生成当日「解读→个股映射」；失败不标记完成、窗口内 10 分钟后重试。"""
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (rules.is_trading_day(now)
                    and JIN10_MAP_WINDOW[0] <= t < JIN10_MAP_WINDOW[1]
                    and not store.is_schedule_done("jin10_stock_map")):
                st = _jin10_map_try
                if st["n"] and now.timestamp() - st["ts"] < RETRY_INTERVAL_SEC:
                    await asyncio.sleep(120)
                    continue
                st["n"] += 1
                st["ts"] = now.timestamp()
                attempt = st["n"]
                day = now.strftime("%Y-%m-%d")
                # 首次全 7 天窗口（补断档）；重试只抓最近 2 天（省请求）
                r = await asyncio.to_thread(
                    _run_jin10_stock_map, day, 7 if attempt == 1 else 2)
                if r.get("ok"):
                    store.mark_schedule_done("jin10_stock_map", day)
                    st.update({"n": 0, "ts": 0.0})
                    print(f"[scheduler] 金十消息映射 {day} 已生成："
                          f"{r.get('themes')} 条主线 / {r.get('stocks')} 只"
                          f"（第 {attempt} 次、缓存={r.get('cached')}）")
                else:
                    print(f"[scheduler] 金十消息映射未成功（第 {attempt} 次）: {r.get('error')}")
        except Exception as e:
            print(f"[scheduler] 金十消息映射失败: {str(e)[:80]}")
        await asyncio.sleep(120)


# ── 矛盾扫描引擎（收盘后 15:35 扫描，15:40 生成报告）──
CONTRADICTION_SCAN_WINDOW = (935, 1440)   # 15:35-23:59
CONTRADICTION_REPORT_WINDOW = (940, 1440) # 15:40-23:59

# ── 先知雷达·午间预警（盘中时效补充，11:35-13:00 跑一次）──
# 只跑可用盘中数据判定的 L2 维度：指数vs宽度（实时缓存）、板块叙事vs资金
# （东财 sector_flow 盘中实时）、北向vs指数（实时）。量价/主力资金流/两融
# 情绪为 T-1/盘后口径，盘中跑是伪信号 → 留给 15:35 全量扫描。
# 结果不落库（15:35 全量扫描才是当日正式记录），仅企微推送预警。
MIDDAY_RADAR_WINDOW = (695, 780)   # 北京时间 11:35-13:00


from app.flash.intraday_alerts import check_risk_alerts  # noqa: E402


def _run_midday_scan() -> dict:
    """午间雷达扫描（同步）：三个盘中可判维度，severe/obvious 才推。"""
    from app.contradictions import scanner
    # 北向维度已弃用（2024-05 起停止披露，数据恒 0）
    from app.contradictions.scanner import (
        scan_index_vs_breadth, scan_sector_narrative_vs_flow)
    scanner.set_realtime_mode(True)
    try:
        items = [x for x in (scan_index_vs_breadth(),
                             scan_sector_narrative_vs_flow()) if x]
    finally:
        scanner.set_realtime_mode(False)
    alerts = [x for x in items if x.get("severity") in ("severe", "obvious")]
    if alerts:
        from app.contradictions.labels import fmt_metric_value, metric_cn
        lines = []
        for x in alerts:
            sev = "🔴" if x["severity"] == "severe" else "🟡"
            body = (f"{sev} **{x['title']}**（{x['severity']}）" + chr(10)
                    + x['summary'] + chr(10) + "> " + x.get('signal', ''))
            # ★ 2026-09-15：附上样本名单（板块/个股）——原实现只推 title+summary，
            #   evidence.metrics.*_samples 从未展示，用户看不到「具体是哪些板块」。
            metrics = ((x.get("evidence") or {}).get("metrics") or {})
            for k, v in metrics.items():
                if isinstance(k, str) and k.endswith("_samples") and v:
                    body += chr(10) + f"  - {metric_cn(k)}：" + fmt_metric_value(v, key=k)
            lines.append(body)
        try:
            from app.flash.wechat import push_markdown_batched
            nl = chr(10)
            push_markdown_batched(
                "先知雷达·午间预警",
                (nl * 2).join(lines) + nl * 2 + "> 午间快扫基于盘中实时数据，收盘 15:35 全量扫描为准",
                force=True, category="risk")
        except Exception as e:
            print(f"[scheduler] 午间预警推送失败: {e}")
    return {"found": len(items), "alerted": len(alerts)}


def _trading_session_now() -> bool:
    """交易时段判断（含 9:40 后与尾盘）：供盘中警示循环使用。"""
    from app.flash.intraday_alerts import _trading_session
    return _trading_session()


TAIL_BASELINE_WINDOW = (14 * 60 + 30, 14 * 60 + 37)   # 14:30~14:36（3 分钟一轮 ⇒ 必然命中）
_tail_base_day = {"date": None}                        # 进程内"今天已落"标记


async def _snapshot_tail_baseline(now) -> None:
    """14:30 窗口记录一次「尾盘基线」（一天一次）。**失败静默、绝不影响风险告警**。

    ★ 为什么必须在这里落（2026-09-25，用户需求 3「14:30 尾盘承接」）：
      内存行情只有**当前值**，没有"14:30 那一刻" ⇒ 若不在 14:30 记录，事后**无法还原**
      （本项目没有 A 股分时数据，`get_kline` 只有日线）。
      本循环 3 分钟一轮、覆盖 13:00-15:00 ⇒ 正好覆盖窗口 ⇒ **零新增循环**。
    ★ 为什么用**进程内**标记而非 `schedule_state`：与 `_snapshot_emotion` 同理 ——
      进程内标记零 DB 依赖（落库失败不会牵连本循环）；重启后窗口内会再落一次，无害
      （`market._save_tail_baseline` 自身幂等，已有基线则跳过、**不覆盖**）。
    ⚠️⚠️ 必须判返回值：`_run_sync` **自己吞异常并返回 None**（见本文件开头注释）⇒
      不判返回值就会把失败当成功、记上"今天已落" ⇒ **当天永远补不上基线**。
    """
    t = now.hour * 60 + now.minute
    if not (TAIL_BASELINE_WINDOW[0] <= t < TAIL_BASELINE_WINDOW[1]):
        return
    day = now.strftime("%Y-%m-%d")
    if _tail_base_day["date"] == day:
        return
    try:
        from app.routers.market import _save_tail_baseline
        r = await _run_sync(_save_tail_baseline)
        if r and (r.get("saved") or r.get("reason") == "already"):
            _tail_base_day["date"] = day
        print(f"[scheduler] tail baseline {day}: {r}")          # ASCII（铁律⑥）
    except Exception as e:
        print(f"[scheduler] tail baseline failed (non-fatal): {e}")


async def intraday_alert_loop():
    """盘中风险警示：交易时段每 **3 分钟**检查一次（上证急跌/涨跌比/跌停家数），
    触发极端阈值才推企微（每类每档每日一次 + 全局最小间隔防骚扰）。

    ★ 2026-09-19：检查间隔 30 → 10 → **3 分钟**。原 30 分钟比"持仓负面消息（盘中每
      10 分钟）"还慢，而它盯的恰恰是**最该抢时间**的东西（大盘急跌 / 跌停潮）。
      代价实测可忽略：每轮发 **3 个腾讯指数请求**（上证/创业板指/科创50；涨跌比/跌停家数
      全读内存行情快照，零请求）⇒ 3 分钟 ≈ **230 个请求/交易日**，相对 `refresh_all_stocks`
      （每 5 分钟刷 ~4000 只）仍 **<1%**，且**零 Supabase egress**。
      **推送量不受检查频率影响** —— 上限由"每类每档每日一次"决定（6 条 × 2 档 ≤ 12 条/天，
      且只有真崩的日子才会全触发）；全局防骚扰门限 **5 分钟**。
      ⚠️ 前提：`get_index()` **没有缓存层**（每次都是真实 HTTP 请求）⇒ 间隔就是真实请求
      频率；量级虽可忽略，但若哪天真撞腾讯限流，把它调回 5~10 分钟即可。
    """
    while True:
        if _trading_session_now():
            try:
                stats = await asyncio.to_thread(check_risk_alerts)
                if stats.get("pushed"):
                    status["last_intraday_alert"] = rules.beijing_now().isoformat()
            except Exception as e:
                print(f"[scheduler] 盘中风险警示失败: {e}")
            # ★ 2026-09-25（用户需求 3）：14:30 窗口顺带落「尾盘基线」（一天一次）。
            #   放在告警之后、且内部自吞异常 ⇒ 基线绝不拖垮告警循环。
            await _snapshot_tail_baseline(rules.beijing_now())
        await asyncio.sleep(180)


async def workbench_scan_loop():
    """工作台盘中「变化检测器」采样（2026-10-21）。

    ★ 为什么独立成一个循环：用户想在盘中每 30 分钟做一次 LLM 盘面分析，
      但工作台大半数据是日频的 ⇒ 先跑几天**零 LLM 的规则采样**，用
      `workbench_scan.summary()` 的 worth_rate 回答"这半小时到底有没有料"。
    ★ 频率：每 60s 醒一次，只命中 `workbench_scan.SLOTS` 的 8 个采样点
      （09:45/10:15/10:45/11:15/13:15/13:45/14:15/14:45）才真采；
      同一档由表主键 `date|slot` 幂等，重启不会重复写。
    ★ 成本：每档 **1 次腾讯请求**（3 个核心指数）+ 内存行情聚合 + 1 行写库；
      8 档/交易日 ≈ 24 个请求、8 行 —— 比任何现有盘中循环都轻。
    ★ 只读模式保留：它只读内存行情 + 写自己的采样表，不触发重任务。
    """
    while True:
        try:
            now = rules.beijing_now()
            if rules.is_trading_day(now) and _trading_session_now():
                from app.workbench_scan import _due_slot, run_slot
                slot = _due_slot(now)
                if slot:
                    r = await _run_sync(run_slot, slot)
                    # 只在**真写入**时打日志：同一档 60s 一查会命中 already，
                    # 每档打一次即可（否则 35 分钟宽限内刷 35 行同样的日志）。
                    if r and r.get("written"):
                        status["last_workbench_scan"] = now.isoformat()
                        print(f"[scheduler] workbench scan {slot}: "
                              f"score={r.get('score')} worth={r.get('worth')}")  # ASCII
        except Exception as e:
            print(f"[scheduler] workbench scan failed: {e}")       # ASCII（铁律⑥）
        await asyncio.sleep(60)


async def intraday_pulse_loop():
    """分时**盘中增量**采集（2026-11-28）。

    ★ 为什么不能只靠 15:55 的日批：分时是**当晚**才回补的（11-27 实测
      `created_at` = 22:10）⇒ 当天盘中零数据 ⇒ "13:00 午盘开盘异动"这个
      **盘面确认**信号根本无从产生（政策 12:23 已到，开盘才表态）。
    ★ 频率分两档（用户明确在意流量）：
        · **13:00–13:10 每分钟** —— 午盘开盘是历史级信号的高发窗口
          （11-27 创业板 13:00→13:01 单分钟 +1.82pct）
        · 其余交易时段每 **15 分钟**
      合计约 33 次/日 × 5 标的 ≈ 165 请求、**~1.2 MB/日**。
    ★ 只读模式保留：它只写自己的归档表（`intraday_path`），不碰评分/策略；
      与 `intraday_alert_loop` 同类，盘中功能不能用 Actions 替代。
    ★ 幂等 + 只增不减：`save_intraday()` 内部用"库内点数 ≥ 本次点数 ⇒ 跳过"
      防止盘中残缺序列覆盖收盘定稿。
    """
    while True:
        try:
            now = rules.beijing_now()
            if rules.is_trading_day(now) and _trading_session_now():
                hm = (now.hour, now.minute)
                step = 60 if (13, 0) <= hm <= (13, 10) else 900
                last_ts = status.get("_intraday_pulse_ts") or 0
                if (now.timestamp() - last_ts) >= step:
                    from app import intraday_path as ip
                    r = await _run_sync(ip.save_intraday)
                    if r and r.get("ok"):
                        status["_intraday_pulse_ts"] = now.timestamp()
                        status["last_intraday_pulse"] = now.isoformat()
                        print(f"[scheduler] intraday pulse {r.get('date')}: "
                              f"ok={r.get('ok')} skip={len(r.get('skip') or [])}")  # ASCII
        except Exception as e:
            print(f"[scheduler] intraday pulse failed: {e}")       # ASCII（铁律⑥）
        await asyncio.sleep(60)


async def pg_conn_gc_loop():
    """PG 空闲连接回收（2026-11-29，pool_size=15 三次被打满的根治）。

    ★ 为什么必须单独做：thread-local 连接只 commit 不 close，取用时 TTL 才生效，
      对"建完就不再用"的连接毫无办法 ⇒ 必须有个**跨线程**定时器主动回收。
      `database.close_idle_pg_conns()` 靠全局注册表够到所有线程的连接。
    ★ 每 5 分钟一次、纯本地 close、零网络请求；不受 READ_ONLY 约束。
    """
    while True:
        try:
            from app.database import close_idle_pg_conns
            n = close_idle_pg_conns()
            if n:
                print(f"[scheduler] pg conn gc: closed {n} idle")  # ASCII
        except Exception as e:
            print(f"[scheduler] pg conn gc failed: {e}")            # ASCII（铁律⑥）
        await asyncio.sleep(300)


async def portfolio_radar_warm_loop():
    """持仓雷达缓存预热（2026-09-23）。

    ★ 为什么需要：`portfolio_radar.build()` 冷缓存本地实测 **~36s**（`_load_signal_map`
      14~20s + `load_contradictions` 6s + `evaluate` 首只 8s + 各处 DB 往返），
      热缓存 **1.28s** ⇒ 用户请求若撞上冷启动必超前端 20s 超时（**与观察池 9-22 的坑
      同款**）。这里在后台把缓存热上，用户请求永远命中热缓存。
    ★ 为什么不受 READ_ONLY 限制：纯只读（无写库、零外部请求、LLM 无关），
      且它是**用户交互路径**的依赖 ⇒ 只读模式下更该保留（与 `regime_cache_loop` 同类）。
    ★ 频率：**仅交易时段、每 60 分钟一轮**（2026-09-23 修正，原为无条件 20 分钟）。
      ⚠️ 为什么收紧：线上 Render 是 **free 计划（512MB）**，而预热会让持仓雷达的
      `_load_signal_map`（解析 strategy_results 大 JSON）+ `_holdings/_watch/_rank`
      等缓存**长期常驻**，并把峰值从"按需一次"变成"定时反复" ⇒ 在 512MB 下是净负担
      （用户 2026-09-23 收到 Render OOM 告警邮件；虽然未必是本 loop 单独造成，但
      它是我们**能控制**的那部分常驻压力）。**内存比首次请求的几十秒更贵。**
      仅交易时段：非交易时段没有"用户盯着看"的诉求，首次请求慢一点无妨。
    """
    while True:
        try:
            if _trading_session_now():
                from app import portfolio_radar
                await asyncio.to_thread(portfolio_radar.build)
        except Exception as e:
            print(f"[scheduler] 持仓雷达预热失败: {e}")
        await asyncio.sleep(3600)


async def midday_radar_loop():
    """工作日午休触发一次午间雷达（盘中时效：下午开盘前给出预警）。

    ★ 2026-10-11：守卫由 `weekday() < 5` 改为 `rules.is_trading_day()`（只认星期不认节假日
      ⇒ 中秋/国庆期间的"工作日"会照跑，产出假日键 `radar_analysis` 行，实测残留 10-07，
      已由 `scripts/cleanup_holiday_keys.py` 清理）。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now)
                and MIDDAY_RADAR_WINDOW[0] <= t < MIDDAY_RADAR_WINDOW[1]
                and not store.is_schedule_done("midday_radar")):
            try:
                stats = await asyncio.to_thread(_run_midday_scan)
                store.mark_schedule_done("midday_radar")
                status["last_midday_radar"] = rules.beijing_now().isoformat()
                print(f"[scheduler] 午间雷达完成: {stats}")
            except Exception as e:
                print(f"[scheduler] 午间雷达失败: {e}")
                _notify_failure("午间雷达", str(e))
        await asyncio.sleep(120)





async def contradiction_scan_loop():
    """每日收盘后自动运行 L2 行为背离扫描。

    ★★ 2026-10-11 修「**休市日写出假日键矛盾**」（与 `daily_report_loop` 同型，两处根因缺一不可）：
      ① 守卫原为 `now.weekday() < 5` —— **只看星期、不认 A 股节假日**（中秋 **09-25 是周五
         但是休市日**，就是被这条漏掉的）；
      ② `target = _today()` = **运行日** ⇒ 假日跑就写出「键=假日、正文=上一交易日」的错位行。
      实测残留：`contradictions` 的 09-06 / 09-19 / 09-25（已由
      `scripts/cleanup_holiday_keys.py` 清理，2026-10-11）。口径改本文件既有唯一口径：
      `rules.is_trading_day()` + `rules.latest_completed_trading_day()`。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now)
                and CONTRADICTION_SCAN_WINDOW[0] <= t < CONTRADICTION_SCAN_WINDOW[1]
                and not store.is_schedule_done("contradiction_scan")):
            try:
                from app.contradictions.scanner import scan_all
                from app.contradictions.store import save_contradictions
                # ★ 必须显式传「交易日」：休市日/跨午夜时它 ≠ `_today()`（"日期键两派"坑）
                target = rules.latest_completed_trading_day()
                items = await asyncio.to_thread(scan_all, date=target)
                saved = await asyncio.to_thread(save_contradictions, target, items)
                store.mark_schedule_done("contradiction_scan")
                status["last_contradiction_scan"] = rules.beijing_now().isoformat()
                print(f"[scheduler] 矛盾扫描完成: {target} 识别 {len(items)} 条，保存 {saved}")
                # ★ 矛盾验证闭环（先知雷达学习闭环）：扫描后用最新行情验证
                #   历史矛盾的方向预判（T+1 上证涨跌），回写准确率
                try:
                    from app.contradictions.validator import validate_yesterday
                    vstats = await asyncio.to_thread(validate_yesterday)
                    if vstats.get("validated"):
                        print(f"[scheduler] 矛盾验证闭环: {vstats}")
                except Exception as ve:
                    print(f"[scheduler] 矛盾验证失败（不影响扫描）: {ve}")
            except Exception as e:
                print(f"[scheduler] 矛盾扫描失败: {e}")
                _notify_failure("矛盾扫描", str(e))
        await asyncio.sleep(120)


async def contradiction_report_loop():
    """每日收盘后自动生成矛盾扫描解读报告。

    ★★ 2026-10-11 修「假日键报告」（同 `daily_report_loop` / `contradiction_scan_loop`）：
      守卫补 `rules.is_trading_day()`（原 `weekday() < 5` 会把中秋 09-25 这种周五假日当工作日），
      并**显式传 `date=rules.latest_completed_trading_day()`**（`run_report()` 不传 date 时
      内部会用运行日 `_today()` ⇒ 写出错位键）。实测残留 09-19/09-25/09-26/10-01~10-07/10-10
      （已由 `scripts/cleanup_holiday_keys.py` 清理）。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now)
                and CONTRADICTION_REPORT_WINDOW[0] <= t < CONTRADICTION_REPORT_WINDOW[1]
                and not store.is_schedule_done("contradiction_report")):
            try:
                from app.contradictions.report import run_report
                res = await asyncio.to_thread(
                    run_report, date=rules.latest_completed_trading_day())
                if res and res.get("date"):
                    store.mark_schedule_done("contradiction_report")
                    status["last_contradiction_report"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 矛盾报告已生成: {res['date']} len={res.get('len')}")
                else:
                    print("[scheduler] 矛盾报告生成异常")
            except Exception as e:
                print(f"[scheduler] 矛盾报告生成失败: {e}")
                _notify_failure("矛盾报告", str(e))
        await asyncio.sleep(120)


# ── 回测价格库每日增量回填 ──
# 16:10 起（错开 15:40 战法扫描高峰）：① 东财/腾讯的当日日线收盘后需 15-60 分钟
# 结算才完整；② 15:40 回填/扫描/regime 三任务并发抢数据源 → 断连/WAF 成功率骤降
BACKTEST_BACKFILL_WINDOW = (970, 1440)   # 北京时间 16:10-23:59
# ★ 2026-09-25：**失败重试节流**（进程内即可，重启即重试，无害）。
#   起因：把「回填不完整 ⇒ 不标记完成」落实后，窗口 16:10-23:59 内每 5 分钟检查一次
#   ⇒ 真故障时会**重试近百次**，而每次 `backfill_daily` 都要拉几百只 K 线
#   ⇒ Supabase egress 打爆（本表 71MB，是全项目 egress 大头之一）。
#   30 分钟节流 ⇒ 一个窗口最多重试 ~16 次，既给数据源充分恢复时间，也不失控。
BACKFILL_RETRY_INTERVAL_SEC = 1800
_backfill_last_try = 0.0

async def backtest_prices_refresh_loop():
    """
    每日盘后增量回填 backtest_prices（ETF 池 + 沪深300 + 战法新个股）。
    工作日 15:40 后触发一次，用 schedule_state 幂等标记防重复（跨重启安全）；
    错过窗口晚上开机也能补。新交易日价格入库后，战法回测才能完成
    T+1 撮合与持有期平仓。
    """
    global _backfill_last_try          # 模块级节流时间戳（见 BACKFILL_RETRY_INTERVAL_SEC）
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "backtest_backfill"
        if (rules.is_trading_day(now)
                and BACKTEST_BACKFILL_WINDOW[0] <= t < BACKTEST_BACKFILL_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            # ★ 2026-09-25：节流（见 BACKFILL_RETRY_INTERVAL_SEC 注释）。
            #   成功路径不受影响（成功即 mark_done ⇒ 后续不再进本分支）。
            if now.timestamp() - _backfill_last_try < BACKFILL_RETRY_INTERVAL_SEC:
                await asyncio.sleep(300)
                continue
            _backfill_last_try = now.timestamp()
            print("[scheduler] 触发回测价格库增量回填")
            # ★ 数据源当日K线就绪校验：未就绪不 mark_done，5 分钟后重试。
            #   否则"空手而归 + mark_done"会让整库静默滞后一天
            #   （实测 08-31 整库仅 15 条、信号股全停 08-28 的案例）。
            from app.tencent import get_kline
            _expect = _latest_trading_day()
            _probe = get_kline("000001", period="day", count=3)
            if _probe and (_probe[-1].get("date") or "") < _expect:
                print(f"[scheduler] 数据源当日K线未就绪（{_probe[-1].get('date')} < {_expect}），回填延后重试")
                await asyncio.sleep(300)
                continue
            try:
                from backfill_history import backfill_daily
                stats = await asyncio.to_thread(backfill_daily)
                status["last_backtest_backfill"] = rules.beijing_now().isoformat()
                print(f"[scheduler] 回测价格回填完成: {stats}")
                # 行情落后于沪深300 → 部分回填失败（backfill 内部失败不抛异常，
                # 但会静默导致行情停更、宏观/战法回测饿死），主动告警便于排查数据源
                missing = stats.get("stock_missing") or []
                etf_missing = stats.get("etf_missing") or []
                # ★★ 2026-09-25（用户报 09-24 数据异常后实测）—— **回填不完整就不许标记完成**。
                #   原实现是「跑完就 mark_done」，而 `backfill_daily` **内部失败不抛异常**
                #   （只把失败股票放进 `stock_missing`）⇒ **标记照打 ⇒ 当天不再重试
                #   ⇒ 该日数据永久不完整**。
                #   实测证据：`backtest_prices` 2026-09-24 只有 **271 行**，而 09-23 是 839 行
                #   —— 只完成任务 1/3，却已 mark_done ⇒ 至今未自愈。
                #   ★ 阈值 **50** 的依据（手动补齐后的**终态实测**，不是推断）：
                #     跑完 `backfill_lagging()` 后 `stock_missing` **只剩 2 只**
                #     （`601238 广汽集团`/`603400 华之杰`，数据源无返回）⇒ 常态缺失是个位数级
                #     ⇒ 50 有 ~25 倍余量，同时能拦住"只完成 1/3"（缺 558）这类真故障。
                #   ⚠️ 记一笔我在这里的**误判**：补齐到 93% 时我看到"仍缺 56 只"，
                #     就断言"数据源长期无返回、属常态缺失"并把阈值放宽到 100 ——
                #     **那是中间态**（那 56 只只是当轮还没轮到），跑完只剩 2 只。
                #     ⇒ 教训：**别拿"进度中间态"当"稳态"来定阈值**（同 `_can_push` 那类
                #       "还没跑完 ≠ 永远跑不完"）。已按终态改回 50。
                _incomplete = len(missing) + len(etf_missing) >= 50
                if not _incomplete:
                    store.mark_schedule_done(task_key)
                else:
                    print(f"[scheduler] 回测价格回填不完整（缺 {len(missing)} 只个股 + "
                          f"{len(etf_missing)} 只ETF >= 50）⇒ 不标记完成，节流后重试"
                          f"（避免该日数据永久缺失）")
                if etf_missing:
                    _notify_failure(
                        "回测价格回填",
                        f"{len(etf_missing)} 只ETF行情缺失/滞后（宏观回测数据底座）：\n"
                        f"> " + "、".join(etf_missing[:8]) + (f" 等共 {len(etf_missing)} 只" if len(etf_missing) > 8 else ""))
                if missing:
                    _notify_failure(
                        "回测价格回填",
                        f"{len(missing)} 只战法个股行情缺失/滞后（正常应同步到最新交易日）：\n"
                        f"> " + "、".join(missing[:8]) + (f" 等共 {len(missing)} 只" if len(missing) > 8 else ""))
                # ★ 回测可撮合率告警：价格缺失/滞后的信号会在回测中被静默跳过
                #   （08-28→08-31 整库滞后、121 个信号全跳过的教训）
                try:
                    from backfill_history import check_signal_coverage
                    cov = await asyncio.to_thread(check_signal_coverage)
                    bad, stale = cov.get("missing") or [], cov.get("stale") or []
                    if cov.get("total") and (bad or len(stale) > cov["total"] * 0.2):
                        _notify_failure(
                            "回测价格库",
                            f"最新信号 {cov['total']} 只股票中，无价格 {len(bad)} 只、"
                            f"价格落后信号日 {len(stale)} 只 → 回测将跳过这些信号：\n"
                            f"> " + "、".join((bad + stale)[:8]))
                except Exception as e:
                    print(f"[scheduler] 信号覆盖率检查失败: {e}")
            except Exception as e:
                print(f"[scheduler] 回测价格回填失败: {e}")
                _notify_failure("回测价格回填", str(e))
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 主力资金流每日回填（mainforce/mainflow_history，17:00 起）──
# 依赖 backtest_prices 回填后的池；新浪源逐股 ~0.75s，全池 544 只约 7 分钟。
MAINFLOW_REFRESH_WINDOW = (1020, 1440)   # 北京时间 17:00-23:59


async def mainflow_refresh_loop():
    """每日盘后回填主力资金流（新浪主源），主力筹码/行为因子的数据底座。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "mainflow_backfill"
        if (rules.is_trading_day(now)
                and MAINFLOW_REFRESH_WINDOW[0] <= t < MAINFLOW_REFRESH_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            try:
                from app.mainforce.flow import backfill_all
                stats = await asyncio.to_thread(backfill_all)
                store.mark_schedule_done(task_key)
                status["last_mainflow_backfill"] = rules.beijing_now().isoformat()
                print(f"[scheduler] 主力资金流回填完成: {stats}")
                if (stats.get("fail") or 0) > stats.get("codes", 1) * 0.3:
                    _notify_failure("主力资金流回填",
                                    f"失败率过高：{stats.get('fail')}/{stats.get('codes')} "
                                    f"（新浪源可能限流，检查 mainflow_history 最新日期）")
            except Exception as e:
                print(f"[scheduler] 主力资金流回填失败: {e}")
                _notify_failure("主力资金流回填", str(e))
        await asyncio.sleep(600)


# ── 主力行为状态每日计算（mainforce_state，17:30 起，资金流回填之后）──
MAINFORCE_STATE_WINDOW = (1050, 1440)    # 北京时间 17:30-23:59


async def mainforce_state_refresh_loop():
    """每日盘后计算全池主力行为叠加（筹码结构/阶段/组合信号）→ mainforce_state。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "mainforce_state"
        if (rules.is_trading_day(now)
                and MAINFORCE_STATE_WINDOW[0] <= t < MAINFORCE_STATE_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            try:
                from app.mainforce.state import refresh_all
                regime = None
                try:
                    from app.backtest.market_regime import (
                        get_regime_cache, restore_regime_cache_from_db)
                    regime = (get_regime_cache() or {}).get("state")
                    if not regime:
                        # ★ 审查 P1-5：与 trade_gate/confluence/tracker 一致——缓存
                        #   为空先从历史表恢复，避免主力出货乘数闸门静默失效
                        restore_regime_cache_from_db()
                        regime = (get_regime_cache() or {}).get("state")
                except Exception:
                    pass
                stats = await asyncio.to_thread(refresh_all, None, regime)
                store.mark_schedule_done(task_key)
                status["last_mainforce_state"] = rules.beijing_now().isoformat()
                print(f"[scheduler] 主力行为状态计算完成: {stats} (regime={regime})")
            except Exception as e:
                print(f"[scheduler] 主力行为状态计算失败: {e}")
                _notify_failure("主力行为状态计算", str(e))
        await asyncio.sleep(600)


# ── 龙虎榜每日同步（zzshare 源，17:45 起，主力状态 17:30 之后）──
LHB_REFRESH_WINDOW = (1065, 1440)   # 北京时间 17:45-23:59


async def lhb_refresh_loop():
    """每日盘后同步龙虎榜（zzshare 低频补充源）：日榜全量 + 池内个股席位明细。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "lhb_backfill"
        if (rules.is_trading_day(now)
                and LHB_REFRESH_WINDOW[0] <= t < LHB_REFRESH_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            try:
                from app.mainforce.lhb import backfill_days
                stats = await asyncio.to_thread(backfill_days, 10, 3)
                store.mark_schedule_done(task_key)
                status["last_lhb_backfill"] = rules.beijing_now().isoformat()
                print(f"[scheduler] 龙虎榜同步完成: {stats}")
            except Exception as e:
                print(f"[scheduler] 龙虎榜同步失败: {e}")
                _notify_failure("龙虎榜同步", str(e))
        await asyncio.sleep(600)


# ── zzshare 财报扩展因子每周同步（L3 财报断层扫描数据源，周一 04:30）──
ZZ_FINANCE_SYNC_WINDOW = (270, 1440)   # 北京时间 04:30-23:59


async def zz_finance_sync_loop():
    """每周同步一次 zzshare 财报扩展（现金流/资产负债/扣非）→ stock_finance_zz。
    L3 财报断层扫描（contradictions/l3_scanner）的数据底座；季度数据周更保活。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "zz_finance_sync"
        # ★ 2026-10-11：**周语义保留**（周一）+ 叠加 `is_trading_day` ——
        #   节假日周一（如国庆）不该触发；周任务的补跑由日批 `task_zz_finance` 负责。
        if (rules.is_trading_day(now) and now.weekday() == 0
                and ZZ_FINANCE_SYNC_WINDOW[0] <= t < ZZ_FINANCE_SYNC_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            try:
                from app.zzshare_finance import sync_latest_finance
                from app.database import db as _db

                def _sync():
                    rows = _db.fetch(
                        "SELECT DISTINCT code FROM stock_finance "
                        "WHERE length(code) = 6 AND substr(code, 1, 1) IN ('0', '3', '6') "
                        "ORDER BY code")
                    main_stats = sync_latest_finance([r["code"] for r in (rows or [])])
                    # L3 连续失血跟踪的数据底座：近 4 期全市场 OCF 历史
                    try:
                        from app.mainforce.l3_history import sync_ocf_history
                        main_stats["ocf_hist"] = sync_ocf_history(4)
                    except Exception as oe:
                        print(f"[scheduler] OCF 历史同步失败（不影响主表）: {oe}")
                    return main_stats

                stats = await asyncio.to_thread(_sync)
                store.mark_schedule_done(task_key)
                status["last_zz_finance_sync"] = rules.beijing_now().isoformat()
                print(f"[scheduler] zzshare 财报扩展同步完成: {stats}")
            except Exception as e:
                print(f"[scheduler] zzshare 财报同步失败: {e}")
                _notify_failure("zzshare 财报同步", str(e))
        await asyncio.sleep(600)


# ── 战法每日自动扫描 ──
STRATEGY_SCAN_WINDOW = (940, 1440)   # 北京时间 15:40-23:59（与回测回填同窗口，收盘后数据稳定）

# 战法买入信号推送：每个白名单战法最多推送条数 + 全天总量上限（防刷屏，多战法时仍可控）
PUSH_MAX_PER_STRATEGY = 8
PUSH_MAX_TOTAL = 10


def _latest_trading_day() -> str:
    """最近交易日（YYYY-MM-DD）：当日 15:00 前算上一交易日，跳过周末/节假日。"""
    from datetime import timedelta
    now = rules.beijing_now()
    d = now.date()
    if now.hour < 15:
        d -= timedelta(days=1)
    hol = rules.HOLIDAYS.get(d.year) or []
    while d.weekday() >= 5 or any(s <= (d.month, d.day) <= e for s, e, *_ in hol):
        d -= timedelta(days=1)
    return d.isoformat()


def scan_all_strategies() -> dict:
    """盘后扫描全部注册战法并保存结果（同步函数，由调度器丢线程池执行）。

    复用 router._do_scan（股票池过滤 + 共振验证 + 持久度更新），与手动
    /api/strategies/{name}/scan 完全同源。此前战法信号仅靠手动触发、
    strategy_results 只有一次性迁移的 5 天数据；战法回测（backtest_warfare）
    依赖持续信号样本，本任务让其可持续积累。"""
    from app.tencent import _cache, refresh_all_stocks, waf_cooldown_left
    if not _cache.get("stocks"):
        print("[scheduler] 行情缓存为空，先刷新全量行情")
        refresh_all_stocks()
    from app.strategies import list_strategies, get_strategy, save_scan_result
    from app.strategies.router import _do_scan
    from app.strategies.market_regime import is_strategy_admitted
    from app.strategies.recommendation import get_push_whitelist
    stats = {"scanned": 0, "signals": 0, "failed": 0, "skipped": 0, "skipped_waf": 0}

    # ★ 当日K线就绪校验：腾讯 K 线在收盘后延迟更新，过早扫描会拿到上一交易日数据
    #   （实测：15:40 扫描 → 16:45 推送的信号全是上周五收盘价，当日已收盘却未更新）
    #   → 未就绪则本轮跳过且不 mark_done，调度器窗口内每 5 分钟重试至数据就绪。
    from app.tencent import get_kline
    expect_day = _latest_trading_day()
    probe = get_kline("000001", period="day", count=5)
    # ★★ 2026-12-02（用户贴 CI 日志：`[WAF] K线请求被拦截 000001` ⇒ 10 个战法全
    #   `skipped_waf` ⇒ `scanned=0` ⇒ 日批整批失败）：
    #   **probe 这一发如果是被 WAF 拦的（返回 `[]`），原代码什么都不做** ——
    #   `if probe and ...` 短路成 False ⇒ 误判"K 线就绪" ⇒ 继续往下 ⇒ 每个战法
    #   都撞上 `waf_cooldown_left() > 0` 全部 skip ⇒ 零落库 ⇒ 上层抛异常。
    #   ⇒ probe 为空必须**显式判断原因**：
    #     · 冷却中 ⇒ `waf_blocked`（外部限流，上层可判"跳过"而非"故障"）
    #     · 非冷却 ⇒ 真空数据 ⇒ 仍按 `not_ready` 处理（等重试）
    if not probe:
        _left = waf_cooldown_left()
        if _left > 0:
            print(f"[strategies] WAF 冷却中（剩 {_left:.0f}s），本轮整体跳过且不落库"
                  f"（保留上次结果，避免把「被限流」写成「0 只信号」）")
            stats["waf_blocked"] = True
            stats["waf_left"] = round(_left, 1)
            return stats
        print(f"[strategies] K 线探针返回空（非 WAF 冷却）⇒ 视为未就绪，等待重试")
        stats["not_ready"] = True
        stats["data_date"] = None
        stats["expect_date"] = expect_day
        return stats
    if (probe[-1].get("date") or "") < expect_day:
        print(f"[strategies] 当日K线未就绪（数据源最新 {probe[-1].get('date')} "
              f"< 交易日 {expect_day}），本轮跳过，等待重试")
        stats["not_ready"] = True
        stats["data_date"] = probe[-1].get("date")
        stats["expect_date"] = expect_day
        return stats

    push_pool = {}  # 白名单战法 → 当天扫描信号（用于企微推送买入提醒）
    whitelist = set(get_push_whitelist())
    for cfg in list_strategies():
        # 注册/查询用 name_en（英文 key），name 只是前端显示名
        key = cfg["name_en"]
        strategy = get_strategy(key)
        if not strategy:
            stats["failed"] += 1
            continue
        # ★ P3 战法准入：未准入战法不进调度器（不调 _do_scan、不写空结果，单独计 skipped）
        # ★ 2026-09-13 B 方案：扫描层传 for_scan=True —— 阴跌段照常扫描并落库攒样本
        #   （不再让「阴跌全禁」落到扫描层造成样本永久断档）；推送仍由下面的
        #   whitelist 独立把关，入池由 paper_trading 走完整判定。
        admitted, admit_reason, _, _ = is_strategy_admitted(key, for_scan=True)
        if not admitted:
            stats["skipped"] += 1
            print(f"[scheduler] 战法 {key} 未准入（{admit_reason}），跳过扫描")
            continue
        # ★★ 2026-10-27（用户批准）：WAF 冷却期内**跳过该战法且不落库**。
        #   原实现拿不到 K 线 → `_do_scan` 返回空 list → `save_scan_result(key, [])`
        #   把「被限流」写成「0 只信号」，与「真的没信号」无法区分（污染信号统计与
        #   回测样本；实测 10-27 日批 ma_pullback 就因此写成 0 只）。
        _waf_left = waf_cooldown_left()
        if _waf_left > 0:
            stats["skipped_waf"] += 1
            print(f"[scheduler] 战法 {key} WAF 冷却中（剩 {_waf_left:.0f}s），"
                  f"跳过且不落库（保留上次结果）")
            continue
        try:
            results = _do_scan(strategy, 50e8, 1000e4)
            save_scan_result(key, results)
            stats["scanned"] += 1
            stats["signals"] += len(results)
            print(f"[scheduler] 战法 {key} 扫描完成: {len(results)} 只")
            if key in whitelist and results:
                # ★ 主力过滤闸门（历史重放验证：剔高位+拉升段 胜率 48.1→50.3%、
                #   均收益 +0.07→+0.44%、盈亏比 1.05→1.36）。信号照常落库，
                #   仅推送路径过滤；开关 STRATEGY_MAINFORCE_GATE（默认 on）。
                try:
                    from app.mainforce.gate import strategy_gate
                    kept, blocked = [], 0
                    for r in results:
                        g = strategy_gate(str(r.get("code") or ""),
                                          r.get("name") or "")
                        if g["ok"]:
                            kept.append(r)
                        else:
                            blocked += 1
                    if blocked:
                        stats["gate_blocked"] = stats.get("gate_blocked", 0) + blocked
                        print(f"[scheduler] 战法 {key} 主力过滤: 拦 {blocked}/{len(results)}"
                              f"（高位/拉升段不放行）")
                except Exception as e:
                    kept = results
                    print(f"[scheduler] 主力过滤异常（放行）: {e}")
                if kept:
                    push_pool[key] = kept
        except Exception as e:
            stats["failed"] += 1
            print(f"[scheduler] 战法 {key} 扫描失败: {e}")
    # ★ 宽度崩塌钩子（PLAN_2026-09-12 §3b#6，CONTRADICTION_RISK_HOOK 默认 off）：
    #   最近一个扫描日存在 severe 宽度崩塌（普跌日 breadth_collapse / 红盘护盘
    #   index_vs_breadth）→ 次日趋势类战法暂停企微推送（信号照常落库攒样本；
    #   模拟盘入池侧在 auto_ingest_signals 内同步挂钩）
    try:
        from app.contradictions.risk_hook import breadth_collapse_active, TREND_STRATEGIES
        _hook = breadth_collapse_active()
        if _hook.get("active"):
            _blocked = [k for k in push_pool if k in TREND_STRATEGIES]
            for _k in _blocked:
                stats["risk_hook_blocked"] = stats.get("risk_hook_blocked", 0) + len(push_pool.pop(_k))
            if _blocked:
                print(f"[scheduler] 宽度崩塌钩子生效（{_hook.get('date')} {_hook.get('type')}）："
                      f"趋势类 {_blocked} 暂停推送/入池")
    except Exception as e:
        print(f"[scheduler] 宽度崩塌钩子检查失败（放行）: {e}")
    _push_buy_signals(push_pool)
    # 模拟盘入池：与企微推送同一批信号（白名单 + 高/中置信度）
    try:
        from app.strategies.paper_trading import auto_ingest_signals
        stats["paper"] = auto_ingest_signals()
    except Exception as e:
        print(f"[scheduler] 模拟盘入池失败: {e}")
    return stats


def _push_buy_signals(push_pool: dict) -> None:
    """推送白名单战法当天的新买入信号到企微（置信度过滤 + 限量，避免刷屏）。"""
    if not push_pool:
        return
    try:
        from app.strategies.market_regime import detect_market_regime
        from app.strategies.recommendation import format_signal_message
        from app.flash.wechat import push_strategy_signals
        market = detect_market_regime()
        messages = []
        seen_codes = set()
        for strategy_en, results in push_pool.items():
            # 只推 高/中 置信度信号，按置信度降序限量
            cands = [s for s in results
                     if (s.get("confidence_level") or "low") in ("high", "medium")]
            cands.sort(key=lambda s: s.get("confidence") or 0, reverse=True)
            for s in cands[:PUSH_MAX_PER_STRATEGY]:
                if len(messages) >= PUSH_MAX_TOTAL:  # 全天总量上限（防多战法刷屏）
                    break
                code = s.get("code")
                if code in seen_codes:  # 同一股票多战法共振时只推一条，避免刷屏
                    continue
                seen_codes.add(code)
                messages.append(format_signal_message(strategy_en, s, market))
            if len(messages) >= PUSH_MAX_TOTAL:
                break
        push_strategy_signals(messages)
        if messages:
            print(f"[scheduler] 战法买入信号推送: {len(messages)} 条")
    except Exception as e:
        print(f"[scheduler] 战法买入信号推送失败: {e}")


# ── 次日开盘买点确认（白名单战法昨日信号的执行指引）──
OPEN_CONFIRM_WINDOW = (575, 680)   # 北京时间 09:35-11:20（开盘价稳定后；窗口加宽支持补跑）


def run_open_confirmation() -> dict:
    """执行开盘买点确认：读白名单战法最近一次扫描信号 → 拉实时开盘价 → 生成买点指引 → 推送。"""
    try:
        from app.strategies.recommendation import get_push_whitelist, build_open_confirmation
        from app.flash.wechat import push_strategy_signals
        from app.tencent import get_stocks_batch
        from app.database import db
        import json
    except Exception as e:
        print(f"[scheduler] 开盘买点确认导入失败: {e}")
        return {"sent": 0, "no_signals": False}

    signals = []
    for strategy_en in get_push_whitelist():
        row = db.fetch_one(
            "SELECT scan_date, results_json FROM strategy_results "
            "WHERE strategy_name=%s AND count>0 ORDER BY scan_date DESC LIMIT 1",
            (strategy_en,))
        if not row:
            continue
        try:
            items = json.loads(row["results_json"])
        except (json.JSONDecodeError, KeyError):
            continue
        for s in items:
            s["_strategy"] = strategy_en
            s["_scan_date"] = row["scan_date"]
            signals.append(s)
    if not signals:
        print("[scheduler] 开盘买点确认：白名单战法无历史信号")
        return {"sent": 0, "no_signals": True}

    quotes = {q.get("code"): q for q in get_stocks_batch([s["code"] for s in signals])}
    # ★ 量价验证：量比 = 实时量 / (昨日量 × 已交易分钟/240)，防诱多
    vol_ratios = _calc_vol_ratios([s["code"] for s in signals], quotes)
    messages = []
    for s in signals:
        q = quotes.get(s["code"])
        if not q:
            continue
        msg = build_open_confirmation(s, q, vol_ratios.get(s["code"]))
        if msg:
            messages.append(msg)
    push_strategy_signals(messages)
    print(f"[scheduler] 开盘买点确认推送: {len(messages)} 条")
    return {"sent": len(messages), "no_signals": False}


def _calc_vol_ratios(codes: list, quotes: dict) -> dict:
    """量比 = 实时成交量(手) / (昨日成交量 × 已交易分钟/240)。
    昨日量从数据库 kline_cache 读（全量缓存最后根=最近交易日收盘量）。
    数据缺失/过期的股票返回空（跳过量能维度，只按价格判定）。
    9:30 开盘起算已交易分钟；早于 9:30 时按 5 分钟兜底。"""
    from app.scoring.kline_cache import get_cached_klines_batch
    now = rules.beijing_now()
    elapsed = max(5, (now.hour * 60 + now.minute) - 570)  # 570 = 09:30
    cache = get_cached_klines_batch(list(set(codes)))
    ratios = {}
    for c in set(codes):
        ks = cache.get(c) or []
        if len(ks) < 2 or not ks[-1].get("volume"):
            continue
        q = quotes.get(c)
        if not q or not q.get("volume"):
            continue
        expected = float(ks[-1]["volume"]) * elapsed / 240
        if expected > 0:
            ratios[c] = round(float(q["volume"]) / expected, 2)
    return ratios


# ── 交易计划触发提醒（A4，2026-09-25 交易方法论落地计划）──────────────────
#   框架：盘前写预案（买价/止损/目标），盘中不临场——命中即推企微并闭环计划状态。
#   规则：现价 ≤ stop_loss → 认错线触发（置 status='hit'）；
#         现价 ≥ target → 兑现触发（置 status='hit'）；
#         |现价/buy_price−1| ≤ 2% → 到达买点附近（仅提醒，不闭环）。
#   去重：每计划每类型每日一次；行情读内存缓存（零额外请求）。
_PLAN_TRIGGER_DEDUPE = {"date": None, "keys": set()}


def _t_manual_buy_blocked(day: str) -> bool:
    """是否手动「今日禁止买入」（读 `t_manual_gate`；异常 fail-open=False，不误停交易）。"""
    try:
        from app import t_trade_exec as TX
        return bool(TX.manual_buy_blocked(day))
    except Exception as e:
        print(f"[plan-trigger] manual gate check failed: {str(e)[:60]}")
        return False


def _plan_auto_build(p: dict, price: float, day: str) -> dict:
    """建仓点命中 ⇒ **自动建一笔模拟底仓**（用户：价格到位，系统自动处理）。

    【★ 2026-11-18：不再区分 `plan_type`】
      用户："不需要我手动上车，自动用模拟仓模拟。"
      原先只对 `t_build` 自动建仓、`trial` 只提醒 —— 但那套区分的前提是
      "可能动用真实资金"。现在全程模拟（`t_sim_positions`，不碰 `user_portfolio`），
      让所有计划自动建仓才是自洽的：否则界面报"达目标✓"而用户没上车，
      那不是验证，是纸面推演。

    【为什么建模拟仓而不是真实持仓】
      没有券商接口 ⇒ 不可能真实成交。`user_portfolio` 是用户手工维护的真实
      持仓（无 source 列可区分），自动写入会让人误以为已经买入 ⇒ 只写
      `t_sim_positions`，并在推送里明说"模拟"。

    【为什么用现价而不是 buy_price】
      `buy_price` 是"计划价"，实际触发时现价已经落在它 ±2% 内。
      用现价，模拟盈亏才有意义（否则一开始就带着一个假的成本偏差）。

    返回 `{built, shares, price}` 或 `{}`（未建）。
    """
    from app import t_trade as TT
    from app import t_trade_exec as TX

    # 判定收敛在 `TT.auto_build_allowed`（可单测；两处各写一份必然漂移）
    # ★ 2026-11-16 加了"已跌破买点不建仓"：自动盘不能在破位处接刀。
    if not TT.auto_build_allowed(p.get("plan_type"), price, p.get("buy_price")):
        if TT.should_auto_build(p.get("plan_type")):
            print(f"[plan-trigger] auto_build skip {p.get('code')}: "
                  f"price {price:.2f} below buy_price {float(p.get('buy_price') or 0):.2f}")
        return {}
    code = str(p.get("code") or "")
    if not code or price <= 0:
        return {}
    # ratio 在 `t_plans`（日频预案）里，计划表本身不带 —— 取不到就用默认 1/3
    ratio = TT.T_RATIO_DEFAULT
    try:
        pp = TX.load_plan(code) or {}
        ratio = float(pp.get("ratio") or ratio)
    except Exception as e:
        print(f"[plan-trigger] auto_build ratio {code} failed: {str(e)[:60]}")
    # ★ 2026-12-27：股数走唯一口径 `TT.sim_base_shares`（单只金额封顶 10000 元；
    #   12-28 之前建仓走旧口径，不追溯改股数）
    shares = TT.sim_base_shares(price, ratio, day=day)
    # ★★ 2026-12-26（用户：「今日禁止买入」按钮 + 对照）：
    #   手动闸开启 ⇒ **不建真模拟底仓**，改记「对照影子」`t_manual_shadow`
    #   （同价/同股数/同计划；后续该计划的 target/stop 会把影子一并平掉）。
    #   手动闸优先于护栏：用户主动禁止时记 manual 影子，供「我的动作 vs 系统」对照。
    if _t_manual_buy_blocked(day):
        sh = TX.open_shadow(code, p.get("name") or code, price, shares,
                            plan_id=str(p.get("id") or ""),
                            plan_type=str(p.get("plan_type") or ""),
                            ratio=ratio, buy_price=float(p.get("buy_price") or 0),
                            stop_loss=float(p.get("stop_loss") or 0),
                            target=float(p.get("target") or 0),
                            day=day, note="手动禁止买入｜对照影子")
        print(f"[plan-trigger] manual gate ON {day}: skip build {code} → 记对照影子")
        return {"built": False, "shadow": True, "shares": shares, "price": price,
                "shadow_id": (sh or {}).get("id")}
    # ★★ 2026-12-27（P0 护栏 + P1 留档）：新开这笔模拟底仓前检查
    #   「持仓数 / 总敞口 / 单只权重 / 组合回撤」；被拦 ⇒ 不建真仓，
    #   按同一套 target/stop 记「护栏对照影子」(`block_source='guard'`)，
    #   以事后对比「有护栏 vs 没护栏」到底是保护了收益还是错过行情。
    try:
        from app import t_sim_review as SR
        g = SR.allow_new_position(code, float(shares) * float(price), day=day)
        if not g.get("allowed"):
            why = "; ".join(g.get("reasons") or [])
            print(f"[plan-trigger] guard block build {code}: {why}")
            sh = TX.open_shadow(code, p.get("name") or code, price, shares,
                                plan_id=str(p.get("id") or ""),
                                plan_type=str(p.get("plan_type") or ""),
                                ratio=ratio, buy_price=float(p.get("buy_price") or 0),
                                stop_loss=float(p.get("stop_loss") or 0),
                                target=float(p.get("target") or 0),
                                day=day, note="组合风控护栏拦截｜" + why,
                                source="guard")
            return {"built": False, "blocked": True, "guard_shadow": bool(sh),
                    "shadow": False, "shares": shares, "price": price,
                    "reasons": g.get("reasons") or [],
                    "shadow_id": (sh or {}).get("id")}
    except Exception as e:
        print(f"[plan-trigger] guard check failed（fail-open）: {str(e)[:70]}")
    r = TX.auto_build(code, p.get("name") or code, price, shares,
                      plan_id=str(p.get("id") or ""),
                      note="建仓点触发自动建（模拟）", day=day)
    if not r:
        return {}
    if r.get("skipped"):
        # 已有模拟底仓 ⇒ 只需把计划闭环，不重复建
        return {"built": False, "skipped": True, "shares": r.get("shares")}
    return {"built": True, "shares": r.get("shares"), "price": r.get("price")}


async def trade_plan_trigger_loop():
    while True:
        try:
            now = rules.beijing_now()
            today = now.strftime("%Y-%m-%d")
            if _PLAN_TRIGGER_DEDUPE["date"] != today:
                _PLAN_TRIGGER_DEDUPE.update({"date": today, "keys": set()})
            t = now.hour * 60 + now.minute
            is_open = False
            try:
                # ★ 2026-10-24（BK-51）：此处曾写 `flash_rules.get_china_market_status()`——
                #   `flash_rules` 从未导入 ⇒ NameError 被下一行 except 吞掉 ⇒ is_open 恒 False
                #   ⇒ A4 交易计划触发（止损/兑现/买点提醒）整条链静默死亡。
                is_open = bool(rules.get_china_market_status().get("is_open"))
            except Exception as e:
                # 吞异常必须可见（GUARDRAILS #11）：静默 here = 功能死亡且无迹可查
                print(f"[plan-trigger] market status failed: {str(e)[:80]}")   # ASCII（铁律⑥）
            if now.weekday() < 5 and 570 <= t < 900 and is_open:
                from app.tencent import _cache as _tcache
                stocks = _tcache.get("stocks") or {}
                if stocks:
                    from app.database import db
                    # ★ 2026-11-15（用户："重新审视一下之前的交易计划的交易逻辑，
                    #   有可能已经落后项目了"）两处过时修正：
                    #   ① `LIMIT 100` → **300**：计划变多后 100 条会静默漏掉。
                    #   ② 加 **90 天过期**：`status='waiting'` 原先是"永久"——
                    #      三个月前设的买点还在盘中比对，价格早就跑没影了，
                    #      属于"僵尸计划"。过期只是不参与触发，**不删数据**
                    #      （用户可能还想看历史）。
                    # ★ 2026-11-16：一次性读底仓（真实+模拟）。
                    #   【为什么必须在循环外】300 条计划 × 60s 若每条查一次持仓，
                    #    会把这个本该"零额外请求"的循环变成 DB 热点。
                    from app import t_trade_exec as TX
                    _holds = TX.holdings()

                    from datetime import timedelta as _td
                    _cutoff = (now - _td(days=90)).strftime("%Y-%m-%d %H:%M:%S")
                    # ★★ 2026-11-18：状态机从"一次性 waiting→filled"扩成完整闭环
                    #   `waiting`（等买点）→ `holding`（模拟仓已建）→ `targeted`/`stopped`
                    #   【为什么必须改】原实现建仓后置 `filled`，而本查询只取 waiting
                    #   ⇒ **后面触目标/止损永远不会触发**，模拟仓建了就没人管。
                    plans = db.fetch(
                        "SELECT id, code, name, buy_price, stop_loss, target, status, "
                        "plan_type, trigger_high_open, trigger_volume_break "
                        "FROM user_trade_plans WHERE status IN ('waiting','holding') "
                        "AND (created_at IS NULL OR created_at >= %s) "
                        "ORDER BY created_at DESC LIMIT 300", (_cutoff,)) or []
                    for p in plans:
                        q = stocks.get(str(p.get("code") or "")) or {}
                        price = float(q.get("price") or 0)
                        if price <= 0:
                            continue
                        hits = []
                        if p.get("stop_loss") and price <= float(p["stop_loss"]):
                            hits.append(("stop", f"认错线触发：{p['name']}({p['code']}) "
                                                 f"现价 {price:.2f} 跌破止损 {float(p['stop_loss']):.2f}——按计划认错"))
                        if p.get("target") and price >= float(p["target"]):
                            hits.append(("target", f"兑现触发：{p['name']}({p['code']}) "
                                                   f"现价 {price:.2f} 触及目标 {float(p['target']):.2f}——按计划兑现"))
                        # ★ 2026-11-18：`holding`（模拟仓已建）只判目标/止损，
                        #   不再判买点 —— 否则每 60s 都会重复推"到达买点"，
                        #   而模拟仓早就建好了（幂等虽能防重复建，防不了推送刷屏）。
                        if p.get("buy_price") and p.get("status") != "holding":
                            # ★★ 2026-11-16（用户："云南铜业收盘 12.62，还是按买 12.71 吗？"）：
                            #   **跌破买点 ≠ 到达买点**。
                            #   原实现只看 `abs(dev) <= 2%` 不分方向 ⇒
                            #   支撑 12.71 已被跌破（收 12.62、最低 12.50），系统依然推
                            #   "到达买点附近，按预案试仓" —— 等于**在破位处喊买**。
                            #   买点的语义是"回踩支撑"，支撑一破这个前提就不成立了。
                            #   ⇒ 拆成两种：上方接近（真买点）/ 已跌破（支撑失效，重估）
                            _bp = float(p["buy_price"])
                            _dev = price / _bp - 1 if _bp else 0
                            if abs(_dev) <= 0.02:
                                if _dev >= 0:
                                    hits.append((
                                        "buy",
                                        f"到达买点附近：{p['name']}({p['code']}) "
                                        f"现价 {price:.2f} ≈ 买价 {_bp:.2f}"
                                        f"（上方 {_dev * 100:.1f}%），按预案试仓"))
                                else:
                                    # ★★ 2026-11-16（用户："按你的建议来" = 等它站回 12.71）：
                                    #   **必须用独立 kind `buy_broken`**。
                                    #   去重 key 是 `{id}|{kind}|{today}`；若跌破也塞进
                                    #   `kind='buy'`，则会天的 key 用掉之后，
                                    #   **盘中站回买点上方时不会再推"到达买点"**
                                    #   —— 恰好把用户等的那个信号吞掉。
                                    #   拆开后：跌破推一次、站回再推一次，各自独立。
                                    #   `_plan_auto_build` 只认 `kind=='buy'`
                                    #   ⇒ 破位提示**不会**触发自动建仓。
                                    hits.append((
                                        "buy_broken",
                                        f"**已跌破买点**：{p['name']}({p['code']}) "
                                        f"现价 {price:.2f} 低于买价 {_bp:.2f}"
                                        f"（{_dev * 100:.1f}%），**支撑可能失效** —— "
                                        f"先重估，别直接试仓；"
                                        f"若重新站回 {_bp:.2f} 上方会再提醒一次"))
                        # ★★ 2026-09-25（A4）两条**结构化条件** —— 用户盘前写死"什么情况才动手"，
                        #   盘中由系统判断并提醒 ⇒ 到点只需执行，不用临场决策。
                        #   ⚠️ 零新增请求：全部读 `tencent._cache` 内存行情（与上面同源）。
                        try:
                            chg = float(q.get("change_pct") or 0)
                            _op = float(q.get("open") or 0)
                            # ★★ 2026-11-15 修正：**直接读 `prev_close`**，缺失才反推。
                            #   【原注释已过时】原写"不确定行情源是否提供该字段"——
                            #     实测 `tencent.py:424` **早已解析 `prev_close`**。
                            #   【为什么反推危险】`price/(1+chg/100)` 在 **`chg == 0`** 时
                            #     得到 `prev == price` ⇒ 高开幅度被算成 **0%**，
                            #     于是"高开试仓"条件永久不成立。
                            #     这与国债收益率那次**「假 0」是同源错误**：
                            #     数据缺失被伪装成"没有变化"，而且不报错、看不出来。
                            #   ⇒ 先信 `prev_close`；确实缺失时才退回反推（保底）。
                            prev = float(q.get("prev_close") or 0)
                            if prev <= 0:
                                prev = price / (1 + chg / 100.0) if abs(chg) < 99 else 0
                            if p.get("trigger_high_open") and _op > 0 and prev > 0:
                                open_pct = (_op / prev - 1) * 100
                                thr = float(p["trigger_high_open"])
                                if open_pct >= thr:
                                    hits.append(("high_open",
                                                 f"高开试仓条件达成：{p['name']}({p['code']}) "
                                                 f"开盘 {_op:.2f}（高开 {open_pct:+.2f}% ≥ 阈值 {thr:g}%）"
                                                 f"，现价 {price:.2f}——按预案试仓"))
                            if p.get("trigger_volume_break"):
                                tb = float(p["trigger_volume_break"])
                                # ★★ 2026-11-15 修正：**用真实量比**替换"涨幅≥1%"的近似。
                                #   【原注释已过时】原文写"真正的'放量'需量比，
                                #     而量比要读 kline_cache"——实测
                                #     `tencent.py:458` **已解析 `volume_ratio`**，
                                #     障碍不存在了。
                                #   【原实现的问题】涨 1% 但**缩量**也算"放量过价"，
                                #     把"慢慢磨上去"当成"资金推动" ⇒ 误触发。
                                #   【兜底】量比缺失（0）时退回老口径，
                                #     否则行情源不含量比就会让这条规则静默失效。
                                vr = float(q.get("volume_ratio") or 0)
                                ok_vol = (vr >= 1.2) if vr > 0 else (chg >= 1.0)
                                if price >= tb and ok_vol:
                                    hits.append(("volume_break",
                                                 f"放量过价触发：{p['name']}({p['code']}) "
                                                 f"现价 {price:.2f} 站上 {tb:.2f}"
                                                 f"（量比 {vr:.2f}，当日 {chg:+.2f}%）"
                                                 f"——按预案执行"))
                        except Exception as e3:
                            print(f"[plan-trigger] structured check failed {p.get('code')}: {e3}")
                        # ★★ 2026-11-16：**没有底仓就没有"兑现/认错"**。
                        #   建仓点计划若当天直接高开越过 target，原先会先推
                        #   "按计划兑现"并把计划置 hit ⇒ 买点永远不再触发，
                        #   用户看到"兑现了"但成交页空的（实测福能/渤海）。
                        #   判定收敛在纯函数，便于单测。
                        from app import t_trade as TT
                        _code = str(p.get("code") or "")
                        _has_base = float(
                            (_holds.get(_code) or {}).get("shares") or 0) > 0
                        hits = TT.plan_signals_for_holding(hits, _has_base)
                        for kind, text in hits:
                            key = f"{p['id']}|{kind}|{today}"
                            if key in _PLAN_TRIGGER_DEDUPE["keys"]:
                                continue
                            _PLAN_TRIGGER_DEDUPE["keys"].add(key)
                            # ★★ 2026-11-16（用户："价格到位，系统自动处理"）：
                            #   做T 建仓计划命中买点 ⇒ **自动建模拟底仓**，随后盘中
                            #   做T 循环就能对它工作，全链路无人值守。
                            #   ⚠️ 只对 `t_build` 生效；普通试仓仍只是提醒。
                            built = {}
                            if kind == "buy":
                                built = _plan_auto_build(p, price, today)
                                if built.get("built"):
                                    text = (text + "\n**已自动建模拟底仓** %d 股 @ %.2f"
                                            "（模拟记账，**未真实下单**）；"
                                            "盘中将自动按预案做T"
                                            % (built["shares"], built["price"]))
                                elif built.get("skipped"):
                                    text = (text + "\n（已有模拟底仓 %.0f 股，不重复建）"
                                            % float(built.get("shares") or 0))
                                elif built.get("guard_shadow"):
                                    text = (text + "\n⛔ **组合风控护栏拦截**（%s）⇒ 未建模拟底仓；"
                                            "已记「护栏对照影子」%d 股 @ %.2f"
                                            "（按系统原逻辑本会建仓，之后到目标/止损照常平影子作对照）"
                                            % ("；".join(built.get("reasons") or []),
                                               int(built["shares"]), built["price"]))
                                elif built.get("shadow"):
                                    text = (text + "\n⛔ **今日手动禁止买入** ⇒ 未建模拟底仓；"
                                            "已记「对照影子」%d 股 @ %.2f"
                                            "（按系统原逻辑本会建仓，之后到目标/止损照常平影子作对照）"
                                            % (int(built["shares"]), built["price"]))
                            # ★★ 2026-11-15（用户："重新审视…交易计划的交易逻辑，
                            #   有可能已经落后项目了"）：**按语义分流**，原来 5 种全走 risk。
                            #   · `stop` = 要认错，**真风险** ⇒ `risk` 群（必须立刻看到）
                            #   · `target`/`buy`/`high_open`/`volume_break` = 纪律与机会
                            #     ⇒ `coach` 群，与做T 的触发/平仓**同一出口**
                            #   【为什么】全塞 risk 会让"买点到了"淹没"跌破止损"；
                            #     而且做T 已经走 coach，交易动作该在同一个群。
                            #   ⚠️ coach 群未配置时 `notify` 会**回落主群**
                            #     （`wechat.py:147`）⇒ 不会丢消息，改这里没有"收不到"风险。
                            cat = "risk" if kind == "stop" else "coach"
                            try:
                                from app.flash.wechat import notify
                                notify(cat, "交易计划触发", text, force=True)
                            except Exception as e2:
                                print(f"[plan-trigger] push failed: {e2}")
                            if kind in ("stop", "target"):
                                # ★★ 2026-11-18（用户："自动用模拟仓模拟"）：
                                #   到目标/止损 ⇒ **自动平掉模拟仓并记账**，
                                #   把真实盈亏写进推送（不是只把状态改成"达目标✓"）。
                                closed = TX.close_sim_by_plan(p["id"], price, kind)
                                # ★★ 2026-12-26：手动禁止买入期间的「对照影子」也按同一
                                #   target/stop 平掉（有影子没模拟仓时也能闭环）
                                sh_closed = TX.close_shadow_by_plan(p["id"], price, kind)
                                _skip = ((closed and closed.get("skipped"))
                                         or (sh_closed and sh_closed.get("skipped")))
                                # ★★★ 2026-12-05（用户：\"当天建底仓、当天卖出，而市场是 T+1\"）：
                                #   今日建的仓**当天不能卖** ⇒ 不平仓、**不置终态**。
                                #   ⚠️ 不置终态是关键：若置成 targeted/stopped，上层就再也
                                #      不会捞到它 ⇒ 仓位永远挂着没人管。保持 holding，
                                #      明天 `_PLAN_TRIGGER_DEDUPE` 的 key 带日期会重新触发。
                                if _skip:
                                    _od = ((closed or {}).get("open_date")
                                           or (sh_closed or {}).get("open_date"))
                                    text = (
                                        text + "\n⚠️ **T+1 不可当日平仓**（今日刚建仓 "
                                        "%s）—— 保持持仓，明日再判" % _od)
                                else:
                                    if closed:
                                        _sg = "+" if closed["pnl"] >= 0 else ""
                                        text = (
                                            text + "\n**模拟仓已平** %d股 %.2f→%.2f，"
                                            "模拟盈亏 %s%.2f 元（%s%.2f%%）"
                                            "（纯模拟，未真实下单）"
                                            % (int(closed["shares"]), closed["cost"],
                                               closed["close"], _sg, closed["pnl"],
                                               _sg, closed["pnl_pct"]))
                                    if sh_closed:
                                        _sg = "+" if sh_closed["pnl"] >= 0 else ""
                                        text = (
                                            text + "\n**对照影子已平**（手动禁止买入期间本会建仓）"
                                            " %d股 %.2f→%.2f，对照盈亏 %s%.2f 元（%s%.2f%%）"
                                            % (int(sh_closed["shares"]), sh_closed["cost"],
                                               sh_closed["close"], _sg, sh_closed["pnl"],
                                               _sg, sh_closed["pnl_pct"]))
                                    # 闭环成终态（不再被上层的 waiting/holding 查询捞到）
                                    _end = "targeted" if kind == "target" else "stopped"
                                    db.execute(
                                        "UPDATE user_trade_plans SET status=%s, hit_at=%s "
                                        "WHERE id=%s", (_end, now.isoformat(), p["id"]))
                            elif (built.get("built") or built.get("skipped")
                                  or built.get("shadow") or built.get("guard_shadow")):
                                # ★ 2026-11-18：建仓后进入 `holding`（**不是 filled**）。
                                #   原用 filled 是死路：上层只查 waiting ⇒ 目标/止损
                                #   永远不会触发，模拟仓建了就没人管。
                                db.execute(
                                    "UPDATE user_trade_plans SET status='holding', hit_at=%s "
                                    "WHERE id=%s AND status='waiting'",
                                    (now.isoformat(), p["id"]))
        except Exception as e:
            print(f"[plan-trigger] error: {e}")
        await asyncio.sleep(60)


# ══════════════════════════════════════════════════════════════════════════
#  做T 触发（2026-11-15，用户："新增股票量化做T功能…盘中获取实时行情"）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么这样分两段跑】
#   支撑/阻力是**日频**的（收盘后才更新）⇒ 盘后用 `t_trade_exec.scan_market()`
#   扫全市场生成预案落库；盘中本循环只做"读库预案 + 读内存实时价 + 比对"，
#   **零额外外部请求**（与 `trade_plan_trigger_loop` 同款纪律）。
#   ⚠️ 盘中绝不重算位 —— 重算会让支撑/阻力漂移，触发判断失去意义。
#
# 【只盯"关注列表"】
#   全市场今天可能有 300+ 只 feasible，全部盯会变成推送灾难。
#   ⇒ 只处理 **自选（user_watchlist）+ 持仓（user_portfolio）** 的票。
#     开仓后的平仓除外：那是已发生的头寸，必须盯到平掉。
#
# 【各只每天最多 1 次】
#   去重落在 DB（`t_trade_exec.has_traded`）而不是内存 set ⇒ 进程重启不丢。

# 正T 的**安全上限**（真实资金系统拿不到）——事实源在 `t_trade.T_CASH_ASSUMED`，
# 这里不再自己读环境变量（两处各读一份必然漂移）。
# 尾盘强制平仓时刻（分钟数）：14:50 之后不再开新T，已有仓位按现价平掉，不留隔夜
_T_TRADE_CLOSE_MIN = 890

# "为什么没买"的日志去重（每只每天只说一次，否则 60s 一轮会把日志刷满）
_T_SKIP_LOGGED = {"day": "", "codes": set()}


def _t_skip_note(code: str, reason: str, day: str) -> None:
    """记录"看到了信号但不能下单"的原因（**不推送**，只留痕）。

    ⚠️ 为什么必须留痕：否则用户只会看到"今天没触发"，而实际是"底仓不足以下单"——
      两者处置完全不同（前者等机会，后者要么加仓要么放弃这个标的）。
    """
    if _T_SKIP_LOGGED["day"] != day:
        _T_SKIP_LOGGED["day"] = day
        _T_SKIP_LOGGED["codes"] = set()
    if code in _T_SKIP_LOGGED["codes"]:
        return
    _T_SKIP_LOGGED["codes"].add(code)
    print(f"[t-trade] skip {code}: {reason}")


def _t_trade_watch_codes() -> set:
    """做T 关注的票（自选 + 持仓）。

    ⚠️ 实现只有一份：`t_trade_exec.watch_codes()`（API 的 `watch_only` 也用它）。
      两处各写一份会漂移 —— 本项目已多次踩这个坑。
    """
    from app import t_trade_exec as TX
    return TX.watch_codes()


def _t_live_price(code: str) -> float:
    """单只标的的**实时价**（qt.gtimg.cn 单请求，GBK 编码）——做T 开/平仓的决策价。

    ★★ 2026-11-29 修真 bug：决策价原来取 `_cache["stocks"]` 全市场快照，而它由
      flash_brief / portfolio_radar 等任务驱动刷新 —— 盘中没人开页面时可停在几小时前。
      实测 2026-11-27 尾盘强平：002568 按 15.65 平（真实 14:51 = 16.20，收 16.22）、
      002166 按 5.48 平（真实 5.66）—— 明明上涨的交易日被记成亏损。
      现在每笔开/平仓决策前对该**单只**发 1 次请求（一天几笔，开销可忽略）。
      失败返回 0（调用方一律跳过本轮，**不复用缓存价**），绝不用过期价交易。
    """
    try:
        from app import tencent as _t
        c = str(code)
        pfx = _t._CODE_TO_PREFIX.get(c, "sz" if c[:1] in ("0", "3") else "sh")
        r = _t._session.get(f"https://qt.gtimg.cn/q={pfx}{c}", timeout=5)
        try:
            r.encoding = "gbk"      # 腾讯返回 GBK，不显式设会中文乱码（价格不受影响，仍显式设）
        except Exception:  # noqa: except_pass  编码设置失败不影响价格解析
            pass
        fields = (r.text or "").split("~")
        return float(fields[3]) if len(fields) > 3 and fields[3] else 0.0
    except Exception as e:
        print(f"[t-trade] live price {code} failed: {str(e)[:70]}")
        return 0.0


def _t_index_chg(code: str = "sh000300"):
    """指数**相对今开**的涨跌幅（%，负=跌）；拿不到返回 None —— 做T「大盘盘中走弱闸」的决策值。

    ★★ 2026-12-26（用户：「加上」指数门）：
      12-04 沪深300 高开 +0.64% 后单边下杀，09:35 已较今开 −0.49%、全天 −1.3~−2%，系统仍连开 9 笔
      接支撑 ⇒ 9 笔全亏 −239.21。57 笔回测：开仓时 沪深300 相对今开 ≤ −0.3% 的 14 笔仅 1 胜（+6.22），
      其余 43 笔 27.9% 胜率、净 +190.36。
    · 取「相对今开」而不是昨收：09:30 起就有值，高开/低开不会把开盘缺口当信号。
    · 与 `_t_live_price` 同源同纪律：只对**单只指数**发 1 次请求（qt.gtimg.cn，字段 [3]=现价
      [5]=今开，已实测 sh000300 88 字段）；失败/今开为 0 返回 None ⇒ 调用方 fail-open 不拦。
    """
    try:
        from app import tencent as _t
        c = str(code or "sh000300")
        r = _t._session.get(f"https://qt.gtimg.cn/q={c}", timeout=5)
        try:
            r.encoding = "gbk"
        except Exception:  # noqa: except_pass  编码设置失败不影响价格解析
            pass
        f = (r.text or "").split("~")
        if len(f) <= 5:
            return None
        price, op = float(f[3] or 0), float(f[5] or 0)
        if price <= 0 or op <= 0:
            return None
        return round((price / op - 1) * 100, 2)
    except Exception as e:
        print(f"[t-trade] index chg {code} failed: {str(e)[:70]}")
        return None


def _t_trade_tick(TT, TX, stocks: dict, now, t_min: int) -> None:
    """一次做T 检查（拆出来便于单测；`TT`=t_trade, `TX`=t_trade_exec）。"""
    from app.flash.wechat import notify
    day = now.strftime("%Y-%m-%d")

    # ★★ 2026-12-26（用户「按你建议来」）：`T_HOLD_DAYS` 隔夜持有模式（默认 0 = 现行当天 14:50 强平）
    hold = int(getattr(TT, "T_HOLD_DAYS", 0) or 0)

    # ★★ 2026-12-26（复核项 2）：跨日残留 `open` 清理 —— 正常应 14:50 强平，但若那一轮
    #   进程重启/异常没跑到，那笔 T 会永远停在 open（`open_trades` 只查当天 ⇒ 永不处理）。
    #   次日盘中第一轮用实时价补平 + 告警（status=closed，note 写明"跨日残留"）。
    #   ⚠️ `T_HOLD_DAYS>0`（隔夜持有）时跨日 open 是**预期状态**，不走这段（否则隔夜就
    #     被当残留立刻平掉）；到期/超期由下面 ① 的持有天数判断处理。
    if hold <= 0:
        for tr in TX.stale_open_trades(day):
            code = str(tr.get("code") or "")
            price = _t_live_price(code)
            if price <= 0:
                continue
            why = ("跨日残留自动平仓（原交易日 %s 未平，按现价 %.2f 补平）"
                   % (tr.get("trade_date") or "?", price))
            r = TX.close_trade(tr["id"], price, status="closed", note=why)
            if not r:
                continue
            print(f"[t-trade] stale open closed: {tr.get('id')} @ {price:.2f}")
            try:
                notify("coach", "做T 跨日残留平仓", (
                    f"**{tr.get('name')}({code})** 原交易日 {tr.get('trade_date')} 未平，"
                    f"已按现价 {price:.2f} 补平；盈亏 {r['pnl']:+.2f} 元"), force=True)
            except Exception as e:
                print(f"[t-trade] stale close push failed: {e}")

    # ── ① 已开的T：盯平仓（含尾盘强制平 / 持有到期平） ──
    open_list = TX.open_trades(day) if hold <= 0 else TX.all_open_trades()
    _open_codes = ({str(x.get("code") or "") for x in open_list} if hold > 0 else set())
    for tr in open_list:
        code = str(tr.get("code") or "")
        # ★★ 2026-11-29：平仓价必须用**实时价** —— `stocks` 快照可能停在几小时前
        #   （实测亏单即此根因，见 _t_live_price docstring）；每笔在手的 T 只 1 次请求。
        # ★★ 2026-12-26（复核项 3）：实时价拿不到就跳过本轮（60s 后重试），
        #   **不再回退 stocks 缓存** —— 缓存可能是几小时前的价，与「绝不用过期价交易」矛盾。
        price = _t_live_price(code)
        if price <= 0:
            continue
        plan = TX.plan_for_trading(tr["code"], day) or {}
        sig = TT.check_trigger(plan, price, open_side=tr["direction"])
        if hold <= 0:
            held = 0
            force = t_min >= _T_TRADE_CLOSE_MIN
        else:
            # ① 隔夜模式：到阻力/止损照常先平；否则持有到第 N 个交易日 14:50 平；
            #   若进程错过那一轮（held > N）⇒ 任意时刻补平，不再等 14:50。
            held = int(TX.trading_days_held(tr.get("trade_date"), day))
            force = (held >= hold) and (t_min >= _T_TRADE_CLOSE_MIN or held > hold)
        if not sig and not force:
            continue
        kind = (sig or {}).get("kind") or "close"
        status = "stopped" if kind == "stop" else "closed"
        if (sig or {}).get("text_why"):
            why = sig["text_why"]
        elif hold > 0:
            why = ("持有 %d 个交易日到期（T_HOLD_DAYS=%d）%02d:%02d 平仓"
                   % (held, hold, t_min // 60, t_min % 60))
        else:
            why = "尾盘 %02d:%02d 强制平仓（不留隔夜）" % (t_min // 60, t_min % 60)
        r = TX.close_trade(tr["id"], price, status=status, note=why)
        if not r:
            continue
        dd = "正T" if tr.get("direction") == "long_t" else "反T"
        try:
            notify("coach", "做T 平仓", (
                f"**{dd}平仓** {tr.get('name')}({tr['code']})：{why}\n"
                f"盈亏 **{r['pnl']:+.2f} 元（{r['pnl_pct']:+.2f}%）**"), force=True)
        except Exception as e:
            print(f"[t-trade] close push failed: {e}")

    # ── ② 未开过的：找开仓（只限关注列表） ──
    if t_min >= _T_TRADE_CLOSE_MIN:
        return                    # 尾盘不开新T（接不回来）
    # ★★ 2026-12-26：开新T 时间窗（默认仅 09:30–10:30，`T_OPEN_LATEST` 可调）
    #   10:30 前 46 笔净 +182.85（净胜率 30.4%）vs 10:30 后 11 笔 −240.97（9.1%）；
    #   5 分钟回测同向 ⇒ 只拦「开新」，上面 ① 已开仓的平仓/止损照常。
    if not TT.open_window_ok(t_min):
        return
    # ★★ 2026-12-26（用户：「今日禁止买入」按钮 + 对照）：手动闸开启 ⇒ 今日**不开新T**
    #   （① 已开仓的平仓/止损在上面照常执行；建仓计划自动建仓同一开关、并记对照影子）。
    #   读不到闸状态（异常/旧库）⇒ fail-open 不拦。
    try:
        if TX.manual_buy_blocked(day):
            _t_skip_note("--", "今日手动『禁止买入』⇒ 不开新T（已持仓平仓/止损照常）", day)
            return
    except Exception as e:
        print(f"[t-trade] manual gate check failed: {str(e)[:60]}")
    watch = _t_trade_watch_codes()
    if not watch:
        return
    plans = {p["code"]: p for p in TX.list_plans(feasible_only=True)}
    holds = TX.holdings()
    # ★ 安全上限，不是"真实可用资金"（系统拿不到实盘现金，见 `calc_shares`）。
    #   ⚠️ **不读 regime / risk_frozen / cooldown** —— 那些是"加新仓"的闸门，
    #   做T 净仓位不变，不该被它们拦住（用户 2026-11-15 明确要求）。
    cash = TT.T_CASH_ASSUMED
    # ★★ 2026-12-26（用户「加上」指数门）：大盘盘中走弱（指数相对今开跌幅 ≥ 阈值%）不开新T。
    #   · 只拦「开新」—— ① 已开仓的平仓/止损在上面照常执行；
    #   · 指数只在**第一个通过的信号**到来时取 1 次（本 tick 内复用），失败 None ⇒ fail-open 不拦。
    _idx = {"done": False, "v": None}

    def _idx_chg():
        if not _idx["done"]:
            _idx["done"] = True
            _idx["v"] = _t_index_chg(getattr(TT, "T_INDEX_CODE", "sh000300"))
        return _idx["v"]

    for code in sorted(watch):
        p = plans.get(code)
        if not p:
            continue                    # 今天没有可行预案 ⇒ 不做
        if hold > 0 and code in _open_codes:
            continue                    # 隔夜持有模式：该票仍有未平 T ⇒ 不开新（避免叠仓）
        if TX.has_traded(code, day):
            continue                    # 每只每天最多 1 次
        q = stocks.get(code) or {}
        price = float(q.get("price") or 0)
        if price <= 0:
            continue
        sig = TT.check_trigger(p, price)
        if not sig:
            continue
        # ★★ 2026-11-29：触发后必须用**实时价**确认再开仓 —— `stocks` 快照可能停在
        #   几小时前，在过期价上"触发"的信号不算数（2026-11-27 尾盘强平亏单同根因）。
        #   实时价拿不到 ⇒ 本轮放弃，60s 后重来；换实时价后信号不再成立 ⇒ 假触发丢弃。
        fresh = _t_live_price(code)
        if fresh <= 0:
            continue
        sig = TT.check_trigger(p, fresh)
        if not sig:
            continue
        # ★★ 2026-12-26（用户「加上」指数门）：大盘盘中走弱不开新T ——
        #   指数相对今开跌幅 ≥ `T_INDEX_DOWN_BLOCK`%（默认 0.3）⇒ 跳过并留痕；
        #   指数取不到（None）⇒ fail-open 不拦。阈值 0 = 关闭。
        if getattr(TT, "T_INDEX_DOWN_BLOCK", 0) > 0:
            _chg = _idx_chg()
            if TT.index_weak(_chg):
                _t_skip_note(code, ("沪深300 相对今开 %.2f%% ≤ -%.2f%%（大盘盘中走弱 ⇒ 不开新T）"
                                    % (_chg, TT.T_INDEX_DOWN_BLOCK)), day)
                continue
        price = fresh
        direction = sig["direction"]
        base = float((holds.get(code) or {}).get("shares") or 0)
        # ★★ 2026-12-15（用户："出现了当天建仓，当天t的情况"）：
        #   做T 的"卖出"必须来自**可卖底仓**（A 股 T+1）：今天刚建的底仓（模拟仓
        #   open_date=今天 / 真实仓 created_at=今天）以及今日做T 买入的股数都不可卖。
        #   实测 601096 宏盛华源 12-15：09:30:04 自动建底仓 300 股 → 09:38 正T 买 100 股
        #   → 14:50 卖 100 股（+2 元）⇒ 当天买的 300 股根本卖不掉，这笔盈亏不可能实现。
        avail = TX.sellable_shares(code, day, holds=holds)
        if direction not in TT.resolve_direction(avail > 0, cash > 0):
            if base > 0 and avail <= 0:
                _t_skip_note(code, "底仓为今日新建/今日买入（T+1 不可卖）⇒ 今日不能做T", day)
            continue                    # 无可卖底仓却给信号 ⇒ 跳过
        ratio = float(p.get("ratio") or TT.T_RATIO_DEFAULT)
        bought_today = TX.today_bought(code, day)
        # ★ 2026-11-15（用户："要看下资金现状给不给买入"）：
        #   正T 走 `buy_check` —— 算不出数量时**说清原因**（底仓不足 100 股 /
        #   资金上限不够），而不是静默跳过。反T 仍用 `calc_shares`
        #   （它的约束是"底仓 − 今日买入"，本来就是卖自己的持仓）。
        # ★ 2026-12-15：口径统一用**可卖底仓 avail**（已扣今日买入/今日建仓）——
        #   avail 本身已是可卖量，反T 传 today_bought=0（避免二次扣减）。
        if direction == "long_t":
            chk = TT.buy_check(avail, cash, price, ratio, today_bought=0)
            if not chk["ok"]:
                _t_skip_note(code, chk["reason"], day)
                continue
            shares = chk["shares"]
        else:
            shares = TT.calc_shares(direction, price, avail, cash, ratio, today_bought=0)
            if shares <= 0:
                _t_skip_note(code, "反T 可卖数量不足 100 股（底仓不足或今日已买入）", day)
                continue
        # ★★ 2026-12-26（改善 1）：单笔成交额下限 —— 低于 T_MIN_TRADE_AMOUNT 不做
        #   （实测 44/57 笔 100 股单均成交额 1390 元、均费用 9.48 元，净胜率仅 20.5%）
        _amt = float(shares) * price
        if TT.T_MIN_TRADE_AMOUNT > 0 and _amt < TT.T_MIN_TRADE_AMOUNT:
            _need_base = TT.min_base_shares_for_turnover(price, ratio)
            _t_skip_note(code, ("单笔成交额 %.0f 元 < 最低 %.0f 元（固定佣金摊薄不够；"
                                "把底仓加到 ≥ %d 股再做T）"
                                % (_amt, TT.T_MIN_TRADE_AMOUNT, _need_base)), day)
            continue
        # ★★ 2026-12-26（改善 2）：空间门槛动态化 —— 费用率 × T_COST_MULT（小额单门槛更高）
        _need_space = TT.min_space_pct(_amt)
        _sp = float(p.get("space_pct") or 0)
        if _sp and _sp < _need_space:
            _t_skip_note(code, ("空间 %.2f%% < 动态门槛 %.2f%%（成交额 %.0f 元的费用率 ×%.1f）"
                                % (_sp, _need_space, _amt, TT.T_COST_MULT)), day)
            continue
        r = TX.open_trade(code, p.get("name") or "", direction, price, shares,
                          ratio, note=sig["text_why"], day=day)
        if not r:
            continue
        dd = "正T 买入" if direction == "long_t" else "反T 卖出"
        # ★ 2026-11-15：正T 文案不再说"按假设资金" —— 仓位已改为**以底仓为基准**
        #   （`calc_shares` 的完整说明）。系统拿不到实盘现金，说"假设资金"
        #   会让用户以为系统知道他有多少钱。
        extra = ("（注意：若今日有手动加仓，可卖数量需自行核对 T+1）"
                 if direction == "short_t" else
                 "（仓位按底仓 %d 股的 %.0f%% 计算）" % (int(base), ratio * 100))
        # ★ 2026-11-16：底仓若是**模拟**的，必须在推送里说清 ——
        #   否则用户会以为"系统用我的真实持仓在做T"。
        if (holds.get(code) or {}).get("sim"):
            extra += "\n⚠️ 底仓为**模拟仓**（自动建仓，非真实成交）；盈亏仅作参考"
        try:
            notify("coach", "做T 触发", (
                f"**{dd}** {p.get('name')}({code}) {shares} 股 @ {price:.2f}："
                f"{sig['text_why']}\n"
                f"预案支撑 {p.get('support'):.2f} / 阻力 {p.get('resistance'):.2f}"
                f"（空间 {p.get('space_pct'):.2f}%），仓位比例 {ratio:.0%}\n"
                f"{extra}"), force=True)
        except Exception as e:
            print(f"[t-trade] open push failed: {e}")


async def t_trade_loop():
    """做T 盘中循环（60s，交易时段自门控）。"""
    while True:
        try:
            now = rules.beijing_now()
            t_min = now.hour * 60 + now.minute
            is_open = False
            try:
                is_open = bool(rules.get_china_market_status().get("is_open"))
            except Exception as e:
                # 吞异常必须可见（GUARDRAILS #11）：静默 = 功能死亡且无迹可查
                print(f"[t-trade] market status failed: {str(e)[:80]}")
            if now.weekday() < 5 and 570 <= t_min < 900 and is_open:
                from app.tencent import _cache as _tc
                stocks = _tc.get("stocks") or {}
                if stocks:
                    from app import t_trade as TT
                    from app import t_trade_exec as TX
                    _t_trade_tick(TT, TX, stocks, now, t_min)
        except Exception as e:
            print(f"[t-trade] loop error: {str(e)[:90]}")
        await asyncio.sleep(60)


# ══════════════════════════════════════════════════════════════════════════
#  评分有效性周检（2026-11-15）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么需要】
#   `scoring.ranking_history.get_bucket_stats()` **早就算出了**
#   "评分与未来收益负相关"（实测 70-80 档 T+20 -10.84% vs 60-70 档 -7.20%），
#   但结论**只躺在接口返回里**，没有任何出口 ⇒
#   用户只能靠自己某天发现"怎么高分总在跌"。
#
# 【为什么是周检】
#   分桶回测要跑 2800 条记录 × K 线，重；且这个结论是慢变量，
#   一天一变反而变噪音。⇒ 每周一 16:00 后跑一次，命中才推。
_SCORE_HEALTH_LAST = {"week": ""}


async def score_health_loop():
    """评分有效性周检：分数与未来收益负相关时**主动推企微**。

    ⚠️⚠️ 2026-11-16 故障复盘（用户："线上怎么接口请求都超时了？"）：
      原实现在 `try` 里跑回测、**成功后才写 `_SCORE_HEALTH_LAST`**
      ⇒ 一旦回测抛异常（或超时被中断），标记不更新
      ⇒ 这个循环**每 600 秒重跑一次**，从 16:00 到 24:00 最多 **48 次**。
      实测 `get_bucket_stats(120)` 单次 **167 秒** ⇒
        48 × 167 ≈ **13360 秒（3.7 小时）几乎全天在打数据库**
      ⇒ 把连接打满 ⇒ **所有接口跟着超时**。
      修法两条：
        ① **无论成败都先记"本周已跑"**，异常只留痕、不重试；
        ② 窗口 **120 → 60 天**（单次负载减半，结论方向不变）。
    """
    while True:
        try:
            now = rules.beijing_now()
            wk = now.strftime("%Y-W%W")
            t_min = now.hour * 60 + now.minute
            # ★ 2026-11-16：时间窗 **16:00 → 20:00**。
            #   原定 16:00 与盘后全市场扫描（15:40 起）**撞在同一时段**，
            #   两个重活一起打库正是上次超时的放大因素。
            #   挪到 20:00：夜间无人访问，慢一点也没有感知。
            if (_SCORE_HEALTH_ENABLED and now.weekday() == 0
                    and 1200 <= t_min < 1440
                    and _SCORE_HEALTH_LAST["week"] != wk):
                # ★ 先占位：本次无论成败都算"已跑过"，**绝不重试**。
                _SCORE_HEALTH_LAST["week"] = wk
                try:
                    import time as _t

                    from app.scoring.ranking_history import get_bucket_stats

                    # ★ 2026-11-16：**记录单次耗时**。
                    #   上次故障之所以难定位，就是因为"跑多久"没有任何日志——
                    #   只有"接口都超时了"这个现象。有耗时才能在下次直接看出
                    #   "这个循环开始变慢了"，而不是等它把库打满。
                    _t0 = _t.time()
                    rep = await asyncio.to_thread(get_bucket_stats, 60)
                    _cost = _t.time() - _t0
                    print(f"[score-health] bucket_stats done in {_cost:.0f}s")
                    if _cost > 180:
                        print("[score-health] WARN too slow, consider disabling "
                              "SCORE_HEALTH_CHECK")
                    concl = str((rep or {}).get("conclusion") or "")
                    if "负相关" in concl:
                        from app.flash.wechat import notify

                        notify("coach", "评分有效性告警", (
                            "**近 60 天分桶回测：评分与未来收益负相关**"
                            "（高分反而跌得更多）。\n\n"
                            "当前 `defensive` 档把 **质量 0.35**（最高权重）"
                            "给了实测 **-2.42pp** 的维度、把技术面 0.12（最低）"
                            "给了 **+1.93pp** 的维度。\n\n"
                            "可用 `SCORE_WEIGHT_PRESET=neutral_guard` 试跑修正口径"
                            "（默认关闭，需重启后端生效）。\n\n"
                            + concl[:260]), force=True)
                    else:
                        print("[score-health] 本周无负相关，不推")
                except Exception as e2:
                    # 不回滚标记：宁可这周不做，也不能变成重试风暴
                    print(f"[score-health] run failed (no retry this week): {str(e2)[:90]}")
        except Exception as e:
            print(f"[score-health] error: {str(e)[:90]}")
        await asyncio.sleep(600)


_T_SCAN_LAST = {"day": ""}


def _scan_data_ready(day: str) -> bool:
    """当日 K 线是否已回填进 `backtest_prices`（做T 扫描的**唯一输入**）。

    ★★ 2026-11-16（用户："做T 交易台的扫描是最新的了吗？"）：
      扫描窗口 15:40 早于日批回填完成时刻，原实现**不看数据就绪**就开扫，
      `scan_market` 读到的最后一根还是前一交易日收盘 ⇒ 算出的"今日预案"
      其实是旧价位。实测 000878 云南铜业 15:42 写入 `price_ref=13.01`
      （11-13 收盘），而 11-16 真实收盘 12.62，支撑 12.71 早已失效。

    ⇒ 数据没就绪就**不占当日标记**，下个 300s 周期重试；
      这与"扫描失败不重试"是两个概念：数据晚到是正常现象。
    """
    try:
        from app.database import db
        r = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices") or {}
        return str(r.get("d") or "")[:10] == day
    except Exception as e:
        print(f"[t-trade] data-ready check failed: {str(e)[:80]}")
        return False

# ══════════════════════════════════════════════════════════════════════════
#  ★★ 2026-11-16：两个重活的**应急开关**（默认开启，可 env 关闭）
# ══════════════════════════════════════════════════════════════════════════
# 背景（用户："线上怎么接口请求都超时了？"）：
#   `t_trade_scan_loop`（全市场扫描 ~72s）与 `score_health_loop`
#   （2800 条 × K 线回测）都是**重活**，且原实现在失败时会反复重试。
#   虽然已修成"失败不重试"，但仍需要一个**不用改代码就能停掉**的开关：
#
#     T_TRADE_SCAN=0        停盘后全市场扫描（做T 预案停止更新）
#     SCORE_HEALTH_CHECK=0  停评分有效性周检
#
# ⚠️ 只影响这两个重活，**不影响做T 盘中触发**（那个只读内存，很轻）。
_T_SCAN_ENABLED = str(os.environ.get("T_TRADE_SCAN") or "1").strip().lower() \
    not in ("0", "false", "off", "no")
_SCORE_HEALTH_ENABLED = str(os.environ.get("SCORE_HEALTH_CHECK") or "1").strip().lower() \
    not in ("0", "false", "off", "no")


async def t_trade_scan_loop():
    """盘后扫全市场生成做T 预案（15:40 后每天一次）。

    ⚠️ **必须 `to_thread`**：`scan_market` 是同步阻塞（实测 72 秒）——
      直接在协程里跑会把整个调度器（快讯/持仓/教练…）卡死一分多钟。
    ⚠️ 用模块级日期去重而不是 `schedule_state`：`save_plan` 是 upsert 幂等，
      进程重启后重跑一次无害（比引一个状态表简单）。
    """
    while True:
        try:
            now = rules.beijing_now()
            d = now.strftime("%Y-%m-%d")
            t_min = now.hour * 60 + now.minute
            if not _T_SCAN_ENABLED:
                pass                     # 应急关闭（见 `_T_SCAN_ENABLED`）
            elif (now.weekday() < 5 and 940 <= t_min < 1440
                    and _T_SCAN_LAST["day"] != d):
                # ★ 2026-11-16：**先确认 K 线已回填**再占标记。
                #   没有当日数据就开扫 = 用昨天的收盘算"今日预案"（云南铜业事故）。
                #   数据没就绪 ⇒ 不占标记，300s 后自动重试。
                if not _scan_data_ready(d):
                    print(f"[t-trade] scan waiting for K-line data of {d}")
                else:
                    # ⚠️⚠️ 2026-11-16 故障复盘：原实现**成功后才写 `_T_SCAN_LAST`**
                    #   ⇒ 一旦 `scan_market` 抛异常（或超时被中断），标记不更新
                    #   ⇒ **每 300 秒重跑一次 72 秒的扫描**，全天反复打 DB
                    #   ⇒ 数据库连接被打满 ⇒ 所有接口超时。
                    #   修法：**先占位再跑**，成败都算"今天已扫过"，绝不重试。
                    _T_SCAN_LAST["day"] = d
                    try:
                        import time as _t

                        from app import t_trade_exec as TX

                        # ★ 2026-11-16：同上 —— 记录耗时，慢了自己看得见
                        _t0 = _t.time()
                        rep = await asyncio.to_thread(
                            TX.scan_market, d, 120, 200, True)
                        _cost = _t.time() - _t0
                        print(f"[t-trade] scan done in {_cost:.0f}s {rep}")
                        if _cost > 180:
                            print("[t-trade] WARN scan too slow, T_TRADE_SCAN=0 to stop")
                    except Exception as e2:
                        # 不回滚标记：宁可今天没有预案，也不能变成重试风暴
                        print(f"[t-trade] scan failed (no retry today): {str(e2)[:90]}")
        except Exception as e:
            print(f"[t-trade] scan error: {str(e)[:90]}")
        await asyncio.sleep(300)


async def open_confirmation_loop():
    """工作日开盘后，对白名单战法最近一次扫描信号做「买点确认」：
    实时开盘价 vs 参考介入价 vs 止损位 → 低吸/正常/回踩/放弃指引，推送企微。
    幂等：当天只推一次（schedule_state 按日期标记）。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        day_key = now.strftime("%Y%m%d")
        if (rules.is_trading_day(now)
                and OPEN_CONFIRM_WINDOW[0] <= t < OPEN_CONFIRM_WINDOW[1]
                and not store.is_schedule_done("open_confirm", date_str=day_key)):
            print("[scheduler] 触发开盘买点确认")
            try:
                r = await asyncio.to_thread(run_open_confirmation)
                # 无信号也 mark_done（当天不再重试）；有信号推送成功即完成
                if r.get("sent") > 0 or r.get("no_signals"):
                    store.mark_schedule_done("open_confirm", date_str=day_key)
                    status["last_open_confirm"] = rules.beijing_now().isoformat()
                else:
                    print("[scheduler] 开盘买点确认无有效消息，稍后重试")
            except Exception as e:
                print(f"[scheduler] 开盘买点确认失败: {e}")
                _notify_failure("开盘买点确认", str(e))
        await asyncio.sleep(60)


# ── 模拟盘（纸面交易）：9:35 开盘确认 + 盘中/盘后跟踪 ──

async def paper_fill_loop():
    """工作日开盘后确认模拟盘 pending 持仓：实时量价关系 → 成交/放弃（9:35）。
    幂等：当天只跑一次（schedule_state 按日期标记）。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        day_key = now.strftime("%Y%m%d")
        if (rules.is_trading_day(now)
                and OPEN_CONFIRM_WINDOW[0] <= t < OPEN_CONFIRM_WINDOW[1]
                and not store.is_schedule_done("paper_fill", date_str=day_key)):
            print("[scheduler] 触发模拟盘开盘确认")
            try:
                from app.strategies.paper_trading import fill_pending_positions
                r = await asyncio.to_thread(fill_pending_positions)
                store.mark_schedule_done("paper_fill", date_str=day_key)
                status["last_paper_fill"] = rules.beijing_now().isoformat()
                if r.get("filled") or r.get("cancelled") or r.get("no_pending"):
                    _push_paper_summary(r)
            except Exception as e:
                print(f"[scheduler] 模拟盘开盘确认失败: {e}")
                _notify_failure("模拟盘开盘确认", str(e))
        await asyncio.sleep(60)


async def paper_track_loop():
    """模拟盘持仓跟踪：盘中每 5 分钟实时价触发；盘后回填完成后日线兜底一次。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        try:
            from app.strategies.paper_trading import track_positions
            if now.weekday() < 5 and rules.get_china_market_status()["is_open"]:
                await asyncio.to_thread(track_positions, False)
            # ★ 2026-10-11：盘后兜底分支**不能只看星期** —— 节假日（如国庆 10-01/02/05/06/07
            #   都是工作日）会带着"没有当日行情"去结算模拟盘。
            elif rules.is_trading_day(now) and 940 <= t < 1440 \
                    and not store.is_schedule_done("paper_daily_close"):
                await asyncio.to_thread(track_positions, True)
                store.mark_schedule_done("paper_daily_close")
                status["last_paper_track"] = rules.beijing_now().isoformat()
        except Exception as e:
            print(f"[scheduler] 模拟盘跟踪异常: {e}")
        await asyncio.sleep(300)


def _push_paper_summary(r: dict) -> None:
    """模拟盘开盘确认摘要推送企微（重要通知，force=True 不受业务开关限制）。"""
    try:
        from app.flash.wechat import push_markdown_batched
        if r.get("no_pending"):
            body = "- 今日无待确认买入信号（前一日战法扫描未产出高/中置信度信号入池）"
        else:
            body = (f"- 成交 {r.get('filled', 0)} 笔（按开盘价 + 量比验证）\n"
                    f"- 放弃 {r.get('cancelled', 0) + r.get('watched', 0)} 笔（破位/高开/缩量）")
        lines = [f"**模拟盘开盘确认**（{rules.beijing_now().strftime('%m-%d %H:%M')}）",
                 body]
        push_markdown_batched("📋 模拟盘", "\n".join(lines), force=True, category="brief")
    except Exception as e:
        print(f"[scheduler] 模拟盘摘要推送失败: {e}")


async def strategy_scan_loop():
    """工作日盘后自动扫描全部战法并落库 strategy_results（幂等，错过窗口当日可补跑）。
    部分战法失败不阻塞整体（不 mark_done 会导致窗口内全部重扫，浪费资源）——
    只要成功 ≥1 个即视为当日完成；全部失败才告警。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "strategy_scan"
        if (rules.is_trading_day(now)
                and STRATEGY_SCAN_WINDOW[0] <= t < STRATEGY_SCAN_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            print("[scheduler] 触发战法全量扫描")
            try:
                stats = await asyncio.to_thread(scan_all_strategies)
                if stats.get("not_ready"):
                    print(f"[scheduler] 当日K线未就绪（{stats.get('data_date')} < "
                          f"{stats.get('expect_date')}），5 分钟后重试")
                elif stats["scanned"] > 0:
                    store.mark_schedule_done(task_key)
                    status["last_strategy_scan"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 战法扫描完成: {stats}")
                    if stats["failed"]:
                        _notify_failure("战法扫描",
                                        f"{stats['failed']} 个战法扫描失败（成功 {stats['scanned']} 个）")
                elif stats["failed"] == 0:
                    # ★ 2026-09-19：**「零落库（全被跳过）」≠ 成功**。
                    #   原判据 `scanned > 0 or failed == 0` 把它判为成功并 mark_done
                    #   ⇒ 表一行未写、无告警、无推送（2026-09-15~09-18 静默断档 4 天）。
                    #   当天市况不会变 ⇒ **不重试**（避免 5 分钟刷屏），但必须
                    #   mark_done + 显式告警。
                    store.mark_schedule_done(task_key)
                    status["last_strategy_scan"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] ⚠️ 战法扫描零落库（全部被跳过）: {stats}")
                    _notify_failure(
                        "战法扫描",
                        f"全部 {stats.get('skipped', 0)} 个战法被准入跳过、零落库，"
                        f"strategy_results 未更新")
                else:
                    print(f"[scheduler] 战法扫描全部失败: {stats}，稍后重试")
                    _notify_failure("战法扫描", f"全部 {stats['failed']} 个战法扫描失败")
            except Exception as e:
                print(f"[scheduler] 战法扫描失败: {e}")
                _notify_failure("战法扫描", str(e))
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 市场状态每日判定（生产评分动态权重数据源）──
REGIME_CACHE_WINDOW = (940, 1440)   # 北京时间 15:40-23:59（沪深300收盘后，与回测回填同窗口）


async def regime_cache_loop():
    """工作日盘后判定市场状态并缓存/落库，评分接口据此动态切换三维权重。
    依赖 backtest_prices 中当日沪深300数据（回填任务先写入）；数据未就绪则
    不 mark_done，窗口内每 5 分钟重试（回填完成后即成功）。
    ★ 与日批 task_market_regime 双写安全：refresh_regime_cache 同日幂等
      （当日已有判定行即跳过重算），不会破坏 nb 两日确认。"""
    from app.backtest.market_regime import refresh_regime_cache
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now)
                and REGIME_CACHE_WINDOW[0] <= t < REGIME_CACHE_WINDOW[1]
                and not store.is_schedule_done("regime_cache")):
            try:
                cache = await asyncio.to_thread(refresh_regime_cache)
                # ★ 2026-09-16 修复：必须「判定日期 == 今天」才 mark_done。
                #   窗口起点 15:40 早于 backtest_prices 当日回填（16:10+），此时
                #   refresh_regime_cache 会命中「同日幂等跳过」并返回**昨日的 state**
                #   （非空！）→ 原 `cache.get("state")` 判断误以为数据就绪 → mark_done
                #   → 当天 loop 再不重试、当日行只能靠日批 task_market_regime 兜底
                #   （09-11 前日批无此任务 → market_regime_history 大面积缺日）。
                _today = now.strftime("%Y-%m-%d")
                if cache and cache.get("state") and cache.get("date") == _today:
                    store.mark_schedule_done("regime_cache")
                    status["last_regime"] = f"{cache['date']} {cache['state']}"
                    print(f"[scheduler] 市场状态缓存完成: {cache['date']} {cache['state']} "
                          f"权重={cache['weights']}")
                    # ★ 2026-09-27 事件快照落库（v0：只落库供未来实盘复核，不进决策链）。
                    #   放在此处的原因：① 此时行情缓存持有当日收盘快照（宽度可算）；
                    #   ② 与 regime 同日同源，便于后续对照「事件 vs 状态切换时点」。
                    #   异常一律吞掉，绝不阻断 regime 主流程。
                    try:
                        from app.events.signal import record_event_snapshot
                        record_event_snapshot(date=cache["date"])
                    except Exception as _ee:
                        print(f"[scheduler] 事件快照落库失败（忽略）: {_ee}")
                else:
                    print(f"[scheduler] 市场状态未推进到当日"
                          f"（最新 {cache.get('date') if cache else '无'}，今日 {_today}），"
                          f"等 backtest_prices 回填后重试")
            except Exception as e:
                print(f"[scheduler] 市场状态缓存失败: {e}")
                _notify_failure("市场状态缓存", str(e))
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 事件驱动信号（E2 政策脉冲）盘后推送 ──────────────────────────────────────
# ★ 2026-09-27：E2 21 年仅 **60 个独立事件簇**（约每年 3 次），而此前**只在工作台
#   顶栏显示** ⇒ 用户不开页面的那天触发就永远看不到（验证做完却触达不到）。
#   窗口排在 REGIME_CACHE_WINDOW（15:40+）之后 ⇒ 保证 regime 判定与行情缓存已就绪。
#   簇内去重（同一次脉冲只推一次）在 `app/events/alert.py` 内，此处只负责调度与幂等。
EVENT_ALERT_WINDOW = (960, 1440)   # 北京时间 16:00-23:59


async def event_alert_loop():
    """盘后检查 E2 政策脉冲并推企微（同日幂等；同一事件簇只推一次）。"""
    from app.events.alert import run_alert
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now)
                and EVENT_ALERT_WINDOW[0] <= t < EVENT_ALERT_WINDOW[1]
                and not store.is_schedule_done("event_alert")):
            try:
                msg = await asyncio.to_thread(run_alert)
                print(f"[scheduler] {msg}")
                # 「行情缓存不可用」属未就绪 ⇒ 不 mark_done，窗口内继续重试
                if "行情缓存不可用" not in msg:
                    store.mark_schedule_done("event_alert")
                    status["last_event_alert"] = msg[:80]
            except Exception as e:
                print(f"[scheduler] 事件推送失败: {e}")
        await asyncio.sleep(600)   # 每 10 分钟检查一次


# ── 回测预热：盘后自动计算三类策略并写持久缓存，用户访问秒回（冷启动不再 30s+）──
# ★ 原值 (1605, 2359) 是笔误：窗口用的是「当日分钟数」(0-1439)，1605 永远不满足，
#   导致这个循环从未触发过。16:05 对应 965。
BACKTEST_PREHEAT_WINDOW = (965, 1439)   # 北京时间 16:05-23:59

async def backtest_preheat_loop():
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        day_key = now.strftime("%Y%m%d")
        if (rules.is_trading_day(now)
                and BACKTEST_PREHEAT_WINDOW[0] <= t < BACKTEST_PREHEAT_WINDOW[1]
                and not store.is_schedule_done("backtest_preheat", date_str=day_key)):
            print("[scheduler] 触发回测预热（signals/warfare/macro 写持久缓存）")
            try:
                from app.routers.backtest import preheat_all
                await asyncio.to_thread(preheat_all)
                store.mark_schedule_done("backtest_preheat", date_str=day_key)
                status["last_backtest_preheat"] = rules.beijing_now().isoformat()
                print("[scheduler] 回测预热完成")
            except Exception as e:
                print(f"[scheduler] 回测预热失败: {e}")
        await asyncio.sleep(600)  # 每 10 分钟检查一次


# ── 回测报告周度自动生成 + 企微推送 ──
def run_weekly_backtest_report() -> dict:
    """生成完整回测报告（写文件）与精简摘要（企微推送用）。同步函数，线程池执行。"""
    from app.backtest.run import generate_report, save_report, generate_summary
    content = generate_report("all")
    path = save_report(content, tag="weekly")
    summary = generate_summary()
    return {"path": path, "summary": summary}


async def backtest_report_loop():
    """每周五盘后（周六补跑）自动生成全策略回测报告并推送企微摘要。
    周幂等：同一 ISO 周只跑一次（mark_done 用周 key 而非日期，跨周自动失效）。"""
    from app.flash.wechat import push_markdown_batched
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        iso = now.isocalendar()
        week_key = f"W{iso[0]}-{iso[1]:02d}"
        # ★ 2026-10-11：**周语义保留**（周五 16:00 后 / 周六）+ 周五那支叠加交易日判定
        #   —— 周五若逢节假日，应等周六（`weekday()==5` 分支）再出周报，而不是拿没有当日
        #   行情的数据去算"本周"。周度补跑由日批 `weekly_report`（`_weekly_due`）负责。
        in_week_window = ((now.weekday() == 4 and t >= 16 * 60
                           and rules.is_trading_day(now)) or now.weekday() == 5)
        if in_week_window and not store.is_schedule_done("backtest_report", date_str=week_key):
            print(f"[scheduler] 触发周度回测报告生成（{week_key}）")
            try:
                result = await asyncio.to_thread(run_weekly_backtest_report)
                store.mark_schedule_done("backtest_report", date_str=week_key)
                status["last_backtest_report"] = rules.beijing_now().isoformat()
                push_markdown_batched("📊 周度回测报告", result["summary"], category="brief")
                print(f"[scheduler] 周度回测报告完成: {result['path']}")
            except Exception as e:
                print(f"[scheduler] 周度回测报告失败: {e}")
                _notify_failure("周度回测报告", str(e))
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 评分排行快照每日保存（线上：**日批为主 + 本循环为兜底**）──
# ★★ 2026-10-11（用户："score_snapshot_loop 时序"）—— 第三次校准，前两次与本次依据：
#   · ① 原窗口 15:15：当时"数据就绪"的判据是 **DB `indicator_cache`**（Actions 16:40/17:40
#     刷新）⇒ 15:15 早于刷新 ⇒ 权威快照 =「**今日收盘价 + 昨日技术特征**」的混合体
#     （回测/日报/拥挤度因子都读它 ⇒ 静默污染）。
#   · ② 上次修：窗口挪到 18:00-19:00 + "等指标缓存刷到今日"守卫。**方向对、依赖已失效**：
#     2026-09-07 起 `indicator-refresh.yml` 的**定时已停用**（pack 模式下指标读取层优先读
#     **数据包** ⇒ DB 表几乎无消费方）⇒ 实测 `indicator_cache.newest_update=2026-10-07`
#     （**死表**）⇒ 该守卫**恒不通过**：真跑起来只会每天白等到 deadline 再写。
#   · ③ 本次：判据换成 pack 时代唯一真相 **数据包日期**（与日批 `ensure_pack_fresh()` /
#     `pack_source._latest_available_pack_day()` 同源）。后端包 **19:00 开始构建、实测
#     ~20:43 才发布** ⇒ **18:00 窗口仍早于数据就绪**（同一个 bug 的新形式）⇒ 窗口挪到其后。
SCORE_SNAPSHOT_WINDOW = (1350, 1440)      # 北京时间 22:30-24:00（晚于包发布 ~20:43 与日批全程）
SCORE_SNAPSHOT_DEADLINE = 1410            # 23:30：此后包仍未就绪 ⇒ **放弃本轮**（宁可不写，也不写混合快照）
# ★ 本循环在线上其实**不跑**（但仍要修对）：`_heavy()` 在 `RENDER_READ_ONLY=1` 下返回 `[]`
#   ⇒ 线上权威快照由**日批 `task_score_snapshot`** 产出，而日批在 `main()` 被
#   `ensure_pack_fresh()` 卡到包就绪为止（不通过直接 `return 3` 中止）⇒ 那条路径时序安全 ✓。
#   本循环只是"日批没跑成"的兜底 ⇒ 故多一道"**当日已写过就不覆盖**"（两处写入字段结构不同，
#   覆盖会让 BucketStats 分桶失去统计意义 —— 2026-09-13 已踩过一次）。

async def score_snapshot_loop():
    """
    每日盘后主动拉取评分 Top50 并记录快照（ranking_history 表）。
    此前排行记录只在用户访问评分页时被动写入（score_top 的 background_tasks）——
    页面不开当天就没快照、失败也无感知。本任务不依赖页面：主动请求与
    /score/batch/top 同源的 score_top()，失败重试 3 次，仍失败企微提醒。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "score_snapshot"
        if (rules.is_trading_day(now)
                and SCORE_SNAPSHOT_WINDOW[0] <= t < SCORE_SNAPSHOT_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            need = rules.latest_completed_trading_day()
            # ① 当日已有快照（通常是日批产出的权威版本）⇒ 本兜底循环只登记完成、**不覆盖**。
            try:
                from app.database import db as _db
                _c = _db.fetch_one("SELECT COUNT(*) AS n FROM ranking_history "
                                   "WHERE rank_date = %s", (need,)) or {}
                if int(_c.get("n") or 0) > 0:
                    store.mark_schedule_done(task_key)
                    status["last_score_snapshot"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] {need} 快照已存在（日批产出）⇒ 兜底循环跳过，不覆盖")
                    await asyncio.sleep(300)
                    continue
            except Exception as e:
                print(f"[scheduler] 检查当日快照失败({e})，按原计划继续评分快照")
            # ② 等**数据包**就绪（pack 时代唯一真相；DB `indicator_cache` 自 2026-09-07
            #    定时停用后不再更新，拿它当判据会**恒不通过** —— 2026-10-11 改正）。
            #    到 SCORE_SNAPSHOT_DEADLINE 仍不就绪 ⇒ 放弃本轮（不写混合快照）。
            try:
                from datetime import datetime as _dt
                import app.pack_source as _ps
                _got = _ps._parse_pack_date(_ps._pack_date())
                _need_d = _dt.strptime(need, "%Y-%m-%d").date()
                if _got is None or _got < _need_d:
                    if t < SCORE_SNAPSHOT_DEADLINE:
                        print(f"[scheduler] 数据包尚未就绪（包={_got} < 本轮={_need_d}）"
                              f"⇒ 评分快照等待中（最迟 {SCORE_SNAPSHOT_DEADLINE // 60}:"
                              f"{SCORE_SNAPSHOT_DEADLINE % 60:02d} 放弃本轮）")
                        await asyncio.sleep(300)
                        continue
                    print(f"[scheduler] 已过截止时间且包仍为 {_got}（< {_need_d}）"
                          f"⇒ **放弃本轮快照**（宁可不写，也不写「今日价+昨日技术特征」）")
                    await asyncio.sleep(300)
                    continue
            except Exception as e:
                print(f"[scheduler] 读取数据包日期失败({e})，按原计划继续评分快照")
            print("[scheduler] 触发评分排行快照")
            last_err = ""
            for attempt in range(1, 4):   # 最多 3 次，间隔 90s（给行情缓存刷新留时间）
                try:
                    from app.tencent import _cache
                    if not _cache.get("stocks"):
                        # Render 休眠唤醒后内存缓存可能为空：先全量刷新（约 1-2 分钟）
                        print("[scheduler] 行情缓存为空，先刷新全量行情")
                        from app.tencent import refresh_all_stocks
                        await asyncio.to_thread(refresh_all_stocks)
                    from app.routers.scoring import score_top
                    result = await score_top(limit=50)
                    if result.get("data"):
                        # score_top 在调度器上下文 background_tasks=None 不会自动记录，
                        # 这里显式写入 ranking_history（ON CONFLICT 幂等）。
                        # 带维度分 + 快照价：供「胜率回查」与「权重优化分析」复用，无需前端手动保存。
                        from app.scoring.ranking_history import record_daily_ranking
                        from app.tencent import _cache as _t_cache
                        stocks_map = _t_cache.get("stocks", {})
                        stocks = [
                            {"code": r["code"], "name": r["name"],
                             "total_score": r["total_score"], "signal": r["signal"],
                             "rank": i + 1,
                             "dimensions": r.get("dimensions") or {},
                             "price": (stocks_map.get(r["code"]) or {}).get("price") or 0,
                             # ★ 2026-09-13 体检报告发现：日批组装漏 mainforce 字段，
                             #   且本路径 replace_day=True 会把 15:10 前端保存的带标签
                             #   版本覆盖成无标签版本 → 主力标签覆盖率仅 3%（584/600
                             #   为 none），BucketStats 吸筹/出货分桶失去统计意义。
                             #   补齐后与 scoring.py 保存路径口径一致。
                             "mainforce": r.get("mainforce")}
                            for i, r in enumerate(result["data"])
                        ]
                        # 盘后权威快照：清空当天记录再写入，避免盘中 background 记录的残留
                        count = await asyncio.to_thread(
                            record_daily_ranking, stocks, False, True
                        )
                        store.mark_schedule_done(task_key)
                        status["last_score_snapshot"] = rules.beijing_now().isoformat()
                        print(f"[scheduler] 评分快照已保存: {count} 条")
                        # ★ 预热今日 Top50 的 K 线缓存：快照代码（多为中小盘强势股）通常不在
                        #   市值前 500 的缓存池里，不预热则次日精算实时拉腾讯 K 线易触发 WAF 掉榜
                        try:
                            from app.scoring.kline_cache import refresh_kline_cache
                            top_codes = [r["code"] for r in result["data"]]
                            refresh_result = await asyncio.to_thread(
                                refresh_kline_cache, top_codes)
                            print(f"[scheduler] Top50 K线预热完成: {refresh_result}")
                        except Exception as e:
                            print(f"[scheduler] Top50 K线预热失败: {e}")
                        break
                    last_err = f"第{attempt}次返回空（cache_status={result.get('cache_status')}）"
                except Exception as e:
                    last_err = f"第{attempt}次异常: {e}"
                print(f"[scheduler] 评分快照{last_err}，90s 后重试")
                await asyncio.sleep(90)
            else:
                _notify_failure("评分排行快照", last_err or "未知错误")
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 全市场行情收盘快照（盘后/周末免刷新）──
MARKET_SNAPSHOT_WINDOW = (905, 935)   # 北京时间 15:05-15:35（收盘后数据稳定，窗口宽支持补跑）

async def market_snapshot_loop():
    """
    交易日收盘后保存全市场行情快照（方案 A）+ 持久化 _valid_codes（方案 C）。
    A 股数据仅盘中有时效性：盘后/周末/重启后直接从快照恢复内存缓存，
    避免 2-4 分钟全量扫描，/api/market/overview 首页秒开。
    保存前先确保缓存有收盘数据（为空则先增量刷新）。幂等（当日一次）。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "market_snapshot"
        if (rules.is_trading_day(now)
                and MARKET_SNAPSHOT_WINDOW[0] <= t < MARKET_SNAPSHOT_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            print("[scheduler] 触发全市场行情收盘快照")
            try:
                from app.tencent import _cache, refresh_all_stocks, save_market_snapshot
                # 缓存为空（如 Render 休眠唤醒）→ 先增量刷新拿收盘数据（_valid_codes 已在则走增量）
                if not _cache.get("stocks"):
                    await asyncio.to_thread(refresh_all_stocks)
                ok = await asyncio.to_thread(save_market_snapshot)
                if ok:
                    store.mark_schedule_done(task_key)
                    status["last_market_snapshot"] = rules.beijing_now().isoformat()
                else:
                    print("[scheduler] 行情快照保存返回失败，稍后重试")
            except Exception as e:
                print(f"[scheduler] 行情快照保存失败: {e}")
                _notify_failure("行情收盘快照", str(e))
        await asyncio.sleep(300)  # 每 5 分钟检查一次


# ── 盘前全量扫描：重建「有效代码池」（新股盲区修复，2026-10-27）──
# 【问题】`_valid_codes` 只在 `do_full_scan` 时重建，而
#   · 盘中 `stock_cache_refresh_loop` 永远 `force=False`（走增量）
#   · `market_snapshot_loop` 只保存快照、不重建池
#   ⇒ 新上市代码永远进不了池；更糟的是快照把旧 `_valid_codes` 一起持久化，
#   重启后 `restore_market_snapshot()` 又把旧池恢复回来 = **盲区跨重启自我延续**。
# 【修法】交易日盘前跑一次全量（12000 候选 / 150 批 / 2~4 分钟），重建池并落库。
# 【时刻】窗口 08:30-09:00 —— 必须在 09:15 集合竞价前跑完：
#   一旦跨过 09:15，`_price_date_now()` 会从「上一交易日」翻成「今天」，而盘前
#   拿到的其实是昨收 ⇒ 快照的 `data_date` 会被写成今天（本项目最贵的故障类型：
#   数据时刻错）。⇒ 宁可「今天错过、明天再来」，也不让全量跑进竞价窗口。
PREMARKET_FULL_SCAN_WINDOW = (510, 540)          # 08:30-09:00（hour*60+minute）
PREMARKET_FULL_SCAN_KEY = "premarket_full_scan"


async def _premarket_full_scan_once() -> bool:
    """单次判断 + 执行（抽出来便于测试）。返回本轮是否真的跑了全量。"""
    now = rules.beijing_now()
    t = now.hour * 60 + now.minute
    if not (rules.is_trading_day(now)
            and PREMARKET_FULL_SCAN_WINDOW[0] <= t < PREMARKET_FULL_SCAN_WINDOW[1]):
        return False
    if store.is_schedule_done(PREMARKET_FULL_SCAN_KEY):
        return False
    # ★★ 2026-10-27（线上实测 `DEPLOY_READ_ONLY=1`）：本任务已从 `_heavy` 移出（见注册处），
    #   只读模式下**也会启动** ⇒ 必须自带降频，否则每天 150 批全量与「只读省资源」的初衷冲突。
    #   只读 ⇒ **每周一次**（周一盘前；周末无盘中请求，不抢 CPU / 腾讯配额）；非只读 ⇒ 每天一次。
    if READ_ONLY and now.weekday() != 0:
        return False
    from app.tencent import refresh_all_stocks, save_market_snapshot
    try:
        # force=True：跳过 60s 冷却 + 走 `_ALL_CODES` 全量（发现新股/复牌）
        await asyncio.to_thread(refresh_all_stocks, True)
    except Exception as e:
        # 失败不 mark ⇒ 窗口内 5 分钟后再试；`_notify_failure` 当日只推一次
        print(f"[scheduler] 盘前全量扫描失败（窗口内将重试）: {e}")
        _notify_failure("盘前全量扫描（新股池）", str(e))
        return False
    # ★ 落库：否则下次重启又从旧快照恢复旧 `_valid_codes`（盲区复活）
    ok = False
    try:
        ok = await asyncio.to_thread(save_market_snapshot)
    except Exception as e:
        print(f"[scheduler] 盘前全量扫描后快照落库异常: {e}")
    # ★★ 无论落库成败都 mark：全量已经把内存池重建好了（核心目标已达成），
    #   若因落库失败不 mark ⇒ 窗口内每 5 分钟重跑一次 150 批全量 = WAF 风险。
    store.mark_schedule_done(PREMARKET_FULL_SCAN_KEY)
    if not ok:
        print("[scheduler] 盘前全量扫描：池已重建，但快照落库失败"
              "（下次重启可能恢复旧池，下个交易日窗口会再重建）")
    print("[scheduler] 盘前全量扫描完成：有效代码池已重建")
    return True


async def premarket_full_scan_loop():
    """交易日 08:30-09:00 巡检一次（幂等由 `_premarket_full_scan_once` 判定）。"""
    while True:
        try:
            await _premarket_full_scan_once()
        except Exception as e:
            print(f"[scheduler] premarket_full_scan_loop 异常: {e}")
        await asyncio.sleep(300)


# ── 持仓负面消息提醒（消息面阶段 1）──
NEWS_ALERT_INTERVAL = 600    # 盘中每 10 分钟扫一轮持仓新闻分
NEWS_ALERT_THRESHOLD = -4    # 新闻分 ≤ -4（强烈负面）才推送，避免噪音刷屏
_news_alerted = {"date": "", "codes": set()}   # 同一股票同一自然日最多推一次（内存频控）


def _news_alert_markdown(name: str, code: str, score: float, items: list) -> str:
    """拼装负面消息提醒正文（抽出便于干跑验证格式）。"""
    top = "\n".join(f"> - {it['title']}" for it in (items or [])[:3]) or "> - （无情绪倾向条目）"
    return (f"> **{name}({code})** 新闻分 **{score}**（强烈负面）\n"
            f"> **相关快讯：**\n{top}\n\n关键词规则打分仅供参考，不构成买卖建议。")


def _check_holding_news_once():
    """扫描合并持仓的新闻分，强烈负面且当日未提醒过 → 企微推送。
    推送走 push_markdown_batched（force=False），受 WECHAT_BUSINESS_ALERTS 开关控制。
    返回本轮推送条数。
    """
    from app.database import db
    from app.eastmoney_news import get_stock_news
    from app.news_sentiment import score_stock_news
    from app.flash.wechat import push_markdown_batched

    today = rules.beijing_now().strftime("%Y-%m-%d")
    if _news_alerted["date"] != today:      # 跨天清空频控集合
        _news_alerted["date"] = today
        _news_alerted["codes"] = set()

    # ★ 2026-11-15（全项目过时逻辑审查）：**补 user 隔离**。
    #   否则这条"持仓负面新闻告警"会**推别人的股票**（`portfolio_scope` 文件头
    #   明确记录过这个坑与实锤案例）。`portfolio_where` 拿不到主用户时 fail-open
    #   （回退不过滤）⇒ 单人部署行为不变。
    from app.portfolio_scope import portfolio_where as _pf_where

    _pw, _pp = _pf_where()
    rows = db.fetch(f"SELECT DISTINCT code, name FROM user_portfolio {_pw}", _pp)
    alerts = []
    for r in rows or []:
        code = r["code"]
        if code in _news_alerted["codes"]:
            continue
        res = score_stock_news(get_stock_news(code))
        if res["score"] <= NEWS_ALERT_THRESHOLD:
            _news_alerted["codes"].add(code)
            alerts.append((r.get("name") or code, code, res["score"], res["items"]))
    for name, code, score, items in alerts:
        push_markdown_batched(f"🚨 持仓负面消息 {name}", _news_alert_markdown(name, code, score, items), category="risk")
    return len(alerts)


async def news_alert_loop():
    """盘中定期扫描持仓负面消息（同股同日最多推一次，推送受业务开关控制）。"""
    while True:
        market = rules.get_china_market_status()
        if market["is_open"]:
            try:
                n = await asyncio.to_thread(_check_holding_news_once)
                if n:
                    status["last_news_alert"] = rules.beijing_now().isoformat()
            except Exception as e:
                print(f"[scheduler] 持仓新闻提醒异常: {e}")
        await asyncio.sleep(NEWS_ALERT_INTERVAL)


# ── 消息分每日历史快照（阶段 3 回测的数据积累）──
# ★ 晚于评分快照(18:00)：股票池里"当日评分 Top50"直接读 ranking_history，先落库才有
NEWS_HISTORY_WINDOW = (1160, 1260)   # 北京时间 19:20-21:00


def take_news_snapshot_once() -> int:
    """
    给「持仓股 + 评分 Top50」算当日新闻分并落库（news_history）。
    同步函数，由调度器丢线程池执行。逐只调搜索/快讯接口，间隔 0.3s 防限流。
    返回写入条数。
    """
    import time as _time
    from app.database import db
    from app.eastmoney_news import get_stock_news
    from app.news_sentiment import score_stock_news
    from app.news_history import record_news_snapshot

    # 股票池：持仓股 + 当日评分 Top50（直接读 ranking_history，避免重算评分）
    today = rules.beijing_now().strftime("%Y-%m-%d")
    pool = {}
    # ★ 2026-09-17：同舆情告警 —— 快照池此前含所有账号的持仓
    from app.portfolio_scope import portfolio_where as _pf_where2
    _w2, _p2 = _pf_where2()
    for r in db.fetch(f"SELECT DISTINCT code, name FROM user_portfolio {_w2}", _p2) or []:
        pool[r["code"]] = r.get("name") or ""
    for r in db.fetch("""SELECT code, name FROM ranking_history
                         WHERE rank_date = %s ORDER BY rank_pos LIMIT 50""", (today,)) or []:
        pool.setdefault(r["code"], r.get("name") or "")

    rows = []
    for code, name in pool.items():
        try:
            items = get_stock_news(code)
            res = score_stock_news(items)
            rows.append({"code": code, "name": name, "score": res["score"],
                         "level": res["level"], "level_text": res["level_text"],
                         "news_count": len(items)})
        except Exception as e:
            print(f"[scheduler] 消息快照 {code} 计算失败: {e}")
        _time.sleep(0.3)
    return record_news_snapshot(rows)


async def news_history_loop():
    """工作日盘后保存消息分历史快照（幂等，错过窗口当日可补跑）。失败不吵：
    非核心任务（不影响当日功能），仅打印日志，窗口内每 5 分钟自然重试。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "news_history"
        if (rules.is_trading_day(now)
                and NEWS_HISTORY_WINDOW[0] <= t < NEWS_HISTORY_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            print("[scheduler] 触发消息分每日快照")
            try:
                n = await asyncio.to_thread(take_news_snapshot_once)
                if n:
                    store.mark_schedule_done(task_key)
                    status["last_news_history"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 消息分快照已保存: {n} 只")
                else:
                    print("[scheduler] 消息分快照写入 0 条，稍后重试")
            except Exception as e:
                print(f"[scheduler] 消息分快照失败: {e}")
        await asyncio.sleep(300)


# ── 财经日历缓存刷新（低频：每天一次即可）──
# 日历是静态排期数据（下周的非农/CPI 早就排好了），不需要像快讯那样分钟级轮询；
# 每天盘前刷一次足够。缓存为空时 calendar.get_items() 会现场拉一次兜底。
CALENDAR_WINDOW = (420, 480)   # 北京时间 07:00-08:00


async def calendar_loop():
    """每日盘前刷新财经日历缓存（幂等，错过窗口当日可补跑）。

    失败仅打印日志：日历是辅助数据，挂了不影响事件流/复盘，
    且缓存里仍保留着上一次成功拉取的数据。

    ★★ 2026-11-01：**已从 `_heavy` 移出**（见注册处）。原因：
      `calendar.refresh()` 全项目只有这一个调用点，而 `_heavy` 在只读模式下
      返回 `[]` ⇒ 线上日历**从未自动刷新**。实测 `flash_calendar.updated_at`
      停在 10-30 19:24（当天 11-01），且不在 07:00-08:00 窗口内。
      后果是"过期事件不消失、新事件不出现"，工作台 tab③ 与 `/api/flash/calendar`
      都在展示旧排期。
    ⚠️ 成本：每天 1 次 HTTP（金十 14 天日历）。与 `macro_daily_loop` 同类处理。
    ⚠️ 若哪天觉得 egress 有压力，**不要**把它塞回 `_heavy`——那会让日历静默断档；
       正确做法是调 `CALENDAR_WINDOW` 或降频，而不是让它不跑。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "calendar"
        if (CALENDAR_WINDOW[0] <= t < CALENDAR_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            print("[scheduler] 触发财经日历刷新")
            try:
                n = await asyncio.to_thread(calendar.refresh)
                if n:
                    store.mark_schedule_done(task_key)
                    status["last_calendar"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 财经日历已更新: {n} 条")
                else:
                    print("[scheduler] 财经日历返回 0 条，稍后重试")
            except Exception as e:
                print(f"[scheduler] 财经日历刷新失败: {e}")
        await asyncio.sleep(600)


# ── 个股→行业映射表（每月重建一次）──
# 为什么定期重建：新股 IPO 持续新增（A股每年 200-400 只），不刷新它们就一直没有行业
# 归属；个股主业变更也会换分类。
# ★ 数据源已从东财 build_map 切换到 build_map_sina（新浪全市场行业）：
#   东财需 300-500 次请求且实测深市主板漏收录（000 只 165 只）、2026-08-15 封 IP 48h；
#   新浪方案约 60-90 次请求（49 行业 × 翻页）/ 30 秒 / 无东财风控，覆盖 2994 只、
#   Top50 快照命中率 84%（东财仅 40%）。东财细分链（159 行业）暂不做，粒度粗但可用。
INDUSTRY_MAP_DAY = 1                  # 每月 1 号
# 窗口放宽到 03:00-20:00：起点仍是凌晨低峰（优先在低峰跑），但若当时东财主站
# 正被风控封禁（build_map 内有守卫会自动推迟），窗口内每小时重试，解封后当天补跑——
# 否则错过 1 小时窗口就要再等一个月。
INDUSTRY_MAP_WINDOW = (180, 1200)


async def industry_map_loop():
    """每月 1 号凌晨重建个股→行业映射表（幂等，窗口内错过可补跑）。
    失败只打日志：映射表是板块分化因子的可选输入，缺失时因子自动跳过，
    不影响快讯/复盘/信号等主流程。"""
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        month_key = f"M{now.year}-{now.month:02d}"
        if (now.day == INDUSTRY_MAP_DAY
                and INDUSTRY_MAP_WINDOW[0] <= t < INDUSTRY_MAP_WINDOW[1]
                and not store.is_schedule_done("industry_map", date_str=month_key)):
            print("[scheduler] 触发个股→行业映射表重建")
            try:
                from app.sector_industry import build_map_sina
                r = await asyncio.to_thread(build_map_sina, False)
                if r.get("ok"):
                    store.mark_schedule_done("industry_map", date_str=month_key)
                    status["last_industry_map"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 行业映射已重建: {r.get('stocks')} 只 / "
                          f"{r.get('sectors')} 板块 / {r.get('cost_sec')}s")
                else:
                    print(f"[scheduler] 行业映射重建失败: {r.get('error')}")
            except Exception as e:
                print(f"[scheduler] 行业映射重建异常: {e}")
        await asyncio.sleep(3600)


# ── 行业主线/共振日报（每个交易日收盘后分析 + 企微推送）──
# ★ 晚于评分快照(18:00)：compute_mainline 直接读 ranking_history 的当日 Top50，
#   当日无数据会返回 ok=False（不落库也不推送）。原先 16:05 依赖 15:15 的快照。
MAINLINE_WINDOW = (1155, 1260)   # 北京时间 19:15-21:00


async def mainline_loop():
    """每个交易日收盘后：Top50 × 行业映射 → 主线榜 + 风格切换信号 → 企微日报。

    失败只打日志：次日窗口内 store.is_schedule_done 未标记会补跑，
    历史序列滚动窗口自动覆盖，不影响主流程。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (rules.is_trading_day(now)
                and MAINLINE_WINDOW[0] <= t < MAINLINE_WINDOW[1]
                and not store.is_schedule_done("mainline_daily")):
            print("[scheduler] 触发行业主线分析")
            try:
                from app.mainline import compute_mainline, push_mainline_report
                r = await asyncio.to_thread(compute_mainline)
                if r.get("ok"):
                    store.mark_schedule_done("mainline_daily")
                    status["last_mainline"] = rules.beijing_now().isoformat()
                    p = await asyncio.to_thread(push_mainline_report)
                    print(f"[scheduler] 主线分析完成: {r['industries']} 行业 / "
                          f"未知{r['unknown_stocks']} / 推送{p.get('mainlines')}条"
                          f" 切换{p.get('switches')}")
                else:
                    print(f"[scheduler] 主线分析失败: {r.get('error')}")
            except Exception as e:
                print(f"[scheduler] 主线分析异常: {e}")
        await asyncio.sleep(600)


# ── 板块每日快照（收盘后记录，积累板块历史序列）──
SECTOR_SNAPSHOT_WINDOW = (910, 1000)   # 北京时间 15:10-16:40


async def sector_snapshot_loop():
    """每个交易日收盘后记录板块快照（幂等，错过窗口可补跑）。

    只在交易日跑：非交易日板块数据不更新，记进去全是和上一天一样的重复行，
    会污染序列（比如算板块动量时凭空多出几天零变化）。

    失败只打日志：快照是给未来攒数据的，漏一天不影响现有功能。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "sector_snapshot"
        if (rules.is_trading_day(now)
                and SECTOR_SNAPSHOT_WINDOW[0] <= t < SECTOR_SNAPSHOT_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            print("[scheduler] 触发板块每日快照")
            # ★ 2026-09-27：新增 zzshare 板块快照（**独立体系** + **独立幂等键**）。
            #   为什么加：东财 push2 长期不稳（封 IP 24~48h），而 clist 只给当前快照
            #   ⇒ 东财 `sector_daily` 一旦缺日就**永久无法回补**（实测停在 09-23）；
            #   zzshare `plates_rank` 稳定且**支持历史日期** ⇒ 可持续的板块序列
            #   （前端「板块分化」已切到它；两套 taxonomy 不兼容 ⇒ 独立表 plate_daily_zz）。
            #   独立幂等键：东财失败会 10 分钟重试整段，zzshare 只跑一次，避免重复打接口。
            _zz_key = "sector_snapshot_zz"
            if not store.is_schedule_done(_zz_key):
                try:
                    from app.sector_zz import take_snapshot as _take_zz
                    rz = await asyncio.to_thread(_take_zz)
                    if rz.get("written"):
                        store.mark_schedule_done(_zz_key)
                        status["last_sector_snapshot_zz"] = rules.beijing_now().isoformat()
                        print(f"[scheduler] zzshare 板块快照: {rz['written']} 条 {rz.get('kinds')}")
                    else:
                        print(f"[scheduler] zzshare 板块快照未写入（{rz.get('skipped')}），稍后重试")
                except Exception as e:
                    print(f"[scheduler] zzshare 板块快照失败: {e}")
            try:
                from app.sector_industry import take_snapshot
                r = await asyncio.to_thread(take_snapshot)
                if r.get("written"):
                    store.mark_schedule_done(task_key)
                    status["last_sector_snapshot"] = rules.beijing_now().isoformat()
                    print(f"[scheduler] 板块快照已记录: {r['written']} 条 {r.get('kinds')}")
                else:
                    print(f"[scheduler] 板块快照未写入（{r.get('skipped')}），稍后重试")
            except Exception as e:
                print(f"[scheduler] 板块快照失败: {e}")
        await asyncio.sleep(600)


# ── 题材轮动每日快照（收盘后记录，积累轮动序列）──
TOPIC_ROTATION_WINDOW = (915, 1000)   # 北京时间 15:15-16:40


async def topic_rotation_loop():
    """每个交易日收盘后记录题材轮动快照（1/5/20 日三档口径，幂等）。

    ★★ 2026-11-28（用户："zzshare 有个题材轮动的功能，项目需要加入"）：
      为什么必须每天落库 —— `plates_rank_days_new` 是**实时排名接口**，
      不落就没法算"昨天谁在榜、今天谁掉队"，而轮动的全部价值就在这个**变化量**上。
      历史可用 `scripts/backfill_topic_rotation.py` 回补（实测可回溯到 2023 年）。

    ⚠️ 只存 `n_days=1` 是不够的：1=当日涨幅（算次日收益）、5=排名主口径、
      20=加速度基准（5日 vs 20日日均）。三档缺一，页面上的"启动/主升/高位/退潮"
      判定就会大面积失效（缺 20 档时 accel 为 None，`stage()` 会跳过判定）。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        task_key = "topic_rotation_daily"
        if (rules.is_trading_day(now)
                and TOPIC_ROTATION_WINDOW[0] <= t < TOPIC_ROTATION_WINDOW[1]
                and not store.is_schedule_done(task_key)):
            day = now.strftime("%Y-%m-%d")
            try:
                from app.topic_rotation import save as _save_rotation, save_lib as _save_lib
                r = await asyncio.to_thread(_save_rotation, day)
                if r.get("written"):
                    store.mark_schedule_done(task_key)
                    status["last_topic_rotation"] = now.isoformat()
                    print(f"[scheduler] 题材轮动快照: {r['written']} 条 {r.get('kinds')}")
                else:
                    print("[scheduler] 题材轮动快照未写入，窗口内稍后重试")
                # ★ 2026-11-28：顺带落"细分题材库"快照（源端无历史接口 ⇒ 只能逐日攒）。
                #   幂等键独立（`topic_lib_daily`），轮动失败不影响它。
                if not store.is_schedule_done("topic_lib_daily"):
                    rl = await asyncio.to_thread(_save_lib, day)
                    if rl.get("written"):
                        store.mark_schedule_done("topic_lib_daily")
                        status["last_topic_lib"] = now.isoformat()
                        print(f"[scheduler] 细分题材库快照: {rl['written']} 条 ({rl.get('date')})")
                    else:
                        print(f"[scheduler] 细分题材库快照未写入: {rl.get('error')}")
            except Exception as e:
                print(f"[scheduler] 题材轮动快照失败: {e}")
        await asyncio.sleep(600)


# ── 题材候选池预热（★★ 2026-11-30）──
#   【为什么需要预热】`rotation_candidates.candidates()` 首次要为每个入选题材
#     调一次 zzshare 名单（实测 6 个题材共 **24.8s**）⇒ 前端直接请求会超时。
#     它自己带 5 分钟缓存，但"谁先来谁付这 25 秒"。
#   ⇒ 交易时段后台预热，用户打开时基本都命中缓存。
#   【★★★ 2026-12-11（用户："每 10 分钟一轮会不会错过最佳上车时机？"）】
#     实测耗时：**缓存命中 0ms / 强制重算 5.9s**（名单有 1 天进程缓存，
#     25s 那种是冷启动才有的）⇒ 10 分钟周期**没有必要那么长**，改为 5 分钟
#     （与 `rotation_candidates._CACHE_TTL=300` 对齐 ⇒ 每轮都是新数据）。
#   ⚠️ 但**缩短周期并不能解决"上车时机"** —— 回测口径是**次日买入**，
#     盘中推送只是预告；实测高置信候选选中时当日已涨中位 +5.99%，
#     而"已拉起(≥5%)"组 T+3 反而更好（+6.83% vs 低位 +0.57%，n 小）。
#   【成本】每 5 分钟一次重算 5.9s（≈2% CPU）+ 稳态零外呼。
#   ⚠️ 只读计算、不写库 ⇒ 不挂 `_heavy`（只读模式也该预热，否则页面永远慢）。
ROTATION_CAND_WARM_SEC = 300


async def rotation_candidates_loop():
    """交易时段每 10 分钟预热题材候选池（缓存命中后接口 ~0ms）。"""
    last = 0.0
    while True:
        try:
            now = rules.beijing_now()
            if rules.is_trading_day(now) and _trading_session_now():
                if time.time() - last >= ROTATION_CAND_WARM_SEC:
                    from app.rotation_candidates import (candidates as _cand,
                                                         crowded_codes as _crowded,
                                                         push_high_conf as _push_hc)
                    r = await asyncio.to_thread(_cand, None, 17, 6, 4, 20, True)
                    # ★ 2026-11-30：顺带预热「高位拥挤」名单（决策卡持仓扫描要用，
                    #   未预热时首次要 8 个 crowded 题材 × 名单外呼 ≈ 21s）
                    rc = await asyncio.to_thread(_crowded, None, 17, True)
                    # ★★★ 2026-12-10（用户："符合并集推企微通知"）：
                    #   高置信候选（emerging 或 主力吸筹）推企微 —— 每票每日至多一次
                    #   （幂等靠 rotation_conf_hit 表，进程重启不会重推）。
                    #   ⚠️ 复用上面刚算好的 `r`，零额外计算；失败不影响预热。
                    try:
                        pr = await asyncio.to_thread(_push_hc, r)
                        if pr.get("pushed"):
                            print(f"[scheduler] 高置信候选已推企微: "
                                  f"{pr.get('pushed')} 只 {pr.get('names')}")
                        elif pr.get("note"):
                            print(f"[scheduler] 高置信候选: {pr.get('note')}")
                        elif pr.get("error"):
                            print(f"[scheduler] 高置信候选推送失败: {pr.get('error')[:70]}")
                    except Exception as e:
                        print(f"[scheduler] high-conf push failed: {str(e)[:80]}")
                    last = time.time()
                    if r and r.get("ok"):
                        status["last_rotation_candidates"] = now.isoformat()
                        print(f"[scheduler] 题材候选预热: "
                              f"{len(r.get('candidates') or [])} 只 "
                              f"({len(r.get('plates') or [])} 个题材) | "
                              f"高位拥挤 risk={(rc or {}).get('risk')} "
                              f"codes={(rc or {}).get('n_codes')}")
                    else:
                        print(f"[scheduler] 题材候选预热无结果: {(r or {}).get('error')}")
        except Exception as e:
            print(f"[scheduler] rotation candidates warm failed: {e}")   # ASCII（铁律⑥）
        await asyncio.sleep(60)


# ── 固定时点结论（★★ 2026-11-30，用户："哪些流程固定，直接固定时间触发即可"）──
#   08:35 盘前定调 / 11:35 午盘复核 / 14:45 尾盘决断。
#   为什么是这三个点：
#     08:35 —— 盘前数据齐（隔夜外盘 + 昨日日批）而集合竞价（09:15）还没开始，
#              这是**唯一还能改计划**的时刻；
#     11:35 —— 早盘走完，午休 90 分钟是第二个可决策窗口
#              （11-27 的教训：午休没有预案，13:00 开盘只能干看着）；
#     14:45 —— 距收盘 15 分钟，决定留不留隔夜的最后时点
#              （`t_trade` 的 14:50 强平在它**之后**，顺序不能反）。
#   ⚠️ 只读 + 推送，不写业务表 ⇒ 不挂 `_heavy`（只读模式也该有结论）。
_VERDICT_SLOTS_TS = (((8, 35), "premarket"), ((11, 35), "midday"), ((14, 45), "close"))
VERDICT_TOLERANCE_MIN = 12       # 错过时点 12 分钟内仍补跑（进程重启/卡顿）


def _push_verdict(text: str) -> bool:
    """推企微（复用 `wechat.notify` 分类通道；brief = 简报类）。"""
    if not text:
        return False
    try:
        from app.flash.wechat import notify
        return bool(notify("brief", "今日结论", text))
    except Exception as e:
        print(f"[scheduler] verdict push failed: {e}")       # ASCII（铁律⑥）
        return False


async def verdict_loop():
    """固定时点合成决策卡结论并推送（08:35 / 11:35 / 14:45，幂等）。"""
    while True:
        try:
            now = rules.beijing_now()
            if rules.is_trading_day(now):
                hm = now.hour * 60 + now.minute
                for (h, m), slot in _VERDICT_SLOTS_TS:
                    tgt = h * 60 + m
                    if not (tgt <= hm < tgt + VERDICT_TOLERANCE_MIN):
                        continue
                    task_key = "verdict_" + slot
                    if store.is_schedule_done(task_key):
                        continue
                    from app.trader_brief import build_decision_card, verdict_text
                    # refresh=True：固定时点必须吃**当下**数据，不能命中 3 分钟缓存
                    card = await asyncio.to_thread(build_decision_card, True)
                    text = verdict_text(card, slot)
                    ok = await asyncio.to_thread(_push_verdict, text)
                    store.mark_schedule_done(task_key)
                    status["last_verdict_" + slot] = now.isoformat()
                    print(f"[scheduler] 结论推送 {slot}: pushed={ok} "
                          f"stance={(card.get('stance') or {}).get('level')}")
        except Exception as e:
            print(f"[scheduler] verdict loop failed: {e}")    # ASCII（铁律⑥）
        await asyncio.sleep(60)


# ── 财务数据更新（每天凌晨检查，新报告期出现才拉取）──
FINANCE_WINDOW = (200, 260)   # 北京时间 03:20-04:20


async def finance_loop():
    """
    财务数据季度更新：每天检查一次"接口最新报告期"（1 次请求，秒回），
    库里没有该报告期才拉取（约 14 秒/期）。幂等 key = 报告期本身，
    同一期绝不重复拉；错过凌晨窗口当日任意时刻开机也会补。

    财报披露节奏：一季报4月底 / 中报8月底 / 三季报10月底 / 年报次年4月底，
    披露是渐进的（个股会延期），所以"每天检查"比"固定季度跑"更可靠。
    """
    while True:
        now = rules.beijing_now()
        t = now.hour * 60 + now.minute
        if (FINANCE_WINDOW[0] <= t < FINANCE_WINDOW[1]
                and not store.is_schedule_done("finance_probe")):
            store.mark_schedule_done("finance_probe")   # 每天只探测一次
            try:
                from app.finance import latest_report_date, has_report, refresh
                latest = await asyncio.to_thread(latest_report_date)
                if not latest:
                    print("[scheduler] 财务数据：无法探测最新报告期，明天再试")
                elif store.is_schedule_done("finance_refresh", date_str=latest):
                    print(f"[scheduler] 财务数据已是最新（{latest}）")
                elif has_report(latest):
                    # 库里已有（如手动跑过脚本）但没标记 → 补标记即可
                    store.mark_schedule_done("finance_refresh", date_str=latest)
                    print(f"[scheduler] 财务数据 {latest} 已在库，补标记")
                else:
                    print(f"[scheduler] 发现新报告期 {latest}，拉取财务数据")
                    r = await asyncio.to_thread(refresh, 2)
                    if r.get("ok"):
                        store.mark_schedule_done("finance_refresh", date_str=latest)
                        status["last_finance_refresh"] = rules.beijing_now().isoformat()
                        print(f"[scheduler] 财务数据已更新: {r.get('written')} 条 "
                              f"({r.get('cost_sec')}s)")
                    else:
                        print(f"[scheduler] 财务刷新失败: {r.get('error')}")
            except Exception as e:
                print(f"[scheduler] 财务数据检查异常: {e}")
        await asyncio.sleep(600)


# ── 日历前瞻（盘前窗口推一次；仅核心事件才推，见 flash/calendar_ahead.py）──
CALENDAR_AHEAD_WINDOW = (850, 930)      # 北京时间 08:50~09:30（开盘前）


async def calendar_ahead_loop():
    """盘前「财经日历前瞻」：未来 3 天核心事件（PCE/CPI/非农/FOMC…）主动推企微。

    ★ 为什么需要（2026-09-29）：既有 `contradictions.scan_today_calendar_focus` 只扫
      **当天**、且只进矛盾扫描（不推送）⇒ 用户必须当天自己去翻日历页；而真实需求是
      "**提前 1~3 天知道哪天是数据敏感期**"（用户上轮亲自点名 9/30 PCE、10/2 非农）。
    ★ 窗口 08:50~09:30；**失败不标记**（窗口内下轮重试，与 review_loop 同款语义）。
    ★ 推送有门槛：仅"5星 / 核心指标词"才推（4星非讲话类只进结构化输出），
      且同事件只推一次（`calendar_alert_log` 去重）⇒ 不会刷屏。
    """
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (CALENDAR_AHEAD_WINDOW[0] <= t < CALENDAR_AHEAD_WINDOW[1]
                    and rules.is_trading_day(now)
                    and not store.is_schedule_done("calendar_ahead")):
                from app.flash.calendar_ahead import run_alert
                msg = await asyncio.to_thread(run_alert)
                print(f"[scheduler] {msg}")
                store.mark_schedule_done("calendar_ahead")
        except Exception as e:
            print(f"[scheduler] 日历前瞻失败（窗口内下轮重试）: {e}")     # ASCII（铁律⑥）
        await asyncio.sleep(600)


# ── 数据公布播报（2026-11-01 新增；逻辑见 calendar_ahead.run_publish_alert）──
# 【覆盖范围：**全天宏观，不限中国**】
#   首版只做 09:25~11:30 的中国数据，理由是"美国 20:30 后公布、A 股已收盘、
#   当天无法操作"。用户指出："应该不限于中国，宏观环境不止中国" —— 这个批评是对的：
#   把"能不能立刻下单"当成了"要不要知道"，而宏观环境影响的是**次日开盘与持仓判断**。
#   实测时刻分布：中国 09:30/09:45；欧日 14:30~18:00；美国 20:30~23:00。
#   ⇒ 窗口 09:25~23:30 全开；23:30~07:00 免打扰（该时段数据由次日盘前兜底）。
CAL_PUBLISH_TICK = 300      # 每 5 分钟一跳（金十公布后本身有 1~5 分钟延迟）


async def calendar_publish_loop():
    """实时播报「刚公布的关键数据 + 超预期判断」（不限国家）。

    ★ 双重闸门，把外部请求压到最低：
      ① `in_publish_window()`：工作日 09:25~23:30；
      ② `has_due_event()`：今日确有核心数据、且**计划时刻已过但未超 20 分钟**
         ⇒ 只在真可能出新值的时刻附近刷新金十，其余时间零请求。
    ★ 失败仅打印（与 `calendar_ahead_loop` 同款：下一跳自然重试，不标记 done）。
    """
    while True:
        try:
            from app.flash import calendar_ahead
            if calendar_ahead.in_publish_window() and calendar_ahead.has_due_event():
                await asyncio.to_thread(calendar.refresh)      # 拿最新 actual
                msg = await asyncio.to_thread(calendar_ahead.run_publish_alert)
                print(f"[scheduler] {msg}")
        except Exception as e:
            print(f"[scheduler] 数据公布播报失败: {e}")        # ASCII（铁律⑥）
        await asyncio.sleep(CAL_PUBLISH_TICK)


# ── 两市成交额日额落库（收盘后一次；次日供"环比昨日"做精确基准）──
# ★★ 2026-11-01 **修正笔误**：原为 `(1555, 1800)`——把"15:55"直接拼成 1555、
#   "18:00"拼成 1800，忘了换算成分钟。而下面判定用的是
#   `t = now.hour * 60 + now.minute`，取值范围 **0~1439** ⇒ `1555 <= t` 永不成立
#   ⇒ `save_daily()` 从未执行过，两市成交额日额从不落库，且**全程无任何报错**。
#   正确值：15*60+55=955，18*60+0=1080。
#   ⚠️ 这类笔误在本文件是**第二次**（`BACKTEST_PREHEAT_WINDOW` 原 `(1605,2359)`，
#     见其上方注释）⇒ 已加 `_validate_windows()` 在 `start()` 里机器自检，防复发。
AMOUNT_SAVE_WINDOW = (955, 1080)        # 北京时间 15:55~18:00（收盘定稿后）

# ★★ 2026-11-01（「早盘复盘」标签页）：11:30 早盘定稿快照窗口。
#   11*60+30=690，11*60+40=700（容错 10 分钟：错过 11:30 整点也能补）。
#   【为什么必须定稿】上午收盘后 `date` 主键那一行会被收盘数据覆盖 ⇒ 15:00 后再看
#     「早盘」就只剩收盘值了，而两者含义完全不同（例：上午 +0.4% 收盘 -1.2%）。
#   ★ 窗口必须落在 11:30-13:00 内：13:00 后行情已是下午的，再截就不是"早盘"。
AM_SNAPSHOT_WINDOW = (690, 700)

# ★★ 2026-12-20：09:25 竞价定稿后落「竞价 + 盘前预判」快照（`market.snapshot_auction`）。
#   9*60+26=566，9*60+30=570：竞价写入窗口是 [9:15, 9:30) 的尾段 —— 09:26 起给行情缓存
#   （09:15 起 2 分钟一轮）留一分钟把定稿后的开盘价刷进来；09:30 起成交额混入连续竞价，不再是竞价。
#   【为什么不能靠现有机制】09:10 的 `_snapshot_emotion("premarket")` 被 `_price_date()` 守卫
#   拦下（9:15 前是昨日回放）⇒ 等于空转；此前只有"有人开着页面"才落库（生产 55 行里 12-11 竞价为空、
#   12-16 首次访问 09:38）。窗口 / 时刻诚实 / 数据校验都在 `snapshot_auction` 里。
AUCTION_SNAPSHOT_WINDOW = (566, 570)


def _validate_windows() -> list:
    """自检所有 `*_WINDOW` 常量：必须满足 `0 <= start < end <= 1440`。

    ★★ 为什么必须有（2026-11-01）：
      `AMOUNT_SAVE_WINDOW` 曾被写成 `(1555, 1800)`，而判定值是 `hour*60+minute`
      最大 1439 ⇒ 条件永不成立、功能 100% 失效、**且不报任何错**。
      同类型的错在本文件已出现两次，人眼 review 拦不住 ⇒ 必须机器查。

    返回 `[(名称, 原值, 原因), ...]`，空列表表示全部正常。
    """
    bad = []
    for _name, _val in list(globals().items()):
        if not _name.endswith("_WINDOW") or not isinstance(_val, tuple) or len(_val) != 2:
            continue
        try:
            _s, _e = int(_val[0]), int(_val[1])
        except (TypeError, ValueError):
            bad.append((_name, _val, "元素非整数"))
            continue
        if not (0 <= _s < _e <= 1440):
            bad.append((_name, _val,
                        f"越界（要求 0<=start<end<=1440，实际 start={_s} end={_e}）"))
    return bad


async def amount_save_loop():
    """收盘落库「两市全天成交额」（`market_amount.save_daily`，2026-09-29）。

    ★ 为什么必须落库：腾讯分时接口**只有当日**（无历史）⇒ 不落库 = 明天永远只能靠曲线
      "估算"昨日；且经口径仲裁（zzshare 日线 16,691 亿 / 腾讯分时 17,028 亿）确认
      `market_tail_snapshot.amount` 口径存疑不可用 ⇒ 自建落库是唯一可靠路径。
    ★ 失败不标记（窗口内重试）；仅交易日执行。
    """
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (AMOUNT_SAVE_WINDOW[0] <= t < AMOUNT_SAVE_WINDOW[1]
                    and rules.is_trading_day(now)
                    and not store.is_schedule_done("amount_daily")):
                from app import market_amount
                r = await asyncio.to_thread(market_amount.save_daily)
                if r.get("ok"):
                    print(f"[scheduler] 成交额落库完成: {r.get('date')} "
                          f"{r.get('amount_yi')} 亿（{r.get('points_n')} 点）")
                    store.mark_schedule_done("amount_daily")
                else:
                    print(f"[scheduler] 成交额落库失败（窗口内重试）: {r.get('error')}")
        except Exception as e:
            print(f"[scheduler] 成交额落库异常: {e}")        # ASCII（铁律⑥）
        await asyncio.sleep(600)


async def am_snapshot_loop():
    """11:30 落「早盘定稿」快照（`market.routers.snapshot_am`，2026-11-01）。

    ★ 为什么不能靠 `market_emotion()` 自己写：那个函数只在**首次算出**时记预判、
      收盘后补 `close_*`，**没有"11:30 那一刻"这个语义** ⇒ 早盘复盘页拿不到上午定稿。
    ★ 幂等：`snapshot_am` 内部按 `am_as_of` 判重；成功后 `mark_schedule_done` 防重跑。
    ★ 失败不标记（窗口内重试，间隔 3 分钟，最多约 3 次）。
    """
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (AM_SNAPSHOT_WINDOW[0] <= t < AM_SNAPSHOT_WINDOW[1]
                    and rules.is_trading_day(now)
                    and not store.is_schedule_done("am_snapshot")):
                from app.routers import market as _mk
                r = await asyncio.to_thread(_mk.snapshot_am)
                if r.get("ok"):
                    status["last_am_snapshot"] = rules.beijing_now().isoformat()
                    if not r.get("skipped"):
                        print(f"[scheduler] 早盘定稿已落库: {r.get('date')} "
                              f"as_of={r.get('as_of')} 半日成交额={r.get('amount_yi')} 亿")
                    store.mark_schedule_done("am_snapshot")
                else:
                    print(f"[scheduler] 早盘定稿失败（窗口内重试）: {r.get('error')}")
        except Exception as e:
            print(f"[scheduler] 早盘定稿异常: {e}")           # ASCII（铁律⑥）
        await asyncio.sleep(180)


async def auction_snapshot_loop():
    """09:26~09:29 落「竞价定稿 + 盘前预判」（`market.snapshot_auction`，2026-12-20）。

    ★ 为什么单独一个循环：这两个字段是 P3「盘前预判 vs 实际走势」对账和 B1 竞价样本的数据来源，
      此前只靠页面轮询顺带落库 —— 用户没在看盘的日子就缺（见 `AUCTION_SNAPSHOT_WINDOW` 注释）。
    ★ 幂等：`snapshot_auction` 内部按当日 `auction_as_of + verdict` 判重；
      成功后 `mark_schedule_done` 防重跑。
    ★ 失败不标记（窗口内每分钟重试，最多 4 次）；9:30 后不再补 —— 错过就是诚实的缺失，
      不拿开盘后的读数冒充"竞价 / 预判"。
    ★ 非 `_heavy`：只读落库、一天一次，线上必须跑（与 `am_snapshot_loop` 同款；生产
      `schedule_state.am_snapshot` 每交易日都有标记，证明这类循环在只读模式下是活的）。
    """
    while True:
        try:
            now = rules.beijing_now()
            t = now.hour * 60 + now.minute
            if (AUCTION_SNAPSHOT_WINDOW[0] <= t < AUCTION_SNAPSHOT_WINDOW[1]
                    and rules.is_trading_day(now)
                    and not store.is_schedule_done("auction_snapshot")):
                from app.routers import market as _mk
                r = await asyncio.to_thread(_mk.snapshot_auction)
                if r.get("ok"):
                    status["last_auction_snapshot"] = rules.beijing_now().isoformat()
                    if not r.get("skipped"):
                        print(f"[scheduler] 竞价快照已落库: {r.get('date')} "
                              f"竞价={r.get('auction_as_of')} 预判={r.get('as_of')} "
                              f"{r.get('up')}涨/{r.get('down')}跌 {r.get('verdict')}")
                    store.mark_schedule_done("auction_snapshot")
                else:
                    print(f"[scheduler] 竞价快照未落（窗口内每分钟重试）: {r.get('error')}")
        except Exception as e:
            print(f"[scheduler] 竞价快照异常: {e}")               # ASCII（铁律⑥）
        await asyncio.sleep(60)


# ── 节假日表跨年告警（2026-12-20）──
#   距年末 ≤45 天仍没录入次年假期 ⇒ 企微推一次；真跨年了还缺 ⇒ 再推一次
#   （判定 `rules.calendar_coverage`，去重落 schedule_state，见 `flash/calendar_guard.py`）。
#   纯本地计算 + 一条小表读，零外部请求（除那一年一两条推送）⇒ 不挂 _heavy，只读模式也跑。
#   日批另有同名兜底任务（两条通道共用去重键，不会重复推）。
CALENDAR_COVERAGE_TICK = 6 * 3600          # 6 小时一轮


async def calendar_coverage_loop():
    await asyncio.sleep(90)                # 让开启动期（首屏请求 / regime 恢复都在抢 DB）
    while True:
        try:
            from app.flash import calendar_guard
            r = await asyncio.to_thread(calendar_guard.check)
            if not r.get("ok"):
                print(f"[scheduler] ★★ 节假日表覆盖告警 missing={r.get('missing')}"
                      f"（HOLIDAYS 只到 {r.get('through')} 年，距年末 "
                      f"{r.get('days_to_year_end')} 天）：{r.get('msg')}")
        except Exception as e:
            print(f"[scheduler] 节假日表自检异常: {e}")          # ASCII（铁律⑥）
        await asyncio.sleep(CALENDAR_COVERAGE_TICK)


async def start():
    """启动全部调度循环（由 main.py 的 lifespan 调用，返回任务句柄便于关闭时取消）。"""
    status["running"] = True
    status["started_at"] = rules.beijing_now().isoformat()
    # ★★ 2026-11-01：窗口常量自检。窗口写错 = 功能静默失效（不报错、不触发），
    #   是本项目已踩过两次的坑（`AMOUNT_SAVE_WINDOW` / `BACKTEST_PREHEAT_WINDOW`）。
    #   ⚠️ 只**告警**不阻断启动——一个窗口写错不该让整个调度停摆；
    #     但必须让它在启动日志里显眼，而不是等几天后才发现数据没落库。
    _bad = _validate_windows()
    if _bad:
        for _n, _v, _why in _bad:
            print(f"[scheduler] ★★ 窗口常量错误 {_n}={_v} —— {_why}"
                  f"（该循环将永不触发或触发范围错误）")
    else:
        print("[scheduler] 窗口常量自检通过")
    # ★ 重启恢复市场状态缓存：regime 是进程内存，schedule_done 幂等标记会让
    #   「当日已判定」重启后不再重算 → 评分回退静态默认权重，与快照差数分。
    #   启动即从 market_regime_history 恢复最近一次判定（评分的单一事实来源）。
    #
    # ★★ 2026-11-01：改为 `asyncio.to_thread` —— 原先在 `async def start()` 里
    #   **同步**调用，而它内部要读远程库（实测 3~7 秒：建表 2.4s + 查询 0.64s
    #   + 冷连接 2.8s）⇒ **整个事件循环被卡住**，期间所有 HTTP 请求（含
    #   `/api/score/weights`）一起排队，用户看到的就是"首次打开很慢"。
    #   放线程池后：启动不再阻塞请求；regime 未就绪的那几秒里，
    #   `/score/weights` 自己会再恢复一次（幂等，`_REGIME_CACHE` 覆盖写）。
    try:
        from app.backtest.market_regime import restore_regime_cache_from_db
        _rc = await asyncio.to_thread(restore_regime_cache_from_db)
        if _rc and _rc.get("state"):
            print(f"[scheduler] 重启恢复市场状态: {_rc['date']} {_rc['state']} "
                  f"权重={_rc['weights']}")
    except Exception as e:
        print(f"[scheduler] 恢复市场状态缓存失败: {e}")
    # ★★ 2026-10-11（用户："继续" = 清扫 ②）：本文件所有**交易日相关**的循环守卫，已由
    #   `now.weekday() < 5` 换成 `rules.is_trading_day(now)`（口径唯一、含全年 HOLIDAYS）。
    #   为什么必须换：A 股节假日里**有工作日** —— 2026 中秋 **09-25 是周五**、
    #   国庆 **10-01/02/05/06/07 全是工作日** ⇒ `weekday()` 会把休市日当交易日；
    #   而这些 loop 在 Render 上**真的会跑** ⇒ 写出「键 = 假日、正文 = 上一交易日」的
    #   **错位行**（本轮实测清了 **36 个假日键**，见 `scripts/cleanup_holiday_keys.py`；
    #   并已加日批兜底闸 `data_hygiene` 自愈 ⇒ 即使漏一处也不会积累）。
    #   ★ **刻意保留 `weekday()` 的三类（后人别误改）**：
    #     ① 已有假日感知门：`trade_plan_trigger_loop` / `paper_track_loop`(盘中分支)
    #        另带 `get_china_market_status()["is_open"]`（该值本身已含 HOLIDAYS）；
    #     ② **周语义**（不是交易日语义）：`zz_finance_sync_loop`（周一）、
    #        `backtest_report_loop`（周五 16:00 后 / 周六）—— 均已**叠加** `is_trading_day`，
    #        但星期本身仍要保留；
    #     ③ `_latest_trading_day()`（本文件内的辅助函数）**自身就是节假日实现**（含 HOLIDAYS）。
    #     另：`kline_cache_refresh_loop` / `indicator_cache_refresh_loop` 原先用**局部变量**
    #        `weekday = now.weekday()` 承载判定 ⇒ 已一并统一（前者 `_heavy` 且 pack 模式下早退；
    #        后者是 light = **线上真跑** ⇒ 必须改）。
    # ★ 只读模式下的重任务包装：RENDER_READ_ONLY=1 时返回空列表（不启动）
    def _heavy(loop_fn):
        return [] if READ_ONLY else [asyncio.create_task(loop_fn())]

    # ★ 交易员教练（Coach W1，2026-09-13）：延迟导入（COACH_ENABLED=off 时可不加载）
    from app.coach.monitor import coach_loop

    # ★★ 2026-11-08 **生产启动崩溃修复**：`d343cf54`（ETF 榜·方案 B）在下方
    #   `asyncio.create_task(etf_quote_loop())` 里用了这个名字，但**没有导入** ⇒
    #   `NameError: name 'etf_quote_loop' is not defined` ⇒ lifespan 抛异常 ⇒
    #   uvicorn `Application startup failed. Exiting.` ⇒ 进程退出、8000 端口无人监听、
    #   健康检查 40s 超时。**整个服务起不来**。
    #   ⚠️ 为什么 CI 没拦住：`ci.yml` 只有 `python -c "import app.main"`，
    #   而本函数是在 **lifespan/startup** 里调用的，**import 不会执行它**。
    #   ⇒ 已在 CI 增加 pyflakes F821（未定义名）+ `smoke_scheduler_imports.py`
    #     （静态验证全部延迟导入可解析）；两者都不需要真跑 lifespan，见 ci.yml。
    #   延迟导入的理由同 `coach_loop`：只读模式下本循环仍会启动，但模块本身很轻。
    from app.etf_board import etf_quote_loop

    # ★ 2026-11-10：日终观察器告警（关键位破位 + 事件落点新主题）。
    #   延迟导入理由同上：零外部请求、模块很轻，但不必在 import 阶段加载。
    from app.watch_alert import watch_alert_loop

    # 以下 9 个是「API 服务必需 / 交互相关 / 极轻量」→ 只读模式下仍保留
    #   flash(快讯) track(持仓) health(健康检查) paper_*(模拟盘) open_confirmation
    #   news_alert(持仓负面消息) regime(评分权重，每日一次很轻)
    #   stock_cache(行情缓存，可用 STOCK_CACHE_INTERVAL 调频降载)
    tasks = [asyncio.create_task(flash_loop()),
             asyncio.create_task(track_loop()),
             # ★ A4 交易计划触发提醒（盘中 60s，内部自门控交易时段）
             asyncio.create_task(trade_plan_trigger_loop()),
             # ★★ 2026-11-15 做T：盘中 60s 触发/平仓（只盯自选+持仓，零额外请求）
             asyncio.create_task(t_trade_loop()),
             # ★★ 2026-11-15 做T：盘后 15:40 扫全市场生成次日预案（to_thread，72s 不阻塞）
             asyncio.create_task(t_trade_scan_loop()),
             # ★★ 2026-11-15：评分有效性周检（分数与未来收益负相关时主动告警）
             asyncio.create_task(score_health_loop()),
             asyncio.create_task(health_loop()),
             asyncio.create_task(news_alert_loop()),
             asyncio.create_task(regime_cache_loop()),
             # ★ 2026-09-29：盘前日历前瞻（未来 3 天核心事件 PCE/CPI/非农/FOMC 主动提醒）
             #   —— 通知类、极轻量（读已落库日历 + 一条企微）⇒ 只读模式保留。
             asyncio.create_task(calendar_ahead_loop()),
             # ★ 2026-11-01 新增：数据公布**实时播报**（超预期判断 + 传导解读），
             #   覆盖中国/美国/欧洲 —— 宏观不止中国，晚间数据影响的是次日开盘。
             #   非 `_heavy`：线上只读模式必须能跑，否则等于没做。
             #   成本受 `in_publish_window` + `has_due_event` 双重闸门约束 ⇒ 极少触发外部请求。
             asyncio.create_task(calendar_publish_loop()),
             # ★ 2026-11-08（ETF 榜·方案 B）：主流 ETF 200 只白名单独立 60s 循环
             #   （不并入全市场刷新——egress +25% 风险见方案文档）；交易时段才有请求。
             asyncio.create_task(etf_quote_loop()),
             # ★★ 2026-11-08 停用（G4 收敛，用户确认）：当日口径由 coach emotion_fuse 承担
             #   （rules.yaml push:true）⇒ 两套告警并存即"唯一出口"破功；
             #   函数与 portfolio_alerts.py 保留（浮亏 vs 成本口径如需重启另有 env）。
             # asyncio.create_task(portfolio_alert_loop()),
             # ★★ 2026-11-25（用户："需要推送企微"）：**持仓分级提醒** ——
             #   与上面停用的那条**口径不同**（那条=当日浮亏，本条=箱体位置+上涨质量），
             #   5 分钟一查、只在 tier 恶化到 alert 时推、每票每天最多一次（落库去重）。
             asyncio.create_task(tier_alert_loop()),
            # ★★ 2026-11-28（用户："个股分时盯盘，最多 5 只"）：**自选清单**的
            #   关键位突破/跌破 + 盘口大单。与上一条口径不同（那条=持仓箱体），
            #   60 秒一次、≤5 只拼一个请求（低资源是硬要求）。
            asyncio.create_task(watch_radar_loop()),
             # ★ 2026-09-29：两市成交额日额落库（收盘后一次）——次日"环比昨日"的精确基准。
             asyncio.create_task(amount_save_loop()),
             # ★ 2026-11-01：11:30 早盘定稿（「早盘复盘」标签页的数据基础）。
             #   非 `_heavy`：这是**只读落库**、一天一次，线上必须跑，否则该页永远空。
             asyncio.create_task(am_snapshot_loop()),
             # ★ 2026-12-20：09:26~09:29 竞价定稿 + 盘前预判落库（对账 / B1 竞价样本的数据基础）。
             #   非 `_heavy`：只读落库、一天一次；原先只靠"有人开着页面"才落，没看盘的日子就缺。
             asyncio.create_task(auction_snapshot_loop()),
             # ★ 2026-12-20：节假日表跨年自检（距年末 45 天仍缺次年 ⇒ 推一次；跨年仍缺 ⇒ 再推一次）。
             #   非 `_heavy`：纯本地计算，线上必须跑 —— 否则跨年后手工兜底表把假日当交易日，
             #   只会在 Render 日志里留一行没人看的 WARNING（BK-54b 的遗留）。
             asyncio.create_task(calendar_coverage_loop()),
            # ★ 2026-09-27：E2 政策脉冲盘后推送（稀有信号触达；簇内只推一次）
            asyncio.create_task(event_alert_loop()),
            # ★★ 2026-11-10（用户选 C：全量推送）：**日终观察器告警** ——
            #   关键位破位 + 事件落点新主题。这两项此前"有数据、没出口"：
            #   `key_level_watch.broke` 只在前端展示、`event_targets` 只是查询接口，
            #   用户不开页面就永远看不到。
            #   ⚠️ 刻意**不并入** `intraday_alerts`（那是盘中分钟级、阈值盯"急"），
            #      本循环是**收盘确认后一天一条**：`broke` 是"首次失守"语义，
            #      盘中判会随分钟翻转（见 `key_level_watch.py:261`）。
            #   ⚠️ 不用 `_heavy`：零外部请求（只读库/读日批产物），只读模式也该跑。
            asyncio.create_task(watch_alert_loop()),
             # ★ 2026-09-23：持仓雷达缓存预热（纯只读、用户交互路径的依赖 ⇒ 只读模式保留）
             asyncio.create_task(portfolio_radar_warm_loop()),
             asyncio.create_task(stock_cache_refresh_loop()),
             # ★ 2026-10-27：盘前全量扫描（08:30-09:00，重建有效代码池 ⇒ 解「新股永不进池」）。
             #   **故意不放 `_heavy`**：线上实测 DEPLOY_READ_ONLY=1，`_heavy` 会直接返回 [] ⇒ 修复失效。
             #   改为常驻 + 自带降频（只读模式每周一次，非只读每天一次，见 `_premarket_full_scan_once`）。
             asyncio.create_task(premarket_full_scan_loop()),
             # ★ 2026-09-29：盘中实时涨停/炸板统计预热（rt_k，全市场精确口径）——
             #   与 stock_cache 同为「用户交互路径依赖」，只读模式保留。
             asyncio.create_task(realtime_uplimit_loop()),
             # ★ 2026-10-24：盘中异动 → 自动快讯解读（命中才烧 LLM；冷却+日上限自门控）
             asyncio.create_task(brief_loop()),
             asyncio.create_task(open_confirmation_loop()),
             asyncio.create_task(paper_fill_loop()),
             asyncio.create_task(paper_track_loop()),
             # ★ Coach W1（评审 ③）：盘中保留循环，不被 RENDER_READ_ONLY 关 ——
             #   生产只读模式下恰恰最需要纪律提醒；日批只挂"收盘回写 + 结果回填"。
             asyncio.create_task(coach_loop()),
             # ★ LLM 叙事类（2026-09-08）：三段复盘/午间雷达/盘后日报在只读模式下
             #   仍保留——它们只调 LLM + 少量行情请求，内存占用与战法扫描/回填不在
             #   一个量级，不是 OOM 崩溃循环的元凶。误杀后果实测：快讯诊断（flash_loop）
             #   还在跑、盘前复盘却整天不触发，且无任何报错（RENDER_READ_ONLY=1 当天）。
             asyncio.create_task(review_loop()),
             asyncio.create_task(midday_radar_loop()),
             asyncio.create_task(daily_report_loop()),
             # ★ 2026-12-27：盘前研判逐日留档（08:55-09:30 自动生成，非重任务；只写一行）
             asyncio.create_task(premarket_brief_loop()),
             # ★ 2026-09-12：盘前决策简报（9:10-11:30）——同为 LLM 叙事类
             asyncio.create_task(trader_brief_premarket_loop()),
             # ★ 2026-12-20：交易日内 09:10 起处理金十消息 → 归纳 → 个股映射
             #   （与盘前简报同窗口、同 schedule_state 幂等；已从日批移除）
             asyncio.create_task(jin10_stock_map_loop()),
             # ── 以下均为重/耗时任务：只读模式（RENDER_READ_ONLY=1）下全部关闭 ──
             # ★ 2026-09-19：**macro_daily 是只读模式下的唯一例外**（覆盖上一行的说明）——
             #   它是「工作日 08:55-13:00 **早盘前**锁定当日宏观方向分」的快照，而日批的
             #   20 个任务里**没有对应任务** ⇒ 只读模式一开它就会**静默断档**。
             #   （也不该塞进日批：日批 19:00 跑 =「盘后锁定」，时点语义就变了。）
             #   与 Coach 同款处理：**不受 READ_ONLY 约束**。它每交易日只跑一次、写一行、
             #   只调一次东财（外部源，不占 Supabase）⇒ 留在 API 进程里代价可忽略。
             asyncio.create_task(macro_daily_loop()),
             *_heavy(kline_cache_refresh_loop),
             # 指标刷新已外迁 GitHub Actions；ENABLE_HEAVY_JOBS=0 时本进程不再自己算
             *([] if (READ_ONLY or not ENABLE_HEAVY_JOBS)
                else [asyncio.create_task(indicator_cache_refresh_loop())]),
             *_heavy(backtest_prices_refresh_loop),
             *_heavy(mainflow_refresh_loop),
             *_heavy(mainforce_state_refresh_loop),
             *_heavy(lhb_refresh_loop),
             *_heavy(zz_finance_sync_loop),
             # 回测预热 = 3 个策略全量回测，要大量读 backtest_prices（71MB 表），
             # 是 Supabase egress 大头之一 → 同受 ENABLE_HEAVY_JOBS 管控
             # （此前 (1605,2359) 笔误导致它从未跑过，等于一直处于关闭状态）
             *([] if (READ_ONLY or not ENABLE_HEAVY_JOBS)
                else [asyncio.create_task(backtest_preheat_loop())]),
             *_heavy(strategy_scan_loop),
             *_heavy(backtest_report_loop),
             *_heavy(score_snapshot_loop),
             *_heavy(market_snapshot_loop),
             # ★ 2026-09-26：日批完成通知**不走调度器**（用户要求事件驱动、不要轮询）
             #   ⇒ 见 `routers/system.py` 的 `POST /api/system/batch-done`，
             #     由 `daily-batch.yml` 跑完后主动调用。
             # ★ 例外（不受 READ_ONLY 约束，与 macro_daily 同类）：盘中风险警示是
            #   **实时**功能，Actions 无法替代 —— 关掉就等于"没有盘中止损提醒"。
            #   代价极低：交易时段每 **3 分钟**一轮、每轮 **3 个**腾讯指数请求
            #   （9-19 由「30 分钟 / 1 个」提速；2026-09-23 新增的冲高回落规则
            #   **复用同一批行情**，故请求量不变），其余判定全读 `tencent._cache`
            #   内存行情，**零 Supabase 流量**；触发阈值才推企微（每类每档每日一次）
            #   ⇒ ≈230 指数请求/交易日（相对每 5 分钟刷 ~4000 只仍 <1%）。
            asyncio.create_task(intraday_alert_loop()),
             # ★★ 2026-11-28：分时盘中增量采集（13:00–13:10 每分钟，其余 15 分钟）。
             #   没有它 ⇒ 分时永远是"当晚才回补"，"午盘开盘异动"当天就用不上。
             #   成本 ~1.2 MB/日、165 个请求，只写自己的归档表。
             asyncio.create_task(intraday_pulse_loop()),
             # ★★ 2026-11-29：PG 空闲连接回收（每 5 分钟，跨线程）。
             #   没有它，TTL 只在"下次取用"时生效 ⇒ 建完不用的连接仍会累积到 15。
             asyncio.create_task(pg_conn_gc_loop()),
             # ★ 2026-10-21：工作台盘中变化检测（8 档/日，零 LLM）——
             #   为"是否值得上 LLM 盘面分析"积累证据；极轻量，只读模式保留。
             asyncio.create_task(workbench_scan_loop()),
             *_heavy(contradiction_scan_loop),
             *_heavy(contradiction_report_loop),
             *_heavy(news_history_loop),
             # ★★ 2026-11-01 **移出 `_heavy`**（原为 `*_heavy(calendar_loop)`）：
             #   `calendar.refresh()` 全项目**只有这一个调用点**，而 `_heavy` 在
             #   READ_ONLY=1（线上部署）下直接返回 `[]` ⇒ **日历从未被自动刷新**。
             #   实测：`flash_calendar.updated_at` 停在 **10-30 19:24**（当天是 11-01），
             #   且该时刻不在 07:00-08:00 窗口内 ⇒ 那是"缓存为空时现场兜底拉"的残留，
             #   不是本循环的产物。后果：工作台「财经日历」tab 与 `/api/flash/calendar`
             #   展示的是**旧排期**（过期事件不消失、新事件不出现）。
             #   ★ 成本核算：每天 1 次 HTTP（金十 14 天日历，单次约百 KB），
             #     与本进程其余循环不是一个量级 ⇒ 与 `macro_daily_loop` 同类处理。
             asyncio.create_task(calendar_loop()),
             # ★ 2026-11-06：人物立场（金十「重要人物讲话」整理版）——
             #   此前**只有手动端点**，日批从未注册 ⇒ 前端"等日批拉取"是空头承诺。
             #   每日 1 次、8 人 × 1~2 页 HTTP，与 calendar_loop 同量级 ⇒ 只读模式保留。
             asyncio.create_task(people_watch_loop()),
             # ★★ 2026-11-30：题材候选池预热（只读计算，不挂 _heavy —— 见函数上方注释）
             asyncio.create_task(rotation_candidates_loop()),
             # ★★ 2026-11-30：固定时点结论（08:35 / 11:35 / 14:45 推企微）——
             #   只读 + 推送，不写业务表 ⇒ 不挂 _heavy
             asyncio.create_task(verdict_loop()),
             *_heavy(industry_map_loop),
             *_heavy(mainline_loop),
             *_heavy(sector_snapshot_loop),
             *_heavy(topic_rotation_loop),
             *_heavy(finance_loop)]
    if READ_ONLY:
        print("[scheduler] ★ 只读模式（RENDER_READ_ONLY / DEPLOY_READ_ONLY 任一=1）："
              "已关闭全部重任务"
              "（战法扫描/回测回填/资金流/主力行为/龙虎榜/快照/日报/矛盾扫描…），"
              "仅保留 快讯/跟踪/健康检查/持仓消息/评分权重/行情缓存/模拟盘/**宏观快照**"
              "（macro_daily 是刻意留的例外 —— 日批无对应任务，见 start() 内注释）")
    print(f"[scheduler] 已启动: 快讯{FLASH_POLL_INTERVAL}s(盘中)/{FLASH_POLL_INTERVAL_OFF}s(非盘中) / "
          f"跟踪{TRACK_INTERVAL}s / "
          f"行情缓存{STOCK_CACHE_INTERVAL}s / K线缓存每日15:30 / "
          f"指标缓存{'每日16:40 由 GitHub Actions 跑（本进程已关闭）' if not ENABLE_HEAVY_JOBS else '每日16:00（本进程）'} / "
          f"回测价格每日15:40 / 战法扫描每日15:40 / 市场状态每日15:40 / "
          f"主力资金流每日17:00 / 主力行为状态每日17:30 / 龙虎榜每日17:45 / "
          f"周度回测报告周五16:00 / 评分快照每日18:00 / 行情收盘快照每日15:05 / "
          f"消息分快照每日19:20 / 持仓负面消息盘中每10分钟 / "
          f"财经日历每日{CALENDAR_WINDOW[0] // 60}:{CALENDAR_WINDOW[0] % 60:02d} / "
          f"行业映射每月{INDUSTRY_MAP_DAY}号03:00 / "
          f"主线日报每日19:15 / "
          f"板块快照交易日{SECTOR_SNAPSHOT_WINDOW[0] // 60}:"
          f"{SECTOR_SNAPSHOT_WINDOW[0] % 60:02d} / "
          f"矛盾扫描每日{CONTRADICTION_SCAN_WINDOW[0] // 60}:"
          f"{CONTRADICTION_SCAN_WINDOW[0] % 60:02d} / "
          f"宏观锁定每日{MACRO_DAILY_WINDOW[0] // 60}:{MACRO_DAILY_WINDOW[0] % 60:02d} / "
          f"人物立场每日{PEOPLE_WINDOW[0] // 60}:{PEOPLE_WINDOW[0] % 60:02d} / "
          f"复盘窗口 {REVIEW_WINDOWS} | LLM{'✅' if llm_configured() else '❌未配置'} "
          f"金十{'✅' if FLASH_COOKIE else '❌未配置'} 微信{'✅' if WECHAT_WEBHOOK else '❌未配置'}")
    return tasks


def stop(tasks):
    """优雅取消全部循环。"""
    for t in tasks:
        t.cancel()
    status["running"] = False
