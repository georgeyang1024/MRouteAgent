<script setup>
// 多 agent 设置页（ADR 0116 §8，2026-12-11 重做）：列表把多 agent 的逻辑摊开——
// 两级来源与项目同名遮蔽、agent 自己定义的模型与委派、状态与被谁用着；详情是
// 页内整页（列表隐藏），按位置逐 key 看实际取值与来源；编辑仍交给 AgentEditor 弹窗。
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { askConfirm } from '../confirm'
import PromptSections from '../components/PromptSections.vue'
import DirPicker from '../components/DirPicker.vue'
import AgentEditor from '../components/AgentEditor.vue'
import RemoteAgentEditor from '../components/RemoteAgentEditor.vue'
import UiIcon from '../components/UiIcon.vue'
import { isRemoteAgent, remoteBadge } from '../remoteAgents'
import {
  agentStatus, detailKeyRows, filterAgentRows, foldConfigRows, modelText, rowSource, usedParts, usedSummary,
} from '../agentForm'

const STATUSES = ['ok', 'warn', 'error', 'missing']

const tab = ref('system')
const cwd = ref('')
const items = ref([])
const query = ref('')
const statusFilter = ref('all')
const detail = ref(null)
const preview = ref(null)
const editing = ref(false)       // 编辑弹窗（AgentEditor）开着
const dirPicker = ref(false)
const creating = ref(false)
const importing = ref(false)
const copyFrom = ref(null)
const newName = ref('')
const importMode = ref('path')
const importValue = ref('')
const importName = ref('')
const copyName = ref('')
const error = ref('')
// 弹窗内的错误（新建/导入/复制的失败）显示在弹窗界面上（2026-12-25）：不能放页面
// 根部——弹窗遮罩一开就看不见了；也不放弹窗底部。
const formError = ref('')
const notice = ref('')
const busy = ref(false)

// 远程 A2A Agent（票 15，spec 0149 §5）：全局生效，归在系统页签里混排；
// 没有本地 YAML，点行直接开编辑弹窗，不开 YAML 详情。
const systemCount = computed(() => items.value.filter((a) => a.system || isRemoteAgent(a)).length)
const projectCount = computed(() => items.value.filter((a) => !a.system && !isRemoteAgent(a)).length)
const shown = computed(() => filterAgentRows(
  items.value.filter((a) => (tab.value === 'system'
    ? (a.system || isRemoteAgent(a)) : (!a.system && !isRemoteAgent(a)))),
  query.value, statusFilter.value))
const remoteEditing = ref(null) // null＝关；{}＝新建；agent 行＝编辑
function openRemoteEditor(row) {
  remoteEditing.value = row ? { ...row } : {}
}
async function onRemoteSaved() {
  remoteEditing.value = null
  notice.value = t('remoteAgent.saved')
  await load()
}
async function doDeleteRemote(row) {
  if (!(await askConfirm({ tone: 'danger', title: t('remoteAgent.deleteTitle'),
    message: t('remoteAgent.deleteHint', { name: row.name }) }))) return
  try {
    await api.del('/agents/remote/' + encodeURIComponent(row.name))
    notice.value = t('remoteAgent.deleted', { name: row.name })
    await load()
  } catch (e) { error.value = e.message }
}

const statusLabel = (row) => t('agentSettings.status.' + agentStatus(row))
const computerLabel = (b) => {
  if (!b) return ''
  if (!b.exists) return t('agentSettings.computerUnknown')
  const key = 'computers.status.' + (b.enabled === false ? 'disabled' : b.status)
  return t(key) === key ? (b.status || '') : t(key)
}
const computerBad = (b) => !!b && (!b.exists || b.enabled === false || ['offline', 'unauthorized', 'incompatible', 'error'].includes(b.status))
const statusTitle = (row) => (row.errors || []).concat(row.notes || []).join('\n')
function sourceLabel(row) {
  const source = rowSource(row)
  return source === 'project' ? t('chat.agentSrcProject')
    : source === 'shadowed' ? t('agentSettings.shadowed') : t('chat.agentSrcSystem')
}
function modelCell(row) {
  return modelText(row.model, { random: t('chat.agentModelRandom'), autoOrder: (mode) => t('chat.autoOrder_' + mode) })
    || t('agentSettings.followSystem')
}
function usedLabel(part) {
  if (part.key === 'integration') return t('agentSettings.usedIntegration')
  if (part.key === 'assistant') return t('agentSettings.usedAssistant')
  if (part.key === 'sessions') return t('agentSettings.usedSessions', { n: part.n })
  return t('agentSettings.usedRunning', { n: part.n })
}

async function load() {
  error.value = ''
  try {
    const out = await api.get('/agents' + (cwd.value ? '?cwd=' + encodeURIComponent(cwd.value) : ''))
    items.value = out.items
    if (!cwd.value) cwd.value = out.cwd || ''
  } catch (e) {
    error.value = e.message
  }
}
onMounted(load)

function resetDetail() {
  detail.value = null
  preview.value = null
  editing.value = false
}

// 详情重新装配；列表里那一行跟着刷新，编辑保存后头部与状态才是新的。
// 设置页不再区分四个场景（ADR 0116，2026-12-12）：固定取对话场景的取值，
// 场景只做钳制，见下面的 scenarioLimits。
async function loadDetail() {
  if (!detail.value) return
  preview.value = null
  error.value = ''
  const name = detail.value.name
  const row = items.value.find((a) => a.name === name) || detail.value
  const query_ = cwd.value ? '?cwd=' + encodeURIComponent(cwd.value) : ''
  try {
    detail.value = { ...row, ...(await api.get('/agents/' + encodeURIComponent(name) + query_)) }
  } catch (e) {
    error.value = e.message
    detail.value = { ...row, config: null, brief: { error: e.message, status: 'error' } }
  }
}

async function openDetail(row) {
  resetDetail()
  detail.value = row
  await loadDetail()
}

// 走系统配置的 key 与工具清单收进一行，点开才逐项列出（规格 0116 §6）。
const detailFold = computed(() => foldConfigRows(
  detailKeyRows(detail.value?.config, { keyLabel: (key) => t('agentKeys.' + key) }), detail.value?.config))
function detailRestText(rest) {
  const page = rest.page || t('chat.agentSourceSys')
  return rest.tools === null || rest.tools === undefined
    ? t('chat.agentRest', { n: rest.count, page })
    : t('chat.agentRestWithTools', { n: rest.count, page, tools: rest.tools })
}
const detailIssues = computed(() => {
  const d = detail.value || {}
  const out = []
  if (d.brief?.error) out.push({ text: d.brief.error, bad: true })
  else if (d.ok === false) out.push(...(d.errors || []).map((text) => ({ text, bad: true })))
  for (const text of [...(d.notes || []), ...(d.warnings || [])]) out.push({ text, bad: false })
  return out
})
// 文件不在了（找不到）时既不能编辑也不能删：写接口按名字找文件，找不到就 404。
const detailEditable = computed(() => !!detail.value?.system && !!detail.value?.path)
// 对外显示的名字：YAML 的 name（未定义时就是 agent 名）；路由与保存仍用 agent 名。
const detailDisplay = computed(() =>
  detail.value?.brief?.display_name || detail.value?.display_name || detail.value?.name || '')
// 辅助 Agent（internal，UI 规范 §8.2）：列表行与详情头名称行都带「辅助」标记
const detailInternal = computed(() => !!(detail.value?.internal ?? detail.value?.brief?.internal))

// 场景约束（ADR 0116 第 2 节的钳制表）：哪些 key 在哪些场景不适用；
// agent 自己定义了的那几项带 ⚠，没定义的照常走各场景的系统配置。
const scenarioLimits = computed(() => (detail.value?.scenario_limits || []).map((item) => ({
  ...item,
  defined: detail.value?.config?.keys?.[item.key]?.source === 'agent',
})))
const scenarioNames = (list) => (list || []).map((s) => t('agentSettings.slots.' + s)).join('、')

async function togglePreview() {
  if (!detail.value) return
  error.value = ''
  try {
    const query_ = cwd.value ? '?cwd=' + encodeURIComponent(cwd.value) : ''
    preview.value = await api.get('/agents/' + encodeURIComponent(detail.value.name) + '/preview' + query_)
  } catch (e) {
    error.value = e.message
  }
}

// 编辑弹窗保存后：留在详情，刷新列表与详情。
async function onEditorSaved() {
  editing.value = false
  notice.value = t('agentSettings.saved')
  await load()
  await loadDetail()
}

function openCreate() {
  formError.value = ''
  creating.value = true
}

async function doCreate() {
  const name = newName.value.trim()
  if (!name) return
  busy.value = true
  formError.value = ''
  try {
    // 新建的 agent 默认关掉子智能体（委派）；需要时在编辑弹窗里勾选子智能体打开。
    await api.post('/agents/system', { name, yaml: `description: ${t('agentSettings.newDescription')}\nsubagents: false\n` })
    newName.value = ''
    creating.value = false
    await load()
    await openDetail({ name, system: true })
  } catch (e) { formError.value = e.message } finally { busy.value = false }
}
function openImport() {
  importMode.value = 'path'
  importValue.value = ''
  importName.value = ''
  formError.value = ''
  importing.value = true
}

async function doImport() {
  if (!importValue.value.trim()) return
  busy.value = true
  formError.value = ''
  try {
    const body = importMode.value === 'path' ? { path: importValue.value.trim() } : { yaml: importValue.value.trim() }
    const result = importMode.value === 'path'
      ? await api.post('/agents/import', body)
      : await api.post('/agents/system', { name: importName.value.trim(), yaml: body.yaml })
    importValue.value = ''
    importing.value = false
    await load()
    await openDetail({ name: result.name, system: true })
  } catch (e) { formError.value = e.message } finally { busy.value = false }
}

async function doDelete(row) {
  const used = row.used || {}
  const msg = row.path
    ? t('agentSettings.deleteHint', { usage: usedSummary(used), sessions: used.sessions || 0 })
    : t('agentSettings.deleteMissingHint', { sessions: used.sessions || 0, tasks: used.running_tasks || 0 })
  if (!(await askConfirm({ tone: 'danger', title: t('agentSettings.deleteTitle'), message: msg }))) return
  try {
    const out = await api.del('/agents/system/' + encodeURIComponent(row.name))
    notice.value = out.missing
      ? t('agentSettings.deletedMissing', { name: row.name, sessions: out.sessions || 0, tasks: out.tasks || 0 })
      : t('agentSettings.deleted', { name: row.name, sessions: out.sessions || 0 })
    resetDetail()
    await load()
  } catch (e) { error.value = e.message }
}

async function doCopy() {
  if (!copyFrom.value) return
  const name = copyName.value.trim()
  if (!name) return
  formError.value = ''
  try {
    const query_ = cwd.value ? '?cwd=' + encodeURIComponent(cwd.value) : ''
    const raw = await api.get('/agents/' + encodeURIComponent(copyFrom.value.name) + '/raw' + query_)
    await api.post('/agents/system', { name, yaml: raw.yaml })
    copyFrom.value = null
    tab.value = 'system'
    await load()
    await openDetail({ name, system: true })
  } catch (e) { formError.value = e.message }
}

// 项目 agent 是只读的：点「复制为系统 agent」用读到的原始文件内容 POST 成新系统 agent。
function copyProject(row) {
  copyFrom.value = row
  copyName.value = row.name + '-copy'
  formError.value = ''
}
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <p v-if="notice" class="ok-text">{{ notice }}</p>

  <!-- 详情：页内整页，列表隐藏；返回列表才回到表格 -->
  <div v-if="detail" class="card agent-page">
    <div class="row">
      <button class="ghost" @click="resetDetail">← {{ t('agentSettings.back') }}</button>
      <span class="spacer"></span>
      <button v-if="detail.config" class="ghost" @click="togglePreview">{{ t('agentSettings.preview') }}</button>
      <button v-if="detailEditable" @click="editing = true">{{ t('common.edit') }}</button>
      <button v-if="!detail.system && detail.path" class="ghost" @click="copyProject(detail)">{{ t('agentSettings.copy') }}</button>
      <button v-if="detail.system" class="danger" @click="doDelete(detail)">{{ t('common.delete') }}</button>
    </div>

    <div class="agent-detail-head">
      <h3>{{ detail.brief?.icon || detail.icon || '🤖' }} <span class="mono">{{ detailDisplay }}</span></h3>
      <span v-if="detail.name && detail.name !== detailDisplay" class="mono muted small">{{ detail.name }}</span>
      <span class="src-tag" :class="{ agent: rowSource(detail) === 'project' }"
            :title="rowSource(detail) === 'shadowed' ? t('agentSettings.shadowedHint') : ''">{{ sourceLabel(detail) }}</span>
      <span v-if="detailInternal" class="src-tag" :title="t('agentSettings.internalHint')">{{ t('agentSettings.internal') }}</span>
      <span class="tag" :class="agentStatus(detail)">{{ statusLabel(detail) }}</span>
      <span v-if="detail.path" class="mono muted small">{{ detail.path }}</span>
    </div>
    <p class="hint">{{ detail.brief?.description || detail.description || '—' }}</p>

    <div class="agent-config-card">
      <div class="kv-row"><span class="kv-key">{{ t('agentSettings.usedBy') }}</span>
        <span class="kv-val">
          <span v-if="!usedParts(detail.used).length" class="muted">{{ t('agentSettings.usedNone') }}</span>
          <span v-for="part in usedParts(detail.used)" :key="part.key" class="src-tag" style="margin-right: 4px">{{ usedLabel(part) }}</span>
        </span></div>
      <div class="kv-row"><span class="kv-key">{{ t('agentSettings.modelCol') }}</span>
        <span class="kv-val">{{ modelCell(detail) }}</span></div>
      <div class="kv-row"><span class="kv-key">{{ t('agentKeys.computer') }}</span>
        <span class="kv-val">
          <span v-if="(detail.computer || detail.brief?.computer)" class="pc-chip"
                :class="{ offline: computerBad(detail.computer || detail.brief?.computer), missing: !(detail.computer || detail.brief?.computer).exists }"
                :title="computerLabel(detail.computer || detail.brief?.computer)">
            <UiIcon name="monitor" :size="12" /> {{ (detail.computer || detail.brief?.computer).name }}（{{ (detail.computer || detail.brief?.computer).id }}）· {{ computerLabel(detail.computer || detail.brief?.computer) }}
          </span>
          <span v-else class="muted">{{ t('agentSettings.computerLocal') }}</span>
        </span></div>

    </div>

    <template v-if="detailIssues.length">
      <p class="hint">{{ t('agentSettings.issues') }}</p>
      <ul class="agent-issues">
        <li v-for="(issue, i) in detailIssues" :key="i" class="small" :class="{ 'error-text': issue.bad }">{{ issue.text }}</li>
      </ul>
    </template>

    <p class="hint">{{ t('agentSettings.detailHint') }}</p>

    <div v-if="scenarioLimits.length" class="agent-limits">
      <p class="hint">{{ t('agentSettings.scenarioTitle') }}</p>
      <div v-for="item in scenarioLimits" :key="item.key" class="kv-row" :class="{ 'limit-hit': item.defined }">
        <span class="kv-key">{{ t('agentKeys.' + item.key) }} <span class="mono muted small">{{ item.key }}</span></span>
        <span class="kv-val">{{ t('agentSettings.scenarioRow', { scenarios: scenarioNames(item.scenarios), reason: item.reason }) }}</span>
      </div>
    </div>

    <table v-if="detailFold.rows.length" class="eff-table"><tbody>
      <tr v-for="row in detailFold.rows" :key="row.key" :class="{ off: !row.active }">
        <td>{{ row.label }}</td>
        <td>
          <pre v-if="row.key === 'prompt' && row.value" class="agent-prompt-val">{{ row.value }}</pre>
          <span v-else-if="row.key === 'prompt'" class="muted">—</span>
          <template v-else>{{ row.value }}</template>
          <span v-if="row.note" class="muted small">（{{ row.note }}）</span>
        </td>
        <td><span class="src-tag agent">{{ t('chat.agentSourceAgent') }}</span></td>
      </tr>
    </tbody></table>
    <template v-if="detailFold.rest">
      <details class="agent-fold">
        <summary>{{ detailRestText(detailFold.rest) }}</summary>
        <table class="eff-table"><tbody>
          <tr v-for="row in detailFold.rest.rows" :key="row.key" :class="{ off: !row.active }">
            <td>{{ row.label }}</td>
            <td>
              <pre v-if="row.key === 'prompt' && row.value" class="agent-prompt-val">{{ row.value }}</pre>
              <span v-else-if="row.key === 'prompt'" class="muted">—</span>
              <template v-else>{{ row.value }}</template>
              <span v-if="row.note" class="muted small">（{{ row.note }}）</span>
            </td>
            <td><span class="src-tag sys">{{ t('chat.agentSourceSys') }}</span></td>
          </tr>
        </tbody></table>
      </details>
    </template>

    <template v-if="detail.config">
      <!-- 各区块统一用同一种带边框卡片分隔（和上面的配置卡、场景约束一致） -->
      <div class="agent-limits">
        <p class="hint">{{ t('agentSettings.skillsTitle') }}</p>
        <div v-for="s in detail.skill_files || []" :key="s.name" class="kv-row" :class="{ off: !s.ok }">
          <span class="kv-key mono">{{ s.name }}</span>
          <span class="kv-val">{{ s.source || t('agentSettings.unseen') }} · {{ s.chars }} {{ t('agentSettings.chars') }}
            <span v-if="!s.ok" class="error-text">（{{ s.reason }}）</span></span>
        </div>
        <p v-if="!(detail.skill_files || []).length" class="hint">{{ t('agentSettings.noSkills') }}</p>
      </div>
      <div class="agent-limits">
        <p class="hint">{{ t('agentSettings.mcpTitle') }}</p>
        <div v-for="m in detail.mcp || []" :key="m.name" class="kv-row" :class="{ off: !m.ok }">
          <span class="kv-key mono">{{ m.name }}</span><span class="kv-val">{{ m.source || '—' }}
            <span v-if="!m.ok" class="error-text">（{{ m.reason }}）</span></span>
        </div>
        <p v-if="!(detail.mcp || []).length" class="hint">{{ t('agentSettings.noMcp') }}</p>
      </div>
    </template>
  </div>

  <!-- 列表：系统 agent 与项目 agent 两页签 -->
  <div v-else class="card agent-page">
    <div class="row">
      <div class="agent-tabs" style="margin: 0">
        <button :class="{ on: tab === 'system' }" @click="tab = 'system'">{{ t('agentSettings.systemTab') }}（{{ systemCount }}）</button>
        <button :class="{ on: tab === 'project' }" @click="tab = 'project'">{{ t('agentSettings.projectTab') }}（{{ projectCount }}）</button>
      </div>
      <span class="spacer"></span>
      <template v-if="tab === 'project'">
        <input v-model="cwd" class="mono" :placeholder="t('agentSettings.cwdPlaceholder')" style="width: 280px" @change="load" />
        <button class="ghost" @click="dirPicker = true">{{ t('tasks.browse') }}</button>
      </template>
      <template v-else>
        <button :disabled="busy" @click="openCreate">＋ {{ t('agentSettings.new') }}</button>
        <button class="ghost" :disabled="busy" @click="openRemoteEditor()">＋ {{ t('remoteAgent.add') }}</button>
        <button class="ghost" :disabled="busy" @click="openImport">{{ t('agentSettings.import') }}</button>
      </template>
    </div>
    <p class="hint">{{ t('agentSettings.hint') }}</p>
    <div class="row" style="margin: 8px 0">
      <input v-model="query" :placeholder="t('agentSettings.searchPlaceholder')" style="max-width: 280px" />
      <select v-model="statusFilter" style="width: auto">
        <option value="all">{{ t('agentSettings.statusAll') }}</option>
        <option v-for="s in STATUSES" :key="s" :value="s">{{ t('agentSettings.status.' + s) }}</option>
      </select>
    </div>
    <div v-if="!shown.length" class="muted">{{ t('agentSettings.noMatch') }}</div>
    <div v-else class="table-wrap">
      <table class="agent-list">
        <thead>
          <tr><th>{{ t('common.name') }}</th><th>{{ t('agentSettings.source') }}</th>
            <th>{{ t('agentSettings.description') }}</th><th>{{ t('agentSettings.modelCol') }}</th>
            <th>{{ t('agentKeys.computer') }}</th>

            <th>{{ t('agentSettings.statusTitle') }}</th>
            <th>{{ t('agentSettings.usedBy') }}</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="row in shown" :key="row.source + row.name"
              :class="{ dim: rowSource(row) === 'shadowed' || isRemoteAgent(row) && row.shadowed }">
            <template v-if="isRemoteAgent(row)">
              <!-- 远程 A2A Agent 行（票 15）：徽标＋地址，无 YAML 详情/预览入口 -->
              <td class="nowrap">{{ row.icon || '🤖' }}
                <button class="link mono" :title="t('remoteAgent.badgeTitle', { url: row.remote?.url || row.url || '' })"
                        @click="openRemoteEditor(row)">{{ row.display_name || row.name }}</button>
                <span v-if="row.display_name && row.display_name !== row.name" class="mono muted small" style="margin-left: 4px">{{ row.name }}</span></td>
              <td class="nowrap"><span class="src-tag a2a" :title="row.remote?.url || row.url || ''">{{ remoteBadge(row.remote?.protocol || row.protocol) }}</span>
                <span v-if="row.shadowed" class="src-tag" :title="t('remoteAgent.shadowedHint')">{{ t('remoteAgent.shadowed') }}</span></td>
              <td>{{ row.description || '—' }}
                <div class="mono muted small" :title="row.remote?.url || row.url">{{ row.remote?.url || row.url }}</div></td>
              <td class="small muted">{{ t('remoteAgent.modelCell') }}</td>
              <td class="nowrap small muted">—</td>
              <td class="nowrap"><span class="tag" :class="agentStatus(row)">{{ statusLabel(row) }}</span>
                <span v-if="statusTitle(row)" class="small muted" :title="statusTitle(row)"> ⓘ</span></td>
              <td class="small">
                <span v-if="!usedParts(row.used).length" class="muted">{{ t('agentSettings.usedNone') }}</span>
                <span v-for="part in usedParts(row.used)" :key="part.key" class="src-tag" style="margin-right: 4px">{{ usedLabel(part) }}</span>
              </td>
              <td class="nowrap"><div class="row-actions">
                <button class="link" @click="openRemoteEditor(row)">{{ t('common.edit') }}</button>
                <button class="danger" @click="doDeleteRemote(row)">{{ t('common.delete') }}</button>
              </div></td>
            </template>
            <template v-else>
              <td class="nowrap">{{ row.icon || '🤖' }}
                <button class="link mono" :title="row.name" @click="openDetail(row)">{{ row.display_name || row.name }}</button>
                <span v-if="row.display_name && row.display_name !== row.name" class="mono muted small" style="margin-left: 4px">{{ row.name }}</span>
                <span v-if="row.internal" class="src-tag" style="margin-left: 4px" :title="t('agentSettings.internalHint')">{{ t('agentSettings.internal') }}</span></td>
              <td class="nowrap"><span class="src-tag" :class="{ agent: rowSource(row) === 'project' }"
                :title="rowSource(row) === 'shadowed' ? t('agentSettings.shadowedHint') : ''">{{ sourceLabel(row) }}</span></td>
              <td>{{ row.description || (row.errors || []).join('；') || '—' }}</td>
              <td class="small">{{ modelCell(row) }}</td>
              <td class="nowrap small">
                <span v-if="row.computer" class="pc-chip" :class="{ offline: computerBad(row.computer), missing: !row.computer.exists }"
                      :title="row.computer.name + '（' + row.computer.id + '）· ' + computerLabel(row.computer)">
                  <UiIcon name="monitor" :size="12" /> {{ row.computer.name }}
                </span>
                <span v-else class="muted">—</span>
              </td>

              <td class="nowrap">
                <span class="tag" :class="agentStatus(row)">{{ statusLabel(row) }}</span>
                <span v-if="statusTitle(row)" class="small muted" :title="statusTitle(row)"> ⓘ</span>
              </td>
              <td class="small">
                <span v-if="!usedParts(row.used).length" class="muted">{{ t('agentSettings.usedNone') }}</span>
                <span v-for="part in usedParts(row.used)" :key="part.key" class="src-tag" style="margin-right: 4px">{{ usedLabel(part) }}</span>
              </td>
              <td class="nowrap"><div class="row-actions">
                <button class="link" @click="openDetail(row)">{{ t('agentSettings.openDetail') }}</button>
                <button v-if="!row.system && row.path" class="link" @click="copyProject(row)">{{ t('agentSettings.copy') }}</button>
                <button v-else-if="row.system" class="danger" @click="doDelete(row)">{{ t('common.delete') }}</button>
              </div></td>
            </template>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- 新建 agent：一个小弹窗 -->
  <div v-if="creating" class="modal-mask fit">
    <div class="modal agent-dialog">
      <div class="modal-head">
        <h3>{{ t('agentSettings.newTitle') }}</h3>
        <span class="spacer"></span>
        <button class="ghost" @click="creating = false">{{ t('common.close') }}</button>
      </div>
      <p v-if="formError" class="error-text small">{{ formError }}</p>
      <label class="field">
        <span class="field-label">{{ t('agentSettings.newName') }}</span>
        <input v-model="newName" class="mono" :placeholder="t('agentSettings.newNameHint')" @keyup.enter="doCreate" />
      </label>
      <div class="modal-foot">
        <button class="ghost" @click="creating = false">{{ t('common.cancel') }}</button>
        <button :disabled="!newName.trim() || busy" @click="doCreate">{{ t('common.confirm') }}</button>
      </div>
    </div>
  </div>

  <!-- 导入 agent：路径与 YAML 两种模式在弹窗里选 -->
  <div v-if="importing" class="modal-mask fit">
    <div class="modal agent-dialog">
      <div class="modal-head">
        <h3>{{ t('agentSettings.importTitle') }}</h3>
        <span class="spacer"></span>
        <button class="ghost" @click="importing = false">{{ t('common.close') }}</button>
      </div>
      <p v-if="formError" class="error-text small">{{ formError }}</p>
      <label class="field">
        <span class="field-label">{{ t('agentSettings.importModeLabel') }}</span>
        <select v-model="importMode">
          <option value="path">{{ t('agentSettings.importPath') }}</option>
          <option value="yaml">{{ t('agentSettings.importYaml') }}</option>
        </select>
      </label>
      <label v-if="importMode === 'yaml'" class="field">
        <span class="field-label">{{ t('agentSettings.newName') }}</span>
        <input v-model="importName" class="mono" :placeholder="t('agentSettings.newNameHint')" />
      </label>
      <label class="field">
        <span class="field-label">{{ importMode === 'path' ? t('agentSettings.importPath') : t('agentSettings.importYaml') }}</span>
        <input v-if="importMode === 'path'" v-model="importValue" class="mono" :placeholder="t('agentSettings.pathPlaceholder')" />
        <textarea v-else v-model="importValue" rows="8" class="mono" :placeholder="t('agentSettings.yamlPlaceholder')"></textarea>
      </label>
      <div class="modal-foot">
        <button class="ghost" @click="importing = false">{{ t('common.cancel') }}</button>
        <button :disabled="!importValue.trim() || busy || (importMode === 'yaml' && !importName.trim())" @click="doImport">{{ t('common.confirm') }}</button>
      </div>
    </div>
  </div>

  <!-- 提示词预览：和对话「会话信息」同款的居中弹窗 -->
  <div v-if="preview" class="modal-mask fit">
    <div class="modal info-modal preview-modal">
      <div class="modal-head">
        <h3>{{ t('tasks.promptPreview') }}</h3>
        <span class="spacer"></span>
        <button class="ghost" @click="preview = null">{{ t('common.close') }}</button>
      </div>
      <PromptSections :sections="[{ key: 'system', title: t('tasks.previewSystem'), blocks: [{ text: preview.system_prompt }] },
        { key: 'skills', title: t('agentSettings.skillsTitle'), blocks: [{ text: preview.skill_files?.map((s) => s.name).join('\n') || '' }] }]" />
    </div>
  </div>

  <!-- 编辑弹窗（AgentEditor）：表单/YAML 两页签、分区行、Skills/MCP 多选。 -->
  <AgentEditor v-if="editing" :agent="detail" :cwd="cwd" @saved="onEditorSaved" @close="editing = false" />

  <!-- 远程 A2A Agent 添加/编辑弹窗（票 15，spec 0149 §5）。 -->
  <RemoteAgentEditor v-if="remoteEditing" :agent="remoteEditing.name ? remoteEditing : null"
                     @saved="onRemoteSaved" @close="remoteEditing = null" />

  <div v-if="copyFrom" class="modal-mask fit">
    <div class="modal">
      <div class="modal-head"><h3>{{ t('agentSettings.copyTitle') }}</h3></div>
      <p v-if="formError" class="error-text small">{{ formError }}</p>
      <p class="hint">{{ t('agentSettings.copyHint', { name: copyFrom.name }) }}</p>
      <input v-model="copyName" class="mono" :placeholder="t('agentSettings.newName')" />
      <div class="modal-foot"><button class="ghost" @click="copyFrom = null">{{ t('common.cancel') }}</button>
        <button :disabled="!copyName.trim()" @click="doCopy">{{ t('common.copy') }}</button></div>
    </div>
  </div>

  <div v-if="dirPicker"><DirPicker @close="dirPicker = false" @pick="(p) => { cwd = p; dirPicker = false; load() }" /></div>
</template>
