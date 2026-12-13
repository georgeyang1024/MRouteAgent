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

/** 提交新建任务请求体（spec 0118，ADR 0120）：选了 agent 就只带 agent
 *  ——时限、模型、步数、压缩阈值都归 agent 装配，一个字段不发。
 *  没选 agent 时，「跟随默认」勾上（follow 默认 true）四项一项不发，
 *  全跟系统任务设置；不勾才把改了的发出去：选了模型发 model_id，
 *  步数填了发 max_steps（0 允许，解除上限），压缩阈值改了（非默认
 *  85）才按百分数换算成小数，时限填了发 timeout_s。留空即跟随默认。 */
export function taskCreateBody({ instruction, cwd, minutes = '', agent = '',
                                 model_id = '', steps = '', pct = 85, follow = true } = {}) {
  const body = { instruction, cwd }
  const name = String(agent || '').trim()
  if (name && name !== MAIN_AGENT) {
    return { ...body, agent: name }
  }
  if (follow) {
    return body
  }
  const id = Number(model_id)
  if (Number.isFinite(id) && id > 0) {
    body.model_id = Math.floor(id)
  }
  if (steps !== '' && steps != null) {
    const n = Math.floor(Number(steps) || 0)
    if (n >= 0) body.max_steps = n
  }
  const pctN = Number(pct)
  // 未改（仍是默认 85）就不发：与“没改的项不传”一致，语义上和手设 85 完全等价
  if (Number.isFinite(pctN) && pctN >= 20 && pctN <= 95 && pctN !== 85) {
    body.compaction_threshold = pctN / 100
  }
  if (minutes !== '' && minutes != null) {
    body.timeout_s = Number(minutes) * 60
  }
  return body
}
