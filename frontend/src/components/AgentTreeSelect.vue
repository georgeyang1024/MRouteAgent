<script setup>
// 可搜索的层级 Agent 下拉（ADR 0148 补充、UI 规范 §8.1）：自绘触发器沿用
// .ui-select-trigger 外观，弹层 fixed 定位不参与对话框布局；默认收起、
// 展开状态页面内共用（agentTree.js 的 expandedKeys），打开自动展开选中祖先；
// 搜索即时过滤并高亮命中片段，命中下级时把上级作为上下文行一起显示。
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { t } from '../i18n'
import UiIcon from './UiIcon.vue'
import { remoteBadge } from '../remoteAgents'
import {
  buildAgentTree, expandAncestors, expandedKeys, filterTree, toggleExpandedKey, visibleRows,
} from '../agentTree'

// Trigger + Teleport 两个根节点：attrs（class/style）要落到触发器上。
defineOptions({ inheritAttrs: false })

const props = defineProps({
  modelValue: { type: [String, Number, Boolean], default: '' },
  options: { type: Array, default: () => [] },
  items: { type: Array, default: () => [] }, // options 的别名（兼容旧 select 用法）
  placeholder: { type: String, default: '' },
  disabled: { type: Boolean, default: false },
  title: { type: String, default: '' },
  teamOption: { type: Object, default: null }, // 需要置顶固定项时可用（也可直接放进 options）
})
const emit = defineEmits(['update:modelValue', 'change'])

const open = ref(false)
const query = ref('')
const triggerEl = ref(null)
const searchEl = ref(null)
const popEl = ref(null)
const listEl = ref(null)
const activeIdx = ref(0)
const popStyle = ref({})

const tree = computed(() => {
  const list = [...(props.options || []), ...(props.items || [])]
  if (props.teamOption) list.unshift({ source: 'team', ...props.teamOption })
  return buildAgentTree(list)
})
const selected = computed(() => {
  const key = String(props.modelValue ?? '')
  return tree.value.index.get(key) || null
})
const selectedKey = computed(() => (selected.value ? selected.value.key : null))
const displayLabel = computed(() => (selected.value ? selected.value.label : (props.placeholder || '')))
const hasQuery = computed(() => !!query.value.trim())
const rows = computed(() => (hasQuery.value
  ? filterTree(tree.value, query.value)
  : visibleRows(tree.value, expandedKeys)))

function parts(row, field) {
  if (row.hit && Array.isArray(row.hit[field])) return row.hit[field]
  const text = row[field] || ''
  return text ? [{ text, hit: false }] : []
}

function place() {
  const el = triggerEl.value
  if (!el) return
  const r = el.getBoundingClientRect()
  const vw = window.innerWidth
  const vh = window.innerHeight
  const w = Math.min(420, Math.max(r.width, 280), Math.max(240, vw - 16))
  const maxH = 400
  const spaceBelow = vh - r.bottom - 8
  const spaceAbove = r.top - 8
  const flipUp = spaceBelow < 180 && spaceAbove > spaceBelow
  const cap = Math.min(maxH, Math.max(120, flipUp ? spaceAbove : spaceBelow))
  const left = Math.max(8, Math.min(r.left, Math.max(8, vw - w - 8)))
  popStyle.value = {
    position: 'fixed',
    left: `${left}px`,
    width: `${w}px`,
    maxHeight: `${cap}px`,
    top: flipUp ? 'auto' : `${r.bottom + 4}px`,
    bottom: flipUp ? `${Math.max(8, vh - r.top + 4)}px` : 'auto',
  }
}

function scrollActiveIntoView() {
  nextTick(() => {
    listEl.value?.querySelector('.ag-tree-row.cur')?.scrollIntoView({ block: 'nearest' })
  })
}

async function openPop() {
  if (props.disabled || open.value) return
  place()
  query.value = ''
  expandAncestors(tree.value, selectedKey.value, expandedKeys)
  open.value = true
  await nextTick()
  const list = rows.value
  activeIdx.value = Math.max(0, list.findIndex((r) => r.key === selectedKey.value))
  scrollActiveIntoView()
  searchEl.value?.focus()
}

function closePop(refocus = true) {
  if (!open.value) return
  open.value = false
  if (refocus) triggerEl.value?.focus()
}

function toggle() {
  if (props.disabled) return
  if (open.value) closePop()
  else openPop()
}

function pickRow(row) {
  if (!row) return
  const changed = String(row.key) !== String(props.modelValue ?? '')
  emit('update:modelValue', row.key)
  if (changed) emit('change', row.key)
  closePop()
}

function toggleRow(row) {
  if (!row || !row.hasChildren || hasQuery.value) return
  toggleExpandedKey(row.key)
  activeIdx.value = Math.max(0, rows.value.findIndex((r) => r.key === row.key))
  scrollActiveIntoView()
}

function clearQuery() {
  query.value = ''
  searchEl.value?.focus()
}

watch(query, () => {
  activeIdx.value = rows.value.length ? 0 : -1
  if (rows.value.length) scrollActiveIntoView()
})

function onTriggerKey(e) {
  if (props.disabled) return
  if (!open.value) {
    if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) {
      e.preventDefault()
      openPop()
    }
  }
}

function onPopKey(e) {
  if (!open.value) return
  const list = rows.value
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    closePop()
    return
  }
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    if (list.length) {
      activeIdx.value = (activeIdx.value + 1) % list.length
      scrollActiveIntoView()
    }
    return
  }
  if (e.key === 'ArrowUp') {
    e.preventDefault()
    if (list.length) {
      activeIdx.value = (activeIdx.value - 1 + list.length) % list.length
      scrollActiveIntoView()
    }
    return
  }
  if (e.key === 'ArrowLeft') {
    const row = list[activeIdx.value]
    if (!row) return
    e.preventDefault()
    if (row.hasChildren && row.expanded && !hasQuery.value) {
      toggleExpandedKey(row.key)
      return
    }
    const pi = row.parent ? list.findIndex((r) => r.key === row.parent) : -1
    if (pi >= 0) {
      activeIdx.value = pi
      scrollActiveIntoView()
    }
    return
  }
  if (e.key === 'ArrowRight') {
    const row = list[activeIdx.value]
    if (!row) return
    e.preventDefault()
    if (row.hasChildren && !row.expanded) {
      if (!hasQuery.value) toggleExpandedKey(row.key)
      return
    }
    const next = list[activeIdx.value + 1]
    if (row.hasChildren && row.expanded && next && next.parent === row.key) {
      activeIdx.value += 1
      scrollActiveIntoView()
    }
    return
  }
  if (e.key === 'Enter') {
    e.preventDefault()
    const row = list[activeIdx.value]
    if (row) pickRow(row)
  }
}

function onDocDown(e) {
  if (!open.value) return
  if (triggerEl.value?.contains(e.target) || popEl.value?.contains(e.target)) return
  open.value = false
}
function onScroll(e) {
  if (!open.value) return
  if (popEl.value?.contains(e.target)) return
  place()
}

watch(open, (v) => {
  if (v) {
    document.addEventListener('mousedown', onDocDown, true)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', onScroll, true)
  } else {
    document.removeEventListener('mousedown', onDocDown, true)
    window.removeEventListener('resize', place)
    window.removeEventListener('scroll', onScroll, true)
  }
})
watch(() => props.disabled, (v) => { if (v && open.value) open.value = false })
onUnmounted(() => {
  document.removeEventListener('mousedown', onDocDown, true)
  window.removeEventListener('resize', place)
  window.removeEventListener('scroll', onScroll, true)
})
</script>

<template>
  <button
    ref="triggerEl"
    v-bind="$attrs"
    type="button"
    class="ui-select-trigger ag-tree-trigger"
    :class="{ open, placeholder: !selected && placeholder }"
    :disabled="disabled"
    :title="title || displayLabel"
    role="combobox"
    aria-haspopup="treebox"
    :aria-expanded="open"
    @click="toggle"
    @keydown="onTriggerKey"
  >
    <span class="ui-select-value ag-tree-value">
      <template v-if="selected">
        <span v-if="selected.icon" class="ag-tree-trigger-ico">{{ selected.icon }}</span>
        <span class="ag-tree-trigger-name">{{ selected.label }}</span>
        <span v-if="selected.internal" class="src-tag" :title="t('agentSettings.internalHint')">{{ t('chat.agentAux') }}</span>
        <span v-if="selected.remote" class="a2a-tag" :title="selected.remoteUrl ? t('remoteAgent.badgeTitle', { url: selected.remoteUrl }) : ''">{{ t('chat.remoteBadge') }}</span>
      </template>
      <template v-else>{{ placeholder }}</template>
    </span>
    <svg class="ui-select-chevron" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="m6 9 6 6 6-6" />
    </svg>
  </button>
  <Teleport to="body">
    <div v-if="open" ref="popEl" class="ui-popover ag-tree-pop" :style="popStyle" @keydown="onPopKey">
      <div class="ag-tree-search-row">
        <input
          ref="searchEl"
          v-model="query"
          class="ag-tree-search"
          type="text"
          role="searchbox"
          :placeholder="t('chat.agentSearchPlaceholder')"
          :aria-label="t('chat.agentSearchPlaceholder')"
          autocomplete="off"
          spellcheck="false"
        />
        <button v-if="query" type="button" class="ag-tree-clear" tabindex="-1"
                :title="t('chat.agentSearchClear')" :aria-label="t('chat.agentSearchClear')" @click="clearQuery">
          <UiIcon name="x" :size="13" />
        </button>
      </div>
      <div ref="listEl" class="ag-tree-list" role="tree" :aria-label="t('chat.agentLabel')">
        <template v-if="rows.length">
          <div
            v-for="(row, i) in rows"
            :key="row.key"
            role="treeitem"
            class="ag-tree-row"
            :class="{ selected: row.key === selectedKey, cur: i === activeIdx, context: row.context }"
            :style="{ paddingLeft: 'calc(8px + var(--ag-indent) * ' + row.depth + ')' }"
            :aria-level="row.depth + 1"
            :aria-expanded="row.hasChildren ? row.expanded : undefined"
            :aria-selected="row.key === selectedKey"
            @mouseenter="activeIdx = i"
            @mousedown.prevent
            @click="pickRow(row)"
          >
            <button v-if="row.hasChildren" type="button" class="caret" tabindex="-1"
                    :title="row.expanded ? t('common.hide') : t('common.show')"
                    @mousedown.prevent.stop @click.stop="toggleRow(row)">{{ row.expanded ? '▾' : '▸' }}</button>
            <span v-else class="caret"></span>
            <span v-if="row.crumb && row.matched" class="ag-crumb">{{ row.crumb }} ›</span>
            <span class="ag-tree-ico">{{ row.icon }}</span>
            <span class="ag-tree-name" :title="row.label">
              <template v-for="(seg, si) in parts(row, 'label')" :key="si"><mark v-if="seg.hit" class="ag-hit">{{ seg.text }}</mark><template v-else>{{ seg.text }}</template></template>
            </span>
            <span v-if="row.internal" class="src-tag">{{ t('chat.agentAux') }}</span>
            <span v-if="row.remote" class="a2a-tag" :title="row.remoteUrl ? t('remoteAgent.badgeTitle', { url: row.remoteUrl }) : ''">{{ remoteBadge(row.remoteProtocol) }}</span>
            <span class="ag-tree-desc" :title="row.description">
              <template v-for="(seg, si) in parts(row, 'description')" :key="si"><mark v-if="seg.hit" class="ag-hit">{{ seg.text }}</mark><template v-else>{{ seg.text }}</template></template>
            </span>
            <UiIcon v-if="row.key === selectedKey" name="check" :size="14" class="ag-tree-check" />
          </div>
        </template>
        <p v-else class="muted small ag-tree-empty">{{ t('chat.agentTreeEmpty') }}</p>
      </div>
    </div>
  </Teleport>
</template>
