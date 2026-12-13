-- ================================================================
--  数据库 Schema（SQLite / PostgreSQL 兼容）
-- ================================================================
--  注意：
--    - 不使用 AUTOINCREMENT（PostgreSQL 不支持）
--    - INTEGER PRIMARY KEY 在 SQLite 中自动递增，PostgreSQL 用 SERIAL
--    - 时间戳默认值使用 CURRENT_TIMESTAMP（两者都支持）
-- ================================================================

-- ── 快讯模块 ──

CREATE TABLE IF NOT EXISTS flash_news (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    time TEXT NOT NULL,
    cluster TEXT,
    hot TEXT,
    important INTEGER DEFAULT 0,
    is_pushed INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS flash_analyses (
    id SERIAL PRIMARY KEY,
    time TEXT NOT NULL,
    model TEXT,
    clusters_json TEXT,
    output_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flash_reviews (
    id SERIAL PRIMARY KEY,
    phase TEXT NOT NULL,
    markdown TEXT NOT NULL,
    signals_json TEXT,
    time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flash_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ── 宏观历史 ──

CREATE TABLE IF NOT EXISTS macro_history (
    id SERIAL PRIMARY KEY,
    time TEXT NOT NULL,
    data_json TEXT NOT NULL
);

-- ── 宏观每日快照（早盘锁定，按日期归档） ──

CREATE TABLE IF NOT EXISTS macro_daily (
    date TEXT PRIMARY KEY,
    data_json TEXT NOT NULL
);

-- ── 回测历史日线（东财回填，幂等） ──

CREATE TABLE IF NOT EXISTS backtest_prices (
    id SERIAL PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL DEFAULT 0,
    UNIQUE(code, date)
);

-- ── ETF 收盘 ──

CREATE TABLE IF NOT EXISTS etf_close (
    id SERIAL PRIMARY KEY,
    date TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    holdings_json TEXT NOT NULL,
    UNIQUE(date)
);

-- ── 信号跟踪 ──

CREATE TABLE IF NOT EXISTS etf_signals (
    id TEXT PRIMARY KEY,
    etf_name TEXT NOT NULL,
    direction TEXT NOT NULL,
    trend TEXT,
    support TEXT,
    resistance TEXT,
    status TEXT NOT NULL DEFAULT 'waiting',
    entry_condition_json TEXT,
    stop_loss TEXT,
    take_profit TEXT,
    entry_price REAL,
    exit_price REAL,
    profit REAL,
    is_win INTEGER,
    source TEXT,
    reasoning TEXT,
    validation_json TEXT,
    tech_score INTEGER,
    tech_grade TEXT,
    position_json TEXT,
    entries_json TEXT,
    exits_json TEXT,
    expire_reason TEXT,
    last_checked_price REAL,
    created_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS etf_price_history (
    id SERIAL PRIMARY KEY,
    etf_name TEXT NOT NULL,
    date TEXT NOT NULL,
    price REAL NOT NULL,
    timestamp TEXT,
    UNIQUE(etf_name, date)
);

-- ── 战法选股 ──

CREATE TABLE IF NOT EXISTS strategy_results (
    id SERIAL PRIMARY KEY,
    strategy_name TEXT NOT NULL,
    scan_date TEXT NOT NULL,
    count INTEGER DEFAULT 0,
    results_json TEXT NOT NULL,
    UNIQUE(strategy_name, scan_date)
);

-- ── 模拟盘（纸面交易）──

CREATE TABLE IF NOT EXISTS paper_positions (
    id SERIAL PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    entry_price REAL,
    fill_price REAL,
    fill_date TEXT,
    stop_loss REAL,
    target_price REAL,
    shares INTEGER,
    cost REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    exit_price REAL,
    exit_date TEXT,
    -- ★ 2026-10-18：**exit_price 所属交易日**（exit_date 由它回填）。
    --   原先 exit_date 写"平仓动作发生的日子"，而价格常来自别的交易日 K 线
    --   ⇒ 9/46 笔"退出价落在当日 [low,high] 之外"（物理上不可能成交）。
    exit_price_date TEXT,
    exit_reason TEXT,
    pnl_pct REAL,
    pnl_amount REAL,
    is_win INTEGER,
    fill_note TEXT,
    confirmation_json TEXT,
    created_at TEXT NOT NULL,
    closed_at TEXT,
    UNIQUE(strategy_name, code, signal_date)
);

CREATE TABLE IF NOT EXISTS paper_account (
    id INTEGER PRIMARY KEY,
    initial_capital REAL NOT NULL DEFAULT 100000,
    realized_pnl REAL NOT NULL DEFAULT 0,
    peak_equity REAL,
    cooldown_until TEXT,
    risk_frozen INTEGER DEFAULT 0,
    updated_at TEXT
);

-- 风控事件审计（PLAN_PAPER_RISK.md：G1-G4 触发记录 + 企微推送底稿）
CREATE TABLE IF NOT EXISTS paper_risk_events (
    id SERIAL PRIMARY KEY,
    time TEXT NOT NULL,
    event_type TEXT NOT NULL,
    code TEXT,
    message TEXT
);

CREATE TABLE IF NOT EXISTS strategy_watch (
    id SERIAL PRIMARY KEY,
    strategy_name TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    entry_price REAL,
    stop_loss REAL,
    target_price REAL,
    added_date TEXT,
    extra_json TEXT,
    UNIQUE(strategy_name, code)
);

-- ── 信号跟踪（完整状态 JSON 快照）──

CREATE TABLE IF NOT EXISTS tracking_state (
    id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ── 调度状态 ──

CREATE TABLE IF NOT EXISTS schedule_state (
    task TEXT PRIMARY KEY,
    done_date TEXT NOT NULL
);

-- ── 全市场行情收盘快照（盘后/周末免刷新 + _valid_codes 持久化）──
-- 单行存储（key 固定 'latest'）：每个交易日收盘后由调度器写入。
-- 盘后/周末/重启后直接从快照恢复内存缓存，避免 2-4 分钟全量扫描。
-- stocks_json 约 4000 只股票全字段（~1MB），valid_codes_json 为有效代码列表。
CREATE TABLE IF NOT EXISTS market_snapshot (
    key TEXT PRIMARY KEY,
    stocks_json TEXT NOT NULL,
    valid_codes_json TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    -- ★ 2026-10-14：**数据所属交易日**（YYYY-MM-DD）。saved_at 是"写入时刻"，
    --   而快照也可能在凌晨/夜间被写（冷启动 bootstrap：内容 = 上一交易日收盘）
    --   ⇒ 只标 saved_at 会把"昨天的数据"显示成"今天凌晨的行情"（用户报障）。
    --   老行该列为 NULL ⇒ 读取侧回退 saved_at[:10]。
    data_date TEXT
);

-- ── 市场底确认清单（★ 2026-10-18，纯观察器，**不产生任何买卖信号**）──
-- 五条判据每日打分：国家队公告（人工）/ 成交地量 / 创业板周线止跌 / 涨跌比连续转暖 / 美债+油价缓和。
-- 预登记声明见 `app/policy_bottom_watch.py` 模块头：不改分数、不进闸门、不碰模拟盘准入。
-- checklist_json = 逐条判定明细（含 insufficient 标记：**缺失 ≠ 不满足**）。
CREATE TABLE IF NOT EXISTS policy_bottom_watch (
    date TEXT PRIMARY KEY,
    checklist_json TEXT NOT NULL,
    n_checked INTEGER,
    n_total INTEGER,
    -- 达成数"首次跨过 4/5"的标记（推送闸；同日重跑不重复推）
    crossed_4 INTEGER DEFAULT 0,
    manual_nation_team INTEGER DEFAULT 0,
    manual_note TEXT,
    manual_at TEXT,
    created_at TEXT
);

-- ── 用户表 ──

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ── 用户数据（跨设备同步，按 user_id 隔离）──

CREATE TABLE IF NOT EXISTS user_watchlist (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    target_price REAL,
    note TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, code)
);

CREATE TABLE IF NOT EXISTS user_trade_plans (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    buy_price REAL NOT NULL,
    stop_loss REAL NOT NULL,
    target REAL NOT NULL,
    reason TEXT DEFAULT '',
    expected TEXT DEFAULT '',
    status TEXT DEFAULT 'waiting',
    hit_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    -- ★ 2026-09-25（交易方法论落地计划 A4）：**结构化触发条件** ——
    --   框架要的是"盘前写预案、盘中不临场"：光有买价/止损/目标三个数字，
    --   盘中仍要靠人判断"今天该不该动"。这几列把**触发条件本身**写进计划，
    --   由 plan_trigger_loop 每 60s 比对行情并推送 ⇒ 到点只需执行，不需再判断。
    --   plan_type: trial 试仓 / add 加仓 / target 兑现 / stop 认错（决定文案与仓位提示）
    --   trigger_high_open: 高开试仓阈值（%）—— 开盘涨幅 ≥ 该值即提示试仓
    --   trigger_volume_break: 放量过价（价格）—— 现价上穿且当日涨幅 ≥1% 即提示
    plan_type TEXT DEFAULT 'trial',
    trigger_high_open REAL,
    trigger_volume_break REAL
);

CREATE TABLE IF NOT EXISTS user_portfolio (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    shares REAL NOT NULL,
    cost REAL NOT NULL,
    note TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, code)
);

-- ── 索引优化 ──

CREATE INDEX IF NOT EXISTS idx_flash_news_time ON flash_news(time DESC);
CREATE INDEX IF NOT EXISTS idx_flash_analyses_time ON flash_analyses(time DESC);
CREATE INDEX IF NOT EXISTS idx_flash_reviews_phase ON flash_reviews(phase, time DESC);
CREATE INDEX IF NOT EXISTS idx_macro_history_time ON macro_history(time DESC);
CREATE INDEX IF NOT EXISTS idx_etf_close_date ON etf_close(date DESC);
CREATE INDEX IF NOT EXISTS idx_etf_signals_status ON etf_signals(status);
CREATE INDEX IF NOT EXISTS idx_etf_signals_etf ON etf_signals(etf_name);
CREATE INDEX IF NOT EXISTS idx_etf_price_etf_date ON etf_price_history(etf_name, date);
CREATE INDEX IF NOT EXISTS idx_strategy_results_name ON strategy_results(strategy_name, scan_date DESC);
CREATE INDEX IF NOT EXISTS idx_strategy_watch_name ON strategy_watch(strategy_name);

-- 战法回测结果
CREATE TABLE IF NOT EXISTS strategy_backtest (
    id SERIAL PRIMARY KEY,
    strategy_name TEXT NOT NULL,
    backtest_date TEXT NOT NULL,
    stats_json TEXT NOT NULL,
    trades_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(strategy_name, backtest_date)
);
CREATE INDEX IF NOT EXISTS idx_strategy_backtest_name ON strategy_backtest(strategy_name, backtest_date DESC);
CREATE INDEX IF NOT EXISTS idx_user_watchlist_uid ON user_watchlist(user_id);
CREATE INDEX IF NOT EXISTS idx_user_trade_plans_uid ON user_trade_plans(user_id);
CREATE INDEX IF NOT EXISTS idx_user_portfolio_uid ON user_portfolio(user_id);

-- ── 矛盾扫描引擎（三层矛盾模型：L1预期差 / L2行为背离 / L3信息断层）──
-- 每日由调度器收盘后自动扫描，也支持手动触发。
CREATE TABLE IF NOT EXISTS contradictions (
    id SERIAL PRIMARY KEY,
    date TEXT NOT NULL,
    level TEXT NOT NULL CHECK(level IN ('L1','L2','L3')),
    type TEXT NOT NULL,                 -- 矛盾类型标识，如 index_vs_breadth
    severity TEXT NOT NULL CHECK(severity IN ('minor','obvious','severe')),
    persistence INTEGER DEFAULT 1,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence_json TEXT NOT NULL,        -- 结构化证据（JSON字符串）
    signal TEXT,                        -- 交易含义
    resolved INTEGER DEFAULT 0,         -- 0/1
    resolved_note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(date, type)
);
CREATE INDEX IF NOT EXISTS idx_contradictions_date ON contradictions(date DESC);
CREATE INDEX IF NOT EXISTS idx_contradictions_level ON contradictions(level, severity);

-- 矛盾扫描每日 LLM 解读报告
CREATE TABLE IF NOT EXISTS contradiction_reports (
    date TEXT PRIMARY KEY,
    markdown TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ── 个股 → 行业板块映射（东财细分行业，含嵌套层级链）──
-- 用途：给评分引擎算"个股相对所属板块的强弱"（板块分化因子）。
-- 东财只提供"板块→成分股"正向查询，没有反查接口，故本地反建映射表。
-- 注意：东财行业是嵌套多级的（000912 同属 氮肥 ⊂ 农化制品 ⊂ 基础化工），
--       所以除主行业（最细层）外，还存从细到粗的完整层级链。
CREATE TABLE IF NOT EXISTS stock_industry (
    code TEXT PRIMARY KEY,              -- 股票代码
    name TEXT NOT NULL,                 -- 股票名称
    main_industry TEXT NOT NULL,        -- 主行业（最细层，如"氮肥"）
    main_industry_code TEXT NOT NULL,   -- 主行业板块代码（如 BK1432）
    industry_chain TEXT NOT NULL,       -- 层级链 JSON，从细到粗 ["氮肥","农化制品","基础化工"]
    industry_codes TEXT NOT NULL,       -- 对应板块代码链 JSON
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stock_industry_main ON stock_industry(main_industry);

-- 映射表元信息（全量构建时间 / 板块数 / 覆盖股票数）
CREATE TABLE IF NOT EXISTS industry_map_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ── 板块每日快照（积累板块历史序列，供板块分化/动量因子用）──
-- 一次 get_sectors + 一次 get_sector_flow 就能覆盖全部板块（每天仅 2 次请求），
-- 行业约 100 个 + 概念约 300 个 ≈ 400 行/交易日。
-- ★ 只存东财数据源：新浪降级的板块代码是 new_xxx，混进来会让同一板块出现
--   两个 key，历史序列断裂。东财不可用时宁可跳过（封禁通常只几小时到几天）。
CREATE TABLE IF NOT EXISTS sector_daily (
    date TEXT NOT NULL,              -- 交易日 YYYY-MM-DD
    kind TEXT NOT NULL,              -- industry 行业 / concept 概念
    code TEXT NOT NULL,              -- 板块代码（东财 BK1206）
    name TEXT NOT NULL,              -- 板块名称
    change_pct REAL DEFAULT 0,       -- 板块涨跌幅%
    turnover_rate REAL DEFAULT 0,    -- 换手率%
    up_count INTEGER DEFAULT 0,      -- 上涨家数
    down_count INTEGER DEFAULT 0,    -- 下跌家数
    leader TEXT DEFAULT '',          -- 领涨股名称
    leader_change_pct REAL DEFAULT 0,-- 领涨股涨幅%
    net_inflow REAL DEFAULT 0,       -- 主力净流入（元）
    net_inflow_pct REAL DEFAULT 0,   -- 主力净流入占比%
    UNIQUE(date, kind, code)
);
CREATE INDEX IF NOT EXISTS idx_sector_daily_code ON sector_daily(code, date DESC);
CREATE INDEX IF NOT EXISTS idx_sector_daily_date ON sector_daily(date DESC, kind);

-- ── A股财务数据（成长/质量因子的数据源）──
-- 数据源：东财 F10 主要财务指标（datacenter-web 域名，与 push2 实时行情域名独立）
-- 季度更新（财报披露后），全市场拉取约 27 页 / 11 秒。
--
-- ★ notice_date（公告日期）必须存：回测时要用它判断"当时是否已披露"。
--   2026中报的报告期是 6-30，但 8-29 才公告 —— 若 7 月就用它回测等于偷看未来，
--   回测收益会虚高。查询一律走 get_finance_asof(code, date)。
--
-- ★ 一季报/三季报字段缺失明显（实测 ROE 缺失约 17%），所以这些列允许 NULL，
--   且**不能把 NULL 当 0**——"未披露"和"ROE为0"是完全不同的含义。
CREATE TABLE IF NOT EXISTS stock_finance (
    code TEXT NOT NULL,              -- 股票代码
    name TEXT NOT NULL,              -- 股票名称
    report_date TEXT NOT NULL,       -- 报告期（2026-06-30）
    report_type TEXT,                -- 年报/中报/一季报/三季报
    notice_date TEXT,                -- ★ 公告日期（防未来函数）
    revenue NUMERIC,                 -- 营业总收入（元）
    profit NUMERIC,                  -- 归母净利润（元）
    revenue_yoy REAL,                -- 营收同比%
    profit_yoy REAL,                 -- 净利同比%
    roe REAL,                        -- ROE（加权）%
    roe_deduct REAL,                 -- ROE（扣非）%
    debt_ratio REAL,                 -- 资产负债率%
    gross_margin REAL,               -- 毛利率%
    net_margin REAL,                 -- 净利率%
    eps REAL,                        -- 每股收益
    bps REAL,                        -- 每股净资产
    updated_at TEXT,
    UNIQUE(code, report_date)
);
CREATE INDEX IF NOT EXISTS idx_stock_finance_code ON stock_finance(code, report_date DESC);
CREATE INDEX IF NOT EXISTS idx_stock_finance_notice ON stock_finance(notice_date DESC);

-- ── 市场热点追踪：LLM 精判缓存（2026-12-13；纯观察器，不进决策链）──
-- ★ 关键词关联是确定性主路径（零网络）；本表只存**用户手动触发**的 LLM 精判结果。
--   model 进主键 ⇒ 换模型不冲掉旧结论；重跑同 (hotspot,news,model) 幂等覆盖。
CREATE TABLE IF NOT EXISTS hotspot_news_links (
    hotspot_key TEXT NOT NULL,
    news_id TEXT NOT NULL,
    link_type TEXT,              -- policy / corporate / industry
    lead_days INTEGER,           -- 热点首现日 - 快讯日（正=快讯在前=前兆）
    evidence TEXT,
    model TEXT NOT NULL,
    created_at TEXT,
    PRIMARY KEY (hotspot_key, news_id, model)
);
