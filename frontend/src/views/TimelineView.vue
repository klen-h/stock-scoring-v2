<template>
  <div class="max-w-[1100px] mx-auto p-4 space-y-3">
    <!-- 头部 -->
    <div class="flex items-end justify-between flex-wrap gap-2">
      <div>
        <h1 class="text-lg font-bold text-gray-100">A股全天时间线</h1>
        <div class="text-[11px] text-muted mt-0.5">
          按当前时刻展开 —— 一个页面看完「现在该干什么」 · 演示日 {{ tl.day || '—' }}
        </div>
      </div>
      <div class="flex items-center gap-2">
        <button @click="expandCurrent" :disabled="!currentKey"
          class="px-2.5 py-1 rounded text-xs border border-accent/40 bg-accent/10 text-accent hover:bg-accent/20 disabled:opacity-40">
          定位到当前
        </button>
        <button @click="load" :disabled="loading"
          class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 disabled:opacity-50">
          {{ loading ? '加载中…' : '刷新' }}
        </button>
      </div>
    </div>

    <div v-if="err" class="bg-card border border-fall/40 rounded-lg p-3 text-xs text-fall">{{ err }}</div>

    <template v-else-if="(tl.stages || []).length">
      <!-- 横向时间轴（点击 → 展开并定位） -->
      <div class="bg-card border border-border rounded-lg p-2 overflow-x-auto">
        <div class="flex items-center gap-1 min-w-max">
          <template v-for="(s, i) in tl.stages" :key="s.key">
            <button @click="focusStage(s.key)"
              class="px-2 py-1 rounded text-[11px] border transition-colors shrink-0"
              :class="currentKey === s.key
                ? 'border-accent/70 bg-accent/20 text-accent font-semibold'
                : (expandedKeys.has(s.key)
                   ? 'border-accent/40 bg-accent/10 text-gray-200'
                   : 'border-border text-muted hover:text-gray-200 hover:border-accent/30')">
              <span class="font-mono">{{ s.time }}</span>
              <span class="ml-1">{{ shortLabel(s.label) }}</span>
            </button>
            <span v-if="i < tl.stages.length - 1" class="text-muted/30 text-[10px] shrink-0">›</span>
          </template>
        </div>
      </div>

      <!-- ★★ 2026-12-02 用户：系统推送到企微的信息，收集起来、展开收起、轮询实时获取。
           放在时间线之上 —— 「系统今天推了什么」比「按时刻该干什么」更该第一眼看到。 -->
      <PushLogCard :day="tl.day" :default-open="true" :interval-ms="30000" />

      <!-- 折叠卡片列表 -->
      <div class="space-y-2">
        <StageCard v-for="s in tl.stages" :key="s.key"
          :ref="el => setRef(s.key, el)"
          :stage="s"
          :expanded="expandedKeys.has(s.key)"
          :is-current="currentKey === s.key"
          @toggle="toggleStage(s.key)">

          <!-- 头部右侧状态：该时段产出摘要 -->
          <template #status>
            <span v-if="statusOf(s.key)" class="px-1.5 py-0.5 rounded text-[10px] bg-white/5 border border-border text-muted">
              {{ statusOf(s.key) }}
            </span>
          </template>

          <div class="space-y-2.5">
            <!-- ① 现在能看到什么（真实数据） -->
            <div v-if="workspaceOf(s.key)" class="rounded border border-border/60 bg-bg/40 p-2">
              <div class="text-[10px] font-semibold text-accent mb-1">现在能看到什么</div>

              <!-- a. 盘前研判摘要（08:35 / 09:10） -->
              <template v-if="workspaceOf(s.key) === 'brief'">
                <div v-if="brief.loading" class="text-[11px] text-muted">加载盘前研判…（首次约 3 秒）</div>
                <div v-else-if="brief.err" class="text-[11px] text-fall">{{ brief.err }}</div>
                <div v-else-if="brief.data" class="space-y-1">
                  <div class="flex items-baseline gap-2 flex-wrap">
                    <span class="text-sm font-bold"
                      :class="(brief.data.verdict?.bias || '').includes('多') ? 'text-rise'
                        : ((brief.data.verdict?.bias || '').includes('空') ? 'text-fall' : 'text-gray-200')">
                      {{ brief.data.verdict?.bias }}
                    </span>
                    <span class="text-[10px] text-muted">
                      置信度 {{ brief.data.verdict?.confidence }} · 规则分 {{ fmtSigned(brief.data.verdict?.score) }}
                    </span>
                    <span class="text-[10px] text-amber-400/80">{{ brief.data.verdict?.target }}</span>
                  </div>
                  <div v-for="(it, i) in briefTop" :key="'b' + i"
                    class="text-[11px] text-gray-300 leading-snug">
                    · {{ it.label }}：{{ it.value }}
                  </div>
                  <div class="text-[10px] text-muted/70">{{ brief.data.verdict?.target_caution }}</div>
                  <router-link to="/premarket" target="_blank"
                    class="inline-block text-[10px] text-accent hover:underline">查看完整研判 →</router-link>
                </div>
                <div v-else class="text-[11px] text-muted">暂无数据</div>
              </template>

              <!-- b. 今日盯盘信号（09:25 / 09:30 / 13:00 / 14:45） -->
              <template v-else-if="workspaceOf(s.key) === 'signals'">
                <div v-if="!(signalsOf(s).length)" class="text-[11px] text-muted">
                  该时段还没有信号 —— 没消息就是好消息（实测一天 15 条左右，多数是噪音）
                </div>
                <div v-else class="space-y-0.5">
                  <div v-for="(x, i) in signalsOf(s).slice(0, 8)" :key="'g' + i"
                    class="flex items-baseline gap-2 text-[11px]">
                    <span class="font-mono text-muted shrink-0">{{ x.time }}</span>
                    <!-- ★ 项目铁律（个股展示规范）：名称带代码、名称→详情、代码→雪球。
                         原来这里只写了 `{{ x.code }}` —— 违反规范，已改用 StockName 组件。 -->
                    <StockName :code="x.code" :name="x.name" class="shrink-0" />
                    <span class="shrink-0" :class="kindCls(x.kind)">{{ kindCn(x.kind) }}</span>
                    <span class="text-muted/70 truncate">{{ x.detail }}</span>
                  </div>
                  <router-link to="/watch-radar" target="_blank"
                    class="inline-block text-[10px] text-accent hover:underline mt-0.5">
                    打开个股盯盘 →
                  </router-link>
                </div>
              </template>

              <!-- c. 早盘复盘（11:30） -->
              <template v-else-if="workspaceOf(s.key) === 'amreview'">
                <div v-if="amr.loading" class="text-[11px] text-muted">加载早盘复盘…</div>
                <div v-else-if="amr.err" class="text-[11px] text-muted">{{ amr.err }}</div>
                <div v-else-if="amr.data" class="text-[11px] text-gray-300 leading-snug">
                  <div v-for="(l, i) in amrLines" :key="'am' + i">· {{ l }}</div>
                  <router-link to="/" target="_blank"
                    class="inline-block text-[10px] text-accent hover:underline mt-0.5">
                    去工作台看完整复盘 →
                  </router-link>
                </div>
                <div v-else class="text-[11px] text-muted">当日尚未生成（11:32 起才有）</div>
              </template>

              <!-- d. 数据核对（15:00 / 22:00） -->
              <template v-else-if="workspaceOf(s.key) === 'health'">
                <div class="grid grid-cols-2 gap-1">
                  <div v-for="(n, k) in (tl.demo?.tables || {})" :key="'h' + k"
                    class="flex items-center justify-between text-[11px]">
                    <span class="text-muted">{{ k }}</span>
                    <span class="font-mono" :class="n ? 'text-rise' : 'text-amber-400'">
                      {{ n === null ? '查不到' : (n ? n + ' 条' : '未落库') }}
                    </span>
                  </div>
                </div>
                <div class="text-[10px] text-muted/70 mt-1">
                  宏观快照：{{ (tl.demo?.snapshots || []).join(' / ') || '未取到' }}
                  <span class="ml-1">（09:10 与 15:03 是隔夜涨跌的两端基准）</span>
                </div>
              </template>
            </div>

            <!-- ② 系统自动 + 你要做 -->
            <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5">
              <div>
                <div class="text-[10px] font-semibold text-sky-300 mb-1">系统自动</div>
                <div v-for="(a, i) in s.auto" :key="'a' + i"
                  class="text-[11px] leading-snug mb-1 pl-2 border-l border-sky-500/30">
                  <div class="text-gray-300">{{ a.what }}</div>
                  <div class="text-[10px] text-muted">
                    <span class="text-sky-400/80 font-mono">{{ a.every }}</span>
                    <span v-if="a.output" class="ml-1">→ {{ a.output }}</span>
                  </div>
                </div>
              </div>
              <div>
                <div class="text-[10px] font-semibold text-rise mb-1">你要做</div>
                <ul class="space-y-0.5">
                  <li v-for="(y, i) in s.you" :key="'y' + i"
                    class="text-[11px] text-gray-300 leading-snug">· {{ y }}</li>
                </ul>
              </div>
            </div>

            <div v-if="s.caveat"
              class="pt-1.5 border-t border-border/40 text-[10px] text-amber-400/85 leading-snug">
              ⚠ {{ s.caveat }}
            </div>
          </div>
        </StageCard>
      </div>

      <!-- 轮询间隔总表 -->
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs font-bold text-gray-200 mb-2">轮询间隔（读自代码常量，改代码本表自动跟随）</div>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-2 text-[11px]">
          <div v-for="(v, k) in (tl.intervals || {})" :key="k"
            class="flex items-baseline justify-between px-2 py-1 rounded bg-white/5">
            <span class="text-muted">{{ intervalCn(k) }}</span>
            <span class="font-mono text-gray-200">{{ v }}</span>
          </div>
        </div>
      </div>

      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs font-bold text-gray-200 mb-1.5">口径说明</div>
        <ul class="space-y-0.5">
          <li v-for="(n, i) in (tl.notes || [])" :key="'n' + i"
            class="text-[11px] text-muted leading-snug">· {{ n }}</li>
        </ul>
      </div>
    </template>

    <div v-else-if="!loading" class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      暂无数据
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import StageCard from '../components/timeline/StageCard.vue'
import PushLogCard from '../components/timeline/PushLogCard.vue'
import StockName from '../components/StockName.vue'
import { getTimeline, getPremarketBrief } from '../api/modules/system'
// ⚠️ `getAmReview` 在 market 模块（/market/amreview），不在 system —— 写错过一次
import { getAmReview } from '../api/modules/market'

const tl = ref({})
const loading = ref(false)
const err = ref('')

// ★ 折叠状态：默认只展开「当前时段」—— 用户打开就能直接干活
const expandedKeys = ref(new Set())
const refs = reactive({})

const brief = reactive({ loading: false, data: null, err: '', loaded: false })
const amr = reactive({ loading: false, data: null, err: '', loaded: false })

function setRef(k, el) { if (el) refs[k] = el }

/* ── 当前时段判定（纯前端，按 HH:mm 比较）────────────────────────── */
const currentKey = computed(() => {
  const stages = tl.value.stages || []
  if (!stages.length) return ''
  const d = new Date()
  const hhmm = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0')
  let cur = ''
  for (const s of stages) {
    if (s.time <= hhmm) cur = s.key
  }
  // 08:30 之前 ⇒ 还没开始，落回第一个
  return cur || stages[0].key
})

/* ── 每个时段嵌入什么真实数据 ───────────────────────────────────── */
// 映射刻意保持"轻"：能用 timeline 已返回的数据就不额外请求
const WORKSPACE = {
  verdict_pre: 'brief',     // 08:35 盘前定调 → 研判摘要
  premarket: 'brief',       // 09:10 盘前 → 研判四层
  open: 'signals',          // 09:25 开盘 → 当日已出信号
  intraday: 'signals',      // 09:30 早盘
  amreview: 'amreview',     // 11:30 早盘复盘
  midday: 'signals',        // 13:00 午盘
  verdict_close: 'signals', // 14:45 尾盘
  postmarket: 'health',     // 15:00 收盘 → 数据核对
  review: 'health',         // 19:30 复盘
}
function workspaceOf(key) { return WORKSPACE[key] || '' }

/* ── 头部状态摘要（折叠时也能看到关键数字）───────────────────────── */
function statusOf(key) {
  const ws = workspaceOf(key)
  if (ws === 'signals') {
    const n = (tl.value.demo?.signals || []).length
    return n ? n + ' 条信号' : '无信号'
  }
  if (ws === 'health') {
    const t = tl.value.demo?.tables || {}
    const zero = Object.values(t).filter(v => v === 0).length
    return zero ? zero + ' 项未落库' : '产出正常'
  }
  return ''
}

/* ── 信号筛选：按该时段起点过滤（用 timeline 已返回的 demo.signals，零请求）── */
function signalsOf(stage) {
  const all = tl.value.demo?.signals || []
  const start = stage.time
  const next = nextStageTime(stage.key)
  return all.filter(x => x.time >= start && (!next || x.time < next))
}
function nextStageTime(key) {
  const st = tl.value.stages || []
  const i = st.findIndex(s => s.key === key)
  return i >= 0 && i + 1 < st.length ? st[i + 1].time : ''
}

/* ── 懒加载：只有展开时才请求，避免首屏打爆 ─────────────────────── */
async function ensureWorkspace(key) {
  const ws = workspaceOf(key)
  if (ws === 'brief' && !brief.loaded && !brief.loading) {
    brief.loading = true
    try {
      const { data } = await getPremarketBrief(false)
      if (data?.error) brief.err = '推演失败：' + data.error
      else brief.data = data
      brief.loaded = true
    } catch (e) {
      brief.err = '加载失败：' + (e?.message || '未知')
    } finally {
      brief.loading = false
    }
  }
  if (ws === 'amreview' && !amr.loaded && !amr.loading) {
    amr.loading = true
    try {
      const { data } = await getAmReview(tl.value.day)
      amr.data = data || null
      amr.loaded = true
    } catch (e) {
      amr.err = '当日尚未生成（11:32 起才有）'
    } finally {
      amr.loading = false
    }
  }
}

const briefTop = computed(() => {
  const secs = brief.data?.sections || []
  const out = []
  for (const s of secs) {
    for (const it of (s.items || [])) {
      if (it.label === '行业主线' || it.label === '板块广度' || it.label === 'A50 期货') {
        out.push(it)
      }
    }
  }
  return out.slice(0, 3)
})

const amrLines = computed(() => {
  const d = amr.data || {}
  const s = d.summary || d.text || ''
  return String(s).split(/\n+/).filter(Boolean).slice(0, 5)
})

/* ── 开合 ──────────────────────────────────────────────────────── */
function toggleStage(key) {
  const s = new Set(expandedKeys.value)
  if (s.has(key)) s.delete(key)
  else {
    s.add(key)
    ensureWorkspace(key)
  }
  expandedKeys.value = s
}

function focusStage(key) {
  const s = new Set(expandedKeys.value)
  s.add(key)
  expandedKeys.value = s
  ensureWorkspace(key)
  const el = refs[key]
  if (el?.$el?.scrollIntoView) el.$el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function expandCurrent() {
  if (currentKey.value) focusStage(currentKey.value)
}

/* ── 工具 ──────────────────────────────────────────────────────── */
function shortLabel(s) { return String(s || '').split(/[（(]/)[0].trim() }

const KIND_CN = {
  breakout: '突破', breakdown: '跌破', wall_ask: '压单', wall_bid: '托单',
  limit_up: '涨停', limit_down: '跌停',
}
function kindCn(k) { return KIND_CN[k] || k }
function kindCls(k) {
  if (k === 'limit_up') return 'text-rise font-semibold'
  if (k === 'limit_down') return 'text-fall font-semibold'
  if (k === 'breakout' || k === 'wall_ask') return 'text-rose-300'
  return 'text-fall'
}

const INTERVAL_CN = {
  watch_radar: '盯盘扫描', flash_in: '快讯(盘中)', flash_off: '快讯(盘外)',
  track: '信号跟踪', stock_cache: '全市场快照', rst_uplimit: '涨停实时',
  flash_brief: '快讯简报',
}
function intervalCn(k) { return INTERVAL_CN[k] || k }

function fmtSigned(x) {
  const n = Number(x)
  if (!Number.isFinite(n)) return '—'
  return (n > 0 ? '+' : '') + n.toFixed(1)
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const { data } = await getTimeline()
    if (data?.error) err.value = '加载失败：' + data.error
    else {
      tl.value = data || {}
      // 首次加载：只展开当前时段
      if (!expandedKeys.value.size) {
        const k = currentKey.value
        if (k) {
          expandedKeys.value = new Set([k])
          ensureWorkspace(k)
        }
      }
    }
  } catch (e) {
    err.value = '请求失败：' + (e?.message || '未知错误')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>
