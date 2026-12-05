// The rows a turn shows, from its stored trace events: each model call with its
// tool calls (a tool's result joined to its call), and the other events as they
// come; status events are left out. Shared by the chat and the read-only
// integration viewer (ADR 0057).
import { hasDiff } from './util'

export function buildRows(evs) {
  const rows = []
  const pending = new Map()
  for (const ev of evs) {
    if (ev.type === 'llm_call') {
      const calls = ev.data.tool_calls.map((c) => ({ ...c, result: null, hasDiff: hasDiff(c) }))
      for (const c of calls) pending.set(c.id, c)
      rows.push({ ...ev, calls })
    } else if (ev.type === 'tool_result') {
      const call = pending.get(ev.data.id)
      if (call) {
        call.result = ev.data
        pending.delete(ev.data.id)
      }
    } else if (ev.type !== 'status') {
      rows.push(ev)
    }
  }
  return rows
}

/** The tool call with this id among a turn's rows, or null: the diff modal is held
    by the call's id, so a result that arrives while it is open fills in its line numbers. */
export function findCall(rows, id) {
  for (const row of rows) if (row.calls) for (const c of row.calls) if (c.id === id) return c
  return null
}
