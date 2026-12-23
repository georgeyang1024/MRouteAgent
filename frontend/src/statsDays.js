// Pure helpers for the by-date statistics table; intentionally independent of Vue.
export function byColumn(key, dir) {
  return (a, b) => {
    const x = a[key]
    const y = b[key]
    if (x == null && y == null) return 0
    if (x == null) return 1
    if (y == null) return -1
    const cmp = typeof x === 'string' ? x.localeCompare(y) : x - y
    return dir === 'asc' ? cmp : -cmp
  }
}

export function todayString(now = new Date()) {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
}

function weekdayOf(date) {
  const [year, month, day] = date.split('-').map(Number)
  const weekday = new Date(year, month - 1, day).getDay()
  return weekday === 0 ? 7 : weekday
}

export function dateRows(byDate, { key, dir }, today) {
  const rows = byDate || []
  const maxTokens = Math.max(0, ...rows.map((r) => r.total_tokens || 0))
  const costs = rows.filter((r) => r.cost != null).map((r) => r.cost)
  const maxCost = costs.length ? Math.max(...costs) : null

  return rows.map((r) => {
    const weekday = weekdayOf(r.date)
    const prompt = r.prompt_tokens || 0
    const cached = Math.min(r.cached_tokens || 0, prompt)
    const uncached = Math.max(0, prompt - cached)
    return {
      ...r,
      cached_tokens: cached,
      uncached_tokens: uncached,
      exchanges: r.exchanges || 0,
      weekday,
      isToday: r.date === today,
      weekend: weekday >= 6,
      inPct: maxTokens ? (uncached / maxTokens) * 100 : 0,
      cachePct: maxTokens ? (cached / maxTokens) * 100 : 0,
      outPct: maxTokens ? ((r.completion_tokens || 0) / maxTokens) * 100 : 0,
      costPct: r.cost == null || maxCost == null ? null : maxCost ? (r.cost / maxCost) * 100 : 0,
    }
  }).sort(byColumn(key, dir))
}
