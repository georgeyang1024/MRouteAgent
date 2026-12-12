<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { t } from '../i18n'
import { getToken, refreshPermissions } from '../api'
import { copyText } from '../clipboard'
import UiSelect from '../components/UiSelect.vue'
import { theme } from '../theme'
import { closeIsFinal, keyAction, retryDelay, socketUrl, terminalTheme } from '../terminal'

// The web terminal (ADR 0062): one shell on the service, shared by every
// token ticked for the terminal. This page is only a window onto it: leaving
// the page closes the socket, the shell keeps running.
const host = ref(null)
const shells = ref([])
const shell = ref('')
const running = ref(false)
const connection = ref('connecting') // connecting | open | lost | denied
const error = ref('')

let term = null
let fit = null
let socket = null
let attempt = 0
let retryTimer = null
let disposed = false
let observer = null
let media = null
// xterm answers some of what the shell prints (device attributes, cursor
// position) through the same onData as typing. Answers to the replayed output
// are dropped: the shell asked those questions long ago. Other answers go out
// marked `auto`, and the service passes on only one viewer's (ADR 0062).
let replaying = 0
let userEvent = false
const USER_EVENTS = ['keydown', 'keypress', 'input', 'paste', 'compositionend', 'mousedown', 'mouseup', 'wheel', 'focusin']
function markUser() {
  userEvent = true // xterm turns the event into onData before this microtask runs
  queueMicrotask(() => (userEvent = false))
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

function applyTheme() {
  if (term) term.options.theme = terminalTheme(cssVar)
}

function send(message) {
  if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message))
}

/** Fill the window below the toolbar, then let xterm pick rows and columns. */
function layout() {
  const el = host.value
  if (!el || !fit) return
  el.style.height = Math.max(200, window.innerHeight - el.getBoundingClientRect().top - 20) + 'px'
  try {
    fit.fit()
  } catch {}
}

function note(text) {
  term?.write('\r\n\x1b[2m' + text + '\x1b[0m\r\n')
}

function onMessage(msg) {
  if (msg.type === 'hello') {
    shells.value = msg.shells || []
    shell.value = msg.shell || msg.default || ''
    running.value = !!msg.running
    connection.value = 'open'
    error.value = ''
  } else if (msg.type === 'output') {
    if (msg.replay) {
      replaying++
      term.write(msg.data, () => replaying--)
    } else {
      term.write(msg.data)
    }
  } else if (msg.type === 'state') {
    if (msg.reset) term.reset()
    if (msg.shell) shell.value = msg.shell
    running.value = !!msg.running
    if (msg.running) error.value = ''
    else if (msg.stopped) note(t('terminal.stopped'))
    else if (msg.exit_code !== null && msg.exit_code !== undefined) note(t('terminal.exited', { code: msg.exit_code }))
  } else if (msg.type === 'error') {
    error.value = msg.message
  }
}

function connect() {
  clearTimeout(retryTimer)
  connection.value = attempt ? 'lost' : 'connecting'
  const ws = new WebSocket(socketUrl(window.location))
  socket = ws
  ws.onopen = () => {
    attempt = 0
    ws.send(JSON.stringify({ type: 'auth', token: getToken(), cols: term.cols, rows: term.rows }))
  }
  ws.onmessage = (event) => {
    try {
      onMessage(JSON.parse(event.data))
    } catch {}
  }
  ws.onclose = (event) => {
    if (disposed || socket !== ws) return
    if (closeIsFinal(event.code)) {
      // the token lost the terminal: ask again, and the tab goes away with it
      connection.value = 'denied'
      refreshPermissions()
      return
    }
    connection.value = 'lost'
    retryTimer = setTimeout(connect, retryDelay(attempt++))
  }
}

function start() {
  send({ type: 'start', shell: shell.value })
  term?.focus()
}

function stop() {
  send({ type: 'stop' })
  term?.focus()
}

onMounted(async () => {
  term = new Terminal({
    cursorBlink: true,
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
    fontSize: 13,
    scrollback: 5000,
    theme: terminalTheme(cssVar),
  })
  fit = new FitAddon()
  term.loadAddon(fit)
  term.open(host.value)
  term.attachCustomKeyEventHandler((event) => {
    const action = keyAction(event, term.hasSelection())
    if (action === 'copy') {
      copyText(term.getSelection())
      term.clearSelection()
      event.preventDefault()
      return false
    }
    return action !== 'paste' // the browser pastes, xterm takes it from the paste event
  })
  for (const type of USER_EVENTS) host.value.addEventListener(type, markUser, true)
  term.onData((data) => {
    const auto = !userEvent
    if (auto && replaying) return
    if (running.value) send(auto ? { type: 'input', data, auto: true } : { type: 'input', data })
    else if (!auto && data === '\r' && connection.value === 'open') start() // Enter after the shell ended
  })
  term.onResize(({ cols, rows }) => send({ type: 'resize', cols, rows }))
  await nextTick()
  layout()
  observer = new ResizeObserver(() => layout())
  observer.observe(host.value)
  window.addEventListener('resize', layout)
  media = window.matchMedia?.('(prefers-color-scheme: dark)')
  media?.addEventListener?.('change', applyTheme)
  connect()
  term.focus()
})

watch(theme, () => nextTick(applyTheme))

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(retryTimer)
  observer?.disconnect()
  window.removeEventListener('resize', layout)
  media?.removeEventListener?.('change', applyTheme)
  socket?.close()
  term?.dispose()
})
</script>

<template>
  <div class="terminal-page">
    <div class="row terminal-bar">
      <UiSelect
        v-model="shell"
        style="width: auto; min-width: 140px"
        :disabled="connection !== 'open' || !shells.length"
        :title="t('terminal.shellHint')"
        :options="shells.map((s) => ({ value: s.id, label: s.label }))"
        @change="start"
      />
      <button :disabled="connection !== 'open'" @click="start">{{ t('terminal.reopen') }}</button>
      <button class="ghost" :disabled="connection !== 'open' || !running" @click="stop">{{ t('terminal.stop') }}</button>
      <span v-if="connection !== 'open'" class="small muted">{{ t('terminal.' + connection) }}</span>
      <span v-if="error" class="small terminal-error">{{ error }}</span>
      <span class="hint small terminal-hint">{{ t('terminal.hint') }}</span>
    </div>
    <div ref="host" class="terminal-host"></div>
  </div>
</template>

<style scoped>
.terminal-bar { margin-bottom: 10px; }
.terminal-bar select { width: auto; min-width: 140px; }
.terminal-error { color: var(--err); }
.terminal-hint { margin: 0 0 0 auto; }
.terminal-host {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px 0 0 8px;
  background: var(--panel);
  overflow: hidden;
}
</style>
