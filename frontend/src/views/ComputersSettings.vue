<script setup>
// 电脑设置（ADR 0130 / 规格 0130 票 08）：登记远程 MRouteAgent 电脑、测试连接、启停与删除。
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { fmtTime } from '../util'
import { askConfirm } from '../confirm'
import UiIcon from '../components/UiIcon.vue'
import {
  ALL_BACKENDS, P0_BACKENDS, backendLabel, createPayload, statusClass, testPayload,
  testResultClass, updatePayload, validateComputerForm,
} from '../computerForm'

const items = ref([])
const loading = ref(false)
const error = ref('')
const results = ref({}) // computer id -> test result (in-place)
const busyId = ref('')
const editing = ref(null)
const formError = ref('')
const saving = ref(false)
const testing = ref(false)
const formResult = ref(null)
const prepOpen = ref(false)

function currentCwd() {
  try { return localStorage.getItem('taskCwd') || '' } catch { return '' }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const query = currentCwd() ? '?cwd=' + encodeURIComponent(currentCwd()) : ''
    const out = await api.get('/computers' + query)
    items.value = out.items || []
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}
onMounted(load)

const statusLabel = (s) => {
  const key = 'computers.status.' + s
  const text = t(key)
  return text === key ? (s || '—') : text
}
const codeLabel = (code) => {
  const key = 'computers.code.' + code
  const text = t(key)
  return text === key ? code : text
}
const boundText = (c) => (c.bound_agents || []).map((a) => a.display_name || a.name).join('、')
const latencyText = (ms) => (ms == null ? '' : `${Math.round(Number(ms))} ms`)
const empty = computed(() => !loading.value && !items.value.length)

function openAdd() {
  formError.value = ''
  formResult.value = null
  editing.value = { editing: false, id: '', name: '', backend: 'mrouteagent', url: '', token: '',
    workdir: '', enabled: true }
}
function openEdit(c) {
  formError.value = ''
  formResult.value = null
  editing.value = { editing: true, originalId: c.id, id: c.id, name: c.name, backend: c.backend,
    url: c.url, token: '', workdir: c.workdir, enabled: !!c.enabled }
}
function closeForm() {
  editing.value = null
  formError.value = ''
  formResult.value = null
}
const formPublicHttp = computed(() => {
  const raw = String(editing.value?.url || '').trim()
  return /^http:\/\//i.test(raw) && !/^http:\/\/(localhost|127\.|\[::1\]|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(raw)
})
const p1Backends = ALL_BACKENDS.filter((b) => !P0_BACKENDS.includes(b))

async function testForm() {
  const f = editing.value
  if (!f || testing.value) return
  formError.value = validateComputerForm(f, f.editing)
  if (formError.value) return
  testing.value = true
  formResult.value = null
  try {
    formResult.value = await api.post('/computers/test', testPayload(f))
  } catch (e) {
    formResult.value = { ok: false, code: 'bad_request', message: e.message }
  } finally {
    testing.value = false
  }
}

async function save() {
  const f = editing.value
  if (!f || saving.value) return
  formError.value = validateComputerForm(f, f.editing)
  if (formError.value) return
  saving.value = true
  try {
    if (f.editing) await api.put('/computers/' + encodeURIComponent(f.originalId), updatePayload(f))
    else await api.post('/computers', createPayload(f))
    closeForm()
    await load()
  } catch (e) {
    formError.value = e.message
  } finally {
    saving.value = false
  }
}

async function testSaved(c) {
  if (busyId.value) return
  busyId.value = c.id
  try {
    const res = await api.post(`/computers/${encodeURIComponent(c.id)}/test`)
    results.value = { ...results.value, [c.id]: res }
    await load()
  } catch (e) {
    results.value = { ...results.value, [c.id]: { ok: false, code: 'bad_request', message: e.message } }
  } finally {
    busyId.value = ''
  }
}

async function toggleEnabled(c, enabled) {
  try {
    await api.put('/computers/' + encodeURIComponent(c.id), { enabled })
    await load()
  } catch (e) { error.value = e.message }
}

async function remove(c) {
  const bound = (c.bound_agents || []).map((a) => a.display_name || a.name)
  if (!(await askConfirm({
    tone: 'danger',
    message: t('computers.deleteConfirm', { name: c.name, agents: bound.length ? bound.join('、') : t('computers.noBoundAgents') }),
  }))) return
  try {
    await api.del('/computers/' + encodeURIComponent(c.id))
    await load()
  } catch (e) { error.value = e.message }
}
</script>

<template>
  <div class="comp-page">
    <div class="comp-head">
      <div>
        <h1>{{ t('computers.title') }}</h1>
        <p>{{ t('computers.subtitle') }}</p>
      </div>
      <div class="comp-actions">
        <button class="ghost" :disabled="loading" @click="load">{{ t('computers.refresh') }}</button>
        <button @click="openAdd">＋ {{ t('computers.add') }}</button>
      </div>
    </div>

    <div class="comp-notice">
      <UiIcon name="monitor" :size="16" class="ico" />
      <div>
        <b>{{ t('computers.noticeTitle') }}</b> {{ t('computers.noticeBody') }}
      </div>
    </div>
    <p v-if="error" class="error-text">{{ error }}</p>

    <div v-if="empty" class="comp-empty">
      <UiIcon name="monitor" :size="34" />
      <p>{{ t('computers.empty') }}</p>
      <button @click="openAdd">＋ {{ t('computers.add') }}</button>
    </div>

    <div v-else class="comp-list">
      <div v-for="c in items" :key="c.id" class="comp-item" :class="{ disabled: !c.enabled }">
        <div>
          <div class="comp-name">
            <UiIcon name="monitor" :size="15" />
            <strong>{{ c.name }}</strong>
            <span class="comp-slug">{{ c.id }}</span>
          </div>
          <div class="comp-url mono" :title="c.url">{{ c.url }}</div>
          <div class="comp-badges">
            <span class="comp-badge" :class="{ mra: c.backend === 'mrouteagent' }">{{ backendLabel(c.backend, { later: t('computers.later') }) }}</span>
            <span v-if="c.public_http" class="comp-badge warnings" :title="t('computers.httpWarning')">⚠ http</span>
            <span class="comp-badge" :title="c.workdir">{{ c.workdir }}</span>
          </div>
        </div>
        <div>
          <div class="comp-status">
            <span class="comp-dot" :class="statusClass(c.status)"></span>
            <span>{{ statusLabel(c.status) }}</span>
          </div>
          <div v-if="c.status_error" class="comp-status-detail err">{{ c.status_error }}</div>
          <div class="comp-meta">
            <span v-if="c.latency_ms != null">{{ t('computers.latency') }} {{ latencyText(c.latency_ms) }}</span>
            <span v-if="c.remote_version">v{{ c.remote_version }}</span>
            <span v-if="c.last_checked_at">{{ t('computers.checkedAt', { time: fmtTime(c.last_checked_at) }) }}</span>
          </div>
        </div>
        <div>
          <div class="comp-bound">
            <span>{{ t('computers.boundAgents') }}</span>
            <span v-if="c.bound_agents && c.bound_agents.length">{{ boundText(c) }}</span>
            <span v-else class="muted">{{ t('computers.noBoundAgents') }}</span>
          </div>
        </div>
        <div class="comp-actions">
          <label class="comp-switch" :title="t('computers.enabledHint')">
            <input type="checkbox" :checked="c.enabled" @change="toggleEnabled(c, $event.target.checked)" />
            {{ t('computers.enabled') }}
          </label>
          <button class="ghost" :disabled="busyId === c.id" @click="testSaved(c)">
            {{ busyId === c.id ? t('computers.testing') : t('computers.test') }}
          </button>
          <button class="ghost" @click="openEdit(c)">{{ t('common.edit') }}</button>
          <button class="danger" @click="remove(c)">{{ t('common.delete') }}</button>
        </div>
        <div v-if="results[c.id]" class="comp-result" :class="testResultClass(results[c.id].code)">
          {{ results[c.id].ok ? results[c.id].message : codeLabel(results[c.id].code) + '：' + results[c.id].message }}
          <template v-if="results[c.id].warning"> · ⚠ {{ results[c.id].warning }}</template>
        </div>
      </div>
    </div>

    <details class="comp-prep" :open="prepOpen" @toggle="prepOpen = $event.target.open">
      <summary>{{ t('computers.prepTitle') }}</summary>
      <div class="comp-prep-body">
        <p class="small">{{ t('computers.prepIntro') }}</p>
        <ul class="comp-prep-list">
          <li>{{ t('computers.prepStep1') }}</li>
          <li>{{ t('computers.prepStep2') }}</li>
          <li>{{ t('computers.prepStep3') }}</li>
        </ul>
        <div class="comp-token-table">
          <div class="comp-token-row head">
            <span>{{ t('computers.tokenPerm') }}</span><span>{{ t('computers.tokenComputer') }}</span>
            <span>{{ t('computers.tokenOther') }}</span>
          </div>
          <div class="comp-token-row">
            <span>{{ t('computers.tokenSpecial') }}</span>
            <span><input type="checkbox" checked disabled /> {{ t('computers.tokenComputer') }}</span>
            <span>☐ {{ t('computers.tokenOther') }}</span>
          </div>
        </div>
        <p class="hint">{{ t('computers.tokenHint') }}</p>
      </div>
    </details>

    <div v-if="editing" class="modal-mask fit" @click.self="closeForm">
      <form class="modal comp-form" @submit.prevent="save">
        <div class="modal-head">
          <h3>{{ editing.editing ? t('computers.editTitle', { name: editing.name }) : t('computers.addTitle') }}</h3>
          <span class="spacer"></span>
          <button type="button" class="ghost" @click="closeForm">{{ t('common.cancel') }}</button>
        </div>
        <div class="modal-body">
          <div class="row2">
            <label class="field">
              <span>{{ t('computers.fieldId') }}</span>
              <input v-model="editing.id" class="mono" :disabled="editing.editing" placeholder="office-pc" spellcheck="false" />
              <p class="hint">{{ t('computers.fieldIdHint') }}</p>
            </label>
            <label class="field">
              <span>{{ t('computers.fieldName') }}</span>
              <input v-model="editing.name" :placeholder="t('computers.fieldNamePlaceholder')" />
            </label>
          </div>
          <div class="row2">
            <label class="field">
              <span>{{ t('computers.fieldBackend') }}</span>
              <select v-model="editing.backend">
                <option v-for="b in P0_BACKENDS" :key="b" :value="b">{{ backendLabel(b) }}</option>
                <option v-for="b in p1Backends" :key="b" :value="b" disabled>{{ backendLabel(b, { later: t('computers.later') }) }}</option>
              </select>
            </label>
            <label class="field">
              <span>{{ t('computers.fieldUrl') }}</span>
              <input v-model="editing.url" class="mono" placeholder="http://192.168.1.20:8765" spellcheck="false" />
            </label>
          </div>
          <div v-if="formPublicHttp" class="comp-notice warn">
            <UiIcon name="alert" :size="15" class="ico" />
            <span>{{ t('computers.httpWarning') }}</span>
          </div>
          <label class="field">
            <span>{{ t('computers.fieldToken') }}</span>
            <input v-model="editing.token" type="password" autocomplete="new-password"
                   :placeholder="editing.editing ? t('computers.tokenKeep') : t('computers.tokenPlaceholder')" />
            <p class="hint">{{ t('computers.fieldTokenHint') }}</p>
          </label>
          <label class="field">
            <span>{{ t('computers.fieldWorkdir') }}</span>
            <input v-model="editing.workdir" class="mono" placeholder="/data/mrouteagent-work" spellcheck="false" />
          </label>
          <label class="comp-switch" :title="t('computers.enabledHint')">
            <input v-model="editing.enabled" type="checkbox" /> {{ t('computers.enabled') }}
          </label>

          <div class="row" style="margin-top: 12px">
            <button type="button" class="ghost" :disabled="testing" @click="testForm">
              {{ testing ? t('computers.testing') : t('computers.test') }}
            </button>
            <span class="spacer"></span>
            <span class="small muted">{{ t('computers.testBeforeSave') }}</span>
          </div>
          <div class="comp-testbox" :class="[formResult ? 'show' : '', formResult ? testResultClass(formResult.code) : '']">
            <template v-if="formResult">
              <b>{{ formResult.ok ? t('computers.testOk') : codeLabel(formResult.code) }}</b>
              <span> {{ formResult.message }}</span>
              <template v-if="formResult.warning"> · ⚠ {{ formResult.warning }}</template>
            </template>
          </div>
          <p class="comp-form-error" :class="{ show: !!formError }">{{ formError ? (t(formError) === formError ? formError : t(formError)) : '' }}</p>
        </div>
        <div class="modal-foot">
          <button type="button" class="ghost" @click="closeForm">{{ t('common.cancel') }}</button>
          <button type="submit" :disabled="saving">{{ saving ? '…' : t('common.save') }}</button>
        </div>
      </form>
    </div>
  </div>
</template>
