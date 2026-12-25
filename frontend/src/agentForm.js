// Agent 设置编辑表单的纯函数（票 04）：key 行的定义/系统值合成、多选清单。
// 不依赖浏览器，node --test 直接测；Vue 视图只负责把结果画出来。

export const AGENT_KEYS = [
  'name', 'description', 'icon', 'prompt', 'model', 'computer',

  'modify_exec', 'bash_bg', 'schedules', 'subagents', 'vision',
  'image_gen', 'video_gen', 'memory', 'project_instructions', 'system_instructions',
  'skills', 'mcp', 'tools_allow', 'tools_deny',
  'compaction_threshold', 'max_steps', 'timeout_s',
]

// 编辑表单的分区：每组一段，标题走 i18n。name 与 icon 在编辑弹窗里并成首行
// 两个格子（图标占 1/3），不在这里单列。
export const EDIT_GROUPS = [
  { title: 'agentSettings.group.head', keys: ['description', 'prompt', 'model', 'computer'] },

  { title: 'agentSettings.group.tools', keys: ['modify_exec', 'bash_bg', 'schedules', 'subagents', 'vision', 'image_gen', 'video_gen', 'tools_allow', 'tools_deny'] },
  { title: 'agentSettings.group.skills', keys: ['skills', 'mcp'] },
  { title: 'agentSettings.group.instructions', keys: ['project_instructions', 'system_instructions', 'memory'] },
  { title: 'agentSettings.group.limits', keys: ['compaction_threshold', 'max_steps', 'timeout_s'] },
]

// 列表/详情里的单值显示：布尔、列表、映射、空值各自一种人话。
export function displayValue(value) {
  if (value === undefined || value === null) return ''
  if (Array.isArray(value)) return value.length ? value.join('、') : '（空列表）'
  if (typeof value === 'object') {
    if ('auto' in value) return `auto: ${value.auto}`
    if ('pin' in value) return `pin: ${value.pin}`
    return JSON.stringify(value)
  }
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  return String(value)
}

/** 把已解析的 YAML key 表和系统配置合成可勾选的编辑行：
 *  - 勾选：用 agent 定义的值（列表 key 保留数组，供多选标签用）。
 *  - 未勾选：显示系统当前值，只读，并带上它的来源提示（🚫 的 title）。 */
export function keyRows(defined, systemValues, slotPage) {
  return AGENT_KEYS.map((key) => {
    const has = Object.prototype.hasOwnProperty.call(defined || {}, key)
    return {
      key,
      defined: has,
      value: has ? defined[key] : (systemValues?.[key] ?? ''),
      systemValue: has ? undefined : (systemValues?.[key] ?? ''),
      system: has ? '' : `${slotPage || '系统配置'}：${key}`,
    }
  })
}

/** 从表单行反建 YAML 的 key 表：只有勾了的行才写回；空串不写；
 * skills/mcp/tools_* 的勾选空列表保留（定义为空）。 */
export function rowsToYaml(rows) {
  const out = {}
  for (const row of rows || []) {
    if (!row.defined) continue
    let value = row.value
    if (Array.isArray(value)) {
      out[row.key] = value.filter((v) => String(v ?? '').trim() !== '')
      continue
    }
    if (value === '' || value === undefined || value === null) continue
    if (['compaction_threshold', 'max_steps', 'timeout_s'].includes(row.key)) {
      const n = Number(value)
      if (!Number.isNaN(n)) {
        out[row.key] = row.key === 'compaction_threshold' ? n : Math.trunc(n)
        continue
      }
    }
    out[row.key] = value
  }
  return out
}

/** 系统配置 → 未勾选行显示的当前值（和 agents.system_config 的形状对齐）。 */
export function systemValues(slotConfig) {
  const cfg = slotConfig || {}
  const out = {}
  for (const [key, value] of Object.entries(cfg.switches || {})) out[key] = value
  out.model = cfg.model || ''
  out.computer = cfg.computer ?? ''
  out.max_steps = cfg.max_steps ?? ''
  out.timeout_s = cfg.timeout_s ?? ''
  out.compaction_threshold = cfg.compaction_threshold ?? ''
  out.skills = cfg.skills ?? null
  out.mcp = cfg.mcp ?? null
  out.prompt = cfg.prompt || ''
  out.description = ''
  out.icon = ''
  return out
}

/** 场景钳制表（API 的 scenario_limits）→ 按 key 查：{ key, scenarios, reason }。 */
export function clampByKey(limits) {
  const out = {}
  for (const item of limits || []) out[item.key] = item
  return out
}

/** 多选弹窗：搜索按名字与说明过滤（不区分大小写），被关停/停用的项保留显示但不能勾。 */
export function filterCatalog(items, query) {
  const q = String(query || '').trim().toLowerCase()
  if (!q) return items || []
  return (items || []).filter((item) =>
    String(item.name || '').toLowerCase().includes(q) ||
    String(item.description || '').toLowerCase().includes(q))
}

/** 把后端的分组目录拍平为带来源标记的选项列表。 */
export function catalogOptions(groups) {
  return (groups || []).flatMap((group) => (group.items || []).map((item) => ({
    ...item, source: group.source, dir: group.dir || '',
    disabled: !!item.off || !!item.disabled,
  })))
}

/** 已选清单：不在目录里的名字标「这里看不到」；Skill 的字数合计用于 120000 上限。 */
export function selectedItems(names, options) {
  const byName = new Map((options || []).map((o) => [o.name, o]))
  return (names || []).map((name) => {
    const option = byName.get(name)
    return { name, chars: option?.chars || 0, description: option?.description || '',
             source: option?.source || '', off: !!option?.disabled, unseen: !option }
  })
}

export function selectedChars(items) {
  return (items || []).reduce((sum, item) => sum + (item.chars || 0), 0)
}

/** 已选清单的上下移（Skill 顺序就是写进提示词的顺序）。 */
export function moveItem(list, index, delta) {
  const out = [...(list || [])]
  const target = index + delta
  if (index < 0 || target < 0 || target >= out.length) return out
  ;[out[index], out[target]] = [out[target], out[index]]
  return out
}

/** 勾选/取消：关停项不能勾；已选列表之外的名字可以手工补记。 */
export function toggleSelected(names, name, allowed = true) {
  const list = [...(names || [])]
  const at = list.indexOf(name)
  if (at >= 0) list.splice(at, 1)
  else if (allowed) list.push(name)
  return list
}

/** 列表行的状态：有误 / 有提示 / 正常 / 找不到。 */
export function agentStatus(row) {
  if (!row) return 'missing'
  if (row.status) return row.status
  if (!row.ok) return row.path ? 'error' : 'missing'
  return (row.notes || []).length ? 'warn' : 'ok'
}

// The actual-configuration card folds everything that follows the system
// into one row, as the prototype does: "其余 N 项走<设置页>，工具 M 个".
// The count of tools is an estimate: the API sends the switched-on tool groups,
// not the expanded tool schemas, so a returned tool list wins when present.
const TOOL_SWITCHES = ['modify_exec', 'bash_bg', 'schedules', 'tasks', 'vision', 'image_gen',
  'video_gen', 'memory', 'project_instructions', 'system_instructions',
  'project_mcp', 'system_mcp', 'skills', 'system']

export function configToolCount(config) {
  if (Array.isArray(config?.tools)) return config.tools.length
  if (Array.isArray(config?.tool_names)) return config.tool_names.length
  const switches = config?.switches
  if (!switches || typeof switches !== 'object') return null
  return TOOL_SWITCHES.filter((key) => !!switches[key]).length
}

/** Split the card's rows into the agent-defined ones and a foldable rest.
 *  `rows` carry the raw `source` ('agent' | 'system') from the API; the views
 *  do the translating. Nothing here touches the browser. */
export function foldConfigRows(rows, config = {}) {
  const shown = []
  const system = []
  for (const row of rows || []) {
    if (row?.source === 'system') system.push(row)
    else shown.push(row)
  }
  return {
    rows: shown,
    rest: system.length ? { count: system.length, page: config?.page || '',
      tools: configToolCount(config), rows: system } : null,
  }
}

// 配置卡不列这两个：description/icon 是选择列表的元数据。
const CARD_SKIP_KEYS = ['description', 'icon']

/** 实际配置卡（ADR 0116 §6）的行：config.keys 逐 key 一行，值转人话。
 *  文案全部由调用方传（labels），本模块不碰浏览器与 i18n；
 *  新建对话、会话设置与新建任务三个弹窗的配置卡共用。 */
export function agentCardRows(config, labels = {}) {
  const keys = config?.keys || {}
  return AGENT_KEYS.filter((key) => keys[key] && !CARD_SKIP_KEYS.includes(key)).map((key) => {
    const entry = keys[key]
    return {
      key,
      label: labels.keyLabel ? labels.keyLabel(key) : key,
      value: cardValueText(key, entry.value, labels),
      source: entry.source === 'agent' ? 'agent' : 'system',
      active: entry.active !== false,
    }
  })
}

function cardValueText(key, value, labels) {
  if (key === 'model') {
    if (!value) return labels.modelNone || ''
    if (value.pin) return value.pin
    return value.auto === 'random' ? (labels.modelRandom || 'random')
      : (labels.autoOrder ? labels.autoOrder(value.auto) : String(value.auto ?? ''))
  }
  if (key === 'compaction_threshold') return `${Math.round(Number(value) * 100)}%`
  if (key === 'max_steps' || key === 'timeout_s') {
    if (Number(value) === 0) return labels.noLimit || 'no limit'
    return key === 'timeout_s' ? `${value}s` : String(value)
  }
  if (key === 'prompt') { // 多行提示词只给第一行，长了截断（弹窗里不需要全文）
    const first = String(value ?? '').split('\n')[0]
    return first.length > 60 ? first.slice(0, 60) + '…' : first
  }
  if (typeof value === 'boolean') return value ? (labels.on || 'on') : (labels.off || 'off')
  if (Array.isArray(value)) return value.length ? value.join(', ') : (labels.emptyList || '(empty list)')
  if (value === null || value === undefined) return '—'
  return String(value)
}

/** 列表行的来源：项目 / 系统 / 被项目同名遮蔽的系统 agent。 */
export function rowSource(row) {
  if (row?.source === 'project') return 'project'
  return row?.shadowed ? 'shadowed' : 'system'
}

/** 列表过滤：按名字或说明搜索（不区分大小写），再按状态筛；状态 all 不过滤。 */
export function filterAgentRows(rows, query, status) {
  const q = String(query || '').trim().toLowerCase()
  return (rows || []).filter((row) => {
    if (status && status !== 'all' && agentStatus(row) !== status) return false
    if (!q) return true
    return String(row?.name || '').toLowerCase().includes(q) ||
      String(row?.display_name || '').toLowerCase().includes(q) ||
      String(row?.description || '').toLowerCase().includes(q)
  })
}

/** 「被谁用着」拆成标签：接入、值守、会话数、在跑任务数；没在用的不列。 */
export function usedParts(used) {
  const u = used || {}
  const out = []
  if (u.integration) out.push({ key: 'integration', n: 0 })
  if (u.assistant) out.push({ key: 'assistant', n: 0 })
  if (u.sessions) out.push({ key: 'sessions', n: u.sessions })
  if (u.running_tasks) out.push({ key: 'running_tasks', n: u.running_tasks })
  return out
}

/** 列表里 agent 自己定义的 model 的人话；没定义返回空串，调用方显示「走系统配置」。 */
export function modelText(model, labels = {}) {
  if (!model) return ''
  if (model.pin) return model.pin
  if (model.auto === 'random') return labels.random || 'random'
  return labels.autoOrder ? labels.autoOrder(model.auto) : String(model.auto ?? '')
}

/** 详情页的逐 key 行：config.keys 里有的 key 一行，带值、来源、note 与不生效标记。 */
export function detailKeyRows(config, labels = {}) {
  const keys = config?.keys || {}
  return AGENT_KEYS.filter((key) => keys[key]).map((key) => {
    const entry = keys[key]
    return {
      key,
      label: labels.keyLabel ? labels.keyLabel(key) : key,
      value: displayValue(entry.value),
      source: entry.source === 'agent' ? 'agent' : 'system',
      note: entry.note || '',
      active: entry.active !== false,
    }
  })
}

/** 「被谁用着」的一行摘要。 */
export function usedSummary(used) {
  const parts = []
  if (used?.integration) parts.push('integration')
  if (used?.assistant) parts.push('assistant')
  if (used?.sessions) parts.push(`${used.sessions} sessions`)
  if (used?.running_tasks) parts.push(`${used.running_tasks} running`)
  return parts.join(' · ')
}
