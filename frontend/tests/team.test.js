// agent 团队建群与群视图（票 02）：下拉首项、建群请求体、列表合并、时间线增量与气泡行。
import test from 'node:test'
import assert from 'node:assert/strict'

import { MAIN_AGENT_NAME } from '../src/agentComplete.js'
import { isTeamChoice, isTeamSession, mergeSessions, mergeTeamMessages, teamAfter,
  teamCreateBody, teamOptions, teamRows, TEAM_VALUE } from '../src/team.js'

const agents = [
  { name: MAIN_AGENT_NAME, label: 'General agent', icon: '🤖' },
  { name: 'writer', label: 'writer', icon: '📝' },
]

test('the new-chat dropdown starts with the team, then general and every agent', () => {
  const options = teamOptions(agents, '👥 agent团队')
  assert.equal(options[0].name, TEAM_VALUE)
  assert.equal(options[0].label, '👥 agent团队')
  assert.equal(options[0].icon, '') // label 已带 👥，弹窗拼 icon+label 时不会重复
  assert.deepEqual(options.slice(1), agents)
  assert.equal(isTeamChoice(options[0].name), true)
  assert.equal(isTeamChoice(''), false)
  assert.equal(isTeamChoice('writer'), false)
})

test('teamCreateBody sends team:true, removes agent and keeps model/switches/limits', () => {
  const base = { cwd: '/repo', title: 'x', agent: TEAM_VALUE, auto_order: 'high',
    memory: false, max_steps: 12, compaction_threshold: 0.7, timeout_s: 90 }
  assert.deepEqual(teamCreateBody(base, true), {
    cwd: '/repo', title: 'x', auto_order: 'high', memory: false,
    max_steps: 12, compaction_threshold: 0.7, timeout_s: 90, team: true,
  })
  // 普通会话的请求体不动，也没有 team 字段
  const ordinary = { cwd: '/repo', agent: 'writer' }
  assert.deepEqual(teamCreateBody(ordinary, false), ordinary)
})

test('a group container is a team session and belongs in the session list', () => {
  assert.equal(isTeamSession({ source: 'team', id: 'g' }), true)
  assert.equal(isTeamSession({ source: 'chat', id: 's' }), false)
  assert.equal(isTeamSession(null), false)
  const merged = mergeSessions(
    [{ id: 'chat', updated_at: 10 }, { id: 'old', updated_at: 5 }],
    [{ id: 'team', updated_at: 20 }],
  )
  assert.deepEqual(merged.map((s) => s.id), ['team', 'chat', 'old'])
  assert.deepEqual(mergeSessions(null, null), [])
})

test('teamAfter and mergeTeamMessages keep one copy of each increment, in id order', () => {
  const first = [{ id: 1, kind: 'user', text: 'a' }, { id: 3, kind: 'reply', text: 'c' }]
  assert.equal(teamAfter(first), 3)
  assert.equal(teamAfter([]), 0)
  assert.deepEqual(
    mergeTeamMessages(first, [{ id: 4, kind: 'user', text: 'd' }, { id: 3, kind: 'reply', text: 'c' }])
      .map((x) => x.id),
    [1, 3, 4],
  )
  // 后到的同一条会覆盖旧值（例如群里补写了内容）
  assert.equal(mergeTeamMessages(first, [{ id: 3, kind: 'reply', text: 'new' }])[1].text, 'new')
})

test('teamRows names general and member replies, and leaves user messages unnamed', () => {
  const rows = teamRows([
    { id: 1, kind: 'user', speaker: '', text: '@writer hi' },
    { id: 2, kind: 'reply', speaker: 'writer', text: 'done', task_id: 'rcpt_1' },
    { id: 3, kind: 'reply', speaker: '', text: 'general done' },
    { id: 4, kind: 'notice', text: 'a notice' },
  ], [
    { agent: '', name: '👥 agent团队', icon: '🤖' },
    { agent: 'writer', name: '📝 writer', icon: '📝' },
  ], { general: '通用 agent' })
  assert.deepEqual(rows.map((r) => r.name), ['', '📝 writer', '通用 agent', ''])
  assert.equal(rows[1].icon, '📝')
  assert.equal(rows[1].task_id, 'rcpt_1')
  assert.equal(rows[2].icon, '🤖')
  // 成员列表还没到时 speaker 原文兜底，而不是空名
  assert.equal(teamRows([{ id: 1, kind: 'reply', speaker: 'writer', text: 'x' }], [], {})[0].name, 'writer')
})
