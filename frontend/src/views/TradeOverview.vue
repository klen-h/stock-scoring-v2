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

    <!-- ① 今天能做什么：可执行做T预案 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between mb-3">
        <div class="flex items-center gap-2">
          <h2 class="text-sm font-bold">① 今天能做什么</h2>
          <span class="text-[11px] text-muted">做T预案 · 按空间排序</span>
        </div>
        <router-link to="/t-trade" class="text-xs text-accent hover:underline">去做T台 →</router-link>
      </div>
      <div v-if="!plans.length" class="text-xs text-muted py-4 text-center">今日暂无可行预案</div>
      <div v-else class="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-6 gap-2">
        <div v-for="p in plans.slice(0, 12)" :key="p.code"
             class="px-3 py-2 rounded-md bg-bg/60 border border-border/40">
          <div class="flex items-center justify-between">
            <StockName :code="p.code" :name="p.name" />
            <span v-if="p.buy_ok === false" class="text-[10px] text-amber-300">不可下单</span>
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
          <span class="text-[11px] text-muted">最近交易日 · 建仓→做T→平仓因果链</span>
        </div>
        <router-link to="/trade-plans" class="text-xs text-accent hover:underline">去时间线 →</router-link>
      </div>
      <div v-if="!events.length" class="text-xs text-muted py-4 text-center">最近交易日暂无成交</div>
      <div v-else class="space-y-1">
        <div v-for="(e, i) in events.slice(0, 20)" :key="i"
             class="flex items-center gap-3 text-[11px] py-1 border-b border-border/30 last:border-0">
          <span class="w-20 shrink-0 text-right font-mono text-muted">{{ String(e.ts).slice(5, 16) }}</span>
          <span class="w-16 shrink-0 px-1.5 py-0.5 rounded text-center text-[10px]"
                :class="tagClass(e.kind)">{{ e.label }}</span>
          <StockName :code="e.code" :name="e.name" />
          <span class="font-mono">{{ e.price }}</span>
          <span v-if="e.pnl != null" class="font-mono font-semibold ml-auto"
                :class="Number(e.pnl) >= 0 ? 'text-rise' : 'text-fall'">
            {{ Number(e.pnl) >= 0 ? '+' : '' }}{{ e.pnl }}
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useTTradeSummary } from '../composables/useTTradeSummary'
import { POSITION_KIND } from '../composables/displayMeta'
import { getPaperPositions } from '../api'
import { getTTradeTimeline } from '../api/modules/system'
import StockName from '../components/StockName.vue'

const summary = ref(null)
const plans = ref([])
const paperHoldings = ref([])
const events = ref([])
const loading = ref(false)
const err = ref('')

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

const tagClass = (kind) => ({
  sim_open: 'bg-sky-400/15 text-sky-300',
  sim_close: 'bg-sky-600/20 text-sky-400',
  t_open: 'bg-amber-400/15 text-amber-300',
  t_close: 'bg-emerald-400/15 text-emerald-300',
}[kind] || 'bg-white/5 text-muted')

async function loadAll() {
  loading.value = true
  err.value = ''
  try {
    const [s, paper, tl] = await Promise.all([
      refreshSummary(),
      getPaperPositions('holding').then(r => r?.data?.data || r?.data || []).catch(() => []),
      getTTradeTimeline({ limit: 30 }).then(r => (r?.data || r)?.events || []).catch(() => []),
    ])
    summary.value = s || sharedSummary.value || null
    plans.value = ((s || sharedSummary.value || {}).plans || [])
      .slice().sort((a, b) => (b.space_pct || 0) - (a.space_pct || 0))
    paperHoldings.value = Array.isArray(paper) ? paper : []
    events.value = tl
  } catch (e) {
    err.value = e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(loadAll)
</script>
