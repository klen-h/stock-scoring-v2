"""
【文件作用】开发模式启动脚本

直接运行 `python run.py` 即可启动后端，效果等同于命令行执行：
  uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

参数说明：
  - "app.main:app" → 指向 app/main.py 文件里的 app 变量（即 FastAPI 实例）
  - host="0.0.0.0"  → 监听所有网卡（允许局域网/容器外访问；若只本机用可写 127.0.0.1）
  - port=8000       → 监听端口
  - reload=True     → 代码改动后自动重启（类似 nodemon），仅开发用，生产环境关闭

★ 2026-09-17 新增「启动前把关」_preflight：见其函数注释。目的只有一个 ——
  防止「本地包陈旧 → K线/指标/回测价格**静默回退 Supabase**」把免费档 egress 打爆
  （同型事故第 3 次：9/12 实测 596MB、9/17 再遇 ~600MB，记录见 app/pack_source.py:363-371）。
"""
import os
import sys

import uvicorn

# ★★★ 2026-12-02（本地实测事故，比 reload 假死更根本）：
#   **Windows 控制台默认 GBK**，而代码里有 7 处 `print` 带 `⇒ / → / ↑ / ↓`
#   （`Select-String 'print\(.*[⇒→↑↓]'` 可复现）。
#   GBK 编不了这些字符 ⇒ `UnicodeEncodeError`。
#   ⚠️ 如果发生在 **lifespan / startup 阶段**（`main.py` 的 MALLOC_ARENA_MAX 那行），
#      结果是 `Application startup failed. Exiting.` —— **后端根本起不来**，
#      而端口可能仍被**旧进程**占着 ⇒ 表现为「端口在听、所有接口超时」，
#      极易误判成"服务卡死/需要重启"，实际是**新进程压根没起来**。
#   ⇒ 进程内强制 UTF-8（`errors=replace` 兜底），一次性覆盖现在与将来的所有日志。
#   ⚠️ 只影响本启动脚本；线上 uvicorn 跑在 Linux（UTF-8），行为不变。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception as _e:          # 老 Python / 非 tty 场景：忽略，不因此拒绝启动
    print("[run] stdout reconfigure skipped: %s" % str(_e)[:60])

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))


def _preflight() -> None:
    """启动前校验数据包新鲜度；不满足则**拒绝启动**（fail-closed）。

    为什么需要：`.env` 里 DATA_SOURCE=local 时，一旦本地包陈旧，
    pack_source._is_stale() 为真 → get_klines() 返回 None（"宁缺毋旧"）→
    各调用方**静默回退**查 Supabase。而 K线/指标/backtest_prices 都是大表，
    免费档 egress 只有 167MB/天，本地开发一天能拉 600MB。
    run.py 的 reload=True 还会放大：每次改代码重启都重新触发一轮读取。

    ★ 刻意不做"近似判断"：直接调用 pack_source._is_stale()，与运行时**同一条**判据，
      否则会出现"自检通过、运行时仍回退"的假安全（曾经踩过：mtime<30h 判"新"
      而交易日历判"陈旧"，两个口径不一致）。
    """
    # .env 必须先于 import app.* 加载，否则读不到 DATA_SOURCE
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(BACKEND_DIR, ".env"))
    except Exception:
        pass

    src = (os.environ.get("DATA_SOURCE") or "db").strip().lower()
    if src not in ("local", "pack"):
        print(f"[preflight] DATA_SOURCE={src} → 直接读 Supabase，跳过数据包校验")
        return

    if BACKEND_DIR not in sys.path:
        sys.path.insert(0, BACKEND_DIR)
    try:
        from app.pack_source import (_is_stale, _latest_available_pack_day,
                                    _pack_date_raw)
    except Exception as e:
        print(f"[preflight] 无法加载 pack_source（{e}）→ 跳过校验")
        return

    if not _is_stale():
        print(f"[preflight] 数据包 OK：pack_date={_pack_date_raw()} "
              f"(DATA_SOURCE={src}) → 不会回退 Supabase")
        return

    print("\n" + "=" * 74)
    print("[preflight] ★ 拒绝启动：本地数据包陈旧")
    print(f"  本地包 pack_date = {_pack_date_raw() or '(缺失)'}")
    print(f"  此刻应可用       = {_latest_available_pack_day()}")
    print("  继续启动会让 K线/指标/回测价格 **静默回退 Supabase** ——")
    print("  免费档 egress 167MB/天，历史实测本地开发一天可拉 ~600MB。")
    print("\n  修复（走 GitHub Pages，零 Supabase 流量）：")
    print("    python scripts/dev_local.py           # 推荐：预检+必要时同步+启动")
    print("    python scripts/sync_local.py --force  # 只同步，之后再跑本脚本")
    print("=" * 74 + "\n")
    sys.exit(1)


def want_reload(argv=None, env=None) -> bool:
    """是否开启热重载。**默认 True**（保持历史行为）；以下任一方式关闭：

        python run.py --no-reload
        RELOAD=0 python run.py        # 或写进 backend/.env 的 RELOAD=0

    ★★ 2026-09-25 新增（egress 治理，用户实测反馈驱动）
      `reload=True` 是本项目 **egress 的头号放大器**（`EGRESS.md` §二）：
        改一次 `backend/**` 下的文件 → uvicorn 重启 → **所有进程内缓存失效**
        → 整份重读低频大表（实测 `mainflow_history` 整表 8.4MB/次、
        `stock_finance_zz` 近 10MB/次、`stock_industry` 全表 …）。
      而本地开发恰恰是"高改代码"环境：一次会话改十几次后端文件 = 十几次整份重读。
      ⇒ 需要连续改代码时关掉它（改完自己重启一次），比开着 reload 省得多。
      ⚠️ 前端文件（`frontend/**`）不受影响：改 Vue 只触发 vite HMR，不重启后端。

    ★★★ 2026-12-02 实测（Windows）：`--reload` 会让服务**假死** ——
      端口仍在 LISTENING，但父进程 CPU 仅 0.48s、**不 accept 新连接** ⇒
      所有接口超时（连 `/` 都 10s 无响应），前端表现为"页面所有数据都空"。
      **排查口径**：`netstat` 有 LISTENING ≠ 服务活着；
      要看父进程 CPU/内存（父进程 idle + worker 有内存 ⇒ 可能只是 worker 在跑，
      但父进程卡住同样不转发）。**本地起服务优先 `--no-reload`**。
    """
    argv = sys.argv if argv is None else argv
    env = os.environ if env is None else env
    if "--no-reload" in [str(a).strip() for a in argv]:
        return False
    return (str(env.get("RELOAD") or "")).strip() != "0"


if __name__ == "__main__":
    _preflight()
    # __name__ == "__main__" 表示该文件被直接运行（而不是被 import）
    _rl = want_reload()
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=_rl)
    # 注：uvicorn.run 在 reload=True 时是**父进程常驻**（实际服务在子进程），
    #     下面的提示只在进程退出后才会打印，属预期。
    if not _rl:
        print("[run] reload 已关闭（改代码不会重启，egress 友好）；"
              "需要热重载请去掉 --no-reload / 清掉 RELOAD=0")
