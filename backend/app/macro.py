"""
================================================================================
【文件作用】宏观数据源 + 规则引擎（全球+国内面板 → 标签 → 今日方向分）
================================================================================

数据来源：新浪财经公开行情接口（hq.sinajs.cn），一次请求抓全部品种。
  全球：布伦特/WTI原油、COMEX金银铜、美债2Y/10Y/30Y、纳指期货、日经、恒生科技、
        美元指数、离岸人民币、VIX
  国内：富时A50期货、中国10年期国债、在岸人民币、螺纹钢/铁矿石主连（黑色系）
        （以上国内代码均经实抓验证）

规则引擎：把面板数据按「配置表」逐条评估，输出结构化标签 + 分组加权方向分。
  设计原则（详见规则表）：
  - 每条规则 = 一个可说清传导逻辑的假设
  - 阈值优先用变化率（自我归一），少数用水平值（VIX 等有真实分界线）
  - 三态输出（偏多/中性/偏空），留中性带防噪声
  - 规则是数据不是代码：可调、可版本化、可归因
  - 规则输出叫「参考标签」，回测校准后才配叫「信号」

⚠️ 方向分不进个股评分，只与市场温度并列展示（避免顺周期、保留可解释性）。

对外函数：
  get_macro_panel()    抓取并解析宏观面板（含衍生比率）
  evaluate_rules()     规则引擎：面板 → 触发规则列表 + 分组得分
  get_macro_snapshot() 一份 LLM-ready 的完整快照（面板+标签+方向+市场温度）
================================================================================
"""

import hashlib
import json
import os
import requests
import time
# ★ 2026-09-25：补 typing（项目铁律③：生产 Python 3.9，禁用 PEP 604 的 `str | None`，
#   用 `Optional[X]`）。⚠️ 此前本文件没用过 Optional，导出 `_safe_sentiment() -> Optional[dict]`
#   时遗漏 import ⇒ 定义期即抛 NameError ⇒ **整个 macro.py 加载失败**，而 `py_compile` 只查
#   语法不查名字，**发现不了** ⇒ 必须靠真实 import 的测试兜住。
from typing import Optional
import threading
from datetime import date, datetime, timedelta, timezone

_session = requests.Session()
# 新浪 2022 起强制校验 Referer，不带会被拒
_session.headers.update({
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://finance.sina.com.cn",
})

_SINA_URL = "https://hq.sinajs.cn/list="

# ── 缓存（与 tencent.py / eastmoney.py 同风格）──
_cache_lock = threading.Lock()
_cache = {}          # {"key": {"data":..., "ts":...}}
TTL_QUOTES = 60      # 行情面板 60 秒
TTL_SNAPSHOT = 60    # 快照 60 秒

# ================================================================
#  一、行情面板
# ================================================================

# 新浪代码 → 面板键。解析器族：hf=外盘期货, nf=国内期货, bd=国债, fx=汇率,
# hk=港股指数, dxy=美元指数, gb=美股ETF
_SINA_SYMBOLS = [
    "hf_OIL", "hf_CL", "hf_GC", "hf_XAU", "hf_SI", "hf_HG",       # 油/金/银/铜
    "hf_CAD",                                                     # ★ 2026-11-16：伦铜(LME)
    "hf_NQ", "hf_NK", "rt_hkHSTECH",                               # 纳指/日经/恒科
    "globalbd_us2yt", "globalbd_us10yt", "globalbd_us30yt",        # 美债 2Y/10Y/30Y
    "globalbd_cn10yt",                                             # 中国国债
    "DINIW", "fx_susdcnh", "fx_susdcny",                           # 美元/离岸/在岸人民币
    "hf_VX", "gb_gld",                                             # VIX / GLD ETF
    "hf_CHA50CFD", "nf_RB0", "nf_I0",                              # A50 / 螺纹 / 铁矿
    # ★ 2026-09-25（用户需求）：**美股现货 + 中概** —— 补上"外围"里缺的一块。
    #   ⚠️ 与已有的 `hf_NQ`（纳指**期货**）**语义不同**：期货含预期/可 24h 交易，
    #     现货是"已实现"的收盘结果 ⇒ 两者都要，UI 上必须标注区分（别混为一个"纳指"）。
    #   ⚠️ 中国金龙指数是**中概股的正统口径**（比 KWEB/FXI 等 ETF 更标准）；
    #     注意新浪下 `gb_hxc` 是另一只股票（HXC），**指数必须写 `gb_$hxc`**（实测确认）。
    "gb_dji", "gb_inx", "gb_ixic", "gb_$hxc",
    # ★ 2026-10-23（用户 10-22 复盘）：费城半导体指数（SOX）—— AI 硬件主线的外部锚。
    #   实测新浪 `gb_$sox` 返回「费交所半导体股指数」（10-23 01:26 报 10800.58 / -6.13%）。
    "gb_$sox",
]

# 面板键 → (新浪代码, 解析族)
# 各族字段布局（均经实抓验证）：
#   hf_*:  [0]最新 [7]昨结 [4]高 [5]低 [12]日期 [6]时间
#   nf_*:  [8]最新 [10]昨结 [3]高 [4]低 [17]日期 [1]时间
#   bd_*:  [3]最新 [2]昨收 [4]高 [5]低 [12]日期 [13]时间
#   fx_*:  [8]最新 [3]昨收 [6]高 [7]低 [17]日期 [0]时间
#   rt_hk: [6]最新 [3]昨收 [4]高 [5]低 [17]日期 [18]时间
#   DINIW: [1]最新 [3]昨收 [6]高 [7]低 [10]日期 [0]时间
#   gb_*:  [1]最新 [26]昨收 [6]高 [7]低 [25]时间
_PANEL_MAP = {
    "brent":    ("hf_OIL", "hf"),
    "wti":      ("hf_CL", "hf"),
    # ⚠️ `gold` / `gold_spot` **2026-11-04 已移出本表**：用户要求"黄金改用东财 122.XAU（现货）"。
    #   为什么必须移出而不是"留作新浪源、东财兜底"：新浪恢复后 `hf_GC`（COMEX **期货** 3938）
    #   会重新覆盖 `122.XAU`（**现货** 3930）⇒ 同一个键在两种口径间来回跳，
    #   而面板上只显示"黄金"三个字 —— 没人看得出今天这个是期货还是现货。
    #
    # ★★ 2026-11-04 当天实测补丁（同日第二次修）：单一来源**当场就挂了一次** ——
    #   日批里 `[macro] 东财备用源失败: Expecting value: line 1 column 1 (char 0)`
    #   ⇒ `仍无数据的项: ['gold','gold_spot','kospi']`，黄金直接空白。
    #   根因是我把兜底也一起删了，而东财 `ulist` 本身会不稳定（返回非 JSON）。
    #   ⇒ 正确做法：**兜底到同口径的现货源**，而不是"干脆不要兜底"。
    #     腾讯 `hf_XAU` = 伦敦金现货，与 `122.XAU` 同一个东西（不是期货 `hf_GC`）
    #     ⇒ 已加进 `_TX_MAP`，且 `_fallback_panel` 的顺序是**腾讯 → 东财 → FRED**，
    #       腾讯成功时压根不会走东财。
    "silver":   ("hf_SI", "hf"),
    # ★★ 2026-11-16（用户："按你建议来"）：美铜（COMEX，**美分/磅**，见下方归一化）
    "copper":   ("hf_HG", "hf"),
    # ★★ 2026-11-16：**伦铜（LME，美元/吨）** 与美铜并列。
    #   【为什么两个都要】全球铜定价看 LME；COMEX 受美国关税/库存/挤仓扰动，
    #     用它单独代表"全球需求"会失真（2025 年起美铜对伦铜长期溢价）。
    #   【为什么单位不统一】LME 的标准报价就是**美元/吨**（13303），
    #     强行折成磅会让"13303"这个界面上常见的数消失、读数反而难核对。
    #     ⇒ 美铜归一化到美元/磅（6.13），伦铜保持美元/吨，两者各自是行业惯例；
    #       需要横向比较时用派生 `copper_premium_pct`（已折算成同一单位）。
    "lme_copper": ("hf_CAD", "hf"),
    "nasdaq":   ("hf_NQ", "hf"),
    "nikkei":   ("hf_NK", "hf"),
    "hstech":   ("rt_hkHSTECH", "hk"),
    "us2y":     ("globalbd_us2yt", "bd"),   # 对政策利率最敏感→加息预期
    "us10y":    ("globalbd_us10yt", "bd"),
    "us30y":    ("globalbd_us30yt", "bd"),  # 长端折现率锚→高估值资产定价
    "cn10y":    ("globalbd_cn10yt", "bd"),
    "dxy":      ("DINIW", "dxy"),
    "usdcnh":   ("fx_susdcnh", "fx"),
    "usdcny":   ("fx_susdcny", "fx"),
    "vix":      ("hf_VX", "hf"),
    "gld":      ("gb_gld", "gb"),
    "a50":      ("hf_CHA50CFD", "hf"),
    "rebar":    ("nf_RB0", "nf"),       # 螺纹钢主连
    "iron":     ("nf_I0", "nf"),        # 铁矿石主连
    # ★ 2026-09-25（用户需求「中概/美股现货」）—— 4 个新品种，全部用 `gb` 族解析。
    #   ⚠️ 与 `nasdaq`（`hf_NQ` = 纳指**期货**）**语义不同**：
    #     期货 24h 交易、含预期；现货是"已实现的收盘结果" ⇒ **两者都要**，
    #     中文名必须带"现货/期货"后缀以免读者混为一谈（这是本项需求的核心价值）。
    #   ⚠️ 中国金龙指数必须写 `gb_$hxc`（`gb_hxc` 是另一只股票 HXC，实测混淆过）。
    "us_dji":   ("gb_dji", "gb"),       # 道琼斯（现货）
    "us_spx":   ("gb_inx", "gb"),       # 标普500（现货）
    "us_ixic":  ("gb_ixic", "gb"),      # 纳斯达克综合（现货）
    "cn_hxc":   ("gb_$hxc", "gb"),      # 纳斯达克中国金龙指数（中概正统口径）
    "sox":      ("gb_$sox", "gb"),      # 费城半导体指数（SOX，AI 硬件外部锚）
}


def _f(fields, idx):
    """安全取字段并转 float；缺失/非法返回 0。"""
    try:
        v = fields[idx] if idx < len(fields) else ""
        return float(v) if v not in ("", None) else 0.0
    except (ValueError, TypeError, IndexError):
        return 0.0


def _s(fields, idx):
    """安全取字符串字段。"""
    try:
        return fields[idx] if idx < len(fields) else ""
    except IndexError:
        return ""


def _fetch_sina(extra: Optional[list] = None) -> dict:
    """
    一次性抓取全部新浪代码，返回 {代码: 字段列表}。
    注意编码：新浪返回 GBK，必须用 r.content.decode('gbk')。
    ★ 2026-09-29（IM 基差）：`extra` 供**动态代码**使用 —— 股指期货合约码随月份变化，
      写不进模块级常量 `_SINA_SYMBOLS`；合并进同一次请求 ⇒ **零额外网络开销**。
    """
    try:
        codes = list(_SINA_SYMBOLS)
        for c in (extra or []):
            if c not in codes:
                codes.append(c)
        r = _session.get(_SINA_URL + ",".join(codes), timeout=10)
        text = r.content.decode("gbk", errors="replace")
        out = {}
        for line in text.strip().split("\n"):
            line = line.strip().rstrip(";")
            if '="' not in line:
                continue
            key = line.split("=")[0].replace("var hq_str_", "")
            val = line.split('"')[1] if '"' in line else ""
            if val:
                out[key] = val.split(",")
        return out
    except Exception as e:
        print(f"[macro] 新浪行情抓取失败: {e}")
        return {}


# ════════════════════════════════════════════════════════════════════════════
#  ★★ 2026-11-03（自有服务器上线）：**新浪对云服务器 IP 返回 Forbidden**
# ════════════════════════════════════════════════════════════════════════════
# 【现象】阿里云北京机房请求 `hq.sinajs.cn` 一律 `Forbidden`（http/https 都一样，
#   带完整 UA + Referer 也没用）；同一份代码在境外（Render 新加坡）正常
#   ⇒ 判定为**按 IP 段的封禁**，不是请求头问题（已实测排除）。
# 【后果】外盘面板 9 项全显示 `—`（规则引擎因此拿不到输入，标签恒为"中性"）。
# 【对策】新浪优先，缺哪项补哪项，三个备用源并行补齐（**只补缺失，不覆盖**）：
#   ① 腾讯 `qt.gtimg.cn`  —— hf_*（布伦特/WTI/黄金/白银/铜，逗号分隔）、
#                            us*.INX（道指/纳指/标普/金龙，`~` 分隔）、hk*（恒生科技）
#   ② 东财 `push2` —— A50 / 离岸人民币 / 美元指数 / 纳指期货 / **美债与中债收益率**
#        ⚠️ 收益率在 **`171` 市场**（`171.US10Y`），不是 `100`；见下方注释
#   ③ FRED `fredgraph.csv` —— 仅当东财也失败时兜底（国内常超时，超时设 6 秒）
# 【红线】宁可留 `—`，也不拿"看起来差不多"的数字顶上：
#   用 WTI 冒充布伦特、用国债期货价（106.5）冒充收益率（4.92%）都是错的。
_TX_MAP = {
    "brent": "hf_OIL", "wti": "hf_CL",
    # 腾讯与新浪的 `hf_*` 是**同一套代码**（实测 hf_OIL/hf_CL/hf_GC 均可）
    #   ⇒ 新浪被 IP 封后，这几个贵金属/有色品种可原样平移过来。
    # ★★ 2026-11-04（同日第二次修，见 `_PANEL_MAP` 上方长注释）：
    #   `gold` 兜底到 **`hf_XAU`（伦敦金现货）**，与主源 `122.XAU` **同口径**。
    #   ⚠️ 用的是 `hf_XAU` 而**不是** `hf_GC` —— 后者是 COMEX **期货**（差 8 美元左右），
    #      混进来就又是"同一键两种口径"的老问题。这一条是本次回归的教训：
    #      **删兜底要谨慎**，正确姿势是"换成同口径的兜底"，不是"不留兜底"。
    "gold": "hf_XAU", "gold_spot": "hf_XAU",
    "silver": "hf_SI", "copper": "hf_HG",
    "lme_copper": "hf_CAD",        # ★ 2026-11-16：伦铜，与新浪同一个代码
    "nasdaq": "hf_NQ",             # 日经/纳指**期货**（若腾讯有则不必走东财）
    "nikkei": "hf_NK",
    "us_dji": "usDJI", "us_ixic": "usIXIC", "us_spx": "us.INX",
    "cn_hxc": "usHXC", "hstech": "hkHSTECH",
}
_EM_MAP = {
    # ★★ 2026-11-04（实测两版分数差 25 分，根因就在这里）：
    #   `100.XIN9` = "富时中国A50" **现货指数**（-0.91%），夜间不交易；
    #   `104.CN00Y` = "A50期指当月连续" **期货**（+0.27%），有夜盘。
    #   规则 `a50_overnight` 的语义是"A50 **隔夜**走势（外资态度）"，
    #   用现货指数等于拿一个**不动/慢半拍**的值去判隔夜 ⇒ 触发方向都是错的。
    #   （实测差 1.2 个百分点，直接让"中国"分从 -2.9 变成 -24.9。）
    #   ⚠️ 与新浪 `hf_CHA50CFD` 保持**同口径（期货）**，境外/境内两套环境才对得上。
    "a50": "104.CN00Y",            # A50期指当月连续（期货，有夜盘）
    "usdcnh": "133.USDCNH",
    "dxy": "100.UDI",
    "nasdaq": "103.NQ00Y",         # 小型纳指当月连续（= 面板要的"纳指期货"）
    # ★ 2026-11-04（用户："少了个日经225，想把韩国指数也加上去"）：
    #   新浪原代码 `hf_NK`（日经**期货**）在服务器上取不到 ⇒ 改用东财**现货**指数。
    #   ⚠️ 语义差异如实说明：期货含预期、24h 交易；现货是已实现收盘。
    #     顶栏标签写「日经225」不加"期货"，避免读者误以为是期货口径。
    "nikkei": "100.N225",          # 日经225（现货指数）
    "kospi": "100.KS11",           # 韩国综合指数 KOSPI（现货）
    # ★★ 2026-11-04（用户给出 `quote.eastmoney.com/q/171.US10Y.html`）：
    #   **国债收益率在东财是 `171` 市场**，不是 `100`。
    #   我之前试 `100.US10Y` / `100.UST10Y` / `100.TNX` 全部返回空
    #   ⇒ 误判"东财没有收益率口径"，只好去接 FRED（国内还老超时）。
    #   实测 `171.US10Y` = 4.9393%，与 FRED 的 4.94 **完全一致**。
    #   ⚠️ 教训：找代码别看"猜"，看官方页 URL 里的市场号 —— 它是权威的。
    "us10y": "171.US10Y",          # 美国10年期国债**收益率**（不是期货价）
    "us2y": "171.US2Y",
    "us30y": "171.US30Y",
    "cn10y": "171.CN10Y",          # 中国10年期国债收益率
    # ★★ 2026-11-04（用户给出 `quote.eastmoney.com/q/122.XAU.html`，要求"替换现有黄金"）：
    #   **`122` 是贵金属市场号**，`XAU` = 伦敦金现货（f14 名称"黄金/美元"）。
    #   实测 3930.17 / -0.42% / 昨收 3946.63，与 `hf_XAU` 基本一致，但是**实时且稳定**。
    #   用它替掉原来的 `hf_GC`（COMEX **期货**）：两者差 8 美元左右，
    #   而面板上只写"黄金"⇒ 混用会让历史对比失真（期货含基差/展期）。
    "gold": "122.XAU",             # 伦敦金现货（面板"黄金"的唯一来源）
    "gold_spot": "122.XAU",        # 别名：与 gold 同源同值，保留键名兼容旧调用
    # ★ 2026-11-04：国内 IDC（阿里云）**整段被新浪封** ⇒ 黑色系原先恒缺，
    #   `black_demand`（螺纹+铁矿均值）长期不计分。东财有对应的**主连合约**：
    #   `113.rbm`=螺纹钢主连 2996(-0.2%)、`114.im`=铁矿石主连 676.5(+0.74%)
    #   —— 与新浪 `nf_RB0/nf_I0` 的数值**逐位一致**（实测同一天）。
    #   ⚠️ 代码是小写（`rbm`/`im`），不是 `RB0`/`I0`；大写试过无效。
    "rebar": "113.rbm",            # 螺纹钢主连（上期所）
    "iron": "114.im",              # 铁矿石主连（大商所）
    # ★★ 2026-11-04（用户给出 `quote.eastmoney.com/q/167.VIX.html`）：
    #   **`167` 市场 = 波动率指数**。实测 `167.VIX` 名称"VIX恐慌指数"20.96(-0.90%)，
    #   high/low/昨收齐全 —— 这是**真正的 VIX 指数**，之前缺的就是它。
    #   ⚠️ 别用 `107.VIXY/VXX/UVXY`（那是 ETF，数值 60+，与 VIX 20 不是一回事）；
    #     也别用腾讯 `usVIX`（僵尸数据：涨跌恒 0.00、时间戳停在 2026-09-14）。
    "vix": "167.VIX",
    "gld": "107.GLD",              # SPDR 黄金 ETF（107=美股；仅展示，不进规则）
    # ★ 2026-11-04（用户给出 `quote.eastmoney.com/gb/zsSOX.html`）：
    #   **费半在 `251` 市场**，不在 100/105/107（这三个我都试空过）。
    #   实测 `251.SOX` 名称"费城半导体指数"10656.99(+3.18%)，high/low/昨收齐全。
    #   ⚠️ 又一次印证：市场号只能从**官方页 HTML** 里挖，猜前缀几乎必错。
    "sox": "251.SOX",              # 费城半导体指数（仅展示，不进规则）
    # ⚠️⚠️ **没有** 在岸即期人民币（`usdcny`）—— 东财只有：
    #   `133.USDCNH` = 离岸即期、`120.USDCNYC` = **人民币中间价**（央行每日 9:15 一次）。
    #   实测同日：离岸 6.6694 / 中间价 6.7150 ⇒ 差 **-456 pips**，
    #   而规则 `cny_cnh_basis` 的正常区间是 **±100 pips 量级**。
    #   ⇒ 拿中间价冒充在岸会**直接把"价差正常"变成"价差极端"**，属于典型的
    #     "用看起来差不多的数字顶上"（本项目红线）。宁可留空。
}

# 新浪**完全没有**的面板项（不能塞进 `_PANEL_MAP`，否则等于伪造新浪代码）。
# 这些键只由备用源提供，但仍要参与"缺失探测"⇒ `get_panel` 里单独并入。
# ★ 2026-11-04：`gold`/`gold_spot` 也进来了 —— 新浪侧只有 `hf_GC`（期货），
#   与用户指定的现货口径不符 ⇒ 不用新浪；但**腾讯 `hf_XAU` 是现货**，可做同口径兜底
#   （当天东财挂过一次、黄金全空，才补的这条；见 `_PANEL_MAP` 上方长注释）。
_EXTRA_PANEL_KEYS = ("kospi", "gold", "gold_spot")
# ⚠️ 只取 us10y：它是**唯一进规则判定**的收益率（磨底清单「10Y < 5.0%」）。
#   us2y/us30y 只用于展示，为它们多发两次可能超时的请求不值得。
_FRED_MAP = {"us10y": "DGS10"}

_TX_SESSION = requests.Session()
_TX_SESSION.headers.update({"User-Agent": "Mozilla/5.0"})
_EM_URL = "http://push2.eastmoney.com/api/qt/ulist.np/get"
_FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="


def _tx_parse(code: str, val: str) -> Optional[dict]:
    """腾讯单条解析。⚠️ `hf_*` 是**逗号**分隔，其余（us*/hk*）是 **`~`** 分隔 —— 实测确认。"""
    if not val:
        return None
    if code.startswith("hf_"):
        f = val.split(",")
        price, hi, lo, prev = _f(f, 0), _f(f, 4), _f(f, 5), _f(f, 7)
        chg = (price / prev - 1) * 100 if prev else 0.0
        t = _s(f, 6)
    else:
        f = val.split("~")
        price, prev = _f(f, 3), _f(f, 4)
        hi = lo = 0.0
        chg = (price / prev - 1) * 100 if prev else 0.0
        # ★★ 2026-11-12 修 bug：**这里原来硬编码 `t = ""`** ⇒ 所有 `us*` / `hk*` / `gb*`
        #   品种的 `time` 永远是空 ⇒ `get_macro_snapshot` 的 `data_time` 恒为 None
        #   ⇒ 界面上「数据截至」永远是 `—` ⇒ 用户无法判断显示的是**哪一天**的数据
        #   （实测：11-11 08:55 的快照里 nasdaq 显示 0.56%，用户当天的实时值是 2.62%，
        #    但界面没有任何字段能说明"0.56 是 11-10 收盘"）。
        #   腾讯 `us*` 族实测 `f[30]` = `2026-11-11 11:43:40`（其余字段见 `_TX_MAP`）。
        #   ⚠️ 只在与日期形态相符时才采用：`hk*` 族字段布局不同，宁可留空也不要写错时间。
        t = ""
        cand = _s(f, 30)
        if len(cand) >= 10 and ("-" in cand or "/" in cand):
            t = cand
    if not price or not prev:
        return None
    # ★★ 2026-11-24（同日 v5 口径修正时发现的真 bug）：
    #   腾讯 `us*` 在**美股开盘前**返回占位包：`price == prev_close`、high=low=0、
    #   `time=09:30:00` ⇒ `change_pct` 算出 **0.0**。
    #   实测 us_ixic 24089.56/24089.56 +0.0% —— 这不是"纳指没涨跌"，
    #   是**当日尚未开盘、腾讯拿昨收同时填了现价和昨收**。
    #   ⚠️ 危害与 11-14 的国债残缺包完全同型：假 0 落在 (-0.7, 0.7) 中性带，
    #      界面显示"未达阈值"看起来正常，实则真信号被永久漏掉。
    #   ⇒ 返回 None 让上层走其他源（新浪 / 东财），而不是拿假 0 冒充有效数据。
    #   ⚠️ 只拦"完全相等 + 无高低价"的确定特征，不误杀真实微幅变动。
    if (price == prev and not hi and not lo
            and (code.startswith("us") or code.startswith("gb"))):
        print(f"[macro] {code} 腾讯盘前占位包(price==prev,无高低价)，改用备用源")
        return None
    return {"price": round(price, 3), "prev_close": round(prev, 3),
            "change_pct": round(chg, 2), "high": round(hi, 3), "low": round(lo, 3),
            "time": t, "source": "tencent"}


def _fetch_tencent(keys) -> dict:
    out = {}
    codes = {k: _TX_MAP[k] for k in keys if _TX_MAP.get(k)}
    if not codes:
        return out
    try:
        r = _TX_SESSION.get("https://qt.gtimg.cn/q=" + ",".join(codes.values()), timeout=8)
        text = r.content.decode("gbk", errors="replace")
        by_code = {}
        for line in text.split(";"):
            line = line.strip()
            if '="' not in line:
                continue
            name = line.split("=")[0].replace("v_", "")
            by_code[name] = line.split('"')[1]
        for k, c in codes.items():
            v = _tx_parse(c, by_code.get(c) or "")
            if v:
                out[k] = v
    except Exception as e:
        print(f"[macro] 腾讯备用源失败: {e}")          # ASCII（铁律⑥）
    return out


def _fetch_em(keys) -> dict:
    """东财 `ulist`：f2=最新价 f3=涨跌幅% f15=最高 f16=最低 f18=昨收。

    ★★ 2026-11-04（自查上一轮的疏漏）：首版只取了 `f2,f3`，把 `high/low` **硬填 0.0**、
      昨收靠 `price/(1+chg%)` **反推**。实测 `ulist` 本身就支持 `f15/f16/f18`：
        `122.XAU  价=3928.26 高=3969.96 低=3895.59 开=3949.03 昨=3946.63`
      ⇒ 现在 high/low 是**真实值**，昨收是**上游给的**（反推会带浮点误差，
        对收益率这种 4.9 量级的数字，0.001 的误差就是 0.1bp）。
      ⚠️ `f15/f16/f18` 在停牌/无成交时会返回 `"-"`，必须做类型检查再转 float。
    """
    out = {}
    codes = {k: _EM_MAP[k] for k in keys if _EM_MAP.get(k)}
    if not codes:
        return out
    try:
        r = _session.get(_EM_URL, params={
            "fltt": 2, "fields": "f2,f3,f12,f13,f14,f15,f16,f18",
            "secids": ",".join(codes.values())}, timeout=8)
        diff = ((r.json() or {}).get("data") or {}).get("diff") or []
        rows = list(diff.values()) if isinstance(diff, dict) else diff
        got = {f"{x.get('f13')}.{x.get('f12')}": x for x in rows}
        for k, c in codes.items():
            x = got.get(c)
            if not x:
                continue
            price, chg = x.get("f2"), x.get("f3")
            if not isinstance(price, (int, float)) or not isinstance(chg, (int, float)):
                continue
            # 昨收优先用 f18（权威）；缺失时退回反推。⚠️ `"-"` 不是数字，必须过 isinstance。
            # ★★ 2026-11-15（全项目过时逻辑审查）：**`chg == 0` 时不再反推**。
            #   【为什么】`price / (1 + 0/100) = price` ⇒ `prev_close == price`
            #     ⇒ 日变化算出来恒为 **0.00**。这正是 11-04~11-13 那 8 个交易日
            #     中国 10Y 国债 `bp_change` 恒为 0 的**源头**
            #     （当时只修了消费端 `_yield_bp`，源头还在）。
            #   【修法】不给数字，给 **None** —— 让下游明确知道"这个昨收不可信"，
            #     而不是拿到一个看起来合法的假值。
            #   ⚠️ 下游必须能接 None：`_yield_bp` 已处理（`isinstance` 检查）；
            #     金银比 `macro.py:818` 也加了判空（否则 `None > 0` 抛 TypeError）。
            prev = x.get("f18")
            if not isinstance(prev, (int, float)) or not prev:
                if chg == -100:
                    prev = 0
                elif chg == 0:
                    prev = None          # ← 不可反推，宁缺勿假
                else:
                    prev = price / (1 + chg / 100)
            hi, lo = x.get("f15"), x.get("f16")
            out[k] = {
                "price": round(float(price), 3),
                "prev_close": round(float(prev), 3) if prev else None,
                "change_pct": round(float(chg), 2),
                "high": round(float(hi), 3) if isinstance(hi, (int, float)) else 0.0,
                "low": round(float(lo), 3) if isinstance(lo, (int, float)) else 0.0,
                "time": "", "source": "eastmoney"}      # `ulist` 不返回时间戳（f86 无效）
    except Exception as e:
        print(f"[macro] 东财备用源失败: {e}")          # ASCII（铁律⑥）
    return out


def _fetch_fred(keys) -> dict:
    """FRED 国债收益率（**日频收盘**）。只取最近两根算变化，缺列留空。"""
    out = {}
    for k in keys:
        sid = _FRED_MAP.get(k)
        if not sid:
            continue
        try:
            # ★★ 超时必须短：本函数在**面板请求路径**上（TTL 60s）。
            #   实测国内访问 FRED 经常 ReadTimeout，给 20s × 3 个品种 = 一次请求卡 60s，
            #   会把整页拖死 ⇒ 只取 us10y + 6 秒超时，拿不到就如实留 `—`。
            r = _session.get(_FRED_URL + sid, timeout=6)
            pts = []
            for line in (r.text or "").splitlines()[1:]:
                d, _, v = line.partition(",")
                v = (v or "").strip()
                if v and v not in ("", "."):
                    try:
                        pts.append((d.strip(), float(v)))
                    except ValueError:
                        continue
            if len(pts) < 2:
                continue
            (d0, v0), (d1, v1) = pts[-2], pts[-1]
            out[k] = {"price": round(v1, 3), "prev_close": round(v0, 3),
                      "change_pct": round((v1 - v0) * 100, 2),   # 收益率用 **bp** 更贴切
                      "high": 0.0, "low": 0.0, "time": d1,
                      "source": "fred", "unit_hint": "bp"}
        except Exception as e:
            print(f"[macro] FRED {sid} 失败: {e}")      # ASCII（铁律⑥）
    return out


def _fallback_panel(need) -> dict:
    """补齐新浪缺失的面板项（并行三源，任一失败只影响自己覆盖的项）。"""
    need = set(need)
    out = {}
    for fn in (_fetch_tencent, _fetch_em, _fetch_fred):
        try:
            out.update({k: v for k, v in (fn(need - set(out)) or {}).items()
                        if k not in out})
        except Exception as e:
            print(f"[macro] 备用源 {fn.__name__} 异常: {e}")
    if out:
        print(f"[macro] 新浪缺失 {len(need)} 项，备用源补齐: {sorted(out)}")
    if need - set(out):
        print(f"[macro] 仍无数据的项（如实留空）: {sorted(need - set(out))}")
    return out


def _parse(family: str, f: list) -> dict:
    """按字段族解析成统一结构 {price, prev_close, change_pct, high, low, time}。"""
    if family == "hf":
        price, prev, hi, lo = _f(f, 0), _f(f, 7), _f(f, 4), _f(f, 5)
        t = f"{_s(f, 12)} {_s(f, 6)}"
    elif family == "nf":
        price, prev, hi, lo = _f(f, 8), _f(f, 10), _f(f, 3), _f(f, 4)
        t = f"{_s(f, 17)} {_s(f, 1)}"
    elif family == "bd":
        price, prev, hi, lo = _f(f, 3), _f(f, 2), _f(f, 4), _f(f, 5)
        t = f"{_s(f, 12)} {_s(f, 13)}"
    elif family == "fx":
        price, prev, hi, lo = _f(f, 8), _f(f, 3), _f(f, 6), _f(f, 7)
        t = f"{_s(f, 17)} {_s(f, 0)}"
    elif family == "hk":
        price, prev, hi, lo = _f(f, 6), _f(f, 3), _f(f, 4), _f(f, 5)
        t = f"{_s(f, 17)} {_s(f, 18)}"
    elif family == "dxy":
        price, prev, hi, lo = _f(f, 1), _f(f, 3), _f(f, 6), _f(f, 7)
        t = f"{_s(f, 10)} {_s(f, 0)}"
    elif family == "gb":
        price, prev, hi, lo = _f(f, 1), _f(f, 26), _f(f, 6), _f(f, 7)
        t = _s(f, 25)
    elif family == "nff":
        # ★★ 2026-09-29（IM 基差验证）：**中金所股指期货的字段布局与商品 `nf` 族完全不同**！
        #   nf （商品）：f[2]开 f[3]高 f[4]低 f[8]最新 f[10]昨结
        #   nff（股指）：f[0]开 f[1]高 f[2]低 f[3]最新 f[13]昨收 f[14]昨结 f[9]涨停 f[10]跌停
        #   ⇒ 验证方式（实测）：`f[14]×1.1 == f[9]` 且 `f[14]×0.9 == f[10]`，
        #     在 nf_IM0 / nf_IM2610 / nf_IF0 三个合约上**精确成立**（6 个关系全中）。
        #   ⚠️ 用 `nf` 族解析股指会得到 **price = 0**（股指的 f[8] 恒为 0，不在同一位置）
        #      —— 这是实测踩到的坑，别再"复用"。
        price, prev, hi, lo = _f(f, 3), _f(f, 13), _f(f, 1), _f(f, 2)
        t = f"{_s(f, 36)} {_s(f, 37)}"
    elif family == "sidx":
        # 新浪 A 股指数（sh000300/sh000016/sh000905/sh000852）。
        # ⚠️ 与腾讯 `get_index` 同口径但**不同源**：实测 `sh000852 f[3]` = 7294.1735
        #    与 `get_index('000852')` = 7294.17 一致 ⇒ 双源互证通过（现货侧可信）。
        # ⚠️ **时间字段不采用**：实测 f[30]/f[31] 给出 16:19:40（沪深300）与 15:30:36
        #    （中证1000）——A 股 15:00 收盘，两个数对不上且晚于收盘 ⇒ 不可信。
        #    时间以**期货侧** f[36]/f[37] 为准（已验证 = 2026-09-28 15:00:00）。
        price, prev, hi, lo = _f(f, 3), _f(f, 2), _f(f, 4), _f(f, 5)
        t = ""
    else:
        return {}
    chg = round((price - prev) / prev * 100, 2) if prev > 0 else 0.0
    out = {"price": price, "prev_close": prev, "change_pct": chg,
           "high": hi, "low": lo, "time": t.strip()}
    # ★★ 2026-10-28（用户："中国10年期国债的涨跌幅数据疑似有误" —— 实测坐实，符号+量纲双错）
    #   债券族（`bd`）的 `price` 是**收益率(%)**，不是债券价格。旧实现一律按价格算
    #   `(price-prev)/prev*100`：
    #     cn10y 1.662% → 1.62%  ⇒  change_pct = **-2.53%**
    #   而收益率**下行** 4.2bp 意味着债券**价格上是涨的**（10Y 久期≈9.5 ⇒ 约 +0.4%）。
    #   ⇒ 同一份数据，符号反了、量级也差 6 倍。若下游（LLM / 卡片）写成
    #     "中国10年期国债下跌 2.53%"，读者会得到与事实完全相反的结论。
    #   修法：债券族**只给 bp**（收益率变动），`change_pct` 置 None 防误用，
    #     并打 `kind="yield"` 让下游知道这是收益率而非价格。
    #   ⚠️ 规则引擎不受影响：`us10y_*` / `cn10y_*` 走的是 `_derived` 里的 bp 量，
    #     没有一条规则读债券的 `change_pct`（已逐条核对）。
    if family == "bd":
        out["kind"] = "yield"
        # ★ 2026-11-14：`prev == price` 时不给 bp（详见 `_yield_bp` 的完整说明）
        out["bp_change"] = None if prev == price else round((price - prev) * 100, 2)
        out["change_pct"] = None
    return out


def _yield_bp(item) -> Optional[float]:
    """收益率品种的**日变化（bp）**；数据不可信时返回 `None`（**绝不返回 0**）。

    ★★ 2026-11-14（用户："中国 10Y 国债变动(bp) = 0 · 当前 0.0，
       多需 < -2 / 空需 > 3 ⇒ 未达阈值是正常的吗"）

      【结论：不正常，是真 bug】
        库里 **11-04 ~ 11-13 连续 8 个交易日** `cn10y.price == prev_close`
        ⇒ `cn10y_bp_change` 恒为 **0.00**。

      【根因】
        那几天新浪 `globalbd_cn10yt` 拉不到（快照自带 `source="eastmoney"`），
        走东财兜底时返回的是**「全字段同值」的残缺包**：
          `f2(现价) = f15(高) = f16(低) = f18(昨收)`，`f3(涨跌幅) ≈ ±0.01`
        这**不是"收益率没变"**，是**数据未更新**（东财在非交易时段/数据未刷时
        就返回这种自洽但无信息的包）。
        ⚠️ 顺带印证：同期 `_fetch_em` 并没有"f18 缺失"，而是 **f18 被抄成了 f2** ——
          所以修在 `_fetch_em` 里判断"f18 是否缺失"是**抓不到的**，必须判"是否相等"。

      【为什么这个 bug 特别阴险】
        规则 `cn10y_liquidity` 的区间是 `-2 < bp < 3`，假 0 正好落在"未达阈值"
        ⇒ **界面看起来完全正常**（"当前 0.0，多需 < -2 / 空需 > 3"），8 天无人发现。
        两个真实代价：
          · **真信号会被永久漏掉**（真涨 > 3bp 也显示 0.0 ⇒ 永不触发）；
          · **稀释 china 组分母** —— `evaluate_rules` 的组得分是
            `Σ(方向×强度) / Σ强度`，假 0 让这条规则"有数据但中性"，
            把同组其他规则（如 `cny_cnh_basis`）的权重**摊薄一半**：
            组内 2 条时得分 1.0/2.0=0.5，1 条时 1.0/1.0=1.0。

      【修法】
        `prev_close == price` ⇒ 返回 `None` ⇒ 规则引擎自动走
        `"无数据（该条不计分，也不计入分母）"`，**宁缺勿假**。
        ⚠️ **为什么不改 `_fetch_em` 的 `prev_close` 本身**：
          置 `None` 会让别处 `prev_close` 的裸运算（金银比 `s_["prev_close"] > 0`、
          利差 `us10["prev_close"] - us2["prev_close"]`）抛 `TypeError`。
          在消费端拦截，影响面最小。
        ⚠️ **为什么判"完全相等"而不是"|chg| 极小"**：
          完全相等是残缺包的**确定特征**（f18 直接抄 f2）；
          "极小但不相等"可能是真实的微幅变动，不该误杀。

      【适用范围】`cn10y` / `us10y` / `us2y` 走同一套东财兜底 ⇒ 一并保护。
    """
    if not item:
        return None
    p, pc = item.get("price"), item.get("prev_close")
    if not isinstance(p, (int, float)) or not isinstance(pc, (int, float)):
        return None
    if p == pc:                 # 残缺包：昨收被抄成现价
        return None
    return round((p - pc) * 100, 2)


# ══════════════════════════════════════════════════════════════════════════
#  股指期货基差（IF / IH / IC / IM）—— 2026-09-29（P2，用户："继续做 IM 基差"）
# ══════════════════════════════════════════════════════════════════════════
# 【为什么做】北向实时额 2024-08 停披后，股指期货升贴水是**现存少数的「内资情绪 /
#   对冲需求」温度计**：贴水加深 = 对冲盘或看空力量占优；升水 = 看多力量占优。
#
# 【口径（★ 三条必须与展示一起披露）】
#   ① 基差 = 现货收盘 − 期货收盘（**正 = 期货贴水**）；用**当月合约**（标准口径，
#      临近到期自然收敛）；年化 = 基差率 × 365 / 剩余自然日。
#      ⚠️ 剩余天数越少年化越敏感（9/28 仅 17 天 ⇒ 放大 21 倍）⇒ **别把当月年化当趋势读**。
#   ② 2024~2025 的 IM 贴水里混有**雪球 / DMA 对冲盘的结构性需求** ⇒ **不能干净地解读为
#      "市场情绪"**，须与成交量/持仓量一起看。
#   ③ **纯展示层，不进决策链**（与 `_OVERNIGHT_KEYS` 纪律②、E2 v0 同一口径）。
#
# 【数据源与验证（2026-09-29 实测，全部通过）】
#   · 新浪单次批量：`nf_IF{码}` 等（中金所，用 **`nff` 族**解析）+ `sh000300` /
#     `sh000016` / `sh000905` / `sh000852`（现货，用 **`sidx` 族**）⇒ **零额外请求**
#     （并入 `get_macro_panel()` 的既有批量）。
#   · 布局正确性：`f[14]昨结 ×1.1 == f[9]涨停`、`×0.9 == f[10]跌停`，在 nf_IM0 /
#     nf_IM2610 / nf_IF0 **精确成立**；现货 `sh000852 f[3]` = 7294.1735 与腾讯
#     `get_index('000852')` = 7294.17 **双源一致**；`CFF_RE_IM2610` 与 `nf_IM2610`
#     逐字段相同（第二族互证）。期限结构单调（IM：17天 2.1% / 52天 7.3% / 80天 8.6%
#     / 171天 9.4%）⇒ 数量级符合 IM 常识。
#   · ⚠️ **已知坑 1**：`nf_IM2612` 在新浪是**主连别名**（除名称 f[49] 外 48 个字段与
#     `nf_IM0` 全同）⇒ **不可用**；`nf_IM2611` / `nf_IM2703` 是真实合约。
#     ⇒ 只用**动态推导**的当月/次月码，不用硬编码季月码。
#   · ⚠️ **已知坑 2**：东财 push2（多 market 码试探）连接被拒、腾讯 `qt.gtimg.cn`
#     无中金所期货 ⇒ 目前是**单一数据源**（新浪），上线后建议再找第二源互证。
# ══════════════════════════════════════════════════════════════════════════
_FUT_BASIS_SPECS = (
    # (品种, 期货代码前缀, 现货新浪代码, 现货名)
    ("IF", "nf_IF", "sh000300", "沪深300"),
    ("IH", "nf_IH", "sh000016", "上证50"),
    ("IC", "nf_IC", "sh000905", "中证500"),
    ("IM", "nf_IM", "sh000852", "中证1000"),
)
_FUT_ANNUALIZE_MIN_DAYS = 5      # 剩余自然日 < 此值不年化（分母太小 ⇒ 数字无意义）

# 展示口径说明（新浪主源 / 东财兜底**共用同一段**，避免两个源说两套话）
_FUT_BASIS_NOTE = (
    "基差 = 现货收盘 − 期货收盘（正=期货贴水）；年化 = 基差率×365/剩余自然日。"
    "⚠️ 当月合约临近到期时年化对天数极敏感，别当趋势读；"
    "IM 贴水含雪球/DMA 对冲盘结构性需求，不能干净解读为「市场情绪」；"
    "纯展示层（北向停披后的内资情绪/对冲需求温度计），不进决策链。")

# 东财现货指数（`1` = 沪市指数）：与新浪 `sh000300` 等一一对应
_EM_FUT_SPOT = {"IF": "1.000300", "IH": "1.000016",
                "IC": "1.000905", "IM": "1.000852"}


def _third_friday(year: int, month: int) -> Optional[date]:
    """当月第三个周五 = 中金所股指期货最后交易日。"""
    for day in range(15, 22):
        d = date(year, month, day)
        if d.weekday() == 4:
            return d
    return None


def _front_month_codes(today: Optional[date] = None) -> list:
    """CFFEX 合约月份 = 当月 / 下月 / 当季 / 下季 ⇒ 本处取 **当月 + 次月**。

    返回 [(码 'YYMM', 到期日, 标签), ...]。
    ⚠️ **到期日当天仍可交易**（15:00 交割）⇒ 用 `exp >= today`（不是 `>`）。
    """
    today = today or date.today()
    out, y, m = [], today.year, today.month
    while len(out) < 2:
        exp = _third_friday(y, m)
        if exp and exp >= today:
            out.append((f"{y % 100:02d}{m:02d}", exp))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return [(c, e, ("当月", "次月")[i]) for i, (c, e) in enumerate(out)]


def _basis_codes() -> list:
    """需动态抓取的新浪代码：期货（当月×4 品种 + 次月×4 品种）+ 4 个现货指数。"""
    months = [c for c, _e, _l in _front_month_codes()]
    codes: list = []
    for _n, prefix, spot_code, _sn in _FUT_BASIS_SPECS:
        codes += [f"{prefix}{mc}" for mc in months]
        codes.append(spot_code)
    return codes


def get_index_futures_basis(raw: dict) -> Optional[dict]:
    """股指期货基差（当月 + 次月 + 对冲盘背景标注）。

    `raw` = `_fetch_sina()` 的结果（须已含 `_basis_codes()`）。
    **失败静默**：单品种缺数据就跳过（**绝不填 0**，与 `_OVERNIGHT_KEYS` 纪律①同）。
    """
    try:
        months, today, items = _front_month_codes(), date.today(), []
        for name, prefix, spot_code, spot_name in _FUT_BASIS_SPECS:
            sf = raw.get(spot_code)
            if not sf:
                continue
            spot = _parse("sidx", sf)
            sp = spot.get("price")
            if not sp:
                continue
            row = {"product": name, "spot_name": spot_name,
                   "spot": round(sp, 2), "tenors": []}
            for mc, exp, label in months:
                ff = raw.get(f"{prefix}{mc}")
                if not ff:
                    continue
                fut = _parse("nff", ff)
                fp = fut.get("price")
                if not fp:
                    continue
                basis = sp - fp
                rate = basis / sp * 100
                days = (exp - today).days
                settle_prev = _f(ff, 14)
                row["tenors"].append({
                    "label": label, "code": f"{prefix}{mc}", "expiry": exp.isoformat(),
                    "days_left": days, "fut": round(fp, 1),
                    "basis": round(basis, 2), "basis_rate": round(rate, 3),
                    "annualized": (round(rate * 365 / days, 2)
                                   if days >= _FUT_ANNUALIZE_MIN_DAYS else None),
                    # ⚠️ 期货涨跌按**昨结算**口径（期货惯例；`_parse` 的 change_pct 是昨收口径）
                    "fut_chg_pct": (round((fp / settle_prev - 1) * 100, 2)
                                    if settle_prev > 0 else None),
                    "volume": _f(ff, 4), "oi": _f(ff, 6),
                    "time": fut.get("time") or "",
                })
            if row["tenors"]:
                items.append(row)
        if not items:
            return None
        return {
            "items": items,
            "as_of": next((t.get("time") for r in items for t in r["tenors"] if t.get("time")), ""),
            "note": _FUT_BASIS_NOTE,
        }
    except Exception as e:
        print(f"[macro] futures basis failed: {e}")        # ASCII（铁律⑥）
        return None


def _em_futures_basis() -> Optional[dict]:
    """**东财兜底**：中金所股指期货基差（`220` 市场）+ 现货指数（`1` 市场）。

    ★★ 2026-11-04（用户："后者是 render 的，有股指期货基差"）：
      上面那个函数只读**新浪**（`nf_IF*` + `sh000300`），而国内 IDC 的 IP 被新浪封
      ⇒ 自有服务器上这一整块**恒为空**（Render/本地正常）。
      东财有同源数据，实测与 Render 显示**逐位一致**：
        `220.IF2611` 4003.4  vs 现货 `1.000300` 4008.87 ⇒ 基差 0.136%（Render 0.137%）
        `220.IC2611` 6317.2  vs 现货 `1.000905` 6327.05 ⇒ 0.156%（Render 0.156%）
      （旧注释说"东财 push2 多 market 码试探连接被拒、腾讯无中金所期货"——
        那时是市场号没找对：中金所是 `220`，代码形如 `IF2611`。）

    口径与新浪路径**完全一致**（同一段 `_FUT_BASIS_NOTE`、同一套到期日推导）。
    ⚠️ 东财 `ulist` **不返回持仓量**（f20/f21 恒 0）⇒ `oi` 留 None，不填 0
      （0 会被读成"无持仓"，是错误信息）。
    """
    months, today = _front_month_codes(), date.today()
    mcs = [mc for mc, _e, _l in months]
    secids: list = []
    for name, _prefix, _spot, _sn in _FUT_BASIS_SPECS:
        secids += [f"220.{name}{mc}" for mc in mcs]
        secids.append(_EM_FUT_SPOT[name])
    try:
        r = _session.get(_EM_URL, params={
            # ⚠️ f12/f13 必须带上：下面用 `{f13}.{f12}` 拼 key 回查，
            #    漏掉这两个字段会**静默拿不到任何行**（首版就漏了，调试了一次）。
            "fltt": 2, "fields": "f2,f3,f5,f12,f13,f14,f18",
            "secids": ",".join(secids)}, timeout=8)
        diff = ((r.json() or {}).get("data") or {}).get("diff") or []
        rows = list(diff.values()) if isinstance(diff, dict) else diff
        got = {f"{x.get('f13')}.{x.get('f12')}": x for x in rows}
    except Exception as e:
        print(f"[macro] eastmoney futures basis failed: {e}")   # ASCII（铁律⑥）
        return None

    items = []
    for name, _prefix, _spot, spot_name in _FUT_BASIS_SPECS:
        s = got.get(_EM_FUT_SPOT[name]) or {}
        sp = s.get("f2")
        if not isinstance(sp, (int, float)) or not sp:
            continue
        row = {"product": name, "spot_name": spot_name,
               "spot": round(float(sp), 2), "tenors": []}
        for mc, exp, label in months:
            x = got.get(f"220.{name}{mc}") or {}
            fp, prev = x.get("f2"), x.get("f18")
            if not isinstance(fp, (int, float)) or not fp:
                continue
            basis = sp - fp
            rate = basis / sp * 100
            days = (exp - today).days
            vol = x.get("f5")
            row["tenors"].append({
                "label": label, "code": f"{name}{mc}", "expiry": exp.isoformat(),
                "days_left": days, "fut": round(float(fp), 1),
                "basis": round(basis, 2), "basis_rate": round(rate, 3),
                "annualized": (round(rate * 365 / days, 2)
                               if days >= _FUT_ANNUALIZE_MIN_DAYS else None),
                # 期货惯例用**昨结算**；东财 f18 即昨结算价
                "fut_chg_pct": (round((fp / float(prev) - 1) * 100, 2)
                                if isinstance(prev, (int, float)) and prev else None),
                "volume": vol if isinstance(vol, (int, float)) else None,
                "oi": None,        # 东财 ulist 不返回持仓量 ⇒ 不填 0
                "time": "",
            })
        if row["tenors"]:
            items.append(row)
    if not items:
        return None
    print(f"[macro] 基差走东财兜底（新浪不可用）：{len(items)} 个品种")   # ASCII（铁律⑥）
    return {"items": items, "as_of": "", "note": _FUT_BASIS_NOTE}


def get_macro_panel() -> dict:
    """
    宏观面板：全部品种统一结构 + 衍生指标（比率/基差/收益率变动）。
    单品种失败不拖累整体（留空跳过）。
    """
    now = time.time()
    with _cache_lock:
        c = _cache.get("panel")
        if c and now - c["ts"] < TTL_QUOTES:
            return c["data"]

    raw = _fetch_sina(_basis_codes())
    panel = {}
    for key, (symbol, family) in _PANEL_MAP.items():
        f = raw.get(symbol)
        if f and len(f) >= 2:
            panel[key] = _parse(family, f)

    # ★★ 2026-11-03：新浪拉不到的项，用备用源补齐（**只补缺失，绝不覆盖**）。
    #   背景：云服务器 IP 被新浪按段封禁（Forbidden），境外正常 ⇒ 面板全靠兜底。
    _missing = [k for k in list(_PANEL_MAP) + list(_EXTRA_PANEL_KEYS) if k not in panel]
    if _missing:
        for _k, _v in (_fallback_panel(_missing) or {}).items():
            if _k not in panel and _v.get("price"):
                panel[_k] = _v

    # 健康埋点：核心资产（布伦特/WTI/金/纳指/美元）有价才算健康
    from app import health
    core_ok = all((panel.get(k) or {}).get("price") for k in ("brent", "wti", "gold", "nasdaq", "dxy"))
    health.record("sina_macro", core_ok, "" if core_ok else "核心资产价格缺失")

    # ★★ 2026-11-16（用户："按你建议来"）：**美铜单位归一化 —— 修一个 100 倍错误**
    #
    #   `hf_HG` 返回的是**美分/磅**（实测 613.19），而本项目的
    #   `flash/llm.KEY_LEVELS["copper"] = [4.50, 4.80, 5.10]`（**美元/磅**）
    #   以及下面两个派生比率，历来都按美元/磅理解 ⇒：
    #
    #     copper_oil_ratio  = 613.19 / 93.5 = **6.56**（正确应为 0.0656）
    #     copper_gold_ratio = 613.19 / 3858 = **0.159**（正确应为 0.00159）
    #
    #   这两个数会经 `flash/llm.format_macro_snapshot()` 的
    #   「铜油比 / 铜金比」直接进 LLM 的宏观解读 ⇒ 一直喂错了 100 倍。
    #
    #   【为什么用 `> 100` 判据而不是无条件除以 100】
    #     若上游哪天改回美元/磅（4.x），无脑除会把它压成 0.04，
    #     又是一次"看起来差不多就顶上"的口径事故。阈值能区分两种量级。
    #   【为什么只改 price/prev_close/high/low】
    #     `change_pct` 本身是比值，与单位无关，不能动。
    _cu = panel.get("copper")
    if _cu and (_cu.get("price") or 0) > 100:
        for _k in ("price", "prev_close", "high", "low"):
            _v = _cu.get(_k)
            if isinstance(_v, (int, float)) and _v:
                _cu[_k] = round(float(_v) / 100.0, 4)

    # ── 衍生指标 ──
    derived = {}
    # ⚠️ 2026-11-04 口径提示：`gold` 现在是**伦敦金现货**（122.XAU），
    #   而 `silver` 仍是 COMEX **期货**（hf_SI）。两者差 ~0.4%，
    #   ⇒ 金银比的**绝对水位**会有同等偏差；但本指标进规则用的是
    #     `goldsilver_change_pct`（**日变化率**，两端同向时偏差抵消），
    #     阈值 ±1%，影响可忽略。若将来要给金银比设"绝对水位"规则，
    #     必须先把白银也换成现货（`122.XAG`），否则口径不一致。
    g, s_ = panel.get("gold"), panel.get("silver")
    if g and s_ and s_["price"] > 0:
        r_now = g["price"] / s_["price"]
        # ★ 2026-11-15：`prev_close` 现在可能是 **None**（东财残缺包时不再反推，
        #   见 `_fetch_em` 的说明）⇒ 这里必须判空，否则 `None > 0` 抛 TypeError。
        _gp, _sp = g.get("prev_close"), s_.get("prev_close")
        r_prev = (_gp / _sp) if (_gp and _sp and _sp > 0) else r_now
        derived["gold_silver_ratio"] = round(r_now, 2)
        # 金银比日变化%（上行=避险升温=风险偏好回落）
        derived["goldsilver_change_pct"] = round((r_now / r_prev - 1) * 100, 2) if r_prev > 0 else 0.0
    c, b = panel.get("copper"), panel.get("brent")
    if c and b:
        if b["price"] > 0:
            # ★ 2026-11-16：**2 位 → 4 位**。归一化后铜油比是 **0.0656** 量级，
            #   原来的 `round(..., 2)` 会压成 0.07（丢掉 7% 的信息），
            #   而这不是"展示精度"问题 —— 它要被当阈值型指标读。
            derived["copper_oil_ratio"] = round(c["price"] / b["price"], 4)
        if g and g["price"] > 0:
            derived["copper_gold_ratio"] = round(c["price"] / g["price"], 6)
        if b["price"] > 0:
            derived["gold_oil_ratio"] = round(g["price"] / b["price"], 2) if g else None
    # ★★ 2026-11-16：**美铜溢价**（美铜 − 伦铜，都已折成美元/磅）。
    #   【为什么值得单独算】它的高低决定了"美铜涨"该怎么读：
    #     溢价正常 ⇒ 美铜涨 = 全球需求强的同步信号；
    #     溢价飙升 ⇒ 是 COMEX 被关税/库存/挤仓拉起来的，
    #                **不能**当成"中国/全球需求强"（这正是"用美铜代表需求"的失真点）。
    #   正常区间约 0~3%；超过 5% 就该在解读里显式说明。
    _lc = panel.get("lme_copper")
    if c and _lc and c.get("price") and _lc.get("price"):
        _usd_lb = float(_lc["price"]) / 2204.62      # 1 吨 = 2204.62 磅
        if _usd_lb > 0:
            derived["copper_premium_pct"] = round(
                (float(c["price"]) / _usd_lb - 1) * 100, 2)
    # 在岸/离岸人民币基差（pips）：离岸显著弱于在岸 = 贬值压力
    cnh, cny = panel.get("usdcnh"), panel.get("usdcny")
    if cnh and cny and cnh["price"] > 0 and cny["price"] > 0:
        derived["cny_cnh_basis_pips"] = round((cnh["price"] - cny["price"]) * 10000, 1)
    # ── 美债收益率（A股传导链起点：美联储 → 美元/外资风险偏好 → A股）──
    # 2Y 对政策利率最敏感（加息预期），30Y 是全球折现率锚（高估值资产定价），
    # 10Y-2Y 利差刻画曲线形态：短端上行快于长端=曲线走平=市场在定价加息
    us10, us2 = panel.get("us10y"), panel.get("us2y")
    # ★ 2026-11-14：统一走 `_yield_bp`（`prev_close == price` ⇒ None），
    #   否则东财"全字段同值"的残缺包会让日变化恒为 0 ⇒ 规则静默失效。
    _bp10, _bp2 = _yield_bp(us10), _yield_bp(us2)
    if _bp10 is not None:
        derived["us10y_bp_change"] = _bp10
    if _bp2 is not None:
        derived["us2y_bp_change"] = _bp2
    if us10 and us2 and us10["price"] and us2["price"]:
        curve_now = (us10["price"] - us2["price"]) * 100
        derived["us_curve_10y2y_bp"] = round(curve_now, 1)             # 水平值(bp)
        # 日变化 = (Δ10Y − Δ2Y)；任一端不可信就不给，别用 0 冒充"利差没动"
        if _bp10 is not None and _bp2 is not None:
            derived["us_curve_bp_change"] = round(_bp10 - _bp2, 2)

    # 中国10年国债收益率日变化（bp，1bp=0.01%）
    cn = panel.get("cn10y")
    _bpcn = _yield_bp(cn)
    if _bpcn is not None:
        derived["cn10y_bp_change"] = _bpcn
    # 黑色系均值（螺纹+铁矿）
    rb, ir = panel.get("rebar"), panel.get("iron")
    if rb and ir:
        derived["black_change_pct"] = round((rb["change_pct"] + ir["change_pct"]) / 2, 2)

    panel["_derived"] = derived
    # ★ 2026-09-29（P2）：股指期货基差 —— 与 `_derived` 同款「下划线私有键」约定
    #   （`get_macro_snapshot` 输出 `panel` 时会过滤 `_` 前缀 ⇒ 不污染面板本体）。
    # ★ 2026-11-04：新浪拿不到（国内 IDC 被封）就**走东财兜底**，
    #   否则自有服务器上「股指期货基差」整块恒为空（Render 有、服务器没有）。
    panel["_futures_basis"] = (get_index_futures_basis(raw)
                               or _em_futures_basis())
    with _cache_lock:
        _cache["panel"] = {"data": panel, "ts": now}
    return panel


# ================================================================
#  二、规则配置表（v1）
# ================================================================
# 每条规则：id / group(分组) / metric(指标) / bull(偏多条件) / bear(偏空条件) /
#           strength(强度1~2) / tag_bull / tag_bear / why(传导逻辑)
# bull/bear 形如 {"op": ">", "v": 0.5}；type=band 表示区间规则（油价非单调）。
#
# 阈值来源分两类（2026-10-10 起明确区分）：
#   ① **变化率型**（`*_change_pct` / `*_bp_change`）：自我归一，v1 初值按各品种日均波幅量级设定；
#   ② **水平型**（`vix.price` / `us10y.price` / `us30y.price` …）：**随"水位制度"漂移**
#      ⇒ 2026-10-10 起改用**分位数口径**（P90/P95），依据见 v4 注释，可随时用
#      `scripts/recalibrate_macro_thresholds.py` 重跑复核。
# ⚠️ 两类阈值的**预测力校准仍未做**（触发偏多后次日上证上涨比例 ≥55% 保留 / 50~55% 降权 /
#    <50% 删除）—— 那属研究改动，须预登记（PLAN §6.3），不在 P0-1 范围。
RULES_VERSION = "macro-rules-v5"

# v3 新增（2026-09-13）：US10Y 日变化（>6bp 空）+ 水平（>4.6% 空），强度 1.5——
#   10Y 4.92~4.93% 高位是近两周主要压制变量，us30y>5% 太远端；
#   多头侧（大幅下行=宽松）留待回测校准后再放。
#
# v4（2026-10-10，P0-1「储备再配置 → A股」PLAN §6.1）：**水平阈值改分位口径**
#   · `us10y_high`: 4.6 → **4.7**（P95）；`us30y_high`: 5.0 → **5.1**（P95）
#   · 依据 = 5.5 年日频实测分位（10Y P90=4.56/P95=4.67/P99=5.01；30Y P90=4.94/P95=5.07/P99=5.36），
#     口径取舍与「当下 99.6 分位 ⇒ 会长期点亮 = 制度描述而非日内信号」的语义提醒，见规则处注释。
#   · 同批体检**未改**：`oil_band`（>3% 近60日 16.7%）、三条变化率规则（`us2y_surge` /
#     `us10y_surge` / `us_curve_flatten`，触发率 3~15% 仍具区分度）、`goldsilver_ratio`
#     （±1% 触发 ~20-30%，敏感但 strength 仅 1.0，属设计意图）、VIX 三条（14/20/25 是
#     真实分界线，非水位阈值）、`cny_cnh_basis` / `internal_temp`（结构性/归一化，不漂移）。
#
# v5（2026-11-24，用户指出"昨晚纳指大涨6个点，规则却显示未达阈值"）：
#   `nasdaq_overnight.metric` 从 `nasdaq.change_pct`（纳指**期货** hf_NQ，24h 含夜盘）
#   改为 `us_ixic.change_pct`（纳斯达克综合**现货**，已实现的收盘结果）。
#   实测当日两者**方向相反**：期货 -2.02% 判"走弱"，现货 +6.51% 是"隔夜大涨"。
#   "隔夜"语义应是现货收盘 ⇒ 与 `cross_market_watch` 的 T-1 口径对齐。
#   ⚠️ 阈值 0.7 / -0.7 与 strength 1.5 **未动**（不是阈值校准，只是修数据口径）。
#   ⚠️ 这是口径变更，历史 v4 快照不会被改写；用 version + 指纹分段回溯。


# v2 调整（外部利率冲击成为主要矛盾）：global 上调、commodity 下调、internal 上调
#   global ↑0.30→0.35：新增美债 2Y/曲线/30Y 三条规则，利率是当前定价核心
#   internal ↑0.15→0.18：北向资金是"外资是否真的把 A 股当避风港"的直接验证，
#                        外部动荡期它比商品更能说明 A 股的相对吸引力
#   commodity ↓0.20→0.15：油价/铜相对利率是次要变量
#   china 略降仍最高：A50/汇率仍是开盘方向的第一指标
GROUP_WEIGHTS = {
    "china": 0.32,      # 中国直接信号（A50/汇率，开盘第一指标）
    "global": 0.35,     # 全球风险偏好（美债/美元/VIX/纳指/恒科）
    "commodity": 0.15,  # 商品/需求
    "internal": 0.18,   # 内部状态（温度+北向）
}

RULES = [
    # ── 中国直接信号 ──
    {"id": "a50_overnight", "group": "china", "metric": "a50.change_pct",
     "bull": {"op": ">", "v": 0.5}, "bear": {"op": "<", "v": -0.5}, "strength": 2.0,
     "tag_bull": "A50隔夜走强", "tag_bear": "A50隔夜走弱",
     "why": "新加坡A50期货隔夜交易，是A股开盘方向的第一指标"},
    {"id": "cny_offshore", "group": "china", "metric": "usdcnh.change_pct",
     "bull": {"op": "<", "v": -0.2}, "bear": {"op": ">", "v": 0.2}, "strength": 1.5,
     "tag_bull": "人民币升值", "tag_bear": "人民币贬值压力",
     "why": "贬值压力引发外资流出；隔夜用离岸价（在岸盘中才有价）"},
    {"id": "cny_cnh_basis", "group": "china", "metric": "cny_cnh_basis_pips",
     "bull": {"op": "<", "v": 30}, "bear": {"op": ">", "v": 120}, "strength": 1.0,
     "tag_bull": "离岸在岸价差正常", "tag_bear": "离岸显著弱于在岸",
     "why": "CNH 显著弱于 CNY 反映离岸做空人民币/资金外流压力"},
    {"id": "cn10y_liquidity", "group": "china", "metric": "cn10y_bp_change",
     "bull": {"op": "<", "v": -2}, "bear": {"op": ">", "v": 3}, "strength": 1.0,
     "tag_bull": "国债收益率下行(宽松)", "tag_bear": "国债收益率快速上行(收紧)",
     "why": "收益率快速下行=宽松预期利好估值；快速上行=流动性收紧担忧"},

    # ── 全球风险偏好 ──
    # ★★ 2026-11-24（用户："昨晚纳指大涨6个点，规则却显示未达阈值"）：
    #   原 metric = `nasdaq.change_pct` 是**纳指期货**（hf_NQ，24h 交易、含夜盘噪声），
    #   而"隔夜"语义应是**已实现的收盘结果** = `us_ixic`（纳斯达克综合现货）。
    #   实测当日两者方向相反：期货 -2.02% 判"走弱"，现货 +6.51% 是"隔夜大涨"。
    #   ⇒ v5 改 metric 为 `us_ixic.change_pct`（与 `cross_market_watch` 的 T-1 口径对齐）。
    #   ⚠️ 这是**口径变更**，影响历史打分 ⇒ 已 bump 到 macro-rules-v5，
    #      指纹会变（历史 v4 快照仍标 v4，不会被污染）。
    {"id": "nasdaq_overnight", "group": "global", "metric": "us_ixic.change_pct",
     "bull": {"op": ">", "v": 0.7}, "bear": {"op": "<", "v": -0.7}, "strength": 1.5,
     "tag_bull": "纳指隔夜走强", "tag_bear": "纳指隔夜走弱",
     "why": "全球科技风险偏好，映射A股成长股情绪（现货收盘口径）"},
    {"id": "vix_low", "group": "global", "metric": "vix.price",
     "bull": {"op": "<", "v": 14}, "bear": None, "strength": 1.0,
     "tag_bull": "VIX低位(低波动)", "tag_bear": None,
     "why": "低波环境利好风险资产（水平值规则：14/20/25 是真实分界线）"},
    {"id": "vix_elevated", "group": "global", "metric": "vix.price",
     "bull": None, "bear": {"op": ">", "v": 20}, "strength": 1.5,
     "tag_bull": None, "tag_bear": "VIX偏高(情绪紧张)",
     "why": "VIX>20 全球避险升温，外资风险偏好回落"},
    {"id": "vix_panic", "group": "global", "metric": "vix.price",
     "bull": None, "bear": {"op": ">", "v": 25}, "strength": 2.0,
     "tag_bull": None, "tag_bear": "VIX恐慌",
     "why": "VIX>25 恐慌模式，全球风险资产系统性承压"},
    {"id": "hstech_overnight", "group": "global", "metric": "hstech.change_pct",
     "bull": {"op": ">", "v": 1}, "bear": {"op": "<", "v": -1}, "strength": 1.5,
     "tag_bull": "恒生科技走强", "tag_bear": "恒生科技走弱",
     "why": "中国资产离岸风向标，与A股科技/成长联动强"},
    {"id": "dxy_strength", "group": "global", "metric": "dxy.change_pct",
     "bull": {"op": "<", "v": -0.3}, "bear": {"op": ">", "v": 0.3}, "strength": 1.5,
     "tag_bull": "美元走弱", "tag_bear": "美元走强",
     "why": "强美元抽水新兴市场，压制外资流入"},

    # ── 美债/利率（传导：美联储 → 美元 + 外资风险偏好 → A股估值）──
    # 美股逻辑不能直接搬：对 A 股是间接传导，真正落地在"美元/北向/成长股估值"上
    {"id": "us2y_surge", "group": "global", "metric": "us2y_bp_change",
     "bull": {"op": "<", "v": -5}, "bear": {"op": ">", "v": 8}, "strength": 1.5,
     "tag_bull": "美债短端回落(加息预期降温)", "tag_bear": "美债短端飙升(加息预期升温)",
     "why": "2Y 对政策利率最敏感，短端大幅上行=加息预期升温→美元走强、外资风险偏好回落，压制A股成长股估值"},
    {"id": "us_curve_flatten", "group": "global", "metric": "us_curve_bp_change",
     "bull": {"op": ">", "v": 5}, "bear": {"op": "<", "v": -5}, "strength": 1.0,
     "tag_bull": "美债曲线陡峭化(宽松预期)", "tag_bear": "美债曲线走平(紧缩预期)",
     "why": "10Y-2Y 利差收窄=短端上行快于长端=市场在定价加息，全球流动性收紧"},
    # ★★ 2026-10-10（P0-1，见 PLAN_RESERVE_SIGNALS.md §6.1）：**水平阈值按分位重标定**
    #   依据 = 5.5 年日频实测（`scripts/recalibrate_macro_thresholds.py`，
    #   数据 = macro_daily_history 的 美债 2Y/10Y/30Y + 布伦特 + 金/银，2021-01-04~2026-10-09）：
    #     10Y 分位: P50=4.04  P80=4.40  P90=4.56  P95=4.67  P99=5.01 （当日 5.24 = **P99.6**）
    #     30Y 分位: P50=4.26  P80=4.82  P90=4.94  P95=5.07  P99=5.36 （当日 5.60 = **P99.6**）
    #   取值口径 = **P95（历史最贵的 5% 时段）**：该两条 strength 1.5/1.0，而"快速上行"场景
    #   已由 `us10y_surge`（变化率规则）覆盖 ⇒ 水平规则取更严的分位，避免同时高频触发。
    #   ⚠️ **必读语义**：当日 10Y/30Y 均处 5.5 年 **99.6 分位** ⇒ 这两条**在当前制度下会长期点亮**
    #      —— 那是**制度描述（利率高位常态化）而非日内信号**，属预期行为、不是 bug
    #      （实测 >4.6 触发率：全样本 8.0% / 近252日 24.2% / **近60日 96.7%**）。
    #      若要让它们重获"日内区分度"，唯一办法是改**相对水位口径**（如 60 日 z-score）
    #      —— 那是**新增指标/规则（研究改动）**，须走预登记（PLAN §6.3），不在 P0-1 范围。
    {"id": "us30y_high", "group": "global", "metric": "us30y.price",
     "bull": None, "bear": {"op": ">", "v": 5.1}, "strength": 1.0,
     "tag_bull": None, "tag_bear": "美债长端高位(估值压制)",
     "why": "30Y 是全球折现率锚，持续高位系统性压制高估值/长久期资产（水平值规则）。"
            "阈值 5.1 = 5.5 年 P95（P90=4.94 / P95=5.07 / P99=5.36；当日 5.60 已 P99.6）"},
    # v3 新增 US10Y 两条：10Y 才是全球风险资产的实时定价锚（外资再配置门槛）。
    # ★ 2026-10-10 更正：原注释写「us30y>5% 太远端」——**该判断已被 2026 年行情推翻**
    #   （30Y 现 5.60），10Y 与 30Y 已同处一档水位，两条并存不冲突（见上方分位注释）。
    {"id": "us10y_surge", "group": "global", "metric": "us10y_bp_change",
     "bull": None, "bear": {"op": ">", "v": 6}, "strength": 1.5,
     "tag_bull": None, "tag_bear": "美债10Y快速上行(压制A股估值)",
     "why": "10Y 单日上行 >6bp=全球定价锚快速抬升，外资风险偏好回落、成长股估值承压"
            "（先只设空头侧，多头侧待回测校准）。实测 >6bp 触发率：全样本 16.1% / 近60日 15.0%"
            " ⇒ 变化率口径仍有区分度 ✓（2026-10-10 体检，未改）"},
    {"id": "us10y_high", "group": "global", "metric": "us10y.price",
     "bull": None, "bear": {"op": ">", "v": 4.7}, "strength": 1.5,
     "tag_bull": None, "tag_bear": "美债10Y高位(4.7%上方)",
     "why": "10Y 是外资再配置门槛：持续高位=全球流动性收紧常态化，系统性压制 A 股风险偏好"
            "（水平值规则）。阈值 4.7 = 5.5 年 P95（P90=4.56 / P95=4.67 / P99=5.01）——"
            "原值 4.6≈P90 且 why 里的「2024-2026 箱体上沿」已被 2026 年上行击穿 ⇒ 改分位口径"},

    # ── 商品/需求 ──
    {"id": "copper_demand", "group": "commodity", "metric": "copper.change_pct",
     "bull": {"op": ">", "v": 1}, "bear": {"op": "<", "v": -1}, "strength": 1.0,
     "tag_bull": "铜价走强(全球需求健康)", "tag_bear": "铜价走弱(需求担忧)",
     "why": "铜博士=全球制造业需求的实时温度计"},
    {"id": "black_demand", "group": "commodity", "metric": "black_change_pct",
     "bull": {"op": ">", "v": 1}, "bear": {"op": "<", "v": -1}, "strength": 1.5,
     "tag_bull": "黑色系走强(国内需求预期)", "tag_bear": "黑色系走弱(国内需求疲软)",
     "why": "螺纹+铁矿是国内基建地产需求的晴雨表，比铜更『中国』"},
    {"id": "oil_band", "group": "commodity", "metric": "brent.change_pct", "type": "band",
     # 非单调：温和上涨=需求健康；剧烈波动(大涨=输入性通胀/大跌=需求恐慌)都偏空
     "band": {"bull_lo": 0, "bull_hi": 2, "bear_above": 3, "bear_below": -4},
     "strength": 1.0,
     "tag_bull": "油价温和(需求健康)", "tag_bear": "油价剧烈波动",
     # ★★ 2026-10-28（用户："原油涨了却没算进去"）：区间参数化的规则**天然有盲区** ——
     #   `(bull_hi, bear_above]` 即 (2%, 3%] 既不是"温和"也不是"剧烈" ⇒ 按设计不计分。
     #   问题不在"不计分"（那是刻意的非单调设计），而在于**它在界面上完全消失**：
     #   用户看到布伦特 +2.36%，却找不到它对分数做了什么 ⇒ 只能怀疑系统坏了。
     #   ⇒ 给盲区一个**中性 tag**（direction 仍为 0、不进 `triggered`、不参与打分），
     #     只在 `rules_detail` 里显示"系统看到了、只是不认为构成压制"。
     #   ⚠️ 不改 `bull_hi`（2→3 会改变历史打分，属规则变更，须预登记+回测）。
     "tag_neutral": "油价偏强(未到压制阈值)",
     "why": "油价大涨=输入性通胀压制宽松空间；大跌=全球需求恐慌"},
    {"id": "goldsilver_ratio", "group": "commodity", "metric": "goldsilver_change_pct",
     "bull": {"op": "<", "v": -1}, "bear": {"op": ">", "v": 1}, "strength": 1.0,
     "tag_bull": "金银比回落(风险偏好回暖)", "tag_bear": "金银比上行(避险升温)",
     "why": "金银比上行=资金弃银投金=避险情绪升温的经典信号"},

    # ── 内部状态 ──
    {"id": "internal_temp", "group": "internal", "metric": "temperature",
     "bull": {"op": ">", "v": 58}, "bear": {"op": "<", "v": 28}, "strength": 1.0,
     "tag_bull": "市场温度偏热", "tag_bear": "市场温度过冷",
     "why": "内部多空力量（盘前用昨收盘值）"},
    {"id": "northbound", "group": "internal", "metric": "northbound_net_yi",
     "bull": {"op": ">", "v": 50}, "bear": {"op": "<", "v": -50}, "strength": 1.5,
     "tag_bull": "北向大幅净流入", "tag_bear": "北向大幅净流出",
     "why": "外资边际态度（2024起仅盘后披露，盘前用T-1值）"},
]


def _resolve_metric(metric: str, panel: dict, temperature, northbound_net_yi):
    """把规则里的指标名解析成数值；取不到返回 None（该规则记为无数据）。"""
    d = panel.get("_derived", {})
    if metric == "temperature":
        return temperature
    if metric == "northbound_net_yi":
        return northbound_net_yi
    if metric in d:
        return d[metric]
    if "." in metric:
        key, field = metric.split(".", 1)
        item = panel.get(key)
        if isinstance(item, dict):
            return item.get(field)
    return None


def _hit(cond, v):
    """判断条件命中。cond 形如 {'op':'>','v':0.5}；v 为 None 时返回 False。"""
    if not cond or v is None:
        return False
    if cond["op"] == ">":
        return v > cond["v"]
    if cond["op"] == "<":
        return v < cond["v"]
    return False


def _no_hit_note(rule: dict, v) -> str:
    """说明某条规则**为什么没触发**（可解释性用，不是给机器读的）。

    ★ 2026-10-28：这是本次可解释性补强的核心 —— 用户看到"原油涨了/美债涨了，
      宏观却是强多"时，需要的不是"总分 42"，而是**"你看到的那条为什么没算"**。
    """
    if rule.get("type") == "band":
        return ""
    parts = []
    if rule.get("bull"):
        parts.append(f"多需 {rule['bull']['op']} {rule['bull']['v']}")
    if rule.get("bear"):
        parts.append(f"空需 {rule['bear']['op']} {rule['bear']['v']}")
    return f"当前 {v}，{(' / '.join(parts))} ⇒ 未达阈值" if parts else ""


# ══════════════════════════════════════════════════════════════════════════
#  规则指纹（★ 2026-11-14）
# ══════════════════════════════════════════════════════════════════════════
# 【要解决的问题】`RULES_VERSION` 是**纯人工维护**的字符串（v1→v4），
#   没有任何强制约束。有人调了阈值但忘了 bump 版本号 ⇒ 历史快照标着
#   **同一个版本、实际口径不同** ⇒ **回测被污染，且从数据上完全看不出来**。
#
#   这不是假设：2026-11-14 核查「v4 是否影响打钩期」时，唯一的办法是
#   **逐日翻 `rules_detail` 比对 `us10y` 实测值**，而不是"看版本号"——
#   因为版本号本身不构成证据。同样的核查以后还要做很多次。
#
# 【做法】对**所有影响分数的配置**算 sha256 前 12 位，随每日快照落库：
#   · 参与：`GROUP_WEIGHTS` + 每条规则的
#           `id / group / metric / type / strength / bull / bear / band`
#   · **不参与**：`tag_bull` / `tag_bear` / `tag_neutral` / `why` /
#     `RULE_NAMES` / `METRIC_LABELS` —— 这些是**展示文案**，
#     改文案不该触发"口径变了"的告警。
#     ⚠️ 这条边界很关键：分不清，指纹会天天变，等于没有。
#
# 【怎么用】`scripts/macro_rules_fingerprint_audit.py` 扫历史快照，
#   报告"**同版本号但指纹不同**"的漂移点（= 有人改了规则没改版本号）。
#
# ⚠️ **历史快照没有这个字段**（指纹从今天起才有），且**无法回填** ——
#   算指纹需要"当时那份 RULES 配置"，代码里只有当前这一份。
#   早期数据仍只能靠 `rules_version`（v1~v4）做粗粒度分段；
#   指纹提供的是**从今往后**的细粒度校验。
# ══════════════════════════════════════════════════════════════════════════

# 参与指纹的字段 —— **只放影响分数的**（判据见上方注释）
_FP_FIELDS = ("id", "group", "metric", "type", "strength", "bull", "bear", "band")


def rules_fingerprint() -> str:
    """当前规则配置的指纹（sha256 前 12 位，供快照留痕与漂移检查）。

    ⚠️ **故意不缓存**：`RULES` 是模块级常量，理论上不会变；但一旦有人
      （脚本 / 测试 / 热改）动了它，缓存的指纹就会**静默过期** ——
      而"静默失效"恰恰是这个机制要防的东西。
      21 条规则算一次 sha256 是微秒级，在 60s 轮询路径上完全可忽略。
    """
    payload = {
        "group_weights": GROUP_WEIGHTS,
        "rules": [{k: r.get(k) for k in _FP_FIELDS if k in r} for r in RULES],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def fingerprint_drift(snapshots) -> dict:
    """检查一组快照里是否存在「同 `rules_version`、不同指纹」的**口径漂移**。

    参数
      snapshots : 可迭代的 `(date, snapshot_dict)`；只用到
                  `snapshot.get("rules_version")` 与 `.get("rules_fingerprint")`

    返回
      {
        "by_version": {ver: {fp: [date, ...]}},   # 有指纹的按版本分组
        "no_fingerprint": [date, ...],            # 指纹机制上线前的快照
        "drifts": {ver: [fp, ...]},               # 同版本下 ≥2 个指纹 = 漂移
      }

    ★ 为什么要抽成函数：`scripts/macro_rules_fingerprint_audit.py` 只是读库的薄壳。
      检测逻辑放这里才**可测** —— 而"能抓到漂移"是这套机制唯一的价值，
      只验证"没漂移时返回空"等于没验证。
    ⚠️ 判据是「**同一版本号下出现多个指纹**」，**不是**「当前指纹 ≠ 最新快照指纹」。
      后者在"刚改完规则、日批还没重算"时天天成立，会产生大量误报。
    """
    by_ver = {}
    no_fp = []
    for item in (snapshots or []):
        try:
            d0, snap = item
        except (TypeError, ValueError):
            continue
        if not isinstance(snap, dict):
            continue
        ver = str(snap.get("rules_version") or "(无)")
        fp = snap.get("rules_fingerprint")
        if not fp:
            no_fp.append(d0)
            continue
        by_ver.setdefault(ver, {}).setdefault(str(fp), []).append(d0)
    drifts = {v: list(fps.keys()) for v, fps in by_ver.items() if len(fps) > 1}
    return {"by_version": by_ver, "no_fingerprint": no_fp, "drifts": drifts}


# ★★ 2026-11-12（用户："英文改为中文"）：
#   `rules_detail` 里原来只有英文 `id` 和英文 `metric`（如 `hstech_overnight` /
#   `hstech.change_pct`），前端直接原样渲染 ⇒ 用户看到的是
#   "＋hstech_overnighthstech.change_pct = 1.08恒生科技走强"。
#   ⇒ 在这里集中映射成中文，**不改 21 处 RULES 定义**（分散改必漏，且规则还在增）。
#   ⚠️ 新增规则时**必须同步加进 `RULE_NAMES`**，否则界面回落显示英文 id
#      （有兜底不会崩，但会退化回今天这个状态）。
#   ⚠️ 为什么不用 `tag_bull` 当名字：tag 是"**触发时**的说法"（如"恒生科技走强"），
#      未触发时显示"恒生科技走强"会自相矛盾 —— 名字必须是**中性的指标名**。
RULE_NAMES = {
    "a50_overnight": "A50 隔夜",
    "cny_offshore": "离岸人民币",
    "cny_cnh_basis": "离岸在岸价差",
    "cn10y_liquidity": "中国 10Y 国债",
    "nasdaq_overnight": "纳指隔夜",
    "vix_low": "VIX 低位",
    "vix_elevated": "VIX 偏高",
    "vix_panic": "VIX 恐慌",
    "hstech_overnight": "恒生科技",
    "dxy_strength": "美元指数",
    "us2y_surge": "美债 2Y 单日",
    "us_curve_flatten": "美债期限利差",
    "us30y_high": "美债 30Y 高位",
    "us10y_surge": "美债 10Y 单日",
    "us10y_high": "美债 10Y 高位",
    "copper_demand": "铜价",
    "black_demand": "黑色系",
    "oil_band": "油价区间",
    "goldsilver_ratio": "金银比",
    "internal_temp": "市场温度",
    "northbound": "北向资金",
}

# metric 键 → 指标中文名（含单位）。按**后缀**匹配的放 `_METRIC_SUFFIX`。
METRIC_LABELS = {
    "vix.price": "VIX 值",
    "us10y.price": "收益率(%)",
    "us30y.price": "收益率(%)",
    "us2y_bp_change": "变动(bp)",
    "us10y_bp_change": "变动(bp)",
    "us_curve_bp_change": "利差变动(bp)",
    "cn10y_bp_change": "变动(bp)",
    "cny_cnh_basis_pips": "价差(pips)",
    "temperature": "温度",
    "northbound_net_yi": "净流入(亿)",
    "black_change_pct": "涨跌幅(%)",
    "goldsilver_change_pct": "涨跌幅(%)",
}


def metric_label(metric: str) -> str:
    """指标中文名；`*.change_pct` 统一为「涨跌幅(%)」，未知则回落原文。"""
    m = str(metric or "")
    if m in METRIC_LABELS:
        return METRIC_LABELS[m]
    if m.endswith(".change_pct"):
        return "涨跌幅(%)"
    return m


def evaluate_rules(panel: dict, temperature=None, northbound_net_yi=None):
    """
    规则引擎：遍历 RULES，输出 (触发列表, 分组得分, 方向分, 等级, 明细)。

    分组得分 = Σ(方向×强度) / Σ(强度)（组内有数据的规则），归一到 [-1,1]；
    方向分 = Σ 组权重×组得分 × 100，范围 [-100,+100]。

    ★★ 2026-10-28（用户："缺少解释性输出" + "原油/美债都涨了为什么还是强多"）：
      第 5 个返回值 `details` = **全部规则**（含未触发、含无数据）的逐条评估：
        `{id, group, metric, value, direction, strength, contribution, tag, why,
          hit, note}`
      为什么必须有它：只输出 `triggered` 时，用户**看不到"没算进去的东西"**，
      于是"我看到的利空"和"系统的结论"之间永远缺一段解释。
      典型场景（当天真实）：
        · `oil_band` 布伦特 +2.25% 落在 **(2, 3] 无信号区间** ⇒ 不计分（不是"没看到"）；
        · `us10y_surge` 要求单日 >6bp，当天 3.4bp ⇒ **未触发**（不是"忽略了加息"）；
        · `us10y_high` 是**水平规则**（>4.7%），会在当前制度下长期点亮 ⇒ 与"今天涨没涨"无关。
      这三条不写出来，任何人都会把"强多"读成"系统认为美债上涨是利多"——那是误读，不是 bug。
    """
    triggered = []
    details = []
    group_sum = {}    # {group: (Σ方向×强度, Σ强度)}
    group_scores = {}

    for rule in RULES:
        v = _resolve_metric(rule["metric"], panel, temperature, northbound_net_yi)
        direction = 0
        tag = None
        note = ""
        if v is None:
            note = "无数据（该条不计分，也不计入分母）"
        elif rule.get("type") == "band":
            b = rule["band"]
            if b["bull_lo"] < v <= b["bull_hi"]:
                direction, tag = 1, rule["tag_bull"]
            elif v > b["bear_above"] or v < b["bear_below"]:
                direction, tag = -1, rule["tag_bear"]
            else:
                # ★ 盲区：既不"温和上涨"也不"剧烈波动" ⇒ 按设计不计分（非漏判）
                #   ★ 2026-10-28：**给中性 tag**（direction 保持 0）——
                #   让"系统看到了但不计分"在界面上可读，而不是凭空消失。
                tag = rule.get("tag_neutral")
                note = (f"当前 {v}，落在 ({b['bull_hi']}, {b['bear_above']}] 的"
                        f"**无信号区间**（温和上限 {b['bull_hi']} / 剧烈阈值 {b['bear_above']}）"
                        f" ⇒ 不计分")
        else:
            if _hit(rule.get("bull"), v):
                direction, tag = 1, rule["tag_bull"]
            elif _hit(rule.get("bear"), v):
                direction, tag = -1, rule["tag_bear"]
            else:
                note = _no_hit_note(rule, v)

        if v is not None:
            s_, d_ = group_sum.get(rule["group"], (0.0, 0.0))
            group_sum[rule["group"]] = (s_ + direction * rule["strength"], d_ + rule["strength"])
        if direction != 0 and tag:
            triggered.append({
                "id": rule["id"], "group": rule["group"], "tag": tag,
                "direction": direction, "strength": rule["strength"],
                "value": v, "why": rule["why"],
            })
        # ★ 全部规则都记一条（含未触发）—— 这是"可解释"的关键，不能只记触发项
        details.append({
            "id": rule["id"], "group": rule["group"], "metric": rule["metric"],
            # ★ 2026-11-12：中文名 + 指标中文名（前端优先用它们，回落才是英文 id/metric）
            "name": RULE_NAMES.get(rule["id"]) or rule["id"],
            "metric_label": metric_label(rule["metric"]),
            "value": v, "direction": direction,
            "strength": rule["strength"],
            "contribution": round(direction * rule["strength"], 2),
            "tag": tag, "why": rule["why"],
            "hit": direction != 0,
            "note": note,
            # ★ `type=band` 的阈值不好用一句话表达，原样带上供前端展示
            "band": rule.get("band"),
            "bull": rule.get("bull"), "bear": rule.get("bear"),
        })

    total = 0.0
    for g, w in GROUP_WEIGHTS.items():
        s_, d_ = group_sum.get(g, (0.0, 0.0))
        gs = round(s_ / d_, 3) if d_ > 0 else 0.0
        group_scores[g] = gs
        total += w * gs
    score = round(total * 100, 1)

    if score >= 40:
        level = "强多"
    elif score >= 15:
        level = "偏多"
    elif score > -15:
        level = "中性"
    elif score > -40:
        level = "偏空"
    else:
        level = "强空"
    return triggered, group_scores, score, level, details


# ================================================================
#  三、完整快照（LLM-ready）
# ================================================================

# ══════════════════════════════════════════════════════════════════════════
#  信号留痕（★ 2026-10-28）
# ══════════════════════════════════════════════════════════════════════════
# 【要解决的问题】用户报"宏观方向**首次**出现强多"，但事后**完全无法复盘**：
#   `macro_daily` 只在日批落一次（收盘后），盘中某刻的等级变化**不留任何痕迹**
#   ⇒ 既不能证实也不能证伪，只能互相猜。这正是"缺少可解释输出"的另一半 ——
#     光有明细还不够，**明细本身也得留得下来**。
# 【做法】等级**变化时**立刻写一行；同等级按 10 分钟心跳写一次（便于看"持续了多久"）。
#   ⚠️ 为什么不每次都写：`get_macro_snapshot` 被前端 60s 轮询调用，每次都写等于
#      一天上千行、且有写库抖动风险 ⇒ 只在"有新信息"时落。
# 【纪律】纯观察器 —— 不改分数、不进闸门、不改 regime、不碰模拟盘；
#   建表/写库任一步失败都静默（**绝不**因为留痕失败而让宏观快照不可用）。
_SIG_CACHE = {"level": None, "ts": 0.0}
_SIG_TABLE_READY = False


def ensure_signal_table() -> None:
    global _SIG_TABLE_READY
    if _SIG_TABLE_READY:
        return
    from app.database import db
    db.execute("""
        CREATE TABLE IF NOT EXISTS macro_signal_log (
            id BIGSERIAL PRIMARY KEY,
            ts TEXT,
            level TEXT,
            score REAL,
            group_json TEXT,
            tags_json TEXT,
            rules_version TEXT
        )
    """)
    _SIG_TABLE_READY = True


def log_signal(level: str, score, group_contrib: dict, triggered: list) -> bool:
    """等级变化（或 10 分钟心跳）时留痕；失败静默返回 False。"""
    import time as _t
    try:
        now_ts = _t.time()
        changed = _SIG_CACHE["level"] != level
        if not changed and (now_ts - (_SIG_CACHE["ts"] or 0)) < 600:
            return False
        ensure_signal_table()
        from app.database import db
        db.execute(
            "INSERT INTO macro_signal_log (ts, level, score, group_json, tags_json, "
            "rules_version) VALUES (%s,%s,%s,%s,%s,%s)",
            (datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
             level, score,
             json.dumps(group_contrib or {}, ensure_ascii=False),
             json.dumps([t.get("tag") for t in (triggered or [])], ensure_ascii=False),
             RULES_VERSION))
        _SIG_CACHE.update(level=level, ts=now_ts)
        return True
    except Exception as e:
        print(f"[macro] signal log failed: {str(e)[:80]}")      # ASCII（铁律⑥）
        return False


_LEVEL_ADVISORY = {
    "强多": "外部与内部信号共振偏多，可按个股信号积极操作",
    "偏多": "宏观信号偏多，正常执行个股信号",
    "中性": "宏观信号中性，以个股与市场温度为准",
    "偏空": "宏观信号偏空，建议提高买入标准、轻仓为主",
    "强空": "宏观信号全面偏空，以防守为主",
}


# ══════════════════════════════════════════════════════════════════════════
#  隔夜变化：自「上次 A 股收盘」以来的外盘累计涨跌 —— 2026-09-25（用户需求 P1）
# ══════════════════════════════════════════════════════════════════════════
# 【要解决的问题】外盘 24h 连续，于是**同一个涨跌幅在不同时段含义完全不同**：
#   · A 股收盘**后**新涨的 0.5% ⇒ 是新增信息，A 股开盘需要消化（**重要**）
#   · A 股收盘**前**就有的 0.5% ⇒ 昨天盘中已反映（**不重要**）
#   只看 `change_pct`（相对昨结）无法区分这两者 ⇒ 必须算出"收盘以来新增了多少"。
#
# 【基准怎么选】`macro_history` 每天有 **09:10（盘前）+ 15:03（盘后）** 两条
#   （2026-09-25 实测：可配对 24 天）。基准 = **最近一条 A 股收盘后（15:00 之后）的快照**：
#     · 盘中/盘前看 ⇒ 从**昨天 15:03** 起算
#     · 盘后看     ⇒ 从**今天 15:03** 起算
#     · 休市日看   ⇒ 从**上一个交易日 15:03** 起算（今天 9-25 休市即是此情形）
#
# 【三条纪律】
#   ① **缺失不填 0**：取不到基准或价格就**跳过该项**（`items` 少一项 ≠ 变化为 0），
#      全取不到则 `base_time=None`，前端显示"—"。
#   ② **不参与评分/信号**：纯展示用（其预测力已被实证否定 —— 见 `coach/rules.py` 与
#      `scripts/regime_external_lead_test.py`：纳指隔夜 IC 0.1609 在可交易口径塌陷至 0.0115）
#      ⇒ 价值在**解释**（今天为什么低开）与**风控**（VIX/美元急变），不在预测。
#   ③ **失败静默**：辅助信息绝不拖垮宏观快照。
#
# ⚠️ 历史 entry 的键名与面板**不一致**（`store.append_macro_history` 里 `nikkei` 存为
#    `nke`、`us10y` 存为 `us10yt`）⇒ 用三元组显式映射，别用同名假设。
# ⚠️ 历史 `time` 格式**不统一**（有的带 `+08:00`、有的不带）⇒ 只按字符串前 16 位取 HH:MM。
# 三元组：(面板键, 历史键, 中文名)。顺序即固定展示顺序（前端还会按|变化|排序取前几项）。
_OVERNIGHT_KEYS = [
    ("a50",    "a50",    "A50期货"),
    ("nasdaq", "nasdaq", "纳指期货"),
    ("dxy",    "dxy",    "美元指数"),
    ("hstech", "hstech", "恒生科技"),
    ("brent",  "brent",  "布伦特"),
    ("usdcnh", "usdcnh", "离岸人民币"),
    ("gold",   "gold",   "黄金"),
    ("nikkei", "nke",    "日经225"),
    # ★ 2026-09-25：美股现货 + 中概（label 带"现货"以区分上面的纳指**期货**）。
    #   ⚠️ 这几项要等 `macro_history` 记过新键才有基准（今天起的下一交易日 15:03 后）。
    ("us_dji", "us_dji", "道指现货"),
    ("us_ixic", "us_ixic", "纳指现货"),
    ("us_spx", "us_spx", "标普500"),
    # ★ 2026-09-29（用户）：label 里 "(中概)" 去掉 —— 隔夜块行宽紧张，"中国金龙"本身
    #   已是纳斯达克中国金龙指数的通行简称（与顶栏 `globalsRow` 的 label 一致）。
    ("cn_hxc", "cn_hxc", "中国金龙"),
    # ★ 2026-10-23：费半（SOX）—— 与 A 股 AI 硬件（光模块/存储/PCB）联动最直接的外部指数
    ("sox",    "sox",    "费半现货"),
    # ★★ 2026-11-16：伦铜 —— A 股有色/铜板块开盘的**直接**参考。
    #   为什么用伦铜而不是美铜做隔夜：COMEX 受美国关税/库存扰动（`copper_premium_pct`
    #   会把这件事量化），LME 才是全球定价基准 ⇒ 隔夜变化读伦铜更干净。
    #   ⚠️ 冷启动：`macro_history` 从今天起才记 `lme_copper` 键 ⇒ 纪律①（缺失即跳过）
    #     会让这一项在**下一交易日 15:03 后**才出现，不会填 0 冒充。
    ("lme_copper", "lme_copper", "伦铜"),
    # ★★ 2026-12-01（用户："隔夜美股表现、A50、日韩这些数据也用上"）：
    #   面板早就有 `kospi`（东财 `100.KS11` 现货，走 `_EXTRA_PANEL_KEYS` 兜底补齐），
    #   但它**从来不在隔夜基准里** ⇒ `get_overnight_change` 每次都在这里跳过，
    #   结论里"日韩"只有日经没有 KOSPI。
    #   ⚠️ 冷启动：`macro_history` 从今天起才记 `kospi` 键 ⇒ 下一交易日 15:03 后
    #     这一项才会出现（纪律①：缺失即跳过，绝不填 0 冒充）。
    ("kospi",  "kospi",  "韩国KOSPI"),
]


def _pnum(v):
    """安全转 float：非数字/缺失/`'-'` 一律返回 None（**不是 0**，见模块内 `_OVERNIGHT_KEYS` 纪律①）。"""
    try:
        if v is None or v == "" or v == "-":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _overnight_base():
    """取基准快照 = 最近一条「A 股收盘后（15:00 之后）」的 macro_history 记录。

    返回 `(entry_dict, time_str)`；找不到返回 `(None, None)`。
    ★ 自己排序而不依赖上游顺序：`load_macro_history` 的注释说正序，但此处不赌它。
    """
    try:
        from app.flash import store as _store
        hist = sorted((_store.load_macro_history() or []),
                      key=lambda x: str((x or {}).get("time") or ""))
    except Exception as e:
        # ⚠️ 项目铁律⑥：后端日志必须 ASCII（本地 Windows GBK 控制台，中文会抛 UnicodeEncodeError）
        print(f"[macro] overnight base load failed: {e}")
        return None, None
    for h in reversed(hist):
        t = str((h or {}).get("time") or "")
        if len(t) >= 16 and t[11:16] >= "15:00":      # 只看 A 股收盘之后的快照
            return h, t
    return None, None


def get_overnight_change(panel: dict) -> dict:
    """自上次 A 股收盘以来，各外盘品种的累计涨跌幅（%）。纯展示，不参与评分。

    返回 `{base_time, as_of, items: [{key,label,pct}], note}`；`items` 按 |pct| 降序。
    `base_time=None` ⇒ 还没有可用基准（历史尚未积累到收盘后的记录）。
    """
    out = {"base_time": None, "items": [], "note": None}
    base, base_time = _overnight_base()
    out["base_time"] = base_time
    if not base:
        out["note"] = "暂无基准（macro_history 还没有 A 股收盘后的快照）"
        return out
    for p_key, h_key, label in _OVERNIGHT_KEYS:
        b = _pnum((base.get(h_key) or {}).get("price"))
        c = _pnum((panel.get(p_key) or {}).get("price"))
        if not b or not c:            # ★ 纪律①：缺失就跳过，绝不填 0
            continue
        try:
            out["items"].append({"key": p_key, "label": label,
                                 "pct": round((c / b - 1) * 100, 2)})
        except (TypeError, ZeroDivisionError):
            continue
    out["items"].sort(key=lambda x: -abs(x["pct"]))
    return out


def _safe_overnight(panel: dict) -> dict:
    """`get_overnight_change` 的**失败静默**包装（纪律③：辅助信息绝不拖垮宏观快照）。"""
    try:
        return get_overnight_change(panel)
    except Exception as e:
        print(f"[macro] overnight change failed: {e}")     # ASCII（铁律⑥）
        return {"base_time": None, "items": [], "note": "计算失败"}


# ══════════════════════════════════════════════════════════════════════════
#  ★★ 2026-12-26（用户："外围市场25日是休盘的，导致拿到的是旧数据静态数据"）
#     美股/欧美休市日历 —— 判定「外盘静态旧数据」，绝不把上一交易日收盘涨跌
#     当成"今日变化"喂给复盘/规则/草稿。
#     · A股交易日 ∩ 欧美休市日（如 12-25 圣诞节）是最危险场景：A股照常复盘，
#       行情源（新浪/腾讯/东财）返回的是 12-24 收盘价且 change_pct 是 12-24
#       的涨跌幅，若不标注，LLM 会一边写"今日休市"、一边用旧涨跌推演"今日
#       通胀降温/风险偏好回暖"（12-25 三段复盘实测自相矛盾）。
#     · 纯函数、零 IO、手工表覆盖已录入年份；未录入年份只判周末（fail-open，
#       与 A股 HOLIDAYS 同纪律，**不编造假日**）。
#     · 只标注、不改数值、不填 0（0 会被读成"没涨跌"）—— 保留原始收盘数据。
# ══════════════════════════════════════════════════════════════════════════
_US_HOLIDAYS = {
    # NYSE 全年休市日（含周末顺延观察日；不含半日市如圣诞前夜/感恩节次日）
    2026: {
        "01-01": "元旦", "01-19": "马丁·路德·金日", "02-16": "总统日",
        "04-03": "耶稣受难日", "05-25": "阵亡将士纪念日", "06-19": "六月节",
        "07-03": "独立日(观察)", "09-07": "劳动节", "11-26": "感恩节",
        "12-25": "圣诞节",
    },
    2027: {
        "01-01": "元旦", "01-18": "马丁·路德·金日", "02-15": "总统日",
        "03-26": "耶稣受难日", "05-31": "阵亡将士纪念日", "06-18": "六月节(观察)",
        "07-05": "独立日(观察)", "09-06": "劳动节", "11-25": "感恩节",
        "12-24": "圣诞节(观察)",
    },
}


def us_market_closed(day: str = None) -> dict:
    """给定北京日期 `YYYY-MM-DD` 美股/欧美主要市场是否休市。

    返回 `{"day": str, "closed": bool, "reason": str}`；
    reason 为假日名 / "周末" / ""（开市）。**纯判定，不含任何数据修改**。
    """
    d = str(day or datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"))[:10]
    try:
        dt = datetime.strptime(d, "%Y-%m-%d").date()
    except ValueError:
        return {"day": d, "closed": False, "reason": ""}
    if dt.weekday() >= 5:
        return {"day": d, "closed": True, "reason": "周末"}
    md = dt.strftime("%m-%d")
    reason = _US_HOLIDAYS.get(dt.year, {}).get(md, "")
    return {"day": d, "closed": bool(reason), "reason": reason}


def external_stale_note(day: str = None) -> str:
    """外围休市时给下游（复盘 prompt / 宏观快照）的醒目静态数据声明；开市返回空串。"""
    st = us_market_closed(day)
    if not st["closed"]:
        return ""
    return (
        f"⚠️【外围休市·静态旧数据】{st['day']} 欧美主要市场因「{st['reason']}」休市，"
        "以下欧美盘品种（布伦特/WTI原油、伦敦金、白银、COMEX铜/伦铜、纳指期货、"
        "VIX、美债收益率、美元指数、离岸人民币、美股现货）的**价格与涨跌幅均为上一"
        "美股交易日收盘的静态数据，并非今日新发生的变化**。"
        "严禁据此推演『今日油价回落/今日通胀预期降温/今日风险偏好回暖/今日美元走强』"
        "等当日动态因果；涉及外盘的当日判断必须标注数据所属交易日，或降级为观察项。"
        "A股/港股/国内债/A50 等照常按各自交易日解读。"
    )


def _safe_sentiment() -> Optional[dict]:
    """A股情绪温度计（金十，含巴菲特指标/日成交额等 12 子项）—— 失败静默。

    ★ 2026-09-25（用户："巴菲特指标 94（过热）与温度 28.1（偏冷）并存，这正是『市场分歧明显』
      的体现，建议做成多空两栏对照，而不是埋在长句里"）⇒ 把温度计的 `subs`（**后端已按得分
      降序排好**，过热/过冷子项一目了然）暴露给工作台做两栏对照。
    ⚠️ 必须用 `peek_sentiment()`（**只读缓存、不拉网**）—— snapshot 是同步热路径，
      直接 `get_sentiment()` 在缓存冷时会阻塞最多 20s。冷缓存 ⇒ None ⇒ 前端显示「—」。
    """
    try:
        from app.flash.margin_sentiment import peek_sentiment
        return peek_sentiment()
    except Exception as e:
        print(f"[macro] sentiment peek failed: {e}")       # ASCII（铁律⑥）
        return None


def get_macro_snapshot() -> dict:
    """
    一份自包含的快照：面板 + 衍生指标 + 规则标签 + 方向分 + 市场温度。
    这份 JSON 就是喂给 LLM（或人工分析）的全部输入。
    """
    now = time.time()
    with _cache_lock:
        c = _cache.get("snapshot")
        if c and now - c["ts"] < TTL_SNAPSHOT:
            return c["data"]

    panel = get_macro_panel()
    notes = []

    # 数据新鲜度：面板各品种行情时间的最新值（非交易时段=最近收盘时间，可能不是今日）
    def _parse_quote_time(s):
        raw = (s or "").strip()
        if not raw:
            return None
        # 兼容新浪各字段族格式：标准 / 斜杠日期（恒科）/ 无冒号（国内期货）
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H%M%S"):
            try:
                return datetime.strptime(raw, fmt)
            except ValueError:
                continue
        # ★★ 2026-11-12：新浪美股族给的是 `Nov 11 11:43AM EST`，有两个坑：
        #   ① **无年份** ⇒ 必须补，否则 strptime 直接 ValueError（原来就漏在这里，
        #      导致 `data_time` 恒为 None、界面「数据截至」永远是 `—`）；
        #   ② 它是**美东时间**，而腾讯/恒科给的是北京时间 ⇒ 直接丢进 `max()`
        #      会差 13 小时，把"最新数据时刻"算错。
        #   ⇒ 先补年份（UTC 年；跨年 8h 边界可能差一年，仅影响 12-31/01-01），
        #     再统一换算成北京时间、去掉 tzinfo 与其它分支对齐。
        #   ⚠️ 固定 EST=-5 / EDT=-4；若来源误标时区会差 1 小时，对"数据截至"
        #      （分钟级展示）影响可忽略，比整条丢弃强。
        for suffix, off in (("EST", -5), ("EDT", -4)):
            if not raw.endswith(suffix):
                continue
            try:
                dt = datetime.strptime(raw, "%b %d %I:%M%p " + suffix)
            except ValueError:
                continue
            dt = dt.replace(year=datetime.now(timezone.utc).year,
                            tzinfo=timezone(timedelta(hours=off)))
            return dt.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
        return None
    quote_ts = [t for t in (_parse_quote_time(v.get("time")) for v in panel.values()
                            if isinstance(v, dict) and v.get("time")) if t]
    data_time = max(quote_ts).strftime("%Y-%m-%d %H:%M:%S") if quote_ts else None

    # 内部状态：市场温度（复用 market.py 的缓存逻辑）
    temperature = None
    try:
        from app.routers.market import market_temperature
        t = market_temperature()
        if isinstance(t, dict) and t.get("temperature") is not None:
            temperature = t["temperature"]
    except Exception as e:
        print(f"[macro] 市场温度获取失败: {e}")

    # 北向（★ 2024-08-19 起已**停止披露** ⇒ 恒为 0；用 None 表示"不可用"而非当作 0 分）
    #   ⚠️ 原文案"北向资金盘中不可用（2024起仅盘后披露）"是**事实错误** —— 交易所是
    #      **完全停止披露北向净流入**（改为季度披露持股），而非"盘中不给、盘后给"。
    #      这里仍用真值判断 `nb.get("total_net")` ⇒ 0 被过滤为 None（行为本就正确）。
    northbound_net_yi = None
    # ★★ 2026-10-29（线上日志：每分钟 2~3 条「北向资金抓取失败: Expecting value...」）：
    #   交易所自 **2024-08-19 起完全停止披露**北向净流入（改为季度披露持股）——
    #   这段代码的注释自己都写着这件事，**却仍然每轮去抓一次** ⇒ 外部请求 100% 失败、
    #   日志刷屏、还占着与其它东财请求共享的冷却预算。
    #   ⇒ 默认**直接跳过**（`northbound_net_yi=None` 下游早已正确处理：不计分、只加 note），
    #     若将来官方恢复披露，置环境变量 `NORTHBOUND_ENABLED=1` 即可恢复抓取。
    if os.environ.get("NORTHBOUND_ENABLED") == "1":
        try:
            from app.eastmoney import get_northbound
            nb = get_northbound()
            if nb and nb.get("total_net"):
                northbound_net_yi = round(nb["total_net"] / 1e8, 1)   # 元 → 亿
        except Exception:
            pass
    if northbound_net_yi is None:
        notes.append("北向资金净流入自 2024-08-19 起已停止披露（交易所调整），内部状态仅用市场温度")

    triggered, group_scores, score, level, details = evaluate_rules(
        panel, temperature, northbound_net_yi)
    # ★★ 2026-10-28：**每组对总分的实际贡献**（分）。
    #   原来只给 `group_scores`（-1~1 的归一值），用户看到 `global: -0.065` 完全不知道
    #   这意味着几分 —— 而实际它只扣了 2.3 分。把"权重 × 组得分 × 100"直接算出来，
    #   "为什么是强多"就能一眼拆开：china +17.4 / global -2.3 / commodity +1.7。
    group_contrib = {g: round(w * group_scores.get(g, 0.0) * 100, 1)
                     for g, w in GROUP_WEIGHTS.items()}

    # ★ 2026-09-25：多市场交易时段 —— 复用 `flash/rules.get_market_clock()` 的**唯一实现**
    #   （该函数注释声明"全项目唯一实现"，故此处 import 而非前端再写一套，避免口径漂移）。
    #   用途：工作台顶栏标注"当前哪个外盘在开市"。动因（用户 2026-09-25）：外盘 24h 连续，
    #   **同一个涨跌幅在不同时段含义不同** —— A 股收盘后新涨的 0.5% 需要消化（重要），
    #   A 股收盘前就有的 0.5% 昨天已反映（不重要），界面必须能区分。
    #   失败静默：时钟不该拖垮整个宏观快照。
    clock = None
    try:
        from app.flash.rules import get_market_clock
        clock = get_market_clock()
    except Exception as e:
        print(f"[macro] market clock failed: {e}")        # ASCII（铁律⑥）

    # ★★ 2026-12-26：外围休市标注（纯观察，不改数值、不填 0）
    _ext = us_market_closed()
    _ext_note = external_stale_note()
    if _ext_note:
        notes.append(_ext_note)

    snapshot = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
        "data_time": data_time,
        "external_closed": _ext,          # {day, closed, reason} —— 顶栏/前端可标注"外围休市·静态数据"
        "external_stale_note": _ext_note,  # 开市为空串；休市为醒目声明
        "rules_version": RULES_VERSION,
        # ★ 2026-11-14：机器可验的**规则指纹**（详见 `rules_fingerprint`）。
        #   与 `rules_version` 并存：前者给人看、靠人工维护；后者靠算，
        #   用来抓「改了阈值但忘改版本号」（同版本号却指纹不同 = 口径漂移）。
        #   `save_macro_daily` 存的是整个 snapshot ⇒ 加这一行就自动落库，
        #   **不需要改表结构**。
        "rules_fingerprint": rules_fingerprint(),
        "panel": {k: v for k, v in panel.items() if not k.startswith("_")},
        "derived": panel.get("_derived", {}),
        "rules_triggered": triggered,
        # ★★ 2026-10-28（用户："项目缺少解释性输出"）：**全部规则**的逐条评估（含未触发）。
        #   只给 `rules_triggered` 时，用户看到的永远是"系统算了什么"，
        #   看不到"系统**没算**什么以及为什么" —— 那正是"原油涨了却判强多"这类困惑的根源。
        #   每条含 `hit/note`：未触发的会写清"落在无信号区间"或"未达阈值"。
        "rules_detail": details,
        "tags_bull": [t["tag"] for t in triggered if t["direction"] > 0],
        "tags_bear": [t["tag"] for t in triggered if t["direction"] < 0],
        "direction": {
            "score": score,
            "level": level,
            "advisory": _LEVEL_ADVISORY[level],
            "group_scores": group_scores,
            # ★ 2026-10-28：每组对总分的**实际贡献（分）**，与 `group_scores` 并存
            #   （前者是 -1~1 的归一值、后者是分数），拆解"为什么是这个等级"靠它。
            "group_contrib": group_contrib,
        },
        "market_temperature": temperature,
        "northbound_net_yi": northbound_net_yi,
        "clock": clock,
        # ★ 2026-09-25（用户需求 P1）：自上次 A 股收盘以来的外盘累计变化 —— 回答
        #   "A 股开盘前若不知道外盘在这段时间走了多少，就会漏东西"。纯展示、失败静默。
        "overnight": _safe_overnight(panel),
        # ★★ 2026-09-29（P2 用户："继续做 IM 基差"）：股指期货基差（IF/IH/IC/IM 当月+次月）
        #   —— 北向实时额停披后的「内资情绪 / 对冲需求」温度计。
        #   ⚠️ **纯展示层，不进决策链**；口径与三条边界见 `get_index_futures_basis` 注释。
        #   失败静默（None ⇒ 前端整块不渲染），绝不拖垮宏观快照。
        "futures_basis": panel.get("_futures_basis"),
        # ★ 2026-09-25：情绪温度计（含巴菲特指标/日成交额等）—— 供工作台做"过热 vs 过冷"
        #   两栏对照。⚠️ peek（只读缓存不拉网），冷缓存返回 None。
        "sentiment": _safe_sentiment(),
        "notes": notes,
    }
    with _cache_lock:
        _cache["snapshot"] = {"data": snapshot, "ts": now}
    # ★ 2026-10-28：等级变化留痕（纯观察、失败静默）—— 详见 `log_signal` 上方注释。
    #   放在缓存写完之后：即使留痕失败，快照本身已经可用。
    log_signal(level, score, group_contrib, triggered)
    return snapshot
