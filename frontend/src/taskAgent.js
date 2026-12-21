// 任务界面的纯逻辑（ADR 0120、ADR 0130）：查询参数与新建任务请求体。
// 任务一律使用通用 agent，不再有 agent 过滤、下拉或读配置（ADR 0130）。
// 不依赖浏览器，node --test 直接测；Vue 视图只负责把结果画出来。

/** 拼 GET /api/tasks 的查询串：四个参数永远都在。 */
export function taskFilterQuery({ status = '', q = '', limit, offset } = {}) {
  const params = new URLSearchParams()
  params.set('status', String(status || ''))
  params.set('q', String(q || '').trim())
  params.set('limit', String(limit ?? 0))
  params.set('offset', String(offset ?? 0))
  return params.toString()
}

/** 提交新建任务请求体（spec 0118，ADR 0120；ADR 0130 去掉 agent）：
 *  四项各自可跟随默认，照新建对话弹窗的做法：字段一直可编辑，
 *  改了那一项才把它的 *Follow 置 false 并发出去；没改的项不传。
 *  兼容旧的单一 follow 参数（勾上＝四项全跟默认，不勾＝四项全按填写值）。
 */
export function taskCreateBody({ instruction, cwd, minutes = '',
                                 model_id = '', steps = '', pct = 85, follow,
                                 modelFollow, stepsFollow, timeoutFollow, pctFollow } = {}) {
  const body = { instruction, cwd }
  const all = follow === undefined ? null : !!follow
  const ownModel = all !== null ? !all : modelFollow === false
  const ownSteps = all !== null ? !all : stepsFollow === false
  const ownTimeout = all !== null ? !all : timeoutFollow === false
  const ownPct = all !== null ? !all : pctFollow === false
  if (ownModel) {
    const id = Number(model_id)
    if (Number.isFinite(id) && id > 0) {
      body.model_id = Math.floor(id)
    }
  }
  if (ownSteps && steps !== '' && steps != null) {
    const n = Math.floor(Number(steps) || 0)
    if (n >= 0) body.max_steps = n
  }
  const pctN = Number(pct)
  // 未改（仍是默认 85）就不发：与“没改的项不传”一致，语义上和手设 85 完全等价
  if (ownPct && Number.isFinite(pctN) && pctN >= 20 && pctN <= 95 && pctN !== 85) {
    body.compaction_threshold = pctN / 100
  }
  if (ownTimeout && minutes !== '' && minutes != null) {
    body.timeout_s = Number(minutes) * 60
  }
  return body
}
