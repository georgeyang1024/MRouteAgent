// 任务界面的 agent 纯逻辑（ADR 0116 票 05）：过滤参数、下拉选项、详情文案、请求体。
// 不依赖浏览器，node --test 直接测；Vue 视图只负责把结果画出来。

// main 是「主 agent」的哨兵：tasks.agent 里存的是空串，URL 上用 main 表示。
export const MAIN_AGENT = 'main'

/** 拼 GET /api/tasks 的查询串：五个参数永远都在，agent 选中即重新 load()。 */
export function taskFilterQuery({ status = '', q = '', agent = '', limit, offset } = {}) {
  const params = new URLSearchParams()
  params.set('status', String(status || ''))
  params.set('q', String(q || '').trim())
  params.set('agent', String(agent || '').trim())
  params.set('limit', String(limit ?? 0))
  params.set('offset', String(offset ?? 0))
  return params.toString()
}

/** 把 GET /agents?cwd= 的 items 变成下拉选项：全部／主 agent／各 agent。
 * 选项文本带图标与来源，缺失或有误的 agent 用 ⚠ 标出，不能当成正常 agent 选。 */
export function agentOptions(items, labels = {}) {
  const all = labels.all || 'All agents'
  const main = labels.main || '🤖 Main agent'
  const project = labels.project || 'Project'
  const system = labels.system || 'System'
  const broken = labels.broken || '⚠'
  const out = [
    { value: '', label: all, title: '', source: '', status: 'ok' },
    { value: MAIN_AGENT, label: main, title: labels.mainHint || '', source: '', status: 'ok' },
  ]
  for (const a of items || []) {
    if (!a || !a.name) continue
    const bad = a.ok === false || ['missing', 'error'].includes(a.status)
    const src = a.source === 'project' ? project : system
    out.push({
      value: a.name,
      label: bad ? `${broken} ${a.name}` : `${a.icon || '🤖'} ${a.name}`,
      title: bad ? (a.errors?.[0] || '') : [a.description, src].filter(Boolean).join(' · '),
      source: a.source || 'system',
      status: a.status || 'ok',
      description: a.description || '',
      broken,
    })
  }
  return out
}

/** 详情 facts 表里 agent 一格的显示：没指定显式灰字主 agent；缺失/有误红色 ⚠。 */
export function taskAgentView(task, labels = {}) {
  const name = String(task?.agent || '')
  if (!name) {
    return { text: labels.main || '🤖 Main agent', cls: 'muted', title: labels.mainHint || '' }
  }
  const brief = task?.agent_brief || {}
  if (['missing', 'error'].includes(brief.status)) {
    return {
      text: (labels.broken || '⚠ {name}').replace('{name}', name),
      cls: 'error-text',
      title: brief.error || '',
    }
  }
  return {
    text: `${brief.icon || '🤖'} ${name}`,
    cls: '',
    title: brief.description || '',
  }
}

/** 提交新建任务请求体：选了 agent 就不带 timeout_s（时限归 agent 配置）。 */
export function taskCreateBody({ instruction, cwd, minutes, agent } = {}) {
  const body = { instruction, cwd }
  const name = String(agent || '').trim()
  if (name && name !== MAIN_AGENT) {
    body.agent = name
  } else if (minutes !== '' && minutes != null) {
    body.timeout_s = Number(minutes) * 60
  }
  return body
}
