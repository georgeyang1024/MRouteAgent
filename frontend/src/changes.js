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
 *  每个 @@ hunk 一块，携带新旧起始行号供 diffHtml 的双列行号用，header 是它的 @@ 行
 *  （丢弃这一块时带回服务端核对 diff 没变）。没有 @@ 头的文本（未跟踪文件）整段算一块。 */
export function gitDiffBlocks(text) {
  const lines = (text || '').split('\n')
  const hasHunk = lines.some((line) => line.startsWith('@@'))
  const blocks = []
  let cur = null
  for (const line of lines) {
    if (hasHunk && /^(diff --git|index |--- |\+\+\+ |old mode|new mode|similarity index|rename )/.test(line)) continue
    if (line.startsWith('@@')) {
      const m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)?/.exec(line)
      cur = { header: line, oldStart: m ? Number(m[1]) : null, newStart: m ? Number(m[2]) : null, lines: [] }
      blocks.push(cur)
      continue
    }
    const body = line.startsWith('+') || line.startsWith('-') || line.startsWith(' ')
    if (!cur) {
      if (!hasHunk && body) {
        cur = { header: '', oldStart: null, newStart: null, lines: [] }
        blocks.push(cur)
      } else continue
    }
    if (body) cur.lines.push({ sign: line[0] === ' ' ? ' ' : line[0], text: line.slice(1) })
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

// -- 会话中途的文件改动（展开按钮闪 3 下提醒） --------------------------------
// 工具结果事件里只有名字和输出，没有参数：write/edit 一定动了文件，shell 命令要
// 看它所属调用的 command。命令里改文件的原语与后端命令产物启发式同口径（重定向、
// tee、cp/mv 的目标、rm），/dev /proc /sys 下的目标不算；尽力而为，漏检不算错。
const SHELL_TOOLS = new Set(['bash', 'powershell', 'bash_background', 'powershell_background'])
const PSEUDO = ['/dev', '/proc', '/sys']

function commandTargets(command) {
  const out = []
  for (const m of command.matchAll(/(?:>>?|\btee)\s*(?:&\d\s*)?['"]?([^\s'";|&]+)['"]?/g)) out.push(m[1])
  for (const m of command.matchAll(/(?:^|;|&&|\|\|)\s*(?:cp|mv)\s+(?:-\S+\s+)*(\S+)\s+(\S+)/g)) out.push(m[2])
  for (const m of command.matchAll(/(?:^|;|&&|\|\|)\s*rm\s+(?:-\S+\s+)*(\S+)/g)) out.push(m[1])
  return out
}

/** 一次工具结果是否动了文件（创建/修改/删除）：result 是 tool_result 事件的 data，
 *  call 是它所属的工具调用（{name, arguments}），shell 命令的参数从那里取。 */
export function touchesFiles(result, call) {
  if (!result || result.is_error) return false
  if (result.name === 'write' || result.name === 'edit') return true
  if (!SHELL_TOOLS.has(result.name)) return false
  let args
  try { args = JSON.parse(call?.arguments) } catch { return false }
  const command = args?.command
  if (typeof command !== 'string') return false
  return commandTargets(command).some((t) => !PSEUDO.some((p) => t === p || t.startsWith(p + '/')))
}
