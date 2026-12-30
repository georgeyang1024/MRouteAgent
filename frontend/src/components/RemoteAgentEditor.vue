<script setup>
// 远程 A2A 自定义 Agent 的添加/编辑弹窗（票 15，spec 0149 §2/§5）：
// 字段校验在前端（remoteAgents.js 纯函数），「测试连接」调 probe 接口展示
// 名片摘要或原因码中文文案；保存调 POST/PUT；令牌不回显，编辑留空＝不改，
// 勾「清除令牌」＝发空串。
import { computed, reactive, ref, watch } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import {
  normalizeRemoteUrl, probeSummary, remoteBadge, remoteCreatePayload, remoteFormOk, remoteFormProblems,
  remoteProbeOk, remoteUpdatePayload,
} from '../remoteAgents'

const props = defineProps({ agent: { type: Object, default: null } }) // null = 新建
const emit = defineEmits(['saved', 'close'])
const editing = computed(() => !!props.agent)

const form = reactive({
  name: props.agent?.name || '',
  display_name: props.agent?.display_name || '',
  icon: props.agent?.icon || '🤖',
  description: props.agent?.description || '',
  url: props.agent?.url || '',
  protocol: props.agent?.protocol || '1.0',
  token: '',
})
const hasToken = computed(() => !!props.agent?.has_token)
const clearToken = ref(false)
const busy = ref(false)
const formError = ref('')
const probe = ref(null) // { state: 'ok'|'fail', lines: [], reason: '', detail: '', status: 0 }
const probing = ref(false)

const problems = computed(() => remoteFormProblems(form, { withName: !editing.value }))
const problemText = (key) => (problems.value[key] ? t('remoteAgent.form.' + problems.value[key]) : '')
const probeOk = computed(() => remoteProbeOk(form))

// 地址/协议/令牌一改，旧的测试结果就作废（ux-review R4，同 H3）；勾「清除令牌」时输入框禁用并清空
watch(() => [form.url, form.protocol, form.token, clearToken.value], () => { probe.value = null })
watch(clearToken, (on) => { if (on) form.token = '' })

async function runProbe() {
  if (!remoteProbeOk(form)) return
  probing.value = true
  probe.value = null
  try {
    const body = { url: normalizeRemoteUrl(form.url), protocol: form.protocol }
    if (form.token && !clearToken.value) body.token = form.token
    const out = await api.post('/agents/remote/probe', body)
    probe.value = out?.ok
      ? { state: 'ok', lines: probeSummary(out.card) }
      : { state: 'fail', reason: out?.reason || 'other', detail: out?.detail || '', status: out?.status || 0 }
  } catch (e) {
    probe.value = { state: 'fail', reason: 'other', detail: e.message, status: 0 }
  } finally { probing.value = false }
}

function probeText() {
  const p = probe.value
  if (!p) return ''
  if (p.state === 'ok') return t('remoteAgent.probeOk')
  const reason = t('remoteAgent.probe.' + (p.status ? 'status' : p.reason || 'other'),
    p.status ? { n: p.status } : {})
  const extra = ['protocol_mismatch'].includes(p.reason)
    ? `（${p.detail}）` : (p.detail ? `（${p.detail}）` : '')
  return `${t('remoteAgent.probeFailed')}：${reason}${extra}`
}

async function save() {
  formError.value = ''
  if (!remoteFormOk(form, { withName: !editing.value })) return
  busy.value = true
  try {
    if (editing.value) await api.put('/agents/remote/' + encodeURIComponent(props.agent.name),
      remoteUpdatePayload(form, { clearToken: clearToken.value }))
    else await api.post('/agents/remote', remoteCreatePayload(form))
    emit('saved')
  } catch (e) { formError.value = e.message } finally { busy.value = false }
}

const badge = computed(() => remoteBadge(form.protocol))
</script>

<template>
  <div class="modal-mask fit">
    <div class="modal agent-dialog">
      <div class="modal-head">
        <h3>{{ t(editing ? 'remoteAgent.editTitle' : 'remoteAgent.newTitle') }}
          <span class="src-tag">{{ badge }}</span></h3>
        <span class="spacer"></span>
        <button class="ghost" @click="emit('close')">{{ t('common.close') }}</button>
      </div>
      <p v-if="formError" class="error-text small">{{ formError }}</p>

      <div class="row" style="flex-wrap: nowrap">
        <label class="field" style="flex: 1 1 60%">
          <span class="field-label">{{ t('remoteAgent.name') }}</span>
          <input v-model="form.name" class="mono" :disabled="editing"
                 :placeholder="t('remoteAgent.nameHint')" spellcheck="false" />
          <span v-if="problemText('name')" class="error-text small">{{ problemText('name') }}</span>
        </label>
        <label class="field" style="flex: 0 0 72px">
          <span class="field-label">{{ t('remoteAgent.icon') }}</span>
          <input v-model="form.icon" style="text-align: center" />
          <span v-if="problemText('icon')" class="error-text small">{{ problemText('icon') }}</span>
        </label>
      </div>
      <label class="field">
        <span class="field-label">{{ t('remoteAgent.displayName') }}</span>
        <input v-model="form.display_name" :placeholder="t('remoteAgent.displayNameHint', { name: form.name || '—' })" />
        <span v-if="problemText('display_name')" class="error-text small">{{ problemText('display_name') }}</span>
      </label>
      <label class="field">
        <span class="field-label">{{ t('remoteAgent.description') }}</span>
        <textarea v-model="form.description" rows="2" :placeholder="t('remoteAgent.descriptionHint')"></textarea>
        <span v-if="problemText('description')" class="error-text small">{{ problemText('description') }}</span>
      </label>
      <label class="field">
        <span class="field-label">{{ t('remoteAgent.url') }}</span>
        <input v-model="form.url" class="mono" :placeholder="t('remoteAgent.urlHint')" spellcheck="false" />
        <span v-if="problemText('url')" class="error-text small">{{ problemText('url') }}</span>
      </label>
      <label class="field">
        <span class="field-label">{{ t('remoteAgent.protocol') }}</span>
        <span class="row" style="gap: 14px">
          <label class="row" style="gap: 4px; flex: none"><input v-model="form.protocol" type="radio" value="1.0" />
            {{ t('remoteAgent.protocol') }} 1.0</label>
          <label class="row" style="gap: 4px; flex: none"><input v-model="form.protocol" type="radio" value="0.3.0" />
            {{ t('remoteAgent.protocol') }} 0.3.0</label>
        </span>
        <span v-if="problemText('protocol')" class="error-text small">{{ problemText('protocol') }}</span>
        <span class="hint">{{ t('remoteAgent.protocolHint') }}</span>
      </label>
      <label class="field">
        <span class="field-label">{{ t('remoteAgent.token') }}
          <span v-if="hasToken" class="src-tag">{{ t('remoteAgent.tokenSet') }}</span></span>
        <input v-model="form.token" type="password" autocomplete="new-password" :disabled="clearToken"
               :placeholder="t('remoteAgent.tokenHint')" />
        <span v-if="problemText('token')" class="error-text small">{{ problemText('token') }}</span>
        <span v-if="editing" class="hint">{{ t('remoteAgent.tokenEditHint') }}
          <label class="row" style="gap: 4px; display: inline-flex"><input v-model="clearToken" type="checkbox" />
            {{ t('remoteAgent.tokenClear') }}</label></span>
      </label>

      <div class="row" style="align-items: center">
        <button type="button" class="ghost" :disabled="probing || !probeOk" @click="runProbe">
          {{ probing ? t('remoteAgent.testing') : t('remoteAgent.test') }}</button>
        <span v-if="probe" :class="probe.state === 'ok' ? 'ok-text small' : 'error-text small'" aria-live="polite">
          <template v-if="probe.state === 'ok'">{{ t('remoteAgent.probeOk') }}</template>
          <template v-else>{{ probeText() }}</template>
        </span>
      </div>
      <p v-if="probe?.state === 'ok'" class="hint small" style="margin: 2px 0 0" aria-live="polite">{{ probe.lines.join(' · ') }}</p>

      <div class="modal-foot">
        <button class="ghost" @click="emit('close')">{{ t('common.cancel') }}</button>
        <button :disabled="busy || !remoteFormOk(form, { withName: !editing })" @click="save">{{ t('remoteAgent.save') }}</button>
      </div>
    </div>
  </div>
</template>
