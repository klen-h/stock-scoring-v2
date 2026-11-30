# -*- coding: utf-8 -*-
"""
观察器判读摘要（★★ 2026-12-01）

================================================================================
【为什么做】用户："还是不够，尤其是要结合观察器的内容"。
  上一版 `verdict_text()` 只串了决策卡自己的字段（stance/市况/政策/候选/盯盘），
  而工作台那 14 个观察器（拥挤/关键位/区间/风格/政策底/推演/AI篮子/跨市场…）
  **一个都没进结论** —— 它们躺在页面里等人展开，不展开就等于不存在。

【本模块做什么】把观察器的读数**翻译成一句判读**，并给出状态：
    alert  需要动作（关键位失守 / 区间破位）
    warn   值得注意（拥挤度偏高）
    info   中性陈述（风格分化、区间突破）
    ok     无异常（结论里只汇总数量，不逐条列）
    unavailable 取不到（**不猜、不填 0**）

【纪律·三条】
  ① **只做判读，不做预测**：全部是对已发生读数的转述，不推"会涨会跌"
  ② **缺失就说缺失**：任何一块取不到 ⇒ `unavailable`，绝不当成"正常"
     （项目铁律：缺失 ≠ 中性；"今天没拥挤"和"今天没数据"是两件事）
  ③ **失败隔离**：每块独立 try，一块挂了不影响其余（与决策卡三块同一纪律）

【性能】四块合计实测约 10s（`range_watch` 最大，返回 2836 行）。
  本模块自带 300 秒缓存 ⇒ `verdict_loop` 三次调用只有第一次付这个钱。
  注意：`range_watch.load()` 返回 230KB，**本模块只取 `state_counts`**，
  绝不把明细塞进结论。
================================================================================
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

_CACHE: Dict = {"ts": 0.0, "key": "", "val": None}
_CACHE_TTL = 300.0


def _ex_crowd(day: Optional[str]) -> Optional[Dict]:
    """拥挤赛道：行业 30 日收益 + 高位股占比 + 回撤 → score 越大越拥挤。"""
    from app import crowding_watch as cw
    r = cw.load(day) or {}
    rows = r.get("rows") or []
    if not rows:
        return None
    _abn = [x for x in rows if str(x.get("level") or "正常") not in ("正常", "宽松")]
    top = sorted(rows, key=lambda x: -(x.get("score") or 0))[:3]
    seg = "、".join("%s %s" % (x.get("industry"), x.get("score"))
                    for x in top if x.get("industry"))
    if _abn:
        return {"state": "warn",
                "text": "拥挤 %d 个行业（最高 %s）⇒ 高位换手区，别在这里追" % (len(_abn), seg)}
    return {"state": "ok", "text": "无拥挤赛道（最高 %s）" % seg}


def _ex_key_level(day: Optional[str]) -> Optional[Dict]:
    """指数关键位：前低 / 整数位 / 年内低点是否失守。"""
    from app import key_level_watch as kl
    r = kl.load(day) or {}
    rows = r.get("rows") or []
    if not rows:
        return None
    broke = [x for x in rows if x.get("broke") or x.get("live_broke")]
    if broke:
        seg = "、".join("%s %s" % (x.get("name"), x.get("support")) for x in broke[:3])
        return {"state": "alert", "text": "指数关键位失守：%s" % seg}
    near = [x for x in rows
            if x.get("dist_pct") is not None and 0 < float(x.get("dist_pct") or 99) <= 1.5]
    if near:
        seg = "、".join("%s 距支撑 %s%%" % (x.get("name"), x.get("dist_pct"))
                        for x in near[:2])
        return {"state": "warn", "text": "逼近关键位：%s" % seg}
    return {"state": "ok", "text": "指数关键位无失守"}


def _ex_range(day: Optional[str]) -> Optional[Dict]:
    """震荡区间：全市场处于「下沿/中部/上沿/突破/破位」的分布。"""
    from app import range_watch as rw
    r = rw.load(day) or {}
    sc = r.get("state_counts") or {}
    if not sc:
        return None
    brk = int(sc.get("破位") or 0)
    btk = int(sc.get("突破") or 0)
    low = int(sc.get("下沿") or 0)
    total = int(r.get("total") or 0)
    if brk:
        return {"state": "alert",
                "text": "区间破位 %d 只（下沿 %d / 突破 %d，样本 %d）"
                        % (brk, low, btk, total)}
    if btk >= 20:
        return {"state": "info",
                "text": "区间突破 %d 只、下沿 %d 只（样本 %d）⇒ 资金在选择方向"
                        % (btk, low, total)}
    return {"state": "ok",
            "text": "区间内运行（破位 0 / 突破 %d / 下沿 %d）" % (btk, low)}


def _ex_style(day: Optional[str]) -> Optional[Dict]:
    """风格分化：权重（上证50）vs 成长（创业板）收益差。"""
    from app import style_spread as ss
    r = ss.latest(5) or {}
    sp = r.get("spread_pp")
    if sp is None:
        return None
    sp = float(sp)
    lbl = r.get("weight_label") or "上证50"
    if abs(sp) < 1.0:
        return {"state": "ok", "text": "风格均衡（分化 %+.1fpp）" % sp}
    who = lbl if sp > 0 else "创业板/成长"
    return {"state": "info",
            "text": "风格分化 %+.1fpp ⇒ %s强（截至 %s）"
                    % (sp, who, r.get("as_of") or "—")}


def _ex_policy_bottom(day: Optional[str]) -> Optional[Dict]:
    """政策底：几项条件达成（国家队增持公告 / 宽基 ETF 份额 / 回购增持强度）。

    ⚠️ 达成 ≠ 买点。它是"下方有承接盘"的**环境判断**，不是入场信号
       （`policy_bottom_watch` 自己的 `position_hint` 措辞就是"分批"而非"买入"）。
    """
    from app import policy_bottom_watch as pbw
    r = pbw.load(day) or {}
    if not r.get("items"):
        return None
    n = int(r.get("n_checked") or 0)
    tot = int(r.get("n_total") or 0)
    hint = str(r.get("position_hint") or "").strip()
    if r.get("crossed_4"):
        return {"state": "warn",
                "text": "政策底 %d/%d 项达成（%s）⇒ 下方有承接，但这是环境判断不是入场信号"
                        % (n, tot, hint or "可分批")}
    return {"state": "ok", "text": "政策底 %d/%d 项（%s）" % (n, tot, hint or "未达成")}


# ★ 顺序即结论里的展示顺序：**先危险、后中性**
_EXTRACTORS = (
    ("keyLv", "指数关键位", _ex_key_level),
    ("rg", "震荡区间", _ex_range),
    ("pbw", "政策底", _ex_policy_bottom),
    ("crowd", "拥挤赛道", _ex_crowd),
    ("style", "风格分化", _ex_style),
)

# 尚未接入判读的观察器（数据在页面上有，但本模块还没写 extractor）。
# ⚠️ 显式列出而不假装"已覆盖"—— 与"缺失就说缺失"同一条纪律。
_NOT_WIRED = (
    ("scen", "推演证伪"),
    ("aiBasket", "AI 硬件篮子"),
    ("xmk", "跨市场异动"),
    ("ppl", "人物立场"),
    ("copper", "铜裁决器"),
    ("tell", "危险信号"),
    ("ws", "盘中变化检测"),
    ("bd", "市场底清单"),
)

_STATE_CN = {"alert": "需处理", "warn": "注意", "info": "中性", "ok": "正常",
             "unavailable": "取不到"}


def digest(day: Optional[str] = None, refresh: bool = False) -> Dict:
    """观察器判读摘要（300 秒缓存）。

    返回：
      {items: [{key, label, state, state_cn, text}],
       n_alert, n_warn, n_ok, n_unavailable,
       not_wired: [{key, label}],
       note}
    """
    key = str(day or "")
    now = time.time()
    if (not refresh and _CACHE.get("val") is not None
            and _CACHE.get("key") == key
            and now - float(_CACHE.get("ts") or 0) < _CACHE_TTL):
        return _CACHE["val"]

    items: List[Dict] = []
    for k, label, fn in _EXTRACTORS:
        try:
            r = fn(day)
        except Exception as e:
            # ASCII（铁律⑥）
            print(f"[observer-digest] {k} failed: {str(e)[:70]}")
            r = {"state": "unavailable", "text": "取不到（%s）" % str(e)[:40]}
        if not r:
            r = {"state": "unavailable", "text": "无数据"}
        items.append({"key": k, "label": label,
                      "state": r.get("state") or "unavailable",
                      "state_cn": _STATE_CN.get(r.get("state") or "", "—"),
                      "text": r.get("text") or ""})

    cnt = {}
    for it in items:
        cnt[it["state"]] = int(cnt.get(it["state"]) or 0) + 1

    res = {
        "ok": True, "date": day,
        "items": items,
        "n_alert": cnt.get("alert", 0),
        "n_warn": cnt.get("warn", 0),
        "n_ok": cnt.get("ok", 0),
        "n_unavailable": cnt.get("unavailable", 0),
        "not_wired": [{"key": k, "label": lb} for k, lb in _NOT_WIRED],
        "note": ("只做读数转述，不预测涨跌；`unavailable` 表示取不到（**不等于**正常）。"
                 "以下 %d 块尚未接入判读：%s"
                 % (len(_NOT_WIRED), "、".join(lb for _, lb in _NOT_WIRED))),
    }
    _CACHE.update({"ts": now, "key": key, "val": res})
    return res
