<script setup>
// agent 编辑弹窗：表单/YAML 两页签；
// 表单按 EDIT_GROUPS 分区，每行「定义勾选 | 标签+key | 控件」，没勾的行只读、
// 显示系统当前值（对话设置）；Skills/MCP 行是 chips ＋多选弹窗；模型行是下拉
// （auto 排序 + pin: 供应商/模型）。被场景钳制的行带 ⚠。行数据与校验仍是
// agentForm.js 的纯函数。
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import {
  EDIT_GROUPS, catalogOptions, clampByKey, displayValue, filterCatalog, keyRows, moveItem,
  selectedChars, selectedItems, systemValues, toggleSelected,
} from '../agentForm'
import UiIcon from './UiIcon.vue'

const props = defineProps({
  agent: { type: Object, default: null }, // 列表里被编辑的行（至少有 name/system）
  cwd: { type: String, default: '' },
})
const emit = defineEmits(['close', 'saved'])

const SORTS = ['low', 'high', 'usage', 'delivery', 'speed']
const BOOL_KEYS = ['modify_exec', 'bash_bg', 'schedules', 'subagents', 'vision',
  'image_gen', 'video_gen', 'memory', 'project_instructions', 'system_instructions']
const LIST_TEXT_KEYS = ['tools_allow', 'tools_deny'] // 逗号分隔的文本行
const ITEM_KEYS = ['skills', 'mcp']                 // chips ＋弹窗的行
const NUM_KEYS = ['max_steps', 'timeout_s']

const name = computed(() => props.agent?.name || '')
const path = computed(() => props.agent?.path || detail.value?.path || '')
const display = computed(() =>
  props.agent?.display_name || detail.value?.brief?.display_name || detail.value?.display_name || name.value)

const tab = ref('form')
const rows = ref([])
const yaml = ref('')
const detail = ref(null)
const models = ref([])
const computers = ref([])
const busy = ref(false)
const error = ref('')

onMounted(async () => {
  await loadForm()
  try {
    const list = await api.get('/models')
    models.value = Array.isArray(list) ? list : list?.models || []
  } catch { models.value = [] }
  try {
    computers.value = (await api.get('/computers')).items || []
  } catch { computers.value = [] }
})

// 拉取表单数据并重建行；保存后也用它停留在当前编辑位置（不重置表单）。
async function loadForm() {
  error.value = ''
  try {
    const query = props.cwd ? '?cwd=' + encodeURIComponent(props.cwd) : ''
    const enc = encodeURIComponent(name.value)
    const d = await api.get('/agents/' + enc + query)
    const raw = await api.get('/agents/' + enc + '/raw' + query)
    detail.value = { ...detail.value, ...d }
    yaml.value = raw.yaml
    const defined = {}
    for (const [key, entry] of Object.entries(d.config?.keys || {})) {
      if (entry.source === 'agent' && key !== 'prompt' && key !== 'description') defined[key] = entry.value
    }
    // 写回的是定义本身，不是拼装后的值。
    for (const [key, value] of Object.entries(raw.keys || {})) defined[key] = value
    rows.value = keyRows(defined, systemValues(d.system_config || {}), d.system_config?.page || '')
  } catch (e) {
    error.value = e.message
  }
}

const rowOf = (key) => rows.value.find((r) => r.key === key)

// 运行电脑（ADR 0130）：不绑定=本机，绑定后该 agent 的对话/任务/接入/团队成员轮在对应电脑执行。
const computerOptions = computed(() => computers.value.map((c) => ({
  value: c.id,
  label: `${c.name}（${c.id}）· ${t('computers.status.' + (c.enabled ? c.status : 'disabled'))}`,
})))
const computerMissing = (row) => !!row.value && !computers.value.some((c) => c.id === row.value)

const iconRow = computed(() => rowOf('icon'))
const nameRow = computed(() => rowOf('name'))
const label = (key) => { const v = t('agentKeys.' + key); return v === 'agentKeys.' + key ? key : v }

// 场景钳制（ADR 0116 第 2 节）：这个 key 在哪些场景不适用、为什么。
const limits = computed(() => clampByKey(detail.value?.scenario_limits))
const clampTitle = (key) => {
  const item = limits.value[key]
  if (!item) return ''
  return t('agentSettings.clampHint', {
    scenarios: item.scenarios.map((s) => t('agentSettings.slots.' + s)).join('、'), reason: item.reason })
}

// ---------------------------------------------------------------- 各行控件
// model：表单里统一是「auto: 排序」或「pin: 供应商/模型」的字符串；写回转回 {auto}/{pin}。
const modelOptions = computed(() => {
  const options = SORTS.map((order) => ({ value: 'auto:' + order, label: t('chat.autoOrder_' + order) }))
  for (const m of models.value.filter((m) => m.provider_enabled)) {
    const pin = m.provider_name + '/' + m.model
    options.push({ value: 'pin:' + pin, label: (m.label ? m.label + ' · ' : '') + pin })
  }
  return options
})
function modelChoice(row) {
  const v = row.value
  if (v && typeof v === 'object') {
    if (v.auto !== undefined) return 'auto:' + v.auto
    if (typeof v.pin === 'number') {
      const m = models.value.find((x) => x.id === v.pin)
      return m ? 'pin:' + m.provider_name + '/' + m.model : 'pin:' + v.pin
    }
    if (v.pin) return 'pin:' + v.pin
    if (v.sort !== undefined) return 'auto:' + v.sort
  }
  return String(v ?? '')
}
// 系统当前值（没勾的行）在人话里的样子：{sort} 是排序，数字 pin 是模型 ID。
function systemModelText(v) {
  if (v && typeof v === 'object') {
    if (v.sort !== undefined) return 'auto:' + v.sort
    if (typeof v.pin === 'number') {
      const m = models.value.find((x) => x.id === v.pin)
      return 'pin:' + (m ? m.provider_name + '/' + m.model : v.pin)
    }
  }
  return displayValue(v)
}
function setModel(row, choice) {
  row.value = choice.startsWith('pin:') ? { pin: choice.slice(4) } : { auto: choice.slice(5) || 'high' }
}

// 压缩阈值：YAML 里是 0.2–0.95 的小数，表单里按百分数编辑（失焦才换算）。
function pctText(row) {
  const n = Number(row.value)
  return Number.isFinite(n) ? String(Math.round(n * 100)) : ''
}
function setPct(row, text) {
  const n = Math.round(Number(text))
  if (Number.isFinite(n)) row.value = Math.min(95, Math.max(20, n)) / 100
}

// 工具白/黑名单：逗号分隔的文本；失焦时拆回数组，与 YAML 的列表一致。
function listText(row) {
  return Array.isArray(row.value) ? row.value.join(', ') : String(row.value ?? '')
}
function setListText(row, text) {
  row.value = String(text ?? '').split(/[,，\s]+/).filter(Boolean)
}

// ---------------------------------------------------------------- Skills / MCP 多选弹窗
const picker = ref('')          // '' | 'skills' | 'mcp'
const catalog = ref({ skills: [], mcp: [], max_skill_chars: 120000 })
const catalogDir = ref('')
const recentDirs = ref([])
const catalogQuery = ref('')
const manualName = ref('')

async function openPicker(key) {
  picker.value = key
  catalogQuery.value = ''
  manualName.value = ''
  try {
    const query = '?cwd=' + encodeURIComponent(catalogDir.value || props.cwd)
    catalog.value = await api.get('/agents/catalog' + query)
    recentDirs.value = await api.get('/fs/recent').catch(() => [])
    if (!catalogDir.value) catalogDir.value = catalog.value.cwd || props.cwd || ''
  } catch (e) { error.value = e.message }
}
function whichGroup() {
  return picker.value === 'skills' ? catalog.value.skills : catalog.value.mcp
}
function pickerOptions() {
  return catalogOptions(whichGroup())
}
// 分组平铺：每个来源一段，被过滤掏空的段不显示。
function filtered() {
  const q = catalogQuery.value
  return whichGroup().flatMap((group) => {
    const options = filterCatalog(catalogOptions([group]), q)
    return options.length ? [{ group, options }] : []
  })
}
function chosen() {
  return selectedItems(rowOf(picker.value)?.value || [], pickerOptions())
}
function toggle(name_, option) {
  const row = rowOf(picker.value)
  if (!row) return
  row.value = toggleSelected(row.value, name_, !option?.disabled)
  row.defined = true
}
function addManual() {
  const value = manualName.value.trim()
  if (!value) return
  const row = rowOf(picker.value)
  if (row && !(row.value || []).includes(value)) { row.value = [...(row.value || []), value]; row.defined = true }
  manualName.value = ''
}
function move(index, delta) {
  const row = rowOf(picker.value)
  if (row) row.value = moveItem(row.value, index, delta)
}
function removeSelected(n) {
  const row = rowOf(picker.value)
  if (row) row.value = toggleSelected(row.value, n)
}
function clearSelected() {
  const row = rowOf(picker.value)
  if (row) { row.value = []; row.defined = true }
}

// ---------------------------------------------------------------- 保存
async function save() {
  if (!detail.value || busy.value) return
  error.value = ''
  busy.value = true
  try {
    let text = yaml.value
    if (tab.value === 'form') {
      const rendered = await api.post('/agents/render', { rows: rows.value })
      text = rendered.yaml
    }
    await api.put('/agents/system/' + encodeURIComponent(name.value), { yaml: text })
    emit('saved')
  } catch (e) {
    error.value = e.message
    if (tab.value === 'form') tab.value = 'yaml'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="modal-mask fit agent-editor-mask" @click.self="emit('close')">
    <form class="modal agent-editor" @submit.prevent="save">
      <div class="modal-head">
        <h3 style="margin: 0; min-width: 0">{{ (agent?.icon || '🤖') + ' ' }}{{ t('agentSettings.detailTitle', { name: display }) }}
          <span class="mono muted small" style="overflow-wrap: anywhere">{{ path }}</span></h3>
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="emit('close')">{{ t('common.cancel') }}</button>
        <button type="submit" :disabled="busy">{{ t('agentSettings.confirmBtn') }}</button>
      </div>
      <div class="edit-tabs">
        <button type="button" class="ghost" :class="{ on: tab === 'form' }" @click="tab = 'form'">{{ t('agentSettings.formTab') }}</button>
        <button type="button" class="ghost" :class="{ on: tab === 'yaml' }" @click="tab = 'yaml'">{{ t('agentSettings.yamlTab') }}</button>
      </div>
      <p class="hint" style="margin: 0 0 8px">{{ t('agentSettings.systemValueHint') }}</p>

      <template v-if="tab === 'yaml'">
        <textarea v-model="yaml" class="mono yaml-box" rows="18" spellcheck="false"></textarea>
        <p class="hint">{{ t('agentSettings.yamlHint') }}</p>
      </template>

      <template v-else>
        <template v-for="group in EDIT_GROUPS" :key="group.title">
          <div class="edit-section">{{ t(group.title) }}</div>
          <div class="ovr-list">
            <!-- 图标与显示名并成首行：图标占 1/3 宽，名字占 2/3 -->
            <div v-if="group.title === 'agentSettings.group.head' && iconRow && nameRow" class="ovr-row id-row">
              <div class="id-cell" :class="{ on: iconRow.defined }">
                <label class="ovr-check">
                  <input v-model="iconRow.defined" type="checkbox" /> {{ t('agentSettings.defined') }}
                </label>
                <span class="ovr-label">{{ label('icon') }} <span class="mono muted small">icon</span></span>
                <div class="ovr-control">
                  <input v-model="iconRow.value" :disabled="!iconRow.defined" placeholder="🤖" class="mono" />
                </div>
              </div>
              <div class="id-cell" :class="{ on: nameRow.defined }">
                <label class="ovr-check">
                  <input v-model="nameRow.defined" type="checkbox" /> {{ t('agentSettings.defined') }}
                </label>
                <span class="ovr-label">{{ label('name') }} <span class="mono muted small">name</span></span>
                <div class="ovr-control">
                  <input v-model="nameRow.value" :disabled="!nameRow.defined"
                         :placeholder="name" :title="t('agentSettings.nameHint', { name })" />
                </div>
              </div>
            </div>
            <div v-for="row in rows.filter((r) => group.keys.includes(r.key))" :key="row.key"
                 class="ovr-row" :class="{ on: row.defined, wide: row.key === 'prompt' }">
              <label class="ovr-check">
                <input v-model="row.defined" type="checkbox" /> {{ t('agentSettings.defined') }}
              </label>
              <span class="ovr-label">{{ label(row.key) }} <span class="mono muted small">{{ row.key }}</span>
                <span v-if="limits[row.key]" class="clamp-mark" :title="clampTitle(row.key)">⚠</span></span>
              <div class="ovr-control">
                <!-- 运行电脑：本机（不绑定）或一台已登记的电脑 -->
                <div v-if="row.key === 'computer'" style="width: 100%">
                  <div class="pc-bind-row">
                    <select :disabled="!row.defined" :value="row.value || ''" @change="row.value = $event.target.value">
                      <option value="">{{ t('agentSettings.computerLocal') }}</option>
                      <option v-for="opt in computerOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
                      <option v-if="computerMissing(row)" :value="row.value">⚠ {{ row.value }}（{{ t('agentSettings.computerUnknown') }}）</option>
                    </select>
                    <span v-if="limits[row.key]" class="clamp-mark" :title="clampTitle(row.key)">⚠</span>
                  </div>
                  <p v-if="computerMissing(row)" class="pc-warn"><UiIcon name="alert" :size="13" /> {{ t('agentSettings.computerUnknown') }}</p>
                  <p v-if="limits[row.key]" class="pc-warn"><UiIcon name="alert" :size="13" /> {{ t('agentSettings.computerClamped') }}</p>
                  <p class="hint" style="margin-top: 4px">{{ t('agentSettings.computerHint') }}</p>
                </div>
                <!-- 提示词：加长的多行输入框；没勾时显示系统模板的前段 -->
                <textarea v-else-if="row.key === 'prompt'" v-model="row.value" rows="14" spellcheck="false"
                          class="prompt-box" :disabled="!row.defined" :placeholder="t('agentSettings.promptPlaceholder')"></textarea>
                <!-- 模型：auto 排序 + pin: 供应商/模型 -->
                <select v-else-if="row.key === 'model'" :disabled="!row.defined"
                        :value="row.defined ? modelChoice(row) : ''"
                        @change="setModel(row, $event.target.value)">
                  <option v-if="!row.defined" value="" disabled>{{ systemModelText(row.value) || t('agentSettings.followSystem') }}</option>
                  <option v-for="option in modelOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                  <option v-if="row.defined && !modelOptions.some((o) => o.value === modelChoice(row))" :value="modelChoice(row)">{{ modelChoice(row) }}</option>
                </select>
                <!-- 开关 -->
                <select v-else-if="BOOL_KEYS.includes(row.key)" :disabled="!row.defined"
                        :value="row.defined ? String(row.value) : ''"
                        @change="row.value = $event.target.value === 'true'">
                  <option v-if="!row.defined" value="" disabled>{{ t('agentSettings.systemNow', { value: row.value ? t('agentOn') : t('agentOff') }) }}</option>
                  <option value="true">{{ t('agentOn') }}</option>
                  <option value="false">{{ t('agentOff') }}</option>
                </select>
                <!-- Skills / MCP：chips ＋选择按钮 -->
                <div v-else-if="ITEM_KEYS.includes(row.key)" class="pick-field">
                  <div class="pick-chips">
                    <span v-if="!row.defined" class="muted small">{{ t('agentSettings.systemItem.' + row.key) }}</span>
                    <span v-else-if="!(row.value || []).length" class="muted small">{{ t('agentSettings.emptyChosen') }}</span>
                    <span v-for="(n, i) in row.defined ? (row.value || []) : []" :key="n" class="pick-chip">
                      {{ row.key === 'skills' ? (i + 1) + '. ' : '' }}{{ n }}
                    </span>
                  </div>
                  <button type="button" class="ghost" :disabled="!row.defined" @click="openPicker(row.key)">
                    {{ t('agentSettings.choose') }}</button>
                </div>
                <!-- 工具白/黑名单：逗号分隔 -->
                <input v-else-if="LIST_TEXT_KEYS.includes(row.key)" class="mono" :disabled="!row.defined"
                       :value="listText(row)" @change="setListText(row, $event.target.value)"
                       :placeholder="t('agentSettings.noFilter')" spellcheck="false" />
                <!-- 压缩阈值：百分数滑块条（与对话弹窗同款） -->
                <div v-else-if="row.key === 'compaction_threshold'" class="row" style="flex-wrap: nowrap">
                  <input type="range" min="20" max="95" step="1" style="flex: 1; min-width: 0"
                         :disabled="!row.defined" :value="pctText(row) || 20"
                         @input="setPct(row, $event.target.value)" />
                  <output class="limits-pct">{{ pctText(row) ? pctText(row) + '%' : t('agentSettings.followSystem') }}</output>
                </div>
                <!-- 数字：步数 / 时限 -->
                <input v-else-if="NUM_KEYS.includes(row.key)" v-model="row.value" type="number" min="0" step="1"
                       :disabled="!row.defined" :placeholder="t('agentSettings.followSystem')" />
                <!-- 其余文本：name / description / icon -->
                <input v-else v-model="row.value" :disabled="!row.defined"
                       :placeholder="row.key === 'name' ? name : (row.key === 'icon' ? '🤖' : t('agentSettings.required'))"
                       :title="row.key === 'name' ? t('agentSettings.nameHint', { name }) : ''"
                       :class="{ mono: row.key !== 'description' && row.key !== 'name' }" />
              </div>
            </div>
          </div>
          <p v-if="group.title === 'agentSettings.group.head'" class="hint" style="margin: 2px 0 8px">
            {{ t('agentSettings.promptHint') }} {{ t('agentSettings.modelHint') }}</p>
          <p v-if="group.title === 'agentSettings.group.skills'" class="hint" style="margin: 2px 0 8px">
            {{ t('agentSettings.emptyChosen') }}</p>
        </template>
      </template>

      <p v-if="error" class="error-text small">{{ error }}</p>
    </form>

    <!-- Skill / MCP 多选弹窗（沿用本页原来的目录与已选双栏） -->
    <div v-if="picker" class="modal-mask fit" @click.self="picker = ''">
      <div class="modal wide agent-picker-modal">
        <div class="modal-head"><h3>{{ t('agentSettings.pickTitle.' + picker) }}</h3>
          <button class="ghost" @click="picker = ''">{{ t('common.cancel') }}</button></div>
        <div class="modal-body">
          <div class="row" style="margin-bottom: 8px">
            <select v-model="catalogDir" style="width: 260px" @change="openPicker(picker)">
              <option v-for="dir in [...new Set([props.cwd, ...recentDirs].filter(Boolean))]" :key="dir" :value="dir">
                {{ t('agentSettings.projectSource', { dir }) }}</option>
            </select>
            <input v-model="catalogQuery" :placeholder="t('agentSettings.searchPlaceholder')" style="width: 220px" />
          </div>
          <div class="pick-wrap">
            <div class="pick-left">
              <div v-for="block in filtered()" :key="block.group.source + block.group.dir">
                <div class="grp">{{ block.group.source === 'system' ? t('agentSettings.systemSource') :
                  t('agentSettings.projectSource', { dir: block.group.dir }) }}</div>
                <label v-for="option in block.options" :key="option.name" class="pick-item"
                       :class="{ disabled: option.disabled }">
                  <input type="checkbox" :disabled="option.disabled"
                         :checked="chosen().some((c) => c.name === option.name)"
                         @change="toggle(option.name, option)" />
                  <span class="nm mono">{{ option.name }}</span>
                  <span class="ds">{{ option.description || '—' }} · {{ picker === 'skills'
                    ? option.chars + ' ' + t('agentSettings.chars') : option.tools + ' ' + t('agentSettings.tools') }}
                    <template v-if="option.off"> · {{ t('agentSettings.offSource') }}</template>
                    <template v-if="option.disabled"> · {{ t('agentSettings.cannotPick') }}</template></span>
                </label>
              </div>
              <div class="grp">{{ t('agentSettings.unseenTitle') }}</div>
              <div class="row"><input v-model="manualName" :placeholder="t('agentSettings.unseenPlaceholder')" />
                <button class="ghost" :disabled="!manualName.trim()" @click="addManual">{{ t('common.add') }}</button></div>
            </div>
            <div class="pick-right">
              <b class="small">{{ t('agentSettings.chosen') }}</b>
              <div v-for="(item, i) in chosen()" :key="item.name" class="row-item">
                <template v-if="picker === 'skills'">
                  <button class="link" :disabled="i === 0" @click="move(i, -1)">↑</button>
                  <button class="link" :disabled="i === chosen().length - 1" @click="move(i, 1)">↓</button>
                  <span class="mono">{{ i + 1 }}. {{ item.name }}</span>
                </template>
                <span v-else class="mono">{{ item.name }}</span>
                <span v-if="item.unseen" class="muted small">（{{ t('agentSettings.unseen') }}）</span>
                <span class="spacer"></span>
                <button class="link" @click="removeSelected(item.name)">{{ t('agentSettings.remove') }}</button>
              </div>
              <p v-if="!chosen().length" class="muted small">{{ t('agentSettings.emptyChosen') }}</p>
              <p v-if="picker === 'skills'" class="hint">{{ t('agentSettings.totalChars', {
                n: selectedChars(chosen()).toLocaleString(), max: (catalog.max_skill_chars || 120000).toLocaleString() }) }}</p>
              <button class="link" @click="clearSelected">{{ t('agentSettings.clear') }}</button>
            </div>
          </div>
        </div>
        <div class="modal-foot"><button class="ghost" @click="picker = ''">{{ t('common.cancel') }}</button>
          <button @click="picker = ''">{{ t('common.confirm') }}</button></div>
      </div>
    </div>
  </div>
</template>
