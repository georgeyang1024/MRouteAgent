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
// A closed provider's models are not selectable here (the model settings
// page still lists them), and a saved pin to one falls back to an order.
const selectable = computed(() => models.value.filter((m) => m.provider_enabled))
const error = ref('')
const saved = ref(false)

async function load() {
  try {
    const [s, ms] = await Promise.all([api.get('/settings'), api.get('/models')])
    models.value = ms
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
      switches: Object.fromEntries(SWITCHES.map(([key]) => [key, switches[key] !== false])),
    }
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
    const [kind, value] = f.model.split(':')
    await api.put('/settings', {
      integration_enabled: f.integration_enabled,
      integration_model_id: kind === 'model' ? Number(value) : 0,
      ...(kind === 'auto' ? { integration_model_sort: value } : {}),
      integration_max_steps: Number(f.integration_max_steps),
      integration_timeout_s: Number(f.integration_timeout_s),
      integration_compaction_threshold: Number(f.compaction_pct) / 100,
      integration_switches: f.switches,
    })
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
      <span>{{ t('integrations.model') }}</span>
      <UiSelect
        v-model="form.model"
        :options="[
          ...SORTS.map((order) => ({ value: 'auto:' + order, label: t('settings.' + SORT_LABELS[order]) })),
          ...selectable.map((m) => ({ value: 'model:' + m.id, label: t('integrations.pinned', { model: m.label || m.model }) })),
        ]"
      />
      <p class="hint">{{ t('integrations.modelHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.stepsChat') }}</span>
      <input v-model="form.integration_max_steps" type="number" min="0" required />
      <p class="hint">{{ t('settings.stepsChatHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.chatTimeout') }}</span>
      <input v-model="form.integration_timeout_s" type="number" min="0" required />
      <p class="hint">{{ t('settings.chatTimeoutHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.compaction') }}</span>
      <div class="row">
        <input v-model.number="form.compaction_pct" type="range" min="20" max="95" step="1" style="flex: 1" />
        <output>{{ form.compaction_pct }}%</output>
      </div>
      <p class="hint">{{ t('settings.compactionIntegrationHint') }}</p>
    </label>
    <p style="margin: 8px 0 4px"><strong>{{ t('integrations.switches') }}</strong></p>
    <p class="hint" style="margin-top: 0">{{ t('integrations.switchesHint') }}</p>
    <template v-for="[key, label] in SWITCHES" :key="key">
      <label class="row"><input v-model="form.switches[key]" type="checkbox" /> {{ t('chat.' + label) }}</label>
      <p class="hint">{{ t('chat.' + label + 'Hint') }}</p>
    </template>
    <div class="row" style="margin-top: 10px">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
    </div>
  </form>
</template>
