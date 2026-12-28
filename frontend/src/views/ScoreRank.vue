<template>
  <div class="fade-in space-y-4">
    <!-- 市场环境提示（独立信号，仅供参考，不改个股评分） -->
    <div v-if="temp.temperature != null" class="bg-card border border-border rounded-lg p-3 flex items-center justify-between flex-wrap gap-x-4 gap-y-1">
      <div class="flex items-center gap-2">
        <span class="text-xs text-muted">市场环境</span>
        <span class="text-base font-bold" :class="levelColor(temp.level)">{{ temp.level }} {{ temp.temperature }}</span>
      </div>
      <span class="text-xs text-gray-300 flex-1 min-w-[200px]">{{ temp.advisory }}</span>
      <span class="text-xs text-muted">建议买入线 <span class="text-accent font-bold">{{ temp.buy_threshold }}</span></span>
    </div>

    <!-- ★ 2026-09-23：以下「运维 / 计算状态」**默认折叠** —— 原先它占满第一屏
         （K线缓存 / 本地计算切换 / 下载进度），把"这个榜怎么用"挤得没有位置。
         摘要行常显关键状态（K线数 / 计算模式），需要时点开。 -->
    <div class="bg-card border border-border rounded-lg">
      <button @click="showOps = !showOps"
        class="w-full px-3 py-2 flex items-center justify-between flex-wrap gap-2 text-xs text-muted hover:text-gray-200 transition-colors">
        <span>⚙ 数据与计算状态</span>
        <span class="flex items-center gap-3">
          <span v-if="klineCacheStatus && klineCacheStatus.total_cached > 0">K线 {{ klineCacheStatus.total_cached }} 只</span>
          <span v-else class="text-amber-400">K线未缓存</span>
          <span>{{ useFrontendMode ? '本地计算' : '后端计算' }}</span>
          <span v-if="frontendComputing" class="text-blue-400">计算中…</span>
          <span>{{ showOps ? '▲ 收起' : '▼ 展开' }}</span>
        </span>
      </button>
      <div v-if="showOps" class="border-t border-border p-2 space-y-2">

    <!-- K线数据库缓存状态 -->
    <div v-if="klineCacheStatus" class="bg-card border border-border rounded-lg p-2 px-3 flex items-center justify-between flex-wrap gap-2 text-xs">
      <div class="flex items-center gap-3">
        <span class="text-muted">K线缓存</span>
        <span v-if="klineCacheStatus.total_cached > 0" class="text-emerald-400">● {{ klineCacheStatus.total_cached }}只</span>
        <span v-else class="text-amber-400">○ 未缓存</span>
        <span v-if="klineCacheStatus.newest_update" class="text-muted">更新: {{ klineCacheStatus.newest_update.substring(0, 16) }}</span>
        <span v-if="klineCacheStatus.expired_count > 0" class="text-amber-400">{{ klineCacheStatus.expired_count }}只过期</span>
      </div>
      <button @click="handleRefreshKlineCache" :disabled="klineCacheRefreshing"
        class="px-2 py-1 rounded text-xs transition-colors"
        :class="klineCacheRefreshing ? 'bg-white/5 text-muted cursor-not-allowed' : 'bg-accent/10 text-accent hover:bg-accent/20'">
        {{ klineCacheRefreshing ? '提交中...' : '刷新缓存' }}
      </button>
    </div>
    <div v-if="klineCacheMsg" class="bg-card border border-border rounded-lg p-2 px-3 text-xs text-rise">
      {{ klineCacheMsg }}
    </div>

    <!-- 前端评分系统状态 -->
    <div v-if="frontendInitialized" class="bg-card border border-border rounded-lg p-2 px-3 flex items-center justify-between flex-wrap gap-2 text-xs">
      <div class="flex items-center gap-3">
        <span class="text-muted">本地计算</span>
        <span v-if="frontendDbReady && frontendStockCount > 0" class="text-emerald-400">● {{ frontendStockCount }}只</span>
        <span v-else class="text-amber-400">○ 未就绪</span>
        <span v-if="useFrontendMode" class="text-accent">（当前使用本地计算）</span>
        <span v-if="frontendComputing" class="text-blue-400">计算中...</span>
      </div>
      <div class="flex items-center gap-2">
        <button v-if="!frontendDbReady || frontendStockCount === 0" 
          @click="handleDownloadKlineData"
          :disabled="frontendUpdating"
          class="px-2 py-1 rounded text-xs bg-accent/10 text-accent hover:bg-accent/20 transition-colors">
          {{ frontendUpdating ? frontendProgress.message || '下载中...' : '下载数据' }}
        </button>
        <template v-else>
          <button 
            @click="handleDownloadKlineData"
            :disabled="frontendUpdating"
            class="px-2 py-1 rounded text-xs bg-white/5 text-muted hover:text-gray-200 transition-colors"
            title="手动更新 K 线数据包">
            {{ frontendUpdating ? '更新中...' : '更新数据' }}
          </button>
          <button 
            @click="toggleFrontendMode"
            class="px-2 py-1 rounded text-xs transition-colors"
            :class="useFrontendMode ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'">
            {{ useFrontendMode ? '切换到后端' : '切换到本地' }}
          </button>
        </template>
      </div>
    </div>
    <!-- ★ 2026-10-19 板块联动（判据冻结于 PLAN_SECTOR_LINKAGE.md v1.0）
         只在后端 on 模式出现；shadow/off 不占版面。口径以后端下发为准，前端不推导。 -->
    <div v-if="sectorFilterMeta && sectorFilterMeta.mode === 'on'"
         class="bg-card border border-border rounded-lg p-2 px-3 text-xs flex items-center gap-2 flex-wrap">
      <span class="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30">板块联动</span>
      <span v-if="sectorFilterMeta.active" class="text-gray-300">
        强势板块 {{ sectorFilterMeta.strong_n }} 个<template
          v-if="(sectorFilterMeta.strong || []).length">（{{ (sectorFilterMeta.strong || []).slice(0, 4).join(' / ') }}{{ (sectorFilterMeta.strong || []).length > 4 ? ' 等' : '' }}）</template>
        · 排除 {{ sectorFilterMeta.excluded_n }} 只
        <template v-if="sectorFilterMeta.backfilled_n">· 递补 {{ sectorFilterMeta.backfilled_n }} 只</template>
      </span>
      <span v-else class="text-muted">今日未过滤：{{ sectorFilterReasonText }}</span>
      <span class="text-muted ml-auto">数据日 {{ sectorFilterMeta.as_of || '—' }}</span>
    </div>

    <!-- 下载进度条 -->
    <div v-if="frontendUpdating && frontendProgress.loaded > 0" class="bg-card border border-border rounded-lg p-2 px-3">
      <div class="flex items-center gap-2 text-xs">
        <span class="text-muted">{{ frontendProgress.message }}</span>
        <div class="flex-1 bg-white/5 rounded-full h-1.5">
          <div class="bg-accent h-full rounded-full transition-all"
            :style="{ width: frontendProgress.total > 0 ? (frontendProgress.loaded / frontendProgress.total * 100) + '%' : '30%' }"></div>
        </div>
        <span v-if="frontendProgress.total > 0" class="text-muted">{{ frontendProgress.loaded }}/{{ frontendProgress.total }}</span>
      </div>
    </div>
      </div>
    </div>

    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div class="flex items-center gap-3">
          <h2 class="text-lg font-bold">评分排行榜</h2>
          <!-- ★ 数据可信度：评分用于「买什么」，但 P0 独立性检验因样本不足未完成
               （信号日 ~26 天，需 ≥120 天）⇒ 标注为「未验证」，避免与已验证的闸门混淆。 -->
          <span v-if="verStatus('score')"
                :class="['px-1.5 py-px rounded border text-[10px] font-normal',
                         STATUS_STYLE[verStatus('score').status].cls]"
                :title="verifyTip(verStatus('score'))">
            评分{{ STATUS_STYLE[verStatus('score').status].text }}
          </span>
          <span class="text-xs" :class="isTradingNow ? 'text-emerald-400' : 'text-muted'"
            :title="isTradingNow ? '交易时段，每60秒自动刷新' : '非交易时段'">
            {{ isTradingNow ? '● 交易中' : '○ 已休市' }}
          </span>
          <span v-if="autoCountdown > 0 && autoCountdown < 60" class="text-xs text-muted">{{ autoCountdown }}s</span>
        </div>
        <div class="flex gap-2 flex-wrap">
          <button v-for="tab in tabs" :key="tab.key" @click="switchTab(tab.key)"
          :class="activeTab === tab.key ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
          :title="EXTERNAL_TABS[tab.key]
          ? `跳转到独立页「${EXTERNAL_TABS[tab.key].label}」（本页原先的内嵌视图已去重）`
          : ''"
          class="px-3 py-1 rounded text-xs transition-colors">
          {{ tab.label }}<span v-if="EXTERNAL_TABS[tab.key]" class="text-[9px] opacity-50 ml-0.5">↗</span>
          </button>
          <select v-if="activeTab === 'signal'" v-model="signalType"
            class="bg-bg border border-border rounded px-2 py-1 text-xs text-gray-300"
            @change="loadData">
            <option v-for="s in signalOptions" :key="s" :value="s">{{ s }}</option>
          </select>
        </div>
      </div>
    </div>

    <!-- ★ 看榜的正确姿势（2026-09-23 A+B）：**定位说明 + 候选→可行动 漏斗**。
         动机：用户两次追问「这个 Top50 榜的意义」，根因是页面上**从未写过它是什么**，
         而第一屏全是运维信息。这里用一个卡片把定位与漏斗讲清：
           · 本榜 = 按"质地"排序的**候选池**（不是买点清单）
           · 实测边界：短窗（1 日）有反转效应、阴跌市总分排序失效（自动切组合分）
           · 真实出手点是**低频三绿**（防御市常为 0，属正常）⇒ 下一步看观察池 / 我的持仓
         数据：全市场(评分统计) → 候选(当前榜条数) → 观察池/三绿(gate-watch 快照) —— 均为既有口径。 -->
    <div v-if="activeTab === 'top'" class="bg-card border border-border rounded-lg p-3">
      <div class="flex items-center gap-x-3 gap-y-2 flex-wrap text-xs">
        <span class="text-muted flex-shrink-0">看榜的正确姿势</span>
        <div class="flex items-center gap-1.5 font-mono">
          <span class="px-1.5 py-0.5 rounded bg-white/5 text-gray-300">全市场 {{ stats.total || '—' }}</span>
          <span class="text-muted">→</span>
          <span class="px-1.5 py-0.5 rounded bg-white/5 text-gray-300">候选 {{ tableData.length || '—' }}</span>
          <span class="text-muted">→</span>
          <span class="px-1.5 py-0.5 rounded"
            :class="gateWatch.total ? 'bg-amber-500/15 text-amber-400' : 'bg-white/5 text-muted'">
            观察池 {{ gateWatch.total ?? '—' }}
          </span>
          <span class="text-muted">→</span>
          <span class="px-1.5 py-0.5 rounded font-bold"
            :class="gateWatch.ready3 ? 'bg-emerald-500/20 text-emerald-400' : 'bg-white/5 text-muted'">
            三绿 {{ gateWatch.ready3 ?? '—' }}
          </span>
        </div>
        <span class="text-muted flex-1 min-w-[160px] text-[11px]">
          候选是按「质地」排序的**候选池**，不是买点；真实出手点是末端的**低频三绿**（防御市常为 0，属正常）。
        </span>
        <button @click="switchTab('positions')" class="px-2 py-0.5 rounded text-[11px] bg-accent/10 text-accent hover:bg-accent/20">我的持仓 →</button>
      </div>
      <div class="mt-2 text-[11px] text-muted leading-relaxed">
        ★ 实测边界（都在本页其它 tab 有据可查）：<span class="text-gray-300">短期反转</span>——快照时点技术形态最强 = 已涨过一段，1 日胜率 39.7% → 5 日 53.6%（见「权重优化」）；
        <span class="text-gray-300">阴跌市总分排序失效</span>，后端自动改按组合分排序（总分 IC +0.020 vs 组合分 +0.259）；
        <span class="text-gray-300">高分档尤其需过滤</span>——技术面 5-10 日负 IC 属「尾部驱动」（最高分位/超买档贡献绝大部分，中段无害）。
        ⇒ 所以榜单的正确用法是：<span class="text-gray-300">当候选池 + 看变化</span>（升级/降级、连续上榜），再交给观察池等状态。
      </div>
      <div class="mt-1.5 text-[11px] leading-relaxed">
        <span class="text-amber-400">⚠️ 预登记检验（2026-10-11）</span>：防御/禁买市窗口内，本榜 Top50 此后
        5/10 日<span class="text-gray-300 font-semibold">跑输可取价池等权 −1.43 / −2.21pt</span>（P&lt;0.0001）⇒
        评分当前<span class="text-gray-300 font-semibold">不构成买入依据</span>；「高分=回避」反向验证中
        （≈11 月，见 PLAN_SCORE_EDGE.md §11）。
      </div>
    </div>

    <!-- ★ 2026-12-26：影子选票「买卖点一览」（pick_signals 只记账不决策，两个影子信源）——
         ① Top50×建仓计划：买点=支撑（回踩限价，t_build 语义）/ 目标=阻力 / 止损=支撑−0.5×ATR；
         ② 战法定制（D3 三闸）：买点=信号日收盘 / 止损/目标=战法自带三元组。
         t1/t3/t5 = 信号日**次日开盘**口径，后端 update_shadow 自动回填（未到期显示 —）。
         ⚠️ 影子纪律：不构成买卖建议；攒 ≥30 交易日再判各条件 GO/KILL。 -->
    <div v-if="activeTab === 'top'"
      class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02] flex items-center justify-between flex-wrap gap-2">
        <span>影子选票 · 买卖点一览（{{ tbuildRows.length }} 建仓影子 + {{ customRows.length }} 战法定制）
          <span class="text-[10px] opacity-70">· 只记账，不构成建议</span></span>
        <span class="font-mono flex items-center gap-2">
          近 {{ TBUILD_DAYS }} 天
          <button @click="loadTbuildShadow" class="text-[10px] text-accent hover:underline">刷新</button>
        </span>
      </div>
      <div v-if="!tbuildRows.length && !customRows.length"
        class="px-3 py-2 text-[11px] text-muted">
        {{ shadowErr ? '影子选票加载失败：' + shadowErr : '近 ' + TBUILD_DAYS + ' 天暂无影子记录（每日盘后由 pick_signals 记账）' }}
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead>
            <tr class="text-left text-muted border-b border-border">
              <th class="py-1.5 px-3 font-normal">日期</th>
              <th class="py-1.5 px-3 font-normal">榜位</th>
              <th class="py-1.5 px-3 font-normal">代码</th>
              <th class="py-1.5 px-3 font-normal">名称</th>
              <th class="py-1.5 px-3 font-normal text-right">买点(支撑)</th>
              <th class="py-1.5 px-3 font-normal text-right">目标(阻力)</th>
              <th class="py-1.5 px-3 font-normal text-right">止损</th>
              <th class="py-1.5 px-3 font-normal text-right">距买点</th>
              <th class="py-1.5 px-3 font-normal text-right">量比</th>
              <th class="py-1.5 px-3 font-normal text-right">T+1</th>
              <th class="py-1.5 px-3 font-normal text-right">T+3</th>
              <th class="py-1.5 px-3 font-normal text-right">T+5</th>
              <th class="py-1.5 px-3 font-normal">支撑类型</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in tbuildRows" :key="r.date + r.code"
              class="border-b border-border/50 hover:bg-white/3 cursor-pointer transition-colors"
              @click="goDetail(r.code)">
              <td class="py-1.5 px-3 text-muted font-mono">{{ r.date }}</td>
              <td class="py-1.5 px-3 text-muted font-mono">#{{ (r.detail && r.detail.rank) || '—' }}</td>
              <td class="py-1.5 px-3 font-mono text-accent">
                <a :href="xqUrl(r.code)" target="_blank" rel="noopener" @click.stop>{{ r.code }}</a>
              </td>
              <td class="py-1.5 px-3 text-gray-300">{{ r.name }}</td>
              <td class="py-1.5 px-3 text-right font-mono text-accent">{{ r.detail?.support ?? '—' }}</td>
              <td class="py-1.5 px-3 text-right font-mono">{{ r.detail?.resistance ?? '—' }}</td>
              <td class="py-1.5 px-3 text-right font-mono text-fall">{{ r.detail?.stop_loss ?? '—' }}</td>
              <td class="py-1.5 px-3 text-right font-mono text-muted">{{ r.detail?.dist_pct != null ? r.detail.dist_pct.toFixed(2) + '%' : '—' }}</td>
              <td class="py-1.5 px-3 text-right font-mono text-muted">{{ r.detail?.vol_ratio ?? '—' }}</td>
              <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.t1_pct)">{{ fmtPct(r.t1_pct) }}</td>
              <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.t3_pct)">{{ fmtPct(r.t3_pct) }}</td>
              <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.t5_pct)">{{ fmtPct(r.t5_pct) }}</td>
              <td class="py-1.5 px-3 text-muted">{{ r.detail?.support_type || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- ② 战法定制影子（D3 三闸：回调中 + 紧止损 + 量能甜点；买点=信号日收盘） -->
      <div v-if="customRows.length" class="border-t border-border">
        <div class="px-3 py-2 text-xs text-muted bg-white/[0.02] flex items-center justify-between flex-wrap gap-2">
          <span>② 战法定制 · D3 三闸（信号在回调中 ret5≤0 + 止损距&lt;8% + 量能 0.8~2）
            <span class="text-[10px] opacity-70">· 均线粘合突破不适用已排除</span></span>
          <span class="font-mono">{{ customRows.length }} 条</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-xs">
            <thead>
              <tr class="text-left text-muted border-b border-border">
                <th class="py-1.5 px-3 font-normal">日期</th>
                <th class="py-1.5 px-3 font-normal">战法</th>
                <th class="py-1.5 px-3 font-normal">代码</th>
                <th class="py-1.5 px-3 font-normal">名称</th>
                <th class="py-1.5 px-3 font-normal text-right">买点(收盘)</th>
                <th class="py-1.5 px-3 font-normal text-right">止损</th>
                <th class="py-1.5 px-3 font-normal text-right">目标</th>
                <th class="py-1.5 px-3 font-normal text-right">止损距</th>
                <th class="py-1.5 px-3 font-normal text-right">回调(ret5)</th>
                <th class="py-1.5 px-3 font-normal text-right">量比</th>
                <th class="py-1.5 px-3 font-normal">评级</th>
                <th class="py-1.5 px-3 font-normal text-right">T+1</th>
                <th class="py-1.5 px-3 font-normal text-right">T+3</th>
                <th class="py-1.5 px-3 font-normal text-right">T+5</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in customRows" :key="r.date + r.code"
                class="border-b border-border/50 hover:bg-white/3 cursor-pointer transition-colors"
                @click="goDetail(r.code)">
                <td class="py-1.5 px-3 text-muted font-mono">{{ r.date }}</td>
                <td class="py-1.5 px-3 text-gray-300">{{ r.detail?.strategy || '—' }}</td>
                <td class="py-1.5 px-3 font-mono text-accent">
                  <a :href="xqUrl(r.code)" target="_blank" rel="noopener" @click.stop>{{ r.code }}</a>
                </td>
                <td class="py-1.5 px-3 text-gray-300">{{ r.name }}</td>
                <td class="py-1.5 px-3 text-right font-mono text-accent">{{ r.detail?.entry ?? '—' }}</td>
                <td class="py-1.5 px-3 text-right font-mono text-fall">{{ r.detail?.stop ?? '—' }}</td>
                <td class="py-1.5 px-3 text-right font-mono">{{ r.detail?.target ?? '—' }}</td>
                <td class="py-1.5 px-3 text-right font-mono text-muted">{{ r.detail?.stop_dist != null ? r.detail.stop_dist.toFixed(1) + '%' : '—' }}</td>
                <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.detail?.ret5)">{{ fmtPct(r.detail?.ret5) }}</td>
                <td class="py-1.5 px-3 text-right font-mono text-muted">{{ r.detail?.vol_ratio ?? '—' }}</td>
                <td class="py-1.5 px-3 text-muted">{{ r.detail?.grade || '—' }}</td>
                <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.t1_pct)">{{ fmtPct(r.t1_pct) }}</td>
                <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.t3_pct)">{{ fmtPct(r.t3_pct) }}</td>
                <td class="py-1.5 px-3 text-right font-mono" :class="pctCls(r.t5_pct)">{{ fmtPct(r.t5_pct) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- 盘中警示条（12s 轮询市场总览：指数急跌/涨跌比/跌停，秒级滞后） -->
    <div v-if="activeTab === 'top' && marketAlerts.length" class="mb-3 space-y-1.5">
      <div v-for="(a, i) in marketAlerts" :key="i"
        class="px-3 py-2 rounded text-xs border"
        :class="a.sev === '🔴' ? 'bg-red-500/10 border-red-500/30 text-red-400' : 'bg-amber-500/10 border-amber-500/30 text-amber-400'">
        {{ a.text }}
      </div>
      <!-- ★ 2026-09-23：警示条与「今日雷达」时间线讲的是**同一件事**（系统今天/当下说了什么），
           此前互不引用（一个走 /market/overview、一个走 /flash/push-log）⇒ 给一条通路。 -->
      <div class="text-[11px]">
        <span class="text-muted">以上仅为**实时市场级**警示（秒级）。</span>
        <a class="text-accent hover:underline cursor-pointer" @click="switchTab('radar')">
          查看今天全部系统提示的时间线 →
        </a>
      </div>
    </div>

    <!-- 评分变动提醒（与上次快照对比） -->
    <div v-if="(scoreAlerts.upgrades.length || scoreAlerts.downgrades.length) && activeTab === 'top'"
      class="bg-card border border-border rounded-lg p-3 space-y-2">
      <div class="text-xs font-semibold text-muted">信号变动（对比最近快照）</div>
      <div v-if="scoreAlerts.upgrades.length" class="flex items-center gap-2 flex-wrap">
        <span class="text-xs text-emerald-400 flex-shrink-0">↑ 升级 {{ scoreAlerts.upgrades.length }} 只</span>
        <span v-for="s in scoreAlerts.upgrades.slice(0, 8)" :key="'u'+s.code"
          class="px-1.5 py-0.5 rounded text-[11px] bg-emerald-500/15 text-emerald-400 border border-emerald-500/20 cursor-pointer hover:bg-emerald-500/25"
          @click="goDetail(s.code)">
          {{ s.name }} {{ s.prevSignal }}→{{ s.signal }}
        </span>
        <span v-if="scoreAlerts.upgrades.length > 8" class="text-xs text-muted">+{{ scoreAlerts.upgrades.length - 8 }} 只</span>
      </div>
      <div v-if="scoreAlerts.downgrades.length" class="flex items-center gap-2 flex-wrap">
        <span class="text-xs text-red-400 flex-shrink-0">↓ 降级 {{ scoreAlerts.downgrades.length }} 只</span>
        <span v-for="s in scoreAlerts.downgrades.slice(0, 8)" :key="'d'+s.code"
          class="px-1.5 py-0.5 rounded text-[11px] bg-red-500/15 text-red-400 border border-red-500/20 cursor-pointer hover:bg-red-500/25"
          @click="goDetail(s.code)">
          {{ s.name }} {{ s.prevSignal }}→{{ s.signal }}
        </span>
        <span v-if="scoreAlerts.downgrades.length > 8" class="text-xs text-muted">+{{ scoreAlerts.downgrades.length - 8 }} 只</span>
      </div>
    </div>

    <!-- 持仓撤退提醒 -->
    <div v-if="exitAlerts.length && activeTab === 'top'"
      class="bg-card border border-red-500/30 rounded-lg p-3 space-y-2">
      <div class="flex items-center justify-between">
        <span class="text-sm font-semibold text-red-400">持仓撤退提醒</span>
        <span class="text-xs text-muted">{{ exitAlerts.length }} 个提醒</span>
      </div>
      <!-- ★ 2026-09-27：出场建议已收敛到「我的持仓」页（后端统一仲裁）。
           此处仅保留技术面速览（跌破止损/支撑/RSI/放量），完整建议请看专属入口。 -->
      <div class="text-[10px] text-muted">
        此处仅为<b>技术面速览</b>（止损/支撑/RSI/放量）；
        含闸门、主力、移动止盈的<b>完整出场建议</b>请看
        <router-link to="/portfolio" class="text-accent underline">我的持仓 →</router-link>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
        <div v-for="alert in exitAlerts" :key="alert.code"
          :class="['p-2 rounded text-xs', alert.level === 'urgent' ? 'bg-red-500/10 border border-red-500/30' : 'bg-amber-500/10 border border-amber-500/30']">
          <div class="flex items-center justify-between">
            <span class="font-medium">{{ alert.name }} ({{ alert.code }})</span>
            <span :class="alert.level === 'urgent' ? 'text-red-400 font-bold' : 'text-amber-400'">
              {{ alert.level === 'urgent' ? '紧急撤退' : '警告' }}
            </span>
          </div>
          <div class="text-muted mt-1">{{ alert.action }}</div>
          <div class="flex gap-2 mt-1">
            <span class="text-muted">现价 {{ alert.current_price }}</span>
            <span :class="alert.profit_pct >= 0 ? 'text-rise' : 'text-fall'">
              盈亏 {{ alert.profit_pct >= 0 ? '+' : '' }}{{ alert.profit_pct }}%
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- 连续/可信度加载失败提示（默认只在 top 榜显示） -->
    <div v-if="activeTab === 'top' && persistenceError" class="bg-amber-500/10 border border-amber-500/30 rounded-lg p-3 text-xs text-amber-400">
      ⚠️ 连续/可信度加载失败：{{ persistenceError }}
    </div>

    <!-- 评分分布概览 -->
    <div v-if="stats.total > 0 && activeTab !== 'verify' && activeTab !== 'backtest' && activeTab !== 'sector' && activeTab !== 'optimize' && activeTab !== 'anomaly' && activeTab !== 'shadow' && activeTab !== 'watch' && activeTab !== 'pattern' && activeTab !== 'linkage' && activeTab !== 'defensive' && activeTab !== 'etf'" class="bg-card border border-border rounded-lg p-4">
      <div class="grid grid-cols-3 md:grid-cols-5 gap-3 text-center text-sm">
        <div class="p-2 bg-bg rounded-lg">
          <div class="text-muted text-xs">评分股票数</div>
          <div class="text-lg font-bold mt-1">{{ stats.total }}</div>
        </div>
        <div class="p-2 bg-emerald-500/10 rounded-lg">
          <div class="text-emerald-400 text-xs">强烈买入/买入</div>
          <div class="text-lg font-bold text-emerald-400 mt-1">{{ stats.buyCount }}</div>
        </div>
        <div class="p-2 bg-amber-500/10 rounded-lg">
          <div class="text-amber-400 text-xs">观望</div>
          <div class="text-lg font-bold text-amber-400 mt-1">{{ stats.watchCount }}</div>
        </div>
        <div class="p-2 bg-red-500/10 rounded-lg">
          <div class="text-red-400 text-xs">卖出/强烈卖出</div>
          <div class="text-lg font-bold text-red-400 mt-1">{{ stats.sellCount }}</div>
        </div>
        <div class="p-2 bg-bg rounded-lg">
          <div class="text-muted text-xs">缓存状态</div>
          <div class="text-sm mt-1" :class="cacheStatus === 'ready' ? 'text-emerald-400' : 'text-amber-400'">
            {{ cacheStatus === 'ready' ? '就绪' : '加载中...' }}
          </div>
        </div>
      </div>
    </div>

    <!-- 影子榜对比（生产 vs 梯度衰减 vs ×0 对照，三套 top50） -->
    <!-- ★★ 2026-11-08（ETF 榜·方案 B）：ETF 热度榜 tab（行情展示非信号） -->
    <div v-if="activeTab === 'etf'" class="bg-card border border-border rounded-lg p-3">
      <div class="text-sm font-semibold mb-2">ETF 热度榜
        <span class="text-[10px] text-muted font-normal">（白名单 120 只主流 ETF · 热度分=量比×|涨跌|×√成交额 · 行情展示非信号）</span></div>
      <EtfBoardCard :top="20" />
    </div>
    <div v-if="activeTab === 'shadow'" class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02] flex items-center justify-between">
        <span>影子榜对比 · 生产 / 梯度衰减（主）/ ×0 对照（各 top50）</span>
        <span v-if="shadowData.date" class="font-mono">数据日 {{ shadowData.date }}</span>
      </div>
      <div v-if="shadowLoading" class="p-6 text-center text-xs text-muted">加载中…</div>
      <div v-else-if="shadowError" class="p-6 text-center text-xs text-amber-400">{{ shadowError }}</div>
      <div v-else class="grid grid-cols-3">
        <div v-for="(col, ci) in shadowCols" :key="col.key" :class="ci ? 'border-l border-border' : ''">
          <div class="px-2 py-2 text-xs font-semibold border-b border-border">
            {{ col.label }}
            <span class="text-muted font-normal text-[10px]">{{ col.hint }}</span>
          </div>
          <table class="w-full text-sm">
            <thead>
              <tr class="border-b border-border text-muted text-xs">
                <th class="py-2 px-2 text-left">#</th>
                <th class="py-2 px-2 text-left">代码</th>
                <th class="py-2 px-2 text-left">名称</th>
                <th class="py-2 px-2 text-left">板块</th>
                <th class="py-2 px-2 text-right">涨跌</th>
                <th class="py-2 px-2 text-right">分</th>
                <th class="py-2 px-2 text-center">主力</th>
                <th class="py-2 px-2 text-right">龄</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in shadowData[col.key]" :key="col.key + r.code"
                class="border-b border-border/50 hover:bg-white/3 cursor-pointer"
                :class="col.key !== 'base' && !shadowData.base.some(b => b.code === r.code) ? 'bg-emerald-500/5' : ''"
                @click="goDetail(r.code)">
                <td class="py-1.5 px-2 text-muted font-mono text-xs">{{ r.rank_pos }}</td>
                <td class="py-1.5 px-2 font-mono text-xs text-accent">
                  <a :href="xqUrl(r.code)" target="_blank" rel="noopener" @click.stop
                    class="hover:underline" :title="r.name">{{ r.code }}</a>
                </td>
                <td class="py-1.5 px-2 text-xs truncate max-w-[80px]">{{ r.name }}</td>
                <td class="py-1.5 px-2 text-xs truncate max-w-[72px]">
                  <span :title="chainTip(r)" class="text-muted">{{ industryOf(r) }}</span>
                </td>
                <td class="py-1.5 px-2 text-right font-mono text-xs"
                  :class="(r.change_pct || 0) > 0 ? 'text-red-400' : (r.change_pct || 0) < 0 ? 'text-emerald-400' : 'text-muted'">
                  {{ (r.change_pct || 0) > 0 ? '+' : '' }}{{ (r.change_pct || 0).toFixed(2) }}%
                </td>
                <td class="py-1.5 px-2 text-right font-mono text-xs">{{ r.total_score }}</td>
                <td class="py-1.5 px-2 text-center">
                  <span v-if="r.mainforce_signal" class="px-1 py-0.5 rounded text-[10px] font-bold"
                    :class="r.mainforce_signal === 'distribution' ? 'bg-red-500/20 text-red-400' : 'bg-emerald-500/20 text-emerald-400'">
                    {{ r.mainforce_signal === 'distribution' ? '出货' : '吸筹' }}
                  </span>
                  <span v-else class="text-[10px] text-muted">-</span>
                </td>
                <td class="py-1.5 px-2 text-right text-muted text-xs">{{ r.decay_age != null ? r.decay_age : '-' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div class="px-3 py-2 text-xs text-muted border-t border-border">
        与生产榜重叠：梯度 {{ shadowData.overlap?.grad ?? '-' }}/50、×0 {{ shadowData.overlap?.zero ?? '-' }}/50（绿色行=该榜相对生产新进）。
        「梯度」= 公告龄降权（0-5 天剔除、6-20 天权重×0.5，主版本）；「×0」= 公告后 ≤25 天成长/质量直接归零（初版对照）。均仅旁路展示、不参与实际评分。
      </div>
    </div>

    <!-- 组合分排序口径提示（nb 阴跌市，后端切换排序键） -->
    <div v-if="rankMode === 'composite' && activeTab === 'top'"
      class="bg-amber-500/10 border border-amber-500/30 rounded-lg p-3 text-xs text-amber-400 mb-3">
      ⚠️ 当前为阴跌防御市（neutral_bearish），榜单按「组合分 = 基本面 + 资金面 − 技术面」排序（非总分）。
      回测背书：总分在该市况排序失效（高分票补跌），组合分 IC +0.259 vs 总分 +0.020。总分仅作参考。
    </div>

    <!-- ★ 我的持仓（2026-09-23）：以**持仓为主轴**的状态聚合 —— 回答「我手里那几只怎么样」，
         而不是全市场候选。数据 /score/batch/portfolio-radar（评分/主力阶段/闸门就绪/
         战法/观察池/矛盾 六合一）。定位：状态展示与提示聚合，**不是买卖信号**（同观察池纪律）。 -->
    <div v-if="activeTab === 'positions'" class="space-y-3">
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02] flex items-center justify-between flex-wrap gap-2">
          <span>我的持仓 · 状态聚合（评分 / 主力阶段 / 闸门就绪 / 战法 / 观察池 / 板块风险）</span>
          <span class="font-mono">
            市况 {{ portfolioRadar.regime || '-' }}
            ｜ 持仓 {{ portfolioRadar.summary?.n ?? 0 }}
            ｜ 风险 {{ portfolioRadar.summary?.risk ?? 0 }}
            ｜ 机会 {{ portfolioRadar.summary?.opportunity ?? 0 }}
            ｜ 在观察池 {{ portfolioRadar.summary?.in_watch ?? 0 }}
          </span>
        </div>

        <div v-if="portfolioRadarLoading" class="p-6 text-center text-xs text-muted">加载中…</div>
        <div v-else-if="portfolioRadarWarming" class="p-6 text-center text-xs text-amber-400">{{ portfolioRadarError }}</div>
        <div v-else-if="portfolioRadarError" class="p-6 text-center text-xs text-amber-400">{{ portfolioRadarError }}</div>
        <div v-else-if="!portfolioRadar.items?.length" class="p-6 text-center text-xs text-muted">
          还没有持仓记录 —— 在个股详情页「加入持仓」后，这里会显示每只的状态与风险提示。
        </div>
        <div v-else class="overflow-x-auto">
          <table class="w-full text-xs">
            <thead class="text-muted bg-white/[0.02]">
              <tr>
                <th class="py-2 px-3 text-left font-normal">代码 / 名称</th>
                <th class="py-2 px-3 text-right font-normal">现价</th>
                <th class="py-2 px-3 text-right font-normal">涨跌</th>
                <th class="py-2 px-3 text-right font-normal">盈亏</th>
                <th class="py-2 px-3 text-left font-normal">主力阶段</th>
                <th class="py-2 px-3 text-left font-normal">闸门就绪</th>
                <th class="py-2 px-3 text-right font-normal">评分 / 排名</th>
                <th class="py-2 px-3 text-left font-normal">板块</th>
                <th class="py-2 px-3 text-left font-normal">提示</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="p in portfolioRadar.items" :key="p.code"
                class="border-t border-border hover:bg-white/[0.02]">
                <td class="py-2 px-3">
                  <a :href="xqUrl(p.code)" target="_blank" rel="noopener"
                    class="text-accent hover:underline font-mono">{{ p.code }}</a>
                  <div class="text-muted">{{ p.name }}</div>
                </td>
                <td class="py-2 px-3 text-right font-mono">{{ p.price ?? '—' }}</td>
                <td class="py-2 px-3 text-right font-mono" :class="pnlCls(p.day_pct)">{{ pnlText(p.day_pct) }}</td>
                <td class="py-2 px-3 text-right font-mono" :class="pnlCls(p.pnl_pct)">{{ pnlText(p.pnl_pct) }}</td>
                <td class="py-2 px-3">
                  <!-- 主力阶段：复用全站 PHASE_STYLE（绿=机会 / 红=风险），显示后端 phase_cn -->
                  <span v-if="p.phase" class="px-1.5 py-0.5 rounded font-bold cursor-help"
                    :class="(PHASE_STYLE[p.phase] || {}).cls || 'bg-white/5 text-muted'"
                    :title="(PHASE_STYLE[p.phase] || {}).tip || ''">{{ p.phase_cn || p.phase }}</span>
                  <span v-else class="text-muted">—</span>
                </td>
                <td class="py-2 px-3 cursor-help" :class="readyCls(p.ready)" :title="p.ready_hint || ''">
                  {{ p.ready ?? '—' }}/3 {{ p.ready_label || '' }}
                  <!-- ★ 2026-09-23：观察池状态从「提示文本」提升为**列内标签**（信息一直都在
                       `p.in_watch`，只是埋在 alerts 里 ⇒ 不能一眼扫、也不能排序）。
                       ★ 2026-09-24：可点 ⇒ 切到观察池 tab（与榜单同款、同语义）。 -->
                  <a v-if="p.in_watch"
                    class="ml-1 px-1 py-0.5 rounded text-[10px] bg-sky-500/15 text-sky-400 cursor-pointer hover:bg-sky-500/25"
                    :title="`在观察池（ready ${p.in_watch_ready}/3）—— 点击切到观察池 tab`"
                    @click.stop="switchTab('watch')">池</a>
                </td>
                <td class="py-2 px-3 text-right font-mono">
                  {{ p.score ?? '—' }}<span v-if="p.rank_pos" class="text-muted"> #{{ p.rank_pos }}</span>
                </td>
                <td class="py-2 px-3 text-muted">{{ p.industry || '—' }}</td>
                <td class="py-2 px-3">
                  <div v-if="p.alerts?.length" class="space-y-0.5">
                    <div v-for="(a, i) in p.alerts" :key="i" :class="alertCls(a.level)">• {{ a.text }}</div>
                  </div>
                  <span v-else class="text-muted">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="px-3 py-2 text-[11px] text-muted border-t border-border leading-relaxed">
          口径：评分/排名取**日批榜单**（不实时精算）；闸门就绪由后端 <span class="font-mono">trade_gate.summarize</span> 唯一产出；
          「提示」只聚合既有模块结论（主力阶段 / 闸门 / 战法 / 观察池 / 矛盾 / 涨跌），**不构成买卖建议**。
        </div>
      </div>

      <!-- 今日未兑现疑虑（市场级）—— 持仓所属板块被点名时，上方「提示」列会标红 -->
      <div v-if="portfolioRadar.market?.contradictions?.length"
        class="bg-card border border-border rounded-lg p-3 space-y-1.5">
        <div class="text-xs font-semibold text-muted">今日未兑现疑虑（市场级）</div>
        <div v-for="(c, i) in portfolioRadar.market.contradictions" :key="i" class="text-xs">
          <span :class="c.severity === 'severe' ? 'text-red-400' : c.severity === 'obvious' ? 'text-amber-400' : 'text-muted'">[{{ c.severity }}]</span>
          <span class="font-semibold text-gray-300"> {{ c.title }}</span>
          <div class="text-muted leading-relaxed">{{ c.summary }}</div>
        </div>
      </div>
    </div>

    <!-- ★ 今日雷达（2026-09-23）：系统提示的**统一时间线** —— 回答「系统今天说了什么」。
         记录点在后端 `flash.wechat.push_markdown_batched`（全部业务推送的单点入口）⇒
         覆盖盘中警示/矛盾扫描/午间雷达/日报周报/模拟盘/教练/数据源健康等全部来源，
         零侵入（不必改 10 个调用方）。语义：记录「系统判断要说这件事」，不代表企微已送达。 -->
    <div v-if="activeTab === 'radar'" class="space-y-3">
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02] flex items-center justify-between flex-wrap gap-2">
          <span>今日雷达 · 系统提示时间线（全部推送入口汇总）</span>
          <span class="font-mono">
            {{ pushLog.stats?.date || '-' }} ｜ 共 {{ pushLog.stats?.total ?? 0 }} 条 ｜ {{ pushLogCatSummary }}
          </span>
        </div>

        <!-- ★ 系统自洽性审查（LLM，2026-09-23）—— 回答「这么多提示彼此矛盾吗、该信哪一条」。
             与 `contradictions`（扫**市场数据**矛盾）分工不同：这里扫的是**系统自身**的多条判断。 -->
        <div class="px-3 py-2 border-b border-border bg-white/[0.02]">
          <div class="flex items-center justify-between gap-2 flex-wrap">
            <span class="text-xs font-semibold text-gray-200">系统自洽性审查（LLM）</span>
            <div class="flex items-center gap-2">
              <span v-if="radarAnalysis.cached" class="text-[10px] text-muted">（今日已分析 · 读缓存）</span>
              <button class="px-2 py-0.5 rounded text-[11px] border border-border hover:border-accent/50"
                      :class="radarAnalysis.loading ? 'text-muted' : 'text-accent'"
                      :disabled="radarAnalysis.loading"
                      @click="loadRadarAnalysis(true)">
                {{ radarAnalysis.loading ? '分析中…' : (radarAnalysis.markdown ? '重新分析' : '分析矛盾点') }}
              </button>
            </div>
          </div>
          <!-- ★ 2026-10-11（L2/L3）：与工作台**同一份**「观点卡」（结构化结论 + 依据可折叠）——
               同一段 LLM 输出在两处渲染必须一致（此前一处裸文本、一处 md，是改造前的坑）。 -->
          <InsightBody v-if="radarAnalysis.markdown || radarAnalysis.conclusion"
                       :text="radarAnalysis.markdown"
                       :conclusion="radarAnalysis.conclusion" :reasons="radarAnalysis.reasons"
                       collapsible class="mt-2 text-xs max-h-96 overflow-y-auto pr-1" />
          <div v-else-if="radarAnalysis.error" class="mt-2 text-xs text-amber-400">{{ radarAnalysis.error }}</div>
          <div v-else-if="!radarAnalysis.loading" class="mt-1 text-[11px] text-muted leading-relaxed">
            检查系统今天的多条提示是否互相打架（如「盘中警示说回避」vs「午间雷达说机会」、早盘判断被午后自己推翻）。
            <span class="text-muted/70">同日只算一次（缓存复用），首次分析约需十几秒。</span>
          </div>
        </div>

        <div v-if="pushLogLoading" class="p-6 text-center text-xs text-muted">加载中…</div>
        <div v-else-if="pushLogError" class="p-6 text-center text-xs text-amber-400">{{ pushLogError }}</div>
        <div v-else-if="!pushLog.items?.length" class="p-6 text-center text-xs text-muted leading-relaxed">
          今天还没有系统提示。<br>
          <span class="text-[11px]">（来源：盘中风险警示 / 矛盾扫描 / 午间雷达 / 日报周报 / 模拟盘 / 教练纪律 / 数据源健康 …）</span>
        </div>
        <div v-else class="divide-y divide-border">
          <div v-for="(x, i) in pushLog.items" :key="i">
            <!-- ★ 2026-09-23 改手风琴：此前 `v-for` 全铺开 + `.slice(0,400)` 双重损失
                 （屏1 被长文淹没、屏2 内容看不全）。现在标题行常显、正文点击才展开且**不再截断**。 -->
            <div class="px-3 py-2.5 cursor-pointer hover:bg-white/[0.03] flex items-start gap-2"
                 @click="togglePushItem(i)">
              <span class="mt-1.5 w-1.5 h-1.5 rounded-full shrink-0" :class="dotCls(x.category)"></span>
              <span class="font-mono text-muted text-[11px] shrink-0 pt-0.5">{{ (x.ts || '').slice(11, 16) }}</span>
              <span v-if="x.category" class="px-1.5 py-0.5 rounded text-[10px] shrink-0" :class="catCls(x.category)">{{ catLabel(x.category) }}</span>
              <span class="text-xs font-semibold text-gray-200 flex-1">{{ x.title }}</span>
              <span class="text-[10px] text-muted shrink-0 pt-0.5">{{ pushItemExpanded(i) ? '收起 ▲' : `展开 ▼ ${(x.content || '').length}字` }}</span>
            </div>
            <div v-if="pushItemExpanded(i)" class="px-3 pb-3 pl-9">
              <!-- ★ 2026-09-23：正文里的股票做成可点（「名称(代码)」→ 该项目详情页）。此前时间线
                   里的股票是**死文本**，看提示时无法一键跳到该股 ⇒ 提示与个股断开。 -->
              <div class="text-xs text-gray-300 leading-relaxed border-l-2 border-accent/30 pl-3 whitespace-pre-wrap"><template v-for="(seg, si) in contentSegs(x.content)" :key="si"><a v-if="seg.code" class="text-accent hover:underline cursor-pointer" :title="`查看 ${seg.code} 详情`" @click.stop="goDetail(seg.code)">{{ seg.v }}</a><template v-else>{{ seg.v }}</template></template><span v-if="!x.content">（无正文）</span></div>
            </div>
            <div v-else class="px-3 pb-2 pl-9">
              <div class="text-[11px] text-muted/70 truncate">{{ previewOf(x.content) }}</div>
            </div>
          </div>
        </div>
        <div class="px-3 py-2 text-[11px] text-muted border-t border-border leading-relaxed">
          说明：记录的是「**系统判断要说这件事**」（进入推送函数即记），不代表企微一定送达 ——
          业务开关关闭 / 未配 webhook 时仍会记录，故此处能看到系统今天判断过的全部内容。
        </div>
      </div>
    </div>

    <!-- ★ 观察池（2026-09-22）：买入闸门 ready≥2 的「等状态」候选
         设计：低频事件（三绿）的可视化做「候池」而非「出票」—— 多数交易日三绿为 0
         （市况不容许），日常价值在"还差一步"的池子（主力有根据+不追高，等市况/时机）。
         数据：trade_gate.summarize 唯一产出，不参与排序、不改总分。 -->
    <div v-if="activeTab === 'watch'" class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02] flex items-center justify-between flex-wrap gap-2">
        <span>买入闸门观察池 · 就绪度 ≥2（主力有根据 + 不追高，等市况/时机）</span>
        <!-- ★★ 2026-12-02（用户："观察池有没有发挥作用" 回测后的文案修正）：
             原来只写「候选 546 只」，用户会以为列表有 546 行，实际只渲染前 80 行
             （后端 `items.sort(-ready, -flow5_amt)` 后 `limit=80`）。
             回测结论：全池 T+20 −6.33%、Top40 −4.64%，**排序只是微弱优势**，
             所以这里如实说"展示前 N 只"，不假装是精选。 -->
        <span class="font-mono">市况 {{ gateWatch.regime || '-' }} ｜ 候选 {{ gateWatch.total }} 只<template
          v-if="gateWatch.items.length && gateWatch.items.length < gateWatch.total">（按主力净流入排序，展示前 {{ gateWatch.items.length }} 只）</template> ｜ 三绿 {{ gateWatch.ready3 }} 只 ｜ 战法命中 {{ gateWatch.strategy_hits || 0 }} 只 ｜ 数据日 {{ gateWatch.data_date || (gateWatch.source === 'live' ? '实时' : '-') }}</span>
      </div>
      <!-- ★★ 2026-12-02：`ready3` 长期为 0 要解释清楚，否则用户以为池子坏了。
           根因：市况 defensive ⇒ 买入闸门 C 条件不满足 ⇒ ready 封顶在 2。
           实测 45 天快照从未出现过 ready=3（见 2026-12-02 回测记录）。 -->
      <div v-if="!gateWatchLoading && !gateWatch.ready3 && gateWatch.total"
        class="px-3 py-1.5 text-[11px] text-amber-300/80 border-b border-border bg-amber-500/[0.06] leading-relaxed">
        当前市况 <b>{{ gateWatch.regime || '-' }}</b> ⇒ 买入闸门 <b>C 条件不满足</b>，
        所以没有「三条件齐备」的票（<b>设计如此，不是数据坏了</b>）。
        池子里全是「等状态」——A 主力根据 ✓ + B 不追高 ✓，只等市况转档。
      </div>
      <!-- ★ 双信号交叉（2026-09-22）：战法信号（图形）∩ 闸门 ready（主力/筹码/市况）
           —— 两个独立体系同时看中，比单信号更值得看。战法本身不推送（白名单空）。 -->
      <div v-if="!gateWatchLoading" class="px-3 py-1.5 border-b border-border bg-white/[0.01] flex items-center gap-3 text-xs">
        <label class="flex items-center gap-1 cursor-pointer text-muted hover:text-gray-200">
          <input type="checkbox" v-model="watchOnlyStrategy" class="accent-blue-500">
          只看双信号（战法命中 {{ watchStrategyCount }} 只）
        </label>
        <span class="text-muted">战法数据日 {{ gateWatch.strategy_date || '-' }}</span>
      </div>
      <div v-if="gateWatchLoading" class="p-6 text-center text-xs text-muted">加载中…</div>
      <div v-else-if="!gateWatch.items.length" class="p-6 text-center text-xs text-muted">当前无 ready≥2 的候选（或 mainforce_state 无数据）</div>
      <table v-else class="w-full text-sm">
        <thead>
          <tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2.5 px-3">代码</th>
            <th class="text-left py-2.5 px-3">名称</th>
            <th class="text-left py-2.5 px-3">板块</th>
            <!-- ★ 2026-09-22：实时涨跌幅（60s 随全局刷新；A 股习惯红涨绿跌） -->
            <th class="text-right py-2.5 px-3">涨跌幅</th>
            <th class="text-center py-2.5 px-3">就绪</th>
            <th class="text-left py-2.5 px-3">还差什么</th>
            <th class="text-left py-2.5 px-3">战法</th>
            <th class="text-left py-2.5 px-3">主力阶段</th>
            <th class="text-right py-2.5 px-3">5日主力占额</th>
            <th class="text-right py-2.5 px-3">筹码位置</th>
            <th class="text-right py-2.5 px-3">获利盘</th>
            <th class="text-center py-2.5 px-3">建议仓位</th>
            <!-- ★ 2026-10-08 P3：异动分析入口（共享组件 `AnomalyEntry`，与工作台观察池同一份） -->
            <th class="text-center py-2.5 px-3">异动</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="g in watchItems" :key="g.code"
            class="border-b border-border/50 hover:bg-white/3 cursor-pointer transition-colors"
            @click="goDetail(g.code)">
            <!-- ★ 2026-09-22：点代码去雪球（与榜单 Top50 同款；`@click.stop` 阻止
                 冒泡，否则会同时触发行的 goDetail）—— 整行点击 = 本页详情，
                 点代码 = 雪球新标签，两个入口并存。 -->
            <td class="py-2 px-3 font-mono text-xs text-accent">
              <a :href="xqUrl(g.code)" target="_blank" rel="noopener" @click.stop
                class="hover:underline" title="在雪球查看（新标签）">{{ g.code }}</a>
            </td>
            <td class="py-2 px-3 text-xs">{{ g.name }}</td>
            <!-- 板块：细分主行业 + 悬停给归属链（数据 /score/batch/industry-map） -->
            <td class="py-2 px-3 text-xs truncate max-w-[90px]">
              <span :title="chainTip(g)" class="text-muted">{{ industryOf(g) }}</span>
            </td>
            <!-- 实时涨跌幅（数据来自 /score/batch-prices，与榜单同口径：红涨绿跌） -->
            <td class="py-2 px-3 text-right font-mono text-xs" :class="wpColor(g.code)">
              {{ wpText(g.code) }}
            </td>
            <td class="py-2 px-3 text-center">
              <span class="px-1.5 py-0.5 rounded text-xs font-bold"
                :class="g.ready === 3 ? 'bg-emerald-500/20 text-emerald-400' : 'bg-amber-500/20 text-amber-400'">
                {{ g.ready }}/3
              </span>
            </td>
            <td class="py-2 px-3 text-xs text-amber-400">{{ g.missing && g.missing.length ? g.missing.join('、') : '—' }}</td>
            <td class="py-2 px-3 text-xs">
              <span v-if="g.strategies && g.strategies.length"
                class="px-1.5 py-0.5 rounded bg-blue-500/15 text-blue-300 font-mono text-[11px]">
                {{ g.strategies.map(s => strategyShort(s.name) + (s.conf ? '(' + s.conf + ')' : '')).join(' / ') }}
              </span>
              <span v-else class="text-muted">-</span>
            </td>
            <!-- ★ 2026-09-22：阶段配色标签 —— 显示用后端 `phase_cn`（唯一映射源
                 `phases.PHASE_CN`），配色键用英文枚举 `phase`；悬停有含义说明。
                 语义与全站主力标签一致（绿=机会 / 红=风险，非 A 股红涨绿跌）：
                 吸筹=机会、出货=风险、**拉升=追高警惕**（trade_gate 的拦截条件）、
                 洗盘=中性持有、下跌=回避、盘整=无方向。 -->
            <td class="py-2 px-3 text-xs">
              <span v-if="g.phase" class="px-1.5 py-0.5 rounded font-bold cursor-help"
                :class="(PHASE_STYLE[g.phase] || {}).cls || 'bg-white/5 text-muted'"
                :title="(PHASE_STYLE[g.phase] || {}).tip || ''">
                {{ g.phase_cn || g.phase }}
              </span>
              <!-- ★ 2026-10-10（P1-2）：连续净流入分档（原孤儿字段 flow_consec）。
                   文案一律用后端 `flow_consec_cn`（后端只分档、不报被窗口封顶的精确天数）。 -->
              <span v-if="g.flow_consec_cn" class="ml-1 px-1.5 py-0.5 rounded cursor-help"
                :class="(CONSEC_STYLE[g.flow_consec_tier] || {}).cls || 'bg-red-500/20 text-red-400'"
                :title="(CONSEC_STYLE[g.flow_consec_tier] || {}).tip || ''">
                {{ g.flow_consec_cn }}
              </span>
              <span v-if="!g.phase && !g.flow_consec_cn" class="text-muted">-</span>
            </td>
            <td class="py-2 px-3 text-right font-mono text-xs">
              <span :class="g.flow5_level === 'extreme' ? 'text-red-400 font-bold'
                            : g.flow5_level === 'over' ? 'text-amber-400'
                            : (g.flow5_amt ?? 0) > 0 ? 'text-red-400' : 'text-emerald-400'">
                {{ g.flow5_amt != null ? (g.flow5_amt > 0 ? '+' : '') + g.flow5_amt + '%' : '-' }}
              </span>
              <div v-if="g.flow5_level === 'extreme'" class="text-[10px] text-red-400 leading-tight">极端流入·陷阱区</div>
              <div v-else-if="g.flow5_level === 'over'" class="text-[10px] text-amber-400 leading-tight">过峰值区</div>
            </td>
            <td class="py-2 px-3 text-right font-mono text-xs">{{ g.price_pos != null ? (g.price_pos * 100).toFixed(0) + '%' : '-' }}</td>
            <td class="py-2 px-3 text-right font-mono text-xs">{{ g.winner_ratio != null ? (g.winner_ratio * 100).toFixed(0) + '%' : '-' }}</td>
            <td class="py-2 px-3 text-center text-xs">
              {{ g.position_label || '-' }}<span v-if="g.position_pct != null" class="text-muted ml-1">({{ g.position_pct }}%)</span>
            </td>
            <td class="py-2 px-3 text-center">
              <!-- 入口只做「跳转 + 展开」，不自动调 LLM（见组件注释） -->
              <AnomalyEntry :code="g.code" />
            </td>
          </tr>
        </tbody>
      </table>
      <div class="px-3 py-2 text-[11px] text-muted border-t border-border">
        「还差什么」= 未满足的买入条件（「状态允许」需 regime 转出 defensive）。就绪度由后端 trade_gate.summarize 唯一产出，不参与排序、不改总分。
        「5日主力占额」>5% 标「过峰值区」、>20% 标「极端流入·陷阱区」（倒U曲线打 0 分区间，散户陷阱假设）—— 与闸门 A 条件（吸筹区）是两个口径，强度过高不代表更好。
        「战法」列 = **双信号交叉**（闸门 ready ∩ 最新战法扫描命中，两个独立体系同时看中）；战法信号本身不推送（白名单为空：实测负期望）。
      </div>
    </div>

    <!-- ★ 缩量启动形态扫描 / 观察（2026-10-15）：候选清单 + 观察追踪。描述性观察，非信号 -->
    <div v-if="activeTab === 'pattern'" class="space-y-3">
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02] flex items-center justify-between flex-wrap gap-2">
          <span>缩量启动形态 · 今日候选（数据日 <b class="text-gray-300">{{ patternScan.date || '—' }}</b>
            · 参数 启动涨≥{{ patternConfig.launch_pct ?? 3 }}% / 缩量≤{{ patternConfig.vol_shrink ?? 0.7 }}）</span>
          <span class="text-[10px] text-amber-400">候选清单，非买入信号（研究：正边际但不赚钱）</span>
        </div>
        <table v-if="patternScan.items && patternScan.items.length" class="w-full text-xs">
          <thead class="text-muted bg-white/[0.02]">
            <tr>
              <th class="text-left py-2.5 px-3">代码</th>
              <th class="text-left py-2.5 px-3">板块</th>
              <th class="text-left py-2.5 px-3">行业</th>
              <th class="text-right py-2.5 px-3">启动涨幅</th>
              <th class="text-right py-2.5 px-3">缩量倍数</th>
              <th class="text-right py-2.5 px-3">放量倍数</th>
              <th class="text-center py-2.5 px-3">形态质量分</th>
              <th class="text-center py-2.5 px-3">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="it in patternScan.items" :key="it.code" class="border-b border-border/50">
              <td class="py-2 px-3 font-mono text-accent">
                <a :href="xqUrl(it.code)" target="_blank" rel="noopener" class="hover:underline">{{ it.code }}</a>
                <span class="ml-1 px-1 rounded text-[10px]" :class="PATTERN_CHIP">缩量启动</span>
              </td>
              <td class="py-2 px-3">{{ it.board }}</td>
              <td class="py-2 px-3 text-muted">{{ it.industry || '—' }}</td>
              <td class="py-2 px-3 text-right font-mono text-red-400">+{{ it.launch_pct }}%</td>
              <td class="py-2 px-3 text-right font-mono">{{ it.vol_ratio }}</td>
              <td class="py-2 px-3 text-right font-mono">{{ it.surge }}×</td>
              <td class="py-2 px-3 text-center font-mono" :class="scoreClass(it.score)">{{ it.score }}</td>
              <td class="py-2 px-3 text-center">
                <button v-if="!patternWatchCodes.has(it.code)" @click="addPattern(it.code)"
                  class="px-2 py-0.5 rounded text-[11px] bg-accent/10 text-accent hover:bg-accent/20">＋观察</button>
                <span v-else class="text-[11px] text-emerald-400">观察中</span>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else class="p-6 text-center text-xs text-muted">今日无命中（或日批尚未运行）</div>
      </div>

      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02]">我的观察 · 后续变化追踪（T+N 相对启动日次日开盘）</div>
        <table v-if="patternWatch.length" class="w-full text-xs">
          <thead class="text-muted bg-white/[0.02]">
            <tr>
              <th class="text-left py-2.5 px-3">代码</th>
              <th class="text-left py-2.5 px-3">启动日</th>
              <th class="text-right py-2.5 px-3">T+1</th>
              <th class="text-right py-2.5 px-3">T+5</th>
              <th class="text-right py-2.5 px-3">T+10</th>
              <th class="text-right py-2.5 px-3">T+20</th>
              <th class="text-right py-2.5 px-3">最大回撤</th>
              <th class="text-center py-2.5 px-3">状态</th>
              <th class="text-left py-2.5 px-3">备注</th>
              <th class="text-center py-2.5 px-3">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="w in patternWatch" :key="w.code" class="border-b border-border/50">
              <td class="py-2 px-3 font-mono text-accent">{{ w.code }} <span v-if="w.name" class="text-muted">{{ w.name }}</span></td>
              <td class="py-2 px-3 text-muted">{{ w.launch_date }}</td>
              <td class="py-2 px-3 text-right font-mono" :class="pctClass(w.rets?.[1])">{{ w.rets?.[1] != null ? (w.rets[1] * 100).toFixed(1) + '%' : '—' }}</td>
              <td class="py-2 px-3 text-right font-mono" :class="pctClass(w.rets?.[5])">{{ w.rets?.[5] != null ? (w.rets[5] * 100).toFixed(1) + '%' : '—' }}</td>
              <td class="py-2 px-3 text-right font-mono" :class="pctClass(w.rets?.[10])">{{ w.rets?.[10] != null ? (w.rets[10] * 100).toFixed(1) + '%' : '—' }}</td>
              <td class="py-2 px-3 text-right font-mono" :class="pctClass(w.rets?.[20])">{{ w.rets?.[20] != null ? (w.rets[20] * 100).toFixed(1) + '%' : '—' }}</td>
              <td class="py-2 px-3 text-right font-mono text-emerald-400">{{ w.max_dd != null ? (w.max_dd * 100).toFixed(1) + '%' : '—' }}</td>
              <td class="py-2 px-3 text-center">
                <select :value="w.status" @change="e => setPatternStatus(w.code, e.target.value)" class="bg-bg border border-border rounded px-1 py-0.5 text-[11px]">
                  <option>观察中</option><option>达标</option><option>失效</option>
                </select>
              </td>
              <td class="py-2 px-3">
                <input :value="w.note" @change="e => setPatternNote(w.code, e.target.value)" placeholder="备注" class="bg-bg border border-border rounded px-1 py-0.5 text-[11px] w-28" />
              </td>
              <td class="py-2 px-3 text-center">
                <button @click="removePattern(w.code)" class="px-2 py-0.5 rounded text-[11px] text-red-400 hover:bg-red-500/10">移除</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else class="p-6 text-center text-xs text-muted">暂无观察标的（点上方「＋观察」加入）</div>
      </div>
    </div>

    <!-- ★ 2026-10-20 板块联动：表格上方的状态条（模式/是否生效/排除递补），
         表格本身**复用主榜渲染**（列与样式完全一致），见下方 `displayRows`。 -->
    <div v-if="activeTab === 'linkage'"
      class="bg-card border border-border rounded-lg px-3 py-2 text-xs flex items-center gap-x-4 gap-y-1 flex-wrap">
      <span class="px-1.5 py-0.5 rounded border text-[10px]" :class="linkageModeCls">{{ linkageModeText }}</span>
      <span class="text-muted">数据日 <b class="text-gray-300">{{ linkageStrength.as_of || linkageStrength.date || '—' }}</b></span>
      <span v-if="linkageStrength.active" class="text-emerald-400">● 过滤生效</span>
      <span v-else class="text-muted">○ 未过滤（{{ linkageReasonText }}）</span>
      <span class="text-muted">强势板块 <b class="text-gray-200">{{ linkageStrong.length }}</b></span>
      <span class="text-muted">全池上涨占比 {{ linkageStrength.market_up_ratio ?? '—' }}%</span>
      <span class="text-muted">
        排除 {{ linkageMeta.excluded_n ?? 0 }} · 递补 {{ linkageMeta.backfilled_n ?? 0 }}
        · 未映射 {{ linkageMeta.unmapped_n ?? 0 }}
      </span>
      <button @click="loadLinkage" :disabled="linkageLoading"
        class="ml-auto px-2 py-1 rounded bg-white/5 text-muted hover:text-gray-200 transition-colors disabled:opacity-40">
        {{ linkageLoading ? '加载中…' : '刷新' }}
      </button>
    </div>

    <!-- ★★ 2026-10-25（用户："新增阴跌防御影子榜独立标签页，与板块联动并列"）：
         H2' 旁路影子榜。**只读日批快照**（不重算），布局/交互与「板块联动」同构：
         顶部一条状态条（门控态 + 等权锚 + 加成系数 + 刷新），下面一张卡表。
         ⚠️ 影子期纪律：本榜不改生产 Top50、不改 ranking_history、不进决策链；
            能否动生产由 `defensive_edge_check`（前瞻阴跌段）判定后另行拍板。 -->
    <div v-if="activeTab === 'defensive'" class="space-y-3">
      <div class="bg-card border border-border rounded-lg px-3 py-2 text-xs flex items-center gap-x-4 gap-y-1 flex-wrap">
        <span class="px-1.5 py-0.5 rounded border text-[10px]"
              :class="defData.gate ? 'bg-sky-500/15 text-sky-300 border-sky-500/30'
                                   : 'bg-white/5 text-muted border-border'">
          H2' 阴跌防御
        </span>
        <span class="text-muted">数据日 <b class="text-gray-300">{{ defData.date || '—' }}</b></span>
        <span :class="defData.gate ? 'text-sky-300' : 'text-muted'">{{ defGateText }}</span>
        <span class="text-muted">等权锚 <b class="text-gray-200">{{ defEqText }}</b>
          <span v-if="defData.eq_date" class="font-mono">（{{ defData.eq_date }}）</span></span>
        <span class="text-muted">防御组加成 <b class="text-gray-200 font-mono">{{ defDeltaText }}</b></span>
        <!-- ★ 2026-10-25（用户："想让它在盘中变动"）：官方日批 vs 实时预览，一眼可分 -->
        <span v-if="defData.live" class="text-amber-300"
              title="实时预览：当前精算榜代入同一冻结公式重排。不是官方影子榜，不进判定">
          ● {{ defData.local ? '本地实时' : '实时预览' }} {{ defData.as_of }}</span>
        <span v-else class="text-muted">● 官方日批</span>
        <div class="ml-auto flex items-center gap-1.5">
          <button @click="loadDefLive" :disabled="defLiveLoading"
            class="px-2 py-1 rounded bg-amber-500/10 text-amber-300 border border-amber-500/30
                   hover:bg-amber-500/15 transition-colors disabled:opacity-40"
            title="用当前全市场精算榜（含盘中行情）按同一冻结公式重排；首次约 1 分钟">
            {{ defLiveLoading ? '精算中…' : '实时重排' }}
          </button>
          <button @click="loadDefShadow" :disabled="defLoading"
            class="px-2 py-1 rounded bg-white/5 text-muted hover:text-gray-200 transition-colors disabled:opacity-40">
            {{ defLoading ? '加载中…' : '日批榜' }}
          </button>
        </div>
      </div>

      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02]">
          防御影子榜 Top {{ defData.items.length || 50 }} ·
          与生产榜同池同分，仅对<b class="text-gray-300">银行组</b>在阴跌段内加权后重排
        </div>
        <div v-if="defErr" class="p-6 text-center text-xs text-amber-400">{{ defErr }}</div>
        <div v-else-if="defLoading && !defData.items.length" class="p-6 text-center text-xs text-muted">加载中…</div>
        <div v-else-if="!defData.ok && !defData.items.length"
             class="p-6 text-center text-xs text-muted">{{ defData.note || '尚无数据（等日批产出）' }}</div>
        <table v-else class="w-full text-sm">
          <thead>
            <tr class="border-b border-border text-muted text-xs">
              <th class="text-left py-2.5 px-3">排名</th>
              <th class="text-left py-2.5 px-3">代码</th>
              <th class="text-left py-2.5 px-3">名称</th>
              <th class="text-right py-2.5 px-3">涨跌</th>
              <th class="text-right py-2.5 px-3">评分（含加成）</th>
              <th class="text-center py-2.5 px-3">标记</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="it in defData.items" :key="it.code"
                class="border-b border-border/50 hover:bg-white/3 cursor-pointer transition-colors"
                @click="goDetail(it.code)">
              <td class="py-2 px-3 text-muted font-mono text-xs">{{ it.rank_pos }}</td>
              <td class="py-2 px-3 font-mono text-xs text-accent">
                <a :href="xqUrl(it.code)" target="_blank" rel="noopener" @click.stop
                   class="hover:underline" title="在雪球查看">{{ it.code }}</a>
              </td>
              <td class="py-2 px-3">{{ it.name }}</td>
              <td class="py-2 px-3 text-right font-mono text-xs"
                  :class="it.change_pct == null ? 'text-muted'
                          : (it.change_pct >= 0 ? 'text-rise' : 'text-fall')">
                {{ it.change_pct == null ? '—'
                   : ((it.change_pct > 0 ? '+' : '') + Number(it.change_pct).toFixed(2) + '%') }}
              </td>
              <td class="py-2 px-3 text-right font-mono">{{ it.total_score }}</td>
              <td class="py-2 px-3 text-center">
                <span v-if="it.boosted"
                      class="px-1.5 py-0.5 rounded text-[10px] bg-sky-500/20 text-sky-300 cursor-help"
                      :title="`阴跌段防御加成：银行组总分 ${defDeltaText}（δ 已 in-sample 定参）`">防御加成</span>
                <span v-else class="text-[10px] text-muted">-</span>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="px-3 py-2 text-[11px] text-muted border-t border-border leading-relaxed">
          口径：同一批精算分（`ranking_live`）→ 阴跌段（等权锚 `bear_slow`）内**银行组 {{ defDeltaText }}** 后重排；
          非阴跌段门控 OFF ⇒ 榜单等于生产口径。判据冻结于方案 §7 v1.0，
          <b class="text-gray-300">影子期不改生产排序</b>；前瞻段判定见 `defensive_edge_check`。
          <template v-if="defData.live">
            <br /><span class="text-amber-300/90">当前为实时预览</span>：分数取**当前精算榜**
            （含盘中行情，非日批 `ranking_live`），公式不变；官方影子榜点「日批榜」恢复。
          </template>
        </div>
      </div>
    </div>

    <!-- 数据表格 -->
    <div v-if="activeTab !== 'verify' && activeTab !== 'backtest' && activeTab !== 'sector' && activeTab !== 'optimize' && activeTab !== 'anomaly' && activeTab !== 'shadow' && activeTab !== 'watch' && activeTab !== 'pattern' && activeTab !== 'defensive' && activeTab !== 'etf'" class="bg-card border border-border rounded-lg overflow-hidden">
      <table class="w-full text-sm">
        <thead>
          <tr class="border-b border-border text-muted text-xs">
            <th class="text-left py-2.5 px-3">排名</th>
            <th class="text-left py-2.5 px-3">代码</th>
            <th class="text-left py-2.5 px-3">名称</th>
            <th v-if="showTopCols" class="text-left py-2.5 px-3">板块</th>
            <th class="text-right py-2.5 px-3">涨跌幅</th>
            <th class="text-right py-2.5 px-3">综合评分</th>
            <th class="text-center py-2.5 px-3">信号</th>
            <th v-if="showTopCols" class="text-center py-2.5 px-3">连续</th>
            <th v-if="showTopCols" class="text-center py-2.5 px-3">可信度</th>
            <th v-if="showTopCols" class="text-center py-2.5 px-3">消息</th>
            <th v-if="showTopCols" class="text-center py-2.5 px-3">主力</th>
            <th v-if="showTopCols" class="text-center py-2.5 px-3">买入时机</th>
            <th v-if="showTopCols" class="text-left py-2.5 px-3">买入原因</th>
            <th v-if="showTopCols" class="text-center py-2.5 px-3">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item, idx) in displayRows" :key="item.code"
            class="border-b border-border/50 hover:bg-white/3 cursor-pointer transition-colors"
            :class="patternCodes.has(item.code) ? 'bg-fuchsia-500/[0.06]' : ''"
            @click="goDetail(item.code)">
            <td class="py-2 px-3 text-muted font-mono text-xs">{{ activeTab === 'bottom' ? stats.total - idx : idx + 1 }}</td>
            <td class="py-2 px-3 font-mono text-xs text-accent">
              <a :href="xqUrl(item.code)" target="_blank" rel="noopener"
                 @click.stop
                 class="hover:underline"
                 title="在雪球查看">{{ item.code }}</a>
              <span v-if="boardChip(item.code)"
                    class="ml-1 px-1 rounded text-[10px] align-middle" :class="boardChip(item.code).cls">{{ boardChip(item.code).label }}</span>
              <span v-if="patternCodes.has(item.code)"
                    class="ml-1 px-1 rounded text-[10px] align-middle" :class="PATTERN_CHIP"
                    title="今日命中「缩量启动」形态（候选清单，非买入信号）">缩量启动</span>
            </td>
            <td class="py-2 px-3">{{ item.name }}</td>
            <td v-if="showTopCols" class="py-2 px-3 text-xs truncate max-w-[90px]">
              <span :title="chainTip(item)" class="text-muted">{{ industryOf(item) }}</span>
            </td>
            <td class="py-2 px-3 text-right font-mono text-xs"
              :class="(item.change_pct || 0) > 0 ? 'text-red-400' : (item.change_pct || 0) < 0 ? 'text-emerald-400' : 'text-muted'">
              {{ (item.change_pct || 0) > 0 ? '+' : '' }}{{ (item.change_pct || 0).toFixed(2) }}%
            </td>
            <td class="py-2 px-3 text-right">
              <span class="font-bold" :class="item.total_score >= 65 ? 'text-emerald-400' : item.total_score >= 45 ? 'text-amber-400' : 'text-red-400'">
                {{ item.total_score }}
              </span>
              <div v-if="rankMode === 'composite' && item.composite_score != null" class="text-[10px] text-muted mt-0.5">
                组合分 {{ item.composite_score }}
              </div>
            </td>
            <td class="py-2 px-3 text-center">
              <span class="px-2 py-0.5 rounded-full text-xs"
                :class="item.signal.includes('买入') ? 'bg-emerald-500/20 text-emerald-400' :
                       item.signal.includes('卖出') ? 'bg-red-500/20 text-red-400' :
                       'bg-amber-500/20 text-amber-400'">
                {{ item.signal }}
              </span>
              <!-- 自我冲突：评分说买但主力在出货（回测 10 日 -7.5pt） -->
              <span v-if="item.signal.includes('买入') && item.mainforce?.signal === 'distribution'"
                class="ml-1 px-1.5 py-0.5 rounded-full text-[10px] bg-red-500/20 text-red-400 border border-red-500/30"
                title="自我冲突：评分看多但主力资金在出货——回测 10 日 -7.5pt，信号降权">
                ⚠ 冲突
              </span>
            </td>
            <!-- 连续上榜天数 -->
            <td v-if="showTopCols" class="py-2 px-3 text-center">
              <span v-if="persistenceMap[item.code]" 
                :class="persistenceMap[item.code].consecutive_days >= 5 ? 'text-emerald-400 font-bold' : persistenceMap[item.code].consecutive_days >= 3 ? 'text-amber-400 font-medium' : 'text-muted'">
                {{ persistenceMap[item.code].consecutive_days }}天
              </span>
              <span v-else class="text-xs text-muted">-</span>
            </td>
            <!-- 可信度等级 -->
            <td v-if="showTopCols" class="py-2 px-3 text-center">
              <span v-if="persistenceMap[item.code]" 
                :class="rankTrustClass(persistenceMap[item.code].trust_grade)"
                class="px-1.5 py-0.5 rounded text-xs font-bold"
                :title="persistenceMap[item.code].advice">
                {{ persistenceMap[item.code].trust_grade }}
              </span>
              <span v-else class="text-xs text-muted">-</span>
            </td>
            <!-- 消息面情绪分（参考，不参与综合分；前端本地模式无此数据） -->
            <td v-if="showTopCols" class="py-2 px-3 text-center">
              <span v-if="item.news_score != null"
                class="px-2 py-0.5 rounded-full text-xs font-bold"
                :class="item.news_score > 0 ? 'bg-emerald-500/20 text-emerald-400' :
                       item.news_score < 0 ? 'bg-red-500/20 text-red-400' :
                       'bg-white/5 text-muted'">
                {{ item.news_score > 0 ? '+' : '' }}{{ item.news_score }}
              </span>
              <span v-else class="text-xs text-muted">-</span>
            </td>
            <!-- 主力行为标注（筹码结构×资金流组合信号，日批计算；后端模式才有数据）
                 distribution=出货嫌疑（高位高获利+主力流出，回测10日-7.5pt）
                 accum=吸筹区（低位筹码密集+主力净流入，回测10日+1.1pt） -->
            <td v-if="showTopCols" class="py-2 px-3 text-center">
              <span v-if="item.mainforce?.signal"
                class="px-1.5 py-0.5 rounded text-xs font-bold cursor-help"
                :class="item.mainforce.signal === 'distribution' ? 'bg-red-500/20 text-red-400' :
                       'bg-emerald-500/20 text-emerald-400'"
                :title="`${item.mainforce.phase_cn || '盘整'}段 · 现价筹码位置 ${(item.mainforce.price_pos * 100).toFixed(0)}% · 获利盘 ${(item.mainforce.winner_ratio * 100).toFixed(0)}% · 5日主力占额累计 ${item.mainforce.flow5_amt ?? '-'}`">
                {{ item.mainforce.signal === 'distribution' ? '出货' : '吸筹' }}
              </span>
              <!-- ★ 2026-10-25（用户："评分 top50 的主力行为怎么是空的"）：
                   没 signal 不等于"没数据"——原来一律显示 "-"，看起来像功能坏了。
                   现在退一档显示**主力阶段**，并在 tooltip 里说清"为什么没有吸筹/出货"：
                     · 无资金流（flow5_amt 为空）⇒ 判据先天不成立（吸筹/出货都要读 flow）；
                     · 有资金流但没达标 ⇒ 筹码位置或资金方向不同时满足。 -->
              <span v-else-if="item.mainforce?.phase"
                class="px-1 py-0.5 rounded text-[10px] cursor-help"
                :class="mfNoFlow(item.mainforce) ? 'bg-amber-500/10 text-amber-400/80' : 'bg-white/5 text-muted'"
                :title="mfNoFlow(item.mainforce)
                  ? `${item.mainforce.phase_cn || phaseText(item.mainforce.phase)}段 · 无资金流数据 ⇒ 无法判定吸筹/出货（mainflow 未覆盖该股）`
                  : `${item.mainforce.phase_cn || phaseText(item.mainforce.phase)}段 · 未同时满足筹码+资金条件（吸筹=低位筹码密集+净流入；出货=高位高获利+净流出）`">
                {{ item.mainforce.phase_cn || phaseText(item.mainforce.phase) }}
              </span>
              <!-- ★ 2026-09-17 买入条件就绪（**状态展示，非买入信号**：不参与排序、不改总分）
                   就绪度由后端 trade_gate.summarize 唯一产出，前端只渲染 -->
              <span v-if="item.gate"
                class="ml-1 px-1 py-0.5 rounded text-[10px] font-mono cursor-help"
                :class="item.gate.ready === 3 ? 'bg-emerald-500/20 text-emerald-400' :
                       item.gate.ready === 2 ? 'bg-amber-500/20 text-amber-400' : 'bg-white/5 text-muted'"
                :title="`买入条件就绪 ${item.gate.ready}/3 · ${item.gate.label} ｜ ${item.gate.items.map(i => (i.ok ? '✓' : '✗') + i.label).join(' / ')} ｜ ${item.gate.hint}（建议仓位口径 ${item.gate.position_pct}%）`">
                {{ item.gate.ready }}/3
              </span>
              <!-- ★ 2026-09-23：逐行「是否已在观察池」。此前观察池只以漏斗卡里的**全局数字**出现，
                   榜内看不出"这只已经在池里了"（观察池口径 = 日批 gate_snapshot 候选，即 ready≥2）。
                   ★ 2026-09-24：可点 ⇒ 切到观察池 tab（缺口②的「零成本版」：只给通路，
                   **不做定位/高亮** —— 原因见 ScoreRank 顶部注释与当日 memory）。 -->
              <a v-if="item.gate && item.gate.ready >= 2"
                class="ml-1 px-1 py-0.5 rounded text-[10px] bg-sky-500/15 text-sky-400 cursor-pointer hover:bg-sky-500/25"
                title="已在「买入闸门观察池」（ready≥2 的候选）—— 点击切到观察池 tab"
                @click.stop="switchTab('watch')">池</a>
              <span v-else class="text-xs text-muted">-</span>
            </td>
            <!-- 买入时机列：仅 Top 50 显示具体价位 + 时机标签 -->
            <td v-if="showTopCols" class="py-2 px-3 text-center">
              <div v-if="item.buy_point?.buy_timing" class="space-y-0.5">
                <!-- 位置标签（2026-10-25 对齐：旧'适合介入'等指令式判定改事实描述；
                     绿=处于支撑区 黄=高于支撑2~6% 红=高于支撑6%以上） -->
                <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                  :class="item.buy_point.buy_timing?.includes('支撑区内') || item.buy_point.buy_timing?.includes('贴近支撑') ? 'bg-emerald-500/20 text-emerald-400' :
                         item.buy_point.buy_timing?.includes('2%~6%') ? 'bg-amber-500/20 text-amber-400' :
                         'bg-red-500/20 text-red-400'">
                  {{ item.buy_point.buy_timing }}
                </span>
                <!-- 具体价位：当前价 → 建议区间 -->
                <div class="text-[11px] text-muted leading-tight">
                  <span>现价 {{ item.buy_point.current_price }}</span>
                  <span v-if="item.buy_point.buy_range" class="ml-1">
                    → <span class="text-gray-300">{{ item.buy_point.buy_range[0] }}-{{ item.buy_point.buy_range[1] }}</span>
                  </span>
                </div>
                <!-- Tooltip: 详细支撑位 -->
              </div>
              <span v-else class="text-xs text-muted">-</span>
            </td>
            <!-- 买入原因列：仅 Top 50 tab 显示，展示加分因素绿色小标签 -->
            <td v-if="showTopCols" class="py-2 px-3" @click.stop>
              <div v-if="item.factors_up && item.factors_up.length" class="flex flex-wrap gap-1">
                <span v-for="f in item.factors_up" :key="f"
                  class="px-1.5 py-0.5 rounded text-[11px] bg-emerald-500/15 text-emerald-400 border border-emerald-500/20"
                  :title="'加分因素：' + f">{{ f }}</span>
              </div>
              <span v-else class="text-xs text-muted">-</span>
            </td>
            <!-- 操作列：仅 Top 50，一键添加到持仓 -->
            <td v-if="showTopCols" class="py-2 px-3 text-center space-x-1" @click.stop>
              <button v-if="!portfolioCodes?.has(item.code)"
                @click="quickAddPosition(item)"
                class="px-2 py-0.5 rounded text-[11px] bg-accent/15 text-accent hover:bg-accent/25 transition-colors"
                title="以当前价添加到持仓">
                + 持仓
              </button>
              <span v-else class="text-[11px] text-muted">已持有</span>
              <button v-if="!watchCodes.has(item.code)"
                @click="quickAddWatch(item)"
                class="px-2 py-0.5 rounded text-[11px] bg-white/5 text-muted hover:text-gray-200 hover:bg-white/10 transition-colors"
                title="加入自选股">
                + 自选
              </button>
              <span v-else class="text-[11px] text-muted">已自选</span>
            </td>
          </tr>
          <tr v-if="!tableData.length">
            <td :colspan="showTopCols ? 13 : 5" class="py-12 text-center text-muted">
              {{ cacheStatus === 'loading' ? '行情数据加载中，请稍后...' : '暂无数据' }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- ★ 2026-10-20 板块联动筛选（判据冻结于 PLAN_SECTOR_LINKAGE.md v1.0）
         榜单表格复用主榜渲染（列完全一致），这里只补充"为什么是这些票"的行业证据。 -->
    <div v-if="activeTab === 'linkage'" class="space-y-3">
      <div class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="px-3 py-2 text-xs text-muted border-b border-border bg-white/[0.02]">
          强势板块（5 日强度前 30% 且 &gt; 0）· 共 {{ linkageStrong.length }} 个
        </div>
        <table v-if="linkageStrong.length" class="w-full text-xs">
          <thead class="text-muted bg-white/[0.02]">
            <tr>
              <th class="text-left py-2 px-3">#</th>
              <th class="text-left py-2 px-3">行业</th>
              <th class="text-right py-2 px-3">5日</th>
              <th class="text-right py-2 px-3">10日</th>
              <th class="text-right py-2 px-3">成分</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in linkageStrong" :key="s.industry" class="border-b border-border/50">
              <td class="py-1.5 px-3 text-muted">{{ s.rank_pos }}</td>
              <td class="py-1.5 px-3">{{ s.industry }}</td>
              <td class="py-1.5 px-3 text-right font-mono"
                :class="(s.ret5 ?? 0) >= 0 ? 'text-rise' : 'text-fall'">{{ s.ret5?.toFixed(2) }}</td>
              <td class="py-1.5 px-3 text-right font-mono"
                :class="(s.ret10 ?? 0) >= 0 ? 'text-rise' : 'text-fall'">
                {{ s.ret10 == null ? '—' : s.ret10.toFixed(2) }}
              </td>
              <td class="py-1.5 px-3 text-right text-muted">{{ s.member_n }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="p-6 text-center text-xs text-muted">
          当日无强势板块 / 强度数据不可用（此时榜单不过滤，与主榜一致）
        </div>
        <div v-if="linkageOthers.length" class="px-3 py-2 text-[11px] text-muted border-t border-border">
          其后（按 5 日强度）：
          <span v-for="(s, i) in linkageOthers" :key="s.industry">
            {{ i ? ' · ' : '' }}{{ s.industry }}
            <span :class="(s.ret5 ?? 0) >= 0 ? 'text-rise' : 'text-fall'">{{ s.ret5?.toFixed(1) }}%</span>
          </span>
        </div>
      </div>

      <div class="bg-card border border-border rounded-lg px-3 py-2 text-[11px] text-muted">
        口径：行业 = <code>stock_industry.main_industry</code>（新浪 49 类）；强度 = 成分股日收益等权均值的 5 日复利；
        强势 = <b>ret5 &gt; 0 且横截面前 30%</b> 且成分 ≥5 只；连续 3 日上涨占比 ≥70%（普涨）⇒ 当日不过滤。
        判据冻结于 <code>PLAN_SECTOR_LINKAGE.md</code> v1.0，**未通过预登记前不进决策链**；
        原 <code>ranking_history</code> 口径一字未改。
      </div>
    </div>

    <!-- 胜率回查面板 -->
    <div v-if="activeTab === 'verify'" class="space-y-4">
      <!-- 操作栏 -->
      <div class="bg-card border border-border rounded-lg p-4 flex items-center justify-between flex-wrap gap-3">
        <div class="flex items-center gap-3 flex-wrap">
          <h2 class="text-lg font-bold">推荐胜率回查</h2>
          <span v-if="lastMsg" class="text-xs text-amber-400">{{ lastMsg }}</span>
        </div>
        <div class="flex gap-2">
          <button @click="captureSnapshot" :disabled="!tableData.length"
            class="px-3 py-1.5 rounded text-xs bg-accent/20 text-accent hover:bg-accent/30 transition-colors disabled:opacity-40">
            保存当前排行快照
          </button>
          <button @click="verifyAll" :disabled="!snapshotList.length || verifying"
            class="px-3 py-1.5 rounded text-xs bg-white/5 text-muted hover:text-gray-200 transition-colors disabled:opacity-40">
            {{ verifying ? '查询中...' : '查询当前收益' }}
          </button>
        </div>
      </div>
      <!-- 汇总统计 -->
      <div v-if="verifySummary.total > 0" class="bg-card border border-border rounded-lg p-4">
        <div class="grid grid-cols-2 md:grid-cols-4 gap-3 text-center text-sm">
          <div class="p-2 bg-bg rounded-lg">
            <div class="text-muted text-xs">快照次数</div>
            <div class="text-lg font-bold mt-1">{{ verifySummary.total }}</div>
          </div>
          <!-- A股口径：盈利/正收益=红(rise)，亏损/负收益=绿(fall) -->
          <div class="p-2 bg-rise/10 rounded-lg">
            <div class="text-rise text-xs">推荐盈利占比</div>
            <div class="text-lg font-bold text-rise mt-1">{{ verifySummary.winRate }}%</div>
          </div>
          <div class="p-2" :class="verifySummary.avgReturn >= 0 ? 'bg-rise/10' : 'bg-fall/10'">
            <div class="text-xs" :class="verifySummary.avgReturn >= 0 ? 'text-rise' : 'text-fall'">平均收益</div>
            <div class="text-lg font-bold mt-1" :class="verifySummary.avgReturn >= 0 ? 'text-rise' : 'text-fall'">
              {{ verifySummary.avgReturn >= 0 ? '+' : '' }}{{ verifySummary.avgReturn }}%
            </div>
          </div>
          <div class="p-2 bg-bg rounded-lg">
            <div class="text-muted text-xs">最近快照</div>
            <div class="text-sm mt-1 text-gray-300">{{ verifySummary.lastDate || '-' }}</div>
          </div>
        </div>
      </div>
      <!-- 快照列表 -->
      <div v-for="snap in snapshotList" :key="snap.date" class="bg-card border border-border rounded-lg overflow-hidden">
        <div class="p-3 flex items-center justify-between cursor-pointer hover:bg-white/3" @click="toggleSnap(snap.date)">
          <div class="flex items-center gap-3">
            <span class="text-sm font-bold">{{ snap.date }}</span>
            <span class="text-xs text-muted">{{ snap.stocks.length }} 只</span>
            <span v-if="snap.verified" class="text-xs" :class="snap.winRate >= 50 ? 'text-rise' : 'text-fall'">
              胜率 {{ snap.winRate }}% · 均收益 {{ snap.avgReturn >= 0 ? '+' : '' }}{{ snap.avgReturn }}%
              <span class="text-muted ml-1">({{ fmtVerifyTime(snap.verifiedAt) }})</span>
            </span>
          </div>
          <span class="text-muted text-xs">{{ expandedSnapshots.has(snap.date) ? '收起' : '展开' }}</span>
        </div>
        <!-- ★ 2026-10-19 板块联动「双版本对照」：过滤版来自 `ranking_history_sector`
             （日批写；原 `ranking_history` 口径不变）。没有该日行 ⇒ 整块不显示。 -->
        <div v-if="snap.sector_filtered" class="px-3 pb-2">
          <details>
            <summary class="text-xs text-amber-300 cursor-pointer hover:text-amber-200">
              板块联动版（{{ snap.sector_stocks.length }} 只 · 点击展开对照；原版 {{ snap.stocks.length }} 只）
            </summary>
            <div class="mt-2 grid grid-cols-2 md:grid-cols-4 gap-x-3 gap-y-1 text-xs text-gray-300">
              <span v-for="s in snap.sector_stocks" :key="s.code" :title="s.code">
                {{ s.rank }}. {{ s.name }}<span class="text-muted">（{{ s.code }}）</span>
              </span>
            </div>
            <div class="mt-1 text-[10px] text-muted">
              口径：判据冻结于 PLAN_SECTOR_LINKAGE.md v1.0；影子期只作对照，未进决策链。
            </div>
          </details>
        </div>
        <div v-if="expandedSnapshots.has(snap.date)">
          <table class="w-full text-sm">
            <thead>
              <tr class="border-t border-border text-muted text-xs">
                <th class="text-left py-2 px-3">代码</th>
                <th class="text-left py-2 px-3">名称</th>
                <th class="text-right py-2 px-3">评分</th>
                <th class="text-center py-2 px-3">信号</th>
                <th class="text-right py-2 px-3">快照价</th>
                <th class="text-right py-2 px-3">现价</th>
                <th class="text-right py-2 px-3">收益</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in snap.stocks" :key="s.code" class="border-b border-border/50 text-xs">
                <td class="py-1.5 px-3 font-mono text-accent">
                  {{ s.code }}<span v-if="boardChip(s.code)"
                    class="ml-1 px-1 rounded text-[10px] align-middle" :class="boardChip(s.code).cls">{{ boardChip(s.code).label }}</span>
                  <span v-if="patternCodes.has(s.code)"
                    class="ml-1 px-1 rounded text-[10px] align-middle" :class="PATTERN_CHIP"
                    title="当日命中「缩量启动」形态">缩量启动</span>
                </td>
                <td class="py-1.5 px-3">{{ s.name }}</td>
                <td class="py-1.5 px-3 text-right">{{ s.score }}</td>
                <td class="py-1.5 px-3 text-center">
                  <span class="px-1.5 py-0.5 rounded-full text-[10px]"
                    :class="s.signal.includes('买入') ? 'bg-emerald-500/20 text-emerald-400' :
                           s.signal.includes('卖出') ? 'bg-red-500/20 text-red-400' :
                           'bg-amber-500/20 text-amber-400'">{{ s.signal }}</span>
                </td>
                <td class="py-1.5 px-3 text-right text-muted">{{ s.price || '-' }}</td>
                <td class="py-1.5 px-3 text-right">{{ s.currentPrice || '-' }}</td>
                <td class="py-1.5 px-3 text-right" :class="(s.returnPct || 0) >= 0 ? 'text-rise' : 'text-fall'">
                  {{ s.returnPct != null ? (s.returnPct >= 0 ? '+' : '') + s.returnPct + '%' : '-' }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <!-- 空状态 -->
      <div v-if="!snapshotList.length" class="bg-card border border-border rounded-lg p-12 text-center text-muted">
        暂无快照记录，收盘后点击「保存当前排行快照」开始记录
      </div>
    </div>

    <!-- 历史回测面板 -->
    <div v-if="activeTab === 'backtest'" class="space-y-4">
      <!-- 配置区 -->
      <div class="bg-card border border-border rounded-lg p-4">
        <h2 class="text-lg font-bold mb-3">技术面历史回测</h2>
        <p class="text-xs text-muted mb-4">用过去 N 天的技术面评分模拟选股，计算持有 M 天后的实际收益。回测池：市值前 100 只。</p>
        <div class="flex items-end gap-4 flex-wrap">
          <div>
            <label class="text-xs text-muted block mb-1">选股数</label>
            <select v-model.number="btConfig.topN" class="bg-bg border border-border rounded px-2 py-1 text-sm">
              <option :value="5">Top 5</option>
              <option :value="10">Top 10</option>
              <option :value="20">Top 20</option>
            </select>
          </div>
          <div>
            <label class="text-xs text-muted block mb-1">回测天数</label>
            <select v-model.number="btConfig.days" class="bg-bg border border-border rounded px-2 py-1 text-sm">
              <option :value="30">30 天</option>
              <option :value="60">60 天</option>
              <option :value="90">90 天</option>
            </select>
          </div>
          <button @click="runBacktest" :disabled="btLoading"
            class="px-4 py-1.5 rounded text-sm bg-accent/20 text-accent hover:bg-accent/30 transition-colors disabled:opacity-40">
            {{ btLoading ? '回测中（约 30-60 秒）...' : '开始回测' }}
          </button>
        </div>
      </div>
      <!-- 结果区 -->
      <div v-if="btResult" class="bg-card border border-border rounded-lg p-4">
        <div class="text-xs text-muted mb-3">
          回测 {{ btResult.backtest_days }} 天 · {{ btResult.stock_pool_size }} 只股票池 · 每日选 Top {{ btResult.top_n }}
          <span v-if="btResult.source === 'local'"
                class="ml-1 px-1.5 py-0.5 rounded text-[10px] bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">本地计算</span>
          <span v-else
                class="ml-1 px-1.5 py-0.5 rounded text-[10px] bg-white/5 text-muted border border-border">后端计算</span>
        </div>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
          <div v-for="p in btResult.periods" :key="p" class="p-3 bg-bg rounded-lg text-center">
            <div class="text-muted text-xs mb-1">持有 {{ p }} 天</div>
            <div class="text-lg font-bold" :class="btResult.summary[p]?.avg_return >= 0 ? 'text-rise' : 'text-fall'">
              {{ btResult.summary[p]?.avg_return >= 0 ? '+' : '' }}{{ btResult.summary[p]?.avg_return }}%
            </div>
            <div class="text-xs mt-1">
              <span class="text-muted">胜率</span>
              <span class="font-bold" :class="btResult.summary[p]?.win_rate >= 50 ? 'text-rise' : 'text-fall'">
                {{ btResult.summary[p]?.win_rate }}%
              </span>
              <span class="text-muted ml-1">({{ btResult.summary[p]?.total }} 笔)</span>
            </div>
          </div>
        </div>
      </div>
      <!-- 空状态 -->
      <div v-if="!btResult && !btLoading" class="bg-card border border-border rounded-lg p-12 text-center text-muted">
        配置参数后点击「开始回测」，验证技术面评分的历史预测力
      </div>
    </div>

    <!-- 权重优化面板 -->
    <div v-if="activeTab === 'optimize'" class="space-y-4">
      <div class="bg-card border border-border rounded-lg p-4">
        <h2 class="text-lg font-bold mb-2">评分权重优化分析</h2>
        <p class="text-xs text-muted mb-4">
          基于历史快照的实际收益表现，分析技术面/资金面/基本面三个维度的预测力，建议更优的权重分配。
          数据越多分析越准确——建议积累 7 天以上已验证快照后再查看。
        </p>
        <div v-if="optLoading" class="text-center text-muted py-8">分析中...</div>
        <div v-else-if="optResult?.error" class="text-center text-muted py-8">{{ optResult.error }}</div>
        <div v-else-if="optResult" class="space-y-4">
          <!-- 信号等级胜率 -->
          <div>
            <h3 class="text-sm font-semibold mb-2">
              各信号等级历史胜率
              <span class="text-xs font-normal text-muted">
                {{ optResult.horizon_days ? `（固定持有 ${optResult.horizon_days} 个交易日）` : '（快照日→现价混合窗口）' }}
              </span>
            </h3>
            <p class="text-[11px] text-muted mb-2">
              口径说明：买入信号存在短期（1 日）反转效应——快照时点技术形态最强 = 已涨过一段，
              次日回调概率高；持有拉长到 5 日后胜率显著回升（分桶实测 1日 39.7% → 5日 53.6%）。
              本面板为固定 5 日口径，与"买入后拿一天就走"的实际体感不同。
            </p>
            <div class="grid grid-cols-2 md:grid-cols-5 gap-2">
              <div v-for="(stats, sig) in optResult.signal_analysis" :key="sig"
                class="p-2 rounded-lg bg-bg text-center">
                <div class="text-xs text-muted">{{ sig }}</div>
                <div class="text-lg font-bold mt-1" :class="stats.win_rate >= 50 ? 'text-rise' : 'text-fall'">
                  {{ stats.win_rate }}%
                </div>
                <div class="text-[10px] text-muted">{{ stats.count }}次 · 均{{ stats.avg_return >= 0 ? '+' : '' }}{{ stats.avg_return }}%</div>
              </div>
            </div>
          </div>
          <!-- 维度预测力 -->
          <div>
            <h3 class="text-sm font-semibold mb-2">维度预测力（与实际收益的相关性）</h3>
            <div class="grid grid-cols-3 gap-3">
              <div v-for="(corr, dim) in optResult.dim_correlation" :key="dim"
                class="p-3 rounded-lg bg-bg text-center">
                <div class="text-xs text-muted">{{ dim }}</div>
                <div v-if="corr !== null" class="text-lg font-bold mt-1"
                  :class="corr > 0.1 ? 'text-emerald-400' : corr < -0.1 ? 'text-red-400' : 'text-amber-400'">
                  {{ corr >= 0 ? '+' : '' }}{{ corr }}
                </div>
                <div v-else class="text-sm text-muted mt-1">数据不足</div>
              </div>
            </div>
            <p class="text-[10px] text-muted mt-1">相关系数 >0 表示该维度分高时实际收益好，越接近 +1 预测力越强</p>
          </div>
          <!-- 权重建议 -->
          <div>
            <h3 class="text-sm font-semibold mb-2">权重调整建议</h3>
            <div class="grid grid-cols-3 gap-3 mb-3">
              <div v-for="(cur, dim) in optResult.current_weights" :key="dim" class="p-3 rounded-lg bg-bg">
                <div class="text-xs text-muted mb-1">{{ dim }}</div>
                <div class="flex items-end gap-2">
                  <span class="text-lg font-bold">{{ (cur * 100).toFixed(0) }}%</span>
                  <span v-if="optResult.suggested_weights[dim] !== cur" class="text-sm text-accent mb-0.5">
                    → {{ (optResult.suggested_weights[dim] * 100).toFixed(0) }}%
                  </span>
                </div>
              </div>
            </div>
            <div class="space-y-1">
              <div v-for="(msg, i) in optResult.advice" :key="i" class="text-xs text-muted">· {{ msg }}</div>
            </div>
          </div>
          <div class="text-[10px] text-muted border-t border-border pt-2">
            样本量：{{ optResult.sample_size }} 条记录（{{ optResult.snapshot_count }} 天快照）。
            样本 <100 条时建议仅供参考，系统用保守混合策略（70%当前+30%最优）避免过拟合。
          </div>
        </div>
        <div v-else class="text-center text-muted py-8">
          切换到此处后自动分析，基于历史已验证快照评估评分权重
        </div>
      </div>
    </div>

    <!-- 异动监控面板 -->
    <div v-if="activeTab === 'anomaly'" class="space-y-4">
      <div class="bg-card border border-border rounded-lg p-4">
        <div class="flex items-center justify-between flex-wrap gap-3 mb-3">
          <div>
            <h2 class="text-lg font-bold">全市场异动监控</h2>
            <!-- ★ 2026-10-08：与后端 `_detect_anomaly` 同步（新增 放量/急拉升/急跳水，
                 涨跌停改为**真值限价**比对 ⇒ ST(±5%)/创业板科创板(±20%) 也能判出） -->
            <p class="text-xs text-muted mt-1">检测 急涨≥5% · 急跌≤-5% · 涨停/跌停（真值限价，含ST/创业板） · 高换手&gt;10% · 大振幅&gt;8% · 放量（量比≥3且有方向） · 急拉升/急跳水（5分钟涨速≥3%）</p>
          </div>
          <div class="flex items-center gap-2">
            <span class="text-xs text-muted">共 {{ anomalyTotal }} 条异动</span>
            <button @click="loadAnomalies" :disabled="anomalyLoading"
              class="px-3 py-1 rounded text-xs bg-accent/15 text-accent hover:bg-accent/25 transition-colors disabled:opacity-50">
              {{ anomalyLoading ? '加载中...' : '刷新' }}
            </button>
          </div>
        </div>
        <!-- 过滤按钮 -->
        <div class="flex gap-2 mb-3">
          <button @click="anomalyFilter = 'all'"
            :class="anomalyFilter === 'all' ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-3 py-1 rounded text-xs transition-colors">全部</button>
          <button @click="anomalyFilter = 'watched'"
            :class="anomalyFilter === 'watched' ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-3 py-1 rounded text-xs transition-colors">仅持仓</button>
          <button @click="anomalyFilter = 'high'"
            :class="anomalyFilter === 'high' ? 'bg-accent/20 text-accent' : 'bg-white/5 text-muted hover:text-gray-200'"
            class="px-3 py-1 rounded text-xs transition-colors">高严重度</button>
        </div>
        <!-- 异动列表 -->
        <div v-if="anomalyLoading" class="text-center text-muted py-8">扫描全市场缓存中...</div>
        <div v-else-if="filteredAnomalies.length" class="grid grid-cols-1 md:grid-cols-2 gap-2">
          <div v-for="a in filteredAnomalies" :key="a.code"
            class="flex items-center justify-between px-3 py-2 rounded bg-bg hover:bg-white/3 transition-colors cursor-pointer"
            @click="goDetail(a.code)">
            <div class="flex items-center gap-2 min-w-0">
              <span v-if="a.is_watched" class="px-1 py-0.5 rounded text-[10px] bg-amber-500/20 text-amber-400 flex-shrink-0">持仓</span>
              <span class="text-sm truncate">{{ a.name }}</span>
              <span class="text-xs text-muted font-mono">{{ a.code }}</span>
            </div>
            <div class="flex items-center gap-2 flex-shrink-0">
              <!-- 异动标签 -->
              <span v-for="tag in a.tags" :key="tag"
                class="px-1.5 py-0.5 rounded text-[10px]"
                :class="tag.includes('涨') || tag === '涨停' ? 'bg-red-500/20 text-red-400' :
                       tag.includes('跌') || tag === '跌停' ? 'bg-emerald-500/20 text-emerald-400' :
                       'bg-amber-500/20 text-amber-400'">
                {{ tag }}
              </span>
              <!-- 涨跌幅 -->
              <span class="text-xs font-mono font-bold w-16 text-right"
                :class="(a.change_pct || 0) > 0 ? 'text-red-400' : (a.change_pct || 0) < 0 ? 'text-emerald-400' : 'text-muted'">
                {{ (a.change_pct || 0) > 0 ? '+' : '' }}{{ (a.change_pct || 0).toFixed(2) }}%
              </span>
              <!-- 现价 -->
              <span class="text-xs font-mono w-16 text-right">{{ a.price }}</span>
            </div>
          </div>
        </div>
        <div v-else class="text-center text-muted py-8">
          暂无符合条件的异动记录
        </div>
      </div>
    </div>

    <!-- 板块分析面板 -->
    <div v-if="activeTab === 'sector'" class="space-y-4">
      <!-- 行业板块涨跌 -->
      <div class="bg-card border border-border rounded-lg p-4">
        <h2 class="text-lg font-bold mb-3">行业板块涨跌</h2>
        <div v-if="sectorLoading" class="text-center text-muted py-8">加载中...</div>
        <div v-else-if="sectorData.length" class="grid grid-cols-1 md:grid-cols-2 gap-2">
          <div v-for="(s, idx) in sectorData.slice(0, 20)" :key="idx"
            class="flex items-center justify-between px-3 py-2 rounded bg-bg hover:bg-white/3 transition-colors">
            <div class="flex items-center gap-2">
              <span class="text-xs text-muted w-5">{{ idx + 1 }}</span>
              <span class="text-sm">{{ s.name }}</span>
            </div>
            <div class="flex items-center gap-3 text-xs">
              <span class="text-muted">涨{{ s.up_count || 0 }}家</span>
              <span class="font-mono font-bold"
                :class="(s.change_pct || 0) > 0 ? 'text-red-400' : (s.change_pct || 0) < 0 ? 'text-emerald-400' : 'text-muted'">
                {{ (s.change_pct || 0) > 0 ? '+' : '' }}{{ (s.change_pct || 0).toFixed(2) }}%
              </span>
            </div>
          </div>
        </div>
      </div>
      <!-- 行业资金流 -->
      <div class="bg-card border border-border rounded-lg p-4">
        <h2 class="text-lg font-bold mb-3">行业资金流向（主力净流入）</h2>
        <div v-if="sectorFlowData.length" class="grid grid-cols-1 md:grid-cols-2 gap-2">
          <div v-for="(s, idx) in sectorFlowData.slice(0, 20)" :key="'f'+idx"
            class="flex items-center justify-between px-3 py-2 rounded bg-bg hover:bg-white/3 transition-colors">
            <div class="flex items-center gap-2">
              <span class="text-xs text-muted w-5">{{ idx + 1 }}</span>
              <span class="text-sm">{{ s.name }}</span>
            </div>
            <div class="text-xs font-mono font-bold"
              :class="(s.main_net_inflow || 0) > 0 ? 'text-red-400' : 'text-emerald-400'">
              {{ ((s.main_net_inflow || 0) / 100000000).toFixed(2) }}亿
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { upsertUserWatch, getUserWatchlist } from '../api'
import { getScoreTop, getScoreBottom, getScoreBySignal, getBatchPrices, getBacktest, getSectorIndustry, getIndustryFlow, getWeightAdvice, getAnomalies, getRankingPersistence, checkExitAlerts, getKlineCacheStatus, triggerDailyBatch, getSnapshots, captureScoreSnapshot, getShadowRank, getShadowDefensive, getDefensiveGroup, getGateWatch, getBatchIndustry, getPortfolioRadar, getPushLog, getRadarAnalysis,
  getPatternScan, getPatternWatch, addPatternWatch, updatePatternWatch, deletePatternWatch,
  getPatternConfig, getPatternHighlightCodes, getSectorStrength, getPickSignalsList } from '../api'
// ★ 2026-12-06（H4）：市场状态共享缓存（同名函数，调用处零改动）
//   ⚠️ `getMarketOverview` 此前曾漏 import 导致 `checkMarketAlerts` 静默失效，
//      现在从本模块导入，**不要再删这一行**。
import {
  getMarketOverviewCached as getMarketOverview,
  getMarketTemperatureCached as getMarketTemperature,
} from '../composables/useMarketSessionState'
import { xqUrl } from '../composables/displayMeta'
// ★ 2026-10-08 P3：异动分析入口（共享组件；工作台观察池 import 同一份，防两处漂移）
import AnomalyEntry from '../components/AnomalyEntry.vue'
// ★ 2026-09-25：主力阶段配色 / 战法中文名 / 闸门就绪配色**抽到共享模块** ——
//   原先定义在本文件内，工作台要用只能复制 ⇒ 两份必然漂移（用户要求两处"颜色与命名一致"）。
// ★ 2026-10-10（P1-2）：加 `CONSEC_STYLE`（连续净流入分档配色）——与详情页/工作台同一份共享源。
import { PHASE_STYLE, CONSEC_STYLE, STRATEGY_SHORT, strategyShort, readyCls, boardChip, PATTERN_CHIP } from '../composables/displayMeta'
// ★ 2026-10-11（L1/L2）：本页原先**没有渲染器**（「系统自洽性审查」的 LLM 输出是裸文本 ⇒
//   星号外露、看不出重点）；现统一交给「观点卡」（内含全站唯一渲染器 `composables/markdown`）。
import InsightBody from '../components/InsightBody.vue'
import { addPosition, usePortfolio, isTradingTime, getRefreshInterval } from '../composables/usePortfolio'
import { useFrontendScoring, runLocalBacktest, scoreCodeList } from '../composables/useFrontendScoring'
// ★ 2026-09-27 数据可信度标注（本页主商品是「评分」，需明确其未验证状态）
import { useVerification, STATUS_STYLE, verifyTip } from '../composables/useVerification'

const router = useRouter()
// ★ 2026-09-28：`?tab=` 直达（工作台「观察池 → 详情」）需要读 query。
const route = useRoute()

// 数据可信度（幂等；失败静默不影响主流程）
const { load: loadVer, statusOf: verStatus } = useVerification()

// bottom / signal 入口暂隐藏（后续优化完再开放）
const tabs = [
  { key: 'top', label: '评分 Top 50' },
  { key: 'positions', label: '我的持仓' },
  { key: 'radar', label: '今日雷达' },
  { key: 'watch', label: '观察池' },
  { key: 'pattern', label: '形态扫描' },
  { key: 'etf', label: 'ETF 热度' },
  { key: 'shadow', label: '衰减对比' },
  { key: 'sector', label: '板块分析' },
  // ★ 2026-10-20：板块联动筛选（强势板块 + 联动版 Top50）。影子期也照常展示，
  //   但不改主榜/ranking_history —— 用户要看的是"这套规则会选出什么"。
  { key: 'linkage', label: '板块联动' },
  // ★ 2026-10-25（用户："新增阴跌防御影子榜独立标签页，与板块联动并列"）：
  //   H2' 旁路影子榜（银行组 ×1.80，阴跌段门控）。与「板块联动」同为**影子期对照**，
  //   不改生产榜/ranking_history、不进决策链 ⇒ 放在联动旁边，交互与布局保持一致。
  { key: 'defensive', label: '防御影子榜' },
  { key: 'verify', label: '胜率回查' },
  { key: 'backtest', label: '历史回测' },
  { key: 'optimize', label: '权重优化' },
  { key: 'anomaly', label: '异动监控' },
]
// ★★★ 2026-12-06（H6 保守版）：7 个 tab 与其他路由页**真重复**，改为跳转。
//   判定标准：目标页有**完整独立实现**，不是简单搬走。
//   ⚠️ 刻意保留的 6 个：top / watch（闸门 ready 候选池，与自选股不同）/
//      pattern（缩量启动观察，非战法信号）/ shadow（衰减对比）/ linkage / defensive
//      —— 这些是评分榜上下文里的专属视图，跳走会丢上下文。
const EXTERNAL_TABS = {
  positions: { path: '/portfolio', label: '我的持仓' },
  radar: { path: '/timeline', label: '全天时间线' },
  etf: { path: '/capital', label: '资金流向' },
  sector: { path: '/sector', label: '板块分化' },
  verify: { path: '/score/stats', label: '评分验证' },
  backtest: { path: '/backtest', label: '回测中心' },
  anomaly: { path: '/monitor', label: '快讯监控' },
}

const signalOptions = ['强烈买入', '买入', '观望', '卖出', '强烈卖出']

const activeTab = ref('top')
const signalType = ref('买入')
const tableData = ref([])
// ★ 观察池（2026-09-22）：买入闸门 ready≥2 的「等状态」候选
const gateWatch = ref({ regime: '', total: 0, ready3: 0, items: [] })
const gateWatchLoading = ref(false)
// ── 缩量启动形态扫描 / 观察（2026-10-15）：候选清单 + 观察追踪，描述性观察，非信号 ──
const patternScan = ref({ date: null, n: 0, items: [] })
const patternWatch = ref([])
const patternCodes = ref(new Set())       // 当日命中 code 集合（榜单醒目标注）
const patternConfig = ref({})
const patternWatchCodes = computed(() => new Set(patternWatch.value.map(w => w.code)))
async function loadPatternCodes() {
  try { const r = await getPatternHighlightCodes(); if (r?.codes) patternCodes.value = new Set(r.codes) } catch (e) {}
}
async function loadPatternScan() {
  try { patternScan.value = (await getPatternScan()) || { items: [] } } catch (e) { patternScan.value = { items: [] } }
}
async function loadPatternWatch() {
  try { patternWatch.value = (await getPatternWatch())?.items || [] } catch (e) { patternWatch.value = [] }
}
async function loadPatternConfig() {
  try { patternConfig.value = (await getPatternConfig()) || {} } catch (e) {}
}

// ── 影子选票（2026-12-26，pick_signals 只记账不决策）──
//   ① Top50×建仓计划：detail 买点=support（回踩限价，t_build 语义）/ 目标=resistance /
//      止损=support−0.5×ATR；② 战法定制（D3 三闸）：买点=entry（信号日收盘）/ 止损=stop /
//      目标=target。t1/t3/t5 = 信号日次日开盘口径，由后端 update_shadow 自动回填（未到期 —）。
const tbuildRows = ref([])
const customRows = ref([])
const shadowErr = ref('')
const TBUILD_DAYS = 10
async function loadTbuildShadow() {
  try {
    // nocache=1：本地开发 VITE_LOCAL_CACHE=1 永不过期时，别把这张小台账冻在旧快照
    const r = await getPickSignalsList({ days: TBUILD_DAYS, nocache: 1 })
    // http.get 返回 axios response（数据在 .data；缓存命中拦截器同样还原成 response）
    const body = r?.data || r || {}
    const rows = body.rows || []
    tbuildRows.value = rows.filter(x => x.source === 'top50_tbuild')
    customRows.value = rows.filter(x => x.source === 'strategy_custom')
    shadowErr.value = ''
  } catch (e) {
    tbuildRows.value = []; customRows.value = []
    shadowErr.value = e?.message || '网络/接口异常'
  }
}
function pctCls(v) { return v == null ? 'text-muted' : (v > 0 ? 'text-rise' : (v < 0 ? 'text-fall' : 'text-muted')) }
function fmtPct(v) { return v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(2) + '%' }
async function addPattern(code) { try { await addPatternWatch(code); await loadPatternWatch() } catch (e) { console.warn(e) } }
async function removePattern(code) { try { await deletePatternWatch(code); await loadPatternWatch() } catch (e) { console.warn(e) } }
async function setPatternStatus(code, status) { try { await updatePatternWatch(code, { status }) } catch (e) {} }

// ── 板块联动筛选（2026-10-20；判据冻结于 PLAN_SECTOR_LINKAGE.md v1.0）────────────
// 影子期（shadow）也照常展示：行业强度清单 + 联动版 Top50，仅作"会选出什么"的对照，
// 不改主榜、不改 ranking_history、不进决策链。
const linkageLoading = ref(false)
const linkageStrength = ref({})
const linkageRows = ref([])
const linkageMeta = ref({})
// 表格复用主榜渲染：联动 tab 用过滤版，其余 tab 用原榜（列完全一致，不做第二套表格）
const showTopCols = computed(() => activeTab.value === 'top' || activeTab.value === 'linkage')
const displayRows = computed(() =>
  activeTab.value === 'linkage' ? linkageRows.value : tableData.value)
// ── 阴跌防御影子榜（2026-10-25；H2' 判据冻结 §7 v1.0）──────────────────────────
//   数据只读日批快照（`shadow_rank_daily.variant='defensive'`）——不重算，理由见后端
//   `/batch/shadow-defensive` 注释（防御因子依赖等权锚判态，请求内重算必然漂移）。
//   定位与「板块联动」同级：**影子期对照**，不改生产榜、不进决策链。
const defLoading = ref(false)
const defErr = ref('')
const defData = ref({ ok: false, items: [], date: '', gate: false,
                       eq_state: '', eq_date: '', delta: null, note: '' })
const defEqText = computed(() => {
  const s = defData.value.eq_state
  return ({ bear_slow: '阴跌', bear_fast: '急跌', bull_slow: '慢牛', bull_fast: '快牛',
            sideways: '震荡' })[s] || s || '—'
})
const defGateText = computed(() => (defData.value.gate
  ? `门控 ON（${defEqText.value}段 ⇒ 防御组加成生效）`
  : `门控 OFF（当前${defEqText.value}段 ⇒ 榜 = 生产口径）`))
const defDeltaText = computed(() => (defData.value.delta == null
  ? '—' : `×${(1 + Number(defData.value.delta)).toFixed(2)}`))

async function loadDefShadow() {
  defLoading.value = true
  defErr.value = ''
  try {
    const { data } = await getShadowDefensive(50, false)
    defData.value = {
      ok: !!(data && data.ok),
      live: false,
      as_of: '',
      items: (data && data.items) || [],
      date: (data && data.date) || '',
      gate: !!(data && data.gate),
      eq_state: (data && data.eq_state) || '',
      eq_date: (data && data.eq_date) || '',
      delta: (data && data.delta != null) ? data.delta : null,
      note: (data && (data.note || data.reason)) || '',
    }
  } catch (e) {
    // 失败保留上次值（铁律 11），只标错
    defErr.value = '读取失败：' + (e?.message || e)
  } finally {
    defLoading.value = false
  }
}

// ★ 2026-10-25（用户："想让它在盘中变动"）：**实时预览** —— 用当前精算榜代入同一冻结
//   公式（阴跌段内银行组 ×(1+δ)）重排，盘中随行情/评分变化。它不是官方影子榜
//   （官方仍是日批一版、用于判定），表格里会明确标「实时预览 + 时间」。
//   ⚠️ 首次会触发全市场精算（~1 分钟；后端有 3 分钟结果缓存）⇒ 只能点按钮触发，
//      不能挂轮询。
const defLiveLoading = ref(false)
// ★ 2026-10-25（用户选"前端本地引擎算组内 100 只"）：宽防御组名单（日批小表 ≈15KB）
const defGroup = ref({ ok: false, date: '', items: [], counts: {}, gate: false, eq_state: '' })
async function loadDefGroup() {
  try {
    const { data } = await getDefensiveGroup()
    defGroup.value = {
      ok: !!(data && data.ok),
      date: (data && data.date) || '',
      items: (data && data.items) || [],
      counts: (data && data.counts) || {},
      gate: !!(data && data.gate),
      eq_state: (data && data.eq_state) || '',
    }
  } catch (e) {
    console.warn('[defensive] 宽防御组读取失败:', e?.message || e)
  }
}

async function loadDefLive() {
  if (defLiveLoading.value) return
  // ① 本地引擎优先（零后端精算 egress）：名单内 ~137 只逐只精算
  if (useFrontendMode.value && frontendDbReady.value && (defGroup.value.items || []).length) {
    defLiveLoading.value = true
    defErr.value = ''
    try {
      const rows = await scoreCodeList(defGroup.value.items.map(x => x.code))
      if (!rows || !rows.length) {
        defErr.value = '本地精算无结果（K 线包未覆盖组内代码？可先在页面内下载 K 线包）'
        return
      }
      const delta = defData.value.delta != null ? Number(defData.value.delta) : 0.80
      const gate = !!defGroup.value.gate
      const items = rows
        .map(r => ({
          code: r.code, name: r.name || '', raw_score: r.total_score,
          total_score: gate
            ? Math.round(Number(r.total_score || 0) * (1 + delta) * 10) / 10
            : r.total_score,
          change_pct: r.change_pct, boosted: gate,
        }))
        .sort((a, b) => (b.total_score || 0) - (a.total_score || 0))
        .slice(0, 50)
        .map((x, i) => ({ ...x, rank_pos: i + 1 }))
      defData.value = {
        ...defData.value,
        ok: true, live: true, local: true,
        gate, eq_state: defGroup.value.eq_state || defData.value.eq_state,
        date: defGroup.value.date || defData.value.date,
        as_of: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
        items, n: items.length,
        note: '本地引擎精算（浏览器内，零后端精算流量）；宽防御组，非官方影子榜',
      }
    } catch (e) {
      defErr.value = '本地精算失败：' + (e?.message || e)
    } finally {
      defLiveLoading.value = false
    }
    return
  }
  // ② 回退：后端实时重排（本地引擎未就绪；首次约 1 分钟）
  defLiveLoading.value = true
  defErr.value = ''
  try {
    const { data } = await getShadowDefensive(50, true)
    if (!data || data.ok === false) {
      defErr.value = (data && (data.note || data.reason)) || '实时重排失败'
      return
    }
    defData.value = {
      ok: true,
      live: true,
      as_of: (data && data.as_of) || '',
      items: (data && data.items) || [],
      date: (data && data.date) || '',
      gate: !!(data && data.gate),
      eq_state: (data && data.eq_state) || '',
      eq_date: (data && data.eq_date) || '',
      delta: (data && data.delta != null) ? data.delta : null,
      note: (data && data.note) || '',
    }
  } catch (e) {
    defErr.value = '实时重排失败：' + (e?.message || e)
  } finally {
    defLiveLoading.value = false
  }
}

const linkageReasonCN = {
  ok: '过滤生效', bull_market: '普涨日（行业选择无增量）', no_strong: '今日无强势板块',
  unavailable: '强度数据不可用', insufficient_days: '历史数据不足',
  insufficient_industries: '参评行业不足', error: '读取失败', mode_off: '未启用',
}
const linkageModeText = computed(() => ({
  off: '未启用', shadow: '影子期（不改榜单）', on: '已生效',
}[linkageStrength.value?.mode] || '—'))
const linkageModeCls = computed(() => linkageStrength.value?.mode === 'on'
  ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
  : 'bg-amber-500/15 text-amber-300 border-amber-500/30')
const linkageStrong = computed(() =>
  (linkageStrength.value?.industries || []).filter(x => x.is_strong))
const linkageOthers = computed(() =>
  (linkageStrength.value?.industries || []).filter(x => !x.is_strong).slice(0, 10))
const linkageReasonText = computed(() =>
  linkageReasonCN[linkageMeta.value?.reason || linkageStrength.value?.reason] || '未生效')

async function loadLinkage() {
  linkageLoading.value = true
  try {
    // 强度清单（含各行业 ret5/ret10）+ 后端当前榜单（含 data_sector 过滤版）
    const [ss, top] = await Promise.all([
      getSectorStrength(),
      getScoreTop({ limit: 50 }),
    ])
    linkageStrength.value = (ss && ss.data) || {}
    const t = (top && top.data) || {}
    linkageRows.value = t.data_sector || []
    linkageMeta.value = t.sector_filter || {}
    // 「连续/可信度」两列与主榜一致 ⇒ 需要单独取（失败只影响这两列显示 "-"）
    try {
      const codes = linkageRows.value.map(x => x.code)
      if (codes.length) {
        const pr = await getRankingPersistence(codes)
        const list = (pr && pr.data && pr.data.data) || []
        const map = { ...persistenceMap.value }
        for (const it of list) map[it.code] = it
        persistenceMap.value = map
      }
    } catch (e) {
      console.warn('[linkage] 连续/可信度加载失败（该两列显示 -）:', e?.message)
    }
  } catch (e) {
    console.warn('[linkage] 加载失败（页面其余部分不受影响）:', e?.message)
  } finally {
    linkageLoading.value = false
  }
}
async function setPatternNote(code, note) { try { await updatePatternWatch(code, { note }) } catch (e) {} }
// ★ 持仓雷达（2026-09-23）：以**用户持仓**为主轴的状态聚合
//   （评分 / 主力阶段 / 闸门就绪 / 战法命中 / 是否在观察池 / 所属板块被矛盾点名）
const portfolioRadar = ref({ items: [], summary: {}, market: {}, regime: '' })
const portfolioRadarLoading = ref(false)
const portfolioRadarError = ref('')
const portfolioRadarWarming = ref(false)
// ★ 今日雷达（2026-09-23）：系统提示时间线（信号总线 —— 覆盖全部推送入口而无需逐个翻）
const pushLog = ref({ stats: {}, items: [], dates: [] })
const pushLogLoading = ref(false)
const pushLogError = ref('')
// 双信号交叉筛选（战法命中 = 闸门 ready ∩ 战法信号，两个独立体系）
const watchOnlyStrategy = ref(false)
// ★ 2026-09-25：`STRATEGY_SHORT` / `strategyShort` / `PHASE_STYLE`（主力阶段配色）已移到
//   `composables/displayMeta.js` **共享** —— 工作台观察池要用同一份配色与战法中文名
//   （用户要求两处一致），复制两份必然漂移。模板里的引用名不变，见文件顶部 import。
// ── 持仓雷达的局部格式化（2026-09-23）────────────────────────────────────────
// ★ 复用语义，不新建第二套：
//   · 主力阶段 → 全站 `PHASE_STYLE`（绿=机会 / 红=风险）
//   · 涨跌与盈亏 → **A 股习惯红涨绿跌**（与观察池 `wpColor`、榜单 Top50 同口径）
// ★ 2026-10-25：主力阶段中文名（`phase_cn` 缺失时的兜底，例如旧指标包/本地缓存）
const PHASE_CN = {
  accumulation: '吸筹', markup: '拉升', distribution: '出货',
  decline: '下跌', sideways: '盘整', shakeout: '洗盘',
}
function phaseText(p) { return PHASE_CN[p] || p || '—' }
// 资金流是否缺失：后端下发 flow_missing；本地包/旧数据回退看 flow5_amt 是否为空
function mfNoFlow(mf) {
  return mf ? (mf.flow_missing != null ? mf.flow_missing : mf.flow5_amt == null) : true
}

function pnlText(v) {
  if (v == null) return '—'
  const n = Number(v)
  return Number.isFinite(n) ? (n > 0 ? '+' : '') + n.toFixed(2) + '%' : '—'
}
function pnlCls(v) {
  if (v == null) return 'text-muted'
  const n = Number(v)
  if (!Number.isFinite(n) || n === 0) return 'text-muted'
  return n > 0 ? 'text-red-400' : 'text-emerald-400'
}
// ★ 2026-09-25：`readyCls`（闸门就绪配色）已移到 `composables/displayMeta.js`（共享，见顶部 import）
/** 持仓提示级别配色：risk 红 / opportunity 绿 / info 灰 */
function alertCls(level) {
  return level === 'risk' ? 'text-red-400'
    : level === 'opportunity' ? 'text-emerald-400' : 'text-muted'
}

// ── 今日雷达：推送分类标签（键与后端 `category` 语义一致）────────────────────
const CAT_LABEL = { risk: '风险', coach: '教练', brief: '简报', alert: '提醒' }
function catLabel(c) { return CAT_LABEL[c] || c || '其他' }
function catCls(c) {
  return c === 'risk' ? 'bg-red-500/20 text-red-400'
    : c === 'coach' ? 'bg-amber-500/20 text-amber-400'
      : 'bg-white/10 text-muted'
}
/** 顶部概览：按分类计数（后端 stats.by_category） */
const pushLogCatSummary = computed(() => {
  const m = pushLog.value.stats?.by_category || {}
  const parts = Object.entries(m).map(([k, v]) => catLabel(k) + ' ' + v)
  return parts.length ? parts.join(' ｜ ') : '—'
})
const watchStrategyCount = computed(() =>
  (gateWatch.value.items || []).filter(g => g.strategies && g.strategies.length).length)
const watchItems = computed(() => watchOnlyStrategy.value
  ? (gateWatch.value.items || []).filter(g => g.strategies && g.strategies.length)
  : (gateWatch.value.items || []))
const cacheStatus = ref('loading')
// ★ 2026-09-23：运维/计算状态默认**折叠** —— 原先「K线缓存 + 本地计算切换 + 进度条」
//   占满第一屏，而"这个榜怎么用"完全没位置（用户两次追问榜单的意义）。折叠后第一屏
//   回归「定位说明 + 候选漏斗」。
const showOps = ref(false)
const rankMode = ref('total_score')   // total_score | composite（nb 市组合分排序口径）

// ★ 2026-10-19 板块联动（判据冻结于 PLAN_SECTOR_LINKAGE.md v1.0）：
//   只在后端 SECTOR_LINKAGE_MODE=on 时出现；文案只解释"为什么没过滤"，不自行推导结论。
const SECTOR_REASON_CN = {
  ok: '过滤生效',
  bull_market: '普涨日（行业选择无增量）',
  no_strong: '今日无强势板块',
  unavailable: '强度数据不可用',
  insufficient_days: '历史数据不足',
  insufficient_industries: '参评行业不足',
  error: '读取失败',
  mode_off: '未启用',
}
const sectorFilterReasonText = computed(() =>
  SECTOR_REASON_CN[sectorFilterMeta.value?.reason] || '未启用')
const stats = reactive({ total: 0, buyCount: 0, watchCount: 0, sellCount: 0 })
const temp = ref({})   // 市场环境温度（独立信号）
// ── 影子榜对比（生产 / 梯度衰减 / ×0 对照）──
const shadowData = ref({ date: null, base: [], zero: [], grad: [], overlap: {}, note: '' })
const shadowLoading = ref(false)
const shadowError = ref('')
const shadowCols = [
  { key: 'base', label: '生产榜', hint: '当前评分' },
  { key: 'grad', label: '梯度衰减', hint: '主·0-5天剔除/6-20天×0.5' },
  { key: 'zero', label: '×0 对照', hint: '公告后≤25天归零' },
]

// ── 自动刷新（盘中每60秒，非交易时段不自动刷新）──
const autoCountdown = ref(60)
const isTradingNow = ref(isTradingTime())
let refreshTimer = null

// ── 持仓联动 ──
const { positions } = usePortfolio()
const portfolioCodes = computed(() => new Set(positions.value.map(p => p.code)))

// ── 自选联动 ──
const watchCodes = ref(new Set())
async function loadWatchCodes() {
  try {
    const { data } = await getUserWatchlist()
    watchCodes.value = new Set((data || []).map(x => x.code))
  } catch (e) { /* 未登录/无自选不阻塞排行 */ }
}
// ── 页内盘中警示条（12s 轮询市场总览：指数急跌/涨跌比/跌停，秒级滞后）──
const marketAlerts = ref([])
let alertTimer = null
const _ALERT_RULES = [
  { key: 'indexdrop', test: (o) => {
      const idx = (o.indices || []).find(i => i.name === '上证指数')
      if (!idx || idx.change_pct == null) return null
      if (idx.change_pct <= -2.5) return { sev: '🔴', text: `上证急跌 ${idx.change_pct.toFixed(2)}%——不接飞刀、不加仓` }
      if (idx.change_pct <= -1.5) return { sev: '🟡', text: `上证下跌 ${idx.change_pct.toFixed(2)}%——单边走弱` }
      return null
    } },
  { key: 'breadth', test: (o) => {
      const st = o.stats || {}
      if (!st.up_count || !st.down_count) return null
      const r = st.up_count / Math.max(1, st.down_count)
      if (r < 0.25) return { sev: '🔴', text: `涨跌比 ${st.up_count}/${st.down_count}（${r.toFixed(2)}）——跌停潮式结构恶化` }
      return null
    } },
  { key: 'limitdown', test: (o) => {
      const ld = (o.stats || {}).limit_down
      if (ld >= 30) return { sev: ld >= 60 ? '🔴' : '🟡', text: `跌停 ${ld} 只——恐慌蔓延，不抄底、不补仓` }
      return null
    } },
]
async function checkMarketAlerts() {
  // 休盘时数据冻结、警示不可能新触发 → 清空并停查（与项目"非交易时段不轮询"规范一致）
  if (!isTradingTime()) {
    marketAlerts.value = []
    return
  }
  try {
    const { data: o } = await getMarketOverview()
    const hits = _ALERT_RULES.map(r => r.test(o)).filter(Boolean)
    marketAlerts.value = hits
  } catch { marketAlerts.value = [] }
}
function startMarketAlerts() {
  stopMarketAlerts()
  checkMarketAlerts()
  alertTimer = setInterval(checkMarketAlerts, 12000)
}
function stopMarketAlerts() {
  if (alertTimer) { clearInterval(alertTimer); alertTimer = null }
}

async function quickAddWatch(item) {
  try {
    await upsertUserWatch({ code: item.code, name: item.name,
                            note: `评分${item.total_score} ${item.signal}` })
    watchCodes.value = new Set([...watchCodes.value, item.code])
  } catch (e) { alert('加自选失败：' + (e.response?.data?.detail || e.message)) }
}

// ── 排行榜可信度（连续上榜天数） ──
const persistenceMap = ref({})  // { code: { consecutive_days, trust_score, trust_grade, advice } }
const persistenceError = ref('')

// ── 持仓撤退提醒 ──
const exitAlerts = ref([])

// ── 前端评分系统 ──
const {
  dbReady: frontendDbReady,
  dbStockCount: frontendStockCount,
  isComputing: frontendComputing,
  isUpdating: frontendUpdating,
  updateProgress: frontendProgress,
  error: frontendError,
  poolCount: frontendPoolCount,
  sectorFilterMeta,
  useFrontendMode,
  initFrontendScoring,
  downloadKlineData,
  computeRanking,
  shadowBoards,
  saveFrontendModePreference,
} = useFrontendScoring()
const frontendInitialized = ref(false)

// ── K线缓存状态 ──
const klineCacheStatus = ref(null)
const klineCacheRefreshing = ref(false)
// 重任务已投递 GitHub Actions 的反馈文案
const klineCacheMsg = ref('')

function quickAddPosition(item) {
  // 以当前价 + 默认 100 股添加到持仓
  const price = item.buy_point?.current_price || 0
  if (!price) return
  addPosition({
    code: item.code,
    name: item.name,
    cost: price,
    shares: 100,
    note: `评分${item.total_score} ${item.signal}`,
  })
}

// ── 加载排行榜可信度 ──
async function loadPersistence() {
  if (!tableData.value.length || activeTab.value !== 'top') return
  persistenceError.value = ''
  try {
    const codes = tableData.value.map(i => i.code)
    const { data } = await getRankingPersistence(codes)
    const list = data.data || []
    if (data.error) {
      persistenceError.value = data.error
      persistenceMap.value = {}
      return
    }
    const map = {}
    for (const item of list) {
      map[item.code] = item
    }
    persistenceMap.value = map
  } catch (e) {
    // 显示到界面：超时/网络失败时浏览器统一报 CORS，真实原因需要看 detail
    persistenceError.value = (e?.response?.status ? `HTTP ${e.response.status} ` : '') +
      (e?.response?.data?.detail || e?.message || '未知错误（可能是接口超时）')
    persistenceMap.value = {}
    console.error('加载排行可信度失败', e)
  }
}

// ── 加载持仓撤退提醒 ──
async function loadExitAlerts() {
  if (!positions.value.length) {
    exitAlerts.value = []
    return
  }
  try {
    const posList = positions.value.map(p => ({
      code: p.code,
      name: p.name,
      entry_price: p.cost,
      stop_loss: p.stop_loss || 0,
      target_price: p.target_price || 0,
    }))
    const { data } = await checkExitAlerts(posList)
    exitAlerts.value = data.data || []
  } catch (e) {
    console.error('加载撤退提醒失败', e)
  }
}

// ── 可信度等级样式 ──
function rankTrustClass(grade) {
  return {
    'A+': 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30',
    'A': 'bg-emerald-500/15 text-emerald-400',
    'B': 'bg-amber-500/15 text-amber-400',
    'C': 'bg-white/5 text-muted',
    'D': 'bg-red-500/15 text-red-400',
  }[grade] || 'text-muted'
}

// ── K线数据库缓存 ──
async function loadKlineCacheStatus() {
  try {
    const res = await getKlineCacheStatus()
    klineCacheStatus.value = res.data
  } catch (e) {
    console.error('加载K线缓存状态失败', e)
  }
}

async function handleRefreshKlineCache() {
  if (klineCacheRefreshing.value) return
  klineCacheRefreshing.value = true
  try {
    // ★ K线/评分数据刷新是重活，转发 GitHub Actions（本地跑会打爆 512MB 实例）
    //   backfill=回测价格回填，score_snapshot=评分 Top50 快照
    const r = await triggerDailyBatch('backfill,score_snapshot')
    klineCacheMsg.value = r.data?.message
      || '已提交「数据回填 + 评分快照」到 GitHub Actions，约 5-10 分钟后刷新查看'
    setTimeout(() => { klineCacheRefreshing.value = false }, 1000)
  } catch (e) {
    console.error('提交刷新任务失败', e)
    klineCacheMsg.value = '提交失败：' + (e.response?.data?.detail || e.message)
    klineCacheRefreshing.value = false
  }
}

// 切换前端/后端模式，并持久化
function toggleFrontendMode() {
  useFrontendMode.value = !useFrontendMode.value
  saveFrontendModePreference(useFrontendMode.value)
  // 切换后立即重新加载
  loadData()
}

// 下载前端 K 线数据
async function handleDownloadKlineData() {
  if (frontendUpdating.value) return
  const result = await downloadKlineData()
  if (result.updated) {
    console.log('数据下载完成:', result.message)
    // 不再自动切换模式：下载/更新数据只是让“本地计算”变得可用，
    // 是否使用由用户手动切换，避免前后端榜单不一致被误认为 bug
    if (useFrontendMode.value) {
      await loadFrontendRanking()
    } else {
      await loadData()
    }
  } else {
    // ★ 2026-09-23：原先这里写 `data 下载失败:`，但 `updated: false` 包含**正常情况**
    //   （如"线上包与本地同日期 ⇒ 无新数据"，那是刻意的防重复导入），一律叫"失败"会让人
    //   以为出错了（用户就是被这句误导来问的）。改为中性措辞。
    console.warn('数据未更新:', result.message)
  }
}

// ── 快照 / 胜率回查 ──
const SNAP_KEY = 'score_snapshots'
const snapshots = ref({})          // { 'YYYY-MM-DD': { ts, stocks: [...] } }
let snapshotsSource = 'local'      // 'server' | 'local'：快照来源（后端统一后默认 server）
const snapshotList = computed(() =>
  Object.entries(snapshots.value)
    .sort(([a], [b]) => b.localeCompare(a))
    .map(([date, d]) => ({ date, ...d }))
)
const expandedSnapshots = ref(new Set())
const verifying = ref(false)
const lastAutoSaveDate = ref('')
const lastMsg = ref('')            // 快照操作结果提示（如非交易日拒绝保存）
let autoSaveTimer = null

// ── 评分变动提醒 ──
const scoreAlerts = ref({ upgrades: [], downgrades: [] })

// ── 历史回测 ──
const btConfig = reactive({ topN: 10, days: 30 })
const btResult = ref(null)
const btLoading = ref(false)

// ── 权重优化 ──
const optResult = ref(null)
const optLoading = ref(false)

async function runWeightAnalysis() {
  optLoading.value = true
  optResult.value = null
  try {
    // 统一后：不传快照，后端自动从每日快照库（含维度分+价格）读取已验证记录，
    // 收益由后端按现价计算，不再依赖前端手动验证
    const { data } = await getWeightAdvice()
    if (data.error) {
      optResult.value = { error: data.error }
    } else {
      optResult.value = data
    }
  } catch (e) {
    optResult.value = { error: '分析请求失败' }
  } finally {
    optLoading.value = false
  }
}

// ── 板块分析 ──
const sectorData = ref([])
const sectorFlowData = ref([])
const sectorLoading = ref(false)

// ── 异动监控 ──
const anomalyData = ref([])
const anomalyTotal = ref(0)
const anomalyLoading = ref(false)
const anomalyFilter = ref('all') // all / watched / high

async function loadAnomalies() {
  anomalyLoading.value = true
  try {
    // 把持仓代码传过去，优先显示持仓异动
    const watchedCodes = portfolioCodes.value ? [...portfolioCodes.value].join(',') : ''
    const { data } = await getAnomalies(watchedCodes)
    anomalyData.value = data.data || []
    anomalyTotal.value = data.total || 0
  } catch (e) {
    console.error(e)
  } finally {
    anomalyLoading.value = false
  }
}

const filteredAnomalies = computed(() => {
  if (anomalyFilter.value === 'watched') return anomalyData.value.filter(a => a.is_watched)
  if (anomalyFilter.value === 'high') return anomalyData.value.filter(a => a.severity >= 2)
  return anomalyData.value
})

async function loadSectorData() {
  sectorLoading.value = true
  try {
    const [indRes, flowRes] = await Promise.allSettled([
      getSectorIndustry({ limit: 50 }),
      getIndustryFlow({ limit: 30 }),
    ])
    sectorData.value = indRes.status === 'fulfilled' ? (indRes.value.data?.data || []) : []
    sectorFlowData.value = flowRes.status === 'fulfilled' ? (flowRes.value.data?.data || []) : []
  } catch (e) {
    console.error(e)
  } finally {
    sectorLoading.value = false
  }
}

const verifySummary = computed(() => {
  const verified = snapshotList.value.filter(s => s.verified)
  if (!verified.length) return { total: 0, winRate: 0, avgReturn: 0, lastDate: '' }
  let totalStocks = 0, wins = 0, totalReturn = 0
  for (const snap of verified) {
    for (const s of snap.stocks) {
      if (s.returnPct != null) {
        totalStocks++
        if (s.returnPct > 0) wins++
        totalReturn += s.returnPct
      }
    }
  }
  return {
    total: verified.length,
    winRate: totalStocks ? Math.round(wins / totalStocks * 100) : 0,
    avgReturn: totalStocks ? (totalReturn / totalStocks).toFixed(2) : 0,
    lastDate: verified[0]?.date || '',
  }
})

// ── 快照管理 ──
function toggleSnap(date) {
  const s = new Set(expandedSnapshots.value)
  s.has(date) ? s.delete(date) : s.add(date)
  expandedSnapshots.value = s
}

async function loadSnapshots() {
  // 统一后：优先后端快照库（每日自动落库，含维度分+价格+收益，跨设备不丢数据）；
  // 后端不可用（离线/开发）才回退本地 localStorage 缓存
  try {
    const { data } = await getSnapshots(30)
    const list = data.data || []
    if (list.length) {
      const obj = {}
      for (const snap of list) obj[snap.date] = snap
      snapshots.value = obj
      snapshotsSource = 'server'
      return
    }
  } catch { /* 后端不可用，走本地 */ }
  try {
    const raw = localStorage.getItem(SNAP_KEY)
    if (raw) snapshots.value = JSON.parse(raw)
  } catch { snapshots.value = {} }
  snapshotsSource = 'local'
}

function saveSnapshots() {
  localStorage.setItem(SNAP_KEY, JSON.stringify(snapshots.value))
}

async function captureSnapshot() {
  // 统一后：后端立即记录当日 Top 50 快照（含维度分+价格，同日幂等覆盖），
  // 与调度器每日自动任务同源；后端不可用（离线/开发）才回退本地 localStorage。
  try {
    const { data } = await captureScoreSnapshot()
    if (data && data.recorded > 0) {
      lastAutoSaveDate.value = data.date || new Date().toISOString().slice(0, 10)
      await loadSnapshots()   // 重新从后端拉取最新快照列表
      return
    }
    if (data && data.error) {
      // 后端明确拒绝（如非交易日休市）：提示且不落本地兜底，避免周末写入脏快照
      console.warn('[snapshot]', data.error)
      lastMsg.value = data.error
      return
    }
  } catch { /* 后端不可用，走本地兜底 */ }

  // ── 本地兜底（离线模式）：始终拉取最新 Top 50 ──
  let freshData
  try {
    const res = await getScoreTop({ limit: 50 })
    freshData = res.data.data || []
  } catch { return }
  if (!freshData.length) return

  const codes = freshData.map(i => i.code)
  let priceMap = {}
  try {
    const { data } = await getBatchPrices(codes)
    priceMap = Object.fromEntries(data.map(s => [s.code, s.price]))
  } catch { /* 价格获取失败，后续可回查 */ }

  // 价格覆盖率检查：低于 80% 则不保存（数据不完整）
  const withPrice = freshData.filter(i => priceMap[i.code] > 0).length
  if (withPrice < freshData.length * 0.8) return

  const today = new Date().toISOString().slice(0, 10)
  snapshots.value[today] = {
    ts: Date.now(),
    stocks: freshData.map(i => ({
      code: i.code, name: i.name, score: i.total_score,
      signal: i.signal, price: priceMap[i.code] || 0,
      // 维度分（用于权重优化分析）
      dimensions: i.dimensions || {},
    })),
  }
  saveSnapshots()
  lastAutoSaveDate.value = today
}

function detectScoreChanges() {
  // 与最近一次快照对比，检测信号升降级
  const dates = Object.keys(snapshots.value).sort().reverse()
  if (!dates.length || !tableData.value.length) return
  const prev = snapshots.value[dates[0]]
  const prevMap = Object.fromEntries(prev.stocks.map(s => [s.code, s]))
  const upgrades = [], downgrades = []
  const signalRank = { '强烈买入': 2, '买入': 1, '观望': 0, '卖出': -1, '强烈卖出': -2 }
  for (const cur of tableData.value) {
    const p = prevMap[cur.code]
    if (!p) continue
    const oldR = signalRank[p.signal] ?? 0
    const newR = signalRank[cur.signal] ?? 0
    if (newR > oldR) upgrades.push({ ...cur, prevSignal: p.signal, prevScore: p.score })
    else if (newR < oldR) downgrades.push({ ...cur, prevSignal: p.signal, prevScore: p.score })
  }
  scoreAlerts.value = { upgrades, downgrades }
}

async function verifyAll() {
  if (!snapshotList.value.length) return
  verifying.value = true
  try {
    // 统一后：后端快照已按现价自动计算收益（保存满 1 天），重新拉取即可
    await loadSnapshots()
    // 本地兜底模式（后端不可用，快照来自 localStorage）才需要本地计算收益
    if (snapshotsSource === 'local') {
      const allCodes = new Set()
      for (const snap of snapshotList.value) {
        for (const s of snap.stocks) allCodes.add(s.code)
      }
      const { data } = await getBatchPrices([...allCodes])
      const priceMap = Object.fromEntries(data.map(s => [s.code, s]))
      for (const [date, snap] of Object.entries(snapshots.value)) {
        let wins = 0, totalRet = 0, cnt = 0
        for (const s of snap.stocks) {
          const cur = priceMap[s.code]
          if (cur && s.price > 0) {
            s.currentPrice = cur.price
            s.returnPct = +((cur.price - s.price) / s.price * 100).toFixed(2)
            cnt++
            totalRet += s.returnPct
            if (s.returnPct > 0) wins++
          }
        }
        snap.verified = cnt > 0
        snap.verifiedAt = Date.now()
        snap.winRate = cnt ? Math.round(wins / cnt * 100) : 0
        snap.avgReturn = cnt ? +(totalRet / cnt).toFixed(2) : 0
      }
      saveSnapshots()   // 持久化验证结果，刷新页面后仍可看到
    }
  } catch (e) { console.error(e) }
  verifying.value = false
}

function autoSaveCheck() {
  const now = new Date()
  if (now.getDay() === 0 || now.getDay() === 6) return
  const h = now.getHours(), m = now.getMinutes()
  if (h < 9 || h > 15) return
  const today = now.toISOString().slice(0, 10)
  if (lastAutoSaveDate.value === today) return
  // 15:10 后自动保存（给数据源留 10 分钟稳定时间）
  // captureSnapshot 会自己拉取最新 Top 50，不依赖 tableData
  if (h === 15 && m >= 10 || h > 15) {
    captureSnapshot()
  }
}

async function runBacktest() {
  btLoading.value = true
  btResult.value = null
  try {
    let data = null
    // 本地 K 线库可用时优先本地计算：零后端请求、不触发 WAF、不受服务重启影响
    if (frontendStockCount.value >= 100) {
      try {
        const local = await runLocalBacktest({
          topN: btConfig.topN,
          days: btConfig.days,
        })
        if (local && !local.error) {
          data = local
        } else if (local && local.error) {
          console.warn('[本地回测不可用]', local.error)
        }
      } catch (e) {
        console.warn('[本地回测失败，回退后端]', e)
      }
    }
    // 本地不可用/失败 → 回退后端接口
    if (!data) {
      const { data: remote } = await getBacktest({
        top_n: btConfig.topN,
        days: btConfig.days,
      })
      data = remote
    }
    if (data && data.error) {
      console.error(data.error)
    } else {
      btResult.value = data
    }
  } catch (e) { console.error(e) }
  btLoading.value = false
}

async function loadData() {
  // 如果使用前端模式，调用前端计算
  if (useFrontendMode.value && frontendDbReady.value) {
    await loadFrontendRanking()
    return
  }

  try {
    let res
    if (activeTab.value === 'top') {
      res = await getScoreTop({ limit: 50 })
    } else if (activeTab.value === 'bottom') {
      res = await getScoreBottom({ limit: 50 })
    } else {
      res = await getScoreBySignal({ signal: signalType.value, limit: 50 })
    }
    const d = res.data
    tableData.value = d.data || []
    cacheStatus.value = d.cache_status || 'unknown'
    rankMode.value = d.rank_mode || 'total_score'
    stats.total = d.total || 0
    // 简单统计
    stats.buyCount = tableData.value.filter(i => i.signal.includes('买入')).length
    stats.watchCount = tableData.value.filter(i => i.signal === '观望').length
    stats.sellCount = tableData.value.filter(i => i.signal.includes('卖出')).length
    // Top 50 加载完成后检测与上次快照的信号变动
    if (activeTab.value === 'top') {
      detectScoreChanges()
      loadPersistence()  // 加载连续上榜天数
      loadExitAlerts()   // 加载持仓撤退提醒
      // 前端模式下不加载后端K线缓存状态（无关）
      if (!useFrontendMode.value) {
        loadKlineCacheStatus()
      }
    }
  } catch (e) {
    console.error('后端评分失败:', e.message)
    // 不再静默切换本地模式：本地计算仅由用户手动开启，
    // 避免前端 K 线包不完整/算法口径差异导致前后端榜单不一致
    cacheStatus.value = 'error'
  }
}

// 前端计算排行榜
async function loadFrontendRanking() {
  cacheStatus.value = 'computing'
  rankMode.value = 'total_score'   // 本地计算无组合分排序口径
  
  const mode = activeTab.value === 'bottom' ? 'bottom' :
               (activeTab.value === 'top' || activeTab.value === 'shadow') ? 'top' : 'signal'
  
  const results = await computeRanking({
    mode,
    limit: 50,
    signal: signalType.value,
  })
  
  if (results && results.length > 0) {
    tableData.value = results
    cacheStatus.value = 'ready'
    // 影子榜（本地）：与主榜同一次精算同源、盘中实时、零额外网络/Supabase 成本
    if (shadowBoards.value && shadowBoards.value.base && shadowBoards.value.base.length) {
      shadowData.value = { ...shadowBoards.value }
    }
    // 与后端模式对齐：统计全量股票池数量，而非返回列表长度（列表固定截取 Top 50）
    stats.total = frontendPoolCount.value || results.length
    stats.buyCount = results.filter(i => i.signal.includes('买入')).length
    stats.watchCount = results.filter(i => i.signal === '观望').length
    stats.sellCount = results.filter(i => i.signal.includes('卖出')).length
    
    if (activeTab.value === 'top') {
      detectScoreChanges()
      // 与后端模式对齐：本地计算同样加载连续上榜/可信度 + 持仓撤退提醒
      loadPersistence()
      loadExitAlerts()
    }
  } else {
    cacheStatus.value = 'error'
  }
}

// 影子榜数据源判定：本地模式 → 与主榜同源的本地结果（算主榜时顺带产出）；
// 否则 → 后端接口 /score/batch/shadow-rank（读 ranking_live，盘中为昨日快照）
function shadowLocal() {
  return useFrontendMode.value && frontendDbReady.value
}

async function loadShadowRank() {
  shadowLoading.value = true
  shadowError.value = ''
  try {
    const { data } = await getShadowRank(50)
    shadowData.value = data
    if (!data.date) shadowError.value = data.note || '暂无旁路数据'
  } catch (e) {
    shadowError.value = '加载失败：' + (e?.response?.data?.detail || e?.message || e)
  } finally {
    shadowLoading.value = false
  }
}

// ★ 观察池加载（2026-09-22）：低频事件做「候池」——多数交易日三绿为 0，
//   日常价值在"还差一步"的池子；数据由后端 trade_gate.summarize 唯一产出。
async function loadGateWatch() {
  gateWatchLoading.value = true
  try {
    // ⚠️ 2026-09-22 修复：拦截器是 `response => response`（返回**完整 axios response**），
    //   此处原先写 `const d = await getGateWatch(80)` 后取 `d.items` ⇒ 恒 undefined
    //   （真实数据在 `d.data.items`）⇒ 静默走空分支 ⇒ **观察池永远显示"无候选"**。
    //   教训：`pnpm build` 通过 ≠ 功能可用（build 不查运行时契约），必须真跑页面验收。
    //   全项目约定：`const { data } = await api.xxx()` —— 本处已对齐。
    const { data } = await getGateWatch(80)
    gateWatch.value = (data && data.items) ? data : { regime: '', total: 0, ready3: 0, items: [] }
  } catch (e) {
    gateWatch.value = { regime: '', total: 0, ready3: 0, items: [] }
  } finally {
    gateWatchLoading.value = false
  }
}

// ★ 持仓雷达加载（2026-09-23）—— 以**持仓**为主轴，回答「我手里那几只怎么样」。
//   ⚠️ 与观察池同款约定：拦截器返回**完整 axios response** ⇒ 必须 `const { data } = await`。
//   ⚠️ 后端冷启动首次约半分钟 ⇒ 可能返回 `warming: true` 占位（服务端有预热 loop，
//      正常秒开）；此处显示「正在准备」，**不要当成错误**。
async function loadPortfolioRadar() {
  portfolioRadarLoading.value = true
  portfolioRadarError.value = ''
  try {
    const { data } = await getPortfolioRadar()
    if (data && data.warming) {
      portfolioRadarWarming.value = true
      portfolioRadarError.value = data.note || '正在准备持仓数据…'
    } else {
      portfolioRadarWarming.value = false
      portfolioRadar.value = data || { items: [], summary: {} }
    }
  } catch (e) {
    portfolioRadarError.value = '加载失败：' + (e?.response?.data?.detail || e?.message || e)
  } finally {
    portfolioRadarLoading.value = false
  }
}

// ★ 今日雷达加载（2026-09-23）—— 回答「系统今天说了什么」。
//   记录点在后端 `flash.wechat.push_markdown_batched`（**全部业务推送的单点入口**）⇒
//   这里能看到**所有来源**的提示（盘中警示 / 矛盾扫描 / 午间雷达 / 日报周报 / 模拟盘 /
//   教练 / 数据源健康 …），不必逐个模块去翻，也不会漏（原痛点是只能翻企微聊天记录）。
async function loadPushLog(date = null) {
  pushLogLoading.value = true
  pushLogError.value = ''
  try {
    const { data } = await getPushLog(date, 80)
    pushLog.value = data || { stats: {}, items: [], dates: [] }
    loadRadarAnalysis(false)     // 读缓存优先（无缓存才会真调 LLM，一天至多一次）
  } catch (e) {
    pushLogError.value = '加载失败：' + (e?.response?.data?.detail || e?.message || e)
  } finally {
    pushLogLoading.value = false
  }
}

// ── 今日雷达：手风琴展开 + 系统自洽性审查（2026-09-23，用户反馈）──────────────
// ① 原来 `v-for` 全铺开 + 前端 `.slice(0,400)` 硬截断 ⇒ 用户报「全部铺开 + 文字内容不全」
//    ⇒ 改：标题行常显、正文点击才展开、**展开时展示完整正文**（后端落库截断同步 2000→8000）。
// ② 新增 LLM「自洽性审查」：系统今天的多条提示是否互相矛盾/前后反复。
const pushExpanded = ref(new Set())
function pushItemExpanded(i) { return pushExpanded.value.has(i) }
function togglePushItem(i) {
  const s = new Set(pushExpanded.value)
  if (s.has(i)) s.delete(i)
  else s.add(i)
  pushExpanded.value = s        // 替换新 Set ⇒ 触发响应式
}
function previewOf(c) {
  const s = String(c || '').replace(/\s+/g, ' ').trim()
  if (!s) return '（无正文）'
  return s.length > 140 ? s.slice(0, 140) + '…' : s
}

// ★ 2026-09-23：把提示正文里的股票代码（「（600961）」/「(002709)」）切成可点片段。
//   动机（用户提的整合点）：时间线文本里明明有股票，却是死的 ⇒ 看提示时无法一键跳到该股。
//   保守匹配：**只认「括号 + 恰好 6 位数字」**（半角 `()` 与**全角 `（）`都要认** —— 实测
//   复盘正文用的就是全角「株冶集团（600961）」，只写半角会直接失效）；不含日期/金额/
//   百分比（如「（+0.79%）」「2026-09-23」都不匹配）。链接文字只取括号段，命名不会被
//   前面的修饰词（"今日/该股"）吞进去。`goDetail` 打开项目详情页（比雪球多出评分/主力/闸门）。
const STOCK_REF_RE = /[（(](\d{6})[）)]/g
function contentSegs(c) {
  const s = String(c || '')
  if (!s) return []
  const out = []
  let last = 0
  STOCK_REF_RE.lastIndex = 0
  let m
  while ((m = STOCK_REF_RE.exec(s)) !== null) {
    if (m.index > last) out.push({ v: s.slice(last, m.index), code: '' })
    out.push({ v: m[0], code: m[1] })
    last = m.index + m[0].length
  }
  if (last < s.length) out.push({ v: s.slice(last), code: '' })
  return out
}
function dotCls(c) {
  return c === 'risk' ? 'bg-red-400'
    : (c === 'alert' || c === 'coach') ? 'bg-amber-400'
      : c === 'brief' ? 'bg-sky-400' : 'bg-gray-500'
}

// ★ 2026-10-11（L3）：加 `conclusion` / `reasons` —— 后端已把结论与依据**分开下发**，
//   前端只按角色渲染（旧数据/未升级后端 ⇒ '' / [] ⇒ 自动退回文本通道）。
const radarAnalysis = ref({ loading: false, markdown: '', conclusion: '', reasons: [],
                            error: '', cached: false, items_used: 0 })
async function loadRadarAnalysis(refresh = false) {
  if (radarAnalysis.value.loading) return
  radarAnalysis.value = { ...radarAnalysis.value, loading: true, error: '' }
  try {
    const { data } = await getRadarAnalysis(null, refresh)
    radarAnalysis.value = {
      loading: false, markdown: data?.markdown || '', error: data?.error || '',
      conclusion: data?.conclusion || '', reasons: data?.reasons || [],
      cached: !!data?.cached, items_used: data?.items_used || 0,
    }
  } catch (e) {
    radarAnalysis.value = {
      loading: false, markdown: '', conclusion: '', reasons: [], cached: false, items_used: 0,
      error: '分析失败：' + (e?.response?.data?.detail || e?.message || e),
    }
  }
}

// ── 观察池：实时涨跌幅（2026-09-22 用户需求）────────────────────────────────
// ★ 为什么单独拉价、不让 gate-watch 顺带返回：
//   ① 闸门就绪度 / 主力阶段是**日频**数据（mainforce_state 日更）⇒ 盘中重算没有意义；
//   ② gate-watch 是**全池重算**（2196 只、>30s，易撞前端超时）⇒ 绝不能拿它做 60s 轮询；
//   ③ batch-prices 一次轻请求就够（复用项目既有接口，返回 {code,name,price,change_pct}）。
//   ⇒ 60s 自动刷新时观察池**只刷价格**（见 startAutoRefresh），闸门数据不重算。
const watchPriceMap = ref({})

/** 观察池涨跌幅文案（无数据/未拉到时给「—」；数值缺失**不崩** —— 行情偶发返回 null）。 */
function wpText(code) {
  const p = watchPriceMap.value[code]
  if (!p || p.change_pct == null) return '—'
  const v = Number(p.change_pct)
  return (Number.isFinite(v) ? (v > 0 ? '+' : '') + v.toFixed(2) : '—') + '%'
}

/** 观察池涨跌幅配色：A 股习惯红涨绿跌（与榜单 Top50 同口径）。 */
function wpColor(code) {
  const p = watchPriceMap.value[code]
  const v = p && p.change_pct != null ? Number(p.change_pct) : null
  if (v == null || !Number.isFinite(v) || v === 0) return 'text-muted'
  return v > 0 ? 'text-red-400' : 'text-emerald-400'
}

async function loadWatchPrices() {
  const codes = (gateWatch.value.items || []).map(g => g.code).filter(Boolean)
  if (!codes.length) return
  try {
    const { data } = await getBatchPrices(codes)
    const m = {}
    for (const s of data || []) {
      if (s && s.code) m[s.code] = { price: s.price, change_pct: s.change_pct }
    }
    if (Object.keys(m).length) watchPriceMap.value = m
  } catch (e) {
    // 拉价失败：保留上一次的值（不清空 ⇒ 页面不闪 '-'）；交易时段外多为休市/网络抖动
    console.warn('[watch] 实时价刷新失败', e?.message || e)
  }
}

function switchTab(tab) {
  // ★ 2026-12-06（H6）：重复 tab 直接跳到独立页（同标签，与原 tab 切换体验一致）
  const ext = EXTERNAL_TABS[tab]
  if (ext) { router.push(ext.path); return }
  activeTab.value = tab
  // ★ 持仓雷达（2026-09-23）：每次切进来都重拉（后端有缓存 + 预热 ⇒ 秒开）
  if (tab === 'positions') loadPortfolioRadar()
  if (tab === 'pattern') { loadPatternScan(); loadPatternWatch(); loadPatternConfig() }
  // ★ 今日雷达（2026-09-23）：系统提示时间线（切进来即拉当天）
  else if (tab === 'radar') loadPushLog()
  // 观察池：先取闸门清单（拿到 code 列表）→ 再拉一次实时涨跌幅
  else if (tab === 'watch') loadGateWatch().then(loadWatchPrices)
  else if (tab === 'sector') loadSectorData()
  else if (tab === 'linkage') loadLinkage()
  else if (tab === 'defensive') { loadDefShadow(); loadDefGroup() }
  else if (tab === 'shadow') {
    // 本地模式：走 loadData（算主榜时顺带产出同源影子榜）；否则走后端接口
    if (shadowLocal()) loadData()
    else loadShadowRank()
  }
  else if (tab === 'optimize') runWeightAnalysis()
  else if (tab === 'anomaly') loadAnomalies()
  else if (tab !== 'verify' && tab !== 'backtest') loadData()
  // ★ 2026-09-23：top 榜的「候选 → 可行动」漏斗需要观察池数字（ready≥2 / 三绿）⇒
  //   顺带取一次（后端读日批快照 + 5 分钟缓存）。fire-and-forget：不阻塞榜单渲染，
  //   失败也不影响（漏斗那一格显示「—」）。
  if (tab === 'top') { loadGateWatch(); loadTbuildShadow() }
}

// ── 板块归属（2026-09-23，用户要求：三 tab 都显示，**细分 + 悬停给归属链**）──────
// ★ 数据源：后端 `/score/batch/industry-map`（`stock_industry`：东财**细分**主行业 +
//   层级链）。为什么按需拉、而不塞进三个榜单接口的返回：
//     · 三处返回结构各异，且观察池主路径读的是**日批快照** ⇒ 散点插入要改快照结构；
//     · 行业是**慢变数据** ⇒ 前端页面级缓存一份即可，缺哪个补哪个（一次 ≈1KB）。
//   ⇒ 三 tab 共用同一映射；**本地评分模式**（pack 里无行业字段）同样能被补齐。
const industryMap = ref({})

function _codesMissingIndustry() {
  const need = new Set()
  const scan = (arr) => {
    for (const x of arr || []) {
      if (x && x.code && !x.industry && !industryMap.value[x.code]) need.add(x.code)
    }
  }
  scan(tableData.value)
  scan(gateWatch.value.items)
  scan(shadowData.value.base)
  scan(shadowData.value.zero)
  scan(shadowData.value.grad)
  return [...need]
}

async function ensureIndustry() {
  const codes = _codesMissingIndustry()
  if (!codes.length) return
  try {
    const { data } = await getBatchIndustry(codes)
    if (data && typeof data === 'object') {
      industryMap.value = { ...industryMap.value, ...data }
    }
  } catch (e) {
    // 板块是非关键信息：失败静默（该列显示 —），不影响排序/评分/闸门
    console.warn('[industry] 板块信息拉取失败', e?.message || e)
  }
}

/** 展示用：优先条目自带字段，其次映射缓存（都没有 ⇒ —）。 */
function industryOf(o) {
  if (!o) return '—'
  return o.industry || (industryMap.value[o.code] || {}).industry || '—'
}

/** 悬停提示：归属层级链（细分 ⊂ 上级 ⊂ …）。无链时回退行业名。 */
function chainTip(o) {
  if (!o) return ''
  const raw = o.industry_chain || (industryMap.value[o.code] || {}).chain || []
  const arr = (Array.isArray(raw) ? raw : [raw]).filter(Boolean)
  if (arr.length) return `板块归属：${arr.join(' ⊂ ')}`
  const name = industryOf(o)
  return name === '—' ? '' : `板块：${name}`
}

// 三 tab 数据一变化就补齐（切 tab / 刷新 / 本地评分完成都会触发）；缺失才请求 ⇒ 幂等
watch([tableData, () => gateWatch.value.items, shadowData], () => { ensureIndustry() })

function goDetail(code) {
  const { href } = router.resolve(`/stock/${code}`)
  window.open(href, '_blank')
}

// 市场温度等级配色：冷→蓝，中性→琥珀，热→红
function levelColor(level) {
  return { '过热': 'text-red-400', '偏热': 'text-orange-400', '中性': 'text-amber-400',
           '偏冷': 'text-cyan-400', '过冷': 'text-blue-400' }[level] || 'text-muted'
}

// 验证时间格式化：显示“刚刚”或具体日期
function fmtVerifyTime(ts) {
  if (!ts) return ''
  const d = new Date(ts)
  const today = new Date()
  if (d.toDateString() === today.toDateString()) {
    return `今天 ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  }
  return `${d.getMonth() + 1}/${d.getDate()}`
}

async function loadTemp() {
  try {
    const { data } = await getMarketTemperature()
    temp.value = data
  } catch (e) { console.error(e) }
}

// ── 到价提醒：检查 Top 50 中是否有股票回调到买入区间 ──
const alertedCodes = ref(new Set())  // 已通知过的代码（避免重复通知）

async function checkPriceAlerts() {
  if (!tableData.value.length || activeTab.value !== 'top') return
  // 只检查有买入区间且未通知过的
  const needCheck = tableData.value.filter(
    i => i.buy_point?.buy_range && !alertedCodes.value.has(i.code) && !portfolioCodes.value.has(i.code)
  )
  if (!needCheck.length) return

  const codes = needCheck.map(i => i.code)
  let priceMap = {}
  try {
    const { data } = await getBatchPrices(codes)
    priceMap = Object.fromEntries(data.map(s => [s.code, s.price]))
  } catch { return }

  for (const item of needCheck) {
    const price = priceMap[item.code]
    if (!price || price <= 0) continue
    const [low, high] = item.buy_point.buy_range
    // 当前价跌入买入区间 → 通知
    if (price <= high && price >= low * 0.98) {
      alertedCodes.value.add(item.code)
      // 浏览器桌面通知
      if (Notification.permission === 'granted') {
        new Notification(`${item.name}(${item.code}) 进入买入区间`, {
          body: `现价 ${price} | 建议区间 ${low}-${high} | 评分 ${item.total_score}`,
        })
      }
    }
  }
}

// ── 自动刷新定时器 ──
function startAutoRefresh() {
  stopAutoRefresh()
  autoCountdown.value = 60
  refreshTimer = setInterval(() => {
    isTradingNow.value = isTradingTime()
    if (!isTradingNow.value) {
      autoCountdown.value = 0
      return
    }
    autoCountdown.value--
    if (autoCountdown.value <= 0) {
      // ★ 观察池（2026-09-22）：只刷**实时涨跌幅** —— 闸门/主力阶段是日频，
      //   且 gate-watch 全池重算太慢（>30s）不能做轮询 ⇒ 只发一次轻量的 batch-prices。
      //   （修正：此前观察池落到下面的 `else loadData()`，刷的是 Top50 榜单，观察池纹丝不动。）
      if (activeTab.value === 'watch') loadWatchPrices()
      // ★ 2026-09-23：我的持仓 tab —— **同一个坑的复发**（我加 tab 时漏了这里，
      //   结果它落到最下面的 `else loadData()`，盘中刷的是 Top50 榜单，持仓表纹丝不动）。
      //   现价/涨跌/盈亏/距高会随内存行情刷新而变化（后端读 `tencent._cache`，行情本身
      //   每 2-3 分钟刷新 ⇒ 持仓价最坏滞后约 2-3 分钟）；主力阶段/闸门/评分是**日频**，不变。
      else if (activeTab.value === 'positions') loadPortfolioRadar()
      // 今日雷达 tab：推送记录是追加式的，盘中重拉一次即可看到新推的提示（很轻）
      else if (activeTab.value === 'radar') loadPushLog()
      // 影子榜 tab 也盘中刷新：本地模式走 loadData（同源），否则走后端接口
      else if (activeTab.value === 'shadow' && !shadowLocal()) loadShadowRank()
      else loadData()
      checkPriceAlerts()
      autoCountdown.value = 60
    }
  }, 1000)
}

function stopAutoRefresh() {
  if (refreshTimer) { clearInterval(refreshTimer); refreshTimer = null }
}

onMounted(() => {
  // ★ 2026-09-28（用户："观察池详情跳转后要选中观察池的 tab"）：支持 `?tab=watch` 直达。
  //   ① **先定 tab**，并**跳过默认的 Top50 加载** —— 本地模式下 `loadData()` 是一次
  //      全市场精算（很贵），落到观察池 tab 时白算一遍纯属浪费；
  //   ② `top` 不按直达处理（默认 tab 本就走原有加载路径）。
  const _qtab = String((route.query && route.query.tab) || '')
  // ★ 2026-12-06（H6）：旧深链兼容 —— `?tab=positions/verify/...` 重定向到独立页，
  //   用户收藏的老链接不会失效（不能让 7 个 tab 变成死链）。
  if (EXTERNAL_TABS[_qtab]) {
    router.replace(EXTERNAL_TABS[_qtab].path)
    return
  }
  const _direct = (_qtab && _qtab !== 'top' && tabs.some(t => t.key === _qtab)) ? _qtab : ''
  if (_direct) activeTab.value = _direct

  loadWatchCodes()
  startMarketAlerts()
  loadVer()   // 数据可信度总表（幂等，失败不影响主流程）
  // 初始化前端评分系统（后台进行，不阻塞主流程）
  initFrontendScoring().then(result => {
    frontendInitialized.value = true
    if (result.needsDownload) {
      console.log('前端评分系统需要下载数据')
    } else {
      console.log('前端评分系统就绪，股票数:', frontendStockCount.value)
      // 如果用户之前选择了前端模式且数据已就绪，自动使用本地计算
      if (!_direct && useFrontendMode.value && frontendDbReady.value && frontendStockCount.value > 0) {
        console.log('恢复前端计算模式')
        loadData()
      }
    }
  }).catch(e => {
    console.warn('前端评分系统初始化失败:', e)
  })

  // 如果用户之前选了前端模式，等 init 完成后再加载（上面的 .then 会处理）
  // 否则立即走后端加载
  if (!useFrontendMode.value && !_direct) {
    loadData()
  }
  loadTemp()
  loadSnapshots()
  loadPatternCodes()          // 预取当日形态命中集合（供榜单醒目标注）
  loadPatternConfig()
  loadTbuildShadow()          // 影子选票（Top50×建仓计划，只记账）
  autoSaveTimer = setInterval(autoSaveCheck, 60000)
  startAutoRefresh()
  // ★ 直达指定 tab：**必须放最后** —— `switchTab` 会触发该 tab 的首拉（观察池要先拿
  //   code 列表再拉实时价），提前调用会被后面的初始化打断。
  if (_direct) switchTab(_direct)
})

onBeforeUnmount(() => {
  stopMarketAlerts()
  if (autoSaveTimer) clearInterval(autoSaveTimer)
  stopAutoRefresh()
})
</script>