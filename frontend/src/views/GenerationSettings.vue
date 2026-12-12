<script setup>
// 两张生成服务卡片（ADR 0091，票 01）：生图这一票就能存能读能测连接；生视频
// 用同一套字段与接口，先能切换、保存。字段按协议变，密钥输入框留空表示不改，
// 接口只回 api_key_set，界面永远拿不到也不显示原文。测试连接只在点击时发一次
// 最轻的 GET，失败只标在这张卡片上，不自动探测。
import { onMounted, ref } from 'vue'
import { deleteGenerationConfig, getGenerationConfigs, saveGenerationConfig, testGenerationConfig } from '../api'
import { t } from '../i18n'
import UiSelect from '../components/UiSelect.vue'

const KINDS = ['image', 'video']
const PROTOCOLS = ['openai', 'comfyui', 'comfy_router']
const PROTOCOL_LABELS = {
  openai: 'generation.openai', comfyui: 'generation.comfyui', comfy_router: 'generation.router',
}

function blank() {
  return {
    protocol: 'openai', base_url: '', api_key: '', api_key_set: false, configured: false,
    timeout_s: 300, model: '', size: '', batch_size: 1, workflow_template: '', body_template: '',
  }
}

const forms = ref(null)
const loadError = ref('')
const errors = ref({ image: '', video: '' })
const fieldErrors = ref({ image: {}, video: {} })
const results = ref({ image: null, video: null })
const busy = ref({ image: false, video: false })
const saved = ref({ image: false, video: false })
const restored = ref({ image: false, video: false })

async function load() {
  try {
    const rows = await getGenerationConfigs()
    const next = {}
    for (const row of rows) next[row.kind] = { ...blank(), timeout_s: row.kind === 'video' ? 1200 : 300, ...row, api_key: '' }
    forms.value = next
    loadError.value = ''
  } catch (e) {
    loadError.value = e.message
  }
}

function payload(kind) {
  const f = forms.value[kind]
  return {
    protocol: f.protocol, base_url: f.base_url, api_key: f.api_key, timeout_s: f.timeout_s,
    model: f.model, size: f.size, batch_size: f.batch_size,
    workflow_template: f.workflow_template, body_template: f.body_template,
  }
}

// 后端指出哪一项不合法，错误同时出现在卡片顶部和对应字段下面。
function fieldsFrom(message) {
  const text = String(message || '')
  const out = {}
  if (/base_url|地址/i.test(text)) out.base_url = text
  if (/timeout_s|超时/i.test(text)) out.timeout_s = text
  if (/batch_size|张数/i.test(text)) out.batch_size = text
  if (/protocol|协议/i.test(text)) out.protocol = text
  if (/provider\/model|model must/i.test(text)) out.model = text
  return out
}

function clearField(kind, key) {
  errors.value[kind] = ''
  if (key) fieldErrors.value[kind][key] = ''
}

async function save(kind) {
  busy.value[kind] = true
  errors.value[kind] = ''
  fieldErrors.value[kind] = {}
  results.value[kind] = null
  try {
    await saveGenerationConfig(kind, payload(kind))
    await load()
    saved.value[kind] = true
    setTimeout(() => (saved.value[kind] = false), 2000)
  } catch (e) {
    errors.value[kind] = e.message
    fieldErrors.value[kind] = fieldsFrom(e.message)
  } finally {
    busy.value[kind] = false
  }
}

async function reset(kind) {
  busy.value[kind] = true
  errors.value[kind] = ''
  fieldErrors.value[kind] = {}
  results.value[kind] = null
  try {
    await deleteGenerationConfig(kind)
    await load()
    restored.value[kind] = true
    setTimeout(() => (restored.value[kind] = false), 2000)
  } catch (e) {
    errors.value[kind] = e.message
  } finally {
    busy.value[kind] = false
  }
}

async function test(kind) {
  busy.value[kind] = true
  results.value[kind] = null
  try {
    const out = await testGenerationConfig(kind, payload(kind))
    results.value[kind] = out
  } catch (e) {
    // 校验错误也只落在这一项上；已经填的字还在表单里。
    results.value[kind] = { ok: false, error: e.message }
  } finally {
    busy.value[kind] = false
  }
}
onMounted(load)
</script>

<template>
  <p v-if="loadError" class="error-text">{{ loadError }}</p>
  <template v-if="forms">
    <form v-for="kind in KINDS" :key="kind" class="card" @submit.prevent="save(kind)">
      <h2>{{ t('generation.' + kind + 'Card') }}</h2>
      <p class="hint">{{ t('generation.' + kind + 'Hint') }}</p>
      <p v-if="!forms[kind].available" class="hint">{{ t('generation.notConfigured') }}</p>
      <p v-if="errors[kind]" class="error-text">{{ errors[kind] }}</p>

      <label class="field" style="max-width: 480px">
        <span>{{ t('generation.protocol') }}</span>
        <UiSelect
          v-model="forms[kind].protocol"
          :options="PROTOCOLS.map((protocol) => ({ value: protocol, label: t(PROTOCOL_LABELS[protocol]) }))"
          @change="clearField(kind, 'protocol')"
        />
        <p v-if="fieldErrors[kind].protocol" class="error-text">{{ fieldErrors[kind].protocol }}</p>
        <p class="hint">{{ t('generation.protocolHint') }}</p>
      </label>

      <div class="grid2" style="max-width: 640px">
        <label class="field">
          <span>{{ t('generation.baseUrl') }}</span>
          <input v-model="forms[kind].base_url" spellcheck="false" :aria-invalid="!!fieldErrors[kind].base_url"
                 @input="clearField(kind, 'base_url')" />
          <p v-if="fieldErrors[kind].base_url" class="error-text">{{ fieldErrors[kind].base_url }}</p>
          <p class="hint">{{ t('generation.baseUrlHint') }}</p>
        </label>
        <label class="field">
          <span>{{ t('generation.timeout') }}</span>
          <input v-model="forms[kind].timeout_s" type="number" min="1" max="86400" step="1"
                 :aria-invalid="!!fieldErrors[kind].timeout_s" @input="clearField(kind, 'timeout_s')" />
          <p v-if="fieldErrors[kind].timeout_s" class="error-text">{{ fieldErrors[kind].timeout_s }}</p>
          <p class="hint">{{ t('generation.timeoutHint') }}</p>
        </label>
      </div>

      <label class="field" style="max-width: 480px">
        <span>{{ t('generation.apiKey') }}</span>
        <input v-model="forms[kind].api_key" type="password" autocomplete="new-password" spellcheck="false" />
        <p class="hint">{{ forms[kind].api_key_set ? t('generation.apiKeySaved') : '' }}</p>
        <p class="hint">{{ t('generation.apiKeyHint') }}</p>
      </label>

      <template v-if="forms[kind].protocol === 'openai'">
        <div class="grid2" style="max-width: 640px">
          <label class="field">
            <span>{{ t('generation.model') }}</span>
            <input v-model="forms[kind].model" spellcheck="false" />
            <p class="hint">{{ t('generation.modelHint') }}</p>
          </label>
          <div>
            <label class="field">
              <span>{{ t('generation.size') }}</span>
              <input v-model="forms[kind].size" spellcheck="false" />
              <p class="hint">{{ t('generation.sizeHint') }}</p>
            </label>
            <label class="field">
              <span>{{ t('generation.count') }}</span>
              <input v-model="forms[kind].batch_size" type="number" min="1" max="100" step="1"
                     :aria-invalid="!!fieldErrors[kind].batch_size" @input="clearField(kind, 'batch_size')" />
              <p v-if="fieldErrors[kind].batch_size" class="error-text">{{ fieldErrors[kind].batch_size }}</p>
              <p class="hint">{{ t('generation.countHint') }}</p>
            </label>
          </div>
        </div>
      </template>

      <label v-else-if="forms[kind].protocol === 'comfyui'" class="field" style="max-width: 640px">
        <span>{{ t('generation.workflow') }}</span>
        <textarea v-model="forms[kind].workflow_template" class="gen-template" rows="10" spellcheck="false"></textarea>
        <p class="hint">{{ t('generation.workflowHint') }}</p>
      </label>

      <template v-else>
        <label class="field" style="max-width: 480px">
          <span>{{ t('generation.routerModel') }}</span>
          <input v-model="forms[kind].model" spellcheck="false" />
          <p v-if="fieldErrors[kind].model" class="error-text">{{ fieldErrors[kind].model }}</p>
          <p class="hint">{{ t('generation.routerModelHint') }}</p>
        </label>
        <label class="field" style="max-width: 640px">
          <span>{{ t('generation.bodyTemplate') }}</span>
          <textarea v-model="forms[kind].body_template" class="gen-template" rows="10" spellcheck="false"></textarea>
          <p class="hint">{{ t('generation.bodyTemplateHint') }}</p>
        </label>
      </template>

      <div class="row" style="margin-top: 10px">
        <button type="submit" :disabled="busy[kind]">{{ t('common.save') }}</button>
        <button type="button" class="ghost" :disabled="busy[kind]" @click="test(kind)">
          {{ busy[kind] ? t('generation.testing') : t('generation.test') }}
        </button>
        <button type="button" class="ghost" :disabled="busy[kind]" @click="reset(kind)">{{ t('common.restore') }}</button>
        <span v-if="saved[kind]" class="ok-text">{{ t('common.saved') }}</span>
        <span v-if="restored[kind]" class="ok-text">{{ t('generation.resetDone') }}</span>
      </div>
      <p v-if="results[kind]" :class="results[kind].ok ? 'ok-text' : 'error-text'">
        {{ results[kind].ok ? t('generation.testOk', { ms: results[kind].latency_ms })
                            : t('generation.testFailed', { error: results[kind].error }) }}
      </p>
    </form>
  </template>
</template>
