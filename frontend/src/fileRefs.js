// File references in the panel (spec 0103): a dropped or pasted non-image file is
// uploaded and enters the message text as a `[文件 <absolute path>]` token. The chips
// above the editor are parsed from those tokens, so a draft that keeps its text keeps
// its chips — no new stored form, and sending changes nothing about the message
// structure: the model reads the paths straight out of the text. The rules are pure
// functions so node --test can check them.

/** File references one message may carry; counted by the tokens in the text. */
export const MAX_FILE_REFS = 10

function refRegex() {
  // fresh each call: a /g regex carries its own lastIndex between matchAll runs
  return /\[文件 ([^\]]+)\]/g
}

/** The token a reference goes in as. A path containing `]` would end the token early,
 *  so such a reference is inserted as plain text instead (spec 0103). */
export function makeFileRefToken(path) {
  const p = String(path ?? '')
  return p.includes(']') ? p : '[文件 ' + p + ']'
}

/** The references the text carries, in order: [{ path, start, end }], positions into
 *  the string so removing one chip can take exactly its token out. */
export function parseFileRefs(text) {
  const s = String(text ?? '')
  const out = []
  for (const m of s.matchAll(refRegex())) {
    out.push({ path: m[1], start: m.index, end: m.index + m[0].length })
  }
  return out
}

/** How many references the text carries — what the per-message cap counts. */
export function countFileRefs(text) {
  return parseFileRefs(text).length
}

/** The text with another reference appended, each on a line of its own so removing one
 *  can take its whole line away without leaving a blank behind. */
export function insertFileRef(text, path) {
  const token = makeFileRefToken(path)
  const s = String(text ?? '')
  if (!s) return token
  return s.endsWith('\n') ? s + token : s + '\n' + token
}

/** The text with the i-th reference (as parseFileRefs lists it) taken out. The newline of
 *  a line the token sat alone on goes with it — from one side only, so "a\n<tok>\nb"
 *  becomes "a\nb", never "ab". An index past the end changes nothing. */
export function removeFileRef(text, index) {
  const s = String(text ?? '')
  const ref = parseFileRefs(s)[index]
  if (!ref) return s
  let start = ref.start
  let end = ref.end
  if (start > 0 && s[start - 1] === '\n') start--
  else if (end < s.length && s[end] === '\n') end++
  return s.slice(0, start) + s.slice(end)
}

/** What a chip shows for a path: its last segment, either separator. */
export function refLabel(path) {
  const s = String(path ?? '')
  const parts = s.split(/[\\/]/).filter((x) => x !== '')
  return parts.length ? parts[parts.length - 1] : s
}