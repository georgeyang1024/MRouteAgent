<script setup>
// The integration settings (ADR 0057, 0058): the switch and what every
// integration session runs under — one set for all sources, taking effect on
// their next turn. The working directory is fixed (<data dir>/integrations).
// The switches are the new-chat dialog's, in its order and with its words,
// without the image switch (images are not taken in) and the three project
// ones (always off); the model choice has no "last used", which is picked once
// when a chat is created. Its "random" is an order: every turn draws afresh
// (ADR 0033), unlike a chat's, which draws once and pins.
import { computed, onMounted, ref, watch } from 'vue'
import { api, integrationsOn } from '../api'
import { t } from '../i18n'
import { coveredName, isCovered, modelChoice, slotAgentOptions } from '../slotAgent'
import UiSelect from '../components/UiSelect.vue'

const SORTS = ['random', 'low', 'high', 'usage', 'delivery', 'speed']
const SORT_LABELS = { random: 'autoRandomEachTurn', low: 'autoSortLowFirst', high: 'autoSortHighFirst', usage: 'autoSortUsage',
                      delivery: 'autoSortDelivery', speed: 'autoSortSpeed' }
// The switch keys and the new-chat dialog's labels and hints they share.
const SWITCHES = [
  ['modify_exec', 'modifyExecSwitch'], ['bash_bg', 'bashBgSwitch'], ['memory', 'memorySwitch'],
  ['schedules', 'schedulesSwitch'], ['tasks', 'tasksSwitch'], ['system_instructions', 'systemInstructionsSwitch'],
  ['system_mcp', 'systemMcpSwitch'], ['system', 'systemSwitch'],
]

const form = ref(null)
const models = ref([])
// 接入选的 agent：列表来自固定工作目录 <数据目录>/integrations，配置详情按 slot=integration 取
const agentCwd = ref('')
const agentItems = ref([])
const agentInfo = ref(null)
const agentOptions = computed(() => slotAgentOptions(agentItems.value, {
  main: t('chat.agentMain'), project: t('chat.agentSrcProject'), system: t('chat.agentSrcSystem'),
  remote: t('chat.agentSrcRemote'),
}))
const chosenAgent = computed(() => agentOptions.value.find((a) => a.name === (form.value?.agent || '')))
const agentError = computed(() => {
  if (!chosenAgent.value?.name) return ''
  if (!chosenAgent.value.ok) return chosenAgent.value.description || t('chat.agentInvalid')
  const status = agentInfo.value?.brief?.status
  return status && status !== 'ok' ? (agentInfo.value.brief.error || t('chat.agentInvalid')) : ''
})
const agentWarnings = computed(() => agentInfo.value?.config?.warnings || [])
const covered = (key) => isCovered(agentInfo.value?.config, key)
const coveredTitle = () => t('integrations.agentCovered', {
  name: coveredName(agentInfo.value?.brief, t('chat.agentMain')),
})
// A closed provider's models are not selectable here (the model settings
// page still lists them), and a saved pin to one falls back to an order.
const selectable = computed(() => models.value.filter((m) => m.provider_enabled))
const error = ref('')
const saved = ref(false)

// agent 定义了的项在这一页只读：显示它的实际取值，不再拿系统设置覆盖显示。
function showAgentConfig() {
  const cfg = agentInfo.value?.config
  if (!cfg) return
  const keys = cfg.keys || {}
  const choice = modelChoice(keys.model?.value, models.value)
  if (choice) form.value.model = choice
  for (const [key, field] of [['max_steps', 'integration_max_steps'], ['timeout_s', 'integration_timeout_s']]) {
    if (isCovered(cfg, key)) form.value[field] = keys[key].value
  }
  if (isCovered(cfg, 'compaction_threshold')) {
    form.value.compaction_pct = Math.min(95, Math.max(20, Math.round(keys.compaction_threshold.value * 100) || 20))
  }
  for (const [key] of SWITCHES) {
    if (isCovered(cfg, key)) form.value.switches[key] = !!keys[key].value
  }
}

async function loadAgentConfig() {
  agentInfo.value = null
  const name = form.value?.agent || ''
  if (!name) return
  try {
    agentInfo.value = await api.get(`/agents/${encodeURIComponent(name)}?` +
      `cwd=${encodeURIComponent(agentCwd.value)}&slot=integration`)
    showAgentConfig()
  } catch (e) {
    agentInfo.value = { brief: { name, status: 'error', error: e.message }, config: null }
  }
}

async function load() {
  try {
    const s = await api.get('/settings')
    agentCwd.value = String(s.integration_agent_cwd || '')
    const [ms, ags] = await Promise.all([
      api.get('/models'), api.get('/agents?cwd=' + encodeURIComponent(agentCwd.value)),
    ])
    models.value = ms
    agentItems.value = ags.items || []
    const pinned = Number(s.integration_model_id) || 0
    const switches = s.integration_switches || {}
    form.value = {
      integration_enabled: !!s.integration_enabled,
      model: pinned > 0 && ms.some((m) => m.id === pinned && m.provider_enabled) ? 'model:' + pinned : 'auto:' + (s.integration_model_sort || 'high'),
      integration_max_steps: s.integration_max_steps,
      integration_timeout_s: s.integration_timeout_s,
      // The compaction threshold of every integration session, as the slider's percent (ADR 0059);
      // 默认 20%。
      compaction_pct: Math.min(95, Math.max(20, Math.round(Number(s.integration_compaction_threshold ?? 0.2) * 100) || 20)),
      agent: s.integration_agent || '',
      switches: Object.fromEntries(SWITCHES.map(([key]) => [key, switches[key] !== false])),
    }
    await loadAgentConfig()
  } catch (e) {
    error.value = e.message
  }
}
onMounted(load)

// The master switch shows or hides the Integrations nav tab the moment it is
// flipped (and on every load/save, which reads the value back from the server).
watch(() => form.value?.integration_enabled, (on) => {
  if (on !== undefined) integrationsOn.value = !!on
})

async function save() {
  try {
    const f = form.value
    const body = {
      integration_enabled: f.integration_enabled,
      integration_agent: f.agent || '',
      // agent 定义了的项不回写系统设置：那一页的系统值仍是别处的主 agent 在用
      integration_switches: Object.fromEntries(SWITCHES.filter(([key]) => !covered(key))
        .map(([key]) => [key, f.switches[key]])),
    }
    if (!covered('model')) {
      const [kind, value] = f.model.split(':')
      body.integration_model_id = kind === 'model' ? Number(value) : 0
      if (kind === 'auto') body.integration_model_sort = value
    }
    if (!covered('max_steps')) body.integration_max_steps = Number(f.integration_max_steps)
    if (!covered('timeout_s')) body.integration_timeout_s = Number(f.integration_timeout_s)
    if (!covered('compaction_threshold')) body.integration_compaction_threshold = Number(f.compaction_pct) / 100
    await api.put('/settings', body)
    error.value = ''
    saved.value = true
    setTimeout(() => (saved.value = false), 2000)
    load()
  } catch (e) {
    error.value = e.message
  }
}
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <form v-if="form" class="card" @submit.prevent="save">
    <h2>{{ t('integrations.settings') }}</h2>
    <p class="hint">{{ t('integrations.settingsHint') }}</p>
    <label class="row"><input v-model="form.integration_enabled" type="checkbox" /> <strong>{{ t('integrations.enabled') }}</strong></label>
    <p class="hint">{{ t('integrations.enabledHint') }}</p>
    <p class="hint">{{ t('integrations.rootHint') }}</p>
    <label class="field" style="max-width: 480px">
      <span>{{ t('integrations.agent') }}</span>
      <select v-model="form.agent" @change="loadAgentConfig">
        <option v-for="a in agentOptions" :key="a.name" :value="a.name">
          {{ a.icon }} {{ a.label }}<template v-if="a.name"> · {{ a.sourceLabel }}</template>
        </option>
      </select>
      <p v-if="agentError" class="error-text">{{ t('integrations.agentBroken', { name: chosenAgent.label, error: agentError }) }}</p>
      <p v-for="(w, i) in agentWarnings" :key="i" class="warn-text small">⚠ {{ w }}</p>
      <p class="hint">{{ t('integrations.agentHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('integrations.model') }} <span v-if="covered('model')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
      <UiSelect
        v-model="form.model"
        :disabled="covered('model')"
        :options="[
          ...SORTS.map((order) => ({ value: 'auto:' + order, label: t('settings.' + SORT_LABELS[order]) })),
          ...selectable.map((m) => ({ value: 'model:' + m.id, label: t('integrations.pinned', { model: m.label || m.model }) })),
        ]"
      />
      <p class="hint">{{ t('integrations.modelHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.stepsChat') }} <span v-if="covered('max_steps')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
      <input v-model="form.integration_max_steps" type="number" min="0" :disabled="covered('max_steps')" required />
      <p class="hint">{{ t('settings.stepsChatHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.chatTimeout') }} <span v-if="covered('timeout_s')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
      <input v-model="form.integration_timeout_s" type="number" min="0" :disabled="covered('timeout_s')" required />
      <p class="hint">{{ t('settings.chatTimeoutHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.compaction') }} <span v-if="covered('compaction_threshold')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
      <div class="row">
        <input v-model.number="form.compaction_pct" type="range" min="20" max="95" step="1" style="flex: 1" :disabled="covered('compaction_threshold')" />
        <output>{{ form.compaction_pct }}%</output>
      </div>
      <p class="hint">{{ t('settings.compactionIntegrationHint') }}</p>
    </label>
    <p style="margin: 8px 0 4px"><strong>{{ t('integrations.switches') }}</strong></p>
    <p class="hint" style="margin-top: 0">{{ t('integrations.switchesHint') }}</p>
    <template v-for="[key, label] in SWITCHES" :key="key">
      <label class="row"><input v-model="form.switches[key]" type="checkbox" :disabled="covered(key)" /> {{ t('chat.' + label) }}<span v-if="covered(key)" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></label>
      <p class="hint">{{ t('chat.' + label + 'Hint') }}</p>
    </template>
    <div class="row" style="margin-top: 10px">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
    </div>
  </form>
</template>
