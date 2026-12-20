# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】节假日表跨年告警（2026-12-20）—— 把 `rules.calendar_coverage()` 的
            "缺年份"送到人眼前（调度器 + 日批两条通道共用一套去重）
================================================================================
【为什么需要】
  `rules.HOLIDAYS` 是交易日判定的**兜底表**（fuyao 日历为主源）。跨年后若没录入新年份，
  fuyao 一旦不可用（Key 未配 / 接口挂 / 条数异常）就回退手工表 ⇒ 法定假日被当成交易日：
  日批空跑、信号打错日期、复盘白烧 LLM（2026-10-11 清过 36 个"假日键错位行"）。
  BK-54b 加的 `rules._warn_holidays_coverage()` 只往 stdout 打一行 —— 线上没人看
  Render 日志，等于没有告警。本模块把它变成：**企微推送一次 + 调度器 / 日批日志留痕**。

【纪律】
  1. 判定只在 `rules.calendar_coverage()`（纯函数）—— 本模块只做"去重 + 推送"，不复制判据；
  2. 每个 (年份, 阶段) **至多推一次**，去重落 `schedule_state`
     （task = `calendar_coverage_alert:{年}:{阶段}`，done_date = 实际推送日）。阶段两种：
       `ahead`  距年末 ≤45 天仍缺次年（预警期，还来得及）
       `active` 已跨年仍缺当年（最紧急；与 ahead 是两个键 ⇒ 同一年份至多两条）
  3. 推送失败 / 未配通道 / 去重表读不到 ⇒ **都不标记**：前两者下个周期重试，
     第三种本轮不推（宁缺勿滥，同 `events/alert.py` 的处理）；
  4. `force=True`：一年至多两条，且属于"数据底座要出错"的运维告警
     （同 `data_gaps` 关键表断档的口径，不能被 WECHAT_BUSINESS_ALERTS 开关吃掉）；
  5. `push=False` / `dry_run=True` 只算不推不写（本地验证、测试用）。

用法：
    from app.flash import calendar_guard
    print(calendar_guard.check())                 # 调度器 / 日批调用
    print(calendar_guard.check(push=False))       # 只自检
================================================================================
"""
from app.flash import rules

TAG = "calendar_coverage_alert"


def _key(year: int, stage: str) -> str:
    return f"{TAG}:{year}:{stage}"


def _already_pushed(key: str):
    """True/False = 已知是否推过；None = 去重表读不到（调用方据此本轮不推）。"""
    from app.database import db
    try:
        return bool(db.fetch_one("SELECT done_date FROM schedule_state WHERE task = %s",
                                 (key,)))
    except Exception as e:
        print(f"[calendar_guard] dedupe table unreadable, skip this round: {str(e)[:80]}")
        return None


def _build(year: int, stage: str, cov: dict) -> tuple:
    """组装推送文案 → (title, content)。只陈述事实与动作，不含任何行情 / 交易判断。"""
    through = cov.get("through") or 0
    how = ("**要做的事**：按国务院放假通知把 "
           f"{year} 年加入 `flash/rules.py` 的 `HOLIDAYS`（区间 = 放假起止日；调休上班的周末"
           "交易所不开市，不登记）→ 跑 `pytest tests/generated/test_calendar_coverage.py`"
           " → 部署。")
    tail = "（系统自检 · 每个年份本阶段只提醒一次）"
    if stage == "active":
        title = f"⚠️ 节假日表缺 {year} 年：交易日判定可能出错"
        content = (
            f"**现状**：手工节假日表（`flash/rules.py: HOLIDAYS`）只到 {through} 年，"
            f"{year} 年的法定假期**没有录入**。\n\n"
            "**为什么现在就要处理**：交易日判定以 fuyao 日历为主源，平时不出事；但它是"
            "进程内缓存 + 外部接口 —— Key 未配 / 接口异常 / 条数不足都会**回退手工表**，"
            "那时法定假日会被当成交易日：日批空跑、信号打错日期、复盘白烧 LLM"
            "（2026-10-11 清过 36 个「假日键错位行」）。\n\n"
            f"{how}\n\n{tail}")
    else:
        days = cov.get("days_to_year_end")
        title = f"🔔 节假日表：{year} 年假期尚未录入"
        content = (
            f"距年末还有 **{days} 天**，手工节假日表（`flash/rules.py: HOLIDAYS`）只到 "
            f"{through} 年，**{year} 年尚未录入**。\n\n"
            "**不处理的后果**：现在有 fuyao 日历兜着看不出来；跨年后它一旦不可用"
            "（Key 未配 / 接口异常 / 条数不足），交易日判定就回退手工表 ⇒ 法定假日被当成"
            "交易日：日批空跑、信号打错日期、复盘白烧 LLM。\n\n"
            f"{how}\n\n{tail}")
    return title, content


def check(push: bool = True, now=None, dry_run: bool = False) -> dict:
    """自检 + （缺年份时）企微告警。每个 (年份, 阶段) 至多推一次。

    返回 `rules.calendar_coverage()` 的字段 + pushed / skipped / failed（年份列表）+
    blocked（未推的原因，None 表示无）。`ok=True` 时**不碰库、不推送**。
    """
    cov = rules.calendar_coverage(now)
    out = dict(cov, pushed=[], skipped=[], failed=[], blocked=None)
    if cov["ok"]:
        return out
    year = (now or rules.beijing_now()).year
    plan = [(yr, "active" if yr <= year else "ahead") for yr in cov["missing"]]
    if dry_run or not push:
        out["dry_run"] = [{"year": yr, "stage": st, "key": _key(yr, st),
                           "title": _build(yr, st, cov)[0],
                           "content": _build(yr, st, cov)[1]} for yr, st in plan]
        return out

    from app.flash import wechat
    if not (wechat.WECHAT_WEBHOOK or wechat._hook_for("alert")):
        out["blocked"] = "no wechat channel (WECHAT_WEBHOOK / WECHAT_HOOK_ALERT)"
        return out
    for yr, stage in plan:
        key = _key(yr, stage)
        done = _already_pushed(key)
        if done is None:
            out["blocked"] = "dedupe table unreadable"
            continue
        if done:
            out["skipped"].append(yr)
            continue
        title, content = _build(yr, stage, cov)
        try:
            sent = bool(wechat.notify("alert", title, content, force=True))
        except Exception as e:
            print(f"[calendar_guard] push failed for {yr}: {str(e)[:80]}")
            sent = False
        if not sent:
            out["failed"].append(yr)          # 不标记 ⇒ 下个周期重试
            continue
        try:
            from app.flash import store
            store.mark_schedule_done(key)     # done_date = 实际推送日（审计用）
        except Exception as e:
            print(f"[calendar_guard] mark failed (already pushed, may re-push): {str(e)[:80]}")
        out["pushed"].append(yr)
    print("[calendar_guard] missing=%s pushed=%s skipped=%s failed=%s blocked=%s"
          % (cov["missing"], out["pushed"], out["skipped"], out["failed"], out["blocked"]))
    return out
