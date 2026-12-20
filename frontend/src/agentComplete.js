// Agent completion and the agent chip of the chat editor (spec 0116): typing
// "@" at the start of the message or after whitespace opens the agent list,
// what follows filters it by name case-insensitively, and confirming switches
// the conversation's agent — the "@…" that was typed goes, the rest of the
// message stays. The list's first entry is the main agent, then the project
// agents and the system ones, each with its source.
//
// The keyboard takes the same four keys as the "/" skill popup (↑/↓ move,
// Enter/Tab confirm, Esc close): skillComplete.keyAction and moveActive, so
// the two popups cannot drift apart.

// The agent the conversation is on when none is selected. Its name never
// reaches the service: the API takes '' for the main agent.
export const MAIN_AGENT_NAME = 'main'

// Switching a conversation's agent replaces its system prompt and tools from
// the next turn, so the upstream prompt cache is reset (ADR 0116). Picking the
// agent it already runs under changes nothing and needs no warning.
export function agentSwitchNeedsConfirm(current, next) {
  return (current || MAIN_AGENT_NAME) !== (next || MAIN_AGENT_NAME)
}

// The name field being typed after "@", or null when no mention is open. A
// mention counts at the start of the message or after whitespace, and ends at
// the next whitespace — a bare "@" or "@ " is plain text, as the spec says.
export function agentQuery(draft) {
  const m = /(?:^|\s)@([^\s@]*)$/.exec(draft || '')
  return m ? m[1] : null
}

// The agents whose name (or label) holds the query, case-insensitively, in the
// order given: the main agent first, then project and system agents. An empty
// query keeps every agent.
export function filterAgents(agents, query) {
  const q = (query || '').toLowerCase()
  if (!q) return agents
  return agents.filter((a) => `${a.name} ${a.label || ''}`.toLowerCase().includes(q))
}

// What the popup shows for the current draft, or null when it stays closed.
export function completionList(draft, agents) {
  const query = agentQuery(draft)
  if (query === null) return null
  return { query, items: filterAgents(agents, query) }
}

// The draft with the "@…" being typed removed — nothing is inserted, since
// confirming switches the conversation's agent rather than writing a name into
// the message. The whitespace that introduced the mention goes with it, so the
// caret does not land after a stray space; the rest of the message stays.
export function applyAgent(draft) {
  const text = draft || ''
  const m = /(?:^|\s)@[^\s@]*$/.exec(text)
  if (!m) return { text, caret: text.length }
  const start = m.index + (m[0].length - m[0].replace(/^\s/, '').length)
  const before = text.slice(0, start)
  const rest = text.slice(m.index + m[0].length)
  const body = (before.replace(/\s+$/, '') + rest).replace(/^\s+/, '')
  return { text: body, caret: body.length }
}

// 群聊 @ 点名（票 04）：确认补全时把正在输入的 @… 换成完整的 `@名字 `，名字
// 留在消息里让服务端按名路由，光标落在插入后的末尾。保留 @ 前的空白和其它文字；
// 没有正在输入的 @ 时原文返回（和 applyAgent 一样不动草稿）。单聊仍用 applyAgent。
export function applyMention(draft, name) {
  const text = draft || ''
  const m = /(?:^|\s)@[^\s@]*$/.exec(text)
  if (!m) return text
  const at = m.index + (/^\s/.test(m[0]) ? 1 : 0) // 引入 @ 的空白不属于名字，保留它
  return `${text.slice(0, at)}@${name || ''} `
}

// The name shown for an agent: the YAML `name` key when set, else its key.
export function displayName(info) {
  return (info && (info.display_name || info.name)) || ''
}

// What a team mention inserts after "@": the display name when it is one
// mention token (no whitespace, not the reserved main), else the agent key.
export function mentionTarget(member) {
  const agent = (member && member.agent) || ''
  const who = (member && (member.display_name || member.name)) || agent
  if (who && who !== MAIN_AGENT_NAME && !/\s/.test(who)) return who
  return agent
}

// 群聊的补全列表（票 04）：数据来自 GET /sessions/{id}/team-members。通用成员
// （agent=''）只出一次，点名名用 main——服务端把 @main 解析到通用成员；显示名由
// labels.general 传入。坏成员（status 非 ok）按 agentOptions 的约定记为 error，
// 置灰不可选并在名字末尾标 ⚠，原因写在描述里。
export function mentionList(members, labels = {}) {
  const general = {
    name: MAIN_AGENT_NAME, label: labels.general || '通用 agent',
    icon: '🤖', description: labels.generalHint || '',
    source: 'main', status: 'ok', error: '', disabled: false,
  }
  const rest = (members || []).filter((m) => m && m.agent).map((m) => {
    const who = m.display_name || m.name || m.agent
    const broken = m.status !== 'ok'
    const reason = broken
      ? (labels.broken || '{name} 不可用：{error}').replace('{name}', who)
        .replace('{error}', m.error || labels.invalid || '')
      : (m.description || '')
    return {
      name: m.agent, mention: mentionTarget(m), label: broken ? `${who} ⚠` : who,
      icon: m.icon || '🤖', description: reason, source: m.source || '',
      status: broken ? 'error' : 'ok', error: broken ? reason : '', disabled: broken,
    }
  })
  return [general, ...rest]
}

// The name a chip shows: the agent's own, cut with an ellipsis when it is too
// long for the input row (the CSS truncates too; this keeps the plain-text
// fallbacks — titles, the session list — short).
export function chipName(name, max = 24) {
  const text = String(name || '')
  if (!text) return ''
  return text.length > max ? `${text.slice(0, Math.max(1, max - 1))}…` : text
}

// The chip of one agent as text: "icon name", or '' for the main agent (the
// conversation list and the title show nothing for it). `broken` marks a name
// whose file is gone or invalid: the chip turns red and says why.
export function chipText(info, mainLabel) {
  const shown = displayName(info)
  if (!shown) return mainLabel ? `🤖 ${mainLabel}` : ''
  const icon = info.icon || '🤖'
  return `${icon} ${chipName(shown)}`
}

// The model shown beside an agent in the "@" and chip lists. GET /agents
// carries the YAML value: {pin: 'provider/model'}, {auto: 'high'|'random'},
// or nothing at all for the main agent, which follows the system settings.
// `labels` carries the translated words so this stays a pure helper.
export function agentModelText(model, labels = {}) {
  const system = labels.system || '系统配置'
  if (!model) return system
  let value
  if (typeof model === 'string') value = model
  else if (model.pin) value = String(model.pin)
  else if (model.auto === 'random') value = labels.random || '随机'
  else if (model.auto) value = (labels.auto && labels.auto(model.auto)) || String(model.auto)
  else return system
  return (labels.model || '模型 {value}').replace('{value}', value)
}

// The chip's tooltip: the full name, its state, and for a broken agent the
// reason (the file is gone or invalid, ADR 0116 §6/§7). `labels` carries the
// translated state names (missing / error), so the text stays in the UI language.
export function chipTitle(info, mainLabel, labels = {}) {
  const shown = displayName(info)
  if (!shown) return mainLabel || ''
  const state = info.status === 'missing' ? (labels.missing || 'missing')
    : info.status === 'error' ? (labels.error || 'error') : ''
  if (!state) return shown
  return `${shown} · ${state}${info.error ? ': ' + info.error : ''}`
}
