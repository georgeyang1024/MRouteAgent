// 多电脑（ADR 0130 / 规格 0130 票 08）表单与展示的纯函数；node --test 直接测。

export const ALL_BACKENDS = ['mrouteagent', 'dsh', 'pi', 'opencode', 'claude', 'codex']
export const REMOTE_BASE_BACKEND = 'mrouteagent'
export const COMPUTER_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/
export const TARGETS = ['self', 'remote']

/** Where a computer record points: this service (self) or a remote URL. */
export function formTarget(form) {
  return form && form.target === 'self' ? 'self' : 'remote'
}

/** Self-target records only work with terminal CLI backends (ADR 0135). */
export function selfBackendAllowed(backend) {
  return backend !== 'mrouteagent'
}

function uniqueBackends(list) {
  const out = []
  for (const raw of Array.isArray(list) ? list : []) {
    const b = String(raw || '').trim()
    if (b && !out.includes(b)) out.push(b)
  }
  return out
}

/**
 * Backends selectable for a remote computer (ADR 0136 / 2026-12-30 修订):
 * once the remote declared its list (probe → test result → saved record) only
 * what it declared; before that the base protocol backend ``mrouteagent`` is
 * already selectable — every MRouteAgent node declares it (ADR 0134).
 */
export function remoteBackends(probe, testBackends, savedBackends) {
  for (const candidate of [probe, testBackends, savedBackends]) {
    const list = uniqueBackends(candidate)
    if (list.length) return list
  }
  return [REMOTE_BASE_BACKEND]
}

/** New remote records start on the base protocol backend (ADR 0136 修订). */
export function defaultRemoteBackend() {
  return REMOTE_BASE_BACKEND
}

/** 令牌输入为空或带掩码（• / …）表示不改已保存的令牌（规格 AC2）。 */
export function isUnchangedToken(value) {
  const v = String(value ?? '').trim()
  return v === '' || v.includes('•') || v.includes('…')
}

/** 表单校验：返回 i18n key，合规返回空串。editing=true 时标识不可改且令牌可留空。 */
export function validateComputerForm(form, editing = false) {
  const f = form || {}
  const id = String(f.id || '').trim()
  if (!editing && (!id || !COMPUTER_ID_RE.test(id) || id === 'local')) return 'computers.errors.id'
  if (editing && !id) return 'computers.errors.id'
  if (!String(f.name || '').trim()) return 'computers.errors.name'
  if (String(f.name || '').trim().length > 64) return 'computers.errors.name'
  const backend = String(f.backend || 'mrouteagent')
  if (!ALL_BACKENDS.includes(backend)) return 'computers.errors.backend'
  const workdir = String(f.workdir || '').trim()
  if (!workdir || workdir === '/' || /^[A-Za-z]:[\\/]?$/.test(workdir) || !(workdir.startsWith('/') || /^[A-Za-z]:[\\/]/.test(workdir))) return 'computers.errors.workdir'
  if (formTarget(f) === 'self') {
    // 本服务：地址与令牌由服务端自动填（ADR 0135），只需选 CLI 后端。
    return selfBackendAllowed(backend) ? '' : 'computers.errors.selfBackend'
  }
  const rawUrl = String(f.url || '').trim()
  let url
  try {
    url = new URL(rawUrl)
  } catch {
    return 'computers.errors.url'
  }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password
      || (url.pathname !== '/' && url.pathname !== '') || url.search || url.hash) return 'computers.errors.url'
  if (!editing && !String(f.token || '').trim()) return 'computers.errors.token'
  if (String(f.token || '').length > 512) return 'computers.errors.token'
  return ''
}

export function createPayload(form) {
  const f = form || {}
  const target = formTarget(f)
  const out = {
    id: String(f.id || '').trim(),
    name: String(f.name || '').trim(),
    backend: String(f.backend || 'mrouteagent'),
    target,
    workdir: String(f.workdir || '').trim(),
    model: String(f.model || '').trim(),
    enabled: !!f.enabled,
  }
  if (target === 'self') return out
  out.url = String(f.url || '').trim()
  out.token = String(f.token || '').trim()
  return out
}

export function updatePayload(form) {
  const f = form || {}
  const target = formTarget(f)
  const out = {
    name: String(f.name || '').trim(),
    backend: String(f.backend || 'mrouteagent'),
    target,
    workdir: String(f.workdir || '').trim(),
    model: String(f.model || '').trim(),
    enabled: !!f.enabled,
  }
  if (target === 'self') return out
  out.url = String(f.url || '').trim()
  if (!isUnchangedToken(f.token)) out.token = String(f.token).trim()
  return out
}

/** Body of POST /computers/models: asks the target node for the backend's models. */
export function modelsPayload(form) {
  const f = form || {}
  const target = formTarget(f)
  const out = { backend: String(f.backend || 'mrouteagent'), target }
  if (target !== 'self') out.url = String(f.url || '').trim()
  if (f.originalId) out.id = String(f.originalId).trim()
  if (target !== 'self' && !isUnchangedToken(f.token)) out.token = String(f.token).trim()
  return out
}

/** Body of POST /computers/probe: hello-only, asks the target which backends it declares. */
export function probePayload(form) {
  const f = form || {}
  const target = formTarget(f)
  const out = { target }
  if (target !== 'self') out.url = String(f.url || '').trim()
  if (f.originalId) out.id = String(f.originalId).trim()
  if (target !== 'self' && !isUnchangedToken(f.token)) out.token = String(f.token).trim()
  return out
}

export function testPayload(form) {
  const f = form || {}
  const target = formTarget(f)
  const out = {
    backend: String(f.backend || 'mrouteagent'),
    target,
  }
  if (target !== 'self') {
    out.url = String(f.url || '').trim()
    if (!isUnchangedToken(f.token)) out.token = String(f.token).trim()
  }
  out.workdir = String(f.workdir || '').trim()
  if (f.id) out.id = String(f.id).trim()
  return out
}

export function statusClass(status) {
  if (status === 'online') return 'online'
  if (status === 'offline') return 'offline'
  if (['unauthorized', 'incompatible', 'error'].includes(status)) return 'warn'
  if (status === 'disabled') return 'disabled'
  return ''
}

/** 测试连接结果 → 展示色：成功 ok；连接类失败 bad；权限/不兼容/目录/自指 warn。 */
export function testResultClass(code) {
  if (code === 'ok') return 'ok'
  if (['unreachable', 'timeout', 'unauthorized', 'forbidden'].includes(code)) return 'bad'
  return 'warn'
}

export function outputUrl(taskId, name) {
  const rel = String(name || '').split('/').map(encodeURIComponent).join('/')
  return `/api/tasks/${encodeURIComponent(taskId)}/computer-outputs/${rel}`
}

export function backendLabel(backend, labels = {}) {
  return labels[backend] || backend
}

/** Why a backend cannot be selected on this node / connected computer. */
export function backendUnavailableReason(backend, supported = ALL_BACKENDS) {
  if (supported.includes(backend)) return ''
  if (backend === 'claude') return 'notInstalled'
  return 'notDetected'
}
