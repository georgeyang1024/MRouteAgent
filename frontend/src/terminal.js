// The web terminal's pieces that need no DOM (ADR 0062): the socket address,
// colours from the panel theme, keyboard copy and paste, reconnect pacing.

// Close codes the service uses; these end the page's tries to reconnect.
export const CLOSE_UNAUTHORIZED = 4401
export const CLOSE_FORBIDDEN = 4403

/** The WebSocket address of the terminal, next to the page itself. */
export function socketUrl(location) {
  return (location.protocol === 'https:' ? 'wss:' : 'ws:') + '//' + location.host + '/api/terminal'
}

/** Whether a close means "do not come back": the token is wrong or lost the terminal. */
export function closeIsFinal(code) {
  return code === CLOSE_UNAUTHORIZED || code === CLOSE_FORBIDDEN
}

/** Wait before the next reconnect: 1 s, 2 s, 4 s … at most 10 s. */
export function retryDelay(attempt) {
  return Math.min(1000 * 2 ** Math.max(0, attempt), 10000)
}

function rgb(color) {
  const hex = /^#([0-9a-f]{6})$/i.exec(color.trim())
  if (!hex) return null
  const n = parseInt(hex[1], 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

/** Whether a colour is dark (relative luminance below the middle). */
export function isDark(color) {
  const c = rgb(color)
  if (!c) return false
  const [r, g, b] = c.map((v) => {
    const s = v / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.4
}

// xterm's own ANSI colours are made for a dark background; on the light theme
// its yellow and white vanish, so it gets colours for a light one.
const LIGHT_ANSI = {
  black: '#000000', red: '#cd3131', green: '#107c10', yellow: '#8a6d00',
  blue: '#0451a5', magenta: '#bc05bc', cyan: '#0598bc', white: '#555555',
  brightBlack: '#666666', brightRed: '#cd3131', brightGreen: '#14a314', brightYellow: '#9a7b00',
  brightBlue: '#0451a5', brightMagenta: '#bc05bc', brightCyan: '#0598bc', brightWhite: '#a5a5a5',
}

/** xterm's theme from the panel's CSS variables; `cssVar(name)` reads one. */
export function terminalTheme(cssVar) {
  const background = cssVar('--panel') || '#ffffff'
  const foreground = cssVar('--text') || '#1c2430'
  const accent = cssVar('--accent')
  const theme = {
    background,
    foreground,
    cursor: foreground,
    cursorAccent: background,
    selectionBackground: rgb(accent || '') ? accent + '59' : 'rgba(127, 127, 127, 0.35)',
  }
  return isDark(background) ? theme : { ...theme, ...LIGHT_ANSI }
}

/** What a key press means besides typing: 'copy' (Ctrl+C with a selection,
 * or Ctrl+Shift+C), 'paste' (Ctrl+V or Ctrl+Shift+V, left to the browser),
 * or null. Ctrl+C without a selection stays an interrupt for the shell;
 * on macOS Cmd+C / Cmd+V already copy and paste. */
export function keyAction(event, hasSelection) {
  if (event.type !== 'keydown' || !event.ctrlKey || event.altKey || event.metaKey) return null
  const key = (event.key || '').toLowerCase()
  if (key === 'c' && (event.shiftKey || hasSelection)) return 'copy'
  if (key === 'v') return 'paste'
  return null
}
