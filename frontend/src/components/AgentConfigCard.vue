<script setup>
// 实际配置卡（ADR 0116 §6）：Agent 定义的项平铺，走系统配置的项和工具清单
// 折成一行，点开才展开。新建对话、会话设置与新建任务三个弹窗共用；
// 行合成与折叠是 agentForm 的纯函数，node --test 直接测。
import { computed, ref, watch } from 'vue'
import { t } from '../i18n'
import { agentCardRows, foldConfigRows } from '../agentForm'

const props = defineProps({ config: Object }) // GET /agents/{名}?slot= 的 config 字段

const restOpen = ref(false)
watch(() => props.config, () => { restOpen.value = false })

const rows = computed(() => agentCardRows(props.config, {
  keyLabel: (key) => t('agentKeys.' + key),
  modelNone: t('chat.agentModelNone'),
  modelRandom: t('chat.agentModelRandom'),
  autoOrder: (mode) => t('chat.autoOrder_' + mode),
  noLimit: t('chat.agentNoLimit'),
  on: t('chat.agentOn'),
  off: t('chat.agentOff'),
  emptyList: t('chat.agentEmptyList'),
}))
const fold = computed(() => foldConfigRows(rows.value, props.config))

function restText(rest) {
  if (!rest) return ''
  const page = rest.page || t('chat.agentSourceSys')
  return rest.tools === null || rest.tools === undefined
    ? t('chat.agentRest', { n: rest.count, page })
    : t('chat.agentRestWithTools', { n: rest.count, page, tools: rest.tools })
}
</script>

<template>
  <div v-if="fold.rows.length || fold.rest" class="agent-config-card">
    <div v-for="r in fold.rows" :key="r.key" class="kv-row" :class="{ off: !r.active }">
      <span class="kv-key">{{ r.label }}</span>
      <span class="kv-val">{{ r.value }}</span>
      <span v-if="!r.active" class="clamp-mark" :title="t('agentSettings.scenarioNotApplicable')">⚠</span>
      <span class="src" :class="r.source">{{ r.source === 'agent' ? t('chat.agentSourceAgent') : t('chat.agentSourceSys') }}</span>
    </div>
    <template v-if="fold.rest">
      <button type="button" class="kv-row rest-row" :aria-expanded="restOpen" @click="restOpen = !restOpen">
        <span class="kv-key">{{ restOpen ? '▾' : '▸' }} {{ t('chat.agentRestRows', { n: fold.rest.count }) }}</span>
        <span class="kv-val">{{ restText(fold.rest) }}</span>
        <span class="src sys">{{ t('chat.agentSourceSys') }}</span>
      </button>
      <template v-if="restOpen">
        <div v-for="r in fold.rest.rows" :key="r.key" class="kv-row" :class="{ off: !r.active }">
          <span class="kv-key">{{ r.label }}</span><span class="kv-val">{{ r.value }}</span>
          <span v-if="!r.active" class="clamp-mark" :title="t('agentSettings.scenarioNotApplicable')">⚠</span>
          <span class="src sys">{{ t('chat.agentSourceSys') }}</span>
        </div>
      </template>
    </template>
  </div>
</template>
