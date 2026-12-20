<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, listen } from '../api'
import { t } from '../i18n'
import { fmtSpeed, fmtTime, promptSectionsText, taskDuration } from '../util'
import { agentOptions, taskCreateBody, taskFilterQuery } from '../taskAgent'
import DirPicker from '../components/DirPicker.vue'
import AgentConfigCard from '../components/AgentConfigCard.vue'
import PromptSections from '../components/PromptSections.vue'
import StatusBadge from '../components/StatusBadge.vue'
import UiSelect from '../components/UiSelect.vue'
import UiIcon from '../components/UiIcon.vue'
import { copyText } from '../clipboard'

// Rows per page: 20 unless the viewer picked another size, which is remembered.
const SIZES = [20, 50, 100, 200]
const SIZE_KEY = 'mrouteagent-task-page-size'
function storedSize() {
  try {
    const n = Number(localStorage.getItem(SIZE_KEY))
    return SIZES.includes(n) ? n : SIZES[0]
  } catch {
    return SIZES[0]
  }
}
const size = ref(storedSize())
// The stored statuses; a generated conclusion has no status of its own (ADR 0103).
const statuses = ['queued', 'running', 'succeeded', 'failed', 'over_limit', 'cancelled']
const status = ref('')
const q = ref('')
const agent = ref('')  // ADR 0116: '', 'main' (the sentinel), or an agent name
const page = ref(0)
const data = ref({ total: 0, items: [], counts: {}, default_timeout_s: 1800 })
const error = ref('')
const now = ref(Date.now())

// The filter dropdown shares the GET /agents list with the new-task picker.
const agentItems = ref([])
const agentChoices = computed(() => agentOptions(agentItems.value, {
  all: t('tasks.agentAll'), main: t('tasks.agentMain'), mainHint: t('tasks.agentMainHint'),
  project: t('agentSrcProject'), system: t('agentSrcSystem'), broken: '⚠',
}))
async function loadAgents() {
  try {
    const cwd = localStorage.getItem('taskCwd') || ''
    const out = await api.get('/agents' + (cwd ? '?cwd=' + encodeURIComponent(cwd) : ''))
    agentItems.value = out.items || []
  } catch {
    agentItems.value = []
  }
}

async function load() {
  try {
    data.value = await api.get('/tasks?' + taskFilterQuery({
      status: status.value, q: q.value, agent: agent.value, limit: size.value, offset: page.value * size.value,
    }))
    error.value = ''
    // The list shrank under this page (a filter, expired tasks): fall back to the last one.
    if (page.value > 0 && page.value >= pages.value) page.value = pages.value - 1
  } catch (e) {
    error.value = e.message
  }
}

let debounce
function soon(delay = 250) {
  clearTimeout(debounce)
  debounce = setTimeout(load, delay)
}
watch([status, q, agent], () => {
  page.value = 0
  soon()
})
watch(page, load)
watch(size, (n) => {
  try {
    localStorage.setItem(SIZE_KEY, String(n))
  } catch {}
  // keep the first row of the current page in view under the new size
  const first = page.value * (prevSize || n)
  prevSize = n
  const target = Math.floor(first / n)
  if (target === page.value) load()
  else page.value = target
})
let prevSize = size.value
const pages = computed(() => Math.max(1, Math.ceil(data.value.total / size.value)))
function goto(n) {
  page.value = Math.min(Math.max(0, n), pages.value - 1)
}

let stop, tick
onMounted(() => {
  load()
  loadAgents()
  stop = listen('/stream', (ev) => ev.type === 'status' && soon(150))
  tick = setInterval(() => (now.value = Date.now()), 1000)
})
onUnmounted(() => {
  stop?.()
  clearInterval(tick)
  clearTimeout(debounce)
})

const open = (id) => (location.hash = '#/tasks/' + id)
const allCount = () => Object.values(data.value.counts).reduce((a, b) => a + b, 0)

// -- creating a task by hand ---------------------------------------------------
const form = ref(null)
const picking = ref(false)
const formAgents = ref([])
const formChoices = computed(() => agentOptions(formAgents.value, {
  all: t('tasks.agentAll'), main: t('tasks.agentMain'), mainHint: t('tasks.agentMainHint'),
  project: t('agentSrcProject'), system: t('agentSrcSystem'), broken: '⚠',
}))
const formConfig = ref(null)  // GET /agents/{name}?slot=task for the chosen agent
// 四项各自跟随默认：字段一直可编辑，动了哪一项就清掉它的 Follow 标记，
// 「跟随默认」勾选框只是在四项全跟默认时才勾上（照新建对话弹窗）。
const formAllFollow = computed(() => {
  const f = form.value
  return !!f && f.modelFollow && f.stepsFollow && f.timeoutFollow && f.pctFollow
})
function followTaskLimits(on) {
  const f = form.value
  if (!f) return
  if (on) {
    f.model_id = ''
    f.steps = ''
    f.minutes = ''
    f.pct = 85
  }
  f.modelFollow = on
  f.stepsFollow = on
  f.timeoutFollow = on
  f.pctFollow = on
}
async function loadFormAgents(cwd) {
  try {
    const out = await api.get('/agents' + (cwd ? '?cwd=' + encodeURIComponent(cwd) : ''))
    formAgents.value = out.items || []
  } catch {
    formAgents.value = []
  }
}
watch(() => form.value?.cwd, (cwd) => { if (form.value) loadFormAgents(cwd) })
watch(() => form.value?.agent, async (name) => {
  formConfig.value = null
  if (!form.value || !name || name === 'main') return
  try {
    const query = `?cwd=${encodeURIComponent(form.value.cwd)}&slot=task`
    formConfig.value = await api.get('/agents/' + encodeURIComponent(name) + query)
  } catch (e) {
    formConfig.value = { brief: { error: e.message }, config: null }
  }
})
function startNew() {
  let cwd = ''
  try {
    cwd = localStorage.getItem('taskCwd') || ''
  } catch {}
  // 初次打开四项都跟默认，但字段照新建对话弹窗保持可编辑（spec 0118，ADR 0120）。
  form.value = { instruction: '', cwd, minutes: '', agent: '', model_id: '', steps: '', pct: 85,
                 modelFollow: true, stepsFollow: true, timeoutFollow: true, pctFollow: true }
  formConfig.value = null
  loadFormAgents(cwd)
  loadFormModels()
}

// 弹窗的模型下拉：自动（默认）+ 已启用的模型（spec 0118）。
const formModels = ref([])
async function loadFormModels() {
  try {
    formModels.value = (await api.get('/models')).filter((m) => m.enabled)
  } catch {
    formModels.value = []
  }
}
async function create() {
  const f = form.value
  try {
    const body = taskCreateBody(f)
    const { id } = await api.post('/tasks', body)
    try {
      localStorage.setItem('taskCwd', f.cwd)
    } catch {}
    form.value = null
    error.value = ''
    open(id)
  } catch (e) {
    error.value = e.message
  }
}

// -- prompt preview (ADR 0033) ---------------------------------------------------
// What a task started over MCP would be given under the settings of right now.
// What only the caller or the working directory decides stays a variable, in red.
const preview = ref(null)
const copied = ref(false)
async function openPreview() {
  preview.value = { loading: true }
  copied.value = false
  try {
    preview.value = await api.get('/tasks/prompt-preview')
  } catch (e) {
    preview.value = { error: e.message }
  }
}
// Where the tool definitions come from (ADR 0035): the built-in tools are not
// MCP tools and are always there; the other two follow the task settings.
function toolGroupsText(g, short) {
  if (!g) return ''
  const state = (on) => t(on ? 'tasks.previewOn' : 'tasks.previewOff')
  const args = { builtin: g.builtin, mcp: g.system_mcp, mcpState: state(g.system_mcp_on), skills: g.system_skills, skillsState: state(g.system_skills_on) }
  return short ? ' · ' + t('tasks.previewToolGroups', args) : t('tasks.previewToolGroupsNote', args)
}
const previewSections = computed(() => {
  const p = preview.value
  if (!p || !p.system_prompt) return []
  return [
    { key: 'system', title: t('tasks.previewSystem'), blocks: [{ text: p.system_prompt }] },
    { key: 'user', title: t('tasks.previewUser'), blocks: [{ text: p.user_message }, { note: t('tasks.previewDeps'), text: p.prerequisites }] },
    { key: 'tools', title: t('tasks.previewTools') + toolGroupsText(p.tool_groups, true), blocks: [{ note: toolGroupsText(p.tool_groups, false), text: p.tools }] },
  ]
})
async function copyPreview() {
  const text = promptSectionsText(previewSections.value)
  if (await copyText(text)) {
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  }
}
</script>

<template>
  <div class="card">
    <div class="row" style="margin-bottom: 12px">
      <input v-model="q" :placeholder="t('tasks.search')" style="max-width: 420px" />
      <select v-model="agent" :title="t('tasks.agentFilter')" style="max-width: 220px">
        <option v-for="option in agentChoices" :key="option.value" :value="option.value" :title="option.title">{{ option.label }}</option>
      </select>
      <span class="spacer"></span>
      <button class="ghost" @click="openPreview">{{ t('tasks.promptPreview') }}</button>
      <button @click="startNew">＋ {{ t('tasks.new') }}</button>
    </div>
    <table class="board">
      <thead>
        <tr>
          <th :class="{ on: status === '' }" @click="status = ''">{{ t('tasks.total') }}</th>
          <th v-for="s in statuses" :key="s" :class="{ on: status === s }" @click="status = s">
            <StatusBadge :status="s" :still="!data.counts[s]" />
          </th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td :class="{ on: status === '' }" @click="status = ''">{{ allCount() }}</td>
          <td v-for="s in statuses" :key="s" :class="{ on: status === s }" @click="status = s">{{ data.counts[s] || 0 }}</td>
        </tr>
      </tbody>
    </table>
  </div>
  <p v-if="error && !form" class="error-text">{{ error }}</p>
  <div class="card">
    <p v-if="!data.items.length" class="muted">{{ t('tasks.empty') }}</p>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{{ t('tasks.created') }}</th>
            <th>{{ t('models.state') }}</th>
            <th>{{ t('tasks.instruction') }}</th>
            <th>{{ t('tasks.caller') }}</th>
            <th>{{ t('tasks.computer') }}</th>
            <th>{{ t('tasks.model') }}</th>
            <th>{{ t('tasks.duration') }}</th>
            <th>{{ t('detail.speed') }}</th>
            <th>{{ t('tasks.receipt') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="task in data.items" :key="task.id" class="clickable" @click="open(task.id)">
            <td class="nowrap">{{ fmtTime(task.created_at) }}</td>
            <td><StatusBadge :status="task.status" /></td>
            <td class="clip" :title="task.instruction">{{ task.instruction }}</td>
            <td class="nowrap">{{ task.caller }}</td>
            <td class="nowrap"><span v-if="task.computer" class="pc-chip" :class="{ offline: task.computer.status === 'offline', missing: !task.computer.exists || task.computer.status === 'missing' }"
                  :title="task.computer.name + '（' + task.computer.id + '）'"><UiIcon name="monitor" :size="12" /> {{ task.computer.name }}</span><span v-else class="muted">—</span></td>
            <td class="nowrap">{{ task.models.join(' → ') }}</td>
            <td class="nowrap">{{ taskDuration(task, now) }}</td>
            <td class="nowrap">{{ fmtSpeed(task.completion_tokens, task.gen_ms) }}</td>
            <td class="nowrap mono">{{ task.id }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="data.total > 0" class="pager">
      <button class="ghost" :disabled="page === 0" :title="t('tasks.first')" @click="goto(0)">«</button>
      <button class="ghost" :disabled="page === 0" @click="goto(page - 1)">{{ t('tasks.prev') }}</button>
      <span class="small">{{ t('tasks.pageOf', { page: page + 1, pages }) }}</span>
      <button class="ghost" :disabled="page + 1 >= pages" @click="goto(page + 1)">{{ t('tasks.next') }}</button>
      <button class="ghost" :disabled="page + 1 >= pages" :title="t('tasks.last')" @click="goto(pages - 1)">»</button>
      <span class="muted small">{{ page * size + 1 }}–{{ Math.min((page + 1) * size, data.total) }} / {{ data.total }}</span>
      <label class="small muted pager-size">
        {{ t('tasks.perPage') }}
        <UiSelect
          :model-value="size"
          style="width: auto; min-width: 72px"
          :options="SIZES.map((n) => ({ value: n, label: String(n) }))"
          @update:model-value="size = Number($event)"
        />
      </label>
    </div>
  </div>

  <!-- Closes with Cancel or Create only: a click outside must not throw away the instruction. -->
  <div v-if="form && !picking" class="modal-mask">
    <form class="modal" style="max-width: 640px" @submit.prevent="create">
      <h2>{{ t('tasks.newTitle') }}</h2>
      <label class="field">
        <span>{{ t('tasks.instruction') }}</span>
        <textarea v-model="form.instruction" rows="7" required style="font-family: inherit; font-size: 14px" :placeholder="t('tasks.instructionPlaceholder')"></textarea>
      </label>
      <label class="field">
        <span>{{ t('tasks.cwd') }}</span>
        <div class="row" style="flex-wrap: nowrap">
          <input v-model="form.cwd" class="mono" required spellcheck="false" />
          <button type="button" class="ghost" @click="picking = true">{{ t('tasks.browse') }}</button>
        </div>
      </label>
      <!-- 五项一次性配置照新建对话弹窗排：agent 与模型同一行，agent 占 1/3；
           选了 agent 后四项归它装配，只显示配置卡（spec 0118，ADR 0120）。 -->
      <div class="row" style="margin-bottom: 14px; align-items: flex-start">
        <label class="field" :title="t('tasks.agentPickHint')" style="flex: 0 1 33.33%; min-width: 0; margin: 0">
          <span>{{ t('tasks.agent') }}</span>
          <select v-model="form.agent">
            <option v-for="option in formChoices" :key="option.value" :value="option.value" :title="option.title">{{ option.label }}</option>
          </select>
        </label>
        <label v-if="!form.agent || form.agent === 'main'" class="field" style="flex: 1; min-width: 0; margin: 0">
          <span>{{ t('tasks.model') }}</span>
          <select v-model="form.model_id" @change="form.modelFollow = false">
            <option value="">{{ t('tasks.modelAuto') }}</option>
            <option v-for="m in formModels" :key="m.id" :value="m.id">{{ m.label || m.model }}</option>
          </select>
        </label>
      </div>
      <template v-if="!form.agent || form.agent === 'main'">
        <!-- 工具次数、时限、压缩阈值一行，1:1:2，跟新建对话弹窗同一控件 -->
        <div class="row limits-row">
          <label class="field" :title="t('tasks.stepsHint')" style="flex: 1; min-width: 0; margin: 0">
            <span>{{ t('tasks.steps') }}</span>
            <input type="number" min="0" step="1" v-model.number="form.steps" @input="form.stepsFollow = false" />
          </label>
          <label class="field" :title="t('tasks.timeoutHint', { n: Math.round(data.default_timeout_s / 60) })" style="flex: 1; min-width: 0; margin: 0">
            <span>{{ t('tasks.timeout') }}</span>
            <input type="number" min="0.1" step="any" v-model.number="form.minutes"
                   :placeholder="String(Math.round(data.default_timeout_s / 60))" @input="form.timeoutFollow = false" />
          </label>
          <label class="field" :title="t('tasks.compactionHint')" style="flex: 2; min-width: 0; margin: 0">
            <span>{{ t('tasks.compaction') }}</span>
            <div class="row" style="flex-wrap: nowrap; gap: 8px">
              <input type="range" min="20" max="95" step="1" style="flex: 1; min-width: 0" v-model.number="form.pct" @input="form.pctFollow = false" />
              <output class="limits-pct">{{ form.pct }}%</output>
            </div>
          </label>
        </div>
        <label class="row limits-follow">
          <input type="checkbox" :checked="formAllFollow" @change="followTaskLimits($event.target.checked)" />{{ t('tasks.followDefault') }}
        </label>
      </template>
      <template v-else>
        <p v-if="!formConfig" class="muted small" style="margin: 0 0 8px">{{ t('tasks.agentLoading') }}</p>
        <template v-else>
          <p v-if="formConfig.brief?.error" class="error-text small" style="margin: 0 0 8px">{{ formConfig.brief.error }}</p>
          <template v-else>
            <p v-if="formConfig.computer" style="margin: 0 0 8px"><span class="pc-chip" :class="{ missing: !formConfig.computer.exists, offline: formConfig.computer.status === 'offline' }"><UiIcon name="monitor" :size="12" /> {{ formConfig.computer.name }}（{{ formConfig.computer.id }}）</span></p>
            <AgentConfigCard :config="formConfig.config" />
          </template>
        </template>
        <p class="hint" style="margin: 8px 0 12px">{{ t('tasks.agentConfigHint') }}</p>
      </template>
      <p v-if="error" class="error-text">{{ error }}</p>
      <div class="row">
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="form = null">{{ t('common.cancel') }}</button>
        <button type="submit">{{ t('tasks.create') }}</button>
      </div>
    </form>
  </div>
  <div v-if="preview" class="modal-mask fit" @click.self="preview = null">
    <div class="modal info-modal preview-modal">
      <div class="row" style="margin-bottom: 8px; flex-wrap: nowrap">
        <h2 style="margin: 0">{{ t('tasks.promptPreview') }}<span v-if="preview.tokens" class="muted small"> · {{ t('tasks.previewTokens', { n: preview.tokens.toLocaleString() }) }}</span></h2>
        <span class="spacer"></span>
        <button v-if="previewSections.length" class="ghost" @click="copyPreview">{{ copied ? t('common.copied') : t('common.copy') }}</button>
        <button class="ghost" @click="preview = null">{{ t('common.close') }}</button>
      </div>
      <p v-if="preview.loading" class="muted">{{ t('common.loading') }}</p>
      <p v-else-if="preview.error" class="error-text">{{ preview.error }}</p>
      <template v-else>
        <p class="hint" style="margin: 0 0 10px">{{ t('tasks.previewHint') }}</p>
        <div class="callout" role="note" style="margin: 0 0 10px"><p>{{ t('tasks.previewNoProject') }}</p></div>
        <PromptSections :sections="previewSections" :variables="preview.variables" />
      </template>
    </div>
  </div>
  <DirPicker v-if="picking" @pick="(p) => { form.cwd = p; picking = false }" @close="picking = false" />
</template>
