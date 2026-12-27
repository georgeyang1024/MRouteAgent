import { ref } from 'vue'
import { t } from './i18n.js'

// `timeout` is the name before ADR 0103; old trace events still carry it.
export const FINAL = ['succeeded', 'failed', 'over_limit', 'cancelled', 'timeout']

// Event types that together make up one model-switch story: selected, unavailable,
// failed, failover, retry, busy, wait, escalation. Rendered as a single yellow
// system bar (folded: "model switch, from → to"; expanded: the full process).
export const MODEL_EVENTS = new Set([
  'model_selected', 'model_unavailable', 'model_failed', 'failover',
  'retry', 'model_busy', 'model_wait', 'escalation',
])

/**
 * The switch summary of a model_switch group: the model that first tried (the
 * one selected first, or the one reported unavailable/failed/waited on when
 * nothing was selected yet — a failed call burns the model it was called on).
 * A failover hands the call from its `from` to its `to`: the `to` becomes the
 * chain's current model (it may never get a model_selected of its own — the
 * selection is only announced once at the start of a turn), and the `from`
 * fills in the start model when the chain opened on nothing else. An escalation
 * hands over the same way. A retry calls its `model` again, so that model is
 * current too. A chain that never moved on ends on the model it started with.
 */
export function modelSwitchRange(evs) {
  let from = null, to = null
  for (const ev of evs) {
    const d = ev.data || {}
    if (ev.type === 'model_selected' || ev.type === 'retry') {
      if (!from) from = d.model
      to = d.model
    } else if (ev.type === 'failover' || ev.type === 'model_busy' || ev.type === 'escalation') {
      if (!from) from = d.from
      to = d.to
    } else if (!from && (ev.type === 'model_unavailable' || ev.type === 'model_failed' || ev.type === 'model_wait') && d.model) {
      from = d.model
    }
  }
  return { from, to: to || from }
}

/** How many model switches a model_switch group holds: failover / busy / escalation
 *  events that moved the call to another model (a retry of the same model is not one). */
export function modelSwitchCount(evs) {
  let n = 0
  for (const ev of evs) {
    if (ev.type === 'failover' || ev.type === 'model_busy' || ev.type === 'escalation') {
      const d = ev.data || {}
      if (d.from !== d.to) n++
    }
  }
  return n
}

/** The folded line of a model_switch group: "start → N switches → end" when the call
 *  changed model two or more times, "start → end" for a single switch (2026-12-27),
 *  or, when the call went back to the same model after a failure, "retried: model". */
export function modelSwitchSummary(evs) {
  const { from, to } = modelSwitchRange(evs)
  if (from === to && evs.some((ev) => ev.type === 'retry')) return t('detail.modelRetried', { model: to })
  const n = modelSwitchCount(evs)
  if (n > 1) return t('detail.modelSwitchCount', { from, to, switches: t('common.switches', { n }) })
  return t('detail.modelSwitch', { from, to })
}

/**
 * Merge consecutive model-switch events into groups. A group opens at the first
 * MODEL_EVENT after a non-MODEL_EVENT (usually a model_selected that starts a
 * round) and closes before the next one; a run of MODEL_EVENTS with no selected
 * model yet is still its own group. Events of other types pass through as-is.
 */
export function groupModelEvents(rows) {
  const out = []
  let group = null
  for (const ev of rows) {
    if (!MODEL_EVENTS.has(ev.type)) {
      group = null
      out.push(ev)
      continue
    }
    if (!group) {
      group = { type: 'model_switch', id: ev.id, events: [ev] }
      out.push(group)
    } else {
      group.events.push(ev)
    }
  }
  return out
}

/** A path too long for one line gets shortened from the middle: keep the head
 *  and the tail, and the middle becomes six dots. Short paths come back as-is. */
export function midEllipsis(s, max = 60) {
  if (!s || s.length <= max) return s || ''
  const half = Math.floor((max - 6) / 2)
  return s.slice(0, half) + '......' + s.slice(s.length - half)
}

// Ticks once a second; fmtTime reads it, so every relative time on screen stays current.
// Whatever reads it re-renders every second: keep it in small components (ADR 0048).
export const clock = ref(Date.now())
const clockTimer = setInterval(() => (clock.value = Date.now()), 1000)
// node --test 里导入本模块时别让这个每秒定时器拖住进程退出（浏览器里 setInterval 返回数字，没有 unref）
clockTimer?.unref?.()

const WEEK = 7 * 86400

/** "刚刚" / "5分前" style for the last 7 days; older or future times as a date and time without seconds. */
export function fmtTime(ts) {
  if (!ts) return ''
  const ago = Math.floor(clock.value / 1000 - ts)
  if (ago >= 0 && ago < WEEK) {
    if (ago < 60) return t('time.justNow')
    if (ago < 3600) return t('time.minutesAgo', { n: Math.floor(ago / 60) })
    if (ago < 86400) return t('time.hoursAgo', { n: Math.floor(ago / 3600) })
    return t('time.daysAgo', { n: Math.floor(ago / 86400) })
  }
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  const year = d.getFullYear() === new Date(clock.value).getFullYear() ? '' : `${d.getFullYear()}-`
  return `${year}${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** The full stamp "2026-11-21 08:31:05" for read-only records where precision matters (archive detail). */
export function fmtStamp(ts) {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtDuration(seconds) {
  if (seconds == null || seconds < 0) return ''
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`
  if (seconds < 60) return `${seconds.toFixed(1)}s`
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`
}

export function taskDuration(task, now) {
  if (!task.started_at) return ''
  return fmtDuration((task.finished_at || now / 1000) - task.started_at)
}

export function prettyArgs(raw) {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
}

/** Output speed in tokens per second, or '' when there is nothing to measure. */
export function fmtSpeed(tokens, ms, estimated = false) {
  if (!tokens || !ms) return ''
  const v = tokens / (ms / 1000)
  return `${estimated ? '~' : ''}${v >= 100 ? Math.round(v) : v.toFixed(1)} tok/s`
}

/** Token count short form: "999"、"4.3K"、"12K"、"3.2M"。最多 1 位小数，四舍五入，
    整数倍省掉小数点（12,000 → 12K 而不是 12.0K），composer 上下文块窄时不再截断。 */
export function fmtTokens(n) {
  if (n == null || !isFinite(n)) return ''
  if (n < 1000) return String(n)
  const k = n < 1000000 ? 1000 : 1000000
  const s = (n / k).toFixed(1)
  return `${s.endsWith('.0') ? s.slice(0, -2) : s}${k === 1000 ? 'K' : 'M'}`
}

/** Context use such as "4.4K / 50K (8.7%)". */
export function fmtContext(tokens, window) {
  if (!tokens || !window) return ''
  return `${fmtTokens(tokens)} / ${fmtTokens(window)} (${((tokens / window) * 100).toFixed(1)}%)`
}

// -- diff preview of edit tool calls ---------------------------------------------

// 行级 LCS 在 diff.js：改动抽屉与这里的预览共用一份（spec 0113 review）。
import { lineDiff } from './diff.js'
export { lineDiff }

/** The editable items of an `edit` tool call: { path, items: [{ oldText, newText }] },
    or null when the call is not an edit or its arguments carry none. Parsing only:
    the line diff itself is left to editDiff, which runs when the modal opens
    (ADR 0048). Tolerates the legacy shapes the tool itself accepts (edits as a
    JSON string, or top-level oldText/newText). */
function editArgs(call) {
  if (!call || call.name !== 'edit') return null
  let obj
  try { obj = JSON.parse(call.arguments) } catch { return null }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null
  let edits = obj.edits
  if (typeof edits === 'string') {
    try { edits = JSON.parse(edits) } catch { edits = null }
  }
  if (!Array.isArray(edits) && obj.oldText != null && obj.newText != null) edits = [{ oldText: obj.oldText, newText: obj.newText }]
  if (!Array.isArray(edits)) return null
  const items = edits.filter((e) => e && typeof e.oldText === 'string' && typeof e.newText === 'string')
  if (!items.length) return null
  return { path: typeof obj.path === 'string' ? obj.path : '', items }
}

/** The arguments of a `write` tool call: { path, content }, or null when the call
    is not a write or carries no content. */
function writeArgs(call) {
  if (!call || call.name !== 'write') return null
  let obj
  try { obj = JSON.parse(call.arguments) } catch { return null }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null
  if (typeof obj.content !== 'string') return null
  return { path: typeof obj.path === 'string' ? obj.path : '', content: obj.content }
}

/** Whether an edit/write tool call has something to preview: decides whether the
    trace shows its diff/add button, without computing the diff (ADR 0048). */
export function hasDiff(call) {
  return !!(editArgs(call) || writeArgs(call))
}

/** The diff preview data of an `edit` tool call: { path, edits: [{ old, new, lines }] },
    or null when the call is not an edit or its arguments carry no editable items. */
export function editDiff(call) {
  const a = editArgs(call)
  if (!a) return null
  return {
    path: a.path,
    edits: a.items.map((e) => ({ old: e.oldText, new: e.newText, lines: lineDiff(e.oldText, e.newText) })),
  }
}

/** The preview data of a `write` tool call: { path, edits: [{ old, new, lines }] },
    or null when the call is not a write or its arguments carry no content. A write
    replaces the whole file, so every line shows as an addition. */
export function writeDiff(call) {
  const a = writeArgs(call)
  if (!a) return null
  const lines = a.content.replace(/\n$/, '').split('\n').map((text) => ({ sign: '+', text }))
  return { path: a.path, edits: [{ old: '', new: a.content, lines }] }
}

/** The preview of an edit or write tool call, computed when its modal opens. */
export function callDiff(call) {
  return editDiff(call) || writeDiff(call)
}

/** The starting line numbers an edit tool result reports, taken from the tail of
    its success message — "…replaced 2 block(s) in a.py (lines 3, 10)." — in the
    order of the edits array. Null when there is no result yet or it says nothing
    (an older service, or a failed call): the modal then simply shows no numbers. */
export function editStartLines(output) {
  if (typeof output !== 'string') return null
  const m = /\((?:lines? )([\d,\s]+)\)\.$/.exec(output)
  if (!m) return null
  const nums = m[1].split(',').map((x) => parseInt(x, 10))
  return nums.length && nums.every(Number.isFinite) ? nums : null
}

/** HTML of a lineDiff result for v-html: one span per line, removed and added
    lines coloured. With a starting line number, each row gets two gutter
    numbers — the line in the old file and in the new one (a removed row fills
    only the first, an added row only the second, a context row both; pass
    separate old/new starts for a unified diff's hunks). Everything is escaped,
    so the content is inert. */
export function diffHtml(lines, oldStart, newStart = oldStart) {
  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  const row = (cls, mark, text, old, cur) => {
    const nos = oldStart == null ? '' : `<span class="no">${old}</span><span class="no">${cur}</span>`
    return `<span class="ln${cls}">${nos}${mark} ${esc(text)}</span>`
  }
  let oldN = oldStart, newN = newStart
  return lines.map((l) => {
    const cls = l.sign === '-' ? ' del' : l.sign === '+' ? ' add' : ''
    const mark = l.sign === ' ' ? ' ' : l.sign
    const old = l.sign === '+' ? '' : String(oldN++)
    const cur = l.sign === '-' ? '' : String(newN++)
    return row(cls, mark, l.text, old, cur)
  }).join('')
}

// Prompt sections (PromptSections.vue) as one plain text, for the clipboard.
export function promptSectionsText(sections) {
  return sections
    .map((s) => `# ${s.title}\n\n` + s.blocks.map((b) => (b.note ? `(${b.note})\n` : '') + b.text).join('\n\n'))
    .join('\n\n')
}

/** What a turn shows as the user's side: the message, or the command of a compaction turn. */
export const turnText = (task) => (task.mode === 'compact' ? `/compact ${task.instruction}`.trim() : task.instruction)
