"""
================================================================================
【文件作用】LLM 客户端 + 提示词 + 诊断/复盘（移植自 prompt.js / fetch-flash.js / review.js）
================================================================================

两条 LLM 流：
  1. 诊断流（快讯触发，JSON 模式）：油金相关性 2×2 / D状态 D1-D2 / 情景推演 /
     d_state_compliance 自报 + 代码层审查剥离
  2. 复盘流（盘前/午间/盘后，Markdown）：三段技能 + 趋势上下文 +
     【结构化信号输出】（修复原项目用正则从 Markdown 抓数字的缺陷）

相对原项目的增强（闭环意义所在）：LLM 输入额外注入 v2 已有的
  市场温度 / 宏观规则方向分 / 板块资金流 Top5 —— 原项目看不到这些内部状态。

环境变量：LLM_API_KEY / LLM_BASE_URL(默认 SiliconFlow) / LLM_MODEL
无 API_KEY 时：所有函数返回"未配置"占位结果，模块整体降级，不崩。

★ 2026-09-17 起正式链路 = **SenseNova 日日新（deepseek-v4-flash）**：
  主力站 SiliconFlow / DeepSeek-R1 余额耗尽 → 配 `LLM_FREE_SHADOW=0` 让免费站
  （槽位名保留 "free"，实际是链首）进正式链，主力站三变量留作链尾兜底。
  ⚠️ 两个槽位的 semantics 不同（见 _providers）：
     free 槽 → "reasoning": True  → 注入 reasoning_effort（按 tier fast→none/slow→low）
     main 槽 → "reasoning": False → **不注入**
  所以**推理模型必须放 free 槽**；塞进 main 槽会丢掉思考控制（走模型默认 medium，
  更慢更费 token）。这是"换 LLM"时最容易踩的一点。
================================================================================
"""

import os
import re
import json
import time
import hashlib
import threading
from datetime import datetime, timedelta

import requests

from app.flash import rules, store
from app.database import db

LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.siliconflow.cn/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "")

# 可选：费用估算（元/百万 token）。不配则 status 只显示 token 数不算钱。
LLM_PRICE_IN = float(os.environ.get("LLM_PRICE_IN", "0") or 0)    # 输入价
LLM_PRICE_OUT = float(os.environ.get("LLM_PRICE_OUT", "0") or 0)  # 输出价

# 每日熔断：当日 LLM 调用达到上限后自动停用（事件流照常记录），次日自动恢复。
# 防事件风暴日（簇不停升爆重推）导致账单失控。默认 50 次/天，足够覆盖极端行情。
LLM_DAILY_MAX_CALLS = int(os.environ.get("LLM_DAILY_MAX_CALLS", "50") or 50)

# ★ 输出上限（2026-09-11 空响应事故）：推理模型（DeepSeek-R1 等）的思考过程
#   与最终答案共用 max_tokens——思考啰嗦一点就把额度吃光，content 返回空串
#   （调用方看到「LLM 调用失败（空响应）」）。这里可配，且空响应/截断时自动翻倍重试。
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "8192") or 8192)
LLM_MAX_TOKENS_CAP = int(os.environ.get("LLM_MAX_TOKENS_CAP", "32768") or 32768)
# 兜底模型（可选）：主模型连续空响应时切换（如推理模型 → 非推理模型，或换厂商）。
LLM_FALLBACK_MODEL = (os.environ.get("LLM_MODEL_FALLBACK") or "").strip()

# ── Provider 链（2026-09-13）────────────────────────────────────────────────
# 解析顺序：① 免费站 LLM_FREE_*（如 SenseNova 日日新，OpenAI 兼容；未配置则跳过）
# → ② 主力站 LLM_BASE_URL/LLM_MODEL（站内重试 + LLM_MODEL_FALLBACK 切换）。
# 任一站连续失败 2 次熔断 30min（与 wechat.notify 同模式），全部失败返回空串。
# 任务分级：tier="fast"（盘前简报等时间敏感 → 短超时）/ "slow"（默认，长超时）。
# 不配置 LLM_FREE_* 时行为与旧版完全一致（env 门控）。
LLM_FREE_BASE_URL = (os.environ.get("LLM_FREE_BASE_URL") or "").strip()
LLM_FREE_API_KEY = (os.environ.get("LLM_FREE_API_KEY") or "").strip()

# ── 免费站模型：★★ 2026-10-29 起**默认值写死在代码里**（用户：只改 Render 的 KEY，别再动 MODEL）──
# 【为什么要写死而不是留在部署环境里】
#   免费中转的配额是**按模型**算的，而且**每天都在变**（实测）：
#     10-28 → deepseek-flash 200 / glm-5.2 429
#     10-29 → glm-5.2 200 / deepseek-flash 429
#   把"当前可用"填进 Render env ⇒ 一周内必然过期；更糟的是过期时的报错
#   （429 `insufficient_quota`）和"额度用完"长得一模一样，会把人引去充钱/换 key。
#   写进代码后，改一次 push 即生效（Render 自动重新部署），不必登各平台改 env。
# 【env 仍然优先】部署方显式配置的尊重 —— 但见 `_free_models()`：已知不可用的模型会被沉底，
#   所以 Render 上残留的旧值不会把链路卡死。
# ★★ 2026-11-07：SenseNova 公告 `glm-5.2` 于 **2026-11-18 下线**（下线后路由失效、
#   模型请求无法响应），官方要求改用 11-04 已上线的 `glm-5.3`。
#   提前切而不是等 11-18：现在就能在真实链路上验证 5.3 在此站的配额/可用性，
#   真有问题还有 11 天缓冲；拖到当天才发现就是"LLM 全挂"且无回滚时间。
#   ⚠️ 同时把 `glm-5.2` 列入 `_MODEL_KNOWN_DEAD`，专门兜住 Render / env 残留旧值
#      （`LLM_FREE_MODEL` 是 **env 优先**，只改这里不够，见下方注释）。
# ★★ 2026-11-07（实测后修正）：**glm-5.3 不能当默认**。
#   5.3 是推理模型：实测 10232 字提示词下 `reasoning` 吃掉 **15603 token**、
#   `content` 只有 1 个字符（`finish_reason=length`），且 `enable_thinking:false`
#   与 `reasoning_effort:low` **对它都无效**。空响应重试与 max_tokens 翻倍
#   （8192→16384→32768）也救不回来 —— 是**确定性产出空正文**，不是限流。
#   `sensenova-6.8-flash` 同病（content=0）。
#   ⇒ 默认改为 `sensenova-6.8-flash-lite`：关 thinking 后能正常出完整 JSON
#      （xiaopage 实测 24 字段、含 market）。代价是**间歇性空响应**
#      （3 次里 1~2 次返回 0 字），靠 `_call_provider` 的重试兜住。
#   ⚠️ glm-5.3 / 6.8-flash 已列入下方 `_MODEL_KNOWN_DEAD`，防止 env 残留顶到链首。
_FREE_MODEL_DEFAULT = "sensenova-6.8-flash-lite"
_FREE_MODEL_FALLBACK_DEFAULT = "deepseek-flash"

LLM_FREE_MODEL = ((os.environ.get("LLM_FREE_MODEL") or "").strip()
                  or _FREE_MODEL_DEFAULT)
LLM_FREE_MODEL_FALLBACK = ((os.environ.get("LLM_FREE_MODEL_FALLBACK") or "").strip()
                           or _FREE_MODEL_FALLBACK_DEFAULT)

# ── 免费站模型**内置候选**（★ 2026-10-28，用户："你直接写死代码里可以吗"）──────
# 【为什么必须写进代码】免费站的配额是**按模型**算的，不是按账号：
#   2026-10-28 实测（同一把 Key、同一分钟）——
#     deepseek-v4-flash          → 429 insufficient_quota（配额耗尽）
#     glm-5.2 / kimi-k3          → 429 限流
#     deepseek-flash             → **200 可用**
#     sensenova-6.8-flash-lite   → **200 可用**
#     sensenova-u1.5-lite        → 404 模型不存在
#     deepseek-v4.1-flash        → 403 当前 token plan 无权
#   而当时 `models` 只有 `[LLM_FREE_MODEL]` 一个（`LLM_FREE_MODEL_FALLBACK` 空）⇒
#   `_call_provider` 的"第 2 次起切兜底模型"**无处可切** ⇒ 配额一耗尽就整条链失败，
#   而且**不会自愈**（Render 上的 env 不会自己变）。这就是用户看到的"LLM 突然不可用"。
# 【做法】把候选追加到链尾：env 显式配置的仍排第一（尊重部署方选择），
#   内置只作**后备**。`_call_provider` 遇 429 会 `continue` → 下一 attempt 自然切下一个模型。
#   ⇒ 即使 Render 上的 env 还写着已耗尽的 `deepseek-v4-flash`，也能自动落到可用的模型。
# ⚠️ 代价：配额耗尽期间，每次调用会先撞一次 429（退避 ~4s）再切模型。
#   想零延迟就把 `LLM_FREE_MODEL` 直接改成 `deepseek-flash`。
# ★ 2026-10-29：把 `glm-5.2` 提到首位、`deepseek-v4-flash` 移出（当天实测 429）。
#   保留 `deepseek-flash` 在链尾 —— 它在 10-28 可用、今天 429，属"时好时坏"，
#   沉到后面由 `_MODEL_QUOTA_COOL` 动态处理，比直接删掉更稳（配额恢复后能自动用上）。
# ★★ 2026-11-07：首位 glm-5.2 → **glm-5.3**（官方 11-18 下线 5.2）。
#   上面 10-28 / 10-29 的实测记录是**历史事实**，保留不改。
# ★ 2026-11-07：首位 glm-5.3 → lite（5.3 推理吃光输出，见 `_FREE_MODEL_DEFAULT` 注释）。
_FREE_MODEL_BUILTIN = ["sensenova-6.8-flash-lite", "deepseek-flash"]

# ── 确定性不可用的模型：**即便 env 里配了也排到链尾** ──────────────────────
#   为什么需要：用户只改了 Render 的 `LLM_FREE_API_KEY`，`LLM_FREE_MODEL` 很可能
#   还残留着 `deepseek-v4-flash` ⇒ env 优先会让它排第一 ⇒ 每次冷启动都先撞 429/403，
#   看起来就像"新 key 也没额度"。这类**结构性**不可用（403 无权 / 404 下线）不该靠
#   `_MODEL_QUOTA_COOL`（那只处理"临时限流"，且冷却只在内存、重启即失效）。
#   ⚠️ 只放"当前确定不可用"的，别把时好时坏的放进来（那个交给冷却机制）。
# ★ 2026-11-07 追加 `glm-5.2`：官方公告 11-18 下线（路由失效 / 请求无响应），
#   属**结构性不可用**，不是限流。列进来的目的不是"现在就用不了"，而是兜住
#   **env 残留**：`LLM_FREE_MODEL` 是 env 优先，Render 控制台 / 部署环境只要还
#   写着 glm-5.2，它就会排链首；`_free_models()` 遇到 dead 会**替换成代码默认值**
#   (`_FREE_MODEL_DEFAULT`) ⇒ 自动落到 glm-5.3，不必登各平台改 env。
#   ⚠️ 与 `_FREE_MODEL_BUILTIN` 配合：那边已换成 5.3，两边都不要留 5.2。
#   ⚠️ 边界：`_shadow_run()` 直接用 `(LLM_FREE_MODEL, LLM_FREE_MODEL_FALLBACK)`，
#      不经过 `_free_models()` ⇒ 影子模式**不吃这条护栏**。当前 `LLM_FREE_SHADOW=0`
#      （影子未启用）故无影响；将来开影子前，记得把那里也改成 `_free_models()`。
# ★ 2026-11-07 追加 `glm-5.3` / `sensenova-6.8-flash`：
#   **不是下线，也不是限流** —— 是推理模型在此站会「吃光 max_tokens 却写不出正文」。
#   实测（10232 字提示词）：glm-5.3 → reasoning 15603 token / content 1 字符；
#   6.8-flash → content 0。`enable_thinking:false`、`reasoning_effort:low` 均无效。
#   放进本名单的意义：**env 残留这两个 ID 时会被替换成 lite**，不必登平台改配置。
#   ⚠️ 将来的模型若确能正常输出，记得从这里移除（本名单是"结构性不可用"）。
_MODEL_KNOWN_DEAD = ("deepseek-v4-flash", "deepseek-v4.1-flash",
                     "glm-5.2", "glm-5.3", "sensenova-6.8-flash")

# 配额耗尽的模型（model → 冷却截止时间戳）。★ 为什么需要：
#   429 其实是两种完全不同的故障，必须区别对待 ——
#     · `tpm/rpm` 瞬时限流 → 等几秒就恢复，退避重试是对的；
#     · `insufficient_quota` 配额耗尽 → **等几秒没用**，只会让每次调用白等 4s；
#   首次撞上后把该模型排到链尾并冷却 1 小时，后续调用直接就着可用模型跑。
_MODEL_QUOTA_COOL: dict = {}
_QUOTA_COOL_SEC = 3600


def _free_models() -> list:
    """免费站模型序列：env 显式配置优先，内置候选兜底（去重保序）。

    ★ 2026-10-28：**配额耗尽的模型自动沉底**（冷却 1 小时）——
      否则每次调用都要先撞一次 429 再切模型（实测一次调用因此多花 ~8s）。
    """
    # ★ 2026-10-29：env 里若残留**已知不可用**的模型，直接**替换**成代码默认值，
    #   而不是"沉底"—— 沉底会让备选模型顶到首位（首选从 glm-5.3 变成 lite 模型），
    #   与"首选 glm-5.3、备选 lite"的意图不符。
    #   ★ 2026-11-07 起这条规则同时覆盖已公告下线的 glm-5.2（见 _MODEL_KNOWN_DEAD）。
    #   触发场景（真实存在的）：用户只改了 Render 的 `LLM_FREE_API_KEY`，
    #   `LLM_FREE_MODEL` 仍是旧的 `deepseek-v4-flash`。
    primary = LLM_FREE_MODEL if LLM_FREE_MODEL not in _MODEL_KNOWN_DEAD else _FREE_MODEL_DEFAULT
    fallback = (LLM_FREE_MODEL_FALLBACK
                if LLM_FREE_MODEL_FALLBACK not in _MODEL_KNOWN_DEAD
                else _FREE_MODEL_FALLBACK_DEFAULT)

    seq = []
    for m in (primary, fallback, *_FREE_MODEL_BUILTIN):
        m = (m or "").strip()
        if m and m not in seq:
            seq.append(m)

    # ① 结构性不可用（403 无权 / 404 下线）⇒ 沉底。
    #   ★ 2026-10-29：这一步是为了让**不改部署环境**也能生效 ——
    #   Render 上 `LLM_FREE_MODEL` 很可能还是 `deepseek-v4-flash`，
    #   env 优先会让它排第一；沉底后真正可用的 `glm-5.3` 才会被先用上。
    dead = [m for m in seq if m in _MODEL_KNOWN_DEAD]
    if dead:
        seq = [m for m in seq if m not in dead] + dead

    # ② 临时限流（429）⇒ 再沉底（冷却 1 小时，内存态，重启失效）
    now = time.time()
    hot = [m for m in seq if _MODEL_QUOTA_COOL.get(m, 0) > now]
    if not hot:
        return seq
    return [m for m in seq if m not in hot] + hot
# 免费站思考模式（deepseek-v4-flash 默认 medium 思考，渲染任务需显式压低）：
# 空 = 按 tier 自动（fast→none / slow→low）；显式设置则恒用该值（none/low/medium/high）。
LLM_FREE_REASONING = (os.environ.get("LLM_FREE_REASONING_EFFORT") or "").strip().lower()
# ★ 2026-09-17（DeepSeek-R1「LLM 一直失败」事故）：
#   改前这里是硬编码 `timeout=600`，所有调用一律 600s。9-14 Provider 链把它拆成
#   fast/slow 两档，fast=90s —— 而 fast 档的唯一使用者是盘前简报，其前提是
#   「跑免费站快模型、主力站只兜底」。**主力站=推理模型（deepseek-ai/DeepSeek-R1）
#   时这个前提不成立**：R1 思考常需分钟级，90s 必然 ReadTimeout → 站内 3 次重试
#   全超时 → 主力站连续失败 2 次 → 熔断 30min → 连 600s 的盘后日报/周报都被
#   跳过 = 用户看到的「一直失败」。
#   修复见 call_llm 的链首判定；此处默认从 90 放宽到 300 兜底。
#   **显式设置本 env 会强制生效**（覆盖链首判定，想要"短超时宁可失败"就设它）。
LLM_TIMEOUT_FAST = int(os.environ.get("LLM_TIMEOUT_FAST", "300") or 300)
LLM_TIMEOUT_SLOW = int(os.environ.get("LLM_TIMEOUT_SLOW", "600") or 600)
# 是否被显式配置（render.yaml / .env / Actions）→ 显式即尊重，不做链首降级
LLM_TIMEOUT_FAST_EXPLICIT = bool((os.environ.get("LLM_TIMEOUT_FAST") or "").strip())
# ★ 影子模式（2026-09-13）：LLM_FREE_SHADOW=1 时，正式推送仍 100% 走主力站（旧推送
#   不变），免费站用同一 prompt 在后台线程跑一遍只记录不投喂——新旧模型质量/延迟/
#   稳定性对比期用。对比满意后设 0（或删掉），免费站自动升为链首。
LLM_FREE_SHADOW = os.environ.get("LLM_FREE_SHADOW", "") == "1"

# 最近一次调用失败原因（诊断用：/api/system/llm-usage 会带出来）
_last_error = ""


def last_llm_error() -> str:
    return _last_error

_session = requests.Session()
# ★ 2026-09-13：Authorization 改为每次请求按 provider 注入（原 import 期绑定
#   主力站 key，多 provider 链下免费站会带错鉴权）
_session.headers.update({"Content-Type": "application/json"})


def llm_configured() -> bool:
    """任一 provider 配置完整即可用（免费站或主力站）。"""
    return bool((LLM_API_KEY and LLM_MODEL)
                or (LLM_FREE_BASE_URL and LLM_FREE_API_KEY and _free_models()))


def _today_calls() -> int:
    """今日已成功调用的次数（★ DB 为准，DB 不可用时回退旧文件）。"""
    day = _iso_day()
    try:
        _ensure_usage_table()
        _import_file_once()
        row = db.fetch_one("SELECT calls FROM llm_usage_daily WHERE day = %s", (day,))
        return int((row or {}).get("calls") or 0)
    except Exception as e:
        print(f"[llm] 用量读库失败（回退文件）: {e}")
        return int((_file_daily().get(day) or {}).get("calls") or 0)


def llm_blocked_reason():
    """
    LLM 当前是否被熔断。返回 None（可用）或阻断原因文案。
    熔断条件：未配置 / 今日调用达到 LLM_DAILY_MAX_CALLS。
    """
    if not llm_configured():
        return "未配置 LLM_API_KEY / LLM_MODEL"
    if _today_calls() >= LLM_DAILY_MAX_CALLS:
        return (f"今日 LLM 调用已达上限（{LLM_DAILY_MAX_CALLS}次），"
                f"事件流照常记录但暂停分析，明日自动恢复")
    return None


# ================================================================
#  LLM 用量统计（★ 2026-09-12 起以 DB 为准，data/llm_usage.json 降级为兜底副本）
# ================================================================
# 为什么迁库：这份用量是"日熔断"（LLM_DAILY_MAX_CALLS）的计数来源，也是唯一的
# 成本保护；而它原先是文件存储 → Render 每次部署清零 = 当日计数归零、30 天历史
# 不可恢复（文件型数据里唯一"不可自愈"的一项）。迁库后部署不再影响它。
# 失败模式与旧版一致或更好：DB 写失败 → 退回文件（绝不丢账）；DB 读失败 → 读文件。
_usage_lock = threading.Lock()
_USAGE_PATH = os.path.join(store.DATA_DIR, "llm_usage.json")
_USAGE_KEEP_DAYS = 30
_USAGE_TABLE_READY = False
_USAGE_IMPORTED = False


def _iso_day(dt=None) -> str:
    """北京时间 ISO 日期（YYYY-MM-DD，可正确排序/比较——旧文件用的 "YYYY/M/D"
    格式做字典序比较是错的，顺带修掉）。"""
    if dt is None:
        return rules.beijing_now().strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%d")


def _ensure_usage_table():
    global _USAGE_TABLE_READY
    if _USAGE_TABLE_READY:
        return
    db.execute("""
        CREATE TABLE IF NOT EXISTS llm_usage_daily (
            day TEXT PRIMARY KEY,
            calls INTEGER NOT NULL DEFAULT 0,
            prompt_tokens BIGINT NOT NULL DEFAULT 0,
            completion_tokens BIGINT NOT NULL DEFAULT 0,
            updated_at TEXT
        )
    """)
    # ★ 2026-09-13：分站用量明细（免费额度对账）
    db.execute("""
        CREATE TABLE IF NOT EXISTS llm_usage_by_provider (
            day TEXT NOT NULL,
            provider TEXT NOT NULL,
            calls INTEGER NOT NULL DEFAULT 0,
            prompt_tokens BIGINT NOT NULL DEFAULT 0,
            completion_tokens BIGINT NOT NULL DEFAULT 0,
            updated_at TEXT,
            PRIMARY KEY (day, provider)
        )
    """)
    _USAGE_TABLE_READY = True


def _file_daily() -> dict:
    """兜底：读旧用量文件（key 为 "YYYY/M/D"），统一转成 ISO key。"""
    daily = (store._load(_USAGE_PATH, {"daily": {}}) or {}).get("daily", {}) or {}
    out = {}
    for k, v in daily.items():
        try:
            y, m, d = str(k).split("/")
            out[f"{int(y):04d}-{int(m):02d}-{int(d):02d}"] = v
        except ValueError:
            continue
    return out


def _import_file_once() -> None:
    """表为空/缺天时把历史文件补齐进 DB（每进程只做一次；DO NOTHING 不会覆盖库里的值）。"""
    global _USAGE_IMPORTED
    if _USAGE_IMPORTED:
        return
    _USAGE_IMPORTED = True
    daily = _file_daily()
    if not daily:
        return
    try:
        for day, v in daily.items():
            db.execute("""
                INSERT INTO llm_usage_daily
                (day, calls, prompt_tokens, completion_tokens, updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (day) DO NOTHING
            """, (day, int(v.get("calls") or 0), int(v.get("prompt_tokens") or 0),
                  int(v.get("completion_tokens") or 0), datetime.now().isoformat()))
        print(f"[llm] 用量历史已从文件导入 DB: {len(daily)} 天")
    except Exception as e:
        print(f"[llm] 用量历史导入失败（继续用文件兜底）: {e}")


def _record_usage(usage: dict, provider: str = "main",
                  toward_budget: bool = True) -> None:
    """记录一次调用的 token 用量（DB 为准；DB 失败退回文件，绝不丢账；保留 30 天）。
    ★ 2026-09-13：另记 per-provider 明细（llm_usage_by_provider）——免费额度对账用。
    ★ toward_budget=False（影子调用）：token 照记，但不计入 llm_usage_daily.calls
      （日熔断预算只统计正式调用——否则影子期预算双倍消耗，风暴日会误熔断主链）。"""
    day = _iso_day()
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    calls_val = 1 if toward_budget else 0
    now = datetime.now().isoformat()
    with _usage_lock:
        try:
            _ensure_usage_table()
            _import_file_once()
            if db._use_postgres:
                db.execute(
                    "INSERT INTO llm_usage_daily (day, calls, prompt_tokens, "
                    "completion_tokens, updated_at) VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (day) DO UPDATE SET "
                    "calls = llm_usage_daily.calls + EXCLUDED.calls, "
                    "prompt_tokens = llm_usage_daily.prompt_tokens "
                    "+ EXCLUDED.prompt_tokens, "
                    "completion_tokens = llm_usage_daily.completion_tokens "
                    "+ EXCLUDED.completion_tokens, "
                    "updated_at = EXCLUDED.updated_at", (day, calls_val, pt, ct, now))
                db.execute(
                    "INSERT INTO llm_usage_by_provider (day, provider, calls, "
                    "prompt_tokens, completion_tokens, updated_at) "
                    "VALUES (%s, %s, 1, %s, %s, %s) "
                    "ON CONFLICT (day, provider) DO UPDATE SET "
                    "calls = llm_usage_by_provider.calls + 1, "
                    "prompt_tokens = llm_usage_by_provider.prompt_tokens "
                    "+ EXCLUDED.prompt_tokens, "
                    "completion_tokens = llm_usage_by_provider.completion_tokens "
                    "+ EXCLUDED.completion_tokens, "
                    "updated_at = EXCLUDED.updated_at", (day, provider, pt, ct, now))
            else:
                db.execute(
                    "INSERT INTO llm_usage_daily (day, calls, prompt_tokens, "
                    "completion_tokens, updated_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(day) DO UPDATE SET calls = calls + excluded.calls, "
                    "prompt_tokens = prompt_tokens + excluded.prompt_tokens, "
                    "completion_tokens = completion_tokens "
                    "+ excluded.completion_tokens, updated_at = excluded.updated_at",
                    (day, calls_val, pt, ct, now))
                db.execute(
                    "INSERT INTO llm_usage_by_provider (day, provider, calls, "
                    "prompt_tokens, completion_tokens, updated_at) "
                    "VALUES (?, ?, 1, ?, ?, ?) "
                    "ON CONFLICT(day, provider) DO UPDATE SET calls = calls + 1, "
                    "prompt_tokens = prompt_tokens + excluded.prompt_tokens, "
                    "completion_tokens = completion_tokens "
                    "+ excluded.completion_tokens, updated_at = excluded.updated_at",
                    (day, provider, pt, ct, now))
            # 只保留最近 30 天（ISO key 的字典序 = 时间序）
            cutoff = _iso_day(rules.beijing_now() - timedelta(days=_USAGE_KEEP_DAYS))
            db.execute("DELETE FROM llm_usage_daily WHERE day < %s", (cutoff,))
            db.execute("DELETE FROM llm_usage_by_provider WHERE day < %s", (cutoff,))
            return
        except Exception as e:
            print(f"[llm] 用量写库失败，退回文件: {e}")

        # ── 文件兜底（旧格式，保持与旧版一致）──
        legacy = store._bj_date()
        data = store._load(_USAGE_PATH, {"daily": {}})
        d = data["daily"].setdefault(legacy, {"calls": 0, "prompt_tokens": 0,
                                              "completion_tokens": 0})
        d["calls"] += 1
        d["prompt_tokens"] += pt
        d["completion_tokens"] += ct
        if len(data["daily"]) > _USAGE_KEEP_DAYS:
            data["daily"] = dict(sorted(data["daily"].items())[-_USAGE_KEEP_DAYS:])
        store._save(_USAGE_PATH, data)


def get_llm_usage() -> dict:
    """用量概览：今日 + 最近 7 天（DB 为准，失败回退文件）。配置单价则附费用估算。"""
    day = _iso_day()
    daily = {}
    try:
        _ensure_usage_table()
        _import_file_once()
        rows = db.fetch("SELECT day, calls, prompt_tokens, completion_tokens "
                        "FROM llm_usage_daily ORDER BY day DESC LIMIT 7")
        daily = {r["day"]: {"calls": int(r.get("calls") or 0),
                            "prompt_tokens": int(r.get("prompt_tokens") or 0),
                            "completion_tokens": int(r.get("completion_tokens") or 0)}
                 for r in (rows or [])}
    except Exception as e:
        print(f"[llm] 用量读库失败（回退文件）: {e}")
    if not daily:
        daily = dict(sorted(_file_daily().items())[-7:])

    def _cost(u):
        if not (LLM_PRICE_IN or LLM_PRICE_OUT):
            return None
        return round((u.get("prompt_tokens", 0) / 1e6 * LLM_PRICE_IN
                      + u.get("completion_tokens", 0) / 1e6 * LLM_PRICE_OUT), 3)

    recent = dict(sorted(daily.items())[-7:])
    today_usage = daily.get(day, {"calls": 0, "prompt_tokens": 0,
                                  "completion_tokens": 0})
    return {"today": today_usage,
            "daily_limit": LLM_DAILY_MAX_CALLS,
            "remaining_today": max(0, LLM_DAILY_MAX_CALLS - today_usage.get("calls", 0)),
            "blocked_reason": llm_blocked_reason(),
            "model": LLM_MODEL,
            "fallback_model": LLM_FALLBACK_MODEL or None,
            # ★ 2026-09-13：provider 链状态（排障/对账可见性）
            "provider_chain": [f"{p['name']}:{p['models'][0]}" for p in _providers()],
            "free_model": LLM_FREE_MODEL or None,
            "circuit_open": any(st["fails"] >= 2 and time.time() < st["until"]
                                for st in _provider_circuit.values()),
            "shadow": _shadow_stats_24h(),
            "max_tokens": LLM_MAX_TOKENS,
            # ★ 最近一次失败原因（含空响应时的 finish_reason / 思考字数），排障用
            "last_error": last_llm_error() or None,
            "recent_days": recent,
            "estimated_cost_yuan": {d: _cost(u) for d, u in recent.items()},
            "prices_configured": bool(LLM_PRICE_IN or LLM_PRICE_OUT)}


# ================================================================
#  一、LLM 调用封装
# ================================================================

def _providers() -> list:
    """按优先级返回 provider 列表。
    ★ 影子模式（LLM_FREE_SHADOW=1）下免费站不进正式链（旧推送不变），仅后台影子调用。"""
    ps = []
    _fm = _free_models()      # ★ 2026-10-28：env 配置 + 内置候选（见 `_FREE_MODEL_BUILTIN`）
    if LLM_FREE_BASE_URL and LLM_FREE_API_KEY and _fm and not LLM_FREE_SHADOW:
        ps.append({"name": "free", "base_url": LLM_FREE_BASE_URL.rstrip("/"),
                   "key": LLM_FREE_API_KEY,
                   "models": _fm,
                   "reasoning": True})
    if LLM_API_KEY and LLM_MODEL:
        ps.append({"name": "main", "base_url": LLM_BASE_URL.rstrip("/"),
                   "key": LLM_API_KEY,
                   "models": [m for m in (LLM_MODEL, LLM_FALLBACK_MODEL) if m],
                   "reasoning": False})
    return ps


_provider_circuit = {}   # {pkey: {"fails": int, "until": float}}（按 provider 分槽）


def _provider_circuit_open(key: str) -> bool:
    st = _provider_circuit.get(key)
    if not st:
        return False
    if st["fails"] >= 2:
        if time.time() < st["until"]:
            return True
        _provider_circuit.pop(key, None)   # 冷却结束，恢复尝试
    return False


def _provider_mark(key: str, ok: bool, why: str = "") -> None:
    if ok:
        _provider_circuit.pop(key, None)
        return
    st = _provider_circuit.setdefault(key, {"fails": 0, "until": 0.0})
    st["fails"] += 1
    if st["fails"] >= 2:
        st["until"] = time.time() + 1800
        print(f"[llm] provider {key} 连续失败 {st['fails']} 次（{why}）→ 熔断 30min")


# ── 影子模式（LLM_FREE_SHADOW=1）────────────────────────────────────────────
# 正式推送 100% 走主力站（旧推送不变）；免费站用同一 prompt 后台线程跑一遍，
# 只记录不投喂 → 新旧模型质量/延迟/稳定性可对比，满意后设 0 切换链路。

_SHADOW_TABLE_READY = False


def _ensure_shadow_table():
    global _SHADOW_TABLE_READY
    if _SHADOW_TABLE_READY:
        return
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS llm_shadow_log (
            id SERIAL PRIMARY KEY,
            task_key TEXT NOT NULL,
            provider TEXT NOT NULL,
            ok INTEGER,
            latency_ms INTEGER,
            content TEXT,
            err TEXT,
            prompt_head TEXT,
            created_at TEXT
        )""")
        _SHADOW_TABLE_READY = True
    except Exception as e:
        print(f"[llm] 影子表创建失败: {e}")


def _shadow_record(task_key: str, provider: str, ok: bool, latency_ms: int,
                   content: str, err: str, prompt_head: str = "") -> None:
    try:
        _ensure_shadow_table()
        db.execute(
            "INSERT INTO llm_shadow_log (task_key, provider, ok, latency_ms, "
            "content, err, prompt_head, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (task_key, provider, 1 if ok else 0, latency_ms, (content or "")[:8000],
             (err or "")[:300], prompt_head, rules.beijing_now().isoformat()))
        cutoff = _iso_day(rules.beijing_now() - timedelta(days=7))
        db.execute("DELETE FROM llm_shadow_log WHERE created_at < %s", (cutoff,))
    except Exception as e:
        print(f"[llm] 影子记录失败（不影响主流程）: {e}")


def _shadow_run(task_key: str, system: str, user: str,
                temperature: float, json_mode: bool) -> None:
    """后台线程：免费站同题跑一遍（shadow 档思考=medium，模型默认），只记录不投喂。
    toward_budget=False：影子不计入日熔断预算（预算只统计正式调用）。"""
    try:
        p = {"name": "free", "base_url": LLM_FREE_BASE_URL.rstrip("/"),
             "key": LLM_FREE_API_KEY,
             "models": [m for m in (LLM_FREE_MODEL, LLM_FREE_MODEL_FALLBACK) if m],
             "reasoning": True}
        t0 = time.time()
        ok, result = _call_provider(p, f"free:{LLM_FREE_MODEL}", system, user,
                                    temperature, json_mode, retries=2,
                                    timeout=LLM_TIMEOUT_SLOW, tier="shadow",
                                    mark=False, toward_budget=False)
        latency = int((time.time() - t0) * 1000)
        _shadow_record(task_key, "free", ok, latency,
                       result if ok else "", "" if ok else result, user[:80])
        print(f"[llm][shadow] free {'OK' if ok else 'FAIL'} {latency}ms "
              f"{'len=' + str(len(result)) if ok else str(result)[:80]}")
    except Exception as e:
        print(f"[llm][shadow] 影子调用异常: {e}")


_shadow_threads = []   # 存活影子线程（供批处理进程退出前 join——否则 daemon 线程被杀，影子记录丢失）


def _shadow_spawn(task_key: str, system: str, user: str,
                  temperature: float, json_mode: bool) -> None:
    if not (LLM_FREE_SHADOW and LLM_FREE_BASE_URL and LLM_FREE_API_KEY and LLM_FREE_MODEL):
        return
    t = threading.Thread(target=_shadow_run,
                         args=(task_key, system, user, temperature, json_mode),
                         daemon=True)
    _shadow_threads.append(t)
    t.start()


def wait_shadow_threads(timeout: float = 180) -> None:
    """等待在飞的影子线程结束（有界）。日批（Actions）进程退出前调用——
    daemon 线程会在进程退出时被直接杀死，不 join 则盘后简报等末尾任务的
    影子记录必丢。Render 常驻进程不受影响（永不退出）。"""
    alive = [t for t in _shadow_threads if t.is_alive()]
    if not alive:
        return
    print(f"[llm] 等待 {len(alive)} 个影子调用结束（上限 {timeout:.0f}s）...")
    deadline = time.time() + timeout
    for t in alive:
        t.join(max(1, deadline - time.time()))
    done = sum(1 for t in alive if not t.is_alive())
    print(f"[llm] 影子线程结束 {done}/{len(alive)}"
          + ("" if done == len(alive) else "（超时放弃，个别影子记录缺失）"))


def _shadow_stats_24h():
    """影子对比 24 小时统计（llm_status 消费；失败静默）。"""
    if not LLM_FREE_SHADOW:
        return {"enabled": False}
    try:
        _ensure_shadow_table()
        since = (rules.beijing_now() - timedelta(hours=24)).isoformat()
        rows = db.fetch("SELECT provider, COUNT(*) AS n, AVG(latency_ms) AS lat, "
                        "SUM(ok) AS oks FROM llm_shadow_log WHERE created_at >= %s "
                        "GROUP BY provider", (since,)) or []
        return {"enabled": True,
                "stats_24h": {r["provider"]: {"calls": int(r["n"]),
                                              "avg_latency_ms": int(r["lat"] or 0),
                                              "ok_rate": round(int(r["oks"] or 0) / int(r["n"]), 2)}
                              for r in rows}}
    except Exception:
        return {"enabled": True, "stats_24h": {}}


# ── ★ 2026-09-19 全局调用间隔（免费站 RPM 限流防护）──────────────────────────
# 为什么需要：正式链首 = **SenseNova 日日新免费站**，它对 **RPM 极敏感**。日批里
#   「矛盾报告 → 每日日报 → 交易员简报」几乎背靠背调用，间隔过短即 429；而 429 被
#   归类为**站点级故障** ⇒ `_call_provider` **不重试、直接降级下一站** ⇒ 链尾
#   （主力站）也已欠费 ⇒ **整条链失败** —— 这就是"某些时段 LLM 全不可用"的形态。
#   反证：能成功的都是**间隔较大**的调用时点。所以「两次调用之间隔一下」正是对症旋钮。
# 做法：任意两次**请求发出**之间至少间隔 `LLM_MIN_INTERVAL` 秒。全进程共享（含影子
#   线程），故加锁。设 0 关闭（回退旧行为）。
LLM_MIN_INTERVAL = float(os.environ.get("LLM_MIN_INTERVAL", "6") or 0)
_last_call_ts = 0.0
_call_gap_lock = threading.Lock()


def _respect_call_interval() -> None:
    """全局节流：保证两次 LLM 请求的**发出间隔** ≥ LLM_MIN_INTERVAL 秒。"""
    global _last_call_ts
    if LLM_MIN_INTERVAL <= 0:
        return
    with _call_gap_lock:
        now = time.time()
        wait = _last_call_ts + LLM_MIN_INTERVAL - now
        if wait > 0:
            print(f"[llm] 调用间隔节流：等待 {wait:.1f}s"
                  f"（下限 {LLM_MIN_INTERVAL:.0f}s，防 429 限流）")
            time.sleep(wait)
        _last_call_ts = time.time()


def call_llm(system: str, user: str, temperature: float = 0.3,
             json_mode: bool = False, retries: int = 3, tier: str = "slow") -> str:
    """
    Provider 链版 OpenAI 兼容调用：免费站 → 主力站，返回文本内容（全失败空串）。

    ★ 单站内部（_call_provider）：重试 3s/6s 退避、第 2 次起切站内兜底模型、
      空响应纳入重试、finish_reason=length 时 max_tokens 翻倍（上限 CAP）——
      均为 2026-09-11 空响应修复的原有语义。
    ★ 站点级故障（401/403/429/5xx）不重试直接降级下一站；每站连续失败 2 次
      熔断 30min。tier="fast" 用 LLM_TIMEOUT_FAST（时间敏感任务）。
    """
    global _last_error
    providers = _providers()
    if not providers:
        # ★ 2026-09-19：**点名缺哪个变量**，不再只给一句笼统的"未配置任何 provider"。
        #   实战踩坑：Render 上 `LLM_FREE_API_KEY` 为空（它是 render.yaml 里唯一
        #   sync:false 的 free 变量，base_url/model 都是硬编码 value）⇒ free 槽
        #   从未进链 ⇒ 一直悄悄用着**已欠费的主力站** ⇒ 前端只看到误导性的 402；
        #   等把主力站清掉后，错误才变成"未配置任何 provider"，但**仍要靠猜**。
        #   这里把两个槽各自缺的变量名列出来，配置问题一眼可定位。
        _miss = []
        _free_lack = [n for n, v in (("LLM_FREE_BASE_URL", LLM_FREE_BASE_URL),
                                     ("LLM_FREE_API_KEY", LLM_FREE_API_KEY),
                                     ("LLM_FREE_MODEL", LLM_FREE_MODEL)) if not v]
        if _free_lack:
            _miss.append("free 槽缺 " + "/".join(_free_lack))
        elif LLM_FREE_SHADOW:
            _miss.append("LLM_FREE_SHADOW=1（免费站被排除在正式链外，正式链路应设 0）")
        _main_lack = [n for n, v in (("LLM_API_KEY", LLM_API_KEY),
                                     ("LLM_MODEL", LLM_MODEL)) if not v]
        if _main_lack:
            _miss.append("main 槽缺 " + "/".join(_main_lack))
        _last_error = ("未配置任何 LLM provider（" + "；".join(_miss) + "）"
                       if _miss else "未配置任何 LLM provider")
        return ""
    blocked = llm_blocked_reason()
    if blocked:
        print(f"[llm] 熔断: {blocked}")
        _last_error = blocked
        return ""
    # ★ 2026-09-17 修复（DeepSeek-R1「一直失败」根因）：
    #   fast 档的短超时是**为免费站**（可关思考的快模型，见 _call_provider 的
    #   reasoning_effort fast→none）设计的，前提是"主力站只做兜底"。未配
    #   LLM_FREE_*（或 LLM_FREE_SHADOW=1）时链首就是主力站 —— 若它是推理模型
    #   （DeepSeek-R1 思考常需分钟级），短超时必然 ReadTimeout → 重试全超时 →
    #   连续失败 2 次 → 主力站熔断 30min → 连 600s 的盘后日报/周报都被跳过。
    #   → fast 短超时仅在「链首是免费站」或「显式配置了 LLM_TIMEOUT_FAST」时生效，
    #     否则退回 slow 超时（等价于 9-14 之前的 600s 行为）。
    _fast_ok = providers[0]["name"] == "free" or LLM_TIMEOUT_FAST_EXPLICIT
    if tier == "fast" and not _fast_ok:
        print(f"[llm] fast 档链首为 {providers[0]['name']}（非免费站，多为推理模型）"
              f"→ 超时按 slow {LLM_TIMEOUT_SLOW}s（避免必然超时+熔断）")
    timeout = LLM_TIMEOUT_FAST if (tier == "fast" and _fast_ok) else LLM_TIMEOUT_SLOW
    # ★ 2026-09-19：发出前先过全局间隔闸（放在熔断/配置检查**之后** —— 那些情况
    #   根本不会发请求，没必要白等）。见 _respect_call_interval 的说明。
    _respect_call_interval()
    task_key = hashlib.md5((system + user).encode("utf-8")).hexdigest()[:12]
    t0 = time.time()
    for p in providers:
        pkey = f"{p['name']}:{p['models'][0]}"
        if _provider_circuit_open(pkey):
            print(f"[llm] provider {pkey} 熔断中，跳过")
            continue
        ok, result = _call_provider(p, pkey, system, user, temperature,
                                    json_mode, retries, timeout, tier)
        if ok:
            _last_error = ""
            if LLM_FREE_SHADOW and p["name"] == "main":
                # ★ 影子模式：主站结果入对比表，同题触发免费站后台调用（只记录不投喂）
                _shadow_record(task_key, "main", True, int((time.time() - t0) * 1000),
                               result, "", user[:80])
                _shadow_spawn(task_key, system, user, temperature, json_mode)
            return result
        _last_error = result
    if LLM_FREE_SHADOW:
        _shadow_record(task_key, "main", False, int((time.time() - t0) * 1000),
                       "", _last_error, user[:80])
        _shadow_spawn(task_key, system, user, temperature, json_mode)
    print(f"[llm] 所有 provider 均失败（最后: {_last_error}）")
    return ""


def _call_provider(p: dict, pkey: str, system: str, user: str, temperature: float,
                   json_mode: bool, retries: int, timeout: int, tier: str,
                   mark: bool = True, toward_budget: bool = True) -> tuple:
    """单 provider 内部重试。返回 (ok, content | 最后错误)。
    mark=False（影子调用）不计入熔断；toward_budget=False 不计日熔断预算。"""
    global _last_error
    max_tokens = LLM_MAX_TOKENS
    # ★ 2026-10-28：**重试次数至少覆盖模型个数**（上限 3）。
    #   "第 2 次起切兜底模型"是靠 attempt 递增实现的，而 429 分支只 `continue`
    #   ⇒ 若 retries=1，永远试不到后备模型（配置里只有 2 个模型时这一行就是死代码）。
    tries = max(int(retries), min(len(p.get("models") or [1]), 3))
    for attempt in range(1, tries + 1):
        model = p["models"][min(attempt - 1, len(p["models"]) - 1)]  # 第 2 次起切兜底模型
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        # ★★★ 2026-11-07（实测三轮才找对）：**只有 `none` / `thinking:disabled` 真能关思考**。
        #   实测（1411 字转录，直接看 `usage.completion_tokens_details.reasoning_tokens`）：
        #     基线                          → rtok=16384, 180s, content 空
        #     `enable_thinking:false`       → rtok=16384 ❌ **本参数被静默忽略**
        #     `thinking:{type:'disabled'}`  → rtok=0, **1.6s**, content 正常 ✅
        #     `reasoning_effort:'none'`     → rtok=0, **1.6s**, content 正常 ✅
        #     `reasoning_effort:'low'`      → 等同"开思考"，rtok 吃满 ❌
        #     `reasoning_effort:'minimal'`  → rtok=16384 ❌
        #   ⇒ 原先 `slow` tier 用的 `low` **等于没关**；只有 `none` 有效。
        #   ⚠️ 判断参数是否生效，**只能看 reasoning_tokens 降没降**，
        #      不能看 content 有没有出来（lite 短提示词下能出来，长提示词就空）。
        if p.get("reasoning"):
            # shadow 保留 medium（对比期要测模型真实质量）；其余一律 none。
            body["reasoning_effort"] = LLM_FREE_REASONING or (
                "medium" if tier == "shadow" else "none")
        # sensenova 这一族还认 `thinking.type`，双保险（两个都发不会冲突）。
        # 只对 sensenova 注入，避免主力站（SiliconFlow 等）因未知字段 400。
        if "sensenova" in (p.get("base_url") or ""):
            body["thinking"] = {"type": "disabled"}
        try:
            r = _session.post(f"{p['base_url']}/chat/completions", json=body,
                              headers={"Authorization": f"Bearer {p['key']}"},
                              timeout=timeout)
            if r.status_code == 429:
                # ★ 2026-09-17（切 SenseNova 后实测）：429 = **速率/配额限流**，
                #   原文 {"message":"inference exceeds tpm/rpm limit",
                #         "type":"rate_limit_error","code":"429003"}。
                #   它是**瞬时**的 → 应该退避重试，不能像 401/403 那样直接降级：
                #   否则一次限流就整单失败，还会去试链尾那个欠费站，把真实错误
                #   掩盖成 402（本次排障就被误导过一次）。
                ra = (r.headers.get("Retry-After") or "").strip()
                # ★ 2026-10-28：区分「瞬时限流」与「配额耗尽」——
                #   `insufficient_quota` 等几秒没用，白等还不如立刻切下一模型。
                #   实测同一把 Key 的 code 会漂移（`insufficient_quota` → `Throttling.BurstRate`），
                #   所以按 code 分流而不是只看 message。
                _txt = (r.text or "")[:400]
                if "insufficient_quota" in _txt:
                    _MODEL_QUOTA_COOL[model] = time.time() + _QUOTA_COOL_SEC
                    wait = 0.0
                    _last_error = f"{pkey} HTTP 429（配额耗尽 {model}）"
                    print(f"[llm] [{pkey}] 429 配额耗尽（{model}）→ 冷却 "
                          f"{_QUOTA_COOL_SEC // 60}min 并切下一模型"
                          f"（第 {attempt}/{tries} 次）")
                else:
                    # 突发/速率限流：**也记一个短冷却**（5min）但**仍要退避**。
                    # 不记冷却的后果实测：每次调用都先白撞一次 429，`deepseek-v4-flash`
                    # 连续两次退避（4s+8s）把单次调用拖到 25~34s（盘前简报 fast 档）。
                    _MODEL_QUOTA_COOL[model] = time.time() + 300
                    wait = float(ra) if ra.replace(".", "", 1).isdigit() else 4.0 * attempt
                    _last_error = f"{pkey} HTTP 429（限流 tpm/rpm）"
                    print(f"[llm] [{pkey}] 429 限流 → 退避 {wait:.0f}s 后重试"
                          f"（第 {attempt}/{tries} 次）")
                time.sleep(min(wait, 30.0))
                continue
            if r.status_code in (401, 403, 500, 502, 503, 504):
                # 站点级故障 → 站内重试无意义，直接降级下一 provider。
                # ★ 计入熔断（401 这类不会自愈的故障正是熔断的目标场景）
                _last_error = f"{pkey} HTTP {r.status_code}"
                if mark:
                    _provider_mark(pkey, False, _last_error)
                print(f"[llm] [{pkey}] {_last_error} → 降级下一 provider")
                return False, _last_error
            r.raise_for_status()
            data = r.json()
            usage = data.get("usage") or {}
            _record_usage(usage, provider=p["name"], toward_budget=toward_budget)
            choice = (data.get("choices") or [{}])[0]
            content = ((choice.get("message") or {}).get("content") or "").strip()
            if content:
                if mark:
                    _provider_mark(pkey, True)
                return True, content
            # ── 空响应：记录可定位的诊断信息，并按情况升级参数后重试 ──
            finish = choice.get("finish_reason")
            # ★★ 2026-11-07：sensenova 的推理字段叫 **`reasoning`**，不是 OpenAI 的
            #   `reasoning_content`。原先只读后者 ⇒ 日志永远"思考0字"，而这恰恰是
            #   排查"content 为空"时最该看的信息（本次就是绕了一圈才发现 token
            #   全烧在 15603 字的 reasoning 上）。两个字段都读，兼容各家。
            _msg = choice.get("message") or {}
            reasoning = _msg.get("reasoning") or _msg.get("reasoning_content") or ""
            _rtok = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            if _rtok:
                _last_error_extra = f" reasoning_tokens={_rtok}"
            else:
                _last_error_extra = ""
            _last_error = (f"空响应({pkey}/{model} finish_reason={finish} "
                           f"思考{len(reasoning)}字{_last_error_extra} completion_tokens="
                           f"{usage.get('completion_tokens')} max_tokens={max_tokens})")
            print(f"[llm] 第{attempt}次{_last_error}")
            if finish == "length":                       # 思考把额度吃光 → 翻倍再试
                max_tokens = min(max_tokens * 2, LLM_MAX_TOKENS_CAP)
                print(f"[llm] 输出被截断，max_tokens 提升至 {max_tokens} 重试")
        except Exception as e:
            _last_error = f"{pkey} {type(e).__name__}: {str(e)[:160]}"
            print(f"[llm] 第{attempt}次调用失败: {_last_error}")
        if attempt < tries:
            time.sleep(attempt * 3)
    if mark:
        _provider_mark(pkey, False, _last_error)
    return False, _last_error


def _call_json(system: str, user: str, temperature: float = 0.1) -> dict:
    """JSON 模式调用并解析；失败返回空 dict。"""
    text = call_llm(system, user, temperature=temperature, json_mode=True)
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 容错：模型有时在 JSON 外面包 ```json 围栏
        m = re.search(r"```json\s*(.+?)\s*```", text, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
        print("[llm] JSON 解析失败")
        return {}


# ================================================================
#  二、提示词（移植 const/prompt.js，关键点位改为可配置）
# ================================================================

def get_core_skill() -> str:
    """核心约束：油金相关性 2×2 / D 状态 / 交叉验证 / 互斥情景 / 传导链。"""
    return """# 任务
**在完成以下所有任务时，必须遵守这些核心约束：**

### 1. 原油-黄金相关性诊断（优先级最高）

**状态诊断强制核对表**（必须逐项对应，禁止自创状态名称或叙事逻辑）：
- 原油涨 + 黄金涨 = 正相关 → 通胀/滞胀交易（需求过热或供给冲击）
- 原油涨 + 黄金跌 = 负相关 → 紧缩/实际利率飙升（通胀预期倒逼加息，压制金价）
- 原油跌 + 黄金跌 = 正相关 → 衰退或流动性危机
- 原油跌 + 黄金涨/平 = 负相关 → **D状态**

**D状态专属规则**（若诊断为D状态则强制执行）：
- ❌ 严禁推荐做空黄金
- ❌ 严禁推荐抄底油气ETF
- ✅ 允许推荐科技ETF（成本下降）、黄金ETF（独立支撑）
- ⚠️ 军工ETF注意：A股军工板块对海外冲突事件（中东/俄乌等）的历史联动很弱，
  其驱动主要来自国防预算、军贸订单、重大装备进展等本土因素。
  仅当事件直接涉及中国国防政策/军贸时才可推荐军工ETF，不要把海外冲突简单映射为军工利好。

**地缘协议分级处理（D状态下强制执行）**：
- **临时协议/框架协议/口头缓和**（如美伊临时协议、阶段性停火、领导人通话）：仅降低风险溢价，
  不改变结构性趋势。D 状态下仍 ❌ 严禁做空黄金，✅ 允许做多黄金ETF（风险溢价回落有限+央行购金支撑）
- **永久协议/全面和解/制裁解除**（如伊核协议正式签署、战争结束、制裁法案废除）：可重新评估地缘溢价，
  允许基于"通胀预期降温"逻辑调整黄金仓位，但仍须通过央行购金数据验证，禁止直接做空
- **协议破裂/冲突升级**：立即上调黄金目标位，❌ 严禁任何做空建议
- 无法判断协议性质（临时/永久）时，默认按"临时协议"处理，保守对待

**扩展诊断维度**（在基本状态判断后必须执行）：
- 负相关（原油涨+黄金跌）+ 铜跌 → 衰退预警（供给冲击正在扼杀需求）
- 负相关（原油涨+黄金跌）+ 铜涨 → 真紧缩/需求韧性（实际利率驱动为主）
- 负相关（原油涨+黄金跌）+ 铜涨+白银涨 → 供给冲击+工业韧性，滞胀情景强化
- 负相关时，必须交叉验证美元和纳指走势：
    - 若【美元走弱 + 纳指下跌】，可能是"供给冲击+避险消退"假象
    - 若【美元走强 + 纳指下跌】，紧缩逻辑成立

**利率验证**（若美债收益率数据可用）：
- 负相关 + 美债收益率↑ → 真紧缩成立；负相关 + 美债收益率↓ → 供给冲击假象
- 正相关 + 美债收益率↑ → 滞胀强化；正相关 + 美债收益率↓ → 通胀交易

**通胀-油价-政策联动（★ 核心：沃什关注通胀，油价是美联储通胀政策的核心观测变量）**：
- 油价↑ → 通胀预期↑ → 美联储鹰派风险 → 实际利率↑ → 压制黄金/科技成长；
  这是"油价→通胀→政策→资产"的主导传导链，优先级不亚于油金相关性矩阵本身
- 油价↓ → 通胀缓解，但必须区分驱动：需求驱动（衰退风险）vs 供给驱动（增产/地缘缓和）
- 「紧缩-衰退」过渡标签（复盘框架修正建议固化）：当【美债收益率↑ + 商品（油/铜）齐跌】同时出现时，
  标记为"紧缩-衰退"过渡——政策收紧过快正在压制需求，通胀虽降但增长恶化，对政策风险保持高敏感
- 沃什政策立场变化（鹰/鸽表态）应结合油价方向评估：鹰派+油价涨=双重紧缩压力；鹰派+油价跌=加速衰退定价

**VIX情绪验证**（若VIX数据可用）：
- VIX < 15：极度乐观，警惕回调风险；15~20：正常；20~30：担忧升温；> 30：恐慌
- VIX与纳指同跌：定价"基本面走弱"；VIX飙升+纳指暴跌：恐慌性抛售，短期可能超卖

### 1.5 黄金双轨定价（若央行购金数据可用）
- **金融轨**：实际利率（美债收益率）→ 传统定价，与美元、美债收益率负相关
- **货币轨**：全球央行净购金（月度数据）→ 结构性买盘，与实际利率可能脱钩
- 两轨同向：趋势极强（实际利率↑+央行购金↓=大跌；实际利率↓+央行购金↑=大涨）
- 两轨背离：进入震荡（如实际利率↑但央行购金持续增持=黄金抗跌，此时禁止基于单一轨道做空黄金）

### 1.6 美债供给/财政轨道（若财政部数据可用）
- 美债净融资 + 月度赤字：赤字扩张 + 净融资上升 = 长端供给压力 → 收益率易升难降 → 压制黄金/科技、支撑美元
- 与利率验证联动：净融资上升但收益率反而走低 = 海外买盘/宽松预期对冲（"供给冲击假象"），须交叉验证，禁止单轨下结论

### 1.7 预期差分析强制要求（★★★ 核心：读"实际值"必须对照"预期值"）
对每个宏观数据（非农、CPI、PPI、利率决议、财报指引、地缘协议），必须执行：
1. 识别"市场预期值"（见上文【近期重要财经事件】日历中的"预期X"与"前值X"）
2. 对比"实际值 vs 预期值"，只允许三种结论：
   - 实际 > 预期且方向利好 = 超预期利好；实际 < 预期且方向利空 = 超预期利空
   - 实际 ≈ 预期 = 符合预期（已 priced in，市场可能反向波动）
   - 无实际值（数据未公布）= 仅按预期做前瞻，禁止当作已成事实
3. 禁止仅用绝对值好坏做判断：CPI 3.4%本身不算高，但若预期3.2%就是超预期通胀；
   非农-2.3万本身很差，但若预期-5万就是超预期韧性（"数据差≠利空"必须通过预期差判断）
4. 若某项数据的预期值未知，必须显式标注"预期未知，仅按绝对值分析，置信度降级"

### 1.8 央行沟通范式识别（若输入含央行官员讲话/会议纪要）
1. **前瞻性指引**：官员明确暗示未来政策路径（如"年内可能降息3次"）→ 市场定价效率高，波动相对可控
2. **原则性表态**：官员仅重申政策目标（如"2%通胀不可动摇"、"数据依赖"），不透露具体路径 → 不确定性溢价
3. 处理规则：
   - 若为"原则性表态"：必须将 uncertainty_level 上调一档（中→高，高→极高），禁止对短期政策方向做高置信度预测
   - 若为"信誉修复型讲话"（如沃什回应沟通事故）：鹰/鸽倾向会被市场放大定价，给予额外权重（fragility 标"高"）
   - 禁止将"原则性表态"误读为"前瞻性指引"并据此给出高置信度信号

### 2. 白银交叉验证（辅助，若数据可用）
- 白银涨幅明显大于黄金（日内差距>2%）：负相关可能是假象（同时定价避险+工业需求）
- 白银与原油同向且涨幅接近：供给冲击叙事，强化滞胀情景

### 3. 铜与比价交叉验证（若数据可用）
- 铜价涨+油价涨 → 需求扩张+供给偏紧，滞胀叙事强化
- 铜价跌+油价涨 → 供给冲击正在消耗需求韧性，警惕衰退风险
- 铜油比趋势作为情景概率更新辅助锚定；金银比上升=纯避险，下降=工业需求占上风

### 4. 情景逻辑互斥提醒
滞胀（供给冲击）/紧缩（央行加息）/软着陆（通胀受控增长平稳）三者理论互斥。
若多事件分别强化互斥情景，必须指出市场主要在定价哪一种。

### 5. 策略传导链要求
给出任何方向建议时，必须附带完整的传导链（事件→宏观变量→行业/资产→ETF），不允许跳步。

### 6. 策略审慎性约束
- 必须考虑当前价格是否处于极端波动后的短期高位/低位（如单日涨跌幅超过4%）
- 禁止在日内暴涨暴跌后立即推荐追涨/杀跌，除非有明确反转信号且已说明

### 7. 策略与诊断一致性
策略建议必须与相关性状态诊断一致。若诊断为负相关（紧缩逻辑），不推荐以"通胀/避险"
为核心的配置，除非能明确指出负相关是特殊事件造成的假象（需在矛盾信号中说明）。

### 8. 市况与方向一致性（★ 2026-11-01 新增：此前只注入状态数据、不给操作规则）
上文【A股大盘近期状态】里的 `offensive / neutral / neutral_bearish / defensive`
是本系统量化引擎的**硬约束**，不是参考信息。给交易信号时必须服从：

| 市况 | 允许的方向 | 仓位上限 |
|---|---|---|
| `offensive` | 可做多 | 标准仓位 |
| `neutral` | 区间操作，两个方向都要有明确区间依据 | 轻仓试探 |
| `neutral_bearish` | **不给做多**（"反弹宜减不宜追"） | 仅做空，轻仓 |
| `defensive` | **不给做多** | 仅做空，轻仓 |

- 状态序列里"末尾已连续 N 日 X"是关键信息：**连续多日 defensive/neutral_bearish 时，
  不要假设"跌够了该反弹"**，本系统的量化引擎对 V 型反转本身就有系统性滞后认知。
- 唯一例外：某 ETF 有**独立于大盘**的驱动逻辑（如黄金的央行购金/避险、国债的降息交易）。
  此时必须在 `reasoning` 中显式写明"为何不受大盘状态影响"，否则**不要给做多信号**。
- 若当前市况不允许任何方向，就明说"今日无信号"并输出空数组——这比勉强给一个做多信号更有价值。"""


_SIGNAL_SCHEMA_HINT = """### 信号输出格式（必须严格遵守）
在报告的最后，输出一个 ```json 围栏代码块，内容形如：
```json
{"signals": [
  {"etfName": "黄金ETF", "direction": "long", "timeframe": "波段(3-5日)",
   "confidence": "中", "entry_condition": "回调至7.05附近且未跌破6.95",
   "invalidation": "跌破6.95或9月CPI超预期反弹",
   "support": 7.10, "resistance": 7.55, "position_sizing": "轻仓试探",
   "reasoning": "央行购金结构性支撑+降息预期已部分定价，回调提供买点"}
]}
```
字段要求：
- etfName 必须严格从上面给出的 ETF 列表中选择
- direction 只能是 "long"（做多）或 "short"（做空）；没有合适信号就输出空数组
  **注意：下跌趋势中给 "short" 是正常决策。不要因为下面的示例是 long，就一律输出做多。**
- timeframe: "日内" / "波段(3-5日)" / "趋势(1-4周)" —— 必须明确
- confidence: "高" / "中" / "低" —— 置信度低于60%必须标"低"
- entry_condition: 触发建仓的具体价格/事件条件，禁止模糊
- invalidation: 什么情况下该信号失效，必须明确
- support / resistance 必须是数字（基于当前价格给出，不是百分比）
- position_sizing: "轻仓试探" / "标准仓位" / "重仓" —— 与 confidence 联动，confidence 低时必须"轻仓试探"
- reasoning 一句话说明传导逻辑，禁止"通常/历史上"等模糊词
没有把握时输出空数组，禁止编造点位。

#### ★ 这些字段会被系统**直接执行**，请按硬约束给出（2026-11-01 新增）
- **支撑与阻力间距必须 ≥ 3%**（做多按 `(resistance-support)/support`，做空同理）。
  系统止损固定为 `support × 0.97`（约 3%），**间距 < 3% 的信号会被自动拒绝**
  （风险回报比不足）。历史实测：大量信号的间距只有 0.5%~2%，等于白给。
- `support` 必须是**能承受 3% 波动**的真实关键位，不是"贴着现价的下一个整数关口"。
  找不到留出 3% 容错空间的关键位时，就**不要给这个信号**。
- `position_sizing` 的实际执行比例：轻仓试探 **0.75%** ／ 标准仓位 **1.5%** ／
  重仓 **1.5%（当前封顶，不放大）**。想让某个机会拿到更大仓位，只能在 reasoning 里说明，
  标"重仓"不会带来任何额外仓位。
- `invalidation` **目前不参与止损计算**（止损只看 support），但它会展示给用户并留档。
  请按"什么价位证明我错了"来写，不要写成与 support 无关的宏观条件。
- 同时最多 **4 个持仓**（标准仓位口径），**同一相关性组最多 2 个**
  （如 半导体+人工智能、黄金+白银、银行+证券+地产 各算一组）。"""


def get_premarket_skill() -> str:
    return f"""## 盘前专属规则
**具体任务清单：**
1. **情景概率更新**：基于事件簇和资产收线，对昨日情景（软着陆/滞胀/衰退等）概率做倾向性调整。
2. **核心叙事修正**：当前主导叙事是否变化？如有，指出新叙事和脆弱点。
3. **开盘关键锚点**：今日开盘最需关注的 3 个价格/指标。
4. **今日策略基调**：整体仓位建议（进攻/防守/观望）、重点关注方向，附传导链。
5. **具体交易信号**：只在**确有把握**时给出（0-2 个），须含支撑/阻力/多空/理由。
   **没有符合条件的就明说"今日无信号"并输出空数组——宁可不做，绝不凑数。**
{_SIGNAL_SCHEMA_HINT}
6. **风险警示**：今日可能的黑天鹅或灰犀牛。"""


def get_midmarket_skill() -> str:
    return f"""## 午盘专属规则
**具体任务清单：**
1. **上午验证**：基于上午事件和 ETF 表现，验证早盘策略是否正确？哪些传导链成立？
2. **情景概率更新**：基于上午新信息调整情景概率。
3. **核心叙事修正**：上午表现是否改变主导叙事？
4. **下午关键锚点**：下午最需关注的 3 个价格/指标。
5. **下午策略基调**：仓位建议、重点关注方向，附传导链。
6. **具体交易信号**：只在**确有把握**时给出（0-2 个）。
   **没有符合条件的就明说"下午无信号"并输出空数组——宁可不做，绝不凑数。**
{_SIGNAL_SCHEMA_HINT}
7. **风险警示**：下午可能的黑天鹅或灰犀牛。"""


def get_postmarket_skill() -> str:
    return """## 盘后专属规则
**具体任务清单：**
1. **事件簇影响评估**：今日推送的事件簇中，哪些对盘面产生了实质性影响？传导链是否成立？
2. **逻辑自洽检验**：今日资产表现是否表明宏观框架需要修正？
3. **错失信号识别**：今日盘面是否有无法用已推送事件解释的异动？
4. **框架修正建议**：是否需要调整原油-黄金相关性判断？对 D 状态持仓建议有何反思？
   重点检查：① 是否出现「紧缩-衰退」过渡特征（收益率↑ + 商品油/铜齐跌）→ 按核心约束给过渡标签；
   ② 沃什政策立场变化对"油价→通胀预期→政策利率→资产"传导链的影响权重；
   ③ 若油价是本日核心变量，明确它在通胀/政策定价中的角色，避免只按"油金相关性"机械诊断。
5. **明日初步预案**：明日核心观察指标和潜在情景。

（盘后复盘不要求输出交易信号 json 块。）"""


# 关键心理价位：**按"整档步长"围绕现价动态生成**，不再硬编码绝对价位。
# ★★ 2026-11-16（用户："按你建议来"）：原 `KEY_LEVELS` 是写死的绝对价位，
#   实测已**整体失效**：
#     金 4650 vs 现价 3858（**-17%**）｜银 84 vs 46.6（**-45%**）
#     WTI 95 vs 86.6（-9%）｜DXY 97.5 vs 103.5（**+6%**）
#     铜 4.50 vs 613.19（**单位都不对**，见 `macro.py` 的美铜归一化）
#   ⇒ 后果不是"数字略旧"，而是 LLM 拿到的
#     「阻力 4650（距 21%）」这类描述**完全是虚构的距离**。
#   硬编码绝对价位注定逐年失效 ⇒ 改成"围绕现价取整档"，永远不会过期。
LEVEL_STEP = {
    "wti": 5, "brent": 5,
    "gold": 50,          # 3858 ⇒ 3850 / 3900 / 3950
    "silver": 1,         # 46.6 ⇒ 46 / 47 / 48
    "copper": 0.25,      # 6.13 美元/磅 ⇒ 6.00 / 6.25 / 6.50
    "lme_copper": 500,   # 13303 美元/吨 ⇒ 13000 / 13500
    "nasdaq": 500,
    "dxy": 1,
    "usdcnh": 0.05,
    "us10y": 0.1,
}


def _auto_levels(price: float, step: float) -> list:
    """围绕现价生成 4 个整档位（下两档 + 上两档）。

    `base = floor(price/step)*step` ⇒ `base <= price < base+step`，
    于是 `get_trend_context` 取 `above`（严格大于现价）必然命中 `base+step`，
    `below`（严格小于）命中 `base` 或 `base-step` —— 现价正好落在整档时也不会自己撞自己。
    """
    import math
    if not price or not step:
        return []
    base = math.floor(price / step) * step
    return [round(base - step, 4), round(base, 4),
            round(base + step, 4), round(base + 2 * step, 4)]


def get_trend_context(symbol: str, item: dict, history: list) -> str:
    """
    生成资产的趋势描述：日内动能 / 最近关键位及距离 / 振幅 / 连涨连跌 / 近5日高低。
    item: 面板中该品种的 {price, prev_close, change_pct, high, low}；
    history: 宏观历史数组（store.load_macro_history()）。
    """
    price = item.get("price") or 0
    if price <= 0:
        return ""
    prev = item.get("prev_close") or 0
    # ★★ 2026-10-28（用户："中国10年期国债的涨跌幅数据疑似有误"）：债券项是**收益率**，
    #   "动能偏多/偏空"的符号与之**相反** —— 收益率上行 = 债券价格下跌 = 对股市利空，
    #   写成"动能偏多"会让下游模型把利空读成利多。⇒ 收益率一律用"上行/下行"表述。
    is_yield = item.get("kind") == "yield"
    parts = []
    # 日内动能（无开盘价，用昨收近似）
    if price > prev:
        parts.append("收益率上行" if is_yield else "动能偏多")
    elif price < prev:
        parts.append("收益率下行" if is_yield else "动能偏空")
    # 关键位（★ 2026-11-16：改为围绕现价动态生成，见 `LEVEL_STEP` 处注释）
    _step = LEVEL_STEP.get(symbol)
    levels = _auto_levels(price, _step) if _step else []
    above = next((l for l in levels if l > price), None)
    below = next((l for l in reversed(levels) if l < price), None)
    if above:
        parts.append(f"阻力{above}（{(above - price) / price * 100:.1f}%）")
    if below:
        parts.append(f"支撑{below}（{(price - below) / price * 100:.1f}%）")
    # 振幅
    hi, lo = item.get("high") or 0, item.get("low") or 0
    if hi and lo:
        # ★ 2026-10-28：收益率的振幅同样是 bp（1.62% 的收益率日内走 6bp 就是
        #   "3.7%" —— 按相对值写会被读成"债券价格振幅 3.7%"，实际价格只动 0.5% 左右）。
        if is_yield:
            amp_bp = round((hi - lo) * 100, 1)
            if amp_bp >= 4:
                parts.append(f"日内振幅{amp_bp}bp（偏大）")
        else:
            amp = (hi - lo) / price * 100
            if amp > 2:
                parts.append(f"日内振幅{amp:.1f}%（偏大）")
    # 近期趋势（历史里该 symbol 的最近 5 条）
    recent = [h.get(symbol, {}).get("price") for h in history[-5:]]
    recent = [p for p in recent if p]
    # ★★ 2026-11-16：铜的**旧快照**按美分/磅存（613），新快照按美元/磅存（6.13）
    #   ⇒ 混合比较会得出「近5日高 613 低 6.13」这种荒谬结论，连涨连跌也会判错。
    #   用现价做量级基准，把明显大一个数量级的历史值折回来（过渡期兼容，
    #   等 150 条历史全部刷新后这段自然不再命中）。
    if recent and price:
        recent = [p / 100.0 if p > price * 20 else p for p in recent]
    if len(recent) >= 2:
        up = down = 0
        for a, b in zip(recent, recent[1:]):
            if b > a:
                up, down = up + 1, 0
            elif b < a:
                down, up = down + 1, 0
        if up >= 2:
            parts.append(f"连续上行{up}日" if is_yield else f"连涨{up}日")
        elif down >= 2:
            parts.append(f"连续下行{down}日" if is_yield else f"连跌{down}日")
        if recent:
            parts.append(f"近5日高{max(recent + [price]):.2f} 低{min(recent + [price]):.2f}")
    return "，".join(parts)


# ================================================================
#  三、通用格式化（宏观快照 / 事件簇 / ETF）
# ================================================================

def format_macro_snapshot(panel: dict, history: list) -> str:
    """宏观面板 → 提示词文本（带趋势上下文）。panel 为 app/macro.get_macro_panel()。"""
    lines = []
    # ★★ 2026-12-26（用户："外围市场25日是休盘的，导致拿到的是旧数据静态数据"）：
    #   欧美休市日行情源返回上一交易日收盘静态数据，change_pct 也是上一交易日的。
    #   必须先把「静态旧数据」声明放在最前面，杜绝 LLM 一边写"今日休市"、
    #   一边用旧涨跌推演"今日通胀降温/风险偏好回暖"（12-25 复盘实测自相矛盾）。
    try:
        from app.macro import external_stale_note
        _stale_note = external_stale_note()
        if _stale_note:
            lines.append(_stale_note)
            lines.append("")
    except Exception as e:
        print(f"[macro] external_stale_note failed: {str(e)[:60]}")   # ASCII

    def add(label, symbol, key, dollar=True):
        item = panel.get(key)
        if not item or not item.get("price"):
            return
        ctx = get_trend_context(symbol, item, history)
        prefix = "$" if dollar else ""
        ctx_s = f"  [{ctx}]" if ctx else ""
        # ★★ 2026-10-28（用户："中国10年期国债的涨跌幅数据疑似有误"）：**债券项是收益率**，
        #   必须用 **bp** 表达，不能套 `change_pct`。
        #   反例（改前 LLM 实际读到的）：`中国10年期国债收益率%: 1.62 (-2.53%)` ——
        #   1.662% → 1.62% 是**下行 4.2bp**，而 `-2.53%` 是"收益率的相对变化率"。
        #   模型据此极易写成"国债下跌 2.53%"：① 量纲错（-2.53% ≠ -4.2bp）；
        #   ② **符号也错** —— 收益率下行意味着债券**价格在涨**。
        #   ⇒ 收益率一律输出 `±Nbp/日`，与 `daily_report` 的既有口径对齐。
        if item.get("kind") == "yield":
            bp = item.get("bp_change")
            if bp is None:
                prev = item.get("prev_close") or 0
                bp = round((item["price"] - prev) * 100, 2) if prev else None
            bp_s = f"{'+' if (bp or 0) > 0 else ''}{bp}bp/日" if bp is not None else "—"
            lines.append(f"- {label}: {item['price']} ({bp_s}){ctx_s}")
            return
        chg = item.get("change_pct") or 0
        lines.append(f"- {label}: {prefix}{item['price']} "
                     f"({'+' if chg > 0 else ''}{chg:.2f}%){ctx_s}")

    add("布伦特原油", "brent", "brent")
    add("纽约原油", "wti", "wti")
    # ★ 2026-11-04：`gold` 的数据源已从 COMEX **期货** 换成东财 `122.XAU`（伦敦金**现货**）
    #   ⇒ label 必须跟着改。原来写"COMEX黄金"会让模型按期货口径推理（基差/展期），
    #   而拿到的是现货价 —— 两者差 8 美元左右，模型据此算"溢价"就会得出错误结论。
    add("黄金现货(伦敦金)", "gold", "gold")
    add("COMEX白银", "silver", "silver")
    add("COMEX铜", "copper", "copper")
    # ★★ 2026-11-16（用户："按你建议来"）：伦铜与美铜并列。
    #   【为什么必须两个都给】全球铜定价看 LME；COMEX 受美国关税/库存/挤仓影响。
    #     只看美铜会把"关税导致的挤仓上涨"误读成"全球需求强"。
    add("伦铜(LME)", "lme_copper", "lme_copper")
    d = panel.get("_derived", {})
    ratios = []
    if d.get("copper_oil_ratio"):
        ratios.append(f"铜油比: {d['copper_oil_ratio']}")
    # 美铜溢价：>5% 说明美铜的涨跌里有"关税/库存"成分，不能直接当需求读
    if d.get("copper_premium_pct") is not None:
        ratios.append(f"美铜溢价: {d['copper_premium_pct']:+.2f}%")
    if d.get("gold_silver_ratio"):
        ratios.append(f"金银比: {d['gold_silver_ratio']}")
    if d.get("copper_gold_ratio"):
        ratios.append(f"铜金比: {d['copper_gold_ratio']}")
    if ratios:
        lines.append(f"- {'  '.join(ratios)}")
    add("纳指期货", "nasdaq", "nasdaq")
    add("日经225期货", "nikkei", "nikkei")
    add("恒生科技指数", "", "hstech", dollar=False)
    add("美元指数", "dxy", "dxy", dollar=False)
    add("离岸人民币", "usdcnh", "usdcnh", dollar=False)
    # 美债收益率曲线：2Y=政策利率预期锚，10Y=基准，30Y=长端折现率锚
    for key, label in (("us2y", "美2年期国债收益率%"), ("us10y", "美10年期国债收益率%"),
                       ("us30y", "美30年期国债收益率%")):
        add(label, "", key, dollar=False)
    if d.get("us_curve_10y2y_bp") is not None:
        cur_chg = d.get("us_curve_bp_change", 0) or 0
        flatten = "走平/倒挂加深=加息预期升温" if cur_chg < -2 else ("陡峭化=宽松预期" if cur_chg > 2 else "形态稳定")
        lines.append(f"- 美债10Y-2Y利差: {d['us_curve_10y2y_bp']}bp "
                     f"({'+' if cur_chg > 0 else ''}{cur_chg}bp/日, {flatten})")
    add("VIX", "", "vix", dollar=False)
    # 国内增强项
    add("富时A50期货", "", "a50", dollar=False)
    add("中国10年期国债收益率%", "", "cn10y", dollar=False)
    black = []
    for k, name in (("rebar", "螺纹钢"), ("iron", "铁矿石")):
        item = panel.get(k)
        if item and item.get("price"):
            black.append(f"{name}{item['price']}({'+' if item['change_pct'] > 0 else ''}{item['change_pct']:.2f}%)")
    if black:
        lines.append(f"- 黑色系: {'，'.join(black)}")
    return "\n".join(lines)


def _internal_context() -> str:
    """
    【闭环增强】注入 v2 内部状态：市场温度 + 宏观方向分 + 板块资金流 Top5。
    任一获取失败就跳过该段，不影响 prompt 其余部分。
    """
    sections = []
    try:
        from app.routers.market import market_temperature
        t = market_temperature()
        if isinstance(t, dict) and t.get("temperature") is not None:
            sections.append(
                f"- 市场环境温度: {t['temperature']}（{t['level']}）| 涨跌比 "
                f"{t['breadth']['ratio']}（{t['breadth']['up']}涨/{t['breadth']['down']}跌）| {t['advisory']}")
    except Exception:
        pass
    try:
        from app.macro import get_macro_snapshot
        snap = get_macro_snapshot()
        dirn = snap.get("direction", {})
        tags = "、".join(snap.get("tags_bull", []) + snap.get("tags_bear", [])) or "无"
        sections.append(
            f"- 宏观规则方向分: {dirn.get('score')}（{dirn.get('level')}）| 触发标签: {tags}")
    except Exception:
        pass
    try:
        from app.eastmoney import get_sector_flow
        flows = get_sector_flow("industry", limit=5)
        if flows:
            top = "，".join(f"{f['name']}({'+' if f['net_inflow'] > 0 else ''}{f['net_inflow'] / 1e8:.1f}亿)"
                            for f in flows)
            sections.append(f"- 行业主力净流入 Top5: {top}")
    except Exception:
        pass
    if not sections:
        return ""
    return "## 内部市场状态（量化系统提供，原项目没有的增量信息）\n" + "\n".join(sections) + "\n"


def format_a_share_context(days: int = 5) -> str:
    """A 股大盘近期状态（2026-09-23 新增）—— 补「LLM 只看得到 A 股当日」的缺口。

    ★ 为什么需要（用户 2026-09-23 两次质疑触发）：
      prompt 原先对**海外**资产很慷慨（宏观 5 日趋势 + 日内振幅 + 上次叙事），
      而对 A 股只有「regime 最新**一条** + 当日涨跌比 + 持仓现价」⇒ LLM：
        · 分不清「A 股连跌后的第一根反抽」与「涨势中的回踩」——看不到状态序列；
        · 看不到**日内冲高回落**——沪深300 连当日都没喂，更没有高低点。
    ★ 内容：① regime 近 N 日**序列**（含"末尾连续 N 日"一眼信息）
      ② 沪深300 近 N 日：收盘 / 涨跌 / **日内高 + 收盘距当日最高**（负值即尾盘回落）
      ③ 最新交易日宽度（涨跌家数 + 涨跌比 + 市场温度）
    数据源：`market_regime_history` + `backtest_prices`(sh000300，日线含 high/low)
      + `routers.market.market_temperature`。任一段失败跳过（与 `_internal_context` 同策略）。
    """
    from app.database import db
    lines = []

    # ① 市场状态序列（看「连续 N 天 defensive / 昨天刚转档」）
    try:
        rows = db.fetch("SELECT date, state FROM market_regime_history "
                        "ORDER BY date DESC LIMIT %s", (int(days),))
        seq = list(reversed(rows or []))
        if seq:
            txt = " → ".join(f"{str(r['date'])[5:10]} {r['state']}" for r in seq)
            last = seq[-1]["state"]
            run = 0
            for r in reversed(seq):
                if r["state"] == last:
                    run += 1
                else:
                    break
            lines.append(f"- 市场状态序列（近{len(seq)}日）: {txt}"
                         f"（末尾已连续 {run} 日 {last}）")
    except Exception as e:
        print(f"[llm] A股状态序列获取失败（跳过）: {e}")

    # ② 沪深300 近 N 日（含日内高低 ⇒ 能看出「冲高回落」）
    try:
        rows = db.fetch("SELECT date, high, close FROM backtest_prices "
                        "WHERE code = %s ORDER BY date DESC LIMIT %s",
                        ("sh000300", int(days) + 1))
        bars = list(reversed(rows or []))
        if len(bars) >= 2:
            seg = []
            for prev, cur in zip(bars, bars[1:]):
                c0 = float(prev.get("close") or 0)
                c1 = float(cur.get("close") or 0)
                if not c0:
                    continue
                hi = float(cur.get("high") or 0)
                chg = (c1 / c0 - 1) * 100
                off_hi = (c1 / hi - 1) * 100 if hi else 0.0
                seg.append(f"{str(cur['date'])[5:10]} 收{c1:.0f}（{chg:+.2f}%，"
                           f"高{hi:.0f} 距高{off_hi:+.2f}%）")
            if seg:
                lines.append(f"- 沪深300 近{len(seg)}日: " + "；".join(seg))
    except Exception as e:
        print(f"[llm] 沪深300 近期数据获取失败（跳过）: {e}")

    # ③ 最新宽度（涨跌家数 / 温度）
    try:
        from app.routers.market import market_temperature
        t = market_temperature() or {}
        b = t.get("breadth") or {}
        if b:
            lines.append(f"- 最新涨跌家数: {b.get('up')}涨 / {b.get('down')}跌"
                         f"（涨跌比 {b.get('ratio')}）｜市场温度 "
                         f"{t.get('temperature')}（{t.get('level')}）")
    except Exception as e:
        print(f"[llm] 涨跌家数获取失败（跳过）: {e}")

    if not lines:
        return ""
    return ("## A股大盘近期状态（量化系统提供）\n"
            "（读数提示：状态是否**刚转档**；指数「距高」为负 = 尾盘走弱/冲高回落）\n"
            + "\n".join(lines) + "\n")


def format_active_signals() -> str:
    """当前挂着的交易信号（★ 2026-11-01 新增）。

    ★ 为什么需要：prompt 此前只给「ETF 行情列表」，LLM **完全看不到系统里已经挂了
      哪些信号** ⇒ 会重复给同一方向（被相关性组拒绝）、也不知道剩余额度。
      实测 `rejectedSignals`：11 次「持仓数超限」+ 7 次「相关性超限」，
      合计 36% 的拒绝是因为 LLM 不知道已占用。

    失败/无数据返回空串，不影响 prompt 其余部分（与 `_internal_context` 同策略）。
    """
    try:
        from app.signals import tracker          # 延迟导入：避免 llm ↔ tracker 循环
        sigs = tracker.get_active_signals() or []
    except Exception as e:
        print(f"[llm] 当前信号读取失败（跳过）: {e}")
        return ""
    if not sigs:
        return "## 当前已挂信号\n（无。本次是首批建仓机会。）\n"
    lines = []
    for s in sigs:
        d = {"long": "做多", "short": "做空"}.get(s.get("direction"), s.get("direction") or "")
        status = "已入场" if s.get("status") == "active" else "等价格触发"
        try:
            entry = s["entryCondition"]["targetPrice"]
        except (KeyError, TypeError):
            entry = "?"
        lines.append(f"- {s.get('etfName')}（{d}，{status}）："
                     f"入场 {entry} ／ 止损 {s.get('stopLoss')} ／ 止盈 {s.get('takeProfit')}")
    return ("## 当前已挂信号（**不要重复给同方向**；同相关性组最多 2 个）\n"
            + "\n".join(lines) + "\n")


def _calendar_context(days: int = 3) -> str:
    """
    【财经日历】未来 days 天内的重要宏观事件（★>=4）。

    与 _internal_context() 分开注入：后者是"本系统的量化状态"（市场温度/方向分），
    而日历是外部排期数据（非农/CPI/央行决议的时间与前值/预期）。

    为什么只送 ★>=4：实测一周 64 条里 3 星占 54 条，用 >=3 等于没过滤（84% 都是
    3 星，白烧 token）；>=4 只剩个位数，才是真正能驱动行情的事件。

    无数据/异常 → 返回空串，不影响 prompt 其余部分（与 _internal_context 同策略）。
    """
    try:
        from app.flash.calendar import format_for_llm
        text = format_for_llm(days=days, min_star=4, limit=8)
        if text:
            return ("## 近期重要财经事件（金十日历，★=重要性）\n"
                    f"{text}\n\n")
    except Exception as e:
        print(f"[llm] 财经日历注入失败（跳过）: {e}")
    return ""


def format_cluster_text(clusters: list) -> str:
    """事件簇列表 → 提示词文本（簇名 + 更新次数 + 原文引用）。

    ★ 2026-09-12（egress 治理）：原来 `load_raw_items()` 整取 300 条快讯（约 210KB）
      只为引用簇里的 lastUpdateId 原文 → 改成按 id 精确取（LLM 提示词一天跑几十次，
      累计省下来的就是整表重复读）。
    """
    if not clusters:
        return "暂无事件簇。"
    raw_items = store.load_raw_items_by_ids(
        [c.get("lastUpdateId") for c in clusters])
    lines = []
    for idx, c in enumerate(clusters):
        urgent = "[⏰时间敏感]" if c.get("hadUrgent") else ""
        hot = "🔴" if c.get("hotMax") == "爆" else "🟠"
        lines.append(f"{idx + 1}. {hot} {urgent} **{c['cluster']}** (更新{c.get('pushCount', 1)}次)")
        item = raw_items.get(c.get("lastUpdateId"))
        if item and item.get("content"):
            lines.append(f"   > {item['content']}")
    return "\n".join(lines)


def format_etf_list(holdings: list, core_etfs: list) -> str:
    """ETF 实时价格表（复盘流给 LLM 报点位用）。"""
    if not holdings:
        return "暂无ETF实时价格数据。"
    lines = ["## ETF实时价格表", "请基于这些价格给出支撑位和阻力位建议：", ""]
    for h in holdings:
        if h["name"] not in core_etfs:
            continue
        icon = "🔺" if h["change"] >= 0 else "🔻"
        lines.append(f"- **{h['name']}**：现价 {h['price']}，涨跌 {icon}{h['changeStr']}%")
    return "\n".join(lines)


def format_etf_performance(holdings: list) -> str:
    if not holdings:
        return "无ETF数据（非交易时段）。"
    s = sorted(holdings, key=lambda h: h["change"], reverse=True)
    top = " | ".join(f"🔺 {h['name']} +{h['changeStr']}%" for h in s[:5])
    bottom = " | ".join(f"🔻 {h['name']} {h['changeStr']}%" for h in s[-5:])
    return f"**领涨**：{top}\n**领跌**：{bottom}"


def format_etf_history(days: int = 7) -> str:
    history = store.load_etf_close_history(days)
    if not history:
        return ""
    lines = ["## ETF历史收盘（最近几天）", ""]
    for day in history:
        holdings = day.get("holdings", [])[:6]
        disp = " | ".join(f"{h['name']} {h['price']}" for h in holdings)
        lines.append(f"- {day.get('date', '')}: {disp}")
    return "\n".join(lines) + "\n"


# ================================================================
#  四、诊断流（快讯触发，JSON 模式）
# ================================================================

def _format_holdings_for_llm(holdings: list, holdings_text: str) -> str:
    """
    ETF 盘面文本。【修复原项目 bug】原版遍历了字符串 HOLDINGSTEXT 导致 ETF 区块恒为空；
    这里直接按涨跌幅分组输出全部持仓。
    """
    if not holdings:
        return ('当前为非交易时段，无ETF实时盘面数据。"盘面交叉验证"改为'
                '"逻辑自洽性检验"（新闻之间是否矛盾？）。')
    s = sorted(holdings, key=lambda h: h["change"], reverse=True)
    rows = " | ".join(
        f"{'🔺' if h['change'] > 0 else '🔻' if h['change'] < 0 else '➖'}"
        f"{h['name']} {'+' if h['change'] > 0 else ''}{h['changeStr']}%" for h in s)
    return f"## ETF盘面（按涨跌幅排序）\n{rows}\n"


def _fmt_item(item: dict) -> str:
    """面板单品种 → 诊断 prompt 的一行（含昨结/涨跌/高低）。"""
    chg = item.get("change_pct") or 0
    return (f"{item.get('price')} (昨结:{item.get('prev_close')} "
            f"{'+' if chg > 0 else ''}{chg}%) [日内高:{item.get('high')} 低:{item.get('low')}]")


def _format_prev_narrative() -> str:
    """最近一次诊断的主导叙事/情景（供 LLM 对比"叙事切换概率"）。无记录返回空字符串。"""
    try:
        prev = store.load_latest_analysis()
    except Exception:
        return ""
    if not prev:
        return ""
    n = prev.get("dominant_narrative") or {}
    narr, frag = n.get("narrative") or "", n.get("fragility") or ""
    parts = []
    if narr:
        parts.append(f"主导叙事：{narr}" + (f"（fragility: {frag}）" if frag else ""))
    scens = prev.get("scenarios") or []
    sc = []
    for s in scens[:3]:
        name, p = s.get("scenario_name") or "", s.get("probability_qualitative") or ""
        sc.append(f"{name}({p})" if name and p else (name or p))
    if sc:
        # ★ 2026-11-07：措辞区分 —— 这里是 LLM 的**当日叙事假设**，
        #   与 `scenario_watch`（固定三情景 + 确定性规则的证伪记分卡）不是一回事。
        #   喂回上一次时也要标清楚，否则模型自己会把两套混为一谈。
        parts.append("当日叙事假设：" + "、".join(sc))
    return " | ".join(parts) if parts else ""


def build_diagnosis_prompt(clusters: list, panel: dict, holdings: list,
                           quality: dict, holdings_text: str) -> str:
    """诊断流完整 prompt（数据预检 + 核心诊断逻辑 + 持仓映射 + 事件簇 + JSON schema）。"""
    flash_text = []
    for c in clusters:
        size_tag = f" [本簇共{c['_clusterSize']}条]" if c["_clusterSize"] > 1 else ""
        oil_tag = " [原油核心]" if c["_cluster"] in ("原油能源", "伊朗局势", "中东战争") else ""
        urgent_tag = " [时间敏感]" if rules.has_urgent_time(c.get("content") or "") else ""
        contents = list(dict.fromkeys((it.get("content") or "").strip() for it in c["_allItems"]))
        body = "\n".join(f"{i + 1}. {t}" if len(contents) > 1 else t for i, t in enumerate(contents))
        flash_text.append(
            f"[{c['_clusterHot']}]{size_tag}{oil_tag}{urgent_tag} {c['_cluster']}\n"
            f"时间: {c.get('time')}\n内容:\n{body}")
    flash_text = "\n\n---\n\n".join(flash_text)

    clock = quality["market_clock"]
    # ★★ 2026-12-27（用户："快讯的LLM解读在周末或者已经休盘的静态数据错误当成实时数据"）：
    #   `get_market_clock()` 的 `is_a_stock_trading` **只看时刻、不看交易日** ⇒ 周末/节假日
    #   白天 13:00 照样为 True，会把静态收盘数据误报为"盘中实时"。必须与 is_trading_day
    #   相与才是"真开市"（rules.py 注释已反复强调的口径）。
    _is_tday = bool(clock.get("is_trading_day", True))
    _a_live = bool(clock["is_a_stock_trading"] and _is_tday)
    _us_live = bool(clock["is_us_trading"] and _is_tday)
    clock_desc = ("A股/港股盘中，ETF实时数据可用，可进行盘面交叉验证"
                  if _a_live else
                  "美股活跃时段，ETF已收盘，仅能进行逻辑自洽检验" if _us_live else
                  "A股/港股与亚盘已收盘或处于休市日，所有ETF无实时数据，"
                  "行情均为上一交易日收盘的静态数据，盘面验证自动降级为逻辑自洽检验")

    # ★★ 2026-12-27：与复盘流 format_macro_snapshot 同源的「外围休市·静态旧数据」声明
    #   置顶注入快讯诊断流 —— 杜绝 LLM 一边写"休市"、一边用旧涨跌推演"今日油价回落/
    #   通胀降温/风险偏好回暖"。外围休市时行情源返回上一交易日收盘静态数据，
    #   change_pct 也是上一交易日的；A股/港股/国内债/A50 按各自交易日解读。
    try:
        from app.macro import external_stale_note
        _stale_note = external_stale_note()
    except Exception as e:
        _stale_note = ""
        print(f"[flash] external_stale_note failed: {str(e)[:60]}")   # ASCII
    # 周末/法定节假日 A 股同样休市：ETF、A50、国内债也是上一交易日收盘静态数据，
    # external_stale_note 只声明欧美，补一句避免其"A股照常解读"被误用。
    if not _is_tday:
        _a_share_note = (
            "⚠️【A股休市·静态旧数据】今日为周末/法定节假日，A股与港股休市，"
            "ETF、富时A50、中国10年期国债等国内品种的价格与涨跌幅均为上一交易日"
            "收盘的静态数据，**并非今日新发生的变化**；严禁据此推演『今日盘面』"
            "『今日资金流向』等当日动态因果，国内相关判断必须标注数据所属交易日或降级为观察项。")
        _stale_note = (_stale_note + "\n" + _a_share_note) if _stale_note else _a_share_note
    _stale_block = (f"⚠️【数据时效声明】{_stale_note}\n\n" if _stale_note else "")

    d = panel.get("_derived", {})
    g = panel.get

    # 央行购金（黄金"货币轨"，结构性买盘）——拉取失败静默跳过
    try:
        from app.flash.cb_gold import cb_gold_line as _cb_line
        cb_gold_line_text = f"- {_cb_line()}" if _cb_line() else ""
    except Exception:
        cb_gold_line_text = ""

    # 美债供给/财政轨（财政部公开 API，免认证）——拉取失败静默跳过
    try:
        from app.flash.treasury import treasury_line as _tr_line
        treasury_line_text = f"- {_tr_line()}" if _tr_line() else ""
    except Exception:
        treasury_line_text = ""

    # 上次叙事状态（叙事切换概率的对比基准）——无历史记录则静默
    prev_narrative_text = ""
    try:
        prev_narrative_text = _format_prev_narrative()
    except Exception:
        pass

    return f"""【角色定义】
你目前是宏观交易信号过滤引擎。你的首要任务不是"给出答案"，而是"诚实地评估数据能支撑什么结论"。
核心原则：宁可不交易，不可用残缺数据做决策。

{_stale_block}## 第一部分：数据预检（必须优先执行）
### 1.1 当前数据快照
- 数据质量评估状态: {json.dumps(quality, ensure_ascii=False)}
- 当前市场时段: {clock['beijing_time']} 北京时间 | {clock_desc}
- 上次叙事: {prev_narrative_text or "（无历史诊断记录，本诊断将确立叙事基线）"}

【核心能源与避险】
- 布伦特原油: {_fmt_item(g('brent') or {})}
- 纽约原油: {_fmt_item(g('wti') or {})}
- 黄金现货(伦敦金): {_fmt_item(g('gold') or {})}
{cb_gold_line_text}
{treasury_line_text}

【全球风险资产】
- 纳指期货(NQ): {_fmt_item(g('nasdaq') or {})}
- 恒生科技指数: {_fmt_item(g('hstech') or {})}

【宏观定价锚与汇率】
- 美元指数(DXY): {_fmt_item(g('dxy') or {})}
- 离岸人民币(CNH): {_fmt_item(g('usdcnh') or {})}
- 美10年期国债收益率: {_fmt_item(g('us10y') or {})}
- 美2年期国债收益率: {_fmt_item(g('us2y') or {})}（政策利率预期锚）
- 美30年期国债收益率: {_fmt_item(g('us30y') or {})}（长端折现率锚）
- 美债10Y-2Y利差: {d.get('us_curve_10y2y_bp', 'N/A')}bp（日变化{d.get('us_curve_bp_change', 0):+.1f}bp，走平=加息预期升温）
- VIX恐慌指数: {_fmt_item(g('vix') or {})}

【工业需求与交叉验证】
- COMEX白银: {_fmt_item(g('silver') or {})}
- COMEX铜: {_fmt_item(g('copper') or {})}
- 伦铜(LME): {_fmt_item(g('lme_copper') or {})}
- 美铜溢价: {d.get('copper_premium_pct', '未知')}%（>5% 时美铜涨跌含关税/库存成分，不可直接当"全球需求"读）

【国内增量数据】
- 富时A50期货: {_fmt_item(g('a50') or {})}
- 中国10年期国债收益率: {_fmt_item(g('cn10y') or {})}

【前置宏观比率(极高参考价值)】
- 金银比: {d.get('gold_silver_ratio', '未知')} (避险/工业情绪，>80极度恐慌)
- 铜金比: {d.get('copper_gold_ratio', '未知')} (经济动能/避险，越小越衰退)
- 铜油比: {d.get('copper_oil_ratio', '未知')} (需求/供给博弈)

### 1.2 盘面实况 (ETF)
{_format_holdings_for_llm(holdings, holdings_text)}

{_internal_context()}
{_calendar_context(2)}

## 第二部分：核心诊断逻辑
### 2.1 盘面交叉验证
- 若存在盘面数据，验证新闻逻辑与盘面表现是否一致；否则降级为"逻辑自洽性检验"。
- 【强制反身性校验】：若新闻利多但盘面放量滞涨/高开低走，或新闻利空但盘面缩量抗跌/低开高走，
  必须触发"主力逻辑切换"警报，并在输出中标注 dominant_narrative 的 fragility 为"极高"。

### 2.2 原油-黄金相关性诊断（优先级最高）
- 步骤1：计算日内相关性方向与相对强弱（原油大跌 + 黄金涨/平/显著抗跌 = D状态）。
- 步骤2：D状态成因诊断（核心！）：
  - D1(供给驱动)：地缘缓和/增产导致油价跌。验证：铜价企稳或上涨，铜金比上升，VIX未飙升。
  - D2(衰退驱动)：需求崩塌导致油价跌。验证：铜价同步暴跌，铜金比骤降，金银比飙升，VIX异常走高。
- 步骤3：极端走势校验（价格与日内高低点的关系：贴低点=抛压未释放；大幅回收=买盘承接）。
- 步骤4：D状态下的美元与风险资产确认（需纳指/恒科/美债表现）。
- 步骤5：通胀-政策视角（★ 沃什关注通胀，油价为核心观测变量）：
  油价↑ → 通胀预期↑ → 美联储鹰派风险 → 实际利率↑（压制黄金/科技成长）；
  油价跌 + 收益率↑ + 铜跌 → 「紧缩-衰退」过渡标签（政策收紧压制需求），对政策风险保持高敏感。

### 2.3 D状态专属规则（强制遵守）
- ❌ 严禁基于"协议达成"逻辑推荐做空黄金。
- ❌ 严禁基于"油价暴跌"逻辑推荐抄底油气ETF。
- ✅ D1(供给驱动)下允许：科技ETF（成本下降）、黄金ETF（独立支撑）。
- ⚠️ 军工ETF与海外冲突联动弱（驱动力是国防政策/军贸订单），不得仅因海外地缘冲突推荐军工。
- ❌ D2(衰退驱动)下严禁：科技ETF、宽基ETF（盈利预期恶化）。
- **协议分级**：临时协议/口头缓和→仅降风险溢价，仍严禁做空黄金；永久协议/制裁解除→可重估地缘溢价但仍须央行购金验证；协议破裂→上调黄金目标位、严禁做空。无法判断按"临时"保守处理。
- ✅ D2(衰退驱动)下允许：国债ETF、黄金ETF、短融ETF。

### 2.4 事件簇分析
- 1个事件：禁止创建多情景，仅单线推演。
- 2-3个事件：最多2个情景，含冲突检测。
- 4个以上：最多3个情景，优先级排序。

## 第三部分：持仓映射规则
- 必须在以下持仓中选：
{holdings_text}
- 必须通过传导链检验：事件 → 宏观变量 → 行业/资产 → 对应ETF。

## 输入事件簇
{flash_text}

请严格按以下 JSON 格式输出：
{{
  "diagnostic_status": {{
    "data_quality": "{quality['data_quality']}",
    "missing_items": {json.dumps(quality['missing_items'], ensure_ascii=False)},
    "activated_steps": {json.dumps(quality['activated_steps'], ensure_ascii=False)},
    "aborted_steps": {json.dumps(quality['aborted_steps'], ensure_ascii=False)},
    "overall_confidence": "{quality['overall_confidence']}"
  }},
  "correlation_diagnosis": {{
    "oil_direction": "string",
    "gold_direction": "string",
    "correlation_state": "正相关/负相关/D状态/无法判断",
    "d_state_type": "D1供给驱动/D2衰退驱动/不适用/无法判断",
    "dollar_confirmation": "string",
    "risk_asset_confirmation": "string",
    "current_phase": "A/B/C/D/无法判断"
  }},
  "market_mood": "string",
  "uncertainty_level": "高/中/低",
  "dominant_narrative": {{"narrative": "string", "fragility": "string", "conflicting_signals": ["string"],
    "narrative_shift_probability": "0-100整数（相对上次叙事的切换概率；-1表示无上次记录）",
    "narrative_shift_target": "string（若切换最可能的新叙事名，不切换则与 narrative 相同）"}},
  "scenarios": [
    {{"scenario_name": "string（**当日叙事假设**：描述今天市场可能的走向，不是对未来 N 日的预测概率；系统另有 scenario_watch 推演记分卡，二者不要混为一谈）", "generation_rule": "单事件推演/多事件推演",
      "probability_qualitative": "string", "probability_numeric": "0-100整数，**所有情景之和必须等于100**（如 60/30/10）。若给不出可信数字，全部留 null —— 允许不填，但不允许给一组和不为 100 的数字",
      "assumptions": ["string"], "oil_path": "string",
      "affected_etfs": ["string"], "action_if_confirmed": "string", "trigger_to_watch": "string"}}
  ],
  "top_events": [
    {{"cluster_name": "string", "time_sensitivity_level": "紧急/中等/背景", "time_sensitive": "boolean",
      "value_score": "number (1-10)", "oil_impact": "string",
      "transmission_chain": "string (事件->宏观变量->行业逻辑->具体ETF)",
      "transmission_confidence": "强/中/弱", "action": "加仓/减仓/调仓/观望/埋伏/无法判断",
      "target": "string (从持仓列表选，无法映射填'无对应持仓')",
      "urgency": "即刻/本周/观察/中长期", "why": "string",
      "market_validation": "string", "risk": "string"}}
  ],
  "daily_strategy": {{
    "overall_position": "string", "max_position_confidence": "高/中/低/不可操作",
    "core_logic": "string", "pre_market_checklist": ["string"],
    "key_risks": ["string"], "do_not_touch": ["string"]
  }},
  "d_state_compliance": {{
    "is_d_state": "boolean", "d_state_type": "D1供给驱动/D2衰退驱动/不适用",
    "gold_short_recommended": "boolean", "oil_bottom_fishing_recommended": "boolean",
    "tech_recommended_in_d2": "boolean", "allowed_recommendations_used": ["string"],
    "compliance_note": "string (说明如何遵守2.3规则，特别是D1/D2的区分)"
  }}
}}"""


def analyze_with_llm(clusters: list, panel: dict, holdings: list, holdings_text: str) -> dict:
    """
    诊断流入口：评估数据质量 → 构建 prompt → JSON 模式调用。
    未配置 LLM / 调用失败 → 返回带 degraded 标记的占位结果。
    """
    quality = rules.evaluate_data_quality(panel, holdings)
    blocked = llm_blocked_reason()
    if blocked:
        return {"degraded": "no_llm", "market_mood": blocked,
                "top_events": [], "diagnostic_status": quality}
    prompt = build_diagnosis_prompt(clusters, panel, holdings, quality, holdings_text)
    result = _call_json(
        """你是冷酷的原油宏观交易员。当前一切以油价为核心——油价是美联储沃什通胀政策的核心观测变量，油价方向决定通胀/政策/利率的定价权重。对无价值信息要毫不留情。

【数据真实性铁律 — 违反将导致严重亏损】
1. 只能使用输入数据中的具体数值。禁止编造任何价格、涨跌幅、概率、历史事件或数据发布时间。
2. 某项数据缺失（如VIX、央行购金量不可用）时，必须在该字段输出"数据缺失"/"N/A"，禁止基于假设继续推理。
3. 对某个判断置信度低于60%时，必须标注"低置信度"，并将对应 action 降级为"观望"。
4. 禁止使用"通常/历史上/一般"等模糊表述，必须基于本次输入的具体数据做因果推导。
5. support/resistance 必须基于输入当前价格和日内高低计算，禁止凭空捏造点位。

必须输出合法JSON。""",
        prompt, temperature=0.1)
    if not result:
        return {"degraded": "llm_failed", "market_mood": "未知",
                "top_events": [], "diagnostic_status": quality}
    result["_model"] = LLM_MODEL
    # ★ 2026-11-07：情景概率强制归一（Σ=100）。详见 normalize_scenario_probs 注释。
    normalize_scenario_probs(result)
    return result


def normalize_scenario_probs(analysis: dict) -> dict:
    """把 `scenarios[].probability_numeric` 强制归一到 **Σ=100**（原地修改）。

    ★★ 2026-11-07（用户采纳评估建议；对照「四分类账 Σp=1」需求）：
      提示词原文写的是「所有情景之和在 85-115 之间即可（**不必严格等于 100**）」
      —— 一份概率账连加总为 100 都不要求，等于**主动放弃归一性**，
      之后拿它做任何校准（Brier / 分布漂移审计 / 与"事后哪个情景兑现"对账）都无效。
      而且实测该字段**代码里从未被读取**（`wechat.py` 与 `_prev_digest` 只用
      `probability_qualitative`）⇒ "LLM 认真填、没人用"的死字段。

    处置原则（**不强迫编造**）：
      · 所有情景都给了正数 ⇒ 按比例缩放到 100，原始值留在 `probability_numeric_raw`
        便于追溯；信息写进 `_scenario_prob`（会随 output_json 一起落库）。
      · 任一情景缺失/非数字/≤0 ⇒ **整体不归一**，记 `normalized=False` + 原因。
        **绝不拿 0 顶上** —— 0 会被下游读成"这个情景不可能"，而实际含义是"没说"。
        这与项目「缺数据填 None 不填 0」是同一条纪律（`_market_avg_change_pct` 等）。

    ⚠️ 归一化不改变 LLM 的**相对**判断（60/30 还是 60/30），只修正量纲，
       所以不会把一个模型输出变成另一个结论。
    """
    scens = analysis.get("scenarios")
    if not isinstance(scens, list) or not scens:
        return analysis

    vals = []
    ok = True
    for s in scens:
        v = s.get("probability_numeric")
        if isinstance(v, bool):          # bool 是 int 子类，必须单独挡掉
            ok = False
            break
        if isinstance(v, str):
            try:
                v = float(v.strip().rstrip("%"))
            except (TypeError, ValueError):
                ok = False
                break
        if not isinstance(v, (int, float)) or v <= 0:
            ok = False
            break
        vals.append(float(v))

    if not ok or not vals:
        analysis["_scenario_prob"] = {
            "normalized": False, "sum": None,
            "invalid": "情景概率缺失或非正数（不归一，也不拿 0 顶替）",
        }
        return analysis

    total = sum(vals)
    dev = total - 100.0
    if abs(dev) <= 0.5:                  # 加总已在容差内，不缩放
        # ★ 但**必须把解析后的数值写回**：LLM 常返回 "70%" / "30" 这类字符串，
        #   不写回就等于把字符串原样落库，下游 `s.get("probability_numeric")`
        #   拿到的是 `"70%"` 而不是 70（实测踩到）。
        for s, v in zip(scens, vals):
            raw = s.get("probability_numeric")
            if not isinstance(raw, (int, float)) or isinstance(raw, bool):
                s["probability_numeric_raw"] = raw
                s["probability_numeric"] = v
        analysis["_scenario_prob"] = {"normalized": False,
                                      "sum": round(total, 2), "dev": round(dev, 2)}
        return analysis

    scaled = [round(v / total * 100, 1) for v in vals]
    # 末位补齐四舍五入的残差，保证 Σ 精确回到 100.0
    if scaled:
        scaled[-1] = round(scaled[-1] + (100.0 - sum(scaled)), 1)
    for s, v in zip(scens, scaled):
        s["probability_numeric_raw"] = s.get("probability_numeric")
        s["probability_numeric"] = v
    analysis["_scenario_prob"] = {
        "normalized": True,
        "sum_raw": round(total, 2), "dev_raw": round(dev, 2),
        "sum": round(sum(scaled), 1),
    }
    return analysis


def strip_d_state_violations(analysis: dict) -> list:
    """
    D 状态合规的代码层审查（LLM 自报违规 → 强制剔除）。
    只清洗 top_events（与原项目一致）。返回被剔除的描述列表。
    """
    removed = []
    comp = analysis.get("d_state_compliance") or {}
    events = analysis.get("top_events") or []

    def _strip(pred, label):
        nonlocal events
        bad = [e for e in events if pred(e)]
        if bad:
            removed.append(label)
            events = [e for e in events if not pred(e)]

    if comp.get("gold_short_recommended"):
        _strip(lambda e: "黄金ETF" in (e.get("target") or "") and e.get("action") == "减仓",
               "违规做空黄金建议已剔除")
    if comp.get("oil_bottom_fishing_recommended"):
        _strip(lambda e: "标普油气ETF" in (e.get("target") or "") and e.get("action") in ("加仓", "埋伏"),
               "违规抄底油气建议已剔除")
    analysis["top_events"] = events
    return removed


# ================================================================
#  五、复盘流（三段式）+ 结构化信号提取
# ================================================================

_PHASE_SKILLS = {
    "premarket": get_premarket_skill,
    "lunchbreak": get_midmarket_skill,
    "postmarket": get_postmarket_skill,
}
_PHASE_TITLES = {
    "premarket": "📅 A股盘前策略", "lunchbreak": "☀️ A股午盘策略", "postmarket": "📊 A股盘后复盘",
}


def format_user_holdings() -> str:
    """用户个股持仓（全部用户合并）+ 当日实时价格/涨跌幅 → 提示词文本。
    供盘前/午盘/盘后 LLM 做『持仓影响点评』；不参与 ETF 信号体系。
    附带涨跌幅让点评从“行业相关”升级到“已跌 x%，事件是否已被定价”。
    行情一次批量请求（腾讯单请求上限内）；失败降级为无行情的基础格式。
    """
    try:
        # ★ 2026-09-17：多用户表 —— 此前全表读会让 LLM 点评串入**别的账号**
        #   的持仓（甚至把别人的成本价当成本部署用户的）。
        from app.portfolio_scope import portfolio_where as _pf_where
        _w, _p = _pf_where()
        rows = db.fetch(
            f"SELECT code, name, MIN(cost) AS cost FROM user_portfolio {_w} "
            f"GROUP BY code, name ORDER BY name", _p)
    except Exception as e:
        print(f"[llm] 读取用户持仓失败: {e}")
        return ""
    if not rows:
        return ""
    # 批量拉当日行情（非交易时段返回最近收盘价，涨跌幅为最近交易日全天涨跌）
    quotes = {}
    try:
        from app.tencent import get_stocks_batch
        for info in get_stocks_batch([r["code"] for r in rows[:20]]):
            quotes[info["code"]] = info
    except Exception as e:
        print(f"[llm] 持仓实时行情获取失败（降级为无行情输出）: {e}")
    lines = []
    for r in rows:
        s = f"- {r['name']}({r['code']})"
        if r.get("cost"):
            s += f" 成本{r['cost']}"
        q = quotes.get(r["code"])
        if q and q.get("price"):
            sign = "+" if q["change_pct"] >= 0 else ""
            s += f" | 现价 {q['price']} 涨跌 {sign}{q['change_pct']}%"
            # ★ 2026-09-23：补「昨收 + 日内高/低 + 现价距日内高」——此前只有"现价+涨跌幅"，
            #   LLM 无法区分"平走"与"冲高回落"（用户已套的体感正来自后者）。
            hi, lo, prev = q.get("high"), q.get("low"), q.get("prev_close")
            if hi and lo:
                try:
                    off = (float(q["price"]) / float(hi) - 1) * 100
                    s += (f" | 昨收 {prev} | 日内 高{hi} 低{lo}"
                          f"（现价距日内高 {off:+.2f}%）")
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
        lines.append(s)
    return "## 用户持仓\n" + "\n".join(lines) + "\n"


def build_review_prompt(phase: str, clusters: list, panel: dict, holdings: list,
                        holdings_text: str, core_etfs: list, hours: int) -> str:
    """复盘流 prompt（事件链 + 宏观锚定 + ETF + 内部状态 + 核心技能 + 阶段技能）。"""
    history = store.load_macro_history()
    macro_text = format_macro_snapshot(panel, history)
    # 央行购金（黄金"货币轨"，结构性买盘）——拉取失败静默跳过
    try:
        from app.flash.cb_gold import cb_gold_line as _cb_line
        cb_gold_text = f"## 央行购金（黄金货币轨）\n{_cb_line()}\n" if _cb_line() else ""
    except Exception:
        cb_gold_text = ""

    # 美债供给/财政轨（财政部公开 API，免认证）——拉取失败静默跳过
    try:
        from app.flash.treasury import treasury_line as _tr_line
        treasury_text = f"## 美债供给/财政轨\n{_tr_line()}\n" if _tr_line() else ""
    except Exception:
        treasury_text = ""

    # 上次叙事状态（复盘"情景概率更新/核心叙事修正"的对比基准）
    prev_review_text = ""
    try:
        prev_review_text = _format_prev_narrative()
    except Exception:
        pass
    cluster_text = format_cluster_text(clusters)
    etf_list = format_etf_list(holdings, core_etfs)
    etf_perf = format_etf_performance(holdings)
    etf_hist = format_etf_history(7)
    yesterday = store.load_etf_close()
    yest_text = ""
    if yesterday.get("holdings"):
        top = "，".join(f"{h['name']} {h['changeStr']}%" for h in yesterday["holdings"][:5])
        yest_text = f"\n昨日收盘ETF参考：{top}\n"
    role_desc = {
        "premarket": "A股即将开盘。以下是最近 24 小时已推送的事件链。",
        "lunchbreak": "A股上午收盘，下午即将开盘。以下是最近 6 小时的事件链。",
        "postmarket": "A股已收盘。以下是今日已推送的事件簇。",
    }[phase]
    perf_section = f"## ETF实际表现\n{etf_perf}\n\n" if phase != "premarket" else ""
    output_style = ("请用简练的Markdown输出，包含 emoji 增强可读性。" if phase != "postmarket"
                    else "请用简练的Markdown输出，必须体现复盘性质（逐条比对、验证逻辑），而非泛泛总结。")
    user_holdings = format_user_holdings()
    # ★ 2026-09-23：A 股大盘近期状态（状态序列 + 沪深300 近5日含高低 + 宽度）
    try:
        a_share_context = format_a_share_context()
    except Exception as _e:
        print(f"[llm] A股大盘段构造失败（跳过）: {_e}")
        a_share_context = ""
    # ★ 2026-11-01：当前已挂信号（LLM 此前完全看不到，导致 36% 的拒绝是"重复方向/超额"）
    try:
        active_sigs = format_active_signals()
    except Exception as _e:
        print(f"[llm] 当前信号段构造失败（跳过）: {_e}")
        active_sigs = ""
    holdings_note = ""
    if user_holdings:
        holdings_note = ("\n【持仓影响点评要求】若事件链或宏观信息与持仓个股所属行业/题材明确相关，"
                         "请用『⚡ 对您的持仓影响』小节逐只点评（只点评有明确关联的，最多 3 只）；"
                         "点评时须结合持仓的当日涨跌幅判断事件影响是否已被定价（如利空但已先跌、利好但未涨），"
                         "盘前时段给出的是最近交易日涨跌，请注明；"
                         "无关联则写『今日事件与持仓无明显直接关联』。"
                         "严禁臆测个股业务与事件的关联，严禁对个股给出买卖指令，个股点评不得进入信号 JSON。\n")
    return f"""【角色定义】
你是宏观交易策略复盘与决策引擎。当前时间为北京时间，{role_desc}

## 事件链
{cluster_text}

## 当前全球宏观锚定物
{macro_text}
{cb_gold_text}
{treasury_text}
- 上次叙事: {prev_review_text or "（无历史诊断记录）"}
{yest_text}
{etf_hist}
{etf_list}

{perf_section}{_internal_context()}{a_share_context}{active_sigs}
{_calendar_context(3)}{user_holdings}{holdings_note}
{get_core_skill()}

{_PHASE_SKILLS[phase]()}

{output_style}"""


def run_review_llm(phase: str, clusters: list, panel: dict, holdings: list,
                   holdings_text: str, core_etfs: list, hours: int) -> tuple:
    """
    复盘流入口：(markdown, signals, model)。
    【修复原项目缺陷】信号不再用正则从 Markdown 抓数字，而是要求 LLM 在报告末尾
    输出 ```json 信号块，这里只做解析和字段校验。
    """
    blocked = llm_blocked_reason()
    if blocked:
        return (f"LLM 暂不可用：{blocked}。", [], "")
    prompt = build_review_prompt(phase, clusters, panel, holdings, holdings_text, core_etfs, hours)
    md = call_llm(
        "你是A股宏观策略复盘专家，输出简洁、专业的Markdown格式。必须基于给定数据推理，不编造信息。",
        prompt, temperature=0.3)
    if not md:
        return ("LLM 分析暂时不可用，请稍后重试。", [], LLM_MODEL)
    signals = extract_structured_signals(md)
    # 剥离末尾的 ```json 信号块（信号已单独解析入库，落盘/推送/前端展示不再暴露原始 JSON）
    clean_md = _JSON_BLOCK_RE.sub("", md).rstrip()
    # ★ 2026-11-01：剥块后 `## N、具体交易信号` 只剩空壳 ⇒ 回填成人可读列表。
    #   没有这一步，企微推送里那一节就是**空白标题**（10-30 盘前/午盘实测如此）。
    clean_md = _fill_signal_section(clean_md, signals)
    return clean_md, signals, LLM_MODEL


_JSON_BLOCK_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)


def extract_structured_signals(markdown: str) -> list:
    """
    从复盘 Markdown 中提取 ```json {"signals":[...]} 块并校验。
    校验失败/无块 → 空列表（绝不猜测）。信号只保留通过校验的字段。
    """
    blocks = _JSON_BLOCK_RE.findall(markdown)
    if not blocks:
        return []
    try:
        data = json.loads(blocks[-1])    # 取最后一个块（报告末尾的信号块）
    except json.JSONDecodeError:
        return []
    raw = data.get("signals")
    if not isinstance(raw, list):
        return []
    out = []
    for s in raw:
        try:
            etf = str(s.get("etfName", "")).strip()
            direction = s.get("direction")
            support = float(s.get("support"))
            resistance = float(s.get("resistance"))
            if not etf or direction not in ("long", "short"):
                continue
            if support <= 0 or resistance <= 0 or support >= resistance:
                continue
            out.append({
                "etfName": etf,
                "direction": direction,
                "support": support,
                "resistance": resistance,
                "timeframe": str(s.get("timeframe", ""))[:20],
                "confidence": str(s.get("confidence", ""))[:2],
                "entry_condition": str(s.get("entry_condition", ""))[:200],
                "invalidation": str(s.get("invalidation", ""))[:200],
                "position_sizing": str(s.get("position_sizing", ""))[:10],
                "reasoning": str(s.get("reasoning", ""))[:200],
            })
        except (TypeError, ValueError):
            continue
    return out[:5]   # 最多 5 个，防 LLM 超发


# ================================================================
#  「具体交易信号」小节回填（2026-11-01）
# ================================================================
# ★★ 问题（用户报「交易信号 etf 格式在企微里是空白的」）：
#   `_SIGNAL_SCHEMA_HINT` 要求 LLM 把信号写在**报告末尾的 ```json 块**里，
#   而 `run_review_llm` 用 `_JSON_BLOCK_RE.sub("", md)` 把它整块剥掉
#   ⇒ 正文里只剩 `## N、具体交易信号` 标题 + 一串空行 ⇒ 企微推送那一节**完全空白**。
#   实测 2026-10-30：盘前 `## 五`、午盘 `## 六` 下方均为 3~4 个空行；
#   而 10-29 有内容，是因为那天 LLM 输出了空数组 + 文字说明（属偶然）。
#
# ★ 为什么在这里回填而不是让 LLM 别输出 json：
#   json 块是**结构化入库的唯一来源**（`extract_structured_signals` → 状态机 → 推送），
#   不能为了正文好看而放弃它。剥块是对的，缺的是"剥完补一段人可读的"。
#
# ★ 标题序号不固定（盘前「五」、午盘「六」）⇒ 用汉字数字通配；
#   盘后按设计不要求该节（`get_postmarket_skill` 明写）⇒ 找不到标题就原样返回。
_SIGNAL_SECTION_RE = re.compile(
    r"(##\s*[一二三四五六七八九十]+、\s*具体交易信号\s*\n)"
    r"([\s\S]*?)"
    r"(?=\n-{3,}[ \t]*\n|\n#{2,3}\s|\Z)")

_DIR_CN = {"long": "做多", "short": "做空"}


def _render_signals_md(signals: list) -> str:
    """把结构化信号渲染成**手机友好**的列表（不用宽表格：企微里要横向滚动）。"""
    if not signals:
        return ("（本次无信号：给出的 ETF 中未出现满足条件的入场点。"
                "空仓等待也是一种决策。）")
    lines = []
    for i, s in enumerate(signals, 1):
        d = _DIR_CN.get(s.get("direction"), s.get("direction") or "")
        lines.append(f"**{i}. {s.get('etfName') or '?'}**（{d}）")
        lines.append(f"- 支撑 {s.get('support')} ／ 阻力 {s.get('resistance')}")
        meta = "｜".join(x for x in (
            s.get("timeframe"),
            s.get("confidence") and f"置信 {s['confidence']}",
            s.get("position_sizing")) if x)
        if meta:
            lines.append(f"- {meta}")
        if s.get("entry_condition"):
            lines.append(f"- 触发：{s['entry_condition']}")
        if s.get("invalidation"):
            lines.append(f"- 失效：{s['invalidation']}")
        if s.get("reasoning"):
            lines.append(f"- 理由：{s['reasoning']}")
        lines.append("")
    return "\n".join(lines).rstrip()


def _fill_signal_section(md: str, signals: list) -> str:
    """把 `## N、具体交易信号` 下的空壳替换为渲染后的列表。

    ★ 任何异常都原样返回（回填只是展示优化，绝不因为它失败而影响推送）。
    ★ 原段落里若有 `---` 分隔线，保留回去——否则 `## 六` 的内容会和 `## 七`
      贴在一起（2026-11-01 用例验证时发现的）。
    """
    try:
        m = _SIGNAL_SECTION_RE.search(md)
        if not m:
            return md
        tail = "\n---\n" if "---" in m.group(2) else ""
        return (md[:m.start()] + f"{m.group(1)}\n{_render_signals_md(signals)}\n{tail}"
                + md[m.end():])
    except Exception as e:
        print(f"[llm] 信号小节回填失败（保留原文）: {e}")
        return md
