<template>
  <div class="fade-in flex flex-col gap-3 min-h-screen bg-bg pb-6">
    <header class="sticky top-0 z-20 bg-card/95 backdrop-blur border border-border rounded-lg px-4 py-3">
      <div class="flex items-center justify-between gap-3 flex-wrap">
        <div class="flex items-center gap-3 flex-wrap">
          <h1 class="text-[20px] font-semibold text-gray-100 tracking-tight">候选策略实验台</h1>
          <span class="text-[11px] text-muted">P1 影子台账 × P2 纸面组合 · 只读观察，不进决策链</span>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <span v-if="lastAt" class="text-[10px] text-muted">刷新于 {{ lastAt }}</span>
          <button @click="loadAll" :disabled="loading"
            class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-gray-200 disabled:opacity-40 cursor-pointer">
            {{ loading ? '加载中…' : '刷新' }}
          </button>
        </div>
      </div>
      <div class="flex items-center gap-3 mt-2 text-[11px] text-muted flex-wrap">
        <span>前瞻起点 <b class="text-gray-300 font-mono">{{ shadow?.forward_start || '—' }}</b></span>
        <span>前瞻区间 <b class="text-gray-300 font-mono">{{ periodText }}</b></span>
        <span class="ml-auto text-amber-300/80">回测最优 ≠ 上线 · 被 P1 判据冻结后再看前瞻样本</span>
      </div>
    </header>

    <div v-if="err" class="rounded-lg border border-fall/40 bg-fall/5 px-4 py-2 text-xs text-fall">
      {{ err }}
    </div>

    <!-- ⓪ 前瞻采集健康（只读诊断，不是判据） -->
    <section v-if="hl" class="bg-card border rounded-lg overflow-hidden" :class="healthBorder">
      <div class="px-3 py-2 border-b border-border/60 flex items-center justify-between flex-wrap gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-sm font-semibold text-gray-100">⓪ 前瞻采集健康</h2>
          <span class="px-1.5 py-0.5 rounded border text-[10px] whitespace-nowrap" :class="healthStatusCls">{{ healthStatusLabel }}</span>
          <span class="text-[10px] text-muted">采样链路有没有断、哪些行卡住了 —— 只读诊断，不是判据</span>
        </div>
        <span class="text-[10px] text-muted">
          最近记录 {{ hl.last_record_day || '—' }} · 最近回填 {{ hl.last_fill_at || '—' }} · 今天 {{ hl.today }}
        </span>
      </div>
      <div class="px-3 py-2 grid grid-cols-3 md:grid-cols-6 gap-2 text-[11px]">
        <div v-for="t in healthTiles" :key="t.label" class="rounded border border-border/60 bg-white/[0.02] px-2 py-1.5">
          <div class="text-[10px] text-muted">{{ t.label }}</div>
          <div class="font-mono text-gray-100" :class="t.warn ? 'text-amber-300' : ''">{{ t.value }}</div>
          <div v-if="t.sub" class="text-[10px] text-muted/80">{{ t.sub }}</div>
        </div>
      </div>
      <div v-if="(hl.warnings || []).length" class="px-3 py-2 text-[11px] text-amber-300/90 space-y-0.5 border-t border-border/50 bg-amber-500/5">
        <div v-for="w in hl.warnings" :key="w.code">⚠ {{ w.text }}</div>
      </div>
      <div v-if="(hl.notices || []).length" class="px-3 py-2 text-[11px] text-muted space-y-0.5 border-t border-border/50">
        <div v-for="n in hl.notices" :key="n.code">· {{ n.text }}</div>
      </div>
      <div v-if="batchLines.length" class="px-3 py-2 text-[10px] text-muted/80 border-t border-border/50 space-y-0.5">
        <div v-for="b in batchLines" :key="b.key">最近日批 {{ b.key }}：{{ b.at }} ｜ {{ b.note }}</div>
      </div>
    </section>

    <!-- 顶部摘要 -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">P1 前瞻样本</div>
        <div class="text-lg font-mono font-semibold text-gray-100">{{ shadow?.sample_days || 0 }} <span class="text-xs text-muted">信号日</span></div>
        <div class="text-[10px] text-muted">影子行 {{ shadow?.n_rows || 0 }} 行</div>
      </div>
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">当前 GO 策略</div>
        <div class="text-lg font-mono font-semibold" :class="goCount > 0 ? 'text-rose-300' : 'text-muted'">{{ goCount }}</div>
        <div class="text-[10px] text-muted">{{ goCount > 0 ? '已达冻结判据，可进纸面组合' : `需 ≥${c.minSignalDays} 信号日且 ≥${c.minTrades} 笔` }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">P2 纸面账户</div>
        <div class="text-lg font-mono font-semibold text-gray-100">{{ accounts.length }} <span class="text-xs text-muted">个</span></div>
        <div class="text-[10px] text-muted">{{ accounts.length ? '每策略独立 100 万' : '未启动（无 GO 策略）' }}</div>
      </div>
      <div class="bg-card border border-border rounded-lg px-3 py-2">
        <div class="text-[11px] text-muted">纸面组合总净值</div>
        <div class="text-lg font-mono font-semibold" :class="cls(totalPnl)">{{ accounts.length ? fmtMoney(totalEquity) : '—' }}</div>
        <div class="text-[10px] text-muted">已实现 {{ accounts.length ? fmtSignedMoney(totalRealized) : '—' }}</div>
      </div>
    </div>

    <!-- ① 为什么现在没有 GO / 纸面未启动 + 冻结判据 -->
    <section class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 border-b border-border flex items-center justify-between flex-wrap gap-2">
        <h2 class="text-sm font-semibold text-amber-300/90">① 现在为什么没有结论 · 冻结判据</h2>
        <span class="text-[10px] text-muted">冻结于 2026-12-20 · 之后不许看结果改</span>
      </div>
      <div class="px-3 py-2 grid grid-cols-1 lg:grid-cols-2 gap-3">
        <div>
          <div class="text-[11px] text-gray-200 leading-relaxed">{{ whyNoGo }}</div>
          <div v-if="paperWhy" class="text-[11px] text-muted leading-relaxed mt-1">{{ paperWhy }}</div>
          <div class="text-[10px] text-muted/80 leading-relaxed mt-2">
            采集纪律：选股在信号日当天写入后不再改写（重跑只补缺、不增不删）；事实宽表当日缺行时相关策略留空待补录；
            入场/退出日无价宽限 2 个交易日再判跳过；报告只统计 is_forward=1 且日期 ≥ 前瞻起点的行。
          </div>
        </div>
        <div class="text-[11px] text-muted leading-relaxed">
          <div><b class="text-gray-300">样本门槛</b>：≥ {{ c.minSignalDays }} 信号日（只数至少有 1 笔已成交的日子）且 ≥ {{ c.minTrades }} 笔</div>
          <div><b class="text-gray-300">GO</b>：均收益 &gt; 0 且 胜率 ≥ {{ c.goWin }}% 且 盈亏比 ≥ {{ c.goPf }} 且 跑赢全买等权与随机5 且 组合最大回撤 ≤ {{ c.goDd }}% 且 前后两段均 &gt; 0</div>
          <div><b class="text-gray-300">KILL</b>：样本达标且（均收益 ≤ 0 或 盈亏比 &lt; 1）</div>
          <div><b class="text-gray-300">DOWNGRADE</b>：样本达标、未达 GO 且未触发 KILL</div>
          <div><b class="text-gray-300">INSUFFICIENT</b>：样本未达标（不出结论，不是被否决）</div>
          <div>全买等权 / 随机5 只作对照（BASELINE），不参与 GO/KILL。</div>
        </div>
      </div>
      <div v-if="progressRows.length" class="border-t border-border/60 overflow-x-auto">
        <table class="w-full text-[11px] min-w-[720px]">
          <thead class="text-muted">
            <tr>
              <th class="px-3 py-1.5 text-left font-medium">策略</th>
              <th class="px-2 py-1.5 text-right font-medium" title="有选股记录的信号日 / 门槛">信号日</th>
              <th class="px-2 py-1.5 text-right font-medium" title="至少有 1 笔已成交的信号日 / 门槛（门槛只数这个）">已成交日</th>
              <th class="px-2 py-1.5 text-right font-medium" title="已回填的成交笔数 / 门槛">已成交笔数</th>
              <th class="px-2 py-1.5 text-right font-medium">待定行</th>
              <th class="px-3 py-1.5 text-left font-medium">距门槛</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="pr in progressRows" :key="pr.key" class="border-t border-border/40">
              <td class="px-3 py-1.5 text-gray-200">{{ pr.label }} <span class="text-[10px] text-muted font-mono">{{ pr.key }}</span></td>
              <td class="px-2 py-1.5 text-right font-mono text-gray-300">{{ pr.signal_days }} / {{ c.minSignalDays }}</td>
              <td class="px-2 py-1.5 text-right font-mono text-gray-300">{{ pr.filled_days }} / {{ c.minSignalDays }}</td>
              <td class="px-2 py-1.5 text-right font-mono text-gray-300">{{ pr.n_filled }} / {{ c.minTrades }}</td>
              <td class="px-2 py-1.5 text-right font-mono text-muted">{{ pr.pending_rows }}</td>
              <td class="px-3 py-1.5 text-muted">{{ pr.gap }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- ② P1 影子台账 -->
    <section class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 border-b border-border flex items-center justify-between flex-wrap gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-sm font-semibold text-sky-300">② P1 影子台账 · 前瞻样本裁决</h2>
          <span class="text-[10px] text-muted">每日盘后记录「如果按策略买会怎样」，唯一口径 T+1/T+2 开盘 · 5 日收盘 · 扣 0.3% 成本</span>
        </div>
        <span class="text-[10px] text-muted">跳过 = 高开过滤 / 入场缺价 / 退出缺价（退出缺价的笔不计入统计）</span>
      </div>

      <div v-if="shadowEmpty" class="px-4 py-6 text-center">
        <div class="text-sm text-gray-200 mb-1">尚无前瞻样本</div>
        <div class="text-xs text-muted">{{ shadow?.note || `前瞻样本从 ${shadow?.forward_start || '—'} 起才计入` }}</div>
      </div>

      <template v-else>
        <div class="overflow-x-auto">
          <table class="w-full text-xs min-w-[1180px]">
            <thead class="bg-white/[0.02] text-muted">
              <tr>
                <th class="px-3 py-2 text-left font-medium">策略</th>
                <th class="px-2 py-2 text-right font-medium" title="有选股记录的信号日">信号日</th>
                <th class="px-2 py-2 text-right font-medium" title="至少有 1 笔已成交的信号日（门槛只数这个）">已成交日</th>
                <th class="px-2 py-2 text-right font-medium">已平笔数</th>
                <th class="px-2 py-2 text-right font-medium">胜率%</th>
                <th class="px-2 py-2 text-right font-medium">均收益%</th>
                <th class="px-2 py-2 text-right font-medium">盈亏比</th>
                <th class="px-2 py-2 text-right font-medium">最大回撤%</th>
                <th class="px-2 py-2 text-right font-medium" title="高开过滤 / 入场缺价 / 退出缺价">跳过</th>
                <th class="px-2 py-2 text-right font-medium">待定</th>
                <th class="px-2 py-2 text-left font-medium">结论</th>
                <th class="px-3 py-2 text-left font-medium">说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in strategies" :key="s.key"
                class="border-t border-border/40 hover:bg-white/[0.02]">
                <td class="px-3 py-2">
                  <div class="text-gray-200">{{ s.label || s.key }}</div>
                  <div class="text-[10px] text-muted font-mono">{{ s.key }}</div>
                </td>
                <td class="px-2 py-2 text-right font-mono text-muted">{{ s.signal_days || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ s.n_days || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ s.n || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(s.win_rate, 1) }}</td>
                <td class="px-2 py-2 text-right font-mono" :class="cls(s.avg_ret)">{{ fmtPct(s.avg_ret) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(s.profit_factor, 2) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(s.max_drawdown, 2) }}</td>
                <td class="px-2 py-2 text-right font-mono text-muted">{{ skipText(s) }}</td>
                <td class="px-2 py-2 text-right font-mono text-muted">{{ s.pending_rows || 0 }}</td>
                <td class="px-2 py-2">
                  <span class="px-1.5 py-0.5 rounded border text-[10px] whitespace-nowrap"
                    :class="verdictCls(s.verdict)">{{ verdictLabel(s.verdict) }}</span>
                </td>
                <td class="px-3 py-2 text-[11px] text-muted max-w-[360px] leading-relaxed">{{ s.verdict_reason || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
      <div v-if="shadow?.disclaimer" class="px-3 py-2 text-[10px] text-muted/80 border-t border-border/50">
        {{ shadow.disclaimer }}
      </div>
    </section>

    <!-- ③ P2 纸面组合 -->
    <section class="bg-card border border-border rounded-lg overflow-hidden">
      <div class="px-3 py-2 border-b border-border flex items-center justify-between flex-wrap gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-sm font-semibold text-emerald-300">③ P2 纸面组合 · GO 策略虚拟账户</h2>
          <span class="text-[10px] text-muted">仅 P1 裁决 GO 可建仓 · 信号读影子台账前瞻行 · 每策略独立 100 万 · T+1 开盘 / 5 日收盘 / 扣 0.3%</span>
        </div>
        <span class="text-[10px] text-muted">
          G1 同行业≤2 · G2 回撤≥5%冻结 · G3 连亏3笔次日停开 · G4 日亏≥2%次日停开 · 单策略≤5仓
        </span>
      </div>

      <div v-if="!accounts.length" class="px-4 py-6 text-center">
        <div class="text-sm text-gray-200 mb-1">纸面组合尚未启动</div>
        <div class="text-xs text-muted">{{ paper?.note || '尚无 GO 策略（P1 前瞻样本未达标）' }}</div>
        <div class="text-[10px] text-muted/80 mt-2">
          当前 GO：{{ (paper?.go || []).length ? (paper.go || []).join('、') : '无' }}；P1 有策略裁决 GO 后，次日起日批为它建独立虚拟账户。P2 只观察，不进决策链。
        </div>
      </div>

      <template v-else>
        <div class="overflow-x-auto">
          <table class="w-full text-xs min-w-[1240px]">
            <thead class="bg-white/[0.02] text-muted">
              <tr>
                <th class="px-3 py-2 text-left font-medium">策略</th>
                <th class="px-2 py-2 text-left font-medium">P1 裁决</th>
                <th class="px-2 py-2 text-right font-medium">最新净值</th>
                <th class="px-2 py-2 text-right font-medium">现金</th>
                <th class="px-2 py-2 text-right font-medium">已实现盈亏</th>
                <th class="px-2 py-2 text-right font-medium">峰值净值</th>
                <th class="px-2 py-2 text-right font-medium">回撤%</th>
                <th class="px-2 py-2 text-right font-medium">持仓</th>
                <th class="px-2 py-2 text-right font-medium">待确认</th>
                <th class="px-2 py-2 text-right font-medium">已平</th>
                <th class="px-2 py-2 text-right font-medium">胜率%</th>
                <th class="px-2 py-2 text-right font-medium">均收益%</th>
                <th class="px-3 py-2 text-left font-medium">跳过原因</th>
                <th class="px-3 py-2 text-left font-medium">状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="a in accounts" :key="a.strategy" class="border-t border-border/40 hover:bg-white/[0.02]">
                <td class="px-3 py-2 font-mono text-gray-200">{{ a.strategy }}</td>
                <td class="px-2 py-2">
                  <span class="px-1.5 py-0.5 rounded border text-[10px]" :class="verdictCls(a.verdict)">{{ verdictLabel(a.verdict) }}</span>
                </td>
                <td class="px-2 py-2 text-right font-mono text-gray-200">{{ fmtMoney(a.last_equity) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtMoney(a.cash) }}</td>
                <td class="px-2 py-2 text-right font-mono" :class="cls(a.realized_pnl)">{{ fmtSignedMoney(a.realized_pnl) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtMoney(a.peak_equity) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(a.drawdown_pct, 2) }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-200">{{ a.n_holding || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-muted">{{ a.n_pending || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ a.n_closed || 0 }}</td>
                <td class="px-2 py-2 text-right font-mono text-gray-300">{{ fmtNum(a.win_rate, 1) }}</td>
                <td class="px-2 py-2 text-right font-mono" :class="cls(a.avg_ret)">{{ fmtPct(a.avg_ret) }}</td>
                <td class="px-3 py-2 text-[10px] text-muted">{{ skipReasonText(a) }}</td>
                <td class="px-3 py-2">
                  <div class="flex items-center gap-1 flex-wrap">
                    <span v-if="a.risk_state === 'frozen'" class="px-1.5 py-0.5 rounded text-[10px] bg-rose-500/15 text-rose-300 border border-rose-500/30">回撤冻结</span>
                    <span v-else-if="a.risk_state === 'cooldown'" class="px-1.5 py-0.5 rounded text-[10px] bg-amber-500/15 text-amber-300 border border-amber-500/30">连亏冷却中（{{ a.cooldown_day }} 触发，次日停开）</span>
                    <span v-else class="px-1.5 py-0.5 rounded text-[10px] bg-white/5 text-muted border border-border">正常</span>
                    <span v-if="a.n_overdue" class="px-1.5 py-0.5 rounded text-[10px] bg-amber-500/15 text-amber-300 border border-amber-500/30">到期未平 {{ a.n_overdue }}</span>
                    <span v-if="a.n_late_exit" class="text-[10px] text-muted">累计迟到平仓 {{ a.n_late_exit }}</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 持仓明细 -->
        <div class="border-t border-border/60">
          <div class="px-3 py-2 text-xs font-semibold text-gray-200">当前持仓（按策略）</div>
          <div v-for="a in accounts" :key="'hold-' + a.strategy" class="border-t border-border/40 px-3 py-2">
            <div class="flex items-center gap-2 mb-1">
              <span class="font-mono text-xs text-gray-200">{{ a.strategy }}</span>
              <span class="text-[10px] text-muted">{{ (a.holdings || []).length }} 只持仓</span>
            </div>
            <div v-if="!(a.holdings || []).length" class="text-[11px] text-muted">无持仓</div>
            <div v-else class="overflow-x-auto">
              <table class="w-full text-[11px] min-w-[620px]">
                <thead class="text-muted">
                  <tr>
                    <th class="px-2 py-1 text-left font-medium">个股</th>
                    <th class="px-2 py-1 text-left font-medium">信号日</th>
                    <th class="px-2 py-1 text-left font-medium">入场日</th>
                    <th class="px-2 py-1 text-right font-medium">入场价</th>
                    <th class="px-2 py-1 text-right font-medium">股数</th>
                    <th class="px-2 py-1 text-right font-medium">成本</th>
                    <th class="px-2 py-1 text-right font-medium">持有天数</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="h in a.holdings" :key="h.code + h.entry_date" class="border-t border-border/30">
                    <td class="px-2 py-1"><StockName :code="h.code" :name="h.name" /></td>
                    <td class="px-2 py-1 font-mono text-muted">{{ h.signal_date || '—' }}</td>
                    <td class="px-2 py-1 font-mono text-gray-300">{{ h.entry_date || '—' }}</td>
                    <td class="px-2 py-1 text-right font-mono text-gray-300">{{ fmtNum(h.entry_price, 2) }}</td>
                    <td class="px-2 py-1 text-right font-mono text-gray-300">{{ h.shares || 0 }}</td>
                    <td class="px-2 py-1 text-right font-mono text-gray-300">{{ fmtMoney(h.cost_value) }}</td>
                    <td class="px-2 py-1 text-right font-mono text-muted">{{ h.hold_days || 5 }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </template>
    </section>

    <div class="text-[10px] text-muted/70 px-1">
      风险提示：本页为研究验证口径（影子台账 / 纸面组合），不构成买卖建议，不进评分、闸门与决策链；历史/前瞻结果均不代表未来收益。
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getCandidateLabShadow, getCandidateLabPaper } from '../api/modules/system'
import StockName from '../components/StockName.vue'

const loading = ref(false)
const err = ref('')
const lastAt = ref('')
const shadow = ref(null)
const paper = ref(null)

const strategies = computed(() => shadow.value?.strategies || [])
const accounts = computed(() => paper.value?.accounts || [])
const goCount = computed(() => (shadow.value?.go || []).length || strategies.value.filter(s => s.verdict === 'GO').length)
const shadowEmpty = computed(() => !shadow.value || (!strategies.value.length && !(shadow.value.n_rows > 0)))
const hl = computed(() => shadow.value?.health || null)
const periodText = computed(() => {
  const p = shadow.value?.period || {}
  return p.start ? `${p.start} ~ ${p.end || '—'}` : '—'
})
const totalEquity = computed(() => accounts.value.reduce((s, a) => s + Number(a.last_equity || 0), 0))
const totalRealized = computed(() => accounts.value.reduce((s, a) => s + Number(a.realized_pnl || 0), 0))
const totalInitial = computed(() => accounts.value.reduce((s, a) => s + Number(a.initial_capital || 1_000_000), 0))
const totalPnl = computed(() => totalEquity.value - totalInitial.value)

const c = computed(() => {
  const cr = shadow.value?.criteria || {}
  const go = cr.go || {}
  return {
    minSignalDays: cr.min_signal_days ?? 20,
    minTrades: cr.min_trades ?? 60,
    goWin: go.win_rate_gte ?? 50,
    goPf: go.profit_factor_gte ?? 1.2,
    goDd: go.max_drawdown_lte ?? 15,
  }
})

// ── 采集健康 ──
const healthStatusLabel = computed(() => ({ not_started: '未开始', ok: '采集正常', warn: '需要关注' }[hl.value?.status] || '—'))
const healthStatusCls = computed(() => ({
  not_started: 'bg-white/5 text-muted border-border',
  ok: 'bg-sky-500/10 text-sky-300 border-sky-500/25',
  warn: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
}[hl.value?.status] || 'bg-white/5 text-muted border-border'))
const healthBorder = computed(() => (hl.value?.status === 'warn' ? 'border-amber-500/40' : 'border-border'))
const healthTiles = computed(() => {
  const h = hl.value
  if (!h) return []
  const missing = (h.missing_record_days || []).length
  const stale = h.stale_pending || 0
  const partial = Object.keys(h.partial_strategy_days || {}).length
  return [
    { label: '前瞻起点后交易日', value: h.trading_days_elapsed ?? 0, sub: `已记录 ${h.forward_days ?? 0} 日` },
    { label: '前瞻影子行', value: h.forward_rows ?? 0, sub: `成交 ${h.forward_filled ?? 0} / 跳过 ${h.forward_skipped ?? 0} / 待定 ${h.forward_pending ?? 0}` },
    { label: '久未回填', value: stale, warn: stale > 0, sub: '超过 10 个交易日仍待定' },
    { label: '有扫描但缺记录', value: missing, warn: missing > 0, sub: `连续 ${h.missing_streak ?? 0} 日` },
    { label: '部分策略缺记录', value: partial, warn: partial > 0, sub: '事实宽表当日未就绪' },
    { label: '上游无扫描日', value: (h.no_scan_days || []).length, sub: `样例行 ${h.sample_rows ?? 0}（不参与裁决）` },
  ]
})
const batchLines = computed(() => {
  const lb = hl.value?.last_batch || {}
  return ['candidate_lab_shadow', 'candidate_lab_paper']
    .filter(k => lb[k] && lb[k].at)
    .map(k => ({ key: k, at: lb[k].at, note: lb[k].note || '' }))
})

// ── 为什么没有结论 ──
const whyNoGo = computed(() => {
  const rep = shadow.value
  if (!rep) return ''
  if (rep.ok === false) return `P1 报告不可用：${rep.error || '加载失败'}（采集健康见上）`
  const h = rep.health || {}
  const est = (h.est_first_verdict || {}).date
  const estNote = (h.est_first_verdict || {}).estimated ? '（按工作日外推，未扣假期）' : ''
  if (h.status === 'not_started') {
    return `前瞻采样尚未开始：自 ${rep.forward_start} 起每个交易日盘后由日批自动记录。现在库里的 ${h.sample_rows ?? 0} 行是起点之前的样例（is_forward=0），只用于验证链路，不参与裁决。`
  }
  if (goCount.value === 0) {
    const warn = (h.warnings || []).length ? ' 注意：采集健康有告警（见上），进度可能慢于预期。' : ''
    return `已记录 ${h.forward_days ?? 0} 个前瞻信号日，尚无策略达到样本门槛（≥${c.value.minSignalDays} 信号日且 ≥${c.value.minTrades} 笔）——下表全部是 INSUFFICIENT，意思是"样本未达标"，不是被否决。按当前进度，最早约 ${est || '—'}${estNote} 才可能出现首个结论。${warn}`
  }
  return `已有 ${goCount.value} 个策略裁决 GO：${(rep.go || []).join('、')}。P2 纸面组合只交易这些策略；GO 也只是"可进纸面组合验证"，不等于进决策链。`
})
const paperWhy = computed(() => {
  const p = paper.value
  if (!p) return ''
  if (p.ok === false) return 'P2 报告不可用'
  if (p.p1_ok === false) return `P1 裁决暂不可用，纸面组合本次没有推进（账户裁决显示 UNKNOWN，不会被当成非 GO）。`
  if (!accounts.value.length) return 'P2 只交易 P1 裁决 GO 的策略，当前 GO 为 0，所以没有账户、没有持仓。'
  return ''
})
const progressRows = computed(() => {
  const prog = hl.value?.progress || {}
  const byKey = Object.fromEntries(strategies.value.map(s => [s.key, s]))
  return Object.keys(prog)
    .filter(k => byKey[k])
    .map(k => {
      const p = prog[k]
      const s = byKey[k]
      const needDays = Math.max(0, c.value.minSignalDays - (p.filled_days || 0))
      const needTrades = Math.max(0, c.value.minTrades - (p.n_filled || 0))
      return {
        key: k, label: s.label || k, ...p, pending_rows: s.pending_rows || 0,
        gap: (needDays === 0 && needTrades === 0) ? '已达标' : `还差 ${needDays} 个成交日 / ${needTrades} 笔`,
      }
    })
})

function fmtNum(v, nd = 2) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  return Number(v).toFixed(nd)
}
function fmtPct(v) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  const n = Number(v)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}
function fmtMoney(v) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  return `¥${Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`
}
function fmtSignedMoney(v) {
  if (v == null || Number.isNaN(Number(v))) return '—'
  const n = Number(v)
  return `${n > 0 ? '+' : ''}${fmtMoney(n)}`
}
function cls(v) {
  if (v == null || Number.isNaN(Number(v))) return 'text-muted'
  return Number(v) > 0 ? 'text-rise' : (Number(v) < 0 ? 'text-fall' : 'text-muted')
}
function skipText(s) {
  return `${s.skipped_gap || 0} / ${s.skipped_entry_no_price || 0} / ${s.skipped_exit_no_price || 0}`
}
function skipReasonText(a) {
  const sr = a.skip_reasons || {}
  const keys = Object.keys(sr)
  if (!keys.length) return '—'
  return keys.sort((x, y) => sr[y] - sr[x]).map(k => `${k}×${sr[k]}`).join(' · ')
}
function verdictLabel(v) {
  return {
    GO: 'GO · 通过',
    DOWNGRADE: 'DOWNGRADE · 降级',
    KILL: 'KILL · 淘汰',
    INSUFFICIENT: 'INSUFFICIENT · 样本不足',
    BASELINE: 'BASELINE · 基准',
    NOT_GO: '非 GO',
    UNKNOWN: 'UNKNOWN · 裁决不可用',
  }[v] || (v || '—')
}
function verdictCls(v) {
  return {
    GO: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
    DOWNGRADE: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    KILL: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
    INSUFFICIENT: 'bg-white/5 text-muted border-border',
    BASELINE: 'bg-sky-500/10 text-sky-300 border-sky-500/25',
    UNKNOWN: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  }[v] || 'bg-white/5 text-muted border-border'
}

async function loadAll() {
  loading.value = true
  err.value = ''
  const errs = []
  const [rs, rp] = await Promise.allSettled([getCandidateLabShadow(), getCandidateLabPaper()])
  if (rs.status === 'fulfilled') {
    shadow.value = rs.value.data || null
    if (shadow.value && shadow.value.ok === false) errs.push(`P1 报告：${shadow.value.error || '加载失败'}`)
  } else {
    errs.push(`P1 报告加载失败：${rs.reason?.message || rs.reason}`)
  }
  if (rp.status === 'fulfilled') {
    paper.value = rp.value.data || null
    if (paper.value && paper.value.ok === false) errs.push('P2 报告：加载失败')
  } else {
    errs.push(`P2 报告加载失败：${rp.reason?.message || rp.reason}`)
  }
  if (errs.length) err.value = errs.join('；')
  lastAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  loading.value = false
}

onMounted(loadAll)
</script>
