<template>
  <div class="fade-in space-y-4">
    <!-- 系统状态条（数据源健康 / 配置 / LLM 用量） -->
    <div class="bg-card border border-border rounded-lg p-3 flex items-center justify-between flex-wrap gap-x-4 gap-y-1 text-xs">
      <div class="flex items-center gap-3 flex-wrap">
        <span class="text-muted">调度器</span>
        <span :class="status.running ? 'text-emerald-400' : 'text-red-400'">{{ status.running ? '运行中' : '未运行' }}</span>
        <span class="text-muted">|</span>
        <span v-if="!status.sources">数据源加载中...</span>
        <span v-for="(h, key) in status.sources" :key="key" :title="`成功率${h.ok_rate ?? '-'}%${h.last_error ? '，最近错误: ' + h.last_error : ''}`">
          {{ h.name }}
          <span v-if="h.status === '健康'" class="text-emerald-400">✓</span>
          <span v-else-if="h.status === '异常'" class="text-red-400 font-bold">✗</span>
          <span v-else class="text-muted">·</span>
        </span>
        <span class="text-muted">|</span>
        <span>微信 <span :class="status.config?.wechat_configured ? 'text-emerald-400' : 'text-muted'">{{ status.config?.wechat_configured ? '✓' : '未配置' }}</span></span>
      </div>
      <div class="flex items-center gap-3">
        <span v-if="status.llm_usage?.today" class="text-muted" :class="{'text-amber-400': status.llm_usage.remaining_today <= 5}">
          今日 LLM {{ status.llm_usage.today.calls }}/{{ status.llm_usage.daily_limit }} 次 ·
          {{ fmtTokens(status.llm_usage.today.prompt_tokens + status.llm_usage.today.completion_tokens) }}token
          <span v-if="status.llm_usage.blocked_reason" class="text-red-400">（{{ status.llm_usage.blocked_reason }}）</span>
        </span>
        <span class="text-muted">上次轮询 {{ fmtBjTime(status.last_flash_poll?.time) }}</span>
        <button @click="ingest" :disabled="ingesting"
          class="bg-white/5 border border-border rounded px-3 py-1 text-gray-300 hover:bg-white/10 disabled:opacity-40">
          {{ ingesting ? '拉取中...' : '立即拉取' }}
        </button>
      </div>
    </div>

    <!-- Tab -->
    <div class="bg-card border border-border rounded-lg p-3">
      <div class="flex gap-2 flex-wrap">
        <button v-for="tab in tabs" :key="tab.key" @click="switchTab(tab.key)"
          :class="activeTab === tab.key ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
          class="px-3 py-1 rounded text-xs transition-colors">
          {{ tab.label }}
        </button>
      </div>
    </div>

    <!-- ══════════ Tab 1: 今日诊断 ══════════ -->
    <div v-if="activeTab === 'diagnosis'" class="space-y-4">
      <div v-if="!diag" class="bg-card border border-border rounded-lg p-12 text-center text-muted">
        暂无诊断记录——需配置 FLASH_COOKIE + LLM_API_KEY，等调度器抓到新事件后自动生成。
      </div>
      <template v-else>
        <!-- ★ 2026-12-27：历史诊断回溯（取最近 20 条，切换零后端请求） -->
        <div v-if="diagList.length > 1" class="bg-card border border-border rounded-lg p-3">
          <div class="flex items-center justify-between gap-2 text-xs mb-2">
            <span class="text-muted">历史诊断（最近 {{ diagList.length }} 条，最新在前）· 点选回看</span>
            <button v-if="diagIdx > 0" @click="diagIdx = 0"
              class="text-accent hover:underline shrink-0">回到最新</button>
          </div>
          <div class="flex gap-1.5 overflow-x-auto pb-1">
            <button v-for="(d, i) in diagList" :key="d.time + '-' + i" @click="diagIdx = i"
              class="px-2.5 py-1 rounded text-xs whitespace-nowrap shrink-0 border transition-colors"
              :class="diagIdx === i
                ? 'bg-accent/20 text-accent border-accent/40 font-semibold'
                : 'bg-white/5 text-muted hover:text-gray-200 border-transparent'">
              {{ fmtDiagChip(d.time) }}
              <span v-if="i === 0" class="text-[10px] opacity-70">最新</span>
            </button>
          </div>
        </div>

        <!-- 生成时间：非今日时明确标注，避免把几天前的旧诊断当成今天的结论 -->
        <div v-if="diagTime" class="flex items-center gap-2 flex-wrap text-xs">
          <span class="text-muted">诊断生成于 {{ fmtBjTime(diagTime) }}</span>
          <span v-if="diagIdx > 0"
            class="px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-400 border border-sky-500/25 font-semibold">历史回看</span>
          <span v-else-if="diagIsToday"
            class="px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/25 font-semibold">今日</span>
          <span v-else
            class="px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/25 font-semibold">
            非今日 · 今日暂无新诊断
          </span>
          <!-- 说明为什么没有诊断：不是故障，是没达到触发门槛（仅最新一条且非今日时提示） -->
          <span v-if="diagIdx === 0 && !diagIsToday" class="text-[11px] text-muted">
            诊断只在新事件簇 / 升「爆」/ 重大更新时触发，已有事件的常规更新只推进游标、不重复送 LLM；
            企微收到的复盘与信号推送与此无关
          </span>
        </div>

        <!-- 诊断头部 -->
        <div class="bg-card border border-border rounded-lg p-4 grid grid-cols-2 md:grid-cols-4 gap-4">
          <div>
            <div class="text-xs text-muted mb-1">相关性状态</div>
            <div class="text-lg font-bold" :class="corrColor(diag.correlation_diagnosis?.correlation_state)">
              {{ diag.correlation_diagnosis?.correlation_state || '—' }}
            </div>
            <div class="text-xs text-muted">{{ diag.correlation_diagnosis?.d_state_type || '' }}</div>
          </div>
          <div>
            <div class="text-xs text-muted mb-1">当前阶段</div>
            <div class="text-lg font-bold font-mono">{{ diag.correlation_diagnosis?.current_phase || '—' }}</div>
          </div>
          <div>
            <div class="text-xs text-muted mb-1">市场情绪</div>
            <div class="text-lg font-bold">{{ diag.market_mood || '—' }}</div>
            <div class="text-xs text-muted">不确定性 {{ diag.uncertainty_level || '—' }}</div>
          </div>
          <div>
            <div class="text-xs text-muted mb-1">数据质量</div>
            <div class="text-lg font-bold" :class="diag.diagnostic_status?.data_quality === '充足' ? 'text-emerald-400' : 'text-amber-400'">
              {{ diag.diagnostic_status?.data_quality || '—' }}
            </div>
            <div class="text-xs text-muted">置信 {{ diag.diagnostic_status?.overall_confidence || '—' }}</div>
          </div>
        </div>

        <!-- 短内容模块合并一行：主导叙事 + 每日策略 -->
        <div class="grid md:grid-cols-2 gap-4">
          <div v-if="diag.dominant_narrative?.narrative" class="bg-card border border-border rounded-lg p-4">
            <div class="text-xs text-muted mb-1">主导叙事</div>
            <div class="text-sm text-gray-200">{{ diag.dominant_narrative.narrative }}</div>
            <div class="text-xs text-amber-400 mt-1" v-if="diag.dominant_narrative.fragility">
              脆弱点：{{ diag.dominant_narrative.fragility }}
            </div>
          </div>

          <div v-if="diag.daily_strategy" class="bg-card border border-border rounded-lg p-4">
            <h3 class="text-sm font-semibold mb-2">📅 交易策略 <span class="text-xs text-muted">（{{ diag.daily_strategy.max_position_confidence }}置信度）</span></h3>
            <div class="text-sm mb-2">总仓位：<span class="font-bold text-accent">{{ diag.daily_strategy.overall_position }}</span></div>
            <div class="text-xs text-gray-300 mb-2">{{ diag.daily_strategy.core_logic }}</div>
            <div class="flex flex-wrap gap-2 mt-2">
              <span v-for="k in diag.daily_strategy.key_risks" :key="k"
                class="px-1.5 py-0.5 rounded text-[11px] bg-red-500/10 text-red-400 border border-red-500/20">{{ k }}</span>
            </div>
          </div>
        </div>

        <!-- 情景推演 -->
        <div v-if="diag.scenarios?.length" class="bg-card border border-border rounded-lg p-4">
          <h3 class="text-sm font-semibold mb-3">🎭 情景推演</h3>
          <div class="grid md:grid-cols-2 gap-3">
            <div v-for="s in diag.scenarios" :key="s.scenario_name" class="p-3 bg-bg rounded-lg">
              <div class="text-sm font-bold text-gray-200">{{ s.scenario_name }} <span class="text-xs text-muted font-normal">（{{ s.probability_qualitative }}）</span></div>
              <div class="text-xs text-muted mt-1">油路：{{ s.oil_path }}</div>
              <div class="text-xs text-accent mt-1">触发观察：{{ s.trigger_to_watch }}</div>
              <div v-if="s.affected_etfs?.length" class="text-xs mt-1 text-muted">关联：{{ s.affected_etfs.join('、') }}</div>
            </div>
          </div>
        </div>

        <!-- 重点事件 -->
        <div v-if="diag.top_events?.length" class="bg-card border border-border rounded-lg p-4">
          <h3 class="text-sm font-semibold mb-3">🔍 重点事件（Top 5）</h3>
          <div class="space-y-3">
            <div v-for="(e, i) in diag.top_events.slice(0, 5)" :key="i" class="p-3 bg-bg rounded-lg">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="font-bold text-sm" :class="e.action === '加仓' || e.action === '埋伏' ? 'text-rise' : e.action === '减仓' ? 'text-fall' : 'text-amber-400'">
                  {{ e.action }} {{ e.target }}
                </span>
                <span v-if="e.time_sensitive" class="px-1.5 py-0.5 rounded text-[11px] bg-red-500/15 text-red-400 border border-red-500/20">紧急</span>
                <span class="text-xs text-muted">价值分 {{ e.value_score }} · {{ e.urgency }}</span>
              </div>
              <div class="text-xs text-gray-300 mt-1">{{ e.why }}</div>
              <div class="text-xs text-muted mt-1">链条：{{ e.transmission_chain }}</div>
            </div>
          </div>
        </div>
      </template>
    </div>

    <!-- ══════════ Tab 2: 复盘（按日期回溯 LLM 输出） ══════════ -->
    <!-- ★ 2026-12-06（M1）：复盘面板抽成 `ReviewPanel`（与 `/report` 复用同一份）。
         `v-if` 包裹 ⇒ 天然懒加载（不切到这个 tab 就不请求）。 -->
    <div v-if="activeTab === 'reviews'">
      <ReviewPanel />
      <div class="mt-2 text-[11px] text-muted">
        复盘结论（日报/周复盘）在
        <router-link to="/report" target="_blank" rel="noopener" class="text-accent hover:underline">每日日报 →</router-link>
      </div>
    </div>

    <!-- ══════════ Tab 3: 事件流 ══════════ -->
    <div v-if="activeTab === 'events'" class="bg-card border border-border rounded-lg overflow-hidden">
      <table class="w-full text-sm">
        <thead>
          <tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2.5 px-3">时间</th>
            <th class="text-left py-2.5 px-3">热度</th>
            <th class="text-left py-2.5 px-3">内容</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in events" :key="item.id" class="border-b border-border/50 hover:bg-white/3">
            <td class="py-2 px-3 text-muted font-mono text-xs whitespace-nowrap">{{ item.time?.slice(11) || item.time }}</td>
            <td class="py-2 px-3">
              <span :class="item.hot === '爆' ? 'text-red-400' : item.hot === '沸' ? 'text-orange-400' : 'text-amber-400'" class="text-xs font-bold">{{ item.hot }}</span>
            </td>
            <td class="py-2 px-3 text-gray-300 leading-snug">{{ item.content }}</td>
          </tr>
          <tr v-if="!events.length">
            <td colspan="3" class="py-12 text-center text-muted">暂无快讯——需配置 FLASH_COOKIE，或点击上方「立即拉取」</td>
          </tr>
        </tbody>
      </table>
      <div v-if="eventsTotal > eventSize" class="flex items-center justify-center gap-2 px-3 py-2 border-t border-border text-xs">
        <button @click="eventPage > 1 && (eventPage--, loadEvents())" :disabled="eventPage <= 1"
          class="px-2.5 py-1 rounded bg-white/5 hover:bg-white/10 disabled:opacity-30">上一页</button>
        <span class="text-muted">{{ eventPage }} / {{ Math.ceil(eventsTotal / eventSize) }}（共{{ eventsTotal }}条）</span>
        <button @click="eventPage++; loadEvents()" :disabled="eventPage >= Math.ceil(eventsTotal / eventSize)"
          class="px-2.5 py-1 rounded bg-white/5 hover:bg-white/10 disabled:opacity-30">下一页</button>
      </div>
    </div>

    <!-- ══════════ Tab 2.5: 检索（分类 + 搜索，2026-11-07） ══════════
         语料 = flash_news（热榜）+ jin10_tidy_news（整理稿）；两层分类：
         cluster（EVENT_CLUSTERS 写库打标）+ category（复用 policy_tone_watch 冻结词表）。
         只读检索工具——分类只是过滤维度，不构成多空信号（R2）。 -->
    <div v-if="activeTab === 'search'" class="space-y-3">
      <!-- 过滤条 -->
      <div class="bg-card border border-border rounded-lg p-3 space-y-2">
        <div class="flex gap-2 flex-wrap">
          <input v-model="sq" @keyup.enter="searchGo(1)"
            placeholder="搜关键词（如 互换便利 / 中央汇金 / 稳市机制 / 降准）"
            class="flex-1 min-w-[220px] bg-white/5 border border-border rounded px-3 py-1.5 text-xs outline-none focus:border-accent/50" />
          <select v-model="ssource" @change="searchGo(1)"
            class="bg-white/5 border border-border rounded px-2 py-1.5 text-xs">
            <option value="all">全部来源</option>
            <option value="flash">热榜快讯</option>
            <option value="tidy">金十整理稿</option>
          </select>
          <select v-model="sdays" @change="searchGo(1)"
            class="bg-white/5 border border-border rounded px-2 py-1.5 text-xs">
            <option :value="7">近 7 天</option>
            <option :value="30">近 30 天</option>
            <option :value="60">近 60 天</option>
            <option :value="120">近 120 天</option>
          </select>
          <button @click="searchGo(1)" :disabled="sLoading"
            class="px-3 py-1.5 rounded bg-accent/20 text-accent text-xs disabled:opacity-40">
            {{ sLoading ? '检索中…' : '搜索' }}</button>
          <button @click="resetSearch"
            class="px-3 py-1.5 rounded bg-white/5 text-muted text-xs hover:text-gray-200">重置</button>
          <button @click="doReclassify" :disabled="reclLoading"
            title="EVENT_CLUSTERS 关键词调整后，按最新口径重算窗口内热榜簇标记（幂等，只写 cluster 列）"
            class="px-3 py-1.5 rounded bg-white/5 text-muted text-xs hover:text-gray-200 disabled:opacity-40">
            {{ reclLoading ? '重算中…' : '重算分类' }}</button>
        </div>
        <!-- cluster chips（facet 数字=当前窗口+来源口径，不受其他筛选影响 ⇒ 稳定可点） -->
        <div class="flex gap-1.5 flex-wrap text-[11px]">
          <button @click="toggleCluster('')"
            :class="!sCluster ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-2 py-0.5 rounded">全部簇</button>
          <button v-for="c in sFacets.clusters" :key="c.name" @click="toggleCluster(c.name)"
            :class="sCluster === c.name ? 'bg-accent/20 text-accent' : (c.name === '其他' ? 'bg-white/5 text-muted/70 hover:text-gray-300' : 'bg-white/5 text-muted hover:text-gray-200')"
            class="px-2 py-0.5 rounded">{{ c.name }} {{ c.n }}</button>
        </div>
        <!-- 政策类别 chips（词表 = policy_tone_watch 冻结判据，单一事实源） -->
        <div class="flex gap-1.5 flex-wrap text-[11px]">
          <button @click="toggleCategory('')"
            :class="!sCategory ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-2 py-0.5 rounded">全部类别</button>
          <button v-for="c in sFacets.categories" :key="c.name" @click="toggleCategory(c.name)"
            :class="sCategory === c.name ? 'bg-accent/20 text-accent' : (c.name === 'reverse' ? 'bg-amber-500/10 text-amber-400 hover:text-amber-300' : 'bg-white/5 text-muted hover:text-gray-200')"
            class="px-2 py-0.5 rounded">{{ c.label }} {{ c.n }}</button>
        </div>
        <div v-if="sErr" class="text-xs text-red-400">{{ sErr }}</div>
      </div>

      <!-- 结果（按日分组） -->
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border text-xs text-muted flex justify-between flex-wrap gap-1">
          <span>共 <b class="text-gray-200">{{ searchTotal }}</b> 条命中</span>
          <span class="text-[10px]">分类=检索过滤维度，不构成多空信号；簇筛选只作用于热榜（整理稿无簇列）</span>
        </div>
        <template v-for="g in searchGroups" :key="g.day">
          <div class="px-3 py-1 bg-white/5 text-[11px] text-muted font-mono border-b border-border/40">
            {{ g.day }}（{{ g.items.length }}条）</div>
          <div v-for="it in g.items" :key="it.src + it.time"
            class="px-3 py-2 border-b border-border/40 hover:bg-white/3">
            <div class="flex items-center gap-2 flex-wrap text-[10px] mb-1">
              <span class="font-mono text-muted">{{ it.src === 'tidy' ? '整理稿' : (it.time?.slice(11, 16) || it.time) }}</span>
              <span class="px-1.5 rounded bg-white/5 text-muted">{{ it.src === 'tidy' ? '金十整理' : '热榜' }}</span>
              <span v-if="it.cluster" class="px-1.5 rounded bg-sky-500/10 text-sky-300">{{ it.cluster }}</span>
              <span v-for="c in it.cats" :key="c" class="px-1.5 rounded"
                :class="c === 'reverse' ? 'bg-amber-500/15 text-amber-400' : 'bg-emerald-500/10 text-emerald-300'">
                {{ catLabel(c) }}</span>
            </div>
            <p class="text-xs text-gray-300 leading-snug break-words" v-html="hl(it)"></p>
          </div>
        </template>
        <div v-if="!searchItems.length && !sLoading" class="py-10 text-center text-muted text-xs">
          无命中——换个词或放宽窗口试试（热榜语料 ~44 条/天，常规词可能本来就少）
        </div>
        <div v-if="searchTotal > searchSize"
          class="flex items-center justify-center gap-2 px-3 py-2 border-t border-border text-xs">
          <button @click="searchPage > 1 && (searchPage--, loadSearch())" :disabled="searchPage <= 1"
            class="px-2.5 py-1 rounded bg-white/5 hover:bg-white/10 disabled:opacity-30">上一页</button>
          <span class="text-muted">{{ searchPage }} / {{ Math.ceil(searchTotal / searchSize) }}（共{{ searchTotal }}条）</span>
          <button @click="searchPage++; loadSearch()" :disabled="searchPage >= Math.ceil(searchTotal / searchSize)"
            class="px-2.5 py-1 rounded bg-white/5 hover:bg-white/10 disabled:opacity-30">下一页</button>
        </div>
      </div>
    </div>

    <!-- ══════════ Tab 3: 信号跟踪 ══════════ -->
    <div v-if="activeTab === 'signals'" class="space-y-4">
      <!-- ★★★ 2026-12-06（M2 降级版）：**信号源导航**。
           本站的"信号"分散在 5 处，且**语义不同、不能强行合并成一张表**：
             · 本页 = ETF 方向信号（有方向/入场/止损/止盈/状态机）
             · 战法 = 个股形态命中（一次性扫描结果）
             · 盯盘 = 盘中事件（突破/跌破/大单）
             · 异动 = 个股异动信号（单票）
             · 闸门 = 评分 ready 状态（不是事件）
           统一字段会抹平这些差异 ⇒ 这里只做**指路**，不合并数据。 -->
      <div class="bg-card border border-border rounded-lg px-3 py-2 flex items-center gap-2 flex-wrap text-[11px]">
        <span class="text-muted">本站共 5 类信号，本页是「ETF 方向信号」：</span>
        <router-link to="/strategies" target="_blank" rel="noopener"
          class="text-accent hover:underline">战法形态命中 →</router-link>
        <router-link to="/watch-radar" target="_blank" rel="noopener"
          class="text-accent hover:underline">盘中突破/大单 →</router-link>
        <router-link to="/score" target="_blank" rel="noopener"
          class="text-accent hover:underline">闸门 ready + 异动 →</router-link>
      </div>

      <!-- 绩效 -->
      <div class="grid grid-cols-2 md:grid-cols-6 gap-3">
        <StatBox label="总交易" :value="signals.performance?.total ?? 0" />
        <StatBox label="胜率" :value="(signals.performance?.winRate ?? 0) + '%'" :color="parseFloat(signals.performance?.winRate) >= 50 ? 'text-rise' : 'text-fall'" />
        <StatBox label="盈/亏" :value="`${signals.performance?.wins ?? 0}/${signals.performance?.losses ?? 0}`" />
        <StatBox label="盈亏比" :value="signals.metrics?.profitFactor ?? '-'" />
        <StatBox label="最大回撤" :value="signals.metrics ? '-' + signals.metrics.maxDrawdown + '%' : '-'" />
        <StatBox label="活跃信号" :value="signals.activeSignals?.length ?? 0" color="text-accent" />
      </div>

      <!-- 活跃信号表 -->
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold">🎯 活跃信号（waiting/active）</div>
        <table class="w-full text-sm">
          <thead>
            <tr class="border-b border-border text-muted text-xs">
              <th class="text-left py-2 px-3">ETF</th>
              <th class="text-center py-2 px-3">方向</th>
              <th class="text-center py-2 px-3">状态</th>
              <th class="text-right py-2 px-3">入场</th>
              <th class="text-right py-2 px-3">止损</th>
              <th class="text-right py-2 px-3">止盈</th>
              <th class="text-right py-2 px-3">技术分</th>
              <th class="text-right py-2 px-3">现价</th>
              <th class="text-left py-2 px-3">理由</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in signals.activeSignals" :key="s.id" class="border-b border-border/50">
              <td class="py-2 px-3 font-medium">{{ s.etfName }}</td>
              <td class="py-2 px-3 text-center" :class="s.direction === 'long' ? 'text-rise' : 'text-fall'">{{ s.direction === 'long' ? '多' : '空' }}</td>
              <td class="py-2 px-3 text-center">
                <span :class="s.status === 'active' ? 'text-emerald-400' : 'text-amber-400'" class="text-xs">{{ s.status === 'active' ? '已入场' : '等待' }}</span>
              </td>
              <td class="py-2 px-3 text-right font-mono">{{ s.entryCondition?.targetPrice }}</td>
              <td class="py-2 px-3 text-right font-mono text-fall">{{ s.stopLoss }}</td>
              <td class="py-2 px-3 text-right font-mono text-rise">{{ s.takeProfit }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs">{{ s.techScore }}<span class="text-muted">/{{ s.techGrade }}</span></td>
              <td class="py-2 px-3 text-right font-mono">{{ s.lastCheckedPrice ?? '-' }}</td>
              <td class="py-2 px-3 text-xs text-muted max-w-[240px] truncate" :title="s.reasoning">{{ s.reasoning }}</td>
            </tr>
            <tr v-if="!signals.activeSignals?.length">
              <td colspan="9" class="py-10 text-center text-muted">暂无活跃信号——复盘产生的信号通过风控门槛后会出现在这里</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 平仓历史 -->
      <div class="bg-card border border-border rounded-lg overflow-hidden" v-if="closedHistory.length">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold">📜 平仓历史</div>
        <table class="w-full text-sm">
          <tbody>
            <tr v-for="(h, i) in closedHistory" :key="i" class="border-b border-border/50">
              <td class="py-2 px-3 font-medium">{{ h.etfName }}</td>
              <td class="py-2 px-3 text-xs" :class="h.direction === 'long' ? 'text-rise' : 'text-fall'">{{ h.direction === 'long' ? '多' : '空' }}</td>
              <td class="py-2 px-3 text-xs text-muted">{{ h.exits?.[h.exits.length - 1]?.reason }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs" :class="h.isWin ? 'text-rise' : 'text-fall'">
                {{ h.profit > 0 ? '+' : '' }}{{ h.profit }}%
              </td>
              <td class="py-2 px-3 text-right font-mono text-xs text-muted">{{ fmtTime(h.exitTime) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 过期信号（自动失效的等待信号） -->
      <div class="bg-card border border-border rounded-lg overflow-hidden" v-if="expiredHistory.length">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold text-muted">⏰ 已过期信号（论点失效/超时未触发）</div>
        <table class="w-full text-sm">
          <tbody>
            <tr v-for="(h, i) in expiredHistory" :key="'e'+i" class="border-b border-border/50">
              <td class="py-2 px-3 font-medium text-muted">{{ h.etfName }}</td>
              <td class="py-2 px-3 text-xs text-muted">{{ h.direction === 'long' ? '多' : '空' }}</td>
              <td class="py-2 px-3 text-xs text-muted">{{ h.expireReason || '已过期' }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs text-muted">入场 {{ h.entryCondition?.targetPrice }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ══════════ Tab 4: 对账（LLM 预测 vs 实际） ══════════ -->
    <div v-if="activeTab === 'audit'" class="space-y-4">
      <!-- 漏斗概览 -->
      <div class="grid grid-cols-2 md:grid-cols-7 gap-3">
        <StatBox label="提议信号" :value="audit.summary?.proposed ?? 0" />
        <StatBox label="通过门槛" :value="(audit.summary?.proposed ?? 0) - (audit.summary?.rejected ?? 0)" color="text-accent" />
        <StatBox label="等待/持仓" :value="`${audit.summary?.waiting ?? 0}/${audit.summary?.holding ?? 0}`" />
        <StatBox label="已平仓" :value="audit.summary?.closed ?? 0" />
        <StatBox label="胜率" :value="audit.summary?.win_rate != null ? audit.summary.win_rate + '%' : '—'"
          :color="audit.summary?.win_rate >= 50 ? 'text-rise' : audit.summary?.win_rate != null ? 'text-fall' : ''" />
        <StatBox label="平均收益" :value="audit.summary?.avg_profit != null ? (audit.summary.avg_profit > 0 ? '+' : '') + audit.summary.avg_profit + '%' : '—'"
          :color="audit.summary?.avg_profit > 0 ? 'text-rise' : audit.summary?.avg_profit < 0 ? 'text-fall' : ''" />
        <StatBox label="盈亏比" :value="audit.summary?.profit_factor ?? '—'" />
      </div>
      <div v-if="audit.note" class="text-xs text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded px-3 py-2">
        ⚠️ {{ audit.note }}
      </div>
      <div v-if="audit.summary?.stale_waiting?.length" class="text-xs text-muted">
        僵尸等待（超5天未触发）：{{ audit.summary.stale_waiting.join('、') }}
      </div>
      <div v-if="audit.summary?.expired_count" class="text-xs text-muted">
        近30天过期信号：{{ audit.summary.expired_count }} 条
        <span v-if="audit.summary.expired_details?.length" class="text-muted ml-1">
          （{{ audit.summary.expired_details.map(d => d.etf).join('、') }}）
        </span>
      </div>

      <!-- 按阶段 + 按方向 -->
      <div class="grid md:grid-cols-2 gap-4">
        <div class="bg-card border border-border rounded-lg overflow-hidden">
          <div class="px-3 py-2 border-b border-border text-sm font-semibold">📊 按复盘阶段</div>
          <table class="w-full text-sm">
            <thead><tr class="border-b border-border text-muted text-xs">
              <th class="text-left py-2 px-3">阶段</th><th class="text-right py-2 px-3">提议</th>
              <th class="text-right py-2 px-3">通过</th><th class="text-right py-2 px-3">平仓</th>
              <th class="text-right py-2 px-3">胜率</th><th class="text-right py-2 px-3">均收益</th>
            </tr></thead>
            <tbody>
              <tr v-for="(p, key) in audit.by_phase" :key="key" class="border-b border-border/50">
                <td class="py-2 px-3">{{ p.name }}</td>
                <td class="py-2 px-3 text-right font-mono">{{ p.proposed }}</td>
                <td class="py-2 px-3 text-right font-mono text-accent">{{ p.passed }}</td>
                <td class="py-2 px-3 text-right font-mono">{{ p.closed }}</td>
                <td class="py-2 px-3 text-right font-mono" :class="p.win_rate >= 50 ? 'text-rise' : p.win_rate != null ? 'text-fall' : 'text-muted'">{{ p.win_rate != null ? p.win_rate + '%' : '—' }}</td>
                <td class="py-2 px-3 text-right font-mono" :class="p.avg_profit > 0 ? 'text-rise' : p.avg_profit < 0 ? 'text-fall' : 'text-muted'">{{ p.avg_profit != null ? (p.avg_profit > 0 ? '+' : '') + p.avg_profit + '%' : '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="bg-card border border-border rounded-lg overflow-hidden">
          <div class="px-3 py-2 border-b border-border text-sm font-semibold">📈 按方向（多 vs 空）</div>
          <table class="w-full text-sm">
            <thead><tr class="border-b border-border text-muted text-xs">
              <th class="text-left py-2 px-3">方向</th><th class="text-right py-2 px-3">平仓</th>
              <th class="text-right py-2 px-3">胜率</th><th class="text-right py-2 px-3">均收益</th>
            </tr></thead>
            <tbody>
              <tr class="border-b border-border/50">
                <td class="py-2 px-3 text-rise">做多</td>
                <td class="py-2 px-3 text-right font-mono">{{ audit.by_direction?.long?.closed ?? 0 }}</td>
                <td class="py-2 px-3 text-right font-mono">{{ audit.by_direction?.long?.win_rate != null ? audit.by_direction.long.win_rate + '%' : '—' }}</td>
                <td class="py-2 px-3 text-right font-mono">{{ audit.by_direction?.long?.avg_profit != null ? audit.by_direction.long.avg_profit + '%' : '—' }}</td>
              </tr>
              <tr class="border-b border-border/50">
                <td class="py-2 px-3 text-fall">做空</td>
                <td class="py-2 px-3 text-right font-mono">{{ audit.by_direction?.short?.closed ?? 0 }}</td>
                <td class="py-2 px-3 text-right font-mono">{{ audit.by_direction?.short?.win_rate != null ? audit.by_direction.short.win_rate + '%' : '—' }}</td>
                <td class="py-2 px-3 text-right font-mono">{{ audit.by_direction?.short?.avg_profit != null ? audit.by_direction.short.avg_profit + '%' : '—' }}</td>
              </tr>
            </tbody>
          </table>
          <div v-if="Object.keys(audit.rejection_gates || {}).length" class="px-3 py-2 border-t border-border text-xs text-muted">
            拒绝原因：<span v-for="(n, k) in audit.rejection_gates" :key="k" class="mr-2">{{ k }}×{{ n }}</span>
          </div>
        </div>
      </div>

      <!-- 按 ETF -->
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold">🏷️ 按 ETF（哪个推得最差一目了然）</div>
        <table class="w-full text-sm">
          <thead><tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2 px-3">ETF</th><th class="text-right py-2 px-3">提议</th>
            <th class="text-right py-2 px-3">通过</th><th class="text-right py-2 px-3">平仓</th>
            <th class="text-right py-2 px-3">胜率</th><th class="text-right py-2 px-3">均收益</th>
          </tr></thead>
          <tbody>
            <tr v-for="e in audit.by_etf" :key="e.etf" class="border-b border-border/50">
              <td class="py-2 px-3 font-medium">{{ e.etf }}</td>
              <td class="py-2 px-3 text-right font-mono">{{ e.proposed }}</td>
              <td class="py-2 px-3 text-right font-mono text-accent">{{ e.passed }}</td>
              <td class="py-2 px-3 text-right font-mono">{{ e.closed }}</td>
              <td class="py-2 px-3 text-right font-mono" :class="e.win_rate >= 50 ? 'text-rise' : e.win_rate != null ? 'text-fall' : 'text-muted'">{{ e.win_rate != null ? e.win_rate + '%' : '—' }}</td>
              <td class="py-2 px-3 text-right font-mono" :class="e.avg_profit > 0 ? 'text-rise' : e.avg_profit < 0 ? 'text-fall' : 'text-muted'">{{ e.avg_profit != null ? (e.avg_profit > 0 ? '+' : '') + e.avg_profit + '%' : '—' }}</td>
            </tr>
            <tr v-if="!audit.by_etf?.length"><td colspan="6" class="py-10 text-center text-muted">还没有提议记录</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 平仓明细 -->
      <div class="bg-card border border-border rounded-lg overflow-hidden" v-if="audit.closed_trades?.length">
        <div class="px-3 py-2 border-b border-border text-sm font-semibold">📋 平仓明细（最近30笔）</div>
        <table class="w-full text-sm">
          <thead><tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2 px-3">ETF</th><th class="text-center py-2 px-3">方向</th>
            <th class="text-left py-2 px-3">来源</th><th class="text-right py-2 px-3">入场</th>
            <th class="text-right py-2 px-3">出场</th><th class="text-left py-2 px-3">原因</th>
            <th class="text-right py-2 px-3">盈亏</th><th class="text-right py-2 px-3">时间</th>
          </tr></thead>
          <tbody>
            <tr v-for="(t, i) in audit.closed_trades" :key="i" class="border-b border-border/50">
              <td class="py-2 px-3 font-medium">{{ t.etfName }}</td>
              <td class="py-2 px-3 text-center text-xs" :class="t.direction === 'long' ? 'text-rise' : 'text-fall'">{{ t.direction === 'long' ? '多' : '空' }}</td>
              <td class="py-2 px-3 text-xs text-muted">{{ { premarket: '盘前', lunchbreak: '午盘', postmarket: '盘后' }[t.source] || t.source }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs">{{ t.entryPrice }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs">{{ t.exitPrice }}</td>
              <td class="py-2 px-3 text-xs text-muted">{{ t.reason }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs" :class="t.isWin ? 'text-rise' : 'text-fall'">{{ t.profit > 0 ? '+' : '' }}{{ t.profit }}%</td>
              <td class="py-2 px-3 text-right font-mono text-xs text-muted">{{ fmtTime(t.exitTime) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ══════════ Tab 5: 判断台账（留档 + 事后对账，★ 2026-12-27） ══════════
         来源 = exit_advice / stock_tier / observer_digest / copper_watch；
         口径：判断日收盘为基准，T+N 收盘涨跌%；只给实际收益、不判对错。 -->
    <div v-if="activeTab === 'judgment'" class="space-y-4">
      <div class="bg-card border border-border rounded-lg p-3 flex items-center gap-2 flex-wrap text-xs">
        <span class="text-sm font-semibold">判断台账（留档 + 事后对账）</span>
        <div class="flex gap-1">
          <button v-for="d in judgmentDayOpts" :key="d" @click="setJudgmentDays(d)"
            class="px-2 py-0.5 rounded border transition-colors"
            :class="judgmentDays === d ? 'bg-accent/20 text-accent border-accent/40 font-semibold'
                                      : 'bg-white/5 text-muted hover:text-gray-200 border-transparent'">
            近{{ d }}天
          </button>
        </div>
        <button @click="loadJudgment()" :disabled="judgmentLoading"
          class="px-2 py-0.5 rounded bg-white/5 text-muted hover:text-gray-200 disabled:opacity-40">
          {{ judgmentLoading ? '加载中...' : '↻ 刷新' }}
        </button>
        <span v-if="judgmentStats.since" class="text-muted">
          共 {{ judgmentStats.n_rows || 0 }} 条判断 · 自 {{ judgmentStats.since }}
        </span>
      </div>

      <div v-if="judgmentErr" class="bg-card border border-border rounded-lg p-3 text-xs text-amber-400">
        {{ judgmentErr }}
      </div>

      <div v-if="!judgmentLoading && !judgmentBlocks.length"
        class="bg-card border border-border rounded-lg p-10 text-center text-muted text-sm">
        暂无对账数据——日批任务 judgment_ledger 每交易日收盘后留档，
        T+N 收益随交易日自动回填（T+5 至少需要 1 周）。
      </div>

      <div v-for="blk in judgmentBlocks" :key="blk.source"
        class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 border-b border-border flex items-center gap-2 flex-wrap">
          <span class="text-sm font-semibold">{{ blk.label }}</span>
          <span class="text-[11px] text-muted font-mono">{{ blk.source }}</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-sm">
            <thead>
              <tr class="border-b border-border text-muted text-xs">
                <th class="text-left py-2 px-3">判断</th>
                <th class="text-right py-2 px-3">样本</th>
                <th v-for="k in JUDG_KEYS" :key="k" class="text-right py-2 px-3 whitespace-nowrap">
                  T+{{ k.slice(1) }} <span class="font-normal">均值 · 正收益占比</span>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="g in blk.groups" :key="g.verdict" class="border-b border-border/50 hover:bg-white/3">
                <td class="py-2 px-3">
                  <span class="font-medium">{{ g.verdict_cn || g.verdict || '—' }}</span>
                  <span v-if="g.verdict && g.verdict_cn && g.verdict_cn !== g.verdict"
                    class="text-[11px] text-muted font-mono ml-1">{{ g.verdict }}</span>
                </td>
                <td class="py-2 px-3 text-right font-mono text-xs">{{ g.n }}</td>
                <td v-for="k in JUDG_KEYS" :key="k"
                  class="py-2 px-3 text-right font-mono text-xs whitespace-nowrap">
                  <template v-if="g[k]">
                    <span :class="g[k].mean > 0 ? 'text-rise' : g[k].mean < 0 ? 'text-fall' : 'text-gray-300'">
                      {{ (g[k].mean > 0 ? '+' : '') + g[k].mean + '%' }}
                    </span>
                    <span class="text-muted ml-1">{{ g[k].pos_rate }}%</span>
                    <span v-if="g[k].thin" class="text-amber-400 ml-1" title="样本<5，勿当结论">thin</span>
                  </template>
                  <span v-else class="text-muted">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="text-[11px] text-muted leading-relaxed">
        口径：基准 = <b>判断日收盘</b>；T+N = T+N 收盘 / 基准 − 1。只给<b>实际收益</b>、不判对错——
        verdict 语义各异（出场建议=动作 / 持仓分级=档位 / 观察器判读=状态 / 铜裁决=驱动类型），
        怎么解读由人判断（例：清仓组 T+5 均值为负 = 该建议躲跌有效）。样本 &lt;5 标
        <span class="text-amber-400">thin</span>，未扣交易成本。
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
// ★ 2026-10-11（L1）：markdown 渲染器收拢为全站唯一实例（本文件另有"剥离信号 JSON"包装）
import { renderMd as renderMdRaw } from '../composables/markdown'
import { getFlashStatus, getFlashEvents, getFlashSignals, getFlashAudit, triggerFlashIngest, searchFlash, reclassifyFlash, getJudgmentLedgerStats } from '../api'
// ★ 2026-12-06（H4）：LLM 诊断共享缓存（工作台/数据中心/本页共用一份，TTL 120s）
import { getFlashDiagnosisCached as getFlashDiagnosis } from '../composables/useMarketSessionState'
// ★ 2026-12-06（M1）：复盘面板抽成共享组件（与 /report 复用同一份）
import ReviewPanel from '../components/ReviewPanel.vue'
// 【2026-09-12】原状态条上的「浏览器镜像」显示已随镜像退役移除


const tabs = [
  { key: 'diagnosis', label: '今日诊断' },
  { key: 'reviews', label: '复盘' },
  { key: 'events', label: '事件流' },
  { key: 'search', label: '检索' },
  { key: 'signals', label: '信号跟踪' },
  { key: 'audit', label: '对账' },
  { key: 'judgment', label: '判断台账' },
]
// ★ 2026-12-06（M1）：`phases` 随复盘面板一起下沉到 ReviewPanel
const activeTab = ref('diagnosis')
const status = ref({})
// ★ 2026-12-27：诊断历史回溯——后端 /flash/diagnosis?limit≤20 已返回最近 20 条完整诊断
//   （flash_analyses 表存 50 条），前端此前写死 limit:1 只取最新、无法回看历史。
//   改为拉列表 + 本地切换选中项（切换零请求，全部消费同一份已缓存响应）。
const diagList = ref([])   // [{time, model, clusters, output}] 最新在前
const diagIdx = ref(0)     // 当前选中索引（0 = 最新）
const diag = computed(() => diagList.value[diagIdx.value]?.output || null)
const diagTime = computed(() => diagList.value[diagIdx.value]?.time || '')
const events = ref([])
const eventsTotal = ref(0)
const eventPage = ref(1)
const eventSize = 50
const signals = ref({})
const audit = ref({})
const ingesting = ref(false)
// ★ 2026-12-27：判断台账（留档+事后对账）—— 出场建议/持仓分级/观察器判读/铜裁决
const judgmentStats = ref({})
const judgmentDays = ref(60)
const judgmentDayOpts = [30, 60, 120]
const judgmentLoading = ref(false)
const judgmentLoaded = ref(false)
const judgmentErr = ref('')
const JUDG_KEYS = ['t1', 't3', 't5', 't10']
const judgmentBlocks = computed(() => {
  const map = new Map()
  for (const g of (judgmentStats.value.groups || [])) {
    if (!map.has(g.source)) {
      map.set(g.source, { source: g.source, label: g.label || g.source, groups: [] })
    }
    map.get(g.source).groups.push(g)
  }
  return [...map.values()]
})

async function loadJudgment() {
  judgmentLoading.value = true
  judgmentErr.value = ''
  try {
    const { data } = await getJudgmentLedgerStats({ days: judgmentDays.value })
    judgmentStats.value = data || {}
    judgmentLoaded.value = true
  } catch (e) {
    judgmentErr.value = '判断台账读取失败：' + (e?.response?.data?.detail || e?.message || e)
  } finally {
    judgmentLoading.value = false
  }
}
function setJudgmentDays(d) {
  if (judgmentDays.value === d) return
  judgmentDays.value = d
  loadJudgment()
}
// ★ 2026-12-06（M1）：复盘相关状态/函数已下沉到 `components/ReviewPanel.vue`
//   （reviewPhase / reviewHistory / reviewDates / selectedDate / currentReview /
//     runningReview / runMsg / runReview / loadReviewHistory / weekendLabel 全部移除，
//     改由组件自己管理并懒加载）

// 平仓历史（排除过期信号）+ 过期信号列表
const closedHistory = computed(() => (signals.value.history || []).filter(h => h.status === 'closed'))
const expiredHistory = computed(() => (signals.value.history || []).filter(h => h.status === 'expired'))

function corrColor(state) {
  if (state === '正相关') return 'text-orange-400'
  if (state === '负相关') return 'text-cyan-400'
  if (state === 'D状态') return 'text-amber-400'
  return 'text-muted'
}

function fmtTime(t) {
  if (!t) return '—'
  let s = String(t)
  // 历史旧数据可能是 naive ISO（无时区标记、实际为 UTC）→ 补 +00:00 统一按 UTC 解析，再换算北京时间
  if (!/[zZ]|[+-]\d{2}:?\d{2}$/.test(s)) s += '+00:00'
  const d = new Date(s)
  if (isNaN(d.getTime())) return s.slice(5, 16).replace('T', ' ')
  // 统一转北京时间（无论浏览器时区，避免 UTC 历史数据显示偏差）
  const bj = new Date(d.getTime() + 8 * 3600 * 1000)
  const pad = n => String(n).padStart(2, '0')
  return `${bj.getUTCMonth() + 1}-${pad(bj.getUTCDate())} ${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}`
}

// 复盘 markdown 渲染：先**剥离 LLM 信号 JSON 块**（兼容剥离逻辑上线前落盘的旧记录），
// 再交给共享渲染器（`composables/markdown`，全站唯一实例 —— 2026-10-11 L1）。
const LLM_JSON_BLOCK_RE = /```json[\s\S]*?```/g
function renderMd(text) {
  if (!text) return ''
  return renderMdRaw(text.replace(LLM_JSON_BLOCK_RE, ''))
}

function fmtTokens(n) {
  if (!n) return '0'
  if (n >= 10000) return (n / 10000).toFixed(1) + '万'
  if (n >= 1000) return (n / 1000).toFixed(1) + 'k'
  return String(n)
}

async function loadStatus() {
  try { const { data } = await getFlashStatus(); status.value = data } catch (e) { console.error(e) }
}

async function loadDiagnosis() {
  try {
    const { data } = await getFlashDiagnosis({ limit: 20 })
    diagList.value = data.data || []
    diagIdx.value = 0
  } catch (e) { console.error(e) }
}

// 后端 store._now_iso() 落盘的就是北京时间（naive ISO，无时区标记），
// 不能再按 UTC 解析 +8（fmtTime 的 +8 是为兼容更早期的 UTC 旧数据保留的）
function fmtBjTime(t) {
  if (!t) return '—'
  return String(t).slice(0, 16).replace('T', ' ')
}

function fmtDiagChip(t) {
  if (!t) return '—'
  return String(t).slice(5, 16).replace('T', ' ')
}

function todayBj() {
  const bj = new Date(Date.now() + 8 * 3600 * 1000)
  const pad = n => String(n).padStart(2, '0')
  return `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())}`
}

// ★ 2026-12-06（M1）：`weekendLabel` 已随复盘面板下沉到 ReviewPanel

// 诊断是否今日生成：LLM 只在抓到新事件簇时才产出诊断，安静的交易日可能整天
// 没有新诊断，此时页面必须标明陈旧，否则会被误当成今天的结论
const diagIsToday = computed(() =>
  !!diagTime.value && String(diagTime.value).slice(0, 10) === todayBj())

async function loadEvents() {
  try {
    const { data } = await getFlashEvents({ page: eventPage.value, size: eventSize })
    events.value = data.data || []
    eventsTotal.value = data.total || 0
  } catch (e) { console.error(e) }
}

// ══════════ 检索 tab（2026-11-07：分类 + 搜索）══════════════════════════
// 语料与两层分类见后端 app/flash_search.py 模块头；此处只做参数装配与展示。
// ⚠️ 只读检索：任何命中都只是过滤维度，不构成多空信号（R2 同款声明）。
const sq = ref('')            // 关键词
const ssource = ref('all')    // all / flash / tidy
const sd = ref(7)             // 窗口天数（后端封顶 120）
const sCluster = ref('')      // 选中的事件簇（空=全部）
const sCategory = ref('')     // 选中的政策类别（空=全部）
const searchItems = ref([])
const searchTotal = ref(0)
const searchPage = ref(1)
const searchSize = 50
const sFacets = ref({ clusters: [], categories: [] })
const sLoading = ref(false)
const sErr = ref('')
const reclLoading = ref(false)
const searchLoaded = ref(false)   // 懒加载标记：首次切到本 tab 才请求
const CAT_LABELS = { tone: '政策定调', funds: '资金工具', fundamental: '基本面', reverse: '反向词' }
const catLabel = (c) => CAT_LABELS[c] || c

const searchGroups = computed(() => {
  const m = new Map()
  for (const it of searchItems.value) {
    const d = it.date || String(it.time).slice(0, 10)
    if (!m.has(d)) m.set(d, { day: d, items: [] })
    m.get(d).items.push(it)
  }
  return [...m.values()]
})

// 高亮：先整段 HTML 转义，再对命中词（q + 该条命中的冻结关键词）包 <mark>。
// 转义在前、替换在后 ⇒ v-html 不会有注入面（词与正文都已转义）。
function esc(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}
function hl(it) {
  let html = esc(it.content)
  const words = [...new Set([sq.value.trim(), ...(it.kw || [])]
    .filter(w => w && w.length >= 2))]
    .sort((a, b) => b.length - a.length)      // 长词优先，防"平准"吃掉"平准基金"
  for (const w of words) {
    const e = esc(w).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    try {
      html = html.replace(new RegExp(e, 'gi'),
        m => `<mark class="bg-amber-400/30 text-amber-100 rounded px-0.5">${m}</mark>`)
    } catch { /* 非法模式忽略 */ }
  }
  return html
}

async function loadSearch() {
  sLoading.value = true
  sErr.value = ''
  try {
    const { data } = await searchFlash({
      q: sq.value.trim() || undefined,
      cluster: sCluster.value || undefined,
      category: sCategory.value || undefined,
      source: ssource.value,
      days: sd.value,
      limit: searchSize,
      offset: (searchPage.value - 1) * searchSize,
    })
    if (data.ok === false) {
      sErr.value = data.error || '检索失败'
      searchItems.value = []
      searchTotal.value = 0
      return
    }
    searchItems.value = data.items || []
    searchTotal.value = data.total || 0
    sFacets.value = data.facets || { clusters: [], categories: [] }
    searchLoaded.value = true
  } catch (e) {
    sErr.value = e?.response?.data?.detail || e?.message || '检索失败'
  } finally { sLoading.value = false }
}
function searchGo(page = 1) { searchPage.value = page; loadSearch() }
function toggleCluster(name) { sCluster.value = sCluster.value === name ? '' : name; searchGo(1) }
function toggleCategory(name) { sCategory.value = sCategory.value === name ? '' : name; searchGo(1) }
function resetSearch() {
  sq.value = ''; ssource.value = 'all'; sd.value = 7
  sCluster.value = ''; sCategory.value = ''
  searchGo(1)
}
// cluster 口径重算（EVENT_CLUSTERS 改词后的历史拉齐入口；幂等、只写 cluster 列）。
// ⚠️ 写操作必须二次确认——虽然只是改标签列，但"用户不知道点了会写库"本身就是事故形态。
async function doReclassify() {
  if (reclLoading.value) return
  if (!confirm(
    `按最新关键词口径重算「近 ${sd.value} 天」热榜快讯的簇标记？\n\n` +
    `· 只写 flash_news.cluster 一列（幂等，同口径重跑 = 0 变更）\n` +
    `· 金十整理稿无簇列，不在范围\n\n继续？`)) return
  reclLoading.value = true
  try {
    const { data } = await reclassifyFlash({ days: sd.value })
    if (data.ok === false) { sErr.value = data.error || '重算失败'; return }
    const lines = Object.entries(data.changes || {}).map(([k, v]) => `  ${k} ×${v}`)
    alert(`重算完成：扫描 ${data.scanned} 条，更新 ${data.updated} 条` +
      (lines.length ? `\n${lines.join('\n')}` : '（同口径，无变更）'))
    searchGo(searchPage.value)
  } catch (e) {
    sErr.value = e?.response?.data?.detail || e?.message || '重算失败'
  } finally { reclLoading.value = false }
}

async function loadSignals() {
  try { const { data } = await getFlashSignals(); signals.value = data } catch (e) { console.error(e) }
}

async function loadAudit() {
  try { const { data } = await getFlashAudit(); audit.value = data } catch (e) { console.error(e) }
}

// ★ 2026-12-06（M1）：`loadReviewHistory` 已下沉到 ReviewPanel

async function ingest() {
  ingesting.value = true
  try {
    await triggerFlashIngest()
    await Promise.all([loadEvents(), loadDiagnosis()])
  } catch (e) { console.error(e) } finally { ingesting.value = false }
}

// ★ 2026-12-06（M1）：`runReview` 已下沉到 ReviewPanel
//   （三条工程约束一并搬过去：防连点锁 / mark_schedule_done 不双烧 / 成功后重拉历史）

function switchTab(key) {
  activeTab.value = key
  // 复盘数据由 ReviewPanel 自己 v-if 挂载时加载（不再在这里判断）
  if (key === 'events' && !events.value.length) loadEvents()
  if (key === 'search' && !searchLoaded.value) loadSearch()
  if (key === 'signals' && !signals.value.performance) loadSignals()
  if (key === 'audit' && !audit.value.summary) loadAudit()
  if (key === 'judgment' && !judgmentLoaded.value) loadJudgment()
}

onMounted(() => {
  loadStatus()
  loadDiagnosis()
})
</script>

<script>
// 简单统计盒（内联组件，避免单文件滥用）
export default {
  components: {
    StatBox: {
      props: ['label', 'value', 'color'],
      template: `
        <div class="bg-card border border-border rounded-lg p-3 text-center">
          <div class="text-xs text-muted">{{ label }}</div>
          <div class="text-lg font-bold mt-1 font-mono" :class="color || 'text-gray-200'">{{ value }}</div>
        </div>
      `,
    },
  },
}
</script>

<!-- ★ 2026-10-11（L1）：`.md-body` 样式已收拢到全局 `src/styles/md.css`（原先此处有一份副本，
     与其他 4 个页面各自漂移 —— 例如这份缺表格/代码样式）。新增观点输出请直接加 `md-body` 类。 -->

