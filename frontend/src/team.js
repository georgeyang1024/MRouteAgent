// agent 团队（票 02，ADR 0121）：建群入口、列表徽章与群时间线的纯逻辑。
// 这里不碰浏览器和 Vue，便于 node --test 直接覆盖；Chat.vue 只负责把结果画出来。
import { MAIN_AGENT_NAME } from './agentComplete.js'
import { modelPath } from './modelPath.js'

// 群聊 @ 点名的补全项与单聊的 agent 列表同住一个模块；这里再导出一次，方便群相关代码从 team 取。
export { mentionList } from './agentComplete.js'

// select 的专用哨兵值：不是 agent 名，提交建群时不会发给服务端。
export const TEAM_VALUE = '__team__'

export function isTeamChoice(choice) {
  return choice === TEAM_VALUE
}

export function isTeamSession(session) {
  return !!session && session.source === 'team'
}

// 新建对话下拉的第一项：通用 agent 与各 agent 原样跟在后面。
// showTeam=false（当前目录没有可用自定义 agent）时不插「agent团队」项（ADR 0139）；
// 缺省 true 保持旧调用兼容。
export function teamOptions(options, label, showTeam = true) {
  const rest = [...(options || [])]
  if (!showTeam) return rest
  return [
    // 弹窗把 icon 与 label 拼起来显示，所以图标已含在 label 里，icon 留空避免重复。
    { name: TEAM_VALUE, label: label || '👥 agent团队', icon: '', source: 'team',
      description: '', status: 'ok', error: '' },
    ...rest,
  ]
}

// 当前目录有没有可用的自定义 agent（ADR 0139）：入参是 /agents?cwd= 的原始 items；
// 坏 YAML（ok=false）不算，与建群用的 agents.available 同口径。
export function hasUsableAgent(items) {
  return (items || []).some((a) => a && a.ok === true)
}

// 合并轮历史气泡的子行（ADR 0138）：读 API 给出的 task.merged_from（不是 meta 原串），
// 每条 { index, id, caller, created_at, text }；校验 index 为正整数、text 非空字符串，
// 有坏数据整体回退（返回 null，调用方按 instruction 原文渲染）；按 index 升序返回。
export function mergedEntries(task) {
  const raw = task?.merged_from
  if (!Array.isArray(raw) || !raw.length) return null
  const out = []
  for (const e of raw) {
    if (!e || typeof e !== 'object') return null
    const { index, id, caller, created_at, text } = e
    if (!Number.isInteger(index) || index < 1) return null
    if (typeof id !== 'string' || !id) return null
    if (typeof caller !== 'string') return null
    if (typeof created_at !== 'number' || !Number.isFinite(created_at)) return null
    if (typeof text !== 'string' || !text) return null
    out.push({ index, id, caller, created_at, text })
  }
  return out.sort((a, b) => a.index - b.index)
}

// 建群请求：带 team:true、不带 agent；模型、开关、限额等字段原样保留。
export function teamCreateBody(body, isTeam) {
  if (!isTeam) return body
  const { agent, ...rest } = body
  return { ...rest, team: true }
}

// 列表现在分两次取（chat 与 team），按更新时间合成一条时间线。
export function mergeSessions(chat, team) {
  return [...(chat || []), ...(team || [])].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))
}

// 增量拉取的游标：群时间线 id 递增，空时间线从 0 开始。
export function teamAfter(items) {
  return (items || []).reduce((max, x) => Math.max(max, Number(x?.id) || 0), 0)
}

// 增量结果并回已有时间线：按 id 去重并按 id 排序，重放/重复轮询不会画出两张。
export function mergeTeamMessages(items, incoming) {
  const byId = new Map((items || []).filter((x) => x && x.id != null).map((x) => [x.id, x]))
  for (const x of incoming || []) {
    if (x && x.id != null) byId.set(x.id, x)
  }
  return [...byId.values()].sort((a, b) => Number(a.id) - Number(b.id))
}

// 群实时流（票 05）：SSE 的三类事件折进一份状态。纯函数、返回新对象，
// Chat.vue 每次收到事件就整体换掉 ref，避免原地改动漏渲染。
// state = { rows: 已去重的时间线行, members: team_state 的成员快照,
//           tails: { [session_id]: { content, reasoning } } 成员回复的流式尾巴 }
export function emptyTeamStreamState() {
  return { rows: [], members: [], tails: {}, queue: [], summary: null }
}

// 群聊摘要提示（票 09）：摘要正文只进成员注入，前端只拿边界与覆盖条数。
export function teamSummaryView(summary) {
  if (!summary || !(Number(summary.count) > 0)) return null
  return { count: Number(summary.count), through_id: Number(summary.through_id) || 0 }
}

export function teamStreamApply(state, ev) {
  const s = state || emptyTeamStreamState()
  if (!ev) return s
  if (ev.type === 'team_message') {
    const row = ev.data
    if (!row || row.id == null) return s
    // 撤回的消息直接消失（2026-12-19）：时间线与排队列表都不留占位；
    // 旧快照里带 withdrawn 的残留行同样按删除处理（ADR 0129）。
    if (row.deleted || row.withdrawn) {
      return { ...s, rows: (s.rows || []).filter((x) => x && x.id !== row.id),
        queue: (s.queue || []).filter((x) => x && x.id !== row.id) }
    }
    let tails = s.tails
    // 成员的回复/错误落到群里后，这一轮的流式尾巴就该收起来，别带到下一轮。
    if (row.kind === 'reply' || row.kind === 'notice') {
      const sid = (s.members || []).find((m) => m && m.session_id
        && (m.agent || '') === (row.speaker || ''))?.session_id
      if (sid && tails[sid]) { tails = { ...tails }; delete tails[sid] }
    }
    return { ...s, rows: mergeTeamMessages(s.rows, [row]), tails, queue: s.queue }
  }
  if (ev.type === 'team_summary') {
    return { ...s, summary: ev.data || s.summary }
  }
  if (ev.type === 'team_state') {
    const members = (ev.data?.members || []).filter((m) => m && m.session_id)
    const queue = Array.isArray(ev.data?.queue) ? ev.data.queue : s.queue
    const summary = 'summary' in (ev.data || {}) ? ev.data.summary : s.summary
    let tails = s.tails
    // 轮次换了（结束或下一个排队）同样清掉旧尾巴；快照没变则保留正在流的文本。
    for (const m of members) {
      const prev = (s.members || []).find((x) => x && x.session_id === m.session_id)
      if ((prev?.task?.id || '') !== (m.task?.id || '') && tails[m.session_id]) {
        if (tails === s.tails) tails = { ...tails }
        delete tails[m.session_id]
      }
    }
    return { ...s, members, tails, queue, summary }
  }
  if (ev.type === 'delta') {
    const sid = ev.session_id
    const data = ev.data || {}
    if (!sid) return s
    const tails = { ...s.tails }
    if (data.kind === 'reset') {
      delete tails[sid]
    } else {
      const kind = data.kind === 'reasoning' ? 'reasoning' : 'content'
      const add = typeof data.text === 'string' ? data.text
        : (typeof data[kind] === 'string' ? data[kind] : '')
      if (!add) return s
      tails[sid] = { content: '', reasoning: '', ...(tails[sid] || {}), [kind]: (tails[sid]?.[kind] || '') + add }
    }
    return { ...s, tails }
  }
  return s
}

// 处理中的群消息在时间线里的呈现数据（票 05/06 改版）：key 是用户消息行 id，
// 值是 { runner, waiting }。runner 是该消息 task_ids 里正在跑的那个成员，
// 尾巴来自 tails 的流式 delta，接力换人时自然跟着切；waiting 是还没轮到的
// 成员。找不到 runner（成员快照滞后等）时 runner 为 null，界面只画动画不署名。
export function teamRunByMessage(state, members, labels) {
  const s = state || {}
  const general = labels?.general || MAIN_AGENT_NAME
  const bySid = new Map((members || []).filter((m) => m && m.session_id).map((m) => [m.session_id, m]))
  const tails = s.tails || {}
  const nameOf = (m) => {
    const info = bySid.get(m.session_id)
    return { name: info ? (info.agent ? (info.display_name || info.name || info.agent) : general) : (m.display_name || m.agent || general),
      icon: info?.icon || '🤖', computer: info?.computer || m.computer || null }

  }
  const out = new Map()
  for (const item of s.queue || []) {
    if (!item || item.id == null || item.status !== 'running') continue
    const ids = new Set((item.task_ids || []).map(String))
    let runner = null
    const waiting = []
    for (const m of s.members || []) {
      const task = m && m.task
      if (!task || !ids.has(String(task.id))) continue
      if (task.status === 'running') {
        if (!runner) runner = { session_id: m.session_id, ...nameOf(m),
          computer: bySid.get(m.session_id)?.computer || m.computer || null,
          tail: tails[m.session_id] || { content: '', reasoning: '' } }
      } else if (task.status === 'queued') {
        waiting.push({ session_id: m.session_id, ...nameOf(m) })
      }
    }
    out.set(Number(item.id), { runner, waiting })
  }
  return out
}

// 处理中的成员轮气泡（2026-12-19）：有已流出的回复文字就显示末尾约 400 字
// （带光标）；只在思考、还没有回复文字时显示它最后一行思考（与单聊 LiveTail
// 同口径：最新一个非空行，太长保留末尾 160 字，完整文本悬停看）；两样都
// 没有时调用方画「思考中」打字机。
export const TEAM_TAIL_CHARS = 400
export const TEAM_THINKING_CHARS = 160
export function teamRunTailText(tail) {
  const c = String(tail?.content || '').trim()
  if (!c) return ''
  return c.length > TEAM_TAIL_CHARS ? '…' + c.slice(-TEAM_TAIL_CHARS) : c
}
export function teamRunThinkingText(tail) {
  const raw = String(tail?.reasoning || '')
  const line = raw.split('\n').map((x) => x.trim()).filter(Boolean).pop() || ''
  return line.length > TEAM_THINKING_CHARS ? '…' + line.slice(-TEAM_THINKING_CHARS) : line
}

// 正在进行的成员轮（例如成员回复里 @ 另一位成员触发的接力）：
// 这些轮不属于 s.queue 里的任何消息条目，单独给群时间线画一条进行中行，
// 让成员工作时消息列表里始终有加载动画。已被运行中消息条目覆盖的轮不重复画。
export function teamRunningMembers(state, members, labels) {
  const s = state || {}
  const general = labels?.general || MAIN_AGENT_NAME
  const bySid = new Map((members || []).filter((m) => m && m.session_id).map((m) => [m.session_id, m]))
  const tails = s.tails || {}
  const covered = new Set()
  for (const item of s.queue || []) {
    if (!item || item.status !== 'running') continue
    for (const id of item.task_ids || []) covered.add(String(id))
  }
  const out = []
  for (const m of s.members || []) {
    const task = m && m.task
    if (!task || task.status !== 'running' || covered.has(String(task.id))) continue
    const info = bySid.get(m.session_id)
    out.push({
      session_id: m.session_id,
      name: info ? (info.agent ? (info.display_name || info.name || info.agent) : general) : (m.agent ? (m.display_name || m.name || m.agent) : general),
      icon: info?.icon || m.icon || '🤖',
      computer: info?.computer || m.computer || null,

      tail: tails[m.session_id] || { content: '', reasoning: '' },
    })
  }
  return out
}

// 群成员入口（票 07）：team-members 的每项都带一个真实成员会话 id，通用成员
// （agent=''）也一样。列表按服务端给的建群顺序返回，这里保持原序；没拉到的
// 会话 id 不画入口，避免出现点了却跳不到对话的链接。
export function teamMemberEntries(members, labels) {
  const general = labels?.general || MAIN_AGENT_NAME
  return (members || []).filter((m) => m && m.session_id).map((m) => ({
    agent: m.agent || '', session_id: m.session_id,
    name: m.agent ? (m.display_name || m.name || m.agent) : general,
    icon: m.icon || '🤖',
    computer: m.computer || null,
  }))
}

// 一行气泡属于哪个成员会话（发言人的 agent 对成员的 agent）；没有缓存到成员时
// 返回空串，调用方据此不画「打开对话」。
export function teamMemberSession(members, speaker) {
  return (members || []).find((m) => m && (m.agent || '') === (speaker || ''))?.session_id || ''
}

const TRACE_FINAL = ['succeeded', 'failed', 'over_limit', 'cancelled', 'timeout']

// 弹窗取数的两个地址（票 07）：都用气泡的那一个 task_id，和单聊看轮次详情
// 的取数路径相同（turnBriefs.js 的 loadDetail）。
export function teamTracePaths(taskId) {
  return { task: '/tasks/' + taskId, events: `/tasks/${taskId}/events` }
}

// 弹窗里要画的轮次：任务行来自 GET /tasks/{id}，事件来自 GET /tasks/{id}/events。
// fold 由调用方注入 turnRows.js 的 buildRows（那个模块依赖 Vue，纯函数这里不直接引）。
export function teamTraceView(task, events, fold = (evs) => evs) {
  if (!task || !task.id) return null
  return { task, rows: fold(events || []), running: !TRACE_FINAL.includes(task.status) }
}

// 弹窗里复述群里那一条结果：优先用本轮任务行的结果，任务行结果被清掉时退回
// 群时间线的原文，保证弹窗与气泡说的是同一轮的同一个结果。
export function teamTraceResult(task, rowText) {
  const result = typeof task?.result === 'string' ? task.result.trim() : ''
  return result || String(rowText || '').trim()
}

// 回复气泡下的一行信息（耗时/模型/工具数）：来自群时间线行附带的任务行；
// 轮次还没跑完或已被清理时没有可画的数据，返回 null 隐藏这一行。
function teamTaskMeta(raw) {
  if (!raw || !raw.started_at || !raw.finished_at) return null
  let model = null
  try {
    model = modelPath(JSON.parse(raw.models || '[]'))
  } catch { /* 坏数据就不显示模型，不拦其它两项 */ }
  return { seconds: Math.max(0, Number(raw.finished_at) - Number(raw.started_at)),
    model, tools: Number(raw.tool_calls) || 0 }
}

// 时间线的显示行：用户消息不署名；成员回复与成员位置的错误气泡查成员表的
// 名字与图标，通用成员（agent=''）用通用 agent 的名字；成员还没取到时退回 speaker 原文。
export function teamRows(items, members, labels) {
  const byAgent = new Map((members || []).map((m) => [m.agent || '', m]))
  const general = labels?.general || MAIN_AGENT_NAME
  // 残留的旧撤回行（withdrawn）与删除标记行不再渲染：删除行后它们只可能是旧快照/迟到事件留下的。
  return mergeTeamMessages(items).filter((m) => m && !m.withdrawn && !m.deleted).map((m) => {
    const speaker = m.speaker || ''
    const member = byAgent.get(speaker)
    // 子任务结论不是团队成员说的：用单独的图标，避免被误认成某位成员的回复。
    const delegated = speaker.startsWith('子任务 ')
    // 回复和错误气泡都署名（错误气泡落在出错成员的位置）；用户消息不署名。
    const named = m.kind === 'reply' || m.kind === 'notice'
    const name = !named && !speaker ? ''
      : member ? (member.agent ? (member.display_name || member.name || member.agent) : general) : (speaker || general)
    // 提示行统一（ADR 0123/0125）：区分系统进度提示与终态结果；终态带状态徽标。
    const progress = m.kind === 'notice' && String(m.text || '').startsWith('已启动子任务【')
    const taskStatus = m.task?.status || ''
    const cancelled = m.kind === 'notice' && !progress && (
      taskStatus === 'cancelled' || m.text === 'The turn was cancelled.')
    let noticeStatus = ''
    if (m.kind === 'notice' && !progress) {
      noticeStatus = taskStatus ||
        (cancelled ? 'cancelled' : (m.text === 'The turn failed.' ? 'failed' : ''))
    }
    return {
      id: m.id, kind: m.kind, cancelled, progress, noticeStatus,
      text: m.text || '', task_id: m.task_id || '',
      // 用户消息没有发言人，也不给它挂成员会话入口
      speaker, name, session_id: named ? teamMemberSession(members, speaker) : '',
      meta: m.kind === 'reply' ? teamTaskMeta(m.task) : null,
      icon: delegated ? '🧩' : (member?.icon || '🤖'), computer: m.computer || m.task?.computer || null,
      created_at: m.created_at || 0,
    }
  })
}

// 成员子会话的任务属于哪条群消息（ADR 0123）：派发时写在任务 meta 的
// team_message_id；没有或坏数据返回 0。
export function teamTaskMessageId(task) {
  try {
    const raw = task?.meta
    const meta = typeof raw === 'string' ? (raw ? JSON.parse(raw) : {}) : (raw || {})
    return Number(meta?.team_message_id) || 0
  } catch { return 0 }
}

// 成员子会话详情的时间线（ADR 0123）：所属群的上下文行 + 本成员自己的轮次，
// 按时间合并成一条。自己的任务对应的群用户行/回复行不重复画（由 ChatTurn 画），
// 只保留触发它的那条用户消息以外的上下文。turns 与 teamRows 的形状由调用方传入。
export function memberTimeline(turns, items, members, labels) {
  const own = new Map()
  for (const t of turns || []) if (t?.task?.id) own.set(String(t.task.id), t)
  const trigger = new Map()
  for (const t of own.values()) {
    const mid = teamTaskMessageId(t.task)
    if (mid) trigger.set(String(mid), t)
  }
  const out = []
  for (const row of teamRows(items, members, labels)) {
    if (row.task_id && own.has(String(row.task_id))) continue
    if (row.kind === 'user' && trigger.has(String(row.id))) continue
    out.push({ kind: 'context', key: 'ctx-' + row.id, at: Number(row.created_at) || 0, row })
  }
  for (const t of own.values()) {
    out.push({ kind: 'turn', key: 'turn-' + t.task.id, at: Number(t.task.created_at) || 0, turn: t })
  }
  out.sort((a, b) => (a.at - b.at) || (a.kind === 'context' ? -1 : 1))
  return out
}

// 输入框上方的排队列表（票 06，2026-12-16 改版）：只画还没开跑的排队消息，
// 正在跑的那条收进时间线的用户消息条目（teamRunByMessage），不再上卡。
// @ 标记（2026-12-27）：文本与存储里用 agent 名（YAML 文件名）点名，显示成
// `@显示名(id)`；没有单独显示名时只显示 @id，通用成员沿用 @main，未知成员沿用文本里的名字。
export function teamQueueView(state, members, labels) {
  const byAgent = new Map((members || []).filter((m) => m && m.session_id)
    .map((m) => [m.agent || '', m]))
  const general = labels?.general || MAIN_AGENT_NAME
  return (state?.queue || []).filter((item) => item && item.id != null && item.status !== 'running')
    .map((item) => {
    const mentions = (item.mentions || []).map((agent) => {
      const id = agent || MAIN_AGENT_NAME
      const info = byAgent.get(agent || '')
      const name = agent ? ((info && (info.display_name || info.name || info.agent)) || '') : general
      return mentionText(id, name)
    })
    return {
      id: item.id, text: item.text || '', created_at: item.created_at || 0,
      mentions, status: item.status === 'running' ? 'running' : 'queued',
      task_ids: item.task_ids || [], relay: !!item.relay,
    }
  })
}

// 一个 @ 点名在界面上显示的纯文本（不带 @）：显示名加括号里的 id
// `显示名(id)`；显示名与 id 相同或没有时只显示 id。
export function mentionText(id, name) {
  const key = id || MAIN_AGENT_NAME
  return name && name !== key ? `${name}(${key})` : key
}

// 对话里 @ 点名的渲染表（2026-12-27）：文本与存储里用 agent 名（YAML 文件名）
// 作为点名词，渲染时显示成 `@显示名(id)` 并做成可点击的链接（进该成员的对话）。
// 键是消息文本里可能出现的 @ 词：agent 名优先，旧消息里的显示名也认（显示名
// 是一个 @ 词、不是 main、不与已有名字冲突时）；值是 { agent, name, href }。
// 成员的会话 id 还没拉到（成员表为空）时返回空表，调用方据此不做替换。
export function mentionLookup(members, labels) {
  const general = labels?.general || MAIN_AGENT_NAME
  const out = {}
  for (const m of members || []) {
    if (!m) continue
    const agent = m.agent || ''
    const id = agent || MAIN_AGENT_NAME
    const name = agent ? (m.display_name || m.name || agent) : general
    const entry = { agent: id, name, href: m.session_id ? '#/chat/' + m.session_id : '' }
    if (!(id in out)) out[id] = entry
    if (agent && name && name !== id && name !== MAIN_AGENT_NAME && !/\s/.test(name) && !(name in out)) {
      out[name] = entry
    }
  }
  return out
}
