// 模型路径显示口径（2026-12-27）：开始模型 → 轮换 N 次 → 最终模型
import test from 'node:test'
import assert from 'node:assert/strict'

import { modelPath, modelPathText, modelsLabel } from '../src/modelPath.js'

const zh = (n) => `轮换 ${n} 次`

test('a single model is shown as is', () => {
  assert.equal(modelPathText(modelPath(['GLM-5']), zh), 'GLM-5')
  assert.deepEqual(modelPath(['GLM-5']), { start: 'GLM-5', end: 'GLM-5', switches: 0, all: 'GLM-5' })
})

test('several models collapse to start → switches → end', () => {
  const p = modelPath(['a', 'b', 'c', 'd', 'e'])
  assert.deepEqual(p, { start: 'a', end: 'e', switches: 4, all: 'a → b → c → d → e' })
  assert.equal(modelPathText(p, zh), 'a → 轮换 4 次 → e')
  assert.equal(modelsLabel(['a', 'b', 'c'], null, zh), 'a → 轮换 2 次 → c')
})

test('a single switch (two models) shows start → end without the count', () => {
  const p = modelPath(['a', 'b'])
  assert.deepEqual(p, { start: 'a', end: 'b', switches: 1, all: 'a → b' })
  assert.equal(modelPathText(p, zh), 'a → b')
  assert.equal(modelsLabel(['a', 'b'], null, zh), 'a → b')
  assert.equal(modelsLabel(['a', 'b'], 1, zh), 'a → b')
  // two or more switches bring the count back
  assert.equal(modelsLabel(['a', 'b'], 2, zh), 'a → 轮换 2 次 → b')
  assert.equal(modelPathText(modelPath(['a', 'b'], 2), zh), 'a → 轮换 2 次 → b')
})

test('an explicit switch count (trace failovers) wins over the model count', () => {
  assert.equal(modelPath(['a', 'b'], 3).switches, 3)
  assert.equal(modelPath(['a', 'b'], 0).switches, 1)
  assert.equal(modelPathText(modelPath(['a', 'b'], 3), zh), 'a → 轮换 3 次 → b')
})

test('empty or bad input gives nothing to display', () => {
  assert.equal(modelPath([]), null)
  assert.equal(modelPath(null), null)
  assert.equal(modelPath([null, 42, '']), null)
  assert.equal(modelPathText(null, zh), '')
  assert.equal(modelsLabel(undefined, null, zh), '')
})
