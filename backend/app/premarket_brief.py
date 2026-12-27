# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】盘前市场研判 —— 开盘前的**检索 + 推演**工具（不是盯盘工具）
================================================================================
2026-12-02 立项（用户：开发盘前市场研判系统，作为无情的检索与分析工具，
而非盯盘工具；采集宏观+金十、判定外部环境、整合A股自身数据与回测较好的指标、
推演当日走势、输出可执行结论）。

【与既有模块的分工（避免重复建设）】
  · `trader_brief.build_decision_card`  → 页面用的**结构化决策卡**（做/做多少/错了怎么办）
  · `trader_brief.verdict_text`          → 企微推送用的**短句结论**
  · `watch_radar`                        → **盘中**盯盘（3 秒级快照、信号推送）
  · **本模块**                            → **盘前一次性**研判：事实 → 读数 → 推演 → 证据

【四层结构（为什么这么分）】
  ① 事实层 facts    —— 只有数字，每项带 `source`(来源函数) + `asof`(数据时刻)
     「无情的检索工具」= 任何一个数字都能回溯到是哪个函数、哪一刻取的。
  ② 读数层 read     —— 每条事实「意味着什么」，一句话，不许含糊
  ③ 推演层 verdict  —— 偏向 + 置信度 + 理由 + 可执行动作 + **失效条件**
     没有「失效条件」的结论是不可证伪的，等于算命。
  ④ 证据层 evidence —— 引用 `signal_backfill` 的**实测胜率**，说明「什么信号有用」
     这一层是本模块与所有「情绪判断」的分界线。

【纪律】
  · 所有子模块调用**失败静默**（`_safe`）：盘前研判少一块比整体挂掉好。
  · 缺失数据**明确写「未取到」**，绝不填 0 或猜（项目纪律①）。
  · `verdict.score` 是**规则加权，未回测校准** —— 必须原样标注，不得当成胜率。
  · 日志 ASCII、前缀 `[premarket]`。
================================================================================
"""
import json
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

from app.database import db

_BJ = timezone(timedelta(hours=8))
_CACHE = {"ts": 0.0, "day": "", "data": None}
_TTL = 300.0          # 5 分钟：盘前研判不需要秒级刷新


def _now() -> str:
    return datetime.now(_BJ).isoformat(timespec="seconds")


def _hhmm() -> str:
    return datetime.now(_BJ).strftime("%H:%M")


def _safe(name: str, fn, default=None):
    """失败静默（纪律③：一块数据失败绝不拖垮整份研判）。"""
    try:
        return fn()
    except Exception as e:
        print(f"[premarket] {name} failed: {str(e)[:80]}")                # ASCII（铁律⑥）
        return default


def _pct(v) -> Optional[str]:
    try:
        return "%+.2f%%" % float(v)
    except (TypeError, ValueError):
        return None


# ── ① 隔夜美股 ───────────────────────────────────────────────────────────────

def _section_overseas(panel: Dict, ov: Dict) -> Dict:
    items = []
    by = {i.get("key"): i for i in (ov.get("items") or [])}
    # 隔夜美股：纳指期货（盘前最敏感）/ 道指·纳指·标普现货（昨夜收盘）/ 费半 / 中国金龙
    for key, label, read in (
        ("nasdaq", "纳指期货", "美股科技盘前预期，对 A 股成长股情绪最直接"),
        ("us_ixic", "纳斯达克现货", "昨夜收盘，已充分反映在 A 股昨日尾盘"),
        ("us_dji", "道琼斯现货", "昨夜收盘，权重股/传统行业口径"),
        ("us_spx", "标普500现货", "昨夜收盘，全球风险偏好基准"),
        ("sox", "费城半导体", "半导体产业链映射，直接对应 A 股芯片主线"),
        ("china_dragon", "中国金龙", "中概股，对 A 股/港股中国资产偏好最直接"),
    ):
        it = by.get(key)
        if it:
            items.append({"label": label, "value": _pct(it.get("pct")),
                          "read": read, "source": "macro.get_overnight_change",
                          "asof": ov.get("base_time") or _hhmm()})
    return {
        "key": "overseas",
        "title": "① 隔夜美股",
        "base_time": ov.get("base_time"),
        "items": items,
        "missing": [l for k, l, _ in
                    (("nasdaq", "纳指期货", 0), ("us_ixic", "纳斯达克现货", 0),
                     ("us_dji", "道琼斯现货", 0), ("us_spx", "标普500现货", 0))
                    if k not in by],
    }


# ── ② 外部环境（A50 / 恒科 / 日韩 / 汇率商品）──────────────────────────────

def _section_external(ov: Dict) -> Dict:
    by = {i.get("key"): i for i in (ov.get("items") or [])}
    items = []
    for key, label, read in (
        ("a50", "A50 期货", "**对 A 股开盘最直接**：离岸定价的大盘预期"),
        ("hstech", "恒生科技", "港股科技，映射 A 股成长/科技"),
        ("nikkei", "日经225", "亚太风险偏好，开盘早于 A 股"),
        ("kospi", "韩国KOSPI", "半导体/出口链景气，与费半同源"),
        ("usdcny", "离岸人民币", "贬值压制外资流入，升值利好"),
        ("dxy", "美元指数", "强美元抽走新兴市场流动性"),
        ("lme_copper", "伦铜", "工业需求/顺周期，映射有色·化工"),
        ("brent", "布伦特原油", "输入性通胀，压制中下游毛利"),
    ):
        it = by.get(key)
        if it:
            items.append({"label": label, "value": _pct(it.get("pct")),
                          "read": read, "source": "macro.get_overnight_change",
                          "asof": ov.get("base_time") or _hhmm()})
    return {"key": "external", "title": "② 外部环境", "items": items,
            "note": "口径：自上次 A 股收盘以来的累计涨跌（不是当日涨跌）"}


# ── ③ A股自身 ───────────────────────────────────────────────────────────────

def _section_domestic(day: str) -> Dict:
    items: List[Dict] = []

    # 3.1 市况双口径
    # ★★ 2026-12-02 实测踩点：原来为了拿一个 `regime` 字符串去调
    #   `build_decision_card()` —— **整张卡重算 100s**，盘前研判被它一个人拖死。
    #   市况本来就落库在 `market_regime_history`（决策卡自己也是查这张表）⇒ 直接查。
    reg = None
    try:
        _r = db.fetch_one("SELECT date, state FROM market_regime_history "
                          "ORDER BY date DESC LIMIT 1")
        if _r:
            _CN = {"offensive": "进攻", "neutral": "震荡", "defensive": "防御"}
            reg = "%s（%s）" % (_CN.get(str(_r["state"]), _r["state"]), _r["date"])
    except Exception as e:
        print(f"[premarket] regime failed: {str(e)[:70]}")                # ASCII（铁律⑥）
    br = _safe("breadth", lambda: __import__("app.market_breadth", fromlist=["x"]).snapshot())
    if reg:
        items.append({"label": "均线市况", "value": str(reg),
                      "read": "沪深300 均线口径，是评分权重/准入/仓位的唯一事实源",
                      "source": "market_regime_history", "asof": _hhmm()})
    b = (br or {}).get("breadth") or {}
    if b:
        items.append({
            "label": "板块广度",
            "value": "%s（%d 涨 / %d 跌，中位 %+.2f%%）" % (
                b.get("verdict") or "—", b.get("up") or 0, b.get("down") or 0,
                float(b.get("median_chg") or 0)),
            "read": "104 个行业横截面；与均线口径冲突时说明判断滞后",
            "source": "market_breadth.snapshot", "asof": (br or {}).get("date") or _hhmm()})
        tops = b.get("top") or []
        if tops:
            items.append({"label": "领涨板块",
                          "value": "、".join("%s %+.2f%%" % (x.get("name"), x.get("chg_pct") or 0)
                                            for x in tops[:4]),
                          "read": "昨日资金去向", "source": "market_breadth.snapshot",
                          "asof": (br or {}).get("date") or _hhmm()})

    # 3.2 风格
    # ★★ 2026-12-02 实测踩点（口径读反）：`style_spread` 里
    #   `spread_pp = weight_ret − growth_ret`（见 `_verdict`：<= -thr 才是"成长主导"）
    #   ⇒ **负值 = 成长强**。我第一版写成 `sp > 0 → 成长占优`，正好反了。
    #   实测该日 spread=-10.6 / growth=+13.77 / weight=+3.17 ⇒ 13.77-3.17=+10.6，
    #   所以 spread 确实是"权重减成长"。
    st = _safe("style", lambda: __import__("app.style_spread", fromlist=["x"]).latest())
    if st:
        sp = float(st.get("spread_pp") or 0)
        items.append({
            "label": "风格分化",
            "value": "%+.1fpp（成长 %+.2f%% / 红利 %+.2f%%）"
                     % (sp, float(st.get("growth_ret_pct") or 0),
                        float(st.get("weight_ret_pct") or 0)),
            "read": ("**成长主导**（资金偏好高弹性）" if sp <= -2
                     else ("**权重主导**（资金抱团权重，成长失血）" if sp >= 2
                           else "无明显分化")),
            "source": "style_spread.latest", "asof": st.get("as_of") or _hhmm()})

    # 3.3 宏观状态（四分法概率）
    mr = _safe("macro_regime", lambda: __import__("app.macro_regime_class",
                                                  fromlist=["x"]).load())
    if mr and mr.get("ok"):
        dc = mr.get("dist_cn") or {}
        if dc:
            main = max(dc.items(), key=lambda kv: kv[1])
            items.append({
                "label": "宏观状态",
                "value": "%s %.0f%%（%s）" % (main[0], float(main[1]) * 100,
                                              " / ".join("%s %.0f%%" % (k, v * 100)
                                                         for k, v in dc.items())),
                "read": "四状态概率分布，决定仓位中枢该偏进攻还是防守",
                "source": "macro_regime_class.load", "asof": mr.get("date") or _hhmm()})

    # 3.4 行业主线
    ml = _safe("mainline", lambda: __import__("app.mainline", fromlist=["x"])
               .get_mainline_summary(days=10))
    if ml and ml.get("ok"):
        ms = (ml.get("mainlines") or [])[:4]
        if ms:
            items.append({
                "label": "行业主线",
                "value": " · ".join("%s %s只%s" % (
                    m.get("industry"), m.get("latest_count") or m.get("avg"),
                    {"up": "↑", "down": "↓", "flat": "→"}.get(m.get("trend"), ""))
                    for m in ms),
                "read": "近 10 日 Top50 上榜聚类；**主线外个股涨了多是随大流**",
                "source": "mainline.get_mainline_summary", "asof": (ml.get("dates") or ["", ""])[-1]})

    # 3.5 题材轮动
    trv = _safe("rotation", lambda: __import__("app.topic_rotation", fromlist=["x"]).view())
    if trv and trv.get("ok"):
        tops = (trv.get("top") or [])[:5]
        if tops:
            items.append({
                "label": "题材热度",
                "value": "、".join("%s(#%s)" % (x.get("name"), x.get("rank"))
                                  for x in tops),
                "read": "5 日累计热度排序；新进榜（is_new）值得留意",
                "source": "topic_rotation.view", "asof": trv.get("date") or _hhmm()})
        surge, drop = (trv.get("surge") or [])[:3], (trv.get("drop") or [])[:3]
        if surge or drop:
            items.append({
                "label": "题材异动",
                "value": ("加速：" + "、".join(str(x.get("name")) for x in surge) if surge else "")
                         + ("｜退潮：" + "、".join(str(x.get("name")) for x in drop) if drop else ""),
                "read": "相对前 5 日的排名变化，反映资金切换方向",
                "source": "topic_rotation.view", "asof": trv.get("date") or _hhmm()})

    # 3.6 指数关键位
    kl = _safe("key_level", lambda: __import__("app.key_level_watch",
                                               fromlist=["x"]).load())
    if kl and (kl.get("rows") or []):
        near = [r for r in kl["rows"]
                if r.get("dist_pct") is not None and abs(float(r["dist_pct"])) <= 2.0]
        if near:
            items.append({
                "label": "指数关键位",
                "value": "、".join("%s 距支撑 %.2f%%" % (r.get("name"), float(r["dist_pct"]))
                                  for r in near[:3]),
                "read": "指数贴近支撑时，个股跌破多是系统性而非个股问题",
                "source": "key_level_watch.load", "asof": kl.get("date") or _hhmm()})

    # 3.7 金十消息面
    jt = _safe("jin10", lambda: __import__("app.jin10_tidy", fromlist=["x"]).load(day=day))
    if jt and jt.get("summary"):
        s = str(jt["summary"]).strip()
        for p in ("好的，根据您提供的消息汇总，我为您归纳出以下几条市场主线：",
                  "好的，根据您提供的", "好的，"):
            if s.startswith(p):
                s = s[len(p):].strip()
                break
        items.append({"label": "消息主线（AI 归纳）", "value": s[:600],
                      "read": "金十快讯的 AI 归纳；**只作背景，不构成选股依据**",
                      "source": "jin10_tidy.load", "asof": jt.get("date") or _hhmm()})

    return {"key": "domestic", "title": "③ A股自身", "items": items}


# ── ④ 回测证据（本模块与"情绪判断"的分界线）────────────────────────────────

def _section_evidence(validation: Optional[Dict] = None) -> Dict:
    """引用 `signal_backfill` 的实测胜率 —— 说明「什么信号有用」。

    ★ 2026-12-27：判据检验由 `build()` 统一算一次传入（`validation`）；
      原实现这里自己 `_pv.run(days=120)` 算一遍、verdict 又不用它 ⇒ 结果白算。
    """
    items = []
    try:
        r = db.fetch_one("""
            SELECT
              SUM(CASE WHEN kind='breakout' THEN 1 ELSE 0 END) n_bk,
              ROUND(AVG(CASE WHEN kind='breakout' THEN ret_n1 END)::numeric, 2) bk_n1,
              ROUND(AVG(CASE WHEN kind='breakout' THEN
                    (CASE WHEN ret_n1>0 THEN 1.0 ELSE 0 END) END)::numeric*100, 1) bk_wr,
              SUM(CASE WHEN kind='limit_up_day' THEN 1 ELSE 0 END) n_lu,
              ROUND(AVG(CASE WHEN kind='limit_up_day' THEN ret_n1 END)::numeric, 2) lu_n1,
              ROUND(AVG(CASE WHEN kind='limit_up_day' THEN
                    (CASE WHEN ret_n1>0 THEN 1.0 ELSE 0 END) END)::numeric*100, 1) lu_wr,
              SUM(CASE WHEN kind='breakdown' THEN 1 ELSE 0 END) n_bd,
              ROUND(AVG(CASE WHEN kind='breakdown' THEN ret_n1 END)::numeric, 2) bd_n1,
              ROUND(AVG(CASE WHEN kind='breakdown' THEN
                    (CASE WHEN ret_n1>0 THEN 1.0 ELSE 0 END) END)::numeric*100, 1) bd_wr
            FROM signal_backfill WHERE ret_n1 IS NOT NULL
        """) or {}
        span = db.fetch_one(
            "SELECT MIN(date) mn, MAX(date) mx, COUNT(DISTINCT code) nc "
            "FROM signal_backfill") or {}

        def _row(label, n, avg, wr, strong_when_pos, strong_when_neg, weak_note):
            """★ 读数**跟着数据走**，绝不写死方向 ——
            2026-12-02 实测踩点：我原先把「跌破支撑」的读数硬编码成
            "负值=继续跌 ⇒ 不宜抄底"，而回灌出来是 **+0.13% / 胜率 50.1%**
            （基本等于随机），文案与数据直接矛盾。⇒ 改为按实际符号分支。
            """
            if not n:
                return
            a = float(avg or 0)
            w = float(wr or 0)
            if a > 0.10 and w > 50.5:
                read = strong_when_pos
            elif a < -0.10 and w < 49.5:
                read = strong_when_neg
            else:
                read = weak_note
            items.append({
                "label": label,
                "value": "n=%s · 次日 %+.2f%% · 胜率 %.1f%%" % (n, a, w),
                "read": read, "source": "signal_backfill（回灌）",
                "asof": "%s~%s" % (span.get("mn") or "—", span.get("mx") or "—")})

        _row("突破阻力（收在昨收上方0.3%）", r.get("n_bk"), r.get("bk_n1"), r.get("bk_wr"),
             "**正期望**：有延续性，可作参考",
             "**负期望**：『今天涨了』不含 alpha ⇒ 不能当买入依据",
             "接近随机 ⇒ 不构成任何方向依据")
        _row("涨停封板", r.get("n_lu"), r.get("lu_n1"), r.get("lu_wr"),
             "全样本**唯一正期望**类型；次日惯性真实存在",
             "**负期望**：封板后反而回落，别追",
             "样本内无明显方向 ⇒ 只作状态提示")
        _row("跌破支撑", r.get("n_bd"), r.get("bd_n1"), r.get("bd_wr"),
             "**跌破后偏反弹**（均值回归）⇒ 不宜恐慌性杀跌，但也不等于可以抄底",
             "**跌破后继续跌**（动量）⇒ 持仓票尤须执行止损",
             "接近随机（胜率≈50%）⇒ 跌破本身不提供方向，**别把它当止损依据之外的信号**")

        # 幅度无区分度（回灌已证）
        # ⚠️ SQL 里**不能出现裸 `%`** —— psycopg2 会当成参数占位符，
        #   实测报 `IndexError: tuple index out of range`（本项目已有同款踩点：
        #   `ILIKE '%电子%'` 那次）。这里标签不带 `%`，显示时在 Python 里补。
        bk = db.fetch("""
            SELECT CASE WHEN close/prev_close-1 < 0.01 THEN '0.3~1'
                        WHEN close/prev_close-1 < 0.02 THEN '1~2' ELSE '2+' END b,
                   COUNT(1) n, ROUND(AVG(ret_n1)::numeric,2) a
            FROM signal_backfill WHERE kind='breakout' AND ret_n1 IS NOT NULL
            GROUP BY 1 ORDER BY 1
        """) or []
        if len(bk) >= 2:
            items.append({
                "label": "突破幅度分档（已证无区分度）",
                "value": " · ".join("%s%% n=%s 次日%+.2f%%" % (x["b"], x["n"], float(x["a"] or 0))
                                    for x in bk),
                "read": "三档几乎相同 ⇒ **按幅度调阈值没有意义**，别再纠结 0.3% 还是 1%",
                "source": "signal_backfill（回灌）",
                "asof": "%s~%s" % (span.get("mn") or "—", span.get("mx") or "—")})
        # ★★★ 判据自身的有效性（IC）—— 让用户看到「这个偏向是怎么被检验的」，
        #   而不是只看到一个数字。检验模块 `premarket_validate` 可独立重跑。
        # ★ 2026-12-27：改用 `build()` 传入的 `validation`（一次计算，verdict 也用同一份）；
        #   并把 action（keep/downgrade/remove）写进读数——此前 action 算完从未被消费。
        _v = validation or {}
        if _v.get("ok"):
            _sc = _v.get("score") or {}
            _nd = (_v.get("robustness") or {}).get("next_day") or {}
            _span = _v.get("span") or []
            _act_cn = {"keep": "保留", "downgrade": "降级为参考",
                       "remove": "应移除倾向"}.get(_v.get("action"), _v.get("action") or "—")
            items.append({
                "label": "本判据的历史检验（IC）",
                "value": "对当日 IC=%s · 胜率差 %s pt｜对次日 IC=%s｜判定：%s" % (
                    _sc.get("ic"), _sc.get("win_diff_pt"), _nd.get("ic"), _act_cn),
                "read": ("预登记判据判定 **%s** —— %s；且当日强、次日≈0 ⇒ "
                         "「偏向」只对开盘缺口有效，不是趋势判断"
                         % (_act_cn, _v.get("verdict") or "")),
                "source": "premarket_validate.run",
                "asof": ("%s~%s" % (_span[0], _span[1])) if len(_span) == 2 else "",
            })
    except Exception as e:
        print(f"[premarket] evidence failed: {str(e)[:80]}")             # ASCII（铁律⑥）

    return {
        "key": "evidence", "title": "④ 回测证据",
        "items": items,
        "caveat": ("口径：回灌（信号价=当日收盘）⇒ 收益=**次日延续**；"
                   "股池=当前关注池，**含存活偏差**，不能外推全市场"),
    }


# ── ⑤ 推演：偏向 + 置信度 + 动作 + 失效条件 ─────────────────────────────────

def _verdict(sections: Dict[str, Dict], validation: Optional[Dict] = None) -> Dict:
    """规则加权打分。**未回测校准** —— 只作可解释的倾向，不当胜率。

    ★ 2026-12-27：`validation` = `premarket_validate.run()` 的结果（由 `build()` 传入）。
      **首次真正消费它的 action**（keep/downgrade/remove，预登记判据产出）——
      此前 action 算完从未被任何代码使用，结论显示与检验结果脱节：
        · keep      → 保留（置信度照常）
        · downgrade → 降级为「参考」：置信度不再给高/中
        · remove    → 两项均未达标 ⇒ 无倾向（仅事实层），bias 不再呈现方向
    """
    score, terms = 0.0, []

    # ★★ 2026-12-02 实测踩点（噪声被当成方向）：
    #   第一版 `v = 1 if val>0 else -1` ⇒ **A50 −0.01% 被判成 −1 分 × 权重 3 = −3**，
    #   一个 0.01% 的噪声直接主导了整个倾向。盘前外盘在 ±0.1% 内毫无意义。
    #   ⇒ 加**死区** `DEAD=0.15`：|涨跌| < 0.15% 视为 0（记 0 分但保留在 terms 里可核对）。
    DEAD = 0.15

    def add(name: str, val: Optional[float], weight: float, why: str):
        nonlocal score
        if val is None:
            return
        if abs(val) < DEAD:
            terms.append({"factor": name, "value": val, "weight": 0.0,
                          "why": why + "（±0.15% 内=噪声，不计分）"})
            return
        v = 1 if val > 0 else -1
        score += v * weight
        terms.append({"factor": name, "value": val, "weight": weight * v, "why": why})

    ext = {i["label"]: i["value"] for i in (sections.get("external") or {}).get("items") or []}
    ovs = {i["label"]: i["value"] for i in (sections.get("overseas") or {}).get("items") or []}

    def _num(s):
        try:
            return float(str(s).replace("%", "").replace("+", ""))
        except (TypeError, ValueError):
            return None

    # 权重依据：A50 对 A 股开盘最直接（离岸定价、连续交易）> 美股科技 > 日韩
    add("A50 期货", _num(ext.get("A50 期货")), 3.0, "离岸定价的大盘预期，开盘最直接")
    add("纳指期货", _num(ovs.get("纳指期货")), 2.0, "美股科技盘前预期，映射成长股")
    add("恒生科技", _num(ext.get("恒生科技")), 1.0, "港股科技，映射 A 股成长")
    add("日经225", _num(ext.get("日经225")), 1.0, "亚太风险偏好，早于 A 股开盘")
    add("费城半导体", _num(ovs.get("费城半导体")), 1.0, "半导体产业链映射")
    add("中国金龙", _num(ovs.get("中国金龙")), 1.0, "中概股，中国资产偏好")

    # 内部：广度（比均线滞后但更贴近当日）
    for s in (sections.get("domestic") or {}).get("items") or []:
        if s["label"] == "板块广度":
            v = str(s.get("value") or "")
            if "普涨" in v or "强势" in v:
                add("板块广度", 1.0, 2.0, "广度强于均线时说明判断滞后")
            elif "普跌" in v or "弱势" in v:
                add("板块广度", -1.0, 2.0, "广度弱=个股难做")
    # ★★ 2026-12-02：**风格不进 bias 打分**。
    #   风格回答的是「该买什么」（成长 or 红利），不是「今天做多还是做空」——
    #   把它当多空因子是范畴错误（成长强的日子大盘也可以跌）。
    #   它在 ③ 事实层展示即可，不参与倾向计算。

    if score >= 3:
        bias, conf = "偏多", ("高" if score >= 5 else "中")
    elif score <= -3:
        bias, conf = "偏空", ("高" if score <= -5 else "中")
    else:
        bias, conf = "中性", "低"

    # ★ 2026-12-27：应用 `premarket_validate` 的预登记判定（此前 action 从未被消费）
    _va = str((validation or {}).get("action") or "")
    if _va == "remove":
        bias, conf = "无倾向（检验未过）", "—"
    elif _va == "downgrade":
        conf = "参考"          # 仅一项达标 ⇒ 降级为参考，不称倾向

    reasons = ["%s %s（%s）" % (t["factor"], ("%+.2f" % t["value"]), t["why"])
               for t in terms if t["weight"] != 0]

    actions, invalidators, unsupported = [], [], []
    # ★★ 2026-12-02：**首要动作是"不要误用这个结论"**。
    #   检验表明它只对开盘缺口有效（次日 IC 0.007）⇒ 把它当开仓理由会直接用错。
    actions.append("「偏向」**只用于预判开盘高开/低开/平开**，"
                   "**不构成开仓理由** —— 日内是否交易仍看市况档位与个股条件")
    actions.append("仓位按市况档位执行（见决策卡 stance）；**本研判不改任何仓位上限**")

    ev = (sections.get("evidence") or {}).get("items") or []
    if any("负期望" in str(x.get("read")) for x in ev):
        actions.append("**只把「涨停封板」当信号**；普通突破（收在昨收上方 0.3%）"
                       "回测次日 -0.30%，不构成买入依据")
    actions.append("选股只看**主线榜内**；主线外个股涨了多是随大流（见 ③ 行业主线）")

    # ★ 失效条件：没有失效条件的结论等于算命
    if ext.get("A50 期货"):
        invalidators.append(
            "若 09:30 后 A50 期货相对当前反向超过 0.5%，本研判的外部依据失效")
    invalidators.append("若开盘 30 分钟成交额显著低于昨日同期，"
                        "说明结论所依赖的流动性假设不成立")
    invalidators.append("广度口径与均线口径冲突时，以**广度**为当日参考（均线滞后）")

    for k in ("韩国KOSPI",):
        if k not in ext:
            unsupported.append("%s 未取到（macro_history 基准缺失）—— 不要据此判断日韩" % k)
    unsupported.append("北向资金盘中实时数据未接入；任何『外资流入流出』的说法都缺依据")

    return {
        "bias": bias, "confidence": conf, "score": round(score, 2),
        # ★★★ 2026-12-02 检验结论（`premarket_validate.run()`，样本 48 天）：
        #   对**当日**涨跌 IC=0.422 / 胜率差 57.3pt（强）
        #   对**次日**涨跌 IC=0.007 / 胜率差 -12.4pt（≈0）
        #   ⇒ 这个「偏向」**不是趋势预测**，而是「**开盘缺口方向**」：
        #     A50/纳指期货在 A 股开盘前已完成定价，A 股开盘会向它靠拢，
        #     这个靠拢在开盘那一刻基本完成，之后与隔夜外盘无关。
        #   ⇒ 语义必须写死，否则用户会把「偏多」读成「今天能做多」。
        "target": "**开盘缺口方向**（A 股开盘向隔夜外盘靠拢）",
        "target_caution": ("**不是日内趋势、也不是次日方向** —— "
                           "实测对次日 IC 仅 0.007（≈随机）；"
                           "开盘缺口补完后的日内走势，本判据不提供信息"),
        "score_note": {
            "keep": "**规则加权 + 历史检验：两项达标 ⇒ 保留**（仍需扩样复核；对次日无预测力，见 target_caution）",
            "downgrade": "**规则加权 + 历史检验：仅一项达标 ⇒ 降级为「参考」**（不称倾向）",
            "remove": "**历史检验两项均未达标 ⇒ 本偏向不应作方向依据（只留事实层）**",
        }.get(_va, "**规则加权 + 已做历史检验** —— 但对次日无预测力（见 target_caution）"),
        # ★ 2026-12-27：检验判定透出给前端/消费方（action 真正被使用，不再算完就扔）
        "validation": ({"action": _va,
                        "verdict": (validation or {}).get("verdict"),
                        "ic": ((validation or {}).get("score") or {}).get("ic"),
                        "win_diff_pt": ((validation or {}).get("score") or {}).get("win_diff_pt"),
                        "next_day_ic": ((((validation or {}).get("robustness") or {})
                                         .get("next_day") or {}).get("ic")),
                        "n_days": (validation or {}).get("n_days")} if validation else None),
        "terms": terms, "reasons": reasons,
        "actions": actions, "invalidators": invalidators,
        "unsupported": unsupported,
    }


# ── 入口 ────────────────────────────────────────────────────────────────────

def build(day: str = None, refresh: bool = False) -> Dict:
    """生成盘前研判（5 分钟缓存）。任一块失败都不影响其它块。"""
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    now = time.time()
    c = _CACHE.get("data")
    if (not refresh) and c is not None and _CACHE.get("day") == d \
            and now - float(_CACHE.get("ts") or 0) < _TTL:
        return c

    # 宏观面板（一次取，两次用：隔夜 + 外部）
    panel = _safe("macro_panel", lambda: __import__("app.macro", fromlist=["x"])
                  .get_macro_panel(), {}) or {}
    ov = _safe("overnight", lambda: __import__("app.macro", fromlist=["x"])
               .get_overnight_change(panel), {}) or {}

    # ★ 2026-12-27：判据检验只算一次（证据层与 verdict 的 action 共用同一份结果）
    val = None
    try:
        from app import premarket_validate as _pv
        _vr = _pv.run(days=120)
        val = _vr if _vr.get("ok") else None
    except Exception as e:
        print(f"[premarket] validate failed: {str(e)[:70]}")          # ASCII（铁律⑥）

    sections = {
        "overseas": _section_overseas(panel, ov),
        "external": _section_external(ov),
        "domestic": _section_domestic(d),
        "evidence": _section_evidence(val),
    }

    out = {
        "asof": _now(),
        "trade_day": d,
        "generated_at_hhmm": _hhmm(),
        "sections": [sections["overseas"], sections["external"],
                     sections["domestic"], sections["evidence"]],
        "verdict": _verdict(sections, val),
        "disclaimer": ("盘前检索与推演，**不是买卖建议**；"
                       "所有数字均带来源与抽取时刻，可逐条回溯。"),
    }
    _CACHE.update({"ts": now, "day": d, "data": out})
    return out


def text(brief: Dict) -> str:
    """把研判拼成一段可读文本（企微/日报复用）。"""
    if not brief or brief.get("error"):
        return ""
    L = ["**盘前研判 %s**" % (brief.get("generated_at_hhmm") or ""), ""]
    v = brief.get("verdict") or {}
    L.append("**倾向：%s（置信度 %s，规则分 %+.1f）**"
             % (v.get("bias"), v.get("confidence"), float(v.get("score") or 0)))
    _val = v.get("validation") or {}
    if _val.get("action"):
        _cn = {"keep": "保留", "downgrade": "降级为参考", "remove": "应移除倾向"}.get(
            _val.get("action"), _val.get("action"))
        L.append("**历史检验判定：%s**（当日 IC=%s / 胜率差 %s pt / 次日 IC=%s）"
                 % (_cn, _val.get("ic"), _val.get("win_diff_pt"), _val.get("next_day_ic")))
    for r in (v.get("reasons") or [])[:6]:
        L.append("· " + str(r))
    L.append("")
    for s in (brief.get("sections") or []):
        L.append("**%s**" % s.get("title"))
        for it in (s.get("items") or [])[:8]:
            L.append("· %s：%s" % (it.get("label"), it.get("value")))
        L.append("")
    if v.get("actions"):
        L.append("**可执行**")
        for a in v["actions"]:
            L.append("· " + str(a))
    if v.get("invalidators"):
        L.append("")
        L.append("**失效条件**")
        for a in v["invalidators"]:
            L.append("· " + str(a))
    L.append("")
    L.append(brief.get("disclaimer") or "")
    return "\n".join(L)


# ── 逐日留档（★ 2026-12-27：补「逐日 bias 无留档」缺口 + 调度器定时）─────────────
#   此前 `build()` 只进 5 分钟内存缓存 → 不打开页面就没有当天判断、也回看不了历史。
#   现在由 `scheduler.premarket_brief_loop` 每交易日 08:55-09:30 自动调 `save_daily`，
#   落 `premarket_brief_daily`（date PK，幂等覆盖）；页面/接口仍可 `build(refresh=True)` 现算。
_PB_TABLE = "premarket_brief_daily"
_PB_READY = False


def _ensure_daily_table() -> None:
    global _PB_READY
    if _PB_READY:
        return
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {_PB_TABLE} (
            date TEXT PRIMARY KEY,
            bias TEXT,
            confidence TEXT,
            score REAL,
            validation_action TEXT,
            verdict_json TEXT,
            created_at TEXT
        )
    """)
    _PB_READY = True


def save_daily(day: str = None, refresh: bool = True) -> Dict:
    """把某日盘前研判的 verdict 落库（按 date 幂等覆盖）。

    返回 `{ok, date, bias, confidence, score, validation_action}` 或 `{ok: False, error}`。
    ⚠️ `refresh=True` 缺省：定时任务每次真正重算（不被 5 分钟缓存挡住）；失败不写行。
    """
    d = str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]
    try:
        brief = build(day=d, refresh=refresh)
    except Exception as e:
        return {"ok": False, "date": d, "error": str(e)[:100]}
    v = (brief or {}).get("verdict") or {}
    if not v.get("bias"):
        return {"ok": False, "date": d, "error": "无 verdict（build 失败）"}
    val = v.get("validation") or {}
    try:
        _ensure_daily_table()
        db.upsert(_PB_TABLE, {
            "date": d,
            "bias": str(v.get("bias") or ""),
            "confidence": str(v.get("confidence") or ""),
            "score": v.get("score"),
            "validation_action": str(val.get("action") or ""),
            "verdict_json": json.dumps(v, ensure_ascii=False),
            "created_at": datetime.now(_BJ).strftime("%Y-%m-%d %H:%M:%S"),
        }, conflict_columns=["date"])
    except Exception as e:
        print(f"[premarket] save_daily failed: {str(e)[:80]}")          # ASCII（铁律⑥）
        return {"ok": False, "date": d, "error": str(e)[:100]}
    return {"ok": True, "date": d, "bias": v.get("bias"),
            "confidence": v.get("confidence"), "score": v.get("score"),
            "validation_action": str(val.get("action") or "")}


def load_daily(day: str = None) -> Dict:
    """读某日（缺省最近）已留档的盘前研判（verdict_json 已解析为 verdict）。"""
    try:
        _ensure_daily_table()
        if day:
            row = db.fetch_one(f"SELECT * FROM {_PB_TABLE} WHERE date=%s", (str(day)[:10],))
        else:
            row = db.fetch_one(f"SELECT * FROM {_PB_TABLE} ORDER BY date DESC LIMIT 1")
    except Exception as e:
        print(f"[premarket] load_daily failed: {str(e)[:80]}")          # ASCII（铁律⑥）
        return {}
    if not row:
        return {}
    out = dict(row)
    try:
        out["verdict"] = json.loads(out.pop("verdict_json", "") or "{}")
    except Exception:
        out["verdict"] = {}
    return out


def list_daily(days: int = 30) -> List[Dict]:
    """最近 N 天留档（日期降序；只带关键字段，不带 verdict 全文）。"""
    try:
        _ensure_daily_table()
        rows = db.fetch(
            f"SELECT date, bias, confidence, score, validation_action, created_at "
            f"FROM {_PB_TABLE} ORDER BY date DESC LIMIT %s",
            (max(1, int(days)),)) or []
    except Exception as e:
        print(f"[premarket] list_daily failed: {str(e)[:80]}")          # ASCII（铁律⑥）
        return []
    return [dict(r) for r in rows]
