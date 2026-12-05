<template>
  <!-- ══════════════════════════════════════════════════════════════════════
       通知中心（2026-12-06，信息架构 M4）
       把此前**完全独立的两套开关**放到同一个面板：
         ① 桌面通知（本地规则：持仓/自选/计划）
         ② 页面系统推送（新诊断/复盘/信号）
       不改变任何判定逻辑，只是让用户能一眼看到"哪些通知开着、什么时候生效"。
       ══════════════════════════════════════════════════════════════════════ -->
  <div class="absolute top-full mt-1 right-0 z-50 w-[320px]
              bg-card border border-border rounded-lg shadow-xl overflow-hidden">
    <div class="px-3 py-2 border-b border-border/60 flex items-center justify-between">
      <span class="text-xs font-bold text-gray-200">通知中心</span>
      <span class="text-[10px]" :class="env.cls">{{ env.text }}</span>
    </div>

    <!-- ① 桌面通知总开关（本地规则） -->
    <div class="px-3 py-2.5 border-b border-border/40">
      <div class="flex items-center justify-between">
        <div class="min-w-0">
          <div class="text-xs text-gray-200 font-medium">桌面通知（本机弹窗）</div>
          <div class="text-[10px] text-muted mt-0.5">持仓/自选/计划的风险与买点提醒</div>
        </div>
        <button type="button" @click="toggleLocal"
          :disabled="!notifSupported"
          class="shrink-0 ml-2 px-2 py-0.5 rounded text-[11px] border transition-colors disabled:opacity-40"
          :class="notifEnabled
            ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
            : 'bg-white/5 text-muted border-border'">
          {{ notifEnabled ? '已开启' : '已关闭' }}
        </button>
      </div>
      <!-- 三组规则的生效条件（说明"什么时候判定"，不是"有什么功能"） -->
      <div v-if="notifEnabled" class="mt-2 space-y-0.5">
        <div v-for="r in LOCAL_RULES" :key="r.key"
             class="text-[10px] text-muted leading-relaxed">
          · <span class="text-gray-300">{{ r.label }}</span> —— {{ r.hint }}
        </div>
      </div>
    </div>

    <!-- ② 页面系统推送开关 -->
    <div class="px-3 py-2.5 border-b border-border/40">
      <div class="flex items-center justify-between">
        <div class="min-w-0">
          <div class="text-xs text-gray-200 font-medium">页面系统推送</div>
          <div class="text-[10px] text-muted mt-0.5">
            新宏观诊断 / 三段复盘 / 信号入场出场
          </div>
        </div>
        <button type="button" @click="togglePage"
          :disabled="!notifSupported"
          class="shrink-0 ml-2 px-2 py-0.5 rounded text-[11px] border transition-colors disabled:opacity-40"
          :class="pageNotifOn
            ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
            : 'bg-white/5 text-muted border-border'">
          {{ pageNotifOn ? '已开启' : '已关闭' }}
        </button>
      </div>
      <div class="text-[10px] text-muted mt-1.5 leading-relaxed">
        页面开着就有效（切到别的标签页也会弹，浏览器会节流到约 1 次/分钟）
      </div>
    </div>

    <!-- ③ 直达各业务页（规则实际执行的地方） -->
    <div class="px-3 py-2">
      <div class="text-[10px] text-muted mb-1.5">规则在哪执行</div>
      <div class="flex flex-wrap gap-1">
        <router-link v-for="r in LOCAL_RULES" :key="'l' + r.key" :to="r.path"
          target="_blank" rel="noopener"
          class="px-2 py-0.5 rounded text-[10px] border border-border text-muted hover:text-accent hover:border-accent/40">
          {{ r.label }}
        </router-link>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import {
  supported as notifSupported, permission, enabled as notifEnabled,
  requestPermission, disable,
} from '../composables/useNotifications'
import {
  pageNotifOn, setPageNotif, notifEnvText, LOCAL_RULES,
} from '../composables/useNotificationCenter'

const env = computed(() => notifEnvText(notifSupported, permission.value))

async function toggleLocal() {
  if (notifEnabled.value) { disable(); return }
  await requestPermission()   // 内部已含非安全上下文/静默失败的原因提示
}

async function togglePage() {
  if (pageNotifOn.value) { setPageNotif(false); return }
  const ok = await requestPermission()
  if (ok) setPageNotif(true)
}
</script>
