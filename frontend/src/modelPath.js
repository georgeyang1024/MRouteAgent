// 模型路径的显示口径（2026-12-27）：一轮用过多个模型时，界面只显示
// 「开始模型 → 轮换 N 次 → 最终模型」，不再逐个罗列中间模型（模型名很长时
// 会把信息行、表格撑出横向滚动条）；只有一个模型时原样显示。
// 轮换次数优先用 trace 里的 failover 次数（switches），没给或为 0 时取不同模型数减一。

export function modelPath(models, switches) {
  const list = (Array.isArray(models) ? models : []).filter((m) => typeof m === 'string' && m)
  if (!list.length) return null
  const start = list[0]
  const end = list[list.length - 1]
  const given = Number(switches)
  const count = start === end ? 0
    : (Number.isFinite(given) && given > 0 ? Math.floor(given) : list.length - 1)
  return { start, end, switches: count, all: list.join(' → ') }
}

// 显示文字：只有一个模型（开始 = 最终）就是它自己；轮换 1 次（只有前后两个模型）
// 只显示「开始 → 最终」，不写次数；轮换 ≥2 次显示「开始 → <轮换 N 次> → 最终」。
// switchesLabel(n) 负责把次数翻成当前语言的文字（轮换 N 次 / N failovers）。
export function modelPathText(path, switchesLabel) {
  if (!path || !path.start) return ''
  if (path.start === path.end) return path.start
  if (!(path.switches > 1)) return `${path.start} → ${path.end}`
  return `${path.start} → ${switchesLabel(path.switches)} → ${path.end}`
}

// 从模型数组直接得到显示文字（列表 / 表格 / 活动详情用）。
export function modelsLabel(models, switches, switchesLabel) {
  return modelPathText(modelPath(models, switches), switchesLabel)
}
