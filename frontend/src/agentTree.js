// Agent 层级（ADR 0148 补充「Agent 分层级」、UI 规范 §8.1/§8.2）：纯函数。
// 不依赖 DOM；共享展开集合用 Vue 的 reactive(Set)，node --test 可直接导入。
// 入口是 GET /api/agents 的平铺列表（或 slotAgentOptions 生成的下拉项），
// 自己建树、排序、过滤被遮盖与无有效上级的辅助 Agent，不依赖后端已排好。
import { reactive } from 'vue'

// 一级排序：项目在前、系统其次、远程 A2A 最后（同级按名字）。
export const SOURCE_RANK = { project: 0, system: 1, remote: 2 }

// 页面打开期间各处下拉共用的展开集合（刷新重置）。默认全部收起。
export const expandedKeys = reactive(new Set())

export function resetExpanded() {
  expandedKeys.clear()
}

export function toggleExpandedKey(key) {
  const k = String(key ?? '')
  if (expandedKeys.has(k)) expandedKeys.delete(k)
  else expandedKeys.add(k)
}

/** 远程 A2A 项（GET /api/agents 的 source/kind 或已归一的 remote 布尔）。 */
export function isRemoteItem(item) {
  return !!(item && (item.source === 'remote' || item.kind === 'remote' || item.remote === true))
}

function isPinnedItem(item) {
  return !!(item && (item.pinned === true || item.source === 'main' || item.source === 'team'))
}

function keyOf(item) {
  if (item.name !== undefined && item.name !== null) return String(item.name)
  if (item.value !== undefined && item.value !== null) return String(item.value)
  return ''
}

function makeNode(raw) {
  const key = keyOf(raw)
  const remote = isRemoteItem(raw) // 必须在 raw.remote 被覆盖前判断（后端给的是对象）
  const remoteObj = raw.remote && typeof raw.remote === 'object' ? raw.remote : null
  return {
    key,
    name: key,
    label: String(raw.label || raw.display_name || key),
    icon: raw.icon || '🤖',
    description: raw.description || '',
    source: raw.source || (raw.system ? 'system' : ''),
    model: raw.model ?? null,
    ok: raw.ok,
    status: raw.status,
    error: raw.error || (Array.isArray(raw.errors) ? raw.errors.join('; ') : ''),
    errors: Array.isArray(raw.errors) ? raw.errors : [],
    notes: Array.isArray(raw.notes) ? raw.notes : [],
    shadowed: !!raw.shadowed,
    internal: !!raw.internal,
    remote,
    remoteUrl: (remoteObj && remoteObj.url) || raw.remoteUrl || raw.url || '',
    remoteProtocol: raw.remoteProtocol || (remoteObj && remoteObj.protocol) || raw.protocol || '1.0',
    pinned: isPinnedItem(raw),
    // 远程 A2A 项永远是一级叶子（没有 parent/internal）
    rawParent: remote ? '' : (typeof raw.parent === 'string' ? raw.parent.trim() : ''),
    children: [],
    parent: '',
    ancestors: [],
    crumb: '',
    depth: 0,
    hasChildren: false,
  }
}

function cmpName(a, b) {
  return a.key < b.key ? -1 : a.key > b.key ? 1 : 0
}

// 成环的点（含自指）：环上的每个点都要处理——普通项回一级，辅助项隐藏。
function findCycleKeys(candidates, byName) {
  const cycle = new Set()
  const done = new Set()
  for (const start of candidates) {
    if (done.has(start.key)) continue
    const path = []
    const pos = new Map()
    let cur = start
    while (cur && !done.has(cur.key)) {
      if (pos.has(cur.key)) {
        for (let i = pos.get(cur.key); i < path.length; i++) cycle.add(path[i].key)
        break
      }
      pos.set(cur.key, path.length)
      path.push(cur)
      const p = cur.rawParent
      if (!p) break
      if (p === cur.key) {
        cycle.add(cur.key)
        break
      }
      cur = byName.get(p)
    }
    for (const n of path) done.add(n.key)
  }
  return cycle
}

/**
 * 构建可渲染的树：
 * - 固定项（source main/team 或 pinned）按传入顺序置顶，永远是一级项；
 * - shadowed 的项（被同名项目 Agent 遮盖的系统行/远程行）不显示；
 * - internal 仅在其 parent 有效且父级可见时挂在父级下，无有效上级的隐藏；
 * - parent 指向不存在/自指/成环的普通项回一级；环上的辅助项隐藏；
 *   挂在环上的项仍留在原父级下（父级已是可见的一级项）；
 * - 同级按名字排序；远程项作为一级叶子。
 * @returns {{ roots: object[], index: Map<string, object> }}
 */
export function buildAgentTree(items) {
  const list = Array.isArray(items) ? items : []
  const pinned = []
  const candidates = []
  const pinnedKeys = new Set()
  for (const raw of list) {
    if (!raw || typeof raw !== 'object' || !isPinnedItem(raw)) continue
    const node = makeNode(raw)
    if (pinnedKeys.has(node.key)) continue
    pinnedKeys.add(node.key)
    pinned.push(node)
  }
  for (const raw of list) {
    if (!raw || typeof raw !== 'object' || isPinnedItem(raw)) continue
    if (!keyOf(raw)) continue
    if (raw.shadowed) continue
    const node = makeNode(raw)
    if (pinnedKeys.has(node.key)) continue
    if (candidates.some((n) => n.key === node.key)) continue
    candidates.push(node)
  }
  const byName = new Map(candidates.map((n) => [n.key, n]))
  const cycle = findCycleKeys(candidates, byName)
  for (const n of candidates) {
    if (!cycle.has(n.key)) continue
    if (n.internal) n.hidden = true
    else n.rawParent = '' // 环上的普通项回一级
  }
  // 可见集合：普通项默认可见；辅助项必须沿 parent 链走到一个可见的非自身父级。
  const visible = new Set()
  for (const n of candidates) if (!n.internal && !n.hidden) visible.add(n.key)
  let grew = true
  while (grew) {
    grew = false
    for (const n of candidates) {
      if (!n.internal || n.hidden || visible.has(n.key)) continue
      const p = n.rawParent
      if (!p || p === n.key) continue
      const pn = byName.get(p)
      if (pn && !pn.remote && visible.has(p)) {
        visible.add(n.key)
        grew = true
      }
    }
  }
  for (const n of candidates) {
    if (!visible.has(n.key)) continue
    if (n.internal) {
      n.parent = n.rawParent
    } else {
      const p = n.rawParent
      const pn = p && p !== n.key ? byName.get(p) : null
      n.parent = p && pn && !pn.remote && visible.has(p) ? p : ''
    }
  }
  for (const n of candidates) {
    if (!visible.has(n.key) || !n.parent) continue
    const p = byName.get(n.parent)
    if (p && p !== n) p.children.push(n)
    else n.parent = ''
  }
  const roots = []
  for (const n of candidates) {
    if (!visible.has(n.key)) continue
    n.children.sort(cmpName)
    if (!n.parent) roots.push(n)
  }
  roots.sort((a, b) => {
    const ra = SOURCE_RANK[a.source] ?? 3
    const rb = SOURCE_RANK[b.source] ?? 3
    if (ra !== rb) return ra - rb
    return cmpName(a, b)
  })
  const index = new Map()
  const finalize = (node, depth, ancestors) => {
    node.depth = depth
    node.ancestors = [...ancestors]
    node.parent = depth === 0 ? '' : ancestors[ancestors.length - 1]
    node.crumb = ancestors.length
      ? ancestors.map((k) => index.get(k)?.label || k).join(' › ')
      : ''
    node.hasChildren = node.children.length > 0
    index.set(node.key, node)
    for (const child of node.children) finalize(child, depth + 1, [...ancestors, node.key])
  }
  const allRoots = [...pinned, ...roots]
  for (const root of allRoots) finalize(root, 0, [])
  return { roots: allRoots, index }
}

/** 先序遍历（父在前，子在后）。输入树或根节点数组。 */
export function flatTree(tree) {
  const roots = Array.isArray(tree) ? tree : (tree?.roots || [])
  const out = []
  const walk = (nodes) => {
    for (const n of nodes) {
      out.push(n)
      if (n.children && n.children.length) walk(n.children)
    }
  }
  walk(roots)
  return out
}

/** 平铺可见 Agent（树先序；屏蔽被遮盖、无有效上级的辅助项）。 */
export function flatAgents(items) {
  return flatTree(buildAgentTree(items))
}

export function findNode(tree, key) {
  const k = String(key ?? '')
  if (tree && tree.index instanceof Map) return tree.index.get(k) || null
  return flatTree(tree).find((n) => n.key === k) || null
}

/** 祖先链（根 → 父），空数组表示一级项或找不到。 */
export function ancestorNames(tree, key) {
  const node = findNode(tree, key)
  return node ? [...node.ancestors] : []
}

/** 打开下拉时把当前选中项的祖先加入展开集合。返回是否新增了展开项。 */
export function expandAncestors(tree, key, set = expandedKeys) {
  let added = false
  for (const a of ancestorNames(tree, key)) {
    if (!set.has(a)) {
      set.add(a)
      added = true
    }
  }
  return added
}

function rowOf(n, expanded, extra) {
  return {
    key: n.key,
    name: n.name,
    label: n.label,
    icon: n.icon,
    description: n.description,
    source: n.source,
    model: n.model,
    ok: n.ok,
    status: n.status,
    error: n.error,
    notes: n.notes,
    errors: n.errors,
    shadowed: n.shadowed,
    internal: n.internal,
    remote: n.remote,
    remoteUrl: n.remoteUrl,
    remoteProtocol: n.remoteProtocol,
    pinned: n.pinned,
    parent: n.parent,
    ancestors: n.ancestors,
    crumb: n.crumb,
    depth: n.depth,
    hasChildren: n.hasChildren,
    expanded,
    matched: false,
    context: false,
    hit: null,
    ...extra,
  }
}

/**
 * 按展开集合计算可见行（默认全部收起）。
 * 优先队列：有子级且已展开才展开子级。
 */
export function visibleRows(tree, expanded) {
  const set = expanded instanceof Set ? expanded : new Set(expanded || [])
  const rows = []
  const walk = (nodes) => {
    for (const n of nodes) {
      const open = n.hasChildren && set.has(n.key)
      rows.push(rowOf(n, open))
      if (open) walk(n.children)
    }
  }
  walk(tree?.roots || [])
  return rows
}

export function normalizeQuery(query) {
  return String(query ?? '').trim().toLowerCase()
}

/** 把文本按查询切成高亮片段（不区分大小写，子串）。 */
export function highlight(text, query) {
  const src = String(text ?? '')
  const q = normalizeQuery(query)
  if (!q) return src ? [{ text: src, hit: false }] : []
  const low = src.toLowerCase()
  const out = []
  let idx = 0
  while (idx < src.length) {
    const at = low.indexOf(q, idx)
    if (at < 0) {
      const rest = src.slice(idx)
      if (rest) out.push({ text: rest, hit: false })
      break
    }
    if (at > idx) out.push({ text: src.slice(idx, at), hit: false })
    out.push({ text: src.slice(at, at + q.length), hit: true })
    idx = at + q.length
  }
  return out
}

function nodeMatches(n, q) {
  return n.name.toLowerCase().includes(q)
    || n.label.toLowerCase().includes(q)
    || (n.description || '').toLowerCase().includes(q)
}

function matchParts(n, q) {
  return {
    name: n.name.toLowerCase().includes(q),
    label: highlight(n.label, q),
    description: highlight(n.description || '', q),
  }
}

/**
 * 搜索过滤（平铺树行，忽略收起状态）：按 name / display_name / description
 * 不区分大小写子串匹配；命中下级而上级不命中时把上级作为上下文行一起显示；
 * 命中行带 `hit`（高亮片段）与 `crumb`（`父 › 祖 ›` 用 · 分隔的祖先标签）；
 * 无命中返回空数组。
 */
export function filterTree(tree, query) {
  const q = normalizeQuery(query)
  if (!q) return []
  const all = flatTree(tree)
  const matched = new Set()
  for (const n of all) if (nodeMatches(n, q)) matched.add(n.key)
  if (!matched.size) return []
  const included = new Set()
  for (const n of all) {
    if (!matched.has(n.key)) continue
    included.add(n.key)
    for (const a of n.ancestors) included.add(a)
  }
  const rows = []
  const walk = (nodes) => {
    for (const n of nodes) {
      if (!included.has(n.key)) continue
      const childIncluded = n.children.some((c) => included.has(c.key))
      const isHit = matched.has(n.key)
      rows.push(rowOf(n, childIncluded, isHit
        ? { matched: true, context: false, crumb: n.crumb, hit: matchParts(n, q) }
        : { matched: false, context: true, crumb: '', hit: null }))
      if (childIncluded) walk(n.children)
    }
  }
  walk(tree?.roots || [])
  return rows
}

/** Agent 定义模型的显示文字（新建对话框模型格）：pin → 模型名；auto → 排序项；无 → 跟随系统默认。 */
export function agentModelDisplay(model, labels = {}) {
  const follow = labels.followSystem || '跟随系统默认'
  if (!model) return follow
  if (typeof model === 'string') return model
  if (model.pin) return String(model.pin)
  if (model.auto === 'random') return labels.random || '随机'
  if (model.auto) {
    const text = labels.auto ? labels.auto(model.auto) : ''
    return text || String(model.auto)
  }
  return follow
}
