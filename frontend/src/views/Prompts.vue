<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'

const systemPrompt = ref('')
// The images section (ADR 0053): fills {vision} in turns whose image switch is
// on. null when the service is older and has no such section.
const vision = ref(null)
// The memory section (ADR 0054): fills {memory} in turns whose memory switch is
// on. null when the service is older and has no such section.
const memory = ref(null)
// The delegation section: fills {parallel_tasks} in turns that can start
// AgentTasks. null when the service is older and has no such section.
const delegation = ref(null)
const meta = ref(null)
const defaults = ref(null)
const error = ref('')
const saved = ref('')

onMounted(async () => {
  try {
    const [s, m] = await Promise.all([api.get('/settings'), api.get('/meta')])
    systemPrompt.value = s.system_prompt
    vision.value = s.mode_prompts?.vision ?? null
    memory.value = s.mode_prompts?.memory ?? null
    delegation.value = s.mode_prompts?.delegation ?? null
    defaults.value = s.defaults
    meta.value = m
  } catch (e) {
    error.value = e.message
  }
})

async function save(which, body) {
  try {
    await api.put('/settings', body)
    error.value = ''
    saved.value = which
    setTimeout(() => saved.value === which && (saved.value = ''), 2000)
    return true
  } catch (e) {
    error.value = e.message
    return false
  }
}
// An emptied section is stored as the default: show what the service keeps.
async function saveVision() {
  if (await save('vision', { mode_prompts: { vision: vision.value } }) && !vision.value.trim()) {
    vision.value = defaults.value.mode_prompts.vision
  }
}
async function saveMemory() {
  if (await save('memory', { mode_prompts: { memory: memory.value } }) && !memory.value.trim()) {
    memory.value = defaults.value.mode_prompts.memory
  }
}
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <template v-if="defaults">
    <div class="card">
      <div class="row">
        <h2 style="margin: 0">{{ t('prompts.systemPrompt') }}</h2>
        <span v-if="systemPrompt !== defaults.system_prompt" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button class="link" @click="systemPrompt = defaults.system_prompt">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin-bottom: 8px">{{ t('prompts.systemHint') }}</p>
      <textarea v-model="systemPrompt" rows="20" spellcheck="false"></textarea>
      <div class="row" style="margin-top: 10px">
        <button @click="save('system', { system_prompt: systemPrompt })">{{ t('common.save') }}</button>
        <span v-if="saved === 'system'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </div>
    <div v-if="memory !== null" class="card">
      <div class="row">
        <h2 style="margin: 0">{{ t('prompts.modeMemory') }}</h2>
        <span v-if="memory !== defaults.mode_prompts.memory" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button class="link" @click="memory = defaults.mode_prompts.memory">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin-bottom: 8px">{{ t('prompts.modeMemoryHint') }}</p>
      <textarea v-model="memory" rows="16" spellcheck="false"></textarea>
      <div class="row" style="margin-top: 10px">
        <button @click="saveMemory">{{ t('common.save') }}</button>
        <span v-if="saved === 'memory'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </div>
    <div v-if="vision !== null" class="card">
      <div class="row">
        <h2 style="margin: 0">{{ t('prompts.modeVision') }}</h2>
        <span v-if="vision !== defaults.mode_prompts.vision" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button class="link" @click="vision = defaults.mode_prompts.vision">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin-bottom: 8px">{{ t('prompts.modeVisionHint') }}</p>
      <textarea v-model="vision" rows="10" spellcheck="false"></textarea>
      <div class="row" style="margin-top: 10px">
        <button @click="saveVision">{{ t('common.save') }}</button>
        <span v-if="saved === 'vision'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </div>
    <div v-if="delegation !== null" class="card">
      <div class="row">
        <h2 style="margin: 0">{{ t('mcp.delegation') }}</h2>
        <span v-if="delegation !== defaults.mode_prompts.delegation" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button class="link" @click="delegation = defaults.mode_prompts.delegation">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin-bottom: 8px">{{ t('mcp.delegationHint') }}</p>
      <textarea v-model="delegation" rows="16" spellcheck="false"></textarea>
      <div class="row" style="margin-top: 10px">
        <button @click="save('delegation', { mode_prompts: { delegation } })">{{ t('common.save') }}</button>
        <span v-if="saved === 'delegation'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </div>
    <div v-if="meta" class="card">
      <h2>{{ t('settings.builtin') }}</h2>
      <dl class="kv">
        <template v-for="tool in meta.builtin_tools" :key="tool.name">
          <dt class="mono">{{ tool.name }}</dt>
          <dd class="small">{{ tool.description }}</dd>
        </template>
      </dl>
    </div>
  </template>
</template>
