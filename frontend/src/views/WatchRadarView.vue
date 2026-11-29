<template>
  <div class="fade-in space-y-4">
    <!-- ① 头部 + 添加 -->
    <div class="bg-card border border-border rounded-lg p-4">
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div>
          <div class="flex items-center gap-2 flex-wrap">
            <h1 class="text-lg font-bold text-gray-100">个股盯盘</h1>
            <!-- ★ 2026-11-28：默认跟随持仓（清单为空时自动取持仓前 5 只） -->
            <span v-if="status.mode === 'portfolio'"
              class="px-1.5 py-0.5 rounded text-[10px] bg-sky-500/15 text-sky-300 border border-sky-500/30">
              默认跟随持仓
            </span>
            <span v-else-if="status.mode === 'manual'"
              class="px-1.5 py-0.5 rounded text-[10px] bg-white/5 text-muted border border-border">
              自定义清单 {{ status.n_manual }}
            </span>
          </div>
          <p class="text-xs text-muted mt-0.5">
            最多 <b class="text-gray-300">{{ status.max_codes || 5 }}</b> 只 ·
            阻力=昨收 · 支撑=min(昨收, 近5日最低) · 盘中 60 秒一刷 ·
            突破/跌破/大额压单推企微
          </p>
          <p v-if="status.mode === 'portfolio'" class="text-[10px] text-muted mt-0.5">
            清单为空时自动盯你的持仓（最多 5 只）；添加任意一只后转为自定义清单。
          </p>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <input v-model="newCode" maxlength="6" placeholder="6 位代码"
            @keyup.enter="add"
            class="w-24 px-2 py-1.5 rounded text-xs bg-bg border border-border text-gray-200 placeholder:text-muted focus:border-accent/40 focus:outline-none font-mono" />
          <input v-model="newName" placeholder="名称（可选）"
            @keyup.enter="add"
            class="w-28 px-2 py-1.5 rounded text-xs bg-bg border border-border text-gray-200 placeholder:text-muted focus:border-accent/40 focus:outline-none" />
          <button @click="add" :disabled="adding"
            class="px-3 py-1.5 rounded text-xs bg-accent/15 text-accent border border-accent/30 hover:bg-accent/25 transition-colors disabled:opacity-50">
            {{ adding ? '…' : '＋ 添加' }}
          </button>
          <button @click="scan" :disabled="scanning"
            class="px-3 py-1.5 rounded text-xs border border-border text-muted hover:text-gray-200 transition-colors disabled:opacity-50">
            {{ scanning ? '扫描中…' : '↻ 扫描' }}
          </button>
        </div>
      </div>
      <p v-if="err" class="text-[11px] text-fall mt-2">⚠️ {{ err }}</p>
      <p v-if="scanMsg" class="text-[11px] text-muted mt-2">{{ scanMsg }}</p>
    </div>

    <!-- ② 空态 -->
    <div v-if="!loading && !(status.targets || []).length"
      class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      没有持仓，也没有自定义清单<br />
      <span class="text-[10px] mt-1 inline-block">
        输入 6 位代码后回车添加（最多 {{ status.max_codes || 20 }} 只）；有持仓时会自动跟随持仓
      </span>
    </div>

    <!-- ③ 盯盘卡：★ 2026-11-28 两只股票**左右并排**（最多 5 只自动换行）。
         原来每张卡占满整行，2 只要滚两屏；现在一行两张，盘口卖/买仍并排、高度不变。 -->
    <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
    <div v-for="t in (status.targets || [])" :key="t.code"
      class="bg-card border rounded-lg p-3 min-w-0"
      :class="hitKinds(t.code).length ? 'border-amber-500/50' : 'border-border'">
      <!-- 头部：名称（代码）+ 现价 + 移除 -->
      <div class="flex items-center justify-between gap-2 flex-wrap mb-2">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-sm font-bold"><StockName :code="t.code" :name="t.name" /></span>
          <!-- ★ 可做T 徽标：该代码在最新一批做T预案里 feasible，分时图上会出现买卖点 -->
          <span v-if="tPlanOf(t.code)" :title="tPlanTitle(t.code)"
            class="px-1.5 py-0.5 rounded text-[10px] bg-fuchsia-500/15 text-fuchsia-300 border border-fuchsia-500/30">
            可做T
          </span>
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
          <!-- 跟随持仓的标的没有"移除"（移除的是持仓本身，不归这里管） -->
          <button v-if="t.source === 'manual'" @click="remove(t.code)"
            class="text-[10px] px-2 py-0.5 rounded border border-border text-muted hover:text-fall hover:border-fall/40 transition-colors">
            移除
          </button>
          <span v-else class="text-[10px] text-muted">来自持仓</span>
          <button @click="toggleCard(t.code)" :title="collapsed[t.code] ? '展开' : '收起'"
            class="text-[10px] px-1.5 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors">
            {{ collapsed[t.code] ? '▸ 展开' : '▾ 收起' }}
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
        </span>
        <span class="text-muted">支撑
          <b class="font-mono text-fall">{{ fmtP(t.support) }}</b>
          <span class="text-[10px]">（{{ t.s_src || '—' }}）</span>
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
        <!-- 主力行为：mainforce_state 日批（阶段/信号/资金/筹码），hover 看明细。
             extras 正常但该股无日批数据 ⇒ 显示 —（明确"没数据"，而不是整个 chip 消失） -->
        <div v-if="extraOf(t.code)" class="relative group">
          <span class="inline-block cursor-default px-1.5 py-0.5 rounded border border-border bg-white/5 text-muted group-hover:text-gray-200 group-hover:border-accent/40 transition-colors">
            🧠 主力 <b class="text-gray-200">{{ mfOf(t.code).phase_cn || '—' }}</b><template v-if="mfOf(t.code).signal_cn">·{{ mfOf(t.code).signal_cn }}</template>
          </span>
          <div class="hidden group-hover:block absolute left-0 top-full mt-1 z-30 w-80 bg-card border border-border rounded-lg shadow-xl p-2">
            <div class="text-[10px] text-muted mb-1">主力行为（日批 {{ mfOf(t.code).date || '—' }}）</div>
            <!-- 一行一指标的栅格布局：标签左、值右，窄浮层里不换行错乱 -->
            <div class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-[10px]">
              <span class="text-muted">阶段</span>
              <span class="text-gray-300 text-right"><b>{{ mfOf(t.code).phase_cn || '—' }}</b><template v-if="mfOf(t.code).signal_cn"> · {{ mfOf(t.code).signal_cn }}</template></span>
              <span class="text-muted">连续净流入</span>
              <span class="text-gray-300 text-right">{{ mfOf(t.code).flow_consec_cn || '—' }}</span>
              <span class="text-muted">5日净流入</span>
              <span class="text-gray-300 text-right font-mono">{{ fmtVolSigned(mfOf(t.code).flow5_amt_yuan) }}元</span>
              <span class="text-muted">占额累计</span>
              <span class="text-gray-300 text-right font-mono">{{ fmtSigned(mfOf(t.code).flow5_amt) }}%<span class="text-muted">（>20% 极端流入陷阱区）</span></span>
              <span class="text-muted">获利盘</span>
              <span class="text-gray-300 text-right font-mono">{{ fmtN((mfOf(t.code).winner_ratio || 0) * 100, 0) }}%</span>
              <span class="text-muted">筹码位置</span>
              <span class="text-gray-300 text-right font-mono">{{ fmtN((mfOf(t.code).price_pos || 0) * 100, 0) }}%</span>
              <span class="text-muted">筹码集中度</span>
              <span class="text-gray-300 text-right font-mono">{{ fmtN(mfOf(t.code).concentration) }}</span>
              <span class="text-muted">相对成本</span>
              <span class="text-right font-mono" :class="(mfOf(t.code).cost_bias || 0) >= 0 ? 'text-rise' : 'text-fall'">{{ fmtSigned(mfOf(t.code).cost_bias) }}%</span>
            </div>
          </div>
        </div>
        <!-- 距关键位空间（现价 → 阻力/支撑，盯盘口径） -->
        <span v-if="snapOf(t.code)" class="inline-block px-1.5 py-0.5 rounded border border-border bg-white/5 text-muted">
          📐 距阻力 <b class="font-mono text-rise">{{ fmtSigned(distPct(t.resistance, snapOf(t.code).price)) }}%</b>
          · 距支撑 <b class="font-mono text-fall">{{ fmtSigned(distPct(t.support, snapOf(t.code).price)) }}%</b>
        </span>
      </div>

      <!-- ★ 2026-11-29：分时图（含 MACD 副图）+ 五档盘口移到图右侧（交易终端式竖排：
           卖5..卖1 / 买1..买5 一条竖列，卖1买1 相邻；lg 以下盘口掉到图下方堆叠） -->
      <div class="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_192px] gap-x-3 gap-y-2 items-start pt-2 mt-2 border-t border-border/30">
        <div class="min-w-0">
          <MinuteChart :code="t.code"
            :resistance="toNum(t.resistance)" :support="toNum(t.support)"
            :t-plan="tPlanOf(t.code)" :interval-ms="chartIntervalMs" @qt="onQt" />
        </div>
        <div v-if="snapOf(t.code) && (snapOf(t.code).asks || []).length" class="min-w-0 space-y-0.5">
          <div class="text-[10px] text-muted">卖盘 · 压单阈值 {{ fmtVol(snapOf(t.code).wall_thr) }} 手</div>
          <div v-for="(a, i) in asksDesc(t.code)" :key="'a' + i" class="flex items-center gap-2 text-[10px]">
            <span class="w-6 text-muted shrink-0">卖{{ 5 - i }}</span>
            <span class="w-14 text-right font-mono text-fall shrink-0">
              <span v-if="levelTag(t, a[0])" class="shrink-0 px-0.5 rounded text-[9px] border"
              :class="levelTag(t, a[0]).cls">{{ levelTag(t, a[0]).tag }}</span>
              {{ fmtP(a[0]) }}
            </span>
            <div class="flex-1 h-1.5 bg-bg/60 rounded overflow-hidden">
              <div class="h-full bg-fall/40 rounded-r"
                :style="{ width: barW(a[1], maxVol(t.code)) }"></div>
            </div>
            <span class="w-14 text-right font-mono shrink-0"
              :class="a[1] >= (snapOf(t.code).wall_thr || 1e18) ? 'text-fall font-bold' : 'text-muted'">
              {{ fmtVol(a[1]) }}
            </span>
          </div>
          <div class="text-[10px] text-muted pt-1">买盘</div>
          <div v-for="(b, i) in (snapOf(t.code).bids || [])" :key="'b' + i" class="flex items-center gap-2 text-[10px]">
            <span class="w-6 text-muted shrink-0">买{{ i + 1 }}</span>
            
            <span class="w-14 text-right font-mono text-rise shrink-0">
              <span v-if="levelTag(t, b[0])" class="shrink-0 px-0.5 rounded text-[9px] border"
              :class="levelTag(t, b[0]).cls">{{ levelTag(t, b[0]).tag }}</span>
              {{ fmtP(b[0]) }}
            </span>
            <div class="flex-1 h-1.5 bg-bg/60 rounded overflow-hidden">
              <div class="h-full bg-rise/40 rounded-r"
                :style="{ width: barW(b[1], maxVol(t.code)) }"></div>
            </div>
            <span class="w-14 text-right font-mono shrink-0"
              :class="b[1] >= (snapOf(t.code).wall_thr || 1e18) ? 'text-rise font-bold' : 'text-muted'">
              {{ fmtVol(b[1]) }}
            </span>
          </div>
        </div>
      </div>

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

      <!-- ★ 2026-11-29：LLM 盘面解析（按需点击；观察器输出，非投资建议） -->
      <div class="mt-3 pt-2 border-t border-border/30">
        <div class="flex items-center gap-2 flex-wrap">
          <button @click="review(t.code)" :disabled="reviewing[t.code]"
            class="text-[10px] px-2 py-0.5 rounded border border-border text-muted hover:text-accent hover:border-accent/40 transition-colors disabled:opacity-50">
            {{ reviewing[t.code] ? '解析中…' : (reviews[t.code] ? '↻ 重新解析' : '🤖 AI 解析') }}
          </button>
          <span v-if="reviews[t.code]" class="text-[10px] text-muted">
            {{ reviews[t.code].at }} · 盘面解析（观察器输出，非投资建议）
          </span>
        </div>
        <div v-if="reviews[t.code]"
          class="mt-1.5 text-[11px] text-gray-300 leading-relaxed whitespace-pre-wrap">{{ reviews[t.code].text }}</div>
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
        <li>· 突破/跌破阈值 {{ ((status.rules?.break_pct || 0.003) * 100).toFixed(1) }}%；
            压单阈值 max({{ fmtVol(status.rules?.wall_abs || 200000) }} 手, 每分钟均量×{{ status.rules?.wall_ratio || 3 }})</li>
        <li>· <b class="text-gray-300">压单需连续 2 次快照</b>才推送 —— 挂单随时可撤，单次快照多是幌骗</li>
        <li>· 每只票每类信号每日最多 1 条；盘中自动扫描间隔 {{ status.rules?.interval_sec || 60 }} 秒</li>
        <li>· ⚠️ <b class="text-gray-300">观察器，不是买卖建议</b>；阈值未回测校准，仅供盯盘参考</li>
      </ul>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import StockName from '../components/StockName.vue'
import MinuteChart from '../components/MinuteChart.vue'
// displayMeta 导出的是 pctClass（TopicRotation 里的 pctCls 是它自己的本地函数）
import { pctClass as pctCls } from '../composables/displayMeta'
import {
  getWatchRadar, addWatchTarget, removeWatchTarget, scanWatchRadar,
  watchRadarLlmReview, getWatchRadarExtras,
} from '../api/modules/market'

const KIND_CN = {
  breakout: '▲ 突破', breakdown: '▼ 跌破',
  wall_ask: '🧱 压单', wall_bid: '🛡 托单',
}

const status = ref({})
const snaps = ref({})            // {code: snapshot}（含五档）
const loading = ref(false)
const scanning = ref(false)
const adding = ref(false)
const err = ref('')
const scanMsg = ref('')
const newCode = ref('')
const newName = ref('')
let timer = null

// ★ 2026-11-29：分时走势内嵌卡片（MinuteChart 自绘 + 腾讯分时直连，阻力/支撑叠加在图上）
function toNum(v) { const n = Number(v); return Number.isFinite(n) ? n : null }

// ★ 2026-11-29：做T 买卖点 —— 预案随 /watch-radar/extras 一起批量下发（**只查盯盘这几只**，
//   一条 DISTINCT ON SQL，代替原 /t-trade/plans?limit=500 全市场慢请求）。
//   有 feasible 预案 ⇒ 卡片标「可做T」+ 图上 T支撑/T阻力 点线与分时买卖点标记。
function tPlanOf(code) { return extraOf(code)?.t_plan || null }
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
function toggleCard(code) {
  collapsed.value[code] = !collapsed.value[code]
  try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify(collapsed.value)) } catch { /* 存不了就算了 */ }
}

// ★ 2026-11-29：分时刷新间隔随只数自适应 —— 限流看的是**频率**不是单次只数：
//   每只每轮 1 个请求，压在 ~0.4 请求/秒以内（5只→15s / 10只→25s / 20只→50s）。
const chartIntervalMs = computed(() =>
  Math.max(15000, Math.min(60000, Math.round(((status.value.targets || []).length) * 2500))))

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
  const cs = (status.value.targets || []).map(t => t.code)
  if (!cs.length) return
  try {
    const { data: d } = await getWatchRadarExtras(cs)
    if (!d || !d.ok) throw new Error(d?.error || 'extras 返回异常')
    extras.value = d.extras || {}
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
// 主力行为字段统一入口：extras 正常但该股无日批数据时返回 {}（chip 显示 —，不静默消失）
function mfOf(code) { return extraOf(code)?.mainforce || {} }

// ★ 2026-11-29：盘口点位贴关键位标识（±0.2%，与做T触发贴价口径一致）—— 标签放价格前面。
//   优先级 T阻力 > T支撑 > 阻力 > 支撑（T 口径是可执行的做T位）。
function levelTag(t, price) {
  const p = Number(price)
  if (!Number.isFinite(p) || p <= 0) return null
  const tol = 0.002
  const cand = [
    { tag: 'T阻', v: Number(tPlanOf(t.code)?.resistance), cls: 'bg-rise/10 text-rise border-rise/40' },
    { tag: 'T撑', v: Number(tPlanOf(t.code)?.support), cls: 'bg-fall/10 text-fall border-fall/40' },
    { tag: '阻力', v: Number(t.resistance), cls: 'bg-rise/10 text-rise border-rise/30' },
    { tag: '支撑', v: Number(t.support), cls: 'bg-fall/10 text-fall border-fall/30' },
  ]
  for (const c of cand) {
    if (Number.isFinite(c.v) && p <= c.v * (1 + tol) && p >= c.v * (1 - tol)) return c
  }
  return null
}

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

function chgOf(code) {
  const s = snapOf(code)
  if (!s || !s.prev_close) return null
  return (s.price / s.prev_close - 1) * 100
}

function asksDesc(code) {
  const s = snapOf(code)
  const a = (s && s.asks) || []
  return a.slice().reverse()          // 卖5 在上、卖1 在下
}

function maxVol(code) {
  const s = snapOf(code)
  if (!s) return 1
  const all = [...(s.asks || []), ...(s.bids || [])].map(x => Number(x[1]) || 0)
  return Math.max(1, ...all)
}

function barW(v, max) {
  const n = Number(v) || 0
  return Math.max(2, Math.min(100, (n / (max || 1)) * 100)) + '%'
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

async function reload() {
  loading.value = true
  err.value = ''
  try {
    const { data: d } = await getWatchRadar()
    status.value = (d && d.ok) ? d : {}
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

async function scan(silent = false) {
  if (!(status.value.targets || []).length) {
    if (!silent) scanMsg.value = '清单为空，先添加标的'
    return
  }
  scanning.value = true
  try {
    const { data: d } = await scanWatchRadar(false)   // false = 不推企微（页面查看）
    if (d && d.ok) {
      const m = {}
      for (const s of (d.snapshots || [])) m[s.code] = s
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
    } else {
      err.value = (d && d.error) || '扫描失败'
    }
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '扫描失败'
  } finally {
    scanning.value = false
  }
}

async function add() {
  const code = newCode.value.trim()
  if (!/^\d{6}$/.test(code)) { err.value = '请输入 6 位数字代码'; return }
  adding.value = true
  err.value = ''
  try {
    await addWatchTarget(code, newName.value.trim())
    newCode.value = ''
    newName.value = ''
    await reload()
    await scan(true)
  } catch (e) {
    err.value = e?.response?.data?.detail || e.message || '添加失败'
  } finally {
    adding.value = false
  }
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

onMounted(async () => {
  await reload()
  loadExtras()   // 情报行（消息面/主力行为/做T预案）：并行拉
  if ((status.value.targets || []).length) await scan(true)
  // 页面开着时盘中每 60 秒自动扫一次（与后端 watch_radar_loop 同频）
  timer = setInterval(() => { if (inTrading()) scan(true) }, 60000)
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>
