// 接入/值守设置页的 agent 下拉与「定义了就锁定」（票 06，spec 0116 §6）。
// 与 Chat.vue 共用主 agent 的名字和 agent 列表接口；这里只做纯函数，便于 node --test。
import { MAIN_AGENT_NAME } from './agentComplete.js'

// 下拉的第一项永远是主 agent（保存时空串），后面是系统 agent、项目 agent 与
// 远程 A2A agent（票 15，spec 0149 §5：接入/值守设置同样可选远程，带 A2A 徽标）。
export function slotAgentOptions(items, labels) {
  const { main, project, system, remote } = labels || {}
  return [
    { name: '', label: main || MAIN_AGENT_NAME, source: 'main', icon: '🤖', ok: true },
    ...(items || []).map((a) => {
      const isRemote = a.source === 'remote' || a.kind === 'remote'
      return {
        name: a.name, label: a.display_name || a.name, icon: a.icon || '🤖',
        source: isRemote ? 'remote' : (a.source === 'project' ? 'project' : 'system'),
        remote: isRemote, remoteUrl: (a.remote && a.remote.url) || '',
        ok: a.ok !== false, description: a.description || '',
        sourceLabel: isRemote ? (remote || '远程 A2A')
          : (a.source === 'project' ? project : system),
      }
    }),
  ]
}

// 只有 agent 在这个位置定义、且在这里确实生效的 key 才锁住设置项：
// 定义了但被硬限制收掉的项（如接入的 vision、值守的 schedules）仍按位置规则走。
export function isCovered(config, key) {
  const entry = config?.keys?.[key]
  return !!(entry && entry.source === 'agent' && entry.active !== false)
}

// 🚫 的悬停文字只用「图标 名字」，不插文字、不改变这一项的长宽。
export function coveredName(info, mainLabel, fallback = '') {
  const shown = info && (info.display_name || info.name)
  if (!shown) return fallback || mainLabel || ''
  return `${info.icon || '🤖'} ${shown}`
}

// agent 定义的 model 显示成设置页表单的同一份取值（与 GET /models 的 id 对齐）。
export function modelChoice(model, models) {
  if (!model || typeof model !== 'object') return ''
  if (model.pin) {
    const found = (models || []).find((m) => `${m.provider_name}/${m.model}` === model.pin)
    return found ? `model:${found.id}` : ''
  }
  if (model.auto) return `auto:${model.auto}`
  return ''
}
