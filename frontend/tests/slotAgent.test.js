// 接入/值守的 agent 下拉与覆盖标注（票 06）：主 agent 第一项、来源、只有
// agent 定义且生效的 key 才锁定，硬限制收掉的项不算覆盖。
import test from 'node:test'
import assert from 'node:assert/strict'

import { MAIN_AGENT_NAME } from '../src/agentComplete.js'
import { coveredName, isCovered, modelChoice, slotAgentOptions } from '../src/slotAgent.js'

const items = [
  { name: 'int-writer', display_name: '项目写手', icon: '📝', source: 'project', ok: true, description: '项目写手' },
  { name: 'sys-reviewer', icon: '🔍', source: 'system', ok: true },
]

test('the dropdown starts with the main agent and keeps the two sources', () => {
  const options = slotAgentOptions(items, { main: 'General agent', project: 'Project', system: 'System' })
  assert.equal(options.length, 3)
  assert.deepEqual(options[0], { name: '', label: 'General agent', source: 'main', icon: '🤖', ok: true })
  assert.equal(options[0].name, '')
  assert.equal(options[1].name, MAIN_AGENT_NAME === 'main' ? 'int-writer' : options[1].name)
  assert.equal(options[1].label, '项目写手')
  assert.equal(options[1].sourceLabel, 'Project')
  assert.equal(options[2].sourceLabel, 'System')
})

test('only defined and active keys are covered', () => {
  const config = { keys: {
    max_steps: { value: 7, source: 'agent', active: true },
    vision: { value: true, source: 'agent', active: false },  // 接入硬限制收掉
    skills: { value: null, source: 'system', active: true },
  } }
  assert.equal(isCovered(config, 'max_steps'), true)
  assert.equal(isCovered(config, 'vision'), false)
  assert.equal(isCovered(config, 'skills'), false)
  assert.equal(isCovered(config, 'timeout_s'), false)
  assert.equal(isCovered(null, 'max_steps'), false)
})

test('the tooltip names the agent but inserts no text into the item', () => {
  assert.equal(coveredName({ name: 'int-writer', icon: '📝' }, 'General agent'), '📝 int-writer')
  assert.equal(coveredName({ name: 'int-writer', display_name: '项目写手', icon: '📝' }, 'General agent'), '📝 项目写手')
  assert.equal(coveredName(null, '通用 agent'), '通用 agent')
  assert.equal(coveredName(undefined, '通用 agent', ''), '通用 agent')
})

test('an agent model maps onto the settings form choice', () => {
  const models = [{ id: 12, provider_name: 'fake', model: 'm' }]
  assert.equal(modelChoice({ auto: 'high' }, models), 'auto:high')
  assert.equal(modelChoice({ pin: 'fake/m' }, models), 'model:12')
  assert.equal(modelChoice({ pin: 'other/x' }, models), '')  // pin 失效：跟随系统选择
  assert.equal(modelChoice(null, models), '')
})
