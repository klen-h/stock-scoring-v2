<!--
  WorkbenchTopBar —— 工作台顶栏（日期+系统状态 / A股·外盘指数 / 隔夜 / 宏观 / 情绪市况+事件）。
  ★★ 2026-11-29（用户："将工作台的 <顶栏 div> 封装成组件"）：模板与内部 UI 态（系统状态、
    宏观、隔夜三个浮层的开合）及顶栏专用派生（topIndices / globalsRow / overnight 文案 /
    status 摘要 / regime 配色 / macroTip）全部内聚于此。
  【边界】数据获取与共享状态仍在 Workbench 本页（overview/macro/emotion/status 等轮询不变），
    经 props 注入、日期经 v-model 回写 —— 组件只做**投影**，不复制任何业务取数逻辑。
  ⚠️ dirColor / levelColor / hhmm / pctClass / signNum / xqIndexUrl 与 MacroEnvCard /
    ReserveCard 均为既有公共实现，组件直接引用，不复制逻辑（防两处漂移）。
-->
<template>
    <div class="bg-card border border-border rounded-lg px-4 py-2 flex items-center gap-4 flex-wrap text-sm">
      <!-- ★ 2026-09-25 用户："底部的系统状态移到顶部的日期的下面，把简要信息展示一行，
           点击再悬浮展示内容" ⇒ 日期正下方常驻一行摘要；点击就地弹出**浮层**
           （absolute 定位，不再用底部 `<details>` 撑开页面），点浮层外关闭。 -->
      <div v-if="showDate" class="relative flex flex-col gap-0.5">
        <!-- ★ 2026-11-04（用户："位置不够了…越简单越好"）：
             顶栏一加黄金就 12 项，日期这里最占宽 ⇒ 去掉年份、去掉"日期"二字：
               `日期 [今天 2026-11-03]`（13 字宽） → `[今天 11-03]`（7 字宽）
             ⚠️ 年份不丢：完整日期在 `<option>` 的 `title` 与选中项的悬浮提示里；
               跨年回放时才会觉得缺，而那种场景极少（下拉一展开就是完整日期）。 -->
        <label class="flex items-center gap-1.5">
          <select v-model="selectedDate"
                  :title="selectedDate"
                  class="bg-card border border-border rounded px-1.5 py-0.5 text-[11px] leading-tight">
            <option v-for="d in dayList" :key="d.date" :value="d.date" :title="d.date">
              {{ d.date === todayStr ? '今天 ' + d.date.slice(5) : d.date.slice(5) }}
            </option>
          </select>
        </label>
        <!-- ★ 2026-09-28（用户："缩写系统状态 · 13/13 新鲜 · 库 46.8% 截至 15:18 ▾ 的宽度"）：
             顶栏要腾地方给「宏观」摘要 ⇒ 本行去标签字与空格：
               `● 系统状态 · 13/13 新鲜 · 库 46.8% · 内存 350MB · 截至 15:18 ▾`
             → `● 13/13 · 库46.8% · 15:18 ▾`（省约一半宽度）。
             ⚠️ 敢缩的前提：**完整解释在点击后的浮层里**（`statusHtml`，信息一点没丢）；
               内存**只在 ≥75% 时**才亮出来（平时不是关注点，且它最易波动）；
               全部字段的含义见 `title`。 -->
        <!-- ★ 2026-11-04（用户贴出 `17/17 新鲜 · 库79.4% · 00:35 ▾`，要求"越简单越好"）：
             再砍两个字符口径 —— 「库」字去掉（圆点+百分比的组合只有它是容量）、
             百分比取整（79.4→79，容量看一位小数没有意义，而它每 10 分钟变一次）。
             含义全部保留在 `title`（悬浮即见"73% = 库体积占用"）。 -->
        <button class="flex items-center gap-1 text-[10px] text-muted hover:text-gray-300 w-fit"
                :title="statusTitle"
                @click.stop="statusOpen = !statusOpen">
          <span class="inline-block w-1.5 h-1.5 rounded-full"
                :class="freshnessOk ? 'bg-emerald-500' : 'bg-amber-500'"></span>
          <span v-if="statusBrief.summary">{{ statusBrief.summary }}</span>
          <span v-else>系统状态</span>
          <span v-if="statusBrief.dbPct != null">· {{ Math.round(statusBrief.dbPct) }}%</span>
          <span v-if="memWarn" class="text-amber-400">· {{ statusBrief.memMb }}MB</span>
          <!-- ★ 2026-11-29（用户："顶部的时间收在详情内容里"）：
               政策脉冲/事件提示出现后，顶栏这一行会被挤到换行 ⇒ 时间移进点击后的浮层。
               悬浮 title 与浮层 HTML 都保留时间，信息一点没丢。 -->
          <span class="text-[9px] opacity-70">▾</span>
        </button>
        <!-- ★ 2026-09-29：与「宏观」浮层同款处理 —— 遮罩**压暗**（原来完全透明 ⇒ 没有层次线索），
             但压得轻一些（这是个小组件，不是大对话框）。 -->
        <div v-if="statusOpen" class="fixed inset-0 z-40 bg-black/45"
             @click="statusOpen = false"></div>
        <!-- ★ 2026-09-29（同「宏观」浮层的溢出问题）：高度上限从 `70vh` 改为
             `calc(100vh - 6rem)` —— `70vh` 没扣掉顶栏（`App.vue` 的 48px sticky 导航）与
             浮层起点，短屏下底部会顶出屏幕；此值保证「起点 + 高度」恒在视口内。
             `overscroll-contain` 防滚动穿透。横向本就在左侧、`left-0` 无溢出风险，故仍锚在按钮下。 -->
        <div v-if="statusOpen"
             class="absolute left-0 top-full z-50 mt-1 w-[min(92vw,420px)]
                    max-h-[calc(100vh_-_6rem)] overflow-y-auto overscroll-contain
                    bg-card border border-white/15 rounded-lg p-3 text-xs space-y-1
                    shadow-[0_16px_48px_-12px_rgba(0,0,0,0.9)]"
             v-html="statusHtml"></div>
      </div>

      <!-- ★ 2026-09-25 用户要求：竖排标签样式（名称/价格/涨跌 上下三行），居中排开空间足够；
           细分隔线区分 A股与外盘 -->
      <!-- ★ 2026-11-04：外盘从 11 项增到 12 项（加了黄金）⇒ 间距收紧一档
           （`gap-3→gap-2`、每项 `px-1.5→px-1`），12 项仍能挤在一行，
           不会把右侧「情绪/市况」挤到下一行。 -->
      <div class="flex-1 min-w-[420px] flex items-center justify-center gap-1.5 flex-wrap">
        <!-- ★ 2026-09-28（用户："顶部的指数点击能像雪球一样跳转到详情页吗？"）：
             指数整块可点 → **雪球指数页**（新标签，与全站"外链一律新标签"惯例一致）。
             用 `<component :is>` 而非直接写 `<a>`：拿不到 `prefix` 时（老数据/降级）
             退回 `<div>` 纯文本 —— 宁可不给链接，也不能指到撞码的个股（`000001`）。 -->
        <component v-for="ix in topIndices" :key="ix.name"
                   :is="ix.href ? 'a' : 'div'"
                   :href="ix.href || undefined"
                   :target="ix.href ? '_blank' : undefined"
                   rel="noopener"
                   class="text-center px-1.5"
                   :class="ix.href ? 'rounded hover:bg-white/5 transition-colors cursor-pointer' : ''"
                   :title="ix.href ? `${ix.name} 详情（雪球，新标签）` : ''">
          <div class="text-[10px] text-muted">{{ ix.name }}</div>
          <div class="text-xs font-mono font-semibold leading-snug">{{ fmtNum(ix.price) }}</div>
          <div class="text-xs font-mono font-bold" :class="pctClass(ix.change_pct)">
            {{ signNum(ix.change_pct) }}%
          </div>
        </component>
        <div class="w-px self-stretch bg-border"></div>
        <!-- ★★ 2026-11-15：外盘行支持**可选**雪球链接（目前仅恒生科技有用户指定地址）。
             与上方 A股 指数同款 `<component :is>`：没给地址就退回 <div> 纯文本，
             不会生成 href="#" 的假链接，也不会猜 HK/商品代码而指错标的。 -->
        <!-- ★ 2026-11-29：外盘按亚洲/资源/美股三组渲染，组间竖线分隔（divider 项由 globalsRow 生成）。 -->
        <template v-for="(g, gi) in globalsRow" :key="g.divider ? 'divider-' + gi : g.key">
          <div v-if="g.divider" class="w-px self-stretch bg-border mx-0.5"></div>
          <component v-else
                     :is="g.href ? 'a' : 'div'"
                     :href="g.href || undefined"
                     :target="g.href ? '_blank' : undefined"
                     rel="noopener"
                     class="text-center px-1"
                     :class="g.href ? 'rounded hover:bg-white/5 transition-colors cursor-pointer' : ''"
                     :title="g.href ? `${g.label} 详情（雪球，新标签）` : ''">
            <div class="text-[10px] text-muted">{{ g.label }}</div>
            <div class="text-xs font-mono font-semibold leading-snug">{{ g.price ?? '—' }}</div>
            <div class="text-xs font-mono font-bold" :class="pctClass(g.pct)">
              {{ signNum(g.pct) }}%
            </div>
          </component>
        </template>
        <!-- ★ 2026-09-25（用户："A 股开盘前若没总结外盘正常开市的时间，会漏点什么"）：
             外盘是 24h 连续的 ⇒ **同一个涨跌幅在不同时段含义完全不同**（A 股收盘后新涨的
             0.5% 需要消化；收盘前就有的 0.5% 昨天已反映）。故在此常显"**此刻哪些市场在开市**"
             —— 一眼看清手里这些数字是"活的"还是"上一收盘的静态值"。
             时段判定**复用后端 `market_clock`**（唯一实现），前端不复制逻辑。 -->
        <!-- <div v-if="macroClock" class="text-center px-1.5 border-l border-border/60"
             :title="`北京时间 ${macroClock.beijing_time}｜A股 9:30-15:00 · 港股 9:30-16:00 · 日经 8:00-14:00 · 美股 21:30-04:00`">
          <div class="text-[10px] text-muted">外盘开市</div>
          <div class="text-[11px] font-semibold leading-snug"
               :class="openMarkets.length ? 'text-emerald-400' : 'text-muted'">
            {{ openMarkets.length ? openMarkets.map(m => m.label).join('/') : '全部收盘' }}
          </div>
          <div class="text-[10px] text-muted font-mono">{{ macroClock.beijing_time }}</div>
        </div> -->
        <!-- ★ 2026-09-25 P1（用户："到了 A 股开盘，如果没总结外盘正常开市时间，会漏点什么"）：
             显示**自上次 A 股收盘以来**外盘的累计变化 —— 这才是"A 股开盘要消化的新增信息"。
             只按 |变化| 取前 2 项（顶栏防过载），全部项与口径说明放 title。
             ⚠️ 用 `change_pct`（相对昨结）做不到这件事：它含"A 股收盘前就已反映"的部分。 -->
        <button v-if="overnightItems.length" type="button"
                class="text-center px-1.5 border-l border-border/60 hover:opacity-80"
                title="点击查看全部隔夜品种与口径"
                @click.stop="overnightOpen = !overnightOpen">
          <div class="text-[10px] text-muted">隔夜{{ overnightBaseLabel }} <span class="text-[9px]">▼</span></div>
          <div v-for="o in overnightItems.slice(0, 2)" :key="o.key"
               class="text-[11px] font-mono leading-snug" :class="pctClass(o.pct)">
            {{ o.label }} {{ signNum(o.pct) }}%
          </div>
        </button>
      </div>

      <!-- ★ 2026-10-23：隔夜明细浮层（点击顶栏「隔夜」展开，列出全部品种） -->
      <Teleport to="body">
        <div v-if="overnightOpen" class="fixed inset-0 z-40" @click="overnightOpen = false"></div>
        <div v-if="overnightOpen"
             class="fixed right-4 top-[3.25rem] z-50 w-[min(92vw,380px)]
                    bg-card border border-white/15 rounded-lg p-3 text-xs
                    shadow-[0_24px_64px_-16px_rgba(0,0,0,0.9)]"
             @click.stop>
          <div class="flex items-center justify-between mb-1.5">
            <div class="text-sm font-semibold">{{ overnightBaseLabel }}</div>
            <button type="button" class="text-muted hover:text-gray-200 px-1"
                    @click="overnightOpen = false">✕</button>
          </div>
          <div class="text-[10px] text-muted mb-1.5">
            自上次 A 股收盘以来的累计变化（正=该品种上涨）；只影响"开盘要消化多少"，不是信号。
          </div>
          <div class="space-y-0.5">
            <div v-for="o in overnightItems" :key="o.key"
                 class="flex items-center justify-between border-b border-border/40 py-1">
              <span>{{ o.label }}</span>
              <span class="font-mono" :class="pctClass(o.pct)">{{ signNum(o.pct) }}%</span>
            </div>
          </div>
          <div class="text-[10px] text-muted mt-2 whitespace-pre-line">{{ overnightTitle }}</div>
        </div>
      </Teleport>

      <!-- ★★ 2026-09-28（用户："把宏观方向 · 偏空的分数也移到顶部右上角，放在情绪的左边…
           但是快讯的也很重要，以及支撑因素、压制因素、过热项、过冷项也需要展示" ⇒ 方案 A）：
           顶栏常驻「宏观」摘要，**放在情绪/市况组左边**，与「系统状态」**同构** ——
           一行摘要（方向 + 分数）＋ 点击弹**浮层**看全文（浮层里就是那张完整卡
           `MacroEnvCard`，含快讯诊断 / 支撑因素 / 压制因素 / 过热项 / 过冷项）。
           ⇒ 顶栏只多占 ~70px，四类信息全都在，不必把长卡塞进顶栏。
           ⚠️ 这一点很重要：本卡原先**只在盘前渲染**，而它的一半内容（快讯诊断、情绪温度计）
              其实是**全天会变**的 ⇒ 抽成组件后顶栏浮层让它在**任何阶段**都能看。 -->
      <div class="relative border-l border-border pl-4 flex flex-col gap-1">
        <button type="button" class="flex flex-col items-center justify-center hover:opacity-80"
                :title="macroTip"
                @click.stop="macroOpen = !macroOpen">
          <div class="flex items-baseline gap-1">
            <span class="text-lg font-bold font-mono leading-none"
                  :class="dirColor(macro?.direction?.level)">{{ macro?.direction?.score ?? '—' }}</span>
            <span class="text-[10px] text-muted">▼</span>
          </div>
          <div class="text-[10px] mt-0.5 whitespace-nowrap"
               :class="dirColor(macro?.direction?.level)">宏观·{{ macro?.direction?.level || '—' }}</div>
        </button>
        <!-- ★★ 2026-09-29（用户："浮层的背景色跟项目的背景色相同，边框的颜色也不明显，
             有没有好的办法做个视觉上的区分？"）：
             原遮罩是**完全透明**的（只为"点外面关闭"而存在），而浮层和页面卡片同用 `--card`、
             描边用的是 `--border`（#21262d，比底色只亮一点点）⇒ **没有任何"浮在上层"的线索**。
             三条线索一起给（缺任一条都会显得"糊在一起"）：
               ① **压暗 + 轻微模糊**页面（遮罩）—— 最有效的一条：有它才有"模态/在上层"的读感
                  （站内先例：`Strategies.vue` 详情弹窗用 `bg-black/50`）；
               ② **亮描边** `border-white/15` 取代几乎看不见的 `--border`；
               ③ **深投影**（自定义，`shadow-2xl` 只有 25% 黑，在深色底上等于没有）。 -->
        <div v-if="macroOpen"
             class="fixed inset-0 z-40 bg-black/60 backdrop-blur-[2px]"
             @click="macroOpen = false"></div>
        <!-- ★★ 2026-09-29（用户："顶部的宏观与环境点击显示的弹窗长度都溢出屏幕了，看不完整"）：
             【原实现的两个硬伤】`absolute left-0 top-full w-[min(92vw,720px)] max-h-[70vh]`
             ① **水平溢出**：触发按钮在顶栏**右侧**，`left-0`（左边缘对齐按钮）⇒ 720px 宽的面板
                向右**伸出视口**，右半边看不见（"看不完整"的真因）；
             ② **垂直没预留顶栏**：`70vh` 是按**视口**算的，但面板起点在顶栏下方
                （另有 `App.vue` 的 `sticky top-0 z-50` 导航占 48px）⇒ 实际底部 = 起点 + 70vh
                可能越过屏幕下沿；且浮层挂在可换行的顶栏行内，高度会被行布局牵制。
             【改法】**Teleport 到 body + fixed 定位**（与全站既有弹窗同款，见 `Strategies.vue`
             的详情弹窗）：`left-1/2 -translate-x-1/2` 水平居中 ⇒ **两侧都不可能出屏**；
             `top-[3.25rem]`（正好在 48px 导航 + 余量之下）+ `max-h-[calc(100vh_-_4rem)]`
             ⇒ 底部恒在屏幕内 12px 处、**结构上不可能超出屏幕**，超出走**内部滚动**
             （`overscroll-contain` 防滚动穿透到页面）。
             ⚠️ Teleport 还顺带摆脱了任何祖先 `overflow/sticky` 的裁剪与层叠（`z-50` 与导航同级，
                靠 body 末尾的 DOM 顺序压住）。宽度仍给足 720px —— 卡内有 `md:grid-cols-2`
                （断点按**视口**算），太窄会把两栏挤在一起。
             ★★ 2026-09-29 追加（用户："点击显示之后，滚动到最右边，溢出部分的背景色怎么是透明的"）：
                **滚动容器自身必须带底色**（`bg-card`）。原因：卡内那一行是
                `flex` + 多个 `flex-shrink-0` 段（刻意"严格单行不换行"，见 `MacroEnvCard` 注释）
                ⇒ 面板变窄时内容会比容器宽；而卡片是 `w-full` 块级元素，它的底色**只覆盖自身矩形**
                ⇒ 横向滚到卡片右边缘之外的那片区域就露出页面（透明）。
                ⇒ 由**滚动容器**兜底上色（`overflow-x-auto` 显式写出，表明"会横滚、且已兜色"）。
                ⚠️ 不能用 `overflow-x-hidden` 压制：那会把"事件诊断/叙事"整段裁掉（宁可能滚，不可丢信息）。 -->
        <Teleport to="body">
          <div v-if="macroOpen"
               class="fixed left-1/2 -translate-x-1/2 top-[3.25rem] z-50
                      w-[min(96vw,1120px)] max-h-[calc(100vh_-_4rem)]
                      overflow-y-auto overflow-x-auto overscroll-contain
                      bg-card border border-white/15 rounded-lg
                      shadow-[0_24px_64px_-16px_rgba(0,0,0,0.9)]"
               @click.stop>
            <!-- ★ 2026-09-29（用户："你改为展示全部吧，宽度自适应"）：
                 `full` ⇒ 卡片首行**可换行、长文本不截断**（浮层里没有"必须单行"的理由，
                 反而截断会藏住 叙事/仓位建议 的全文）；
                 宽度 `min(96vw,1120px)` **自适应屏宽**（原固定 720px 是为了"单行塞得下"，
                 现在既然可换行，就用足屏幕 —— 两列 grid（支撑/压制、过热/过冷）也更舒展）。 -->
            <MacroEnvCard full :macro="macro" :macro-err="macroErr" :temperature="temperature"
                          :stagflation="stagflation"
                          :flash-diag="flashDiag" :sizing="sizing" :sentiment="macroSentiment"
                          :futures-basis="macroFuturesBasis" :liquidity="macroLiquidity" />
            <!-- ★★ 2026-11-08（用户："央行储备（月频慢变量）也放进顶部宏观与环境的弹窗里"）：
                 ReserveCard 从盘前内联迁入浮层——宏观看深了顺手看慢变量背景；
                 组件自取数据（onMounted），不参与轮询，随浮层开合挂载。 -->
            <ReserveCard class="mt-3" />
          </div>
        </Teleport>
      </div>

      <!-- 情绪/市况模块（归并为一组）；★ 2026-09-25 用户反馈：顶栏一行放不下，
           「数据新鲜度」从独立项挪到本组**下方**（组内竖排）⇒ 顶栏少一个 item，
           挤换行的概率大幅下降；新鲜度改 10px 与市况副标题同级。 -->
      <div class="border-l border-border pl-3 flex flex-col gap-1">
        <div class="flex items-center gap-3">
        <div class="text-center">
          <div class="text-lg font-bold font-mono leading-none"
               :class="levelColor(temperature?.level || '')">{{ temperature?.temperature ?? '—' }}</div>
          <div class="text-[10px] text-muted mt-0.5">情绪·{{ temperature?.level || '—' }}</div>
        </div>
        <div class="w-px h-8 bg-border"></div>
        <div>
          <div class="text-xs font-semibold" :class="regimeClass">{{ regimeLabel }}</div>
          <div class="text-[10px] text-muted">市况</div>
        </div>
        <!-- ★ 2026-09-27 事件驱动信号（v0 展示项）：仅 E1/E2 触发时占位 ——
             稀有事件（21 年 298 天），平时不出现，避免顶栏常驻噪音。
             副标题「事件·仅提示」是**定位说明**（项目约定），防止被当买卖信号。 -->
        <template v-if="eventSignal && eventSignal.available && (eventSignal.e2_policy_surge || eventSignal.e1_capitulation)">
          <div class="w-px h-8 bg-border"></div>
          <div class="text-center" :title="eventTitle">
            <div class="text-xs font-semibold"
                 :class="eventSignal.e2_policy_surge ? 'text-red-400' : 'text-cyan-400'">
              {{ eventSignal.e2_policy_surge ? '政策脉冲' : '冰点' }}
            </div>
            <div class="text-[10px] text-muted">事件提示</div>
          </div>
        </template>
      </div>
      <!-- ★ 2026-09-25：原「数据新鲜度 · 截至 HH:MM」入口已**并入日期下方的系统状态行**
           （同一点、同一浮层）⇒ 此处删除，避免同一份状态在顶栏出现两次。 -->
    </div>
    </div>


</template>
<script setup>
import { computed, ref } from 'vue'
import { pctClass, signNum, hhmm, dirColor, levelColor, xqIndexUrl } from '../../composables/displayMeta'
import MacroEnvCard from './MacroEnvCard.vue'
import ReserveCard from './ReserveCard.vue'

const props = defineProps({
  selectedDate: { type: String, default: '' },
  dayList: { type: Array, default: () => [] },
  todayStr: { type: String, default: '' },
  // ★ 2026-11-29（用户：应用到个股盯盘页）：日期+系统状态列是工作台专属（日期驱动阶段
  //   切换、状态走 /system/status 三连请求）⇒ 其他页面 `show-date=false` 隐藏该列，
  //   顶栏只保留 指数/隔夜/宏观/情绪市况 这些全站通用的市场信息。
  showDate: { type: Boolean, default: true },
  overview: { type: Object, default: () => ({}) },
  globals: { type: Object, default: () => ({}) },
  macroOvernight: { type: Object, default: null },
  statusBrief: { type: Object, default: () => ({ summary: '', dbPct: null, memMb: null, memPct: null }) },
  statusHtml: { type: String, default: '' },
  statusTime: { type: String, default: '' },
  freshnessOk: { type: Boolean, default: true },
  macro: { type: Object, default: null },
  macroErr: { type: String, default: '' },
  temperature: { type: Object, default: null },
  stagflation: { type: Object, default: null },
  flashDiag: { type: Object, default: null },
  sizing: { type: Object, default: null },
  macroSentiment: { type: Object, default: null },
  macroFuturesBasis: { type: Object, default: null },
  macroLiquidity: { type: Object, default: null },
  regimeLabel: { type: String, default: '—' },
  eventSignal: { type: Object, default: null },
  eventTitle: { type: String, default: '' },
})
const emit = defineEmits(['update:selectedDate'])
const selectedDate = computed({
  get: () => props.selectedDate,
  set: (v) => emit('update:selectedDate', v),
})

// ── 浮层开合（纯 UI 态，自 Workbench 迁入） ──
const statusOpen = ref(false)
const macroOpen = ref(false)
const overnightOpen = ref(false)

// ── 顶栏专用派生（自 Workbench 原样迁移；数据经 props 注入） ──
const fmtNum = (v) => (v == null ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }))
const topIndices = computed(() => (props.overview.indices || []).slice(0, 4)
  .map(ix => ({ ...ix, href: xqIndexUrl(ix.prefix, ix.code) })))
// ★ 2026-11-29（用户："中国金龙、标普500、美元指数保留两位小数即可"）：
//   只影响显示精度；涨跌幅仍用后端原始价格算，不因四舍五入漂移。
const TOPBAR_TWO_DECIMAL = new Set(['cn_hxc', 'us_spx', 'dxy'])
const globalsRow = computed(() => {
  // ★★ 2026-11-29（用户要求）：外盘按「亚洲 / 资源 / 美股」三组重排，组间插分割线。
  //   具体点名：离岸USDCNH→离岸人民币并放到 A50 前；中国金龙放 A50 后；
  //   标普500 放纳指期货后。其余同组项保持原相对顺序。
  const defs = [
    // ── 亚洲 ──
    { key: 'usdcnh', label: '离岸人民币' },
    { key: 'a50', label: 'A50期货' },
    { key: 'cn_hxc', label: '中国金龙' },
    // ★★ 2026-11-15（用户："其中跳转雪球地址：恒生科技指数"）：外盘行原本整列纯文本、不可点。
    //   ★ 2026-11-28：原先这里硬编码完整 URL（当时 `xqIndexUrl` 不支持 hk），
    //   现已给 `xqIndexUrl` 加 `hk` 支持 ⇒ 改走 helper，消除全站最后一处硬编码雪球地址。
    //   其余外盘项没有给地址 ⇒ 保持纯文本（宁可不给链接，也不猜代码指错标的）。
    { key: 'hstech', label: '恒生科技', href: xqIndexUrl('hk', 'HSTECH') },
    // ★ 2026-11-04（用户："少了个日经225，想把韩国指数也加上去"）：
    //   两项都由**东财现货指数**提供（新浪的 `hf_NK` 是日经**期货**，且服务器 IP 被新浪封）。
    //   ⚠️ 标签写「日经225」「韩国KOSPI」**不带"期货"**——数据口径是现货，别让人误读。
    { key: 'nikkei', label: '日经225' },
    { key: 'kospi', label: '韩国KOSPI' },
    { divider: true },
    // ── 资源（油 + 金，通胀/避险锚相邻）──
    { key: 'brent', label: '布伦特' },
    // ★ 2026-11-04（用户："这个黄金替换现有的黄金，也发出来，位置在布伦特后面"）：
    //   ⚠️ 数据是东财 `122.XAU`（伦敦金**现货**），不是原来的 COMEX 期货 —— 见后端注释。
    { key: 'gold', label: '黄金' },
    { divider: true },
    // ── 美股 ──
    { key: 'nasdaq', label: '纳指期货' },
    // ★ 2026-09-25（用户需求「中概/美股现货」）：标普500=美股大盘现货。
    //   ⚠️ 道指/纳指**现货**不进顶栏：与已有的纳指**期货**重复度高，且隔夜块
    //   （按 |变化| 自动排序取前 2）会在"变化大时"自动冒出来 ——
    //   那才是隔夜信息的正确用法（常驻的是"最相关的少数"，异常的自动冒头）。
    { key: 'us_spx', label: '标普500' },
    { key: 'us10y', label: '美债10Y' },
    { key: 'dxy', label: '美元指数' },
  ]
  return defs.map(({ key, label, href, divider }) => {
    if (divider) return { divider: true }
    const v = props.globals[key] || {}
    const raw = v.price
    const price = (raw != null && TOPBAR_TWO_DECIMAL.has(key)) ? Number(raw).toFixed(2) : raw
    const prev = v.prev_close
    const pct = (raw && prev) ? (raw / prev - 1) * 100 : null
    return { key, label, href: href || '', price: price ?? null, pct }
  })
})
const overnightItems = computed(() => (props.macroOvernight?.items || []))
const overnightBaseLabel = computed(() => {
  const t = props.macroOvernight?.base_time
  return t ? `从${String(t).slice(5, 16).replace('T', ' ')}` : ''
})
const overnightTitle = computed(() => {
  const it = overnightItems.value
  const t = props.macroOvernight?.base_time
  const base = t ? String(t).slice(5, 16).replace('T', ' ') : '—'
  const head = `自上次 A 股收盘（${base}）以来外盘累计变化：`
  const body = it.length
    ? it.map(x => `${x.label} ${signNum(x.pct)}%`).join('\n')
    : (props.macroOvernight?.note || '暂无数据')
  return `${head}\n${body}\n（仅用于解释开盘与风控；其预测力已被实证否定，不作为交易信号）`
})
const memWarn = computed(() => (props.statusBrief?.memPct || 0) >= 75)
const statusTitle = computed(() => {
  const b = props.statusBrief || {}
  const parts = []
  if (b.summary) parts.push(`数据源新鲜：${b.summary}`)
  if (b.dbPct != null) parts.push(`库体积占用 ${b.dbPct}%`)
  if (b.memMb != null) parts.push(`进程内存 ${b.memMb}MB（${b.memPct ?? '—'}%）`)
  if (props.statusTime) parts.push(`状态截至 ${props.statusTime}`)
  return (parts.length ? parts.join('\n') : '系统状态') + '\n（点击看完整明细）'
})
const regimeClass = computed(() => ({
  '进攻': 'text-red-400', '震荡': 'text-amber-300',
  '震荡偏空（阴跌）': 'text-amber-400', '防御': 'text-emerald-400',
}[props.regimeLabel] || 'text-muted'))
const macroTip = computed(() => {
  const d = props.macro?.direction
  if (!d) return '宏观方向（未加载）—— 点击展开完整「宏观与环境」卡'
  const lock = props.macro?.locked
    ? `（今日锁定 · ${hhmm(props.macro.generated_at)}）` : '（实时口径）'
  return `宏观方向 · ${d.level || '—'} ${d.score ?? '—'}${lock}\n${d.advisory || ''}`
    + '\n（点击展开：快讯诊断 / 支撑因素 / 压制因素 / 过热项 / 过冷项）'
})
</script>
