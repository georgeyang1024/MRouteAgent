// 改动抽屉的纯逻辑（spec 0113 / ADR 0113）：路径展示、记录 diff 行、
// git 统一 diff 文本的解析与徽标判定。不碰 DOM，node --test 直接测。
// 行级 LCS 与 util.js 共用 diff.js（spec 0113 review：不留两份副本）。
import { lineDiff } from './diff.js'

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
  return lineDiff(rec.oldText || '', rec.newText || '')
}



/** git diff（unified）文本 → 逐 hunk 的 diff 块：头部的 diff/index/---/+++ 行跳过，
 *  每个 @@ hunk 一块，携带新旧起始行号供 diffHtml 的双列行号用。 */
export function gitDiffBlocks(text) {
  const blocks = []
  let cur = null
  for (const line of (text || '').split('\n')) {
    if (/^(diff --git|index |--- |\+\+\+ |old mode|new mode|similarity index|rename )/.test(line)) continue
    if (line.startsWith('@@')) {
      const m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)?/.exec(line)
      cur = { oldStart: m ? Number(m[1]) : null, newStart: m ? Number(m[2]) : null, lines: [] }
      blocks.push(cur)
      continue
    }
    if (!cur) continue
    if (line.startsWith('+') || line.startsWith('-') || line.startsWith(' ')) {
      cur.lines.push({ sign: line[0] === ' ' ? ' ' : line[0], text: line.slice(1) })
    }
  }
  return blocks
}

/** 会话文件列表行的徽标键（按优先级）：新文件/已被外部修改/不可重建/已应用/已撤回。 */
export function fileFlags(file) {
  if (!file) return []
  if (file.status === 'gone') return ['gone']
  if (file.status === 'unrec') return ['unrec']  // 命令产物：没有记录，不可重建
  if (!file.records) return []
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
