<template>
  <div class="min-h-screen bg-bg text-gray-200">
    <!-- 登录页不显示导航 -->
    <template v-if="!isLoginPage">
      <!-- 顶部导航 -->
      <nav class="bg-card border-b border-border sticky top-0 z-50">
        <div class="max-w-[1600px] mx-auto px-4 h-12 flex items-center justify-between">
          <div class="flex items-center gap-6">
            <router-link to="/" class="font-bold text-accent text-sm tracking-wide">A股评分系统</router-link>
            <div class="hidden md:flex gap-1 items-center" ref="navRef">
              <template v-for="group in navGroups" :key="group.label">
                <!-- 单页组（首页） -->
                <!-- ★ 2026-10-24（用户："工作台所有的跳转都是新开页面，不然返回又得重新加载"）：
                     顶部导航一律**新标签**打开 —— 工作台是重页面（十几个接口 + 60s 轮询），
                     同标签跳走再返回会整页重挂载、重新拉一遍数据。 -->
                <router-link v-if="group.path" :to="group.path"
                  target="_blank" rel="noopener"
                  class="px-3 py-1 rounded text-xs transition-colors"
                  :class="isNavItemActive(group.path) ? 'bg-accent/15 text-accent' : 'text-muted hover:text-gray-200'">
                  {{ group.label }}
                </router-link>
                <!-- 下拉聚合组 -->
                <div v-else class="relative nav-group"
                  @mouseenter="openMenu = group.label"
                  @mouseleave="openMenu = null">
                  <button @click="openMenu = group.label"
                    class="px-3 py-1 rounded text-xs flex items-center gap-1 transition-colors"
                    :class="isGroupActive(group) ? 'bg-accent/15 text-accent' : 'text-muted hover:text-gray-200'">
                    {{ group.label }}<span class="text-[9px] leading-none">▼</span>
                  </button>
                  <div v-if="openMenu === group.label"
                    class="absolute top-full left-0 pt-1 z-50 min-w-[240px]">
                    <div class="bg-card border border-border rounded shadow-lg py-1">
                      <!-- ★★★ 2026-12-02（用户："功能非常多，但还是不能清晰明了去利用"）：
                           **30 个页面只有名字，没有"这个页面是干什么的"** —— 用户得逐个点开才知道，
                           于是回到"看到有感觉就加"的老路。
                           ⇒ 每项右侧加一句话用途（`item.hint`），菜单宽度 104 → 240px。
                           这是纯展示补充，不改任何逻辑。 -->
                      <!-- ★ 2026-12-06（L3 折中）：保留"工作台出发一律新标签"（2026-10-24 用户
                           明确要求 —— 工作台是重页面，同标签返回会重新拉一遍）。
                           但**轻量只读页**（日历/龙虎榜/评分验证/全市场）没必要各占一个标签，
                           给它们 `newTab: false` ⇒ 同标签打开，缩短分析动线。
                           ⚠️ 不要全量改成同标签：那会违反 10-24 的要求。 -->
                      <router-link v-for="item in group.items" :key="item.path" :to="item.path"
                        :target="item.newTab === false ? undefined : '_blank'" rel="noopener"
                        @click="openMenu = null"
                        class="block px-3 py-2 text-xs transition-colors"
                        :class="isNavItemActive(item.path) ? 'text-accent bg-accent/10' : 'text-muted hover:text-gray-200 hover:bg-white/5'">
                        <div class="flex items-baseline justify-between gap-4">
                          <span class="whitespace-nowrap">{{ item.label }}</span>
                          <span v-if="item.hint" class="text-[10px] text-muted/60 shrink-0 whitespace-nowrap">{{ item.hint }}</span>
                        </div>
                      </router-link>
                    </div>
                  </div>
                </div>
              </template>
            </div>
          </div>
          <div class="flex items-center gap-2">
            <!-- 用户信息 + 登出 -->
            <div class="relative" ref="userMenuRef">
              <button @click="showUserMenu = !showUserMenu"
                class="px-2 py-1 rounded text-xs border border-border bg-bg hover:bg-white/5 transition-colors text-muted flex items-center gap-1">
                <span>{{ currentUser?.username || '用户' }}</span>
                <span class="text-[10px]">▼</span>
              </button>
              <div v-if="showUserMenu" class="absolute top-full mt-1 right-0 bg-card border border-border rounded shadow-lg z-50 min-w-[120px]">
                <button @click="handleLogout" class="w-full px-3 py-2 text-xs text-left hover:bg-white/5 text-red-400">
                  退出登录
                </button>
              </div>
            </div>
            <!-- ★ 2026-12-06（M4）：铃铛从"直接 toggle"改为**打开通知中心** ——
                 此前顶栏只管"页面系统推送"，而持仓/自选/计划的本地规则另有三处按钮，
                 两套开关的 localStorage key 都不同，用户看不到全貌。 -->
            <div class="relative" ref="notifRef">
              <button @click="showNotifCenter = !showNotifCenter" :title="notifTitle"
                class="px-2 py-1 rounded text-sm border border-border bg-bg hover:bg-white/5 transition-colors"
                :class="(notifOn || notifEnabled) ? 'text-accent' : 'text-muted'">
                {{ (notifOn || notifEnabled) ? '🔔' : '🔕' }}
              </button>
              <NotificationCenter v-if="showNotifCenter" />
            </div>
            <div class="relative">
              <input v-model="keyword" @keyup.enter="doSearch" @focus="showSearch = true" @blur="hideSearch"
                placeholder="输入代码或名称"
                class="bg-bg border border-border rounded px-3 py-1 text-xs w-40 focus:w-56 transition-all focus:outline-none focus:border-accent/50"/>
              <div v-if="showSearch && searchResults.length" class="absolute top-full mt-1 left-0 right-0 bg-card border border-border rounded shadow-lg z-50">
                <div v-for="r in searchResults" :key="r.code" @mousedown.prevent="goStock(r.code)"
                  class="px-3 py-2 text-xs hover:bg-white/5 cursor-pointer flex justify-between">
                  <span>{{ r.name }}</span>
                  <span class="text-muted font-mono">{{ r.code }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </nav>
    </template>

    <main :class="isLoginPage ? '' : 'max-w-[1600px] mx-auto px-4 py-4'">
      <router-view/>
    </main>
  </div>
</template>

<script setup>
import { ref, watch, onMounted, onBeforeUnmount, computed } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { searchStock, getFlashNotifications, getUser, removeToken } from './api'
// ★ 2026-12-06（M4）：`requestPermission` 迁到通知中心组件内（顶栏不再直接申请权限）
import { enabled as notifEnabled } from './composables/useNotifications'
// ★ 2026-12-06（M4）：通知中心 —— 两套开关共享状态
import { pageNotifOn, setPageNotif } from './composables/useNotificationCenter'
import NotificationCenter from './components/NotificationCenter.vue'

const router = useRouter()
const route = useRoute()

// ── 用户状态 ──
const currentUser = computed(() => getUser())
const showUserMenu = ref(false)
const userMenuRef = ref(null)
const isLoginPage = computed(() => route.name === 'Login')

function handleLogout() {
  removeToken()
  showUserMenu.value = false
  router.push('/login')
}

// 点击外部关闭用户菜单 / 导航下拉
function handleClickOutside(e) {
  if (userMenuRef.value && !userMenuRef.value.contains(e.target)) {
    showUserMenu.value = false
  }
  if (navRef.value && !navRef.value.contains(e.target)) {
    openMenu.value = null
  }
  // ★ 2026-12-06（M4）：通知中心 popover
  if (notifRef.value && !notifRef.value.contains(e.target)) {
    showNotifCenter.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', handleClickOutside)
})

// ── 导航分组（17 个页面按工作流聚成 4 组，顶栏 5 项）──
//   市场=盘面+消息（"现在市场怎么样"）；选股=找股；交易=操作；
//   复盘=盘后总结与验证。要调整分组只改这个数组。
const navGroups = [
  { path: '/', label: '工作台' },
  // ★★ 2026-12-02 用户立项：A股全天时间线（时间节点×轮询×用户操作）
  { path: '/timeline', label: '时间线' },
  { path: '/dashboard', label: '数据中心' },   // ★ 2026-09-25：工作台上线后原首页改名
  // ★★★ 2026-12-02（用户："功能非常多，但还是不能清晰明了去利用"）：
  //   每项补 `hint`（一句话用途），渲染在下拉菜单项右侧。
  //   写作约束：**说"它回答什么问题"，不说"它有什么功能"** ——
  //   用户找的是答案，不是模块名。
  { label: '市场', items: [
    // ★★ 2026-12-02：盘前研判（开盘前唯一该先看的页面）
    { path: '/premarket', label: '盘前研判', hint: '开盘前该看什么' },
    // ★ 2026-12-06（L3）：轻量只读页同标签打开（不占新标签，动线更短）
    { path: '/market', label: '市场行情', hint: '指数·涨跌家数·成交额', newTab: false },
    { path: '/sector', label: '板块分化', hint: '哪个板块在涨' },
    { path: '/mainline', label: '行业主线', hint: '近10日钱扎堆的行业' },
    // ★ 2026-11-28：题材轮动（独立页；风向标用途，非信号）
    { path: '/rotation', label: '题材轮动', hint: '题材冷热与切换' },
    // ★ 2026-12-13：市场热点追踪（热点发酵时间线 × 快讯前兆；观察器）
    { path: '/hotspot-tracking', label: '热点追踪', hint: '热点发酵与快讯前兆' },
    // ★ 2026-12-20：消息映射研究台（每天 9:10 的 AI 解读 → 个股映射 + 事后走势）
    { path: '/jin10-map', label: '消息映射', hint: '今日解读映射到哪些票' },
    { path: '/capital', label: '资金流向', hint: '主力净流入排名' },
    { path: '/lhb', label: '龙虎榜', hint: '游资·机构席位', newTab: false },
    // ★ 2026-11-29：涨停复盘（梯队/清单/炸板/晋级独立页，替代 zzshare 外站跳转）
    { path: '/limit-up', label: '涨停复盘', hint: '梯队·炸板·晋级率' },
    { path: '/monitor', label: '快讯监控', hint: '盘中消息流' },
    { path: '/calendar', label: '财经日历', hint: '待公布的事件', newTab: false },
  ]},
  { label: '选股', items: [
    { path: '/score', label: '评分排行', hint: '综合分排序' },
    { path: '/screener', label: '选股工作台', hint: '按条件筛股' },
    { path: '/strategies', label: '战法选股', hint: '形态信号命中' },
    // ★ 2026-12-06（L2）：三页同属"验证中心"，hint 写清**粒度差异**（单项→单类→整体）
    { path: '/score/stats', label: '评分验证', hint: '单项：评分越高收益越好吗', newTab: false },
    // ★ 2026-12-20：候选策略实验台（P1 影子台账 + P2 纸面组合只读报告）
    { path: '/candidate-lab', label: '候选策略实验', hint: '多策略前瞻验证：影子台账·纸面组合' },
  ]},
  { label: '交易', items: [
    // ★ 2026-12-05（P2）：总览置顶 —— 交易组的唯一入口，其余页是它的下钻
    { path: '/trade-overview', label: '交易总览', hint: '现在该做什么·手里有什么' },
    { path: '/watchlist', label: '自选股', hint: '我关注的票' },
    { path: '/watch-radar', label: '个股盯盘', hint: '实时关键位·AI解读' },
    { path: '/trade-plans', label: '交易计划', hint: '买卖预案' },
    { path: '/portfolio', label: '我的持仓', hint: '仓位·盈亏·风险' },
    // ★ 2026-12-05（P0-2）：统一命名为「战法模拟盘」——与做T台的「做T模拟仓」区分
    { path: '/paper', label: '战法模拟盘', hint: '纸上验证策略' },
    // ★ 2026-11-15：做T 交易台（独立大页面；工作台右栏只留摘要卡）
    { path: '/t-trade', label: '做T 交易台', hint: '日内低吸高抛' },
    { path: '/coach', label: '交易教练', hint: '这只票该不该买' },
  ]},
  { label: '复盘', items: [
    { path: '/report', label: '每日日报', hint: '盘后总结' },
    { path: '/contradictions', label: '矛盾扫描', hint: '信号互相打架的地方' },
    { path: '/thesis', label: '推演复盘', hint: '假设后来对没对' },
    { path: '/protocols', label: '动作协议', hint: '操作纪律执行' },
    // ⚠️ 这两页是**重页面**（绩效首访约 60s）⇒ 保持新标签，不进 L3 的同标签白名单
    { path: '/backtest', label: '回测中心', hint: '单类：三类战法历史胜率' },
    { path: '/performance', label: '系统绩效', hint: '整体：三轨对照有没有 edge' },
  ]},
]
const openMenu = ref(null)
const navRef = ref(null)

function isGroupActive(group) {
  return (group.items || []).some(i => isNavItemActive(i.path))
}

// 导航高亮判断：
//   - 首页 '/' 与评分排行 '/score' 必须严格匹配（避免子路由 /score/stats 同时高亮两个 tab）
//   - 其他 tab 用 startsWith，支持子路由（如 /stock/000001 不命中任何 tab，正确）
function isNavItemActive(path) {
  if (path === '/' || path === '/score') return route.path === path
  return route.path === path || route.path.startsWith(path + '/')
}

// ──────────────────────────────────────────────────────────────
// 页面通知：浏览器系统级通知（新诊断/复盘/信号入场出场）
// 页面开着就有效（切到别的标签页也能弹，浏览器会节流到 ~1次/分钟，够用）。
// ──────────────────────────────────────────────────────────────
// ★ 2026-12-06（M4）：状态改由 `useNotificationCenter` 提供（popover 与轮询共用同一份）
const notifOn = pageNotifOn
const showNotifCenter = ref(false)
const notifRef = ref(null)
let notifSince = null        // 首次拉取只建基线，不重播历史事件
let notifTimer = null

// 开关**从关变开**时重置基线（不是从现在起才通知历史事件）
watch(notifOn, (v) => { if (v) notifSince = null })

// 打开 popover 就顺带把轮询接上（原来只在 onMounted 判断一次，
// 用户开启后要刷新页面才开始轮询 —— 这是个真实的体验断点）
watch(notifOn, (v) => {
  if (notifTimer) { clearInterval(notifTimer); notifTimer = null }
  if (v) notifTimer = setInterval(pollNotifications, 60 * 1000)
})

const notifTitle = computed(() => {
  if (notifOn.value || notifEnabled.value) return '通知已开启（点击统一管理）'
  if (!('Notification' in window)) return '当前浏览器不支持通知'
  return '通知设置：桌面提醒 / 页面系统推送'
})

async function pollNotifications() {
  if (!notifOn.value || Notification.permission !== 'granted') return
  try {
    const { data } = await getFlashNotifications(notifSince ? { since: notifSince } : {})
    if (notifSince === null) {
      notifSince = data.now      // 首次只建基线，不重播历史
      return
    }
    for (const ev of data.events) {
      const n = new Notification(ev.title, { body: ev.body, tag: `${ev.type}-${ev.time}` })
      // ★ 2026-10-24：盘中异动解读（brief）点开去工作台看那张卡；其余仍去监控页
      n.onclick = () => {
        window.focus()
        router.push(['brief', 'push'].includes(ev.type) ? '/' : '/monitor')
      }
    }
    notifSince = data.now
  } catch (e) { /* 后端未起或网络抖动，静默重试 */ }
}

onMounted(() => {
  // 浏览器不支持 ⇒ 落库为关（用 setPageNotif 而不是直接改 ref，保证 localStorage 同步）
  if (notifOn.value && !('Notification' in window)) setPageNotif(false)
  if (notifOn.value) notifTimer = setInterval(pollNotifications, 60 * 1000)
})
onBeforeUnmount(() => {
  if (notifTimer) clearInterval(notifTimer)
  document.removeEventListener('click', handleClickOutside)
})

// ──────────────────────────────────────────────────────────────
// 【已退役 2026-09-12】浏览器数据镜像（每 5 分钟把 backend/data 备份到 localStorage，
// 部署清零后自动回传）：
//   · 它保护的 9 个文件（flash/analyses/reviews/tracking/macro_history/etf_close/
//     flash_state/schedule_state/strategies）早已全部迁进数据库，文件只剩空壳
//     → 镜像实际不保护任何东西；
//   · 代价却是每 5 分钟 × 每个打开的标签页调用 /api/flash/backup，而该接口为了
//     取条目数会把 50 条诊断正文读出来（实测 40MB/天 Supabase egress）。
//   现改为后端「文件型数据完整性检查」：启动即核对仍在文件里的数据
//   （财经日历 / LLM 用量 / K线缓存 / 数据包），缺失即企微告警，
//   接口 `/api/system/runtime-files` 可查（见 backend/app/data_files.py）。
// ──────────────────────────────────────────────────────────────

const keyword = ref('')
const showSearch = ref(false)
const searchResults = ref([])

let searchTimer = null
watch(keyword, (v) => {
  clearTimeout(searchTimer)
  if (!v.trim()) { searchResults.value = []; return }
  searchTimer = setTimeout(async () => {
    try {
      const { data } = await searchStock(v.trim())
      searchResults.value = data || []
    } catch { searchResults.value = [] }
  }, 300)
})

function doSearch() {
  if (keyword.value.trim()) {
    const kw = keyword.value.trim()
    // 如果搜索结果只有一条或精确匹配代码，直接跳转
    if (searchResults.value.length === 1) {
      goStock(searchResults.value[0].code)
    } else if (/^\d{6}$/.test(kw)) {
      goStock(kw)
    }
  }
}

function goStock(code) {
  showSearch.value = false
  // ★ 2026-10-24：搜索跳个股也新开标签（同标签跳走会把工作台整个卸载重载）
  const href = router.resolve(`/stock/${code}`).href
  window.open(href, '_blank', 'noopener')
}

function hideSearch() {
  setTimeout(() => { showSearch.value = false }, 200)
}
</script>

<style>
@tailwind base;
@tailwind components;
@tailwind utilities;

:root {
  --bg: #0d1117;
  --card: #161b22;
  --border: #21262d;
  --accent: #58a6ff;
  --muted: #8b949e;
  --rise: #ef4444;
  --fall: #22c55e;
}

body {
  background: var(--bg);
  margin: 0;
}

.bg-bg { background: var(--bg); }
.bg-card { background: var(--card); }
.border-border { border-color: var(--border); }
.text-accent { color: var(--accent); }
.text-muted { color: var(--muted); }
.text-rise { color: var(--rise); }
.text-fall { color: var(--fall); }
.hover\:bg-white\/3:hover { background: rgba(255,255,255,0.03); }
.hover\:bg-white\/5:hover { background: rgba(255,255,255,0.05); }
.focus\:border-accent\/50:focus { border-color: rgba(88,166,255,0.5); }

.fade-in { animation: fadeIn 0.3s ease; }
@keyframes fadeIn { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }

.loading-spinner {
  width: 32px; height: 32px;
  border: 3px solid var(--border);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
</style>