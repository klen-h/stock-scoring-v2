<template>
  <div class="fade-in space-y-4" v-if="loaded">
    <!-- ① 头部卡片：行情 + 关键结论徽章（信号/健康度/消息面 一眼看全） -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center gap-3 flex-wrap">
        <span class="text-2xl font-bold">{{ stockInfo.name || code }}</span>
        <span class="text-muted font-mono text-sm">{{ code }}</span>
        <span v-if="scoreData.total_score" class="px-2.5 py-0.5 rounded-full text-xs font-bold"
          :class="scoreColorClass">
          {{ scoreData.signal }} {{ scoreData.total_score }}
        </span>
        <span v-if="scoreData.trend_health?.verdict" class="px-2 py-0.5 rounded-full text-xs font-bold"
          :class="healthVerdictClass(scoreData.trend_health.verdict)">
          {{ scoreData.trend_health.verdict }} {{ scoreData.trend_health.score }}/5
        </span>
        <span v-if="newsData" class="px-2 py-0.5 rounded-full text-xs font-bold" :class="newsLevelClass">
          消息 {{ newsData.level_text }} {{ newsData.score > 0 ? '+' : '' }}{{ newsData.score }}
        </span>
      </div>
      <!-- 上下布局：上一行大字号现价/涨跌，下一行全宽行情字段（左右并排时字段被挤得很窄） -->
      <div class="mt-3 space-y-3">
        <div class="flex items-end gap-4 flex-wrap">
          <span class="text-4xl md:text-5xl font-bold leading-none tabular-nums"
            :class="stockInfo.change_pct >= 0 ? 'text-rise' : 'text-fall'">{{ stockInfo.price }}</span>
          <div class="flex items-end gap-3">
            <span class="text-xl md:text-2xl font-semibold leading-none tabular-nums"
              :class="stockInfo.change_pct >= 0 ? 'text-rise' : 'text-fall'">
              {{ stockInfo.change_amt >= 0 ? '+' : '' }}{{ stockInfo.change_amt }}
            </span>
            <span class="text-lg md:text-xl font-bold leading-none tabular-nums px-2.5 py-1.5 rounded-md"
              :class="stockInfo.change_pct >= 0 ? 'text-rise bg-rise/10' : 'text-fall bg-fall/10'">
              {{ stockInfo.change_pct >= 0 ? '+' : '' }}{{ stockInfo.change_pct }}%
            </span>
          </div>
        </div>
        <!-- 行情字段：标签与数值上下分离，数值用等宽数字对齐，价格类按昨收着色 -->
        <div class="grid grid-cols-4 md:grid-cols-8 gap-2">
          <div v-for="q in quoteFields" :key="q.label"
            class="px-3 py-2 rounded-md bg-bg/60 border border-border/40">
            <div class="text-xs text-muted leading-none mb-2">{{ q.label }}</div>
            <div class="font-mono tabular-nums text-base font-semibold leading-none" :class="q.color">{{ q.value }}</div>
          </div>
        </div>
      </div>
    </div>

    <!-- ★★★ 2026-12-05（P0-1，信息架构优化）：**交易操作条**
         详情页此前是「信息终点」——所有交易页都跳到这里，这里却没有任何反向操作
         ⇒ 用户想建计划/加池/录模拟盘，必须再切回对应菜单。
         ⇒ 在头部卡片下方常驻三个动作，复用与战法页同一套 API/口径。
         ⚠️ 只做**幂等或显式确认**的动作：加池幂等、模拟盘是用户明确点击、
            交易计划用当前价+支撑/阻力预填（状态 waiting，之后可在计划页改）。 -->
    <div class="bg-card border border-border rounded-lg p-3 flex items-center gap-2 flex-wrap">
      <span class="text-sm font-bold text-muted shrink-0">交易操作</span>
      <span class="text-[11px] text-muted opacity-70 shrink-0">基于 {{ code }} 当前行情</span>
      <div class="ml-auto flex items-center gap-2 flex-wrap">
        <button type="button" @click="actAddPlan"
          class="px-2.5 py-1 rounded text-xs border border-accent/40 text-accent hover:bg-accent/10 transition-colors"
          title="用当前价/支撑/阻力预填，创建一张 waiting 状态的交易计划（可在计划页修改）">
          + 交易计划
        </button>
        <button type="button" @click="actAddPool"
          class="px-2.5 py-1 rounded text-xs border border-violet-400/40 text-violet-300 hover:bg-violet-400/10 transition-colors"
          title="加入做T池（幂等，重复点击不会重复加）">
          + 做T池
        </button>
        <button type="button" @click="actIngestPaper"
          class="px-2.5 py-1 rounded text-xs border border-amber-400/40 text-amber-300 hover:bg-amber-400/10 transition-colors"
          title="录入模拟盘（纸面交易，不会真实下单）">
          + 模拟盘
        </button>
      </div>
    </div>

    <!-- ② 关键价位（支撑/阻力）：买卖决策的核心参考，提到页签之上常驻，
         不再藏在 K 线页签里——看评分时同样需要对照价位 -->
    <div v-if="supportResistance?.levels?.length" class="bg-card border border-border rounded-lg p-3">
      <div class="flex items-center gap-x-4 gap-y-3 flex-wrap">
        <span class="text-sm font-bold text-muted shrink-0">关键价位</span>
        <!-- ★★★ 2026-12-06（H3）：**口径标识** —— 站内 4 处都叫"支撑/阻力"但定义不同
             （本页=策略多档位 / 持仓页=箱体上下沿 / 盯盘=阻力昨收 / 做T台=预案位），
             不标出来源用户会当成同一个价位。hover 看完整说明。 -->
        <span class="px-1.5 py-0.5 rounded text-[10px] border shrink-0"
              :class="levelSourceCls('strategy')" :title="LEVEL_SOURCE.strategy.desc">
          {{ LEVEL_SOURCE.strategy.short }}
        </span>

        <!-- 阻力位（由近及远） -->
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-xs text-muted shrink-0">阻力</span>
          <span v-for="lv in resistanceLevels" :key="'r' + lv.price"
            class="px-2 py-1 rounded text-sm font-semibold font-mono tabular-nums bg-red-500/10 text-red-400 border border-red-500/25"
            :title="`触及 ${lv.touches} 次 · ${strengthText(lv.strength)}`">
            {{ lv.price }}
          </span>
          <span v-if="!resistanceLevels.length" class="text-sm text-muted">-</span>
        </div>

        <!-- 当前价格在区间中的位置 -->
        <div class="flex items-center gap-2 shrink-0" title="当前价在区间中的相对位置">
          <div class="w-24 h-2 rounded-full overflow-hidden" style="background:#21262d">
            <div class="h-full rounded-full transition-all"
              :style="{ width: supportResistance.position_pct + '%', background: srBarBg }"></div>
          </div>
          <span class="text-sm font-bold font-mono tabular-nums" :style="{ color: srBarBg }">{{ supportResistance.position_pct }}%</span>
        </div>

        <!-- RSI 一句话（2026-10-25 用户：K线 tab 的大卡简化至此） -->
        <span v-if="rsiSignals" class="text-xs shrink-0" title="相对强弱指标（14 日）；>70 超买 / <30 超卖">
          RSI <b class="font-mono" :class="rsiColor">{{ rsiSignals.current_rsi }}</b>
          <span :class="rsiColor">· {{ rsiZoneText }}</span>
        </span>

        <!-- 支撑位（由近及远） -->
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-xs text-muted shrink-0">支撑</span>
          <span v-for="lv in supportLevels" :key="'s' + lv.price"
            class="px-2 py-1 rounded text-sm font-semibold font-mono tabular-nums bg-emerald-500/10 text-emerald-400 border border-emerald-500/25"
            :title="`触及 ${lv.touches} 次 · ${strengthText(lv.strength)}`">
            {{ lv.price }}
          </span>
          <span v-if="!supportLevels.length" class="text-sm text-muted">-</span>
        </div>

        <!-- 建议：按措辞判定风险/机会/观察，用着重色突出（风险优先匹配） -->
        <span v-if="supportResistance.suggestion"
          class="text-xs font-semibold leading-snug px-2.5 py-1.5 rounded-md border basis-full lg:basis-auto lg:ml-auto"
          :class="suggestionToneClass">
          {{ supportResistance.suggestion }}
        </span>
      </div>
    </div>

    <!-- ③ 页签：详情按维度收纳，默认只展开评分，页面不再无限拉长 -->
    <div class="flex gap-2 flex-wrap">
      <button v-for="t in tabs" :key="t.key" @click="activeTab = t.key"
        :class="activeTab === t.key ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
        class="px-3 py-1 rounded text-xs transition-colors">
        {{ t.label }}
      </button>
    </div>

    <!-- ③ 评分页签：左 = 综合评分 + 趋势健康度，右 = 消息面情绪 -->
    <div v-if="activeTab === 'score'" class="grid grid-cols-1 lg:grid-cols-3 gap-4">
      <!-- 左列（2/3）：综合评分 + 维度明细 + 因素标签 + 趋势健康度（合并一张卡） -->
      <div v-if="scoreData.total_score || scoreData.trend_health?.verdict"
        class="lg:col-span-2 bg-card border border-border rounded-lg p-5">
      <template v-if="scoreData.total_score">
        <div class="flex items-center justify-between mb-4">
          <h3 class="text-sm font-semibold">多因子综合评分</h3>
          <!-- ★ 2026-10-25（B）：精算榜定位——回答"这只股在榜单什么位置/为什么没有快照" -->
          <span v-if="scoreData.rank_context?.covered" class="text-xs text-muted"
                title="每日盘后全量精算榜（前 1000）中的最新名次">
            精算榜第 {{ scoreData.rank_context.rank_pos }}/{{ scoreData.rank_context.pool_total }} 名
            <span class="text-muted/60">({{ scoreData.rank_context.date }})</span>
          </span>
          <span v-else-if="scoreData.rank_context?.cutoff_score" class="text-xs text-amber-400/80"
                title="该股评分低于精算榜第 1000 名的门槛分——不在快照覆盖内">
            不在精算榜前 1000（门槛 {{ scoreData.rank_context.cutoff_score }} 分）
          </span>
          <span v-if="scoreData.defensive_attr" class="text-xs px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300 cursor-help"
                :title="scoreData.defensive_attr">防御属性</span>
          <span v-else class="text-xs text-muted">技术面40% + 资金面25% + 基本面35%</span>
        </div>

        <div class="flex items-center gap-6">
          <!-- 左侧：总分圆环 -->
          <div class="flex-shrink-0 relative w-28 h-28">
            <svg class="w-28 h-28 -rotate-90" viewBox="0 0 120 120">
              <circle cx="60" cy="60" r="52" fill="none" stroke="#21262d" stroke-width="8"/>
              <circle cx="60" cy="60" r="52" fill="none" :stroke="scoreRingColor" stroke-width="8"
                stroke-linecap="round"
                :stroke-dasharray="2 * Math.PI * 52"
                :stroke-dashoffset="2 * Math.PI * 52 * (1 - scoreData.total_score / 100)"/>
            </svg>
            <div class="absolute inset-0 flex flex-col items-center justify-center">
              <span class="text-2xl font-bold" :class="scoreTextColor">{{ scoreData.total_score }}</span>
              <span class="text-xs text-muted">综合分</span>
            </div>
          </div>

          <!-- 右侧：维度条 -->
          <div class="flex-1 space-y-3">
            <div v-for="dim in scoreData.dimensions" :key="dim.name">
              <div class="flex justify-between text-xs mb-1">
                <span class="text-gray-300">{{ dim.name }}</span>
                <span :class="dimScoreColor(dim.score)">{{ dim.score }}<span class="text-muted"> / 100</span></span>
              </div>
              <div class="h-2 bg-bg rounded-full overflow-hidden">
                <div class="h-full rounded-full transition-all duration-500" :class="dimBarColor(dim.score)"
                  :style="{ width: dim.score + '%' }"></div>
              </div>
              <!-- 子项展开 -->
              <div v-if="dim.details && showDetails" class="mt-1 grid grid-cols-2 gap-x-4 gap-y-0.5 text-[11px] text-muted pl-2">
                <div v-for="(val, key) in dim.details" :key="key" class="flex justify-between">
                  <span>{{ key }}</span>
                  <span :class="val.分值 >= 70 ? 'text-emerald-400' : val.分值 <= 35 ? 'text-red-400' : ''">
                    {{ val.分值 }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 因素标签 -->
        <div class="mt-4 flex flex-wrap gap-2">
          <span v-for="f in scoreData.factors_up" :key="'u'+f"
            class="px-2 py-0.5 rounded text-xs bg-emerald-500/15 text-emerald-400 border border-emerald-500/20">
            + {{ f }}
          </span>
          <span v-for="f in scoreData.factors_down" :key="'d'+f"
            class="px-2 py-0.5 rounded text-xs bg-red-500/15 text-red-400 border border-red-500/20">
            - {{ f }}
          </span>
        </div>

        <!-- 摘要 -->
        <p v-if="scoreData.summary" class="mt-3 text-xs text-muted leading-relaxed">{{ scoreData.summary }}</p>
      </template>

      <!-- 趋势健康度诊断（与评分同属"结论"，合并进本卡） -->
      <div v-if="scoreData.trend_health?.verdict" class="mt-4 pt-4 border-t border-border">
        <div class="flex items-center justify-between mb-3">
          <h3 class="text-sm font-semibold">趋势健康度诊断</h3>
          <span class="px-2.5 py-0.5 rounded-full text-xs font-bold"
            :class="healthVerdictClass(scoreData.trend_health.verdict)">
            {{ scoreData.trend_health.verdict }} {{ scoreData.trend_health.score }}/5
          </span>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-5 gap-2">
          <div v-for="d in scoreData.trend_health.details" :key="d.dim"
            class="px-3 py-2 rounded-lg text-xs"
            :class="d.healthy ? 'bg-emerald-500/10 border border-emerald-500/20' : 'bg-red-500/10 border border-red-500/20'">
            <div class="flex items-center gap-1.5 mb-1">
              <span class="w-2 h-2 rounded-full" :class="d.healthy ? 'bg-emerald-400' : 'bg-red-400'"></span>
              <span class="font-semibold" :class="d.healthy ? 'text-emerald-400' : 'text-red-400'">{{ d.dim }}</span>
            </div>
            <div class="text-muted leading-tight">{{ d.desc }}</div>
          </div>
        </div>
        <div class="mt-3 text-[11px] text-muted">
          ≥4/5 趋势健康，历史同类回调多为洗盘；≤2/5 趋势恶化，真跌风险高（观察结论，处置自行决定）
        </div>
      </div>

      <!-- 主力行为（筹码结构 × 资金流组合信号，全池截面回测验证） -->
      <!-- ★ 2026-10-11（P1）：一页纸诊断 = 既有结构化事实的**聚合表述**（不是新信号、不是投资建议）。
           纪律：① 事实永远先渲染（AI 只是补充，未配置/失败/越界时自动降级为纯事实）；
                 ② 每条依据可追溯（标签 + 值 + 来源 + 数据日期）；③ 缺失事实如实披露；
                 ④ 底部固定展示**各信号的检验状态**与免责声明（后端下发，前端不自行推导）。 -->
      <div v-if="scoreData.mainforce" class="mt-4 pt-4 border-t border-border">
        <div class="flex items-center justify-between mb-3">
          <h3 class="text-sm font-semibold">主力行为</h3>
          <div class="flex items-center gap-2">
            <span v-if="scoreData.mainforce.phase_cn"
              class="px-2.5 py-0.5 rounded-full text-xs font-bold bg-white/5 text-muted">
              {{ scoreData.mainforce.phase_cn }}段
            </span>
            <span v-if="scoreData.mainforce.signal_cn"
              class="px-2.5 py-0.5 rounded-full text-xs font-bold"
              :class="scoreData.mainforce.signal === 'distribution' ? 'bg-red-500/20 text-red-400' : 'bg-emerald-500/20 text-emerald-400'">
              {{ scoreData.mainforce.signal_cn }}
            </span>
            <!-- ★ 2026-10-10（P1-2）：连续主力净流入分档（原孤儿字段 `flow_consec`——
                 后端算了但既不落表也无消费方）。文案**一律用后端 `flow_consec_cn`**
                 （后端只分档不报精确天数：该值受日批读取窗口封顶，见 mainforce/state.py 注释）。
                 配色语义与「5日主力净流入」一致（红=净流入）。 -->
            <span v-if="scoreData.mainforce.flow_consec_cn"
              class="px-2.5 py-0.5 rounded-full text-xs font-bold cursor-help"
              :class="(CONSEC_STYLE[scoreData.mainforce.flow_consec_tier] || {}).cls || 'bg-red-500/20 text-red-400'"
              :title="(CONSEC_STYLE[scoreData.mainforce.flow_consec_tier] || {}).tip || ''">
              {{ scoreData.mainforce.flow_consec_cn }}
            </span>
            <!-- ★ 2026-10-11：龙虎榜标签升级为「**风险/回避**」形态（用户："先做 1"）——
                 依据 = 预登记脚本 `lhb_edge_check.py` 的 **v2 定案（PASS）**：样本 7,428 条、
                 覆盖率 95.4%、四档单调；**信息主要在空头侧**（大额净卖后 T+5 −3.76%、
                 胜率 32.3% vs 大额净买 +0.53%/44.9%）⇒ 脚本头明写「不宜当买入信号」。
                 ⇒ 风险标签**只在"最近一次上榜为 大额净卖"时**出现
                    （十几天前的事件早已过期，不可拿来警示当下）。
                 ⇒ 文案与依据**一律用后端下发**（`lhb.risk_cn`/`risk_why`/`summary_cn` =
                    唯一事实源，前端不自行推导方向性结论；同 consec 标签的做法）。
                 ⚠️ 仍是**纯展示，不进决策链**（不改分/不排序/不进闸门）。 -->
            <span v-if="scoreData.lhb && scoreData.lhb.risk"
              class="px-2.5 py-0.5 rounded-full text-xs font-bold cursor-help bg-amber-500/20 text-amber-400"
              :title="scoreData.lhb.risk_why || ''">
              {{ scoreData.lhb.risk_cn }}
            </span>
            <span v-else-if="scoreData.lhb && scoreData.lhb.n"
              class="px-2.5 py-0.5 rounded-full text-xs font-bold cursor-help bg-white/5 text-muted"
              :title="(scoreData.lhb.summary_cn || '') + '。展示口径，不进评分/排序/闸门。'">
              龙虎榜 {{ scoreData.lhb.n }} 次
            </span>
          </div>
        </div>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">
          <div class="px-3 py-2 rounded-lg bg-white/5">
            <div class="text-muted mb-1">获利盘</div>
            <div class="font-mono font-bold"
              :class="(scoreData.mainforce.chip?.winner_ratio ?? 0) > 0.7 ? 'text-red-400' : (scoreData.mainforce.chip?.winner_ratio ?? 0) < 0.3 ? 'text-emerald-400' : ''">
              {{ ((scoreData.mainforce.chip?.winner_ratio ?? 0) * 100).toFixed(0) }}%
            </div>
          </div>
          <div class="px-3 py-2 rounded-lg bg-white/5">
            <div class="text-muted mb-1">筹码位置</div>
            <div class="font-mono font-bold"
              :class="(scoreData.mainforce.chip?.price_pos ?? 0) > 0.75 ? 'text-red-400' : (scoreData.mainforce.chip?.price_pos ?? 0) < 0.35 ? 'text-emerald-400' : ''">
              {{ ((scoreData.mainforce.chip?.price_pos ?? 0) * 100).toFixed(0) }}%
            </div>
          </div>
          <div class="px-3 py-2 rounded-lg bg-white/5">
            <div class="text-muted mb-1">筹码集中度</div>
            <div class="font-mono font-bold">{{ ((scoreData.mainforce.chip?.concentration ?? 0) * 100).toFixed(0) }}%</div>
          </div>
          <div class="px-3 py-2 rounded-lg bg-white/5">
            <div class="text-muted mb-1">5日主力净流入</div>
            <div class="font-mono font-bold"
              :class="(scoreData.mainforce.flow5_amt_yuan ?? 0) > 0 ? 'text-red-400' : 'text-emerald-400'">
              {{ scoreData.mainforce.flow5_amt_yuan != null ? formatSignedAmt(scoreData.mainforce.flow5_amt_yuan) : '-' }}
            </div>
            <div class="text-[10px] text-muted mt-0.5">
              占额累计 {{ scoreData.mainforce.flow5_amt != null ? (scoreData.mainforce.flow5_amt > 0 ? '+' : '') + scoreData.mainforce.flow5_amt : '-' }}
            </div>
          </div>
        </div>
        <p v-if="scoreData.mainforce.reason" class="mt-2 text-[11px] text-muted leading-relaxed">
          {{ scoreData.mainforce.reason }}
        </p>
        <div class="mt-2 text-[11px] text-muted">
          高位高获利+主力流出 = 出货嫌疑（回测 10 日 -3.8pt）；低位筹码密集+主力净流入 = 吸筹区（10 日 +0.7pt）。均值成本 {{ scoreData.mainforce.chip?.avg_cost ?? '-' }}
        </div>

        <!-- ★ 2026-09-17 买入条件就绪（**状态展示，非买入信号**：不参与排序、不改总分）
             语义 = 「准备好了吗 / 还没到出手时候」—— 对应北极星「识别状态、不猜时点、
             不抢跑未发生的节奏」。就绪度口径由后端 trade_gate.summarize 唯一负责，此处只渲染。 -->
        <div v-if="scoreData.gate" class="mt-3 pt-3 border-t border-border/60">
          <div class="flex items-center justify-between mb-2">
            <span class="text-[11px] text-muted">买入条件就绪 · 状态展示（非买入信号）</span>
            <span class="px-2 py-0.5 rounded text-xs font-bold"
              :class="scoreData.gate.ready === 3 ? 'bg-emerald-500/20 text-emerald-400' :
                     scoreData.gate.ready === 2 ? 'bg-amber-500/20 text-amber-400' : 'bg-white/5 text-muted'">
              {{ scoreData.gate.ready }}/{{ scoreData.gate.total }} · {{ scoreData.gate.label }}
            </span>
          </div>
          <div class="flex flex-wrap gap-1.5">
            <span v-for="it in scoreData.gate.items" :key="it.key"
              class="px-2 py-1 rounded text-[11px]"
              :class="it.ok ? 'bg-emerald-500/10 text-emerald-400' : 'bg-white/5 text-muted'">
              {{ it.ok ? '✓' : '✗' }} {{ it.key }}·{{ it.label }}
            </span>
          </div>
          <div class="mt-2 text-[11px] text-muted leading-relaxed">
            {{ scoreData.gate.hint }}
            <span v-if="scoreData.gate.position_label" class="ml-1 px-1.5 py-0.5 rounded bg-white/5">
              建议仓位口径 {{ scoreData.gate.position_pct }}%（{{ scoreData.gate.position_label }}）
            </span>
          </div>
        </div>
      </div>

      <!-- ★★ 2026-10-08（P3）：单股异动 LLM 分析 —— 判读 拉高出货 / 诱多上套 / 真实突破
           交互纪律（与工作台「系统自洽性审查」同一套，且有前车之鉴）：
             · **默认折叠 ⇒ 不请求**（避免开页面就烧 LLM）
             · 展开时才请求：后端 30 分钟复用窗口内免费；「重新分析」才真消耗 1 次
             · 折叠标题上**主动标出异动标签**（来自轻量闸门接口，不烧 LLM）——
               这是用户原话"项目察觉不到"的正解：页面先察觉，再由人决定要不要深看
             · ⚠️ 成本提示必须**如实**：命中缓存才免费，否则会调一次 LLM（不能写成"一定免费"） -->
      <div class="mt-4 pt-4 border-t border-border">
        <button type="button" class="text-sm font-semibold flex items-center gap-1.5 flex-wrap hover:text-accent"
                @click="toggleAnomaly"
                :title="anomalyOpen ? '点击收起' : '点击展开。30 分钟内已分析过 ⇒ 读缓存（免费）；否则会调用一次 LLM（约十几秒）'">
          <span class="text-[10px] text-muted">{{ anomalyOpen ? '▼' : '▶' }}</span>
          异动分析（LLM）
          <span v-for="t in anomalyTags" :key="t"
                class="px-1.5 py-0.5 rounded text-[10px] font-normal"
                :class="t.includes('涨') ? 'bg-red-500/20 text-red-400' :
                       t.includes('跌') ? 'bg-emerald-500/20 text-emerald-400' :
                       'bg-amber-500/20 text-amber-400'">{{ t }}</span>
        </button>

        <template v-if="anomalyOpen">
          <div class="flex items-center gap-2 mt-2 flex-wrap">
            <span class="text-[10px] text-muted">
              {{ anomalyTags.length ? '此刻命中系统异动规则' : '此刻未命中异动规则（仍可手动分析）' }}
            </span>
            <button class="ml-auto px-2 py-0.5 rounded text-[11px] border border-border transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                    :class="anomalyLoading ? 'text-muted' : 'text-accent hover:border-accent/50'"
                    :disabled="anomalyLoading"
                    title="强制重算。⚠️ 消耗 1 次 LLM 调用（同步，约十几秒）。30 分钟内正常只需读缓存。"
                    @click="loadAnomaly(true)">
              {{ anomalyLoading ? '分析中…' : (anomaly.conclusion ? '重新分析' : '开始分析') }}
            </button>
          </div>

          <div v-if="anomaly.error" class="mt-2 text-xs text-amber-400 leading-relaxed">{{ anomaly.error }}</div>

          <template v-else-if="anomaly.conclusion">
            <div class="mt-2 flex items-center gap-2 flex-wrap">
              <span class="px-2 py-0.5 rounded text-xs font-bold" :class="conclusionCls">{{ anomaly.conclusion }}</span>
              <span class="px-2 py-0.5 rounded text-[11px]" :class="confidenceCls">置信度 {{ anomaly.confidence }}</span>
              <span class="text-[10px] text-muted">
                分析于 {{ (anomaly.as_of || '').slice(5, 16).replace('T', ' ') }}
                <template v-if="anomaly.cached"> · 复用缓存{{ anomaly.cached_age_min != null ? '（' + anomaly.cached_age_min + ' 分钟前）' : '' }}</template>
                <template v-if="anomaly.items_used"> · 基于 {{ anomaly.items_used }} 项数据</template>
                <template v-if="anomaly.from_snapshot"> · 数据为收盘快照</template>
              </span>
            </div>

            <div class="grid grid-cols-1 md:grid-cols-2 gap-2 mt-2">
              <div class="px-3 py-2 rounded-lg bg-white/5">
                <div class="text-[11px] text-muted mb-1">支持证据</div>
                <ul class="space-y-0.5">
                  <li v-for="(x, i) in (anomaly.support || [])" :key="'s' + i" class="text-[11px] leading-snug">· {{ x }}</li>
                  <li v-if="!(anomaly.support || []).length" class="text-[11px] text-muted">-</li>
                </ul>
              </div>
              <div class="px-3 py-2 rounded-lg bg-white/5">
                <div class="text-[11px] text-muted mb-1">反对证据</div>
                <ul class="space-y-0.5">
                  <li v-for="(x, i) in (anomaly.against || [])" :key="'a' + i" class="text-[11px] leading-snug">· {{ x }}</li>
                  <li v-if="!(anomaly.against || []).length" class="text-[11px] text-muted">-</li>
                </ul>
              </div>
            </div>

            <!-- ★ 2026-10-24（用户："异动分析增加历史快讯数据库检索"）：
                 命中条目以 `[n]` 编号喂给 LLM，并在此**原文展示**（可核对，不是 LLM 转述）。
                 0 命中也如实说明，避免让人以为"有历史依据"。 -->
            <div v-if="(anomaly.news_evidence || []).length"
                 class="mt-2 px-3 py-2 rounded-lg bg-white/5">
              <div class="flex items-center gap-2 mb-1 flex-wrap">
                <span class="text-[11px] text-muted">历史快讯依据</span>
                <span class="text-[10px] text-muted/70">
                  数据库检索 · {{ anomaly.news_query?.days || 90 }} 天窗口 · 命中
                  {{ anomaly.news_evidence.length }} 条
                  <template v-if="anomaly.news_query?.keywords?.length">
                    · 关键词 {{ anomaly.news_query.keywords.slice(0, 4).join('/') }}
                  </template>
                </span>
              </div>
              <ul class="space-y-1">
                <li v-for="(n, i) in anomaly.news_evidence" :key="n.id || i"
                    class="text-[11px] leading-snug">
                  <span class="text-muted font-mono">[{{ i + 1 }}]</span>
                  <span class="font-mono text-[10px] text-muted">{{ (n.time || '').slice(5, 16) }}</span>
                  <span class="px-1 rounded text-[10px] ml-1" :class="newsClusterCls(n.cluster)">{{ n.cluster }}</span>
                  <span class="ml-1 text-gray-300">{{ n.text }}</span>
                  <span class="text-[10px] text-muted/70">（{{ (n.match || []).join('、') }}）</span>
                </li>
              </ul>
              <div class="text-[10px] text-muted/70 mt-1">
                历史快讯仅作背景对照，不替代本次盘口与资金数据。
              </div>
            </div>
            <div v-else-if="anomaly.news_query" class="mt-2 text-[10px] text-muted leading-relaxed">
              未检索到相关历史快讯（{{ anomaly.news_query.days || 90 }} 天窗口）——
              本结论仅基于本次盘口与资金数据，未使用历史事件。
            </div>

            <div class="mt-2 flex flex-wrap items-center gap-3 text-[11px]">
              <span v-if="anomaly.watch_levels?.resistance" class="text-muted">上方观察位
                <span class="font-mono text-gray-200">{{ anomaly.watch_levels.resistance }}</span></span>
              <span v-if="anomaly.watch_levels?.support" class="text-muted">下方观察位
                <span class="font-mono text-gray-200">{{ anomaly.watch_levels.support }}</span></span>
            </div>
            <div v-if="anomaly.risk" class="mt-1 text-[11px] text-amber-400/90 leading-relaxed">
              风险提示：{{ anomaly.risk }}
            </div>

            <!-- 护栏可见化：结论与证据矛盾 / 缺失维度（后端算的，不是 LLM 自述） -->
            <div v-for="(w, i) in (anomaly.consistency_warnings || [])" :key="'w' + i"
                 class="mt-1 text-[11px] text-red-400/90 leading-relaxed">⚠ {{ w }}</div>
            <div v-if="(anomaly.missing || []).length" class="mt-1 text-[11px] text-muted leading-relaxed">
              数据缺失：{{ anomaly.missing.join('、') }}
            </div>
            <div class="mt-2 text-[10px] text-muted leading-relaxed">
              {{ anomaly.disclaimer }}（结论不进决策链；「拉高出货 / 诱多上套」只描述形态与资金，
              不构成操作建议）
            </div>
          </template>

          <div v-else class="mt-2 text-[11px] text-muted leading-relaxed">
            把此刻的盘口（价 / 量比 / 涨速 / 均价）、主力行为（阶段 / 资金 / 筹码）与近 5 日位置
            一并交给 LLM，判读这次异动更像
            <span class="text-gray-300">拉高出货 / 诱多上套 / 真实突破 / 暂无定论</span>。
            <span class="text-muted/70">分析前会**先检索历史快讯库**（代码/名称/行业/关键词，默认 90 天），
              命中的条目作为「历史快讯依据」随结论一起展示；证据不足时它会直接说「暂无定论」。</span>
          </div>
        </template>
      </div>
      </div>

      <!-- 右列（1/3）：消息面情绪 -->
      <div v-if="newsData" class="bg-card border border-border rounded-lg p-4">
        <div class="flex items-center justify-between mb-3">
          <h3 class="text-sm font-semibold">消息面情绪</h3>
          <div class="flex items-center gap-2">
            <span class="font-mono text-sm font-bold" :class="newsScoreClass">{{ newsData.score > 0 ? '+' : '' }}{{ newsData.score }}</span>
            <span class="px-2.5 py-0.5 rounded-full text-xs font-bold" :class="newsLevelClass">{{ newsData.level_text }}</span>
          </div>
        </div>
        <div v-if="newsData.items?.length" class="space-y-1.5">
          <div v-for="n in newsData.items.slice(0, 3)" :key="n.time + n.title"
            class="flex items-start gap-2 px-3 py-2 rounded-lg text-xs bg-white/5">
            <span class="font-mono shrink-0" :class="n.score < 0 ? 'text-red-400' : 'text-emerald-400'">{{ n.score > 0 ? '+' : '' }}{{ n.score }}</span>
            <span class="leading-snug">{{ n.title }}</span>
            <span class="ml-auto shrink-0 text-muted text-[10px]">{{ (n.time || '').slice(5, 16) }}</span>
          </div>
        </div>
        <div v-else class="text-xs text-muted">近 3 天无该股票的情绪倾向新闻（共匹配 {{ newsData.news_count }} 条快讯）</div>
        <div v-if="newsHistory.length >= 2" class="mt-2">
          <div class="text-[10px] text-muted mb-1">消息分走势（每日盘后快照）</div>
          <div ref="newsSparkRef" style="height: 48px"></div>
        </div>
        <div v-else class="mt-2 text-[10px] text-muted">历史走势：数据积累中（首个快照于工作日 15:20 后生成）</div>
        <div class="mt-3 text-[11px] text-muted">东财 7×24 快讯 + 关键词规则打分（72h 衰减）；独立维度不进总分，仅供参考</div>

        <!-- ★ 2026-10-25（用户）：检验状态并入消息面卡（独立卡取消；文案后端
             SIGNAL_STATUS 唯一事实源，紧凑单行显示） -->
        <div v-if="diag.signal_status && diag.signal_status.length"
          class="mt-3 pt-3 border-t border-border/60 space-y-1">
          <div class="text-[10px] text-muted">各信号的检验状态（决定它能否进决策链）</div>
          <div v-for="s in diag.signal_status" :key="s.name" class="text-[10px] flex items-start gap-1.5 leading-relaxed">
            <span class="px-1 rounded shrink-0"
              :class="s.in_decision ? 'bg-emerald-500/15 text-emerald-400' : 'bg-white/5 text-muted'">{{ s.name }}</span>
            <span class="text-muted">{{ s.status }}</span>
          </div>
        </div>
      </div>
      <div v-else class="bg-card border border-border rounded-lg p-6 text-xs text-muted text-center">消息面加载中…</div>
    </div>

    <!-- ④ K 线页签：K线图 + 支撑阻力 + RSI -->
    <template v-else-if="activeTab === 'kline'">
      <div class="bg-card border border-border rounded-lg p-4">
        <div class="flex gap-2 mb-3 flex-wrap">
          <!-- ★ 2026-12-05（用户："支持点击K线切换显示分时图"）：
               `分时` 作为**第 1 个**周期按钮（最常用），切到它时用 `MinuteChart` 替换 ECharts。 -->
          <button v-for="p in ['minute','day','week','month']" :key="p" @click="changePeriod(p)"
            :class="period === p ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-3 py-1 rounded text-xs transition-colors">{{ {minute:'分时',day:'日K',week:'周K',month:'月K'}[p] }}</button>
          <!-- 分时没有 MA/BOLL/成交量副图 ⇒ 指标按钮只对 K 线周期显示，避免点了没反应 -->
          <div v-if="period !== 'minute'" class="ml-auto flex gap-2">
            <button v-for="ind in indicators" :key="ind.key" @click="toggleIndicator(ind.key)"
              :class="activeIndicators.includes(ind.key) ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted'"
              class="px-2 py-1 rounded text-xs transition-colors">{{ ind.label }}</button>
          </div>
        </div>
        <!-- 分时：组件自带 30s 轮询，不依赖本页 K 线请求 -->
        <MinuteChart v-if="period === 'minute'" :code="code" class="block" />
        <div v-else ref="klineChartRef" class="h-[500px]"></div>
        <!-- 标记图例：只在 K 线周期且有点位时显示 -->
        <div v-if="period !== 'minute' && tradePoints.length"
          class="mt-2 flex items-center flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
          <span class="text-gray-400">成交标记</span>
          <span><span class="text-sky-400">▲建</span></span>
          <span><span class="text-sky-600">▼清</span></span>
          <span><span class="text-amber-400">●T</span> 做T开</span>
          <span><span class="text-emerald-400">♦T平</span> 做T平</span>
          <span class="opacity-60">（同一日多笔按价位分开显示）</span>
        </div>
      </div>

    </template>

    <!-- ⑤ 评分验证页签：评分 vs 价格 -->
    <div v-else-if="activeTab === 'rank'">
      <div v-if="rankHistoryData && rankHistoryData.points && rankHistoryData.points.length >= 2"
           class="bg-card border border-border rounded-lg p-4">
        <div class="flex items-center justify-between flex-wrap gap-2 mb-2">
          <h3 class="text-sm font-semibold">📈 评分 vs 价格（近 30 日收盘快照）</h3>
          <div class="flex gap-2 flex-wrap text-[10px]">
            <span v-for="b in rankHistoryData.bucket_stats || []" :key="b.bucket"
                  class="px-1.5 py-0.5 rounded border"
                  :class="(b.bucket === '>=70' || b.bucket === '60-70')
                    ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
                    : 'bg-white/5 text-muted border-border'">
              评分{{ b.bucket }}→未来{{ rankHistoryData.fwd_days }}日均 {{ b.avg_fwd5 > 0 ? '+' : '' }}{{ b.avg_fwd5 }}%（{{ b.count }}次）
            </span>
          </div>
        </div>
        <div ref="rankHistoryRef" class="h-[260px]"></div>
        <div v-if="rankHistoryData?.source" class="mt-1 text-[10px] text-muted">
          数据源：{{ rankHistory.source === 'live' ? '全量精算榜（前 1000）'
            : rankHistory.source === 'top50+live' ? 'Top50 快照 + 全量精算榜（合并）'
            : '每日 Top50 快照' }}
        </div>
        <div class="mt-1 text-[10px] text-muted">
          评分是技术结构分（趋势+动量+超买超卖），与当日涨跌天然相关；看分桶更有意义——
          高分桶的未来均值显著高于低分桶，才说明评分有预测力。样本较少时仅供参考。
        </div>
      </div>
      <div v-else class="bg-card border border-border rounded-lg p-6 text-xs text-muted text-center leading-relaxed">
        {{ rankHistoryData?.note || '该股暂无评分快照' }}
      </div>
    </div>

    <!-- ⑦ 基本面页签 -->
    <template v-else-if="activeTab === 'fund'">
    <div class="bg-card border border-border rounded-lg p-4">
      <h3 class="text-sm font-semibold text-muted mb-3">基本面数据</h3>
      <div v-if="fundamental.valuation && fundamental.valuation['市盈率(动态)'] !== undefined" class="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
        <div class="text-center p-3 bg-bg rounded-lg">
          <div class="text-muted text-xs">市盈率(动态)</div>
          <div class="text-lg font-bold mt-1">{{ fundamental.valuation['市盈率(动态)'] }}</div>
        </div>
        <div class="text-center p-3 bg-bg rounded-lg">
          <div class="text-muted text-xs">市净率</div>
          <div class="text-lg font-bold mt-1">{{ fundamental.valuation['市净率'] }}</div>
        </div>
        <div class="text-center p-3 bg-bg rounded-lg">
          <div class="text-muted text-xs">总市值(亿)</div>
          <div class="text-lg font-bold mt-1">{{ fundamental.valuation['总市值(亿)'] }}</div>
        </div>
        <div class="text-center p-3 bg-bg rounded-lg">
          <div class="text-muted text-xs">流通市值(亿)</div>
          <div class="text-lg font-bold mt-1">{{ fundamental.valuation['流通市值(亿)'] }}</div>
        </div>
      </div>
      <div v-else class="text-xs text-muted text-center py-4">暂无基本面数据</div>
    </div>

    <!-- ★ 2026-10-25（用户）：一页纸诊断从评分 tab 左栏迁来（评分 tab 过长；
         诊断的事实主体=财报/主力/闸门，与基本面同属"事实"层） -->
    <div class="mt-4 bg-card border border-border rounded-lg p-5">
      <div class="flex items-center justify-between mb-3">
        <h3 class="text-sm font-semibold">一页纸诊断
          <span class="text-xs text-muted font-normal ml-1">既有事实的聚合，不是投资建议</span>
        </h3>
          <span v-if="diag.loading" class="text-xs text-muted">加载中…</span>
          <button v-else-if="!diag.narrative" @click="loadDiag(true)"
            class="px-2 py-0.5 rounded text-xs bg-white/5 hover:bg-white/10 text-gray-300">
            生成 AI 解读
          </button>
        </div>
        <!-- ★ 2026-10-11（L2/L3）：改走「观点卡」—— 后端下发**结构化**结论/依据（L3），
             结论条置顶；「现状 / 风险 / 还差什么」三段作为依据默认收起
             （**真正的依据另有下方带 source 的事实列表**，所以收起不会藏掉数据）。 -->
        <InsightBody v-if="diag.narrative || diag.conclusion" :text="diag.narrative"
                     :conclusion="diag.conclusion" :reasons="diag.reasons"
                     feedback-source="diag" :feedback-ref="'diag:' + code"
                     collapsible class="text-xs bg-white/5 rounded-lg p-3" />
        <div v-else-if="diag.loaded" class="text-xs text-muted bg-white/5 rounded-lg p-3">
          {{ diag.llm_note || '（未生成 AI 解读；以下为依据）' }}
        </div>
        <!-- ★ 2026-10-11（P2）：事实问答 = 对**当前标的**提问（只答既有事实范围内的问题）。
             边界与后端同源：只读、不落库、不做交易动作；问别的票/要求预测 ⇒ 模型会明说
             "事实中没有这项"，且**输出侧机械拦截**买卖话术（越界即丢弃整段）。 -->
        <div class="mt-3 flex gap-2 items-start">
          <textarea v-model="diagQ" rows="1" :maxlength="200" :disabled="diag.asking"
            placeholder="问一句这只票（如：现在处于什么阶段？还差什么条件？上榜情况如何？）"
            class="flex-1 text-xs bg-white/5 rounded px-2 py-1.5 resize-none outline-none focus:bg-white/10"></textarea>
          <button @click="askDiag" :disabled="diag.asking || !diagQ.trim()"
            class="px-2 py-1 rounded text-xs bg-white/5 hover:bg-white/10 text-gray-300 disabled:opacity-40 shrink-0">
            {{ diag.asking ? '思考中…' : '提问' }}
          </button>
        </div>
        <div v-if="diag.answer" class="mt-2 bg-white/5 rounded-lg p-3">
          <div class="text-xs text-muted mb-1">问：{{ diag.question }}</div>
          <!-- ★ 2026-10-11（L1/L2）：与诊断同一套渲染。问答回答是自由文本（prompt 未约定结论行）
               ⇒ 通常没有结论标记，行为与普通 md 渲染一致；一旦模型自发写了 `**结论**：` 也会被置顶。 -->
          <InsightBody :text="diag.answer" class="text-xs" />
        </div>
        <div v-else-if="diag.ask_note" class="mt-2 text-xs text-muted">{{ diag.ask_note }}</div>
        <div v-if="diag.facts && diag.facts.length" class="mt-3 space-y-1">
          <div class="text-xs text-muted">依据（可追溯）</div>
          <div v-for="(f, i) in diag.facts" :key="i" class="text-xs flex items-baseline gap-2 flex-wrap">
            <span class="text-muted font-mono w-4 text-right shrink-0">{{ i + 1 }}</span>
            <span class="px-1 rounded bg-white/5 text-gray-300 shrink-0">{{ f.group }}·{{ f.label }}</span>
            <span class="text-gray-200">{{ f.value }}</span>
            <span class="text-muted ml-auto shrink-0 text-[10px]" :title="f.source + (f.as_of ? ' · ' + f.as_of : '')">
              {{ f.source_cn || f.source }}<template v-if="f.as_of"> · {{ f.as_of }}</template>
            </span>
          </div>
        </div>
        <div v-if="diag.gaps && diag.gaps.length" class="mt-2 text-xs text-amber-400/80">
          数据缺失（如实披露）：{{ diag.gaps.join('；') }}
        </div>
        <div v-if="diag.disclaimer" class="mt-2 text-xs text-amber-400/70">{{ diag.disclaimer }}</div>
    </div>
    </template>
  </div>
  <div v-else class="flex items-center justify-center py-32"><div class="loading-spinner"></div></div>
  <!-- ★ 2026-12-05（P0-1）：交易操作反馈（复用战法页同款底部 Toast 样式） -->
  <div v-if="tradeToast" class="fixed bottom-6 left-1/2 -translate-x-1/2 px-4 py-2 rounded-lg
              bg-gray-800 text-sm text-white shadow-lg z-[60] border border-border">
    {{ tradeToast }}
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import * as echarts from 'echarts'
// ★ 2026-12-05（用户："支持点击K线切换显示分时图"）：复用盯盘页的分时组件，
//   自带 30s 轮询 + 关键位/做T点标注，不重复造轮子。
import MinuteChart from '../components/MinuteChart.vue'
import { getStockKline, getStockRealtime, getStockFundamental, getStockTechnical, getStockScore, getScoreContext, getSupportResistance, getRSISignals, getStockNews, getStockNewsHistory, getRankHistory, getStockFinance, getScoreWeights, getStockAnomalySignals, getStockAnomalyAnalysis, getStockDiag, askStock, getPositionLines, getStockTradePoints, addTTradePool, manualIngestPaper } from '../api'
// ★ 2026-12-05（P0-1）：详情页补交易操作入口 —— 复用与战法页同一套 addPlan
import { addPlan } from '../composables/useTradePlans'
import { loadLocalKline, computeLocalScore } from '../composables/useFrontendScoring'
// ★ 2026-11-01：本地评分补 gate —— 判据（阈值/允许市况/条目名）由后端
//   `/score/weights` 下发，前端只做布尔组合（`buildGate`），**与线上同口径**。
import { setRegimeState, setGateRules } from '../utils/scoringEngine'
// ★ 2026-10-10（P1-2）：连续主力净流入分档配色（**共享源**，与榜单页/工作台观察池同一份；
//   文案用后端下发的 `flow_consec_cn`，前端不拼天数——见 displayMeta 注释）。
import { CONSEC_STYLE, LEVEL_SOURCE, levelSourceCls } from '../composables/displayMeta'
// ★ 2026-10-11（L1/L2）：一页纸诊断 / 事实问答的正文此前是 `whitespace-pre-wrap` 裸文本
//   （`**现状**` 会原样显示星号）；现统一交给「观点卡」（内含全站唯一渲染器）。
import InsightBody from '../components/InsightBody.vue'
// ★★ 2026-11-01（用户："StockDetail 接 useFastQuotes"）：个股详情此前**只在
//   `onMounted` 拉一次** `getStockRealtime`，页面停留期间价格不动，
//   盘中盯单只票必须手动 F5；切换股票还会 `window.location.reload()` 整页重载。
//   `useFastQuotes` 是站内既有的 12 秒批量报价（全站共享一条调度器 + 跨标签租约，
//   非交易时段与后台标签自动不发）⇒ 接入后是"零新增请求结构"的实时化。
import { useFastQuotes } from '../composables/useFastQuotes'

const route = useRoute()
const code = route.params.code

const stockInfo = ref({})
// ★ 2026-12-05（P0-1）：交易操作条反馈
const tradeToast = ref('')
let _toastTimer = null
function showTradeToast(msg) {
  tradeToast.value = msg
  clearTimeout(_toastTimer)
  _toastTimer = setTimeout(() => { tradeToast.value = '' }, 2600)
}
const klineData = ref([])
// ★★★ 2026-12-05（用户："在个股详情页的日K线图中，标注建仓点、清仓点及做T点"）：
//   本票的**成交点**（`sim_open` 建 / `sim_close` 清 / `t_open` 做T开 / `t_close` 做T平）。
//   后端复用 `t_trade_exec.timeline(code=...)` —— 同一只票可能有多次建/平 + 多次做T，
//   全部落在一个数组里，按 `date` 对齐 K 线的 category 轴（同日多点靠 price 区分）。
const tradePoints = ref([])
// ★ 2026-11-08（盯盘计划 G1）：持仓参考线（成本/止损/目标位）——K线横线叠加
const posLines = ref([])
const technicalData = ref([])
const fundamental = ref({ valuation: {}, financial: {} })
const scoreData = ref({})

// ★ 2026-10-11（P1）一页纸诊断：**事实先到**（ai=false，零 LLM 成本），AI 解读按需点按钮
//   （LLM 调用有频次/配额成本 ⇒ 绝不进自动轮询）；失败只影响本卡，不影响页面其它部分。
const diag = ref({ facts: [], gaps: [], signal_status: [], narrative: null,
                   llm_note: '', disclaimer: '', loading: false, loaded: false,
                   asking: false, answer: null, question: '', ask_note: '' })
async function loadDiag(withAi = false) {
  diag.value = { ...diag.value, loading: true }
  try {
    const r = await getStockDiag(code, withAi)
    diag.value = { ...(r.data || r), loading: false, loaded: true }
  } catch (e) {
    diag.value = { ...diag.value, loading: false, loaded: true,
                   llm_note: '诊断数据获取失败：' + (e?.response?.data?.detail || e?.message || e) }
  }
}
onMounted(() => loadDiag(false))

// ★ 2026-10-11（P2）事实问答：**空问题不发请求**（不白烧 LLM 配额）；回答与事实/检验状态
//   一起渲染（后端同源下发）。失败只影响本卡（不阻塞页面其它部分）。
const diagQ = ref('')
async function askDiag() {
  const q = diagQ.value.trim()
  if (!q || diag.value.asking) return
  diag.value = { ...diag.value, asking: true, answer: null, ask_note: '' }
  try {
    const r = await askStock(code, q)
    const d = r.data || r
    diag.value = { ...diag.value, asking: false, answer: d.answer,
                   question: d.question, ask_note: d.llm_note || '',
                   facts: (d.facts && d.facts.length) ? d.facts : diag.value.facts }
  } catch (e) {
    diag.value = { ...diag.value, asking: false,
                   ask_note: '提问失败：' + (e?.response?.data?.detail || e?.message || e) }
  }
}
const loaded = ref(false)
const period = ref('day')
const activeIndicators = ref(['ma', 'macd', 'vol'])
const showDetails = ref(true)

// ── 页签收纳：图表容器随页签条件渲染（隐藏时 ref 为 null，render 函数自动跳过）──
const tabs = [
  { key: 'score', label: '评分' },
  { key: 'kline', label: 'K 线' },
  { key: 'rank', label: '评分验证' },
  { key: 'fund', label: '基本面' },
]
const activeTab = ref('score')

// 支撑阻力 + RSI
const supportResistance = ref(null)
const rsiSignals = ref(null)

// 消息面（独立维度，异步加载不阻塞主数据）
const newsData = ref(null)
// 消息分历史快照（每日盘后落库，画走势图用）
const newsHistory = ref([])
const newsSparkRef = ref(null)
let newsSparkChart = null

// 评分 vs 价格（每日收盘快照，评分有效性个股级验证）
const rankHistoryData = ref(null)
const rankHistoryRef = ref(null)
let rankHistoryChart = null

const klineChartRef = ref(null)
let charts = []

const indicators = [
  { key: 'ma', label: 'MA' },
  { key: 'macd', label: 'MACD' },
  { key: 'vol', label: '成交量' },
  { key: 'boll', label: 'BOLL' },
  { key: 'rsi', label: 'RSI' },
]

// 评分颜色
const scoreRingColor = computed(() => {
  const s = scoreData.value.total_score || 0
  if (s >= 65) return '#22c55e'
  if (s >= 45) return '#f59e0b'
  return '#ef4444'
})
const scoreTextColor = computed(() => {
  const s = scoreData.value.total_score || 0
  if (s >= 65) return 'text-emerald-400'
  if (s >= 45) return 'text-amber-400'
  return 'text-red-400'
})
const scoreColorClass = computed(() => {
  const s = scoreData.value.total_score || 0
  if (s >= 65) return 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30'
  if (s >= 45) return 'bg-amber-500/20 text-amber-400 border border-amber-500/30'
  return 'bg-red-500/20 text-red-400 border border-red-500/30'
})

function dimScoreColor(s) {
  if (s >= 70) return 'text-emerald-400'
  if (s >= 45) return 'text-amber-400'
  return 'text-red-400'
}
function dimBarColor(s) {
  if (s >= 70) return 'bg-emerald-500'
  if (s >= 45) return 'bg-amber-500'
  return 'bg-red-500'
}

function healthVerdictClass(verdict) {
  return { '趋势健康': 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30',
    '趋势偏弱': 'bg-amber-500/20 text-amber-400 border border-amber-500/30',
    '趋势恶化': 'bg-red-500/20 text-red-400 border border-red-500/30',
  }[verdict] || 'bg-white/5 text-muted'
}

// ── 消息面徽章配色（5 档：强烈负面 → 强烈正面）──
const newsScoreClass = computed(() => {
  const s = newsData.value?.score || 0
  if (s <= -1.5) return 'text-red-400'
  if (s >= 1.5) return 'text-emerald-400'
  return 'text-muted'
})
const newsLevelClass = computed(() => ({
  [-2]: 'bg-red-500/20 text-red-400 border border-red-500/30',
  [-1]: 'bg-red-500/10 text-red-300 border border-red-500/20',
  0: 'bg-white/5 text-muted border border-border',
  1: 'bg-emerald-500/10 text-emerald-300 border border-emerald-500/20',
  2: 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30',
}[newsData.value?.level ?? 0]))

// ── 消息分走势小图（历史 ≥ 2 天才有意义）──
function renderNewsSpark() {
  if (!newsSparkRef.value || newsHistory.value.length < 2) return
  if (newsSparkChart) newsSparkChart.dispose()
  const c = echarts.init(newsSparkRef.value, 'dark')
  c.setOption({
    backgroundColor: 'transparent',
    grid: { left: 28, right: 8, top: 6, bottom: 16 },
    xAxis: { type: 'category', data: newsHistory.value.map(h => (h.date || '').slice(5)),
      axisLabel: { fontSize: 9, color: '#8b949e' }, axisLine: { lineStyle: { color: '#30363d' } } },
    yAxis: { type: 'value', min: -10, max: 10, splitNumber: 2,
      axisLabel: { fontSize: 9, color: '#8b949e' }, splitLine: { lineStyle: { color: '#21262d' } } },
    tooltip: { trigger: 'axis', formatter: p => `${p[0].axisValue}<br/>消息分 ${p[0].value}` },
    series: [{
      type: 'line', data: newsHistory.value.map(h => h.score), smooth: true,
      symbol: 'circle', symbolSize: 4,
      lineStyle: { color: '#58a6ff', width: 1.5 }, itemStyle: { color: '#58a6ff' },
      markLine: { silent: true, symbol: 'none', label: { show: false },
        data: [{ yAxis: 0 }], lineStyle: { color: '#30363d', type: 'dashed' } },
    }],
  })
  newsSparkChart = c
  charts.push(c)
}
watch(newsHistory, () => nextTick(renderNewsSpark))

// ── 评分 vs 价格 双轴折线（每日收盘快照）──
function renderRankHistory() {
  const d = rankHistoryData.value
  if (!rankHistoryRef.value || !d?.points || d.points.length < 2) return
  if (rankHistoryChart) rankHistoryChart.dispose()
  const pts = d.points
  const c = echarts.init(rankHistoryRef.value, 'dark')
  c.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      formatter: ps => {
        let s = ps[0].axisValue
        for (const p of ps) s += `<br/>${p.seriesName} ${p.value ?? '-'}`
        const pt = pts[ps[0].dataIndex]
        if (pt && pt.fwd5 != null) s += `<br/>未来${d.fwd_days}日 ${pt.fwd5 > 0 ? '+' : ''}${pt.fwd5}%`
        return s
      },
    },
    legend: { data: ['评分', '收盘价'], top: 0, textStyle: { fontSize: 10, color: '#8b949e' } },
    grid: { left: 40, right: 52, top: 28, bottom: 20 },
    xAxis: { type: 'category', data: pts.map(p => (p.date || '').slice(5)),
      axisLabel: { fontSize: 9, color: '#8b949e' }, axisLine: { lineStyle: { color: '#30363d' } } },
    yAxis: [
      { type: 'value', min: 0, max: 100, name: '评分',
        nameTextStyle: { fontSize: 9, color: '#8b949e' },
        axisLabel: { fontSize: 9, color: '#8b949e' }, splitLine: { lineStyle: { color: '#21262d' } } },
      { type: 'value', scale: true, name: '价格',
        nameTextStyle: { fontSize: 9, color: '#8b949e' },
        axisLabel: { fontSize: 9, color: '#8b949e' }, splitLine: { show: false } },
    ],
    series: [
      { name: '评分', type: 'line', yAxisIndex: 0, smooth: true, symbol: 'circle', symbolSize: 4,
        data: pts.map(p => p.score),
        lineStyle: { color: '#a371f7', width: 1.5 }, itemStyle: { color: '#a371f7' } },
      { name: '收盘价', type: 'line', yAxisIndex: 1, smooth: true, symbol: 'none',
        data: pts.map(p => p.price),
        lineStyle: { color: '#58a6ff', width: 1.5, opacity: 0.85 }, itemStyle: { color: '#58a6ff' } },
    ],
  })
  rankHistoryChart = c
  charts.push(c)
}

// ── 头部行情字段：标签/数值分离渲染，价格类按昨收着色（涨红跌绿）──
const quoteFields = computed(() => {
  const s = stockInfo.value
  const base = parseFloat(s.prev_close)
  const colorOf = (v) => {
    const p = parseFloat(v)
    if (!p || !base) return 'text-gray-200'
    return p > base ? 'text-rise' : p < base ? 'text-fall' : 'text-gray-200'
  }
  return [
    { label: '今开', value: s.open ?? '-', color: colorOf(s.open) },
    { label: '最高', value: s.high ?? '-', color: colorOf(s.high) },
    { label: '最低', value: s.low ?? '-', color: colorOf(s.low) },
    { label: '昨收', value: s.prev_close ?? '-', color: 'text-gray-200' },
    { label: '成交量', value: formatVol(s.volume), color: 'text-gray-200' },
    { label: '成交额', value: formatAmt(s.amount), color: 'text-gray-200' },
    { label: '换手率', value: s.turnover_rate != null ? s.turnover_rate + '%' : '-', color: 'text-gray-200' },
    { label: '市盈率', value: s.pe ?? '-', color: 'text-gray-200' },
  ]
})

// ── 盘中实时价（`useFastQuotes`，2026-11-01）──────────────────────────────
// 直连腾讯（`api/tencent.js`）与后端 `get_stock` **不是同一套字段**，接入前必须归一，
// 否则会出现"价格对了、成交量放大 100 倍"这种最难发现的错误：
//   ① 昨收字段名不同：直连 `yesterday_close` ↔ 后端 `prev_close`
//   ② **成交量单位不同**：直连已 ×100 转"股"，后端是"手"
//      ⇒ 不除回 100，`formatVol` 会显示成 100 倍的数
//   ③ `change_amt`（涨跌额）直连**不解析**，需用 `price - 昨收` 补
function normalizeFastQuote(q) {
  if (!q) return {}
  const price = parseFloat(q.price)
  const prev = parseFloat(q.yesterday_close ?? q.prev_close)
  // ⚠️ 必须同时要求 `> 0`：`parseFloat(0)` 是有限数字，单靠 `isFinite` 会把
  //   "停牌/新股首日（昨收 0）"算成 `change_amt = 现价 - 0 = 现价`，
  //   界面上就会出现"涨了 10.5 元"这种离谱数字（2026-11-01 测试用例抓到的）。
  const hasPrice = Number.isFinite(price) && price > 0
  const hasPrev = Number.isFinite(prev) && prev > 0
  return {
    price: hasPrice ? price : undefined,
    prev_close: hasPrev ? prev : undefined,
    open: q.open,
    high: q.high,
    low: q.low,
    change_pct: q.change_pct,
    // 后端有这个字段、直连没有 ⇒ 自己算（A 股价格 2 位小数）
    change_amt: (hasPrice && hasPrev) ? Number((price - prev).toFixed(2)) : undefined,
    volume: q.volume != null ? q.volume / 100 : undefined,   // 股 → 手（与后端同口径）
    amount: q.amount,
    turnover_rate: q.turnover_rate,
    pe: q.pe,
  }
}

function applyFastQuote(q) {
  const patch = normalizeFastQuote(q)
  // ★ 价格无效（停牌 / 数据残缺）⇒ **整条丢弃**，不做部分更新。
  //   否则会出现"价格停在旧值、涨跌幅却变成新值"这种自相矛盾的卡片
  //   （停牌时直连可能给 price=0 但 change_pct=0）。
  if (patch.price === undefined) return
  const next = { ...stockInfo.value }
  for (const [k, v] of Object.entries(patch)) {
    // ★ 空值**不覆盖**：宁可留着上一次的数字，也不要拿 0/undefined 把卡片打空
    //   （`useFastQuotes` 失败时根本不回调，这里是第二道保险）
    if (v === undefined || v === null || Number.isNaN(v)) continue
    next[k] = v
  }
  stockInfo.value = next
}

// 只订阅**当前这一只**（`code` 是 `route.params.code`；切股票是整页 reload，
// 所以不需要处理 code 变化）。非交易时段 / 后台标签由 `useFastQuotes` 内部拦截，
// 不会新增请求。
const fastQuotes = useFastQuotes(
  () => (code ? [String(code)] : []),
  (quotes) => { applyFastQuote(quotes[String(code)]) },
)

// ── 支撑阻力 + RSI 显示辅助 ──
const srBarBg = computed(() => {
  if (!supportResistance.value) return '#8b949e'
  const p = supportResistance.value.position_pct
  if (p >= 75) return '#f59e0b'  // amber
  if (p <= 25) return '#22c55e'  // emerald
  return '#8b949e'               // gray/muted
})

// 阻力位按价格升序（离现价最近的在前），支撑位按价格降序
const resistanceLevels = computed(() =>
  (supportResistance.value?.levels || [])
    .filter(l => l.type === 'resistance')
    .sort((a, b) => a.price - b.price))
const supportLevels = computed(() =>
  (supportResistance.value?.levels || [])
    .filter(l => l.type === 'support')
    .sort((a, b) => b.price - a.price))

function strengthText(s) {
  return s === 'strong' ? '强' : s === 'medium' ? '中' : '弱'
}

// ── 位置描述的着色（2026-10-25 对齐：后端已改事实描述，无指令式建议）——
//    按位置档着色：高位/贴阻力=红，底部/贴支撑=绿，中部/偏高偏低=黄
const suggestionToneClass = computed(() => {
  const t = supportResistance.value?.suggestion || ''
  if (/高位|强阻力/.test(t)) return 'bg-red-500/10 text-red-400 border-red-500/30'
  if (/底部|强支撑/.test(t)) return 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
  if (/位置偏高|位置偏低|中部/.test(t)) return 'bg-amber-500/10 text-amber-400 border-amber-500/30'
  return 'bg-white/5 text-muted border-border'
})

const rsiColor = computed(() => {
  if (!rsiSignals.value) return 'text-muted'
  const z = rsiSignals.value.zone
  return { 'strong_overbought': 'text-red-400', 'overbought': 'text-amber-400',
    'strong_oversold': 'text-emerald-400', 'oversold': 'text-emerald-400',
    'neutral': 'text-muted' }[z] || 'text-muted'
})

const rsiZoneText = computed(() => {
  if (!rsiSignals.value) return ''
  return { 'strong_overbought': '强超买', 'overbought': '超买',
    'strong_oversold': '强超卖', 'oversold': '超卖', 'neutral': '中性' }[rsiSignals.value.zone] || ''
})

function formatVol(v) {
  const n = parseFloat(v)
  if (!n) return '-'
  if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿'
  return (n / 1e4).toFixed(1) + '万'
}
function formatAmt(v) {
  const n = parseFloat(v)
  if (!n) return '-'
  if (n >= 1e12) return (n / 1e12).toFixed(2) + '万亿'
  if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿'
  return (n / 1e4).toFixed(1) + '万'
}
// 带符号金额（主力净流入可为负；formatAmt 只处理正数）
function formatSignedAmt(v) {
  const n = parseFloat(v)
  if (!n) return '0'
  const abs = Math.abs(n)
  const s = n > 0 ? '+' : '-'
  if (abs >= 1e12) return s + (abs / 1e12).toFixed(2) + '万亿'
  if (abs >= 1e8) return s + (abs / 1e8).toFixed(2) + '亿'
  return s + (abs / 1e4).toFixed(0) + '万'
}

function toggleIndicator(key) {
  const idx = activeIndicators.value.indexOf(key)
  if (idx >= 0) activeIndicators.value.splice(idx, 1)
  else activeIndicators.value.push(key)
  renderKline()
}

function changePeriod(p) {
  period.value = p
  // ★★ 2026-12-05（用户："支持点击K线切换显示分时图"）：
  //   `minute` 不是 K 线周期 —— 分时由 `MinuteChart` 自己拉数（30s 轮询），
  //   这里**直接 return**，否则会去打 `/stock/kline?period=minute`（后端不支持）⇒ 空图。
  if (p === 'minute') return
  loadKline()
}

async function loadKline() {
  loadPositionLines()   // 参考线随 K 线页签加载（失败静默）
  // ★★★ 2026-12-05（用户："个股的日K没有看到建仓点（模拟建仓也显示）"）：
  //   **必须是 `await`** —— 原来没等它返回就 `renderKline()`，此时 `tradePoints` 还是
  //   `[]`，`renderKline()` 里的 `if (tradePoints.value.length)` 直接跳过 ⇒
  //   所有建仓/清仓/做T点都不画。API 返回后也没有二次 render ⇒ 永远不显示。
  await loadTradePoints()
  // ★ 本地优先（PLAN_PACK_MIGRATION Phase 2）：K 线包在本地时零后端请求，
  //   消除 /api/stock/kline 的并发爆发（Render OOM 触发点）。
  //   仅日 K 走本地（周K/月K 需重采样，回退后端）；失败自动回退后端接口。
  if (period.value === 'day') {
    try {
      const local = await loadLocalKline(code, stockInfo.value)
      if (local && local.klines?.length) {
        klineData.value = local.klines
        technicalData.value = local.technical
        await nextTick()
        renderKline()
        return
      }
    } catch (e) { console.warn('[detail] 本地K线不可用，回退后端:', e) }
  }
  try {
    const { data: kd } = await getStockKline(code, { period: period.value })
    klineData.value = kd
    const { data: td } = await getStockTechnical(code, period.value)
    technicalData.value = td
    await nextTick()
    renderKline()
  } catch (e) { console.error(e) }
}

// ── 构建支撑阻力标记线 ──
function buildSRMarkLine() {
  if (!supportResistance.value || !supportResistance.value.levels?.length) return { data: [] }
  const lines = supportResistance.value.levels.map(level => {
    const color = level.type === 'resistance' ? '#ef4444' : level.type === 'support' ? '#22c55e' : '#f59e0b'
    return {
      yAxis: level.price,
      label: {
        formatter: `${level.type === 'resistance' ? '阻' : level.type === 'support' ? '支' : ''} ${level.price}`,
        position: 'insideEndTop',
        fontSize: 10,
        color: color,
      },
      lineStyle: { color: color, type: 'dashed', width: 1, opacity: 0.6 },
    }
  })
  return {
    symbol: 'none',
    data: lines,
    animation: false,
  }
}


async function loadPositionLines() {
  try {
    const { data } = await getPositionLines(code)
    posLines.value = (data?.lines || []).filter(l => l.price > 0)
  } catch { posLines.value = [] }
}

// ★ 2026-12-05：成交点（模拟建/清 + 做T开/平）。后端从 `timeline()` 拍平，
//   已按 ts 升序，含 date/kind/price/shares/pnl。
async function loadTradePoints() {
  try {
    const { data } = await getStockTradePoints(code)
    tradePoints.value = (data?.points || []).filter(p => p.date && p.price > 0)
  } catch {
    tradePoints.value = []
  }
}

function renderKline() {
  if (!klineChartRef.value || !klineData.value.length) return

  const dates = klineData.value.map(d => d.date)
  const ohlc = klineData.value.map(d => [d.open, d.close, d.low, d.high])
  const volumes = klineData.value.map(d => d.volume)
  const colors = klineData.value.map(d => d.close >= d.open ? '#ef4444' : '#22c55e')

  // ★★★ 2026-12-05（用户截图：601398 日K close=9.16，但 MA5=6.718）：
  //   **根因：K 线与指标接口取的根数不同 ⇒ 按 index 配对整体错位。**
  //   - `/stock/kline`   → `get_kline(count=300)`（默认 300 根）
  //   - `/stock/technical`→ `get_kline(count=500)`（写死 500 根）
  //   `renderKline` 里 `technicalData.map(d => d.ma5)` 直接按 index 配到
  //   300 根的 category 轴上 ⇒ 取到的是 500 根里的**前 300 根**（2024~2025 的
  //   旧价位），所以 MA5 显示 6.718 而不是 9.082。
  //   ⇒ 改成**按日期对齐**（technical 建 Map，K 线逐根查），与根数无关。
  //   本地包路径 `technical === klines`（天然同轴），按日期对齐同样正确。
  const _tdMap = new Map((technicalData.value || []).map(d => [d.date, d]))
  const tdAt = (key) => dates.map(dt => {
    const d = _tdMap.get(dt)
    return d ? d[key] : null
  })

  // containLabel：由 ECharts 自动为 Y 轴刻度文本预留空间。用百分比边距时，
  // 标签宽度不参与计算，窄容器下标签会挤占绘图区、宽容器下又留出大片空白
  const gridCfg = [{ left: 8, right: 16, top: 26, height: '52%', containLabel: true }]
  const xAxisCfg = [{ type: 'category', data: dates, gridIndex: 0, axisLabel: { fontSize: 10 }, boundaryGap: true }]
  const yAxisCfg = [{ type: 'value', gridIndex: 0, scale: true, splitLine: { lineStyle: { color: '#21262d' } } }]
  const seriesCfg = [
    { name: 'K线', type: 'candlestick', xAxisIndex: 0, yAxisIndex: 0, data: ohlc, itemStyle: { color: '#ef4444', color0: '#22c55e', borderColor: '#ef4444', borderColor0: '#22c55e' },
      markLine: buildSRMarkLine(),
    },  ]
  // ★ 2026-11-08（G1）：持仓参考线（成本黄/止损红/目标绿，虚线横线；落库值口径）
  if (posLines.value.length) {
    seriesCfg.push({
      name: 'positionLines', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: [], silent: true, symbol: 'none',
      markLine: {
        silent: true, symbol: 'none', lineStyle: { type: 'dashed', width: 1 },
        label: { fontSize: 10, position: 'insideEndTop' },
        data: posLines.value.map(l => ({
          yAxis: l.price, name: l.label,
          lineStyle: { color: l.kind === 'stop' ? '#f43f5e' : (l.kind === 'target' ? '#22c55e' : '#eab308') },
          label: { formatter: `${l.label} ${l.price}` },
        })),
      },
    })
  }

  // ★★★ 2026-12-05（用户："在个股详情页的日K线图中，标注建仓点、清仓点及做T点"）：
  //   用 **scatter** 落点（x = date 对齐 category 轴，y = 成交价）。
  //   同日多笔靠不同 price 自然分开；不同 kind 用不同符号/颜色/文字。
  //   ⚠️ 只画**落在当前 K 线区间内**的点（`dateSet`），否则 ECharts 会把
  //      category 轴外扩，导致 K 线被挤到一边。
  if (tradePoints.value.length) {
    const dateSet = new Set(dates)
    // kind → { 文字, 颜色, 符号, 旋转 }
    //   sim_open  建仓：天蓝 ▲
    //   sim_close 清仓：深蓝 ▼
    //   t_open    做T开：琥珀 ●（买）/ ◆（卖）
    //   t_close   做T平：翠绿 ●
    const styles = [
      { kind: 'sim_open', label: '建', color: '#38bdf8', symbol: 'triangle', rotate: 0 },
      { kind: 'sim_close', label: '清', color: '#0284c7', symbol: 'triangle', rotate: 180 },
      { kind: 't_open', label: 'T', color: '#fbbf24', symbol: 'circle', rotate: 0 },
      { kind: 't_close', label: 'T平', color: '#34d399', symbol: 'diamond', rotate: 0 },
    ]
    for (const st of styles) {
      const pts = tradePoints.value
        .filter((p) => p.kind === st.kind && dateSet.has(p.date))
        .map((p) => ({ value: [p.date, p.price], raw: p }))
      if (!pts.length) continue
      seriesCfg.push({
        name: st.label,
        type: 'scatter',
        xAxisIndex: 0,
        yAxisIndex: 0,
        z: 9,
        symbol: st.symbol,
        symbolSize: 14,
        symbolRotate: st.rotate,
        itemStyle: { color: st.color, borderColor: '#0d1117', borderWidth: 1 },
        label: {
          show: true, formatter: st.label, position: 'top',
          fontSize: 9, fontWeight: 'bold', color: st.color,
        },
        tooltip: {
          formatter: (o) => {
            const p = (o && o.data && o.data.raw) || {}
            const pnl = (p.pnl === null || p.pnl === undefined)
              ? ''
              : `　<b>${Number(p.pnl) >= 0 ? '+' : ''}${p.pnl}</b> 元（${p.pnl_pct}%）`
            const hhmm = String(p.ts || '').slice(11, 16)
            return `${hhmm} <b>${p.label || ''}</b><br/>`
              + `成交 ${p.price} × ${p.shares || '-'} 股${pnl}<br/>`
              + `<span style="opacity:.7">${p.reason || ''}</span>`
          },
        },
        data: pts,
      })
    }
  }

  let gridIdx = 1

  if (activeIndicators.value.includes('ma') && technicalData.value.length) {
    const maColors = ['#f59e0b', '#8b5cf6', '#06b6d4', '#ec4899']
    ;['ma5','ma10','ma20','ma60'].forEach((key, i) => {
      seriesCfg.push({ name: key.toUpperCase(), type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: tdAt(key), lineStyle: { color: maColors[i], width: 1 }, symbol: 'none' })
    })
  }

  if (activeIndicators.value.includes('boll') && technicalData.value.length) {
    seriesCfg.push(
      { name: 'BOLL上', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: tdAt('boll_upper'), lineStyle: { color: '#6366f1', width: 1, type: 'dashed' }, symbol: 'none' },
      { name: 'BOLL中', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: tdAt('boll_mid'), lineStyle: { color: '#6366f1', width: 1 }, symbol: 'none' },
      { name: 'BOLL下', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: tdAt('boll_lower'), lineStyle: { color: '#6366f1', width: 1, type: 'dashed' }, symbol: 'none' },
    )
  }

  if (activeIndicators.value.includes('vol')) {
    gridCfg.push({ left: 8, right: 16, top: '63%', height: '12%', containLabel: true })
    xAxisCfg.push({ type: 'category', data: dates, gridIndex: gridIdx, axisLabel: { show: false }, boundaryGap: true })
    yAxisCfg.push({ type: 'value', gridIndex: gridIdx, scale: true, splitLine: { show: false }, axisLabel: { show: false } })
    seriesCfg.push({ name: '成交量', type: 'bar', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: volumes.map((v, i) => ({ value: v, itemStyle: { color: colors[i], opacity: 0.7 } })), barMaxWidth: 4 })
    gridIdx++
  }

  if (activeIndicators.value.includes('macd') && technicalData.value.length) {
    gridCfg.push({ left: 8, right: 16, top: '78%', height: '15%', containLabel: true })
    xAxisCfg.push({ type: 'category', data: dates, gridIndex: gridIdx, axisLabel: { fontSize: 10 }, boundaryGap: true })
    yAxisCfg.push({ type: 'value', gridIndex: gridIdx, scale: true, splitLine: { show: false }, axisLabel: { show: false } })
    seriesCfg.push(
      { name: 'DIF', type: 'line', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: tdAt('dif'), lineStyle: { color: '#f59e0b', width: 1 }, symbol: 'none' },
      { name: 'DEA', type: 'line', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: tdAt('dea'), lineStyle: { color: '#8b5cf6', width: 1 }, symbol: 'none' },
      // ★ MACD 柱要带颜色 ⇒ 在**按日期对齐后的数组**上包一层（不能直接对原始 map 改）
      { name: 'MACD', type: 'bar', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: tdAt('macd').map(v => ({ value: v, itemStyle: { color: v >= 0 ? '#ef4444' : '#22c55e' } })), barMaxWidth: 3 },
    )
    gridIdx++
  }

  if (activeIndicators.value.includes('rsi') && rsiSignals.value?.rsi_history?.length) {
    const rsiData = rsiSignals.value.rsi_history
    // 对齐日期：用 K线日期匹配 RSI 日期
    const rsiMap = new Map(rsiData.map(d => [d.date, d.rsi]))
    const alignedRsi = dates.map(dt => rsiMap.get(dt) ?? null)

    gridCfg.push({ left: 8, right: 16, top: '78%', height: '15%', containLabel: true })
    xAxisCfg.push({ type: 'category', data: dates, gridIndex: gridIdx, axisLabel: { fontSize: 10 }, boundaryGap: true })
    yAxisCfg.push({ type: 'value', gridIndex: gridIdx, min: 0, max: 100, splitLine: { show: false }, axisLabel: { show: false } })
    seriesCfg.push(
      { name: 'RSI', type: 'line', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: alignedRsi, lineStyle: { color: '#f59e0b', width: 1.5 }, symbol: 'none' },
      { name: '超买', type: 'line', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: dates.map(() => 70), lineStyle: { color: '#ef4444', width: 1, type: 'dashed' }, symbol: 'none' },
      { name: '超卖', type: 'line', xAxisIndex: gridIdx, yAxisIndex: gridIdx, data: dates.map(() => 30), lineStyle: { color: '#22c55e', width: 1, type: 'dashed' }, symbol: 'none' },
    )
    gridIdx++
  }

  const zoomAxes = xAxisCfg.map((_, i) => i)

  // 默认展示最近 N 根（按数据量换算成百分比）。写死 start:70 时，数据量大就只露
  // 最后 30%、数据少又会把 K 线全挤在右侧，是"左侧大片空白"的直接来源
  const DEFAULT_SHOW = 120
  const zoomStart = dates.length > DEFAULT_SHOW
    ? +(((dates.length - DEFAULT_SHOW) / dates.length) * 100).toFixed(2)
    : 0

  if (charts[0]) charts[0].dispose()
  const chart = echarts.init(klineChartRef.value, 'dark')
  chart.setOption({
    backgroundColor: 'transparent', textStyle: { color: '#8b949e' },
    tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
    legend: { data: seriesCfg.map(s => s.name), textStyle: { color: '#8b949e', fontSize: 10 }, top: 0, itemWidth: 12, itemHeight: 8 },
    grid: gridCfg, xAxis: xAxisCfg, yAxis: yAxisCfg,
    dataZoom: [
      { type: 'inside', xAxisIndex: zoomAxes, start: zoomStart, end: 100 },
      { type: 'slider', xAxisIndex: zoomAxes, bottom: 0, height: 18, borderColor: '#30363d', backgroundColor: '#161b22', fillerColor: 'rgba(88,166,255,0.1)', textStyle: { color: '#8b949e', fontSize: 10 } },
    ],
    series: seriesCfg,
  })
  charts[0] = chart

  // 容器刚由 v-if 挂载时可能还没完成最终布局，此时 init 会按错误宽度计算绘图区。
  // 下一帧补一次 resize，让图表按真实宽度重绘
  requestAnimationFrame(() => { if (charts[0] === chart) chart.resize() })
}

// 页签切换后重画对应图表：容器此前隐藏（ref 为 null）时 render 函数是空操作，
// 切到可见后必须手动补一次渲染（nextTick 等 DOM 布局完成）
watch(activeTab, (t) => {
  nextTick(() => {
    if (t === 'kline') renderKline()
    else if (t === 'rank') renderRankHistory()
    else if (t === 'score') renderNewsSpark()   // 消息面在评分页签右列，切回时容器重挂载需重画
  })
})

/**
 * 本地评分 + 本地K线一次取齐（PLAN_PACK_MIGRATION Phase 2）。
 * K 线包在本地时：评分用指标包 _series（与后端同一事实源）、K 线用本地包——
 * 零 /api/score/{code} 与 /api/stock/kline 调用（Render 0.1CPU 的 OOM 触发点）。
 * 任一数据缺失返回 null，调用方回退后端接口。
 */
async function tryLoadLocalAll() {
  const out = { score: null, klines: null, technical: null }
  try {
    // 财报（轻接口，本地库查询）：扁平形状与 scoreStock finance 参数一致
    let finance = null
    try {
      const { data: fin } = await getStockFinance(code)
      if (fin && (fin.revenue_yoy != null || fin.roe != null)) finance = fin
    } catch { finance = null }
    // 当前生效权重（与排行榜同源；失败用引擎默认）
    let weights = null
    try {
      const w = await getScoreWeights()
      const wd = (w && w.data) || w || {}
      weights = wd.weights || null
      // ★ 2026-11-01：把 regime 与 gate 判据一并注入引擎 ——
      //   `buildGate` 依赖这两项，缺了会返回 null（详情页就不显示"就绪 N/3"）。
      //   与 `computeRanking` 的注入方式完全一致，口径不漂。
      setRegimeState(wd.regime_state)
      setGateRules(wd.gate)
    } catch {
      weights = null
      setRegimeState(null)
      setGateRules(null)
    }

    // ★★ 2026-11-01（提速 C）：先 `loadLocalKline`（一次 IndexedDB IO +
    //   一次 `calcTechnicalSimple`），把 `technical` 传给评分复用 ——
    //   原先两个函数**各自**读包、**各自**算一遍指标（重复 ~170ms CPU + 一次 IO）。
    //   ⚠️ 顺序不能反：`computeLocalScore` 的 `precomputed` 只有
    //      `loadLocalKline` 能产出。
    const local = await loadLocalKline(code, stockInfo.value)
    if (local) {
      out.klines = local.klines
      out.technical = local.technical
    }
    out.score = await computeLocalScore(
      code, stockInfo.value, finance, weights, local?.technical || null)
  } catch (e) { console.warn('[detail] 本地评分/K线失败:', e) }
  return out.score || out.klines ? out : { score: null, klines: null, technical: null }
}

// ── 异动分析（LLM，按需触发）★ 2026-10-08 P3 ──
// 交互纪律：折叠默认 ⇒ 不请求；展开时才请求（后端 30 分钟内复用 ⇒ 免费）。
// `anomalyTags` 走**轻量闸门接口**（不烧 LLM），用于在折叠标题上**主动标出**
// "这只票此刻有异动" —— 用户原话是"项目察觉不到"，所以察觉必须是页面主动做的。
const anomalyOpen = ref(false)
const anomalyLoading = ref(false)
const anomalyTags = ref([])
const anomaly = ref({})

const conclusionCls = computed(() => ({
  '拉高出货': 'bg-red-500/20 text-red-400',
  '诱多上套': 'bg-amber-500/20 text-amber-400',
  '真实突破': 'bg-emerald-500/20 text-emerald-400',
}[anomaly.value.conclusion] || 'bg-white/5 text-muted'))

const confidenceCls = computed(() => ({
  '高': 'bg-emerald-500/10 text-emerald-400',
  '低': 'bg-amber-500/10 text-amber-400',
}[anomaly.value.confidence] || 'bg-white/5 text-muted'))

// ★ 2026-10-24：历史快讯依据的事件簇配色（与快讯解读卡同口径）
function newsClusterCls(c) {
  if (['中东战争', '伊朗局势'].includes(c)) return 'bg-rose-500/15 text-rose-300'
  if (['美联储利率', '中美贸易'].includes(c)) return 'bg-sky-500/15 text-sky-300'
  if (['国内政策'].includes(c)) return 'bg-amber-500/15 text-amber-300'
  if (['原油能源', '黄金贵金属'].includes(c)) return 'bg-orange-500/15 text-orange-300'
  return 'bg-white/5 text-muted'
}

async function loadAnomalySignals() {
  // 闸门失败静默（不影响页面其它部分），失败时不显示标签而不是显示"无异动"
  try {
    const { data } = await getStockAnomalySignals(code)
    anomalyTags.value = (data && data.tags) || []
  } catch { /* 静默 */ }
}

async function loadAnomaly(force = false) {
  if (anomalyLoading.value) return
  anomalyLoading.value = true
  anomaly.value = { ...anomaly.value, error: '' }
  try {
    const { data } = await getStockAnomalyAnalysis(code, force)
    anomaly.value = data || {}
    if (data && data.tags) anomalyTags.value = data.tags
  } catch (e) {
    anomaly.value = { ...anomaly.value, error: '分析失败：' + (e?.response?.data?.detail || e?.message || e) }
  } finally {
    anomalyLoading.value = false
  }
}

async function toggleAnomaly() {
  anomalyOpen.value = !anomalyOpen.value
  // 展开时才请求：已有结论就不重复请求（要重算点「重新分析」）
  if (anomalyOpen.value && !anomaly.value.conclusion && !anomalyLoading.value) {
    await loadAnomaly(false)
  }
}

onMounted(async () => {
  // ★★ 2026-11-01：先启动 12 秒实时价订阅（不等主数据链），
  //   之后 `getStockRealtime` 返回会用更全的字段整体覆盖一次 —— 两者不冲突：
  //   fast 先到 = 首屏更快有意义的价格；后端后到 = 补齐 prev_close 等完整字段。
  fastQuotes.start()
  // ★ 从观察池「异动」入口进来（`?anomaly=1`）⇒ 直接把分析块**展开**
  //   但**不自动请求** —— 展开只是把「开始分析」按钮呈现出来，成本仍由人点（按需纪律）。
  const q = route.query.anomaly
  if (q === '1' || q === 1 || q === true) anomalyOpen.value = true
  // 异动闸门（轻量、不烧 LLM）：页面**主动察觉**异动，而不是等人点开才发现
  loadAnomalySignals()
  // 消息面独立加载（首次需拉东财快讯，不阻塞主数据渲染）
  getStockNews(code).then(({ data }) => { newsData.value = data }).catch(() => {})
  getStockNewsHistory(code, 30).then(({ data }) => { newsHistory.value = data.history || [] }).catch(() => {})
  try {
    // ★★ 2026-11-01（提速 A：后端评分**不再阻塞首屏**）：
    //   实测 `/score/{symbol}` 冷启动 **13.2s**、热态 **1.9~2.7s**（其中
    //   `get_cached_klines` 首次 3.5s），而本地评分命中时它**只有 `rank_context`
    //   一个字段有用**（原注释自述"本地包命中则丢弃后端结果"）。
    //   原实现把它放进 `Promise.allSettled` ⇒ 首屏陪跑 2~13 秒，只为补一个榜单排位。
    //   ⇒ 改为：**先发出去但不等**，本地命中就用本地的、结果到了后台补 rank_context；
    //     只有本地不可用时才 `await` 它（那条路径本来就必须等）。
    // 第一批只等**轻接口**（单只行情 ~20-70ms / 支撑阻力 / RSI）
    const [info, sr, rsi] = await Promise.allSettled([
      getStockRealtime(code),
      getSupportResistance(code),
      getRSISignals(code),
    ])
    if (info.status === 'fulfilled') stockInfo.value = info.value.data || {}
    if (sr.status === 'fulfilled' && sr.value.data) supportResistance.value = sr.value.data.data
    if (rsi.status === 'fulfilled' && rsi.value.data) rsiSignals.value = rsi.value.data.data

    // ★ 附加上下文（精算榜定位 / 龙虎榜 / 防御属性）—— 纯点查，**后端 ~14ms**。
    //   与"完整评分"（1.7s）分开：本地评分已覆盖 total_score/dimensions/
    //   summary/mainforce/trend_health/gate，只缺这几个字段。
    //   放在第一批之后发，是为了拿到 `name` 一并传过去（省后端一次外呼）。
    const ctxTask = getScoreContext(code, stockInfo.value.name || '')
      .then((r) => (r && r.data) || null)
      .catch(() => null)

    const local = await tryLoadLocalAll()
    if (local.score) {
      // 等 ctx（最多 14ms，通常已就绪）——**不用回调补字段**，避免"ctx 比本地快、
      // 回填时 scoreData 还是空值"的竞态。
      const ctx = await ctxTask
      scoreData.value = {
        ...local.score,
        ...(ctx ? {
          ...(ctx.rank_context ? { rank_context: ctx.rank_context } : {}),
          ...(ctx.lhb ? { lhb: ctx.lhb } : {}),
          ...(ctx.defensive_attr ? { defensive_attr: ctx.defensive_attr } : {}),
        } : {}),
      }
    } else {
      // 本地不可用（未下 K 线包 / 包过期 / 该股不在包内）⇒ 只能走后端完整精算。
      // ⚠️ 这是唯一会慢（1.7s~13s）的路径，也是 `/score/{symbol}` 保留的意义。
      try {
        const { data } = await getStockScore(code)
        if (data) scoreData.value = data
      } catch (e) { console.warn('[detail] 后端精算评分失败:', e?.message || e) }
    }
    if (local.klines) {
      klineData.value = local.klines
      technicalData.value = local.technical
    }
  } catch (e) { console.error(e) }

  // ★ 2026-10-25（提速 2/2）：基本面挪出关键路径——它只渲染"基本面"页签（非默认），
  //    却曾是第一批并行里最慢的一个（实测 2.25s 拖高整墙）。改为首屏放开后预取
  //    （不 await），切到基本面页签时大概率已就绪；失败静默（tab 有空态兜底）。
  getStockFundamental(code)
    .then(({ data }) => { fundamental.value = data || {} })
    .catch(() => {})

  // 先放开首屏（默认页签是"评分"，不依赖 K 线容器）；K 线数据并行加载，
  // 切到 K 线页签时由 watch(activeTab) 补渲染——数据已就绪则立即出图，
  // 用户抢先切页签（数据未回）时 loadKline 完成后也会兜底重画
  loaded.value = true
  if (!klineData.value.length) await loadKline()

  // 评分 vs 价格历史（独立加载，失败静默——数据积累需要时间）
  getRankHistory(code, 30)
    .then(({ data }) => {
      rankHistoryData.value = data
      nextTick(renderRankHistory)
    })
    .catch(() => {})

  window.addEventListener('resize', () => charts.forEach(c => c && c.resize()))
})

// ══════════════════════════════════════════════════════════════════════════
// ★ 2026-12-05（P0-1）：详情页交易操作条 —— 从"信息终点"变"操作枢纽"
//   全部复用战法页同款 API 与口径，不引入新的数据模型。
// ══════════════════════════════════════════════════════════════════════════
function actAddPlan() {
  const price = Number(stockInfo.value.price || 0)
  if (!(price > 0)) { showTradeToast('现价未就绪，稍后再试'); return }
  // 支撑/阻力取**最近的那一档**（computed 已排序）；没有就用现价 ±3%
  //   ⚠️ `supportResistance` 顶层没有 support/resistance 标量字段 ——
  //       只有 `levels[]`，别再读错（会在计划里建出 0 元止损）。
  const sup = Number(supportLevels.value?.[0]?.price || 0) || price * 0.97
  const res = Number(resistanceLevels.value?.[0]?.price || 0) || price * 1.03
  const stop = sup < price ? sup : price * 0.98
  const target = res > price ? res : price * 1.035
  addPlan({
    code,
    name: stockInfo.value.name || code,
    buy_price: price,
    stop_loss: Number(stop.toFixed(2)),
    target: Number(target.toFixed(2)),
    reason: `个股详情页快捷建计划（${new Date().toLocaleDateString('zh-CN')}）`,
    expected: `目标涨幅 ${((target - price) / price * 100).toFixed(1)}%`,
  })
  showTradeToast(`已创建交易计划：${stockInfo.value.name || code}`)
}

async function actAddPool() {
  try {
    await addTTradePool([code], `详情页加入 ${new Date().toLocaleDateString('zh-CN')}`)
    showTradeToast(`已加入做T池：${stockInfo.value.name || code}`)
  } catch (e) {
    showTradeToast(e?.response?.data?.detail || '加入做T池失败')
  }
}

async function actIngestPaper() {
  try {
    await manualIngestPaper({ strategy_name: '详情页录入', code })
    showTradeToast(`已录入模拟盘：${stockInfo.value.name || code}`)
  } catch (e) {
    showTradeToast(e?.response?.data?.detail || '录入模拟盘失败')
  }
}

onBeforeUnmount(() => {
  // ★ 2026-11-01：必须停订阅，否则离开页面后仍占着全站那条 12 秒调度器
  //   （`useFastQuotes` 靠引用计数决定是否清定时器，不停会一直有订阅者）
  fastQuotes.stop()
  clearTimeout(_toastTimer)   // ★ 2026-12-05：交易操作 Toast
  charts.forEach(c => c && c.dispose())
  charts = []
})

watch(() => route.params.code, () => { window.location.reload() })
</script>
