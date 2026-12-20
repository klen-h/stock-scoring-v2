# -*- coding: utf-8 -*-
"""月度复核脚本必须在**没有 `backend/.env` 的环境**里也能跑（GitHub Actions runner 就是这种环境）。

★★ 2026-12-20（台账对账时从生产库 `backtest_reports.verify_monthly_2026-11` 挖出）：
  18 个预登记脚本里 **4 个恒为「⚠️ 运行异常」** —— `score_edge_check`（A1/A2）、
  `shadow_rank_edge_check`（A3）、`regime_edge_check`、`pattern_launch_edge_check`（C5 缩量启动形态）。
  报错全是 `FileNotFoundError: /home/runner/work/.../backend/.env`：脚本自己**无条件** `open(".env")`，
  而 Actions 的环境变量由 workflow 注入、根本没有这个文件 ⇒ A1/A2/A3/C5 "到点自动出结论"
  在线上从未成立（A1 的结论是 10-25 本地补跑出来的）。本地有 `.env` 所以从未暴露。

这里锁住两件事：
  ① `edge_verify.SCRIPTS` 里**全部**注册脚本，在"`.env` 不存在"的子进程里 `--help` 必须正常退出
     —— 真实模拟：`open` / `os.path.exists` / `Path.exists` 对 `.env` 路径一律当作不存在；
  ② 读 `.env` 的注册脚本名单是快照 —— 新增一个读 `.env` 的脚本 ⇒ 测试失败，提醒确认它有守卫。
"""
import os
import re
import subprocess
import sys

from app import edge_verify as ev

ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "..")
SCRIPTS = os.path.join(ROOT, "scripts")

# 源码里出现 `".env"` 的已注册脚本（2026-12-20 快照；前四个是本次修的无条件 open，其余原本有守卫）
KNOWN_ENV_READERS = {
    "pattern_launch_edge_check", "regime_edge_check", "score_edge_check",
    "shadow_rank_edge_check",
    "flow_consec_edge_check", "gate_ready_backtest", "intraday_midday_reversal_check",
    "lhb_edge_check", "reversal_composite_edge_check", "sector_linkage_edge_check",
    "sector_momentum_edge_check",
}

# 子进程包装：把 `.env` 伪装成不存在，然后逐个 `--help` 跑脚本（只走模块级代码 + argparse）
WRAPPER = r'''
import builtins, os, pathlib, runpy, sys
_real_open, _real_exists, _real_pexists = builtins.open, os.path.exists, pathlib.Path.exists
def _is_env(p):
    return str(p).replace("\\", "/").endswith("/.env")
def _open(file, *a, **k):
    if _is_env(file):
        raise FileNotFoundError(2, "No such file or directory", str(file))
    return _real_open(file, *a, **k)
builtins.open, os.path.exists = _open, (lambda p: False if _is_env(p) else _real_exists(p))
pathlib.Path.exists = (lambda self: False if _is_env(self) else _real_pexists(self))
for _s in sys.argv[1:]:
    sys.argv = [_s, "--help"]
    print("RUN", os.path.basename(_s), flush=True)
    try:
        runpy.run_path(_s, run_name="__main__")
    except SystemExit as _e:
        if _e.code not in (0, None):
            raise
    print("DONE", os.path.basename(_s), flush=True)
'''


def _registered():
    return [(m[0], os.path.join(SCRIPTS, m[0] + ".py")) for m in ev.SCRIPTS]


def _env_readers():
    return {n for n, p in _registered()
            if re.search(r"""["']\.env["']""", open(p, encoding="utf-8").read())}


def test_registered_env_readers_snapshot():
    assert _env_readers() == KNOWN_ENV_READERS, (
        "注册脚本里读 .env 的名单变了：%s —— 新增者必须有 `.env` 存在才读的守卫"
        "（Actions runner 上没有这个文件，2026-11-30 月度复核 4 个脚本因此全废）"
        % sorted(_env_readers() ^ KNOWN_ENV_READERS))


def test_all_registered_scripts_start_without_env_file():
    """18 个注册脚本在无 `.env` 环境下 `--help` 全部正常退出（一个子进程串行跑，app 只导入一次）。"""
    assert not os.environ.get("DATABASE_URL", "").startswith("postgresql"), "子进程不得连生产库"
    names = [n for n, _p in _registered()]
    assert len(names) >= 18
    p = subprocess.run(
        [sys.executable, "-c", WRAPPER] + [path for _n, path in _registered()],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
        env={**os.environ, "DATABASE_URL": "sqlite:///./data/test_gate.db", "PYTHONIOENCODING": "utf-8"})
    assert p.returncode == 0, (p.stderr or "")[-600:]
    done = sorted(ln.split()[1][:-3] for ln in p.stdout.splitlines() if ln.startswith("DONE "))
    assert done == sorted(names), p.stdout[-600:]
