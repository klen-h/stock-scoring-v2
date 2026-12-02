<template>
  <!-- ★★★ 2026-12-02（用户：系统推送到企微的信息，收集起来、展开收起、轮询实时获取）：

       数据源 = **已有的 `/flash/push-log`**（`flash.signal_bus`）——
       它埋在 `flash.wechat.push_markdown_batched`（全部业务推送的**单点入口**），
       覆盖所有来源。我最初新写了一份「查 10 张表」的版本，实测只找到 13/24 条
       （漏了行业主线日报、持仓公告夜报、预期差告警）⇒ 已删，直接复用这个。 -->
  <div class="bg-card border border-border rounded-lg overflow-hidden">

    <!-- 头部：条数 + 分类分布 + 开合 -->
    <button type="button"
      class="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-white/5"
      @click="open = !open">
      <span class="text-xs font-bold text-gray-200 shrink-0">企微推送记录</span>

      <span class="px-1.5 py-0.5 rounded text-[10px] font-mono shrink-0"
        :class="n ? 'bg-accent/15 text-accent border border-accent/30'
                 : 'bg-white/5 text-muted border border-border'">
        {{ n }} 条
      </span>

      <span class="flex items-center gap-1 flex-wrap min-w-0">
        <span v-for="(cnt, cat) in byCategory" :key="cat"
          class="px-1 rounded text-[10px] bg-white/5 border border-border text-muted shrink-0">
          {{ catCn(cat) }} {{ cnt }}
        </span>
      </span>

      <span class="ml-auto flex items-center gap-2 shrink-0">
        <span v-if="refreshing" class="text-[10px] text-accent/80">刷新中…</span>
        <span v-else-if="isToday && intervalMs" class="text-[10px] text-muted/60">
          {{ Math.round(intervalMs / 1000) }}s 自动刷新
        </span>
        <span class="text-[10px] text-muted" :class="open ? 'rotate-180' : ''">▾</span>
      </span>
    </button>

    <!-- 内容 -->
    <div v-show="open" class="border-t border-border/50">
      <div v-if="loading && !n" class="px-3 py-4 text-center text-[11px] text-muted">加载中…</div>
      <div v-else-if="err" class="px-3 py-3 text-[11px] text-fall">{{ err }}</div>
      <div v-else-if="!n" class="px-3 py-4 text-center text-[11px] text-muted">
        当日还没有推送 —— 系统推送会实时出现在这里
      </div>

      <div v-else class="max-h-[360px] overflow-y-auto divide-y divide-border/30">
        <div v-for="(it, i) in shown" :key="'p' + i" class="px-3 py-1.5 hover:bg-white/5">
          <div class="flex items-baseline gap-2 text-[11px]">
            <span class="font-mono text-muted shrink-0 w-10">{{ it.time }}</span>
            <span class="px-1 rounded text-[10px] shrink-0 border" :class="catCls(it.category)">
              {{ catCn(it.category) }}
            </span>
            <span class="text-gray-200 font-medium truncate">{{ it.title }}</span>
          </div>
          <!-- 正文里的「名称(代码)」自动变成可点个股（名称→详情、代码→雪球） -->
          <div v-if="it.content" class="text-[10px] text-muted/70 mt-0.5 pl-12 leading-snug">
            <StockText :text="it.content" :max-chars="220" />
          </div>
        </div>
      </div>

      <div class="px-3 py-1.5 border-t border-border/40 text-[10px] text-muted/60 flex items-center justify-between gap-2">
        <span class="truncate">记录的是「系统判断要说这件事」，不代表企微一定送达（开关关闭时也会记录）</span>
        <button class="text-accent hover:underline shrink-0" @click="load(true)">刷新</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import StockText from '../StockText.vue'
import { getPushLog } from '../../api/modules/flash'

const props = defineProps({
  /** 统计哪一天；缺省=今天 */
  day: { type: String, default: '' },
  defaultOpen: { type: Boolean, default: true },
  /** 轮询间隔（毫秒）；0 = 不轮询。仅「当天」才轮询 */
  intervalMs: { type: Number, default: 30000 },
})

const open = ref(props.defaultOpen)
const data = reactive({ n: 0, items: [], by_category: {} })
const loading = ref(false)
const refreshing = ref(false)
const err = ref('')
let timer = null

const n = computed(() => Number(data.n) || 0)
const byCategory = computed(() => data.by_category || {})
const shown = computed(() => (data.items || []).slice(0, 120))

const isToday = computed(() => {
  const d = new Date()
  const today = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0')
    + '-' + String(d.getDate()).padStart(2, '0')
  return !props.day || props.day === today
})

// `signal_bus` 的分类：brief / alert / risk / other
const CAT_CN = { brief: '简报', alert: '告警', risk: '风险', other: '其他' }
function catCn(c) { return CAT_CN[c] || c || '其他' }
const CAT_CLS = {
  brief: 'border-accent/40 text-accent bg-accent/10',
  alert: 'border-amber-500/40 text-amber-300 bg-amber-500/10',
  risk: 'border-fall/40 text-fall bg-fall/10',
  other: 'border-border text-muted bg-white/5',
}
function catCls(c) { return CAT_CLS[c] || CAT_CLS.other }

async function load(manual = false) {
  if (manual) refreshing.value = true
  else loading.value = true
  err.value = ''
  try {
    const { data: d } = await getPushLog(props.day || undefined, 120)
    const st = d?.stats || {}
    data.n = st.total || 0
    data.by_category = st.by_category || {}
    data.items = (d?.items || []).map(x => ({
      time: String(x.ts || '').slice(11, 16),
      title: x.title || '',
      content: x.content || '',
      category: x.category || 'other',
    }))
  } catch (e) {
    err.value = '请求失败：' + (e?.message || '未知错误')
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

function startTimer() {
  stopTimer()
  if (!props.intervalMs || !isToday.value) return
  timer = setInterval(() => { load(true) }, props.intervalMs)
}
function stopTimer() { if (timer) { clearInterval(timer); timer = null } }

watch(() => props.day, () => { load(); startTimer() })

onMounted(() => { load(); startTimer() })
onBeforeUnmount(stopTimer)
</script>
