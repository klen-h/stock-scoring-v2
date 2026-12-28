<template>
  <div class="fade-in space-y-4">
    <!-- ══════════════════════════════════════════════════════════════════
         交易总览（2026-12-05，信息架构 P2）
         一屏回答三个问题：**今天能做什么 / 手里有什么 / 做对了没有**
         数据全部复用既有 API + P1 共享缓存，不新增后端接口。
         ══════════════════════════════════════════════════════════════════ -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h1 class="text-lg font-bold">交易总览</h1>
          <p class="text-xs text-muted mt-1">
            数据日 {{ summary?.date || '—' }} · 三套仓位同屏对照 · 点各区标题进入对应工作台
          </p>
        </div>
        <button @click="loadAll" :disabled="loading"
          class="px-3 py-1 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 disabled:opacity-50">
          {{ loading ? '加载中…' : '刷新' }}
        </button>
      </div>
      <div v-if="err" class="mt-2 text-xs text-fall">{{ err }}</div>
    </div>

    <!-- ① 今天能做什么：**两类**可执行动作（2026-12-06 用户："包含建仓和做T吗"）
         ⚠️ 两者风险特征不同，必须分组 + 标口径：
           · 建仓 = **新增敞口**（买点来自 user_trade_plans / waiting）
           · 做T = 净仓位不变（t_plans 当日可行预案） -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between mb-3">
        <div class="flex items-center gap-2">
          <h2 class="text-sm font-bold">① 今天能做什么</h2>
          <span class="text-[11px] text-muted">建仓计划 + 做T预案 · 按可执行度排序</span>
        </div>
        <div class="flex gap-3 text-xs">
          <router-link to="/trade-plans" class="text-accent hover:underline">去交易计划 →</router-link>
          <router-link to="/t-trade" class="text-accent hover:underline">去做T台 →</router-link>
        </div>
      </div>

      <!-- ①-A 待建仓（新增敞口） -->
      <div class="mb-3">
        <div class="flex items-center gap-2 mb-1.5 flex-wrap">
          <span class="text-[11px] font-semibold text-cyan-300">建仓计划</span>
          <span class="text-[10px] text-muted">新增敞口 · 到达买点才触发 · {{ waitingPlans.length }} 只待触发</span>
          <!-- ★ 2026-12-06（用户："交易计划的选股现在都是来自做T工作台触发的吗？也需要区分说明"）：
               ⓘ 展开两类来源 + 选股口径。
               ⚠️ 上一版写"不是系统自动选股"是**错的** —— 实测 waiting 14 只全是
                  `t_build`（做T台自动建的建仓点计划），手工 trial 只剩 1 只已 hit。 -->
          <div class="relative group/info" @mouseleave="showPlanHint = false">
            <button type="button" @click="showPlanHint = !showPlanHint" @mouseenter="showPlanHint = true"
              class="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full border border-muted/50 text-[9px] text-muted hover:text-accent hover:border-accent/50 cursor-help leading-none"
              title="点击查看建仓计划的来源与选股口径">ⓘ</button>
            <div v-show="showPlanHint" class="absolute left-0 top-full mt-1 z-40 w-[26rem] max-w-[90vw]
                        bg-card border border-border rounded-lg shadow-xl p-3 text-[10px] text-muted leading-relaxed space-y-1.5">
              <div class="text-gray-200 font-semibold mb-1">建仓计划 · 来源与选股口径</div>
              <!-- 两类来源的区分 -->
              <div class="grid grid-cols-2 gap-2">
                <div class="bg-amber-500/5 border border-amber-500/20 rounded px-2 py-1.5">
                  <div class="text-amber-300 font-semibold mb-0.5">◇ 做T台自动建（t_build）</div>
                  <div>做T台「选池即建仓」从当日 feasible 预案里自动挑的，目的是<b class="text-gray-300">先建底仓才能做T</b>。当前 {{ planSourceCount.tbuild }} / {{ waitingPlans.length }} 只属此类。</div>
                </div>
                <div class="bg-cyan-500/5 border border-cyan-500/20 rounded px-2 py-1.5">
                  <div class="text-cyan-300 font-semibold mb-0.5">● 手工登记（trial）</div>
                  <div>你在「交易计划 / 战法 / 个股详情」页自己填的买卖计划。当前 {{ planSourceCount.trial }} 只。</div>
                </div>
              </div>
              <div class="pt-1 border-t border-border/40">
                <b class="text-cyan-300">做T台怎么挑</b>：只看真实支撑位（剔除人造 ATR 位）→ 现价距支撑 1%~8%（太近接刀、太远等不到）→ 期望空间达标 → 排除已有底仓/已有计划的票 → 按 <b class="text-gray-200">ratio / space</b> 排序（旧公式 space×ratio 实测是逆向选择），当日主力净流入覆盖率≥50% 时 net 为正的票加成 1.3 倍 → 每日最多 3 只。
              </div>
              <div><b class="text-cyan-300">本页展示</b>：status=waiting（未触发）且填了买价，按「距买点」绝对值由近到远排，前 8 只。负数(绿色)=已到位可试仓。</div>
              <div><b class="text-cyan-300">与做T的区别</b>：建仓是<b class="text-gray-300">新增敞口</b>，做T是净仓位不变 —— 这批 t_build 计划是<b class="text-amber-300">为了获得做T底仓</b>才建的，命中后系统会建模拟底仓（非真实下单）。</div>
            </div>
          </div>
        </div>
        <div v-if="!waitingPlans.length" class="text-[11px] text-muted py-2">暂无待触发的建仓计划</div>
        <div v-else class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-2">
          <div v-for="p in waitingPlans.slice(0, 8)" :key="p.id"
               class="px-3 py-2 rounded-md bg-cyan-500/5 border border-cyan-500/20">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5 min-w-0">
                <StockName :code="p.code" :name="p.name" />
                <!-- ★ 2026-12-06：来源徽章 —— 让"这张卡是谁建的"一眼可见 -->
                <span v-if="p.plan_type === 't_build'"
                  class="shrink-0 px-1 py-0.5 rounded text-[9px] bg-amber-500/15 text-amber-300 border border-amber-500/25"
                  title="做T台自动建的建仓点计划：为了获得做T底仓，命中后系统建模拟底仓">◇做T建</span>
                <span v-else
                  class="shrink-0 px-1 py-0.5 rounded text-[9px] bg-cyan-500/15 text-cyan-300 border border-cyan-500/25"
                  title="你手工登记的买卖计划">●手工</span>
              </div>
              <!-- 距买点：负数=已跌破买点（可试仓），正数=还需跌多少 -->
              <span class="text-[10px] font-mono shrink-0" :class="p._gap != null && p._gap <= 0 ? 'text-emerald-400' : 'text-muted'">
                {{ p._gap == null ? '—' : (p._gap <= 0 ? '已到位 ' : '距 ') + p._gap.toFixed(2) + '%' }}
              </span>
            </div>
            <div class="text-[11px] text-muted mt-1 font-mono">
              买 <span class="text-cyan-300">{{ fmt(p.buy_price) }}</span>
              · 损 <span class="text-fall">{{ fmt(p.stop_loss) }}</span>
              · 标 <span class="text-rise">{{ fmt(p.target) }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- ①-B 做T预案（净仓位不变） -->
      <div>
        <div class="flex items-center gap-2 mb-1.5 flex-wrap">
          <span class="text-[11px] font-semibold text-amber-300">做T预案</span>
          <span class="text-[10px] text-muted">
            净仓位不变 · 按空间排序 · <b class="text-gray-300">{{ doableTPlans.length }}</b> 只可做T
          </span>
          <!-- ★ 2026-12-06：明确说明为什么数量远少于 feasible 预案（透明披露过滤口径） -->
          <span v-if="plans.length > doableTPlans.length"
                class="text-[10px] text-amber-400/70"
                title="feasible=1 只表示空间/数据合格，不代表有底仓。A 股 T+1，无底仓就做不了T。">
            已剔除 {{ plans.length - doableTPlans.length }} 只无底仓（T+1 不可做）
          </span>
        </div>
        <div v-if="!doableTPlans.length" class="text-[11px] text-muted py-2">
          今日没有「有底仓 + 预案可行」的标的 —— 无底仓无法做T（A 股 T+1）
        </div>
        <div v-else class="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-6 gap-2">
          <div v-for="p in doableTPlans.slice(0, 12)" :key="p.code"
               class="px-3 py-2 rounded-md bg-bg/60 border border-border/40">
            <div class="flex items-center justify-between">
              <StockName :code="p.code" :name="p.name" />
              <!-- ★ 2026-12-06：删掉原 `buy_ok===false` 标记 ——
                   summary.plans 未经过 _attach_buy_check，该字段不存在，标记永不显示。
                   无底仓的已在 doableTPlans 里整体剔除。 -->
            </div>
            <div class="text-[11px] text-muted mt-1 font-mono">
              支撑 <span class="text-cyan-300">{{ fmt(p.support) }}</span>
              · 阻力 <span class="text-red-300">{{ fmt(p.resistance) }}</span>
            </div>
            <div class="text-[11px] mt-1">
              空间 <b class="font-mono" :class="Number(p.space_pct) >= 3 ? 'text-emerald-400' : 'text-muted'">
                {{ p.space_pct != null ? Number(p.space_pct).toFixed(2) + '%' : '—' }}</b>
              <span class="text-muted"> ×ATR {{ p.space_atr_mult != null ? Number(p.space_atr_mult).toFixed(1) : '—' }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ② 手里有什么：三套仓位同屏对照（P0-2 统一标识） -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between mb-3">
        <div class="flex items-center gap-2">
          <h2 class="text-sm font-bold">② 手里有什么</h2>
          <span class="text-[11px] text-muted">三套仓位互不相加</span>
        </div>
        <div class="flex gap-3 text-xs">
          <router-link to="/portfolio" class="text-accent hover:underline">真实持仓 →</router-link>
          <router-link to="/paper" class="text-accent hover:underline">战法模拟盘 →</router-link>
        </div>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
        <!-- 真实持仓（summary.holdings 里 sim=false） -->
        <div class="rounded-md border border-border/60 p-3">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold" :class="POSITION_KIND.real.cls" :title="POSITION_KIND.real.desc">
              {{ POSITION_KIND.real.mark }} {{ POSITION_KIND.real.label }}
            </span>
            <span class="text-xs text-muted">{{ realHoldings.length }} 只</span>
          </div>
          <div v-if="!realHoldings.length" class="text-[11px] text-muted mt-3">无</div>
          <div v-else class="mt-2 space-y-1">
            <div v-for="h in realHoldings.slice(0, 8)" :key="h.code"
                 class="flex items-center justify-between text-[11px]">
              <StockName :code="h.code" :name="h.name" />
              <span class="font-mono text-muted">{{ h.shares }} 股 @ {{ fmt(h.cost) }}</span>
            </div>
          </div>
        </div>

        <!-- 战法模拟盘（paper_positions 持仓中） -->
        <div class="rounded-md border border-border/60 p-3">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold" :class="POSITION_KIND.paper.cls" :title="POSITION_KIND.paper.desc">
              {{ POSITION_KIND.paper.mark }} {{ POSITION_KIND.paper.label }}
            </span>
            <span class="text-xs text-muted">{{ paperHoldings.length }} 只</span>
          </div>
          <div v-if="!paperHoldings.length" class="text-[11px] text-muted mt-3">无</div>
          <div v-else class="mt-2 space-y-1">
            <div v-for="h in paperHoldings.slice(0, 8)" :key="h.code"
                 class="flex items-center justify-between text-[11px]">
              <StockName :code="h.code" :name="h.name" />
              <span class="font-mono text-muted">{{ h.shares || h.open_shares }} 股 @ {{ fmt(h.cost || h.open_price) }}</span>
            </div>
          </div>
        </div>

        <!-- 做T模拟仓（summary.holdings 里 sim=true） -->
        <div class="rounded-md border border-border/60 p-3">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold" :class="POSITION_KIND.tsim.cls" :title="POSITION_KIND.tsim.desc">
              {{ POSITION_KIND.tsim.mark }} {{ POSITION_KIND.tsim.label }}
            </span>
            <span class="text-xs text-muted">{{ simHoldings.length }} 只</span>
          </div>
          <div v-if="!simHoldings.length" class="text-[11px] text-muted mt-3">无</div>
          <div v-else class="mt-2 space-y-1">
            <div v-for="h in simHoldings.slice(0, 8)" :key="h.code"
                 class="flex items-center justify-between text-[11px]">
              <StockName :code="h.code" :name="h.name" />
              <span class="font-mono text-muted">{{ h.shares }} 股 @ {{ fmt(h.cost) }}</span>
            </div>
          </div>
        </div>
      </div>
      <p class="text-[10px] text-muted mt-2">
        三者互不相加：真实持仓可卖；战法模拟盘与做T模拟仓均为纸面记录，不会真实下单。
      </p>
    </div>

    <!-- ③ 做对了没有：统一事件流（模拟建/平 + 做T开/平） -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between mb-3">
        <div class="flex items-center gap-2">
          <h2 class="text-sm font-bold">③ 做对了没有</h2>
          <!-- ★ 2026-12-06：按个股分组 + 日期回放 -->
          <span class="text-[11px] text-muted">
            {{ selectedDate || latestDay || '最近交易日' }} · 每只票一行 · 按合计盈亏升序
          </span>
        </div>
        <!-- ★ 2026-12-06（H1）：带 `?view=timeline` —— 否则落到计划列表（原断点） -->
        <router-link to="/trade-plans?view=timeline" class="text-xs text-accent hover:underline">去时间线 →</router-link>
      </div>

      <!-- ★ 2026-12-06：日期筛选**收进本卡片** ——
           只影响这里的成交回放；上方「今天能做什么」「手里有什么」是当前态，不随日期变。 -->
      <div class="flex items-center gap-2 flex-wrap mb-3 pb-2 border-b border-border/40">
        <label class="text-[11px] text-muted">回放日期</label>
        <input type="date" v-model="selectedDate" @change="loadEvents"
          class="bg-bg border border-border rounded px-2 py-1 text-[11px] text-gray-200 outline-none focus:border-accent/50" />
        <button v-if="selectedDate && selectedDate !== latestDay" @click="clearDate"
          class="px-2 py-1 rounded text-[11px] border border-border text-muted hover:text-accent hover:border-accent/40">
          回到最近交易日
        </button>
        <span class="text-[10px] text-muted/60">仅回放本卡片的成交，不影响上方当前态</span>
      </div>

      <!-- ★★ 2026-12-26（用户："做对了没有模块…不知道建仓的各个个股的买点与当前涨跌情况"）：
           建仓个股的**买点 + 当前涨跌**（现价 vs 建仓价）一眼可见；点进去是盯盘首 tab「建仓盯盘」，
           分时图还会标出该股已发生的买卖做T点位。 -->
      <div v-if="builtBuys.length" class="mb-3 pb-3 border-b border-border/40">
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-[11px] font-semibold text-gray-200">建仓个股 · 买点与当前涨跌
            <span class="text-[10px] text-muted font-normal">（{{ selectedDate || latestDay || '最近交易日' }} 建仓，现价对比）</span></span>
          <router-link to="/watch-radar" class="text-[10px] text-accent hover:underline">去个股盯盘（建仓盯盘·分时买卖点）→</router-link>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-1.5">
          <div v-for="b in builtBuys" :key="b.code"
            class="flex items-center gap-1.5 text-[11px] px-2 py-1 rounded border border-border bg-bg/40">
            <StockName :code="b.code" :name="b.name" />
            <span class="ml-auto font-mono text-muted">买 <b class="text-gray-200">{{ fmt(b.buy_price) }}</b></span>
            <span v-if="b.now" class="font-mono text-gray-200">{{ fmt(b.now) }}</span>
            <b v-if="b.chgPct != null" class="font-mono"
              :class="b.chgPct >= 0 ? 'text-rise' : 'text-fall'">
              {{ b.chgPct >= 0 ? '+' : '' }}{{ b.chgPct.toFixed(2) }}%
            </b>
            <span v-else class="text-[10px] text-muted/60">—</span>
          </div>
        </div>
      </div>

      <!-- grouped 模式：按个股分组，展示该日全部标的；完整逐笔流水仍在 /trade-plans。 -->
      <TradeTimeline :events="events" mode="grouped" :limit="20" :empty-text="emptyEventsText" />
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useTTradeSummary } from '../composables/useTTradeSummary'
import { POSITION_KIND } from '../composables/displayMeta'
import { getPaperPositions, getUserPlans, getBatchPricesCached } from '../api'
import { getTTradeTimeline } from '../api/modules/system'
import StockName from '../components/StockName.vue'
// ★ 2026-12-06（H1）：时间线统一组件（与计划页共用份）
import TradeTimeline from '../components/trade/TradeTimeline.vue'

const summary = ref(null)
const plans = ref([])          // 做T预案（t_plans）
const buyPlans = ref([])       // ★ 2026-12-06：待建仓计划（user_trade_plans / status=waiting）
const quotes = ref({})         // ★ 实时行情（只读后端缓存，零上游请求）
const paperHoldings = ref([])
const events = ref([])
const loading = ref(false)
const err = ref('')
// ★ 2026-12-06：建仓计划说明图标（触屏无 hover，点击也要能展开）
const showPlanHint = ref(false)
// ★ 2026-12-06：日期筛选（只作用于"做对了没有"的历史回放；当前态区块不受影响）
const selectedDate = ref('')
const latestDay = ref('')

// ★ summary 走 P1 共享缓存（与工作台/做T台/盯盘页共用同一份结果）
const { data: sharedSummary, refresh: refreshSummary } = useTTradeSummary()

const holdingsMap = computed(() => (summary.value?.holdings || {}))
const realHoldings = computed(() =>
  Object.entries(holdingsMap.value)
    .filter(([, h]) => !h?.sim)
    .map(([code, h]) => ({ code, ...h })))
const simHoldings = computed(() =>
  Object.entries(holdingsMap.value)
    .filter(([, h]) => !!h?.sim)
    .map(([code, h]) => ({ code, ...h })))

const fmt = (v) => (v == null || v === '' ? '—' : Number(v).toFixed(2))

// ★★★ 2026-12-06（用户："没有底仓何来的做T预案？"）—— **关键修正**
//   `summary.plans` 来自 `list_plans(feasible_only=True)`，而 `feasible` 只表示
//   "空间够/数据全"，**完全不看有没有底仓**；`daily_summary()` 也没调
//   `_attach_buy_check()` ⇒ `buy_ok` 字段压根不存在（原模板的"不可下单"标记永不显示）。
//   实测 213 条 feasible 预案中**只有 4 条有底仓**。
//   A 股 T+1：无底仓 ⇒ 做不了T ⇒ 必须从"今天能做什么"里剔除。
//   ⚠️ 判断口径与 holdings() 一致：真实持仓 + 模拟底仓， shares > 0 即算有底仓。
const doableTPlans = computed(() => {
  const h = holdingsMap.value
  return plans.value.filter(p => {
    const sh = Number((h[String(p.code)] || {}).shares || 0)
    return sh > 0
  })
})

// ★ 2026-12-06：待建仓计划 —— 只取 waiting（还没触发的），按"距买点由近到远"排
//   最近的可执行动作排最前（与做T预案按空间排序的口径一致：**先看最可能发生的**）
const waitingPlans = computed(() =>
  buyPlans.value
    .filter(p => (p.status || '') === 'waiting' && Number(p.buy_price) > 0)
    .map(p => {
      const bp = Number(p.buy_price)
      // 用当前实时价算距离（negative = 已跌破买点，positive = 还需跌多少）
      const q = quoteOf(p.code)
      const px = Number(q.price || 0)
      return { ...p, _gap: px > 0 ? (px / bp - 1) * 100 : null }
    })
    .sort((a, b) => Math.abs(a._gap ?? 999) - Math.abs(b._gap ?? 999)))

// ★ 2026-12-06：来源分布（用户问"是不是都来自做T台" ⇒ 用数字回答）
//   放在 waitingPlans 之后，避免 const TDZ
const planSourceCount = computed(() => ({
  tbuild: waitingPlans.value.filter(p => p.plan_type === 't_build').length,
  trial: waitingPlans.value.filter(p => p.plan_type !== 't_build').length,
}))

// 复用已有的实时行情（loadAll 里已批量拉过）—— 这里补一个 quoteOf
// ⚠️ quotes 在下方定义，函数声明提升保证此处可调用（只在 computed 求值时执行）
function quoteOf(code) { return (quotes.value || {})[code] || {} }

// ★ 2026-12-06（H1）：`tagClass` 已下沉到 TradeTimeline（唯一配色实现）

/**
 * ★ 2026-12-06：成交回放**单独加载** —— 日期筛选在「做对了没有」卡片内，
 *   切日期只重拉 timeline，不动上方的当前态（summary / 持仓 / 计划 / 行情）。
 */
async function loadEvents() {
  // ★ 2026-12-28（用户："做对了没有，如果是开盘日，就默认是开盘日的日期"）：
  //   盘中 `backtest_prices MAX(date)` 滞后一天 ⇒ 13:02 的模拟建仓看不到。
  //   后端权威 `default_day`：开盘日=今天，非交易日=最近交易日；精确单日回放。
  //   `latest_day` 仍独立保留给「回到最近交易日」按钮。
  try {
    if (!selectedDate.value) {
      const probe = await getTTradeTimeline({ limit: 1 })
      const body = (probe?.data || probe) || {}
      const def = String(body.default_day
        || (body.is_trading_day ? body.today : '')
        || body.latest_day || '').slice(0, 10)
      if (def) {
        latestDay.value = String(body.latest_day || def).slice(0, 10)
        selectedDate.value = def
      }
    }
    const r = await getTTradeTimeline({
      day_from: selectedDate.value || undefined,
      day_to: selectedDate.value || undefined,
      limit: 300,
    })
    const body = (r?.data || r) || {}
    events.value = body.events || []
    if (body.latest_day) latestDay.value = String(body.latest_day).slice(0, 10)
  } catch (e) {
    events.value = []
    err.value = e?.message || '成交回放加载失败'
  }
  loadBuiltQuotes()
}

const emptyEventsText = computed(() =>
  selectedDate.value
    ? `${selectedDate.value} 暂无成交记录`
    : '最近交易日暂无成交')

// ★★ 2026-12-26：「做对了没有」里建仓个股的买点（sim_open 价）+ 当前涨跌（现价 vs 买点）
//   买点取回放日事件里每只票最近一次 sim_open；现价用 getBatchPricesCached 批量拉（只读缓存）。
const builtQuotes = ref({})
const builtBuys = computed(() => {
  const map = new Map()
  for (const e of events.value || []) {
    if (e.kind !== 'sim_open' || !e.code) continue
    const px = Number(e.price)
    if (!Number.isFinite(px) || px <= 0) continue
    const prev = map.get(e.code)
    if (!prev || String(e.ts || '') > String(prev.ts || '')) {
      map.set(e.code, { code: e.code, name: e.name || '', buy_price: px, ts: e.ts || '' })
    }
  }
  return [...map.values()].sort((a, b) => String(b.ts).localeCompare(String(a.ts)))
    .map(b => {
      const q = builtQuotes.value[String(b.code).slice(-6)] || {}
      const now = Number(q.price) || null
      return { ...b, now, chgPct: (now && b.buy_price > 0) ? (now / b.buy_price - 1) * 100 : null }
    })
})
async function loadBuiltQuotes() {
  const codes = builtBuys.value.map(b => String(b.code).slice(-6))
  if (!codes.length) { builtQuotes.value = {}; return }
  try {
    const { data } = await getBatchPricesCached(codes)
    const arr = (data && data.rows) || (Array.isArray(data) ? data : [])
    const m = {}
    arr.forEach(x => { m[String(x.code).slice(-6)] = x })
    builtQuotes.value = m
  } catch { /* 行情失败保留空，涨跌显示 '—' */ }
}

async function loadAll() {
  loading.value = true
  err.value = ''
  try {
    // ★ 当前态与回放解耦：回放走 loadEvents（不阻塞这里）
    const [s, paper, up] = await Promise.all([
      refreshSummary(),
      getPaperPositions('holding').then(r => r?.data?.data || r?.data || []).catch(() => []),
      // ★ 2026-12-06：待建仓计划（user_trade_plans；与做T预案是两套体系）
      getUserPlans().then(r => (r?.data?.data || r?.data || [])).catch(() => []),
    ])
    summary.value = s || sharedSummary.value || null
    plans.value = ((s || sharedSummary.value || {}).plans || [])
      .slice().sort((a, b) => (b.space_pct || 0) - (a.space_pct || 0))
    buyPlans.value = Array.isArray(up) ? up : []
    paperHoldings.value = Array.isArray(paper) ? paper : []

    // 实时行情：两类可执行动作都要显示"距买点/空间"⇒ 一次批量拉（只读后端缓存）
    // ★ 2026-12-06：只拉"真正可执行"的代码（无底仓的做T预案已剔除）
    //   ⚠️ 建仓计划直接从 buyPlans 取 code，**不要经 waitingPlans** ——
    //      后者依赖 quotes 算 _gap，而行情此刻还没加载（会白算一次旧值）。
    const codes = [...new Set([
      ...doableTPlans.value.map(p => p.code),
      ...buyPlans.value.filter(p => (p.status || '') === 'waiting').map(p => p.code),
    ])].filter(Boolean)
    if (codes.length) {
      try {
        const { data } = await getBatchPricesCached(codes)
        const arr = (data && data.rows) || (Array.isArray(data) ? data : [])
        const m = {}
        arr.forEach(x => { m[String(x.code)] = x })
        quotes.value = m
      } catch { /* 行情失败保留空值，距离显示 '—' */ }
    }

    await loadEvents()
  } catch (e) {
    err.value = e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function clearDate() {
  selectedDate.value = latestDay.value || ''
  loadEvents()   // ★ 只重拉回放，不动当前态
}

onMounted(loadAll)
</script>
