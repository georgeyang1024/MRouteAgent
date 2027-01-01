// 迟到事件处理（decision-log §11 ③）：定稿识别在轮次结束后于后台线程完成，
// `shared_files` 事件可能晚于终态 status 到达；把文件列表写进对应 turn 的任务行。
export function applySharedFilesToTasks(tasks, taskId, files) {
  if (!Array.isArray(tasks) || !taskId) return tasks
  const list = Array.isArray(files) ? files.map((f) => String(f)) : []
  let changed = false
  const out = tasks.map((t) => {
    if (!t || t.id !== taskId) return t
    const cur = Array.isArray(t.shared_files) ? t.shared_files : []
    if (cur.length === list.length && cur.every((v, i) => v === list[i])) return t
    changed = true
    return { ...t, shared_files: list }
  })
  return changed ? out : tasks
}
