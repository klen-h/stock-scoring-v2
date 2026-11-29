<template>
  <div class="fade-in space-y-4">
    <!-- ① 头部：标题 + 双口径数据时点 + 刷新 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-2">
        <div>
          <h1 class="text-lg font-bold text-gray-100">涨停复盘
            <span class="text-[10px] text-muted font-normal">梯队 · 清单 · 炸板 · 晋级 —— 全市场精确口径 + zzshare 收盘定稿</span>
          </h1>
          <p class="text-[10px] mt-0.5" :class="rt?.available && !rt.is_intraday ? 'text-amber-400/90' : 'text-muted'">
            实时口径：{{ rt?.available
              ? (rt.is_intraday ? `盘中 ${String(rt.updated_at || '').slice(11)}` : `${rt.data_date} 收盘定稿`) : '不可用' }}
            · zzshare：{{ limitReview.source === 'snapshot' ? '已落库快照' : limitReview.source === 'live' ? '实时直连' : '无数据' }}
            {{ limitReview.as_of }}
            <span v-if="limitReview.stale" class="text-amber-400 font-semibold">· ⚠ 上一交易日（今日快照未生成）</span>
          </p>
        </div>
        <button @click="loadAll(true)" :disabled="refreshing"
          class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-gray-200 transition-colors disabled:opacity-50">
          {{ refreshing ? '刷新中…' : '↻ 刷新' }}
        </button>
      </div>
      <!-- 实时统计（全市场 rt_k 精确口径：判据用数据源 high_limit，20cm/ST/北交 不误判） -->
      <div v-if="rt?.available" class="grid grid-cols-3 md:grid-cols-6 gap-2 text-center mt-3 pt-2 border-t border-border/40">
        <div><div class="text-[9px] text-muted">涨停（封住）</div>
          <div class="text-sm font-bold text-red-400 font-mono">{{ rt.limit_up ?? '—' }}</div></div>
        <div><div class="text-[9px] text-muted">炸板</div>
          <div class="text-sm font-bold text-amber-300 font-mono">{{ rt.broken ?? '—' }}<span class="text-[9px] font-normal">（{{ rt.broken_rate ?? '—' }}%）</span></div></div>
        <div><div class="text-[9px] text-muted">一字</div>
          <div class="text-sm font-bold text-gray-300 font-mono">{{ rt.yizi ?? '—' }}</div></div>
        <div><div class="text-[9px] text-muted">跌停</div>
          <div class="text-sm font-bold text-emerald-400 font-mono">{{ rt.limit_down ?? '—' }}</div></div>
        <div><div class="text-[9px] text-muted">曾涨停</div>
          <div class="text-sm font-bold text-gray-300 font-mono">{{ rt.touched ?? '—' }}</div></div>
        <div><div class="text-[9px] text-muted">全市场</div>
          <div class="text-sm font-bold text-gray-300 font-mono">{{ rt.trading ?? '—' }}</div></div>
      </div>
      <!-- 晋级率：昨日涨停股今日封住率（接力资金撤没撤的直接读数） -->
      <div v-if="rt?.promotion?.available" class="flex items-center gap-3 flex-wrap text-[11px] mt-2 pt-2 border-t border-border/40"
        title="晋级率 = 昨日涨停股今日仍封住的比例（分母剔除停牌/无数据）；判据与涨停清单同一份 classify，零口径漂移。">
        <span class="text-muted">晋级率
          <b class="font-mono text-red-400">{{ rt.promotion.promote_rate ?? '—' }}%</b>
          <span class="text-[10px]">{{ rt.promotion.promoted }}/{{ rt.promotion.den }}</span></span>
        <span class="text-muted">昨涨停炸板
          <b class="font-mono text-amber-300">{{ rt.promotion.promote_break_rate ?? '—' }}%</b></span>
        <span class="text-[10px] text-muted">昨涨停 {{ rt.promotion.universe_count }} 只</span>
        <span v-if="rt.promotion.verdict" class="text-[10px]"
          :class="(rt.promotion.promote_rate ?? 0) >= 60 ? 'text-red-400' : 'text-muted'">{{ rt.promotion.verdict }}</span>
      </div>
    </div>

    <!-- ② 连板梯队 + 炸板统计（zzshare 收盘定稿口径） -->
    <div class="bg-card border border-border rounded-lg p-4" v-if="limitReview.ladder || limitReview.stats">
      <div class="text-sm font-semibold mb-2">连板梯队与炸板统计
        <span class="text-[10px] text-muted font-normal">zzshare 收盘定稿 · {{ limitReview.as_of }}</span>
        <span v-if="limitReview.stale" class="text-[10px] text-amber-400">· 上一交易日</span>
      </div>
      <div v-if="limitReview.ladder?.dist?.length" class="flex items-center gap-1.5 flex-wrap text-[11px]">
        <span class="text-muted cursor-help"
          title="连板梯队（日批 ban_info，收盘定稿）：首板=新题材在扩散；≥2 板=资金在高位接力。断层=高标孤立无承接（退潮前兆）。">连板梯队</span>
        <span v-for="d in limitReview.ladder.dist" :key="d.level"
          class="px-1.5 py-0.5 rounded border font-mono"
          :class="d.count === 0 ? 'border-amber-500/50 bg-amber-500/10 text-amber-400'
            : d.level === 1 ? 'border-sky-500/40 bg-sky-500/10 text-sky-300'
              : 'border-rose-500/40 bg-rose-500/10 text-rose-300'"
          :title="d.level === 1 ? `首板 ${d.count} 只（今日新启动）` : `${d.level} 连板 ${d.count} 只（高位接力）`">
          {{ d.level === 1 ? '首板' : d.level + '板' }} {{ d.count }}</span>
        <span class="text-muted">最高 <b class="text-gray-300">{{ limitReview.ladder.max_count }}</b> 板
          · 当日涨停 {{ limitReview.ladder.total }} 只</span>
      </div>
      <div v-if="limitReview.ladder?.broken" class="text-[11px] text-amber-400 mt-1">⚠ {{ limitReview.ladder.note }}</div>
      <div v-else-if="limitReview.ladder?.collapsed" class="text-[11px] text-sky-400 mt-1">❄ {{ limitReview.ladder.note }}</div>
      <div v-if="limitReview.stats" class="mt-2 border-t border-border/40 pt-2">
        <!-- 样本覆盖率不足时明确标"参考值"（与实时口径分母不同，不可直接对比） -->
        <div v-if="statsSampleLow" class="flex items-center gap-1.5 flex-wrap text-[10px] mb-1"
          :title="`分母来自 backtest_prices，当日仅覆盖 ${limitReview.stats.sample_n} 只；样本内封住 ${limitReview.stats.total?.sealed} 只 vs 官方涨停 ${limitReview.stats.official_limit_up} 只 ⇒ 覆盖 ${limitReview.stats.coverage_pct}%。`">
          <span class="px-1 rounded bg-amber-500/15 text-amber-300 shrink-0">⚠ 参考值</span>
          <span class="text-muted">样本覆盖 {{ limitReview.stats.coverage_pct }}%</span>
          <span class="text-muted/70">· 与上方实时口径分母不同</span>
        </div>
        <div class="flex items-center gap-3 flex-wrap text-[11px]" :title="limitReview.stats.meta">
          <span class="text-muted">炸板率(A)
            <b class="font-mono" :class="statsSampleLow ? 'text-amber-300/60' : 'text-amber-300'">{{ limitReview.stats.break_rate ?? '—' }}%</b>
            <span class="text-[10px]">接力意愿</span></span>
          <span class="text-muted">大面率(B)
            <b class="font-mono" :class="statsSampleLow ? 'text-red-400/60' : 'text-red-400'">{{ limitReview.stats.big_loss_rate ?? '—' }}%</b>
            <span class="text-[10px]">亏钱烈度</span></span>
          <span class="text-muted">封板率
            <b class="font-mono text-gray-300">{{ limitReview.stats.seal_rate ?? '—' }}%</b></span>
          <span class="text-[10px] text-muted">曾涨停 {{ limitReview.stats.total?.touched }}（一字 {{ limitReview.stats.total?.oneword }}）</span>
        </div>
        <div v-if="Object.keys(limitReview.stats.buckets || {}).length" class="flex items-center gap-2 flex-wrap text-[10px] mt-1">
          <span class="text-muted">分桶</span>
          <span v-for="(v, k) in limitReview.stats.buckets" :key="k"
            class="px-1.5 py-0.5 rounded border border-border/60 text-muted cursor-help"
            :title="`20cm 的炸板与 10cm 不是一个情绪含义：${k} 炸板 ${v.break_rate ?? '—'}% / 大面 ${v.big_loss_rate ?? '—'}%（n=${v.denom}）`">
            {{ k }} 炸板 <b class="font-mono text-amber-300">{{ v.break_rate ?? '—' }}%</b></span>
        </div>
      </div>
    </div>

    <!-- ③ 题材梯队（点击 = 筛选下方清单，环环相扣） -->
    <div class="bg-card border border-border rounded-lg p-3" v-if="(limitReview.steps || []).length">
      <div class="text-xs font-semibold mb-1.5">题材梯队
        <span class="text-[10px] text-muted font-normal">点击题材 = 筛选下方两份清单</span>
        <button v-if="plateFilter" @click="plateFilter = ''" class="ml-2 text-[10px] text-accent hover:underline">清除筛选</button>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button v-for="(s, i) in limitReview.steps" :key="i" @click="togglePlate(s)"
          class="px-1.5 py-0.5 rounded text-[11px] border transition-colors cursor-help"
          :class="plateFilter === plateName(s) ? 'bg-rose-500/25 text-rose-200 border-rose-500/50' : 'bg-rose-500/10 text-rose-300 border-rose-500/25 hover:border-rose-500/50'"
          :title="`题材强度分 ${s.plate_score ?? '—'}（口径未对外，仅相对比较）；点击筛选清单`">
          {{ plateName(s) }} <b class="font-mono">{{ (s.stocks || []).length }}只</b>
        </button>
      </div>
    </div>

    <!-- ④ 实时涨停/炸板清单（全市场 rt_k 精确口径；筛选 + 加盯盘） -->
    <div class="bg-card border border-border rounded-lg p-4" v-if="rt?.available && (rt.recs || []).length">
      <div class="flex items-center justify-between flex-wrap gap-2 mb-2">
        <div class="text-sm font-semibold">实时涨停 / 炸板清单
          <span class="text-[10px] text-muted font-normal">全市场 rt_k 精确口径 · {{ rt.is_intraday ? '盘中动态' : rt.data_date + ' 收盘定稿' }}</span>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <input v-model="q" placeholder="搜代码 / 名称"
            class="w-36 px-2 py-1 rounded text-[11px] bg-bg border border-border text-gray-200 placeholder:text-muted focus:border-accent/40 focus:outline-none" />
          <button @click="onlyBigLoss = !onlyBigLoss" class="px-1.5 py-0.5 rounded text-[10px] border transition-colors"
            :class="onlyBigLoss ? 'bg-red-500/15 text-red-400 border-red-500/40' : 'border-border text-muted hover:text-gray-200'">只看大面</button>
          <button @click="onlyWatch = !onlyWatch" class="px-1.5 py-0.5 rounded text-[10px] border transition-colors"
            :class="onlyWatch ? 'bg-accent/10 text-accent border-accent/40' : 'border-border text-muted hover:text-gray-200'">只看已盯</button>
        </div>
      </div>
      <div class="flex items-center gap-2 text-[11px] mb-1.5">
        <button @click="rtTab = 'sealed'" class="px-2 py-0.5 rounded border text-[10px] transition-colors"
          :class="rtTab === 'sealed' ? 'bg-red-500/15 text-red-400 border-red-500/40' : 'border-border text-muted hover:text-gray-200'">封板 {{ sealedList.length }}</button>
        <button @click="rtTab = 'broken'" class="px-2 py-0.5 rounded border text-[10px] transition-colors"
          :class="rtTab === 'broken' ? 'bg-amber-500/15 text-amber-300 border-amber-500/40' : 'border-border text-muted hover:text-gray-200'">炸板 {{ brokenList.length }}</button>
        <span class="text-[9px] text-muted">封板=此刻封住 · 炸板=曾触板此刻未封（可能回封）</span>
      </div>
      <div class="text-[10px] text-muted border-b border-border/40 pb-1 mb-0.5 grid grid-cols-[minmax(0,2fr)_84px_64px_56px_64px_1fr] gap-2">
        <span>名称 / 代码</span><span>板幅</span><span class="text-right">现价</span><span class="text-right">涨跌幅</span><span class="text-right">状态</span><span class="text-right">盯盘</span>
      </div>
      <div v-for="r in rtList" :key="r.code"
        class="grid grid-cols-[minmax(0,2fr)_84px_64px_56px_64px_1fr] gap-2 items-center text-xs border-b border-border/20 py-1">
        <div class="flex items-center gap-2 min-w-0">
          <a :href="stockHref(r.code)" target="_blank" class="font-semibold hover:text-accent truncate max-w-[110px]"
            :title="`${r.name} 详情（本地，新标签）`">{{ r.name || r.code }}</a>
          <a :href="xqUrl(r.code)" target="_blank" rel="noopener" class="text-muted font-mono text-[11px] hover:text-accent shrink-0"
            title="雪球（新标签）">{{ r.code }}</a>
        </div>
        <span class="text-[10px] text-muted">{{ r.bucket }}</span>
        <span class="text-right font-mono">{{ r.close?.toFixed?.(2) ?? r.close }}</span>
        <span class="text-right font-mono font-semibold" :class="pctClass(r.pct)">{{ signNum(r.pct) }}%</span>
        <span class="text-right">
          <span v-if="r.oneword" class="px-1 rounded bg-gray-500/15 text-gray-300 text-[10px]">一字</span>
          <span v-else-if="r.big_loss" class="px-1 rounded bg-red-500/15 text-red-400 text-[10px] font-semibold"
            title="炸板且收盘深跌 ⇒ 打板客的大面">⚠大面</span>
          <span v-else-if="r.broken" class="px-1 rounded bg-amber-500/15 text-amber-300 text-[10px]">炸板</span>
          <span v-else class="px-1 rounded bg-red-500/15 text-red-400 text-[10px]">封住</span>
        </span>
        <span class="text-right">
          <span v-if="isWatched(r.code)" class="text-[10px] text-accent">✓ 已盯</span>
          <button v-else @click="addWatch(r.code, r.name)" :disabled="addingCode === r.code"
            class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors disabled:opacity-50"
            title="加入个股盯盘清单（名称一并落库）">{{ addingCode === r.code ? '…' : '+盯盘' }}</button>
        </span>
      </div>
      <div v-if="!rtList.length" class="text-muted text-xs py-2">—（当前筛选条件下无标的）</div>
    </div>

    <!-- ⑤ 涨停清单（zzshare 明细 · 连板高度/涨停时间/成交额/市值/原因 · 已关联实时封板态） -->
    <div class="bg-card border border-border rounded-lg p-4" v-if="(filteredStocks).length">
      <div class="text-sm font-semibold mb-2">涨停清单（zzshare 明细）
        <span class="text-[10px] text-muted font-normal">{{ filteredStocks.length }} 只 · <b class="text-amber-400/90">非当日全量</b>（全量看上方实时清单）；已关联实时封板态与题材</span>
      </div>
      <div v-for="tier in tiers" :key="tier.level" class="mb-3">
        <div class="flex items-center gap-2 mb-1">
          <span class="px-1.5 py-0.5 rounded text-[11px] font-bold"
            :class="tier.level === 1 ? 'bg-sky-500/10 text-sky-300' : 'bg-rose-500/10 text-rose-300'">{{ tier.label }}</span>
          <span class="text-[10px] text-muted">{{ tier.rows.length }} 只 · 按成交额降序</span>
        </div>
        <div class="text-[10px] text-muted border-b border-border/40 pb-1 mb-0.5 grid grid-cols-[minmax(0,2fr)_76px_70px_56px_56px_1fr] gap-2">
          <span>名称 / 代码</span><span>涨停时间</span><span class="text-right">成交(亿)</span><span class="text-right">市值(亿)</span><span>实时态</span><span class="text-right">盯盘</span>
        </div>
        <div v-for="s in tier.rows" :key="s.stock_code || s.stock_name"
          class="grid grid-cols-[minmax(0,2fr)_76px_70px_56px_56px_1fr] gap-2 items-center text-xs border-b border-border/20 py-1">
          <div class="flex items-center gap-2 min-w-0 flex-wrap">
            <a :href="stockHref(s.stock_code)" target="_blank" class="font-semibold hover:text-accent truncate max-w-[100px]"
              :title="`${s.stock_name || s.stock_code} 详情（本地，新标签）`">{{ s.stock_name || s.stock_code || '—' }}</a>
            <a v-if="s.stock_code" :href="xqUrl(s.stock_code)" target="_blank" rel="noopener"
              class="text-muted font-mono text-[11px] hover:text-accent shrink-0" title="雪球（新标签）">{{ s.stock_code }}</a>
            <span v-if="reasonOf(s.stock_code)" class="px-1 rounded bg-sky-500/15 text-sky-300 text-[10px] cursor-help"
              :title="(reasonOf(s.stock_code).evidence || []).join('；')">
              {{ reasonOf(s.stock_code).reason_kind }}<template v-if="reasonOf(s.stock_code).themes">·{{ reasonOf(s.stock_code).themes }}</template></span>
          </div>
          <span class="text-muted font-mono text-[11px]">{{ s.up_limit_time || '—' }}</span>
          <span class="text-right font-mono text-gray-300">{{ s.amount != null ? s.amount : '—' }}</span>
          <span class="text-right font-mono text-muted">{{ s.market_c != null ? s.market_c : '—' }}</span>
          <span>
            <span v-if="rtStateOf(s.stock_code)" class="px-1 rounded text-[10px]"
              :class="rtStateOf(s.stock_code).sealed ? 'bg-red-500/15 text-red-400' : 'bg-amber-500/15 text-amber-300'">
              {{ rtStateOf(s.stock_code).sealed ? '封住' : '炸板' }}</span>
            <span v-else class="text-[10px] text-muted/60">—</span>
          </span>
          <span class="text-right">
            <span v-if="isWatched(s.stock_code)" class="text-[10px] text-accent">✓ 已盯</span>
            <button v-else-if="s.stock_code" @click="addWatch(s.stock_code, s.stock_name)" :disabled="addingCode === s.stock_code"
              class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors disabled:opacity-50"
              title="加入个股盯盘清单">{{ addingCode === s.stock_code ? '…' : '+盯盘' }}</button>
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
// ★★ 2026-11-29（用户："涨停梯队与清单详情是跳转到 zzshare 官网，现在我们页面也需要
//   一个单独的页面，结合项目的已有功能……环环相扣"）—— 涨停复盘独立页。
// 【数据源（全部现成，零新增后端取数）】
//   · /market/limit-review —— zzshare 收盘定稿：连板梯队(ban_info) / 明细表(连板高度·
//     涨停时间·成交额·市值) / 题材归因(steps) / 炸板率A·大面率B·封板率(_limit_stats_cov)
//   · /market/uplimit-realtime —— 全市场 rt_k 精确口径：此刻封板/炸板**逐票清单**（recs）
//     + 晋级率（昨日涨停股今日封没封）
//   · /market/uplimit-reasons —— 涨停原因归类（G7）
//   · /market/watch-radar —— 个股盯盘清单（"✓已盯"标注 + 一键加盯盘）
// 【环环相扣】名称→本地详情页、代码→雪球；题材点击=筛选两份清单；行内一键加盯盘；
//   zzshare 明细 × 实时 recs 按代码关联（连板股此刻封没封一眼可见）。
import { computed, onMounted, ref } from 'vue'
import { stockHref, xqUrl, pctClass, signNum } from '../composables/displayMeta'
import {
  getMarketLimitReview, getRealtimeUplimit, getUlimitReasons, getWatchRadar, addWatchTarget,
} from '../api/modules/market'

const limitReview = ref({})
const rt = ref(null)
const reasons = ref({})
const watchSet = ref(new Set())
const addedSet = ref(new Set())
const refreshing = ref(false)
const addingCode = ref('')

// 筛选
const plateFilter = ref('')
const q = ref('')
const onlyBigLoss = ref(false)
const onlyWatch = ref(false)
const rtTab = ref('sealed')

async function loadAll(force = false) {
  refreshing.value = !!force
  const jobs = [
    getMarketLimitReview().then(({ data }) => { limitReview.value = data || {} }),
    getRealtimeUplimit().then(({ data }) => { rt.value = data || null }),
    getUlimitReasons().then(({ data }) => { reasons.value = data?.reasons || {} }),
    getWatchRadar().then(({ data }) => {
      watchSet.value = new Set((data?.targets || []).map(t => String(t.code)))
    }),
  ]
  await Promise.all(jobs.map(p => p.catch(e => {
    console.warn('[limit-up] load failed:', e?.message || e)
    return null
  })))
  refreshing.value = false
}

function norm(code) { return String(code || '').slice(-6) }
function plateName(s) { return s?.plate_name || s?.plate_code || '—' }
function reasonOf(code) { return reasons.value[norm(code)] || null }
function rtStateOf(code) { return rt?.value?.recs?.find(r => r.code === norm(code)) || null }
function isWatched(code) {
  const c = norm(code)
  return watchSet.value.has(c) || addedSet.value.has(c)
}

// ── 实时清单（rt_k 逐票） ──
const recs = computed(() => (rt.value?.recs || []))
const sealedList = computed(() => recs.value.filter(r => r.sealed))
const brokenList = computed(() => recs.value.filter(r => r.broken && !r.sealed))
const rtList = computed(() => {
  let l = rtTab.value === 'sealed' ? sealedList.value : brokenList.value
  const s = q.value.trim().toLowerCase()
  if (s) l = l.filter(r => r.code.includes(s) || String(r.name || '').toLowerCase().includes(s))
  if (onlyBigLoss.value) l = l.filter(r => r.big_loss)
  if (onlyWatch.value) l = l.filter(r => isWatched(r.code))
  if (plateFilter.value) l = l.filter(r => plateByCode.value[norm(r.code)] === plateFilter.value)
  return l
})
const sealedN = computed(() => sealedList.value.length)
const brokenN = computed(() => recs.value.filter(r => r.broken && !r.sealed).length)

// ── 题材 → 代码映射（steps[].stocks 的形态兼容：字符串码 / 对象均可） ──
const plateByCode = computed(() => {
  const m = {}
  for (const s of (limitReview.value.steps || [])) {
    const name = plateName(s)
    for (const it of (s.stocks || [])) {
      const c = typeof it === 'string' ? norm(it) : norm(it?.stock_code || it?.code)
      if (c) m[c] = name
    }
  }
  return m
})

// ── zzshare 明细：题材筛选 + 搜索 + 连板分层 ──
const filteredStocks = computed(() => {
  let l = (limitReview.value.stocks || [])
  if (plateFilter.value) l = l.filter(s => plateByCode.value[norm(s.stock_code)] === plateFilter.value)
  const s = q.value.trim().toLowerCase()
  if (s) l = l.filter(x => norm(x.stock_code).includes(s) || String(x.stock_name || '').toLowerCase().includes(s))
  return l
})
const tiers = computed(() => {
  const g = {}
  for (const s of filteredStocks.value) {
    const m = String(s.up_limit_desc || '').match(/(\d+)/)
    const level = m ? Number(m[1]) : 1
    ;(g[level] = g[level] || []).push(s)
  }
  return Object.keys(g).map(Number).sort((a, b) => b - a).map(level => ({
    level,
    label: level === 1 ? '首板' : `${level}板`,
    rows: g[level].sort((a, b) => (parseFloat(b.amount) || 0) - (parseFloat(a.amount) || 0)),
  }))
})

async function addWatch(code, name) {
  const c = norm(code)
  addingCode.value = c
  try {
    await addWatchTarget(c, name || '')
    addedSet.value = new Set([...addedSet.value, c])
  } catch (e) {
    console.warn('[limit-up] addWatch failed:', e?.response?.data?.detail || e?.message)
  } finally {
    addingCode.value = ''
  }
}

const statsSampleLow = computed(() => {
  const cov = Number(limitReview.value.stats?.coverage_pct)
  return Number.isFinite(cov) && cov < 50
})

onMounted(() => loadAll())
</script>
