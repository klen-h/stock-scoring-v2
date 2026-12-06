<template>
  <!-- ══════════════════════════════════════════════════════════════════════
       统一成交事件流（2026-12-06，信息架构 H1）
       【为什么抽出来】`/trade-plans` 与 `/trade-overview` 此前各写一份同样的
       时间线渲染 + 各写一份 kind 配色（dotClass / tagClass）⇒ 两份必然漂移。
       现在只有这一份：`mode` 决定信息密度，`order` 决定方向。
       ⚠️ 日期列宽 96px + gap 12px + 轴列中心 10px = 竖轴 left:118px，
          改任何一档宽度都要同步改这个数（否则圆点偏离竖轴）。
       ══════════════════════════════════════════════════════════════════════ -->
  <!-- ★★★ 2026-12-06（总览页需求）：**按个股分组** —— 一只票一行，行内串起它的事件链。
       与 compact（一条事件一行）的区别：compact 回答"发生了什么"，grouped 回答"哪只票赚/亏了"。 -->
  <div v-if="grouped">
    <div v-if="!groups.length" class="text-center text-xs text-muted py-8">{{ emptyText }}</div>
    <div v-else class="divide-y divide-border/30">
      <div v-for="g in groups" :key="g.code" class="py-2 flex items-start gap-3 flex-wrap">
        <!-- 左：标的（固定宽度，一行一只） -->
        <div class="w-32 shrink-0 text-[11px] leading-5">
          <StockName :code="g.code" :name="g.name" />
          <div class="text-[10px] text-muted">{{ g.events.length }} 笔</div>
        </div>
        <!-- 中：该股的事件链（时间 → 标签 → 价格） -->
        <div class="flex-1 min-w-0 flex items-center gap-1 flex-wrap text-[11px] leading-5">
          <template v-for="(e, i) in g.events" :key="e.__k">
            <span v-if="i > 0" class="text-muted/40 shrink-0">→</span>
            <span class="inline-flex items-center gap-1 shrink-0">
              <span class="font-mono text-muted/70">{{ String(e.ts).slice(11, 16) }}</span>
              <span class="px-1 rounded text-[10px]" :class="tagClass(e.kind)">{{ e.label }}</span>
              <span class="font-mono text-gray-300">{{ e.price }}</span>
            </span>
          </template>
        </div>
        <!-- 右：该股合计盈亏（"做对了没有"的直接答案） -->
        <div class="shrink-0 text-right font-mono text-[11px]"
             :class="g.pnl > 0 ? 'text-rise' : g.pnl < 0 ? 'text-fall' : 'text-muted'">
          {{ g.pnl > 0 ? '+' : '' }}{{ g.pnl.toFixed(2) }}
        </div>
      </div>
    </div>
  </div>

  <div v-else-if="!rows.length" class="text-center text-xs text-muted py-8">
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
const grouped = computed(() => props.mode === 'grouped')

/**
 * ★ 2026-12-06：按个股分组（总览页「做对了没有」专用）
 * ① 只取**最近交易日**（区块标题就这么写的；传进来的 events 可能跨天）
 * ② 每只票按时间升序串成链
 * ③ 合计盈亏 = 该股所有平仓 pnl 之和（建仓/开仓 pnl 为 null，自动跳过）
 * ④ 亏得最多的排最前 —— "做对了没有"先看问题票
 */
const groups = computed(() => {
  const all = props.events || []
  if (!all.length) return []
  let day = ''
  for (const e of all) {
    const d = String(e.ts || '').slice(0, 10)
    if (d > day) day = d
  }
  const byCode = new Map()
  for (const e of all) {
    if (String(e.ts || '').slice(0, 10) !== day) continue
    const code = String(e.code || '')
    if (!code) continue
    if (!byCode.has(code)) {
      byCode.set(code, { code, name: e.name || '', events: [], pnl: 0 })
    }
    const g = byCode.get(code)
    g.events.push({ ...e, __k: `${e.ts}-${e.kind}-${g.events.length}` })
    if (e.pnl != null && Number.isFinite(Number(e.pnl))) g.pnl += Number(e.pnl)
  }
  const list = [...byCode.values()]
  for (const g of list) {
    g.events.sort((a, b) => String(a.ts).localeCompare(String(b.ts)))
    g.pnl = Math.round(g.pnl * 100) / 100
  }
  list.sort((a, b) => a.pnl - b.pnl || a.code.localeCompare(b.code))
  return props.limit > 0 ? list.slice(0, props.limit) : list
})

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
