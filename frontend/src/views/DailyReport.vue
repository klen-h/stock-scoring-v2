<template>
  <div class="fade-in">
    <!-- 头部 -->
    <div class="bg-card border border-border rounded-lg p-4 mb-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h1 class="text-lg font-bold text-gray-100">
            {{ mode === 'week' ? '周复盘' : mode === 'reviews' ? '三段复盘原文' : 'A股大盘日报' }}</h1>
          <p class="text-xs text-muted mt-0.5">
            <template v-if="mode === 'week'">
              按周回顾：本周状态轨迹 + 执行一致性（含放弃理由）+ 系统说了什么 + 下周日历。
              口径：窗口为**自然日**闭区间；regime 只含已落库交易日（缺口不插值）。
            </template>
            <template v-else-if="mode === 'reviews'">
              盘前/午盘/盘后的 LLM 复盘**原文**：判断 LLM 当时说了什么、后来对没对。
              与日报的关系是「依据 ↔ 结论」；失败或错过窗口可在这里补跑（消耗 1 次 LLM）。
            </template>
            <template v-else>
              每个交易日 16:20 自动生成：外围环境 + 指数/个股结构 + 北向资金 + 系统状态 + 持仓 + AI 解读。
            </template>
          </p>
        </div>
        <div class="flex items-center gap-2">
          <!-- ★★ 2026-09-29（P2）：日报 / 周复盘 切换 —— 复盘层原只有**当日闭环**，缺周期视角。
               "周日晚上看周度"是投资纪律的通行习惯（用户框架："复盘要区分逻辑错/时机错/执行错"，
               日度做不到，周度才可以）。两模式共用本页 = 不必新建路由与导航项。 -->
          <div class="flex rounded border border-border overflow-hidden">
            <button v-for="t in TABS" :key="'tb' + t.k" @click="switchMode(t.k)"
              class="px-2.5 py-1.5 text-[11px] transition-colors"
              :class="mode === t.k ? 'bg-accent/20 text-accent' : 'text-muted hover:text-gray-200'">
              {{ t.label }}</button>
          </div>
          <button @click="reload" :disabled="loading || weekLoading"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-gray-200 transition-colors disabled:opacity-50">
            {{ (loading || weekLoading) ? '加载中…' : '↻ 刷新' }}
          </button>
          <!-- ★ 2026-12-06（L1）：复盘页补"下一步"入口 —— 此前本页无任何上下文跳转，
               用户看完日报/周复盘后不知道去哪执行纪律、查下周事件。 -->
          <router-link to="/coach" target="_blank" rel="noopener"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors"
            title="看完复盘去查具体标的的执行建议">去交易教练 →</router-link>
          <router-link to="/calendar" target="_blank" rel="noopener"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors"
            title="查看下周待公布的经济数据/事件">下周事件 →</router-link>
        </div>
      </div>
    </div>

    <!-- ★★ 2026-09-29（P2）：**周复盘**（`/api/report/weekly` 一次取全，纯只读聚合）。
         五块：① 状态轨迹 ② 执行一致性 ③ 系统提示 ④ 日报索引 ⑤ 下周日历。
         ⚠️ 口径边界全写在每块下方（窗口=自然日闭区间 / regime 缺口不补 0 /
            「已推送」才进执行率分母 / push_log 不代表企微已送达）。 -->
    <div v-if="mode === 'week'" class="space-y-4">
      <div v-if="weekLoading" class="bg-card border border-border rounded-lg p-8 text-center">
        <div class="loading-spinner mx-auto mb-3"></div>
        <p class="text-xs text-muted">加载周复盘…</p>
      </div>
      <div v-else-if="weekErr" class="bg-card border border-border rounded-lg p-8 text-center text-sm text-fall">
        {{ weekErr }}
      </div>
      <template v-else-if="week">
        <!-- 窗口 -->
        <div class="bg-card border border-border rounded-lg p-3 flex items-center gap-3 flex-wrap">
          <span class="text-xs text-muted">窗口</span>
          <b class="text-sm font-mono text-gray-200">{{ week.window?.start }} ~ {{ week.window?.end }}</b>
          <span class="text-[11px] text-muted">（{{ week.window?.days }} 个自然日 · 闭区间）</span>
          <div class="flex rounded border border-border overflow-hidden ml-auto">
            <button v-for="d in WEEK_OPTS" :key="'wo' + d" @click="loadWeek(d)"
              class="px-2 py-1 text-[11px] transition-colors"
              :class="weekDays === d ? 'bg-accent/20 text-accent' : 'text-muted hover:text-gray-200'">
              近 {{ d }} 天</button>
          </div>
        </div>

        <!-- ★★ 2026-09-29（P0 基准双口径）：**组合绩效** —— 复盘最该先看的数（此前整块缺失）。
             近 5 个交易日净值变化 + 三口径（绝对 / 对沪深300 / 对中证1000 超额）。
             口径：按当前持仓回算（未考虑窗口内加减仓）；中证1000 更贴近中小盘持仓风格；
             「跑赢基准」≠「赚钱」。数据 = `portfolio_drawdown`（唯一实现），失败静默不渲染。 -->
        <div v-if="perf?.available" class="bg-card border border-border rounded-lg p-4">
          <h2 class="text-sm font-bold text-gray-100 mb-2">本周绩效
            <span class="text-[10px] text-muted font-normal">
              （{{ perf.window?.start }} ~ {{ perf.window?.end }}<template
                v-if="perf.window?.degraded"> · 建仓以来仅 {{ perf.window?.days }} 个交易日</template>）</span></h2>
          <p class="text-xs text-gray-300 leading-relaxed">{{ perf.sentence }}</p>
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-2 mt-3">
            <div class="border border-border/60 rounded px-2 py-1.5">
              <div class="text-[10px] text-muted">组合（{{ perf.window?.degraded
                ? '建仓以来' : '近 ' + (perf.window?.days ?? 5) + ' 交易日' }}）</div>
              <div class="text-base font-mono font-semibold"
                   :class="pctCls(perf.portfolio_ret)">{{ fmtPct(perf.portfolio_ret) }}</div>
            </div>
            <div class="border border-border/60 rounded px-2 py-1.5">
              <div class="text-[10px] text-muted">对沪深300 超额</div>
              <div class="text-base font-mono font-semibold"
                   :class="pctCls(perf.excess_hs300)">{{ fmtPct(perf.excess_hs300) }}</div>
            </div>
            <div class="border border-border/60 rounded px-2 py-1.5">
              <div class="text-[10px] text-muted">对中证1000 超额
                <span class="text-[9px] text-muted/70">（风格参照）</span></div>
              <div class="text-base font-mono font-semibold"
                   :class="pctCls(perf.excess_zz1000)">{{ fmtPct(perf.excess_zz1000) }}</div>
            </div>
          </div>
          <div class="text-[10px] text-muted mt-2 leading-relaxed"
               :title="[perf.note, perf.dd_note].filter(Boolean).join('\n')">
            {{ perf.dd_note }}
          </div>
        </div>

        <!-- ★★ 2026-09-30（P1）：**本周板块** —— 复盘本该回答"这一周市场发生了什么"，
             此前只有 regime 与执行一致性，整块"哪些板块在动"是缺的。
             数据 = `app.sector_momentum`（zzshare 104 粗分，**与日报同模块同口径**）；
             口径限制：**不关联个股/评分**（zzshare 104 粗分 与 新浪 49 类 实测仅 4 个同名，
             强行按名匹配会给出误导性的"板块内 0 只上榜"，缺失 ≠ 0）；
             与日报的分工：日报看当日/3 日（今天谁在动），本块看 **5 日**（本周谁在动）。 -->
        <div v-if="sec.sectors?.available" class="bg-card border border-border rounded-lg p-4">
          <h2 class="text-sm font-bold text-gray-100 mb-2">本周板块
            <span class="text-[10px] text-muted font-normal">
              （zzshare {{ sec.sectors.sectors }} 个粗分板块 · 近 5 交易日 · 截至
              {{ sec.sectors.as_of }}）</span></h2>
          <p class="text-xs text-gray-300 leading-relaxed">{{ sec.sectors.sentence }}</p>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3">
            <div>
              <div class="text-[10px] text-muted mb-1">5 日最强</div>
              <div v-for="r in (sec.sectors.top || []).slice(0, 5)" :key="'t' + r.industry"
                   class="flex items-center justify-between text-[11px] border-b border-border/30 py-0.5">
                <span class="truncate">{{ r.industry }}</span>
                <span class="font-mono text-red-400">{{ fmtPct(r.ret5) }}</span>
              </div>
            </div>
            <div>
              <div class="text-[10px] text-muted mb-1">5 日最弱</div>
              <div v-for="r in (sec.sectors.bottom || []).slice(0, 5)" :key="'b' + r.industry"
                   class="flex items-center justify-between text-[11px] border-b border-border/30 py-0.5">
                <span class="truncate">{{ r.industry }}</span>
                <span class="font-mono text-emerald-400">{{ fmtPct(r.ret5) }}</span>
              </div>
            </div>
          </div>
          <div v-if="(sec.sectors.moves || []).length"
               class="mt-2 text-[10px] text-amber-400/90 leading-relaxed">
            新进入异动（连续命中只报首日）：
            {{ (sec.sectors.moves || []).map(m => m.industry + '（' + m.reason + '）').join('、') }}
          </div>
          <div class="text-[10px] text-muted mt-2 leading-relaxed" :title="sec.sectors.note">
            {{ sec.sectors.note }}
          </div>
        </div>

        <!-- ① 状态轨迹 -->
        <div class="bg-card border border-border rounded-lg p-4">
          <h2 class="text-sm font-bold text-gray-100 mb-2">① 本周市场状态轨迹</h2>
          <p class="text-xs text-gray-300 leading-relaxed">{{ sec.regime?.sentence }}</p>
          <div class="flex flex-wrap gap-1.5 mt-3">
            <div v-for="p in regimePts" :key="'rg' + p.date"
                 class="px-2 py-1 rounded border text-[11px]" :class="stateCls(p.state)">
              <span class="font-mono">{{ p.date.slice(5) }}</span>
              <b class="ml-1">{{ p.state_cn }}</b>
              <span class="ml-1 text-[10px] opacity-80 font-mono">{{ p.score ?? '—' }}</span>
            </div>
          </div>
          <div class="text-[10px] text-muted mt-2">
            只含**已落库**的交易日（缺口不插值、不补 0）；数字为 regime_score（越负越防御）。
          </div>
        </div>

        <!-- ② 执行一致性 -->
        <div class="bg-card border border-border rounded-lg p-4">
          <h2 class="text-sm font-bold text-gray-100 mb-2">② 本周执行一致性</h2>
          <p class="text-xs text-gray-300 leading-relaxed">{{ sec.execution?.sentence }}</p>
          <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 mt-3">
            <div v-for="k in kpiTiles" :key="'kt' + k.label"
                 class="border border-border/60 rounded px-2 py-1.5">
              <div class="text-[10px] text-muted">{{ k.label }}</div>
              <div class="text-base font-mono font-semibold" :class="k.cls">{{ k.value }}</div>
            </div>
          </div>
          <div v-if="alerts.length" class="mt-3 border-t border-border/40 pt-2">
            <div class="flex text-[10px] text-muted mb-1">
              <span class="flex-1">按规则</span>
              <span class="w-12 text-right">命中</span>
              <span class="w-14 text-right">已推送</span>
              <span class="w-10 text-right">执行</span>
              <span class="w-10 text-right">放弃</span>
            </div>
            <div v-for="a in alerts" :key="'al' + a.rule_id"
                 class="flex items-center text-[11px] py-0.5">
              <span class="flex-1 truncate text-gray-300" :title="a.rule_id + ' · ' + a.label">
                {{ a.label || a.rule_id }}</span>
              <span class="w-12 text-right font-mono text-muted">{{ a.n }}</span>
              <span class="w-14 text-right font-mono"
                    :class="a.n_pushed ? 'text-accent' : 'text-muted/50'">{{ a.n_pushed }}</span>
              <span class="w-10 text-right font-mono text-emerald-400">{{ a.yes }}</span>
              <span class="w-10 text-right font-mono text-amber-400">{{ a.no }}</span>
            </div>
            <div class="text-[10px] text-muted mt-1.5">
              「已推送」才进执行率分母 —— 项目中多数卡默认静默（push=false），
              故「命中数 &gt; 已推送数」是正常的，不是漏推。
            </div>
          </div>
          <div v-if="drops.length" class="mt-3 border-t border-border/40 pt-2">
            <div class="text-[11px] text-muted mb-1">放弃理由（高频 = 最易失守的纪律点）</div>
            <div v-for="(r, i) in drops" :key="'dr' + i"
                 class="border-l-2 border-amber-500/40 pl-2 py-0.5 mb-1">
              <div class="text-[10px] text-muted">
                <span class="font-mono">{{ r.alert_date }}</span> · {{ r.label }}
                <span v-if="r.name"> · {{ r.name }}</span>
              </div>
              <div class="text-[11px] text-gray-300">{{ r.abandon_reason }}</div>
            </div>
          </div>
          <div v-else class="text-[10px] text-muted mt-2">本窗口没有放弃记录。</div>
        </div>

        <!-- ③ 系统提示 + ④ 日报索引 -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div class="bg-card border border-border rounded-lg p-4">
            <h2 class="text-sm font-bold text-gray-100 mb-2">
              ③ 本周系统提示（{{ sec.system?.total || 0 }} 条）</h2>
            <div class="flex flex-wrap gap-1.5">
              <span v-for="c in (sec.system?.by_category || [])" :key="'pc' + c.category"
                    class="px-1.5 py-0.5 rounded text-[11px] bg-white/5 border border-border text-gray-300">
                {{ catCn(c.category) }} {{ c.n }}</span>
              <span v-if="!(sec.system?.by_category || []).length" class="text-[11px] text-muted">—</span>
            </div>
            <div class="text-[10px] text-muted mt-2">
              {{ sec.system?.note }}。完整时间线见「评分榜 → 今日雷达」。
            </div>
          </div>
          <div class="bg-card border border-border rounded-lg p-4">
            <h2 class="text-sm font-bold text-gray-100 mb-2">
              ④ 本周日报（{{ (sec.reports || []).length }} 篇）</h2>
            <div class="flex flex-wrap gap-1.5">
              <button v-for="r in (sec.reports || [])" :key="'rp' + r.date" @click="openReport(r.date)"
                class="px-2 py-1 rounded text-[11px] border border-border text-muted hover:text-gray-200 hover:border-accent/30 transition-colors">
                {{ r.date }}<span class="text-[10px] ml-1">{{ r.len }}字</span></button>
              <span v-if="!(sec.reports || []).length" class="text-[11px] text-muted">—</span>
            </div>
            <div class="text-[10px] text-muted mt-2">点日期跳回「日报」模式看全文。</div>
          </div>
        </div>

        <!-- ⑤ 下周日历 -->
        <div class="bg-card border border-border rounded-lg p-4">
          <h2 class="text-sm font-bold text-gray-100 mb-2">
            ⑤ 下周关注（未来 7 天 · 核心 {{ sec.next_week?.core_count || 0 }} 条）</h2>
          <div v-if="!nextItems.length" class="text-xs text-muted">
            未来 7 天无核心事件（或日历源暂不可用）。</div>
          <div v-else class="space-y-0.5">
            <div v-for="(x, i) in nextItems" :key="'nw' + i" class="flex items-baseline gap-2 text-[11px]">
              <span class="font-mono text-muted w-[72px] shrink-0">{{ x.date }}</span>
              <span class="text-gray-300 shrink-0">{{ x.country || '' }}</span>
              <span class="text-gray-200">{{ x.title }}</span>
              <span v-if="x.star" class="text-amber-400 text-[10px] shrink-0">{{ '★'.repeat(x.star) }}</span>
              <span v-if="x.impact" class="text-[10px] text-muted truncate">— {{ x.impact }}</span>
            </div>
          </div>
          <div class="text-[10px] text-muted mt-2">
            口径：核心指标词 / 5 星 / 4 星非讲话类（官员讲话已过滤）；数据源为已落库财经日历。
          </div>
        </div>

        <!-- 口径边界 -->
        <div class="bg-card border border-border rounded-lg p-3">
          <div class="text-[10px] text-muted leading-relaxed">
            <b class="text-gray-400">口径与边界</b>：{{ (week.notes || []).join('；') }}。
            本页为纯只读聚合（零外部网络请求），结论由规则生成、非 LLM 判断。
          </div>
        </div>
      </template>
    </div>

    <!-- ★ 2026-12-06（M1）：三段复盘原文（与 /monitor 共用 `ReviewPanel`）——
         "结论（日报/周复盘）" 与 "依据（LLM 原文）" 同页，不必来回切。 -->
    <div v-else-if="mode === 'reviews'">
      <ReviewPanel ref="reviewPanelRef" body-height="55vh" />
    </div>

    <div v-else class="flex gap-4 items-start">
      <!-- 左侧日期列表 -->
      <div class="w-48 shrink-0 space-y-2">
        <div v-if="listLoading" class="bg-card border border-border rounded-lg p-4 text-xs text-muted">
          加载中…
        </div>
        <div v-else-if="listError" class="bg-card border border-border rounded-lg p-4 text-xs text-fall">
          {{ listError }}
        </div>
        <div v-else-if="!reportList.length" class="bg-card border border-border rounded-lg p-4 text-xs text-muted">
          暂无日报（交易日 16:20 自动生成）
        </div>
        <button v-for="r in reportList" :key="r.date" @click="select(r.date)"
          class="w-full text-left px-3 py-2 rounded border transition-colors"
          :class="currentDate === r.date
            ? 'bg-accent/15 border-accent/30 text-accent'
            : 'bg-card border-border text-muted hover:text-gray-200 hover:border-accent/30'">
          <div class="text-xs font-medium">{{ r.date }}</div>
          <div class="text-[10px] text-muted mt-0.5">{{ fmtTime(r.created_at) }} · {{ r.len }} 字</div>
        </button>
      </div>

      <!-- 右侧正文 -->
      <div class="flex-1 min-w-0">
        <!-- 决策简报（PLAN_TRADER_WORKFLOW Phase 1） -->
        <div v-if="briefMd" class="bg-card border border-accent/30 rounded-lg p-4 mb-3">
          <div class="flex items-center justify-between mb-2">
            <h2 class="text-sm font-bold text-accent">🎯 交易员决策简报
              <span class="text-[10px] text-muted font-normal">{{ phaseLabel }} · {{ briefDate }}</span>
            </h2>
            <button @click="loadBrief(true)" :disabled="briefLoading"
              class="px-2 py-1 rounded text-[10px] border border-border text-muted hover:text-gray-200 transition-colors disabled:opacity-50">
              {{ briefLoading ? '生成中…' : '↻ 重新生成' }}
            </button>
          </div>
          <!-- ★ 2026-10-11：简报 prompt 已约定首行 `**结论**：…` ⇒ 结论条置顶；「依据」**不折叠**
               （简报是给人通读的，折叠只添堵 —— 与雷达/诊断那类"卡片内嵌观点"不同）。 -->
          <InsightBody :text="briefMd" class="text-xs"
                       feedback-source="brief"
                       :feedback-ref="'brief:' + (briefDate || currentDate) + ':' + phaseLabel" />
        </div>
        <div v-if="loading" class="bg-card border border-border rounded-lg p-8 text-center">
          <div class="loading-spinner mx-auto mb-3"></div>
          <p class="text-xs text-muted">加载日报…</p>
        </div>
        <div v-else-if="error" class="bg-card border border-border rounded-lg p-8 text-center text-sm text-fall">
          {{ error }}
        </div>
        <div v-else-if="html" class="bg-card border border-border rounded-lg p-6">
          <!-- ★ 2026-10-11：日报页把「今日主线」抽成结论条置顶（口径见后端 `report_daily`）。
               正文仍渲染**完整报告**（含"今日主线"小节，**刻意不删** —— 删了正文就不完整）；
               不传 `reasons` ⇒ 无折叠（整页长文按 L2 定的边界不折叠）。 -->
          <InsightBody v-if="reportConclusion" :conclusion="reportConclusion" class="mb-3" />
          <div class="md-body" v-html="html"></div>
        </div>
        <div v-else class="bg-card border border-border rounded-lg p-8 text-center text-sm text-muted">
          选择左侧日期查看日报
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
// ★ 2026-12-06（M1）：三段复盘原文改用共享面板（与 /monitor 同一份）
import ReviewPanel from '../components/ReviewPanel.vue'
// ★ 2026-10-11（L1）：markdown 渲染器收拢为全站唯一实例（`composables/markdown`）
import { renderMd } from '../composables/markdown'
// ★ 2026-10-11（约定推到日报/简报）：简报走「观点卡」（首行 `**结论**：` → 结论条置顶）；
//   日报页顶部的结论条也用它（只传 `conclusion`、不传 `text` ⇒ 只渲染那一条）。
import InsightBody from '../components/InsightBody.vue'
import { getDailyReportList, getDailyReport, getWeeklyReview } from '../api'
import { getTraderBrief } from '../api'

// ★★ 2026-09-29（P2）：模式切换（日报 / 周复盘）。周复盘数据来自 `/api/report/weekly`
//   （一次取全：regime 轨迹 + 执行一致性 + 系统提示/日报索引 + 下周日历）。
//   口径与四条边界见后端 `app/weekly_review.py` 文件头。
// ★ 2026-12-06（M1）：第三个 tab「三段复盘」—— 摘要（日报/周复盘）与原文（盘前/午盘/盘后）
//   在同一页形成"结论 + 依据"的完整链路，不必再切到 /monitor 的复盘 tab。
const TABS = [
  { k: 'daily', label: '日报' },
  { k: 'week', label: '周复盘' },
  { k: 'reviews', label: '三段复盘' },
]
// ★ 支持 `?tab=reviews` 深链（从 /monitor 跳过来；也便于收藏）
const _route = useRoute()
const _initTab = ['daily', 'week', 'reviews'].includes(_route.query.tab) ? _route.query.tab : 'daily'
const mode = ref(_initTab)
const WEEK_OPTS = [7, 14, 30]
const weekDays = ref(7)
const week = ref(null)
const weekLoading = ref(false)
const weekErr = ref('')
const sec = computed(() => week.value?.section || {})
// ★ 2026-09-29（P0 基准双口径）：组合绩效块（近 5 交易日净值 + 对 300/1000 超额）
const perf = computed(() => sec.value.performance || null)
// 绩效数字格式化：+x.xx%（null → —）；配色按 A 股惯例（涨红 / 跌绿）
const fmtPct = (v) => (v == null ? '—' : (v >= 0 ? '+' : '') + Number(v).toFixed(2) + '%')
const pctCls = (v) => (v == null ? 'text-muted' : v >= 0 ? 'text-red-400' : 'text-emerald-400')
const regimePts = computed(() => sec.value.regime?.track?.points || [])
const alerts = computed(() => sec.value.execution?.alerts || [])
const drops = computed(() => sec.value.execution?.abandon_reasons || [])
const nextItems = computed(() => sec.value.next_week?.items || [])
// regime 配色沿用工作台 `regimeClass` 口径（进攻红 / 震荡琥珀 / 防御绿）
const stateCls = (s) => ({
  offensive: 'bg-red-500/10 border-red-500/30 text-red-300',
  neutral: 'bg-white/5 border-border text-gray-300',
  neutral_bearish: 'bg-amber-500/10 border-amber-500/30 text-amber-300',
  defensive: 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300',
}[s] || 'bg-white/5 border-border text-muted')
const CAT_CN = { brief: '简报', risk: '风险', alert: '警示', other: '其他' }
const catCn = (c) => CAT_CN[c] || c || '其他'
// 执行率分档配色（阈值仅用于**配色**，不改任何统计口径）：≥85 良好 / ≥60 一般 / <60 偏低
const kpiTiles = computed(() => {
  const k = sec.value.execution?.kpi || {}
  const r = k.exec_rate_pct
  return [
    { label: '已推送', value: k.pushed_total ?? '—', cls: 'text-gray-200' },
    { label: '已决策', value: k.decided ?? '—', cls: 'text-gray-200' },
    {
      label: '执行率', value: r == null ? '—' : r + '%',
      cls: r == null ? 'text-muted'
        : (r >= 85 ? 'text-emerald-400' : r >= 60 ? 'text-amber-300' : 'text-amber-400'),
    },
    { label: '未响应', value: k.ignored ?? '—', cls: 'text-muted' },
  ]
})
async function loadWeek(d = null) {
  if (d) weekDays.value = d
  weekLoading.value = true
  weekErr.value = ''
  try {
    const { data } = await getWeeklyReview(weekDays.value)
    week.value = data || null
  } catch (e) {
    weekErr.value = '加载失败：' + (e.response?.data?.detail || e.message)
  } finally {
    weekLoading.value = false
  }
}
// 懒加载：切到周复盘才发请求（该接口是只读聚合，但没必要进页面就发）
function switchMode(k) {
  mode.value = k
  if (k === 'week' && !week.value) loadWeek()
}
// ★ 2026-12-06（M1）：reviews 模式刷新要走组件的 reload（它自己管数据）
const reviewPanelRef = ref(null)
function reload() {
  if (mode.value === 'week') loadWeek()
  else if (mode.value === 'reviews') reviewPanelRef.value?.reload()
  else load(currentDate.value)
}
function openReport(date) { mode.value = 'daily'; select(date) }

const reportList = ref([])
// 决策简报（Phase 1）
// ★ 2026-10-11（把"结论"约定推到简报）：这里存**文本**而不是渲染好的 HTML —— 简报 prompt
//   已约定首行 `**结论**：…`，交给「观点卡」抽出结论条置顶（原 `briefHtml` 存 HTML ⇒
//   只能整段渲染，"重点"出不来）。
const briefMd = ref('')
const briefLoading = ref(false)
const briefDate = ref('')
const phaseLabel = ref('')
const PHASE_LABELS = { premarket: '盘前', intraday: '盘中', postmarket: '盘后' }
async function loadBrief(refresh = false) {
  briefLoading.value = true
  try {
    const { data } = await getTraderBrief(refresh)
    if (data?.ok) {
      briefDate.value = data.date || ''
      phaseLabel.value = PHASE_LABELS[data.phase] || data.phase || ''
      briefMd.value = data.markdown || ''
    }
  } catch (e) { /* 简报失败不影响日报 */ }
  finally { briefLoading.value = false }
}
const listLoading = ref(false)
const listError = ref('')
const currentDate = ref('')
const html = ref('')
// ★ 2026-10-11：日报**顶部结论条**的内容 = 后端读侧抽取的 `## 今日主线` 首段
//   （口径见 `routers/daily_report.py::report_daily`）。为空 ⇒ 不显示结论条（旧日报/抽取不到）。
const reportConclusion = ref('')
const loading = ref(false)
const error = ref('')

// （渲染器 `mdRenderer` 已于 2026-10-11 收拢到 `composables/markdown`）

function fmtTime(iso) {
  if (!iso) return ''
  try {
    const d = new Date(iso)
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  } catch { return '' }
}

async function loadList() {
  listLoading.value = true
  listError.value = ''
  try {
    const { data } = await getDailyReportList(30)
    reportList.value = data?.data || []
    if (reportList.value.length && !currentDate.value) {
      currentDate.value = reportList.value[0].date
      await load(currentDate.value)
    }
  } catch (e) {
    listError.value = '加载列表失败：' + (e.response?.data?.detail || e.message)
  } finally {
    listLoading.value = false
  }
}

async function load(date) {
  loading.value = true
  error.value = ''
  html.value = ''
  reportConclusion.value = ''
  try {
    const { data } = await getDailyReport(date)
    if (data?.markdown) {
      html.value = renderMd(data.markdown)
      // ★ 2026-10-11：后端读侧抽取的「一句话定性」（= `## 今日主线` 首段）⇒ 日报页顶部结论条。
      //   取不到就是 ''（旧日报）⇒ 不显示结论条，正文照旧。
      reportConclusion.value = data.conclusion || ''
    } else {
      error.value = '该日期暂无日报'
    }
  } catch (e) {
    error.value = '加载失败：' + (e.response?.data?.detail || e.message)
  } finally {
    loading.value = false
  }
}

function select(date) {
  currentDate.value = date
  load(date)
}

onMounted(loadList)
loadBrief()
</script>

<!-- ★ 2026-10-11（L1）：`.md-body` 样式已收拢到全局 `src/styles/md.css`（原先此处有一份副本，
     与其他 4 个页面各自漂移）。新增观点输出请直接加 `md-body` 类。 -->

