<script setup>
// A2A 对话页（票 10，`#/agents/a2a-sessions`，UI 规范 §4）：自定义 Agent 的
// A2A 对话只读列表 + 顶部按 agent 的提示词预览。查看器与接入页同一个
// SessionViewer（只读、轮次默认收起、可流式）；面板不在这里发消息，
// 允许清单里的写操作入口也不暴露（spec §3.4）。
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, listen } from '../api'
import { t } from '../i18n'
import { midEllipsis } from '../util'
import { previewQuery, previewTabs } from '../a2a'
import { copyText } from '../clipboard'
import RelTime from '../components/RelTime.vue'
import SessionViewer from '../components/SessionViewer.vue'
import StatusBadge from '../components/StatusBadge.vue'
import UiIcon from '../components/UiIcon.vue'
import A2aPromptPreview from '../components/A2aPromptPreview.vue'

const items = ref([])
const loaded = ref(false)
const error = ref('')
const agents = ref([]) // GET /api/a2a/agents，用于展示名/图标与预览页签
const agentsError = ref('')

async function load() {
  error.value = ''
  try {
    const out = await api.get('/a2a/sessions')
    items.value = out.items || out || []
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    loaded.value = true
  }
}
async function loadAgents() {
  agentsError.value = ''
  try {
    agents.value = await api.get('/a2a/agents')
  } catch (e) {
    agentsError.value = e.message
  }
}
onMounted(() => {
  load()
  loadAgents()
})

// 会话有新动静（轮次开始/结束）就重读列表；最多半秒一次，与接入页一致。
let soon = null
function loadSoon() {
  soon ||= setTimeout(() => {
    soon = null
    load()
  }, 500)
}
let stopListening = null
onMounted(() => {
  stopListening = listen('/stream', (ev) => ev.type === 'status' && loadSoon())
})
onUnmounted(() => {
  stopListening?.()
  clearTimeout(soon)
})

const agentRows = computed(() => (Array.isArray(agents.value) ? agents.value : agents.value.items || []))
const info = (name) => agentRows.value.find((r) => r.name === name)
const shownName = (row) => info(row.agent)?.display_name || row.agent
const agentIcon = (row) => info(row.agent)?.icon || '🤖'

// —— 顶部提示词预览条（§4.1） ——
const tabs = computed(() => previewTabs(agentRows.value))
const preview = ref(null) // { query, title, icon, hintKind }
function openTab(tab) {
  preview.value = { query: previewQuery(tab), title: tab.kind === 'agent' && tab.agent === 'main' ? t('a2a.generalAgent') : tab.agent, icon: tab.icon, hintKind: tab.agent === 'main' ? 'main' : 'custom' }
}

// —— 列表与只读查看弹窗（§4.2–§4.3） ——
const viewing = ref(null)
function open(row) {
  viewing.value = row
}
function close() {
  viewing.value = null
}
async function copyContext(row) {
  await copyText(row.context_id || '')
}
const refreshBusy = ref(false)
async function refresh() {
  refreshBusy.value = true
  await Promise.all([load(), loadAgents()])
  refreshBusy.value = false
}
</script>

<template>
  <div class="card ag-preview-bar">
    <div class="row" style="flex-wrap: wrap">
      <strong style="font-size: 13.5px">{{ t('a2a.previewBarTitle') }}</strong>
      <span class="hint" style="margin: 0">{{ t('a2a.previewBarHint') }}</span>
      <span class="spacer"></span>
      <div class="agent-tabs">
        <button
          v-for="tab in tabs"
          :key="tab.agent"
          type="button"
          :disabled="agentsError !== ''"
          @click="openTab(tab)"
        >
          {{ tab.icon }} {{ tab.agent === 'main' ? t('a2a.generalAgent') : shownName({ agent: tab.agent }) }}
          <span v-if="tab.agent === 'main' && !tab.published" class="badge muted-badge">{{ t('a2a.notPublished') }}</span>
        </button>
      </div>
    </div>
    <p v-if="agentsError" class="error-text" style="margin: 6px 0 0">
      {{ agentsError }}
      <button class="ghost small" @click="loadAgents">{{ t('common.refresh') }}</button>
    </p>
    <!-- 通用 Agent 的 A2A 消息是智能体任务，不在此列表（§4.1 第二行） -->
    <p class="hint ag-sessions-note">
      {{ t('a2a.sessionsNoteMain') }}
      <a href="#/agents/tasks">{{ t('a2a.tasksLink') }}</a>
    </p>
  </div>

  <div class="card">
    <div class="row" style="flex-wrap: nowrap">
      <h2 style="margin: 0">{{ t('a2a.sessionsTitle') }}</h2>
      <span class="badge" :class="items.length ? 'available' : 'disabled'">{{ t('a2a.sessionsCount', { n: items.length }) }}</span>
      <span class="spacer"></span>
      <button class="ghost small" :disabled="refreshBusy" @click="refresh">
        <UiIcon :name="refreshBusy ? 'loader' : 'repeat'" :size="13" /> {{ t('common.refresh') }}
      </button>
    </div>
    <p class="hint">{{ t('a2a.sessionsHint') }}</p>

    <p v-if="error" class="error-text">{{ error }} <button class="ghost small" @click="load">{{ t('common.refresh') }}</button></p>
    <div v-else-if="!loaded" class="history-loading"><UiIcon name="loader" :size="14" /> {{ t('common.loading') }}</div>

    <div v-else-if="!items.length" class="ag-empty">
      <UiIcon name="message" :size="22" />
      <span>{{ t('a2a.sessionsEmpty') }}</span>
      <span class="hint" style="margin: 0">{{ t('a2a.sessionsEmptyHint') }}</span>
    </div>

    <div v-else class="table-wrap">
      <table class="ag-sessions-table">
        <thead>
          <tr>
            <th>{{ t('a2a.colAgent') }}</th>
            <th>{{ t('a2a.colSession') }}</th>
            <th>{{ t('a2a.colToken') }}</th>
            <th class="nowrap">{{ t('a2a.colTurns') }}</th>
            <th class="nowrap">{{ t('a2a.colLast') }}</th>
            <th>{{ t('a2a.colStatus') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in items" :key="row.id" class="clickable" tabindex="0" @click="open(row)" @keydown.enter.prevent="open(row)" @keydown.space.prevent="open(row)">
            <td><span class="ag-chip">{{ agentIcon(row) }} {{ shownName(row) }}</span></td>
            <td style="min-width: 0">
              <strong class="ellipsis" :title="row.title || ''">{{ row.title || t('a2a.unnamed') }}</strong>
              <div class="mono small muted ellipsis" :title="row.context_id || ''" @click.stop="copyContext(row)">{{ midEllipsis(row.context_id || '') }}</div>
            </td>
            <td class="mono small ellipsis" style="max-width: 160px" :title="row.token_name || ''">{{ row.token_name || '—' }}</td>
            <td class="nowrap">{{ row.turns }}</td>
            <td class="small nowrap"><RelTime :ts="row.updated_at" /></td>
            <td><StatusBadge :status="row.status" /></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- 按 agent 的提示词预览（?agent=…，通用 Agent 走 ?agent=main） -->
  <A2aPromptPreview v-if="preview" v-bind="preview" @close="preview = null" />

  <!-- 只读查看弹窗：头部不带任何写操作按钮（§4.3；spec §3.4 面板对 A2A 会话只读） -->
  <div v-if="viewing" class="modal-mask fit">
    <div class="modal integration-viewer">
      <div class="row ag-viewer-head" style="flex-wrap: nowrap">
        <div style="min-width: 0">
          <div class="row" style="flex-wrap: nowrap; gap: 8px">
            <span class="ag-chip">{{ agentIcon(viewing) }} {{ shownName(viewing) }}</span>
            <strong class="ellipsis" :title="viewing.title || ''">{{ viewing.title || t('a2a.unnamed') }}</strong>
          </div>
          <div class="mono small muted ellipsis ag-viewer-sub" :title="'contextId: ' + (viewing.context_id || '') + ' · ' + (viewing.token_name || '')">
            contextId: {{ midEllipsis(viewing.context_id || '', 40) }} · {{ t('a2a.colToken') }} {{ viewing.token_name || '—' }}
          </div>
        </div>
        <span class="spacer"></span>
        <span class="badge disabled">{{ t('a2a.viewerReadOnly') }}</span>
        <button class="ghost" @click="preview = { query: previewQuery({ kind: 'session', id: viewing.id }), title: shownName(viewing), icon: agentIcon(viewing), hintKind: 'session' }">
          {{ t('a2a.previewBtn') }}
        </button>
        <button class="ghost" @click="close">{{ t('common.close') }}</button>
      </div>
      <!-- 文案按 @ux-designer/@ui-designer 定稿（decision-log §8）：严格只读，写操作去调用方/子智能体任务页 -->
      <div class="ag-notice compact">{{ t('a2a.viewerNotice') }}</div>
      <SessionViewer :key="viewing.id" :session-id="viewing.id" />
    </div>
  </div>
</template>
