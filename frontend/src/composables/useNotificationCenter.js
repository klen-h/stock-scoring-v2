/**
 * 通知中心的**共享状态**（2026-12-06，信息架构 M4）
 *
 * 【为什么需要】站内其实有**两套完全独立**的通知开关，用户看不到全貌：
 *   ① 本地规则（`useNotifications.enabled` / localStorage `stock_scoring_notif_enabled`）
 *      —— 持仓止损止盈、自选买点、交易计划触及；由各业务页在加载数据时判定
 *      —— 入口分散在 `/portfolio`、`/watchlist`、`/trade-plans` 三个页面的按钮里
 *   ② 页面系统推送（localStorage `page_notif`）
 *      —— 新宏观诊断 / 三段复盘 / 信号入场出场；由 `App.vue` 轮询 `/flash/notifications`
 *      —— 入口是顶栏那个 🔔
 * 两套的 localStorage key 都不同，用户点了其中一个完全不知道另一个存在。
 *
 * 【解法】把 ② 的状态抽到这里（① 本来就在 `useNotifications` 里导出），
 * 让顶栏 popover 能同时读写两者，业务页的按钮也指向同一个状态 ⇒ **改一处、两处一致**。
 *
 * ⚠️ 不改变任何判定逻辑 —— 本模块只管"开关状态"，规则仍由各页原有函数执行。
 */

import { ref } from 'vue'

const PAGE_NOTIF_KEY = 'page_notif'

function load() {
  try { return localStorage.getItem(PAGE_NOTIF_KEY) === '1' } catch { return false }
}

/** 页面系统推送开关（新诊断/复盘/信号）。App.vue 轮询与顶栏 popover 共用这一份。 */
export const pageNotifOn = ref(load())

export function setPageNotif(on) {
  pageNotifOn.value = !!on
  try { localStorage.setItem(PAGE_NOTIF_KEY, on ? '1' : '0') } catch { /* 隐私模式忽略 */ }
}

/** 浏览器通知支持与权限的**人类可读**描述（popover 直接用）。 */
export function notifEnvText(supported, permission) {
  if (!supported) return { text: '当前浏览器不支持桌面通知', cls: 'text-fall' }
  if (typeof window !== 'undefined' && !window.isSecureContext) {
    return { text: '需要 https:// 访问才能弹系统通知', cls: 'text-amber-300' }
  }
  if (permission === 'granted') return { text: '系统权限已授予', cls: 'text-emerald-300' }
  if (permission === 'denied') return { text: '系统权限已被拒绝（需在浏览器设置里改）', cls: 'text-fall' }
  return { text: '尚未授权（首次开启时浏览器会询问）', cls: 'text-muted' }
}

/**
 * 三组本地规则的说明（**只做展示**，开关由 `enabled` 统一控制）。
 * 写"它什么时候生效"，而不是"它有什么功能" —— 与导航 hint 同一写作约束。
 */
export const LOCAL_RULES = [
  { key: 'position', label: '持仓风险', hint: '止损/止盈/急涨急跌 · 打开「我的持仓」或工作台时判定', path: '/portfolio' },
  { key: 'watchlist', label: '自选买点', hint: '到达目标价/评分转强 · 打开「自选股」时判定', path: '/watchlist' },
  { key: 'plan', label: '交易计划触及', hint: '触及买点/达目标/破止损 · 打开「交易计划」时判定', path: '/trade-plans' },
]
