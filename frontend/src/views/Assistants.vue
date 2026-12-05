<script setup>
// The assistant tab (ADR 0073): the resident sentinel's conversation and a
// composer docked at the bottom. The page fills the viewport (ADR 0074): the
// turn list takes the space between the top bar and the composer and scrolls
// on its own; the composer is the chat one (three rows, Enter to send, the
// context meter); every turn is a list row that expands on click. The turn
// history is the wake-up record: every turn here began with a webhook event, a
// message typed here, or an idle heartbeat.
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, listen } from '../api'
import { t } from '../i18n'
import { copyText } from '../clipboard'
import { askConfirm } from '../confirm'
import { fmtContext, fmtTime, promptSectionsText } from '../util'
import PromptSections from '../components/PromptSections.vue'
import SessionViewer from '../components/SessionViewer.vue'

const info = ref(null)
const error = ref('')
const loaded = ref(false)
const text = ref('')
const sending = ref(false)
const note = ref('')
const ctx = ref(null) // the session's context usage, emitted by the viewer (ADR 0074)

async function load() {
  try {
    info.value = await api.get('/assistant')
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    loaded.value = true
  }
  loadQueue()
}
onMounted(load)

// A turn moving changes the top bar's picture; read it again, at most every
// half second.
let soon = null
function loadSoon() {
  soon ||= setTimeout(() => {
    soon = null
    load()
  }, 500)
}
let stopListening = null
onMounted(() => {
  stopListening = listen('/stream', (ev) => {
    if (ev.type === 'status' || ev.type === 'assistant_queue') loadSoon()
    if (ev.type === 'assistant_notice') notify(ev.data?.text || '')
  })
})
onUnmounted(() => {
  stopListening?.()
  clearTimeout(soon)
})

const enabled = computed(() => !!info.value?.enabled)
const sessionId = computed(() => info.value?.session_id || '')

// The pending-queue dialog (ADR 0078): the badge opens it; the contents ride
// along with load() (the /stream status events), so a drain updates the open
// dialog the same way it updates the badge.
const QUEUE_KINDS = {
  instruction: 'assistants.queueKindInstruction', event: 'assistants.queueKindEvent',
  panel: 'assistants.queueKindPanel', inspection: 'assistants.queueKindInspection',
}
// The items of one turn come together (ADR 0104): a note starts each turn of more than one
const startsTurn = (i) => queueItems.value[i].turn_size > 1 && (i === 0 || queueItems.value[i - 1].turn !== queueItems.value[i].turn)
const queueOpen = ref(false)
const queueLoading = ref(false)
const queueLoaded = ref(false)
const queueError = ref('')
const queueItems = ref([])

async function openQueue() {
  queueOpen.value = true
  queueLoaded.value = false
  queueItems.value = []
  queueError.value = ''
  await loadQueue()
}

async function loadQueue() {
  if (!queueOpen.value) return
  queueLoading.value = true
  try {
    const out = await api.get('/assistant/queue')
    queueItems.value = out.items
    queueLoaded.value = true
  } catch (e) {
    queueError.value = e.message
  } finally {
    queueLoading.value = false
  }
}

// Cancel one queued event (ADR 0079): ask first — a reminder (yellow, ADR 0089),
// since a queued event is only a message not handled yet — then DELETE, then
// refresh the badge and the dialog together: the queue has no stream event.
async function cancelQueued(item) {
  if (!(await askConfirm({ tone: 'warn', message: t('assistants.queueCancelConfirm') }))) return
  try {
    await api.del(`/assistant/queue/${item.id}`)
    queueError.value = ''
  } catch (e) {
    queueError.value = e.message
  }
  load()
}

// The prompt preview (ADR 0083): what a turn of the assistant session would be
// given under the settings of right now, like the other two previews (ADR
// 0033/0058). The trigger picks the mode paragraph (ADR 0073): the system
// prompt differs with it, and so does the user message sample, so the modal
// can switch between the two triggers.
const preview = ref(null)
const previewTrigger = ref('input')
const previewCopied = ref(false)
async function openPreview(trigger) {
  previewTrigger.value = trigger
  preview.value = { loading: true }
  previewCopied.value = false
  try {
    preview.value = await api.get('/assistant/prompt-preview?trigger=' + trigger)
  } catch (e) {
    preview.value = { error: e.message }
  }
}
function toolGroupsText(g, short) {
  if (!g) return ''
  const state = (on) => t(on ? 'tasks.previewOn' : 'tasks.previewOff')
  const args = { builtin: g.builtin, mcp: g.system_mcp, mcpState: state(g.system_mcp_on), skills: g.system_skills, skillsState: state(g.system_skills_on) }
  return short ? ' · ' + t('tasks.previewToolGroups', args) : t('assistants.previewToolGroupsNote', args)
}
const previewSections = computed(() => {
  const p = preview.value
  if (!p || !p.system_prompt) return []
  const userNote = (i) => previewTrigger.value === 'heartbeat'
    ? t('assistants.previewUserHeartbeat', { n: i + 1, total: (p.user_blocks || []).length })
    : t(['assistants.previewUserPanel', 'assistants.previewUserInstruction', 'assistants.previewUserEvent'][i] || 'assistants.previewUserEvent')
  return [
    { key: 'system', title: t('tasks.previewSystem'), blocks: [{ note: t('assistants.previewSystemNote'), text: p.system_prompt }] },
    { key: 'user', title: t('tasks.previewUser'), blocks: (p.user_blocks || []).map((b, i) => ({ note: userNote(i), text: b.text })) },
    { key: 'tools', title: t('tasks.previewTools') + toolGroupsText(p.tool_groups, true), blocks: [{ note: toolGroupsText(p.tool_groups, false), text: p.tools }] },
  ]
})
async function copyPreview() {
  if (await copyText(promptSectionsText(previewSections.value))) {
    previewCopied.value = true
    setTimeout(() => (previewCopied.value = false), 2000)
  }
}

function notify(message) {
  if (!message) return
  note.value = message
  if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission()
  if ('Notification' in window && Notification.permission === 'granted') {
    const n = new Notification('mrouteagent值守通知', { body: message })
    n.onclick = () => { window.focus(); location.hash = '#/assistants' }
  }
  setTimeout(() => { if (note.value === message) note.value = '' }, 8000)
}

async function send() {
  const body = text.value.trim()
  if (!body || !enabled.value || sending.value) return
  sending.value = true
  note.value = ''
  try {
    const out = await api.post('/assistant/message', { text: body })
    text.value = ''
    if (out.queued) note.value = t('assistants.queuedNote')
  } catch (e) {
    error.value = e.message
  } finally {
    sending.value = false
  }
}

async function stop() {
  try {
    await api.post('/assistant/stop')
    await load()
  } catch (e) {
    error.value = e.message
  }
}

// When the next idle patrol falls due (ADR 0087). An absolute clock time, not
// "in 12 minutes": the page reloads only on status events, so a relative
// wording would be stale between two loads (same reason as Chat.vue's fmtClock).
function fmtClock(ts) {
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const patrolText = computed(() => info.value?.next_patrol_at
  ? t('assistants.nextPatrol', { time: fmtClock(info.value.next_patrol_at) })
  : t('assistants.nextPatrolOff'))

// Enter 发送、Shift+Enter 换行；输入法组词中不发送（同对话页 Chat.vue 的判定，ADR 0074）。
function onKey(e) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}
</script>

<template>
  <div class="auto-page">
    <div class="auto-head">
      <div class="row" style="flex-wrap: nowrap">
        <h2 style="margin: 0">{{ t('assistants.title') }}</h2>
        <span v-if="info && enabled" class="badge" :class="info.in_window ? 'succeeded' : 'muted-badge'"
              :title="info.in_window ? '' : t('assistants.outOfWindow')">{{ info.in_window ? t('assistants.inWindow') : t('assistants.outOfWindow') }}</span>
        <button v-if="info && enabled" type="button" class="badge muted-badge" :title="t('assistants.queueTitle')" @click="openQueue">{{ info.queue_length ? t('assistants.queueN', { n: info.queue_length }) : t('assistants.queueEmpty') }}</button>
        <button type="button" class="ghost" @click="openPreview(previewTrigger)">{{ t('tasks.promptPreview') }}</button>
        <a class="ghost" href="#/settings/assistant">{{ t('assistants.settings') }}</a>
      </div>
      <p class="hint auto-hint">{{ t('assistants.tabHint') }}</p>
    </div>
    <p v-if="error" class="error-text">{{ error }}</p>
    <template v-if="info && enabled">
      <p v-if="!sessionId" class="muted auto-none">{{ t('assistants.noSession') }}</p>
      <SessionViewer v-else :key="sessionId" :session-id="sessionId" variant="rows" @context="ctx = $event" />
      <form class="composer" @submit.prevent="send">
        <div v-if="note" class="composer-note" role="status"><span>{{ note }}</span></div>
        <div class="editor-wrap">
          <textarea v-model="text" rows="3" :placeholder="t('assistants.inputPlaceholder')" @keydown="onKey"></textarea>
        </div>
        <div class="composer-row">
          <div v-if="ctx" class="ctx" :title="t('detail.context')">
            <div class="small muted">{{ t('detail.context') }} {{ fmtContext(ctx.tokens, ctx.window) }}</div>
            <div class="meter"><div :class="{ hot: ctx.pct >= 85 }" :style="{ width: ctx.pct + '%' }"></div></div>
          </div>
          <span class="spacer"></span>
          <span class="small muted" :title="t('assistants.nextPatrolHint')">{{ patrolText }}</span>
          <button v-if="info?.running_task_ids?.length" type="button" class="danger" @click="stop">{{ t('chat.stop') }}</button>
          <button type="submit" :disabled="!text.trim() || sending">{{ t('chat.send') }}</button>
        </div>
      </form>
    </template>
    <p v-else-if="loaded && info && !enabled" class="muted">{{ t('assistants.offHint') }}</p>

    <div v-if="queueOpen" class="modal-mask fit" @click.self="queueOpen = false">
      <div class="modal info-modal queue-modal">
        <div class="row" style="flex-wrap: nowrap">
          <h2 style="margin: 0">{{ t('assistants.queueTitle') }}<span v-if="info" class="muted small"> · {{ info.queue_length }}</span></h2>
          <span class="spacer"></span>
          <button class="ghost" @click="queueOpen = false">{{ t('common.close') }}</button>
        </div>
        <p v-if="queueLoading && !queueLoaded" class="muted">{{ t('common.loading') }}</p>
        <p v-else-if="queueError" class="error-text">{{ queueError }}</p>
        <p v-else-if="!queueItems.length" class="muted">{{ t('assistants.queueNone') }}</p>
        <div v-else class="queue-list">
          <template v-for="(item, i) in queueItems" :key="item.id">
          <p v-if="startsTurn(i)" class="muted small queue-turn">{{ t('assistants.queueTurn', { n: item.turn_size }) }}</p>
          <div class="queue-item" :class="{ 'in-turn': item.turn_size > 1 }">
            <div class="row" style="flex-wrap: nowrap">
              <span class="badge muted-badge">{{ t(QUEUE_KINDS[item.kind] || 'assistants.queueKindPanel') }}</span>
              <span v-if="item.priority != null" class="badge">{{ t('assistants.queuePriority', { n: item.priority }) }}</span>
              <span class="muted small">{{ fmtTime(item.at) }}</span>
              <span class="spacer"></span>
              <button class="ghost" @click="cancelQueued(item)">{{ t('common.cancel') }}</button>
            </div>
            <div class="queue-text">{{ item.text }}</div>
          </div>
          </template>
        </div>
      </div>
    </div>

    <div v-if="preview" class="modal-mask fit" @click.self="preview = null">
      <div class="modal info-modal preview-modal">
        <div class="row" style="flex-wrap: nowrap">
          <h2 style="margin: 0">{{ t('tasks.promptPreview') }}<span v-if="preview.tokens" class="muted small"> · {{ t('tasks.previewTokens', { n: preview.tokens.toLocaleString() }) }}</span></h2>
          <span class="spacer"></span>
          <button type="button" class="ghost" :class="{ active: previewTrigger === 'heartbeat' }" @click="openPreview('heartbeat')">{{ t('assistants.heartbeat') }}</button>
          <button type="button" class="ghost" :class="{ active: previewTrigger === 'input' }" @click="openPreview('input')">{{ t('assistants.triggerInput') }}</button>
          <button v-if="previewSections.length" class="ghost" @click="copyPreview">{{ previewCopied ? t('common.copied') : t('common.copy') }}</button>
          <button class="ghost" @click="preview = null">{{ t('common.close') }}</button>
        </div>
        <p v-if="preview.loading" class="muted">{{ t('common.loading') }}</p>
        <p v-else-if="preview.error" class="error-text">{{ preview.error }}</p>
        <template v-else>
          <p class="hint" style="margin: 0 0 10px">{{ t('assistants.previewHint', { cwd: preview.cwd }) }}</p>
          <PromptSections :sections="previewSections" :variables="preview.variables" />
        </template>
      </div>
    </div>
  </div>
</template>
