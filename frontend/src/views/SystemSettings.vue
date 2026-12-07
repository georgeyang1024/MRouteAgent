<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api, permissions, refreshPermissions } from '../api'
import { t } from '../i18n'
import { fmtTime, fmtStamp, midEllipsis } from '../util'
import MarkdownView from '../components/MarkdownView.vue'
import { noteWebKeys, webKeyed } from '../webKeys'
import { copyText } from '../clipboard'
import { askConfirm } from '../confirm'

const form = ref(null)
const meta = ref(null)
const models = ref([])
const error = ref('')
const saved = ref(false)
const mcpUrl = window.location.origin + '/mcp'

const tokens = ref([])
const newTokenName = ref('')
const newTokenExternal = ref(false) // may call the integration API (ADR 0057)
const newTokenAdmin = ref(false) // may manage the tokens (ADR 0061)
const newTokenTerminal = ref(false) // may use the web terminal (ADR 0062)
const newTokenWebhook = ref(false) // may wake the assistant (ADR 0073)
const createdToken = ref(null)
// Ticking administrator ticks the terminal too; it can be unticked again (ADR 0061).
watch(newTokenAdmin, (value) => { if (value) newTokenTerminal.value = true })
const adminCount = computed(() => tokens.value.filter((tok) => tok.admin).length)
const copiedId = ref(null)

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
      name: newTokenName.value, external: newTokenExternal.value,
      admin: newTokenAdmin.value, terminal: newTokenTerminal.value, webhook: newTokenWebhook.value,
    })
    newTokenName.value = ''
    newTokenExternal.value = false
    newTokenAdmin.value = false
    newTokenTerminal.value = false
    newTokenWebhook.value = false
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
  try {
    await api.put('/tokens/' + token.id, { [key]: value })
  } catch (e) {
    error.value = e.message
  }
  await refreshPermissions()
  await loadTokens()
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

const softTrimPct = (value) => Math.min(90, Math.max(20, Math.round(Number(value || 0.55) * 100) || 55))

async function load() {
  try {
    const [s, m, ms] = await Promise.all([api.get('/settings'), api.get('/meta'), api.get('/models')])
    models.value = Array.isArray(ms) ? ms : []
    const rawTrim = Number(s.soft_trim_threshold ?? 0.55)
    form.value = {
      command_timeout_s: s.command_timeout_s, command_timeout_max_s: s.command_timeout_max_s,
      idle_timeout_s: s.idle_timeout_s, first_token_timeout_s: s.first_token_timeout_s,
      cooldown_s: s.cooldown_s, pinned_model_retries: s.pinned_model_retries ?? 3,
      auto_model_retries: s.auto_model_retries ?? 1,
      auto_failover_models: s.auto_failover_models ?? 5,
      soft_trim_enabled: rawTrim > 0,
      soft_trim_pct: softTrimPct(rawTrim > 0 ? rawTrim : 0.55),
      compaction_cache_reuse: s.compaction_cache_reuse !== false,
      summary_model_id: Number(s.summary_model_id || 0),
      mcp_defer_threshold: Number(s.mcp_defer_threshold ?? 12),
      retention_days: s.retention_days, archive_retention_days: s.archive_retention_days,
      probe_programs: s.probe_programs, currency: s.currency || 'CNY',
      tavily_api_key: s.tavily_api_key, firecrawl_api_key: s.firecrawl_api_key,
    }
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
    const { soft_trim_enabled, soft_trim_pct, ...rest } = form.value
    const body = {
      ...rest,
      soft_trim_threshold: soft_trim_enabled ? Number(soft_trim_pct) / 100 : 0,
    }
    for (const key of Object.keys(body)) if (!key.endsWith('_api_key') && key !== 'probe_programs' && key !== 'currency' && typeof body[key] !== 'boolean') body[key] = Number(body[key])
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
      <table v-if="tokens.length">
        <thead>
          <tr>
            <th>{{ t('common.name') }}</th>
            <th>{{ t('settings.tokenColumn') }}</th>
            <th>{{ t('settings.lastUsed') }}</th>
            <th class="nowrap" :title="t('settings.tokenAdminHint')">{{ t('settings.tokenAdmin') }}</th>
            <th class="nowrap" :title="t('settings.tokenExternalHint')">{{ t('settings.tokenExternal') }}</th>
            <th class="nowrap" :title="t('settings.tokenTerminalHint')">{{ t('settings.tokenTerminal') }}</th>
            <th class="nowrap" :title="t('settings.tokenWebhookHint')">{{ t('settings.tokenWebhook') }}</th>
            <th class="shrink">{{ t('common.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="tok in tokens" :key="tok.id">
            <td><strong>{{ tok.name }}</strong></td>
            <td class="mono small muted">{{ tok.prefix }}…</td>
            <td class="small muted">{{ tok.last_used_at ? fmtTime(tok.last_used_at) : t('settings.never') }}</td>
            <td><input type="checkbox" :checked="tok.admin" :disabled="tok.admin && adminCount <= 1"
                       :title="tok.admin && adminCount <= 1 ? t('settings.lastAdmin') : t('settings.tokenAdminHint')"
                       @change="setFlag(tok, 'admin', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.external" :title="t('settings.tokenExternalHint')"
                       @change="setFlag(tok, 'external', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.terminal" :title="t('settings.tokenTerminalHint')"
                       @change="setFlag(tok, 'terminal', $event.target.checked)" /></td>
            <td><input type="checkbox" :checked="tok.webhook" :title="t('settings.tokenWebhookHint')"
                       @change="setFlag(tok, 'webhook', $event.target.checked)" /></td>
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
      <p v-if="adminCount === 1" class="hint">{{ t('settings.lastAdmin') }}</p>
      <div class="row" style="margin-top: 10px">
        <input v-model="newTokenName" :placeholder="t('settings.tokenName')" style="max-width: 240px" @keyup.enter="createToken" />
        <label class="row small" :title="t('settings.tokenAdminHint')"><input v-model="newTokenAdmin" type="checkbox" /> {{ t('settings.tokenAdmin') }}</label>
        <label class="row small" :title="t('settings.tokenExternalHint')"><input v-model="newTokenExternal" type="checkbox" /> {{ t('settings.tokenExternal') }}</label>
        <label class="row small" :title="t('settings.tokenTerminalHint')"><input v-model="newTokenTerminal" type="checkbox" /> {{ t('settings.tokenTerminal') }}</label>
        <label class="row small" :title="t('settings.tokenWebhookHint')"><input v-model="newTokenWebhook" type="checkbox" /> {{ t('settings.tokenWebhook') }}</label>
        <button type="button" @click="createToken">{{ t('settings.createToken') }}</button>
      </div>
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
      <h2>{{ t('settings.tokenOptimization') }}</h2>
      <label class="row" style="margin-bottom: 8px">
        <input v-model="form.soft_trim_enabled" type="checkbox" />
        <strong>{{ t('settings.softTrimEnabled') }}</strong>
      </label>
      <label class="field" style="max-width: 480px">
        <span>{{ t('settings.softTrimThreshold') }}</span>
        <div class="row">
          <input v-model.number="form.soft_trim_pct" type="range" min="20" max="90" step="1" style="flex: 1" :disabled="!form.soft_trim_enabled" />
          <output>{{ form.soft_trim_enabled ? form.soft_trim_pct + '%' : '—' }}</output>
        </div>
        <p class="hint">{{ t('settings.softTrimHint') }}</p>
      </label>
      <label class="row" style="margin: 10px 0 2px">
        <input v-model="form.compaction_cache_reuse" type="checkbox" />
        <strong>{{ t('settings.compactionCacheReuse') }}</strong>
      </label>
      <p class="hint" style="margin: 0 0 12px">{{ t('settings.compactionCacheReuseHint') }}</p>
      <div class="grid2">
        <label class="field">
          <span>{{ t('settings.summaryModel') }}</span>
          <select v-model.number="form.summary_model_id">
            <option :value="0">{{ t('settings.summaryModelFollow') }}</option>
            <option v-for="m in models" :key="m.id" :value="m.id">
              {{ m.provider_name }} / {{ m.label || m.model }}
            </option>
          </select>
          <p class="hint">{{ t('settings.summaryModelHint') }}</p>
        </label>
        <label class="field">
          <span>{{ t('settings.mcpDeferThreshold') }}</span>
          <input v-model="form.mcp_defer_threshold" type="number" min="0" step="1" required />
          <p class="hint">{{ t('settings.mcpDeferThresholdHint') }}</p>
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
        <select v-model="form.currency">
          <option value="CNY">{{ t('settings.currencyCNY') }}</option>
          <option value="USD">{{ t('settings.currencyUSD') }}</option>
        </select>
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
      </div>
      <div class="row" style="margin-top: 4px">
        <button type="button" class="ghost" @click="openArchives()">{{ t('settings.archivedRecords') }}</button>
      </div>
    </div>
    <div class="row" style="margin-bottom: 16px">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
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

  <div v-if="archivesOpen" class="modal-mask fit" @click.self="archivesOpen = false">
    <div class="modal trash-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0">🗄 {{ t('settings.archivedRecords') }}</h2>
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
  <div v-if="archiveDetail" class="modal-mask fit" @click.self="archiveDetail = null">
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
