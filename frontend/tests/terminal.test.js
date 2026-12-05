import { test } from 'node:test'
import assert from 'node:assert/strict'
import { closeIsFinal, isDark, keyAction, retryDelay, socketUrl, terminalTheme } from '../src/terminal.js'

test('the socket sits next to the page, wss on https', () => {
  assert.equal(socketUrl({ protocol: 'http:', host: '127.0.0.1:8730' }), 'ws://127.0.0.1:8730/api/terminal')
  assert.equal(socketUrl({ protocol: 'https:', host: 'box:443' }), 'wss://box:443/api/terminal')
})

test('a wrong token or a lost terminal ends the reconnecting', () => {
  assert.equal(closeIsFinal(4401), true)
  assert.equal(closeIsFinal(4403), true)
  assert.equal(closeIsFinal(1006), false)
  assert.equal(closeIsFinal(1001), false)
})

test('reconnects back off to ten seconds', () => {
  assert.deepEqual([0, 1, 2, 3, 4, 9].map(retryDelay), [1000, 2000, 4000, 8000, 10000, 10000])
})

test('colours follow the panel theme, with readable ANSI colours on light', () => {
  const light = { '--panel': '#ffffff', '--text': '#1c2430', '--accent': '#2f6fde' }
  const dark = { '--panel': '#1c2027', '--text': '#e3e7ec', '--accent': '#5b93f5' }
  assert.equal(isDark('#ffffff'), false)
  assert.equal(isDark('#1c2027'), true)
  const l = terminalTheme((name) => light[name] || '')
  assert.equal(l.background, '#ffffff')
  assert.equal(l.foreground, '#1c2430')
  assert.equal(l.selectionBackground, '#2f6fde59')
  assert.equal(l.yellow, '#8a6d00') // xterm's own yellow vanishes on white
  const d = terminalTheme((name) => dark[name] || '')
  assert.equal(d.background, '#1c2027')
  assert.equal(d.yellow, undefined) // xterm's defaults suit a dark background
  assert.equal(terminalTheme(() => '').background, '#ffffff')
})

test('Ctrl+C copies only with a selection, Ctrl+V pastes', () => {
  const key = (k, extra = {}) => ({ type: 'keydown', key: k, ctrlKey: true, shiftKey: false, altKey: false, metaKey: false, ...extra })
  assert.equal(keyAction(key('c'), true), 'copy')
  assert.equal(keyAction(key('c'), false), null) // an interrupt for the shell
  assert.equal(keyAction(key('C', { shiftKey: true }), false), 'copy')
  assert.equal(keyAction(key('v'), false), 'paste')
  assert.equal(keyAction(key('V', { shiftKey: true }), false), 'paste')
  assert.equal(keyAction(key('d'), true), null)
  assert.equal(keyAction(key('c', { type: 'keyup' }), true), null)
  assert.equal(keyAction(key('c', { altKey: true }), true), null)
  assert.equal(keyAction({ type: 'keydown', key: 'c', ctrlKey: false }, true), null)
})
