# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】交易透视镜 —— 三条客观判别器 + 情景读数（★ 2026-12-01）
================================================================================
用户诉求原话：
  "将以上的选股逻辑和仓位管理写进项目里，如果你有好的建议也可以提出来"

【核心判断：只固化"可验证的客观事实"，不固化"选股结论"】
  用户/AI 常问两个问题：
    · "这是不是故意砸盘？"      ← **有客观答案**，靠数据可验证
    · "我该不该买？"           ← 没有客观答案（取决于成本、仓位、风险承受度）
  前者固化进代码是有价值的；后者固化进去就变成了"系统替你下决定"。

  ⚠️ 项目红线：**不造未经检验的闸门**。所以本模块：
     · 阈值全部集中在 `CFG`，且明标"未回测"
     · 只输出读数 + 一句定性，**不产生任何买卖信号**
     · 缺数据一律 `unknown` / 跳过，**绝不填 0 冒充**

【三条判别器（用户/AI 总结，本项目数据可支撑）】
  ① 看量：故意砸盘必须放量（有人主动在卖）；缩量阴跌 = 没人买，不是有人卖
  ② 看伴生：压指数看同指数权重是否齐跌；个股看同板块是否齐跌
     —— 孤家寡人跌 = 个股资金行为；板块齐跌 = 板块性/系统性
  ③ 看 AH：A 独跌 H 稳 = A 股自身资金行为；AH 齐跌 = 消息/基本面（该去查新闻）
     —— 保险/银行/券商等 AH 两地上市品种，这条几乎能直接判死"消息面故意"

【数据来源】
  · 量/K线   → `tencent.get_kline`（has date/open/high/low/close/volume）
  · 板块归属 → `industry_map.get_industry_map()`（{code: 行业名}）
  · 板块涨跌 → `plate_daily_zz`（kind='industry'）
  · 大盘读数 → `flash_brief._market_section()`（指数/涨跌家数/成交额/涨跌停）
  · H 股     → 腾讯 `qt.gtimg.cn/q=hk#####`（实测可用，78 字段）
  · 两融     → `liquidity_watch`（T+1）

【明确没做的】
  · 情景判定（"当前是 S2 整固"）：需要阈值，阈值未回测 ⇒ 只给读数让用户对照
  · 选股打分：已有评分体系，再起一套会打架
  · 仓位权重（30/15/55）：那是个人风险偏好，硬编码等于替用户做决定
    ⇒ 见文末 `PORTFOLIO_TEMPLATE`，只作为**可改的模板**存在，不参与任何计算
================================================================================
"""
import difflib
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

_BJ = timezone(timedelta(hours=8))

# ─────────────────────────── 可配置阈值（★ 均未回测，改之前先想清楚） ───────────────────────────
CFG = {
    # 量能判别：今日量 / 前 5 日均量
    "vol_heavy": 1.20,       # ≥ 1.20 视为放量
    "vol_light": 0.75,       # ≤ 0.75 视为缩量
    # 伴生判别：个股跌幅 vs 板块跌幅
    "companion_pct": 0.30,   # 板块跌幅 ≥ 个股跌幅 × 0.30 ⇒ 算"板块也在跌"
    # AH 判别：A 跌幅 - H 跌幅（百分点）
    "ah_gap": 1.50,          # 差距 ≥ 1.5pp 才算显著背离
    # 情景读数里的参考区间（**只是参考**，不参与判定）
    "s_amount_yi": {"low": 15000, "high": 20000},   # 两市成交额 亿
}


def _d(day: str = None) -> str:
    return str(day or datetime.now(_BJ).strftime("%Y-%m-%d"))[:10]


def _f(v) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _kline(code: str, count: int = 30) -> List[Dict]:
    try:
        from app import tencent
        return tencent.get_kline(code, period="day", count=count) or []
    except Exception as e:
        print(f"[trade-lens] kline failed {code}: {str(e)[:70]}")     # ASCII（铁律⑥）
        return []


def _bar_day(k: Dict) -> str:
    return str(k.get("date") or k.get("day") or "")[:10]


# ═══════════════════════════ ① 量能判别 ═══════════════════════════
def judge_volume(code: str, day: str = None) -> Dict:
    """今日量能 vs 前 5 日均量 → 放量 / 缩量 / 正常。

    **这条能回答的问题**：下跌到底是"有人在卖"还是"没人买"。
      · 放量下跌 ⇒ 有真实卖盘（出货、砸盘、被动赎回都算）
      · 缩量下跌 ⇒ 买盘撤走后的自由落体，**没有阴谋**
    这正是用户问"是不是故意行为"时最该先看的一个数。
    """
    d = _d(day)
    ks = [k for k in _kline(code, 30) if _bar_day(k) and _bar_day(k) <= d]
    if len(ks) < 6:
        return {"ok": False, "unknown": "K线不足 6 根，无法算均量"}
    today = ks[-1]
    prev = ks[-6:-1]
    v_today = _f(today.get("volume"))
    v_list = [_f(k.get("volume")) for k in prev]
    v_list = [x for x in v_list if x and x > 0]
    if not v_today or not v_list:
        return {"ok": False, "unknown": "成交量缺失"}
    v_avg = sum(v_list) / len(v_list)
    ratio = v_today / v_avg if v_avg else None
    if ratio is None:
        return {"ok": False, "unknown": "均量为 0"}

    c_today = _f(today.get("close")) or 0
    c_prev = _f(ks[-2].get("close")) or 0
    chg = round((c_today / c_prev - 1) * 100, 2) if c_prev else None

    if ratio >= CFG["vol_heavy"]:
        level, note = "放量", "有真实成交在放大"
    elif ratio <= CFG["vol_light"]:
        level, note = "缩量", "买盘撤走，不是卖盘进攻"
    else:
        level, note = "正常", ""

    # 组合定性（这才是"故意行为"判别的落点）
    if chg is not None and level == "缩量" and chg < 0:
        verdict = "缩量下跌 ⇒ 没人买，不是有人卖（排除主动砸盘）"
    elif chg is not None and level == "放量" and chg < 0:
        verdict = "放量下跌 ⇒ 有真实卖盘（出货/赎回/砸盘都可能，需结合板块看）"
    elif chg is not None and level == "放量" and chg > 0:
        verdict = "放量上涨 ⇒ 有增量资金参与"
    elif chg is not None and level == "缩量" and chg > 0:
        verdict = "缩量上涨 ⇒ 抛压小，但没有增量"
    else:
        verdict = "量能未见异常"

    return {"ok": True, "day": _bar_day(today), "chg_pct": chg,
            "vol_ratio_5d": round(ratio, 2), "level": level,
            "note": note, "verdict": verdict}


# ═══════════════════════════ ② 伴生判别 ═══════════════════════════
def _industry_of(code: str) -> str:
    try:
        from app.industry_map import get_industry_map
        return (get_industry_map() or {}).get(str(code)) or ""
    except Exception as e:
        print(f"[trade-lens] industry map failed: {str(e)[:70]}")     # ASCII
        return ""


def judge_companion(code: str, day: str = None) -> Dict:
    """个股跌幅 vs 所属板块涨幅 → 板块齐跌 / 独跌。

    **这条能回答的问题**：是个股出事，还是整个板块/大盘在跌。
      · 板块也在跌（跌幅接近或更大）⇒ 板块性/系统性，不是个股个案
      · 板块没跌只有它跌 ⇒ 个股资金行为（要去查个股自己的消息）
    """
    d = _d(day)
    ind = _industry_of(code)
    if not ind:
        return {"ok": False, "unknown": "取不到行业归属（industry_map 未覆盖）"}

    # 个股当日涨跌：K 线最后两根
    ks = [k for k in _kline(code, 10) if _bar_day(k) and _bar_day(k) <= d]
    chg = None
    if len(ks) >= 2:
        c0, c1 = _f(ks[-2].get("close")), _f(ks[-1].get("close"))
        if c0 and c1:
            chg = round((c1 / c0 - 1) * 100, 2)
    if chg is None:
        return {"ok": False, "unknown": "个股当日涨跌取不到"}

    # 板块涨跌：plate_daily_zz（收盘定稿口径；盘中可能没有 → 如实标注）
    # ⚠️ 列名是 `change_pct`（不是 chg_pct）。
    # ⚠️ 两套板块 taxonomy **不兼容**（`sector_zz` 模块头明写）：
    #      `industry_map` = 新浪 49 类（如「金融行业」）
    #      `plate_daily_zz` = zzshare 104 粗分（如「保险」「银行」）
    #      实测仅 4 个同名 ⇒ 必须**精确 + 模糊**两级匹配，否则永远查不到。
    ind_chg = None
    try:
        from app.database import db
        row = db.fetch_one(
            "SELECT change_pct FROM plate_daily_zz "
            "WHERE date=%s AND kind='industry' AND name=%s LIMIT 1", (d, ind))
        if not row:
            # 模糊兜底：取名字里包含该行业第一个词的板块（如「金融行业」→「银行」查不到，
            # 退到 LIKE 一个能对上的）；仍取不到就返回 None，不猜。
            row = db.fetch_one(
                "SELECT change_pct FROM plate_daily_zz "
                "WHERE date=%s AND kind='industry' AND name LIKE %s "
                "ORDER BY ABS(change_pct) DESC LIMIT 1", (d, "%" + ind[:2] + "%"))
        ind_chg = _f((row or {}).get("change_pct"))
    except Exception as e:
        print(f"[trade-lens] plate read failed: {str(e)[:70]}")       # ASCII

    if ind_chg is None:
        return {"ok": True, "industry": ind, "stock_chg_pct": chg,
                "industry_chg_pct": None,
                "verdict": "板块当日涨跌未落库（盘中未定稿）⇒ 暂不能判伴生",
                "unknown": "板块涨跌缺失"}

    # 定性：方向一致，且板块涨跌幅达到个股的 `companion_pct` 比例 ⇒ 算"板块也在动"
    same_dir = (chg < 0 and ind_chg < 0) or (chg > 0 and ind_chg > 0)
    if not same_dir:
        verdict = f"个股{'跌' if chg < 0 else '涨'}{chg:+.2f}% 而板块{ind_chg:+.2f}% ⇒ 与板块背离"
    elif abs(ind_chg) >= abs(chg) * CFG["companion_pct"]:
        verdict = (f"板块同{'跌' if ind_chg < 0 else '涨'} {ind_chg:+.2f}%"
                   f"（个股 {chg:+.2f}%）⇒ 板块性/系统性，非个股个案")
    else:
        verdict = (f"板块仅 {ind_chg:+.2f}%，个股 {chg:+.2f}% "
                   f"⇒ 涨跌幅显著大于板块，属个股行为")

    return {"ok": True, "industry": ind, "stock_chg_pct": chg,
            "industry_chg_pct": round(ind_chg, 2), "verdict": verdict}


# ═══════════════════════════ ③ AH 背离判别 ═══════════════════════════
def _hk_candidates(code: str) -> List[str]:
    """A 股代码 → 腾讯港股代码的**候选列表**（按可能性排序）。

    ★★ 实测结论：**A/H 代码之间没有统一规律**，不能靠规则推。
       601628 → 02628（后4位 1628 ≠ 2628）
       601601 → 02601（后4位 1601 ≠ 2601）
       601318 → 02318（后4位 1318 ≠ 2318）
       601398 → 01398（后4位 1398 = 1398）✓ 只有这类相同
    ⇒ 只能给几个候选，**靠名称相似度筛选**（`judge_ah` 里做），筛不出就如实 unknown。
    """
    c = str(code or "").strip()
    if len(c) != 6:
        return []
    cands = [
        "hk" + c[1:],          # 601398 → hk01398（工行这类能命中）
        "hk0" + c[2:],         # 601628 → hk01628
        "hk" + c[2:],          # 601628 → hk1628
    ]
    return list(dict.fromkeys([x for x in cands if x != "hk"]))


def _hk_quote(hk_code: str) -> Dict:
    """腾讯港股快照。字段序与 A 股不同：实测 [1]名称 [2]代码 [3]最新 ... [32]涨跌幅。"""
    try:
        import requests
        r = requests.get("https://qt.gtimg.cn/q=" + hk_code, timeout=8)
        r.encoding = "gbk"
        txt = (r.text or "").strip()
        if "~" not in txt:
            return {}
        f = txt.split("~")
        if len(f) < 33:
            return {}
        return {"name": f[1], "code": f[2], "price": _f(f[3]),
                "chg_pct": _f(f[32])}
    except Exception as e:
        print(f"[trade-lens] hk quote failed {hk_code}: {str(e)[:70]}")  # ASCII
        return {}


def judge_ah(code: str, day: str = None, a_name: str = "") -> Dict:
    """A 股跌幅 vs H 股跌幅 → A 独跌 / AH 齐跌。

    **这条能回答的问题**：是消息/基本面，还是 A 股自己的资金行为。
      · A 独跌、H 稳（差 ≥ 1.5pp）⇒ A 股资金行为（做完净值、赎回、获利回吐）
      · AH 齐跌 ⇒ 消息/基本面，**该去查新闻**
    用户/AI 的经验总结，本项目实测腾讯 `hk#####` 可取到 H 股，故可量化。
    """
    d = _d(day)
    nm = str(a_name or "").strip()
    if not nm:
        return {"ok": False, "unknown": "需要传入 A 股名称做校验（否则会猜错代码）"}

    # 遍历候选，取名称最相似的那个（见 `_hk_candidates` 注释：代码无统一规律）
    best, best_r, tried = None, 0.0, []
    for hk in _hk_candidates(code):
        q = _hk_quote(hk)
        if not q or q.get("chg_pct") is None:
            continue
        tried.append(f"{hk}={q.get('name')}")
        r = difflib.SequenceMatcher(None, nm, str(q.get("name") or "")).ratio()
        if r > best_r:
            best, best_r = (hk, q), r
    if not best or best_r < 0.5:
        return {"ok": False,
                "unknown": f"未找到可靠的 H 股（候选 {tried or '无行情'}，最佳相似度 {best_r:.0%}）"}
    hk, q = best

    ks = [k for k in _kline(code, 10) if _bar_day(k) and _bar_day(k) <= d]
    a_chg = None
    if len(ks) >= 2:
        c0, c1 = _f(ks[-2].get("close")), _f(ks[-1].get("close"))
        if c0 and c1:
            a_chg = round((c1 / c0 - 1) * 100, 2)
    if a_chg is None:
        return {"ok": False, "unknown": "A 股当日涨跌取不到"}

    h_chg = float(q["chg_pct"])
    gap = round(a_chg - h_chg, 2)
    if abs(gap) < CFG["ah_gap"]:
        verdict = f"A {a_chg:+.2f}% / H {h_chg:+.2f}%，差距 {gap:+.2f}pp ⇒ AH 同步，属消息/基本面"
    elif gap < 0:
        verdict = (f"A {a_chg:+.2f}% 明显弱于 H {h_chg:+.2f}%（{gap:+.2f}pp）"
                   f"⇒ A 股自身资金行为，与基本面无关")
    else:
        verdict = (f"A {a_chg:+.2f}% 明显强于 H {h_chg:+.2f}%（{gap:+.2f}pp）"
                   f"⇒ A 股资金推动，H 未跟")

    return {"ok": True, "a_chg_pct": a_chg, "h_chg_pct": h_chg,
            "gap_pp": gap, "hk_code": hk, "hk_name": q.get("name"),
            "verdict": verdict}


# ═══════════════════════════ 三合一 ═══════════════════════════
def judge_moves(code: str, day: str = None, name: str = "") -> Dict:
    """三条判别器打包（缺哪条就少哪条，绝不编）。

    输出**只有读数与定性**，不含任何买卖建议 —— 项目红线。
    """
    code = str(code or "").strip()[:6]
    if not code:
        return {"ok": False, "error": "code 必填"}
    d = _d(day)
    out = {"ok": True, "code": code, "day": d,
           "volume": judge_volume(code, d),
           "companion": judge_companion(code, d),
           "ah": judge_ah(code, d, name)}
    # 汇总一句：优先用 AH（最硬），其次量能
    hints = []
    if out["ah"].get("ok"):
        hints.append(out["ah"]["verdict"])
    if out["volume"].get("ok"):
        hints.append(out["volume"]["verdict"])
    if out["companion"].get("ok") and out["companion"].get("verdict"):
        hints.append(out["companion"]["verdict"])
    out["summary"] = "；".join(hints) if hints else "三条判别器都缺数据"
    out["note"] = "判别器只描述客观事实，不构成买卖建议；阈值见 CFG（未回测）"
    return out


# ═══════════════════════════ 情景读数（不做判定） ═══════════════════════════
def scenario_read(day: str = None) -> Dict:
    """把三种情景**各自需要的读数**摆出来，**不替用户判定当前属于哪种**。

    为什么不做判定：S1/S2/S3 的边界需要阈值，而阈值未经回测；
    一旦写死，系统就会"替你下结论"，与本项目"不造未经检验的闸门"冲突。
    ⇒ 只给读数 + 参考区间（`CFG["s_amount_yi"]`），对照由人做。

    三个情景（用户框架）：
      S1 逼空：量能放大、涨跌比高企、连续放量
      S2 整固：量能萎缩、涨跌比居中、指数在箱体内
      S3 深回吐：放量下杀、跌停扩散、涨跌比崩塌
    """
    d = _d(day)
    out = {"ok": True, "day": d, "readings": {}, "ref": {},
           "note": "只给读数，不判情景（阈值未回测）；对照 CFG 参考区间自行判断"}
    try:
        from app.flash_brief import _market_section
        m = _market_section() or {}
        up, dn = m.get("up"), m.get("down")
        out["readings"] = {
            "上证": next((i.get("chg_pct") for i in (m.get("indices") or [])
                          if i.get("name") == "上证指数"), None),
            "上涨家数": up, "下跌家数": dn,
            "涨跌比": round(up / dn, 2) if (up and dn) else None,
            "涨停": m.get("limit_up"), "跌停": m.get("limit_down"),
            "成交额亿": m.get("amount_yi"),
            "数据时刻": m.get("as_of"),
        }
    except Exception as e:
        print(f"[trade-lens] scenario market failed: {str(e)[:70]}")   # ASCII
        out["ok"] = False
        out["error"] = "大盘读数取不到"

    # 两融（T+1，滞后一天，但对 S2→S3 的判别最关键）
    try:
        from app.flash.margin_sentiment import get_margin
        mg = get_margin() or {}
        out["readings"]["融资余额亿"] = mg.get("balance") or mg.get("rzrqye")
        out["readings"]["融资日期"] = mg.get("date") or mg.get("margin_date")
    except Exception as e:
        print(f"[trade-lens] scenario margin failed: {str(e)[:70]}")   # ASCII

    out["ref"] = {"成交额参考亿": CFG["s_amount_yi"]}
    return out


# ═══════════════════════════ 仓位模板（只作参考，不参与计算） ═══════════════════════════
PORTFOLIO_TEMPLATE = {
    "_note": ("用户框架的组合层权重模板。**仅作展示/对照，不参与任何计算** ——"
              "权重是个人的风险偏好，硬编码等于替用户做决定。"
              "既有 `coach.position_sizing` 仍是个股档位的唯一实现，两者分工："
              "本模板给「打算怎么分」，position_sizing 给「这只票能占多少」。"),
    "layers": [
        {"key": "dividend", "name": "红利底仓", "weight_pct": 30,
         "note": "跨情景持有；息差就是震荡期的工钱；唯一清仓线=大盘级证伪"},
        {"key": "rotation", "name": "轮动腿", "weight_pct": 15,
         "note": "最多两腿，每腿独立证伪线"},
        {"key": "cash_s2", "name": "现金·等回踩带", "weight_pct": 15, "note": ""},
        {"key": "cash_s3", "name": "现金·等深回吐", "weight_pct": 20, "note": ""},
        {"key": "cash_s1", "name": "现金·等逼空追认", "weight_pct": 10, "note": ""},
        {"key": "cash_reserve", "name": "现金·纯保险", "weight_pct": 10, "note": ""},
    ],
}


def portfolio_template() -> Dict:
    """返回组合层权重模板（可前端展示、可用户改）。**不含任何个股建议。**"""
    tot = sum(int(x.get("weight_pct") or 0) for x in PORTFOLIO_TEMPLATE["layers"])
    return {"ok": True, "template": PORTFOLIO_TEMPLATE, "sum_pct": tot,
            "note": "模板合计 %d%%（应为 100%%）；仅作对照，不参与计算" % tot}
