<script setup>
// 文件说明：接入会话查看器里的一轮（ADR 0069）。收起时只显示消息、最终结果和一行信息；
// 展开或正在运行时，用 ChatTurn 显示进展详情。props 不变时 Vue 跳过它，所以长会话重画很便宜。
// 收起的外观有两种（ADR 0074）：气泡（接入页，默认）和列表行（值守页，variant="rows"——
// 一次唤醒一行，点整行展开详情）。
// 时间：2026-11-22
import { computed } from 'vue'
import { t } from '../i18n'
import { fmtDuration, fmtStamp, turnText } from '../util'
import { briefLine } from '../turnBriefs'
import { taskImages } from '../images'
import ChatTurn from './ChatTurn.vue'
import ImageThumb from './ImageThumb.vue'
import MarkdownView from './MarkdownView.vue'
import StatusBadge from './StatusBadge.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps({
  brief: { type: Object, required: true }, // 轮次概要：GET /sessions/{id}/turns 返回的一项
  variant: { type: String, default: 'bubbles' }, // 收起时的外观：bubbles 气泡 | rows 列表行（ADR 0074）
  open: Boolean, // 是否显示进展详情（正在运行，或手动展开）
  canToggle: Boolean, // 是否有展开 / 收起按钮：只有已结束的轮次有
  detailStatus: { type: String, default: '' }, // 进展详情的取数状态：空、loading、ready、error
  detailError: { type: String, default: '' }, // 取数失败的原因
  turn: { type: Object, default: null }, // 展开时交给 ChatTurn 的 { task, rows, running }
  live: { type: Object, default: null }, // 流式文字，原样传给 ChatTurn
})
const emit = defineEmits(['toggle', 'retry', 'diff']) // diff：展开的详情里点了 edit/write 的预览，交给查看器开弹窗

const line = computed(() => briefLine(props.brief))
const images = computed(() => taskImages(props.brief))
// 超限却没有结论的一轮也算没交出东西（ADR 0103）
const failed = computed(() => props.brief.status === 'failed' || (['over_limit', 'timeout'].includes(props.brief.status) && !props.brief.result))
// 信息行的时间只到「月-日 时:分」，鼠标悬停看完整时间。不用 fmtTime：它显示「5分前」，还读每秒变的时钟，会让每一轮每秒重画一次
const shortTime = (ts) => fmtStamp(ts).slice(5, 16)

// 列表行：点行的任意位置都切换展开/收起，行内按钮和输入卡片里的链接不重复算一次（ADR 0076）
function onRowClick(e) {
  if (!props.canToggle || e.target.closest('button, a')) return
  emit('toggle')
}
</script>

<template>
  <div class="turn-brief" :data-brief="brief.id">
    <template v-if="open && turn">
      <ChatTurn :turn="turn" :live="live" @diff="emit('diff', $event)" />
      <div v-if="detailStatus === 'loading' && !turn.rows.length" class="brief-line muted">{{ t('viewer.detailLoading') }}</div>
      <div v-if="detailStatus === 'error'" class="brief-line bad">
        {{ t('viewer.detailFailed', { error: detailError }) }}
        <button type="button" class="link" @click="emit('retry')">{{ t('viewer.retry') }}</button>
      </div>
      <div v-if="canToggle" class="brief-line">
        <button type="button" class="link" @click="emit('toggle')">{{ t('viewer.collapse') }}</button>
      </div>
    </template>
    <!-- 列表行外观（ADR 0074）：一次唤醒一行；输入与回复都用会话的气泡卡片（ADR 0076/0082） -->
    <div v-else-if="variant === 'rows' && line.kind !== 'compact'" class="auto-run" :class="{ bad: failed, clickable: canToggle }" @click="onRowClick">
      <div class="bubble user auto-run-text">
        <div v-if="images.length" class="thumbs">
          <ImageThumb v-for="(im, i) in images" :key="i + im.id" v-bind="im" />
        </div>
        <MarkdownView :text="turnText(brief)" />
      </div>
      <div v-if="brief.result" class="bubble assistant"><MarkdownView :text="brief.result" /></div>
      <div class="brief-line" :class="{ bad: failed }">
        <StatusBadge :status="brief.status" />
        <span v-if="line.queuePosition" class="stat">{{ t('viewer.queuedAt', { n: line.queuePosition }) }}</span>
        <span v-if="failed && line.error" class="brief-error" :title="line.errorFull">{{ line.error }}</span>
        <span v-if="brief.status !== 'queued'" class="stat" :title="fmtStamp(brief.created_at)"><UiIcon name="clock" :size="13" /> {{ shortTime(brief.created_at) }}</span>
        <template v-if="brief.status !== 'queued' && brief.status !== 'cancelled'">
          <span v-if="line.duration != null" class="stat"><UiIcon name="timer" :size="13" /> {{ fmtDuration(line.duration) }}</span>
          <span v-if="line.models" class="stat models-stat" :title="line.models"><UiIcon name="bot" :size="13" /><span class="models-path mono"><span class="models-head">{{ line.modelsHead }}</span><span v-if="line.modelsTail" class="models-tail">{{ line.modelsTail }}</span></span><span v-if="line.switches">（{{ t('viewer.switches', { n: line.switches }) }}）</span></span>
          <span v-if="line.compactions" class="stat"><UiIcon name="layers" :size="13" /> {{ t('viewer.compactions', { n: line.compactions }) }}</span>
          <span class="stat"><UiIcon name="wrench" :size="13" /> {{ t('viewer.tools', { n: line.tools }) }}</span>
        </template>
        <button v-if="canToggle" type="button" class="link" @click="emit('toggle')">{{ t('viewer.expand') }}</button>
      </div>
    </div>
    <div v-else class="turn">
      <template v-if="line.kind !== 'compact'">
        <div class="bubble user">
          <div v-if="images.length" class="thumbs">
            <ImageThumb v-for="(im, i) in images" :key="i + im.id" v-bind="im" />
          </div>
          <MarkdownView :text="turnText(brief)" />
        </div>
        <div v-if="brief.result" class="bubble assistant"><MarkdownView :text="brief.result" /></div>
      </template>
      <div class="brief-line" :class="{ bad: failed }">
        <span v-if="line.kind === 'compact'" class="stat"><UiIcon name="layers" :size="13" /> {{ t('viewer.compaction') }}</span>
        <StatusBadge :status="brief.status" />
        <span v-if="line.queuePosition" class="stat">{{ t('viewer.queuedAt', { n: line.queuePosition }) }}</span>
        <span v-if="failed && line.error" class="brief-error" :title="line.errorFull">{{ line.error }}</span>
        <span v-if="brief.status !== 'queued'" class="stat" :title="fmtStamp(brief.created_at)"><UiIcon name="clock" :size="13" /> {{ shortTime(brief.created_at) }}</span>
        <template v-if="line.kind === 'compact'">
          <span v-if="line.tokens" class="stat">{{ t('viewer.tokens', { before: (line.tokens.before || 0).toLocaleString(), after: (line.tokens.after || 0).toLocaleString() }) }}</span>
        </template>
        <template v-else-if="brief.status !== 'queued' && brief.status !== 'cancelled'">
          <span v-if="line.duration != null" class="stat"><UiIcon name="timer" :size="13" /> {{ fmtDuration(line.duration) }}</span>
          <span v-if="line.models" class="stat models-stat" :title="line.models"><UiIcon name="bot" :size="13" /><span class="models-path mono"><span class="models-head">{{ line.modelsHead }}</span><span v-if="line.modelsTail" class="models-tail">{{ line.modelsTail }}</span></span><span v-if="line.switches">（{{ t('viewer.switches', { n: line.switches }) }}）</span></span>
          <span v-if="line.compactions" class="stat"><UiIcon name="layers" :size="13" /> {{ t('viewer.compactions', { n: line.compactions }) }}</span>
          <span class="stat"><UiIcon name="wrench" :size="13" /> {{ t('viewer.tools', { n: line.tools }) }}</span>
        </template>
        <button v-if="canToggle" type="button" class="link" @click="emit('toggle')">{{ t('viewer.expand') }}</button>
      </div>
    </div>
  </div>
</template>
