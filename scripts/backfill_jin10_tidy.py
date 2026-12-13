# -*- coding: utf-8 -*-
"""
================================================================================
金十整理新闻（`jin10_tidy_news`）历史回补
================================================================================
【为什么需要】`jin10_tidy.compute()` 的取数键是 `category_id + date`，
  **上游支持任意历史日期**（2026-12-13 实测可回溯到 2026-01，None 的日子全是非交易日）。
  表里的"最早 2026-10-29"只是**本项目自己的入库起点**，不是数据边界。

【为什么不直接用 compute()】
  ① `compute()` **逐条 INSERT**（一天 6 栏 × 约 20 条 = 120 次往返），
     回补几十天时 Supabase pooler 会因长事务/空闲**主动断连**
     （实测：`server closed the connection unexpectedly` / `rollback failed`）；
  ② 内部无 sleep，一次 days=15 连发 90 请求，容易触发上游限流。
  ⇒ 本脚本复用它的 `_fetch_by_date / _split_contents / _classify`，
    **每栏一次多行 INSERT**（一天 6 次往返），并逐日节流。

【幂等】主键 `(date, category_id, seq)` + ON CONFLICT DO UPDATE ⇒ 重跑安全。

【用法】
  python scripts/backfill_jin10_tidy.py --from 2026-07-01 --to 2026-10-31
  python scripts/backfill_jin10_tidy.py --from 2026-07-01 --to 2026-10-31 --dry-run
================================================================================
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(HERE, "..", "backend")
ENV_PATH = os.path.join(BACKEND_DIR, ".env")


def load_env():
    if not os.path.exists(ENV_PATH):
        return
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
sys.path.insert(0, BACKEND_DIR)


def _days(a, b):
    d0 = datetime.strptime(a, "%Y-%m-%d")
    d1 = datetime.strptime(b, "%Y-%m-%d")
    out = []
    while d0 <= d1:
        out.append(d0.strftime("%Y-%m-%d"))
        d0 += timedelta(days=1)
    return out


def _save_batch(table, day, cat, items, classify):
    """一栏一次多行 INSERT（ON CONFLICT 幂等）。返回写入行数。"""
    from app.database import db
    if not items:
        return 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    rows, vals = [], []
    for it in items:
        rows.append("(%s,%s,%s,%s,%s,%s,%s,%s)")
        vals.extend([day, int(cat), it["group_name"], it["title"], it["content"],
                     classify(it["title"], it["content"]), it["seq"], now])
    sql = (f"INSERT INTO {table} (date, category_id, group_name, title, content, "
           f"tags, seq, created_at) VALUES " + ",".join(rows) +
           " ON CONFLICT (date, category_id, seq) DO UPDATE SET "
           "group_name=EXCLUDED.group_name, title=EXCLUDED.title, "
           "content=EXCLUDED.content, tags=EXCLUDED.tags")
    db.execute(sql, tuple(vals))
    return len(items)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d0", required=True, help="起始日 YYYY-MM-DD")
    ap.add_argument("--to", dest="d1", required=True, help="结束日 YYYY-MM-DD")
    ap.add_argument("--sleep", type=float, default=1.5, help="每个请求之间的间隔秒")
    ap.add_argument("--include-weekend", action="store_true", help="默认跳过周末")
    ap.add_argument("--dry-run", action="store_true", help="只列日期不发请求")
    args = ap.parse_args()

    from app import jin10_tidy as jt
    jt.ensure_tables()
    table = jt._TABLE
    cats = list(jt._TARGETS)          # 全 6 栏（人工回补求"补全"）

    dates = _days(args.d0, args.d1)
    if not args.include_weekend:
        dates = [d for d in dates
                 if datetime.strptime(d, "%Y-%m-%d").weekday() < 5]
    print("[backfill] %s ~ %s ｜ 工作日 %d ｜ 栏目 %d"
          % (args.d0, args.d1, len(dates), len(cats)))
    if args.dry_run:
        for d in dates:
            print("   ", d)
        return

    total_req = total_saved = 0
    empty_days, failed = [], []
    for i, d in enumerate(dates, 1):
        day_saved = 0
        for cat in cats:
            try:
                resp = jt._fetch_by_date(cat, d)
                total_req += 1
                if resp is None:
                    # token 失效是唯一需要人介入的故障 ⇒ 立即中止
                    if str(getattr(jt, "_last_error", "")).startswith("x-token"):
                        print("[backfill] 中止：%s" % jt._last_error)
                        print("[backfill] 进度 %d/%d ｜ 累计入库 %d" % (i - 1, len(dates), total_saved))
                        return
                    time.sleep(max(0.0, args.sleep / 2))
                    continue
                items = jt._split_contents(resp.get("contents") or [])
                if items:
                    day_saved += _save_batch(table, d, cat, items, jt._classify)
            except Exception as e:
                # 连接被 pooler 断开时，下一条 SQL 会自动重连（database.py 内建重试）
                failed.append("%s/%s" % (d, cat))
                print("[backfill] %s/%s ERR %s" % (d, cat, str(e)[:70]))
            time.sleep(max(0.0, args.sleep))
        total_saved += day_saved
        if day_saved == 0:
            empty_days.append(d)
        if i % 10 == 0 or i == len(dates):
            print("[backfill] 进度 %d/%d ｜ 累计入库 %d ｜ 空日 %d ｜ 失败 %d"
                  % (i, len(dates), total_saved, len(empty_days), len(failed)))

    print("\n[backfill] 完成：请求 %d ｜ 入库 %d 条 ｜ 空日 %d ｜ 失败 %d"
          % (total_req, total_saved, len(empty_days), len(failed)))
    if empty_days:
        print("[backfill] 空日: %s%s" % (", ".join(empty_days[:10]),
                                         " …" if len(empty_days) > 10 else ""))
    if failed:
        print("[backfill] 失败: %s%s" % (", ".join(failed[:8]),
                                         " …" if len(failed) > 8 else ""))


if __name__ == "__main__":
    main()
