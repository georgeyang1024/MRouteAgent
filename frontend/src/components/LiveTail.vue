<script setup>
// The end of a turn in progress: the live thinking line, the reply being
// streamed, or the turn's status while neither is there. It reads the streamed
// text itself, so a token re-renders only this, not the turn (ADR 0048).
import { computed } from 'vue'
import { t } from '../i18n'
import { onReplyMenu } from '../copyMenu'
import MarkdownView from './MarkdownView.vue'
import RunClock from './RunClock.vue'
import StatusBadge from './StatusBadge.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps({
  live: Object, // task id -> { content, reasoning }: the chat's reactive store of streamed text
  task: Object,
  running: Boolean,
  mentions: { type: Object, default: null }, // 群里 @ 点名的渲染表（mentionLookup）
})
const cur = computed(() => props.live[props.task.id])

// Reasoning reaches the panel as `delta` events of the call in progress and is
// never stored (tasks.py: the complete message lands in the round's llm_call),
// so the streaming moment is the only time it can be read live; once the round
// is over, its fold shows it in full. On screen it takes ONE line, terminal
// style: the newest line of the stream replaces whatever the line said before,
// and a line too long for the space keeps its TAIL, since that is where the
// newest words are. The full text stays available on hover.
const THINKING_CHARS = 160
const thinking = computed(() => {
  const raw = cur.value?.reasoning || ''
  const line = raw.split('\n').map((s) => s.trim()).filter(Boolean).pop() || ''
  return line.length > THINKING_CHARS ? '…' + line.slice(-THINKING_CHARS) : line
})
</script>

<template>
  <div v-if="running && thinking" class="thinking" :title="cur.reasoning">
    <span class="thinking-tag"><UiIcon name="brain" :size="13" /> {{ t('detail.thinkingNow') }}</span>
    <span class="thinking-line">{{ thinking }}</span>
  </div>
  <div v-if="cur?.content?.trim()" class="bubble assistant" @contextmenu="onReplyMenu($event, () => cur?.content || '')"><MarkdownView :text="cur.content" :mentions="mentions" /><span class="cursor">▍</span></div>
  <div v-else-if="running" class="note">
    <StatusBadge :status="task.status" />
    <span v-if="task.queue_position"> {{ t('detail.queuePosition', { n: task.queue_position }) }}</span>
    <span v-if="task.started_at"> <RunClock :task="task" /></span>
  </div>
</template>
