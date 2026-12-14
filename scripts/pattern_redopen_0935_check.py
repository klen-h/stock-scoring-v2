# -*- coding: utf-8 -*-
"""
================================================================================
「缩量启动 + 次日红开」· **09:35 可执行入场** · 历史 in-sample 参考检验
================================================================================
判据冻结于 `PLAN_PATTERN_LAUNCH_EDGE.md` §9 v2.0（2026-12-15）。本脚本**只实现判据**。
★ 结论只能定位 `IN_SAMPLE_REFERENCE`（线索），**不出 GO/KILL、不进决策链**。

【为什么能算历史】形态参数虽是从历史挑出来的，但「09:35 入场」这一**执行假设**
  从未被看过；历史相对该组合是新的。按多重比较收紧 **Bonferroni P ≤ 0.025**。
【为什么不能当判据】相对形态参数仍是 in-sample ⇒ 必须前瞻复现才能上线。

【口径（§9.2）】
  信号   backtest_prices，默认参数，date < 2026-10-15（历史段）
  分钟价 zzshare stk_mins(freq='1min') → T+1 的 **09:35 bar close**；
         vol=0 顺延到下一根有成交的 bar（计数披露）
  红开   open(T+1)/close(T) − 1 > 0；gap≥0.098 剔除（一字板买不进）
  出场   T+10 收盘；成本 0.30%；基准 = 同批信号非红开组
  聚类   按信号日 bootstrap B=4000；P≤0.025 才算线索

【缓存】`data/pattern_redopen_0935_cache.json`（信号 + 分钟入场价），避免重复读库/外呼。
用法：python scripts/pattern_redopen_0935_check.py [--json] [--max-signals N]
================================================================================
"""
import argparse
import io
import json
import os
import random
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
for _line in open(BACKEND / ".env", encoding="utf-8"):
    _line = _line.strip()
    if _line and not _line.startswith("#") and "=" in _line:
        _k, _v = _line.split("=", 1)
        os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from app import pattern_launch as pl                      # noqa: E402
from app.zzshare_client import get_api, to_zz_code        # noqa: E402

CACHE = ROOT / "data" / "pattern_redopen_0935_cache.json"
FORWARD_START = "2026-10-15"
COST = 0.003
FWD = 10
LIMIT_GAP = 0.098
B_BOOT, SEED = 4000, 20261215
ALPHA_BONF = 0.025             # 同一批数据第 2 次构造（§9.2）
GATE_DAYS, GATE_OBS = 20, 120
CHUNK = 80


def _load_cache():
    c = {"signals": None, "minutes": {}, "bars": {}, "obs": []}
    if CACHE.exists():
        try:
            old = json.loads(CACHE.read_text(encoding="utf-8"))
            c.update(old)                  # 兼容崩溃前只含 signals/minutes 的旧缓存
        except (ValueError, OSError) as e:
            print("[cache] 读取失败，重建:", str(e)[:70])
    return c


def _save_cache(c):
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE)


def _historical_signals(cache):
    """按 code 分块读 bars（大查询会超时）→ scan_stock → 历史信号。只缓存结果。"""
    if cache.get("signals") is not None:
        return cache["signals"]
    codes = pl.all_codes()
    cfg = pl.get_config()
    sigs = []
    t0 = time.time()
    for ci in range(0, len(codes), CHUNK):
        chunk = codes[ci:ci + CHUNK]
        ph = ",".join(["%s"] * len(chunk))
        rows = pl.db.fetch(
            "SELECT code, date, open, high, low, close, volume FROM backtest_prices "
            f"WHERE code IN ({ph}) AND date >= '2024-05-30' ORDER BY code, date ASC",
            tuple(chunk)) or []
        bulk = {}
        for r in rows:
            cl, op, hi, lo = (float(r["close"] or 0), float(r["open"] or 0),
                              float(r["high"] or 0), float(r["low"] or 0))
            if min(cl, op, hi, lo) <= 0:
                continue
            bulk.setdefault(r["code"], []).append({
                "date": str(r["date"])[:10], "open": op, "high": hi, "low": lo,
                "close": cl, "volume": float(r["volume"] or 0), "pct": None})
        for bars in bulk.values():
            prev = None
            for b in bars:
                if prev:
                    b["pct"] = (b["close"] / prev - 1) * 100
                prev = b["close"]
        for code, bars in bulk.items():
            for s in pl.scan_stock(bars, cfg):
                d = str(s.get("date") or "")[:10]
                if d < FORWARD_START:
                    sigs.append({"date": d, "code": code})
        print("  [scan] chunk %d/%d elapsed=%.0fs" %
              (ci // CHUNK + 1, (len(codes) + CHUNK - 1) // CHUNK,
               time.time() - t0), flush=True)
    cache["signals"] = sigs
    _save_cache(cache)
    return sigs


def _entry_from_minutes(code, day, cache, api):
    """T+1 的 09:35 bar close；vol=0 顺延。返回 (price, shifted, err)。"""
    key = "%s|%s" % (code, day)
    hit = cache["minutes"].get(key)
    if hit is not None:
        return hit.get("price"), int(hit.get("shifted") or 0), hit.get("err")
    try:
        df = api.stk_mins(ts_code=to_zz_code(code), trade_time=day, freq="1min")
        if df is None or len(df) == 0:
            res = {"price": None, "shifted": 0, "err": "empty"}
        else:
            d = df.copy()
            d["_t"] = d["trade_time"].astype(str).str[-4:]
            d = d[d["_t"].between("0935", "0942")]
            d = d[d["vol"].fillna(0) > 0]
            if len(d) == 0:
                res = {"price": None, "shifted": 0, "err": "no_vol"}
            else:
                # ★★ 2026-12-15 修：`stk_mins` 返回**倒序**（1500 在最前）。
                #   原实现直接 iloc[0] ⇒ 取到 0942 而非冻结口径的 0935，
                #   1006/1006 全被误记"顺延"。必须先按时间升序再取第一根。
                d = d.sort_values("_t")
                row = d.iloc[0]
                res = {"price": float(row["close"]),
                       "shifted": 1 if str(row["_t"]) != "0935" else 0, "err": None}
    except Exception as e:
        res = {"price": None, "shifted": 0, "err": type(e).__name__}
    cache["minutes"][key] = res
    return res["price"], res["shifted"], res["err"]


def _bars_for_signal(code, day, cache):
    """取该信号需要的 3 根 bar（T close / T+1 open / T+10 close），带 DB 重试与缓存。

    ★ 2026-12-15 修：原实现逐只 `pl.load_bars(code)` 无重试 ⇒ Supabase 一次超时
      直接把整轮 700 条观测打挂。现在只缓存**需要的 3 根**（不是整段 600 根），
      并重试用连接重置（MEMORY §数据：Supabase 长跑会 SSL 断连）。
    """
    key = "%s|%s" % (code, day)
    hit = cache["bars"].get(key)
    if hit is not None:
        return hit
    for attempt in range(4):
        try:
            bars = pl.load_bars(code)
            idx = {b["date"]: i for i, b in enumerate(bars)}
            i = idx.get(day)
            if i is None or i + 1 + FWD >= len(bars):
                res = None
            else:
                res = {"t_close": bars[i]["close"],
                       "d1": bars[i + 1]["date"],
                       "d1_open": bars[i + 1]["open"],
                       "t10_close": bars[i + 1 + FWD]["close"]}
            cache["bars"][key] = res
            return res
        except Exception as e:
            print("  [bars] %s %s retry %d: %s" % (code, day, attempt + 1,
                                                   str(e)[:60]), flush=True)
            try:
                pl.db._reset_pg_conn()
            except Exception as e2:
                print("  [bars] reset conn failed: %s" % str(e2)[:50], flush=True)
            time.sleep(2 * (attempt + 1))
    cache["bars"][key] = None
    return None


def _boot_diff(red, non, b=B_BOOT, seed=SEED):
    cr, cn = defaultdict(list), defaultdict(list)
    for d, _, _, r in red:
        cr[d].append(r)
    for d, _, _, r in non:
        cn[d].append(r)
    kr, kn = list(cr), list(cn)
    if not kr or not kn:
        return None
    nr, nn = sum(len(v) for v in cr.values()), sum(len(v) for v in cn.values())
    rng = random.Random(seed)
    diffs = []
    for _ in range(b):
        sr = sum(sum(cr[rng.choice(kr)]) for _ in range(len(kr))) / nr
        sn = sum(sum(cn[rng.choice(kn)]) for _ in range(len(kn))) / nn
        diffs.append(sr - sn)
    diffs.sort()
    return {"p": sum(1 for x in diffs if x <= 0) / float(b),
            "lo": diffs[int(0.025 * (b - 1))], "hi": diffs[int(0.975 * (b - 1))]}


def _desc(tag, rows):
    rets = [r[3] for r in rows]
    if not rets:
        return {"tag": tag, "n": 0, "days": 0}
    return {"tag": tag, "n": len(rets), "days": len({r[0] for r in rows}),
            "win": sum(1 for x in rets if x > 0) / float(len(rets)),
            "mean": statistics.mean(rets), "median": statistics.median(rets)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="缩量启动红开 · 09:35 入场 · in-sample 参考")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-signals", type=int, default=0)
    args = ap.parse_args(argv)

    cache = _load_cache()
    print("# 缩量启动 + 红开 + **09:35 入场** · 历史 in-sample 参考\n", flush=True)
    print("> §9 v2.0 冻结判据 ｜ Bonferroni P≤%.3f ｜ **不出 GO/KILL、不进决策链**\n"
          % ALPHA_BONF, flush=True)
    sigs = _historical_signals(cache)
    print("- 历史信号 %d 条 / %d 信号日" %
          (len(sigs), len({s["date"] for s in sigs})), flush=True)
    if args.max_signals:
        sigs = sigs[:args.max_signals]
        print("- 仅取前 %d 条（--max-signals）" % len(sigs), flush=True)

    api = get_api()
    obs, rej = [], {"limit_open": 0, "no_bars": 0, "no_minute": 0,
                    "not_matured": 0, "entry_shifted": 0}
    by_code = {}
    for s in sigs:
        by_code.setdefault(s["code"], []).append(s["date"])
    t0 = time.time()
    done = seen = 0
    for code, days in by_code.items():
        for day in days:
            seen += 1
            b = _bars_for_signal(code, day, cache)
            if not b:
                rej["not_matured"] += 1
                continue
            gap = b["d1_open"] / b["t_close"] - 1.0 if b["t_close"] > 0 else 0.0
            if gap >= LIMIT_GAP:
                rej["limit_open"] += 1
                continue
            entry, shifted, err = _entry_from_minutes(code, b["d1"], cache, api)
            if not entry or entry <= 0:
                rej["no_minute"] += 1
                continue
            rej["entry_shifted"] += int(shifted or 0)
            obs.append((day, code, gap, b["t10_close"] / entry - 1.0 - COST))
            done += 1
        if seen % 50 < len(days):
            _save_cache(cache)
            print("  [resume] %d/%d signals · %d obs · %.0fs"
                  % (seen, len(sigs), done, time.time() - t0), flush=True)
    _save_cache(cache)

    red = [o for o in obs if o[2] > 0]
    non = [o for o in obs if o[2] <= 0]
    d_all, d_red, d_non = _desc("all", obs), _desc("red_open", red), _desc("non_red", non)
    diff = _boot_diff(red, non)
    gated = d_all["days"] >= GATE_DAYS and d_all["n"] >= GATE_OBS
    verdict = "IN_SAMPLE_REFERENCE" if gated else "INSUFFICIENT"

    print("\n## 结果（T+%d，扣 %.2f%% 成本）" % (FWD, COST * 100))
    print("- 到期观测 %d / 信号日 %d ｜剔除：一字板 %d / 未到期 %d / 分钟价缺失 %d ｜09:35 顺延 %d"
          % (d_all["n"], d_all["days"], rej["limit_open"], rej["not_matured"],
             rej["no_minute"], rej["entry_shifted"]))
    for d in (d_all, d_red, d_non):
        if d["n"]:
            print("- %-9s n=%4d / %3d日 ｜胜率 %5.1f%% ｜净均 %+.2f%% ｜中位 %+.2f%%"
                  % (d["tag"], d["n"], d["days"], d["win"] * 100,
                     d["mean"] * 100, d["median"] * 100))
        else:
            print("- %-9s n=0" % d["tag"])
    if diff:
        print("- 组间差 %+.2fpp ｜95%%CI [%+.2f,%+.2f] ｜P(≤0)=%.4f ⇒ Bonferroni(%.3f) **%s**"
              % ((d_red["mean"] - d_non["mean"]) * 100, diff["lo"] * 100,
                 diff["hi"] * 100, diff["p"], ALPHA_BONF,
                 "线索成立" if diff["p"] <= ALPHA_BONF else "不成立"))
    print("- 判定 **%s** ｜⚠️ 历史回补分钟线、09:35 收盘价≠实际成交价；"
          "**不得上线，须前瞻复现**\n" % verdict)

    out = {"script": "pattern_redopen_0935_check", "verdict": verdict,
           "all": d_all, "red": d_red, "non": d_non, "diff": diff, "rej": rej}
    if args.json:
        print("JSON " + json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
