<template>
  <div class="fade-in space-y-4">
    <!-- ① 头部 + 添加 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div>
          <div class="flex items-center gap-2 flex-wrap">
            <h1 class="text-lg font-bold text-gray-100">个股盯盘</h1>
            <!-- ★ 2026-11-28：默认跟随持仓（清单为空时自动取持仓前 5 只）
                 ★ 2026-11-29（用户："自定义清单和持仓是可以共存的"）：新增 mixed 徽标 -->
            <span v-if="status.mode === 'portfolio'"
              class="px-1.5 py-0.5 rounded text-[10px] bg-sky-500/15 text-sky-300 border border-sky-500/30">
              默认跟随持仓
            </span>
            <span v-else-if="status.mode === 'mixed'"
              class="px-1.5 py-0.5 rounded text-[10px] bg-sky-500/15 text-sky-300 border border-sky-500/30"
              title="自定义清单与持仓共存：两边的标的都在盯盘">
              清单 {{ status.n_manual }} + 持仓
            </span>
            <span v-else-if="status.mode === 'manual'"
              class="px-1.5 py-0.5 rounded text-[10px] bg-white/5 text-muted border border-border">
              自定义清单 {{ status.n_manual }}
            </span>
          </div>
          <p class="text-xs text-muted mt-0.5">
            <!-- ★ 2026-12-06（H3）：口径标识（本页是最简的"阻力=昨收"，别与策略关键位混用） -->
            <span class="px-1.5 py-0 rounded text-[10px] border"
                  :class="levelSourceCls('radar')" :title="LEVEL_SOURCE.radar.desc">{{ LEVEL_SOURCE.radar.short }}</span>
            最多 <b class="text-gray-300">{{ status.max_codes || 30 }}</b> 只 ·
            阻力=昨收 · 支撑=min(昨收, 近5日最低) ·
            <b class="text-gray-300">手动点「开始盯盘」加载当前 tab</b> · 切 tab 自动停旧盯盘 ·
            仅关键位突破/跌破与涨跌停推提醒（压单/托单只展示盘口）
          </p>
          <p v-if="status.mode === 'portfolio' || status.mode === 'mixed'" class="text-[10px] text-muted mt-0.5">
            清单与持仓共存：手动标的 + 持仓合并盯盘（最多 {{ status.max_codes || 30 }} 只）。
          </p>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <!-- ★ 2026-11-29（用户："搜索支持代码和名称搜索，结果是带代码和名称的"）：
               统一搜索框（后端 /stock/search 走腾讯内存缓存，秒回）；结果带代码+名称，
               点选即加入盯盘清单（名称一并落库）；Enter=加第一个结果 -->
          <div class="relative">
            <input v-model="searchQ" @input="onSearchInput"
              @keyup.enter="searchResults.length ? pickResult(searchResults[0]) : null"
              @focus="searchOpen = searchResults.length > 0"
              placeholder="代码 / 名称 搜索添加"
              class="w-44 px-2 py-1.5 rounded text-xs bg-bg border border-border text-gray-200 placeholder:text-muted focus:border-accent/40 focus:outline-none" />
            <div v-if="searchOpen && (searchResults.length || searching)"
              class="absolute left-0 top-full mt-1 z-50 w-56 bg-card border border-border rounded-lg shadow-xl overflow-hidden">
              <button v-for="r in searchResults" :key="r.code" @mousedown.prevent="pickResult(r)"
                class="w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-white/5 text-left transition-colors">
                <span class="font-mono text-accent">{{ r.code }}</span>
                <span class="text-gray-200 truncate">{{ r.name }}</span>
              </button>
              <div v-if="searching" class="px-2 py-1.5 text-[10px] text-muted">搜索中…</div>
            </div>
          </div>
          <button @click="startMonitor" :disabled="scanning || loading"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-gray-200 transition-colors disabled:opacity-50">
            {{ loading ? '加载中…' : (scanning ? '扫描中…' : (monitorActive ? '↻ 手动刷新' : '▶ 开始盯盘')) }}
          </button>
        </div>
      </div>
      <p v-if="err" class="text-[11px] text-fall mt-2">⚠️ {{ err }}</p>
      <p v-if="scanMsg" class="text-[11px] text-muted mt-2">{{ scanMsg }}</p>
    </div>

    <!-- ★★ 2026-12-13（用户："跟现在的区分开，切换 tab 的方式查看"）：
         我的盯盘 vs 候选池 —— **两套名额独立**，候选不挤占手动/持仓。 -->
    <div class="flex items-center gap-2 flex-wrap">
      <div class="inline-flex rounded-lg border border-border overflow-hidden">
        <!-- ★★ 2026-12-26（用户："建仓的各个个股的买点与当前涨跌情况，同时加入到个股盯盘，
             位置放在首 tab，功能跟我的盯盘一样，分时图加多一个该股的已经发生的买卖做t点位标识"）：
             首 tab「建仓盯盘」= 模拟底仓建仓个股（t_sim_positions holding），带买点/相对买点涨跌，
             复用「我的盯盘」整套卡片（关键位/情报行/分时+五档/信号/AI/做T点位）。 -->
        <button type="button" @click="viewTab = 'built'"
          class="px-3 py-1.5 text-xs transition-colors"
          :class="viewTab === 'built' ? 'bg-violet-500/20 text-violet-300 font-semibold' : 'text-muted hover:text-gray-200'">
          建仓盯盘 {{ (status.built?.targets || []).length }}
        </button>
        <button type="button" @click="viewTab = 'main'"
          class="px-3 py-1.5 text-xs transition-colors border-l border-border"
          :class="viewTab === 'main' ? 'bg-accent/20 text-accent font-semibold' : 'text-muted hover:text-gray-200'">
          我的盯盘 {{ (status.targets || []).length }}/{{ status.max_codes || 30 }}
        </button>
        <button type="button" @click="viewTab = 'rotation'"
          class="px-3 py-1.5 text-xs transition-colors border-l border-border"
          :class="viewTab === 'rotation' ? 'bg-emerald-500/20 text-emerald-300 font-semibold' : 'text-muted hover:text-gray-200'">
          候选池 {{ rotTargets.length }}/{{ rotMax }}
        </button>
        <!-- ★ 2026-12-20：金十消息映射候选池（带「消息映射+方向+主线」标记，T+3 到期） -->
        <button type="button" @click="viewTab = 'news'"
          class="px-3 py-1.5 text-xs transition-colors border-l border-border"
          :class="viewTab === 'news' ? 'bg-sky-500/20 text-sky-300 font-semibold' : 'text-muted hover:text-gray-200'">
          消息映射 {{ newsTargets.length }}/{{ newsMax }}
        </button>
        <!-- ★ 2026-12-22：日报「缩量启动形态」候选池（无到期、只手动移除） -->
        <button type="button" @click="viewTab = 'pattern'"
          class="px-3 py-1.5 text-xs transition-colors border-l border-border"
          :class="viewTab === 'pattern' ? 'bg-fuchsia-500/20 text-fuchsia-300 font-semibold' : 'text-muted hover:text-gray-200'">
          形态候选 {{ patternTargets.length }}/{{ patternMax }}
        </button>
        <!-- ★ 2026-12-22：买入入口（闸门三条件就绪 ready==3）—— 只读观察，数据源同教练卡 -->
        <button type="button" @click="openGateTab"
          class="px-3 py-1.5 text-xs transition-colors border-l border-border"
          :class="viewTab === 'gate' ? 'bg-amber-500/20 text-amber-300 font-semibold' : 'text-muted hover:text-gray-200'">
          买入入口 {{ gateTargets.length }}
        </button>
      </div>
      <span class="text-[10px] text-muted/70">
        手动∪持仓与候选池<b class="text-gray-300">名额独立</b> · 候选 T+{{ rotHold }} 到期自动移出 · 消息映射 T+{{ newsHold }} 到期
      </span>
      <button v-if="viewTab === 'rotation'" type="button" @click="syncRot" :disabled="syncingRot"
        class="ml-auto px-2.5 py-1 rounded text-[10px] border border-border text-muted hover:text-emerald-300 hover:border-emerald-400/40 transition-colors disabled:opacity-50">
        {{ syncingRot ? '同步中…' : '↻ 同步当日候选' }}
      </button>
      <button v-else-if="viewTab === 'news'" type="button" @click="syncNews" :disabled="syncingNews"
        class="ml-auto px-2.5 py-1 rounded text-[10px] border border-border text-muted hover:text-sky-300 hover:border-sky-400/40 transition-colors disabled:opacity-50">
        {{ syncingNews ? '同步中…' : '↻ 同步当日映射' }}
      </button>
      <button v-else-if="viewTab === 'pattern'" type="button" @click="syncPattern" :disabled="syncingPattern"
        class="ml-auto px-2.5 py-1 rounded text-[10px] border border-border text-muted hover:text-fuchsia-300 hover:border-fuchsia-400/40 transition-colors disabled:opacity-50">
        {{ syncingPattern ? '同步中…' : '↻ 同步日报形态' }}
      </button>
      <button v-else-if="viewTab === 'gate'" type="button" @click="loadGate" :disabled="gateLoading"
        class="ml-auto px-2.5 py-1 rounded text-[10px] border border-border text-muted hover:text-amber-300 hover:border-amber-400/40 transition-colors disabled:opacity-50">
        {{ gateLoading ? '加载中…' : '↻ 刷新' }}
      </button>
    </div>
    <p v-if="rotMsg" class="text-[10px] text-muted">{{ rotMsg }}</p>
    <p v-if="newsMsg" class="text-[10px] text-muted">{{ newsMsg }}</p>
    <p v-if="patternMsg" class="text-[10px] text-muted">{{ patternMsg }}</p>

    <!-- ★★ 2026-12-22（用户："消息映射的内容位置要在宏观数据下"）：
         宏观数据（WorkbenchTopBar 顶栏 + 盘面速览）提到三个 tab 内容之上常驻 ——
         消息映射 / 候选池 / 我的盯盘都在宏观数据下方，切 tab 时顶栏不再被挤动。 -->
    <WorkbenchTopBar
      class="sticky top-12 z-30"
      v-model:selected-date="tbSelectedDate" :show-date="false"
      :overview="overview" :globals="tbGlobals" :macro-overnight="tbMacroOvernight"
      :macro="tbMacro" :temperature="tbTemperature" :regime-label="tbRegimeLabel" />
    <!-- ★★ 盘面速览：竖向长条 **fixed 定位**（2026-11-29 用户："fixed定位，不要占用个股的空间"）——
         左侧贴边、上下贯通，卡片流不为其预留任何宽度；内容超长走内部滚动。
         ★★ 2026-12-13 修：原条件带 `viewTab === 'main'`，切到候选池 tab 速览被整个卸载。
         它是**全局盘面**而非个股卡属性，两个 tab 都应常驻；且 fixed 不占卡片宽度。 -->
    <div v-if="!briefCollapsed" class="fixed left-3 top-[7rem] w-[150px] z-40">
      <div class="bg-card border border-border rounded-lg p-2 shadow-xl">
        <div class="flex items-center justify-between mb-1">
          <span class="text-xs font-semibold">盘面速览</span>
          <button @click="toggleBrief()" title="收起"
            class="text-muted hover:text-gray-200 leading-none px-1 text-sm">×</button>
          <span class="text-[10px] font-mono flex items-center gap-1"
            :class="ovStyle?.from_snapshot ? 'text-amber-400/80' : 'text-muted'"
            :title="ovStyle?.from_snapshot ? '行情缓存来自收盘快照 ⇒ 数据是上一交易日收盘，不是今天的' : '后端内存缓存，盘中每 2~3 分钟刷新'">
            {{ ovStyle?.from_snapshot ? `快照 ${String(ovStyle?.as_of || '').slice(5, 16)}` : `实时 ${String(ovStyle?.as_of || '').slice(11, 16)}` }}
            <button @click="loadBrief()" class="text-accent hover:underline" title="重新拉取">↻</button>
          </span>
        </div>
        <div class="space-y-1 text-xs py-1">
          <div class="flex items-center justify-between"><span class="text-muted">上涨</span><b class="font-mono text-red-400">{{ overview.stats?.up_count ?? '—' }}</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">下跌</span><b class="font-mono text-emerald-400">{{ overview.stats?.down_count ?? '—' }}</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">涨停</span><b class="font-mono text-red-400">{{ overview.stats?.limit_up ?? '—' }}</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">跌停</span><b class="font-mono text-emerald-400">{{ overview.stats?.limit_down ?? '—' }}</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">成交</span><b class="font-mono text-gray-200">{{ amountText }}</b></div>
          <div v-if="amountRt?.available && amountRt.show_ratio" class="flex items-center justify-between"><span class="text-muted">环比</span><b class="font-mono"
            :class="amountRt.verdict === '放量' ? 'text-red-400' : amountRt.verdict === '缩量' ? 'text-emerald-400' : 'text-gray-400'">{{ amountRt.verdict }} {{ signNum(amountRt.ratio_pct) }}%</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">情绪判读</span><b class="font-bold" :class="briefEmotionCls">{{ emotion?.verdict || '—' }}</b></div>
        </div>
        <div v-if="ovStyle?.available" class="text-xs py-1 border-t border-border/40 mt-1 space-y-1">
          <div class="flex items-center justify-between">
            <span class="text-muted">风格</span>
            <b class="cursor-help" :class="briefStyleCls" :title="briefStyleTitle">{{ ovStyle.label }}</b>
          </div>
          <div class="flex items-center justify-between font-mono text-[11px] text-muted"><span>大/中/小</span><span>{{ fmt1(ovBig?.avg) }}/{{ fmt1(ovMid?.avg) }}/{{ fmt1(ovSmall?.avg) }}%</span></div>
          <div class="flex items-center justify-between font-mono text-[11px] text-muted cursor-help"
            title="背离 = 市值加权涨幅 − 等权涨幅；正=权重强于个股（做个股偏逆风），负=个股强于权重"><span>背离</span><span>{{ fmt1(ovStyle.spread) }}%</span></div>
        </div>
        <div v-if="emotion" class="text-xs py-1 border-t border-border/40 mt-1 space-y-1 text-muted">
          <div class="flex items-center justify-between"><span class="text-muted">{{ prevLimitLabel() }}涨停</span><b class="font-mono text-gray-200">{{ emotion.prev_limit_count ?? '—' }} 只</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">赚钱效应</span><b :class="pctCls(emotion.prev_limit_today_pct)">{{ emotion.prev_limit_today_pct != null ? signNum(emotion.prev_limit_today_pct) + '%' : '—' }}</b></div>
          <div class="flex items-center justify-between"><span class="text-muted">连板</span><span class="text-gray-200 text-right">{{ emotion.max_streak ?? '—' }}<template
            v-if="emotion.leader_name || emotion.leader">（{{ emotion.leader_name || emotion.leader }}）</template></span></div>
          <div class="text-right cursor-help opacity-70"
            :title="emotion.note || '涨跌停/连板按板幅判定：ST 5% / 主板 10% / 创业板·科创 20% / 北交所 30%'">口径 ⓘ</div>
          <div v-if="emotion?.leap?.ok && emotion.leap.level !== 'normal'"
            class="cursor-help leading-tight" :class="emotion.leap.level === 'leap' ? 'text-red-400/90' : 'text-emerald-400/90'"
            :title="emotion.leap.note || '情绪跃迁观察：观察项，不是信号'">
            跃迁 <b class="font-mono">{{ emotion.leap.today_limit_up }}/{{ emotion.leap.prev_limit_up }}</b>
            {{ emotion.leap.ratio }}x<span class="text-[10px] opacity-60">（n={{ emotion.leap.hist?.n }}，对照 {{ emotion.leap.hist?.baseline?.up_rate_pct }}%）</span></div>
        </div>
        <div class="text-[10px] text-muted mt-1 pt-1 border-t border-border/40">数据与工作台「盘面速览」同源</div>
      </div>
    </div>
    <button v-else @click="toggleBrief()"
      class="fixed left-3 top-[7rem] z-40 px-2 py-1 rounded border border-border bg-card text-[10px] text-muted hover:text-accent hover:border-accent/40 shadow-lg">
      📊 盘面速览
    </button>

    <!-- ★★ 2026-12-20：金十消息映射候选池（标记 = 消息映射 + 方向 + 主线）
         ★ 同日升级：跟「我的盯盘」一样**直接盯盘**（实时价/分时+五档/关键位/已触发信号/自动扫描） -->
    <div v-if="viewTab === 'news'" class="mt-2">
      <div class="flex items-center gap-2 flex-wrap text-[11px] text-muted mb-2">
        <span>最新映射日 <b class="text-gray-300 font-mono">{{ newsDay || '—' }}</b></span>
        <span>有效候选 <b class="text-gray-300">{{ newsCap.active }}</b> 只 · 本页展示前 {{ newsTargets.length }}/{{ newsMax }}</span>
        <span class="text-sky-300/80">标记 = 消息映射 + 方向 + 主线</span>
        <router-link to="/jin10-map" class="ml-auto text-sky-300 hover:underline">查看全部 / 历史统计 →</router-link>
      </div>
      <p v-if="newsCap.hidden > 0"
        class="text-[10px] text-amber-300 mb-2 leading-relaxed">
        消息映射候选有效 <b>{{ newsCap.active }}</b> 只，超过上限 {{ newsMax }} 只 ⇒
        按最新映射日 + 主线顺序展示前 {{ newsCap.shown }} 只，另有 <b>{{ newsCap.hidden }}</b> 只未展示
        （完整清单去「消息映射」页查看；也可在卡片上移除或移入手动）
      </p>
      <div v-if="!newsTargets.length"
        class="bg-card border border-border rounded-lg p-6 text-center text-xs text-muted">
        消息映射候选池为空<br />
        <span class="text-[10px] mt-1 inline-block leading-relaxed">
          交易日 09:10 生成映射后自动同步；也可点上方「↻ 同步当日映射」
        </span>
      </div>
      <template v-else>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
          <div v-for="(r, ri) in newsSorted" :key="r.code"
            class="bg-card border rounded-lg p-3 min-w-0 transition-all"
            :class="newsOpen[r.code] === false ? 'border-border' : 'border-sky-500/25'">
            <div class="flex items-center justify-between gap-2 flex-wrap mb-2">
              <div class="flex items-center gap-2 flex-wrap">
                <button @click="toggleNews(r.code)"
                  :title="newsOpen[r.code] === false ? '盯盘：展开分时并挂盘口' : '收起：不再拉分时（省额度）'"
                  class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
                  {{ newsOpen[r.code] === false ? '▸ 盯盘' : '▾ 收起' }}
                </button>
                <span class="text-sm font-bold"><StockName :code="r.code" :name="r.name" /></span>
                <!-- 主徽标：消息映射（对应题材候选池的「入选理由」徽标） -->
                <span class="px-1.5 py-0.5 rounded text-[10px] border shrink-0 font-semibold bg-sky-500/15 text-sky-300 border-sky-500/30">
                  {{ r.reason || '消息映射' }}
                </span>
                <span v-if="r.direction" class="px-1.5 py-0.5 rounded text-[10px] border shrink-0"
                  :class="directionCls(r.direction)">{{ r.direction }}</span>
                <span v-if="r.theme"
                  class="px-1.5 py-0.5 rounded text-[10px] border shrink-0 bg-violet-500/10 text-violet-300 border-violet-500/25 max-w-[170px] truncate"
                  :title="r.theme">{{ r.theme }}</span>
                <template v-if="snapOf(r.code)">
                  <span class="text-sm font-mono text-gray-100">{{ fmtP(snapOf(r.code).price) }}</span>
                  <span class="text-xs font-mono" :class="pctCls(chgOf(r.code))">{{ fmtPct(chgOf(r.code)) }}</span>
                </template>
                <span v-else class="text-[11px] text-muted">（点「扫描」取实时）</span>
                <span v-for="k in hitKinds(r.code)" :key="k"
                  class="px-1.5 py-0.5 rounded text-[10px]"
                  :class="k === 'breakout' ? 'bg-rise/15 text-rise'
                        : k === 'breakdown' ? 'bg-fall/15 text-fall'
                        : 'bg-amber-500/15 text-amber-300'">
                  {{ KIND_CN[k] || k }}
                </span>
              </div>
              <div class="flex items-center gap-1.5">
                <!-- AI 盘面解析（与我的盯盘同款；按需点击、观察器输出非投资建议） -->
                <div class="relative group flex items-center gap-1">
                  <button @click="review(r.code)" :disabled="reviewing[r.code]"
                    class="text-[10px] leading-none px-1.5 py-1 rounded border transition-colors disabled:opacity-50"
                    :class="reviews[r.code] ? 'bg-accent/10 text-accent border-accent/30'
                      : 'border-border text-muted hover:text-accent hover:border-accent/40'">
                    {{ reviewing[r.code] ? '解析中…' : (reviews[r.code] ? '🤖 解析↻' : '🤖 AI') }}
                  </button>
                  <div class="hidden group-hover:block absolute right-0 top-full mt-1 z-30 w-80 bg-card border border-border rounded-lg shadow-xl p-2">
                    <div class="text-[10px] text-muted mb-1">
                      LLM 盘面解析（观察器输出，非投资建议）<template v-if="reviews[r.code]"> · {{ reviews[r.code].at }}</template>
                    </div>
                    <div v-if="reviews[r.code]"
                      class="text-[11px] text-gray-300 leading-relaxed whitespace-pre-wrap">{{ reviews[r.code].text }}</div>
                    <div v-else-if="reviewing[r.code]" class="text-[11px] text-muted py-2">正在解析…（LLM 链路约 10~30s）</div>
                    <div v-else class="text-[11px] text-muted py-2">点击「AI」生成盘面解析；结果缓存在页面里，重新解析即替换</div>
                  </div>
                </div>
                <button type="button" @click="removeNews(r)" :disabled="removingNews === r.code"
                  title="从消息映射候选池移除（同日重跑不会再出现）"
                  class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                         hover:text-fall hover:border-fall/40 transition-colors disabled:opacity-50">
                  {{ removingNews === r.code ? '…' : '移除' }}
                </button>
                <button type="button" @click="promoteNews(r)" :disabled="promotingNews === r.code"
                  title="加入手动盯盘清单（会占手动名额）"
                  class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                         hover:text-accent hover:border-accent/40 transition-colors disabled:opacity-50">
                  {{ promotingNews === r.code ? '…' : '移入手动' }}
                </button>
              </div>
            </div>
            <div v-if="r.group || r.note" class="text-[10px] text-muted leading-relaxed mb-1">
              {{ r.group }}<span v-if="r.group && r.note"> · </span>{{ r.note }}
            </div>
            <div class="flex items-center gap-x-2.5 gap-y-1 flex-wrap text-[10px] text-muted mb-1">
              <span>信号日 <b class="text-gray-300 font-mono">{{ r.signal_date || '—' }}</b></span>
              <span>到期 <b class="text-gray-300 font-mono">{{ r.expire_date || '—' }}</b></span>
              <span v-if="r.industry" class="truncate max-w-[120px]">{{ r.industry }}</span>
            </div>
            <!-- 关键位：与个股卡同口径（阻力=昨收 / 支撑=min(昨收,近5日低)；含已突破/已跌破/涨跌停） -->
            <div class="flex items-center gap-2 text-[11px] mb-2 flex-wrap">
              <span class="text-muted">阻力
                <b class="font-mono text-rise">{{ r.resistance != null ? fmtP(r.resistance) : '—' }}</b>
                <span class="text-[10px]">（{{ r.r_src || '—' }}）</span>
                <span v-if="isLimitUp(r.code)"
                  class="text-[10px] px-1 rounded bg-rise text-white font-semibold">涨停</span>
                <span v-else-if="Number(r.resistance) > 0 && snapOf(r.code) && snapOf(r.code).price > Number(r.resistance)"
                  class="text-[10px] text-rise font-semibold">已突破</span>
              </span>
              <span class="text-muted">支撑
                <b class="font-mono text-fall">{{ r.support != null ? fmtP(r.support) : '—' }}</b>
                <span class="text-[10px]">（{{ r.s_src || '—' }}）</span>
                <span v-if="isLimitDown(r.code)"
                  class="text-[10px] px-1 rounded bg-fall text-white font-semibold">跌停</span>
                <span v-else-if="Number(r.support) > 0 && snapOf(r.code) && snapOf(r.code).price < Number(r.support)"
                  class="text-[10px] text-fall font-semibold">已跌破</span>
              </span>
              <span v-if="snapOf(r.code)" class="text-muted">
                距阻力 <b class="font-mono text-rise">{{ fmtSigned(distPct(r.resistance, snapOf(r.code).price)) }}%</b>
                · 距支撑 <b class="font-mono text-fall">{{ fmtSigned(distPct(r.support, snapOf(r.code).price)) }}%</b>
              </span>
            </div>
            <!-- 公共面板：分时 + 五档盘口（与个股/题材候选卡同源；手动开始盯盘后才挂载） -->
            <WatchChartPane v-if="monitorActive && newsOpen[r.code] !== false"
              :code="r.code" :resistance="toNum(r.resistance)" :support="toNum(r.support)"
              :snap="snapOf(r.code)" :interval-ms="chartIntervalMs"
              :delay-ms="chartDelayBy(newsTargets.length, ri)" :regime="tbRegimeLabel" @qt="onQt" />
            <p v-else-if="!monitorActive" class="text-[10px] text-muted/70 mt-2">点右上角「▶ 开始盯盘」加载分时与盘口</p>
            <!-- 今日已触发信号（与个股卡同款） -->
            <div v-if="sigOf(r.code).length" class="mt-3 pt-2 border-t border-border/30 space-y-1">
              <div v-for="(s, i) in sigOf(r.code)" :key="i" class="text-[11px] text-gray-300">
                <span class="font-mono text-muted mr-2">{{ (s.pushed_at || '').slice(11, 16) }}</span>
                <span class="px-1 py-0.5 rounded text-[10px] mr-1"
                  :class="s.kind === 'breakout' ? 'bg-rise/15 text-rise'
                        : s.kind === 'breakdown' ? 'bg-fall/15 text-fall'
                        : 'bg-amber-500/15 text-amber-300'">{{ KIND_CN[s.kind] || s.kind }}</span>
                {{ s.detail }}
              </div>
            </div>
          </div>
        </div>
        <p class="text-[10px] text-muted/70 mt-2 leading-relaxed">
          AI 生成的主题关联，非投资建议；业务相关性未经核实。观察素材，不是买入推荐，
          T+{{ newsHold }} 到期自动移出；要长期跟踪请点「移入手动」（会占手动清单名额）。
        </p>
      </template>
    </div>

    <!-- ★★ 2026-12-22：日报「缩量启动形态」候选池（无到期，只手动移除，最多 15 只）
         数据源 = pattern_scan_daily，与日报/盘后简报同源；预登记中，非买入信号。 -->
    <div v-if="viewTab === 'pattern'" class="mt-2">
      <div class="flex items-center gap-2 flex-wrap text-[11px] text-muted mb-2">
        <span>形态扫描日 <b class="text-gray-300 font-mono">{{ patternDay || '—' }}</b></span>
        <span>候选 <b class="text-gray-300">{{ patternCap.active }}</b> 只 · 展示 {{ patternTargets.length }}/{{ patternMax }}</span>
        <span class="text-fuchsia-300/80">缩量启动形态 · 预登记中，非买入信号</span>
      </div>
      <p v-if="patternCap.hidden > 0"
        class="text-[10px] text-amber-300 mb-2 leading-relaxed">
        形态候选 <b>{{ patternCap.active }}</b> 只，超过上限 {{ patternMax }} 只 ⇒ 展示前 {{ patternCap.shown }} 只，
        另有 <b>{{ patternCap.hidden }}</b> 只未展示（移除旧的或移入手动后可再同步）。
      </p>
      <div v-if="!patternTargets.length"
        class="bg-card border border-border rounded-lg p-6 text-center text-xs text-muted">
        形态候选池为空<br />
        <span class="text-[10px] mt-1 inline-block leading-relaxed">
          日批扫描命中后自动同步；也可点上方「↻ 同步日报形态」补跑（无到期，移除只由你手动操作）
        </span>
      </div>
      <template v-else>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
          <div v-for="(r, ri) in patternSorted" :key="r.code"
            class="bg-card border rounded-lg p-3 min-w-0 transition-all"
            :class="patternOpen[r.code] === false ? 'border-border' : 'border-fuchsia-500/25'">
            <div class="flex items-center justify-between gap-2 flex-wrap mb-2">
              <div class="flex items-center gap-2 flex-wrap">
                <button @click="togglePattern(r.code)"
                  :title="patternOpen[r.code] === false ? '盯盘：展开分时并挂盘口' : '收起：不再拉分时（省额度）'"
                  class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
                  {{ patternOpen[r.code] === false ? '▸ 盯盘' : '▾ 收起' }}
                </button>
                <span class="text-sm font-bold"><StockName :code="r.code" :name="r.name" /></span>
                <span class="px-1.5 py-0.5 rounded text-[10px] border shrink-0 font-semibold bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30">
                  缩量启动
                </span>
                <template v-if="snapOf(r.code)">
                  <span class="text-sm font-mono text-gray-100">{{ fmtP(snapOf(r.code).price) }}</span>
                  <span class="text-xs font-mono" :class="pctCls(chgOf(r.code))">{{ fmtPct(chgOf(r.code)) }}</span>
                </template>
                <span v-else class="text-[11px] text-muted">（点「开始盯盘」取实时）</span>
                <span v-for="k in hitKinds(r.code)" :key="k"
                  class="px-1.5 py-0.5 rounded text-[10px]"
                  :class="k === 'breakout' ? 'bg-rise/15 text-rise'
                        : k === 'breakdown' ? 'bg-fall/15 text-fall'
                        : 'bg-amber-500/15 text-amber-300'">
                  {{ KIND_CN[k] || k }}
                </span>
              </div>
              <div class="flex items-center gap-1.5">
                <button type="button" @click="removePattern(r)" :disabled="removingPattern === r.code"
                  title="从形态候选池移除（同日重跑不复活；无到期，只由你手动移除）"
                  class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                         hover:text-fall hover:border-fall/40 transition-colors disabled:opacity-50">
                  {{ removingPattern === r.code ? '…' : '移除' }}
                </button>
                <button type="button" @click="promotePattern(r)" :disabled="promotingPattern === r.code"
                  title="加入手动盯盘清单（会占手动名额）"
                  class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                         hover:text-accent hover:border-accent/40 transition-colors disabled:opacity-50">
                  {{ promotingPattern === r.code ? '…' : '移入手动' }}
                </button>
              </div>
            </div>
            <div class="flex items-center gap-x-2.5 gap-y-1 flex-wrap text-[10px] text-muted mb-1">
              <span>信号日 <b class="text-gray-300 font-mono">{{ r.signal_date || '—' }}</b></span>
              <span>启动 <b class="text-gray-300">{{ r.launch_pct != null ? Number(r.launch_pct).toFixed(2) + '%' : '—' }}</b></span>
              <span>缩量比 <b class="text-gray-300">{{ r.vol_ratio != null ? Number(r.vol_ratio).toFixed(2) : '—' }}</b></span>
              <span>评分 <b class="text-gray-300">{{ r.score ?? '—' }}</b></span>
              <span v-if="r.board" class="truncate max-w-[80px]">{{ r.board }}</span>
            </div>
            <div class="flex items-center gap-2 text-[11px] mb-2 flex-wrap">
              <span class="text-muted">阻力
                <b class="font-mono text-rise">{{ r.resistance != null ? fmtP(r.resistance) : '—' }}</b>
                <span v-if="snapOf(r.code) && Number(r.resistance) > 0 && snapOf(r.code).price > Number(r.resistance)"
                  class="text-[10px] text-rise font-semibold">已突破</span>
              </span>
              <span class="text-muted">支撑
                <b class="font-mono text-fall">{{ r.support != null ? fmtP(r.support) : '—' }}</b>
                <span v-if="snapOf(r.code) && Number(r.support) > 0 && snapOf(r.code).price < Number(r.support)"
                  class="text-[10px] text-fall font-semibold">已跌破</span>
              </span>
            </div>
            <WatchChartPane v-if="monitorActive && patternOpen[r.code] !== false"
              :code="r.code" :resistance="toNum(r.resistance)" :support="toNum(r.support)"
              :snap="snapOf(r.code)" :interval-ms="chartIntervalMs"
              :delay-ms="chartDelayBy(patternTargets.length, ri)" :regime="tbRegimeLabel" @qt="onQt" />
            <p v-else-if="!monitorActive" class="text-[10px] text-muted/70 mt-2">点右上角「▶ 开始盯盘」加载分时与盘口</p>
            <div v-if="sigOf(r.code).length" class="mt-3 pt-2 border-t border-border/30 space-y-1">
              <div v-for="(s, i) in sigOf(r.code)" :key="i" class="text-[11px] text-gray-300">
                <span class="font-mono text-muted mr-2">{{ (s.pushed_at || '').slice(11, 16) }}</span>
                <span class="px-1 py-0.5 rounded text-[10px] mr-1"
                  :class="s.kind === 'breakout' ? 'bg-rise/15 text-rise'
                        : s.kind === 'breakdown' ? 'bg-fall/15 text-fall'
                        : 'bg-amber-500/15 text-amber-300'">{{ KIND_CN[s.kind] || s.kind }}</span>
                {{ s.detail }}
              </div>
            </div>
          </div>
        </div>
        <p class="text-[10px] text-muted/70 mt-2 leading-relaxed">
          形态研究结论：正边际但不赚钱（胜率 43~45%、T+5 全负），**预登记中**、非买入信号。
          无到期：只由你手动移除；要长期跟踪请点「移入手动」（占手动清单名额）。
        </p>
      </template>
    </div>

    <!-- ★★ 2026-12-22：买入入口（闸门 ready==3）应用回测最高胜率策略过滤（只读观察）
         `GET /score/batch/gate-watch/entry`：ready==3 +「高开>3%放弃」择时 + Top20。
         candidate_lab 8 策略回测中「置信度Top5·高开>3%放弃」胜率最高 56.8%、
         唯一累计正收益 +2.73%（盈亏比 1.26、夏普 0.57），增量来自「高开>3%放弃」。
         数据源 = 日批闸门快照 gate_snapshot_history，与教练卡 gate_entry 同源。 -->
    <div v-if="viewTab === 'gate'" class="mt-2">
      <div class="flex items-center gap-2 flex-wrap text-[11px] text-muted mb-2">
        <span>闸门快照日 <b class="text-gray-300 font-mono">{{ gateData.data_date || '—' }}</b>
          <span v-if="gateData.source === 'snapshot'" class="text-[10px] text-muted/70">（日批落库）</span></span>
        <span>市况 <b class="text-gray-300">{{ gateData.regime || '—' }}</b></span>
        <span>ready==3 <b class="text-amber-300">{{ gateData.ready3 ?? 0 }}</b> 只 ⇒
          高开≤{{ gateData.gap_pct ?? 3 }}% 过滤后 <b class="text-emerald-300">{{ gateTargets.length }}</b> 只</span>
        <span v-if="gateData.n_drop_gap" class="text-[10px] text-fall/90">高开剔除 {{ gateData.n_drop_gap }}</span>
        <span v-if="gateData.n_no_price" class="text-[10px] text-muted/70">无实时开盘 {{ gateData.n_no_price }}</span>
      </div>
      <div class="mb-2 text-[10px] text-amber-300/80 leading-relaxed">
        应用回测最高胜率策略「置信度Top5·高开>3%放弃」（8 策略胜率 56.8%、唯一累计正收益 +2.73%）：
        剔除次日高开 &gt;{{ gateData.gap_pct ?? 3 }}% 的票，按主力占额取前 {{ gateData.top ?? 20 }} 只。
        <b class="text-gray-300">描述性观察，非买入信号。</b>
      </div>
      <div v-if="!gateTargets.length"
        class="bg-card border border-border rounded-lg p-6 text-center text-xs text-muted">
        当前无通过过滤的 ready==3 候选<br />
        <span class="text-[10px] mt-1 inline-block leading-relaxed">
          防御市天然为 0（机制预期，不是故障）；或全部高开 &gt;{{ gateData.gap_pct ?? 3 }}% 被剔除。
          市况转好后点「↻ 刷新」重读。
        </span>
      </div>
      <template v-else>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
          <div v-for="(r, ri) in gateSorted" :key="r.code"
            class="bg-card border rounded-lg p-3 min-w-0 transition-all"
            :class="gateOpen[r.code] === false ? 'border-border' : 'border-amber-500/25'">
            <div class="flex items-center justify-between gap-2 flex-wrap mb-2">
              <div class="flex items-center gap-2 flex-wrap">
                <button @click="toggleGate(r.code)"
                  :title="gateOpen[r.code] === false ? '盯盘：展开分时并挂盘口' : '收起：不再拉分时（省额度）'"
                  class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
                  {{ gateOpen[r.code] === false ? '▸ 盯盘' : '▾ 收起' }}
                </button>
                <span class="text-sm font-bold"><StockName :code="r.code" :name="r.name" /></span>
                <span class="px-1.5 py-0.5 rounded text-[10px] border shrink-0 font-semibold bg-amber-500/15 text-amber-300 border-amber-500/30">
                  三条件就绪
                </span>
                <span v-if="r.gap_pct != null"
                  class="px-1.5 py-0.5 rounded text-[10px] border shrink-0"
                  :class="r.gap_pct > 0 ? 'bg-rise/15 text-rise border-rise/30' : 'bg-fall/15 text-fall border-fall/30'"
                  :title="'当日开盘相对昨收高开幅度（回测高开>3%放弃口径）'">
                  高开 {{ r.gap_pct > 0 ? '+' : '' }}{{ r.gap_pct }}%
                </span>
                <template v-if="snapOf(r.code)">
                  <span class="text-sm font-mono text-gray-100">{{ fmtP(snapOf(r.code).price) }}</span>
                  <span class="text-xs font-mono" :class="pctCls(chgOf(r.code))">{{ fmtPct(chgOf(r.code)) }}</span>
                </template>
                <span v-else class="text-[11px] text-muted">（点「开始盯盘」取实时）</span>
                <span v-for="k in hitKinds(r.code)" :key="k"
                  class="px-1.5 py-0.5 rounded text-[10px]"
                  :class="k === 'breakout' ? 'bg-rise/15 text-rise'
                        : k === 'breakdown' ? 'bg-fall/15 text-fall'
                        : 'bg-amber-500/15 text-amber-300'">
                  {{ KIND_CN[k] || k }}
                </span>
              </div>
              <button type="button" @click="promoteGate(r)"
                title="加入手动盯盘清单（会占手动名额）"
                class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                       hover:text-accent hover:border-accent/40 transition-colors">
                移入手动
              </button>
            </div>
            <div v-if="r.position_label" class="text-[10px] text-muted mb-1">建议仓位 {{ r.position_label }}
              <b class="text-gray-300">{{ r.position_pct ?? '—' }}%</b></div>
            <div class="flex items-center gap-x-2.5 gap-y-1 flex-wrap text-[10px] text-muted mb-1">
              <span>主力阶段 <b class="text-gray-300">{{ r.phase_cn || '—' }}</b></span>
              <span>5日主力占额 <b class="text-gray-300">{{ r.flow5_amt != null ? Number(r.flow5_amt).toFixed(2) + '%' : '—' }}</b></span>
              <span v-if="r.price_pos != null">筹码位置 <b class="text-gray-300">{{ (Number(r.price_pos) * 100).toFixed(0) }}%</b></span>
              <span v-if="r.winner_ratio != null">获利盘 <b class="text-gray-300">{{ (Number(r.winner_ratio) * 100).toFixed(0) }}%</b></span>
            </div>
            <!-- 关键位（与其余 tab 同口径） -->
            <div class="flex items-center gap-2 text-[11px] mb-2 flex-wrap">
              <span class="text-muted">阻力
                <b class="font-mono text-rise">{{ r.resistance != null ? fmtP(r.resistance) : '—' }}</b>
                <span v-if="snapOf(r.code) && Number(r.resistance) > 0 && snapOf(r.code).price > Number(r.resistance)"
                  class="text-[10px] text-rise font-semibold">已突破</span>
              </span>
              <span class="text-muted">支撑
                <b class="font-mono text-fall">{{ r.support != null ? fmtP(r.support) : '—' }}</b>
                <span v-if="snapOf(r.code) && Number(r.support) > 0 && snapOf(r.code).price < Number(r.support)"
                  class="text-[10px] text-fall font-semibold">已跌破</span>
              </span>
            </div>
            <!-- 实时盯盘面板：分时 + 五档盘口（点「开始盯盘」后挂载） -->
            <WatchChartPane v-if="monitorActive && gateOpen[r.code] !== false"
              :code="r.code" :resistance="toNum(r.resistance)" :support="toNum(r.support)"
              :snap="snapOf(r.code)" :interval-ms="chartIntervalMs"
              :delay-ms="chartDelayBy(gateSorted.length, ri)" :regime="tbRegimeLabel" @qt="onQt" />
            <p v-else-if="!monitorActive" class="text-[10px] text-muted/70 mt-2">点右上角「▶ 开始盯盘」加载分时与盘口</p>
            <div v-if="(r.strategies || []).length" class="text-[10px] text-muted mt-1">
              战法附注：{{ (r.strategies || []).map(s => s.name || s).join('、') }}
            </div>
            <div v-if="r.hint" class="text-[10px] text-muted mt-1">{{ r.hint }}</div>
            <div v-if="sigOf(r.code).length" class="mt-3 pt-2 border-t border-border/30 space-y-1">
              <div v-for="(s, si) in sigOf(r.code)" :key="si" class="text-[11px] text-gray-300">
                <span class="font-mono text-muted mr-2">{{ (s.pushed_at || '').slice(11, 16) }}</span>
                <span class="px-1 py-0.5 rounded text-[10px] mr-1"
                  :class="s.kind === 'breakout' ? 'bg-rise/15 text-rise'
                        : s.kind === 'breakdown' ? 'bg-fall/15 text-fall'
                        : 'bg-amber-500/15 text-amber-300'">{{ KIND_CN[s.kind] || s.kind }}</span>
                {{ s.detail }}
              </div>
            </div>
          </div>
        </div>
        <p class="text-[10px] text-muted/70 mt-2 leading-relaxed">
          {{ gateData.basis || '只读观察，不自动推送、不进决策链；描述性对比无显著性检验，样本窗口短不可当结论。' }}
          高开用实时行情内存缓存（盘中每 ~120s 刷新），非交易时段为最近快照口径。
        </p>
      </template>
    </div>

    <!-- ★★ 2026-12-26：建仓盯盘空态（还没有模拟建仓底仓） -->
    <div v-if="viewTab === 'built' && !loading && !builtTargets.length"
      class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      暂无建仓个股<br />
      <span class="text-[10px] mt-1 inline-block">
        「交易总览 → 做对了没有」的模拟建仓底仓会自动出现在这里，带买点与已发生买卖做T点位
      </span>
    </div>

    <!-- ② 空态（仅「我的盯盘」） -->
    <div v-if="viewTab === 'main' && !loading && !(status.targets || []).length"
      class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      没有持仓，也没有自定义清单<br />
      <span class="text-[10px] mt-1 inline-block">
        搜索代码 / 名称添加（最多 {{ status.max_codes || 30 }} 只）；清单与持仓自动合并展示
      </span>
      <!-- ★ 2026-12-06（M3）：自选 ↔ 盯盘打通 —— 此前用户要在两页各加一次，
           这里直接取前 5 只自选导入（5 = 单次导入批量，不是盯盘上限）。 -->
      <div class="mt-3">
        <button type="button" @click="importFromWatchlist" :disabled="importing"
          class="px-3 py-1 rounded text-xs border border-cyan-400/40 text-cyan-300
                 hover:bg-cyan-400/10 disabled:opacity-50 transition-colors">
          {{ importing ? '导入中…' : '从自选股导入（取前 5 只）' }}
        </button>
      </div>
    </div>

    <!-- ③ 盯盘卡：★ 2026-11-28 两只股票**左右并排**（最多 5 只自动换行）。
         原来每张卡占满整行，2 只要滚两屏；现在一行两张，盘口卖/买仍并排、高度不变。 -->
    <!-- ★ 2026-11-29：瀑布流（原生 CSS 多列，columns-2 + break-inside-avoid）——
         收起/展开卡片时下方自动补位；多列下 grid 的行对齐失效，间距改用卡片自身 mb-3 -->
    <!-- ★★ 2026-11-30：自定义顺序时的「恢复默认」入口（放在 columns 外，
         否则它自己也会被多列布局当成一列内容） -->
    <!-- ★★ 2026-12-13：候选池 tab —— 独立通道的简化卡片（展开才挂分时，省额度）。
         ★ 同日按用户要求改为与个股盯盘**同一套瀑布流**（md:columns-2 + break-inside-avoid）：
         原先按"单列列表"写的 space-y-2，宽屏下一行只放一张卡，太浪费横向空间。 -->
    <div v-if="viewTab === 'rotation'">
      <!-- ★ 2026-12-15（用户："超过15个就将文字提示出来"）：容量超限显式说明 -->
      <p v-if="rotCap && rotCap.hidden > 0"
        class="text-[10px] text-amber-300 mb-2 leading-relaxed">
        候选池有效 <b>{{ rotCap.active }}</b> 只，超过上限 {{ rotCap.max }} 只 ⇒
        按置信度取前 {{ rotCap.shown }} 只展示，另有 <b>{{ rotCap.hidden }}</b> 只未展示
        （可在上方按「↻ 同步当日候选」重算或等 T+3 到期自动移出）
      </p>
      <div v-if="!rotTargets.length"
        class="bg-card border border-border rounded-lg p-6 text-center text-xs text-muted">
        候选池为空<br />
        <span class="text-[10px] mt-1 inline-block leading-relaxed">
          入选条件 = <b class="text-emerald-300">题材启动</b> 或 <b class="text-sky-300">主力吸筹</b>（并集）；
          两者<b class="text-violet-300">同时满足</b>的标为「启动+吸筹」（少数，未单独回测）。<br />
          日批每日自动同步；休市日点上方「↻ 同步当日候选」按<b class="text-gray-300">最近交易日</b>补跑。
        </span>
      </div>
      <template v-else>
        <!-- ★ 2026-12-13（方案 B）：与个股盯盘同一套卡片外壳；
             头部字段保留候选池语义（入选理由 / 移入手动 / 移除 / 到期），其余视觉与交互对齐。
             ★ 2026-12-15（用户："从左到右排序"）：`columns-2` 是**列优先**（左列填满再右列）；
               改成 `grid-cols-2` 才是**行优先**（左→右，再下一行）。 -->
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
        <div v-for="(r, ri) in rotSorted" :key="r.code"
          class="bg-card border rounded-lg p-3 min-w-0 transition-all"
          :class="rotOpen[r.code] === false ? 'border-border' : 'border-emerald-500/25'">
          <!-- 头部：与个股卡同样的字号/徽章口径；「收起」语义也一致（收起不挂分时，省额度） -->
          <div class="flex items-center justify-between gap-2 flex-wrap mb-2">
            <div class="flex items-center gap-2 flex-wrap">
              <button @click="toggleRot(r.code)"
                :title="rotOpen[r.code] === false ? '盯盘：展开分时并挂盘口' : '收起：不再拉分时（省额度）'"
                class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
                {{ rotOpen[r.code] === false ? '▸ 盯盘' : '▾ 收起' }}
              </button>
              <span class="text-sm font-bold"><StockName :code="r.code" :name="r.name" /></span>
              <!-- 主徽章 = 入选理由，候选池特有（个股卡没有这个维度） -->
              <span class="px-1.5 py-0.5 rounded text-[10px] border shrink-0 font-semibold"
                    :class="reasonCls(r.reason)">{{ r.reason || '高置信' }}</span>
              <template v-if="snapOf(r.code)">
                <span class="text-sm font-mono text-gray-100">{{ fmtP(snapOf(r.code).price) }}</span>
                <span class="text-xs font-mono" :class="pctCls(chgOf(r.code))">{{ fmtPct(chgOf(r.code)) }}</span>
              </template>
              <span v-else class="text-[11px] text-muted">（点「扫描」取实时）</span>
            </div>
            <div class="flex items-center gap-1.5">
              <button type="button" @click="removeRot(r)" :disabled="removing === r.code"
                title="从候选池移除（同日重跑不会再出现；新交易日的新信号仍可入池）"
                class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                       hover:text-fall hover:border-fall/40 transition-colors disabled:opacity-50">
                {{ removing === r.code ? '…' : '移除' }}
              </button>
              <button type="button" @click="promoteRot(r)" :disabled="promoting === r.code"
                class="text-[10px] px-2 py-0.5 rounded border border-border text-muted
                       hover:text-accent hover:border-accent/40 transition-colors disabled:opacity-50">
                {{ promoting === r.code ? '…' : '移入手动' }}
              </button>
            </div>
          </div>
          <!-- 候选池特有的第二行：阶段/板块/撑阻/到期 -->
          <div class="flex items-center gap-x-2.5 gap-y-1 flex-wrap text-[10px] text-muted">
            <span class="shrink-0">{{ r.stage || '—' }}<template v-if="r.phase"> · 主力{{ r.phase }}</template></span>
            <span class="truncate max-w-[88px] shrink-0" :title="r.plate">{{ r.plate }}</span>
            <span class="shrink-0">撑 {{ r.support != null ? fmtP(r.support) : '—' }} / 阻 {{ r.resistance != null ? fmtP(r.resistance) : '—' }}</span>
            <span class="text-muted/70 shrink-0">到期 {{ r.expire_date }}</span>
          </div>
          <!-- ★ 公共面板：分时 + 五档盘口，与个股卡逐像素同源；错峰按候选池条数摊开 -->
          <WatchChartPane v-if="monitorActive && rotOpen[r.code] !== false"
            :code="r.code" :resistance="toNum(r.resistance)" :support="toNum(r.support)"
            :snap="snapOf(r.code)" :interval-ms="chartIntervalMs"
            :delay-ms="chartDelayBy(rotTargets.length, ri)" :regime="tbRegimeLabel" @qt="onQt" />
          <p v-else-if="!monitorActive" class="text-[10px] text-muted/70 mt-2">点右上角「▶ 开始盯盘」加载分时与盘口</p>
        </div>
        </div>
        <!-- 免责声明放在 columns 外，否则它自己会被当成一列内容 -->
        <p class="text-[10px] text-muted/70 leading-relaxed px-1">
          ⚠️ 观察通道：回测仅 <b class="text-gray-300">9 笔样本</b>（T+3 胜率 77.8%，不具统计显著性），
          <b class="text-gray-300">不是买入推荐</b>。到期自动移出；要长期跟踪请点「移入手动」
          （会占手动清单名额）。
        </p>
      </template>
    </div>

    <div v-if="viewTab === 'main' && order.length && (status.targets || []).length"
         class="flex items-center justify-end gap-2 mb-1 -mt-1">
      <span class="text-[10px] text-muted/70">已自定义顺序 · 按住左上角 ⠿ 拖拽换位 · 收起的卡自动排到末尾</span>
      <button class="text-[10px] text-muted hover:text-accent underline decoration-dotted"
              @click="resetOrder">恢复默认</button>
    </div>
    <!-- ★★ 2026-12-26：建仓个股说明条（首 tab，功能同「我的盯盘」+ 买点浮盈 + 已发生买卖点位） -->
    <p v-if="viewTab === 'built' && builtTargets.length"
       class="text-[10px] text-muted/80 mb-2 leading-relaxed">
      <b class="text-violet-300">建仓盯盘</b> · 模拟底仓 {{ builtTargets.length }} 只 ·
      按实时涨幅降序 · 每卡显示<b class="text-gray-300">买点与相对买点涨跌</b>，
      分时图叠加<b class="text-gray-300">已发生的买卖做T点位</b>（与预案推算买卖点区分）·
      ⚠️ 模拟盘记录，不进决策链
    </p>
    <!-- ★ 主 tab 与建仓盯盘共用同一套卡片（关键位/情报行/分时+五档/信号/AI/做T） -->
    <div v-if="viewTab === 'main' || viewTab === 'built'" class="md:columns-2 gap-3">
    <!-- ★★ 2026-11-30（用户："个股卡片改为可随意互换位置"）：
         原生 HTML5 拖拽 —— 按住头部 ⠿ 手柄拖动即可换位，顺序存 localStorage。
         `draggable` 恒为 true，但 `dragstart` 里会校验"本次是否从手柄按下"，
         否则取消 ⇒ 卡片内的按钮、悬浮层、分时图手势全部不受影响。 -->
    <div v-for="(t, ti) in (viewTab === 'built' ? builtSorted : displayTargets)" :key="t.code"
      class="bg-card border rounded-lg p-3 min-w-0 mb-3 break-inside-avoid transition-all"
      :class="[
        hitKinds(t.code).length ? 'border-amber-500/50' : 'border-border',
        dragOverCode === String(t.code) ? 'ring-2 ring-accent/70 border-accent/60' : '',
        dragCode === String(t.code) ? 'opacity-40' : '',
      ]"
      draggable="true"
      @mousedown="onCardMouseDown($event, t.code)"
      @dragstart="onDragStart($event, t.code)"
      @dragover="onDragOver($event, t.code)"
      @dragleave="onDragLeave(t.code)"
      @drop="onDrop($event, t.code)"
      @dragend="onDragEndCleanup">
      <!-- 头部：名称（代码）+ 现价 + 移除 -->
      <div class="flex items-center justify-between gap-2 flex-wrap mb-2">
        <div class="flex items-center gap-2 flex-wrap">
          <!-- 拖拽手柄：只有按住它才能拖动整卡（建仓盯盘按涨幅排序，不拖拽） -->
          <span v-if="viewTab !== 'built'" data-drag-handle
            class="cursor-grab active:cursor-grabbing select-none text-muted/60 hover:text-accent -ml-1 px-0.5 text-sm leading-none"
            title="按住拖拽，调整卡片顺序">⠿</span>
          <span class="text-sm font-bold"><StockName :code="t.code" :name="t.name" /></span>
          <!-- ★★ 2026-12-26：建仓盯盘专属「买点 + 相对买点涨跌」chip -->
          <template v-if="viewTab === 'built' && t.buy_price">
            <span class="px-1.5 py-0.5 rounded text-[10px] bg-violet-500/15 text-violet-300 border border-violet-500/30 font-mono"
              :title="`模拟建仓买点 ${fmtP(t.buy_price)}（${t.buy_date || '—'}，${fmtVol(t.shares)}股）`">
              买点 {{ fmtP(t.buy_price) }}
            </span>
            <span v-if="buyPctOf(t) != null" class="text-[11px] font-mono font-semibold"
              :class="buyPctOf(t) >= 0 ? 'text-rise' : 'text-fall'">
              {{ fmtSigned(buyPctOf(t)) }}%
            </span>
          </template>
          <!-- ★ 可做T 徽标：该代码在最新一批做T预案里 feasible，分时图上会出现买卖点 -->
          <span v-if="tPlanOf(t.code)" :title="tPlanTitle(t.code)"
            class="px-1.5 py-0.5 rounded text-[10px] bg-fuchsia-500/15 text-fuchsia-300 border border-fuchsia-500/30">
            可做T
          </span>
          <!-- ★★ 2026-11-29（用户："对用户持仓做t有帮助的功能也加到个股盯盘页"）：
               今日 T 仓位 chip —— 有未平 T 时显眼标注（正T/反T · 浮盈%），hover 看开仓明细 +
               今日已平笔数/净利。浮盈随扫描现价实时重算（正T=(现价−开仓)×股数，反T 反向）。 -->
          <div v-if="(tOpenByCode[t.code] || []).length" class="relative group">
            <span class="inline-block cursor-help px-1.5 py-0.5 rounded text-[10px] font-semibold border"
              :class="tFloatCls(t.code)"
              :title="tOpenTitle(t.code)">
              🔄 {{ tDirLabel(t.code) }}未平 {{ fmtSigned(tFloatPct(t.code)) }}%
            </span>
            <div class="hidden group-hover:block absolute left-0 top-full mt-1 z-30 w-80 bg-card border border-border rounded-lg shadow-xl p-2 space-y-0.5">
              <div class="text-[10px] text-muted mb-1">今日做T 执行（模拟盘口径，盈亏含费用）</div>
              <div v-for="(t, i) in tOpenByCode[t.code]" :key="i" class="flex items-center justify-between text-[11px] text-gray-300">
                <span>{{ t.direction === 'long_t' ? '正T' : '反T' }} {{ t.shares }}股</span>
                <span class="font-mono">开 {{ Number(t.open_price)?.toFixed?.(2) ?? t.open_price }}
                  → 浮盈 <b :class="(tFloatPct(t.code) ?? 0) >= 0 ? 'text-rise' : 'text-fall'">{{ fmtSigned(tFloatOne(t, snapOf(t.code)?.price)) }}%</b></span>
              </div>
              <div v-if="(tClosedByCode[t.code] || []).length" class="flex items-center justify-between text-[11px] text-muted pt-0.5 border-t border-border/30">
                <span>今日已平 {{ tClosedByCode[t.code].length }} 笔</span>
                <span class="font-mono" :class="(tClosedPnl(t.code) || 0) >= 0 ? 'text-rise' : 'text-fall'">{{ fmtSigned(tClosedPnl(t.code)) }}元</span>
              </div>
              <div class="text-[9px] text-muted mt-0.5">开平仓由 t_trade_loop 自动执行（尾盘 14:50 强平不留隔夜）</div>
            </div>
          </div>
          <template v-if="snapOf(t.code)">
            <span class="text-sm font-mono text-gray-100">{{ fmtP(snapOf(t.code).price) }}</span>
            <span class="text-xs font-mono" :class="pctCls(chgOf(t.code))">{{ fmtPct(chgOf(t.code)) }}</span>
          </template>
          <span v-else class="text-[11px] text-muted">（点「扫描」取实时）</span>
          <span v-for="k in hitKinds(t.code)" :key="k"
            class="px-1.5 py-0.5 rounded text-[10px]"
            :class="k === 'breakout' ? 'bg-rise/15 text-rise'
                  : k === 'breakdown' ? 'bg-fall/15 text-fall'
                  : 'bg-amber-500/15 text-amber-300'">
            {{ KIND_CN[k] || k }}
          </span>
        </div>
        <div class="flex items-center gap-1.5">
          <!-- 跟随持仓/建仓的标的没有"移除"（移除的是持仓本身，不归这里管） -->
          <template v-if="viewTab === 'built'">
            <span class="text-[10px] text-violet-300/80">建仓 {{ t.buy_date || '' }}</span>
          </template>
          <template v-else>
            <button v-if="t.source === 'manual'" @click="remove(t.code)"
              class="text-[10px] px-2 py-0.5 rounded border border-border text-muted hover:text-fall hover:border-fall/40 transition-colors">
              移除
            </button>
            <span v-else class="text-[10px] text-muted">来自持仓</span>
          </template>
          <!-- ★ AI 解析上移到头部（2026-11-29 用户："为了节省高度，AI解析按钮放在顶部"）：
               点击生成/重新解析（结果缓存于页面对象 reviews，重新解析即替换）；hover 看已有结果 -->
          <div class="relative group flex items-center gap-1">
            <button @click="review(t.code)" :disabled="reviewing[t.code]"
              class="text-[10px] leading-none px-1.5 py-1 rounded border transition-colors disabled:opacity-50"
              :class="reviews[t.code] ? 'bg-accent/10 text-accent border-accent/30'
                : 'border-border text-muted hover:text-accent hover:border-accent/40'">
              {{ reviewing[t.code] ? '解析中…' : (reviews[t.code] ? '🤖 解析↻' : '🤖 AI') }}
            </button>
            <div class="hidden group-hover:block absolute right-0 top-full mt-1 z-30 w-80 bg-card border border-border rounded-lg shadow-xl p-2">
              <div class="text-[10px] text-muted mb-1">
                LLM 盘面解析（观察器输出，非投资建议）<template v-if="reviews[t.code]"> · {{ reviews[t.code].at }}</template>
              </div>
              <div v-if="reviews[t.code]"
                class="text-[11px] text-gray-300 leading-relaxed whitespace-pre-wrap">{{ reviews[t.code].text }}</div>
              <div v-else-if="reviewing[t.code]" class="text-[11px] text-muted py-2">正在解析…（LLM 链路约 10~30s）</div>
              <div v-else class="text-[11px] text-muted py-2">点击「AI」生成盘面解析；结果缓存在页面里，重新解析即替换</div>
            </div>
          </div>
          <!-- ★ 2026-12-01：文案表意 —— "收起"会同时挪到列表下方，"盯盘"会挪回前面。
               用户原话："需要盯盘的放在前几个，暂时不盯盘的收起，放下面"。 -->
          <button @click="toggleCard(t.code)"
            :title="collapsed[t.code] ? '盯盘：移到前面并展开分时' : '收起：移到下面，且不再拉分时（省额度）'"
            class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
            {{ collapsed[t.code] ? '▸ 盯盘' : '▾ 收起' }}
          </button>
        </div>
      </div>

      <!-- ★ 收起的卡只留头部（名称/价格/徽标），不挂分时图 —— 限流额度省下来 -->
      <div v-if="!collapsed[t.code]">
      <!-- 关键位 -->
      <div class="flex items-center gap-2 text-[11px] mb-3 flex-wrap">
        <span class="text-muted">阻力
          <b class="font-mono text-rise">{{ fmtP(t.resistance) }}</b>
          <span class="text-[10px]">（{{ t.r_src || '—' }}）</span>
          <!-- ★ 现价越过关键位的状态标注（关键位是当日静态参考，跌破/突破要显式说）
               ★★ 2026-12-02：涨停时不写"已突破"，改写「涨停」实心标 ——
               阻力=昨收，涨停价=昨收×1.1，此时"突破"是恒等式，写"已突破"反而误导。 -->
          <span v-if="isLimitUp(t.code)"
            class="text-[10px] px-1 rounded bg-rise text-white font-semibold">涨停</span>
          <span v-else-if="Number(t.resistance) > 0 && snapOf(t.code) && snapOf(t.code).price > Number(t.resistance)"
            class="text-[10px] text-rise font-semibold">已突破</span>
        </span>
        <span class="text-muted">支撑
          <b class="font-mono text-fall">{{ fmtP(t.support) }}</b>
          <span class="text-[10px]">（{{ t.s_src || '—' }}）</span>
          <span v-if="isLimitDown(t.code)"
            class="text-[10px] px-1 rounded bg-fall text-white font-semibold">跌停</span>
          <span v-else-if="Number(t.support) > 0 && snapOf(t.code) && snapOf(t.code).price < Number(t.support)"
            class="text-[10px] text-fall font-semibold">已跌破</span>
        </span>
        <span v-if="snapOf(t.code)" class="text-muted">
          委差 <b class="font-mono" :class="(snapOf(t.code).bid_diff || 0) >= 0 ? 'text-rise' : 'text-fall'">
            {{ fmtVol(snapOf(t.code).bid_diff) }}
          </b>
        </span>
        <!-- ★ 2026-11-29：量比/换手/振幅/流通市值（分时接口 qt 字段顺带返回，零额外请求） -->
        <template v-if="qtOf(t.code)">
          <span class="text-muted">量比
            <b class="font-mono text-gray-200">{{ fmtN(qtOf(t.code).volRatio) }}</b>
          </span>
          <span class="text-muted">换手
            <b class="font-mono text-gray-200">{{ fmtN(qtOf(t.code).turnover) }}%</b>
          </span>
          <span class="text-muted">振幅
            <b class="font-mono text-gray-200">{{ fmtN(qtOf(t.code).amplitude) }}%</b>
          </span>
          <span class="text-muted">流通
            <b class="font-mono text-gray-200">{{ fmtCapYi(qtOf(t.code).floatCapYi) }}</b>
          </span>
        </template>
      </div>

      <!-- ★ 2026-12-27：建仓计划位（build_plan 同口径：买点/止损/目标）——
           与上一行「日内提醒线（阻力=昨收/支撑=min(昨收,5日低)）」是**两套口径**，别混用 -->
      <div v-if="t.plan && (t.plan.buy || t.plan.stop || t.plan.target)"
        class="flex items-center gap-2 text-[11px] mb-2 flex-wrap">
        <span class="px-1.5 py-0.5 rounded text-[10px] border border-violet-500/30 bg-violet-500/10 text-violet-300">建仓计划位</span>
        <span class="text-muted">买点 <b class="font-mono text-gray-100">{{ fmtP(t.plan.buy) }}</b></span>
        <span v-if="t.plan.stop != null" class="text-muted">止损 <b class="font-mono text-fall">{{ fmtP(t.plan.stop) }}</b></span>
        <span v-if="t.plan.target != null" class="text-muted">目标 <b class="font-mono text-rise">{{ fmtP(t.plan.target) }}</b></span>
        <span v-if="snapOf(t.code) && Number(t.plan.buy) > 0" class="text-muted">
          距买点 <b class="font-mono" :class="Number(distPct(t.plan.buy, snapOf(t.code).price)) >= 0 ? 'text-rise' : 'text-fall'">{{ fmtSigned(distPct(t.plan.buy, snapOf(t.code).price)) }}%</b>
        </span>
        <span class="text-[10px] text-muted/70">{{ planTitle(t.plan) }}</span>
      </div>

      <!-- ★★ 2026-12-02（用户："个股盯盘更希望看到仓位管理指导"）：
           A/B/C 三条件（A 主力根据 / B 不追高 / C 市况）+ 档位 + 被谁压制。
           关键区分：「只等市况」= 转档就能买，值得盯；「个股自身缺口」= 转档也白搭。
           数据来自 coach.position_sizing（与决策卡同源），5 分钟服务端缓存。 -->
      <div v-if="posOf(t.code)" class="flex items-center gap-1.5 text-[11px] mb-2 flex-wrap">
        <span class="text-muted">仓位</span>
        <b class="font-mono px-1 rounded border"
          :class="(posOf(t.code).suggested_pct || 0) > 0
            ? 'text-rise border-rise/30 bg-rise/10'
            : 'text-muted border-border'">
          {{ posOf(t.code).label || '—' }} {{ posOf(t.code).suggested_pct || 0 }}%
        </b>
        <span v-for="k in ['A','B','C']" :key="k"
          :title="k === 'A' ? 'A 主力根据' : (k === 'B' ? 'B 不追高' : 'C 市况允许')"
          class="px-1 rounded text-[10px] border font-mono"
          :class="posOf(t.code).conditions[k]
            ? 'text-rise border-rise/30'
            : 'text-muted/70 border-border line-through'">{{ k }}</span>
        <span class="text-[10px]"
          :class="posOf(t.code).blocked_by === 'C' && posOf(t.code).conditions.A
            && posOf(t.code).conditions.B ? 'text-amber-300' : 'text-muted'">
          {{ posOf(t.code).verdict }}
        </span>
      </div>

      <!-- ★ 2026-11-29：情报行 —— 消息面 / 关键价位 / 主力行为 / 空间，hover 出详情浮层 -->
      <div class="flex items-center gap-2 flex-wrap text-[10px] mt-2">
        <!-- 情报行整块拉取失败的显式提示（自动重试一次，仍失败可点「扫描」重拉） -->
        <span v-if="extrasError" title="主力/消息/预案数据拉取失败（Supabase 连接池或网络）。已自动重试；仍失败可点「扫描」重拉。"
          class="inline-block px-1.5 py-0.5 rounded border border-amber-500/40 bg-amber-500/10 text-amber-300">
          ⚠️ 情报加载失败
        </span>
        <!-- 消息面：东财搜索+快讯双源（300s/只缓存），情绪分沿用 news_sentiment 口径 -->
        <div v-if="extraOf(t.code)?.news" class="relative group">
          <span class="inline-block cursor-default px-1.5 py-0.5 rounded border border-border bg-white/5 text-muted group-hover:text-gray-200 group-hover:border-accent/40 transition-colors">
            📰 消息 <b class="text-gray-200">{{ extraOf(t.code).news.count }}</b>·{{ extraOf(t.code).news.level_text || '中性' }}
          </span>
          <div class="hidden group-hover:block absolute left-0 top-full mt-1 z-30 w-80 bg-card border border-border rounded-lg shadow-xl p-2">
            <div class="text-[10px] text-muted mb-1">
              消息面 · 情绪分 {{ fmtN(extraOf(t.code).news.score) }} · {{ extraOf(t.code).news.level_text }}（东财，300s 缓存）
            </div>
            <div v-for="(n, i) in extraOf(t.code).news.items" :key="i"
              class="text-[10px] leading-relaxed py-0.5 text-gray-300">
              <span :class="n.score > 0 ? 'text-rise' : 'text-fall'">{{ n.score > 0 ? '▲' : '▼' }}</span>
              {{ n.title }}
              <span class="text-muted ml-1">{{ (n.time || '').slice(5, 16) }}</span>
            </div>
            <div v-if="!extraOf(t.code).news.items?.length" class="text-[10px] text-muted">近期无带情绪倾向的消息</div>
          </div>
        </div>
        <!-- 关键价位：hover 汇总全部可用参考位（纯前端拼装，数据都在手） -->
        <div class="relative group">
          <span class="inline-block cursor-default px-1.5 py-0.5 rounded border border-border bg-white/5 text-muted group-hover:text-gray-200 group-hover:border-accent/40 transition-colors">
            🎯 关键价位
          </span>
          <div class="hidden group-hover:block absolute left-0 top-full mt-1 z-30 w-72 bg-card border border-border rounded-lg shadow-xl p-2 space-y-0.5">
            <div class="text-[10px] text-muted mb-1">关键价位一览（图上已画的有标注）</div>
            <div v-if="snapOf(t.code)" class="text-[10px] text-gray-300">
              均价 <b class="font-mono">{{ fmtP(qtOf(t.code)?.avg ?? snapOf(t.code).avg_price) }}</b>（图上黄线）
              · 今开 <b class="font-mono">{{ fmtP(qtOf(t.code)?.open) }}</b>
            </div>
            <div class="text-[10px] text-gray-300">阻力 <b class="font-mono text-rise">{{ fmtP(t.resistance) }}</b>（{{ t.r_src || '—' }}，图上红虚线）</div>
            <div class="text-[10px] text-gray-300">支撑 <b class="font-mono text-fall">{{ fmtP(t.support) }}</b>（{{ t.s_src || '—' }}，图上绿虚线）</div>
            <div v-if="tPlanOf(t.code)" class="text-[10px] text-gray-300">
              T支撑 <b class="font-mono text-fall">{{ fmtP(tPlanOf(t.code).support) }}</b>
              · T阻力 <b class="font-mono text-rise">{{ fmtP(tPlanOf(t.code).resistance) }}</b>（图上点线）
            </div>
            <div v-if="snapOf(t.code)" class="text-[10px] text-gray-300">
              涨停 <b class="font-mono text-rise">{{ fmtP(snapOf(t.code).limit_up) }}</b>
              · 跌停 <b class="font-mono text-fall">{{ fmtP(snapOf(t.code).limit_down) }}</b>
            </div>
          </div>
        </div>
        <!-- 主力行为：mainforce_state 日批（阶段/信号/资金/筹码），语义高亮（红=流入/涨、绿=流出/跌）。
             extras 正常但该股无日批数据 ⇒ 显示 —（明确"没数据"，而不是整个 chip 消失） -->
        <div v-if="extraOf(t.code)" class="relative group">
          <span class="inline-block cursor-default px-1.5 py-0.5 rounded font-semibold transition-colors"
            :class="mfChipCls(t.code)">
            🧠 主力 {{ mfOf(t.code).phase_cn || '—' }}<template v-if="mfOf(t.code).signal_cn">·{{ mfOf(t.code).signal_cn }}</template>
          </span>
          <div class="hidden group-hover:block absolute left-0 top-full mt-1 z-30 w-80 bg-card border border-border rounded-lg shadow-xl p-2">
            <div class="text-[10px] text-muted mb-1">主力行为（日批 {{ mfOf(t.code).date || '—' }}）</div>
            <!-- 一行一指标的栅格布局：标签左、值右，值语义高亮 -->
            <div class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-[10px]">
              <span class="text-muted">阶段</span>
              <span class="text-right font-semibold" :class="mfPhaseCls(t.code)">{{ mfOf(t.code).phase_cn || '—' }}<template v-if="mfOf(t.code).signal_cn"> · {{ mfOf(t.code).signal_cn }}</template></span>
              <span class="text-muted">连续净流入</span>
              <span class="text-gray-100 text-right">{{ mfOf(t.code).flow_consec_cn || '—' }}</span>
              <span class="text-muted">5日净流入</span>
              <span class="text-right font-mono font-semibold" :class="(mfOf(t.code).flow5_amt_yuan || 0) >= 0 ? 'text-rise' : 'text-fall'">{{ fmtVolSigned(mfOf(t.code).flow5_amt_yuan) }}元</span>
              <span class="text-muted">占额累计</span>
              <span class="text-right font-mono font-semibold" :class="mfAmtCls(t.code)">{{ fmtSigned(mfOf(t.code).flow5_amt) }}%</span>
              <span class="text-muted">获利盘</span>
              <span class="text-gray-100 text-right font-mono">{{ fmtN((mfOf(t.code).winner_ratio || 0) * 100, 0) }}%</span>
              <span class="text-muted">筹码位置</span>
              <span class="text-gray-100 text-right font-mono">{{ fmtN((mfOf(t.code).price_pos || 0) * 100, 0) }}%</span>
              <span class="text-muted">筹码集中度</span>
              <span class="text-gray-100 text-right font-mono">{{ fmtN(mfOf(t.code).concentration) }}</span>
              <span class="text-muted">相对成本</span>
              <span class="text-right font-mono font-semibold" :class="(mfOf(t.code).cost_bias || 0) >= 0 ? 'text-rise' : 'text-fall'">{{ fmtSigned(mfOf(t.code).cost_bias) }}%</span>
            </div>
            <div class="text-[10px] text-muted mt-1">占额累计 >5% 过峰值区、>20% 极端流入陷阱区（ScoreRank 同口径）；集中度越小越控盘</div>
          </div>
        </div>
        <!-- ★★ 2026-11-29：底仓 + 浮盈（做T 的底仓参照；数据 = /t-trade/summary 的 holdings，
             真实持仓优先于模拟底仓，模拟仓显式标注） -->
        <span v-if="holdingsOf(t.code)" class="inline-block px-1.5 py-0.5 rounded border border-border bg-white/5 text-muted">
          💰 持仓 <b class="font-mono text-gray-200">{{ fmtVol(Math.abs(Number(holdingsOf(t.code).shares) || 0)) }}股</b>
          · 成本 <b class="font-mono text-gray-200">{{ fmtP(holdingsOf(t.code).cost) }}</b>
          · 浮盈 <b class="font-mono font-semibold" :class="holdPctCls(t.code)">{{ fmtSigned(holdPct(t.code)) }}%</b>
          <span v-if="holdingsOf(t.code).sim" class="text-amber-400/80">模拟</span>
        </span>
        <!-- 距关键位空间（现价 → 阻力/支撑，盯盘口径） -->
        <span v-if="snapOf(t.code)" class="inline-block px-1.5 py-0.5 rounded border border-border bg-white/5 text-muted">
          📐 距阻力 <b class="font-mono text-rise">{{ fmtSigned(distPct(t.resistance, snapOf(t.code).price)) }}%</b>
          · 距支撑 <b class="font-mono text-fall">{{ fmtSigned(distPct(t.support, snapOf(t.code).price)) }}%</b>
        </span>
        <!-- ★★ 2026-12-26：已发生的买卖/做T点位（分时图上叠加实点标识），hover 看逐笔 -->
        <div v-if="tradePointsOf(t.code).length" class="relative group">
          <span class="inline-block cursor-default px-1.5 py-0.5 rounded border border-violet-500/30 bg-violet-500/10 text-violet-300">
            ✅ 已成交 {{ tradePointsOf(t.code).length }} 笔
          </span>
          <div class="hidden group-hover:block absolute left-0 top-full mt-1 z-30 w-72 bg-card border border-border rounded-lg shadow-xl p-2">
            <div class="text-[10px] text-muted mb-1">已发生的建仓/清仓/做T点位（分时图实点，模拟盘口径）</div>
            <div v-for="(p, i) in tradePointsOf(t.code).slice(-8)" :key="i"
              class="flex items-center justify-between text-[10px] text-gray-300 py-0.5">
              <span class="font-mono text-muted">{{ String(p.ts || '').slice(5, 16) }}</span>
              <span>{{ p.label || p.kind }}</span>
              <span class="font-mono">{{ fmtP(p.price) }} <span class="text-muted">×{{ fmtVol(p.shares) }}</span></span>
            </div>
          </div>
        </div>
      </div>

      <!-- ★ 2026-12-13（方案 B）：分时图 + 五档盘口抽成公共面板，与候选池卡共用同一套视觉/交互。
           唯一差别是错峰延迟：个股按手动清单条数摊开，候选按候选池条数摊开。 -->
      <WatchChartPane v-if="monitorActive" :code="t.code"
        :resistance="toNum(t.resistance)" :support="toNum(t.support)"
        :t-plan="tPlanOf(t.code)" :snap="snapOf(t.code)"
        :trade-points="tradePointsOf(t.code)"
        :interval-ms="chartIntervalMs" :delay-ms="chartDelay(ti)"
        :regime="tbRegimeLabel" @qt="onQt" />
      <p v-else class="text-[10px] text-muted/70 mt-2">点右上角「▶ 开始盯盘」加载分时、盘口与实时提醒</p>

      <!-- 今日已触发信号 -->
      <div v-if="sigOf(t.code).length" class="mt-3 pt-2 border-t border-border/30 space-y-1">
        <div v-for="(s, i) in sigOf(t.code)" :key="i" class="text-[11px] text-gray-300">
          <span class="font-mono text-muted mr-2">{{ (s.pushed_at || '').slice(11, 16) }}</span>
          <span class="px-1 py-0.5 rounded text-[10px] mr-1"
            :class="s.kind === 'breakout' ? 'bg-rise/15 text-rise'
                  : s.kind === 'breakdown' ? 'bg-fall/15 text-fall'
                  : 'bg-amber-500/15 text-amber-300'">{{ KIND_CN[s.kind] || s.kind }}</span>
          {{ s.detail }}
        </div>
      </div>
      </div>
    </div>
    </div>

    <!-- ④ 规则说明（随接口下发，前端不硬编码口径） -->
    <div class="bg-card border border-border rounded-lg p-3">
      <div class="text-xs font-bold text-gray-200 mb-2">口径与边界</div>
      <ul class="text-[11px] text-muted space-y-1 leading-relaxed">
        <li>· <b class="text-gray-300">阻力 = 昨收价</b>：昨日收盘是最强心理位，昨日堆在该价的卖单会延续到今日</li>
        <li>· <b class="text-gray-300">支撑 = min(昨收, 近 5 日最低)</b>：跌破昨收后，下方看近 5 日实测低点</li>
        <li>· 突破/跌破阈值 {{ ((status.rules?.break_pct || 0.003) * 100).toFixed(1) }}%</li>
        <!-- ★★ 2026-12-22：只提醒重要信号 —— 压单/托单过频且阈值未校准，仅展示五档盘口 -->
        <li>· <b class="text-gray-300">只提醒重要信号</b>：关键位突破/跌破 + 涨停/跌停推企微；
            压单/托单<b class="text-gray-300">只在盘口展示、不推提醒</b>（挂单随时可撤，易幌骗）</li>
        <!-- ★★ 2026-12-02：涨停/跌停不判突破/跌破 —— 那是恒等式，不是信号 -->
        <li>· <b class="text-gray-300">涨停/跌停不判突破/跌破</b>：阻力=昨收，涨停价=昨收×1.1，
            「突破昨收」是恒等式、零信息量 ⇒ 封板**单列为一类信号**（不丢失，也不再误标为突破）</li>
        <li>· 每只票每类信号每日最多 1 条；<b class="text-gray-300">手动点「开始盯盘」才加载</b>，
            盘中每 {{ status.rules?.interval_sec || 60 }} 秒自动刷新</li>
        <li>· ⚠️ <b class="text-gray-300">观察器，不是买卖建议</b>；阈值未回测校准，仅供盯盘参考</li>
      </ul>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import StockName from '../components/StockName.vue'
// ★ 2026-12-13（方案 B）：分时图 + 五档盘口的公共面板，个股卡与候选卡共用
import WatchChartPane from '../components/WatchChartPane.vue'
import WorkbenchTopBar from '../components/workbench/WorkbenchTopBar.vue'
// displayMeta 导出的是 pctClass（TopicRotation 里的 pctCls 是它自己的本地函数）
import { pctClass as pctCls, signNum, LEVEL_SOURCE, levelSourceCls } from '../composables/displayMeta'
import {
  getWatchRadar, addWatchTarget, removeWatchTarget, scanWatchRadar,
  watchRadarLlmReview, getWatchRadarExtras, getWatchQuotes,
  getMarketEmotion, getAmountRealtime,
  getMacroSnapshot, getMarketRegime,
  // ★ 2026-12-13：候选池盯盘（独立通道）
  syncWatchRotation,
  removeWatchRotation,
  // ★ 2026-12-20：消息映射候选池（带标记、T+3 到期）
  syncWatchNews,
  removeWatchNews,
  // ★ 2026-12-22：日报缩量启动形态候选池（无到期，只手动移除）
  syncWatchPattern,
  removeWatchPattern,
  } from '../api/modules/market'
// ★ 2026-12-22：买入入口（闸门 ready==3）—— 复用评分域的闸门过滤接口（只读）
import { getGateWatchEntry } from '../api/modules/score'
import { searchStock } from '../api/modules/stock'
// ★ 2026-12-06（M3）：空态"从自选股导入"需要读自选清单
import { getUserWatchlist } from '../api/modules/portfolio'
// ★ 2026-12-06（H4 补漏）：本页也读市场状态，统一走共享缓存
import {
  getMarketOverviewCached as getMarketOverview,
  getMarketTemperatureCached as getMarketTemperature,
} from '../composables/useMarketSessionState'
// ★ 2026-12-05（P1）：做T summary 三页共享缓存（原 getTTradeSummary 直接调用）
import { useTTradeSummary } from '../composables/useTTradeSummary'

const KIND_CN = {
  breakout: '▲ 突破', breakdown: '▼ 跌破',
  wall_ask: '🧱 压单', wall_bid: '🛡 托单',
  // ★ 2026-12-02（缺陷 #3）：封板单列 —— 之前涨停被整条丢弃，
  //   回灌 9948 条实测它是全样本唯一正期望类型（次日 +1.28% / 胜率 53.1%）。
  limit_up: '🔴 涨停', limit_down: '🟢 跌停',
}

const status = ref({})
const snaps = ref({})            // {code: snapshot}（含五档）
// ★★ 2026-12-22（用户："个股盯盘不自动加载盯盘，手动加载"）：
//   进入页面只加载清单/宏观/情报等静态信息，**不自动 scan、不自动 3 秒报价、
//   不挂载分时图**；点「▶ 开始盯盘」才启动盯盘循环（scan + 分时 + 报价轮询）。
// ★★ 2026-12-24（用户："开始盯盘是当前选中 tab 的，切换 tab 后停止非选中 tab 的盯盘"）：
//   `monitorActive` 表示"已手动开启盯盘"；盯哪个 tab 由 `viewTab` 唯一决定：
//   `monitorCodes()` 只取当前 tab，各 tab 内容外层本就有 `v-if="viewTab === 'xxx'"`
//   ⇒ 切 tab 时旧 tab 分时卸载、报价/扫描只服务新 tab。
const monitorActive = ref(false)
const loading = ref(false)
const scanning = ref(false)
const adding = ref(false)
const err = ref('')
const scanMsg = ref('')

// ★★ 2026-12-13（用户："高置信候选自动加入盯盘，跟现在的区分开，切换 tab 查看"）：
//   候选池是**独立通道** —— 名额独立（不挤占手动/持仓）、T+3 到期自动移出。
//   ⚠️ 观察通道：回测仅 9 笔样本，不是买入推荐。
const viewTab = ref('built')                // 'built' | 'main' | 'rotation' | 'news' | 'pattern' | 'gate'
// ★★ 2026-12-26：建仓个股通道（首 tab「建仓盯盘」，服务端 status.built 下发；
//   带买点 buy_price / 建仓日 buy_date / shares，复用「我的盯盘」整套卡片功能）
const builtTargets = computed(() => (status.value.built && status.value.built.targets) || [])
const builtSorted = computed(() => sortByChg(builtTargets.value))
// 相对买点涨跌%（现价 vs 建仓买点）；无报价/无买点返回 null
function buyPctOf(t) {
  const bp = Number(t.buy_price)
  const px = snapOf(String(t.code))?.price
  return (bp > 0 && px > 0) ? (px / bp - 1) * 100 : null
}
// ★★ 2026-12-26：该股**已发生的买卖做T点位**（extras.trade_points，来自 t_trade_exec.timeline）
//   传给分时图叠加标识，与「预案推算的 ▲买/▼卖」区分（实点=真实成交，预案=待触发）。
function tradePointsOf(code) {
  return extraOf(code)?.trade_points || []
}
// ★ 2026-12-20：消息映射候选池（服务端 status.news 下发；带「消息映射+方向+主线」标记）
const newsTargets = computed(() => (status.value.news && status.value.news.targets) || [])
const newsMax = computed(() => (status.value.news && status.value.news.max) || 15)
const newsHold = computed(() => (status.value.news && status.value.news.hold_days) || 3)
const newsDay = computed(() => (status.value.news && status.value.news.date) || '')
const newsCap = computed(() => {
  const c = status.value.news && status.value.news.capacity
  if (c) return c
  const n = (status.value.news && status.value.news.targets || []).length
  return { active: n, shown: n, hidden: 0, max: newsMax.value }
})
// ★ 2026-12-20：消息映射卡与我的盯盘/候选池同款「收起/盯盘」语义（收起不挂分时，省额度）
const newsOpen = ref({})
function toggleNews(code) {
  newsOpen.value = { ...newsOpen.value, [code]: newsOpen.value[code] === false }
}
const syncingNews = ref(false)
const newsMsg = ref('')
const removingNews = ref('')
const promotingNews = ref('')
function directionCls(direction) {
  if (direction === '利好') return 'bg-rose-500/15 text-rose-300 border-rose-500/30'
  if (direction === '利空') return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
  return 'bg-white/5 text-muted border-border'
}
async function syncNews() {
  if (syncingNews.value) return
  syncingNews.value = true
  newsMsg.value = ''
  try {
    const { data } = await syncWatchNews()
    const _parts = []
    if (data && data.note) _parts.push(data.note)
    _parts.push(`已同步 ${(data && data.stored) || 0} 只`
      + `（映射日 ${(data && data.date) || '—'}，到期 ${(data && data.expire_date) || '—'}）`)
    newsMsg.value = _parts.join('；')
    await reload()
    // ★ 2026-12-22：不再自动进入盯盘 —— 只有已点「开始盯盘」时才刷新实时行情
    if (monitorActive.value && newsTargets.value.length) { await scan(true); pollQuotes() }
  } catch (e) {
    newsMsg.value = '同步失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    syncingNews.value = false
    setTimeout(() => { newsMsg.value = '' }, 6000)
  }
}
async function removeNews(r) {
  if (removingNews.value) return
  removingNews.value = r.code
  try {
    await removeWatchNews(r.code)
    newsMsg.value = `${r.name || r.code} 已从消息映射候选池移除`
    await reload()
  } catch (e) {
    newsMsg.value = '移除失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    removingNews.value = ''
    setTimeout(() => { newsMsg.value = '' }, 5000)
  }
}
async function promoteNews(r) {
  if (promotingNews.value) return
  promotingNews.value = r.code
  try {
    await addWatchTarget(r.code, r.name || '')
    newsMsg.value = `${r.name || r.code} 已加入手动盯盘清单`
    await reload()
  } catch (e) {
    newsMsg.value = '加入失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    promotingNews.value = ''
    setTimeout(() => { newsMsg.value = '' }, 5000)
  }
}
// ★ 2026-12-22：日报缩量启动形态候选池（无到期，只手动移除，最多 15 只）
const patternTargets = computed(() => (status.value.pattern && status.value.pattern.targets) || [])
const patternMax = computed(() => (status.value.pattern && status.value.pattern.max) || 15)
const patternDay = computed(() => {
  const ds = patternTargets.value.map(r => r.signal_date || '').filter(Boolean)
  return ds.length ? ds.sort().slice(-1)[0] : ''
})
const patternCap = computed(() => {
  const c = status.value.pattern && status.value.pattern.capacity
  if (c) return c
  const n = patternTargets.value.length
  return { active: n, shown: n, hidden: 0, max: patternMax.value }
})
const patternOpen = ref({})
function togglePattern(code) {
  patternOpen.value = { ...patternOpen.value, [code]: patternOpen.value[code] === false }
}
const syncingPattern = ref(false)
const patternMsg = ref('')
const removingPattern = ref('')
const promotingPattern = ref('')
async function syncPattern() {
  if (syncingPattern.value) return
  syncingPattern.value = true
  patternMsg.value = ''
  try {
    const { data } = await syncWatchPattern()
    patternMsg.value = `已同步 ${(data && data.stored) || 0} 只（形态扫描日 ${(data && data.date) || '—'}）`
      + ((data && data.note) ? `；${data.note}` : '')
    await reload()
  } catch (e) {
    patternMsg.value = '同步失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    syncingPattern.value = false
    setTimeout(() => { patternMsg.value = '' }, 6000)
  }
}
async function removePattern(r) {
  if (removingPattern.value) return
  removingPattern.value = r.code
  try {
    await removeWatchPattern(r.code)
    patternMsg.value = `${r.name || r.code} 已从形态候选池移除（不会再自动回池）`
    await reload()
  } catch (e) {
    patternMsg.value = '移除失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    removingPattern.value = ''
    setTimeout(() => { patternMsg.value = '' }, 5000)
  }
}
async function promotePattern(r) {
  if (promotingPattern.value) return
  promotingPattern.value = r.code
  try {
    await addWatchTarget(r.code, r.name || '')
    patternMsg.value = `${r.name || r.code} 已加入手动盯盘清单`
    await reload()
  } catch (e) {
    patternMsg.value = '加入失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    promotingPattern.value = ''
    setTimeout(() => { patternMsg.value = '' }, 5000)
  }
}
// ★ 2026-12-22：买入入口（闸门 ready==3）—— 应用回测最高胜率策略（高开>3%放弃 + TopN）过滤
const gateData = ref({})
const gateTargets = computed(() => gateData.value.items || [])
const gateOpen = ref({})
function toggleGate(code) {
  gateOpen.value = { ...gateOpen.value, [code]: gateOpen.value[code] === false }
}
const gateLoading = ref(false)
async function loadGate() {
  gateLoading.value = true
  try {
    const { data } = await getGateWatchEntry(20, 3.0)
    gateData.value = data || {}
  } catch (e) {
    gateData.value = { items: [], error: e?.message || '加载失败' }
  } finally {
    gateLoading.value = false
  }
}
function openGateTab() {
  viewTab.value = 'gate'
  if (!gateData.value.items) loadGate()
}
async function promoteGate(r) {
  try {
    await addWatchTarget(r.code, r.name || '')
    await reload()
    alert(`${r.name || r.code} 已加入手动盯盘清单`)
  } catch (e) {
    alert('加入失败：' + (e?.response?.data?.detail || e?.message || '未知'))
  }
}
const rotOpen = ref({})                     // 候选卡**收起**状态：key 不存在 = 默认展开（与个股卡一致）
const rotTargets = computed(() => (status.value.rotation && status.value.rotation.targets) || [])
const rotMax = computed(() => (status.value.rotation && status.value.rotation.max) || 15)
const rotHold = computed(() => (status.value.rotation && status.value.rotation.hold_days) || 3)
// ★ 2026-12-15：容量（超过 15 只时文字提示）；后端没给就按长度兜底
const rotCap = computed(() => {
  const c = status.value.rotation && status.value.rotation.capacity
  if (c) return c
  const n = (status.value.rotation && status.value.rotation.targets || []).length
  return { active: n, shown: n, hidden: 0, max: rotMax.value }
})
// 默认展开：未记录/已展开 → 收起；已收起 → 展开（与个股卡的 toggleCard 语义一致）
function toggleRot(code) {
  rotOpen.value = { ...rotOpen.value, [code]: rotOpen.value[code] === false }
}
// 入选理由配色（用户："方便区分"）：启动=绿 / 吸筹=蓝 / 两者都满足=紫（实测不会出现）
function reasonCls(reason) {
  if (reason === '启动+吸筹') return 'bg-violet-500/15 text-violet-300 border-violet-500/30'
  if (reason === '题材启动') return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
  if (reason === '主力吸筹') return 'bg-sky-500/15 text-sky-300 border-sky-500/30'
  return 'bg-white/5 text-muted border-border'
}
const syncingRot = ref(false)
const rotMsg = ref('')
async function syncRot() {
  if (syncingRot.value) return
  syncingRot.value = true
  rotMsg.value = ''
  try {
    const { data } = await syncWatchRotation()
    const _parts = []
    if (data && data.note) _parts.push(data.note)
    // 休市日补跑时 note 说明「按最近交易日」，但仍要显示条数和数据日 —— 否则看不到补了什么
    _parts.push(`已同步 ${(data && data.stored) || 0} 只`
      + `（数据日 ${(data && data.date) || '—'}，到期 ${(data && data.expire_date) || '—'}）`)
    rotMsg.value = _parts.join('；')
    await reload()
  } catch (e) {
    rotMsg.value = '同步失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    syncingRot.value = false
    setTimeout(() => { rotMsg.value = '' }, 6000)
  }
}
// ★ 2026-12-15：从候选池移除（用户要求）。软删除 removed=1 —— 同日重跑不复活。
const removing = ref('')
async function removeRot(r) {
  if (removing.value) return
  removing.value = r.code
  try {
    await removeWatchRotation(r.code)
    scanMsg.value = `${r.name || r.code} 已从候选池移除`
    await reload()
  } catch (e) {
    scanMsg.value = '移除失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    removing.value = ''
    setTimeout(() => { scanMsg.value = '' }, 5000)
  }
}
// 候选 → 手动清单（用户认可后才移；不自动迁移，保持"手动是显式意图"的语义）
const promoting = ref('')
async function promoteRot(r) {
  if (promoting.value) return
  promoting.value = r.code
  try {
    await addWatchTarget(r.code, r.name || '')
    scanMsg.value = `${r.name || r.code} 已加入手动盯盘清单`
    await reload()
  } catch (e) {
    scanMsg.value = '加入失败：' + (e?.response?.data?.detail || e?.message || '未知')
  } finally {
    promoting.value = ''
    setTimeout(() => { scanMsg.value = '' }, 5000)
  }
}
// ★ 2026-11-29：搜索添加（代码/名称统一；后端 /stock/search 走腾讯内存缓存秒回）
const searchQ = ref('')
const searchResults = ref([])
const searchOpen = ref(false)
const searching = ref(false)
let searchTimer = null
let timer = null
let quoteTimer = null      // ★ 3 秒价格轮询（与 60 秒 scan 分开）
let briefTimer = null      // ★ 60 秒盘面速览（overview/emotion/成交额）
let topBarTimer = null     // ★ 120 秒顶栏（宏观 24h 刷 / A股项仅交易窗口）

// ★ 2026-11-29：分时走势内嵌卡片（MinuteChart 自绘 + 腾讯分时直连，阻力/支撑叠加在图上）
function toNum(v) { const n = Number(v); return Number.isFinite(n) ? n : null }

// ★ 2026-11-29：做T 买卖点 —— 预案随 /watch-radar/extras 一起批量下发（**只查盯盘这几只**，
//   一条 DISTINCT ON SQL，代替原 /t-trade/plans?limit=500 全市场慢请求）。
//   有 feasible 预案 ⇒ 卡片标「可做T」+ 图上 T支撑/T阻力 点线与分时买卖点标记。
function tPlanOf(code) { return extraOf(code)?.t_plan || null }
// ★ 2026-12-27：建仓计划位（status.plan，build_plan 同口径）；与「阻力=昨收」的日内提醒线是两套口径
function planTitle(p) {
  if (!p) return ''
  const bits = []
  if (p.src === 'user_trade_plans') {
    bits.push(`交易计划 ${p.plan_date || ''}`)
    bits.push(p.status === 'holding' ? '已建仓' : '等待买点')
  } else {
    bits.push(`build_plan ${p.plan_date || ''}`)
  }
  if (p.support_type) bits.push(p.support_type)
  if (p.space_pct != null) bits.push(`空间 ${p.space_pct}%`)
  if (p.ratio != null) bits.push(`仓位 ${Math.round(Number(p.ratio) * 100)}%`)
  return '· ' + bits.join(' · ')
}
function tPlanTitle(code) {
  const p = tPlanOf(code)
  if (!p) return ''
  const f = (x, n = 2) => (Number.isFinite(Number(x)) ? Number(x).toFixed(n) : '—')
  return `做T预案（${p.plan_date || '—'}）：T支撑 ${f(p.support)} / T阻力 ${f(p.resistance)}`
    + ` · 空间 ${f(p.space_pct)}%（≈${f(p.space_atr_mult)}×ATR） · 建议仓位 ${Math.round(Number(p.ratio || 0) * 100)}%`
}

// ★ 2026-11-29：qt 扩展行情（量比/换手/振幅/流通市值）—— 分时接口同一响应里就有，
//   MinuteChart emit 上来，卡片**零额外请求**展示。
const qtExtra = ref({})          // {code: {volRatio, turnover, amplitude, floatCapYi, ...}}
function onQt(e) { qtExtra.value[e.code] = e }
function qtOf(code) { return qtExtra.value[String(code)] || null }
function fmtN(v, n = 2) { const x = Number(v); return Number.isFinite(x) ? x.toFixed(n) : '—' }
function fmtCapYi(v) {
  const x = Number(v)
  if (!Number.isFinite(x)) return '—'
  return x >= 1e4 ? (x / 1e4).toFixed(2) + '万亿' : x.toFixed(0) + '亿'
}
function fmt1(v) {
  const x = Number(v)
  if (!Number.isFinite(x)) return '—'
  return (x > 0 ? '+' : '') + x.toFixed(1)
}
function fmtSigned(v, n = 2) {
  const x = Number(v)
  if (!Number.isFinite(x)) return '—'
  return (x > 0 ? '+' : '') + x.toFixed(n)
}
function fmtVolSigned(v) {
  const x = Number(v)
  if (!Number.isFinite(x)) return '—'
  return (x > 0 ? '+' : '') + fmtVol(x)
}

// ★ 2026-11-29：卡片展开/收起（localStorage 记忆）。收起的卡不挂 MinuteChart —— 不拉分时、
//   不算买卖点，顺带把限流额度省下来；头部（名称/现价/涨跌/徽标）保持常驻。
const COLLAPSE_KEY = 'watch_radar_collapsed'
const collapsed = ref((() => {
  try { return JSON.parse(localStorage.getItem(COLLAPSE_KEY) || '{}') } catch { return {} }
})())
// ★ 2026-12-01：抽出持久化，`toggleCard` 与 `onDrop`（拖拽跨区）共用
function saveCollapsed() {
  try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify(collapsed.value)) } catch { /* 存不了就算了 */ }
}
function toggleCard(code) {
  collapsed.value[code] = !collapsed.value[code]
  saveCollapsed()
}

// ★ 2026-11-29（用户："腾讯做不到秒级吗"）—— 价格与曲线彻底分工：
//   价格/五档 → `/watch-radar/quotes`（快照批量 1 请求，**3 秒级**，服务端共享缓存）
//   分时曲线   → 腾讯分时接口（**单只**，实测不支持批量）⇒ 降到 30s 基准
//   分时是分钟粒度，刷到 10s 也不会多出一个点，之前 10s 纯属浪费额度。
const chartIntervalMs = computed(() => {
  // ★ 2026-12-24：按当前 tab 可见卡片数自适应（含买入入口）
  let n = (status.value.targets || []).length
  if (viewTab.value === 'rotation') n = rotTargets.value.length
  else if (viewTab.value === 'news') n = newsTargets.value.length
  else if (viewTab.value === 'pattern') n = patternTargets.value.length
  else if (viewTab.value === 'gate') n = gateTargets.value.length
  n = Math.max(1, n)
  return Math.max(30000, Math.min(60000, Math.round(n * 3000)))
})

// ★★ 2026-12-24（用户："开始盯盘是当前选中 tab 的，切换 tab 后停止非选中 tab 的盯盘"）：
//   只返回**当前选中 tab** 的盯盘代码 —— 报价轮询 / 扫描不再拉取非选中 tab 的票，
//   配合各 tab 分时面板的 v-if 门控，切 tab 时旧 tab 分时卸载、报价停刷，
//   盯盘目标随选中 tab 走。买入入口（gate）也纳入实时盯盘。
function monitorCodes() {
  const byTab = {
    built: builtTargets.value,
    main: status.value.targets || [],
    rotation: (status.value.rotation && status.value.rotation.targets) || [],
    news: (status.value.news && status.value.news.targets) || [],
    pattern: (status.value.pattern && status.value.pattern.targets) || [],
    gate: gateTargets.value,
  }
  const seen = new Set()
  const out = []
  for (const x of (byTab[viewTab.value] || [])) {
    const c = String((x && x.code) || '')
    if (c && !seen.has(c)) { seen.add(c); out.push(c) }
  }
  return out
}

// ★★ 2026-12-24（用户："除了我的盯盘，其余 tab 按涨幅从大到小排序，左1右2"）：
//   非 main 的卡片按实时涨幅（chgOf）降序排；grid-cols-2 行优先填充即左1右2。
//   尚无报价（未盯盘）时 chgOf=None 排末尾、保持后端原序（稳定排序）。
function sortByChg(list) {
  return [...(list || [])].sort((a, b) =>
    (chgOf(b.code) ?? -1e9) - (chgOf(a.code) ?? -1e9))
}
const rotSorted = computed(() => sortByChg(rotTargets.value))
const newsSorted = computed(() => sortByChg(newsTargets.value))
const patternSorted = computed(() => sortByChg(patternTargets.value))
const gateSorted = computed(() => sortByChg(gateTargets.value))

// ★★ 2026-11-29：3 秒轮询实时快照（仅盘中）。**merge 而不是替换** ——
//   quotes 只回价格/五档/wall_thr，而 resistance/support/detail/kind 来自
//   `scan`（60s 一次，要查关键位），直接覆盖会把关键位弄丢。
async function pollQuotes() {
  const codes = monitorCodes()
  if (!codes.length) return
  try {
    const { data: d } = await getWatchQuotes(codes)
    if (!d || !d.ok) return
    const cur = { ...snaps.value }
    for (const [code, q] of Object.entries(d.quotes || {})) {
      cur[code] = { ...(cur[code] || {}), ...q }
    }
    snaps.value = cur
  } catch { /* 静默：价格轮询失败不打扰用户，等下一轮 */ }
}
// 第 i 张卡的启动延迟：把 N 个请求均匀摊在一个周期内（0 / T / 2T …）。
// ★ 2026-12-13（方案 B）：抽成带 n 参数供两套清单共用 —— 个股按手动清单条数，候选按候选池条数。
function chartDelayBy(n, i) {
  return Math.round((Number(i) || 0) * (chartIntervalMs.value / Math.max(1, Number(n) || 1)))
}
function chartDelay(ti) {
  return chartDelayBy((status.value.targets || []).length, ti)
}

// ═════════ 卡片排序（★★ 2026-11-30，用户："个股卡片改为可随意互换位置"）═════════
// 【为什么顺序放前端、不改后端】
//   盯盘清单 = 手动 ∪ 持仓，持仓随时增减 ⇒ 后端存 `sort_order` 会和"并集"打架：
//   新加的仓插在第几位？手动/持仓谁优先？而**展示顺序是纯个人偏好**，
//   按 code 记在 localStorage 最稳 —— 清单怎么变，已知顺序都保留，新票追加到末尾。
// 【为什么用原生 HTML5 DnD】项目没有拖拽库（package.json 只有 vue/echarts/axios），
//   为最多 20 张卡引入 sortablejs 不划算；原生 API 足够，零依赖零体积。
// 【为什么必须"按住手柄才能拖"】卡片里有按钮、悬浮层、分时图；整卡随意拖会吞掉
//   点击与图表手势。用头部 ⠿ 手柄判定（终端类界面通行做法）。
//   ⚠️ 不用响应式 ref 记"是否从手柄按下"：Vue 的响应式更新走微任务，
//      而 `draggable` 属性必须在 **mousedown 时**就已生效，否则 dragstart 不触发。
//      ⇒ 用普通变量（同步赋值），稳。
const ORDER_KEY = 'watch_radar_order'
const order = ref((() => {
  try { return JSON.parse(localStorage.getItem(ORDER_KEY) || '[]') } catch { return [] }
})())

function saveOrder(codes) {
  order.value = codes
  try { localStorage.setItem(ORDER_KEY, JSON.stringify(codes)) } catch { /* 存不了就算了 */ }
}

// 展示顺序：按 order 排；order 里没有的（新加标的 / 新加仓）追加到末尾并保持后端原序
// ★★ 2026-12-01（用户："个股盯盘的拖拽还是不够灵活…初衷是需要盯盘的放在前几个，
//   暂时不盯盘的收起，放下面"）：
//   **收起的卡永远排后面** —— 这样"收起"一个动作同时完成两件事：
//     ① 不挂分时图（省限流）  ② 自动挪到列表下方
//   不需要"先收起、再拖到后面"两步。
//   ⚠️ 这条规则会吞掉跨区拖拽 ⇒ `onDrop` 里必须让被拖的卡**跟随目标卡的状态**。
const displayTargets = computed(() => {
  const list = status.value.targets || []
  const idx = new Map(order.value.map((c, i) => [String(c), i]))
  return list
    .map((t, i) => ({ t, i, k: idx.has(String(t.code)) ? idx.get(String(t.code)) : 1e6 + i }))
    .sort((a, b) => {
      const ca = collapsed.value[String(a.t.code)] ? 1 : 0
      const cb = collapsed.value[String(b.t.code)] ? 1 : 0
      if (ca !== cb) return ca - cb          // 展开的在前、收起的在后
      return a.k - b.k
    })
    .map(x => x.t)
})

let _dragFromHandle = false     // 本次 mousedown 是否落在手柄上（同步变量，见上）
let _dragArmedCode = ''
const dragCode = ref('')        // 正在拖的 code（用于半透明）
const dragOverCode = ref('')    // 悬停目标（用于高亮）

function onCardMouseDown(e, code) {
  const el = e.target
  _dragFromHandle = !!(el && el.closest && el.closest('[data-drag-handle]'))
  _dragArmedCode = _dragFromHandle ? String(code) : ''
}

function onDragStart(e, code) {
  const c = String(code)
  if (!_dragFromHandle || _dragArmedCode !== c) {
    e.preventDefault()          // 不是从手柄拖 ⇒ 一律拒绝（保护卡片内的点击/选择）
    return
  }
  dragCode.value = c
  try {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', c)   // Firefox 不 setData 不许拖
  } catch { /* 忽略 */ }
}

function onDragOver(e, code) {
  if (!dragCode.value) return
  e.preventDefault()                            // 必须，否则不触发 drop
  try { e.dataTransfer.dropEffect = 'move' } catch { /* 忽略 */ }
  if (dragOverCode.value !== String(code)) dragOverCode.value = String(code)
}

function onDragLeave(code) {
  if (dragOverCode.value === String(code)) dragOverCode.value = ''
}

function onDrop(e, code) {
  e.preventDefault()
  const from = dragCode.value
  const to = String(code)
  onDragEndCleanup()
  if (!from || from === to) return
  // 基于**当前展示顺序**移动，再把完整顺序写回（含 order 里原本没有的票）
  const cur = displayTargets.value.map(t => String(t.code))
  const i = cur.indexOf(from)
  const j = cur.indexOf(to)
  if (i < 0 || j < 0) return
  // ★★ 2026-12-01：**被拖的卡跟随目标卡的状态**（拖到展开区就展开，拖到收起区就收起）。
  //   不做"交换状态"——交换会让一侧莫名其妙被收起。跟随目标更符合直觉：
  //   "我想把它放到那个位置" ⇒ 那个位置是什么状态，它就变成什么状态。
  //   ⚠️ 不做这步的话，排序规则（收起置后）会把它直接挪回原处，用户以为"拖了没用"。
  const _cf = !!collapsed.value[from]
  const _ct = !!collapsed.value[to]
  if (_cf !== _ct) {
    collapsed.value[from] = _ct
    saveCollapsed()
  }
  cur.splice(i, 1)
  cur.splice(j, 0, from)        // 插到目标位置上（目标顺延一位）
  saveOrder(cur)
}

function onDragEndCleanup() {
  dragCode.value = ''
  dragOverCode.value = ''
  _dragFromHandle = false
  _dragArmedCode = ''
}

function resetOrder() {
  saveOrder([])                 // 清空 ⇒ displayTargets 回落后端原序
}

// ★ 2026-11-29：LLM 盘面解析（按需点击，一次一只；观察器输出非投资建议）
const reviews = ref({})          // {code: {text, at}}
const reviewing = ref({})        // {code: true}
async function review(code) {
  if (reviewing.value[code]) return
  reviewing.value = { ...reviewing.value, [code]: true }
  try {
    const { data: d } = await watchRadarLlmReview(code)
    if (d && d.ok) {
      // 折叠空行（LLM 偶尔输出段间空行，占卡片空间）
      const text = String(d.text || '').replace(/\n{2,}/g, '\n').trim()
      reviews.value = { ...reviews.value, [code]: { text, at: new Date().toTimeString().slice(0, 5) } }
    } else {
      err.value = d?.error || '解析失败'
    }
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '解析失败'
  } finally {
    reviewing.value = { ...reviewing.value, [code]: false }
  }
}

// ★ 2026-11-29：情报行（消息面+主力行为）—— 一次批量拉，纯读；新闻模块内 300s/只 缓存，
//   主力走日批表 30min 进程缓存，重复刷新代价极小。失败逐块降级不阻塞盯盘主体。
const extras = ref({})
const extrasError = ref(false)   // 情报行整块拉取失败（连接池打满/网络）→ 卡上显式提示，不再静默消失
async function loadExtras() {
  // ★★ 2026-12-26：只拉「当前 tab + 我的盯盘」的代码 —— 首 tab「建仓盯盘」能拿到
  //   情报行/做T预案/已发生买卖点位（extras.trade_points），又不至于一次把 5 个 tab
  //   全部并集冷拉几十只东财新闻（1~2s/只）拖慢首屏；切 tab 时补拉（见 watch(viewTab)）。
  //   extras 是 merge 而非替换，补拉只增不丢。
  const cs = [...new Set([
    ...monitorCodes(),
    ...(status.value.targets || []).map(t => t.code),
  ])]
  if (!cs.length) return
  try {
    const { data: d } = await getWatchRadarExtras(cs)
    if (!d || !d.ok) throw new Error(d?.error || 'extras 返回异常')
    // merge：保留已加载的其它 tab 情报，避免切 tab 补拉把先前的清空
    extras.value = { ...extras.value, ...(d.extras || {}) }
    extrasError.value = false
  } catch (e) {
    console.warn('[watch-radar] extras load failed:', e?.message || e)
    // Supabase 连接池偶发打满（EMAXCONNSESSION）会让主力/预案整块缺失 —— 2.5s 后自动重试一次
    if (!extrasError.value) {
      extrasError.value = true
      setTimeout(() => { extrasError.value = false; loadExtras() }, 2500)
    }
  }
}
function extraOf(code) { return extras.value[String(code)] || null }

// ★★ 2026-11-29：盘面速览 aside —— 数据源与工作台同款三接口（零新增后端）：
//   /market/overview（涨跌/涨停跌停/成交额/大小盘风格·背离）+ /market/emotion（情绪/
//   昨日涨停效应/连板/跃迁）+ /market/amount-realtime（实时成交额环比）。
//   收盘快照态显式标注（休市日数据不是实时的）。
// 收起状态记 localStorage（fixed 覆盖卡片左缘，收起是必要的逃生口）
const briefCollapsed = ref((() => {
  try { return localStorage.getItem('radar_brief_collapsed') === '1' } catch { return false }
})())
function toggleBrief() {
  briefCollapsed.value = !briefCollapsed.value
  try { localStorage.setItem('radar_brief_collapsed', briefCollapsed.value ? '1' : '0') } catch { /* 存不了就算了 */ }
}
const overview = ref({ stats: {}, style: null })
const emotion = ref(null)
const amountRt = ref(null)
async function loadBrief() {
  // ★★ 2026-11-29 修 bug（用户："盘面速览数据是空的，顶部指数也缺失"）：
  //   原实现 `then(await fn())` 把 **axios response 整个** 赋给了 overview，
  //   真实数据在 `response.data` 里 ⇒ `overview.stats` / `overview.indices` 全 undefined。
  //   与工作台同款写法对齐：**先解构 `{ data }` 再交给 setter**。
  const safe = async (fn, then) => {
    try {
      const r = await fn()
      then(r && r.data !== undefined ? r.data : r)
    } catch (e) { console.warn('[watch-radar] brief load failed:', e?.message || e) }
  }
  safe(getMarketOverview, d => { overview.value = d || {} })
  safe(getMarketEmotion, d => { emotion.value = d || null })
  safe(getAmountRealtime, d => { amountRt.value = d?.available ? d : null })
}
const ovStyle = computed(() => overview.value?.style || null)
const ovGrp = k => (ovStyle.value?.groups || []).find(g => g.key === k) || null
const ovBig = computed(() => ovGrp('big'))
const ovMid = computed(() => ovGrp('mid'))
const ovSmall = computed(() => ovGrp('small'))
// 配色语义与工作台一致：权重护盘=琥珀（陷阱型红盘）、小盘活跃=红、均衡=灰
const briefStyleCls = computed(() => (ovStyle.value?.verdict === 'small_active' ? 'text-red-400'
  : ovStyle.value?.verdict === 'weight_support' ? 'text-amber-300' : 'text-gray-300'))
const briefEmotionCls = computed(() => (emotion.value?.verdict === '亢奋' ? 'text-red-400'
  : emotion.value?.verdict === '冰点' ? 'text-emerald-400' : 'text-amber-300'))
const briefStyleTitle = computed(() => {
  const s = ovStyle.value
  if (!s?.available) return ''
  const gs = (s.groups || []).map(g =>
    `${g.label} ${g.n}只 等权${signNum(g.avg)}%（上涨占比 ${g.up_ratio}%）`).join('\n')
  return `白线（流通市值加权） ${signNum(s.weighted)}%\n`
    + `黄线（等权） ${signNum(s.equal)}%\n`
    + `背离（加权−等权） ${signNum(s.spread)}%（正=权重强于个股）\n`
    + `真实上证指数 ${signNum(s.index_pct)}%（对照）\n\n${gs}\n\n`
    + `数据 ${(s.from_snapshot && s.data_date) ? `${s.data_date} 收盘` : (s.as_of || '—')}`
    + `${s.from_snapshot ? '（收盘快照，非实时）' : ''}\n${s.note || ''}`
})
const amountText = computed(() => {
  if (amountRt.value?.available) return fmtCapYi(amountRt.value.cum_yi)
  const ta = overview.value?.stats?.total_amount
  return ta ? fmtCapYi(ta / 1e8) : '—'
})
function mmdd(s) { return String(s || '').slice(5, 10) }
function prevLimitLabel() {
  const a = emotion.value?.prev_limit_date
  const b = emotion.value?.price_date
  const n = new Date()
  const tz = `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}-${String(n.getDate()).padStart(2, '0')}`
  if (String(b || '') !== tz) return mmdd(a)          // 数据不是今天 ⇒ 相对词一律不用
  const ta = Date.parse(String(a || '').slice(0, 10))
  const tb = Date.parse(String(b || '').slice(0, 10))
  const adjacent = Number.isFinite(ta) && Number.isFinite(tb)
    && Math.round((tb - ta) / 86400000) === 1
  return adjacent ? '昨日' : mmdd(a)
}

// ★★ 2026-11-29：顶栏组件数据 —— 宏观面板一次拿齐 globals/overnight/direction/sentiment/futures_basis，
//   情绪温度 + 市况各一端点（与工作台 loadGlobals/loadTemperature/loadRegime 同口径）。
//   日期/系统状态列不适用本页 ⇒ show-date=false 隐藏；事件信号（useScenarioEvents DI 链复杂）不接 ⇒ 隐藏。
const tbSelectedDate = ref('')
const tbGlobals = ref({})
const tbMacroOvernight = ref(null)
const tbMacro = ref(null)
const tbTemperature = ref(null)
const tbRegimeLabel = ref('—')
async function loadTopBar(withCN = true) {
  const safe = async (fn, then) => {
    try { then(await fn()) } catch (e) { console.warn('[watch-radar] topbar load failed:', e?.message || e) }
  }
  safe(getMacroSnapshot, ({ data }) => {
    tbGlobals.value = (data && data.panel) || {}
    tbMacroOvernight.value = (data && data.overnight) || null
    // 摘要形态（与工作台 loadGlobals 的兜底分支同构）：方向 + 多空标签，供顶栏宏观 chip / MacroEnvCard
    tbMacro.value = {
      direction: (data && data.direction) || null,
      tags_bull: (data && data.tags_bull) || [],
      tags_bear: (data && data.tags_bear) || [],
      generated_at: (data && (data.data_time || data.generated_at)) || null,
      locked: false,
    }
  })
  // ★★ 2026-11-30：宏观（外盘四件套）**24 小时都在变**（美股 21:30-04:00 正在走）
  //   ⇒ 非交易时段也照刷；A 股变量（温度/市况）夜间不变，跳过省流量
  //   （与工作台 120s 组 `loadGlobals(); if (!isLivePhase()) return` 同一条纪律）。
  if (!withCN) return
  safe(getMarketTemperature, ({ data }) => { tbTemperature.value = data || null })
  safe(getMarketRegime, ({ data }) => {
    // 响应体是 {data: {regime}} 双层包装（工作台 loadRegime 同款兼容）
    const r = (data && data.data) || data || {}
    tbRegimeLabel.value = ({ offensive: '进攻', neutral: '震荡', neutral_bearish: '震荡偏空（阴跌）', defensive: '防御' })[r.regime] || (r.regime || '—')
  })
}

// ★★ 2026-11-29：做T 执行状态 + 底仓（/t-trade/summary 一请求拿齐 open/closed/holdings）——
//   每卡：🔄 T 仓位 chip（未平浮盈随扫描现价实时重算）+ 💰 持仓 chip（股数/成本/浮盈）。
//   浮盈口径：正T=(现价−开仓)×股数、反T=(开仓−现价)×股数；已平笔的 pnl 为后端净利（含费用）。
//   刷新节奏：页面加载 + 每轮扫描（盘中 60s，与 t_trade_loop 的开平仓节奏对齐）。
const tSummary = ref(null)
// ★ 2026-12-06（M3）：自选股导入状态
const importing = ref(false)
/** 从自选股导入前 N 只到盯盘（逐个 add 并容忍已存在；上限由后端判定） */
async function importFromWatchlist() {
  importing.value = true
  try {
    const { data } = await getUserWatchlist()
    const list = (data && (data.data || data)) || []
    const codes = list.slice(0, 5)
    if (!codes.length) { alert('自选股是空的，先去「自选股」添加'); return }
    let ok = 0
    for (const w of codes) {
      try {
        await addWatchTarget(String(w.code), w.name || '')
        ok++
      } catch { /* 已存在/超上限：跳过，不中断整批 */ }
    }
    await reload()   // 本页加载函数名是 reload（不是 loadStatus）
    alert(ok ? `已导入 ${ok} 只到盯盘`
             : `没有新增（可能已在盯盘，或已达上限 ${status.value.max_codes || 30} 只）`)
  } catch (e) {
    alert('导入失败：' + (e?.message || '未知错误'))
  } finally {
    importing.value = false
  }
}

// ★ 2026-12-05（P1）：共享缓存（同标签去重 + 跨标签 localStorage）
const { refresh: refreshTTradeSummary } = useTTradeSummary()
async function loadTSummary() {
  // composable 内部已 try/catch，失败保留旧值并 return null
  const d = await refreshTTradeSummary()
  if (d) tSummary.value = d
}
const tOpenByCode = computed(() => {
  const m = {}
  for (const t of (tSummary.value?.open || [])) {
    const c = String(t.code || '').slice(-6)
    ;(m[c] = m[c] || []).push(t)
  }
  return m
})
const tClosedByCode = computed(() => {
  const m = {}
  for (const t of (tSummary.value?.closed || [])) {
    const c = String(t.code || '').slice(-6)
    ;(m[c] = m[c] || []).push(t)
  }
  return m
})
function holdingsOf(code) {
  return (tSummary.value?.holdings || {})[String(code).slice(-6)] || null
}
function tFloatOne(t, price) {
  const op = Number(t?.open_price), sh = Number(t?.shares) || 0, p = Number(price)
  if (!Number.isFinite(op) || !Number.isFinite(p) || p <= 0 || sh <= 0) return null
  const pnl = t?.direction === 'short_t' ? (op - p) * sh : (p - op) * sh
  return pnl / (op * sh) * 100
}
function tFloatPct(code) {
  const ts = tOpenByCode.value[String(code).slice(-6)] || []
  const price = snapOf(code)?.price
  let pnl = 0, base = 0
  for (const t of ts) {
    const op = Number(t.open_price), sh = Number(t.shares) || 0, p = Number(price)
    if (!Number.isFinite(op) || sh <= 0 || !Number.isFinite(p) || p <= 0) continue
    pnl += t.direction === 'short_t' ? (op - p) * sh : (p - op) * sh
    base += op * sh
  }
  return base > 0 ? pnl / base * 100 : null
}
function tFloatCls(code) {
  const v = tFloatPct(code)
  if (v == null) return 'bg-white/5 text-muted border-border'
  return v >= 0 ? 'bg-rise/15 text-rise border-rise/40' : 'bg-fall/15 text-fall border-fall/40'
}
function tDirLabel(code) {
  const ts = tOpenByCode.value[String(code).slice(-6)] || []
  if (!ts.length) return ''
  const dirs = new Set(ts.map(t => t.direction))
  if (dirs.size > 1) return `T×${ts.length}`
  return ts[0].direction === 'long_t' ? '正T' : '反T'
}
function tClosedPnl(code) {
  const cs = tClosedByCode.value[String(code).slice(-6)] || []
  return cs.length ? cs.reduce((a, t) => a + (Number(t.pnl) || 0), 0) : null
}
function tOpenTitle(code) {
  const ts = tOpenByCode.value[String(code).slice(-6)] || []
  const price = snapOf(code)?.price
  const lines = ts.map(t => {
    const fl = tFloatOne(t, price)
    return `${t.direction === 'long_t' ? '正T' : '反T'} ${t.shares}股 @ ${Number(t.open_price)?.toFixed?.(2) ?? t.open_price} → 浮盈 ${fl != null ? fl.toFixed(2) + '%' : '—'}`
  })
  const cs = tClosedByCode.value[String(code).slice(-6)] || []
  if (cs.length) lines.push(`今日已平 ${cs.length} 笔 · 净利 ${fmtSigned(tClosedPnl(code))} 元`)
  return lines.join('\n') || '无'
}
function holdPct(code) {
  const h = holdingsOf(code)
  const price = Number(snapOf(code)?.price)
  const cost = Number(h?.cost)
  if (!Number.isFinite(price) || price <= 0 || !Number.isFinite(cost) || cost <= 0) return null
  return (price / cost - 1) * 100
}
function holdPctCls(code) {
  const v = holdPct(code)
  if (v == null) return 'text-gray-200'
  return v >= 0 ? 'text-rise' : 'text-fall'
}
// 主力行为字段统一入口：extras 正常但该股无日批数据时返回 {}（chip 显示 —，不静默消失）
function mfOf(code) { return extraOf(code)?.mainforce || {} }

// ★ 2026-11-29：主力行为语义高亮（A股口径：红=流入/涨/好，绿=流出/跌/差）
function mfChipCls(code) {
  const mf = mfOf(code)
  const s = String(mf.signal_cn || ''), ph = String(mf.phase_cn || ''), fc = String(mf.flow_consec_cn || '')
  if (s.includes('吸筹') || ph.includes('吸筹') || ph.includes('拉升') || fc.includes('净流入')) {
    return 'bg-rise/15 text-rise border border-rise/40'
  }
  if (s.includes('出货') || ph.includes('出货') || ph.includes('下跌')) {
    return 'bg-fall/15 text-fall border border-fall/40'
  }
  return 'bg-accent/10 text-accent border border-accent/30'
}
function mfPhaseCls(code) {
  const ph = String(mfOf(code).phase_cn || '')
  if (ph.includes('吸筹') || ph.includes('拉升')) return 'text-rise'
  if (ph.includes('出货') || ph.includes('下跌')) return 'text-fall'
  return 'text-gray-100'
}
function mfAmtCls(code) {
  const v = Math.abs(Number(mfOf(code).flow5_amt) || 0)
  if (v > 20) return 'text-amber-300'      // 极端流入·陷阱区（ScoreRank 同口径）
  if (v > 5) return 'text-accent'          // 过峰值区
  return 'text-gray-100'
}

// ★★ 2026-12-02（用户："加一条涨停日不判突破"）：
//   前端要和后端同口径 —— 涨停时不能说"已突破"。
//   原因：阻力=昨收，涨停价=昨收×1.1，「突破昨收」是恒等式，不是信息。
//   ⚠️ 容差 0.5%：涨停价有分位舍入，差一分钱不算没涨停（与后端 `scan_once` 一致）。
function isLimitUp(code) {
  const s = snapOf(code)
  if (!s) return false
  const lu = Number(s.limit_up), p = Number(s.price)
  return lu > 0 && p > 0 && p >= lu * 0.995
}
function isLimitDown(code) {
  const s = snapOf(code)
  if (!s) return false
  const ld = Number(s.limit_down), p = Number(s.price)
  return ld > 0 && p > 0 && p <= ld * 1.005
}

// ★ 2026-12-13：盘口点位贴标签/卖盘倒序/量能条宽已随面板抽到 WatchChartPane.vue，此处不再重复。

// ★ 2026-11-29：距关键位空间（现价 → 阻力/支撑 的涨跌幅）
function distPct(level, price) {
  const l = Number(level), p = Number(price)
  if (!Number.isFinite(l) || !Number.isFinite(p) || p <= 0) return null
  return (l / p - 1) * 100
}

function fmtP(v) {
  const n = Number(v)
  return Number.isFinite(n) ? n.toFixed(2) : '—'
}
function fmtVol(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  const a = Math.abs(n)
  if (a >= 1e8) return (n / 1e8).toFixed(2) + '亿'
  if (a >= 1e4) return (n / 1e4).toFixed(0) + '万'
  return n.toFixed(0)
}
function fmtPct(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  return (n >= 0 ? '+' : '') + n.toFixed(2) + '%'
}

function snapOf(code) { return snaps.value[code] || null }

// ★★ 2026-12-02（用户："个股盯盘更希望看到仓位管理指导"）：
//   仓位指导来自 `status.position`（服务端 `coach.position_sizing`，5 分钟缓存）。
//   ⚠️ 冷启动 4~6s 才有值 ⇒ 首次打开可能短暂为空，此时整行不渲染（不显示假的 0%）。
function posOf(code) {
  const p = status.value.position
  return (p && p.items) ? (p.items[String(code)] || null) : null
}

function chgOf(code) {
  const s = snapOf(code)
  if (!s || !s.prev_close) return null
  return (s.price / s.prev_close - 1) * 100
}

// 本次扫描得到的信号（push=false 不落库，只在本页展示）
const liveSignals = ref([])

function sigOf(code) {
  const saved = (status.value.signals || []).filter(s => s.code === code)
  // 已落库的优先；本次新扫出的补在后面（按 kind 去重，避免同一信号重复两行）
  const extra = liveSignals.value.filter(
    s => s.code === code && !saved.some(x => x.kind === s.kind))
  return [...saved, ...extra]
}
function hitKinds(code) {
  return [...new Set(sigOf(code).map(s => s.kind))]
}

async function reload(quiet = false) {
  // quiet（定时器用）：不触发 loading 态 —— 否则每 60s 按钮闪一次"加载中…"
  if (!quiet) loading.value = true
  err.value = ''
  try {
    const { data: d } = await getWatchRadar()
    status.value = (d && d.ok) ? d : {}
  } catch (e) {
    if (!quiet) err.value = e?.response?.data?.detail || e.message || '加载失败'
  } finally {
    if (!quiet) loading.value = false
  }
}

async function scan(silent = false) {
  // ★ 2026-12-24：只扫当前选中 tab 的标的（monitorCodes 按 viewTab 收敛）
  if (!monitorCodes().length) {
    if (!silent) scanMsg.value = '当前 tab 无盯盘标的，先添加标的或同步候选'
    return
  }
  scanning.value = true
  try {
    const { data: d } = await scanWatchRadar(false)   // false = 不推企微（页面查看）
    if (d && d.ok) {
      // ★ 2026-11-29：merge 而非替换 —— snapshots 只带 base+五档，而 3 秒轮询
      //   (`pollQuotes`) 补的 chg_pct/volume_ratio/turnover_rate/qt_ts 不能被抹掉。
      const m = { ...snaps.value }
      for (const s of (d.snapshots || [])) m[s.code] = { ...(m[s.code] || {}), ...s }
      snaps.value = m
      // 本次信号（后端 push=false 时不落库，这里本地留一份用于展示）
      liveSignals.value = (d.signals || []).map(s => ({
        ...s, pushed_at: s.first_time || new Date().toISOString().slice(0, 19).replace('T', ' '),
      }))
      if (!silent) {
        scanMsg.value = d.n_signal
          ? `本次命中 ${d.n_signal} 个信号（已落库去重，盘中自动推企微）`
          : `扫描完成：${d.n} 只，暂无新信号`
      }
      await reload()
      loadExtras()   // 手动扫描后顺带刷新情报行（服务端有缓存，代价极小）
      // ★★ 2026-11-30：补上注释承诺过的"每轮扫描刷新 T 状态"——
      //   原实现只在 onMounted 调一次 ⇒ T 仓位 chip / 浮盈停在进页面那一刻，
      //   而 `t_trade_loop` 盘中会开平仓（用户看到的浮盈与实际不符）。
      loadTSummary()
    } else {
      err.value = (d && d.error) || '扫描失败'
    }
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '扫描失败'
  } finally {
    scanning.value = false
  }
}

async function add(codeArg = '', nameArg = '') {
  const code = String(codeArg || '').trim()
  if (!/^\d{6}$/.test(code)) { err.value = '请输入 6 位数字代码'; return }
  adding.value = true
  err.value = ''
  try {
    await addWatchTarget(code, String(nameArg || '').trim())
    await reload()
    // ★ 2026-12-22：添加后不自动启动盯盘，只有已在盯盘态才刷新
    if (monitorActive.value) await scan(true)
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '添加失败'
  } finally {
    adding.value = false
  }
}

// ★ 2026-11-29：搜索（300ms 防抖；结果带代码+名称，点选即添加）
function onSearchInput() {
  clearTimeout(searchTimer)
  const q = searchQ.value.trim()
  if (!q) { searchResults.value = []; searchOpen.value = false; return }
  searchTimer = setTimeout(async () => {
    searching.value = true
    try {
      const { data } = await searchStock(q)
      searchResults.value = (data || []).slice(0, 8)
      searchOpen.value = searchResults.value.length > 0
    } catch {
      searchResults.value = []
      searchOpen.value = false
    } finally {
      searching.value = false
    }
  }, 300)
}
async function pickResult(r) {
  searchOpen.value = false
  searchQ.value = ''
  searchResults.value = []
  await add(r.code, r.name)
}

async function remove(code) {
  if (!confirm(`移除 ${code}？`)) return
  try {
    await removeWatchTarget(code)
    delete snaps.value[code]
    await reload()
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '移除失败'
  }
}

function inTrading() {
  const n = new Date()
  const w = n.getDay()
  if (w === 0 || w === 6) return false
  const t = n.getHours() * 100 + n.getMinutes()
  return (t >= 915 && t <= 1130) || (t >= 1300 && t <= 1505)
}

// ★★ 2026-11-30（用户："盘面速览和导航栏要改为自动实时刷新"）：
//   盘面速览的刷新窗口比 `inTrading` **宽**（09:00–15:30）——
//   盘前 09:15 集合竞价起指数/涨跌家数就在动，收盘后到 15:30 还有定稿过程，
//   这段时间页面上的"涨跌/成交额"一样需要跟着变。
function inMarketWindow() {
  const n = new Date()
  const w = n.getDay()
  if (w === 0 || w === 6) return false
  const t = n.getHours() * 100 + n.getMinutes()
  return t >= 900 && t <= 1530
}

// ★★ 2026-12-22（用户："个股盯盘不自动加载盯盘，手动加载"）：
//   点「▶ 开始盯盘」才启动：一次即时扫描 + 3 秒报价轮询 + 60 秒扫描 + 分时挂载。
//   只启动一次（repeat 点击等同手动刷新），不自动在 onMounted 里调用。
async function startMonitor() {
  if (!monitorCodes().length) {
    scanMsg.value = '当前 tab 无盯盘标的（建仓个股/手动清单/候选池均为空），先建仓或添加标的'
    return
  }
  monitorActive.value = true
  await scan()
  pollQuotes()
  // 60s 扫描定时器已在 onMounted 建立（盘中按 monitorActive 判 scan）；这里补启 3 秒报价轮询
  if (!quoteTimer) {
    quoteTimer = setInterval(() => { if (inTrading()) pollQuotes() }, 3000)
  }
}

// ★★ 2026-12-24：切 tab ⇒ 盯盘目标跟随当前选中 tab（停掉旧 tab 的分时/报价、启动新 tab）。
//   各 tab 分时面板由 v-if="viewTab === 'xxx'" 控制，切走即卸载 MinuteChart（停分时请求）；
//   monitorCodes() 只取当前 tab ⇒ 3 秒报价与 60 秒扫描只服务当前 tab。
//   若已开启盯盘，切进来立刻给新 tab 补一次即时扫描 + 报价（不等 3 秒/60 秒）。
watch(viewTab, async (tab) => {
  // ★★ 2026-12-26：切 tab 先补拉该 tab 的情报/已成交点位（未开始盯盘也要，卡片头/情报行用）
  loadExtras()
  if (!monitorActive.value) return
  if (monitorCodes().length) {
    await scan(true)
    pollQuotes()
  }
})

onMounted(async () => {
  await reload()
  loadExtras()   // 情报行（消息面/主力行为/做T预案）：并行拉
  loadBrief()    // 盘面速览 aside（工作台同款三接口）：并行拉
  loadTopBar()   // 顶栏组件（宏观面板/情绪温度/市况）：并行拉
  loadTSummary() // 做T 执行状态 + 底仓（T 仓位 chip / 持仓行）：并行拉
  // ★ 2026-12-22：不自动启动盯盘（scan / 3 秒报价 / 60 秒扫描 / 分时挂载），
  //   由用户点「▶ 开始盯盘」显式触发。清单/宏观/情报照常加载，页面不空。
  //   非盘中每 60 秒仅静默刷新清单（在别处增删标的能同步，不算"加载盯盘"）。
  timer = setInterval(() => {
    if (monitorActive.value && inTrading()) scan(true)
    else reload(true)
  }, 60000)

  // ★★ 2026-11-30（用户："盘面速览和导航栏要改为自动实时刷新，导航栏比工作台慢"）：
  //   【病灶】`loadBrief()` / `loadTopBar()` 原先**只在 onMounted 调一次** ⇒
  //     盘面速览和顶栏永远停在"进入页面那一刻"；而工作台顶栏是 120s 轮询（`POLL_SEC`）
  //     ⇒ 只要工作台刷新过一次，盯盘页就落后 —— 这正是用户看到的"导航栏更新更慢"。
  //   【节奏】盘面速览 **60s**（比工作台 120s 更快，满足"实时"；接口本身有服务端缓存，
  //     60s 一次只读内存，不吃外部流量）；顶栏 **120s**（与工作台 POLL_SEC 对齐）。
  //     宏观项 24h 都在变（美股时段）⇒ 非交易窗口也刷；A 股项只在 09:00–15:30 刷。
  briefTimer = setInterval(() => {
    if (inMarketWindow()) loadBrief()
  }, 60000)
  topBarTimer = setInterval(() => {
    loadTopBar(inMarketWindow())
  }, 120000)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
  if (quoteTimer) clearInterval(quoteTimer)
  if (briefTimer) clearInterval(briefTimer)
  if (topBarTimer) clearInterval(topBarTimer)
  clearTimeout(searchTimer)
})
</script>
