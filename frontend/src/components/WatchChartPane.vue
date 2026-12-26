<script setup>
/**
 * 盯盘卡的「分时图 + 五档盘口」公共面板（2026-12-13，用户选 B：共享交互外壳）。
 *
 * 【为什么抽这个】个股盯盘卡与候选池卡原先各写各的：个股卡有盘口 + 分时错峰，
 * 候选卡只有裸分时且 delay=0。抽出来后两边视觉与交互一致，候选卡也自动拿到盘口。
 * 【不抽的部分】头部字段语义不同（持仓卡有拖拽/AI/T/移除，候选卡有入选理由/移入手动），
 * 保持各自定义 —— 这是 B 方案与"完全复制"的分界。
 *
 * ⚠️ 纯展示组件：不发请求（MinuteChart 自己管分时）；价格快照由父级轮询后传入。
 */
import MinuteChart from './MinuteChart.vue'

const props = defineProps({
  code: { type: [String, Number], required: true },
  resistance: { type: Number, default: null },
  support: { type: Number, default: null },
  tPlan: { type: Object, default: null },
  // ★★ 2026-12-26：该股已发生的买卖/做T点位（t_trade_exec.timeline），分时图叠加实点标识
  tradePoints: { type: Array, default: () => [] },
  snap: { type: Object, default: null },
  intervalMs: { type: Number, default: 60000 },
  delayMs: { type: Number, default: 0 },
  regime: { type: String, default: '' },
})
const emit = defineEmits(['qt'])

function fmtP(v) {
  const n = Number(v)
  return Number.isFinite(n) ? n.toFixed(2) : '—'
}
function fmtVol(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  const a = Math.abs(n)
  if (a >= 1e8) return (n / 1e8).toFixed(2) + '亿'
  if (a >= 1e4) return (n / 1e4).toFixed(0) + '万'
  return n.toFixed(0)
}
function asksDesc() {
  const a = (props.snap && props.snap.asks) || []
  return a.slice().reverse()          // 卖5 在上、卖1 在下
}
function maxVol() {
  const all = [...((props.snap && props.snap.asks) || []),
                ...((props.snap && props.snap.bids) || [])].map(x => Number(x[1]) || 0)
  return Math.max(1, ...all)
}
function barW(v, max) {
  const n = Number(v) || 0
  return Math.max(2, Math.min(100, (n / (max || 1)) * 100)) + '%'
}
/** 盘口点位贴关键位标识（±0.2%）；优先级 T阻力 > T支撑 > 阻力 > 支撑。 */
function levelTag(price) {
  const p = Number(price)
  if (!Number.isFinite(p) || p <= 0) return null
  const tol = 0.002
  const cand = [
    { tag: 'T阻', v: Number(props.tPlan && props.tPlan.resistance), cls: 'bg-rise/10 text-rise border-rise/40' },
    { tag: 'T撑', v: Number(props.tPlan && props.tPlan.support), cls: 'bg-fall/10 text-fall border-fall/40' },
    { tag: '阻力', v: Number(props.resistance), cls: 'bg-rise/10 text-rise border-rise/30' },
    { tag: '支撑', v: Number(props.support), cls: 'bg-fall/10 text-fall border-fall/30' },
  ]
  for (const c of cand) {
    if (Number.isFinite(c.v) && p <= c.v * (1 + tol) && p >= c.v * (1 - tol)) return c
  }
  return null
}
</script>

<template>
  <!-- 分时图（含 MACD 副图）+ 五档盘口移到图右侧：卖5..卖1 / 买1..买5 一条竖列 -->
  <div class="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_192px] gap-x-3 gap-y-2 items-start border-t border-border/30 mt-2">
    <div class="min-w-0">
      <MinuteChart :code="code"
        :resistance="resistance" :support="support"
        :t-plan="tPlan" :trade-points="tradePoints" :interval-ms="intervalMs"
        :delay-ms="delayMs" :regime="regime"
        @qt="v => emit('qt', v)" />
    </div>
    <div v-if="snap && (snap.asks || []).length" class="min-w-0 space-y-0.5">
      <div class="text-[10px] text-muted">卖盘 · 压单阈值 {{ fmtVol(snap.wall_thr) }} 手</div>
      <div v-for="(a, i) in asksDesc()" :key="'a' + i" class="flex items-center gap-2 text-[10px]">
        <span class="w-6 text-muted shrink-0">卖{{ 5 - i }}</span>
        <span class="w-16 text-right font-mono text-fall shrink-0">
          <span v-if="levelTag(a[0])" class="shrink-0 px-0.5 rounded text-[9px] border"
            :class="levelTag(a[0]).cls">{{ levelTag(a[0]).tag }}</span>
          {{ fmtP(a[0]) }}
        </span>
        <div class="flex-1 h-1.5 bg-bg/60 rounded overflow-hidden">
          <div class="h-full bg-fall/40 rounded-r" :style="{ width: barW(a[1], maxVol()) }"></div>
        </div>
        <span class="w-[4.5rem] text-right font-mono shrink-0"
          :class="a[1] >= (snap.wall_thr || 1e18) ? 'text-fall font-bold' : 'text-muted'">
          {{ fmtVol(a[1]) }}
        </span>
      </div>
      <div class="text-[10px] text-muted pt-1">买盘</div>
      <div v-for="(b, i) in (snap.bids || [])" :key="'b' + i" class="flex items-center gap-2 text-[10px]">
        <span class="w-6 text-muted shrink-0">买{{ i + 1 }}</span>
        <span class="w-16 text-right font-mono text-rise shrink-0">
          <span v-if="levelTag(b[0])" class="shrink-0 px-0.5 rounded text-[9px] border"
            :class="levelTag(b[0]).cls">{{ levelTag(b[0]).tag }}</span>
          {{ fmtP(b[0]) }}
        </span>
        <div class="flex-1 h-1.5 bg-bg/60 rounded overflow-hidden">
          <div class="h-full bg-rise/40 rounded-r" :style="{ width: barW(b[1], maxVol()) }"></div>
        </div>
        <span class="w-[4.5rem] text-right font-mono shrink-0"
          :class="b[1] >= (snap.wall_thr || 1e18) ? 'text-rise font-bold' : 'text-muted'">
          {{ fmtVol(b[1]) }}
        </span>
      </div>
    </div>
  </div>
</template>
