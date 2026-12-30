<script setup>
// A2A 设置页（票 10，`#/agents/a2a`，UI 规范 §3）：接口地址与用法 +
// 逐 agent「经 A2A 对外」开关。通用 Agent 的开关是系统设置 `a2a_main`
//（写 PUT /api/settings），自定义 Agent 写它 YAML 的 `a2a` 键
//（PUT /api/agents/system/{name}）。接口契约见 spec §5。
import { computed, onMounted, ref } from 'vue'
import { api, permissions } from '../api'
import { t } from '../i18n'
import { copyText } from '../clipboard'
import { a2aBase, addressRows, cardUrl, endpointFromCard, EXAMPLE_AGENT_PLACEHOLDER, exampleAgent, rpcExample, httpExample, toggleBlocked, toggleWrite } from '../a2a'
import UiIcon from '../components/UiIcon.vue'
import A2aPromptPreview from '../components/A2aPromptPreview.vue'

const loaded = ref(false)
const error = ref('')
const apiOn = ref(true) // meta.api_enabled：没有勾「API 接入」的令牌时提示外部进不来
const publicUrl = ref('')
const rows = ref([]) // GET /api/a2a/agents

const base = computed(() => a2aBase(publicUrl.value, location.origin))

async function load() {
  error.value = ''
  try {
    const [meta, settings, agents] = await Promise.all([api.get('/meta'), api.get('/settings'), api.get('/a2a/agents')])
    apiOn.value = !!meta.api_enabled
    publicUrl.value = settings.public_url || ''
    rows.value = Array.isArray(agents) ? agents : agents.items || []
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    loaded.value = true
  }
}
onMounted(load)

const published = computed(() => rows.value.filter((r) => r.a2a))

// —— 地址行与调用示例 ——
const addrRows = computed(() => addressRows(rows.value, base.value))
const demoAgent = computed(() => exampleAgent(rows.value))
const rpcText = computed(() =>
  rpcExample({ base: base.value, agent: demoAgent.value, text: t('a2a.exampleText'), contextNote: t('a2a.exampleContextNote') }),
)
const httpText = computed(() =>
  httpExample({ base: base.value, agent: demoAgent.value, text: t('a2a.exampleText'), contextNote: t('a2a.exampleContextNote') }),
)

const copiedKey = ref('')
async function copy(key, text) {
  if (await copyText(text)) {
    copiedKey.value = key
    setTimeout(() => (copiedKey.value = copiedKey.value === key ? '' : copiedKey.value), 2000)
  }
}
const copyLabel = (key) => (copiedKey.value === key ? t('common.copied') : t('common.copy'))

// —— 开关 ——
const busy = ref('') // 正在写开关的行名
const rowError = ref({}) // 行名 → 就地报错文案，3 秒清除
async function flip(row) {
  const next = !row.a2a
  const { path, body } = toggleWrite(row, next)
  busy.value = row.name
  delete rowError.value[row.name]
  try {
    await api.put(path, body)
    row.a2a = next
    // 名片/接口地址行随开关出现，地址块不必整页重取；公开性由服务端为准。
  } catch (e) {
    rowError.value[row.name] = e.message
    setTimeout(() => {
      if (rowError.value[row.name] === e.message) delete rowError.value[row.name]
    }, 3000)
  } finally {
    busy.value = ''
  }
}

const refreshBusy = ref(false)
async function refresh() {
  refreshBusy.value = true
  await load()
  refreshBusy.value = false
}

// —— 提示词预览 ——
const preview = ref(null) // { query, title, icon, hintKind }
function openPreview(row) {
  preview.value = {
    query: row.main ? 'agent=main' : 'agent=' + encodeURIComponent(row.name),
    title: row.display_name || row.name,
    icon: row.icon || '🤖',
    hintKind: row.main ? 'main' : 'custom',
  }
}

// 行内地址：名片优先用服务端给的 card_url（含对外地址的真实值），
// 缺时按 base 现拼；接口地址由名片推回（名片永远长在接口路径下）。
const card = (row) => row.card_url || cardUrl(base.value, row.name, row.main)
const endpoint = (row) => endpointFromCard(card(row))

const rowTitle = (row) => {
  if (toggleBlocked(row, permissions.value.admin)) return row.main && !permissions.value.admin ? t('a2a.adminOnlyToggle') : t('a2a.toggleOffTitle')
  return row.a2a ? t('a2a.toggleOnTitle') : t('a2a.toggleOffTitle')
}
const shownName = (row) => row.display_name || row.name
</script>

<template>
  <div v-if="loaded && !apiOn" class="ag-notice">
    {{ t('a2a.notice') }}
    <template v-if="permissions.admin">
      <a href="#/settings/system" style="white-space: nowrap">{{ t('a2a.noticeLink') }}</a>
      <span class="muted small">{{ t('a2a.noticeTail') }}</span>
    </template>
    <span v-else>{{ t('a2a.noticeAdminOnly') }}</span>
  </div>

  <div class="card">
    <div class="row" style="flex-wrap: nowrap">
      <h2 style="margin: 0">{{ t('a2a.addrTitle') }}</h2>
      <span v-if="loaded && !apiOn" class="badge disabled">{{ t('a2a.addr404') }}</span>
      <span class="spacer"></span>
      <span class="muted small">
        {{ t('a2a.addrPrefix') }}<span class="mono">{{ base }}</span>
        <span class="muted">{{ publicUrl ? t('a2a.addrSourceSaved') : t('a2a.addrSourceLocal') }}</span>
      </span>
    </div>

    <template v-if="addrRows.length > 1">
      <div v-for="row in addrRows" :key="row.key + row.agent" class="ag-addr-row">
        <span class="ag-addr-label">{{ t('a2a.addr' + row.key[0].toUpperCase() + row.key.slice(1)) }}</span>
        <a v-if="row.href" class="mono" :href="row.url" target="_blank" rel="noopener" :title="row.url">{{ row.url }}</a>
        <span v-else class="mono" :title="row.url">{{ row.url }}</span>
        <button class="ghost small" @click="copy(row.key + (row.agent || ''), row.url)">{{ copyLabel(row.key + (row.agent || '')) }}</button>
      </div>
    </template>
    <p v-else class="hint" style="margin: 8px 0">{{ t('a2a.addrNone') }}</p>

    <details class="ag-usage-fold">
      <summary>{{ t('a2a.usageFold') }}</summary>
      <ol class="ag-steps">
        <li>{{ t('a2a.step1') }}</li>
        <li>{{ t('a2a.step2') }}</li>
        <li>{{ t('a2a.step3') }}</li>
        <li>{{ t('a2a.step4') }}</li>
      </ol>
      <p v-if="!published.length" class="hint ag-usage-hint">
        {{ t('a2a.examplePlaceholderHint', { agent: EXAMPLE_AGENT_PLACEHOLDER }) }}
      </p>
      <h3 class="ag-code-title">{{ t('a2a.exampleRpcTitle') }}</h3>
      <div class="ag-code">
        <button class="ghost small" @click="copy('rpc', rpcText)">{{ copyLabel('rpc') }}</button>
        <pre>{{ rpcText }}</pre>
      </div>
      <h3 class="ag-code-title">{{ t('a2a.exampleHttpTitle') }}</h3>
      <div class="ag-code">
        <button class="ghost small" @click="copy('http', httpText)">{{ copyLabel('http') }}</button>
        <pre>{{ httpText }}</pre>
      </div>
    </details>
  </div>

  <div class="card">
    <div class="row" style="flex-wrap: nowrap">
      <h2 style="margin: 0">{{ t('a2a.agentsTitle') }}</h2>
      <span class="badge" :class="published.length ? 'available' : 'disabled'">{{ t('a2a.agentsCount', { n: published.length }) }}</span>
      <span class="spacer"></span>
      <button class="ghost" :disabled="refreshBusy" @click="refresh">
        <UiIcon :name="refreshBusy ? 'loader' : 'repeat'" :size="13" /> {{ t('common.refresh') }}
      </button>
    </div>
    <p class="hint">{{ t('a2a.agentsHint') }}</p>

    <p v-if="error" class="error-text">{{ error }} <button class="ghost small" @click="load">{{ t('common.refresh') }}</button></p>
    <div v-else-if="!loaded" class="history-loading"><UiIcon name="loader" :size="14" /> {{ t('common.loading') }}</div>

    <template v-else>
      <div v-for="row in rows" :key="row.name" class="ag-row" :class="{ bad: (row.problems || []).length || row.status === 'error' }">
        <span class="ag-ico" :title="row.name">{{ row.icon || '🤖' }}</span>
        <div style="min-width: 0">
          <div class="ag-name">
            <span>{{ shownName(row) }}</span>
            <span v-if="row.main" class="mono small muted">main</span>
            <span v-if="row.main" class="src-tag">{{ t('a2a.generalAgent') }}</span>
            <span v-else-if="row.display_name && row.display_name !== row.name" class="mono small muted">{{ row.name }}</span>
            <span v-if="row.status === 'error'" class="badge failed">{{ t('status.failed') }}</span>
          </div>
          <div class="ag-desc" :title="row.description || ''">{{ row.description || '—' }}</div>
          <p v-if="row.main && !permissions.admin" class="hint small" style="margin: 4px 0 0">{{ t('a2a.adminOnlyToggle') }}</p>
          <div v-for="(p, i) in row.problems || []" :key="i" class="ag-problem"><UiIcon name="alert" :size="13" /> {{ p }}</div>
          <div v-if="row.a2a && !(row.problems || []).length && row.status !== 'error'" class="ag-addr">
            <span class="label">{{ t('a2a.cardLabel') }}</span>
            <a class="mono" :href="card(row)" target="_blank" rel="noopener" :title="card(row)">{{ card(row) }}</a>
            <button class="ghost small" @click="copy('c' + row.name, card(row))">{{ copyLabel('c' + row.name) }}</button>
            <span class="label">{{ t('a2a.endpointLabel') }}</span>
            <span class="mono" :title="endpoint(row)">{{ endpoint(row) }}</span>
            <button class="ghost small" @click="copy('e' + row.name, endpoint(row))">{{ copyLabel('e' + row.name) }}</button>
          </div>
          <p v-if="rowError[row.name]" class="error-text small" style="margin: 4px 0 0">{{ rowError[row.name] }}</p>
        </div>
        <div class="ag-actions">
          <button v-if="!(row.problems || []).length && row.status !== 'error'" class="ghost small" @click="openPreview(row)">{{ t('a2a.previewBtn') }}</button>
          <input
            type="checkbox"
            class="toggle"
            role="switch"
            :checked="row.a2a"
            :disabled="busy === row.name || toggleBlocked(row, permissions.admin)"
            :aria-label="t('a2a.toggleOnTitle')"
            :title="rowTitle(row)"
            @change="flip(row)"
          />
        </div>
      </div>
      <p v-if="!rows.some((r) => !r.main)" class="hint">
        {{ t('a2a.noCustoms') }}
        <a href="#/agents/custom">{{ t('a2a.customTab') }}</a>
      </p>
      <p class="hint" style="margin-top: 8px">{{ t('a2a.yamlHint') }}</p>
    </template>
  </div>

  <A2aPromptPreview v-if="preview" v-bind="preview" @close="preview = null" />
</template>
