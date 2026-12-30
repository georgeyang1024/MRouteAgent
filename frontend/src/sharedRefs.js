// 共享文件在面板侧的纯逻辑（票 11，ADR 0143）：地址拼装、预览类型、复制链接、
// 发送闸门、大小格式化。不 import vue，node --test 直接可测。识别与替换用例与
// 后端共用 tests/shared_refs.json（契约见 docs/specs/0142-a2a-shared-files.md
// §4.5/§4.6/§8.3，界面见 docs/design/ui-spec-a2a-shared-files.md §6）。

/** 相对路径逐段 encodeURIComponent，保留 `/` 分隔。 */
export function encodePath(path) {
  return String(path ?? '').split('/').map(encodeURIComponent).join('/')
}

/** 共享文件的地址：`/shared/<share_id>/<相对路径>`；base 一般是 ''（同源）。 */
export function sharedUrl(shareId, path, base = '') {
  return `${base}/shared/${shareId}/${encodePath(path)}`
}

/** 复制链接用的主机：public_url 非空用它（去尾部 /），否则当前访问地址（§6.3）。 */
export function copyBase(publicUrl, origin) {
  const saved = String(publicUrl || '').trim()
  return (saved || origin || '').replace(/\/+$/, '')
}

/** 已认出的相对路径 → 完整 /shared 地址的映射表：md.js 的 sharedLinks 选项用
 *  它把正文里的出现画成链接；share_id 为空串（请求没带有效令牌）时不给任何映射，
 *  回复保持纯文字（§4.6）。 */
export function sharedLinkMap(paths, shareId, base = '') {
  const map = {}
  if (!shareId) return map
  for (const p of paths || []) {
    if (typeof p === 'string' && p && !(p in map)) map[p] = sharedUrl(shareId, p, base)
  }
  return map
}

/** 从 `/shared/<share_id>/<相对路径>` 的 href 取回相对路径；取不回返回 ''。 */
export function pathFromHref(href) {
  const m = String(href || '').match(/^\/shared\/[^/]+\/(.*)$/)
  if (!m) return ''
  try {
    return m[1].split('/').map(decodeURIComponent).join('/')
  } catch {
    return ''
  }
}

// -- 预览层（§6.3）：按扩展名分类，决定主体用什么预览 ---------------------------

const IMAGE = /\.(png|jpe?g|jfif|gif|webp|avif|bmp|ico|svg)$/i
const AUDIO = /\.(mp3|wav|ogg|m4a|flac|aac)$/i
const VIDEO = /\.(mp4|webm|mov|m4v|ogv)$/i
const PDF = /\.pdf$/i
const HTML = /\.(html?)$/i
const MARKDOWN = /\.(md|markdown)$/i
// 文本/代码一类：预览层交给服务端包装页（自带深浅配色的 <pre>）；大文件由
// 服务端回原文，这里只管分类。
const TEXT = /\.(txt|json|ndjson|css|js|mjs|cjs|ts|tsx|jsx|py|pyw|yml|yaml|xml|sh|bash|zsh|log|csv|tsv|ini|conf|cfg|toml|sql|c|h|cpp|hpp|cs|go|rs|java|rb|php|lua|pl|ps1|bat|r|swift|kt|scala|vue|svelte|env|gitignore|editorconfig|dockerfile|makefile|cmake|lock)$/i

/** 一个共享文件在预览层里的类型：image/audio/video/pdf/html/markdown/text/other。 */
export function previewKind(path) {
  const p = String(path ?? '')
  if (PDF.test(p)) return 'pdf'
  if (IMAGE.test(p)) return 'image'
  if (AUDIO.test(p)) return 'audio'
  if (VIDEO.test(p)) return 'video'
  if (HTML.test(p)) return 'html'
  if (MARKDOWN.test(p)) return 'markdown'
  if (TEXT.test(p)) return 'text'
  return 'other'
}

/** HTML 与 Markdown 的预览都走服务端包装页 + 沙箱 iframe（不放 allow-same-origin）。 */
export function iframeKinds() {
  return ['html', 'markdown', 'text']
}

/** 文件多大怎么显示：B/KB/MB/GB，一位小数（100 以上取整）。 */
export function fmtBytes(n) {
  let v = Number(n)
  if (!Number.isFinite(v) || v < 0) v = 0
  if (v < 1024) return Math.round(v) + ' B'
  const units = ['KB', 'MB', 'GB', 'TB']
  let i = -1
  do {
    v /= 1024
    i++
  } while (v >= 1024 && i < units.length - 1)
  return (v >= 100 ? Math.round(v) : Math.round(v * 10) / 10) + ' ' + units[i]
}

/** 路径的最后一段（文件名），两种分隔符都认。 */
export function baseName(path) {
  const parts = String(path ?? '').split(/[\\/]/).filter((x) => x !== '')
  return parts.length ? parts[parts.length - 1] : String(path ?? '')
}

/** 路径去掉最后一段的目录部分（没有目录返回 ''）。 */
export function dirName(path) {
  const parts = String(path ?? '').split(/[\\/]/).filter((x) => x !== '')
  parts.pop()
  return parts.join('/')
}

// -- 发送闸门（§6.1，ux-review H2）---------------------------------------------

/** 发送前的共享文件闸门：'' 可发；'uploading' 还有胶囊在上传；'compact' 压缩指令
 *  带文件；数字是 error 胶囊个数（不随消息发出，须先点 × 移除）；'needText' 有
 *  共享文件但没文字。 */
export function sfSendBlock(sfs, hasText, isCompact) {
  const list = sfs || []
  if (list.some((s) => s.status === 'uploading' || s.status === 'shrinking')) return 'uploading'
  if (isCompact && list.length) return 'compact'
  const failed = list.filter((s) => s.status === 'error').length
  if (failed) return failed
  if (list.length && !hasText) return 'needText'
  return ''
}

/** 发送请求体里的 shared_files：按胶囊顺序取已完成项的相对路径。 */
export function sfPaths(sfs) {
  return (sfs || []).filter((s) => s.status === 'done' && s.path).map((s) => s.path)
}

/** 一个待上传文件该去哪：'image'（/api/attachments 附件）、'shared'（共享文件
 *  上传）、'heic'/'svg'/'dir'（拒绝并提示）。图片一律走附件（含开关未开启时，
 *  发送闸门另有 vision 提示）；其余非图片一律共享文件（ux-review M4，浏览器与
 *  桌面版一致）。 */
export function routeUpload(file) {
  if (file?.isDirectory === true) return 'dir'
  const type = String(file?.type || '').toLowerCase()
  const name = String(file?.name || '')
  if (/^image\/hei[cf]/.test(type) || /\.(heic|heif|heics|heifs)$/i.test(name)) return 'heic'
  if (type.startsWith('image/svg') || /\.(svg|svgz)$/i.test(name)) return 'svg'
  if (type.startsWith('image/')) return 'image'
  if (!type && /\.(png|jpe?g|jfif|pjpeg|pjp|gif|webp|bmp|dib|ico|avif|apng|tiff?)$/i.test(name)) return 'image'
  return 'shared'
}
