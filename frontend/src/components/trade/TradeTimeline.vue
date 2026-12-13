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
    <div v-else>
      <!-- ★ 2026-12-06（可视化）：顶部汇总条 —— 一眼看清"今天整体做对了没有" -->
      <div class="flex items-center gap-4 flex-wrap mb-3 pb-2 border-b border-border/40 text-[11px]">
        <span class="text-muted">共 <b class="text-gray-200">{{ groups.length }}</b> 只</span>
        <span class="text-rise">盈利 <b>{{ summary.win }}</b></span>
        <span class="text-fall">亏损 <b>{{ summary.lose }}</b></span>
        <!-- ★ 2026-12-13：持平/未平 单独列出 —— 否则 7 只里 2 只凭空消失 -->
        <span v-if="summary.flat" class="text-muted"
              title="持平=盈亏为 0；也包含「只建仓未清仓」的票（浮盈浮亏尚未实现，事件里没有平仓 pnl）">
          持平/未平 <b class="text-gray-300">{{ summary.flat }}</b></span>
        <!-- ★ 2026-12-13：**胜率按已平仓算** —— 未平仓挂分母会把胜率稀释 -->
        <span v-if="summary.closedCount" class="text-muted"
              title="已平仓胜率 = 盈利 ÷ (盈利+亏损)，不含持平/未平仓的票">
          胜率 <b class="text-gray-200">{{ summary.winRate }}%</b>
          <span class="text-muted/60">({{ summary.win }}/{{ summary.closedCount }})</span>
        </span>
        <span class="ml-auto font-mono"
              :class="summary.pnl > 0 ? 'text-rise' : summary.pnl < 0 ? 'text-fall' : 'text-muted'">
          合计 {{ summary.pnl > 0 ? '+' : '' }}{{ summary.pnl.toFixed(2) }}
        </span>
        <!-- 盈亏分布条：红=盈利、绿=亏损、灰=持平/未平（A股口径），宽度按**真实只数占比**
             ★ 2026-12-13 修复：第 2 段原为 `100 - winPct` ⇒ 把持平票算进亏损。 -->
        <div class="w-full h-1.5 rounded-full overflow-hidden flex bg-bg/60"
             :title="`盈利 ${summary.win} · 亏损 ${summary.lose} · 持平/未平 ${summary.flat}（共 ${groups.length} 只）`">
          <div class="h-full bg-rise/70" :style="{ width: summary.winPct + '%' }"></div>
          <div class="h-full bg-fall/70" :style="{ width: summary.losePct + '%' }"></div>
          <div class="h-full bg-white/20" :style="{ width: summary.flatPct + '%' }"></div>
        </div>
        <!-- ★ 2026-12-06：事件色值图例（grid 顶部常驻）—— 与 SVG 圆点/标签共用同一配色源 -->
        <div class="w-full grid grid-cols-2 sm:grid-cols-4 gap-1.5 pt-1">
          <div v-for="l in LEGEND" :key="l.kind"
               class="flex items-center gap-1.5 px-2 py-1 rounded bg-bg/40 border border-border/40">
            <span class="w-2 h-2 rounded-full shrink-0" :style="{ background: l.color }"></span>
            <span class="text-[10px] text-gray-300">{{ l.label }}</span>
            <span class="text-[9px] text-muted/60 ml-auto font-mono">{{ l.kind }}</span>
          </div>
        </div>
      </div>

      <div class="divide-y divide-border/30">
        <div v-for="g in visualGroups" :key="g.code" class="py-2 flex items-center gap-3 flex-wrap">
          <!-- 左：标的（固定宽度，一行一只） -->
          <div class="w-28 shrink-0 text-[11px] leading-4">
            <StockName :code="g.code" :name="g.name" />
            <div class="text-[10px] text-muted">{{ g.events.length }} 笔 · {{ g.t0 }}~{{ g.t1 }}</div>
          </div>

          <!-- 中：价格轨迹迷你图（SVG 折线 + 买卖点） -->
          <div class="shrink-0">
            <svg :width="CHART_W" :height="CHART_H" class="block">
              <!-- 基线：建仓价（第一笔） -->
              <line x1="0" :y1="g.baseY" :x2="CHART_W" :y2="g.baseY"
                    stroke="#6b7280" stroke-width="1" stroke-dasharray="3 3" opacity="0.5" />
              <!-- 价格折线 -->
              <polyline :points="g.points" fill="none" stroke="#9ca3af" stroke-width="1.5"
                        stroke-linejoin="round" stroke-linecap="round" />
              <!-- 事件点：买卖用不同颜色，hover 出详情 -->
              <circle v-for="d in g.dots" :key="d.k" :cx="d.x" :cy="d.y" r="4"
                      :fill="d.color" stroke="#0d1117" stroke-width="1.5">
                <title>{{ d.tip }}</title>
              </circle>
            </svg>
            <div class="text-[9px] text-muted font-mono text-center">
              {{ fmtPrice(g.lo) }} ~ {{ fmtPrice(g.hi) }}
            </div>
          </div>

          <!-- 右：盈亏条 + 数字（"做对了没有"的直接答案） -->
          <div class="flex-1 min-w-[120px] flex items-center gap-2">
            <div class="flex-1 h-2 rounded-full bg-bg/60 overflow-hidden">
              <div class="h-full rounded-full" :class="g.pnl > 0 ? 'bg-rise/70' : 'bg-fall/70'"
                   :style="{ width: g.barPct + '%' }"></div>
            </div>
            <span class="shrink-0 text-right font-mono text-[11px] w-20"
                  :class="g.pnl > 0 ? 'text-rise' : g.pnl < 0 ? 'text-fall' : 'text-muted'">
              {{ g.pnl > 0 ? '+' : '' }}{{ g.pnl.toFixed(2) }}
            </span>
          </div>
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

// ═══════════ 可视化（grouped 模式专用）═══════════
// SVG 尺寸固定，避免 responsive 拉伸导致圆点变形；每行一只票，一张迷你价格轨迹图
const CHART_W = 220
const CHART_H = 36

function fmtPrice(v) {
  return v == null ? '—' : Number(v).toFixed(2)
}

/**
 * ★★★ 2026-12-06（用户："建 T开 T平 清等等固定一个色值"）——
 * **唯一配色源**：SVG 圆点 / 全模式圆点 / 标签 / 顶部图例 全部读这一份，
 * 每种事件固定一个色值，不再三处各写一份（避免漂移）。
 * ⚠️ Tailwind 只扫静态字面量 ⇒ cls/tag 必须写完整类名，不可拼接。
 */
const EVENT_STYLE = {
  sim_open:  { label: '建仓', color: '#38bdf8', dot: 'bg-sky-400',    tag: 'bg-sky-500/15 text-sky-300' },
  sim_close: { label: '清仓', color: '#0284c7', dot: 'bg-sky-600',    tag: 'bg-sky-600/20 text-sky-200' },
  t_open:    { label: 'T开',  color: '#fbbf24', dot: 'bg-amber-400',  tag: 'bg-amber-500/15 text-amber-300' },
  t_close:   { label: 'T平',  color: '#34d399', dot: 'bg-emerald-400', tag: 'bg-emerald-500/15 text-emerald-300' },
}
const LEGEND = Object.entries(EVENT_STYLE).map(([kind, s]) => ({ kind, ...s }))

/** SVG 点色（统一从 EVENT_STYLE 取） */
function pointColor(kind) { return EVENT_STYLE[kind]?.color || '#6b7280' }

/** 整体汇总（顶部条）
 *
 * ★★ 2026-12-13（用户："共 7 只 盈利 4 亏损 1，但页面呈现错误"）：
 *   原实现只算 win / lose，进度条第 2 段宽度写的是 `100 - winPct`
 *   ⇒ **把"持平/未平"的票一律当成亏损画进去**。
 *   实测 2026-12-11：7 只里 4 盈 1 亏 2 平 ⇒ 亏损条被画成 43%（3 只），
 *   比真实亏损（1 只 = 14.3%）大 3 倍。
 *   ⇒ 补 `flat` 并单独一段（灰），三段之和 = 100%。
 *   ⚠️ "持平"含两种情况：① 真的打平（pnl=0）；② **只建仓未清仓**（事件里无
 *      平仓 pnl ⇒ 累加仍是 0）。后者是**浮盈浮亏未实现**，不等于打平 ——
 *      所以文案用「持平/未平」而不是「持平」，不假装知道是哪一种。
 */
const summary = computed(() => {
  const gs = groups.value
  const win = gs.filter(g => g.pnl > 0).length
  const lose = gs.filter(g => g.pnl < 0).length
  const flat = gs.length - win - lose
  const pnl = gs.reduce((s, g) => s + g.pnl, 0)
  // 百分比保留 1 位（3 只以上四舍五入到整数会差 1~2 个百分点，看起来像 bug）
  const pct = (n) => (gs.length ? Math.round(n / gs.length * 1000) / 10 : 0)
  const closed = win + lose          // 已平仓 = 有明确盈亏的
  return {
    win, lose, flat,
    pnl: Math.round(pnl * 100) / 100,
    winPct: pct(win),
    losePct: pct(lose),
    flatPct: pct(flat),
    // ★ 2026-12-13（用户："胜率变高了"）：**胜率只该按已平仓算** ——
    //   把未平仓票放进分母会把胜率稀释（实测 12-11：4 盈 1 亏 2 未平，
    //   按 7 只算 57%，按已平仓算 80%，差 23pp）。这里显式给出后者。
    closedCount: closed,
    winRate: closed ? Math.round(win / closed * 1000) / 10 : 0,
  }
})

/**
 * 把每只票的事件序列转成 SVG 坐标：
 *   x = 事件序号（等距；只有 2-4 笔，等距比按真实时间比例更清晰）
 *   y = 价格在 [lo, hi] 区间内的相对高度（含 20% 上下留白）
 *   基线 = 第一笔（建仓/T开）价格 —— 一眼看"后来涨了还是跌了"
 */
const visualGroups = computed(() => {
  const maxAbs = Math.max(1, ...groups.value.map(g => Math.abs(g.pnl)))
  return groups.value.map(g => {
    const ps = g.events.map(e => Number(e.price) || 0).filter(x => x > 0)
    const lo = ps.length ? Math.min(...ps) : 0
    const hi = ps.length ? Math.max(...ps) : 1
    const span = (hi - lo) || 1
    const pad = span * 0.25
    const yOf = (p) => 4 + (1 - (p - (lo - pad)) / (span + 2 * pad)) * (CHART_H - 8)
    const n = g.events.length
    const points = []
    const dots = []
    g.events.forEach((e, i) => {
      const x = 6 + (n === 1 ? 0.5 : i / (n - 1)) * (CHART_W - 12)
      const p = Number(e.price) || 0
      const y = p > 0 ? yOf(p) : CHART_H / 2
      points.push(`${x.toFixed(1)},${y.toFixed(1)}`)
      dots.push({
        k: e.__k, x, y, color: pointColor(e.kind),
        tip: `${String(e.ts).slice(11, 16)} ${e.label} ${e.price}${e.pnl != null ? ` (${e.pnl})` : ''}`,
      })
    })
    return {
      ...g,
      lo, hi,
      points: points.join(' '),
      dots,
      baseY: g.events.length ? yOf(Number(g.events[0].price) || lo) : CHART_H / 2,
      barPct: Math.min(100, Math.abs(g.pnl) / maxAbs * 100),
      t0: String(g.events[0]?.ts || '').slice(11, 16),
      t1: String(g.events[g.events.length - 1]?.ts || '').slice(11, 16),
    }
  })
})

// ★ 2026-12-06：全模式圆点 / 标签也读同一配色源（统一色值）
function dotClass(kind) { return EVENT_STYLE[kind]?.dot || 'bg-gray-500' }
function tagClass(kind) { return EVENT_STYLE[kind]?.tag || 'bg-white/5 text-muted' }
</script>
