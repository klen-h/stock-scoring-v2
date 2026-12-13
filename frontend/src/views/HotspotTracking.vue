<template>
  <div class="fade-in flex flex-col gap-3 min-h-screen bg-bg pb-6">
    <!-- 顶部控制条 -->
    <header class="sticky top-0 z-20 bg-card/95 backdrop-blur border border-border rounded-lg px-4 py-3">
      <div class="flex items-center justify-between gap-3 flex-wrap">
        <div class="flex items-center gap-3 flex-wrap">
          <h1 class="text-[20px] font-semibold text-gray-100 tracking-tight">市场热点追踪</h1>
          <span class="text-[11px] text-muted">研究台 · 时间先后与关联，不是因果与买卖建议</span>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <div class="flex bg-bg border border-border rounded-lg p-0.5">
            <button v-for="d in RANGES" :key="d.v"
                    class="px-2.5 py-1 rounded text-xs transition-colors cursor-pointer"
                    :class="days === d.v ? 'bg-sky-400/15 text-sky-300' : 'text-muted hover:text-gray-200'"
                    @click="days = d.v; load()">{{ d.label }}</button>
          </div>
          <div class="flex bg-bg border border-border rounded-lg p-0.5">
            <button v-for="t in TYPES" :key="t.v"
                    class="px-2.5 py-1 rounded text-xs transition-colors cursor-pointer"
                    :class="plateType === t.v ? 'bg-indigo-400/15 text-indigo-300' : 'text-muted hover:text-gray-200'"
                    @click="plateType = t.v; load()">{{ t.label }}</button>
          </div>
          <select v-model="sort" @change="applySort"
                  class="px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 cursor-pointer">
            <option value="heat">按热度</option>
            <option value="first_date">按首现时间</option>
            <option value="precursor">按前兆数</option>
          </select>
          <!-- ★ 2026-12-13（用户）：只看"政策"与"美国/海外"两类快讯 -->
          <div class="flex bg-bg border border-border rounded-lg p-0.5">
            <button v-for="f in FOCUS" :key="f.v"
                    class="px-2.5 py-1 rounded text-xs transition-colors cursor-pointer"
                    :class="focus === f.v ? 'bg-amber-400/15 text-amber-300' : 'text-muted hover:text-gray-200'"
                    @click="focus = f.v; load()">{{ f.label }}</button>
          </div>
          <button @click="analyze" :disabled="analyzing || !selected"
                  class="px-3 py-1 rounded text-xs border border-indigo-400/40 text-indigo-300
                         bg-indigo-400/5 hover:bg-indigo-400/15 disabled:opacity-40 cursor-pointer">
            {{ analyzing ? '精判中…' : 'LLM 精判' }}
          </button>
          <button @click="load()" :disabled="loading"
                  class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-gray-200 disabled:opacity-40 cursor-pointer">
            {{ loading ? '…' : '↻' }}
          </button>
        </div>
      </div>
      <div class="flex items-center gap-3 mt-2 text-[11px] text-muted flex-wrap">
        <span>数据截至 <b class="text-gray-300 font-mono">{{ data.as_of || '—' }}</b></span>
        <span>快讯 <b class="text-gray-300 font-mono">{{ data.news_count || 0 }}</b> 条</span>
        <span>热点 <b class="text-gray-300 font-mono">{{ hotspots.length }}</b> 个</span>
        <span v-if="data.llm_cached" class="text-indigo-300/80">LLM 缓存 {{ data.llm_cached }} 条</span>
        <span class="ml-auto text-amber-300/80">⚠ {{ data.window_note || '快讯库窗口受限' }}</span>
      </div>
    </header>

    <div v-if="error" class="rounded-lg border border-fall/40 bg-fall/5 px-4 py-2 text-xs text-fall">
      ⚠ {{ error }}
    </div>

    <!-- 双区 -->
    <div class="flex gap-3 flex-col lg:flex-row">
      <!-- 左：热点回顾 -->
      <section class="w-full lg:w-3/5 bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-4 py-2.5 border-b border-border flex items-center justify-between">
          <h2 class="text-sm font-semibold text-sky-300">① 热点回顾</h2>
          <span class="text-[10px] text-muted">确定性规则识别 · 可复现可审计</span>
        </div>
        <div class="divide-y divide-border/50 max-h-[70vh] overflow-y-auto">
          <button v-for="h in hotspots" :key="h.key" @click="select(h)"
                  class="w-full text-left px-4 py-3 transition-colors cursor-pointer hover:bg-white/[0.03]"
                  :class="selected && selected.key === h.key ? 'bg-sky-400/[0.07] border-l-2 border-sky-400' : 'border-l-2 border-transparent'">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="text-sm font-semibold text-gray-100">{{ h.name }}</span>
              <span class="text-[10px] px-1.5 py-0.5 rounded font-semibold" :class="stageClass(h.stage.code)">
                {{ h.stage.label }}
              </span>
              <span v-if="h.pre_hinted" class="text-[10px] px-1.5 py-0.5 rounded bg-amber-400/15 text-amber-300">
                已被提前预示
              </span>
              <span class="ml-auto text-[10px] text-muted font-mono">{{ h.first_date }} → {{ h.last_date }}</span>
            </div>
            <div class="flex items-center gap-4 mt-1.5 text-[11px] text-muted flex-wrap">
              <span>上榜 <b class="text-gray-300 font-mono">{{ h.days_on }}</b> 日</span>
              <span>峰值 <b class="text-sky-300 font-mono">#{{ h.peak_rank }}</b></span>
              <span>累计 <b :class="h.total_rate > 0 ? 'text-rise' : 'text-fall'" class="font-mono">{{ fmt(h.total_rate) }}%</b></span>
              <span>关联快讯 <b class="text-gray-300 font-mono">{{ (h.news || []).length }}</b></span>
            </div>
            <div v-if="selected && selected.key === h.key && h.timeline.length"
                 class="flex items-end gap-[2px] h-9 mt-2 overflow-x-auto">
              <div v-for="(p, i) in h.timeline" :key="i" class="min-w-[5px] flex-1 rounded-t cursor-help"
                   :class="p.rate >= 0 ? 'bg-rise/50' : 'bg-fall/50'"
                   :style="{ height: Math.max(10, Math.min(100, 100 - p.rank)) + '%' }"
                   :title="`${p.date} · 排名 #${p.rank} · 区间涨幅 ${fmt(p.rate)}%${p.is_new ? ' · 新进' : ''}`">
              </div>
            </div>
          </button>
          <div v-if="!loading && !hotspots.length" class="px-4 py-10 text-center text-xs text-muted">
            该时间窗内没有满足判据的热点（上榜≥3日 · 峰值≤20 · 累计涨幅为正）
          </div>
        </div>
      </section>

      <!-- 右：前兆快讯 -->
      <section class="w-full lg:w-2/5 bg-card border border-border rounded-lg overflow-hidden flex flex-col">
        <div class="px-4 py-2.5 border-b border-border flex items-center justify-between flex-wrap gap-2">
          <h2 class="text-sm font-semibold text-indigo-300">② 前兆快讯</h2>
          <div class="flex gap-1">
            <button v-for="f in FILTERS" :key="f.v"
                    class="px-2 py-0.5 rounded text-[10px] cursor-pointer transition-colors"
                    :class="newsFilter === f.v ? 'bg-indigo-400/15 text-indigo-300' : 'text-muted hover:text-gray-200'"
                    @click="newsFilter = f.v">{{ f.label }}</button>
          </div>
        </div>
        <div class="px-4 py-2 text-[11px] text-muted border-b border-border/50" v-if="selected">
          当前热点：<b class="text-gray-200">{{ selected.name }}</b> · 首现 {{ selected.first_date }}
          <span v-if="selected.stage.note" class="block mt-0.5 text-muted/70">{{ selected.stage.note }}</span>
        </div>
        <div class="divide-y divide-border/50 max-h-[70vh] overflow-y-auto flex-1">
          <div v-for="n in filteredNews" :key="n.news_id" class="px-4 py-3">
            <div class="flex items-center gap-2 flex-wrap text-[10px]">
              <span class="font-mono" :class="timingColor(n.timing)">{{ timingLabel(n) }}</span>
              <span class="px-1.5 py-0.5 rounded bg-white/5 text-gray-300">{{ typeLabel(n.link_type) }}</span>
              <span v-if="n.origin === 'llm'" class="px-1.5 py-0.5 rounded bg-indigo-400/15 text-indigo-300">LLM 精判</span>
              <span class="ml-auto text-muted">{{ n.source }} · {{ n.time }}</span>
            </div>
            <!-- ★ 2026-12-13：标题才是关键词匹配依据，正文只是补充 —— 先把命中的那句给用户看 -->
            <p class="mt-1.5 text-xs text-gray-200 leading-relaxed font-medium">{{ n.title || n.text }}</p>
            <p v-if="n.title && n.text" class="mt-1 text-[10px] text-muted/80 leading-relaxed">{{ n.text }}</p>
            <p v-if="n.evidence" class="mt-1 text-[10px] text-indigo-300/80">依据：{{ n.evidence }}</p>
          </div>
          <div v-if="selected && !filteredNews.length" class="px-4 py-10 text-center text-xs text-muted">
            该热点没有{{ newsFilter === 'all' ? '' : FILTERS.find(f => f.v === newsFilter).label }}关联快讯
          </div>
          <div v-if="!selected" class="px-4 py-10 text-center text-xs text-muted">
            从左侧选一个热点，查看快讯与它的时间先后
          </div>
        </div>
      </section>
    </div>

    <footer class="text-[10px] text-muted/70 px-1 leading-relaxed">
      观察器：仅展示时间先后与关键词关联，不推断因果、不构成买卖建议。快讯文本仅在用户手动点「LLM 精判」时外发，
      结果按热点+快讯+模型幂等缓存。前兆窗口受快讯库最早日期约束（见顶部说明）。
    </footer>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { getHotspotTracking, analyzeHotspotLinks } from '../api'

const RANGES = [{ v: 7, label: '7天' }, { v: 30, label: '30天' }, { v: 60, label: '60天' }]
const TYPES = [{ v: 17, label: '题材' }, { v: 15, label: '概念' }]
const FILTERS = [
  { v: 'all', label: '全部' }, { v: 'precursor', label: '前兆' },
  { v: 'sync', label: '同日' }, { v: 'followup', label: '后续' },
]
// ★ 2026-12-13（用户）：快讯关注面 —— 只看"政策"与"美国/海外"两类
const FOCUS = [{ v: '', label: '全部快讯' }, { v: 'policy_us', label: '政策·美国' }]
const days = ref(30)
const plateType = ref(17)
const sort = ref('heat')
const focus = ref('')
const data = ref({})
const hotspots = ref([])
const selected = ref(null)
const newsFilter = ref('all')
const loading = ref(false)
const analyzing = ref(false)
const error = ref('')

const filteredNews = computed(() => {
  const list = (selected.value && selected.value.news) || []
  return newsFilter.value === 'all' ? list : list.filter(n => n.timing === newsFilter.value)
})

function load() {
  loading.value = true
  error.value = ''
  getHotspotTracking({ days: days.value, plate_type: plateType.value,
                       sort: sort.value, focus: focus.value })
    .then(r => {
      const d = r && r.data
      data.value = d || {}
      hotspots.value = (d && d.hotspots) || []
      if (!d || d.ok === false) error.value = (d && d.error) || '数据暂不可用'
      const still = selected.value && hotspots.value.find(h => h.key === selected.value.key)
      selected.value = still || hotspots.value[0] || null
    })
    .catch(e => { error.value = String(e && e.message || e).slice(0, 100); console.error(e) })
    .finally(() => { loading.value = false })
}

function applySort() { load() }
function select(h) { selected.value = h; newsFilter.value = 'all' }

function analyze() {
  if (!selected.value) return
  analyzing.value = true
  analyzeHotspotLinks({ days: days.value, plate_type: plateType.value,
                        limit: 10, focus: focus.value })
    .then(r => {
      const d = r && r.data
      if (d && d.ok === false) error.value = d.error || 'LLM 精判失败'
      load()
    })
    .catch(e => { error.value = String(e && e.message || e).slice(0, 100); console.error(e) })
    .finally(() => { analyzing.value = false })
}

function fmt(v) { return Number(v || 0).toFixed(2) }
function stageClass(c) {
  return ({
    start: 'bg-rise/15 text-rise', ferment: 'bg-sky-400/15 text-sky-300',
    climax: 'bg-amber-400/15 text-amber-300', fading: 'bg-fall/15 text-fall',
  })[c] || 'bg-white/5 text-muted'
}
function timingColor(t) {
  return ({ precursor: 'text-amber-300', sync: 'text-sky-300', followup: 'text-muted' })[t] || 'text-muted'
}
function timingLabel(n) {
  const d = n.lead_days
  if (d === null || d === undefined) return '时间未知'
  if (d > 0) return `提前 ${d} 天`
  if (d === 0) return '同日'
  return `滞后 ${Math.abs(d)} 天`
}
function typeLabel(t) {
  return ({ policy: '政策动向', corporate: '公司公告', industry: '行业消息' })[t] || t || '未分类'
}

onMounted(load)
</script>
