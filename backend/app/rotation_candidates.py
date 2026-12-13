# -*- coding: utf-8 -*-
"""
题材阶段 → 成分股 → 候选池（★★ 2026-11-30）

================================================================================
【为什么做】用户："新加的题材轮动没有利用上"。
  实测确认：`topic_rotation` 的消费者只有它自己 + 页面接口 + 日批调度器，
  **决策卡 / 教练卡 / 盯盘 / 评分 / 推演卡 全都不读它**。
  它算出了"哪个题材在启动、走到第几步"，但没有任何模块接着问
  "这个方向里做哪只" —— ②主线 → ③个股 这一段是**结构断裂**。

【本模块补的就是这一段】

    topic_rotation.stage(day)          题材四档阶段（emerging/leading/crowded/fading）
      ↓
    topic_rotation.constituents()      成分股（含当日涨跌/5日/评分/主力阶段）
      ↓
    过滤（上层否决下层）+ 优先级排序
      ↓
    候选池（每只带"为什么入选 / 为什么排除"）

【纪律·三条】

  ① **零新增外部数据源**
     只用 `topic_rotation`（自己落库 + 成分名单进程缓存 1 天）与
     `stock_facts_wide`（日批产物）。不新拉任何接口、不新增表。
     代价：`constituents()` 首次会为每个入选题材调一次 zzshare 名单
     （进程缓存 1 天）⇒ 本模块整体加 5 分钟缓存。

  ② **不产出"买点"，只产出观察名单**
     评分（`score`）**只展示、不参与排序** ——
     `stock_diagnosis.SIGNAL_STATUS` 已判评分 **FAIL**
     （禁买/防御市 Top50 后 5/10 日跑输 −1.43/−2.21pt）。
     拿它排序 = 把已被证伪的东西换个壳再用。

  ③ **可解释**
     每只票给 reasons / risks；**被排除的也给原因与数量**。
     用户必须能回答"为什么这只没进候选" —— 否则这个池子不可信。

【上层否决下层】这是专业盯盘的纪律，也写进代码：
  · 题材处于 `crowded`（前排但加速度转负）⇒ 该题材**全部**成分不入选
    （对应 `SIGNAL_STATUS` 里"高分票后 5-10 日补跌"的同一现象）
  · 题材处于 `fading`（退潮）⇒ 同上
  · 个股主力阶段 `distribution`（出货）/ `decline`（下跌）⇒ 单个排除
================================================================================
"""
from __future__ import annotations

import os
import time
from typing import Dict, List, Optional

from app.database import db   # ★ 2026-12-10：高置信推送的幂等表读写

# ── 阶段权重（题材层）──
# 为什么 emerging > leading：`topic_rotation.stage()` 的注释已给出口径 ——
#   emerging = 刚进榜 + 在加速 + 名次还不高（**风险收益比最好**）；
#   leading  = 前排且还在加速（顺势，但位置已高）。
#   crowded 不是"要跌"，是"涨到前排且不再加速"⇒ 选项里赔率变差，本轮**整题材排除**。
_PLATE_W = {"emerging": 3.0, "leading": 2.0, "crowded": -1.0, "fading": -1.0}
_PLATE_CN = {"emerging": "启动", "leading": "主升",
             "crowded": "高位", "fading": "退潮"}

# ── 个股层（主力阶段）加减分 ──
# 依据 `mainforce/phases.py` 的运作路径：吸筹 → 洗盘 → 拉升 → 出货
# ★★★ 2026-12-10 回测调整（用户："优先吸筹阶段，拉升阶段降权（数据支持）"）：
#   实测 吸筹 n=9 胜率 77.8% 均 +1.93% ｜ **拉升 n=21 胜率 28.6% 均 -5.90%**
#   原权重 accumulation=1.5 / markup=1.0（拉升还比吸筹低不了多少）⇒ 拉升票大量进池。
#   改为 accumulation=2.5（抬到最高）/ markup=-0.5（从加分改为**减分**）。
#   洗盘维持 0.5（无独立样本，不动）。
_PHASE_ADJ = {"accumulation": 2.5, "markup": -0.5, "shakeout": 0.5,
              "sideways": 0.0, "decline": -1.5, "distribution": -2.0}
_PHASE_CN = {"accumulation": "吸筹", "shakeout": "洗盘", "markup": "拉升",
             "distribution": "出货", "decline": "下跌", "sideways": "盘整"}
_SKIP_PHASE = {"distribution", "decline"}

# ── 个股层（当日/短期位置）──
LIMIT_UP_PCT = 9.5        # 涨停：次日接力风险（不做"追涨停"的推荐）
CHASE_PCT = 7.0           # 追高线
LAG_PCT = -3.0            # 题材在涨它却跌 ⇒ 掉队
RET5_HOT = 25.0           # 5 日累计涨幅过大

_CACHE: Dict = {"ts": 0.0, "key": "", "val": None}
# ★ 2026-11-30：`crowded_codes()` 独立缓存 —— 两个函数参数/语义不同，
#   共用一份会互相覆盖（先调候选池再调拥挤名单，后者直接命中前者的结果）。
_CROWDED_CACHE: Dict = {"ts": 0.0, "key": "", "val": None}
_CACHE_TTL = 300.0        # 5 分钟：题材/成分都是日频，盘中 5 分钟足够

# ══════════════════════════════════════════════════════════════════════════
#  ★★★ 2026-12-10：回测驱动的三条闸门（用户："先把这个做了"）
# ══════════════════════════════════════════════════════════════════════════
# 【回测依据】129 条候选 / 10 个信号日（次日买入、日涨跌幅复利）：
#   整体       T+3 胜率 29.5% 均 -4.81%（基准 -1.59%）⇒ 负 alpha
#   按题材阶段  emerging n=5 胜率 60.0% +2.59% ｜ leading n=124 胜率 28.2% -5.11%
#   按主力阶段  吸筹 n=9 胜率 77.8% +1.93% ｜ 拉升 n=21 胜率 28.6% -5.90%
#   按市场环境  中性 n=26 +1.94% ｜ 强势 n=66 -5.49% ｜ **弱势 n=37 -8.34%**
#
# ⚠️ 三条都有 env 开关可回滚（改任何一条都要重跑同一套回测再判断）。
WEAK_ENV_GATE = (os.environ.get("ROTATION_WEAK_GATE", "1") or "1").strip() \
    not in ("0", "false", "no", "off")
# 无 emerging 时，leading 入选题材上限是否砍半（默认砍半；设 0 恢复原样）
LEADING_HALF = (os.environ.get("ROTATION_LEADING_HALF", "1") or "1").strip() \
    not in ("0", "false", "no", "off")
# ★ 2026-12-10：是否**只显示**高置信候选（emerging 或 吸筹，并集）。
#   实测并集 n=9 T+3 胜率 78% 均 +4.74%（次日开盘口径 +5.19%）——质量高但**频率低**：
#   7 个信号日里只有 2 天有高置信票 ⇒ 默认 **0（不隐藏，只标注+置顶）**。
HIGH_CONF_ONLY = (os.environ.get("ROTATION_HIGH_CONF_ONLY", "0") or "0").strip() \
    in ("1", "true", "yes", "on")


def _is_st(name: str) -> bool:
    """是否 ST/*ST（实测 11-27 的候选池里混进过 `*ST亚振`）。

    退市风险股不该出现在任何"观察名单"里 —— 不是因为它一定跌，而是
    它的涨跌停幅度、流动性和退市规则都与正常票不同，用同一套阈值判它是错的。
    """
    s = str(name or "").upper()
    return "ST" in s


def _priority(plate_stage: str, phase: Optional[str],
              chg: Optional[float], ret5: Optional[float]) -> Dict:
    """算优先级并给出理由/风险（**不叫评分**，避免与已被证伪的"评分"混淆）。"""
    p = _PLATE_W.get(plate_stage, 0.0)
    reasons: List[str] = []
    risks: List[str] = []

    if plate_stage == "emerging":
        reasons.append("题材刚进榜且在加速（名次还不高）")
    elif plate_stage == "leading":
        reasons.append("题材在前排且仍在加速")

    if phase:
        p += _PHASE_ADJ.get(phase, 0.0)
        cn = _PHASE_CN.get(phase, phase)
        # ★ 2026-12-10：`markup`（拉升）已从加分改减分 ⇒ 必须归到 risks，
        #   否则页面上会把它当"利好理由"展示（与权重方向矛盾）。
        if phase in ("accumulation", "shakeout"):
            reasons.append("主力" + cn)
        elif phase in _SKIP_PHASE or phase == "markup":
            risks.append("主力" + cn + ("（回测 T+3 均 -5.90%）" if phase == "markup" else ""))
        else:
            reasons.append("主力" + cn)

    if chg is not None:
        if chg >= LIMIT_UP_PCT:
            p -= 1.0
            risks.append("今日已涨停，次日接力风险")
        elif chg >= CHASE_PCT:
            p -= 0.5
            risks.append("当日涨幅 %.1f%%，短线追高" % chg)
        elif chg <= LAG_PCT:
            p -= 0.5
            risks.append("题材在涨而它跌 %.1f%%，掉队" % chg)

    if ret5 is not None and ret5 >= RET5_HOT:
        p -= 0.5
        risks.append("5 日已涨 %.0f%%，位置偏高" % ret5)

    return {"priority": round(p, 2), "reasons": reasons, "risks": risks}


# ══════════════════════════════════════════════════════════════════════════
#  ★★★ 2026-12-10：高置信候选 → 企微推送（用户："符合并集推企微通知"）
# ══════════════════════════════════════════════════════════════════════════
# 【幂等】每票**每日至多推 1 次** —— 靠 `rotation_conf_hit(date, code)` 主键表。
#   为什么不用内存集合：调度器进程重启后内存清空 ⇒ 同一票当天会被重新推一遍。
# 【频率】预热每 10 分钟跑一次，只推"当日新增的高置信票"，且单次最多 `max_push` 条，
#   避免 6 个候选同时命中时刷屏。
# 【纪律】只推高置信（emerging 或 吸筹），并明确标注"观察名单 + 样本仅 9 笔"。
_T_ALERT = "rotation_conf_hit"
_ALERT_READY = False


def _ensure_alert_table() -> None:
    global _ALERT_READY
    if _ALERT_READY:
        return
    try:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_T_ALERT} (
                date TEXT NOT NULL,
                code TEXT NOT NULL,
                pushed_at TEXT,
                PRIMARY KEY (date, code)
            )
        """)
    except Exception as e:
        print(f"[rotation] alert table failed: {str(e)[:80]}")
    _ALERT_READY = True


def push_high_conf(cand: Dict, day: Optional[str] = None,
                   max_push: int = 8) -> Dict:
    """把候选池里的**高置信**票（emerging 或 吸筹）推企微，每票每日一次。

    参数 `cand` 是 `candidates()` 的返回值（复用已算好的结果，零额外计算）。
    返回 `{ok, pushed, names, skipped}`；失败只打日志，**不抛**（辅助层）。
    """
    if not cand or not cand.get("ok"):
        return {"ok": False, "error": "无候选结果"}
    hc = [x for x in (cand.get("candidates") or []) if x.get("high_conf")]
    if not hc:
        return {"ok": True, "pushed": 0, "note": "今日无高置信候选"}

    d = str(day or cand.get("date") or "")[:10]
    if not d:
        return {"ok": False, "error": "缺日期"}

    _ensure_alert_table()
    try:
        done = {str(r.get("code")) for r in
                (db.fetch(f"SELECT code FROM {_T_ALERT} WHERE date=%s", (d,)) or [])}
    except Exception as e:
        print(f"[rotation] alert read failed: {str(e)[:80]}")
        done = set()

    todo = [x for x in hc if str(x.get("code")) not in done][:max_push]
    if not todo:
        return {"ok": True, "pushed": 0, "note": "高置信均已推过", "n_hc": len(hc)}

    # ★ 2026-12-11（用户："emerging、leading 等等用中文描述"）：
    #   面向用户的文案里**不出现英文档位名**，一律用 _PLATE_CN / _PHASE_CN。
    lines = [f"【题材高置信候选】{len(todo)} 只（题材启动 或 主力吸筹）"]
    for x in todo:
        lines.append(
            "· %s %s | %s | %s/%s | 今 %+.2f%%"
            % (x.get("code"), x.get("name") or "",
               x.get("plate") or "-",
               x.get("plate_stage_cn") or "-",
               x.get("phase_cn") or "-",
               float(x.get("chg_pct") or 0)))
    # ★ 2026-12-11：数字更新为**严格口径**（次日开盘价买入、9/9 条完整日线重算）：
    #   T+3 胜率 77.8% 均 +5.19%（收盘口径是 77.8% / +4.74%，开盘买好 0.45pp）。
    #   隔夜缺口均值 -0.42%、高开仅 3/9 ⇒ 这批票低开居多，开盘买确实占便宜。
    #   分阶段：启动 T+1 4/4 全胜；主升 T+1 均 -1.08% 但 T+3 +3.65%（要拿住）。
    lines.append("⚠️ 观察名单，非买卖建议；回测 T+3 胜率 77.8% 均 +5.19%（次日开盘买入），"
                 "但**样本仅 9 笔**，不具统计显著性。")
    lines.append("📊 分阶段：题材启动 T+1 4/4 全胜（均 +3.89%）；"
                 "题材主升 T+1 均 -1.08%，但 T+3 +3.65% —— 主升的票别隔天就卖。")
    # ★ 2026-12-11（用户："10 分钟一轮会不会错过最佳上车时机？"）：
    #   回测口径是**次日买入**，不是"推送即刻追" —— 必须写明，
    #   否则会被读成"现在就得买"。实测候选选中时当日已涨中位 +5.99%。
    lines.append("📌 回测口径＝次日开盘买入（非即时追高）；当前涨幅已计入，请自行判断位置。")
    if cand.get("env"):
        lines.append("环境：板块广度 %s" % (cand["env"].get("label") or "-"))
    text = "\n".join(lines)

    try:
        from app.flash.wechat import notify
        ok = bool(notify("brief", "题材高置信候选", text))
    except Exception as e:
        print(f"[rotation] alert push failed: {str(e)[:80]}")
        return {"ok": False, "error": str(e)[:80], "n_hc": len(hc)}

    if ok:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        for x in todo:
            try:
                db.upsert(_T_ALERT, {"date": d, "code": str(x.get("code")),
                                     "pushed_at": now}, ["date", "code"])
            except Exception as e:
                print(f"[rotation] alert mark failed {x.get('code')}: {str(e)[:60]}")
    return {"ok": ok, "pushed": len(todo) if ok else 0,
            "names": [x.get("name") for x in todo], "n_hc": len(hc)}


def crowded_codes(day: Optional[str] = None, plate_type: int = 17,
                  refresh: bool = False) -> Dict:
    """「高位拥挤」名单：crowded 题材的全部成分股 → `{code: [题材名]}`。

    【为什么单独一个函数，不塞进 `candidates()`】
      `candidates()` 回答"做哪只"（**排除** crowded 题材的票）；
      本函数回答"我手里这只／评分榜上这只，是不是站在高位题材里"。
      用途不同：前者是选股，后者是**给已有持仓与已有榜单做风险标注**。
      合在一起的结果是候选池永远只输出"没风险的票"，而用户需要知道
      "我手上这只在高位题材里"。

    【★★ 判据不是"crowded 就危险"——实测推翻了直觉】
      近 6 日 crowded 题材数：
        11-23 6 个 / 11-24 7 / 11-25 **8** / 11-26 6 / 11-27 **0** / 11-30 **0**
      11-27、11-30 是暴涨日 ⇒ 所有题材都在加速，没有"高位滞涨"；
      而 11-25 crowded 最多那天，板块广度恰好是**弱势**（avg −3.13%、4.8% 上涨）。
      ⇒ 真正危险的是「**高位堆积 × 环境转弱**」同时出现：
        · crowded_n >= 5 且 广度 level <= 0  → risk = **high**（高位补跌风险）
        · crowded_n >= 5 但广度强势          → risk = watch（高位但还在加速，不算坏）
        · crowded_n < 5                     → risk = low
      只报 crowded 数量会让暴涨日也报警，那是噪音。

    ⚠️ 这是**风险标注**，不是卖出信号；也不改任何评分/排序
       （评分的唯一事实源在 `ranking_history`，改它要重新预登记）。
    """
    from app import topic_rotation as tr

    key = "%s|%s" % (day, plate_type)
    now = time.time()
    if (not refresh and _CROWDED_CACHE.get("val") is not None
            and _CROWDED_CACHE.get("key") == key
            and now - float(_CROWDED_CACHE.get("ts") or 0) < _CACHE_TTL):
        return _CROWDED_CACHE["val"]

    d = str(day or "")[:10] or (tr.latest_day(plate_type, 5) or "")
    if not d:
        return {"ok": False, "error": "题材库无数据"}
    st = tr.stage(d, plate_type=plate_type)
    breadth = tr._regime(d)
    crowded = st.get("crowded") or []
    n = len(crowded)

    lv = 0
    try:
        lv = int((breadth or {}).get("level") or 0)
    except (TypeError, ValueError):
        lv = 0

    if n >= 5 and lv <= 0:
        risk = "high"
        verdict = ("高位题材 %d 个 + 板块广度「%s」⇒ 高位补跌风险高，"
                   "别在这些题材里加仓" % (n, (breadth or {}).get("label") or "未知"))
    elif n >= 5:
        risk = "watch"
        verdict = ("高位题材 %d 个，但板块广度「%s」仍在扩张 ⇒ 高位但还在加速，"
                   "只观察不追" % (n, (breadth or {}).get("label") or "未知"))
    else:
        risk = "low"
        verdict = ("高位题材仅 %d 个 ⇒ 无高位堆积" % n)

    codes: Dict[str, List[str]] = {}
    for pl in crowded:
        try:
            cons = tr.constituents(pl.get("code"), plate_type=plate_type,
                                   day=d, top=400)
        except Exception as e:
            print(f"[rotation-cand] crowded constituents failed: {str(e)[:60]}")   # ASCII
            continue
        for it in (cons.get("items") or []):
            code = str(it.get("code") or "")
            if not code:
                continue
            codes.setdefault(code, [])
            nm = str(pl.get("name") or "")
            if nm and nm not in codes[code]:
                codes[code].append(nm)

    res = {
        "ok": True, "date": d, "risk": risk, "verdict": verdict,
        "crowded_n": n,
        "breadth": breadth,
        "plates": [{"code": p.get("code"), "name": p.get("name"),
                    "rank": p.get("rank"), "accel": p.get("accel")} for p in crowded],
        "codes": codes, "n_codes": len(codes),
        "note": ("风险标注，不是卖出信号；评分/排序口径未改动。"
                 "crowded = 名次在前 10 但加速度转负（已涨到前排且不再加速）。"),
    }
    _CROWDED_CACHE.update({"ts": now, "key": key, "val": res})
    return res


def candidates(day: Optional[str] = None, plate_type: int = 17,
               top_plates: int = 6, per_plate: int = 4,
               limit: int = 20, refresh: bool = False) -> Dict:
    """题材阶段 → 成分股 → 候选池。

    参数：
      day        交易日（缺省=题材库最新日）
      plate_type 17=行业板块（与 `/rotation` 页一致）
      top_plates 最多取几个入选题材（emerging 优先、其次 leading）
      per_plate  每个题材取几只成分（`constituents` 按当日涨幅降序）
      limit      候选池上限
      refresh    跳过 5 分钟缓存强制重算

    返回：
      {ok, date, env, plates, candidates, excluded, note}

    ⚠️ 观察器输出，**不是买卖建议**；也不保证候选一定涨
       （题材阶段规则本身未经预登记检验，见模块头注释②）。
    """
    from app import topic_rotation as tr

    key = "%s|%s|%s|%s|%s" % (day, plate_type, top_plates, per_plate, limit)
    now = time.time()
    if (not refresh and _CACHE.get("val") is not None
            and _CACHE.get("key") == key
            and now - float(_CACHE.get("ts") or 0) < _CACHE_TTL):
        return _CACHE["val"]

    d = str(day or "")[:10] or (tr.latest_day(plate_type, 5) or "")
    if not d:
        return {"ok": False, "error": "题材库无数据（先跑 backfill 或等日批落库）"}

    st = tr.stage(d, plate_type=plate_type)
    env = tr._regime(d)          # 复用轮动自己的广度口径（比指数均线贴近"做题材能不能赚"）

    # ★★★ 2026-12-10 闸门①：**弱势环境停用**（用户："先把这个做了"）
    #   回测：弱势 n=37 T+3 胜率 21.6% 均 -8.34%（vs 中性 +1.94%）。
    #   弱势里做题材 = 逆水行舟，候选池再怎么筛也是负期望 ⇒ 直接空池并说明。
    _lvl = (env or {}).get("level")
    if WEAK_ENV_GATE and _lvl == -1:
        res = {
            "ok": True, "date": d, "env": env,
            "stage_counts": {k: len(v or []) for k, v in (st or {}).items()},
            "plates": [], "skipped_plates": [],
            "candidates": [], "limit_up": [],
            "excluded": {"distribution": 0, "decline": 0, "no_quote": 0,
                         "limit_up": 0, "st": 0, "plate_skipped": 0, "samples": []},
            "gated": "weak_env",
            "note": ("**弱势环境停用**：广度口径判定为弱势（level=-1），"
                     "回测该环境下候选池 T+3 均 -8.34%、胜率 21.6% ⇒ 本日不给候选。"
                     "这不是「没有机会」，是「这种环境不适合做题材」。"
                     "如需恢复请设 ROTATION_WEAK_GATE=0。"),
        }
        _CACHE.update({"ts": now, "key": key, "val": res})
        return res

    # ── ① 入选题材：emerging 优先，其次 leading；crowded/fading 整题材排除 ──
    # ★★★ 2026-12-10 闸门②：**限制 leading**（用户："没有 emerging 时宁可空池，或至少砍半"）
    #   回测：emerging n=5 胜率 60.0% +2.59% ｜ leading n=124 胜率 28.2% -5.11%；
    #   而实际输出 **96%(124/129) 全是 leading** —— 等于在追已经涨过的题材。
    #   ⇒ 有 emerging 时按原配额；**无 emerging 时 leading 配额砍半**。
    _em = st.get("emerging") or []
    _ld = st.get("leading") or []
    _plate_cap = max(1, top_plates)
    if not _em and LEADING_HALF:
        _plate_cap = max(1, int(round(top_plates / 2)))
    picked: List[Dict] = []
    for stage_key, _group in (("emerging", _em), ("leading", _ld)):
        for it in _group:
            if len(picked) >= _plate_cap:
                break
            picked.append({**it, "stage_key": stage_key,
                           "stage_cn": _PLATE_CN.get(stage_key, stage_key)})

    skipped_plates: List[Dict] = []
    for stage_key in ("crowded", "fading"):
        for it in (st.get(stage_key) or []):
            skipped_plates.append({"code": it.get("code"), "name": it.get("name"),
                                   "stage": stage_key,
                                   "stage_cn": _PLATE_CN.get(stage_key, stage_key),
                                   "rank": it.get("rank"),
                                   "accel": it.get("accel")})

    out: List[Dict] = []
    excl = {"distribution": 0, "decline": 0, "no_quote": 0, "limit_up": 0,
            "st": 0, "plate_skipped": 0, "samples": []}

    limit_up: List[Dict] = []      # 已涨停：不进主候选（当日买不到 / 追高），单列观察

    for pl in picked:
        # ★★ 2026-11-30 实测修：`constituents` 默认**按当日涨幅降序截断**，
        #   而题材启动日往往是普涨日 ⇒ 传 top=12 会拿到 12 只涨停票（实测 11-27
        #   候选 8 只里 7 只是 20cm/10cm 涨停）——这等于在推荐"追涨停"，与专业
        #   用法相反（要的恰是"题材启动了但个股还没大涨"的补涨位）。
        #   ⇒ 取足够多的成分（400 只覆盖绝大多数题材），由本模块自己按优先级排。
        cons = tr.constituents(pl.get("code"), plate_type=plate_type,
                               day=d, top=400)
        _n_this_plate = 0
        for it in (cons.get("items") or []):
            code = str(it.get("code") or "")
            if not code:
                continue
            phase = it.get("phase")
            chg = it.get("chg_pct")
            ret5 = it.get("ret5")
            if chg is None:
                excl["no_quote"] += 1
                continue
            if phase in _SKIP_PHASE:
                excl[phase] = int(excl.get(phase) or 0) + 1
                if len(excl["samples"]) < 8:
                    excl["samples"].append({
                        "code": code, "name": it.get("name"),
                        "reason": "主力" + _PHASE_CN.get(phase, str(phase)),
                        "plate": pl.get("name")})
                continue
            # ★ 2026-11-30：ST/*ST 一律不进候选（涨跌停幅度/流动性/退市规则都不同）
            if _is_st(it.get("name")):
                excl["st"] = int(excl.get("st") or 0) + 1
                if len(excl["samples"]) < 8:
                    excl["samples"].append({
                        "code": code, "name": it.get("name"),
                        "reason": "ST 股（规则与正常票不同）", "plate": pl.get("name")})
                continue
            # ★ 已涨停：单列「次日观察」，不进主候选 ——
            #   理由不是"涨停不好"，而是**当日已无法以合理价买入**；
            #   把它混进候选会诱导追高，这是本模块最要避免的一件事。
            if chg >= LIMIT_UP_PCT:
                excl["limit_up"] = int(excl.get("limit_up") or 0) + 1
                if len(limit_up) < 20:
                    limit_up.append({
                        "code": code, "name": it.get("name") or code,
                        "plate": pl.get("name"),
                        "plate_stage_cn": pl["stage_cn"],
                        "chg_pct": chg, "phase_cn": _PHASE_CN.get(phase, str(phase or "")),
                        "note": "今日已涨停，次日可看是否放量承接（不追）"})
                continue
            if _n_this_plate >= max(1, per_plate):
                continue
            pr = _priority(pl["stage_key"], phase, chg, ret5)
            _n_this_plate += 1
            # ★★★ 2026-12-10 回测（用户："只要符合 emerging + 吸筹才显示能否提高胜率"）：
            #   那 9 条样本里两维度**恰好没有重合**（emerging 的票 phase 全是 sideways；
            #   吸筹的票 stage 全是 leading —— 时间上错位：主力先吸筹、题材后启动）。
            #   ⚠️ **2026-12-13 修正**：这句"交集恒为 0"写过头了 —— 12-11 实测
            #      002277 友阿股份 = emerging + accumulation **同时满足**
            #      ⇒ 交集**存在**，只是先前样本太少（n=9）没遇到。
            #      双条件票**未单独回测**，不能假设它比单边更强。
            #   而**并集**效果显著：n=9 T+3 胜率 78% 均 +4.74%
            #   vs 其余 n=53 胜率 32% 均 -3.29%。
            #   ⇒ 用「并集」定义 high_conf，**不隐藏其余**（否则 7 个信号日里 5 天空池）。
            #   如需只显示高置信，设 ROTATION_HIGH_CONF_ONLY=1。
            _hc = (pl["stage_key"] == "emerging") or (phase == "accumulation")
            out.append({
                "code": code, "name": it.get("name") or code,
                "plate": pl.get("name"), "plate_code": pl.get("code"),
                "plate_stage": pl["stage_key"], "plate_stage_cn": pl["stage_cn"],
                "chg_pct": chg, "ret5": ret5, "ret20": it.get("ret20"),
                "score": it.get("score"),          # ★ 仅展示，不参与排序
                "phase": phase, "phase_cn": _PHASE_CN.get(phase, phase),
                "priority": pr["priority"],
                # ★ 高置信：题材刚启动(emerging) 或 主力在吸筹(accumulation)
                "high_conf": _hc,
                "reasons": pr["reasons"], "risks": pr["risks"],
            })

    # 同一只票可能同时属于多个题材 ⇒ 去重（保留优先级最高的那条，题材名合并）
    by_code: Dict[str, Dict] = {}
    for x in sorted(out, key=lambda y: -y["priority"]):
        cur = by_code.get(x["code"])
        if cur:
            continue                       # 已按优先级降序，先到的就是最高的
        by_code[x["code"]] = x
    # 补充"同时属于几个入选题材"（多题材共振是加分项，但要显式说明来源）
    cnt: Dict[str, List[str]] = {}
    for x in out:
        cnt.setdefault(x["code"], [])
        if x["plate"] and x["plate"] not in cnt[x["code"]]:
            cnt[x["code"]].append(x["plate"])
    ranked = list(by_code.values())
    for x in ranked:
        plates = cnt.get(x["code"]) or []
        if len(plates) > 1:
            x["reasons"] = x["reasons"] + ["同属 %d 个入选题材：%s"
                                           % (len(plates), "、".join(plates))]
            x["priority"] = round(x["priority"] + 0.3 * (len(plates) - 1), 2)
    # ★ 2026-12-10：高置信优先（先按 high_conf 降序，再按 priority 降序）
    ranked.sort(key=lambda y: (-int(bool(y.get("high_conf"))), -y["priority"]))
    # 只留高置信（默认关闭；开启后大部分日子会空池，见 HIGH_CONF_ONLY 注释）
    if HIGH_CONF_ONLY:
        ranked = [x for x in ranked if x.get("high_conf")]
    # ★ 题材集中度上限：单个题材最多占候选池 40%（实测 11-27 地产链独占 6/20）——
    #   一个题材横扫候选池 = 把"分散到多个启动题材"的初衷抵消掉，风险全压在一个逻辑上。
    _cap = max(2, int(round(max(1, limit) * 0.4)))
    _picked = []
    _cnt = {}
    for x in ranked:
        _pl = str(x.get("plate") or "")
        if _cnt.get(_pl, 0) >= _cap:
            continue
        _cnt[_pl] = _cnt.get(_pl, 0) + 1
        _picked.append(x)
        if len(_picked) >= max(1, limit):
            break
    ranked = _picked

    # ★ 2026-11-30：**不再**为每个被跳过的题材调 `constituents` 拿成分数 ——
    #   那是 11 次 zzshare 外呼（实测整函数 49s 的主要来源），而"被跳过了多少只
    #   成分"对决策没有价值：题材级已经说清"高位/退潮 ⇒ 整题材不做"。
    #   `plate_skipped` 语义相应改为**被整题材排除的题材数**。
    excl["plate_skipped"] = len(skipped_plates)

    res = {
        "ok": True, "date": d,
        "env": env,                      # 广度口径环境（level=+1 强势 / -1 弱势）
        "stage_counts": {k: len(v or []) for k, v in (st or {}).items()},
        "plates": [{"code": p.get("code"), "name": p.get("name"),
                    "stage": p["stage_key"], "stage_cn": p["stage_cn"],
                    "rank": p.get("rank"), "rank_change": p.get("rank_change"),
                    "accel": p.get("accel"), "sum_rate": p.get("sum_rate"),
                    "money_yi": p.get("money_yi")} for p in picked],
        "skipped_plates": skipped_plates,
        "candidates": ranked,
        # ★ 已涨停的单独一栏：当日买不到，但次日是否放量承接值得看 ——
        #   混进主候选会诱导追高，这是本模块最要避免的事。
        "limit_up": limit_up,
        "excluded": excl,
        "note": ("**观察名单，不是买卖建议**。链路：题材阶段（启动优先于主升）"
                 "→ 成分股 → 剔除高位/退潮题材 + 主力出货/下跌个股。"
                 "评分只展示、不排序（该信号已预登记 FAIL）。"
                 "题材阶段规则本身未经预登记检验 ⇒ 请当「该看哪些票」的线索，"
                 "不要当「该买哪些票」的结论。"),
    }
    _CACHE.update({"ts": now, "key": key, "val": res})
    return res
