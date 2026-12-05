// askConfirm (ADR 0089): the shared confirmation dialog answers true only for
// the confirm button, false for 取消 / Esc / the mask, and a question asked
// while one is open supersedes it.
import test from 'node:test'
import assert from 'node:assert/strict'
import { askConfirm, confirmState, settleConfirm } from '../src/confirm.js'

test('the confirm button answers yes, and the dialog closes', async () => {
  const p = askConfirm({ tone: 'danger', message: 'Delete "x"?' })
  assert.equal(confirmState.open, true)
  assert.equal(confirmState.tone, 'danger')
  assert.equal(confirmState.message, 'Delete "x"?')
  settleConfirm(true)
  assert.equal(await p, true)
  assert.equal(confirmState.open, false)
  assert.equal(confirmState.resolve, null)
})

test('cancel, Esc and the mask all answer no', async () => {
  for (const answer of [false, undefined]) {
    const p = askConfirm({ tone: 'warn', message: 'Cancel this event?' })
    settleConfirm(answer)
    assert.equal(await p, false)
  }
})

test('the tone defaults to warn and the question is cleared afterwards', async () => {
  const p = askConfirm({ message: 'q' })
  assert.equal(confirmState.tone, 'warn')
  settleConfirm(true)
  await p
  assert.deepEqual(
    { open: confirmState.open, title: confirmState.title, message: confirmState.message },
    { open: false, title: '', message: '' },
  )
})

test('a second question supersedes the open one', async () => {
  const first = askConfirm({ message: 'first' })
  const second = askConfirm({ message: 'second', tone: 'danger' })
  assert.equal(await first, false) // the first is answered no, not left hanging
  assert.equal(confirmState.message, 'second')
  assert.equal(confirmState.tone, 'danger')
  settleConfirm(true)
  assert.equal(await second, true)
})

test('settling nothing open is harmless', () => {
  settleConfirm(true)
  assert.equal(confirmState.open, false)
})