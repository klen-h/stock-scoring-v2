<template>
  <!-- ══════════════════════════════════════════════════════════════════════
       统一成交事件流（2026-12-06，信息架构 H1）
       【为什么抽出来】`/trade-plans` 与 `/trade-overview` 此前各写一份同样的
       时间线渲染 + 各写一份 kind 配色（dotClass / tagClass）⇒ 两份必然漂移。
       现在只有这一份：`mode` 决定信息密度，`order` 决定方向。
       ⚠️ 日期列宽 96px + gap 12px + 轴列中心 10px = 竖轴 left:118px，
          改任何一档宽度都要同步改这个数（否则圆点偏离竖轴）。
       ══════════════════════════════════════════════════════════════════════ -->
  <div v-if="!rows.length" class="text-center text-xs text-muted py-8">
    {{ emptyText }}
  </div>
  <div v-else class="relative">
    <div class="absolute top-0 bottom-0 w-px bg-border/70" style="left: 118px"></div>

    <div v-for="(e, i) in rows" :key="e.__k"
         class="flex items-start gap-3"
         :class="[compact ? 'py-1 border-b border-border/30 last:border-0' : 'py-2',
                  (!compact && i > 0 && isDayStart(i)) ? 'border-t border-border/40 mt-1 pt-2' : '']">
      <!-- 时间列：日期 + 时分（跨多天必须带日期，否则分不清哪天） -->
      <span class="shrink-0 text-right font-mono tabular-nums"
            :class="[compact ? 'w-20 text-[11px] text-muted' : 'w-24 text-[12px] leading-6',
                     (!compact && isDayStart(i)) ? 'text-gray-200 font-semibold' : 'text-muted']">
        {{ String(e.ts).slice(5, 16) }}
      </span>

      <!-- 轴列：圆点居中于竖轴（紧凑模式用小圆点） -->
      <span v-if="!compact" class="w-5 shrink-0 flex justify-center">
        <span class="mt-[7px] w-2.5 h-2.5 rounded-full ring-2 ring-bg shrink-0"
              :class="dotClass(e.kind)"></span>
      </span>

      <!-- 完整模式：标签 + 标的 + 价格 + 股数 + 金额 + 盈亏 + 原因 -->
      <div v-if="!compact"
           class="flex-1 min-w-0 flex items-center flex-wrap gap-x-2 gap-y-1 text-[12px] leading-6">
        <span class="px-1.5 py-0.5 rounded text-[11px] shrink-0 font-medium" :class="tagClass(e.kind)">{{ e.label }}</span>
        <StockName :code="e.code" :name="e.name" />
        <span class="font-mono text-gray-200">{{ e.price }}</span>
        <span class="text-muted">×{{ e.shares }}</span>
        <span v-if="e.amount" class="text-muted opacity-70">≈{{ e.amount }}</span>
        <span v-if="e.pnl != null" class="font-mono font-semibold"
              :class="Number(e.pnl) >= 0 ? 'text-rise' : 'text-fall'">
          {{ Number(e.pnl) >= 0 ? '+' : '' }}{{ e.pnl }}
          <span class="text-[11px] opacity-70">({{ e.pnl_pct }}%)</span>
        </span>
        <span class="text-[11px] text-muted opacity-70">{{ e.reason }}</span>
      </div>

      <!-- 紧凑模式：标签 + 标的 + 价格 + 盈亏（单行，用于总览页摘要） -->
      <div v-else class="flex-1 min-w-0 flex items-center gap-3 text-[11px]">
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
</template>

<script setup>
import { computed } from 'vue'
import StockName from '../StockName.vue'

const props = defineProps({
  events: { type: Array, default: () => [] },
  // full = 计划页完整流水；compact = 总览页摘要（单行、无竖轴圆点）
  mode: { type: String, default: 'full' },
  // asc | desc（**前端反转，不重新请求**）
  order: { type: String, default: 'asc' },
  // 仅展示前 N 条（0/不传 = 全部）
  limit: { type: Number, default: 0 },
  emptyText: { type: String, default: '该筛选条件下没有成交记录（试试放宽日期范围）' },
})

const compact = computed(() => props.mode === 'compact')

// ★ 展示顺序：后端固定升序返回，降序时前端 reverse（浅拷贝，不改原数组）
const rows = computed(() => {
  const arr = props.order === 'desc'
    ? (props.events || []).slice().reverse()
    : (props.events || [])
  const limited = props.limit > 0 ? arr.slice(0, props.limit) : arr
  // 加上稳定 key（同日多笔 + 反向时 index 不稳）
  return limited.map((e, i) => ({ ...e, __k: `${e.ts}-${e.code}-${e.kind}-${i}` }))
})

// 是否"某一天的第一条"（决定日期加粗 + 上方分隔线）
function isDayStart(i) {
  const arr = rows.value
  if (!arr.length || i < 0 || i >= arr.length) return false
  if (i === 0) return true
  const cur = String(arr[i].ts || '').slice(0, 10)
  const prev = String(arr[i - 1].ts || '').slice(0, 10)
  return cur !== prev
}

function dotClass(kind) {
  const m = {
    sim_open: 'bg-sky-400',
    sim_close: 'bg-sky-600',
    t_open: 'bg-amber-400',
    t_close: 'bg-emerald-400',
  }
  return m[kind] || 'bg-gray-500'
}

function tagClass(kind) {
  const m = {
    sim_open: 'bg-sky-500/15 text-sky-300',
    sim_close: 'bg-sky-600/20 text-sky-200',
    t_open: 'bg-amber-500/15 text-amber-300',
    t_close: 'bg-emerald-500/15 text-emerald-300',
  }
  return m[kind] || 'bg-white/5 text-muted'
}
</script>
