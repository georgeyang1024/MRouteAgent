<script setup>
// 「智能体 / Agents」页（票 09；ADR 0144 §6、ADR 0145 §6/§7，UI 规范 §2）：
// 六页签共用一个 subnav，正文复用现有视图不重写布局——自定义 Agent 与
// 子智能体设置是原系统设置里的两节，子智能体任务含回执详情，MCP 服务是
// 原顶栏「智能体服务」页，A2A 两页签来自票 10。页签条是唯一导航。
import AgentSettings from './AgentSettings.vue'
import TaskSettings from './TaskSettings.vue'
import TaskList from './TaskList.vue'
import TaskDetail from './TaskDetail.vue'
import Mcp from './Mcp.vue'
import A2aSettings from './A2aSettings.vue'
import A2aSessions from './A2aSessions.vue'
import { t } from '../i18n'

const props = defineProps({ tab: { type: String, default: 'custom' }, id: { type: String, default: '' } })
// [页签 key, 正文视图]；tasks 按有无回执在 TaskList / TaskDetail 间切换，单独渲染。
const tabs = [
  ['custom', AgentSettings],
  ['subagents', TaskSettings],
  ['tasks', null],
  ['mcp', Mcp],
  ['a2a', A2aSettings],
  ['a2a-sessions', A2aSessions],
]
const view = (key) => tabs.find(([k]) => k === key)?.[1]
</script>

<template>
  <nav class="subnav">
    <a v-for="[key] in tabs" :key="key" :href="'#/agents/' + key" :class="{ active: tab === key }">{{ t('agentsNav.' + key) }}</a>
  </nav>
  <TaskDetail v-if="tab === 'tasks' && id" :key="id" :id="id" />
  <TaskList v-else-if="tab === 'tasks'" />
  <component :is="view(tab)" v-else :key="tab" />
</template>
