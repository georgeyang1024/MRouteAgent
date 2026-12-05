// Skill completion under the chat editor (ADR 0090): typing "/" at the start
// of the message opens the skill list, what follows filters it by name, and
// confirming replaces the typed part with the full mention. The rules mirror
// the service's skill-mention semantics: only a mention at the start of the
// message counts (leading whitespace tolerated, as the service tolerates it),
// and the name field ends at whitespace or a second slash — the same boundary
// the service's own mention matcher draws.
export function skillQuery(draft) {
  const m = /^\s*\/([^\s/]*)$/.exec(draft)
  return m ? m[1] : null
}

// The skills whose name holds the query, case-insensitively, in the order of
// the session list. An empty query keeps every skill.
export function filterSkills(skills, query) {
  const q = query.toLowerCase()
  return skills.filter((s) => s.name.toLowerCase().includes(q))
}

// What the popup shows for the current draft, or null when it stays closed.
export function completionList(draft, skills) {
  const query = skillQuery(draft)
  if (query === null) return null
  return { query, items: filterSkills(skills, query) }
}

// The draft with the mention being typed replaced by "/name " — a trailing
// space so the message body starts clean — and the caret right after it, so
// the body text that was kept comes after the caret. The same shape the "+"
// menu's mention inserts, so both ways name a skill alike.
export function applySkill(draft, name) {
  const indent = /^\s*/.exec(draft)[0]
  const rest = draft.replace(/^\s*\/[^\s/]*\s*/, '').trimStart()
  const text = `${indent}/${name} ${rest}`
  return { text, caret: indent.length + name.length + 2 }
}

// While the list is open it takes over four keys and leaves every other one
// native (typing, deleting, the caret keys, sending).
export function keyAction(key) {
  if (key === 'ArrowUp') return 'up'
  if (key === 'ArrowDown') return 'down'
  if (key === 'Enter' || key === 'Tab') return 'confirm'
  if (key === 'Escape') return 'close'
  return null
}

// The highlighted item, wrapping around at both ends.
export function moveActive(count, active, delta) {
  if (!count) return 0
  return (active + delta + count) % count
}
