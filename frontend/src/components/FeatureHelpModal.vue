<script setup>
/**
 * 功能说明弹窗（2026-12-06）
 * 推演复盘 / 动作协议 共用 —— 两者分工互补，说明放一起才能讲清边界。
 */
import { computed } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  kind: { type: String, default: 'thesis' },   // thesis | protocol
})
const emit = defineEmits(['close'])

const INFO = {
  thesis: {
    title: '推演复盘 · 功能说明',
    lead: '回答「会怎样」——事前登记可证伪的情景假设，事后按事实裁决概率。纯复盘，不进决策链。',
    color: 'text-accent',
    rows: [
      ['做什么', '周末登记情景 / 概率 / 验证清单 → 每日收盘自动对照实际数据 → LLM 修正概率 → 企微推送。'],
      ['为什么停', '只对「有效期内」的推演做复盘（horizon_start ≤ 当日 ≤ horizon_end，且状态 active）。最后一张推演的 horizon_end=2026-11-28，11-28 是周六 ⇒ 11-27 是最后一次复盘；11-30 起任务正常执行但返回「无有效推演」而跳过。不是故障，是没登记新推演。'],
      ['如何恢复', '点右上「＋ 登记推演」写一张新推演（有效期覆盖今天即可），下一个交易日自动恢复复盘。'],
      ['硬纪律', 'claim 登记后不可改（只允许改概率并留痕）；裁决权不在 LLM，只按结构化条件；取不到数据标 nodata，绝不填 0。'],
      ['红线', '不改评分、不进闸门、不碰模拟盘。它的产出是「我当时的判断准不准」，不是买卖指令。'],
    ],
    tip: '⚠️ 到期后不会自动续期——这和「动作协议」长期挂机不同，是有意设计：假设必须有明确有效期，否则就是信仰不是假设。',
  },
  protocol: {
    title: '动作协议 · 功能说明',
    lead: '回答「怎么办」——快讯/日历事件命中触发条件时，翻出预先写好的第一步动作。只提醒，不执行。',
    color: 'text-violet-300',
    rows: [
      ['做什么', '登记协议卡（触发关键词 + 首动作 / 裁决 / 仓位路径 / 失效条件）→ 盘中快讯命中自动推企微；重要日历事件提前一天推预案。'],
      ['自动化到哪一步', '✅ 命中检测自动化（关键词/正则，min_hits 可调节噪）✅ 企微推送自动化（每卡每日至多一次，幂等）✅ 重要快讯留账（含未命中的缺口）❌ 不自动下单、不改评分、不进闸门、不改仓位字段。'],
      ['为什么不全自动', '四段动作里 `verdict` 是「两条规则冲突时谁优先」的人工裁决条款；`first_move` 常是「不交易，先读数」——这类判断交给规则而非模型，是刻意保留人类最终决策权。'],
      ['与推演复盘的关系', '推演回答「会怎样」（概率命题，有有效期），协议回答「触发后第一步做什么」（动作卡，可长期挂机）。前者是因，后者是果；不合并是为了不把「判断准不准」和「动作对不对」混成一本账。'],
      ['如何验证', '用「匹配测试」贴一段快讯文本，看会翻哪张卡；命中账本可在 Workbench 的「动作协议」卡片查看缺口。'],
    ],
    tip: '⚠️ 推送文案明确写「翻卡执行，不是决策」——协议只把预先想好的动作送到眼前，不构成买卖建议。',
  },
}

const info = computed(() => INFO[props.kind] || INFO.thesis)
</script>

<template>
  <div v-if="open" class="fixed inset-0 z-[60] bg-black/60 flex items-start justify-center overflow-y-auto p-4 md:p-8"
       @click.self="emit('close')">
    <div class="w-full max-w-2xl bg-card border border-border rounded-lg p-5 shadow-xl">
      <div class="flex items-center justify-between mb-3">
        <h2 class="text-base font-bold" :class="info.color">{{ info.title }}</h2>
        <button @click="emit('close')" class="text-muted hover:text-gray-200 text-lg leading-none">×</button>
      </div>
      <p class="text-xs text-gray-300 leading-relaxed bg-bg/60 border border-border/50 rounded px-3 py-2 mb-4">
        {{ info.lead }}
      </p>
      <div class="space-y-3">
        <div v-for="([k, v], i) in info.rows" :key="i" class="border-b border-border/40 pb-2.5 last:border-0 last:pb-0">
          <div class="text-[11px] font-semibold text-gray-200 mb-1">{{ k }}</div>
          <div class="text-[11px] text-muted leading-relaxed whitespace-pre-line">{{ v }}</div>
        </div>
      </div>
      <p class="mt-4 text-[11px] text-amber-400/90 leading-relaxed">{{ info.tip }}</p>
      <div class="mt-4 flex items-center justify-between">
        <router-link :to="kind === 'thesis' ? '/protocols' : '/thesis'" target="_blank" rel="noopener"
          class="text-[11px] text-accent hover:underline">
          {{ kind === 'thesis' ? '去看「动作协议」→' : '去看「推演复盘」→' }}
        </router-link>
        <button @click="emit('close')"
          class="px-3 py-1 rounded text-xs border border-border text-muted hover:text-gray-200">关闭</button>
      </div>
    </div>
  </div>
</template>
