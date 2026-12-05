// The reply bubbles' right-click menu (ADR 0056): with text selected inside the
// bubble the browser's own menu is left alone; otherwise ours opens.
import test from 'node:test'
import assert from 'node:assert/strict'
import { copyMenu, onReplyMenu, selectionIn, shownText } from '../src/copyMenu.js'

const bubble = { id: 'bubble' }
const sel = (text, hits) => ({
  isCollapsed: !text, rangeCount: text ? 1 : 0, toString: () => text,
  getRangeAt: () => ({ intersectsNode: (el) => hits.includes(el) }),
})

test('a selection counts only when it is inside the bubble and not blank', () => {
  assert.equal(selectionIn(bubble, sel('some words', [bubble])), true)
  assert.equal(selectionIn(bubble, sel('some words', [])), false) // selected elsewhere on the page
  assert.equal(selectionIn(bubble, sel('', [bubble])), false)
  assert.equal(selectionIn(bubble, sel('   ', [bubble])), false)
})

test('no selection: our menu opens where the click was and reads the text later', () => {
  globalThis.window = { getSelection: () => sel('', []) }
  let prevented = false
  let text = 'partial'
  onReplyMenu({ currentTarget: bubble, clientX: 10, clientY: 20, preventDefault: () => { prevented = true } }, () => text)
  assert.equal(prevented, true)
  assert.equal(copyMenu.open, true)
  assert.deepEqual([copyMenu.x, copyMenu.y], [10, 20])
  text = 'partial and more' // a reply still streaming: copied as it is when the item is clicked
  assert.equal(copyMenu.get(), 'partial and more')
  assert.equal(copyMenu.el, bubble) // its shown text is read from the bubble itself
})

test('the shown text is the rendered part, without the streaming cursor', () => {
  const md = { innerText: '标题\n\n\n\n第一点\ncode\n' }
  const el = { querySelector: (q) => (q === '.md' ? md : null), innerText: '标题\n\n第一点\ncode\n▍' }
  assert.equal(shownText(el), '标题\n\n第一点\ncode')
  assert.equal(shownText(null), '')
})

test('text selected in the bubble: the browser menu is left alone', () => {
  copyMenu.open = false
  globalThis.window = { getSelection: () => sel('chosen', [bubble]) }
  let prevented = false
  onReplyMenu({ currentTarget: bubble, clientX: 1, clientY: 1, preventDefault: () => { prevented = true } }, () => 'x')
  assert.equal(prevented, false)
  assert.equal(copyMenu.open, false)
})
