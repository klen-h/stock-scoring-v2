/**
 * 市场状态共享缓存层（2026-12-06，信息架构 H4）
 *
 * 【为什么需要】同一批"市场环境"数据被多页各自全量请求：
 *   `getMarketOverview`    3 页（工作台 / 评分排行 / 数据中心）
 *   `getMarketTemperature` 4 页（工作台 / 评分排行 / 持仓 / 数据中心）
 *   `getFlashDiagnosis`    3 页（工作台 / 快讯监控 / 数据中心）
 * 项目导航 **一律新标签**（App.vue:13-15，2026-10-24 用户明确要求）
 * ⇒ 用户开 3 个标签 = 同一份大盘温度被打 3 次。
 *
 * 【解法】与 `useTTradeSummary` / `useFastQuotes` 同款三层去重：
 *   ① 同标签内 inflight Promise 共享（多组件同时调用只发一次）
 *   ② 同标签内存缓存（TTL 内直接命中）
 *   ③ 跨标签 localStorage 缓存（后打开的标签读先打开的结果）
 *
 * 【用法】把原来 import 的函数**换个名字**即可，调用签名与返回值完全一致：
 *   import { getMarketOverviewCached as getMarketOverview } from '../composables/useMarketSessionState'
 *   const { data } = await getMarketOverview()      // 其余代码零改动
 *
 * ⚠️ 失败不写缓存（避免把故障冻住整个 TTL）；有旧值时返回旧值。
 * ⚠️ TTL 按"数据变化速度"分级，不搞一刀切：
 *    大盘统计 30s（盘中实时变）、温度 60s、LLM 诊断 120s（最贵、最慢）、日历 300s。
 */

import { getMarketOverview, getMarketTemperature, getFlashDiagnosis, getCalendar } from '../api'

const LS_PREFIX = 'qs:mkt:'
const mem = new Map()        // key → { t, d }（同标签内存）
const inflight = new Map()   // key → Promise

function lsGet(key) {
  try {
    const raw = localStorage.getItem(LS_PREFIX + key)
    return raw ? JSON.parse(raw) : null
  } catch { return null }
}
function lsSet(key, val) {
  try {
    const s = JSON.stringify(val)
    // 这三个接口都很小（temperature 实测 91B），超过 300KB 属异常 ⇒ 不缓存
    if (s.length < 300000) localStorage.setItem(LS_PREFIX + key, s)
  } catch { /* 隐私模式/配额满：静默退化 */ }
}

/**
 * 带三层去重的 GET。
 * @param {string} key  缓存键（含参数，如 'diagnosis:1'）
 * @param {Function} fetcher  返回 axios Promise 的函数
 * @param {number} ttl  缓存有效期（毫秒）
 * @returns {Promise<any>} **与直接调用 fetcher 完全相同的返回值**（即 axios response）
 */
export async function cachedGet(key, fetcher, ttl) {
  const now = Date.now()
  // ★★ 只缓存 `resp.data`，**绝不缓存整个 axios response** ——
  //   response 里的 `request` 是 XMLHttpRequest 对象、`config` 含函数，
  //   JSON.stringify 会抛错或产生巨大字符串（曾差点写进 localStorage）。
  const wrap = (d) => ({ data: d, cached: true })

  // ① 同标签 inflight：正在请求就复用（不重复打后端）
  if (inflight.has(key)) return inflight.get(key)

  // ② 同标签内存缓存
  const m = mem.get(key)
  if (m && now - m.t < ttl) return wrap(m.d)

  // ③ 跨标签 localStorage 缓存
  const l = lsGet(key)
  if (l && l.d != null && now - (l.t || 0) < ttl) {
    mem.set(key, { t: l.t, d: l.d })
    return wrap(l.d)
  }

  // ④ 真打后端
  const p = (async () => {
    try {
      const resp = await fetcher()
      const ts = Date.now()
      const d = resp?.data
      mem.set(key, { t: ts, d })
      lsSet(key, { t: ts, d })
      return resp          // 首次调用返回**原始 response**（调用方可能用到 status 等）
    } catch (e) {
      // ★ 失败不写缓存；有旧值就返回旧值（页面数字不清空）
      if (m) return wrap(m.d)
      if (l && l.d != null) return wrap(l.d)
      throw e
    } finally {
      inflight.delete(key)
    }
  })()
  inflight.set(key, p)
  return p
}

// ── 包装后的同名函数（签名/返回值与 api 层完全一致，页面只换 import） ──────────

/** 全市场概览（指数/涨跌家数/成交额）。TTL 30s —— 盘中每时每刻在变。 */
export const getMarketOverviewCached = () =>
  cachedGet('overview', () => getMarketOverview(), 30000)

/** 市场温度/情绪。TTL 60s —— 实测响应仅 91B，但后端有缓存，前端再挡一层。 */
export const getMarketTemperatureCached = () =>
  cachedGet('temperature', () => getMarketTemperature(), 60000)

/** 最新 LLM 诊断。TTL 120s —— 最贵最慢的一类，短时间内重复拉纯浪费。 */
export const getFlashDiagnosisCached = (params = {}) =>
  cachedGet(`diagnosis:${JSON.stringify(params)}`,
            () => getFlashDiagnosis(params), 120000)

/** 财经日历。TTL 300s —— 未来事件，几分钟内不会变。 */
export const getCalendarCached = (params = {}) =>
  cachedGet(`calendar:${JSON.stringify(params)}`,
            () => getCalendar(params), 300000)

/** 清空（调试用；也便于"强制刷新"按钮） */
export function clearMarketSessionCache() {
  mem.clear()
  try {
    Object.keys(localStorage)
      .filter(k => k.startsWith(LS_PREFIX))
      .forEach(k => localStorage.removeItem(k))
  } catch { /* ignore */ }
}
