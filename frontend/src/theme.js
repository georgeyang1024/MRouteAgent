import { ref } from 'vue'

// Colour theme: 'auto' follows the system, 'light' and 'dark' override it.
// The choice lives in localStorage; index.html applies it before the first
// paint, so a reload does not flash the other theme.
const THEME_KEY = 'mrouteagent-theme'
const ORDER = ['auto', 'light', 'dark']

function stored() {
  try {
    const value = localStorage.getItem(THEME_KEY)
    return ORDER.includes(value) ? value : 'auto'
  } catch {
    return 'auto'
  }
}

export const theme = ref(stored())

export function setTheme(value) {
  theme.value = ORDER.includes(value) ? value : 'auto'
  // style.css keys on the attribute; without it the system setting decides.
  if (theme.value === 'auto') document.documentElement.removeAttribute('data-theme')
  else document.documentElement.setAttribute('data-theme', theme.value)
  try {
    if (theme.value === 'auto') localStorage.removeItem(THEME_KEY)
    else localStorage.setItem(THEME_KEY, theme.value)
  } catch {}
}

/** Step to the next theme: auto → light → dark → auto. */
export function cycleTheme() {
  setTheme(ORDER[(ORDER.indexOf(theme.value) + 1) % ORDER.length])
}

export const THEME_MODES = ORDER
export const THEME_ICON = { auto: '🖥️', light: '☀️', dark: '🌙' }
