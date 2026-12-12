<script setup>
// 文件说明：模型设置页的「导入模型」弹窗（ADR 0072）。打开即扫描服务所在机器上的外部 agent，
// 左栏选 agent，右栏按供应商勾选模型后导入。扫描会探测每个供应商是不是 OpenAI Chat 格式，
// 模型分可导入、已存在、暂不支持、探测失败（可勾选，带警告）四种。
// 时间：2026-11-24
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import UiIcon from './UiIcon.vue'

const emit = defineEmits(['close', 'imported'])

const phase = ref('scanning') // 当前阶段：scanning 扫描中 | ready 可勾选 | importing 导入中 | done 已导入
const error = ref('') // 最近一次出错的提示
const scan = ref(null) // POST /import/models/scan 的结果
const agentKey = ref('') // 左栏选中的 agent 的 key
const picked = reactive(new Set()) // 勾选的模型条目（pick）
const result = ref(null) // POST /import/models 的结果

const agent = computed(() => scan.value?.agents.find((a) => a.key === agentKey.value) || null)
const pickedModels = computed(() =>
  (agent.value?.providers || []).flatMap((p) => p.models.filter((m) => picked.has(m.pick))))
const anyFailedPicked = computed(() => pickedModels.value.some((m) => m.status === 'failed'))

// 扫描（重新扫描）外部 agent；尽量保持原来选中的 agent，否则选第一个有可导入模型的。
async function runScan() {
  phase.value = 'scanning'
  error.value = ''
  picked.clear()
  try {
    scan.value = await api.post('/import/models/scan')
    const keep = scan.value.agents.find((a) => a.key === agentKey.value)
    const first = scan.value.agents.find((a) => a.counts.ok) || scan.value.agents[0]
    selectAgent((keep || first)?.key || '')
    phase.value = 'ready'
  } catch (e) {
    error.value = e.message
    phase.value = 'ready'
  }
}
onMounted(runScan)

// 切换左栏的 agent，默认勾上它全部可导入的模型：常见情况就是「全都要」。
function selectAgent(key) {
  agentKey.value = key
  picked.clear()
  for (const p of agent.value?.providers || []) for (const m of p.models) if (m.status === 'ok') picked.add(m.pick)
}

// 能勾选的状态：可导入，或探测失败（带警告）。
const tickable = (m) => m.status === 'ok' || m.status === 'failed'
// 勾选或取消一个模型。
function toggle(m) {
  if (!tickable(m)) return
  if (picked.has(m.pick)) picked.delete(m.pick)
  else picked.add(m.pick)
}
// 勾选或取消一个供应商下全部可导入的模型。
function setProvider(p, on) {
  for (const m of p.models) {
    if (m.status !== 'ok') continue
    if (on) picked.add(m.pick)
    else picked.delete(m.pick)
  }
}
// 供应商的总勾选框是否显示为勾上：它下面可导入的模型全都勾上了。
const providerAllOn = (p) => p.models.some((m) => m.status === 'ok') && p.models.every((m) => m.status !== 'ok' || picked.has(m.pick))

// agent 所在主目录的显示文字，标明 Windows 或 WSL 一侧。
function where(a) {
  if (a.home_kind === 'wsl') return t('modelImport.homeWsl', { distro: a.distro, home: a.home })
  if (a.home_kind === 'windows') return t('modelImport.homeWindows', { home: a.home })
  return a.home
}
// 供应商探测失败或暂不支持的原因文字。
function reasonText(p) {
  const base = t('modelImport.reasons.' + p.reason, { format: p.format })
  return p.detail ? `${base}: ${p.detail}` : base
}
// 模型上下文的显示文字；配置和探测都没给时显示默认值。
function contextText(m) {
  return m.context_window ? m.context_window.toLocaleString() : t('modelImport.ctxDefault')
}

// 导入勾选的模型；有探测失败的就带上 include_failed。扫描过期时自动重扫，请人再确认一次。
async function doImport() {
  if (!pickedModels.value.length) return
  phase.value = 'importing'
  error.value = ''
  try {
    result.value = await api.post('/import/models', {
      scan_id: scan.value.scan_id, agent: agentKey.value,
      picks: pickedModels.value.map((m) => m.pick), include_failed: anyFailedPicked.value,
    })
    phase.value = 'done'
    emit('imported')
  } catch (e) {
    if (/expired/i.test(e.message)) {
      // 扫描结果只保留 10 分钟：重新扫描，让人再看一眼。
      await runScan()
      error.value = t('modelImport.expired')
    } else {
      error.value = e.message
      phase.value = 'ready'
    }
  }
}
</script>

<template>
  <div class="modal-mask fit">
    <div class="modal import-modal">
      <div class="row" style="margin-bottom: 4px">
        <h2 style="margin: 0">{{ t('modelImport.title') }}</h2>
        <span class="spacer"></span>
        <button v-if="phase !== 'done'" class="ghost" :disabled="phase === 'scanning' || phase === 'importing'" @click="runScan">
          {{ t('modelImport.rescan') }}
        </button>
      </div>
      <p class="hint" style="margin: 0 0 10px">{{ t('modelImport.intro') }}</p>
      <p v-if="error" class="error-text">{{ error }}</p>

      <p v-if="phase === 'scanning'" class="muted import-wait">{{ t('modelImport.scanning') }}</p>

      <template v-else-if="phase === 'done' && result">
        <div class="import-body import-result">
          <p>{{ t('modelImport.done', { models: result.models_imported.length, created: result.providers_created.length,
                                         reused: result.providers_reused.length, skipped: result.models_skipped.length }) }}</p>
          <dl class="import-summary">
            <template v-if="result.providers_created.length">
              <dt>{{ t('modelImport.created') }}</dt><dd>{{ result.providers_created.join(', ') }}</dd>
            </template>
            <template v-if="result.providers_reused.length">
              <dt>{{ t('modelImport.reused') }}</dt><dd>{{ result.providers_reused.join(', ') }}</dd>
            </template>
            <template v-if="result.models_imported.length">
              <dt>{{ t('modelImport.imported') }}</dt>
              <dd class="mono small">{{ result.models_imported.map((m) => m.model).join(', ') }}</dd>
            </template>
            <template v-if="result.models_skipped.length">
              <dt>{{ t('modelImport.skipped') }}</dt>
              <dd class="mono small">{{ result.models_skipped.map((m) => `${m.model} (${t('modelImport.status.' + m.reason)})`).join(', ') }}</dd>
            </template>
          </dl>
          <p class="hint">{{ t('modelImport.afterHint') }}</p>
        </div>
        <div class="row import-foot">
          <span class="spacer"></span>
          <button @click="emit('close')">{{ t('common.close') }}</button>
        </div>
      </template>

      <template v-else-if="scan">
        <p v-if="!scan.agents.length" class="muted">{{ t('modelImport.none') }}</p>
        <div v-else class="import-body">
          <div class="import-agents">
            <button v-for="a in scan.agents" :key="a.key" type="button" class="import-agent"
                    :class="{ active: a.key === agentKey }" @click="selectAgent(a.key)">
              <strong>{{ a.name }}</strong>
              <span class="small muted ellipsis" :title="where(a)">{{ where(a) }}</span>
              <span class="small" :class="a.counts.ok ? 'ok-text' : 'muted'">{{ t('modelImport.counts', { ok: a.counts.ok }) }}</span>
            </button>
          </div>
          <div class="import-models">
            <p v-if="!agent" class="muted">{{ t('modelImport.pickAgent') }}</p>
            <template v-else>
              <p class="small muted mono ellipsis" :title="agent.files.join('\n')">{{ agent.files.join(' · ') }}</p>
              <p v-for="(prob, i) in agent.problems" :key="i" class="warn-text small">
                {{ t('modelImport.problems.' + prob.code) }}<span v-if="prob.detail">: {{ prob.detail }}</span>
              </p>
              <p v-if="!agent.providers.length && !agent.problems.length" class="muted">{{ t('modelImport.noModels') }}</p>
              <section v-for="p in agent.providers" :key="p.index" class="import-provider">
                <div class="row import-provider-head">
                  <label class="row" :title="t('modelImport.selectProvider')">
                    <input type="checkbox" :checked="providerAllOn(p)" :disabled="!p.models.some((m) => m.status === 'ok')"
                           @change="setProvider(p, $event.target.checked)" />
                    <strong>{{ p.name }}</strong>
                  </label>
                  <span class="mono small muted ellipsis" :title="p.base_url">{{ p.base_url || '—' }}</span>
                </div>
                <div class="import-notes small">
                  <span v-if="p.existing" class="muted">{{ t('modelImport.sameAs', { name: p.existing.name }) }}</span>
                  <span v-if="p.key" class="muted mono">{{ p.key }}</span>
                  <span v-if="p.key_env" class="warn-text">{{ t('modelImport.keyEnv', { env: p.key_env }) }}</span>
                  <span v-if="p.inferred" class="warn-text">{{ t('modelImport.inferred', { format: p.format }) }}</span>
                  <span v-if="p.status !== 'ok'" :class="p.status === 'failed' ? 'error-text' : 'muted'">{{ reasonText(p) }}</span>
                </div>
                <table class="import-table">
                  <tbody>
                    <tr v-for="m in p.models" :key="m.pick" :class="{ off: !tickable(m) }" @click="toggle(m)">
                      <td class="shrink"><input type="checkbox" :checked="picked.has(m.pick)" :disabled="!tickable(m)"
                                               @click.stop @change="toggle(m)" /></td>
                      <td class="mono">{{ m.model }}<span v-if="m.vision" class="vision-badge" :title="t('models.vision')"><UiIcon name="image" :size="13" /></span>
                        <div v-if="m.label" class="small muted">{{ m.label }}</div></td>
                      <td class="nowrap small muted import-ctx">{{ contextText(m) }}</td>
                      <td class="shrink"><span class="badge" :class="'imp-' + m.status">{{ t('modelImport.status.' + m.status) }}</span></td>
                    </tr>
                  </tbody>
                </table>
              </section>
            </template>
          </div>
        </div>
        <p v-if="scan.not_scanned.length" class="hint">{{ t('modelImport.notScanned', { names: scan.not_scanned.join(', ') }) }}</p>
        <p v-if="anyFailedPicked" class="warn-text small">{{ t('modelImport.failedWarn') }}</p>
        <div class="row import-foot">
          <span class="spacer"></span>
          <button type="button" class="ghost" @click="emit('close')">{{ t('common.cancel') }}</button>
          <button type="button" :disabled="!pickedModels.length || phase === 'importing'" @click="doImport">
            {{ phase === 'importing' ? t('modelImport.importing') : t('modelImport.importN', { n: pickedModels.length }) }}
          </button>
        </div>
      </template>

      <div v-else class="row import-foot">
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="emit('close')">{{ t('common.close') }}</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.import-modal { max-width: 1000px; width: calc(100vw - 32px); height: calc(100vh - 48px); max-height: 820px;
  display: flex; flex-direction: column; min-height: 0; }
.import-wait { flex: 1; }
.import-body { flex: 1; min-height: 0; display: flex; gap: 12px; }
.import-result { display: block; overflow: auto; }
.import-agents { width: 230px; flex-shrink: 0; overflow: auto; display: flex; flex-direction: column; gap: 6px; }
.import-agent { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; text-align: left;
  background: var(--panel); color: var(--text); border: 1px solid var(--border); padding: 8px 10px; }
.import-agent.active { border-color: var(--info); background: var(--info-bg); }
.import-agent .ellipsis { max-width: 100%; }
.import-models { flex: 1; min-width: 0; overflow: auto; border-left: 1px solid var(--border); padding-left: 12px; }
.import-provider { margin-bottom: 14px; }
.import-provider-head { gap: 10px; flex-wrap: nowrap; }
.import-provider-head .ellipsis { min-width: 0; }
.import-notes { display: flex; flex-wrap: wrap; gap: 4px 12px; margin: 2px 0 4px 24px; }
.import-table { width: 100%; }
.import-table td { padding: 4px 8px; }
.import-table td.import-ctx { width: 150px; text-align: right; }
.import-table tr { cursor: pointer; }
.import-table tr.off { cursor: default; opacity: 0.6; }
.import-foot { margin-top: 10px; gap: 8px; }
.import-summary { display: grid; grid-template-columns: max-content 1fr; gap: 6px 12px; }
.import-summary dt { color: var(--muted); }
.import-summary dd { margin: 0; word-break: break-word; }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: block; }
.badge.imp-ok { color: var(--ok); background: var(--ok-bg); }
.badge.imp-exists { color: var(--idle); background: var(--idle-bg); }
.badge.imp-unsupported { color: var(--idle); background: var(--idle-bg); }
.badge.imp-failed { color: var(--err); background: var(--err-bg); }
@media (max-width: 720px) {
  .import-body { flex-direction: column; }
  .import-agents { width: auto; flex-direction: row; flex-wrap: wrap; max-height: 160px; }
  .import-models { border-left: none; padding-left: 0; }
}
</style>
