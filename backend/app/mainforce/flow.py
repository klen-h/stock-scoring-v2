# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】主力资金流数据层：东财历史资金流回填 + 流通股本（筹码引擎依赖）
================================================================================

数据表：
  mainflow_history(code, name, date, main_net, super_net, big_net,
                   main_pct, super_pct, close, pct_chg)
  —— UNIQUE(code, date) 幂等写入。主力=大单+超大单（东财口径）。
  float_shares 不落库：clish 每次拉取便宜（1 次分页请求全市场），随用随取。

数据源（两级）：
  1. 新浪 MoneyFlow.ssl_qsfx_lscjfb（历史资金流，稳定、风控宽松）：
     r0/r1/r2/r3 = 特大/大/中/小单成交额，*_net 为对应净流入
     主力净流入 = r0_net + r1_net（≈东财"主力=超大单+大单"口径）
     占比 = 净流入 / (r0+r1+r2+r3) —— 与东财"主力净流入占比"同义
  2. 东财 www.push2his fflow/daykline（字段更规整，但对高频断连/封 IP
     —— 2026-09-05 实测连续 ~600 次请求后被封，仅作兜底/恢复后可用）

数据表：
  mainflow_history(code, name, date, main_net, super_net, big_net,
                   main_pct, super_pct, close, pct_chg)
  —— UNIQUE(code, date) 幂等写入。主力=大单+超大单口径。

限速：新浪逐股间隔 ≥0.25s；东财 0.12s 且失败重试 2 次后跳过。
================================================================================
"""

import json
import os
import sqlite3
import time

import requests

from app.database import db

_FLOW_URL = "https://www.push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
_CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
_SINA_URL = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/"
             "json_v2.php/MoneyFlow.ssl_qsfx_lscjfb")
_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
})
_SINA_SESSION = requests.Session()
_SINA_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
    "Referer": "https://finance.sina.com.cn",
})
_REQ_GAP = 0.12   # 逐股间隔（东财高频断连保护）
_SINA_GAP = 0.25  # 新浪间隔（礼貌抓取）
_MAX_RETRIES = 2


def _sina_code(code: str) -> str:
    c = code.lower()
    if c.startswith(("sh", "sz", "bj")):
        return c
    if len(c) == 6:
        return ("sh" if c[0] == "6" else "sz") + c
    return c


def fetch_flow_history_sina(code: str, days: int = 130) -> list:
    """新浪历史资金流（降序分页 → 升序返回）。主力=r0_net+r1_net。"""
    out = []
    page = 1
    oldest_needed = ""
    while page <= 5:
        try:
            r = _SINA_SESSION.get(_SINA_URL, params={
                "page": page, "num": 60, "sort": "opendate", "asc": 0,
                "daima": _sina_code(code),
            }, timeout=10)
            txt = r.text.strip()
            rows = json.loads(txt) if txt else []
        except (Exception, ValueError):
            break
        if not rows:
            break
        for row in rows:
            try:
                d = row["opendate"]
                total = float(row.get("r0") or 0) + float(row.get("r1") or 0) \
                    + float(row.get("r2") or 0) + float(row.get("r3") or 0)
                if total <= 0:
                    continue
                r0n = float(row.get("r0_net") or 0)
                r1n = float(row.get("r1_net") or 0)
                main_net = r0n + r1n
                out.append({
                    "date": d,
                    "main_net": round(main_net),
                    "super_net": round(r0n),
                    "big_net": round(r1n),
                    "main_pct": round(main_net / total * 100, 2),
                    "super_pct": round(r0n / total * 100, 2),
                    "close": float(row.get("trade") or 0),
                    "pct_chg": round(float(row.get("changeratio") or 0) * 100, 2),
                })
                oldest_needed = d
            except (KeyError, TypeError, ValueError):
                continue
        # 已覆盖到 130 个自然日之前 / 本页不满 → 停止翻页
        if len(rows) < 60:
            break
        from datetime import datetime, timedelta
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        if oldest_needed < cutoff:
            break
        page += 1
        time.sleep(0.1)
    out.sort(key=lambda x: x["date"])
    return out


def to_secid(code: str) -> str:
    c = code.lower()
    if c.startswith(("sh", "sz", "bj")):
        return ("1." if c[:2] == "sh" else "0.") + c[2:]
    if len(c) == 6:
        return ("1." if c[0] == "6" else "0.") + c
    return c


def ensure_table() -> None:
    if db._use_postgres:
        db.execute("""
            CREATE TABLE IF NOT EXISTS mainflow_history (
                id BIGSERIAL PRIMARY KEY,
                code VARCHAR(12) NOT NULL,
                name VARCHAR(32),
                date DATE NOT NULL,
                main_net BIGINT,
                super_net BIGINT,
                big_net BIGINT,
                main_pct DOUBLE PRECISION,
                super_pct DOUBLE PRECISION,
                close DOUBLE PRECISION,
                pct_chg DOUBLE PRECISION,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_mainflow UNIQUE (code, date)
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_mainflow_date ON mainflow_history (date)
        """)
        # ★★ 2026-11-01（库容量治理，414MB/500MB）：**删掉这里原本的
        #   `CREATE INDEX IF NOT EXISTS idx_mainflow_code ON mainflow_history (code, date)`**。
        #   理由：它与唯一索引 `uq_mainflow_history_code_date (code, date)` **定义完全相同**，
        #   是纯冗余 —— 实测 PG 里这两个索引分别占 23MB / 20MB。
        #   ⚠️ 2026-10-24 那条注释（"生产表建立早于 uq_mainflow 约束 ⇒ 约束从未补上"）
        #      **已被实测推翻**：库里确实存在 `uq_mainflow_history_code_date`（名字不同，
        #      不是由该 CONSTRAINT 创建的）⇒ `code` 前缀查询本就由唯一索引覆盖。
        #   ⇒ 逐股点查（`load_flow` / gate 回放）仍走 btree 前缀，不会退化成全表扫。
        #   ⚠️ 若哪天在某环境发现**既无唯一索引也无 code 索引**，请补 **UNIQUE** 索引
        #      （`uq_mainflow_history_code_date`），**不要再建普通索引**——那会再浪费 20MB。
    else:
        db.execute("""
            CREATE TABLE IF NOT EXISTS mainflow_history (
                code TEXT NOT NULL, name TEXT, date TEXT NOT NULL,
                main_net REAL, super_net REAL, big_net REAL,
                main_pct REAL, super_pct REAL, close REAL, pct_chg REAL,
                UNIQUE (code, date)
            )
        """)
        # ★★ 2026-11-01：sqlite 分支同样**不再**建 `idx_mainflow_code` ——
        #   上面的 `UNIQUE (code, date)` 约束在 SQLite 会生成 `sqlite_autoindex_*`，
        #   `code` 前缀查询由它覆盖；再建一条同样列序的普通索引纯属重复。
        #   （与 PG 分支同一条理由，详见上方注释。）


def fetch_flow_history(code: str, days: int = 130, source: str = "sina") -> list:
    """单只股票日级资金流（升序）。优先新浪，失败降级东财。"""
    rows = fetch_flow_history_sina(code, days)
    if rows:
        return rows
    return fetch_flow_history_em(code, days)


def fetch_flow_history_em(code: str, days: int = 130) -> list:
    """东财日级资金流（字段解析见文件头；IP 被封时返回空）。"""
    params = {
        "lmt": str(days), "klt": "101", "secid": to_secid(code),
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
    }
    for attempt in range(_MAX_RETRIES):
        try:
            r = _SESSION.get(_FLOW_URL, params=params, timeout=12)
            klines = ((r.json() or {}).get("data") or {}).get("klines") or []
            out = []
            for line in klines:
                p = line.split(",")
                if len(p) < 13:
                    continue
                try:
                    out.append({
                        "date": p[0],
                        "main_net": int(float(p[1])),
                        "small_net": int(float(p[2])),
                        "mid_net": int(float(p[3])),
                        "big_net": int(float(p[4])),
                        "super_net": int(float(p[5])),
                        "main_pct": float(p[6]),
                        "super_pct": float(p[10]),
                        "close": float(p[11]),
                        "pct_chg": float(p[12]),
                    })
                except (ValueError, IndexError):
                    continue
            return out
        except Exception:
            if attempt < _MAX_RETRIES - 1:
                time.sleep(1.0)
    return []


def save_flow(code: str, name: str, rows: list) -> int:
    if not rows:
        return 0
    n = 0
    BATCH = 200
    for i in range(0, len(rows), BATCH):
        batch = rows[i:i + BATCH]
        ph = ", ".join(["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"] * len(batch))
        params = []
        for r in batch:
            params += [code, name, r["date"], r["main_net"], r["super_net"],
                       r["big_net"], r["main_pct"], r["super_pct"],
                       r["close"], r["pct_chg"]]
        if db._use_postgres:
            sql = (f"INSERT INTO mainflow_history (code, name, date, main_net, super_net, "
                   f"big_net, main_pct, super_pct, close, pct_chg) VALUES {ph} "
                   f"ON CONFLICT (code, date) DO UPDATE SET main_net=EXCLUDED.main_net, "
                   f"super_net=EXCLUDED.super_net, big_net=EXCLUDED.big_net, "
                   f"main_pct=EXCLUDED.main_pct, super_pct=EXCLUDED.super_pct, "
                   f"close=EXCLUDED.close, pct_chg=EXCLUDED.pct_chg, name=EXCLUDED.name")
        else:
            sql = (f"INSERT OR REPLACE INTO mainflow_history (code, name, date, main_net, "
                   f"super_net, big_net, main_pct, super_pct, close, pct_chg) VALUES {ph}")
        db.execute(sql, tuple(params))
        n += len(batch)
    return n


def get_all_codes() -> list:
    """全量回填的池 = `backtest_prices`（历史最深的一批，~1032 只）。

    ★ 2026-10-25：**不要**把这个池扩到 `mainforce_state` 的全宇宙（2854 只）——
      那是"每天重拉全部历史"，会凭空多 1800 次请求。宇宙缺口由
      `backfill_missing()` 增量补（首次补 ~1800 只，之后每天只剩个位数）。
    """
    rows = db.fetch("SELECT DISTINCT code, name FROM backtest_prices ORDER BY code")
    return [{"code": r["code"], "name": r["name"]} for r in rows]


# ── 当日全市场批量（★ 2026-10-25：把"逐只 53 分钟"压成"~1 分钟"）─────────────
#   用户实测：`backfill_missing` 1803 只 × 1.8s ≈ 53 分钟，**而且每天都会重来一遍**
#   （`backfill_all` 只覆盖 backtest_prices 的 1032 只 ⇒ 其余 ~1800 只天天"缺当日"）。
#   东财 clist 支持一次按页返回全市场当日资金流（f62 主力净额 / f66 超大单 / f72 大单 /
#   f184 主力占比）⇒ 全市场 ~55 个请求即可，**只给当日**（历史缺口仍走 backfill_missing）。
_SNAPSHOT_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
#   f12 代码 / f14 名称 / f2 最新价 / f3 涨跌幅 / f62 主力净额 / f184 主力占比
#   f66 超大单净额 / f69 超大单占比 / f72 大单净额
_SNAPSHOT_FIELDS = "f12,f14,f2,f3,f62,f184,f66,f69,f72"


def _num(v, div: float = 1.0):
    try:
        return float(str(v).replace(",", "")) / div
    except (TypeError, ValueError):
        return None


def fetch_flow_snapshot_all(max_pages: int = 80, gap: float = 0.6) -> dict:
    """全市场**当日**主力资金流 `{code: {name, main_net, ...}}`（~55 请求）。

    ★★★ 2026-12-05（用户："修，交易计划是不是得重跑"）：
      实测 2026-12-03/04 只拿到 **192~459 只**（正常应 ~5000），且**按代码顺序截断**
      （`000001, 000002, 000006, ...`）⇒ `mainflow_history` 覆盖率从 93% 掉到 17%。

      **根因**：原实现里任何一页**重试 3 次仍失败就 `break`** —— 后面的页全部丢弃，
      而且**从返回值看不出来**（`out` 小一点而已）。

      ⇒ 改成：
        ① 记录 `fail_pages`，**失败页不 `break`**，继续下一页（尽量多拿）；
        ② **连续 2 页失败**才停（说明接口整体不可用，继续请求只是浪费配额）；
        ③ 结束时若 `fail_pages` 非空或总量异常，打印**显式 WARN**，
           让"截断"在日志里一眼可见（不再依赖有人去数行数）。

      ⚠️ 返回值仍是 `{code: {...}}`（不改签名）—— `backfill_today` 等调用方
        无需改动；完整性判断交给调用方用"写入数 / 缺口数"自己算。
    """
    out = {}
    pn = 1
    fail_pages = []
    consecutive_fail = 0
    while pn <= max_pages:
        params = {
            "pn": pn, "pz": 100, "po": 0, "np": 1, "fltt": 2,
            "fs": _SNAPSHOT_FS, "fields": _SNAPSHOT_FIELDS, "fid": "f12",
        }
        rows = []
        page_ok = False
        # ★ 2026-12-05：重试 3→4 次，退避 0.8/1.6 → 1.5/3.5/7（东财频控是
        #   "连续快速请求就断连"，短退避根本等不回来，实测第二次跑立刻全失败）
        for attempt in range(4):
            try:
                r = _SESSION.get(_CLIST_URL, params=params, timeout=15)
                rows = (r.json().get("data") or {}).get("diff") or []
                page_ok = True
                break
            except Exception as e:
                if attempt == 3:
                    print(f"[mainflow] 全市场快照第 {pn} 页失败（已重试 4 次）: {str(e)[:60]}")
                else:
                    time.sleep([1.5, 3.5, 7.0][attempt])

        if not rows:
            if not page_ok:
                # ★ 请求失败（不是"到末尾"）⇒ 记录 + 跳过本页，继续下一页
                fail_pages.append(pn)
                consecutive_fail += 1
                if consecutive_fail >= 2:
                    print(f"[mainflow] 连续 {consecutive_fail} 页失败 ⇒ 停止翻页"
                          f"（接口疑似限流/不可用，已有 {len(out)} 只）")
                    break
                pn += 1
                continue
            break                       # 请求成功但没数据 ⇒ 正常到末尾

        consecutive_fail = 0
        for row in rows:
            code = str(row.get("f12") or "")
            if len(code) != 6:
                continue
            out[code] = {
                "name": row.get("f14") or "",
                "main_net": _num(row.get("f62")),
                "super_net": _num(row.get("f66")),
                "big_net": _num(row.get("f72")),
                "main_pct": _num(row.get("f184")),
                "super_pct": _num(row.get("f69")),
                "close": _num(row.get("f2")),
                "pct_chg": _num(row.get("f3")),
            }
        if len(rows) < 100:
            break
        pn += 1
        time.sleep(gap)

    print(f"[mainflow] 全市场当日资金流: {len(out)} 只（翻到第 {pn} 页"
          f"{'，失败页 ' + str(fail_pages) if fail_pages else ''}）")
    # ★ 显式 WARN：A 股约 5000+ 只，明显偏少就是截断（2026-12-04 只拿到 393）
    if fail_pages:
        print(f"[mainflow] WARN 有 {len(fail_pages)} 页重试后仍失败"
              f"（{fail_pages[:5]}…）⇒ 当日资金流**不完整**，覆盖率会低于正常值")
    # ⚠️ 只在**没人为限制页数**时才判"不完整"，否则调试 `max_pages=12` 会误报
    if len(out) < 3000 and max_pages >= 60:
        print(f"[mainflow] WARN 全市场只拿到 {len(out)} 只（正常应 5000+）"
              f" ⇒ 上游接口可能限流，依赖资金流的排序加成会自动降级")
    return out


def save_flow_bulk(day: str, recs: list) -> int:
    """一次性写入多只股票的**同一天**资金流（recs 元素需含 code/name/各字段）。"""
    if not recs:
        return 0
    n = 0
    BATCH = 400
    for i in range(0, len(recs), BATCH):
        batch = recs[i:i + BATCH]
        ph = ", ".join(["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"] * len(batch))
        params = []
        for r in batch:
            params += [r["code"], r.get("name") or "", day, r["main_net"],
                       r["super_net"], r["big_net"], r["main_pct"],
                       r["super_pct"], r["close"], r["pct_chg"]]
        if db._use_postgres:
            sql = (f"INSERT INTO mainflow_history (code, name, date, main_net, super_net, "
                   f"big_net, main_pct, super_pct, close, pct_chg) VALUES {ph} "
                   f"ON CONFLICT (code, date) DO UPDATE SET main_net=EXCLUDED.main_net, "
                   f"super_net=EXCLUDED.super_net, big_net=EXCLUDED.big_net, "
                   f"main_pct=EXCLUDED.main_pct, super_pct=EXCLUDED.super_pct, "
                   f"close=EXCLUDED.close, pct_chg=EXCLUDED.pct_chg, name=EXCLUDED.name")
        else:
            sql = (f"INSERT OR REPLACE INTO mainflow_history (code, name, date, main_net, "
                   f"super_net, big_net, main_pct, super_pct, close, pct_chg) VALUES {ph}")
        db.execute(sql, tuple(params))
        n += len(batch)
    return n


def backfill_today(day: str = None) -> dict:
    """补齐**当日**资金流缺口（全市场一次批量，~1 分钟）。

    ⇒ 日更稳态成本：`backfill_all`（1032 只历史，~7min）+ 本函数（~55 请求，~1min），
      不再出现"1800 只逐只拉 ≈53 分钟"。
    ⚠️ 只写"当日"一行；**历史缺口**（某只整段缺失）仍由 `backfill_missing` 处理。
    ⚠️ 收盘前快照是**盘中累计**，与 `day` 会错配 ⇒ 15:00 前直接跳过（日批在 20:43 跑）。
    """
    ensure_table()
    if not day:
        from app.flash.rules import latest_completed_trading_day
        day = str(latest_completed_trading_day())
    try:
        from app.flash.rules import beijing_now
        if beijing_now().hour < 15:
            print(f"[mainflow] 未收盘（{beijing_now():%H:%M}），跳过当日批量补洞")
            return {"day": day, "skipped": True, "written": 0}
    except Exception as e:
        print(f"[mainflow] 收盘判断失败（继续执行）: {str(e)[:60]}")

    missing = set(missing_codes(day))
    if not missing:
        # ★★ 2026-10-28（护栏，第二道防线）：`missing == 0` **不再被无条件当成好事**。
        #   历史事故：`missing_codes` 宇宙严格匹配当天 state，而 mainflow 先于
        #   mainforce_state 跑 ⇒ 名单恒空 ⇒ 每天打印「无缺口」而 4 天没写一行
        #   （10-24~10-27）。根因已修，但「静默恒空」这种形态必须能被日志抓到：
        #   若 `mainflow_history` 的最新日期仍 < day，却判「无缺口」，那就是判定失效。
        #   ⇒ 只打 WARN + 返回 `suspect=True`，**不抛错、不阻断日批**（避免误伤正常运行）。
        latest = _latest_flow_day()
        suspect = bool(latest and latest < day)
        if suspect:
            print(f"[mainflow] WARN {day} 判为无缺口，但 mainflow_history 最新仅 {latest}"
                  f" ⇒ 缺口判定可能失效（2026-10-28 曾静默 4 天）")
        else:
            print(f"[mainflow] {day} 当日无缺口，跳过批量快照（省 ~55 请求）")
        return {"day": day, "missing": 0, "snapshot": 0, "written": 0,
                "latest": latest, "suspect": suspect}
    snap = fetch_flow_snapshot_all()
    recs = []
    # ★★★ 2026-12-05（用户:"没有资金数据的票是指哪些？"）：
    #   原来 `snap.get(code)` 取不到就**静默 `continue`** —— 2026-12-03/04
    #   覆盖率从 93% 断崖到 17~20%，但日志只打"缺 N 只 / 快照 M 只 ⇒ 写入 K 行"，
    #   **看不出是"快照本身不全"还是"missing 判定有误"**，两天没人发现。
    #   ⇒ 统计 `dropped`（快照里没有的）+ 覆盖率警示。
    #   ⚠️ 只计数不抛错：单日快照缺是数据源常态，抛错会让日批整天红。
    dropped = 0
    for code in missing:
        s = snap.get(code)
        if not s or s.get("main_net") is None:
            dropped += 1
            continue
        recs.append(dict(s, code=code))
    written = save_flow_bulk(day, recs)
    print(f"[mainflow] 当日批量补洞: day={day} 缺 {len(missing)} 只 / 快照 {len(snap)} 只 "
          f"⇒ 写入 {written} 行 / 快照缺 {dropped} 只")
    if dropped:
        _cov = written / max(len(missing), 1)
        if _cov < 0.5:
            print(f"[mainflow] WARN 当日覆盖率仅 {_cov:.0%}（<50%）"
                  f" ⇒ 依赖资金流的排序加成/主力因子会自动降级；"
                  f"先查快照接口是否被限流（clist 分页/频控）")
    return {"day": day, "missing": len(missing), "snapshot": len(snap),
            "written": written, "dropped": dropped}


def _latest_flow_day():
    """`mainflow_history` 里的最新交易日（`YYYY-MM-DD` 字符串），失败返回 None。

    ★ 2026-10-28：`backfill_today` 的「无缺口」自检用 —— 判「无缺口」但库里的最新
      日期仍落后，说明缺口判定失效（该类 bug 不报错、日志还写「无缺口」）。
    """
    try:
        r = db.fetch_one("SELECT MAX(date) AS d FROM mainflow_history")
        d = (r or {}).get("d")
        return str(d) if d else None
    except Exception as e:
        print(f"[mainflow] 最新日期自检失败: {str(e)[:60]}")
        return None


def missing_codes(day: str = None) -> list:
    """当日「有主力状态但无当日资金流」的代码（补洞用）。

    ★ 与 `get_all_codes()` 的区别：这里只算**当天真正缺的**，日更后通常只剩个位数
      ⇒ 补洞成本≈0；只有首次并入新宇宙时才会一次补上千只。

    ★★ 2026-10-28（P0：资金流静默滞后，实测 10-26/10-27 两交易日全缺）：
      原实现用 `m.date = COALESCE(%s, (SELECT MAX(date) FROM mainforce_state))`
      —— 严格匹配**当天**的 `mainforce_state`。但日批顺序是
      `mainflow`（第 5）→ `mainforce_state`（第 10）⇒ 跑 mainflow 时当天 state
      **还没写** ⇒ 名单恒为空 ⇒ `backfill_today` 每天打印「当日无缺口，跳过」
      而**从未真正补过**。修法：宇宙取 **≤ day 的最新 state**（自然回退到上一交易日），
      缺口判定仍用「无 day 当日 flow」。
    """
    ensure_table()
    tgt = "COALESCE(%s, CURRENT_DATE)"
    try:
        rows = db.fetch(
            "SELECT DISTINCT m.code FROM mainforce_state m "
            f"WHERE m.date = (SELECT MAX(date) FROM mainforce_state "
            f"                WHERE date <= {tgt}) "
            f"  AND NOT EXISTS (SELECT 1 FROM mainflow_history f "
            f"                  WHERE f.code = m.code AND f.date = {tgt}) "
            "ORDER BY m.code", (day, day))
        return [r["code"] for r in rows if r.get("code")]
    except Exception as e:
        print(f"[mainflow] 补洞名单读取失败: {str(e)[:100]}")
        return []


def thin_codes(min_rows: int = 5, day: str = None) -> list:
    """当日有 state、但**历史行数 < min_rows** 的代码（新上市/新入池）⇒ 需要深层回填。

    ★ 2026-10-25：日更改成"只补当日"以后，唯一需要逐只拉历史的就剩这批
      （没有 5 行就凑不出 flow5/连续净流入）。通常只有个位数。
    """
    try:
        rows = db.fetch(
            "SELECT m.code AS code, COUNT(f.code) AS c FROM mainforce_state m "
            "LEFT JOIN mainflow_history f ON f.code = m.code "
            # ★ 2026-10-28：与 `missing_codes` 同因修复——宇宙回退到 ≤day 的最新 state
            #   （日批里 mainflow 先于 mainforce_state 跑，严格匹配当天会恒空）
            "WHERE m.date = (SELECT MAX(date) FROM mainforce_state "
            "                WHERE date <= COALESCE(%s, CURRENT_DATE)) "
            "GROUP BY m.code HAVING COUNT(f.code) < %s ORDER BY m.code",
            (day, min_rows))
        return [r["code"] for r in rows if r.get("code")]
    except Exception as e:
        print(f"[mainflow] 薄历史名单读取失败: {str(e)[:80]}")
        return []


def backfill_missing(day: str = None, limit: int = 0, gap: float = _SINA_GAP,
                     verbose_every: int = 100, workers: int = 4, codes: list = None) -> dict:
    """只补「当日缺资金流」的代码（**历史缺口**），返回统计。

    ⚠️ 日更别用它补当日缺口 —— 用 `backfill_today()`（全市场一次批量，~1 分钟）。
       本函数是"某只整段没历史"的兜底：逐只拉 130 天，单只 ~1.8s。
    ★ 2026-10-25（用户实测 1803 只 = 53 分钟）：改成**线程池并发**（默认 4 并发，
       每线程之间仍保留 `gap` 礼貌间隔 ⇒ 总速率 ≈ 4/1.8 ≈ 2.2 请求/秒）。
      `limit>0` 可分批（夜间任务用 0=全量；手动可先跑几十只）。
    """
    from concurrent.futures import ThreadPoolExecutor

    if codes is None:
        codes = missing_codes(day)
    total = len(codes)
    if limit and total > limit:
        codes = codes[:limit]
    ok = fail = rows_n = 0
    t0 = time.time()
    done = [0]

    def _one(code: str):
        try:
            rows = fetch_flow_history(code)
        except Exception:
            rows = []
        time.sleep(gap)
        return code, rows

    if workers <= 1:
        it = (_one(c) for c in codes)
    else:
        ex = ThreadPoolExecutor(max_workers=workers)
        it = ex.map(_one, codes)
    try:
        for code, rows in it:
            if rows:
                rows_n += save_flow(code, "", rows)
                ok += 1
            else:
                fail += 1
            done[0] += 1
            if verbose_every and done[0] % verbose_every == 0:
                print(f"[mainflow] 补洞 {done[0]}/{len(codes)} ok={ok} fail={fail} "
                      f"({time.time() - t0:.0f}s)")   # ASCII
    finally:
        if workers > 1:
            ex.shutdown(wait=True)
    if codes:
        try:
            from app import sync_meta
            sync_meta.touch("mainflow", rows=rows_n, note=f"gap_fill={ok}/{total}")
        except Exception as e:      # 版本号失败不影响已写入的数据，但要留痕（卫生门 #11）
            print(f"[mainflow] 补洞版本号写入失败: {str(e)[:80]}")
    print(f"[mainflow] gap fill: missing={total} tried={len(codes)} "
          f"ok={ok} fail={fail} rows={rows_n} ({time.time() - t0:.0f}s)")   # ASCII
    return {"missing": total, "tried": len(codes), "ok": ok, "fail": fail,
            "rows": rows_n, "seconds": round(time.time() - t0, 1)}


def backfill_all(codes: list = None, gap: float = _SINA_GAP, verbose_every: int = 50) -> dict:
    """全量回填（默认 backtest_prices 里的池）。新浪主源，东财兜底。"""
    ensure_table()
    if not codes:
        codes = [c["code"] for c in get_all_codes()]
    ok, fail, total_rows = 0, 0, 0
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        rows = fetch_flow_history(code)
        if rows:
            total_rows += save_flow(code, "", rows)
            ok += 1
        else:
            fail += 1
        if i % verbose_every == 0:
            print(f"[mainflow] {i}/{len(codes)} ok={ok} fail={fail} rows={total_rows} "
                  f"({time.time() - t0:.0f}s)")
        time.sleep(gap)
    # ★ 2026-09-12：打完版本号，消费方（Render 常驻进程）TTL 到期时据此判断
    #   要不要重拉——数据没变就不必整表再过一次网（详见 app/sync_meta.py）
    try:
        from app import sync_meta
        sync_meta.touch("mainflow", rows=total_rows, note=f"codes={len(codes)} ok={ok}")
    except Exception as e:
        print(f"[mainflow] 版本号写入失败（不影响回填）: {e}")
    return {"codes": len(codes), "ok": ok, "fail": fail, "rows": total_rows,
            "seconds": round(time.time() - t0, 1)}


# ── 流通股本（筹码引擎换手衰减用） ──────────────────────────────────────────
# 优先从 market_snapshot（腾讯 15:10 全市场快照，float_cap=流通市值万元）反推：
#   流通股本 ≈ 流通市值 / 最新价。股本只有解禁/增发才变，用当日价格反推对
#   近 120 日回测是可接受近似；东财 clist f85 直连已实测会被风控断连，
#   仅作 get_float_shares 的在线兜底。

# ★ 进程内缓存（2026-09-12 egress 治理③）：本函数整份读 market_snapshot（单行
#   1.1MB 文本 / 压缩后过网约 336KB），而主力状态/回测/闸门会反复调用它。
#   流通股本只在解禁/增发时变，30 分钟缓存零功能影响（与日批侧缓存口径一致）。
_FS_CACHE = {"ts": 0.0, "data": {}}
_FS_TTL = 1800


def invalidate_fs_cache() -> None:
    """★ 审查 P2-⑲：market_snapshot 落库方（store.save_market_snapshot）调用，
    写入即失效浮筹缓存——此前两缓存不联动，新快照后浮筹最长 30min 旧值。"""
    _FS_CACHE["ts"] = 0.0


def get_float_shares_from_snapshot() -> dict:
    """{code: 流通股本}，来源 market_snapshot 最新一份。"""
    if _FS_CACHE["data"] and time.time() - _FS_CACHE["ts"] <= _FS_TTL:
        return _FS_CACHE["data"]
    # ★ 2026-09-18 egress 治理：**不再自己回源**。原来那句
    #   `SELECT stocks_json FROM market_snapshot ORDER BY saved_at DESC LIMIT 1`
    #   是一条**整行读**（≈336KB 过网，实测 70 次/6 天），而 `store.load_market_snapshot`
    #   读的是**同一行**（85 次/6 天）—— 同一份数据、两套进程内缓存，双双按
    #   "每进程一次 + 常驻进程每 300 秒重读"的频率白烧流量。
    #   统一走 store：它带**跨进程**本机缓存，`saved_at` 没变就零大流量。
    try:
        from app.flash import store as _store
        snap = _store.load_market_snapshot() or {}
        raw = snap.get("stocks")
    except Exception as e:
        print(f"[mainforce] 行情快照读取异常，浮筹按空处理: {e}")
        return {}
    if raw is None:
        return {}
    if isinstance(raw, list):
        stocks = raw
    elif isinstance(raw, dict):
        stocks = list(raw.values())
    else:
        stocks = []
    out = {}
    for s in stocks:
        try:
            cap = float(s.get("float_cap") or 0)   # 万元
            price = float(s.get("price") or 0)
            if cap > 0 and price > 0:
                shares = cap * 1e4 / price
                if shares > 1e6:
                    out[s["code"]] = shares
        except (TypeError, ValueError):
            continue
    print(f"[float_shares] market_snapshot {snap.get('saved_at')} → {len(out)} 只")
    if out:                              # 空结果不缓存（快照未就绪时下次重试）
        _FS_CACHE["ts"] = time.time()
        _FS_CACHE["data"] = out
    return out

def get_float_shares(codes: list = None) -> dict:
    """
    全市场/指定代码的流通股本 {code: shares}（在线兜底，东财 clist f85）。
    ★ 不带 fltt 参数：fltt=2 会把大数缩成错误的小数（000001 返回 28.85）。
    主路径用 get_float_shares_from_snapshot()（不联网、无风控）。
    """
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
    fields = "f12,f14,f85"
    out = {}
    pn = 1
    while pn <= 80:
        params = {
            "pn": pn, "pz": 100, "po": 0, "np": 1,
            "fs": fs, "fields": fields, "fid": "f12",
        }
        try:
            r = _SESSION.get(_CLIST_URL, params=params, timeout=10)
            rows = (r.json().get("data") or {}).get("diff") or []
        except Exception:
            break
        if not rows:
            break
        for row in rows:
            code = str(row.get("f12") or "")
            raw = row.get("f85")
            try:
                shares = float(str(raw).replace(",", ""))
            except (TypeError, ValueError):
                continue
            if code and shares > 0:
                out[code] = shares
        if len(rows) < 100:
            break
        pn += 1
        time.sleep(0.15)
    if codes is not None:
        want = {c.lstrip("shzbj").lower() if len(c) > 6 else c for c in codes}
        want = {c for c in want if len(c) == 6}
        out = {k: v for k, v in out.items() if k in want}
    return out


# ★ 进程内缓存（2026-09-12 版本门控版）：load_flow_map 是 mainflow_history 的
#   整表读（21MB / 8.4 万行）。原先只有 30 分钟 TTL —— 但资金流每天 19:00 才回填
#   一次，TTL 到期后的重拉全是白烧（4.7 次/天 × 8.7MB）。
#   现在：5 分钟内直接用（零查询）；TTL 到期**先查版本号**（十几字节），
#   版本没变就续期不重拉，变了才重拉 → 既省流量又能"数据一变立刻可见"
#   （生产方在 Actions，消费方在 Render，两个进程只能靠版本号对齐）。
#   版本表不可用时退化为长 TTL 兜底（绝不因此报错）。
_FLOW_MAP_CACHE = {}          # {codes_key: {"ts": float, "ver": str|None, "rows": dict}}
_FLOW_FAST_TTL = 300          # 5 分钟：零查询直接用
_FLOW_LONG_TTL = 6 * 3600     # 版本号不可用时的兜底 TTL
# ★ 2026-09-28（OOM 治理，实测驱动）：6 → **2**，并补**行数**上限。
#   原只有条数上限 6，而**整表读单条实测 ≈110MB**（`mainflow_history` 8.8 万行；
#   `memory_probe` 该项 110.44MB）⇒ 6 条最坏 660MB，500MB 实例必被杀。
#   行数是字节的可靠代理（行结构固定 ≈1.25KB）⇒ 用它做真上限：12 万行 ≈ 150MB。
_FLOW_MAP_CACHE_MAX = 2
_FLOW_MAP_ROWS_MAX = 120000


def _cache_fresh(hit: dict) -> bool:
    """缓存是否可继续用（版本门控）。见模块内 _FLOW_* 注释。"""
    age = time.time() - hit["ts"]
    if age <= _FLOW_FAST_TTL:
        return True
    try:
        from app import sync_meta
        ver = sync_meta.version("mainflow")
    except Exception:
        ver = None
    if ver is None and hit.get("ver") is None:
        return age <= _FLOW_LONG_TTL       # 双方都没有版本信息 → 长 TTL 兜底
    if ver is not None and ver == hit.get("ver"):
        hit["ts"] = time.time()            # 数据没变 → 续期，不重拉
        return True
    return False


# ── ★ 2026-09-17：整表读的「跨进程」持久缓存（egress 治理，实测驱动）──────────
# 问题（pg_stat_statements 实测）：`load_flow_map()` 是一条**整表读**
#   SELECT ... FROM mainflow_history ORDER BY code, date  → 8.8 万行 ≈ **8.7MB/次**
#   （calls 68 / 6 天，行数 598 万）。而原 `_FLOW_MAP_CACHE` 是**进程内**的
#   ⇒ **每重启一个新进程就再整表拉一次**。
#   实测放大：本机 `run.py --reload`（改一次代码即重启）+ 各式脚本 → 单日可冲到
#   68 次 ≈ **592MB**（免费档只有 167MB/天）—— 这就是"流量又在偷跑"的机制。
# 做法：落本机 SQLite，key 用 `sync_meta.version("mainflow")`（版本没变 = 数据没变
#   → 直接复用，**零 egress**）；版本变了或超兜底 TTL 才重新整表读一次。
# 正确性：与 `_cache_fresh` **同一套版本门控**，不会拿到陈旧数据；任何异常 fail-open 回源。
# ★ 路径对齐 `research_cache`（约定落在 `backend/data/`）：本文件位于 `app/mainforce/`
#   下，需上溯 **3 层**（mainforce → app → backend）才是 backend。
#   ⚠️ 2026-09-18 修正：初版漏算一层，落到了 `backend/app/data/`（不在约定数据目录）。
_FLOW_DISK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "flow-map.db")
_FLOW_DISK_TTL = 12 * 3600
_FLOW_DISK_COLS = ("date", "main_net", "super_net", "big_net",
                   "main_pct", "super_pct", "close", "pct_chg")


def _ver_now():
    try:
        from app import sync_meta
        return sync_meta.version("mainflow")
    except Exception:
        return None


def _disk_load(ver):
    """读本机整表缓存（零 egress）。版本不符 / 过期 / 异常 → None（调用方回源）。

    ★★ 2026-11-01（用户："本地开发…每次修改前后端都会热更新，是不是也消耗流量，
      能不能缓存下来，我一般都是盘后开发，数据有差异没有关系"）：
      **会**。热更新 = 进程重启 ⇒ 内存缓存清零；本机 SQLite 虽在，但有「版本一致 +
      12 小时内」双门控 —— 盘后开发时数据本就不再变，可版本号会因当天日批写入而变、
      或 TTL 已过 ⇒ 判陈旧 ⇒ **每次重启回源整表**。
      实测单条 `SELECT ... FROM mainflow_history` 可返回 **21.4 万行 ≈ 23MB**
      （`scripts/egress_probe.py` 11-01 23:02→23:14）。
      ⇒ 开发期可用 `DEV_STALE_CACHE=1` 关掉这个门控（**仅本地**，见 `app/dev_flags.py`）。
    """
    try:
        if not os.path.exists(_FLOW_DISK_PATH):
            return None
        conn = sqlite3.connect(_FLOW_DISK_PATH)
        try:
            k = dict(conn.execute("SELECT k, v FROM meta").fetchall())
            if not k.get("ts"):
                return None
            _ver_bad = ver is not None and k.get("ver") != str(ver)
            _ts_bad = time.time() - float(k["ts"]) > _FLOW_DISK_TTL
            if _ver_bad or _ts_bad:
                try:
                    from app.dev_flags import stale_cache_enabled
                    _dev = stale_cache_enabled()
                except Exception:
                    _dev = False
                if not _dev:
                    return None
                # 开发期放行：明确告知"这份数据可能过期"，避免有人把本地差异当成真结论
                _why = []
                if _ver_bad:
                    _why.append(f"版本 {k.get('ver')}≠{ver}")
                if _ts_bad:
                    _why.append(f"已 {(time.time() - float(k['ts'])) / 3600:.1f}h")
                print(f"[mainflow] DEV_STALE_CACHE=1 => 复用陈旧本机缓存"
                      f"（{('、'.join(_why))}；数据可能过期，仅开发用）")
            by_code = {}
            for r in conn.execute("SELECT code, date, main_net, super_net, big_net, "
                                  "main_pct, super_pct, close, pct_chg FROM flow "
                                  "ORDER BY code, date"):
                by_code.setdefault(r[0], []).append(dict(zip(_FLOW_DISK_COLS, r[1:])))
            return by_code or None
        finally:
            conn.close()
    except Exception:
        return None


def _disk_save(ver, by_code):
    """写本机整表缓存（原子替换）。失败静默，不影响主流程。"""
    try:
        os.makedirs(os.path.dirname(_FLOW_DISK_PATH), exist_ok=True)
        tmp = _FLOW_DISK_PATH + ".tmp"
        conn = sqlite3.connect(tmp)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS flow(code TEXT, date TEXT, "
                         "main_net REAL, super_net REAL, big_net REAL, main_pct REAL, "
                         "super_pct REAL, close REAL, pct_chg REAL)")
            conn.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("DELETE FROM flow")
            conn.executemany(
                "INSERT INTO flow VALUES (?,?,?,?,?,?,?,?,?)",
                [(c, str(x.get("date")), x.get("main_net"), x.get("super_net"),
                  x.get("big_net"), x.get("main_pct"), x.get("super_pct"),
                  x.get("close"), x.get("pct_chg"))
                 for c, items in by_code.items() for x in items])
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('ver', ?)",
                         ("" if ver is None else str(ver),))
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('ts', ?)",
                         (str(time.time()),))
            conn.commit()
        finally:
            conn.close()
        os.replace(tmp, _FLOW_DISK_PATH)
    except Exception:
        pass


def _flow_cache_rows(cache: dict) -> int:
    """缓存里已存的**行数**合计（每条目是 `{code: [rows]}`）。"""
    return sum(sum(len(v) for v in (e.get("rows") or {}).values())
               for e in cache.values())


def _flow_cache_put(cache_key: str, ver, rows: dict) -> None:
    """写 `_FLOW_MAP_CACHE`（**条数 + 行数**双上限；超限直接清空）。

    ★ 2026-09-28（OOM 治理，实测驱动）：原只有条数上限 6，而**整表读单条实测 ≈110MB**
      （`mainflow_history` 8.8 万行；`memory_probe` 该项 110.44MB）⇒ 6 条最坏 660MB，
      500MB 实例必被杀。行数是字节的可靠代理（行结构固定）⇒ 用它做真上限。
    ★ 为什么"超限就整体清空"而非逐条淘汰：整表读一条就顶掉大半配额，逐条淘汰意义不大；
      清掉后重建走**本机 SQLite 跨进程缓存**（`_disk_load`）⇒ **零 Supabase 流量**。
    """
    if (len(_FLOW_MAP_CACHE) >= _FLOW_MAP_CACHE_MAX
            or _flow_cache_rows(_FLOW_MAP_CACHE)
            + sum(len(v) for v in rows.values()) > _FLOW_MAP_ROWS_MAX):
        _FLOW_MAP_CACHE.clear()
    _FLOW_MAP_CACHE[cache_key] = {"ts": time.time(), "ver": ver, "rows": rows}


# ── 连续净流入分档（2026-10-10，P1-2：把孤儿字段 flow_consec 接成标签）─────────
#   ★ 为什么**只分档、不报精确值**：`flow_consec` 由 `overlay` 从"读取窗口内的 flow_rows"
#     往回数得到（`overlay.py:98-107`），而日批的读取窗口由 `state.FLOW_WINDOW_DAYS=20`
#     （P0-1 为省 egress 设的）决定 ⇒ 回看长度约 31 个交易日 ⇒ **极端连续流入会被封顶**。
#     分档边界取 10（远离窗口下限）⇒ **任何档位判定都不受封顶影响**；
#     预登记检验（`scripts/flow_consec_edge_check.py`）用**同一分档**（min(consec,10)）
#     ⇒ 生产标签与研究口径**同源**（项目铁律）。
#   ★ 分档语义（不是买卖信号，先只做"展示 + 攒样本"）：
#     weak 2~4 天 / mid 5~9 天 / strong ≥10 天
_FLOW_CONSEC_STRONG = 10
_FLOW_CONSEC_MID = 5
_FLOW_CONSEC_WEAK = 2


def consec_tier(consec) -> str:
    """连续净流入分档：''（<2） / 'weak'(2~4) / 'mid'(5~9) / 'strong'(≥10)。"""
    try:
        n = int(consec or 0)
    except (TypeError, ValueError):
        return ""
    if n >= _FLOW_CONSEC_STRONG:
        return "strong"
    if n >= _FLOW_CONSEC_MID:
        return "mid"
    if n >= _FLOW_CONSEC_WEAK:
        return "weak"
    return ""


def consec_label(consec) -> str:
    """中文标签（前端直接渲染）。触顶档用 ≥ 表述，避免报被窗口截断的精确值。"""
    tier = consec_tier(consec)
    if not tier:
        return ""
    if tier == "strong":
        return f"连续净流入 ≥{_FLOW_CONSEC_STRONG} 天"
    try:
        return f"连续净流入 {int(consec)} 天"
    except (TypeError, ValueError):
        return ""


# ── 窗口化读（2026-10-10，egress：Actions 冷启根治）─────────────────────────
_FLOW_WIN_TOL = 1.7      # 交易日 → 日历日 的余量系数（含周末 + 少量假期）
_FLOW_WIN_PAD = 10       # 再加 10 个自然日兜底


def _flow_window_cutoff(days: int) -> str:
    """`days` 个交易日窗口的起算日期（YYYY-MM-DD）。**取不到最新日期返回 ''**。

    只多一条**单行**查询（`MAX(date)`，几十字节）—— 比按自然日瞎猜安全，
    也比给 PG/SQLite 各写一套日期函数简单（双库兼容铁律：不写方言函数）。
    """
    try:
        r = db.fetch_one("SELECT MAX(date) AS d FROM mainflow_history") or {}
        d = str(r.get("d") or "")[:10]
        if not d:
            return ""
        from datetime import datetime, timedelta
        latest = datetime.strptime(d, "%Y-%m-%d")
        return (latest - timedelta(days=int(days * _FLOW_WIN_TOL) + _FLOW_WIN_PAD)
                ).strftime("%Y-%m-%d")
    except Exception as e:
        print(f"[mainflow] 窗口起算日计算失败（退回整表读）: {type(e).__name__}: {e}")
        return ""


def _stale_flow_codes(cutoff: str):
    """最后一行仍早于 `cutoff` 的代码清单。**判不出返回 None**（调用方退回整表读）。

    ★★ 为什么必须有这道判据（2026-10-10 实测驱动，先量后加）：
      窗口化读对**数据陈旧**的代码返回空集，而全表读会拿它的**旧行**喂 overlay
      ⇒ 这些票会从「`flow5_amt` 有值」变成「`flow5_amt=None` ⇒ 走弱口径降级」
      —— 那是**静默改变决策链输入**（flow5 是评分因子），不能靠"现在恰好没有"。
      实测（2026-10-10）：954/954 只最后一行都在最新交易日（日批每天全量刷新）⇒
      陈旧人群为空、窗口化完全等价；但**判据留在代码里**，一旦出现断更的票就
      自动退回整表读（宁多读一次，也不改口径）。
      代价：只读聚合结果（≈954 行 / 30KB）。
    """
    try:
        rows = db.fetch("SELECT code, MAX(date) AS d FROM mainflow_history GROUP BY code")
        out = []
        for r in rows or []:
            d = str(r.get("d") or "")[:10]
            if d and d < cutoff:
                out.append(str(r["code"]))
        return out
    except Exception as e:
        print(f"[mainflow] 陈旧代码判定失败: {type(e).__name__}: {e}")
        return None


# ── ★★ 2026-10-31：整表读的**硬安全阀** ──────────────────────────────────────
# 背景：补全资金流后 `mainflow_history` 达 37.7 万行（2,861 只 × 约 130 天）。
#   而 9-28 的注释实测「整表读单条 ≈110MB（8.8 万行）」⇒ 按每行 ~1.25KB 线性外推，
#   37.7 万行的 **单次峰值 ≈470MB**，已超 Render 512MB 实例上限
#   ⇒ **整表读现在等于"自杀开关"**（表再大一点，一次调用就能把进程顶死）。
#
# 为什么必须做成"拒绝"而不是"警告"：
#   10-18 已加过 `[WARN]`，但日志里一行警告**没人会去看**——今天整轮排查里，
#   "警告打了但没人看/看了也没拦" 已经出现过四次（workflow 硬编码、Secret 未引用、
#   兜底在早退之后、ind_last_update 有值但 store 空）。
#   ⇒ 这次直接把"警告"变成"拒绝执行"。
_FULL_READ_MAX_ROWS = 200000      # 超过该行数 ⇒ 拒绝整表读
_FULL_READ_FALLBACK_DAYS = 60     # 拒绝后改用的窗口天数（研究脚本通常够用；3 个月）


def _full_read_guard() -> int:
    """整表读安全阀。返回 0 = 允许整表读；>0 = 拒绝，并改用该窗口天数。

    ★ 只在表行数超上限时返回 >0。查询异常时 **fail-open 返回 0**（按原逻辑放行）——
      正确性优先：宁可多读一次，也不因为护栏自身故障而改变读数口径。
    ★ 生产路径（`state.refresh_all`）传 `days=20` 本就不整表读，
      本阀主要拦**三处退回整表读**的路径（见 `load_flow_map` 里的 `_deny`）。
    """
    try:
        r = db.fetch_one("SELECT count(*) AS n FROM mainflow_history")
        n = int((r or {}).get("n") or 0)
    except Exception as e:
        print(f"[mainflow] 整表读护栏检查失败（按原逻辑放行）: {str(e)[:60]}")
        return 0
    return _FULL_READ_FALLBACK_DAYS if n > _FULL_READ_MAX_ROWS else 0


def load_flow_map(codes: list = None, days: int = None) -> dict:
    """读 {code: [{date, main_net, ...}]}（升序），供回测脚本用。

    ★ 2026-09-17：整表读（8.7MB/次）走三层缓存 —— 进程内存 → **本机 SQLite（跨进程）**
      → 才回源。见上方 `_FLOW_DISK_*` 注释（这是"流量偷跑"的根治点）。

    ★★ 2026-10-10（egress：Actions 冷启根治）：新增 `days=` **窗口化读**。
      起因：`mainforce/state.refresh_all` 每个交易日都要读这张表，但它**只需要最后 5 行**
      —— overlay 里就是 `flow_rows[-5:]`（`flow5_amt` / `flow5_amt_yuan`，见
      `mainforce/overlay.py`），却整表读 146 个交易日/只（实测 **12.9MB / 120,850 行 / 次**）。
      而 **Actions 每次都是全新 runner ⇒ 本机磁盘缓存天然不存在** ⇒ 日批每天白付 12.9MB
      （pg_stat_statements：14 天 483 万行、单条语句第一名）。
      语义边界（消费方逐个核过）：
        · `flow5_amt` / `flow5_amt_yuan`：只取最后 5 行 ⇒ 窗口只要 ≥5 就**逐值不变** ✓
        · `flow_consec`（连续净流入天数）：**从末尾往回数到第一个非正值 ⇒ 窗口无限长**
          ⇒ 窗口化后**上限 = 窗口天数**。已 grep 全库：**该字段没有任何消费方**
          （既没落 `mainforce_state`、也没进任何 API/前端；唯一同名变量在研究脚本
          `mainforce_factor_backtest.py` 里自算）⇒ 实务零影响；
          **将来若要用它，必须改回整表读（或按 code 单独查）**。
      ⚠️ 窗口化**不读也不写**本机磁盘缓存（那是**整表口径**，混用会串味）。
      ⚠️ 若存在**陈旧代码**（最后一行早于窗口）或**判不出** ⇒ **自动退回整表读**
        （见 `_stale_flow_codes`：宁可多读一次，也不静默改变这些票的降级口径）。
    """
    ensure_table()
    win = int(days) if days and int(days) > 0 else None

    # ★★ 2026-10-31：整表读安全阀（详见 `_full_read_guard` 注释）。
    #   `>0` 表示"表已太大，禁止整表读，改用该窗口天数"。
    _deny_win = _full_read_guard()

    # ★★ 2026-10-18（egress 实测）：`days=None` = **整表读**，实测该语句累计
    #   191 次 / **2000 万行 / ≈1.7GB**（全项目出口流量第一名）——全部来自研究脚本。
    #   生产路径（`mainforce/state.refresh_all`）已传 days=FLOW_WINDOW_DAYS ✓。
    if win is None:
        print("[mainflow] [WARN] load_flow_map(days=None) ⇒ 整表读（≈8.7MB/次）；"
              "生产路径必须传 days，仅研究脚本允许全量")
        if _deny_win:
            win = _deny_win
            print(f"[mainflow] ❌ 整表读被安全阀拒绝（表行数超上限）"
                  f" ⇒ 降级为最近 {win} 天（整表读峰值会超实例内存）")

    cutoff = _flow_window_cutoff(win) if win else ""

    def _deny(reason: str):
        """**退回整表读的统一出口**：返回 `(win, cutoff)`。

        ★ 2026-10-31：原来三处都是裸的 `win = None`（①取不到最新日期 ②陈旧判据不可用
          ③存在陈旧代码）。前两处是"宁多读不给错窗口"，第三处是"不静默改降级口径"——
          这两个理由本身没错，但**表长到 38 万行后，"多读"会直接把进程顶死**。
          ⇒ 统一走这里：表没超限就维持原语义（退回整表读）；超限则改用降级窗口并出声。
        """
        if _deny_win:
            print(f"[mainflow] ⚠️ 需退回整表读（{reason}），但表行数超安全阀上限"
                  f" ⇒ 改用最近 {_deny_win} 天（整表读峰值会超 Render 内存）")
            return _deny_win, _flow_window_cutoff(_deny_win)
        return None, ""

    if win and not cutoff:
        win, cutoff = _deny("取不到最新日期")
    if win:
        stale = _stale_flow_codes(cutoff)
        if stale is None:
            win, cutoff = _deny("陈旧判据不可用")
        elif stale:
            print(f"[mainflow] {len(stale)} 只代码资金流最后一行早于 {cutoff}"
                  f"（窗口化会把这些票从「有旧数据」变成「无数据」，"
                  f"改变 overlay 的降级口径；例: {stale[:3]}）")
            win, cutoff = _deny("存在陈旧代码")
    cache_key = "all" if not codes else ",".join(sorted(str(c) for c in codes))
    if win:
        cache_key = f"last{win}:{cache_key}"
    hit = _FLOW_MAP_CACHE.get(cache_key)
    if hit and _cache_fresh(hit):
        return hit["rows"]
    ver = _ver_now()
    # ★ 跨进程持久缓存：只在「全表读」时启用（带 codes 的查询行数少、组合无穷；
    #   窗口读同理 —— 它与整表口径不同，落盘会串味）
    if not codes and not win:
        disk = _disk_load(ver)
        if disk is not None:
            _flow_cache_put(cache_key, ver, disk)
            print(f"[mainflow] 整表读命中本机缓存（{len(disk)} 只）→ 零 Supabase 流量")
            return disk
    where, params = [], []
    if codes:
        where.append("code = ANY(%s)")
        params.append(codes)
    if win:
        where.append("date >= %s")
        params.append(cutoff)
    sql = ("SELECT code, date, main_net, super_net, big_net, main_pct, super_pct, "
           "close, pct_chg FROM mainflow_history")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY code, date ASC"
    if db._use_postgres:
        rows = db.fetch(sql, tuple(params)) if params else db.fetch(sql)
    else:
        # SQLite（本地测试）：`code = ANY(%s)` 不受支持（原实现同样只在 PG 下走 codes 分支）；
        # 窗口条件 `date >= %s` 是通用 SQL ⇒ SQLite 下照常传参。
        rows = db.fetch(sql, tuple(params)) if (params and not codes) else db.fetch(sql)
    by_code = {}
    for r in rows:
        by_code.setdefault(r["code"], []).append({
            "date": str(r["date"]), "main_net": r["main_net"], "super_net": r["super_net"],
            "big_net": r["big_net"], "main_pct": r["main_pct"], "super_pct": r["super_pct"],
            "close": r["close"], "pct_chg": r["pct_chg"],
        })
    _flow_cache_put(cache_key, ver, by_code)   # ★ 2026-09-28：条数 + 行数双上限（见该函数）
    if not codes and not win:
        _disk_save(ver, by_code)         # 落盘 → 下一个新进程零 egress
    return by_code


_FLOW_CACHE = {}      # {code: {"ts", "ver", "rows"}} 单只缓存（战法闸门逐信号调用）
_FLOW_TTL = 1800      # 单只数据小，保留固定 TTL（版本门控主要针对整表读）
_FLOW_CACHE_MAX = 800


def load_flow(code: str) -> list:
    """单只股票的资金流（升序），详情页/实时叠加用（避免全表加载）。"""
    hit = _FLOW_CACHE.get(code)
    if hit and time.time() - hit["ts"] <= _FLOW_TTL:
        return hit["rows"]
    ensure_table()
    rows = db.fetch("SELECT date, main_net, super_net, big_net, main_pct, super_pct, "
                    "close, pct_chg FROM mainflow_history WHERE code = %s "
                    "ORDER BY date ASC", (code,))
    out = [{"date": str(r["date"]), "main_net": r["main_net"], "super_net": r["super_net"],
            "big_net": r["big_net"], "main_pct": r["main_pct"], "super_pct": r["super_pct"],
            "close": r["close"], "pct_chg": r["pct_chg"]} for r in rows]
    if len(_FLOW_CACHE) >= _FLOW_CACHE_MAX:
        _FLOW_CACHE.clear()
    _FLOW_CACHE[code] = {"ts": time.time(), "rows": out}
    return out
