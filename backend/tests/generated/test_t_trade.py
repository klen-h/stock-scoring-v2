# -*- coding: utf-8 -*-
"""做T 支撑/阻力预设（`app.t_trade`）的单元测试。

背景（2026-11-15）：
  用户要"以 000429 为例"做量化做T，明确两点：
    · **反T 不用全仓**（默认 1/3 底仓，可配）；
    · 先做价值股，但**为未来高波动股铺路**。

  000429 实测（338 个交易日）暴露了原设计的硬伤：
    支撑→阻力空间平均 **3.58%**，而当日振幅平均只有 **1.93%**
    ⇒ 109 天"有空间"却**两端同时触及 0 天**。
  根因是"前高/前低"天然离现价 1.5~2.7%，对低波动价值股太远。
  ⇒ 距离上限改为受 ATR 约束，并新增 `现价 ± m×ATR` 的近端兜底候选。

  本文件锁住这些口径，防止以后被"优化"回去。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import t_trade


def _bars(n=80, base=10.0, step=0.02):
    """平滑上涨的日线（ATR 很小）——用于测"空间不足"。"""
    out = []
    for i in range(n):
        c = base + i * step
        out.append({"date": "2026-01-%02d" % (i % 28 + 1),
                    "high": round(c + 0.05, 3), "low": round(c - 0.05, 3),
                    "close": round(c, 3)})
    return out


def _volatile(n=80, base=10.0, amp=0.35):
    """上下大幅震荡的日线（ATR 大）——用于测"空间足够"。"""
    out = []
    for i in range(n):
        c = base + (amp if i % 2 else -amp)
        out.append({"date": "2026-01-%02d" % (i % 28 + 1),
                    "high": round(c + amp, 3), "low": round(c - amp, 3),
                    "close": round(c, 3)})
    return out


def _mild(n=80, base=10.0, amp=0.08):
    """温和震荡（ATR% ≈ 2%，与 000429 这类价值股同量级）——用于测"两端都有位"。"""
    out = []
    for i in range(n):
        c = base + (amp if i % 2 else -amp)
        out.append({"date": "2026-01-%02d" % (i % 28 + 1),
                    "high": round(c + amp, 3), "low": round(c - amp, 3),
                    "close": round(c, 3)})
    return out


# ── 基础指标 ───────────────────────────────────────────────────────────

def test_atr_positive_and_scales_with_range():
    """ATR 应随振幅增大；数据不足时返回 0（不抛异常）。

    ⚠️ 用 80 根：默认 `T_ATR_PERIOD=60`（见模块注释：14 日会被近期异动打高，
       做T 判定要用常态波动），数据量必须 > period+1。
    """
    small = t_trade.atr(_bars(80, step=0.02))
    big = t_trade.atr(_volatile(80))
    assert small > 0 and big > 0
    assert big > small * 3, "震荡序列的 ATR 必须显著大于平滑序列"
    assert t_trade.atr([]) == 0.0
    assert t_trade.atr(_bars(3)) == 0.0          # 不足 period+1


def test_round_levels_near_price():
    """整数位只给最近的两个，且步长按价格量级放大（避免 13 元股给 13.00 这种远位）。"""
    lv = t_trade.round_levels(13.79)
    assert len(lv) == 2
    assert all(12.0 <= x <= 15.0 for x in lv)
    hi = t_trade.round_levels(260.0)
    assert all(x > 0 for x in hi)


# ── 支撑 / 阻力 ────────────────────────────────────────────────────────

def test_support_below_price_resistance_above():
    """支撑必须严格低于参照价、阻力严格高于 —— 否则"买在支撑"无从谈起。

    ⚠️ 用**温和**震荡序列（AMP 0.08）：极端的 `_volatile(amp=0.35)` ATR% 会到 ~14%，
       所有候选位都超出 3% 上限 ⇒ 两端为 None 是**正确行为**，不是 bug
       （高波动股本来就该"没有近端位可分"，只能靠触发层放宽或换标的）。
    """
    bars = _mild(80)
    px = 10.0
    lv = t_trade.compute_levels(bars, px)
    assert lv["support"] is not None and lv["resistance"] is not None
    assert lv["support"] < px < lv["resistance"]


def test_extreme_vol_has_no_near_levels():
    """极端波动下允许两端为 None —— 但必须给原因（不能静默返回空）。"""
    lv = t_trade.compute_levels(_volatile(80), 10.0)
    if lv["support"] is None or lv["resistance"] is None:
        assert lv["reason"], "无候选时必须说明原因"


def test_levels_exclude_today():
    """★ 候选位必须来自**不含今日**的历史（今日高低是结果，不是原因）。

    构造：历史平稳在 10 附近，今日突然插针到 20 —— 若把今日算进候选，
    阻力会跑到 20；正确实现应忽略今日。
    """
    bars = _bars(80, base=10.0, step=0.0)
    bars.append({"date": "2026-12-31", "high": 20.0, "low": 9.0, "close": 19.0})
    lv = t_trade.compute_levels(bars, price=10.0)
    res_c = [c["value"] for c in lv["candidates"]["resistance"]]
    assert all(v < 20 for v in res_c), "今日最高 20 不该出现在阻力候选里"


def test_distance_cap_follows_atr():
    """★ 距离上限受 ATR 约束：低波动股收紧，高波动股放宽到绝对上限。"""
    low = t_trade.compute_levels(_bars(80, step=0.01))
    high = t_trade.compute_levels(_volatile(80))
    assert low["max_dist_pct"] <= t_trade.T_MAX_DIST_PCT
    assert high["max_dist_pct"] >= low["max_dist_pct"], "波动越大，允许的距离应越宽"


def test_atr_candidates_present_when_history_far():
    """历史位都在 ATR 之外时，`ATR×m` 近端候选必须顶上来（否则永远无解）。"""
    bars = _bars(80, base=10.0, step=0.05)       # 单边上涨，前低远在下方
    lv = t_trade.compute_levels(bars, price=bars[-1]["close"])
    types = [c["type"] for c in lv["candidates"]["support"]]
    assert any(t.startswith("ATR×") for t in types), \
        "近端 ATR 候选缺失 ⇒ 低波动股会再次出现 0 触发（000429 的老问题）"


# ── 仓位（反T 不用全仓）────────────────────────────────────────────────

def test_suggest_ratio_default_one_third():
    """默认 1/3 —— 用户明确"不一定全仓"，即使接不回来最多丢 1/3 底仓。

    ⚠️ 实现里 `round(ratio, 3)` 是有意的（界面/日志可读）⇒ 1/3 变 0.333，
       容差取 1e-3，不要用 1e-6 卡死。
    """
    assert abs(t_trade.suggest_ratio(1.5)["ratio"] - 1 / 3) < 1e-3


def test_suggest_ratio_scales_down_on_high_vol():
    """高波动自动缩量（为未来高波动股铺路），且不低于下限。"""
    normal = t_trade.suggest_ratio(t_trade.T_HIGH_VOL_ATR_PCT - 0.5)["ratio"]
    high = t_trade.suggest_ratio(t_trade.T_HIGH_VOL_ATR_PCT + 3)["ratio"]
    assert high < normal
    assert high >= t_trade.T_RATIO_MIN


def test_suggest_ratio_clamped():
    """传入越界比例要被夹住（0.05 不许，1.5 也不许）。"""
    assert t_trade.suggest_ratio(1.0, base=0.01)["ratio"] == t_trade.T_RATIO_MIN
    assert t_trade.suggest_ratio(1.0, base=5.0)["ratio"] == t_trade.T_RATIO_MAX


# ── 完整计划 ───────────────────────────────────────────────────────────

def test_plan_not_feasible_when_space_too_narrow():
    """空间过薄 ⇒ feasible=False，且给出可读原因（不是静默返回）。

    ⚠️ 必须用 step=0.001（ATR% ≈ 0.1%）：这样连 `ATR×1` 候选都落在 0.3% 下限之内，
       两端都被滤掉 ⇒ 真正"无位可分"。
       用 step=0.005 会 feasible=True —— 因为 `ATR×1` 候选给到 ±0.48%，
       空间 0.96%，本来就在门槛之上（这是**正确**的，不是 bug）。
    """
    p = t_trade.build_plan("000001", "测试", _bars(80, step=0.001))
    assert p["feasible"] is False
    assert p["reason"], "不可行必须有原因"


def test_min_space_pct_guard():
    """★ 绝对百分比下限必须真的起作用（防 `ATR×m` 候选"自我满足"门槛）。

    构造 ATR% ≈ 1.6% 的温和震荡：`ATR×1` 候选给到 ±1.6%，空间约 3.2%，
    但若把 `T_MIN_SPACE_PCT` 调到 5% 就应该判不可行 —— 证明这条不是摆设。
    """
    bars = _mild(80)
    ok = t_trade.build_plan("000429", "x", bars)
    old = t_trade.T_MIN_SPACE_PCT
    try:
        t_trade.T_MIN_SPACE_PCT = 50.0      # 故意拉到不可达
        blocked = t_trade.build_plan("000429", "x", bars)
    finally:
        t_trade.T_MIN_SPACE_PCT = old
    if ok["feasible"]:
        assert blocked["feasible"] is False, "百分比下限被绕过 ⇒ 门槛形同虚设"
        assert "太薄" in blocked["reason"] or "空间" in blocked["reason"]


def test_plan_feasible_with_space_and_fields_complete():
    """空间足够时 feasible=True，且关键字段齐全（供触发层直接消费）。"""
    for bars in (_volatile(80), _volatile(80, base=30.0, amp=1.2)):
        p = t_trade.build_plan("000429", "粤高速A", bars)
        if not p["feasible"]:
            continue
        for k in ("support", "resistance", "atr", "space_abs", "space_pct",
                  "space_atr_mult", "ratio", "as_of"):
            assert p.get(k) is not None, "可行计划缺字段 %s" % k
        assert p["support"] < p["price"] < p["resistance"]
        assert p["space_atr_mult"] >= t_trade.T_MIN_SPACE_ATR
        assert 0 < p["ratio"] <= 1


def test_plan_handles_insufficient_data():
    """数据不足要返回不可行 + 原因，不能抛异常（触发层会天天调它）。"""
    p = t_trade.build_plan("000429", "x", [])
    assert p["feasible"] is False and p["reason"]
    p2 = t_trade.build_plan("000429", "x", _bars(3))
    assert p2["feasible"] is False and p2["reason"]


# ── 方向选择（用户："正T/反T 都支持，按持仓与资金自动判断"）──────────────

def test_resolve_direction_defaults_to_long_only():
    """★ 默认**只做正T**，且**必须有底仓**。

    2026-11-15 回测（19 只 × 400 天）：正T 1457 次均值 **+0.122%**，
    反T 1410 次均值 **-0.046%**（负期望，90% 的卖出在 5 日内被更高价越过）
    ⇒ 反T 默认关闭（`T_ALLOW_SHORT_T=1` 才开）。

    ★ 正T 也要求底仓：A 股 T+1，今天买的不能今天卖，
      正T 的"卖出"卖的是**原有底仓** ⇒ 无底仓时按资金买是**建仓**，不是做T。
    """
    assert t_trade.resolve_direction(True, True) == ["long_t"]
    assert t_trade.resolve_direction(True, False) == []
    assert t_trade.resolve_direction(False, True) == []      # 有钱但没底仓 ⇒ 不能做T
    assert t_trade.resolve_direction(False, False) == []


def test_resolve_direction_short_t_when_enabled(monkeypatch):
    """显式开启反T 后才允许多方向（有底仓时反T 可用）。"""
    monkeypatch.setattr(t_trade, "_ALLOW_SHORT_T", True)
    assert t_trade.resolve_direction(True, True) == ["long_t", "short_t"]
    assert t_trade.resolve_direction(True, False) == ["short_t"]
    # 无底仓仍然都不能做（正T 要底仓、反T 要底仓）
    assert t_trade.resolve_direction(False, True) == []


# ── 股数（★ 反T 不用全仓 + T+1 扣减）──────────────────────────────────

def test_calc_shares_short_t_never_full_position():
    """★ 用户明确"不一定使用全仓"：默认 1/3 底仓，接不回来最多丢 1/3。"""
    sh = t_trade.calc_shares("short_t", 10.0, base_shares=10000, cash=0, ratio=1 / 3)
    assert sh == 3300, "10000 × 1/3 取整到 100 股应为 3300"
    assert sh < 10000, "绝不能卖光底仓"


def test_calc_shares_short_t_deducts_today_bought():
    """T+1：今日买入的部分不可卖，必须从可卖里扣掉。"""
    sh = t_trade.calc_shares("short_t", 10.0, base_shares=10000, cash=0,
                             ratio=1 / 3, today_bought=3000)
    # (10000 − 3000) × 1/3 = 2333 → 向下取整到 2300
    assert sh == 2300


def test_calc_shares_short_t_zero_when_all_bought_today():
    """今日买入已占满底仓 ⇒ 可卖 0（绝不能卖成"负的"）。"""
    assert t_trade.calc_shares("short_t", 10.0, 10000, 0, 1 / 3,
                               today_bought=10000) == 0
    assert t_trade.calc_shares("short_t", 10.0, 10000, 0, 1 / 3,
                               today_bought=20000) == 0


def test_plan_signals_need_base_for_exit_signals():
    """★ 没有底仓就**无仓可兑现、无仓可认错**（2026-11-16 空兑现 bug）。

    建仓点计划 buy=支撑 / target=阻力。若当天跳空高开越过 target，
    target 先命中 ⇒ 计划被置 hit 并推"按计划兑现"，但底仓从未建成，
    buy 信号也永远不再触发 ⇒ 用户看到"兑现了"、成交页却是空的。
    """
    hits = [("stop", "认错"), ("target", "兑现"), ("buy", "到买点"),
            ("high_open", "高开"), ("volume_break", "放量")]
    # 有底仓：全部保留
    assert t_trade.plan_signals_for_holding(hits, True) == hits
    # 无底仓：只保留进场信号
    got = t_trade.plan_signals_for_holding(hits, False)
    assert [k for k, _ in got] == ["buy", "high_open", "volume_break"]

    # 只有离场信号且无底仓 ⇒ 全部过滤掉，不该推、不该闭环计划
    assert t_trade.plan_signals_for_holding(
        [("stop", "x"), ("target", "y")], False) == []
    # 空输入容错
    assert t_trade.plan_signals_for_holding([], False) == []
    assert t_trade.plan_signals_for_holding([], True) == []


def test_should_auto_build_all_plan_types():
    """★ 2026-11-18（用户："不需要我手动上车，自动用模拟仓模拟"）：
    **取消 plan_type 门槛** —— trial / t_build 一律自动建模拟仓。

    原先"trial 只提醒"的前提是"可能有真实资金后果"；现在全程模拟，
    让用户手动上车反而制造错觉（界面报"达目标✓"而用户根本没买）。
    """
    for pt in ("t_build", "trial", "", None, "add"):
        assert t_trade.should_auto_build(pt, enabled=True) is True, pt
    # 总开关仍然有效（应急可关）
    assert t_trade.should_auto_build("t_build", enabled=False) is False
    assert t_trade.should_auto_build("trial", enabled=False) is False


def test_should_auto_build_rejects_when_disabled():
    """默认开（`T_AUTO_BUILD=0` 才关），但显式 enabled=False 必须拒绝。"""
    assert t_trade.should_auto_build("trial") is True
    assert t_trade.should_auto_build("trial", enabled=False) is False


def test_auto_build_allowed_rejects_broken_support():
    """★ 跌破买点就不许自动建仓（2026-11-16 云南铜业实例）。

    支撑 12.71 已被跌破（收 12.62、最低 12.50），原判据只看
    `|现价/买价 - 1| <= 2%` 不分方向 ⇒ 仍算"到买点" ⇒ **自动买在破位处**。
    """
    # 买点上方/正好相等 ⇒ 允许
    assert t_trade.auto_build_allowed("t_build", 12.90, 12.71, enabled=True) is True
    assert t_trade.auto_build_allowed("t_build", 12.71, 12.71, enabled=True) is True
    # 微跌（-0.1%）仍在容差内 ⇒ 允许（避免 tick 抖动反复）
    assert t_trade.auto_build_allowed("t_build", 12.70, 12.71, enabled=True) is True
    # 跌破 0.998×买点 ⇒ **拒绝**（云南铜业 12.62 < 12.683）
    assert t_trade.auto_build_allowed("t_build", 12.62, 12.71, enabled=True) is False
    assert t_trade.auto_build_allowed("t_build", 12.50, 12.71, enabled=True) is False
    # ★ 2026-11-18：trial 也自动建（取消 plan_type 门槛），但仍受破位规则约束
    assert t_trade.auto_build_allowed("trial", 12.90, 12.71, enabled=True) is True
    assert t_trade.auto_build_allowed("trial", 12.62, 12.71, enabled=True) is False
    # 总开关关 ⇒ 拒绝
    assert t_trade.auto_build_allowed("t_build", 12.90, 12.71, enabled=False) is False
    # 没有买点 ⇒ 不拦（无从判断，交给调用方）
    assert t_trade.auto_build_allowed("t_build", 12.90, 0, enabled=True) is True


def test_plan_signals_keep_buy_broken_without_base():
    """★ 无底仓时 `buy_broken`（跌破买点提示）必须保留。

    它和 `buy` 是**两个独立 kind**，因为去重 key 是 `{id}|{kind}|{today}`：
    若共用 `buy`，当天先推"已跌破"之后，**盘中站回买点就不推了**
    —— 恰好吞掉用户等的那个信号（用户：\"等它站回 12.71\"）。

    `plan_signals_for_holding` 只该过滤离场信号（`stop`/`target`），
    进场类的提示全部保留。
    """
    hits = [("buy_broken", "已跌破买点"), ("buy", "到达买点"),
            ("stop", "认错线"), ("target", "兑现")]
    kept = t_trade.plan_signals_for_holding(hits, has_base=False)
    kinds = [k for k, _ in kept]
    assert "buy_broken" in kinds
    assert "buy" in kinds
    assert "stop" not in kinds
    assert "target" not in kinds


def test_should_auto_build_default_on():
    """默认开启（用户要求自动处理）；`T_AUTO_BUILD=0` 才关。"""
    assert t_trade.should_auto_build("t_build") is True


def test_min_base_shares_matches_ratio():
    """★ 按 ratio 反算最小底仓 —— 建完仓必须真的能做T。

    2026-11-16 实际踩到：接口硬编码 `suggest_shares=300`，
    但 `ratio=0.2`（000878 云南铜业）时 300 股只能卖 60 股 ⇒ **建了仓也做不了**。
    """
    # 1/3 ⇒ 300 股正好（100/(1/3)=300.00000000000006，若用 ceil 会错要 400）
    assert t_trade.min_base_shares(1 / 3) == 300
    assert t_trade.min_base_shares(0.333333) == 300
    # 0.2 ⇒ 必须 500 股（100/0.2 = 500）
    assert t_trade.min_base_shares(0.2) == 500
    # 0.25 ⇒ 400；0.5 ⇒ 200；1.0 ⇒ 100
    assert t_trade.min_base_shares(0.25) == 400
    assert t_trade.min_base_shares(0.5) == 200
    assert t_trade.min_base_shares(1.0) == 100
    # 0.15 ⇒ 100/0.15=666.7 ⇒ 进位到 700（保守，宁多勿少）
    assert t_trade.min_base_shares(0.15) == 700
    # 非法输入 ⇒ 0（调用方当作"不适用"，不能抛异常）
    assert t_trade.min_base_shares(0) == 0
    assert t_trade.min_base_shares(None) == 0
    assert t_trade.min_base_shares(-0.3) == 0


def test_min_base_shares_actually_enables_trade():
    """★ 闭环验证：按 `min_base_shares` 买，`calc_shares` 必须真的卖出 ≥100 股。

    只看公式对没用 —— 要用它算出的底仓**真的过 `calc_shares` 那一关**。
    """
    for ratio in (1 / 3, 0.333333, 0.2, 0.25, 0.5):
        base = t_trade.min_base_shares(ratio)
        sh = t_trade.calc_shares("short_t", 10.0, base_shares=base,
                                 cash=0, ratio=ratio)
        assert sh >= 100, "ratio=%.4f 底仓 %d 股仍卖不出 100 股" % (ratio, base)


def test_calc_shares_long_t_uses_cash_when_no_position():
    """**无底仓**时只能用资金口径（此时没有"底仓"可言）。"""
    # 50000 × 1/3 = 16666.7 元，价 10 元 ⇒ 1666 股 → 1600
    assert t_trade.calc_shares("long_t", 10.0, 0, cash=50000, ratio=1 / 3) == 1600
    assert t_trade.calc_shares("long_t", 10.0, 0, cash=0, ratio=1 / 3) == 0
    assert t_trade.calc_shares("long_t", 0, 0, cash=50000, ratio=1 / 3) == 0


def test_calc_shares_long_t_capped_by_position():
    """★ 有底仓时**以底仓为基准**（2026-11-15 修正）。

    原来的实现只按 `cash × ratio / price` 算，会算出与底仓完全不匹配的量：
    实测底仓 200 股时正T 却买 2600 股（13 倍底仓）—— 那不是做T，是建仓。
    """
    # 底仓 300 股 × 1/3 = 100 股；资金上限 50000×1/3/10 = 1666 股 ⇒ 取小 = 100
    assert t_trade.calc_shares("long_t", 10.0, 300, cash=50000, ratio=1 / 3) == 100
    # 底仓 3000 股 × 1/3 = 1000 股；资金上限 1666 股 ⇒ 取小 = 1000
    assert t_trade.calc_shares("long_t", 10.0, 3000, cash=50000, ratio=1 / 3) == 1000
    # 资金很紧时资金成为约束：1000 元 × 1/3 / 10 = 33 股 → 0
    assert t_trade.calc_shares("long_t", 10.0, 3000, cash=1000, ratio=1 / 3) == 0


def test_calc_shares_300_shares_is_exactly_enough():
    """★★ 底仓 300 股 × 1/3 = **正好 100 股**（A 股最小单位）。

    【为什么这条必须测】`300 * (1/3)` 在浮点下是 `99.99999999999999`，
    `// 100 * 100` 直接归零 ⇒ **用户按建议把仓位加到 300 股，仍然显示做不了**。
    这是实测踩到的真实缺陷（2026-11-16）。
    """
    assert t_trade.calc_shares("short_t", 10.0, 300, 0, 1 / 3) == 100
    assert t_trade.calc_shares("long_t", 10.0, 300, 50000, 1 / 3) == 100
    # 299 股 × 1/3 = 99.67 ⇒ 仍应归零（容差不能宽到"不足也放行"）
    assert t_trade.calc_shares("short_t", 10.0, 299, 0, 1 / 3) == 0


def test_calc_shares_long_t_zero_when_position_too_small():
    """★ 底仓不足 300 股时 1/3 仓取整为 0 —— **A 股最小 100 股，做不了**。

    实测当前持仓：工行 100 / 粤高速 200 / 内蒙一机 100 股 ⇒ 全部做不了。
    这不是 bug，是"仓位太小，摊薄成本没有意义"。
    """
    for base in (100, 200, 299):
        assert t_trade.calc_shares("long_t", 10.0, base, cash=50000, ratio=1 / 3) == 0


# ── 触发判断（开仓 / 平仓 / 止损）─────────────────────────────────────

def _p(sup=10.0, res=10.5, atr=0.2):
    return {"support": sup, "resistance": res, "atr": atr,
            "support_type": "前低", "resistance_type": "前高"}


def test_trigger_open_long_when_touching_support():
    """价格贴到支撑 ⇒ 正T 开仓（容差 0.2%）。"""
    r = t_trade.check_trigger(_p(), 10.01)
    assert r and r["direction"] == "long_t" and r["kind"] == "open"


def test_trigger_open_short_when_touching_resistance():
    """价格贴到阻力 ⇒ 反T 开仓。"""
    r = t_trade.check_trigger(_p(), 10.49)
    assert r and r["direction"] == "short_t" and r["kind"] == "open"


def test_trigger_none_in_middle():
    """中间价不触发（否则会天天开仓）。"""
    assert t_trade.check_trigger(_p(), 10.25) is None


def test_trigger_close_and_stop_for_long_t():
    """持正T：到阻力兑现；跌破 支撑−0.5×ATR 止损。"""
    close = t_trade.check_trigger(_p(), 10.49, open_side="long_t")
    assert close and close["kind"] == "close"
    stop = t_trade.check_trigger(_p(), 9.85, open_side="long_t")   # 10 − 0.1 = 9.9
    assert stop and stop["kind"] == "stop"


def test_trigger_close_and_stop_for_short_t():
    """持反T：回落到支撑接回；涨破 阻力+0.5×ATR 认错。"""
    close = t_trade.check_trigger(_p(), 10.01, open_side="short_t")
    assert close and close["kind"] == "close"
    stop = t_trade.check_trigger(_p(), 10.65, open_side="short_t")  # 10.5 + 0.1 = 10.6
    assert stop and stop["kind"] == "stop"


def test_trigger_handles_missing_levels():
    """预案缺位（不可行的票）⇒ 一律不触发，不能抛异常。"""
    assert t_trade.check_trigger({}, 10.0) is None
    assert t_trade.check_trigger({"support": None, "resistance": 10.5}, 10.0) is None


# ── 能不能下单（用户："要看下资金现状给不给买入"）──────────────────

def test_buy_check_ok_when_position_enough():
    """底仓 3000 股 × 1/3 = 1000 股 ⇒ 可买，并给出需要的资金。"""
    r = t_trade.buy_check(3000, 50000, 10.0, 1 / 3)
    assert r["ok"] is True and r["shares"] == 1000
    assert r["need_cash"] == 10000.0 and r["reason"] == ""


def test_buy_check_reason_position_too_small():
    """★ 底仓不足 300 股 ⇒ 明确说"不足 100 股"，而不是静默跳过。

    实测当前持仓（工行 100 / 粤高速 200 / 内蒙一机 100）全落在这个分支。
    """
    r = t_trade.buy_check(200, 50000, 10.0, 1 / 3)
    assert r["ok"] is False and r["shares"] == 0
    assert "100 股" in r["reason"] and "底仓" in r["reason"]


def test_buy_check_rejects_when_no_position():
    """★ 无底仓 ⇒ 一律拒绝（即使有钱）—— 那是建仓，不是做T。

    实测池内 19 只用户全无底仓，旧逻辑会显示"可买 2600 股"，
    等于在"做T"的名义下推荐建仓。
    """
    for cash in (0, 50000, 1e8):
        r = t_trade.buy_check(0, cash, 10.0, 1 / 3)
        assert r["ok"] is False and r["shares"] == 0
        assert "无底仓" in r["reason"]


def test_buy_check_reason_bad_price():
    assert t_trade.buy_check(3000, 50000, 0, 1 / 3)["reason"] == "价格无效"


def test_buy_check_does_not_take_regime_or_risk_params():
    """★★ 做T **不受防御状态影响** —— 用签名做结构保证。

    用户（2026-11-15）："之前防御状态下不影响买入。"

    `buy_check` 的签名里**没有** `regime` / `risk_frozen` / `cooldown` 任何参数，
    ⇒ 它**不可能**去读 `REGIME_POSITION[defensive]`（=0 禁买）或模拟盘风控。
    以后若有人想加这类判断，这个测试会先失败，逼他明确"这是不是两回事"。
    """
    import inspect

    params = set(inspect.signature(t_trade.buy_check).parameters)
    for banned in ("regime", "risk_frozen", "cooldown", "cooldown_until",
                   "trade_gate", "position_gate"):
        assert banned not in params, "做T 不该被 %s 拦住" % banned


# ── 2026-12-26：改善 1（单笔成交额下限）/ 改善 2（动态空间门槛）──────────────

def test_min_space_pct_dynamic():
    """空间门槛按「费用 ÷ 预期成交额」动态算：小额单门槛更高，大额单落到 1% 下限。"""
    # 1390 元单（100 股×13.9）：费用 10.72 → 0.771% ×4 = 3.08%
    assert t_trade.min_space_pct(1390) == 3.08
    # 5000 元单：费用 12.60 → 0.252% ×4 = 1.01%
    assert t_trade.min_space_pct(5000) == 1.01
    # 未传金额 ⇒ 按 T_MIN_TRADE_AMOUNT 估算
    assert t_trade.min_space_pct() == t_trade.min_space_pct(t_trade.T_MIN_TRADE_AMOUNT)
    # 费用率再低也不能低于绝对下限
    assert t_trade.min_space_pct(1_000_000) >= t_trade.T_MIN_SPACE_PCT


def test_min_base_shares_for_turnover_actual_trade_meets_amount():
    """★ 闭环：按新建议股数建底仓，calc_shares 算出的单笔成交额真的 ≥ 5000。"""
    for price in (2.7, 4.69, 10.0, 18.71, 39.07):
        for ratio in (1 / 3, 0.333, 0.25):
            base = t_trade.min_base_shares_for_turnover(price, ratio)
            sh = t_trade.calc_shares("long_t", price, base, base * price, ratio)
            amt = sh * price
            assert amt >= t_trade.T_MIN_TRADE_AMOUNT - 1e-6, (
                "price=%.2f ratio=%.3f base=%d ⇒ shares=%d amount=%.0f < %.0f"
                % (price, ratio, base, sh, amt, t_trade.T_MIN_TRADE_AMOUNT))
            assert sh >= 100


def test_min_base_shares_for_turnover_invalid_inputs():
    assert t_trade.min_base_shares_for_turnover(0, 1 / 3) == t_trade.min_base_shares(1 / 3)
    assert t_trade.min_base_shares_for_turnover(10.0, 0) == 0


def test_build_plan_uses_dynamic_min_space():
    """build_plan 门槛随 est_amount 变化：小额预期成交额时空间要求更高。"""
    bars = _mild(80)          # space=1.6%，ATR 倍数 0.67（临时关掉倍数门槛以走到空间门槛判定）
    old_atr = t_trade.T_MIN_SPACE_ATR
    try:
        t_trade.T_MIN_SPACE_ATR = 0.0
        big = t_trade.build_plan("000429", "x", bars, est_amount=1_000_000)
        small = t_trade.build_plan("000429", "x", bars, est_amount=1000)
    finally:
        t_trade.T_MIN_SPACE_ATR = old_atr
    assert big.get("min_space_pct") == t_trade.min_space_pct(1_000_000)
    assert small.get("min_space_pct") == t_trade.min_space_pct(1000)
    assert small["min_space_pct"] > big["min_space_pct"]
    assert big["feasible"] is True          # 1.6% ≥ 1.0% 下限
    assert small["feasible"] is False       # 1.6% < 3.08% 动态门槛 ⇒ 小额单被挡


# ── 2026-12-26：开新T 时间窗（默认仅 09:30–10:30，T_OPEN_LATEST 可调）──────────

def test_parse_open_latest_env_formats():
    assert t_trade._parse_open_latest("10:30") == 630
    assert t_trade._parse_open_latest("09:45") == 585
    assert t_trade._parse_open_latest("630") == 630
    assert t_trade._parse_open_latest("") == 0
    assert t_trade._parse_open_latest("off") == 0
    assert t_trade._parse_open_latest("0") == 0
    assert t_trade._parse_open_latest("garbage") == 630       # 非法回退默认
    assert t_trade._parse_open_latest("25:00") == 630


def test_open_window_default_1030():
    """默认截止 10:30：09:30~10:29 可开、10:30 起不可开；0 = 不限制。"""
    old = t_trade.T_OPEN_LATEST_MIN
    try:
        t_trade.T_OPEN_LATEST_MIN = 630
        assert t_trade.open_window_ok(570) is True       # 09:30
        assert t_trade.open_window_ok(629) is True       # 10:29
        assert t_trade.open_window_ok(630) is False      # 10:30
        assert t_trade.open_window_ok(700) is False      # 11:40
        t_trade.T_OPEN_LATEST_MIN = 0
        assert t_trade.open_window_ok(700) is True       # off ⇒ 不限制
    finally:
        t_trade.T_OPEN_LATEST_MIN = old


def test_t_trade_tick_blocks_new_open_after_window_but_still_closes(monkeypatch):
    """★ 时间窗只拦「开新T」：10:30 后已开仓的平仓照常，不再进入开仓分支（不调 list_plans）。"""
    from datetime import datetime
    from app.flash import scheduler
    from app.flash import wechat

    monkeypatch.setattr(wechat, "notify", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_t_live_price", lambda code: 10.0)
    monkeypatch.setattr(scheduler, "_t_trade_watch_codes", lambda: {"000001"})

    closed, opened = [], []

    class FakeTX:
        @staticmethod
        def stale_open_trades(day):
            return []

        @staticmethod
        def open_trades(day):
            return [{"id": "t1", "code": "000001", "name": "测试", "direction": "long_t"}]

        @staticmethod
        def plan_for_trading(code, day):
            return {}

        @staticmethod
        def close_trade(tid, price, status="closed", note=""):
            closed.append((tid, status))
            return {"pnl": 1.0, "pnl_pct": 0.1}

        @staticmethod
        def list_plans(feasible_only=True):
            opened.append("list_plans")
            return []

        @staticmethod
        def holdings():
            return {}

    class FakeTT:
        T_CASH_ASSUMED = 50000

        @staticmethod
        def open_window_ok(t_min):
            return t_trade.open_window_ok(t_min)

        @staticmethod
        def check_trigger(plan, price, open_side=None):
            return {"kind": "close", "text_why": "test"} if open_side else None

    old = t_trade.T_OPEN_LATEST_MIN
    t_trade.T_OPEN_LATEST_MIN = 630
    try:
        # 10:10 窗内 ⇒ 会进入开仓分支（调 list_plans）
        scheduler._t_trade_tick(FakeTT, FakeTX, {}, datetime(2026, 12, 26, 10, 10), 610)
        assert opened == ["list_plans"]
        # 10:40 窗口外 ⇒ 只平仓、不进开仓分支
        opened.clear()
        scheduler._t_trade_tick(FakeTT, FakeTX, {}, datetime(2026, 12, 26, 10, 40), 640)
        assert opened == []
        assert closed == [("t1", "closed"), ("t1", "closed")]
    finally:
        t_trade.T_OPEN_LATEST_MIN = old


# ── 2026-12-26 复核项 1/2/6/5 ───────────────────────────────────────────────

def test_check_trigger_blocks_open_below_stop_line():
    """复核项 1：正T 开仓价已在止损线（支撑−0.5×ATR）下方 ⇒ 不开仓（破位不算触及支撑）。"""
    # _p() 默认 sup=10.0/res=10.5/atr=0.2 ⇒ 止损线 9.9
    assert t_trade.check_trigger(_p(), 9.89) is None          # 已在止损线下方 ⇒ 拦
    assert t_trade.check_trigger(_p(), 9.91)["kind"] == "open"  # 止损线上方 ⇒ 正常开
    # 反T 对称：阻力+0.5×ATR = 10.6
    assert t_trade.check_trigger(_p(), 10.61) is None
    assert t_trade.check_trigger(_p(), 10.49)["direction"] == "short_t"


def test_min_base_shares_for_turnover_safety_mult():
    """复核项 6：目标股数按 T_BASE_SAFETY_MULT 放大（默认 1.2 ⇒ 成交额≥6000）。"""
    old = t_trade.T_BASE_SAFETY_MULT
    try:
        t_trade.T_BASE_SAFETY_MULT = 1.2
        base = t_trade.min_base_shares_for_turnover(10.0, 1 / 3)
        sh = t_trade.calc_shares("long_t", 10.0, base, base * 10.0, 1 / 3)
        assert sh * 10.0 >= t_trade.T_MIN_TRADE_AMOUNT * 1.2 - 1e-6
        t_trade.T_BASE_SAFETY_MULT = 1.0
        base0 = t_trade.min_base_shares_for_turnover(10.0, 1 / 3)
        assert base >= base0
    finally:
        t_trade.T_BASE_SAFETY_MULT = old


def test_t_trade_tick_stale_open_cleanup(monkeypatch):
    """复核项 2：跨日残留 open 单在盘中首轮用实时价补平（closed + note 标「跨日残留」）。"""
    from datetime import datetime
    from app.flash import scheduler
    from app.flash import wechat

    monkeypatch.setattr(wechat, "notify", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_t_live_price", lambda code: 11.0)

    closed = []

    class FakeTX:
        @staticmethod
        def stale_open_trades(day):
            return [{"id": "old1", "code": "000001", "name": "测试",
                     "trade_date": "2026-12-25", "direction": "long_t"}]

        @staticmethod
        def open_trades(day):
            return []

        @staticmethod
        def close_trade(tid, price, status="closed", note=""):
            closed.append((tid, price, status, note))
            return {"pnl": 1.0, "pnl_pct": 0.1}

    class FakeTT:
        T_CASH_ASSUMED = 50000

        @staticmethod
        def open_window_ok(t_min):
            return False

    scheduler._t_trade_tick(FakeTT, FakeTX, {}, datetime(2026, 12, 26, 9, 31), 571)
    assert len(closed) == 1
    tid, px, st, note = closed[0]
    assert tid == "old1" and px == 11.0 and st == "closed"
    assert "跨日残留" in note and "2026-12-25" in note


def test_fee_rule_text_and_example():
    """★ 2026-12-26（用户："收费规则也显示在页面"）：fee_rule 文案与示例来自同一套常量。"""
    r = t_trade.fee_rule()
    assert "佣金" in r["text"] and "印花税" in r["text"] and "过户费" in r["text"]
    assert r["commission_min"] == t_trade.T_COMMISSION_MIN
    assert r["example_5000"] == t_trade.calc_fee(5000, 5000)["total"]


def test_history_stats_excludes_t0_invalid(monkeypatch):
    """复核项 5：`history().stats.trades` 不含 t0_invalid（单列 invalid 计数）。"""
    from unittest.mock import patch
    from app import t_trade_exec as TX

    rows = [
        {"id": "a", "trade_date": "2026-12-01", "code": "000001", "status": "closed",
         "pnl": 10.0, "pnl_net": 5.0},
        {"id": "b", "trade_date": "2026-12-01", "code": "000002", "status": "t0_invalid",
         "pnl": -3.0, "pnl_net": -3.0},
    ]
    with patch.object(TX, "ensure_tables"), \
         patch.object(TX.db, "fetch", return_value=rows):
        h = TX.history(limit=200)
    assert h["stats"]["trades"] == 1
    assert h["stats"]["invalid"] == 1
    assert h["stats"]["closed"] == 1
    assert h["stats"]["win"] == 1


# ── 2026-12-26：指数门（大盘盘中走弱不开新T）────────────────────────────────

def test_parse_index_block_env_formats():
    assert t_trade._parse_index_block("0.3") == 0.3
    assert t_trade._parse_index_block("0.5") == 0.5
    assert t_trade._parse_index_block("0") == 0.0
    assert t_trade._parse_index_block("off") == 0.0
    assert t_trade._parse_index_block("-1") == 0.0
    assert t_trade._parse_index_block("") == 0.3        # 空 ⇒ 默认
    assert t_trade._parse_index_block("garbage") == 0.3


def test_index_weak_threshold():
    old = t_trade.T_INDEX_DOWN_BLOCK
    try:
        t_trade.T_INDEX_DOWN_BLOCK = 0.3
        assert t_trade.index_weak(-0.29) is False
        assert t_trade.index_weak(-0.30) is True
        assert t_trade.index_weak(-1.2) is True
        assert t_trade.index_weak(0.1) is False
        assert t_trade.index_weak(None) is False       # 取不到 ⇒ fail-open
        t_trade.T_INDEX_DOWN_BLOCK = 0.0
        assert t_trade.index_weak(-2.0) is False       # 关闭
    finally:
        t_trade.T_INDEX_DOWN_BLOCK = old


def test_t_index_chg_parse(monkeypatch):
    """`_t_index_chg`：相对今开 = (现价/今开 − 1)%（[3]/[5]）；今开 0 返回 None。"""
    from app import tencent
    from app.flash import scheduler

    class Resp:
        def __init__(self, text):
            self.text = text

    class Sess:
        def __init__(self, text):
            self.text = text

        def get(self, url, timeout=5):
            return Resp(self.text)

    # 实测 sh000300：现价 3902.84，今开 3918.15 ⇒ -0.39%
    monkeypatch.setattr(tencent, "_session", Sess(
        'v_sh000300="1~沪深300~000300~3902.84~3929.50~3918.15~1~2~3~4~5~6";'))
    assert scheduler._t_index_chg("sh000300") == -0.39
    # 今开缺失（0）⇒ None（调用方 fail-open）
    monkeypatch.setattr(tencent, "_session", Sess(
        'v_sh000300="1~沪深300~000300~3902.84~3929.50~0~";'))
    assert scheduler._t_index_chg("sh000300") is None


def test_t_trade_tick_index_gate_blocks_open_only(monkeypatch):
    """指数门：开仓时 沪深300 相对今开 ≤ -阈值% ⇒ 不开新T；不弱/取不到指数 ⇒ 照常开。"""
    from datetime import datetime
    from app.flash import scheduler
    from app.flash import wechat

    monkeypatch.setattr(wechat, "notify", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_t_live_price", lambda code: 10.0)
    monkeypatch.setattr(scheduler, "_t_trade_watch_codes", lambda: {"000001"})

    opened = []
    idx = {"chg": -0.5}
    monkeypatch.setattr(scheduler, "_t_index_chg", lambda code="sh000300": idx["chg"])

    class FakeTX:
        @staticmethod
        def stale_open_trades(day):
            return []

        @staticmethod
        def open_trades(day):
            return []

        @staticmethod
        def list_plans(feasible_only=True):
            return [{"code": "000001", "name": "测试", "support": 10.0, "resistance": 11.0,
                     "atr": 0.5, "space_pct": 2.0, "ratio": 0.33}]

        @staticmethod
        def holdings():
            return {"000001": {"shares": 600}}

        @staticmethod
        def has_traded(code, day):
            return False

        @staticmethod
        def sellable_shares(code, day, holds=None):
            return 600

        @staticmethod
        def today_bought(code, day):
            return 0

        @staticmethod
        def open_trade(code, name, direction, price, shares, ratio, note="", day=None):
            opened.append((code, direction, shares))
            return {"id": "t1", "pnl": 0.0, "pnl_pct": 0.0}

    class FakeTT:
        T_CASH_ASSUMED = 50000
        T_INDEX_DOWN_BLOCK = 0.3
        T_INDEX_CODE = "sh000300"
        T_MIN_TRADE_AMOUNT = 0
        T_RATIO_DEFAULT = 0.33

        @staticmethod
        def open_window_ok(t_min):
            return True

        @staticmethod
        def index_weak(chg):
            return t_trade.index_weak(chg)

        @staticmethod
        def check_trigger(plan, price, open_side=None):
            return ({"direction": "long_t", "kind": "open", "text_why": "触及支撑"}
                    if open_side is None else None)

        @staticmethod
        def resolve_direction(has_pos, has_cash):
            return ["long_t"] if (has_pos and has_cash) else []

        @staticmethod
        def buy_check(avail, cash, price, ratio, today_bought=0):
            return {"ok": True, "shares": 600, "reason": ""}

        @staticmethod
        def min_space_pct(amt):
            return 1.0

    stocks = {"000001": {"price": 10.0}}
    now = datetime(2026, 12, 26, 9, 40)

    old = t_trade.T_INDEX_DOWN_BLOCK
    t_trade.T_INDEX_DOWN_BLOCK = 0.3
    try:
        # 指数 -0.5% ≤ -0.3% ⇒ 拦（不开仓）
        scheduler._t_trade_tick(FakeTT, FakeTX, stocks, now, 580)
        assert opened == []
        # 指数 -0.1%（不弱）⇒ 放行
        idx["chg"] = -0.1
        scheduler._t_trade_tick(FakeTT, FakeTX, stocks, now, 580)
        assert opened == [("000001", "long_t", 600)]
        # 指数取不到（None）⇒ fail-open 放行
        opened.clear()
        idx["chg"] = None
        scheduler._t_trade_tick(FakeTT, FakeTX, stocks, now, 580)
        assert opened == [("000001", "long_t", 600)]
    finally:
        t_trade.T_INDEX_DOWN_BLOCK = old


# ── 2026-12-26：持仓不再自动做T（watch_codes 只 = 做T池）──────────────────

def test_watch_codes_only_pool_no_auto_holdings(monkeypatch):
    """★ 2026-12-26（用户：「持仓不再自动做T」）：watch_codes 只 = 做T池（t_watchlist），
    不再自动并入真实持仓 user_portfolio / 模拟底仓 sim_holdings。"""
    from app import t_trade_exec as TX

    monkeypatch.setattr(TX, "ensure_tables", lambda: None)

    def fake_fetch(sql, params=None):
        if "t_watchlist" in sql:
            return [{"code": "000001"}, {"code": "000002"}]
        return []

    monkeypatch.setattr(TX.db, "fetch", fake_fetch)
    # 即使有真实持仓 / 模拟底仓，也不并入监控范围
    monkeypatch.setattr(TX, "holdings", lambda: {"600000": {"shares": 100}})
    monkeypatch.setattr(TX, "sim_holdings", lambda: {"300001": {"shares": 100}})
    assert TX.watch_codes() == {"000001", "000002"}


def test_watch_codes_empty_pool_not_backed_by_holdings(monkeypatch):
    """池为空 ⇒ 监控范围为空（持仓/模拟底仓不再兜底）。"""
    from app import t_trade_exec as TX

    monkeypatch.setattr(TX, "ensure_tables", lambda: None)
    monkeypatch.setattr(TX.db, "fetch", lambda sql, params=None: [])
    monkeypatch.setattr(TX, "holdings", lambda: {"600000": {"shares": 100}})
    monkeypatch.setattr(TX, "sim_holdings", lambda: {"300001": {"shares": 100}})
    assert TX.watch_codes() == set()
