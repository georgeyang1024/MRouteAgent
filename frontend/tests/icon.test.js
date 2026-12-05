// 文件说明：node --test 检查网页面板的图标与桌面版图标是同一个文件，
// 防止只换了其中一边。图标的权威来源是 desktop/assets/mrouteagent.png。
// 时间：2026-11-20
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (path) => readFileSync(new URL(path, import.meta.url))

test('the panel icon is the desktop icon', () => {
  // 两边逐字节一致；换图标时两处一起换
  assert.ok(read('../src/assets/mrouteagent.png').equals(read('../../desktop/assets/mrouteagent.png')))
})

test('index.html links the icon', () => {
  assert.match(read('../index.html').toString(), /<link rel="icon" type="image\/png" href="\/src\/assets\/mrouteagent\.png"/)
})
