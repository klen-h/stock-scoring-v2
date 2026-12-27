<!--
================================================================================
【文件作用】做T 交易台（大页面，2026-11-15）
================================================================================
用户（2026-11-15）："做T 看板本身也需要开一个路由大页面。"

【与工作台右栏摘要卡的分工】
  · 右栏「做T 看板」= **摘要**（可行数 + 今日盈亏 + 前 3 只），一眼看完，不占版面；
  · 本页 `/t-trade`    = **操作台**（全市场清单 + 池子增删 + 成交明细 + 单只诊断）。

【数据来源】全部读库，零额外外部请求：
  盘后 `t_trade_scan_loop` 扫全市场 → `t_plans`（只存 feasible）
  盘中 `t_trade_loop` 读预案 + 实时价 → 触发推送 + 写 `t_trades`
  ⚠️ `plan_date` 是**上一交易日收盘**算的，页面必须显示，不能假装是盘中算的。

【池子 vs 自选】
  `t_watchlist`（本页管理）才是做T 的关注范围；
  `user_watchlist`（自选）**不参与** —— 自选是"想盯的票"，池是"能做T 的票"。
================================================================================
-->
<template>
  <div class="p-4 space-y-3 max-w-[1500px] mx-auto">
    <!-- ── 头部 ── -->
    <div class="flex items-start justify-between gap-3 flex-wrap">
      <div>
        <h1 class="text-lg font-semibold">做T 交易台</h1>
        <div class="text-xs text-muted mt-0.5">
          <span v-if="planDate">{{ planDate }} 预案</span>
          <span v-else>—</span>
          <span class="ml-2 opacity-70">（预案由上一交易日收盘计算；盘中只读不比价）</span>
        </div>
      </div>
      <div class="flex items-center gap-2">
        <button type="button" class="px-2.5 py-1 rounded text-xs border border-border
                                     text-muted hover:text-accent hover:border-accent/40
                                     transition-colors"
                :disabled="busy" @click="loadAll">
          {{ busy ? '刷新中…' : '刷新' }}
        </button>
        <button type="button" class="px-2.5 py-1 rounded text-xs border border-border
                                     text-muted hover:text-accent hover:border-accent/40
                                     transition-colors"
                :disabled="scanning" @click="rescan">
          {{ scanning ? '扫描中…' : '补跑扫描' }}
        </button>
        <!-- ★★ 2026-11-19（用户："池子系统通过挑选自动加入池"）：
             平时盘后扫描会自动跑；这里用于立即重选（不改手动加的票）。 -->
        <button type="button" class="px-2.5 py-1 rounded text-xs border border-border
                                     text-violet-300 hover:border-violet-400/40
                                     transition-colors"
                :disabled="autoPicking"
                title="按当日可行预案的「空间/ATR」自动挑前 N 只进池；只替换自动挑的行"
                @click="autoPick">
          {{ autoPicking ? '挑选中…' : '自动选池' }}
        </button>
        <!-- ★ 2026-11-15（用户："交易信息会通知到我吗？"）：
             做T 走 `notify("coach")`，但历史上从没触发过该分类
             ⇒ 加个自检按钮，别等真信号来了才发现没收到。 -->
        <button type="button" class="px-2.5 py-1 rounded text-xs border border-border
                                     text-muted hover:text-accent hover:border-accent/40
                                     transition-colors"
                :disabled="pushTesting" @click="testPush">
          {{ pushTesting ? '发送中…' : '测试推送' }}
        </button>
      </div>
    </div>

    <div v-if="err" class="text-xs text-rose-300 bg-rose-500/10 border border-rose-500/30
                            rounded-lg px-3 py-2">{{ err }}</div>
    <!-- 成功提示（测试推送等）；与 err 分开，否则"已发送"会用红色显示 -->
    <div v-if="notice" class="text-xs text-emerald-300 bg-emerald-500/10
                              border border-emerald-500/30 rounded-lg px-3 py-2">{{ notice }}</div>

    <!-- ── 概览 ── -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-[11px] text-muted">全市场可行</div>
        <div class="text-xl font-semibold mt-0.5">{{ marketTotal }}</div>
        <div class="text-[10px] text-muted">当前市况能做T 的标的数</div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <!-- ★ 2026-11-16：这里原叫"做T 池"，现在口径是**完整监控范围**（持仓 + 池） -->
        <div class="text-[11px] text-muted">监控范围</div>
        <div class="text-xl font-semibold mt-0.5">{{ poolList.length }}</div>
        <div class="text-[10px] text-muted">
          持仓 + 池 · 预案可行 <b class="text-accent">{{ poolPlans.length }}</b> 只
          <!-- ★ 可下单 ≠ 预案可行：无底仓一律不能做T，必须分开显示 -->
          <template v-if="canTradeCount !== poolPlans.length">
            · 可下单 <b class="text-emerald-300">{{ canTradeCount }}</b> 只
          </template>
        </div>
        <!-- ★ 2026-11-16：模拟底仓（自动建仓）—— 与真实持仓分开计数，
             否则"监控范围"会把模拟仓也算成你的持仓 -->
        <div v-if="(simInfo && simInfo.total) || (simInfo && simInfo.auto_build)"
             class="text-[10px] mt-0.5">
          <span v-if="simInfo.total" :class="POSITION_KIND.tsim.cls" :title="POSITION_KIND.tsim.desc">
        {{ POSITION_KIND.tsim.mark }} {{ POSITION_KIND.tsim.short }} {{ simInfo.total }}</span>
          <span v-if="simInfo.auto_build" class="text-muted"
                title="建仓点命中后自动建模拟底仓（不真实下单），随即自动做T">· 自动建仓 开</span>
          <span v-else class="text-muted" title="T_AUTO_BUILD=0">· 自动建仓 关</span>
        </div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-[11px] text-muted">今日成交</div>
        <div class="text-xl font-semibold mt-0.5">{{ stats.trades || 0 }}</div>
        <div class="text-[10px] text-muted">已开 {{ stats.open || 0 }} · 已平 {{ stats.closed || 0 }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-[11px] text-muted cursor-help"
             title="已扣佣金（每笔最低 5 元）+ 印花税 + 过户费">今日盈亏（模拟·净）</div>
        <div class="text-xl font-semibold mt-0.5 font-mono"
             :class="Number(stats.pnl) >= 0 ? 'text-rose-300' : 'text-emerald-300'">
          {{ Number(stats.pnl) > 0 ? '+' : '' }}{{ stats.pnl || 0 }}
        </div>
        <div class="text-[10px] text-muted">
          <span v-if="stats.win_rate_pct != null">胜率 {{ stats.win_rate_pct }}%</span>
          <span v-else>—</span>
        </div>
      </div>
    </div>

    <!-- ★ 2026-12-26（用户："收费规则也显示在页面"）：费用口径（后端 t_trade.fee_rule 单一事实源） -->
    <div class="text-[11px] text-muted leading-relaxed">
      费用规则：{{ feeRule.text || '—' }}
      <span v-if="feeRule.example_5000 != null" class="opacity-80">
        （例：5000 元一买一卖费用约 {{ Number(feeRule.example_5000).toFixed(2) }} 元）
      </span>
    </div>

    <!-- ── Tab ── -->
    <div class="flex items-center gap-1 border-b border-border pb-1">
      <button v-for="t in tabs" :key="t.key" type="button"
              class="px-3 py-1 rounded text-xs transition-colors"
              :class="tab === t.key ? 'bg-accent/20 text-accent' : 'text-muted hover:text-gray-200'"
              @click="tab = t.key">
        {{ t.label }}
        <span v-if="t.key === 'pool' && poolList.length" class="opacity-60">({{ poolList.length }})</span>
        <span v-if="t.key === 'market'" class="opacity-60">({{ marketTotal }})</span>
      </button>
    </div>

    <!-- ── ① 我的池子 ── -->
    <div v-show="tab === 'pool'" class="space-y-2">
      <!-- ★★★ 2026-12-05（用户："我的池子增加状态筛选功能——持仓状态、做T状态、盈亏状态"）：
           三个维度**正交**（可叠加），全部在前端 computed 里过滤，**零后端请求**。
           - 持仓状态：真实持仓 / 模拟底仓 / 仅观察池（source 字段）
           - 做T状态：今日可做 / 仓位不足 / 无底仓 / 不可行（feasible + buy_ok + shares）
           - 盈亏状态：盈利 / 亏损 / 持平 / 无成本（cost 与实时价算，仅持仓有意义） -->
      <div class="flex items-center gap-2 text-xs text-muted flex-wrap">
        <input v-model.trim="poolKw" type="text" placeholder="按代码/名称筛选"
               class="px-2 py-1 rounded bg-transparent border border-border text-xs
                      text-gray-200 placeholder:text-muted focus:border-accent/50 outline-none w-40" />
        <select v-model="poolHold" title="按持仓状态筛选"
          class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
          <option value="all">全部持仓状态</option>
          <option value="real">真实持仓</option>
          <option value="sim">模拟底仓</option>
          <option value="both">持仓+池</option>
          <option value="watch">仅观察池</option>
        </select>
        <select v-model="poolT" title="按做T状态筛选"
          class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
          <option value="all">全部做T状态</option>
          <option value="ready">今日可做</option>
          <option value="lack">仓位不足</option>
          <option value="nobase">无底仓</option>
          <option value="infeasible">不可行</option>
        </select>
        <select v-model="poolPnl" title="按盈亏状态筛选"
          class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
          <option value="all">全部盈亏</option>
          <option value="win">盈利</option>
          <option value="lose">亏损</option>
          <option value="flat">持平</option>
          <option value="nocost">无成本</option>
        </select>
        <button v-if="poolKw || poolHold !== 'all' || poolT !== 'all' || poolPnl !== 'all'"
          @click="poolKw = ''; poolHold = 'all'; poolT = 'all'; poolPnl = 'all'"
          class="px-2 py-1 rounded border border-border text-[11px] hover:text-gray-200">
          重置
        </button>
        <span>显示 {{ filteredPoolRows.length }} / {{ poolList.length }} 只</span>
      </div>
      <div class="bg-card border border-border rounded-lg overflow-hidden">
      <!-- ★ 2026-12-05 审查修复：拆分两种空态 ——
           ① 池子真空（`poolList` 为空）；② 有数据但筛选后为空。
           ⚠️ v-if / v-else-if 必须**紧邻**（注释放 div 内部），否则 Vue 编译报错。 -->
      <div v-if="!poolList.length" class="p-4 text-xs text-muted space-y-1.5">
        <!-- ★ 2026-11-15/16：空态必须说清"持仓不需要进池"，
             且 `poolList` 含持仓 ⇒ 只有"既无持仓又无池"才走到这里。 -->
        <div>既没有持仓、也没有手动加入的标的 —— 做T 目前**没有任何监控对象**。</div>
        <div>
          <b class="text-gray-300">有持仓就会自动出现在这里</b>，不需要手动加池
          （监控范围 = <b>持仓 + 池</b>）。
        </div>
        <div>
          池子放的是「还没建仓、先观察」的票 ——
          但<span class="text-amber-300">做T 必须有底仓</span>（A 股 T+1），
          无底仓的票只会显示「无底仓」，永远不会触发。
        </div>
      </div>
      <!-- ★ 2026-12-05：有数据但**筛选后为空** ⇒ 不能说"没有任何监控对象" -->
      <div v-else-if="!filteredPoolRows.length" class="p-4 text-xs text-muted">
        当前筛选条件下没有匹配的标的（共 {{ poolList.length }} 只在池中），试试重置筛选。
      </div>
      <table v-else class="w-full text-xs">
        <thead class="text-muted border-b border-border">
          <tr>
            <th class="text-left px-3 py-1.5">代码</th>
            <th class="text-left px-3 py-1.5">名称</th>
            <!-- ★ 2026-11-16（用户："池子不会自动加入吗？"）：
                 持仓**本来就在监控范围内**（`watch_codes = 持仓 + 池`），
                 只是原先表格不显示 ⇒ 池空时看起来像"什么都没盯"。 -->
            <th class="text-left px-3 py-1.5">来源</th>
            <th class="text-right px-3 py-1.5">现价</th>
            <th class="text-right px-3 py-1.5">涨跌</th>
            <th class="text-right px-3 py-1.5">量比</th>
            <th class="text-right px-3 py-1.5">换手</th>
            <!-- ★ 2026-12-06（H3）：口径标识 —— 本表是**做T预案位**（含 ATR 空间），
                 不能当趋势目标位用；与详情页「策略关键位」、持仓页「箱体上下沿」不同。 -->
            <th class="text-right px-3 py-1.5">
              支撑
              <span class="ml-0.5 px-1 py-0 rounded text-[9px] border align-middle"
                    :class="levelSourceCls('tplan')" :title="LEVEL_SOURCE.tplan.desc">{{ LEVEL_SOURCE.tplan.short }}</span>
            </th>
            <th class="text-right px-3 py-1.5">阻力</th>
            <th class="text-right px-3 py-1.5">空间</th>
            <th class="text-right px-3 py-1.5">×ATR</th>
            <th class="text-right px-3 py-1.5">仓位</th>
            <th class="text-left px-3 py-1.5">状态</th>
            <th class="text-right px-3 py-1.5">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in filteredPoolRows" :key="r.code" class="border-b border-border/50 hover:bg-white/5">
            <!-- ★ 代码 → 雪球；名称 → 个股详情页（用户 2026-11-15 明确要求） -->
            <td class="px-3 py-1.5">
              <a :href="xqUrl(r.code)" target="_blank" rel="noopener"
                 class="font-mono hover:text-accent hover:underline" title="在雪球查看">{{ r.code }}</a>
            </td>
            <td class="px-3 py-1.5">
              <router-link :to="'/stock/' + r.code" class="hover:text-accent hover:underline"
                           :title="`查看 ${r.name || r.code} 详情`">{{ r.name || '—' }}</router-link>
            </td>
            <!-- 来源：持仓自动监控 / 手动加池 / 两者都有 -->
            <td class="px-3 py-1.5">
              <span v-if="r.source === 'holding'" class="text-[10px] text-cyan-300"
                    title="持仓自动纳入监控，不需要加进池">持仓</span>
              <span v-else-if="r.source === 'both'" class="text-[10px] text-cyan-300"
                    title="既是持仓，也在观察池里">持仓+池</span>
              <!-- ★ 2026-11-16（用户："价格到位，系统自动处理"）：
                   建仓点命中后系统自动建的是**模拟底仓**（不真实下单）⇒
                   必须与真实持仓在视觉上分开，否则用户会以为已经买进了。 -->
              <span v-else-if="r.source === 'sim'" class="text-[10px]" :class="POSITION_KIND.tsim.cls"
                    :title="POSITION_KIND.tsim.desc">
                {{ POSITION_KIND.tsim.mark }} {{ POSITION_KIND.tsim.short }}</span>
              <!-- ★ 2026-11-19（用户："池子系统通过挑选自动加入池"）：
                   必须能看出"这只票是系统挑的还是我加的" ——
                   自动挑的每天盘后会被替换，手动加的永远不会被自动删掉。 -->
              <span v-else-if="r.pool_source === 'auto'" class="text-[10px] text-violet-300"
                    title="系统按当日「空间/ATR」自动挑选，盘后扫描时刷新">自动挑</span>
              <span v-else class="text-[10px] text-muted"
                    title="你手动加入的观察标的（自动选池不会删它）">手动</span>
            </td>
            <td class="px-3 py-1.5 text-right font-mono">{{ fmt(r.price) }}</td>
            <td class="px-3 py-1.5 text-right font-mono" :class="chgClass(r.change_pct)">{{ fmtChg(r.change_pct) }}</td>
            <td class="px-3 py-1.5 text-right font-mono">{{ fmtVol(r.vol_ratio) }}</td>
            <td class="px-3 py-1.5 text-right font-mono">{{ r.turnover_pct != null ? Number(r.turnover_pct).toFixed(2) + '%' : '—' }}</td>
            <td class="px-3 py-1.5 text-right font-mono" :title="r.support_type">{{ fmt(r.support) }}</td>
            <td class="px-3 py-1.5 text-right font-mono" :title="r.resistance_type">{{ fmt(r.resistance) }}</td>
            <td class="px-3 py-1.5 text-right font-mono">{{ r.space_pct != null ? Number(r.space_pct).toFixed(2) + '%' : '—' }}</td>
            <td class="px-3 py-1.5 text-right font-mono">{{ r.space_atr_mult != null ? Number(r.space_atr_mult).toFixed(2) : '—' }}</td>
            <td class="px-3 py-1.5 text-right font-mono">{{ r.ratio != null ? Math.round(Number(r.ratio) * 100) + '%' : '—' }}</td>
            <!-- ★ 2026-11-15（用户："要看下资金现状给不给买入"）：
                 三态必须分开 —— 混淆会让人误判处置方式：
                   今日可做 = 预案可行 **且** 底仓/资金够下单
                   仓位不足 = 预案可行但买不了（要么加仓要么换标的）
                   不可行   = 预案本身不行（等机会） -->
            <td class="px-3 py-1.5">
              <template v-if="r.feasible">
                <span v-if="r.buy_ok !== false" class="text-emerald-300">今日可做</span>
                <span v-else class="text-amber-300" :title="r.buy_reason">
                  {{ Number(r.base_shares) > 0 ? '仓位不足' : '无底仓' }}
                </span>
              </template>
              <span v-else class="text-muted" :title="r.reason">不可行</span>
            </td>
            <td class="px-3 py-1.5 text-right space-x-2 whitespace-nowrap">
              <!-- ★ 2026-11-15（用户："我的池子符合做T，可以加入某个支撑位买入底仓的功能吗？"）：
                   只对**可行 + 无底仓**的票显示 —— 有底仓的不需要建仓点；
                   不可行的票没有可信支撑位，不该让人照着买。
                   ⚠️ 这是**建仓**（新增敞口），不是做T（净仓位不变）。 -->
              <button v-if="r.feasible && !(Number(r.base_shares) > 0)"
                      type="button"
                      class="text-[11px] text-accent hover:underline"
                      :title="`用支撑 ${fmt(r.support)} 建底仓计划（止损 ${fmt((r.support || 0) - (r.atr || 0) * 0.5)}，目标 ${fmt(r.resistance)}）⚠️ 这是建仓不是做T`"
                      @click="makePlan(r.code)">设建仓点</button>
              <!-- ★ 模拟底仓：随时可清（真实买入后**必须清**，否则两层底仓并存） -->
              <button v-if="r.source === 'sim'" type="button"
                      class="text-[11px] text-amber-300 hover:underline"
                      title="清除模拟底仓。若你已真实买入，请先在持仓里录入，再清掉这里"
                      @click="clearSim(r.code)">清模拟仓</button>
              <!-- 仅持仓的行不在池里，"移除"无意义（它由持仓自动纳入） -->
              <button v-if="r.source !== 'holding'" type="button"
                      class="text-[11px] text-muted hover:text-rose-300"
                      :title="r.pool_source === 'auto'
                        ? '移除后本次不再显示；下次盘后自动选池若仍排在前 N 会重新加入'
                        : '移除你手动加的票（自动选池不会再加它）'"
                      @click="removeFromPool(r.code)">移除</button>
              <span v-else class="text-[11px] text-muted"
                    title="来自持仓，删掉持仓才会消失">自动</span>
            </td>
          </tr>
        </tbody>
      </table>
      </div>
    </div>

    <!-- ── ② 全市场可行 ── -->
    <div v-show="tab === 'market'" class="space-y-2">
      <!-- ★ 2026-12-05（用户："做T 交易台也做下筛选"）：4 个正交筛选 + 排序 -->
      <div class="flex items-center gap-2 text-xs text-muted flex-wrap">
        <input v-model.trim="kw" type="text" placeholder="按代码/名称筛选"
               class="px-2 py-1 rounded bg-transparent border border-border text-xs
                      text-gray-200 placeholder:text-muted focus:border-accent/50 outline-none w-44" />
        <select v-model="mkFilter"
          class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
          <option value="all">全部</option>
          <option value="pool">仅池内</option>
          <option value="notpool">仅池外</option>
          <!-- ★ 2026-12-05 审查修复：移除"仅无预案" —— 后端 `/plans` 默认
               only_feasible=True，marketPlans 全是可行预案，该选项永远返回空集。 -->
        </select>
        <select v-model="minSpace"
          class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
          <option value="0">空间不限</option>
          <option value="2">空间 ≥2%</option>
          <option value="3">空间 ≥3%</option>
          <option value="4">空间 ≥4%</option>
          <option value="5">空间 ≥5%</option>
        </select>
        <select v-model="mkSort"
          class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
          <option value="space_desc">空间降序</option>
          <option value="space_asc">空间升序</option>
          <option value="atr_desc">×ATR 降序</option>
          <option value="chg_desc">涨幅降序</option>
        </select>
        <button v-if="kw || mkFilter !== 'all' || minSpace !== '0'"
          @click="kw = ''; mkFilter = 'all'; minSpace = '0'; mkSort = 'space_desc'"
          class="px-2 py-1 rounded border border-border text-[11px] hover:text-gray-200">
          重置
        </button>
        <span>共 {{ filteredMarket.length }} 只</span>
        <span class="opacity-70">· 已在池中 {{ inPoolCount }} 只</span>
      </div>
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <table class="w-full text-xs">
          <thead class="text-muted border-b border-border">
            <tr>
              <!-- ★ 2026-12-05（用户："确保股票名称与股票代码始终成对显示"）：
                   原为「代码」「名称」两列分开，滚动到右侧时名称会脱离代码。
                   合并为一列，用 StockName（名称带代码、名称跳详情、代码跳雪球）。 -->
              <th class="text-left px-3 py-1.5">标的</th>
              <th class="text-right px-3 py-1.5">现价</th>
              <th class="text-right px-3 py-1.5">涨跌</th>
              <th class="text-right px-3 py-1.5">量比</th>
              <th class="text-right px-3 py-1.5">换手</th>
              <th class="text-right px-3 py-1.5">流通市值</th>
              <th class="text-right px-3 py-1.5">支撑</th>
              <th class="text-right px-3 py-1.5">阻力</th>
              <th class="text-right px-3 py-1.5">空间</th>
              <th class="text-right px-3 py-1.5">×ATR</th>
              <th class="text-right px-3 py-1.5">仓位</th>
              <th class="text-right px-3 py-1.5">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in pagedMarket" :key="r.code" class="border-b border-border/50 hover:bg-white/5">
              <td class="px-3 py-1.5">
                <StockName :code="r.code" :name="r.name" />
              </td>
              <td class="px-3 py-1.5 text-right font-mono">
                {{ quoteOf(r.code).price != null ? Number(quoteOf(r.code).price).toFixed(2) : fmt(r.price_ref) }}
              </td>
              <td class="px-3 py-1.5 text-right font-mono" :class="chgClass(quoteOf(r.code).change_pct)">
                {{ fmtChg(quoteOf(r.code).change_pct) }}
              </td>
              <td class="px-3 py-1.5 text-right font-mono">{{ fmtVol(r.vol_ratio) }}</td>
              <td class="px-3 py-1.5 text-right font-mono">{{ r.turnover_pct != null ? Number(r.turnover_pct).toFixed(2) + '%' : '—' }}</td>
              <td class="px-3 py-1.5 text-right font-mono">{{ r.float_cap_yi != null ? Number(r.float_cap_yi).toFixed(0) + '亿' : '—' }}</td>
              <td class="px-3 py-1.5 text-right font-mono" :title="r.support_type">{{ fmt(r.support) }}</td>
              <td class="px-3 py-1.5 text-right font-mono" :title="r.resistance_type">{{ fmt(r.resistance) }}</td>
              <td class="px-3 py-1.5 text-right font-mono">{{ Number(r.space_pct).toFixed(2) }}%</td>
              <td class="px-3 py-1.5 text-right font-mono">{{ Number(r.space_atr_mult || 0).toFixed(2) }}</td>
              <td class="px-3 py-1.5 text-right font-mono">{{ Math.round(Number(r.ratio || 0) * 100) }}%</td>
              <td class="px-3 py-1.5 text-right">
                <span v-if="poolCodes.has(r.code)" class="text-[11px] text-muted">已在池中</span>
                <button v-else type="button" class="text-[11px] text-accent hover:underline"
                        @click="addFromMarket(r)">加入池</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="filteredMarket.length > pageSize" class="flex items-center justify-center gap-2 text-xs text-muted">
        <button type="button" class="px-2 py-0.5 rounded border border-border hover:text-accent"
                :disabled="page === 0" @click="page--">上一页</button>
        <span>{{ page + 1 }} / {{ totalPages }}</span>
        <button type="button" class="px-2 py-0.5 rounded border border-border hover:text-accent"
                :disabled="page >= totalPages - 1" @click="page++">下一页</button>
      </div>
    </div>

    <!-- ── ③ 今日成交 ── -->
    <div v-show="tab === 'trades'" class="space-y-2">
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs font-semibold mb-1.5">未平（盘中在盯）</div>
        <div v-if="!(summary && summary.open && summary.open.length)" class="text-[11px] text-muted">
          没有未平的T。
        </div>
        <table v-else class="w-full text-xs">
          <thead class="text-muted border-b border-border">
            <tr>
              <th class="text-left px-2 py-1">代码</th>
              <th class="text-left px-2 py-1">名称</th>
              <th class="text-left px-2 py-1">方向</th>
              <th class="text-right px-2 py-1">开仓价</th>
              <th class="text-right px-2 py-1">股数</th>
              <th class="text-left px-2 py-1">开仓时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in summary.open" :key="t.id" class="border-b border-border/50">
              <td class="px-2 py-1">
                <a :href="xqUrl(t.code)" target="_blank" rel="noopener"
                   class="font-mono hover:text-accent hover:underline" title="在雪球查看">{{ t.code }}</a>
              </td>
              <td class="px-2 py-1">
                <router-link :to="'/stock/' + t.code" class="hover:text-accent hover:underline">{{ t.name }}</router-link>
              </td>
              <td class="px-2 py-1">{{ t.direction === 'long_t' ? '正T（先买）' : '反T（先卖）' }}</td>
              <td class="px-2 py-1 text-right font-mono">{{ Number(t.open_price).toFixed(2) }}</td>
              <td class="px-2 py-1 text-right font-mono">{{ t.open_shares }}</td>
              <td class="px-2 py-1 text-muted">{{ t.open_time }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs font-semibold mb-1.5">已平</div>
        <div v-if="!(summary && summary.closed && summary.closed.length)" class="text-[11px] text-muted">
          今天还没有已平的T。
        </div>
        <table v-else class="w-full text-xs">
          <thead class="text-muted border-b border-border">
            <tr>
              <th class="text-left px-2 py-1">代码</th>
              <th class="text-left px-2 py-1">名称</th>
              <th class="text-left px-2 py-1">方向</th>
              <th class="text-right px-2 py-1">开仓</th>
              <th class="text-right px-2 py-1">平仓</th>
              <th class="text-right px-2 py-1">盈亏</th>
              <th class="text-left px-2 py-1">备注</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in summary.closed" :key="t.id" class="border-b border-border/50">
              <td class="px-2 py-1">
                <a :href="xqUrl(t.code)" target="_blank" rel="noopener"
                   class="font-mono hover:text-accent hover:underline" title="在雪球查看">{{ t.code }}</a>
              </td>
              <td class="px-2 py-1">
                <router-link :to="'/stock/' + t.code" class="hover:text-accent hover:underline">{{ t.name }}</router-link>
              </td>
              <td class="px-2 py-1">{{ t.direction === 'long_t' ? '正T' : '反T' }}</td>
              <td class="px-2 py-1 text-right font-mono">{{ Number(t.open_price).toFixed(2) }}</td>
              <td class="px-2 py-1 text-right font-mono">{{ Number(t.close_price || 0).toFixed(2) }}</td>
              <td class="px-2 py-1 text-right font-mono cursor-help"
                  :class="netOf(t) >= 0 ? 'text-rose-300' : 'text-emerald-300'"
                  :title="feeTitle(t)">
                {{ netOf(t) > 0 ? '+' : '' }}{{ netOf(t).toFixed(2) }}
                <span class="opacity-70">（{{ Number(t.pnl_pct || 0).toFixed(2) }}%）</span>
              </td>
              <td class="px-2 py-1 text-muted truncate max-w-[280px]" :title="t.note">{{ t.note }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ── ④ 历史成交（跨日 + 累计收益） ── -->
    <div v-show="tab === 'history'" class="space-y-2">
      <div v-if="historyBusy"
           class="bg-card border border-border rounded-lg p-6 text-center text-[11px] text-muted">
        加载中…
      </div>
      <template v-else-if="historyData">
        <!-- 累计统计（只算已平，未平盈亏仍浮动） -->
        <div class="grid grid-cols-2 md:grid-cols-5 gap-2">
          <div class="bg-card border border-border rounded-lg p-3">
            <div class="text-[11px] text-muted cursor-help"
                 title="新记录已扣交易费用；历史记录（无 fee 列）显示的是毛利">累计盈亏（净）</div>
            <div class="text-lg font-semibold mt-0.5 font-mono"
                 :class="Number(historyData.stats.pnl) >= 0 ? 'text-rose-300' : 'text-emerald-300'">
              {{ Number(historyData.stats.pnl) > 0 ? '+' : '' }}{{ Number(historyData.stats.pnl || 0).toFixed(2) }}
            </div>
            <div class="text-[10px] text-muted">仅已平仓</div>
          </div>
          <div class="bg-card border border-border rounded-lg p-3">
            <div class="text-[11px] text-muted">笔数</div>
            <div class="text-lg font-semibold mt-0.5">{{ historyData.stats.trades }}</div>
            <div class="text-[10px] text-muted">
              已平 {{ historyData.stats.closed }} · 未平 {{ historyData.stats.open }}<template v-if="historyData.stats.invalid"> · 无效 {{ historyData.stats.invalid }}</template>
            </div>
          </div>
          <div class="bg-card border border-border rounded-lg p-3">
            <div class="text-[11px] text-muted">胜率</div>
            <div class="text-lg font-semibold mt-0.5">
              {{ historyData.stats.win_rate_pct == null ? '—' : historyData.stats.win_rate_pct + '%' }}
            </div>
            <div class="text-[10px] text-muted">赢 {{ historyData.stats.win }} 笔</div>
          </div>
          <div class="bg-card border border-border rounded-lg p-3">
            <div class="text-[11px] text-muted">平均每笔</div>
            <div class="text-lg font-semibold mt-0.5 font-mono"
                 :class="Number(historyData.stats.avg_pnl || 0) >= 0 ? 'text-rose-300' : 'text-emerald-300'">
              {{ historyData.stats.avg_pnl == null
                  ? '—'
                  : (Number(historyData.stats.avg_pnl) > 0 ? '+' : '') + Number(historyData.stats.avg_pnl).toFixed(2) }}
            </div>
          </div>
          <div class="bg-card border border-border rounded-lg p-3">
            <div class="text-[11px] text-muted">涉及交易日</div>
            <div class="text-lg font-semibold mt-0.5">{{ historyData.stats.days }}</div>
          </div>
        </div>

        <!-- 明细 -->
        <div class="bg-card border border-border rounded-lg p-3">
          <div class="flex items-center justify-between mb-1.5">
            <div class="text-xs font-semibold">成交明细</div>
            <div class="text-[10px] text-muted">
              {{ historyData.scope }} · 最近 {{ historyData.data.length }} 笔
            </div>
          </div>
          <div v-if="!historyData.data.length" class="text-[11px] text-muted py-4 text-center">
            还没有任何做T 记录。
          </div>
          <table v-else class="w-full text-xs">
            <thead class="text-muted border-b border-border">
              <tr>
                <th class="text-left px-2 py-1">日期</th>
                <th class="text-left px-2 py-1">代码</th>
                <th class="text-left px-2 py-1">名称</th>
                <th class="text-left px-2 py-1">方向</th>
                <th class="text-right px-2 py-1">开仓</th>
                <th class="text-right px-2 py-1">平仓</th>
                <th class="text-right px-2 py-1">股数</th>
                <th class="text-right px-2 py-1">盈亏</th>
                <th class="text-left px-2 py-1">状态</th>
                <th class="text-left px-2 py-1">备注</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in historyData.data" :key="t.id" class="border-b border-border/50">
                <td class="px-2 py-1 text-muted font-mono">{{ t.trade_date }}</td>
                <td class="px-2 py-1">
                  <a :href="xqUrl(t.code)" target="_blank" rel="noopener"
                     class="font-mono hover:text-accent hover:underline" title="在雪球查看">{{ t.code }}</a>
                </td>
                <td class="px-2 py-1">
                  <router-link :to="'/stock/' + t.code" class="hover:text-accent hover:underline">{{ t.name }}</router-link>
                </td>
                <td class="px-2 py-1">{{ t.direction === 'long_t' ? '正T（先买）' : '反T（先卖）' }}</td>
                <td class="px-2 py-1 text-right font-mono">{{ Number(t.open_price).toFixed(2) }}</td>
                <td class="px-2 py-1 text-right font-mono">
                  {{ t.close_price == null ? '—' : Number(t.close_price).toFixed(2) }}
                </td>
                <td class="px-2 py-1 text-right font-mono">{{ t.open_shares }}</td>
                <td class="px-2 py-1 text-right font-mono cursor-help"
                    :class="t.pnl == null || t.status === 't0_invalid' ? 'text-muted' : (netOf(t) >= 0 ? 'text-rose-300' : 'text-emerald-300')"
                    :title="t.pnl == null || t.status === 't0_invalid' ? '' : feeTitle(t)">
                  <template v-if="t.pnl == null || t.status === 't0_invalid'">—</template>
                  <template v-else>
                    {{ netOf(t) > 0 ? '+' : '' }}{{ netOf(t).toFixed(2) }}
                    <span class="opacity-70">（{{ Number(t.pnl_pct || 0).toFixed(2) }}%）</span>
                  </template>
                </td>
                <td class="px-2 py-1">
                  <span class="px-1.5 rounded text-[10px]"
                        :class="t.status === 'open' ? 'bg-accent/15 text-accent' : (t.status === 't0_invalid' ? 'bg-amber-500/15 text-amber-300' : 'bg-white/10 text-muted')">
                    {{ t.status === 'open' ? '未平' : (t.status === 'stopped' ? '止损' : (t.status === 't0_invalid' ? 'T+1无效' : '已平')) }}
                  </span>
                </td>
                <td class="px-2 py-1 text-muted truncate max-w-[240px]" :title="t.note">{{ t.note }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
      <div v-else class="bg-card border border-border rounded-lg p-6 text-center text-[11px] text-muted">
        切到本页会自动加载历史成交。
      </div>
    </div>

    <!-- ── ⑥ 影子榜（只读）：底仓口径新旧对照 + 历史按新口径重算 ── -->
    <div v-show="tab === 'shadow'" class="space-y-2">
      <div class="text-[11px] text-muted bg-card border border-border rounded-lg px-3 py-2 leading-relaxed">
        影子榜：<b class="text-gray-200">只读重算，不改任何历史数据</b>。
        新口径 = 单笔做T成交额 ≥ {{ shadowRules.min_trade_amount || 5000 }} 元、开新T 截止 {{ shadowRules.open_latest_label || '10:30' }}。
        ① 建仓计划「旧建议 → 新建议」对照（刷新前快照）；② 历史已平做T 按新规则过滤的影子净值；③ 历史已平模拟底仓按新口径股数放大的影子盈亏；④ 做T「改持 1~3 天」影子回测（只读）。
      </div>
      <div v-if="shadowBusy"
           class="bg-card border border-border rounded-lg p-6 text-center text-[11px] text-muted">
        加载中…
      </div>
      <template v-else-if="shadowData">
        <!-- ① 新旧对照榜 -->
        <div class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="flex items-center justify-between flex-wrap gap-2">
            <div class="text-xs font-semibold">
              ① 建仓计划 · 新旧对照榜
              <span class="text-muted font-normal">({{ shadowData.plan_compare.n }} 条)</span>
            </div>
            <div class="text-[11px] text-muted">
              旧建议合计 {{ Number(shadowData.plan_compare.old_amount_total || 0).toFixed(0) }} 元
              → 新建议合计 {{ Number(shadowData.plan_compare.new_amount_total || 0).toFixed(0) }} 元
            </div>
          </div>
          <div v-if="!shadowData.plan_compare.items.length"
               class="text-[11px] text-muted py-3 text-center">还没有刷新记录。</div>
          <div v-else class="overflow-x-auto">
            <table class="w-full text-xs">
              <thead class="text-muted border-b border-border">
                <tr>
                  <th class="text-left px-2 py-1">股票</th>
                  <th class="text-left px-2 py-1">计划状态</th>
                  <th class="text-right px-2 py-1">买点价</th>
                  <th class="text-right px-2 py-1">仓位比例</th>
                  <th class="text-right px-2 py-1">旧建议</th>
                  <th class="text-right px-2 py-1">新建议</th>
                  <th class="text-left px-2 py-1">刷新时间</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="x in shadowData.plan_compare.items" :key="x.id" class="border-b border-border/50">
                  <td class="px-2 py-1"><StockName :code="x.code" :name="x.name" /></td>
                  <td class="px-2 py-1">{{ x.plan_status === 'waiting' ? '等待触发' : (x.plan_status === 'holding' ? '持仓中' : x.plan_status) }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ fmt(x.buy_price) }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ x.ratio == null ? '—' : Math.round(Number(x.ratio) * 100) + '%' }}</td>
                  <td class="px-2 py-1 text-right font-mono text-muted">
                    {{ x.old_shares == null ? '—' : x.old_shares + ' 股' }}
                    <span v-if="x.old_amount != null"> / {{ Number(x.old_amount).toFixed(0) }} 元</span>
                  </td>
                  <td class="px-2 py-1 text-right font-mono text-accent">
                    {{ x.new_shares }} 股 / {{ Number(x.new_amount).toFixed(0) }} 元
                  </td>
                  <td class="px-2 py-1 text-muted font-mono">{{ String(x.refreshed_at || '').slice(5, 16) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- ② 历史做T · 新口径影子榜 -->
        <div class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="text-xs font-semibold">
            ② 历史做T · 新口径影子榜
            <span class="text-muted font-normal">
              (原口径 {{ shadowData.history.t.n }} 笔 / 净 {{ fmtSigned(shadowData.history.t.old_net) }} 元
              → 新口径保留 {{ shadowData.history.t.kept_n }} 笔 / 净 {{ fmtSigned(shadowData.history.t.kept_net) }} 元)
            </span>
          </div>
          <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">原口径（{{ shadowData.history.t.n }} 笔）</div>
              <div class="text-base font-mono" :class="pnlCls(shadowData.history.t.old_net)">{{ fmtSigned(shadowData.history.t.old_net) }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">新口径保留（{{ shadowData.history.t.kept_n }} 笔）</div>
              <div class="text-base font-mono text-accent">{{ fmtSigned(shadowData.history.t.kept_net) }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">被金额闸剔除（{{ shadowData.history.t.dropped_amt_n }} 笔）</div>
              <div class="text-base font-mono" :class="pnlCls(shadowData.history.t.dropped_amt_net)">{{ fmtSigned(shadowData.history.t.dropped_amt_net) }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">被时间窗剔除（{{ shadowData.history.t.dropped_time_n }} 笔）</div>
              <div class="text-base font-mono" :class="pnlCls(shadowData.history.t.dropped_time_net)">{{ fmtSigned(shadowData.history.t.dropped_time_net) }}</div>
            </div>
          </div>
          <div class="overflow-x-auto max-h-[420px] overflow-y-auto">
            <table class="w-full text-xs">
              <thead class="text-muted border-b border-border sticky top-0 bg-card">
                <tr>
                  <th class="text-left px-2 py-1">日期</th>
                  <th class="text-left px-2 py-1">股票</th>
                  <th class="text-right px-2 py-1">开仓时刻</th>
                  <th class="text-right px-2 py-1">股数</th>
                  <th class="text-right px-2 py-1">成交额</th>
                  <th class="text-right px-2 py-1">净利</th>
                  <th class="text-left px-2 py-1">新口径</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(x, i) in shadowData.history.t.items" :key="x.trade_date + x.code + i" class="border-b border-border/50">
                  <td class="px-2 py-1 text-muted font-mono">{{ x.trade_date }}</td>
                  <td class="px-2 py-1"><StockName :code="x.code" :name="x.name" /></td>
                  <td class="px-2 py-1 text-right font-mono">{{ String(x.open_time || '').slice(11, 16) || '—' }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ x.open_shares }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ Number(x.amount || 0).toFixed(0) }}</td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(x.net)">{{ fmtSigned(x.net) }}</td>
                  <td class="px-2 py-1">
                    <span v-if="x.pass" class="px-1.5 rounded text-[10px] bg-accent/15 text-accent">保留</span>
                    <span v-else class="px-1.5 rounded text-[10px] bg-amber-500/15 text-amber-300" :title="x.reason">剔除 · {{ x.reason }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- ③ 历史已平底仓 · 新口径影子盈亏 -->
        <div class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="text-xs font-semibold">
            ③ 历史已平底仓 · 新口径影子盈亏
            <span class="text-muted font-normal">
              ({{ shadowData.history.base.n }} 只；假设当时按新口径股数建仓，不改原表)
            </span>
          </div>
          <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">旧底仓合计股数</div>
              <div class="text-base font-mono">{{ shadowData.history.base.old_shares_total }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">影子底仓合计股数</div>
              <div class="text-base font-mono text-accent">{{ shadowData.history.base.shadow_shares_total }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">旧实现盈亏</div>
              <div class="text-base font-mono" :class="pnlCls(shadowData.history.base.old_pnl)">{{ fmtSigned(shadowData.history.base.old_pnl) }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">影子盈亏（同比例放大）</div>
              <div class="text-base font-mono text-accent">{{ fmtSigned(shadowData.history.base.shadow_pnl) }}</div>
            </div>
          </div>
          <div class="overflow-x-auto max-h-[420px] overflow-y-auto">
            <table class="w-full text-xs">
              <thead class="text-muted border-b border-border sticky top-0 bg-card">
                <tr>
                  <th class="text-left px-2 py-1">平仓日</th>
                  <th class="text-left px-2 py-1">股票</th>
                  <th class="text-right px-2 py-1">成本</th>
                  <th class="text-right px-2 py-1">原股数</th>
                  <th class="text-right px-2 py-1">影子股数</th>
                  <th class="text-right px-2 py-1">原盈亏</th>
                  <th class="text-right px-2 py-1">影子盈亏</th>
                  <th class="text-left px-2 py-1">平仓原因</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(x, i) in shadowData.history.base.items" :key="x.code + x.close_date + i" class="border-b border-border/50">
                  <td class="px-2 py-1 text-muted font-mono">{{ x.close_date }}</td>
                  <td class="px-2 py-1"><StockName :code="x.code" :name="x.name" /></td>
                  <td class="px-2 py-1 text-right font-mono">{{ fmt(x.cost) }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ x.shares }}</td>
                  <td class="px-2 py-1 text-right font-mono text-accent">{{ x.shadow_shares }}</td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(x.pnl)">{{ fmtSigned(x.pnl) }}</td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(x.shadow_pnl)">{{ fmtSigned(x.shadow_pnl) }}</td>
                  <td class="px-2 py-1 text-muted">{{ closeReasonLabel(x.close_reason) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- ④ 做T 影子 · 改持 1~3 天（★ 2026-12-26 用户「按你建议来」：先在影子口径里跑） -->
        <div v-if="shadowData.t_hold" class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="text-xs font-semibold">
            ④ 做T 影子 · 改持 1~3 天（只读回测）
            <span class="text-muted font-normal">
              (实际当天平 {{ shadowData.t_hold.baseline.n }} 笔 / 胜 {{ shadowData.t_hold.baseline.win_rate }}% / 净 {{ fmtSigned(shadowData.t_hold.baseline.net) }} 元)
            </span>
          </div>
          <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">实际（当天强平）· {{ shadowData.t_hold.baseline.n }} 笔</div>
              <div class="text-base font-mono" :class="pnlCls(shadowData.t_hold.baseline.net)">{{ fmtSigned(shadowData.t_hold.baseline.net) }}</div>
              <div class="text-[10px] text-muted">胜率 {{ shadowData.t_hold.baseline.win_rate }}%</div>
            </div>
            <div v-for="n in (shadowData.t_hold.hold_days || [1, 2, 3])" :key="n" class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">改持 {{ n }} 天（收盘卖）· {{ (shadowData.t_hold.stats[String(n)] || {}).n || 0 }} 笔</div>
              <div class="text-base font-mono text-accent">{{ fmtSigned((shadowData.t_hold.stats[String(n)] || {}).net || 0) }}</div>
              <div class="text-[10px] text-muted">胜率 {{ (shadowData.t_hold.stats[String(n)] || {}).win_rate || 0 }}%</div>
            </div>
          </div>
          <div class="text-[10px] text-muted">{{ shadowData.t_hold.note }}</div>
        </div>
      </template>
      <div v-else class="bg-card border border-border rounded-lg p-6 text-center text-[11px] text-muted">
        切到本页会自动加载影子榜。
      </div>
    </div>

    <!-- ── ⑦ 底仓绩效（★ 2026-12-27 P0 复核看板）── -->
    <div v-show="tab === 'perf'" class="space-y-2">
      <div class="text-[11px] text-muted bg-card border border-border rounded-lg px-3 py-2 leading-relaxed">
        建仓计划（模拟底仓）绩效复核：主 KPI = <b class="text-gray-200">扣费净期望</b> +
        按开仓日聚类 95% CI（同日多笔不是独立样本）；胜率仅辅助（双阈值竞速下可被参数刷高）。
        <span v-if="perfRules.oos_start">OOS 自 {{ perfRules.oos_start }} 起算；</span>
        <span v-if="perfRules.freeze_note">{{ perfRules.freeze_note }}；</span>
        {{ perfData && perfData.notice }}
      </div>
      <div v-if="perfBusy"
           class="bg-card border border-border rounded-lg p-6 text-center text-[11px] text-muted">
        加载中…
      </div>
      <template v-else-if="perfData">
        <!-- KPI -->
        <div class="grid grid-cols-2 md:grid-cols-6 gap-2">
          <div class="bg-card border border-border rounded-lg p-2.5">
            <div class="text-[10px] text-muted">已平仓</div>
            <div class="text-lg font-semibold font-mono">{{ perfData.closed.n }}</div>
            <div class="text-[10px] text-muted">OOS {{ perfData.oos_n }} 笔 · 持有中 {{ perfData.portfolio.n_holding }}</div>
          </div>
          <div class="bg-card border border-border rounded-lg p-2.5">
            <div class="text-[10px] text-muted">净期望（扣费·笔均）</div>
            <div class="text-lg font-semibold font-mono" :class="pnlCls(perfData.closed.avg_net_pct)">
              {{ Number(perfData.closed.avg_net_pct) > 0 ? '+' : '' }}{{ perfData.closed.avg_net_pct }}%
            </div>
            <div class="text-[10px] text-muted">
              毛 {{ Number(perfData.closed.avg_pct) > 0 ? '+' : '' }}{{ perfData.closed.avg_pct }}% · 中位 {{ perfData.closed.median_net_pct }}%
            </div>
          </div>
          <div class="bg-card border border-border rounded-lg p-2.5">
            <div class="text-[10px] text-muted">胜率</div>
            <div class="text-lg font-semibold font-mono">{{ perfData.closed.win_rate }}%</div>
            <div class="text-[10px] text-muted">{{ perfData.closed.win }} / {{ perfData.closed.n }} 胜</div>
          </div>
          <div class="bg-card border border-border rounded-lg p-2.5">
            <div class="text-[10px] text-muted">净盈亏（扣费）</div>
            <div class="text-lg font-semibold font-mono" :class="pnlCls(perfData.closed.net_pnl)">
              {{ fmtSigned(perfData.closed.net_pnl) }}
            </div>
            <div class="text-[10px] text-muted">毛 {{ fmtSigned(perfData.closed.pnl) }} · 费 {{ perfData.closed.fee }}</div>
          </div>
          <div class="bg-card border border-border rounded-lg p-2.5">
            <div class="text-[10px] text-muted">净盈亏比（均盈÷均亏）</div>
            <div class="text-lg font-semibold font-mono">{{ perfData.closed.pl_ratio }}</div>
            <div class="text-[10px] text-muted">均盈 {{ perfData.closed.avg_win_pct }}% / 均亏 {{ perfData.closed.avg_loss_pct }}%</div>
          </div>
          <div class="bg-card border border-border rounded-lg p-2.5">
            <div class="text-[10px] text-muted">持有期</div>
            <div class="text-lg font-semibold font-mono">{{ (perfData.base.hold_days || {}).avg || 0 }} 天</div>
            <div class="text-[10px] text-muted">
              1 天 {{ (perfData.base.hold_days || {}).one_day || 0 }} 笔
              <template v-if="perfData.concentration">· 单日最多 {{ perfData.concentration.max_same_day }} 笔</template>
            </div>
          </div>
        </div>

        <!-- 聚类 CI + 集中度 -->
        <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
          <div class="bg-card border border-border rounded-lg p-3 space-y-1.5">
            <div class="text-xs font-semibold">按开仓日聚类 95% CI
              <span class="text-muted font-normal">（{{ perfData.ci.net.clusters }} 个开仓日 · DEFF {{ perfData.ci.net.deff == null ? '—' : perfData.ci.net.deff }}）</span>
            </div>
            <div class="text-[11px] text-muted">
              净期望均值 <b class="text-gray-200 font-mono">{{ perfData.ci.net.mean }}%</b>
              · 聚类 CI <b class="font-mono" :class="Number(perfData.ci.net.ci_low) > 0 ? 'text-rose-300' : 'text-amber-300'">
                [{{ perfData.ci.net.ci_low }}%, {{ perfData.ci.net.ci_high }}%]</b>
              · 朴素 CI [{{ perfData.ci.net.naive_ci_low }}%, {{ perfData.ci.net.naive_ci_high }}%]
            </div>
            <div class="text-[11px] text-muted">
              胜率 <b class="text-gray-200 font-mono">{{ perfData.ci.win.mean }}%</b>
              · 聚类 CI <b class="font-mono">[{{ perfData.ci.win.ci_low }}%, {{ perfData.ci.win.ci_high }}%]</b>
              · 朴素 CI [{{ perfData.ci.win.naive_ci_low == null ? '—' : perfData.ci.win.naive_ci_low }}%, {{ perfData.ci.win.naive_ci_high == null ? '—' : perfData.ci.win.naive_ci_high }}%]
            </div>
            <div v-if="perfData.ci.net.cluster_note" class="text-[10px] text-amber-300">{{ perfData.ci.net.cluster_note }}</div>
            <div class="text-[10px] text-muted">
              聚类 CI 下沿 ≤ 0 表示「方向为正但统计上还不能称稳」，需 OOS 样本继续累积。
            </div>
          </div>
          <div class="bg-card border border-border rounded-lg p-3 space-y-1.5">
            <div class="text-xs font-semibold">同日开仓集中度与回撤</div>
            <div class="text-[11px] text-muted">
              {{ perfData.concentration.open_days }} 个开仓日 · top3 日占
              <b class="text-amber-300">{{ perfData.concentration.top3_share_pct }}%</b>
              · 单日最多 <b class="text-gray-200">{{ perfData.concentration.max_same_day }}</b> 笔
            </div>
            <div class="text-[11px] text-muted flex flex-wrap gap-x-2">
              <span v-for="t in perfData.concentration.top_days" :key="t.date" class="font-mono">
                {{ String(t.date).slice(5) }}:{{ t.n }}笔
              </span>
            </div>
            <div class="text-[11px] text-muted">
              已平净利累计 {{ fmtSigned(perfData.portfolio.realized_net) }} 元
              · 峰值回撤 {{ perfData.portfolio.max_dd_yuan }} 元（{{ perfData.portfolio.max_dd_pct }}%）
              · 当前回撤 {{ perfData.portfolio.cur_dd_yuan }} 元（{{ perfData.portfolio.cur_dd_pct }}%）
              · 利润回吐 {{ perfData.portfolio.cur_dd_giveback_pct }}%
            </div>
            <div class="text-[10px] text-muted">
              峰值并发敞口 {{ Number(perfData.portfolio.peak_exposure || 0).toFixed(0) }} 元；回撤% 分母取峰值并发敞口。
            </div>
          </div>
        </div>

        <!-- 组合风控护栏 -->
        <div class="bg-card border rounded-lg p-3 space-y-2"
             :class="perfData.guard.allow_new ? 'border-border' : 'border-rose-500/60'">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-xs font-semibold">组合风控护栏</span>
            <span class="text-[10px] px-1.5 py-0.5 rounded"
                  :class="perfData.guard.allow_new ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/20 text-rose-300'">
              {{ perfData.guard.allow_new ? '允许新开仓' : '⛔ 停开新仓' }}
            </span>
            <span class="text-[10px] text-muted">只拦「新开模拟底仓」（建仓计划仍生成，到买点触发时拦截并记对照影子），出场（target/stop）照常</span>
          </div>
          <div class="grid grid-cols-2 md:grid-cols-5 gap-2 text-[11px]">
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">同时持有</div>
              <div class="font-mono">{{ perfData.guard.n_holding }} / {{ perfData.guard.config.max_holdings || '关' }}</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">总敞口</div>
              <div class="font-mono">{{ Number(perfData.guard.holding_cost || 0).toFixed(0) }} / {{ perfData.guard.config.max_exposure ? Number(perfData.guard.config.max_exposure).toFixed(0) : '关' }} 元</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">单只最大权重</div>
              <div class="font-mono">{{ perfData.guard.max_single_weight_pct }}% / {{ perfData.guard.config.max_single_weight_pct || '关' }}%</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">当前回撤（敞口口径）</div>
              <div class="font-mono">{{ perfData.guard.cur_dd_pct }}% / {{ perfData.guard.config.max_drawdown_pct || '关' }}%</div>
            </div>
            <div class="border border-border rounded p-2">
              <div class="text-[10px] text-muted">利润回吐</div>
              <div class="font-mono">{{ perfData.guard.cur_dd_giveback_pct }}% / {{ perfData.guard.config.max_dd_giveback_pct || '关' }}%</div>
            </div>
          </div>
          <div v-if="perfData.guard.blocked_reasons && perfData.guard.blocked_reasons.length"
               class="text-[11px] text-rose-300">
            触发：{{ perfData.guard.blocked_reasons.join('；') }}
          </div>
          <div v-if="perfData.guard_shadow" class="text-[11px] text-muted leading-relaxed">
            护栏对照影子：持有 <b class="text-gray-200">{{ perfData.guard_shadow.open_n }}</b> 只
            <template v-if="perfData.guard_shadow.open_cost">（敞口 {{ Number(perfData.guard_shadow.open_cost).toFixed(0) }} 元）</template>
            · 已平 <b class="text-gray-200">{{ perfData.guard_shadow.n_closed }}</b> 笔
            <template v-if="perfData.guard_shadow.n_closed">
              （胜率 {{ perfData.guard_shadow.win_rate }}%，净期望
              <b :class="pnlCls(perfData.guard_shadow.avg_net_pct)">{{ Number(perfData.guard_shadow.avg_net_pct) > 0 ? '+' : '' }}{{ perfData.guard_shadow.avg_net_pct }}%</b>，
              净盈亏 <b :class="pnlCls(perfData.guard_shadow.net_pnl)">{{ fmtSigned(perfData.guard_shadow.net_pnl) }}</b> 元）
            </template>
            <span class="opacity-80">— 被护栏拦下时按原逻辑本会建的仓，之后 target/stop 照常平，用于对照「有护栏 vs 没护栏」</span>
          </div>
        </div>

        <!-- 止损宽度影子 A/B -->
        <div v-if="stopShadow && stopShadowRows.length" class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-xs font-semibold">止损宽度影子 A/B（0.5 / 0.75 / 1.0×ATR）</span>
            <span class="text-[10px] text-muted">
              只读重算历史 {{ stopShadow.items.length }} 笔已平
              <template v-if="stopShadow.skipped">（缺计划位跳过 {{ stopShadow.skipped }} 笔）</template>
              · 日线截至 {{ stopShadow.as_of || '—' }}
            </span>
          </div>
          <div class="overflow-x-auto">
            <table class="w-full text-xs">
              <thead class="text-muted border-b border-border">
                <tr>
                  <th class="text-left px-2 py-1">止损宽度</th>
                  <th class="text-right px-2 py-1">已了结</th>
                  <th class="text-right px-2 py-1">未了结</th>
                  <th class="text-right px-2 py-1">止损 / 目标</th>
                  <th class="text-right px-2 py-1">胜率</th>
                  <th class="text-right px-2 py-1">净期望</th>
                  <th class="text-right px-2 py-1">含浮盈均%</th>
                  <th class="text-right px-2 py-1">净盈亏</th>
                  <th class="text-right px-2 py-1">聚类CI</th>
                  <th class="text-right px-2 py-1">相对0.5</th>
                  <th class="text-left px-2 py-1">变盘</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="v in stopShadowRows" :key="v.key" class="border-b border-border/50">
                  <td class="px-2 py-1 font-mono">{{ v.label }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ v.closed_n }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ v.open_n }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ v.stop_n }} / {{ v.target_n }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ v.win_rate }}%</td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(v.avg_net_pct)">
                    {{ Number(v.avg_net_pct) > 0 ? '+' : '' }}{{ v.avg_net_pct }}%
                  </td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(v.avg_net_pct_all)">
                    {{ Number(v.avg_net_pct_all) > 0 ? '+' : '' }}{{ v.avg_net_pct_all }}%
                  </td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(v.net_pnl)">{{ fmtSigned(v.net_pnl) }}</td>
                  <td class="px-2 py-1 text-right font-mono text-muted">
                    {{ v.ci_low == null ? '—' : '[' + v.ci_low + '%, ' + v.ci_high + '%]' }}
                  </td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(v.delta_avg_net_pct)">
                    {{ v.delta_avg_net_pct == null ? '—' : ((Number(v.delta_avg_net_pct) > 0 ? '+' : '') + v.delta_avg_net_pct + '%') }}
                  </td>
                  <td class="px-2 py-1 text-[10px] text-muted">{{ v.trans_text || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="text-[10px] text-muted leading-relaxed">
            实际基线（原表 {{ stopShadow.baseline_actual.n }} 笔）：胜率 {{ stopShadow.baseline_actual.win_rate }}% ·
            净期望 {{ Number(stopShadow.baseline_actual.avg_net_pct) > 0 ? '+' : '' }}{{ stopShadow.baseline_actual.avg_net_pct }}% ·
            净盈亏 {{ fmtSigned(stopShadow.baseline_actual.net_pnl) }} 元。
            <template v-if="stopShadow.reconstruct_check">
              重建 0.5×ATR 基线与实际有 {{ stopShadow.reconstruct_check.reason_mismatch_n }} 笔出场原因不一致（均差 {{ stopShadow.reconstruct_check.avg_net_pct_diff }}%）。
            </template>
            {{ stopShadow.note }}
            <template v-if="stopShadow.reconstruct_check"> {{ stopShadow.reconstruct_check.note }}</template>
          </div>
        </div>

        <!-- 切片 -->
        <div class="bg-card border border-border rounded-lg p-3 space-y-3">
          <div class="text-xs font-semibold">切片：样本外 / 规模 / 规则版本 / 月份 / 市况</div>
          <div v-for="sec in perfSlices" :key="sec.key" class="space-y-1">
            <div class="text-[11px] text-muted">{{ sec.title }}</div>
            <div class="overflow-x-auto">
              <table class="w-full text-xs">
                <thead class="text-muted border-b border-border">
                  <tr>
                    <th class="text-left px-2 py-1">分组</th>
                    <th class="text-right px-2 py-1">n</th>
                    <th class="text-right px-2 py-1">胜率</th>
                    <th class="text-right px-2 py-1">净期望</th>
                    <th class="text-right px-2 py-1">净期望聚类CI</th>
                    <th class="text-right px-2 py-1">净盈亏</th>
                    <th class="text-right px-2 py-1">开仓日数</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="g in sec.groups" :key="g.key" class="border-b border-border/50">
                    <td class="px-2 py-1">{{ g.label }}</td>
                    <td class="px-2 py-1 text-right font-mono">{{ g.n }}</td>
                    <td class="px-2 py-1 text-right font-mono">{{ g.n ? g.win_rate + '%' : '—' }}</td>
                    <td class="px-2 py-1 text-right font-mono" :class="pnlCls(g.avg_net_pct)">
                      {{ g.n ? ((Number(g.avg_net_pct) > 0 ? '+' : '') + g.avg_net_pct + '%') : '—' }}
                    </td>
                    <td class="px-2 py-1 text-right font-mono text-muted">
                      {{ g.ci_low == null ? '—' : '[' + g.ci_low + '%, ' + g.ci_high + '%]' }}
                    </td>
                    <td class="px-2 py-1 text-right font-mono" :class="pnlCls(g.net_pnl)">{{ g.n ? fmtSigned(g.net_pnl) : '—' }}</td>
                    <td class="px-2 py-1 text-right font-mono text-muted">{{ g.clusters }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
          <div class="text-[10px] text-muted">
            规则版本：v1 = space×ratio（{{ perfRules.rule_v2_start }} 前）· v2 = ratio/space+资金加成（{{ perfRules.rule_v2_start }}~{{ perfRules.rule_v3_start }} 前）· v3 = 同选股 + 补大仓位（≥ {{ perfRules.rule_v3_start }}）。
            规模：≤{{ perfRules.small_shares_max }} 股为旧口径，&gt;{{ perfRules.small_shares_max }} 股为补大后。
          </div>
        </div>

        <!-- 周快照 -->
        <div class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="text-xs font-semibold">每周快照
            <span class="text-muted font-normal">（每周一条；盘后扫描自动写入）</span>
          </div>
          <div v-if="!perfData.weekly || !perfData.weekly.length" class="text-[11px] text-muted">
            还没有周快照（下次盘后扫描/日批自动生成）。
          </div>
          <div v-else class="overflow-x-auto">
            <table class="w-full text-xs">
              <thead class="text-muted border-b border-border">
                <tr>
                  <th class="text-left px-2 py-1">周结束</th>
                  <th class="text-left px-2 py-1">快照日</th>
                  <th class="text-right px-2 py-1">已平</th>
                  <th class="text-right px-2 py-1">OOS</th>
                  <th class="text-right px-2 py-1">持有</th>
                  <th class="text-right px-2 py-1">胜率</th>
                  <th class="text-right px-2 py-1">净期望</th>
                  <th class="text-right px-2 py-1">聚类CI下沿</th>
                  <th class="text-right px-2 py-1">当前回撤</th>
                  <th class="text-right px-2 py-1">敞口</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="w in perfData.weekly" :key="w.week_end" class="border-b border-border/50">
                  <td class="px-2 py-1 font-mono">{{ w.week_end }}</td>
                  <td class="px-2 py-1 font-mono text-muted">{{ w.as_of }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ w.n_closed }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ w.n_oos }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ w.n_holding }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ w.win_rate }}%</td>
                  <td class="px-2 py-1 text-right font-mono" :class="pnlCls(w.avg_net_pct)">{{ Number(w.avg_net_pct) > 0 ? '+' : '' }}{{ w.avg_net_pct }}%</td>
                  <td class="px-2 py-1 text-right font-mono" :class="Number(w.ci_low) > 0 ? 'text-rose-300' : 'text-amber-300'">{{ w.ci_low == null ? '—' : w.ci_low + '%' }}</td>
                  <td class="px-2 py-1 text-right font-mono">{{ w.cur_dd_pct }}%</td>
                  <td class="px-2 py-1 text-right font-mono text-muted">{{ Number(w.holding_cost || 0).toFixed(0) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- 预登记台账 -->
        <div class="bg-card border border-border rounded-lg p-3 space-y-2">
          <div class="flex items-center justify-between flex-wrap gap-2">
            <div class="text-xs font-semibold">预登记台账
              <span class="text-muted font-normal">（改动前写死主指标/样本量/达标线/截止日；到截止日自动 GO/KILL）</span>
            </div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px]">
            <div v-if="!perfExp.experiments.length" class="text-muted py-2">
              还没有预登记实验。任何策略改动前先在这里登记判据（例如「止损宽度 0.5→0.75ATR，OOS 净期望 ≥ 1.0%，n≥40，2027-02-28」）。
            </div>
            <div v-for="e in perfExp.experiments" :key="e.exp_id"
                 class="border border-border rounded p-2 space-y-1">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="font-semibold">{{ e.name }}</span>
                <span class="px-1.5 py-0.5 rounded text-[10px]"
                      :class="e.status === 'go' ? 'bg-emerald-500/20 text-emerald-300'
                        : (e.status === 'kill' ? 'bg-rose-500/20 text-rose-300'
                        : (e.status === 'inconclusive' ? 'bg-amber-500/20 text-amber-300'
                        : 'bg-white/10 text-muted'))">
                  {{ e.status === 'go' ? 'GO' : (e.status === 'kill' ? 'KILL' : (e.status === 'inconclusive' ? '样本不足' : '进行中')) }}
                </span>
                <span class="text-[10px] text-muted">{{ e.scope === 'all' ? '全样本' : 'OOS' }}</span>
              </div>
              <div v-if="e.hypothesis" class="text-[10px] text-muted">{{ e.hypothesis }}</div>
              <div class="font-mono text-[11px]">
                {{ e.metric_cn }}：当前 {{ e.progress.value == null ? '—' : e.progress.value }}
                {{ e.progress.achieved ? '≥' : '<' }} 达标线 {{ e.target_value }}
                · 样本 {{ e.progress.n }}/{{ e.min_n }}
              </div>
              <div class="text-[10px] text-muted">
                变量：{{ e.variable || '—' }} · 截止 {{ e.deadline }}
                <template v-if="e.days_left != null && e.status === 'open'">（剩 {{ e.days_left }} 天）</template>
              </div>
            </div>
          </div>
          <div class="border-t border-border pt-2 space-y-1.5">
            <div class="text-[11px] text-muted">新建预登记</div>
            <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
              <input v-model.trim="expForm.name" placeholder="实验名（如 止损宽度 0.5→0.75ATR）"
                     class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 placeholder:text-muted outline-none w-56" />
              <input v-model.trim="expForm.variable" placeholder="唯一改动变量"
                     class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 placeholder:text-muted outline-none w-36" />
              <select v-model="expForm.metric"
                      class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
                <option v-for="(cn, k) in expMetricCn" :key="k" :value="k">{{ cn }}</option>
              </select>
              <input v-model="expForm.target_value" type="number" step="0.01" placeholder="达标线"
                     class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none w-20" />
              <input v-model="expForm.min_n" type="number" min="1" placeholder="最小样本"
                     class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none w-20" />
              <input v-model="expForm.deadline" type="date"
                     class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none" />
              <select v-model="expForm.scope"
                      class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 outline-none">
                <option value="oos">OOS</option>
                <option value="all">全样本</option>
              </select>
              <input v-model.trim="expForm.hypothesis" placeholder="假设/判据说明"
                     class="px-2 py-1 rounded bg-transparent border border-border text-xs text-gray-200 placeholder:text-muted outline-none w-56" />
              <button type="button" :disabled="expBusy"
                      class="px-2.5 py-1 rounded text-xs border border-border text-accent hover:border-accent/40 disabled:opacity-40"
                      @click="submitExperiment">
                {{ expBusy ? '提交中…' : '预登记' }}
              </button>
            </div>
            <div v-if="expErr" class="text-[11px] text-rose-300">{{ expErr }}</div>
          </div>
        </div>
      </template>
      <div v-else class="bg-card border border-border rounded-lg p-6 text-center text-[11px] text-muted">
        切到本页会自动加载底仓绩效。
      </div>
    </div>

    <!-- ── ⑤ 单只诊断 ── -->
    <div v-show="tab === 'explain'" class="space-y-2">
      <div class="bg-card border border-border rounded-lg p-3 space-y-2">
        <div class="text-xs font-semibold">为什么某只票能做 / 不能做？</div>
        <div class="flex items-center gap-2">
          <input v-model.trim="explainCode" type="text" placeholder="输入 6 位代码，如 000048"
                 class="px-2 py-1 rounded bg-transparent border border-border text-xs
                        text-gray-200 placeholder:text-muted focus:border-accent/50 outline-none w-40 font-mono"
                 @keyup.enter="doExplain" />
          <button type="button" class="px-2.5 py-1 rounded text-xs border border-border
                                       text-muted hover:text-accent hover:border-accent/40"
                  :disabled="explainBusy" @click="doExplain">
            {{ explainBusy ? '查询中…' : '诊断' }}
          </button>
          <span class="text-[11px] text-muted">实时算（不依赖是否在池里）</span>
        </div>
        <div v-if="explainErr" class="text-[11px] text-rose-300">{{ explainErr }}</div>
        <div v-if="explain" class="text-[11px] space-y-1 pt-1">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="font-mono">{{ explain.code }}</span>
            <span>{{ explain.name || '—' }}</span>
            <span class="px-1.5 rounded text-[10px]"
                  :class="explain.feasible ? 'bg-emerald-500/20 text-emerald-300' : 'bg-white/10 text-muted'">
              {{ explain.feasible ? '今日可做' : '今日不可做' }}
            </span>
            <span v-if="explain.as_of" class="text-muted">数据截至 {{ explain.as_of }}</span>
          </div>
          <div class="grid grid-cols-2 md:grid-cols-4 gap-x-4 gap-y-1 text-muted">
            <div>现价 <span class="text-gray-200 font-mono">{{ fmt(explain.price) }}</span></div>
            <div>支撑 <span class="text-gray-200 font-mono">{{ fmt(explain.support) }}</span>（{{ explain.support_type || '—' }}）</div>
            <div>阻力 <span class="text-gray-200 font-mono">{{ fmt(explain.resistance) }}</span>（{{ explain.resistance_type || '—' }}）</div>
            <div>ATR <span class="text-gray-200 font-mono">{{ fmt(explain.atr) }}</span>
              <span v-if="explain.atr_pct">（{{ Number(explain.atr_pct).toFixed(2) }}%）</span></div>
            <div>空间 <span class="text-gray-200 font-mono">{{ fmt(explain.space_pct) }}%</span></div>
            <div>空间/ATR <span class="text-gray-200 font-mono">{{ fmt(explain.space_atr_mult) }}</span></div>
            <div>建议仓位 <span class="text-gray-200 font-mono">{{ explain.ratio != null ? Math.round(Number(explain.ratio) * 100) + '%' : '—' }}</span></div>
          </div>
          <div v-if="!explain.feasible && explain.reason" class="text-amber-300 pt-0.5">
            原因：{{ explain.reason }}
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  getTTradePlans, getTTradeExplain,
  getTTradePool, addTTradePool, delTTradePool, triggerTTradeScan,
  getBatchPricesCached, testTTradePush, buildTTradePlan,
  getTTradeSim, delTTradeSim, autoTTradePool, getTTradeHistory,
  getTTradeShadow, getTTradePerf, createTTradePerfExperiment,
  getTTradeStopShadow,
} from '../api'
// ★ 2026-11-15（用户："点击代码跳转雪球，名称跳转个股详情页"）：
//   雪球链接复用项目唯一实现 `xqUrl`（`composables/displayMeta`），
//   不在本页自己拼 URL —— 与评分榜/持仓页同款，避免两处各写一份。
import { xqUrl, POSITION_KIND, LEVEL_SOURCE, levelSourceCls } from '../composables/displayMeta'
// ★ 2026-12-05（P1）：summary 三页共享缓存（同标签去重 + 跨标签 localStorage）
import { useTTradeSummary } from '../composables/useTTradeSummary'
const { refresh: refreshSummary } = useTTradeSummary()
// ★ 2026-12-05：个股展示统一 StockName（名称带代码、名称跳详情、代码跳雪球）
import StockName from '../components/StockName.vue'

// ★ 2026-11-24（用户："把成本模型加进 t_trades 的盈亏计算"）：
//   后端新记录带 `pnl_net`（毛利 − 佣金/印花税/过户费），
//   历史记录没有该列（NULL）⇒ 回退 `pnl`（毛利），并在 hover 里说明是毛利。
function netOf(t) {
  const v = t?.pnl_net
  return v == null ? Number(t?.pnl || 0) : Number(v)
}
function feeTitle(t) {
  if (t?.fee == null) {
    return '该笔无费用记录（历史数据）⇒ 显示的是毛利，实际更低'
  }
  return `毛利 ${Number(t.pnl || 0).toFixed(2)} − 费用 ${Number(t.fee).toFixed(2)} = 净利 ${Number(t.pnl_net || 0).toFixed(2)}`
}

const tabs = [
  { key: 'pool', label: '我的池子' },
  { key: 'market', label: '全市场可行' },
  { key: 'trades', label: '今日成交' },
  // ★ 2026-11-22（用户："做t明明有交易，但是我看不到历史及收益情况"）：
  //   「今日成交」只查当天 ⇒ 隔天/周末打开历史的 T 就消失了。补一个跨日的历史页。
  { key: 'history', label: '历史成交' },
  // ★★ 2026-12-26（用户："刷新掉，但是做个影子榜，而且我能在页面上看到"）：
  //   只读影子榜：建仓计划新旧对照 + 历史按新口径重算（不改任何历史数据）。
  { key: 'shadow', label: '影子榜' },
  // ★★ 2026-12-27（P0）：底仓绩效复核看板（净期望 + 聚类 CI + 切片 + 护栏 + 周快照 + 预登记）
  { key: 'perf', label: '底仓绩效' },
  { key: 'explain', label: '单只诊断' },
]

// ★★ 2026-12-27：支持 `/t-trade?tab=perf` 直达（交易计划页绩效卡入口提示）
const _route = useRoute()
const tab = ref((_route.query && tabs.some((t) => t.key === _route.query.tab))
  ? String(_route.query.tab) : 'pool')
const busy = ref(false)
const scanning = ref(false)
const err = ref('')
// ★ 2026-11-16：模拟底仓信息（`auto_build` = 建仓点命中后是否自动建模拟仓）
const simInfo = ref(null)

const summary = ref(null)
// ★ 2026-11-22：历史成交（跨日）+ 累计收益，切到 tab 时懒加载
const historyData = ref(null)
const historyBusy = ref(false)
// ★★ 2026-12-26：影子榜（只读）——切到 tab 时懒加载
const shadowData = ref(null)
const shadowBusy = ref(false)
const shadowRules = computed(() => (shadowData.value && shadowData.value.rules) || {})
const poolPlans = ref([])
const marketPlans = ref([])
const marketTotal = ref(0)
const poolList = ref([])

const kw = ref('')
// ★★★ 2026-12-05（用户："我的池子增加状态筛选——持仓状态、做T状态、盈亏状态"）
const poolKw = ref('')
const poolHold = ref('all')   // all | real | sim | both | watch
const poolT = ref('all')      // all | ready | lack | nobase | infeasible
const poolPnl = ref('all')    // all | win | lose | flat | nocost
// ★★★ 2026-12-05（用户："做T 交易台也做下筛选"）：
//   原来只有代码/名称关键字一个维度，几十只票翻页很难定位。
//   补三个正交维度：**池状态**（池内/池外/无预案）、**最小空间**、**排序方式**。
const mkFilter = ref('all')      // all | pool | notpool | noPlan
const minSpace = ref('0')        // 0 表示不限
const mkSort = ref('space_desc') // space_desc | space_asc | atr_desc | chg_desc
const page = ref(0)
const pageSize = 40

const explainCode = ref('')
const explain = ref(null)
const explainErr = ref('')
const explainBusy = ref(false)

// ── 实时行情（与评分排行榜**同口径**）────────────────────────────────
// 【为什么用 `getBatchPricesCached`（cached=1）】
//   调度器每 ~120s 已刷全市场行情到内存，这里只读缓存 ⇒ **上游请求 = 0**。
//   参考 `ScoreRank.vue` / `PaperTrading.vue`：同一接口、同一字段（红涨绿跌）。
// ⚠️ 返回是**对象** `{ok, cached, rows:[{code,name,price,change_pct}], data_date, as_of}`
//    （老接口是数组）—— 取 `data.rows`，别再按数组处理。
const quotes = ref({})
const quoteAsOf = ref('')

function quoteOf(code) { return quotes.value[String(code)] || {} }
function chgClass(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return 'text-muted'
  return n > 0 ? 'text-red-400' : n < 0 ? 'text-emerald-400' : 'text-muted'
}
function fmtChg(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  return (n > 0 ? '+' : '') + n.toFixed(2) + '%'
}
function fmtVol(v) {
  const n = Number(v)
  return Number.isFinite(n) && n > 0 ? n.toFixed(2) : '—'
}

async function loadQuotes(codes) {
  const uniq = [...new Set((codes || []).map((c) => String(c)).filter(Boolean))]
  if (!uniq.length) return
  try {
    const { data } = await getBatchPricesCached(uniq)
    const arr = (data && data.rows) || (Array.isArray(data) ? data : [])
    const m = {}
    arr.forEach((x) => { m[String(x.code)] = x })
    quotes.value = m
    quoteAsOf.value = (data && (data.as_of || data.data_date)) || ''
  } catch (e) {
    // 行情失败不能把整页打挂（预案仍然可用）⇒ 记在 err 上，表格显示 "—"
    err.value = '实时行情加载失败（预案数据仍可看）：' + ((e && e.message) || '')
  }
}

const stats = computed(() => (summary.value && summary.value.stats) || {})
// ★ 2026-12-26（用户："收费规则也显示在页面"）：费用规则（单一事实源 = 后端 t_trade.fee_rule）
const feeRule = computed(() => (summary.value && summary.value.fee_rule) || {})
const planDate = computed(() => {
  const a = poolPlans.value[0] || marketPlans.value[0]
  if (a && a.plan_date) return a.plan_date
  const ps = (summary.value && summary.value.plans) || []
  return (ps[0] && ps[0].plan_date) || ''
})
const poolCodes = computed(() => new Set(poolList.value.map((x) => x.code)))

/** 池内每只：能做的用预案数据，不能做的标不可行；两者都并上实时行情 */
const poolRows = computed(() => {
  const pmap = {}
  poolPlans.value.forEach((p) => { pmap[p.code] = p })
  return poolList.value.map((x) => {
    const p = pmap[x.code]
    const qq = quoteOf(x.code)
    const base = p ? { ...p, name: p.name || x.name } : { ...x }
    return {
      ...base,
      // ★ 2026-11-16：**保留来源**（`pool` / `holding` / `both`）。
      //   ⚠️ 必须显式写，否则被 `...p`（预案行，没有 source）覆盖掉。
      source: x.source || 'pool',
      shares: x.shares,
      // ★ 2026-12-05：成本 ⇒ 盈亏筛选（后端 get_pool 已带出）
      cost: x.cost,
      feasible: !!p,
      // 现价优先用**实时价**（`price_ref` 是预案生成时的收盘价，盘中已过时）
      price: qq.price != null ? qq.price : (p ? p.price_ref : null),
      change_pct: qq.change_pct,
      reason: p ? '' : '今日无可行预案（空间不足或数据缺失）',
    }
  })
})

// ★★★ 2026-12-05（用户："我的池子增加状态筛选"）：三维度正交过滤
const filteredPoolRows = computed(() => {
  const k = poolKw.value.trim().toLowerCase()
  const rows = poolRows.value.filter((r) => {
    if (k && !(String(r.code).includes(k) || String(r.name || '').toLowerCase().includes(k))) return false
    // ① 持仓状态
    if (poolHold.value !== 'all') {
      const src = r.source || 'pool'
      if (poolHold.value === 'real' && !['holding', 'both'].includes(src)) return false
      if (poolHold.value === 'sim' && src !== 'sim') return false
      if (poolHold.value === 'both' && src !== 'both') return false
      if (poolHold.value === 'watch' && ['holding', 'sim', 'both'].includes(src)) return false
    }
    // ② 做T状态（与表格"状态"列口径完全一致）
    if (poolT.value !== 'all') {
      const st = !r.feasible ? 'infeasible'
        : r.buy_ok === false ? (Number(r.base_shares) > 0 ? 'lack' : 'nobase')
        : 'ready'
      if (st !== poolT.value) return false
    }
    // ③ 盈亏状态（仅对有成本、有现价的持仓行有意义）
    if (poolPnl.value !== 'all') {
      const cost = Number(r.cost || 0)
      const price = Number(r.price || 0)
      const hasCost = cost > 0 && Number(r.shares) > 0 && price > 0
      if (!hasCost) {
        if (poolPnl.value !== 'nocost') return false
      } else {
        const pnl = (price - cost) * Number(r.shares)
        const pct = (price / cost - 1) * 100
        if (poolPnl.value === 'win' && pnl <= 0) return false
        if (poolPnl.value === 'lose' && pnl >= 0) return false
        if (poolPnl.value === 'flat' && Math.abs(pct) >= 0.01) return false
        if (poolPnl.value === 'nocost') return false
      }
    }
    return true
  })
  return rows
})

const filteredMarket = computed(() => {
  const k = kw.value.trim()
  const sp = Number(minSpace.value) || 0
  const arr = marketPlans.value.filter((p) => {
    if (k && !(String(p.code).includes(k) || String(p.name || '').includes(k))) return false
    if (mkFilter.value === 'pool' && !poolCodes.value.has(p.code)) return false
    if (mkFilter.value === 'notpool' && poolCodes.value.has(p.code)) return false
    if (sp > 0 && Number(p.space_pct || 0) < sp) return false
    return true
  })
  // 排序：稳定副本，不改原数组
  const by = mkSort.value
  const sorters = {
    space_desc: (a, b) => (b.space_pct || 0) - (a.space_pct || 0),
    space_asc: (a, b) => (a.space_pct || 0) - (b.space_pct || 0),
    atr_desc: (a, b) => (b.space_atr_mult || 0) - (a.space_atr_mult || 0),
    chg_desc: (a, b) =>
      (quoteOf(b.code).change_pct || 0) - (quoteOf(a.code).change_pct || 0),
  }
  return arr.slice().sort(sorters[by] || sorters.space_desc)
})
const totalPages = computed(() => Math.max(1, Math.ceil(filteredMarket.value.length / pageSize)))
const pagedMarket = computed(() =>
  filteredMarket.value.slice(page.value * pageSize, (page.value + 1) * pageSize))
const inPoolCount = computed(() =>
  marketPlans.value.filter((p) => poolCodes.value.has(p.code)).length)
// ★ 2026-11-16（用户看着"今日可做 4 只"问"明天是不是只有粤高速"）：
//   `poolPlans` 是**预案可行**（有支撑阻力）的票，不等于**能下单**。
//   无底仓时 `buy_check` 会拒绝（A股 T+1：先买后卖卖的是原有底仓，
//   没有底仓那不是做T 是建仓）⇒ 两个数字差得很远（今天 4 vs 1）。
//   混在一起显示会让人以为"明天有 4 只机会"，必须分开说。
const canTradeCount = computed(() =>
  poolPlans.value.filter((p) => p.buy_ok === true).length)

function fmt(v) {
  if (v === null || v === undefined || v === '') return '—'
  const n = Number(v)
  return Number.isFinite(n) ? n.toFixed(2) : '—'
}

async function loadAll() {
  busy.value = true
  err.value = ''
  try {
    const [s, wp, mp, pl, sm] = await Promise.all([
      refreshSummary(),   // ★ P1：共享缓存（跨标签命中时零网络请求）
      getTTradePlans({ watch_only: true, limit: 200 }),
      getTTradePlans({ watch_only: false, limit: 500 }),
      getTTradePool(),
      // ★ 2026-11-16：模拟底仓（自动建仓的落点）——只用来展示"自动建仓是否开启"
      getTTradeSim(),
    ])
    simInfo.value = (sm && sm.data) || null
    summary.value = s || null
    poolPlans.value = ((wp && wp.data) || {}).data || []
    const mb = (mp && mp.data) || {}
    marketPlans.value = mb.data || []
    marketTotal.value = mb.total || marketPlans.value.length
    poolList.value = ((pl && pl.data) || {}).data || []
    page.value = 0
    // 实时行情：市场清单 + 池子，**一次合并请求**（只读后端内存缓存，上游 0 请求）
    const codes = [
      ...marketPlans.value.map((x) => x.code),
      ...poolList.value.map((x) => x.code),
    ]
    await loadQuotes(codes)
  } catch (e) {
    err.value = (e && e.message) || '加载失败'
  } finally {
    busy.value = false
  }
}

/** ★ 2026-11-19：立即自动选池（只替换 source='auto' 的行）。 */
const autoPicking = ref(false)
async function autoPick() {
  autoPicking.value = true
  err.value = ''
  notice.value = ''
  try {
    const { data } = await autoTTradePool()
    if (data && data.plan_date) {
      notice.value = `已按 ${data.plan_date} 预案自动挑选 ${(data.picked || []).length} 只`
        + `（排除持仓 ${data.excluded_held || 0} / 手动 ${data.excluded_manual || 0}）`
    } else {
      notice.value = (data && data.note) || '已执行'
    }
    await loadAll()
  } catch (e) {
    err.value = (e && e.message) || '自动选池失败'
  } finally {
    autoPicking.value = false
  }
}

async function rescan() {
  scanning.value = true
  err.value = ''
  try {
    await triggerTTradeScan()
    err.value = '后台扫描已启动（约 1~2 分钟），完成后刷新即可看到新预案'
  } catch (e) {
    err.value = (e && e.message) || '启动失败'
  } finally {
    scanning.value = false
  }
}

const pushTesting = ref(false)
const notice = ref('')
async function testPush() {
  pushTesting.value = true
  err.value = ''
  notice.value = ''
  try {
    const { data } = await testTTradePush()
    const ok = !!(data && data.success)
    const msg = (data && data.note) || (ok ? '已发送' : '未送达')
    if (ok) notice.value = msg
    else err.value = msg
  } catch (e) {
    err.value = (e && e.message) || '发送失败'
  } finally {
    pushTesting.value = false
  }
}

async function addFromMarket(p) {
  try {
    await addTTradePool([p.code], '做T 台手动加入')
    await loadAll()
  } catch (e) {
    err.value = (e && e.message) || '加入失败'
  }
}

/** ★ 用支撑位建「底仓建仓点」交易计划（走 user_trade_plans，复用既有买点提醒） */
async function makePlan(code) {
  err.value = ''
  notice.value = ''
  try {
    const { data } = await buildTTradePlan(code)
    const d = data || {}
    if (d.success) {
      notice.value = d.note
        || `已建立仓计划：买 ${d.buy_price} / 止损 ${d.stop_loss} / 目标 ${d.target}`
      err.value = ''
    } else {
      err.value = d.note || '建立仓计划失败'
    }
  } catch (e) {
    err.value = (e && e.message) || '建立仓计划失败'
  }
}

/** ★ 清除模拟底仓（价格到位后系统自动建的那笔，不是真实持仓）。 */
async function clearSim(code) {
  err.value = ''
  notice.value = ''
  try {
    await delTTradeSim(code)
    notice.value = `${code} 模拟底仓已清除`
    await loadAll()
  } catch (e) {
    err.value = (e && e.message) || '清除失败'
  }
}

async function removeFromPool(code) {
  try {
    await delTTradePool(code)
    await loadAll()
  } catch (e) {
    err.value = (e && e.message) || '移除失败'
  }
}

async function doExplain() {
  const c = explainCode.value.trim()
  if (!c) return
  explainBusy.value = true
  explainErr.value = ''
  try {
    const { data } = await getTTradeExplain(c)
    explain.value = (data && data.data) || data || null
  } catch (e) {
    explainErr.value = (e && e.message) || '查询失败'
    explain.value = null
  } finally {
    explainBusy.value = false
  }
}

// ── 历史成交：切到 tab 时懒加载（不拖慢首屏的 loadAll）──
// ★ 2026-11-22（审查补）：原实现只在 `!historyData` 时拉 ⇒ **拉过一次就再不刷新**。
//   但做T 是盘中持续产生的，切回来应该能看到新成交。
//   ⇒ 加 60s 节流：60 秒内切回来复用，超时才重拉（既不"永不更新"也不"每次切都打"）。
let _historyTs = 0
async function loadHistory() {
  historyBusy.value = true
  err.value = ''
  try {
    const { data } = await getTTradeHistory({ limit: 200 })
    historyData.value = data || null
    _historyTs = Date.now()
  } catch (e) {
    err.value = '历史成交加载失败：' + (e.response?.data?.detail || e.message)
    historyData.value = null      // 失败清空 ⇒ 下次切回会重试
  } finally {
    historyBusy.value = false
  }
}

// ── 影子榜（只读）─────────────────────────────────────────────────────────
function fmtSigned(v) {
  const n = Number(v || 0)
  return (n > 0 ? '+' : '') + n.toFixed(2)
}
function pnlCls(v) {
  const n = Number(v || 0)
  if (!Number.isFinite(n) || n === 0) return 'text-muted'
  return n > 0 ? 'text-rose-300' : 'text-emerald-300'
}
function closeReasonLabel(r) {
  const m = { target: '达目标', stop: '破止损', manual: '手动平仓', expire: '过期' }
  return m[r] || r || '—'
}
let _shadowTs = 0
async function loadShadow() {
  shadowBusy.value = true
  err.value = ''
  try {
    const { data } = await getTTradeShadow()
    shadowData.value = data || null
    _shadowTs = Date.now()
  } catch (e) {
    err.value = '影子榜加载失败：' + (e.response?.data?.detail || e.message)
    shadowData.value = null      // 失败清空 ⇒ 下次切回会重试
  } finally {
    shadowBusy.value = false
  }
}

// ── 底仓绩效复核看板（★ 2026-12-27 P0）──────────────────────────────────
const perfData = ref(null)
const perfBusy = ref(false)
const stopShadow = ref(null)
const perfRules = computed(() => (perfData.value && perfData.value.rules) || {})
const stopTransCn = {
  stop_to_target: '止损→目标(救回)',
  target_to_stop: '目标→止损(误杀)',
  stop_to_open: '止损→未了结',
  target_to_open: '目标→未了结',
  stop_to_stop: '止损→止损',
  target_to_target: '目标→目标',
}
const stopShadowRows = computed(() => {
  const d = stopShadow.value
  if (!d || !d.variants) return []
  const keys = Object.keys(d.variants)
  const order = (d.mults || keys).map((m) => String(Number(m)))
  const out = []
  order.forEach((k) => {
    const v = d.variants[k]
    if (!v) return
    const trans = Object.entries(v.transitions || {})
      .filter(([tk]) => tk !== 'stop_to_stop' && tk !== 'target_to_target')
      .map(([tk, n]) => `${stopTransCn[tk] || tk} ${n}`)
      .join(' · ')
    out.push({
      key: k,
      label: k === '0.5' ? '0.5×ATR（现行）' : `${k}×ATR`,
      closed_n: v.closed_n, open_n: v.open_n, stop_n: v.stop_n, target_n: v.target_n,
      win_rate: v.win_rate, avg_net_pct: v.avg_net_pct,
      avg_net_pct_all: v.avg_net_pct_all, net_pnl: v.net_pnl,
      delta_avg_net_pct: v.delta_avg_net_pct,
      ci_low: (v.ci_net || {}).ci_low, ci_high: (v.ci_net || {}).ci_high,
      trans_text: trans,
    })
  })
  return out
})
const perfExp = computed(() => ({
  experiments: (perfData.value && perfData.value.experiments) || [],
}))
const expMetricCn = {
  net_expectation: '扣费净期望(%)',
  win_rate: '胜率(%)',
  gross_expectation: '毛笔均收益(%)',
  cluster_ci_low: '聚类CI下沿(%)',
  total_net_pnl: '扣费净盈亏(元)',
  pl_ratio: '净盈亏比',
}
const expForm = ref({
  name: '', variable: '', metric: 'net_expectation',
  target_value: '', min_n: 40, deadline: '', scope: 'oos', hypothesis: '',
})
const expBusy = ref(false)
const expErr = ref('')

function sliceLabel(secKey, gKey) {
  const fixed = {
    'by_oos.pre_oos': '历史（< OOS 起点）',
    'by_oos.oos': '样本外 OOS',
    'by_scale.small_300': `≤${perfRules.value.small_shares_max || 300} 股（旧）`,
    'by_scale.large_gt300': `>${perfRules.value.small_shares_max || 300} 股（补大后）`,
    'by_rule.v1_space_ratio': 'v1 空间×ratio',
    'by_rule.v2_ratio_space_flow': 'v2 ratio/space+资金',
    'by_rule.v3_big_position': 'v3 同选股+补大',
  }
  return fixed[secKey + '.' + gKey] || gKey
}

const perfSlices = computed(() => {
  const d = perfData.value
  if (!d || !d.slices) return []
  const defs = [
    ['by_oos', '样本外 / 历史（OOS 起点见上）'],
    ['by_scale', '规模口径（旧 300 股 vs 补大后）'],
    ['by_rule', '规则版本'],
    ['by_month', '开仓月份'],
    ['by_regime', '开仓日市况（market_regime_history）'],
  ]
  return defs.map(([key, title]) => {
    const obj = (d.slices || {})[key] || {}
    return {
      key, title,
      groups: Object.entries(obj).map(([gk, m]) => ({
        key: gk,
        label: sliceLabel(key, gk),
        n: m.n,
        win_rate: m.win_rate,
        avg_net_pct: m.avg_net_pct,
        net_pnl: m.net_pnl,
        ci_low: (m.ci_net || {}).ci_low,
        ci_high: (m.ci_net || {}).ci_high,
        clusters: (m.ci_net || {}).clusters || 0,
      })),
    }
  })
})

let _perfTs = 0
async function loadPerf() {
  perfBusy.value = true
  try {
    const { data } = await getTTradePerf()
    perfData.value = data || null
    _perfTs = Date.now()
  } catch (e) {
    err.value = '底仓绩效加载失败：' + ((e.response && e.response.data && e.response.data.detail) || e.message)
    perfData.value = null
  } finally {
    perfBusy.value = false
  }
  // 止损宽度影子（独立接口；失败不影响主看板）
  try {
    const sw = await getTTradeStopShadow()
    stopShadow.value = (sw && sw.data) || null
  } catch (e) {
    stopShadow.value = null
  }
}

async function submitExperiment() {
  expErr.value = ''
  const f = expForm.value
  if (!f.name.trim()) { expErr.value = '请填实验名'; return }
  if (f.target_value === '' || f.target_value == null) { expErr.value = '请填达标线'; return }
  expBusy.value = true
  try {
    const payload = {
      name: f.name.trim(),
      variable: f.variable.trim(),
      hypothesis: f.hypothesis.trim(),
      metric: f.metric,
      target_value: Number(f.target_value),
      min_n: Number(f.min_n || 40),
      deadline: f.deadline || undefined,
      scope: f.scope,
    }
    await createTTradePerfExperiment(payload)
    expForm.value = {
      name: '', variable: '', metric: 'net_expectation',
      target_value: '', min_n: 40, deadline: '', scope: 'oos', hypothesis: '',
    }
    await loadPerf()
  } catch (e) {
    expErr.value = (e.response && e.response.data && e.response.data.detail)
      || e.message || '预登记失败'
  } finally {
    expBusy.value = false
  }
}

watch(tab, (v) => {
  if (v === 'history') {
    if (historyData.value && Date.now() - _historyTs < 60000) return
    loadHistory()
    return
  }
  if (v === 'shadow') {
    if (shadowData.value && Date.now() - _shadowTs < 60000) return
    loadShadow()
    return
  }
  if (v === 'perf') {
    if (perfData.value && Date.now() - _perfTs < 60000) return
    loadPerf()
  }
})

onMounted(() => {
  loadAll()
  if (tab.value === 'perf') loadPerf()
})
</script>
