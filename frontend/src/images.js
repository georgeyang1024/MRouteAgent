// Images in the panel (ADR 0053): what the composer accepts, how it shrinks an
// image before uploading it, how a draft keeps its images, and the thumbnail
// box. The rules are pure functions so node --test can check them; the canvas
// work at the bottom runs in the browser only and touches no DOM at import.

/** The longest side an uploaded image may have; larger ones are scaled down. */
export const MAX_SIDE = 1200
/** A shrunk image stays PNG up to this size; above it, it becomes a JPEG. */
export const PNG_LIMIT = 1024 * 1024
export const JPEG_QUALITY = 0.85
/** Images one message may carry; the server refuses a sixth. */
export const MAX_IMAGES = 5

/** The size an image is drawn at: the longest side at most `max`, the aspect
 *  ratio kept, never cropped or padded, never scaled up. */
export function fitSize(width, height, max = MAX_SIDE) {
  const w = Math.max(1, Math.round(Number(width) || 0))
  const h = Math.max(1, Math.round(Number(height) || 0))
  const longest = Math.max(w, h)
  if (longest <= max) return { width: w, height: h }
  const scale = max / longest
  // the longest side lands exactly on `max`; the other is rounded, at least 1
  return w >= h
    ? { width: max, height: Math.max(1, Math.round(h * scale)) }
    : { width: Math.max(1, Math.round(w * scale)), height: max }
}

/** The format a shrunk image is uploaded in, given the size of its PNG. */
export function pickFormat(pngBytes) {
  return pngBytes <= PNG_LIMIT ? 'image/png' : 'image/jpeg'
}

const HEIC = /\.(heic|heif|heics|heifs)$/i
const SVG = /\.(svg|svgz)$/i
// Files a browser hands over without a type (some drops on Windows) are
// recognised by their extension.
const RASTER = /\.(png|jpe?g|jfif|pjpeg|pjp|gif|webp|bmp|dib|ico|avif|apng|tiff?)$/i

/** What the composer does with a pasted, dropped or picked file:
 *  'dir' (a folder — not supported in the panel, spec 0103), 'image' (shrink and
 *  upload), 'heic' or 'svg' (refused, not supported), 'other' (not an image at all —
 *  it becomes a file reference uploaded to POST /api/files). */
export function classifyFile(file) {
  // A dropped folder arrives as a directory entry (webkitGetAsEntry), which has no
  // type; the browser tab has no path for it, so it is refused up front.
  if (file?.isDirectory === true) return 'dir'
  const type = String(file?.type || '').toLowerCase()
  const name = String(file?.name || '')
  if (/^image\/hei[cf]/.test(type) || HEIC.test(name)) return 'heic'
  if (type.startsWith('image/svg') || SVG.test(name)) return 'svg'
  if (type.startsWith('image/')) return 'image'
  if (!type && RASTER.test(name)) return 'image'
  return 'other'
}

/** The same classes for a path instead of a File: the desktop window hands
 *  over full local paths (spec 0103), and there only the extension can tell. */
export function classifyPath(path) {
  const name = String(path ?? '')
  if (HEIC.test(name)) return 'heic'
  if (SVG.test(name)) return 'svg'
  if (RASTER.test(name)) return 'image'
  return 'other'
}

/** Where one adopted file goes, given whether the image switch is on (spec 0103):
 *  'image' (an /attachments upload), 'file' (a file reference), 'refused' (HEIC/SVG,
 *  unsupported in either position), or 'dir' (a folder, noted once per drop). With
 *  the switch off an image becomes a plain file reference — `asFile` marks the batch
 *  so the composer can show its pure note; nothing is held back. With it on, an
 *  image is an attachment exactly as before. */
export function routeFile(kind, visionOn) {
  if (kind === 'dir') return { route: 'dir', asFile: false }
  if (kind === 'heic' || kind === 'svg') return { route: 'refused', asFile: false }
  if (kind === 'image' && visionOn) return { route: 'image', asFile: false }
  return { route: 'file', asFile: kind === 'image' }
}

/** One image as a draft keeps it: id and size only. */
function draftImage(im) {
  return { id: im.id, width: Math.max(0, Number(im.width) || 0), height: Math.max(0, Number(im.height) || 0) }
}

/** One shared file as a draft keeps it: relative path, size and shown name (票 11).
 *  Only uploads that finished (status done with a path) survive a draft. */
function draftShared(sf) {
  return { path: String(sf.path || ''), size: Number(sf.size) || 0, name: String(sf.name || '') }
}

/** A session's unsent draft in the form localStorage keeps: the plain text when
 *  there is nothing but text (what older panels stored), else
 *  { text, images, shared }. '' means nothing to keep. */
export function packDraft(text, images, shared = []) {
  const imgs = (images || []).filter((im) => im && typeof im.id === 'string' && im.id).map(draftImage)
  const sfs = (shared || []).filter((s) => s && s.status === 'done' && s.path).map(draftShared)
  if (!imgs.length && !sfs.length) return text || ''
  const out = { text: text || '', images: imgs }
  if (sfs.length) out.shared = sfs // 没有共享文件时不写键，与旧面板的存法一致
  return out
}

/** The stored draft back as { text, images, shared }, whichever form it was kept in. */
export function unpackDraft(value) {
  if (typeof value === 'string') return { text: value, images: [], shared: [] }
  if (value && typeof value === 'object') {
    const images = Array.isArray(value.images)
      ? value.images.filter((im) => im && typeof im.id === 'string' && im.id).map(draftImage)
      : []
    const shared = Array.isArray(value.shared)
      ? value.shared.filter((s) => s && typeof s.path === 'string' && s.path).map(draftShared)
      : []
    return { text: typeof value.text === 'string' ? value.text : '', images, shared }
  }
  return { text: '', images: [], shared: [] }
}

/** The images a task row carries, as [{ id, width, height, missing }]. A session
 *  read lists them with their sizes; a bare task read may still hold the stored
 *  JSON list of ids, whose sizes are then unknown. */
export function taskImages(task) {
  let raw = task?.attachments
  if (typeof raw === 'string') {
    try { raw = JSON.parse(raw) } catch { raw = [] }
  }
  if (!Array.isArray(raw)) return []
  return raw
    .map((im) => (typeof im === 'string' ? { id: im } : im))
    .filter((im) => im && typeof im.id === 'string' && im.id)
    .map((im) => ({ ...draftImage(im), missing: !!im.missing }))
}

/** The box a thumbnail is drawn in: `size` high, as wide as the aspect ratio
 *  says within [size/2, size*2.5]; square when the size is unknown. A missing
 *  image's grey placeholder takes the same box. */
export function thumbBox(width, height, size = 72) {
  const w = Number(width) || 0
  const h = Number(height) || 0
  if (w <= 0 || h <= 0) return { width: size, height: size }
  const wide = Math.round((size * w) / h)
  return { width: Math.min(Math.round(size * 2.5), Math.max(Math.round(size / 2), wide)), height: size }
}

// -- browser only ---------------------------------------------------------------

/** Decode a file the browser can read. Throws when it cannot. */
async function decode(file) {
  if (typeof createImageBitmap === 'function') {
    try {
      // upright as the camera meant it (EXIF orientation), like <img> shows it
      return await createImageBitmap(file, { imageOrientation: 'from-image' })
    } catch {} // an older browser, or a format only <img> decodes
  }
  const url = URL.createObjectURL(file)
  try {
    const img = new Image()
    img.src = url
    await img.decode()
    return img
  } finally {
    URL.revokeObjectURL(url)
  }
}

function toBlob(canvas, type, quality) {
  return new Promise((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('encode failed'))), type, quality))
}

/** Shrink an image for upload (ADR 0053): longest side at most 1200, aspect
 *  kept; PNG when that stays within 1 MB, else JPEG at 0.85 on a white ground
 *  (JPEG has no transparency). Every format the browser decodes — GIF and BMP
 *  included — comes out as one of the two. Returns { blob, width, height }. */
export async function shrinkImage(file) {
  const src = await decode(file)
  try {
    const { width, height } = fitSize(src.width || src.naturalWidth, src.height || src.naturalHeight)
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d')
    ctx.imageSmoothingEnabled = true
    ctx.imageSmoothingQuality = 'high'
    ctx.drawImage(src, 0, 0, width, height)
    let blob = await toBlob(canvas, 'image/png')
    if (pickFormat(blob.size) === 'image/jpeg') {
      ctx.globalCompositeOperation = 'destination-over' // the white goes under what is drawn
      ctx.fillStyle = '#ffffff'
      ctx.fillRect(0, 0, width, height)
      blob = await toBlob(canvas, 'image/jpeg', JPEG_QUALITY)
    }
    return { blob, width, height }
  } finally {
    src.close?.()
  }
}
