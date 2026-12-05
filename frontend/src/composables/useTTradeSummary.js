/**
 * 做T汇总的**共享缓存层**（2026-12-05，信息架构 P1）
 *
 * 【为什么需要】`/t-trade/summary` 单次要 90s 超时预算，却被三个页面各自全量请求：
 *   Workbench.vue / TTrade.vue / WatchRadarView.vue
 * 本项目所有导航都是 `target="_blank"`（App.vue），用户常态同时开多个标签
 * ⇒ 同一份 summary 被打 3 次，慢请求成倍放大。
 *
 * 【解法】与 `useFastQuotes` 同款两层去重：
 *   ① 同标签内：多个订阅者共享一次 inflight Promise（组件 A/B/C 同时挂载只打一次）
 *   ② 跨标签：localStorage 短 TTL 缓存（默认 30s），标签 B 直接读标签 A 的结果
 *   ③ 隐私模式/配额满：localStorage 读写全部 try/catch ⇒ 退化为各标签自取，功能不受影响
 *
 * 用法：
 *   const { data, loading, refresh } = useTTradeSummary()
 *   onMounted(() => refresh())
 *   // 模板里直接用 data.value（三页原有 `summary.value` / `tSummary.value` 改成 data）
 *
 * ⚠️ 不缓存错误：请求失败时**不写缓存**，下次 refresh 会真正重打（避免把故障冻住）。
 * ⚠️ TTL 只有 30s：盘中做T以秒计，缓存太旧会误导；30s 内三页切换足够省下重复请求。
 */

import { ref, computed } from 'vue'
import { getTTradeSummary } from '../api'

const CACHE_KEY = 'qs:ttrade:summary'
const TTL_MS = 30000

// 同标签内共享的 inflight 请求（多个组件同时 refresh 只发一次）
let inflight = null

function lsGet() {
  try {
    const raw = localStorage.getItem(CACHE_KEY)
    return raw ? JSON.parse(raw) : null
  } catch { return null }
}
function lsSet(val) {
  // summary 实测 ~87KB，远低于 5MB 配额；超大时放弃缓存（宁可多取一次也不塞爆）
  try {
    if (JSON.stringify(val).length < 500000) localStorage.setItem(CACHE_KEY, JSON.stringify(val))
  } catch { /* 隐私模式/配额满：静默退化 */ }
}

/** 当前是否命中新鲜缓存（供调试/诊断用） */
export function summaryCacheStatus() {
  const c = lsGet()
  if (!c) return { hit: false, age: null }
  const age = Date.now() - (c.ts || 0)
  return { hit: age >= 0 && age < TTL_MS, age }
}

export function useTTradeSummary() {
  const local = ref(null)
  const loading = ref(false)
  const error = ref(null)

  // 三页原来各自用不同名字（summary / tSummary），这里统一成 data
  const data = computed(() => local.value)

  async function refresh(force = false) {
    // ① 同标签 inflight 去重：正在请求就直接复用那个 Promise
    if (inflight && !force) return inflight

    // ② 跨标签缓存：新鲜就直接用（不区分代码集——summary 本来就是全量）
    if (!force) {
      const c = lsGet()
      if (c && c.data && Date.now() - (c.ts || 0) < TTL_MS) {
        local.value = c.data
        error.value = null
        return c.data
      }
    }

    loading.value = true
    inflight = (async () => {
      try {
        const r = await getTTradeSummary()
        const d = (r && r.data) || null
        if (d) {
          local.value = d
          error.value = null
          lsSet({ ts: Date.now(), data: d })   // 失败/空不写缓存
        }
        return d
      } catch (e) {
        error.value = e
        // ★ 有旧缓存时继续用旧值（与 useFastQuotes "失败保留旧值"一致）
        //   但**不覆盖** local 里已有的数据，避免页面数字突然清空
        const c = lsGet()
        if (c && c.data) local.value = c.data
        return local.value
      } finally {
        loading.value = false
        inflight = null
      }
    })()
    return inflight
  }

  return { data, loading, error, refresh }
}
