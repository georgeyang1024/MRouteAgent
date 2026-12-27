// agent 团队建群与群视图（票 02）：下拉首项、建群请求体、列表合并、时间线增量与气泡行。
import test from 'node:test'
import assert from 'node:assert/strict'

import { MAIN_AGENT_NAME } from '../src/agentComplete.js'
import { emptyTeamStreamState, hasUsableAgent, isTeamChoice, isTeamSession, memberTimeline, mentionList, mentionLookup, mentionText, mergeSessions, mergeTeamMessages, mergedEntries, teamAfter,
  teamCreateBody, teamMemberEntries, teamMemberSession, teamOptions, teamQueueView, teamRows, teamRunByMessage,
  teamRunTailText, teamRunThinkingText, teamRunningMembers, teamStreamApply, teamSummaryView, teamTaskMessageId,
  teamTracePaths, teamTraceResult, teamTraceView, TEAM_VALUE } from '../src/team.js'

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

test('the team entry is left out when the folder has no usable custom agent (ADR 0139)', () => {
  assert.deepEqual(teamOptions(agents, '👥 agent团队', false), agents)
  assert.equal(teamOptions(agents, '👥 agent团队', true)[0].name, TEAM_VALUE)
  assert.equal(teamOptions([], 'x', false).length, 0)
  assert.equal(teamOptions([], 'x')[0].name, TEAM_VALUE) // 缺省仍插，旧调用兼容
  // 有可用自定义 agent：至少一条 ok===true（坏 YAML 的 ok=false 不算）
  assert.equal(hasUsableAgent([{ name: 'bad', ok: false }, { name: 'good', ok: true }]), true)
  assert.equal(hasUsableAgent([{ name: 'bad', ok: false }]), false)
  assert.equal(hasUsableAgent([]), false)
  assert.equal(hasUsableAgent(null), false)
  assert.equal(hasUsableAgent([null, {}, { ok: 'true' }]), false)
})

test('merged turn entries are validated and sorted by index (ADR 0138)', () => {
  const ok = (i, text, caller = 'panel') => ({ index: i, id: 'rcpt_' + i, caller, created_at: 1000 + i, text })
  const task = { merged_from: [ok(2, 'second', 'schedule'), ok(1, 'first')] }
  assert.deepEqual(mergedEntries(task).map((e) => [e.index, e.text]), [[1, 'first'], [2, 'second']])
  // 缺字段、空文本、非正整数 index、类型不对：整体回退（null）
  for (const bad of [undefined, [], 'x', [null], [ok(0, 't')], [ok(1.5, 't')], [ok(1, '')], [{ ...ok(1, 't'), caller: undefined }],
    [{ ...ok(1, 't'), id: '' }], [{ ...ok(1, 't'), created_at: 'x' }], [{ ...ok(1, 't'), text: 1 }]]) {
    assert.equal(mergedEntries({ merged_from: bad }), null, JSON.stringify(bad))
  }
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

test('the team module exposes the mention list: general plus the cached members', () => {
  const list = mentionList([
    { agent: '', name: '', status: 'ok' },
    { agent: 'a1', name: 'a1', icon: '🔧', status: 'ok' },
  ], { general: '通用 agent' })
  assert.deepEqual(list.map((x) => x.name), ['main', 'a1'])
  assert.equal(list[0].label, '通用 agent')
  assert.equal(list[1].icon, '🔧')
  assert.equal(list[1].disabled, false)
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
  // 错误气泡落在出错成员的位置：通用成员的错误也署名通用 agent
  assert.deepEqual(rows.map((r) => r.name), ['', '📝 writer', '通用 agent', '通用 agent'])
  assert.equal(rows[1].icon, '📝')
  assert.equal(rows[1].task_id, 'rcpt_1')
  assert.equal(rows[2].icon, '🤖')
  // 成员列表还没到时 speaker 原文兜底，而不是空名
  assert.equal(teamRows([{ id: 1, kind: 'reply', speaker: 'writer', text: 'x' }], [], {})[0].name, 'writer')
  // 点名成员的错误气泡显示该成员的名字
  assert.equal(teamRows([{ id: 5, kind: 'notice', speaker: 'writer', text: 'boom' }], [
    { agent: 'writer', name: '📝 writer', icon: '📝' },
  ], { general: '通用 agent' })[0].name, '📝 writer')
})

test('a reply bubble carries one meta line (duration, model, tools) from its task row', () => {
  const reply = (task) => teamRows([{ id: 5, kind: 'reply', speaker: '', text: 'x', task }], [], [])[0]
  assert.deepEqual(reply({ started_at: 100, finished_at: 103.5, models: '["fake/m"]', tool_calls: 2 }).meta,
    { seconds: 3.5, model: { start: 'fake/m', end: 'fake/m', switches: 0, all: 'fake/m' }, tools: 2 })
  // 轮次没跑完或已被清理：没有这一行，不编数字
  assert.equal(reply(null).meta, null)
  assert.equal(reply({ started_at: 100, finished_at: null, models: '[]', tool_calls: 0 }).meta, null)
  // 错误气泡不带这一行；模型标签是坏 JSON 时只丢模型那一项
  const notice = teamRows([{ id: 6, kind: 'notice', speaker: '', text: 'boom',
    task: { started_at: 1, finished_at: 2, models: '[]', tool_calls: 1 } }], [], [])[0]
  assert.equal(notice.meta, null)
  assert.deepEqual(reply({ started_at: 1, finished_at: 2, models: 'oops', tool_calls: 1 }).meta,
    { seconds: 1, model: null, tools: 1 })
  // 多个模型（failover）：只显示开始模型 → 轮换 N 次 → 最终模型（2026-12-27）
  assert.deepEqual(reply({ started_at: 1, finished_at: 2, models: '["a","b","c","d","e"]', tool_calls: 0 }).meta.model,
    { start: 'a', end: 'e', switches: 4, all: 'a → b → c → d → e' })
})

test('member entries link every team member to its own chat session, in build order', () => {
  const members = [
    { session_id: 'g0', agent: '', name: '', icon: '🤖' },
    { session_id: 's1', agent: 'writer', name: '📝 writer', icon: '📝' },
    { session_id: 's2', agent: 'reviewer' }, // 没给名字和图标时兜底
    { agent: 'gone' }, // 没拉到会话 id 的不画入口
  ]
  assert.deepEqual(teamMemberEntries(members, { general: '通用 agent' }), [
    { agent: '', session_id: 'g0', name: '通用 agent', icon: '🤖', computer: null },
    { agent: 'writer', session_id: 's1', name: '📝 writer', icon: '📝', computer: null },
    { agent: 'reviewer', session_id: 's2', name: 'reviewer', icon: '🤖', computer: null },
  ])
  assert.deepEqual(teamMemberEntries(null, {}), [])
  assert.equal(teamMemberSession(members, ''), 'g0')
  assert.equal(teamMemberSession(members, 'writer'), 's1')
  assert.equal(teamMemberSession(members, 'unknown'), '')
})

test('reply and notice rows carry the speaker session, used by the Open chat links', () => {
  const members = [{ session_id: 'g0', agent: '', icon: '🤖' }, { session_id: 's1', agent: 'writer', icon: '📝' }]
  const rows = teamRows([
    { id: 1, kind: 'user', text: '@writer hi' },
    { id: 2, kind: 'reply', speaker: 'writer', text: 'done', task_id: 'rcpt_1' },
    { id: 3, kind: 'notice', speaker: '', text: 'boom', task_id: 'rcpt_2' },
    { id: 4, kind: 'notice', speaker: 'unknown', text: 'boom' },
  ], members, { general: '通用 agent' })
  assert.deepEqual(rows.map((r) => r.session_id), ['', 's1', 'g0', ''])
  // 没有成员缓存时不能给一个跳不到的链接
  assert.equal(teamRows([{ id: 5, kind: 'reply', speaker: 'writer', text: 'x' }], [], {})[0].session_id, '')
})

test('the process modal fetches one task and folds its events into one turn', () => {
  assert.deepEqual(teamTracePaths('rcpt_1'), {
    task: '/tasks/rcpt_1', events: '/tasks/rcpt_1/events',
  })
  const task = { id: 'rcpt_1', status: 'running', instruction: 'hi', result: '' }
  const events = [{ id: 1, type: 'llm_call' }, { id: 2, type: 'tool_result' }]
  const fold = (evs) => evs.slice().reverse() // 调用方注入 turnRows.js 的 buildRows
  const turn = teamTraceView(task, events, fold)
  assert.equal(turn.task, task) // 就是气泡 task_id 对应的那一轮
  assert.deepEqual(turn.rows, [events[1], events[0]])
  assert.equal(turn.running, true)
  assert.equal(teamTraceView({ ...task, status: 'succeeded' }, events, fold).running, false)
  assert.equal(teamTraceView({ ...task, status: 'cancelled' }, events, fold).running, false)
  assert.equal(teamTraceView(null, events, fold), null)
  assert.deepEqual(teamTraceView(task, null, fold).rows, [])
})

test('the modal repeats the same result as the group bubble', () => {
  assert.equal(teamTraceResult({ result: '  done\n' }, 'bubble text'), 'done')
  assert.equal(teamTraceResult({ result: '   ' }, 'bubble text '), 'bubble text')
  assert.equal(teamTraceResult(null, 'bubble text'), 'bubble text')
  assert.equal(teamTraceResult({}, ''), '')
})

test('teamStreamApply folds team messages, member states and deltas into one state', () => {
  const s0 = emptyTeamStreamState()
  const row = { id: 1, kind: 'user', speaker: '', text: 'hi' }
  const reply = { id: 2, kind: 'reply', speaker: 'writer', text: 'done' }
  const s1 = teamStreamApply(s0, { id: 1, type: 'team_message', data: row })
  const s2 = teamStreamApply(s1, { id: 2, type: 'team_message', data: reply })
  assert.deepEqual(s2.rows.map((x) => x.id), [1, 2])
  assert.equal(teamAfter(s2.rows), 2) // reconnect cursor
  // 重放/补写同一行不会画两张，内容以最后一条为准；旧状态不被改动
  const s3 = teamStreamApply(s2, { id: 2, type: 'team_message', data: { ...reply, text: 'edited' } })
  assert.deepEqual(s3.rows.map((x) => x.id), [1, 2])
  assert.equal(s3.rows[1].text, 'edited')
  assert.equal(s2.rows[1].text, 'done')
  assert.equal(s0.rows.length, 0)

  const members = [
    { session_id: 's1', agent: 'writer', task: { id: 'rcpt_1', status: 'running', queue_position: null,
      started_at: 100, created_at: 99 } },
    { session_id: 'g0', agent: '', task: null },
  ]
  const s4 = teamStreamApply(s3, { type: 'team_state', data: { members } })
  assert.deepEqual(s4.members, members)
  assert.deepEqual(s3.members, [])

  // delta 按成员会话 id 归位，content/reasoning 分开攒
  const s5 = teamStreamApply(s4, { id: null, type: 'delta', session_id: 's1', task_id: 'rcpt_1',
    data: { kind: 'content', text: 'Hel' } })
  const s6 = teamStreamApply(s5, { type: 'delta', session_id: 's1', data: { kind: 'content', text: 'lo' } })
  const s7 = teamStreamApply(s6, { type: 'delta', session_id: 's1', data: { kind: 'reasoning', text: 'think' } })
  assert.deepEqual(s7.tails.s1, { content: 'Hello', reasoning: 'think' })
  assert.deepEqual(s6.tails.s1, { content: 'Hello', reasoning: '' })
  assert.deepEqual(s4.tails, {})
  // 一轮结束/换轮时旧尾巴不留给下一轮
  assert.deepEqual(teamStreamApply(s7, { type: 'team_state', data: { members: [
    { session_id: 's1', agent: 'writer', task: null }] } }).tails, {})
  assert.deepEqual(teamStreamApply(s7, { id: 3, type: 'team_message',
    data: { id: 3, kind: 'reply', speaker: 'writer', text: 'done' } }).tails, {})
  assert.equal(teamStreamApply(s7, { type: 'delta', data: { kind: 'content', text: 'no sid' } }), s7)
  assert.deepEqual(teamStreamApply(s7, { type: 'delta', session_id: 's1',
    data: { kind: 'reset', text: '' } }).tails, {}) // 失败轮丢掉流式尾巴
  assert.equal(teamStreamApply(s7, { type: 'caught_up' }), s7)
  assert.equal(teamStreamApply(null, null).rows.length, 0)
})

test('the team summary notice reads the boundary from SSE without replaying the text', () => {
  const s0 = emptyTeamStreamState()
  assert.equal(s0.summary, null)
  assert.equal(teamSummaryView(s0.summary), null)
  assert.equal(teamSummaryView({ count: 0, through_id: 4 }), null)
  const info = { count: 2, through_id: 4, created_at: 1 }
  const s1 = teamStreamApply(s0, { type: 'team_summary', data: info })
  assert.deepEqual(s1.summary, info)
  assert.equal(s0.summary, null)
  assert.deepEqual(teamSummaryView(s1.summary), { count: 2, through_id: 4 })
  // 重连快照带着摘要；没有 summary 字段的旧快照不清掉已知摘要
  const s2 = teamStreamApply(s1, { type: 'team_state', data: { members: [], summary: info } })
  assert.deepEqual(s2.summary, info)
  assert.deepEqual(teamStreamApply(s2, { type: 'team_state', data: { members: [] } }).summary, info)
})

test('teamRunByMessage maps running messages to their runner and queued members', () => {
  const state = {
    rows: [],
    queue: [
      { id: 7, text: 'relay', mentions: ['writer', 'reviewer'], status: 'running',
        task_ids: ['rcpt_1', 'rcpt_2'] },
      { id: 9, text: 'queued one', mentions: [], status: 'queued', task_ids: ['rcpt_3'] },
    ],
    members: [
      { session_id: 'g0', agent: '', task: null },
      { session_id: 's1', agent: 'writer', task: { id: 'rcpt_1', status: 'running', started_at: 100 } },
      { session_id: 's2', agent: 'reviewer', task: { id: 'rcpt_2', status: 'queued', queue_position: 2 } },
      { session_id: 's3', agent: 'other', task: { id: 'rcpt_9', status: 'running' } }, // 别的消息的轮，不算进来
    ],
    tails: { s1: { content: 'draft', reasoning: '' } },
  }
  const members = [
    { session_id: 'g0', agent: '', icon: '🤖' },
    { session_id: 's1', agent: 'writer', name: '📝 writer', icon: '📝' },
    { session_id: 's2', agent: 'reviewer' },
  ]
  const runs = teamRunByMessage(state, members, { general: '通用 agent' })
  assert.equal(runs.size, 1) // 排队中的消息不上运行数据，它去排队卡
  const run = runs.get(7)
  assert.equal(run.runner.session_id, 's1')
  assert.equal(run.runner.name, '📝 writer')
  assert.equal(run.runner.icon, '📝')
  assert.deepEqual(run.runner.tail, { content: 'draft', reasoning: '' })
  assert.deepEqual(run.waiting.map((w) => w.name), ['reviewer']) // 缓存没给名字时退回 agent
  // 接力换人：writer 的轮结束、reviewer 开跑，runner 自然跟着切，尾巴换到新会话
  state.members[1].task.status = 'succeeded'
  state.members[2].task.status = 'running'
  const next = teamRunByMessage(state, members, { general: '通用 agent' }).get(7)
  assert.equal(next.runner.name, 'reviewer')
  assert.deepEqual(next.runner.tail, { content: '', reasoning: '' })
  // 找不到 runner（快照滞后）时仍命中该消息，runner 为空
  state.members[2].task = null
  const bare = teamRunByMessage(state, members, { general: '通用 agent' }).get(7)
  assert.equal(bare.runner, null)
  assert.deepEqual(teamRunByMessage(null), new Map())
})

test('teamRunningMembers shows running members not covered by a pending message row', () => {
  const members = [
    { session_id: 'g0', agent: '', icon: '🤖' },
    { session_id: 's1', agent: 'writer', name: '📝 writer', icon: '📝' },
    { session_id: 's2', agent: 'reviewer', name: '🔍 reviewer', icon: '🔍' },
  ]
  const state = {
    queue: [{ id: 7, status: 'running', task_ids: ['rcpt_1'] }],
    members: [
      { session_id: 's1', agent: 'writer', task: { id: 'rcpt_1', status: 'running' } }, // 已在消息行里
      { session_id: 's2', agent: 'reviewer', task: { id: 'rcpt_2', status: 'running' } }, // 成员 @ 接力触发
      { session_id: 'g0', agent: '', task: { id: 'rcpt_3', status: 'queued' } },
      { session_id: 's3', agent: 'idle', task: null },
    ],
    tails: { s2: { content: 'working', reasoning: '' } },
  }
  const runs = teamRunningMembers(state, members, { general: '通用 agent' })
  assert.equal(runs.length, 1)
  assert.equal(runs[0].session_id, 's2')
  assert.equal(runs[0].name, '🔍 reviewer')
  assert.equal(runs[0].icon, '🔍')
  assert.deepEqual(runs[0].tail, { content: 'working', reasoning: '' })
  assert.deepEqual(teamRunningMembers(null), [])
  assert.deepEqual(teamRunningMembers({ members: [{ session_id: 's1', agent: 'writer',
    task: { id: 'r', status: 'running' } }] }, []).map((x) => x.name), ['writer'])
})

test('member display_name is shown in rows, entries and queue mentions', () => {
  const members = [
    { session_id: 'g0', agent: '', icon: '🤖' },
    { session_id: 's1', agent: 'analyst', name: 'analyst', display_name: '数据分析师', icon: '📊' },
  ]
  const rows = teamRows([{ id: 1, kind: 'reply', speaker: 'analyst', text: '好了' }], members, { general: '通用' })
  assert.equal(rows[0].name, '数据分析师')
  assert.equal(rows[0].icon, '📊')
  assert.equal(teamMemberEntries(members, { general: '通用' })[1].name, '数据分析师')
  const queue = teamQueueView({ queue: [{ id: 3, text: '@analyst 来', mentions: ['analyst'], status: 'queued' }] },
    members, { general: '通用' })
  // 2026-12-27：点名标记显示 @显示名(id)，id 是 agent 名（YAML 文件名）
  assert.deepEqual(queue[0].mentions, ['数据分析师(analyst)'])
})

test('mentionText shows @display(id) and leaves out a missing display name', () => {
  assert.equal(mentionText('analyst', '数据分析师'), '数据分析师(analyst)')
  assert.equal(mentionText('writer', 'writer'), 'writer')
  assert.equal(mentionText('writer', ''), 'writer')
  assert.equal(mentionText('', '通用 agent'), '通用 agent(main)')
  assert.equal(mentionText('', ''), 'main')
})

test('mentionLookup maps @id (and legacy display names) to a clickable member entry', () => {
  const members = [
    { session_id: 'g0', agent: '', icon: '🤖' },
    { session_id: 's1', agent: 'analyst', name: 'analyst', display_name: '数据分析师', icon: '📊' },
    { session_id: 's2', agent: 'writer', name: 'writer', display_name: '码字 的', icon: '📝' },
  ]
  const map = mentionLookup(members, { general: '通用 agent' })
  assert.deepEqual(map.analyst, { agent: 'analyst', name: '数据分析师', href: '#/chat/s1' })
  assert.deepEqual(map['数据分析师'], map.analyst) // 旧消息里的中文点名也认
  assert.deepEqual(map.main, { agent: 'main', name: '通用 agent', href: '#/chat/g0' })
  assert.deepEqual(map.writer, { agent: 'writer', name: '码字 的', href: '#/chat/s2' })
  assert.equal(map['码字 的'], undefined) // 带空格的显示名不是一个 @ 词
  assert.deepEqual(mentionLookup([], { general: '通用 agent' }), {})
  assert.deepEqual(mentionLookup(null), {})
  // 成员表还没拉到时没有 href，也不该让别的名字撞掉已有的 agent 名
  assert.deepEqual(mentionLookup([{ agent: 'x' }, { agent: 'y', display_name: 'x' }]).x.agent, 'x')
})

// -- 票 06：停止与队列控制 ---------------------------------------------------

test('teamQueueView names @ mentions and keeps the pending message ids for withdraw/interject', () => {
  const members = [
    { session_id: 'g0', agent: '', icon: '🤖' },
    { session_id: 's1', agent: 'writer', name: '📝 writer', icon: '📝' },
  ]
  const state = { queue: [
    { id: 7, text: '@writer 先做 @main 后做', mentions: ['writer', ''], status: 'queued',
      task_ids: ['rcpt_1'], relay: true, created_at: 100 },
    { id: 9, text: '正在跑的一条', mentions: [], status: 'running', task_ids: ['rcpt_2'], created_at: 101 },
  ] }
  const items = teamQueueView(state, members)
  assert.equal(items.length, 1) // 正在跑的那条不进排队卡，它收进时间线的消息条目
  assert.deepEqual(items[0].mentions, ['📝 writer(writer)', 'main'])
  assert.equal(items[0].id, 7) // 撤回/插话按群消息 id，不按成员回执
  assert.equal(items[0].status, 'queued')
  assert.equal(items[0].relay, true)
  assert.deepEqual(items[0].task_ids, ['rcpt_1'])
  // 未知成员沿用文本里的名字，通用成员沿用 @main
  assert.deepEqual(teamQueueView({ queue: [{ id: 1, mentions: ['ghost', ''] }] }, [])[0].mentions,
    ['ghost', 'main'])
  assert.deepEqual(teamQueueView(null), [])
})

test('a withdrawn row disappears from the timeline and the queue (no placeholder)', () => {
  const s0 = teamStreamApply(emptyTeamStreamState(), { type: 'team_state', data: {
    members: [], queue: [{ id: 4, text: '撤回我', mentions: [], status: 'queued' }, { id: 5, text: '留着' }],
  } })
  assert.deepEqual(s0.queue.map((x) => x.id), [4, 5])
  assert.deepEqual(emptyTeamStreamState().queue, [])
  const s1 = teamStreamApply({ ...s0, rows: [{ id: 4, kind: 'user', text: '撤回我' }] },
    { id: 4, type: 'team_message', data: { id: 4, kind: 'user', text: '撤回我', withdrawn: 1 } })
  assert.deepEqual(s1.queue.map((x) => x.id), [5])
  assert.deepEqual(teamQueueView(s1).map((x) => x.id), [5])
  assert.deepEqual(s1.rows.map((x) => x.id), [])
  // 旧快照残留的 withdrawn 行在 teamRows 里也被防御过滤掉
  const rows = teamRows([{ id: 4, kind: 'user', text: '撤回我', withdrawn: 1 },
    { id: 6, kind: 'user', text: '活着' }], [], {})
  assert.deepEqual(rows.map((x) => x.id), [6])
  assert.equal(rows[0].text, '活着')
  assert.equal('withdrawn' in rows[0], false)
  // 删除标记行同样不渲染
  assert.deepEqual(teamRows([{ id: 4, deleted: true }, { id: 6, kind: 'user', text: '活着' }], [], {})
    .map((x) => x.id), [6])
})

test('a deleted (never started) row disappears from the timeline and the queue', () => {
  const s0 = teamStreamApply(emptyTeamStreamState(), { type: 'team_state', data: {
    members: [], queue: [{ id: 4, text: '撤回我', mentions: [], status: 'queued' }, { id: 5, text: '留着' }],
  } })
  const withRows = { ...s0, rows: [{ id: 4, kind: 'user', text: '撤回我' }, { id: 5, kind: 'user', text: '留着' }] }
  const s1 = teamStreamApply(withRows, { id: 4, type: 'team_message', data: { id: 4, deleted: true } })
  assert.deepEqual(s1.rows.map((x) => x.id), [5])
  assert.deepEqual(s1.queue.map((x) => x.id), [5])
  assert.equal(s1.rows[0].text, '留着')
})

test('teamRunThinkingText keeps the last non-empty thinking line, tail-capped like LiveTail', () => {
  assert.equal(teamRunThinkingText({ content: '', reasoning: '第一行\n  第二行  \n\n' }), '第二行')
  const long = 'x'.repeat(200)
  assert.equal(teamRunThinkingText({ reasoning: long }), '…' + long.slice(-160))
  assert.equal(teamRunThinkingText({ reasoning: ' \n ' }), '')
  assert.equal(teamRunThinkingText(null), '')
  assert.equal(teamRunTailText({ content: ' 写好的回复 ' }), '写好的回复')
  const big = 'a'.repeat(500)
  assert.equal(teamRunTailText({ content: big }), '…' + big.slice(-400))
  // 只有思考、还没有回复文字时 tail 为空，由界面退回思考行（不是回复尾巴）
  assert.equal(teamRunTailText({ content: '   ', reasoning: '思考' }), '')
})

test('teamRows gives delegated task results their own icon and keeps their speaker', () => {
  const rows = teamRows([
    { id: 9, kind: 'reply', speaker: '子任务 developer', text: '结论节选', task_id: 'rcpt_child' },
  ], [{ agent: 'developer', name: 'developer', icon: '💻' }], {})
  assert.equal(rows[0].name, '子任务 developer')
  assert.equal(rows[0].icon, '🧩')
  assert.equal(rows[0].session_id, '') // 子任务没有对应的成员会话入口
})

test('cancelled member notices are flagged for the badge', () => {
  const rows = teamRows([
    { id: 1, kind: 'notice', speaker: 'a1', text: 'The turn was cancelled.',
      task: { status: 'cancelled' } },
    { id: 2, kind: 'notice', speaker: 'a1', text: 'boom from old data' },
    { id: 3, kind: 'reply', speaker: 'a1', text: 'ok', task: { status: 'cancelled' } },
  ], [{ agent: 'a1', name: 'a1', icon: '🔧' }], { general: '通用 agent' })
  assert.equal(rows[0].cancelled, true)
  assert.equal(rows[1].cancelled, false)
  assert.equal(rows[2].cancelled, false)
  // 旧行任务已被清理时按兜底文案认取消
  const old = teamRows([{ id: 4, kind: 'notice', speaker: '', text: 'The turn was cancelled.' }], [], {})[0]
  assert.equal(old.cancelled, true)
})

test('memberTimeline merges team context with own turns without duplicates', () => {
  const turns = [{
    task: { id: 't1', instruction: '@a1 do', created_at: 105, meta: JSON.stringify({ team_message_id: 2 }) },
  }]
  const items = [
    { id: 1, kind: 'user', text: 'first', created_at: 100 },
    { id: 2, kind: 'user', text: '@a1 do', created_at: 104 },
    { id: 3, kind: 'notice', speaker: '', task_id: 'other', text: 'The turn was cancelled.',
      task: { status: 'cancelled' }, created_at: 106 },
    { id: 4, kind: 'reply', speaker: 'b2', text: 'other reply', task_id: 't2', created_at: 107 },
    { id: 5, kind: 'reply', speaker: 'a1', text: 'mine', task_id: 't1', created_at: 110 },
  ]
  const members = [{ agent: '', name: '', icon: '🤖' }, { agent: 'a1', name: 'a1', icon: '🔧' }]
  const out = memberTimeline(turns, items, members, { general: '通用 agent' })
  assert.deepEqual(out.map((x) => x.kind === 'turn' ? 'turn' : x.row.id), [1, 'turn', 3, 4])
  assert.equal(out[1].kind, 'turn') // 自己的轮次落在 created_at（105），在群行 3（106）之前
  assert.equal(out[2].row.cancelled, true)
  // 触发自己轮次的用户行（2）与自己的回复行（5）不重复画
  const ids = out.filter((x) => x.kind === 'context').map((x) => x.row.id)
  assert.deepEqual(ids, [1, 3, 4])
})

test('teamTaskMessageId parses task meta defensively', () => {
  assert.equal(teamTaskMessageId({ meta: '{"team_message_id": 7}' }), 7)
  assert.equal(teamTaskMessageId({ meta: { team_message_id: '9' } }), 9)
  assert.equal(teamTaskMessageId({ meta: 'bad' }), 0)
  assert.equal(teamTaskMessageId({}), 0)
  assert.equal(teamTaskMessageId(null), 0)
})

test('teamRows unifies notice rows: outcome badges, failed details and progress info', () => {
  const rows = teamRows([
    { id: 1, kind: 'notice', speaker: 'a1', text: 'No model is available: none configured, or all are disabled or cooling down.',
      task: { status: 'failed' } },
    { id: 2, kind: 'notice', speaker: '', text: '已启动子任务【检查代码】(rcpt_1)',
      task: { status: 'cancelled' } },
    { id: 3, kind: 'notice', speaker: '子任务 builder', text: 'boom', task: { status: 'failed' } },
    { id: 4, kind: 'notice', speaker: 'a1', text: 'The turn was cancelled.', task: { status: 'cancelled' } },
    { id: 5, kind: 'notice', speaker: 'a1', text: 'The turn ended without a reply.',
      task: { status: 'succeeded' } },
  ], [{ agent: 'a1', name: 'a1', icon: '🔧' }], { general: '通用 agent' })
  assert.deepEqual(rows.map((r) => r.noticeStatus), ['failed', '', 'failed', 'cancelled', 'succeeded'])
  assert.deepEqual(rows.map((r) => r.progress), [false, true, false, false, false])
  assert.deepEqual(rows.map((r) => r.cancelled), [false, false, false, true, false])
  // 进度提示即使子任务后来取消也不显示「已取消」徽标
  assert.equal(rows[1].cancelled, false)
})

test('computer fields pass through members, rows, running members and the member list', () => {
  const pc = { id: 'office-pc', name: '办公室', status: 'online', exists: true, enabled: true }
  const members = [
    { agent: '', name: '', session_id: 's0', icon: '🤖', computer: null },
    { agent: 'writer', name: 'writer', session_id: 's1', icon: '📝', computer: pc },
  ]
  const entries = teamMemberEntries(members, { general: 'General' })
  assert.deepEqual(entries.map((e) => e.computer), [null, pc])
  const rows = teamRows([{ id: 2, kind: 'reply', speaker: 'writer', text: 'ok', task_id: 't1', computer: pc }], members, { general: 'General' })
  assert.deepEqual(rows[0].computer, pc)
  const state = { members: [{ session_id: 's1', task: { id: 't1', status: 'running' } }], queue: [{ id: 1, status: 'running', task_ids: ['t1'] }], tails: {} }
  const runMap = teamRunByMessage(state, members, { general: 'General' })
  assert.deepEqual(runMap.get(1).runner.computer, pc)
  const running = teamRunningMembers({ members: [{ session_id: 's1', task: { id: 't2', status: 'running' } }], queue: [], tails: {} }, members, { general: 'General' })
  assert.deepEqual(running[0].computer, pc)
})
