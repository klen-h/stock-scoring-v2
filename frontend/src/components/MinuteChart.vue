<template>
  <!-- ★ 2026-11-29：个股分时走势，内嵌盯盘卡直出（原弹窗方案废弃）。
       主图：价格/均价 + 阻力/支撑/昨收虚线 + 成交量柱；副图：分时 MACD。
       ★ 做T 买卖点（tPlan 传入时启用）：该股有当日 feasible 做T预案 ⇒ 图上画
         T支撑/T阻力点线，并把「触及 T支撑 ⇒ 买点 / 触及 T阻力 ⇒ 卖点」的分钟
         标在分时线上 —— 触发口径对齐 t_trade.check_trigger（贴价容差 0.2%）。
       数据：腾讯分时 web.ifzq.gtimg.cn/appstock/app/minute/query —— 浏览器直连
       （接口带 Access-Control-Allow-Origin: *，与后端 intraday_path.py 同源），无后端改动。
       刷新节奏：默认 15 秒一轮（5 只 ≈ 0.33 请求/秒，离腾讯行情接口的常识安全线还有余量；
       分时本身是分钟粒度，再快也没有信息增量），且仅盘中自动刷新、收盘/周末不白刷。 -->
  <div>
    <div class="relative">
      <div ref="chartEl" class="w-full h-56"></div>
      <div v-if="err" class="absolute inset-0 flex items-center justify-center gap-2 text-[11px] text-fall bg-card/80">
        <span>{{ err }}</span>
        <button @click="load"
          class="px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
          ↻ 重试
        </button>
      </div>
    </div>
    <div class="flex items-center gap-x-2.5 gap-y-0.5 flex-wrap mt-1 text-[10px] text-muted">
      <span><i class="inline-block w-2.5 h-0.5 bg-gray-100 align-middle mr-1"></i>价格</span>
      <span><i class="inline-block w-2.5 h-0.5 bg-amber-400 align-middle mr-1"></i>均价</span>
      <span><i class="inline-block w-2.5 h-0.5 bg-[#58a6ff] align-middle mr-1"></i>DIF</span>
      <span><i class="inline-block w-2.5 h-0.5 bg-[#d2a8ff] align-middle mr-1"></i>DEA</span>
      <span><i class="inline-block w-1.5 h-2.5 bg-rise/70 align-middle mr-1"></i>MACD</span>
      <span class="text-fall">▲买</span>
      <span class="text-rise">▼卖</span>
      <span v-if="dataDate" class="ml-auto">{{ dataDate }} · 腾讯分时</span>
    </div>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import * as echarts from 'echarts'
import { txCode } from '../composables/displayMeta'

const props = defineProps({
  code: { type: [String, Number], required: true },
  resistance: { type: Number, default: null },   // 关键位从盯盘卡传入（后端口径：阻力=昨收）
  support: { type: Number, default: null },
  // ★ 做T 预案（t_plans 最新一批 feasible）：{support, resistance, atr, plan_date...}
  //   传入 ⇒ 图上画 T支撑/T阻力点线 + 分时线上的买/卖点标记；不传 ⇒ 纯盯盘口径
  tPlan: { type: Object, default: null },
  intervalMs: { type: Number, default: 15000 },  // 自动刷新间隔；低于 10s 不建议（分钟粒度数据 + 限流边缘）
})
const emit = defineEmits(['qt'])

// 配色与 tailwind.config.js 主题一致（GitHub dark 系）
const C = {
  muted: '#8b949e', grid: '#21262d',
  rise: '#ef4444', fall: '#22c55e',
  price: '#e6edf3', avg: '#fbbf24',
  dif: '#58a6ff', dea: '#d2a8ff',
}

const chartEl = ref(null)
const err = ref('')
const dataDate = ref('')
const prevClose = ref(NaN)
let chart = null
let timer = null
let loading = false
// 供 tooltip 按索引直接取值（两个 grid 共用一份分钟序列，dataIndex 对齐）
let latest = null

function fmtVol(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  const a = Math.abs(n)
  if (a >= 1e8) return (n / 1e8).toFixed(2) + '亿'
  if (a >= 1e4) return (n / 1e4).toFixed(0) + '万'
  return n.toFixed(0)
}

// 与 WatchRadarView 同口径：周一~五 9:15-11:30 / 13:00-15:05 才自动刷新
function inTrading() {
  const n = new Date()
  const w = n.getDay()
  if (w === 0 || w === 6) return false
  const t = n.getHours() * 100 + n.getMinutes()
  return (t >= 915 && t <= 1130) || (t >= 1300 && t <= 1505)
}

// 分时 MACD（当日分钟收盘序列，标准 A 股口径）：EMA12/26 → DIF；DEA = DIF 的 EMA9；
// MACD 柱 = 2×(DIF−DEA)。EMA 从当日第一根起算 —— 开盘初期与专业终端的跨日连续口径略有差异，随盘中收敛。
function calcMacd(closes) {
  const ema = (series, period) => {
    const k = 2 / (period + 1)
    const out = []
    let prev = null
    for (const v of series) {
      prev = prev == null ? v : v * k + prev * (1 - k)
      out.push(prev)
    }
    return out
  }
  const e12 = ema(closes, 12), e26 = ema(closes, 26)
  const dif = e12.map((v, i) => v - e26[i])
  const dea = ema(dif, 9)
  const hist = dif.map((d, i) => (d - dea[i]) * 2)
  return { dif, dea, hist }
}

// ★ 做T 买卖点：触发口径**对齐 t_trade.check_trigger 的开仓判定**（贴价容差 0.2%）——
//   买点 = 现价触及 T 支撑（≤ sup×1.002，正T 低吸位）；卖点 = 现价触及 T 阻力（≥ res×0.998，反T 高抛位）。
//   ★ 2026-11-29（用户贴图：价格贴着 T支撑 横走时「买买买」糊成一片）加两道防刷屏：
//     ① 滞回带 —— 进入用 tol(0.2%)，离开要走出 exit(0.5%)：贴线抖动不算"离开"，不再反复触发；
//     ② 同类标记最小间隔 30 分钟 —— 触发区反复进出的第二、三次毛刺不标。
function calcTPoints(prices, plan) {
  const sup = Number(plan?.support), res = Number(plan?.resistance)
  if (!Number.isFinite(sup) && !Number.isFinite(res)) return []
  const tol = 0.002          // 进入触发区（对齐 check_trigger）
  const exit = 0.005         // 离开触发区的滞回带（比进入宽，防贴线抖动）
  const minGap = 30          // 同类标记最小间隔（分钟）
  const pts = []
  let inBuy = false, inSell = false
  let lastBuy = -minGap, lastSell = -minGap
  for (let i = 0; i < prices.length; i++) {
    const p = prices[i]
    if (!Number.isFinite(p) || p <= 0) continue
    const wasInBuy = inBuy, wasInSell = inSell
    if (Number.isFinite(sup)) {
      if (p <= sup * (1 + tol)) inBuy = true
      else if (p > sup * (1 + exit)) inBuy = false    // 走出滞回带才算离开
    }
    if (Number.isFinite(res)) {
      if (p >= res * (1 - tol)) inSell = true
      else if (p < res * (1 - exit)) inSell = false
    }
    if (inBuy && !wasInBuy && i - lastBuy >= minGap) {
      pts.push({ i, price: p, kind: 'buy' })
      lastBuy = i
    }
    if (inSell && !wasInSell && i - lastSell >= minGap) {
      pts.push({ i, price: p, kind: 'sell' })
      lastSell = i
    }
  }
  return pts
}

async function load() {
  if (loading) return
  loading = true
  if (chart) chart.showLoading('default', {
    text: '加载分时…', color: '#58a6ff', textColor: C.muted,
    maskColor: 'rgba(13,17,23,0.6)',
  })
  try {
    const tx = txCode(props.code)
    const resp = await fetch(`https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=${tx}`)
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const j = await resp.json()
    const node = j?.data?.[tx]
    const rows = (node?.data?.data || []).map(r => String(r).trim().split(/\s+/))
    const qt = node?.qt?.[tx] || []
    dataDate.value = node?.data?.date || ''
    prevClose.value = Number(qt[4])
    // 只留连续竞价 09:30-15:00（腾讯偶尔带 09:25 集合竞价等行，画图口径去掉）
    const bars = rows.filter(r => r.length >= 3 && r[0] >= '0930' && r[0] <= '1500')
    if (!bars.length) throw new Error('无分时数据')
    // ⚠️ 腾讯的量/额都是**累计**口径。额保持累计（VWAP 直接用累计比值），
    //   量必须逐分钟差分 —— 否则量柱一路往上叠（2026-11-29 用户实测发现）。
    //   一般软件的分时量 = 该分钟买+卖合计（外盘+内盘），即累计值之差，就是这里的口径。
    const times = [], prices = [], volsCum = [], amounts = []
    for (const [t, p, v, a] of bars) {
      times.push(t)
      prices.push(Number(p))
      volsCum.push(Number(v) || 0)
      amounts.push(Number(a) || 0)
    }
    const vols = volsCum.map((v, i) => (i === 0 ? v : Math.max(0, v - volsCum[i - 1])))
    // 均价 = 累计成交额 / 累计成交股数（量的单位是手，×100 转股）
    const avgs = prices.map((p, i) => {
      const cvv = volsCum[i], caa = amounts[i]
      const a = cvv > 0 ? caa / (cvv * 100) : p
      return (Number.isFinite(a) && a > 0) ? a : p
    })
    // ★ 顺带把 qt 里的扩展行情抛给卡片（同一响应里的字段，零额外请求）：
    //   下标实测核对（601398，2026-11-27 收盘）：[5]今开 [32]涨跌% [33]高 [34]低
    //   [38]换手% [43]振幅% [44]流通市值亿 [45]总市值亿 [46]市净率 [49]量比
    //   avg = 本地「累计额/累计量」算出的最新分时均价（与图上黄线同源）
    if (qt.length) {
      const qn = i => Number(qt[i])
      emit('qt', {
        code: String(props.code),
        open: qn(5), chgPct: qn(32), high: qn(33), low: qn(34),
        turnover: qn(38), amplitude: qn(43),
        floatCapYi: qn(44), totalCapYi: qn(45), pb: qn(46),
        volRatio: qn(49),
        avg: avgs.length ? avgs[avgs.length - 1] : null,
      })
    }
    const macd = calcMacd(prices)
    const tPts = calcTPoints(prices, props.tPlan)
    const tIdx = {}
    for (const pt of tPts) tIdx[pt.i] = pt.kind
    latest = { times, prices, avgs, vols, dif: macd.dif, dea: macd.dea, hist: macd.hist, tIdx }
    err.value = ''
    chart?.setOption(buildOption(times, prices, avgs, vols, macd, tPts), true)
  } catch (e) {
    latest = null
    err.value = e?.message === '无分时数据'
      ? '该标的无分时数据（腾讯分时仅覆盖沪深A股）'
      : '分时数据加载失败（腾讯接口）'
    chart?.clear()
  } finally {
    loading = false
    chart?.hideLoading()
  }
}

function buildOption(times, prices, avgs, vols, macd, tPts) {
  const pc = prevClose.value
  // 主图 y 轴范围把关键位一起框进来 —— 阻力/支撑画出来了才有对照意义（含做T预案的 T支撑/T阻力）
  const all = [...prices, ...avgs, pc, props.resistance, props.support,
    Number(props.tPlan?.support), Number(props.tPlan?.resistance)].filter(Number.isFinite)
  const lo = Math.min(...all), hi = Math.max(...all)
  const pad = (hi - lo) * 0.08 || hi * 0.01
  const volMax = Math.max(1, ...vols)
  // 关键位虚线（值重合时只画一条 —— 本页口径「阻力=昨收」是常态）
  const lines = []
  const seen = new Set()
  const addLine = (v, label, color, pos, dashType = 'dashed') => {
    if (!Number.isFinite(v)) return
    const key = Math.round(v * 100)
    if (seen.has(key)) return
    seen.add(key)
    lines.push({
      yAxis: v,
      lineStyle: { color, type: dashType, width: 1, opacity: 0.9 },
      label: { formatter: label, color, fontSize: 10, position: pos },
    })
  }
  addLine(pc, `昨收 ${pc.toFixed(2)}`, C.muted, 'insideStartTop')
  addLine(props.resistance, `阻力 ${props.resistance.toFixed(2)}`, C.rise, 'insideEndTop')
  addLine(props.support, `支撑 ${props.support.toFixed(2)}`, C.fall, 'insideEndBottom')
  // ★ 做T预案的支撑/阻力（点线 + T 前缀，区别于盯盘口径的虚线）—— 买卖点标记就落在这两条线上
  if (props.tPlan) {
    const tpS = Number(props.tPlan.support), tpR = Number(props.tPlan.resistance)
    addLine(tpS, `T支撑 ${tpS.toFixed(2)}`, C.fall, 'insideStartBottom', 'dotted')
    addLine(tpR, `T阻力 ${tpR.toFixed(2)}`, C.rise, 'insideStartTop', 'dotted')
  }
  const step = Math.max(1, Math.floor(times.length / 4))
  return {
    backgroundColor: 'transparent',
    animation: false,
    // 两个 grid 共享时间轴光标（主图 / MACD 副图）
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#161b22', borderColor: '#30363d',
      textStyle: { color: C.price, fontSize: 11 },
      axisPointer: { type: 'line', lineStyle: { color: C.muted, opacity: 0.4 } },
      formatter(params) {
        const p0 = Array.isArray(params) ? params[0] : params
        const idx = p0 && p0.dataIndex
        if (idx == null || !latest) return ''
        const t = latest.times[idx] || ''
        const f = (x, n = 2) => Number(x).toFixed(n)
        const out = [
          `<b>${t.slice(0, 2)}:${t.slice(2)}</b>`,
          `价格 ${f(latest.prices[idx])}`,
          `<span style="color:${C.avg}">均价 ${f(latest.avgs[idx])}</span>`,
          `<span style="color:${C.muted}">量 ${fmtVol(latest.vols[idx])} 手</span>`,
          `<span style="color:${C.dif}">DIF ${f(latest.dif[idx], 3)}</span>`,
          `<span style="color:${C.dea}">DEA ${f(latest.dea[idx], 3)}</span>`,
          `<span style="color:${latest.hist[idx] >= 0 ? C.rise : C.fall}">MACD ${f(latest.hist[idx], 3)}</span>`,
        ]
        // ★ 做T 买卖点（对齐 t_trade.check_trigger 开仓口径）
        const tk = latest.tIdx && latest.tIdx[idx]
        if (tk) out.push(`<b style="color:${tk === 'buy' ? C.fall : C.rise}">${tk === 'buy'
          ? '▲ 买点：触及T支撑（正T低吸位）' : '▼ 卖点：触及T阻力（反T高抛位）'}</b>`)
        return out.join('<br/>')
      },
    },
    // 主图（价格/量）在上，MACD 副图在下（容器 h-56 = 224px：主 118 + 副 50 + 间隙/刻度）
    // ★ right 16：末位时间标签（14:59）居中于最后一个刻度，8px 会裁掉一半（2026-11-29 用户反馈）
    grid: [
      { left: 46, right: 16, top: 20, height: 118 },
      { left: 46, right: 16, top: 152, height: 50 },
    ],
    xAxis: [
      {
        type: 'category', gridIndex: 0, data: times, boundaryGap: false,
        axisLine: { show: true, lineStyle: { color: C.grid } }, axisTick: { show: false },
        axisLabel: { show: false }, splitLine: { show: false },
      },
      {
        type: 'category', gridIndex: 1, data: times, boundaryGap: false,
        axisLine: { lineStyle: { color: C.grid } }, axisTick: { show: false },
        axisLabel: {
          color: C.muted, fontSize: 10,
          interval: i => i === 0 || i === times.length - 1 || i % step === 0,
          formatter: t => `${t.slice(0, 2)}:${t.slice(2)}`,
        },
        splitLine: { show: false },
      },
    ],
    yAxis: [
      {
        type: 'value', gridIndex: 0, min: lo - pad, max: hi + pad,
        axisLabel: { color: C.muted, fontSize: 10, formatter: v => Number(v).toFixed(2) },
        splitLine: { lineStyle: { color: C.grid } },
      },
      // ★ 量柱高度：volMax×5 ⇒ 柱顶最多到主图 ~20% 高度（2026-11-29 用户："成交量太靠上了，往下一点"）
      { type: 'value', gridIndex: 0, min: 0, max: volMax * 5, show: false },
      {
        type: 'value', gridIndex: 1, scale: true,
        axisLabel: { color: C.muted, fontSize: 9, formatter: v => Number(v).toFixed(3) },
        splitLine: { lineStyle: { color: C.grid } },
      },
    ],
    series: [
      {
        name: '价格', type: 'line', data: prices, xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, z: 3,
        lineStyle: { color: C.price, width: 1.3 }, itemStyle: { color: C.price },
        areaStyle: { color: 'rgba(88,166,255,0.06)' },
        markLine: { silent: true, symbol: 'none', animation: false, data: lines },
      },
      {
        name: '均价', type: 'line', data: avgs, xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, z: 2,
        lineStyle: { color: C.avg, width: 1 }, itemStyle: { color: C.avg },
      },
      {
        name: '量', type: 'bar', xAxisIndex: 0, yAxisIndex: 1, barWidth: '45%', z: 1,
        data: vols.map((v, i) => ({
          value: v,
          itemStyle: {
            color: prices[i] >= (i > 0 ? prices[i - 1] : prevClose.value)
              ? 'rgba(239,68,68,0.55)' : 'rgba(34,197,94,0.55)',
          },
        })),
      },
      {
        name: 'DIF', type: 'line', xAxisIndex: 1, yAxisIndex: 2, data: macd.dif,
        showSymbol: false, z: 2,
        lineStyle: { color: C.dif, width: 1 }, itemStyle: { color: C.dif },
      },
      {
        name: 'DEA', type: 'line', xAxisIndex: 1, yAxisIndex: 2, data: macd.dea,
        showSymbol: false, z: 2,
        lineStyle: { color: C.dea, width: 1 }, itemStyle: { color: C.dea },
      },
      {
        name: 'MACD', type: 'bar', xAxisIndex: 1, yAxisIndex: 2, barWidth: '45%', z: 1,
        data: macd.hist.map(v => ({
          value: v,
          itemStyle: { color: v >= 0 ? 'rgba(239,68,68,0.75)' : 'rgba(34,197,94,0.75)' },
        })),
      },
      // ★ 做T 买卖点标记：▲买(绿=支撑/低吸) ▼卖(红=阻力/高抛)，带文字标签不歧义
      {
        name: '买卖点', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0, z: 6,
        data: (tPts || []).map(pt => ({
          value: [times[pt.i], pt.price],
          symbol: 'triangle',
          symbolRotate: pt.kind === 'buy' ? 0 : 180,
          symbolSize: 9,
          itemStyle: { color: pt.kind === 'buy' ? C.fall : C.rise },
          label: {
            show: true,
            formatter: pt.kind === 'buy' ? '买' : '卖',
            position: pt.kind === 'buy' ? 'bottom' : 'top',
            fontSize: 9,
            color: pt.kind === 'buy' ? C.fall : C.rise,
          },
        })),
      },
    ],
  }
}

function onResize() { chart?.resize() }

onMounted(() => {
  chart = echarts.init(chartEl.value)
  window.addEventListener('resize', onResize)
  load()
  // 盘中按 intervalMs 自动刷新（收盘后数据不变，不白刷）
  timer = setInterval(() => { if (inTrading()) load() }, props.intervalMs)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})
</script>
