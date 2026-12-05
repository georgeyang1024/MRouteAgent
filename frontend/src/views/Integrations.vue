<script setup>
// The integration page (ADR 0057): every session an outside program opened
// through the integration API, newest message first, kept current while turns
// move. A row opens the session read-only in a dialog; messages only come in
// through the integration API, so there is no editor anywhere here.
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, listen } from '../api'
import { t } from '../i18n'
import { midEllipsis, promptSectionsText } from '../util'
import { copyText } from '../clipboard'
import { askConfirm } from '../confirm'
import Pager from '../components/Pager.vue'
import PromptSections from '../components/PromptSections.vue'
import RelTime from '../components/RelTime.vue'
import SessionViewer from '../components/SessionViewer.vue'
import StatusBadge from '../components/StatusBadge.vue'

const items = ref([])
const total = ref(0)
const page = ref(0)
const size = ref(50)
const error = ref('')
const loaded = ref(false)
const viewing = ref(null) // the row whose session the dialog shows
const viewed = ref(null) // that session, as the viewer last read it
const stopping = ref(false)
const cancellingQueued = ref(false)

async function load() {
  try {
    const out = await api.get(`/integrations/sessions?limit=${size.value}&offset=${page.value * size.value}`)
    items.value = out.items
    total.value = out.total
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    loaded.value = true
  }
}

// Any task moving may be a turn of one of these sessions: read the list again,
// at most every half second.
let soon = null
function loadSoon() {
  soon ||= setTimeout(() => {
    soon = null
    load()
    if (viewing.value && viewed.value) loadTurns()
  }, 500)
}

let stopListening = null
onMounted(() => {
  load()
  stopListening = listen('/stream', (ev) => ev.type === 'status' && loadSoon())
})
onUnmounted(() => {
  stopListening?.()
  clearTimeout(soon)
})
watch([page, size], load)

function open(row) {
  viewed.value = null
  detailTurns.value = []
  viewing.value = row
  stopping.value = false
  cancellingQueued.value = false
}
function close() {
  viewing.value = null
  viewed.value = null
  detailTurns.value = []
  stopping.value = false
  cancellingQueued.value = false
}

// ADR 0095: SessionViewer 的 loaded 事件只带 session（id/title/cwd/source），组件
// 也没有暴露轮次状态；按钮的可用性另用查看器自己的 /sessions/{id}/turns 读。
const detailTurns = ref([])
const runningTurn = computed(() => viewed.value && detailTurns.value.find((b) => b.status === 'running'))
const queuedTurns = computed(() => viewed.value ? detailTurns.value.filter((b) => b.status === 'queued') : [])
async function loadTurns() {
  if (!viewing.value) return
  try {
    const out = await api.get(`/sessions/${viewing.value.id}/turns?limit=200`)
    detailTurns.value = out.items
  } catch (e) {
    // The list's own error line already tells the reader what went wrong.
  }
}

async function panelAction(kind) {
  if (!viewing.value) return
  // 排队消息一次性取消，黄「提醒」语气；停止当前回复同对话页，直接停（ADR 0089）
  if (kind === 'queued' && !(await askConfirm({ tone: 'warn', message: t('integrations.cancelQueuedConfirm', { n: queuedTurns.value.length }) }))) return
  const busy = kind === 'stop' ? stopping : cancellingQueued
  busy.value = true
  try {
    await api.post(`/integrations/sessions/${viewing.value.id}/${kind === 'stop' ? 'stop' : 'cancel-queued'}`)
    error.value = ''
    await load() // the list's status badge changes when the turns end
    await loadTurns()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

async function remove(row) {
  // A session delete only moves it to the recycle bin: a reminder, not a warning (ADR 0089).
  if (!(await askConfirm({ tone: 'warn', message: t('common.confirmDelete', { name: row.name || row.title || row.conversation }) }))) return
  try {
    await api.del('/sessions/' + row.id)
    if (viewing.value?.id === row.id) close()
    await load()
  } catch (e) {
    error.value = e.message
  }
}

const label = (row) => row.name || row.title || row.conversation

// -- prompt preview (ADR 0058) ---------------------------------------------------
// What a turn of an integration session would be given under the integration
// settings of right now, like the AgentTask page's preview (ADR 0033): every
// integration session runs under the same settings, so one preview covers all.
const preview = ref(null)
const copied = ref(false)
async function openPreview() {
  preview.value = { loading: true }
  copied.value = false
  try {
    preview.value = await api.get('/integrations/prompt-preview')
  } catch (e) {
    preview.value = { error: e.message }
  }
}
function toolGroupsText(g, short) {
  if (!g) return ''
  const state = (on) => t(on ? 'tasks.previewOn' : 'tasks.previewOff')
  const args = { builtin: g.builtin, mcp: g.system_mcp, mcpState: state(g.system_mcp_on), skills: g.system_skills, skillsState: state(g.system_skills_on) }
  return short ? ' · ' + t('tasks.previewToolGroups', args) : t('integrations.previewToolGroupsNote', args)
}
const previewSections = computed(() => {
  const p = preview.value
  if (!p || !p.system_prompt) return []
  return [
    { key: 'system', title: t('tasks.previewSystem'), blocks: [{ text: p.system_prompt }] },
    { key: 'user', title: t('tasks.previewUser'), blocks: [{ note: t('integrations.previewUserNote'), text: p.user_message }] },
    { key: 'tools', title: t('tasks.previewTools') + toolGroupsText(p.tool_groups, true), blocks: [{ note: toolGroupsText(p.tool_groups, false), text: p.tools }] },
  ]
})
async function copyPreview() {
  if (await copyText(promptSectionsText(previewSections.value))) {
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  }
}
</script>

<template>
  <div class="card">
    <div class="row" style="flex-wrap: nowrap">
      <h2 style="margin: 0">{{ t('integrations.title') }}</h2>
      <span class="spacer"></span>
      <button class="ghost" @click="openPreview">{{ t('tasks.promptPreview') }}</button>
    </div>
    <p class="hint">{{ t('integrations.hint') }}</p>
    <p v-if="error" class="error-text">{{ error }}</p>
    <p v-if="loaded && !items.length && !error" class="muted">{{ t('integrations.empty') }}</p>
    <table v-if="items.length" class="integration-list">
      <thead>
        <tr>
          <th>{{ t('integrations.source') }}</th>
          <th>{{ t('integrations.conversation') }}</th>
          <th>{{ t('integrations.lastMessage') }}</th>
          <th>{{ t('integrations.status') }}</th>
          <th class="shrink">{{ t('common.actions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in items" :key="row.id" class="clickable" @click="open(row)">
          <td class="nowrap">{{ row.source_name }}</td>
          <td>
            <strong>{{ label(row) }}</strong>
            <span v-if="!row.current" class="badge muted-badge" :title="t('integrations.replacedHint')">{{ t('integrations.replaced') }}</span>
            <div class="mono small muted ellipsis" :title="row.conversation">{{ midEllipsis(row.conversation) }}</div>
          </td>
          <td class="small">
            <template v-if="row.last_message_at">
              {{ row.last_sender }} · <span class="muted"><RelTime :ts="row.last_message_at" /></span>
            </template>
            <span v-else class="muted"><RelTime :ts="row.created_at" /></span>
          </td>
          <td><StatusBadge v-if="row.status" :status="row.status" /></td>
          <td class="nowrap shrink">
            <button class="danger" @click.stop="remove(row)">{{ t('common.delete') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="page" v-model:size="size" :total="total" />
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
        <p class="hint" style="margin: 0 0 10px">{{ t('integrations.previewHint', { cwd: preview.cwd }) }}</p>
        <PromptSections :sections="previewSections" :variables="preview.variables" />
      </template>
    </div>
  </div>

  <div v-if="viewing" class="modal-mask fit" @click.self="close">
    <div class="modal integration-viewer">
      <div class="row" style="flex-wrap: nowrap">
        <div style="min-width: 0">
          <strong>{{ viewing.source_name }} · {{ label(viewing) }}</strong>
          <div v-if="viewed" class="mono small muted ellipsis" :title="viewed.cwd">{{ midEllipsis(viewed.cwd) }}</div>
        </div>
        <span class="spacer"></span>
        <!-- ADR 0095: 接入方发来的轮次能在详情里停掉/取消排队，消息本身仍只读 -->
        <button class="danger" :disabled="!runningTurn || stopping" @click="panelAction('stop')">{{ t('integrations.stopTurn') }}</button>
        <button class="warn" :disabled="!queuedTurns.length || cancellingQueued" @click="panelAction('queued')">{{ t('integrations.cancelQueued', { n: queuedTurns.length }) }}</button>
        <span class="small muted nowrap">{{ t('integrations.readOnly') }}</span>
        <button class="ghost" @click="close">{{ t('common.close') }}</button>
      </div>
      <SessionViewer :key="viewing.id" :session-id="viewing.id" @loaded="(s) => { viewed = s; loadTurns() }" />
    </div>
  </div>
</template>
