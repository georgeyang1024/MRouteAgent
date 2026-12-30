import { ref } from 'vue'

// Access token. The panel asks for one before it shows anything (see App.vue)
// and keeps it in localStorage, so the question comes up once per browser.
const TOKEN_KEY = 'mrouteagent-token'

/** Whether the panel may be shown: 'checking' while the stored token is being
 * verified, 'in' once the server accepted it, 'out' when one has to be typed. */
export const auth = ref('checking')

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || ''
  } catch {
    return ''
  }
}

function storeToken(value) {
  try {
    if (value) localStorage.setItem(TOKEN_KEY, value)
    else localStorage.removeItem(TOKEN_KEY)
  } catch {}
}

/** What the signed-in token may do besides the ordinary writes (ADR 0061):
 * manage the tokens, use the web terminal. */
export const permissions = ref({ admin: false, terminal: false })

/** Whether the Integrations nav tab is shown (ADR 0057). Shared with the
 * integration settings, so flipping its switch shows or hides the tab at once
 * instead of waiting for a page reload. */
export const integrationsOn = ref(false)

/** 令牌没有「界面操作」权限、登录被 403 挡住时置真（ADR 0146）。 */
export const loginBlocked = ref(false)

/** Whether the Assistant nav tab is shown (ADR 0073); shared with the
 * assistant settings the same way. */
export const assistantOn = ref(false)

/** Ask the server whether a token is valid. Throws when it cannot be reached. */
async function checkToken(token) {
  const res = await fetch('/api/auth/check', { method: 'POST', headers: { Authorization: 'Bearer ' + token } })
  if (res.status === 401) return 'invalid'
  if (res.status === 403) return 'panel-only' // 这个令牌只用于 API 接入，没有界面操作（ADR 0146）
  if (!res.ok) throw new Error(res.statusText || String(res.status))
  let body = {}
  try {
    body = await res.json()
  } catch {}
  permissions.value = { admin: !!body.admin, terminal: !!body.terminal, computer: !!body.computer,
    panel: body.panel === undefined ? true : !!body.panel }
  return 'ok'
}

/** Verify the token kept from an earlier visit. Called once, on page load. */
export async function restoreLogin() {
  const token = getToken()
  loginBlocked.value = false
  try {
    if (token && (await checkToken(token)) === 'ok') return (auth.value = 'in')
    if (token) storeToken('')
  } catch {
    // server unreachable: the login form reports it on the next try
  }
  auth.value = 'out'
}

/** Ask again what the signed-in token may do, after its permissions changed. */
export async function refreshPermissions() {
  const token = getToken()
  if (!token) return
  try {
    const result = await checkToken(token)
    if (result !== 'ok') {
      logout()
      if (result === 'panel-only') loginBlocked.value = true
    }
  } catch {}
}

/** Sign in with a typed token. Returns false when the server rejects it. */
export async function login(token) {
  loginBlocked.value = false
  if (!token) return false
  const result = await checkToken(token)
  if (result !== 'ok') {
    if (result === 'panel-only') loginBlocked.value = true
    return false
  }
  storeToken(token)
  auth.value = 'in'
  return true
}

export function logout() {
  storeToken('')
  permissions.value = { admin: false, terminal: false, computer: false, panel: false }
  auth.value = 'out'
}

async function request(method, path, body, opts = {}) {
  const headers = body === undefined ? {} : { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers.Authorization = 'Bearer ' + token
  const res = await fetch('/api' + path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: opts.signal,
  })
  if (!res.ok) {
    if (res.status === 401) logout() // the token was deleted or reset: back to the login form
    let detail = res.statusText
    try {
      const data = await res.json()
      detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    } catch {}
    throw new Error(detail)
  }
  return res.json()
}

export const api = {
  get: (path, opts = {}) => request('GET', path, undefined, opts),
  post: (path, body = {}) => request('POST', path, body),
  put: (path, body) => request('PUT', path, body),
  del: (path) => request('DELETE', path),
}

/** 生成服务配置（ADR 0091）：GET 只给 api_key_set，密钥原文永不回传；
 * 读写之外只有显式调用的探测会对外发请求，所以探测是 POST。 */
export const getGenerationConfigs = () => api.get('/generation')
export const saveGenerationConfig = (kind, config) => api.put('/generation/' + kind, config)
export const testGenerationConfig = (kind, config) => api.post('/generation/' + kind + '/test', config)
// 恢复默认：服务端删掉这张卡片和密钥，并清掉依赖它的生成开关。
export const deleteGenerationConfig = (kind) => api.del('/generation/' + kind)

/** Upload one image (ADR 0053): a multipart form with a single `file` field,
 * sent with the access token like any write. XMLHttpRequest rather than fetch
 * because it reports upload progress (`onProgress(fraction)`). The browser
 * writes the multipart Content-Type with its boundary itself. Resolves to
 * { id, mime, width, height, bytes }; a refusal rejects with the server's
 * detail and the HTTP status on `status`. */
export function uploadImage(blob, filename, onProgress) {
  return uploadFile('/api/attachments', blob, filename, onProgress)
}

/** 同样的 multipart 上传，发到任意接口：语音输入把录音交给识别也用它（ADR 0060）。 */
export function uploadFile(url, blob, filename, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', url)
    const token = getToken()
    if (token) xhr.setRequestHeader('Authorization', 'Bearer ' + token)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText))
        } catch (e) {
          reject(e)
        }
        return
      }
      if (xhr.status === 401) logout()
      let detail = xhr.statusText || String(xhr.status)
      try {
        const data = JSON.parse(xhr.responseText)
        detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
      } catch {}
      reject(Object.assign(new Error(detail), { status: xhr.status }))
    }
    xhr.onerror = () => reject(Object.assign(new Error('network error'), { status: 0 }))
    const form = new FormData()
    form.append('file', blob, filename)
    xhr.send(form)
  })
}

/** Subscribe to a server-sent event stream. Returns a function that closes it. */
export function listen(path, onEvent) {
  const source = new EventSource('/api' + path)
  source.onmessage = (e) => onEvent(JSON.parse(e.data))
  return () => source.close()
}
