<script setup>
// 文件说明：edit / write 工具调用的 diff 预览弹窗，对话页、任务详情和会话查看器（接入页、值守页）共用。
// 父组件按工具调用的 id 在当前各行里找到那次调用传进来（turnRows.js 的 findCall），所以弹窗开着时
// 结果才到，行号也会就地补上。行级 diff 在弹窗打开时才算，不为轨迹里的每次编辑都算（ADR 0048）。
// 弹窗挂到 body 上：会话查看器本身就在接入页的弹窗里，挂在原处会被外层弹窗裁掉。
// 时间：2026-12-02
import { computed } from 'vue'
import { t } from '../i18n'
import { callDiff, diffHtml, editStartLines } from '../util'

const props = defineProps({
  call: { type: Object, default: null }, // 要预览的工具调用；null 时不显示
})
const emit = defineEmits(['close'])

const diffData = computed(() => props.call && callDiff(props.call))
// 每处编辑的起始行号，从 edit 工具的结果文字里解析，顺序同 edits 数组；结果还没到（或没有）时为 null
const diffLines = computed(() => editStartLines(props.call?.result?.output))
// 行号栏的起点：edit 用结果报告的起始行；write 没有旧文件，按新文件从 1 编号
function diffStart(i) {
  return props.call.name === 'write' ? 1 : diffLines.value?.[i]
}
function diffMeta(i) {
  const parts = []
  if (diffData.value.edits.length > 1) parts.push(t('detail.diffItem', { n: i + 1 }))
  const line = diffLines.value?.[i]
  if (line != null) parts.push(t('detail.diffAtLine', { n: line }))
  return parts.join(' · ')
}
</script>

<template>
  <Teleport to="body">
    <div v-if="diffData" class="modal-mask" @click.self="emit('close')">
      <div class="modal diff-modal">
        <div class="row diff-head">
          <h3 style="margin: 0">{{ t('detail.diffPreview') }}<template v-if="diffData.path"> · <span class="mono muted path" :title="diffData.path"><bdi>{{ diffData.path }}</bdi></span></template></h3>
          <button class="ghost" @click="emit('close')">{{ t('common.close') }}</button>
        </div>
        <div class="diff-body">
          <div v-for="(e, i) in diffData.edits" :key="i" class="diff-item">
            <div v-if="diffMeta(i)" class="diff-meta">{{ diffMeta(i) }}</div>
            <pre class="diff-lines" v-html="diffHtml(e.lines, diffStart(i))"></pre>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
