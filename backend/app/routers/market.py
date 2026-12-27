"""
================================================================================
【文件作用】市场行情路由（大盘指数 + 全A股列表）
================================================================================

注册到 main.py 后，所有接口 URL 前缀是 /api/market：
  GET /api/market/overview          → 市场概览（指数 + 涨跌统计）
  GET /api/market/realtime          → 全A股实时行情（分页 + 排序）
  GET /api/market/index-kline/{代码} → 大盘指数 K线
  GET /api/market/refresh-status    → 缓存刷新状态
  GET /api/market/trigger-refresh   → 手动触发刷新

类比前端：
  - router 相当于 Vue Router 的路由配置 / Express 的 router.get(...)
  - @router.get("/xxx") 把下面的 async 函数绑定到 GET /xxx
  - 函数返回的 dict/list 会被 FastAPI 自动转成 JSON 响应
================================================================================
"""

from typing import Dict, Optional

from fastapi import (APIRouter, Depends, Query, BackgroundTasks,
                     Body, Header, HTTPException)
from app.auth import get_current_user
from datetime import datetime, timedelta, timezone

def _bj_now():
    """北京时间（本文件局部助手；全项目时间源约定见 app/flash/rules.py）"""
    return datetime.now(timezone(timedelta(hours=8)))
import gzip
import json
import os
import time
import threading
from app.tencent import (
    get_index, refresh_all_stocks, get_kline,
    _cache, BATCH_SIZE, _ALL_CODES, _is_trading_hours,
)

# 创建路由实例。类比 Express：const router = express.Router()
router = APIRouter()

# 6 个主要大盘指数：(市场前缀, 代码, 名称)
# 这些是 A股最重要的大盘风向标
MAIN_INDICES = [
    ("sh", "000001", "上证指数"),   # 上海证券交易所综合指数（最重要）
    # ★★ 2026-11-15（用户："将上证50(SH:000016)替换顶部深证成指"）：
    #   深证成指与创业板在顶栏前 3 位里语义重叠（都是偏成长/深市），换成**纯权重**上证50
    #   后，顶栏变成「上证 / 权重 / 成长」三档，与 `style_spread` 的权重端口径一致。
    #   【为什么能直接换】`_main_indices_quotes()` 直接拼 `sh000016` 请求腾讯，
    #     **不经 `get_index()` 的首位数字推断** ⇒ 不需要改 `tencent.py`。
    #   【链接】本项下发 `prefix=sh`/`code=000016` ⇒ 前端 `xqIndexUrl` 自动拼
    #     `https://xueqiu.com/S/SH000016`（指数专用口径，不会撞码到平安银行）。
    #   【下游】`amreview.py` 取 `snap[:3]` 并动态读 `name`，无硬编码"深证成指" ⇒ 安全。
    ("sh", "000016", "上证50"),     # 上证50（纯权重）
    ("sz", "399006", "创业板指"),   # 创业板（科技/成长股集中地）
    # ★★ 2026-11-23（用户："中证2000(CSI:932000) 加在顶部的创业板后面"）：
    #   【为什么要它】它代表**小盘极端**。用户原话：
    #     "今天 A 股在隔夜纳指大跌 5% 的情况下竟能放量上涨，尤其是创业板和中证1000，
    #      系统可能会错过修复的信号" ⇒ 顶栏必须能一眼看出**小盘是否在修复**。
    #     （当日实测：中证2000 +3.91% > 创业板 +3.08% > 中证1000 +2.90%）
    #   【数据源特殊，不要照抄其它行】
    #     腾讯 / 东财 / 新浪 **全都取不到 932000 实时**：
    #       · 腾讯 `sh932000` → `v_pv_none_match`（无该代码）
    #       · 东财 secid `1.932000` / `0.932000` → `rc=100`
    #       · 新浪 `s_sh932000` → 空串
    #       · 中证指数官网只有**日线**（收盘后才有，盘中不可用）
    #     ⇒ 只有雪球给（`CSI932000`）。取数见 `_csi_index_quote()`。
    #   ⚠️ 前缀写 `csi` 而不是 `sh`：`xqIndexUrl` 据此拼 `xueqiu.com/S/CSI932000`，
    #      写 sh 会拼成 `SH932000`（雪球无此标的，实测 quote=null）。
    ("csi", "932000", "中证2000"),  # 中证2000（小盘极端；雪球取数）
    ("sh", "000300", "沪深300"),    # 沪深两市市值最大的 300 只
    ("sh", "000905", "中证500"),    # 中盘 500 只
    ("sh", "000688", "科创50"),     # 科创板 50 只
]


# ================================================================
#  市场环境温度（0~100）：独立的「大盘环境」信号，不进入个股评分
# ================================================================
# 设计理由：A 股个股收益高度由大盘 beta 主导，纯个股因子有盲区。
#   这里把「市场环境」单独量化成一个温度，和个股评分并列展示、并给出
#   「建议买入线」的参考，但【绝不】改个股分本身（避免混淆两个维度、
#   避免顺周期助涨助跌）。
#
# 组成（均为现有数据，无需新数据源）：
#   1. 市场宽度（涨跌家数比 + 平均涨幅 + 涨跌停）—— 来自全市场行情缓存
#   2. 大盘趋势（上证综指 vs MA20/MA60 + 动量）—— 来自指数 K线
#   3. 北向资金 —— ★ 2024-08-19 起已**停止披露**（恒为 0）⇒ 实际不参与合成
_temp_cache = {"data": None, "ts": 0}
_temp_lock = threading.Lock()
TEMP_TTL = 60   # 温度缓存 60 秒


def _breadth_score(up: int, down: int, limit_up: int, limit_down: int,
                   total: int, avg_chg: float) -> float:
    """市场宽度得分（0~100）。涨跌比=1 时为 50，普涨→高，普跌→低。"""
    ratio = up / max(down, 1)
    # ratio=1→50；ratio→∞→95；ratio→0→5（用 (r-1)/(r+1) 平滑映射）
    s = 50 + 45 * (ratio - 1) / (ratio + 1)
    # 全市场平均涨幅微调（±15 封顶）
    s += max(-15, min(15, avg_chg * 6))
    # 涨停/跌停净数量占比微调（极端情绪，±8 封顶）
    if total:
        s += max(-8, min(8, (limit_up - limit_down) / total * 100))
    return max(0, min(100, s))


def _index_trend_score(klines: list):
    """
    大盘趋势得分（0~100）：上证综指 vs MA20/MA60 + 5/20 日动量。
    返回 (score, info)。数据不足返回中性 50。
    """
    if not klines or len(klines) < 20:
        return 50.0, {}
    closes = [k["close"] for k in klines]
    price = closes[-1]
    ma20 = sum(closes[-20:]) / 20
    ma60 = (sum(closes[-60:]) / 60) if len(closes) >= 60 else None
    chg5 = (price - closes[-6]) / closes[-6] * 100 if len(closes) >= 6 else 0
    chg20 = (price - closes[-21]) / closes[-21] * 100 if len(closes) >= 21 else 0

    s = 50.0
    s += 8 if price > ma20 else -8                      # 站上 MA20
    if ma60 is not None:
        s += 8 if price > ma60 else -8                  # 站上 MA60
    s += 6 if chg5 > 2 else (3 if chg5 > 0 else (-6 if chg5 < -2 else -3))
    s += 4 if chg20 > 3 else (2 if chg20 > 0 else (-4 if chg20 < -3 else -2))
    info = {
        "above_ma20": bool(price > ma20),
        "above_ma60": (bool(price > ma60)) if ma60 is not None else None,
        "chg5": round(chg5, 2),
        "chg20": round(chg20, 2),
    }
    return max(0, min(100, s)), info


def _level_advisory(t: float):
    """温度 → 等级 + 建议 + 建议买入线（冷市上调门槛）。"""
    if t >= 70:
        return "过热", "市场情绪亢奋、普涨，注意追高风险，可适当止盈锁定利润", 68
    if t >= 58:
        return "偏热", "多头主导，可按个股信号积极操作，但仍需控制仓位", 65
    if t >= 42:
        return "中性", "多空均衡，以个股自身信号为准", 65
    if t >= 28:
        return "偏冷", "空头占优，建议提高买入标准、轻仓观望为主", 70
    return "过冷", "市场恐慌普跌，宜观望；仅关注超跌反弹机会", 72


# ══════════════════════════════════════════════════════════════════════════
#  大小盘风格 / 黄白线背离 —— 2026-09-25（用户需求 1：看盘序的"定方向"层）
# ══════════════════════════════════════════════════════════════════════════
# 【回答什么问题】交易方法论落地计划 C5 原话：
#   "盘中：9:30-10:00 定方向（黄白线/权重护盘）| 大市值组 vs 全市场涨幅对比 [可算]"
#   翻译成人话：**今天是权重在拉指数（个股不跟），还是个股自己的行情（题材扩散）？**
#   这决定了"看指数做个股"还是"看个股做个股"——是盘中最先要分清的一件事。
#
# 【口径 —— 关键在"加权 vs 等权"】
#   · **白线（加权）** = 按流通市值加权平均涨幅。权重股（银行/白酒/两桶油）主导，
#     等价于「指数涨幅」——真实指数涨跌就是被这些票决定的。
#   · **黄线（等权）**  = 算术平均涨幅 ⇒ 每只票一票，即 `stats.avg_change_pct`。
#   · **背离 spread = 加权 − 等权**：
#        spread > 0 ⇒ 权重强于个股（白线在黄线之上）⇒ **指数好看，多数个股没跟上**
#        spread < 0 ⇒ 个股强于权重（黄线在上）⇒ **题材活跃，赚钱效应在个股**
#   再叠加「大/中/小三组等权涨幅差」看**风格偏离**（big − small）。
#
# ⚠️⚠️ 三条诚实标注（都写进返回值的 note，不让人误读）：
#   ① 加权用的是**流通市值**（腾讯 `float_cap`），而真实指数权重是**自由流通市值 +
#      分级靠档 + 新股计入规则** ⇒ 这是**近似**，不等于精确复现上证指数
#      （故返回值同时带上真实指数涨幅供对照，两者不一致时以指数为准）。
#   ② `change_pct` **未剔除停牌股**（停牌记 0），此处与 `stats.avg_change_pct`
#      **口径完全一致** —— ★ 这是必须的：若两处口径不同，页面上会出现两个不同的
#      "平均涨幅"，用户会立刻不信任整个页面。
#   ③ 非交易时段缓存是**上一交易日收盘快照**（见 main.py 收盘恢复）⇒ 带 `as_of`
#      标注时刻，不假装是实时数据（"权重护盘"在盘后看就是在复盘昨天）。
_SIZE_BIG_N = 100          # "大市值组"= 流通市值前 N（≈权重股骨架；全市场约 4000+ 只）
_STYLE_BAND = 0.5          # 大小盘风格判定带宽（%）：|大−小| 未超此值视为"风格均衡"


def _grp(label: str, key: str, sub: list) -> Optional[Dict]:
    """一组的等权统计（avg / 上涨占比 / 家数）。空组返回 None。"""
    if not sub:
        return None
    vals = [v for _, v in sub]
    return {
        "key": key, "label": label, "n": len(sub),
        "avg": round(sum(vals) / len(vals), 2),
        # 上涨占比：比 avg 更抗极端值（一只涨停能显著抬高 avg，但只贡献 1/N 的占比）
        "up_ratio": round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1),
    }


def _size_style(stocks: Dict, index_pct: Optional[float]) -> Dict:
    """大小盘风格 + 黄白线背离。**纯内存计算、零网络**；数据不足返回 available=False。

    ⚠️ 本函数被 `market_overview` 每个请求调用一次（该接口前端 30s 轮询）
       ⇒ 只遍历一次内存字典（~4000 行）+ 一次排序，无网络、无 DB，开销可忽略。
    """
    try:
        rows = []
        for s in stocks.values():
            chg = s.get("change_pct")
            if chg is None:
                continue
            cap = float(s.get("float_cap") or s.get("market_cap") or 0)
            rows.append((cap, float(chg)))
        # 太少 ⇒ 缓存尚未就绪（首次启动全量扫描需 2-4 分钟）：宁可不显示，也不给错结论
        if len(rows) < 200:
            return {"available": False, "note": "行情缓存未就绪（首次全量扫描需 2-4 分钟）"}
        total_cap = sum(cap for cap, _ in rows)
        if total_cap <= 0:
            return {"available": False, "note": "市值字段缺失"}

        equal = sum(chg for _, chg in rows) / len(rows)                  # 黄线（等权）
        weighted = sum(cap * chg for cap, chg in rows) / total_cap       # 白线（流通市值加权）
        spread = round(weighted - equal, 2)

        rows.sort(key=lambda x: -x[0])                                   # 市值降序
        n = len(rows)
        cut_mid = max(_SIZE_BIG_N, n // 2)     # ★ max 兜底：小市场（n<200）时中/小盘不重叠
        g_big = _grp("大市值", "big", rows[:_SIZE_BIG_N])
        g_mid = _grp("中市值", "mid", rows[_SIZE_BIG_N:cut_mid])
        g_small = _grp("小市值", "small", rows[cut_mid:])

        diff = round(g_big["avg"] - g_small["avg"], 2) if (g_big and g_small) else None
        if diff is None:
            verdict, label = "unknown", "数据不足"
        elif diff >= _STYLE_BAND:
            verdict, label = "weight_support", "权重护盘"
        elif diff <= -_STYLE_BAND:
            verdict, label = "small_active", "小盘活跃"
        else:
            verdict, label = "balanced", "风格均衡"

        # ── 人话解释（⚠️ 不能含 Markdown 标记：前端是纯文本插值，星号会原样显示）──
        notes = []
        if verdict == "weight_support":
            notes.append("大盘明显强于小盘：指数靠权重撑着，个股没跟上"
                         "——别被指数红盘误导，先看小票是否补涨")
        elif verdict == "small_active":
            notes.append("小盘强于大盘：题材在扩散，赚钱效应在个股"
                         "——个股信号的可信度相对更高")
        else:
            notes.append("大小盘基本同步，无明显风格偏离")
        if spread >= 0.8:
            notes.append(f"指数口径（加权 {weighted:+.2f}%）明显强于等权体感（{equal:+.2f}%）"
                         "——权重在拉抬指数，多数个股体感偏弱")
        elif spread <= -0.8:
            notes.append(f"指数口径（加权 {weighted:+.2f}%）弱于等权（{equal:+.2f}%）"
                         "——权重拖累指数，而个股相对活跃")
        # ⚠️ 必须用 `data_ts`（数据自身时刻）而**不是** `last_update`（缓存填充时刻）：
        #   休市日恢复 09-24 收盘快照时，`last_update` 被刻意设成"现在"
        #   （见 tencent._cache 结构注释）⇒ 用它会把昨天的数据标成今天，**谎报新鲜度**。
        data_ts = _cache.get("data_ts") or 0
        # ★★ 2026-11-30（用户："工作台的我的持仓又停在了 9:35"）：
        #   行情冻结时页面只显示"盘中实时 · 09:35"，没人会主动拿当前时间比对
        #   ⇒ 用户是靠肉眼发现的（11-27 停 09:37 停 11 小时、这次停 09:35 又一天）。
        #   这里直接把**停更判定**下发给前端，让它变红 + 明说"已停 N 分钟"。
        #   口径：盘中（交易时段）且数据时刻距今 > 300 秒 ⇒ stale。
        #   ⚠️ 非盘中一律不判 —— 收盘后缓存天然是最后一次快照，不是故障。
        import time as _tm
        _age = (round(_tm.time() - data_ts) if data_ts else None)
        _stale = False
        try:
            if _age is not None and _age > 300:
                from app.flash import rules as _fr
                _stale = bool((_fr.get_china_market_status() or {}).get("is_open"))
        except Exception:
            _stale = False
        return {
            "available": True, "verdict": verdict, "label": label,
            "groups": [g for g in (g_big, g_mid, g_small) if g],
            "weighted": round(weighted, 2),      # 白线（流通市值加权）
            "equal": round(equal, 2),            # 黄线（等权）
            "spread": spread,                    # 黄白线背离（加权 − 等权）
            "big_minus_small": diff,             # 风格差（大市值 − 小市值）
            "index_pct": index_pct,              # 真实指数涨幅（对照用）
            "note": "；".join(notes),
            # ★ 2026-09-28（用户："好几处的时间差 8 小时"）：`fromtimestamp` **不带 tz**
            #   ⇒ 按**服务器本地时区**解释 —— 生产是 UTC ⇒ 比北京时间少 8 小时。
            #   `data_ts` 本身是真实 epoch（实时=`time.time()`；快照=`saved_at` 解析），故显式 +08:00。
            "as_of": (datetime.fromtimestamp(data_ts, tz=timezone(timedelta(hours=8)))
                      .strftime("%m-%d %H:%M") if data_ts else None),
            # ★★ 2026-10-14（用户报"今日盘面定稿显示昨天的数据"）：**数据所属交易日**。
            #   展示层必须优先用它 —— `as_of` 在快照路径下是**写入时刻**，而快照可能在
            #   凌晨/夜间被写（内容 = 上一交易日收盘）⇒ 显示成"10-14 04:32"会让人误以为
            #   是今天的行情。前端在 from_snapshot 时展示 data_date（"数据 10-13 收盘"）。
            "data_date": _cache.get("data_date"),
            # True = 数据来自收盘快照（盘后/周末）⇒ 前端应标注"上一交易日"，别当成实时
            "from_snapshot": bool(_cache.get("from_snapshot")),
            # ★★ 2026-11-30：停更监测（见上）——前端据此把"盘中实时"变成红色告警
            "age_sec": _age,
            "stale": _stale,
        }
    except Exception as e:
        print(f"[market] size style failed: {e}")          # ASCII（铁律⑥）
        return {"available": False, "note": "计算失败"}


@router.get("/verification")
def verification_status():
    """★ 2026-09-27 数据可信度总表（**单一事实源**）。

    为什么需要：界面上「该不该买」（闸门，19.5 年验证）与「买什么」（评分/战法，
    未验证甚至已证伪）**看起来同样权威**，用户无从分辨。
    本接口把各结论的验证状态集中返回，供前端标注：
      `verified` 已验证 / `partial` 部分成立 / `unverified` 未验证 / `falsified` 已证伪。
    详见 `app/verification.py`（其中每条都写明证据脚本）。
    """
    from app.verification import build as build_verification
    return build_verification()


@router.get("/events")
def market_events():
    """事件驱动信号（E2 政策脉冲）—— **v0 展示项，不进决策链**。

    数据来源见 `app/events/signal.py`：E2 经全市场 21 年预登记检验（PASS：
    T+20 等权 +6.17% vs 基准 +3.15%，防御期内增量 +2.17pp / 30 独立簇）。
    返回当日事件判定 + 历史统计（供前端展示"历史预期"）。
    """
    from app.events.signal import get_event_signal, E2_STATS, E4_STATS
    return {"ok": True, "event": get_event_signal(), "stats": E2_STATS,
            "e4_stats": E4_STATS}


# ★★ 2026-11-01：主指数行情**微缓存（3 秒）**。
#
# 【为什么需要】
#   `/market/overview` 的 6 个指数**每次请求都同步外呼腾讯**（原实现无任何缓存），
#   而它被多处共用：
#     · `/market/pulse` 内部**直接调 `market_overview()`**（同文件 2329 行）
#     · 工作台 60s 轮询、Dashboard、ScoreRank 首屏
#   ⇒ 同一份指数数据每分钟被请求数次，开多个标签页还会成倍放大。
#
# 【为什么是 3 秒，而不是 60 秒】
#   腾讯指数行情本身约 3 秒一档更新 —— TTL 再短不会更新鲜，只会多外呼；
#   而给到 60 秒会与 `/pulse` 的 60s 轮询叠加差错觉：用户点了刷新，
#   看到的还是 60 秒前的数字。3 秒是"挡住瞬时并发"与"不牺牲新鲜度"的交点。
_IDX_SNAP_CACHE = {"ts": 0.0, "val": {}}
_IDX_SNAP_TTL = 3.0

# ★ 2026-11-01：`market_overview` **已解析**后的指数列表快照（见下方赋值处注释）。
#   只给"只读展示"端点复用（`/api/market/amreview`）——避免它们为了 3 个指数
#   去同步外呼腾讯，也避免各自再解析一遍导致口径分叉。
_OVERVIEW_IDX_SNAP = {"ts": 0.0, "val": []}


def _main_indices_quotes() -> Dict:
    """`MAIN_INDICES` 的腾讯原始行情（3 秒微缓存）。

    ★ 失败时**回退上一次成功值**（无则返回空 dict）——指数行情短暂抖动
      不该让顶栏整块空白，与 `realtime_uplimit` 的 fail-open 语义保持一致。
    ★ **不缓存失败**（`ts` 不更新）⇒ 下一次请求立即重试。
    """
    import time as _t
    now = _t.time()
    if now - _IDX_SNAP_CACHE["ts"] < _IDX_SNAP_TTL and _IDX_SNAP_CACHE["val"]:
        return _IDX_SNAP_CACHE["val"]
    try:
        from app.tencent import _fetch_tencent
        # ⚠️ 只拼 sh/sz —— `csi`（中证2000）腾讯没有该代码，混进去只会多一个空项，
        #    更糟的是 `_fetch_tencent` 遇到无匹配代码可能整体返回异常。
        codes_str = ",".join(f"{p}{c}" for p, c, _ in MAIN_INDICES
                             if p in ("sh", "sz"))
        data = _fetch_tencent(codes_str) or {}
    except Exception as e:
        print(f"[market] main indices fetch failed: {e}")       # ASCII（铁律⑥）
        return _IDX_SNAP_CACHE["val"]
    if data:
        _IDX_SNAP_CACHE.update(ts=now, val=data)
    return data


# ★★ 2026-11-23：中证2000（932000）专用取数 —— **雪球优先，ETF 兜底**。
_XQ_SESSION = None
_XQ_IDX_CACHE = {"ts": 0.0, "val": None}
_XQ_IDX_TTL = 10.0     # 比腾讯的 3 秒宽松：雪球有反爬，别 3 秒打一次
# ★ 失败退避：`/market/overview` 每 3 秒被调一次，若雪球挂了**且**ETF 兜底也挂，
#   下面的 `return _XQ_IDX_CACHE["val"]` 会变成"每 3 秒重试一次" ⇒ 把自己打成黑名单。
#   失败后 60 秒内不再尝试，直接用上次值。
_XQ_FAIL_UNTIL = 0.0


def _csi_index_quote() -> Optional[Dict]:
    """中证2000 实时行情：**雪球 → 中证2000ETF(563300) 涨跌幅兜底**。

    【为什么必须单独一个函数】
      腾讯/东财/新浪全都取不到 932000（实测记录见 `MAIN_INDICES` 里那一大段），
      唯一免费实时源是雪球 `CSI932000`。

    【ETF 兜底的口径偏差（必须知道）】
      实测 2026-11-23 盘中：指数 **+3.91%** / ETF 563300 **+3.97%**，偏差 0.06pp。
      判断"小盘强不强"够用；但 **ETF 的 1.125 不是指数点位 2443** ⇒
      兜底时标 `proxy=True`，前端可据此提示，绝不能让用户把它当指数点位读。
    """
    import time as _t

    global _XQ_FAIL_UNTIL
    now = _t.time()
    if now < _XQ_FAIL_UNTIL:
        return _XQ_IDX_CACHE["val"]        # 退避中：直接用上次值，不发请求
    if _XQ_IDX_CACHE["val"] and now - _XQ_IDX_CACHE["ts"] < _XQ_IDX_TTL:
        return _XQ_IDX_CACHE["val"]

    # ① 雪球（真实指数点位）
    try:
        global _XQ_SESSION
        if _XQ_SESSION is None:
            import requests as _rq
            s = _rq.Session()
            s.headers.update({
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/120.0 Safari/537.36"),
                "Referer": "https://xueqiu.com/",
            })
            # 雪球要求先访问首页拿 cookie，否则 quote 接口一律返回 null
            try:
                s.get("https://xueqiu.com/", timeout=6)
            except Exception:  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
                pass
            _XQ_SESSION = s
        r = _XQ_SESSION.get(
            "https://stock.xueqiu.com/v5/stock/quote.json"
            "?symbol=CSI932000", timeout=8)
        q = ((r.json() or {}).get("data") or {}).get("quote") or {}
        price, pct = q.get("current"), q.get("percent")
        if price and pct is not None:
            val = {"price": float(price), "change_pct": float(pct),
                   "change_amt": float(q.get("chg") or 0),
                   "volume": 0, "amount": 0, "proxy": False}
            _XQ_IDX_CACHE.update(ts=now, val=val)
            return val
        print("[market] xueqiu CSI932000 empty quote")
    except Exception as e:
        print(f"[market] xueqiu CSI932000 failed: {str(e)[:80]}")

    # ② 兜底：中证2000ETF(563300) 涨跌幅（腾讯可取，零新依赖）
    try:
        from app.tencent import _fetch_tencent
        etf = (_fetch_tencent("sz563300") or {}).get("sz563300") or {}
        if etf.get("price"):
            val = {"price": float(etf["price"]),
                   "change_pct": float(etf.get("change_pct") or 0),
                   "change_amt": 0.0,
                   "volume": etf.get("volume") or 0,
                   "amount": etf.get("amount") or 0,
                   "proxy": True, "proxy_code": "563300"}
            _XQ_IDX_CACHE.update(ts=now, val=val)
            return val
    except Exception as e:
        print(f"[market] CSI932000 ETF fallback failed: {str(e)[:80]}")

    # 全失败：回退上次成功值，并进入 60 秒退避（见 `_XQ_FAIL_UNTIL` 注释）
    _XQ_FAIL_UNTIL = now + 60.0
    return _XQ_IDX_CACHE["val"]


@router.get("/overview")
def market_overview(background_tasks: BackgroundTasks):
    """
    市场概览：返回大盘指数 + 全市场涨跌统计。

    BackgroundTasks 参数：FastAPI 特性，用于"返回响应后再异步执行任务"。
    这里用来在后台刷新缓存（不阻塞当前请求）。
    类比前端：相当于响应完后再 fire-and-forget 一个 fetch。
    """
    result = {"indices": [], "stats": {}}

    # ── 第一部分：主要指数实时数据 ──
    # ★ 2026-11-01：改走 `_main_indices_quotes()` 的 3 秒微缓存
    #   （原来这里**每次请求都 `_fetch_tencent`**，而 `/pulse` 也会调本函数）。
    try:
        data = _main_indices_quotes()
        # 中证2000 走雪球（腾讯没有该代码）—— 一次取，循环里复用
        csi = _csi_index_quote()
        for prefix, code, name in MAIN_INDICES:
            if prefix == "csi":
                qt_code = f"csi{code}"
                info = csi
            else:
                qt_code = f"{prefix}{code}"
                info = data.get(qt_code)
            if info and info.get("price", 0) > 0:
                item = {
                    "name": name,
                    "code": code,
                    # ★ 2026-09-28（用户："顶部的指数点击能像雪球一样跳转到详情页吗？"）：
                    #   **必须下发市场前缀** —— 前端要拼指数详情页链接，而**指数与个股会撞码**：
                    #   `000001` 既是上证指数（**sh**000001）又是平安银行（**sz**000001）。
                    #   前端若按"首位数字猜市场"（个股口径）会把上证指数指到平安银行。
                    #   `MAIN_INDICES` 是唯一源 ⇒ 前缀只能在这里给，前端不得自行推断。
                    "prefix": prefix,
                    "qt_code": qt_code,      # 带前缀全码（如 sh000001），调试/其它消费方直接用
                    "price": info["price"],
                    "change_pct": info["change_pct"],   # 涨跌幅
                    "change_amt": info.get("change_amt") or 0,   # 涨跌点数
                    "volume": info.get("volume") or 0,
                    "amount": info.get("amount") or 0,
                }
                # ★ 2026-11-23：中证2000 走 ETF 兜底时 `price` 是 ETF 价（1.125），
                #   不是指数点位（2443）⇒ 必须显式标注，前端据此提示，避免误读。
                if info.get("proxy"):
                    item["proxy"] = True
                    item["proxy_code"] = info.get("proxy_code")
                result["indices"].append(item)
    except Exception as e:
        print(f"指数数据失败: {e}")

    # ★ 2026-11-01（「早盘复盘」）：把**已解析**的指数列表留一份快照，
    #   供 `routers/amreview.py` 这类"只读展示"端点直接取用。
    #   【为什么不复用 `_IDX_SNAP_CACHE`】那个存的是腾讯**原始字段字典**，
    #     消费方要再解析一遍 ⇒ 口径会分叉（正是本项目反复踩的坑）。
    #   ⚠️ 只写一次、只读不判新鲜度由消费方自己按 `ts` 决定。
    if result["indices"]:
        import time as _t2
        _OVERVIEW_IDX_SNAP.update(ts=_t2.time(), val=list(result["indices"]))

    # ── 第二部分：全市场涨跌统计（fuyao 全市场优先 → 内存池兜底）──
    # ★★ 2026-10-28（阶段 1 · fuyao）：**fuyao 宽度独立于内存池**。
    #   原实现 `if stocks:` 才给统计 ⇒ 进程刚重启 / 行情缓存还在恢复时 `stats` 直接是 `{}`，
    #   前端「涨跌家数」整块空白（今早 OOM 反复重启期间就是这个形态）。
    #   fuyao 一次请求就能算（5579 只，实测 ~0.4s），即使内存池为空也能给出宽度；
    #   涨停家数走 rt_k（同样不依赖内存池）。
    fw = None
    try:
        from app import fuyao
        fw = fuyao.market_width()
    except Exception as e:
        print(f"[market] fuyao width failed: {e}")       # ASCII（铁律⑥）

    stocks = _cache.get("stocks", {})
    if fw or stocks:
        # ★ 2026-10-24（BK-03）：改 None 安全取值——池内个股的 change_pct/amount 可为
        #   None（scoring.py:1329 自认池内存在 None；快照恢复路径也可能缺列），
        #   旧裸下标 `s["change_pct"]` 会 KeyError ⇒ 整个 overview 接口 500
        #   （fail-closed 反例）。⇒ 缺失值不参与统计（家数口径不变，缺失≠平盘但
        #   归入 flat 的误差远小于整接口 500）。
        def _num(v):
            return v if isinstance(v, (int, float)) else None

        total = len(stocks)
        # ★★ 2026-10-28（阶段 1 · fuyao）：**全市场宽度优先读 fuyao 快照**。
        #   【为什么】内存池是 3236 只（`EXCLUDE_ST=True` + 不含北交所）⇒ 实测
        #     「家数缺 36%、成交额缺 40%」（tencent.py:33-36）；而 fuyao
        #     `prices/snapshot?limit=10000` **一次请求 2.1s 返回 5579 只全市场**（含北交所/ST）。
        #   【收益】① 口径从 3236 → 5579（家数/成交额不再系统性偏小）；
        #     ② 不再遍历内存池（一天 ~1440 次 × 3236 只的循环直接省掉）；
        #     ③ 即使行情缓存冻住，宽度统计仍是最新的（数据源独立）。
        #   【纪律】fail-open：fuyao 未启用/限流/失败 ⇒ 回退下面的原有遍历，行为完全一致。
        #   【口径披露】`stats.width_src` = "fuyao" / "pool"，前端 hover 可辨。
        if fw:
            total = int(fw.get("total") or 0)
            up = int(fw.get("up") or 0)
            down = int(fw.get("down") or 0)
            flat = int(fw.get("flat") or 0)
            suspended = int(fw.get("suspended") or 0)
            avg_chg = float(fw.get("avg_chg") or 0)
            median_chg = float(fw.get("median_chg") or 0)
            pool_amount = float(fw.get("amount_yuan") or 0)
            width_src = "fuyao"
        else:
            # ★ 2026-10-27（P0-2）：**一趟遍历**算完全部宽度指标（fail-open 回退路径）。
            #   旧实现对同一份全池跑了 4 遍（up / down / changes / total_amount 求和），
            #   60s 轮询 ⇒ 每天约 4000 次多余的全池循环（3000+ 只 × 4）。合并后只有 1 遍。
            #   口径逐项对齐旧实现：
            #     · change_pct 缺失 ⇒ 不参与涨/跌/均值/中位数（仍归入 flat，与旧 `total-up-down` 一致）
            #     · change_pct == 0 ⇒ 计入 changes（旧实现同样保留，故 avg/median 含平盘）
            #     · amount 缺失 ⇒ 按 0 累计（仅 fallback 用）
            up = 0
            down = 0
            suspended = 0
            changes = []
            chg_sum = 0.0
            pool_amount = 0.0
            for s in stocks.values():
                chg = _num(s.get("change_pct"))
                if chg is not None:
                    changes.append(chg)
                    chg_sum += chg
                    if chg > 0:
                        up += 1
                    elif chg < 0:
                        down += 1
                pool_amount += _num(s.get("amount")) or 0
            flat = total - up - down                                    # 平盘家数（含缺失）
            avg_chg = round(chg_sum / len(changes), 2) if changes else 0
            median_chg = round(sorted(changes)[len(changes) // 2], 2) if changes else 0
            width_src = "pool"
        # ★ 2026-09-29：改**按板幅**判定（主板10/双创20/北交30/ST5，见 `_limit_counts`）——
        #   此前一刀切 `>=9.9` 在池子只含主板时"碰巧接近正确"，但解屏蔽（A1）后池子含
        #   创业板/科创板（20cm）⇒ 会系统性误判（涨 10% 的 20cm 票不算涨停）。
        # ★★ 2026-09-30（#3 轻量切换）：**优先 rt_k 精确口径**（全市场含北交所/ST、
        #   用 `high_limit` 精确判定），失败自动回退上面的内存近似 —— 见 `_limit_counts_best`。
        limit_up, limit_down, limit_src, limit_meta = _limit_counts_best(stocks)

        # ★★ 2026-10-27（P0-1）：成交额改「**只读**两市指数分时缓存」，不再池内求和。
        #   【为什么】池子是 3236 只（`EXCLUDE_ST=True` + 不含北交所）⇒ 成交额**实测缺约 40%**
        #     （见 tencent.py:33-36）；而 `market_amount` 用 sh000001+sz399001 分时给的是
        #     **真实两市累计**，且 60s TTL 与 overview 轮询同频 ⇒ 正常路径零额外请求。
        #   【纪律】只允许 `peek()`（读缓存），**绝不在此发起抓取** —— `estimate()` 冷缓存会
        #     同步抓 2 个指数（各 timeout=10s），首页接口最坏被拖 20s；与
        #     `_limit_counts_best` 的 peek 纪律同源。
        #   【fail-open】缓存未就绪/不可用 ⇒ 回退池内求和（与旧行为完全一致），绝不返回 0。
        #   【单位】`cum_yi` 是「亿」，这里 ×1e8 还原为「元」——前端按元 /1e8 显示，**契约不变**。
        total_amount = None
        # ★ 2026-10-28：fuyao 的全市场求和（5579 只）优于内存池求和（3236 只，实测缺 40%）
        amount_src = "fuyao_sum" if (fw and pool_amount > 0) else "pool_sum"
        try:
            from app import market_amount
            _amt = market_amount.peek()
            if _amt and _amt.get("available") and _amt.get("cum_yi") is not None:
                total_amount = round(float(_amt["cum_yi"]) * 1e8, 2)
                amount_src = "index_minute"
        except Exception as e:
            print(f"[market] overview amount peek failed: {e}")       # ASCII（铁律⑥）
        if total_amount is None:
            total_amount = round(pool_amount, 2)

        result["stats"] = {
            "total": total,
            "up_count": up,
            "down_count": down,
            "flat_count": flat,
            "limit_up": limit_up,       # 涨停家数
            "limit_down": limit_down,   # 跌停家数
            # ★ 2026-09-30（#3 切换）：**口径披露**（前端 hover 展示）——
            #   "rt_k" = 精确（数据源 `high_limit`，全市场含北交所/ST）；
            #   "board_approx" = 内存池按板幅近似（⚠️ 不含北交所、ST 被排除）。
            #   披露它是**必要**的：同日实测两口径的跌停曾差近一倍（123 vs 65），
            #   不标口径用户会把两个数当同一个。
            "limit_src": limit_src,
            "limit_data_date": limit_meta.get("data_date"),
            "limit_age_sec": limit_meta.get("age_sec"),
            # ★★ 2026-10-28（阶段 2 · fuyao）：涨停**质量**指标 —— 只有 `limit_src=="fuyao"`
            #   时才有值（其它源为 None，前端按 null 隐藏，不伪造 0）：
            #     seal_rate   封板率（0~1，涨停/(涨停+炸板)）
            #     open_count  炸板家数  touched_count 触板家数（涨停+炸板）
            #     boards      连板梯队 [{level,label,count,promotion_rate}]
            "seal_rate": limit_meta.get("seal_rate"),
            "limit_open_count": limit_meta.get("open_count"),
            "limit_touched_count": limit_meta.get("touched_count"),
            "limit_boards": limit_meta.get("boards"),
            "avg_change_pct": avg_chg,                                    # 平均涨跌幅
            "median_change_pct": median_chg,                              # 中位数
            # ★ 2026-10-28（口径披露）：宽度统计的数据源 ——
            #   "fuyao" = 全市场 5579 只（含北交所/ST，推荐）；"pool" = 内存池 3236 只（缺 36%）。
            "width_src": width_src,
            # 停牌家数（fuyao 才有该信息：有行情行但 volume=0）。口径变更时用于解释家数差。
            "suspended_count": suspended,
            # 总成交额（元；前端 /1e8 显示为亿）
            "total_amount": total_amount,
            # ★ 2026-10-27：口径披露（不参与渲染，排查用）——
            #   "index_minute" = 沪深指数分时（真实两市额，推荐）；
            #   "pool_sum" = 内存池求和（分时缓存不可用时的 fallback，⚠️ 缺约 40%）。
            "total_amount_src": amount_src,
        }
        # ★ 2026-09-25（用户需求 1）：大小盘风格 / 黄白线背离 —— 复用**同一份**内存缓存
        #   （零新增请求、零新增数据源）。看盘序"9:30-10:00 定方向"缺的那一层。
        #   真实指数涨幅取自上面已拉到的 indices（对照用，见 `_size_style` 注释①）。
        _idx_pct = next((i["change_pct"] for i in result["indices"]
                         if i["name"] == "上证指数"), None)
        result["style"] = _size_style(stocks, _idx_pct)
    else:
        result["style"] = {"available": False, "note": "行情缓存未就绪"}

    # ── 第三部分：仅盘中才触发后台刷新（盘后/周末数据静态，无需重拉）──
    # A 股数据仅盘中有时效性：盘后/周末启动时已从收盘快照恢复缓存（见 main.py），
    # 这里不再触发全量扫描，避免无意义的 2-4 分钟等待。
    if _is_trading_hours() and (not stocks or datetime.now().timestamp() - _cache.get("last_update", 0) > 120):
        background_tasks.add_task(refresh_all_stocks)   # 非阻塞，立即返回响应

    return result


@router.get("/temperature")
def market_temperature():
    """
    市场环境温度（0~100）：独立的「大盘环境」信号，用于和个股评分并列参考。

    组成：市场宽度(全市场涨跌) + 大盘趋势(上证综指) + 北向资金(★ 已停止披露，实际不参与)。
    返回：temperature、level(过冷/偏冷/中性/偏热/过热)、advisory(一句话建议)、
          buy_threshold(建议买入线，冷市上调)、breadth、index、northbound。

    说明：本接口【不改个股评分】，只量化市场环境。同步端点（含网络抓取），
    FastAPI 自动放线程池，不阻塞事件循环；结果缓存 60 秒。
    """
    # 命中缓存直接返回
    now = time.time()
    with _temp_lock:
        c = _temp_cache["data"]
        if c and now - _temp_cache["ts"] < TEMP_TTL:
            return c

    stocks = _cache.get("stocks", {})
    if not stocks:
        return {"temperature": None, "level": "加载中",
                "advisory": "行情数据加载中，请稍候", "cache_status": "loading"}

    # ── 1. 市场宽度（全市场涨跌）──
    total = len(stocks)
    up = sum(1 for s in stocks.values() if s.get("change_pct", 0) > 0)
    down = sum(1 for s in stocks.values() if s.get("change_pct", 0) < 0)
    # ★ 2026-09-29：与 `market_overview` **同口径**（按板幅，见 `_limit_counts` 注释）——
    #   两处此前各写一遍 `>=9.9`，解屏蔽后会同时错，且"页面两个涨跌停家数不一致"的风险重现。
    # ★★ 2026-09-30（#3 轻量切换）：两处**必须一起**切到「rt_k 精确优先」——
    #   只切一处会**重新制造**"同一页两个涨跌停家数"的问题（正是上一行注释要防的事）。
    limit_up, limit_down, limit_src, limit_meta = _limit_counts_best(stocks)
    chgs = [s.get("change_pct", 0) for s in stocks.values()]
    avg_chg = sum(chgs) / len(chgs) if chgs else 0
    breadth = _breadth_score(up, down, limit_up, limit_down, total, avg_chg)

    # ── 2. 大盘趋势（上证综指 vs MA + 动量）──
    try:
        klines = get_kline("000001", period="day", count=120)
        idx_score, idx_info = _index_trend_score(klines)
    except Exception as e:
        print(f"[temperature] 大盘趋势计算失败: {e}")
        idx_score, idx_info = 50.0, {}

    # ── 3. 北向资金（★ 2024-08-19 起已停止披露 ⇒ 恒为 0；
    #      下面用真值判断 `nb.get("total_net")` ⇒ 0 自动跳过、权重补给宽度/趋势）──
    nb_net = None
    try:
        from app.eastmoney import get_northbound
        nb = get_northbound()
        if nb and nb.get("total_net"):
            nb_net = nb["total_net"]
    except Exception:  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
        pass

    # 加权合成：有北向数据时计入（0.1），否则把权重补给宽度/趋势
    if nb_net is not None:
        nb_score = 50 + max(-20, min(20, nb_net / 1e8 * 0.4))   # ±100亿 → ±20
        temperature = breadth * 0.5 + idx_score * 0.4 + nb_score * 0.1
        nb_available = True
    else:
        temperature = breadth * 0.55 + idx_score * 0.45
        nb_available = False

    temperature = round(temperature, 1)
    level, advisory, buy_threshold = _level_advisory(temperature)

    result = {
        "temperature": temperature,
        "level": level,
        "advisory": advisory,
        "buy_threshold": buy_threshold,
        "breadth": {
            "up": up, "down": down,
            "limit_up": limit_up, "limit_down": limit_down,
            "ratio": round(up / max(down, 1), 2),
            "avg_change_pct": round(avg_chg, 2),
            # ★ 2026-09-30（#3）：与 `overview.stats.limit_src` 同源同口径（两处一起切）
            "limit_src": limit_src,
        },
        "index": idx_info,
        "northbound_net": nb_net,
        "northbound_available": nb_available,
        "cache_status": "ready",
    }
    with _temp_lock:
        _temp_cache["data"] = result
        _temp_cache["ts"] = now
    return result


@router.get("/realtime")
def market_realtime(
    page: int = 1, size: int = 50,
    sort_by: str = "change_pct", order: str = "desc"
):
    # ★ 2026-10-25（BK-31）：参数收口——旧实现 size 无上限，?size=999999 会把
    #   全市场 ~5400 行整包返回（内存/带宽放大器，匿名可打）。
    page = max(1, int(page or 1))
    size = max(1, min(int(size or 50), 200))
    """
    全A股实时行情分页接口。

    参数（Query 参数，前端 URL 上拼接）：
      page:    页码，从 1 开始
      size:    每页条数
      sort_by: 排序字段（支持中文别名，如 "涨跌幅"）
      order:   "desc"降序 / "asc"升序

    响应示例：
      { data: [...], total: 4500, page: 1, size: 50, cache_status: "ready" }
    """
    stocks = _cache.get("stocks", {})
    if not stocks:
        # 缓存还没准备好（首次启动），返回空 + loading 状态，前端可据此显示加载中
        return {"data": [], "total": 0, "page": page, "size": size, "cache_status": "loading"}

    stock_list = list(stocks.values())

    # 排序字段中英文映射（前端可能传中文也可能传英文）
    sort_map = {
        "change_pct": "change_pct", "涨跌幅": "change_pct",
        "amount": "amount", "成交额": "amount",
        "turnover_rate": "turnover_rate", "换手率": "turnover_rate",
        "amplitude": "amplitude", "振幅": "amplitude",
        "price": "price", "最新价": "price",
        "volume": "volume", "成交量": "volume",
    }
    sort_key = sort_map.get(sort_by, "change_pct")   # 未知字段默认按涨跌幅
    reverse = order != "asc"                          # 默认降序（高的在前）
    # 按指定字段排序；x.get(sort_key) or 0 防止 None 报错
    stock_list.sort(key=lambda x: x.get(sort_key) or 0, reverse=reverse)

    total = len(stock_list)
    start = (page - 1) * size
    # 列表切片：取当前页的数据。类比 JS 的 arr.slice(start, start+size)
    page_data = stock_list[start:start + size]

    return {
        "data": page_data,
        "total": total,
        "page": page,
        "size": size,
        "cache_status": "ready",
    }


@router.get("/index-kline/{symbol}")
def index_kline(symbol: str, period: str = "day"):
    """
    大盘指数 K线。
    symbol: 指数代码如 "000001"（上证）。路径参数用 {symbol} 占位。
    """
    return get_kline(symbol, period=period, count=180)


@router.get("/refresh-status")
def refresh_status():
    """查询缓存刷新状态（前端轮询这个接口判断数据是否就绪）。

    ★★ 2026-11-27（用户："持仓状态一直卡在行情 09:37"）：并入 `cache_meta()` 的
      **刷新诊断**。原版只返回"上次成功是什么时候"，回答不了"为什么一直没成功" ——
      线上 09:37:59 之后 11 小时零刷新、手动 force 触发 180s 也无变化，
      而三条静默退出路径（内存高压 / 不完整 / 异常）**全都只 return 旧缓存不留痕**
      ⇒ 只能靠猜。现在 `last_result` + `last_detail` + `fail_streak` 直接给出原因。
    """
    from app.tencent import cache_meta
    m = cache_meta()
    last = _cache.get("last_update", 0)
    return {
        "stock_count": m.get("n", 0),
        # 时间戳转可读时间；last=0（未刷新）时显示"未刷新"
        # ★ 2026-10-24（BK-08）：fromtimestamp 不带 tz 走服务器本地时区（生产 UTC）⇒ 显示差 8h
        #   —— 同文件已两次裁决过此坑，显式给北京时间。
        "last_update": datetime.fromtimestamp(
            last, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") if last else "未刷新",
        "total_codes": len(_ALL_CODES),
        # ★ 2026-11-27 新增：为什么没刷新
        "valid_codes": m.get("valid_codes"),
        "last_attempt": m.get("last_attempt"),
        "last_ok": m.get("last_ok"),
        "last_result": m.get("last_result"),
        "last_detail": m.get("last_detail"),
        "fail_streak": m.get("fail_streak"),
        "from_snapshot": m.get("from_snapshot"),
        "data_date": m.get("data_date"),
        "age_sec": m.get("age_sec"),
    }


@router.get("/trigger-refresh")
def trigger_refresh(background_tasks: BackgroundTasks,
                    _user: dict = Depends(get_current_user)):
    """手动触发缓存刷新（force=True，忽略 60 秒冷却）"""
    background_tasks.add_task(refresh_all_stocks, force=True)
    return {"status": "refreshing"}


# ══════════════════════════════════════════════════════════════════════════
#  市场底确认清单（★ 2026-10-18，**纯观察器，不产生买卖信号**）
#  设计/口径见 `app/policy_bottom_watch.py` 模块头（含预登记声明）。
#  ⚠️ 只有第①条（国家队公告）可人工打勾 —— 无结构化数据源，打勾权在人。
# ══════════════════════════════════════════════════════════════════════════
@router.get("/policy-bottom")
def policy_bottom(date: Optional[str] = Query(None, description="交易日，缺省=当天")):
    """读清单：已落库的直接返回；没有则**现算**（不落库，避免与日批口径打架）。"""
    from app import policy_bottom_watch as pbw
    day = (date or "").strip()[:10] or None
    d = pbw.load(day) if day else pbw.load()
    if d:
        return d
    return pbw.evaluate(day)


@router.post("/policy-bottom/confirm")
def policy_bottom_confirm(
        checked: int = Query(1, ge=0, le=1, description="1=打勾 / 0=取消"),
        note: str = Query("", description="备注（哪家、什么公告）"),
        date: Optional[str] = Query(None, description="交易日，缺省=当天"),
        _user: dict = Depends(get_current_user)):
    """第①条（国家队公告）人工打勾 —— 唯一人工项；打勾后**立即重算并落库**。"""
    from app import policy_bottom_watch as pbw
    return pbw.confirm_nation_team((date or "").strip()[:10], bool(checked), note)


# ★ 2026-10-19：第①条的**自动提示**（巨潮公告）。只提示、不打勾 —— 打勾仍走上面那个接口。
@router.get("/policy-bottom/announcements")
def policy_bottom_announcements(
        date: Optional[str] = Query(None, description="交易日，缺省=最近已完成交易日")):
    """读最近一次自动扫描结果（日批写入；不在这里发起网络请求）。"""
    from app import policy_bottom_watch as pbw
    from app import policy_announcements as pa
    day = (date or "").strip()[:10] or pbw._default_day()
    d = pa.load(day)
    if d is None:
        return {"date": day, "hits": [], "hit_count": 0, "scanned": None,
                "ok": None, "error": "", "text": "自动检查：尚未运行（日批上线后自动填充）"}
    d["text"] = pa.summarize(d)
    return d


@router.post("/policy-bottom/announcements/refresh")
def policy_bottom_announcements_refresh(
        date: Optional[str] = Query(None, description="交易日，缺省=最近已完成交易日"),
        _user: dict = Depends(get_current_user)):
    """手动重扫（不推企微）。用于验证链路 / 盘中临时想看有没有新公告。"""
    from app import policy_bottom_watch as pbw
    from app import policy_announcements as pa
    day = (date or "").strip()[:10] or pbw._default_day()
    r = pa.scan_and_store(day, push=False)
    r["text"] = pa.summarize(r)
    return r


# ★ 2026-10-19：第①条的**份额异动证据**（上交所官方；连续 2 日 ≥8% ⇒ 自动打勾）
@router.get("/policy-bottom/etf-shares")
def policy_bottom_etf_shares(
        date: Optional[str] = Query(None, description="交易日，缺省=最近已完成交易日")):
    """读最近一次份额异动扫描结果（日批写入；不在这里发起网络请求）。"""
    from app import policy_bottom_watch as pbw
    from app import etf_share_watch as esw
    day = (date or "").strip()[:10] or pbw._default_day()
    d = esw.load(day)
    if d is None:
        return {"date": day, "rows": [], "suspicious": [], "count": 0,
                "confirmed": False, "ok": None,
                "text": "份额异动：尚未运行（日批上线后自动填充）"}
    d["ok"] = True
    d["text"] = esw.summarize(d)
    return d


@router.get("/style-spread")
def style_spread_panel(
        days: int = Query(5, ge=2, le=20,
                          description="分化度的回看窗口（交易日）"),
        lookback: int = Query(20, ge=5, le=60,
                              description="返回多少天的滚动序列")):
    """风格分化：**钱在权重还是在成长**（`app.style_spread.build`）。

    ★★ 2026-11-13（用户要求 ③）：把分化度做成观察器里的独立块。

    为什么值得常驻：实测 17 个 `coach.gate_add` 触发日的 T+5 ——
      上证50 -0.83% ｜ 沪深300 -1.85% ｜ 中证1000 -2.50% ｜ 创业板 -4.36%
    ⇒ 同一个信号，方向错了代价约 5 倍。而分化度是有区分力的前置变量
      （上证50@4pp 口径：强分化创业板 T+5 -3.38%；弱分化 -6.13% 胜率 **0%**）。

    ⚠️ **零外部请求**：只读 `backtest_prices`（日批回填）。
    ⚠️ 数据是**日频**、当日 15:40 后才含当日收盘 ⇒ 返回里带 `as_of`，
      前端必须显示它，不能让人以为这是盘中实时值。
    ⚠️ 不需要登录：观察器公开数据（与 `/policy-bottom` 同级）。
    """
    from app import style_spread as ss
    return ss.build(days=days, lookback=lookback)


@router.post("/policy-bottom/etf-shares/refresh")
def policy_bottom_etf_shares_refresh(
        date: Optional[str] = Query(None, description="交易日，缺省=最近已完成交易日"),
        _user: dict = Depends(get_current_user)):
    """手动重算份额异动（不推企微）。"""
    from app import policy_bottom_watch as pbw
    from app import etf_share_watch as esw
    day = (date or "").strip()[:10] or pbw._default_day()
    r = esw.scan_and_store(day, push=False)
    r["text"] = esw.summarize(r)
    return r


# ══════════════════════════════════════════════════════════════════════════
#  情绪快照 v0（GET /api/market/emotion，2026-09-25 交易方法论落地计划 A3）
#  内容：涨停/跌停家数、昨日涨停股今日表现（赚钱效应）、连板高度（近似口径）
#  数据：全市场行情内存缓存（零额外请求）+ backtest_prices 近 8 个交易日收盘
#        （**每日一次**批量查询后进程内缓存，~32k 行一次性，egress 可控）
#  口径注：连板/涨停判定用 ≥9.5% 近似（10cm 主板口径，20cm/ST 未细分），
#          zzshare 官方口径接入后替换（Phase B1）。
# ══════════════════════════════════════════════════════════════════════════
_EMOTION_CLOSES = {"date": None, "closes": None}   # {code: {date: close}} 近 8 个交易日
_EMOTION_VERDICT_TTL = 120
_emotion_light = {"ts": 0.0, "val": None}

# ★ 2026-09-25（egress 治理，探针实测驱动）：`_emotion_closes_map()` 的**本机 gzip 持久缓存**。
#   原先只有**进程内**缓存 ⇒ 每重启一个新进程就整批重读一次
#   （实测 46 分钟内 4 次 / 2.68 万行 / ≤2.15MB；本地 `run.py --reload` 改代码即重启 ⇒ 一天可几十次）。
#   指纹 = `backtest_prices` 的 `MAX(date)`（**单行**查询、几十字节；该表日更 ⇒ 每天失效一次）。
#   ⚠️ 与 l3 / flow 同款纪律：指纹取不到 ⇒ **不走缓存、直接回源**（正确性优先）。
_EMOTION_CLOSES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "emotion_closes.json.gz")
_EMOTION_CLOSES_DISK_TTL = 12 * 3600


def _closes_fingerprint():
    """`backtest_prices` 最新交易日（单行查询）。取不到返回 None（⇒ 调用方回源）。"""
    try:
        from app.database import db
        r = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices")
        return str((r or {}).get("d") or "") or None
    except Exception:
        return None


def _closes_disk_load(ver):
    """本机缓存（零 egress）。指纹不符 / 过期 / 异常 ⇒ None。"""
    if ver is None:
        return None
    try:
        if not os.path.exists(_EMOTION_CLOSES_PATH):
            return None
        with gzip.open(_EMOTION_CLOSES_PATH, "rt", encoding="utf-8") as f:
            obj = json.load(f)
        if str(obj.get("ver")) != str(ver):
            return None
        if time.time() - float(obj.get("ts") or 0) > _EMOTION_CLOSES_DISK_TTL:
            return None
        return obj.get("closes") or None
    except Exception:
        return None


def _closes_disk_save(ver, closes):
    """写本机缓存（原子替换）。空结果 / 指纹缺失不写（下次仍会重试）。"""
    if ver is None or not closes:
        return
    try:
        os.makedirs(os.path.dirname(_EMOTION_CLOSES_PATH), exist_ok=True)
        tmp = _EMOTION_CLOSES_PATH + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump({"ver": ver, "ts": time.time(), "closes": closes}, f,
                      ensure_ascii=False)
        os.replace(tmp, _EMOTION_CLOSES_PATH)
    except Exception as e:
        print(f"[market] emotion closes 本机缓存写入失败: {e}")    # ASCII（铁律⑥）


def _num_or_none(v):
    """安全转 float；**转不动就返回 None**（而不是 0）。

    ★ 2026-09-25（emotion 二次 500）：为什么必须区分 `None` 与 0 ——
      · `None` ⇒ 调用方走"**数据缺失，跳过**"（如 `if yc:`）
      · `0`    ⇒ 会被当成**真实数值**参与除法/比较 ⇒ 除零、或把"没有数据"误判成
                 "涨跌幅 0%"（脏数据伪装成有效值，比崩掉更难发现）。
    兼容 PG 的 TEXT 列、东财风格的 `'-'`/`''`、以及 `None`。
    """
    try:
        if v is None or v == "" or v == "-":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _emotion_closes_map():
    """近 8 个交易日全市场收盘（每日一次批量查询，进程内缓存）。"""
    from app.flash import rules as _rules
    today = _rules.beijing_now().strftime("%Y-%m-%d")
    if _EMOTION_CLOSES["date"] == today and _EMOTION_CLOSES["closes"] is not None:
        return _EMOTION_CLOSES["closes"]
    # ★ 本机持久缓存（跨进程 / 跨重启）：指纹没变就别再整批读一次（见上方常量注释）
    ver = _closes_fingerprint()
    disk = _closes_disk_load(ver)
    if disk is not None:
        print(f"[market] emotion closes 命中本机缓存（{len(disk)} 只）-> 零 Supabase 流量")
        _EMOTION_CLOSES.update({"date": today, "closes": disk})
        return disk
    closes: Dict[str, Dict[str, float]] = {}
    # ★ 2026-09-25：rows 必须**预置** —— 原先只在 `if _max_d:` 分支内赋值，一旦取不到
    #   MAX(date)（空表/查询异常），下面的 `for r in rows or []` 会抛 UnboundLocalError；
    #   该异常被下方 except 吞掉（只 print）⇒ closes 为空 ⇒ 进而让 market_emotion 的
    #   `dates_all[-1]` 空列表索引崩成 500。两处都要修（这里是上游）。
    rows = []
    try:
        from app.database import db
        # date 列是 TEXT：先取最新交易日，再用 ISO 字符串比较取近 9 天
        _mx = db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices")
        _max_d = str((_mx or {}).get("d") or "")
        if _max_d:
            _start = (datetime.strptime(_max_d, "%Y-%m-%d")
                      - timedelta(days=9)).strftime("%Y-%m-%d")
            rows = db.fetch(
                "SELECT code, date, close FROM backtest_prices "
                "WHERE date >= %s ORDER BY code, date LIMIT 60000", (_start,))
        for r in rows or []:
            # ★ 2026-09-25：逐行安全转换 —— 原先 `float(r.get("close") or 0)` 若撞上一个
            #   坏值（`'-'`/空串）会抛异常并被**外层 except 整批吞掉** ⇒ `closes` 只填到
            #   坏行就静默中断（缺数据不是崩，最容易被误当成"就是这样"）。
            #   现在：坏行只**跳过该行**（不填 0，免得被当成真实收盘价），其余继续。
            _c = _num_or_none(r.get("close"))
            if _c is None:
                continue
            closes.setdefault(str(r.get("code")), {})[str(r.get("date"))] = _c
    except Exception as e:
        print(f"[market] emotion closes load failed: {e}")
    _closes_disk_save(ver, closes)
    _EMOTION_CLOSES.update({"date": today, "closes": closes})
    return closes


# ── ★★ 2026-09-26：「昨涨停」口径的**日期锚**（用户提问推动，见 market_emotion 内注释）──
def _price_date() -> str:
    """当前**行情价格所属的交易日** P（YYYY-MM-DD）。

    【为什么需要它】`stocks`（内存行情）与 `closes`（`backtest_prices`，**日批回填**）
      的时点不同步，而"昨涨停表现"= `price / close(名单日)` ⇒ 必须先知道 `price` 是哪天的。
    【规则】交易日且已过 **9:15** ⇒ 今天（竞价/盘中/午休/收盘后价格都是今天的）；
      否则（<9:15 的盘前、周末、节假日）⇒ `latest_completed_trading_day()`
      —— 此时手里的价格本就是"最近已完成交易日"的收盘。
    【与 `latest_completed_trading_day()` 的区别】那个是"**已完成**日"（15:00 分界）：
      盘中它给昨天，而盘中价格是今天 ⇒ **两者不可互换**（详见下方 `d_prev` 注释）。
    """
    from app.flash import rules as _rules
    now = _rules.beijing_now()
    if _rules.is_trading_day(now) and (now.hour * 100 + now.minute) >= 915:
        return now.strftime("%Y-%m-%d")
    return _rules.latest_completed_trading_day(now)


def _prev_trading_day(day: str) -> Optional[str]:
    """`day` 的**前一个交易日**（跳过周末 + `HOLIDAYS`）。无则 None。

    ⚠️ 与 `_shift_days`（自然日近似）**不同** —— 这里是真交易日回退；
      循环上限 15 天足以跨过春节/国庆连休（与 `latest_completed_trading_day` 同策）。
    """
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    from app.flash import rules as _rules
    try:
        d = _dt.strptime(str(day)[:10], "%Y-%m-%d") - _td(days=1)
    except (TypeError, ValueError):
        return None
    for _ in range(15):
        if _rules.is_trading_day(d):
            return d.strftime("%Y-%m-%d")
        d -= _td(days=1)
    return None


# ── ★ 2026-09-25：情绪快照每日落库（用户需求「成功返回了就入库」）────────────
#   目的：① 复盘/回放能看到历史情绪；② 不再只有当日值、历史不可追。
#   ⚠️ 为什么"每天只写一次"：market_emotion() 自带 120s 判读缓存 ⇒ 若每次算成都写库，
#      一天会写几百次（写放大 + 产生 dead tuple）。用进程内标记 + date 主键 upsert 兜底。
#   ⚠️ 为什么只在**交易日**写：休市日返回的是"最近交易日快照"（trading_day=False），
#      写进去会把真实交易日那天的数据覆盖成同一份 ⇒ 破坏历史口径（用户已在界面看到
#      "休市日·显示最近交易日数据"标注）。
_EMOTION_SAVED = {"date": None}
_EMOTION_TABLE_READY = False
_EMOTION_KEEP_DAYS = 400          # 保留约一年半够回放；同时防无限增长（同 db_retention 思路）

# ★ 2026-09-25：收盘后补记的「实际结果」列（P3 对账用）。列名集中一处 ⇒ 建表/加列/读取不漂移。
_EMOTION_CLOSE_COLS = ("close_as_of", "close_up", "close_down", "close_limit_up",
                       "close_limit_down", "close_max_streak",
                       "close_prev_limit_today_pct", "close_verdict")

# ★★ 2026-09-25（竞价段评估 #1）：竞价窗口（9:15-9:25）的快照字段。
#   【为什么必须落库】竞价数据**只在 9:15-9:25 这 10 分钟存在**（内存行情里的 open/amount），
#     不落库就**永久丢失** ⇒ ① 没有参照系：看不出"高开 47 家、平均 +0.8%"算强还是弱；
#     ② 永远无法回测"竞价强度 → 当日走势"（A4 竞价看板的校准依据）。
#     同库已有同款模式可照抄（`close_*` 双字段、`market_tail_snapshot` 尾盘基线）。
#   【与 close_* 的区别】`close_*` = 收盘实际；`auction_*` = **开盘前的定调**。
#     ⚠️ 语义边界：`auction_*` **只在 9:15-9:25 窗口内写**，且**允许窗口内重复覆盖**
#       （9:25 定稿值最重要）；窗口外一律不写 —— 9:25 后的 `amount` 已含连续竞价成交，
#       写成"竞价额"会失真（与后端 `amount_note` 的诚实标注同一条纪律）。
_EMOTION_AUCTION_COLS = ("auction_as_of", "auction_count", "auction_avg_gap",
                         "auction_up_open", "auction_down_open",
                         "auction_avg_gap_all", "auction_total_amount_wan")

# ★★ 2026-11-01（「早盘复盘」标签页）：**11:30 早盘定稿**字段。
#   【为什么必须落库】`market_emotion_daily` 的 date 是主键、盘中反复覆盖 ⇒
#     15:00 之后再打开页面，内存池里已是**收盘**数据 ⇒ 读实时就会把下午的行情
#     当成"早盘"。而"早盘复盘"这一页的全部意义就是**上午 09:30-11:30 那段的定稿**。
#   【语义边界】`am_*` 只在 11:30-11:40 写一次（`mark_schedule_done` 幂等），
#     窗口外一律不写；缺失时消费方必须显示「该日未留存」，**不得用收盘值冒充**。
#   【与 close_* 的关系】`close_*` = 全天定稿，`am_*` = 上午定稿；两者并列存放，
#     互不覆盖（与 auction_* / close_* 同一套多组字段模式）。
_EMOTION_AM_COLS = ("am_as_of", "am_up", "am_down", "am_limit_up",
                    "am_limit_down", "am_max_streak", "am_verdict", "am_amount_yi")


def _ensure_emotion_table() -> None:
    """建表（幂等）+ **幂等加列**。★ 数值列一律 TEXT —— SQLite/PostgreSQL 双库零风险。"""
    global _EMOTION_TABLE_READY
    if _EMOTION_TABLE_READY:
        return
    from app.database import db
    db.execute("""
        CREATE TABLE IF NOT EXISTS market_emotion_daily (
            date TEXT PRIMARY KEY,
            as_of TEXT,
            trading_day TEXT,
            up TEXT, down TEXT,
            limit_up TEXT, limit_down TEXT,
            prev_limit_count TEXT, prev_limit_today_pct TEXT,
            max_streak TEXT, leader TEXT, leader_name TEXT,
            verdict TEXT,
            created_at TEXT,
            close_as_of TEXT,
            close_up TEXT, close_down TEXT,
            close_limit_up TEXT, close_limit_down TEXT,
            close_max_streak TEXT, close_prev_limit_today_pct TEXT,
            close_verdict TEXT,
            auction_as_of TEXT,
            auction_count TEXT, auction_avg_gap TEXT,
            auction_up_open TEXT, auction_down_open TEXT,
            auction_avg_gap_all TEXT, auction_total_amount_wan TEXT,
            am_as_of TEXT,
            am_up TEXT, am_down TEXT, am_limit_up TEXT, am_limit_down TEXT,
            am_max_streak TEXT, am_verdict TEXT, am_amount_yi TEXT
        )
    """)
    # ★ 2026-09-25：`CREATE TABLE IF NOT EXISTS` **不会**给已存在的表加列 ⇒ 老库需补 ALTER。
    #   逐列 `try/except` 忽略"列已存在"（双库的报错文案不同，故不匹配具体错误文本）。
    for _c in (_EMOTION_CLOSE_COLS + _EMOTION_AUCTION_COLS + _EMOTION_AM_COLS):
        try:
            db.execute(f"ALTER TABLE market_emotion_daily ADD COLUMN {_c} TEXT")
        except Exception:  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
            pass
    _EMOTION_TABLE_READY = True


def _load_emotion_daily(day: str) -> Dict:
    """读 `market_emotion_daily` 当天那行（无则返回 `{}`）。失败静默。"""
    try:
        _ensure_emotion_table()
        from app.database import db
        r = db.fetch_one("SELECT * FROM market_emotion_daily WHERE date = %s", (day,))
        return dict(r) if r else {}
    except Exception:
        return {}


def _emotion_daily_row(day: str, val: Dict, after_close: bool, old: Dict,
                       auction: bool = False, am: bool = False) -> Dict:
    """把一次情绪快照组装成"整行"（**双库安全的写法**）。

    ⚠️⚠️ 为什么必须组装成**整行**：`db.upsert` 在 PG 下只更新传入的列，但在 **SQLite 分支
    实际是 `INSERT OR REPLACE` —— 整行替换，未提供的列会被清空**。只传 `close_*` 会在本地
    把主字段抹掉（而线上是好的）⇒ 这种"双库行为不一致"最难查。
    ⇒ 一律：**先读当天已有行 → 合并 → 写全字段**。

    三组字段（各自独立、互不覆盖）：
      · 主字段（盘前/首次算出）= 当日**预判**
      · `close_*`（收盘后算出）  = 当日**实际结果**（对账用）
      · `auction_*`（**仅 9:15-9:25 窗口**，`auction=True` 时写）= 开盘前**定调**
        ⇒ ⚠️ 竞价组**允许窗口内重复覆盖**（9:25 定稿值最重要），其余两组保持"写一次"语义。
    """

    def _s(v):
        return None if v is None else str(v)

    base = {
        "date": day, "as_of": old.get("as_of"),
        "trading_day": old.get("trading_day"),
        "up": old.get("up"), "down": old.get("down"),
        "limit_up": old.get("limit_up"), "limit_down": old.get("limit_down"),
        "prev_limit_count": old.get("prev_limit_count"),
        "prev_limit_today_pct": old.get("prev_limit_today_pct"),
        "max_streak": old.get("max_streak"),
        "leader": old.get("leader"), "leader_name": old.get("leader_name"),
        "verdict": old.get("verdict"),
        "created_at": old.get("created_at"),
        "close_as_of": old.get("close_as_of"),
        "close_up": old.get("close_up"), "close_down": old.get("close_down"),
        "close_limit_up": old.get("close_limit_up"),
        "close_limit_down": old.get("close_limit_down"),
        "close_max_streak": old.get("close_max_streak"),
        "close_prev_limit_today_pct": old.get("close_prev_limit_today_pct"),
        "close_verdict": old.get("close_verdict"),
        # ★ 竞价组（默认从已有行继承 —— 缺了这几行，SQLite 的整行替换会把竞价数据抹掉）
        "auction_as_of": old.get("auction_as_of"),
        "auction_count": old.get("auction_count"),
        "auction_avg_gap": old.get("auction_avg_gap"),
        "auction_up_open": old.get("auction_up_open"),
        "auction_down_open": old.get("auction_down_open"),
        "auction_avg_gap_all": old.get("auction_avg_gap_all"),
        "auction_total_amount_wan": old.get("auction_total_amount_wan"),
        # ★ 早盘定稿组（同样必须继承 —— SQLite 分支是整行替换，漏一个就抹掉历史）
        "am_as_of": old.get("am_as_of"),
        "am_up": old.get("am_up"), "am_down": old.get("am_down"),
        "am_limit_up": old.get("am_limit_up"),
        "am_limit_down": old.get("am_limit_down"),
        "am_max_streak": old.get("am_max_streak"),
        "am_verdict": old.get("am_verdict"),
        "am_amount_yi": old.get("am_amount_yi"),
    }
    if base["created_at"] is None:
        base["created_at"] = _bj_now().isoformat()

    if am:
        # 11:30 早盘定稿 ⇒ 只写 `am_*`（主字段/close_*/auction_* 一律保持原值）
        base.update({
            "am_as_of": _s(val.get("as_of")),
            "am_up": _s(val.get("up")), "am_down": _s(val.get("down")),
            "am_limit_up": _s(val.get("limit_up")),
            "am_limit_down": _s(val.get("limit_down")),
            "am_max_streak": _s(val.get("max_streak")),
            "am_verdict": val.get("verdict"),
            "am_amount_yi": _s(val.get("amount_yi")),
        })
    elif auction:
        # 竞价窗口（9:15-9:25）⇒ 写 `auction_*`（**允许覆盖**：9:25 的定稿值才是最终口径）
        a = val.get("auction") or {}
        base.update({
            "auction_as_of": _s(val.get("as_of")),
            "auction_count": _s(a.get("count")),
            "auction_avg_gap": _s(a.get("avg_gap")),
            "auction_up_open": _s(a.get("up_open")),
            "auction_down_open": _s(a.get("down_open")),
            "auction_avg_gap_all": _s(a.get("avg_gap_all")),
            "auction_total_amount_wan": _s(a.get("total_amount_wan")),
        })
    elif after_close:
        # 收盘后 ⇒ 只补 `close_*`（**主字段保留盘前预判的原值**，这是对账的前提）
        base.update({
            "close_as_of": val.get("as_of"),
            "close_up": _s(val.get("up")), "close_down": _s(val.get("down")),
            "close_limit_up": _s(val.get("limit_up")),
            "close_limit_down": _s(val.get("limit_down")),
            "close_max_streak": _s(val.get("max_streak")),
            "close_prev_limit_today_pct": _s(val.get("prev_limit_today_pct")),
            "close_verdict": val.get("verdict"),
        })
    elif not old.get("verdict"):
        # 盘前/盘中且**尚无预判** ⇒ 记为首个"预判"（已存在则不动，保持"第一次算成"的口径）
        base.update({
            "as_of": val.get("as_of"),
            "trading_day": _s(val.get("trading_day")),
            "up": _s(val.get("up")), "down": _s(val.get("down")),
            "limit_up": _s(val.get("limit_up")), "limit_down": _s(val.get("limit_down")),
            "prev_limit_count": _s(val.get("prev_limit_count")),
            "prev_limit_today_pct": _s(val.get("prev_limit_today_pct")),
            "max_streak": _s(val.get("max_streak")),
            "leader": _s(val.get("leader")), "leader_name": _s(val.get("leader_name")),
            "verdict": val.get("verdict"),
        })
    return base


def _live_data_trustworthy(val: Dict, day: str) -> bool:
    """这批行情是否**确实属于 `day` 这一天且是实时**（拦截"旧数据套今天键"）——
    预判 / 竞价 / 早盘定稿 / 收盘四个写入分支**一视同仁**。

    ★★ 2026-11-13 实测事故（首版只保护收盘 `close_*`）：
      【旧守卫的漏洞】`_save_emotion_daily` 原来只挡 `_price_date() != today`，
        而 `_price_date()` 是**纯时钟**判断（交易日且已过 9:15 ⇒ 直接返回今天），
        **完全不看行情缓存里到底有没有今天的数据**。因此盘后任何一次调用
        （前端轮询 `/market/emotion`、清单计算、手工调试…）都能穿过守卫：
          · 缓存为空 ⇒ 写出 `close_up=None` ⇒ **把当天已有的真值覆盖成 None**；
          · 缓存冻结在上一交易日 ⇒ 写出与昨日**完全相同**的 up/down。
      【实测证据】
        · 10-16 与 10-15 都是 388/4607、10-26 与 10-23 都是 4076/832（冻结）；
        · 2026-11-13 22:14 一次盘后调用，把 11-13 的 2103/2668 覆盖成 None
          （已手工还原）。
      【为什么以前没被发现】`policy_bottom_watch._breadth_series` 有冻结检测，
        会把这类行标 `insufficient` **剔除**——表现成"清单少一条"，不报错。
        而 `close_as_of` 的校验（日期 == 行日期）**形同虚设**：它存的是
        `val["as_of"]` = `_bj_now()`（**写入时刻**），恒等于行日期。

    ★★ 2026-12-20（自主推进阶段 3b，MEMORY §2「写入日」遗留项收口）：同一漏洞在
      **盘前「预判」主字段**上一直没补 —— 生产库 55 行里 8 行的"预判"与前一日收盘宽度
      **完全相同**（如 11-11 09:26 写入 3989/851 = 11-10 收盘），其中 2 行发生在 10-24
      时钟守卫上线**之后**（缓存冻结在昨日）。⇒ 四道判据推广到所有分支。

    四道判据（任一不满足即拒写，**宁缺勿错**）：
      1. `has_live` 必须为真 —— 没有实时行情就没有今天的宽度；
      2. `quote_as_of`（行情缓存自身的抓取时刻）存在时，其日期必须 == `day`
         —— 这是**唯一能识别"缓存冻结"**的字段（`data_date` 是日历推断，不可用）；
         该字段为 None（老版本/无缓存）时**不改判**，交给判据 1/3 兜底；
      3. `up` / `down` 必须都是有效数字 —— 防"写 None 覆盖真值"；
      4. `quote_from_snapshot` 为真时拒绝 —— 那是磁盘快照恢复，不是今日实时。
    """
    if not val.get("has_live"):
        return False
    if val.get("quote_from_snapshot"):
        return False
    up, down = val.get("up"), val.get("down")
    if up is None or down is None:
        return False
    qasof = str(val.get("quote_as_of") or "")[:10]
    if qasof and qasof != str(day)[:10]:
        return False
    return True


# 兼容旧名（收盘分支历史上就叫它）
_close_data_trustworthy = _live_data_trustworthy


def _auction_has_data(val: Dict) -> bool:
    """竞价快照里**到底有没有开盘数据**。

    ★ 2026-12-20：腾讯报价的今开在 09:25 竞价定稿前为 0 ⇒ 窗口早段算出的
    `up_open/down_open` 恒为 0。生产库 55 行里绝大多数交易日的 `auction_*` 都是 `0`
    （不是 None）—— 既违反"缺失写 None 不写 0"，又让 `edge_verify` 的「竞价样本 N/20」
    把 0 值行数当成有效样本。⇒ 没有开盘数据就**不写**（当天没有竞价记录 = 诚实的缺失）。
    """
    a = (val.get("auction") or {}) if isinstance(val, dict) else {}
    try:
        return (int(a.get("up_open") or 0) + int(a.get("down_open") or 0)) > 0
    except (TypeError, ValueError):
        return False


def _save_emotion_daily(val: Dict) -> None:
    """落库：**盘前/盘中**记「预判」，**收盘后**补记「实际结果」。失败静默。

    ★★ 2026-09-25 改造（用户需求 P3：「盘前预判 vs 实际走势」对账闭环）——
      【为什么改】原实现是"当天首次算成时写一次" ⇒ 一天只有一条 ⇒ **无法自对账**：
        收盘后想看"我盘前判的『分歧/常态』兑现了吗"，却**没有收盘那条可比**
        （主键是 date，同一天写第二次会覆盖第一次）。
      【怎么改】同一条记录里放两组字段，**纯新增列、老数据天然兼容**：
        · 主字段 `up/down/limit_up/.../verdict` = **盘前/盘中首次**算出的「预判」
        · `close_*` 字段                        = **收盘后**算出的「实际结果」
        ⚠️ 为什么不用"一天两条"：`date` 是主键，改主键=数据迁移（老库有风险），
           而加列是纯新增；`close_*` 为 NULL ⇒ 对账时**跳过该日**（不会误判成"预判错了"）。
      【时刻口径要诚实】「预判」= **首次算成的时刻**（可能是 09:10 盘前，也可能是用户
        中午才第一次打开页面）⇒ 对账输出里带 `as_of` 让人自己看时刻，别假装都是盘前。
      ⚠️ 仍只在**交易日**写：休市日返回的是"最近交易日回放"，写进去会覆盖真实交易日口径。
    """
    try:
        # ★★ 2026-09-26：补建表 —— 原先**只**在读取端（`emotion_review`）调 `_ensure_emotion_table()`。
        #   若写入先于任何读取发生 ⇒ `db.upsert` 撞"表不存在" ⇒ 异常被下面的 except **静默吞掉**
        #   （只 print 到日志）⇒ 该表可能一直空着且无人察觉（本轮审计正是先看到"0 行"）。
        #   对齐同类实现：`_save_tail_baseline()` 开头就调 `_ensure_tail_table()`。
        #   ⚠️ 本函数幂等（`_EMOTION_TABLE_READY` 缓存 + `CREATE TABLE IF NOT EXISTS`）⇒ 无额外开销。
        _ensure_emotion_table()
        # ★ 2026-10-24（BK-09 收口，"写入时刻≠数据所属时刻"四案之第④案）：
        #   旧实现 行键=写入自然日 + 只挡 `val.trading_day`（布尔）为空 —— 交易日 00:00-09:15
        #   时布尔仍 True，而此时行情是"上一交易日回放" ⇒ 旧行会写到「键=今天、数据=昨日」的
        #   错位行上；休市日同理写假日键行（MEMORY §2④：market_emotion_daily 未修项）。
        #   ⇒ 锚定 `_price_date()`（行情价格所属交易日）：数据日 != 今天（回放）一律不落库，
        #     宁缺勿错键——消费方 policy_bottom_watch 对缺失已有 insufficient 显式区分。
        # ★ 2026-12-20（MEMORY §2「写入日」遗留项收口）：行键 = **行情所属交易日** `_price_date()`，
        #   不再用写入自然日 —— 守卫成立时二者相等，但"键是什么"从此写明是数据日而不是时钟日。
        day = _price_date()
        if day != _bj_now().strftime("%Y-%m-%d"):
            return                       # 休市日/盘前 9:15 前的回放数据：不写（见 2026-09-25 注释）
        now = _bj_now()
        hhmm = now.hour * 100 + now.minute
        after_close = (now.hour * 60 + now.minute) >= 900      # 15:00 之后
        from app.database import db
        old = _load_emotion_daily(day)
        # 幂等：盘前已记过预判就不再写；盘后同一时刻已记过就不再写（省掉无意义的写放大）
        # ★★ 2026-09-25（竞价段评估 #1）：**9:15-9:25 窗口单独落库竞价字段**。
        #   【为什么必须单独分支】主字段的幂等是"盘前写过就不再动"（保持"第一次算成"口径），
        #     而竞价数据**只在窗口内有效、且逐分钟变化**（9:25 定稿值最重要）⇒ 语义冲突。
        #     ⇒ 竞价组独立、窗口内**允许覆盖**（取最新）；窗口外**一律不写**
        #       （9:25 之后的 amount 已含连续竞价成交，写成"竞价额"会失真 —— 与后端
        #        `amount_note` 同一条诚实纪律）。
        #   ⚠️ 刻意**不设** `_EMOTION_SAVED`：那个标记的语义是"当日主字段已记过"，
        #      竞价分支只写了 auction 列 ⇒ 设了会让后来者误判主字段也写过。
        # ★★ 2026-12-20：窗口由 [9:15, 9:25) 放宽到 **[9:15, 9:30)**，并要求"有开盘数据且是今日实时"：
        #   · 旧上界把 **9:25 定稿值**（最权威的那一刻）排除在外（09:25:00 起 hhmm=925 即出窗），
        #     而定稿前腾讯"今开"为 0 ⇒ 生产库绝大多数交易日的 `auction_*` 落的都是 **0**；
        #     仅有的两个"有数"的日子（10-26 / 11-11）恰是行情缓存冻结日 —— 写进去的是昨日全天数据。
        #   · 9:25~9:29 价格不再变（9:30 才进连续竞价、成交额才开始混入）⇒ 这段取到的才是真竞价。
        #   · 没有开盘数据 ⇒ **不写**（不写 0 冒充样本）；行情不属于今天 ⇒ 不写。
        if 915 <= hhmm < 930:
            if (_auction_has_data(val) and old.get("auction_as_of") != val.get("as_of")
                    and _live_data_trustworthy(val, day)):
                row = _emotion_daily_row(day, val, after_close, old, auction=True)
                db.upsert("market_emotion_daily", row, conflict_columns=["date"])
                print(f"[market] auction snapshot saved {day} "
                      f"count={(val.get('auction') or {}).get('count')}")   # ASCII（铁律⑥）
                old = row                      # 后面的预判分支在"已含竞价"的行上继续合并
            if hhmm < 925:
                return                         # 9:15~9:24 定稿前：不写预判（预判从 9:25 起算，口径不变）
            # 9:25~9:29：落到下面的预判逻辑 —— 同一次调用把"定稿后的预判"一并记下
            #   （日批的盘前快照就发生在这几分钟；若在这里 return，当天没人开页面就没有预判）
        if after_close and old.get("close_as_of") == val.get("as_of"):
            return
        if not after_close and old.get("verdict"):
            return
        # ★★ 2026-11-13：盘后补记 `close_*` 前必须确认这批数据**真的属于今天** ——
        #   上面的 `_price_date()` 守卫是纯时钟判断，拦不住"缓存为空/冻结"，
        #   会把当天真值覆盖成 None 或写入昨日同值（详见 `_live_data_trustworthy`）。
        # ★★ 2026-12-20：同一判据推广到盘前「预判」主字段（此前只有收盘分支受保护，
        #   11-11 09:26 就把 11-10 的收盘宽度当"今日预判"写了进去并冻结）。
        #   ⚠️ 拒写**不是错误**：预判没记上 ⇒ 下一次（缓存就绪后）照常写；收盘没记上 ⇒ 日批后续仍会补，
        #   缺失 ≠ 不满足（清单侧已有 insufficient）。
        if not _live_data_trustworthy(val, day):
            return
        row = _emotion_daily_row(day, val, after_close, old)
        db.upsert("market_emotion_daily", row, conflict_columns=["date"])
        _EMOTION_SAVED["date"] = day
        try:                             # 保留期清理（与写入同频，一天一次）
            cutoff = (_bj_now() - timedelta(days=_EMOTION_KEEP_DAYS)).strftime("%Y-%m-%d")
            db.execute("DELETE FROM market_emotion_daily WHERE date < %s", (cutoff,))
        except Exception:  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
            pass
        print(f"[market] emotion snapshot saved {day} "
              f"{'close' if after_close else 'open'} verdict={val.get('verdict')}")
    except Exception as e:
        print(f"[market] emotion save failed (non-fatal): {e}")


def snapshot_am(force: bool = False) -> Dict:
    """写「早盘定稿」（11:30 那一刻的盘面），供「早盘复盘」标签页读取。

    ★★ 为什么需要（2026-11-01，「早盘复盘」上线）：
      `market_emotion_daily` 的 `date` 是主键、盘中反复覆盖 ⇒ 15:00 之后再打开页面，
      可用的只有**收盘**数据。而早盘复盘要回答的是「**上午那一段**是什么形态」，
      用下午/收盘值回答就是错的（`am_*` 与 `close_*` 会完全不同）。
      ⇒ 必须在 11:30 那一刻把当时的读数**定稿落库**，与 `close_*` 并列存放。

    ★ 幂等：同日已有 `am_as_of` ⇒ 跳过（`force=True` 才覆盖，仅供手工补录）。
    ★ 时刻诚实：只写交易日、且行情所属日 == 今天；回放/休市一律不写，
      宁可让消费方显示「该日未留存」，也不写一行「键=今天、值=昨天」的错位数据。
    """
    try:
        _ensure_emotion_table()
        now = _bj_now()
        # ★ 2026-12-20：行键 = **行情所属交易日**（不是写入自然日）；回放/休市 ⇒ `_price_date() != 今天`
        day = _price_date()
        if day != now.strftime("%Y-%m-%d"):
            return {"ok": False, "error": "行情非当日（休市/回放），不落早盘快照"}
        old = _load_emotion_daily(day)
        if old.get("am_as_of") and not force:
            return {"ok": True, "skipped": True, "am_as_of": old.get("am_as_of")}

        val = dict(market_emotion())
        # 无行情 ⇒ 所有"今日"计数都是 None（见 `market_emotion` 顶部注释）
        # ⇒ 写进去只会得到一行全是 NULL 的"早盘定稿"，比没有更糟。
        # ★ 2026-12-20：同一判据（今日实时、非磁盘快照恢复、宽度有效）—— 重启后缓存若是今早的
        #   旧快照，写进去的"早盘"就不是 11:30 这一刻的；宁可让消费方显示「该日未留存」。
        if not _live_data_trustworthy(val, day):
            return {"ok": False, "error": "行情未就绪或非当日实时，不落早盘快照"}

        # 半日成交额（两市累计）。只读缓存优先——调度器里不该为一个可选展示项
        # 去同步抓 2 个分时（最坏 20s）；缓存没有就如实留空。
        amount_yi = None
        try:
            from app import market_amount
            _a = market_amount.peek(max_age=600) or {}
            _cum = _a.get("cum_yi")
            if _cum is not None and str(_a.get("data_date") or "") == day:
                amount_yi = _cum
        except Exception as e:
            print(f"[market] am snapshot amount skipped: {e}")

        val["amount_yi"] = amount_yi
        row = _emotion_daily_row(day, val, False, old, am=True)
        from app.database import db
        db.upsert("market_emotion_daily", row, conflict_columns=["date"])
        print(f"[market] am snapshot saved {day} as_of={val.get('as_of')} "
              f"up={val.get('up')} limit_up={val.get('limit_up')} amt={amount_yi}")
        return {"ok": True, "date": day, "as_of": val.get("as_of"),
                "amount_yi": amount_yi}
    except Exception as e:
        print(f"[market] am snapshot failed (non-fatal): {e}")
        return {"ok": False, "error": str(e)[:120]}


def snapshot_auction() -> Dict:
    """写「竞价定稿 + 盘前预判」（09:26~09:29），供调度器 `auction_snapshot_loop` 调用。

    ★★ 为什么需要（2026-12-20，生产库 55 行只读核查）：
      `market_emotion_daily` 的竞价 / 预判此前**只靠有人打开页面**（前端轮询
      `/market/emotion` 顺带落库）：调度器 09:10 的 `_snapshot_emotion("premarket")`
      被 `_price_date()` 守卫拦下（9:15 前行情还是昨日的回放 ⇒ 不写）⇒ 等于空转；
      用户没在看盘的日子就没有预判，对账缺一格（12-16 首次访问是 09:38，
      "预判"就成了开盘后 8 分钟的读数；12-11 竞价为空）。
      ⇒ 09:25 定稿后固定落一次，不再依赖用户在线。

    ★ 时刻诚实：只写交易日、行情所属日 == 今天，且读数本身不早于 09:25（定稿后）。
      `market_emotion()` 有 120s 轻缓存，**命中缓存那条路径不会自己落库**
      （决策卡等内部调用方 `save=False` 也会填充缓存）⇒ 这里显式再落一次；
      缓存里若是 9:25 定稿前的读数 ⇒ 作废重算，不拿定稿前的宽度当预判。
    ★ 幂等：当日竞价与预判都已记录 ⇒ `skipped`；窗口外 / 无开盘数据 / 行情未就绪
      ⇒ `ok=False` 且不标记，由调度器在窗口内每分钟重试（9:30 后不再有机会，属诚实的缺失）。
    """
    try:
        _ensure_emotion_table()
        now = _bj_now()
        day = _price_date()
        if day != now.strftime("%Y-%m-%d"):
            return {"ok": False, "date": day, "error": "行情非当日（休市/回放），不落竞价快照"}
        hhmm = now.hour * 100 + now.minute
        if not (915 <= hhmm < 930):
            return {"ok": False, "date": day,
                    "error": f"不在竞价窗口 [9:15, 9:30)（{now:%H:%M}）"}
        old = _load_emotion_daily(day)
        if old.get("auction_as_of") and old.get("verdict"):
            return {"ok": True, "skipped": True, "date": day,
                    "auction_as_of": old.get("auction_as_of"), "as_of": old.get("as_of")}

        val = dict(market_emotion())
        if _asof_hm(val.get("as_of")) < "09:25" or str(val.get("as_of") or "")[:10] != day:
            _emotion_light["ts"] = 0.0            # 轻缓存里是定稿前 / 非当日的读数 ⇒ 作废
            val = dict(market_emotion())
        _save_emotion_daily(val)                  # 四道数据校验与窗口规则都在它里面

        row = _load_emotion_daily(day)
        out = {"ok": False, "skipped": False, "date": day,
               "auction_as_of": row.get("auction_as_of"), "as_of": row.get("as_of"),
               "up": row.get("up"), "down": row.get("down"), "verdict": row.get("verdict"),
               "auction_up_open": row.get("auction_up_open"),
               "auction_down_open": row.get("auction_down_open")}
        if row.get("auction_as_of") and row.get("verdict"):
            out["ok"] = True
            print(f"[market] auction snapshot ok {day} auction_as_of={row.get('auction_as_of')} "
                  f"as_of={row.get('as_of')} verdict={row.get('verdict')}")
        else:
            why = []
            if not row.get("auction_as_of"):
                why.append("竞价：无开盘数据或行情非当日实时")
            if not row.get("verdict"):
                why.append("预判：" + ("9:25 定稿前不写" if hhmm < 925 else "行情非当日实时"))
            out["error"] = "；".join(why)
        return out
    except Exception as e:
        print(f"[market] auction snapshot failed (non-fatal): {e}")
        return {"ok": False, "error": str(e)[:120]}


# ══════════════════════════════════════════════════════════════════════════
#  情绪对账（GET /api/market/emotion-review?days=）—— 2026-09-25（用户需求 P3）
# ══════════════════════════════════════════════════════════════════════════
# 【回答的问题】用户原话："复盘（19:30）：建议做『盘前预判 vs 实际走势』对账 ——
#   预测『分歧/常态』，实际是否退潮？对错了要回溯修正，形成闭环，
#   **否则情绪模型永远校准不了**。"
#
# 【对什么】同一天记录里的两组字段（见 `_emotion_daily_row`）：
#   · 预判 = 主字段 `verdict`（盘前/盘中**首次**算成）
#   · 实际 = `close_*`（**收盘后**算出）
#
# 【怎么判"对"】`verdict` 是**状态档位**（冰点 < 分歧/常态 < 亢奋），不是概率预测
#   ⇒ 用"起终档位差"比二值对/错更诚实：
#     · 一致   ⇒ 收盘仍同档（状态稳定 ⇒ 判读可信）
#     · 偏保守 ⇒ 实际更热（预判没看到升温）
#     · 偏乐观 ⇒ 实际更冷（预判没看到退潮）
#   ⇒ 命中率 = 一致 / **可对账天数**（两侧都有值才算；只有单侧的跳过，**不算错**）
#
# ⚠️ 两条诚实标注（写进 note，别让人误判）：
#   ① 「预判」的时刻是 `as_of` —— 可能是 09:10 盘前，也可能是你中午才第一次打开页面，
#      所以每条都带上时刻，别假装都是盘前；
#   ② 本表 **2026-09-25 才开始落库**（且只在交易日写）⇒ **历史无法补算**
#      （用 backtest_prices 回算的口径与实时口径不一致，回算等于污染数据）⇒ 需自然积累。
_VERDICT_ORDER = {"冰点": 0, "分歧/常态": 1, "亢奋": 2}


def _asof_hm(s) -> str:
    """`as_of`（'YYYY-MM-DD HH:MM'）的时分；取不到给空串（空串 < '15:00'，不会被误判成"盘中"）。"""
    return str(s or "")[11:16]


def _delta(cur, prev):
    """变化量 (实际 - 预判)，任一缺失返回 None（**不填 0** —— 0 会被读成"没变化"）。"""
    try:
        if cur is None or prev is None:
            return None
        return round(float(cur) - float(prev), 2)
    except (TypeError, ValueError):
        return None


@router.get("/emotion-review")
def emotion_review(days: int = Query(30, ge=3, le=200)):
    """「盘前预判 vs 当日实际」情绪对账（P3 闭环）。只读；失败返回空结构不抛错。"""
    out = {"days": days, "items": [], "summary": {}, "note": None}
    try:
        _ensure_emotion_table()
        from app.database import db
        rows = db.fetch("SELECT * FROM market_emotion_daily ORDER BY date DESC LIMIT %s",
                        (days,)) or []
    except Exception as e:
        print(f"[market] emotion review failed: {e}")        # ASCII（铁律⑥）
        out["note"] = "读取失败"
        return out

    # ★★ 2026-12-20：对账前先剔除"不是真预判 / 不是真收盘"的行 —— 否则命中率被脏行拉偏：
    #   生产库 55 行里 8 行的"预判"与前一日收盘宽度完全相同（行情缓存冻结在昨日时写入的回放），
    #   1 行的收盘值写于 11:31（盘中值被当成收盘）。这些行**不是预测错了**，是数据错了
    #   ⇒ 标注原因、不计入命中率（缺失 ≠ 不满足）。写入侧已同时加了数据校验（见
    #   `_live_data_trustworthy`），这里是对历史脏行的诚实展示。
    items, n_ok, n_hit = [], 0, 0
    n_stale = n_late = n_close_bad = 0
    prev_close = None                      # 前一交易日的 (close_up, close_down)
    for r in reversed(rows):               # rows 是日期降序；升序遍历才拿得到"前一交易日"
        pre_v, act_v = r.get("verdict"), r.get("close_verdict")
        up, dn = _num_or_none(r.get("up")), _num_or_none(r.get("down"))
        cu, cd = _num_or_none(r.get("close_up")), _num_or_none(r.get("close_down"))
        flags = []
        # ① 预判宽度与前一交易日收盘宽度完全相同 ⇒ 当时行情缓存还停在昨日（回放），不是今日预判
        if up is not None and dn is not None and prev_close is not None and (up, dn) == prev_close:
            flags.append("预判=前一日收盘（疑似回放）")
            n_stale += 1
        # ② 预判在 15:00 之后才首次算出 ⇒ 它就是收盘值本身，不是预测
        if pre_v and _asof_hm(r.get("as_of")) >= "15:00":
            flags.append("预判晚于收盘")
            n_late += 1
        # ③ 收盘值写于 15:00 之前 ⇒ 盘中值被当成了收盘
        if act_v and _asof_hm(r.get("close_as_of")) and _asof_hm(r.get("close_as_of")) < "15:00":
            flags.append("收盘值写于盘中")
            n_close_bad += 1
        comparable = bool(pre_v and act_v) and not flags
        rel = None
        if comparable:
            n_ok += 1
            a, b = _VERDICT_ORDER.get(pre_v), _VERDICT_ORDER.get(act_v)
            if a is not None and a == b:
                rel, n_hit = "一致", n_hit + 1
            elif a is not None and b is not None:
                rel = "偏保守" if b > a else "偏乐观"
        items.append({
            "date": str(r.get("date") or ""),
            "pre_as_of": r.get("as_of"), "pre_verdict": pre_v,
            "pre_limit_up": _num_or_none(r.get("limit_up")),
            "pre_max_streak": _num_or_none(r.get("max_streak")),
            "pre_money": _num_or_none(r.get("prev_limit_today_pct")),
            "act_as_of": r.get("close_as_of"), "act_verdict": act_v,
            "act_limit_up": _num_or_none(r.get("close_limit_up")),
            "act_max_streak": _num_or_none(r.get("close_max_streak")),
            "act_money": _num_or_none(r.get("close_prev_limit_today_pct")),
            "d_limit_up": _delta(_num_or_none(r.get("close_limit_up")),
                                 _num_or_none(r.get("limit_up"))),
            "d_max_streak": _delta(_num_or_none(r.get("close_max_streak")),
                                   _num_or_none(r.get("max_streak"))),
            "d_money": _delta(_num_or_none(r.get("close_prev_limit_today_pct")),
                              _num_or_none(r.get("prev_limit_today_pct"))),
            "relation": rel, "comparable": comparable,
            "flag": "；".join(flags) or None,
        })
        prev_close = (cu, cd)
    items.reverse()                        # 展示顺序不变：日期降序
    out["items"] = items
    out["summary"] = {"total": len(items), "comparable": n_ok, "hit": n_hit,
                      "hit_rate": (round(n_hit / n_ok * 100, 1) if n_ok else None),
                      "stale_preview": n_stale, "late_preview": n_late,
                      "close_suspect": n_close_bad}
    if n_stale or n_late or n_close_bad:
        out["note"] = ("已剔除 %d 条不可对账的行：疑似回放 %d / 预判晚于收盘 %d / 收盘值写于盘中 %d"
                       "（数据错了，不是预测错了；缺失 ≠ 不满足，不计入命中率）"
                       % (sum(1 for x in items if x.get("flag")), n_stale, n_late, n_close_bad))
    if not n_ok:
        out["note"] = ("暂无可对账数据：需同一天既有「预判」又有「收盘实际」。"
                       "本表自 2026-09-25 起落库且只在交易日写，"
                       "历史无法补算（回算口径与实时不一致）⇒ 需自然积累几天。")
    return out


# ══════════════════════════════════════════════════════════════════════════
#  尾盘承接（14:30 窗口）—— 2026-09-25（用户需求 3，框架 C2 附带）
# ══════════════════════════════════════════════════════════════════════════
# 【回答什么问题】框架原话："盘中：14:30 承接（回封/抢筹/跳水）"。
#   尾盘半小时的**承接强度**决定**是否持仓过夜**：
#     · 走强（涨停增加 / 指数翘尾 / 量能跟上）⇒ 资金愿意持股过夜；
#     · 走弱（炸板增多 / 指数跳水）      ⇒ 有资金在尾盘撤退。
#   这正是"隔夜仓"的决策依据，也是原看盘序里唯一缺的**尾段**维度。
#
# 【★★ 口径的关键：必须有一个"14:30 的基线"】
#   内存行情只有**当前值**，没有"14:30 那一刻" ⇒ 若不在 14:30 记录，事后**无法还原**
#   （本项目没有 A 股分时数据，`get_kline` 只有日线）。
#   ⇒ 由 `scheduler.intraday_alert_loop`（3 分钟一轮、覆盖 13:00-15:00）在 **14:30-14:36**
#      落一条基线（一天一次）到 `market_tail_snapshot`；本函数对比"基线 vs 现在"。
#   ⚠️ 与 `market_emotion_daily` 同款：**当天没开机/没访问就没有基线** ⇒ 返回空 + 说明原因。
#
# 【指标与判定】框架要求"影子运行先看数据质量" ⇒ 阈值取**保守初值** + 落库攒样本 + 标注待校准：
#   Δ涨停（核心，±5 家记 ±2 分）｜指数尾段涨跌（±0.3% 记 ±1）｜Δ上涨家数（±200 记 ±1）
#   综合分 ≥ +2 ⇒ 尾盘走强（可持股过夜）｜≤ −2 ⇒ 尾盘走弱（减仓过夜）｜其余 ⇒ 平稳
#
# ⚠️ 两条诚实标注（写进返回值）：
#   ① 只对比"14:30 → 现在"**两个时点**，看不出"先炸板后回封"的**路径**
#      （要路径需连续采样，成本高；先用两点法攒样本，不够再升级）；
#   ② 阈值是**经验初值**，需累积样本后校准（本表每交易日一行）。
_TAIL_KEEP_DAYS = 400
_TAIL_TABLE_READY = False
# 尾盘基线要记的指数（与 `intraday_alerts._INDEX_WATCH` 同集：上证/创业板指/科创50）
_TAIL_INDICES = (("000001", "上证指数"), ("399006", "创业板指"), ("000688", "科创50"))


def _ensure_tail_table() -> None:
    """建表（幂等）。★ 数值列一律 TEXT —— SQLite/PostgreSQL 双库零风险。"""
    global _TAIL_TABLE_READY
    if _TAIL_TABLE_READY:
        return
    from app.database import db
    db.execute("""
        CREATE TABLE IF NOT EXISTS market_tail_snapshot (
            date TEXT PRIMARY KEY,
            as_of TEXT,
            limit_up TEXT, limit_down TEXT,
            up TEXT, down TEXT,
            amount TEXT,
            idx_json TEXT,
            created_at TEXT
        )
    """)
    _TAIL_TABLE_READY = True


def _breadth_now() -> Dict:
    """当前市场宽度（**纯内存缓存、零网络**）。口径与 `market_overview.stats` 逐字一致
    （全部股票的 `change_pct`，含停牌记 0、不剔除）—— ★ 两处口径必须一致，
    否则页面上会出现两个不同的"涨停家数"。"""
    stocks = _cache.get("stocks") or {}
    if not stocks:
        return {}
    changes = [s.get("change_pct") for s in stocks.values()
               if s.get("change_pct") is not None]
    if not changes:
        return {}
    # ★ 2026-10-24：与 `_limit_counts_best` 同口径（原 `>=9.9` 会把 20cm 涨 10% 当涨停）
    from app import limit_stats as _ls
    lu, ld, _src, _m = _ls.counts_best(stocks)
    return {
        "total": len(stocks),
        "up": sum(1 for c in changes if c > 0),
        "down": sum(1 for c in changes if c < 0),
        "limit_up": lu,
        "limit_down": ld,
        "amount": round(sum(float(s.get("amount") or 0) for s in stocks.values()), 2),
    }


# ── 行情缓存「数据年龄」巡检（★★ 2026-12-13，修「日内停更零告警」）──────────────
# 【为什么需要】原巡检（`scheduler.stock_cache_refresh_loop`）只比**日期**
#   （`_cache["data_date"]` vs 期望交易日）⇒ 只要没跨日串，**同一天内冻结数小时也不告警**。
#   实测 2026-11-27：8 个采样点 `data_as_of` 全卡在 `09:37`（`up/down` 恒定不变，
#   只有走 rt_k 的 `limit_up` 在变），而 `data_date` 一直是 11-27 ⇒ 巡检通过、零告警。
#   ⇒ 当晚 E2 就在"冻结的宽度"上判了一次（幸好那次收盘前刷新了，否则漏判）。
# 【口径】**交易日中比"分钟年龄"；盘后比"是否已更新到当日收盘"**。
#   两者不可互换：收盘后分钟年龄必然持续增长，拿它判停更会天天误报。
QUOTE_STALE_MIN = 15
_BJ_TZ = timezone(timedelta(hours=8))


def quote_freshness() -> Dict:
    """行情缓存新鲜度 → `{age_min, stale, reason}`（**零网络、零落库**）。"""
    stocks = _cache.get("stocks") or {}
    try:
        ts = float(_cache.get("data_ts") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if not stocks or not ts:
        return {"age_min": None, "stale": False, "reason": "缓存为空（不可判定）"}

    try:
        from app.flash.rules import (beijing_now as _bj_now,
                                     get_china_market_status as _mkt,
                                     is_trading_day as _is_td)
        now = _bj_now()
        is_open = bool((_mkt() or {}).get("is_open"))
    except Exception as e:
        print(f"[market] 交易状态读取失败: {str(e)[:60]}")      # ASCII
        return {"age_min": None, "stale": False, "reason": "交易状态不可读（不判定）"}

    # ★ 用 `beijing_now()` 而非 `time.time()` 算年龄：两者在服务器 UTC 下等价，
    #   但前者是**项目唯一时钟**（可被测试打桩），也避免混用两个时间源。
    age = round((now.timestamp() - ts) / 60.0, 1)

    if is_open:
        return {"age_min": age, "stale": age > QUOTE_STALE_MIN,
                "reason": "盘中数据年龄 %.0f 分钟" % age}

    # 盘后：应持有「当日收盘」。交易日 15:00 之后仍停在盘中时刻 ⇒ 停更。
    if _is_td(now) and (now.hour, now.minute) >= (15, 0):
        try:
            ts_dt = datetime.fromtimestamp(ts, tz=_BJ_TZ)
        except (TypeError, ValueError, OSError) as e:
            print(f"[market] data_ts 解析失败: {str(e)[:60]}")  # ASCII
            return {"age_min": age, "stale": False, "reason": "data_ts 异常（不判定）"}
        if ts_dt.strftime("%Y-%m-%d") != now.strftime("%Y-%m-%d"):
            return {"age_min": age, "stale": True,
                    "reason": "盘后仍未拿到当日数据（缓存停在 %s）" % ts_dt.strftime("%m-%d %H:%M")}
        if (ts_dt.hour, ts_dt.minute) < (14, 55):
            return {"age_min": age, "stale": True,
                    "reason": "当日收盘未更新（缓存停在 %s）" % ts_dt.strftime("%H:%M")}
    return {"age_min": age, "stale": False, "reason": "正常"}


_TAIL_IDX_CACHE = {"ts": 0.0, "val": {}}   # ★ BK-31：60s TTL（尾盘判读 120s 轮询减半外呼）


def _index_snapshot() -> Dict[str, Dict]:
    """一次请求取 `_TAIL_INDICES` 全部指数（`{code: {name, price, change_pct}}`）。失败返回 {}。

    ★ 2026-10-25（BK-31）：旧实现**每次调用都外呼腾讯**——尾盘判读在 120s 轮询里，
      页面开一天 = 整夜（现已被 BK-55 门控）/盘中每 2 分钟一次外呼。加 60s TTL。
    """
    import time as _t
    now = _t.time()
    if now - _TAIL_IDX_CACHE["ts"] < 60:
        return _TAIL_IDX_CACHE["val"]
    val = _index_snapshot_fetch()
    _TAIL_IDX_CACHE.update(ts=now, val=val)
    return val


def _index_snapshot_fetch() -> Dict[str, Dict]:
    try:
        from app.tencent import _fetch_tencent
        codes = ",".join(("sh" if c.startswith("0") else "sz") + c for c, _ in _TAIL_INDICES)
        data = _fetch_tencent(codes)
        out = {}
        for code, name in _TAIL_INDICES:
            prefix = "sh" if code.startswith("0") else "sz"
            info = data.get(f"{prefix}{code}") or {}
            if info.get("price"):
                out[code] = {"name": name, "price": float(info["price"]),
                             "change_pct": float(info.get("change_pct") or 0)}
        return out
    except Exception as e:
        print(f"[market] tail index snapshot failed: {e}")          # ASCII（铁律⑥）
        return {}


def _save_tail_baseline() -> Dict:
    """记录当天的「尾盘基线」（14:30 窗口，**一天一次**）。供调度器调用；失败静默。

    幂等：`market_tail_snapshot.date` 主键，已有则跳过（不覆盖 —— 基线必须保持"14:30 那一刻"）。
    ⚠️ 若那一刻内存行情缓存为空（首次全量扫描未完成/刚重启）⇒ **不记**，
       否则会写一个全 0 的基线、之后所有对比都失真。
    """
    try:
        _ensure_tail_table()
        # ⚠️ 非交易日**不写**：休市日内存缓存是**上一交易日收盘快照** ⇒ 写进去会造成
        #   "日期=休市日、数据=上一交易日"的错位记录（与 `_save_emotion_daily` 同款防线）。
        try:
            from app.flash.rules import is_trading_day
            if not is_trading_day(_bj_now()):
                return {"saved": False, "reason": "not trading day"}
        except Exception:  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
            pass                      # 日历判断失败不阻塞（宁可多写一条也不静默失效）
        day = _bj_now().strftime("%Y-%m-%d")
        from app.database import db
        if db.fetch_one("SELECT date FROM market_tail_snapshot WHERE date=%s", (day,)):
            return {"saved": False, "reason": "already"}
        b = _breadth_now()
        if not b:
            return {"saved": False, "reason": "no market cache"}
        idx = _index_snapshot()
        now = _bj_now()
        db.upsert("market_tail_snapshot", {
            "date": day, "as_of": now.isoformat(),
            "limit_up": str(b["limit_up"]), "limit_down": str(b["limit_down"]),
            "up": str(b["up"]), "down": str(b["down"]),
            "amount": str(b["amount"]),
            "idx_json": json.dumps(idx, ensure_ascii=False),
            "created_at": now.isoformat(),
        }, conflict_columns=["date"])
        try:                             # 保留期清理（与写入同频，一天一次）
            cutoff = (_bj_now() - timedelta(days=_TAIL_KEEP_DAYS)).strftime("%Y-%m-%d")
            db.execute("DELETE FROM market_tail_snapshot WHERE date < %s", (cutoff,))
        except Exception:  # noqa: except_pass  有意的降级路径，吞异常不影响主链路
            pass
        print(f"[market] tail baseline saved {day} limit_up={b['limit_up']}")   # ASCII
        return {"saved": True, "date": day, "limit_up": b["limit_up"]}
    except Exception as e:
        print(f"[market] tail baseline failed (non-fatal): {e}")     # ASCII（铁律⑥）
        return {"saved": False, "reason": str(e)[:80]}


def tail_review(date: str = None) -> Dict:
    """尾盘承接：对比「14:30 基线」与「现在（收盘后即收盘值）」。只读；失败返回空结构。"""
    out = {"available": False, "date": None, "as_of": None, "verdict": None, "label": None,
           "score": None, "advice": None, "note": None, "deltas": {}, "baseline": {},
           "now": {}, "indices": []}
    try:
        _ensure_tail_table()
        from app.database import db
        day = date or _bj_now().strftime("%Y-%m-%d")
        row = db.fetch_one("SELECT * FROM market_tail_snapshot WHERE date=%s", (day,))
        if not row:
            out["note"] = (f"{day} 无尾盘基线（14:30 窗口未被记录）——"
                           "该基线需 14:30 时后端在线且行情缓存已就绪，历史无法补算")
            return out
        base = {
            "limit_up": _num_or_none(row.get("limit_up")),
            "limit_down": _num_or_none(row.get("limit_down")),
            "up": _num_or_none(row.get("up")),
            "down": _num_or_none(row.get("down")),
            "amount": _num_or_none(row.get("amount")),
        }
        now = _breadth_now()
        if not now:
            out["note"] = "行情缓存未就绪，无法对比（稍后重试）"
            return out
        b_idx = json.loads(row.get("idx_json") or "{}")
        n_idx = _index_snapshot() or b_idx           # 取不到实时就退化为基线（Δ=0）
        indices = []
        for code, name in _TAIL_INDICES:
            bp = (b_idx.get(code) or {}).get("price")
            np_ = (n_idx.get(code) or {}).get("price")
            d = (round((np_ / bp - 1) * 100, 2) if bp and np_ else None)
            indices.append({"code": code, "name": name, "price": np_,
                            "d_pct": d,
                            "change_pct": (n_idx.get(code) or {}).get("change_pct")})
        d_lu = now["limit_up"] - (base["limit_up"] or 0)
        d_up = now["up"] - (base["up"] or 0)
        d_amt = round((now["amount"] - (base["amount"] or 0)) / 1e8, 0)   # 亿元
        # 指数尾段：取跌幅最大者代言（走弱时它最能说明问题；走强时取涨幅最大者）
        ds = [i["d_pct"] for i in indices if i["d_pct"] is not None]
        idx_worst = min(ds) if ds else None
        idx_best = max(ds) if ds else None
        score = 0
        if d_lu >= 5:
            score += 2
        elif d_lu <= -5:
            score -= 2
        ref = idx_worst if (idx_worst is not None and idx_worst < 0) else idx_best
        if ref is not None:
            if ref >= 0.3:
                score += 1
            elif ref <= -0.3:
                score -= 1
        if d_up >= 200:
            score += 1
        elif d_up <= -200:
            score -= 1
        if score >= 2:
            verdict, label = "strong", "尾盘走强"
            advice = ("尾盘承接强（涨停增加/指数翘尾）⇒ 资金愿意持股过夜，"
                      "已有仓位可持有；不追高，隔夜仓按原计划")
        elif score <= -2:
            verdict, label = "weak", "尾盘走弱"
            advice = ("尾盘承接弱（涨停减少/指数跳水）⇒ 有资金在尾盘撤退，"
                      "按纪律**减仓过夜**（尤其高位/浮盈大的），不新开仓")
        else:
            verdict, label = "flat", "尾盘平稳"
            advice = "尾盘承接中性，无明确方向；隔夜仓按原计划，不因尾盘临时加仓"
        out.update({
            "available": True, "date": day, "as_of": row.get("as_of"),
            "verdict": verdict, "label": label, "score": score, "advice": advice,
            "baseline": base, "now": now, "indices": indices,
            "deltas": {"limit_up": d_lu, "up": d_up, "amount_yi": d_amt,
                       "idx_worst": idx_worst, "idx_best": idx_best},
        })
        # ⚠️ 给前端的解释文案：**不能含 Markdown 标记**（纯文本插值）
        out["note"] = ("口径：14:30 基线 → 现在（两点法，非路径）· 阈值 ±5 家 / ±0.3% / ±200 家"
                       " 为经验初值，影子运行期持续校准（本表每交易日一行）")
    except Exception as e:
        print(f"[market] tail review failed: {e}")                  # ASCII（铁律⑥）
        out["note"] = "读取失败"
    return out


@router.get("/tail-review")
def market_tail_review(date: str = Query(None)):
    """尾盘承接（14:30 → 现在/收盘）。只读；无基线时返回解释而不是错误。"""
    return tail_review(date)


# ══════════════════════════════════════════════════════════════════════════
#  竞价判读 —— 2026-09-25（用户："这些结论可不可以生成在页面里，用户就不需要思考太多"）
# ══════════════════════════════════════════════════════════════════════════
# 【回答什么】把竞价看板的**数字**翻成两句人话：**接力意愿**（昨日涨停股今天还接不接）
#   与**全市场开局**（普遍高开还是普跌）。框架原话："溢价为正 = 情绪没退"。
#
# ⚠️⚠️ 三条边界（都写进返回值，避免被当成预测）：
#   ① **这是"开盘前强度"的描述，不是涨跌预测** —— 高开只是起点，方向由 9:30-10:00 的
#      冲高回落/回封确认（框架本身就这么要求）。
#   ② **阈值是经验初值、未经回测**（项目纪律：不造无依据的"闸门"）⇒ 故本判读
#      **纯展示、不进任何信号或仓位**；且**只落库事实**（`auction_*`），判读由规则实时算
#      ⇒ 将来校准阈值后，历史数据自动受益（"存事实、不存结论"）。
#   ③ 数据缺失（休市 / 行情源未就绪）⇒ 返回 None，前端**不显示**（不假装有判读）。
_AUCTION_GAP_STRONG = 1.0     # 昨涨停股平均高开 ≥ +1.0% ⇒ 接力强（经验初值）
_AUCTION_GAP_WEAK = -1.0      # ≤ -1.0% ⇒ 接力弱
_AUCTION_RATIO_UP = 1.5       # 高开:低开 ≥1.5 且全市场平均 ≥ +0.1% ⇒ 普遍高开
_AUCTION_RATIO_DOWN = 0.67    # ≤0.67 且全市场平均 ≤ -0.1% ⇒ 普遍低开
_AUCTION_ALL_BAND = 0.1

# ★★ 2026-09-25（A 档 1：竞价看板"图表化"）：全市场涨幅**六档**分档。
#   【为什么需要】用户看板的"高开 643 : 低开 1915"只是两个**总数**，看不出"跌得多深" ——
#     同样 1915 家低开，"全在 -0.5% 内"（阴跌磨人）与"一半跌超 3%"（恐慌盘）含义天差地别。
#     ⇒ 分布才是"直观"的前提（两行文字永远读不出形状）。
#   ⚠️ 六档**必须覆盖全部取值（含平开 0）** ⇒ 合计恒等于全市场家数（否则前端占比之和
#     凑不满 100%，又是一处"数字对不上"，比没有图更糟）。
#   ⚠️ 与既有 `up_open/down_open` 的口径差异（**不改**，仅在此声明）：那两个计数
#     **不含平开**（`_g == 0` 两边都不计）⇒ `up_open + down_open` 可能 < 家数，属既有语义。
_AUCTION_BIN_LABELS = ("≥+5%", "+2~+5%", "0~+2%", "0~-2%", "-2~-5%", "≤-5%")
_AUCTION_BIN_DIRS = ("up", "up", "up", "down", "down", "down")


def _auction_bin(g: float) -> int:
    """涨幅(%) → 档位下标 0..5（**逐档左闭右开**判定）。

    ⚠️ 抽成纯函数是为了可打桩：边界值（0 / ±2 / ±5）是这类分档最容易错的地方，
       而错误的分档**不会报错**、只会安静地把图画歪 —— 必须能单独测。
    """
    if g >= 5:
        return 0
    if g >= 2:
        return 1
    if g >= 0:
        return 2
    if g >= -2:
        return 3
    if g >= -5:
        return 4
    return 5


def _auction_read(a: Dict, has_live: bool) -> Optional[Dict]:
    """竞价数字 → 「接力意愿 + 全市场开局」两句判读。数据不足返回 None（不硬编）。"""
    if not has_live or not a:
        return None
    gap = a.get("avg_gap")           # 昨日涨停股平均高开（接力意愿）
    all_gap = a.get("avg_gap_all")   # 全市场平均高开
    up, down = a.get("up_open"), a.get("down_open")
    if gap is None and all_gap is None:
        return None

    # ① 接力意愿
    # ★★ 2026-09-29（#2 修复）：**日期感知措辞** —— 盘前/休市时"今"**不成立**
    #   （`gap_is_today=False`，描述的是最近已完成交易日）⇒ 相对词只在成立时用，
    #   否则退回**绝对日期**。与前端 `priceDayLabel()`/`prevLimitLabel()` **同一规则**
    #   （用户实测踩过："文案说今日 -1.16%，实际是 09-23 涨停 → 09-24 的表现"）。
    _head = ("昨涨停股今" if a.get("gap_is_today")
             else f"{str(a.get('prev_limit_date') or '')[-5:]}涨停股在"
                  f"{str(a.get('gap_date') or '')[-5:]}")
    if gap is None:
        relay, relay_cn = None, None
    elif gap >= _AUCTION_GAP_STRONG:
        relay, relay_cn = "strong", f"接力意愿强（{_head}均高开 {gap:+.2f}%，仍有人接）"
    elif gap <= _AUCTION_GAP_WEAK:
        relay, relay_cn = "weak", f"接力转弱（{_head}均 {gap:+.2f}%，追涨者平均亏钱）"
    else:
        relay, relay_cn = "neutral", f"接力中性（{_head}均 {gap:+.2f}%）"

    # ② 全市场开局
    ratio = (up / max(down or 0, 1)) if (up is not None and down is not None) else None
    if ratio is None or all_gap is None:
        market, market_cn = None, None
    elif ratio >= _AUCTION_RATIO_UP and all_gap >= _AUCTION_ALL_BAND:
        market, market_cn = "bullish", f"普遍高开（{up} : {down}，平均 {all_gap:+.2f}%）"
    elif ratio <= _AUCTION_RATIO_DOWN and all_gap <= -_AUCTION_ALL_BAND:
        market, market_cn = "bearish", f"普遍低开（{up} : {down}，平均 {all_gap:+.2f}%）"
    else:
        market, market_cn = "mixed", f"开局分化（{up} : {down}，平均 {all_gap:+.2f}%）"

    # ③ 组合结论 + 动作（克制：只给"该注意什么"，不给买卖指令）
    combo = (relay, market)
    if combo == ("strong", "bullish"):
        level, text = "good", "顺风开局：接力未退 + 普遍高开"
        action = "按盘前计划执行；⚠️ 高开只是起点，9:30-10:00 快速回落按「冲高回落」纪律处理"
    elif combo == ("strong", "bearish"):
        level, text = "mixed", "背离：强势股有人接，但大盘整体低开"
        action = "资金只在少数强势股抱团 ⇒ 只做有信号的标的，别用普涨思维"
    elif combo == ("weak", "bullish"):
        level, text = "mixed", "背离：指数高开（权重/普涨），但强势股接力退潮"
        action = "谨防「指数红、个股绿」⇒ 降低追涨标准，看个股别只看指数"
    elif combo == ("weak", "bearish"):
        level, text = "bad", "退潮开局：接力弱 + 普遍低开"
        action = "以防守为主：不加仓、不追高，持仓按止损纪律执行"
    else:
        level, text = "neutral", "开局一般（无明显接力强/弱或普涨/普跌）"
        action = "按盘前判断执行，等 9:30-10:00 的方向确认再动作"

    return {
        "level": level, "text": text, "action": action,
        "relay": relay, "relay_cn": relay_cn,
        "market": market, "market_cn": market_cn,
        "note": ("阈值为经验初值（未回测）⇒ 纯展示、不进信号与仓位；且只描述**开盘前强度**，"
                 "不预测涨跌 —— 方向由 9:30-10:00 验证"),
    }


# ★★ 2026-11-12 **路由劫持修复**（用户："竞价看板一闪，拿到数据又立即消失"）：
#   这里原来写着 `@router.get("/emotion")` **和** `@router.get("/auction-panel")` 两行，
#   即 `/api/market/emotion` 被**错误地绑到了 `auction_panel()`** 上，
#   而真正的 `market_emotion()`（下方定义）**一个装饰器都没有** ⇒ 它从未被暴露。
#   后果链：
#     · 前端 `getMarketEmotion()` → `/market/emotion` → 拿到的是**竞价面板结构**
#       （`indexes/sectors/llm`），**没有 `price_date`、没有 `auction`**；
#     · 于是 `mmdd(emotion.price_date)` → `—`、`isTodayPrice()` 恒 false → 顶部常驻
#       "非当日口径：属于 —"，而竞价主卡内容全空；
#     · 更要命的是 `loadPulse()` 走的是 `/market/pulse`（那份 `emotion` 是**完整的**），
#       两个数据源先后写同一个 ref ⇒ **先渲染完整数据（一闪）→ 再被错结构覆盖成空白**。
#   ⇒ 摘下 `/emotion`，只保留 `/auction-panel`；`/emotion` 还给 `market_emotion()`。
@router.get("/auction-panel")
def auction_panel():
    """竞价面板（2026-11-08 用户需求三块）：指数 vs 昨日关键位/预期区间 + 板块联动 + LLM缓存。

    与 `market_emotion` 的 auction 块同源同口径（stocks = tencent._cache，gap_date
    语义一致）；非竞价窗口读最近已完成交易日的开盘数据（前端已有非当日提示）。
    零新增外部请求（指数实时价走 key_level_watch 15s 进程缓存）。
    """
    from app.auction_panel import build_panel
    return build_panel()


@router.post("/auction-llm")
def auction_llm(force: bool = Query(False),
                _user: dict = Depends(get_current_user)):
    """竞价 LLM 解读（**只做性质判断，不给买卖建议**）。按日缓存 + 数据指纹：

    · GET /auction-panel 里的 llm 字段 = 只读缓存（不烧 LLM）；
    · 本端点 = 真烧一次（force=True 强制重算；sig 未变时默认也直接返回缓存）；
    · 失败降级返回 ok=False（前端显示规则判读，auction.verdict 永远在）。
    """
    from app.auction_panel import run_llm
    return run_llm(force=force)


def _emotion_leap(limit_up_now, p_day, d_prev) -> Dict:
    """**情绪跃迁观察**：当前涨停 vs 上一交易日全天涨停 + 历史同型统计。

    ★ 2026-11-24（用户："想提前捕获市场异动，提前做好预案"）：
      实测 36 个交易日（见 memory 2026-11-24）—— 上午 11:30 涨停 **≥50** 的 3 例，
      下午全部继续放大：
        62 → 146（+135%）· 53 → 95（+79%）· 50 → 84（+68%）
      而 <50 的多数持平或衰减：
        46 → 37（-20%）· 31 → 30 · 24 → 29
      ⚠️⚠️ **正例只有 3 个，统计上不显著**。
      ⇒ 本字段是**观察项，不是信号**：不进决策链、不参与 `no_chase_rally` 判定，
        且必须在返回值里带上 `n` 与 `caveat`，前端**必须显示样本量**，
        否则会被当成确认信号（"缩量企稳"就是这么被误用的）。
    """
    if limit_up_now is None or not d_prev:
        return {"ok": False, "note": "缺当日涨停数或昨日数据"}

    from app.database import db          # 本文件惯例：函数内局部导入

    try:
        row = db.fetch_one(
            "SELECT close_limit_up, limit_up FROM market_emotion_daily "
            "WHERE date = %s", (d_prev,)) or {}
    except Exception as e:
        print(f"[market] leap prev failed: {str(e)[:80]}")      # ASCII（铁律⑥）
        return {"ok": False, "note": f"取昨日涨停失败: {str(e)[:40]}"}

    prev = _num_or_none(row.get("close_limit_up") or row.get("limit_up"))
    if not prev:
        return {"ok": False, "note": f"{d_prev} 无涨停记录"}

    ratio = round(float(limit_up_now) / float(prev), 2) if prev else None

    # 历史同型：上午涨停 ≥50 的样本，看收盘是否放大（列是 TEXT ⇒ 在 Python 里转）
    # ★★ 必须同时算**对照组**（上午 <50）：没有它，"6/6 全放大"会被误读成预测力，
    #    而其中一部分只是「上午只走了 2 小时、下午本来还会涨」的时间累积效应。
    #    实测 2026-11-24：≥50 组 100%(6/6)，<50 组 44%(4/9) ⇒ 差 56pp，才说明有特异性。
    hist_n, hist_up, hist_dec = 0, 0, 0
    base_n, base_up = 0, 0
    hist_seg = []
    try:
        rows = db.fetch(
            "SELECT date, am_limit_up, close_limit_up FROM market_emotion_daily "
            "WHERE date < %s", (p_day,)) or []
        for r in rows:
            try:
                a = int(str(r.get("am_limit_up") or "").strip())
                c = int(str(r.get("close_limit_up") or "").strip())
            except (TypeError, ValueError):
                continue
            if a >= 50:
                hist_n += 1
                if c > a:
                    hist_up += 1
                elif c < a:
                    hist_dec += 1
                hist_seg.append("%d→%d" % (a, c))
            else:
                base_n += 1
                if c > a:
                    base_up += 1
    except Exception as e:
        print(f"[market] leap hist failed: {str(e)[:80]}")

    up_rate = round(hist_up / hist_n * 100) if hist_n else None
    base_rate = round(base_up / base_n * 100) if base_n else None
    edge = (up_rate - base_rate) if (up_rate is not None
                                     and base_rate is not None) else None

    # 判定：只在"明显跃迁"时给出提示，其余一律中性（避免天天报警）
    if ratio is not None and ratio >= 1.7 and limit_up_now >= 50:
        level, label = "leap", "跃迁"
    elif ratio is not None and ratio <= 0.6:
        level, label = "fade", "退潮"
    else:
        level, label = "normal", "常态"

    return {
        "ok": True, "level": level, "label": label,
        "today_limit_up": int(limit_up_now),
        "prev_limit_up": int(prev),
        "prev_date": d_prev,
        "ratio": ratio,
        "hist": {
            "n": hist_n,
            "up": hist_up,
            "down": hist_dec,
            "up_rate_pct": up_rate,
            "samples": hist_seg[-8:],
            "rule": "上午 11:30 涨停 ≥50",
            # ★ 对照组：没有它，上面的"全放大"分不清是预测力还是时间累积
            "baseline": {
                "rule": "上午涨停 <50",
                "n": base_n,
                "up_rate_pct": base_rate,
            },
            "edge_pp": edge,
        },
        "note": ("观察项，**不是信号**：≥50 组放大率 %s%%（n=%d）vs 对照组 %s%%（n=%d），"
                 "差 %spp；样本仍不足，不进决策链，也不改变「大涨日不追」的判定。"
                 % (up_rate, hist_n, base_rate, base_n, edge)),
    }


@router.get("/emotion")
def market_emotion(save: bool = True):
    """情绪快照 v0：涨停/跌停家数 + 昨日涨停赚钱效应 + 连板高度近似 + 三档判读。

    ★ 2026-11-12：本函数此前**没有装饰器**（路由被上面 `auction_panel` 抢走了），
      补回 `@router.get("/emotion")`。见上方 `auction_panel` 的修复注释。

    ★ 2026-11-30（用户："先出个哪个查询最贵的清单"）：加 `save` 开关。
      原因：cProfile 实测决策卡 77 秒里有 **13.5 秒**是 `_save_emotion_daily`
      （决策卡是**只读**聚合，不该顺手写库）。内部调用方传 `save=False`；
      前端 `/market/emotion` 不传 ⇒ 默认 True，行为不变。
      ⚠️ 不写库不影响"盘前预判"落库：页面/定时任务仍会走默认 True 那条。

    判读阈值（v0 经验值，B1 官方口径接入后校准）：
      亢奋：涨停 ≥60 家或最高连板 ≥6；冰点：涨停 <20 且赚钱效应 <0；其余=分歧/常态。
    """
    import time as _t
    now = _t.time()
    if _emotion_light["val"] and now - _emotion_light["ts"] < _EMOTION_VERDICT_TTL:
        return _emotion_light["val"]

    stocks = _cache.get("stocks") or {}
    # ★★ 2026-09-25（用户："只有 A 股，真需要『今日』展示吗"）：
    #   **"今天涨停 0 家"** 与 **"今天没有行情数据"** 是两件完全不同的事，而原先两者都输出
    #   **0** ⇒ 休市日界面显示"涨停 0 / 跌停 0"，被读成"今天一只都没涨停"，实际是"今天没开盘"。
    #   ⇒ 无行情时这些"今日"字段一律返回 **None**（缺失），由前端显示「—」，
    #     并用 `data_date` 说明**价格数据截至哪天**。
    #   ★ 与本文件 `_num_or_none` 同一条纪律：**缺失就报缺失，不要伪装成 0**。
    has_live = bool(stocks)          # 行情缓存非空 ⇒ 有当日（或最近交易日）报价
    up = sum(1 for s in stocks.values() if (s.get("change_pct") or 0) > 0) if has_live else None
    down = sum(1 for s in stocks.values() if (s.get("change_pct") or 0) < 0) if has_live else None
    # ★★ 2026-10-24（用户："情绪预判的涨跌停数量修正一下取值逻辑"）：
    #   原实现 `change_pct >= 9.5 / <= -9.5` 是**一刀切 10cm 近似** ⇒
    #     · 20cm（创业板/科创）涨 10% **不是涨停**，却被计入（高估）；
    #     · ST 5% 涨 5% 是涨停，却被漏计（低估）；
    #     · 北交所 30cm 同理。
    #   现改用项目**唯一口径** `_limit_counts_best`（rt_k 精确 `high_limit` 优先 →
    #   内存按板幅：ST5/主板10/双创20/北交30，留 0.3pt 容差），与 `overview.stats` /
    #   `temperature.breadth` / `market_regime` 完全同源 ⇒ 同页不再出现两个涨跌停家数。
    from app import limit_stats as _ls
    if has_live:
        limit_up_n, limit_down, limit_src, limit_meta = _limit_counts_best(stocks)
        # 连板推导需要**名单**：按同一套板幅判据挑（不另写阈值）
        limit_up_codes = [c for c, s in stocks.items()
                          if _ls.is_limit_up(dict(s, code=c))]
    else:
        limit_up_n, limit_down, limit_src, limit_meta = None, None, "no_data", {}
        limit_up_codes = []

    closes = _emotion_closes_map()
    dates_all = sorted({d for m in closes.values() for d in m})
    # ★★ 2026-09-26（用户提问："9:15 前涨跌幅不都是昨天的吗？昨日涨停表现统计的是昨天和
    #   前天吗？" → "上个交易日会不会更简单合理"）：
    #   【原实现的问题】`d_prev = dates_all[-2]`（`dates_all` 来自 `backtest_prices`，**日批回填**）
    #     **隐含假设"closes 最新日 == 今天"** —— 该假设**只在收盘后成立**：
    #       · 盘中：closes 最新=昨天 ⇒ d_prev=前天，而 `price` 是今天实时
    #         ⇒ `price / close(前天)` **跨了两天**（假的"昨涨停今表现"）
    #       · 盘前/休市：d_prev 数值恰好对（`price` 就是那天的收盘），但**文案写"今日"**会误导
    #   【改法】名单日锚在「**价格所属日 P** 的前一交易日」——`price` 是哪天的，
    #     "昨日"就相对哪天算 ⇒ **三个时段同时正确**（P 的定义见 `_price_date()`），
    #     且**不再依赖日批是否及时回填**（改查交易日历，与全项目"数据所属日期"口径一致）。
    _p_day = _price_date()
    d_prev = _prev_trading_day(_p_day)
    d_prev2 = _prev_trading_day(d_prev) if d_prev else None

    # 昨日涨停名单（昨日涨幅 ≥9.5%）与其今日表现（赚钱效应）
    prev_limit, perf = [], []
    if d_prev:
        for code, m in closes.items():
            c_prev, c_prev2 = m.get(d_prev), (m.get(d_prev2) if d_prev2 else None)
            # ★ 2026-10-24：名单口径同样改按板幅（原 ≥9.5% 会把 20cm 涨 10% 的票当涨停）
            if not _is_limit_up_close(code, (stocks.get(code) or {}).get("name"),
                                      c_prev2, c_prev):
                continue
            prev_limit.append(code)
            q = stocks.get(code) or {}
            # ★ 2026-09-25：`q["price"]` 同样可能不是数字（行情源异常/字符串）⇒ 直接除会 TypeError
            _px = _num_or_none(q.get("price"))
            if _px:                       # 非数字或缺失 ⇒ 跳过该股（不参与赚钱效应均值）
                perf.append((_px / c_prev - 1) * 100)
    money = sum(perf) / len(perf) if perf else None

    # 连板高度（近似）：今日涨停股按近 8 日收盘连涨判定
    # ★ 2026-09-25：连板高度由"今日涨停名单"推导 ⇒ 无行情时它不是 0 而是**无意义** ⇒ None
    max_streak, leader = (0, None) if has_live else (None, None)
    # ★ 2026-09-25（500 事故）：`dates_all` 可能为空 —— `closes` 读取失败时上游异常被吞
    #   （见 _emotion_closes_map），此时原代码的 `dates_all[-1]` 对空列表抛 IndexError
    #   ⇒ 只要当天有涨停股（limit_up_codes 非空）接口必 500。整段用 if dates_all 保护。
    if dates_all:
        for code in limit_up_codes:
            m = closes.get(code) or {}
            streak = 1
            seq = sorted(m.items())
            for i in range(len(seq) - 1, 0, -1):
                if seq[i][0] > (dates_all[-1] or ""):
                    continue
                # ★ 2026-10-24：连板也按板幅判（原 9.5% 对 20cm/ST 都会算错）
                if _is_limit_up_close(code, (stocks.get(code) or {}).get("name"),
                                      seq[i - 1][1], seq[i][1]):
                    streak += 1
                else:
                    break
            if streak > max_streak:
                max_streak, leader = streak, code

    # ★ A4 竞价看板：昨日涨停股今日高开幅度（9:25 竞价定稿后有效）
    gaps = []
    # ★★ 2026-09-29（用户追问："盘中的竞价看板「一会一个、一会三个」也是正常的吗？"）：
    #   **不正常 —— 名单来源写错了。** 原实现遍历 `limit_up_codes`，而它是用
    #   **行情缓存里的当日涨幅**（`stocks[...]["change_pct"] >= 9.5`）筛出来的：
    #     · 开盘**前**：行情缓存还是上一交易日的快照 ⇒ 筛出的是「昨日涨停」（与文案相符）；
    #     · 开盘**后**：`change_pct` 变成当日 ⇒ 筛出的是「**今**日涨停」！
    #   ⇒ 同一份代码在开盘前后筛出**完全不同的名单**，且盘中名单**随涨停家数一路变**
    #     ⇒ 面板上 `count / avg_gap / Top5` 必然乱跳（用户看到的"一会一个、一会三个"）。
    #   ★ 旁证：`avg_gap = -7.44%`（"昨日涨停股今日平均高开 -7.44%"）在正常市场极罕见 ——
    #     它实际算的是「**当日涨停股**的开盘涨幅」（当日涨停多为低开后拉板 ⇒ 开盘普遍很负）。
    #   ★ 正解就在上面几行：`prev_limit` 是**由历史收盘算出的真正「昨日涨停名单」**
    #     （`d_prev` 相对 `d_prev2` 涨幅 ≥9.5%，已用于 `money` 赚钱效应），它**当天恒定**
    #     ⇒ 改用它：语义与文案一致、盘中不再跳（唯一正常的小波动只剩"开盘价逐步到位"）。
    for code in prev_limit:
        q = stocks.get(code) or {}
        o = _num_or_none(q.get("open"))
        # ★★ 2026-09-25（用户贴出 traceback，line 532）：`yc` 取自 `closes`，而 `closes` 只覆盖
        #   `backtest_prices` 回填过的股票；`limit_up_codes` 却来自**全市场行情缓存** ⇒
        #   **该股不在 closes 里时 `.get()` 返回 None** ⇒ 原 `if o > 0 and yc > 0` 直接
        #   `None > 0` ⇒ TypeError ⇒ 整个接口 500。
        #   ⚠️ 之所以平时不崩：多数交易日两者恰好能对上（或 `d_prev` 为 None 时走 `else 0`）。
        #   ⇒ 缺数据时**跳过该股**（`continue`），而不是填 0 参与除法（`o / 0` 会再炸一次）。
        yc = _num_or_none((closes.get(code) or {}).get(d_prev)) if d_prev else None
        if o and yc and o > 0 and yc > 0:
            gaps.append({"code": code, "name": (q.get("name") or code),
                         "gap_pct": round((o / yc - 1) * 100, 2)})
    gaps.sort(key=lambda x: x["gap_pct"], reverse=True)
    # ★ 2026-09-25 扩展（用户："竞价看板…（**竞价额、竞价涨幅榜**、昨日强势股溢价）"）：
    #   上面 `gaps` 只算「**昨日涨停股**」的高开（池子小、偏接力视角）⇒ 这里补**全市场**视角：
    #   全市场高开榜 / 低开榜 + 高开低开家数 + 两市累计成交额。
    #   ⚠️ **语义随时段变**：`amount_wan` 在竞价时段是竞价额，盘中/盘后就是**当日累计**成交额
    #      ⇒ 故字段命名为 `total_amount_wan` 并附 `amount_note`，**不叫"竞价额"**（避免误导）。
    # ★ 2026-09-25（竞价段评估 #3）：给全市场榜单加"**与我有关**"的标记 ——
    #   原先只有名字+幅度，看不出这 20 只高开里有没有**池内/战法信号/我的持仓**
    #   （看榜单的目的正是"里面有没有我能接的"）。
    #   ⚠️ 零新增重查询：`signal_industry_cached()` 有 30 分钟进程缓存（读 strategy_results 最新日，
    #      与决策卡的「信号×行业」同源）；持仓只取 user_portfolio 的 code 集合（小表 + scope 过滤）。
    #   ⚠️ 失败静默（辅助标记绝不拖垮竞价看板）。
    sig_codes, held_codes = set(), set()
    try:
        from app.trader_brief import signal_industry_cached
        for _r in ((signal_industry_cached() or {}).get("rows") or []):
            sig_codes.update(str(c) for c in (_r.get("codes") or []))
    except Exception as e:
        print(f"[market] auction sig marks failed: {e}")        # ASCII（铁律⑥）
    try:
        from app.database import db as _db
        from app.portfolio_scope import portfolio_where
        _w, _p = portfolio_where()
        held_codes = {str(r.get("code")) for r in
                      (_db.fetch(f"SELECT code FROM user_portfolio {_w}", _p) or [])}
    except Exception as e:
        print(f"[market] auction held marks failed: {e}")       # ASCII（铁律⑥）

    market_gaps, up_open, down_open = [], 0, 0
    bin_counts = [0] * 6          # ★ A 档 1：六档分布计数（见 `_AUCTION_BIN_LABELS`）
    total_amount_wan = 0.0
    for _c, _s in (stocks or {}).items():
        _amt = _num_or_none(_s.get("amount_wan")) or 0.0
        total_amount_wan += _amt
        _pc = _num_or_none(_s.get("prev_close"))
        _op = _num_or_none(_s.get("open"))
        if not _pc or not _op or _pc <= 0 or _op <= 0:
            continue                      # ★ 缺数据就跳过（不填 0 参与统计）
        _g = (_op / _pc - 1) * 100
        if _g > 0:
            up_open += 1
        elif _g < 0:
            down_open += 1
        # ★ A 档 1：顺手分档 —— 与 market_gaps **同一个循环**，零新增遍历/查询（见上方常量注释）
        bin_counts[_auction_bin(_g)] += 1
        market_gaps.append({"code": _c, "name": _s.get("name") or _c,
                            "gap_pct": round(_g, 2), "amount_wan": round(_amt),
                            # ★ "与我有关"标记（见上方 sig_codes/held_codes 注释）
                            "sig": _c in sig_codes, "held": _c in held_codes})
    market_gaps.sort(key=lambda x: -x["gap_pct"])
    auction = {"count": len(gaps),
               # ★★ 2026-09-29（#2 修复：盘前 open 文案偏差）：**这个"高开"属于哪一天**。
               #   盘前（9:15 前，今晨 `open` 尚未产生）与休市时，行情缓存里的 `open` 是
               #   **最近已完成交易日**的开盘价 ⇒ 文案里的"今/今日"会**指错一天**。
               #   `gap_is_today=False` ⇒ 本块描述的是 `gap_date` 那天（**已完成**），
               #   不是"此刻/今天" —— 前端据此换绝对日期并挂非当日提示。
               #  ⚠️ `gap_date` 与 `val.price_date` 同源（都来自 `_price_date()`）；
               #     这里**再放进 auction** 是为了让它**自描述**（`_auction_read` 与前端
               #     只拿 auction 这一块，不必再去外层找日期）。
               "gap_date": _p_day,
               "prev_limit_date": d_prev,
               "gap_is_today": _p_day == _bj_now().strftime("%Y-%m-%d"),
               # ★★ 2026-09-28（用户："竞价看板…这个怎么一会一个，一会又三个"）：
               #   `count` 只是"**已算出高开**的昨日涨停股数"，它会随竞价窗口（9:15-9:25）
               #   内行情缓存的逐分钟刷新而**从少到多**（`open` 值分批到位）⇒ 面板上
               #   「昨日涨停 N 只 / Top5 条目数」跟着跳，**这不是 bug，是数据到位过程**。
               #   ⇒ 补一个分母（昨日涨停总数），前端就能显示 `11/40 只` 让"少"变得可解释。
               # ★ 2026-09-29：分母同步改用 `prev_limit`（与 `gaps` 同源）—— 否则"11/40"里的
               #   分母是「当日涨停家数」、分子是「昨日涨停股」，**不同日** ⇒ 又是一个对不上的数。
               "limit_up_total": len(prev_limit),
               # ★ 2026-09-29：日线覆盖率（`closes` 里 `d_prev` 有值的股票数）。实测库内
               #   `backtest_prices` 只覆盖 **839 只**（不是全市场）⇒ 名单必然**少于**真实涨停家数。
               #   给前端一个可解释"数字偏少"的抓手（诚实标注，不假装是全市场口径）。
               "covered": (sum(1 for m in closes.values() if m.get(d_prev)) if d_prev else 0),
               "avg_gap": round(sum(g["gap_pct"] for g in gaps) / len(gaps), 2) if gaps else None,
               "top": gaps[:5],
               # ── 全市场视角（2026-09-25 新增）──
               "market_top": market_gaps[:20],
               "market_bottom": list(reversed(market_gaps[-20:])) if market_gaps else [],
               "market_count": len(market_gaps),
               "up_open": up_open, "down_open": down_open,
               "avg_gap_all": (round(sum(x["gap_pct"] for x in market_gaps) / len(market_gaps), 2)
                               if market_gaps else None),
               # ★ A 档 1：分布（前端画条目 % —— 只给 count 与标签，**占比由前端就地算**，
               #   避免同一口径在两处各算一遍、日后改档位时只改一处）
               "histogram": [{"label": _AUCTION_BIN_LABELS[i], "count": bin_counts[i],
                              "dir": _AUCTION_BIN_DIRS[i]} for i in range(6)],
               "total_amount_wan": (round(total_amount_wan) if total_amount_wan else None),
               "amount_note": "成交额为截至 as_of 的**累计值**（9:15-9:25 期间即竞价额）"}
    # ★ 2026-09-25：把数字翻成两句人话（接力意愿 / 全市场开局）—— 见 `_auction_read` 的边界声明
    auction["verdict"] = _auction_read(auction, has_live)

    _lu_for_verdict = int(limit_up_n or 0) if has_live else 0
    if not has_live:
        verdict = None       # ★ 2026-09-25：无行情 ⇒ 不判读（休市显示"分歧/常态"同样是误导）
    elif _lu_for_verdict >= 60 or max_streak >= 6:
        verdict = "亢奋"
    elif _lu_for_verdict < 20 and (money is not None and money < 0):
        verdict = "冰点"
    else:
        verdict = "分歧/常态"

    from app.flash.rules import is_trading_day as _is_tday
    val = {
        "as_of": _bj_now().strftime("%Y-%m-%d %H:%M"),
        # ★ 2026-09-25：休市时行情缓存可能是"最近交易日的静态数据" ⇒ 前端需知道
        #   "这不是当日实时"以免误读（与下面的 has_live / data_date 一起判断）。
        "trading_day": _is_tday(),
        # ★★ 2026-09-29：**行情缓存自身的数据时刻** —— 与 `data_date` **口径不同、必须并存**：
        #   · `data_date`  = **日历推断**（`_price_date()`：盘中=今天 / 否则=最近已完成交易日）
        #     ⇒ 它说的是"**按日历**，此刻的价格应该属于哪天"，**不代表缓存真有那天的数据**；
        #   · `quote_as_of` = `tencent._cache["data_ts"]`（实时刷新=抓取时刻 / 快照恢复=快照
        #     `saved_at`）+ `quote_from_snapshot`。
        #   【真事故】线上缓存冻结在 09-24 收盘快照时，`data_date` 照样报 09-28
        #   ⇒ 页面"看起来很新"，而现价/盈亏全是 09-24 的。两者并列后，前端与排查方
        #   **一眼**就能看出"日历说是 09-28、行情其实停在 09-24"。
        #   ⚠️ 用 `_t.gmtime(ts+8h)` 而非 `datetime.fromtimestamp`：后者走服务器本地时区
        #     （生产 UTC / 本地 +08）⇒ 会双加 8 小时。
        "quote_as_of": (_t.strftime("%Y-%m-%d %H:%M",
                                    _t.gmtime(float(_cache.get("data_ts")) + 8 * 3600))
                        if _cache.get("data_ts") else None),
        "quote_from_snapshot": bool(_cache.get("from_snapshot")),
        # ★ `has_live=False` ⇒ 下面所有"今日"计数为 None（缺失，非 0）——见函数上方注释
        "has_live": has_live,
        # ★ 价格数据截至哪一天（休市时前端用它解释"—"的含义，而不是让人猜）
        "data_date": (dates_all[-1] if dates_all else None),
        # ★ 2026-09-26：口径日期**显式外露** —— 前端文案据此写成
        #   「09-23 涨停 11 只 · 09-24 均 -1.16%」，彻底消除"昨日/今日"歧义。
        #   `price_date` = 价格所属日 P；`prev_limit_date` = 名单所属日（= P 的前一交易日）
        "price_date": _p_day,
        "prev_limit_date": d_prev,
        "up": up, "down": down,
        "limit_up": (limit_up_n if has_live else None), "limit_down": limit_down,
        # ★ 2026-10-24：口径披露（与 overview.stats.limit_src 同源）——
        #   "rt_k" = 真值限价精确；"board_approx" = 内存按板幅（ST5/10/20/30cm）
        "limit_src": limit_src,
        "limit_data_date": (limit_meta or {}).get("data_date"),
        "prev_limit_count": len(prev_limit),
        "prev_limit_today_pct": round(money, 2) if money is not None else None,
        "max_streak": max_streak, "leader": leader,
        "auction": auction,
        "leader_name": (stocks.get(leader) or {}).get("name") if leader else None,
        "verdict": verdict,
        # ★ 2026-11-24（用户："想提前捕获异动"）：情绪跃迁观察 —— **观察项，不是信号**
        "leap": _emotion_leap(limit_up_n if has_live else None, _p_day, d_prev),
        "note": ("涨跌停/连板按**板幅**判定（ST 5% / 主板 10% / 创业板科创 20% / 北交所 30%，"
                 "rt_k 精确优先），不再是 >=9.5% 一刀切"),
    }
    _emotion_light.update(ts=now, val=val)
    if save:
        _save_emotion_daily(val)     # ★ 2026-09-25：当天首次算成时落库（每日一次，见其注释）
    return val


# ══════════════════════════════════════════════════════════════════════════
#  涨停复盘（GET /api/market/limit-review?date=，2026-09-25 Phase B2）
#  包装 zzshare review_uplimit_hot_step（连板梯队）+ uplimit_stocks（涨停清单）。
#  匿名可用但数据范围受限；失败返回空结构（工作台占位展示）。
# ══════════════════════════════════════════════════════════════════════════

def _build_ladder(uh: Dict) -> Optional[Dict]:
    """把 `uplimit_hot.ban_info`（连板分布）转成"梯队结构 + 断层"判读。

    ★★ 2026-09-25（用户批准做「唤醒闲置数据」）—— `ban_info` 是 zzshare 每日落库的
      **连板梯度分布**（`{"1":{"count":37},"2":{"count":9},…,"6":{"count":1}}`），
      此前**只落库、从未展示**。它的价值在**梯队完整性**：
        · 各级别连续 ⇒ 梯队健康（有承接、有补涨）；
        · 中间某级为 0 而更高级别非 0 ⇒ **断层** ⇒ 高标孤立无承接，
          是短线圈公认的退潮前兆（例：实测 09-23 为 `1:38/2:3/3:7/4:2/**5:0/6:0**/7:1`
          ⇒ 5、6 板空档却有 7 板 ⇒ 典型"高标孤零零"）。
    ⚠️ 口径：`count` 是"当日**封住** N 连板的**家数**"（收盘口径，非盘中）。
    """
    bi = (uh or {}).get("ban_info")
    if not isinstance(bi, dict) or not bi:
        return None
    dist = []
    for k, v in bi.items():
        try:
            lvl = int(str(k))
        except (TypeError, ValueError):
            continue
        cnt = (v or {}).get("count") if isinstance(v, dict) else v
        try:
            cnt = int(cnt or 0)
        except (TypeError, ValueError):
            cnt = 0
        dist.append({"level": lvl, "count": cnt})
    if not dist:
        return None
    dist.sort(key=lambda x: x["level"])
    max_lvl = max(x["level"] for x in dist)
    real_max = max((x["level"] for x in dist if x["count"] > 0), default=0)
    # 断层 = 该级别为 0 且**存在更高且非 0** 的级别（"上面还有人不算断层"要排除）
    gaps = [x["level"] for x in dist
            if x["count"] == 0 and any(y["level"] > x["level"] and y["count"] > 0
                                       for y in dist)]
    note = None
    if gaps:
        note = ("连板梯队断层："
                + "、".join(f"{g}板" for g in gaps)
                + f"为 0，但存在 {real_max} 板 —— 高标孤立、缺少中位承接"
                  "（短线退潮的常见前兆）")
    # ★ 2026-09-25（用户 review 意见①）：补一个**相邻信号**。
    #   `{1:38, 2:0, 3:0}`（全首板、无任何连板）按上面的"断层"定义**不算断层**
    #   （因为不存在"更高且非零"的级别），但它是**另一种冰点**：
    #   **高度塌陷** —— 没人敢做二板，接力意愿缺失。
    #   ⇒ 两个信号并列，情绪刻画才完整（断层 = 有高标但缺承接；塌陷 = 连高度都没有）。
    total_cnt = sum(x["count"] for x in dist)
    collapsed = real_max <= 1 and total_cnt >= 15
    if collapsed:
        _cnote = (f"高度塌陷：最高仅 {real_max} 板、无连板（当日涨停 {total_cnt} 只）"
                  "—— 接力意愿缺失，情绪处于冰点档")
        note = (_cnote if not note else note + "；" + _cnote)
    return {
        "max_count": real_max,
        "dist": dist,
        "levels": max_lvl,
        "total": total_cnt,
        "gaps": gaps,
        "broken": bool(gaps),
        "collapsed": collapsed,
        "note": note,
    }


# ══════════════════════════════════════════════════════════════════════════
#  炸板率（A）+ 大面率（B）—— 2026-09-25（用户 review 意见落地）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么拆成两个指标】A 与 B 衡量的**不是同一件事**：
#   · A 炸板率 = **接力意愿**（资金愿不愿意把板封死）—— 同花顺/通达信标准口径；
#   · B 大面率 = **亏钱烈度**（炸了之后砸多深）—— 对打板客的实际伤害。
#   混在一起会产生歧义：一只票摸板后收 +7% ⇒ A 判「炸」（对，接力确实失败了），
#   B 判「不炸」（但它对打板客仍是 -3% 的面）⇒ 两者都对，因为是两回事。
#   ★ 组合读法（比单一数字信息量大得多）：
#     **炸板率高 + 大面率低** = 分歧大但亏钱效应温和；
#     **双高** = 真正的退潮信号。
# 【四条口径细节（决定数据质量，比选 A/B 更重要）】
#   ① **收盘判定用阈值缓冲**，不比精确涨停价：`涨幅 ≥ 板幅 − 0.2%` 才算封住
#      （避免一分钱误差/复权问题把**回封**票误判成炸板）；
#   ② **按板幅分桶**：20cm 的炸板与 10cm 完全不是一个情绪含义，混在一起会稀释信号
#      ⇒ 主板 10% / 双创 20% / 北交所 30% / ST 5% 分桶，ST 单列；
#   ③ **剔除新股**（上市不足 60 个交易日，无涨跌幅或规则特殊）**且一字板不计入分母**
#      —— 一字板不可能炸，留在分母会**系统性压低**炸板率；
#   ④ 分母与口径写进返回的 `meta`，前端标注，否则日后自己都会怀疑数字。
# 【数据源】`backtest_prices`（`high/low/close/name` 全有）⇒ **零新增数据源**。
#   板幅与涨停价**复用 `backtest.engine` 的 `_limit_pct` / `_round_tick`**
#   （项目唯一实现，避免多处口径漂移）。
_NEW_STOCK_MIN_DAYS = 60          # 上市不足 60 个交易日视为新股
_BREAK_TOL = 0.002                # ① 阈值缓冲：板幅 −0.2%
_SEAL_TOL = 0.001                 # 曾涨停判定容差（最高价触价即可）
_BIG_LOSS_PCT = 5.0               # ② 大面率定义：炸板且收盘涨幅 < 5%
_first_seen_cache = {"ts": 0.0, "map": None, "ttl": 3600}   # 每只最早出现日期（日级缓存，防重复扫表）
_LIMIT_LIVE_CACHE = {"date": None, "ts": 0.0, "out": None}   # ★ BK-31：limit-review 直连回退 300s 冷却


def _first_seen_map() -> Dict:
    """`{code: 最早交易日}` —— 用于剔除新股。**日级进程缓存**（该查询扫全表，不能每次做）。

    ★ 2026-10-25（BK-31）：成功缓存 1h、失败只缓存 10min——旧实现失败也陪葬 1h：
      空 map = 新股剔除静默失效一整小时（"降级路径也要缓存"但 TTL 要短）。
    """
    import time as _t
    now = _t.time()
    if (_first_seen_cache["map"] is not None
            and now - _first_seen_cache["ts"] < _first_seen_cache["ttl"]):
        return _first_seen_cache["map"]
    out = {}
    ok = True
    try:
        from app.database import db
        for r in db.fetch("SELECT code, MIN(date) AS d0 FROM backtest_prices "
                          "GROUP BY code") or []:
            out[str(r.get("code"))] = str(r.get("d0") or "")
    except Exception as e:
        ok = False
        print(f"[market] first-seen map failed: {e}")          # ASCII（铁律⑥）
    _first_seen_cache.update(ts=now, map=out, ttl=3600 if ok else 600)
    return out


def _is_limit_up_close(code: str, name: str,
                       prev_close, close) -> bool:
    """收盘价口径：`prev_close → close` 是否**涨停**（按板幅，留 0.3pt 容差）。

    ★★ 2026-10-24（用户："情绪预判的涨跌停数量修正一下取值逻辑"）：
      历史收盘算"昨日涨停名单/连板高度"时原先硬编码 `>= 9.5%` ——
      对 20cm（创业板/科创）会把"涨 10%"误判成涨停、对 ST（5%）会漏判。
      判据复用 `app.limit_stats._limit_pct`（项目唯一板幅实现），与实时家数同口径。
    """
    a, b = _num_or_none(prev_close), _num_or_none(close)
    if not a or not b or a <= 0:
        return False
    from app.limit_stats import _limit_pct
    lp = _limit_pct(code, name) / 100.0        # 10.0 → 0.10
    return (b / a - 1) >= (lp - 0.003)


def _bucket_of(code: str, name: str) -> str:
    """按板幅分桶（②）：主板10 / 双创20 / 北交所30 / ST5。"""
    from app.backtest.engine import _limit_pct
    lp = _limit_pct(str(code), str(name or ""))
    if abs(lp - 0.05) < 1e-9:
        return "ST5"
    if abs(lp - 0.20) < 1e-9:
        return "20cm"
    if abs(lp - 0.30) < 1e-9:
        return "30cm"
    return "主板"


def _limit_counts(stocks: dict) -> tuple:
    """按**板幅**统计涨停/跌停家数 → (limit_up, limit_down)。

    ★★ 2026-09-29（解屏蔽 A1 的配套修正）：此前两处（`market_overview` /
      `market_temperature`）都用 `change_pct >= 9.9` 一刀切近似。在"池子只有主板"时
      它**碰巧接近正确**；而 A1 解屏蔽后池子含创业板/科创板（20cm）⇒ 该近似会
      **系统性误判**：20cm 票涨 10% 不是涨停、ST 5% 涨 5% 才是（会被漏判）。
      判据统一复用 `backtest.engine._limit_pct`（项目唯一板幅实现：主板10/双创20/
      北交30/ST5），留 **0.3pt 容差**（涨停价按分四舍五入 ⇒ 实际涨幅可能略低于板幅）。
    ★★ 2026-10-10：判据**收拢到共享模块 `app.limit_stats`** —— 2026-10-09 的
      「跌停 123 只/黑天鹅熔断」事故，根因正是"涨跌停家数"在系统里有三套实现、
      三套阈值（`intraday_alerts` / `coach/rules` / `market_regime` 各一份）。
      本函数**返回形状保持不变**（调用方零改动），只是把实现搬走。
      额外收益：内存 dict 现在带真值限价（`tencent` 的 `limit_up/limit_down`）
      ⇒ 有真值价时按价判，比"涨幅 ≥ 板幅−0.3pt"更准。
    """
    from app import limit_stats
    return limit_stats.counts_from_quotes(stocks)


# ── ★★ 2026-09-30（#3 轻量切换）：涨跌停「**rt_k 精确优先**」────────────────
_SHADOW = {"ts": 0.0}
_SHADOW_INTERVAL = 1800.0     # 影子对比日志间隔 30 分钟（低频是刻意的，见 `_shadow_log`）


def _shadow_log(mem_up: int, mem_dn: int, ex_up: int, ex_dn: int,
                data_date, age, intraday) -> None:
    """**影子对比**：把"内存近似"与"rt_k 精确"两个值**并列**落日志（低频）。

    【为什么（项目纪律：**不裸切**）】换口径必然让用户看到的数字变化 ⇒ 先并行观测旧/新值，
      看清**残留差**属于"结构性差异（北交所 / ST / 判据精度）"还是"真异常"，
      再决定是否摘掉旧值（同 `A1 解屏蔽` 的"先影子对比"要求）。
    【为什么低频】本函数在 `market_overview`（**首页接口**、全天轮询）的路径上
      ⇒ 每次请求都打会把日志刷满。30 分钟一条足够观察。
    ⚠️ 日志一律 ASCII（铁律⑥：本地 Windows GBK 控制台）。
    """
    now = time.time()
    if now - _SHADOW["ts"] < _SHADOW_INTERVAL:
        return
    _SHADOW["ts"] = now
    print(f"[market][shadow] limit counts: approx(mem) up={mem_up} down={mem_dn}"
          f" | rt_k(exact) up={ex_up} down={ex_dn}"
          f" | delta up={ex_up - mem_up:+d} down={ex_dn - mem_dn:+d}"
          f" | data_date={data_date} intraday={intraday} age={age}s")


def _limit_counts_best(stocks: dict) -> tuple:
    """涨跌停家数（**rt_k 精确优先，失败回退内存近似**）→ `(up, down, src, meta)`。

    ★★ 2026-09-30（#3「`overview.stats` 口径切换」的**轻量**实现）：
      在 `_limit_counts`（内存池 + 按板幅近似）之上**优先取 rt_k 精确口径**，因为后者
      一次解决前者的三条结构性局限（均已实测/核实）：
        ① 内存池**不含北交所**（347 只，`tencent._build_stock_pool` 未生成其号段）⇒ 30cm 漏计；
        ② `EXCLUDE_ST=True` ⇒ **ST 股不进池子** ⇒ 5% 的涨跌停**永远不计**；
        ③ 判据是 `涨幅 ≥ 板幅 − 0.3pt` **近似**（涨停价按分四舍五入 ⇒ 边界票可差几只）；
           而 rt_k 用数据源给的 `high_limit` **精确判定**，覆盖率 100%（≈5569）。
      收益：**"涨停家数"在整个系统里只剩一个数**（此前同页可能出现两个：
      梯队卡 rt_k vs 6 格 overview），且**零新增请求**（rt_k 自带 60s 缓存 + 后台 120s 预热）。
    【★ 为什么走 `peek` 而不是 `snapshot`】`snapshot()` 缓存冷时会**阻塞抓取 3 批 rt_k
      （~14s）** ⇒ 本函数在**首页接口**路径上，冷缓存会把它拖成超时（同 `_gate_watch_live`
      39.8s 的教训）。⇒ 纪律：**主路径只允许读缓存**；`peek` 拿不到就回退近似（fail-open）。
    【口径披露】rt_k 是**盘中动态口径**（炸板可能回封、涨停可能打开）；盘前/休市它返回
      **上一交易日收盘定稿**（`is_intraday=False`）。故把 `src`/`data_date`/`age_sec`
      一并回传，供前端 hover 与影子日志披露 —— **不假装它永远是"此刻"**。
    ⚠️ 依赖影响已核实：`_breadth_score` 里涨跌停只占 `±8 封顶的微调`
      （`(33−65)/5250×100 ≈ −0.6`）⇒ 切精确后温度计变化 **<1pt**；
      前端**无任何位置**显示 `breadth.limit_up/down` ⇒ 不产生"两个数并行展示"。
    """
    # ★★ 2026-10-10：实现**收拢到 `app.limit_stats`**（"涨跌停家数"全系统唯一口径）。
    #   本函数只保留两件它特有的东西，行为与调用方零改动：
    #     ① **影子对比日志**（"不裸切"纪律：旧近似 vs 新精确并列观察，见 `_shadow_log`）；
    #     ② 原有返回形状与 `src` 字符串（`"rt_k"` / `"board_approx"`）—— 前端 `limit_src`
    #        口径披露依赖它，**不可改字面量**。
    from app import limit_stats
    mem_up, mem_dn = limit_stats.counts_from_quotes(stocks)
    # ★ 2026-10-29：启用 `min_trading`（作者本意、此前一直没传）。
    #   rt_k `snapshot()` 是 fail-open 的：抓 3 批里挂了 1 批也能返回，此时 `trading`
    #   会明显偏小（全量 ≈5400+）⇒ 家数被系统性低估却标成 "rt_k 精确口径"。
    #   4000 ≈ 全量的 72%：正常抖动（一批 1800 只失败）会落到 3600 ⇒ 触发回退，
    #   宁可标"近似"（`board_approx`）也不要一个安静偏小的"精确值"。
    up, dn, src, meta = limit_stats.counts_best(stocks, min_trading=4000)
    if src == "rt_k":
        _shadow_log(mem_up, mem_dn, up, dn, meta.get("data_date"),
                    meta.get("age_sec"), meta.get("is_intraday"))
    return up, dn, src, meta


def _limit_stats(day: str) -> Optional[Dict]:
    """炸板率(A) + 大面率(B)，按板幅分桶。失败/数据不足返回 None。"""
    try:
        from app.backtest.engine import _limit_pct, _round_tick
        from app.database import db
        prev = (db.fetch_one("SELECT MAX(date) AS d FROM backtest_prices "
                             "WHERE date < %s", (day,)) or {}).get("d")
        if not prev:
            return None
        rows = db.fetch("SELECT t.code, t.name, t.high, t.low, t.close, "
                        "p.close AS prev_close "
                        "FROM backtest_prices t JOIN backtest_prices p "
                        "  ON p.code = t.code AND p.date = %s "
                        "WHERE t.date = %s", (str(prev), day)) or []
        seen = _first_seen_map()
        # 每个桶：曾涨停(不含一字) / 一字 / 炸板 / 大面
        buckets = {}
        skip_new = skip_bad = 0
        for r in rows:
            code = str(r.get("code") or "")
            name = str(r.get("name") or "")
            try:
                high = float(r.get("high") or 0)
                low = float(r.get("low") or 0)
                close = float(r.get("close") or 0)
                pc = float(r.get("prev_close") or 0)
            except (TypeError, ValueError):
                continue
            if high <= 0 or low <= 0 or close <= 0 or pc <= 0:
                skip_bad += 1
                continue
            d0 = seen.get(code) or ""
            if d0 and d0 > _shift_days(day, -_NEW_STOCK_MIN_DAYS * 2):
                skip_new += 1                       # ③ 剔除新股
                continue
            lp = _limit_pct(code, name)
            up_price = _round_tick(pc * (1 + lp))
            chg = close / pc - 1
            touched = high >= up_price * (1 - _SEAL_TOL)          # 曾触及涨停
            if not touched:
                continue
            sealed = chg >= lp - _BREAK_TOL                       # ① 缓冲后判封住
            is_oneword = (abs(high - low) < 1e-9) and sealed      # ③ 一字板
            b = buckets.setdefault(_bucket_of(code, name),
                                   {"touched": 0, "sealed": 0, "oneword": 0,
                                    "broken": 0, "big_loss": 0})
            b["touched"] += 1
            # ⚠️ 口径说明：`sealed` **包含一字板**（一字当然也是"封住了"）
            #   ⇒ 自洽式是 `sealed + broken == touched`，不是 `== touched - oneword`。
            #   `oneword` 是 `sealed` 的**子集**、也是炸板率分母里的**扣除项**。
            if sealed:
                b["sealed"] += 1
                if is_oneword:
                    b["oneword"] += 1
            else:
                b["broken"] += 1
                if (close / pc - 1) * 100 < _BIG_LOSS_PCT:        # ② 大面
                    b["big_loss"] += 1
        if not buckets:
            return None
        # 炸板率分母 = 曾涨停 **− 一字板**（一字不可能炸，留在分母会系统性压低炸板率）
        out_buckets = {}
        tot = {"touched": 0, "sealed": 0, "oneword": 0, "broken": 0, "big_loss": 0}
        for k, b in buckets.items():
            den = max(0, b["touched"] - b["oneword"])
            out_buckets[k] = {
                **b, "denom": den,
                "break_rate": (round(b["broken"] / den * 100, 1) if den else None),
                "big_loss_rate": (round(b["big_loss"] / den * 100, 1) if den else None),
            }
            for kk in tot:
                tot[kk] += b[kk]
        den_all = max(0, tot["touched"] - tot["oneword"])
        return {
            "date": day, "prev_date": str(prev),
            "break_rate": (round(tot["broken"] / den_all * 100, 1) if den_all else None),
            "big_loss_rate": (round(tot["big_loss"] / den_all * 100, 1) if den_all else None),
            "seal_rate": (round(tot["sealed"] / tot["touched"] * 100, 1)
                          if tot["touched"] else None),
            "buckets": out_buckets, "total": tot,
            "skipped": {"new_stock": skip_new, "bad_data": skip_bad},
            # ★ 2026-10-28：样本股票数（`backtest_prices` 当日覆盖）—— 前端据此标注
            #   "参考值"并显示覆盖率。此前只在 `meta` 长文本里写了一句，实际没人 hover 到。
            "sample_n": len(rows),
            "meta": (f"口径：曾触及涨停（最高价≥涨停价）为分母，"
                     f"剔除一字板（{tot['oneword']} 只，一字不会炸，留在分母会压低炸板率）"
                     f"与新股（上市<{_NEW_STOCK_MIN_DAYS}交易日，剔除 {skip_new} 只）；"
                     f"封住判定用板幅−{_BREAK_TOL * 100:.1f}% 缓冲（防一分钱误差误判回封）；"
                     f"大面率 = 炸板且收盘涨幅<{_BIG_LOSS_PCT:.0f}% 的占比；"
                     f"按板幅分桶（主板10/cm 双创20cm 北交所30cm ST5）；"
                     f"sealed 含一字板（自洽式 sealed+broken=touched）。"
                     f"⚠️ **样本局限**：数据源 backtest_prices 只覆盖回填过的股票"
                     f"（当日 {len(rows)} 只，非全市场）⇒ 本组绝对家数会**少于**官方口径"
                     f"（如 zzshare 的涨停清单），**比率可用、家数不可直接对比**"),
        }
    except Exception as e:
        print(f"[market] limit stats failed: {e}")             # ASCII（铁律⑥）
        return None


def _limit_stats_cov(day: str, ladder: Optional[Dict] = None) -> Optional[Dict]:
    """`_limit_stats` + **样本覆盖率披露**（★ 2026-10-28）。

    【为什么必须披露】炸板率的分母来自 `backtest_prices`，而它只覆盖回填过的股票
    （当日实测 1032 只 / 全市场约 5570 ⇒ **18.5%**）。同屏还有两个"炸板"数：
      · 实时口径（zzshare rt_k 全市场）：50.0%
      · 日批本组（1032 只样本）      ：42.1%
    两个数并列却不标覆盖率 ⇒ 用户只能问"哪个对"。**差 8 个点几乎全部来自分母不同**。

    【口径选择】用「样本里**封住的涨停股数** / 官方涨停家数（`ladder.total`）」而不是
    「样本股票数 / 全市场股票数」—— 炸板率关心的是**涨停股**的代表性，
    用涨停股覆盖率能直接说明"这份比率代表了多少涨停"。
    """
    st = _limit_stats(day)
    if not isinstance(st, dict):
        return st
    try:
        official = int((ladder or {}).get("total") or 0)
        sealed = (st.get("total") or {}).get("sealed")
        if official > 0 and sealed is not None:
            st["official_limit_up"] = official
            st["coverage_pct"] = round(int(sealed) / official * 100, 1)
    except Exception as e:
        print(f"[market] limit coverage calc failed: {e}")     # ASCII（铁律⑥）
    return st


# ══════════════════════════════════════════════════════════════════════════
#  盘中实时涨停/炸板（GET /api/market/uplimit-realtime，2026-09-29）
#  ★ 与「涨停复盘 limit_review」的分工（勿混为一个口径）：
#    · limit_review  = **收盘后权威口径**（日批 ban_info + 涨停清单 + 题材归因）
#    · 本接口        = **盘中动态口径**（zzshare rt_k 全市场快照，覆盖率 100%）
#  为什么需要它：盘中涨跌停此前只能用 `change_pct>=9.9` 近似（20cm 票涨 10% 误判涨停、
#    ST 5% 漏判）；`_limit_stats` 的炸板率只覆盖 `backtest_prices`（~839 只，其 meta
#    自陈"家数不可直接对比"）。本接口用数据源给的 `high_limit` 精确判定 + 全市场覆盖。
# ══════════════════════════════════════════════════════════════════════════

@router.get("/uplimit-realtime")
def uplimit_realtime(refresh: int = 0):
    """盘中实时涨停/跌停/炸板统计（60s 缓存；refresh=1 强制刷新，供手动按钮）。

    ★ 2026-09-29（P3）：同一 payload 内含 `promotion`（**晋级率**：昨日涨停股今日
      封住/炸板/未触板）—— 与今日统计**同一次 rt_k 抓取、同一份逐票分类**
      （`realtime_uplimit.classify` 是判据唯一实现），故零新增外部请求。见 `app/promotion.py`。

    fail-open：行情源不可用返回 `{available: False}`，前端显示占位而非报错。
    """
    try:
        from app import realtime_uplimit
        return realtime_uplimit.snapshot(force=bool(refresh))
    except Exception as e:
        print(f"[market] uplimit-realtime failed: {e}")          # ASCII（铁律⑥）
        return {"available": False, "reason": "计算失败"}


# ══════════════════════════════════════════════════════════════════════════
#  两市成交额环比（GET /api/market/amount-realtime，2026-09-29）
#  口径：U 型曲线法（`app/market_amount.py`）——`预估全天 = 当前累计 / 曲线(时刻)`。
#  ★ 硬边界：曲线留出验证显示 **14:00 前中位误差 16%**（早盘形状假设不成立）
#    ⇒ `reliable=false` 时前端**只显示累计**，不得给"缩量/放量"结论。
# ══════════════════════════════════════════════════════════════════════════

@router.get("/amount-realtime")
def amount_realtime(refresh: int = 0):
    """两市成交额：实时累计 / 预估全天 / 环比昨日 / 缩量·放量定性。

    refresh=1 强制刷新（绕过 60s 缓存）。fail-open：失败返回 `{available: False}`。
    """
    try:
        from app import market_amount
        return market_amount.estimate(force=bool(refresh))
    except Exception as e:
        print(f"[market] amount-realtime failed: {e}")           # ASCII（铁律⑥）
        return {"available": False, "reason": "计算失败"}


@router.get("/pulse")
def market_pulse(codes: str = ""):
    """盘面脉冲：**一次返回 5 个同源同刻的块**（2026-10-26，G1 轮询合并）。

    合并对象（全部读同一份 `tencent._cache["stocks"]`，即"同源同刻"）：
      overview（涨跌家数/涨停/成交额）、temperature（温度）、emotion（情绪判读）、
      amount_share（行业成交额占比）、gw（观察池报价，`codes` 传入时才有）。

    为什么合并：前端 120s 组原本**并发 5 个 HTTP** 取这 5 块，它们的上游都是同一份内存缓存
    ⇒ 合并后浏览器每次 tick 少 4 次往返，**服务端外部请求不变**（各块仍走自己的 TTL 缓存）。

    ★ 失败语义：**按块降级** —— 单块异常只把该块置 `null` 并在 `errors` 里留原因，
      其余块照常返回；前端各自保留旧值（绝不因一块失败把整屏清空）。
    """
    blocks: Dict[str, object] = {}
    errors: Dict[str, str] = {}

    def _run(name: str, fn):
        try:
            blocks[name] = fn()
        except Exception as e:
            blocks[name] = None
            errors[name] = str(e)[:120]
            print(f"[market] pulse.{name} failed: {e}")          # ASCII（铁律⑥）

    # ⚠️ 这里**故意**传一个新建的空 `BackgroundTasks()`：
    #   `market_overview` 末尾会 `add_task(refresh_all_stocks)`（盘中且池旧于 120s），
    #   而 pulse 被工作台 **60 秒**轮询调用。若把真实 BackgroundTasks 传进来，
    #   全市场刷新就会从"`stock_cache_refresh_loop` 的 120s"变成"最坏 60s 一次"
    #   ⇒ 外呼翻倍，与本轮"降本"的改动方向相反。
    #   行情池的新鲜度由后台循环负责，pulse 只读现成数据。
    #   （2026-11-01 记录：原代码传空对象是"碰巧正确"，此注释是把它变成"有意为之"。）
    _run("overview", lambda: market_overview(BackgroundTasks()))
    _run("temperature", market_temperature)
    _run("emotion", market_emotion)

    def _share():
        from app.routers.sector import sector_amount_share
        return sector_amount_share(15)
    _run("amount_share", _share)

    code_list = [c.strip() for c in (codes or "").split(",") if c.strip()]
    if code_list:
        def _gw():
            from app.tencent import get_stocks_batch_cached, cache_meta
            m = get_stocks_batch_cached(code_list)
            meta = cache_meta()
            rows = []
            for c in code_list:
                s = m.get(c) or {}
                if s:
                    rows.append({"code": c, "name": s.get("name", ""),
                                 "price": s.get("price", 0),
                                 "change_pct": s.get("change_pct", 0)})
            return {"rows": rows, **meta}
        _run("gw", _gw)

    return {"ok": True, "blocks": blocks, "errors": errors}


@router.get("/intraday-lite")
def intraday_lite(refresh: int = 0):
    """盘中轻量两块合一：**实时涨停/炸板** + **两市成交额环比**（2026-10-26，G2）。

    为什么合并（而不是两个接口各轮询一次）：
      · 同门控（前端只在 `isLivePhase()` 里发）、同节奏（60s）、同数据性质（都只读进程缓存）；
      · 合并后浏览器每次 tick 少一次 HTTP 往返，**服务端外部请求数量不变**
        （仍分别命中 `realtime_uplimit` 与 `market_amount` 各自的缓存）；
      · ⚠️ 这不是 L3 上游合并 —— 两者数据源不同（rt_k 全市场 vs 腾讯分时），不能互相替代。

    ★ 失败语义：**按块降级**。单块异常只把该块的 `available` 置 False，
      另一块照常返回；绝不因一块失败把整包变成 500/空对象
      （前端两块各自保留上一次值，见 `Workbench.loadIntradayLite`）。

    `refresh=1` 强制两块都绕过缓存刷新（手动按钮用）。
    """
    def _uplimit():
        try:
            from app import realtime_uplimit
            return realtime_uplimit.snapshot(force=bool(refresh))
        except Exception as e:
            print(f"[market] intraday-lite uplimit failed: {e}")   # ASCII（铁律⑥）
            return {"available": False, "reason": "计算失败"}

    def _amount():
        try:
            from app import market_amount
            return market_amount.estimate(force=bool(refresh))
        except Exception as e:
            print(f"[market] intraday-lite amount failed: {e}")    # ASCII（铁律⑥）
            return {"available": False, "reason": "计算失败"}

    return {"ok": True, "uplimit": _uplimit(), "amount": _amount()}


def _shift_days(day: str, delta: int) -> str:
    """日期加减（自然日，仅用于"上市满 N 个交易日"的宽松近似）。"""
    try:
        from datetime import datetime as _dt, timedelta as _td
        return (_dt.strptime(str(day)[:10], "%Y-%m-%d") + _td(days=delta)).strftime("%Y-%m-%d")
    except Exception:
        return str(day)[:10]


def _zz_snapshot(day: str) -> Dict:
    """读 `zz_daily_snapshots` 某日 payload（**零外部请求**；无则 `{}`）。失败静默。"""
    try:
        from app.zzshare_daily import load_range
        rows = load_range(day, day) or []
        return rows[0] if rows else {}
    except Exception as e:
        print(f"[market] zz snapshot read failed: {e}")        # ASCII（铁律⑥）
        return {}


def _dedup_uplimit_stocks(rows) -> list:
    """`uplimit_stocks` 去重（按 `stock_code`，保留首条）。

    ★★ 2026-09-25（用户贴出"金辰股份 ×6"问这是否正常）—— **上游本身返回重复行**：
      实测 2026-09-24 该表 22 行，**去重后只有 3 只票**（金辰股份 ×6 / 上工申贝 ×9 /
      福建水泥 ×7），**只有 `id` 不同**，其余字段（代码/名称/连板/涨停时间/成交额）完全一致
      ⇒ 前端按行渲染必然出现"同一只票刷屏"。
    ⚠️ 口径提醒（调用方必读）：该表**不是当日全量涨停清单**（当日涨停 52 只，此表仅 3 只）
      ⇒ 展示时必须如实标注"非全量"，**权威家数以 `uplimit_hot.ban_info` 为准**（见 `ladder.total`）。
      宁可标"明细（3 只）"，也不能让用户以为"今天只有 3 只涨停"。
    """
    out, seen = [], set()
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        c = str(r.get("stock_code") or "")
        if not c or c in seen:
            continue
        seen.add(c)
        out.append(r)
    return out


@router.get("/limit-review")
def market_limit_review(date: str = None):
    from app.flash import rules as _rules
    d = date or _bj_now().strftime("%Y-%m-%d")
    # ★ 2026-09-25（用户 review 意见②）：**双数据源的时点标注**。
    #   快照是**收盘定稿**（日批写），直连 zzshare 是**动态值** ⇒ 两者语义不同，
    #   必须让消费方知道"这份数字是什么时候的"：
    #     · `as_of`  = 数据时点（快照 ⇒ 快照日期；直连 ⇒ 现在）
    #     · `stale`  = 直连失败后**退回旧快照**的标记（而不是让整块数据消失 ——
    #                  盘前页面最怕某块突然空白）
    _now_str = _bj_now().strftime("%Y-%m-%d %H:%M")
    out = {"date": d, "steps": [], "stocks": [], "ladder": None, "stats": None,
           "source": None, "as_of": _now_str, "stale": False}
    # ★★ 2026-09-25：**优先读已落库快照**（`zz_daily_snapshots`，日批写入）
    #   为什么改：原实现**每次都直连 zzshare** ⇒ ① 匿名调用数据范围受限（本函数原注释
    #   自己写着"匿名可用但数据范围受限"）；② 依赖 token 与网络、盘中易失败；
    #   ③ 明明每天已经落库了一份完整 payload，却不用。
    #   ⇒ 先读快照（零请求、稳定），**读不到再回退直连**（保持原行为兜底）。
    snap = _zz_snapshot(d)
    if snap:
        uh = snap.get("uplimit_hot") or {}
        if not uh.get("_error"):
            out["ladder"] = _build_ladder(uh)
        us = snap.get("uplimit_stocks")
        if isinstance(us, dict):
            us = us.get("data") or us.get("items")
        if isinstance(us, list) and us:
            out["stocks"] = _dedup_uplimit_stocks(us)[:50]   # ★ 上游有重复行，见函数注释
        rs = snap.get("review_uplimit_reason")
        if isinstance(rs, list) and rs:
            out["steps"] = rs[:20]
        if out["ladder"] or out["stocks"]:
            out["source"] = "snapshot"
            out["as_of"] = str(snap.get("date") or d)[:10]      # 快照 = 收盘定稿时刻
    if out["ladder"] or out["stocks"]:
        # ★ 2026-10-28：走带覆盖率披露的版本（`_limit_stats_cov`）
        out["stats"] = _limit_stats_cov(d, out.get("ladder"))
        return out
    # ── 回退：直连 zzshare（快照缺失时，拿到的是**动态值**）──
    # ★ 2026-10-25（BK-31）：直连回退加**按日期 300s 冷却**——旧实现每请求 2 次
    #   zzshare 外呼无冷却；快照缺失的日期（如任意历史日）可被循环触发。
    import time as _t
    _now_ts = _t.time()
    if (_LIMIT_LIVE_CACHE["date"] == d
            and _now_ts - _LIMIT_LIVE_CACHE["ts"] < 300
            and _LIMIT_LIVE_CACHE["out"] is not None):
        out.update(_LIMIT_LIVE_CACHE["out"])
        out["as_of"] = _now_str
    else:
        try:
            from app.zzshare_client import get_api
            api = get_api()
            df = api.review_uplimit_hot_step(date1=d)
            if df is not None and hasattr(df, "to_dict"):
                out["steps"] = df.to_dict("records")[:20]
            df2 = api.uplimit_stocks(date1=d)
            if df2 is not None and hasattr(df2, "to_dict"):
                out["stocks"] = _dedup_uplimit_stocks(df2.to_dict("records"))[:50]   # ★ 同上
            if out["steps"] or out["stocks"]:
                out["source"] = "live"
                out["as_of"] = _now_str
        except Exception as e:
            print(f"[market] limit-review live failed: {e}")    # ASCII（铁律⑥）
        _LIMIT_LIVE_CACHE.update(date=d, ts=_now_ts, out=dict(out))
    if out["ladder"] or out["stocks"]:
        out["stats"] = _limit_stats_cov(d, out.get("ladder"))     # ★ 2026-10-28 同上
        return out
    # ── ★★ 用户 review 意见②：双源都失败时**降级为最后可用快照 + stale 标记**，
    #   而不是让整块数据消失（盘前页面最怕某块突然空白）。
    try:
        from app.zzshare_daily import load_range
        older = load_range(_shift_days(d, -30), d) or []
        if older:
            last = older[-1]
            uh = last.get("uplimit_hot") or {}
            if not uh.get("_error"):
                out["ladder"] = _build_ladder(uh)
            us = last.get("uplimit_stocks")
            if isinstance(us, dict):
                us = us.get("data") or us.get("items")
            if isinstance(us, list) and us:
                out["stocks"] = _dedup_uplimit_stocks(us)[:50]   # ★ 上游有重复行，见函数注释
            # ★ 2026-09-25 修复：降级分支**漏读了同一份快照里的 `review_uplimit_reason`**
            #   ⇒ `steps`（题材归因）在最常见的场景（"今天日批还没跑 ⇒ 退回昨日快照"）
            #   **永远是空的** —— 数据就在手上却没读（实测：stale=True 时 steps=0）。
            #   与上面的主分支口径对齐（同样 `[:20]`）。
            rs = last.get("review_uplimit_reason")
            if isinstance(rs, list) and rs:
                out["steps"] = rs[:20]
            if out["ladder"] or out["stocks"]:
                out["source"] = "snapshot"
                out["as_of"] = str(last.get("date") or "")[:10]
                out["stale"] = True          # ★ 明确标注"这是旧数据"
    except Exception as e:
        print(f"[market] limit-review stale fallback failed: {e}")   # ASCII（铁律⑥）
    out["stats"] = _limit_stats_cov(d, out.get("ladder"))         # ★ 2026-10-28 同上
    return out


# ══════════════════════════════════════════════════════════════════════════
#  李大霄视角卡（★ 2026-10-25，xiaopage LLM 解读推送接入，**纯展示参考**）
#  设计/口径见 `app/lidaxiao_views.py` 模块头（含预登记声明：不进任何决策链）。
#  ★ 为什么是"推送"而不是"轮询"：xiaopage 在 LLM 输出解读的时刻主动回调
#    （事件驱动，与 /system/batch-done 同一模式）；且该时刻 GitHub raw 尚未
#    commit（Actions 末尾才提交）⇒ 回拉必拿旧数据，payload 必须直接带内容。
# ══════════════════════════════════════════════════════════════════════════
_LIDX_TOKEN = os.environ.get("LIDX_PUSH_TOKEN", "")


@router.post("/lidaxiao/push")
def lidaxiao_push(payload: dict = Body(default={}),
                  x_lidx_token: str = Header(default="")):
    """xiaopage（GitHub Actions）LLM 解读产出时刻的实时回调。

    匿名理由（AUTH_POLICY §2）：调用方是外部机器（无用户态 JWT），鉴权走共享密钥
    `LIDX_PUSH_TOKEN`（Render env 与 xiaopage GitHub secret 各配一次同一个值）——
    与 /system/batch-done 的 `BATCH_CALLBACK_TOKEN` 同一模式。未配置该 env 时一律
    403（安全默认）。payload = {entries: [新解读, 前一条, 再前一条]}（前两条自愈：
    偶发推送失败由下一条视频的推送补上）；逐条防御校验，坏条目只 skip 不炸整请求。
    """
    if not _LIDX_TOKEN or x_lidx_token != _LIDX_TOKEN:
        # 不透露细节（不区分"未配置"与"token 不对"，避免探测）
        raise HTTPException(status_code=403, detail="invalid token")
    entries = (payload or {}).get("entries")
    if not isinstance(entries, list) or not entries:
        return {"ok": False, "error": "entries required"}
    from app import lidaxiao_views as lv
    r = lv.ingest_entries(entries)
    print(f"[lidaxiao] push: stored={r['stored']} skipped={r['skipped']}")  # ASCII（铁律⑥）
    return {"ok": True, **r}


@router.get("/lidaxiao")
def lidaxiao_view(limit: int = Query(14, ge=1, le=60,
                                     description="轨迹期数（最新一期之外）")):
    """读李大霄视角卡数据：最新一期 + 近 N 期情绪轨迹 + 滞后/过期标记。

    匿名理由（AUTH_POLICY §2）：GET 只读、读小表（~490 行取前 15）、无外部请求、
    不写库、不触发重算。

    ★★ 2026-11-01 更正（原文写"60s 轮询一次，响应 ~3KB，不构成 egress 负担"——**估错了**）：
      `egress_probe` 实测全周 **2,703 次调用 / 40,545 行 / ≈124MB**，在出口流量榜排前六。
      原因：`load()` 是 `SELECT * ... LIMIT 15`，而**单行约 3KB**（含 factors/core_views/
      operation_advice 等大字段）⇒ 单次响应约 **45KB**，是原估计的 15 倍。
      前端已于同日改为**不轮询**（进 tab 才取、30 分钟惰性 + 手动更新）⇒ 频次降到约 1/60。
    """
    from app import lidaxiao_views as lv
    return lv.load(limit)


@router.post("/lidaxiao/refresh")
def lidaxiao_refresh(user: dict = Depends(get_current_user)):
    """手动补拉 xiaopage 最新解读（★ 2026-10-28 用户："盘后也会有更新，加个更新按钮"）。

    【与 push 的关系】push 是"产出时刻"的实时回调（那时 GitHub raw 还没 commit，
      所以只能带 payload）；本接口是**事后回拉**（Actions 已结束、raw 已更新）。
      两者共用 `ingest_entries`，口径一致、幂等。
    【为什么需要】推送链路失败（网络/超时/token 未配）时，那次解读会永久缺失，
      卡片只能停在旧日期（实测停在 10-24，落后 4 天）。
    【鉴权】写库 + 外呼 ⇒ 走用户 JWT（不是匿名）。成本见 `refresh_from_upstream`
      注释：手动触发、ETag 短路、只提交增量条目。
    """
    from app import lidaxiao_views as lv
    r = lv.refresh_from_upstream()
    r["view"] = lv.load()
    return r


# ══════════════════════════════════════════════════════════════════════════
#  李大霄评论区情绪风向标（2026-12-13；观察器，不进决策链）
#  口径与隐私白名单见 app/lidaxiao_comments.py 模块头。
# ══════════════════════════════════════════════════════════════════════════
@router.post("/lidaxiao/comments/push")
def lidaxiao_comments_push(payload: dict = Body(default={}),
                           x_lidx_token: str = Header(default="")):
    """xiaopage 评论抓取脚本的回调（复用视角卡的 LIDX_PUSH_TOKEN，不新增 secret）。

    匿名理由（AUTH_POLICY §2）：调用方是外部机器（GitHub Actions），无用户态 JWT；
    共享密钥与 /lidaxiao/push 同一把。未配置 env 一律 403（安全默认）。

    payload = {uid, items:[{bvid, sampled, positive, negative, neutral, ...}]}。
    ★ 只接受聚合计数 —— 模块内白名单会丢弃任何多传的评论原文/身份字段。
    """
    if not _LIDX_TOKEN or x_lidx_token != _LIDX_TOKEN:
        raise HTTPException(status_code=403, detail="invalid token")
    items = (payload or {}).get("items")
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "items required"}
    from app import lidaxiao_comments as lc
    r = lc.ingest_items(items)
    print(f"[lidaxiao-comments] push: stored={r['stored']} skipped={r['skipped']}")  # ASCII
    return {"ok": True, **r}


@router.get("/lidaxiao/comments")
def lidaxiao_comments_view(days: int = Query(7, ge=1, le=90)):
    """读最近 N 天评论区温度（按日聚合 + 趋势）。只读小表、无外呼 ⇒ 匿名可读。"""
    from app import lidaxiao_comments as lc
    return lc.load(days)


@router.get("/etf-board")
def etf_board(sort: str = Query("hot", max_length=8), top: int = Query(20, ge=5, le=50)):
    """ETF 实时热度榜（方案 B 白名单 **55 只**，独立 60s 循环）。

    **行情展示非信号**（R2）；热度分=量比×|涨跌|×√成交额（冻结 v1）；
    不含溢价率/主力资金流（不可得）。缓存空且交易中 ⇒ 现场补一轮。

    ★ 2026-11-08 审查修正：本文原写「白名单 200 只」，与
      `etf_board._DEFAULT_CODES` 实际 55 只不符（该文件里也有 120/200 两种写法）。
      白名单数量以 `len(_DEFAULT_CODES)` 为准，改名单请同步改这里。

    ★ 返回里的 `as_of` = **数据时刻**（最后一轮拉取成功），不是请求时刻；
      另给 `stale_sec` / `is_stale` / `refresh_error` 供前端判断新鲜度。
    """
    from app.etf_board import board
    return board(sort=sort, top=top)


@router.get("/uplimit-reasons")
def uplimit_reasons(date: str = None):
    """涨停原因归类（G7，纯事后描述）：{code: {reason_kind, themes, evidence}}。

    读 `uplimit_reason` 表（日批 uplimit_reason 落库）；缺日=空 map（缺失≠0）。零外呼。

    ★ 2026-11-28 顺手修复：本函数原为**完全重复的两份**（同路径同函数名），
      第二份会静默覆盖第一份。虽不影响行为，但会让人以为"有两套实现"。
    """
    from app.uplimit_reason import load
    return {"ok": True, "date": date, "reasons": load(date)}


# ══════════════════════════════════════════════════════════════════════════
#  板块产业链传导（★ 2026-11-28，落地"万物沙盘"框架的**可验证子集**）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么只有 3 层、且只做对账不做预测】
#   用户提供的 8 层沙漏里，`74 单品` / `反应转化`（螺纹钢、PTA、高炉炼钢）在 A 股
#   没有对应标的 ⇒ 只保留 上游→中游→下游（板块级）。
#   而 50 个交易日、627 个样本的回测显示：**全局方向命中率 0.526，接近随机**，
#   但**链级差异极大**（医药 0.786 / 石化 0.625 vs 航运 0.333 / 军工 0.333）。
#   ⇒ 结论：传导是"链级现象"而非全局规律，**现在没有资格做预测**；
#     先把「事件后链条实际发生了什么」逐日对账，让样本自己长出来。
#   ⚠️ 红线：不预测、不给强度系数、不进评分、不进闸门、不构成投资建议。
@router.get("/plate-chain")
def plate_chain_table():
    """产业链关系表：链 → 节点序列（上游→下游）+ 跨链影响。

    `calibrated=False` 恒为 False —— 传导强度未校准（样本不足），只给方向不给力度。
    """
    from app import plate_chain as pc
    v = pc.validate()
    chains = [{
        "chain": name,
        "nodes": spec.get("nodes") or [],
        "lag": spec.get("lag"),
        "no_edges": bool(spec.get("no_edges")),
        "note": spec.get("note") or "",
    } for name, spec in pc.CHAINS.items()]
    return {
        "ok": v.get("ok"),
        "chains": chains,
        "cross": pc.CROSS,
        "n_edges": v.get("edges"),
        "n_covered": v.get("used"),
        "n_known": v.get("known"),
        "uncovered": v.get("uncovered") or [],
        "missing": v.get("missing") or [],
        "calibrated": False,
    }


@router.get("/plate-chain/reconcile")
def plate_chain_reconcile(
        seed: str = Query(..., description="种子板块名，如 油气开采及服务"),
        day: str = Query(None, description="YYYY-MM-DD，缺省=板块表最近交易日"),
        hops: int = Query(2, ge=1, le=3, description="沿链走几跳"),
        windows: str = Query("1,3,5", description="观察窗口，逗号分隔的交易日数")):
    """**事后对账**：`day` 当天 `seed` 板块异动后，链条上各节点的实际 D+n 涨跌。

    只陈述事实（各节点涨了多少、方向与"成本传导"假设是否吻合），
    不含预测、不含系数、不构成投资建议。
    """
    from app import plate_chain as pc
    d = str(day or "").strip()[:10]
    if not d:
        seq = pc._dates()
        d = seq[-1] if seq else ""
    try:
        ws = tuple(int(x) for x in str(windows).split(",") if str(x).strip())
    except ValueError:
        ws = (1, 3, 5)
    if not ws:
        ws = (1, 3, 5)
    return pc.reconcile(d, seed, windows=ws, hops=hops)


@router.get("/plate-chain/verify")
def plate_chain_verify(
        threshold: float = Query(1.5, ge=0.3, le=10,
                                 description="上游**超额**涨跌触发阈值(%)"),
        window: int = Query(1, ge=1, le=10, description="下游观察窗口(交易日)")):
    """**关系表自检**：逐链方向命中率（随机基线 0.5）。

    ⚠️ 用途是"持续积累样本、逐步筛掉不成立的链"，**不是策略回测**。
      样本 <20 的链请勿单独下结论（50 个交易日的数据量撑不起横截面检验）。
    """
    from app import plate_chain as pc
    return pc.backtest(threshold=threshold, window=window,
                       min_samples=5, demean=True)


# ══════════════════════════════════════════════════════════════════════════
#  个股分时盯盘（★ 2026-11-28，用户："最多 5 只，自动标注支撑阻力，
#             大额压单/突破/跌破要即时推送，别等突破完才想起没提醒"）
# ══════════════════════════════════════════════════════════════════════════
# 例：京东方Ａ（000725）11-26 收 4.50 有压单 → 11-27 突破 4.50 应即时推。
@router.get("/watch-radar")
def watch_radar_status(day: str = Query(None, description="YYYY-MM-DD，缺省=今天")):
    """盯盘清单 + 当日支撑/阻力 + 已触发信号 + 规则说明（**规则随接口下发**）。"""
    from app import watch_radar as wr
    return wr.status(day=day)


@router.post("/watch-radar/targets")
def watch_radar_add(code: str = Query(..., description="6 位代码，如 000725"),
                    name: str = Query("", description="名称（可选，仅展示）"),
                    _user: dict = Depends(get_current_user)):
    """加入盯盘清单。**上限 WATCH_MAX_CODES（默认 30）**，超出返回 400。
    ★ 2026-12-20 补挂鉴权（AUTH_POLICY §1「写库」类禁止匿名；此前遗漏，与同组写接口不一致）。"""
    from app import watch_radar as wr
    r = wr.add_target(code, name)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "添加失败")
    return r


@router.delete("/watch-radar/targets/{code}")
def watch_radar_remove(code: str, _user: dict = Depends(get_current_user)):
    """从盯盘清单移除。
    ★ 2026-12-20 补挂鉴权（AUTH_POLICY §1「写库」类禁止匿名；此前遗漏，与同组写接口不一致）。"""
    from app import watch_radar as wr
    return {"ok": wr.remove_target(code)}


# ══════════════════════════════════════════════════════════════════════════
#  候选池盯盘（★ 2026-12-13，用户："高置信候选自动加入盯盘，跟现在的区分开，切换 tab"）
#  独立通道：名额独立、T+3 到期自动移出、影子跟踪（不进模拟盘）。
# ══════════════════════════════════════════════════════════════════════════
@router.post("/watch-radar/rotation/sync")
def watch_radar_rotation_sync(day: str = Query(None, description="YYYY-MM-DD，缺省=今天"),
                              _user: dict = Depends(get_current_user)):
    """手动把当日高置信候选同步进候选池盯盘（日批会自动跑，这里供补跑/调休日补）。"""
    from app import watch_radar as wr
    return wr.sync_rotation(day=day)


@router.get("/watch-radar/rotation")
def watch_radar_rotation_list(day: str = Query(None, description="YYYY-MM-DD，缺省=今天")):
    """候选池盯盘清单（只读）。⚠️ 观察通道，不是买入推荐（回测仅 9 笔样本）。"""
    from app import watch_radar as wr
    return {"ok": True, "max": wr.ROTATION_MAX, "hold_days": wr.ROTATION_HOLD_DAYS,
            "targets": wr.rotation_targets(day),
            "capacity": wr.rotation_capacity(day)}


@router.delete("/watch-radar/rotation/{code}")
def watch_radar_rotation_remove(code: str, _user: dict = Depends(get_current_user)):
    """把某只候选从候选池移除（软删除 removed=1，同日重跑不会复活）。
    ★ 2026-12-20 补挂鉴权（AUTH_POLICY §1「写库」类禁止匿名；此前遗漏，与同组写接口不一致）。"""
    from app import watch_radar as wr
    r = wr.remove_rotation(code)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "移除失败")
    return r


# ★ 2026-12-20：消息映射候选池（独立通道，带「消息映射+方向+主线」标记，T+3 到期）
@router.post("/watch-radar/news/sync")
def watch_radar_news_sync(day: str = Query(None, description="YYYY-MM-DD，缺省=最近映射日"),
                          _user: dict = Depends(get_current_user)):
    """手动同步消息映射到候选池（交易日 09:10 生成映射后自动同步；此接口供补跑/重算）。"""
    from app import watch_radar as wr
    return wr.sync_news(day=day)


@router.get("/watch-radar/news")
def watch_radar_news_list(day: str = Query(None, description="YYYY-MM-DD，缺省=今天"),
                          _user: dict = Depends(get_current_user)):
    """消息映射候选池清单（只读；观察素材，非买入推荐）。"""
    from app import watch_radar as wr
    return {"ok": True, "max": wr.NEWS_MAX, "hold_days": wr.NEWS_HOLD_DAYS,
            "targets": wr.news_targets(day),
            "capacity": wr.news_capacity(day)}


@router.delete("/watch-radar/news/{code}")
def watch_radar_news_remove(code: str, _user: dict = Depends(get_current_user)):
    """从消息映射候选池移除（软删除 removed=1，同日重跑不复活）。"""
    from app import watch_radar as wr
    r = wr.remove_news(code)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "移除失败")
    return r


# ★ 2026-12-22：日报「缩量启动形态」候选池（独立通道，无到期，只手动移除）
@router.post("/watch-radar/pattern/sync")
def watch_radar_pattern_sync(day: str = Query(None, description="YYYY-MM-DD，缺省=最新扫描日"),
                             _user: dict = Depends(get_current_user)):
    """从日报形态扫描同步当日命中到独立池（最多 15 只；日批自动跑，此接口供补跑/重算）。"""
    from app import watch_radar as wr
    return wr.sync_pattern(day=day)


@router.get("/watch-radar/pattern")
def watch_radar_pattern_list():
    """形态候选池清单（只读；预登记中，非买入信号）。"""
    from app import watch_radar as wr
    return {"ok": True, "max": wr.PATTERN_MAX,
            "targets": wr.pattern_targets(), "capacity": wr.pattern_capacity()}


@router.delete("/watch-radar/pattern/{code}")
def watch_radar_pattern_remove(code: str, _user: dict = Depends(get_current_user)):
    """从形态候选池移除（软删除 removed=1，同日重跑不复活）。"""
    from app import watch_radar as wr
    r = wr.remove_pattern(code)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "移除失败")
    return r


# ══════════════════════════════════════════════════════════════════════════
#  选股信号统一台账（★ 2026-12-13，只记账不决策；供"哪个信源有用"横向对比）
# ══════════════════════════════════════════════════════════════════════════
@router.get("/pick-signals/compare")
def pick_signals_compare(days: int = Query(60, ge=1, le=365,
                                           description="回溯天数")):
    """各选股信源的胜率/均值对比（题材候选 vs 建仓计划 vs 手工）。

    ⚠️ 只读小表 + 只读聚合，无外呼 ⇒ 匿名可读。
    ⚠️ 口径：收益 = 信号日**次日开盘**买入、T+N 收盘卖出；样本 <5 标 thin。
    """
    from app import pick_signals as ps
    return ps.compare(days)


@router.get("/pick-signals/list")
def pick_signals_list(days: int = Query(10, ge=1, le=90, description="回溯天数"),
                      source: str = Query("", description="信源过滤；空=全部")):
    """选股台账**明细**（最近 N 天逐条，`detail_json` 解析并入行）。

    ★ 2026-12-26：前端评分页「影子选票」卡片数据源 —— `top50_tbuild` 的
      detail 含 买点=support / 目标=resistance / 止损=support−0.5×ATR。
    ⚠️ 只读小表 + 无外呼 + 不写库 ⇒ 匿名可读（同 /pick-signals/compare，
      已登记 AUTH_POLICY.md §2）。
    """
    from app import pick_signals as ps
    return ps.list_rows(days, source)


# ══════════════════════════════════════════════════════════════════════════
#  判断台账（★ 2026-12-27：留档 + 事后对账——出场建议/持仓分级/观察器判读/铜裁决）
# ══════════════════════════════════════════════════════════════════════════
@router.get("/judgment-ledger/stats")
def judgment_ledger_stats(days: int = Query(60, ge=1, le=365, description="回溯天数"),
                          source: str = Query("", description="来源过滤；空=全部")):
    """判断台账**对账汇总**：按 source × verdict 分组看后续 T+1/3/5/10 实际收益。

    ★ 2026-12-27：补「L0 全缺」判断类输出的最小闭环（留档 + 事后对账）。
    ⚠️ 只读小表 + 只读聚合，无外呼无写库 ⇒ 匿名可读（已登记 AUTH_POLICY.md §2）。
    ⚠️ 口径：判断日收盘为基准、T+N 收盘算涨跌%；**只给实际收益不判对错**
       （verdict 语义各异：动作/档位/状态/驱动类型），样本 <5 标 thin。
    """
    from app import judgment_ledger as jl
    return jl.stats(days, source)


@router.get("/judgment-ledger/list")
def judgment_ledger_list(days: int = Query(14, ge=1, le=90, description="回溯天数"),
                         source: str = Query("", description="来源过滤；空=全部")):
    """判断台账**明细**（最近 N 天逐条，`detail_json` 解析并入行）。匿名只读同 /stats。"""
    from app import judgment_ledger as jl
    return jl.list_rows(days, source)


@router.post("/watch-radar/scan")
def watch_radar_scan(push: bool = Query(False, description="是否真推企微（手动调试默认不推）"),
                     _user: dict = Depends(get_current_user)):
    """手动扫一次（盘后调试用）。**默认不推送**，避免调试时吵到自己。
    ★ 2026-12-20 补挂鉴权（AUTH_POLICY §1「外部请求」类禁止匿名；此前遗漏，与同组写接口不一致）。
    ⚠️ `push=true` 还会写信号日志并推企微。"""
    from app import watch_radar as wr
    return wr.scan_once(push=push)


@router.post("/watch-radar/llm-review")
def watch_radar_llm_review(code: str = Query(..., description="6 位代码"),
                           day: str = Query(None, description="YYYY-MM-DD，缺省=今天"),
                           _user: dict = Depends(get_current_user)):
    """LLM 解析该标的今日盘面（★ 2026-11-29，**按需触发**：点一次调一次、一次一只）。

    数据底座全现成：盘口（1 请求）+ 分时（1 请求）+ 盯盘关键位 + 做T预案 + 当日信号。
    输出为观察器文本，非投资建议；LLM 未配置/调用失败时返回 400 + 原因。
    ★ 2026-12-20 补挂鉴权（AUTH_POLICY §1「烧 LLM」类禁止匿名；此前遗漏）。
    """
    from app import watch_radar as wr
    r = wr.llm_review(code, day)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "解析失败")
    return r


@router.get("/watch-radar/quotes")
def watch_radar_quotes(codes: str = Query(None, description="逗号分隔 6 位代码；缺省=盯盘清单")):
    """盯盘**实时快照**（★ 2026-11-29，3 秒级）——只取价，不判信号。

    与 `/watch-radar/scan` 的分工（用户："腾讯做不到秒级吗 / 一分钟更新一次吗"）：
      · 本接口：`get_depth_batch` 1 请求拼 N 只（可到 ~100 只）+ 3 秒服务端共享缓存
        ⇒ 20 只 = **0.33 请求/秒**，价格 **3 秒级**
      · `scan`：判定突破/跌破/压单需要关键位（远程库往返），只能 60 秒级
    ⚠️ 缓存是**多用户共享**的：开页面的人再多，上游请求仍恒为 0.33 请求/秒，
       不会把服务器 IP 打进腾讯 WAF。
    """
    from app import watch_radar as wr
    cs = [c.strip() for c in (codes or "").split(",") if c.strip()]
    return wr.quotes(cs or None)


@router.get("/trade-lens/judge")
def trade_lens_judge(code: str = Query(..., description="6 位代码"),
                     day: str = Query(None, description="YYYY-MM-DD，缺省=今天"),
                     name: str = Query("", description="股票名称（AH 判别需要它做校验）")):
    """三条**客观判别器**（★ 2026-12-01）：量能 / 伴生 / AH 背离。

    回答的是"这是不是故意砸盘/个股出事还是板块性"这类**有客观答案**的问题，
    **不回答"该不该买"**（那取决于成本、仓位、风险承受度）。

    · 看量：故意砸盘必须放量；缩量阴跌 = 没人买，不是有人卖
    · 看伴生：板块齐跌 = 系统性；独跌 = 个股资金行为
    · 看 AH：A 独跌 H 稳 = A 股资金行为；AH 齐跌 = 消息/基本面

    ⚠️ 阈值见 `trade_lens.CFG`，**均未回测**；缺数据一律 `unknown`，不填 0。
    """
    from app import trade_lens as _tl
    return _tl.judge_moves(code, day, name)


@router.get("/trade-lens/scenario")
def trade_lens_scenario(day: str = Query(None, description="YYYY-MM-DD，缺省=今天")):
    """情景**读数**（S1 逼空 / S2 整固 / S3 深回吐）—— **只给读数，不判情景**。

    为什么不直接判"当前是 S2"：情景边界需要阈值，而阈值未经回测；
    一旦写死，等于系统替你下结论，与本项目"不造未经检验的闸门"冲突。
    这里把三种情景各自需要的读数摆出来，对照由人做。
    """
    from app import trade_lens as _tl
    return _tl.scenario_read(day)


@router.get("/trade-lens/portfolio-template")
def trade_lens_portfolio_template():
    """组合层权重模板（**仅展示/对照，不参与任何计算**）。

    权重是个人风险偏好，硬编码等于替用户做决定；既有
    `coach.position_sizing` 仍是个股档位的唯一实现，两者分工：
    本模板给「打算怎么分」，position_sizing 给「这只票能占多少」。
    """
    from app import trade_lens as _tl
    return _tl.portfolio_template()


@router.get("/watch-radar/extras")
def watch_radar_extras(codes: str = Query(..., description="逗号分隔 6 位代码，最多 20 只")):
    """盯盘卡「情报行」批量数据（★ 2026-11-29）：消息面（新闻+情绪）+ 主力行为状态。

    纯读、逐块降级；主力走日批表（30min 缓存），新闻模块内 300s/只 缓存。
    """
    from app import watch_radar as wr
    return wr.extras([c for c in codes.split(",") if c.strip()])


# ══════════════════════════════════════════════════════════════════════════
#  政策脉冲（★ 2026-11-28，用户复盘 11-27："政策中午发文，午盘开盘猛拉，
#            我当时不知所措" —— 12:23 通稿 → 13:00 开盘猛拉 → 13:33 期货涨停）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么不能靠 cluster】`flash_news.cluster` 虽有「国内政策」，但 11-27 同主题的
#   "规范减持""伪科技上市"全被分到「其他」⇒ 标签不可靠，必须按**正文关键词**识别。
# 【定位】纯观察器：只回答"这条政策可能影响哪些板块"，不改评分、不进闸门、不给买卖建议。
@router.get("/policy-pulse")
def policy_pulse_view(
        hours: int = Query(0, ge=0, le=168,
                           description=">0 取最近 N 小时（盘中用）；0=按交易日"),
        day: str = Query(None, description="YYYY-MM-DD，缺省=库内最新"),
        max_events: int = Query(8, ge=1, le=20)):
    """政策快讯 → 受益板块映射。

    `sectors[].chg_pct` 为**收盘定稿**口径（plate_daily_zz）；
    当日快照未落库时为 null（盘中只给板块名单，涨跌请看实时行情）。
    """
    from app import policy_pulse as pp
    return pp.scan(day=day, hours=hours, max_events=max_events)


# ══════════════════════════════════════════════════════════════════════════
#  题材轮动（★ 2026-11-28，用户："zzshare 有个题材轮动的功能，项目需要加入"）
# ══════════════════════════════════════════════════════════════════════════
# 【核心】轮动的价值在**变化量**（新进/跃升/掉队/加速），不在涨幅榜本身。
#   只展示排名 = 把轮动做成了"涨幅榜"，那是最没有增量的一种做法。
# 【已验证】`is_new` 究竟有没有预测力（122 个交易日 / 455 个事件）：
#   D+1 +0.032%(t=0.76) / D+3 +0.101%(t=2.17) / D+5 +0.157%(t=3.24)
#   ⇒ D+5 统计显著，但**胜率仅 48.6%**（均值被少数大涨拉高），
#     且 +0.157% 扣掉双边成本后为负 ⇒ `tradable=False`。
#   ⚠️ 所以本接口只做**事实展示**，不把 is_new 包装成入场信号。
@router.get("/rotation-candidates")
def rotation_candidates_view(
        day: str = Query(None, description="YYYY-MM-DD，缺省=题材库最新"),
        top_plates: int = Query(6, ge=1, le=12, description="最多取几个入选题材"),
        per_plate: int = Query(4, ge=1, le=10, description="每个题材最多贡献几只"),
        limit: int = Query(20, ge=1, le=50, description="候选池上限"),
        refresh: bool = Query(False, description="跳过 5 分钟缓存强制重算")):
    """题材阶段 → 成分股 → **候选池**（★★ 2026-11-30，补 ②主线→③个股 的断链）。

    【为什么有这个接口】用户："新加的题材轮动没有利用上"。
      实测确认 `topic_rotation` 的消费者只有它自己 + 页面 + 日批调度器，
      决策卡/教练卡/盯盘/评分全都不读它 ⇒ "哪个方向在启动"算出来了，
      但没有任何模块接着问"这个方向里做哪只"。

    链路：
      `stage()` 取 emerging（启动）优先、其次 leading（主升）
        → `constituents()` 拿成分（含当日涨跌/5日/主力阶段）
        → 上层否决下层：crowded/fading 题材**整题材排除**
        → 个股排除：主力出货/下跌、ST、已涨停（单列次日观察）
        → 按优先级排序（题材阶段 + 主力阶段 + 位置）

    ⚠️ 三条纪律：
      ① 零新增外部数据源（只用题材库 + `stock_facts_wide` 日批产物）
      ② **不产出买点**：评分只展示不排序（`SIGNAL_STATUS` 已判评分 FAIL）
      ③ 被排除的都带原因（`excluded.samples` + `skipped_plates`）

    ⚠️ 首次调用约 20~25s（每个入选题材要拉一次 zzshare 名单，之后进程缓存 1 天）；
      结果缓存 5 分钟，调度器交易时段每 10 分钟预热 ⇒ 正常打开基本命中缓存。
    """
    from app.rotation_candidates import candidates as _c
    return _c(day=day, top_plates=top_plates, per_plate=per_plate,
              limit=limit, refresh=refresh)


@router.get("/crowded-codes")
def crowded_codes_view(
        day: str = Query(None, description="YYYY-MM-DD，缺省=题材库最新"),
        refresh: bool = Query(False, description="跳过 5 分钟缓存强制重算")):
    """「高位拥挤」风险名单（★★ 2026-11-30，第 ③ 项）。

    `crowded` = 题材名次在前 10、**但加速度转负**（已涨到前排且不再加速）
    —— 与 `SIGNAL_STATUS` 里"评分 Top50 后 5/10 日跑输 −1.43/−2.21pt"
      是**同一现象的两面**：高分/高位 = 已被充分定价。

    【★★ 判据不是"crowded 就危险"，实测推翻了直觉】
      近 6 日 crowded 题材数：11-23 6 / 11-24 7 / 11-25 **8** / 11-26 6 /
      11-27 **0** / 11-30 **0**（暴涨日全部题材都在加速）。
      而 11-25 crowded 最多那天，板块广度恰好**弱势**（avg −3.13%、4.8% 上涨）。
      ⇒ 真正危险的是「**高位堆积 × 环境转弱**」：
        · crowded_n ≥ 5 且 广度 level ≤ 0 → `risk=high`
        · crowded_n ≥ 5 但广度强势        → `risk=watch`
        · crowded_n < 5                  → `risk=low`

    返回 `codes: {code: [题材名]}`，供评分榜/持仓按 code 打标签。

    ⚠️ **风险标注，不是卖出信号**；评分与排序口径一处未改
       （`ranking_history` 是唯一事实源，改它要重新预登记）。
    """
    from app.rotation_candidates import crowded_codes as _cc
    return _cc(day=day, refresh=refresh)


@router.get("/topic-rotation")
def topic_rotation_view(
        day: str = Query(None, description="YYYY-MM-DD，缺省=库内最新"),
        n_days: int = Query(5, ge=1, le=60, description="排名主口径（累计天数）"),
        plate_type: int = Query(17, description="17=题材 / 15=概念 / 14=行业"),
        top: int = Query(15, ge=1, le=50)):
    """题材轮动视图：`top` / `new_in` / `surge` / `drop` / `accel`。

    只陈述变化（谁进榜、谁掉队、谁在加速），不含买卖建议。
    信号有效性见 `/topic-rotation/verify`（当前 tradable=False）。
    """
    from app import topic_rotation as tr
    return tr.view(day=day, n_days=n_days, plate_type=plate_type, top=top)


@router.get("/topic-rotation/dashboard")
def topic_rotation_dashboard(
        day: str = Query(None, description="YYYY-MM-DD，缺省=库内最新"),
        plate_type: int = Query(17, description="17=题材 / 15=概念 / 14=行业")):
    """**页面主接口**：环境 + 统计 + 四阶段 + 各榜单一并返回。

    这是「题材轮动」独立页的唯一数据源，避免前端拼 4~5 个请求。
    """
    from app import topic_rotation as tr
    return tr.dashboard(day=day, plate_type=plate_type)


@router.get("/topic-rotation/history")
def topic_rotation_history(
        days: int = Query(8, ge=3, le=30, description="回看几个交易日"),
        top: int = Query(20, ge=5, le=50, description="图上最多画几条"),
        plate_type: int = Query(17, description="17=题材 / 15=概念 / 14=行业")):
    """最近 N 日的**排名序列**（ECharts 排名流图数据）。

    `ranks` 中 `null` = 当日不在榜 ⇒ 图上断开（不画到地板）。
    """
    from app import topic_rotation as tr
    return tr.ranks_history(days=days, top=top, plate_type=plate_type)


@router.get("/topic-rotation/constituents")
def topic_rotation_constituents(
        code: str = Query(..., description="板块代码，如 803041"),
        plate_type: int = Query(17, description="17=题材 / 15=概念 / 14=行业"),
        day: str = Query(None, description="YYYY-MM-DD，缺省=stock_facts_wide 最新日"),
        top: int = Query(12, ge=1, le=50),
        name: str = Query(None, description="板块名（用于映射细分题材库的精确成分）")):
    """板块 → **相关个股**（按当日涨跌幅降序）。

    ★ 2026-12-10：`name` 传板块名时，额外返回 `precise`（细分题材库的精选成分，
      带产业链环节 + 相关性原文）—— 宽口径题材（如「机器人概念」1313 只）
      靠它才能给出真正相关的票。不传则只有宽口径 `items`。

    ⚠️ 首次调用会外呼 zzshare 拿成分名单（之后进程缓存 1 天）；
       `precise` 会额外拉 1~3 个细分题材详情（同样有缓存）。
    """
    from app import topic_rotation as tr
    return tr.constituents(code, plate_type=plate_type, day=day, top=top,
                           plate_name=name)


@router.get("/topic-rotation/lib")
def topic_rotation_lib():
    """**细分题材库**（zzshare `topic_table`，140 个，含官方阶段与驱动逻辑摘要）。

    与 `/topic-rotation`（板块级）是**两套口径**：前者细分且更锐，后者宽泛且更钝，
    实测名称只能对上 9/140 ⇒ 刻意不做匹配，两块并列展示。
    """
    from app import topic_rotation as tr
    return tr.topic_lib()


@router.get("/topic-rotation/detail")
def topic_rotation_detail(
        unique_key: str = Query(..., description="题材的 unique_key（**不是数字 id**）")):
    """单个细分题材详情：驱动逻辑全文 + `rows`（个股 + zzshare 给的相关性说明）。

    ⚠️ 参数必须是 `unique_key`；传数字 id 会返回 `API Error: None`（实测）。
    """
    from app import topic_rotation as tr
    return tr.topic_detail(unique_key)


@router.get("/topic-rotation/lib-history")
def topic_rotation_lib_history(
        unique_key: str = Query(..., description="题材的 unique_key"),
        days: int = Query(30, ge=1, le=200)):
    """某个细分题材的**阶段历史**（stage_tag 怎么变）。

    ⚠️ 源端无历史接口 ⇒ 本序列从 2026-11-28 起逐日积累，早期只有 1~2 个点。
    """
    from app import topic_rotation as tr
    return tr.lib_history(unique_key, days=days)


@router.get("/topic-rotation/verify")
def topic_rotation_verify(
        plate_type: int = Query(17, description="17=题材 / 15=概念 / 14=行业"),
        horizon: int = Query(5, ge=1, le=10, description="持有期（交易日）"),
        min_days: int = Query(30, ge=5, le=500, description="最少覆盖天数"),
        regime: int = Query(None, description="市场环境过滤：1=强势 / 0=中性 / -1=弱势 / 不传=全部")):
    """**信号有效性检验**（事件研究）：is_new=1 的题材后续超额 vs 全体均值。

    ⚠️ 手动调用（要扫全表），不要放进轮询。
    返回 `valid`（统计上非噪声）与 `tradable`（扣完成本还能用）两个判据 ——
    2026-11-28 实测：valid=True 但 tradable=False（胜率 48.6%）。

    ★ 按 `regime` 分层是**最关键的一步**（用户："看他在牛市以及熊市的表现"）：
      强势 +0.053%(胜率50%) / 中性 +0.242%(59%) / 弱势 -0.001%(**42%**)
      ⇒ 弱势环境里追新进题材，5 天后 58% 是亏的。
    """
    from app import topic_rotation as tr
    return tr.verify(plate_type=plate_type, horizon=horizon,
                     min_days=min_days, regime_level=regime)


# ══════════════════════════════════════════════════════════════════════════
#  市场热点追踪（2026-12-13；纯观察器，零决策链）
#  口径/阈值/不做什么见 app/hotspot_tracking.py 模块头。
# ══════════════════════════════════════════════════════════════════════════
@router.get("/hotspot/tracking")
def hotspot_tracking_view(
        days: int = Query(30, ge=1, le=90, description="回溯天数；实际起点受快讯库最早日期约束"),
        plate_type: int = Query(17, description="17=题材 / 15=概念"),
        sort: str = Query("heat", description="heat / first_date / precursor"),
        focus: str = Query("", description="''=全部快讯 ｜ policy_us=只看政策+美国/海外")):
    """热点回顾 + 前兆快讯（只读、无外呼、无 LLM）。

    匿名理由（AUTH_POLICY §2 / Guardrails §12）：本接口**只读既有两张表**、
    零外呼、不触发 LLM、不改任何生产表；同一份数据在 `/hotspot-tracking` 页只有一处展示。
    前端轮询缓存 30min，不要高频调用（扫几千条快讯建倒排索引）。

    ★ 2026-12-13（用户）：`focus=policy_us` 只看"政策 + 美国/海外"两类快讯，
    口径见 `app/hotspot_tracking.match_focus()`（与检验脚本同一实现，不另写一套）。
    """
    from app import hotspot_tracking as ht
    return ht.load(days=days, plate_type=plate_type, sort=sort,
                   focus=(focus or None))


@router.post("/hotspot/analyze")
def hotspot_analyze(
        days: int = Query(30, ge=1, le=90),
        plate_type: int = Query(17, description="17=题材 / 15=概念"),
        limit: int = Query(10, ge=1, le=20, description="最多精判几个热点"),
        focus: str = Query("", description="''=全部快讯 ｜ policy_us=只看政策+美国/海外"),
        _user: dict = Depends(get_current_user)):
    """手动触发 LLM 语义精判（★ 烧 token，必须登录；默认不自动触发）。

    ⚠️ 快讯文本外发 LLM —— 页面已明示；本接口一次只调一次 call_llm，
    结果按 (hotspot_key,news_id,model) 幂等落 hotspot_news_links 缓存。
    前端调用后需刷新 GET 才能看到新结论（不做隐式二次调用）。
    """
    from app import hotspot_tracking as ht
    return ht.analyze_with_llm(days=days, plate_type=plate_type, limit=limit,
                               focus=(focus or None))
