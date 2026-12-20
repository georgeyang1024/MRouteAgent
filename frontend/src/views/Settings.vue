<script setup>
import { computed, defineAsyncComponent } from 'vue'
import { t } from '../i18n'
import ChatSettings from './ChatSettings.vue'
import IntegrationSettings from './IntegrationSettings.vue'
import AssistantSettings from './AssistantSettings.vue'
import GenerationSettings from './GenerationSettings.vue'
import TaskSettings from './TaskSettings.vue'
import Prompts from './Prompts.vue'
import Downstream from './Downstream.vue'
import SystemSkills from './SystemSkills.vue'
import AgentSettings from './AgentSettings.vue'
import ComputersSettings from './ComputersSettings.vue'
import AgentsMdSettings from './AgentsMdSettings.vue'
import SystemSettings from './SystemSettings.vue'
// xterm is big: the terminal page loads only when it is opened (ADR 0062)
const Terminal = defineAsyncComponent(() => import('./Terminal.vue'))
import { permissions } from '../api'

// The settings page holds one section per concern; the sub-tab is the second
// hash part (#/settings/chat, …), the first one by default. Models live at #/models.
const props = defineProps({ sub: { type: String, default: '' } })
// Multi-agent settings first, then prompt, chat, sub-agent and integration
// settings (ADR 0058); the first one is what the page opens on. The terminal
// is there only for a token ticked for it (ADR 0062): without it there is no
// tab, and its address opens the first one.
const sections = computed(() => [
  ['agents', AgentSettings],
  ['computers', ComputersSettings],
  ['prompts', Prompts],
  ['chat', ChatSettings],
  ['task', TaskSettings],
  ['integration', IntegrationSettings],
  ['assistant', AssistantSettings],
  ['generation', GenerationSettings],
  ['agentsmd', AgentsMdSettings],
  ['mcp', Downstream],
  ['skills', SystemSkills],
  ...(permissions.value.terminal ? [['terminal', Terminal]] : []),
  ['system', SystemSettings],
])
const current = computed(() => sections.value.some(([key]) => key === props.sub) ? props.sub : sections.value[0][0])
</script>

<template>
  <nav class="subnav">
    <a v-for="[key, view] in sections" :key="key" :href="'#/settings/' + key"
       :class="{ active: current === key }">{{ t('settingsNav.' + key) }}</a>
  </nav>
  <component :is="sections.find(([key]) => key === current)[1]" :key="current" />
</template>
