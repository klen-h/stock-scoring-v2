<template>
  <!-- ★★★ 2026-12-02：通用「时段折叠卡」—— 时间线 / 复盘 / 任何按时刻组织的页面都能用。
       设计原则：**组件只管排版与开合，不碰业务**（不取数、不认识 stage 的字段含义）——
       与项目里 `MacroEnvCard` / `AmReviewCard` 同一约定（纯展示，父级喂数据）。 -->
  <div class="rounded-lg border transition-colors"
    :class="[
      expanded ? 'border-accent/40 bg-card' : 'border-border bg-card/60',
      isCurrent ? 'ring-1 ring-accent/30' : '',
    ]">

    <!-- 头部（可点击开合） -->
    <button type="button"
      class="w-full flex items-center gap-2 px-3 py-2 text-left rounded-lg hover:bg-white/5"
      @click="$emit('toggle')">
      <span class="font-mono text-[11px] shrink-0"
        :class="expanded ? 'text-accent' : 'text-muted'">{{ stage.time }}</span>

      <span class="text-xs font-bold shrink-0"
        :class="expanded ? 'text-gray-100' : 'text-gray-300'">{{ stage.label }}</span>

      <span v-if="stage.tag"
        class="px-1.5 py-0.5 rounded text-[10px] border shrink-0 bg-white/5 border-border text-muted">
        {{ stage.tag }}
      </span>

      <!-- 当前时段：显眼但不刺眼 -->
      <span v-if="isCurrent"
        class="px-1.5 py-0.5 rounded text-[10px] font-semibold shrink-0
               bg-accent/20 text-accent border border-accent/40">
        当前
      </span>

      <!-- 头部右侧扩展（父级可放摘要，如「3 条信号」） -->
      <span class="ml-auto flex items-center gap-1.5 shrink-0">
        <slot name="status" />
        <span class="text-[10px] text-muted" :class="expanded ? 'rotate-180' : ''">▾</span>
      </span>
    </button>

    <!-- 内容（v-show 保活：展开态里的子组件不因折叠被销毁重挂） -->
    <div v-show="expanded" class="px-3 pb-3 pt-0.5">
      <slot />
    </div>
  </div>
</template>

<script setup>
defineProps({
  /** 阶段对象：至少含 { time, label, tag? }；组件只读这两个字段 */
  stage: { type: Object, required: true },
  expanded: { type: Boolean, default: false },
  /** 是否「当前时段」—— 只影响高亮，不影响开合（开合由父级控制） */
  isCurrent: { type: Boolean, default: false },
})
defineEmits(['toggle'])
</script>
