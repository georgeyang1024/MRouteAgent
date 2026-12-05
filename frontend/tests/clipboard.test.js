// copyText (ADR 0056): the modern clipboard where the page is a secure context,
// the old execCommand way where it is not (the panel over plain http on the LAN)
// or where the modern call is refused.
import test from 'node:test'
import assert from 'node:assert/strict'
import { copyText } from '../src/clipboard.js'

function fakeDocument(commandResult = true) {
  const appended = []
  const doc = {
    copied: null,
    activeElement: null,
    body: {
      appendChild: (el) => appended.push(el),
      removeChild: (el) => appended.splice(appended.indexOf(el), 1),
    },
    createElement: () => ({ style: {}, value: '', setAttribute() {}, focus() {}, select() {} }),
    execCommand(name) {
      if (name === 'copy') doc.copied = appended[appended.length - 1]?.value ?? null
      return commandResult
    },
    appended,
  }
  return doc
}

test('the modern clipboard on a secure page', async () => {
  let written = null
  const doc = fakeDocument()
  const env = { isSecureContext: true, navigator: { clipboard: { writeText: async (s) => { written = s } } }, document: doc }
  assert.equal(await copyText('# 标题\n\n- a', env), true)
  assert.equal(written, '# 标题\n\n- a')
  assert.equal(doc.copied, null) // the old way was not needed
})

test('plain http has no navigator.clipboard: the old way copies', async () => {
  const doc = fakeDocument()
  const env = { isSecureContext: false, navigator: {}, document: doc }
  assert.equal(await copyText('**bold**', env), true)
  assert.equal(doc.copied, '**bold**')
  assert.equal(doc.appended.length, 0) // the helper textarea is gone again
})

test('a refused modern call falls back, and a failed copy says so', async () => {
  const doc = fakeDocument()
  const env = { isSecureContext: true, navigator: { clipboard: { writeText: async () => { throw new Error('denied') } } }, document: doc }
  assert.equal(await copyText('x', env), true)
  assert.equal(doc.copied, 'x')
  const none = { isSecureContext: false, navigator: {}, document: fakeDocument(false) }
  assert.equal(await copyText('y', none), false)
})
