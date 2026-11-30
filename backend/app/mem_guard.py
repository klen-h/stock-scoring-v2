# -*- coding: utf-8 -*-
"""内存护栏 —— 接近上限时**主动跳过会新增全市场副本的操作**，避免 OOM 重启循环。

================================================================================
【为什么需要】（2026-10-28 用户报："今天早上内存爆满，服务器多次重启，即使回退旧
  版本一样触发重启，只好暂停服务一会再打开才正常"）
  · `memory_probe` 在 08:30-12:00 **一条记录都没有**（30 分钟一采、且 `periodic_loop`
    启动即采一条）⇒ 进程在那段时间反复被杀，连采样都写不进去；
  · "回退旧版本也一样" 印证**不是某次代码回归**，而是"启动/开盘后反复回灌"这类与环境
    同频的因素（行情全量刷新、快照整份恢复、前端并发拉取叠加）。
  · 这类场景最怕的是**恶性循环**：内存紧 → GC 变慢 → 下一轮刷新又构造新 dict（瞬时
    双份）→ 更紧 → 被 kill → 重启后重新恢复快照 → 再紧。
  ⇒ 本模块只做一件事：**压力大时让"重活"这一轮先别做**，把资源留给读路径，
    等内存回落再继续。这是降级，但比进程被杀（所有缓存清零、前端全红）好。

【纪律】
  1. 只"跳过 + 打日志"，**绝不主动 gc / 释放别人的缓存** —— 那会把热路径变冷路径，
     用户侧表现为"页面忽然很慢/数据消失"，比 OOM 更难解释。
  2. 阈值默认 70%（`MEM_SOFT_PCT` 可调）：留 30% 给一次请求的瞬时峰值。
  3. 读不到 RSS（本地非 Linux 且无 resource）⇒ 一律"不高压"（fail-open，不误伤）。
  4. 护栏必须**只影响"新增副本"的动作**（刷新/整份恢复），不能挡读接口。
================================================================================
"""
import os
import sys
from typing import Optional


def _cgroup_limit_mb() -> Optional[float]:
    """容器内存限额（cgroup v2 / v1）。宿主机上通常是 `max` ⇒ 返回 None。"""
    for p in ("/sys/fs/cgroup/memory.max",
              "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                v = (f.read() or "").strip()
            if not v or v == "max":
                continue
            mb = int(v) / 1024.0 / 1024.0
            # v1 在未设限额时会是一个天文数字（≈ 2^63）
            if 0 < mb < 1024 * 1024:
                return round(mb, 1)
        except Exception:
            continue
    return None


def _memtotal_mb() -> Optional[float]:
    """整机物理内存（`/proc/meminfo` MemTotal）。非 Linux 返回 None。"""
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024.0, 1)   # kB → MB
    except Exception:
        pass
    return None


def detect_limit_mb() -> float:
    """本进程的**内存上限（MB）** —— 自适应真实环境。

    ★★ 2026-11-30（用户："工作台的我的持仓又停在了 9:35"）：
      【病灶】原值硬编码 **500MB**（Render 500MB 实例的口径），而服务器已换成 2C2G：
        进程 RSS 到 350MB（占 2GB 仅 17%）就被 `guard()` 判成「70% 高压」
        ⇒ 每一轮 `refresh_all_stocks` 都被 `skip_mem` 跳过
        ⇒ `_cache["stocks"]` 冻结在最后一次成功（11-30 09:35 / 11-27 09:37 同一形态，
          两次都表现为"行情停在某个盘中时刻、一整天不动"）。
      【为什么不能简单调大常量】那会在真正 500MB 的容器里放行 OOM。

    【判定顺序】
      1. `MEM_LIMIT_MB` 环境变量 —— 显式覆盖优先（Render/任意容器仍可钉死）
      2. cgroup 限额 —— 容器里最准（能真实回答"平台会不会杀我"）
      3. `/proc/meminfo` MemTotal × 0.7 —— 宿主机部署；留 30% 给 nginx/mysql/系统
      4. 兜底 500 —— 非 Linux 或全读不到（fail-safe 回到原行为）
    """
    env = (os.environ.get("MEM_LIMIT_MB") or "").strip()
    if env:
        try:
            v = float(env)
            if v > 0:
                return v
        except ValueError:
            pass
    cg = _cgroup_limit_mb()
    if cg and cg > 0:
        return cg
    tot = _memtotal_mb()
    if tot and tot > 0:
        return round(tot * 0.7, 1)
    return 500.0


# ★ 2026-11-30：改为自适应（见 `detect_limit_mb` 注释），不再是硬编码 500
_LIMIT_MB = detect_limit_mb()
# 软阈值：超过就跳重活（低于告警线 80%，留出反应余量）
_SOFT_PCT = float(os.environ.get("MEM_SOFT_PCT") or 70)


def rss_mb() -> Optional[float]:
    """当前进程 RSS（MB）。优先 `/proc/self/status`（Render = Linux，最准）。"""
    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)      # kB → MB
    except Exception:
        pass
    try:
        import resource
        v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        div = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
        return round(v / div, 1)
    except Exception:
        return None


def used_pct() -> Optional[float]:
    """RSS 占实例上限的百分比；读不到返回 None。"""
    r = rss_mb()
    if r is None or _LIMIT_MB <= 0:
        return None
    return round(r / _LIMIT_MB * 100, 1)


def over_soft() -> bool:
    """是否已达软阈值（默认 70%）。读不到 RSS ⇒ False（fail-open）。"""
    p = used_pct()
    return bool(p is not None and p >= _SOFT_PCT)


def guard(tag: str, pct: float = None) -> bool:
    """重活入口的统一检查：高压则打一行 WARN 并返回 True（调用方据此跳过）。

    `tag` 只用于日志定位（ASCII，铁律⑥）。
    """
    p = used_pct()
    if p is None or p < (pct if pct is not None else _SOFT_PCT):
        return False
    print(f"[mem_guard] SKIP {tag}: rss={rss_mb()}MB / {_LIMIT_MB:.0f}MB "
          f"({p}% >= {pct if pct is not None else _SOFT_PCT}%) "
          f"--> defer heavy work to avoid OOM restart loop")
    return True
