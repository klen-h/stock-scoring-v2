# -*- coding: utf-8 -*-
"""
pytest 全局夹具配置 —— **先于任何测试模块 import `app`** 执行。

★★ 为什么必须有这个文件（2026-12-20 事故）：
  `app/__init__.py` 在 import 时会自动加载 `backend/.env`；本机 `.env` 里是**生产 PostgreSQL** 的
  `DATABASE_URL`。只要有谁跑 pytest 时忘了带 `DATABASE_URL=sqlite://...`，所有测试夹具就会直连生产库 ——
  测试夹具里的 `DELETE FROM backtest_prices WHERE code=...` 当天真的删掉了生产表的上证指数日线。
  ⇒ 这里在 conftest import 阶段（早于测试模块被收集）把 `DATABASE_URL` 兜底成 SQLite：
  已显式设置的环境变量不覆盖（`setdefault`），但"没设"一律按本地 SQLite 处理。
  ⚠️ `app.database.Database` 对任何非 `postgresql://` 的 URL 都使用本地 `backend/data/app.db`。
"""
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./data/test_gate.db")

# 双保险：确实连上了 PostgreSQL（例如有人在 conftest 之前就 import 了 app）⇒ 直接拒绝收集。
try:
    from app.database import db as _db  # noqa: E402

    if getattr(_db, "is_postgres", False):
        raise RuntimeError(
            "测试进程连到了 PostgreSQL（生产库）——禁止在测试里使用生产数据库。"
            "请设置 DATABASE_URL=sqlite:///./data/test_gate.db 后重跑。")
except ImportError:
    pass
