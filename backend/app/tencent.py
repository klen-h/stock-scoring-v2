"""
================================================================================
【文件作用】腾讯行情数据源 + 内存缓存层
================================================================================

整个后端的"数据来源"。它做的事：
  1. 从腾讯财经公开接口（qt.gtimg.cn）抓取 A股实时行情、K线数据
  2. 把全量 A股行情缓存到内存，供 /api/score/batch 等批量接口使用
  3. 对外暴露函数（get_stock / get_kline / search_stocks 等）供路由调用

数据源说明：
  - 腾讯的接口返回的是一段文本（不是标准 JSON），形如：
      v_sz000001="51~平安银行~000001~10.5~10.3~..."
    每个字段用 ~ 分隔，第 N 个字段对应固定含义（价格、成交量、PE 等）。
    所以代码里有大量 data[3]、data[37] 这种"按下标取字段"的操作。
================================================================================
"""

import requests, json, time, threading, os
from datetime import datetime, timedelta

# requests 是 Python 最常用的 HTTP 客户端，类似前端的 axios
# 这里用 Session() 复用 TCP 连接，性能更好（类似 axios.create() 复用连接池）
_session = requests.Session()
# ★★ 2026-12-02（用户贴 CI 日志：`[WAF] K线请求被拦截 000001，全局冷却 120s`
#   ⇒ 10 个战法全部 `skipped_waf` ⇒ `scanned=0` ⇒ 整批日批失败）：
#   原 UA 是 **`"Mozilla/5.0"`（只有前缀）** —— 真实浏览器 UA 后面必然跟着
#   `(Windows NT ...) AppleWebKit/... Chrome/xxx Safari/...`，**这个是爬虫特征里最经典的一条**。
#   腾讯 WAF 一次 501 就全局冷却 120s，在 CI（数据中心 IP）上尤其容易被判。
#   ⇒ 补齐完整 UA + Referer/Accept-Language（正常访问 `gu.qq.com` 的浏览器都会带）。
#   ⚠️ 这只影响腾讯接口；东财/新浪等各自有自己的 session，不受牵连。
_session.headers.update({
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    "Referer": "https://gu.qq.com/",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "keep-alive",
})


# ===== A股代码表（静态生成）=====
# 临时屏蔽的板块：在此集合中的代码前缀将被排除出全量代码池。
# 恢复方法：从集合中删掉对应前缀即可（无需改其他代码）。
#
# ★★ 2026-09-29 解屏蔽（A1）：原为 `{"688","300","301"}`，注释自陈"暂时屏蔽"，
#   但实测该屏蔽造成**全市场行情缓存只覆盖沪深主板 3236 只** ⇒ 系统性缺口：
#     沪主板 1703 只/5381 亿 ｜ 深主板 1494 只/4555 亿 ｜
#     创业板 1408 只/4142 亿（屏蔽）｜ 科创板 617 只/2453 亿（屏蔽）
#     ⇒ **家数缺 36%、成交额缺 40%**（数据源：本地全市场库 9/24 实测）。
#   受影响指标（全部"偏低/漏算"方向）：涨跌家数、两市成交额、涨停/跌停家数
#     （漏双创——而那是涨停主力）、行业成交额占比、coach `_breadth()` ⇒ `gate_add` 判据、
#     `market_tail_snapshot`（尾盘承接基线）。
#   ★ 技术前提已验证：腾讯对 300/301/688 返回完整价量额
#     （实测 sz300750 宁德时代 / sz301004 嘉益股份 / sh688981 中芯国际 / sh688111 金山办公）。
#   ★ 成本实测（memory 2026-09-29）：行情缓存内存 7.1MB → 12.1MB（可忽略，OOM 元凶是
#     `backtest_prices` 232MB 缓存，非此处）；腾讯 80 只/批 0.07s → 0.23s
#     ⇒ 41 批 → 70 批/轮（120s 一轮）⇒ 每轮约 16s，可接受。
#   ⚠️ **仍未纳入**：① **北交所**（`_build_stock_pool` 未生成其号段；347 只、成交额仅占 1%
#     ⇒ 号段稀疏、枚举成本高，收益低，另议）；② **价格数据源**（`backtest_prices` 仅 841 只、
#     全为主板）⇒ 双创股票**有行情、无 K 线**：战法/评分会"空扫"（读不到数据即跳过，
#     不报错、不崩，但也不产生信号）—— 这是 A2（数据源扩容）待办，需要架构调整。
DISABLED_PREFIXES = set()

# 是否过滤 ST/*ST 风险警示股（退市风险股不进入行情缓存/榜单）。
# ST 股票名称特征：以 ST、*ST、SST、S*ST 开头（S=未完成股改）。
# 设为 False 即可恢复。注意：手动按代码查个股(get_stock)不受影响，仅影响缓存/榜单。
EXCLUDE_ST = True

def _is_disabled(code: str) -> bool:
    """判断某只股票代码是否属于被屏蔽的板块（被屏蔽则不进入代码池）"""
    return any(code.startswith(p) for p in DISABLED_PREFIXES)

def _is_st_stock(name: str) -> bool:
    """
    判断是否为 ST 风险警示股。
    腾讯返回的名称可能带空格（如 "ST 平能"），先去空格再判断前缀。
    中文股名里基本不会出现连续的 "ST" 字母，所以前缀匹配足够可靠。
    """
    if not EXCLUDE_ST or not name:
        return False
    clean = name.replace(' ', '').upper()
    return (clean.startswith('ST') or
            clean.startswith('*ST') or
            clean.startswith('SST') or
            clean.startswith('S*ST'))

def _build_stock_pool():
    """
    生成全A股"可能"的代码列表。

    A股代码是有规则的（不同板块代码段不同）：
      深市主板：000xxx
      创业板：  300xxx / 301xxx   ← 当前被 DISABLED_PREFIXES 屏蔽
      沪市主板：600xxx ~ 605xxx
      科创板：  688xxx            ← 当前被 DISABLED_PREFIXES 屏蔽

    注意：这里生成的是"所有可能的代码"，里面有很多空号（不存在的股票），
    后续请求腾讯时会过滤掉（price==0 视为无效）。

    临时屏蔽某板块：把它的代码前缀加入顶部 DISABLED_PREFIXES 集合即可，
    行情列表 / 评分排行 / 搜索 都会自动排除（不影响手动按代码查个股）。
    """
    codes = []
    # 深市主板 000001-005999
    for i in range(1, 6000):
        codes.append(("sz", f"{i:06d}"))   # f"{i:06d}" 把数字补零到 6 位，如 1 → "000001"
    # 创业板 300001-301999（被屏蔽时跳过）
    for i in range(300001, 302000):
        codes.append(("sz", f"{i:06d}"))
    # 沪市主板 600000-605999
    for i in range(600000, 606000):
        codes.append(("sh", f"{i:06d}"))
    # 科创板 688001-688999（被屏蔽时跳过）
    for i in range(688001, 689000):
        codes.append(("sh", f"{i:06d}"))
    # 统一过滤被屏蔽的板块
    return [(mkt, code) for (mkt, code) in codes if not _is_disabled(code)]

# 模块级变量（import 时执行一次，后续复用）：
# _ALL_CODES：所有 (市场前缀, 代码) 的元组列表
_ALL_CODES = _build_stock_pool()
# _CODE_TO_PREFIX：{代码: 市场前缀} 的映射表，方便后续通过代码反查市场
# 类比 JS：const codeToPrefix = Object.fromEntries(allCodes)
_CODE_TO_PREFIX = {}
for _prefix, _code in _ALL_CODES:
    _CODE_TO_PREFIX[_code] = _prefix


def _pool_from_fuyao() -> list:
    """fuyao 真实代码表 → `[(prefix, code)]`；不可用返回 `[]`（调用方回退猜测池）。

    ★★ 2026-10-28（阶段 1）：`_build_stock_pool()` 是"深 5999 + 创业板 1999 + 沪 6000 +
      科创板 999"的**猜测代码段** ≈ 14997 个候选，其中约 9400 个是空号（不存在）。
      全量扫描要 150 批（2~4 分钟），且向腾讯打大量不存在的代码（WAF 风险）。
      实测 fuyao `meta/tickers/list?asset_type=a-share&limit=10000` **一次请求 5579 只**
      真实代码（含创业板/科创板/北交所）⇒ 全量 **70 批**，空号请求归零。

    ⚠️ 只用于**全量扫描**（盘前 / `_valid_codes` 为空 / 手动 force）；日常增量仍走
      `_valid_codes`。切换后 `_valid_codes` 会从 3236 只涨到约 5000 只（覆盖北交所/双创），
      增量批数随之从 41 → 约 63 —— 这是"口径变完整"的代价，需要观察请求量与内存。
    """
    try:
        from app import fuyao
        if not fuyao.enabled():
            return []
        tk = fuyao.tickers()
        if not tk:
            return []
        global _CODE_TO_PREFIX
        out = []
        for code, it in tk.items():
            ex = str(it.get("exchange") or "").lower()
            if ex not in ("sh", "sz", "bj"):
                continue
            if _is_disabled(code):
                continue
            out.append((ex, code))
            # 补齐前缀表：北交所(4/8/920xxx)、创业板 301xxx 等**不在**猜测段里，
            # 缺了会让 `get_stock`/`portfolio_radar` 反查出错前缀（默认按 sh 处理 → 404）。
            if _CODE_TO_PREFIX.get(code) != ex:
                _CODE_TO_PREFIX[code] = ex
        if out:
            print(f"[tencent] 代码池改用 fuyao 真实代码表: {len(out)} 只"
                  f"（替代 {len(_ALL_CODES)} 个猜测候选）")
        return out
    except Exception as e:
        print(f"[tencent] fuyao 代码池获取失败（回退猜测池）: {str(e)[:80]}")
        return []


# ===== 缓存 =====

# 全局缓存字典。因为全量 A股有几千只，每次请求都拉一遍腾讯会很慢，
# 所以把行情数据缓存起来，定期（60秒）刷新一次。
#
# 结构说明（类比 JS 对象）：
#   _cache = {
#     stocks: { "000001": {行情数据}, "000002": {...}, ... },  # 缓存的行情
#     last_update: 1700000000,       # 上次刷新的 Unix 时间戳（秒）
#     data_ts: 1700000000,           # ★ **这批行情数据自身的时刻**（见下方语义说明）
#     from_snapshot: False,          # ★ True=来自收盘快照（盘后/周末，数据是上一交易日的）
#     lock: <threading.Lock 对象>    # 线程锁，防止并发刷新冲突
#   }
#
# ★★ 2026-09-25：`last_update` 与 `data_ts` **必须分开** —— 它们语义不同，
#   混用会**谎报数据新鲜度**（真实踩过）：
#     · `last_update` = **缓存被填充的时刻**。`restore_market_snapshot` 会故意把它设为
#       当前时间（注释："标记为新鲜，避免 overview 误判过期"）⇒ 它**不是**数据时间。
#     · `data_ts`     = **数据自身的产生时刻**。实时刷新 = 抓取时刻；快照恢复 = 快照的
#       `saved_at`。消费者要显示"数据截至"必须用这个。
#   ⚠️ 实例：休市日恢复 09-24 收盘快照时，`last_update` 是 09-25 17:48，
#     调用方若直接显示它，就会把**昨天的收盘数据标成今天 17:48** —— 用户据此决策会踩坑。
#
# threading.Lock 是 Python 的互斥锁：
#   多个 HTTP 请求同时进来时，防止它们同时触发刷新（会重复请求、浪费资源）。
#   类似前端"防抖/节流"，但这里是为了线程安全。
_cache = {"stocks": {}, "last_update": 0, "data_ts": 0.0, "from_snapshot": False,
          "data_date": None,          # ★ 2026-10-14：**数据所属交易日**（YYYY-MM-DD）
          "lock": threading.Lock()}

# ★★ 2026-11-27（用户："持仓状态一直卡在行情 09:37"）：
#   `refresh_all_stocks` 有**三条静默退出路径**（内存高压跳过 / 刷新不完整 /
#   异常），它们都 `return 旧缓存` 且**不更新 `last_update`**，也不留任何可查询的痕迹。
#   线上实测：11-27 09:37:59 之后 11 小时零成功刷新，手动 force 触发 180s 也无变化，
#   而 `refresh-status` 只能回答"上次成功是什么时候"，**回答不了"为什么没成功"**。
#   ⇒ 记录每次尝试的结果，由 `/api/market/refresh-status` 暴露。
#   （与本项目 11-24 的"盘前占位包假 0"同一教训：静默失效比错数据更难查。）
_refresh_state = {
    "last_attempt_ts": 0.0,     # 最近一次**尝试**刷新（不论成败）
    "last_result": "",          # ok / skip_mem / incomplete / error / cooling
    "last_detail": "",          # 人话原因（含数字）
    "fail_streak": 0,           # 连续"没拿到新数据"的次数（ok 归零）
    "last_ok_ts": 0.0,          # 最近一次成功写入缓存
}


def _mark_refresh(result: str, detail: str = "") -> None:
    """记录一次刷新尝试的结果（供 `/market/refresh-status` 暴露，便于现场定位）。"""
    _refresh_state["last_attempt_ts"] = time.time()
    _refresh_state["last_result"] = result
    _refresh_state["last_detail"] = (detail or "")[:200]
    if result == "ok":
        _refresh_state["fail_streak"] = 0
        _refresh_state["last_ok_ts"] = time.time()
    elif result in ("skip_mem", "incomplete", "error"):
        _refresh_state["fail_streak"] = int(_refresh_state.get("fail_streak") or 0) + 1


def _parse_ts(v) -> float:
    """把快照 `saved_at`（ISO 字符串 / 数字时间戳）转成 Unix 秒；无法解析返回 0.0。"""
    try:
        if v is None:
            return 0.0
        if isinstance(v, (int, float)):
            return float(v)
        from datetime import datetime as _dt
        return _dt.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0
BATCH_SIZE = 80  # 每次请求腾讯最多放多少只股票（腾讯单次上限约 100，留余量用 80）

# 有效代码缓存：首次全量扫描后，记住哪些代码是真实存在的（price>0）。
# 后续刷新只请求这些有效代码，跳过 8000+ 个空号，速度提升约 3 倍。
# 后端重启后丢失（首次仍需全量扫描）。
# 全量扫描由 force=True 触发（前端"手动刷新"按钮），用于发现新上市股票。
_valid_codes = []  # [(prefix, code), ...] 有效代码列表


def _is_trading_hours() -> bool:
    """当前是否为 A 股交易时段（北京时间工作日 9:30-15:00）。轻量判断，不依赖外部模块。"""
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone(timedelta(hours=8)))
    if now.weekday() >= 5:  # 周末
        return False
    t = now.hour * 100 + now.minute
    return 930 <= t <= 1500

# K线专用缓存：避免短时间内重复请求同一只股票（详情页 + 评分精算都会调 get_kline）
# 结构：{ "code|period": {"data": [...], "ts": 1700000000} }
# 盘中 TTL 较短（90秒），保证趋势健康度等技术指标能及时反映盘中变化；
# 非交易时段回落到 5 分钟（数据不再变化，无需频繁请求）。
KLINE_CACHE = {}
KLINE_CACHE_TTL = 300          # 非交易时段默认 5 分钟
KLINE_CACHE_TTL_TRADING = 60   # 盘中缩短到 60 秒（与持仓刷新节奏同步）

# ── K线缓存磁盘持久化 ──
# 后端重启（--reload）会清空内存，导致重新拉取全部K线 → 触发腾讯WAF限流。
# 持久化到磁盘后，重启时从文件恢复缓存，大幅减少重启后的K线请求量。
_KLINE_CACHE_FILE = os.path.join(os.path.dirname(__file__), "..", "kline_cache.json")
_KLINE_CACHE_SAVE_INTERVAL = 60  # 磁盘写入间隔（秒），避免频繁写文件
_kline_cache_last_save = 0
_kline_cache_dirty = False  # 标记是否有未持久化的变更

# ══ ★★ 2026-11-02：K 线缓存的**容量上限**（Render 500MB 实例反复 OOM 的根因）══
# 【实测成本】tracemalloc 量得：484 根日线 ≈ **0.13 MB**（每根约 280 字节，dict 结构）。
#   ⇒ 300 只 × 1 种 count ≈ 39MB；300 只 × 3 种 ≈ 117MB；800 只 × 3 种 ≈ 312MB。
# 【为什么会无限涨】`KLINE_CACHE[cache_key] = ...` 原来是**只写不淘汰**；
#   `cache_key` 又含 `count`（同一只票 30/120/500/750 各存一份）；
#   盘中 TTL 从 300s 降到 60s ⇒ 开盘后重拉密度×5，条目线性堆积。
#   线上磁盘缓存文件曾达 **51MB**（≈1200 条 ≈ 120~150MB 常驻），
#   叠加全市场刷新的新旧两份 dict、快照、涨停池，峰值直逼 500MB。
# 【上限怎么定】按"总根数"而不是"条数"：条数无法区分 30 根和 750 根的条目，
#   按根数才能直接换算成内存（30 万根 × 280B ≈ 84MB），且与环境变量可调。
#   淘汰策略 = **最旧优先（按 ts）**，与 TTL 语义一致：旧的本来就要重拉。
_KLINE_CACHE_MAX_BARS = int(os.environ.get("KLINE_CACHE_MAX_BARS") or 300000)
_KLINE_BARS_TOTAL = [0]      # 用 list 装可变整数（避免 global 到处写）

# ── WAF 全局限流状态 ──
# 腾讯WAF触发后（HTTP 501），需要暂停所有K线请求一段时间。
# _waf_blocked_until: 在此时间戳之前，所有K线请求直接返回缓存（或空）。
_waf_blocked_until = 0
_WAF_COOLDOWN = 120  # WAF触发后冷却120秒


def waf_cooldown_left() -> float:
    """WAF 冷却剩余秒数（0 = 未冷却）。

    ★ 2026-10-27（用户批准）：供扫描层**显式跳过并标记**。原实现拿不到 K 线时返回空
      list，上层 `save_scan_result(key, [])` 把「被限流」写成「0 只信号」，与「真的没信号」
      混为一谈 —— 污染信号统计与回测样本（铁律：宁可标记缺失，不可伪装成 0）。
    """
    return max(0.0, float(_waf_blocked_until) - time.time())


def _is_stale_kline(klines: list) -> bool:
    """
    K线是否"跨交易日陈旧"（最后一根早于最近交易日）。

    ★ 为什么必须校验：WAF 冷却期会直接返回过期缓存（好过被封），但扫描任务
      拿到的是上一交易日的收盘数据 —— 实测 15:40 扫描单阳不破，因 WAF 冷却
      期间命中 08-28 缓存，16 个信号全部基于陈旧数据（而晚些扫描的战法冷却
      已过、拿到 08-31）。宁可返回空让上层跳过，也不能用错日期的数据出信号。

    收益方：战法扫描/撤退提醒/评分精算所有走 get_kline 的地方。
    """
    if not klines:
        return True
    last = (klines[-1] or {}).get("date") or ""
    if not last:
        return True
    try:
        d = datetime.strptime(last, "%Y-%m-%d").date()
    except ValueError:
        return True
    # ★ 2026-11-09（BK-48 收口）：naive `datetime.now()` 在 UTC 部署的 Render 上
    #   收盘后约 8h 内把上一交易日 K 线判"新鲜"（08-28/08-31 信号事故同款口径）
    #   ⇒ 改北京时间（与文件内其他时间戳口径一致）。
    from app.flash.rules import beijing_now
    now = beijing_now()
    # 15:00 后当日数据应已更新；15:00 前允许停在上一交易日
    ref = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    for _ in range(5):          # 跳过周末（节假日按工作日近似，保守）
        if ref.weekday() < 5:
            break
        ref -= timedelta(days=1)
    return d < ref


def _evict_kline_cache(tag: str = "runtime") -> int:
    """把 `KLINE_CACHE` 裁到 `_KLINE_CACHE_MAX_BARS` 以内：**最旧优先淘汰**。

    ★ 为什么淘汰是安全的：这些条目本来就只是"防重复请求"的短期缓存，
      TTL 一到同样要重拉 ⇒ 淘汰最旧 = 提前让它过期，**不会产生任何错误数据**
      （下一次调用正常回源）。这与"释放别人的业务缓存"是两回事，
      不违反 `mem_guard` 那条"绝不主动清理缓存"的纪律。
    ★ 为什么按"总根数"而非"条数"：30 根与 750 根的成本差 25 倍，
      按条数限额会出现"条数达标、内存却超标"。
    """
    if _KLINE_BARS_TOTAL[0] <= _KLINE_CACHE_MAX_BARS:
        return 0
    before_bars, before_n = _KLINE_BARS_TOTAL[0], len(KLINE_CACHE)
    order = sorted(KLINE_CACHE, key=lambda k: (KLINE_CACHE.get(k) or {}).get("ts", 0))
    n = 0
    for k in order:
        if _KLINE_BARS_TOTAL[0] <= _KLINE_CACHE_MAX_BARS or len(KLINE_CACHE) <= 1:
            break
        _KLINE_BARS_TOTAL[0] -= len((KLINE_CACHE.get(k) or {}).get("data") or [])
        KLINE_CACHE.pop(k, None)
        n += 1
    print(f"[kline_cache] evict {n} entries ({tag}): "
          f"{before_n}->{len(KLINE_CACHE)} 条  {before_bars}->{_KLINE_BARS_TOTAL[0]} 根 "
          f"(~{_KLINE_BARS_TOTAL[0] * 0.00028:.0f}MB)")
    return n


def _load_kline_cache():
    """从磁盘加载K线缓存（启动时调用一次）"""
    global KLINE_CACHE
    try:
        if os.path.exists(_KLINE_CACHE_FILE):
            with open(_KLINE_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            # 过滤掉超过24小时的旧缓存条目
            now = time.time()
            KLINE_CACHE = {
                k: v for k, v in data.items()
                if now - v.get("ts", 0) < 86400
            }
            _KLINE_BARS_TOTAL[0] = sum(len(v.get("data") or []) for v in KLINE_CACHE.values())
            print(f"[启动] K线缓存从磁盘恢复: {len(KLINE_CACHE)} 条 / "
                  f"{_KLINE_BARS_TOTAL[0]} 根 / 约 {_KLINE_BARS_TOTAL[0] * 0.00028:.0f} MB")
            # ★ 2026-11-02：文件可能比上限还大（历史版本无上限地写盘）⇒ 恢复时就裁到预算内
            _evict_kline_cache(tag="load")
        else:
            print("[启动] 无K线缓存文件，将从零开始")
    except Exception as e:
        print(f"[启动] K线缓存加载失败: {e}，将从零开始")


def _save_kline_cache(force=False):
    """将K线缓存持久化到磁盘（有写入间隔控制，避免频繁IO）"""
    global _kline_cache_last_save, _kline_cache_dirty
    now = time.time()
    if not force and not _kline_cache_dirty:
        return
    if not force and now - _kline_cache_last_save < _KLINE_CACHE_SAVE_INTERVAL:
        return
    try:
        # ★ 原子写入：先写 .tmp 再 os.replace。
        #   直接写目标文件时，多进程并发（调度器 + 手动重扫脚本）或进程被杀会留下
        #   半截 JSON，下次启动解析失败 → 缓存整份丢失、重启后重拉全量K线触发WAF
        #   （实测 51MB 缓存文件损坏：Expecting ':' delimiter at char 51526343）。
        #   原子替换保证文件要么是旧版、要么是完整新版，不会是半写状态。
        tmp_path = f"{_KLINE_CACHE_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(KLINE_CACHE, f, ensure_ascii=False)
        os.replace(tmp_path, _KLINE_CACHE_FILE)
        _kline_cache_last_save = now
        _kline_cache_dirty = False
    except Exception as e:
        print(f"K线缓存持久化失败: {e}")


# 模块加载时恢复K线缓存
_load_kline_cache()


def _fetch_tencent(codes_str: str, timeout: int = 10) -> dict:
    """
    从腾讯获取行情的核心函数。

    参数：
      codes_str: 股票代码字符串，多个用逗号分隔，如 "sh000001,sz000002"
      timeout:   超时秒数

    返回：
      { qt_code: {股票信息dict}, ... }
      例如 { "sh000001": {code:"000001", name:"上证指数", price:3100, ...} }

    腾讯接口格式说明：
      URL: https://qt.gtimg.cn/q=sh000001,sz000002
      返回（纯文本，多行用 ; 分隔）：
        v_sh000001="1~上证指数~000001~3100.5~...";
        v_sz000002="51~万科A~000002~9.8~...";
      每行里，引号内的内容用 ~ 分隔成字段数组，字段含义是固定的（按下标取）。
    """
    url = f"https://qt.gtimg.cn/q={codes_str}"
    r = _session.get(url, timeout=timeout)
    result = {}
    # r.text 是原始文本。先去掉首尾空白，再按 ; 切分成多行
    for line in r.text.strip().split(";"):
        line = line.strip()
        # 空行或没有 ~ 的行（无效数据）直接跳过
        if not line or '~' not in line:
            continue
        try:
            # 一行形如：v_sh000001="1~上证指数~..."
            # split("=")[0] → "v_sh000001"，再去掉 "v_" 前缀 → "sh000001"（即 qt_code）
            qt_code = line.split("=")[0].replace("v_", "")
            # split('"')[1] 取引号之间的内容，即 "1~上证指数~..." 这部分
            # 再按 ~ 切分成字段数组
            data = line.split('"')[1].split('~')
            # 字段数不足 50 说明数据残缺，跳过（市值/ PB 字段在 44~46）
            if len(data) < 50:
                continue
            # 解析各字段。data[N] 对应固定含义（参考腾讯协议）
            # 用 data[3] if data[3] else 0 防止空字符串导致 float() 报错
            price = float(data[3]) if data[3] else 0
            prev_close = float(data[4]) if data[4] else 0
            result[qt_code] = {
                "code": data[2],                # 股票代码（如 "000001"）
                "name": data[1],                # 股票名称（如 "平安银行"）
                "price": price,                 # 最新价
                "prev_close": prev_close,       # 昨收价
                "open": float(data[5]) if data[5] else 0,      # 今开
                "high": float(data[41]) if data[41] else 0,    # 最高
                "low": float(data[42]) if data[42] else 0,     # 最低
                "change_amt": float(data[31]) if data[31] else 0,   # 涨跌额
                "change_pct": float(data[32]) if data[32] else 0,   # 涨跌幅 %
                "volume": float(data[6]) if data[6] else 0,         # 成交量（手）
                "amount_wan": float(data[37]) if data[37] else 0,   # 成交额（万元）
                "amount": float(data[37]) * 10000 if data[37] else 0,  # 成交额（元）
                "turnover_rate": float(data[38]) if data[38] else 0,   # 换手率 %
                "pe": float(data[39]) if data[39] else 0,   # 市盈率 PE
                "pb": float(data[46]) if data[46] else 0,   # 市净率 PB（data[40] 实测为空，正确字段是 46）
                "amplitude": float(data[43]) if data[43] else 0,   # 振幅 %
                # 注意：腾讯接口 data[44]/data[45] 单位是亿元（实测：招行 44=8024.66 亿）；
                # data[57] 实为成交额（万元）、data[58] 无效，早期误用已修正。
                # 内部统一存为万元（×10000），下游 ÷10000 转亿的逻辑无需改动。
                "market_cap": float(data[45]) * 10000 if data[45] else 0,  # 总市值（万元）
                "float_cap": float(data[44]) * 10000 if data[44] else 0,   # 流通市值（万元）
                # ★★ 2026-10-08（P0 字段扩展：为「单股实时异动分析」补数据底座）
                #   下标**全部经真值实测核对**（本项目踩过 44/45/46 含义与单位错的坑，
                #   绝不按文档下标抄）。实测样本 万科A：昨收 4.26 / 收 4.06 / 跌 4.69%：
                #     [47] 4.69 = 昨收×1.10  ⇒ 涨停价 ✓
                #     [48] 3.83 = 昨收×0.90  ⇒ 跌停价 ✓
                #     [49] 0.86              ⇒ 量比（当日缩量，与"跌 4.69% 无放量"自洽）✓
                #     [50] 53275             ⇒ 委差(手)：买五档 7647+10644+34641+17564+16272
                #                                = 86768，卖五档 7927+4854+10057+6074+4581
                #                                = 33493，差 = 53275 **完全吻合** ✓
                #     [51] 4.14 = 成交额元/成交量股 = 3048906401/735739400 = 4.144 ⇒ 均价 ✓
                #   ⚠️ `limit_up/limit_down` 是**顺带发现的真值**：现有 `stock_anomalies`
                #      用 `9.8 <= change_pct <= 10.1` 判涨停 —— ST(±5%) 与创业板/科创板
                #      (±20%) 会**误判/漏判**；有真值价后可直接比价（消费者按需改，
                #      本次只加字段不动任何判定，保持 P0 提交"零行为变化"）。
                "limit_up": float(data[47]) if data[47] else 0,       # 涨停价
                "limit_down": float(data[48]) if data[48] else 0,     # 跌停价
                "volume_ratio": float(data[49]) if data[49] else 0,   # 量比（1=与近5日同期均量持平）
                "bid_diff": float(data[50]) if data[50] else 0,       # 委差（手，买五档−卖五档）
                "avg_price": float(data[51]) if data[51] else 0,      # 当日成交均价（现价 vs 均价=强弱）
            }
        except (IndexError, ValueError, TypeError):
            # 任何解析异常都跳过这一行（不影响其他股票）
            continue
    return result


# ★ 2026-10-26（BK-01）：请求路径触发刷新的**单飞闸**——冷启动 2-4 分钟的全量扫描期间，
#   30s 轮询的 N 个并发请求会各自 add_task 排队（tencent._cache["lock"] 被串行持有，
#   任务在线程池里堆成串行长队）⇒ 进程内合并为一次。
# ★★ 2026-10-26（审查 P1 修）：第一版是"**丢弃**"（在跑就直接 return）——但调用方
#   `strategies/backtest.py:86` / `flash/scheduler.py:1195` 是「缓存空 → 刷新 → 读缓存」，
#   冷启动窗口内会读到**空池**。现改为"**等它跑完再返回**"（不排队、不丢弃）：
#     · 非强制：`Event.wait(超时)` 等 owner 完成，然后返回缓存；
#     · 强制（手动刷新）：等完再自己跑一次（语义仍是"我要新数据"）；
#     · 僵死兜底：owner 卡超过 `_REFRESH_STALE_SEC` 视为死锁，允许接管
#       （原版标志一旦卡住就永久 True ⇒ 行情永久停更，且无任何日志）。
_REFRESH_INFLIGHT = {"running": False, "ts": 0.0, "event": None, "owner": None}
_REFRESH_GATE = threading.Lock()
_REFRESH_STALE_SEC = 600     # 僵死判定：全量扫描正常 2~4 分钟
_REFRESH_WAIT_SEC = 300      # 非 owner 最长等待


def refresh_all_stocks(force: bool = False, _dedupe: bool = True):
    """
    刷新全量 A股行情缓存。

    参数：
      force: True 表示强制刷新（忽略 60 秒冷却 + 触发全量扫描）

    速度优化（有效代码缓存）：
      - 首次（_valid_codes 为空）：全量扫描所有 12000 个候选代码（慢，~2-4分钟）
        扫描后把有效代码（price>0）记入 _valid_codes
      - 后续非强制刷新：只请求 _valid_codes 里的代码（~4000 只，快 3 倍）
      - force=True（手动刷新按钮）：重新全量扫描，用于发现新上市股票

    这样既保证日常刷新快，又能在手动刷新时发现新股（IPO）。
    代价：后端重启后首次仍需全量扫描（_valid_codes 是内存缓存）。
    """
    # ★ 2026-11-27：**入口即记时间戳**（不写 last_result）。若调用进来但卡在
    #   `_cache["lock"]` 上，`last_attempt_ts` 会持续更新而 `last_result` 不推进
    #   ⇒ "进来了但走不完"= 持锁卡死；两者都不动 = 根本没被调用。
    _refresh_state["last_attempt_ts"] = time.time()
    if not _dedupe:
        return _refresh_all_stocks_inner(force)

    waited = None
    owner = object()          # ★ owner token：只有真正的 owner 才能清标志/唤醒等待者
    with _REFRESH_GATE:
        now = time.time()
        if _REFRESH_INFLIGHT["running"]:
            age = now - float(_REFRESH_INFLIGHT["ts"] or 0)
            if age > _REFRESH_STALE_SEC:
                print(f"[tencent] 刷新僵死 {age:.0f}s ⇒ 允许接管（原标志强制清除）")
                old = _REFRESH_INFLIGHT.get("event")
                if old is not None:
                    old.set()     # 别让等旧 owner 的线程白等到超时
                _REFRESH_INFLIGHT["running"] = False
                _REFRESH_INFLIGHT["owner"] = None
            else:
                waited = _REFRESH_INFLIGHT["event"]
        if waited is None:
            _REFRESH_INFLIGHT["running"] = True
            _REFRESH_INFLIGHT["ts"] = now
            _REFRESH_INFLIGHT["event"] = threading.Event()
            _REFRESH_INFLIGHT["owner"] = owner

    if waited is not None:
        ok = waited.wait(timeout=_REFRESH_WAIT_SEC)
        if not ok:
            print(f"[tencent] 等待在跑刷新超时 {_REFRESH_WAIT_SEC}s ⇒ 返回当前缓存")
            return _cache["stocks"]
        if not force:
            return _cache["stocks"]
        # 强制刷新：等完再自己跑一次（不与自己并发）
        with _REFRESH_GATE:
            _REFRESH_INFLIGHT["running"] = True
            _REFRESH_INFLIGHT["ts"] = time.time()
            _REFRESH_INFLIGHT["event"] = threading.Event()
            _REFRESH_INFLIGHT["owner"] = owner

    try:
        return _refresh_all_stocks_inner(force)
    except Exception as e:
        _mark_refresh("error", f"{type(e).__name__}: {e}")
        raise
    finally:
        with _REFRESH_GATE:
            # ★ 只有自己仍是 owner 才复位：并发 force 路径换过 owner 时，
            #   旧 owner 的 finally 不能把新 owner 的"在跑"状态清掉（审查 P1-②）
            if _REFRESH_INFLIGHT.get("owner") is owner:
                _REFRESH_INFLIGHT["running"] = False
                _REFRESH_INFLIGHT["owner"] = None
                ev = _REFRESH_INFLIGHT.get("event")
                if ev is not None:
                    ev.set()      # 唤醒所有等待者


def _refresh_all_stocks_inner(force: bool = False):
    # ★★ 2026-10-27（P0 修复，缺失的 global）：本函数在下方会 `_valid_codes = valid_found`
    #   重建有效代码池。**没有 `global` 时它在编译期就是局部变量**，后果是：
    #     ① `force=False`（**盘中增量路径**）求值 `force or not _valid_codes` 时，
    #        局部名尚未赋值 ⇒ `UnboundLocalError` ⇒ 刷新 100% 失败。而
    #        `stock_cache_refresh_loop` 只打一行 print（日志一滚就没了）⇒ 表现为
    #        「行情缓存冻结在某个收盘快照」——这正是 `scheduler.py:262-266` 记录的那起
    #        09-24 事故的形态（缓存冻结、09-28 全天刷新都没成功）。
    #     ② `force=True`（全量）虽能跑完，但重建结果只写局部变量，模块级 `_valid_codes`
    #        永远为空 ⇒ 下一轮又是全量扫描（150 批），且增量路径继续崩。
    global _valid_codes
    # ★★ 2026-10-28（内存护栏）：本函数每轮都会**新建 3236 项 dict 再整体替换**旧缓存
    #   ⇒ 替换那一刻新旧各一份（瞬时双份）。内存吃紧时再叠这一下就会触发 OOM，
    #   然后重启 → 恢复快照 → 再刷新，形成"越紧越扫"的循环（今早 9:44 的锯齿）。
    #   ⇒ 高压（默认 ≥70%）时**跳过本轮**，保留旧缓存（读路径不受影响），下一轮再试。
    from app.mem_guard import guard
    if guard("refresh_all_stocks"):
        # ★ 2026-11-27：这是**静默退出**路径之一（内存高压时每轮都跳过，
        #   `last_update` 永不前进 ⇒ 界面显示"行情 09:37"却毫无提示）。
        _mark_refresh("skip_mem", "内存高压跳过（保留旧缓存，下一轮再试）")
        return _cache.get("stocks") or {}
    with _cache["lock"]:   # with 语法：进入时自动加锁，退出时自动释放（类似 try-finally）
        # 冷却判断：未强制且 60 秒内刷新过 → 直接返回旧数据
        if not force and time.time() - _cache["last_update"] < 60:
            return _cache["stocks"]

        # 决定本次扫描的代码池：
        #   force=True 或 _valid_codes 为空 → 全量扫描（发现新股）
        #   否则 → 增量扫描（只请求已知有效代码，跳过空号）
        do_full_scan = force or not _valid_codes
        if do_full_scan:
            # ★ 2026-10-28（阶段 1）：全量优先用 fuyao 真实代码表（5579 只 → 70 批），
            #   拿不到再回退 14997 个猜测候选（150 批）。
            _fp = _pool_from_fuyao()
            scan_pool = _fp if _fp else _ALL_CODES
            pool_src = "fuyao" if _fp else "guess"
        else:
            scan_pool = _valid_codes
            pool_src = "valid"
        mode = "全量" if do_full_scan else "增量"
        print(f"[{datetime.now().strftime('%H:%M:%S')}] 开始{mode}刷新行情... "
              f"({len(scan_pool)} 个代码, pool={pool_src})")

        stocks = {}
        valid_found = []  # 记录本次发现的有效代码（用于更新 _valid_codes）
        total = len(scan_pool)
        for i in range(0, total, BATCH_SIZE):
            batch = scan_pool[i:i + BATCH_SIZE]   # 切片取这一批（最多 80 只）
            codes_str = ",".join(f"{p}{c}" for p, c in batch)
            try:
                data = _fetch_tencent(codes_str, timeout=15)
                for qt_code, info in data.items():
                    # 三重过滤：price>0（有效）+ 非 ST 股 + 名称非空
                    if (info["price"] > 0
                            and not _is_st_stock(info.get("name", ""))
                            and info.get("name")):
                        stocks[info["code"]] = info
                        # 记录有效代码的前缀（用于增量扫描）
                        prefix = qt_code.replace(info["code"], "")
                        valid_found.append((prefix, info["code"]))
            except Exception as e:
                print(f"  批次 {i // BATCH_SIZE} 失败: {e}")
            # 每 10 批打印一次进度
            if i % (BATCH_SIZE * 10) == 0 and i > 0:
                print(f"  进度: {i}/{total}, 已获取 {len(stocks)} 只")

        # ★★ 2026-10-27（新股盲区修复配套护栏）：**全量扫描可能因批次失败而不完整**。
        #   150 批里若有若干批超时，`stocks` / `valid_found` 会偏小，而本函数会
        #   `_cache["stocks"] = stocks` 整体替换 + 重建 `_valid_codes`
        #   ⇒ 一次网络抖动就能把池子永久缩小，涨跌家数/成交额同步腰斩且仍标记为「实时」。
        #   真实退市不可能一天减少 10% ⇒ 低于旧池 90% 一律判为「扫描不完整」，保留旧缓存。
        # ★★ 2026-11-07（BK-49 收口）：护栏从「仅全量路径」扩到**增量路径**——
        #   增量刷新所有批次失败 ⇒ stocks={} ⇒ 此前无护栏路径直接 `_cache["stocks"] = {}`
        #   整体替换 ⇒ >2 分钟网络故障即清空全站行情（BACKLOG BK-49 原案）。
        #   「宁陈旧勿清空」语义对两条路径同等成立；冷启动（旧池为空）不受影响。
        _old_n = len(_cache.get("stocks") or {})
        _incomplete = bool(_old_n and len(stocks) < _old_n * 0.9)
        if _incomplete:
            _pct = len(stocks) / max(_old_n, 1) * 100
            _mark_refresh("incomplete",
                          f"{mode}仅 {len(stocks)}/{_old_n} 只（{_pct:.0f}%，"
                          f"pool={pool_src}，低于 90%）⇒ 保留旧缓存")
            print(f"[tencent] {'全量扫描' if do_full_scan else '增量刷新'}仅得 "
                  f"{len(stocks)} 只（旧池 {_old_n} 只，低于 90%）"
                  f"⇒ 判定刷新不完整，**保留旧缓存**（宁陈旧勿清空，不覆盖池与有效代码）")
            return _cache["stocks"]

        # 全量扫描后更新有效代码缓存（增量扫描不需要更新，因为池子已经是有效代码）
        if do_full_scan and valid_found:
            _valid_codes = valid_found
            print(f"  有效代码缓存已建立: {len(_valid_codes)} 只")

        _cache["stocks"] = stocks
        _cache["last_update"] = time.time()
        # ★ 实时抓取 ⇒ 数据时刻 = 抓取时刻；且不再是快照数据（见 _cache 结构注释）
        _cache["data_ts"] = _cache["last_update"]
        _cache["from_snapshot"] = False
        _cache["data_date"] = _price_date_now()      # ★ 数据所属交易日（展示层用）
        # ★★ 2026-10-08（P0）：搭车记录"涨速采样点"（腾讯快照无涨速字段，只能自算）
        _record_speed(stocks)
        _mark_refresh("ok", f"{mode}刷新 {len(stocks)} 只（pool={pool_src}）")
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {mode}刷新完成: {len(stocks)} 只股票")
        return stocks


# ================================================================
#  涨速自算（P0 新增，2026-10-08）—— 腾讯快照**没有涨速字段**，只能自己采样算
# ================================================================
# 【为什么搭车而不是再拉一个分时接口】
#   分时接口要新增外部依赖 + 缓存 + 回源治理（WAF/egress 风险，本项目吃过教训）。
#   而 `refresh_all_stocks` **本来就每 ~2 分钟把全市场刷一遍**（调度器
#   `stock_cache_refresh_loop` 每 120s 触发，函数内另有 60s 冷却）⇒ 搭车采样
#   **零额外请求**。
# 【采样落点为什么必须在 `refresh_all_stocks`、不能在 `_fetch_tencent`】
#   `restore_market_snapshot()` 会把**收盘快照**灌进 `_cache["stocks"]`，而时间戳是
#   "现在"（注释：故意标记为新鲜）⇒ 若在解析层采样，**快照会被当成"当前真实价格"
#   记进序列** ⇒ 涨速立刻失真（这正是本项目"缓存冻结"类事故的同款形态）。
#   放在刷新函数里 ⇒ 快照恢复路径天然不经过 ⇒ 安全。
# 【采样密度与容差】实际约 2 分钟一个点 ⇒ `speed_5min` 可算（3 个点），
#   `speed_1min` 基本恒为 None —— **算不出就返回 None，绝不拿 0 冒充"平盘"**
#   （本项目铁律：缺数据 None 不填 0；0 会被下游读成"无涨速"）。
_SPEED_CACHE = {}          # {code: [[ts, price], ...]}，每只最多 32 点（列表够用，免 import）
_SPEED_KEEP_SEC = 6 * 60   # 序列保留 6 分钟（够算 5 分钟涨速）
_SPEED_MIN_GAP_SEC = 20    # 两次采样最小间隔（防单票被高频轮询刷成密集噪声）
_SPEED_MAX_POINTS = 32     # 每只保留点数（20s × 32 ≈ 10.6 分钟，内存 ~18MB@5000只）
_SPEED_MIN_COVER = 0.6     # 窗口覆盖度下限：历史不足 60% 就判"算不出"


def _record_speed(stocks: dict, min_gap: float = None,
                  max_points: int = None) -> None:
    """把本轮刷新的价格记进涨速序列（**仅盘中**；非交易时段不采样）。

    ★ 2026-11-29（用户："腾讯的接口做不到秒级吗"）：加 `min_gap` / `max_points` 参数。
      原因：原全市场刷新 ~120s 一个点 ⇒ `speed_1min` 恒为 None（覆盖不足）。
      盯盘页现在每 **3 秒**拉一次快照批量（`watch_radar.quotes()`），
      那条路径传 `min_gap=3, max_points=120`（3s × 120 = 6 分钟，正好等于 _SPEED_KEEP_SEC）
      ⇒ `speed_1min` 真正可算。
      全市场路径**仍用默认 20s/32 点**：5000 只若都升到 120 点，列表内存会从
      ~18MB 涨到 ~67MB，而涨速榜本来只要分钟级，不值这个代价。
    """
    try:
        from app.flash import rules as _rules          # 局部 import：避免与 flash 循环依赖
        if not _rules.get_china_market_status().get("is_open"):
            return                                     # 收盘/午休：不采样，避免隔夜跳变
    except Exception:
        return                                         # 判不出是否盘中 ⇒ 宁可不采样
    gap = _SPEED_MIN_GAP_SEC if min_gap is None else max(1.0, float(min_gap))
    cap = _SPEED_MAX_POINTS if max_points is None else max(8, int(max_points))
    now = time.time()
    for code, s in (stocks or {}).items():
        price = float(s.get("price") or 0)
        if price <= 0:
            continue
        dq = _SPEED_CACHE.get(code)
        if dq is None:
            dq = _SPEED_CACHE[code] = []
        if dq and now - dq[-1][0] < gap:
            continue                                   # 采样过密（同一窗口内被多次调用）
        dq.append([now, price])
        if len(dq) > cap:
            del dq[:-cap]
        while dq and now - dq[0][0] > _SPEED_KEEP_SEC:
            dq.pop(0)


def speed_pct(code: str, minutes: int = 5):
    """近 `minutes` 分钟涨速（%）。**数据不足返回 None**（不返回 0 冒充"平盘"）。"""
    dq = _SPEED_CACHE.get(code)
    if not dq or len(dq) < 2:
        return None
    now = time.time()
    span = minutes * 60
    if now - dq[0][0] < span * _SPEED_MIN_COVER:
        return None                                    # 序列还没覆盖够一个窗口
    target = now - span
    base = None
    for ts, p in dq:
        if ts <= target + 30:                          # 容差 30s（采样间隔 ~120s）
            base = p                                   # 取"最接近窗口起点"的采样（越近越准）
    if not base or base <= 0:
        return None
    try:
        return round((dq[-1][1] / base - 1) * 100, 2)
    except ZeroDivisionError:
        return None


# ================================================================
#  收盘快照持久化（盘后/周末免刷新 + _valid_codes 跨重启恢复）
# ================================================================
# 背景：全市场首次全量扫描需 2-4 分钟，但 A 股数据仅盘中有时效性。
#   方案 A：交易日收盘后把全量行情存快照，盘后/周末直接恢复，不再扫描。
#   方案 C：快照同时存 _valid_codes，重启后增量刷新（~4000 只）而非全量（12000 只）。
# 存储用数据库（跨 Render 部署持久；文件会被清空）。

def _price_date_now() -> str:
    """行情数据**所属交易日**（YYYY-MM-DD）——与 `routers/market._price_date()` 同规则：
    交易日且已过 9:15 ⇒ 今天；否则 ⇒ 最近已完成交易日（凌晨/盘前拿到的就是它的收盘价）。

    ★ 2026-10-14（用户报"今日盘面定稿显示昨天的数据"）：`data_ts`（抓取/写入时刻）不足以
      表达"数据是哪天的" —— 凌晨 bootstrap 写的快照 saved_at 是凌晨，内容却是上一交易日
      收盘 ⇒ 展示层必须用本函数的返回值（快照落库时一并存入 `market_snapshot.data_date`）。
    """
    try:
        from app.flash import rules as _rules
        now = _rules.beijing_now()
        if _rules.is_trading_day(now) and (now.hour * 100 + now.minute) >= 915:
            return now.strftime("%Y-%m-%d")
        return str(_rules.latest_completed_trading_day(now))[:10]
    except Exception:
        return ""


def save_market_snapshot() -> bool:
    """把当前内存缓存的全量行情 + _valid_codes 存为收盘快照（调度器收盘后调用）。"""
    try:
        from app.flash import store
    except Exception as e:
        print(f"[snapshot] 无法导入 store: {e}")
        return False
    stocks = _cache.get("stocks", {})
    if not stocks:
        print("[snapshot] 缓存为空，跳过快照保存")
        return False
    # ★ 2026-10-14：一并落"数据所属交易日"（缓存里已有则用它，避免与展示口径不一致）
    ok = store.save_market_snapshot(stocks, _valid_codes,
                                    data_date=_cache.get("data_date") or _price_date_now())
    if ok:
        print(f"[snapshot] 收盘快照已保存: {len(stocks)} 只股票 + {len(_valid_codes)} 个有效代码")
    return ok


def restore_market_snapshot(restore_stocks: bool = True, _snap: dict = None) -> bool:
    """从数据库收盘快照恢复内存状态（启动时调用；`_snap` 供调用方复用已读到的快照）。

    无论何时都恢复 _valid_codes（方案 C：让重启后的刷新走增量而非全量）。
    仅当 restore_stocks=True（盘后/周末）时才恢复全量行情——盘中恢复昨日收盘数据会误导。
    返回是否成功恢复了全量行情。
    """
    try:
        from app.flash import store
    except Exception as e:
        print(f"[snapshot] 无法导入 store: {e}")
        return False
    global _valid_codes
    # ★★ 2026-10-28（内存护栏）：整份快照（5257 只 ≈ 8MB JSON → 100~200MB dict）是本进程
    #   **最大的一次性分配**，也是"重启后立刻又被杀"的关键一环。
    #   高压时**降级为只恢复 `_valid_codes`**（0.86MB，且是增量刷新的关键），
    #   不灌 stocks —— 行情缓存等内存回落后的第一轮刷新自己会填。
    if restore_stocks:
        from app.mem_guard import guard
        if guard("restore_market_snapshot"):
            restore_stocks = False
    snap = _snap if _snap is not None else store.load_market_snapshot()
    if not snap:
        print("[snapshot] 无收盘快照，首次将全量扫描")
        return False
    # _valid_codes 总是恢复（重启后增量刷新的关键）
    vc = snap.get("valid_codes") or []
    if vc:
        _valid_codes = [(p, c) for p, c in vc]
    if restore_stocks and snap.get("stocks"):
        with _cache["lock"]:
            _cache["stocks"] = snap["stocks"]
            _cache["last_update"] = time.time()   # 标记为新鲜，避免 overview 误判过期
            # ★★ 2026-09-25：必须**另外**记下数据真实时刻 —— `last_update` 上面被故意
            #   设成"现在"，它表达的是"缓存可用"，**不是"数据是这时候的"**。
            #   消费方（如大小盘风格的 as_of）用 data_ts + from_snapshot 才能诚实标注。
            _cache["data_ts"] = _parse_ts(snap.get("saved_at"))
            _cache["from_snapshot"] = True
            # ★★ 2026-10-14（用户报"今日盘面定稿显示昨天的数据"）：另记**数据所属交易日**——
            #   saved_at 是写入时刻（快照可能在凌晨/夜间被写，内容却是上一交易日收盘），
            #   只标 saved_at 会把"昨天的数据"显示成"今天 04:32 的行情"。
            #   老快照（无该列）回退 saved_at 的日期部分。
            _cache["data_date"] = (str(snap.get("data_date") or "")[:10]
                                   or str(snap.get("saved_at") or "")[:10] or None)
        print(f"[snapshot] 已从收盘快照恢复行情: {len(snap['stocks'])} 只 "
              f"(快照时间 {snap.get('saved_at')} / 数据日 "
              f"{_cache.get('data_date') or '未知'})")
        # ★ 2026-09-29：**陈旧快照告警**（真事故）：线上从数据包恢复了 **09-24** 的收盘快照，
        #   而 09-28 整个交易日的盘中刷新都没成功 ⇒ 行情缓存两天不动，interface/卡片显示的
        #   "现价/今日/持仓盈亏"全是 09-24 的，而时点用的是"请求时刻"⇒ 用户看不出是旧数据。
        #   这里把「数据日 vs 期望日」直接打进日志（启动时唯一能自证的地方）。
        #   ★ 2026-10-14 修正：比较对象从 saved_at（写入时刻）改为 **data_date（数据所属
        #     交易日）** —— 用写入时刻会把"凌晨写的昨日快照"误判成新鲜（真事故的隐藏形态）。
        #   期望口径：今天（交易日 9:15 后）或最近已完成交易日 —— 与 `_price_date()` 一致。
        try:
            from app.flash.rules import (beijing_now as _bj_now, is_trading_day as _is_td,
                                         latest_completed_trading_day as _lctd)
            _day = str(_cache.get("data_date") or str(snap.get("saved_at") or "")[:10] or "?")
            _now = _bj_now()
            _expect = (_now.strftime("%Y-%m-%d")
                       if (_is_td(_now) and (_now.hour, _now.minute) >= (9, 15))
                       else str(_lctd())[:10])
            if _day != _expect:
                print(f"[snapshot] [WARN] 恢复的快照**不是最近交易日**: 数据日 {_day} / "
                      f"期望 {_expect} ⇒ 行情已陈旧，等盘中刷新覆盖；"
                      f"若长时间不变，查 stock_cache_refresh_loop 的失败日志")
        except Exception:
            pass
        return True


def sync_snapshot_if_newer() -> bool:
    """非交易时段：库里快照的**数据日**比内存新时采纳它。返回是否更新了内存。

    ★★ 2026-10-18（用户报"最新的快照有问题：行情 10-16 03:10 · 快照"）：
      事故形态 —— 进程在**盘后/夜间**重启，启动时恢复了当时那份快照（内容 = 上一交易日收盘，
      如 10-16 03:10 写的那份装的是 **10-15** 收盘）；随后**次日日批**又写了更新的一份
      （10-17 02:53 写、装 10-16 收盘）。
      而 `stock_cache_refresh_loop` **只在盘中刷新** ⇒ 非交易时段（周末/长假）没有任何路径
      去读新快照 ⇒ 进程两天都在用 10-15 的数据，且**陈旧巡检也看不出来**
      （巡检原先比较 data_ts 的日期，而 data_ts=写入时刻 10-16 03:10，格式化后正好命中期望日）。

    口径：只认 **`data_date`（数据所属交易日）**，字符串比较（YYYY-MM-DD 可直接比大小）。
    只在"更**新**"时采纳，绝不回退；读不到/相等/异常一律不动（fail-open，不打断主循环）。
    """
    try:
        from app.flash import store
        # ★★ 2026-10-27（内存 P0）：**先只读两列 meta** 比较数据日，确实更新才整份加载。
        #   原实现直接 `load_market_snapshot()` —— 而它命中进程缓存时**仍会 `deepcopy` 整份**
        #   （5257 只 ≈ 8MB JSON → ~200MB dict）⇒ 非交易时段本循环每 120s 深拷贝一次 200MB，
        #   RSS 冲到 100% 被 OOM 杀 → 重启再灌 → 锯齿（Render 19:30 那次爆满的真因）。
        meta = store.snapshot_meta()
    except Exception as e:
        print(f"[snapshot] 同步检查失败（忽略）: {e}")
        return False
    new_d = str(meta.get("data_date") or str(meta.get("saved_at") or "")[:10])[:10]
    cur_d = str(_cache.get("data_date") or "")[:10]
    if not new_d:
        return False
    if cur_d and new_d < cur_d:
        return False                      # 库里数据日更老 ⇒ 绝不回退
    if cur_d and new_d == cur_d:
        # ★★ 2026-11-26（用户："持仓状态一直卡在行情 13:09"）——**同日必须用时刻比较**：
        #   原逻辑 `new_d <= cur_d ⇒ return False` 只比「数据日」，粒度太粗。
        #   实测当日：内存是 13:09 盘中实时（data_date=11-26），库里 18:22 写入的
        #   收盘快照（data_date 同为 11-26）⇒ 被判"不更新"而拒绝采纳，
        #   于是 21:56 还在用 13:09 的盘中价，且 from_snapshot=False（标成"实时"）。
        #   价格差是实打实的：工行 9.19 vs 快照 9.23、高新发展 43.34 vs 44.66。
        #   三层防线因此全失效：刷新循环盘后不拉、快照同步同日拒绝、
        #   陈旧巡检也按 data_ts 的**日期**比（同日 ⇒ 不报警）。
        #   ⇒ 同日时改比「快照写入时刻」与「内存数据时刻」：
        #     18:22 > 13:09 ⇒ 采纳收盘快照；反向（盘中 13:09 > 盘前快照 08:45）
        #     则不采纳，不会用旧快照覆盖更新的实时数据。
        new_ts = _parse_ts(meta.get("saved_at"))
        cur_ts = float(_cache.get("data_ts") or 0)
        if not new_ts or (cur_ts and new_ts <= cur_ts):
            return False
    # 只有**确实更新**时才整份加载（这一次 deepcopy 是必要成本，且一天只发生 1~2 次）
    try:
        snap = store.load_market_snapshot()
    except Exception as e:
        print(f"[snapshot] 快照加载失败（忽略）: {e}")
        return False
    if not snap or not snap.get("stocks"):
        return False
    # ★ 2026-11-26：同日采纳时若仍打印"数据日 11-26 → 11-26"会让人以为没变化，
    #   改成同日显示**时刻**、跨日显示**日期**。
    _same_day = bool(cur_d and new_d == cur_d)
    if _same_day:
        _from = (time.strftime("%H:%M", time.gmtime(cur_ts + 8 * 3600))
                 if cur_ts else "空")
        _to = time.strftime("%H:%M", time.gmtime(new_ts + 8 * 3600))
    else:
        _from, _to = cur_d or "空", new_d
    print(f"[snapshot] 检测到更新的收盘快照: {_from} → {_to}"
          f"（数据日 {new_d} / saved_at={snap.get('saved_at') or meta.get('saved_at')}），采纳之")
    return restore_market_snapshot(restore_stocks=True, _snap=snap)


def get_stock(code: str) -> dict:
    """获取单只股票实时行情。code 是纯数字代码如 "000001"。"""
    # 根据代码反查市场前缀（sh/sz）；查不到则按代码首位推断（0/3 开头是深市，其余沪市）
    prefix = _CODE_TO_PREFIX.get(code, "sz" if code.startswith("0") or code.startswith("3") else "sh")
    data = _fetch_tencent(f"{prefix}{code}")
    # 取第一个（也是唯一一个）结果。data.values() 返回所有值的视图，
    # for 循环取第一个就 return，相当于 JS 的 Object.values(data)[0]
    for v in data.values():
        return v
    return {}


def get_stocks_batch(codes: list) -> list:
    """批量获取股票行情。codes 是代码列表，返回行情 dict 列表。"""
    codes_str = []
    for c in codes:
        prefix = _CODE_TO_PREFIX.get(c, "sz" if c.startswith("0") or c.startswith("3") else "sh")
        codes_str.append(f"{prefix}{c}")
    data = _fetch_tencent(",".join(codes_str))
    return list(data.values())


def get_depth_batch(codes: list, timeout: int = 10) -> dict:
    """批量取**买卖五档**（盘口）。★ 2026-11-28（用户：个股分时盯盘）。

    【为什么单独一个函数】`_fetch_tencent` 只为全市场刷新服务（5260 只，每只多解析
    10 个 float 会成为热点），而五档只有**盯盘的最多 5 只**要用 ⇒ 独立函数，
    单次请求多 code（`q=sz000725,sh600000`），上游请求数 = 1。

    返回 {纯数字code: {name, price, prev_close, high, low, limit_up, limit_down,
                       avg_price, volume, amount, bid_diff,
                       bids: [[价,量手]×5], asks: [[价,量手]×5]}}

    ⚠️ 下标经实测核对（`tencent.py` 里 [50] 委差的推导已证明 [10..18]/[20..28]
       是五档量）：[9]买一价 [10]买一量 … [17]买五价 [18]买五量；
       [19]卖一价 [20]卖一量 … [27]卖五价 [28]卖五量。
    """
    if not codes:
        return {}
    parts = []
    for c in codes:
        s = str(c)
        parts.append(f"{_CODE_TO_PREFIX.get(s, 'sz' if s[:1] in ('0', '3') else 'sh')}{s}")
    try:
        r = _session.get(f"https://qt.gtimg.cn/q={','.join(parts)}", timeout=timeout)
        try:
            r.encoding = "gbk"          # 腾讯返回 GBK，不显式设会中文乱码
        except Exception:  # noqa: except_pass  编码设置失败不影响解析（仅名称可能乱码）
            pass
    except Exception as e:
        print(f"[tencent] depth fetch failed: {str(e)[:80]}")
        return {}

    def _f(a, i):
        try:
            return float(a[i]) if a[i] else 0.0
        except (IndexError, ValueError, TypeError):
            return 0.0

    out = {}
    for line in r.text.strip().split(";"):
        line = line.strip()
        if not line or "~" not in line:
            continue
        try:
            a = line.split('"')[1].split("~")
            if len(a) < 52:                     # 至少要有到 [51] 均价
                continue
            code = a[2]
            bids = [[_f(a, 9 + 2 * i), _f(a, 10 + 2 * i)] for i in range(5)]
            asks = [[_f(a, 19 + 2 * i), _f(a, 20 + 2 * i)] for i in range(5)]
            out[code] = {
                "code": code, "name": a[1],
                "price": _f(a, 3), "prev_close": _f(a, 4), "open": _f(a, 5),
                "high": _f(a, 41), "low": _f(a, 42),
                "volume": _f(a, 6), "amount": _f(a, 37) * 10000,
                "turnover_rate": _f(a, 38),
                "limit_up": _f(a, 47), "limit_down": _f(a, 48),
                "volume_ratio": _f(a, 49),
                "bid_diff": _f(a, 50), "avg_price": _f(a, 51),
                # ★ 2026-11-29：`a[30]` = 行情时间 `YYYYMMDDHHMMSS`（**精确到秒**）——
                #   用户问"腾讯做不到秒级吗"时可自证：这个字段就是秒级时间戳。
                "ts": a[30] if len(a) > 30 else "",
                "bids": bids, "asks": asks,
            }
        except (IndexError, ValueError, TypeError):
            continue
    return out


def get_stocks_batch_cached(codes: list) -> dict:
    """**只读内存缓存**取批量行情（★ 2026-10-26 新增；**不发任何外部请求**）。

    为什么要它：调度器 `stock_cache_refresh_loop` 本来就每 ~120s 把全市场刷进
    `_cache["stocks"]`（增量扫描，只请求已知有效代码）。选股工作台盘中要刷 20 只
    的涨跌幅，走 `get_stocks_batch()` 会**每次直连腾讯**（多标签页 ⇒ 请求翻倍，
    项目有 501/WAF 前车之鉴）；读内存则**上游请求恒为 0**，只花本机 CPU。

    返回 `{code: info}`，**缺失的 code 不出现在结果里**（调用方按"没有就保留原值"
    处理 —— 缺数据 ≠ 0，不拿 0 冒充平盘）。
    """
    stocks = _cache.get("stocks") or {}
    if not isinstance(stocks, dict):     # 防御：缓存被误写成 list ⇒ 视为无数据（不炸请求）
        return {}
    out = {}
    for c in codes or []:
        key = str(c)
        info = stocks.get(key)
        if info:
            out[key] = info
    return out


def cache_meta() -> dict:
    """行情内存缓存的自述（不触发刷新）：条数 / 数据时刻 / 是否来自收盘快照。

    消费方（如 `/score/batch-prices?cached=1`）**必须**看 `from_snapshot` 与
    `data_date`：休市日缓存里是**上一交易日收盘快照**，直接当"今日现价"展示会谎报。
    """
    ts = _cache.get("data_ts") or 0

    def _hhmm(v):
        if not v:
            return None
        from datetime import datetime as _dt
        from datetime import timezone as _tz
        from datetime import timedelta as _tdd
        return _dt.fromtimestamp(float(v), _tz(_tdd(hours=8))).strftime("%Y-%m-%d %H:%M:%S")

    st = _refresh_state
    return {
        "n": len(_cache.get("stocks") or {}),
        "data_ts": ts,
        "data_date": _cache.get("data_date"),
        "from_snapshot": bool(_cache.get("from_snapshot")),
        "age_sec": (round(time.time() - ts) if ts else None),
        # ★★ 2026-11-27（用户："持仓状态一直卡在行情 09:37"）：**刷新诊断三件**。
        #   原 `cache_meta` 只能回答"数据是什么时候的"，回答不了"为什么不再更新"。
        #   线上实测：09:37:59 后 11 小时零刷新，手动 force 也无效，全靠猜。
        #   `last_result` 的取值含义：
        #     ok         正常刷新
        #     skip_mem   内存高压跳过（mem_guard）—— 每轮都可能是它
        #     incomplete 拿到的只数 < 旧池 90%，护栏保留旧缓存
        #     error      抛异常（网络/WAF/解析）
        #     cooling    60s 冷却内（正常，不算失败）
        #   判读法：`last_attempt` 在前进而 `last_result` 不变 ⇒ 卡在取锁上（死锁形态）。
        "valid_codes": len(_valid_codes),
        "last_attempt": _hhmm(st.get("last_attempt_ts")),
        "last_ok": _hhmm(st.get("last_ok_ts")),
        "last_result": st.get("last_result") or "",
        "last_detail": st.get("last_detail") or "",
        "fail_streak": int(st.get("fail_streak") or 0),
    }


def get_index(code: str) -> dict:
    """
    获取指数行情（如上证指数 000001、深证成指 399001）。

    注意：指数代码和股票代码会重叠（比如 000001 既是上证指数也是平安银行），
    这里通过市场前缀区分：sh000001=上证指数，sz000001=平安银行。
    """
    prefix = "sh" if code.startswith("0") else "sz"
    data = _fetch_tencent(f"{prefix}{code}")
    for v in data.values():
        return v
    return {}


def get_kline(symbol: str, period: str = "day", start: str = "", end: str = "", count: int = 300) -> list:
    """
    获取K线数据（历史行情，用于计算技术指标、画图）。

    参数：
      symbol: 纯数字代码，股票如 "000001"，指数如 "000300"
      period: "day"日线 / "week"周线 / "month"月线
      start/end: 日期范围（留空则默认近 2 年）
      count:    返回多少根K线

    返回（K线数组，每根 K线是一个 dict）：
      [{date, open, close, high, low, volume}, ...]
    """
    global _waf_blocked_until, _kline_cache_dirty

    # 缓存命中判断：同一只股票同一周期内不重复请求
    # 盘中 TTL 缩短到 90 秒，保证趋势健康度/技术指标及时反映盘中变化
    # ★ key 必须带 count：否则 30 根的短拉取（战法/撤退提醒）会在 TTL 内
    #   污染 500 根的调用（详情页/排行精算拿到截断数据）
    cache_key = f"{symbol}|{period}|{count}"
    cached = KLINE_CACHE.get(cache_key)
    ttl = KLINE_CACHE_TTL_TRADING if _is_trading_hours() else KLINE_CACHE_TTL
    if cached and time.time() - cached["ts"] < ttl:
        return cached["data"]

    # ★★ 2026-11-12 **串标的根因修复**：`INDEX_MAP` 必须在 WAF 分支**之前**算好。
    #   事故：`key_level_watch` 里 `000905 中证500 close=8.26` / `000985 中证全指 15.99`
    #   连续多日（11-02~11-11），而真实点位是 6713 / 5207。
    #   链路：日批批量取 K 线 → 某只股票触发 501 ⇒ `_waf_blocked_until` 置位 ⇒
    #     后续 `get_kline` 全部走"冷却期用缓存"分支 ⇒ 那里用**裸 symbol** 查
    #     `scoring.kline_cache`（**个股**级缓存，只有裸 6 位代码）⇒
    #     `000905` 命中**厦门港务**、`000985` 命中**大庆华科** ⇒ 指数价被换成个股价。
    #   `000001` 之所以没坏：它排在 `INDICES` 第一位，那时 WAF 还没被触发。
    #   ⇒ 指数**绝不能**读个股缓存，冷却期宁可直接返回空（上层有东财/日批库兜底）。
    INDEX_MAP = {"000001": "sh", "399001": "sz", "399006": "sz", "000300": "sh",
                 "000905": "sh", "000688": "sh", "000985": "sh", "399986": "sz"}
    _is_idx = symbol in INDEX_MAP

    # ── WAF 全局限流保护 ──
    # 如果腾讯WAF正在冷却中，直接返回过期缓存（好过被继续封）
    if time.time() < _waf_blocked_until:
        # ★ 冷却期只能返回"当日仍新鲜"的缓存：跨交易日的旧数据会让战法扫描
        #   基于上一交易日收盘价出信号（08-28 vs 08-31 案例），宁可空也不能错
        if cached and not _is_stale_kline(cached["data"]):
            return cached["data"]
        # ★ WAF 冷却期且无内存缓存：查数据库 K 线缓存兜底（评分精算/每日刷新写回的），
        #   避免详情页/持仓页盘中拿不到 K 线（数据为近 36h 内快照，仍可画图）
        # ★★ 2026-11-12：**`and not _is_idx` 是串标的修复的关键一行** ——
        #   `kline_cache` 只存个股（裸 6 位代码），指数代码（000905/000985/000001…）
        #   与深市个股同码 ⇒ 读它会拿到完全不相干的票。指数在冷却期直接返回 []，
        #   由调用方（`_load_index_kline`）继续走东财 / 日批库兜底。
        if period == "day" and not _is_idx:
            try:
                from app.scoring.kline_cache import get_cached_klines
                db_klines = get_cached_klines(symbol)
                if db_klines and not _is_stale_kline(db_klines):
                    return db_klines
            except Exception:
                pass
        return []

    # 默认时间范围：近 2 年至今
    if not start:
        start = (datetime.now() - timedelta(days=365 * 2)).strftime("%Y-%m-%d")
    if not end:
        end = datetime.now().strftime("%Y-%m-%d")

    # 判断市场前缀 & 是否为指数
    # 指数的 K线字段名是 "day"，股票是 "qfqday"（qfq=前复权，调整历史价格使连贯）
    # ★ 2026-10-23：补 000985（中证全指）/ 399986（中证银行）——
    #   市场底清单第⑥条"强势板块补跌"需要这两个指数；不在 map 里会被当股票
    #   （qfqday 键取不到 → 永远空列表），且 000985 会被误配 sz 前缀。
    # ★ 2026-11-12：`INDEX_MAP` 已上移到函数开头（WAF 分支要用 `_is_idx`），此处复用。
    if _is_idx:
        prefix = INDEX_MAP[symbol]
        is_index = True
        kline_key = period          # 指数：取 data.sh000001.day
    else:
        prefix = _CODE_TO_PREFIX.get(symbol, "sh" if symbol.startswith("6") else "sz")
        is_index = False
        kline_key = f"qfq{period}"  # 股票：取 data.sh600000.qfqday

    # 腾讯另一个接口：web.ifzq.gtimg.cn（K线专用）
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {"param": f"{prefix}{symbol},{period},{start},{end},{count},qfq"}

    # ── 带WAF检测的重试逻辑（最多重试2次，间隔递增） ──
    for attempt in range(3):
        try:
            r = _session.get(url, params=params, timeout=15)

            # WAF检测：腾讯返回 501 表示被防火墙拦截
            if r.status_code == 501:
                _waf_blocked_until = time.time() + _WAF_COOLDOWN
                print(f"[WAF] K线请求被拦截 {symbol}，全局冷却 {_WAF_COOLDOWN}s")
                # 返回过期缓存（如果有），避免上层拿到空数据；
                # 但仅限"当日仍新鲜"的缓存（跨交易日缓存会让信号基于陈旧数据）
                if cached and not _is_stale_kline(cached["data"]):
                    return cached["data"]
                return []

            d = r.json()
            # 返回结构较深：d.data.<市场代码>.<周期key>
            # .get(...) 链式调用，任一层缺失就返回 []
            raw = d.get("data", {}).get(f"{prefix}{symbol}", {}).get(kline_key, [])
            result = []
            for item in raw:
                # 每条 K线：[日期, 开, 收, 高, 低, 成交量, ...]
                result.append({
                    "date": item[0],
                    "open": round(float(item[1]), 3),
                    "close": round(float(item[2]), 3),
                    "high": round(float(item[3]), 3),
                    "low": round(float(item[4]), 3),
                    "volume": float(item[5]),
                })
            # 只缓存有数据的结果（空结果不缓存，让下次能重试）
            if result:
                # ★ 2026-11-02：**写入即记账**（覆盖同 key 时先扣旧根数，否则会虚高）
                _old = KLINE_CACHE.get(cache_key)
                if _old:
                    _KLINE_BARS_TOTAL[0] -= len(_old.get("data") or [])
                KLINE_CACHE[cache_key] = {"data": result, "ts": time.time()}
                _KLINE_BARS_TOTAL[0] += len(result)
                _evict_kline_cache()          # 超预算就淘汰最旧的（安全：等价提前过期）
                _kline_cache_dirty = True
                _save_kline_cache()  # 有写入间隔控制，不会每次都写
                # ★ 顺手写回数据库 K 线缓存：供 WAF 冷却期兜底（详情页/持仓页）。
                #   写侧门槛：战法扫描（count=30/60/120）、撤退提醒（count=30）等短拉取
                #   禁止覆盖全量缓存，否则排行精算读到截断数据、指标失真（000833 案例）
                if period == "day":
                    try:
                        from app.scoring.kline_cache import MIN_SCORING_KLINE_COUNT, save_kline_cache
                        if len(result) >= MIN_SCORING_KLINE_COUNT:
                            save_kline_cache(symbol, symbol, result, 0)
                    except Exception:
                        pass
            return result

        except Exception as e:
            if attempt < 2:
                time.sleep(1 * (attempt + 1))  # 1s, 2s 递增
                continue
            print(f"K线获取失败 {symbol}: {e}")
            return []
    return []


def search_stocks(keyword: str) -> list:
    """
    搜索股票（按代码或名称模糊匹配）。

    策略：
      1. 优先从内存缓存里搜（快，几千只瞬间完成）
      2. 缓存为空时，回退到直接请求腾讯（仅当 keyword 是数字代码时）
    """
    stocks = _cache["stocks"]
    keyword = keyword.strip().upper()   # 转大写，让搜索不区分大小写
    results = []
    for code, info in stocks.items():
        # 代码或名称包含关键词就算命中
        if keyword in code or keyword in info.get("name", "").upper():
            results.append({"code": code, "name": info["name"]})
            if len(results) >= 20:   # 最多返回 20 条
                break
    # 缓存为空的兜底：直接拉腾讯
    if not results:
        prefix = "sz" if keyword.isdigit() and (keyword.startswith("0") or keyword.startswith("3")) else "sh"
        if keyword.isdigit():
            data = _fetch_tencent(f"{prefix}{keyword}")
            for v in data.values():
                if v["price"] > 0:
                    results.append({"code": v["code"], "name": v["name"]})
    return results
