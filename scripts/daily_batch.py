#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】日批合并脚本：一次运行完成全部盘后重活（唯一计算入口）
================================================================================

为什么要有它（2026-09-07 事故复盘）：
  Render 免费实例 512MB 内存 + 临时磁盘，盘后有十几个定时任务各自回源拉数据
  → 内存爆 / 腾讯 WAF 满屏拦截 / Supabase 550MB 每天 → 崩溃重启死循环。

三条设计原则：
  1) ★ 输入复用（根治 WAF）：K线/指标/主力行为统一读 backend-pack.db（零回源）；
     全市场行情**只拉一次**并写进 tencent._cache，后续所有任务共享。
     网络请求从「每天几千次」降到个位数，限流问题自然消失。
  2) ★ 单一入口：所有盘后重活集中在这里（Actions 定时 or 手动 dispatch），
     Render 侧只做只读服务（RENDER_READ_ONLY=1）。
  3) ★ 容错：任一任务失败不中断整体，最后统一汇总并企微告警（可选）。

幂等：各任务写库均为 ON CONFLICT 幂等，重跑安全。

用法：
  python scripts/daily_batch.py --tasks all
  python scripts/daily_batch.py --tasks strategy_scan,contradiction_scan
  python scripts/daily_batch.py --tasks daily_report --force
  python scripts/daily_batch.py --list
================================================================================
"""

import argparse
import asyncio
import os
import signal
import sys
import time
import traceback
from datetime import datetime

# ★ 2026-09-19：Windows 控制台默认 **GBK**，而本脚本的汇总行用了 ✅/❌ 等非 GBK 字符
#   ⇒ print 时抛 UnicodeEncodeError；更糟的是 **except 分支里的 ❌ 也会抛**，
#   导致「连失败明细都打不出来，整个进程直接退出」（2026-09-19 本地实测踩到）。
#   这里把 stdout/stderr 的解码错误策略改成 replace —— 保留 GBK 编码（中文照常），
#   仅把该编码不支持的字符退化成 `?`，**进程绝不会因编码崩**。
#   Actions / Linux（UTF-8）下 reconfigure 不改变任何行为 ⇒ 线上日志不受影响。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, BACKEND)


def load_env():
    """加载 backend/.env（本地跑用；Actions 走 secrets 环境变量）。"""
    path = os.path.join(BACKEND, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _notify(text: str):
    """企微告警（未配置 WECHAT_WEBHOOK 则静默跳过）。"""
    hook = (os.environ.get("WECHAT_WEBHOOK") or "").strip()
    if not hook:
        return
    try:
        import requests
        requests.post(hook, json={
            "msgtype": "markdown",
            "markdown": {"content": f"### 日批任务告警\n{text}"},
        }, timeout=10)
    except Exception as e:
        print(f"  [notify] 告警发送失败: {e}")


# ── 任务实现 ────────────────────────────────────────────────────────────────

def task_backfill():
    """回测价格库增量回填（战法回测 / 快照 T+N 收益 / 模拟盘结算的数据底座）。

    ★ 2026-09-16：quota 150 → 不限量（backfill_lagging）。
      根因：回填的 Render 常驻循环被 RENDER_READ_ONLY=1 关闭（scheduler._heavy），
      只剩本日批一天一次供给；而 `_collect_rank_codes(7)` 近 7 天上榜股去重
      ≈157 只 > 配额 150 → 插队机制占满配额仍不够，普通股几乎补不到。
      实测代价：09-09 快照的 T+5（目标日 09-16）覆盖仅 25/50。

    ★★ 2026-10-27（实测 2936s / 1029 只全试 / 904 只仍滞后）：
      不限量反而有害——1056 次请求 × 1s 限速 + 东财断连 + 腾讯 WAF 冷却，
      49 分钟里大半是失败重试，**当日真正需要的近几天数据反被挤在后面**。
      改为「近 5 日缺口必补（不占配额）+ 老缺口每天 150 只」：
      稳态日批降到 ~10 分钟，且当日数据 100% 齐全；老缺口逐日追平。
      需要一次性追平历史时：`backfill_lagging(quota=None)`。

    ★★ 2026-11-04（日批实测 **3440s = 57 分钟，占整批 55%**）：**拆成两个任务** ——
      本任务只跑 `phase="fresh"`（近 5 日必补），老缺口交给 `task_backfill_rest`
      并**排到日批最后**。原来两者在同一个循环里，老缺口的失败重试把排在 [1/49]
      的这一步拖到 57 分钟，**后面 48 个任务全在等它**（而它们根本不依赖老缺口）。
    """
    from backfill_history import backfill_lagging
    # ★★ 2026-11-04：只跑近 5 日必补（当日刚需、快）；老缺口见 task_backfill_rest
    r = backfill_lagging(phase="fresh")
    # ★ 2026-10-20：显式回报滞后/STALE 数量（原先把整个 dict 塞进日志，
    #   747 只滞后时被淹没；而旧逻辑还会把"源限流"伪装成"已同步"）。
    miss = r.get("stock_missing") or []
    # ★★ 2026-11-06：`aborted` 必须回显 —— 上次日批"补 9 只"却报"完成"，
    #   而真实原因是源无数据、逐只在空转（最终被框架按 1800s 杀死）。
    #   区分"补完了"和"主动止损"是排障的第一信息。
    _ab = r.get("aborted") or ""
    txt = (f"回填{'中止' if _ab else '完成'}: {r.get('stock_rows')} 行，"
           f"基准 {r.get('benchmark')}，"
           f"必补 {r.get('stock_fresh')} / 老缺口 {r.get('stock_rest')}，"
           f"实际试 {r.get('stock_done')} 只，"
           f"仍滞后 {len(miss)} 只，STALE {r.get('stale') or 0} 只")
    if _ab:
        txt += f"｜⚠ {_ab}"
    if miss:
        txt += f"（前5: {', '.join(miss[:5])}）"
    return txt


def task_backfill_rest():
    """回测价格库**老缺口**回填（慢，排日批最后，不阻塞任何下游）。

    ★★ 2026-11-04（用户："拆回填任务，别让老缺口阻塞"）：从 `task_backfill` 拆出。
      它每天最多补 `DAILY_STOCK_QUOTA`（150）只"滞后 > 5 天"的票，单日可能跑几十分钟，
      但**不产出任何当日刚需数据** —— 只影响历史回测的完整性。
      而原位置在 `[1/49]`，实测把整批拖成 1h43m。
    ★ 失败不抛：老缺口晚一天追平无害；当日数据由 `task_backfill`（fresh 段）保证。
    """
    from backfill_history import backfill_lagging
    try:
        r = backfill_lagging(phase="rest")
    except Exception as e:
        return f"回填(老缺口): WARN {str(e)[:70]}（不影响当日数据）"
    miss = r.get("stock_missing") or []
    return (f"回填(老缺口): 补 {r.get('stock_rows')} 行"
            f"（池内老缺口 {r.get('stock_rest')} 只，本轮至多 150）"
            f"，仍滞后 {len(miss)} 只")


def task_kline_closes():
    """`kline_cache.closes61`（最近 61 根收盘的紧凑列）维护。

    ★ 2026-10-26 新增（egress）：`stock_facts` 要算 ret5/ret20/距 60 日高点，原来只能
      整列读 `kline_data`（15KB/行 × 1800 只 ≈ 27MB/日）。有紧凑列后 ≈0.9MB。
    ★ 常态零成本：写入方 `save_kline_cache` 已顺手维护；本任务只在**历史行还没补**
      （`closes61 IS NULL`）时才读 `kline_data`（一次性 ≈41MB），之后每次都是 0 行。
    ★ 排在 backfill 之后（新 bar 已入库）。
    """
    from app.scoring.kline_cache import backfill_closes61
    r = backfill_closes61()
    return f"closes61: 补 {r['updated']} 行（{r['batches']} 批）"


def task_mainflow():
    """主力资金流回填（筹码/主力行为因子的输入）。逐股限速，全池约 7 分钟。

    ★★ 2026-10-25（用户："评分 top50 的主力行为怎么是空的"）：
      原来只 `backfill_all()`（回填 `backtest_prices` 的 1032 只），而评分榜宇宙是
      2854 只 ⇒ 1822 只没有 flow ⇒ `overlay.signal` 恒 NULL（吸筹/出货都要读 flow）
      ⇒ 「主力」列大面积空白。`get_all_codes()` 已改取并集，这里再补一次**当日缺口**
      （增量：日更后通常只剩个位数，成本≈0）。
    """
    from app.mainforce.flow import (backfill_all, backfill_missing, backfill_today,
                                    thin_codes)
    # ★★ 2026-10-25（用户实测：逐只补 1803 只花了 53 分钟，且**每天都会重来**——
    #   backfill_all 只覆盖 backtest_prices 的 1032 只，其余 ~1800 只天天"缺当日"）：
    #   ① 当日缺口 → **全市场批量**（东财 clist，~55 请求 ≈1 分钟）；
    #   ② 逐只拉 130 天历史（backfill_all，1032 只 ≈30 分钟）**不再每天跑** ——
    #      只有当 `MAINFLOW_FULL=1`（首次建库/重构后）才需要；
    #   ③ 之后唯一需要逐只拉的是"历史行数 <5"的新入池代码（通常个位数）。
    full = str(os.environ.get("MAINFLOW_FULL") or "").strip() in ("1", "true", "yes")
    base = backfill_all() if full else "skip（默认只补当日；深层全量回填设 MAINFLOW_FULL=1）"
    today = backfill_today()
    thin = thin_codes()
    limit = int(os.environ.get("MAINFLOW_GAP_LIMIT") or 0)
    gap = backfill_missing(codes=thin, limit=limit) if thin else {"tried": 0, "thin": 0}
    return f"资金流: {base}；当日批量: {today}；薄历史补洞({len(thin)} 只): {gap}"


def task_market_snapshot():
    """全市场收盘行情快照（盘后/周末直接从快照恢复，首页秒开）。"""
    from app.tencent import save_market_snapshot
    ok = save_market_snapshot()
    if not ok:
        raise RuntimeError("save_market_snapshot 返回失败")
    return "行情收盘快照已保存"


def task_eq_anchor():
    """等权锚（市况第二锚）日增量：全池中位/均值日收益 → eq_anchor_history → 判态。

    ★ 2026-10-25 新增（评分分市况重构 §7 判据冻结 v1.0 的 H3 双锚 / H2' 阴跌门控）：
      历史已由 scripts/backfill_eq_anchor.py 一次灌入（2005 起，含 state 回填）；
      本任务从全市场行情缓存取当日收益（零新增 egress），60 日窗口判态后供
      shadow_defensive（H2' 门控）与 eq_anchor_check（H3 双锚）消费。
      依赖：行情缓存已刷新（market_snapshot 之后）；缺数据日跳过保留旧行（不抛）。
    """
    from app.backtest.eq_anchor import run_daily
    r = run_daily()
    if r.get("ok"):
        return (f"等权锚: {r['date']} 中位 {r['ret_median']:+.3%}"
                f"(n={r['universe_n']}) → {r.get('state')}")
    if r.get("skipped"):
        return f"等权锚: {r.get('note')}"
    return f"等权锚: {r.get('note')}（跳过，保留旧行）"


def task_shadow_defensive():
    """H2' 阴跌防御影子榜（variant=defensive）：旁路落库，不改生产排序。

    ★ 2026-10-25 新增（判据冻结 §7/用户拍板②）：阴跌段（eq_anchor=bear_slow）
      银行组总分 ×1.80（in-sample 定参 δ=0.80，见
      reports/insample_defensive_params_20261025.md）；非阴跌段榜=base。
      判定走 scripts/defensive_edge_check.py（前瞻段才判，月度自动复核）。
      依赖 rank_live 落库 + eq_anchor 判态，故排两者之后；与衰减榜共表但只动
      variant='defensive' 行。
    """
    from shadow_defensive_ranking import run
    return run(top=50, apply=True)


def task_defensive_group():
    """宽防御组（方案 A：银行 ∪ 高股息代理 ∪ 低波）—— **对照用，未定参**。

    ★ 2026-10-25 新增（用户："把银行组扩成高股息/低波组"）：
      日批算一次落 `defensive_group_daily`（读 `kline_cache` 全表 ≈41MB 算 60 日波动率，
      与用户点击无关）；前端「本地实时」只读这份组名单（≈15KB）后在**浏览器**里逐只
      精算 —— 零后端 egress。
      ⚠️ 本组不改 `variant='defensive'`（银行组 δ=0.80 是冻结定参），只作对照；
         要动判定须重新定参 + 预登记。
    """
    from app.scoring import defensive_group as dg
    r = dg.build(apply=True)
    return (f"宽防御组: {r['date']} 共 {r['n']} 只"
            f"（银行 {r['bank']} / 高股息代理 {r['dividend_proxy']} / 低波 {r['low_vol']}）")


def task_calendar():
    """财经日历刷新（金十）——原 Render 每日 07:00 循环（calendar_loop）被只读模式关闭，
    缓存文件停在 09-04；而它是 LLM 复盘的「事件排期」输入（非农/CPI/FOMC 的时间与前值/预期），
    也是前端日历页的数据源。

    失败不抛异常（返回 0 条 + 保留旧缓存，日历是低频静态数据，过期一天远好于没有）；
    连续失败由 health.record("jin10_calendar") 的既有机制告警。
    """
    from app.flash.calendar import refresh
    n = refresh()
    return f"财经日历: {n} 条" + ("" if n else "（⚠️ 本次未取到，保留旧缓存）")


def task_market_regime():
    """市场状态判定（评分动态权重 / 战法准入 / trade_gate / 主力乘数的事实来源）。

    ★ 2026-09-11：该判定原为 Render 每日 15:40 循环（regime_cache_loop），只读模式
      下被关，而日批任务清单漏了它 → market_regime_history 停在 09-08，日志里
      「应用市场状态权重 2026-09-08 neutral」，评分权重/战法准入/闸门全是 3 天前的。
      依赖 backfill 先写入沪深300当日数据，故紧排其后（strategy_scan/score_snapshot 之前）。
    ★ 2026-09-13：refresh_regime_cache 已改同日幂等（当日已有判定行即跳过），
      与 Render 15:40 常驻循环双跑不再互相污染"昨日"（两日确认不再退化单日）。
    """
    from app.backtest.market_regime import refresh_regime_cache
    cache = refresh_regime_cache()
    if not cache or not cache.get("state"):
        raise RuntimeError("市场状态判定失败（沪深300当日数据未就绪？）")
    return (f"市场状态: {cache.get('date')} {cache['state']} "
            f"权重={cache.get('weights')}")


def task_regime_alert():
    """市况转档提醒（2026-09-22 新增）——状态切换时推企微，把"等待"自动化。

    ★ 用户痛点：买入闸门的 C 条件就是"市况允许"（defensive 禁买），此前
      `market_regime_history` 只落库、无任何推送 ⇒ 用户只能每天自己盯指数。
    设计见 `app/coach/regime_alert.py` 模块头：
      · 紧排 `task_market_regime` 之后（当日判定已落库才比对）
      · 同日去重（`regime_alert_log.date` 主键）⇒ 补跑安全
      · 转档 force 推送（穿透 WECHAT_BUSINESS_ALERTS，属关键通知）
      · 文案联动观察池（ready≥2 / 三绿计数）
    无切换时秒过（返回"无切换"，不计失败）。
    """
    from app.coach.regime_alert import run_alert
    return run_alert()


def task_event_alert_backfill():
    """E2 政策脉冲**漏推兜底**（★★ 2026-12-13，实测漏过一次才补的）。

    背景：`market_events` 里 2026-11-27 与 12-08 都 `e2_policy_surge=1`，
    但 `event_alert_log` 只有 12-08 一条 ⇒ **11-27 触发后没送达**（`push_log` 亦无）。
    根因：`scheduler.event_alert_loop` 的 `run_alert()` 依赖实时行情缓存
    （`get_event_signal()` → `tencent._cache`）；盘后服务重启/快照未恢复时
    `available=False` ⇒ 直接 return 且**不写 mark_done**，到次日日期一变就永远补不回来。

    本任务：日批读**已落库**的 `market_events`（不依赖实时缓存）补推。
    ⚠️ **只补送达，不重新判定** —— 读的是 scheduler 已判定的 `e2_policy_surge`，
    不重算 E2（两处判定必然漂移，本项目铁律）。
    ⚠️ 回看窗口仅 5 自然日；更早的推了也没用，且会与当前市况错位。
    """
    from app.events.alert import run_alert_backfill
    return run_alert_backfill()


def task_mainforce_state():
    """主力行为状态日批（mainforce_state 表，原 Render 17:30 循环）。

    ★ 2026-09-09 迁移：Render 只读模式（RENDER_READ_ONLY=1）下该循环在
      _heavy() 里被关闭 → 表停更（09-04 起落后）。日批环境数据齐全：
      bars 走 pack（零回源）+ mainflow_history（本日批 mainflow 任务产出）
      + float_shares（market_snapshot 快照，故本任务必须排在它之后）。
    消费方：后端排行榜主力标注 / trade_gate / confluence 吸筹+2出货-2 /
    每日日报的主力汇总与 L3 交叉扫描。
    """
    from app.mainforce.state import refresh_all
    regime = None
    try:
        from app.backtest.market_regime import (
            get_regime_cache, restore_regime_cache_from_db)
        regime = (get_regime_cache() or {}).get("state")
        if not regime:
            # ★ 审查 P1-5：独立进程缓存为空，先从历史表恢复（task_market_regime
            #   在本批更早处已写入当日缓存，此处只是兜底）
            restore_regime_cache_from_db()
            regime = (get_regime_cache() or {}).get("state")
    except Exception:
        pass  # regime 缺省 None = 乘数闸门不生效，与 scheduler 行为一致
    return f"主力行为状态: {refresh_all(None, regime)}"


def task_gate_snapshot():
    """买入闸门就绪度落库（2026-09-22 新增）—— 攒样本以验证 gate 的预测力。

    ★ 缺口：`trade_gate`（9-17 上线）**只有实时视图、无历史** ⇒ 无法回答
      「ready 3/3 vs 2/3 vs 1/3 的后续收益是否真有差别」。它已承担决策重量
      （观察池/用户动线）⇒ 必须攒样本验证；且 3/3 在防御市常为 0 ⇒ 样本天然慢，
      有**时钟属性**（晚一天少一天），故早启动。
    ★ 时序：**必须在 `task_mainforce_state` 之后**（gate 依赖其 chip/flow5 快照）。
    幂等：`gate_snapshot_history.date` 主键；force 可覆盖重跑。
    口径：复用 `app.routers.scoring.gate_watch`（唯一事实源，防口径漂移）。
    """
    d = _batch_trading_day()
    from app.mainforce.gate_history import snapshot
    return snapshot(d.isoformat(), overwrite=_force_requested())


def task_entry_log():
    """买入入口（闸门 `ready==3`）**当日留痕**（2026-09-29，P1/P2 根因修复）。

    ★ 为什么：P2 归因实测发现 `coach_alerts` 里**买入/市场类建议无 `code`**
      ⇒「入场理由」的个股收益**永远无法评估**；而唯一买入入口
      `trader_brief._merged_buy_list` 此前**只实时展示、不留痕** ⇒ 一旦 regime 转好、
      `ready==3` 开始出现，**"买没买"将永久丢失**（时钟属性 ⇒ 越早留痕越好）。
      落库即自动进入：教练页「建议历史」执行回写（**零新增前端**）+ P2 归因 + T+5 回填。
    ★ 时序：**必须在 `gate_snapshot` 之后**（`_merged_buy_list` 读最新闸门快照）。
    ★ 纪律：**只落库、不推送**（《专业度缺口》P1：达标后才谈是否推送）；空清单不写占位。
    """
    from app.coach.audit import log_entry_candidates
    return log_entry_candidates(day=_batch_trading_day().isoformat())


def _batch_trading_day():
    """本轮日批**所属交易日**（date）—— 星期判定/交易日判定都必须以它为准。

    ★ 2026-09-19：跨午夜补跑的坑。日批语义是"处理**最近一个已完成交易日**"，但它可能
      因延迟（pack 卡住被 timeout 砍后重跑、人工补跑）**跨过午夜**才跑到后面的任务
      ⇒ 那时 `datetime.now().weekday()` 已变成次日：
        · `task_zz_finance`（周一任务）若在**周二 00:30** 跑到 ⇒ `weekday()!=0` ⇒ 跳过，
          而它**没有自愈机制**（对比 `task_weekly_report` 有 `_weekly_due()`）
          ⇒ **本周财报扩展彻底不跑**（L3 财报断层扫描的数据底座失联）。
      口径与 `rules.latest_completed_trading_day()` 同源（15:00 分界 + 跳周末/节假日）。
    """
    import app.flash.rules as _rules
    return datetime.strptime(_rules.latest_completed_trading_day(), "%Y-%m-%d").date()


def task_zz_daily():
    """zzshare 每日数据积累（涨停生态/情绪快照，2026-09-21 新增）。

    ★ 定位：**数据积累型**任务 —— 情绪趋势/连板分布/涨停题材归因这类数据
      「晚一天接入就永远少一天历史」，且每日落库本身就是 zzshare 选型原则
      要求的「30 天影子验证」载体。分析开发（情绪×战法交互回测 / 基本面
      PIT 体检）等 10 月体检收口后再排（见 zzshare 功能盘点 §7 路线图）。
    幂等：`zz_daily_snapshots` 表 date 主键，补跑安全；
    fail-open：单接口失败只记 `_error`，不阻断日批。
    ⚠️ 依赖 Actions secrets 配置 ZZSHARE_TOKEN（Render 已配；缺 token 会匿名
       调用 → 0 行/慢，快照里 `_error` 或空数据即此因）。
    """
    d = _batch_trading_day()
    from app.zzshare_daily import run_daily
    # force（日批 --force / Actions 的 force input）⇒ 覆盖重跑：
    #   唯一能纠正"部分接口失败时写入的不完整行"的通道（幂等默认会跳过）。
    return run_daily(d.isoformat(), overwrite=_force_requested())


def task_zz_finance():
    """zzshare 财报扩展周同步（原 Render 周一 04:30 循环，只读模式已停摆）。

    仅周一执行（其余交易日直接跳过，返回即不计失败）——季度数据周更保活，
    是 L3 财报断层扫描（contradictions/l3_scanner）的数据底座。
    """
    # ★ 2026-09-19：判「**本轮交易日**」的星期，不用 `now()` —— 跨午夜补跑时
    #   `now().weekday()` 已是次日 ⇒ 周任务被永久跳过且无自愈（详见 `_batch_trading_day()`）。
    d = _batch_trading_day()
    if d.weekday() != 0:
        return f"财报扩展: 周任务，本轮交易日 {d:%Y-%m-%d} 为周{d.weekday() + 1} 跳过"
    from app.zzshare_finance import sync_latest_finance
    from app.database import db
    rows = db.fetch(
        "SELECT DISTINCT code FROM stock_finance "
        "WHERE length(code) = 6 AND substr(code, 1, 1) IN ('0', '3', '6') "
        "ORDER BY code")
    stats = sync_latest_finance([r["code"] for r in (rows or [])])
    try:
        # L3 连续失血跟踪的数据底座：近 4 期全市场 OCF 历史
        from app.mainforce.l3_history import sync_ocf_history
        stats["ocf_hist"] = sync_ocf_history(4)
    except Exception as oe:
        print(f"[zzshare] OCF 历史同步失败（不影响主表）: {oe}")
    return f"财报扩展: {stats}"


def task_risk_calendar():
    """风险事件日历同步（限售解禁）—— C1 风险闸门的数据底座。

    ★ 与行情无关（解禁日期提前数月公开）⇒ 逻辑上**不受休市影响**；
      但当前日批在休市日整体不跑（见文件头关于"休市日该分 A/B 两类"的讨论）。
    ⚠️ `ratio`（解禁市值/流通市值）需要 `tencent._cache` 的 `float_cap`
      ⇒ 必须排在**行情刷新之后**（TASKS 的顺序已是"行情 → 数据底座 → 扫描 → 汇总"）。
    """
    from app.risk_events import sync_lift_calendar
    return f"风险日历: {sync_lift_calendar()}"


def task_sector_snapshot():
    """板块每日快照（板块动量序列，非交易日自动跳过）。

    ★ 2026-09-25：顺带落「行业成交额占比」（`sector_amount_daily`，供后续做"占比变化"）。
      ⚠️ 两者**数据源完全独立**（板块快照走东财接口；成交占比走腾讯内存行情 + 落库映射）
      ⇒ 必须**分别 try**：东财被封时板块快照会 skip，而成交占比照常落库
      （这正是它比板块快照更稳的原因，别让一个失败拖垮另一个）。
    ★★ 2026-09-30（P0 断档修复）：**并入 zzshare 板块快照**（`plate_daily_zz`）。
      事故：该表原先**只挂在 Render 的 `sector_snapshot_loop`（15:10-16:40）**上，
      循环一停摆就**静默断档 5 个交易日**（09-25 起；东财版照常写 ⇒ 无人发现），
      而前端「板块分化」用的正是它 ⇒ 用户看到的是 **09-24 的普跌画面**。
      ⇒ 处置与 `mainforce_state`(09-09) / `weekly_report`(09-11) / `zz_finance`(09-19)
        完全相同：**迁入日批**（日批是唯一有实际保障的执行通道）。
      ⚠️ 用 `_batch_trading_day()` **显式传日期**，不用 `latest_completed_trading_day()`：
         跨午夜补跑时后者会算成"上一交易日"，而日批语义是"**本轮**交易日"。
      ⚠️ zzshare 侧 **fail-open**（只记结果不抛）：源异常不能拖垮日批；
         真断档由同日批 `data_gap` 任务（**自愈 + 告警**）兜底。
    """
    from app.sector_industry import take_snapshot
    day = _batch_trading_day().isoformat()
    snap = take_snapshot()
    try:
        from app.sector_industry import save_amount_share
        amt = save_amount_share()
    except Exception as e:
        amt = f"失败（不影响板块快照）: {str(e)[:80]}"
        print(f"[sector] amount share save failed: {e}")
    try:
        from app.sector_zz import take_snapshot as take_snapshot_zz
        zz = take_snapshot_zz(day)
    except Exception as e:
        zz = f"失败: {str(e)[:80]}"
        print(f"[sector] zzshare snapshot failed: {e}")            # ASCII（铁律⑥）
    return f"板块快照: {snap} ｜ 成交占比: {amt} ｜ zzshare({day}): {zz}"


def task_data_gap():
    """数据底座断档自检 + 板块快照自愈（2026-09-30 P0）。

    ★ 为什么必须进日批：本次断档的根因是"**Render 循环停摆 ⇒ 数据静默缺日**"，
      而日批是**唯一有实际保障的执行通道**（同 `sector_snapshot` / `mainforce_state` /
      `zz_finance` 的处置）。更要紧的是：**检查本身也得挂在确定会跑的地方** ——
      挂在循环上的检查会跟着循环一起静默。
    ★ 顺序：排在**所有数据写入任务之后**（本处紧邻 `subfactor_ic`、在 LLM 类日报之前）
      —— 这样它看到的是本轮全部写入的最终状态，又不被日报/简报的慢与失败拖累。
    ★ 行为（`app.data_gaps`）：
      ① 先 `backfill_plate()` 自愈最近 5 个交易日板块缺口（幂等；无缺口时**零请求**）
      ② 再 `check_gaps()`：关键表"最新日期 vs 本轮应处理交易日"落后 >2 交易日 ⇒ 断档
      ③ 告警走 `push_markdown_batched(force=True)`（关键通知）+ 按日去重
         （`data_gap_alert_log`）⇒ 日批补跑不会重复推。
    ★ fail-open：本任务异常不让日批失败（返回值即摘要）；告警失败只打日志。
    """
    from app.data_gaps import run_gap_check
    return run_gap_check()


def task_calendar_coverage():
    """节假日表跨年自检（2026-12-20）—— 调度器 `calendar_coverage_loop` 的日批兜底。

    ★ 为什么日批也要挂：检查本身得挂在确定会跑的地方（同 `task_data_gap` 的理由）——
      Render 循环会跟着实例休眠 / 重启一起静默，日批是唯一有实际保障的执行通道。
    ★ 判定与推送都在 `app.flash.calendar_guard`（与调度器共用 `schedule_state` 去重键
      ⇒ 两条通道不会重复推）；表覆盖正常时**零 IO、零请求**。
    ★ 返回串带 WARN 表示"缺年份待处理"（日批摘要里显眼）；fail-open，异常不让日批失败。
    """
    try:
        from app.flash import calendar_guard
        r = calendar_guard.check()
        if r.get("ok"):
            return f"节假日表自检: ok（HOLIDAYS 到 {r.get('through')} 年）"
        return (f"节假日表自检: WARN 缺 {r.get('missing')} 年"
                f"（HOLIDAYS 只到 {r.get('through')} 年）pushed={r.get('pushed')} "
                f"skipped={r.get('skipped')} failed={r.get('failed')} "
                f"blocked={r.get('blocked')}")[:260]
    except Exception as e:
        return f"节假日表自检: WARN {str(e)[:70]}"


def _trading_day_lag(latest: str, want: str) -> int:
    """`latest` 落后 `want` 几个**交易日**（含边界差；空值视为严重落后）。

    ★ 2026-12-02：用于区分「单次限流」和「长期断档」——
      前者不该让整批日批红，后者必须报警。

    ⚠️ **交易日历可能没加载**（实测本地 `trading_calendar.status()` 是
      `loaded=False`，`trading_days_between` 返回 `[]`）⇒ 若只用日历会
      **全部返回 0**，等于报警永远不触发。必须带自然日兜底。
    """
    if not latest:
        return 99
    # ⚠️ `strip()` 不能少：`MAX(scan_date)` 若被格式化过可能带空格/时间后缀，
    #   直接切 `[:10]` 会得到 " 2026-11-3" ⇒ `fromisoformat` 抛错 ⇒ 兜底成 99。
    l, w = str(latest).strip()[:10], str(want).strip()[:10]
    if l >= w:
        return 0
    # ① 优先用交易日历（准确，能剔除周末/节假日）
    try:
        from app.trading_calendar import trading_days_between
        days = trading_days_between(l, w) or []
        if days:
            return max(0, len(days) - 1)      # 闭区间 ⇒ 差 = 个数 - 1
    except Exception:
        pass
    # ② 兜底：自然日差（A 股一周 5 个交易日 ⇒ 4 自然日 ≈ 2 交易日）
    try:
        from datetime import date
        gap = (date.fromisoformat(w) - date.fromisoformat(l)).days
        if gap <= 1:
            return 0          # 隔天（含跨日盘后）
        if gap <= 3:
            return 1          # 周末/gap 1 个交易日
        if gap <= 5:
            return 2          # 连续 2 个交易日没更新
        return 3              # 更久 ⇒ 一律按"严重"处理
    except Exception:
        return 99


def task_strategy_scan():
    """战法全量扫描（各战法信号 + 共振验证 + 持久度）。"""
    from app.flash.scheduler import scan_all_strategies
    stats = scan_all_strategies()

    # ★★ 2026-12-02（用户贴 CI 日志）：**WAF 冷却 ⇒ 跳过，不当故障**。
    #   实测链路：`probe = get_kline("000001")` 撞腾讯 501 ⇒ 全局冷却 120s ⇒
    #   10 个战法全部 `skipped_waf` ⇒ `scanned=0` ⇒ 原代码走「零落库」分支
    #   **抛 RuntimeError** ⇒ 整批日批失败（CI 红）。
    #   但根因是**外部限流**（可恢复），不是逻辑坏了 —— 两者的处置完全不同：
    #     · 限流     ⇒ 保留上次结果，等重跑（`_mark_batch_done` 不写，天然会重跑）
    #     · 逻辑故障 ⇒ 立即报警
    #   ⚠️ 不能因此静默：2026-09-19 的教训是「连续 4 个交易日零落库没人发现」。
    #   ⇒ 用 `_trading_day_lag` 兜底：**落后 ≥2 个交易日就升级为故障**。
    if stats.get("waf_blocked") or stats.get("skipped_waf"):
        from app.database import db
        import app.flash.rules as _rules
        row = db.fetch_one("SELECT MAX(scan_date) AS d FROM strategy_results")
        latest = str((row or {}).get("d") or "")
        want = _rules.latest_completed_trading_day()
        lag = _trading_day_lag(latest, want)
        if lag >= 2:
            raise RuntimeError(
                f"WAF 已连续跳过 {lag} 个交易日（strategy_results 停在 {latest}，"
                f"应为 {want}）⇒ 数据源持续限流，战法页长期用旧快照。"
                f"检查 UA/Referer（已改）、降频或换源。本轮统计: {stats}")
        return (f"⚠ 战法扫描因 WAF 冷却跳过（{stats}）—— 保留上次结果"
                f"（{latest or '无'}），本轮不落库，等待重跑")

    if stats.get("not_ready"):
        raise RuntimeError(f"当日K线未就绪: {stats.get('data_date')} < {stats.get('expect_date')}")
    # ★ 2026-09-19：**「零落库」不再算成功**。
    #   事故：2026-09-15~09-18 连续 **4 个交易日**，10 个战法全部被准入拦下
    #   （防御市，根因见 272ed31 的 scan 层豁免）⇒ `scanned=0 / failed=0` ⇒
    #   这里照样返回成功、`strategy_results` **一行未写**，而 `/strategies` 页
    #   一直显示 9-14 的旧快照（用户肉眼发现的，不是告警发现的）。
    #   ⇒ 只要**零落库**就显式失败（日批汇总 → 企微告警），把静默断档变成可见故障。
    if stats.get("scanned", 0) == 0:
        if stats.get("failed", 0) == 0:
            raise RuntimeError(
                f"战法扫描零落库（全部被准入跳过？）: {stats} —— "
                f"strategy_results 未更新，战法页会停留在旧快照")
        raise RuntimeError(f"战法扫描全部失败: {stats}")
    # ★ 即时对账（原实现只看返回值、不看库）：确认**当日结果真的写进去了**
    import app.flash.rules as _rules
    from app.database import db
    row = db.fetch_one("SELECT MAX(scan_date) AS d FROM strategy_results")
    latest = (row or {}).get("d")
    want = _rules.latest_completed_trading_day()
    if str(latest) != str(want):
        raise RuntimeError(
            f"战法扫描落库核对失败：strategy_results 最新 scan_date={latest}，"
            f"应为 {want} —— 扫描结果没有写进库")
    return f"战法扫描: {stats}"


def task_defect_replay():
    """回放推演 + 缺陷登记（★★ 2026-12-02 闭环第 1 步，用户立项）。

    只读历史信号（watch_signal_log）→ 用日K回放 → 差异达登记阈值才写
    defect_registry（幂等）。**失败静默**（register 内部全 try）——
    登记任务永远不该把日批打挂；样本随运行自动积累，重跑即扩样。
    """
    from app import replay
    r = replay.run_first_round()
    s = r.get("registry_summary") or {}
    n_open = int(s.get("open") or 0) + int(s.get("fixing") or 0)
    a = (r.get("opening_window") or {})
    return ("开盘窗口胜率 %s%% vs 盘中 %s%% · 涨停误报 %s/%s · 登记待修 %d 项"
            % (a.get("opening", {}).get("win_rate"),
               a.get("intraday", {}).get("win_rate"),
               (r.get("limit_identity") or {}).get("n_limit"),
               (r.get("limit_identity") or {}).get("n_total"), n_open))


def task_signal_backfill():
    """盯盘信号历史回灌（★ 2026-12-02：样本 32 条 → 万级）。

    **不排默认日批**：历史 K 线不变，重复跑只是幂等 upsert，白耗 60s + 触发 WAF。
    只在「想扩样 / 股池变了 / 想刷新窗口」时手动触发一次。
    """
    from app import signal_backfill as sb
    r = sb.run(days=120, sleep_sec=0.05)
    return (f"回灌: {r.get('rows')} 行 / {r.get('ok_codes')} 票 "
            f"/ {r.get('by_kind')}（失败 {r.get('failed')}）")


def task_premarket_validate():
    """检验盘前研判 score 的预测力（★ 2026-12-02，手动/定期重跑）。

    输出「对当日 IC / 对次日 IC」—— 次日 IC 决定了这个偏向该叫
    「开盘缺口方向」还是「趋势判断」。样本随 macro_history 增长自动扩样。
    """
    from app import premarket_validate as pv
    r = pv.run()
    if not r.get("ok"):
        return "检验失败: " + str(r.get("error"))[:80]
    sc = r.get("score") or {}
    nd = ((r.get("robustness") or {}).get("next_day") or {})
    return ("IC(当日)=%s 胜率差=%spt | IC(次日)=%s | %s"
            % (sc.get("ic"), sc.get("win_diff_pt"), nd.get("ic"), r.get("verdict")))


def task_contradiction_scan():
    """L2 行为背离扫描（指数vs宽度 / 板块vs资金流 / 北向vs指数）。"""
    from app.contradictions.scanner import scan_all
    from app.contradictions.store import save_contradictions
    # ★★ 2026-09-26：日期改用**本轮交易日**（原为 `store._today()` = 运行日）
    #   ⇒ 原先休市日/跨午夜会写出"键与内容不符"的记录（实测 09-25 休市仍留下 `date=09-25`
    #     的 2 条，而同一天 `ranking_history` 按交易日**不写** ⇒ 两表日期键对不上，
    #     连带通知判据失效）。口径详见 `_batch_trading_day()`。
    d = _batch_trading_day().isoformat()
    items = scan_all(date=d)
    saved = save_contradictions(d, items)
    # ★★ 2026-10-18（审计发现的真缺陷）：**验证闭环原本只挂在 Render 的
    #   `scheduler.contradiction_scan_loop`**，而该 loop 被 `_heavy(...)` 包裹
    #   ⇒ 生产 `RENDER_READ_ONLY=1` 下整条不跑；日批又只 scan+save
    #   ⇒ 实测 **09-16 之后 0 条被验证**，待验池堆到 75 条，而 `max_age_days=10`
    #     会让它们**永久失去资格**（`contradictions` 91 条里只有 8 条验证过）。
    #   ⇒ 验证必须挂在**真正每天运行的地方**（日批），与扫描同源同日。
    vinfo = ""
    try:
        from app.contradictions.validator import validate_yesterday
        vs = validate_yesterday()
        vinfo = (f"；验证 {vs.get('validated', 0)} 条"
                 f"（对 {vs.get('correct', 0)} / 错 {vs.get('wrong', 0)}"
                 f" / 平 {vs.get('flat', 0)}）"
                 f"，跳过：非方向性 {vs.get('skipped_non_directional', 0)}"
                 f" / 超龄作废 {vs.get('skipped_expired', 0)}")
    except Exception as e:
        # 验证失败不影响扫描（扫描是主产出），但必须显式留痕（原先连这层都没有）
        vinfo = f"；⚠ 验证失败（不影响扫描）: {e}"
        print(f"[daily-batch] 矛盾验证失败: {e}")
    return f"矛盾扫描: {len(items)} 条，保存 {saved}{vinfo}"


def task_score_snapshot():
    """评分 Top50 快照（ranking_history，供胜率回查/权重优化复用）。"""
    from app.routers.scoring import score_top
    from app.scoring.ranking_history import record_daily_ranking
    from app.tencent import _cache

    result = asyncio.run(score_top(limit=50))
    data = result.get("data") or []
    if not data:
        raise RuntimeError("score_top 返回空（行情缓存可能为空）")
    stocks_map = _cache.get("stocks", {})
    stocks = [{
        "code": r["code"], "name": r["name"],
        "total_score": r["total_score"], "signal": r["signal"],
        "rank": i + 1, "dimensions": r.get("dimensions") or {},
        "price": (stocks_map.get(r["code"]) or {}).get("price") or 0,
        # 主力行为标签（2026-09-09）：供吸筹/出货胜率验证（BucketStats）。
        # ★★ 2026-10-11 修（用户："score_snapshot 时序"）：原写的是
        #   `"mainforce_signal": ((r.get("mainforce") or {}).get("signal"))` —— 而落库函数
        #   `ranking_history.record_daily_ranking` 读的键是 **`mainforce`**
        #   （`mf = stock.get("mainforce")`，兼容 dict 与扁平串），**`mainforce_signal`
        #   这个键无人读** ⇒ 日批（9-11 起成为**线上唯一路径**）写出的 `mainforce_signal`
        #   列**恒为 NULL** ⇒ BucketStats 的吸筹/出货分桶长期无数据。
        #   （2026-09-13 修过"无标签覆盖"问题，但只补了 Render 循环 —— 而日批在该循环**之后**
        #    跑 ⇒ 线上仍是 NULL 版本；本次按同一口径传 `mainforce`（dict 原样，由落库函数
        #    自己取 signal），与 `scheduler.score_snapshot_loop` 完全一致。）
        "mainforce": r.get("mainforce"),
    } for i, r in enumerate(data)]
    # ★ 2026-10-11：显式传「本轮交易日」（同 `task_sector_snapshot` 的口径）
    #   —— 否则跨午夜补跑时落库函数会用自然日当键：周六 00:30 跑到 → 守卫判"非交易日"
    #   ⇒ 周五快照**直接丢失**；跑到周一 00:30 → 写成"键=周一、内容=周五"的错位行。
    n = record_daily_ranking(stocks, False, True,
                             date=_batch_trading_day().isoformat())
    return f"评分快照: {n} 条（Top {len(data)}）"


def task_sector_strength():
    """行业强度（板块联动筛选的数据底座；判据冻结于 `PLAN_SECTOR_LINKAGE.md` v1.0）。

    ★ 必须在 `rank_live` 之前（过滤版榜单要用它）、在 `backfill` 之后（价源）。
    ★ 只算一次、落 `sector_strength_daily`；榜单/接口只读表，不重算。
    """
    from app.sector_strength import compute, mode
    if mode() == "off":
        return "板块强度: mode=off，跳过"
    r = compute(day=_batch_trading_day().isoformat())
    if not r.get("ok"):
        raise RuntimeError(f"板块强度计算失败: {r.get('reason')}")
    return (f"板块强度: {r.get('rated_n')} 行业 / 强势 {r.get('strong_n')}"
            f"（{r.get('reason')}，上涨占比 {r.get('market_up_ratio')}%）")


def task_sector_linkage_snapshot():
    """过滤版 Top50 落**平行表** `ranking_history_sector`（原 `ranking_history` 一字不动）。

    ★ 依赖 `rank_live`（全量精算榜，约 1000 行 ⇒ 才能"排除后递补满员"）。
    ★ shadow/on 才写；强度表不可用 ⇒ 跳过（fail-open，不留空榜污染回查）。
    """
    from app.sector_strength import snapshot_from_live
    return snapshot_from_live(day=_batch_trading_day().isoformat())


def task_rank_live():
    """全量精算榜单（ranking_live）：后端 /batch/top 直接读，与前端本地榜同口径。

    ★ 2026-09-11（002452 案例）：后端原榜是「简化分筛候选池 → 只精算候选」，
      而简化分只看 动量+换手+PE —— 基本面/质量型股票（002452 简化 61.6/第352名、
      精算 69.8）永远进不了候选池，导致"本地榜有、后端榜没有"。
      这里在 Actions（4 核 + pack 预计算指标，零腾讯请求）做全量精算并落库：
        · 收盘后后端直接读这张表（零计算、口径一致）
        · 盘中后端把表内代码并入候选池（昨日上榜股今日必被重算，盲区消失）
    依赖：market_snapshot（行情/Top池）+ mainforce_state（资金面第 5 因子 flow5），
    故排在 mainforce_state 之后。
    """
    from app.scoring.live_ranking import compute_and_store
    # ★ 2026-09-15：300 → 1000。nb 市组合分排序需要更大池（覆盖基本面强但总分中游的票）
    return compute_and_store(limit=1000)


def task_backtest_preheat():
    """回测缓存预热（2026-10-18，egress 治理）。

    ★ 为什么迁进日批：该预热原挂在 Render 的 `_heavy` 组，而线上 `RENDER_READ_ONLY=1`
      ⇒ **从未真正跑过** ⇒ `backtest_cache` 长期陈旧（实测 09-22/09-23/10-11）⇒
      每次访问回测页都退化成"重算"（单策略要拉几百只票日线，pg_stat_statements 里
      该批读累计 748 次 / 1890 万行 ≈ 1.4GB）。
    ★ 放在这里 = 每天一次、可观测、可失败告警；配合 `get_strategy` 的刷新冷却
      （30 分钟 + 6 小时陈旧门槛）⇒ 用户访问不再触发重算。
    """
    from app.routers.backtest import preheat_all
    r = preheat_all()
    return "回测预热: " + ", ".join(f"{k}={v}" for k, v in r.items())


def task_pattern_launch_scan():
    """「缩量调整→放量启动」形态每日扫描（2026-10-15，用户需求）。

    ★ 定位纪律：**候选清单 + 观察追踪**，不构成买卖建议 —— 研究三关已证该形态
      「正边际但不赚钱」（T+10 净超额 +1.8pp，但胜率 43~45%、中位收益为负、T+5 全负）。
    ★ 依赖：backtest_prices 已回填（task_backfill 排最前）⇒ 本任务排其后即可。
    ★ 产出：`pattern_scan_daily`（当日扫描）+ `pattern_watch`（观察中票的后续变化回填）。
    ★ 参数可重设（pattern_config，PUT /api/pattern/config）⇒ 未来重设回测条件免改代码。
    """
    from app import pattern_launch as pl
    pl.ensure_tables()
    result = pl.scan_latest()
    if not result.get("available"):
        return f"缩量启动扫描: 数据未就绪（{result.get('note') or 'backtest_prices 空'}）"
    n = pl.persist_scan(result)
    w = pl.update_watch_returns()
    # ★★ 2026-11-05（用户："独立企微推送"）：命中后推**独立一条**消息。
    #   0 命中不推、每日最多一次 —— 见 `pattern_launch.push_scan` 的三条硬约束。
    _p = pl.push_scan(result, force=False)
    _pt = ("，已推企微" if _p.get("pushed")
           else (f"，未推（{_p.get('reason')}）" if _p.get("reason") else ""))
    # ★ 2026-12-22：同步当日形态候选到「个股盯盘 · 形态候选」tab（独立池，无到期，只手动移除）。
    #   依赖已在上面落库（pattern_scan_daily），零新增外呼；失败不影响扫描主结果。
    _sync_note = ""
    try:
        from app import watch_radar as wr
        _s = wr.sync_pattern(day=result["date"])
        _sync_note = (f" ｜ 盯盘池 {_s.get('stored', 0)} 只"
                      if _s.get("ok") else f" ｜ 盯盘池同步失败")
    except Exception as e:
        _sync_note = " ｜ 盯盘池同步失败(" + str(e)[:40] + ")"
    return (f"缩量启动扫描: 命中 {result['n']} 只（落库 {n}）｜ 观察回填 {w} 只 "
            f"｜ 数据日 {result['date']} ｜ 参数 {result.get('params_hash')}{_pt}{_sync_note}")


def task_shadow_rank():
    """影子榜（shadow_rank_daily）：生产 / 公告后衰减 两套 top50 落库（3 variant）。

    ★ 2026-09-17 新增并二版：灰度验证「财报公告后短窗口成长/质量因子反向 → 该衰减」。
      落 base（生产）、zero（公告后≤25天成长/质量×0，初版对照）、grad（梯度：0-5天
      剔除、6-20天权重×0.5，主版本）三套，两周后用 compare_shadow_rank.py 对比收益。
      本任务**不改生产主排序**。依赖 rank_live 先落库（读其精算五维分），故排在其后。
    """
    from shadow_decay_ranking import run
    return run(top=50, apply=True)


def task_mainline():
    """行业主线/共振分析（industry_mainline，原 Render 16:05 循环）。

    ★ 2026-09-09 迁移：Render 只读模式关闭了 mainline_loop（_heavy）→ 09-09 起断档。
    依赖 score_snapshot（Top50 快照）先落库，故排在其后。
    产出：主线榜（Top50 扎堆行业）+ 风格切换信号 + 企微日报。
    """
    from app.mainline import compute_mainline
    r = compute_mainline()
    if not r.get("ok"):
        raise RuntimeError(f"主线分析失败: {r.get('error')}")
    note = ""
    try:
        from app.mainline import push_mainline_report
        p = push_mainline_report()
        note = f"（企微 {p.get('mainlines', 0)} 条 / 切换 {p.get('switches', 0)}）"
    except Exception as e:
        note = f"（企微推送失败: {e}）"
    return f"主线分析: {r['industries']} 行业 / 未知 {r['unknown_stocks']} 只 {note}"


def task_lhb():
    """龙虎榜同步（日榜 + 池内个股席位明细）。

    ★★ 2026-11-04（用户问"哪里可优化"）：实测 **448 秒**，抓了 8 个交易日
      （`rows 593 / details 37`）。而日批每天跑一次 ⇒ 8 天窗口**绝大部分是重复劳动**，
      真正需要的只有"上次同步之后的新日期"。改成 2 天窗口：
        · 正常日：1~2 天增量，请求量降 ~75%；
        · 断档后：`backfill_days(10, 3)` 手动补（`--tasks lhb` 或临时改回）。
      ⚠️ 缩小窗口的前提是"日批每天真跑"。若连续停跑超过 2 天，中间那天会永久缺 ——
        `data_gap` 自检能发现（lhb 表有日期断档检查），但**不会自动补**。
        真发生就手动 `python -c "from app.mainforce.lhb import backfill_days; backfill_days(10,3)"`。
    """
    from app.mainforce.lhb import backfill_days
    return f"龙虎榜: {backfill_days(2, 2)}"


def task_intraday_path():
    """指数日内分时路径归档（P2-1，PLAN_RESERVE_SIGNALS §6.5）。

    ★ **时钟属性**：腾讯分时**只有当日** ⇒ 晚一天接入就永远少一天历史
      （见 `app/intraday_path.py` 文件头）。这是"午盘前跌>1% → 午后拉升"这类
      **日内命题的唯一数据底座** —— 日线看不到"早盘杀跌 → 午后收回"的 V 型，
      这正是 P1-1 结论里最缺的拼图。
    ★ 幂等：UNIQUE(date, code) + upsert（重跑只覆盖同日）；
      **窗口保护**：非收盘窗口/周末 `_auto_day()` 直接返回 None ⇒ 拒绝自动落库
      （防把"上一交易日序列"写到今天名下，`market_amount` 吃过这个亏）。
    ★ 不抛异常：5 个标的各自记账，单个失败不拖累其余（失败清单体现在返回串）。
    """
    from app.intraday_path import save_day
    r = save_day()
    if r.get("error"):
        return f"分时归档: 跳过（{r['error']}）"
    tail = f" 失败 {r['fail']}" if r.get("fail") else ""
    return f"分时归档: {r['date']} 成功 {r['ok']}/{r['codes']}{tail}"


def task_topic_rotation():
    """题材轮动当日落库（`topic_rotation`，2026-11-28）。

    ★ 为什么必须进日批：`/rotation` 页报"无数据（先跑 backfill 或等日批落库）"，
      但 `DEFAULT_ORDER` 里**原本根本没有这个任务** ⇒ 只能手跑 backfill，
      隔天又是空的。页面那句提示里的"等日批落库"此前是一句空话。
    ★ 成本：每天 3 档（n_days=1/5/20）× 100 条 ≈ 3 次请求、2 秒。
      幂等 upsert（主键含 date/plate_type/plate_code/n_days），重跑只覆盖同日。
    ★ 必须含 `n_days=1`：`verify()` 算次日收益全靠当日涨幅，只有 5 日累计无法还原。
    """
    from app.flash.rules import latest_completed_trading_day
    from app import topic_rotation as tr
    d = str(latest_completed_trading_day())[:10]
    # ★ 2026-11-29：页面 TYPES = 题材17 / 概念15 / 行业14，三档都要落
    #   （原实现只写 17 ⇒ 页面切到概念/行业永远"无数据"）。
    total, parts = 0, {}
    for pt in (17, 15, 14):
        r = tr.save(d, n_days_list=(1, 5, 20), plate_type=pt)
        parts[pt] = int(r.get("written") or 0) if r.get("ok") else 0
        total += parts[pt]
    if not total:
        return f"题材轮动: {d} 三档全部落库失败"
    return (f"题材轮动: {d} 写入 {total} 行 "
            f"（题材{parts[17]}/概念{parts[15]}/行业{parts[14]}）")


def task_watch_rotation():
    """候选池盯盘同步（★★ 2026-12-13，用户："高置信候选自动加入盯盘，切换 tab 查看"）。

    两件事：
      ① `sync_rotation`  —— 把当日**高置信**候选写进 `watch_rotation`（T+3 到期自动移出）
      ② `update_rotation_shadow` —— 补影子跟踪（信号日次日开盘价 + 到期收益）

    ★ 为什么不进模拟盘：高置信回测只有 **9 笔样本**（T+3 胜率 77.8%，
      95%CI 约 [45%, 94%]），不足以下自动交易结论。先攒前瞻样本。
    ★ 必须排在 `topic_rotation` **和 `stock_facts_wide` 之后** —— 候选依赖当日题材
      阶段（topic_rotation）+ 个股行情/phase（stock_facts_wide）；只排 topic_rotation
      之后会拿到昨天的 chg_pct/phase（12-14 实测 6 只错误候选，见 DEFAULT_ORDER 注释）。
    """
    from app.flash.rules import latest_completed_trading_day
    from app import watch_radar as wr
    d = str(latest_completed_trading_day())[:10]
    r = wr.sync_rotation(day=d)
    if not r.get("ok"):
        return f"候选池盯盘: WARN {str(r.get('error'))[:70]}"
    if r.get("note"):
        return f"候选池盯盘: {d} {r['note']}"
    sh = wr.update_rotation_shadow(day=d)
    # ★ 2026-12-13：统一选股台账的影子跟踪（各信源共用同一套口径）
    ps_msg = ""
    try:
        from app import pick_signals as ps
        s2 = ps.update_shadow(day=d)
        ps_msg = f" · 台账补价 {s2.get('filled', 0)} 只"
    except Exception as e:
        ps_msg = f" · 台账WARN {str(e)[:40]}"
    return (f"候选池盯盘: {d} 写入 {r.get('stored')} 只 "
            f"（到期 {r.get('expire_date')}）· 影子补价 {sh.get('filled', 0)} 只{ps_msg}")


def task_candidate_lab_shadow():
    """候选策略影子台账（P1，2026-12-20）—— 只观察，不进决策链。

    做四件事（只写自己的表 `candidate_lab_shadow`）：
      ① `record_day`：把当日 `strategy_results` 候选按 8 个策略各选一遍写入台账
         （**首次记录为准**：同日同策略已有行则不增不删；`is_forward` 区分前瞻/样例）；
      ② `backfill_missing`：自愈补录 —— 此前漏记的交易日 / 因事实宽表未就绪而缺的策略；
      ③ `update_shadow`：回填 pending 行的入场（T+1/T+2 开盘）/退出（5 日收盘）/收益；
      ④ `report`：按冻结判据（`FORWARD_START=2026-12-21` 起的前瞻样本）出统计 + 采集健康诊断。
    ★ 必须排在 `strategy_scan` + `stock_facts_wide` 之后：
      - `strategy_results` 是候选来源（strategy_scan 写）；
      - `stock_facts_wide` 是 score/flow 排序特征（事实宽表任务写）。
    ★ 失败不抛（观察器性质）：返回串里带 `WARN`，缺的交易日由 ② 在后续日批自动补上。
    """
    try:
        from app import candidate_lab_shadow as sh
        rec = sh.record_day()
        back = sh.backfill_missing()
        upd = sh.update_shadow()
        rep = sh.report()
        parts = []
        if not rec.get("ok"):
            tag = "WARN 记录失败" if rec.get("retryable") else "记录跳过"
            parts.append(f"{tag} {str(rec.get('error'))[:60]}")
        else:
            parts.append(f"{rec.get('date')} 记录 {rec.get('rows')} 行"
                         f"（{'前瞻' if rec.get('forward') else '样例'}）")
            if rec.get("facts_missing"):
                parts.append(f"WARN 事实宽表当日缺行，{len(rec['facts_missing'])} 个策略待补录")
            if rec.get("drift"):
                parts.append(f"提示 重算与首次记录不一致 {len(rec['drift'])} 个策略（以首次为准）")
        if back.get("days"):
            parts.append(f"补录 {len(back['days'])} 日/{back.get('recorded', 0)} 行")
        if back.get("failed"):
            parts.append(f"WARN 补录失败 {','.join(back['failed'][-3:])}")
        if not upd.get("ok"):
            parts.append(f"WARN 回填 {str(upd.get('error'))[:60]}")
        else:
            parts.append(f"回填 成交{upd.get('filled', 0)}/跳过{upd.get('skipped', 0)}"
                         f"/待定{upd.get('pending', 0)}")
        n_go = sum(1 for x in (rep.get("strategies") or []) if x.get("verdict") == "GO")
        hl = rep.get("health") or {}
        parts.append(f"前瞻行 {rep.get('n_rows', 0)}/{hl.get('forward_days', 0)} 日 · GO {n_go}")
        for w in (hl.get("warnings") or [])[:2]:
            parts.append(f"WARN {str(w.get('text'))[:90]}")
        return "候选策略影子: " + " · ".join(parts)
    except Exception as e:
        return f"候选策略影子: WARN {str(e)[:70]}"


def task_candidate_lab_paper():
    """候选策略纸面组合（P2，2026-12-20）—— 只观察，不进决策链。

    只交易 P1 判据 **GO** 的策略；信号只读 `candidate_lab_shadow` 的**前瞻行**
    （选股在信号日冻结，不重选不回溯）。每个策略独立 100 万虚拟账户；
    G1 同行业≤2 / G2 回撤≥5%熔断 / G3 连亏3笔冷却 / G4 日亏≥2%停开。
    ★ 必须排在 `candidate_lab_shadow` 之后（当日影子选股已写入才生成 pending）。
    ★ 当前 P1 样本未达标（GO=0）时直接跳过，不产生任何持仓。
    ★ P1 裁决读不到 ⇒ `step()` 不推进并返回 retryable（绝不把 GO 当非 GO）；这里如实报 WARN。
    ★ 某晚日批漏跑 ⇒ 下次推进先把错过的交易日按序补跑（只补已挂单入场 + 到期退出）。
    """
    try:
        from app import candidate_lab_paper as paper
        r = paper.step()
        if not r.get("ok"):
            return f"候选策略纸面: WARN {str(r.get('error'))[:70]}"
        if r.get("note"):
            return f"候选策略纸面: {r.get('note')}"
        parts = []
        for k, v in (r.get("strategies") or {}).items():
            if v.get("error"):
                parts.append(f"{k} ERR:{v['error'][:30]}")
                continue
            extra = ""
            if v.get("skipped"):
                extra = f"/跳{v.get('skipped')}"
            if v.get("frozen"):
                extra += "/冻结"
            if v.get("cooldown"):
                extra += "/冷却"
            parts.append(
                f"{k}[{v.get('verdict')}] 入{v.get('filled', 0)}/平{v.get('closed', 0)}"
                f"/新挂{v.get('new_pending', 0)}/持{v.get('open_positions', 0)}{extra}")
        rp = r.get("replayed_days") or []
        if rp:
            parts.append(f"补跑 {len(rp)} 个错过交易日({rp[0]}~{rp[-1]})")
        return (f"候选策略纸面: {r.get('day')} GO={','.join(r.get('go') or []) or '无'}"
                f" · " + "；".join(parts or ["无动作"]))[:260]
    except Exception as e:
        return f"候选策略纸面: WARN {str(e)[:70]}"


def task_jin10_map_shadow():
    """消息映射「主力净流入Top5」独立前瞻影子（2026-12-20 预登记）—— 只观察，不进决策链。

    预登记：docs/plans/PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md。只写 jin10_map_shadow /
    jin10_map_shadow_day 两张表 + sync_meta 的两个键（本任务名 / 终判键）。
      ① `record_day`：当日 09:10 的金十个股映射 → 可交易过滤 → 按 **D-1** 的 flow5_amt_yi 取前 5，
         D 开盘→D 收盘当场回填（双边 0.30%）；同时记录当日全买等权基准名单；
      ② `backfill_missing`：漏记的映射日 / 当晚 D-1 事实宽表缺日的 flow_top5 补记；
      ③ `update`：回填遗留 pending 行（外部行情兜底当晚失败）；
      ④ `report`：按预登记出阶段与结论（中期查看只许 KILL；终判即冻结采样）。
    ★ 必须排在 `backfill`（当日行情入库）之后；D-1 特征由前一晚的 stock_facts_wide 写入；
      映射由 scheduler 的 `jin10_stock_map_loop`（交易日 09:10）生成，不依赖本日批其它任务。
    ★ 失败不抛：返回串里带 WARN；外部行情兜底失败 ⇒ 行保持 pending，次日再试。
    """
    try:
        from app import jin10_map_shadow as sh
        rec = sh.record_day()
        back = sh.backfill_missing()
        upd = sh.update()
        rep = sh.report()
        parts = []
        if not rec.get("ok"):
            tag = "WARN 记录失败" if rec.get("retryable") else "记录跳过"
            parts.append(f"{tag} {str(rec.get('error'))[:70]}")
        elif rec.get("no_mapping"):
            parts.append(f"{rec.get('date')} 无消息映射（当日无信号）")
        elif rec.get("frozen"):
            parts.append(f"{rec.get('date')} 已记录（以首次为准）")
            if rec.get("drift"):
                parts.append(f"提示 重算与首次记录不一致 {len(rec['drift'])} 个策略（以首次为准）")
        else:
            parts.append(
                f"{rec.get('date')} 映射 {rec.get('n_mapped')}/可交易 {rec.get('n_valid')} · "
                f"flow_top5 {rec.get('n_picks')} 只 · 新增 {rec.get('rows')} 行"
                f"（成交{rec.get('filled', 0)}/跳过{rec.get('skipped', 0)}/待定{rec.get('pending', 0)}）")
            if rec.get("late_recorded"):
                parts.append("提示 补录（写入晚于信号日）")
        if back.get("days"):
            parts.append(f"补录 {len(back['days'])} 日")
        if back.get("facts_missing"):
            parts.append(f"WARN {len(back['facts_missing'])} 日 D-1 事实宽表缺行，flow_top5 待补记")
        if back.get("failed"):
            parts.append(f"WARN 补录失败 {','.join(back['failed'][-3:])}")
        if not upd.get("ok"):
            parts.append(f"WARN 回填 {str(upd.get('error'))[:60]}")
        elif upd.get("changed"):
            parts.append(f"回填 成交{upd.get('filled', 0)}/跳过{upd.get('skipped', 0)}")
        flow = next((x for x in (rep.get("strategies") or []) if x.get("key") == "flow_top5"), {})
        parts.append(f"前瞻 {rep.get('n_rows', 0)} 行/{rep.get('sample_days', 0)} 日 · "
                     f"flow_top5 {flow.get('n', 0)} 笔 胜率{flow.get('win_rate')}% "
                     f"均{flow.get('avg_ret')}% · {rep.get('stage')}/{rep.get('conclusion')}")
        for w in ((rep.get("health") or {}).get("warnings") or [])[:2]:
            parts.append(f"WARN {str(w.get('text'))[:90]}")
        return "消息映射影子: " + " · ".join(parts)
    except Exception as e:
        return f"消息映射影子: WARN {str(e)[:70]}"


def task_earnings_pressure():
    """盈利承压监测（P2-2，PLAN_RESERVE_SIGNALS §6.6）—— 周度出摘要 + 企微推送。

    ★ 定位：**监测清单，不是信号**。只输出「毛利率同比下滑 + 业绩恶化」的清单与行业分布，
      不改评分/不排序/不进闸门（升级为信号须走预登记 + 预测力检验）。
      清单本身由 **`GET /api/macro/earnings-pressure`** 对外提供（随时可查，无需落库）。

    ★ 触发条件（**复用 `task_weekly_report` 同一套判据，不自己发明第二套**）：
      ① **本轮交易日 = 本周期最后一个交易日**（`_week_last_trading_day`）——
         兼容"长假前最后一个交易日不是周五"，且用 `_batch_trading_day()` 而非
         `datetime.now()` ⇒ **跨午夜补跑不误判**（这两条都是 2026-09-19 修过的坑）；
      ② 被 `--tasks earnings_pressure` 点名（人工补跑）。
      ⚠️ 刻意**不做"漏跑自愈"**：本模块数据是**季度**财报（报告期 4 个月才变一次），
         漏一周无实际损失；而自愈要读 report_store —— 见下一条，得不偿失。

    ★★ **为什么不写 report_store（重要，别改回去）**：`_weekly_due()` 的自愈判据是
      `report_store.list_reports(limit=1)`，即「**最新一份报告（不看 tag）**的日期」。
      本任务若落一份新报告，就会把"最新报告日期"顶成当天 ⇒ 让 `weekly_report` 的
      **漏跑自愈失效**（那正是 2026-09-19 修过的"整周漏报"）。⇒ 本任务**只推企微、不落库**。

    ★ 成本：`stock_finance` 窄列 ~1.9 万行（≈1MB）+ 行业映射 ~5900 行，进程内 6h 缓存 ⇒
      一周一次真读（且本任务本来就只在周度窗口跑）。
    """
    d = _batch_trading_day()
    if (d != _week_last_trading_day(d)
            and not _explicitly_requested("earnings_pressure")):
        return (f"盈利承压: 本轮交易日 {d:%Y-%m-%d} 非本周期最后交易日，跳过"
                f"（周度例行 / --tasks earnings_pressure 可强制）")
    from app.earnings_pressure import markdown, scan
    data = scan(limit=40, refresh=True)
    md = markdown(limit=40)
    lvl = (data.get("macro") or {}).get("level")
    head = (f"盈利承压: 报告期 {data.get('as_of')} 承压 {data.get('n_pressed')} 只"
            f"（扫描 {data.get('n_scanned')}，宏观 {lvl}）")
    if lvl != "high":
        return head + "，宏观未达高压 ⇒ 只出日志、不推企微"
    try:
        from app.flash import wechat
        if not wechat.WECHAT_WEBHOOK:
            return head + "（无 webhook，未推）"
        wechat.push_markdown_batched("⚠️ 盈利承压监测（高油+高利率）", md, force=False)
        return head + "，已推企微"
    except Exception as e:
        return head + f"，推送失败: {str(e)[:60]}"


def task_data_hygiene():
    """日期键卫生兜底闸（2026-10-11；用户："数据卫生"）。

    ★ 背景（"日期键两派"）：若干写入路径用**运行日**当键，而语义应是**交易日** ⇒ 日批/循环在
      周末·假日跑就写出「键 = 假日、正文 = 上一交易日」的**错位重复行**。2026-10-08 首次发现，
      10-11 系统盘点：**7 张分析表共 36 个假日键**（其中 `sector_daily` 单键就 996 行，
      `macro_daily_history` 48 行、`trader_briefs`/`contradiction_reports` 各 8~10 个键），
      且**根因仍在产**（10-10/10-11 周末还在写）。
    ★ 为什么用"兜底闸"而不是把 20+ 处守卫逐个改：`flash/scheduler.py` 里
      **20 多处用 `now.weekday() < 5`**（只看星期、不认 A 股节假日 —— 中秋 09-25 是周五却是
      休市日就是反例），逐个改风险大且必漏；本项目对这类"写入侧容易被绕过"的问题，
      既定范式是**兜底闸自愈**（同 `data_gap` 自愈板块缺口、`retention` 兜底清理）。
      已单独修掉最明确的 3 处（矛盾扫描/矛盾报告/午间雷达，见各自 docstring）。
    ★ 安全边界（`scripts/cleanup_holiday_keys.py` 内置，**别在这里放宽**）：
      · **只删「上一交易日键已存在」的重复行**（内容必有另一份）；
      · 孤儿行（可能是那天唯一记录）**只报告、不删**；
      · 运营计数表（`llm_usage_daily` / `llm_usage_by_provider` / `push_log`）按**自然日**
        统计**属设计** ⇒ 脚本显式跳过（删了反而错）。
    ★ 时序：纯清理 + 只读判定，排 `data_gap` 之后（看得到本轮全部写入的结果）。
    """
    import subprocess
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "cleanup_holiday_keys.py")
    try:
        r = subprocess.run([sys.executable, script, "--apply"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=600)
    except Exception as e:
        return f"日期键卫生: 执行失败 {str(e)[:80]}"
    out = r.stdout or ""
    tail = [l for l in out.splitlines() if l.startswith("汇总")]
    return "日期键卫生: " + (tail[0] if tail else f"（无汇总输出 rc={r.returncode}）")


def task_contradiction_report():
    """矛盾 LLM 报告（依赖上面的扫描结果）。"""
    from app.contradictions.report import run_report
    return f"矛盾报告: {run_report()}"


def task_daily_report():
    """A 股大盘日报（依赖上面的扫描结果，必须最后跑）。"""
    from app.daily_report import run_daily_report
    # ★★ 2026-09-26：传**本轮交易日**（原来不传 ⇒ 函数内部 `_today()` 用运行日）
    #   ⇒ 修掉"跨午夜/休市日写出次日键的日报"（实测 09-25 休市那次写成 09-26）。
    #   口径详见 `_batch_trading_day()`。
    res = run_daily_report(date=_batch_trading_day().isoformat())
    if not res or not res.get("date"):
        raise RuntimeError("日报生成异常（返回空）")
    return f"日报已生成: {res['date']} len={res.get('len')}"


def task_news_snapshot():
    """消息分每日快照（news_history 表，消息面因子回测的数据积累）。

    ★ 2026-09-11 迁入：原为 Render 19:20 循环（scheduler.news_history_loop），
      RENDER_READ_ONLY=1 后落在 _heavy() 里被关闭 → 表停在 09-08（落后 3 天，
      前端「消息分快照」卡片直接暴露）。日批侧依赖当日 ranking_history 的
      Top50（score_snapshot 产出）+ user_portfolio，故必须排在 score_snapshot 之后。
      零数据库重读：池子只有「持仓 + Top50」约 50-80 只，逐只拉东财搜索接口。
    """
    from app.flash.scheduler import take_news_snapshot_once
    n = take_news_snapshot_once()
    if not n:
        raise RuntimeError("消息分快照写入 0 条（ranking_history 当日为空？）")
    return f"消息分快照: {n} 只"


def _explicitly_requested(task: str) -> bool:
    """本任务是否被 --tasks 点名（点名 = 人工补跑，绕过时间窗守卫）。

    ★ 2026-09-11：日批只在工作日跑（周末无触发源），若周五因故没跑成，
      下周一日批必须能自动补——见 _weekly_due()；而人工 `--tasks weekly_report`
      任何时候都该照跑。
    """
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--tasks" and i + 1 < len(args):
            return task in [t.strip() for t in args[i + 1].split(",")]
        if a.startswith("--tasks="):
            return task in [t.strip() for t in a.split("=", 1)[1].split(",")]
    return False


def _week_last_trading_day(any_day):
    """`any_day` 所在 ISO 周的**最后一个交易日**（通常是周五；节前周可能是周四等）。

    ★ 2026-09-19：不再用 `weekday() == 4` 判"周五" —— 长假前最后一个交易日往往不是
      周五（如 2026 国庆前是 9-30 周三 / 中秋周是 9-24 周四），只看周五会漏掉那一周。
    """
    from datetime import timedelta
    import app.flash.rules as _rules
    d = any_day + timedelta(days=6 - any_day.weekday())     # 该周周日
    for _ in range(7):
        if _rules.is_trading_day(datetime(d.year, d.month, d.day)):
            return d
        d -= timedelta(days=1)
    return None                                             # 整周无交易日（长假）


def _weekly_due() -> bool:
    """**上一个已结束的周**缺少「覆盖到其最后交易日」的报告 → 需要补（漏跑自愈）。

    ★ 2026-09-19 修正（原实现有两处语义错位）：
      原判据 =「最近周报**生成日**所在的 ISO 周 != **本周**」，但：
        ① **生成日 ≠ 覆盖的数据周** —— 9-14(周一) 生成的那份覆盖的是**上一周**
           （数据截至 9-11），它是"第 37 周的周报、生成在第 38 周" ⇒ 旧判据把它当成
           "本周已有" ⇒ **第 38 周（9-15~9-18）永久缺报**（9-19 才发现）；
        ② 拿**本周**比 ⇒ 周中恒为"本周还没生成" ⇒ 让**周一生成**成为常态 ⇒ 又回到 ①。
      新判据：看**上一个完整周** —— 最近周报的日期是否 ≥ 该周的最后交易日。
      （既补得上"周五漏跑、下一工作日补"，也不会让周中误生成。）
    """
    try:
        from app.backtest import report_store
        rows = report_store.list_reports(limit=1)
    except Exception:
        return True
    if not rows:
        return True
    try:
        last = datetime.strptime((rows[0].get("mtime") or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return True
    from datetime import timedelta
    prev_last = _week_last_trading_day(_batch_trading_day() - timedelta(days=7))
    if prev_last is None:
        return False
    return last < prev_last


def task_weekly_report():
    """周度回测报告（报告落库 + 企微推送摘要）。

    ★ 2026-09-11 迁入：原为 Render 周五 16:00/周六的循环（scheduler.backtest_report_loop），
      只读模式后同样被关闭 → 前端「回测中心」最新报告停在 09-05。
      另外 Render 免费实例文件系统是临时的（每次部署/重启清空），报告只写文件
      必丢 → save_report 现在同时落库 backtest_reports，前端从库里读。
      报告生成只读数据包（DATA_SOURCE=pack），不产生 Supabase 流量。

    触发条件（任一成立即生成，否则跳过）：
      1) 周五（原设计的常规窗口）
      2) 本周尚无报告（漏跑自愈——周末没有日批，周五失败只能靠下一个工作日补）
      3) 被 --tasks 明确点名（人工补跑）
    """
    import datetime as _dt
    bj = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8)))
    # ★ 2026-09-19：常规窗口从「今天是周五」改为「**本轮交易日是本周期最后一个交易日**」：
    #   · 修跨午夜补跑：9-18(周五) 23:18 启动的日批跑到这里已跨到 9-19(周六) ⇒
    #     旧判据 `weekday() != 4` 成立，叠加 `_weekly_due()` 的语义错位 ⇒ **整周漏报**
    #     （实测第 38 周缺失）。改用「本轮交易日」后，跨午夜时它仍是 9-18 ⇒ 正常生成。
    #   · 兼容节前：长假前最后一个交易日往往不是周五（中秋周 9-24 周四、国庆前 9-30 周三）。
    d = _batch_trading_day()
    if (d != _week_last_trading_day(d) and not _weekly_due()
            and not _explicitly_requested("weekly_report")):
        return (f"周度回测报告: 本周已生成，本轮交易日 {d:%Y-%m-%d} 为周{d.weekday() + 1} 跳过"
                f"（本周期最后交易日例行 / 上周缺报自愈 / --tasks weekly_report 可强制）")
    from app.backtest.run import generate_report, save_report, generate_summary
    content = generate_report("all")
    path = save_report(content, tag="weekly")
    summary = ""
    try:
        summary = generate_summary()
    except Exception as e:
        print(f"  摘要生成失败（不影响报告）: {e}")
    if summary:
        try:
            from app.flash.wechat import push_markdown_batched
            push_markdown_batched("📊 周度回测报告", summary)
        except Exception as e:
            print(f"  企微推送失败（不影响报告）: {e}")
    return f"周度回测报告: {os.path.basename(path)}（{len(content)} 字，已落库+推送）"


def _monthly_due(tag: str, batch_day) -> bool:
    """**本轮交易日所在月份**尚无该 `tag` 的报告 → 需要跑（漏跑自愈）。

    ★ 2026-09-20：与 `_weekly_due()` 同思路，但**必须读库** —— 日批跑在 Actions，
      工作区每次全新（checkout），文件级判据恒为"没有报告" ⇒ 会天天跑。
      `report_store.list_reports` 返回库中报告（含 created_at），前端「回测中心」同源。
    """
    try:
        from app.backtest import report_store
        rows = report_store.list_reports(limit=120)
    except Exception as e:
        print(f"  [月度判据] 报告清单读取失败（保守按『需要跑』处理）: {e}")
        return True
    mine = [r for r in (rows or []) if (r.get("tag") or "") == tag]
    if not mine:
        return True
    try:
        last = datetime.strptime((mine[0].get("mtime") or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return True
    return (last.year, last.month) != (batch_day.year, batch_day.month)


def _push_ic_summary(res) -> str:
    """把体检摘要推企微，返回**状态文案**（开关关掉/推送失败都如实写出，不静默）。

    ★ 分级（2026-09-20）：**有告警 ⇒ `force=True`** —— 倒U背书失效、因子方向翻转
      属**关键通知**（`push_markdown_batched` 的 force 语义即"不受业务推送开关限制"），
      必须送达；**无告警 ⇒ 普通推送**，尊重 `WECHAT_BUSINESS_ALERTS`（默认关，
      否则月报会打扰）。且普通推送被开关拦掉时返回值**明确写出原因** ——
      不能出现"以为挂了推送、其实静默没发"（今天 env_check 的同类教训）。
    """
    from subfactor_ic_backtest import summary_markdown
    alerts = res.get("alerts") or []
    try:
        from app.flash import wechat
        if not wechat.WECHAT_WEBHOOK:
            return "未推送（未配置 WECHAT_WEBHOOK）"
        title = "⚠️ 因子体检告警" if alerts else "📊 因子体检（月度）"
        if alerts:
            wechat.push_markdown_batched(title, summary_markdown(res), force=True)
            return "已推送企微（force：关键告警）"
        if not wechat.BUSINESS_ALERTS_ENABLED:
            return "未推送（业务推送开关已关 WECHAT_BUSINESS_ALERTS≠1）"
        wechat.push_markdown_batched(title, summary_markdown(res))
        return "已推送企微"
    except Exception as e:
        print(f"  [警告] 因子体检企微推送失败: {e}")
        return f"推送失败（不影响体检）: {str(e)[:80]}"


def _is_month_end_trading_day(d) -> bool:
    """d 是否为当月**最后一个交易日**（逐日查 is_trading_day，HOLIDAYS 感知）。

    ★ 2026-10-25（A1 闸门错配修复）：月度复核若随**首个**日批交易日跑，则月中到点的
      预登记样本永远赶不上当月报告（实证：10 月报告生成于 10-08，score_edge_check
      10-11 才注册、T+20 于 10-23 到点 ⇒ A1 到点无人跑，被幂等闸门挤到下个月）。
      ⇒ 挪到**月末**跑：报告覆盖当月全部到期样本；跨月漏跑仍由 _monthly_due 自愈。
    """
    import datetime as _dt
    from app.flash.rules import is_trading_day
    if not is_trading_day(d):
        return False
    nxt = d + _dt.timedelta(days=1)
    while nxt.month == d.month:
        if is_trading_day(nxt):
            return False
        nxt += _dt.timedelta(days=1)
    return True


def task_verify_monthly():
    """预登记验证脚本的**月度自动复核**（2026-09-30）。

    ★★ 2026-10-25（A1 闸门错配修复）：只在**当月最后一个交易日**执行
      （其余交易日返回跳过文案）——月初跑 + 月中样本到点 = 结论系统性晚一个月
      （实证见 `_is_month_end_trading_day` 注释）。`--tasks verify_monthly`
      点名时绕过该时点门（人工补跑不受限）。

    ★ 为什么必须做（本轮查出来的真缺口）：三个**预登记**验证脚本 ——
      `scripts/gate_ready_backtest.py`（闸门 ready==3 联合期望值）、
      `scripts/sector_momentum_edge_check.py`（板块动量延续性）、
      `scripts/event_live_review.py`（E2 实盘复核）—— 全项目**没有任何调用方**
      ⇒ 只能人工想起来跑。而它们的结论**只取决于样本**（"样本是时钟，开发加速不了"）
      ⇒ **样本够了却没人跑 = 白等**。接进日批即到点自动出结论 + 自动推送。
    ★ 幂等：由 `app.edge_verify` 把结果落 `report_store`（tag=`verify_monthly`，
      名字带月份）⇒ 复用 `_monthly_due()` 判"本月是否已复核"（且跨月漏跑会自愈）。
    ★ 推送分级：有结论（含运行异常）⇒ `force=True` 推企微；全 INSUFFICIENT ⇒
      **只落库不推**（月月推"还没样本"是噪音，同 `data_gap` 的口径）。
    ★ 时序：纯只读分析（三个脚本都不改生产表）⇒ 位置不敏感；与 `subfactor_ic`
      同放"周期性复核"区。
    """

    # ★★ 时点门（2026-10-25）：只在当月最后交易日执行（强制点名除外）
    if not _force_requested():
        _bd = _batch_trading_day()
        if not _is_month_end_trading_day(_bd):
            return ("verify_monthly: 非当月最后交易日（%s），跳过——月末统一复核"
                    % _bd.isoformat())
    d = _batch_trading_day()
    if not _monthly_due("verify_monthly", d) and not _explicitly_requested("verify_monthly"):
        return (f"预登记复核: 本轮交易日 {d:%Y-%m-%d} 所在月份已复核，跳过"
                f"（每月例行 / --tasks verify_monthly 可强制）")
    from app.edge_verify import run_monthly
    return run_monthly()


def task_subfactor_ic():
    """子指标因子体检（**每月一次**）：逐子项 IC + 滚动复核上轮结论 + 落库。

    ★ 2026-09-20 落地（见 `评分系统体检_子指标IC与优化建议_20260920.md` §建议5）：
      09-20 首次体检发现「技术面 8/8 子项 5-10 日负 IC」（A 股短窗截面反转），
      并把「周报买入信号 5 日胜率 41.5%」的长期困惑**定位到子项级** ⇒
      结论必须**周期化复核**，否则会随样本期漂移而无人察觉（这正是白名单
      `_half_life_alert` 当初要解决的问题：全历史 replay 被旧战绩撑住）。
      机制与半衰期告警同构：定期算 + 结构化告警 + 落库留痕。

    触发条件（任一成立，否则跳过）：
      1) 本轮交易日所属**月份**尚无体检报告（常规窗口 = 每月首个交易日）
      2) `--tasks subfactor_ic` 明确点名（人工补跑 / 强制）
    数据：全程本地或数据包（`research_cache` + pack，零 Supabase 回源）。
    ★ 2026-09-21 默认 step 5→1（截面 10→~50 个，密度敏感性检验结论，见体检报告
      §6.2）⇒ 耗时约 10~15 分钟（原 3 分钟）—— 月度任务，可接受。
    """
    d = _batch_trading_day()
    if not _monthly_due("subfactor_ic", d) and not _explicitly_requested("subfactor_ic"):
        return (f"因子体检: 本轮交易日 {d:%Y-%m-%d} 所在月份已体检，跳过"
                f"（每月例行 / --tasks subfactor_ic 可强制）")
    from subfactor_ic_backtest import run as run_ic
    res = run_ic()
    if res.get("skipped"):
        return f"因子体检: 跳过（{res.get('reason')}）"
    alerts = res.get("alerts") or []
    for a in alerts:
        print(f"  [警告] 因子体检 {a}")
    push_note = _push_ic_summary(res)
    rev = res.get("review") or {}
    return (f"因子体检: {res['sections']} 截面 {res.get('section_first')}~"
            f"{res.get('section_last')}｜{len(res.get('verdicts') or {})} 子项"
            f"（负 IC {rev.get('neg')} 项/{rev.get('verdict')}；"
            f"告警 {len(alerts)} 条；{res.get('report_name')}；{push_note}）")


def _force_requested() -> bool:
    """命令行是否带 --force（语义=忽略"当日已完成"标记、强制重跑）。"""
    return "--force" in sys.argv[1:]


def task_trader_brief():
    """交易员决策简报（盘后）+ 企微推送。

    ★ 2026-09-12 迁入日批：此前简报只有「打开前端 /report 页才生成」
      （`GET /api/system/trader-brief` 按需触发），计划里承诺的「盘后 19:35 推送」
      一直缺 → 这是 PLAN_TRADER_WORKFLOW Phase 1 的收尾项。
      日批由后端包完成接棒、19:xx 开跑，正好在盘后窗口，故固定生成 postmarket。
      依赖：market_regime / contradictions / ranking_history(Top10) / mainline /
            strategy_results / user_portfolio，全部是前面任务写好的 → 排在最后。

    ★★ 2026-09-25（用户批准修 P0）—— 改用「**本轮交易日**」而非「此刻」：
      原写法 `if not is_trading_day(beijing_now()): return 跳过` 与已修的
      `task_zz_finance` 同型 ⇒ **日批跨午夜补跑（周六 00:30 才跑到这个任务）时一律跳过，
      且无自愈 ⇒ 周五盘后简报永远补不出来**，只能人工补。
      修法两处**必须同时改**（缺一即错）：
        ① 判据换成 `_batch_trading_day()`（= 最近一个已完成交易日），并把它**传给**
           `generate_trader_brief(date=...)` —— 否则简报会以"今天（周六）"为键落库，
           写出一条没有数据支撑的错日期记录（下面原注释担心的正是这个，
           但解法不是"跳过"，而是"**把正确日期传进去**"）。
        ② **命中已有简报时不再推送** —— `push_markdown_batched` **没有去重**
           （只往 signal_bus 记录，不做拦截）⇒ 原实现在重跑时会把同一条**再推一遍**。
           改①之后**休市日也会跑**（cron-job.org 是周一~周五按星期触发，不看节假日，
           而 `_batch_trading_day()` 会返回上一交易日）⇒ 若不加这条，
           **每个休市日都会把上一交易日的简报重推一次** ⇒ 刷屏。
           ★ 教训：**一处放行必须同步一处收口**。

    三条纪律（更新）：
      · **按本轮交易日判断**：由 `_batch_trading_day()` 决定处理哪个交易日（见上）
      · **幂等且不重复推送**：命中已有简报 ⇒ 不烧 LLM、**也不重推**（重生成/重推加 `--force`）
      · **推送失败不影响主流程**：正文已落库，前端 /report 照常可见
    """
    d = _batch_trading_day()
    from app.trader_brief import generate_trader_brief, mark_pushed
    force = _force_requested()
    res = generate_trader_brief(phase="postmarket", force=force, date=d.isoformat())

    # ★★ 2026-10-23：数据未就绪必须**显式失败**，不能静默"命中"。
    #   实测事故：用户在日批跑到 score_snapshot 之前打开页面 ⇒ 按需生成出
    #   "日期=今日、候选=昨日"的早产简报 ⇒ 日批 cached（1s）⇒ 这天既没有官方简报、也没推送。
    if res.get("premature"):
        raise RuntimeError(f"简报数据未就绪：{res.get('reason')}")

    md = res.get("markdown") or ""
    if not md:
        raise RuntimeError("交易员简报生成异常（正文为空）")

    cached = bool(res.get("cached"))
    head = "交易员简报:"
    if cached:
        # 命中已有：已推送过 ⇒ 收口；从未推送（页面按需生成）⇒ **补推**
        try:
            from app.database import db
            row = db.fetch_one("SELECT pushed_at FROM trader_briefs "
                               "WHERE date=%s AND phase=%s",
                               (res.get("date"), "postmarket"))
            if row and row.get("pushed_at"):
                return (f"交易员简报: {res.get('date')} postmarket 命中已有且已推送"
                        f"（{row['pushed_at']}；重生成请加 --force）")
        except Exception:
            pass
        head = "交易员简报: 补推"

    push_note = "未推送"
    try:
        from app.flash import wechat
        if not wechat.WECHAT_WEBHOOK:
            push_note = "未推送（未配置 WECHAT_WEBHOOK）"
        elif not wechat.BUSINESS_ALERTS_ENABLED:
            push_note = "未推送（业务推送开关已关）"
        else:
            wechat.push_markdown_batched("🧭 交易员决策简报（盘后）", md)
            push_note = "已推送企微"
            mark_pushed(res.get("date") or d.isoformat(), "postmarket")
    except Exception as e:
        push_note = f"推送失败（不影响简报）: {str(e)[:80]}"
        print(f"  企微推送失败（不影响简报）: {e}")
    flag = f"降级({res['degraded']})" if res.get("degraded") else "正常"
    return (f"{head} {res.get('date')} postmarket {len(md)} 字"
            f"（LLM {flag}；{push_note}）")


def task_retention():
    """数据库保留期清理（Supabase 500MB 上限治理）—— 2026-09-24 新增。

    ★ 必须排在**所有写入任务之后**：清理不该与写入竞争，更不该删掉刚写进去的数据。
    ★ 只清理「已逐一核实读取点只读最新」的表（清单与依据见 `app/db_retention.py` 文件头）
      ⇒ **零功能影响**；默认保留 **14 天**，而当前数据仅 7~11 天 ⇒ **首轮不删任何东西**。
      天数用环境变量 `RETENTION_DAYS` 覆盖。
    ⚠️ 别为了"看起来省"把天数设大：保留期是「**先涨到上限再平**」——`mainforce_state`
      现在 11 天/7.5MB，设 90 天反而会先涨到 ~61MB（涨 8 倍）。
    ⚠️ 安全阀：无论怎么设，至少保留最近 3 个不同日期（防日批连挂时把表删空）。
    """
    from app import db_retention
    rows = db_retention.cleanup()
    return "保留期清理: " + db_retention.summarize(rows)


def task_egress_report():
    """每日数据库流量（egress）归因快照 —— 2026-10-25 新增。

    ★ 起因：Supabase 只给"今天 500MB、数据库占 81%"这种总量，`pg_stat_statements`
      却是**累计值** ⇒ 事后无法回答"昨天哪条 SQL 最贵"（10-25 那次只能靠推断）。
    ★ 做法：每天存一份原始计数器（语句 Top300 + 全表读放大），第二天 diff。
      只读 `pg_stat_*` 视图、写两张小表（100~300 行），**不碰任何业务表**；
      失败一律降级（不影响日批）。
    ★ 排最后（retention 之后）：纯观测，不与写入/清理竞争。
    """
    from app import egress_monitor
    r = egress_monitor.snapshot()
    return f"egress 快照: {r['day']}｜语句 {r['stmts']} 条 / 表 {r['tables']} 张"


def task_etf_share_watch():
    """宽基 ETF 份额异动（★ 2026-10-19，国家队行为的 T+1 证据）。

    ★ 纯观察器：结果只喂 `policy_bottom_watch` 第①条（连续 2 日 ⇒ **自动打勾**，
      人工可覆盖），不改分数/不进闸门/不碰模拟盘。
    ★ 数据源：**上交所官方** 份额披露（可查历史、一次 924 只），**不碰东财**。
      深市 159915 暂不纳入（深交所该报表固定 10 条/页 = 76 页/日，成本过高）。
    ★ 失败**不抛**：返回 WARN，清单侧显示"份额异动：检查不可用"（缺失 ≠ 没有异动）。
    ★ 必须排在 `policy_bottom_watch` **之前**（清单要读当天结果）。
    """
    from app import etf_share_watch as esw
    day = _batch_trading_day().isoformat()
    # ★ 2026-10-23：先补最近 5 个交易日的缺口（SSE 是 T+1，漏一天就永久缺行）
    try:
        bf = esw.backfill(5, end=day)
    except Exception as e:
        bf = {"filled": [], "error": str(e)[:60]}
    r = esw.scan_and_store(day, push=True)
    if not r.get("ok"):
        return (f"ETF 份额异动: WARN {str(r.get('error'))[:70]}"
                f"（补历史 {len(bf.get('filled') or [])} 天）"
                "⇒ 清单显示『检查不可用』（不等于没有异动）")
    sus = r.get("suspicious") or []
    extra = f"，疑似申购 {len(sus)} 只" if sus else ""
    if r.get("confirmed"):
        extra += "，★ 连续 2 日确认（第①条自动打勾）"
    if r.get("pushed"):
        extra += "，已推企微"
    bf_n = len(bf.get("filled") or [])
    if bf_n:
        extra += f"，补历史 {bf_n} 天"
    return f"ETF 份额异动: 窗口 {r.get('prev_date')}→{r.get('date')}{extra}"


def task_policy_announcement_watch():
    """国家队增持公告 **自动提示**（★ 2026-10-19，巨潮法定披露渠道）。

    ★ 只提示、不打勾：结果挂在市场底清单第①条下（标题+链接），
      打勾权仍在人（见 `app/policy_announcements.py` 模块头的红线）。
    ★ 失败**不抛**（网络/接口波动不能拖垮整批）：返回带 ⚠ 的文案，
      清单侧会显示"自动检查不可用"，**绝不等于"没有公告"**。
    ★ 排在 `policy_bottom_watch` **之前** —— 否则清单读到的是昨天的提示。
    ★ searchkey 是分词匹配，模块内部已做"粗召回 + 本地连续字串过滤"；别改成直接信 searchkey。
    """
    from app import policy_announcements as pa
    day = _batch_trading_day().isoformat()
    r = pa.scan_and_store(day, push=True)
    if not r.get("ok"):
        return (f"增持公告提示: WARN 抓取失败（{str(r.get('error'))[:70]}）"
                "⇒ 清单显示『自动检查不可用』（不等于没有公告）")
    news = r.get("new_hits") or []
    extra = f"，新增 {len(news)} 条已推企微" if news else ""
    if r.get("hit_count"):
        extra += f"；命中 {r['hit_count']} 条（见清单第①条）"
    return f"增持公告提示: 扫描 {r.get('scanned')} 条{extra}"


def task_crowding_watch():
    """拥挤赛道观察器（2026-10-23，用户 10-22 复盘）。**纯观察器，不进决策链**。

    ★ 读数据包算：行业 30 日收益中位数、120 日高位股占比、距 120 日高点回撤；
      等级 = 退潮（已回撤≥25%且近5日仍跌）/ 高拥挤 / 升温 / 正常。
    ★ 失败不抛（观察器缺一天不影响主链）。
    """
    try:
        from app import crowding_watch as cw
        r = cw.compute(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"拥挤赛道: WARN {str(r.get('reason'))[:70]}"
        return (f"拥挤赛道: {r.get('n_industries')} 行业 / "
                f"高拥挤+升温 {r.get('high_n')} / 退潮 {r.get('ebb_n')}")
    except Exception as e:
        return f"拥挤赛道: WARN {str(e)[:70]}"


def task_range_watch():
    """震荡区间识别（2026-11-05，用户："底部震荡常匪夷所思、散户易被洗下车"）。
    **纯观察器，不进决策链**。

    ★ 为什么需要：现有卖出判据**全是幅度**（`exit_advice` 的 −8%/回撤8%、
      `hold_3d_review` 固定 3 日），**没有"这个跌幅在箱体什么位置"的坐标**。
      在区间下沿，−8% 可能只是日常试探，但规则眼里和"趋势破位"一模一样。
    ★ 产物：每只票的 `range_low/range_high/amp60/range_days/pos_in_range/state`。
      后续「洗盘打分」「持仓耐心度」都读这张表，不重复算。
    ★ 性能：2864 只**必须批量读 K 线** —— 逐只 `get_klines` 每只新开 sqlite 连接，
      本地实测直接跑到超时（见 `range_watch._bulk_klines` 注释）。
    ★ 存储：只留最近 5 天（DB 已 398MB/500MB，2026-10-29 实测）。
    ★ 失败不抛（观察器缺一天不影响主链）。
    """
    try:
        from app import range_watch as rg
        r = rg.compute(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"震荡区间: WARN {str(r.get('reason'))[:70]}"
        sc = r.get("state_counts") or {}
        return (f"震荡区间: {r.get('n')} 只 / 区间内 {r.get('in_range')} / "
                f"下沿 {sc.get('下沿', 0)} / 破位 {sc.get('破位', 0)} / "
                f"{r.get('elapsed_ms')}ms")
    except Exception as e:
        return f"震荡区间: WARN {str(e)[:70]}"


def task_jin10_tidy():
    """金十「每日汇总」抓取（2026-10-30，用户："现在缺国内的消息"）。**纯素材采集**。

    ★ 该接口**没有列表 API**（实测 /tidy-news/list|articles|items 全 502），
      只能按 id 递增扫描：id 全局连续、每天一批约 18~24 个，
      未使用的 id 返回 status=200 但 category_id 为 null（不是 404）。
      日常增量约 20 个请求（≈3 秒），首次/断档后最多扫 120 个。
    ★ 抓 6 个栏目（50029 A股盘前 / 50030 A股回顾 / 50033 存储 / 50034 ETF /
      **50022 昨日今晨 / 50023 欧美汇总**）；**不逐条过 LLM**（原文已是提炼过的结论）。
      ★ 2026-11-08 扩栏理由：原 4 栏全是盘面/题材，**缺政策定调**；
        实测 50022 有"国务院支持汇金类平准基金"、50023 有"国常会完善资本市场稳市机制 /
        券商互换便利落地"——这类政策底信号原来一条都拿不到。
      请求数按日期分档：最近 2 天全 6 栏、更早 5 天只补核心 4 栏 ⇒ 日常 **32 请求**。
    ★ **失败不抛**：消息面素材缺一天不影响主链。
    ★ token 失效（401）单独提示 —— 这是唯一需要用户动手的故障。
    """
    try:
        from app import jin10_tidy as jt
        # ★ 2026-11-01：改按「栏目 × 日期」抓（原 id 扫描从 10-30 起就在漏抓，
        #   见 `jin10_tidy.compute` 的 docstring）。`days=7` 覆盖"当天未发布、前一天已发布"，
        #   同时兜住连休三天以上的空洞，28 个请求，成本可忽略。
        r = jt.compute(days=7)
        err = str(r.get("error") or "")
        if err.startswith("x-token"):
            return "金十汇总: WARN token 失效，请重新登录金十更新 JIN10_X_TOKEN"
        if err and not r.get("saved"):
            return f"金十汇总: WARN {err[:70]}"
        if not r.get("saved"):
            # 0 条不算失败：盘前时段当天汇总本就还没发布
            return (f"金十汇总: 0 条（{r.get('scanned')} 个请求 / "
                    f"{len(r.get('dates') or [])} 天，数据源暂无新内容）")
        return (f"金十汇总: 入库 {r.get('saved')} 条 / 请求 {r.get('scanned')} 个 / "
                f"覆盖 {len(r.get('dates') or [])} 天")
    except Exception as e:
        return f"金十汇总: WARN {str(e)[:70]}"


def task_people_watch():
    """金十「人物讲话」抓取（2026-11-05，用户给的真实接口）。**纯素材采集**。

    ★ 接口：`GET /api/free-flash/list?people_org_id=...`，**必须带 x-token**
      （实测：裸 header → 502；带 x-app-id/x-version → 200 但 401 请登录）。
      与 `jin10_tidy` 共用 `JIN10_X_TOKEN`，失败模式也一致。
    ★ **这个接口不是实时的**（用户实测指出）：编辑整理后才发布，实测 T+1 才有。
      ⇒ 这里只补"历史结构化"，**不假装实时**；当日实时看快讯（`flash_brief` 已在做）。
        为一个必然延迟的源做伪实时，会制造两个口径。
    ★ 金十把关键句标了红色（`rgb(235,69,57)`）+ `<b>` 粗体 ⇒ 直接取编辑高亮，
      **不烧 LLM**，也避免"模型总结损耗原文"（同 `jin10_tidy` 的原文直出立场）。
    ★ **失败不抛**：素材缺一天不影响主链。
    ★ 拉最近 7 天做增量（重复靠 `ON CONFLICT DO NOTHING` 跳过，`saved` 只报真新增）。
    """
    try:
        from app import people_watch as pww
        r = pww.sync_all(days=7)
        items = r.get("items") or []
        errs = [x for x in items if not x.get("ok")]
        if errs and not r.get("saved"):
            e0 = str(errs[0].get("error") or "")
            if "x-token" in e0:
                return "人物讲话: WARN token 失效，请重新登录金十更新 JIN10_X_TOKEN"
            return f"人物讲话: WARN {e0[:70]}"
        return (f"人物讲话: 新增 {r.get('saved')} 条 / {len(items)} 人 / "
                f"失败 {len(errs)}")
    except Exception as e:
        return f"人物讲话: WARN {str(e)[:70]}"


def task_stagflation():
    """宏观组合风险档：`滞胀交易` 状态位（2026-10-30，简报第 1 项）。**只标注，不改分**。

    ★ 口径：油↑ + 10Y↓ + 美元↑ 三同时；开启需连续 2 日，关闭需连续 2 日不满足。
    ★ **不覆盖 direction.score / mechanical_score**（用户明确红线）—— 并列输出，
      由下游自行取舍。覆盖分数会直接改闸门与仓位，风险远大于收益。
    ★ 每次**全量重算**（滞回依赖前日状态与连续计数，增量写一旦断档就永久错位；
      而 panel 只有几十行，成本可忽略）。
    ★ 数据不足的日子也落库（state=数据不足），不把"缺数据"当成"不是滞胀"。
    """
    try:
        from app import stagflation as st
        r = st.compute()
        if not r.get("ok"):
            return f"滞胀档: WARN {str(r.get('error'))[:70]}"
        return (f"滞胀档: 当前【{r.get('current')}】/ 已算 {r.get('days')} 日 / "
                f"近切换 {len(r.get('flips') or [])} 次")
    except Exception as e:
        return f"滞胀档: WARN {str(e)[:70]}"


def task_thesis_evidence():
    """宏观证据快照留痕（Thesis Tracker，2026-10-31）。**只抄值，不做任何判断**。

    ★ 抄 `macro_daily` 最新快照的关键品种 → `thesis_evidence`（每日一行），
      给假设复盘提供"当时的读数"。**必须抄值不能引用**：`macro_daily` 的行可能
      被重算/改写（历史回填、口径调整），直接引用等于让历史证据随今天的数据漂移。
    ★ 失败不抛：证据缺一天不影响主链；裁决器 v1 仍直接读 macro_daily。
    ★ 幂等：date 主键 upsert，同日重跑只覆盖。
    """
    try:
        from app import thesis_tracker as tt
        r = tt.collect_evidence(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"宏观证据: WARN {str(r.get('error'))[:70]}"
        miss = r.get("missing") or []
        return (f"宏观证据: {r.get('date')} 抄 {r.get('assets')} 项"
                f"（快照日 {r.get('as_of') or '-'}）"
                + (f" / 缺 {','.join(miss)}" if miss else ""))
    except Exception as e:
        return f"宏观证据: WARN {str(e)[:70]}"


def task_thesis_resolve():
    """Thesis Tracker 裁决器（2026-10-31）。**只裁决 deadline 已过的假设**。

    ★ 为什么必须有这个任务：`resolve_open_theses()` 若只存在于 CLI ⇒
      12/9 FOMC 决议后**没有任何进程会自动跑**，假设会永远停在 open。
      "登记了却永远不结算"正是预登记纪律最怕的失效方式（比判错更糟）。
    ★ 只处理已到期的；未到期一律 skip —— 那是"时间没到"，不是"没数据"。
    ★ manual 字段缺证据时保持 open 并提示"待录入"，**不会**误判 lose。
    ★ 失败不抛：裁决失败不影响主链。
    """
    try:
        from app import thesis_tracker as tt
        r = tt.resolve_open_theses()
        if not r.get("ok"):
            return f"假设裁决: WARN {str(r.get('error'))[:70]}"
        results = r.get("results") or []
        # ★ 2026-11-07（档 1）：失效条件自动提示搭车——最新 FedWatch 定价 vs
        #   用户登记的 invalidation_early 阈值；**只提示不修订**（零写操作），
        #   失败静默（提示缺一天无所谓，裁决主链不碰）。
        try:
            from app import thesis_hints as th
            _line = th.brief_line()
            if _line:
                print(f"[batch] {_line}")
        except Exception:  # noqa: except_pass  只是收尾多加一行提示，失败不该让整批结果作废
            pass
        done = [x for x in results
                if x.get("action") in ("resolved_win", "resolved_lose")]
        pend = [x for x in results if x.get("action") == "pending"]
        if done:
            labels = ",".join("#%s=%s" % (x.get("id"), x.get("action"))
                              for x in done)
            return (f"假设裁决: {len(done)} 条已结算（{labels}）"
                    + (f" / {len(pend)} 条待录入" if pend else ""))
        if pend:
            return ("假设裁决: 无到期 / %d 条待录入（%s）"
                    % (len(pend), ",".join("#%s" % x.get("id") for x in pend)))
        return "假设裁决: 无到期假设"
    except Exception as e:
        return f"假设裁决: WARN {str(e)[:70]}"


def task_holdings_news_digest():
    """持仓公告夜报（G11c）：真实持仓 × 当日公告/事件关键词 → 企微一条合并夜报。

    每码一次东财搜索（既有源）；幂等每码每日一条；失败不抛不影响主链。"""
    try:
        from app.holdings_news_digest import run as _run
        r = _run()
        return f"持仓公告夜报: {'命中 ' + str(r.get('hits')) + ' 条' if r.get('hits') else '无命中'}（{r.get('codes', 0)} 码）"
    except Exception as e:
        return f"持仓公告夜报: WARN {str(e)[:70]}"


def task_uplimit_reason():
    """涨停原因归类（G7）：题材=zzshare 白送映射 + 公告/业绩=快讯关键词。

    **事后描述非预测信号**（模块头红线）；失败不抛不影响主链。"""
    try:
        from app.uplimit_reason import snapshot
        r = snapshot(_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"涨停归类: {str(r.get('note'))[:60]}"
        kc = r.get("kind_count") or {}
        return (f"涨停归类: {r.get('n')} 只"
                f"（业绩{kc.get('业绩', 0)}/公告{kc.get('公告', 0)}"
                f"/题材{kc.get('题材', 0)}/其他{kc.get('其他', 0)}）")
    except Exception as e:
        return f"涨停归类: WARN {str(e)[:70]}"


def task_holdings_lhb_digest():
    """持仓龙虎榜夜报（G11）：当日 lhb_history × user_portfolio → 命中推企微。

    零新数据源（榜单日批已落库）；幂等（每码每日一条）；失败不抛不影响主链。"""
    try:
        from app.holdings_lhb_digest import run as _run
        r = _run()
        return f"持仓龙虎榜: {'命中 ' + str(r.get('hits')) + ' 条' if r.get('hits') else '无上榜'}"
    except Exception as e:
        return f"持仓龙虎榜: WARN {str(e)[:70]}"


def task_macro_class():
    """宏观状态概率账（2026-11-07）。**纯观察器**，不进评分/闸门/仓位/模拟盘。

    ★ 设计：`docs/宏观状态概率账设计_20261107.md`。
      四类（软着陆/滞胀/衰退/过热）由**规则打分 → 归一化**得到分布，
      输入全部来自 `thesis_evidence`（已由上一个任务抄好）⇒ **零新增数据源**。

    ★ 为什么必须排在 `thesis_evidence` 之后：它读的就是那一行快照。
      顺序错 ⇒ 读不到当日证据，只能回退到前一日（虽然不会崩，但会静静地慢一天）。

    ★ 「证据不足」不是错误，不要当 WARN 报：
      某个类别当日可评估证据 < 2 条时，整体返回 `insufficient` 且 **dist=None**。
      这是**如实**（缺数据 ≠ 该类不成立），与 `policy_bottom_watch` 同一条纪律。
      把它写成 WARN 会让人以为日批挂了，实际是"今天证据不够下结论"。

    ★ 失败不抛：观察器缺一天不影响主链。
    """
    try:
        from app import macro_regime_class as mrc
        day = _batch_trading_day().isoformat()
        r = mrc.snapshot(day=day)
        status = r.get("evidence_status")
        data_day = ((r.get("evidence") or {}).get("_data_date") or "-")
        if status != "ok" or not r.get("dist"):
            # 不标 WARN：证据不足是合法状态（周末/数据未积累都会这样）
            return (f"宏观分类: 证据不足（可评估类别 <2）· 数据日 {data_day}"
                    f" · {str(r.get('note'))[:60]}")
        cn = mrc.CLASS_CN
        dist = r["dist"]
        parts = [f"{cn.get(k, k)} {v * 100:.0f}%"
                 for k, v in sorted(dist.items(), key=lambda kv: -kv[1])]
        return (f"宏观分类: {' / '.join(parts)}"
                f"（v{mrc.SCORER_VERSION}·数据日 {data_day}）")
    except Exception as e:
        return f"宏观分类: WARN {str(e)[:70]}"


def task_sahm_refresh():
    """萨姆规则：刷新美国月度失业率并输出当前判定（2026-11-08）。**纯观察器**。

    ★ 数据源（2026-11-08 四源实测后定的主源，用户提供地址）：
        `z3c.jin10.com/calendarGetSiteChartByDateRange?dataId=1178885`
        —— **1 请求**拿 3 年月度失业率（实测 0.1s / 47 条），成本可忽略。
      FRED 连续 ReadTimeout、BLS 403、东财 reportName 找不到 ⇒ 都不用。
    ★ **优先取 `revised`（修正值）**：失业率会被 BLS 回溯修正，
      用 `actual` 会让同一月份在不同时点算出不同结果（违反可复算）。
    ★ **失败不抛**：拿不到数据时 `view()` 显示"数据不足/不可用"，
      语义是 **"未判定"而不是"未触发"** —— 不得据此推进任何阶段（见 `app/sahm_rule.py` 文件头）。
    ★ 排在 `macro_class` 之后：两者同为宏观观察层，无数据依赖。
    """
    try:
        from app import sahm_rule as sr
        r = sr.refresh_from_jin10()
        if not r.get("ok"):
            return f"萨姆规则: ⚠ {str(r.get('error'))[:60]}"
        v = sr.view()
        gap = f"·缺{len(v.get('gaps') or [])}月" if v.get("has_gap") else ""
        return (f"萨姆规则: {v.get('short')[:64]}"
                f"（{r.get('saved')} 月/最新 {str(r.get('latest'))[:7]}"
                f"{gap}·v{sr.SCORER_VERSION}）")
    except Exception as e:
        return f"萨姆规则: WARN {str(e)[:70]}"


def task_fomc_statement():
    """FOMC 声明对比刷新（L4 语言层素材，1 请求/天）。**纯观察器**（2026-11-08）。

    ★ 数据源：`mp-api.jin10.com/api/long-pictures/list?category=FederalReserveFOMCCompare`
      （**免 token**）。一次拉最近 16 个月，实测含 2025 年 8 期 + 2026 年 7 期。
    ★★ 两个已在模块里修掉的坑（改这块之前先看 `app/fomc_statement.py`）：
      1. `contents` 数组**顺序不统一**（有 [上期,本期]、也有 [本期,上期]），
         必须按 `title` 的月份取最大来定本期 —— 否则会把 9 月当成 7 月，
         **把加息那次静默吞掉**（已踩过）；
      2. 声明原文常写「上调25个基点**，至**3.75%**至**4%」，两个"至"连用，
         正则少写一个连接符就会把这次加息解析成 None（已踩过）。
    ★ **只出素材与候选**：`need_manual` 恒 True，不自动判定 L4。
    ★ **失败不抛**：声明缺一天不影响主链。
    """
    try:
        from app import fomc_statement as fs
        r = fs.refresh(16)
        if not r.get("ok"):
            return f"FOMC声明: ⚠ {str(r.get('error'))[:60]}"
        v = fs.view()
        return (f"FOMC声明: {v.get('meeting')} {v.get('decision') or '?'}"
                f"（{v.get('vote') or '?'}）｜措辞候选 "
                f"{v.get('stage_candidate') or '无'}（需人工确认）"
                f"·{r.get('saved')} 期·v{fs.SCORER_VERSION}")
    except Exception as e:
        return f"FOMC声明: WARN {str(e)[:70]}"


def task_macro_cpi():
    """价格类指标刷新（中/美/欧 CPI + 中国 PPI）。**纯观察器**（2026-11-08）。

    ★ 两个源（不同接口）：
      · CPI（中/美/欧）：`mp-api.jin10.com/api/dynamic-data/child?tb_name=_vir_58`（**免 token**）
        ★★ 必须按国家筛选 `search={"country":"中国"}` 才有 8 年历史；
           `limit` 服务端硬顶 100，加大无效。
      · 中国 PPI：`z3c.jin10.com/calendarGetSiteChartByDateRange?dataId=1186780`
        走 `app/jin10_calendar.py` 通用层。
    ★ **只做档位标签与剪刀差描述，不参与 L1 判定** —— 中国 CPI 0.9% 是低通胀、
      美国 3.7% 是偏高，阈值不可混用（见 `app/macro_price.py` 文件头 §二）。
    ★ **失败不抛**：价格数据缺一天不影响主链。
    ★ 排 `macro_inflation` 之后：同为通胀类观察，无数据依赖。
    """
    try:
        from app import macro_price as mpr
        r = mpr.refresh()
        if not r.get("ok"):
            return "价格: ⚠ CPI/PPI 均未刷新成功"
        v = mpr.view()
        return (f"价格: {mpr.brief()}｜{v.get('scissors_text')}"
                f"（{r.get('saved')} 点·"
                f"中CPI{str((v.get('cn_cpi') or {}).get('as_of'))[:7]}"
                f"·v{mpr.SCORER_VERSION}）")
    except Exception as e:
        return f"价格: WARN {str(e)[:70]}"


def task_macro_inflation():
    """L1 通胀层：刷新核心PCE（金十日历，1 请求）并报判定（2026-11-08）。**纯观察器**。

    ★ 数据源：金十日历 `dataId=1145458`（**核心PCE物价指数年率**，月频）。
      用月度同比，**不用"年化季率"**那些季度口径（见 `app/jin10_calendar.py` §二）。
    ★ 判定（框架 §4.2 落地）：连续回落 ≥2 月 **且** 趋势指向 ≤2.8%。
      细则见 `app/macro_inflation.py`（"趋势指向"= 按近 3 月斜率外推 2 个月）。
    ★ **失败不抛**：拿不到数据时 `view()` 返回 `insufficient`，
      语义是"数据不足"，**不是"通胀没回落"**（两者不可混）。
    ★ 排在 `sahm_refresh` 之后：同为金十日历口径的宏观观察层，无数据依赖。
    """
    try:
        from app import macro_inflation as mi
        r = mi.refresh()
        if not r.get("ok"):
            return f"通胀层: ⚠ {str((r.get('detail') or {}).get('core_pce_yoy'))[:60]}"
        v = mi.view()
        # 用 detail（不含"通胀层…"前缀），避免"通胀层: 通胀层未达成"这种重复
        mark = "✅ " if v.get("layer_ok") else "✗ "
        return (f"通胀层: {mark}{str(v.get('detail'))[:68]}"
                f"（{r.get('saved')} 点/最新 {str(v.get('as_of'))[:7]}"
                f"·v{mi.SCORER_VERSION}）")
    except Exception as e:
        return f"通胀层: WARN {str(e)[:70]}"


def task_policy_tone_watch():
    """政策定调窗口关键词账本（2026-11-07 拍板冻结）。**纯事实日志观察器**。

    ★ 设计：`docs/plans/20261107_政策定调窗口观察计划_v1.md` §3.1（v1.1）。
      对既有快讯表（flash_news + jin10_tidy_news）做**本地文本匹配**，
      命中账本按日落库（含 0 命中的"预留词"）⇒ **零新增外呼**。

    ★ 为什么必须排在 `jin10_tidy` 之后：它读 tidy 当日写入的行；
      flash_news 由线上 scheduler 盘中轮询写入，日批时点已齐。

    ★「语料为空 / 全 0 命中」不是 WARN：热榜子集的常规空日是合法状态
      （12 月会议周才有主事件）；真正要警惕的是**静默断流**
      （FLASH_COOKIE 失效）——用语料条数暴露它，连续 2 日 <10 条人工介入。

    ★ 失败不抛：观察器缺一天不影响主链。
    """
    try:
        from app import policy_tone_watch as ptw
        day = _batch_trading_day().isoformat()
        r = ptw.snapshot(day=day)
        bc = r.get("by_category") or {}
        neg = bc.get("reverse") or 0
        hit_total = sum(v for k, v in bc.items() if k != "reverse")
        alert = " ·⚠️语料<10条(疑似断流)" if r.get("n_items", 0) < 10 else ""
        neg_part = f" ·反向词命中{neg}" if neg else ""
        # ★ 2026-11-07（§3.1a）：观察词命中兜底推送——轮询停摆期间的漏网命中。
        #   幂等（每词每日 1 条）⇒ 与盘中钩子重复执行无害。
        wp = ""
        try:
            _items = ptw.collect_items(day)
            _w = ptw.watch_check_push(_items, today=day)
            if _w.get("pushed"):
                wp = f" ·观察词推送:{','.join(sorted((_w.get('hits') or {})))}"
        except Exception as e:
            print(f"[batch] 观察词兜底检查失败（不影响账本）: {str(e)[:60]}")
        return (f"政策定调: 命中{hit_total}条"
                f"（定调{bc.get('tone', 0)}/资金{bc.get('funds', 0)}"
                f"/基本面{bc.get('fundamental', 0)}{neg_part}）"
                f" ·语料{r.get('n_items', 0)}条"
                f" ·v{ptw.KEYWORD_VERSION}{alert}{wp}")
    except Exception as e:
        return f"政策定调: WARN {str(e)[:70]}"


def task_scenario_watch():
    """磨底 2.0 推演证伪记分卡（2026-10-23）。**纯观察器**。

    ★ 组合 policy_bottom_watch / key_level_watch / etf_share_watch 的既有结果，
      把用户推演的验证信号（成交额/涨跌比/10Y/油价/银行补跌/创业板周线/上证位置/
      汇金ETF）逐条判多空，输出情景倾向（基准/熊市加深/提前修复）+ 日历倒计时。
    """
    try:
        from app import scenario_watch as sw
        r = sw.run_daily(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"推演证伪: WARN {str(r.get('error'))[:70]}"
        # ★ 2026-10-31：事件前文字提示（只提示，不改仓位）
        ea = r.get("event_alert") or {}
        tip = (" / " + "；".join(x.get("text", "")
                                 for x in (ea.get("items") or []))
               if ea.get("active") else "")
        return (f"推演证伪: {r.get('scenario')} / 偏多 {r.get('n_up')} / "
                f"偏空 {r.get('n_down')}{tip}")
    except Exception as e:
        return f"推演证伪: WARN {str(e)[:70]}"


def task_thesis_draft():
    """★★ 2026-12-06（用户："登记推演自动化，每天给到 llm 分析"）：
    每天从三段复盘原文里提炼一张**可证伪推演草案**，暂存供人工确认。

    ⚠️ 绝不自动登记 —— 事前登记 + claim 不可改是反自欺地基；
       LLM 只起草，用户点「确认」那一刻才算登记。
    ★ 幂等：同日已生成则跳过；LLM 失败不写草稿，次日重跑可重试。
    """
    from app import thesis_scenarios as ts
    r = ts.generate_draft(day=_batch_trading_day().isoformat())
    if not r.get("ok"):
        err = str(r.get("error") or "")
        # ★ 2026-12-10：**"复盘缺失"是合法跳过**（周末/节假日/盘前跑），不算失败；
        #   其余（LLM 限流/配额/校验失败）**必须抛** —— 否则返回 WARN 会被主循环
        #   当成功（它只看是否抛异常）⇒ 记进 ok_list ⇒ 当天草稿静默丢失，
        #   且 failed_tasks 里没有它 ⇒ 下次也不会重跑。这正是 12-07~12-10 的空表原因。
        if "复盘" in err and "缺失" in err:
            return f"推演起草: 跳过（{err[:50]}）"
        raise RuntimeError(f"推演起草失败: {err[:120]}")
    if r.get("skipped"):
        return f"推演起草: {r['skipped']}（{r.get('status')}）"
    d = r.get("draft") or {}
    return (f"推演起草: {d.get('title') or r.get('date')} "
            f"· {len(d.get('scenarios') or [])}情景 "
            f"· {len(d.get('checks') or [])}验证项 "
            f"· 待确认（warnings={len(r.get('warnings') or [])}）")


def task_thesis_review():
    """推演登记 · 每日复盘（2026-11-22，用户："开始做 P0"）。

    ★ 与 `task_scenario_watch`（2026-10-23 硬编码记分卡）的分工：
      那个是"磨底 2.0"固定情景/固定 8 项；这个是**用户任意登记**的推演
      （情景/概率/验证项/证伪条件都可自定义），且**每天多一层 LLM 修正**
      （兑现进度 / 概率修正 / 已证伪假设 / 次日观察点 / 本次修正的失效条件）。

    ★ 成本：每天 1 次 LLM（无有效推演时直接跳过，不烧 token）。
    ★ 失败语义：确定性对照先落库；LLM 挂了只是没有"修正建议"，任务算 ⚠ 不算失败。
    ★ 依赖：`market_amount_daily` / `market_emotion_daily` / `key_level_watch`
      均已在本任务之前跑完 ⇒ 取数不会拿到半成品。
    """
    try:
        from app import thesis_scenarios as ts
        r = ts.run_daily(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"推演复盘: WARN {str(r.get('error'))[:70]}"
        if r.get("skipped"):
            return f"推演复盘: {r['skipped']}"
        items = r.get("items") or []
        parts = []
        for it in items:
            seg = ("%s 命中%d/偏离%d/无数据%d"
                   % (it.get("title") or it.get("id"),
                      it["n_pass"], it["n_fail"], it["n_nodata"]))
            if it.get("scenario_now"):
                seg += " · " + str(it["scenario_now"])
            if not it.get("llm"):
                seg += "（LLM 未返回）"
            parts.append(seg)
        return "推演复盘: " + " ｜ ".join(parts)
    except Exception as e:
        return f"推演复盘: WARN {str(e)[:70]}"


def task_ai_basket_watch():
    """AI 硬件主线篮子回撤观察器（2026-10-23）。**纯观察器，不进决策链**。

    ★ 6 只龙头等权，读数据包；输出篮子与个股的 5/30 日收益、距 120 日高点回撤。
    """
    try:
        from app import ai_basket_watch as ab
        r = ab.compute(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"AI硬件篮子: WARN {str(r.get('reason'))[:70]}"
        b = r.get("basket") or {}
        return (f"AI硬件篮子: {r.get('n')} 只 / 回撤 {b.get('dd120')}% / "
                f"5日 {b.get('ret5')}% / 30日 {b.get('ret30')}%")
    except Exception as e:
        return f"AI硬件篮子: WARN {str(e)[:70]}"


def task_key_level_watch():
    """指数关键位观察器（2026-10-23）。**纯观察器，不进决策链**。

    ★ 前低（60日）/ 整数位 / 年内低点；首次跌破才记 broke。
    ★ 腾讯指数 K 线 6 次请求；失败不抛（缺一天不影响主链）。
    """
    try:
        from app import key_level_watch as kl
        r = kl.compute(day=_batch_trading_day().isoformat())
        if not r.get("ok"):
            return f"关键位: WARN {str(r.get('reason'))[:70]}"
        return (f"关键位: {len(r.get('rows') or [])} 指数 / "
                f"失守 {r.get('broke_n')} / 年内新低 {r.get('year_low_n')}")
    except Exception as e:
        return f"关键位: WARN {str(e)[:70]}"


def task_liquidity_watch():
    """流动性三件套日度落库（2026-10-25，eypai 溯源调研结论）。**纯观察器，不进决策链**。

    ★ 三件套 = 两融余额 / 期指基差(当月) / 中美利差 —— 实时链路早已存在
      （金十两融 + macro 面板基差/cn10y），本任务补的是**每日落库**（历史序列从此积累，
      MacroEnvCard 基差块"须先积累历史基线"的 TODO 由此开始）。
    ★ 数据直连公开上游，不依赖 eypai：两融=金十(沪+深)→东财 LSHJ(沪深北)兜底；
      基差/债券=新浪批量（复用 macro 面板，零新增请求路径）。
    ★ fail-open：单源失败落 NULL + degraded 标注，**绝不抛错**（断档由首页
      新鲜度面板兜底）；同日重跑幂等（date 主键 upsert）。
    """
    try:
        from app import liquidity_watch as lw
        r = lw.run_daily()
        if not r.get("ok"):
            return f"流动性三件套: WARN {str(r.get('error'))[:70]}"
        m = r.get("margin_date") or "—"
        extra = f"，缺:{'/'.join(r.get('degraded'))}" if r.get("degraded") else ""
        return f"流动性三件套: {r.get('date')} 落库（两融截至 {m}{extra}）"
    except Exception as e:
        return f"流动性三件套: WARN {str(e)[:70]}"


def task_policy_bottom_watch():
    """市场底确认清单（★ 2026-10-18，**纯观察器，非信号**）。

    ★ 依赖：`intraday_path`（② 成交额的二级源，同批更早跑）与 `market_emotion_daily`
      （④ 涨跌比，由 Render 盘后 loop 写）。任一缺数据不会失败，只把该条标 `insufficient`
      （缺失 ≠ 不满足）。
    ★ 推送只在"达成数首次跨过 4"当日一次；同日重跑不重复推（`run_daily` 内幂等）。
    ★ 不碰评分/排序/闸门/模拟盘准入 —— 见 `app/policy_bottom_watch.py` 模块头的预登记声明。
    """
    from app import policy_bottom_watch as pbw
    day = _batch_trading_day().isoformat()
    r = pbw.run_daily(day)
    if not r.get("ok"):
        raise RuntimeError(f"市场底清单计算失败: {r.get('error')}")
    extra = ""
    if r.get("crossed_4"):
        try:
            from app.flash import wechat
            md = pbw.render_markdown(pbw.load(day))
            # ★ 2026-11-04：标题原写死 "4/5"，而清单 10-23 起是 **6 条** ⇒ 与页面不一致
            wechat.push_markdown_batched(
                f"市场底确认清单达成 {r.get('n_checked')}/{r.get('n_total') or '?'}", md,
                force=True, category="alert")
            extra = "，已推送企微"
        except Exception as e:
            print(f"[daily-batch] 清单达成推送失败: {e}")     # ASCII（铁律⑥）
            extra = f"，推送失败({str(e)[:40]})"
    elif r.get("already_crossed"):
        extra = "，今日已推送过（幂等）"
    # ★ 2026-11-04：`/5` 是硬编码，实际 n_total 已是 6（10-23 加的银行补跌条）
    return f"市场底清单: {r.get('n_checked')}/{r.get('n_total') or '?'}{extra}"


# 顺序 = 依赖顺序：行情 → 数据底座 → 扫描 → 汇总
def task_stock_facts_wide():
    """选股事实宽表合成（设计=docs/plans/20261026_选股事实宽表设计_v0.md）。

    ★ 排在 rank_live/sector_linkage/gate_snapshot 之后（消费它们的当日产物）；
      失败不拖垮整批（宽表缺日=工作台显示上一日，as_of 如实披露）。
    """
    from app import stock_facts
    r = stock_facts.build(_batch_trading_day().isoformat())
    return f"选股宽表: {r['rows']} 只（宇宙 {r['universe']}）"


# ══════════════════════════════════════════════════════════════════════════
#  【合并任务】2026-10-26（用户："3 观察器 + 3 政策观察 + 2 矛盾任务 → 3 个"）
#  设计原则：合并的必须是**同一条链**或**同类观察器**，且失败语义不能被稀释：
#    · 观察器类：单项失败 → 汇总里标 ⚠，整批仍绿（它们本来就不进决策链）；
#    · 数据链类：主产物（市场底清单）失败 → 任务失败；副产物（LLM 报告）失败 → ⚠。
#  被合并的 8 个原任务函数**保留不动**（前端按钮/单测/历史调用仍按旧名可用，
#  见 `ALIAS_TASKS`），本层只做编排 —— 逻辑零重写，风险最小。
# ══════════════════════════════════════════════════════════════════════════

def _run_sub(fn, label: str, fatal: bool = False):
    """跑一个子步骤，返回 (文案, 是否异常)。

    `label` 用于异常时的可读前缀（如「关键位」），不要用 `fn.__name__` ——
    日志里 `task_key_level_watch: ⚠ FAIL …` 对排障没帮助。
    `fatal=True` 时异常上抛（用于"主产物"子步骤）；否则收敛成 `⚠ FAIL …`。
    判定 `WARN`/`FAIL` 也算异常 —— 上游模块用 WARN 表达"降级但没抛"。
    """
    try:
        txt = str(fn())
        return txt, ("WARN" in txt or "FAIL" in txt)
    except Exception as e:
        if fatal:
            raise
        return f"{label}: ⚠ FAIL {str(e)[:80]}", True


def task_market_observers():
    """【合并】市场观察器四合一：拥挤赛道 + 指数关键位 + AI 硬件篮子 + 震荡区间。

    【重叠分析】四者数据源/产物**互不重叠**，但性质完全相同：纯只读观察器、
      各写一张小表、失败都不抛、都在给复盘提供"位置感"。
    【职责与边界】
      · 拥挤赛道：行业 30 日收益中位数 / 120 日高位占比 / 退潮等级（`app.crowding_watch`）
      · 指数关键位：前低(60日)/整数位/年内低点，首次跌破才记 broke（`app.key_level_watch`）
        ⚠️ 其结果被 `scenario_watch`（磨底2.0 记分卡）二次消费 ⇒ 本任务必须在它之前
      · AI 篮子：6 只龙头等权篮子的 5/30 日收益、距 120 日高点回撤（`app.ai_basket_watch`）
      · 震荡区间：每只票的箱体上下沿 / pos_in_range / range_days（`app.range_watch`）
        ★ 2026-11-06 新增。它是「洗盘 vs 破位」打分（`app.washout_alert`）的数据底座。
      · 四者均**不写**评分/排序/闸门/模拟盘（各模块头的预登记声明不变）
    """
    parts, bad = [], 0
    for label, fn in (("拥挤赛道", task_crowding_watch),
                      ("关键位", task_key_level_watch),
                      ("AI篮子", task_ai_basket_watch),
                      # ★ 2026-11-05：震荡区间（用户"底部震荡洗盘"诉求的功能 1）。
                      #   同样纯只读、写小表、失败不抛。
                      ("震荡区间", task_range_watch)):
        txt, is_bad = _run_sub(fn, label)
        parts.append(txt)
        bad += 1 if is_bad else 0
    return "观察器 | " + " | ".join(parts) + (f"（{bad} 项异常）" if bad else "")


def task_policy_watch():
    """【合并】政策/国家队证据链三合一：ETF 份额 → 增持公告 → 市场底清单。

    【重叠分析】这不是三个并列任务，而是**一条链**：
      ETF 份额（连续 2 日 ≥8% ⇒ 自动打勾清单第①条）与增持公告（只提示、不打勾）
      都是给「市场底确认清单」第①条供证据，而清单任务**读的就是当天这两张表**。
      原先靠"必须排在清单之前"的注释维持顺序 —— 排单一旦被改，清单就会读到昨天的证据。
    【职责与边界】
      · ETF 份额：上交所官方份额（T+1，先补最近 5 日缺口）；失败 ⇒ 清单显示"检查不可用"
      · 增持公告：巨潮法定披露（粗召回 + 本地连续字串过滤）；**只提示，打勾权在人**
      · 市场底清单：读上面两者 + `intraday_path`（② 成交额）+ 情绪快照（④ 涨跌比），
        首次跨过 4/5 才推一次企微（同日幂等）；**主产物，失败上抛**（保持原语义）
      · 均不碰评分/闸门/模拟盘
    """
    etf, _ = _run_sub(task_etf_share_watch, "ETF份额")
    ann, _ = _run_sub(task_policy_announcement_watch, "增持公告")
    bottom = task_policy_bottom_watch()          # 主产物：失败=任务失败
    return f"政策 | {etf} | {ann} | {bottom}"


def task_contradiction():
    """【合并】矛盾：扫描+验证（落库） → LLM 报告。

    【重叠分析】报告的唯一输入就是扫描刚落库的当日矛盾（`report.generate_report`
      按 date 读 `contradictions` 表）⇒ 两者是**同一次计算的两个阶段**。
      分成两个排单位，会出现"扫描成功、报告没跑"的半成品状态，且失败信息要两处找。
    【职责与边界】
      · 阶段1 扫描 + 落库 + 验证昨日命中（时钟属性：`max_age_days=10` 会让待验池过期
        作废 ⇒ 验证必须每天跑）；**失败上抛**（数据产物缺失）
      · 阶段2 LLM 报告（写 `contradiction_reports`）：**失败只标 ⚠** ——
        扫描结果已落库，不该让"报告挂了"污染数据层失败语义
      · 前端按钮仍可单步触发：`contradiction_scan` / `contradiction_report`（ALIAS_TASKS）
    """
    scan_txt = task_contradiction_scan()                    # 数据产物：失败上抛
    rep, _ = _run_sub(task_contradiction_report, "矛盾报告")  # 派生品：失败降级为 ⚠
    return f"{scan_txt} ｜ {rep}"


def task_strategy_custom_shadow():
    """战法定制影子选票（D3 三闸）→ pick_signals 只记账（2026-12-26 用户"接"）。

    ★ 回测依据（当日 daily）：战法信号套建仓计划位置闸无效、缩量闸反向；**定制
      三闸**（信号日在回调中 ret5≤0 ＋ 战法自带止损距 <8% ＋ 量能甜点 0.8~2）在
      10-23~12-24 子样本 66.5%/+3.79（n=176，次日开盘口径），复刻建仓计划影子 64.6%。
    ⚠️ in-sample ⇒ 只写台账、不建计划/不建仓/不改战法推送白名单；
      收益由 `pick_signals.update_shadow`（次日开盘 T+1/3/5）自动跟踪。
    ★ 适用战法 = 单阳不破/龙回头/均线回踩（回调确认型）；均线粘合突破排除
      （D3 下仍 38.9%，横盘突破型与"回调中"矛盾）。排单紧随 top50_tbuild_shadow
      （其前置 strategy_scan / stock_facts_wide 已全部就位）。
    """
    from app.strategy_custom_shadow import run
    r = run()
    drop = r.get("drop") or {}
    drop_s = " ".join(f"{k}={v}" for k, v in drop.items() if v)
    return (f"战法定制影子: 信号 {r.get('signals')} → 记账 {r.get('recorded')}"
            + (f"（闸外 {drop_s}）" if drop_s else ""))


def task_top50_tbuild_shadow():
    """评分 Top50 × 建仓计划「影子选票」→ pick_signals 只记账（2026-12-26 用户确认）。

    ★ 回测依据（当日 daily 两轮）：Top50∩真实支撑 T+5 胜率 43.2%→53.2%，
      再叠加 `pattern_hit=0`+`vol_ratio≤1.2`（缩量+无警示形态）→ 48 笔 64.6%/+1.39%。
    ⚠️ in-sample（45 日防御市况）⇒ **只写台账，不建计划/不建仓/不进任何决策链**；
      收益由日批 `pick_signals.update_shadow`（次日开盘 T+1/3/5）自动跟踪。
    ★ 排在 stock_facts_wide 之后：消费 ranking_live 当日榜单 + facts 的
      pattern_hit/vol_ratio；数据错位（榜单日≠K线日）⇒ 整体跳过并写明原因。
    """
    from app.top50_tbuild_shadow import run
    r = run()
    if not r.get("ok"):
        return f"Top50建仓影子: 跳过（{r.get('skipped') or r.get('error')}）"
    drop = r.get("drop") or {}
    drop_s = " ".join(f"{k}={v}" for k, v in drop.items() if v)
    return (f"Top50建仓影子: 记账 {r.get('recorded')}/{r.get('top50')}"
            + (f"（闸外 {drop_s}）" if drop_s else ""))


def task_judgment_ledger():
    """判断台账（留档 + 事后对账）——给 4 个「L0 全缺」判断补最小闭环（★ 2026-12-27）。

    ★ 用户："按『L0 全缺』优先挑 3~5 处最高价值的判断补最小闭环（留档 + 事后对账表）"
    首批 5 类（审查确认均属四环全缺：无落库/仅内存缓存）：
      · exit_advice      统一出场建议（清仓/减仓½/减仓⅓/关注减仓/持有/可加仓）→ 个股自身
      · stock_tier       持仓分级观察（alert/watch/safe/unknown + 上涨质量）→ 个股自身
      · observer_digest  观察器判读摘要（5 个提取器：alert/warn/info/ok）→ 上证指数
      · copper_watch     铜裁决器（supply/demand/reflation/divergent/mixed）→ 上证指数
      · tell_watch       危险信号（rotation/pressure/systemic，★ 2026-12-27 扩源）→ 上证指数
    ① 留档：写 `judgment_ledger` 表（date/source/target/verdict/detail_json）
    ② 对账：`update_shadow` 用 backtest_prices 收盘补 T+1/3/5/10 收益；
       `stats()` 按 source × verdict 汇总（均值/中位数/正收益占比，样本<5 标 thin）。
    ⚠️ 只记账不改决策链（不碰评分/闸门/模拟盘/不推送），各观察器判据一字不改。
    ★ 排在 `market_observers`（range_watch/crowding/key_level）与 `policy_watch`
      之后：observer_digest 读它们当日产物；exit_advice 读 portfolio_radar。
    """
    try:
        from app import judgment_ledger as jl
        d = _batch_trading_day().isoformat()
        r = jl.record_daily(day=d)
        u = jl.update_shadow(day=d)
        parts = []
        for k in jl.SOURCES:
            s = (r.get("sources") or {}).get(k) or {}
            if s.get("ok"):
                parts.append(f"{k}={s.get('stored', 0)}")
            else:
                bad = str(s.get("error") or s.get("skipped") or "?")[:14]
                parts.append(f"{k}⚠{bad}")
        return (f"判断台账: {d} " + " ".join(parts)
                + f" · 对账补价 {u.get('filled', 0)}/{u.get('checked', 0)}")
    except Exception as e:
        return f"判断台账: WARN {str(e)[:70]}"


TASKS = {
    "backfill": (task_backfill, "回测价格回填（近5日必补）"),
    # ★★ 2026-11-04：老缺口回填独立成任务、**排日批最后**（慢但不阻塞下游）
    "backfill_rest": (task_backfill_rest, "回测价格回填（老缺口，慢，排末）"),
    # ★★ 2026-12-02（用户立项）：推演-发现-优化-再验证闭环。只读 + 幂等登记，
    #   失败静默（register 内部全 try）—— 登记任务永远不打挂日批。
    "defect_replay": (task_defect_replay, "缺陷推演与登记（回放信号→缺陷表）"),
    # ★ 2026-10-26：kline_cache 紧凑收盘列（61 根，≈450B/行）——消费方 stock_facts
    #   用它算 ret5/ret20/距高点，避免整列读 15KB 的 kline_data（27MB/日 → 0.9MB）。
    "kline_closes": (task_kline_closes, "K线紧凑收盘列维护（closes61）"),
    # ★ 2026-09-11 迁入：原 Render 15:40 循环被只读模式关闭且日批漏配 → regime 停在 09-08。
    #   依赖 backfill 的沪深300当日数据，且被 strategy_scan/score_snapshot 消费 → 紧排其后。
    "market_regime": (task_market_regime, "市场状态判定（评分权重/准入/闸门来源）"),
    # ★ 2026-09-22 新增：市况转档提醒（把"等待"自动化）——紧排 regime 判定之后，
    #   保证当日状态已落库再比对；同日去重（regime_alert_log），切换日 force 推企微。
    "regime_alert": (task_regime_alert, "市况转档提醒（切换日推企微）"),
    # ★★ 2026-12-13 新增：E2 政策脉冲**漏推兜底**（实测 11-27 触发但没送达）。
    #   紧排 regime_alert 之后（同为"通知类"）；读的是 market_events 已落库快照，
    #   **不重算 E2**；回看 5 自然日 ⇒ 当天快照未落库也能在后续批次补上。
    "event_alert_backfill": (task_event_alert_backfill, "E2 推送漏推兜底（读快照补推）"),
    "mainflow": (task_mainflow, "主力资金流回填"),
    "market_snapshot": (task_market_snapshot, "全市场行情快照"),
    # ★ 2026-10-25 新增：等权锚日增量（H3 双锚 / H2' 阴跌门控的单一事实源）。
    #   紧排 market_snapshot 之后（行情缓存已刷新）；历史已回填 2005 起。
    "eq_anchor": (task_eq_anchor, "等权锚日增量（市况第二锚，H2'/H3 数据源）"),
    # ★ 2026-09-12 迁入：原 Render 每日 07:00 循环被只读模式关闭 → 日历停在 09-04。
    #   放在 LLM 类任务（矛盾报告/日报）之前，保证复盘 prompt 里的事件排期是新的。
    "calendar": (task_calendar, "财经日历刷新（LLM 事件排期来源）"),
    # ★ 2026-10-30（用户："缺国内的消息"）：金十每日汇总（盘前/回顾/存储/ETF +
    #   2026-11-08 新增 昨日今晨/欧美汇总）。纯消息面素材，不进决策链。
    #   ⚠️ 旧注释写的"id 递增扫描"**已作废**：2026-11-01 实测真正的取数键是
    #     `category_id + date`（`/details?category_id=50029&date=...`），
    #     按 id 递增对新日期恒返回 null ⇒ 曾漏抓整批。详见模块文件头。
    "jin10_tidy": (task_jin10_tidy, "金十每日汇总（国内消息面素材）"),
    # ★ 2026-11-05：金十「人物讲话」时间线。与 jin10_tidy 共用 x-token，
    #   **T+1 才更新**（编辑整理后发布），只补历史结构化，不当实时用。
    "people_watch": (task_people_watch, "金十人物讲话时间线（历史结构化素材）"),
    # ★ 2026-10-30（简报第1项）：宏观组合风险档「滞胀交易」状态位。
    #   只标注不改分；全量重算（滞回依赖历史），数量级几十行，成本可忽略。
    "stagflation": (task_stagflation, "滞胀交易状态位（组合风险档，不改分）"),
    # ★ 2026-10-31（用户："证据采集 task、接入日批现在做"）：Thesis Tracker 证据快照。
    #   抄 macro_daily 关键品种落库（每日一行），供假设复盘看"当时读数"。
    #   纯留痕、不做判断、失败不抛；紧跟 stagflation（同依赖 macro_daily 当日快照）。
    "thesis_evidence": (task_thesis_evidence, "宏观证据快照留痕（Thesis Tracker）"),
    # ★ 2026-10-31：裁决器必须进日批 —— 否则 deadline 过后假设永远停在 open
    #   （"登记了却永远不结算"比判错更糟）。只裁决已到期的；manual 缺证据时
    #   保持 open 并提示"待录入"，不会误判 lose。
    "thesis_resolve": (task_thesis_resolve, "假设裁决（Thesis Tracker，只处理已到期）"),
    # ★ 2026-11-07：宏观状态概率账（四类互斥分布）。**纯观察器**：
    #   不进评分/闸门/仓位/模拟盘；只落库、不出界面（观察 5 个交易日再谈展示）。
    #   读 `thesis_evidence` 当日快照 ⇒ 必须排在它之后（见 DEFAULT_ORDER）。
    #   设计：docs/宏观状态概率账设计_20261107.md
    "macro_class": (task_macro_class, "宏观状态概率账（四类分布，纯观察器）"),
    # ★ 2026-11-08：萨姆规则（失业率 3 月均值 vs 过去 12 月低点，≥0.5pp 触发）。
    #   外部框架把它定为「最高优先级覆盖逻辑」，本任务**只刷新数据 + 报判定**，
    #   不接状态机、不进评分/闸门/仓位（S3 才谈消费，且需先拍板）。
    #   主源 = 金十日历接口（1 请求/天）；FRED 超时、BLS 403、东财无 reportName。
    "sahm_refresh": (task_sahm_refresh, "萨姆规则失业率刷新（月度，纯观察器）"),
    # ★ 2026-11-08：L1 通胀层（核心PCE年率）。数据源与 sahm_refresh 同一个金十日历接口，
    #   只是 dataId 不同（1145458）。**纯观察器**，不进评分/闸门/仓位。
    "macro_inflation": (task_macro_inflation, "通胀层核心PCE刷新（月度，纯观察器）"),
    # ★ 2026-11-08：价格类指标（中/美/欧 CPI + 中国 PPI）。**框架外的补充观察**：
    #   框架 L1 只有美国 PCE，无 CPI 也无中国通胀；中国 CPI 是"货币政策空间"的输入，
    #   中国 PPI 是"上游盈利"的输入，两者剪刀差是 A 股行业分化的经典观察维度。
    #   只做档位标签与剪刀差描述，**不参与 L1 判定**；不进评分/闸门/仓位。
    #   （任务名沿用 macro_cpi 是为了不打断既有排单，实际刷 CPI+PPI）
    "macro_cpi": (task_macro_cpi, "价格类指标刷新（CPI中/美/欧 + 中国PPI）"),
    # ★ 2026-11-08：FOMC 声明对比（L4 语言层素材）。金十已做差异标注，
    #   一次拉 16 个月。**只出素材与关键词候选，不自动判定**。
    "fomc_statement": (task_fomc_statement, "FOMC声明对比刷新（L4素材，纯观察器）"),
    # ★ 2026-11-07：政策定调关键词账本（12 月定调窗口预登记，**纯事实日志**）。
    #   不进评分/闸门/仓位/模拟盘；零外呼（本地匹配既有快讯表）。
    #   读 jin10_tidy 当日产物 ⇒ 必须排在它之后（见 DEFAULT_ORDER）。
    #   判据冻结：docs/plans/20261107_政策定调窗口观察计划_v1.md §3.1
    "policy_tone_watch": (task_policy_tone_watch,
                          "政策定调关键词账本（事实日志，纯观察器）"),
    # ★ 2026-09-25（用户需求 C1）：风险事件日历（限售解禁）—— 决策卡负面清单的数据底座。
    #   紧跟 calendar（同为"日历"类）；且必须在行情刷新之后（ratio 需 float_cap）。
    "risk_calendar": (task_risk_calendar, "风险事件日历（限售解禁，C1 闸门底座）"),
    # ★ 2026-09-09 迁入：Render 只读模式停掉了原 17:30 循环 → 表停在 09-04。
    #   依赖 mainflow（资金流）与 market_snapshot（流通股本快照），故置其后。
    "mainforce_state": (task_mainforce_state, "主力行为状态（排行榜标签/日报依赖）"),
    # ★ 2026-09-22 新增：闸门就绪度落库（**必须在 mainforce_state 之后**——
    #   gate 的 A/B 条件读它的 chip/flow5 快照）。时钟属性：晚一天少一天样本。
    "gate_snapshot": (task_gate_snapshot, "买入闸门就绪度落库（攒样本验证预测力）"),
    # ★ 2026-09-29（P1/P2 根因修复）：买入入口留痕 —— 必须在 gate_snapshot **之后**
    #   （`_merged_buy_list` 读最新快照）；只落库不推送；空清单不写行。
    "entry_log": (task_entry_log, "买入入口留痕（ready==3，只落库不推送）"),
    "sector_snapshot": (task_sector_snapshot, "板块快照"),
    "strategy_scan": (task_strategy_scan, "战法全量扫描"),
    # ★ 2026-10-26 合并：扫描+验证+LLM 报告合为一个排单位（原 contradiction_scan /
    #   contradiction_report 保留为 ALIAS，前端单步按钮仍可用）。
    "contradiction": (task_contradiction, "矛盾扫描+验证+LLM报告（三合一）"),
    "score_snapshot": (task_score_snapshot, "评分快照"),
    # ★ 2026-09-09 迁入：依赖 score_snapshot 的 Top50，排其后
    "mainline": (task_mainline, "行业主线/共振分析"),
    # ★ 2026-09-11 迁入：原 Render 19:20 循环被只读模式关闭 → news_history 停在 09-08。
    #   依赖 score_snapshot 写入的当日 ranking_history Top50。
    "news_snapshot": (task_news_snapshot, "消息分每日快照（消息面回测底座）"),
    # ★ 2026-10-19 新增：板块联动筛选的数据底座（判据冻结于 PLAN_SECTOR_LINKAGE.md v1.0）。
    #   必须在 rank_live 之前（过滤版榜单要用它）、在 backfill 之后（价源）。
    "sector_strength": (task_sector_strength, "行业强度（板块联动筛选，预登记 v1.0）"),
    # ★ 2026-09-11 新增：全量精算榜（ranking_live）——后端 /batch/top 直接读。
    #   依赖 mainforce_state（资金面第 5 因子 flow5）与全市场行情缓存。
    "rank_live": (task_rank_live, "全量精算榜单（后端榜直接读）"),
    "stock_facts_wide": (task_stock_facts_wide, "选股事实宽表（选股工作台底座）"),
    # ★ 2026-12-26：Top50×建仓计划影子选票（pick_signals 只记账；依赖 rank_live+facts 当日产物）
    "top50_tbuild_shadow": (task_top50_tbuild_shadow, "Top50建仓影子选票（只记账不决策）"),
    # ★ 2026-12-26：战法定制影子选票（D3 三闸；依赖 strategy_scan+facts 当日产物）
    "strategy_custom_shadow": (task_strategy_custom_shadow, "战法定制影子选票（只记账不决策）"),
    # ★ 2026-10-19 新增：过滤版 Top50 落平行表（ranking_history_sector）——
    #   必须紧跟 rank_live（才能从 ~1000 行里"排除后递补满员"）；原表一字不动。
    "sector_linkage": (task_sector_linkage_snapshot, "板块联动过滤榜（平行表，原榜不动）"),
    # ★ 2026-09-17：旁路衰减榜——依赖 rank_live 落库，读其精算五维分做公告后衰减
    "shadow_rank": (task_shadow_rank, "旁路衰减榜（生产 vs 衰减 top30 落库）"),
    # ★ 2026-10-25 新增：H2' 阴跌防御影子榜（评分分市况重构 §7 判据冻结）。
    #   依赖 rank_live（分数源）与 eq_anchor（阴跌门控），排两者之后；
    #   判定由 defensive_edge_check 月度自动复核（edge_verify）。
    "shadow_defensive": (task_shadow_defensive, "阴跌防御影子榜（variant=defensive）"),
    # ★ 2026-10-25 新增：宽防御组（银行 ∪ 高股息代理 ∪ 低波）—— 方案 A，**对照用、未定参**。
    #   只算组名单落小表（≈120 行）；前端「本地实时」在浏览器逐只精算 ⇒ 零后端 egress。
    "defensive_group": (task_defensive_group, "宽防御组名单（银行/高股息代理/低波）"),
    # ★ 2026-10-15：缩量启动形态每日扫描（描述性观察，非信号）。依赖 backfill 已回填。
    "pattern_launch_scan": (task_pattern_launch_scan, "缩量启动形态扫描 + 观察回填"),
    # ★ 2026-10-18：回测缓存预热（原 Render _heavy 组，只读模式从未跑过 ⇒ 缓存长期陈旧）
    "backtest_preheat": (task_backtest_preheat, "回测缓存预热（用户访问不再触发重算）"),
    "lhb": (task_lhb, "龙虎榜同步"),
    # ★ 2026-11-08（盯盘计划 G11）：持仓龙虎榜夜报——读当日 lhb_history × 真实持仓，
    #   命中推企微一条（事实陈述）；幂等 portfolio_alert_log。必须排在 lhb 之后。
    "holdings_lhb_digest": (task_holdings_lhb_digest, "持仓龙虎榜夜报（G11，纯事实）"),
    # ★ 2026-11-08（盯盘计划 G7）：涨停原因归类（事后描述，纯观察器——不入评分/闸门/推送）。
    #   读 zz_daily_snapshots 当日 payload（题材映射白送）+ 快讯关键词 ⇒ 必须排在 zz_daily 之后。
    "uplimit_reason": (task_uplimit_reason, "涨停原因归类（G7，纯事后描述）"),
    # ★ 2026-11-08（盯盘计划 G11c）：持仓当晚公告/事件夜报——东财逐股新闻（既有源）
    #   × 持仓码关键词筛选；幂等 portfolio_alert_log(rule='news')。
    "holdings_news_digest": (task_holdings_news_digest, "持仓公告夜报（G11c，事实陈述）"),
    # ★ 2026-10-10（P2-1）：指数日内分时路径归档 —— 与 lhb 同属"盘后数据同步"类，紧随其后。
    #   为什么必须进日批：分时**只有当日**（时钟属性），不每天归档就永远没有日内历史。
    "intraday_path": (task_intraday_path, "指数分时路径归档（日内研究底座）"),
    # ★ 2026-11-28：题材轮动日增量 —— /rotation 页提示"等日批落库"，但此前**没有这个任务**
    "topic_rotation": (task_topic_rotation, "题材轮动当日落库（/rotation 数据底座）"),
    # ★ 2026-12-13：高置信候选 → 候选池盯盘（必须排在 topic_rotation 之后）
    "watch_rotation": (task_watch_rotation, "候选池盯盘同步（高置信候选 T+3 到期移出）"),
    # ★ 2026-12-20（P1）：候选策略影子台账（只观察，不进决策链；写 candidate_lab_shadow）
    "candidate_lab_shadow": (task_candidate_lab_shadow,
                             "P1 候选策略影子台账（每日记录选股+回填，只观察）"),
    # ★ 2026-12-20（P2）：候选策略纸面组合（只交易 P1 GO 策略，独立虚拟账户+G1~G4）
    "candidate_lab_paper": (task_candidate_lab_paper,
                            "P2 候选策略纸面组合（仅 GO 策略建仓，只观察）"),
    # ★ 2026-12-20：消息映射 flow_top5 独立前瞻影子（预登记；只观察，不进决策链）
    "jin10_map_shadow": (task_jin10_map_shadow,
                         "消息映射主力净流入Top5 前瞻影子（预登记，只观察）"),
    # ★ 2026-10-10（P2-2）：盈利承压监测清单（滞胀 → 盈利端）—— 纯只读分析，
    #   排进"周期性复核"区（在 data_gap 之前）；每日跑但**只在周五推企微**（周度摘要）。
    "earnings_pressure": (task_earnings_pressure, "盈利承压监测清单（监测口径，非信号）"),
    # ★ 2026-10-11：日期键卫生兜底闸 —— 清理"假日键错位行"（运行日/交易日两派问题）。
    #   排 data_gap 之后（看得到本轮全部写入的最终状态）；只删重复、孤儿只报告。
    "data_hygiene": (task_data_hygiene, "日期键卫生兜底（清假日键错位行）"),
    # ★ 2026-09-09 迁入：原 Render 周一 04:30 循环被只读模式关闭；任务内部
    #   判定仅周一执行，其余交易日秒过
    "zz_finance": (task_zz_finance, "财报扩展周同步（仅周一）"),
    # ★ 2026-09-21 新增：数据积累型（时钟属性——晚一天少一天历史）+ zzshare 影子验证载体。
    #   幂等靠 zz_daily_snapshots.date 主键；分析开发等 10 月体检收口（盘点文档 §7）。
    "zz_daily": (task_zz_daily, "zzshare 每日数据积累（情绪/连板/涨停归因快照）"),
    # ★ 2026-09-11 迁入：原 Render 周五循环被只读模式关闭 → 回测中心停在 09-05。
    #   任务内部判定仅周五执行，其余交易日秒过。
    "weekly_report": (task_weekly_report, "周度回测报告（仅周五，落库+推送）"),
    # ★ 2026-09-20 新增：子指标因子体检周期化（体检报告 §建议5）。
    #   任务内部判定「本月是否已体检」，其余交易日秒过；排在周期报告之后。
    "subfactor_ic": (task_subfactor_ic, "子指标因子体检（仅每月首个交易日）"),
    # ★ 2026-09-30：预登记验证脚本的月度自动复核 —— 此前三个脚本**全项目无调用方**，
    #   "样本是时钟"意味着"样本够了没人跑 = 白等"。结果落 report_store 复用 _monthly_due 幂等。
    "verify_monthly": (task_verify_monthly, "预登记验证月度复核（闸门/板块动量/E2）"),
    # ★ 2026-09-30（P0）：数据底座断档自检 + 板块快照自愈。排在所有**数据写入**任务
    #   之后、LLM 类日报之前 —— 看得到本轮全部写入的最终状态，又不被慢任务拖累。
    #   ⚠️ 这是"防止数据静默缺日"的兜底闸（本次 plate_daily_zz 断档 5 天没人发现）。
    "data_gap": (task_data_gap, "数据底座断档自检 + 板块快照自愈"),
    # ★ 2026-12-20：节假日表跨年自检（调度器 `calendar_coverage_loop` 的日批兜底；共用去重键）。
    #   纯本地计算，表覆盖正常时零 IO；缺年份时每个 (年份, 阶段) 至多推一条企微。
    "calendar_coverage": (task_calendar_coverage, "节假日表覆盖自检（跨年告警，每年份至多两条）"),
    # ★★ 2026-10-26 合并：市场观察器三合一（拥挤赛道 / 指数关键位 / AI 硬件篮子）。
    #   三者同为纯只读观察器、失败不抛；合并省 2 个排单位与 2 处失败分支。
    #   ⚠️ 关键位结果被 scenario_watch 二次消费 ⇒ 必须排在它之前（见 DEFAULT_ORDER）。
    "market_observers": (task_market_observers, "市场观察器（拥挤赛道/关键位/AI篮子）"),
    # ★ 2026-10-25 新增（eypai 溯源调研）：两融/期指基差/中美利差 每日落库——
    #   实时链路早已有（金十两融 + macro 面板），补的是历史序列；fail-open。
    "liquidity_watch": (task_liquidity_watch, "流动性三件套日度落库（两融/基差/利差）"),
    "scenario_watch": (task_scenario_watch, "磨底2.0推演证伪记分卡"),
    # ★★ 2026-11-22：用户登记的推演 → 每日确定性对照 + LLM 修正（每天 1 次 LLM）
    "thesis_review": (task_thesis_review, "推演登记每日复盘（对照+LLM修正）"),
    # ★ 2026-12-06：LLM 起草次日推演（读当日三段复盘 ⇒ 必须排在 daily_report 之后）
    "thesis_draft": (task_thesis_draft, "推演自动起草（LLM读三段复盘→待确认草稿）"),
    # ★★ 2026-10-26 合并：政策/国家队证据链三合一（ETF 份额 → 增持公告 → 市场底清单）。
    #   三者本是"证据 → 清单"的一条链，靠注释维持顺序不可靠 ⇒ 顺序改由代码保证。
    "policy_watch": (task_policy_watch, "政策链（ETF份额→增持公告→市场底清单）"),
    # ★ 2026-12-27：判断台账（4 个「L0 全缺」判断补最小闭环：留档 + 事后对账；
    #   纯记账不改决策链）。排在 market_observers/policy_watch 之后（observer_digest 读其产物）。
    "judgment_ledger": (task_judgment_ledger, "判断台账（留档+事后对账：出场/分级/观察器/铜裁决）"),
    "daily_report": (task_daily_report, "每日日报"),
    # ★ 2026-09-12 新增：交易员决策简报（盘后）+ 企微推送 —— 此前只有前端按需生成，
    #   是 TRADER_WORKFLOW Phase 1 的收尾项。依赖前面全部任务产出，排在最后。
    "trader_brief": (task_trader_brief, "交易员决策简报（盘后，幂等+企微推送）"),
    # ★ 2026-09-24 新增：数据库保留期清理（Supabase 500MB 治理）——**排最后**，
    #   在所有写入任务之后跑（清理不该与写入竞争）。只清「读取点只读最新」的表，
    #   ⚠️ 反直觉：保留期是"先涨到上限再平"，天数宁短勿长（详见 app/db_retention.py）。
    "retention": (task_retention, "数据库保留期清理（Supabase 500MB 治理）"),
    # ★ 2026-10-25 新增：每日数据库流量（egress）归因快照 —— 只读 pg_stat_* 计数器，
    #   写两张小表（各 100~300 行）。第二天 diff 即知"昨天哪条 SQL 最贵"。
    #   排在 retention 之后：不参与任何清理/写入竞争，纯观测。
    "egress_report": (task_egress_report, "数据库流量归因快照（只读计数器）"),
}
DEFAULT_ORDER = ["backfill",
                 # ★ 2026-10-26：紧凑收盘列（closes61）维护——排在 backfill 之后
                 #   （新 bar 已入库）；常态 0 行，历史行一次性补齐。
                 "kline_closes",
                 "market_regime", "regime_alert",
                 # ★★ 2026-12-13：E2 漏推兜底（读 market_events 快照，回看 5 自然日）
                 "event_alert_backfill",
                 "mainflow", "market_snapshot",
                 "eq_anchor",
                 "calendar",
                 # ★ 2026-10-24（BK-47 补漏）：risk_calendar 曾注册于 TASKS 却漏进本清单
                 #   ⇒ 生产唯一路径 --tasks all 从不执行，限售解禁底座静默断档
                 #   （与 market_regime 09-08 断档同型）。位置按 TASKS 注释意图：紧跟 calendar。
                 "risk_calendar",
                 "mainforce_state", "gate_snapshot", "entry_log",
                 # ★ 2026-10-26 合并：扫描+验证+报告合成一个排单位（原两个任务名保留为别名）
                 "sector_snapshot", "strategy_scan", "contradiction",
                 "score_snapshot", "mainline",
                 # ★ 2026-10-30：金十每日汇总紧跟 news_snapshot（同为"消息面采集"）。
                #   外呼型任务，失败不抛（见 task_jin10_tidy）。
                #   2026-11-08：6 栏目 + 日期分档 ⇒ 日常 32 请求（原 4 栏 28）。
                "news_snapshot", "jin10_tidy",
                # ★ 2026-11-05：人物讲话与 jin10_tidy 同源同 token，紧跟其后跑。
                "people_watch",
                # ★ 2026-11-07：政策定调账本读 flash_news（scheduler 盘中已写）+
                #   jin10_tidy（上面任务刚写）⇒ 必须排在 jin10_tidy 之后。
                "policy_tone_watch",
                # ★ 2026-12-20：金十 AI 解读→个股映射已移到 scheduler 的
                #   `jin10_stock_map_loop`（交易日 09:10 起），不再占用日批排单位。
                # ★ 2026-10-30：滞胀档依赖 macro_daily 当日快照 ⇒ 排在消息面采集之后
                "stagflation",
                # ★ 2026-10-31：Thesis Tracker 证据快照（同依赖 macro_daily，紧排其后）
                "thesis_evidence",
                # ★ 证据采集之后裁决（v1 虽读 macro_daily，但语义上证据先于裁决）
                "thesis_resolve",
                # ★ 2026-11-07：宏观分类**读 thesis_evidence 当日快照** ⇒ 必须紧跟其后。
                #   排在前面会读不到当日证据，静默回退到前一日（不崩，但慢一天）。
                "macro_class",
                # ★ 2026-11-08：萨姆规则刷新（月度失业率，1 请求/天）。
                #   与 macro_class 同为宏观观察层，无数据依赖 ⇒ 紧跟其后。
                "sahm_refresh",
                # ★ 2026-11-08：L1 通胀层（核心PCE），同为金十日历口径，紧跟其后。
                "macro_inflation",
                # ★ 2026-11-08：价格类（CPI 中/美/欧 + 中国 PPI）——框架外补充，不参与 L1。
                "macro_cpi",
                # ★ 2026-11-08：FOMC 声明对比（L4 素材）——排在价格类之后，
                #   与其他宏观观察同段，无数据依赖。
                "fomc_statement",
                "sector_strength",
                 # ★ 2026-10-26 合并：三个观察器（拥挤赛道/指数关键位/AI篮子）
                 #   ⚠️ 必须排在 scenario_watch 之前（它二次消费关键位结果）
                 "market_observers",
                 "liquidity_watch",
                 "rank_live", "sector_linkage",
                 "shadow_rank", "shadow_defensive", "pattern_launch_scan",
                # ★ 2026-10-25 补排单（BK-47 同类错配，被 daily_batch 自检抓住）：
                #   宽防御组名单（方案 A，对照用）。只读候选 K 线、写小表，
                #   与 shadow_defensive 同批即可；漏排会导致名单永远停在手跑那天。
                "defensive_group",
                 "backtest_preheat",
                 # ★★ 2026-11-08 修正（审查发现）：`uplimit_reason` 读 `zz_daily_snapshots`
                 #   的**当日 payload**（`_zz_payload` 第一条 SQL），必须排在 `zz_daily` 之后。
                 #   原位置写在 zz_daily 之前 ⇒ 读到空 payload ⇒ 涨停归类永远 0 只，且不报错
                 #   （静默失效：日志显示"涨停归类: 0 只"，看起来像当天没涨停股）。
                 "lhb", "holdings_lhb_digest", "holdings_news_digest", "intraday_path",
                 # ★ 2026-11-28：题材轮动（3 次 zzshare 请求 / ~2 秒，紧随分时归档）
                 "topic_rotation",
                 "zz_finance", "zz_daily",
                 "uplimit_reason",
                 "weekly_report", "subfactor_ic",
                 "verify_monthly", "earnings_pressure", "data_gap",
                 # ★ 2026-12-20：节假日表跨年自检（零依赖、零 IO；缺年份才推企微）
                 "calendar_coverage",
                 "data_hygiene",
                 # ★ 2026-10-26：选股事实宽表（选股工作台数据底座——读当日全部产物表合成，零外呼）
    "stock_facts_wide",
                 # ★ 2026-12-26：Top50×建仓计划影子选票（pick_signals 只记账；紧随 facts）
                 "top50_tbuild_shadow",
                 # ★ 2026-12-26：战法定制影子选票（D3 三闸；前置 strategy_scan/facts 均已就位）
                 "strategy_custom_shadow",
                # ★★ 2026-12-15 修正：候选池盯盘同步**不能只排在 topic_rotation 之后** ——
                #   `rotation_candidates.constituents(day)` 读 `stock_facts_wide` 当日的
                #   chg_pct/phase。12-14 实测：watch_rotation 19:35 跑，stock_facts_wide
                #   19:41 才写 ⇒ 用了前一天行情算出 6 只错误高置信候选（"今日的进不去"）。
                #   ⇒ 必须排在 stock_facts_wide 之后（依赖：topic_rotation + facts）。
                "watch_rotation",
                # ★ 2026-12-20（P1）：候选策略影子台账 —— 依赖 strategy_results（strategy_scan）
                #   + stock_facts_wide（评分/资金特征）⇒ 必须排在两者之后。
                "candidate_lab_shadow",
                # ★ 2026-12-20（P2）：纸面组合必须排在影子台账之后（当日选股已冻结）。
                "candidate_lab_paper",
                # ★ 2026-12-20：消息映射 flow_top5 独立前瞻影子（预登记）—— 依赖 backfill（当日行情）
                #   与前一晚的 stock_facts_wide；映射由 scheduler 09:10 生成。只观察，不进决策链。
                "jin10_map_shadow",
                # ★ 2026-10-26 合并：政策链（ETF份额→增持公告→市场底清单）一个排单位。
                #   位置不变（intraday_path 之后、daily_report 之前），链内顺序由代码保证。
                "policy_watch",
                 "scenario_watch",
                # ★ 2026-12-27：判断台账（留档+事后对账）——依赖 market_observers（区间/拥挤/
                #   关键位）与 policy_watch（市场底清单）当日产物 ⇒ 必须排在它们之后。
                #   exit_advice 那份读 portfolio_radar，无当日数据依赖。
                "judgment_ledger",
                # ★ 2026-11-22：推演复盘（依赖上面的成交额/情绪/关键位，且要 1 次 LLM
                #   ⇒ 排在 daily_report 之前，避免与日报抢 provider 配额）
                "thesis_review",
                # ★★★ 2026-12-10 修正（用户："草稿在哪里？" ⇒ 查库发现 thesis_drafts 恒空）：
                #   12-06 原把 thesis_draft 排在 `daily_report` **之后**，理由是
                #   "daily_report 才生成当日三段复盘"。**这个判断是错的** ——
                #   三段复盘由 `flash/scheduler` 盘中生成（09:10 / 11:33 / 15:04），
                #   与 daily_report 无关。排在重 LLM 任务之后 ⇒ 配额被烧光 ⇒
                #   LLM 限流 ⇒ task 返回 WARN ⇒ 日批把 WARN 当成功 ⇒ 草稿静默不生成。
                #   ⇒ 与 `thesis_review` 相邻（都用 LLM 读三段复盘），且在 daily_report 之前。
                "thesis_draft",
                 "daily_report",
                 "trader_brief", "retention", "egress_report",
                 # ★★ 2026-11-04：老缺口回填排最后 —— 实测 3440s（57 分钟）且不产当日
                 #   刚需数据，绝不能再占着 [1] 的位置把后面 48 个任务压住。
                 "defect_replay",
                 "backfill_rest"]

# ★★ 2026-10-26：**别名任务**（只注册、不进默认排单）。
#   合并后前端仍有"单步重算"按钮按旧任务名调用（如 `ContradictionsView` 的
#   contradiction_scan / contradiction_report）⇒ 保留旧名做单步入口，
#   但**不能**再排进 DEFAULT_ORDER（否则又变回两次计算）。
ALIAS_TASKS = {
    "contradiction_scan": (task_contradiction_scan, "〔别名〕矛盾扫描（单步）"),
    "contradiction_report": (task_contradiction_report, "〔别名〕矛盾报告（单步）"),
    # 三个观察器/政策单步（排查用；正常由 market_observers / policy_watch 编排）
    "crowding_watch": (task_crowding_watch, "〔别名〕拥挤赛道（单步）"),
    "key_level_watch": (task_key_level_watch, "〔别名〕指数关键位（单步）"),
    "ai_basket_watch": (task_ai_basket_watch, "〔别名〕AI 硬件篮子（单步）"),
    "range_watch": (task_range_watch, "〔别名〕震荡区间（单步）"),
    "etf_share_watch": (task_etf_share_watch, "〔别名〕宽基 ETF 份额（单步）"),
    "policy_announcement_watch": (task_policy_announcement_watch, "〔别名〕增持公告（单步）"),
    "policy_bottom_watch": (task_policy_bottom_watch, "〔别名〕市场底清单（单步）"),
    # ★★ 2026-12-02：历史回灌（手动/一次性）—— 不排默认日批，见函数注释
    "signal_backfill": (task_signal_backfill, "〔别名〕盯盘信号历史回灌"),
    # ★ 2026-12-02：盘前研判判据的预测力检验（手动/定期）
    "premarket_validate": (task_premarket_validate, "〔别名〕盘前研判 score 检验"),
}
TASKS.update(ALIAS_TASKS)

# ★ 2026-10-24 加固（docs/BACKLOG.md BK-47 的机制化）：TASKS 与 DEFAULT_ORDER 必须一一对应。
#   模块级断言 ⇒ 任何 import（含 --list / CI）都立即暴露错配，而不是等日批跑完才发现断档。
_MISSING = sorted(set(TASKS) - set(DEFAULT_ORDER) - set(ALIAS_TASKS))
_EXTRA = sorted(set(DEFAULT_ORDER) - set(TASKS))
assert not _MISSING and not _EXTRA, (
    "TASKS/DEFAULT_ORDER 错配：仅注册未排单=" + str(_MISSING)
    + " / 排单但无任务=" + str(_EXTRA)
    + " —— 新任务必须同时登记 TASKS 与 DEFAULT_ORDER（BK-47：risk_calendar 曾漏排单静默断档）")
_DUP_ORDER = sorted({k for k in DEFAULT_ORDER if DEFAULT_ORDER.count(k) > 1})
assert not _DUP_ORDER, "DEFAULT_ORDER 重复项：" + str(_DUP_ORDER)

# ★★ 2026-10-26（用户："优化简化日批"）：**核心 / 附加 分层**。
#   动机：50 个任务串行 ~70 分钟，任一上游抖动（如 10-26 行情缓存为空）就让整批
#   变"半成品日"，而且**观察器/周月任务**失败会把整批判红、掩盖真正要紧的缺榜。
#   用法：`--tasks core`（当日数据底座 + 报表，失败=当天真的不可用）、
#         `--tasks extra`（观察器/周月/推送，失败只影响该功能）、`all`（默认，全跑）。
CORE_TASKS = [
    "backfill", "kline_closes",            # 行情回填（所有计算的前提）
    "market_regime",                       # 市况（评分权重/闸门都依赖）
    "mainflow", "market_snapshot",         # 资金流 + 收盘定稿
    "eq_anchor",                            # 等权锚（防御门控）
    "mainforce_state", "gate_snapshot",     # 主力行为 + 买入闸门
    "entry_log",
    "sector_snapshot", "sector_strength",   # 板块
    "strategy_scan",                        # 战法扫描（strategy_results）
    "score_snapshot",
    "rank_live",                            # 精算榜（下游一大批依赖）
    "shadow_rank", "shadow_defensive", "defensive_group",
    "lhb", "intraday_path", "zz_daily",     # 时钟属性：晚一天少一天历史
    "stock_facts_wide",                     # 选股工作台底座
    "daily_report", "trader_brief",         # 报表/推送
    "retention",                            # 数据库治理（放最后）
]
EXTRA_TASKS = [t for t in DEFAULT_ORDER if t not in set(CORE_TASKS)]
_UNKNOWN_CORE = [t for t in CORE_TASKS if t not in TASKS]
assert not _UNKNOWN_CORE, "CORE_TASKS 含未注册任务：" + str(_UNKNOWN_CORE)


def ensure_quotes(attempts: int = 3, min_codes: int = 1000):
    """★ 拉一次全市场行情 → 写进 tencent._cache，后续所有任务共享（不再各自拉）。

    ★★ 2026-10-26（10-26 日批事故：`rank_live` 报"行情缓存为空"、后续任务产出半成品日）：
      旧实现**只试一次、不校验结果**，异常被 `main()` 吞掉后仍继续跑 50 个任务 ⇒
      当日精算榜/闸门/快照/宽表全缺，只在 [25/50] 处报一句 RuntimeError。
      现在：
        · 最多 `attempts` 次（30/60/120s 退避）——上游 WAF/网络抖动常是分钟级恢复；
        · **成功门槛 = ≥ min_codes 只**（默认 1000）——"返回不抛但 0 只"同样算失败；
        · 仍不达标 **抛异常**，由 `main()` 中止（`--allow-no-quotes` 才放行）。
      宁可整批失败退出，也不产出"缺榜的一天"：缺一天立刻就看见，缺几个数字没人发现。
    """
    from app.tencent import _cache, refresh_all_stocks
    have = len(_cache.get("stocks") or {})
    if have >= min_codes:
        print(f"  行情缓存已有 {have} 只，跳过刷新")
        return
    last = have
    for i in range(1, attempts + 1):
        print(f"  刷新全市场行情（第 {i}/{attempts} 次）...")
        t0 = time.time()
        try:
            refresh_all_stocks()
        except Exception as e:
            print(f"  ⚠️ 第 {i} 次刷新异常: {str(e)[:120]}")   # ASCII（铁律⑥）
        last = len(_cache.get("stocks") or {})
        print(f"  行情就绪: {last} 只（耗时 {time.time() - t0:.0f}s）")
        if last >= min_codes:
            return
        if i < attempts:
            wait = 30 * (2 ** (i - 1))
            print(f"  行情仅 {last} 只（门槛 {min_codes}），{wait}s 后重试")
            time.sleep(wait)
    raise RuntimeError(
        f"全市场行情刷新失败：仅 {last} 只（门槛 {min_codes}），已重试 {attempts} 次"
        f" —— 上游（腾讯）限流/WAF 或 runner 出网异常；请间隔 30~60 分钟重跑，勿连续猛试")


def ensure_pack_fresh(max_wait_min: float):
    """★ 校验数据包日期，避免日批跑在昨天的包上。

    daily-batch 排在 backend-pack 之后 30 分钟，但后端包要拉 2081 只×749 根
    + 算指标 + 发布 Pages。若它延迟，日批就会拿着昨天的包跑战法扫描 →
    信号日期错位（且静默，不易发现）。这里等包更新到「**此刻本应可用**」为止。

    ★ 2026-09-19 改造：判据从「北京**自然日**」换成
      `pack_source._latest_available_pack_day()`（**交易日历感知 + 22:00 时间分界**）。

      原实现 `want = 北京今天的 YYYYMMDD` 只在「当天 19:00 包发布之后」成立：
      **0:00~19:00 之间跑（凌晨补跑 / 白天补跑）永远 `want=今天` vs `包=昨天`**
      ⇒ 白等 `--max-wait`（默认 30 分钟）、每 3 分钟 `redownload()` 重下一次 127MB 包，
        最后打 `::error::` 却**因返回值未被调用方使用而继续跑**（2026-09-19 凌晨实测踩到）。
      更糟的是它按**自然日**算：遇到**周末/长假**（中秋 9-25~9-27、国庆 10-01~10-07）
      同样永远等不到——**休市日根本不会生成新包**。

      新判据与读侧 `pack_source._is_stale()` / `_pack_outdated()` **完全同源**，
      三处判定终于一致：
        · 交易日 22:00 之后 → 当天（包已发布）
        · 其余情况        → 上一个交易日（跳过周末 + `rules.HOLIDAYS`，带自然日兜底）
      ★ 显式传北京时区：`_latest_available_pack_day()` 默认用 `datetime.now()`，
        在 UTC 环境（Actions / Render）会整体差一天。
      ★ 用 `got >= want` 而非 `==`：包比预期更新时也算通过（原 `==` 会误杀）。
    """
    import app.pack_source as ps
    from app.flash.rules import beijing_now

    want = ps._latest_available_pack_day(beijing_now())
    # ★★ 2026-09-23 新增第二判据：除「此刻本应可用的**下限**」(want) 外，还必须对照
    #   「**本轮应处理的交易日**」(need) —— need 与 `_batch_trading_day()` 同源
    #   （`rules.latest_completed_trading_day()`，15:00 分界）。
    #
    #   为什么两个都要：两者在 **15:00~22:00** 窗口会**分开** ——
    #     · want = 上一交易日（保守下限：包 19:00 才开始构建、~20:43 才发布；判早了会让
    #       读侧 `_is_stale()` 判陈旧 ⇒ 所有 K 线/指标读取**回退查 Supabase**，
    #       实测单日近 600MB egress ⇒ 宁可多半天用旧包）
    #     · need = 当天（15:00 后当天已收盘，数据侧**就应该**处理它）
    #   ⇒ 若此刻包尚未发布，则 got = 上一交易日：旧判据 `got >= want` **放行** ⇒ 日批
    #     用**昨天的 K 线**算「今天」的信号（`scan_date` 记为 need=今天）⇒ **日期与数据
    #     脱钩且静默**（`task_strategy_scan` 的即时对账也查不出 —— 它比的是 scan_date vs
    #     期望，而写进去的确实是 need）。
    #   ★ 实例（2026-09-23 **自动日批**实测撞到）：当日 backend-pack **20:00 左右即成功**
    #     并推 gh-pages，日批由 `workflow_run` **立即接棒**、日志时间戳显示 **20:01:09**
    #     开始下载包 ⇒ 却拿到 got=2026-09-22。日志「校验通过: 2026-09-22（此刻应可用
    #     2026-09-22）」两值相等、**看起来完全正常**。
    #     归因（已排除"包内容没更新"）：包内 `pack_date` 由生成脚本按 `datetime.now()`
    #     （Actions = UTC）写入，19:00 北京 = 11:00 UTC ⇒ 当日写出的就是 20260923；
    #     ⇒ 拿到 9-22 只能是**文件层面的旧包** —— 即 `pack_source` 已记录过的已知现象：
    #     「Pages 站点部署/CDN 有 **1~2 分钟空窗**，本地包 mtime 新鲜但内容是旧的」。
    #   ⚠️ 这条比"人工跑早了"更值得警惕：**自动日批紧贴 backend-pack 触发（差 0~2 分钟），
    #     天然游走在空窗边缘**（平时靠 daily-batch 启动 + checkout + 安装依赖那几分钟开销
    #     侥幸躲过，今天没躲过）⇒ 不能指望"晚点跑"，必须靠判据兜住。
    #   ✓ 本函数的等待逻辑（每 3 分钟 `redownload()`，最长 `--max-wait` 30 分钟）**恰好
    #     覆盖该空窗**：判据不过 ⇒ 重下 ⇒ 1~2 分钟后即拿到新包 ⇒ 自动通过，无需人工介入。
    #   恒有 need >= want（22:00 后两者相等；15:00~22:00 need 更晚；15:00 前与休市日
    #   两者相等）⇒ 直接用更严格的 `got >= need` 作唯一放行条件。
    need = _batch_trading_day()
    deadline = time.time() + max(0, max_wait_min) * 60
    while True:
        try:
            got = ps._parse_pack_date(ps._pack_date())
        except Exception as e:
            print(f"  读取数据包日期失败: {e}")
            got = None
        if got is not None and got >= need:
            print(f"  数据包日期校验通过: {got}（此刻应可用 {want}；本轮应处理交易日 {need}）")
            return True
        if got is not None and got >= want and got < need:
            print(f"  ⚠️ 数据包 {got} 落后于本轮应处理交易日 {need}（下限 {want} 已满足）"
                  f"——后端包 19:00 开始构建、约 20:43 才发布，此刻应仍在构建/未发布")
        if time.time() >= deadline:
            print(f"::error::数据包仍为 {got}（本轮应处理交易日 {need}）——后端包可能失败或延迟。"
                  f"**中止日批**：继续跑会用 {got} 的 K 线算出 scan_date={need} 的信号，"
                  f"日期与数据脱钩且静默。请检查 backend-pack workflow，就绪后重跑"
                  f"（确需强行继续：--no-pack-check）")
            return False
        print(f"  数据包日期 {got} < 应处理交易日 {need}，3 分钟后强制重下重试"
              f"（Pages 站点部署/CDN 有 1~2 分钟空窗，本地包 mtime 新鲜但内容是旧的）…")
        time.sleep(180)
        # ★ 必须强制重下（2026-09-10 事故）：只置 _ready_checked 不够——_ensure_ready
        #   用 _db_fresh()（文件 mtime）判新鲜，刚下载过的包永远算"新鲜"→ 重试 10 次
        #   一次都不会再下载，30 分钟白等，最终拿着昨天的包跑完全程。
        try:
            ps.redownload()
        except Exception as e:
            print(f"  强制重下数据包失败: {e}")


def _ensure_batch_runs():
    """日批**自己的**完成标记表（只由本脚本写）。"""
    from app.database import db
    db.execute("""
        CREATE TABLE IF NOT EXISTS batch_runs (
            data_day TEXT PRIMARY KEY,
            finished_at TEXT,
            n_ok INTEGER,
            n_fail INTEGER,
            source TEXT
        )
    """)
    # ★★★ 2026-12-05（用户：\"12-04 19:06 的战法失败，但第二天重新全跑，
    #   流量消耗翻倍，只对失败的进行重跑即可\"）：
    #   原表只存 n_fail，**不存\"哪些失败了\"** ⇒ 失败后没有可续跑的清单，
    #   下一次触发只能整批重来（50+ 任务 ≈ 47 分钟 + 一轮全量取数）。
    #   ⇒ 补 `failed_tasks`（逗号分隔任务名）/ `total`（本次应跑任务数）：
    #     下次触发时若 `n_fail>0` 且有清单，就**只跑这些**。
    #   ⚠️ `ADD COLUMN IF NOT EXISTS` 是 PG 9.6+ 语法；老库/其他后端可能不支持
    #     ⇒ 失败静默（列补不上也不该拦住日批，只是退化成原来的全量重跑）。
    for _col, _ddl in (
        ("failed_tasks",
         "ALTER TABLE batch_runs ADD COLUMN IF NOT EXISTS failed_tasks TEXT"),
        ("total",
         "ALTER TABLE batch_runs ADD COLUMN IF NOT EXISTS total INTEGER"),
    ):
        try:
            db.execute(_ddl)
        except Exception as _e:
            print(f"  [batch_runs] 补列 {_col} 失败（忽略）: {str(_e)[:60]}")


def _batch_already_done(day: str) -> bool:
    """该数据日是否**已完成过一次全量日批**（只认 `batch_runs`，由本脚本收尾时写入）。

    ★★ 2026-10-19 事故（**第一版守卫写错，当场吃掉当天日批**）：
      第一版拿 `daily_reports` 是否已有该日来判"日批已完成"。但 **Render 的日报兜底 loop
      在 19:30 就写了一条 `date=10-19` 的日报**（早于日批 20:17）⇒ 20:17 的日批被整批跳过。
      实测后果：10-19 除了那条 19:31 的日报，**`market_snapshot` / `contradictions` /
      `gate_snapshot_history` 全部停在 10-16** ⇒ "今天根本没跑"。
      ⇒ 判据必须用**只有日批会写**的表；`daily_reports` 有多个写入方（Render loop / 日批），
        拿它当"批次完成"标志是错的。

    ★ 本条守卫要解决的**原始**问题（别删）：
      `backend-pack.yml` 的兜底 `schedule: 0 14 * * 1-5`（UTC = 北京 22:00）常被 GitHub
      延迟 3~4 小时到次日 **01:50** 才启动；guard 判"今天已跑"而**秒跳过**（run 0 分钟），
      但 run 结论仍 `success` ⇒ `workflow_run: completed` 又把 daily-batch 全量拉起跑第二遍
      （实测 10-17 01:50→03:25，白烧 1.5h + LLM 重跑，并把当天产物时间戳改写成凌晨）。
    """
    try:
        _ensure_batch_runs()
        from app.database import db
        r = db.fetch_one(
            "SELECT 1 AS x FROM batch_runs WHERE data_day = %s AND COALESCE(n_fail, 0) = 0",
            (day,))
        return bool(r)
    except Exception:
        return False        # 查不到 ⇒ **不拦**（宁可多跑一次，不能因判据故障漏跑）


def _mark_batch_done(day: str, n_ok: int, n_fail: int = 0,
                     failed_tasks=None, total=None) -> None:
    """全量日批跑完就写标记 —— **成功和失败都写**。

    ★★★ 2026-12-05（用户：\"12-04 19:06 的战法失败，但第二天重新全跑，
      流量消耗翻倍，只对失败的进行重跑即可\"）：
      原来是「只在全成功时写」，失败连记录都没有 ⇒ 下一次触发只能整批重来。
      ⇒ 改成**失败也写**，把失败任务名落库，供下次增量重跑。
      ⚠️ 守卫语义不变：`_batch_already_done` 仍然只认 `n_fail = 0`
        ⇒ 「有失败 ⇒ 不算完成」这条守恒没动，只是多了个可续跑的清单。
    """
    try:
        _ensure_batch_runs()
        from app.database import db
        db.upsert("batch_runs", {
            "data_day": str(day)[:10],
            "finished_at": datetime.now().isoformat(),
            "n_ok": int(n_ok), "n_fail": int(n_fail),
            "source": "daily_batch",
            "failed_tasks": ",".join(failed_tasks or []) or None,
            "total": int(total) if total is not None else None,
        }, conflict_columns=["data_day"])
    except Exception as e:
        print(f"  [batch_runs] 写批记录失败（忽略）: {e}")


def _failed_tasks_of(day: str):
    """读该数据日**上次失败的**任务名（无记录/已完成 ⇒ `[]`）。"""
    try:
        _ensure_batch_runs()
        from app.database import db
        r = db.fetch_one(
            "SELECT failed_tasks, n_fail FROM batch_runs WHERE data_day = %s",
            (str(day)[:10],))
        if not r:
            return []
        raw = str((r or {}).get("failed_tasks") or "").strip()
        if not raw:
            return []
        return [x.strip() for x in raw.split(",")
                if x.strip() and x.strip() in TASKS]
    except Exception as e:
        print(f"  [batch_runs] 读失败清单出错（按全量处理）: {str(e)[:60]}")
        return []


def main():
    ap = argparse.ArgumentParser(description="日批合并（唯一计算入口）")
    ap.add_argument("--tasks", default="all",
                    help="逗号分隔的任务名，或 all")
    ap.add_argument("--force", action="store_true",
                    help="忽略'当日已完成'标记，强制重跑")
    ap.add_argument("--no-quotes", action="store_true",
                    help="跳过全市场行情刷新（调试用）")
    # ★★ 2026-10-26：行情未就绪时**默认中止整批**。确认要用残缺行情跑（例如只补非行情类任务）
    #   时才加这个开关——它会让 rank_live 等任务产出空/半成品数据。
    ap.add_argument("--allow-no-quotes", action="store_true",
                    help="行情刷新失败也继续（危险：会产出缺榜的半成品日）")
    ap.add_argument("--task-timeout", type=int, default=1800,
                    help="单任务超时秒数（默认 1800；0=不限制；仅 POSIX 生效）")
    ap.add_argument("--no-pack-check", action="store_true",
                    help="跳过数据包日期校验（调试用）")
    ap.add_argument("--max-wait", type=float, default=30,
                    help="等待数据包更新到今天的最长分钟数（默认 30）")
    ap.add_argument("--list", action="store_true", help="列出所有任务")
    # ★★★ 2026-12-05（用户：\"18:06 的战法失败，但第二天重新全跑，流量消耗翻倍，
    #   只对失败的进行重跑即可\"）：只重跑「上次失败的任务」。
    ap.add_argument("--resume", action="store_true",
                    help="只重跑上次失败的任务（读 batch_runs.failed_tasks）")
    args = ap.parse_args()

    if args.list:
        core = set(CORE_TASKS)
        for k in DEFAULT_ORDER:
            tag = "core " if k in core else "extra"
            print(f"  [{tag}] {k:<20} {TASKS[k][1]}")
        print(f"\n  默认排单 {len(DEFAULT_ORDER)} 个：core {len(CORE_TASKS)} / "
              f"extra {len(DEFAULT_ORDER) - len(CORE_TASKS)}"
              f"（--tasks core|extra 可分开跑）")
        if ALIAS_TASKS:
            print(f"  另注册别名 {len(ALIAS_TASKS)} 个（不参与 --tasks all，可单独触发）: "
                  f"{', '.join(ALIAS_TASKS)}")
        return 0

    load_env()
    # ★ 关键：所有数据读取走数据包，杜绝回源拉 K 线（WAF 根治）
    os.environ["DATA_SOURCE"] = "pack"

    # ★ 2026-09-14：关键开关生效值自检（审查文档 §5.5）——Actions 的
    #   daily-batch.yml 此前漏配业务开关（用代码默认值）就是漂移发生地，
    #   这里把生效值打进日批日志，与期望不符立即可见。
    try:
        from app.env_check import log_switch_report
        log_switch_report()
    except Exception as e:
        print(f"  [env_check] 自检失败（不影响日批）: {e}")

    _sel = args.tasks.strip().lower()
    if _sel == "all":
        names = list(DEFAULT_ORDER)
    elif _sel == "core":
        names = [t for t in DEFAULT_ORDER if t in set(CORE_TASKS)]
    elif _sel == "extra":
        names = list(EXTRA_TASKS)
    else:
        names = [t.strip() for t in args.tasks.split(",") if t.strip()]
    unknown = [n for n in names if n not in TASKS]
    if unknown:
        print(f"::error::未知任务: {unknown}；可选: {list(TASKS)} 或 all/core/extra")
        return 2

    print(f"=== 日批合并 ===")
    print(f"  任务({len(names)}): {', '.join(names)}")
    print(f"  数据源: pack（backend-pack.db）  强制重跑: {args.force}"
          f"  单任务超时: {args.task_timeout or '不限'}s")

    # ★★ 2026-10-19：**同日重复触发守卫**（成因见 `_batch_already_done` 注释）。
    #   只拦"全量 + 自动触发(workflow_run) + 非 force"；手动 dispatch / 指定任务 / --force 照常跑。
    if (args.tasks.strip() == "all" and not args.force
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"):
        _d = _batch_trading_day().isoformat()
        if _batch_already_done(_d):
            print(f"⏭ 跳过本次触发：{_d} 的日批已完成（daily_reports 已存在）。"
                  "如需重跑请手动 dispatch 或加 --force。")
            return 0

    # ★★★ 2026-12-05（用户：\"12-04 19:06 的战法失败，但第二天重新全跑，
    #   流量消耗翻倍，只对失败的进行重跑即可\"）：
    #   **增量重跑** —— 上次跑过但有任务失败 ⇒ 本次只跑那几个。
    #   实测代价：全量 50+ 任务 ≈ 47 分钟 + 一轮全量取数（K线/资金流/榜单…），
    #   而失败通常只有 1~2 个任务（如 `strategy_scan` 被 WAF 拦），
    #   为它重跑全量等于白烧 45 分钟和一份配额。
    #   ⚠️ 触发条件刻意收紧，避免误伤：
    #     · 仅 `--tasks all`（显式点名任务时不干预）且非 `--force`
    #     · 仅「自动触发(workflow_run)」或「显式 --resume」
    #     · 必须有失败清单（`failed_tasks` 非空）
    #   手动 `--tasks all`（dispatch 不带 resume）仍按原样全量，行为不变。
    _resume_names = None
    if args.tasks.strip() == "all" and not args.force:
        _d_inc = _batch_trading_day().isoformat()
        _auto = os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
        if _auto or args.resume:
            _fails = _failed_tasks_of(_d_inc)
            if _fails:
                _skipped = [n for n in names if n not in _fails]
                print(f"\n♻️ 增量重跑：{_d_inc} 上次有 {len(_fails)} 个任务失败"
                      f"（共 {len(names)} 个）")
                print(f"   只跑: {', '.join(_fails)}")
                print(f"   跳过已成功的 {len(_skipped)} 个任务"
                      f"（要强制全量请加 --force）")
                _resume_names = _fails
                names = list(_fails)
            elif args.resume:
                print(f"\n♻️ --resume：{_d_inc} 没有失败记录 ⇒ 按全量执行")

    if not args.no_pack_check:
        print("\n[0] 校验数据包新鲜度...")
        # ★ 2026-09-23：**接住返回值并中止**。原实现丢弃返回值 ⇒ 校验失败也只是打个
        #   `::error::` 就继续跑（注释里 2026-09-19 已记这个"待修"，一直没修）——
        #   而"继续跑"意味着用旧包算出新日期的信号（脱钩且静默），比失败更糟。
        if not ensure_pack_fresh(args.max_wait):
            print("::error::数据包未就绪 ⇒ 中止日批（避免日期错位数据落库）。"
                  "等 backend-pack 完成后重跑，或确认无碍后加 --no-pack-check。")
            return 3

    try:
        if not args.no_quotes:
            print("\n[0] 准备共享行情...")
            ensure_quotes()
    except Exception as e:
        print(f"  ⚠️ 行情刷新失败: {e}")
        _notify(f"> 全市场行情刷新失败：{e}")
        # ★★ 2026-10-26：**默认中止**。旧行为是"继续跑 50 个任务"，结果 rank_live 挂掉、
        #   闸门/快照/宽表全空 ⇒ 一天的数据半成品，且只有一行 RuntimeError 留痕。
        #   要跑"不依赖行情"的少量任务（如 retention/egress_report）请显式加
        #   `--no-quotes` 或 `--allow-no-quotes`。
        if not (args.allow_no_quotes or args.no_quotes):
            print("::error::行情未就绪 ⇒ 中止本轮日批（避免产出缺榜的半成品日）。"
                  "确认要用残缺行情继续请加 --allow-no-quotes。")
            return 4

    # ★ 2026-10-26：单任务超时（POSIX 才有 SIGALRM；Windows 本地跑退化为不限）。
    #   目的：一个任务卡死（网络无超时/死循环）不至于吃掉 workflow 的 180 分钟上限。
    _tt = int(args.task_timeout or 0)
    _use_alarm = _tt > 0 and hasattr(signal, "SIGALRM")
    if _use_alarm:
        def _on_alarm(signum, frame):
            raise TimeoutError(f"单任务超时（>{_tt}s）")
        signal.signal(signal.SIGALRM, _on_alarm)

    ok_list, fail_list = [], []
    # ★★ 2026-12-05（用户：\"只对失败的进行重跑即可\"）：
    #   **悲观初始化** —— 开跑前先把「全部任务」写成失败清单，
    #   每成功一个就从清单里移除。
    #   目的：workflow 有 180 分钟上限，整批跑到一半被 kill 时
    #   收尾代码/except 都执行不到 ⇒ 失败清单丢失 ⇒ 下次只能全量重来。
    #   有了悲观初始化，被 kill 时清单里剩下的就是\"没跑完/失败\"的，
    #   下次增量重跑天然正确。
    #   ⚠️ 代价：每个任务成功一次 upsert（63 次 × 几十字节 ≈ 0.3s，可忽略）。
    _full_run = args.tasks.strip() == "all" or bool(_resume_names)
    _ok_names: set = set()
    if _full_run:
        try:
            _mark_batch_done(_batch_trading_day().isoformat(), 0,
                             n_fail=len(names), failed_tasks=list(names),
                             total=len(names))
            print(f"  [batch_runs] 已登记 {len(names)} 个待跑任务"
                  f"（中断后可增量续跑）")
        except Exception as _e0:
            print(f"  [batch_runs] 初始化失败（忽略）: {str(_e0)[:60]}")

    for i, name in enumerate(names, 1):
        fn, desc = TASKS[name]
        print(f"\n[{i}/{len(names)}] {desc}...", flush=True)
        t0 = time.time()
        try:
            if _use_alarm:
                signal.alarm(_tt)
            try:
                summary = fn()
            finally:
                if _use_alarm:
                    signal.alarm(0)
            cost = time.time() - t0
            # ★ 2026-12-05：**记任务名**（原来只记 desc）—— 失败清单要靠它续跑，
            #   desc 是中文展示文案，不能当任务键反查 TASKS。
            ok_list.append((name, desc, cost))
            print(f"  ✅ {desc} 完成（{cost:.0f}s）: {summary}", flush=True)
            # ★ 成功 ⇒ 从待跑清单移除（见循环前的「悲观初始化」注释）。
            _ok_names.add(name)
            if _full_run:
                try:
                    _mark_batch_done(
                        _batch_trading_day().isoformat(), len(_ok_names),
                        n_fail=len(names) - len(_ok_names),
                        failed_tasks=[n for n in names if n not in _ok_names],
                        total=len(names))
                except Exception as _e3:
                    print(f"  [batch_runs] 进度落库出错（忽略）: {str(_e3)[:60]}")
            # ★★ 2026-10-26（⑦ 推广 sync_meta）：每个任务**成功后**统一打版本号。
            #   key=任务名；note 以**数据日**开头（与 pattern_scan / mainflow / defensive_group
            #   同一约定：消费方 note[:10] 即数据日），后接结果摘要（截 160 字）。
            #   失败的任务**不写** ⇒ sync_meta 里该 key 保持上次成功值（"最后一次成功"语义）。
            #   代价 ≈ 每任务一次 10 字节 upsert；换来了"全产物新鲜度一张表可查"。
            try:
                from app import sync_meta as _sm
                _sm.touch(name, note=f"{_batch_trading_day().isoformat()} | {str(summary)[:160]}")
            except Exception as e:
                print(f"  [sync_meta] {name} 版本写入失败（不影响数据）: {str(e)[:80]}")
        except Exception as e:
            cost = time.time() - t0
            fail_list.append((name, desc, str(e)[:200]))
            print(f"  ❌ {desc} 失败（{cost:.0f}s）: {e}", flush=True)
            traceback.print_exc()
            # ★★ 2026-12-05：**失败即时落库**（不等循环结束）。
            #   原因：workflow 有 180 分钟上限，整批跑到一半被 kill 时，
            #   收尾处的 `_mark_batch_done` 根本执行不到 ⇒ 失败清单丢失 ⇒
            #   下次只能全量重跑（正是用户反馈的那个问题）。
            #   代价：每失败一次一次 upsert（几十字节），可忽略。
            try:
                if args.tasks.strip() == "all" or _resume_names:
                    # ★★★ 2026-12-05 审查修复：**必须与"成功落库"同一真值源**。
                    #   原来写 `failed_tasks=[_n for _n,_d,_e in fail_list]`（只含
                    #   **已失败**的），会漏掉"还没跑到"的任务：
                    #     t1 成功→清单=t2..t63 ✓ → t2 失败→清单被覆盖成 [t2] ✗
                    #     → 进程被 kill → 下次只重跑 t2，**t3..t63 永久漏跑**。
                    #   悲观初始化后，正确语义永远是「全量 − 已成功」，
                    #   无论触发点是"成功"还是"失败"。
                    _mark_batch_done(
                        _batch_trading_day().isoformat(), len(_ok_names),
                        n_fail=len(names) - len(_ok_names),
                        failed_tasks=[_n for _n in names if _n not in _ok_names],
                        total=len(names))
            except Exception as _e2:
                print(f"  [batch_runs] 失败清单落库出错（忽略）: {str(_e2)[:60]}")

    # ★ 2026-09-13（时序审计）：LLM 影子线程是 daemon——日批最后一个任务
    #   （trader_brief）的影子调用会在进程退出时被直接杀死，盘后简报的新模型
    #   对比记录必丢。退出前有界等待在飞影子线程结束。
    try:
        from app.flash.llm import wait_shadow_threads
        wait_shadow_threads(timeout=180)
    except Exception as e:
        print(f"  ⚠️ 影子线程等待失败（忽略）: {e}")

    print(f"\n=== 汇总: 成功 {len(ok_list)} / 失败 {len(fail_list)} ===")
    for _n, desc, cost in ok_list:
        print(f"  ✅ {desc} ({cost:.0f}s)")

    _day_now = _batch_trading_day().isoformat()
    # 「全量」包括：--tasks all，或本轮是增量续跑（续跑跑完也要更新标记）
    #   —— 与循环前的 `_full_run` 同一判定，避免两处口径漂移。
    _is_full = _full_run

    if fail_list:
        lines = "\n".join(f"> {d}：{e}" for _n, d, e in fail_list)
        _failed_names = ",".join(n for n, _d, _e in fail_list)
        print("\n失败明细:\n" + lines)
        print(f"::error::日批存在失败任务（{_failed_names}），见上方明细")
        # ★★★ 2026-12-05（用户：\"只对失败的进行重跑即可\"）：
        #   **失败也落库**（带失败任务名）⇒ 下次触发只重跑这几个任务，
        #   不再整批重来（全量 50+ 任务 ≈ 47 分钟 + 一轮全量取数）。
        if _is_full:
            _mark_batch_done(_day_now, len(ok_list), n_fail=len(fail_list),
                             failed_tasks=[n for n, _d, _e in fail_list],
                             total=len(names))
        _notify(f"日批 {datetime.now():%m-%d %H:%M} 完成，失败 {len(fail_list)} 项"
                f"（下次自动只重跑这些，加 --force 可强制全量）：\n{lines}")
        return 1

    # ★ 无失败 ⇒ 写"本数据日已完成"标记（守卫 `_batch_already_done` 只认 n_fail=0）。
    #   ⚠️ 只在**全量/续跑**时写：单任务重算不代表整批完成。
    if _is_full:
        _mark_batch_done(_day_now, len(ok_list), n_fail=0, total=len(names))
    # ★★ 2026-12-05：**单任务补跑也要清理待跑清单**，否则清单永远不空 ⇒
    #   下次还会把已经补成功的任务再跑一遍。
    #   例：CI 打印"未完成: strategy_scan"，用户执行
    #       `--tasks strategy_scan` 补跑成功 ⇒ 这里把它从清单移除；
    #       清单空了自然 n_fail=0 ⇒ 下次触发走"已完成"守卫，不会再跑。
    elif _ok_names:
        try:
            from app.database import db
            _cur = _failed_tasks_of(_day_now)
            _rest = [t for t in _cur if t not in _ok_names]
            if _rest != _cur:
                _row = db.fetch_one(
                    "SELECT n_ok, total FROM batch_runs WHERE data_day = %s",
                    (_day_now,)) or {}
                _mark_batch_done(_day_now, int(_row.get("n_ok") or 0),
                                 n_fail=len(_rest), failed_tasks=_rest,
                                 total=_row.get("total"))
                print(f"  [batch_runs] 已从待跑清单移除 {len(_cur) - len(_rest)} 个"
                      f"（剩 {len(_rest)} 个）")
        except Exception as _e4:
            print(f"  [batch_runs] 清理清单出错（忽略）: {str(_e4)[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
