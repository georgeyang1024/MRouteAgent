// The panel's one confirmation dialog (ADR 0089): it replaces window.confirm(),
// whose native box matches neither the panel's cards nor its buttons and draws
// above an already open dialog. The state lives here instead of in a parent, so
// a call site only needs `if (!(await askConfirm({...}))) return`; the single
// ConfirmDialog mounted in App.vue draws whoever asked last.
import { reactive } from 'vue'

export const confirmState = reactive({
  open: false, tone: 'warn', title: '', message: '', confirmText: '', resolve: null,
})

// tone: 'danger' (red — what it deletes cannot come back) or 'warn' (yellow — a
// reminder whose cost is small or can be undone). The title and the confirm
// button's label fall back to the tone's defaults (see ConfirmDialog.vue).
export function askConfirm({ tone = 'warn', title = '', message = '', confirmText = '' } = {}) {
  // One at a time: a question asked while another is open wins, and the old one
  // answers itself with a no.
  if (confirmState.open) settleConfirm(false)
  return new Promise((resolve) => {
    Object.assign(confirmState, { open: true, tone, title, message, confirmText, resolve })
  })
}

// Answers the open question: true from the confirm button, false from 取消, Esc
// and the mask. Doing nothing when nothing is open keeps it safe to call.
export function settleConfirm(ok) {
  const { resolve } = confirmState
  Object.assign(confirmState, { open: false, title: '', message: '', confirmText: '', resolve: null })
  resolve?.(!!ok)
}