// 改动抽屉的纯逻辑（spec 0113 / ADR 0113）：路径展示、记录 diff 行、
// git 统一 diff 文本的解析与徽标判定。不碰 DOM，node --test 直接测。

/** 一个路径拆成文件名和目录，列表两行展示用。 */
export function fileParts(path) {
  const i = path.lastIndexOf('/')
  return i < 0 ? { name: path, dir: '' } : { name: path.slice(i + 1), dir: path.slice(0, i) }
}

/** 一条会话改动记录的 diff 行：edit 用 lineDiff，write 整文件每行都是新增。
 *  返回 [{sign:' '|'-'|'+', text}]，给 diffHtml 渲染。 */
export function recordLines(rec) {
  if (!rec) return []
  if (rec.tool === 'write') {
    return (rec.content || '').replace(/\n$/, '').split('\n').map((text) => ({ sign: '+', text }))
  }
  return lineDiffOf(rec.oldText || '', rec.newText || '')
}

// 与 util.js 的 lineDiff 相同的 LCS 算法；这里复制一份极简实现，避免 changes.js
// 依赖 Vue 的 util.js（node --test 不加载 .vue 生态）。
function lineDiffOf(a, b) {
  const al = a.replace(/\n$/, '').split('\n')
  const bl = b.replace(/\n$/, '').split('\n')
  const n = al.length, m = bl.length
  if (n * m > 250000) {
    return [...al.map((t) => ({ sign: '-', text: t })), ...bl.map((t) => ({ sign: '+', text: t }))]
  }
  const dp = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1))
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      dp[i][j] = al[i] === bl[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
  const out = []
  let i = 0, j = 0
  while (i < n && j < m) {
    if (al[i] === bl[j]) { out.push({ sign: ' ', text: al[i] }); i++; j++ }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { out.push({ sign: '-', text: al[i] }); i++ }
    else { out.push({ sign: '+', text: bl[j] }); j++ }
  }
  while (i < n) out.push({ sign: '-', text: al[i++] })
  while (j < m) out.push({ sign: '+', text: bl[j++] })
  return out
}

/** git diff（unified）文本 → diff 行。头部的 diff/index/---/+++ 行跳过，
 *  @@ hunk 头显示为 sign 'h'，供样式区分。 */
export function parseDiffText(text) {
  const out = []
  for (const line of (text || '').split('\n')) {
    if (/^(diff --git|index |--- |\+\+\+ |old mode|new mode|similarity index|rename )/.test(line)) continue
    if (line.startsWith('@@')) { out.push({ sign: 'h', text: line }); continue }
    if (line.startsWith('+') || line.startsWith('-') || line.startsWith(' ')) {
      out.push({ sign: line[0] === ' ' ? ' ' : line[0], text: line.slice(1) })
    }
  }
  return out
}

/** 会话文件列表行的徽标键（按优先级）：新文件/已被外部修改/不可重建/已应用/已撤回。 */
export function fileFlags(file) {
  if (!file || !file.records) return []
  if (file.status === 'gone') return ['gone']
  const flags = []
  if (file.isNew) flags.push('new')
  if (file.status === 'conflict') flags.push('conflict')
  if (file.records.some((r) => r.oversized)) flags.push('unrec')
  if (file.status === 'applied') flags.push('applied')
  if (file.records.every((r) => r.reverted)) flags.push('reverted')
  return flags
}

/** 仓库文件列表行的徽标键：已暂存/未跟踪/二进制/超大。 */
export function gitFlags(file) {
  if (!file) return []
  const flags = []
  if (file.staged) flags.push('staged')
  if (file.untracked) flags.push('untracked')
  if (file.binary) flags.push('binary')
  if (file.oversized) flags.push('oversized')
  return flags
}
