<template>
  <div class="max-w-[1100px] mx-auto p-4 space-y-3">
    <!-- 头部 -->
    <div class="flex items-end justify-between flex-wrap gap-2">
      <div>
        <h1 class="text-lg font-bold text-gray-100">A股全天时间线</h1>
        <div class="text-[11px] text-muted mt-0.5">
          时间节点 × 系统轮询 × 你该做什么 —— 演示日 {{ tl.day || '—' }}
        </div>
      </div>
      <button @click="load" :disabled="loading"
        class="px-2.5 py-1 rounded text-xs border border-border text-muted hover:text-accent hover:border-accent/40 disabled:opacity-50">
        {{ loading ? '加载中…' : '刷新' }}
      </button>
    </div>

    <div v-if="err" class="bg-card border border-fall/40 rounded-lg p-3 text-xs text-fall">{{ err }}</div>

    <template v-else-if="(tl.stages || []).length">
      <!-- 横向时间轴（点击跳转） -->
      <div class="bg-card border border-border rounded-lg p-2 overflow-x-auto">
        <div class="flex items-center gap-1 min-w-max">
          <template v-for="(s, i) in tl.stages" :key="s.key">
            <button @click="jump(s.key)"
              class="px-2 py-1 rounded text-[11px] border transition-colors shrink-0"
              :class="activeKey === s.key
                ? 'border-accent/60 bg-accent/15 text-accent'
                : 'border-border text-muted hover:text-gray-200 hover:border-accent/30'">
              <span class="font-mono">{{ s.time }}</span>
              <span class="ml-1">{{ shortLabel(s.label) }}</span>
            </button>
            <span v-if="i < tl.stages.length - 1" class="text-muted/30 text-[10px] shrink-0">›</span>
          </template>
        </div>
      </div>

      <!-- 阶段列表（左侧竖线串联） -->
      <div class="relative">
        <div class="absolute left-[52px] top-2 bottom-2 w-px bg-border/60"></div>
        <div class="space-y-2.5">
          <div v-for="s in tl.stages" :key="s.key" :ref="el => setRef(s.key, el)"
            class="relative pl-[74px]">
            <!-- 时间 + 圆点 -->
            <div class="absolute left-0 top-2.5 w-[52px] text-right">
              <span class="font-mono text-[11px] text-gray-300">{{ s.time }}</span>
            </div>
            <span class="absolute left-[49px] top-[13px] w-[7px] h-[7px] rounded-full border-2"
              :class="activeKey === s.key ? 'bg-accent border-accent' : 'bg-bg border-border'"></span>

            <div class="bg-card border rounded-lg p-3"
              :class="activeKey === s.key ? 'border-accent/40' : 'border-border'">
              <div class="flex items-center gap-2 flex-wrap mb-2">
                <span class="text-sm font-bold text-gray-100">{{ s.label }}</span>
                <span class="px-1.5 py-0.5 rounded text-[10px] bg-white/5 border border-border text-muted">
                  {{ s.tag }}
                </span>
              </div>

              <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                <!-- 系统自动 -->
                <div>
                  <div class="text-[10px] font-semibold text-sky-300 mb-1">系统自动</div>
                  <div v-for="(a, i) in s.auto" :key="'a' + i"
                    class="text-[11px] leading-snug mb-1 pl-2 border-l border-sky-500/30">
                    <div class="text-gray-300">{{ a.what }}</div>
                    <div class="text-[10px] text-muted">
                      <span class="text-sky-400/80 font-mono">{{ a.every }}</span>
                      <span v-if="a.output" class="ml-1">→ {{ a.output }}</span>
                    </div>
                  </div>
                </div>
                <!-- 你要做 -->
                <div>
                  <div class="text-[10px] font-semibold text-rise mb-1">你要做</div>
                  <ul class="space-y-0.5">
                    <li v-for="(y, i) in s.you" :key="'y' + i"
                      class="text-[11px] text-gray-300 leading-snug">· {{ y }}</li>
                  </ul>
                </div>
              </div>

              <div v-if="s.caveat"
                class="mt-2 pt-1.5 border-t border-border/40 text-[10px] text-amber-400/85 leading-snug">
                ⚠ {{ s.caveat }}
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 轮询间隔总表 -->
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs font-bold text-gray-200 mb-2">轮询间隔（读自代码常量，改代码本表自动跟随）</div>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-2 text-[11px]">
          <div v-for="(v, k) in (tl.intervals || {})" :key="k"
            class="flex items-baseline justify-between px-2 py-1 rounded bg-white/5">
            <span class="text-muted">{{ intervalCn(k) }}</span>
            <span class="font-mono text-gray-200">{{ v }}</span>
          </div>
        </div>
      </div>

      <!-- 演示日实例 -->
      <div v-if="tl.demo" class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div class="bg-card border border-border rounded-lg p-3">
          <div class="text-xs font-bold text-gray-200 mb-2">
            {{ tl.demo.day }} 实际产生的盯盘信号（{{ (tl.demo.signals || []).length }} 条）
          </div>
          <div v-if="!(tl.demo.signals || []).length" class="text-[11px] text-muted">当日无信号</div>
          <div v-else class="space-y-0.5 max-h-[220px] overflow-y-auto">
            <div v-for="(x, i) in tl.demo.signals" :key="'s' + i"
              class="flex items-baseline gap-2 text-[11px]">
              <span class="font-mono text-muted shrink-0">{{ x.time }}</span>
              <span class="font-mono text-gray-300 shrink-0">{{ x.code }}</span>
              <span class="shrink-0" :class="kindCls(x.kind)">{{ kindCn(x.kind) }}</span>
              <span class="text-muted/70 truncate">{{ x.detail }}</span>
            </div>
          </div>
        </div>

        <div class="bg-card border border-border rounded-lg p-3">
          <div class="text-xs font-bold text-gray-200 mb-2">当日系统产出核对</div>
          <div class="space-y-1">
            <div v-for="(n, k) in (tl.demo.tables || {})" :key="k"
              class="flex items-center justify-between text-[11px]">
              <span class="text-muted">{{ k }}</span>
              <span class="font-mono" :class="n ? 'text-rise' : 'text-amber-400'">
                {{ n === null ? '查不到' : (n ? n + ' 条' : '未落库') }}
              </span>
            </div>
          </div>
          <div class="mt-2 pt-1.5 border-t border-border/40 text-[10px] text-muted">
            宏观快照时刻：{{ (tl.demo.snapshots || []).join(' / ') || '未取到' }}
            <span class="ml-1 opacity-70">（09:10 与 15:03 是隔夜涨跌的两端基准）</span>
          </div>
        </div>
      </div>

      <!-- 说明 -->
      <div class="bg-card border border-border rounded-lg p-3">
        <div class="text-xs font-bold text-gray-200 mb-1.5">口径说明</div>
        <ul class="space-y-0.5">
          <li v-for="(n, i) in (tl.notes || [])" :key="'n' + i"
            class="text-[11px] text-muted leading-snug">· {{ n }}</li>
        </ul>
      </div>
    </template>

    <div v-else-if="!loading" class="bg-card border border-border rounded-lg p-8 text-center text-xs text-muted">
      暂无数据
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { getTimeline } from '../api/modules/system'

const tl = ref({})
const loading = ref(false)
const err = ref('')
const activeKey = ref('')
const refs = reactive({})

function setRef(k, el) { if (el) refs[k] = el }

function jump(k) {
  activeKey.value = k
  const el = refs[k]
  if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function shortLabel(s) {
  return String(s || '').split(/[（(]/)[0].trim()
}

const KIND_CN = {
  breakout: '突破', breakdown: '跌破', wall_ask: '压单', wall_bid: '托单',
  limit_up: '涨停', limit_down: '跌停',
}
function kindCn(k) { return KIND_CN[k] || k }
function kindCls(k) {
  if (k === 'limit_up') return 'text-rise font-semibold'
  if (k === 'limit_down') return 'text-fall font-semibold'
  if (k === 'breakout' || k === 'wall_ask') return 'text-rose-300'
  return 'text-fall'
}

const INTERVAL_CN = {
  watch_radar: '盯盘扫描', flash_in: '快讯(盘中)', flash_off: '快讯(盘外)',
  track: '信号跟踪', stock_cache: '全市场快照', rst_uplimit: '涨停实时',
  flash_brief: '快讯简报',
}
function intervalCn(k) { return INTERVAL_CN[k] || k }

async function load() {
  loading.value = true
  err.value = ''
  try {
    const { data } = await getTimeline()
    if (data?.error) err.value = '加载失败：' + data.error
    else tl.value = data || {}
  } catch (e) {
    err.value = '请求失败：' + (e?.message || '未知错误')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>
