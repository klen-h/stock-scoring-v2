<template>
  <div class="fade-in space-y-4">
    <!-- 顶部：标题 + 操作 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div class="flex items-center gap-3">
          <h2 class="text-lg font-bold">交易计划</h2>
          <span class="text-xs text-muted">{{ summary.count }} 个</span>
          <span v-if="summary.pending > 0" class="px-2 py-0.5 rounded-full text-xs bg-blue-500/20 text-blue-400">{{ summary.pending }} 待验证</span>
          <span v-if="summary.targeted > 0" class="px-2 py-0.5 rounded-full text-xs bg-emerald-500/20 text-emerald-400">{{ summary.targeted }} 达目标✓</span>
          <span v-if="summary.stopped > 0" class="px-2 py-0.5 rounded-full text-xs bg-red-500/20 text-red-400">{{ summary.stopped }} 破止损✗</span>
        <!-- ★★ 2026-12-05：holding 此前**完全不在统计里** ⇒ badge 相加 ≠ 总数。
             且 T+1 修复后「当天建仓、当天到目标」会停在这个态（卖不掉），
             必须能看见，否则用户以为计划丢了。 -->
        <span v-if="summary.holding > 0" class="px-2 py-0.5 rounded-full text-xs bg-amber-500/20 text-amber-400">{{ summary.holding }} 持仓中</span>
        </div>
        <div class="flex items-center gap-2">
          <button v-if="notifSupported"
            @click="toggleNotification"
            :disabled="notifPermission === 'denied'"
            :class="notifEnabled
              ? 'bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30'
              : 'bg-white/5 text-muted hover:text-gray-200'"
            :title="notifPermission === 'denied'
              ? '通知权限被拒绝'
              : (notifEnabled ? '通知已开启' : '开启通知：触及买点/达目标/破止损会推送')
                + '（统一管理见顶栏 🔔）'"
            class="px-3 py-1 rounded text-xs transition-colors disabled:opacity-40 disabled:cursor-not-allowed">
            {{ notifEnabled ? '🔔 通知已开' : '🔔 开启通知' }}
          </button>
          <span class="text-xs" :class="tradingNow ? 'text-emerald-400' : 'text-muted'"
            :title="tradingNow ? '当前为交易时段，每30秒自动刷新' : '非交易时段，已停止自动刷新'">
            {{ tradingNow ? '● 交易中' : '○ 已休市' }}
          </span>
          <span v-if="tradingNow && countdown > 0" class="text-xs text-muted">{{ countdown }}s</span>
          <span v-else-if="loading" class="text-xs text-muted">刷新中</span>
          <button @click="refresh" :disabled="loading"
            class="px-3 py-1 rounded text-xs bg-accent/15 text-accent hover:bg-accent/25 disabled:opacity-50">
            {{ loading ? '...' : '刷新' }}
          </button>
          <button @click="toggleAddForm" class="px-3 py-1 rounded text-xs bg-emerald-500/15 text-emerald-400 hover:bg-emerald-500/25">
            {{ showAddForm ? '收起' : '+ 新建计划' }}
          </button>
          <button @click="exportPlansJSON" class="px-3 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200">导出</button>
          <label class="px-3 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200 cursor-pointer">
            导入<input type="file" accept=".json" class="hidden" @change="handleImport"/>
          </label>
        </div>
      </div>
    </div>

    <!-- ★★ 2026-12-26（用户：「或者你加一个按钮…盘前大利空主观上会禁止买入，
         你同时保留我的动作和现在的交易逻辑，作为对照」）：手动按日闸 + 对照影子 -->
    <div class="bg-card border rounded-lg p-3 flex items-start justify-between gap-3 flex-wrap"
         :class="gate.block_buy ? 'border-rose-500/50' : 'border-border'">
      <div class="space-y-1 min-w-0">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-xs font-semibold">今日手动闸</span>
          <span v-if="gate.block_buy" class="text-[11px] px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-300">
            ⛔ 今日禁止买入（已生效 · {{ gate.date }}）
          </span>
          <span v-else class="text-[11px] text-muted">未开启（{{ gate.date || '今日' }}）：自动建仓 / 做T开新照常</span>
        </div>
        <div class="text-[10px] text-muted leading-relaxed">
          开启后：今日 <b>建仓计划自动建模拟底仓</b> 与 <b>做T 开新仓</b> 暂停（已持仓的止盈/止损/平仓照常；次日自动失效）。
          被拦下的建仓按系统原逻辑记入<b>对照影子</b>（同价/同股数/同计划，后续 target/stop 照常平影子）⇒ 事后对比「我的禁止 vs 系统原逻辑」。
        </div>
        <div v-if="gateShadow && (gateShadow.open || gateShadow.closed)" class="text-[11px]">
          对照影子：持有 <b>{{ gateShadow.open }}</b> 笔 · 已平 <b>{{ gateShadow.closed }}</b> 笔
          <span v-if="gateShadow.closed">（胜 {{ gateShadow.win }}/{{ gateShadow.closed }}，合计
            <b :class="Number(gateShadow.total_pnl) >= 0 ? 'text-rose-300' : 'text-emerald-300'">{{ Number(gateShadow.total_pnl) > 0 ? '+' : '' }}{{ gateShadow.total_pnl }} 元</b>）</span>
        </div>
        <div v-if="gateShadow && gateShadow.items && gateShadow.items.length"
             class="text-[10px] text-muted space-y-0.5 max-h-28 overflow-y-auto">
          <div v-for="s in gateShadow.items.slice(0, 12)" :key="s.id">
            {{ s.open_date }} {{ s.name }}（{{ s.code }}）{{ s.shares }}股 @{{ s.open_price }}
            <template v-if="s.status === 'closed'">
              → {{ s.close_reason === 'target' ? '达目标' : (s.close_reason === 'stop' ? '破止损' : s.close_reason) }}
              <span :class="Number(s.pnl) >= 0 ? 'text-rose-300' : 'text-emerald-300'">{{ Number(s.pnl) > 0 ? '+' : '' }}{{ s.pnl }} 元（{{ s.pnl_pct }}%）</span>
            </template>
            <template v-else>· 持有中</template>
          </div>
        </div>
      </div>
      <div class="flex flex-col items-end gap-1 shrink-0">
        <button type="button" @click="toggleManualGate" :disabled="gateBusy"
          :class="gate.block_buy
            ? 'bg-rose-500/20 text-rose-300 hover:bg-rose-500/30'
            : 'bg-white/5 text-muted hover:text-gray-200'"
          class="px-3 py-1.5 rounded text-xs border border-border disabled:opacity-50">
          {{ gateBusy ? '...' : (gate.block_buy ? '取消今日禁止买入' : '⛔ 今日禁止买入') }}
        </button>
        <span v-if="gateErr" class="text-[10px] text-rose-400">{{ gateErr }}</span>
      </div>
    </div>

    <!-- ★★ 2026-12-26（用户：「把模拟底仓这套绩效统计（胜率/盈亏比/持有期/target vs stop）做成页面卡片」） -->
    <div v-if="simPerf && simPerf.closed && simPerf.closed.n" class="bg-card border border-border rounded-lg p-3 space-y-2">
      <div class="flex items-center gap-2 flex-wrap">
        <span class="text-xs font-semibold">模拟底仓绩效</span>
        <span class="text-[10px] text-muted">建仓计划自动建 · 已平 {{ simPerf.closed.n }} 笔</span>
        <router-link to="/t-trade?tab=perf"
          class="text-[11px] text-accent hover:underline"
          title="完整绩效复核看板：扣费净期望、按开仓日聚类 CI、OOS/规模/规则版本切片、组合风控护栏、周快照、预登记台账">
          完整绩效看板 →
        </router-link>
        <span v-if="simPerf.holding && simPerf.holding.n" class="text-[10px] text-muted">
          · 持有中 {{ simPerf.holding.n }} 只（成本 {{ Number(simPerf.holding.cost || 0).toFixed(0) }} 元<template v-if="simPerf.holding.float_pnl != null">，
          浮盈 <b :class="Number(simPerf.holding.float_pnl) >= 0 ? 'text-rose-300' : 'text-emerald-300'">{{ Number(simPerf.holding.float_pnl) > 0 ? '+' : '' }}{{ simPerf.holding.float_pnl }} 元（{{ Number(simPerf.holding.float_pct) > 0 ? '+' : '' }}{{ simPerf.holding.float_pct }}%）</b></template>）</span>
      </div>
      <div class="grid grid-cols-2 md:grid-cols-5 gap-2 text-xs">
        <div class="bg-white/5 rounded p-2">
          <div class="text-[10px] text-muted">胜率</div>
          <div class="font-semibold text-emerald-300">{{ simPerf.closed.win_rate }}%</div>
          <div class="text-[10px] text-muted">{{ simPerf.closed.win }} / {{ simPerf.closed.n }} 胜</div>
        </div>
        <div class="bg-white/5 rounded p-2">
          <div class="text-[10px] text-muted">总盈亏（扣费估算）</div>
          <div class="font-semibold" :class="Number(simPerf.closed.pnl_net) >= 0 ? 'text-rose-300' : 'text-emerald-300'">
            {{ Number(simPerf.closed.pnl_net) > 0 ? '+' : '' }}{{ simPerf.closed.pnl_net }}
          </div>
          <div class="text-[10px] text-muted">毛利 {{ Number(simPerf.closed.pnl) > 0 ? '+' : '' }}{{ simPerf.closed.pnl }} · 费 {{ simPerf.closed.fee }}</div>
        </div>
        <div class="bg-white/5 rounded p-2">
          <div class="text-[10px] text-muted">均笔收益</div>
          <div class="font-semibold" :class="Number(simPerf.closed.avg_pct) >= 0 ? 'text-rose-300' : 'text-emerald-300'">
            {{ Number(simPerf.closed.avg_pct) > 0 ? '+' : '' }}{{ simPerf.closed.avg_pct }}%
          </div>
          <div class="text-[10px] text-muted">中位 {{ Number(simPerf.closed.median_pct) > 0 ? '+' : '' }}{{ simPerf.closed.median_pct }}% · 均 {{ simPerf.closed.avg_pnl }} 元</div>
        </div>
        <div class="bg-white/5 rounded p-2">
          <div class="text-[10px] text-muted">盈亏比（均盈÷均亏）</div>
          <div class="font-semibold">{{ simPerf.closed.pl_ratio }}</div>
          <div class="text-[10px] text-muted">均盈 {{ simPerf.closed.avg_win > 0 ? '+' : '' }}{{ simPerf.closed.avg_win }} / 均亏 {{ simPerf.closed.avg_loss }}</div>
        </div>
        <div class="bg-white/5 rounded p-2">
          <div class="text-[10px] text-muted">持有期</div>
          <div class="font-semibold">{{ simPerf.closed.hold_days.avg }} 天</div>
          <div class="text-[10px] text-muted">中位 {{ simPerf.closed.hold_days.median }} · {{ simPerf.closed.hold_days.min }}~{{ simPerf.closed.hold_days.max }} 天</div>
        </div>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px]">
        <div class="border border-emerald-500/25 rounded p-2">
          <span class="text-emerald-300">达目标 target</span>
          <span v-if="simPerfT" class="text-muted">· {{ simPerfT.n }} 笔 · 均 {{ Number(simPerfT.avg_pct) > 0 ? '+' : '' }}{{ simPerfT.avg_pct }}% · 合计 {{ Number(simPerfT.pnl) > 0 ? '+' : '' }}{{ simPerfT.pnl }} 元 · 均持 {{ simPerfT.avg_days }} 天</span>
        </div>
        <div class="border border-red-500/25 rounded p-2">
          <span class="text-red-300">破止损 stop</span>
          <span v-if="simPerfS" class="text-muted">· {{ simPerfS.n }} 笔 · 均 {{ simPerfS.avg_pct }}% · 合计 {{ simPerfS.pnl }} 元 · 均持 {{ simPerfS.avg_days }} 天</span>
        </div>
      </div>
      <div class="text-[10px] text-muted">
        持有天数：1 天 {{ simPerf.closed.hold_days.one_day }} 笔 · 2–3 天 {{ simPerf.closed.hold_days.two_three }} 笔 · 4 天+ {{ simPerf.closed.hold_days.four_plus }} 笔。
        盈亏含费用估算（按现行 `calc_fee`）；持有中浮盈用最新 `t_plans.price_ref`{{ simPerf.holding && simPerf.holding.as_of ? '（' + simPerf.holding.as_of + '）' : '' }}近似。
      </div>
    </div>

    <!-- ★★★ 2026-12-05（用户："实现模拟持仓与做T记录的展示，整体呈现为线性时间流程，
         每笔成交需标注具体时和分；页面需提供筛选入口"）：**视图切换**
         原来只有「计划列表」，模拟仓和做T流水割裂在两个页面 ⇒ 看不到时间上的因果。 -->
    <div class="flex items-center gap-2 flex-wrap">
      <button @click="view = 'plans'"
        :class="view === 'plans'
          ? 'bg-accent/20 text-accent border-accent/40'
          : 'bg-white/5 text-muted border-border hover:text-gray-200'"
        class="px-3 py-1 rounded text-xs border transition-colors">
        计划列表 <span class="opacity-60">{{ plans.length }}</span>
      </button>
      <button @click="view = 'timeline'"
        :class="view === 'timeline'
          ? 'bg-accent/20 text-accent border-accent/40'
          : 'bg-white/5 text-muted border-border hover:text-gray-200'"
        class="px-3 py-1 rounded text-xs border transition-colors">
        时间线 <span class="opacity-60">模拟 + 做T</span>
      </button>
      <span v-if="view === 'timeline'" class="text-[10px] text-muted">
        最近交易日 {{ tl.latest_day || '—' }} · 按时刻{{ tlOrder === 'asc' ? '升序' : '降序' }}
      </span>
    </div>

    <!-- ══════════════════════════════════════════════════════════════════
         时间线视图（模拟建仓/平仓 + 做T开/平，一条线）
         ══════════════════════════════════════════════════════════════════ -->
    <div v-if="view === 'timeline'" class="bg-card border border-border rounded-lg p-4 space-y-3">
      <!-- 筛选入口 -->
      <div class="flex items-center flex-wrap gap-2">
        <div class="flex gap-1">
          <button v-for="q in tlQuick" :key="q.key" @click="applyQuick(q.key)"
            :class="tlFilter.quick === q.key
              ? 'bg-accent/20 text-accent'
              : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-2 py-0.5 rounded text-[11px] transition-colors">{{ q.label }}</button>
        </div>
        <input type="date" v-model="tlFilter.from" @change="tlFilter.quick = ''; loadTimeline()"
          class="bg-bg border border-border rounded px-2 py-0.5 text-[11px]"/>
        <span class="text-[10px] text-muted">至</span>
        <input type="date" v-model="tlFilter.to" @change="tlFilter.quick = ''; loadTimeline()"
          class="bg-bg border border-border rounded px-2 py-0.5 text-[11px]"/>
        <input v-model="tlFilter.code" @keyup.enter="loadTimeline" placeholder="代码筛选"
          class="w-24 bg-bg border border-border rounded px-2 py-0.5 text-[11px]"/>
        <select v-model="tlFilter.kinds" @change="loadTimeline"
          class="bg-bg border border-border rounded px-2 py-0.5 text-[11px]">
          <option value="">全部类型</option>
          <option value="sim">仅模拟仓</option>
          <option value="t">仅做T</option>
        </select>
        <!-- ★ 2026-12-05（用户："按时刻升序降序"）：切换展示方向（前端 reverse，不重新请求） -->
        <button @click="tlOrder = tlOrder === 'asc' ? 'desc' : 'asc'"
          class="px-2 py-0.5 rounded text-[11px] border border-border text-muted hover:text-accent hover:border-accent/40">
          {{ tlOrder === 'asc' ? '↑ 时刻升序' : '↓ 时刻降序' }}
        </button>
        <button @click="loadTimeline" :disabled="tlLoading"
          class="px-2 py-0.5 rounded text-[11px] bg-accent/15 text-accent hover:bg-accent/25 disabled:opacity-50">
          {{ tlLoading ? '...' : '查询' }}
        </button>
        <span class="text-[10px] text-muted ml-auto flex items-center gap-2">
          <span>共 {{ tl.stats.total }} 条</span>
          <span class="text-sky-300">模拟 {{ Number(tl.stats.sim_pnl) >= 0 ? '+' : '' }}{{ tl.stats.sim_pnl }}</span>
          <span class="text-emerald-400">做T {{ Number(tl.stats.t_pnl) >= 0 ? '+' : '' }}{{ tl.stats.t_pnl }}</span>
        </span>
      </div>

      <!-- ★ 2026-12-06（H1）：时间线渲染抽到 `TradeTimeline`（与总览页共用一份，
           消掉两处各写的 dotClass/tagClass 与日分隔逻辑）。
           ⚠️ 组件内竖轴 left:118px = 时间列 96 + gap 12 + 轴列中心 10，改宽度要同步。 -->
      <TradeTimeline :events="tl.events" mode="full" :order="tlOrder" />
    </div>

    <!-- ══════════════════════════════════════════════════════════════════
         计划列表（原内容，用 template 包裹以便整块切换）
         ══════════════════════════════════════════════════════════════════ -->
    <template v-if="view === 'plans'">

    <!-- 添加/编辑表单 -->
    <div v-if="showAddForm" class="bg-card border border-border rounded-lg p-4 fade-in">
      <h3 class="text-sm font-semibold mb-3">新建交易计划</h3>
      <div class="grid grid-cols-1 md:grid-cols-6 gap-3">
        <div class="relative md:col-span-2">
          <label class="text-xs text-muted">股票代码/名称</label>
          <input v-model="form.code" @input="onCodeSearch" @focus="showSearchDropdown = true" @blur="hideDropdown"
            placeholder="搜索代码或名称"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
          <div v-if="showSearchDropdown && searchResults.length"
            class="absolute z-50 top-full mt-1 left-0 right-0 bg-card border border-border rounded shadow-lg max-h-48 overflow-auto">
            <div v-for="r in searchResults" :key="r.code" @mousedown.prevent="pickStock(r)"
              class="px-3 py-1.5 text-xs hover:bg-white/5 cursor-pointer flex justify-between">
              <span>{{ r.name }}</span><span class="text-muted font-mono">{{ r.code }}</span>
            </div>
          </div>
        </div>
        <div>
          <label class="text-xs text-muted">买点价</label>
          <input v-model.number="form.buy_price" type="number" step="0.001" placeholder="买入价位"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div>
          <label class="text-xs text-muted">止损价</label>
          <input v-model.number="form.stop_loss" type="number" step="0.001" placeholder="跌破此价止损"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div>
          <label class="text-xs text-muted">目标价</label>
          <input v-model.number="form.target" type="number" step="0.001" placeholder="预期目标"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div>
          <label class="text-xs text-muted">盈亏比（自动）</label>
          <div class="mt-1 px-2 py-1 text-sm font-mono rounded bg-bg border border-border" :class="previewRRClass">
            {{ previewRRText }}
          </div>
        </div>
        <div class="md:col-span-3">
          <label class="text-xs text-muted">买点理由</label>
          <input v-model="form.reason" placeholder="为什么这是买点（技术/资金/基本面）"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div class="md:col-span-3">
          <label class="text-xs text-muted">预期走势</label>
          <input v-model="form.expected" placeholder="预期接下来会怎么走"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <!-- ★ 2026-09-25（A4）：**结构化触发条件** —— 选填。
             写进去后，盘中由系统（plan_trigger_loop，每 60s）自动比对行情并推企微，
             不用盯盘；不填则该条不参与触发判断（老计划行为不变）。 -->
        <div>
          <label class="text-xs text-muted">计划类型</label>
          <select v-model="form.plan_type"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50">
            <option value="trial">试仓</option>
            <option value="add">加仓</option>
          </select>
        </div>
        <div>
          <label class="text-xs text-muted">高开试仓阈值 %</label>
          <input v-model.number="form.trigger_high_open" type="number" step="0.1" placeholder="如 3（高开≥3% 提示）"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div class="md:col-span-2">
          <label class="text-xs text-muted">放量过价</label>
          <input v-model.number="form.trigger_volume_break" type="number" step="0.001" placeholder="站上此价且当日涨幅≥1% 提示"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div class="md:col-span-2"></div>
      </div>
      <div class="flex gap-2 mt-3">
        <button @click="submitForm" class="px-4 py-1 rounded text-xs bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30">添加</button>
        <button @click="resetForm" class="px-4 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200">取消</button>
        <span v-if="formError" class="text-xs text-red-400 self-center">{{ formError }}</span>
      </div>
    </div>

    <!-- 空状态 -->
    <div v-if="!plans.length" class="bg-card border border-border rounded-lg p-12 text-center text-muted">
      <div class="text-sm">还没有交易计划</div>
      <div class="text-xs mt-2">评分高的票不等于立即买入。分析后判断买点，记录理由，系统会自动跟踪验证你的判断。</div>
    </div>

    <!-- 计划表格 -->
    <div v-else class="bg-card border border-border rounded-lg overflow-hidden overflow-x-auto">
      <table class="w-full text-sm whitespace-nowrap">
        <thead>
          <tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2.5 px-3">名称/代码</th>
            <th class="text-right py-2.5 px-3">现价</th>
            <th class="text-right py-2.5 px-3">距买点</th>
            <th class="text-right py-2.5 px-3">买点</th>
            <th class="text-right py-2.5 px-3">止损</th>
            <th class="text-right py-2.5 px-3">目标</th>
            <th class="text-center py-2.5 px-3">盈亏比</th>
            <th class="text-center py-2.5 px-3">状态</th>
            <!-- ★ 2026-11-18：模拟仓（自动建/自动平/记账），不是纸面推演 -->
            <th class="text-right py-2.5 px-3">模拟仓</th>
            <!-- ★ A4：结构化触发条件（盘中由系统比对并推企微） -->
            <th class="text-left py-2.5 px-3">触发条件</th>
            <th class="text-right py-2.5 px-3">T+1</th>
            <th class="text-left py-2.5 px-3">理由/预期</th>
            <th class="text-center py-2.5 px-3">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in tableRows" :key="row.plan.id"
            class="border-b border-border/50 hover:bg-white/3 transition-colors">
            <!-- 名称/代码 -->
            <td class="py-2 px-3">
              <div class="cursor-pointer hover:text-accent inline-block" @click="goDetail(row.plan.code)">{{ row.plan.name }}</div>
              <div class="text-muted font-mono text-xs">
                <a :href="xqUrl(row.plan.code)" target="_blank" rel="noopener" class="hover:text-accent hover:underline">{{ row.plan.code }}</a>
              </div>
              <!-- ★ 2026-12-06（用户："交易计划里面也需要做下标记"）：来源徽章，
                   与「交易总览」同口径。实测 waiting 14 只全是 t_build（做T台自动建），
                   不标出来用户会以为都是自己登记的。 -->
              <div class="mt-0.5">
                <span v-if="row.plan.plan_type === 't_build'"
                  class="px-1 py-0.5 rounded text-[9px] bg-amber-500/15 text-amber-300 border border-amber-500/25"
                  title="做T台「选池即建仓」自动建的建仓点计划：为获得做T底仓，命中后系统建模拟底仓（非真实下单）">
                  ◇做T建</span>
                <span v-else
                  class="px-1 py-0.5 rounded text-[9px] bg-cyan-500/15 text-cyan-300 border border-cyan-500/25"
                  title="你在交易计划/战法/个股详情页手工登记的买卖计划">
                  ●手工</span>
              </div>
            </td>
            <!-- 现价 -->
            <td class="py-2 px-3 text-right font-mono">{{ row.price || '-' }}</td>
            <!-- 距买点 -->
            <td class="py-2 px-3 text-right font-mono text-xs" :class="row.distanceClass">
              {{ row.distanceText }}
            </td>
            <!-- 买点/止损/目标 -->
            <td class="py-2 px-3 text-right font-mono">{{ row.plan.buy_price }}</td>
            <td class="py-2 px-3 text-right font-mono text-red-400/80">{{ row.plan.stop_loss }}</td>
            <td class="py-2 px-3 text-right font-mono text-emerald-400/80">{{ row.plan.target }}</td>
            <!-- 盈亏比 -->
            <td class="py-2 px-3 text-center font-mono" :class="row.rrClass">{{ row.rrText }}</td>
            <!-- 状态 -->
            <td class="py-2 px-3 text-center">
              <span class="px-2 py-0.5 rounded-full text-xs" :class="statusBadgeClass(row.plan.status)">
                {{ statusLabel(row.plan.status) }}
              </span>
            </td>
            <!-- ★ 2026-11-18：模拟仓状态/盈亏（系统自动建平，非真实资金） -->
            <td class="py-2 px-3 text-right font-mono text-xs" :title="simTitle(row.plan)">
              <span v-if="!simOf(row.plan)" class="text-muted">—</span>
              <span v-else-if="simOf(row.plan).status === 'holding'" class="text-sky-300">
                持 {{ simOf(row.plan).shares }}股 @{{ simOf(row.plan).cost }}</span>
              <span v-else-if="simOf(row.plan).pnl != null"
                    :class="simOf(row.plan).pnl >= 0 ? 'text-rise' : 'text-fall'">
                {{ simOf(row.plan).pnl >= 0 ? '+' : '' }}{{ simOf(row.plan).pnl }}元
                ({{ simOf(row.plan).pnl >= 0 ? '+' : '' }}{{ simOf(row.plan).pnl_pct }}%)</span>
              <span v-else class="text-muted">已平</span>
            </td>
            <!-- ★ A4 触发条件：只显示**已设置**的项；全空 ⇒ 显示"—（仅三维价位）" -->
            <td class="py-2 px-3 text-xs">
              <div class="flex flex-wrap gap-1">
                <!-- ★ 2026-12-06 审查修复：`plan_type` 一个字段两套语义 ——
                     t_build=来源（做T台自动建），add/trial=手工建仓方式。
                     t_build 计划没有"加仓/试仓"概念，强行显示"试仓"是错的。 -->
                <span v-if="row.plan.plan_type !== 't_build'"
                  class="px-1 rounded bg-card border border-border text-muted text-[10px]">
                  {{ row.plan.plan_type === 'add' ? '加仓' : '试仓' }}</span>
                <span v-if="row.plan.trigger_high_open"
                      class="px-1 rounded bg-amber-500/10 border border-amber-500/25 text-amber-300 text-[10px]"
                      :title="`开盘涨幅 ≥ ${row.plan.trigger_high_open}% 时提示试仓`">
                  高开≥{{ row.plan.trigger_high_open }}%</span>
                <span v-if="row.plan.trigger_volume_break"
                      class="px-1 rounded bg-rose-500/10 border border-rose-500/25 text-rose-300 text-[10px]"
                      :title="`现价站上 ${row.plan.trigger_volume_break} 且当日涨幅 ≥1% 时提示执行`">
                  放量过 {{ row.plan.trigger_volume_break }}</span>
                <span v-if="!row.plan.trigger_high_open && !row.plan.trigger_volume_break"
                      class="text-muted text-[10px]">—（仅三维价位）</span>
              </div>
            </td>
            <!-- T+1 -->
            <td class="py-2 px-3 text-right font-mono text-xs">
              <span v-if="row.t1Perf !== null" :class="row.t1Perf >= 0 ? 'text-rise' : 'text-fall'">
                {{ row.t1Perf >= 0 ? '+' : '' }}{{ row.t1Perf.toFixed(2) }}%
              </span>
              <span v-else class="text-muted">-</span>
            </td>
            <!-- 理由/预期 -->
            <td class="py-2 px-3 max-w-xs">
              <div class="text-xs truncate" :title="row.plan.reason">{{ row.plan.reason || '-' }}</div>
              <div class="text-[10px] text-muted truncate" v-if="row.plan.expected" :title="row.plan.expected">预期：{{ row.plan.expected }}</div>
            </td>
            <!-- 操作 -->
            <td class="py-2 px-3 text-center">
              <button @click="confirmRemove(row.plan)" class="text-xs text-red-400 hover:underline">删除</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 规则说明 -->
    <div class="bg-card border border-border rounded-lg p-4 text-xs text-muted">
      <div class="font-semibold text-gray-300 mb-2">交易计划说明</div>
      <div class="space-y-2">
        <div><span class="text-blue-400">等待</span>：价格还在买点上方，等回调到买点</div>
        <div><span class="text-blue-400">已触及</span>：价格到达买点，开始 T+1 跟踪（A股 T+1，次日才能卖）</div>
        <div><span class="text-emerald-400">达目标✓</span>：价格触及目标价，计划验证成功</div>
        <div><span class="text-red-400">破止损✗</span>：价格跌破止损价，计划验证失败</div>
        <div class="pt-1 border-t border-border/50">
          <span class="text-sky-300">模拟仓</span>：价格触及买点时系统**自动建模拟仓**（按建议股数、以触发价成交），
          触及目标/止损时**自动平仓并记账**；这一列是模拟成交的真实结果，**不涉及真实资金**。
          状态列的「达目标✓」只是价位验证，两者可能不同步 —— 以模拟仓列的盈亏为准。
        </div>
        <div class="pt-2 border-t border-border">
          <span class="text-gray-300">盈亏比</span> = (目标-买点)/(买点-止损)。≥2 绿色（高质量），1~2 黄色（及格），&lt;1 红色（不值得做）
        </div>
        <div>
          <span class="text-gray-300">T+1</span>：触及买点后，次日的涨跌幅（基于次日首次刷新价近似）。
          <span class="text-amber-400">注：实时接口无历史分时，T+1 为近似值，精确回填需 K线接口（二期）</span>
        </div>
      </div>
    </div>
    </template><!-- /计划列表 -->
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { getStockRealtime, searchStock, getTTradeSim, getTTradeTimeline,
  getTTradeManualGate, setTTradeManualGate, getTTradeSimPerf } from '../api'
import {
  useTradePlans, addPlan, removePlan, evaluatePlanStatus,
  calcRiskReward, calcDistanceToBuy, calcT1Performance,
  usePlansSummary, exportPlansJSON, importPlansJSON,
} from '../composables/useTradePlans'
import { isTradingTime, getRefreshInterval } from '../composables/usePortfolio'
import {
  supported as notifSupported, permission as notifPermission,
  enabled as notifEnabled, requestPermission, disable as disableNotification,
  checkPlansNotify,
} from '../composables/useNotifications'
import { xqUrl } from '../composables/displayMeta'
// ★ 2026-12-05：个股展示统一用 StockName（名称带代码、名称跳详情、代码跳雪球）
//   规范见 .codebuddy/skills/个股展示规范 —— 手写 code/name 两段很容易漏代码。
import StockName from '../components/StockName.vue'
// ★ 2026-12-06（H1）：时间线统一组件（与交易总览页共用）
import TradeTimeline from '../components/trade/TradeTimeline.vue'

const router = useRouter()
const { plans } = useTradePlans()

// ── 实时行情缓存 ──
const realtimeMap = ref({})
const loading = ref(false)
const countdown = ref(getRefreshInterval())
const tradingNow = ref(isTradingTime())
let timer = null

const summary = usePlansSummary(realtimeMap)

// ── 手动「今日禁止买入」闸 + 对照影子（★ 2026-12-26 用户需求）──
const gate = ref({ date: '', block_buy: false, note: '', updated_at: '' })
const gateShadow = ref({ open: 0, closed: 0, win: 0, total_pnl: 0, items: [] })
const gateBusy = ref(false)
const gateErr = ref('')

async function loadGate() {
  try {
    const { data } = await getTTradeManualGate()
    if (data) {
      gate.value = data
      if (data.shadow) gateShadow.value = data.shadow
    }
  } catch (e) {
    // 手动闸加载失败不影响交易计划列表（静默保留上次值）
  }
}

async function toggleManualGate() {
  gateBusy.value = true
  gateErr.value = ''
  try {
    const next = !gate.value.block_buy
    const { data } = await setTTradeManualGate({
      block_buy: next,
      note: next ? '盘前主观判断大利空·今日禁止买入' : '',
    })
    if (data) gate.value = { ...gate.value, ...data }
    await loadGate()
  } catch (e) {
    gateErr.value = (e && e.message) || '操作失败'
  } finally {
    gateBusy.value = false
  }
}

// ── 模拟底仓绩效卡片（★ 2026-12-26 用户：「胜率/盈亏比/持有期/target vs stop 做成页面卡片」）──
const simPerf = ref(null)
const simPerfT = computed(() => {
  const r = simPerf.value && simPerf.value.closed && simPerf.value.closed.by_reason
  return (r && r.target) || null
})
const simPerfS = computed(() => {
  const r = simPerf.value && simPerf.value.closed && simPerf.value.closed.by_reason
  return (r && r.stop) || null
})
async function loadSimPerf() {
  try {
    const { data } = await getTTradeSimPerf()
    if (data && data.closed) simPerf.value = data
  } catch (e) {
    // 绩效卡片加载失败不影响计划列表（静默保留上次值）
  }
}

// ══════════════════════════════════════════════════════════════════════════
//  时间线（模拟持仓 + 做T 的统一事件流）—— 2026-12-05
//
//  【为什么要有】
//    `t_sim_positions`（模拟底仓）和 `t_trades`（做T流水）是两套数据：
//    这里看到"模拟仓持有中"，做T 页看到"今日 3 笔已平"，**但看不出二者的因果** ——
//    "09:37 按计划建底仓 → 11:07 对它做T买入 → 14:50 做T平仓 → 次日 10:20 模拟平仓"。
//    本视图把两类事件按 `ts`（精确到秒）排成一条线。
//
//  【筛选维度（4 个 + 快捷区间）】
//    · 快捷：今日 / 近7日 / 近30日 / 全部
//    · 日期范围  from ~ to（自定义时清空快捷）
//    · 股票代码
//    · 类型      全部 / 仅模拟仓 / 仅做T
// ══════════════════════════════════════════════════════════════════════════
// ★ 2026-12-06（H1 修复断点）：支持 `?view=timeline` 深链 ——
//   此前交易总览页的"去时间线 →"落到本页，但默认 view='plans'，
//   用户看到的是计划列表而非时间线（实际断点）。
const _route = useRoute()
const view = ref(_route.query.view === 'timeline' ? 'timeline' : 'plans')
const tl = ref({ events: [], stats: { total: 0, sim_pnl: 0, t_pnl: 0 } })
const tlLoading = ref(false)
const tlFilter = reactive({ from: '', to: '', code: '', kinds: '', quick: 'all' })
// ★ 2026-12-05（用户："按时刻升序降序"）：排序方向可切换（后端固定升序，
//   前端 reverse 即可，不重复请求）。
// ★★ 2026-12-13（用户："筛选条件默认改为按时刻降序"）：默认 asc → **desc**。
//   理由：复盘时最关心"最近发生了什么"，最新的在顶部才不用往下翻。
const tlOrder = ref('desc')   // asc | desc

const tlQuick = [
  // ★ 2026-12-05（用户："今日改为最近交易日"）：周末/节假日点"今日"必空
  //   （实测 12-05 周六），改为用后端返回的 `latest_day`（= backtest_prices MAX(date)，
  //   实测 2026-12-04）当"最近交易日"。
  { key: 'latest', label: '最近交易日', days: 0 },
  { key: '7d', label: '近7日', days: 7 },
  { key: '30d', label: '近30日', days: 30 },
  { key: 'all', label: '全部', days: null },
]

// ★ 2026-12-06（H1）：`tlEvents` 已下沉到 `TradeTimeline`（`:order` 控制方向）

function _localDate(d) {
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

async function applyQuick(key) {
  const q = tlQuick.find((x) => x.key === key)
  tlFilter.quick = key
  // ★ 2026-12-05 审查修复：首屏竞态 —— 用户切到时间线后立刻点"最近交易日"
  //   时 `latest_day` 还没从后端拿到，原逻辑回退到"今天"⇒ 周末必空。
  //   ⇒ 先等一次**无过滤**的 timeline 拿到 `latest_day` 再算日期。
  if (key === 'latest' && !tl.value.latest_day) {
    await loadTimeline()
  }
  if (!q || q.days == null) {
    tlFilter.from = ''
    tlFilter.to = ''
  } else {
    // "最近交易日"：用后端给的数据日（周末/节假日也不会查空）
    const to = (key === 'latest' && tl.value.latest_day)
      ? tl.value.latest_day
      : _localDate(new Date())
    if (q.days === 0) {
      tlFilter.from = to
      tlFilter.to = to
    } else {
      const f = new Date(to + 'T00:00:00')
      f.setDate(f.getDate() - q.days)
      tlFilter.from = _localDate(f)
      tlFilter.to = to
    }
  }
  loadTimeline()
}

async function loadTimeline() {
  tlLoading.value = true
  try {
    const r = await getTTradeTimeline({
      day_from: tlFilter.from || undefined,
      day_to: tlFilter.to || undefined,
      code: tlFilter.code || undefined,
      kinds: tlFilter.kinds || undefined,
      limit: 500,
    })
    const d = (r && r.data) || r || {}
    tl.value = {
      events: d.events || [],
      // 统计由后端基于**过滤后全量**算（不受 limit 截断影响）
      stats: Object.assign({ total: 0, sim_pnl: 0, t_pnl: 0 }, d.stats || {}),
      // ★ 最近交易日（"今日"快捷按钮用；周末/节假日回落到有数据那天）
      latest_day: d.latest_day || tl.value.latest_day || '',
    }
  } catch (e) {
    console.error('loadTimeline failed', e)
    // ★ 2026-12-05 审查修复：失败时保留 `latest_day` —— 否则请求一失败
    //   快捷按钮就退化回"今天"，周末必空（与成功分支的保留逻辑对齐）。
    tl.value = {
      events: [], stats: { total: 0, sim_pnl: 0, t_pnl: 0 },
      latest_day: tl.value.latest_day || '',
    }
  } finally {
    tlLoading.value = false
  }
}

// ★ 2026-12-06（H1）：`dotClass` / `isDayStart` / `tagClass` 已下沉到
//   `components/trade/TradeTimeline.vue`（唯一实现，避免两份配色漂移）。

// 首次切到时间线才请求（不拖慢计划页首屏）
watch(view, (v) => {
  if (v === 'timeline' && !tl.value.events.length) loadTimeline()
})
// ★ 2026-11-18：模拟仓（按 plan_id 索引）。系统自动建平、自动记账，不花真钱。
//   与页面本地状态机的"达目标✓"不同 —— 这一列是**真实模拟成交**的结果。
const simByPlan = ref({})
function simOf(plan) { return simByPlan.value[plan.id] || null }
function simTitle(plan) {
  const s = simOf(plan)
  if (!s) return '到买点时系统自动建模拟仓（未真实下单）'
  if (s.status === 'holding') return `模拟持仓 ${s.shares} 股，成本 ${s.cost}（触发价）`
  return `模拟平仓 ${s.close_price}（${s.close_reason || '目标/止损'}），盈亏 ${s.pnl} 元`
}

// ── 通知开关 ──
async function toggleNotification() {
  if (notifEnabled.value) disableNotification()
  else {
    const ok = await requestPermission()
    if (!ok && notifPermission.value === 'denied') {
      alert('浏览器通知权限已被拒绝，请在浏览器设置中允许后重试。')
    }
  }
}

// ── 添加表单 ──
const showAddForm = ref(false)
const form = reactive({ code: '', name: '', buy_price: null, stop_loss: null, target: null, reason: '', expected: '',
  // ★ 2026-09-25（A4）：结构化触发条件 —— 盘前把"什么情况才动手"写进计划，
  //   盘中由 plan_trigger_loop 每 60s 比对行情并推企微 ⇒ 到点只执行、不临场决策。
  plan_type: 'trial', trigger_high_open: null, trigger_volume_break: null })
const formError = ref('')
const searchResults = ref([])
const showSearchDropdown = ref(false)
let searchTimer = null

function toggleAddForm() {
  showAddForm.value = !showAddForm.value
  if (!showAddForm.value) resetForm()
}
function resetForm() {
  showAddForm.value = false
  form.code = ''; form.name = ''
  form.buy_price = null; form.stop_loss = null; form.target = null
  form.reason = ''; form.expected = ''
  // ★ A4：触发条件也要重置，否则下一个计划会继承上一个的条件（静默出错）
  form.plan_type = 'trial'; form.trigger_high_open = null; form.trigger_volume_break = null
  formError.value = ''; searchResults.value = []
}
function onCodeSearch() {
  clearTimeout(searchTimer)
  const kw = form.code?.trim()
  if (!kw) { searchResults.value = []; return }
  searchTimer = setTimeout(async () => {
    try { const { data } = await searchStock(kw); searchResults.value = data || [] }
    catch { searchResults.value = [] }
  }, 300)
}
function pickStock(r) {
  form.code = r.code; form.name = r.name
  searchResults.value = []; showSearchDropdown.value = false
}
function hideDropdown() { setTimeout(() => { showSearchDropdown.value = false }, 200) }

// 盈亏比实时预览
const previewRR = computed(() => {
  if (!form.buy_price || !form.stop_loss || !form.target) return null
  const reward = form.target - form.buy_price
  const risk = form.buy_price - form.stop_loss
  if (risk <= 0) return null
  return reward / risk
})
const previewRRText = computed(() => {
  const rr = previewRR.value
  if (rr == null) return '-'
  if (rr < 0) return '止损/目标设错'
  return '1 : ' + rr.toFixed(2)
})
const previewRRClass = computed(() => {
  const rr = previewRR.value
  if (rr == null) return 'text-muted'
  if (rr < 0) return 'text-red-400'
  if (rr >= 2) return 'text-emerald-400'
  if (rr >= 1) return 'text-amber-400'
  return 'text-red-400'
})

function submitForm() {
  if (!/^\d{6}$/.test(form.code)) { formError.value = '代码必须是 6 位数字'; return }
  if (!form.buy_price || form.buy_price <= 0) { formError.value = '买点价必须 > 0'; return }
  if (!form.stop_loss || form.stop_loss >= form.buy_price) { formError.value = '止损价必须 < 买点价'; return }
  if (!form.target || form.target <= form.buy_price) { formError.value = '目标价必须 > 买点价'; return }
  addPlan({
    code: form.code, name: form.name || form.code,
    buy_price: form.buy_price, stop_loss: form.stop_loss, target: form.target,
    reason: form.reason, expected: form.expected,
    // ★ A4 结构化触发条件（空值 ⇒ 该条不参与触发判断）
    plan_type: form.plan_type || 'trial',
    trigger_high_open: form.trigger_high_open || null,
    trigger_volume_break: form.trigger_volume_break || null,
  })
  resetForm()
  refresh()
}

function confirmRemove(plan) {
  if (confirm(`确认删除「${plan.name}」的交易计划？`)) {
    removePlan(plan.id)
    delete realtimeMap.value[plan.code]
  }
}

async function handleImport(e) {
  const file = e.target.files?.[0]
  if (!file) return
  try { await importPlansJSON(file); alert('导入成功'); refresh() }
  catch (err) { alert('导入失败：' + err.message) }
  e.target.value = ''
}

// ── 表格行数据 ──
const tableRows = computed(() => {
  return plans.value.map(plan => {
    const realtime = realtimeMap.value[plan.code]
    const price = realtime?.price || 0
    const distance = calcDistanceToBuy(plan, price)
    const rr = calcRiskReward(plan)
    const t1Perf = calcT1Performance(plan)
    return { plan, price, distance, rr, t1Perf,
      distanceText: distance != null ? (distance >= 0 ? '+' : '') + distance.toFixed(2) + '%' : '-',
      distanceClass: distance != null && distance <= 0 && plan.status === 'waiting' ? 'text-emerald-400 font-bold' : distance != null && distance > 0 ? 'text-muted' : 'text-muted',
      rrText: rr == null ? '-' : '1:' + rr.toFixed(2),
      rrClass: rr == null ? 'text-muted' : rr >= 2 ? 'text-emerald-400' : rr >= 1 ? 'text-amber-400' : 'text-red-400',
    }
  })
})

// ── 刷新：拉行情 + 状态机判定 + 通知检查 ──
async function refresh() {
  loadGate()
  loadSimPerf()
  if (!plans.value.length) return
  loading.value = true
  countdown.value = 0

  const promises = plans.value.map(p =>
    getStockRealtime(p.code).then(({ data }) => {
      if (data && data.price > 0) {
        realtimeMap.value[p.code] = data
        if (data.name) {
          const item = plans.value.find(x => x.id === p.id)
          if (item && item.name !== data.name) item.name = data.name
        }
        // ★ 状态机判定：更新 plan 的 status 和跟踪字段
        const item = plans.value.find(x => x.id === p.id)
        if (item) evaluatePlanStatus(item, data)
      }
    }).catch(() => {})
  )

  // ★ 2026-11-18：模拟仓（自动建/自动平/记账的真实结果）。
  //   ⚠️ 失败静默保留上次值（铁律 11）—— 不能因为这一列挂了就把整张表刷空。
  getTTradeSim().then(({ data }) => {
    const m = {}
    for (const s of (data && data.data) || []) {
      if (s.plan_id) m[s.plan_id] = s
    }
    simByPlan.value = m
  }).catch(() => {})

  Promise.allSettled(promises).finally(() => {
    // 持久化状态变化 + 通知检查
    localStorage.setItem('trade_plans', JSON.stringify(plans.value))
    checkPlansNotify(plans.value)
    loading.value = false
    tradingNow.value = isTradingTime()
    countdown.value = getRefreshInterval()
  })
}

// ── 倒计时轮询 ──
function startTimer() {
  stopTimer()
  timer = setInterval(() => {
    // 非交易时段不轮询（节省资源，数据不会变）
    if (!isTradingTime()) {
      tradingNow.value = false
      return
    }
    tradingNow.value = true
    countdown.value--
    if (countdown.value <= 0) refresh()
  }, 1000)
}
function stopTimer() { if (timer) { clearInterval(timer); timer = null } }

// ── 样式 helper ──
function statusBadgeClass(s) {
  return {
    waiting: 'bg-gray-500/20 text-gray-400',
    hit: 'bg-blue-500/20 text-blue-400',
    holding: 'bg-sky-500/20 text-sky-300',   // ★ 2026-11-18：模拟仓已建，等待目标/止损
    filled: 'bg-sky-500/20 text-sky-300',     // 历史遗留状态（旧版建仓后置 filled）
    targeted: 'bg-emerald-500/20 text-emerald-400',
    stopped: 'bg-red-500/20 text-red-400',
    expired: 'bg-amber-500/20 text-amber-400',
  }[s] || 'bg-gray-500/20 text-gray-400'
}
function statusLabel(s) {
  return {
    waiting: '等待', hit: '已触及',
    holding: '模拟持仓中', filled: '模拟持仓中',   // ★ 2026-11-18
    targeted: '达目标✓', stopped: '破止损✗', expired: '错过',
  }[s] || s
}

function goDetail(code) { router.push(`/stock/${code}`) }

watch(() => plans.value.length, (n, old) => { if (n > (old || 0)) refresh() })

onMounted(() => {
  refresh()
  startTimer()
  // 从数据库同步交易计划
  import('../composables/useTradePlans.js').then(m => m.syncFromServer())
  // ★ 2026-12-06（H1）：`?view=timeline` 深链进入时 `watch(view)` **不会触发**
  //   （初始值就是 'timeline'，watch 非 immediate）⇒ 必须在这里主动加载一次，
  //   否则页面是空的时间线。
  if (view.value === 'timeline') loadTimeline()
})
onBeforeUnmount(() => { stopTimer() })
</script>
