<template>
  <div class="fade-in space-y-4">
    <!-- 今日宏观方向（规则引擎，独立信号） -->
    <div v-if="macro.direction" class="bg-card border border-border rounded-lg p-4 flex items-center gap-4 flex-wrap">
      <div class="flex items-center gap-3">
        <div class="text-3xl font-bold font-mono" :class="dirColor(macro.direction.level)">{{ macro.direction.score }}</div>
        <div>
          <div class="text-sm font-semibold" :class="dirColor(macro.direction.level)">今日宏观方向 · {{ macro.direction.level }}</div>
          <div class="text-xs text-muted">-100~+100，规则引擎 {{ macro.rules_version }}</div>
          <div class="text-[11px]" :class="macro.locked ? 'text-accent' : 'text-muted'">{{ macro.locked ? `今日锁定 · 生成于 ${macro.generated_at?.slice(11, 16) || '—'}` : '实时计算（当日未锁定）' }}</div>
          <div class="text-[11px]" :class="dataTimeClass(macro.data_time)">数据截至 {{ macro.data_time?.slice(5, 16) || '—' }}<template v-if="macro.data_time && macro.data_time.slice(0, 10) !== todayStr()">（非今日）</template></div>
        </div>
      </div>
      <div class="flex-1 min-w-[200px]">
        <div class="text-sm text-gray-300 mb-1.5">{{ macro.direction.advisory }}</div>
        <div class="flex flex-wrap gap-1" v-if="macro.tags_bull.length || macro.tags_bear.length">
          <span v-for="t in macro.tags_bull" :key="'b'+t"
            class="px-1.5 py-0.5 rounded text-[11px] bg-emerald-500/15 text-emerald-400 border border-emerald-500/20">{{ t }}</span>
          <span v-for="t in macro.tags_bear" :key="'s'+t"
            class="px-1.5 py-0.5 rounded text-[11px] bg-red-500/15 text-red-400 border border-red-500/20">{{ t }}</span>
        </div>
      </div>
      <div class="text-xs text-muted text-right leading-relaxed">
        <div v-for="(label, key) in groupLabels" :key="key">
          {{ label }} <span :class="macro.direction.group_scores[key] > 0 ? 'text-rise' : macro.direction.group_scores[key] < 0 ? 'text-fall' : ''">{{ fmtScore(macro.direction.group_scores[key]) }}</span>
        </div>
      </div>
    </div>

    <!-- 快讯诊断头条（事件面：LLM 油金相关性诊断） -->
    <div v-if="flashDiag" class="bg-card border border-border rounded-lg p-3 flex items-center gap-3 flex-wrap text-xs">
      <span class="text-muted flex-shrink-0">事件诊断</span>
      <span class="font-bold text-sm" :class="flashDiag.correlation_diagnosis?.correlation_state === 'D状态' ? 'text-amber-400' : 'text-gray-200'">
        {{ flashDiag.correlation_diagnosis?.correlation_state || '—' }}
        <span class="text-muted font-normal text-[11px] max-w-[220px] truncate align-bottom inline-block"
              :title="flashDiag.correlation_diagnosis?.d_state_type || ''">
          {{ shortDiagType(flashDiag.correlation_diagnosis?.d_state_type) }}</span>
      </span>
      <span class="text-gray-300 flex-1 min-w-[180px] truncate" :title="flashDiag.dominant_narrative?.narrative">
        {{ flashDiag.dominant_narrative?.narrative || flashDiag.market_mood || '' }}
      </span>
      <span class="text-muted">仓位 <span class="text-accent font-bold">{{ flashDiag.daily_strategy?.overall_position || '—' }}</span></span>
      <router-link to="/monitor" class="text-accent hover:underline flex-shrink-0">详情 →</router-link>
    </div>

    <!-- 市场环境温度（独立信号，不进个股评分） -->
    <div v-if="temp.temperature != null" class="bg-card border border-border rounded-lg p-4 flex items-center gap-4 flex-wrap">
      <div class="flex items-center gap-3">
        <div class="text-3xl font-bold font-mono" :class="levelColor(temp.level)">{{ temp.temperature }}</div>
        <div>
          <div class="text-sm font-semibold" :class="levelColor(temp.level)">市场环境 · {{ temp.level }}</div>
          <div class="text-xs text-muted">0~100，越高越亢奋</div>
        </div>
      </div>
      <div class="flex-1 min-w-[220px] text-sm text-gray-300">{{ temp.advisory }}</div>
      <div class="text-xs text-muted text-right leading-relaxed">
        <div>涨跌比 <span class="text-gray-200">{{ temp.breadth.ratio }}</span>（{{ temp.breadth.up }}涨 / {{ temp.breadth.down }}跌）</div>
        <div>建议买入线 <span class="text-accent font-bold">{{ temp.buy_threshold }}</span> 分</div>
      </div>
    </div>

    <!-- 大盘指数卡片 -->
    <div class="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
      <div v-for="idx in overview.indices" :key="idx.code"
        class="bg-card border border-border rounded-lg p-3 hover:border-accent/40 transition-colors cursor-default">
        <div class="text-xs text-muted mb-1">{{ idx.name }}</div>
        <div class="text-lg font-bold" :class="idx.change_pct >= 0 ? 'text-rise' : 'text-fall'">
          {{ idx.price }}
        </div>
        <div class="text-sm font-medium" :class="idx.change_pct >= 0 ? 'text-rise' : 'text-fall'">
          {{ idx.change_pct >= 0 ? '+' : '' }}{{ idx.change_pct }}%
        </div>
      </div>
      <div v-if="!overview.indices.length" class="col-span-full text-center text-muted py-6">指数加载中...</div>
    </div>

    <!-- 市场统计 -->
    <div v-if="overview.stats.total" class="grid grid-cols-3 md:grid-cols-7 gap-3">
      <StatCard label="上涨" :value="overview.stats.up_count" color="text-rise" />
      <StatCard label="下跌" :value="overview.stats.down_count" color="text-fall" />
      <StatCard label="平盘" :value="overview.stats.flat_count" color="text-muted" />
      <StatCard label="涨停" :value="overview.stats.limit_up" color="text-orange-400" />
      <StatCard label="跌停" :value="overview.stats.limit_down" color="text-blue-400" />
      <StatCard label="平均涨幅" :value="overview.stats.avg_change_pct + '%'" :color="overview.stats.avg_change_pct >= 0 ? 'text-rise' : 'text-fall'" />
      <StatCard label="总成交额" :value="formatAmount(overview.stats.total_amount)" color="text-accent" />
    </div>
    <div v-else class="bg-card border border-border rounded-lg p-6 text-center text-muted">
      股票数据加载中，首次需扫描约14000个代码，请稍候...
    </div>

    <!-- 图表区 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <h3 class="text-sm font-semibold text-muted mb-3">沪深300走势</h3>
      <div ref="indexChartRef" class="h-72"></div>
    </div>

    <!-- 数据新鲜度仪表盘：盘后任务链 11 个环节的"最后更新"，断链一眼可见 -->
    <div v-if="sysStatus" class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between mb-3">
        <h3 class="text-sm font-semibold text-muted">数据新鲜度</h3>
        <span class="text-xs"
          :class="sysStaleCount ? 'text-amber-400' : 'text-emerald-400'">
          {{ sysStatus.summary }}
        </span>
      </div>
      <div class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-6 gap-2">
        <div v-for="src in sysStatus.sources" :key="src.name"
          class="px-2.5 py-2 rounded text-xs cursor-default"
          :class="src.status === 'ok' ? 'bg-emerald-500/10 border border-emerald-500/20'
                 : src.status === 'stale' ? 'bg-amber-500/10 border border-amber-500/20'
                 : 'bg-red-500/10 border border-red-500/20'"
          :title="`${src.name}：最新 ${src.last || '无数据'}（${src.cadence}）`">
          <div class="flex items-center gap-1.5">
            <span class="w-1.5 h-1.5 rounded-full shrink-0"
              :class="src.status === 'ok' ? 'bg-emerald-400' : src.status === 'stale' ? 'bg-amber-400' : 'bg-red-400'"></span>
            <span class="truncate">{{ src.name }}</span>
          </div>
          <div class="text-[10px] text-muted mt-1 font-mono">
            {{ src.last || '无数据' }}<span v-if="src.lag_days"> · 落后{{ src.lag_days }}天</span>
          </div>
        </div>
      </div>

      <!-- ★ 进程内存（2026-09-23）：Render 500MB 实例反复 OOM 的运维出口。
           内存在涨时这里显示「较 N 分钟前增长：谁 +XMB」——增长项就是排查方向。 -->
      <div v-if="mem" class="mt-3 pt-3 border-t border-border text-xs space-y-1">
        <div class="flex items-center gap-3 flex-wrap">
          <span class="text-muted">进程内存</span>
          <span class="font-mono font-semibold" :class="memColor(mem.process.used_pct)">
            {{ mem.process.rss_mb ?? '—' }}MB / {{ mem.process.limit_mb }}MB<template v-if="mem.process.used_pct != null">（{{ mem.process.used_pct }}%）</template>
          </span>
          <span v-if="mem.process.peak_rss_mb" class="text-muted">峰值 {{ mem.process.peak_rss_mb }}MB</span>
          <span class="text-muted">线程 {{ mem.process.threads }}</span>
          <span class="text-muted">已知缓存 {{ mem.caches_total_mb }}MB</span>
        </div>
        <div v-if="memTop.length" class="text-[11px] text-muted">
          占用最多：<template v-for="(c, i) in memTop" :key="c.key"><span class="text-gray-300">{{ shortKey(c.key) }}</span> {{ c.mb }}MB<template v-if="c.items">（{{ c.items }}条）</template><span v-if="i < memTop.length - 1">、</span></template>
        </div>
        <div class="text-[11px]" :class="memGrow.length ? 'text-amber-400' : 'text-muted'">
          <template v-if="mem.diff?.reset">首次记录基线<template v-if="mem.unaccounted_mb != null"> · 未归类 {{ mem.unaccounted_mb }}MB</template></template>
          <template v-else-if="memGrow.length">较 {{ mem.diff.elapsed_min }} 分钟前增长：<template v-for="(g, i) in memGrow" :key="g.key"><span class="text-gray-300">{{ shortKey(g.key) }}</span> {{ g.delta_mb > 0 ? '+' : '' }}{{ g.delta_mb }}MB<template v-if="g.items_delta">/{{ g.items_delta > 0 ? '+' : '' }}{{ g.items_delta }}条</template><span v-if="i < memGrow.length - 1">、</span></template></template>
          <template v-else>较 {{ mem.diff.elapsed_min }} 分钟前无明细增长<template v-if="mem.unaccounted_mb != null"> · 未归类 {{ mem.unaccounted_mb }}MB</template></template>
        </div>
        <div v-if="memTrend.length > 1" class="text-[11px] text-muted">
          采样趋势（{{ (mem.history || []).length }} 次，跨重启）：<span class="font-mono text-gray-300">{{ memTrend.join(' → ') }}%</span>
          <span v-if="memTrend[memTrend.length - 1] >= 70" class="text-amber-400"> ← 偏高，超 80% 会企微告警</span>
        </div>
      </div>

      <!-- ★ 数据库体积（2026-09-24）：Supabase 免费档 500MB/项目，**超限变只读**
           （写入全失败）⇒ 比 OOM 更严重、且不会自愈 ⇒ 必须看得见。分表体积回答"该动谁"。 -->
      <div v-if="dbUsage" class="mt-3 pt-3 border-t border-border text-xs space-y-1">
        <div class="flex items-center gap-3 flex-wrap">
          <span class="text-muted">数据库</span>
          <template v-if="dbUsage.available && dbUsage.total_mb != null">
            <span class="font-mono font-semibold" :class="memColor(dbUsage.used_pct)">
              {{ dbUsage.total_mb }}MB / {{ dbUsage.limit_mb }}MB（{{ dbUsage.used_pct }}%）
            </span>
            <span class="text-muted">剩余 {{ dbUsage.remaining_mb }}MB</span>
          </template>
          <span v-else class="text-muted">不可用（{{ dbUsage.engine }}）</span>
        </div>
        <div v-if="dbTop.length" class="text-[11px] text-muted">
          占用最多：<template v-for="(t, i) in dbTop" :key="t.name"><span class="text-gray-300">{{ t.name }}</span> {{ t.mb }}MB<template v-if="t.live">（{{ t.live }}行）</template><span v-if="i < dbTop.length - 1">、</span></template>
        </div>
        <div v-if="dbUsage.dead_note" class="text-[11px]"
          :class="/偏高/.test(dbUsage.dead_note) ? 'text-amber-400' : 'text-muted'">
          {{ dbUsage.dead_note }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue'
import * as echarts from 'echarts'
import { getIndexKline, getMacroSnapshot, getMacroDaily, getSystemStatus, getSystemMemory, getDbUsage } from '../api'
// ★ 2026-12-06（H4）：市场状态共享缓存（同名函数，调用处零改动）
import {
  getMarketOverviewCached as getMarketOverview,
  getMarketTemperatureCached as getMarketTemperature,
  getFlashDiagnosisCached as getFlashDiagnosis,
} from '../composables/useMarketSessionState'

const overview = ref({ indices: [], stats: {} })
const sysStatus = ref(null)
const sysStaleCount = ref(0)
// ★ 2026-09-23：进程内存（Render 500MB 反复 OOM ⇒ 一眼看到"内存在涨、谁在涨"）
const mem = ref(null)
const memTop = computed(() => (mem.value?.caches || []).filter(c => (c.mb || 0) >= 0.5).slice(0, 4))
const memGrow = computed(() => (mem.value?.diff?.growth || []).slice(0, 3))
// ★ 2026-09-24：数据库体积（Supabase 免费档 500MB/项目 —— **超限变只读**：日批全挂且不会
//   自愈，比 OOM 更致命）⇒ 与进程内存并列，首页常显。
const dbUsage = ref(null)
const dbTop = computed(() => (dbUsage.value?.tables || []).filter(t => (t.mb || 0) >= 1).slice(0, 4))
// 采样趋势（取最多 8 个等距点）—— 来自库里 memory_probe 表 ⇒ **跨 OOM 重启仍连续**
const memTrend = computed(() => {
  const h = mem.value?.history || []
  if (h.length < 2) return []
  const step = Math.max(1, Math.floor(h.length / 8))
  return h.filter((_, i) => i % step === 0).slice(-8).map(x => x.used_pct)
})
const temp = ref({})
const macro = ref({})
const flashDiag = ref(null)
// ★ 2026-10-23：d_state_type 可能带一长串括注 ⇒ 只显示标签，全文进 title
function shortDiagType(s) {
  const t = String(s || '').split(/[（(]/)[0].trim()
  if (!t) return ''
  return t.length > 14 ? `${t.slice(0, 14)}…` : t
}
const indexChartRef = ref(null)
let charts = []

// 宏观方向分组标签
const groupLabels = { china: '中国信号', global: '全球风险', commodity: '商品需求', internal: '内部状态' }

function formatAmount(v) {
  if (!v || v < 1e8) return (v / 1e4).toFixed(0) + '万'
  return (v / 1e8).toFixed(1) + '亿'
}

// 市场温度等级配色：冷→蓝，中性→琥珀，热→红
function levelColor(level) {
  return { '过热': 'text-red-400', '偏热': 'text-orange-400', '中性': 'text-amber-400',
           '偏冷': 'text-cyan-400', '过冷': 'text-blue-400' }[level] || 'text-muted'
}

// 宏观方向等级配色：多→红（A股红涨），空→蓝/青
function dirColor(level) {
  return { '强多': 'text-red-400', '偏多': 'text-orange-400', '中性': 'text-amber-400',
           '偏空': 'text-cyan-400', '强空': 'text-blue-400' }[level] || 'text-muted'
}

// 宏观数据新鲜度：行情时间非今日时黄色警示
function todayStr() {
  const d = new Date()
  const pad = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}
function dataTimeClass(t) {
  if (!t) return ''
  return t.slice(0, 10) === todayStr() ? 'text-muted' : 'text-amber-400'
}

function fmtScore(v) {
  const n = parseFloat(v) || 0
  return (n > 0 ? '+' : '') + n.toFixed(2)
}

async function loadSystemStatus() {
  try {
    const { data } = await getSystemStatus()
    sysStatus.value = data
    sysStaleCount.value = (data.sources || []).filter(x => x.status !== 'ok').length
  } catch (e) { console.warn('数据新鲜度加载失败', e) }
}

// 进程内存诊断：types=0 跳过最重的「GC 对象遍历」（首页会被频繁刷新，别给它加压）；
// history=24 ⇒ 跨重启的采样趋势（库里 memory_probe 表：定时 30 分钟 + 本页访问触发）
async function loadMemory() {
  try {
    const { data } = await getSystemMemory({ types: 0, top: 6, history: 24 })
    mem.value = data
  } catch (e) { console.warn('内存诊断加载失败', e) }
}

// 数据库体积（Supabase 500MB 上限）——后端有 60s 缓存，首页刷新不会真查库
async function loadDbUsage() {
  try {
    const { data } = await getDbUsage({ top: 8 })
    dbUsage.value = data
  } catch (e) { console.warn('库体积加载失败', e) }
}
// 保留最后**两**段（模块.属性）—— 只取最后一段会让 `tencent._cache` 与 `macro._cache`
// 显示成同一个「_cache」，无法判读（2026-09-23 首次线上数据即撞上：都显示 3 条）
function shortKey(k) { return (k || '').split('.').slice(-2).join('.') }
function memColor(pct) {
  if (pct == null) return 'text-muted'
  return pct >= 85 ? 'text-red-400' : pct >= 70 ? 'text-amber-400' : 'text-emerald-400'
}

onMounted(async () => {
  loadSystemStatus()
  loadMemory()
  loadDbUsage()
  try {
    const { data } = await getMarketOverview()
    overview.value = data
  } catch (e) { console.error(e) }

  // 市场环境温度（独立信号，失败不影响主页面）
  try {
    const { data } = await getMarketTemperature()
    temp.value = data
  } catch (e) { console.error(e) }

  // 今日宏观方向：优先早盘锁定快照（每日 08:55 生成），未锁定回退实时计算
  try {
    const { data: dailyRes } = await getMacroDaily(todayStr())
    if (dailyRes.snapshot) {
      macro.value = { ...dailyRes.snapshot, locked: true }
    } else {
      const { data } = await getMacroSnapshot()
      macro.value = { ...data, locked: false }
    }
  } catch (e) {
    console.error(e)
    try {
      const { data } = await getMacroSnapshot()
      macro.value = { ...data, locked: false }
    } catch (e2) { console.error(e2) }
  }

  // 最新 LLM 诊断头条（事件面，失败不影响主页面）
  try {
    const { data } = await getFlashDiagnosis({ limit: 1 })
    flashDiag.value = data.latest?.output || null
  } catch (e) { console.error(e) }

  await nextTick()

  // 沪深300 K线
  try {
    const { data: klineData } = await getIndexKline('000300')
    if (klineData.length && indexChartRef.value) {
      const chart = echarts.init(indexChartRef.value, 'dark')
      charts.push(chart)
      chart.setOption({
        backgroundColor: 'transparent',
        textStyle: { color: '#8b949e' },
        tooltip: { trigger: 'axis' },
        grid: [{ left: '8%', right: '3%', top: '8%', height: '50%' }, { left: '8%', right: '3%', top: '62%', height: '30%' }],
        xAxis: [
          { type: 'category', data: klineData.map(d => d.date), gridIndex: 0, axisLabel: { fontSize: 10 } },
          { type: 'category', data: klineData.map(d => d.date), gridIndex: 1, axisLabel: { show: false } },
        ],
        yAxis: [
          { type: 'value', gridIndex: 0, scale: true, splitLine: { lineStyle: { color: '#21262d' } } },
          { type: 'value', gridIndex: 1, scale: true, splitLine: { show: false }, axisLabel: { formatter: (v) => (v / 1e8).toFixed(1) + '亿' } },
        ],
        dataZoom: [{ type: 'inside', xAxisIndex: [0, 1], start: 60, end: 100 }],
        series: [
          { name: '沪深300', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: klineData.map(d => d.close), lineStyle: { color: '#58a6ff', width: 1.5 }, symbol: 'none', areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{ offset: 0, color: 'rgba(88,166,255,0.2)' }, { offset: 1, color: 'rgba(88,166,255,0)' }]) } },
          { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(d => ({ value: d.volume, itemStyle: { color: d.volume >= 2e12 ? '#ef4444' : '#22c55e' } })), barMaxWidth: 3, tooltip: { valueFormatter: (v) => (v / 1e8).toFixed(2) + '亿' } },
        ],
      })
    }
  } catch (e) { console.error(e) }

  window.addEventListener('resize', () => charts.forEach(c => c.resize()))
})

onBeforeUnmount(() => { charts.forEach(c => c.dispose()); charts = [] })
</script>

<script>
export default {
  components: {
    StatCard: {
      props: ['label', 'value', 'color'],
      template: `
        <div class="bg-card border border-border rounded-lg p-3 text-center">
          <div class="text-xs text-muted">{{ label }}</div>
          <div class="text-lg font-bold mt-1" :class="color">{{ value }}</div>
        </div>
      `,
    },
  },
}
</script>
