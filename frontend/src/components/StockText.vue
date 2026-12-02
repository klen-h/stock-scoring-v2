<template>
  <!-- ★★★ 2026-12-02（用户：代码跳转雪球、名称跳转个股详情）：
       把**任意文本**里的「名称(代码)」自动渲染成可点个股 ——
       名称 → 个股详情，代码 → 雪球（由 StockName 组件统一保证，符合项目铁律）。

       为什么需要它：系统推送的正文（决策卡 / 主线日报 / 持仓夜报…）是**纯文本/markdown**，
       里面写的是「工商银行(601398)」。直接当文本渲染 ⇒ 没有链接、且容易被截断。
       这里用正则切开，命中的片段交给 `StockName` ⇒ 一行代码覆盖所有推送来源。 -->
  <span class="whitespace-pre-wrap break-words">
    <template v-for="(sg, i) in segs" :key="'sg' + i">
      <StockName v-if="sg.t === 'stock'" :code="sg.code" :name="sg.name" class="mx-0.5" />
      <span v-else>{{ sg.v }}</span>
    </template>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import StockName from './StockName.vue'

const props = defineProps({
  /** 含「名称(代码)」片段的任意文本 */
  text: { type: String, default: '' },
  /** 最多渲染多少字符（避免超长正文拖慢页面）；0 = 不截断 */
  maxChars: { type: Number, default: 400 },
})

// 中文/字母/数字/* 组成的名称（2~10 字）+ 半角或全角括号 + 6 位代码
// ⚠️ 名称限定 2~10 字，避免把整句吞进来；`*ST` 这类前缀也要能匹配
const RE = /([\u4e00-\u9fa5A-Za-z0-9*]{2,10})[（(](\d{6})[）)]/g

const segs = computed(() => {
  let src = String(props.text || '')
  if (props.maxChars > 0 && src.length > props.maxChars) {
    src = src.slice(0, props.maxChars) + '…'
  }
  const out = []
  let last = 0
  // 用 matchAll 前先重置 lastIndex（正则带 g，复用有状态）
  RE.lastIndex = 0
  for (const m of src.matchAll(RE)) {
    if (m.index > last) {
      out.push({ t: 'text', v: src.slice(last, m.index) })
    }
    out.push({ t: 'stock', name: m[1], code: m[2] })
    last = m.index + m[0].length
  }
  if (last < src.length) out.push({ t: 'text', v: src.slice(last) })
  // 文本里没有任何个股 ⇒ 整段返回，避免空数组
  return out.length ? out : [{ t: 'text', v: src }]
})
</script>
