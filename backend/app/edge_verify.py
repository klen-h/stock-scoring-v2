"""
================================================================================
【文件作用】预登记验证脚本的**月度自动复核**（2026-09-30，P1 收尾）
================================================================================
【为什么需要（本轮查出来的真缺口）】
  项目有若干**预登记**验证脚本，判定标准都写死在各自脚本头：
    · `scripts/gate_ready_backtest.py`      —— 闸门 `ready==3`（**唯一买入入口**）联合期望值
    · `scripts/sector_momentum_edge_check.py` —— 板块动量延续性（因子层）
    · `scripts/event_live_review.py`        —— E2 实盘样本复核（能否先行解除 defensive）
    · `scripts/reversal_composite_edge_check.py` —— 反弹 vs 反转组合（★ 2026-10-10 P1-1 新增）
  2026-09-30 全仓 grep 发现：**这些脚本当时没有任何调用方** ⇒ 只能人工想起来跑。
  而它们的结论**完全取决于样本**（"样本是时钟，开发加速不了"）——
  **样本够了却没人跑 = 白等**。本模块把它们接进**月度日批**，到点自动出结论。
  样板：`task_subfactor_ic`（每月首个交易日随日批跑 + 分级推送 + 落库留痕）。

【口径纪律（别破坏）】
  · 本模块**只读**：跑脚本、汇总、落库 report_store、推企微。**不改任何生产表**，
    也不改任何脚本的判据（判据一律留在脚本头，改判据须在那份脚本里新开一节）。
  · 幂等：结果落 `report_store`（tag=`verify_monthly`，名字带月份）⇒ 复用日批既有的
    `_monthly_due()` 闸门判"本月是否已复核"，**不自建第二套幂等**。
  · 推送分级（同 `_push_ic_summary` 的教训）：**有结论才推**（`force=True`，关键结论），
    全 INSUFFICIENT ⇒ **不推**（月月推"还没样本"是噪音），但照样落库 + 打日志。

【结构化约定（本模块与三个脚本的契约）】
  脚本加 `--json` ⇒ 在**人类可读输出的末尾追加一行 JSON**（不改变默认行为、不抑制正文）：
    {"script": "<名>", "verdict": "PASS|FAIL|PARTIAL|INSUFFICIENT|SKIPPED|ERROR",
     "n": <当前样本数>, "need": <门槛>, "unit": "<单位>", "detail": "<一句话>"}
  本模块取**最后一行 `{...}`** 解析（脚本正文/警告照常打印，人跑 `--json` 也看得懂）。

  ★ 2026-12-13 新增 `SKIPPED` 语义（B5 收口）：脚本依赖**本地大库**（gitignore，线上没有）
    时，由本模块在**启动前**判定并直接返回 SKIPPED，**不跑脚本**。为什么必须新增一个
    verdict 而不是复用 INSUFFICIENT：INSUFFICIENT 的措辞是"样本不足"，会把
    "环境缺失"伪装成"还没攒够数据"，让人以为再等等就有了（2026-10-14 已踩过一次）。
    SKIPPED 与 INSUFFICIENT 一样**不推送**（同属"没有结论"），但月度报告里措辞不同、可区分。
================================================================================
"""
import json
import os
import subprocess
import sys
from typing import Dict, List

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BACKEND_DIR))
REPORT_TAG = "verify_monthly"
RUN_TIMEOUT = 900          # 单脚本上限 15 分钟（月度任务；实测三者合计 <1 分钟）

# ══════════════════════════════════════════════════════════════════════════
# ★★ 2026-12-13（PLAN_NEXT §B5 收口）：依赖**本地大库**的脚本，线上环境判 SKIPPED
# ══════════════════════════════════════════════════════════════════════════
# 背景（每月在产生误导数字）：这两个脚本的价格源优先用本地 `data/zzshare_daily.db`
#   （4.2GB，gitignore）——Render 上**不存在** ⇒ 自动退回 `pack_source` 数据包。
#   备源本身有覆盖率门保护（覆盖不足禁止 KILL），但**覆盖率够高时仍会 emit 一条
#   PARTIAL**，而它的数字与本地 428 日定案口径（`PLAN_LHB_BACKFILL.md` §9）**不同**。
#   ⇒ 月度企微/报告里出现"两套龙虎榜结论"，用户无法判断该信哪一条。
#
# 处置（方案①：注册表加显式 skip）：
#   · 库存在 ⇒ 正常跑（本地全口径，复检有意义）；
#   · 库缺失 ⇒ **不跑**，直接 SKIPPED + 明确 detail，绝不产出备源口径的数字。
#   ⚠️ 为什么不是"直接删注册"：删了就等于这两个假设**重新变成没人跑的白等**，
#      与 truthiness 纪律相反。保留注册 + 环境判定，才能在本地跑出定案复检。
#   ⚠️ 根治（方案③）是 `PLAN_NEXT §B5` 的"裁剪版数据 → Pages → Render"立项，仍未做。
_LOCAL_DB_REQUIRED = {
    "lhb_edge_check": "data/zzshare_daily.db",
    "lhb_executability_check": "data/zzshare_daily.db",
}

# (脚本名, 中文说明, 预登记门槛, 单位)
SCRIPTS = (
    ("gate_ready_backtest", "闸门 ready==3 联合期望值（唯一买入入口）", 30, "快照日"),
    ("sector_momentum_edge_check", "板块动量延续性（是否可当因子）", 30, "交易日"),
    ("event_live_review", "E2 实盘复核（能否先行解除 defensive）", 10, "E2 触发日"),
    # ★ 2026-10-10 新增（P1-1，PLAN_RESERVE_SIGNALS §6.3）：「反弹 vs 反转」组合信号
    #   （跌过一波 + 金银比 risk-on 确认）。判据预登记在该脚本头（GO/DOWNGRADE/KILL +
    #   block bootstrap B=10000 + 复利净值 + 分年分解）；接进来即"到点自动出结论"，
    #   避免重蹈"脚本写了但没人跑 = 白等"的覆辙（本模块存在的原因）。
    ("reversal_composite_edge_check", "反弹vs反转组合（金银比 risk-on 确认）", 30, "信号日"),
    # ★ 2026-10-10 新增（P1-2，PLAN_RESERVE_SIGNALS §6.4）：把两个**孤儿/纯归档**数据源
    #   接成候选信号并预登记 —— `flow_consec`（连续主力净流入，原先算了没消费方）与
    #   龙虎榜净买强度（`lhb.py` 原先只归档不信号化）。两者都**只做展示/观察**，
    #   进决策链须看这里每月跑出的结论（判据预登记在各自脚本头）。
    ("flow_consec_edge_check", "连续主力净流入分档（孤儿字段信号化）", 5000, "观测"),
    ("lhb_edge_check", "龙虎榜净买强度（候选信号，含覆盖率门）", 300, "上榜事件"),
    # ★ 2026-10-10 新增（P2-1，PLAN_RESERVE_SIGNALS §6.5）：`intraday_path`（自建分时归档）
    #   的**第一个消费方** ——「午盘前跌>1% → 午后拉升/次日」。补上 P1-1 结论里最缺的
    #   **日内拼图**（日线看不到 V 型）。
    #   ⚠️ **时钟属性**：`intraday_path` 自 2026-10-09 起累积（腾讯分时只有当日）⇒ 初期必然
    #   INSUFFICIENT；接进来后到点自动出结论并推送（本模块存在的原因就是"别让脚本白等"）。
    ("intraday_midday_reversal_check", "午盘跌>1%的午后/次日（日内反转）", 30, "交易日"),
    # ★ 2026-10-11 新增：龙虎榜**可执行性终验**（入场点从「上榜日收盘」换成「**次日开盘**」）。
    #   定案（`lhb_edge_check`）是"收盘→收盘"口径 +4.29pct；本脚本回答"**能不能真赚到**"——
    #   首跑即结论：**+1.44pct / CI 跨 0 ⇒ 多头侧不成立**，落脚为**风险/回避标签**。
    #   接进来是为了**窗口增长后自动复检**（`lhb_history` 只有 5 个月、单一市况）。
    ("lhb_executability_check", "龙虎榜可执行性（次日开盘口径）", 300, "上榜事件"),
    # ★★ 2026-11-13 新增：**风格分化是否可交易**（用户选 ③，AI 落地）。
    #   背景：同批实测上证50 -0.83% vs 创业板 -4.36%（方向错代价 5 倍），
    #     且分化度分组看着有区分力（≥3pp 组 -2.46% vs <3pp 组 -5.80%）。
    #   首跑即结论（**别重复研究**）：
    #     · V1 择时（权重/空仓）**-22.69pp FAIL** —— 90% 时间空仓，错过基准上涨；
    #     · V2 轮动（权重/成长）+29.75pp，但"一直持成长"也有 **+24.25pp**
    #       ⇒ **剔 β 后真实增量仅 +5.50pp，样本外前半 -0.098pp、P=0.317**
    #       ⇒ **PARTIAL，不足以支撑改模拟盘策略**。
    #   接进来是为**月度自动复检**：样本增长后可能从 PARTIAL 走向 PASS/FAIL。
    ("style_timing_edge_check", "风格分化可交易性（含剔 β 对照）", 30, "决策点"),
    # ★★ 2026-11-13 新增：**历史类比是否有预测力**（用户选 ④，AI 定口径并落地）。
    #   做法：把"类比"做成可证伪的 kNN 预测器 —— 用最相似 K 天的 T+5 收益
    #     预测今天之后，看 IC；并设两个对照（随机 K 天 / **不用相似性取全历史均值**）。
    #   首跑即结论（**别重复研究**）：**FAIL**。
    #     · 首版每天一个预测点（重叠）→ IC **+0.30**，看似很强；
    #     · 修正为**步长=5、不重叠**后 → IC **-0.088**、P=0.80、样本外两段均负。
    #     ⇒ +0.30 是**重叠样本的自相关幻觉**（相邻 5 点共享 4 天未来行情）。
    #   ⚠️ 这条经验比结论更重要：**任何"预测 T+N"的检验，预测点必须不重叠**。
    ("history_analogy_check", "历史类比可预测性（kNN + 不重叠样本）", 80, "预测点"),
    # ★ 2026-10-11 新增：影子榜（评分衰减）灰度验证的**预登记检验** —— 此前只有探索工具
    #   （`compare_shadow_rank.py`：只报绝对收益、无显著性检验），而"评分权重/衰减解冻"是
    #   **决策链变更**，必须用**超额口径（剔 β）+ 配对聚类 bootstrap + 预登记判据**。
    #   到期待 ≥20 个快照日（约一个月）才有决策力 ⇒ 现值必然 INSUFFICIENT（正确行为）。
    ("shadow_rank_edge_check", "影子榜衰减灰度（超额+配对bootstrap）", 20, "到期快照日"),
    # ★ 2026-10-11 新增：**评分系统本身的预测力**（预登记 `PLAN_SCORE_EDGE.md` §4 v1.1 冻结）。
    #   这是本项目唯一长期免检的核心假设 —— 外围信号全过了预登记，评分没过（见该文件 §1
    #   与 `SIGNAL_STATUS` 的自供状）。判据：主判据 T+5「次日开盘建仓」超额（vs **可取价池**等权，
    #   941 只 ≈ 评分宇宙 42%）≥ +0.60pt 且聚类 bootstrap 单侧 P≤0.05 且 T+10 同向 ⇒ GO(=PASS)；
    #   KILL(=FAIL) 用**等效性式**（95% 上界 ≤ +0.30pt 或显著为负）防"低功效误杀"；5/10/20 全报。
    #   T+5/T+10 样本已达标（25/21 个到期日）；T+20 约 10-23、分层（ranking_live）约 11 月中。
    #   ★ 窗口无 offensive 市况、signal='buy' 恒 0 ⇒ 结论限定于「禁买市里最不差的 50 只」。
    ("score_edge_check", "评分 Top50 预测力（次日开盘超额）", 20, "到期快照日"),
    # ★★ 2026-10-19 新增：**板块联动筛选**（判据冻结于 `PLAN_SECTOR_LINKAGE.md` v1.0）。
    #   A 段：行业 ret5 前 30% 且 >0 ⇒ 未来 5 日是否跑赢同日全行业等权（本机 21 年库优先，
    #          Actions 上回退 PG 窗口函数，样本约 700 交易日）；
    #   B 段：既有快照日的「过滤版 Top50 vs 原版」T+5 超额差（配对聚类 bootstrap）。
    #   GO 需 A、B 双 PASS 且用户拍板；KILL ⇒ `SECTOR_LINKAGE_MODE` 定案 off。
    #   ⚠️ 影子期样本从 2026-10-19 起积累，B 段前期必然 INSUFFICIENT（正确行为）。
    ("sector_linkage_edge_check", "板块联动筛选（行业强度 + 快照A/B）", 20, "到期快照日"),
    # ★ 2026-10-11 新增：**market_regime 判市框架的增量价值**（判据冻结于 `PLAN_NEXT.md`
    #   §C1【附 A】v1.0）。评分 KILL 之后它是全项目最大的未检验假设（门控权重/仓位/战法白名单）。
    #   主判据：跟随 regime（defensive ⇒ 次日 0.5 仓）的 20 日窗口增量 vs **永远满仓** ≥ +1.0pt
    #   且聚类 P≤0.05 且 vs **永远半仓** > 0 ⇒ GO；KILL 用等效性式（≤0 且上界 ≤ +0.50pt）。
    #   regime 用确定性规则**回填重算** 2023-08 起（696 判定日，与实时记录重叠段一致率 100%，
    #   标注"非实时口径"）⇒ 样本即刻达标，**首跑即可出结论**。
    ("regime_edge_check", "regime 判市框架增量（vs 满仓/半仓）", 25, "20日窗口"),
    # ★★ 2026-10-15 新增：**「缩量调整→放量启动」形态**（用户 C 项；判据冻结于
    #   `PLAN_PATTERN_LAUNCH_EDGE.md` v1.0）。★ 特殊性：该形态在**全历史**上已被看过三次
    #   （A 参数网格 / B 成本可执行性 / 研究工具）⇒ 同一段历史**无检验力**（参数正是从它身上
    #   挑出来的）⇒ 判据**只对前瞻样本生效**（`pattern_scan_daily.date ≥ 2026-10-15`）。
    #   主判据 T+10 净超额（扣 0.30% 成本）≥ +1.00pp ∧ 聚类单侧 P≤0.05 ∧ T+20 同向 ⇒ GO；
    #   KILL 用等效性式（95% 上界 ≤ +0.30pp 或显著为负）；闸门 ≥20 独立信号日 ∧ ≥120 观测。
    #   ★ 全链路**只读 Postgres**（pattern_scan_daily + backtest_prices）⇒ **可安全注册**
    #   （对照：mf_edge_check 与两个 LHB 脚本因依赖本地大库而**刻意不注册**，见文末说明）。
    #   日均命中约 0~2 只（995 只池）⇒ 初期必然 INSUFFICIENT（正确行为）。
    ("pattern_launch_edge_check", "缩量启动形态（前瞻预登记）", 120, "T+10 到期观测"),
    # ★★ 2026-10-25 新增（评分分市况重构 §7 判据冻结 v1.0 / 用户拍板）：**H2' 阴跌防御
    #   影子榜**前瞻判定。判据：前瞻阴跌段（eq_anchor=bear_slow，上线日 2026-10-23 起）
    #   defensive 榜 vs base 榜超额差 ≥ +0.10pt/日 且段聚类 P≤0.05 ⇒ GO(=PASS，动生产
    #   仍须用户拍板)；95%CI 上界 ≤0 ⇒ KILL(=FAIL)；样本闸 ≥10 前瞻阴跌段。
    #   历史段仅 in-sample 定参（δ=0.80 银行组，reports/insample_defensive_params_*），
    #   不作判。全链路只读 Postgres（shadow_rank_daily/eq_anchor_history/backtest_prices）。
    ("defensive_edge_check", "阴跌防御影子榜（前瞻段 GO/KILL）", 10, "前瞻阴跌段"),
    # ★★ 2026-10-25 新增（同方案 H3）：**市况锚双口径**并跑对比——机制指标非收益指标。
    #   判据：双锚交集 ≥60 日 且 方向错配率（offensive↔defensive 对撞）≥30% ⇒
    #   PASS（=切锚必要性成立；切评分权重挂点须用户拍板）；无 KILL 语义（持续跟踪）。
    #   只读 Postgres（market_regime_history + eq_anchor_history）。
    ("eq_anchor_check", "市况锚双口径（300锚 vs 等权锚错配率）", 60, "双锚交集日"),
    # ★★ 2026-12-20 新增：**消息映射「主力净流入Top5」独立前瞻影子**（预登记
    #   `PLAN_JIN10_FLOW_TOP5_FORWARD_SHADOW.md`；实现 `app/jin10_map_shadow.py`，日批同名任务每日采样）。
    #   判据只对前瞻样本生效（2026-12-21 起）：样本内 8 日是"5 条规则里事后挑出的最好一条"
    #   （NEAR，胜率 CI 38~70%），不能当期望。中期查看（≥30 笔且≥6 映射日）只许 KILL；
    #   主判据点 ≥60 笔且≥12 映射日；终判后冻结采样。
    #   全链路只读 Postgres（自建的 jin10_map_shadow 两张表）⇒ 可安全注册；初期必然 INSUFFICIENT。
    #   `--json` 的默认动作是只读 report（写库须显式 `--action run`）；结论映射 PASS / NEAR→PARTIAL / KILL→FAIL。
    ("jin10_map_shadow", "消息映射·主力净流入Top5（独立前瞻影子）", 60, "已成交笔"),
    # ⚠️ **`hotspot_precursor_check` 已移除**（2026-12-13 当日注册→当日移除，留痕防再加回）：
    #   首跑 = INSUFFICIENT（189/200）⇒ 回补金十历史到 2026-07 后重跑 = **PARTIAL**
    #   （全量口径 T+5 差 +0.072pp、P=0.41）；
    #   同日按用户要求缩窄到"政策+美国"两类再跑 = **仍是 PARTIAL 且更弱**
    #   （+0.057pp、P=0.46）。
    #   ⇒ 判据（`PLAN_HOTSPOT_PRECURSOR_V2.md` §5）预先写死"两个口径都跑不出来就收工、
    #     不再排期复检"，故移除。再跑只是重复同一条结论，属于"月月推没结论"的噪音。
    #   ★ 脚本保留：`scripts/hotspot_precursor_check.py --focus policy_us` 可人工复现。
    # ⚠️ **`limitup_cluster_edge_check`（板块效应→连板）刻意【不】注册**（2026-12-13，同日跑完即收工）：
    #   预登记 KILL（`PLAN_LIMITUP_CLUSTER_EDGE.md` §7）：连板率差 +2.09pct 虽显著，
    #   但次日开盘买入的超额差 −0.227pp、T+3 −0.975pp（CI 全负）⇒ 溢价在开盘即被定价完。
    #   不注册有**两个**理由（与 `lhb_youzi_edge_check` 同处置）：
    #   ① 结论已定案，月度复检只会重复同一句话，属"月月推没结论"的噪音；
    #   ② 它依赖本地 4.15GiB `data/zzshare_daily.db`，线上必然 SKIPPED（若注册还得占一条 `_LOCAL_DB_REQUIRED`）。
    #   ★ 脚本保留：`python scripts/limitup_cluster_edge_check.py --gate-only|--json` 可人工复现。
    #   ⚠️ 别再以"打板/连板/板块效应/跟随"名义立规则；换窗口或换行业映射都是同一批数据的再挖。
    # ★★ 2026-10-14：**`mf_edge_check`（主力节奏）刻意【不】注册** —— 已评估后移除。
    #   理由（环境错配，不是判据问题）：本模块的 `run_monthly` 由**日批在 Render 上**调用，
    #   而该脚本依赖本地回填库 `backend/data/mf_edge_daily.db`（~300MB，**gitignore**）
    #   ⇒ 线上拿不到 ⇒ 会报**假 INSUFFICIENT**（措辞"样本不足"，实为环境缺失）—— 月度报告
    #   判据与结论已冻结/落档（`PLAN_MAINFORCE_EDGE.md` §4/§9/§11：T+5/T+10/T+20 三 PARTIAL），
    #   需要复跑时**在持有本地库的环境手动跑**（脚本 `--json` 契约已备）。
    #   若要恢复自动化：先做 `PLAN_NEXT §B5` 的"裁剪版数据 → Pages → Render"立项。
    #
    # ★★ 勘误（2026-12-13，B5 收口时查明）：**两个 LHB 脚本其实一直在 SCRIPTS 里**
    #   （见上方 `lhb_edge_check` / `lhb_executability_check` 两行 + `_LOCAL_DB_REQUIRED`）。
    #   原文那句"两个 LHB 脚本也**不注册**"是**错的**，且这个错误注释挂了两个月 ——
    #   危害在于：谁都以为线上没跑，实际线上每月都在跑，跑的是 pack 备源口径（数字与定案不同）。
    #   现在改为"注册保留 + 环境判定"：线上 SKIPPED（不产数字）、本地全口径正常复检。
    #   ★ 教训：**注释里的"不注册"不能当运行事实读，必须看 SCRIPTS 元组本身。**
)
# 视为"有结论"的 verdict（除 INSUFFICIENT / SKIPPED 外都值得让用户知道；ERROR 属运维信号也要推）
#   ★ SKIPPED 与 INSUFFICIENT 同属"没有结论"⇒ 不推企微（月月推"跳过了"同样是噪音），
#     但落库的月度报告里措辞不同，能区分"环境缺失"与"样本不足"。
_NO_VERDICT = {"", "INSUFFICIENT", "SKIPPED", None}


def _parse(stdout: str, name: str) -> Dict:
    """取输出里**最后一行 JSON**（脚本约定）；解析不出 ⇒ ERROR（含 stderr 尾巴便于排查）。"""
    for line in reversed((stdout or "").splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    obj.setdefault("script", name)
                    return obj
            except ValueError:
                continue
    return {"script": name, "verdict": "ERROR",
            "detail": "未取到结构化结论（脚本未加 --json？或运行失败）"}


def run_script(name: str) -> Dict:
    """跑单个验证脚本（`--json`）并解析结论。任何异常都折成 ERROR，不抛出。"""
    path = os.path.join(ROOT, "scripts", f"{name}.py")
    meta = next((s for s in SCRIPTS if s[0] == name), None)
    if not os.path.exists(path):
        return {"script": name, "verdict": "ERROR", "detail": f"脚本不存在: {path}"}
    # ★★ 2026-12-13（B5）：本地大库缺失 ⇒ **不跑**，直接 SKIPPED。
    #   为什么不是"跑了再说"：脚本会自动退回 pack 备源，产出**与定案不同的数字**
    #   （覆盖率够高时甚至 emit PARTIAL），月度报告里就是两套龙虎榜结论并存。
    #   宁可明确说"跳过了"，也不给一个口径不同的结论 —— 这是本项目"缺失≠不满足"的延伸。
    req = _LOCAL_DB_REQUIRED.get(name)
    if req and not os.path.exists(os.path.join(ROOT, req)):
        return {"script": name, "verdict": "SKIPPED", "n": 0,
                "need": meta[2] if meta else None,
                "unit": meta[3] if meta else "",
                "detail": (f"本地数据缺失（{req}）⇒ 跳过未跑：备源口径与定案口径"
                           f"数字不同，不作结论（复检请在持有该库的环境跑）")}
    try:
        # ★★ 编码必须显式钉死（2026-09-30 实测踩到）：`text=True` 会用**系统默认编码**
        #   解码子进程输出 —— Windows 上是 GBK，而脚本正文/JSON 都是 UTF-8 中文
        #   ⇒ `UnicodeDecodeError` ⇒ stdout 为空 ⇒ **三个脚本全被误判成 ERROR
        #   ⇒ 月度复核会推三条假的"运行异常"**。两道保险：
        #     ① 子进程 `PYTHONIOENCODING=utf-8`（让它以 UTF-8 输出）
        #     ② 本侧 `encoding="utf-8", errors="replace"`（绝不让解码异常冒泡）
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        p = subprocess.run([sys.executable, path, "--json"], cwd=ROOT, env=env,
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=RUN_TIMEOUT)
        res = _parse(p.stdout or "", name)
        if res.get("verdict") == "ERROR":
            tail = ((p.stderr or "") + (p.stdout or ""))[-300:].replace("\n", " ")
            res["detail"] = f"{res.get('detail', '')}｜输出尾部: {tail}"
    except subprocess.TimeoutExpired:
        return {"script": name, "verdict": "ERROR", "detail": f"超时（>{RUN_TIMEOUT}s）"}
    except Exception as e:
        return {"script": name, "verdict": "ERROR", "detail": str(e)[:200]}
    if meta:
        res.setdefault("need", meta[2])
        res.setdefault("unit", meta[3])
    return res


def _verdict_cn(v: str) -> str:
    return {"PASS": "✓ 通过", "FAIL": "✗ 未通过", "PARTIAL": "◐ 部分达标",
            "INSUFFICIENT": "… 样本不足",
            # ★ 2026-12-13：与 INSUFFICIENT 刻意用不同措辞 —— 环境缺失不是"再等等就有了"
            "SKIPPED": "⤼ 已跳过（本地数据缺失，未跑）",
            "ERROR": "⚠️ 运行异常"}.get(
                (v or "").upper(), v or "—")


def _progress(r: Dict) -> str:
    """进度文案（INSUFFICIENT 时最有价值：还差多少）。缺失字段不猜 ⇒ 留空。"""
    n, need, unit = r.get("n"), r.get("need"), r.get("unit") or ""
    if n is None:
        return ""
    if need:
        return f"（{n}/{need} {unit}）"
    return f"（{n} {unit}）" if unit else f"（{n}）"


def format_markdown(results: List[Dict]) -> str:
    """汇总 markdown（落库 + 企微共用同一份，避免两套文案漂移）。"""
    lines = ["### 预登记验证 · 月度复核", "",
             "> 口径：各脚本的判据都**预登记在各自脚本头**（改判据须在那里新开一节并注明日期）；",
             "> 本表只汇总它们自己的结论，**不重算、不改判据**。" , ""]
    for r in results:
        name = r.get("script") or "?"
        cn = next((s[1] for s in SCRIPTS if s[0] == name), "")
        lines.append(f"**{cn or name}**（`{name}`）")
        # ★ SKIPPED 不显示进度：`（0/300 上榜事件）` 会被读成"还差 300 个样本"，
        #   但真实原因是环境缺失、跑都没跑 —— 进度条在这里是误导。
        prog = "" if (r.get("verdict") or "").upper() == "SKIPPED" else _progress(r)
        tail = f" {prog}" if prog else ""          # 顺手修掉"**  （3/20）"的双空格
        lines.append(f"- 判定：**{_verdict_cn(r.get('verdict'))}**{tail}")
        if r.get("detail"):
            lines.append(f"- {r['detail']}")
        lines.append("")
    done = [r for r in results if (r.get("verdict") or "") not in _NO_VERDICT]
    if not done:
        # ★ 全 SKIPPED 与"全等样本"是两回事，尾部文案必须分开，否则又回到
        #   "把环境缺失伪装成样本不足"的老问题。
        skipped = [r for r in results
                   if (r.get("verdict") or "").upper() == "SKIPPED"]
        if skipped and len(skipped) == len(results):
            lines.append("> 本轮**全部跳过**（本地数据缺失）—— 不是等样本，"
                         "复检请在持有本地库的环境跑。")
        else:
            lines.append("> 全部仍在**等样本**（样本是时钟，开发加速不了）；"
                         "到点会自动出结论并推送，**不必人工跑**。")
    return "\n".join(lines)


def _save(md: str, day: str) -> str:
    """落 `report_store`（顺手进「回测中心」）+ 作为 `_monthly_due` 的幂等判据。"""
    try:
        from app.backtest import report_store
        name = f"verify_monthly_{str(day)[:7]}"
        ok = report_store.save_report(name, md, tag=REPORT_TAG)
        return f"已落库 {name}" if ok else "落库失败（仅日志）"
    except Exception as e:
        print(f"[edge_verify] report save failed: {str(e)[:80]}")     # ASCII（铁律⑥）
        return f"落库异常（仅日志）: {str(e)[:60]}"


def run_monthly(push: bool = True) -> str:
    """月度入口（日批任务调用）。返回**ASCII** 摘要（日批日志用，铁律⑥）。

    ★ 推送分级：有结论（含 ERROR）⇒ `force=True` 推企微；全 INSUFFICIENT ⇒ 只落库不推。
    """
    from app.flash.rules import latest_completed_trading_day
    day = latest_completed_trading_day()
    results = [run_script(s[0]) for s in SCRIPTS]
    md = format_markdown(results)
    store_note = _save(md, day)
    done = [r for r in results if (r.get("verdict") or "") not in _NO_VERDICT]
    head = (f"[edge_verify] {day} verdicts="
            + ",".join(f"{r.get('script')}:{r.get('verdict')}" for r in results)
            + f" concluded={len(done)}/{len(results)}")
    if not done:
        return head + " (all insufficient, not pushed)"
    if not push:
        return head + " push=off"
    try:
        from app.flash import wechat
        if not wechat.WECHAT_WEBHOOK:
            return head + " (no webhook, not pushed)"
        title = ("⚠️ 预登记验证有结论" if any(
            (r.get("verdict") or "").upper() in ("PASS", "FAIL", "PARTIAL") for r in done)
            else "⚠️ 预登记验证运行异常")
        # force=True：预登记结论是"能不能证明有用"的唯一证据来源，属关键通知
        #   （同 regime_alert / E2 的稀有信号口径）；频次天然受月度闸门限制。
        # ★ 2026-11-08（回测审视 P-3）：影子/结论时钟对账——影子期"永远影子"、
        #   命题到期没人裁决、回测样本断档，三类失忆靠月度推送机械化防住。
        _clock = clock_lines()
        if _clock:
            md += "\n\n**⏰ 影子/结论时钟对账**\n" + "\n".join(
                "· " + x for x in _clock)
        wechat.push_markdown_batched(title, md, force=True)
        return head + " pushed"
    except Exception as e:
        print(f"[edge_verify] push failed: {str(e)[:80]}")
        return head + " push-error"


# ══════════════════════════════════════════════════════════════════════════
# 影子/结论时钟对账（回测审视 P-3，2026-11-08）——月度推送尾部固定追加
# ══════════════════════════════════════════════════════════════════════════
def auction_sample_days() -> int:
    """有**真实竞价数据**的交易日数（B1「竞价强度回测」的样本进度）。

    ★★ 2026-12-20 修正：旧口径只看 `auction_count` 非空 —— 而 `market_emotion_daily` 的竞价列
    在 09:25 定稿前写入时是 **'0'**（腾讯"今开"未出；旧写窗口 [9:15, 9:25) 恰好把定稿值排除在外），
    生产库绝大多数交易日都是 0 值行 ⇒ 旧计数把 40 多天的 0 当成"样本已够"。
    改为只数 `auction_up_open > 0` 的日子（写入侧已改为"没有开盘数据不写"，
    见 `routers/market._auction_has_data`）。数值列是 TEXT，双库都用 CAST。
    """
    from app.database import db
    r = db.fetch_one(
        "SELECT COUNT(DISTINCT date) AS n FROM market_emotion_daily "
        "WHERE CAST(COALESCE(NULLIF(auction_up_open, ''), '0') AS INTEGER) > 0")
    return int((r or {}).get("n") or 0)


def clock_lines() -> list:
    """影子榜/命题/样本的**到点对账行**（纯读）。

    目的（回测审视 P-3）：影子期"永远影子"、命题到期没人裁决、回测样本悄悄断档——
    三类失忆靠月度推送机械化防住。**只报状态不含建议**。

    ★★ 2026-11-08 审查修正（两处）：
      1. **① 段的 SQL 写错了列**：`shadow_rank_daily` **没有 `date` 列**
         （真实列为 `code/name/rank_pos/total_score/decay_age/snapshot_price/
         dimensions_json/created_at`），`SELECT MIN(date)` 直接抛
         `UndefinedColumn` ⇒ 被 `except Exception: pass` **静默吞掉** ⇒
         **影子榜那一行从上线起就一直缺失，而且没有任何提示**。
         改为 `created_at`（实测格式 `2026-09-16 17:58:33+00`，`[:10]` 即日期）。
      2. **三段全部 `except: pass` 是这次 bug 藏这么久的根本原因**。
         现改为**输出一行 ⚠️ 失败提示** —— 对账行本身就是「防失忆」的机制，
         它自己失败了必须让人看见，否则等于没有。
    """
    from datetime import datetime, timedelta, timezone
    from app.database import db
    _BJ = timezone(timedelta(hours=8))
    today = datetime.now(_BJ).date()
    out = []

    # ① 防御影子榜影子期（H2'）
    try:
        # ⚠️ 用 created_at，**不是 date**（该表无 date 列）
        r = db.fetch_one("SELECT MIN(created_at) AS mn, MAX(created_at) AS mx "
                         "FROM shadow_rank_daily")
        mn, mx = str((r or {}).get("mn") or "")[:10], str((r or {}).get("mx") or "")[:10]
        if mn:
            days = (today - datetime.strptime(mn, "%Y-%m-%d").date()).days
            out.append(f"影子榜(H2'): 影子期起算 {mn}，已 {days} 天（末次 {mx}）——"
                       f"A2 回避侧结论到点后须对账拍板转正/退役")
        else:
            out.append("影子榜(H2'): ⚠️ 表内无数据（影子期尚未开始或写入失败）")
    except Exception as e:
        out.append(f"影子榜(H2'): ⚠️ 读取失败 {str(e)[:70]}")

    # ② 记分簿 open 命题到期倒计时
    try:
        rows = db.fetch("SELECT id, deadline FROM thesis_registry "
                        "WHERE status='open' ORDER BY deadline LIMIT 3") or []
        for x in rows:
            dl = str(x.get("deadline") or "")[:16]
            try:
                dl_d = datetime.strptime(dl, "%Y-%m-%d %H:%M").date()
                left = (dl_d - today).days
                out.append(f"命题#{x['id']}: {dl} {'已到期未裁决' if left < 0 else f'剩 {left} 天'}")
            except (ValueError, TypeError):
                out.append(f"命题#{x['id']}: deadline={dl}")
    except Exception as e:
        out.append(f"命题对账: ⚠️ 读取失败 {str(e)[:70]}")

    # ③ 竞价强度回测样本（B1 前置：≥20 交易日）
    try:
        out.append(f"竞价样本(B1 前置): {auction_sample_days()}/20 交易日")
    except Exception as e:
        out.append(f"竞价样本(B1 前置): ⚠️ 读取失败 {str(e)[:70]}")
    return out
