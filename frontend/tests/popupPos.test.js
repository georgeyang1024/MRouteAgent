// node --test: 胶囊弹层的固定定位（ADR 0116 §6，2026-12-11 补），不依赖浏览器。
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { placePopup } from '../src/popupPos.js'

const VP = { left: 0, top: 0, width: 1280, height: 800 }

test('default: above the anchor, left-aligned with it, caret at the chip center', () => {
  const pos = placePopup({ left: 200, top: 700, width: 120, height: 30 }, { width: 340, height: 300 }, VP)
  assert.equal(pos.placement, 'top')
  assert.equal(pos.left, 200)
  assert.equal(pos.top, 700 - 8 - 300) // anchor.top - gap - popup.height
  assert.equal(pos.caret, Math.round(200 + 60 - 200)) // chip center minus popup left
})

test('flips below when the popup does not fit above and fits below', () => {
  const pos = placePopup({ left: 200, top: 200, width: 120, height: 30 }, { width: 340, height: 300 }, VP)
  assert.equal(pos.placement, 'bottom')
  assert.equal(pos.top, 200 + 30 + 8)
})

test('clamps horizontally when the anchor sits near the left edge', () => {
  const pos = placePopup({ left: 2, top: 400, width: 120, height: 30 }, { width: 340, height: 300 }, VP)
  assert.equal(pos.left, 8) // viewport margin
  assert.ok(pos.caret > 8) // the caret still points at the chip, but stays inside
})

test('clamps when the anchor is near the right edge', () => {
  const pos = placePopup({ left: 1100, top: 400, width: 120, height: 30 }, { width: 340, height: 300 }, VP)
  assert.equal(pos.left, 1280 - 8 - 340)
  assert.ok(pos.caret < 340 - 8)
})

test('neither side fits: keep the side with more room, clamped into the viewport', () => {
  // anchor near the top: above has less room than below, so it flips below even though below is too short
  const pos = placePopup({ left: 100, top: 100, width: 120, height: 30 }, { width: 340, height: 700 }, VP)
  assert.equal(pos.placement, 'bottom')
  assert.equal(pos.top, 800 - 8 - 700) // pressed back into the viewport
})
