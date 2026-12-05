<template>
  <div class="fade-in space-y-4">
    <!-- 顶部：标题 + 操作 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div class="flex items-center gap-3">
          <h2 class="text-lg font-bold">我的持仓</h2>
          <!-- ★ 2026-12-05（P0-2）：三套仓位统一标识 —— 本页是**唯一能真实卖出**的那套 -->
          <span class="text-xs font-semibold" :class="POSITION_KIND.real.cls"
                :title="POSITION_KIND.real.desc">
            {{ POSITION_KIND.real.mark }} {{ POSITION_KIND.real.label }}
          </span>
          <span class="text-xs text-muted">{{ summary.count }} 只</span>
          <span v-if="summary.triggeredCount > 0"
            class="px-2 py-0.5 rounded-full text-xs bg-red-500/20 text-red-400">
            {{ summary.triggeredCount }} 只触发提醒
          </span>
        </div>
        <div class="flex items-center gap-2">
          <!-- 通知开关：不支持 Notification API 时隐藏；权限被拒时禁用 -->
          <button v-if="notifSupported"
            @click="toggleNotification"
            :disabled="notifPermission === 'denied'"
            :class="notifEnabled
              ? 'bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30'
              : 'bg-white/5 text-muted hover:text-gray-200'"
            :title="notifPermission === 'denied'
              ? '浏览器通知权限已被拒绝，请在浏览器设置中允许本站点通知'
              : (notifEnabled ? '通知已开启，点击关闭' : '开启桌面通知：持仓止损/止盈/急涨急跌等事件会推送到桌面')
                + '（统一管理见顶栏 🔔）'"
            class="px-3 py-1 rounded text-xs transition-colors disabled:opacity-40 disabled:cursor-not-allowed">
            {{ notifEnabled ? '🔔 通知已开' : '🔔 开启通知' }}
          </button>
          <span class="text-xs" :class="tradingNow ? 'text-emerald-400' : 'text-muted'"
            :title="tradingNow ? '当前为交易时段，每30秒自动刷新' : '非交易时段，数据不变化，已停止自动刷新'">
            {{ tradingNow ? '● 交易中（自动刷新）' : '○ 已休市（已暂停）' }}
          </span>
          <span v-if="tradingNow && countdown > 0" class="text-xs text-muted">{{ countdown }}s 后刷新</span>
          <span v-else-if="loading" class="text-xs text-muted">刷新中...</span>
          <button @click="refresh" :disabled="loading"
            class="px-3 py-1 rounded text-xs bg-accent/15 text-accent hover:bg-accent/25 transition-colors disabled:opacity-50">
            {{ loading ? '加载中...' : '刷新' }}
          </button>
          <button @click="toggleAddForm" class="px-3 py-1 rounded text-xs bg-emerald-500/15 text-emerald-400 hover:bg-emerald-500/25 transition-colors">
            {{ showAddForm ? '收起' : '+ 添加持仓' }}
          </button>
          <button @click="exportJSON" class="px-3 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200 transition-colors">导出</button>
          <label class="px-3 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200 transition-colors cursor-pointer">
            导入
            <input type="file" accept=".json" class="hidden" @change="handleImport"/>
          </label>
        </div>
      </div>
    </div>

    <!-- 汇总卡片 -->
    <div v-if="positions.length" class="grid grid-cols-2 md:grid-cols-5 gap-3">
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs text-muted">总市值</div>
        <div class="text-lg font-bold mt-1">{{ formatMoney(summary.totalMarketValue) }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs text-muted">总成本</div>
        <div class="text-lg font-bold mt-1">{{ formatMoney(summary.totalCost) }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs text-muted">浮动盈亏</div>
        <div class="text-lg font-bold mt-1" :class="summary.totalProfit >= 0 ? 'text-rise' : 'text-fall'">
          {{ summary.totalProfit >= 0 ? '+' : '' }}{{ formatMoney(summary.totalProfit) }}
        </div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs text-muted">总收益率</div>
        <div class="text-lg font-bold mt-1" :class="summary.totalProfitPct >= 0 ? 'text-rise' : 'text-fall'">
          {{ summary.totalProfitPct >= 0 ? '+' : '' }}{{ summary.totalProfitPct.toFixed(2) }}%
        </div>
      </div>
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs text-muted">市场温度 · 总仓位上限</div>
        <div class="mt-1 flex items-center gap-2">
          <span class="text-lg font-bold" :class="tempColor(marketTemp?.level)">
            {{ marketTemp?.level || '-' }}
          </span>
          <span v-if="marketTemp?.level" class="text-sm text-accent font-bold">
            {{ tempLimit(marketTemp.level) }}%
          </span>
        </div>
      </div>
    </div>

    <!-- ★★ 2026-11-25 分级观察（用户："每天都要盯好几个股票，顾不过来，也不知道支撑位和
         阻力位，上涨是正常的还是套人的"）
       · 支撑/阻力 = 箱体下沿/上沿；位置用**实时价**重算
       · `rise` 是上涨质量**证据**（量能/主力/位置/上影线），不是买卖建议
       · 与下方「出场建议」分工：那边是行动（清仓/减仓/持有），这边是证据
       · 只在有数据时显示，且按严重度排序（警戒→留意→正常） -->
    <div v-if="tierRows.length" class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-2 mb-3">
        <div class="flex items-center gap-2">
          <h3 class="text-sm font-semibold">分级观察</h3>
          <!-- ★★★ 2026-12-06（H3）：口径标识 —— 本页的"支撑/阻力"是**箱体上下沿**，
               与个股详情页的"策略关键位"（多档密集成交）不是同一回事。 -->
          <span class="px-1.5 py-0.5 rounded text-[10px] border"
                :class="levelSourceCls('range')" :title="LEVEL_SOURCE.range.desc">
            {{ LEVEL_SOURCE.range.short }}
          </span>
          <span v-if="tierCounts.alert" class="px-2 py-0.5 rounded-full text-[10px] bg-red-500/20 text-red-400">
            {{ tierCounts.alert }} 警戒
          </span>
          <span v-if="tierCounts.watch" class="px-2 py-0.5 rounded-full text-[10px] bg-amber-500/20 text-amber-400">
            {{ tierCounts.watch }} 留意
          </span>
          <span v-if="tierCounts.safe" class="px-2 py-0.5 rounded-full text-[10px] bg-emerald-500/15 text-emerald-400">
            {{ tierCounts.safe }} 正常
          </span>
          <span v-if="tierCounts.unknown" class="text-[10px] text-muted">{{ tierCounts.unknown }} 无数据</span>
        </div>
        <span class="text-[10px] text-muted cursor-help" :title="tierNote">口径 ⓘ</span>
      </div>

      <div class="space-y-1.5">
        <div v-for="r in tierRows" :key="r.code"
          class="flex items-start gap-2 text-xs border-l-2 pl-2 py-1 hover:bg-white/[0.03] cursor-pointer"
          :class="tierBorder(r.tier)" @click="goDetail(r.code)">
          <!-- 分级徽章 -->
          <span class="shrink-0 w-[3.2em] text-[10px] font-medium" :class="tierColor(r.tier)">
            {{ r.tier_cn }}
          </span>
          <!-- 名称 + 价格 -->
          <div class="shrink-0 w-32">
            <div class="text-gray-200 truncate">{{ r.name }}</div>
            <div class="font-mono text-[10px] text-muted">{{ r.code }}</div>
          </div>
          <div class="shrink-0 w-24 font-mono">
            <span :class="pctCls(r.chg_pct)">{{ r.price != null ? r.price : '—' }}</span>
            <span class="text-[10px] ml-1" :class="pctCls(r.chg_pct)">
              {{ r.chg_pct != null ? (r.chg_pct >= 0 ? '+' : '') + r.chg_pct.toFixed(2) + '%' : '' }}
            </span>
          </div>
          <!-- 位置：距支撑/阻力（措辞明确 —— "已破" 不能写成 "+1.9%"，那会被读成涨幅） -->
          <div class="shrink-0 w-44 text-[10px] text-muted">
            <span v-if="r.support != null">
              支撑 {{ r.support }}
              <span v-if="r.dist_support_pct != null"
                :class="r.dist_support_pct < 0 ? 'text-red-400' : 'text-gray-300'">
                {{ r.dist_support_pct < 0
                  ? '已破 ' + Math.abs(r.dist_support_pct).toFixed(1) + '%'
                  : '下方 ' + r.dist_support_pct.toFixed(1) + '%' }}
              </span>
            </span>
            <span v-else>支撑 —</span>
            <span class="mx-1 opacity-40">/</span>
            <span v-if="r.resistance != null">
              阻力 {{ r.resistance }}
              <span v-if="r.dist_resistance_pct != null" class="text-gray-300">
                {{ r.dist_resistance_pct < 0
                  ? '已越 ' + Math.abs(r.dist_resistance_pct).toFixed(1) + '%'
                  : '上方 ' + r.dist_resistance_pct.toFixed(1) + '%' }}
              </span>
            </span>
            <span v-else>阻力 —</span>
          </div>
          <!-- 箱体位置条 -->
          <div class="shrink-0 w-16">
            <div class="h-1.5 bg-white/10 rounded-full overflow-hidden" title="箱体位置">
              <div class="h-full rounded-full"
                :class="posBarCls(r.pos_in_range)"
                :style="{ width: posWidth(r.pos_in_range) }"></div>
            </div>
          </div>
          <!-- 上涨质量 -->
          <div class="flex-1 min-w-0 text-[10px]"
            :title="riseTip(r)">
            <span v-if="r.rise && r.rise.signals && r.rise.signals.length"
              :class="r.rise.n_bad >= 2 && r.rise.n_good === 0 ? 'text-red-400/90' : (r.rise.n_bad ? 'text-amber-400/90' : 'text-emerald-400/80')">
              {{ r.rise.verdict }}
            </span>
            <span v-else class="text-muted">上涨质量：无数据</span>
            <span v-if="r.tier_reason" class="text-muted ml-2 truncate">{{ r.tier_reason }}</span>
          </div>
        </div>
      </div>
      <div v-if="tierLiveAt" class="text-[10px] text-muted mt-2">
        实时价 {{ tierLiveAt }} · 箱体截至 {{ tierDate }} · 资金 {{ tierFundsDate || '—' }}
      </div>
    </div>

    <!-- 添加/编辑持仓表单 -->
    <div v-if="showAddForm" class="bg-card border border-border rounded-lg p-4 fade-in">
      <h3 class="text-sm font-semibold mb-3">{{ editingCode ? '编辑持仓' : '添加持仓' }}</h3>
      <div class="grid grid-cols-1 md:grid-cols-5 gap-3">
        <!-- 代码搜索 -->
        <div class="relative md:col-span-2">
          <label class="text-xs text-muted">股票代码 / 名称</label>
          <input v-model="form.code" @input="onCodeSearch" @focus="showSearchDropdown = true" @blur="hideDropdown"
            placeholder="输入代码或名称搜索"
            :disabled="!!editingCode"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm disabled:opacity-50 focus:outline-none focus:border-accent/50"/>
          <div v-if="showSearchDropdown && searchResults.length"
            class="absolute z-50 top-full mt-1 left-0 right-0 bg-card border border-border rounded shadow-lg max-h-48 overflow-auto">
            <div v-for="r in searchResults" :key="r.code" @mousedown.prevent="pickStock(r)"
              class="px-3 py-1.5 text-xs hover:bg-white/5 cursor-pointer flex justify-between">
              <span>{{ r.name }}</span>
              <span class="text-muted font-mono">{{ r.code }}</span>
            </div>
          </div>
        </div>
        <div>
          <label class="text-xs text-muted">成本价</label>
          <input v-model.number="form.cost" type="number" step="0.001" placeholder="0.00"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div>
          <label class="text-xs text-muted">股数</label>
          <input v-model.number="form.shares" type="number" step="100" placeholder="0"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
        <div>
          <label class="text-xs text-muted">备注（可选）</label>
          <input v-model="form.note" placeholder="如：长线/短线"
            class="w-full mt-1 bg-bg border border-border rounded px-2 py-1 text-sm focus:outline-none focus:border-accent/50"/>
        </div>
      </div>
      <div class="flex gap-2 mt-3">
        <button @click="submitForm"
          class="px-4 py-1 rounded text-xs bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30 transition-colors">
          {{ editingCode ? '保存' : '添加' }}
        </button>
        <button @click="resetForm"
          class="px-4 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200 transition-colors">取消</button>
        <span v-if="formError" class="text-xs text-red-400 self-center">{{ formError }}</span>
      </div>
    </div>

    <!-- 空状态 -->
    <div v-if="!positions.length" class="bg-card border border-border rounded-lg p-12 text-center text-muted">
      <div class="text-sm">还没有持仓，点击右上角「添加持仓」开始监控</div>
    </div>

    <!-- 持仓表格 -->
    <div v-else class="bg-card border border-border rounded-lg overflow-hidden overflow-x-auto">
      <table class="w-full text-sm whitespace-nowrap">
        <thead>
          <tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2.5 px-3">名称/代码</th>
            <th class="text-right py-2.5 px-3">现价</th>
            <!-- ★ 2026-11-08（G2）：量比列（快照 [49] 已解析） -->
            <th class="text-right py-2.5 px-3" title="量比=现成交量/近5日同期均量">量比</th>
            <th class="text-right py-2.5 px-3">今日</th>
            <th class="text-right py-2.5 px-3">成本价</th>
            <th class="text-right py-2.5 px-3">股数</th>
            <th class="text-right py-2.5 px-3">市值</th>
            <th class="text-right py-2.5 px-3">浮动盈亏</th>
            <th class="text-center py-2.5 px-3">评分</th>
            <th class="text-center py-2.5 px-3">趋势健康</th>
            <th class="text-center py-2.5 px-3">今日预测</th>
            <th class="text-left py-2.5 px-3">智能建议</th>
            <th class="text-center py-2.5 px-3">建议仓位</th>
            <th class="text-center py-2.5 px-3">操作</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in tableRows" :key="row.position.code">
          <tr
            class="border-b border-border/50 hover:bg-white/3 transition-colors"
            :class="rowBorderClass(row)">
            <!-- 名称/代码 -->
            <td class="py-2 px-3">
              <div class="cursor-pointer hover:text-accent transition-colors inline-block" @click="goDetail(row.position.code)">{{ row.position.name }}</div>
              <div class="text-muted font-mono text-xs">
                <a :href="xqUrl(row.position.code)" target="_blank" rel="noopener"
                   class="hover:text-accent hover:underline"
                   title="在雪球查看">{{ row.position.code }}</a>
              </div>
              <span v-if="newsScores[row.position.code]" class="inline-block mt-0.5 px-1.5 py-0.5 rounded text-[10px]"
                :class="newsBadgeClass(newsScores[row.position.code].level)"
                :title="`消息面 ${newsScores[row.position.code].score} 分（关键词规则打分，独立维度不进总分）`">
                消息 {{ newsScores[row.position.code].level_text }}
              </span>
              <div v-if="row.position.note" class="text-[10px] text-muted mt-0.5">{{ row.position.note }}</div>
            </td>
            <!-- 现价 -->
            <td class="py-2 px-3 text-right font-mono">
              <span v-if="row.realtime">{{ row.realtime.price }}</span>
              <span v-else class="text-muted">-</span>
            </td>
            <!-- 量比（G2）：≥1.5 放量红 / ≤0.6 缩量灰 -->
            <td class="py-2 px-3 text-right font-mono text-xs">
              <span v-if="row.realtime?.volume_ratio"
                    :class="row.realtime.volume_ratio >= 1.5 ? 'text-red-400' : (row.realtime.volume_ratio <= 0.6 ? 'text-muted' : '')">
                {{ row.realtime.volume_ratio }}</span>
              <span v-else class="text-muted">-</span>
            </td>
            <!-- 今日涨跌 -->
            <td class="py-2 px-3 text-right font-mono text-xs">
              <span v-if="row.realtime" :class="row.realtime.change_pct >= 0 ? 'text-rise' : 'text-fall'">
                {{ row.realtime.change_pct >= 0 ? '+' : '' }}{{ row.realtime.change_pct }}%
              </span>
              <span v-else class="text-muted">-</span>
            </td>
            <!-- 成本价 -->
            <td class="py-2 px-3 text-right font-mono">{{ row.position.cost }}</td>
            <!-- 股数 -->
            <td class="py-2 px-3 text-right font-mono">{{ row.position.shares }}</td>
            <!-- 市值 -->
            <td class="py-2 px-3 text-right font-mono">{{ formatMoney(row.profit.marketValue) }}</td>
            <!-- 浮动盈亏 -->
            <td class="py-2 px-3 text-right">
              <div class="font-mono" :class="row.profit.profit >= 0 ? 'text-rise' : 'text-fall'">
                {{ row.profit.profit >= 0 ? '+' : '' }}{{ formatMoney(row.profit.profit) }}
              </div>
              <div class="text-xs font-mono" :class="row.profit.profitPct >= 0 ? 'text-rise' : 'text-fall'">
                {{ row.profit.profitPct >= 0 ? '+' : '' }}{{ row.profit.profitPct.toFixed(2) }}%
              </div>
            </td>
            <!-- 评分 -->
            <td class="py-2 px-3 text-center">
              <span v-if="row.score" class="px-2 py-0.5 rounded-full text-xs"
                :class="scoreBadgeClass(row.score)">
                {{ row.score.signal }} {{ row.score.total_score }}
              </span>
              <span v-else class="text-muted text-xs">-</span>
            </td>
            <!-- 趋势健康度：5 格指示器（本地计算，复用 technical） -->
            <td class="py-2 px-3 text-center">
              <div v-if="row.trendHealth?.verdict" class="inline-flex flex-col items-center gap-1">
                <div class="flex gap-0.5">
                  <span v-for="i in 5" :key="i" class="w-2.5 h-2.5 rounded-full"
                    :class="i <= (row.trendHealth.score || 0)
                      ? healthDotColor(row.trendHealth.score)
                      : 'bg-gray-700'"
                    :title="healthDetail(row.trendHealth)"></span>
                </div>
                <span class="text-[10px]" :class="healthVerdictColor(row.trendHealth.verdict)">
                  {{ row.trendHealth.verdict }}
                </span>
              </div>
              <span v-else class="text-muted text-xs">-</span>
            </td>
            <!-- 今日预测：点击 badge 展开/收起手风琴详情 -->
            <td class="py-2 px-3 text-center">
              <div v-if="row.prediction && !row.prediction.error" class="inline-flex flex-col items-center gap-0.5">
                <span class="px-2 py-0.5 rounded-full text-[10px] font-bold cursor-pointer whitespace-nowrap transition-colors"
                  :class="[predBadgeClass(row.prediction), expandedPredCode === row.position.code ? 'ring-1 ring-accent/60' : '']"
                  @click="togglePrediction(row.position.code)"
                  :title="expandedPredCode === row.position.code ? '点击收起预测详情' : '点击展开今日预测详情'">
                  {{ predLabel(row.prediction) }} {{ expandedPredCode === row.position.code ? '▲' : '▼' }}
                </span>
                <!-- 偏离度指示 -->
                <span v-if="row.predDeviation"
                  class="text-[9px]"
                  :class="row.predDeviation.level === 'critical' ? 'text-red-400' : row.predDeviation.level === 'alert' ? 'text-amber-400' : 'text-muted'">
                  {{ row.predDeviation.text }}
                </span>
              </div>
              <span v-else-if="row.prediction?.error" class="text-muted text-[10px]">预测失败</span>
              <span v-else-if="row.loadingPred" class="text-muted text-[10px]">计算中...</span>
              <span v-else class="text-muted text-xs">-</span>
            </td>
            <!-- 智能建议：结合趋势健康+盈亏+评分 -->
            <td class="py-2 px-3">
              <div class="text-xs font-semibold" :class="posActionClass(row.posAction)">
                {{ row.posAction.action }}
              </div>
              <div class="text-[10px] text-muted leading-tight">{{ row.posAction.reason }}</div>
            </td>
            <!-- 建议仓位 -->
            <td class="py-2 px-3 text-center">
              <div v-if="row.posSize" class="text-xs">
                <span class="font-bold text-accent">{{ row.posSize.perStock }}%</span>
                <div class="text-[10px] text-muted">总限{{ row.posSize.totalLimit }}%</div>
              </div>
              <span v-else class="text-muted text-xs">-</span>
            </td>
            <!-- 操作 -->
            <td class="py-2 px-3 text-center whitespace-nowrap">
              <button @click="editPosition(row.position)"
                class="text-xs text-accent hover:underline mr-2">编辑</button>
              <button @click="confirmRemove(row.position)"
                class="text-xs text-red-400 hover:underline">删除</button>
            </td>
          </tr>
          <!-- 手风琴展开行：今日预测详情（点击 badge 展开/收起） -->
          <tr v-if="expandedPredCode === row.position.code && row.prediction && !row.prediction.error"
            class="border-b border-border/50 bg-white/2">
            <td colspan="13" class="px-4 py-3">
              <div class="fade-in">
                <!-- 头部 -->
                <div class="flex items-center justify-between flex-wrap gap-2 mb-2">
                  <div class="flex items-center gap-2 flex-wrap">
                    <span class="text-xs font-semibold text-gray-200">📊 今日预测详情</span>
                    <span class="text-[10px] text-muted">{{ row.prediction.date }} 数据 · 置信度 {{ confidenceLabel(row.prediction.confidence) }}</span>
                  </div>
                  <button @click="togglePrediction(row.position.code)"
                    class="text-[10px] text-muted hover:text-gray-200 transition-colors">收起 ▲</button>
                </div>
                <!-- 摘要 -->
                <div class="text-xs text-gray-300 mb-3 whitespace-normal break-words">{{ row.prediction.summary }}</div>
                <!-- 偏离度警示 -->
                <div v-if="row.predDeviation" class="mb-3 px-3 py-2 rounded-lg text-xs whitespace-normal break-words"
                  :class="row.predDeviation.level === 'critical' ? 'bg-red-500/10 border border-red-500/30 text-red-300' : row.predDeviation.level === 'alert' ? 'bg-amber-500/10 border border-amber-500/30 text-amber-300' : 'bg-blue-500/10 border border-blue-500/30 text-blue-300'">
                  {{ row.predDeviation.level === 'info' ? 'ℹ' : '⚠' }} {{ row.predDeviation.text }}
                </div>
                <!-- 三场景卡片 -->
                <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                  <div v-if="row.prediction.scenarios.bullish"
                    class="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3">
                    <div class="text-xs font-bold text-emerald-400 mb-1">▲ 看涨 {{ row.prediction.scenarios.bullish.probability }}%</div>
                    <div class="text-[11px] text-gray-300 leading-relaxed whitespace-normal break-words">{{ row.prediction.scenarios.bullish.strategy }}</div>
                    <div class="text-[10px] text-gray-500 mt-2 whitespace-normal break-words">
                      目标 {{ row.prediction.scenarios.bullish.targetPrice }}<template v-if="row.prediction.scenarios.bullish.targetPrice2"> / {{ row.prediction.scenarios.bullish.targetPrice2 }}</template> · 止损 {{ row.prediction.scenarios.bullish.stopLoss }}
                    </div>
                    <div class="text-[10px] text-gray-500 mt-1 whitespace-normal break-words">触发：{{ row.prediction.scenarios.bullish.triggers.join('、') }}</div>
                  </div>
                  <div v-if="row.prediction.scenarios.sideways"
                    class="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3">
                    <div class="text-xs font-bold text-amber-400 mb-1">◆ 震荡 {{ row.prediction.scenarios.sideways.probability }}%</div>
                    <div class="text-[11px] text-gray-300 leading-relaxed whitespace-normal break-words">{{ row.prediction.scenarios.sideways.strategy }}</div>
                    <div class="text-[10px] text-gray-500 mt-2 whitespace-normal break-words">区间 {{ row.prediction.scenarios.sideways.range[0] }} ~ {{ row.prediction.scenarios.sideways.range[1] }}</div>
                    <div class="text-[10px] text-gray-500 mt-1 whitespace-normal break-words">触发：{{ row.prediction.scenarios.sideways.triggers.join('、') }}</div>
                  </div>
                  <div v-if="row.prediction.scenarios.bearish"
                    class="rounded-lg border border-red-500/30 bg-red-500/5 p-3">
                    <div class="text-xs font-bold text-red-400 mb-1">▼ 看跌 {{ row.prediction.scenarios.bearish.probability }}%</div>
                    <div class="text-[11px] text-gray-300 leading-relaxed whitespace-normal break-words">{{ row.prediction.scenarios.bearish.strategy }}</div>
                    <div class="text-[10px] text-gray-500 mt-2 whitespace-normal break-words">支撑 {{ row.prediction.scenarios.bearish.support1 }}<template v-if="row.prediction.scenarios.bearish.support2"> / {{ row.prediction.scenarios.bearish.support2 }}</template></div>
                    <div class="text-[10px] text-gray-500 mt-1 whitespace-normal break-words">触发：{{ row.prediction.scenarios.bearish.triggers.join('、') }}</div>
                  </div>
                </div>
                <!-- 监控阈值 + 支撑阻力 -->
                <div class="grid grid-cols-1 md:grid-cols-2 gap-3 mt-3">
                  <div v-if="row.prediction.deviation?.thresholds?.length" class="rounded-lg border border-border p-3">
                    <div class="text-[10px] text-gray-500 mb-1.5">偏离度监控阈值（基准价 {{ row.prediction.price }}）</div>
                    <div v-for="t in row.prediction.deviation.thresholds" :key="t.direction + t.breakPrice"
                      class="text-[11px] leading-relaxed whitespace-normal break-words">
                      <span :class="t.direction === 'up' ? 'text-emerald-500' : 'text-red-400'">{{ t.direction === 'up' ? '↑' : '↓' }}</span>
                      <span class="text-gray-300 font-mono">{{ t.breakPrice }}</span>
                      <span class="text-gray-500">({{ t.changePct > 0 ? '+' : '' }}{{ t.changePct }}%)</span>
                      <span class="text-gray-500">→ {{ t.action }}</span>
                    </div>
                  </div>
                  <div class="rounded-lg border border-border p-3">
                    <div class="text-[10px] text-gray-500 mb-1.5">支撑 / 阻力位</div>
                    <div class="text-[11px] leading-relaxed whitespace-normal break-words">
                      <span class="text-gray-400">支撑：</span>
                      <span v-if="row.prediction.supportResistance?.supports?.length" class="text-gray-300">
                        {{ row.prediction.supportResistance.supports.map(s => `${s.name} ${s.price}`).join('、') }}
                      </span>
                      <span v-else class="text-gray-500">-</span>
                    </div>
                    <div class="text-[11px] leading-relaxed whitespace-normal break-words">
                      <span class="text-gray-400">阻力：</span>
                      <span v-if="row.prediction.supportResistance?.resistances?.length" class="text-gray-300">
                        {{ row.prediction.supportResistance.resistances.map(r => `${r.name} ${r.price}`).join('、') }}
                      </span>
                      <span v-else class="text-gray-500">-</span>
                    </div>
                  </div>
                </div>
              </div>
            </td>
          </tr>
          </template>
        </tbody>
      </table>
    </div>

    <!-- 规则说明 -->
    <div class="bg-card border border-border rounded-lg p-4 text-xs text-muted">
      <div class="font-semibold text-gray-300 mb-2">
        统一出场建议 · 优先级（后端单一事实源）
        <span class="ml-2 font-normal text-[10px] text-muted">GET /api/user/exit-advice</span>
        <!-- ★ 数据可信度：出场阈值（−8%/RSI/放量）与前端/教练口径已对齐，
             但**未见回测** ⇒ 如实标注「未验证」，不冒充已验证结论。 -->
        <span v-if="verStatus('exit_alert')"
              :class="['ml-1 px-1 py-px rounded border text-[10px] font-normal align-middle',
                       STATUS_STYLE[verStatus('exit_alert').status].cls]"
              :title="verifyTip(verStatus('exit_alert'))">
          {{ STATUS_STYLE[verStatus('exit_alert').status].text }}
        </span>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-1">
        <div><span class="text-red-400">① 清仓</span>：闸门禁止持仓（defensive / 主力出货）</div>
        <div><span class="text-red-400">② 清仓</span>：浮亏 ≤ {{ ALERT_CONFIG.stopLossPct }}% 硬止损</div>
        <div><span class="text-red-400">③ 清仓</span>：技术面紧急（跌破止损价 / 跌破强支撑）</div>
        <div><span class="text-amber-400">④ 减仓⅓</span>：自阶段高点回撤 ≥ {{ ALERT_CONFIG.trailingDrawdownPct }}%（移动止盈）</div>
        <div><span class="text-amber-400">⑤ 减仓½</span>：技术面警告（RSI 超买回落 / 放量下跌）</div>
        <div><span class="text-amber-400">⑥ 减仓½</span>：浮盈 ≥ +{{ ALERT_CONFIG.takeProfitPct }}% 硬止盈</div>
        <div><span class="text-amber-400">⑦ 减仓½</span>：主力阶段为『出货』</div>
        <div><span class="text-amber-400">⑧ 关注减仓</span>：综合评分 ≤ {{ ALERT_CONFIG.scoreSellThreshold }}</div>
        <div><span class="text-muted">⑨ 持有</span>：以上均未触发</div>
        <div><span class="text-emerald-400">可加仓</span>：闸门三条件就绪且已有浮盈</div>
      </div>
      <div class="mt-2 text-[10px]">
        ★ 建议列由后端统一仲裁（组合面 portfolio_radar + 技术面 exit_alert + 移动止盈），
        与工作台「持仓预案」同源，<span class="text-gray-300">不再各处各算一套</span>。
        后端不可用时回退本地口径，并在理由末尾标注「本地口径·降级」。
      </div>
      <div class="mt-3 pt-3 border-t border-border">
        <div class="font-semibold text-gray-300 mb-1">趋势健康度 5 维度</div>
        <div class="grid grid-cols-2 md:grid-cols-5 gap-2">
          <div>① <span class="text-gray-300">量能</span>：回调时缩量=健康</div>
          <div>② <span class="text-gray-300">支撑</span>：守住MA20/MA60</div>
          <div>③ <span class="text-gray-300">深度</span>：回调<8%正常</div>
          <div>④ <span class="text-gray-300">动量</span>：MACD DIF>0</div>
          <div>⑤ <span class="text-gray-300">均线</span>：MA5>MA20</div>
        </div>
        <div class="mt-1">≥4/5 趋势健康 → 洗盘概率大，拿住；≤2/5 趋势恶化 → 真跌概率大，减仓</div>
      </div>
      <div class="mt-3 pt-3 border-t border-border">
        <div class="font-semibold text-gray-300 mb-1">刷新频率</div>
        <div>交易时段（工作日 9:30-11:30 / 13:00-15:00）每 30 秒刷新；其余时间每 5 分钟刷新一次，避免无意义请求。</div>
      </div>
      <div class="mt-2 pt-3 border-t border-border">
        <div class="font-semibold text-gray-300 mb-1">桌面通知</div>
        <div>点击右上角「🔔 开启通知」授权后，上述事件（含急涨急跌）触发时会推送桌面通知。<span class="text-amber-400">同一事件仅在"触发"时推一次，不会刷屏。</span>止损等紧急通知需手动关闭。</div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getStockRealtime, getStockScore, searchStock, getStockTechnical, getTierWatch } from '../api'
import { useNewsBadges } from '../composables/useNewsBadges'
import { useFastQuotes } from '../composables/useFastQuotes'
import {
  addPosition, removePosition, updatePosition,
  calcProfit, evaluateAlerts, evaluatePositionAction, updateHighWaterMark, useSummary,
  exportJSON, importJSON, usePortfolio, ALERT_CONFIG,
  isTradingTime, getRefreshInterval,
} from '../composables/usePortfolio'
import { getUserPositionSizing, getUserExitAdvice } from '../api'
// ★ 2026-12-06（H4）：市场温度共享缓存（本页只读它做仓位建议）
import { getMarketTemperatureCached as getMarketTemperature } from '../composables/useMarketSessionState'
// ★ 2026-09-27 数据可信度标注（出场阈值属规则设定，未见回测 ⇒ 如实标「未验证」）
import { useVerification, STATUS_STYLE, verifyTip } from '../composables/useVerification'
import {
  supported as notifSupported, permission as notifPermission,
  enabled as notifEnabled, requestPermission, disable as disableNotification,
  checkAndNotify,
} from '../composables/useNotifications'
import { xqUrl, POSITION_KIND, LEVEL_SOURCE, levelSourceCls } from '../composables/displayMeta'
import { generatePrediction } from '../utils/predictionEngine'
import { calcTrendHealth } from '../utils/trendHealth'

const router = useRouter()

// ── 通知开关 ──
async function toggleNotification() {
  if (notifEnabled.value) {
    // 已开启 → 关闭（仅停止发送，不撤回系统权限）
    disableNotification()
  } else {
    // 未开启 → 申请权限并开启
    const ok = await requestPermission()
    if (!ok && notifPermission.value === 'denied') {
      alert('浏览器通知权限已被拒绝。\n请在浏览器地址栏左侧的"站点信息"中，把"通知"改为"允许"，然后刷新页面重试。')
    }
  }
}

// positions 是全局单例 ref（由 usePortfolio 组合式函数提供）
const { positions } = usePortfolio()

// ── 实时行情 & 评分缓存（响应式，刷新时更新）──
const realtimeMap = ref({})   // { [code]: { price, change_pct, ... } }
// ★ 关键标的快速轮询：持仓股 12 秒批量刷价（盈亏实时感），全池仍慢刷
const fastQuotes = useFastQuotes(
  () => (positions.value || []).map(p => p.code),
  (quotes) => {
    for (const [c, d] of Object.entries(quotes)) {
      realtimeMap.value[c] = { ...(realtimeMap.value[c] || {}), ...d }
    }
  },
)
const scoreMap = ref({})      // { [code]: { total_score, signal, ... } }
const predictionMap = ref({})    // { [code]: { scenarios, deviation, ... } }
const predictionLoading = ref({}) // { [code]: true/false }
const trendHealthMap = ref({})   // { [code]: { score, verdict, details } }（本地计算，复用 technical）
const marketTemp = ref({})    // 市场温度
const sizingMap = ref(null)   // 仓位建议（后端数据联动：regime+宏观+情绪+宽度+主力筹码）
// ★ 2026-09-27 统一出场建议（「什么时候卖」单一事实源，后端 /user/exit-advice）：
//   { [code]: { action, level, reasons[], sources[], tech, radar_alerts } }
//   取代此前本页 evaluatePositionAction 的自算口径 —— 消除「同持仓在工作台说持有、
//   在这里说减仓」的分裂。后端不可用时自动回退本地计算（见 tableRows）。
const exitAdviceMap = ref({})
// 数据可信度（供出场规则卡标注；幂等，失败静默）
const { load: loadVer, statusOf: verStatus } = useVerification()
const loading = ref(false)
const countdown = ref(getRefreshInterval())
const tradingNow = ref(isTradingTime())  // 当前是否交易时段（用于 UI 提示）

// ── ★★ 2026-11-25 分级观察（支撑/阻力 + 上涨质量）──
//   ⚠️ 与 `/user/exit-advice`（下方「出场建议」）分工不同：
//      那边是**行动**（清仓/减仓/持有），这边是**证据**（涨得实不实、离支撑阻力多远）。
//      两者同时展示不矛盾：证据变差时，行动栏通常也会随之变化，但判定口径各自独立。
const tierRows = ref([])
const tierCounts = ref({})
const tierNote = ref('')
const tierLiveAt = ref('')
const tierDate = ref('')
const tierFundsDate = ref('')

async function loadTier() {
  try {
    const codes = (positions.value || []).map(p => p.code)
    const { data } = await getTierWatch(codes)
    tierRows.value = (data && data.items) || []
    tierCounts.value = (data && data.counts) || {}
    tierNote.value = (data && data.note) || ''
    tierLiveAt.value = (data && data.live_as_of) || ''
    tierDate.value = (data && data.date) || ''
    tierFundsDate.value = (data && data.funds_date) || ''
  } catch (e) {
    // 失败静默：分级观察是附加信息，绝不能拖垮主流程（行情/评分照常刷新）
    tierRows.value = []
  }
}

function pctCls(v) {
  if (v == null) return 'text-muted'
  return v >= 0 ? 'text-rise' : 'text-fall'
}
function tierBorder(t) {
  const m = {
    alert: 'border-red-500/70',
    watch: 'border-amber-500/60',
    safe: 'border-emerald-500/30',
    unknown: 'border-white/10',
  }
  return m[t] || 'border-white/10'
}
function tierColor(t) {
  const m = {
    alert: 'text-red-400',
    watch: 'text-amber-400',
    safe: 'text-emerald-400/80',
    unknown: 'text-muted',
  }
  return m[t] || 'text-muted'
}
function posBarCls(p) {
  if (p == null) return 'bg-white/20'
  if (p <= 0.25) return 'bg-amber-500/70'   // 下沿
  if (p >= 0.85) return 'bg-red-500/70'     // 上沿
  return 'bg-emerald-500/60'
}
function posWidth(p) {
  if (p == null) return '0%'
  const v = Math.max(0, Math.min(1, p))
  return (v * 100).toFixed(0) + '%'
}
function riseTip(r) {
  const rise = r.rise || {}
  const sigs = rise.signals || []
  if (!sigs.length) return '无上涨质量证据（箱体/资金/行情数据缺失）'
  const lines = sigs.map(s => '- ' + s.label + '：' + s.why)
  return lines.join('\n') + '\n\n' + (rise.caveat || '')
}
let timer = null

// ── 汇总统计（computed，依赖 realtimeMap）──
const summary = useSummary(realtimeMap)

// ── 表格行数据（computed：合并持仓 + 行情 + 盈亏 + 提醒）──
const tableRows = computed(() => {
  return positions.value.map(p => {
    const realtime = realtimeMap.value[p.code]
    const score = scoreMap.value[p.code]
    // 趋势健康：优先本地计算（复用 technical 那次 K 线），fallback 到 getStockScore 返回值
    const trendHealth = trendHealthMap.value[p.code] || score?.trend_health
    const price = realtime?.price || 0
    const profit = calcProfit(p.cost, p.shares, price)
    const alerts = evaluateAlerts(p, realtime, score)
    // ★ W1.5：建议仓位 + 智能建议数据联动（position_sizing 个股层：regime/主力/筹码）
    const sz = sizingMap.value?.positions?.find(s => s.code === p.code)
    // ★ 2026-09-27「什么时候卖」优先用**后端统一口径**（单一事实源）：
    //   后端 = portfolio_radar（组合面）+ exit_alert（技术面）+ 移动止盈，已做优先级仲裁。
    //   后端不可用（无持仓数据/接口失败）→ 回退本地 evaluatePositionAction，
    //   并在 reason 末尾标注来源，避免用户把降级结果当成统一结论。
    const adv = exitAdviceMap.value[p.code]
    const posAction = adv
      ? {
          action: adv.action,
          level: adv.level || 'info',
          reason: (adv.reasons || []).join('；') || adv.action,
          source: '后端统一口径',
        }
      : (() => {
          const local = evaluatePositionAction(p, score, realtime, sz)
          return { ...local, reason: `${local.reason}（本地口径·降级）`, source: '本地降级' }
        })()
    const posSize = sz
      ? { perStock: sz.suggested_pct, totalLimit: sizingMap.value.total_limit_pct, reason: sz.position_label }
      : null
    const prediction = predictionMap.value[p.code] || null
    let predDeviation = null
    if (prediction && realtime && prediction.price) {
      const curPrice = realtime.price
      // 遍历偏离度阈值，看当前价是否触及/接近
      for (const t of prediction.deviation?.thresholds || []) {
        if (t.direction === 'down' && curPrice <= t.breakPrice) {
          predDeviation = { level: t.level, text: `已触${t.breakPrice}，${t.action}` }
          break
        } else if (t.direction === 'up' && curPrice >= t.breakPrice) {
          predDeviation = { level: 'alert', text: `已破${t.breakPrice}，${t.action}` }
          break
        }
      }
      // 如果没触及阈值但接近（1% 以内），给预备提示
      if (!predDeviation) {
        for (const t of prediction.deviation?.thresholds || []) {
          const dist = Math.abs(curPrice - t.breakPrice) / curPrice * 100
          if (dist < 0.5) {
            predDeviation = { level: 'info', text: `逼近${t.direction === 'up' ? '阻力' : '支撑'}${t.breakPrice}` }
            break
          }
        }
      }
    }
    return { position: p, realtime, score, trendHealth, profit, alerts, posAction, posSize, prediction, predDeviation, loadingPred: predictionLoading.value[p.code] }
  })
})

// ── 添加/编辑表单 ──
const showAddForm = ref(false)
const editingCode = ref('')
const form = reactive({ code: '', name: '', cost: null, shares: null, note: '' })
const formError = ref('')
const searchResults = ref([])
const showSearchDropdown = ref(false)
let searchTimer = null

function toggleAddForm() {
  if (showAddForm.value) {
    resetForm()
  } else {
    showAddForm.value = true
  }
}

function resetForm() {
  showAddForm.value = false
  editingCode.value = ''
  form.code = ''
  form.name = ''
  form.cost = null
  form.shares = null
  form.note = ''
  formError.value = ''
  searchResults.value = []
}

function onCodeSearch() {
  // 编辑模式不触发搜索
  if (editingCode.value) return
  clearTimeout(searchTimer)
  const kw = form.code?.trim()
  if (!kw) { searchResults.value = []; return }
  searchTimer = setTimeout(async () => {
    try {
      const { data } = await searchStock(kw)
      searchResults.value = data || []
    } catch { searchResults.value = [] }
  }, 300)
}

function pickStock(r) {
  form.code = r.code
  form.name = r.name
  searchResults.value = []
  showSearchDropdown.value = false
}

function hideDropdown() {
  setTimeout(() => { showSearchDropdown.value = false }, 200)
}

function editPosition(p) {
  editingCode.value = p.code
  form.code = p.code
  form.name = p.name
  form.cost = p.cost
  form.shares = p.shares
  form.note = p.note || ''
  formError.value = ''
  showAddForm.value = true
}

function submitForm() {
  // 校验
  if (!/^\d{6}$/.test(form.code)) {
    formError.value = '股票代码必须是 6 位数字'; return
  }
  if (!form.cost || form.cost <= 0) {
    formError.value = '成本价必须大于 0'; return
  }
  if (!form.shares || form.shares <= 0 || !Number.isInteger(form.shares)) {
    formError.value = '股数必须为正整数'; return
  }
  addPosition({
    code: form.code,
    name: form.name || form.code,
    cost: form.cost,
    shares: form.shares,
    note: form.note,
  })
  resetForm()
  // 新增后立即刷新该只行情
  refresh()
}

function confirmRemove(p) {
  if (confirm(`确认删除持仓「${p.name}(${p.code})」？`)) {
    removePosition(p.code)
    // 清理缓存
    delete realtimeMap.value[p.code]
    delete scoreMap.value[p.code]
  }
}

async function handleImport(e) {
  const file = e.target.files?.[0]
  if (!file) return
  try {
    await importJSON(file)
    alert('导入成功')
    refresh()
  } catch (err) {
    alert('导入失败：' + err.message)
  }
  // 清空 input，允许重复选同一文件
  e.target.value = ''
}

// ── 消息面徽章（逐只加载一次，后端 60s 缓存；不随行情轮询重拉）──
const { newsScores, loadNews, newsBadgeClass } = useNewsBadges()

// ── 刷新行情 & 评分 ──
async function refresh() {
  if (!positions.value.length) return
  loading.value = true
  countdown.value = 0
  loadNews(positions.value.map(p => p.code))
  // ★ 2026-11-25：分级观察独立加载（不 await —— 它是附加信息，
  //   晚到不影响主表的行情/盈亏渲染）
  loadTier()

  // 并发拉取所有持仓的实时行情（allSettled 容错：单只失败不影响整体）
  const realtimePromises = positions.value.map(p =>
    getStockRealtime(p.code).then(({ data }) => {
      if (data && data.price > 0) {
        realtimeMap.value[p.code] = data
        // 同步名称（防止用户添加时名称不准）
        if (data.name) {
          const pos = positions.value.find(x => x.code === p.code)
          if (pos && pos.name !== data.name) updatePosition(p.code, { name: data.name })
        }
        // 维护持仓期最高价
        updateHighWaterMark(p.code, data.price)
      }
    }).catch(() => {})  // 静默失败
  )

  // 评分接口较慢，并行拉取；全部完成后再触发通知检查（保证评分类规则不延迟一轮）
  const scorePromises = positions.value.map(p =>
    getStockScore(p.code).then(({ data }) => {
      if (data && data.total_score) scoreMap.value[p.code] = data
    }).catch(() => {})
  )

  // 行情就绪 → 解锁 UI；行情+评分+温度都就绪 → 通知检查
  Promise.allSettled(realtimePromises).finally(() => {
    loading.value = false
    tradingNow.value = isTradingTime()
    countdown.value = getRefreshInterval()
  })
  // 市场温度（用于仓位建议，每次刷新更新）
  const tempPromise = getMarketTemperature().then(({ data }) => {
    if (data) marketTemp.value = data
  }).catch(() => {})
  // 仓位建议（W1.5：后端数据联动，替代前端 calcPositionSize 写死规则）
  getUserPositionSizing().then(res => {
    if (res && res.data) sizingMap.value = res.data
  }).catch(() => {})
  // ★ 统一出场建议（单一事实源）。后端有 10 分钟进程缓存 ⇒ 高频刷新不会造成重复 kline 拉取。
  //   失败静默：tableRows 会自动回退本地口径（并标注「本地（降级）」）。
  getUserExitAdvice().then(res => {
    const d = res && res.data
    if (!d || !Array.isArray(d.items)) return
    const m = {}
    for (const it of d.items) if (it && it.code) m[it.code] = it
    exitAdviceMap.value = m
  }).catch(() => {})

  Promise.allSettled([...realtimePromises, ...scorePromises, tempPromise]).finally(() => {
    // 行情 + 评分都到位后，检查并发送桌面通知（内部做 diff 去重）
    checkAndNotify(positions.value, realtimeMap.value, scoreMap.value)
  })

  // 行情到位后，异步拉取技术指标并生成预测（不阻塞主流程）
  triggerPredictions()
}

// ── 异步：为所有持仓生成今日预测 ──
let _predFetching = false
async function triggerPredictions() {
  if (_predFetching || !positions.value.length) return
  _predFetching = true
  for (const p of positions.value) {
    // 已有当日预测则跳过
    if (predictionMap.value[p.code] && !predictionMap.value[p.code].error) continue
    await fetchPrediction(p.code)
  }
  _predFetching = false
}

async function fetchPrediction(code) {
  predictionLoading.value = { ...predictionLoading.value, [code]: true }
  try {
    const { data: techData } = await getStockTechnical(code)
    if (!techData || techData.length < 30) {
      predictionMap.value[code] = { error: '技术指标数据不足' }
      return
    }
    const realtime = realtimeMap.value[code]
    const position = positions.value.find(p => p.code === code)
    // ★ W1.5：预测数据联动——传 position_sizing 个股层（regime+主力+筹码），
    //   让三场景概率叠加环境因素（若 sizing 尚未返回则 env=null，纯技术面）
    const sz = sizingMap.value?.positions?.find(s => s.code === code)
    const prediction = generatePrediction(techData, realtime, position, sz)
    predictionMap.value[code] = prediction
    // ★ 趋势健康度本地计算（复用本次 techData，替代 getStockScore 里的 trend_health，
    //   与预测共用同一次 K 线请求，盘中刷新不额外拉取）
    trendHealthMap.value[code] = calcTrendHealth(techData)
  } catch (e) {
    predictionMap.value[code] = { error: e.message }
  } finally {
    predictionLoading.value = { ...predictionLoading.value, [code]: false }
  }
}

// ── 倒计时轮询（动态间隔：交易时段 30s，非交易时段不轮询）──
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
    if (countdown.value <= 0) {
      refresh()
    }
  }, 1000)
}
function stopTimer() {
  if (timer) { clearInterval(timer); timer = null }
}

// ── 持仓变化时自动刷新（新增/删除后）──
watch(() => positions.value.length, (n, old) => {
  if (n > (old || 0)) refresh()  // 新增时拉行情；删除时无需拉
})

// ── 格式化 ──
function formatMoney(v) {
  if (!v && v !== 0) return '-'
  const abs = Math.abs(v)
  if (abs >= 1e8) return (v / 1e8).toFixed(2) + '亿'
  if (abs >= 1e4) return (v / 1e4).toFixed(2) + '万'
  return v.toFixed(2)
}

// ── 样式 helper ──
function rowBorderClass(row) {
  // 根据最高优先级提醒给整行加左边框色
  const top = row.alerts[0]
  if (!top) return ''
  if (top.level === 'danger') return 'border-l-2 border-l-red-500'
  if (top.level === 'warning') return 'border-l-2 border-l-amber-500'
  return ''
}
function scoreBadgeClass(score) {
  if (score.signal?.includes('买入')) return 'bg-emerald-500/20 text-emerald-400'
  if (score.signal?.includes('卖出')) return 'bg-red-500/20 text-red-400'
  return 'bg-amber-500/20 text-amber-400'
}
function alertTextClass(level) {
  if (level === 'danger') return 'text-red-400'
  if (level === 'warning') return 'text-amber-400'
  return 'text-muted'
}

// ── 趋势健康度样式 ──
function healthDotColor(score) {
  if (score >= 4) return 'bg-emerald-400'
  if (score >= 3) return 'bg-amber-400'
  return 'bg-red-400'
}
function healthVerdictColor(verdict) {
  return { '趋势健康': 'text-emerald-400', '趋势偏弱': 'text-amber-400', '趋势恶化': 'text-red-400' }[verdict] || 'text-muted'
}
function healthDetail(health) {
  if (!health?.details) return ''
  return health.details.map(d => `${d.dim}: ${d.desc}`).join('\n')
}
function posActionClass(action) {
  return {
    'success': 'text-emerald-400', 'warning': 'text-amber-400',
    'danger': 'text-red-400', 'info': 'text-muted',
  }[action.level] || 'text-muted'
}
function tempColor(level) {
  return { '过热': 'text-red-400', '偏热': 'text-orange-400', '中性': 'text-amber-400',
    '偏冷': 'text-cyan-400', '过冷': 'text-blue-400' }[level] || 'text-muted'
}
function tempLimit(level) {
  return { '过热': 50, '偏热': 70, '中性': 100, '偏冷': 80, '过冷': 60 }[level] || 100
}

// ── 预测展示样式 ──
function predBadgeClass(pred) {
  if (!pred || pred.error) return 'bg-gray-500/20 text-gray-400'
  const bull = pred.scenarios?.bullish?.probability || 0
  const bear = pred.scenarios?.bearish?.probability || 0
  const side = pred.scenarios?.sideways?.probability || 0
  if (bull > bear && bull > side) return 'bg-emerald-500/20 text-emerald-400'
  if (bear > bull && bear > side) return 'bg-red-500/20 text-red-400'
  return 'bg-amber-500/20 text-amber-400'
}
function predLabel(pred) {
  if (!pred || pred.error) return '无'
  const bull = pred.scenarios?.bullish?.probability || 0
  const bear = pred.scenarios?.bearish?.probability || 0
  const side = pred.scenarios?.sideways?.probability || 0
  if (bull > bear && bull > side) return `看涨 ${bull}%`
  if (bear > bull && bear > side) return `看跌 ${bear}%`
  return `震荡 ${side}%`
}

// ── 预测详情手风琴（点击 badge 展开/收起）──
const expandedPredCode = ref(null)  // 当前展开的股票代码（单开：同时只展开一只）
function togglePrediction(code) {
  expandedPredCode.value = expandedPredCode.value === code ? null : code
}
function confidenceLabel(c) {
  return { high: '高', medium: '中', low: '低' }[c] || '-'
}

function goDetail(code) {
  router.push(`/stock/${code}`)
}

onMounted(() => {
  // 初始刷新一次（显示最新数据）
  refresh()
  loadVer()   // 数据可信度总表（幂等，失败不影响主流程）
  fastQuotes.start()
  startTimer()  // 交易时段自动轮询，非交易时段不轮询
  // 从数据库同步持仓
  import('../composables/usePortfolio.js').then(m => m.syncFromServer())
})
onBeforeUnmount(() => {
  fastQuotes.stop()
  stopTimer()
})
</script>
