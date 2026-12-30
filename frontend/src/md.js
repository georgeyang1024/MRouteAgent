// A small self-contained Markdown-to-HTML renderer, no external deps.
// Output is always safe: every input character is HTML-escaped first, then
// markdown structure is applied on top, so raw HTML in the text stays inert.

const escapeHtml = (s) =>
  s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

// Only these URL schemes are allowed in links; anything else renders as plain text.
const safeUrl = (url) => {
  const u = url.trim()
  return /^(https?:\/\/|mailto:|\/|#)/i.test(u) ? u : null
}

// 群里 @ 点名的显示（2026-12-27）：消息原文里存的是 @id（agent 文件名），渲染时
// 画成可点击的链接，显示成 `@显示名(id)`；没有单独显示名时只显示 `@id`。`mentions`
// 是调用方按群成员表折出的查询表：键是文本里可能出现的 @ 词（agent 名，旧消息里
// 的显示名也认），值是 { agent, name, href }。锚点标签内部与代码里的 @ 不替换。
const MENTION_RE = /(^|[^A-Za-z0-9_])@([^\s@]+)/g
const MENTION_LABEL_SPLIT = /[（(：:/]/
const escAttr = (s) => String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const unescapeHtml = (s) => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&')

// 共享文件链接（票 11，ADR 0143）：opts.sharedLinks 是「相对路径 → /shared 地址」
// 的映射表，来自调用方（面板只认 shared_files 里已识别的路径）。替换规则与后端
// shared_links=1 同口径（tests/shared_refs.json 是两边共用的用例）：
//   - 换的位置：完整相对路径的前后是空白/标点/引号/行首行尾；行内代码里也算，
//     渲染成可点的代码样式（code.sf-inline-link）。
//   - 不换的位置：围栏代码块（块级分支根本不进 renderInline）、缩进 4 空格的行、
//     整段可按 JSON 解析的段落、引用式链接的定义与引用、HTML 标签内部、已有
//     链接（<a>）的文字。
//   - 已有 Markdown 链接的目标恰好是该相对路径（可带 #片段）时只换目标，标签
//     与片段原样保留。
//   - 更长路径的一部分不认（report.html 不算在 report.html.bak 里）、中文字紧
//     贴文件名不认：邻字符不能是文件名字符（字母数字、.、-、_、/）。
const NOT_FILENAME = /[A-Za-z0-9._\-/]/
const isBoundary = (ch) => ch === undefined || (/\s/.test(ch)) ||
  (/[\p{P}\p{S}]/u.test(ch) && !'._-/'.includes(ch))

// 转义文本里的实体还原出一个字符，供边界判断用：`&quot;` 的原身是 `"`（标点），
// 否则实体的尾字符 `;` 会被误当边界。
const ENT_DECODE = { amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" }
const ENT_RE = /&(amp|lt|gt|quot|#\d+);/
const entBefore = (s, i) => {
  const start = Math.max(0, i - 12)
  const m = ENT_RE.exec(s.slice(start, i))
  if (m && start + m.index + m[0].length === i) return ENT_DECODE[m[1]]
  return i > 0 ? s[i - 1] : undefined
}
const entAfter = (s, j) => {
  const m = /^&(amp|lt|gt|quot|#\d+);/.exec(s.slice(j, j + 12))
  if (m) return ENT_DECODE[m[1]]
  return s[j]
}

/** 把文本段里映射表命中的相对路径换成锚点；part 已是转义后的文本。锚点先以
 *  \x01 占位符存放，等粗斜体处理完再回填，避免文件名里的 Markdown 记号字符
 *  （如 `a_b *x*.md`）被二次渲染。 */
function linkShared(part, links, stash) {
  const keys = Object.keys(links).sort((a, b) => b.length - a.length)
  let out = ''
  let i = 0
  while (i < part.length) {
    let hit = null
    for (const k of keys) {
      if (!part.startsWith(k, i)) continue
      const before = entBefore(part, i)
      const after = entAfter(part, i + k.length)
      if (!isBoundary(before) || !isBoundary(after)) continue // 更长路径的一部分
      if (before === '[' || after === ']') continue // 引用式链接的用法 [path][1]
      // HTML 属性值位置（href="path"）不认：转义后是 =&quot;path&quot;
      if (/=&quot;$/.test(part.slice(0, i)) && part.startsWith('&quot;', i + k.length)) continue
      hit = k
      break
    }
    if (hit) {
      out += `\x01${stash.push(`<a class="sf-inline-link" href="${escAttr(links[hit])}">${part.slice(i, i + hit.length)}</a>`) - 1}\x01`
      i += hit.length
    } else {
      out += part[i++]
    }
  }
  return out
}

/** 文本段（已转义）里做共享链接替换：跳过 <a> 内部与一切标签内部。替换结果
 *  存进 stash，返回带 \x01 占位符的文本。 */
function renderSharedLinks(s, links, stash) {
  let out = ''
  let anchor = 0
  for (const part of s.match(/<[^>]*>|[^<]+/g) || []) {
    if (part[0] === '<') {
      if (/^<a\b/i.test(part)) anchor++
      else if (/^<\/a\s*>/i.test(part)) anchor = Math.max(0, anchor - 1)
      out += part
      continue
    }
    out += anchor > 0 ? part : linkShared(part, links, stash)
  }
  return out
}

/** 一段文字按哪个选项渲染：共享链接在这些情况下关闭——引用式链接定义行
 *  `[1]: report.html`、缩进 4 空格的代码行。 */
function renderLine(line, opts) {
  if (opts && opts.sharedLinks &&
      (/^\s*\[[^\]]*\]:\s*/.test(line) || /^ {4}/.test(line))) {
    return renderInline(escapeHtml(line), { ...opts, sharedLinks: null })
  }
  return renderInline(escapeHtml(line), opts)
}
function renderMentions(html, map) {
  if (!map) return html
  let out = ''
  let anchor = 0
  for (const part of html.match(/<[^>]*>|[^<]+/g) || []) {
    if (part[0] === '<') {
      if (/^<a\b/i.test(part)) anchor++
      else if (/^<\/a\s*>/i.test(part)) anchor = Math.max(0, anchor - 1)
      out += part
      continue
    }
    if (anchor > 0) { out += part; continue }
    out += part.replace(MENTION_RE, (whole, pre, token) => {
      const raw = unescapeHtml(token)
      let entry = map[raw]
      let tail = ''
      if (!entry) {
        // 任务标注（如 @developer（P0）：…）只取结构分隔符前的成员 id（ADR 0141）
        const split = MENTION_LABEL_SPLIT.exec(raw)
        if (split && split.index > 0) {
          entry = map[raw.slice(0, split.index)]
          if (entry) tail = escapeHtml(raw.slice(split.index))
        }
      }
      if (!entry) return whole
      const shown = entry.name && entry.name !== entry.agent
        ? `@${escapeHtml(entry.name)}(${escapeHtml(entry.agent)})`
        : `@${escapeHtml(entry.agent)}`
      return pre + (entry.href
        ? `<a class="mention" href="${escAttr(entry.href)}">${shown}</a>`
        : `<span class="mention">${shown}</span>`) + tail
    })
  }
  return out
}

// Inline pass: images, links, bold, italic, strikethrough, inline code.
// Runs on already-escaped text, so tag characters inside code spans stay escaped.
function renderInline(text, opts) {
  const codes = []
  const shared = opts && opts.sharedLinks
  // stash inline code first so other patterns can't match inside it
  let s = text.replace(/`([^`\n]+)`/g, (_, c) => {
    codes.push('<code>' + c.trim() + '</code>')
    return '\x00' + (codes.length - 1) + '\x00'
  })
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, url) => {
    const u = safeUrl(url)
    return u ? `<img alt="${alt}" src="${u}">` : m
  })
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, label, url) => {
    let u = safeUrl(url)
    if (!u && shared) {
      // 目标本身就是该共享文件的相对路径（可带 #片段）：只换目标，标签与片段
      // 原样保留（ADR 0143）。
      const hash = url.indexOf('#')
      const target = shared[hash === -1 ? url : url.slice(0, hash)]
      if (target) u = target + (hash === -1 ? '' : url.slice(hash))
    }
    return u ? `<a href="${u}" target="_blank" rel="noopener noreferrer">${label}</a>` : m
  })
  // 共享链接在粗斜体之前换：锚点以 \x01 占位，文件名里的 Markdown 记号字符
  // （a_b *x*.md）不会被二次渲染；回填在行内代码之后。
  const stash = []
  if (shared) s = renderSharedLinks(s, shared, stash)
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
  s = s.replace(/__([^_\n]+)__/g, '<strong>$1</strong>')
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
  s = s.replace(/(^|[^_\w])_([^_\n]+)_/g, '$1<em>$2</em>')
  s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
  // GFM task list checkboxes
  s = s.replace(/^\[ \] /, '<span class="task-box">☐</span> ')
  s = s.replace(/^\[[xX]\] /, '<span class="task-box done">☑</span> ')
  if (opts && opts.mentions) s = renderMentions(s, opts.mentions)
  s = s.replace(/\x00(\d+)\x00/g, (_, n) => codes[+n])
  if (stash.length) s = s.replace(/\x01(\d+)\x01/g, (_, n) => stash[+n])
  if (shared) {
    // 行内代码里的共享文件路径：保留代码样式、着 accent、可点（§6.2 code.sf-inline-link）
    s = s.replace(/<code>([^<]*)<\/code>/g, (m, c) => {
      const target = shared[unescapeHtml(c).trim()]
      return target
        ? `<code class="sf-inline-link"><a class="sf-inline-link" href="${escAttr(target)}">${c}</a></code>`
        : m
    })
  }
  return s
}

// -- lists --------------------------------------------------------------------
// Items are first classified, then turned into a tree of list nodes so that
// nesting, type switches (bullet <-> ordered) and sloppy indent steps all work.

const splitTableRow = (line) => {
  const cells = []
  let cur = ''
  for (let j = 0; j < line.length; j++) {
    if (line[j] === '\\' && line[j + 1] === '|') { cur += '|'; j++ }
    else if (line[j] === '|') { cells.push(cur.trim()); cur = '' }
    else cur += line[j]
  }
  cells.push(cur.trim())
  if (cells.length > 1 && cells[0] === '') cells.shift()
  if (cells.length > 1 && cells[cells.length - 1] === '') cells.pop()
  return cells
}

const isTableDivider = (line) => /^\s*\|?[\s:-]*-[\s:|-]*\|?\s*$/.test(line) && line.includes('|')
const isTableRow = (line) => line.includes('|') && (/^\s*\|/.test(line) || /\|\s*$/.test(line))

// Build the nested <ul>/<ol> markup for consecutive list lines.
function buildList(lines, start, opts) {
  const root = { children: [] } // pseudo parent holding the top-level lists
  const lists = [] // lists[d]: currently open list node at depth d
  const lastItems = [] // lastItems[d]: last item opened at depth d
  const closeTo = (depth) => { lists.length = depth; lastItems.length = depth }
  const openList = (d, ordered, parentItem) => {
    const node = { ordered, items: [] }
    ;(parentItem ? parentItem.children : root.children).push(node)
    lists[d] = node
    lastItems[d] = null
  }

  let lastItem = null // most recent item overall; indented lines continue it
  let i = start
  for (; i < lines.length; i++) {
    const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/)
    if (m) {
      const ordered = /\d/.test(m[2])
      const d = Math.min(Math.floor(m[1].replace(/\t/g, '  ').length / 2), lists.length)
      if (lists.length > d + 1) closeTo(d + 1) // drop lists nested deeper than this item
      if (d === lists.length) openList(d, ordered, d > 0 ? lastItems[d - 1] : null)
      else if (lists[d].ordered !== ordered) {
        closeTo(d) // same depth but different type: start a sibling list
        openList(d, ordered, d > 0 ? lastItems[d - 1] : null)
      }
      // item text is escaped here, like every other renderInline call site, so
      // angle brackets in a list item stay text instead of becoming elements
      const item = { text: escapeHtml(m[3]), children: [] }
      lists[d].items.push(item)
      lastItems[d] = item
      lastItem = item
      continue
    }
    // blank lines inside a list (loose list) don't end the block
    if (!lines[i].trim() && lastItem) {
      const ahead = lines.slice(i).find((l) => l.trim())
      // no i++ here: the for loop's own step already moves past this blank line
      if (ahead === undefined || /^(?:\s*(?:[-*+]|\d+[.)])\s+|\s{2,}\S)/.test(ahead)) continue
      break
    }
    // plain indented line right after an item continues that item
    if (lastItem && /^\s{2,}\S/.test(lines[i])) {
      lastItem.text += '<br>' + escapeHtml(lines[i].trim())
      continue
    }
    break
  }

  const ser = (node) => {
    const tag = node.ordered ? 'ol' : 'ul'
    return `<${tag}>` + node.items.map((it) => '<li>' + renderInline(it.text, opts) + (it.children.length ? it.children.map(ser).join('') : '') + '</li>').join('') + `</${tag}>`
  }
  return [root.children.map(ser).join(''), i]
}

// -- block level ----------------------------------------------------------------
export function renderMarkdown(src, opts) {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n')
  let html = ''
  let i = 0
  while (i < lines.length) {
    const line = lines[i]

    if (!line.trim()) { i++; continue }

    // fenced code block
    const fence = line.match(/^\s*(`{3,}|~{3,})\s*(\S*)\s*$/)
    if (fence) {
      const close = new RegExp('^\\s*' + fence[1][0] + '{3,}\\s*$')
      const body = []
      i++
      while (i < lines.length && !close.test(lines[i])) body.push(lines[i++])
      i++
      html += `<pre data-lang="${escapeHtml(fence[2] || '')}"><code>` + escapeHtml(body.join('\n')) + '</code></pre>'
      continue
    }

    // heading
    const head = line.match(/^(#{1,6})\s+(.*?)(\s*#*)$/)
    if (head) {
      const n = head[1].length
      html += `<h${n}>` + renderInline(escapeHtml(head[2]), opts) + `</h${n}>`
      i++
      continue
    }

    // horizontal rule
    if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      html += '<hr>'
      i++
      continue
    }

    // table
    if (isTableRow(line) && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
      const header = splitTableRow(line)
      i += 2
      let rows = ''
      while (i < lines.length && isTableRow(lines[i])) rows += '<tr>' + splitTableRow(lines[i++]).map((c) => '<td>' + renderInline(escapeHtml(c), opts) + '</td>').join('') + '</tr>'
      html += '<table><thead><tr>' + header.map((c) => '<th>' + renderInline(escapeHtml(c), opts) + '</th>').join('') + '</tr></thead><tbody>' + rows + '</tbody></table>'
      continue
    }

    // blockquote (lazy continuation lines folded in)
    if (/^\s*>/.test(line)) {
      const body = []
      while (i < lines.length && (/^\s*>/.test(lines[i]) || (body.length && lines[i].trim() && !/^\s*(?:#{1,6}\s|`{3,}|~{3,}|(?:[-*+]|\d+[.)])\s)/.test(lines[i])))) {
        body.push(lines[i].replace(/^\s*>\s?/, ''))
        i++
      }
      html += '<blockquote>' + renderMarkdown(body.join('\n'), opts) + '</blockquote>'
      continue
    }

    // list
    if (/^\s*(?:[-*+]|\d+[.)])\s+/.test(line)) {
      const [listHtml, next] = buildList(lines, i, opts)
      html += listHtml
      i = next
      continue
    }

    // paragraph: consecutive plain lines joined with <br>, matching the old
    // pre-wrap display so single newlines in chat text stay visible
    const para = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\s*(?:#{1,6}\s|`{3,}|~{3,}|>|(?:[-*+]|\d+[.)])\s)/.test(lines[i]) &&
      !/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i]) &&
      !(isTableRow(lines[i]) && i + 1 < lines.length && isTableDivider(lines[i + 1]))
    ) {
      para.push(lines[i++])
    }
    // 整段可按 JSON 解析的结果不换链接（ADR 0143）：识别仍记录，只是不替换
    let paraOpts = opts
    if (opts && opts.sharedLinks) {
      const t = para.join('\n').trim()
      if (t.startsWith('{') || t.startsWith('[')) {
        try { JSON.parse(t); paraOpts = { ...opts, sharedLinks: null } } catch {}
      }
    }
    html += '<p>' + para.map((l) => renderLine(l, paraOpts)).join('<br>') + '</p>'
  }
  return html
}
