<script setup>
import { onMounted, ref } from 'vue'
import { api, getGenerationConfigs } from '../api'
import { t } from '../i18n'
import UiSelect from '../components/UiSelect.vue'

const form = ref(null)
const modePrompt = ref('') // the chat mode section
const promptDefault = ref('')
const error = ref('')
const saved = ref(false)
const generation = ref({ image: false, video: false })

// A stored threshold as a slider position: 20–95 (%).
const pct = (value) => Math.min(95, Math.max(20, Math.round(Number(value ?? 0.85) * 100) || 85))

async function load() {
  try {
    const s = await api.get('/settings')
    form.value = {
      model_sort_chat: s.model_sort_chat || 'high',
      default_chat_choice: s.default_chat_choice || 'high',
      default_session_mcp: s.default_session_mcp !== false,
      default_session_system_mcp: s.default_session_system_mcp !== false,
      default_session_skills: s.default_session_skills !== false,
      default_session_system: s.default_session_system !== false,
      default_session_schedules: s.default_session_schedules !== false,
      default_session_tasks: s.default_session_tasks !== false,
      default_session_bash_bg: s.default_session_bash_bg !== false,
      default_session_modify_exec: s.default_session_modify_exec !== false,
      default_session_vision: s.default_session_vision === true, // the image switch, off unless switched on (ADR 0053)
      default_session_image_gen: s.default_session_image_gen === true,
      default_session_video_gen: s.default_session_video_gen === true,
      default_session_memory: s.default_session_memory !== false, // the memory switch, on unless switched off (ADR 0054)
      default_session_project_instructions: s.default_session_project_instructions !== false,
      default_session_system_instructions: s.default_session_system_instructions !== false,
      max_steps_chat: s.max_steps_chat,
      chat_timeout_s: s.chat_timeout_s, // 0 = no limit
      // The chat default of the compaction threshold, as the slider's percent (ADR 0059).
      compaction_pct: pct(s.compaction_threshold_chat),
    }
    modePrompt.value = s.mode_prompts.chat
    promptDefault.value = s.defaults.mode_prompts.chat
    try {
      const cards = await getGenerationConfigs()
      generation.value = { image: !!cards.find((x) => x.kind === 'image' && x.configured), video: !!cards.find((x) => x.kind === 'video' && x.configured) }
    } catch {}
  } catch (e) {
    error.value = e.message
  }
}
onMounted(load)

async function save() {
  try {
    // model_sort_chat is not sent: default_chat_choice drives it server-side.
    const { model_sort_chat, compaction_pct, ...rest } = form.value
    rest.max_steps_chat = Number(rest.max_steps_chat)
    rest.chat_timeout_s = Number(rest.chat_timeout_s)
    rest.compaction_threshold_chat = Number(compaction_pct) / 100
    await api.put('/settings', { ...rest, mode_prompts: { chat: modePrompt.value } })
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
    <h2>{{ t('settings.chatSettings') }}</h2>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.defaultChatChoice') }}</span>
      <UiSelect
        v-model="form.default_chat_choice"
        :options="[
          { value: 'last', label: t('chat.lastUsed') },
          { value: 'random', label: t('chat.randomModel') },
          { value: 'low', label: t('settings.autoSortLowFirst') },
          { value: 'high', label: t('settings.autoSortHighFirst') },
          { value: 'usage', label: t('settings.autoSortUsage') },
          { value: 'delivery', label: t('settings.autoSortDelivery') },
          { value: 'speed', label: t('settings.autoSortSpeed') },
        ]"
      />
      <p class="hint">{{ t('settings.defaultChatChoiceHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.stepsChat') }}</span>
      <input v-model="form.max_steps_chat" type="number" min="0" required />
      <p class="hint">{{ t('settings.stepsChatHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.chatTimeout') }}</span>
      <input v-model="form.chat_timeout_s" type="number" min="0" required />
      <p class="hint">{{ t('settings.chatTimeoutHint') }}</p>
    </label>
    <label class="field" style="max-width: 480px">
      <span>{{ t('settings.compaction') }}</span>
      <div class="row">
        <input v-model.number="form.compaction_pct" type="range" min="20" max="95" step="1" style="flex: 1" />
        <output>{{ form.compaction_pct }}%</output>
      </div>
      <p class="hint">{{ t('settings.compactionHint') }}</p>
    </label>
    <p style="margin: 8px 0 4px"><strong>{{ t('settings.defaultSession') }}</strong></p>
    <!-- In the new-chat dialog's order (ADR 0058). -->
    <label class="row"><input v-model="form.default_session_modify_exec" type="checkbox" /> {{ t('settings.sessionModifyExec') }}</label>
    <p class="hint">{{ t('settings.sessionModifyExecHint') }}</p>
    <label class="row"><input v-model="form.default_session_bash_bg" type="checkbox" /> {{ t('settings.sessionBashBg') }}</label>
    <p class="hint">{{ t('settings.sessionBashBgHint') }}</p>
    <label class="row"><input v-model="form.default_session_memory" type="checkbox" /> {{ t('settings.sessionMemory') }}</label>
    <p class="hint">{{ t('settings.sessionMemoryHint') }}</p>
    <label class="row"><input v-model="form.default_session_vision" type="checkbox" /> {{ t('settings.sessionVision') }}</label>
    <p class="hint">{{ t('settings.sessionVisionHint') }}</p>
    <template v-if="generation.image">
      <label class="row"><input v-model="form.default_session_image_gen" type="checkbox" /> {{ t('settings.sessionImageGen') }}</label>
      <p class="hint">{{ t('settings.sessionImageGenHint') }}</p>
    </template>
    <template v-if="generation.video">
      <label class="row"><input v-model="form.default_session_video_gen" type="checkbox" /> {{ t('settings.sessionVideoGen') }}</label>
      <p class="hint">{{ t('settings.sessionVideoGenHint') }}</p>
    </template>
    <label class="row"><input v-model="form.default_session_schedules" type="checkbox" /> {{ t('settings.sessionSchedules') }}</label>
    <p class="hint">{{ t('settings.sessionSchedulesHint') }}</p>
    <label class="row"><input v-model="form.default_session_tasks" type="checkbox" /> {{ t('settings.sessionTasks') }}</label>
    <p class="hint">{{ t('settings.sessionTasksHint') }}</p>
    <label class="row"><input v-model="form.default_session_system_instructions" type="checkbox" /> {{ t('settings.sessionSystemInstructions') }}</label>
    <p class="hint">{{ t('settings.sessionSystemInstructionsHint') }}</p>
    <label class="row"><input v-model="form.default_session_project_instructions" type="checkbox" /> {{ t('settings.sessionProjectInstructions') }}</label>
    <p class="hint">{{ t('settings.sessionProjectInstructionsHint') }}</p>
    <label class="row"><input v-model="form.default_session_system_mcp" type="checkbox" /> {{ t('settings.sessionSystemMcp') }}</label>
    <p class="hint">{{ t('settings.sessionSystemMcpHint') }}</p>
    <label class="row"><input v-model="form.default_session_mcp" type="checkbox" /> {{ t('settings.sessionMcp') }}</label>
    <p class="hint">{{ t('settings.sessionMcpHint') }}</p>
    <label class="row"><input v-model="form.default_session_system" type="checkbox" /> {{ t('settings.sessionSystem') }}</label>
    <p class="hint">{{ t('settings.sessionSystemHint') }}</p>
    <label class="row"><input v-model="form.default_session_skills" type="checkbox" /> {{ t('settings.sessionSkills') }}</label>
    <p class="hint">{{ t('settings.sessionSkillsHint') }}</p>
    <div style="margin-top: 14px">
      <div class="row" style="margin-bottom: 2px">
        <strong>{{ t('prompts.modeChat') }}</strong>
        <span v-if="modePrompt !== promptDefault" class="badge queued">{{ t('prompts.modified') }}</span>
        <span class="spacer"></span>
        <button type="button" class="link" @click="modePrompt = promptDefault">{{ t('common.restore') }}</button>
      </div>
      <p class="hint" style="margin: 0 0 6px">{{ t('prompts.modeChatHint') }}</p>
      <textarea v-model="modePrompt" rows="12" spellcheck="false"></textarea>
    </div>
    <div class="row" style="margin-top: 10px">
      <button type="submit">{{ t('common.save') }}</button>
      <span v-if="saved" class="ok-text">{{ t('common.saved') }}</span>
    </div>
  </form>
</template>
