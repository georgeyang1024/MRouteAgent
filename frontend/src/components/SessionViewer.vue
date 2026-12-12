<script setup>
// One session's conversation, read-only and live (ADR 0057): the integration
// page shows an integration session with it.
// 每一轮默认收起，只显示消息、最终结果和一行信息；进展详情点开才取，正在运行的那一轮自动显示（ADR 0069）。
// 轮次按页从服务端取：打开时取最近 50 轮，滚到顶部附近再取更早的。分页、补拉、展开与事件合并都在
// turnBriefs.js；这里只管渲染、滚动位置和流式文字。
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { followTrace } from '../traceStream'
import { buildRows, findCall } from '../turnRows'
import { createBriefViewer, keepScroll } from '../turnBriefs'
import DiffModal from './DiffModal.vue'
import TurnBrief from './TurnBrief.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps({ sessionId: { type: String, required: true }, variant: { type: String, default: 'bubbles' } })
const emit = defineEmits(['loaded', 'context'])

// 滚到离顶部不到这么多像素时，自动加载更早的轮次
const NEAR_TOP_PX = 200

const version = ref(0) // turnBriefs 的状态每变一次加一，模板据此重画
let holdStick = false // 手动展开、收起时不贴底，免得把刚展开的内容推出视野
const viewer = createBriefViewer({
  sessionId: props.sessionId,
  get: (path) => api.get(path),
  buildRows,
  onChange: () => {
    version.value++
    if (!holdStick) stick()
  },
})
const view = computed(() => (version.value, { ...viewer.state }))

// 模型上下文的用量，收起的轮次概要里最后一个带 context_window 的那轮（同对话页 Chat.vue 的取法）。
// 值守页的输入框拿它显示余量条（ADR 0074）；viewer.state 不是响应式的，靠 version 追着重算。
const context = computed(() => {
  version.value
  const hit = [...viewer.state.items].reverse().find((b) => b.context_window)
  return hit ? { tokens: hit.context_tokens, window: hit.context_window, pct: Math.min(100, (hit.context_tokens / hit.context_window) * 100) } : null
})
watch(version, () => emit('context', context.value))

// edit/write 的 diff 预览弹窗：按工具调用 id 在展开着的轮次里找，结果后到时行号就地补上（DiffModal.vue）
const diffId = ref('')
const diffCall = computed(() => {
  version.value
  if (!diffId.value) return null
  for (const b of viewer.state.items) {
    const c = viewer.isOpen(b) ? findCall(viewer.turnView(b).rows, diffId.value) : null
    if (c) return c
  }
  return null
})

const live = reactive({}) // task id -> { content, reasoning } being streamed
const streamDown = ref(false)
const scroller = ref(null)
let trace = null

// Streamed text reaches the screen at most every 100 ms, as in the chat (ADR 0048).
const pending = new Map()
let flushTimer = null
function flush() {
  flushTimer = null
  for (const [id, add] of pending) {
    const cur = live[id] || (live[id] = { content: '', reasoning: '' })
    cur.content += add.content
    cur.reasoning += add.reasoning
  }
  pending.clear()
  stick()
}

function onEvent(ev) {
  if (ev.type === 'activity') return
  if (ev.type === 'delta') {
    if (ev.data.kind === 'reset') {
      pending.delete(ev.task_id)
      delete live[ev.task_id]
    } else {
      const add = pending.get(ev.task_id) || { content: '', reasoning: '' }
      add[ev.data.kind] += ev.data.text
      pending.set(ev.task_id, add)
      flushTimer ||= setTimeout(flush, 100)
    }
    return
  }
  if (ev.type === 'llm_call') {
    pending.delete(ev.task_id)
    delete live[ev.task_id] // the call's full text arrives with it
  }
  viewer.handleEvent(ev)
}

// Kept at the bottom while the reader is there; scrolled up, it stays put.
let atBottom = true
function onScroll() {
  const el = scroller.value
  if (!el) return
  atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40
  if (el.scrollTop < NEAR_TOP_PX) loadOlder()
}
function stick() {
  if (!atBottom) return
  nextTick(() => {
    const el = scroller.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

/**
 * 加载更早的一页，插入后保持看到的位置：以原来最上面那一轮为参照，它往下挪了多少，
 * scrollTop 就加多少。内容还没铺满一屏时接着加载，直到铺满或没有更早的。
 */
async function loadOlder() {
  const el = scroller.value
  if (!el || viewer.state.loadingOlder || !viewer.state.remaining || !viewer.state.items.length) return
  const firstId = viewer.state.items[0].id
  const mark = () => el.querySelector(`[data-brief="${firstId}"]`)?.offsetTop ?? 0
  const before = { top: el.scrollTop, height: mark() }
  await viewer.loadOlder()
  await nextTick()
  el.scrollTop = keepScroll(before, mark())
  if (viewer.state.remaining && !viewer.state.olderError && el.scrollHeight <= el.clientHeight + NEAR_TOP_PX) loadOlder()
}

async function toggle(id) {
  holdStick = true
  try {
    await viewer.toggle(id)
  } finally {
    await nextTick()
    holdStick = false
  }
}

onMounted(async () => {
  await viewer.open()
  if (viewer.state.error) return
  emit('loaded', viewer.state.session)
  atBottom = true
  await nextTick()
  stick()
  await nextTick()
  const el = scroller.value
  if (el && viewer.state.remaining && el.scrollHeight <= el.clientHeight + NEAR_TOP_PX) loadOlder()
  // 从取轮次之前的最新事件编号往后订阅：不回放历史（ADR 0069）
  trace = followTrace({
    path: `/sessions/${props.sessionId}/stream`,
    after: viewer.state.lastEventId,
    limit: 500,
    onEvent,
    onDown: (down) => (streamDown.value = down),
  })
})
onUnmounted(() => {
  trace?.stop()
  clearTimeout(flushTimer)
})

defineExpose({ streamDown })
</script>

<template>
  <div ref="scroller" class="messages viewer" @scroll="onScroll">
    <p v-if="view.error" class="error-text">{{ view.error }}</p>
    <p v-if="streamDown" class="conn-down"><UiIcon name="alert" :size="14" /> {{ t('common.reconnecting') }}</p>
    <div v-if="!view.loaded" class="history-loading muted"><UiIcon name="loader" :size="14" /> {{ t('common.loading') }}</div>
    <template v-else-if="!view.error">
      <button v-if="view.remaining > 0" type="button" class="older-line" :disabled="view.loadingOlder" @click="loadOlder">
        <template v-if="view.loadingOlder">{{ t('viewer.olderLoading') }}</template>
        <template v-else-if="view.olderError">{{ t('viewer.olderFailed', { error: view.olderError }) }}</template>
        <template v-else>{{ t('viewer.olderMore', { n: view.remaining }) }}</template>
      </button>
      <p v-if="!view.items.length" class="muted" style="text-align: center; margin-top: 40px">{{ t('common.none') }}</p>
      <TurnBrief
        v-for="b in view.items" :key="b.id"
        :brief="b" :variant="variant" :open="viewer.isOpen(b)" :can-toggle="viewer.canToggle(b)"
        :detail-status="viewer.detail(b.id)?.status || ''" :detail-error="viewer.detail(b.id)?.error || ''"
        :turn="viewer.isOpen(b) ? viewer.turnView(b) : null" :live="live"
        @toggle="toggle(b.id)" @retry="viewer.retry(b.id)" @diff="diffId = $event.id"
      />
    </template>
    <DiffModal :call="diffCall" @close="diffId = ''" />
  </div>
</template>
