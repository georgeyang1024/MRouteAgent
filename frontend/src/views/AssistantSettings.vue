<script setup>
// The assistant settings (ADR 0073, 0084, 0104): the resident sentinel's switch,
// its two mode paragraphs and its idle-inspection contents, the ways it may
// wake, its outbound allowlist and its session's own switches. Only the panel
// can change any of this: no model tool can. The session-level switches go
// through the ordinary session endpoint, so they need the session to exist —
// one button creates it now.
import { computed, onMounted, ref, watch } from 'vue'
import UiSelect from '../components/UiSelect.vue'
import { api, assistantOn } from '../api'
import { t } from '../i18n'
import { copyText } from '../clipboard'
import { coveredName, isCovered, modelChoice, slotAgentOptions } from '../slotAgent'

// The server's cap on the inspection list (assistant.INSPECTION_ITEMS_MAX).
const INSPECTION_MAX = 20
const SORTS = ['random', 'low', 'high', 'usage', 'delivery', 'speed']
const SORT_LABELS = { random: 'settings.autoRandomEachTurn', low: 'settings.autoSortLowFirst', high: 'settings.autoSortHighFirst',
                      usage: 'settings.autoSortUsage', delivery: 'settings.autoSortDelivery', speed: 'settings.autoSortSpeed' }
// The session switches shown here, in the new-chat dialog's order (ADR 0058),
// without the three project ones: the assistant directory holds no project.
const SWITCHES = [
  ['modify_exec', 'sessionModifyExec'], ['bash_bg', 'sessionBashBg'], ['memory', 'sessionMemory'],
  ['vision', 'sessionVision'], ['schedules', 'sessionSchedules'], ['tasks', 'sessionTasks'],
  ['system_instructions', 'sessionSystemInstructions'], ['system_mcp', 'sessionSystemMcp'],
  ['system', 'sessionSystem'], ['skills', 'sessionSkills'],
]

const form = ref(null)
const models = ref([])
// 值守选的 agent：列表来自固定工作目录 <数据目录>/assistant，详情按 slot=assistant 取
const agentCwd = ref('')
const agentItems = ref([])
const agentInfo = ref(null)
const agentOptions = computed(() => slotAgentOptions(agentItems.value, {
  main: t('chat.agentMain'), project: t('chat.agentSrcProject'), system: t('chat.agentSrcSystem'),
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
const coveredTitle = () => t('assistants.agentCovered', {
  name: coveredName(agentInfo.value?.brief, t('chat.agentMain')),
})
// 选了 agent 的会话不接受会话级单次调整（会话接口已有的锁）：整块只读
const sessionLocked = computed(() => !!form.value?.agent)
// A closed provider's models are not selectable here (the model settings
// page still lists them), and a saved pin to one falls back to an order.
const selectable = computed(() => models.value.filter((m) => m.provider_enabled))
const error = ref('')
// The server validates the three texts as one save. Its Chinese error names
// the offending field; show it under that field as well as at the top, and
// keep whatever the user typed so nothing has to be written again.
const fieldErrors = ref({})
const saved = ref(false)
// the two webhook addresses (ADR 0104): instructions, and events
const addresses = [
  { key: 'instructions', label: 'assistants.webhookInstructions', url: window.location.origin + '/api/assistants/webhook' },
  { key: 'events', label: 'assistants.webhookEvents', url: window.location.origin + '/api/assistants/events' },
]
const copied = ref('')
const session = ref(null) // the assistant session's own switches, when it exists
const sessionError = ref('')
const creating = ref(false)

// The idle-inspection contents (ADR 0104): each patrol sends every ticked one
// as its own turn, in this order. `key` only keeps the v-for rows stable while
// items are moved; it never reaches the server.
let inspectionKey = 0
const inspectionItem = (text, enabled = true, days = [], interval_s = 1800) => (
  { key: ++inspectionKey, text, enabled, days: [...days], interval_s: Number(interval_s) })
// Per-item weekdays: ISO 1 = Monday … 7 = Sunday; empty = every day.
const DAYS = [1, 2, 3, 4, 5, 6, 7]
function toggleItemDay(item, d) {
  const days = item.days.filter((x) => x !== d)
  if (days.length === item.days.length) days.push(d)
  item.days = days.sort((a, b) => a - b)
  clearError('inspection')
}
const itemSchedule = (item) => t(item.days.length
  ? 'assistants.itemScheduleDays'
  : 'assistants.itemScheduleEvery', {
  days: item.days.map((d) => t('assistants.day' + d)).join('、'),
  minutes: Math.round(item.interval_s / 60),
})
const sameDays = (a, b) => a.length === b.length && a.every((d, i) => d === b[i])
function setItemDays(item, days) {
  item.days = [...days]
  clearError('inspection')
}
function addInspection() {
  form.value.inspection_items.push(inspectionItem(''))
  clearError('inspection')
}
function removeInspection(i) {
  form.value.inspection_items.splice(i, 1)
  clearError('inspection')
}
function moveInspection(i, by) {
  const list = form.value.inspection_items
  const [item] = list.splice(i, 1)
  list.splice(i + by, 0, item)
  clearError('inspection')
}
function restoreInspection() {
  form.value.inspection_items = [inspectionItem(form.value.inspection_template)]
  clearError('inspection')
}
// The server names the offending item from 1 (assistant.py); mark that one.
const badInspection = computed(() => {
  const m = /assistant_inspection_items item (\d+)/.exec(fieldErrors.value.inspection || '')
  return m ? Number(m[1]) - 1 : -1
})

const pct = (value) => Math.min(95, Math.max(20, Math.round(Number(value ?? 0.2) * 100) || 20))

// The active-window bounds are picked from 24-hour dropdowns: the native time
// input follows the browser locale and shows an 上午/下午 picker instead.
const HOURS = Array.from({ length: 24 }, (_, h) => String(h).padStart(2, '0'))
const MINUTES = Array.from({ length: 60 }, (_, m) => String(m).padStart(2, '0'))
// A bound is 'HH' + ':' + 'MM'; blank means all day (assistant.py), so picking
// 全天 in the start dropdown clears both bounds and mutes the rest of the row.
const bound = (key, part) => computed({
  get: () => {
    const v = form.value?.[key] || ''
    return part === 'h' ? v.slice(0, 2) : v.slice(3, 5) || '00'
  },
  set: (v) => {
    if (!form.value) return
    if (part === 'h' && !v) {
      form.value[key] = ''
      form.value[key === 'active_start' ? 'active_end' : 'active_start'] = ''
    } else if (part === 'h') {
      form.value[key] = v + ':' + ((form.value[key] || '').slice(3, 5) || '00')
    } else if (form.value[key]) {
      form.value[key] = form.value[key].slice(0, 2) + ':' + v
    }
  },
})
const startHour = bound('active_start', 'h')
const startMin = bound('active_start', 'm')
const endHour = bound('active_end', 'h')
const endMin = bound('active_end', 'm')

// agent 定义了的项显示它在值守位置的实际配置；没定义的项仍显示会话/系统当前值。
function showAgentConfig() {
  const cfg = agentInfo.value?.config
  if (!cfg) return
  const keys = cfg.keys || {}
  const choice = modelChoice(keys.model?.value, models.value)
  if (choice) form.value.model = choice
  if (!session.value) return
  for (const key of ['max_steps', 'timeout_s']) {
    if (isCovered(cfg, key)) session.value[key] = keys[key].value
  }
  if (isCovered(cfg, 'compaction_threshold')) {
    session.value.compaction_pct = pct(keys.compaction_threshold.value)
  }
  for (const [key] of SWITCHES) {
    if (isCovered(cfg, key)) session.value[key] = !!keys[key].value
  }
}

async function loadAgentConfig() {
  agentInfo.value = null
  const name = form.value?.agent || ''
  if (!name) return
  try {
    agentInfo.value = await api.get(`/agents/${encodeURIComponent(name)}?` +
      `cwd=${encodeURIComponent(agentCwd.value)}&slot=assistant`)
    showAgentConfig()
  } catch (e) {
    agentInfo.value = { brief: { name, status: 'error', error: e.message }, config: null }
  }
}

async function load() {
  try {
    const s = await api.get('/assistant')
    agentCwd.value = String(s.agent_cwd || '')
    const [ms, ags] = await Promise.all([
      api.get('/models'), api.get('/agents?cwd=' + encodeURIComponent(agentCwd.value)),
    ])
    models.value = ms
    agentItems.value = ags.items || []
    const pinned = Number(s.model_id) || 0
    form.value = {
      enabled: !!s.enabled,
      agent: s.agent || '',
      idle_mode: String(s.idle_mode || ''),
      idle_mode_template: String(s.idle_mode_template || ''),
      input_mode: String(s.input_mode || ''),
      input_mode_template: String(s.input_mode_template || ''),
      inspection_items: (Array.isArray(s.inspection_items) ? s.inspection_items : [])
        .map((e) => inspectionItem(String(e.text || ''), e.enabled !== false,
          (Array.isArray(e.days) ? e.days : []).map(Number), Number(e.interval_s) || 1800)),
      inspection_template: String(s.inspection_template || ''),
      active_start: String(s.active_start || ''),
      active_end: String(s.active_end || ''),
      debounce_s: Number(s.debounce_s),
      instruction_max: Number(s.instruction_max),
      event_max: Number(s.event_max),
      model: pinned > 0 && ms.some((m) => m.id === pinned && m.provider_enabled) ? 'model:' + pinned : 'auto:' + (s.model_sort || 'random'),
      outbound: (s.outbound || []).map((e) => ({ ...e })),
      session_id: s.session_id || '',
      queue_length: Number(s.queue_length || 0),
      in_window: !!s.in_window,
    }
    error.value = ''
    await loadSession()
    await loadConversations()
    await loadAgentConfig()
  } catch (e) {
    error.value = e.message
  }
}

// The allowlist candidates are the integration conversations: the panel lists
// them with a tick per row. The integrations being off (or empty) leaves the
// card out — without them the assistant has nowhere to send to anyway.
const conversations = ref([])
const outboundOff = ref(false)
async function loadConversations() {
  outboundOff.value = false
  conversations.value = []
  try {
    const out = await api.get('/integrations/sessions?limit=200')
    conversations.value = (out.items || []).filter((row) => row.current)
  } catch {
    outboundOff.value = true
  }
}

async function loadSession() {
  session.value = null
  sessionError.value = ''
  if (!form.value?.session_id) return
  try {
    const s = await api.get('/sessions/' + form.value.session_id)
    const o = s.options || {}
    session.value = {
      ...Object.fromEntries(SWITCHES.map(([key]) => [key, o[key] !== false && !(key === 'vision' && o[key] !== true)])),
      max_steps: o.max_steps ?? null,
      timeout_s: o.timeout_s ?? null,
      compaction_pct: pct(o.compaction_threshold),
    }
  } catch (e) {
    sessionError.value = e.message
  }
}

async function createSession() {
  creating.value = true
  try {
    await api.post('/assistant/session')
    await load()
  } catch (e) {
    sessionError.value = e.message
  } finally {
    creating.value = false
  }
}

// The session switches save through the ordinary session endpoint, one field
// set at a time is not needed: the dialog sends the whole draft (ADR 0025).
async function saveSession() {
  // 选了 agent 的会话由 agent 装配，会话级开关与单次限额一律不接受修改
  if (!session.value || sessionLocked.value) return
  try {
    await api.put('/sessions/' + form.value.session_id, {
      ...Object.fromEntries(SWITCHES.map(([key]) => [key, session.value[key]])),
      max_steps: session.value.max_steps,
      timeout_s: session.value.timeout_s,
      compaction_threshold: session.value.compaction_pct / 100,
    })
    sessionError.value = ''
  } catch (e) {
    sessionError.value = e.message
  }
}

// The master switch shows or hides the Assistant nav tab the moment it is
// flipped (and on every load/save, which reads the value back from the server).
watch(() => form.value?.enabled, (on) => {
  if (on !== undefined) assistantOn.value = !!on
})

const inList = (row) => form.value?.outbound.some((e) => e.source === row.source && e.conversation === row.conversation)
const isAlert = (row) => {
  const e = form.value?.outbound.find((e) => e.source === row.source && e.conversation === row.conversation)
  return !!e?.alert
}
function setInList(row, on) {
  const list = form.value.outbound
  const i = list.findIndex((e) => e.source === row.source && e.conversation === row.conversation)
  if (on && i < 0) list.push({ source: row.source, conversation: row.conversation, alert: false })
  if (!on && i >= 0) list.splice(i, 1)
}
function setAlert(row, on) {
  const e = form.value.outbound.find((e) => e.source === row.source && e.conversation === row.conversation)
  if (e) e.alert = on
}

async function copyAddress(a) {
  if (await copyText(a.url)) {
    copied.value = a.key
    setTimeout(() => (copied.value = ''), 2000)
  }
}

const errorField = (message) => {
  const text = String(message || '')
  if (/inspection_items|巡检内容/i.test(text)) return 'inspection'
  if (/idle_mode|闲置巡检/i.test(text)) return 'idle_mode'
  if (/input_mode|输入任务/i.test(text)) return 'input_mode'
  return ''
}

function clearError(key) {
  error.value = ''
  if (key) fieldErrors.value[key] = ''
}

async function save() { // the prompt preview lives on the assistant page now (ADR 0083)
  error.value = ''
  fieldErrors.value = {}
  try {
    const f = form.value
    const [kind, value] = f.model.split(':')
    await api.put('/assistant', {
      assistant_enabled: f.enabled,
      assistant_agent: f.agent || '',
      assistant_idle_mode: f.idle_mode,
      assistant_input_mode: f.input_mode,
      assistant_inspection_items: f.inspection_items.map((e) => ({
        text: e.text, enabled: e.enabled, days: e.days, interval_s: Number(e.interval_s),
      })),
      assistant_active_start: f.active_start,
      assistant_active_end: f.active_end,
      assistant_debounce_s: Number(f.debounce_s),
      assistant_instruction_max: Number(f.instruction_max),
      assistant_event_max: Number(f.event_max),
      ...(covered('model') ? {} : {
        assistant_model_id: kind === 'model' ? Number(value) : 0,
        ...(kind === 'auto' ? { assistant_model_sort: value } : {}),
      }),
      assistant_outbound: f.outbound,
    })
    error.value = ''
    saved.value = true
    setTimeout(() => (saved.value = false), 2000)
    await saveSession()
    load()
  } catch (e) {
    error.value = e.message
    const key = errorField(e.message)
    if (key) fieldErrors.value[key] = e.message
  }
}
onMounted(load)
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <form v-if="form" class="card" @submit.prevent="save">
    <h2>{{ t('assistants.settings') }}</h2>
    <p class="hint">{{ t('assistants.settingsHint') }}</p>
    <label class="row"><input v-model="form.enabled" type="checkbox" /> <strong>{{ t('assistants.enabled') }}</strong></label>
    <p class="hint">{{ t('assistants.enabledHint') }}</p>
    <label class="field" style="max-width: 480px">
      <span>{{ t('assistants.agent') }}</span>
      <select v-model="form.agent" @change="loadAgentConfig">
        <option v-for="a in agentOptions" :key="a.name" :value="a.name">
          {{ a.icon }} {{ a.label }}<template v-if="a.name"> · {{ a.sourceLabel }}</template>
        </option>
      </select>
      <p v-if="agentError" class="error-text">{{ t('integrations.agentBroken', { name: chosenAgent.label, error: agentError }) }}</p>
      <p v-for="(w, i) in agentWarnings" :key="i" class="warn-text small">⚠ {{ w }}</p>
      <p class="hint">{{ t('assistants.agentHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('assistants.model') }} <span v-if="covered('model')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
      <UiSelect
        v-model="form.model"
        :disabled="covered('model')"
        :options="[
          ...SORTS.map((order) => ({ value: 'auto:' + order, label: t(SORT_LABELS[order]) })),
          ...selectable.map((m) => ({ value: 'model:' + m.id, label: t('integrations.pinned', { model: m.label || m.model }) })),
        ]"
      />
      <p class="hint">{{ t('assistants.modelHint') }}</p>
    </label>
    <!-- the per-message limits of the sentinel session, saved with the session's switches -->
    <template v-if="session">
      <label class="field" style="max-width: 480px">
        <span>{{ t('settings.stepsChat') }} <span v-if="covered('max_steps')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
        <input v-model="session.max_steps" type="number" min="0" :placeholder="t('tasks.followDefaultPlaceholder')" :disabled="sessionLocked" />
        <p class="hint">{{ t('settings.stepsChatHint') }}</p>
      </label>
      <label class="field" style="max-width: 480px">
        <span>{{ t('settings.chatTimeout') }} <span v-if="covered('timeout_s')" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></span>
        <input v-model="session.timeout_s" type="number" min="0" step="any" :placeholder="t('tasks.followDefaultPlaceholder')" :disabled="sessionLocked" />
        <p class="hint">{{ t('settings.chatTimeoutHint') }}</p>
      </label>
    </template>
    <p v-else-if="!form.session_id" class="hint">{{ t('assistants.limitsNeedSession') }}</p>

    <div class="field" style="max-width: 640px">
      <div class="inspection-title-row"><strong>{{ t('assistants.inspectionTitle') }}</strong>
        <span class="inspection-count">{{ form.inspection_items.length }} / {{ INSPECTION_MAX }}</span>
        <span class="spacer"></span>
        <button type="button" class="link" :disabled="form.inspection_items.length >= INSPECTION_MAX" @click="addInspection">{{ t('assistants.inspectionAdd') }}</button>
        <button type="button" class="link" style="margin-left: 12px" @click="restoreInspection">{{ t('common.restore') }}</button></div>
      <div v-if="form.inspection_items.length" class="inspection-list">
        <section v-for="(item, i) in form.inspection_items" :key="item.key" class="inspection-item"
                 :class="{ off: !item.enabled, invalid: badInspection === i }">
          <header class="inspection-item-head">
            <!-- the item's own on/off switch: off skips it at patrol and locks its text -->
            <label class="row toggle-row">
              <input v-model="item.enabled" type="checkbox" role="switch" class="toggle" @change="clearError('inspection')" />
              <strong>{{ t('assistants.inspectionItem', { n: i + 1 }) }}</strong>
              <span class="badge" :class="item.enabled ? 'item-on' : 'item-off'">{{ t(item.enabled ? 'assistants.inspectionOn' : 'assistants.inspectionOff') }}</span>
            </label>
            <span class="spacer"></span>
            <button type="button" class="link" :disabled="i === 0" @click="moveInspection(i, -1)">{{ t('assistants.moveUp') }}</button>
            <button type="button" class="link" :disabled="i === form.inspection_items.length - 1" @click="moveInspection(i, 1)">{{ t('assistants.moveDown') }}</button>
            <button type="button" class="link" @click="removeInspection(i)">{{ t('common.delete') }}</button>
          </header>
          <div class="inspection-schedule">
            <div class="inspection-days">
              <label v-for="d in DAYS" :key="d" class="day-chip"
                     :class="{ active: item.days.includes(d), disabled: !item.enabled }">
                <input type="checkbox" :disabled="!item.enabled" :checked="item.days.includes(d)"
                       @change="toggleItemDay(item, d)" />
                <span>{{ t('assistants.day' + d) }}</span>
              </label>
            </div>
            <div class="inspection-presets">
              <button type="button" class="day-preset" :class="{ active: !item.days.length }" :disabled="!item.enabled"
                      @click="setItemDays(item, [])">{{ t('assistants.everyDay') }}</button>
              <button type="button" class="day-preset" :class="{ active: sameDays(item.days, [1, 2, 3, 4, 5]) }" :disabled="!item.enabled"
                      @click="setItemDays(item, [1, 2, 3, 4, 5])">{{ t('assistants.workdays') }}</button>
              <button type="button" class="day-preset" :class="{ active: sameDays(item.days, [6, 7]) }" :disabled="!item.enabled"
                      @click="setItemDays(item, [6, 7])">{{ t('assistants.weekend') }}</button>
            </div>
            <label class="inspection-interval">
              <span class="small muted">{{ t('assistants.itemInterval') }}</span>
              <input v-model.number="item.interval_s" type="number" min="60" required :disabled="!item.enabled"
                     @input="clearError('inspection')" />
              <span class="small muted">{{ t('assistants.itemIntervalUnit') }}</span>
            </label>
          </div>
          <p class="inspection-summary">{{ itemSchedule(item) }}</p>
          <textarea v-model="item.text" rows="9" spellcheck="false" :disabled="!item.enabled"
                    :aria-invalid="badInspection === i" @input="clearError('inspection')"></textarea>
        </section>
      </div>
      <!-- no content kept at all (ADR 0108): the patrol is off, the webhook inputs still come in -->
      <p v-if="!form.inspection_items.length" class="small muted" style="margin-top: 8px">{{ t('assistants.inspectionNone') }}</p>
      <p v-if="fieldErrors.inspection" class="error-text">{{ fieldErrors.inspection }}</p>
      <p class="hint">{{ t('assistants.itemScheduleHint') }}</p>
      <p class="hint">{{ t('assistants.inspectionHint') }}</p>
      <p class="hint">{{ t('assistants.modeGroupHint') }}</p>
    </div>

    <div class="field" style="max-width: 480px">
      <span>{{ t('assistants.window') }}</span>
      <div class="row">
        <span class="small muted">{{ t('assistants.windowStart') }}</span>
        <UiSelect
          v-model="startHour"
          style="max-width: 108px"
          :title="t('assistants.allDay')"
          :options="[{ value: '', label: t('assistants.allDay') }, ...HOURS.map((h) => ({ value: h, label: h }))]"
        />
        <UiSelect
          v-model="startMin"
          :disabled="!startHour"
          style="max-width: 76px"
          :options="MINUTES.map((m) => ({ value: m, label: m }))"
        />
        <span class="small muted">{{ t('assistants.windowEnd') }}</span>
        <UiSelect
          v-model="endHour"
          :disabled="!startHour"
          style="max-width: 108px"
          :options="[{ value: '', label: '—' }, ...HOURS.map((h) => ({ value: h, label: h }))]"
        />
        <UiSelect
          v-model="endMin"
          :disabled="!startHour || !endHour"
          style="max-width: 76px"
          :options="MINUTES.map((m) => ({ value: m, label: m }))"
        />
      </div>
      <p class="hint">{{ t('assistants.windowHint') }}</p>
    </div>
    <label class="field" style="max-width: 640px">
      <span>{{ t('assistants.debounce') }}</span>
      <input v-model="form.debounce_s" type="number" min="0" required style="max-width: 200px" />
      <p class="hint">{{ t('assistants.debounceHint') }}</p>
    </label>
    <!-- one limit per webhook kind (ADR 0104); the service keeps each within 1–5000 -->
    <div class="grid2" style="max-width: 640px">
      <label class="field">
        <span>{{ t('assistants.instructionMax') }}</span>
        <input v-model="form.instruction_max" type="number" min="1" max="5000" required />
        <p class="hint">{{ t('assistants.instructionMaxHint') }}</p>
      </label>
      <label class="field">
        <span>{{ t('assistants.eventMax') }}</span>
        <input v-model="form.event_max" type="number" min="1" max="5000" required />
        <p class="hint">{{ t('assistants.eventMaxHint') }}</p>
      </label>
    </div>
    <div class="field" style="max-width: 640px">
      <span>{{ t('assistants.webhookAddress') }}</span>
      <template v-for="a in addresses" :key="a.key">
        <div class="row" style="flex-wrap: nowrap; margin-top: 6px">
          <span class="nowrap small">{{ t(a.label) }}</span>
          <code class="mono small" style="flex: 1">{{ a.url }}</code>
          <button type="button" class="ghost" @click="copyAddress(a)">{{ copied === a.key ? t('common.copied') : t('common.copy') }}</button>
        </div>
        <p class="hint">{{ t(a.label + 'Hint') }}</p>
      </template>
      <p class="hint" style="margin-top: 0">{{ t('assistants.webhookSharedHint') }}</p>
      <p class="hint" style="margin-top: 0">{{ t('assistants.webhookTokenHint') }}</p>
    </div>

    <p style="margin: 8px 0 4px"><strong>{{ t('assistants.outbound') }}</strong></p>
    <p class="hint" style="margin-top: 0">{{ t('assistants.outboundHint') }}</p>
    <p class="hint">{{ t('assistants.notificationHint') }}</p>
    <p v-if="outboundOff && !conversations.length" class="hint">{{ t('assistants.outboundOff') }}</p>
    <table v-else-if="conversations.length" class="integration-list">
      <thead>
        <tr>
          <th>{{ t('integrations.source') }}</th>
          <th>{{ t('integrations.conversation') }}</th>
          <th class="nowrap">{{ t('assistants.outbound') }}</th>
          <th class="nowrap">{{ t('assistants.alert') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in conversations" :key="row.source + '/' + row.conversation">
          <td class="nowrap">{{ row.source_name || row.source }}</td>
          <td><strong>{{ row.name || row.title || row.conversation }}</strong>
            <div class="mono small muted ellipsis" :title="row.conversation">{{ row.conversation }}</div></td>
          <td><input type="checkbox" :checked="inList(row)" @change="setInList(row, $event.target.checked)" /></td>
          <td><input type="checkbox" :checked="isAlert(row)" :disabled="!inList(row)"
                     @change="setAlert(row, $event.target.checked)" /></td>
        </tr>
      </tbody>
    </table>

    <p style="margin: 14px 0 4px"><strong>{{ t('assistants.sessionSwitches') }}</strong></p>
    <p class="hint" style="margin-top: 0">{{ t('assistants.sessionSwitchesHint') }}</p>
    <p v-if="sessionLocked" class="hint" style="margin-top: 0">{{ t('assistants.agentLocksSession') }}</p>
    <p v-if="!form.session_id" class="hint">{{ t('assistants.sessionMissing') }}
      <button type="button" class="ghost" :disabled="creating" @click="createSession">{{ t('assistants.createSession') }}</button>
    </p>
    <template v-if="session">
      <p v-if="sessionError" class="error-text">{{ sessionError }}</p>
      <template v-for="[key, label] in SWITCHES" :key="key">
        <label class="row"><input v-model="session[key]" type="checkbox" :disabled="sessionLocked" /> {{ t('settings.' + label) }}<span v-if="covered(key)" class="small muted" style="cursor: help" :title="coveredTitle()">🚫</span></label>
        <p class="hint">{{ t('settings.' + label + 'Hint') }}</p>
      </template>
      <label class="field" style="max-width: 480px">
        <span>{{ t('settings.compaction') }}</span>
        <div class="row">
          <input v-model.number="session.compaction_pct" type="range" min="20" max="95" step="1" style="flex: 1" :disabled="sessionLocked" />
          <output>{{ session.compaction_pct }}%</output>
        </div>
        <p class="hint">{{ t('settings.compactionAssistantHint') }}</p>
      </label>
    </template>

    <div class="field" style="max-width: 640px">
      <div class="row" style="margin-bottom: 2px"><strong>{{ t('assistants.idleModeTitle') }}</strong><span class="spacer"></span><button type="button" class="link" @click="form.idle_mode = form.idle_mode_template; clearError('idle_mode')">{{ t('common.restore') }}</button></div>
      <textarea v-model="form.idle_mode" rows="8" spellcheck="false" :aria-invalid="!!fieldErrors.idle_mode" @input="clearError('idle_mode')"></textarea>
      <p v-if="fieldErrors.idle_mode" class="error-text">{{ fieldErrors.idle_mode }}</p>
      <p class="hint">{{ t('assistants.idleModeHint') }}</p>
      <div class="row" style="margin: 14px 0 2px"><strong>{{ t('assistants.inputModeTitle') }}</strong><span class="spacer"></span><button type="button" class="link" @click="form.input_mode = form.input_mode_template; clearError('input_mode')">{{ t('common.restore') }}</button></div>
      <textarea v-model="form.input_mode" rows="10" spellcheck="false" :aria-invalid="!!fieldErrors.input_mode" @input="clearError('input_mode')"></textarea>
      <p v-if="fieldErrors.input_mode" class="error-text">{{ fieldErrors.input_mode }}</p>
      <p class="hint">{{ t('assistants.inputModeHint') }}</p>
    </div>

    <div class="row" style="margin-top: 10px">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
    </div>
  </form>
</template>

<style scoped>
/* 闲置巡检内容：每条一张带边框的卡片，周几用胶囊显示、摘要行给出可预判的频率 */
.inspection-title-row { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.inspection-count { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.inspection-list { display: flex; flex-direction: column; gap: 12px; }
.inspection-item {
  border: 1px solid var(--border); border-radius: 10px; background: var(--secondary);
  padding: 12px 14px 14px; box-shadow: var(--shadow-xs);
}
.inspection-item.off { border-style: dashed; }
.inspection-item.invalid { border-color: var(--err); box-shadow: 0 0 0 2px var(--err-bg); }
.inspection-item-head {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
  padding-bottom: 10px; margin-bottom: 10px; border-bottom: 1px solid var(--border);
}
.inspection-item-head strong { font-size: 13.5px; }
.badge.item-on { color: var(--ok); background: var(--ok-bg); border-color: color-mix(in srgb, var(--ok) 22%, transparent); }
.badge.item-off { color: var(--idle); background: var(--idle-bg); border-color: var(--border); }
.inspection-schedule { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; margin-bottom: 10px; }
.inspection-days, .inspection-presets { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.inspection-presets { padding-left: 10px; border-left: 1px solid var(--border); }
.day-chip {
  position: relative; display: inline-flex; align-items: center; justify-content: center;
  min-width: 30px; padding: 3px 9px; border: 1px solid var(--border); border-radius: 999px;
  background: var(--card); color: var(--muted); font-size: 12.5px; line-height: 1.4;
  cursor: pointer; user-select: none; transition: background 0.14s, border-color 0.14s, color 0.14s;
}
.day-chip input[type="checkbox"] {
  position: absolute; opacity: 0; width: 1px; height: 1px; margin: 0; padding: 0; pointer-events: none;
}
.day-chip:hover:not(.disabled) { border-color: var(--muted); color: var(--text); }
.day-chip:focus-within { box-shadow: 0 0 0 2px var(--background), 0 0 0 4px var(--ring); }
.day-chip.active { background: var(--primary); border-color: var(--primary); color: var(--primary-foreground); font-weight: 600; }
.day-chip.disabled { opacity: 0.45; cursor: not-allowed; }
.day-preset {
  background: var(--card); color: var(--muted); border: 1px solid var(--border); border-radius: 999px;
  padding: 3px 9px; font-size: 12px; line-height: 1.4; box-shadow: none; font-weight: 400;
}
.day-preset:hover:not(:disabled) { opacity: 1; color: var(--text); border-color: var(--muted); }
.day-preset.active { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); font-weight: 600; }
.inspection-interval { display: inline-flex; align-items: center; gap: 6px; margin-left: auto; }
.inspection-interval input { width: 86px; }
.inspection-summary {
  margin: 0 0 10px; padding: 5px 10px; border-radius: 6px;
  background: var(--info-bg); border-left: 3px solid var(--info); color: var(--text);
  font-size: 12.5px; line-height: 1.5;
}
.inspection-item.off .inspection-summary { opacity: 0.7; }
.inspection-item textarea { display: block; }
</style>
