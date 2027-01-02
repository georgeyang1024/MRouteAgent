<script setup>
// 电脑设置（ADR 0130 / 规格 0130 票 08）：登记远程 MRouteAgent 电脑、测试连接、启停与删除。
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { fmtTime } from '../util'
import { askConfirm } from '../confirm'
import UiIcon from '../components/UiIcon.vue'
import {
  ALL_BACKENDS, REMOTE_BASE_BACKEND, backendLabel, backendUnavailableReason, createPayload, defaultRemoteBackend,
  modelsPayload, probePayload, remoteBackends, selfBackendAllowed,
  statusClass, testPayload, testResultClass, updatePayload, validateComputerForm,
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
const localBackends = ref(['mrouteagent'])
const modelOptions = ref([])
const modelsLoading = ref(false)
const modelsError = ref('')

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
    try {
      const caps = await api.get('/computer-backends')
      if (Array.isArray(caps.backends)) localBackends.value = caps.backends
    } catch { /* keep the base backend */ }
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
const onlineCount = computed(() => items.value.filter((c) => c.enabled && c.status === 'online').length)
const attentionCount = computed(() => items.value.filter((c) => c.enabled && ['offline', 'unauthorized', 'incompatible', 'error'].includes(c.status)).length)
const disabledCount = computed(() => items.value.filter((c) => !c.enabled).length)

function resetModels() {
  modelOptions.value = []
  modelsError.value = ''
}

// 远端电脑的后端列表（ADR 0136）：输入地址与令牌后自动握手拉取，不再显示本机后端。
const probeBackends = ref(null) // null = 尚未探测到
const probeError = ref('')
const probing = ref(false)
let probeTimer
let probeSeq = 0

function resetProbe() {
  clearTimeout(probeTimer)
  probeSeq += 1
  probeBackends.value = null
  probeError.value = ''
  probing.value = false
}

watch(() => {
  const f = editing.value
  return f && [f.target, f.url, f.token]
}, () => {
  resetProbe()
  const f = editing.value
  if (!f || f.target === 'self') return
  const url = String(f.url || '').trim()
  if (!url) return
  if (!String(f.token || '').trim() && !f.editing) return // 新建时先有令牌才可能握手
  probeTimer = setTimeout(runProbe, 500)
})

async function runProbe() {
  const f = editing.value
  if (!f) return
  const seq = ++probeSeq
  probing.value = true
  probeError.value = ''
  try {
    const res = await api.post('/computers/probe', probePayload(f))
    if (seq !== probeSeq || editing.value !== f) return
    if (res && res.ok && Array.isArray(res.backends)) {
      probeBackends.value = res.backends
      // 新建时当前选中的后端远端没有：换成远端声明的第一个（mrouteagent 优先）
      if (!f.editing && !res.backends.includes(f.backend) && res.backends.length) {
        f.backend = res.backends.includes(REMOTE_BASE_BACKEND) ? REMOTE_BASE_BACKEND : res.backends[0]
      }
    } else {
      probeBackends.value = null
      probeError.value = (res && res.message) || t('computers.probeFailed')
    }
  } catch (e) {
    if (seq !== probeSeq) return
    probeBackends.value = null
    probeError.value = e.message
  } finally {
    if (seq === probeSeq) probing.value = false
  }
}

function defaultSelfBackend() {
  const pick = ALL_BACKENDS.find((b) => selfBackendAllowed(b) && localBackends.value.includes(b))
  return pick || 'pi'
}

function openAdd() {
  formError.value = ''
  formResult.value = null
  resetModels()
  editing.value = { editing: false, id: '', name: '', backend: defaultSelfBackend(), target: 'self',
    url: '', token: '', workdir: '', model: '', enabled: true }
}
function openEdit(c) {
  formError.value = ''
  formResult.value = null
  resetModels()
  editing.value = { editing: true, originalId: c.id, id: c.id, name: c.name, backend: c.backend,
    target: c.target || 'remote', url: c.url, token: '', workdir: c.workdir,
    model: c.model || '', enabled: !!c.enabled }
  loadModels()
}
const isSelf = computed(() => editing.value?.target === 'self')
function setTarget(target) {
  const f = editing.value
  if (!f || f.target === target) return
  f.target = target
  if (target === 'self' && !selfBackendAllowed(f.backend)) f.backend = defaultSelfBackend()
  // 远程目标：基础协议后端 mrouteagent 始终可用，新建时默认选它（ADR 0136 修订）
  if (target === 'remote' && !f.editing) f.backend = defaultRemoteBackend()
  resetModels()
}
function closeForm() {
  editing.value = null
  formError.value = ''
  formResult.value = null
  resetModels()
  resetProbe()
}

async function loadModels() {
  const f = editing.value
  if (!f || modelsLoading.value) return
  modelsLoading.value = true
  modelsError.value = ''
  try {
    const res = await api.post('/computers/models', modelsPayload(f))
    if (res && res.ok) {
      modelOptions.value = Array.isArray(res.models) ? res.models : []
      if (!modelOptions.value.length) modelsError.value = t('computers.modelsEmpty')
    } else {
      modelOptions.value = []
      modelsError.value = (res && res.message) || ''
    }
  } catch (e) {
    modelOptions.value = []
    modelsError.value = e.message
  } finally {
    modelsLoading.value = false
  }
}
const formPublicHttp = computed(() => {
  const raw = String(editing.value?.url || '').trim()
  return /^http:\/\//i.test(raw) && !/^http:\/\/(localhost|127\.|\[::1\]|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(raw)
})
const probeHintText = computed(() => {
  if (isSelf.value) return ''
  if (probing.value) return t('computers.probeLoading')
  if (probeError.value) return probeError.value
  if (probeBackends.value) return t('computers.probeOk', { list: probeBackends.value.join(t('computers.probeJoin')) })
  return t('computers.probeHint')
})
const remoteSavedBackends = computed(() => {
  const f = editing.value
  if (!f || !f.editing) return null
  const saved = items.value.find((c) => c.id === f.originalId)
  return saved && Array.isArray(saved.remote_backends) ? saved.remote_backends : null
})
const remoteTestBackends = computed(() => (formResult.value && Array.isArray(formResult.value.backends)
  ? formResult.value.backends : null))
const remoteResolved = computed(() => !isSelf.value && [probeBackends.value, remoteTestBackends.value, remoteSavedBackends.value]
  .some((list) => Array.isArray(list) && list.length > 0))
const availableBackends = computed(() => {
  const f = editing.value
  if (!f) return ALL_BACKENDS
  if (isSelf.value) return localBackends.value
  // 远程电脑：探测/测试/已存记录声明了什么就是什么；尚未探测时基础协议后端 mrouteagent 始终可选
  return remoteBackends(probeBackends.value, remoteTestBackends.value, remoteSavedBackends.value)
})
const unavailableLabel = (b) => t(backendUnavailableReason(b, availableBackends.value) === 'notInstalled'
  ? 'computers.notInstalled' : 'computers.notDetected')
const backendDisabled = (b) => !availableBackends.value.includes(b) || (isSelf.value && !selfBackendAllowed(b))
const backendNote = (b) => {
  if (isSelf.value && !selfBackendAllowed(b)) return `（${t('computers.selfBackendUnsupported')}）`
  if (availableBackends.value.includes(b)) return ''
  // 远端还没探测出后端：整排都未知，注释交给下方的探测提示行，不逐项标注
  if (!isSelf.value && !remoteResolved.value) return ''
  return `（${unavailableLabel(b)}）`
}

async function testForm() {
  const f = editing.value
  if (!f || testing.value) return
  formError.value = validateComputerForm(f, f.editing)
  if (formError.value) return
  testing.value = true
  formResult.value = null
  try {
    formResult.value = await api.post('/computers/test', testPayload(f))
    if (formResult.value && formResult.value.ok) loadModels()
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
    <header class="comp-head">
      <div class="comp-head-main">
        <span class="comp-head-icon"><UiIcon name="monitor" :size="20" /></span>
        <div>
          <h1>{{ t('computers.title') }}</h1>
          <p>{{ t('computers.subtitle') }}</p>
        </div>
      </div>
      <div class="comp-head-actions">
        <button class="ghost comp-btn" :disabled="loading" @click="load">
          <UiIcon :name="loading ? 'loader' : 'repeat'" :size="14" /> {{ t('computers.refresh') }}
        </button>
        <button class="comp-btn primary" @click="openAdd">
          <UiIcon name="plus" :size="15" /> {{ t('computers.add') }}
        </button>
      </div>
    </header>

    <section v-if="items.length" class="comp-overview">
      <div class="comp-stats">
        <div class="comp-stat">
          <span class="comp-stat-label">{{ t('computers.statTotal') }}</span>
          <strong class="comp-stat-value">{{ items.length }}</strong>
        </div>
        <div class="comp-stat ok">
          <span class="comp-stat-label">{{ t('computers.statOnline') }}</span>
          <strong class="comp-stat-value">{{ onlineCount }}</strong>
        </div>
        <div class="comp-stat warn">
          <span class="comp-stat-label">{{ t('computers.statAttention') }}</span>
          <strong class="comp-stat-value">{{ attentionCount }}</strong>
        </div>
        <div class="comp-stat muted">
          <span class="comp-stat-label">{{ t('computers.statDisabled') }}</span>
          <strong class="comp-stat-value">{{ disabledCount }}</strong>
        </div>
      </div>
      <div class="comp-backends">
        <span class="comp-backends-label">{{ t('computers.localBackends') }}</span>
        <span v-for="b in localBackends" :key="b" class="comp-badge backend" :class="{ mra: b === 'mrouteagent' }">{{ backendLabel(b) }}</span>
      </div>
    </section>

    <div class="comp-notice">
      <span class="comp-notice-icon"><UiIcon name="alert" :size="15" /></span>
      <div class="comp-notice-text">
        <b>{{ t('computers.noticeTitle') }}</b>
        <span>{{ t('computers.noticeBody') }}</span>
      </div>
    </div>
    <p v-if="error" class="comp-alert">
      <UiIcon name="alert" :size="14" /> <span>{{ error }}</span>
    </p>

    <div v-if="empty" class="comp-empty">
      <span class="comp-empty-icon"><UiIcon name="monitor" :size="28" /></span>
      <p>{{ t('computers.empty') }}</p>
      <button class="comp-btn primary" @click="openAdd"><UiIcon name="plus" :size="15" /> {{ t('computers.add') }}</button>
    </div>

    <p v-else-if="loading && !items.length" class="comp-loading">{{ t('common.loading') }}</p>

    <div v-else class="comp-list">
      <article v-for="c in items" :key="c.id" class="comp-item"
               :class="[!c.enabled ? 'disabled' : '', 'is-' + (statusClass(c.status) || 'unknown')]">
        <div class="comp-card-head">
          <div class="comp-ident">
            <span class="comp-avatar"><UiIcon name="monitor" :size="17" /></span>
            <div class="comp-ident-text">
              <div class="comp-name">
                <strong>{{ c.name }}</strong>
                <span class="comp-slug mono">{{ c.id }}</span>
                <span class="comp-badge backend" :class="{ mra: c.backend === 'mrouteagent' }">{{ backendLabel(c.backend, { later: t('computers.later') }) }}</span>
                <span v-if="c.target === 'self'" class="comp-badge">{{ t('computers.targetSelf') }}</span>
                <span v-if="c.public_http" class="comp-badge warnings" :title="t('computers.httpWarning')"><UiIcon name="alert" :size="11" /> http</span>
              </div>
              <div class="comp-url mono" :title="c.url">{{ c.url }}</div>
            </div>
          </div>
          <div class="comp-card-side">
            <span class="comp-status" :class="statusClass(c.status) || 'unknown'">
              <span class="comp-dot" :class="statusClass(c.status)"></span>
              <span>{{ statusLabel(c.status) }}</span>
            </span>
            <label class="comp-switch" :title="t('computers.enabledHint')">
              <input type="checkbox" :checked="c.enabled" @change="toggleEnabled(c, $event.target.checked)" />
              <span>{{ t('computers.enabled') }}</span>
            </label>
          </div>
        </div>

        <div v-if="c.status_error" class="comp-status-detail err">
          <UiIcon name="alert" :size="13" /><span>{{ c.status_error }}</span>
        </div>

        <div class="comp-card-body">
          <div class="comp-fact">
            <span class="comp-fact-label">{{ t('computers.fieldWorkdir') }}</span>
            <span class="comp-path" :title="c.workdir"><UiIcon name="folder" :size="13" /><span>{{ c.workdir }}</span></span>
          </div>
          <div v-if="c.model" class="comp-fact">
            <span class="comp-fact-label">{{ t('computers.fieldModel') }}</span>
            <span class="comp-path mono" :title="c.model"><span>{{ c.model }}</span></span>
          </div>
          <div class="comp-fact">
            <span class="comp-fact-label">{{ t('computers.boundAgents') }}</span>
            <span v-if="c.bound_agents && c.bound_agents.length" class="comp-bound-list">
              <span v-for="(a, i) in c.bound_agents" :key="a.name || a.display_name || i" class="comp-agent-chip">{{ a.display_name || a.name }}</span>
            </span>
            <span v-else class="comp-fact-empty">{{ t('computers.noBoundAgents') }}</span>
          </div>
        </div>

        <div class="comp-card-foot">
          <div class="comp-meta">
            <span v-if="c.latency_ms != null" class="comp-meta-item"><UiIcon name="gauge" :size="12" /> {{ t('computers.latency') }} {{ latencyText(c.latency_ms) }}</span>
            <span v-if="c.remote_version" class="comp-meta-item"><UiIcon name="layers" :size="12" /> v{{ c.remote_version }}</span>
            <span v-if="c.last_checked_at" class="comp-meta-item"><UiIcon name="clock" :size="12" /> {{ t('computers.checkedAt', { time: fmtTime(c.last_checked_at) }) }}</span>
          </div>
          <div class="comp-actions">
            <button class="ghost comp-btn sm" :disabled="busyId === c.id" @click="testSaved(c)">
              <UiIcon :name="busyId === c.id ? 'loader' : 'repeat'" :size="13" />
              {{ busyId === c.id ? t('computers.testing') : t('computers.test') }}
            </button>
            <button class="ghost comp-btn sm" @click="openEdit(c)">{{ t('common.edit') }}</button>
            <button class="danger comp-btn sm" @click="remove(c)"><UiIcon name="trash" :size="13" /> {{ t('common.delete') }}</button>
          </div>
        </div>

        <div v-if="results[c.id]" class="comp-result" :class="testResultClass(results[c.id].code)">
          <UiIcon :name="results[c.id].ok ? 'check' : 'alert'" :size="14" />
          <span class="comp-result-text">
            {{ results[c.id].ok ? results[c.id].message : codeLabel(results[c.id].code) + '：' + results[c.id].message }}
            <template v-if="results[c.id].warning"> · ⚠ {{ results[c.id].warning }}</template>
          </span>
        </div>
      </article>
    </div>

    <!-- 使用说明卡片标准（UI 规范 §5.4）：默认收起的 details.usage-card，summary 文件夹图标 + 标题 + 箭头 -->
    <details class="usage-card comp-prep">
      <summary>
        <UiIcon name="folder" :size="15" />
        <span>{{ t('computers.prepTitle') }}</span>
        <span class="usage-card-chev"></span>
      </summary>
      <div class="usage-card-body">
        <p class="hint">{{ t('computers.prepIntro') }}</p>
        <ol class="comp-prep-list">
          <li>{{ t('computers.prepStep1') }}</li>
          <li>{{ t('computers.prepStep2') }}</li>
          <li>{{ t('computers.prepStep3') }}</li>
        </ol>
        <div class="comp-token-table">
          <div class="comp-token-row head">
            <span>{{ t('computers.tokenPerm') }}</span><span>{{ t('computers.tokenApi') }}</span>
            <span>{{ t('computers.tokenOther') }}</span>
          </div>
          <div class="comp-token-row">
            <span>{{ t('computers.tokenSpecial') }}</span>
            <span><input type="checkbox" checked disabled /> {{ t('computers.tokenApi') }}</span>
            <span>☐ {{ t('computers.tokenOther') }}</span>
          </div>
        </div>
        <p class="hint">{{ t('computers.tokenHint') }}</p>
      </div>
    </details>

    <div v-if="editing" class="modal-mask fit comp-modal-mask">
      <form class="modal comp-form" @submit.prevent="save">
        <div class="modal-head comp-form-head">
          <span class="comp-head-icon"><UiIcon name="monitor" :size="18" /></span>
          <div class="comp-form-title">
            <h3>{{ editing.editing ? t('computers.editTitle', { name: editing.name }) : t('computers.addTitle') }}</h3>
          </div>
          <button type="button" class="comp-form-close" :aria-label="t('common.close')" :title="t('common.close')" @click="closeForm">
            <UiIcon name="x" :size="16" />
          </button>
        </div>
        <div class="modal-body comp-form-body">
          <div class="comp-form-section">{{ t('computers.formIdentity') }}</div>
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
          <div class="comp-form-section">{{ t('computers.formConnection') }}</div>
          <div class="field">
            <span>{{ t('computers.fieldTarget') }}</span>
            <div class="comp-target-row">
              <button type="button" class="comp-target-btn" :class="{ active: isSelf }" @click="setTarget('self')">
                {{ t('computers.targetSelf') }}
              </button>
              <button type="button" class="comp-target-btn" :class="{ active: !isSelf }" @click="setTarget('remote')">
                {{ t('computers.targetRemote') }}
              </button>
            </div>
            <p class="hint">{{ isSelf ? t('computers.selfHint') : t('computers.remoteHint') }}</p>
          </div>
          <div class="row2">
            <label v-if="!isSelf" class="field">
              <span>{{ t('computers.fieldUrl') }}</span>
              <input v-model="editing.url" class="mono" placeholder="http://192.168.1.20:8765" spellcheck="false" />
            </label>
            <label class="field">
              <span>{{ t('computers.fieldBackend') }}</span>
              <select v-model="editing.backend">
                <option v-for="b in ALL_BACKENDS" :key="b" :value="b" :disabled="backendDisabled(b)">
                  {{ backendLabel(b) }}{{ backendNote(b) }}
                </option>
              </select>
            </label>
          </div>
          <p v-if="!isSelf" class="hint" :class="{ 'comp-model-err': !!probeError }">{{ probeHintText }}</p>
          <div v-if="!isSelf && formPublicHttp" class="comp-notice warn">
            <span class="comp-notice-icon"><UiIcon name="alert" :size="14" /></span>
            <span class="comp-notice-text">{{ t('computers.httpWarning') }}</span>
          </div>
          <label v-if="!isSelf" class="field">
            <span>{{ t('computers.fieldToken') }}</span>
            <input v-model="editing.token" type="password" autocomplete="new-password"
                   :placeholder="editing.editing ? t('computers.tokenKeep') : t('computers.tokenPlaceholder')" />
            <p class="hint">{{ t('computers.fieldTokenHint') }}</p>
          </label>
          <label class="field">
            <span>{{ t('computers.fieldWorkdir') }}</span>
            <input v-model="editing.workdir" class="mono" placeholder="/data/mrouteagent-work" spellcheck="false" />
          </label>
          <div class="field">
            <span>{{ t('computers.fieldModel') }}</span>
            <div class="comp-model-row">
              <select v-model="editing.model">
                <option value="">{{ t('computers.modelDefault') }}</option>
                <option v-for="m in modelOptions" :key="m" :value="m">{{ m }}</option>
                <option v-if="editing.model && !modelOptions.includes(editing.model)" :value="editing.model">{{ editing.model }}</option>
              </select>
              <button type="button" class="ghost comp-btn" :disabled="modelsLoading" @click="loadModels">
                <UiIcon :name="modelsLoading ? 'loader' : 'repeat'" :size="14" />
                {{ modelsLoading ? t('computers.modelsLoading') : t('computers.loadModels') }}
              </button>
            </div>
            <p class="hint">{{ t('computers.modelsHint') }}</p>
            <p v-if="modelsError" class="hint comp-model-err">{{ modelsError }}</p>
          </div>
          <label class="comp-switch" :title="t('computers.enabledHint')">
            <input v-model="editing.enabled" type="checkbox" /> <span>{{ t('computers.enabled') }}</span>
          </label>

          <div class="comp-test-row">
            <button type="button" class="ghost comp-btn" :disabled="testing" @click="testForm">
              <UiIcon :name="testing ? 'loader' : 'repeat'" :size="14" />
              {{ testing ? t('computers.testing') : t('computers.test') }}
            </button>
            <span class="hint">{{ t('computers.testBeforeSave') }}</span>
          </div>
          <div v-if="formResult" class="comp-testbox show" :class="testResultClass(formResult.code)">
            <UiIcon :name="formResult.ok ? 'check' : 'alert'" :size="14" />
            <span>
              <b>{{ formResult.ok ? t('computers.testOk') : codeLabel(formResult.code) }}</b>
              <span> {{ formResult.message }}</span>
              <template v-if="formResult.warning"> · ⚠ {{ formResult.warning }}</template>
            </span>
          </div>
          <p class="comp-form-error" :class="{ show: !!formError }">{{ formError ? (t(formError) === formError ? formError : t(formError)) : '' }}</p>
        </div>
        <div class="modal-foot comp-form-foot">
          <button type="button" class="ghost comp-btn" @click="closeForm">{{ t('common.cancel') }}</button>
          <button type="submit" class="comp-btn primary" :disabled="saving">{{ saving ? '…' : t('common.save') }}</button>
        </div>
      </form>
    </div>
  </div>
</template>
