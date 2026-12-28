"""
================================================================================
【文件作用】FastAPI 应用入口（整个后端的"主文件"）
================================================================================

类比前端：
  - 这个文件相当于 Vue 的 main.js / React 的 App.jsx，是程序启动的起点。
  - FastAPI 是 Python 的后端框架，地位类似 Node.js 的 Express。

启动方式（见 run.py）：
  uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
  解释：用 uvicorn（一个 ASGI 服务器，类似 nodemon + express）
        运行 app/main.py 文件里名为 app 的对象。

启动后访问：
  - http://localhost:8000/docs          → FastAPI 自动生成的接口文档（Swagger UI）
  - http://localhost:8000/api/health    → 健康检查
================================================================================
"""

from dotenv import load_dotenv
import os

# 加载 .env 文件（必须在读取环境变量之前）
load_dotenv()

FLASH_COOKIE = os.environ.get("FLASH_COOKIE", "")
print(FLASH_COOKIE)

# FastAPI 是后端框架；CORSMiddleware 用于解决跨域问题（和前端联调必须）
# 类比 Express 的 app = express() 和 cors 中间件
from contextlib import asynccontextmanager
import asyncio
import threading
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# 导入路由模块（每个模块负责一类业务接口）
# from app.routers import xxx 中的 app 是 backend/app/ 目录（包）
from app.routers import market, stock, capital, sector, scoring, macro, flash
from app.routers import pattern as pattern_router
from app.routers import contradictions as contradictions_router
from app.routers import user as user_router
from app.routers import auth as auth_router
from app.routers import backtest as backtest_router
from app.routers import daily_report as report_router
from app.routers import tasks as tasks_router
from app.routers import system as system_router
from app.routers import performance as performance_router
# ★ 2026-12-20：候选策略实验台只读 API（P1 影子台账 / P2 纸面组合报告）
from app.routers import candidate_lab as candidate_lab_router
from app.strategies.router import router as strategies_router
from app.routers.paper import router as paper_router
from app.routers.coach import router as coach_router
# ★ 2026-11-15：量化做T（预案/触发/汇总）
from app.routers.t_trade import router as t_trade_router
from app.routers import wecom_callback as wecom_callback_router

# ──────────────────────────────────────────────────────────────
# lifespan：应用启动/关闭时执行（快讯监控调度器的启停）
# ──────────────────────────────────────────────────────────────
_scheduler_tasks = None
_snapshot_bootstrap = None   # 首份快照引导任务句柄（仅快照建立前使用）

@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时初始化数据库 + 拉起快讯/复盘/信号跟踪三个后台循环，关闭时优雅取消。"""
    global _scheduler_tasks, _snapshot_bootstrap
    # ★★ 2026-10-25（内存 OOM 对症，memory_probe 实证）：同步端点线程池**封顶 8**。
    #   【证据】memory_probe 表 210 条采样：每次 RSS 大跳都与线程数 9→19~30 一比一对应
    #   （例：10-23 11:50，13→24 线程，rss 158→405MB/30min；12:50 到 524MB 即被杀重启），
    #   而具名缓存全程只有 34~38MB ⇒ 涨的是【多线程 glibc arena 的碎片高水位】——
    #   每个并发线程一个独立 arena，释放的内存别的线程复用不了，且不归还 OS。
    #   anyio 默认容量 40 ⇒ 请求突发时线程数翻 3 倍 ⇒ arena 碎片翻 3 倍 ⇒ OOM 循环。
    #   【代价】同步端点最多 8 个并发执行（CPU 只有 0.1~0.5 核，本无意义）；超出排队。
    #   【配套】Render 控制台加 `MALLOC_ARENA_MAX=2`（render.yaml 已登记，双保险）。
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = 8

    # ★★ 2026-11-02（**今天连爆 8 次**，Render 日志 + memory_probe 双证据）：
    #   上面那条只封了 **anyio**（FastAPI 同步端点走的是它），
    #   而**调度器里上百处 `asyncio.to_thread(...)` 走的是 loop 的默认执行器**，
    #   默认 `ThreadPoolExecutor(max_workers=min(32, cpu+4))` ⇒ **完全没有封顶**。
    #   【今天的证据】`memory_probe` 全天线程数与 RSS 一比一：
    #     常态 8~17 线程 / RSS 205~230MB / 未归类 165~190MB；
    #     **11:44:29 爆表那一刻 = 23 线程（全天最高）/ RSS 446.8MB / 未归类 401MB**，
    #     而具名缓存只有 45.7MB。
    #   【为什么不是 arena】用户已确认 `MALLOC_ARENA_MAX=2` **确实生效** ⇒ arena 最多 2 块，
    #     不可能"每线程一块"。线程数在这里只是**并发重活的计数器**：23 个线程 =
    #     23 个任务同时在跑，而其中 `mainforce.gate.gate_states_for_signals()`
    #     一次就要把 1018 只 × 750 根日线读进内存（≈210MB，且**不在任何缓存里**）。
    #     N 个线程各建一份 ⇒ 512MB 一击即穿。
    #   ⇒ 本处分两刀：这里封默认执行器（并发上限），`gate.py` 侧加单飞锁 + 去掉整份复制。
    #   【代价】启动预热被串行化、首批页面稍慢；但 CPU 只有 0.1~0.5 核，
    #     并行本来就是假的，而 OOM 会整站重启（更慢）。
    workers = int(os.environ.get("ASYNCIO_POOL_WORKERS") or 6)
    try:
        from concurrent.futures import ThreadPoolExecutor
        asyncio.get_running_loop().set_default_executor(
            ThreadPoolExecutor(max_workers=workers, thread_name_prefix="bg"))
        print(f"[main] 默认线程池封顶 {workers}（asyncio.to_thread 并发闸）")
    except Exception as e:
        print(f"[main] 设置默认线程池失败（不影响启动）: {e}")

    # ★ 2026-11-02：`MALLOC_ARENA_MAX` 是"arena 碎片"的对症开关，但它必须
    #   **在进程启动前**由环境变量注入（代码里设无效）。render.yaml 只是清单，
    #   真正生效要看 Render 控制台有没有配 ⇒ 启动时把**实际生效值**打出来，
    #   否则永远在猜"到底配了没有"。
    _arena = os.environ.get("MALLOC_ARENA_MAX")
    if _arena:
        print(f"[main] MALLOC_ARENA_MAX={_arena}（已生效）")
    else:
        # ★★★ 2026-12-02（本地起服务实测）：这里原先是 `⇒`（U+21D2），
        #   **在 GBK 控制台下 `print` 直接抛 UnicodeEncodeError，导致
        #   `Application startup failed`、后端根本起不来** ——
        #   而端口可能仍被旧进程占着，表现为"端口在听、接口全超时"。
        #   这正是项目铁律⑥（日志必须 ASCII）要防的事，之前漏了这一处。
        print("[main] WARN MALLOC_ARENA_MAX not set: glibc opens arenas by CPU count; "
              "memory fragments are not returned to OS under threads -> "
              "set MALLOC_ARENA_MAX=2 in Render console")

    # 初始化数据库表结构
    from app.database import db
    db.init_tables()
    # ★ 2026-09-14：关键开关生效值自检（审查文档 §5.5）——把「代码默认值兜底 ≠
    #   部署意图」的静默漂移暴露出来（实测 Actions 漏配 WHITELIST_CRITERION
    #   → 日批白名单判据错 → 推送静默，两端行为分叉且无可见性）。
    try:
        from app.env_check import log_switch_report
        log_switch_report()
    except Exception as e:
        print(f"[main] 开关自检失败（不影响启动）: {e}")
    # 执行数据迁移（如果 JSON 文件有未迁移的数据）
    try:
        from migrate import auto_migrate_if_needed
        auto_migrate_if_needed()
    except Exception as e:
        print(f"[main] 数据迁移检查失败: {e}")
    # 行情收盘快照预加载（方案 A + C）：
    #   盘后/周末 → 恢复全量行情缓存，首页 /api/market/overview 秒开（数据静态无需刷新）
    #   盘中 → 仅恢复 _valid_codes，让首次刷新走增量（~4000 只）而非全量扫描（12000 只）
    try:
        from app.tencent import _is_trading_hours, restore_market_snapshot
        restored = restore_market_snapshot(restore_stocks=not _is_trading_hours())
        # 冷启动兜底：盘后/周末且快照尚不存在（首次部署）→ 后台引导一次全量刷新并立即产出首份快照，
        # 避免“第一份快照产出前重启 = 盘后一直空白”的空档（仅在快照建立前发生一次）。
        # 盘中不引导：stock_cache_refresh_loop 开盘后会自动填充。
        if not restored and not _is_trading_hours():
            async def _bootstrap_snapshot():
                try:
                    from app.tencent import refresh_all_stocks, save_market_snapshot
                    await asyncio.to_thread(refresh_all_stocks)
                    if await asyncio.to_thread(save_market_snapshot):
                        print("[main] 首份收盘快照已引导生成")
                except Exception as e:
                    print(f"[main] 快照引导失败（不影响服务）: {e}")
            _snapshot_bootstrap = asyncio.create_task(_bootstrap_snapshot())
    except Exception as e:
        print(f"[main] 行情快照恢复失败（降级为正常刷新流程）: {e}")
    from app.flash import scheduler
    _scheduler_tasks = await scheduler.start()
    # ★ DATA_SOURCE=pack：启动后台预下载数据包（非阻塞，不拖慢服务可用）；
    #   就绪前读侧自动回退 DB 模式（get_cached_klines 等均有兜底）
    if (os.environ.get("DATA_SOURCE", "db") or "db").strip().lower() in ("pack", "local"):
        # ★★ 2026-11-06（部署实测：`systemctl restart` 每次卡 90 秒被 SIGKILL）：
        #   **必须用 daemon 线程，不能用 `asyncio.to_thread`**。
        #   原实现 `await asyncio.to_thread(pack_source._ensure_ready)`：
        #     · 该函数下载 62MB gz + 解压 250MB db，正常要 30~60 秒；
        #     · `asyncio.to_thread` 用的 executor **线程不可取消** ——
        #       `task.cancel()` 只让 `await` 抛 CancelledError，**线程继续下载**；
        #     · uvicorn 退出时 `asyncio.run` 会 `shutdown_default_executor()` 等线程结束
        #       ⇒ lifespan 卡死 ⇒ systemd `TimeoutStopSec`(90s) 到点 SIGKILL。
        #   实测证据：新进程 00:45:44 启动、全程没有 "数据包就绪"、00:57:25 停止卡到 00:58:55。
        #   ⇒ daemon 线程解释器退出时**不等**，直接终止。
        #   ⚠️ 安全性：`_ensure_ready` 是**原子写**（下载到 `.tmp` → `os.replace`），
        #      中途被杀最多留一个 `.tmp`，下次覆盖，不会把半成品当成品。
        def _pack_bootstrap_sync():
            try:
                from app import pack_source
                pack_source._ensure_ready()
                st = pack_source.status()
                print(f"[main] 后端数据包就绪: {st.get('date')}，{st.get('total')} 只")
            except Exception as e:
                print(f"[main] 数据包预下载失败（读侧将回退 DB）: {e}")
        threading.Thread(target=_pack_bootstrap_sync, daemon=True,
                         name="pack-bootstrap").start()

    # ★ 系统绩效预热（首访冷路径 30-60s → 启动后台预计算进 1h 缓存）：
    #   delay 30s 错开数据包下载；失败静默（首访用户会触发在线计算）
    #   ★ 审查 P1-19：READ_ONLY（Render 常驻）跳过——system_performance 内部
    #     `_load_prices_map` 无 start 会拉全历史日线+资金流（db 模式 20-40MB/次），
    #     Render 免费档每天至少重启 1 次，等于每天白付；db 模式且非只读才预热。
    async def _performance_warmup():
        await asyncio.sleep(30)
        try:
            from app.flash import scheduler as _sched
            if getattr(_sched, "READ_ONLY", False):
                print("[main] READ_ONLY 模式跳过系统绩效预热（省 egress）")
                return
            # ★★ 2026-10-10（egress，用户报"页面不打开也烧 Supabase"时补）：
            #   本块上方注释写的是"**db 模式**且非只读才预热"，但代码此前**只判了
            #   READ_ONLY** —— 注释与实现不符（审查 P1-19 落地时漏了这一半）。
            #   为什么 pack/local 模式下**必须**跳过（两条都是可复现的 egress 路径）：
            #     ① **包未就绪 ⇒ 读侧静默回退 DB**：本函数 sleep 30s 后执行，而
            #        `_pack_bootstrap` 正在下载 60MB+ 的包 ⇒ 此刻 pack_source 的查询
            #        返回空 ⇒ 回退 DB ⇒ `_load_prices_map` 无 start 会拉**全历史日线**
            #        （本块注释自认 db 模式 20-40MB/次）—— 正好落在"包还没下完"的窗口；
            #     ② **包判陈旧**时 `get_*` 一律返回 None（"宁缺毋旧"）⇒ 同样整份回退 DB。
            #   ⇒ 数据源不是 db 时预热既无收益（包=本机 SQLite，首访也只慢几秒）
            #     又有明确 egress 风险 ⇒ 直接跳过。
            try:
                from app import pack_source
                if pack_source.enabled():
                    print(f"[main] 数据源={pack_source.source_name()} 跳过系统绩效预热"
                          f"（避免包未就绪/判陈旧时回退 DB 白读全历史）")
                    return
            except Exception as e:
                print(f"[main] 数据源判据读取失败（按 db 模式继续预热）: {e}")
            from app.routers.performance import system_performance
            await asyncio.to_thread(system_performance, {"user_id": 0})
            print("[main] 系统绩效预热完成（缓存 1h）")
        except Exception as e:
            print(f"[main] 系统绩效预热失败（首访时在线计算）: {e}")
    asyncio.create_task(_performance_warmup())

    # ★ 文件型数据完整性检查（2026-09-12）：浏览器镜像退役后，仍留在文件里的数据
    #   （财经日历/LLM 用量/K线缓存/数据包）由这里盯着——部署清空后能立刻知道丢了什么，
    #   关键项按 key 每天最多告警一次。首查在启动后几十秒内完成，之后每 6 小时一次。
    try:
        from app import data_files
        asyncio.create_task(data_files.periodic_loop())
    except Exception as e:
        print(f"[main] 文件数据完整性检查启动失败（不影响服务）: {e}")

    # ★ 进程内存看护（2026-09-23）：Render 500MB 反复 OOM（内存锯齿状爬升→骤降=被杀重启）。
    #   采样落库（`memory_probe`）⇒ **跨 OOM 重启仍有趋势**（端点的 diff 基准在进程内，
    #   一重启就清零，而那正是最需要对比的时刻）；每 30 分钟一条；RSS ≥80% 上限 ⇒ 推企微
    #   （每自然日一次）。与 data_files 同为运维哨兵、互不依赖。
    try:
        from app import memory_watch
        asyncio.create_task(memory_watch.periodic_loop())
    except Exception as e:
        print(f"[main] 内存看护启动失败（不影响服务）: {e}")

    # ★ 缓存主动释放（2026-09-28）：`memory_watch` 只**观测**（采样 + 告警），不干预；
    #   本任务是它的"手"——**盘后释放一次**大缓存，并在 RSS ≥ 75% 时**不等窗口**释放
    #   （受 120 分钟频控，防"释放→立刻填满→再释放"抖动）。
    #   定位：两个大缓存（回测价格实测 232MB、资金流整表 map 110MB）是 09-24/09-26
    #   两次内存告警的元凶；详见 `app/cache_release.py` 头注释。
    #   ⚠️ **不受 READ_ONLY 约束**：只读模式下进程只服务 API、缓存全靠用户访问触发，
    #      恰恰最容易"悄悄攒满"（两次告警都发生在只读运行里）。
    try:
        from app import cache_release
        asyncio.create_task(cache_release.periodic_loop())
    except Exception as e:
        print(f"[main] 缓存释放任务启动失败（不影响服务）: {e}")
    yield
    scheduler.stop(_scheduler_tasks)
    # 关闭时取消未完成的快照引导任务（如有）
    if _snapshot_bootstrap and not _snapshot_bootstrap.done():
        _snapshot_bootstrap.cancel()
    # 关闭时强制保存K线缓存到磁盘（下次启动可直接恢复，避免重新拉取触发WAF）
    try:
        from app.tencent import _save_kline_cache
        _save_kline_cache(force=True)
        print("[关闭] K线缓存已持久化到磁盘")
    except Exception as e:
        print(f"[关闭] K线缓存保存失败: {e}")
    # 关闭数据库连接
    try:
        db.close()
    except Exception:
        pass

# 创建 FastAPI 应用实例，配置标题和版本号（会显示在 /docs 文档页）
app = FastAPI(title="A股数据评分系统", version="1.0.0", lifespan=lifespan)

# ──────────────────────────────────────────────────────────────
# CORS 中间件：允许前端跨域访问后端
# ──────────────────────────────────────────────────────────────
# 前端（如 localhost:3000）访问后端（localhost:8000）属于跨域，
# 浏览器默认会拦截，需要后端通过 CORS 头明确放行。
# 这里 allow_origins=["*"] 表示允许任何来源（开发环境方便，生产应限制具体域名）
app.add_middleware(
    CORSMiddleware,
    # 显式列出前端来源：allow_origins=["*"] 与 allow_credentials=True 组合下
    # 部分浏览器/中间件版本不发具体 origin 回显，导致跨域失败
    allow_origins=[
        "https://klen-h.github.io",
        "http://localhost:5173",
        "http://localhost:4173",
        "http://localhost:3000",
        # ★ 2026-10-26（用户报"控制台跨域"）：本地用 127.0.0.1 或局域网 IP 打开
        #   dev server 时，origin 不是 `localhost` ⇒ 原列表不放行 ⇒ 浏览器报 CORS。
        #   （这是**本地调试**最常见的跨域伪故障；线上 github.io 不受影响。）
        "http://127.0.0.1:5173",
        "http://127.0.0.1:4173",
        "http://127.0.0.1:3000",
    ],
    # GitHub Pages 任意仓库 + 本地/局域网调试源（127.0.0.1 / 192.168.x.x / 10.x.x.x）
    allow_origin_regex=(r"https://[\w-]+\.github\.io"
                        r"|http://(?:127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+):\d+"
                        # ★ 2026-12-28：服务器公网 IP 上不同端口的前端页访问 /api 属跨域 ⇒ 放行
                        r"|https?://101\.201\.222\.167(?:\:\d+)?"),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ──────────────────────────────────────────────────────────────
# 注册路由（路由 = 一组接口的集合）
# ──────────────────────────────────────────────────────────────
# 类比 Express：app.use('/api/market', marketRouter)
# prefix 是 URL 前缀；tags 用于在 /docs 文档里分组显示
app.include_router(market.router,  prefix="/api/market",  tags=["市场行情"])  # 大盘指数、全A股列表
# ★ 2026-11-01：「早盘复盘」标签页的聚合端点（必须挂在 /api/market 前缀下，
#   与 market.router 同前缀不会冲突 —— `/api/market/amreview` 与既有路径无重叠）
from app.routers import amreview as amreview_router
app.include_router(amreview_router.router, prefix="/api/market", tags=["早盘复盘"])
app.include_router(stock.router,   prefix="/api/stock",   tags=["个股数据"])  # 个股K线、实时行情、技术指标
app.include_router(capital.router, prefix="/api/capital", tags=["资金流向"])  # 资金流向（当前为空壳）
app.include_router(sector.router,  prefix="/api/sector",  tags=["板块数据"])  # 行业/概念列表+资金流、个股→行业映射
app.include_router(scoring.router, prefix="/api/score",   tags=["评分数据"])  # 股票评分（核心功能）
app.include_router(pattern_router.router, prefix="/api/pattern", tags=["形态扫描"])  # 缩量启动形态扫描/观察（2026-10-15）
app.include_router(macro.router,   prefix="/api/macro",   tags=["宏观数据"])  # 宏观面板+规则方向分
app.include_router(flash.router,   prefix="/api/flash",   tags=["快讯监控"])  # 快讯事件/LLM诊断/信号跟踪
app.include_router(contradictions_router.router, prefix="/api/contradictions", tags=["矛盾扫描"])  # 三层矛盾扫描引擎
app.include_router(backtest_router.router, prefix="/api/backtest", tags=["回测"])  # 历史回测/绩效报告
app.include_router(strategies_router, prefix="/api/strategies", tags=["战法选股"])  # 量化战法扫描
app.include_router(paper_router, prefix="/api/paper", tags=["模拟盘"])
app.include_router(system_router.router, prefix="/api/system", tags=["系统状态"])  # 数据新鲜度仪表盘
app.include_router(performance_router.router, prefix="/api/system", tags=["系统绩效"])  # 三轨绩效对照
# ★ 2026-12-20：候选策略实验台（P1/P2 只读报告；只观察，不进决策链）
app.include_router(candidate_lab_router.router, prefix="/api/candidate-lab", tags=["候选策略研究"])
app.include_router(auth_router.router, prefix="/api/auth", tags=["用户认证"])  # 注册/登录
# 企微自建应用「接收消息服务器」回调（解锁可信IP配置；2026-09-13）
app.include_router(wecom_callback_router.router, prefix="/api/wecom", tags=["企微回调"])
app.include_router(user_router.router, prefix="/api/user", tags=["用户数据"])  # 自选股/交易计划/持仓
app.include_router(coach_router, prefix="/api/coach", tags=["交易员教练"])  # 建议/执行回写/一致性（W1 补漏）
# ★ 2026-11-15：做T（预案清单/单只解释/当日汇总/手动补扫）
app.include_router(t_trade_router, prefix="/api/t-trade", tags=["做T"])
# ★★ 2026-11-22：推演登记 + 每日复盘（用户："开始做 P0"）
#   周末登记情景/概率/验证项 → 日批自动对照实际数据 + LLM 修正 → 推企微。
#   纯复盘，不进决策链（与观察器同纪律）。
from app.routers.thesis import router as thesis_router
app.include_router(thesis_router, prefix="/api/thesis", tags=["推演复盘"])
app.include_router(report_router.router, prefix="/api/report", tags=["日报"])  # A股大盘日报（每日16:20生成）
# 重任务触发：转发给 GitHub Actions，本进程零计算（512MB 实例生存关键）
app.include_router(tasks_router.router, prefix="/api/tasks", tags=["重任务触发"])
# 输出消费闭环（C2，2026-10-11，PLAN_NEXT 附 B）：「这条输出对我有没有影响」的标记
from app.output_feedback import router as feedback_router
app.include_router(feedback_router, prefix="/api/feedback", tags=["输出反馈"])


# 路由路径装饰器：把下面的函数绑定到 GET /api/health 这个 URL
# 类比 Express：app.get('/api/health', (req, res) => res.json({...}))
@app.get("/api/health")
def health():
    """健康检查接口：前端/运维用它判断后端是否存活。

    ★ 2026-09-14：附加关键开关生效值与部署意图的一致性（switches_ok /
    switches_mismatch）——漂移可见（审查文档 §5.5）。
    """
    try:
        from app.env_check import switch_report
        sw = switch_report()
        sw_ok, sw_bad = sw["ok"], sw["mismatches"]
    except Exception:
        sw_ok, sw_bad = None, []
    # ★ 2026-09-29：带上**部署提交号**，让"线上到底跑的是哪一版"一次 curl 就能确认。
    #   起因：排查"东财告警还在推企微"时，只能靠"某端点存不存在"反推线上版本（很费劲），
    #   而结论恰恰是"线上是旧构建"。Render 自动注入 RENDER_GIT_COMMIT ⇒ 直接暴露；
    #   本地/其他平台回退 GIT_COMMIT，都没有则为空串（不假装有值）。
    _build = (os.environ.get("RENDER_GIT_COMMIT")
              or os.environ.get("GIT_COMMIT") or "").strip()
    return {"status": "ok", "service": "stock-scoring-backend",
            "build": _build[:7],
            "switches_ok": sw_ok, "switches_mismatch": sw_bad}


# ──────────────────────────────────────────────────────────────
# 前端静态托管（单进程全栈：一个 uvicorn 同时服务 API + 页面）
# ──────────────────────────────────────────────────────────────
# 背景：两人小团队本机部署——后端跑在自己电脑上，另一个人用浏览器直接访问
# 这台电脑的 8000 端口，不再需要单独跑前端服务/GitHub Pages。
#
# 前提：先构建前端（cd frontend && npm run build），产物在 frontend/dist/。
# dist 不存在时（纯 API 用法/开发期用 vite dev server）自动跳过，不影响 API。
import os
from fastapi.responses import FileResponse

FRONTEND_DIST = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "dist"))

if os.path.isdir(FRONTEND_DIST) and os.path.exists(os.path.join(FRONTEND_DIST, "index.html")):
    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_frontend(full_path: str):
        """
        前端资源 + SPA 回退（必须注册在所有 /api 路由之后，靠注册顺序保证 API 优先）：
          - /assets/xxx.js 等真实文件 → 直接返回文件
          - /monitor、/stock/000001 等前端路由 → 回退 index.html（Vue Router 接管）
        """
        if full_path:
            file = os.path.join(FRONTEND_DIST, full_path)
            # 防目录穿越：解析后必须仍在 dist 内
            if (os.path.realpath(file).startswith(os.path.realpath(FRONTEND_DIST))
                    and os.path.isfile(file)):
                return FileResponse(file)
        return FileResponse(os.path.join(FRONTEND_DIST, "index.html"))
else:
    print("[main] 未找到 frontend/dist（单进程全栈模式未启用；"
          "如需启用：cd frontend && npm run build 后重启）")
