<template>
  <div class="fade-in space-y-4">
    <!-- ① 头部 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h1 class="text-lg font-bold text-gray-100">动作协议</h1>
          <p class="text-xs text-muted mt-0.5">
            规则层：触发条件命中 → 首动作 / 裁决 / 仓位路径 / 失效条件。
            盘中命中会推企微。<b class="text-gray-300">不自动下单、不改评分、不进闸门</b>。
          </p>
          <p class="text-[11px] text-muted mt-1">
            与「推演复盘」分工：那张回答<b class="text-gray-300">会怎样</b>，这张回答<b class="text-gray-300">怎么办</b>。
          </p>
        </div>
        <div class="flex gap-2">
          <!-- ★ 2026-12-06：功能说明弹窗（解释自动化边界与两页分工） -->
          <button @click="showHelp = true" title="功能说明 / 自动化到哪一步"
            class="px-2.5 py-1.5 rounded text-xs border border-border text-muted hover:text-violet-300 hover:border-violet-400/40 transition-colors">
            ? 说明
          </button>
          <!-- ★ 2026-12-06（L1）：与「推演复盘」互跳（两页此前只在文字里提到对方） -->
          <router-link to="/thesis" target="_blank" rel="noopener"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors"
            title="协议对应的假设后来对没对">去推演复盘 →</router-link>
          <button @click="reload" :disabled="loading"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-gray-200 transition-colors disabled:opacity-50">
            {{ loading ? '加载中…' : '刷新' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ② 匹配测试：贴一段快讯，看会翻哪张卡 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center gap-2 mb-2 flex-wrap">
        <h2 class="text-sm font-bold text-gray-200">匹配测试</h2>
        <span class="text-[11px] text-muted">
          贴一段快讯/通稿，看会翻哪张卡 —— 不落库、不推送、不调 LLM
        </span>
      </div>
      <textarea v-model="testText" rows="2"
        placeholder="例：粘贴国常会通稿全文，或任意一条快讯…"
        class="w-full px-3 py-2 rounded text-xs bg-bg border border-border text-gray-200 placeholder:text-muted focus:border-accent/40 focus:outline-none resize-y"></textarea>
      <div class="flex items-center gap-2 mt-2 flex-wrap">
        <button @click="doMatch" :disabled="matching || !testText.trim()"
          class="px-3 py-1 rounded text-xs bg-accent/15 text-accent border border-accent/30 hover:bg-accent/25 transition-colors disabled:opacity-50">
          {{ matching ? '匹配中…' : '匹配' }}
        </button>
        <button @click="testText = ''; matchHits = []; matchMsg = ''"
          class="px-3 py-1 rounded text-xs border border-border text-muted hover:text-gray-200 transition-colors">
          清空
        </button>
        <span v-if="matchMsg" class="text-[11px]"
          :class="matchHits.length ? 'text-amber-300' : 'text-muted'">{{ matchMsg }}</span>
      </div>
      <div v-if="matchHits.length" class="mt-2 space-y-1">
        <div v-for="h in matchHits" :key="h.id"
          class="text-[11px] px-2 py-1.5 rounded bg-amber-500/10 border border-amber-500/30 text-amber-200">
          ⚡ 命中「{{ h.name }}」
          <span class="text-muted ml-1">
            · {{ (h._hit_keywords || []).length }} 个关键词：{{ (h._hit_keywords || []).join('、') }}
          </span>
        </div>
      </div>
    </div>

    <!-- ②·五 今日重要快讯留账（★ 2026-11-28，用户："自动收集快讯重要内容"）
         unmatched = 有大事但没卡可翻，就是最该补卡的地方 -->
    <div v-if="news.n" class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-2 mb-2">
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-sm font-bold text-gray-200">今日重要快讯</h2>
          <span class="text-[11px] text-muted">
            {{ news.n }} 条 · 有卡
            <b class="text-emerald-400 font-mono">{{ news.n_matched }}</b>
            · 缺口
            <b class="font-mono" :class="news.n_gap ? 'text-amber-300' : 'text-muted'">{{ news.n_gap }}</b>
          </span>
        </div>
        <span class="text-[10px] text-muted">口径：important 或 热度 爆/沸/热</span>
      </div>
      <p v-if="news.n_gap" class="text-[11px] text-amber-300 mb-2">⚠️ {{ news.hint }}</p>
      <div class="space-y-1 max-h-48 overflow-y-auto">
        <div v-for="(n, i) in newsList" :key="n.news_id || i"
          class="flex items-start gap-2 text-[11px] px-2 py-1.5 rounded border"
          :class="n.protocol_ids.length
            ? 'bg-bg/60 border-border/40'
            : 'bg-amber-500/5 border-amber-500/25'">
          <span class="font-mono text-muted shrink-0">{{ (n.time || '').slice(11, 16) }}</span>
          <span class="shrink-0 px-1 py-0.5 rounded text-[10px]"
            :class="n.hot === '爆' || n.hot === '沸'
              ? 'bg-rise/15 text-rise' : 'bg-white/5 text-muted'">{{ n.hot || '—' }}</span>
          <span class="flex-1 text-gray-300 leading-relaxed">{{ n.content }}</span>
          <span v-if="n.protocol_ids.length" class="shrink-0 text-[10px] text-emerald-400">
            → {{ n.protocol_names }}
          </span>
          <!-- 缺口 → 一键 LLM 起草（只起草不登记，人工改完再存） -->
          <button v-else @click="draftNews(n)" :disabled="!!drafting"
            class="shrink-0 px-1.5 py-0.5 rounded text-[10px] bg-amber-500/15 text-amber-300 border border-amber-500/30 hover:bg-amber-500/25 transition-colors disabled:opacity-50">
            {{ drafting === n.news_id ? '起草中…' : '起草' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ②·六 协议草案（LLM 起草 · 人工审阅后登记） -->
    <div v-if="draftForm" class="bg-card border border-accent/40 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2 flex-wrap gap-2">
        <div class="flex items-center gap-2">
          <h2 class="text-sm font-bold text-accent">协议草案</h2>
          <span class="text-[11px] text-muted">LLM 起草 · 审阅修改后登记</span>
        </div>
        <button @click="draftForm = null"
          class="text-[10px] px-2 py-0.5 rounded border border-border text-muted hover:text-gray-200">取消</button>
      </div>
      <p v-if="draftSource" class="text-[10px] text-muted mb-2 leading-relaxed">来源：{{ draftSource }}</p>
      <div v-for="(w, i) in draftWarns" :key="i" class="text-[11px] text-amber-300 mb-1">⚠️ {{ w }}</div>

      <div class="grid grid-cols-1 gap-2 mt-2">
        <div>
          <div class="text-[10px] text-muted mb-1">名称</div>
          <input v-model="draftForm.name"
            class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none" />
        </div>
        <div>
          <div class="text-[10px] text-muted mb-1">触发关键词（逗号分隔，至少 2 个）</div>
          <input v-model="draftForm.keywords"
            class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none" />
        </div>
        <div>
          <div class="text-[10px] text-muted mb-1">分支预案（每行一条，格式：如果 X → 则 Y）</div>
          <textarea v-model="draftForm.branches" rows="4"
            class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none resize-y"></textarea>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
          <div>
            <div class="text-[10px] text-muted mb-1">首动作（T+0）</div>
            <textarea v-model="draftForm.first_move" rows="3"
              class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none resize-y"></textarea>
          </div>
          <div>
            <div class="text-[10px] text-muted mb-1">裁决条款</div>
            <textarea v-model="draftForm.verdict" rows="3"
              class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none resize-y"></textarea>
          </div>
          <div>
            <div class="text-[10px] text-muted mb-1">仓位路径（可空）</div>
            <textarea v-model="draftForm.position_path" rows="2"
              class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none resize-y"></textarea>
          </div>
          <div>
            <div class="text-[10px] text-muted mb-1">失效条件</div>
            <textarea v-model="draftForm.invalidate" rows="2"
              class="w-full px-2 py-1 rounded text-xs bg-bg border border-border text-gray-200 focus:border-accent/40 focus:outline-none resize-y"></textarea>
          </div>
        </div>
      </div>
      <div class="flex items-center gap-2 mt-3">
        <button @click="confirmDraft" :disabled="savingDraft"
          class="px-3 py-1.5 rounded text-xs bg-accent/15 text-accent border border-accent/30 hover:bg-accent/25 transition-colors disabled:opacity-50">
          {{ savingDraft ? '登记中…' : '登记这张卡' }}
        </button>
        <span v-if="draftErr" class="text-[11px] text-fall">{{ draftErr }}</span>
      </div>
    </div>

    <!-- ③ 协议卡列表 -->
    <div v-if="err" class="text-xs text-fall px-1">⚠️ {{ err }}</div>

    <div v-if="!loading && !list.length"
      class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      还没有协议卡<br />
      <span class="text-[10px] mt-1 inline-block">
        跑 <code class="px-1 py-0.5 rounded bg-bg border border-border">python scripts/seed_action_protocol.py</code>
        或调 <code class="px-1 py-0.5 rounded bg-bg border border-border">POST /api/thesis/protocols</code> 登记
      </span>
    </div>

    <!-- ★ 2026-12-06（用户："卡片改为一行两个，页面太长影响体验"）：
         两列网格 + 卡内收紧间距/字号。实测 6 张卡、首动作 20~53 字，
         两列后从 ~6 屏压到 ~2 屏，四段动作仍保持卡内 2 列（每列约 250px 够放）。 -->
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-3 items-start">
    <div v-for="p in list" :key="p.id"
      class="bg-card border rounded-lg p-3 transition-colors"
      :class="hitIds.has(p.id) ? 'border-amber-500/60 shadow-lg shadow-amber-500/5' : 'border-border'">
      <div class="flex items-center justify-between gap-2 mb-1.5 flex-wrap">
        <div class="flex items-center gap-1.5 flex-wrap min-w-0">
          <span class="text-xs font-bold text-gray-100 truncate">{{ p.name }}</span>
          <span class="px-1 py-0.5 rounded text-[9px] border shrink-0"
            :class="p.status === 'active'
              ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
              : 'bg-white/5 text-muted border-border'">
            {{ p.status === 'active' ? '启用' : '归档' }}
          </span>
          <span v-if="hitIds.has(p.id)"
            class="px-1 py-0.5 rounded text-[9px] bg-amber-500/20 text-amber-300 shrink-0">命中</span>
        </div>
        <button v-if="p.status === 'active'" @click="archive(p)" :disabled="archiving === p.id"
          class="text-[9px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-fall hover:border-fall/40 transition-colors disabled:opacity-50 shrink-0">
          {{ archiving === p.id ? '…' : '归档' }}
        </button>
      </div>

      <!-- 触发器：日历事件 或 快讯关键词（二者之一） -->
      <div v-if="p.calendar && p.calendar.date"
        class="flex items-center gap-1.5 text-[10px] mb-1.5 flex-wrap px-1.5 py-1 rounded bg-sky-500/10 border border-sky-500/25">
        <span class="text-sky-300 shrink-0">📅</span>
        <span class="font-mono text-sky-200">{{ p.calendar.date }}</span>
        <span class="text-gray-200">{{ p.calendar.event }}</span>
        <span v-if="p.calendar.time" class="text-muted">{{ p.calendar.time }}</span>
        <span v-if="p.calendar.note" class="text-[9px] text-muted w-full">{{ p.calendar.note }}</span>
      </div>
      <div v-if="(p.trigger.keywords || []).length"
        class="flex items-start gap-1.5 text-[10px] mb-1.5 flex-wrap">
        <span class="text-muted shrink-0">触发</span>
        <span class="flex items-center gap-1 flex-wrap">
          <span v-for="k in (p.trigger.keywords || [])" :key="k"
            class="px-1 py-0.5 rounded bg-white/5 border border-border/50 text-gray-300">{{ k }}</span>
        </span>
        <span class="text-muted ml-auto shrink-0">
          min_hits {{ p.trigger.min_hits || 1 }} · {{ p.trigger.window || '—' }}
        </span>
      </div>
      <p v-if="p.trigger && p.trigger.note" class="text-[9px] text-muted mb-1.5 -mt-0.5 leading-snug">{{ p.trigger.note }}</p>

      <!-- ★ 分支预案：如果…就…（去掉"则"标签 + 收紧行高，省 1/3 垂直空间） -->
      <div v-if="(p.branches || []).length" class="mb-1.5 space-y-0.5">
        <div v-for="(b, i) in p.branches" :key="i"
          class="flex items-start gap-1 text-[10px] px-1.5 py-1 rounded bg-bg/70 border border-border/40 leading-snug">
          <span class="shrink-0 text-sky-300">如果</span>
          <span class="text-gray-300 flex-1">{{ b.if }}</span>
          <span class="shrink-0 text-muted">→</span>
          <span class="text-gray-200 flex-1">{{ b.then }}</span>
        </div>
      </div>

      <!-- 四段动作：卡内固定 2 列（卡片本身已占半屏，每列约 250px 够放） -->
      <div class="grid grid-cols-2 gap-1.5">
        <div v-for="f in FIELDS" :key="f.key"
          class="bg-bg/60 border border-border/40 rounded px-2 py-1.5">
          <div class="text-[9px] text-muted mb-0.5">{{ f.icon }} {{ f.label }}</div>
          <div class="text-[10px] leading-snug whitespace-pre-line break-words" :class="f.cls">
            {{ p[f.key] || '—' }}
          </div>
        </div>
      </div>
    </div>
    </div>

    <p class="text-[10px] text-muted px-1">
      协议卡只回答「触发后第一步做什么」，不构成买卖建议。命中推送走企微，每张卡每日至多一次。
    </p>

    <!-- ★ 2026-12-06：功能说明（与推演复盘共用） -->
    <FeatureHelpModal kind="protocol" :open="showHelp" @close="showHelp = false" />
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import FeatureHelpModal from '../components/FeatureHelpModal.vue'
import {
  getActionProtocols, matchActionProtocol, archiveActionProtocol, getProtocolNews,
  createActionProtocol, draftProtocolFromNews,
} from '../api/modules/system'

// ★ 2026-12-06：功能说明弹窗（与推演复盘共用同一组件）
const showHelp = ref(false)

// 四段动作的展示顺序与配色：裁决最重要（它是打破规则冲突的那一条），用琥珀强调
const FIELDS = [
  { key: 'first_move', label: '首动作（T+0）', icon: '①', cls: 'text-gray-200' },
  { key: 'verdict', label: '裁决条款', icon: '②', cls: 'text-amber-200' },
  { key: 'position_path', label: '仓位路径', icon: '③', cls: 'text-cyan-200' },
  { key: 'invalidate', label: '失效条件', icon: '④', cls: 'text-fall' },
]

const list = ref([])
const loading = ref(false)
const err = ref('')
const archiving = ref('')

const testText = ref('')
const matching = ref(false)
const matchMsg = ref('')
const matchHits = ref([])
const hitIds = computed(() => new Set(matchHits.value.map(h => h.id)))

// ★ 2026-11-28：今日重要快讯留账（缺口 = 没卡可翻的大事）
const news = ref({})
const newsList = computed(() => {
  const m = news.value.matched || []
  const u = news.value.unmatched || []
  // 缺口排前面（最该看），组内按时间倒序
  return [...u, ...m].sort((a, b) => (b.time || '').localeCompare(a.time || ''))
})

async function loadNews() {
  try {
    const { data: d } = await getProtocolNews()
    news.value = (d && d.ok) ? d : {}
  } catch {
    news.value = {}
  }
}

// ── 从缺口快讯起草协议卡（LLM 只起草，人工改完再登记）──
const drafting = ref('')          // 正在起草的 news_id
const draftForm = ref(null)       // 扁平化表单（branches 用「如果 X → 则 Y」每行一条）
const draftSource = ref('')
const draftWarns = ref([])
const savingDraft = ref(false)
const draftErr = ref('')

async function draftNews(n) {
  drafting.value = n.news_id
  draftErr.value = ''
  try {
    const { data: d } = await draftProtocolFromNews({ news_id: n.news_id })
    if (!d || !d.ok) {
      draftErr.value = (d && d.error) || '起草失败'
      return
    }
    const x = d.draft || {}
    draftForm.value = {
      name: x.name || '',
      keywords: ((x.trigger && x.trigger.keywords) || []).join('、'),
      branches: (x.branches || []).map(b => `如果 ${b.if} → 则 ${b.then}`).join('\n'),
      first_move: x.first_move || '',
      verdict: x.verdict || '',
      position_path: x.position_path || '',
      invalidate: x.invalidate || '',
      note: (x.trigger && x.trigger.note) || '',
    }
    draftSource.value = d.source || ''
    draftWarns.value = d.warnings || []
  } catch (e) {
    draftErr.value = e?.response?.data?.detail || e.message || '起草失败'
  } finally {
    drafting.value = ''
  }
}

async function confirmDraft() {
  const f = draftForm.value
  if (!f) return
  const kws = f.keywords.split(/[,，、]/).map(s => s.trim()).filter(Boolean)
  if (kws.length < 2) { draftErr.value = '关键词至少 2 个'; return }
  if (!f.first_move.trim()) { draftErr.value = '首动作必填（触发器命中了总得先做点什么）'; return }
  const branches = f.branches.split('\n').map(line => {
    const t = line.trim()
    if (!t) return null
    const m = t.split(/→|->/)
    if (m.length < 2) return null
    return {
      if: m[0].replace(/^如果\s*/, '').trim(),
      then: m.slice(1).join('→').replace(/^则\s*/, '').trim(),
    }
  }).filter(Boolean)

  savingDraft.value = true
  draftErr.value = ''
  try {
    await createActionProtocol({
      name: f.name.trim(),
      trigger: { keywords: kws, min_hits: 2, note: f.note || '' },
      branches,
      first_move: f.first_move.trim(),
      verdict: f.verdict.trim(),
      position_path: f.position_path.trim(),
      invalidate: f.invalidate.trim(),
    })
    draftForm.value = null
    draftWarns.value = []
    await reload()
  } catch (e) {
    draftErr.value = e?.response?.data?.detail || e.message || '登记失败'
  } finally {
    savingDraft.value = false
  }
}

async function loadList() {
  loading.value = true
  err.value = ''
  try {
    const { data: d } = await getActionProtocols(false)
    list.value = (d && d.data) || []
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '加载失败'
    list.value = []
  } finally {
    loading.value = false
  }
}

function reload() {
  loadList()
  loadNews()
}

async function doMatch() {
  const text = testText.value.trim()
  if (!text) return
  matching.value = true
  matchMsg.value = ''
  matchHits.value = []
  try {
    const { data: d } = await matchActionProtocol(text)
    matchHits.value = (d && d.data) || []
    matchMsg.value = matchHits.value.length
      ? `命中 ${matchHits.value.length} 张卡 —— 盘中会推企微`
      : '未命中任何协议（关键词不足或不在启用状态）'
  } catch (e) {
    matchMsg.value = e?.response?.data?.detail || e.message || '匹配失败'
  } finally {
    matching.value = false
  }
}

async function archive(p) {
  if (!confirm(`归档「${p.name}」？归档后不再参与盘中匹配。`)) return
  archiving.value = p.id
  try {
    await archiveActionProtocol(p.id)
    p.status = 'archived'
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '归档失败'
  } finally {
    archiving.value = ''
  }
}

onMounted(() => {
  loadList()
  loadNews()
})
</script>
