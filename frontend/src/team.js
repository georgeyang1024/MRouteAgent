// agent 团队（票 02，ADR 0121）：建群入口、列表徽章与群时间线的纯逻辑。
// 这里不碰浏览器和 Vue，便于 node --test 直接覆盖；Chat.vue 只负责把结果画出来。
import { MAIN_AGENT_NAME } from './agentComplete.js'

// select 的专用哨兵值：不是 agent 名，提交建群时不会发给服务端。
export const TEAM_VALUE = '__team__'

export function isTeamChoice(choice) {
  return choice === TEAM_VALUE
}

export function isTeamSession(session) {
  return !!session && session.source === 'team'
}

// 新建对话下拉的第一项：通用 agent 与各 agent 原样跟在后面。
export function teamOptions(options, label) {
  return [
    // 弹窗把 icon 与 label 拼起来显示，所以图标已含在 label 里，icon 留空避免重复。
    { name: TEAM_VALUE, label: label || '👥 agent团队', icon: '', source: 'team',
      description: '', status: 'ok', error: '' },
    ...(options || []),
  ]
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

// 时间线的显示行：用户消息不署名；成员回复查成员表的名字与图标，
// 通用成员（agent=''）用通用 agent 的名字；成员还没取到时退回 speaker 原文。
export function teamRows(items, members, labels) {
  const byAgent = new Map((members || []).map((m) => [m.agent || '', m]))
  const general = labels?.general || MAIN_AGENT_NAME
  return mergeTeamMessages(items).map((m) => {
    const speaker = m.speaker || ''
    const member = byAgent.get(speaker)
    // 用户消息和系统提示不署名；回复才有发言人，通用成员用通用 agent 的名字。
    const name = m.kind !== 'reply' && !speaker ? ''
      : member ? (member.agent ? (member.name || member.agent) : general) : (speaker || general)
    return {
      id: m.id, kind: m.kind, text: m.text || '', task_id: m.task_id || '',
      speaker, name,
      icon: member?.icon || '🤖', created_at: m.created_at || 0,
    }
  })
}
