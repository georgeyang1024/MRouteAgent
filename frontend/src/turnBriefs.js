// 文件说明：接入会话查看器的状态与逻辑（ADR 0069）：按页取轮次概要、实时补拉、
// 进展详情的展开与收起、事件合并去重、按轮缓存显示数据。不依赖 Vue，组件只负责渲染，
// node --test 直接测它。只给接入页用；对话页（Chat.vue）有自己的一份按轮缓存（ADR 0048）。
// 时间：2026-11-22
import { singleFlight } from './traceStream.js'

// 轮次的终态。和 util.js 的 FINAL 相同；util.js 依赖 Vue，node 测试里引不进来，所以这里另列一份。
const FINISHED = ['succeeded', 'failed', 'over_limit', 'cancelled', 'timeout']
const PAGE = 50

/** 两组事件按 id 合并：去重，按 id 从小到大。用于把取回的进展详情和流里先到的事件拼在一起。 */
export function mergeEvents(a, b) {
  const byId = new Map()
  for (const e of a) byId.set(e.id, e)
  for (const e of b) if (!byId.has(e.id)) byId.set(e.id, e)
  return [...byId.values()].sort((x, y) => x.id - y.id)
}

/**
 * 补拉结果并回列表：服务端返回的是锚点那一轮和它之后的全部轮次，
 * 所以锚点之前的保留原对象，锚点起的整段换成新的（含新来的轮次）。
 * 锚点已不在列表里时（极少见），整体换成新的。
 */
export function applyFrom(items, anchorId, fresh) {
  const at = items.findIndex((t) => t.id === anchorId)
  if (at < 0) return [...fresh]
  return [...items.slice(0, at), ...fresh]
}

/**
 * 补拉从哪一轮开始：最早一个未结束的轮次；都结束了就是最后一轮（为了带回新来的轮次）；
 * 没有轮次时为空串，调用方改取最近一页。已结束的轮次不会再变，所以不用从更早处取。
 */
export function refreshAnchor(items) {
  const open = items.find((t) => !FINISHED.includes(t.status))
  if (open) return open.id
  return items.length ? items[items.length - 1].id : ''
}

/**
 * 模型路径拆成两段给信息行显示：放不下时头段从末尾缩成「…」，尾段（最后一个模型）始终可见，
 * 看上去就是中间缩略，如「GLM-5 → Kimi-K2 → De… → Qwen3」。只有一个模型时全在头段。
 */
export function modelsPath(models) {
  if (models.length < 2) return { modelsHead: models[0] || '', modelsTail: '' }
  return { modelsHead: models.slice(0, -1).join(' → '), modelsTail: ' → ' + models[models.length - 1] }
}

/**
 * 收起时信息行要显示的内容，结构化给组件翻译成文字：
 * kind 是 compact（压缩轮）或轮次状态；models 是用过的模型按顺序用箭头连起来（鼠标悬停看全），
 * modelsHead / modelsTail 是它拆成的两段（见 modelsPath）；
 * duration 单位秒，没开始或没结束时为 null；error 只取第一行，errorFull 给鼠标悬停。
 */
export function briefLine(b) {
  const errorFull = b.error || ''
  return {
    kind: b.mode === 'compact' ? 'compact' : b.status,
    status: b.status,
    models: (b.models || []).join(' → '),
    ...modelsPath(b.models || []),
    switches: b.switches || 0,
    compactions: b.compactions || 0,
    tools: b.tool_calls || 0,
    duration: b.started_at != null && b.finished_at != null ? b.finished_at - b.started_at : null,
    error: errorFull.split('\n')[0].trim(),
    errorFull,
    tokens: b.compaction ? { before: b.compaction.before_tokens, after: b.compaction.after_tokens } : null,
    queuePosition: b.queue_position ?? null,
  }
}

/** 在上方插入更早的轮次后，新的 scrollTop：内容增高多少就往下挪多少，看到的位置不跳。 */
export function keepScroll(before, afterHeight) {
  return before.top + (afterHeight - before.height)
}

/**
 * 一个会话的查看器状态。
 *
 * - `get(path)`：取接口 JSON 的函数（组件里是 api.get），失败时抛错；
 * - `buildRows(events)`：把一轮的事件折成显示用的行（组件里是 turnRows.js 的 buildRows）；
 * - `onChange()`：状态变了，组件据此重画。
 *
 * 展开规则：正在运行的那一轮自动显示进展详情、不能手动收起，结束后自动收起；
 * 其他已结束的轮次默认收起，手动展开后在这次打开期间一直保持；排队中的没有进展详情。
 */
export function createBriefViewer({ sessionId, get, buildRows = (evs) => evs, onChange = () => {}, pageSize = PAGE }) {
  const base = `/sessions/${sessionId}/turns`
  const state = {
    items: [], // 轮次概要，从旧到新
    remaining: 0, // 更早的还有几轮
    session: null, // 会话的 id、标题、工作目录
    lastEventId: 0, // 订阅事件流的起点
    loaded: false, // 第一页已经到了
    error: '', // 第一页取失败的原因
    loadingOlder: false,
    olderError: '',
  }
  const expanded = new Set() // 手动展开的轮次 id
  const details = new Map() // 轮次 id -> { status: 'loading' | 'ready' | 'error', events, error }
  const views = new Map() // 轮次 id -> { key, evKey, view }：按轮缓存显示数据

  const changed = () => onChange()

  /** 正在运行的轮次自动显示进展详情，所以它们的事件要取来；不等它返回。 */
  function loadRunning() {
    for (const t of state.items) {
      if (t.status === 'running' && !details.has(t.id)) loadDetail(t.id)
    }
  }

  /** 取一轮的全部事件。在途期间流里到的事件先记在同一个条目里，取回后合并去重。 */
  async function loadDetail(id) {
    const entry = details.get(id) || { events: [] }
    entry.status = 'loading'
    entry.error = ''
    details.set(id, entry)
    changed()
    try {
      const fetched = await get(`/tasks/${id}/events`)
      entry.events = mergeEvents(fetched, entry.events)
      entry.status = 'ready'
    } catch (e) {
      entry.status = 'error'
      entry.error = e.message
    }
    changed()
  }

  async function open() {
    try {
      const out = await get(`${base}?limit=${pageSize}`)
      state.items = out.items
      state.remaining = out.remaining ?? 0
      state.lastEventId = out.last_event_id
      state.session = out.session
      state.error = ''
    } catch (e) {
      state.error = e.message
    }
    state.loaded = true
    changed()
    loadRunning()
  }

  async function loadOlder() {
    if (state.loadingOlder || !state.remaining || !state.items.length) return
    state.loadingOlder = true
    state.olderError = ''
    changed()
    try {
      const out = await get(`${base}?before=${state.items[0].id}&limit=${pageSize}`)
      const have = new Set(state.items.map((t) => t.id))
      state.items = [...out.items.filter((t) => !have.has(t.id)), ...state.items]
      state.remaining = out.remaining ?? 0
    } catch (e) {
      state.olderError = e.message
    } finally {
      state.loadingOlder = false
      changed()
    }
  }

  /** 补拉：从最早未结束的一轮起取回概要，并回列表；新开始运行的轮次随即取它的事件。 */
  const refresh = singleFlight(async () => {
    const anchor = refreshAnchor(state.items)
    if (!anchor) {
      const out = await get(`${base}?limit=${pageSize}`)
      state.items = out.items
      state.remaining = out.remaining ?? 0
    } else {
      const out = await get(`${base}?from=${anchor}`)
      state.items = applyFrom(state.items, anchor, out.items)
    }
    changed()
    loadRunning()
  })

  /**
   * 会话事件流里来的一个存储事件（流式文字 delta 由组件自己处理）：
   * 这一轮的事件已取过或正在取，就合并进去；除 tool_result 外都触发一次单飞补拉，
   * 更新轮次概要并带回新来的轮次。
   */
  function handleEvent(ev) {
    if (ev.id == null) return
    const entry = details.get(ev.task_id)
    if (entry) {
      entry.events = mergeEvents(entry.events, [ev])
      changed()
    }
    if (ev.type !== 'tool_result') refresh()
  }

  const isOpen = (b) => b.status === 'running' || expanded.has(b.id)
  const canToggle = (b) => FINISHED.includes(b.status)

  async function toggle(id) {
    if (expanded.has(id)) {
      expanded.delete(id)
      changed()
      return
    }
    expanded.add(id)
    changed()
    const entry = details.get(id)
    if (!entry || entry.status === 'error') await loadDetail(id)
  }

  const retry = (id) => loadDetail(id)
  const detail = (id) => details.get(id) || null

  /**
   * 一轮展开时交给 ChatTurn 的数据 { task, rows, running }。概要内容和事件都没变时复用上次的对象，
   * ChatTurn 的 props 不变，Vue 跳过这一轮（同 ADR 0048 的做法）。补拉会换来内容相同的新对象，
   * 所以对象换了才比较内容。
   */
  function turnView(b) {
    const evs = details.get(b.id)?.events || []
    const evKey = evs.length + ':' + (evs.length ? evs[evs.length - 1].id : '')
    const hit = views.get(b.id)
    const key = hit && hit.brief === b ? hit.key : JSON.stringify(b)
    if (hit && hit.key === key && hit.evKey === evKey) {
      hit.brief = b
      hit.view.task = b
      return hit.view
    }
    const view = { task: b, rows: buildRows(evs), running: !FINISHED.includes(b.status) }
    views.set(b.id, { brief: b, key, evKey, view })
    return view
  }

  return { state, open, loadOlder, refresh, handleEvent, isOpen, canToggle, toggle, retry, detail, turnView }
}
