<template>
  <div class="fade-in flex flex-col gap-3 min-h-screen bg-bg pb-6">
    <header class="sticky top-0 z-20 bg-card/95 backdrop-blur border border-border rounded-lg px-4 py-3">
      <div class="flex items-center justify-between gap-3 flex-wrap">
        <div class="flex items-center gap-3 flex-wrap">
          <h1 class="text-[20px] font-semibold text-gray-100 tracking-tight">消息映射研究台</h1>
          <span class="text-[11px] text-muted">每日「AI 解读 → 个股映射」· 描述性统计，非投资建议</span>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <div class="flex bg-bg border border-border rounded-lg p-0.5">
            <button v-for="r in RANGES" :key="r.v"
              class="px-2.5 py-1 rounded text-xs transition-colors cursor-pointer"
              :class="days === r.v ? 'bg-sky-400/15 text-sky-300' : 'text-muted hover:text-gray-200'"
              @click="days = r.v; loadStats()">{{ r.label }}</button>
          </div>
          <input type="date" v-model="selectedDate" @change="loadDetail(selectedDate)"
            class="px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 cursor-pointer" />
          <button @click="loadAll" :disabled="loading"
            class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-gray-200 disabled:opacity-40 cursor-pointer">
            {{ loading ? '…' : '↻' }}
          </button>
        </div>
      </div>
      <div class="flex items-center gap-3 mt-2 text-[11px] text-muted flex-wrap">
        <span>数据截至 <b class="text-gray-300 font-mono">{{ stats?.as_of || '—' }}</b></span>
        <span>跟踪个股 <b class="text-gray-300 font-mono">{{ stats?.n_stocks || 0 }}</b> 条</span>
        <span class="ml-auto text-amber-300/80">基准 = 映射日开盘价（未扣成本 · 无显著性检验）</span>
      </div>
    </header>

    <div v-if="err" class="rounded-lg border border-fall/40 bg-fall/5 px-4 py-2 text-xs text-fall">
      ⚠ {{ err }}
    </div>

    <!-- 总体统计 -->
    <div class="grid grid-cols-2 md:grid-cols-5 gap-2">
      <div v-for="n in [0,1,3,5,10]" :key="n"
        class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">{{ HOLD_CN[n] }}</div>
        <div class="text-lg font-mono font-semibold" :class="cls(stats?.overall?.['t'+n]?.mean)">
          {{ fmt(stats?.overall?.['t'+n]?.mean) }}
        </div>
        <div class="text-[10px] text-muted">
          n={{ stats?.overall?.['t'+n]?.n || 0 }} · 胜率 {{ fmt(stats?.overall?.['t'+n]?.win_pct, '') }}%
        </div>
      </div>
    </div>

    <div class="flex gap-3 flex-col lg:flex-row">
      <!-- 左：历史日期 -->
      <section class="w-full lg:w-1/4 bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border flex items-center justify-between">
          <h2 class="text-sm font-semibold text-sky-300">① 历史映射</h2>
          <span class="text-[10px] text-muted">{{ days }} 日内</span>
        </div>
        <div class="divide-y divide-border/50 max-h-[70vh] overflow-y-auto">
          <button v-for="d in (stats?.by_date || [])" :key="d.date" @click="pickDate(d.date)"
            class="w-full text-left px-3 py-2 transition-colors cursor-pointer hover:bg-white/[0.03]"
            :class="selectedDate === d.date ? 'bg-sky-400/[0.07] border-l-2 border-sky-400' : 'border-l-2 border-transparent'">
            <div class="flex items-center gap-2 text-xs">
              <span class="font-mono text-gray-200">{{ d.date }}</span>
              <span class="ml-auto text-[10px] text-muted">{{ d.n_stocks }} 只</span>
            </div>
            <div class="flex gap-2 mt-1 text-[10px] text-muted">
              <span>当日 <b :class="cls(d.t0?.mean)" class="font-mono">{{ fmt(d.t0?.mean) }}</b></span>
              <span>T+1 <b :class="cls(d.t1?.mean)" class="font-mono">{{ fmt(d.t1?.mean) }}</b></span>
              <span>T+3 <b :class="cls(d.t3?.mean)" class="font-mono">{{ fmt(d.t3?.mean) }}</b></span>
            </div>
          </button>
          <div v-if="!loading && !(stats?.by_date || []).length"
            class="px-3 py-10 text-center text-xs text-muted">该窗口内没有映射记录</div>
        </div>
      </section>

      <!-- 右：当日详情 -->
      <section class="w-full lg:w-3/4 bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border flex items-center justify-between flex-wrap gap-2">
          <h2 class="text-sm font-semibold text-emerald-300">
            ② {{ detail?.date || selectedDate || '—' }} 的解读与映射
          </h2>
          <span class="text-[10px] text-muted">
            {{ detail?.n_themes || 0 }} 条主线 · {{ detail?.n_stocks || 0 }} 只
            <span v-if="detail?.fallback" class="text-amber-300/80">· 非当日（回退最近一期）</span>
          </span>
        </div>
        <div v-if="detailLoading" class="px-3 py-8 text-center text-xs text-muted">加载中…</div>
        <template v-else-if="detail">
          <div v-if="detail.summary"
            class="mx-3 mt-2 rounded border border-sky-500/20 bg-sky-500/5 p-2 text-xs text-gray-200 leading-relaxed whitespace-pre-wrap">
            {{ cleanAiText(detail.summary) }}
          </div>
          <div class="px-3 py-2 text-[10px] text-muted border-b border-border/50">
            跟踪统计：
            <span v-for="n in [0,1,3,5,10]" :key="n" class="mr-2">
              {{ HOLD_CN[n] }} <b :class="cls(detail.stats?.['t'+n]?.mean)" class="font-mono">{{ fmt(detail.stats?.['t'+n]?.mean) }}</b>
              (n={{ detail.stats?.['t'+n]?.n || 0 }})
            </span>
          </div>
          <div class="divide-y divide-border/50 max-h-[62vh] overflow-y-auto">
            <div v-for="(th, ti) in (detail.themes || [])" :key="ti" class="px-3 py-2">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="text-xs font-semibold text-gray-100">{{ th.title }}</span>
                <span v-if="th.direction" class="px-1 rounded text-[10px] border"
                  :class="String(th.direction).includes('利空') ? 'border-emerald-500/30 text-emerald-300'
                    : (String(th.direction).includes('利好') ? 'border-rose-500/30 text-rose-300' : 'border-border text-muted')">
                  {{ th.direction }}</span>
                <span v-if="th.tip" class="text-[10px] text-amber-300/70">提示：{{ th.tip }}</span>
              </div>
              <div v-if="th.logic" class="text-[11px] text-muted mt-0.5">{{ th.logic }}</div>
              <div v-for="s in trackedOf(th)" :key="s.code" class="mt-1.5 pl-2 border-l border-border/40">
                <div class="flex items-center gap-2 flex-wrap text-xs">
                  <router-link :to="'/stock/' + s.code" class="font-semibold text-gray-200 hover:text-accent hover:underline">
                    <StockName :code="s.code" :name="s.name" />
                  </router-link>
                  <span class="text-[10px] text-muted font-mono">{{ s.code }}</span>
                  <span class="text-[10px] text-muted">{{ s.group }}<template v-if="s.note"> · {{ s.note }}</template></span>
                  <span class="ml-auto flex items-center gap-2">
                    <span v-for="n in [1,3,5]" :key="n" class="text-[10px] text-muted">
                      T+{{n}} <b class="font-mono" :class="cls(s.returns?.[String(n)])">{{ fmt(s.returns?.[String(n)]) }}</b>
                    </span>
                    <span class="flex items-end gap-[1px] h-6 w-20" :title="`基准 ${s.base || '—'} @ ${s.base_date || '—'}`">
                      <span v-for="(p,i) in (s.series || []).slice(-16)" :key="i"
                        class="min-w-[3px] flex-1 rounded-t"
                        :class="p.pct >= 0 ? 'bg-rise/50' : 'bg-fall/50'"
                        :style="{ height: Math.max(8, Math.min(100, 50 + p.pct * 3)) + '%' }"
                        :title="`${p.date} · ${p.close} · ${p.pct}%`" />
                    </span>
                  </span>
                </div>
              </div>
            </div>
          </div>
          <div class="px-3 py-2 text-[10px] text-muted/80 border-t border-border/50">
            {{ detail.disclaimer }}
          </div>
        </template>
        <div v-else class="px-3 py-10 text-center text-xs text-muted">选一个日期查看当日映射</div>
      </section>
    </div>

    <!-- 分主线统计 + 最好/最差 -->
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
      <section class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold text-indigo-300">③ 分主线统计</div>
        <div class="max-h-72 overflow-y-auto divide-y divide-border/50">
          <div v-for="x in (stats?.by_theme || [])" :key="x.theme" class="px-3 py-2 text-xs">
            <div class="flex items-center gap-2">
              <span class="text-gray-200">{{ x.theme }}</span>
              <span class="ml-auto text-[10px] text-muted">{{ x.n_stocks }} 只</span>
            </div>
            <div class="flex gap-3 mt-1 text-[10px] text-muted">
              <span>T+1 <b :class="cls(x.t1?.mean)" class="font-mono">{{ fmt(x.t1?.mean) }}</b></span>
              <span>T+3 <b :class="cls(x.t3?.mean)" class="font-mono">{{ fmt(x.t3?.mean) }}</b></span>
              <span>T+5 <b :class="cls(x.t5?.mean)" class="font-mono">{{ fmt(x.t5?.mean) }}</b></span>
              <span>胜率(T+3) {{ fmt(x.t3?.win_pct, '') }}%</span>
            </div>
          </div>
          <div v-if="!(stats?.by_theme || []).length" class="px-3 py-8 text-center text-xs text-muted">暂无数据</div>
        </div>
      </section>
      <section class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold text-amber-300">④ T+1 最好 / 最差</div>
        <div class="grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-border/50">
          <div>
            <div v-for="s in (stats?.top || []).slice(0, 8)" :key="'t'+s.code+s.date"
              class="px-3 py-1.5 flex items-center gap-2 text-[11px]">
              <span class="font-mono text-muted">{{ s.date }}</span>
              <span class="text-gray-200 truncate">{{ s.name }}</span>
              <span class="ml-auto font-mono" :class="cls(s.returns?.['1'])">{{ fmt(s.returns?.['1']) }}</span>
            </div>
          </div>
          <div>
            <div v-for="s in (stats?.bottom || []).slice(0, 8)" :key="'b'+s.code+s.date"
              class="px-3 py-1.5 flex items-center gap-2 text-[11px]">
              <span class="font-mono text-muted">{{ s.date }}</span>
              <span class="text-gray-200 truncate">{{ s.name }}</span>
              <span class="ml-auto font-mono" :class="cls(s.returns?.['1'])">{{ fmt(s.returns?.['1']) }}</span>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { getJin10MapStats, getJin10MapDetail } from '../api/modules/system'
import StockName from '../components/StockName.vue'

const RANGES = [
  { v: 7, label: '近7日' }, { v: 30, label: '近30日' }, { v: 90, label: '近90日' },
]
const HOLD_CN = { 0: '当日开→收', 1: 'T+1', 3: 'T+3', 5: 'T+5', 10: 'T+10' }
const days = ref(30)
const selectedDate = ref('')
const stats = ref(null)
const detail = ref(null)
const loading = ref(false)
const detailLoading = ref(false)
const err = ref('')

function cleanAiText(s) {
  return String(s || '')
    .replace(/\*\*/g, '')
    .replace(/\n{2,}/g, '\n')
    .replace(/^\n+|\n+$/g, '')
}
function fmt(v, suffix = '%') {
  return v == null ? '—' : `${Number(v) > 0 ? '+' : ''}${Number(v).toFixed(2)}${suffix}`
}
function cls(v) {
  return v == null ? 'text-muted' : (Number(v) > 0 ? 'text-rise' : (Number(v) < 0 ? 'text-fall' : 'text-muted'))
}
function trackedOf(th) {
  const out = (detail.value?.tracked || []).filter(
    x => x.theme === th.title && x.date === detail.value?.date)
  return out
}
async function loadStats() {
  loading.value = true
  err.value = ''
  try {
    const r = await getJin10MapStats(days.value)
    stats.value = r.data || null
    if (!(stats.value?.by_date || []).some(x => x.date === selectedDate.value)) {
      selectedDate.value = stats.value?.by_date?.[0]?.date || ''
    }
  } catch (e) {
    err.value = `统计加载失败：${e?.message || e}`
  } finally {
    loading.value = false
  }
}
async function loadDetail(date) {
  if (!date) { detail.value = null; return }
  detailLoading.value = true
  try {
    const r = await getJin10MapDetail(date)
    detail.value = r.data || null
  } catch (e) {
    err.value = `当日映射加载失败：${e?.message || e}`
  } finally {
    detailLoading.value = false
  }
}
async function loadAll() {
  await loadStats()
  if (selectedDate.value) await loadDetail(selectedDate.value)
}
function pickDate(d) {
  selectedDate.value = d
  loadDetail(d)
}
onMounted(async () => {
  await loadStats()
  if (selectedDate.value) await loadDetail(selectedDate.value)
})
</script>
