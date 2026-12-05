// Following a stored trace over server-sent events (ADR 0019, ADR 0048).
// Plain JavaScript, no Vue: the chat and the task page share it, and the
// tests run it under node with a fake EventSource and fake timers.

const BACKOFF_MS = [1000, 2000, 4000, 8000, 10000]
const DOWN_NOTICE_MS = 3000

/**
 * Subscribe to a trace stream and keep it going until `stop()`.
 *
 * - The stored backlog is paged: a batch that arrives full (`limit` stored
 *   events before `caught_up`) is closed and the next one opened with
 *   `after=<last id>`; only the batch that is not full reports `caught_up`.
 * - A dropped connection is closed and opened again by us, not by the
 *   browser, after a backoff of 1, 2, 4, 8, then 10 seconds, with `after` set
 *   to the last stored event seen — so nothing is replayed.
 * - A stored event whose id is not above the last one seen is dropped.
 *
 * Callbacks:
 *   onEvent(ev)            every event except the `caught_up` marker
 *   onCaughtUp({ initial }) the stored backlog has arrived: `initial` the
 *                          first time, false after a reconnect has caught up
 *   onDown(bool)           true once the connection has been down for
 *                          `downNoticeMs`, false when it is back
 *
 * `limit` null means the endpoint does not page (the task stream).
 */
export function followTrace({
  path, onEvent, onCaughtUp = () => {}, onDown = () => {}, limit = 500, after = 0,
  EventSourceImpl = globalThis.EventSource, setTimer = setTimeout, clearTimer = clearTimeout,
  backoff = BACKOFF_MS, downNoticeMs = DOWN_NOTICE_MS,
}) {
  let source = null
  let stopped = false
  let batch = 0 // stored events received on the current connection
  let attempt = 0 // reconnects since the last successful catch-up
  let initial = true // the first catch-up is the history, later ones are reconnects
  let retryTimer = null
  let downTimer = null
  let downShown = false

  function open() {
    batch = 0
    const query = `after=${after}` + (limit ? `&limit=${limit}` : '')
    const es = new EventSourceImpl(`/api${path}${path.includes('?') ? '&' : '?'}${query}`)
    source = es
    es.onmessage = (msg) => {
      if (stopped || es !== source) return
      let ev
      try { ev = JSON.parse(msg.data) } catch { return }
      if (ev.type === 'caught_up') {
        if (limit && batch >= limit) { // a full batch: there may be more, page on
          es.close()
          open()
          return
        }
        attempt = 0
        up()
        const first = initial
        initial = false
        onCaughtUp({ initial: first })
        return
      }
      if (ev.id != null) {
        if (ev.id <= after) return // seen already
        after = ev.id
        batch++
      }
      onEvent(ev)
    }
    es.onerror = () => {
      if (stopped || es !== source) return
      es.close()
      source = null
      down()
      const wait = backoff[Math.min(attempt, backoff.length - 1)]
      attempt++
      retryTimer = setTimer(() => {
        retryTimer = null
        if (!stopped) open()
      }, wait)
    }
  }

  function down() {
    if (downTimer || downShown) return
    downTimer = setTimer(() => {
      downTimer = null
      if (stopped) return
      downShown = true
      onDown(true)
    }, downNoticeMs)
  }

  function up() {
    if (downTimer) { clearTimer(downTimer); downTimer = null }
    if (downShown) { downShown = false; onDown(false) }
  }

  open()
  return {
    stop() {
      stopped = true
      if (source) source.close()
      source = null
      if (retryTimer) clearTimer(retryTimer)
      if (downTimer) clearTimer(downTimer)
      retryTimer = downTimer = null
    },
    /** The id of the last stored event received. */
    get after() { return after },
  }
}

/**
 * Wrap an async refresh so at most one call is in flight: a call made while
 * one runs is remembered, and one more run follows when it returns. No delay,
 * so a change shows at once, and a burst of calls costs at most two runs.
 */
export function singleFlight(fn) {
  let running = false
  let again = false
  return async function run() {
    if (running) {
      again = true
      return
    }
    running = true
    try {
      do {
        again = false
        try { await fn() } catch { /* the refresh reports its own errors */ }
      } while (again)
    } finally {
      running = false
    }
  }
}
