<script setup>
// One turn of a conversation: the message, its trace and its footer (ADR 0048).
// The chat hands each turn in as an object it reuses while the turn's events and
// task row stay the same, so an unchanged turn is skipped when the chat re-renders.
// What changes by the second or by the token lives in small children: LiveTail
// (the streamed reply and thinking line), RunClock, RelTime.
import { computed, reactive } from 'vue'
import { t } from '../i18n'
import { fmtContext, fmtDuration, fmtSpeed, fmtStamp, groupModelEvents, modelSwitchSummary, prettyArgs, taskDuration, turnText } from '../util'
import { mergedEntries } from '../team'
import { taskImages } from '../images'
import { fmtBytes, pathFromHref, sharedLinkMap } from '../sharedRefs'
import { onReplyMenu } from '../copyMenu'
import ImageThumb from './ImageThumb.vue'
import LiveTail from './LiveTail.vue'
import MarkdownView from './MarkdownView.vue'
import RelTime from './RelTime.vue'
import StatusBadge from './StatusBadge.vue'
import ToolBrief from './ToolBrief.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps({
  turn: Object, // { task, rows, running }
  live: Object, // the chat's streamed-text store, passed through to LiveTail
  mentions: { type: Object, default: null }, // 群里 @ 点名的渲染表（mentionLookup），透传给气泡与 LiveTail
  // 会话的共享 id（票 11）：空串时回复里的路径保持纯文字（请求没带有效令牌时
  // 服务端也不给共享 id）。非空时按 task.shared_files 把回复里的出现画成链接。
  shareId: { type: String, default: '' },
})
const emit = defineEmits(['diff', 'shared'])

const groups = computed(() => groupModelEvents(props.turn.rows))
// The images the message carries (ADR 0053), in the order they were added.
const images = computed(() => taskImages(props.turn.task))
// 本轮回复里的共享文件链接映射（票 11）：shared_files 是后端定稿时认出的相对
// 路径集合；映射表交给 MarkdownView，点击由 onSharedClick 拦下开预览层。
const sharedFiles = computed(() => {
  let raw = props.turn.task?.shared_files
  if (typeof raw === 'string') {
    try { raw = JSON.parse(raw) } catch { raw = [] }
  }
  return Array.isArray(raw) ? raw.filter((x) => typeof x === 'string' && x) : []
})
const sharedLinks = computed(() => sharedLinkMap(sharedFiles.value, props.shareId))
// 用户消息带的上传文件（§4.3）：[{path, size}]，画在气泡顶部，可点开预览层。
const uploads = computed(() => {
  let raw = props.turn.task?.uploads
  if (typeof raw === 'string') {
    try { raw = JSON.parse(raw) } catch { raw = [] }
  }
  return Array.isArray(raw) ? raw.filter((u) => u && typeof u.path === 'string' && u.path) : []
})

// 回复里的共享文件链接/用户气泡的上传胶囊：拦下点击开预览层，不在本页跳转。
// 预览层由 Chat.vue 挂载（多层共用一份），这里只把相对路径发出去。
function onSharedClick(e, path) {
  if (path) {
    emit('shared', path)
    return
  }
  const a = e.target.closest?.('a')
  if (!a) return
  const href = a.getAttribute('href') || ''
  if (!href.startsWith('/shared/')) return
  e.preventDefault()
  const p = pathFromHref(href)
  if (p) emit('shared', p)
}

// A tool call's arguments and output are rendered when its fold is first
// opened and kept after that (ADR 0048): most are never opened, and a long
// session carries megabytes of them. Browser find-in-page cannot reach a fold
// that was never opened.
const opened = reactive(new Set())
function onToggle(id, e) {
  if (e.target.open) opened.add(id)
}

// A finished turn's duration needs no clock.
const doneDuration = (task) => taskDuration(task, (task.finished_at || 0) * 1000)
// 合并轮（ADR 0138）：用户气泡按 task.merged_from 拆成 N 条子行分别渲染，
// 不把 <queued-messages> 内部标记露给用户；缺失或坏数据回退为 instruction 原文。
const merged = computed(() => mergedEntries(props.turn.task))
// 运行电脑（2026-12-30）：不再单独显示电脑胶囊，塞进 agent 名字胶囊里，名字后、状态点前。
const pcBad = (c) => !!c && (!c.exists || ['offline', 'unauthorized', 'missing', 'disabled', 'incompatible', 'error'].includes(c.status))
const pcTitle = (c) => t('chat.computer') + '：' + c.name + (c.id ? '（' + c.id + '）' : '')
const MERGED_SOURCES = { panel: 'mergedSource.panel', schedule: 'mergedSource.schedule', delivery: 'mergedSource.delivery' }
const mergedSource = (caller) => (MERGED_SOURCES[caller] ? t(MERGED_SOURCES[caller]) : caller)
</script>

<template>
  <div class="turn" :data-task="turn.task.id">
    <div class="bubble user">
      <div v-if="images.length" class="thumbs">
        <ImageThumb v-for="(im, i) in images" :key="i + im.id" v-bind="im" />
      </div>
      <!-- 用户消息带的上传文件（票 11）：不可编辑的小胶囊，share_id 有才能点开预览 -->
      <div v-if="uploads.length" class="sf-strip">
        <button v-for="(u, i) in uploads" :key="i + u.path" type="button" class="sf-chip" :disabled="!shareId"
                :title="shareId ? `${t('shared.previewTitle')} ${u.path}` : u.path" @click="onSharedClick(null, u.path)">
          <span class="ref-ico"><UiIcon name="file-text" :size="13" /></span>
          <span class="ref-name">{{ u.path.split('/').pop() }}</span>
          <span v-if="u.size" class="small muted">{{ fmtBytes(u.size) }}</span>
        </button>
      </div>
      <template v-if="merged">
        <div v-for="e in merged" :key="e.index" class="merged-item">
          <div class="merged-head">
            <span v-if="mergedSource(e.caller)" class="merged-source">{{ mergedSource(e.caller) }}</span>
            <span class="merged-time" :title="fmtStamp(e.created_at)">{{ fmtStamp(e.created_at) }}</span>
          </div>
          <MarkdownView :text="e.text" :mentions="mentions" />
        </div>
      </template>
      <MarkdownView v-else :text="turnText(turn.task)" :mentions="mentions" />
    </div>
    <div class="trace">
      <!-- 本轮跑在哪个 agent 下（ADR 0116）：主 agent 是空串，只在跑在电脑上时显示通用 Agent；
           运行电脑并入 agent 胶囊，名字后、状态点前，不再拆成第二颗胶囊 -->
      <div v-if="turn.task.agent || turn.task.computer" class="turn-agent">
        <span class="agent-chip" :title="turn.task.agent || t('chat.agentMain')">
          <span class="nm">{{ turn.task.agent || ('🤖 ' + t('chat.agentMain')) }}</span>
          <span v-if="turn.task.computer" class="pc-ico" :class="{ bad: pcBad(turn.task.computer) }" :title="pcTitle(turn.task.computer)"><UiIcon name="monitor" :size="12" /></span>
        </span>
      </div>
      <template v-for="ev in groups" :key="ev.id">
        <template v-if="ev.type === 'model_switch'">
          <details v-if="ev.events.length > 1" class="note warn model-switch">
            <summary>{{ modelSwitchSummary(ev.events) }}</summary>
            <div v-for="e in ev.events" :key="e.id" class="switch-step">
              <template v-if="e.type === 'model_selected'">{{ t('detail.modelSelected', e.data) }}</template>
              <template v-else-if="e.type === 'model_unavailable'">
                {{ t('detail.modelUnavailable', { model: e.data.model, reason: t('detail.unavail_' + e.data.reason) }) }}
                <template v-if="e.data.cooldown_until">（<RelTime :ts="e.data.cooldown_until" label="detail.cooldownUntil" />）</template>
              </template>
              <template v-else-if="e.type === 'model_failed'">{{ t('detail.modelFailed', e.data) }}<template v-if="e.data.cooldown_until">（<RelTime :ts="e.data.cooldown_until" label="detail.cooldownUntil" />）</template><pre>{{ e.data.error }}</pre></template>
              <template v-else-if="e.type === 'failover'">{{ t('detail.failover', e.data) }}</template>
              <template v-else-if="e.type === 'retry'">{{ t('detail.retry', e.data) }}</template>
              <template v-else-if="e.type === 'model_busy'">{{ t('detail.modelBusy', e.data) }}</template>
              <template v-else-if="e.type === 'model_wait'">{{ t('detail.modelWait', e.data) }}</template>
              <template v-else-if="e.type === 'escalation'">{{ t('detail.escalation', { from: e.data.from, to: e.data.to, tokens: e.data.context_tokens.toLocaleString(), fromWindow: e.data.from_window.toLocaleString(), toWindow: e.data.to_window.toLocaleString() }) }}</template>
            </div>
          </details>
          <div v-else class="note warn">
            <template v-if="ev.events[0].type === 'model_selected'">{{ t('detail.modelSelected', ev.events[0].data) }}</template>
            <template v-else-if="ev.events[0].type === 'model_unavailable'">
              {{ t('detail.modelUnavailable', { model: ev.events[0].data.model, reason: t('detail.unavail_' + ev.events[0].data.reason) }) }}
              <template v-if="ev.events[0].data.cooldown_until">（<RelTime :ts="ev.events[0].data.cooldown_until" label="detail.cooldownUntil" />）</template>
            </template>
            <template v-else-if="ev.events[0].type === 'model_failed'">{{ t('detail.modelFailed', ev.events[0].data) }}<template v-if="ev.events[0].data.cooldown_until">（<RelTime :ts="ev.events[0].data.cooldown_until" label="detail.cooldownUntil" />）</template><pre>{{ ev.events[0].data.error }}</pre></template>
            <template v-else-if="ev.events[0].type === 'failover'">{{ t('detail.failover', ev.events[0].data) }}</template>
            <template v-else-if="ev.events[0].type === 'retry'">{{ t('detail.retry', ev.events[0].data) }}</template>
            <template v-else-if="ev.events[0].type === 'model_busy'">{{ t('detail.modelBusy', ev.events[0].data) }}</template>
            <template v-else-if="ev.events[0].type === 'model_wait'">{{ t('detail.modelWait', ev.events[0].data) }}</template>
            <template v-else-if="ev.events[0].type === 'escalation'">{{ t('detail.escalation', { from: ev.events[0].data.from, to: ev.events[0].data.to, tokens: ev.events[0].data.context_tokens.toLocaleString(), fromWindow: ev.events[0].data.from_window.toLocaleString(), toWindow: ev.events[0].data.to_window.toLocaleString() }) }}</template>
          </div>
        </template>
        <div v-else-if="ev.type === 'step_limit'" class="note warn">{{ t('detail.stepLimit', ev.data) }}</div>
        <div v-else-if="ev.type === 'over_limit'" class="note warn">{{ t(ev.data.kind === 'steps' ? 'detail.overLimitSteps' : 'detail.overLimitTime', ev.data) }}</div>
        <div v-else-if="ev.type === 'skills_attached'" class="note note-icon" :title="ev.data.skills.map((x) => x.path).join('\n')">
          <UiIcon name="puzzle" :size="13" /><span>{{ t('detail.skillsAttached', { names: ev.data.skills.map((x) => '/' + x.name).join(' ') }) }}</span>
        </div>
        <div v-else-if="ev.type === 'compaction'" class="note warn compaction">
          {{ t('detail.compaction', { model: ev.data.model, before: ev.data.before_tokens.toLocaleString(), after: ev.data.after_tokens.toLocaleString() }) }}
          <details class="fold">
            <summary>{{ t('detail.summary') }}</summary>
            <pre>{{ ev.data.summary }}</pre>
          </details>
        </div>
        <div v-else-if="ev.type === 'llm_call'" class="round">
          <details v-if="ev.data.reasoning" class="fold">
            <summary>{{ t('detail.reasoning') }}</summary>
            <pre>{{ ev.data.reasoning }}</pre>
          </details>
          <!-- Some models put only newlines before a tool call: no words, no bubble (as the TUI does). -->
          <div v-if="ev.data.content?.trim()" class="bubble assistant" @contextmenu="onReplyMenu($event, () => ev.data.content)" @click="onSharedClick"><MarkdownView :text="ev.data.content" :mentions="mentions" :shared-links="sharedLinks" /></div>
          <template v-for="call in ev.calls" :key="call.id">
          <details class="tool" :class="{ bad: call.result?.is_error }" @toggle="onToggle(call.id, $event)">
            <summary>
              <span class="name mono">{{ call.name }}</span>
              <ToolBrief :args="call.arguments" />
              <span v-if="!call.result" class="badge running">{{ turn.running ? t('detail.running') : '—' }}</span>
              <button v-if="call.hasDiff && call.name === 'edit' && !call.result?.is_error" type="button" class="diff-btn" :title="t('detail.diffPreview')" @click.stop.prevent="emit('diff', call)">diff</button>
              <button v-else-if="call.hasDiff && call.name === 'write' && !call.result?.is_error" type="button" class="add-btn" :title="t('detail.addPreview')" @click.stop.prevent="emit('diff', call)">add</button>
              <template v-if="call.result">
                <span v-if="call.result.is_error" class="badge failed">{{ t('detail.error_tag') }}</span>
                <span class="muted small">{{ fmtDuration(call.result.duration_ms / 1000) }}</span>
              </template>
            </summary>
            <!-- rendered on first opening, kept after (ADR 0048) -->
            <div v-if="opened.has(call.id)" class="body">
              <pre>{{ prettyArgs(call.arguments) }}</pre>
              <pre v-if="call.result">{{ call.result.output }}</pre>
            </div>
          </details>
          <!-- images the tool returned, or the one view_image put back (ADR 0053):
               shown under the tool whether or not its fold is open -->
          <div v-if="call.result?.images?.length" class="thumbs tool-thumbs">
            <ImageThumb v-for="(im, i) in call.result.images" :key="i + im.id" :id="im.id" :width="im.width || 0" :height="im.height || 0" :size="64" />
          </div>
          </template>
          <div class="note stats">
            <span class="stat"><UiIcon name="bot" :size="13" /> <span class="mono">{{ ev.data.model }}</span></span>
            <span v-if="ev.data.effort" class="stat"><UiIcon name="brain" :size="13" /> <span class="mono">{{ ev.data.effort }}</span></span>
            <span class="stat"><UiIcon name="timer" :size="13" /> {{ fmtDuration(ev.data.duration_ms / 1000) }}</span>
            <template v-if="ev.data.usage?.prompt_tokens">
              <span class="stat"><UiIcon name="arrow-down" :size="12" /> {{ t('detail.tokIn') }} {{ ev.data.usage.prompt_tokens.toLocaleString() }} / <UiIcon name="arrow-up" :size="12" /> {{ t('detail.tokOut') }} {{ (ev.data.usage.completion_tokens || 0).toLocaleString() }} tok</span>
            </template>
            <span v-if="ev.data.tokens_per_s" class="stat"><UiIcon name="zap" :size="13" /> {{ fmtSpeed(ev.data.out_tokens, ev.data.gen_ms, ev.data.speed_estimated) }}</span>
            <span v-if="ev.data.ttft_ms != null" class="stat"><UiIcon name="gauge" :size="13" /> {{ t('detail.firstToken') }} {{ fmtDuration(ev.data.ttft_ms / 1000) }}</span>
          </div>
        </div>
      </template>
      <LiveTail :live="live" :task="turn.task" :running="turn.running" :mentions="mentions" />
    </div>
    <div v-if="!turn.running" class="turn-foot" :class="{ bad: turn.task.status === 'failed' || (['over_limit', 'timeout'].includes(turn.task.status) && !turn.task.result) }">
      <StatusBadge v-if="turn.task.status !== 'succeeded'" :status="turn.task.status" />
      <span class="stat"><UiIcon name="clock" :size="13" /> <RelTime :ts="turn.task.finished_at" /></span>
      <span class="stat"><UiIcon name="timer" :size="13" /> {{ doneDuration(turn.task) }}</span>
      <span class="stat"><UiIcon name="repeat" :size="13" /> {{ t('detail.rounds') }} {{ turn.task.rounds }}</span>
      <span class="stat"><UiIcon name="wrench" :size="13" /> {{ t('detail.toolCalls') }} {{ turn.task.tool_calls }}</span>
      <span v-if="turn.task.context_window" class="stat"><UiIcon name="layers" :size="13" /> {{ t('detail.context') }} {{ fmtContext(turn.task.context_tokens, turn.task.context_window) }}</span>
      <span class="stat mono">#{{ turn.task.id }}</span>
      <div v-if="turn.task.error" class="markdown error-text" style="flex-basis: 100%">{{ turn.task.error }}</div>
    </div>
  </div>
</template>
