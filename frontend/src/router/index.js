import { createRouter, createWebHashHistory } from 'vue-router'
import { isLoggedIn } from '../api'

const routes = [
  { path: '/login', name: 'Login', component: () => import('../views/Login.vue'), meta: { public: true } },
  // ★ 2026-09-25 工作台上线：'/' 默认落在工作台；旧 Dashboard 保留为"数据中心"（导航入口已改名）
  { path: '/', name: 'Workbench', component: () => import('../views/Workbench.vue') },
  { path: '/dashboard', name: 'Dashboard', component: () => import('../views/Dashboard.vue') },
  // ★★ 2026-12-02：A股全天时间线（时间节点×系统轮询×用户操作「一条龙」）
  { path: '/timeline', name: 'Timeline', component: () => import('../views/TimelineView.vue') },
  // ★★ 2026-12-02：盘前市场研判（检索+推演，非盯盘）—— 放在市场组首位
  { path: '/premarket', name: 'Premarket', component: () => import('../views/PremarketView.vue') },
  { path: '/market', name: 'Market', component: () => import('../views/MarketView.vue') },
  { path: '/sector', name: 'Sector', component: () => import('../views/SectorView.vue') },
  { path: '/mainline', name: 'Mainline', component: () => import('../views/MainlineView.vue') },
  // ★ 2026-11-28：题材轮动（风向标：哪个方向有人气、处在启动/主升/高位/退潮哪一步）
  { path: '/rotation', name: 'TopicRotation', component: () => import('../views/TopicRotation.vue') },
  // ★ 2026-12-13：市场热点追踪（热点时间线 × 前兆快讯；纯观察器，不进决策链）
  { path: '/hotspot-tracking', name: 'HotspotTracking', component: () => import('../views/HotspotTracking.vue') },
  // ★ 2026-12-20：每日「AI 解读 → 个股映射」研究台（历史查询 + 走势统计）
  { path: '/jin10-map', name: 'Jin10Map', component: () => import('../views/Jin10MapView.vue') },
  { path: '/stock/:code', name: 'StockDetail', component: () => import('../views/StockDetail.vue') },
  { path: '/score', name: 'ScoreRank', component: () => import('../views/ScoreRank.vue') },
  { path: '/screener', name: 'Screener', component: () => import('../views/Screener.vue') },
  { path: '/score/stats', name: 'BucketStats', component: () => import('../views/BucketStats.vue') },
  // ★ 2026-12-20：候选策略实验台（P1 影子台账 / P2 纸面组合；只读，不进决策链）
  { path: '/candidate-lab', name: 'CandidateLab', component: () => import('../views/CandidateLabView.vue') },
  { path: '/strategies', name: 'Strategies', component: () => import('../views/Strategies.vue') },
  { path: '/monitor', name: 'Monitor', component: () => import('../views/MonitorView.vue') },
  { path: '/calendar', name: 'Calendar', component: () => import('../views/CalendarView.vue') },
  { path: '/backtest', name: 'Backtest', component: () => import('../views/BacktestView.vue') },
  { path: '/paper', name: 'PaperTrading', component: () => import('../views/PaperTrading.vue') },
  // ★ 2026-11-15：做T 交易台（全市场清单 + 池子管理 + 成交明细 + 单只诊断）
  { path: '/t-trade', name: 'TTrade', component: () => import('../views/TTrade.vue') },
  { path: '/coach', name: 'Coach', component: () => import('../views/CoachView.vue') },
  { path: '/portfolio', name: 'Portfolio', component: () => import('../views/Portfolio.vue') },
  // ★ 2026-12-05（信息架构 P2）：交易总览 —— 一屏回答"能做什么/手里有什么/做对了没有"
  { path: '/trade-overview', name: 'TradeOverview', component: () => import('../views/TradeOverview.vue') },
  { path: '/watchlist', name: 'Watchlist', component: () => import('../views/Watchlist.vue') },
  { path: '/trade-plans', name: 'TradePlans', component: () => import('../views/TradePlans.vue') },
  { path: '/capital', name: 'Capital', component: () => import('../views/CapitalView.vue') },
  // ★ 2026-09-25：龙虎榜（数据层早已完备，此前无入口）
  { path: '/lhb', name: 'Lhb', component: () => import('../views/LhbView.vue') },
  { path: '/limit-up', name: 'LimitUp', component: () => import('../views/LimitUpView.vue') },
  { path: '/report', name: 'DailyReport', component: () => import('../views/DailyReport.vue') },
  { path: '/contradictions', name: 'Contradictions', component: () => import('../views/ContradictionsView.vue') },
  // ★ 2026-11-22：推演登记 + 逐日对照（P1 前端，后端 API 已于 11-22 上线）
  { path: '/thesis', name: 'Thesis', component: () => import('../views/ThesisView.vue') },
  // ★ 2026-11-28：动作协议卡（规则层，回答"怎么办"）。与 /thesis 并列：
  //   那张是"会怎样"（情景+概率+事后验证），这张是"触发后第一步做什么"。
  { path: '/protocols', name: 'Protocols', component: () => import('../views/ProtocolView.vue') },
  // ★ 2026-11-28：个股分时盯盘（最多 5 只，自动标支撑阻力 + 盘口大单提醒）
  { path: '/watch-radar', name: 'WatchRadar', component: () => import('../views/WatchRadarView.vue') },
  { path: '/performance', name: 'Performance', component: () => import('../views/Performance.vue') },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

// 路由守卫：未登录跳转到登录页
router.beforeEach((to, from, next) => {
  // 公开页面（登录页）直接放行
  if (to.meta.public) {
    next()
    return
  }
  
  // 检查是否已登录
  if (!isLoggedIn()) {
    next({ name: 'Login' })
    return
  }
  
  next()
})

export default router
