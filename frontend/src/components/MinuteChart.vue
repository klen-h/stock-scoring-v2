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
      <!-- ★ 高度 224→280（+1/4，2026-11-29 用户需求）；图例/日期/▲买▼卖 全部内嵌图表内（echarts legend + graphic） -->
      <div ref="chartEl" class="w-full h-[280px]"></div>
      <div v-if="err" class="absolute inset-0 flex items-center justify-center gap-2 text-[11px] text-fall bg-card/80">
        <span>{{ err }}</span>
        <button @click="load"
          class="px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
          ↻ 重试
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { txCode } from '../composables/displayMeta'

const props = defineProps({
  code: { type: [String, Number], required: true },
  resistance: { type: Number, default: null },   // 关键位从盯盘卡传入（后端口径：阻力=昨收）
  support: { type: Number, default: null },
  // ★ 做T 预案（t_plans 最新一批 feasible）：{support, resistance, atr, plan_date...}
  //   传入 ⇒ 图上画 T支撑/T阻力点线 + 分时线上的买/卖点标记；不传 ⇒ 纯盯盘口径
  tPlan: { type: Object, default: null },
  // ★★ 2026-12-26（用户："分时图加多一个该股的已经发生的买卖做t点位标识"）：
  //   该股**已真实发生**的建仓/清仓/做T成交 [{ts, price, kind, label, shares, pnl}]，
  //   来自 t_trade_exec.timeline（extras.trade_points）。与 tPlan 的"预案推算买卖点"区分：
  //   实点=已成交（菱形/方形 + 建/清/T买/T卖），预案=待触发（▲买/▼卖三角形）。
  tradePoints: { type: Array, default: () => [] },
  // ★ 2026-11-29（用户接受"顺势过滤"建议）：市况偏置（进攻=只认向上信号 / 防御·偏空=只认向下 /
  //   震荡=双向）—— 数据来自 WatchRadarView 的 /strategies/market/regime
  regime: { type: String, default: '—' },
  // ★ 2026-11-29：默认 15s → **30s**。价格已由 `/watch-radar/quotes`（3 秒级快照批量）
  //   接管；分时是分钟粒度，10s 刷也不会多一个点，30s 足够且省额度。
  intervalMs: { type: Number, default: 30000 },
  // ★★ 2026-11-29：**错峰启动**。N 张卡同时挂载 ⇒ N 个 setInterval 同一时刻触发
  //   ⇒ 瞬时并发 N 个请求（比均匀分布更容易触发上游限流）。
  //   由父组件按卡片序号传入 0 / T / 2T …，把 N 个请求均匀摊在一个周期内，
  //   瞬时并发降到 1，**总频率不变**。
  delayMs: { type: Number, default: 0 },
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
let startTimer = null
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
    const url = `https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=${tx}`
    // ★ 瞬时失败（网络抖动/上游软限流——200 但空体/非 JSON）重试一次。
    //   JSON 解析失败也要重试：腾讯软限流时返回 200 + 空/错误体，"接口成功"≠"数据可用"。
    let j
    try {
      const resp = await fetch(url)
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      try { j = await resp.json() } catch { throw new Error('响应体非 JSON（疑似限流空响应）') }
    } catch (e) {
      await new Promise(r => setTimeout(r, 800))
      const resp2 = await fetch(url)
      if (!resp2.ok) throw new Error(`HTTP ${resp2.status}`)
      try { j = await resp2.json() } catch { throw new Error('响应体非 JSON（疑似限流空响应）') }
    }
    const node = j?.data?.[tx]
    const rows = (node?.data?.data || []).map(r => String(r).trim().split(/\s+/))
    const qt = node?.qt?.[tx] || []
    // ★ 数据时点（2026-11-29 用户："不需要年，补上时分秒"）：qt[30] = YYYYMMDDHHMMSS
    //   ⇒ 显示 `1127 16:14:54`；qt[30] 缺失时退回 data.date（仅 MMDD）
    const ts30 = String(qt[30] || '').replace(/\D/g, '')
    const ddRaw = String(node?.data?.date || '')
    dataDate.value = ts30.length >= 14
      ? `${ts30.slice(4, 8)} ${ts30.slice(8, 10)}:${ts30.slice(10, 12)}:${ts30.slice(12, 14)}`
      : (ddRaw ? ddRaw.slice(4, 8) : '')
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
    const tPtsAll = calcTPoints(prices, props.tPlan)
    // ★ 市况过滤判定（★ 必须定义在所有使用之前 —— 曾因 TDZ 报
    //   "Cannot access 'regimeAllows' before initialization"，被 catch 吃成"加载失败"）
    //   ⚠️ VWAP 斜率过滤曾试过并移除：买点发生在价格探至 T支撑时，那一刻 VWAP 斜率
    //      多为下行 ⇒ 全部被误标灰色（2026-11-29 用户反馈）。VWAP 已画在图上，肉眼可判。
    const regime = props.regime || '—'
    const regimeAllows = (k) => {
      if (regime === '进攻') return k === 'up'
      if (regime === '防御' || regime.includes('偏空')) return k === 'dn'
      return true
    }
    // ★ 异动检测（全部**相对自身波动**归一 —— 大小票的异动逻辑必须不同）：
    //   量能异动：分钟量 ≥ 5×当日均量（倍数随体量缩放）
    //   急拉/急跌：5 分钟累计涨跌 ≥ max(0.5%, 3×当日分钟σ)（σ 自归一；绝对下限防死股噪声）
    const volMean = vols.reduce((a, b) => a + b, 0) / Math.max(1, vols.length)
    const volOdd = new Set(vols.map((v, i) => (volMean > 0 && v >= volMean * 5) ? i : -1).filter(i => i >= 0))
    let sq = 0, cnt = 0
    for (let i = 1; i < prices.length; i++) {
      const r = prices[i - 1] > 0 ? prices[i] / prices[i - 1] - 1 : 0
      sq += r * r; cnt++
    }
    const sigma = cnt ? Math.sqrt(sq / cnt) : 0
    const rushTh = Math.max(0.005, sigma * 3)
    // ★ 有效异动判定（三分制，2026-11-29 用户："如何判定异动是有效异动"）——
    //   ① 量价共振：异动窗口(5分钟)累计量 ≥ 3×分钟均量×5（价格动了量没动 = 薄盘假动）
    //   ② 持续性：5 分钟后仍保留 ≥50% 涨跌（立即全回吐 = 试盘/对倒；末端不足 5 分钟 = 待确认 0.5）
    //   ③ 关键位：异动点贴近昨收/VWAP/阻力/支撑/T位 ±0.3%（位上异动才有意义）
    //   score ≥1.5 → 实心标；0.5~1.5 → 空心弱标；<0.5 → 不标（噪声）
    const keyLevels = [prevClose.value, props.resistance, props.support,
      Number(props.tPlan?.support), Number(props.tPlan?.resistance)].filter(Number.isFinite)
    const nearKey = (i) => {
      const p = prices[i]
      const cand = [...keyLevels, avgs[i]].filter(Number.isFinite)
      return cand.some(lv => Math.abs(p / lv - 1) <= 0.003) ? 1 : 0
    }
    const rushMap = {}
    for (let i = 5; i < prices.length; i++) {
      if (prices[i - 5] <= 0) continue
      const r5 = prices[i] / prices[i - 5] - 1
      const k = r5 >= rushTh ? 'up' : (r5 <= -rushTh ? 'dn' : null)
      if (!k) continue
      let v5 = 0
      for (let j = Math.max(0, i - 4); j <= i; j++) v5 += vols[j] || 0
      const volRes = volMean > 0 && v5 >= volMean * 15 ? 1 : 0
      let persist = 0.5
      if (i + 5 < prices.length) {
        const total = prices[i] - prices[i - 5]
        persist = Math.abs(total) > 0 && (prices[i + 5] - prices[i - 5]) / total >= 0.5 ? 1 : 0
      }
      const key = nearKey(i)
      const tags = [volRes ? '量价' : '', persist === 1 ? '持续' : '', key ? '关键位' : ''].filter(Boolean).join('·')
      rushMap[i] = { k, score: volRes + persist + key, tag: tags || '单一信号' }
    }
    // 市况过滤（急拉急跌为纯展示层 ⇒ 逆市况直接剔除）
    for (const i of Object.keys(rushMap)) {
      if (!regimeAllows(rushMap[i].k)) delete rushMap[i]
    }
    // ★ 盯盘口径 突破/跌破点：越过 阻力(昨收)/支撑(近5日低) 的分钟 —— 信号触发的"何时"可视化
    // ★★ 2026-11-29（用户接受"提高判断成功率"建议）：两层过滤提高信号置信度 ——
    //   ① VWAP 偏置：均价线(VWAP) 30 分钟斜率定日内多空（上行=只认向上信号，下行=只认向下）。
    //     用斜率而非瞬时价格位 —— 瞬时位在每个低吸点都会翻到 VWAP 下方，会把正经买点全杀掉。
    //   ② 市况偏置：进攻=只认向上 / 防御·阴跌=只认向下 / 震荡=双向（props.regime）。
    //   应用分级：突破/跌破/急拉急跌（纯展示层）⇒ 不满足**不显示**；
    //     做T 买卖点（镜像后端触发位）⇒ 降级为灰色空心（仍可见，tooltip 标注降权原因）。
    //   （vwapBias/regimeAllows 判定函数已上移至 load() 开头 —— 全部使用点之前，修复 TDZ）
    // 做T 买卖点：逆市况 ⇒ 降级 weak（灰色空心仍显示 —— 它镜像后端触发位，不能凭空消失）
    const tPts = tPtsAll.map(pt => {
      const k = pt.kind === 'buy' ? 'up' : 'dn'
      return { ...pt, weak: !regimeAllows(k) }
    })
    const tPtsWeak = new Set(tPts.filter(pt => pt.weak).map(pt => pt.i))
    const tIdx = {}
    for (const pt of tPts) tIdx[pt.i] = pt.kind
    const crossUps = calcCrossings(prices, props.resistance, 'up')
      .filter(c => regimeAllows('up'))
    const crossDowns = calcCrossings(prices, props.support, 'down')
      .filter(c => regimeAllows('dn'))
    // ★ 校准闭环（④）：每类已显示标记的"后 30 分钟"方向胜率 —— 分类型积累样本，
    //   让阈值从"未回测仅供观察"走向有数据依据（图形右上角一行展示）。
    const calib = {}
    const addCalib = (cls, i) => {
      const h = Math.min(i + 30, prices.length - 1)
      if (i + 30 > prices.length - 1) return           // 末端不足 30 分钟 ⇒ 待确认，不进统计
      if (!Number.isFinite(prices[i]) || !Number.isFinite(prices[h])) return
      const fwd = prices[h] / prices[i] - 1
      const c = (calib[cls] = calib[cls] || { n: 0, w: 0 })
      c.n++
      const upBet = cls === '买' || cls === '突' || cls === '拉'
      if (upBet ? fwd > 0 : fwd < 0) c.w++
    }
    // 校准统计的是**实际显示**的标记（强+弱降级都算样本）
    for (const pt of tPts) addCalib(pt.kind === 'buy' ? '买' : '卖', pt.i)
    for (const c of crossUps) addCalib('突', c.i)
    for (const c of crossDowns) addCalib('破', c.i)
    for (const [i, it] of Object.entries(rushMap)) addCalib(it.k === 'up' ? '拉' : '跌', Number(i))
    // ★★ 时间轴固定为全天骨架（0930-1130 + 1300-1500 共 242 槽）——
    //   盘中数据从左侧逐分钟填充、右侧留白待开 ⇒ 图形宽度不随分钟数变化
    //   （2026-11-29 用户："不要出现宽度随时间变大这样的 bug"）。
    //   数据在骨架内连续（0930 起顺序填充）⇒ 尾部补 NaN/0 即可（无中间空洞）。
    //   ⚠️ 异动/买卖点的索引 = 真实数据条索引，先算后补 —— 补位不影响已有索引。
    const skeleton = daySlots()
    const have = new Set(times)
    for (const t of skeleton) {
      if (have.has(t)) continue
      times.push(t); prices.push(NaN); avgs.push(NaN)
      vols.push(0); amounts.push(0)
      macd.dif.push(NaN); macd.dea.push(NaN); macd.hist.push(NaN)
    }
    // ★★ 2026-12-26：已发生的买卖/做T点位 → 分时图实点标识（与预案 ▲买/▼卖 区分）
    const dayStr = ts30.length >= 8
      ? `${ts30.slice(0, 4)}-${ts30.slice(4, 6)}-${ts30.slice(6, 8)}` : ''
    const tradeMarks = calcTradeMarks(props.tradePoints, times, dayStr)
    const tradeIdx = {}
    for (const m of tradeMarks) (tradeIdx[m.i] = tradeIdx[m.i] || []).push(m)
    const optsMarks = { crossUps, crossDowns, volOdd, volMean, rushMap, calib, tradeMarks }
    latest = { times, prices, avgs, vols, dif: macd.dif, dea: macd.dea, hist: macd.hist, tIdx,
               volMean, volOdd, rushMap, tPtsWeak, tradeIdx, dayStr, tPts, optsMarks }
    err.value = ''
    chart?.setOption(buildOption(times, prices, avgs, vols, macd, tPts, optsMarks), true)
  } catch (e) {
    latest = null
    // ★ 真实错误直达 UI/console（2026-11-29 用户："接口是成功的，是不是没赋值成功"）
    //   —— 笼统文案掩盖了"200 但空体/非 JSON"这类软限流的真实成因
    console.warn('[minute] load failed:', e)
    err.value = e?.message === '无分时数据'
      ? '该标的无分时数据（腾讯分时仅覆盖沪深A股）'
      : `分时加载失败：${e?.message || '未知错误'}（↻ 重试）`
    chart?.clear()
  } finally {
    loading = false
    chart?.hideLoading()
  }
}

// ★★ 2026-12-26：已发生的买卖/做T点位 → 分时图散点标记。
//   仅标**当日**（与分时数据同一自然日）且落在分时时间轴上的成交；历史成交不混进当日分时。
//   kind: sim_open 建仓 / sim_close 清仓 / t_open T开 / t_close T平；
//   买侧（sim_open / 反T的 t_open / 正T的 t_close）绿色，卖侧红色。
function calcTradeMarks(points, times, dayStr) {
  if (!Array.isArray(points) || !points.length || !times?.length) return []
  const idxOf = new Map(times.map((t, i) => [t, i]))
  const out = []
  for (const p of points) {
    const ts = String(p.ts || '')
    const px = Number(p.price)
    const kind = String(p.kind || '')
    if (!Number.isFinite(px) || px <= 0 || !ts) continue
    // 只取当日（ts 前 10 位 YYYY-MM-DD == 分时数据日）
    const d = ts.slice(0, 10)
    if (dayStr && d !== dayStr) continue
    const hhmm = ts.slice(11, 16).replace(':', '')
    const i = idxOf.get(hhmm)
    if (i == null) continue
    const isBuy = p.side === 'buy' || kind === 'sim_open'
    const isSell = p.side === 'sell' || kind === 'sim_close'
    const short = kind === 'sim_open' ? '建'
      : kind === 'sim_close' ? '清'
      : isBuy ? 'T买' : 'T卖'
    out.push({ i, price: px, kind, label: p.label || '', short,
               isBuy: !!isBuy, isSell: !!isSell, shares: p.shares, pnl: p.pnl, ts })
  }
  return out
}

// 全天分钟槽位骨架（0930-1130 + 1300-1500 共 242 槽）—— 时间轴固定宽度的唯一来源。
// 午休（1131-1259）不占槽位：两段相邻拼合，与全市场分时图口径一致。
function daySlots() {
  const fmt = (m) => String(Math.floor(m / 60)).padStart(2, '0') + String(m % 60).padStart(2, '0')
  const out = []
  for (let m = 570; m <= 690; m++) out.push(fmt(m))   // 09:30-11:30
  for (let m = 780; m <= 900; m++) out.push(fmt(m))   // 13:00-15:00
  return out
}

// ★ 盯盘口径 穿越检测：价格自下而上穿 阻力（突破）/ 自上而下穿 支撑（跌破）的分钟。
//   防刷屏：同类穿越最小间隔 30 分钟（贴着关键位来回抖不重复标，与 calcTPoints 同一思路）。
function calcCrossings(prices, level, dir) {
  const lv = Number(level)
  if (!Number.isFinite(lv) || lv <= 0) return []
  const out = []
  let above = null
  let lastMark = -30
  for (let i = 0; i < prices.length; i++) {
    const p = prices[i]
    if (!Number.isFinite(p) || p <= 0) continue
    const nowAbove = p > lv
    if (above !== null && nowAbove !== above && (dir === 'up') === nowAbove
        && i - lastMark >= 30) {
      out.push({ i, price: p })
      lastMark = i
    }
    above = nowAbove
  }
  return out
}

function buildOption(times, prices, avgs, vols, macd, tPts, marks) {
  marks = marks || {}
  const tradeMarks = marks.tradeMarks || []
  const pc = prevClose.value
  // 主图 y 轴范围把关键位一起框进来 —— 阻力/支撑画出来了才有对照意义（含做T预案的 T支撑/T阻力）
  //
  // ★★ 2026-12-02（用户："个股盯盘有些突破大涨后就没看到阻力位，是离得比较远吗？比如 002164"）：
  //   **真因不是"离得远"，是 y 轴被 support 撑开、整张图被压扁。**
  //   实测 002164 连续 4 个涨停后：近 5 日低 support=20.12，而现价 25.60（差 27%），
  //   下面这行把 support **无条件**算进 `all` ⇒ y 轴 20.12~26.79（33% 跨度），
  //   当日分时实际只波动 7.7% ⇒ **分时线被压成一条窄带**，阻力线自然挤得看不出来。
  //   ⇒ 改为：**y 轴以当日价格为主**，关键位只在「离当日价格 ±8% 内」才纳入坐标轴；
  //     超出的不撑大坐标轴（ECharts 会裁掉超出范围的线 ⇒ 视觉上不显示，
  //     但卡片上的阻力数值和「已突破」标记仍然准确 —— 那是独立渲染的）。
  //   ⚠️ `pc`（昨收）**不过滤**：它是涨跌幅零轴，必须始终可见（涨停时也只差 10%）。
  const KEY_NEAR_PCT = 0.08
  const _priceArr = [...prices, ...avgs].filter(Number.isFinite)
  const _pLo = _priceArr.length ? Math.min(..._priceArr) : pc
  const _pHi = _priceArr.length ? Math.max(..._priceArr) : pc
  const _nearKey = (v) => {
    const n = Number(v)
    return Number.isFinite(n) && _pLo > 0 &&
      n >= _pLo * (1 - KEY_NEAR_PCT) && n <= _pHi * (1 + KEY_NEAR_PCT)
  }
  const _keyArr = [props.resistance, props.support,
    Number(props.tPlan?.support), Number(props.tPlan?.resistance)].filter(_nearKey)
  const all = [..._priceArr, pc, ..._keyArr].filter(Number.isFinite)
  const lo = Math.min(...all), hi = Math.max(...all)
  const pad = (hi - lo) * 0.08 || hi * 0.01
  const volMax = Math.max(1, ...vols)
  // ★ 右轴 = 涨跌幅%（通达信/东财形态）：pct 与价格线性同刻度（昨收=0%），
  //   两轴 min/max 同比例 + splitNumber 相同 ⇒ 刻度线左右对齐（2026-11-29 用户需求）
  const pcOk = Number.isFinite(pc) && pc > 0
  const pctOf = (p) => (p / pc - 1) * 100
  const pctMin = pcOk ? pctOf(lo - pad) : 0
  const pctMax = pcOk ? pctOf(hi + pad) : 1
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
  // ★★★ 2026-12-05（用户："分时加载失败：Cannot read properties of null (reading 'toFixed')"）：
  //   `props.resistance`/`props.support` 默认 **null**（详情页只传 code），
  //   旧代码直接 `props.resistance.toFixed(2)` ⇒ null.toFixed 抛错 ⇒ 整张分时图挂掉。
  //   `addLine()` 内部本就用 `Number.isFinite(v)` 跳过无效值 —— 这里补一个**安全的**
  //   标签格式化：只在有限数时保留 2 位，否则给 '—'（该行会被 addLine 跳过，标签不显示）。
  const _f2 = (v) => Number.isFinite(v) ? Number(v).toFixed(2) : '—'
  addLine(pc, `昨收 ${_f2(pc)}`, C.muted, 'insideStartTop')
  addLine(props.resistance, `阻力 ${_f2(props.resistance)}`, C.rise, 'insideEndTop')
  addLine(props.support, `支撑 ${_f2(props.support)}`, C.fall, 'insideEndBottom')
  // ★ 做T预案的支撑/阻力（点线 + T 前缀，区别于盯盘口径的虚线）—— 买卖点标记就落在这两条线上
  if (props.tPlan) {
    const tpS = Number(props.tPlan.support), tpR = Number(props.tPlan.resistance)
    addLine(tpS, `T支撑 ${_f2(tpS)}`, C.fall, 'insideStartBottom', 'dotted')
    addLine(tpR, `T阻力 ${_f2(tpR)}`, C.rise, 'insideStartTop', 'dotted')
  }
  // ★ 校准行文本：每类已显示标记的后30分钟方向胜率（w/n；样本=本日已显示标记）
  const calibText = (() => {
    const c = marks.calib || {}
    const parts = ['买', '卖', '突', '破', '拉', '跌']
      .filter(k => c[k] && c[k].n)
      .map(k => `${k} ${c[k].w}/${c[k].n}`)
    return parts.length ? `校准(后30分): ${parts.join(' · ')}` : ''
  })()
  const step = Math.max(1, Math.floor(times.length / 4))
  return {
    backgroundColor: 'transparent',
    animation: false,
    // ★ 图例内嵌图内（2026-11-29 用户："提示文字放在图标里"；后调整至底部）：
    //   价格/均价/DIF/DEA/MACD + ▲买/▼卖（买卖点 series 并入图例，三角形图标）。
    //   ⚠ 原 graphic 文本（▲买/▼卖/时点）已删 —— 与 MACD 的 x 轴时间标签重叠（用户截图反馈）；
    //     数据时点仍在 load() 里解析（dataDate），如需展示可挂到卡片头部。
    legend: {
      data: ['价格', '均价', 'DIF', 'DEA', 'MACD', '▲买/▼卖',
        ...(tradeMarks.length ? ['◆已成交'] : [])],
      bottom: 0, left: 46, itemWidth: 12, itemHeight: 6, itemGap: 8,
      textStyle: { color: C.muted, fontSize: 10 },
    },
    // ★ 校准行（左上，④ 建议落地）：每类已显示标记的"后30分钟"方向胜率 —— 分类型积累样本，
    //   让阈值从"未回测仅供观察"走向有数据依据（样本=本日已显示的标记；末端不足30分钟不计）。
    //   ⚠ 放左上：右上角是涨跌幅轴 +max 标签的位置，放右上会重叠（用户截图反馈）
    graphic: [
      { type: 'text', left: 46, top: 3,
        style: { text: calibText, fill: C.muted, font: '9px sans-serif' } },
    ],
    // ★ 滚动缩放（2026-11-29 用户需求）：滚轮缩放 / 拖拽平移，主图+MACD 两 grid 联动；
    //   filterMode none ⇒ 缩放不重算 y 轴上下文（涨跌幅%右轴与价格轴的对齐关系保持不变）
    dataZoom: [{ type: 'inside', xAxisIndex: [0, 1], filterMode: 'none' }],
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
        // 未来槽位（盘中右侧留白）：无数据 ⇒ 空 tooltip（时间轴骨架是全天 242 槽）
        if (latest.prices[idx] == null) return ''
        const t = latest.times[idx] || ''
        const f = (x, n = 2) => Number(x).toFixed(n)
        const pctRow = (pcOk && Number.isFinite(latest.prices[idx])) ? (() => {
          const pv = pctOf(latest.prices[idx])
          return `<span style="color:${C.muted}">涨跌幅 </span><b style="color:${pv >= 0 ? C.rise : C.fall}">${(pv >= 0 ? '+' : '') + pv.toFixed(2)}%</b>`
        })() : null
        const out = [
          `<b>${t.slice(0, 2)}:${t.slice(2)}</b>`,
          `价格 ${f(latest.prices[idx])}`,
          ...(pctRow ? [pctRow] : []),
          `<span style="color:${C.avg}">均价 ${f(latest.avgs[idx])}</span>`,
          `<span style="color:${C.muted}">量 ${fmtVol(latest.vols[idx])} 手</span>`,
          `<span style="color:${C.dif}">DIF ${f(latest.dif[idx], 3)}</span>`,
          `<span style="color:${C.dea}">DEA ${f(latest.dea[idx], 3)}</span>`,
          `<span style="color:${latest.hist[idx] >= 0 ? C.rise : C.fall}">MACD ${f(latest.hist[idx], 3)}</span>`,
        ]
        // ★ 异动标注（与图上标记同源）：量能异动 + 急拉/急跌
        if (latest.volOdd && latest.volOdd.has(idx)) {
          const r = latest.volMean > 0 ? (latest.vols[idx] / latest.volMean).toFixed(1) : '—'
          out.push(`<span style="color:${C.avg}">⚡ 量异动 ${fmtVol(latest.vols[idx])} 手（${r}× 均量）</span>`)
        }
        const rk = latest.rushMap && latest.rushMap[idx]
        if (rk && idx >= 5 && latest.prices[idx - 5] > 0) {
          const r5 = (latest.prices[idx] / latest.prices[idx - 5] - 1) * 100
          const eff = rk.tag && rk.tag !== '单一信号' ? `（有效：${rk.tag}）` : '（单一信号，弱）'
          out.push(`<b style="color:${rk.k === 'up' ? C.rise : C.fall}">⚡ 5分钟${rk.k === 'up' ? '急拉' : '急跌'} ${(r5 >= 0 ? '+' : '') + r5.toFixed(2)}%</b><span style="color:${C.muted}">${eff}</span>`)
        }
        // ★ 做T 买卖点（对齐 t_trade.check_trigger 开仓口径）；weak = 逆 VWAP 偏置/逆市况 ⇒ 降权标注
        const tk = latest.tIdx && latest.tIdx[idx]
        if (tk) out.push(`<b style="color:${tk === 'buy' ? C.fall : C.rise}">${tk === 'buy'
          ? '▲ 买点：触及T支撑（正T低吸位）' : '▼ 卖点：触及T阻力（反T高抛位）'}</b>`)
        if (latest.tPtsWeak && latest.tPtsWeak.has(idx)) {
          out.push(`<span style="color:${C.muted}">（降权：逆VWAP偏置/逆市况）</span>`)
        }
        // ★★ 2026-12-26：已发生的买卖/做T成交（实点，与预案推算区分）
        const tms = latest.tradeIdx && latest.tradeIdx[idx]
        if (tms && tms.length) {
          for (const m of tms) {
            const col = m.isBuy ? C.fall : C.rise
            const pnl = m.pnl != null ? ` 盈亏${m.pnl >= 0 ? '+' : ''}${Number(m.pnl).toFixed(0)}元` : ''
            out.push(`<b style="color:${col}">◆ 已成交 ${m.short}（${m.label}）${Number(m.price).toFixed(2)} × ${m.shares || '—'}股${pnl}</b>`)
          }
        }
        return out.join('<br/>')
      },
    },
    // 主图（价格/量）在上，MACD 副图在下（容器 h-[280px] = 224×1.25：图例 14 + 主 148 + 副 62）
    // ★ right 52：右侧要让出「涨跌幅%」轴标签的位置；left 46 同理（价格标签）
    grid: [
      { left: 46, right: 52, top: 14, height: 160 },
      { left: 46, right: 52, top: 174, height: 62 },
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
        type: 'value', gridIndex: 0, min: lo - pad, max: hi + pad, splitNumber: 5,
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
      // ★ 涨跌幅% 右轴：与价格轴同一线性刻度（昨收=0%），标签红涨绿跌（通达信/东财形态）
      {
        type: 'value', gridIndex: 0, position: 'right',
        min: pctMin, max: pctMax, splitNumber: 5,
        axisLine: { show: false }, axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: {
          fontSize: 10,
          formatter: v => {
            const n = Number(v), s = (n > 0 ? '+' : '') + n.toFixed(2)
            return n > 0 ? '{r|' + s + '%}' : n < 0 ? '{g|' + s + '%}' : '{m|' + s + '%}'
          },
          rich: {
            r: { color: C.rise, fontSize: 10 },
            g: { color: C.fall, fontSize: 10 },
            m: { color: C.muted, fontSize: 10 },
          },
        },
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
        data: vols.map((v, i) => {
          // ★ 量能异动（≥5×当日均量，相对自身波动归一）⇒ 量柱琥珀色高亮 + tooltip 标注
          const odd = marks.volOdd && marks.volOdd.has(i)
          return {
            value: v,
            itemStyle: {
              color: odd ? 'rgba(251,191,36,0.85)'
                : prices[i] >= (i > 0 ? prices[i - 1] : prevClose.value)
                  ? 'rgba(239,68,68,0.55)' : 'rgba(34,197,94,0.55)',
            },
          }
        }),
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
        name: '▲买/▼卖', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0, z: 6,
        symbol: 'triangle', symbolSize: 11,
        data: (tPts || []).map(pt => ({
          value: [times[pt.i], pt.price],
          symbol: 'triangle',
          symbolRotate: pt.kind === 'buy' ? 0 : 180,
          symbolSize: 11,
          // ★★ 2026-12-02（用户："买标识是灰色的还是空心，不仔细看都发现不了，
          //   改为绿色实心绿色字体"）：
          //   原来 weak（逆 VWAP 偏置/逆市况）用 `transparent + 灰边框 + 灰字`，
          //   实测在分时图上几乎看不见 —— 用户根本不知道这里有过一个买点。
          //   ⇒ 改成 **半透明实心 + 正常色字**：
          //      · 实心不透明 = 顺市况（可靠）
          //      · 实心半透明 = 逆市况（降权，但**看得见**）
          //   保留降权语义，但不再"藏起来"。tooltip 里仍有降权原因说明。
          itemStyle: pt.weak
            ? { color: (pt.kind === 'buy' ? C.fall : C.rise),
                opacity: 0.45,
                borderColor: (pt.kind === 'buy' ? C.fall : C.rise),
                borderWidth: 1 }
            : { color: (pt.kind === 'buy' ? C.fall : C.rise) },
          label: {
            show: true,
            formatter: pt.kind === 'buy' ? '买' : '卖',
            position: pt.kind === 'buy' ? 'bottom' : 'top',
            fontSize: 10,
            fontWeight: 'bold',
            // 字一律用正常色（绿买/红卖），不再因 weak 变灰
            color: (pt.kind === 'buy' ? C.fall : C.rise),
          },
        })),
      },
      // ★★ 2026-12-26：已发生的买卖/做T成交（实心菱形 + 建/清/T买/T卖 字标，z 最高）——
      //   与「预案推算 ▲买/▼卖」(三角形) 视觉区分：本系列是**真实已成交**的点位。
      {
        name: '◆已成交', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0, z: 8,
        symbol: 'diamond', symbolSize: 14,
        data: (tradeMarks || []).map(m => {
          const col = m.isBuy ? C.fall : C.rise
          return {
            value: [times[m.i], m.price],
            symbol: 'diamond', symbolSize: 14,
            itemStyle: { color: col, borderColor: '#fff', borderWidth: 1 },
            label: {
              show: true, formatter: m.short, position: 'top',
              fontSize: 9, fontWeight: 'bold', color: col,
            },
          }
        }),
      },
      // ★ 盯盘口径 突破/跌破点（空心菱形）：红=向上突破阻力(昨收)、绿=向下跌破支撑(近5日低)
      //   —— 卡片上的突破/跌破信号（60s 扫描判定）"何时发生"落到图上，复盘信号与走势对齐
      {
        name: '突破/跌破', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0, z: 5,
        data: [
          ...((marks.crossUps || []).map(c => ({
            value: [times[c.i], c.price], symbol: 'diamond', symbolSize: 8,
            itemStyle: { color: 'rgba(239,68,68,0.15)', borderColor: C.rise, borderWidth: 1.2 },
            label: { show: true, formatter: '突', position: 'top', fontSize: 9, color: C.rise },
          }))),
          ...((marks.crossDowns || []).map(c => ({
            value: [times[c.i], c.price], symbol: 'diamond', symbolSize: 8,
            itemStyle: { color: 'rgba(34,197,94,0.15)', borderColor: C.fall, borderWidth: 1.2 },
            label: { show: true, formatter: '破', position: 'bottom', fontSize: 9, color: C.fall },
          }))),
        ],
      },
      // ★ 急拉/急跌（有效异动分档：量价共振+持续性+关键位 三分制）
      //   ≥1.5 → 实心圆（有效异动）；0.5~1.5 → 空心圆（单一信号，弱存在感）；<0.5 → 不显示
      {
        name: '急拉急跌', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0, z: 4, symbolSize: 7,
        data: Object.entries(marks.rushMap || {})
          .filter(([i, v]) => v.score >= 0.5)
          .map(([i, v]) => ({
            value: [times[Number(i)], prices[Number(i)]],
            itemStyle: v.score >= 1.5
              ? { color: v.k === 'up' ? 'rgba(239,68,68,0.5)' : 'rgba(34,197,94,0.5)' }
              : { color: 'transparent', borderColor: v.k === 'up' ? C.rise : C.fall, borderWidth: 1.2 },
          })),
      },
    ],
  }
}

function onResize() { chart?.resize() }

onMounted(() => {
  chart = echarts.init(chartEl.value)
  window.addEventListener('resize', onResize)
  // ★★ 2026-11-29：错峰启动 —— 等 delayMs 再首拉 + 起定时器。
  //   N 张卡同时挂载时，若立刻各自 setInterval，会在同一秒打出 N 个请求；
  //   父组件按序号把 delay 摊开（0/T/2T…），瞬时并发降到 1，总频率不变。
  startTimer = setTimeout(() => {
    load()
    // 盘中按 intervalMs 自动刷新（收盘后数据不变，不白刷）
    timer = setInterval(() => { if (inTrading()) load() }, props.intervalMs)
  }, Math.max(0, props.delayMs))
})
// 只数变化 ⇒ 父组件会改 intervalMs ⇒ 重建定时器（不必重新首拉）
watch(() => props.intervalMs, (v) => {
  if (!timer) return
  clearInterval(timer)
  timer = setInterval(() => { if (inTrading()) load() }, v)
})
// ★★ 2026-12-26：extras.trade_points 通常比分时晚到 ⇒ 到达后仅局部刷新「◆已成交」系列，
//   不重新拉分时（省请求）。无分时数据（latest 为空）时等 load() 自然带上。
watch(() => props.tradePoints, (pts) => {
  if (!chart || !latest) return
  const marks = calcTradeMarks(pts, latest.times, latest.dayStr || null)
  const idx = {}
  for (const m of marks) (idx[m.i] = idx[m.i] || []).push(m)
  latest.tradeIdx = idx
  const om = { ...(latest.optsMarks || {}), tradeMarks: marks }
  latest.optsMarks = om
  // 用完整 option 重建（零额外请求）—— 避免局部 setOption 按 series 下标覆盖价格线
  chart.setOption(buildOption(latest.times, latest.prices, latest.avgs, latest.vols,
    { dif: latest.dif, dea: latest.dea, hist: latest.hist }, latest.tPts, om), true)
})
onBeforeUnmount(() => {
  if (startTimer) clearTimeout(startTimer)
  if (timer) clearInterval(timer)
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})
</script>
