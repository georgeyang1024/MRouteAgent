<script setup>
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'

// Two root nodes (trigger + Teleport): without this the parent's class/style
// would be dropped instead of landing on the trigger button.
defineOptions({ inheritAttrs: false })

const props = defineProps({
  modelValue: { type: [String, Number, Boolean], default: '' },
  options: { type: Array, default: () => [] },
  placeholder: { type: String, default: '' },
  disabled: { type: Boolean, default: false },
  title: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue', 'change'])

const open = ref(false)
const triggerEl = ref(null)
const listEl = ref(null)
const activeIdx = ref(-1)
const popStyle = ref({})

const normalized = computed(() =>
  props.options.map((o) => (typeof o === 'object' && o !== null ? o : { value: o, label: String(o) }))
)
const selected = computed(() =>
  normalized.value.find((o) => String(o.value) === String(props.modelValue))
)
const displayLabel = computed(() => selected.value?.label ?? props.placeholder ?? '')

function place() {
  const el = triggerEl.value
  if (!el) return
  const r = el.getBoundingClientRect()
  const maxH = 260
  const spaceBelow = window.innerHeight - r.bottom - 8
  const spaceAbove = r.top - 8
  const flipUp = spaceBelow < 160 && spaceAbove > spaceBelow
  const top = flipUp ? Math.max(8, r.top - Math.min(maxH, spaceAbove) - 4) : r.bottom + 4
  const width = Math.max(r.width, 120)
  const left = Math.min(r.left, Math.max(8, window.innerWidth - width - 8))
  popStyle.value = {
    position: 'fixed',
    top: `${top}px`,
    left: `${left}px`,
    minWidth: `${r.width}px`,
    maxWidth: `${Math.min(420, window.innerWidth - 16)}px`,
    maxHeight: `${Math.min(maxH, flipUp ? spaceAbove : spaceBelow)}px`,
  }
}

async function toggle() {
  if (props.disabled) return
  if (open.value) {
    open.value = false
    return
  }
  place()
  open.value = true
  activeIdx.value = Math.max(0, normalized.value.findIndex((o) => String(o.value) === String(props.modelValue)))
  await nextTick()
  listEl.value?.querySelector('.ui-select-item.selected')?.scrollIntoView({ block: 'nearest' })
}

function pick(opt) {
  if (opt.disabled) return
  const changed = String(opt.value) !== String(props.modelValue)
  emit('update:modelValue', opt.value)
  if (changed) emit('change', opt.value)
  open.value = false
  triggerEl.value?.focus()
}

function onKey(e) {
  if (props.disabled) return
  if (!open.value) {
    if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) {
      e.preventDefault()
      toggle()
    }
    return
  }
  if (e.key === 'Escape') {
    e.preventDefault()
    open.value = false
    triggerEl.value?.focus()
  } else if (e.key === 'ArrowDown') {
    e.preventDefault()
    activeIdx.value = (activeIdx.value + 1) % Math.max(1, normalized.value.length)
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    activeIdx.value = (activeIdx.value - 1 + normalized.value.length) % Math.max(1, normalized.value.length)
  } else if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault()
    const opt = normalized.value[activeIdx.value]
    if (opt) pick(opt)
  }
}

function onDocDown(e) {
  if (!open.value) return
  if (triggerEl.value?.contains(e.target) || listEl.value?.contains(e.target)) return
  open.value = false
}
function onScroll(e) {
  if (!open.value) return
  if (listEl.value?.contains(e.target)) return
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
    class="ui-select-trigger"
    :class="{ open, placeholder: !selected && placeholder }"
    :disabled="disabled"
    :title="title || displayLabel"
    role="combobox"
    :aria-expanded="open"
    @click="toggle"
    @keydown="onKey"
  >
    <span class="ui-select-value">{{ displayLabel }}</span>
    <svg class="ui-select-chevron" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="m6 9 6 6 6-6" />
    </svg>
  </button>
  <Teleport to="body">
    <div v-if="open" ref="listEl" class="ui-popover ui-select-menu" :style="popStyle" role="listbox">
      <button
        v-for="(opt, i) in normalized"
        :key="String(opt.value) + '_' + i"
        type="button"
        role="option"
        class="ui-select-item"
        :class="{ selected: String(opt.value) === String(modelValue), active: i === activeIdx }"
        :disabled="!!opt.disabled"
        :aria-selected="String(opt.value) === String(modelValue)"
        @mouseenter="activeIdx = i"
        @click="pick(opt)"
      >
        <span class="ui-select-item-label">{{ opt.label }}</span>
        <svg v-if="String(opt.value) === String(modelValue)" class="ui-select-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M20 6 9 17l-5-5" />
        </svg>
      </button>
    </div>
  </Teleport>
</template>
