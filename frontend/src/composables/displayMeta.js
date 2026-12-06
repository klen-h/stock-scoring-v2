// ==============================================================================
// 展示元数据的**唯一共享源**（2026-09-25）
//
// 【为什么抽出来】用户要求"工作台观察池的配色与命名，跟榜单页观察池一致" —— 而
//   `PHASE_STYLE`（主力阶段配色）、`STRATEGY_SHORT`（战法中文名）、`readyCls`（闸门就绪配色）
//   原先都**定义在 `ScoreRank.vue` 内部** ⇒ 工作台想用只能复制一份，两份必然漂移。
//   ⇒ 抽到这里，两个页面 import 同一份（改一处、两处生效）。
//
// ⚠️ Tailwind 只扫源码里的**静态字面量**（`tailwind.config.js` 的 content 已含 `src/**/*.js`）
//   ⇒ 下面的 `cls` 必须写**完整类名**，不可拼接（`bg-${x}-500` 会被漏扫 ⇒ 样式静默消失）。
// ==============================================================================

// ── 主力阶段配色 ──
// 键 = 后端英文枚举（唯一映射源 `mainforce/phases.PHASE_CN` 的 key）；显示用后端 `phase_cn`。
// 语义：**绿=机会 / 红=风险**（不是 A 股的红涨绿跌）——
//   吸筹=机会｜出货=风险｜**拉升=追高警惕**（`trade_gate` 与战法过滤都会拦 markup，故用琥珀）
//   ｜洗盘=中性持有｜下跌=回避｜盘整=无方向。
export const PHASE_STYLE = {
  accumulation: {
    cls: 'bg-emerald-500/20 text-emerald-400',
    tip: '吸筹段：主力低位建仓、时间换空间（闸门 A「主力有根据」的来源）',
  },
  shakeout: {
    cls: 'bg-cyan-500/20 text-cyan-300',
    tip: '洗盘段：缩量回调不破位＝主力没走，持有/观察',
  },
  markup: {
    cls: 'bg-amber-500/20 text-amber-400',
    tip: '拉升段：放量上攻，**追高风险**（闸门与战法过滤都会拦 markup）',
  },
  distribution: {
    cls: 'bg-red-500/20 text-red-400',
    tip: '出货段：高位放量滞涨，筹码换手给散户（回测 10 日 -7.5pt）',
  },
  decline: {
    cls: 'bg-zinc-500/20 text-zinc-400',
    tip: '下跌段：无主力接管，回避',
  },
  sideways: {
    cls: 'bg-white/5 text-muted',
    tip: '盘整段：无明显方向',
  },
}

// ── 连续主力净流入分档配色（2026-10-10，P1-2）──
// 键 = 后端 `mainforce/flow.consec_tier`（'' / weak / mid / strong）；
// **显示文案用后端下发的 `flow_consec_cn`**（唯一映射源在后端，见 flow.consec_label）。
// ⚠️ 后端**只分档、不报精确天数**：该值受日批读取窗口（`state.FLOW_WINDOW_DAYS`）隐式封顶，
//   顶档文案就是「连续净流入 ≥10 天」的字面语义 ⇒ **前端不要自己拼天数**，否则会报出被截断的值。
// 配色口径：与全站资金流一致（**红=净流入**，A 股习惯；见详情页「5日主力净流入」同款）。
// ★★ 预登记检验结论（2026-10-10 首跑，`scripts/flow_consec_edge_check.py`）：
//   **无正向预测力** —— T+5 超额（已剔除当日全市场等权）strong − none = **−0.55pct**
//   （按日聚类 bootstrap P=0.89，95%CI [−1.42, +0.34]），T+10 同向（−0.80pct），
//   单调性不成立 ⇒ 判 KILL。
//   ⇒ 因此本标签定位是**事实描述**（"主力连续几天净流入"），**不是买入信号**：
//      不改总分、不参与排序、不进闸门；**结论直接写进 tooltip 防误用**
//      （同 `reversal_edge_check` 把「无预测力」写进盘中提醒 LLM prompt 的先例）。
const CONSEC_VERDICT = '⚠️ 预登记检验（2026-10-10）：该档 T+5 超额 −0.55pct、P=0.89 ⇒ 无正向预测力'
export const CONSEC_STYLE = {
  weak: {
    cls: 'bg-red-500/10 text-red-300/80',
    tip: '连续 2~4 个交易日主力净流入 —— 事实描述，' + CONSEC_VERDICT,
  },
  mid: {
    cls: 'bg-red-500/20 text-red-400',
    tip: '连续 5~9 个交易日主力净流入 —— 事实描述，' + CONSEC_VERDICT,
  },
  strong: {
    cls: 'bg-red-500/30 text-red-300 font-bold',
    tip: '连续 ≥10 个交易日主力净流入（「≥」是字面意思：精确天数受日批读取窗口封顶）。'
      + CONSEC_VERDICT,
  },
}

/** 连续净流入 → 中文标签：**一律用后端下发**（前端不拼天数）；缺失返回 ''。 */
export function consecCn(cn) {
  return cn || ''
}

// ── 主力阶段中文名（**兜底表**，2026-09-28）──
// 唯一映射源仍是后端 `mainforce/phases.PHASE_CN`，显示**优先用后端下发的 `phase_cn`**。
// 但并非所有接口都发它：实测 `/score/batch/top` 的 `mainforce` 只给 `phase`（英文枚举）
//   + `signal`，**没有 `phase_cn`** ⇒ 前端只能裸显英文。
// 与 `STRATEGY_SHORT` 同款处理：本地维护一份**展示用**短名，缺 `phase_cn` 时兜底；
//   未登记则回退英文枚举（**不隐藏** —— 否则后端新增阶段上线后没人发现它没中文名）。
export const PHASE_CN = {
  accumulation: '吸筹', shakeout: '洗盘', markup: '拉升',
  distribution: '出货', decline: '下跌', sideways: '盘整',
}

/** 主力阶段 → 中文名：优先后端下发 `phase_cn`，缺失回退兜底表 / 英文枚举。 */
export function phaseCn(phase, cn) {
  if (cn) return cn
  if (!phase) return ''
  return PHASE_CN[phase] || phase
}

// ── 战法中文名（榜单/工作台卡片展示用，取更短的"展示名"）──
// 与后端 `strategies/recommendation.STRATEGY_ZH`（推送用全称）**键一一对应**；
// 这里短一些，便于表格/卡片一行放得下（如"均线粘合突破"→"收敛突破"）。
// ★ 2026-09-25 顺手统一一处不一致：原榜单页把 `wizard_pointer` 写成"神奇指针"，
//   而后端与行业惯用为"**仙人指路**" ⇒ 以**后端为准**改名（同一战法不该有两个名字）。
export const STRATEGY_SHORT = {
  ma_convergence_breakout: '收敛突破',
  single_yang_unbroken: '单阳不破',
  dragon_turnaround: '龙回头',
  ma_pullback: '回踩',
  limit_up_boomerang: '涨停回马枪',
  wizard_pointer: '仙人指路',
  old_duck_head: '老鸭头',
  advance2retreat1: '进二退一',
  morning_star: '早晨之星',
  double_cannon: '双响炮',
}

/** 战法 → 中文名。入参兼容字符串名与 `{name|strategy_name}` 对象（两种后端形态都出现过）。 */
export function strategyShort(n) {
  if (!n) return ''
  const k = typeof n === 'string' ? n : (n.name || n.strategy_name || '')
  // 未登记的战法**回退英文名**（不隐藏 —— 否则新增战法上线后没人发现它没中文名）
  return STRATEGY_SHORT[k] || k
}

// ── 闸门就绪配色 ──
// 3/3 绿（三条件齐）｜2/3 琥珀（等状态）｜≤1 灰（还差条件）—— 与观察池列同语义。
export function readyCls(ready) {
  if (ready == null) return 'text-muted'
  if (ready >= 3) return 'text-emerald-400 font-bold'
  if (ready === 2) return 'text-amber-400'
  return 'text-muted'
}

/**
 * 闸门就绪的**标签（chip）配色** —— `readyCls` 的底+字版本（同一三档语义）。
 * ★ 2026-09-28：工作台「评分榜 Top10」补「买入条件」列时加；榜单页观察池表用的是同一套
 *   （3 绿 / 2 琥珀 / ≤1 灰）。
 * ⚠️ 必须写**完整类名**（Tailwind 只扫静态字面量，拼接会被漏扫 ⇒ 样式静默消失）。
 */
export function readyChipCls(ready) {
  if (ready == null) return 'bg-white/5 text-muted'
  if (ready >= 3) return 'bg-emerald-500/20 text-emerald-400'
  if (ready === 2) return 'bg-amber-500/20 text-amber-400'
  return 'bg-white/5 text-muted'
}

// ── 通用展示 helper（2026-09-28 从 `Workbench.vue` 收拢）──
// 【为什么收进来】工作台要把「评分榜 Top10 / 观察池」两卡抽成子组件
//   （`components/workbench/StockListsCards.vue`）并在**盘后 + 盘中**两处复用；
//   若这几支 helper 在父/子各留一份，必然漂移 —— 与本文件当初诞生的理由**同款**
//   （"复制一份，两份必然漂移"）⇒ 一律收到这里，两处 import 同一份。

/** 个股 → 本地详情页（hash 路由）。 */
export const stockHref = (code) => `#/stock/${code}`

/**
 * 板块标注（科创/创业）⇒ 主板返回 null（**不标注** —— "重点"必须有稀缺性，
 * 满屏 chip 等于没有 chip）。2026-10-11 起创业板/科创板进入各榜单
 * （K 线包扩容 + 后端榜全市场口径），用户要求一眼能认出板块归属。
 * 用色避开红绿（涨跌）与琥珀（注意/结论条）：科创=紫、创业=天蓝。
 */
export function boardChip(code) {
  const c = String(code || '')
  if (c.startsWith('688') || c.startsWith('689')) {
    return { label: '科创', cls: 'bg-purple-500/15 text-purple-300 border border-purple-500/30' }
  }
  if (c.startsWith('300') || c.startsWith('301') || c.startsWith('302')) {
    return { label: '创业', cls: 'bg-sky-500/15 text-sky-300 border border-sky-500/30' }
  }
  return null
}

/** ★ 2026-10-15：缩量启动形态命中标注样式（品红/紫红，区别于科创紫、创业天蓝、琥珀=注意）。
 *   语义：**候选清单，非买入信号**（研究已证该形态"正边际但不赚钱"）。 */
export const PATTERN_CHIP = 'bg-fuchsia-500/15 text-fuchsia-300 border border-fuchsia-500/30'

/** 个股 → 雪球（自动拼 SH/SZ/BJ 前缀）。与全站口径一致：名称→本地页、代码→雪球。 */
export function xqUrl(code) {
  const c = String(code || '').replace(/\D/g, '').slice(0, 6)
  if (!c) return ''
  const pfx = c.startsWith('6') || c.startsWith('9') ? 'SH'
    : (c.startsWith('4') || c.startsWith('8') ? 'BJ' : 'SZ')
  return `https://xueqiu.com/S/${pfx}${c}`
}

/** 个股 → 腾讯行情接口代码（如 sh601398）。前缀口径与 xqUrl 完全一致（6/9→SH、4/8→BJ、其余 SZ），
 *  腾讯要求小写。★ 2026-11-29：分时弹窗（MinuteChartModal）直连腾讯分时接口用。 */
export function txCode(code) {
  const c = String(code || '').replace(/\D/g, '').slice(0, 6)
  if (!c) return ''
  const pfx = c.startsWith('6') || c.startsWith('9') ? 'sh'
    : (c.startsWith('4') || c.startsWith('8') ? 'bj' : 'sz')
  return pfx + c
}

/**
 * **指数** → 雪球（必须显式给市场前缀，如 `('sh', '000001')`）。
 *
 * ★ 2026-09-28（用户："顶部的指数点击能像雪球一样跳转到详情页吗？"）：
 *   **不能复用 `xqUrl`** —— 那个按**首位数字**猜市场（6/9→SH、4/8→BJ、其余 SZ），
 *   那是**个股**口径；而指数与个股**会撞码**：`000001` 既是上证指数（**SH**000001）
 *   又是平安银行（**SZ**000001）⇒ 用 `xqUrl` 会把上证指数指到平安银行。
 *   ⇒ 指数一律用**后端下发的 `prefix`**（唯一源 `routers/market.MAIN_INDICES`）。
 *   ⚠️ `prefix` 缺失时返回 `''`（调用方退回纯文本）—— **宁可不给链接，也不指错标的**。
 */
export function xqIndexUrl(prefix, code) {
  const m = String(prefix || '').trim().toLowerCase()
  // ★ 2026-11-23：新增 `csi`（中证指数）—— 中证2000 指数据雪球口径是
  //   `CSI932000`（`xueqiu.com/S/CSI932000`），写成 sh 会拼成 SH932000（雪球无此标的）。
  // ★ 2026-11-28：新增 `hk` —— 恒生科技等港股指数代码含字母（HSTECH），
  //   原 `replace(/\D/g,'')` 会把它清空 ⇒ 只能保留字母数字，且允许更长代码。
  const c = m === 'hk'
    ? String(code || '').trim().toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 12)
    : String(code || '').replace(/\D/g, '').slice(0, 6)
  if (!c || !['sh', 'sz', 'bj', 'csi', 'hk'].includes(m)) return ''
  return `https://xueqiu.com/S/${m.toUpperCase()}${c}`
}

/**
 * 时间戳 → `HH:MM`（只看**时刻**的位置用，如教练卡、回放卡历史、盘后今日清单）。
 *
 * ★★ 2026-09-28 修复（用户："2026- 是不是少了什么？"）：此前各处**直接 `.slice(0, 5)`**，
 *   隐含假设"这已经是个 `HH:MM` 字符串"；而 `coach_alerts.alert_time` 存的是**完整 ISO**
 *   （`coach/audit._now()` 写的是 `2026-09-28T09:35:12`）⇒ 截前 5 位得到 **`2026-`**，
 *   于是卡片显示成「**2026-** 防御市外部预警（不期待反弹）」（标签本身没缺字）。
 *   实测同一字段各处取法还不一样（`.slice(0,5)` ❌ / `.slice(11,16)` ✅ /
 *   `.replace('T',' ').slice(0,16)` ✅）—— 就是"同一字段多套口径"的典型。
 *   ⇒ 统一走本函数：**ISO 与 HH:MM 两种形态都吃**，认不出来返回 `''`（不显示半截日期）。
 */
export function hhmm(ts) {
  const s = String(ts || '')
  if (!s) return ''
  let m = s.match(/[T ](\d{2}:\d{2})/)      // ISO：2026-09-28T09:35:12 / 2026-09-28 09:35:12
  if (m) return m[1]
  m = s.match(/^(\d{2}:\d{2})/)             // 已经是 HH:MM / HH:MM:SS
  return m ? m[1] : ''
}

/** 涨跌幅 → 颜色类（A 股惯例：红涨绿跌）。 */
export const pctClass = (v) =>
  (Number(v) > 0 ? 'text-red-400' : Number(v) < 0 ? 'text-emerald-400' : 'text-muted')

/** 带符号数值（2 位小数；null → '—'）。 */
export const signNum = (v) =>
  (v == null ? '—' : `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}`)

// ── 宏观 / 情绪 等级配色（2026-09-28 从 `Workbench.vue` 收拢）──
// 【为什么收进来】顶栏「情绪」用它、宏观卡/顶栏宏观摘要也用它，而宏观卡要抽成子组件
//   （`components/workbench/MacroEnvCard.vue`）⇒ 再在页内留一份必然漂移（本模块诞生的同一理由）。
// 语义：**多→红（A股红涨）、空→绿蓝**，与数据中心 tab 逐字一致（等级字符串映射）。
export function dirColor(level) {
  return { '强多': 'text-red-400', '偏多': 'text-orange-400', '中性': 'text-amber-400',
           '偏空': 'text-cyan-400', '强空': 'text-blue-400' }[level] || 'text-muted'
}

/** 情绪温度（0~100）等级配色：过热→红、过冷→蓝（与 `dirColor` 同一套色义）。 */
export function levelColor(level) {
  return { '过热': 'text-red-400', '偏热': 'text-orange-400', '中性': 'text-amber-400',
           '偏冷': 'text-cyan-400', '过冷': 'text-blue-400' }[level] || 'text-muted'
}

/** 评分 → 颜色类（≥65 红 / ≥45 琥珀 / 其余灰）。 */
export const scoreClass = (v) =>
  (Number(v) >= 65 ? 'text-red-400' : Number(v) >= 45 ? 'text-amber-300' : 'text-muted')

// ── 三套仓位的统一标识（2026-12-05，P0-2 信息架构优化）──
// 【为什么收进来】同一个"模拟"概念在三页叫了三个名字：
//   `我的持仓`(user_portfolio) / `模拟盘`(paper_positions) / `模拟仓·模拟底仓`(t_sim_positions)
//   用户分不清"这 300 股到底是哪来的、能不能卖"。⇒ 统一命名 + 符号 + 配色，放共享源。
// ⚠️ 三者**不可混算**：真实持仓能卖；战法模拟盘是纸面账本；做T模拟底仓是自动建的纸面底仓。
// ⚠️ Tailwind 只扫静态字面量 —— cls 必须写完整类名（本文件已在 content 范围内）。
export const POSITION_KIND = {
  real: {
    label: '真实持仓', short: '真实', mark: '●', cls: 'text-cyan-300',
    desc: '你手工录入的真实持股（user_portfolio），可以真实卖出',
  },
  paper: {
    label: '战法模拟盘', short: '战法模拟', mark: '◎', cls: 'text-violet-300',
    desc: '战法信号入池后纸面交易的持仓（paper_positions），仅用于验证策略，不会真实下单',
  },
  tsim: {
    label: '做T模拟仓', short: '做T模拟', mark: '◇', cls: 'text-amber-300',
    desc: '做T建仓点命中后系统自动建的纸面底仓（t_sim_positions），真实买入后应手动清除',
  },
}

/** 仓位标识符号（供各页标题/汇总卡复用，避免各写一份文案）。 */
export const positionKindMark = (kind) => POSITION_KIND[kind]?.mark || '·'

// ── 支撑/阻力**口径**标识（2026-12-06，H3 信息架构）──
// 【为什么需要】站内 4 处都叫"支撑/阻力"，但**定义完全不同**，数值可能差很多：
//   · StockDetail / Strategies → getSupportResistance()：历史密集成交/摆动点，**多档**
//   · Portfolio → getTierWatch()："箱体下沿/上沿"，判断"涨是正常还是套人"
//   · WatchRadar → getWatchRadar()："阻力=昨收，支撑=min(昨收,近5日最低)"，盘中突破口径
//   · TTrade → 做T预案的 support/resistance（含 ATR 空间）
// 用户会把它们当成同一个价位 ⇒ 必须在**展示处**标出来源，否则是认知错误。
// ⚠️ 本轮只统一"标签"，**不动后端算法**（算法统一是更大的工程）。
export const LEVEL_SOURCE = {
  strategy: {
    label: '策略关键位', short: '策略', cls: 'text-cyan-300 border-cyan-500/30 bg-cyan-500/10',
    desc: '历史密集成交/摆动高低点识别出的多档位。与「箱体上下沿」不是同一口径，数值可能不同',
  },
  range: {
    label: '箱体上下沿', short: '箱体', cls: 'text-violet-300 border-violet-500/30 bg-violet-500/10',
    desc: '近 N 日高低点形成的箱体边界。用来判断"涨是正常还是套人"，不是精确买卖点',
  },
  radar: {
    label: '盯盘关键位', short: '盯盘', cls: 'text-amber-300 border-amber-500/30 bg-amber-500/10',
    desc: '阻力=昨收；支撑=min(昨收, 近5日最低)。盘中突破/跌破的最简口径，刻意粗糙',
  },
  tplan: {
    label: '做T预案位', short: '做T', cls: 'text-emerald-300 border-emerald-500/30 bg-emerald-500/10',
    desc: '做T预案的支撑/阻力（含 ATR 空间）。用于日内低吸高抛，**不可当作趋势目标位**',
  },
}

/** 口径 badge 的 class（各页直接绑定，避免重复拼接）。 */
export const levelSourceCls = (key) => LEVEL_SOURCE[key]?.cls || 'text-muted border-border bg-white/5'

// ── "验证中心"三页的关系图（2026-12-06，L2 保守版）──
// 【为什么需要】`/score/stats`、`/backtest`、`/performance` 都在回答"这东西到底有没有用"，
//   但各自的**问题粒度不同**，用户不知道先去哪、也看不出三者是递进关系：
//     评分分桶 → 单项指标准不准（评分越高收益越好吗）
//     策略回测 → 单类战法赚不赚（三类策略历史胜率）
//     系统绩效 → 整体有没有 edge（三轨对照，含前瞻真实）
// ⚠️ 本轮**不合并页面**（搬移大量代码属结构性重构），只在各页标明关系 + 互链。
export const VERIFY_SOURCES = [
  { key: 'score', path: '/score/stats', label: '评分分桶', hint: '单项指标：评分越高，未来收益越好吗' },
  { key: 'backtest', path: '/backtest', label: '策略回测', hint: '单类战法：三类策略的历史胜率与收益' },
  { key: 'perf', path: '/performance', label: '系统绩效', hint: '整体：模拟盘/排行榜/战法回放三轨对照' },
]
