<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { byColumn, dateRows, todayString } from '../statsDays'
import UiIcon from '../components/UiIcon.vue'
import UiDatePicker from '../components/UiDatePicker.vue'
import UiSelect from '../components/UiSelect.vue'

// Usage of the models, drawn as charts and listed as tables: tokens, model
// calls and the estimated bill by date, and tokens and calls by model. The
// bill is in yuan at each model's price of the day (ADR 0105).
// The server keeps one row per successful model call; older tasks that have no
// per-call rows are folded in from the task totals.
const start = ref('')
const end = ref('')
const model = ref('')
const data = ref({ items: [], by_date: [], by_model: [], total: {} })
const error = ref('')

async function load() {
  try {
    const params = new URLSearchParams()
    if (start.value) params.set('start', start.value)
    if (end.value) params.set('end', end.value)
    if (model.value) params.set('model', model.value)
    data.value = await api.get('/stats?' + params)
    // Model picker choices: everything in the unfiltered data, taken from it
    // when this read is unfiltered rather than asked for again.
    if (!start.value && !end.value && !model.value) knownModels.value = data.value.by_model.map((r) => r.model)
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}

const knownModels = ref([])
onMounted(load)
// The refresh button also reads Magpie's request log first, so its newest
// costs are in (ADR 0105); a Magpie that can't be reached leaves them as they were.
async function refresh() {
  try { await api.post('/stats/provider-costs') } catch {}
  await load()
}

const num = (n) => (n || 0).toLocaleString()
// Yuan with two decimals; a group nothing priced is in shows a dash, a cost
// too small for two decimals says so instead of 0.00.
// The currency is the one chosen in System settings; the server converts.
const sym = computed(() => (data.value.currency === 'USD' ? '$' : '¥'))
function money(v) {
  if (v == null) return '—'
  if (v > 0 && v < 0.01) return '<' + sym.value + '0.01'
  return sym.value + v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
const total = computed(() => data.value.total || {})
// Cached prompt tokens are split out of the input tokens (ADR 0131): the
// input figure is the uncached part, cached input is shown separately.
const cachedOf = (r) => Math.min(Number(r?.cached_tokens) || 0, Number(r?.prompt_tokens) || 0)
const uncachedOf = (r) => Math.max(0, (Number(r?.prompt_tokens) || 0) - cachedOf(r))
const totalCached = computed(() => Number(total.value.cached_tokens) || 0)
const totalUncached = computed(() => Math.max(0, (Number(total.value.prompt_tokens) || 0) - totalCached.value))

// -- daily chart geometry ----------------------------------------------------
const PLOT = { w: 900, h: 168, left: 54, right: 8, top: 10, bottom: 22 }

// The days to draw: one column per day. A gap of up to two months is filled
// with empty days so the axis stays honest about the passing of time; a longer
// stretch is shown as the days that have data, or the columns would be lost in
// a wide band of nothing.
const days = computed(() => {
  const rows = [...(data.value.by_date || [])].sort((a, b) => (a.date < b.date ? -1 : 1))
  if (!rows.length) return []
  const at = new Map(rows.map((r) => [r.date, r]))
  const last = new Date(rows[rows.length - 1].date + 'T00:00:00')
  const span = Math.round((last - new Date(rows[0].date + 'T00:00:00')) / 86400000)
  if (span > 60 || rows.length === 1) return rows
  const out = []
  const d = new Date(rows[0].date + 'T00:00:00')
  while (d <= last) {
    const key = dayKey(d)
    out.push(at.get(key) || { date: key, prompt_tokens: 0, cached_tokens: 0, completion_tokens: 0, total_tokens: 0, calls: 0, cost: null })
    d.setDate(d.getDate() + 1)
  }
  return out
})

function niceStep(raw) {
  const base = Math.pow(10, Math.floor(Math.log10(raw || 1)))
  const n = (raw || 1) / base
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * base
}

/** The axis: 0 up to a round number that covers `max`, in about four steps. */
function axis(max, whole = false) {
  if (!max) return { top: 1, ticks: [0, 1] }
  let step = niceStep(max / 4)
  if (whole) step = Math.max(1, Math.round(step))  // calls are counted in whole numbers
  const top = Math.ceil(max / step) * step
  const ticks = []
  for (let v = 0; v <= top + step / 2; v += step) ticks.push(v)
  return { top, ticks }
}

// Local date key of a day, the same shape the server groups by: never through
// toISOString(), which would shift the day in a non-UTC timezone.
const dayKey = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

function fmtK(n) {
  if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M'
  if (n >= 1e3) return (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'k'
  return String(Math.round(n))
}

const inner = { w: PLOT.w - PLOT.left - PLOT.right, h: PLOT.h - PLOT.top - PLOT.bottom }

function column(d) {
  const slot = inner.w / days.value.length
  const wide = Math.max(2, Math.min(26, slot - 4))
  return { x: PLOT.left + slot * d.i + (slot - wide) / 2, w: wide }
}

const tokenChart = computed(() => {
  const rows = days.value.map((r, i) => ({ ...r, i }))
  const ax = axis(Math.max(0, ...rows.map((r) => r.total_tokens || 0)))
  const bars = rows.map((r) => {
    const { x, w } = column(r)
    const base = PLOT.top + inner.h
    const cacheH = (cachedOf(r) / ax.top) * inner.h
    const inH = ((uncachedOf(r)) / ax.top) * inner.h
    const outH = ((r.completion_tokens || 0) / ax.top) * inner.h
    // Bottom to top: input (blue), cached input (dark green), output.
    return { date: r.date, x, w, inY: base - inH, inH, cacheY: base - inH - cacheH, cacheH,
             outY: base - inH - cacheH - outH, outH, r }
  })
  return { ax, bars, ticks: ax.ticks.map((v) => ({ v, y: PLOT.top + inner.h - (v / ax.top) * inner.h })) }
})

const callChart = computed(() => {
  const rows = days.value.map((r, i) => ({ ...r, i }))
  const ax = axis(Math.max(0, ...rows.map((r) => r.calls || 0)), true)
  const bars = rows.map((r) => {
    const { x, w } = column(r)
    const h = ((r.calls || 0) / ax.top) * inner.h
    return { date: r.date, x, w, y: PLOT.top + inner.h - h, h, calls: r.calls || 0 }
  })
  return { ax, bars, ticks: ax.ticks.map((v) => ({ v, y: PLOT.top + inner.h - (v / ax.top) * inner.h })) }
})

// The daily bill (ADR 0105): one plain column per day, its estimated yuan.
const costChart = computed(() => {
  const rows = days.value.map((r, i) => ({ ...r, i }))
  const ax = axis(Math.max(0, ...rows.map((r) => r.cost || 0)))
  const bars = rows.map((r) => {
    const { x, w } = column(r)
    const h = ((r.cost || 0) / ax.top) * inner.h
    return { date: r.date, x, w, y: PLOT.top + inner.h - h, h, cost: r.cost }
  })
  return { ax, bars, ticks: ax.ticks.map((v) => ({ v, y: PLOT.top + inner.h - (v / ax.top) * inner.h })) }
})
const hasCost = computed(() => days.value.some((r) => r.cost != null))
// Axis labels in yuan: thousands as k, small tops keep their decimals.
function fmtYuan(v, top) {
  if (v >= 1e3) return sym.value + fmtK(v)
  return sym.value + (top < 1 ? v.toFixed(2) : top < 10 ? v.toFixed(1) : Math.round(v))
}

// Date labels: at most about ten, or they overlap.
const labels = computed(() => {
  const every = Math.max(1, Math.ceil(days.value.length / 10))
  return days.value
    .map((r, i) => ({ ...r, i }))
    .filter((r) => r.i % every === 0 || r.i === days.value.length - 1)
    .map((r) => {
      const { x, w } = column(r)
      return { text: r.date.slice(5), x: x + w / 2 }
    })
})

// -- model chart -------------------------------------------------------------
const modelRows = computed(() => {
  const rows = [...(data.value.by_model || [])].sort((a, b) => (b.total_tokens || 0) - (a.total_tokens || 0))
  const max = Math.max(0, ...rows.map((r) => r.total_tokens || 0))
  return rows.map((r) => ({
    ...r,
    cached_tokens: cachedOf(r),
    uncached_tokens: uncachedOf(r),
    cachePct: max ? (cachedOf(r) / max) * 100 : 0,
    inPct: max ? (uncachedOf(r) / max) * 100 : 0,
    outPct: max ? ((r.completion_tokens || 0) / max) * 100 : 0,
  }))
})

// -- summary tables ----------------------------------------------------------
// The per-model summary re-sorts when a column header is clicked: clicking the
// same column flips the direction, another column starts over (numbers
// descending, the model name ascending).
const modelSort = ref({ key: 'total_tokens', dir: 'desc' })

function setModelSort(key) {
  modelSort.value =
    modelSort.value.key === key
      ? { key, dir: modelSort.value.dir === 'asc' ? 'desc' : 'asc' }
      : { key, dir: key === 'model' ? 'asc' : 'desc' }
}

// The arrow shown next to the sorted column's title.
const arrow = (key) => (modelSort.value.key === key ? (modelSort.value.dir === 'asc' ? ' ▲' : ' ▼') : '')

// The per-date summary sorts on a click too, in the page: the same column again
// flips the direction, another column starts numbers descending, and missing
// values stay last whichever way the column is sorted.
const DATE_COLUMNS = [['date', 'stats.date'], ['calls', 'stats.calls'], ['exchanges', 'stats.exchanges'],
  ['uncached_tokens', 'stats.tokIn'], ['cached_tokens', 'stats.tokCached'],
  ['completion_tokens', 'stats.tokOut'], ['cost', 'stats.cost'],
  ['total_tokens', 'stats.tokTotal']]
const dateSort = ref({ key: 'date', dir: 'desc' })
function setDateSort(key) {
  dateSort.value =
    dateSort.value.key === key
      ? { key, dir: dateSort.value.dir === 'asc' ? 'desc' : 'asc' }
      : { key, dir: 'desc' }
}
const dateArrow = (key) => (dateSort.value.key === key ? (dateSort.value.dir === 'asc' ? ' ▲' : ' ▼') : '')
const today = todayString()
const dateTable = computed(() => dateRows(data.value.by_date || [], dateSort.value, today))

const modelTable = computed(() => {
  const { key, dir } = modelSort.value
  // Average speed: output tokens per second of generation time. Only tokens
  // whose calls logged a generation time count - tokens folded in from old
  // tasks without one would flatter the model. Rows with no timed tokens carry
  // no number and sort last, whichever way the table is sorted.
  const rows = (data.value.by_model || []).map((r) => ({
    ...r,
    cached_tokens: cachedOf(r),
    uncached_tokens: uncachedOf(r),
    // 沟通次数（ADR 0063）：没有就是 0，照常参与排序。
    exchanges: r.exchanges || 0,
    tps: (r.timed_tokens || 0) > 0 && (r.gen_ms || 0) > 0
      ? (r.timed_tokens * 1000) / r.gen_ms
      : null,
  }))
  return rows.sort(byColumn(key, dir))
})

// One decimal below 100 tok/s, whole numbers above.
const speed = (r) => (r.tps == null ? '—' : (r.tps >= 100 ? Math.round(r.tps) : r.tps.toFixed(1)) + ' tok/s')

// The average wall-clock time of the turns this model delivered (ADR 0052),
// always in seconds with one decimal, truncated - 125.47 s shows as 125.4 -
// and a whole number keeps its decimal: 3.0. A model with no delivered turn
// carries no number and sorts last.
const delivery = (r) => (r.delivery_ms == null ? '—'
  : (Math.floor(r.delivery_ms / 100) / 10).toFixed(1) + t('stats.deliveryUnit'))
</script>

<template>
  <div class="card">
    <div class="row stats-filters" style="margin-bottom: 12px">
      <label class="small muted">{{ t('stats.from') }} <UiDatePicker v-model="start" @change="load" /></label>
      <label class="small muted">{{ t('stats.to') }} <UiDatePicker v-model="end" @change="load" /></label>
      <UiSelect
        v-model="model"
        :options="[{ value: '', label: t('stats.allModels') }, ...knownModels.map((m) => ({ value: m, label: m }))]"
        @change="load"
      />
      <span class="spacer"></span>
      <button class="ghost" @click="refresh">{{ t('common.refresh') }}</button>
    </div>

    <p v-if="error" class="error-text">{{ error }}</p>

    <div class="row stats-totals">
      <span class="total"><i><UiIcon name="repeat" :size="14" /></i><span>{{ t('stats.calls') }}</span><b>{{ num(total.calls) }}</b></span>
      <span class="total"><i><UiIcon name="arrow-down" :size="14" /></i><span>{{ t('stats.tokIn') }}</span><b>{{ num(totalUncached) }}</b></span>
      <span class="total"><i><UiIcon name="arrow-down" :size="14" /></i><span>{{ t('stats.tokCached') }}</span><b>{{ num(totalCached) }}</b></span>
      <span class="total"><i><UiIcon name="arrow-up" :size="14" /></i><span>{{ t('stats.tokOut') }}</span><b>{{ num(total.completion_tokens) }}</b></span>
      <span class="total"><i><UiIcon name="coins" :size="14" /></i><span>{{ t('stats.cost') }}</span><b>{{ money(total.cost) }}</b></span>
      <span class="total"><i><UiIcon name="chart" :size="14" /></i><span>{{ t('stats.tokTotal') }}</span><b>{{ num(total.total_tokens) }}</b></span>
    </div>
  </div>

  <div class="card">
    <h2>{{ t('stats.tokensPerDay') }}</h2>
    <p v-if="!days.length" class="muted">{{ t('common.none') }}</p>
    <svg v-else class="chart" :viewBox="`0 0 ${PLOT.w} ${PLOT.h}`" role="img" :aria-label="t('stats.tokensPerDay')">
      <g class="grid">
        <line v-for="tk in tokenChart.ticks" :key="tk.v" :x1="PLOT.left" :x2="PLOT.w - PLOT.right" :y1="tk.y" :y2="tk.y" />
        <text v-for="tk in tokenChart.ticks" :key="'l' + tk.v" :x="PLOT.left - 6" :y="tk.y + 4" class="ylab">{{ fmtK(tk.v) }}</text>
      </g>
      <g v-for="b in tokenChart.bars" :key="b.date">
        <rect class="tok-in" :x="b.x" :y="b.inY" :width="b.w" :height="b.inH">
          <title>{{ b.date }} · {{ t('stats.tokIn') }} {{ num(uncachedOf(b.r)) }} / {{ t('stats.tokCached') }} {{ num(cachedOf(b.r)) }} / {{ t('stats.tokOut') }} {{ num(b.r.completion_tokens) }} tok</title>
        </rect>
        <rect class="tok-cache" :x="b.x" :y="b.cacheY" :width="b.w" :height="b.cacheH">
          <title>{{ b.date }} · {{ t('stats.tokIn') }} {{ num(uncachedOf(b.r)) }} / {{ t('stats.tokCached') }} {{ num(cachedOf(b.r)) }} / {{ t('stats.tokOut') }} {{ num(b.r.completion_tokens) }} tok</title>
        </rect>
        <rect class="tok-out" :x="b.x" :y="b.outY" :width="b.w" :height="b.outH">
          <title>{{ b.date }} · {{ t('stats.tokIn') }} {{ num(uncachedOf(b.r)) }} / {{ t('stats.tokCached') }} {{ num(cachedOf(b.r)) }} / {{ t('stats.tokOut') }} {{ num(b.r.completion_tokens) }} tok</title>
        </rect>
      </g>
      <line class="axis" :x1="PLOT.left" :x2="PLOT.w - PLOT.right" :y1="PLOT.top + inner.h" :y2="PLOT.top + inner.h" />
      <text v-for="(lb, i) in labels" :key="i" :x="lb.x" :y="PLOT.h - 6" class="xlab">{{ lb.text }}</text>
    </svg>
    <p v-if="days.length" class="hint stats-legend">
      <span class="key"><i class="sw sw-in"></i><UiIcon name="arrow-down" :size="12" /> {{ t('stats.tokIn') }}</span>
      <span class="key"><i class="sw sw-cache"></i><UiIcon name="arrow-down" :size="12" /> {{ t('stats.tokCached') }}</span>
      <span class="key"><i class="sw sw-out"></i><UiIcon name="arrow-up" :size="12" /> {{ t('stats.tokOut') }}</span>
      <span class="muted small">· {{ t('stats.days', { n: days.length }) }}</span>
    </p>
  </div>

  <div class="card">
    <h2>{{ t('stats.callsPerDay') }}</h2>
    <p v-if="!days.length" class="muted">{{ t('common.none') }}</p>
    <svg v-else class="chart" :viewBox="`0 0 ${PLOT.w} ${PLOT.h}`" role="img" :aria-label="t('stats.callsPerDay')">
      <g class="grid">
        <line v-for="tk in callChart.ticks" :key="tk.v" :x1="PLOT.left" :x2="PLOT.w - PLOT.right" :y1="tk.y" :y2="tk.y" />
        <text v-for="tk in callChart.ticks" :key="'l' + tk.v" :x="PLOT.left - 6" :y="tk.y + 4" class="ylab">{{ tk.v }}</text>
      </g>
      <rect v-for="b in callChart.bars" :key="b.date" class="calls" :x="b.x" :y="b.y" :width="b.w" :height="b.h">
        <title>{{ b.date }} · {{ t('stats.calls') }} {{ num(b.calls) }}</title>
      </rect>
      <line class="axis" :x1="PLOT.left" :x2="PLOT.w - PLOT.right" :y1="PLOT.top + inner.h" :y2="PLOT.top + inner.h" />
      <text v-for="(lb, i) in labels" :key="i" :x="lb.x" :y="PLOT.h - 6" class="xlab">{{ lb.text }}</text>
    </svg>
  </div>

  <div class="card">
    <h2>{{ t('stats.costPerDay') }}</h2>
    <p v-if="!days.length || !hasCost" class="muted">{{ t('common.none') }}</p>
    <svg v-else class="chart" :viewBox="`0 0 ${PLOT.w} ${PLOT.h}`" role="img" :aria-label="t('stats.costPerDay')">
      <g class="grid">
        <line v-for="tk in costChart.ticks" :key="tk.v" :x1="PLOT.left" :x2="PLOT.w - PLOT.right" :y1="tk.y" :y2="tk.y" />
        <text v-for="tk in costChart.ticks" :key="'l' + tk.v" :x="PLOT.left - 6" :y="tk.y + 4" class="ylab">{{ fmtYuan(tk.v, costChart.ax.top) }}</text>
      </g>
      <rect v-for="b in costChart.bars" :key="b.date" class="cost" :x="b.x" :y="b.y" :width="b.w" :height="b.h">
        <title>{{ b.date }} · {{ t('stats.cost') }} {{ money(b.cost) }}</title>
      </rect>
      <line class="axis" :x1="PLOT.left" :x2="PLOT.w - PLOT.right" :y1="PLOT.top + inner.h" :y2="PLOT.top + inner.h" />
      <text v-for="(lb, i) in labels" :key="i" :x="lb.x" :y="PLOT.h - 6" class="xlab">{{ lb.text }}</text>
    </svg>
  </div>

  <div class="card">
    <h2>{{ t('stats.tokensPerModel') }}</h2>
    <p v-if="!modelRows.length" class="muted">{{ t('common.none') }}</p>
    <div v-else class="modelbars">
      <div v-for="r in modelRows" :key="r.model" class="mb-row">
        <span class="mb-name mono" :title="r.model">{{ r.model }}</span>
        <span class="mb-bar">
          <span class="mb-in" :style="{ width: r.inPct + '%' }" :title="`${t('stats.tokIn')} ${num(r.uncached_tokens)}`"></span>
          <span class="mb-cache" :style="{ width: r.cachePct + '%' }" :title="`${t('stats.tokCached')} ${num(r.cached_tokens)}`"></span>
          <span class="mb-out" :style="{ width: r.outPct + '%' }" :title="`${t('stats.tokOut')} ${num(r.completion_tokens)}`"></span>
        </span>
        <span class="mb-num">{{ fmtK(r.total_tokens) }} tok · <UiIcon name="repeat" :size="12" /> {{ num(r.calls) }}</span>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>{{ t('stats.byDate') }}</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th v-for="[key, label] in DATE_COLUMNS" :key="key" class="sortable" :class="{ on: dateSort.key === key }"
                @click="setDateSort(key)">{{ t(label) + dateArrow(key) }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!dateTable.length">
            <td :colspan="DATE_COLUMNS.length" class="muted">{{ t('common.none') }}</td>
          </tr>
          <tr v-for="r in dateTable" :key="r.date" class="date-table-row" :class="{ weekend: r.weekend, today: r.isToday }">
            <td class="date-cell nowrap">
              <span class="mono">{{ r.date }}</span>
              <span class="date-weekday">{{ t(`stats.weekday${r.weekday}`) }}</span>
              <span v-if="r.isToday" class="badge date-today">{{ t('stats.today') }}</span>
            </td>
            <td>{{ num(r.calls) }}</td>
            <td>{{ num(r.exchanges) }}</td>
            <td>{{ num(r.uncached_tokens) }}</td>
            <td>{{ num(r.cached_tokens) }}</td>
            <td>{{ num(r.completion_tokens) }}</td>
            <td class="cost-cell nowrap">
              <span class="cost-meter">
                <span v-if="r.costPct != null" class="cost-meter-bar" :style="{ width: r.costPct + '%' }"></span>
                <span class="cost-value">{{ money(r.cost) }}</span>
              </span>
            </td>
            <td class="date-token-cell">
              <span class="date-token-bar" :title="`${t('stats.tokIn')} ${num(r.uncached_tokens)} · ${t('stats.tokCached')} ${num(r.cached_tokens)} · ${t('stats.tokOut')} ${num(r.completion_tokens)}`">
                <span class="mb-in" :style="{ width: r.inPct + '%' }"></span>
                <span class="mb-cache" :style="{ width: r.cachePct + '%' }"></span>
                <span class="mb-out" :style="{ width: r.outPct + '%' }"></span>
              </span>
              <span class="date-token-num">{{ num(r.total_tokens) }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2>{{ t('stats.byModel') }}</h2>
    <p v-if="!modelTable.length" class="muted">{{ t('common.none') }}</p>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th class="sortable" :class="{ on: modelSort.key === 'model' }" @click="setModelSort('model')">{{ t('stats.model') + arrow('model') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'calls' }" @click="setModelSort('calls')">{{ t('stats.calls') + arrow('calls') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'exchanges' }" @click="setModelSort('exchanges')">{{ t('stats.exchanges') + arrow('exchanges') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'delivery_ms' }" @click="setModelSort('delivery_ms')">{{ t('stats.deliveryAvg') + arrow('delivery_ms') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'tps' }" @click="setModelSort('tps')">{{ t('stats.tokSpeed') + arrow('tps') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'uncached_tokens' }" @click="setModelSort('uncached_tokens')">{{ t('stats.tokIn') + arrow('uncached_tokens') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'cached_tokens' }" @click="setModelSort('cached_tokens')">{{ t('stats.tokCached') + arrow('cached_tokens') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'completion_tokens' }" @click="setModelSort('completion_tokens')">{{ t('stats.tokOut') + arrow('completion_tokens') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'cost' }" @click="setModelSort('cost')">{{ t('stats.cost') + arrow('cost') }}</th>
            <th class="sortable" :class="{ on: modelSort.key === 'total_tokens' }" @click="setModelSort('total_tokens')">{{ t('stats.tokTotal') + arrow('total_tokens') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in modelTable" :key="r.model">
            <td class="nowrap mono">{{ r.model }}</td>
            <td>{{ num(r.calls) }}</td>
            <td>{{ num(r.exchanges) }}</td>
            <td class="nowrap">{{ delivery(r) }}</td>
            <td class="nowrap">{{ speed(r) }}</td>
            <td>{{ num(r.uncached_tokens) }}</td>
            <td>{{ num(r.cached_tokens) }}</td>
            <td>{{ num(r.completion_tokens) }}</td>
            <td class="nowrap">{{ money(r.cost) }}</td>
            <td>{{ num(r.total_tokens) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
/* 日期筛选、全部模型下拉和刷新按钮保持在同一行：全局的 input/select
   width: 100% 加上 .row 的 flex-wrap 会把它们挤到下一行。 */
.stats-filters { flex-wrap: nowrap; }
.stats-filters label { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.stats-filters label input { flex: none; width: auto; }
.stats-filters select { flex: 0 1 200px; width: auto; min-width: 90px; }
.stats-filters button { flex: none; }

.stats-totals { gap: 18px; }
.total { display: inline-flex; align-items: center; gap: 6px; line-height: 1.4; }
.total span { color: var(--muted); font-size: 12.5px; }
.total b { font-variant-numeric: tabular-nums; }

.chart { width: 100%; height: auto; display: block; }
.chart .grid line { stroke: var(--border); stroke-width: 1; }
.chart .axis { stroke: var(--border); stroke-width: 1.5; }
.chart .ylab { fill: var(--muted); font-size: 11px; text-anchor: end; }
.chart .xlab { fill: var(--muted); font-size: 11px; text-anchor: middle; }
.tok-cache { fill: var(--cache-input); }
.tok-in { fill: var(--info); }
.tok-out { fill: var(--ok); }
.calls { fill: var(--accent); }
.cost { fill: var(--warn); }
.chart rect:hover { opacity: 0.75; }

.stats-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 14px; }
.hint .key { display: inline-flex; align-items: center; gap: 5px; }
.sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
.sw-in { background: var(--info); }
.sw-cache { background: var(--cache-input); }
.sw-out { background: var(--ok); }

.modelbars { display: flex; flex-direction: column; gap: 8px; }
.mb-row { display: grid; grid-template-columns: minmax(120px, 24%) 1fr max-content; gap: 10px; align-items: center; }
.mb-name { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mb-bar { display: flex; height: 14px; border-radius: 3px; background: var(--code-bg); overflow: hidden; }
.mb-cache { background: var(--cache-input); }
.mb-in { background: var(--info); }
.mb-out { background: var(--ok); }
.mb-num { display: inline-flex; align-items: center; gap: 4px; font-size: 12.5px; font-variant-numeric: tabular-nums; white-space: nowrap; }

.date-table-row.weekend td { background: var(--code-bg); }
.date-table-row.today td:first-child { border-left: 3px solid var(--accent); padding-left: 7px; }
.date-cell { min-width: 132px; }
.date-cell > * { margin-right: 6px; }
.date-weekday { color: var(--muted); font-size: 12px; }
.date-today { color: var(--accent); background: var(--code-bg); font-size: 11px; padding: 1px 5px; }
.date-token-cell { min-width: 180px; max-width: 300px; white-space: nowrap; }
.date-token-bar { display: inline-flex; width: min(150px, 18vw); min-width: 72px; height: 10px; margin-right: 8px; vertical-align: middle; border-radius: 3px; background: var(--code-bg); overflow: hidden; }
.date-token-num { font-variant-numeric: tabular-nums; }
.date-table-row.weekend .date-token-bar { background: var(--border); } /* 周末行底色和轨道同色，换个底色免得看不出满格 */
.cost-meter { position: relative; display: inline-block; min-width: 74px; padding: 2px 4px; }
.cost-meter-bar { position: absolute; inset: auto 0 0; height: 3px; background: var(--warn); opacity: 0.6; }
.cost-value { position: relative; }

th.sortable { cursor: pointer; user-select: none; white-space: nowrap; }
th.sortable:hover { color: var(--fg); }
th.sortable.on { color: var(--accent); }
</style>
