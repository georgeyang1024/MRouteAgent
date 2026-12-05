<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'

// Everything about this service's own MCP side in one place: the switch and
// the address, the four task tools and their descriptions, and the prompt
// section that steers the model of a chat towards running work in parallel.
const service = ref(null)
const tools = ref([])
const descriptions = ref({})
const delegation = ref('')
const parallelTools = ref('')
const defaults = ref(null)
const error = ref('')
const saved = ref('')
const mcpUrl = window.location.origin + '/mcp'

onMounted(async () => {
  try {
    const [s, m] = await Promise.all([api.get('/settings'), api.get('/meta')])
    service.value = { mcp_enabled: s.mcp_enabled }
    tools.value = m.task_tools
    descriptions.value = s.tool_descriptions
    delegation.value = s.mode_prompts.delegation
    parallelTools.value = s.mode_prompts.parallel_tools
    defaults.value = s.defaults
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
  } catch (e) {
    error.value = e.message
  }
}
const saveService = () =>
  save('service', { mcp_enabled: service.value.mcp_enabled })
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <template v-if="defaults">
    <form class="card" @submit.prevent="saveService">
      <div class="row">
        <h2 style="margin: 0">{{ t('mcp.service') }}</h2>
        <span class="badge" :class="service.mcp_enabled ? 'available' : 'disabled'">{{ service.mcp_enabled ? t('mcp.on') : t('mcp.off') }}</span>
        <span class="mono small muted">{{ mcpUrl }}</span>
      </div>
      <label class="row" style="margin-top: 10px"><input v-model="service.mcp_enabled" type="checkbox" /> {{ t('mcp.enabled') }}</label>
      <p class="hint">{{ t('mcp.enabledHint') }}</p>
      <div class="row" style="margin-top: 12px">
        <button type="submit">{{ t('common.save') }}</button>
        <span v-if="saved === 'service'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </form>

    <div class="card">
      <h2 style="margin: 0">{{ t('mcp.tools') }}</h2>
      <p class="hint" style="margin-bottom: 12px">{{ t('mcp.toolsHint') }}</p>
      <div v-for="tool in tools" :key="tool.name" style="margin-bottom: 14px">
        <div class="row" style="margin-bottom: 4px">
          <strong class="mono">{{ tool.name }}</strong>
          <span class="small muted">{{ t('mcp.inChat') }} <span class="mono">{{ tool.model_name }}</span></span>
          <span v-if="descriptions[tool.name] !== defaults.tool_descriptions[tool.name]" class="badge queued">{{ t('prompts.modified') }}</span>
          <span class="spacer"></span>
          <button class="link" @click="descriptions[tool.name] = defaults.tool_descriptions[tool.name]">{{ t('common.restore') }}</button>
        </div>
        <textarea v-model="descriptions[tool.name]" :rows="tool.name === 'submit_tasks' ? 11 : 4" spellcheck="false"></textarea>
      </div>
      <div class="row">
        <button @click="save('tools', { tool_descriptions: descriptions })">{{ t('common.save') }}</button>
        <span v-if="saved === 'tools'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </div>

    <div class="card">
      <div class="row">
        <h2 style="margin: 0">{{ t('mcp.parallelTools') }}</h2>
        <span v-if="parallelTools !== defaults.mode_prompts.parallel_tools" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button class="link" @click="parallelTools = defaults.mode_prompts.parallel_tools">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin-bottom: 8px">{{ t('mcp.parallelToolsHint') }}</p>
      <textarea v-model="parallelTools" rows="16" spellcheck="false"></textarea>
      <div class="row" style="margin-top: 10px">
        <button @click="save('parallelTools', { mode_prompts: { parallel_tools: parallelTools } })">{{ t('common.save') }}</button>
        <span v-if="saved === 'parallelTools'" class="ok-text">{{ t('common.saved') }}</span>
      </div>
    </div>

    <div class="card">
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
  </template>
</template>
