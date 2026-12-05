// Copying text to the clipboard from anywhere in the panel (ADR 0056).
// navigator.clipboard exists only on https and localhost; the panel is also
// opened over plain http on the LAN, where it is missing, so the old way — a
// hidden textarea and document.execCommand('copy') — stands in for it, and
// also when the modern call is refused. Resolves true when the text was copied.
export async function copyText(text, env = globalThis) {
  const value = String(text ?? '')
  const clip = env.navigator?.clipboard
  if (clip?.writeText && env.isSecureContext !== false) {
    try {
      await clip.writeText(value)
      return true
    } catch { /* refused (focus, permissions): try the old way */ }
  }
  return copyByCommand(value, env.document)
}

function copyByCommand(value, doc) {
  if (!doc?.body || typeof doc.execCommand !== 'function') return false
  const area = doc.createElement('textarea')
  area.value = value
  area.setAttribute('readonly', '')
  // On screen but out of sight: an element that is not rendered cannot be selected.
  area.style.position = 'fixed'
  area.style.top = '0'
  area.style.left = '0'
  area.style.opacity = '0'
  area.style.pointerEvents = 'none'
  const active = doc.activeElement
  doc.body.appendChild(area)
  area.focus()
  area.select()
  let ok = false
  try {
    ok = doc.execCommand('copy')
  } catch {
    ok = false
  }
  doc.body.removeChild(area)
  if (active && typeof active.focus === 'function') active.focus()
  return ok
}
