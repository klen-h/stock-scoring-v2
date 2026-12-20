<template>
  <div class="fade-in flex flex-col gap-3 min-h-screen bg-bg pb-6">
    <header class="sticky top-0 z-20 bg-card/95 backdrop-blur border border-border rounded-lg px-4 py-3">
      <div class="flex items-center justify-between gap-3 flex-wrap">
        <div class="flex items-center gap-3 flex-wrap">
          <h1 class="text-[20px] font-semibold text-gray-100 tracking-tight">候选策略实验台</h1>
          <span class="text-[11px] text-muted">P1 影子台账 × P2 纸面组合 · 只读观察，不进决策链</span>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <span v-if="lastAt" class="text-[10px] text-muted">刷新于 {{ lastAt }}</span>
          <button @click="loadAll" :disabled="loading"
            class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-gray-200 disabled:opacity-40 cursor-pointer">
            {{ loading ? '加载中…' : '刷新' }}
          </button>
        </div>
      </div>
      <div class="flex items-center gap-3 mt-2 text-[11px] text-muted flex-wrap">
        <span>前瞻起点 <b class="text-gray-300 font-mono">{{ shadow?.forward_start || '—' }}</b></span>
        <span>前瞻区间 <b class="text-gray-300 font-mono">{{ periodText }}</b></span>
        <span class="ml-auto text-amber-300/80">回测最优 ≠ 上线 · 被 P1 判据冻结后再看前瞻样本</span>
      </div>
    </header>

    <div v-if="err" class="rounded-lg border border-fall/40 bg-fall/5 px-4 py-2 text-xs text-fall">
      {{ err }}
    </div>

    <!-- 顶部摘要 -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">P1 前瞻样本</div>
        <div class="text-lg font-mono font-semibold text-gray-100">{{ shadow?.sample_days || 0 }} <span class="text-xs text-muted">信号日</span></div>
        <div class="text-[10px] text-muted">影子行 {{ shadow?.n_rows || 0 }} 行</div>
      </div>
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">当前 GO 策略</div>
        <div class="text-lg font-mono font-semibold" :class="goCount > 0 ? 'text-rose-300' : 'text-muted'">{{ goCount }}</div>
        <div class="text-[10px] text-muted">{{ goCount > 0 ? '已达冻结判据，可进纸面组合' : `需 ≥20 信号日且 ≥60 笔` }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">P2 纸面账户</div>
        <div class="text-lg font-mono font-semibold text-gray-100">{{ accounts.length }} <span class="text-xs text-muted">个</span></div>
        <div class="text-[10px] text-muted">{{ accounts.length ? '每策略独立 100 万' : '未启动（无 GO 策略）' }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">纸面组合总净值</div>
        <div class="text-lg font-mono font-semibold" :class="cls(totalPnl)">{{ accounts.length ? fmtMoney(totalEquity) : '—' }}</div>
        <div class="text-[10px] text-muted">已实现 {{ accounts.length ? fmtSignedMoney(totalRealized) : '—' }}</div>
      </div>
    </div>

    <!-- P1 影子台账 -->
    <section class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 border-b border-border flex items-center justify-between flex-wrap gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-sm font-semibold text-sky-300">① P1 影子台账 · 前瞻样本裁决</h2>
          <span class="text-[10px] text-muted">每日盘后记录「如果按策略买会怎样」，唯一口径 T+1/T+2 开盘 · 5 日收盘 · 扣 0.3% 成本</span>
        </div>
        <span class="text-[10px] text-muted">冻结判据于 2026-12-20 · 之后不许看结果改</span>
      </div>

      <div v-if="shadowEmpty" class="px-4 py-8 text-center">
        <div class="text-sm text-gray-200 mb-1">尚无前瞻样本</div>
        <div class="text-xs text-muted">{{ shadow?.note || `前瞻样本从 ${shadow?.forward_start || '—'} 起才计入` }}</div>
        <div class="text-[10px] text-muted/80 mt-2">
          冻结判据：样本 ≥ {{ c.minSignalDays }} 信号日且 ≥ {{ c.minTrades }} 笔；GO = 均收益 &gt; 0 且胜率 ≥ {{ c.goWin }}%、盈亏比 ≥ {{ c.goPf }}、跑赢全买等权与随机5基准、回撤 ≤ {{ c.goDd }}%、前后两段均 &gt; 0；KILL = 均收益 ≤ 0 或盈亏比 &lt; 1
        </div>
      </div>

      <template v-else>
        <div class="px-3 py-2 text-[10px] text-muted border-b border-border/50 flex items-center gap-3 flex-wrap">
          <span>样本达标线：<b class="text-gray-300">{{ c.minSignalDays }} 信号日 / {{ c.minTrades }} 笔</b></span>
          <span>GO：均收益 &gt; 0 · 胜率 ≥ {{ c.goWin }}% · 盈亏比 ≥ {{ c.goPf }} · 跑赢 all_equal &amp; random5 · 回撤 ≤ {{ c.goDd }}% · 前后两段均 &gt; 0</span>
          <span>KILL：均收益 ≤ 0 或 盈亏比 &lt; 1</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-xs min-w-[1080px]">
            <thead class="bg-white/[0.02] text-muted">
              <tr>
                <th class="px-3 py-2 text-left font-medium">策略</th>
                <th class="px-2 py-2 text-right font-medium">样本日</th>
                <th class="px-2 py-2 text-right font-medium">已平笔数</th>
                <th class="px-2 py-2 text-right font-medium">胜率%</th>
                <th class="px-2 py-2 text-right font-medium">均收益%</th>
                <th class="px-2 py-2 text-right font-medium">盈亏比</th>
                <th class="px-2 py-2 text-right font-medium">最大回撤%</th>
                <th class="px-2 py-2 text-right font-medium" title="跳过(高开/缺价) / 待定">跳过/待定</th>
                <th class="px-2 py-2 text-left font-medium">结论</th>
                <th class="px-3 py-2 text-left font-medium">说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in strategies" :key="s.key"
                class="border-t border-border/40 hover:bg-white/[0.02]">
                <td class="px-3 py-2">
                  <div class="text-gray-200">{{ s.label || s.key }}</div>
                  <div class="text-[10px] text-muted font-mono">{{ s.key }}</div>
                </td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ s.n_days || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ s.n || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(s.win_rate, 1) }}</td>
                <td class="px-2 py-2 text-right font-mono" :class="cls(s.avg_ret)">{{ fmtPct(s.avg_ret) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(s.profit_factor, 2) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(s.max_drawdown, 2) }}</td>
                <td class="px-2 py-2 text-right font-mono text-muted"
                  :title="`高开/无价跳过 ${(s.skipped_gap || 0) + (s.skipped_no_price || 0)} 笔 · 待定 ${s.pending_rows || 0} 笔`">
                  {{ (s.skipped_gap || 0) + (s.skipped_no_price || 0) }} / {{ s.pending_rows || 0 }}
                </td>
                <td class="px-2 py-2">
                  <span class="px-1.5 py-0.5 rounded border text-[10px] whitespace-nowrap"
                    :class="verdictCls(s.verdict)">{{ verdictLabel(s.verdict) }}</span>
                </td>
                <td class="px-3 py-2 text-[11px] text-muted max-w-[360px] leading-relaxed">{{ s.verdict_reason || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
      <div v-if="shadow?.disclaimer" class="px-3 py-2 text-[10px] text-muted/80 border-t border-border/50">
        {{ shadow.disclaimer }}
      </div>
    </section>

    <!-- P2 纸面组合 -->
    <section class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 border-b border-border flex items-center justify-between flex-wrap gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-sm font-semibold text-emerald-300">② P2 纸面组合 · GO 策略虚拟账户</h2>
          <span class="text-[10px] text-muted">仅 P1 裁决 GO 可建仓 · 信号读影子台账前瞻行 · 每策略独立 100 万 · T+1 开盘 / 5 日收盘 / 扣 0.3%</span>
        </div>
        <span class="text-[10px] text-muted">
          G1 同行业≤2 · G2 回撤≥5%冻结 · G3 连亏3笔冷却 · G4 日亏≥2%停开 · 单策略≤5仓
        </span>
      </div>

      <div v-if="!accounts.length" class="px-4 py-8 text-center">
        <div class="text-sm text-gray-200 mb-1">纸面组合尚未启动</div>
        <div class="text-xs text-muted">{{ paper?.note || '尚无 GO 策略（P1 前瞻样本未达标）' }}</div>
        <div class="text-[10px] text-muted/80 mt-2">
          当前 GO：{{ (paper?.go || []).length ? (paper.go || []).join('、') : '无' }}；P1 达到 ≥{{ c.minSignalDays }} 信号日且 ≥{{ c.minTrades }} 笔并裁决 GO 后，次日日批开始记录纸面持仓。
        </div>
      </div>

      <template v-else>
        <div class="overflow-x-auto">
          <table class="w-full text-xs min-w-[1120px]">
            <thead class="bg-white/[0.02] text-muted">
              <tr>
                <th class="px-3 py-2 text-left font-medium">策略</th>
                <th class="px-2 py-2 text-left font-medium">P1 裁决</th>
                <th class="px-2 py-2 text-right font-medium">最新净值</th>
                <th class="px-2 py-2 text-right font-medium">现金</th>
                <th class="px-2 py-2 text-right font-medium">已实现盈亏</th>
                <th class="px-2 py-2 text-right font-medium">峰值净值</th>
                <th class="px-2 py-2 text-right font-medium">回撤%</th>
                <th class="px-2 py-2 text-right font-medium">持仓</th>
                <th class="px-2 py-2 text-right font-medium">待确认</th>
                <th class="px-2 py-2 text-right font-medium">已平</th>
                <th class="px-2 py-2 text-right font-medium">胜率%</th>
                <th class="px-2 py-2 text-right font-medium">均收益%</th>
                <th class="px-3 py-2 text-left font-medium">状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="a in accounts" :key="a.strategy" class="border-t border-border/40 hover:bg-white/[0.02]">
                <td class="px-3 py-2 font-mono text-gray-200">{{ a.strategy }}</td>
                <td class="px-2 py-2">
                  <span class="px-1.5 py-0.5 rounded border text-[10px]" :class="verdictCls(a.verdict)">{{ verdictLabel(a.verdict) }}</span>
                </td>
                <td class="px-2 py-2 text-right font-mono text-gray-200">{{ fmtMoney(a.last_equity) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtMoney(a.cash) }}</td>
                <td class="px-2 py-2 text-right font-mono" :class="cls(a.realized_pnl)">{{ fmtSignedMoney(a.realized_pnl) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtMoney(a.peak_equity) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(drawdownOf(a), 2) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-200">{{ a.n_holding || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-muted">{{ a.n_pending || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ a.n_closed || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(a.win_rate, 1) }}</td>
                <td class="px-2 py-2 text-right font-mono" :class="cls(a.avg_ret)">{{ fmtPct(a.avg_ret) }}</td>
                <td class="px-3 py-2">
                  <div class="flex items-center gap-1 flex-wrap">
                    <span v-if="a.risk_frozen" class="px-1.5 py-0.5 rounded text-[10px] bg-rose-500/15 text-rose-300 border border-rose-500/30">回撤冻结</span>
                    <span v-if="a.cooldown_until" class="px-1.5 py-0.5 rounded text-[10px] bg-amber-500/15 text-amber-300 border border-amber-500/30">冷却至 {{ a.cooldown_until }}</span>
                    <span v-if="!a.risk_frozen && !a.cooldown_until" class="px-1.5 py-0.5 rounded text-[10px] bg-white/5 text-muted border border-border">正常</span>
                  </div>
                  <div v-if="a.n_skipped" class="text-[10px] text-muted mt-0.5">累计跳过 {{ a.n_skipped }} 笔</div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 持仓明细 -->
        <div class="border-t border-border/60">
          <div class="px-3 py-2 text-xs font-semibold text-gray-200">当前持仓（按策略）</div>
          <div v-for="a in accounts" :key="'hold-' + a.strategy" class="border-t border-border/40 px-3 py-2">
            <div class="flex items-center gap-2 mb-1">
              <span class="font-mono text-xs text-gray-200">{{ a.strategy }}</span>
              <span class="text-[10px] text-muted">{{ (a.holdings || []).length }} 只持仓</span>
            </div>
            <div v-if="!(a.holdings || []).length" class="text-[11px] text-muted">无持仓</div>
            <div v-else class="overflow-x-auto">
              <table class="w-full text-[11px] min-w-[620px]">
                <thead class="text-muted">
                  <tr>
                    <th class="px-2 py-1 text-left font-medium">个股</th>
                    <th class="px-2 py-1 text-left font-medium">信号日</th>
                    <th class="px-2 py-1 text-left font-medium">入场日</th>
                    <th class="px-2 py-1 text-right font-medium">入场价</th>
                    <th class="px-2 py-1 text-right font-medium">股数</th>
                    <th class="px-2 py-1 text-right font-medium">成本</th>
                    <th class="px-2 py-1 text-right font-medium">持有天数</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="h in a.holdings" :key="h.code + h.entry_date" class="border-t border-border/30">
                    <td class="px-2 py-1"><StockName :code="h.code" :name="h.name" /></td>
                    <td class="px-2 py-1 font-mono text-muted">{{ h.signal_date || '—' }}</td>
                    <td class="px-2 py-1 font-mono text-gray-300">{{ h.entry_date || '—' }}</td>
                    <td class="px-2 py-1 text-right font-mono text-gray-300">{{ fmtNum(h.entry_price, 2) }}</td>
                    <td class="px-2 py-1 text-right font-mono text-gray-300">{{ h.shares || 0 }}</td>
                    <td class="px-2 py-1 text-right font-mono text-gray-300">{{ fmtMoney(h.cost_value) }}</td>
                    <td class="px-2 py-1 text-right font-mono text-muted">{{ h.hold_days || 5 }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </template>
    </section>

    <div class="text-[10px] text-muted/70 px-1">
      风险提示：本页为研究验证口径（影子台账 / 纸面组合），不构成买卖建议，不进评分、闸门与决策链；历史/前瞻结果均不代表未来收益。
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getCandidateLabShadow, getCandidateLabPaper } from '../api/modules/system'
import StockName from '../components/StockName.vue'

const loading = ref(false)
const err = ref('')
const lastAt = ref('')
const shadow = ref(null)
const paper = ref(null)

const strategies = computed(() => shadow.value?.strategies || [])
const accounts = computed(() => paper.value?.accounts || [])
const goCount = computed(() => strategies.value.filter(s => s.verdict === 'GO').length)
const shadowEmpty = computed(() => !shadow.value || (!strategies.value.length && !(shadow.value.n_rows > 0)))
const periodText = computed(() => {
  const p = shadow.value?.period || {}
  return p.start ? `${p.start} ~ ${p.end || '—'}` : '—'
})
const totalEquity = computed(() => accounts.value.reduce((s, a) => s + Number(a.last_equity || 0), 0))
const totalRealized = computed(() => accounts.value.reduce((s, a) => s + Number(a.realized_pnl || 0), 0))
const totalInitial = computed(() => accounts.value.reduce((s, a) => s + Number(a.initial_capital || 1_000_000), 0))
const totalPnl = computed(() => totalEquity.value - totalInitial.value)

const c = computed(() => {
  const cr = shadow.value?.criteria || {}
  const go = cr.go || {}
  return {
    minSignalDays: cr.min_signal_days ?? 20,
    minTrades: cr.min_trades ?? 60,
    goWin: go.win_rate_gte ?? 50,
    goPf: go.profit_factor_gte ?? 1.2,
    goDd: go.max_drawdown_lte ?? 15,
  }
})

function fmtNum(v, nd = 2) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  return Number(v).toFixed(nd)
}
function fmtPct(v) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  const n = Number(v)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}
function fmtMoney(v) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  return `¥${Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`
}
function fmtSignedMoney(v) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  const n = Number(v)
  return `${n > 0 ? '+' : ''}${fmtMoney(n)}`
}
function cls(v) {
  if (v == null || Number.isNaN(Number(v))) return 'text-muted'
  return Number(v) > 0 ? 'text-rise' : (Number(v) < 0 ? 'text-fall' : 'text-muted')
}
function verdictLabel(v) {
  return {
    GO: 'GO · 通过',
    DOWNGRADE: 'DOWNGRADE · 降级',
    KILL: 'KILL · 淘汰',
    INSUFFICIENT: 'INSUFFICIENT · 样本不足',
    BASELINE: 'BASELINE · 基准',
    NOT_GO: '非 GO',
  }[v] || (v || '—')
}
function verdictCls(v) {
  return {
    GO: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
    DOWNGRADE: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    KILL: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
    INSUFFICIENT: 'bg-white/5 text-muted border-border',
    BASELINE: 'bg-sky-500/10 text-sky-300 border-sky-500/25',
  }[v] || 'bg-white/5 text-muted border-border'
}
function drawdownOf(a) {
  const peak = Number(a.peak_equity || 0)
  const eq = Number(a.last_equity || 0)
  if (peak <= 0 || eq <= 0) return null
  return Math.max(0, (peak - eq) / peak * 100)
}

async function loadAll() {
  loading.value = true
  err.value = ''
  const errs = []
  const [rs, rp] = await Promise.allSettled([getCandidateLabShadow(), getCandidateLabPaper()])
  if (rs.status === 'fulfilled') {
    shadow.value = rs.value.data || null
    if (shadow.value && shadow.value.ok === false) errs.push(`P1 报告：${shadow.value.error || '加载失败'}`)
  } else {
    errs.push(`P1 报告加载失败：${rs.reason?.message || rs.reason}`)
  }
  if (rp.status === 'fulfilled') {
    paper.value = rp.value.data || null
    if (paper.value && paper.value.ok === false) errs.push(`P2 报告：${paper.value.error || '加载失败'}`)
  } else {
    errs.push(`P2 报告加载失败：${rp.reason?.message || rp.reason}`)
  }
  if (errs.length) err.value = errs.join('；')
  lastAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  loading.value = false
}

onMounted(loadAll)
</script>
