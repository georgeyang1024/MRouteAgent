// 行级 diff 的纯逻辑（spec 0113 review 抽出）：从 util.js 移到这里，让 util.js
// 和改动抽屉的 changes.js 共用一份 LCS，而不是各留一份副本。

/** Line-level diff of two texts, unified-diff order: [{sign: ' ' | '-' | '+', text}].
    LCS over the lines; when either side is huge the preview gives up on aligning
    them and simply shows the old block out and the new block in. */
export function lineDiff(a, b) {
  const al = (a || '').replace(/\n$/, '').split('\n')
  const bl = (b || '').replace(/\n$/, '').split('\n')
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
