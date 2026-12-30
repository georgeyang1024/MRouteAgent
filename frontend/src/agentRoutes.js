// Agents 页路由纯逻辑（票 09；ADR 0144 §6、spec §8.1）：旧地址改写与页签归一。
// 不 import vue，node --test 直接可测；App.vue 在 hashchange 与首载时调用
// normalizeHash，用 history.replaceState 就地改写（后退不回到旧地址）。

/** 「智能体」页的六个页签（顺序即 subnav 顺序，ADR 0144 §6）。 */
export const AGENT_TABS = ['custom', 'subagents', 'tasks', 'mcp', 'a2a', 'a2a-sessions']

/** 把地址按 `/` 拆段（去掉 `#` 与空段）。 */
export function hashParts(h) {
  return (h || '').replace(/^#\/?/, '').split('/').filter(Boolean)
}

/**
 * 旧地址 → 新地址；返回 '' 表示无需改写。
 * - `#/settings/agents` → `#/agents/custom`，`#/settings/task` → `#/agents/subagents`
 * - `#/tasks`、`#/tasks/<回执>` → `#/agents/tasks`（带回执）
 * - `#/mcp` → `#/agents/mcp`；`#/settings/a2a` → `#/agents/a2a`
 * - `#/agents/servers` → `#/settings/mcp`（MCP 设置留在系统设置）
 * - `#/agents`（无页签）与未知页签 → `#/agents/custom`
 */
export function normalizeHash(h) {
  const parts = hashParts(h)
  const to =
    parts[0] === 'tasks' ? ['#', 'agents', 'tasks', ...parts.slice(1)]
    : parts[0] === 'mcp' ? ['#', 'agents', 'mcp']
    : parts[0] === 'settings' && parts[1] === 'agents' ? ['#', 'agents', 'custom']
    : parts[0] === 'settings' && parts[1] === 'task' ? ['#', 'agents', 'subagents']
    : parts[0] === 'settings' && parts[1] === 'a2a' ? ['#', 'agents', 'a2a']
    : parts[0] === 'agents' && parts[1] === 'servers' ? ['#', 'settings', 'mcp']
    : parts[0] === 'agents' && !AGENT_TABS.includes(parts[1] || '') ? ['#', 'agents', 'custom']
    : null
  return to ? to.join('/') : ''
}
