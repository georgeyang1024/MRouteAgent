// 弹层定位（ADR 0116 §6，2026-12-11 补）：按锚点矩形与弹层尺寸算固定定位并做
// 视口边界收敛，弹层不参与文档布局、不再把页面撑长。不依赖浏览器，node --test 直接测。
// 视图先用绝对定位把弹层画出来量好尺寸，再调用本函数换成固定定位。

export const POPUP_GAP = 8        // 弹层与锚点的间距（箭头穿在这里）
export const VIEWPORT_MARGIN = 8  // 弹层离视口边缘的最小距离
const CARET_HALF = 8              // 箭头中心离弹层左右边缘的最小距离（箭头宽约 11px）

/** anchor、popup、viewport 都是 {left, top, width, height}（viewport 的 left/top 恒为 0）。
 *  优先弹在锚点上方；上方放不下且下方放得下就翻到下方；两头都放不下取剩余空间多的
 *  一头并压回视口内。水平方向先与锚点左边对齐，贴边时收进视口。
 *  返回 { left, top, placement: 'top' | 'bottom', caret }，caret 是箭头中心
 *  距弹层左边缘的像素数（已收进弹层内）。 */
export function placePopup(anchor, popup, viewport, gap = POPUP_GAP) {
  const margin = VIEWPORT_MARGIN
  const vw = Math.max(0, viewport?.width || 0)
  const vh = Math.max(0, viewport?.height || 0)
  const width = Math.min(popup?.width || 0, Math.max(0, vw - margin * 2))
  const height = popup?.height || 0

  const roomAbove = (anchor?.top ?? 0) - gap - margin
  const roomBelow = vh - ((anchor?.top ?? 0) + (anchor?.height ?? 0)) - gap - margin
  let placement = 'top'
  if (roomAbove < height && roomBelow >= height) placement = 'bottom'
  else if (roomAbove < height && roomBelow < height) placement = roomBelow > roomAbove ? 'bottom' : 'top'

  const top = placement === 'top'
    ? Math.max(margin, (anchor?.top ?? 0) - gap - height)
    : Math.min(vh - margin - height, (anchor?.top ?? 0) + (anchor?.height ?? 0) + gap)
  const leftMin = margin
  const leftMax = Math.max(margin, vw - margin - width)
  const left = Math.min(leftMax, Math.max(leftMin, anchor?.left ?? 0))

  const caret = Math.round(Math.min(width - CARET_HALF,
    Math.max(CARET_HALF, (anchor?.left ?? 0) + (anchor?.width ?? 0) / 2 - left)))
  return { left: Math.round(left), top: Math.round(top), placement, caret }
}
