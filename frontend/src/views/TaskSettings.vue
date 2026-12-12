<script setup>
import { onMounted, ref } from 'vue'
import { api, getGenerationConfigs } from '../api'
import { t } from '../i18n'
import UiSelect from '../components/UiSelect.vue'

const form = ref(null)
const modePrompt = ref('') // the task mode section
const promptDefault = ref('')
const error = ref('')
const saved = ref(false)
const genAvailable = ref({ image: false, video: false }) // 只有可用卡片才给任务开关（spec 0117）

async function load() {
  try {
    const s = await api.get('/settings')
    form.value = {
      model_sort_task: s.model_sort_task || 'speed', task_bash_background: s.task_bash_background !== false, task_modify_exec: s.task_modify_exec !== false,
      // ADR 0035: off unless switched on
      task_system_mcp: s.task_system_mcp === true, task_system_skills: s.task_system_skills === true, task_system_instructions: s.task_system_instructions === true,
      task_vision: s.task_vision === true, // the image switch of an AgentTask (ADR 0053)
      task_generate_image: s.task_generate_image !== false,
      task_generate_video: s.task_generate_video !== false,
      task_memory: s.task_memory !== false, // the memory switch of an AgentTask, on unless switched off (ADR 0054)
      max_concurrency: s.max_concurrency, task_timeout_s: s.task_timeout_s, max_steps_task: s.max_steps_task,
    }
    modePrompt.value = s.mode_prompts.task
    promptDefault.value = s.defaults.mode_prompts.task
    try {
      const cards = await getGenerationConfigs()
      genAvailable.value = {
        image: !!cards.find((x) => x.kind === 'image' && x.available),
        video: !!cards.find((x) => x.kind === 'video' && x.available),
      }
    } catch {}
  } catch (e) {
    error.value = e.message
  }
}
onMounted(load)

async function save() {
  try {
    const body = { ...form.value, mode_prompts: { task: modePrompt.value } }
    // An unavailable service must not keep a stale switch in the saved settings.
    if (!genAvailable.value.image) body.task_generate_image = false
    if (!genAvailable.value.video) body.task_generate_video = false
    for (const key of ['max_concurrency', 'task_timeout_s', 'max_steps_task']) body[key] = Number(body[key])
    await api.put('/settings', body)
    error.value = ''
    saved.value = true
    setTimeout(() => (saved.value = false), 2000)
    load()
  } catch (e) {
    error.value = e.message
  }
}
</script>

<template>
  <p v-if="error" class="error-text">{{ error }}</p>
  <form v-if="form" class="card" @submit.prevent="save">
    <h2>{{ t('settings.taskSettings') }}</h2>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.autoSort') }}</span>
      <UiSelect
        v-model="form.model_sort_task"
        :options="[
          { value: 'random', label: t('settings.autoSortRandom') },
          { value: 'low', label: t('settings.autoSortLowFirst') },
          { value: 'high', label: t('settings.autoSortHighFirst') },
          { value: 'usage', label: t('settings.autoSortUsage') },
          { value: 'delivery', label: t('settings.autoSortDelivery') },
          { value: 'speed', label: t('settings.autoSortSpeed') },
        ]"
      />
      <p class="hint">{{ t('settings.autoSortTaskHint') }}</p>
    </label>
    <div class="grid2">
      <label class="field"><span>{{ t('settings.maxConcurrency') }}</span><input v-model="form.max_concurrency" type="number" min="1" required /></label>
      <label class="field">
        <span>{{ t('settings.taskTimeout') }}</span>
        <input v-model="form.task_timeout_s" type="number" min="1" required />
        <p class="hint">{{ t('settings.taskTimeoutHint') }}</p>
      </label>
      <label class="field"><span>{{ t('settings.stepsTask') }}</span><input v-model="form.max_steps_task" type="number" min="0" required /></label>
    </div>
    <p class="hint" style="margin-top: -6px">{{ t('settings.stepsHint') }}</p>
    <!-- In the new-chat dialog's order (ADR 0058); the note on what a sub-agent
         never loads stands before the three system switches it explains. -->
    <label class="row" style="margin-top: 8px"><input v-model="form.task_modify_exec" type="checkbox" /> {{ t('settings.taskModifyExec') }}</label>
    <p class="hint">{{ t('settings.taskModifyExecHint') }}</p>
    <label class="row" style="margin-top: 8px"><input v-model="form.task_bash_background" type="checkbox" /> {{ t('settings.taskBashBg') }}</label>
    <p class="hint">{{ t('settings.taskBashBgHint') }}</p>
    <label class="row" style="margin-top: 8px"><input v-model="form.task_memory" type="checkbox" /> {{ t('settings.taskMemory') }}</label>
    <p class="hint">{{ t('settings.taskMemoryHint') }}</p>
    <label class="row" style="margin-top: 8px"><input v-model="form.task_vision" type="checkbox" /> {{ t('settings.taskVision') }}</label>
    <p class="hint">{{ t('settings.taskVisionHint') }}</p>
    <template v-if="genAvailable.image">
      <label class="row" style="margin-top: 8px"><input v-model="form.task_generate_image" type="checkbox" /> {{ t('settings.taskGenerateImage') }}</label>
      <p class="hint">{{ t('settings.taskGenerateImageHint') }}</p>
    </template>
    <template v-if="genAvailable.video">
      <label class="row" style="margin-top: 8px"><input v-model="form.task_generate_video" type="checkbox" /> {{ t('settings.taskGenerateVideo') }}</label>
      <p class="hint">{{ t('settings.taskGenerateVideoHint') }}</p>
    </template>
    <div class="callout" role="note">
      <strong>{{ t('settings.taskNoProjectTitle') }}</strong>
      <p>{{ t('settings.taskNoProject') }}</p>
    </div>
    <label class="row" style="margin-top: 8px"><input v-model="form.task_system_instructions" type="checkbox" /> {{ t('settings.taskSystemInstructions') }}</label>
    <p class="hint">{{ t('settings.taskSystemInstructionsHint') }}</p>
    <label class="row" style="margin-top: 8px"><input v-model="form.task_system_mcp" type="checkbox" /> {{ t('settings.taskSystemMcp') }}</label>
    <p class="hint">{{ t('settings.taskSystemMcpHint') }}</p>
    <label class="row" style="margin-top: 8px"><input v-model="form.task_system_skills" type="checkbox" /> {{ t('settings.taskSystemSkills') }}</label>
    <p class="hint">{{ t('settings.taskSystemSkillsHint') }}</p>
    <div style="margin-top: 14px">
      <div class="row" style="margin-bottom: 2px">
        <strong>{{ t('prompts.modeTask') }}</strong>
        <span v-if="modePrompt !== promptDefault" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button type="button" class="link" @click="modePrompt = promptDefault">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin: 0 0 6px">{{ t('prompts.modeTaskHint') }}</p>
      <textarea v-model="modePrompt" rows="12" spellcheck="false"></textarea>
    </div>
    <div class="row" style="margin-top: 10px">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
    </div>
  </form>
</template>
