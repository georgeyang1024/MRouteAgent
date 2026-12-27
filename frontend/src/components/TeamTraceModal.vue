<script setup>
// 文件说明：群聊里点「处理过程」弹出的单轮详情（票 07）。复述群里那一轮的结果气泡，
// 再用单聊同款 ChatTurn 画完整的模型调用 / 工具调用（工具逐条可折叠）；取数由 Chat.vue
// 按 task_id 复用单聊的 /tasks/{id} 与 /tasks/{id}/events，弹窗只负责画。
// 挂到 body 上，跟 DiffModal 一样不会被对话区裁掉；diff 预览事件转给父组件。
import { computed } from 'vue'
import { t } from '../i18n'
import { teamTraceResult } from '../team'
import ChatTurn from './ChatTurn.vue'
import MarkdownView from './MarkdownView.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps({
  row: { type: Object, default: null }, // 群时间线那一行（同一轮的 speaker / task_id / 结果）
  turn: { type: Object, default: null }, // teamTraceView 给出的 { task, rows, running }
  status: { type: String, default: '' }, // loading | ready | error
  error: { type: String, default: '' },
  live: { type: Object, default: null },
  mentions: { type: Object, default: null }, // 群里 @ 点名的渲染表（mentionLookup）
})
const emit = defineEmits(['close', 'diff', 'retry'])

// 群里看到的那一句，先画出来；任务和气泡说的不是同一轮时也不会张冠李戴。
const result = computed(() => props.turn ? teamTraceResult(props.turn.task, props.row?.text) : (props.row?.text || ''))
</script>

<template>
  <Teleport to="body">
    <div v-if="row" class="modal-mask">
      <div class="modal team-trace-modal" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h3 style="margin: 0">{{ t('chat.teamProcess') }} · <bdi>{{ row.name || row.speaker || t('chat.teamGeneral') }}</bdi></h3>
          <span v-if="row.task_id" class="stat mono">#{{ row.task_id }}</span>
          <span class="spacer"></span>
          <button class="ghost" @click="emit('close')">{{ t('common.close') }}</button>
        </div>
        <div v-if="result" class="bubble assistant team-trace-result"><MarkdownView :text="result" :mentions="mentions" /></div>
        <div v-if="status === 'error'" class="error-text">
          {{ t('chat.teamTraceFailed', { error }) }}
          <button type="button" class="link" @click="emit('retry')">{{ t('viewer.retry') }}</button>
        </div>
        <div v-else-if="status === 'loading' || !turn" class="muted team-trace-loading">
          <UiIcon name="loader" :size="14" /> {{ t('chat.teamTraceLoading') }}
        </div>
        <ChatTurn v-else :turn="turn" :live="live || {}" :mentions="mentions" @diff="emit('diff', $event)" />
      </div>
    </div>
  </Teleport>
</template>
