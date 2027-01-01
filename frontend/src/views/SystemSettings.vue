<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api, permissions, refreshPermissions } from '../api'
import { t } from '../i18n'
import { fmtTime, fmtStamp, midEllipsis } from '../util'
import MarkdownView from '../components/MarkdownView.vue'
import { noteWebKeys, webKeyed } from '../webKeys'
import { copyText } from '../clipboard'
import { askConfirm } from '../confirm'
import UiIcon from '../components/UiIcon.vue'
import UiSelect from '../components/UiSelect.vue'

const form = ref(null)
const meta = ref(null)
const error = ref('')
const saved = ref(false)
const mcpUrl = window.location.origin + '/mcp'

const tokens = ref([])
const newTokenName = ref('')
const newTokenPanel = ref(true) // may sign in and use the panel (ADR 0146; default ticked)
const newTokenAdmin = ref(false) // may manage the tokens (ADR 0061)
const newTokenApi = ref(false) // API access: integrations, webhook and A2A (ADR 0144/0145)
const newTokenTerminal = ref(false) // may use the web terminal (ADR 0062)
const newTokenComputer = ref(false) // may call the computer transport endpoints (ADR 0130)
const createdToken = ref(null)
// 勾上管理员会同时勾上界面操作与终端；取消界面操作会一并取消管理员与终端（ADR 0146）
watch(newTokenPanel, (value) => { if (!value) { newTokenAdmin.value = false; newTokenTerminal.value = false } })
watch(newTokenAdmin, (value) => {
  if (value) { newTokenPanel.value = true; newTokenTerminal.value = true }
})
const adminCount = computed(() => tokens.value.filter((tok) => tok.admin).length)
const lastAdmin = (tok) => !!(tok && tok.admin && adminCount.value <= 1)
const copiedId = ref(null)

const savedPublicUrl = ref('')
const savedSharedMax = ref(50)
const publicUrlBusy = ref(false)
const publicUrlSaved = ref(false)
const verifying = ref(false)
const verifyResult = ref(null) // { url, ping, card }
const verifyError = ref('')
const verifyReason = (part) => {
  const code = part?.reason || part?.code || 'other'
  const key = 'settings.verifyReason_' + code
  const text = t(key, { status: part?.status ?? '—', detail: part?.detail || code })
  return text === key ? t('settings.verifyReason_other', { detail: code }) : text
}
const publicUrlChanged = computed(() => !!form.value &&
  String(form.value.public_url || '').trim() !== savedPublicUrl.value)

async function savePublicUrl() {
  if (!permissions.value.admin || publicUrlBusy.value || !form.value) return
  publicUrlBusy.value = true
  verifyError.value = ''
  try {
    const value = String(form.value.public_url || '').trim()
    await api.put('/settings', { public_url: value })
    savedPublicUrl.value = value.replace(/\/+$/, '')
    form.value.public_url = savedPublicUrl.value
    verifyResult.value = null
    publicUrlSaved.value = true
    setTimeout(() => (publicUrlSaved.value = false), 2000)
  } catch (e) {
    verifyError.value = e.message
  } finally {
    publicUrlBusy.value = false
  }
}

async function verifyPublicUrl() {
  const value = String(form.value?.public_url || '').trim()
  if (!value || verifying.value || !permissions.value.admin) return
  verifying.value = true
  verifyError.value = ''
  try {
    const out = await api.post('/settings/public-url/verify', { public_url: value })
    verifyResult.value = { url: value, ...out }
  } catch (e) {
    verifyResult.value = null
    verifyError.value = e.message
  } finally {
    verifying.value = false
  }
}
watch(() => form.value?.public_url, () => {
  verifyResult.value = null
  verifyError.value = ''
})

const probeNew = ref('')
// The tag editor's view of probe_programs: the same comma-joined setting string,
// written back deduplicated when a tag is added or removed.
const probeTags = computed({
  get: () => (form.value?.probe_programs || '').split(/[\s,]+/).filter(Boolean),
  set: (list) => { if (form.value) form.value.probe_programs = [...new Set(list)].join(', ') },
})
function addProbe() {
  const words = probeNew.value.split(/[\s,]+/).filter(Boolean)
  probeNew.value = ''
  if (words.length) probeTags.value = [...probeTags.value, ...words]
}
function removeProbe(i) {
  const list = [...probeTags.value]
  list.splice(i, 1)
  probeTags.value = list
}

// Only an administrator token gets the list (ADR 0061); the card is not shown to the others.
async function loadTokens() {
  if (!permissions.value.admin) return (tokens.value = [])
  try {
    tokens.value = await api.get('/tokens')
  } catch {}
}

async function createToken() {
  try {
    createdToken.value = await api.post('/tokens', {
      name: newTokenName.value, panel: newTokenPanel.value, api: newTokenApi.value,
      admin: newTokenAdmin.value, terminal: newTokenTerminal.value,
      computer: newTokenComputer.value,
    })
    newTokenName.value = ''
    newTokenPanel.value = true
    newTokenApi.value = false
    newTokenAdmin.value = false
    newTokenTerminal.value = false
    newTokenComputer.value = false
    copiedId.value = null
    await loadTokens()
  } catch (e) {
    error.value = e.message
  }
}

// Tick or untick one of a token's permissions: admin, external (ADR 0057),
// terminal (ADR 0062). It may be this panel's own token, so ask again what it
// may do: unticking its administrator hides this card, its terminal the tab.
async function setFlag(token, key, value) {
  if (key === 'panel' && !value) {
    if (lastAdmin(token)) return
    if (!(await askConfirm({ tone: 'warn', message: t('settings.panelOffConfirm') }))) return
    try {
      // 取消界面操作会同时取消管理员（终端由服务端连带取消，ADR 0146）
      await api.put('/tokens/' + token.id, { panel: false, admin: false })
    } catch (e) {
      error.value = e.message
    }
  } else if (key === 'admin' && value) {
    try {
      await api.put('/tokens/' + token.id, { admin: true, panel: true, terminal: true })
    } catch (e) {
      error.value = e.message
    }
  } else {
    try {
      await api.put('/tokens/' + token.id, { [key]: value })
    } catch (e) {
      error.value = e.message
    }
  }
  await refreshPermissions()
  await loadTokens()
}
const flagTitle = (tok, key) => {
  if (key === 'panel') return lastAdmin(tok) ? t('settings.lastAdminPanel') : t('settings.tokenPanelHint')
  if (key === 'admin' || key === 'terminal') {
    if (!tok.panel) return t('settings.tokenNeedsPanel')
    if (key === 'admin' && lastAdmin(tok)) return t('settings.lastAdmin')
  }
  return t('settings.token' + (key === 'api' ? 'Api' : key[0].toUpperCase() + key.slice(1)) + 'Hint')
}

async function deleteToken(token) {
  if (!(await askConfirm({ tone: 'danger', message: t('common.confirmDelete', { name: token.name }) }))) return
  try {
    await api.del('/tokens/' + token.id)
    if (createdToken.value?.id === token.id) createdToken.value = null
    await refreshPermissions()
    await loadTokens()
  } catch (e) {
    error.value = e.message
  }
}

async function copyToken(value, id) {
  if (await copyText(value)) {
    copiedId.value = id
    setTimeout(() => (copiedId.value === id && (copiedId.value = null)), 2000)
  }
}

async function load() {
  try {
    const [s, m] = await Promise.all([api.get('/settings'), api.get('/meta')])
    form.value = {
      command_timeout_s: s.command_timeout_s, command_timeout_max_s: s.command_timeout_max_s,
      idle_timeout_s: s.idle_timeout_s, first_token_timeout_s: s.first_token_timeout_s,
      cooldown_s: s.cooldown_s, pinned_model_retries: s.pinned_model_retries ?? 3,
      auto_model_retries: s.auto_model_retries ?? 1,
      auto_failover_models: s.auto_failover_models ?? 5,
      retention_days: s.retention_days, archive_retention_days: s.archive_retention_days,
      probe_programs: s.probe_programs, currency: s.currency || 'CNY',
      tavily_api_key: s.tavily_api_key, firecrawl_api_key: s.firecrawl_api_key,
      public_url: s.public_url || '',
      shared_upload_max_mb: s.shared_upload_max_mb ?? 50,
    }
    savedPublicUrl.value = s.public_url || ''
    savedSharedMax.value = Number(s.shared_upload_max_mb ?? 50)
    verifyResult.value = null
    verifyError.value = ''
    noteWebKeys(s)
    meta.value = m
  } catch (e) {
    error.value = e.message
  }
}
onMounted(load)
onMounted(loadTokens)

// -- the archived records (ADR 0067) -------------------------------------------
// A button on the storage card opens the modal: what the hard deletions kept,
// 20 to a page; a row unfolds into the conversation text it kept. Read-only:
// the retention clears the expired ones, there is no restore and no delete.
const ARCHIVES_PAGE = 20
const archivesOpen = ref(false)
const archives = ref([])
const archivesTotal = ref(0)
const archivesPage = ref(0) // 0-based
const archiveDetail = ref(null) // the unfolded row's messages

async function openArchives() {
  archivesOpen.value = true
  archivesPage.value = 0
  archiveDetail.value = null
  await loadArchives()
}
async function loadArchives() {
  try {
    const v = await api.get('/archives?' + new URLSearchParams({ limit: ARCHIVES_PAGE, offset: archivesPage.value * ARCHIVES_PAGE }))
    archives.value = v.items
    archivesTotal.value = v.total
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}
const archivesPages = () => Math.max(1, Math.ceil(archivesTotal.value / ARCHIVES_PAGE))
function archivesGo(page) {
  if (page < 0 || page >= archivesPages()) return
  archivesPage.value = page
  loadArchives()
}
async function openArchive(a) {
  try {
    archiveDetail.value = await api.get('/archives/' + a.id)
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}

async function save() {
  try {
    const body = { ...form.value }
    // 页底保存只在相对加载值有改动时才带上这两项（ADR 0144 §4 / ux H3）
    if (String(body.public_url || '').trim() === savedPublicUrl.value) delete body.public_url
    else body.public_url = String(body.public_url || '').trim()
    if (Number(body.shared_upload_max_mb) === savedSharedMax.value) delete body.shared_upload_max_mb
    for (const key of Object.keys(body)) {
      if (key === 'public_url' || key.endsWith('_api_key') || key === 'probe_programs' || key === 'currency'
          || typeof body[key] === 'boolean') continue
      body[key] = Number(body[key])
    }
    await api.put('/settings', body)
    error.value = ''
    saved.value = true
    setTimeout(() => (saved.value = false), 2000)
    load() // the web-tool backend, and the card's no-key notice, follow the saved keys
  } catch (e) {
    error.value = e.message
  }
}
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <form v-if="form" @submit.prevent="save">
    <div v-if="permissions.admin" class="card">
      <h2>{{ t('settings.tokens') }}</h2>
      <p class="hint">{{ t('settings.tokensHint') }}</p>
      <div v-if="tokens.length" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{{ t('common.name') }}</th>
            <th>{{ t('settings.tokenColumn') }}</th>
            <th>{{ t('settings.lastUsed') }}</th>
            <th class="nowrap" :title="t('settings.tokenPanelHint')">{{ t('settings.tokenPanel') }}</th>
            <th class="nowrap" :title="t('settings.tokenAdminHint')">{{ t('settings.tokenAdmin') }}</th>
            <th class="nowrap" :title="t('settings.tokenApiHint')">{{ t('settings.tokenApi') }}</th>
            <th class="nowrap" :title="t('settings.tokenTerminalHint')">{{ t('settings.tokenTerminal') }}</th>
            <th class="nowrap" :title="t('settings.tokenComputerHint')">{{ t('settings.tokenComputer') }}</th>
            <th class="shrink">{{ t('common.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="tok in tokens" :key="tok.id">
            <td><strong>{{ tok.name }}</strong></td>
            <td class="mono small muted">{{ tok.prefix }}…</td>
            <td class="small muted">{{ tok.last_used_at ? fmtTime(tok.last_used_at) : t('settings.never') }}</td>
            <td><input type="checkbox" :checked="tok.panel" :disabled="lastAdmin(tok)"
                       :title="flagTitle(tok, 'panel')"
                       @change="setFlag(tok, 'panel', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.admin" :disabled="!tok.panel || lastAdmin(tok)"
                       :title="flagTitle(tok, 'admin')"
                       @change="setFlag(tok, 'admin', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.api" :title="flagTitle(tok, 'api')"
                       @change="setFlag(tok, 'api', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.terminal" :disabled="!tok.panel"
                       :title="flagTitle(tok, 'terminal')"
                       @change="setFlag(tok, 'terminal', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.computer" :title="flagTitle(tok, 'computer')"
                       @change="setFlag(tok, 'computer', $event.target.checked)" /></td>
            <td class="nowrap shrink">
              <div class="row" style="flex-wrap: nowrap">
                <button v-if="tok.token" class="ghost" @click="copyToken(tok.token, tok.id)">
                  {{ copiedId === tok.id ? t('common.copied') : t('common.copy') }}
                </button>
                <button v-else class="ghost" disabled :title="t('settings.legacyToken')">{{ t('common.copy') }}</button>
                <button class="danger" :disabled="tok.admin && adminCount <= 1"
                        :title="tok.admin && adminCount <= 1 ? t('settings.lastAdmin') : ''"
                        @click="deleteToken(tok)">{{ t('common.delete') }}</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      </div>
      <p v-if="adminCount === 1" class="hint">{{ t('settings.lastAdmin') }}</p>
      <div class="callout warn small" style="margin-top: 8px">{{ t('settings.tokenComputerOnlyHint') }}</div>
      <div class="row" style="margin-top: 10px">
        <input v-model="newTokenName" :placeholder="t('settings.tokenName')" style="max-width: 240px" @keyup.enter="createToken" />
        <label class="row small" :title="t('settings.tokenPanelHint')"><input v-model="newTokenPanel" type="checkbox" /> {{ t('settings.tokenPanel') }}</label>
        <label class="row small" :title="newTokenPanel ? t('settings.tokenAdminHint') : t('settings.tokenNeedsPanel')"><input v-model="newTokenAdmin" type="checkbox" :disabled="!newTokenPanel" /> {{ t('settings.tokenAdmin') }}</label>
        <label class="row small" :title="t('settings.tokenApiHint')"><input v-model="newTokenApi" type="checkbox" /> {{ t('settings.tokenApi') }}</label>
        <label class="row small" :title="newTokenPanel ? t('settings.tokenTerminalHint') : t('settings.tokenNeedsPanel')"><input v-model="newTokenTerminal" type="checkbox" :disabled="!newTokenPanel" /> {{ t('settings.tokenTerminal') }}</label>
        <label class="row small" :title="t('settings.tokenComputerHint')"><input v-model="newTokenComputer" type="checkbox" /> {{ t('settings.tokenComputer') }}</label>
        <button type="button" @click="createToken">{{ t('settings.createToken') }}</button>
      </div>
      <p v-if="!newTokenPanel" class="hint">{{ t('settings.panelOffHint') }}</p>
      <div v-if="createdToken" class="created-token">
        <p class="hint">{{ t('settings.tokenOnce') }}</p>
        <div class="row">
          <code class="mono small">{{ createdToken.token }}</code>
          <button type="button" class="ghost small" @click="copyToken(createdToken.token, 'created')">
            {{ copiedId === 'created' ? t('common.copied') : t('common.copy') }}
          </button>
        </div>
      </div>
    </div>
    <div class="card">
      <h2 class="row" style="gap: 8px; flex-wrap: wrap">
        {{ t('settings.publicUrl') }}
        <span v-if="savedPublicUrl" class="badge available">{{ t('settings.publicUrlSet') }}</span>
        <span v-else class="badge disabled">{{ t('settings.publicUrlUnset') }}</span>
        <span v-if="!permissions.admin" class="hint" style="margin: 0">{{ t('settings.publicUrlAdminOnly') }}</span>
      </h2>
      <p class="hint">{{ t('settings.publicUrlHint') }}</p>
      <div class="row" style="gap: 8px; flex-wrap: wrap; align-items: center">
        <input v-model="form.public_url" class="mono" :disabled="!permissions.admin" spellcheck="false" autocomplete="off"
               placeholder="https://agent.example.com" style="flex: 1 1 360px; max-width: 560px" />
        <template v-if="permissions.admin">
          <button type="button" :disabled="publicUrlBusy" @click="savePublicUrl">{{ t('settings.publicUrlSave') }}</button>
          <button type="button" class="ghost" :disabled="verifying || !String(form.public_url || '').trim()"
                  :title="String(form.public_url || '').trim() ? '' : t('settings.publicUrlNeedValue')" @click="verifyPublicUrl">
            <UiIcon :name="verifying ? 'loader' : 'check'" :size="14" />
            {{ verifying ? t('settings.publicUrlVerifying') : t('settings.publicUrlVerify') }}
          </button>
          <span v-if="publicUrlSaved" class="ok-text">{{ t('common.saved') }}</span>
        </template>
      </div>
      <p v-if="verifyError" class="error-text" style="margin: 8px 0 0">{{ verifyError }}</p>
      <div v-if="verifyResult" class="ag-verify" aria-live="polite">
        <p class="hint" style="margin: 0">{{ t('settings.publicUrlVerifiedAt') }} <span class="mono">{{ verifyResult.url }}</span></p>
        <p :class="verifyResult.ping.ok ? 'ok-text' : 'error-text'" style="margin: 4px 0 0">
          <UiIcon :name="verifyResult.ping.ok ? 'check' : 'alert'" :size="14" />
          {{ verifyResult.ping.ok ? t('settings.verifyPingOk') : t('settings.verifyPingFail', { reason: verifyReason(verifyResult.ping) }) }}
        </p>
        <p v-if="verifyResult.card" :class="verifyResult.card.ok ? 'ok-text' : (verifyResult.card.reason === 'card_unsaved' ? 'warn-text' : 'error-text')" style="margin: 4px 0 0">
          <UiIcon :name="verifyResult.card.ok ? 'check' : 'alert'" :size="14" />
          {{ verifyResult.card.ok ? t('settings.verifyCardOk')
            : verifyResult.card.reason === 'card_unsaved' ? t('settings.verifyReason_card_unsaved')
            : t('settings.verifyCardFail', { reason: verifyReason(verifyResult.card) }) }}
        </p>
      </div>
      <p class="hint" style="margin-top: 8px">{{ t('settings.publicUrlVerifyNote') }}</p>
    </div>
    <div class="card">
      <h2>{{ t('settings.toolCalls') }}</h2>
      <div class="grid2">
        <label class="field">
          <span>{{ t('settings.commandTimeout') }}</span>
          <input v-model="form.command_timeout_s" type="number" min="1" step="any" required />
          <p class="hint">{{ t('settings.commandTimeoutHint') }}</p>
        </label>
        <label>
          <span>{{ t('settings.commandTimeoutMax') }}</span>
          <input v-model="form.command_timeout_max_s" type="number" min="1" step="any" required />
          <p class="hint">{{ t('settings.commandTimeoutMaxHint') }}</p>
        </label>
      </div>
      <p class="hint" style="margin-top: -6px">{{ t('settings.commandTimeoutNote') }}</p>
    </div>
    <div class="card">
      <h2>{{ t('settings.models') }}</h2>
      <div class="grid2">
        <label class="field">
          <span>{{ t('settings.firstToken') }}</span>
          <input v-model="form.first_token_timeout_s" type="number" min="1" step="any" required />
          <p class="hint">{{ t('settings.firstTokenHint') }}</p>
        </label>
        <label class="field">
          <span>{{ t('settings.idleTimeout') }}</span>
          <input v-model="form.idle_timeout_s" type="number" min="1" step="any" required />
          <p class="hint">{{ t('settings.idleTimeoutHint') }}</p>
        </label>
        <label class="field"><span>{{ t('settings.cooldown') }}</span><input v-model="form.cooldown_s" type="number" min="1" required /></label>
        <label class="field">
          <span>{{ t('settings.pinnedModelRetries') }}</span>
          <input v-model="form.pinned_model_retries" type="number" min="0" max="20" step="1" required />
          <p class="hint">{{ t('settings.pinnedModelRetriesHint') }}</p>
        </label>
        <label class="field">
          <span>{{ t('settings.autoModelRetries') }}</span>
          <input v-model="form.auto_model_retries" type="number" min="1" max="10" step="1" required />
          <p class="hint">{{ t('settings.autoModelRetriesHint') }}</p>
        </label>
        <label class="field">
          <span>{{ t('settings.autoFailoverModels') }}</span>
          <input v-model="form.auto_failover_models" type="number" min="1" max="99" step="1" required />
          <p class="hint">{{ t('settings.autoFailoverModelsHint') }}</p>
        </label>
      </div>
    </div>
    <div class="card">
      <h2>{{ t('settings.environment') }}</h2>
      <!-- div, not label: a <label> forwards every click inside it (tag text,
           editor padding, hint) to its first labelable control, which is the
           first tag's × button — clicking anywhere deleted the first tag. -->
      <div class="field">
        <span>{{ t('settings.probePrograms') }}</span>
        <div class="tag-editor">
          <span v-for="(tag, i) in probeTags" :key="tag" class="tag">
            {{ tag }}<button type="button" class="tag-x" :aria-label="t('common.delete')" @click="removeProbe(i)">×</button>
          </span>
          <input class="tag-new" v-model="probeNew" spellcheck="false"
                 :placeholder="t('settings.probeAdd')" @keydown.enter.prevent="addProbe" @blur="addProbe" />
        </div>
        <p class="hint">{{ t('settings.probeProgramsHint') }}</p>
      </div>
    </div>
    <div id="web-tools" class="card">
      <h2 class="row" style="gap: 8px">
        {{ t('settings.web') }}
        <span v-if="webKeyed !== null" class="badge" :class="webKeyed ? 'succeeded' : 'disabled'">
          {{ webKeyed ? t('settings.webKeyed') : t('settings.webBuiltin') }}
        </span>
      </h2>
      <!-- the only place that suggests a key (ADR 0046): no banner on the other settings tabs -->
      <p v-if="webKeyed === false" class="key-note" role="status">
        <strong>{{ t('settings.webKeysTitle') }}</strong>
        {{ t('settings.webKeysBody') }}
        <span class="key-note-links">
          {{ t('settings.webKeysGet') }}
          <a href="https://app.tavily.com/" target="_blank" rel="noopener noreferrer">Tavily</a>
          <a href="https://www.firecrawl.dev/app/api-keys" target="_blank" rel="noopener noreferrer">Firecrawl</a>
        </span>
      </p>
      <label class="field" style="max-width: 480px">
        <span>{{ t('settings.tavily') }}</span>
        <input v-model="form.tavily_api_key" autocomplete="off" placeholder="tvly-..." />
      </label>
      <label class="field" style="max-width: 480px">
        <span>{{ t('settings.firecrawl') }}</span>
        <input v-model="form.firecrawl_api_key" autocomplete="off" placeholder="fc-..." />
      </label>
      <!-- card width, not the 480px field column: the hint is too long for it -->
      <p class="hint" style="margin-top: -6px">{{ t('settings.webHint') }}</p>
    </div>
    <div class="card">
      <h2>{{ t('settings.currency') }}</h2>
      <label class="field" style="max-width: 320px">
        <UiSelect
          v-model="form.currency"
          :options="[
            { value: 'CNY', label: t('settings.currencyCNY') },
            { value: 'USD', label: t('settings.currencyUSD') },
          ]"
        />
      </label>
      <p class="hint" style="margin-top: -6px">{{ t('settings.currencyHint') }}</p>
    </div>
    <div class="card">
      <h2>{{ t('settings.storage') }}</h2>
      <div class="grid2">
        <label class="field">
          <span>{{ t('settings.retention') }}</span>
          <input v-model="form.retention_days" type="number" min="7" max="365" required />
          <p class="hint">{{ t('settings.retentionHint') }}</p>
        </label>
        <label>
          <span>{{ t('settings.archiveRetention') }}</span>
          <input v-model="form.archive_retention_days" type="number" min="7" max="365" required />
          <p class="hint">{{ t('settings.archiveRetentionHint') }}</p>
        </label>
        <label class="field">
          <span>{{ t('settings.sharedUploadMax') }}</span>
          <input v-model="form.shared_upload_max_mb" type="number" min="1" max="10240" step="1" required />
          <p class="hint">{{ t('settings.sharedUploadMaxHint') }}</p>
        </label>
      </div>
      <div class="row" style="margin-top: 4px">
        <button type="button" class="ghost" @click="openArchives()">{{ t('settings.archivedRecords') }}</button>
      </div>
    </div>
    <div class="row" style="margin-bottom: 16px; flex-wrap: wrap">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
      <span class="hint" style="margin: 0">{{ t('settings.publicUrlFooterHint') }}</span>
    </div>
  </form>

  <div v-if="meta" class="card">
    <h2>{{ t('settings.about') }}</h2>
    <dl class="kv">
      <dt>{{ meta.name }}</dt>
      <dd>{{ meta.version }}</dd>
      <dt>OS</dt>
      <dd>{{ meta.os }}</dd>
      <dt>MCP</dt>
      <dd class="mono">{{ mcpUrl }}</dd>
    </dl>
  </div>

  <div v-if="archivesOpen" class="modal-mask fit">
    <div class="modal trash-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0; display: inline-flex; align-items: center; gap: 6px"><UiIcon name="archive" :size="16" /> {{ t('settings.archivedRecords') }}</h2>
        <span class="spacer"></span>
        <button class="ghost" @click="archivesOpen = false">{{ t('common.close') }}</button>
      </div>
      <p class="hint" style="margin: 0 0 8px">{{ t('settings.archivesModalHint') }}</p>
      <p v-if="!archives.length" class="muted" style="margin: 12px 0">{{ t('settings.archivesEmpty') }}</p>
      <div v-else class="trash-list">
        <div v-for="a in archives" :key="a.id" class="trash-item">
          <div style="min-width: 0; flex: 1; cursor: pointer" @click="openArchive(a)">
            <div class="ellipsis">
              <span v-if="a.ext_source" class="badge integration-badge">{{ a.ext_source_name || a.ext_source }}</span>
              {{ a.title || t('chat.untitled') }}
            </div>
            <div class="mono small muted trash-path" :title="a.cwd">
              <span class="trash-cwd">{{ midEllipsis(a.cwd) }}</span>
              <span> · {{ t('settings.archivesArchivedAt', { time: fmtTime(a.archived_at) }) }}</span>
            </div>
          </div>
          <span class="small muted">{{ t('settings.archivesTurns', { n: a.turns }) }}</span>
        </div>
      </div>
      <div v-if="archivesTotal > ARCHIVES_PAGE" class="row trash-pager">
        <button class="ghost" :disabled="!archivesPage" @click="archivesGo(archivesPage - 1)">{{ t('tasks.prev') }}</button>
        <span class="small muted">{{ t('tasks.pageOf', { page: archivesPage + 1, pages: archivesPages() }) }}</span>
        <button class="ghost" :disabled="archivesPage + 1 >= archivesPages()" @click="archivesGo(archivesPage + 1)">{{ t('tasks.next') }}</button>
      </div>
    </div>
  </div>

  <!-- the detail of one archive: the conversation text it kept, read-only -->
  <div v-if="archiveDetail" class="modal-mask fit">
    <div class="modal archive-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0; min-width: 0" class="ellipsis">
          <span v-if="archiveDetail.ext_source" class="badge integration-badge">{{ archiveDetail.ext_source_name || archiveDetail.ext_source }}</span>
          {{ archiveDetail.title || t('chat.untitled') }}
        </h2>
        <span class="spacer"></span>
        <button class="ghost" @click="archiveDetail = null">{{ t('common.close') }}</button>
      </div>
      <div class="mono small muted trash-path" :title="archiveDetail.cwd" style="margin-bottom: 8px">
        <span class="trash-cwd">{{ midEllipsis(archiveDetail.cwd) }}</span>
        <span> · {{ t('settings.archivesArchivedAt', { time: fmtStamp(archiveDetail.archived_at) }) }}</span>
        <span> · {{ t('settings.archivesTurns', { n: archiveDetail.messages.length }) }}</span>
      </div>
      <div v-if="!archiveDetail.messages.length" class="muted" style="margin: 12px 0">{{ t('settings.archivesEmpty') }}</div>
      <div v-else class="archive-list">
        <div v-for="m in archiveDetail.messages" :key="m.id" class="archive-msg">
          <div class="small muted archive-ts">{{ fmtStamp(m.ts) }}</div>
          <MarkdownView class="archive-user" :text="m.user_text || '-'" />
          <MarkdownView v-if="m.assistant_text" class="archive-reply" :text="m.assistant_text" />
          <p v-else class="archive-reply muted">({{ m.status === 'failed' ? t('settings.archivesFailed') : m.status || '-' }})</p>
        </div>
      </div>
    </div>
  </div>
</template>
