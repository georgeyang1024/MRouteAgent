// The right-click menu on the model's reply bubbles (ADR 0056): copy the
// bubble's text as shown, or its Markdown source. A bubble is a component deep
// inside a turn, so the menu is one shared state that the chat page draws once
// (CopyMenu.vue).
import { markRaw, reactive } from 'vue'

// open: the menu is shown at (x, y); get: reads the bubble's Markdown when the
// item is clicked, so a reply still streaming copies what has arrived by then;
// el: the bubble, whose rendered text is read the same way.
// tip: '' | 'copied' | 'failed', the note shown briefly where the menu was.
export const copyMenu = reactive({ open: false, x: 0, y: 0, get: null, el: null, tip: '' })

// Text selected inside the bubble: the browser's own menu copies the selection,
// so the event is left alone.
export function selectionIn(el, sel) {
  if (!el || !sel || sel.isCollapsed || !sel.rangeCount || !String(sel).trim()) return false
  return sel.getRangeAt(0).intersectsNode(el)
}

export function onReplyMenu(e, get) {
  if (selectionIn(e.currentTarget, window.getSelection?.())) return
  e.preventDefault()
  Object.assign(copyMenu, { open: true, x: e.clientX, y: e.clientY, get, el: markRaw(e.currentTarget), tip: '' })
}

// The bubble's text as shown: the rendered Markdown without its marks, as
// selecting it all and copying would give. Only the rendered part, not the
// cursor a streaming reply carries after it.
export function shownText(el) {
  const md = el?.querySelector?.('.md') || el
  return (md?.innerText ?? md?.textContent ?? '').replace(/\n{3,}/g, '\n\n').trim()
}
