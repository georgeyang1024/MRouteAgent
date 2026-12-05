// 文件说明：工具调用折叠行的参数摘要（ADR 0017「折叠行的路径显示」）。纯函数，不碰 DOM，
// 对话页、会话查看器和智能体任务详情页共用；node --test 能直接测。
// 时间：2026-11-20

/** 一次工具调用的参数摘要：依次取 command、path、query，都没有就取第一个参数值。
 *  返回 { text, path }：path 为真表示摘要就是 path 参数，显示时从前面省略、保住末尾的文件名；
 *  其它摘要（命令、搜索词、网址等）照旧在末尾省略。参数不是 JSON 时原样返回、按非路径处理。 */
export function toolBrief(args) {
  let obj
  try {
    obj = JSON.parse(args)
  } catch {
    return { text: String(args ?? ''), path: false }
  }
  if (!obj || typeof obj !== 'object') return { text: String(args ?? ''), path: false }
  // command 优先：同时带 command 和 path 的调用，摘要显示的是命令，不按路径处理
  if (obj.command == null && typeof obj.path === 'string' && obj.path) return { text: obj.path, path: true }
  const first = obj.command ?? obj.path ?? obj.query ?? Object.values(obj)[0]
  return { text: typeof first === 'string' ? first : JSON.stringify(first) ?? '', path: false }
}
