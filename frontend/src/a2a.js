// A2A 面板页的纯逻辑（票 10）：地址拼装、开关落到哪个接口、预览参数、
// 调用示例。不 import vue，node --test 直接可测；接口契约见
// docs/specs/0142-a2a-shared-files.md §5，界面见 docs/design/ui-spec-a2a-shared-files.md §3–§4。

/** 对外地址前缀：填了 public_url 用它（去尾部斜杠），否则按当前访问地址生成。 */
export function a2aBase(publicUrl, origin) {
  const saved = (publicUrl || '').trim()
  return (saved || origin || '').replace(/\/+$/, '')
}

/** 自加目录：`GET <base>/a2a/agents`（ADR 0142）。 */
export const directoryUrl = (base) => base + '/a2a/agents'

/** 名片地址：通用 Agent 在根 `.well-known` 下，自定义 Agent 挂在自己的接口路径下。 */
export function cardUrl(base, name, isMain) {
  return isMain ? base + '/.well-known/agent-card.json' : `${base}/a2a/agents/${name}/.well-known/agent-card.json`
}

/** 任务接口地址：`<base>/a2a/agents/<agent 名字>`。 */
export const endpointUrl = (base, name) => `${base}/a2a/agents/${name}`

/** 从服务端给的名片地址推回任务接口地址（名片永远长在接口路径的
 *  `/.well-known/agent-card.json` 下；通用 Agent 的名片在根下）。 */
export function endpointFromCard(cardUrlText) {
  return (cardUrlText || '').replace(/\/\.well-known\/agent-card\.json$/, '')
}

/** 行是否可拨开关：定义有误（problems 非空或 status==='error'）禁用；
 * 通用 Agent 行还需管理员令牌。 */
export function toggleBlocked(row, admin) {
  if (row.main) return !admin
  return (row.problems || []).length > 0 || row.status === 'error'
}

/** 开关落到哪个接口（spec §5）：通用 Agent 是系统设置 `a2a_main`；
 * 自定义 Agent 原位改它 YAML 的 `a2a` 键。名字按路径段转义。 */
export function toggleWrite(row, next) {
  return row.main
    ? { path: '/settings', body: { a2a_main: next } }
    : { path: `/agents/system/${encodeURIComponent(row.name)}`, body: { a2a: next } }
}

/** 对外（已发布）且定义无错的 agent，通用 Agent 排第一，其余按接口给的原顺序。
 * 定义有误的行名片/接口都不可用，不进地址行与调用示例（预览页签同规则）。 */
export function publishedAgents(rows) {
  const sound = (r) => !(r.problems || []).length && r.status !== 'error'
  const main = rows.find((r) => r.main && r.a2a && sound(r))
  const rest = rows.filter((r) => !r.main && r.a2a && sound(r))
  return main ? [main, ...rest] : rest
}

/** 顶部「接口地址与用法」的地址行：目录恒有；名片/接口只列对外的，
 * 通用 Agent 排第一；接口地址是纯文本（href 为空）。 */
export function addressRows(rows, base) {
  const out = [{ key: 'directory', url: directoryUrl(base), href: directoryUrl(base) }]
  for (const a of publishedAgents(rows)) {
    const card = a.card_url || cardUrl(base, a.name, a.main)
    out.push({ key: 'card', agent: a.name, url: card, href: card })
    out.push({ key: 'endpoint', agent: a.name, url: endpointUrl(base, a.name), href: null })
  }
  return out
}

/** 「提示词预览」按钮行的 agent 页签：通用 Agent 排第一（不管对外与否），
 * 其后是已对外且定义无错的自定义 Agent。 */
export function previewTabs(rows) {
  const main = rows.find((r) => r.main)
  const tabs = []
  if (main) {
    tabs.push({ kind: 'agent', agent: 'main', name: main.name, icon: main.icon || '🤖', published: !!main.a2a })
  }
  for (const r of rows) {
    if (r.main || !r.a2a || r.status === 'error' || (r.problems || []).length) continue
    tabs.push({ kind: 'agent', agent: r.name, name: r.name, icon: r.icon || '🤖', published: true })
  }
  return tabs
}

/** 提示词预览的查询串：会话按 `?session=`，通用 Agent 固定 `?agent=main`（spec §5）。 */
export function previewQuery(target) {
  return target.kind === 'session'
    ? `session=${encodeURIComponent(target.id)}`
    : `agent=${encodeURIComponent(target.main ? 'main' : target.agent)}`
}

/** 无对外 Agent 时调用示例的目标占位（不再生成指向未对外 main 的具体地址）。 */
export const EXAMPLE_AGENT_PLACEHOLDER = '<agent>'

/** 调用示例的目标：第一个对外 Agent；一个都没有时用 `<agent>` 占位（ui-spec §3.2）。 */
export function exampleAgent(rows) {
  const first = publishedAgents(rows)[0]
  return first ? first.name : EXAMPLE_AGENT_PLACEHOLDER
}

// 方法名与绑定路径以票 02 落地后 SDK 的实际挂载为准；集中在此一处，改这里即可。
export const RPC_SEND_METHOD = 'message/send'
export const HTTP_SEND_PATH = '/v1/message:send'
const DEMO_MESSAGE_ID = '9f8c1b2a-3d4e-4f56-8a90-1b2c3d4e5f60'
const DEMO_CONTEXT_ID = 'c1a2b3d4-5e6f-4a7b-8c9d-0e1f2a3b4c5d'

/** JSON-RPC 调用示例（A2A 1.0）：POST <base>/a2a/agents/<agent>。占位文字由
 * 调用方按界面语言传入，结构集中在此。 */
export function rpcExample({ base, agent, token = '<token>', text, contextNote }) {
  return [
    `POST ${endpointUrl(base, agent)}`,
    'Authorization: Bearer ' + token,
    'A2A-Version: 1.0',
    '',
    JSON.stringify(
      {
        jsonrpc: '2.0',
        id: 1,
        method: RPC_SEND_METHOD,
        params: {
          message: {
            role: 'user',
            parts: [{ kind: 'text', text }],
            messageId: DEMO_MESSAGE_ID,
            contextId: contextNote,
          },
        },
      },
      null,
      2,
    ),
  ].join('\n')
}

/** HTTP+JSON 调用示例（A2A 1.0 的 HTTP+JSON 绑定）。 */
export function httpExample({ base, agent, token = '<token>', text, contextNote }) {
  return [
    `POST ${endpointUrl(base, agent)}${HTTP_SEND_PATH}`,
    'Content-Type: application/json',
    'Authorization: Bearer ' + token,
    'A2A-Version: 1.0',
    '',
    JSON.stringify(
      {
        message: {
          role: 'user',
          parts: [{ kind: 'text', text }],
          messageId: DEMO_MESSAGE_ID,
          contextId: contextNote,
        },
      },
      null,
      2,
    ),
  ].join('\n')
}
