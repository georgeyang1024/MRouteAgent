<script setup>
// The system's own AGENTS.md (ADR 0030): a textarea that saves through
// PUT /system-instructions. Its own settings sub-tab, before MCP settings.
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'

const error = ref('')
const saved = ref(false)
const instructions = ref(null)
const instructionsPath = ref('')
const instructionsSaved = ref(false)

async function loadInstructions() {
  try {
    const r = await api.get('/system-instructions')
    instructions.value = r.content
    instructionsPath.value = r.path
  } catch (e) { error.value = e.message }
}

async function saveInstructions() {
  try {
    await api.put('/system-instructions', { content: instructions.value || '' })
    instructionsSaved.value = true
    setTimeout(() => (instructionsSaved.value = false), 2000)
  } catch (e) { error.value = e.message }
}

onMounted(loadInstructions)
</script>

<template>
  <div class="card">
    <h2>{{ t('settings.systemInstructions') }}</h2>
    <p class="hint">{{ t('settings.systemInstructionsHint') }}</p>
    <p v-if="instructionsPath" class="hint mono ellipsis" :title="instructionsPath">{{ instructionsPath }}</p>
    <div class="row" style="margin-bottom: 2px">
      <span v-if="instructionsSaved" class="badge queued">{{ t('settings.saved') }}</span>
      <span class="spacer"></span>
      <button type="button" class="ghost" @click="saveInstructions">{{ t('settings.saveInstructions') }}</button>
    </div>
    <textarea v-model="instructions" rows="14" spellcheck="false" style="font-family: monospace"></textarea>
    <p v-if="error" class="error">{{ error }}</p>
  </div>
</template>
