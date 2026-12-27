"""
================================================================================
【文件作用】快讯规则层（移植自 flash-monitor/scripts/rules.js + chinaMarket.js）
================================================================================

纯函数、无 IO。包含三块：
  1. 快讯过滤/聚类常量（正则、关键词、事件簇）
  2. 市场时钟（多市场交易时段感知，全项目唯一实现）
  3. 数据质量评估（按市场时钟分级降级 LLM 可执行步骤——原项目精华设计）

移植说明：
  - 合并了原项目两份不一致的 getMarketClock（统一用 %24 正确回绕版本）
  - 中国节假日日历做成 dict，便于逐年追加
================================================================================
"""

import re
from datetime import datetime, timedelta, timezone

# 北京时间时区（所有市场时段判断都基于北京时间）
_TZ8 = timezone(timedelta(hours=8))


def beijing_now() -> datetime:
    """当前北京时间（tz-aware）。"""
    return datetime.now(_TZ8)


def beijing_now_iso() -> str:
    """当前北京时间 ISO 字符串（带 +08:00 偏移）。★ 全项目时间戳统一用它。"""
    return beijing_now().isoformat()


def to_beijing(value):
    """datetime / ISO 字符串 → 北京时间（tz-aware）；无法解析返回 None。

    ★ 2026-09-12 全链路时间统一到北京时间：此前 flash service/store 写北京时间、
      tracker 写服务器本地时间（Render 上是 UTC）、health 告警写本地时间 —— 三套混用
      导致通知管道里「事件时间 vs since」的比较要么漏报要么重复弹。
      统一读数时把**无时区标记的历史值按 UTC 解释**再换算（那批就是用本地时间=UTC 写的），
      于是新旧数据能在同一把尺子上比较，也不会因 naive/aware 混用抛 TypeError。
    """
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_TZ8)


# ================================================================
#  一、快讯过滤 / 聚类常量
# ================================================================

# 硬排除模式（正则）：标题党/客套话/与宏观无关的碎嘴
EXCLUDE_PATTERNS = [
    re.compile(r"^【金十数据整理[：:]"),
    re.compile(r"^【今日重点关注的财经数据"),
    re.compile(r"^【财料】"),
    re.compile(r"^【金十整理[：:]"),
    re.compile(r"涨\d+%.*股价再创历史新高"),
    re.compile(r"估值或升至逾\d+亿美元"),
    re.compile(r"Good afternoon", re.I),
    re.compile(r'"好好先生"', re.I),
    re.compile(r'特朗普.*"太迟先生"', re.I),
    re.compile(r"特朗普.*其他地方没人要他", re.I),
]

# 低价值关键词（包含即丢弃）
LOW_VALUE_KEYWORDS = [
    "俏皮话", "最后一次新闻发布会", '不会成为"影子主席"',
    "部署时间创纪录", "厕所也反复出现问题",
]

# 时间敏感关键词（含 '.*' 的按正则处理，其余按包含匹配）
URGENT_TIME_KEYWORDS = [
    "几小时内", "即将", "马上", "立刻", "立即",
    "倒计时", "最后期限", "最后通牒",
    "周一早上", "周二", "明天", "今晚",
    "行动开始", "行动将在", "启动.*行动",
    "几小时", "数小时内", "接下来",
]

# 宏观相关关键词（命中则放行，避免纯个股财报被误杀）
A_STOCK_KEYWORDS = [
    "原油", "油价", "石油", "WTI", "布伦特", "Brent", "EIA",
    "欧佩克", "OPEC", "页岩油", "战略储备", "储油", "管道",
    "霍尔木兹", "海峡", "油轮", "油运", "航运",
    "沙特", "阿联酋", "科威特", "伊拉克", "委内瑞拉",
    "三桶油", "中石油", "中石化", "中海油",
    "化工", "塑料", "PTA", "沥青", "化肥",
    "农业", "粮食", "种业", "种植", "养殖", "农产品", "农业法", "粮食安全",
    "大豆", "玉米", "小麦", "稻谷", "秋粮",
    "通胀", "CPI", "PPI", "美联储", "加息", "降息", "鲍威尔",
    "央行", "降准", "MLF", "LPR",
    "A股", "上证", "深证", "创业板", "沪指", "沪深300",
    "汇金", "社保基金", "国家队",
    "伊朗", "核计划", "封锁", "美伊", "中东", "战争",
    "中美", "关税", "贸易", "制裁",
    "证券", "券商", "银行", "保险", "半导体", "芯片",
    "房地产", "限购", "公积金",
]

# 事件簇定义（首个命中的簇生效，未命中 → "其他"）
# keywords 中含 '.*' 的按正则处理，其余按包含匹配
EVENT_CLUSTERS = [
    # ★ 2026-10-23：把"实际动能"簇排到最前（用户要求区分「动能 vs 口头」）。
    #   含空袭/军事行动/布雷/触雷/击落等硬词 ⇒ 先归"中东战争"；
    #   只剩口头/外交表述才落到后面的"伊朗局势"。
    #   注意：原来"伊朗局势"排在前面，几乎所有伊朗新闻都被它吃掉（"中东战争"长期 0 条）。
    {"name": "中东战争", "keywords": [
        "军事行动", "空袭", "导弹袭击", "战争爆发", "开战", "地面部队",
        "布雷", "水雷", "触雷", "击落", "以军", "真主党", "哈马斯",
        "战争授权", "战争权力法", "国会授权",
    ]},
    {"name": "原油能源", "keywords": [
        "原油", "油价", "石油", "WTI", "布伦特", "Brent",
        "EIA", "欧佩克", "OPEC", "页岩油", "战略储备",
        "霍尔木兹", "海峡", "油轮", "储油", "管道", "出口",
        "沙特", "阿联酋", "科威特", "伊拉克", "委内瑞拉",
        "三桶油", "中石油", "中石化", "中海油",
        "化工", "塑料", "PTA", "沥青", "化肥", "油运",
    ]},
    {"name": "伊朗局势", "keywords": [
        "伊朗", "核计划", "封锁", "特朗普.*伊朗", "美伊", "伊美", "哈梅内伊",
        "铀浓缩", "制裁", "最后通牒",
    ]},
    {"name": "美联储利率", "keywords": [
        "美联储", "FOMC", "利率决议", "维持利率", "降息", "加息", "鲍威尔", "沃什",
    ]},
    {"name": "美联储人事", "keywords": [
        "沃什", "美联储主席提名", "参议院", "米兰", "哈玛克", "卡什卡利",
    ]},
    {"name": "黄金贵金属", "keywords": [
        "黄金", "增持黄金", "世界黄金协会", "白银", "央行购金",
    ]},
    # ★★ 2026-11-08（用户实测报告"匹配规则有点问题"）：**海外财金**拦截簇，排在
    #   "国内政策"之前——11-07 扩词引入的"财政部/央行"把"韩财政部""美国财政部"
    #   "欧洲央行"等外国机构吸进了国内政策簇（首匹配顺序：排在前面的簇先吃）。
    #   簇内词是完整机构名，比国内政策的裸"央行/财政部"更精确 ⇒ 顺序保证拦截生效。
    {"name": "海外财金", "keywords": [
        "欧洲央行", "欧央行", "英国央行", "日本央行", "韩国央行", "海外央行",
        "美国财政部", "美财政部", "韩财政部", "日本财务省", "海外财政部",
        "日银", "韩国企划财政部",
    ]},
    {"name": "国内政策", "keywords": [
        # ★ 2026-11-08：证监会改正则——排除"从证监会了解到"式顺带提及
        #   （"沪深上市公司净利润超5万亿"因正文引述证监会误入国内政策簇）。
        "证监会(?!了解到)", "央行", "降准", "降息", "LPR", "MLF", "限购", "公积金", "房地产",
        # ★ 2026-11-07：12 月定调窗口预登记（docs/plans/20261107_政策定调窗口观察计划）。
        #   旧口径过窄（实测 30 天仅 43 条、37% 全落"其他"）——补货币政策工具与
        #   高层会议词。改口径后用 POST /api/flash/reclassify 重算历史（幂等）。
        #   ⚠️ 故意不加"国债"（"美国国债"会误入）与"汇金"以外的宽泛金融词。
        #   ⚠️ "央行/财政部"会命中外国机构（欧洲央行/美财政部）——已由上面的
        #      "海外财金"拦截簇先行吃掉，顺序不能动。
        "互换便利", "回购增持再贷款", "中央汇金", "平准基金", "稳市机制",
        "中央经济工作会议", "政治局会议", "国常会", "金融监管总局",
        "发改委", "财政部", "工信部", "化债", "专项债", "印花税",
    ]},
    {"name": "中美贸易", "keywords": [
        "中美", "关税", "贸易", "半导体", "华虹", "脱钩",
    ]},
    {"name": "俄乌局势", "keywords": [
        "普京", "俄乌", "乌克兰", "停火", "胜利日",
    ]},
    {"name": "港股/中概股", "keywords": [
        "港股", "恒生", "科网股", "小米", "阿里巴巴", "百度", "中芯国际",
    ]},
    {"name": "农业粮食", "keywords": [
        "农业", "种业", "种植", "粮食", "粮价", "农产品", "农业法",
        "粮食安全", "秋粮", "转基因", "大豆", "玉米", "小麦", "稻谷",
        "养殖", "畜牧", "生猪", "猪肉",
    ]},
]

# 板块集体行动模式（正则）：命中则视为"板块级"而非个股新闻
_SECTOR_PATTERNS = [
    re.compile(r"集体走高|集体上扬|集体大涨|集体飙升"),
    re.compile(r"涨幅扩大至\d+%"),
    re.compile(r"涨超.*涨超"),          # 至少 2 个"涨超"
    re.compile(r"科网股|芯片股|半导体股|地产股|汽车股"),
    re.compile(r"港股.*涨|恒生.*涨"),
]

# 纯个股财报模式
_STOCK_REPORT_PATTERN = re.compile(r"一季度净利润|第一季度净利润|Q1净利润|一季度营收|第一季度营收")


def _kw_match(kw: str, content: str) -> bool:
    """关键词匹配：含 '.*' 或 '('（如负向断言 `证监会(?!了解到)`）视为正则，否则子串包含。

    ★ 2026-11-08：补 '(' 触发正则路径——否则零宽断言词会被当普通子串、永不命中。
      现有词表仅 `证监会(?!了解到)` 一处含括号（改前已全量核对）。
    """
    if ".*" in kw or "(" in kw:
        return re.search(kw, content) is not None
    return kw in content


def is_sector_move(content: str) -> bool:
    """是否为板块级集体行动（而非单只个股异动）。"""
    return any(p.search(content) for p in _SECTOR_PATTERNS)


def has_urgent_time(content: str) -> bool:
    """是否含时间敏感词（决定是否重推已推送的簇）。"""
    return any(_kw_match(kw, content) for kw in URGENT_TIME_KEYWORDS)


def pre_filter(items: list) -> list:
    """
    快讯硬过滤：排除模式 / 低价值词 / 纯个股财报（非板块级且无宏观词）。
    items: [{id, time, hot, content, ...}]
    """
    out = []
    for item in items:
        content = item.get("content") or ""
        if any(p.search(content) for p in EXCLUDE_PATTERNS):
            continue
        if any(kw in content for kw in LOW_VALUE_KEYWORDS):
            continue
        is_stock_report = bool(_STOCK_REPORT_PATTERN.search(content))
        if (is_stock_report and not is_sector_move(content)
                and not any(kw in content for kw in A_STOCK_KEYWORDS)):
            continue
        out.append(item)
    return out


def cluster_items(items: list) -> list:
    """
    事件聚合：按 EVENT_CLUSTERS 首个命中的簇归类，同簇合并。
    代表条目取 source_link 最长者（信息最全），簇热度取最高（爆>沸）。

    返回：[{**代表条目, _cluster, _clusterSize, _clusterHot, _clusterTime, _allItems}]
    """
    clusters = []          # [{clusterName, representative, allItems, hotMax, earliestTime}]
    used_ids = set()
    for item in items:
        if item["id"] in used_ids:
            continue
        content = item.get("content") or ""
        matched = None
        for cdef in EVENT_CLUSTERS:
            if any(_kw_match(kw, content) for kw in cdef["keywords"]):
                matched = cdef
                break
        name = matched["name"] if matched else "其他"
        existing = next((c for c in clusters if c["clusterName"] == name), None)
        if existing is None:
            clusters.append({
                "clusterName": name, "representative": item, "allItems": [item],
                "hotMax": 2 if item.get("hot") == "爆" else 1,
                "earliestTime": item.get("time", ""),
            })
        else:
            existing["allItems"].append(item)
            if item.get("hot") == "爆":
                existing["hotMax"] = 2
            if len(item.get("source_link") or "") > len(existing["representative"].get("source_link") or ""):
                existing["representative"] = item
        used_ids.add(item["id"])

    result = []
    for c in clusters:
        rep = dict(c["representative"])
        rep["_cluster"] = c["clusterName"]
        rep["_clusterSize"] = len(c["allItems"])
        rep["_clusterHot"] = "爆" if c["hotMax"] == 2 else "沸"
        rep["_clusterTime"] = c["earliestTime"]
        rep["_allItems"] = c["allItems"]
        result.append(rep)
    return result


# 重大更新重推规则：首次命中这些军事/外交升级关键词 → 重新推送
MAJOR_UPDATE_RULES = [
    {"key": "hasMilitary", "kw": ["军事行动"]},
    {"key": "hasStrike", "kw": ["打击方案"]},
    {"key": "hasAction", "kw": ["行动开始"]},
    {"key": "hasDeployment", "kw": ["15000名", "导弹驱逐舰", "航母", "军机"]},
    {"key": "wasRejected", "kw": ["不可接受"]},
    {"key": "wasBroken", "kw": ["违反停火"]},
]
MAJOR_UPDATE_ALWAYS = ["重启空袭", "恢复打击"]   # 命中必重推


def is_major_update(cluster_content: str, existing_state: dict) -> bool:
    """已推送的簇是否构成"重大更新"需要重推。"""
    if has_urgent_time(cluster_content):
        return True
    for rule in MAJOR_UPDATE_RULES:
        kws = rule["kw"] if isinstance(rule["kw"], list) else [rule["kw"]]
        if any(kw in cluster_content for kw in kws) and not existing_state.get(rule["key"]):
            return True
    if any(kw in cluster_content for kw in MAJOR_UPDATE_ALWAYS):
        return True
    return False


# ================================================================
#  二、市场时钟（全项目唯一实现）
# ================================================================

def get_market_clock() -> dict:
    """
    多市场交易时段感知（北京时间）：
      A股/港股连续竞价 9:30-11:30 / 13:00-15:00
      恒科延展（ETF 收盘后指数仍在发布）15:00-16:30
      日经（北京时间）8:00-10:30 / 11:30-14:00（近似取整）
      美股常规 21:30-04:00（夏令时）
    """
    now = beijing_now()
    t = now.hour * 60 + now.minute
    a_morning = 570 <= t < 690
    a_afternoon = 780 <= t < 900
    is_a_stock = a_morning or a_afternoon
    is_hstech_ext = 900 <= t < 990
    is_nikkei = (480 <= t < 630) or (690 <= t < 840)
    # ★ 2026-09-25 新增（纯新增字段，不改动既有语义）：港股**常规**连续竞价时段。
    #   原先只有 `is_hstech_extended`（15:00-16:30 的指数延展），缺 9:30-16:00 常规段
    #   ⇒ 前端想标注"恒科现在是否在开市"时只能自己拼逻辑（会造成口径漂移，
    #   本函数注释已声明"全项目唯一实现"，故在此补齐）。
    is_hk = (570 <= t < 720) or (780 <= t < 960)     # 港股 9:30-12:00 / 13:00-16:00
    is_us = t >= 1290 or t < 240     # 跨午夜，正确回绕
    # ★ 2026-09-25 新增（测试中发现）：**是否交易日**（走节假日日历）。
    #   ⚠️ 关键区别：上面各 `is_*_trading` **只看时刻、不看节假日** ⇒ 休市日的 13:02
    #   它们照样为 True（实测 2026-09-25 中秋休市日 `is_a_stock_trading=True`）⇒
    #   任何要回答"这个市场**真的**在交易吗"的消费方，必须写成
    #   `is_xxx_trading **and** is_trading_day`，否则休市日白天会误报"开市中"。
    #   （**仅新增字段**，既有字段语义完全不变 ⇒ 既有调用方行为不受影响。）
    try:
        _is_tday = bool(is_trading_day())
    except Exception:
        _is_tday = True        # 日历判断失败时不阻断：退回"只看时刻"的旧行为
    return {
        "beijing_time": f"{now.hour:02d}:{now.minute:02d}",
        "is_trading_day": _is_tday,
        "is_a_stock_trading": is_a_stock,
        "is_hstech_extended": is_hstech_ext,
        "is_hk_trading": is_hk,
        "is_nikkei_trading": is_nikkei,
        "is_us_trading": is_us,
        "is_asia_equity_closed": not (is_a_stock or is_hstech_ext or is_nikkei),
    }


# 中国 A 股节假日日历（按年追加即可，格式：{年: [((起月, 起日), (止月, 止日), "假期名"), ...]}）
# 来源：上交所/深交所公告；原项目为 2026 年版。
# 区间 = 放假安排的起止日（含两端相连的周末）。**调休上班的周末交易所不开市** ⇒ 不用（也不许）
#   另行登记：非假期日期只看 `weekday() < 5`，周末一律不是交易日。
# ★ 每年录入后跑 `tests/generated/test_calendar_coverage.py`；距年末 45 天仍未录入次年 ⇒
#   `calendar_guard.check()` 推企微提醒（BK-54b 的"能看见"版本，2026-12-20）。
HOLIDAYS = {
    2026: [
        ((1, 1), (1, 3), "元旦"),
        ((2, 15), (2, 23), "春节"),
        ((4, 4), (4, 6), "清明"),
        ((5, 1), (5, 5), "劳动节"),
        ((6, 19), (6, 21), "端午"),
        ((9, 25), (9, 27), "中秋"),
        ((10, 1), (10, 7), "国庆"),
    ],
    # ★ 2026-12-20 录入：《国务院办公厅关于2027年部分节假日安排的通知》
    #   （国办发明电〔2026〕10 号，2026-11-05 成文）
    #   原文 https://www.gov.cn/zhengce/content/202611/content_7085101.htm
    #   （新华网转载逐条一致；期货交易所 2027 休市通知的元旦 / 春节区间亦一致）。
    #   ⚠️ 沪深交易所自己的 2027 年休市通知当时尚未发布 —— 历年与国务院放假安排一致
    #     （2026 年先例），发布后请对照复核一次。
    #   调休上班日：1-31（日）/ 2-14（日）/ 5-8（六）/ 9-26（日）/ 10-9（六）⇒ 交易所不开市，不登记。
    2027: [
        ((1, 1), (1, 3), "元旦"),        # 1-01（五）~ 1-03（日）共 3 天
        ((2, 5), (2, 13), "春节"),       # 2-05 除夕（五）~ 2-13 正月初八（六）共 9 天
        ((4, 3), (4, 5), "清明"),        # 4-03（六）~ 4-05（一）共 3 天
        ((5, 1), (5, 5), "劳动节"),      # 5-01（六）~ 5-05（三）共 5 天
        ((6, 9), (6, 9), "端午"),        # 6-09（三）共 1 天
        ((9, 15), (9, 15), "中秋"),      # 9-15（三）共 1 天
        ((10, 1), (10, 7), "国庆"),      # 10-01（五）~ 10-07（四）共 7 天
    ],
}


# 距年末不足这么多天（约 11-16 起）仍未录入次年假期 ⇒ 预警（国务院通知往年 10~11 月发布，此时已可录入）
CALENDAR_ALERT_AHEAD_DAYS = 45


def holidays_covered_through() -> int:
    """手工 HOLIDAYS 已维护到的最大年份（空表返回 0）。"""
    return max(HOLIDAYS) if HOLIDAYS else 0


def calendar_coverage(now=None, ahead_days: int = None) -> dict:
    """手工节假日表的覆盖自检（跨年防静默；纯函数，推送在 `flash/calendar_guard.py`）。

    为什么需要：fuyao 日历是主源，但它是**进程内缓存 + 外部接口**（Key 没配 / 接口挂 /
    条数异常都回退手工表）。手工表缺年份时，回退分支会把法定假日当交易日 ——
    日批空跑、信号打错日期、复盘白烧 LLM。原 `_warn_holidays_coverage` 只往 stdout
    打一行，线上没人看 Render 日志 ⇒ 等于没有告警。

    判定（`now` 可传入以便测试；naive / aware 均可）：
      · 当年不在表里                           ⇒ ok=False（**已经跨年**，最紧急）
      · 次年不在表里 且 距年末 < ahead_days    ⇒ ok=False（预警期：还来得及补）
      · 其余                                    ⇒ ok=True
    返回 {ok, through, missing: [年份...], days_to_year_end, msg}。
    """
    now = now or beijing_now()
    ahead = CALENDAR_ALERT_AHEAD_DAYS if ahead_days is None else int(ahead_days)
    year = now.year
    try:
        days_left = (now.replace(month=12, day=31, hour=0, minute=0, second=0, microsecond=0)
                     - now.replace(hour=0, minute=0, second=0, microsecond=0)).days
    except (ValueError, TypeError):          # 2-29 之类的异常输入 ⇒ 按年末处理（宁可早报）
        days_left = 0
    through = holidays_covered_through()
    missing = []
    if year not in HOLIDAYS:
        missing.append(year)
    if (year + 1) not in HOLIDAYS and days_left < ahead:
        missing.append(year + 1)
    msg = ""
    if year in missing:
        msg = (f"{year} 年假期不在手工节假日表（HOLIDAYS 只到 {through} 年）—— 外部日历一旦"
               f"不可用就会把法定假日当交易日：日批空跑、信号打错日期")
    elif missing:
        msg = (f"距年末仅 {days_left} 天，{year + 1} 年假期尚未录入（HOLIDAYS 只到 {through} 年）")
    return {"ok": not missing, "through": through, "missing": missing,
            "days_to_year_end": days_left, "msg": msg}


def get_china_market_status() -> dict:
    """A股当前交易状态 {is_open, reason}（节假日/周末/时段）。"""
    now = beijing_now()
    # ★ 2026-10-28（阶段 3）：当日是否交易日**优先问外部日历**（跨年/调休不用手工维护）。
    #   注意只判"日"这一层，时段判断仍在下面（15:00 后一律"已收盘"）。
    _not_trading = None
    try:
        from app import trading_calendar as _tc
        _not_trading = _tc.is_trading_day(now)
    except Exception as e:
        print(f"[rules] trading_calendar failed: {str(e)[:60]}")   # ASCII（铁律⑥）
    if _not_trading is False:
        return {"is_open": False,
                "reason": "周末休市" if now.weekday() >= 5 else "法定假日休市"}
    if _not_trading is None:
        # 回退：手工日历（原逻辑逐字保留）
        md = (now.month, now.day)
        for (lo, hi, name) in HOLIDAYS.get(now.year, []):
            if lo <= md <= hi:
                return {"is_open": False, "reason": f"{name}假期休市"}
        if now.weekday() >= 5:   # 0=周一 ... 5/6=周六/周日
            return {"is_open": False, "reason": "周末休市"}
    t = now.hour * 100 + now.minute
    if t < 915:
        return {"is_open": False, "reason": "未开盘 (9:15前)"}
    if t < 925:
        return {"is_open": True, "reason": "开盘集合竞价中 (9:15-9:25)"}
    if t <= 1130:
        return {"is_open": True, "reason": "上午交易中 (9:25-11:30)"}
    if t < 1300:
        return {"is_open": False, "reason": "午间休市 (11:30-13:00)"}
    if t < 1457:
        return {"is_open": True, "reason": "下午交易中 (13:00-14:57)"}
    if t <= 1500:
        return {"is_open": True, "reason": "收盘集合竞价中 (14:57-15:00)"}
    return {"is_open": False, "reason": "已收盘 (15:00后)"}


def _warn_holidays_coverage(day_str) -> bool:
    """★ 2026-11-09（BK-54b 防静默）：查询的年份超出 HOLIDAYS 已维护范围 ⇒ 跨年后节假日
    识别失效（把假期当交易日）。凡查询超出已覆盖年份的日期，打一条告警
    （限频：每进程、每个缺年份一次）。返回 True = 本次打印了告警。

    ★ 2026-12-20：文案里的年份改为取自 `holidays_covered_through()`（原先写死 "2026 /
      2027 list"，录入 2027 后就成了错话）；"送到人眼前"的版本在
      `flash/calendar_guard.py`（企微推送，每个年份至多两条）。"""
    # ★★ 2026-11-09 修复（实测）：原写法 `getattr(fn, "_done", set())` 在属性不存在时
    #   返回的是**一个临时空 set**，`_done.add(yr)` 只改这个临时对象，
    #   **从未写回 `fn._done`** ⇒ 每次调用都是新的空 set ⇒ "每进程一次"限频完全失效。
    #   `is_trading_day` 在调度器里被高频调用，2027 年起会**每次都打印告警**（日志刷爆）。
    #   实测连续 3 次调用 2027 ⇒ 打印 3 次、`hasattr(fn,'_done')` 始终 False。
    if not hasattr(_warn_holidays_coverage, "_done"):
        _warn_holidays_coverage._done = set()
    _done = _warn_holidays_coverage._done
    yr = int(str(day_str)[:4]) if str(day_str)[:4].isdigit() else 0
    if not yr or yr in _done or yr in HOLIDAYS:
        return False
    _done.add(yr)          # 只记录"已告警过"的缺年份，不把正常年份塞进去
    print("[rules] WARNING: year %d not in HOLIDAYS (manual fallback list "
          "maintained only through %d); fuyao calendar is primary, but the "
          "manual fallback will treat holidays as trading days until that "
          "year is added" % (yr, holidays_covered_through()))
    return True


def is_trading_day(dt=None) -> bool:
    """是否为 A 股交易日（只判周末 + 法定节假日，不判盘中时段）。

    与 get_china_market_status() 的区别：后者把 15:00 后一律判为"已收盘"，
    而盘后复盘窗口（15:03-23:59）本就落在收盘之后，用它做门禁会把正常的
    盘后复盘一并拦掉。判断"今天该不该跑复盘"只需要日期维度的交易日。

    ★★ 2026-10-28（阶段 3 · fuyao）：**优先用外部交易日历**（`trading_calendar`，
      数据源同花顺，一次拉 5 年）。原实现只认手工 `HOLIDAYS` —— 每年要人工录入，
      **漏一天就会让日批空跑/信号打错日期**（调休年最容易错）。
      IO 隔离在 `trading_calendar` 里，本函数仍是"查询 + 兜底"，不破坏模块"纯函数"约定。
      fuyao 不可用 / 日历条数异常 ⇒ `is_trading_day` 返回 None ⇒ 回退手工 HOLIDAYS。
    """
    now = dt or beijing_now()
    md = (now.month, now.day)
    _in_manual = any(lo <= md <= hi for (lo, hi, _n) in HOLIDAYS.get(now.year, []))
    try:
        from app import trading_calendar as _tc
        _v = _tc.is_trading_day(now)
        if _v is not None:
            # ★★ 2026-11-13 **线上事故**（"持仓状态·行情 09:35，不实时了"）：
            #   实测 `quote_as_of=2026-11-13 09:35` 但 `data_date=2026-11-12`
            #   ⇒ 那一刻 `is_trading_day(11-13)` 返回 **False** ⇒ `is_open=False`
            #     ⇒ `stock_cache_refresh_loop` **整天不刷新** ⇒ 全站行情/持仓盈亏/涨跌家数
            #     全部停在开盘那一次抓取（11-13 是普通周五，**不该**判休市）。
            #   根因：外部日历（fuyao）**明确返回 False 时被无条件采信**，没有和手工表交叉验证。
            #   ⇒ 现在做**冲突检测**：外部说休市，但"工作日 且 不在法定节假日表" ⇒ 视为数据异常，
            #     **回退手工判定（按交易日处理）** 并打警告。
            #   【取舍】手工表保守但可靠，外部日历可能缺天/错天。
            #     "多跑一天日批"的成本远小于"整站数据停更一天"——后者用户只能靠肉眼发现。
            if _v is False and now.weekday() < 5 and not _in_manual:
                print(f"[rules] ⚠️ 日历冲突：{now.strftime('%Y-%m-%d')} 是工作日且不在"
                      f"法定节假日表，但外部日历判休市 ⇒ 回退手工判定（按交易日处理，"
                      f"否则行情缓存会整天不刷新）")
            else:
                return bool(_v)
    except Exception as e:
        print(f"[rules] trading_calendar failed: {str(e)[:60]}")   # ASCII（铁律⑥）
    _warn_holidays_coverage(now)   # BK-54b：年份超出 HOLIDAYS 维护范围 ⇒ 告警一次
    if _in_manual:
        return False
    return now.weekday() < 5      # 0=周一 ... 5/6=周六/周日


def latest_completed_trading_day(now=None) -> str:
    """「最近的**已完成**交易日」（YYYY-MM-DD）—— 全项目"数据/信号所属日期"的唯一口径。

    ★ 2026-09-19 固化（当天第 3 次踩「拿自然日当交易日」之后）：
      **自然日只在日批正常时点（20:43 盘后）碰巧等于交易日**；凌晨 / 周末 / 节假日 /
      盘前盘中都会错位，表现为 —— 数据包日期永远对不上（空转 30 分钟）、
      信号被打上"周六"标签、连续上榜跨周末清零、按信号日撮合查不到价格。

    规则：当日 **15:00 后且为交易日** → 今天；否则 → 上一个交易日。
      · **15:00 分界是必须的**：盘前/盘中（如周一 09:00）跑到时当日 K 线还不存在，
        手里的数据其实是上一交易日的 ⇒ 用"今天"会让日期与价格**脱钩**。
        与 `scheduler._latest_trading_day()` / `paper_trading` 口径一致。
      · 跳过周末 + `HOLIDAYS`（手工表现维护到 2027 年；缺年份见 `calendar_coverage()`）。

    与 `pack_source._latest_available_pack_day()` 的区别：后者针对**数据包发布**
    （22:00 分界，包 19:00 触发、约 20:43 发布），语义更窄，两者不要互相替换。
    """
    d = now or beijing_now()
    if d.hour * 100 + d.minute < 1500:      # 15:00 前 → 先退回上一日
        d -= timedelta(days=1)
    for _ in range(15):                     # 15 天足以跨过春节/国庆连休
        if is_trading_day(d):
            return d.strftime("%Y-%m-%d")
        d -= timedelta(days=1)
    return beijing_now().strftime("%Y-%m-%d")   # 日历异常时兜底，不阻断


# ================================================================
#  三、数据质量评估（按市场时钟分级降级）
# ================================================================

def evaluate_data_quality(panel: dict, holdings: list) -> dict:
    """
    检查 7 项数据源，输出质量等级 + 激活/中止的 LLM 步骤。
    panel: app/macro.get_macro_panel() 的返回值
    holdings: ETF 行情列表（休市时为 []）

    降级规则（原项目精华，保留原设计）：
      - 缺纽约原油 → 严重不足，中止整个诊断模块
      - 缺 ≥3 项   → 严重不足，中止多情景生成（仅单线推演）
      - 缺 1-2 项  → 部分缺失，中止对应具体步骤
      - 不缺       → 充足，激活相关性诊断 + （盘中且有 ETF）盘面交叉验证
    """
    clock = get_market_clock()
    missing = []

    def _ok(key):
        item = panel.get(key) or {}
        return item.get("price", 0) not in (0, None)

    if not _ok("wti"):
        missing.append("纽约原油涨跌方向")
    gold = panel.get("gold") or {}
    if not gold.get("price") or not gold.get("prev_close"):
        missing.append("黄金涨跌方向")
    if not _ok("dxy"):
        missing.append("美元指数走势")
    if not _ok("nasdaq"):
        missing.append("纳指期货盘中表现")
    # 恒科：仅亚盘时段要求实时数据；收盘后静态数据不算缺失
    if (clock["is_a_stock_trading"] or clock["is_hstech_extended"]) and not _ok("hstech"):
        missing.append("恒生科技盘中表现")
    if not _ok("nikkei"):
        missing.append("日经225期货盘中表现")
    # ETF：仅 A 股交易时段期望有实时数据
    if clock["is_a_stock_trading"] and not holdings:
        missing.append("对应ETF的盘面数据")

    data_quality = "充足"
    activated = ["1.1 必要数据清单", "1.2 数据质量判定", "2.4 事件簇分析"]
    aborted = []
    if "纽约原油涨跌方向" in missing:
        data_quality = "严重不足"
        aborted.append("整个诊断模块 (原因: 缺失纽约原油涨跌方向)")
    elif len(missing) >= 3:
        data_quality = "严重不足"
        aborted.append("多情景生成 (原因: 数据严重不足，仅执行单线推演)")
    elif missing:
        data_quality = "部分缺失"
        if "黄金涨跌方向" in missing:
            aborted.append("相关性诊断步骤1 (原因: 黄金方向不明)")
        if "美元指数走势" in missing:
            aborted.append("D状态步骤2 (原因: 美元细节缺失)")
        if any(k in missing for k in ("纳指期货盘中表现", "日经225期货盘中表现", "恒生科技盘中表现")):
            aborted.append("D状态步骤3 (原因: 风险资产数据缺失)")

    if data_quality != "严重不足":
        activated.append("2.2 原油-黄金相关性诊断")
        if "对应ETF的盘面数据" not in missing and clock["is_a_stock_trading"]:
            activated.append("2.1 盘面交叉验证")

    return {
        "data_quality": data_quality,
        "missing_items": missing,
        "activated_steps": activated,
        "aborted_steps": aborted,
        "overall_confidence": {"充足": "高", "部分缺失": "中"}.get(data_quality, "低"),
        "market_clock": {
            "beijing_time": clock["beijing_time"],
            "is_trading_day": clock["is_trading_day"],
            "is_a_stock_trading": clock["is_a_stock_trading"],
            "is_hstech_extended": clock["is_hstech_extended"],
            "is_nikkei_trading": clock["is_nikkei_trading"],
            "is_us_trading": clock["is_us_trading"],
            "is_asia_equity_closed": clock["is_asia_equity_closed"],
        },
    }
