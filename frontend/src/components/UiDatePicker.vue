<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { lang } from '../i18n'

const props = defineProps({
  modelValue: { type: String, default: '' },
  mode: { type: String, default: 'date' },
  placeholder: { type: String, default: '' },
  disabled: { type: Boolean, default: false },
  clearable: { type: Boolean, default: true },
})
const emit = defineEmits(['update:modelValue', 'change'])

const open = ref(false)
const triggerEl = ref(null)
const popEl = ref(null)
const popStyle = ref({})

const pad = (n) => String(n).padStart(2, '0')
const fmtDate = (y, m, d) => `${y}-${pad(m + 1)}-${pad(d)}`

function parseVal(v) {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(v || '')
  if (!m) return null
  return { y: +m[1], m: +m[2] - 1, d: +m[3], hh: m[4] ?? '09', mm: m[5] ?? '00' }
}

const today = () => {
  const now = new Date()
  return { y: now.getFullYear(), m: now.getMonth(), d: now.getDate(), hh: pad(now.getHours()), mm: pad(now.getMinutes()) }
}

const viewY = ref(today().y)
const viewM = ref(today().m)
const timeH = ref('09')
const timeM = ref('00')

function syncView() {
  const p = parseVal(props.modelValue) || today()
  viewY.value = p.y
  viewM.value = p.m
  timeH.value = p.hh
  timeM.value = p.mm
}

const isZh = computed(() => lang.value === 'zh')
const weekdays = computed(() => (isZh.value ? ['一', '二', '三', '四', '五', '六', '日'] : ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su']))
const monthTitle = computed(() =>
  isZh.value ? `${viewY.value} 年 ${viewM.value + 1} 月` : new Date(viewY.value, viewM.value, 1).toLocaleString('en-US', { month: 'short', year: 'numeric' })
)
const displayText = computed(() => {
  if (!props.modelValue) return props.placeholder || (isZh.value ? '选择日期' : 'Pick a date')
  return props.mode === 'datetime' ? props.modelValue.replace('T', ' ') : props.modelValue
})

const cells = computed(() => {
  const first = new Date(viewY.value, viewM.value, 1)
  const startOffset = (first.getDay() + 6) % 7
  const daysInMonth = new Date(viewY.value, viewM.value + 1, 0).getDate()
  const prevDays = new Date(viewY.value, viewM.value, 0).getDate()
  const sel = parseVal(props.modelValue)
  const t = today()
  const out = []
  for (let i = startOffset - 1; i >= 0; i--) {
    const d = prevDays - i
    const dt = new Date(viewY.value, viewM.value - 1, d)
    out.push({ y: dt.getFullYear(), m: dt.getMonth(), d: dt.getDate(), outside: true })
  }
  for (let d = 1; d <= daysInMonth; d++) {
    out.push({ y: viewY.value, m: viewM.value, d, outside: false })
  }
  while (out.length < 42) {
    const nextIdx = out.length - startOffset - daysInMonth + 1
    const dt = new Date(viewY.value, viewM.value + 1, nextIdx)
    out.push({ y: dt.getFullYear(), m: dt.getMonth(), d: dt.getDate(), outside: true })
  }
  return out.map((c) => ({
    ...c,
    key: fmtDate(c.y, c.m, c.d),
    isToday: c.y === t.y && c.m === t.m && c.d === t.d,
    isSelected: !!sel && c.y === sel.y && c.m === sel.m && c.d === sel.d,
  }))
})

function stepMonth(delta) {
  const dt = new Date(viewY.value, viewM.value + delta, 1)
  viewY.value = dt.getFullYear()
  viewM.value = dt.getMonth()
}

function commit(val) {
  const changed = val !== props.modelValue
  emit('update:modelValue', val)
  if (changed) emit('change', val)
}

function pickCell(c) {
  const datePart = fmtDate(c.y, c.m, c.d)
  if (props.mode === 'datetime') {
    commit(`${datePart}T${timeH.value}:${timeM.value}`)
  } else {
    commit(datePart)
    open.value = false
  }
}

function onTimeInput() {
  const hh = pad(Math.min(23, Math.max(0, parseInt(timeH.value || '0', 10) || 0)))
  const mm = pad(Math.min(59, Math.max(0, parseInt(timeM.value || '0', 10) || 0)))
  timeH.value = hh
  timeM.value = mm
  const p = parseVal(props.modelValue) || today()
  commit(`${fmtDate(p.y, p.m, p.d)}T${hh}:${mm}`)
}

function pickToday() {
  const t = today()
  viewY.value = t.y
  viewM.value = t.m
  if (props.mode === 'datetime') {
    timeH.value = t.hh
    timeM.value = t.mm
    commit(`${fmtDate(t.y, t.m, t.d)}T${t.hh}:${t.mm}`)
  } else {
    commit(fmtDate(t.y, t.m, t.d))
    open.value = false
  }
}

function clearVal() {
  commit('')
  open.value = false
}

function place() {
  const el = triggerEl.value
  if (!el) return
  const r = el.getBoundingClientRect()
  const popW = 264
  const popH = props.mode === 'datetime' ? 344 : 302
  const flipUp = window.innerHeight - r.bottom < popH && r.top > popH
  const top = flipUp ? Math.max(8, r.top - popH - 4) : Math.min(window.innerHeight - popH - 8, r.bottom + 4)
  const left = Math.min(r.left, Math.max(8, window.innerWidth - popW - 8))
  popStyle.value = { position: 'fixed', top: `${top}px`, left: `${left}px`, width: `${popW}px` }
}

function toggle() {
  if (props.disabled) return
  if (!open.value) {
    syncView()
    place()
    open.value = true
  } else {
    open.value = false
  }
}

function onDocDown(e) {
  if (!open.value) return
  if (triggerEl.value?.contains(e.target) || popEl.value?.contains(e.target)) return
  open.value = false
}
function onKey(e) {
  if (e.key === 'Escape' && open.value) open.value = false
}

watch(open, (v) => {
  if (v) {
    document.addEventListener('mousedown', onDocDown, true)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', place)
  } else {
    document.removeEventListener('mousedown', onDocDown, true)
    document.removeEventListener('keydown', onKey)
    window.removeEventListener('resize', place)
  }
})
onUnmounted(() => {
  document.removeEventListener('mousedown', onDocDown, true)
  document.removeEventListener('keydown', onKey)
  window.removeEventListener('resize', place)
})
</script>

<template>
  <button
    ref="triggerEl"
    type="button"
    class="ui-date-trigger"
    :class="{ open, placeholder: !modelValue }"
    :disabled="disabled"
    @click="toggle"
  >
    <svg class="ui-date-ico" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M8 2v4" /><path d="M16 2v4" /><rect width="18" height="18" x="3" y="4" rx="2" /><path d="M3 10h18" />
    </svg>
    <span class="ui-date-val">{{ displayText }}</span>
    <span v-if="clearable && modelValue && !disabled" class="ui-date-clear" role="button" @click.stop="clearVal">×</span>
  </button>
  <Teleport to="body">
    <div v-if="open" ref="popEl" class="ui-popover ui-cal" :style="popStyle">
      <div class="ui-cal-head">
        <button type="button" class="ui-cal-nav" @click="stepMonth(-1)">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6" /></svg>
        </button>
        <span class="ui-cal-title">{{ monthTitle }}</span>
        <button type="button" class="ui-cal-nav" @click="stepMonth(1)">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6" /></svg>
        </button>
      </div>
      <div class="ui-cal-grid ui-cal-week">
        <span v-for="w in weekdays" :key="w">{{ w }}</span>
      </div>
      <div class="ui-cal-grid">
        <button
          v-for="c in cells"
          :key="c.key"
          type="button"
          class="ui-cal-day"
          :class="{ out: c.outside, today: c.isToday, sel: c.isSelected }"
          @click="pickCell(c)"
        >
          {{ c.d }}
        </button>
      </div>
      <div v-if="mode === 'datetime'" class="ui-cal-time">
        <span class="small muted">{{ isZh ? '时间' : 'Time' }}</span>
        <input v-model="timeH" type="number" min="0" max="23" class="ui-time-num" @change="onTimeInput" />
        <span>:</span>
        <input v-model="timeM" type="number" min="0" max="59" class="ui-time-num" @change="onTimeInput" />
        <span class="spacer"></span>
        <button type="button" class="ghost ui-cal-ok" @click="open = false">{{ isZh ? '确定' : 'Done' }}</button>
      </div>
      <div class="ui-cal-foot">
        <button type="button" class="link small" @click="pickToday">{{ isZh ? '今天' : 'Today' }}</button>
        <span class="spacer"></span>
        <button v-if="clearable && modelValue" type="button" class="link small muted" @click="clearVal">{{ isZh ? '清除' : 'Clear' }}</button>
      </div>
    </div>
  </Teleport>
</template>
