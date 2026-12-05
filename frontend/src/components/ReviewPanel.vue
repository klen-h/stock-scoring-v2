<template>
  <!-- ══════════════════════════════════════════════════════════════════════
       三段复盘原文面板（2026-12-06，信息架构 M1）
       【为什么抽出来】"盘前/午盘/盘后 LLM 复盘"此前只存在于 `/monitor` 的复盘 tab，
       而 `/report` 的日报/周复盘是**另一条**展示链路 ⇒ 用户想知道"当时说了什么、
       后来对没对"，要在两个页面之间来回切。
       现在同一份面板被两页复用：`/monitor`（运维视角）与 `/report`（复盘视角）。
       ⚠️ 手动重跑是**有副作用的完整一轮**（覆盖记录 / 可能新增信号 / 推企微），
          必须保留二次确认 —— 该文案来自后端 `flash/service.run_review` 的实际行为。
       ══════════════════════════════════════════════════════════════════════ -->
  <div class="space-y-3">
    <div class="bg-card border border-border rounded-lg p-3 flex items-center justify-between flex-wrap gap-2">
      <div class="flex items-center gap-3 flex-wrap">
        <label class="text-xs text-muted">📅 日期</label>
        <select v-model="selectedDate" class="bg-bg border border-border rounded px-2 py-1 text-xs">
          <option v-for="d in reviewDates" :key="d" :value="d">{{ d }}{{ weekendLabel(d) }}</option>
        </select>
        <div class="flex gap-1">
          <button v-for="p in phases" :key="p.key" @click="reviewPhase = p.key"
            :class="reviewPhase === p.key ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-2 py-1 rounded text-xs transition-colors">{{ p.label }}</button>
        </div>
      </div>
      <div class="flex items-center gap-2 flex-wrap">
        <span v-if="runMsg" class="text-[11px]"
              :class="runMsg.includes('失败') ? 'text-fall' : 'text-emerald-400'">{{ runMsg }}</span>
        <span v-if="currentReview?.time" class="text-xs text-muted">{{ fmtBjTime(currentReview.time) }}</span>
        <!-- ★ 三段复盘失败的唯一补救入口：自动触发是"窗口内跑一次"，失败/错过就只能等下一交易日 -->
        <button @click="runReview" :disabled="!!runningReview"
                class="px-2 py-1 rounded text-xs border border-border text-accent hover:border-accent/50 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                :title="`重新生成「${phases.find(p => p.key === reviewPhase)?.label || ''}」复盘。⚠️ 这是**完整一轮**：消耗 1 次 LLM、覆盖当日该阶段记录、可能新增信号、并**推送企微**（点击后有二次确认）。正常由调度器在窗口内自动跑，此按钮用于失败或错过窗口时补跑。`">
          {{ runningReview ? '重跑中…' : '重跑本阶段' }}
        </button>
      </div>
    </div>

    <div v-if="currentReview?.markdown" class="bg-card border border-border rounded-lg p-4">
      <div class="md-body overflow-y-auto" :style="{ maxHeight: bodyHeight }" v-html="renderMd(currentReview.markdown)"></div>
      <div v-if="currentReview.signals?.length" class="text-xs text-muted mt-3 pt-3 border-t border-border">
        本轮信号：{{ currentReview.signals.map(s => `${s.etfName}(${s.direction === 'long' ? '多' : '空'})`).join('、') }}
      </div>
    </div>
    <div v-else class="bg-card border border-border rounded-lg p-12 text-center text-muted">
      {{ reviewDates.length
        ? '该日期暂无' + (phases.find(p => p.key === reviewPhase)?.label || '') + '复盘记录'
        : '暂无复盘记录——盘前/午盘/盘后复盘生成后，可按日期回溯对比 LLM 输出与实际走势' }}
      <div class="text-[11px] text-muted/70 mt-2">
        若**今天**的复盘缺失或失败 ⇒ 点右上「重跑本阶段」补跑（消耗 1 次 LLM）
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { getFlashReviewHistory, runFlashReview } from '../api'
import { renderMd as renderMdRaw } from '../composables/markdown'

const props = defineProps({
  /** 正文最大高度（默认 70vh；嵌在日报页时可传 55vh 避免过长） */
  bodyHeight: { type: String, default: '70vh' },
})

const phases = [
  { key: 'premarket', label: '盘前' },
  { key: 'lunchbreak', label: '午盘' },
  { key: 'postmarket', label: '盘后' },
]

const reviewPhase = ref('premarket')
// 复盘历史（按日期回溯）：{ [phase]: [{time, markdown, signals}] }
const reviewHistory = ref({})
const reviewDates = ref([])     // 有复盘记录的日期（降序）
const selectedDate = ref('')    // 当前选中的日期
const runningReview = ref('')   // 兼作防连点锁
const runMsg = ref('')

const currentReview = computed(() => {
  if (!selectedDate.value) return null
  return (reviewHistory.value[reviewPhase.value] || [])
    .find(e => String(e.time).slice(0, 10) === selectedDate.value) || null
})

// renderMd 是"全站唯一渲染器"，此处只做空值兜底
const renderMd = (s) => renderMdRaw(s || '')

function fmtBjTime(t) {
  if (!t) return '—'
  return String(t).slice(0, 16).replace('T', ' ')
}

function weekendLabel(d) {
  if (!d) return ''
  const wd = new Date(d + 'T00:00:00Z').getUTCDay()
  return (wd === 0 || wd === 6) ? '（周末·非交易日）' : ''
}

async function loadReviewHistory() {
  const phaseKeys = ['premarket', 'lunchbreak', 'postmarket']
  const results = await Promise.all(
    phaseKeys.map(p => getFlashReviewHistory(p, 20).catch(() => ({ data: { data: [] } })))
  )
  reviewHistory.value = {}
  phaseKeys.forEach((p, i) => { reviewHistory.value[p] = results[i].data?.data || [] })
  // 日期集合（去重、降序）
  const dates = new Set()
  for (const p of phaseKeys) {
    for (const e of reviewHistory.value[p] || []) dates.add(String(e.time).slice(0, 10))
  }
  reviewDates.value = [...dates].sort().reverse()
  if (!reviewDates.value.length) { selectedDate.value = ''; return }
  selectedDate.value = reviewDates.value[0]
  // 最新日期默认选有复盘记录的阶段
  const has = p => (reviewHistory.value[p] || []).some(e => String(e.time).slice(0, 10) === selectedDate.value)
  if (!has(reviewPhase.value)) {
    const first = phaseKeys.find(has)
    if (first) reviewPhase.value = first
  }
}

async function runReview() {
  if (runningReview.value) return
  const label = phases.find(p => p.key === reviewPhase.value)?.label || reviewPhase.value
  // ⚠️ 必须有二次确认：`run_review` 的副作用远超"只重算 markdown"
  //   （覆盖当日该阶段记录 / 可能新增信号 / 推进状态机 / 推企微）
  if (!confirm(
    `重跑「${label}」复盘？\n\n` +
    `注意：这不是"只重新分析"，后端会做完整一轮——\n` +
    `· 重新调用 LLM（约十几秒 ~ 1 分钟）\n` +
    `· **覆盖**当日该阶段已保存的复盘记录\n` +
    `· 可能**新增信号**（通过风控门槛后进入「信号跟踪」，影响其绩效统计）\n` +
    `· **推送企微**（复盘正文 + 🎯 交易员报告；有入场/出场会再推一条）\n\n` +
    `继续？`)) return
  runningReview.value = reviewPhase.value
  runMsg.value = ''
  try {
    const { data } = await runFlashReview(reviewPhase.value)
    if (data && data.error) {
      runMsg.value = '重跑失败：' + data.error
    } else {
      // 与后端返回对齐：可能新增信号（写进文案，避免用户以为"只是重算"）
      runMsg.value = '重跑完成' + (data?.signals_added ? `（新增信号 ${data.signals_added} 条）` : '')
      await loadReviewHistory()   // ③ 成功后**重拉历史**，口径始终来自后端同一条链路
    }
  } catch (e) {
    runMsg.value = '重跑失败：' + (e?.response?.data?.detail || e?.message || e)
  } finally {
    runningReview.value = ''
  }
}

onMounted(loadReviewHistory)
defineExpose({ reload: loadReviewHistory })
</script>
