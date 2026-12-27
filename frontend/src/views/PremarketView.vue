<template>
  <div class="max-w-[1200px] mx-auto p-4 space-y-3">
    <!-- 头部 -->
    <div class="flex items-center justify-between flex-wrap gap-2">
      <div class="flex items-baseline gap-3 flex-wrap">
        <h1 class="text-lg font-bold text-gray-100">盘前市场研判</h1>
        <span v-if="brief.trade_day" class="text-xs text-muted">
          {{ brief.trade_day }} · 生成于 {{ brief.generated_at_hhmm || '—' }}
        </span>
      </div>
      <div class="flex items-center gap-2">
        <span class="text-[10px] text-muted/70">检索 + 推演，不是盯盘</span>
        <button @click="load(true)" :disabled="loading"
          class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 disabled:opacity-50">
          {{ loading ? '推演中…' : '重新推演' }}
        </button>
      </div>
    </div>

    <!-- ★ 2026-12-27：逐日留档（scheduler 每交易日 08:55-09:30 自动写）——历史倾向一眼回看 -->
    <div v-if="history.length"
      class="bg-card border border-border rounded-lg px-3 py-2 flex items-center gap-2 flex-wrap text-[11px]">
      <span class="text-muted shrink-0">近 {{ history.length }} 日倾向（自动留档）</span>
      <span v-for="h in history" :key="h.date"
        class="px-1.5 py-0.5 rounded border whitespace-nowrap"
        :class="String(h.bias || '').includes('多') ? 'border-rise/30 bg-rise/10 text-rise'
          : String(h.bias || '').includes('空') ? 'border-fall/30 bg-fall/10 text-fall'
          : 'border-border bg-white/5 text-muted'"
        :title="`${h.date} 置信度 ${h.confidence} 规则分 ${h.score}${h.validation_action ? ' · 检验:' + h.validation_action : ''}`">
        {{ String(h.date).slice(5) }} {{ h.bias }}
      </span>
    </div>

    <div v-if="err" class="bg-card border border-fall/40 rounded-lg p-3 text-xs text-fall">
      {{ err }}
    </div>

    <div v-else-if="!brief.sections" class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      {{ loading ? '正在汇集宏观、外盘、主线与回测证据…（首次约 30 秒）' : '暂无数据' }}
    </div>

    <template v-else>
      <!-- 推演结论 -->
      <div class="bg-card border rounded-lg p-4"
        :class="biasCls.border">
        <div class="flex items-center gap-4 flex-wrap">
          <div class="flex items-baseline gap-2">
            <span class="text-3xl font-bold" :class="biasCls.text">{{ v.bias }}</span>
            <span class="text-xs text-muted">置信度 {{ v.confidence }}</span>
            <!-- ★ 2026-12-27：premarket_validate 的预登记判定（此前 action 从未被展示/消费） -->
            <span v-if="v.validation?.action"
              class="px-1.5 py-0.5 rounded text-[10px] border font-semibold"
              :class="valCls(v.validation.action)"
              :title="`历史检验：当日 IC ${v.validation.ic ?? '—'} · 胜率差 ${v.validation.win_diff_pt ?? '—'}pt · 次日 IC ${v.validation.next_day_ic ?? '—'}（n=${v.validation.n_days ?? '—'}）`">
              检验判定：{{ valLabel(v.validation.action) }}
            </span>
          </div>
          <div class="flex items-baseline gap-1">
            <span class="text-[10px] text-muted">规则分</span>
            <span class="text-xl font-mono font-bold"
              :class="(v.score || 0) > 0 ? 'text-rise' : ((v.score || 0) < 0 ? 'text-fall' : 'text-muted')">
              {{ fmtScore(v.score) }}
            </span>
          </div>
          <!-- ★★ 2026-12-02 检验后必须显式说明适用范围：
               对次日 IC 仅 0.007 ⇒ 「偏多」只代表开盘缺口，不代表能做多 -->
          <div class="text-[10px] leading-snug space-y-0.5">
            <div v-if="v.target" class="text-gray-200 font-semibold">{{ v.target }}</div>
            <div v-if="v.target_caution" class="text-amber-400/85">{{ v.target_caution }}</div>
            <div v-if="v.score_note" class="text-muted/70">{{ v.score_note }}</div>
          </div>
        </div>

        <!-- 因子明细（可逐条核对，不是黑箱） -->
        <div v-if="(v.terms || []).length" class="mt-3 flex flex-wrap gap-1.5">
          <span v-for="(t, i) in v.terms" :key="'t' + i"
            class="px-1.5 py-0.5 rounded border text-[10px]"
            :class="t.weight > 0 ? 'border-rise/30 bg-rise/10 text-rise'
              : (t.weight < 0 ? 'border-fall/30 bg-fall/10 text-fall'
                              : 'border-border bg-white/5 text-muted')"
            :title="t.why">
            {{ t.factor }} {{ fmtSigned(t.value) }}
            <span class="opacity-60">×{{ Math.abs(t.weight) }}</span>
          </span>
        </div>
      </div>

      <!-- 四层事实 -->
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
        <div v-for="s in (brief.sections || [])" :key="s.key"
          class="bg-card border border-border rounded-lg p-3">
          <div class="flex items-center justify-between mb-2">
            <span class="text-sm font-bold text-gray-100">{{ s.title }}</span>
            <span v-if="s.base_time" class="text-[10px] text-muted">基准 {{ s.base_time }}</span>
          </div>

          <div v-if="!(s.items || []).length" class="text-[11px] text-muted">未取到数据</div>

          <div v-else class="space-y-1.5">
            <div v-for="(it, i) in s.items" :key="'i' + i"
              class="text-[11px] leading-snug cursor-help"
              :title="(it.source || '') + ' · ' + (it.asof || '')">
              <div class="flex items-baseline gap-1.5 flex-wrap">
                <span class="text-muted shrink-0">{{ it.label }}</span>
                <span class="text-gray-200 font-mono break-all">{{ it.value }}</span>
              </div>
              <div v-if="it.read" class="text-[10px] text-muted/75 pl-0.5">{{ it.read }}</div>
            </div>
          </div>

          <div v-if="s.note" class="mt-2 pt-1.5 border-t border-border/40 text-[10px] text-muted/70">
            {{ s.note }}
          </div>
          <div v-if="s.caveat" class="mt-2 pt-1.5 border-t border-border/40 text-[10px] text-amber-400/70">
            ⚠ {{ s.caveat }}
          </div>
        </div>
      </div>

      <!-- 可执行 / 失效条件 / 未支撑 -->
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div class="bg-card border border-rise/25 rounded-lg p-3">
          <div class="text-xs font-bold text-rise mb-1.5">可执行</div>
          <ul class="space-y-1">
            <li v-for="(a, i) in (v.actions || [])" :key="'a' + i"
              class="text-[11px] text-gray-300 leading-snug">· {{ a }}</li>
          </ul>
        </div>
        <div class="bg-card border border-amber-500/25 rounded-lg p-3">
          <div class="text-xs font-bold text-amber-300 mb-1.5">失效条件（可证伪）</div>
          <ul class="space-y-1">
            <li v-for="(a, i) in (v.invalidators || [])" :key="'v' + i"
              class="text-[11px] text-gray-300 leading-snug">· {{ a }}</li>
          </ul>
        </div>
        <div class="bg-card border border-border rounded-lg p-3">
          <div class="text-xs font-bold text-muted mb-1.5">没有数据支撑的部分</div>
          <ul class="space-y-1">
            <li v-for="(a, i) in (v.unsupported || [])" :key="'u' + i"
              class="text-[11px] text-muted leading-snug">· {{ a }}</li>
          </ul>
        </div>
      </div>

      <div class="text-[10px] text-muted/60 text-center pt-1">
        {{ brief.disclaimer }}
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getPremarketBrief, getPremarketBriefHistory } from '../api/modules/system'

const brief = ref({})
const loading = ref(false)
const err = ref('')
// ★ 2026-12-27：逐日留档（scheduler 自动写入，读最近 14 天）
const history = ref([])
async function loadHistory() {
  try {
    const { data } = await getPremarketBriefHistory(14)
    history.value = data?.rows || []
  } catch { history.value = [] }
}

const v = computed(() => brief.value.verdict || {})

const biasCls = computed(() => {
  const b = String(v.value.bias || '')
  if (b.includes('多')) return { text: 'text-rise', border: 'border-rise/40' }
  if (b.includes('空')) return { text: 'text-fall', border: 'border-fall/40' }
  return { text: 'text-gray-200', border: 'border-border' }
})

// ★ 2026-12-27：检验判定（premarket_validate.action）徽标——keep/downgrade/remove
const VAL_CN = { keep: '保留', downgrade: '降级为参考', remove: '应移除' }
function valLabel(a) { return VAL_CN[a] || a || '—' }
function valCls(a) {
  if (a === 'keep') return 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400'
  if (a === 'downgrade') return 'border-amber-500/30 bg-amber-500/10 text-amber-400'
  return 'border-red-500/30 bg-red-500/10 text-red-400'
}

function fmtScore(x) {
  const n = Number(x)
  if (!Number.isFinite(n)) return '—'
  return (n > 0 ? '+' : '') + n.toFixed(1)
}
function fmtSigned(x) {
  const n = Number(x)
  if (!Number.isFinite(n)) return '—'
  return (n > 0 ? '+' : '') + n.toFixed(2)
}

async function load(refresh = false) {
  loading.value = true
  err.value = ''
  try {
    const { data } = await getPremarketBrief(refresh)
    if (data?.error) {
      err.value = '推演失败：' + data.error
    } else {
      brief.value = data || {}
    }
  } catch (e) {
    err.value = '请求失败：' + (e?.message || '未知错误')
  } finally {
    loading.value = false
  }
}

onMounted(() => { load(false); loadHistory() })
</script>
