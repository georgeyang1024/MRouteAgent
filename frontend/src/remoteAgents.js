// 远程 A2A 自定义 Agent 的前端纯逻辑（票 15，spec 0149 §1/§2/§5）：
// 表单校验、POST/PUT payload、probe 结果、远程标识。不依赖浏览器与 Vue，
// node --test 直接测；视图只把结果画出来。

/** 后端只收这两个协议值（spec §1）。 */
export const REMOTE_PROTOCOLS = ['0.3.0', '1.0']

/** agent 名规则与 agents.name_problem 对齐：字母/数字/连字符/下划线，≤64。 */
const NAME_RE = /^[A-Za-z0-9_-]{1,64}$/

/** 地址问题 → i18n key 尾段（'' = 没问题）。规则见 spec §1：
 *  http(s)://主机[:端口][/路径前缀]；拒凭据/查询/片段/空白/引号/反斜杠/括号/控制字符。 */
export function remoteUrlProblem(raw) {
  const url = String(raw || '').trim()
  if (!url) return 'empty'
  // 控制字符、空白、引号、反斜杠、括号一律不要
  if (/[\\\s"'\x00-\x1f()]/.test(url)) return 'chars'
  if (url.includes('#')) return 'fragment'
  if (url.includes('?')) return 'query'
  const m = /^https?:\/\/(.+)$/.exec(url)
  if (!m) return 'scheme'
  const rest = m[1]
  if (rest.includes('@')) return 'credentials'
  // 主机：普通名/IP（v4 或带端口的写法），IPv6 用方括号；端口 1–5 位数字且 ≤65535
  const m2 = /^([A-Za-z0-9._-]+|\[[0-9a-fA-F:.]+\])(?::(\d{1,5}))?(?:\/[^\s]*)?$/.exec(rest)
  if (!m2) return 'host'
  const port = m2[2]
  if (port && Number(port) > 65535) return 'host'
  return ''
}

/** 归一化保存与比较：去首尾空白与结尾的斜杠。非法输入原样返回，交给校验拦。 */
export function normalizeRemoteUrl(raw) {
  return String(raw || '').trim().replace(/\/+$/, '')
}

/** agent 名问题（'' = 没问题）。新建才填名字；编辑不传 name。 */
export function remoteNameProblem(raw) {
  return NAME_RE.test(String(raw || '')) ? '' : 'name'
}

/** 整张表单的问题表：每个字段给 i18n key 尾段，'' = 没问题。 */
export function remoteFormProblems(form, { withName = true } = {}) {
  const f = form || {}
  const out = { name: '', display_name: '', icon: '', description: '', url: '', protocol: '', token: '' }
  if (withName) out.name = remoteNameProblem(f.name)
  out.display_name = String(f.display_name || '').length > 60 ? 'display_name' : ''
  out.icon = String(f.icon || '').length > 8 ? 'icon' : ''
  out.description = String(f.description || '').length > 200 ? 'description' : ''
  out.url = remoteUrlProblem(f.url)
  out.protocol = REMOTE_PROTOCOLS.includes(f.protocol) ? '' : 'protocol'
  out.token = String(f.token || '').length > 512 ? 'token' : ''
  return out
}

/** 表单能不能提交：名字字段只在新建时参与。 */
export function remoteFormOk(form, opts) {
  return Object.values(remoteFormProblems(form, opts)).every((p) => !p)
}

/** 测试连接只要求地址与协议（可以先测再起名，ux-review R2）。 */
export function remoteProbeOk(form) {
  const f = form || {}
  return remoteUrlProblem(f.url) === '' && REMOTE_PROTOCOLS.includes(f.protocol)
    && String(f.token || '').length <= 512
}

/** POST /api/agents/remote 的 body（spec §2）：token 空就不带。 */
export function remoteCreatePayload(form) {
  const f = form || {}
  const body = {
    name: String(f.name || '').trim(),
    display_name: String(f.display_name || '').trim(),
    icon: String(f.icon || '').trim() || '🤖',
    description: String(f.description || '').trim(),
    url: normalizeRemoteUrl(f.url),
    protocol: f.protocol || '1.0',
  }
  const token = String(f.token || '')
  if (token) body.token = token
  return body
}

/** PUT /api/agents/remote/{name} 的 body（spec §2）：缺省字段保留；
 *  编辑令牌留空＝不改（不带 token），显式勾「清除令牌」＝发空串。 */
export function remoteUpdatePayload(form, { clearToken = false } = {}) {
  const f = form || {}
  const body = {
    display_name: String(f.display_name || '').trim(),
    icon: String(f.icon || '').trim() || '🤖',
    description: String(f.description || '').trim(),
    url: normalizeRemoteUrl(f.url),
    protocol: f.protocol || '1.0',
  }
  if (clearToken) body.token = ''
  else if (String(f.token || '')) body.token = String(f.token)
  return body
}

/** 列表/胶囊上的 A2A 协议徽标文字（spec §5：`A2A 0.3.0` / `A2A 1.0`）。 */
export function remoteBadge(protocol) {
  return 'A2A ' + (REMOTE_PROTOCOLS.includes(protocol) ? protocol : '1.0')
}

/** 这一条 agent 是不是远程项（GET /api/agents 的合并输出，spec §2）。 */
export function isRemoteAgent(item) {
  return !!(item && (item.source === 'remote' || item.kind === 'remote'))
}

/** 会话当前 agent 是否远程：agent_info 里任一远程标记都算（后端落地前/后都稳）。 */
export function isRemoteSession(info) {
  return !!(info && (info.kind === 'remote' || info.source === 'remote' || info.remote))
}

/** probe 结果的 reason → i18n key 尾段；未知 reason 一律按 other（spec §2）。 */
const PROBE_REASONS = ['url', 'timeout', 'connect', 'dns', 'tls', 'certificate',
  'redirect', 'status', 'not_card', 'protocol_mismatch', 'unauthorized', 'other']
export function probeReasonKey(reason) {
  return PROBE_REASONS.includes(reason) ? reason : 'other'
}

/** probe 成功后的名片摘要行：名字、协议版本、说明与技能数（spec §5）。 */
export function probeSummary(card) {
  const c = card || {}
  const lines = []
  if (c.name) lines.push(c.name)
  const version = c.version || c.protocol || ''
  if (version) lines.push('A2A ' + version)
  if (c.description) lines.push(c.description)
  const skills = Array.isArray(c.skills) ? c.skills.length : 0
  if (skills) lines.push(String(skills))
  return lines
}
