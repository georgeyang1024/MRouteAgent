// 模型切换折叠条（util.js::modelSwitchSummary）：轮换 ≥2 次写明次数，
// 轮换 1 次只显示 开始 → 最终（2026-12-27 口径）。
import test from 'node:test'
import assert from 'node:assert/strict'

import { lang } from '../src/i18n.js'
import { modelSwitchCount, modelSwitchSummary } from '../src/util.js'

const chain = (n) => [
  { type: 'model_selected', data: { model: 'a' } },
  ...Array.from({ length: n }, (_, i) => ({ type: 'failover', data: { from: `m${i}`, to: `m${i + 1}` } })),
]

test('a single model switch is folded to start → end without a count', () => {
  lang.value = 'zh'
  assert.equal(modelSwitchCount(chain(1)), 1)
  assert.equal(modelSwitchSummary(chain(1)), '模型切换：a → m1')
  lang.value = 'en'
  assert.equal(modelSwitchSummary(chain(1)), 'Model switch: a → m1')
})

test('two or more switches carry the count', () => {
  lang.value = 'zh'
  assert.equal(modelSwitchCount(chain(2)), 2)
  assert.equal(modelSwitchSummary(chain(2)), '模型切换：a → 轮换 2 次 → m2')
  assert.equal(modelSwitchSummary(chain(4)), '模型切换：a → 轮换 4 次 → m4')
  lang.value = 'en'
  assert.equal(modelSwitchSummary(chain(2)), 'Model switch: a → 2 failovers → m2')
})

test('a retry of the same model is not a switch', () => {
  lang.value = 'zh'
  const evs = [{ type: 'model_selected', data: { model: 'a' } }, { type: 'retry', data: { model: 'a' } }]
  assert.equal(modelSwitchCount(evs), 0)
  assert.equal(modelSwitchSummary(evs), '模型重试：a')
})
