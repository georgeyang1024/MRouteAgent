<script setup>
// A2A 提示词预览弹窗（票 10，UI 规范 §3.4）：A2A 设置行（?agent=…）与
// A2A 对话页（?session=…、?agent=main）共用；数据来自 GET /api/a2a/prompt-preview，
// 响应 { system_prompt, tools, tool_groups, variables, tokens }。预览不出现共享 id。
import { computed, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { copyText } from '../clipboard'
import { promptSectionsText } from '../util'
import PromptSections from './PromptSections.vue'

// hintKind: 'custom'（新开 A2A 对话）| 'session'（对话下一轮）| 'main'（通用 Agent 任务）
const props = defineProps({
  query: { type: String, required: true }, // 如 `agent=main` 或 `session=<id>`，不含 `?`
  title: { type: String, required: true }, // 显示名（弹窗标题里拼 icon）
  icon: { type: String, default: '🤖' },
  hintKind: { type: String, required: true },
})

const loading = ref(true)
const error = ref('')
const data = ref(null)

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await api.get('/a2a/prompt-preview?' + props.query)
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}
load()

function toolGroupsText(g, short) {
  // 与 TaskList.vue 的预览同一写法：标题后短说明 + 正文长说明。
  if (!g) return ''
  const state = (on) => t(on ? 'tasks.previewOn' : 'tasks.previewOff')
  const args = { builtin: g.builtin, mcp: g.system_mcp, mcpState: state(g.system_mcp_on), skills: g.system_skills, skillsState: state(g.system_skills_on) }
  return short ? ' · ' + t('tasks.previewToolGroups', args) : t('tasks.previewToolGroupsNote', args)
}

const sections = computed(() => {
  const p = data.value
  if (!p || !p.system_prompt) return []
  return [
    { key: 'system', title: t('tasks.previewSystem'), blocks: [{ text: p.system_prompt }] },
    { key: 'tools', title: t('tasks.previewTools') + toolGroupsText(p.tool_groups, true), blocks: [{ note: toolGroupsText(p.tool_groups, false), text: p.tools }] },
  ]
})

const hintKey = computed(() => 'a2a.previewHint' + props.hintKind[0].toUpperCase() + props.hintKind.slice(1))

const copied = ref(false)
async function copyAll() {
  if (await copyText(promptSectionsText(sections.value))) {
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  }
}
</script>

<template>
  <div class="modal-mask fit">
    <div class="modal info-modal preview-modal">
      <div class="row" style="margin-bottom: 8px; flex-wrap: nowrap">
        <h2 style="margin: 0; min-width: 0">{{ t('a2a.previewTitle') }} · {{ icon }} {{ title }}</h2>
        <span v-if="data && data.tokens" class="muted small nowrap">{{ t('tasks.previewTokens', { n: data.tokens.toLocaleString() }) }}</span>
        <span class="spacer"></span>
        <button v-if="sections.length" class="ghost" @click="copyAll">{{ copied ? t('common.copied') : t('common.copy') }}</button>
        <button class="ghost" @click="$emit('close')">{{ t('common.close') }}</button>
      </div>
      <p v-if="loading" class="muted">{{ t('common.loading') }}</p>
      <p v-else-if="error" class="error-text">{{ error }}</p>
      <template v-else>
        <p class="hint" style="margin: 0 0 10px">{{ t(hintKey) }}</p>
        <PromptSections :sections="sections" :variables="data?.variables || []" />
      </template>
    </div>
  </div>
</template>
