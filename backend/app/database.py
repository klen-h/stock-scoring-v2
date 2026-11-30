"""
================================================================================
【文件作用】数据库核心模块
================================================================================

支持两种数据库：
  - SQLite（默认）：本地开发，数据文件存在 backend/data/app.db
  - PostgreSQL：生产部署（Supabase / Neon 等云数据库）

通过环境变量 DATABASE_URL 切换：
  - 不设置 / sqlite:///...  → SQLite
  - postgresql://user:pass@host/db  → PostgreSQL

使用方式：
  from app.database import db
  rows = db.fetch("SELECT * FROM flash_news ORDER BY time DESC LIMIT 10")
  db.execute("INSERT INTO flash_news (...) VALUES (...)", params)
================================================================================
"""

import os
import re
import json
import time
import sqlite3
import threading
from typing import List, Dict, Any, Optional, Tuple
from contextlib import contextmanager

# ★★ 2026-11-29：PG 连接策略换代 —— 进程内**共享单连接 + RLock 串行**。
# 历史两代都有硬伤（同一台远程 Supabase 东京节点实测：建连 1.51s / 复用查询 0.16s）：
#   ① thread-local 永不归还 —— 线程数一多累积到 15 个 idle，把 Supavisor
#      session 池（pool_size=15）打满，全站不可用（8c602cff 的 TTL+GC 修不动
#      活跃线程：每次操作都刷新时间戳）。
#   ② 用完即关 —— 根治了泄漏，但每条 SQL 都付一次建连成本（1.5~3s），
#      status() 这类 6 条查询的接口实测 7~16s（用户："接口有点慢，正常吗"）。
# 现在：进程内共享 1 条连接，锁覆盖整个使用期（执行+commit）串行化：
#   · 槽位恒占 1 个（本地/服务器两个进程合计 2 个，pool_size=15 高枕无忧）
#   · 查询零重复建连
#   · 单用户低并发场景串行无感；长查询持锁数秒可接受（本应用无高频并发写）
#   · Supabase 断空闲连接 ⇒ 下一条 SQL 报错 ⇒ fetch/execute 的重建重试路径兜底
_PG_SHARED = {"conn": None, "ts": 0.0}
_PG_SHARED_LOCK = threading.RLock()
_PG_CONN_TTL_SEC = 300       # 5 分钟空闲 ⇒ GC 关闭释放槽位（close_idle_pg_conns）
_PG_IDLE_PROBE_SEC = 60      # 1 分钟空闲 ⇒ 取用前 SELECT 1 探活

# ── 数据库 URL 配置 ──
DATABASE_URL = os.environ.get("DATABASE_URL", "")
DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")

# ★ 进程内已执行的 DDL 集合（见 Database.execute 的去重逻辑）：
#   避免循环里的建表语句反复触发 PostgREST schema cache 重载（流量黑洞）。
_DDL_DONE = set()

# ★★ 2026-11-30（用户："给 collect_brief_data 加一层计时，先出个哪个查询最贵的清单"）：
#   **可选慢查询日志**，默认关闭 ⇒ 零开销（只在开启时取 perf_counter）。
#   为什么需要它：决策卡实测 571/602 秒，但"哪个查询最贵"只能猜。
#   而 PG 走 `_PG_SHARED_LOCK` 串行（见下方 `_get_conn`）⇒ **逐条 SQL 计时就是真实占比**，
#   不会被并行掩盖；这比在业务函数里到处插 time.time() 更准也更省事。
#   开启：`DB_SLOW_LOG=1`；阈值：`DB_SLOW_MS=300`（毫秒，默认 300）。
_DB_SLOW_LOG = (os.environ.get("DB_SLOW_LOG") or "").strip().lower() in ("1", "true", "on")
try:
    _DB_SLOW_MS = float(os.environ.get("DB_SLOW_MS") or 300)
except ValueError:
    _DB_SLOW_MS = 300.0


def _sql_tag(sql: str) -> str:
    """SQL 单行摘要（去换行 + 截断）——日志用；SQL 本身是 ASCII，不破铁律⑥。"""
    return " ".join(str(sql or "").split())[:120]


def _log_slow(sql: str, ms: float, rows: int = None) -> None:
    if not _DB_SLOW_LOG or ms < _DB_SLOW_MS:
        return
    tail = f" rows={rows}" if rows is not None else ""
    print(f"[db] slow {ms:.0f}ms{tail} | {_sql_tag(sql)}")

# ★★ 2026-10-31：**跨进程**的 DDL 去重（上面那个集合跨重启失效）。
#   背景：Render 实测每 2 分钟重启一次，每次重启都重跑 111 张表 DDL；
#   而 PostgREST 对**任何 DDL**（哪怕 `IF NOT EXISTS` 什么都不做）都会触发
#   schema cache **全量重载**（重拉全部关系）⇒ 30 天把 Supabase egress
#   打到 19.46GB（配额 5GB），项目被 402 限流。
#   改法：DDL 之前先用 `to_regclass` 查目标是否存在（纯本地系统表查询，
#   返回一个 OID，几乎零流量），已存在就直接跳过 ⇒ 重启不再产生 DDL 流量。
_DDL_SKIPPED = 0

# 进程级 relation 缓存：一次 `pg_class` 查询拉全 public 的 relation，
# 之后所有 DDL 判断都走内存。★ Supabase 远程节点单次往返实测 ~1.3s，
# 逐个 `to_regclass` 会把启动拖到 100s+（比它省下的 DDL 还慢）。
_ALL_REL = None

# ★★ 2026-11-30：**列存在性缓存**（`ALTER TABLE ... ADD COLUMN` 的检查）。
#   原先每个 ALTER 都查一次 `information_schema.columns`，实测 0.375s/次；
#   决策卡路径上 48 次 = **18 秒**（cProfile 实测 `_ddl_already_done` cumtime 18.0s）。
#   列一旦存在就不会消失 ⇒ 进程内记住即可。
_COL_DONE = {}

_RE_CREATE_TABLE = re.compile(
    r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w\.\"]+)", re.I)
_RE_CREATE_INDEX = re.compile(
    r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w\.\"]+)", re.I)
_RE_ALTER_ADD = re.compile(
    r"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([\w\.\"]+)\s+ADD\s+(?:COLUMN\s+)?"
    r"(?:IF\s+NOT\s+EXISTS\s+)?([\w\"]+)", re.I)
# schema.sql 里的建表清单（用于判断"是否全部已存在"）
_RE_SCHEMA_TABLE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w\"]+)", re.I)


def _norm_rel(name: str) -> str:
    """规范化 relation 名：去引号 + 补 `public.` 前缀（供 `to_regclass` 用）。"""
    n = str(name or "").strip().strip('"')
    if "." not in n:
        n = "public." + n
    return n


def close_idle_pg_conns(max_idle_sec: int = _PG_CONN_TTL_SEC) -> int:
    """共享连接空闲超过 max_idle_sec ⇒ 关闭释放 Supavisor 槽位，返回关闭条数（0/1）。

    调度器 GC 循环每 5 分钟调一次：空闲期主动释放槽位（与 Supavisor 单方面
    断空闲连接的行为打平），关闭后下一条 SQL 自动重建（付 1 次建连成本）。
    """
    with _PG_SHARED_LOCK:
        conn = _PG_SHARED.get("conn")
        if conn is None:
            return 0
        idle = time.monotonic() - (_PG_SHARED.get("ts") or 0.0)
        if idle < max_idle_sec:
            return 0
        try:
            conn.close()
        except Exception as e:
            print(f"[database] close idle conn failed: {str(e)[:80]}")  # ASCII
        _PG_SHARED["conn"] = None
        return 1


class Database:
    """
    数据库操作类。
    
    自动适配 SQLite / PostgreSQL：
      - SQLite：使用 sqlite3，线程锁保证并发安全
      - PostgreSQL：使用 psycopg2，连接池管理
    """
    
    def __init__(self):
        self._use_postgres = DATABASE_URL.startswith("postgresql://")
        self._local = threading.local()
        
        if self._use_postgres:
            print(f"[database] 使用 PostgreSQL 数据库")
        else:
            os.makedirs(DATA_DIR, exist_ok=True)
            self._db_path = os.path.join(DATA_DIR, "app.db")
            print(f"[database] 使用 SQLite 数据库: {self._db_path}")
    
    @property
    def is_postgres(self) -> bool:
        """后端类型（★ 2026-10-24 BK-35 公开化）：模块级 DDL 分支用本属性，
        不要再读私有 `_use_postgres`（审查已把外部读私有属性记为问题）。"""
        return self._use_postgres

    # ── 连接管理 ──
    
    def _get_sqlite_conn(self) -> sqlite3.Connection:
        """获取 SQLite 连接（线程本地单例）"""
        if not hasattr(self._local, 'sqlite_conn') or self._local.sqlite_conn is None:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")  # 并发读写优化
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.sqlite_conn = conn
        return self._local.sqlite_conn
    
    def _get_pg_conn(self):
        """获取共享 PG 连接（进程内单例；**调用方须持有 _PG_SHARED_LOCK**，RLock 可重入）。

        取用前两级检查（保留上一代语义）：
          ① closed 或空闲超过 _PG_CONN_TTL_SEC  ⇒ 丢弃重建
          ② 空闲超过 _PG_IDLE_PROBE_SEC         ⇒ SELECT 1 探活，失败即重建
        关键超时参数保留：connect_timeout 10s、keepalives（防云库断空闲连接）。
        """
        import psycopg2
        import psycopg2.extras
        conn = _PG_SHARED.get("conn")
        last_ts = _PG_SHARED.get("ts") or 0.0
        now = time.monotonic()

        if conn is not None:
            idle = now - last_ts
            if conn.closed or idle > _PG_CONN_TTL_SEC:
                self._reset_pg_conn()
                conn = None
            elif idle > _PG_IDLE_PROBE_SEC:
                try:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                except Exception:
                    self._reset_pg_conn()
                    conn = None

        if conn is None:
            conn = psycopg2.connect(
                DATABASE_URL,
                cursor_factory=psycopg2.extras.RealDictCursor,
                connect_timeout=10,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=3,
            )
            _PG_SHARED["conn"] = conn

        _PG_SHARED["ts"] = now
        return conn

    def _touch_pg_conn(self, conn) -> None:
        """刷新共享连接的最近使用时间（保留旧签名；_get_pg_conn 里也已刷新）。"""
        if not self._use_postgres:
            return
        if _PG_SHARED.get("conn") is conn:
            _PG_SHARED["ts"] = time.monotonic()

    def _reset_pg_conn(self):
        """丢弃共享 PG 连接（下次访问时重建；fetch/execute 的死连接重试路径用）"""
        with _PG_SHARED_LOCK:
            conn = _PG_SHARED.get("conn")
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            _PG_SHARED["conn"] = None
            _PG_SHARED["ts"] = 0.0

    @contextmanager
    def _get_conn(self, readonly: bool = False):
        """获取数据库连接（上下文管理器）。

        ★ 2026-11-29：PG 分支改为**共享单连接 + 进程内锁串行**（见模块头注释）。
          锁覆盖整个使用期（执行 + commit），保证同一时刻只有一个线程在用连接；
          **不再用完即关** —— 否则每条 SQL 都付 1.5~3s 的远程建连成本。
          各操作独立 commit，跨线程不串事务。

        ★★ 2026-11-30（用户选 A）：新增 `readonly` —— **只读路径走 autocommit**。
          为什么：cProfile 实测 `conn.commit` **0.199s/次 × 69 次 = 13.7s**（决策卡），
          而其中绝大多数是 `fetch()`（纯读）。psycopg2 在 `autocommit=False` 时
          每条 execute 都要付 BEGIN + COMMIT 两次往返；`autocommit=True` 则零事务开销。
          ⚠️ **写路径（`execute`）绝不能走 readonly**：DDL 的
            `SET LOCAL lock_timeout='15s'` 只在事务内有效，autocommit 下会静默失效
            （那条防 hang 保护就没了）。所以 `execute` 保持 readonly=False。
          ⚠️ 嵌套安全：RLock 可重入；内层若再调 `_get_conn()`（非 readonly），
            在 autocommit=True 的连接上 `commit()` 是 **no-op**，无害；
            本层 `finally` 只恢复标志位，不发网络包。
        """
        if self._use_postgres:
            with _PG_SHARED_LOCK:
                conn = self._get_pg_conn()
                if readonly:
                    _prev = bool(conn.autocommit)
                    try:
                        conn.autocommit = True
                    except Exception:
                        # 切不过去（连接异常）⇒ 丢弃重建，由调用方的重试路径兜底
                        self._reset_pg_conn()
                        raise
                    try:
                        yield conn
                        self._touch_pg_conn(conn)
                    finally:
                        try:
                            conn.autocommit = _prev      # 只恢复标志位，不发网络包
                        except Exception:
                            self._reset_pg_conn()
                else:
                    try:
                        yield conn
                        conn.commit()
                        self._touch_pg_conn(conn)
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception as e:
                            # 连接已死（如 Supabase 断开空闲连接），丢弃以便下次重建
                            print(f"[database] rollback failed: {str(e)[:80]}")  # ASCII
                            self._reset_pg_conn()
                        raise
        else:
            conn = self._get_sqlite_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    
    # ── 基础操作 ──
    
    def _public_relations(self) -> set:
        """`{"public.表或索引名", ...}`，进程内只查一次。

        ★ 用 `pg_class`（含表/索引/序列）一次性拉全，而不是逐个 `to_regclass`：
          远程节点每次往返 ~1.3s，111 次 DDL 就是 145s。
        ★ 查询失败返回空集合 ⇒ 调用方会继续执行 DDL（fail-open，不阻塞建表）。
        """
        global _ALL_REL
        if _ALL_REL is not None:
            return _ALL_REL
        try:
            # ★ 2026-11-30：纯读 ⇒ autocommit（同 fetch，省一次 COMMIT 往返）
            with self._get_conn(readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT c.relname AS relname FROM pg_class c "
                                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                                "WHERE n.nspname = 'public'")
                    _ALL_REL = {"public." + str(r.get("relname"))
                                for r in (cur.fetchall() or [])}
        except Exception:
            _ALL_REL = set()
        return _ALL_REL

    def _ddl_already_done(self, sql: str) -> bool:
        """DDL 目标已存在则返回 True（调用方跳过执行，避免 schema cache 重载）。

        ★ 只处理三种幂等 DDL：`CREATE TABLE` / `CREATE INDEX` / `ALTER TABLE ADD COLUMN`。
        ★ 解析失败或查询异常一律返回 False —— **宁可多跑一次 DDL，也不能漏建表**。
        ★ 用 `to_regclass`（本地系统表，返回 OID，几乎零流量）；
          列存在性查 `information_schema.columns`。
        ★ 仅在 PostgreSQL 下调用（SQLite 是本地文件，DDL 不产生网络流量）。
        """
        s = " ".join((sql or "").split())
        try:
            m = _RE_CREATE_TABLE.match(s) or _RE_CREATE_INDEX.match(s)
            if m:
                # ★ 走进程级缓存（一次 pg_class 查询），不再逐个 to_regclass
                return _norm_rel(m.group(1)) in self._public_relations()

            m = _RE_ALTER_ADD.match(s)
            if m:
                rel = _norm_rel(m.group(1))
                schema, _, table = rel.rpartition(".")
                col = m.group(2).strip('"')
                ckey = "%s.%s" % (rel, col)
                # ★ 2026-11-30：命中缓存直接返回（省掉 0.375s/次的确认往返）
                if ckey in _COL_DONE:
                    return _COL_DONE[ckey]
                with self._get_conn(readonly=True) as conn:     # ★ 2026-11-30：纯读
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT 1 FROM information_schema.columns "
                            "WHERE table_schema=%s AND table_name=%s "
                            "AND column_name=%s",
                            (schema or "public", table, col))
                        row = cur.fetchone()
                _COL_DONE[ckey] = row is not None
                return row is not None
        except Exception as e:
            # fail-open：宁可多执行一次 DDL，也不能漏建表
            print(f"[database] DDL 存在性检查失败，仍执行 DDL: {str(e)[:60]}")
        return False

    def execute(self, sql: str, params: tuple = None) -> int:
        global _DDL_SKIPPED
        """
        执行 SQL（INSERT/UPDATE/DELETE）。
        返回受影响的行数。连接异常时自动重建并重试一次。
        """
        # ★ DDL 去重（2026-09-08）：各模块的 ensure_table() 被放进循环里调用
        #   （资金流回填 544 只、矛盾扫描等），每秒 1-2 条 CREATE TABLE。
        #   每条 DDL 都会触发 PostgREST 的 **schema cache 全量重载**（实测每次
        #   ~1s、重新拉取全部 43 个关系）→ 这是 Supabase 日流量数百 MB 的元凶。
        #   建表语句均为 IF NOT EXISTS 幂等，进程内执行一次就够，重复调用直接跳过。
        _s = (sql or "").lstrip().upper()
        _is_ddl = _s.startswith(("CREATE TABLE", "CREATE INDEX", "ALTER TABLE"))
        _key = None
        if _is_ddl:
            _key = " ".join((sql or "").split())
            if _key in _DDL_DONE:
                return 0
            # ★ 跨进程去重（2026-10-31）：表/索引/列已存在 ⇒ 跳过 DDL。
            #   PostgREST 对任何 DDL 都会做 schema cache 全量重载，而 Render
            #   每次重启都会重跑 111 张表 DDL ⇒ 这才是 19.46GB egress 的真根因。
            if self._use_postgres and self._ddl_already_done(sql):
                _DDL_SKIPPED += 1
                _DDL_DONE.add(_key)
                return 0
            _DDL_DONE.add(_key)

        # SQLite 使用 ? 占位符，PostgreSQL 使用 %s
        if not self._use_postgres:
            sql = sql.replace("%s", "?")
        
        _t0 = time.perf_counter() if _DB_SLOW_LOG else 0.0
        for attempt in range(2):
            try:
                with self._get_conn() as conn:
                    if self._use_postgres:
                        with conn.cursor() as cur:
                            if _is_ddl:
                                # ★ 2026-09-15：DDL 加**锁超时**——`SET LOCAL` 只作用于
                                #   本事务，兼容 Supabase Supavisor 事务池（连接级
                                #   `options` 会被池忽略：实测 lock_timeout 仍为 0）。
                                #   防启动期大量 DDL（`db.init_tables()` + 各模块
                                #   ensure_table）与 Render 生产写入争表锁时**无限
                                #   hang**：实测本地后端卡在一条到 Supabase 的连接
                                #   5.5 分钟无响应（进程 8 分钟仅耗 0.98s CPU）→
                                #   lifespan 永不完成 → 所有请求超时（连 /api/health
                                #   都挂）。等锁超 15s 即报错 → execute 自带重试一次。
                                cur.execute("SET LOCAL lock_timeout = '15s'")
                            cur.execute(sql, params or ())
                            if _DB_SLOW_LOG:
                                _log_slow(sql, (time.perf_counter() - _t0) * 1000, cur.rowcount)
                            return cur.rowcount
                    else:
                        cur = conn.execute(sql, params or ())
                        if _DB_SLOW_LOG:
                            _log_slow(sql, (time.perf_counter() - _t0) * 1000, cur.rowcount)
                        return cur.rowcount
            except Exception:
                # ★ 2026-10-24（BK-35）：失败的 DDL 必须移出 _DDL_DONE——旧实现
                #   执行**前**就登记，失败后同一条建表语句本进程永不重试（假成功：
                #   SQLite 模式下 SERIAL 建表必抛 ⇒ 报告归档整体失效且无迹可查）。
                if _is_ddl and _key is not None and attempt > 0:
                    _DDL_DONE.discard(_key)
                if self._use_postgres and attempt == 0:
                    self._reset_pg_conn()  # 丢弃死连接，重试一次
                    continue
                if _is_ddl and _key is not None:
                    _DDL_DONE.discard(_key)
                raise
        return 0

    def fetch(self, sql: str, params: tuple = None) -> List[Dict]:
        """
        查询 SQL，返回字典列表。连接异常时自动重建并重试一次。
        """
        if not self._use_postgres:
            sql = sql.replace("%s", "?")
        
        _t0 = time.perf_counter() if _DB_SLOW_LOG else 0.0
        for attempt in range(2):
            try:
                # ★ 2026-11-30（方案 A）：纯读 ⇒ autocommit，省掉每条 SQL 的 COMMIT 往返
                with self._get_conn(readonly=True) as conn:
                    if self._use_postgres:
                        with conn.cursor() as cur:
                            cur.execute(sql, params or ())
                            _rows = [dict(row) for row in cur.fetchall()]
                            if _DB_SLOW_LOG:
                                _log_slow(sql, (time.perf_counter() - _t0) * 1000, len(_rows))
                            return _rows
                    else:
                        cur = conn.execute(sql, params or ())
                        columns = [desc[0] for desc in cur.description] if cur.description else []
                        _rows = [dict(zip(columns, row)) for row in cur.fetchall()]
                        if _DB_SLOW_LOG:
                            _log_slow(sql, (time.perf_counter() - _t0) * 1000, len(_rows))
                        return _rows
            except Exception:
                if self._use_postgres and attempt == 0:
                    self._reset_pg_conn()  # 丢弃死连接，重试一次
                    continue
                raise
        return []
    
    def fetch_one(self, sql: str, params: tuple = None) -> Optional[Dict]:
        """查询单条记录。"""
        results = self.fetch(sql, params)
        return results[0] if results else None
    
    def insert(self, table: str, data: Dict) -> int:
        """
        插入一条记录，返回 rowid。
        """
        columns = ", ".join(data.keys())
        placeholders = ", ".join(["%s"] * len(data))
        sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
        params = tuple(data.values())
        return self.execute(sql, params)
    
    def insert_many(self, table: str, items: List[Dict]) -> int:
        """批量插入，返回插入行数。"""
        if not items:
            return 0
        count = 0
        for item in items:
            self.insert(table, item)
            count += 1
        return count
    
    def upsert(self, table: str, data: Dict, conflict_columns: List[str]) -> int:
        """
        插入或更新（跨数据库兼容）。
        
        参数：
          table: 表名
          data: 要插入/更新的字典数据
          conflict_columns: 冲突时用于判断的列名列表
        """
        columns = list(data.keys())
        values = list(data.values())
        col_str = ", ".join(columns)
        placeholders = ", ".join(["%s"] * len(columns))
        
        if self._use_postgres:
            conflict_cols = ", ".join(conflict_columns)
            update_cols = ", ".join(
                f"{c} = EXCLUDED.{c}" for c in columns if c not in conflict_columns
            )
            if update_cols:
                sql = (f"INSERT INTO {table} ({col_str}) VALUES ({placeholders}) "
                       f"ON CONFLICT ({conflict_cols}) DO UPDATE SET {update_cols}")
            else:
                sql = (f"INSERT INTO {table} ({col_str}) VALUES ({placeholders}) "
                       f"ON CONFLICT ({conflict_cols}) DO NOTHING")
        else:
            sql = f"INSERT OR REPLACE INTO {table} ({col_str}) VALUES ({placeholders})"
        
        return self.execute(sql, tuple(values))

    def upsert_many(self, table: str, rows: List[Dict],
                    conflict_columns: List[str], page_size: int = 100) -> int:
        """
        批量 upsert（单事务 + execute_values 真批量），返回处理行数。

        为什么需要它：远程云库（本项目 Supabase 东京节点）单条 upsert 实测
        0.5s/条 —— 500 条逐条写要 4 分钟起步，看起来像"卡死"；
        execute_values 把每 100 行拼成一条 SQL，500 条 ≈ 5 次往返 ≈ 2.5s，
        差上百倍。全市场级写入（财务数据 / 行业映射）必须用这个。

        注意：rows 里所有 dict 的键必须一致（以第一行的键为准）。
        """
        if not rows:
            return 0

        if not self._use_postgres:
            # SQLite 是本地文件库，逐条足够快，直接复用单条 upsert
            n = 0
            for r in rows:
                self.upsert(table, r, conflict_columns)
                n += 1
            return n

        import psycopg2.extras
        columns = list(rows[0].keys())
        col_str = ", ".join(columns)
        conflict_cols = ", ".join(conflict_columns)
        update_cols = ", ".join(
            f"{c} = EXCLUDED.{c}" for c in columns if c not in conflict_columns)
        if update_cols:
            sql = (f"INSERT INTO {table} ({col_str}) VALUES %s "
                   f"ON CONFLICT ({conflict_cols}) DO UPDATE SET {update_cols}")
        else:
            sql = (f"INSERT INTO {table} ({col_str}) VALUES %s "
                   f"ON CONFLICT ({conflict_cols}) DO NOTHING")
        tuples = [tuple(r.get(c) for c in columns) for r in rows]

        for attempt in range(2):
            try:
                with self._get_conn() as conn:
                    with conn.cursor() as cur:
                        psycopg2.extras.execute_values(cur, sql, tuples,
                                                       page_size=page_size)
                    return len(tuples)
            except Exception:
                if attempt == 0:
                    self._reset_pg_conn()   # 连接已死（云库空闲断连），重建后重试一次
                    continue
                raise
        return 0

    # ── 初始化 ──
    
    def init_tables(self):
        """创建所有表（如果不存在）。"""
        schema_path = os.path.join(os.path.dirname(__file__), "..", "schema.sql")
        with open(schema_path, "r", encoding="utf-8") as f:
            schema_sql = f.read()

        # ★★ 2026-10-31：schema.sql 里的表**全部已存在**时整体跳过。
        #   `init_tables` 走的是 `cur.execute(schema_sql)`，**绕过了 `db.execute`
        #   的 DDL 去重** ⇒ 每次 Render 重启都会重跑这 30 张表的 DDL，
        #   而 PostgREST 对任何 DDL 都做 schema cache 全量重载（重拉全部关系）。
        #   这是 19.46GB egress 的主因之一。缺表时才执行（新部署 / 新增表），
        #   也可用 `FORCE_INIT_TABLES=1` 强制重跑一次。
        if self._use_postgres and os.environ.get("FORCE_INIT_TABLES") != "1":
            try:
                expected = {_norm_rel(x) for x in _RE_SCHEMA_TABLE.findall(schema_sql)}
                if expected:
                    existing = self._public_relations()
                    missing = expected - existing
                    if not missing:
                        print(f"[database] schema.sql 的 {len(expected)} 张表均已存在 ⇒ "
                              f"跳过 init_tables（避免 schema cache 重载）")
                        return
                    print(f"[database] 缺 {len(missing)} 张表，仍执行 init_tables: "
                          f"{sorted(missing)[:6]}")
            except Exception as e:
                print(f"[database] schema 比对失败，仍执行 init_tables: {str(e)[:70]}")

        with self._get_conn() as conn:
            if self._use_postgres:
                with conn.cursor() as cur:
                    cur.execute(schema_sql)
            else:
                # SQLite 需要逐条执行
                conn.executescript(schema_sql)
        
        if _DDL_SKIPPED:
            print(f"[database] 跳过 {_DDL_SKIPPED} 条已存在的 DDL"
                  f"（避免 PostgREST schema cache 重载）")
        print("[database] 数据表初始化完成")
    
    def close(self):
        """关闭连接。"""
        if hasattr(self._local, 'sqlite_conn') and self._local.sqlite_conn:
            self._local.sqlite_conn.close()
            self._local.sqlite_conn = None
        self._reset_pg_conn()


# ── 全局单例 ──
db = Database()
