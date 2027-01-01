<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, shallowRef, triggerRef, watch } from 'vue'
import { api, listen, uploadFile, uploadImage } from '../api'
import { t } from '../i18n'
import { FINAL, fmtContext, fmtDuration, fmtTime, midEllipsis, promptSectionsText, turnText } from '../util'
import { buildRows, findCall } from '../turnRows'
import { touchesFiles } from '../changes'
import { followTrace, singleFlight } from '../traceStream'
import { MAX_IMAGES, classifyPath, packDraft, shrinkImage, taskImages, unpackDraft } from '../images'
import { parseFileRefs, refLabel, removeFileRef } from '../fileRefs'
import {
  fmtBytes, sfSendBlock, sfPaths, routeUpload,
} from '../sharedRefs'
import { applySharedFilesToTasks } from '../sharedEvents'
import SharedFilePreview from '../components/SharedFilePreview.vue'
import { MAX_SECONDS, MIN_SECONDS, Recorder, SpaceHold, fmtClock as fmtVoiceClock, insecureOriginGuide, insertAt, micUnavailable } from '../voice'
import ChatTurn from '../components/ChatTurn.vue'
import CopyMenu from '../components/CopyMenu.vue'
import DiffModal from '../components/DiffModal.vue'
import MarkdownView from '../components/MarkdownView.vue'
import DirPicker from '../components/DirPicker.vue'
import ImageThumb from '../components/ImageThumb.vue'
import PromptSections from '../components/PromptSections.vue'
import StatusBadge from '../components/StatusBadge.vue'
import ChangesDrawer from '../components/ChangesDrawer.vue'
import TeamTraceModal from '../components/TeamTraceModal.vue'
import UiIcon from '../components/UiIcon.vue'
import UiDatePicker from '../components/UiDatePicker.vue'
import UiSelect from '../components/UiSelect.vue'
import AgentTreeSelect from '../components/AgentTreeSelect.vue'
import { copyText } from '../clipboard'
import { askConfirm } from '../confirm'
import { applySkill, completionList, keyAction, moveActive, skillQuery } from '../skillComplete'
import { MAIN_AGENT_NAME, agentQuery, agentModelText, agentSwitchNeedsConfirm, applyAgent as applyAgentMention, applyMention,
  chipName, chipText, chipTitle, completionList as agentCompletionList, mentionList } from '../agentComplete'
import { agentModelDisplay, flatAgents } from '../agentTree'
import AgentConfigCard from '../components/AgentConfigCard.vue'
import { placePopup } from '../popupPos'
import { isRemoteAgent, isRemoteSession, remoteBadge } from '../remoteAgents'
import { modelPathText, modelsLabel } from '../modelPath'
import { emptyTeamStreamState, hasUsableAgent, isTeamChoice, isTeamSession, memberTimeline, mentionLookup, mergeSessions, mergeTeamMessages,
  teamCreateBody, teamMemberEntries, teamOptions, teamQueueView, teamRows, teamRunByMessage, teamRunningMembers,
  teamRunTailText, teamRunThinkingText, teamStreamApply, teamSummaryView, teamTracePaths, teamTraceView,
  TEAM_VALUE } from '../team'

// 模型显示口径（2026-12-27）：开始模型 → 轮换 N 次 → 最终模型
const modelPathLabel = (p) => modelPathText(p, (n) => t('common.switches', { n }))
const modelsText = (ms) => modelsLabel(ms, null, (n) => t('common.switches', { n })) || '—'

// -- the diff modal of an edit tool call ----------------------------------------
// Held by the tool call's id and looked up in the current turns (DiffModal.vue).
const diffId = ref('')      // the edit/write tool call whose diff is shown in the modal
function openDiff(call) {
  diffId.value = call.id
}
function closeDiff() {
  diffId.value = ''
}
const diffCall = computed(() => {
  if (!diffId.value) return null
  for (const turn of turns.value) {
    const c = findCall(turn.rows, diffId.value)
    if (c) return c
  }
  // 群的处理过程弹窗也画工具调用；它不在 turns 里，按 id 从弹窗那一轮找
  return findCall(traceTurn.value?.rows || [], diffId.value)
})

const props = defineProps({ id: String })

// -- session list ------------------------------------------------------------
const list = ref({ total: 0, items: [], running: 0, queued: 0 })
const error = ref('')

// -- client-started tasks and finished-but-unread sessions ----------------------
// Only tasks sent by this browser are eligible to create a completion highlight.
// Both lists are local to this browser, survive reloads, expire after three days,
// and are bounded so old activity cannot accumulate indefinitely.
const CLIENT_TASKS_KEY = 'chat.clientTasks'
const UNREAD_DONE_KEY = 'chat.unreadDone'
const CLIENT_RECORD_LIMIT = 50
const CLIENT_RECORD_TTL = 3 * 24 * 60 * 60 * 1000

function readClientRecords(key) {
  const now = Date.now()
  try {
    const value = JSON.parse(localStorage.getItem(key) || '[]')
    if (!Array.isArray(value)) return []
    return value.filter((x) => x && typeof x === 'object' && x.createdAt > now - CLIENT_RECORD_TTL)
      .slice(-CLIENT_RECORD_LIMIT)
  } catch { return [] }
}
function writeClientRecords(key, records) {
  try { localStorage.setItem(key, JSON.stringify(records.slice(-CLIENT_RECORD_LIMIT))) } catch {}
}

const unreadDoneAt = new Map()
const unreadDone = ref(new Set())
function loadUnreadDone() {
  const records = readClientRecords(UNREAD_DONE_KEY)
  unreadDone.value = new Set(records.map((x) => x.sessionId).filter(Boolean))
  unreadDoneAt.clear()
  for (const x of records) unreadDoneAt.set(x.sessionId, x.createdAt)
  writeClientRecords(UNREAD_DONE_KEY, records)
}
function saveUnreadDone() {
  writeClientRecords(UNREAD_DONE_KEY, [...unreadDone.value].map((sessionId) => ({
    sessionId, createdAt: unreadDoneAt.get(sessionId) || Date.now(),
  })))
}
function addUnreadDone(sessionId) {
  if (!sessionId || sessionId === props.id) return
  unreadDone.value.add(sessionId)
  unreadDoneAt.set(sessionId, Date.now())
  while (unreadDone.value.size > CLIENT_RECORD_LIMIT) {
    const oldest = [...unreadDone.value].sort((a, b) => (unreadDoneAt.get(a) || 0) - (unreadDoneAt.get(b) || 0))[0]
    unreadDone.value.delete(oldest)
    unreadDoneAt.delete(oldest)
  }
  saveUnreadDone()
}

function onGlobalStatus(ev) {
  if (ev.type !== 'status' || !FINAL.includes(ev.data?.status)) return
  const task = finishClientTask(ev.task_id)
  if (task) addUnreadDone(task.sessionId || ev.session_id)
}

function rememberClientTask(taskId, sessionId) {
  if (!taskId || !sessionId) return
  const records = readClientRecords(CLIENT_TASKS_KEY).filter((x) => x.taskId !== taskId)
  records.push({ taskId, sessionId, createdAt: Date.now() })
  writeClientRecords(CLIENT_TASKS_KEY, records)
}
function finishClientTask(taskId) {
  if (!taskId) return null
  const records = readClientRecords(CLIENT_TASKS_KEY)
  const hit = records.find((x) => x.taskId === taskId) || null
  writeClientRecords(CLIENT_TASKS_KEY, records.filter((x) => x.taskId !== taskId))
  return hit
}
async function reconcileClientTask(taskId, sessionId) {
  try {
    const task = await api.get('/tasks/' + taskId)
    if (!FINAL.includes(task.status)) return
    const tracked = finishClientTask(taskId)
    if (tracked) addUnreadDone(tracked.sessionId || sessionId)
  } catch {}
}

loadUnreadDone()

async function loadList() {
  try {
    // 群容器是 source='team' 的会话，跟普通对话一起出现在左边（成员会话由服务端隐藏）。
    const [chat, team] = await Promise.all([
      api.get('/sessions?' + new URLSearchParams({ source: 'chat', limit: 100 })),
      api.get('/sessions?' + new URLSearchParams({ source: 'team', limit: 100 })),
    ])
    list.value = { ...chat, total: chat.total + team.total, items: mergeSessions(chat.items, team.items) }
  } catch (e) {
    error.value = e.message
  }
}
let listTimer
const loadListSoon = () => {
  clearTimeout(listTimer)
  listTimer = setTimeout(loadList, 200)
}

// sessions grouped by their working directory, the busiest folder first
const folded = ref((() => {
  try { return new Set(JSON.parse(localStorage.getItem('chat.folded') || '[]')) } catch { return new Set() }
})())

// the whole sessions drawer folds against the left edge, dsh-style: a thin
// vertical strip with an arrow stays clickable to bring it back
const drawerFolded = ref((() => {
  try { return localStorage.getItem('chat.drawerFolded') === '1' } catch { return false }
})())

function toggleDrawer() {
  drawerFolded.value = !drawerFolded.value
  try { localStorage.setItem('chat.drawerFolded', drawerFolded.value ? '1' : '0') } catch {}
}

function toggleFold(cwd) {
  if (folded.value.has(cwd)) folded.value.delete(cwd)
  else folded.value.add(cwd)
  try { localStorage.setItem('chat.folded', JSON.stringify([...folded.value])) } catch {}
}

const groups = computed(() => {
  const byCwd = new Map()
  for (const s of list.value.items) {
    if (!byCwd.has(s.cwd)) byCwd.set(s.cwd, [])
    byCwd.get(s.cwd).push(s)
  }
  return [...byCwd.entries()]
    .map(([cwd, items]) => ({
      cwd,
      name: cwd.split(/[\\/]/).filter(Boolean).pop() || cwd,
      items, // the API returns them newest first
    }))
    .sort((a, b) => Math.max(...b.items.map((x) => x.updated_at)) - Math.max(...a.items.map((x) => x.updated_at)))
})

// Each folder shows only its newest 5 conversations; the rest wait behind
// 「展开」so a busy folder does not bury the other folders (ADR 0136).
const GROUP_LIMIT = 5
const expandedGroups = ref(new Set())
function toggleExpand(cwd) {
  if (expandedGroups.value.has(cwd)) expandedGroups.value.delete(cwd)
  else expandedGroups.value.add(cwd)
}
function expandGroup(cwd) {
  expandedGroups.value.add(cwd)
}
function visibleItems(g) {
  if (expandedGroups.value.has(g.cwd)) return g.items
  const shown = g.items.slice(0, GROUP_LIMIT)
  // the open session never hides behind the limit
  const idx = g.items.findIndex((s) => s.id === props.id)
  if (idx >= GROUP_LIMIT) shown.push(g.items[idx])
  return shown
}

// -- the new-session dialog --------------------------------------------------
// Both "＋ 新建对话" and a folder's "＋" open it: the settings a conversation
// starts with are chosen while it does not exist yet, so no message goes to a
// session built on defaults nobody was shown. The dialog opens with what the
// service would have used on its own (GET /sessions/defaults) and sends back
// only the switches the person actually changed — clicking through it must not
// overwrite the skill switches the folder keeps for its conversations.
const creating = ref(false)
const browsing = ref(false) // the directory picker, standing in for the dialog
const formError = ref('')
// Two to a row, in pairs: modify-and-execute · background shell, memory ·
// images (ADR 0054), schedules · agents, then the instruction files right
// above MCP and Skills; in each of those three pairs the system's comes
// first, the project's second. `wide` would give a switch a row of its own
// (none has one now); `off` marks a switch whose missing default means off
// (the image switch, ADR 0053) rather than on.
const generationAvailable = ref({ image: false, video: false })
const NEW_SWITCHES = [
  { key: 'modify_exec', label: 'chat.modifyExecSwitch', hint: 'chat.modifyExecSwitchHint' },
  { key: 'bash_bg', label: 'chat.bashBgSwitch', hint: 'chat.bashBgSwitchHint' },
  { key: 'memory', label: 'chat.memorySwitch', hint: 'chat.memorySwitchHint' },
  { key: 'vision', label: 'chat.visionSwitch', hint: 'chat.visionSwitchHint', off: true },
  { key: 'image_gen', label: 'chat.imageGenSwitch', hint: 'chat.imageGenSwitchHint', off: true },
  { key: 'video_gen', label: 'chat.videoGenSwitch', hint: 'chat.videoGenSwitchHint', off: true },
  { key: 'schedules', label: 'chat.schedulesSwitch', hint: 'chat.schedulesSwitchHint' },
  { key: 'tasks', label: 'chat.tasksSwitch', hint: 'chat.tasksSwitchHint' },
  { key: 'system_instructions', label: 'chat.systemInstructionsSwitch', hint: 'chat.systemInstructionsSwitchHint' },
  { key: 'project_instructions', label: 'chat.projectInstructionsSwitch', hint: 'chat.projectInstructionsSwitchHint' },
  { key: 'system_mcp', label: 'chat.systemMcpSwitch', hint: 'chat.systemMcpSwitchHint' },
  { key: 'project_mcp', label: 'chat.projectMcpSwitch', hint: 'chat.projectMcpSwitchHint' },
  { key: 'system', label: 'chat.systemSwitch', hint: 'chat.systemSwitchHint' },
  { key: 'skills', label: 'chat.skillsSwitch', hint: 'chat.skillsSwitchHint' },
]
// The conversation settings dialog shows the same pairs, two to a row, except
// the MCP and Skills switches: each of those keeps a row of its own for its
// list button. Its modify-and-execute switch says what changing it costs.
const LISTED_SWITCHES = ['project_mcp', 'system_mcp', 'skills', 'system']
const visibleNewSwitches = computed(() => NEW_SWITCHES.filter((s) => !s.key.endsWith('_gen') || generationAvailable.value[s.key === 'image_gen' ? 'image' : 'video']))
const TUNE_SWITCHES = computed(() =>
  visibleNewSwitches.value
    .filter((s) => !LISTED_SWITCHES.includes(s.key))
    .map((s) => (s.key === 'modify_exec' ? { ...s, hint: 'chat.tuningHint' } : s))
)
// Quick combinations above the switches: the defaults endpoint's own answer,
// nothing at all, the editing core, that plus agents and schedules, or every
// switch. Only "every switch" turns images on (ADR 0053); memory comes with
// "regular" and "every switch" (ADR 0054).
const SWITCH_PRESETS = [
  { key: 'default', keys: null },
  { key: 'chat', keys: [] },
  { key: 'basic', keys: ['modify_exec', 'bash_bg'] },
  { key: 'standard', keys: ['modify_exec', 'bash_bg', 'project_instructions', 'system_instructions', 'memory'] },
  { key: 'regular', keys: ['modify_exec', 'bash_bg', 'project_instructions', 'system_instructions', 'tasks', 'schedules', 'memory'] },
  { key: 'max', keys: 'all' },
]
// A switch's starting value in the defaults: on unless said off — except a
// default-off switch, which is on only when said so.
const defaultOn = (d, s) => (s.off ? d[s.key] === true : d[s.key] !== false)
function applyPreset(p) {
  if (!form.defaults) return
  if (p.keys === null) form.switches = Object.fromEntries(visibleNewSwitches.value.map((s) => [s.key, defaultOn(form.defaults, s)]))
  else {
    const on = p.keys === 'all' ? visibleNewSwitches.value.map((s) => s.key) : p.keys
    form.switches = Object.fromEntries(visibleNewSwitches.value.map((s) => [s.key, on.includes(s.key)]))
  }
}
// The model choice is one value in the picker: 'auto:<order>' = an automatic
// sort mode, 'm:<id>' = pinned to that model. A new session opens with the
// system's current order (model_sort_chat). Both the new-session dialog and
// the chat header use it, so they cannot drift apart.
const form = reactive({ cwd: '', title: '', choice: '', lastModel: null, defaults: null, switches: {}, limits: limitsDraft(), agent: '' })

// The step limit, the per-turn time limit and the compaction threshold of a
// conversation, as the new-chat dialog edits them (ADR 0059, ADR 0047): each
// is either a number of its own or follows the chat settings' default, and one
// "follow default" checkbox covers all three. `steps`, `timeout` and `pct` are
// what the controls show — the default while following — and the *Follow flags
// say whether the value is the conversation's own.
function limitsDraft() {
  return reactive({ steps: '', stepsFollow: true, timeout: '', timeoutFollow: true, pct: 85, pctFollow: true })
}
// Fill a draft from stored values: null (or missing) follows the default.
function resetLimits(d, maxSteps = null, threshold = null, timeout = null) {
  d.stepsFollow = maxSteps === null || maxSteps === undefined
  d.steps = d.stepsFollow ? (systemSteps.value ?? '') : maxSteps
  d.timeoutFollow = timeout === null || timeout === undefined
  d.timeout = d.timeoutFollow ? (systemTimeout.value ?? '') : timeout
  d.pctFollow = threshold === null || threshold === undefined
  d.pct = Math.round((d.pctFollow ? systemThreshold.value : threshold) * 100)
}
// The checkbox: ticking puts all three back on the defaults; unticking keeps
// the values shown and makes them the conversation's own.
function followLimits(d, on) {
  if (on) resetLimits(d)
  else { d.stepsFollow = false; d.timeoutFollow = false; d.pctFollow = false }
}
// What the draft stores: null follows the default; an emptied step field does too.
// The per-turn time limit follows the same rule, and both dialogs edit it now:
// the new-chat dialog sets it at creation, the settings dialog can change it
// later — either way an omitted (follow) value sends null, which the service
// reads as "back to the chat setting".
function limitsBody(d) {
  const n = d.steps === '' || d.steps === null ? null : Math.max(0, Math.floor(Number(d.steps) || 0))
  const sec = d.timeout === '' || d.timeout === null ? null : Math.max(0, Math.floor(Number(d.timeout) || 0))
  return { max_steps: d.stepsFollow ? null : n, compaction_threshold: d.pctFollow ? null : d.pct / 100, timeout_s: d.timeoutFollow ? null : sec }
}
// The checkbox's words: the defaults it puts back. The new-chat dialog edits
// the time limit too, so its label names all three defaults.
function followLimitsLabel(withTimeout = false) {
  const steps = systemSteps.value === 0 ? t('chat.followNoLimit') : t('chat.followSteps', { n: systemSteps.value ?? '?' })
  if (!withTimeout) return t('chat.followDefaultBoth', { steps, pct: Math.round(systemThreshold.value * 100) })
  const timeout = systemTimeout.value === 0 ? t('chat.followNoTimeout') : t('chat.followTimeout', { n: systemTimeout.value ?? '?' })
  return t('chat.followDefaultTriple', { steps, timeout, pct: Math.round(systemThreshold.value * 100) })
}
let openSeq = 0 // which opening of the dialog a settings reply belongs to
const createBlock = ref('') // why the conversation could not be created, shown as a dialog
let defaultsSeq = 0 // a reply for a folder that has been typed over since is stale
let cwdTimer

async function loadDefaults() {
  const seq = ++defaultsSeq
  let d = null
  try {
    d = await api.get('/sessions/defaults?cwd=' + encodeURIComponent(form.cwd.trim()))
  } catch {
    // An older service has no defaults endpoint. Fall back to the chat
    // settings' system defaults (the same keys the dialog there saves), so
    // the switches still open with something real; the folder's inherited
    // part is then simply unknown.
    try {
      const s = await api.get('/settings')
      d = {
        cwd: '',
        project_mcp: s.default_session_mcp !== false,
        // an older service reports no split system-MCP default: it follows the shared one
        system_mcp: s.default_session_system_mcp !== undefined
          ? s.default_session_system_mcp !== false
          : s.default_session_mcp !== false,
        skills: s.default_session_skills !== false,
        system: s.default_session_system !== false,
        schedules: s.default_session_schedules !== undefined ? s.default_session_schedules !== false : true,
        tasks: s.default_session_tasks !== undefined ? s.default_session_tasks !== false : true,
        bash_bg: s.default_session_bash_bg !== undefined ? s.default_session_bash_bg !== false : true,
        vision: s.default_session_vision === true,
        memory: s.default_session_memory !== false, // on unless switched off (ADR 0054)
      }
    } catch {}
  }
  if (!d || seq !== defaultsSeq) return
  form.defaults = d
  // "Last used model" shows only when a model was actually recorded; the
  // backend returns null otherwise, which hides the option again.
  form.lastModel = d.last_model || null
  form.switches = Object.fromEntries(NEW_SWITCHES.map((s) => [s.key, defaultOn(d, s)]))
  formError.value = ''
}

// The picker opens on the system's configured choice (default_chat_choice),
// read fresh on every opening: it may have been changed in another tab or the
// TUI since this page loaded. Until the reply is in the picker is empty and
// disabled, so nothing stale can be created from. 'last' and 'random' are
// offered whether or not they can be honoured; creating says so when not.
async function openCreate(cwd = '') {
  const seq = ++openSeq
  form.cwd = cwd
  form.title = ''
  form.choice = ''
  form.agent = MAIN_AGENT_NAME
  agentPreview.value = null
  form.defaults = null
  form.switches = {}
  loadAgents(cwd)
  // A new conversation follows the chat defaults for its step limit and
  // compaction threshold until a value is set here (ADR 0059). Unlike the
  // switches, they do not depend on the folder: picking one keeps them.
  resetLimits(form.limits)
  formError.value = ''
  creating.value = true
  loadDefaults()
  loadOcr()
  await loadChoices()
  if (seq !== openSeq || form.choice) return // reopened meanwhile, or already picked by hand
  form.choice = defaultChoice.value === 'random' || defaultChoice.value === 'last'
    ? defaultChoice.value
    : 'auto:' + (defaultChatOrder.value || sortMode.value || 'high')
}

// The folder was typed or picked: the switches it hands down come with it,
// and so do the agents that folder can offer.
watch(() => form.cwd, () => {
  clearTimeout(cwdTimer)
  cwdTimer = setTimeout(loadDefaults, 250)
  form.agent = MAIN_AGENT_NAME
  agentPreview.value = null
  loadAgents(form.cwd.trim())
})

async function createSession() {
  const isTeam = isTeamChoice(form.agent) && showTeam.value
  const useAgent = !isTeam && form.agent && form.agent !== MAIN_AGENT_NAME
  if (!useAgent && !form.choice) return // the system's choice has not arrived yet
  formError.value = ''
  const body = { cwd: form.cwd.trim() }
  if (form.title.trim()) body.title = form.title.trim() // empty: the first message titles it
  if (useAgent) {
    // A conversation with an agent: the agent replaces the switch and limit
    // block and applies its own model (spec 0116 §6), so none of them is sent.
    body.agent = form.agent
  } else {
    Object.assign(body, choiceBody(form.choice))
    if (form.defaults) {
      for (const s of visibleNewSwitches.value) {
        if (!!form.switches[s.key] !== !!form.defaults[s.key]) body[s.key] = !!form.switches[s.key]
      }
      // The step limit, time limit and compaction threshold: a value of the
      // conversation's own is sent, following the default is not (ADR 0059,
      // ADR 0047). 0 steps lifts the cap, 0 seconds lifts the time limit.
      const limits = limitsBody(form.limits)
      if (limits.max_steps !== null) body.max_steps = limits.max_steps
      if (limits.timeout_s !== null) body.timeout_s = limits.timeout_s
      if (limits.compaction_threshold !== null) body.compaction_threshold = limits.compaction_threshold
    }
  }
  try {
    // 建群：不带 agent，模型/开关/限额照常随 body 发给服务端。
    const created = await api.post('/sessions', teamCreateBody(body, isTeam))
    creating.value = false
    // A title typed in the dialog becomes the first message's draft: it says
    // what the conversation is about, so it starts in the editor, ready to send.
    // Stored under the new id before the switch, or `open` would restore empty.
    if (form.title.trim()) saveDraft(created.id, form.title.trim())
    await loadList()
    location.hash = '#/chat/' + created.id
  } catch (e) {
    // "Last used model" with nothing recorded (or its model deleted): a dialog
    // says so, the form stays open to pick something else.
    if (form.choice === 'last' && /no last-used model/.test(e.message)) createBlock.value = t('chat.noLastModel')
    else formError.value = e.message
  }
}

// -- current session ----------------------------------------------------------
const session = ref(null)
// Stored trace events, appended to and announced with triggerRef: they are never
// changed in place, so deep reactivity would only cost (ADR 0048).
const events = shallowRef([])
// True from the moment a session is opened until its stored trace has been
// replayed by the stream (the server marks that with a `caught_up` event).
// While it lasts the conversation is hidden and a loading note is shown, so
// the history does not pop onto the screen a few messages at a time.
const loadingHistory = ref(false)
const live = reactive({}) // task id -> text being streamed right now
const draft = ref('')
const now = ref(Date.now())
const scroller = ref(null)
let trace = null // the session's trace subscription (traceStream.js)
// The stream has been down for a few seconds; the header says so (ADR 0048).
const streamDown = ref(false)

// -- agent 团队实时流（票 02/05）------------------------------------------------
// 群容器不跑轮次。时间线、成员运行状态和成员回复的流式尾巴都来自
// GET /sessions/{id}/team-stream 的 SSE：followTrace 负责分页、按行 id 去重、
// 断线退避重连（ADR 0019/0048），这里只把事件折进状态再画出来。
const isTeam = computed(() => isTeamSession(session.value))
// 成员子会话（ADR 0123）：属于某个群的成员会话。详情显示该群的上下文 + 自己的轮次，
// 标题上方给返回群的链接；群容器自身不是成员详情。
const isMember = computed(() => !!(session.value && session.value.team))
const teamMembers = ref([]) // team-members 缓存：名字与图标；SSE 的 team_state 只给 agent
const teamError = ref('')
const teamLoading = ref(false) // 首次 caught_up 之前不画半截历史
const teamLive = ref(emptyTeamStreamState())
const teamRowsView = computed(() => teamRows(teamLive.value.rows, teamMembers.value, { general: t('chat.teamGeneral') }))
// 处理中的群消息（票 05/06 改版）：key 是用户消息行 id，画进那条消息的条目里，
// 不再另起时间线顶部的运行卡。
const teamRunMap = computed(() => teamRunByMessage(teamLive.value, teamMembers.value, { general: t('chat.teamGeneral') }))
// 同一份运行数据画成时间线底部的一条「进行中」条目（按消息 id 排序）：成员署名＋状态气泡。
const teamRunList = computed(() => [...teamRunMap.value.entries()]
  .map(([id, run]) => ({ id, ...run })).sort((a, b) => a.id - b.id))
// 未被待处理消息条目覆盖的在跑成员轮（成员间 @ 接力等）：同样画成进行中行。
const teamExtraRuns = computed(() => teamRunningMembers(teamLive.value, teamMembers.value,
  { general: t('chat.teamGeneral') }))
// 消息列表底部的全部进行中行：消息条目 + 额外在跑成员。
const teamRunRows = computed(() => [
  ...teamRunList.value.map((run) => ({ key: 'msg-' + run.id, runner: run.runner })),
  ...teamExtraRuns.value.map((run, i) => ({ key: 'member-' + run.session_id + '-' + i, runner: run })),
])
// 新的进行中行出现时跟到列表底部，否则它会在视口下方、看不到加载动画。
watch(() => teamRunRows.value.length, (n, prev) => {
  if (n > (prev || 0)) nextTick(() => stickToBottom(true))
})
// 排队列表（票 06）：待处理消息由服务端判定，前端只画 @ 标记与操作按钮。
const teamQueue = computed(() => teamQueueView(teamLive.value, teamMembers.value, { general: t('chat.teamGeneral') }))
// 群里 @ 点名的渲染表（2026-12-27）：消息文本里存的是 @id（agent 文件名），
// 气泡里显示成「@显示名(id)」（没有显示名就 @id）的可点击链接，点进该成员的对话；非群聊/成员表没到时为空表。
const mentionMap = computed(() => mentionLookup(teamMembers.value, { general: t('chat.teamGeneral') }))
const teamSummary = computed(() => teamSummaryView(teamLive.value.summary))
const teamBusy = computed(() => (teamLive.value.members || []).some((m) => m?.task && ['running', 'queued'].includes(m.task.status)))
const teamCompacting = computed(() => (teamLive.value.members || []).some((m) => m?.task?.mode === 'compact' && m.task.status === 'running'))
const TEAM_BATCH = 500
let teamStream = null // followTrace 订阅，和单聊的 trace 分开
// 成员详情里的群上下文（ADR 0123）：订阅所属群的 team-stream 只收 team_message 行，
// 与成员自己的 turns 合并画成一条时间线。
const memberCtxRows = ref([])
const memberCtxLoading = ref(false)
let memberCtxStream = null

// delta 跟单聊的 live 一样攒 100ms 再写状态：token 来得比渲染快。
const pendingTeamLive = new Map() // session_id -> { content, reasoning, reset }
let teamLiveTimer = null
function flushTeamLive() {
  teamLiveTimer = null
  if (!pendingTeamLive.size) return
  let next = teamLive.value
  for (const [sid, add] of pendingTeamLive) {
    if (add.reset) next = teamStreamApply(next, { type: 'delta', session_id: sid, data: { kind: 'reset' } })
    if (add.content) next = teamStreamApply(next, { type: 'delta', session_id: sid, data: { kind: 'content', text: add.content } })
    if (add.reasoning) next = teamStreamApply(next, { type: 'delta', session_id: sid, data: { kind: 'reasoning', text: add.reasoning } })
  }
  pendingTeamLive.clear()
  teamLive.value = next
  stickToBottom()
}
function onTeamEvent(ev) {
  if (ev.type === 'delta') {
    const sid = ev.session_id || ''
    if (!sid) return
    const data = ev.data || {}
    // reset 丢掉此前未刷出的尾巴：重连后服务端补发的是完整快照，不叠加两份。
    let add = pendingTeamLive.get(sid)
    if (data.kind === 'reset') add = { content: '', reasoning: '', reset: true }
    else {
      add ||= { content: '', reasoning: '', reset: false }
      if (data.kind === 'content' || data.kind === 'reasoning') add[data.kind] += data.text || ''
      else if (typeof data.content === 'string') add.content += data.content
    }
    pendingTeamLive.set(sid, add)
    teamLiveTimer ||= setTimeout(flushTeamLive, LIVE_FLUSH_MS)
    return
  }
  const before = teamLive.value.rows.length
  const next = teamStreamApply(teamLive.value, ev)
  teamLive.value = next
  if (ev.type === 'team_message' && next.rows.length > before) nextTick(() => stickToBottom(true))
}

// 名字与图标不在 SSE 的 team_state 里，开群时拉一次成员表就够。
async function loadTeamMembers() {
  const sid = props.id
  if (!sid || !isTeam.value) return
  try {
    const res = await api.get(`/sessions/${sid}/team-members`)
    if (sid === props.id && isTeam.value) teamMembers.value = res.items || []
  } catch (e) {
    if (sid === props.id) teamError.value = e.message
  }
}
function startTeamStream(sid) {
  if (!sid) return
  teamLoading.value = true
  teamStream = followTrace({
    path: `/sessions/${sid}/team-stream`,
    limit: TEAM_BATCH,
    onEvent: (ev) => { if (sid === props.id) onTeamEvent(ev) },
    onCaughtUp: ({ initial }) => {
      if (sid !== props.id) return
      teamLoading.value = false
      teamError.value = ''
      if (initial) nextTick(() => stickToBottom(true))
    },
    onDown: (down) => { if (sid === props.id) streamDown.value = down },
  })
}
function stopTeamStream() {
  teamStream?.stop()
  teamStream = null
  clearTimeout(teamLiveTimer)
  teamLiveTimer = null
  pendingTeamLive.clear()
  streamDown.value = false
  teamLoading.value = false
}
function loadMemberTeamMembers(teamId) {
  api.get(`/sessions/${teamId}/team-members`).then((res) => {
    if (session.value?.team?.id === teamId) teamMembers.value = res.items || []
  }).catch(() => {})
}
function startMemberContext(teamId) {
  if (!teamId) return
  memberCtxLoading.value = true
  loadMemberTeamMembers(teamId)
  memberCtxStream = followTrace({
    path: `/sessions/${teamId}/team-stream`,
    limit: TEAM_BATCH,
    onEvent: (ev) => {
      if (session.value?.team?.id !== teamId) return
      if (ev.type === 'team_message' && ev.data?.id != null) {
        const data = ev.data
        // 撤回删除标记按 id 移除上下文行；其余行按 id 合并（ADR 0129）
        memberCtxRows.value = data.deleted || data.withdrawn
          ? memberCtxRows.value.filter((x) => x && x.id !== data.id)
          : mergeTeamMessages(memberCtxRows.value, [data])
      }
    },
    onCaughtUp: ({ initial }) => {
      if (session.value?.team?.id !== teamId) return
      memberCtxLoading.value = false
      if (initial) nextTick(() => stickToBottom(true))
    },
    onDown: (down) => { if (session.value?.team?.id === teamId) streamDown.value = down },
  })
}
function stopMemberContext() {
  memberCtxStream?.stop()
  memberCtxStream = null
  memberCtxRows.value = []
  memberCtxLoading.value = false
}
// 成员列表（票 07）：team-members 的缓存也用来给群里的成员入口和气泡发言人链接。
const teamMemberList = computed(() => teamMemberEntries(teamMembers.value, { general: t('chat.teamGeneral') }))

// 标题区的成员胶囊（票 07 改版）：常驻在详情头下、永远可见，点胶囊直接进成员会话；
// 在跑的成员转圈点、排队的成员灰点，状态来自 team_state 的成员快照。
const teamMemberPills = computed(() => {
  const tasks = new Map((teamLive.value.members || []).map((m) => [m.session_id, m?.task?.status || '']))
  return teamMemberList.value.map((m) => {
    const st = tasks.get(m.session_id) || ''
    return { ...m, state: st === 'running' ? 'running' : st === 'queued' ? 'queued' : '' }
  })
})

// 处理中的尾巴（票 05 改版）：有字显示最后约 400 字（半截流式文本不追全文）；
// 还没回复文字时显示最后一行思考文字（与单聊 LiveTail 同口径，2026-12-19），
// 两样都没有才退回「思考中」打字机；找不到 runner 时只留动画。
function teamRunTail(runner) { return teamRunTailText(runner?.tail) }
function teamRunThinking(runner) { return teamRunThinkingText(runner?.tail) }

// 处理过程弹窗（票 07）：群本身没有轮次，按气泡的 task_id 走单聊看轮次的取数路径
// （GET /tasks/{id} + /tasks/{id}/events，同 turnBriefs.js），再交给 ChatTurn 画。
const traceRow = ref(null)
const traceTurn = ref(null)
const traceStatus = ref('')
const traceError = ref('')
let traceSeq = 0
async function loadTeamTrace(taskId) {
  if (!taskId || !traceRow.value || traceRow.value.task_id !== taskId) return
  const seq = ++traceSeq
  traceTurn.value = null
  traceStatus.value = 'loading'
  traceError.value = ''
  diffId.value = ''
  const paths = teamTracePaths(taskId)
  try {
    const [task, events] = await Promise.all([
      api.get(paths.task),
      api.get(paths.events),
    ])
    if (seq !== traceSeq || !traceRow.value || traceRow.value.task_id !== taskId) return
    traceTurn.value = teamTraceView(task, events, buildRows)
    traceStatus.value = 'ready'
  } catch (e) {
    if (seq !== traceSeq) return
    traceError.value = e.message
    traceStatus.value = 'error'
  }
}
function openTeamTrace(row) {
  if (!row?.task_id) return
  traceRow.value = row
  loadTeamTrace(row.task_id)
}
function closeTeamTrace() {
  traceSeq++
  traceRow.value = null
  traceTurn.value = null
  traceStatus.value = ''
  traceError.value = ''
  diffId.value = ''
}

// -- following the stored trace -----------------------------------------------
// traceStream.js pages through the backlog (the server caps one batch at 500
// stored events, ADR 0019), resumes from the last stored event after a drop
// instead of replaying everything, and drops what was seen (ADR 0048). Only
// events of the session it was opened for get through.
const TRACE_BATCH = 500

function startStream(sid) {
  if (!sid) return
  trace = followTrace({
    path: `/sessions/${sid}/stream`,
    limit: TRACE_BATCH,
    onEvent: (ev) => { if (sid === props.id) onEvent(ev) },
    onCaughtUp: () => {
      if (sid !== props.id) return
      loadingHistory.value = false
      reloadSession() // once for the whole replay, or for what a reconnect caught up on
    },
    onDown: (down) => { if (sid === props.id) streamDown.value = down },
  })
}
function stopStream() {
  trace?.stop()
  trace = null
  streamDown.value = false
  clearTimeout(liveTimer)
  liveTimer = null
  pendingLive.clear()
  pendingCalls.clear()
}

// -- the model this session talks with -----------------------------------------
// The choice is per session; empty means "follow the global default" (or no
// default at all). The chosen model is tier 0 for this session's chat turns.
const models = ref([])
const systemSteps = ref(null) // the chat default step limit (0 = no limit), shown while following it
const systemTimeout = ref(0) // the chat default per-turn time limit in seconds (0 = no limit, ADR 0047)
const systemThreshold = ref(0.85) // the chat default compaction threshold (ADR 0059)
// The system's automatic order for chat turns (model_sort_chat); the "follow system" choice uses it.
const sortMode = ref('high')
const defaultChoice = ref('high') // what a new chat's picker opens with
// default_chat_choice when it names a sort order ('last' means the last-used
// model, not a scheduler order — kept apart so the fallback below is right).
const defaultChatOrder = computed(() =>
  SORTS.includes(defaultChoice.value) ? defaultChoice.value : '')
const SORTS = ['low', 'high', 'usage', 'delivery', 'speed']

async function loadChoices() {
  try {
    const [ms, s] = await Promise.all([api.get('/models'), api.get('/settings')])
    models.value = ms
    sortMode.value = s.model_sort_chat || 'high'
    defaultChoice.value = s.default_chat_choice || 'high'
    const steps = Number(s.max_steps_chat)
    systemSteps.value = s.max_steps_chat !== undefined && Number.isFinite(steps) ? steps : null
    const threshold = Number(s.compaction_threshold_chat)
    systemThreshold.value = threshold >= 0.2 && threshold <= 0.95 ? threshold : 0.85
    const timeout = Number(s.chat_timeout_s)
    systemTimeout.value = s.chat_timeout_s !== undefined && Number.isFinite(timeout) && timeout >= 0 ? timeout : 0
  } catch {}
}
// Defaults that arrive (or change) while a dialog is open: a draft following
// them shows the new values.
watch([systemSteps, systemTimeout, systemThreshold], () => {
  for (const d of [form.limits, tuneLimits]) {
    if (d.stepsFollow) d.steps = systemSteps.value ?? ''
    if (d.timeoutFollow) d.timeout = systemTimeout.value ?? ''
    if (d.pctFollow) d.pct = Math.round(systemThreshold.value * 100)
  }
})

// The picker's options, in order: the four automatic modes, then each model.
// "Follow the system's order" is not an option: a session states its mode, and
// a new session just opens with the system's current one.
const pickerAuto = computed(() =>
  SORTS.map((o) => ({ value: 'auto:' + o, label: t('chat.autoOrder_' + o) })))

// The picker's model options: the models of open providers only. A closed
// provider's models are not selectable (the model settings page still lists
// them); checkPinned and checkVision keep the full list so a pin made before
// the provider closed is still named and refused.
const selectableModels = computed(() => models.value.filter((m) => m.provider_enabled))

// A picker value -> the API body fields: exactly one of model_id / auto_order.
function choiceBody(choice) {
  if (choice.startsWith('m:')) return { model_id: Number(choice.slice(2)) }
  if (choice === 'last') return { last_model: true }
  if (choice === 'random') return { random_model: true } // drawn and pinned by the service (ADR 0033)
  return { auto_order: choice.slice('auto:'.length) }
}

// A session's stored choice -> the picker value. A session without its own
// order follows the system's setting; it shows as that order.
function sessionChoice(s) {
  if (s.model_id) return 'm:' + s.model_id
  return 'auto:' + (s.auto_order || sortMode.value || 'high')
}

function modelState(m) {
  if (!m.enabled || !m.provider_enabled) return t('chat.modelDisabled')
  if (m.cooldown_until > now.value / 1000) return t('chat.modelCooling')
  return ''
}

// The picker label: the person's label when they set one, else provider/model.
function pickName(m) {
  const base = m.provider_name + '/' + m.model
  const effort = effortShort(m) ? ' · 🧠 ' + effortShort(m) : ''
  return (m.label ? m.label + ' · ' : '') + base + effort
}

// The model's thinking strength in picker-label form: just the level for the
// common OpenAI-style field, the whole pair otherwise. '' when unset.
function effortShort(m) {
  if (!m.effort_param || !m.effort_value) return ''
  return m.effort_param === 'reasoning_effort' ? m.effort_value : m.effort_param + '=' + m.effort_value
}

async function setModel(e) {
  const value = typeof e === 'string' ? e : e.target.value
  const old = { model_id: session.value.model_id, auto_order: session.value.auto_order }
  const body = choiceBody(value)
  // Local state mirrors what the service stores: a pin clears the order.
  session.value.model_id = body.model_id || null
  session.value.auto_order = body.auto_order || null
  try {
    await api.put('/sessions/' + props.id, body)
    error.value = ''
  } catch (err) {
    Object.assign(session.value, old)
    error.value = err.message
  }
}

// -- the agent this conversation runs under (spec 0116) -------------------------
// The conversation remembers one agent ('' = the main agent); it applies from
// the next turn on, and while a turn is running the turn keeps its own. The
// list comes from the working directory (project agents first, then the
// system ones); the main agent is always the first entry.
const agentCandidates = ref([])
// /agents 加载状态（ADR 0139）：seq/cwd 用来丢弃过期响应（A→B 切目录时 A 的慢响应不覆盖 B）；
// status = loading（还没返回 / 加载中）| ready（该 cwd 成功返回）| error（请求失败）
const agentLoad = reactive({ seq: 0, cwd: '', status: 'loading' })
const agentMenu = ref(false) // the chip's popup: the same list the "@" popup shows
const agentSlot = ref(null) // the chip and its popup, so a click outside closes the popup
// 层级（ADR 0148 补充、UI 规范 §8）：平铺候选按树先序排，被同名遮盖与无有效
// 上级的辅助 Agent 不列出；辅助项带 parent/crumb，远程项带 A2A 徽标信息。
const agentOptions = computed(() => [
  { name: MAIN_AGENT_NAME, label: t('chat.agentMain'), icon: '🤖', description: t('chat.agentMainHint'),
    source: 'main', status: 'ok', error: '' },
  ...flatAgents(agentCandidates.value).map((a) => ({
    name: a.name, label: a.label, icon: a.icon, description: a.description,
    model: a.model, source: a.source,
    status: a.ok === false || a.status === 'error' || a.status === 'missing' ? 'error' : 'ok',
    error: a.error || (a.errors || []).join('; '), notes: a.notes || [],
    remote: a.remote, remoteUrl: a.remoteUrl || '', remoteProtocol: a.remoteProtocol,
    parent: a.parent, internal: a.internal, ancestors: a.ancestors, crumb: a.crumb,
    depth: a.depth, hasChildren: a.hasChildren,
  })),
])
// 只有新建对话下拉多一项建群入口；胶囊、@ 补全和设置弹窗的 agent 列表不变。
// fail-open（ADR 0139）：加载中或失败保持显示；只有当前 cwd 成功返回且 0 条 ok===true 才隐藏。
const showTeam = computed(() => agentLoad.status !== 'ready' || hasUsableAgent(agentCandidates.value))
const dialogAgentOptions = computed(() => teamOptions(agentOptions.value, t('chat.teamName'), showTeam.value))
// 隐藏即重置（ADR 0139）：切目录、首次加载完成、失败重试成功三条路径都覆盖，
// 原生 select 不留空白选中，也不会在无可用自定义 agent 时按 team:true 提交建群。
watch(showTeam, (show) => { if (!show && form.agent === TEAM_VALUE) form.agent = MAIN_AGENT_NAME })
const useDialogAgent = computed(() => !!form.agent && form.agent !== MAIN_AGENT_NAME && !isTeamChoice(form.agent))
// The same line in the "@" list and the chip popup: a defined model, or the
// system setting for the main agent (which has no model of its own).
function agentListModel(a) {
  return agentModelText(a.model, { system: t('chat.agentSourceSys'), model: t('chat.agentListModel'),
    random: t('chat.agentModelRandom'), auto: (order) => t('chat.autoOrder_' + order) })
}
async function loadAgents(cwd) {
  const target = cwd === undefined ? (session.value?.cwd || '') : cwd
  const seq = ++agentLoad.seq
  // 切了目录：旧候选立刻清空、状态置 loading（fail-open 先保持显示 agent团队）
  if (agentLoad.cwd !== target) agentCandidates.value = []
  agentLoad.cwd = target
  agentLoad.status = 'loading'
  try {
    const r = await api.get('/agents?' + new URLSearchParams({ cwd: target }))
    if (seq !== agentLoad.seq || target !== agentLoad.cwd) return // 过期响应：丢弃
    agentCandidates.value = r.items || []
    agentLoad.status = 'ready'
  } catch {
    if (seq !== agentLoad.seq || target !== agentLoad.cwd) return
    agentCandidates.value = []
    agentLoad.status = 'error'
  } finally {
    if (seq === agentLoad.seq) {
      // 列表到了弹层会长高，重新定位一次；必须在 nextTick 里量：此刻 Vue 还没把
      // 新列表写进 DOM，同步量出来的是旧条数的高度，第一次打开就会按矮弹层定位、
      // 底部被截掉（第二次打开列表已在缓存，才恢复正常）。
      nextTick(() => { if (agentMenu.value) placeAgentMenu() })
    }
  }
}
// 胶囊弹层（ADR 0116 §6，2026-12-11 补）：固定定位按胶囊锚点计算并收敛进视口，
// 不参与输入框容器的布局，不再把页面撑长；箭头指向胶囊。位置计算在 popupPos 纯函数里。
const agentMenuStyle = ref({})
const agentMenuPlacement = ref('top')
function placeAgentMenu() {
  const chip = agentSlot.value?.querySelector('.agent-chip')
  const menuEl = agentSlot.value?.querySelector('.agent-menu')
  if (!chip || !menuEl) return
  const a = chip.getBoundingClientRect()
  const m = menuEl.getBoundingClientRect()
  const pos = placePopup({ left: a.left, top: a.top, width: a.width, height: a.height },
    { width: m.width, height: m.height }, { left: 0, top: 0, width: window.innerWidth, height: window.innerHeight })
  agentMenuStyle.value = {
    left: pos.left + 'px', top: pos.top + 'px',
    '--agent-caret-x': pos.caret + 'px',
  }
  agentMenuPlacement.value = pos.placement
}
function onDocScrollReposition() { if (agentMenu.value) placeAgentMenu() }
// The selected agent as the header, the list and the chip show it: '' means
// the main agent, so nothing is shown for it.
const agentInfo = computed(() => session.value?.agent_info || null)
const sessionIsAgent = computed(() => !!(session.value && session.value.agent))
const agentLabel = computed(() => (agentInfo.value && agentInfo.value.name
  ? chipText(agentInfo.value) : `🤖 ${t('chat.agentMain')}`))
// 成员详情的标题：显示成员名（通用成员显示通用 agent），群名在标题上方的返回链接里。
const headerTitle = computed(() => {
  if (!session.value) return ''
  if (isMember.value) {
    return session.value.agent
      ? (agentInfo.value?.display_name || agentInfo.value?.name || session.value.agent)
      : t('chat.teamGeneral')
  }
  return session.value.title || t('chat.untitled')
})
// A broken agent (file gone or invalid) shows in red; the next turn fails on it.
const agentBroken = computed(() => !!agentInfo.value && agentInfo.value.status !== 'ok')
// 远程 A2A Agent 会话（票 15，spec 0149 §5）：只收文字——模型由远端决定、
// 不显示上下文用量、不能 /compact、不收图片/共享文件。
const sessionRemote = computed(() => isRemoteSession(agentInfo.value))
const sessionRemoteUrl = computed(() => {
  const info = agentInfo.value
  return (info && (info.remote?.url || info.url)) || ''
})
const agentTitle = computed(() => chipTitle(agentInfo.value, t('chat.agentMain'),
  { missing: t('chat.agentMissing'), error: t('chat.agentInvalid') }))
// 运行电脑（2026-12-30）：聊天界面不再单独显示电脑胶囊，改成 agent 名字胶囊里的一个电脑图标
// （名字后、转圈/状态点前）。离线或不可用标红，悬停仍显示电脑名与 id。
const pcBad = (c) => !!c && (!c.exists || ['offline', 'unauthorized', 'missing', 'disabled', 'incompatible', 'error'].includes(c.status))
const pcTitle = (c) => t('chat.computer') + '：' + c.name + (c.id ? '（' + c.id + '）' : '')

// "@" completion: the same interaction as the "/" skill popup (ADR 0090), on
// its own trigger — a mention at the start of the message or after whitespace.
// 群聊（票 04）换成建群时缓存的成员列表；普通会话仍是原来的 agent 列表。
const mentionOptions = computed(() => mentionList(teamMembers.value, {
  general: t('chat.mentionGeneral'), generalHint: t('chat.mentionGeneralHint'),
  broken: t('chat.mentionBroken'), invalid: t('chat.agentInvalid'),
}))
const agentCompletion = computed(() => agentCompletionList(draft.value,
  isTeam.value ? mentionOptions.value : agentOptions.value))
const agentActive = ref(0)
const agentDismissed = ref(null) // Esc closes it until the typed name changes again
const agentOpen = computed(() => !!(agentCompletion.value && agentCompletion.value.query !== agentDismissed.value))
watch(() => agentCompletion.value?.query, () => { agentActive.value = 0 })
watch(draft, (d) => { if (agentQuery(d) === null) agentDismissed.value = null })
watch(agentOpen, (open) => { if (open && !isTeam.value && agentLoad.status !== 'ready') loadAgents() })
const agentMenuEl = ref(null)
watch(agentActive, () => nextTick(() => {
  agentMenuEl.value?.querySelector('.active')?.scrollIntoView({ block: 'nearest' })
}))

// Switching the conversation's agent: the person's "next turn on" choice.
// A real switch replaces the system prompt and tools, so it first goes through
// the shared confirmation dialog (ADR 0116); saying no leaves everything alone.
// The service also applies the agent's model silently and refuses session
// switches while an agent is selected, so the panel re-reads the session after.
// Returns whether the switch actually happened, so callers can undo their UI.
function agentLabelOf(name) {
  return name === MAIN_AGENT_NAME ? t('chat.agentMain')
    : (agentOptions.value.find((a) => a.name === name)?.label || name)
}
async function switchAgent(name) {
  const current = session.value?.agent || MAIN_AGENT_NAME
  if (agentSwitchNeedsConfirm(current, name) && !(await askConfirm({
    tone: 'warn', title: t('chat.agentSwitchWarnTitle'),
    message: t('chat.agentSwitchWarnText', { from: agentLabelOf(current), to: agentLabelOf(name) }),
    confirmText: t('chat.agentSwitchWarnConfirm'),
  }))) return false
  try {
    await api.put('/sessions/' + props.id, { agent: name === MAIN_AGENT_NAME ? '' : name })
    await loadSession()
    await loadList()
    if (!sessionIsAgent.value) {
      resetLimits(tuneLimits, session.value?.options?.max_steps ?? null, session.value?.options?.compaction_threshold ?? null,
        session.value?.options?.timeout_s ?? null)
      loadDraft()
    }
    error.value = ''
    return true
  } catch (e) {
    error.value = e.message
    return false
  }
}
// One pick from either list: through "@" the typed mention goes (the rest of
// the message stays); through the chip nothing in the editor changes.
// 群聊里点名不切 agent，@名字 留在草稿里交给服务端路由（票 04）。
async function pickAgent(name, mention) {
  const typing = agentCompletion.value !== null
  agentMenu.value = false
  if (isTeam.value) {
    if (!typing) return
    if (agentCompletion.value.items.some((a) => a.name === name && a.disabled)) return
    draft.value = applyMention(draft.value, mention || name)
    agentDismissed.value = null
    const text = draft.value
    nextTick(() => {
      editor.value?.focus()
      editor.value?.setSelectionRange(text.length, text.length)
    })
    return
  }
  if (typing) {
    // 取消切换时保留刚输入的 @…；确认后才删掉它。
    if (!(await switchAgent(name))) return
    const { text, caret } = applyAgentMention(draft.value)
    agentDismissed.value = null
    draft.value = text
    nextTick(() => {
      editor.value?.focus()
      editor.value?.setSelectionRange(caret, caret)
    })
    return
  }
  await switchAgent(name)
}
async function openAgentMenu() {
  agentMenu.value = !agentMenu.value
  if (!agentMenu.value) return
  if (agentLoad.status !== 'ready') loadAgents()
  await nextTick()
  placeAgentMenu()
}
// The keys an open "@" list takes over, as the skill popup does; false leaves
// the key its native job (so Enter with no match still sends the plain text).
function takeAgentKey(e) {
  const action = keyAction(e.key)
  if (!action) return false
  e.preventDefault()
  if (action === 'up' || action === 'down') {
    agentActive.value = moveActive(agentCompletion.value.items.length, agentActive.value, action === 'up' ? -1 : 1)
  } else if (action === 'confirm') {
    const item = agentCompletion.value.items[agentActive.value]
    if (item && !item.disabled) pickAgent(item.name, item.mention)
  } else if (action === 'close') {
    agentDismissed.value = agentCompletion.value.query
  }
  return true
}

// The read-only actual configuration of one agent, for the dialogs (spec 0116
// §6): the per-key value and where it comes from, the limits and the tool
// names. The model may still be changed in the picker beside the editor, which
// is why it is not listed as locked. Kept free of the browser's own state so a
// dialog can show an agent that is not selected yet (the new-conversation one).
const agentPreview = ref(null) // { name, config, error }
const agentPreviewRemote = computed(() => !!agentPreview.value && isRemoteAgent(agentPreview.value))
let agentPreviewSeq = 0
async function loadAgentPreview(name, cwd) {
  const seq = ++agentPreviewSeq
  agentPreview.value = null
  if (!name || name === MAIN_AGENT_NAME) return
  try {
    const out = await api.get(`/agents/${encodeURIComponent(name)}?` +
      new URLSearchParams({ cwd: cwd || '', slot: 'chat' }))
    if (seq !== agentPreviewSeq) return
    agentPreview.value = out
  } catch (e) {
    if (seq !== agentPreviewSeq) return
    agentPreview.value = { name, config: null, brief: { name, status: 'error', error: e.message } }
  }
}
// 新建对话对话框的 Agent 与模型格（UI 规范 §8.4 / §12.4）：选中的 Agent 是远程
// 还是本地、它定义的模型、无效原因，都直接取自分组后的下拉选项与预览。
const dialogAgentOption = computed(() => dialogAgentOptions.value.find((a) => a.name === form.agent) || null)
const dialogAgentRemote = computed(() => !!(dialogAgentOption.value && dialogAgentOption.value.remote)
  || (!!agentPreview.value && agentPreview.value.name === form.agent && isRemoteAgent(agentPreview.value)))
const dialogAgentModel = computed(() => agentModelDisplay(dialogAgentOption.value && dialogAgentOption.value.model, {
  followSystem: t('chat.agentModelFollowSystem'),
  random: t('chat.agentModelRandom'),
  auto: (order) => t('chat.autoOrder_' + order),
}))
const dialogAgentError = computed(() => {
  if (!useDialogAgent.value || dialogAgentRemote.value) return ''
  const preview = agentPreview.value
  if (preview && preview.name === form.agent) {
    return preview.brief && preview.brief.status !== 'ok' ? (preview.brief.error || t('chat.agentInvalid')) : ''
  }
  const opt = dialogAgentOption.value
  return opt && opt.status === 'error' ? (opt.error || t('chat.agentInvalid')) : ''
})
const dialogAgentFoldCount = computed(() => {
  const keys = agentPreview.value && agentPreview.value.config && agentPreview.value.config.keys
  return keys ? Object.keys(keys).length : 0
})
function onDialogAgentChange(name) {
  if (isTeamChoice(name)) {
    agentPreviewSeq++
    agentPreview.value = null
    return
  }
  loadAgentPreview(name, form.cwd.trim())
}
// The actual-configuration cards (new-conversation dialog, session settings
// dialog) are the shared AgentConfigCard: agent-defined keys flat, the keys
// that follow the system folded into one row (ADR 0116 §6).
// A message that would certainly fail is refused with a dialog before it is sent:
// the pinned model is gone, disabled or cooling down, or the context is already past
// its window. A full model (concurrency) is not refused: the turn waits for a slot.
const pinnedBlock = ref('')
function checkPinned() {
  const id = session.value?.model_id
  if (!id) return ''
  const m = models.value.find((x) => x.id === id)
  if (!m) return t('chat.pinnedGone')
  if (!m.enabled || !m.provider_enabled) return t('chat.pinnedDisabled', { name: pickName(m) })
  if (m.cooldown_until > Date.now() / 1000) {
    return t('chat.pinnedCooling', { name: pickName(m), time: new Date(m.cooldown_until * 1000).toLocaleTimeString() })
  }
  if (context.value && context.value.window && m.context_window && context.value.tokens >= m.context_window) {
    return t('chat.pinnedFull', { name: pickName(m) })
  }
  return ''
}

// -- images (ADR 0053) -------------------------------------------------------------
// A vision model is one ticked "takes images"; it counts when it and its
// provider are enabled, cooling down or not — the service's own test.
const hasVisionModel = computed(() => models.value.some((m) => m.vision && m.enabled && m.provider_enabled))
// A message with images that no model could answer is refused before sending,
// like checkPinned(): the pinned model does not take images, or (automatic)
// no enabled model does. A vision model cooling down is not refused: it waits.
function checkVision() {
  const id = session.value?.model_id
  if (id) {
    const m = models.value.find((x) => x.id === id)
    return m && !m.vision ? t('chat.pinnedNoVision', { name: pickName(m) }) : ''
  }
  return hasVisionModel.value ? '' : t('chat.noVisionModel')
}
// Whether OCR is installed (GET /meta), shown beside the image switch: a model
// that cannot see images reads them through it.
const ocr = ref(null) // { available, install }
async function loadGeneration() {
  try {
    const cards = await api.get('/generation')
    generationAvailable.value = { image: !!cards.find((x) => x.kind === 'image' && x.available), video: !!cards.find((x) => x.kind === 'video' && x.available) }
  } catch {}
}
async function loadOcr() {
  try {
    ocr.value = (await api.get('/meta')).ocr || null
  } catch {}
}

// -- what this session's turns are given: MCP tools and skills --------------------
// The switches belong to the session. Skills are the ones found for its working
// directory; each can be switched off by name, and one switch turns them all off.
const skills = ref([])
const tuning = ref(false)
// Where this conversation's skills and MCP config come from, shown in the
// tuning dialog: the system skills directory and the repository's .mcp.json
// (paths only; project files are not managed here).
const paths = ref(null)
// The project MCP servers (.mcp.json) of this session's repository, with their
// connection state and tools; read-only, they are managed by editing the file.
const projectMcp = ref([])
// The system MCP side: the service's built-in task tools plus the downstream
// servers configured on the System MCP page, with their connection state.
const systemMcp = ref(null)
async function loadSystemMcp() {
  try {
    const [meta, servers] = await Promise.all([api.get('/meta'), api.get('/downstream')])
    systemMcp.value = { servers }
  } catch (e) {
    systemMcp.value = { servers: [] }
  }
}
// The tuning dialog stays short: its lists (project MCP servers, project and
// system skills) open in their own sub-dialog instead of growing inline.
const subDialog = ref('') // '' | 'mcp' | 'skills' | 'system'
function openSubDialog(which) {
  subDialog.value = which
  if (which === 'mcp') loadProjectMcp()
  else if (which === 'sysmcp') loadSystemMcp() // fresh state every time
  else loadSkills() // fresh list every time the pane opens
}
// The settings dialog's agent dropdown: the same "next turn on" choice the
// composer's chip makes, with the same warning. The tree select shows the
// session's stored agent (a failed or cancelled switch leaves it unchanged,
// so the trigger stays on the agent the conversation actually still uses).
async function tuneAgent(name) {
  await switchAgent(name)
}

// A new scheduled task for this session: the "+" menu only creates one. The
// existing ones are listed, and cancelled, in the activity dialog (ADR 0034).
const schedError = ref('')
const schedForm = reactive({ kind: 'cron', cron: '', at: '', interval_s: 60, prompt: '' })
// The title field is edited against a local copy: stream events reload the
// session while a turn runs, and a fresh copy would otherwise wipe typing.
const titleDraft = ref('')
const tuneLimits = limitsDraft() // the step limit, time limit and compaction threshold being edited (ADR 0059, 0047)
let titleVersion = 0 // bumped on every committed rename
// The settings dialog is draft-based (ADR 0032): the switches live in `draft`
// until Save is pressed; closing the dialog throws the draft away. The switches
// that change the next turn's prompt (tools or system prompt) and so reset the
// LLM's prompt cache — the cache matches the request prefix byte for byte
// (tools → system → messages), per the Anthropic/OpenAI caching docs.
const CACHE_SWITCHES = ['modify_exec', 'bash_bg', 'schedules', 'tasks', 'project_mcp',
  'system_mcp', 'skills', 'system', 'skills_off', 'project_instructions', 'system_instructions', 'vision', 'image_gen', 'video_gen', 'memory']
// The stored value of a switch: these are off unless set, the others on unless set.
const OFF_UNLESS_SET = ['skills', 'system', 'project_mcp', 'system_mcp', 'vision', 'image_gen', 'video_gen']
function storedSwitch(o, k) {
  if (k === 'skills_off') return [...(o.skills_off || [])].sort()
  return OFF_UNLESS_SET.includes(k) ? !!o[k] : o[k] !== false
}
const tuneDraft = ref({})
const saving = ref(false)
const cacheWarn = ref(false) // the confirm dialog in front of the PUT

function loadDraft() {
  const o = session.value?.options || {}
  tuneDraft.value = {
    modify_exec: o.modify_exec !== false,
    bash_bg: o.bash_bg !== false,
    schedules: o.schedules !== false,
    tasks: o.tasks !== false,
    project_mcp: !!o.project_mcp,
    system_mcp: !!o.system_mcp,
    skills: !!o.skills,
    system: !!o.system,
    skills_off: [...(o.skills_off || [])],
    project_instructions: o.project_instructions !== false,
    system_instructions: o.system_instructions !== false,
    vision: o.vision === true,
    image_gen: o.image_gen === true,
    video_gen: o.video_gen === true,
    memory: o.memory !== false, // on unless switched off (ADR 0054)
  }
}

// Whether saving would change anything that reaches the next turn's prompt.
function draftTouchesCache() {
  const o = session.value?.options || {}
  return CACHE_SWITCHES.some((k) => {
    const now = storedSwitch(o, k)
    const next = k === 'skills_off' ? [...tuneDraft.value[k]].sort() : tuneDraft.value[k]
    return JSON.stringify(now) !== JSON.stringify(next)
  })
}

// The list of switches whose saving changes the prompt, for the warning text.
function draftChangedNames() {
  const names = { modify_exec: 'chat.modifyExecSwitch', bash_bg: 'chat.bashBgSwitch', schedules: 'chat.schedulesSwitch',
    tasks: 'chat.tasksSwitch', project_mcp: 'chat.projectMcpSwitch', system_mcp: 'chat.systemMcpSwitch',
    skills: 'chat.skillsSwitch', system: 'chat.systemSwitch', project_instructions: 'chat.projectInstructionsSwitch',
    system_instructions: 'chat.systemInstructionsSwitch', vision: 'chat.visionSwitch', image_gen: 'chat.imageGenSwitch', video_gen: 'chat.videoGenSwitch', memory: 'chat.memorySwitch' }
  const o = session.value?.options || {}
  const out = []
  for (const k of CACHE_SWITCHES) {
    const now = storedSwitch(o, k)
    const next = k === 'skills_off' ? [...tuneDraft.value[k]].sort() : tuneDraft.value[k]
    if (JSON.stringify(now) !== JSON.stringify(next)) out.push(k === 'skills_off' ? t('chat.skillsSwitch') : t(names[k]))
  }
  return out
}

async function loadSkills() {
  try {
    skills.value = await api.get('/sessions/' + props.id + '/skills')
  } catch (e) {
    error.value = e.message
  } finally {
    skillsReady.value = true // settled either way: the popup falls back to its empty states
  }
}

async function loadPaths() {
  try {
    paths.value = await api.get('/sessions/' + props.id + '/paths')
  } catch (e) {
    paths.value = null
  }
}

async function loadProjectMcp() {
  try {
    projectMcp.value = await api.get('/sessions/' + props.id + '/project-mcp')
  } catch (e) {
    projectMcp.value = []
  }
}

function resetSchedForm() {
  schedForm.kind = 'cron'
  schedForm.cron = ''
  schedForm.at = ''
  schedForm.interval_s = 60
  schedForm.prompt = ''
}

async function createSchedule() {
  schedError.value = ''
  const body = { prompt: schedForm.prompt.trim(), kind: schedForm.kind }
  if (schedForm.kind === 'cron') body.cron = schedForm.cron.trim()
  else if (schedForm.kind === 'once') {
    // Accept either a datetime-local value ("YYYY-MM-DDTHH:MM") or plain text
    // ("YYYY-MM-DD HH:MM"); normalise to the space form the backend expects.
    let v = schedForm.at.trim()
    if (v.includes('T')) v = v.replace('T', ' ')
    body.at = v
  } else if (schedForm.kind === 'interval') body.interval_s = Number(schedForm.interval_s)
  try {
    await api.post('/sessions/' + props.id + '/schedules', body)
    schedError.value = ''
    resetSchedForm()
    menu.value = '' // the new one shows up in the activity count by itself
  } catch (e) {
    schedError.value = e.message
  }
}

// -- activity (ADR 0034) ---------------------------------------------------------
// What hangs on this conversation: its scheduled tasks, its background shells
// and the AgentTasks its turns started. One mixed list, newest first, each
// row cancellable. Nothing polls: the service sends an unstored `activity`
// event on the session's stream when the list changes, and the snapshot is
// read again. Only what is alive is listed, but a row that ends while the
// dialog is open stays until it is closed, with its state and button changed.
const activityCount = ref(0)
const activityOpen = ref(false)
const activityRows = ref([])
const activityError = ref('')
const activityExpanded = ref('') // key of the row whose detail is shown
const shellPeeks = reactive({}) // bg id -> { loading, error, output, truncated, path }
let activitySeq = 0
let activityFirst = false // the next snapshot fills a dialog that was just opened

const actKey = (it) => it.type + ':' + it.id
const listedOnOpen = (it) => it.alive || (it.type === 'schedule' && it.status === 'disabled')

async function loadActivity() {
  const sid = props.id
  if (!sid) return
  const seq = ++activitySeq
  let r
  try {
    r = await api.get('/sessions/' + sid + '/activity')
  } catch (e) {
    if (activityOpen.value) activityError.value = e.message
    return
  }
  if (seq !== activitySeq || sid !== props.id) return // a newer read, or another session by now
  activityCount.value = r.count || 0
  if (activityOpen.value) mergeActivity(r.items || [])
}

function mergeActivity(items) {
  const fresh = new Map(items.map((it) => [actKey(it), it]))
  if (activityFirst) {
    activityFirst = false
    activityRows.value = items.filter(listedOnOpen).map((it) => ({ ...it, key: actKey(it) }))
    return
  }
  const rows = activityRows.value
  for (const row of rows) {
    const it = fresh.get(row.key)
    if (it) {
      Object.assign(row, it)
    } else if (row.alive || row.status === 'disabled') {
      // Gone from the service while on screen: keep the row, say how it ended.
      row.alive = false
      if (row.type === 'schedule') row.status = !row.byMe && row.kind === 'once' ? 'fired' : 'cancelled'
      else if (row.type === 'shell') row.status = 'killed'
      else settleTaskRow(row)
    }
  }
  const known = new Set(rows.map((r) => r.key))
  for (const it of items) {
    if (!known.has(actKey(it)) && it.alive) rows.push({ ...it, key: actKey(it) })
  }
  rows.sort((a, b) => (b.created_at || 0) - (a.created_at || 0))
}

// An AgentTask that left the list has ended: ask how.
async function settleTaskRow(row) {
  row.status = 'cancelled'
  try {
    const task = await api.get('/tasks/' + row.id)
    row.status = task.status
    row.started_at = task.started_at
    row.finished_at = task.finished_at
  } catch (e) { /* deleted with its session: cancelled is as close as it gets */ }
}

function openActivity() {
  activityOpen.value = true
  activityError.value = ''
  activityExpanded.value = ''
  activityRows.value = []
  activityFirst = true
  for (const k of Object.keys(shellPeeks)) delete shellPeeks[k]
  loadActivity()
}

function toggleActivityRow(row) {
  activityExpanded.value = activityExpanded.value === row.key ? '' : row.key
  if (activityExpanded.value && row.type === 'shell') peekShell(row)
}

// The tail of a shell's output: read when the row opens and on "refresh",
// never pushed (ADR 0034). Reading does not move the model's own cursor.
async function peekShell(row) {
  const peek = shellPeeks[row.id] || (shellPeeks[row.id] = { loading: false, error: '', output: '', truncated: false, path: '' })
  peek.loading = true
  try {
    const r = await api.get('/sessions/' + props.id + '/shells/' + row.id)
    Object.assign(peek, { output: r.output || '', truncated: !!r.truncated, path: r.path || '', error: '' })
  } catch (e) {
    peek.error = e.message
  } finally {
    peek.loading = false
  }
}

// Cancel a row: delete the scheduled task, kill the shell's process group, or
// cancel the AgentTask. No confirmation, and nothing is said in the conversation.
async function cancelActivity(row) {
  activityError.value = ''
  row.busy = true
  row.byMe = true
  try {
    if (row.type === 'schedule') await api.del('/schedules/' + row.id)
    else if (row.type === 'shell') await api.post('/sessions/' + props.id + '/shells/' + row.id + '/kill')
    else await api.post('/tasks/' + row.id + '/cancel')
  } catch (e) {
    activityError.value = e.message
    row.byMe = false
  } finally {
    row.busy = false
  }
  loadActivity() // the event says the same; this covers a stream that is reconnecting
}

const ACT_ICONS = { schedule: 'alarm', shell: 'terminal', task: 'bot' }
function actStatusText(row) {
  if (row.type === 'schedule') {
    return { active: t('chat.actWaiting'), disabled: t('chat.actDisabled'), fired: t('chat.actFired') }[row.status] || t('status.cancelled')
  }
  if (row.type === 'shell') {
    if (row.status === 'running') return t('status.running')
    if (row.status === 'exited') return t('chat.actExited', { code: row.returncode ?? '?' })
    return t('status.cancelled')
  }
  return t('status.' + row.status)
}
function actTone(row) {
  if (row.type === 'schedule') return { active: 'queued', fired: 'succeeded' }[row.status] || 'cancelled'
  if (row.type === 'shell') {
    if (row.status === 'running') return 'running'
    if (row.status === 'exited') return row.returncode === 0 ? 'succeeded' : 'failed'
    return 'cancelled'
  }
  return row.status
}
function scheduleRule(row) {
  if (row.kind === 'cron') return 'cron ' + row.cron
  if (row.kind === 'once') return t('chat.scheduleOnceAt', { time: fmtClock(row.at) })
  return t('chat.scheduleEvery', { n: row.interval_s })
}
function fmtClock(ts) { // an absolute time: "in 3 minutes" has no word in fmtTime
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
function actMeta(row) {
  if (row.type === 'schedule') {
    return scheduleRule(row) + (row.alive ? ` · ${t('chat.scheduleNextRun')} ${fmtClock(row.next_run)}` : '')
  }
  if (row.type === 'shell') {
    return t('chat.actRan', { time: fmtDuration((row.ended_at || now.value / 1000) - row.created_at) })
  }
  if (!row.started_at) return fmtTime(row.created_at)
  return t('chat.actRan', { time: fmtDuration((row.finished_at || now.value / 1000) - row.started_at) })
}

function openTuning() {
  tuning.value = true
  loadAgents(session.value?.cwd || '')
  titleDraft.value = session.value?.title || ''
  // 0 steps stays 0: it means no limit
  resetLimits(tuneLimits, session.value?.options?.max_steps ?? null, session.value?.options?.compaction_threshold ?? null,
    session.value?.options?.timeout_s ?? null)
  loadDraft()
  loadSkills()
  loadPaths()
  loadProjectMcp()
  loadSystemMcp()
  loadOcr()
}

// -- the "+" menu under the editor -------------------------------------------------
// A popover anchored to the button: the things to do to this conversation that
// are not a message. `menu` is '' (closed), 'main' (the list), 'skills' (the
// skills of the working directory, switched on and off for this session) or
// 'schedules' (the form for a new scheduled task of this conversation).
const menu = ref('')
const menuBox = ref(null)
const editor = ref(null)

function toggleMenu() {
  menu.value = menu.value ? '' : 'main'
  if (menu.value) loadSkills()
}
// Open the form for a new scheduled task.
function openSchedulesPane() {
  menu.value = 'schedules'
  schedError.value = ''
}
function closeMenuOutside(e) {
  if (menu.value && !menuBox.value?.contains(e.target)) menu.value = ''
  if (agentMenu.value && !agentSlot.value?.contains(e.target)) agentMenu.value = false
}
// Use a skill for the message: "/name" goes to its start, replacing a slash
// command that is already there. The service attaches that skill's
// instructions to the message when it is sent.
function mentionSkill(skill) {
  menu.value = ''
  insertSkill(skill.name)
}
// Skill completion (ADR 0090): typing "/" at the start of the message opens
// the list over the editor, what follows filters it by name. The draft drives
// it, so it follows typing and deleting with no state of its own; the session's
// skill list is fetched once, the first time the popup can open.
const skillsReady = ref(false) // the fetch has settled, success or failure
const completion = computed(() => completionList(draft.value, skills.value))
watch(completion, (c) => {
  if (c && !skillsReady.value) loadSkills()
})
const active = ref(0) // the highlighted item, moved with the arrow keys
const dismissedQuery = ref(null) // Esc closes the list until the name field changes again; null = not dismissed
// Open from the mention shape alone, without waiting for the fetch: while the
// list is loading the popup shows a placeholder and Enter is held all the same,
// so a half-typed mention can never be sent.
const completionOpen = computed(() => !!(completion.value && completion.value.query !== dismissedQuery.value))
watch(() => completion.value?.query, () => { active.value = 0 })
// Leaving the mention shape — clearing the draft, a space, a whole rewrite —
// also lifts the dismissal, so retyping the same name gets the list back.
watch(draft, (d) => {
  if (skillQuery(d) === null) dismissedQuery.value = null
})
const skillMenu = ref(null)
watch(active, () => nextTick(() => {
  skillMenu.value?.querySelector('.active')?.scrollIntoView({ block: 'nearest' })
}))
// One insert for both the "+" menu and the popup: "/name " replaces whatever
// mention is being typed, the caret lands after it.
function insertSkill(name) {
  const { text, caret } = applySkill(draft.value, name)
  draft.value = text
  nextTick(() => {
    editor.value?.focus()
    editor.value?.setSelectionRange(caret, caret)
  })
}
// The keys an open list takes over (↑/↓ move, Enter/Tab confirm, Esc close);
// false lets the key keep its native job. An open list with no match keeps
// Enter from sending a dangling mention.
function takeCompletionKey(e) {
  const action = keyAction(e.key)
  if (!action) return false
  e.preventDefault()
  if (action === 'up' || action === 'down') {
    active.value = moveActive(completion.value.items.length, active.value, action === 'up' ? -1 : 1)
  } else if (action === 'confirm') {
    const skill = completion.value.items[active.value]
    if (skill) insertSkill(skill.name)
  } else if (action === 'close') {
    dismissedQuery.value = completion.value.query
  }
  return true
}
function compactNow() {
  menu.value = ''
  send('/compact')
}

// Skills are toggled in the draft; Save commits them with the rest (ADR 0032).
function toggleSkill(skill) {
  const off = new Set(draft.value.skills_off)
  if (off.has(skill.name)) off.delete(skill.name)
  else off.add(skill.name)
  tuneDraft.value.skills_off = [...off].sort()
}

const skillOn = (skill) => !tuneDraft.value.skills_off.includes(skill.name)
// The two groups of the tuning dialog, in the style of the MCP switches:
// the project's skills and the system's, each under its own switch.
const projectSkills = computed(() => skills.value.filter((s) => !s.system))
const systemSkills = computed(() => skills.value.filter((s) => s.system))

async function refreshSession() {
  try {
    const r = await api.post('/sessions/' + props.id + '/refresh')
    session.value.options = r.options
    loadDraft() // the rescan may have changed the cached skills/servers the draft was built from
    await loadSkills()
    await loadPaths()
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}

// Save the draft (ADR 0032): the title and the step limit go first (they cannot
// reset the prompt cache), then the switches — after a warning when any of them
// would change the next turn's prompt. `force` skips that warning: it is what
// the warning dialog's confirm button passes, because re-running the same check
// would just warn again — the draft is unchanged since the warning was shown.
async function saveTuning(force = false) {
  const title = titleDraft.value.trim()
  if (title !== (session.value.title || '')) await rename()
  // With an agent selected the switches and the single-turn limits come from
  // its configuration — the service refuses them on the session (spec 0116),
  // so saving then only renames (and marks) the conversation.
  const patch = {}
  if (!sessionIsAgent.value) {
    Object.assign(patch, Object.fromEntries(CACHE_SWITCHES.filter((k) => k !== 'skills_off').map((k) => [k, tuneDraft.value[k]])))
    patch.skills_off = [...tuneDraft.value.skills_off].sort()
    // The step limit, time limit and compaction threshold are not cache
    // switches (ADR 0032, 0059, 0047) but they are part of the draft: null
    // follows the chat default, a number is the conversation's own (0 steps
    // lifts the cap, 0 seconds lifts the time limit).
    Object.assign(patch, limitsBody(tuneLimits))
  }
  const commit = async () => {
    saving.value = true
    try {
      await api.put('/sessions/' + props.id, patch)
      session.value.options = { ...session.value.options, ...patch }
      error.value = ''
      cacheWarn.value = false
      tuning.value = false
    } catch (e) {
      error.value = e.message
      cacheWarn.value = false
      tuning.value = false // the error line is behind the dialog
    } finally {
      saving.value = false
    }
  }
  if (!force && draftTouchesCache()) cacheWarn.value = true
  else await commit()
}

// -- state that survives tab switches -------------------------------------------
// The chat view unmounts when you leave the tab, so the last-open session and
// each session's scroll position live in localStorage and are restored here.
const REMEMBER_KEY = 'chat.lastSession'
const scrollKey = (sid) => 'chat.scroll.' + sid
const pendingRestore = ref('')
const pendingBottom = ref('')
let restoreNext = false // the tab-return redirect reopens the last session where you left it

function lastRemembered() {
  try { return localStorage.getItem(REMEMBER_KEY) || '' } catch { return '' }
}
function rememberSession(sid) {
  try { localStorage.setItem(REMEMBER_KEY, sid) } catch {}
}
function forgetSession(sid) {
  try {
    if (!sid || localStorage.getItem(REMEMBER_KEY) === sid) localStorage.removeItem(REMEMBER_KEY)
  } catch {}
}
function saveScroll(sid, top) {
  if (!sid) return
  try { localStorage.setItem(scrollKey(sid), String(Math.round(top || 0))) } catch {}
}
function savedScroll(sid) {
  try {
    const v = Number(localStorage.getItem(scrollKey(sid)))
    return Number.isFinite(v) ? Math.max(0, v) : 0
  } catch { return 0 }
}
function saveCurrentScroll() {
  if (props.id && scroller.value) saveScroll(props.id, scroller.value.scrollTop)
}

// The editor's unsent text, per session: switching sessions or tabs must not
// wipe what was typed. It lives in localStorage like the scroll position, and
// a watch on `draft` keeps the stored copy in step with every edit. The images
// already uploaded for it are kept along, by id and size (ADR 0053).
const DRAFTS_KEY = 'chat.drafts'
function loadDrafts() {
  try { return JSON.parse(localStorage.getItem(DRAFTS_KEY) || '{}') } catch { return {} }
}
function saveDraft(sid, text, images = [], shared = []) {
  if (sid == null) return
  const drafts = loadDrafts()
  const value = packDraft(text, images, shared)
  if (value) drafts[sid] = value
  else delete drafts[sid]
  try { localStorage.setItem(DRAFTS_KEY, JSON.stringify(drafts)) } catch {}
}
function savedDraft(sid) { // { text, images, shared }
  return unpackDraft(loadDrafts()[sid || ''])
}
// An upload that finished after its session was left joins that session's stored draft.
function addToSavedDraft(sid, image) {
  const d = savedDraft(sid)
  if (d.images.some((im) => im.id === image.id) || d.images.length >= MAX_IMAGES) return
  saveDraft(sid, d.text, [...d.images, image], d.shared)
}
// 同上的共享文件版（票 11）：上传完成时会话已被切走，胶囊并入那份草稿。
function addSharedToSavedDraft(sid, sf) {
  const d = savedDraft(sid)
  if (d.shared.some((s) => s.path === sf.path)) return
  saveDraft(sid, d.text, d.images, [...d.shared, { path: sf.path, size: sf.size, name: sf.name }])
}

// -- the images of the message being written (ADR 0053) ------------------------------
// Each one is shrunk and uploaded the moment it is added; the strip above the
// editor shows it with its progress, and × takes it out. The list belongs to
// the session on screen; uploads still running when it is left finish into
// that session's stored draft.
const attached = ref([]) // [{ key, sid, id, width, height, url, status, progress, error }]
let imageSeq = 0
const composerNote = ref(null) // { text, enable }: a note above the editor
const filePicker = ref(null)
const dropping = ref(false)
let dragDepth = 0
const visionOn = computed(() => session.value?.options?.vision === true)
const doneImages = () => attached.value.filter((a) => a.status === 'done' && a.id)
  .map((a) => ({ id: a.id, width: a.width, height: a.height }))
const doneKey = computed(() => JSON.stringify(doneImages()))

// An image the composer already holds by id: one restored from a draft or put
// back by "take back", shown from the service.
function storedItem(im) {
  return reactive({ key: ++imageSeq, sid: props.id || '', id: im.id, width: im.width || 0, height: im.height || 0,
    url: '', status: 'done', progress: 1, error: '' })
}
function dropItem(a) {
  a.removed = true
  if (a.url) URL.revokeObjectURL(a.url)
}
// Replace the composer's images (switching sessions, restoring a draft).
function setAttached(images) {
  for (const a of attached.value) {
    a.detached = true // still uploading: it finishes into its session's stored draft
    if (a.url) URL.revokeObjectURL(a.url)
  }
  attached.value = images.map(storedItem)
}
function removeImage(a) {
  dropItem(a)
  attached.value = attached.value.filter((x) => x !== a)
}
// A restored image whose file has expired cannot be sent: it shows grey and
// counts as failed until it is taken out.
function imageGone(a) {
  if (a.status !== 'done') return
  a.status = 'error'
  a.error = t('chat.imageGone')
}

function uploadError(e) {
  if (e.status === 413) return t('chat.imageTooBig')
  if (e.status === 415) return t('chat.imageBadType')
  return e.message
}

// -- 共享文件胶囊（票 11，ADR 0143）-----------------------------------------
// 非图片文件先传到会话共享目录（POST /api/sessions/{id}/shared-files），发送时
// 以 shared_files 随消息带上；点 × 只是不随这条消息发出，文件留在共享目录。
// 草稿归各会话保存（与图片同一机制）；切换会话时仍在跑的上传完成后并入那份草稿。
const shared = ref([]) // [{ key, sid, name, size, path, status: 'uploading'|'done'|'error', progress, error }]
const sfDoneKey = computed(() => JSON.stringify(shared.value.filter((s) => s.status === 'done').map((s) => s.path)))
const sharedDone = computed(() => shared.value.filter((s) => s.status === 'done' && s.path))
const sfUploading = computed(() => shared.value.some((s) => s.status === 'uploading'))
const sfFailedCount = computed(() => shared.value.filter((s) => s.status === 'error').length)
// 只有人在面板里说话的对话能上传（spec §4.3）：普通对话、值守会话与团队群会话；
// 任务、接入（ext_source 非空）、A2A 对话与远程 A2A Agent 会话不行。
const uploadAllowed = computed(() => {
  const s = session.value
  if (!s) return false
  if (isTeam.value) return true
  if (s.ext_source) return false
  // 远程 A2A Agent 的会话只收文字（ADR 0149），不给上传入口
  const info = agentOptions.value.find((a) => a.name === (s.agent || ''))
  return info?.source !== 'remote'
})

/** 开一个共享文件上传：立即出现在胶囊区，进度/状态随请求更新。 */
function startShared(file) {
  const sid = props.id || ''
  const item = reactive({ key: ++imageSeq, sid, name: file.name || '', size: file.size || 0, path: '',
    status: 'uploading', progress: 0, error: '', detached: false })
  shared.value.push(item)
  uploadFile(`/api/sessions/${sid}/shared-files`, file, String(file?.name || ''),
    (f) => (item.progress = f)).then((r) => {
    if (item.removed) return
    if (!r?.path) throw new Error('upload failed')
    if (item.detached) {
      // 会话已被切走：胶囊并入那个会话的草稿
      addSharedToSavedDraft(item.sid, { path: r.path, size: r.size || item.size, name: item.name })
      return
    }
    item.path = r.path
    item.size = r.size || item.size
    item.status = 'done'
    item.progress = 1
  }).catch((e) => {
    if (item.removed) return
    item.status = 'error'
    // 413 用服务端 detail（带了上限）或本地文案；其它失败携带服务端 detail
    item.error = e.status === 413 && !/上限|limit/i.test(String(e.message || ''))
      ? t('chat.sfTooBig', { max: sharedMaxMb.value, name: item.name })
      : String(e.message || e)
    if (props.id === item.sid && !item.detached) composerNote.value = { text: item.error }
  })
}

function setShared(items) {
  for (const s of shared.value) {
    s.removed = true
    if (s.status === 'uploading') s.detached = true // 仍在跑：完成后并入那份草稿
  }
  shared.value = (items || []).map((s) => reactive({
    key: ++imageSeq, sid: props.id || '', name: s.name || s.path.split('/').pop(), size: s.size || 0,
    path: s.path, status: 'done', progress: 1, error: '',
  }))
}

/** 点 ×：只从这条消息移除，文件留在共享目录（没有删除接口，§4.3）。 */
function removeShared(item) {
  item.removed = true
  shared.value = shared.value.filter((x) => x !== item)
}

// 预览层（SharedFilePreview.vue）触发：回复链接、上传胶囊与用户消息胶囊共用一份。
const preview = ref(null) // { shareId, path, size } | null
const publicUrl = ref('')
const sharedMaxMb = ref(50) // shared_upload_max_mb 的提示用值；服务端为准
async function loadPublicUrl() {
  if (publicUrl.value) return
  try {
    const s = await api.get('/settings')
    publicUrl.value = String(s.public_url || '')
    sharedMaxMb.value = Number(s.shared_upload_max_mb) || 50
  } catch {}
}
function openSharedPreview(path, size = 0) {
  const shareId = session.value?.share_id || ''
  if (!shareId) return
  loadPublicUrl()
  preview.value = { shareId, path, size }
}
function closeSharedPreview() {
  preview.value = null
  nextTick(() => lastSharedTrigger.value?.focus?.()) // 焦点回触发链接（§6.3）
}
let lastSharedTrigger = null
function noteSharedTrigger(e) {
  lastSharedTrigger = e?.currentTarget || null
}

// Shrink (images.js) and upload one image, updating its thumbnail as it goes.
async function startImage(file) {
  const item = reactive({ key: ++imageSeq, sid: props.id || '', id: '', width: 0, height: 0, url: '',
    status: 'shrinking', progress: 0, error: '' })
  attached.value.push(item)
  let shrunk
  try {
    shrunk = await shrinkImage(file)
  } catch {
    item.status = 'error'
    item.error = t('chat.imageUnreadable', { name: file.name || '' })
    return
  }
  if (item.removed) return
  item.width = shrunk.width
  item.height = shrunk.height
  if (!item.detached) item.url = URL.createObjectURL(shrunk.blob)
  item.status = 'uploading'
  try {
    const ext = shrunk.blob.type === 'image/png' ? 'png' : 'jpg'
    const r = await uploadImage(shrunk.blob, 'image.' + ext, (f) => (item.progress = f))
    if (item.removed) return
    const image = { id: r.id, width: r.width || shrunk.width, height: r.height || shrunk.height }
    if (item.detached) { // its session was left meanwhile
      if (item.sid === props.id) {
        if (attached.value.length < MAX_IMAGES && !attached.value.some((a) => a.id === image.id)) attached.value.push(storedItem(image))
      } else addToSavedDraft(item.sid, image)
      return
    }
    // the same picture twice is one image: keep the first
    if (attached.value.some((a) => a !== item && a.id === image.id)) {
      removeImage(item)
      return
    }
    Object.assign(item, image, { status: 'done', progress: 1 })
  } catch (e) {
    item.status = 'error'
    item.error = uploadError(e)
  }
}

// Pasted, dropped or picked items (票 11，ux-review M4)：图片一律走附件（现有
// /api/attachments 流程，发送闸门另有 vision 提示）；其它文件一律先上传到会话
// 共享目录（不再新插入 [文件 path] 引用）；SVG/HEIC 仍拒；文件夹拒绝并提示。
function addFiles(files, dirs = []) {
  if (!session.value) return
  const notes = []
  let dirCount = dirs.length
  for (const f of files) if (routeUpload(f) === 'dir') dirCount++
  if (dirCount > 0) notes.push(t('chat.folderDrop'))
  if (!files.length) {
    composerNote.value = notes.length ? { text: notes.join(' ') } : null
    return
  }
  let room = MAX_IMAGES - attached.value.length
  for (const file of files) {
    const route = routeUpload(file)
    if (route === 'dir') {} // folders were noted above, once for the whole drop
    else if (route === 'heic' || route === 'svg') notes.push(t(route === 'heic' ? 'chat.imageHeic' : 'chat.imageSvg'))
    else if (!uploadAllowed.value) notes.push(sessionRemote.value ? t('chat.remoteNoAttach') : t('chat.sfNotAllowed'))
    else if (route === 'image' && visionOn.value) {
      if (room <= 0) notes.push(t('chat.imageMax', { n: MAX_IMAGES }))
      else {
        room--
        startImage(file)
      }
    } else {
      // 图片开关关着时，非 SVG/HEIC 的图片与其它文件一样按共享文件发送（ADR 0143，票 11 定稿）
      if (route === 'image') notes.push(t('chat.imageAsFile'))
      startShared(file)
    }
  }
  composerNote.value = notes.length ? { text: [...new Set(notes)].join(' ') } : null
}

// -- file references（旧草稿兼容，票 11 / ux-review M4）----------------------------------
// 非图片不再新插入 `[文件 path]` 引用（一律上传为共享文件）；但旧草稿里已有的
// 引用保留解析、显示与发送兼容（走原 file refs 路径），/api/files 接口保留。
const fileRefs = computed(() => parseFileRefs(draft.value)) // what the chip strip shows

function removeRefChip(i) {
  draft.value = removeFileRef(draft.value, i) // the watch on `draft` saves the new text
}

// 「上传图片或文件」（票 11）：文件选择器不再限制类型，可多选；分流在 addFiles。
function pickImages() {
  menu.value = ''
  filePicker.value?.click()
}
function onPicked(e) {
  const files = [...(e.target.files || [])]
  e.target.value = '' // picking the same file again still fires
  addFiles(files)
}

// A paste with text is a text paste: Word and Excel put a picture of the
// copied cells on the clipboard too. Only a paste with no text adds images.
function onPaste(e) {
  const dt = e.clipboardData
  if (!dt || (dt.getData('text/plain') || '').trim()) return
  let files = [...(dt.files || [])]
  if (!files.length) files = [...(dt.items || [])].filter((i) => i.kind === 'file').map((i) => i.getAsFile()).filter(Boolean)
  if (!files.length) return
  e.preventDefault()
  addFiles(files)
}

// Files dragged onto the composer; text dragged within the page is left alone.
const dragsFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files')
function onDragEnter(e) {
  if (!dragsFiles(e)) return
  e.preventDefault()
  dragDepth++
  dropping.value = true
}
function onDragOver(e) {
  if (!dragsFiles(e)) return
  e.preventDefault()
  e.dataTransfer.dropEffect = 'copy'
}
function onDragLeave(e) {
  if (!dragsFiles(e)) return
  if (--dragDepth <= 0) {
    dragDepth = 0
    dropping.value = false
  }
}
function onDrop(e) {
  if (!dragsFiles(e)) return
  e.preventDefault()
  dragDepth = 0
  dropping.value = false
  // A folder arrives as a directory entry rather than a File (spec 0103): note which
  // items are folders so addFiles can refuse them. Without entries to inspect the drop
  // degrades gracefully to the plain file list, as before.
  const dirs = []
  try {
    for (const item of [...(e.dataTransfer.items || [])]) {
      if (item.kind !== 'file') continue
      const entry = typeof item.webkitGetAsEntry === 'function' ? item.webkitGetAsEntry() : null
      if (entry?.isDirectory) dirs.push(String(entry.name || ''))
    }
  } catch {} // entries unreadable here: fall back to dataTransfer.files alone
  const files = [...e.dataTransfer.files]
  // The desktop window hands over full local paths a moment later (spec 0103):
  // wait for them and reference the originals; a browser tab has none and uploads.
  if (document.documentElement.hasAttribute('data-desktop')) awaitDesktopDrop(files, dirs)
  else addFiles(files, dirs)
}

// -- desktop drop paths (spec 0103) ---------------------------------------------------
// The desktop window re-dispatches a drop as `pywebviewDrop` with the files' full
// local paths. While the round trip runs (fast, but not the same tick) the drop waits;
// if no paths come — an older window program, or an engine without the bridge — the
// drop falls back to the browser's own behaviour: upload like a browser tab does.
let desktopDrop = null
const DESKTOP_DROP_WAIT = 500 // ms: the Python round trip is local; generous without feeling laggy

function awaitDesktopDrop(files, dirs) {
  if (desktopDrop) clearTimeout(desktopDrop.timer) // a new drop supersedes the one still waiting
  desktopDrop = { files, dirs }
  desktopDrop.timer = setTimeout(finishDesktopDrop, DESKTOP_DROP_WAIT)
}

function onDesktopPaths(e) {
  if (!desktopDrop) return
  const paths = [...(e.detail?.paths || [])].map((p) => String(p || '')).filter(Boolean)
  finishDesktopDrop(paths)
}

function finishDesktopDrop(paths) {
  const wait = desktopDrop
  if (!wait) return
  clearTimeout(wait.timer)
  desktopDrop = null
  if (!paths || !paths.length) { addFiles(wait.files, wait.dirs); return }
  addRefPaths(paths, wait.files)
}

/** 票 11（ux-review M4，已钉）：桌面版拖入与浏览器一致——非图片也上传为共享文件
 *  （超过上限 413 明示、不静默复制，不再用本机路径引用）；图片仍作为附件上传
 *  （发送闸门另有 vision 提示）；读不到内容的文件明示失败，不静默复制。 */
function addRefPaths(paths, files) {
  if (!session.value) return
  const notes = []
  let room = MAX_IMAGES - attached.value.length
  for (const path of paths) {
    const kind = classifyPath(path)
    if (kind === 'heic') notes.push(t('chat.imageHeic'))
    else if (kind === 'svg') notes.push(t('chat.imageSvg'))
    else if (!uploadAllowed.value) notes.push(sessionRemote.value ? t('chat.remoteNoAttach') : t('chat.sfNotAllowed'))
    else if (kind === 'image' && visionOn.value) {
      if (room <= 0) { notes.push(t('chat.imageMax', { n: MAX_IMAGES })); continue }
      const file = files.find((f) => f && f.name === path.split(/[\\/]/).pop())
      if (file) {
        room--
        startImage(file) // the picture as pixels: an upload, a path tells the model nothing it can look at
      } else notes.push(t('chat.sfUnreadable', { name: path.split(/[\\/]/).pop() }))
    } else {
      const file = files.find((f) => f && f.name === path.split(/[\\/]/).pop())
      if (file) {
        if (kind === 'image') notes.push(t('chat.imageAsFile'))
        startShared(file)
      } else notes.push(t('chat.sfUnreadable', { name: path.split(/[\\/]/).pop() }))
    }
  }
  composerNote.value = notes.length ? { text: [...new Set(notes)].join(' ') } : null
}
// A file dropped beside the composer must not make the page (or the desktop
// window) navigate to it.
function guardFileDrop(e) {
  if (!dragsFiles(e) || e.defaultPrevented) return
  e.preventDefault()
  if (e.type === 'dragover') e.dataTransfer.dropEffect = 'none'
}

// "Turn on" in the note: the session's image switch. It changes the next
// turn's prompt (the images section and view_image), so like any such switch
// in the settings dialog it is saved only after the cache-reset warning
// (ADR 0032); cancelling leaves the note as it was. Shown when a message
// carrying images is sent with the switch off (below).
const visionWarn = ref(false)
function enableVision() {
  visionWarn.value = true
}
// The warning's confirm: save the switch.
async function confirmEnableVision() {
  saving.value = true
  try {
    await api.put('/sessions/' + props.id, { vision: true })
    session.value.options = { ...session.value.options, vision: true }
    composerNote.value = null
    error.value = ''
  } catch (e) {
    composerNote.value = { text: e.message }
    return
  } finally {
    saving.value = false
    visionWarn.value = false
  }
}

// -- 语音输入（ADR 0060） ---------------------------------------------------------
// 在输入框里长按空格说话、松开结束，录音交给服务端识别，文字插回录音前的光标处；
// 录音不发给模型，也不保存。没有停留的语音模式：语音框只在打开麦克风、录音和识别的
// 这几秒盖在输入框上。
const micBlocked = micUnavailable() // '' 能用；'insecure'（局域网 http）或 'unsupported'
// 局域网 http 打开时，＋ 菜单「语音输入」弹出引导框，教人开启把这个地址设为可信的浏览器开关；
// micGuide 为 null 表示这个浏览器没有可用的开关（Firefox、Safari），框里只请人改用 Chrome 或 Edge。
const panelOrigin = location.origin // 要填进浏览器开关的面板地址，如 http://192.168.1.5:8731
const micGuide = micBlocked === 'insecure' ? insecureOriginGuide(navigator.userAgent, panelOrigin) : null
const voiceGuideOpen = ref(false)
const guideCopied = ref('') // 刚复制的是哪个地址，按钮上显示「已复制」
async function copyGuideText(text) {
  if (await copyText(text)) {
    guideCopied.value = text
    setTimeout(() => { if (guideCopied.value === text) guideCopied.value = '' }, 2000)
  }
}
const asrStatus = ref(null) // GET /meta 的 asr：识别模型的状态
// phase：'' 没在录；'starting' 打开麦克风；'recording' 录音中；'recognizing' 识别中；
// 'blocked' 录不了，message 写原因，松开空格后改成输入框上方的提示
const voice = reactive({ phase: '', seconds: 0, level: 0, message: '' })
let recorder = null
let voiceTimer = null
let voiceCaret = null // 录音前输入框的 { value, start, end }，识别出的文字插回这里
let releasedEarly = false // 麦克风还没打开就松开了
let asrPoll = null // 下载中时刷新输入框上方的状态说明
const editorPlaceholder = computed(() => {
  if (dropping.value) return t('chat.imageDrop')
  const base = busy.value
    ? t(waiting.value.length >= 2 ? 'chat.placeholderBusyMerged' : 'chat.placeholderBusy')
    : t('chat.placeholder')
  return micBlocked || !props.id ? base : base + t('chat.voiceHint')
})

async function loadAsr() {
  try {
    asrStatus.value = (await api.get('/meta')).asr || null
  } catch {}
  return asrStatus.value
}
const asrPct = (s) => (s && s.total ? Math.floor((s.downloaded * 100) / s.total) : 0)
// 识别模型现在的状态，一句话；就绪时为 voiceReady。
function asrText(s) {
  if (!s) return ''
  if (!s.runtime) return t('chat.voiceNoRuntime', { cmd: s.install })
  if (s.state === 'downloading') return t('chat.voiceDownloading', { pct: asrPct(s) })
  if (s.state === 'failed') return t('chat.voiceFailed', { error: s.error })
  if (s.state === 'missing') return t('chat.voiceMissing', { cmd: s.download })
  return t('chat.voiceReady')
}
// 录不了的原因；'' 表示能录。
function voiceBlockReason() {
  if (micBlocked) return t('chat.voice_' + micBlocked)
  const s = asrStatus.value
  if (s && (!s.runtime || s.state !== 'ready')) return asrText(s)
  return ''
}

const spaceHold = new SpaceHold({
  enabled: () => !micBlocked && !!session.value && !voice.phase,
  onHold: (before) => startVoice(before),
  onRelease: () => finishVoice(),
})
function onEditorKeyUp(e) {
  spaceHold.keyup(e)
}
// 松开空格时焦点可能已不在输入框上（比如点了别处），整个页面的 keyup 也交过去。
function onDocKeyUp(e) {
  if (spaceHold.holding) spaceHold.keyup(e)
}
function onWindowBlur() {
  spaceHold.blur()
}
function focusEditor(caret) {
  nextTick(() => {
    const el = editor.value
    if (!el) return
    el.focus()
    if (caret != null) el.setSelectionRange(caret, caret)
  })
}

// 按满 500ms：撤掉按下时插入的那个空格，打开麦克风开始录。
async function startVoice(before) {
  draft.value = before.value
  voiceCaret = before
  nextTick(() => editor.value?.setSelectionRange(before.start, before.end))
  Object.assign(voice, { phase: 'starting', seconds: 0, level: 0, message: '' })
  releasedEarly = false
  api.post('/asr/warm').catch(() => {}) // 把识别器的加载藏在说话的这几秒里
  await loadAsr()
  const reason = voiceBlockReason()
  if (reason) {
    if (releasedEarly) blockedNote(reason)
    else Object.assign(voice, { phase: 'blocked', message: reason })
    return
  }
  if (releasedEarly) {
    voice.phase = ''
    return
  }
  const rec = new Recorder({ onLevel: (v) => (voice.level = v) })
  try {
    await rec.start()
  } catch (e) {
    rec.close()
    const name = e?.name || ''
    const why = name === 'NotAllowedError' || name === 'SecurityError' ? t('chat.voiceDenied')
      : name === 'NotFoundError' ? t('chat.voiceNoDevice') : t('chat.voiceMicError', { error: e?.message || String(e) })
    if (releasedEarly) blockedNote(why)
    else Object.assign(voice, { phase: 'blocked', message: why })
    return
  }
  if (releasedEarly || voice.phase !== 'starting') { // 第一次用时浏览器弹权限框，人多半已经松开了
    rec.close()
    voice.phase = ''
    focusEditor()
    return
  }
  recorder = rec
  voice.phase = 'recording'
  voiceTimer = setInterval(() => {
    voice.seconds = recorder ? recorder.seconds() : 0
    if (voice.seconds >= MAX_SECONDS) spaceHold.forceRelease() // 到 30 秒自动停止，等同松开
  }, 100)
}
function blockedNote(reason) {
  voice.phase = ''
  voice.message = ''
  const s = asrStatus.value
  composerNote.value = { text: reason, voiceRetry: !!s && s.runtime && (s.state === 'failed' || s.state === 'missing') }
  focusEditor()
}
// 松开空格（或到点、窗口失焦）：结束录音，交给识别。
async function finishVoice() {
  if (voice.phase === 'blocked') {
    blockedNote(voice.message)
    return
  }
  if (voice.phase === 'starting') {
    releasedEarly = true
    return
  }
  if (voice.phase !== 'recording' || !recorder) return
  clearInterval(voiceTimer)
  voiceTimer = null
  const rec = recorder
  recorder = null
  const { wav, seconds } = rec.stop()
  if (seconds < MIN_SECONDS) { // 误触
    voice.phase = ''
    focusEditor()
    return
  }
  voice.phase = 'recognizing'
  let caret = null
  try {
    const r = await uploadFile('/api/asr', wav, 'voice.wav')
    const text = (r.text || '').trim()
    if (text) caret = placeRecognized(text)
    else composerNote.value = { text: t('chat.voiceNothing') }
  } catch (e) {
    composerNote.value = { text: t('chat.voiceAsrError', { error: e.message }) }
  } finally {
    voice.phase = ''
    focusEditor(caret)
  }
}
// 识别出的文字插到录音前的光标处（有选中时替换选中）；输入框的文字已经变了（切过会话）就接在末尾。
function placeRecognized(text) {
  const cur = draft.value
  const at = voiceCaret && voiceCaret.value === cur ? voiceCaret : { start: cur.length, end: cur.length }
  const { value, caret } = insertAt(cur, at.start, at.end, text)
  draft.value = value
  voiceCaret = null
  return caret
}

// ＋ 菜单「语音输入」：告诉人怎么用、识别模型的状态，并把焦点放回输入框。
async function showVoiceHelp() {
  menu.value = ''
  if (micBlocked === 'insecure') {
    voiceGuideOpen.value = true
    return
  }
  focusEditor()
  await loadAsr()
  showVoiceNote()
}
function showVoiceNote() {
  const s = asrStatus.value
  const head = t('chat.voiceHelp', { max: MAX_SECONDS })
  composerNote.value = { text: head + ' ' + asrText(s), voice: true,
    voiceRetry: !!s && s.runtime && (s.state === 'failed' || s.state === 'missing') }
  clearTimeout(asrPoll)
  if (s?.state === 'downloading') {
    asrPoll = setTimeout(async () => {
      if (!composerNote.value?.voice) return
      await loadAsr()
      if (composerNote.value?.voice) showVoiceNote()
    }, 2000)
  }
}
async function retryAsrDownload() {
  try {
    const r = await api.post('/asr/download')
    asrStatus.value = r.asr || asrStatus.value
  } catch (e) {
    composerNote.value = { text: e.message }
    return
  }
  showVoiceNote()
}

watch([draft, doneKey, sfDoneKey], () => saveDraft(props.id || '', draft.value, doneImages(), sharedDone.value)) // every keystroke lands in storage
let activeSid = '' // the session the editor's text belongs to, for saving on switch

async function loadSession() {
  if (!props.id) return
  const v = titleVersion // a load started before a rename is stale: drop it, or it would reset the title
  try {
    const fresh = await api.get('/sessions/' + props.id)
    if (v === titleVersion) session.value = fresh
  } catch (e) {
    session.value = null
    error.value = e.message
    if (lastRemembered() === props.id) { // the remembered session is gone; stop pointing at it
      forgetSession(props.id)
      error.value = ''
      location.replace('#/chat')
    }
  }
}

// Statuses and counters live on the task rows. While the trace is being replayed
// they are not read at all (once at the end); live, at most one read is in
// flight and a burst of events adds one more (ADR 0048).
const reloadSession = singleFlight(loadSession)

// Streamed text is gathered and written into `live` at most every 100 ms
// (ADR 0048): every write re-parses the whole reply as Markdown, replaces its
// HTML and lays the page out again, and tokens arrive dozens a second.
const LIVE_FLUSH_MS = 100
const pendingLive = new Map() // task id -> { content, reasoning } not on screen yet
let liveTimer = null
function flushLive() {
  liveTimer = null
  for (const [id, add] of pendingLive) {
    const cur = live[id] || (live[id] = { content: '', reasoning: '' })
    if (add.content) cur.content += add.content
    if (add.reasoning) cur.reasoning += add.reasoning
  }
  pendingLive.clear()
  if (!loadingHistory.value) stickToBottom()
}
function dropLive(taskId) {
  pendingLive.delete(taskId)
  delete live[taskId]
}

// -- 文件改动提醒 ----------------------------------------------------------------
// 会话中途每出现一次文件改动（创建/修改/删除）就加一，改动抽屉收起的展开按钮据此
// 闪 3 下。工具结果事件里没有参数，所以 shell 命令的调用先按 id 记下来；回放历史
// 期间（loadingHistory）不闪。
const changesFlash = ref(0)
const pendingCalls = new Map() // 工具调用 id → 调用本身

function onEvent(ev) {
  if (ev.type === 'activity') { // what hangs on this conversation changed (ADR 0034)
    loadActivity()
    return
  }
  if (ev.type === 'delta') {
    if (ev.data.kind === 'reset') dropLive(ev.task_id)
    else {
      const add = pendingLive.get(ev.task_id) || { content: '', reasoning: '' }
      add[ev.data.kind] += ev.data.text
      pendingLive.set(ev.task_id, add)
      liveTimer ||= setTimeout(flushLive, LIVE_FLUSH_MS)
    }
    return // the flush keeps the view at the bottom
  }
  if (ev.type === 'llm_call') {
    dropLive(ev.task_id) // the call's full text arrives with it
    for (const c of ev.data.tool_calls || []) pendingCalls.set(c.id, c)
  }
  if (ev.type === 'tool_result') {
    const call = pendingCalls.get(ev.data.id)
    pendingCalls.delete(ev.data.id)
    if (!loadingHistory.value && touchesFiles(ev.data, call)) changesFlash.value++
  }
  if (ev.type === 'shared_files' && session.value && Array.isArray(session.value.tasks)) {
    // 定稿识别晚于终态 status 到达（decision-log §11 ③）：直接写进对应轮次。
    session.value.tasks = applySharedFilesToTasks(session.value.tasks, ev.task_id, ev.data?.files)
  }
  events.value.push(ev)
  triggerRef(events)
  if (ev.type !== 'tool_result' && !loadingHistory.value) reloadSession()
  if (!loadingHistory.value) stickToBottom() // while loading, the content is hidden anyway
}

async function open() {
  stopStream()
  stopTeamStream()
  stopMemberContext()
  closeTeamTrace()
  teamLive.value = emptyTeamStreamState()
  teamMembers.value = []
  teamError.value = ''
  saveCurrentScroll() // the outgoing session's position, before it is dropped
  saveDraft(activeSid, draft.value, doneImages(), sharedDone.value) // the outgoing session's unsent text, images and shared files
  activeSid = props.id || ''
  composerNote.value = null
  pendingRestore.value = ''
  pendingBottom.value = ''
  events.value = []
  turnCache.clear()
  for (const k of Object.keys(live)) delete live[k]
  session.value = null
  activityOpen.value = false
  activityCount.value = 0
  loadingHistory.value = !!props.id // hidden behind the loading note until the trace is replayed
  pinned.value = null
  dismissed.value = null
  loadChoices() // cooling states and the global default may have changed
  if (!props.id) {
    const remembered = lastRemembered()
    if (remembered) {
      restoreNext = true
      location.replace('#/chat/' + remembered) // back on the tab: reopen the last session
    }
    draft.value = savedDraft('').text // the empty state has a draft of its own
    setAttached([])
    setShared([])
    return
  }
  const saved = savedDraft(props.id) // this session's unsent text, images and shared files, if any
  draft.value = saved.text
  setAttached(saved.images)
  setShared(saved.shared)
  rememberSession(props.id)
  if (unreadDone.value.has(props.id)) { // opened: it has been read now
    unreadDone.value.delete(props.id)
    unreadDoneAt.delete(props.id)
    saveUnreadDone()
  }
  if (restoreNext) { // returning to the tab: back to the saved reading position
    pendingRestore.value = props.id
    restoreNext = false
  } else { // clicked a session in the list: show the latest content
    pendingBottom.value = props.id
  }
  await loadSession()
  if (session.value && folded.value.has(session.value.cwd)) toggleFold(session.value.cwd) // keep the open session visible
  if (tuneAfterOpen) { // "Settings" from the list's menu on a session that was not open (ADR 0056)
    if (session.value && tuneAfterOpen === props.id) openTuning()
    tuneAfterOpen = ''
  }
  if (session.value) {
    if (isTeam.value) { // 群时间线走 team-stream，不跟单聊的 trace
      loadingHistory.value = false
      loadTeamMembers()
      startTeamStream(props.id)
    } else {
      startStream(props.id)
      // 成员子会话（ADR 0123）：拉所属群的上下文，与自己的轮次合并显示
      if (session.value.team?.id) startMemberContext(session.value.team.id)
    }
    loadActivity()
  } else loadingHistory.value = false // nothing to load: show the empty state
}
watch(() => props.id, open)

function stickToBottom(force = false) {
  const el = scroller.value
  if (!el) return
  if (force || el.scrollHeight - el.scrollTop - el.clientHeight < 160) nextTick(() => (el.scrollTop = el.scrollHeight))
}

// -- the pinned card ------------------------------------------------------------
// A user message that has scrolled out of sight is docked as a card at the top;
// clicking jumps back to it, and the card then offers the next one above. The
// × on the right dismisses it for the pointed-at message only — scrolling to
// another message re-opens the card with the same dock animation. The card
// itself stays mounted while scrolling; only its text rolls
// over (direction-aware) when the pointed-at message changes.
const pinned = ref(null) // { id, text } of the latest hidden user message
const dismissed = ref(null) // id of the message the card was closed for; only this one stays hidden
const rollDir = ref('next') // 'next' = pointing at a later message, 'prev' = earlier
const pinTextEl = ref(null)

function updatePinned() {
  const el = scroller.value
  if (!el) {
    pinned.value = null
    return
  }
  // A user message counts as scrolled out once its START is above the top edge:
  // the reader can no longer see where it begins, even if its tail is on screen.
  const top = el.getBoundingClientRect().top + 4
  let last = null
  for (const b of el.querySelectorAll('.turn .bubble.user')) {
    if (b.getBoundingClientRect().top < top) last = b
    else break // messages whose start is out of sight are always a prefix of the list
  }
  const turn = last && turns.value.find((x) => x.task.id === last.closest('.turn')?.dataset.task)
  const line = turn && (turnText(turn.task) || '').trim().split('\n')[0]
  if (!turn || !line) {
    pinned.value = null
    return
  }
  const prev = pinned.value
  if (prev?.id === turn.task.id) return // no churn while scrolling within one message
  if (dismissed.value === turn.task.id) { pinned.value = null; return } // closed for this one: stay hidden
  dismissed.value = null // the card re-opens once it points at a different message
  if (prev) {
    const idx = (id) => turns.value.findIndex((x) => x.task.id === id)
    rollDir.value = idx(turn.task.id) > idx(prev.id) ? 'next' : 'prev'
  }
  pinned.value = { id: turn.task.id, text: line.slice(0, 120) }
}

// One line, never two: CSS can only ellipsize the END, but the reader wants
// both ends of the message. After the new text mounts, binary-search the
// longest head+tail pair that fits the measured width around a middle '…'.
function fitPinnedText() {
  const el = pinTextEl.value
  const full = pinned.value?.text || ''
  if (!el) return
  el.textContent = full
  if (el.scrollWidth <= el.clientWidth) return // fits as is
  const total = full.length
  let lo = 0, hi = total, best = ''
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    const head = full.slice(0, Math.ceil(mid / 2)).trimEnd()
    const tail = full.slice(total - Math.floor(mid / 2)).trimStart()
    const candidate = head + '……' + tail
    el.textContent = candidate
    if (el.scrollWidth <= el.clientWidth) { best = candidate; lo = mid + 1 }
    else hi = mid - 1
  }
  el.textContent = best || '……'
}
watch(() => pinned.value?.id, () => nextTick(fitPinnedText))

function jumpToPinned() {
  if (!pinned.value) return
  const turn = scroller.value
    ?.querySelector(`.turn[data-task="${CSS.escape(pinned.value.id)}"]`)
  if (!turn) return
  // land just below the pinned bar, whatever height it happens to be right now
  const bar = scroller.value.querySelector('.pin-bar')
  turn.style.scrollMarginTop = ((bar?.offsetHeight || 0) + 6) + 'px'
  turn.scrollIntoView({ behavior: 'smooth', block: 'start' }) // the scroll event re-picks the bar
}

function closePinned() {
  if (!pinned.value) return
  dismissed.value = pinned.value.id // hide for this message only; another one re-opens the card
  pinned.value = null
}

let scrollSaveTimer
function onScroll() {
  updatePinned()
  if (!props.id) return
  clearTimeout(scrollSaveTimer)
  scrollSaveTimer = setTimeout(() => saveScroll(props.id, scroller.value?.scrollTop || 0), 200)
}

let stopAll, tick
onMounted(() => {
  document.addEventListener('pointerdown', closeMenuOutside)
  document.addEventListener('scroll', onDocScrollReposition, true) // 胶囊弹层开着时跟随锚点
  window.addEventListener('resize', onDocScrollReposition)
  document.addEventListener('pointerdown', closeCtxOutside)
  document.addEventListener('keydown', onCtxKey)
  window.addEventListener('resize', fitPinnedText) // a refit keeps head and tail visible
  window.addEventListener('dragover', guardFileDrop)
  window.addEventListener('drop', guardFileDrop)
  window.addEventListener('pywebviewDrop', onDesktopPaths)
  document.addEventListener('keyup', onDocKeyUp)
  window.addEventListener('blur', onWindowBlur)
  loadList()
  loadChoices()
  loadGeneration()
  open()
  stopAll = listen('/stream', (ev) => {
    if (ev.type === 'status') {
      onGlobalStatus(ev)
      loadListSoon()
    }
  })
  tick = setInterval(() => (now.value = Date.now()), 1000)
})
onUnmounted(() => {
  document.removeEventListener('pointerdown', closeMenuOutside)
  document.removeEventListener('scroll', onDocScrollReposition, true)
  window.removeEventListener('resize', onDocScrollReposition)
  document.removeEventListener('pointerdown', closeCtxOutside)
  document.removeEventListener('keydown', onCtxKey)
  window.removeEventListener('resize', fitPinnedText)
  window.removeEventListener('dragover', guardFileDrop)
  window.removeEventListener('drop', guardFileDrop)
  window.removeEventListener('pywebviewDrop', onDesktopPaths)
  document.removeEventListener('keyup', onDocKeyUp)
  window.removeEventListener('blur', onWindowBlur)
  spaceHold.cancel()
  clearInterval(voiceTimer)
  clearTimeout(asrPoll)
  recorder?.close() // 录音中离开：关掉麦克风，录音丢弃
  recorder = null
  saveCurrentScroll()
  saveDraft(props.id || '', draft.value, doneImages(), sharedDone.value) // leaving the tab: text, images and shared files stay with the session
  setAttached([])
  setShared([])
  stopStream()
  stopTeamStream()
  stopMemberContext()
  closeTeamTrace()
  stopAll?.()
  clearInterval(tick)
  clearTimeout(listTimer)
  clearTimeout(cwdTimer)
  clearTimeout(scrollSaveTimer)
})

// Fold each turn's flat events into rows: a model call carries its tool calls,
// and each tool call is paired with the result that arrived for it.
// A session runs one turn at a time. Of its unfinished tasks the oldest is the
// turn in progress; the others are messages sent meanwhile, waiting their turn.
// They are listed above the editor, not in the conversation, until they start.
const waiting = computed(() => (session.value?.tasks || []).filter((task) => !FINAL.includes(task.status)).slice(1))
// The cache metric is session-wide: task rows already carry the per-turn totals,
// so summing them keeps it cumulative across turns without another endpoint.
const cacheHit = computed(() => {
  let prompt = 0
  let cached = 0
  for (const task of session.value?.tasks || []) {
    prompt += Number(task.prompt_tokens) || 0
    cached += Number(task.cached_tokens) || 0
  }
  return prompt > 0 ? { prompt, cached, rate: cached / prompt * 100 } : null
})
// A compaction in progress is not interrupted (ADR 0036): no cutting in meanwhile.
const compacting = computed(() => (session.value?.tasks || []).find((task) => !FINAL.includes(task.status))?.mode === 'compact')
// Each turn is rebuilt only when its events or its task row change; otherwise
// the same object comes back, ChatTurn's props stay equal and Vue skips it, so
// a long conversation costs little to re-render (ADR 0048).
const turnCache = new Map() // task id -> { task, taskKey, evKey, turn }
const turns = computed(() => {
  if (!session.value) return []
  const byTask = {}
  for (const ev of events.value) (byTask[ev.task_id] ||= []).push(ev)
  const held = new Set(waiting.value.map((task) => task.id))
  const shown = session.value.tasks.filter((task) => !held.has(task.id))
  const out = shown.map((task) => {
    const evs = byTask[task.id] || []
    const evKey = evs.length + ':' + (evs.length ? evs[evs.length - 1].id : '')
    const hit = turnCache.get(task.id)
    // A fresh session read brings new task objects with the same content:
    // compare the content only when the object is a new one.
    const taskKey = hit && hit.task === task ? hit.taskKey : JSON.stringify(task)
    if (hit && hit.evKey === evKey && hit.taskKey === taskKey) {
      hit.task = task
      return hit.turn
    }
    const turn = { task, rows: buildRows(evs), running: !FINAL.includes(task.status) }
    turnCache.set(task.id, { task, taskKey, evKey, turn })
    return turn
  })
  if (turnCache.size > out.length) {
    const ids = new Set(shown.map((task) => task.id))
    for (const id of turnCache.keys()) if (!ids.has(id)) turnCache.delete(id)
  }
  return out
})
// 成员详情的时间线（ADR 0123）：所属群上下文 + 自己轮次，按时间合并。
const memberTimelineView = computed(() => memberTimeline(
  turns.value, memberCtxRows.value, teamMembers.value, { general: t('chat.teamGeneral') }))
const memberLoading = computed(() => loadingHistory.value || memberCtxLoading.value)
// 群容器自己不跑轮：它的停止按钮跟着成员轮状态亮，composer 的排队字样照旧只看普通会话。
const busy = computed(() => turns.value.some((turn) => turn.running))
// Re-evaluate the pinned pill whenever the rendered turns change, and settle
// the scroll position once this session's rows are on screen (they may still
// be streaming in, so keep trying across frames until the target is reached).
// Settling waits for the stored trace to finish replaying: the content is
// hidden while it loads, and a position saved on the full history must be
// applied to the full history, not to the half-loaded scroll height.
watch(() => (loadingHistory.value ? null : turns.value), () => nextTick(() => {
  if (loadingHistory.value) return // content still hidden: nothing to settle yet
  const sid = props.id
  if (sid && turns.value.length && (pendingRestore.value === sid || pendingBottom.value === sid)) {
    const el = scroller.value
    if (pendingRestore.value === sid) { // back to the saved reading position
      const target = savedScroll(sid)
      let tries = 0
      const attempt = () => {
        if (props.id !== sid || pendingRestore.value !== sid || !el) return // moved on
        el.scrollTop = target
        if (el.scrollTop + 4 < target && ++tries < 60) requestAnimationFrame(attempt)
        else {
          pendingRestore.value = ''
          updatePinned()
        }
      }
      attempt()
      return
    }
    // to the bottom: keep pushing down while rows stream in, until the height settles
    let lastHeight = -1
    let tries = 0
    const toBottom = () => {
      if (props.id !== sid || pendingBottom.value !== sid || !el) return // moved on
      el.scrollTop = el.scrollHeight
      if (el.scrollHeight === lastHeight || ++tries > 60) {
        pendingBottom.value = ''
        updatePinned()
      } else {
        lastHeight = el.scrollHeight
        requestAnimationFrame(toBottom)
      }
    }
    toBottom()
    return
  }
  updatePinned()
}))
// How full the model's context is: taken from the latest turn that has made a model call.
const context = computed(() => {
  const task = [...(session.value?.tasks || [])].reverse().find((x) => x.context_window)
  return task ? { tokens: task.context_tokens, window: task.context_window, pct: Math.min(100, (task.context_tokens / task.context_window) * 100) } : null
})
// 上下文块的完整提示（≤420px 只留进度条时 title 仍带完整用量，UI 规范 §8.5）
const contextTitle = computed(() => (context.value
  ? `${t('detail.context')} ${fmtContext(context.value.tokens, context.value.window)}` : t('detail.context')))

// "/compact [instructions]" typed as a message asks for a compaction instead of a turn of talk.
const COMPACT = /^\/compact(\s+([\s\S]*))?$/

// What keeps a message with images from being sent, as a note above the
// editor, or '' (ADR 0053). The model checks come later, as a dialog.
function imageNote(text, images) {
  if (images.some((a) => a.status === 'shrinking' || a.status === 'uploading')) return t('chat.imageUploading')
  if (images.some((a) => a.status === 'error')) return t('chat.imageFailed')
  if (!text) return t('chat.imageNeedsText')
  if (COMPACT.test(text)) return t('chat.imageCompact')
  return ''
}

// A message sent while a turn is going is accepted and waits behind it (ADR 0013).
// So is a compaction: it replaces the model-side history by a progress summary.
// The images in the composer go with the message; when it fails, the text and
// the images stay in the composer.
async function send(text = draft.value.trim()) {
  if (voice.phase) return // 录音、识别期间不发
  const images = attached.value
  const sfs = sharedDone.value // 发送用的共享文件：error 胶囊不随消息发出（ux-review H2）
  if (!text && !images.length && !sfs.length) return
  if (sessionRemote.value && fileRefs.value.length) {
    // 远程 A2A Agent 只收文字：旧草稿里的 [文件 path] 引用标红并拦下发送（spec 0149 §4）
    composerNote.value = { text: t('chat.remoteRefBlocked') }
    return
  }
  if (isTeam.value && images.length) {
    composerNote.value = { text: t('chat.teamImagesHint') }
    return // 群时间线这版只存文字，不把图片悄悄丢掉
  }
  if (images.length) {
    const note = imageNote(text, images)
    if (note) {
      composerNote.value = { text: note }
      return
    }
    if (!visionOn.value) {
      composerNote.value = { text: t('chat.imageOff'), enable: true }
      return
    }
  }
  // 共享文件闸门（ux-review H2，已钉）：上传中拦发送；有 error 胶囊拦发送并提示
  // 点 × 移除（不提供「继续发不含失败文件」分支，服务端对不存在路径仍 400/404 兑底）；
  // 带文件必须有文字；/compact 不能带文件。
  const sfBlock = sfSendBlock(shared.value, text, COMPACT.test(text))
  if (sfBlock === 'uploading') {
    composerNote.value = { text: t('chat.sfUploading') }
    return
  }
  if (typeof sfBlock === 'number') {
    composerNote.value = { text: t('chat.sfFailed', { n: sfBlock }) }
    return
  }
  if (sfBlock === 'needText') {
    composerNote.value = { text: t('chat.sfNeedsText') }
    return
  }
  if (sfBlock === 'compact') {
    composerNote.value = { text: t('chat.sfCompact') }
    return
  }
  await loadChoices()
  const blocked = checkPinned() || (images.length ? checkVision() : '')
  if (blocked) {
    pinnedBlock.value = blocked
    return
  }
  draft.value = ''
  attached.value = []
  shared.value = []
  try {
    const command = COMPACT.exec(text)
    let sent
    if (command && sessionRemote.value) {
      // 远程 A2A Agent 只收文字，/compact 在本地拦下（spec 0149 §4/§5）
      draft.value = text
      error.value = t('chat.remoteNoCompact')
      return
    }
    if (command) sent = await api.post(`/sessions/${props.id}/compact`, { instructions: (command[2] || '').trim() })
    else {
      const body = { text }
      if (images.length) body.attachments = images.map((a) => a.id)
      if (sfs.length) body.shared_files = sfPaths(sfs)
      sent = await api.post(`/sessions/${props.id}/messages`, body)
    }
    rememberClientTask(sent.task_id, props.id)
    reconcileClientTask(sent.task_id, props.id)
    for (const a of images) dropItem(a)
    composerNote.value = null
    // 群时间线的新行由 team-stream 推来，不用轮询刷新
    if (!isTeam.value) await loadSession()
    stickToBottom(true)
    error.value = ''
  } catch (e) {
    draft.value = text
    attached.value = [...images, ...attached.value]
    shared.value = [...sfs, ...shared.value] // 发送失败：文字与胶囊都保留（同图片）
    error.value = e.message
  }
}
function onKey(e) {
  if (spaceHold.keydown(e, editor.value)) return // 长按空格录音（ADR 0060）
  if (voice.phase) { // 录音、识别期间输入框不收键，Enter 也不发送
    e.preventDefault()
    return
  }
  if (agentOpen.value && !e.isComposing && takeAgentKey(e)) return
  if (completionOpen.value && !e.isComposing && takeCompletionKey(e)) return
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}
// Stops the turn in progress only; messages waiting behind it then go ahead.
// In a team the stop button stops the whole group: running member turns are
// cancelled, queued ones removed and relay jobs cleared (票 06).
async function stop() {
  try {
    if (isTeam.value) {
      await api.post(`/sessions/${props.id}/team-stop`)
    } else {
      for (const turn of turns.value) if (turn.running) await api.post(`/tasks/${turn.task.id}/cancel`)
    }
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
  if (!isTeam.value) loadSession()
}
// 群消息的撤回与插话走群端点：撤回只留时间线行、不再派后续成员；插话沿用
// ADR 0036 停当前成员轮并把这条消息挪到队首（压缩中服务端会拒绝）。
async function withdrawTeam(item) {
  try {
    const res = await api.post(`/sessions/${props.id}/team-messages/${item.id}/withdraw`)
    // 不等 SSE：按响应的被删行 id 立即从时间线与排队列表移除（ADR 0129）
    const gone = Array.isArray(res?.deleted_ids) && res.deleted_ids.length
      ? res.deleted_ids : [item.id]
    let next = teamLive.value
    for (const id of gone) {
      next = teamStreamApply(next, { type: 'team_message', data: { id, deleted: true } })
    }
    teamLive.value = next
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}
async function interjectTeam(item) {
  try {
    await api.post(`/sessions/${props.id}/team-messages/${item.id}/interject`)
    error.value = ''
  } catch (e) {
    error.value = e.message // 例如压缩进行中
  }
}
// Let a waiting message cut in (ADR 0036): the turn in progress is stopped and
// this message starts next; the other waiting messages stay in line.
async function interject(task) {
  try {
    await api.post(`/tasks/${task.id}/interrupt`)
    error.value = ''
  } catch (e) {
    error.value = e.message // a compaction started in the meantime
  }
  loadSession()
}
// Take a waiting message back: it is removed, and its text returns to an empty
// editor. Its images come back into the composer too (ADR 0053), up to the
// five a message may carry; one whose file is gone stays out.
async function withdraw(task) {
  try {
    await api.del('/tasks/' + task.id)
    if (!draft.value.trim()) draft.value = turnText(task)
    const held = new Set(attached.value.map((a) => a.id))
    for (const im of taskImages(task)) {
      if (im.missing || held.has(im.id) || attached.value.length >= MAX_IMAGES) continue
      held.add(im.id)
      attached.value.push(storedItem(im))
    }
    error.value = ''
  } catch (e) {
    error.value = e.message // it started in the meantime
  }
  loadSession()
}
// The info dialog: facts about the open session, fetched when it is opened.
const info = ref(null)
// The prompt preview in the info dialog (ADR 0033): what the next turn of this
// conversation gets, in sections that fold. Nothing is a variable here: the
// working directory and the switches are the conversation's own.
const infoSections = computed(() => {
  const i = info.value
  if (!i || !i.system_prompt) return []
  return [
    { key: 'system', title: t('tasks.previewSystem'), blocks: [{ text: i.system_prompt }] },
    { key: 'tools', title: t('tasks.previewTools'), blocks: [{ text: i.tool_definitions || '' }] },
  ]
})
const infoCopied = ref(false)
async function copyInfoPrompt() {
  if (await copyText(promptSectionsText(infoSections.value))) {
    infoCopied.value = true
    setTimeout(() => (infoCopied.value = false), 2000)
  }
}
const toolBreakdown = computed(() =>
  Object.entries(info.value?.tool_calls_by_name || {}).map(([name, n]) => `${name} × ${n}`).join(', '))
async function showInfo() {
  info.value = { loading: true }
  try {
    info.value = await api.get(`/sessions/${props.id}/info`)
  } catch (e) {
    info.value = null
    error.value = e.message
  }
}
async function rename() {
  const title = titleDraft.value.trim()
  if (title === (session.value.title || '')) return
  try {
    await api.put('/sessions/' + props.id, { title })
    titleVersion++
    session.value.title = title
    loadList()
  } catch (err) {
    error.value = err.message
    tuning.value = false // the error line is behind the dialog
  }
}
// -- the emoji marker -------------------------------------------------------------
// An emoji the user picks for a session: shown in the list in front of the turn
// count, chosen from a picker panel that opens from the session settings dialog
// or from the list's right-click menu. The picker shares one panel: `ctx` holds
// which session it is for and where it opens, and `mode` switches between the
// menu (mark / delete) and the emoji grid.
const MARKER_EMOJIS = [
  '📌', '🔖', '⭐', '✅', '🔥', '🚀', '💡', '🎯',
  '🧪', '🔬', '🐛', '⚠️', '⏳', '🧩', '🛠️', '📚',
  '🎨', '🌱', '☀️', '🌙', '🍀', '🎁', '🧠', '❤️',
  '📈', '📉', '🗂️', '🔒', '❓', '🚧', '🌊', '🏁',
]
const ctx = ref(null) // { sid, x, y, mode: 'menu' | 'marker' | 'flag' } while the panel is open

function openCtxMenu(e, s) {
  ctx.value = { sid: s.id, x: e.clientX, y: e.clientY, mode: 'menu' }
}
function openMarkerPicker(sid, e) {
  // anchored above the triggering control when one is given, else at the pointer
  const r = e?.currentTarget?.getBoundingClientRect()
  const x = r ? r.left : ctx.value?.x || 0
  const y = r ? r.top : ctx.value?.y || 0
  if (ctx.value?.sid === sid) ctx.value.mode = 'marker'
  else ctx.value = { sid, x, y, mode: 'marker' }
}
function closeCtx() {
  ctx.value = null
}
function markerOf(sid) {
  if (session.value?.id === sid) return session.value.marker || ''
  return list.value.items.find((x) => x.id === sid)?.marker || ''
}
function closeCtxOutside(e) {
  if (ctx.value && !e.target.closest('.ctx-panel')) closeCtx()
}
function onCtxKey(e) {
  if (e.key === 'Escape' && ctx.value) closeCtx()
}
// The panel opens either from the pointer or above a button; both are clamped
// so the grid never leaves the viewport.
const ctxStyle = computed(() => {
  if (!ctx.value) return {}
  const w = 8 * 34 + 20, h = ctx.value.mode === 'marker' ? 220 : 160
  return {
    left: Math.max(8, Math.min(ctx.value.x, window.innerWidth - w - 8)) + 'px',
    top: Math.max(8, Math.min(ctx.value.y - 8, window.innerHeight - h - 8)) + 'px',
  }
})

// -- the mark status (ADR 0056) -------------------------------------------------
// In progress, follow-up, done or cancelled, set by hand from the list's menu. The list shows one status:
// the service puts the mark in `status` while it stands and says which mark
// stands in `flag`; '' clears what is shown until the next turn moves.
// cancelled looks like a cancelled turn; in_progress shows the running dots while a turn runs
const FLAGS = ['in_progress', 'follow_up', 'done', 'cancelled']
function flagOf(sid) {
  return list.value.items.find((x) => x.id === sid)?.flag || ''
}
async function setFlag(sid, flag) {
  const item = list.value.items.find((x) => x.id === sid)
  try {
    await api.put('/sessions/' + sid, { flag })
    if (item) {
      item.flag = flag
      item.status = flag || null
    }
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
  closeCtx()
}
// "Settings" from the list's menu: the dialog belongs to the open conversation,
// so a session that is not open is opened first and the dialog follows.
let tuneAfterOpen = ''
function openSettingsOf(sid) {
  closeCtx()
  if (sid === props.id && session.value) {
    openTuning()
    return
  }
  tuneAfterOpen = sid
  location.hash = '#/chat/' + sid
}

async function setMarker(sid, emoji) {
  const item = list.value.items.find((x) => x.id === sid)
  try {
    await api.put('/sessions/' + sid, { marker: emoji })
    if (item) item.marker = emoji
    if (session.value?.id === sid) session.value.marker = emoji
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
  closeCtx()
}

// The vanish animation: the session item shrinks and slides into the trash
// button at the bottom of the list, then the delete request goes out.
const VANISH_MS = 380
function vanishToTrash(sid) {
  const el = document.querySelector(`[data-sid="${CSS.escape(sid)}"]`)
  const bin = document.querySelector('.trash-btn')
  if (!el || !bin) return Promise.resolve()
  const from = el.getBoundingClientRect()
  const to = bin.getBoundingClientRect()
  const dx = to.left + to.width / 2 - (from.left + from.width / 2)
  const dy = to.top + to.height / 2 - (from.top + from.height / 2)
  el.style.position = 'relative'
  el.style.zIndex = '5'
  el.style.transformOrigin = 'center'
  el.style.transition = `transform ${VANISH_MS}ms cubic-bezier(0.4, 0, 1, 1), opacity ${VANISH_MS}ms ease-in`
  requestAnimationFrame(() => {
    el.style.transform = `translate(${dx}px, ${dy}px) scale(0.05)`
    el.style.opacity = '0'
  })
  return new Promise((r) => setTimeout(r, VANISH_MS))
}

async function removeById(sid) {
  // 普通会话是软删除，不打断；删群会级联带走成员会话，先问一次。
  const target = list.value.items.find((s) => s.id === sid)
  closeCtx() // close the menu first: the item animates away, the button must not linger
  if (isTeamSession(target)) {
    if (!(await askConfirm({ tone: 'danger', title: t('chat.teamDeleteTitle'), message: t('chat.teamDeleteText') }))) return
  }
  await vanishToTrash(sid)
  try {
    await api.del('/sessions/' + sid)
    if (props.id === sid) { // the open session was deleted: back to the empty state
      forgetSession(sid)
      location.hash = '#/chat'
    }
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
  loadList()
}

// -- the recycle bin -------------------------------------------------------------
// A modal over the chat: the soft-deleted sessions, restorable, 10 to a page
// (fixed). `trash` refetches on every open, page turn and restore.
const TRASH_PAGE = 20
const trashOpen = ref(false)
const trash = ref([])
const trashTotal = ref(0)
const trashPage = ref(0) // 0-based
// Said after an integration session is restored: it is back on the integration
// page, not in this list (ADR 0058).
const trashNote = ref('')

async function openTrash() {
  trashOpen.value = true
  trashPage.value = 0
  trashNote.value = ''
  await loadTrash()
}
async function loadTrash() {
  try {
    const v = await api.get('/trash?' + new URLSearchParams({ limit: TRASH_PAGE, offset: trashPage.value * TRASH_PAGE }))
    trash.value = v.items
    trashTotal.value = v.total
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}
const trashPages = () => Math.max(1, Math.ceil(trashTotal.value / TRASH_PAGE))
function trashGo(page) {
  if (page < 0 || page >= trashPages()) return
  trashPage.value = page
  loadTrash()
}
// After a restore the session is back in the list: unfold its folder if
// needed, scroll the list to it and flash it for a moment so it is found.
const flashId = ref('')
let flashTimer
async function restoreSession(s) {
  try {
    await api.post(`/sessions/${s.id}/restore`)
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
  // restoring the only row of the last page lands on the new last page
  trashPage.value = Math.min(trashPage.value, Math.max(0, Math.ceil((trashTotal.value - 1) / TRASH_PAGE) - 1))
  if (s.ext_source) { // not in this list: it goes back to the integration page
    trashNote.value = t('chat.trashRestoredIntegration', { title: s.title || t('chat.untitled') })
    await loadTrash()
    return
  }
  trashNote.value = ''
  if (folded.value.has(s.cwd)) {
    folded.value.delete(s.cwd)
    try { localStorage.setItem('chat.folded', JSON.stringify([...folded.value])) } catch {}
  }
  expandGroup(s.cwd) // the flashed row must not sit behind the 5-item limit
  await Promise.all([loadTrash(), loadList()])
  flashId.value = s.id
  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => (flashId.value = ''), 2600)
  nextTick(() => {
    document.querySelector(`.session[data-sid="${CSS.escape(s.id)}"]`)
      ?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  })
}
// Purging asks first: a red dialog, because what it deletes cannot come back.
const purgeTarget = ref(null)
const purging = ref(false)
function askPurge(s) {
  purgeTarget.value = s
}
async function confirmPurge() {
  const s = purgeTarget.value
  if (!s || purging.value) return
  purging.value = true
  try {
    await api.del('/trash/' + s.id)
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
  purging.value = false
  purgeTarget.value = null
  // restoring the only row of the last page lands on the new last page
  trashPage.value = Math.min(trashPage.value, Math.max(0, Math.ceil((trashTotal.value - 1) / TRASH_PAGE) - 1))
  await loadTrash()
}
</script>

<template>
  <div class="chat" :class="{ 'drawer-folded': drawerFolded }">
    <aside class="sessions">
      <button style="width: 100%" @click="openCreate()">＋ {{ t('chat.new') }}</button>
      <div class="sessions-scroll">
        <p v-if="!list.items.length" class="muted small">{{ t('chat.empty') }}</p>
        <div v-for="g in groups" :key="g.cwd" class="session-group">
          <div class="group-name" :title="g.cwd">
            <button type="button" class="group-fold" @click="toggleFold(g.cwd)">
              <span class="chevron">{{ folded.has(g.cwd) ? '▸' : '▾' }}</span>
              <span class="group-label" :title="g.cwd">{{ g.name }}</span>
            </button>
            <span class="group-count">{{ g.items.length }}</span>
            <button type="button" class="group-add" :title="t('chat.newInFolder')" @click="openCreate(g.cwd)">＋</button>
          </div>
          <template v-if="!folded.has(g.cwd)">
            <a v-for="s in visibleItems(g)" :key="s.id" class="session" :class="{ active: s.id === props.id, flash: s.id === flashId, 'unread-done': unreadDone.has(s.id) }" :data-sid="s.id" :href="'#/chat/' + s.id"
               @contextmenu.prevent="openCtxMenu($event, s)">
              <div class="title">{{ s.title || t('chat.untitled') }}</div>
              <div class="meta">
                <span v-if="s.marker" class="sess-marker">{{ s.marker }}</span>
                <!-- 群容器占一条普通会话，位置同 agent 胶囊；成员会话由服务端从列表隐藏 -->
                <span v-if="isTeamSession(s)" class="agent-chip team-badge" :title="t('chat.teamName')">{{ t('chat.teamName') }}</span>
                <!-- 本对话的 agent（ADR 0116）：列表行同款胶囊，主 agent 不显示，坏了转红 -->
                <span v-else-if="s.agent" class="agent-chip" :class="{ err: s.agent_info && s.agent_info.status !== 'ok' }" :title="s.agent_info?.display_name || s.agent_info?.name || s.agent">
                  <span class="nm">{{ (s.agent_info?.icon || '🤖') + ' ' + chipName(s.agent_info?.display_name || s.agent_info?.name || s.agent) + (s.agent_info && s.agent_info.status !== 'ok' ? ' ⚠' : '') }}</span>
                </span>
                <span class="tok-pct"><UiIcon name="message" :size="12" /> {{ t('chat.turnsCount', { n: s.turns }) }}</span>
                <span v-if="s.context_window" class="tok-pct" :class="{ hot: s.context_tokens / s.context_window >= (s.compaction_threshold ?? 0.85) }">
                  <UiIcon name="layers" :size="12" /> {{ (s.context_tokens / s.context_window * 100).toFixed(1) }}%
                </span>
                <StatusBadge v-if="s.status && s.status !== 'succeeded'" :status="s.status" />
                <span class="spacer"></span>
                <span>{{ fmtTime(s.updated_at) }}</span>
              </div>
            </a>
            <button v-if="g.items.length > GROUP_LIMIT" type="button" class="group-more" @click="toggleExpand(g.cwd)">
              {{ expandedGroups.has(g.cwd) ? t('chat.showLess') : t('chat.showMore', { n: g.items.length - visibleItems(g).length }) }}
            </button>
          </template>
        </div>
      </div>
      <button type="button" class="ghost trash-btn" :title="t('chat.trashHint')" @click="openTrash">
        <UiIcon name="trash" :size="14" /> {{ t('chat.trash') }}
      </button>
    </aside>
    <button type="button" class="drawer-toggle" :class="{ open: !drawerFolded }" :title="drawerFolded ? t('chat.drawerOpen') : t('chat.drawerClose')" @click="toggleDrawer">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6" /></svg>
    </button>

    <section class="conversation">
      <p v-if="error" class="error-text" style="margin: 0 0 8px">{{ error }}</p>
      <div v-if="!session" class="placeholder">
        <p class="muted">{{ t('chat.intro') }}</p>
        <button @click="openCreate()">＋ {{ t('chat.new') }}</button>
      </div>
      <template v-else>
        <header class="conv-head">
          <div class="conv-head-main">
            <!-- 成员详情（ADR 0123）：标题左侧返回所属群，类似手机返回 -->
            <a v-if="session.team" class="team-back" :href="'#/chat/' + session.team.id"
               :title="t('chat.teamBack', { title: session.team.title || t('chat.teamName') })"
               :aria-label="t('chat.teamBack', { title: session.team.title || t('chat.teamName') })">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6" /></svg>
            </a>
            <div class="conv-head-text">
              <div class="row" style="flex-wrap: nowrap; align-items: center">
                <strong class="ellipsis">{{ headerTitle }}</strong>
                <!-- 成员详情标题已是成员名，胶囊只在该 agent 不可用（或要显示运行电脑）时用来提示 -->
                <span v-if="session.agent && (!isMember || agentBroken || (agentInfo && agentInfo.computer))" class="agent-chip" :class="{ err: agentBroken }" :title="agentTitle">
                  <span class="nm">{{ agentLabel }}</span>
                  <span v-if="sessionRemote" class="a2a-tag" :title="sessionRemoteUrl ? t('remoteAgent.badgeTitle', { url: sessionRemoteUrl }) : ''">{{ t('chat.remoteBadge') }}</span>
                  <span v-if="agentInfo && agentInfo.computer" class="pc-ico" :class="{ bad: pcBad(agentInfo.computer) }" :title="pcTitle(agentInfo.computer)"><UiIcon name="monitor" :size="12" /></span>
                </span>
                <span v-if="streamDown" class="conn-down"><UiIcon name="alert" :size="14" /> {{ t('common.reconnecting') }}</span>
              </div>
              <div class="mono small muted ellipsis" :title="session.cwd">{{ midEllipsis(session.cwd) }}</div>
            </div>
          </div>
          <a class="activity-link" :class="{ idle: !activityCount }" href="#" role="button" :title="t('chat.activityHint')" @click.prevent="openActivity">{{ t('chat.activity') }}<span v-if="activityCount" class="activity-count">{{ activityCount }}</span></a>
          <button class="ghost" @click="openTuning">{{ t('chat.tuning') }}</button>
          <button class="ghost" @click="showInfo">{{ t('chat.info') }}</button>
          <!-- 删除入口只在会话列表右键菜单（软删进回收站）：顶部按钮收起抽屉后容易误点，2026-12-09 移除 -->
        </header>
        <!-- 成员栏（票 07 改版）：常驻标题区下、时间线外，点胶囊直接进成员会话；
             在跑的成员转圈点、排队的成员灰点，不再显示「打开对话」文字 -->
        <div v-if="isTeam && teamMemberPills.length" class="team-head-members">
          <a v-for="m in teamMemberPills" :key="m.session_id" class="team-member" :class="m.state"
             :href="'#/chat/' + m.session_id" :title="t('chat.teamOpenChat')">
            <span class="agent-chip">
              <span class="nm">{{ m.icon }} {{ m.name }}</span>
              <span v-if="m.computer" class="pc-ico" :class="{ bad: pcBad(m.computer) }" :title="pcTitle(m.computer)"><UiIcon name="monitor" :size="11" /></span>
              <span v-if="m.state === 'running'" class="team-dot run" :title="t('chat.teamProcessing')"></span>
              <span v-else-if="m.state === 'queued'" class="team-dot idle" :title="t('chat.teamPendingQueued')"></span>
            </span>
          </a>
        </div>

        <div ref="scroller" class="messages" @scroll="onScroll">
          <div class="pin-slot">
            <transition name="dock">
              <button v-if="pinned" type="button" class="pin-bar" :title="t('chat.jumpToMessage')" @click="jumpToPinned">
                <span class="pin-arrow"><UiIcon name="arrow-up-sm" :size="14" /></span>
                <transition :name="'roll-' + rollDir" mode="out-in">
                  <span class="pin-text" ref="pinTextEl" :key="pinned.id">{{ pinned.text }}</span>
                </transition>
                <span class="pin-close" role="button" :title="t('chat.dismissPinned')" @click.stop="closePinned">×</span>
              </button>
            </transition>
          </div>
          <!-- agent 团队（票 02/05）：群时间线是投影，只画用户消息和成员回复，不渲染 trace/工具调用 -->
          <div v-if="isTeam" class="team-timeline">
            <p v-if="teamError" class="error-text small">{{ teamError }}</p>
            <div v-if="teamLoading" class="history-loading muted"><UiIcon name="loader" :size="14" /> {{ t('common.loading') }}</div>
            <template v-if="!teamLoading">
              <!-- 群聊摘要（票 09）：旧行仍留在时间线，但成员收到的是摘要；这里给出边界提示 -->
              <div v-if="teamSummary" class="team-summary" :title="t('chat.teamSummaryHint')">
                {{ t('chat.teamSummaryNotice', { n: teamSummary.count }) }}
              </div>
              <p v-if="!teamRowsView.length" class="muted" style="text-align: center; margin-top: 40px">{{ t('chat.teamEmpty') }}</p>
              <div v-for="row in teamRowsView" :key="row.id" class="team-row" :class="['team-' + row.kind, { 'team-cancelled': row.cancelled }]">
                <template v-if="row.kind === 'user'">
                  <div class="bubble user"><MarkdownView :text="row.text" :mentions="mentionMap" /></div>
                </template>
                <!-- 成员回复与成员位置的错误气泡都署名；发言人也可直接进该成员的会话（票 07） -->
                <template v-else>
                  <div class="team-speaker">
                    <a v-if="row.session_id" class="agent-chip team-member-link" :href="'#/chat/' + row.session_id" :title="t('chat.teamOpenChat')">
                      <span class="nm">{{ row.icon }} {{ row.name }}</span>
                      <span v-if="row.computer" class="pc-ico" :class="{ bad: pcBad(row.computer) }" :title="pcTitle(row.computer)"><UiIcon name="monitor" :size="11" /></span>
                    </a>
                    <span v-else class="agent-chip" :title="row.name">
                      <span class="nm">{{ row.icon }} {{ row.name }}</span>
                      <span v-if="row.computer" class="pc-ico" :class="{ bad: pcBad(row.computer) }" :title="pcTitle(row.computer)"><UiIcon name="monitor" :size="11" /></span>
                    </span>
                  </div>
                  <!-- 提示行（ADR 0125）：统一左对齐卡片；终态带状态徽标，进度提示为中性信息 -->
                  <div v-if="row.kind === 'notice'" class="bubble team-notice-bubble"
                       :class="{ cancelled: row.cancelled, failed: row.noticeStatus === 'failed', progress: row.progress }">
                    <StatusBadge v-if="row.noticeStatus && row.noticeStatus !== 'succeeded'" :status="row.noticeStatus" />
                    <div v-if="row.text && !row.cancelled" class="team-notice-text"><MarkdownView :text="row.text" :mentions="mentionMap" /></div>
                  </div>
                  <div v-else class="bubble assistant"><MarkdownView :text="row.text" :mentions="mentionMap" /></div>
                  <div v-if="row.meta || row.task_id || row.session_id" class="team-meta note">
                    <template v-if="row.meta">
                      <span class="stat"><UiIcon name="timer" :size="13" /> {{ fmtDuration(row.meta.seconds) }}</span>
                      <span v-if="row.meta.model" class="stat model" :title="row.meta.model.all"><UiIcon name="bot" :size="13" /> <span class="mono">{{ modelPathLabel(row.meta.model) }}</span></span>
                      <span class="stat"><UiIcon name="wrench" :size="13" /> {{ t('chat.teamTools', { n: row.meta.tools }) }}</span>
                    </template>
                    <span v-if="row.task_id" class="stat mono">#{{ row.task_id }}</span>
                  </div>
                </template>
              </div>
              <!-- 进行中的成员（票 05 改版）：像一条还没落定的回复，左侧署名在跑的成员＋状态；
                   气泡里尾巴有字显示最后一段（带光标）、没字退回思考中打字机；回复气泡一出现就随数据消失 -->
              <div v-for="run in teamRunRows" :key="'run' + run.key" class="team-row team-run-row">
                <div class="team-speaker">
                  <a v-if="run.runner && run.runner.session_id" class="agent-chip team-member-link" :href="'#/chat/' + run.runner.session_id" :title="t('chat.teamOpenChat')">
                    <span class="nm">{{ run.runner.icon }} {{ run.runner.name }}</span>
                    <span v-if="run.runner.computer" class="pc-ico" :class="{ bad: pcBad(run.runner.computer) }" :title="pcTitle(run.runner.computer)"><UiIcon name="monitor" :size="11" /></span>
                  </a>
                  <span v-else class="agent-chip">
                    <span class="nm">…</span>
                    <span v-if="run.runner && run.runner.computer" class="pc-ico" :class="{ bad: pcBad(run.runner.computer) }" :title="pcTitle(run.runner.computer)"><UiIcon name="monitor" :size="11" /></span>
                  </span>
                  <span class="badge working"><i></i><i></i><i></i></span>
                </div>
                <div class="bubble assistant">
                  <div v-if="run.runner && teamRunTail(run.runner)" class="team-run-tail">{{ teamRunTail(run.runner) }}<span class="cursor">▍</span></div>
                  <!-- 还没回复文字时显示它最后一次思考的文字（同单聊 LiveTail），完整文本在悬停提示里 -->
                  <div v-else-if="run.runner && teamRunThinking(run.runner)" class="thinking team-run-thinking"
                       :title="run.runner.tail?.reasoning || ''">
                    <span class="thinking-tag"><UiIcon name="brain" :size="13" /> {{ t('detail.thinkingNow') }}</span>
                    <span class="thinking-line">{{ teamRunThinking(run.runner) }}<span class="cursor">▍</span></span>
                  </div>
                  <div v-else class="team-run-tail muted">{{ t('detail.thinkingNow') }}<span class="cursor">▍</span></div>
                </div>
              </div>
            </template>
          </div>
          <!-- 成员子会话详情（ADR 0123）：所属群的上下文行 + 本成员自己的轮次，按时间合并 -->
          <div v-else-if="isMember" class="team-timeline member-timeline">
            <div v-if="memberLoading" class="history-loading muted"><UiIcon name="loader" :size="14" /> {{ t('common.loading') }}</div>
            <template v-else>
              <p v-if="!memberTimelineView.length" class="muted" style="text-align: center; margin-top: 40px">{{ t('chat.firstMessage') }}</p>
              <template v-for="item in memberTimelineView" :key="item.key">
                <ChatTurn v-if="item.kind === 'turn'" :turn="item.turn" :live="live" :mentions="mentionMap"
                          :share-id="session?.share_id || ''" @diff="openDiff" @shared="(p) => openSharedPreview(p)" />
                <div v-else class="team-row" :class="['team-' + item.row.kind, { 'team-cancelled': item.row.cancelled }]">
                  <template v-if="item.row.kind === 'user'">
                    <div class="bubble user"><MarkdownView :text="item.row.text" :mentions="mentionMap" /></div>
                  </template>
                  <template v-else>
                    <div class="team-speaker">
                      <a v-if="item.row.session_id" class="agent-chip team-member-link" :href="'#/chat/' + item.row.session_id" :title="t('chat.teamOpenChat')">
                        <span class="nm">{{ item.row.icon }} {{ item.row.name }}</span>
                        <span v-if="item.row.computer" class="pc-ico" :class="{ bad: pcBad(item.row.computer) }" :title="pcTitle(item.row.computer)"><UiIcon name="monitor" :size="11" /></span>
                      </a>
                      <span v-else class="agent-chip" :title="item.row.name">
                        <span class="nm">{{ item.row.icon }} {{ item.row.name }}</span>
                        <span v-if="item.row.computer" class="pc-ico" :class="{ bad: pcBad(item.row.computer) }" :title="pcTitle(item.row.computer)"><UiIcon name="monitor" :size="11" /></span>
                      </span>
                    </div>
                    <div v-if="item.row.kind === 'notice'" class="bubble team-notice-bubble"
                         :class="{ cancelled: item.row.cancelled, failed: item.row.noticeStatus === 'failed', progress: item.row.progress }">
                      <StatusBadge v-if="item.row.noticeStatus && item.row.noticeStatus !== 'succeeded'" :status="item.row.noticeStatus" />
                      <div v-if="item.row.text && !item.row.cancelled" class="team-notice-text"><MarkdownView :text="item.row.text" :mentions="mentionMap" /></div>
                    </div>
                    <div v-else class="bubble assistant"><MarkdownView :text="item.row.text" :mentions="mentionMap" /></div>
                    <div v-if="item.row.meta || item.row.task_id || item.row.session_id" class="team-meta note">
                      <template v-if="item.row.meta">
                        <span class="stat"><UiIcon name="timer" :size="13" /> {{ fmtDuration(item.row.meta.seconds) }}</span>
                        <span v-if="item.row.meta.model" class="stat model" :title="item.row.meta.model.all"><UiIcon name="bot" :size="13" /> <span class="mono">{{ modelPathLabel(item.row.meta.model) }}</span></span>
                        <span class="stat"><UiIcon name="wrench" :size="13" /> {{ t('chat.teamTools', { n: item.row.meta.tools }) }}</span>
                      </template>
                      <span v-if="item.row.task_id" class="stat mono">#{{ item.row.task_id }}</span>
                    </div>
                  </template>
                </div>
              </template>
            </template>
          </div>
          <template v-else>
            <div v-if="loadingHistory" class="history-loading muted"><UiIcon name="loader" :size="14" /> {{ t('common.loading') }}</div>
            <p v-if="!loadingHistory && !turns.length" class="muted" style="text-align: center; margin-top: 40px">{{ t('chat.firstMessage') }}</p>
            <template v-if="!loadingHistory">
            <ChatTurn v-for="turn in turns" :key="turn.task.id" :turn="turn" :live="live"
                      :share-id="session?.share_id || ''" @diff="openDiff" @shared="(p) => openSharedPreview(p)" />
            </template>
          </template>
        </div>

        <form class="composer" :class="{ dropping }" @submit.prevent="send()"
              @dragenter="onDragEnter" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDrop">
          <!-- 群待处理列表（票 06）：每条未完成的群消息一条，带点名标记与撤回/插话 -->
          <div v-if="isTeam && teamQueue.length" class="waiting team-queue">
            <div class="small muted">{{ t('chat.teamQueueTitle', { n: teamQueue.length }) }}</div>
            <div v-for="item in teamQueue" :key="item.id" class="waiting-item">
              <span v-if="item.mentions.length" class="team-mentions">
                <span v-for="(name, i) in item.mentions" :key="i" class="team-mention">@{{ name }}</span>
              </span>
              <span class="small muted">{{ t('chat.teamPendingQueued') }}</span>
              <span class="ellipsis" :title="item.text">{{ item.text }}</span>
              <button type="button" class="link" :disabled="teamCompacting"
                      :title="teamCompacting ? t('chat.interjectCompacting') : t('chat.interjectHint')"
                      @click="interjectTeam(item)">{{ t('chat.interject') }}</button>
              <button type="button" class="link" @click="withdrawTeam(item)">{{ t('chat.withdraw') }}</button>
            </div>
          </div>
          <div v-if="!isTeam && waiting.length" class="waiting">
            <div class="small muted">{{ waiting.length >= 2 ? t('chat.waitingTitleMerged', { n: waiting.length }) : t('chat.waitingTitle', { n: waiting.length }) }}</div>
            <div v-if="waiting.length >= 2" class="small muted">{{ t('chat.waitingMergeHint') }}</div>
            <div v-for="(task, i) in waiting" :key="task.id" class="waiting-item">
              <span class="small muted">{{ i + 1 }}</span>
              <span class="ellipsis" :title="turnText(task)">{{ turnText(task) }}<span v-if="task.attachments?.length" class="muted images-tag">{{ t('chat.imagesTag', { n: task.attachments.length }) }}</span></span>
              <button v-if="task.mode === 'chat'" type="button" class="link" :disabled="compacting" :title="compacting ? t('chat.interjectCompacting') : t('chat.interjectHint')" @click="interject(task)">{{ t('chat.interject') }}</button>
              <button type="button" class="link" @click="withdraw(task)">{{ t('chat.withdraw') }}</button>
            </div>
          </div>
          <div v-if="composerNote" class="composer-note" role="status">
            <span>{{ composerNote.text }}</span>
            <button v-if="composerNote.enable" type="button" class="link" :title="t('chat.imageEnableHint')" @click="enableVision">{{ t('chat.imageEnable') }}</button>
            <button v-if="composerNote.voiceRetry" type="button" class="link" @click="retryAsrDownload">{{ t('chat.voiceRetry') }}</button>
            <span class="spacer"></span>
            <button type="button" class="link note-x" :title="t('common.close')" @click="composerNote = null">×</button>
          </div>
          <div v-if="attached.length" class="attach-strip">
            <div v-for="a in attached" :key="a.key" class="attach-item" :class="a.status" :title="a.error || ''">
              <ImageThumb :id="a.id" :src="a.url" :width="a.width" :height="a.height" :size="56"
                          @broken="imageGone(a)" />
              <span v-if="a.status === 'shrinking' || a.status === 'uploading'" class="attach-bar"><span :style="{ width: Math.round(a.progress * 100) + '%' }"></span></span>
              <span v-if="a.status === 'error'" class="attach-err">!</span>
              <button type="button" class="attach-x" :title="t('chat.imageRemove')" @click="removeImage(a)">×</button>
            </div>
          </div>
          <!-- File references（旧草稿兼容，票 11）：旧草稿里的 [文件 path] 仍解析与显示，
               输入框不再新插入；新上传的非图片文件在下面的共享文件胶囊区 -->
          <div v-if="fileRefs.length" class="ref-strip">
            <span v-for="(r, i) in fileRefs" :key="'ref' + i" class="ref-chip" :class="{ bad: sessionRemote }"
                  :title="sessionRemote ? t('chat.remoteRefBlocked') : r.path">
              <span class="ref-ico"><UiIcon name="file-text" :size="13" /></span>
              <span class="ref-name">{{ refLabel(r.path) }}</span>
              <button type="button" class="ref-x" :title="t('chat.imageRemove')" @click="removeRefChip(i)">×</button>
            </span>
          </div>
          <!-- 共享文件胶囊（票 11）：先上传到会话共享目录，发送时随 shared_files 带上；
               点 × 只是不随这条消息发出，文件留在共享目录 -->
          <div v-if="shared.length" class="sf-strip">
            <span v-for="s in shared" :key="s.key" class="sf-chip" :class="s.status" :title="s.error || `${s.name} · ${fmtBytes(s.size)}`">
              <span class="ref-ico"><UiIcon v-if="s.status === 'error'" name="alert" :size="13" /><UiIcon v-else name="file-text" :size="13" /></span>
              <span class="ref-name">{{ s.name }}</span>
              <span class="small muted">{{ s.status === 'uploading' ? Math.round(s.progress * 100) + '%' : fmtBytes(s.size) }}</span>
              <button type="button" class="ref-x" :title="t('chat.sfRemove')" @click="removeShared(s)">×</button>
              <span v-if="s.status === 'uploading'" class="sf-chip-bar"><span :style="{ width: Math.round(s.progress * 100) + '%' }"></span></span>
            </span>
          </div>
          <p v-if="shared.length && !draft.trim() && !sfUploading && !sfFailedCount" class="hint sf-need-text">{{ t('chat.sfNeedsText') }}</p>
          <div class="editor-wrap">
            <textarea ref="editor" v-model="draft" rows="3" :placeholder="editorPlaceholder" :readonly="!!voice.phase" @keydown="onKey" @keyup="onEditorKeyUp" @paste="onPaste"></textarea>
            <div v-if="completionOpen" ref="skillMenu" class="skill-menu" role="listbox">
              <template v-if="completion.items.length">
                <button v-for="(s, i) in completion.items" :key="s.name" type="button" role="option" class="plus-item" :class="{ active: i === active }" :title="s.path" @mousedown.prevent="insertSkill(s.name)">
                  <span class="plus-text"><strong class="mono">/{{ s.name }}</strong><span v-if="s.system" class="skill-tag">{{ t('chat.systemTag') }}</span><span class="hint">{{ s.description || s.path }}</span></span>
                </button>
              </template>
              <p v-else class="muted small" style="margin: 6px">{{ skillsReady ? (skills.length ? t('chat.skillCompleteEmpty') : t('chat.noSkills')) : t('chat.skillCompleteLoading') }}</p>
            </div>
            <!-- @ 补全的 agent 列表（spec 0116）：同一套交互，确认即切换会话的 agent -->
            <div v-if="agentOpen" ref="agentMenuEl" class="skill-menu" role="listbox">
              <template v-if="agentCompletion.items.length">
                <button v-for="(a, i) in agentCompletion.items" :key="a.name" type="button" role="option" class="plus-item"
                        :class="{ active: i === agentActive }" :disabled="!!a.disabled"
                        :title="a.status === 'error' ? a.error : a.description"
                        @mousedown.prevent="pickAgent(a.name, a.mention)">
                  <span class="plus-icon">{{ a.icon }}</span>
                  <span class="plus-text"><strong class="mono"><span v-if="a.crumb" class="ag-crumb">{{ a.crumb }} › </span>{{ a.label }}<span v-if="a.internal" class="src-tag ag-aux-tag">{{ t('chat.agentAux') }}</span><span v-if="a.remote" class="a2a-tag" :title="a.remoteUrl ? t('remoteAgent.badgeTitle', { url: a.remoteUrl }) : ''">{{ remoteBadge(a.remoteProtocol) }}</span></strong><span class="hint" :class="{ 'error-text': a.status === 'error' }">{{ a.status === 'error' ? (a.error || t('chat.agentInvalid')) : a.description }}<span v-if="!isTeam" class="small muted"> · {{ agentListModel(a) }}</span></span></span>
                </button>
              </template>
              <p v-else class="muted small" style="margin: 6px">{{ t('chat.agentCompleteEmpty') }}</p>
            </div>
            <div v-if="voice.phase" class="voice-box" :class="voice.phase" role="status" aria-live="polite">
              <span class="voice-mic"><UiIcon name="mic" :size="15" /></span>
              <span v-if="voice.phase === 'blocked'" class="voice-msg">{{ voice.message }}</span>
              <template v-else>
                <span class="voice-state">{{ voice.phase === 'starting' ? t('chat.voiceStarting') : voice.phase === 'recording' ? t('chat.voiceRecording') : t('chat.voiceRecognizing') }}</span>
                <span v-if="voice.phase === 'recording'" class="voice-level"><span :style="{ width: Math.round(voice.level * 100) + '%' }"></span></span>
                <span class="mono small">{{ fmtVoiceClock(voice.seconds) }} / {{ fmtVoiceClock(MAX_SECONDS) }}</span>
                <span class="spacer"></span>
                <span v-if="voice.phase === 'recording'" class="small muted">{{ t('chat.voiceRelease') }}</span>
              </template>
            </div>
          </div>
          <input ref="filePicker" type="file" multiple hidden @change="onPicked" />
          <div class="composer-row">
            <div ref="menuBox" class="plus" @keydown.esc.stop="menu = ''">
              <button type="button" class="ghost plus-btn" :class="{ open: menu }" :title="t('chat.more')"
                      aria-haspopup="menu" :aria-expanded="!!menu" @click="toggleMenu">＋</button>
              <div v-if="menu === 'main'" class="plus-menu" role="menu">
                <!-- 上传项在第一位（ui-spec §6.1）；远程 A2A Agent 会话只收文字，置灰（§12.5） -->
                <button type="button" role="menuitem" class="plus-item" :disabled="sessionRemote || !uploadAllowed"
                        :title="sessionRemote ? t('chat.remoteNoAttach') : ''" @click="pickImages">
                  <span class="plus-icon"><UiIcon name="image" :size="15" /></span>
                  <span class="plus-text"><strong>{{ t('chat.menuImage') }}</strong><span class="hint">{{ sessionRemote ? t('chat.remoteNoAttach') : t('chat.menuImageHint', { n: MAX_IMAGES }) }}</span></span>
                </button>
                <button type="button" role="menuitem" class="plus-item" :disabled="micBlocked === 'unsupported'" :title="micBlocked ? t('chat.voice_' + micBlocked) : ''" @click="showVoiceHelp">
                  <span class="plus-icon"><UiIcon name="mic" :size="15" /></span>
                  <span class="plus-text"><strong>{{ t('chat.menuVoice') }}</strong><span class="hint">{{ micBlocked === 'insecure' ? t('chat.voiceGuideHint') : micBlocked ? t('chat.voice_' + micBlocked) : t('chat.menuVoiceHint') }}</span></span>
                </button>
                <button type="button" role="menuitem" class="plus-item" @click="menu = 'skills'">
                  <span class="plus-icon"><UiIcon name="puzzle" :size="15" /></span>
                  <span class="plus-text"><strong>{{ t('chat.menuSkills') }}</strong><span class="hint">{{ t('chat.menuSkillsHint') }}</span></span>
                  <span class="small muted">{{ skills.length }} ▸</span>
                </button>
                <button type="button" role="menuitem" class="plus-item" @click="openSchedulesPane">
                  <span class="plus-icon"><UiIcon name="alarm" :size="15" /></span>
                  <span class="plus-text"><strong>{{ t('chat.scheduleAdd') }}</strong><span class="hint">{{ t('chat.menuSchedulesHint') }}</span></span>
                  <span class="small muted">▸</span>
                </button>
                <button type="button" role="menuitem" class="plus-item" :disabled="!turns.length || sessionRemote"
                        :title="sessionRemote ? t('chat.remoteNoCompact') : ''" @click="compactNow">
                  <span class="plus-icon"><UiIcon name="compress" :size="15" /></span>
                  <span class="plus-text"><strong>{{ t('chat.menuCompact') }}</strong><span class="hint">{{ sessionRemote ? t('chat.remoteNoCompact') : t('chat.compactHint') }}</span></span>
                </button>
              </div>
              <div v-else-if="menu === 'skills'" class="plus-menu" role="menu">
                <div class="plus-head">
                  <button type="button" class="link" @click="menu = 'main'">◂ {{ t('chat.menuBack') }}</button>
                  <span class="spacer"></span>
                  <span class="small muted">{{ t('chat.menuSkillsNote') }}</span>
                </div>
                <div class="plus-list">
                  <p v-if="!skills.length" class="muted small" style="margin: 6px">{{ t('chat.noSkills') }}</p>
                  <button v-for="s in skills" :key="s.name" type="button" role="menuitem" class="plus-item" :title="s.path" @click="mentionSkill(s)">
                    <span class="plus-text"><strong class="mono">/{{ s.name }}</strong><span v-if="s.system" class="skill-tag">{{ t('chat.systemTag') }}</span><span class="hint">{{ s.description || s.path }}</span></span>
                  </button>
                </div>
              </div>
              <div v-else-if="menu === 'schedules'" class="plus-menu" role="menu">
                <div class="plus-head">
                  <button type="button" class="link" @click="menu = 'main'">◂ {{ t('chat.menuBack') }}</button>
                  <span class="spacer"></span>
                  <span class="small muted">{{ t('chat.scheduleAdd') }}</span>
                </div>
                <div class="sched-form sched-form-only">
                  <p v-if="schedError" class="error-text small" style="margin: 0 0 6px">{{ schedError }}</p>
                  <label class="field">
                    <span>{{ t('chat.schedulePrompt') }}</span>
                    <textarea v-model="schedForm.prompt" rows="2" :placeholder="t('chat.schedulePromptPlaceholder')"></textarea>
                  </label>
                  <label class="field">
                    <span>{{ t('chat.scheduleKind') }}</span>
                    <UiSelect
                      v-model="schedForm.kind"
                      :options="[
                        { value: 'cron', label: t('chat.scheduleKindCron') },
                        { value: 'once', label: t('chat.scheduleKindOnce') },
                        { value: 'interval', label: t('chat.scheduleKindInterval') },
                      ]"
                    />
                  </label>
                  <label v-if="schedForm.kind === 'cron'" class="field">
                    <span>{{ t('chat.scheduleCron') }}</span>
                    <input type="text" v-model="schedForm.cron" placeholder="0 9 * * *" />
                  </label>
                  <label v-if="schedForm.kind === 'once'" class="field">
                    <span>{{ t('chat.scheduleAt') }}</span>
                    <UiDatePicker v-model="schedForm.at" mode="datetime" />
                  </label>
                  <label v-if="schedForm.kind === 'interval'" class="field">
                    <span>{{ t('chat.scheduleIntervalS') }}</span>
                    <input type="number" v-model.number="schedForm.interval_s" min="1" />
                  </label>
                  <div class="row" style="margin-top: 8px">
                    <button type="button" @click="createSchedule" :disabled="!schedForm.prompt.trim()">{{ t('chat.scheduleCreate') }}</button>
                    <button type="button" class="ghost" @click="menu = ''">{{ t('common.cancel') }}</button>
                  </div>
                </div>
              </div>
            </div>
            <!-- agent 胶囊（spec 0116）：始终在模型下拉左边，主 agent 时灰态，点开与 @ 同一份列表 -->
            <div v-if="!isTeam" ref="agentSlot" class="agent-slot">
              <button type="button" class="agent-chip" :class="{ main: !sessionIsAgent, err: agentBroken }" :title="agentTitle"
                      aria-haspopup="menu" :aria-expanded="agentMenu" @click="openAgentMenu">
                <span class="nm">{{ agentLabel }}</span>
                <span v-if="sessionRemote" class="a2a-tag" :title="sessionRemoteUrl ? t('remoteAgent.badgeTitle', { url: sessionRemoteUrl }) : ''">{{ t('chat.remoteBadge') }}</span>
                <span v-if="agentInfo && agentInfo.computer" class="pc-ico" :class="{ bad: pcBad(agentInfo.computer) }" :title="pcTitle(agentInfo.computer)"><UiIcon name="monitor" :size="12" /></span>
              </button>
              <div v-if="agentMenu" class="plus-menu agent-menu" :class="agentMenuPlacement" :style="agentMenuStyle" role="menu">
                <button v-for="a in agentOptions" :key="a.name" type="button" role="menuitem" class="plus-item"
                        :title="a.status === 'error' ? a.error : a.description" @click="pickAgent(a.name)">
                  <span class="plus-icon">{{ a.icon }}</span>
                  <span class="plus-text"><strong class="mono"><span v-if="a.crumb" class="ag-crumb">{{ a.crumb }} › </span>{{ a.label }}<span v-if="a.internal" class="src-tag ag-aux-tag">{{ t('chat.agentAux') }}</span></strong><span v-if="a.remote" class="a2a-tag" :title="a.remoteUrl ? t('remoteAgent.badgeTitle', { url: a.remoteUrl }) : ''">{{ remoteBadge(a.remoteProtocol) }}</span><span class="hint" :class="{ 'error-text': a.status === 'error' }">{{ a.status === 'error' ? (a.error || t('chat.agentInvalid')) : a.description }}<span class="small muted"> · {{ agentListModel(a) }}</span></span></span>
                  <span v-if="a.name === (session.agent || MAIN_AGENT_NAME)" class="small muted">{{ t('chat.agentCurrent') }}</span>
                  <span v-else-if="a.remote" class="small muted">{{ t('chat.agentSrcRemote') }}</span>
                  <span v-else-if="a.source !== 'main'" class="small muted">{{ t(a.source === 'project' ? 'chat.agentSrcProject' : 'chat.agentSrcSystem') }}</span>
                </button>
              </div>
            </div>
            <!-- 用 div 不用 label：label 会把点击转发到选框，点缓存命中率会误开下拉 -->
            <div class="model-pick" :title="sessionRemote ? t('chat.remoteModelHint') : (isTeam ? t('chat.teamModelHint') : t('chat.sessionModel'))">
              <span class="small muted">{{ t('chat.modelLabel') }}</span>
              <UiSelect v-if="!sessionRemote"
                class="session-model"
                :model-value="sessionChoice(session)"
                :options="[
                  ...pickerAuto,
                  ...selectableModels.map((m) => ({
                    value: 'm:' + m.id,
                    label: `${pickName(m)}${m.vision ? ' · Vision' : ''}${modelState(m) ? ' · ' + modelState(m) : ''}`,
                  })),
                ]"
                @change="setModel"
              />
              <span v-else class="small muted">{{ t('chat.remoteModelHint') }}</span>
            </div>
            <!-- 顺序（2026-12-12 对换）：agent 胶囊、模型（自适应填满/收缩，上限 550px）、
                 上下文用量，缓存命中率垫后 -->
            <div v-if="context && !sessionRemote" class="ctx" :title="contextTitle">
              <div class="small muted">{{ t('detail.context') }} {{ fmtContext(context.tokens, context.window) }}</div>
              <div class="meter"><div :class="{ hot: context.pct >= 85 }" :style="{ width: context.pct + '%' }"></div></div>
            </div>
            <span v-if="!sessionRemote" class="cache-hit small muted" :title="cacheHit ? t('chat.cacheHitHint', { cached: cacheHit.cached.toLocaleString(), prompt: cacheHit.prompt.toLocaleString() }) : t('chat.cacheHitNoData')">
              {{ t('chat.cacheHitLabel') }} {{ cacheHit ? cacheHit.rate.toFixed(1) + '%' : '—' }}
            </span>
            <!-- 不放 spacer：它会和模型选框平分剩余空间，命中率后面永远悬一块空白，
                 选框也到不了 550px；删掉后剩余空间全归选框，按钮紧跟命中率（2026-12-12） -->
            <!-- 停止按钮和普通对话一样放在输入框下方这一行（群聊停掉全群在跑/排队的成员轮） -->
            <button v-if="busy || (isTeam && teamBusy)" type="button" class="danger"
                    :title="isTeam ? t('chat.teamStopHint') : ''" @click="stop">{{ t('chat.stop') }}</button>
            <button type="submit" :disabled="(!draft.trim() && !attached.length) || (sharedDone.length && !draft.trim())"
                    :title="sharedDone.length && !draft.trim() ? t('chat.sfNeedsText') : ''">{{ busy ? t('chat.queueSend') : t('chat.send') }}</button>
          </div>
        </form>
      </template>
    </section>
    <!-- 改动抽屉（spec 0113）：悬浮在右侧，跟随当前选中的会话；会话中途有文件改动时展开按钮闪 3 下 -->
    <ChangesDrawer :session-id="id" :flash="changesFlash" :ready="!loadingHistory" />
  </div>
  <!-- The new conversation's settings, asked for before it is created. Clicking
       outside never closes a dialog: only the explicit buttons do (ADR 0136).
       While the directory picker is open the dialog steps behind it. -->
  <div v-if="creating && !browsing" class="modal-mask fit">
    <!-- 新建对话框（UI 规范 §8.4）：标题独立一行，Agent 与模型并排，开关一行三个，
         Agent 完整配置收进可展开的一行，页脚放错误与按钮；720px 高视口无滚动条 -->
    <form class="modal ag-newchat" @submit.prevent="createSession">
      <h2>＋ {{ t('chat.newTitle') }}</h2>
      <div class="ag-newchat-body">
        <label class="field">
          <span>{{ t('chat.newCwd') }}</span>
          <div class="row ag-newchat-cwd">
            <input v-model="form.cwd" class="mono" required spellcheck="false" :placeholder="t('chat.pathPlaceholder')" />
            <button type="button" class="ghost" @click="browsing = true">{{ t('chat.browse') }}</button>
          </div>
        </label>
        <label class="field">
          <span>{{ t('chat.infoName') }}</span>
          <input type="text" v-model="form.title" :placeholder="t('chat.untitled')" maxlength="200" />
        </label>
        <!-- 选 agent（spec 0116 §6、ADR 0148 补充）：Agent 格用可搜索层级下拉，模型格
             始终占位；选了自定义 Agent 时模型由它定义（不可改），远程显示由远端决定 -->
        <div class="ag-newchat-grid">
          <div class="field ag-newchat-agent" :title="t('chat.agentPickHint')">
            <span>{{ t('chat.agentLabel') }}</span>
            <AgentTreeSelect
              v-model="form.agent"
              :options="dialogAgentOptions"
              :placeholder="t('chat.agentMain')"
              @change="onDialogAgentChange"
            />
            <p v-if="dialogAgentError" class="error-text small ag-newchat-err" :title="dialogAgentError">⚠ {{ dialogAgentError }}</p>
          </div>
          <div class="field ag-newchat-model" :title="dialogAgentRemote ? t('chat.remoteModelHint') : (useDialogAgent ? t('chat.agentModelHint') : t('chat.sessionModel'))">
            <span>{{ t('chat.modelLabel') }}</span>
            <template v-if="useDialogAgent && dialogAgentRemote">
              <UiSelect :model-value="''" disabled :options="[{ value: '', label: t('chat.remoteModelHint') }]"
                        :title="t('chat.remoteModelHint')" />
            </template>
            <template v-else-if="useDialogAgent">
              <UiSelect :model-value="''" disabled :options="[{ value: '', label: dialogAgentModel }]"
                        :title="dialogAgentModel" />
              <p class="hint ag-newchat-model-hint">{{ t('chat.agentModelHint') }}</p>
            </template>
            <UiSelect v-else
              v-model="form.choice"
              :disabled="!form.choice"
              :options="[
                { value: 'last', label: `${t('chat.lastUsed')}${form.lastModel ? ' · ' + form.lastModel.label : ''}` },
                { value: 'random', label: t('chat.randomModel') },
                ...pickerAuto,
                ...selectableModels.map((m) => ({
                  value: 'm:' + m.id,
                  label: `${pickName(m)}${m.vision ? ' · Vision' : ''}${modelState(m) ? ' · ' + modelState(m) : ''}`,
                })),
              ]"
            />
          </div>
        </div>
        <p v-if="isTeamChoice(form.agent)" class="hint ag-newchat-note">{{ t('chat.teamPickHint') }}</p>
        <template v-if="useDialogAgent">
          <template v-if="agentPreviewRemote">
            <!-- 远程 A2A Agent 没有本地配置与提示词；不能按本地 brief 判错（ux-review R1） -->
            <p class="hint ag-newchat-note">{{ t('remoteAgent.noYaml') }}</p>
          </template>
          <details v-else-if="dialogAgentFoldCount" class="agent-fold ag-newchat-fold">
            <summary>{{ t('chat.agentConfigFold', { n: dialogAgentFoldCount }) }}</summary>
            <AgentConfigCard v-if="agentPreview?.config?.keys" :config="agentPreview.config" />
          </details>
        </template>
        <template v-else>
        <!-- 工具次数、对话时限、压缩阈值一行，1:1:2，一个「跟随默认」管三个（ADR 0059、0047，2026-12-12） -->
        <div class="row limits-row">
          <label class="field" :title="t('chat.stepsHint')" style="flex: 1; min-width: 0; margin: 0">
            <span>{{ t('chat.maxSteps') }}</span>
            <input type="number" min="0" step="1" v-model.number="form.limits.steps" :disabled="!form.defaults" @input="form.limits.stepsFollow = false" />
          </label>
          <label class="field" :title="t('chat.timeoutHint')" style="flex: 1; min-width: 0; margin: 0">
            <span>{{ t('chat.timeout') }}</span>
            <input type="number" min="0" step="1" v-model.number="form.limits.timeout" :disabled="!form.defaults" @input="form.limits.timeoutFollow = false" />
          </label>
          <label class="field" :title="t('chat.thresholdHint')" style="flex: 2; min-width: 0; margin: 0">
            <span>{{ t('chat.threshold') }}</span>
            <div class="row" style="flex-wrap: nowrap; gap: 8px">
              <input type="range" min="20" max="95" step="1" style="flex: 1; min-width: 0" v-model.number="form.limits.pct" :disabled="!form.defaults"
                     @input="form.limits.pctFollow = false" />
              <output class="limits-pct">{{ form.limits.pct }}%</output>
            </div>
          </label>
        </div>
        <label class="row limits-follow" :title="t('chat.timeoutHint')">
          <input type="checkbox" :checked="form.limits.stepsFollow && form.limits.timeoutFollow && form.limits.pctFollow" :disabled="!form.defaults"
                 @change="followLimits(form.limits, $event.target.checked)" />{{ followLimitsLabel(true) }}
        </label>
        <p class="hint ag-newchat-note" :title="t('chat.newSwitchHint')">
          {{ form.defaults ? t('chat.newSwitchHint') : t('chat.newDefaultsLoading') }}
        </p>
        <div class="row preset-row">
          <button v-for="p in SWITCH_PRESETS" :key="p.key" type="button" class="ghost preset-btn"
                  :disabled="!form.defaults" @click="applyPreset(p)">{{ t('chat.newPreset_' + p.key) }}</button>
        </div>
        <div class="new-switch-grid">
          <label v-for="s in visibleNewSwitches" :key="s.key" class="row switch-row" :class="{ wide: s.wide }" :title="t(s.hint)">
            <input type="checkbox" v-model="form.switches[s.key]" :disabled="!form.defaults" />
            <span class="ellipsis">{{ t(s.label) }}</span>
          </label>
        </div>
        <div v-if="form.switches.vision" class="vision-notes">
          <p v-if="!hasVisionModel" class="warn-line"><UiIcon name="alert" :size="14" /> {{ t('chat.visionNoModel') }}</p>
          <p v-if="ocr" class="hint">{{ ocr.available ? t('chat.ocrOn') : t('chat.ocrOff') }}<code v-if="!ocr.available" class="mono">{{ ocr.install }}</code></p>
        </div>
        </template>
      </div>
      <div class="modal-foot ag-newchat-foot">
        <span v-if="formError" class="error-text small ag-newchat-foot-err" :title="formError">⚠ {{ formError }}</span>
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="creating = false">{{ t('common.cancel') }}</button>
        <button type="submit" :disabled="!form.cwd.trim()">{{ t('chat.newCreate') }}</button>
      </div>
    </form>
  </div>
  <div v-if="createBlock" class="modal-mask">
    <div class="modal" style="max-width: 480px" role="alertdialog">
      <h2>{{ t('chat.createFailedTitle') }}</h2>
      <p>{{ createBlock }}</p>
      <div class="row">
        <span class="spacer"></span>
        <button type="button" @click="createBlock = ''">{{ t('common.close') }}</button>
      </div>
    </div>
  </div>
  <div v-if="pinnedBlock" class="modal-mask">
    <div class="modal" style="max-width: 480px" role="alertdialog">
      <h2>{{ t('chat.pinnedTitle') }}</h2>
      <p>{{ pinnedBlock }}</p>
      <div class="row">
        <span class="spacer"></span>
        <button type="button" @click="pinnedBlock = ''">{{ t('common.close') }}</button>
      </div>
    </div>
  </div>
  <DirPicker v-if="browsing" @pick="(p) => { form.cwd = p; browsing = false }" @close="browsing = false" />

  <!-- right-click menu on a session row, and the emoji marker picker it opens;
       the settings dialog opens the same picker, so it lives outside the modals -->
  <div v-if="ctx" class="ctx-panel" :style="ctxStyle" role="menu">
    <template v-if="ctx.mode === 'menu'">
      <button type="button" role="menuitem" class="ctx-item" @click="openSettingsOf(ctx.sid)">
        <span class="plus-icon"><UiIcon name="settings" :size="14" /></span>
        <span>{{ t('chat.tuning') }}</span>
      </button>
      <button type="button" role="menuitem" class="ctx-item" @click="openMarkerPicker(ctx.sid)">
        <span class="plus-icon"><UiIcon name="tag" :size="14" /></span>
        <span>{{ t('chat.menuMark') }}</span>
        <!-- no current value here, the row already shows it; the submenus mark it (ADR 0056) -->
        <span class="small muted">▸</span>
      </button>
      <button type="button" role="menuitem" class="ctx-item" @click="ctx.mode = 'flag'">
        <span class="plus-icon"><span class="flag-dot"></span></span>
        <span>{{ t('chat.menuFlag') }}</span>
        <span class="small muted">▸</span>
      </button>
      <button type="button" role="menuitem" class="ctx-item bad" @click="removeById(ctx.sid)">
        <span class="plus-icon"><UiIcon name="trash" :size="14" /></span>
        <span>{{ t('common.delete') }}</span>
      </button>
    </template>
    <template v-else-if="ctx.mode === 'flag'">
      <div class="plus-head">
        <button type="button" class="link" @click="ctx.mode = 'menu'">◂ {{ t('chat.menuBack') }}</button>
      </div>
      <button v-for="f in FLAGS" :key="f" type="button" role="menuitemradio" :aria-checked="flagOf(ctx.sid) === f"
              class="ctx-item" @click="setFlag(ctx.sid, f)">
        <span class="plus-icon">{{ flagOf(ctx.sid) === f ? '✓' : '' }}</span>
        <StatusBadge :status="f" still />
      </button>
      <button type="button" role="menuitem" class="ctx-item" @click="setFlag(ctx.sid, '')">
        <span class="plus-icon">∅</span>
        <span>{{ t('chat.flagClear') }}</span>
      </button>
    </template>
    <template v-else>
      <div class="plus-head">
        <button type="button" class="link" @click="ctx.mode = 'menu'">◂ {{ t('chat.menuBack') }}</button>
        <span class="spacer"></span>
        <span class="small muted">{{ t('chat.markerHint') }}</span>
      </div>
      <div class="emoji-grid">
        <button v-for="e in MARKER_EMOJIS" :key="e" type="button" class="emoji-cell"
                :class="{ on: markerOf(ctx.sid) === e }" @click="setMarker(ctx.sid, e)">{{ e }}</button>
      </div>
      <button type="button" role="menuitem" class="ctx-item" @click="setMarker(ctx.sid, '')">
        <span class="plus-icon">∅</span>
        <span>{{ t('chat.markerClear') }}</span>
      </button>
    </template>
  </div>

  <CopyMenu />

  <div v-if="trashOpen" class="modal-mask fit">
    <div class="modal trash-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0; display: inline-flex; align-items: center; gap: 6px"><UiIcon name="trash" :size="16" /> {{ t('chat.trashTitle') }}</h2>
        <span class="spacer"></span>
        <button class="ghost" @click="trashOpen = false">{{ t('common.close') }}</button>
      </div>
      <p v-if="trashNote" class="hint ok-text" style="margin: 8px 0">{{ trashNote }}</p>
      <p v-if="!trash.length" class="muted" style="margin: 12px 0">{{ t('chat.trashEmpty') }}</p>
      <div v-else class="trash-list">
        <div v-for="s in trash" :key="s.id" class="trash-item">
          <div style="min-width: 0; flex: 1">
            <div class="ellipsis">
              <span v-if="s.ext_source" class="badge integration-badge" :title="t('chat.trashIntegrationHint')">{{ t('chat.trashIntegration', { source: s.ext_source_name || s.ext_source }) }}</span>
              {{ s.title || t('chat.untitled') }}
            </div>
            <div class="mono small muted trash-path" :title="s.cwd">
              <span class="trash-cwd">{{ midEllipsis(s.cwd) }}</span>
              <span> · {{ t('chat.deletedAt', { time: fmtTime(s.deleted_at) }) }}</span>
            </div>
          </div>
          <button class="ghost" @click="restoreSession(s)">{{ t('chat.trashRestore') }}</button>
          <button class="ghost purge-btn" @click="askPurge(s)">{{ t('chat.trashPurge') }}</button>
        </div>
      </div>
      <div v-if="trashTotal > TRASH_PAGE" class="row trash-pager">
        <button class="ghost" :disabled="!trashPage" @click="trashGo(trashPage - 1)">{{ t('tasks.prev') }}</button>
        <span class="small muted">{{ t('tasks.pageOf', { page: trashPage + 1, pages: trashPages() }) }}</span>
        <button class="ghost" :disabled="trashPage + 1 >= trashPages()" @click="trashGo(trashPage + 1)">{{ t('tasks.next') }}</button>
      </div>
    </div>
  </div>

  <div v-if="purgeTarget" class="modal-mask fit">
    <div class="modal purge-modal">
      <h2 class="confirm-title danger" style="margin: 0 0 10px"><UiIcon name="alert" :size="16" /> {{ t('chat.trashPurgeTitle') }}</h2>
      <p style="margin: 0 0 16px">{{ t('chat.trashPurgeText', { title: purgeTarget.title || t('chat.untitled') }) }}</p>
      <div class="row" style="justify-content: flex-end">
        <button class="ghost" :disabled="purging" @click="purgeTarget = null">{{ t('common.cancel') }}</button>
        <button class="danger" :disabled="purging" @click="confirmPurge">{{ t('chat.trashPurgeConfirm') }}</button>
      </div>
    </div>
  </div>

  <!-- Activity (ADR 0034): the scheduled tasks, background shells and AgentTasks
       that hang on this conversation, in one list. -->
  <div v-if="activityOpen && session" class="modal-mask fit">
    <div class="modal activity-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0; line-height: 1.2">{{ t('chat.activity') }}</h2>
        <span class="small muted">{{ t('chat.activityAlive', { n: activityCount }) }}</span>
        <span class="spacer"></span>
        <button class="ghost" @click="activityOpen = false">{{ t('common.close') }}</button>
      </div>
      <p v-if="activityError" class="error-text small" style="margin: 0 0 8px">{{ activityError }}</p>
      <div class="activity-list">
        <p v-if="!activityRows.length" class="muted" style="margin: 24px 0; text-align: center">{{ t('chat.activityEmpty') }}</p>
        <div v-for="row in activityRows" :key="row.key" class="activity-item" :class="{ ended: !row.alive }">
          <div class="activity-row" @click="toggleActivityRow(row)">
            <span class="activity-kind" :class="row.type"><UiIcon :name="ACT_ICONS[row.type]" :size="13" /> {{ t('chat.actKind_' + row.type) }}</span>
            <div class="activity-main">
              <div class="ellipsis" :class="{ mono: row.type === 'shell' }" :title="row.title">{{ row.title }}</div>
              <div class="small muted ellipsis">{{ actMeta(row) }}</div>
            </div>
            <span class="badge" :class="actTone(row)">{{ actStatusText(row) }}</span>
            <button v-if="row.alive || row.status === 'disabled'" type="button" class="link activity-cancel" :disabled="row.busy" @click.stop="cancelActivity(row)">{{ t('common.cancel') }}</button>
            <span v-else class="activity-cancel"></span>
          </div>
          <div v-if="activityExpanded === row.key" class="activity-detail">
            <template v-if="row.type === 'schedule'">
              <pre>{{ row.title }}</pre>
              <dl class="kv">
                <dt>{{ t('chat.actRule') }}</dt><dd class="mono">{{ scheduleRule(row) }}</dd>
                <dt>{{ t('chat.scheduleNextRun') }}</dt><dd>{{ fmtClock(row.alive ? row.next_run : 0) }}</dd>
                <dt>{{ t('chat.actLastFired') }}</dt><dd>{{ fmtClock(row.last_fired_at) }}</dd>
                <dt>ID</dt><dd class="mono">{{ row.id }}</dd>
              </dl>
            </template>
            <template v-else-if="row.type === 'shell'">
              <pre>{{ row.title }}</pre>
              <dl class="kv">
                <dt>ID</dt><dd class="mono">{{ row.id }} · {{ row.shell }}</dd>
                <dt>{{ t('chat.actStarted') }}</dt><dd>{{ fmtClock(row.created_at) }} · {{ actMeta(row) }}</dd>
              </dl>
              <div class="row" style="margin: 8px 0 4px">
                <strong class="small">{{ t('chat.actOutput') }}</strong>
                <button type="button" class="link small" :disabled="shellPeeks[row.id]?.loading" @click="peekShell(row)">{{ t('common.refresh') }}</button>
                <span v-if="shellPeeks[row.id]?.truncated" class="small muted">{{ t('chat.actTruncated') }}<template v-if="shellPeeks[row.id].path"> · <span class="mono">{{ shellPeeks[row.id].path }}</span></template></span>
              </div>
              <p v-if="shellPeeks[row.id]?.error" class="error-text small" style="margin: 0">{{ shellPeeks[row.id].error }}</p>
              <pre v-else class="activity-output">{{ shellPeeks[row.id]?.output || (shellPeeks[row.id]?.loading ? t('common.loading') : t('chat.actNoOutput')) }}</pre>
            </template>
            <template v-else>
              <pre>{{ row.instruction || row.title }}</pre>
              <dl class="kv">
                <dt>{{ t('chat.actReceipt') }}</dt><dd class="mono">{{ row.id }}</dd>
                <dt>{{ t('chat.actModels') }}</dt><dd :title="(row.models || []).join(' → ')">{{ modelsText(row.models) }}</dd>
                <dt>{{ t('chat.actStarted') }}</dt><dd>{{ fmtClock(row.started_at || row.created_at) }} · {{ actMeta(row) }}</dd>
              </dl>
              <a :href="'#/agents/tasks/' + row.id" class="small">{{ t('chat.actTrace') }} ▸</a>
            </template>
          </div>
        </div>
      </div>
    </div>
  </div>
  <div v-if="tuning && session" class="modal-mask fit">
    <div class="modal tuning-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0; line-height: 1.2">{{ t('chat.tuningTitle') }}</h2>
        <span class="spacer"></span>
        <button type="button" class="ghost marker-btn" :title="t('chat.markerHint')" @click="openMarkerPicker(session.id, $event)">
          {{ session.marker || t('chat.marker') }}
        </button>
        <button type="button" :disabled="saving" @click="saveTuning()">{{ t('common.save') }}</button>
        <button class="ghost" @click="tuning = false">{{ t('common.close') }}</button>
      </div>
      <label class="field">
        <span>{{ t('chat.infoName') }}</span>
        <input type="text" v-model="titleDraft" :placeholder="t('chat.untitled')" maxlength="200" />
      </label>
      <!-- 本对话的 agent（spec 0116 §6）：选了 agent 时开关与限额由它的配置接管，
           下面只列实际配置卡片；选回 main 恢复原表单。换下拉即换 agent（下一轮生效）。 -->
      <!-- 群聊不能切成单聊 agent（ADR 0121 v1 边界） -->
      <div v-if="!isTeam" class="field" :title="t('chat.agentPickHint')">
        <span>{{ t('chat.agentLabel') }}</span>
        <AgentTreeSelect :model-value="session.agent || MAIN_AGENT_NAME" :options="agentOptions" @change="tuneAgent" />
      </div>
      <template v-if="sessionIsAgent">
        <template v-if="!sessionRemote">
          <p v-if="agentInfo && agentInfo.status !== 'ok'" class="error-text small" style="margin: 0 0 6px">
            ⚠ {{ agentInfo.error || t('chat.agentInvalid') }}
          </p>
          <AgentConfigCard v-else-if="session.agent_config?.keys && Object.keys(session.agent_config.keys).length" :config="session.agent_config" />
          <p class="hint" style="margin: 0 0 6px">{{ t('chat.agentModelSwapHint') }}</p>
        </template>
      </template>
      <template v-else>
      <!-- 工具次数、对话时限、压缩阈值一行，1:1:2，一个「跟随默认」管三个，和创建对话的
           那一行相同（ADR 0059、0047）。对话时限原来是新建对话专属，现在这里也能改。 -->
      <div class="row limits-row">
        <label class="field" :title="t('chat.stepsHint')" style="flex: 1; min-width: 0; margin: 0">
          <span>{{ t('chat.maxSteps') }}</span>
          <input type="number" min="0" step="1" v-model.number="tuneLimits.steps" @input="tuneLimits.stepsFollow = false" />
        </label>
        <label class="field" :title="t('chat.timeoutHint')" style="flex: 1; min-width: 0; margin: 0">
          <span>{{ t('chat.timeout') }}</span>
          <input type="number" min="0" step="1" v-model.number="tuneLimits.timeout" @input="tuneLimits.timeoutFollow = false" />
        </label>
        <label class="field" :title="t('chat.thresholdHint')" style="flex: 2; min-width: 0; margin: 0">
          <span>{{ t('chat.threshold') }}</span>
          <div class="row" style="flex-wrap: nowrap; gap: 8px">
            <input type="range" min="20" max="95" step="1" style="flex: 1; min-width: 0" v-model.number="tuneLimits.pct"
                   @input="tuneLimits.pctFollow = false" />
            <output class="limits-pct">{{ tuneLimits.pct }}%</output>
          </div>
        </label>
      </div>
      <label class="row limits-follow" :title="t('chat.timeoutHint')">
        <input type="checkbox" :checked="tuneLimits.stepsFollow && tuneLimits.timeoutFollow && tuneLimits.pctFollow"
               @change="followLimits(tuneLimits, $event.target.checked)" />{{ followLimitsLabel(true) }}
      </label>
      <div class="tune-switch-grid">
        <label v-for="s in TUNE_SWITCHES" :key="s.key" class="row switch-row" :title="t(s.hint)">
          <input type="checkbox" v-model="tuneDraft[s.key]" />
          <span class="ellipsis"><strong>{{ t(s.label) }}</strong></span>
        </label>
      </div>
      <div v-if="tuneDraft.vision" class="vision-notes in-tuning">
        <p v-if="!hasVisionModel" class="warn-line"><UiIcon name="alert" :size="14" /> {{ t('chat.visionNoModel') }}</p>
        <p v-if="ocr" class="hint">{{ ocr.available ? t('chat.ocrOn') : t('chat.ocrOff') }}<code v-if="!ocr.available" class="mono">{{ ocr.install }}</code></p>
      </div>
      <label class="row switch-row" :title="t('chat.systemMcpSwitchHint')">
        <input type="checkbox" v-model="tuneDraft.system_mcp" />
        <span class="ellipsis"><strong>{{ t('chat.systemMcpSwitch') }}</strong></span>
        <span class="spacer"></span>
        <button type="button" class="ghost" @click.prevent.stop="openSubDialog('sysmcp')">{{ t('chat.viewList') }} ({{ systemMcp ? systemMcp.servers.length : 0 }})</button>
      </label>
      <label class="row switch-row" :title="t('chat.projectMcpSwitchHint')">
        <input type="checkbox" v-model="tuneDraft.project_mcp" />
        <span class="ellipsis"><strong>{{ t('chat.projectMcpSwitch') }}</strong></span>
        <span class="spacer"></span>
        <button type="button" class="ghost" @click.prevent.stop="openSubDialog('mcp')">{{ t('chat.viewList') }} ({{ projectMcp.length }})</button>
      </label>
      <label class="row switch-row" :title="t('chat.systemSwitchHint')">
        <input type="checkbox" v-model="tuneDraft.system" />
        <span class="ellipsis"><strong>{{ t('chat.systemSwitch') }}</strong></span>
        <span class="spacer"></span>
        <button type="button" class="ghost" @click.prevent.stop="openSubDialog('system')">{{ t('chat.viewList') }} ({{ systemSkills.length }})</button>
      </label>
      <label class="row switch-row" :title="t('chat.skillsSwitchHint')">
        <input type="checkbox" v-model="tuneDraft.skills" />
        <span class="ellipsis"><strong>{{ t('chat.skillsSwitch') }}</strong></span>
        <span class="spacer"></span>
        <button type="button" class="ghost" @click.prevent.stop="openSubDialog('skills')">{{ t('chat.viewList') }} ({{ projectSkills.length }})</button>
      </label>
      <div class="row" style="margin-top: 8px">
        <button class="ghost" @click="refreshSession">{{ t('chat.refresh') }}</button>
        <span class="hint">{{ t('chat.refreshHint') }}</span>
      </div>
      <dl v-if="paths" class="info-grid">
        <dt>{{ t('chat.pathsProjectSkills') }}</dt>
        <dd class="mono ellipsis" :title="(paths.project_skills_dirs || []).join('\n')">{{ (paths.project_skills_dirs || []).join(' , ') }}</dd>
        <dt>{{ t('chat.pathsMcpJson') }}</dt>
        <dd class="mono ellipsis" :title="paths.mcp_json">
          {{ paths.mcp_json }}<span v-if="!paths.mcp_json_exists" class="hint"> · {{ t('chat.pathsMcpJsonMissing') }}</span>
        </dd>
      </dl>
      </template>
      <!-- sub-dialog: the list behind one of the switches, so the main dialog
           stays short no matter how many entries the project declares -->
      <div v-if="subDialog" class="modal-mask fit">
        <div class="modal" style="max-height: 72vh; overflow: auto; min-width: 460px">
          <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
            <h3 style="margin: 0">{{ subDialog === 'mcp' ? t('chat.projectMcpSwitch') : subDialog === 'sysmcp' ? t('chat.systemMcpSwitch') : subDialog === 'skills' ? t('chat.skillsSwitch') : t('chat.systemSwitch') }}</h3>
            <span class="spacer"></span>
            <button class="ghost" @click="subDialog = ''">{{ t('common.close') }}</button>
          </div>
          <template v-if="subDialog === 'mcp'">
            <p v-if="!projectMcp.length" class="muted small">{{ t('chat.noProjectMcp') }}</p>
            <div v-for="s in projectMcp" :key="s.name" class="row switch-row" :title="s.config.type === 'http' ? s.config.url : [s.config.command, ...(s.config.args || [])].join(' ')">
              <span class="badge" :class="s.state">{{ t('downstream.states.' + s.state) }}</span>
              <span><span class="mono">{{ s.name }}</span><span class="hint">{{ s.error || (s.tools.length ? s.tools.map((x) => 'mcp__' + s.name + '__' + x.name).join(', ') : '') }}</span></span>
            </div>
          </template>
          <template v-else-if="subDialog === 'sysmcp'">
            <p class="hint" style="margin: 0 0 4px">{{ t('chat.mcpServers') }}</p>
            <p v-if="!systemMcp.servers.length" class="muted small">{{ t('common.none') }}</p>
            <div v-for="s in systemMcp.servers" :key="s.id" class="row switch-row" :title="s.config.type === 'http' ? s.config.url : [s.config.command, ...(s.config.args || [])].join(' ')">
              <span class="badge" :class="s.state">{{ t('downstream.states.' + s.state) }}</span>
              <span><span class="mono">{{ s.name }}</span><span class="hint">{{ s.error || (s.tools.length ? s.tools.map((x) => 'mcp__' + s.name + '__' + x.name).join(', ') : '') }}</span></span>
            </div>
          </template>
          <template v-else>
            <p v-if="!(subDialog === 'skills' ? projectSkills : systemSkills).length" class="muted small">
              {{ subDialog === 'skills' ? t('chat.noSkills') : t('chat.noSystemSkills') }}
            </p>
            <label v-for="s in (subDialog === 'skills' ? projectSkills : systemSkills)" :key="s.name" class="row switch-row" :title="s.path">
              <input type="checkbox" :checked="skillOn(s)" :disabled="subDialog === 'skills' ? !draft.skills : !draft.system" @change="toggleSkill(s)" />
              <span><span class="mono">{{ s.name }}</span><span class="hint">{{ s.description || s.path }}</span></span>
            </label>
          </template>
        </div>
      </div>
    </div>
  </div>

  <!-- the cache-reset warning (ADR 0032): shown when saving would change any
       switch that reaches the next turn's prompt (tools or system prompt) -->
  <div v-if="cacheWarn" class="modal-mask fit">
    <div class="modal" style="max-width: 480px" role="alertdialog">
      <h2 class="confirm-title danger" style="margin: 0 0 10px"><UiIcon name="alert" :size="16" /> {{ t('chat.cacheWarnTitle') }}</h2>
      <p style="margin: 0 0 8px">{{ t('chat.cacheWarnText', { names: draftChangedNames().join('、') }) }}</p>
      <p class="hint" style="margin: 0 0 16px">{{ t('chat.cacheWarnHint') }}</p>
      <div class="row" style="justify-content: flex-end">
        <button class="ghost" :disabled="saving" @click="cacheWarn = false">{{ t('common.cancel') }}</button>
        <button class="danger" :disabled="saving" @click="saveTuning(true)">{{ t('chat.cacheWarnConfirm') }}</button>
      </div>
    </div>
  </div>

  <!-- 局域网 http 打开时开启浏览器开关的引导（ADR 0060） -->
  <div v-if="voiceGuideOpen" class="modal-mask fit">
    <div class="modal voice-guide" style="max-width: 560px" role="dialog" aria-modal="true">
      <h2 style="margin: 0 0 10px; display: inline-flex; align-items: center; gap: 6px"><UiIcon name="mic" :size="16" /> {{ t('chat.voiceGuideTitle') }}</h2>
      <p style="margin: 0 0 10px">{{ t('chat.voiceGuideWhy') }}</p>
      <ol v-if="micGuide" class="voice-guide-steps">
        <li>{{ t('chat.voiceGuideStep1') }}
          <div class="voice-guide-copy"><code>{{ micGuide.flag }}</code>
            <button type="button" class="ghost" @click="copyGuideText(micGuide.flag)">{{ guideCopied === micGuide.flag ? t('common.copied') : t('common.copy') }}</button></div>
        </li>
        <li>{{ t('chat.voiceGuideStep2') }}
          <div class="voice-guide-copy"><code>{{ micGuide.origin }}</code>
            <button type="button" class="ghost" @click="copyGuideText(micGuide.origin)">{{ guideCopied === micGuide.origin ? t('common.copied') : t('common.copy') }}</button></div>
        </li>
        <li>{{ t('chat.voiceGuideStep3') }}</li>
        <li>{{ t('chat.voiceGuideStep4') }}</li>
      </ol>
      <p v-if="micGuide" class="hint" style="margin: 0 0 16px">{{ t('chat.voiceGuideIpNote') }}</p>
      <template v-else>
        <p style="margin: 0 0 8px">{{ t('chat.voiceGuideOtherBrowser') }}</p>
        <div class="voice-guide-copy" style="margin-bottom: 16px"><code>{{ panelOrigin }}</code>
          <button type="button" class="ghost" @click="copyGuideText(panelOrigin)">{{ guideCopied === panelOrigin ? t('common.copied') : t('common.copy') }}</button></div>
      </template>
      <div class="row" style="justify-content: flex-end">
        <button type="button" @click="voiceGuideOpen = false">{{ t('common.close') }}</button>
      </div>
    </div>
  </div>

  <!-- the same warning in front of the composer's "Turn on" for images (ADR 0032, 0053) -->
  <div v-if="visionWarn" class="modal-mask fit">
    <div class="modal" style="max-width: 480px" role="alertdialog">
      <h2 class="confirm-title danger" style="margin: 0 0 10px"><UiIcon name="alert" :size="16" /> {{ t('chat.cacheWarnTitle') }}</h2>
      <p style="margin: 0 0 8px">{{ t('chat.cacheWarnText', { names: t('chat.visionSwitch') }) }}</p>
      <p class="hint" style="margin: 0 0 16px">{{ t('chat.cacheWarnHint') }}</p>
      <div class="row" style="justify-content: flex-end">
        <button class="ghost" :disabled="saving" @click="visionWarn = false">{{ t('common.cancel') }}</button>
        <button class="danger" :disabled="saving" @click="confirmEnableVision">{{ t('chat.cacheWarnConfirm') }}</button>
      </div>
    </div>
  </div>

  <div v-if="info" class="modal-mask fit">
    <div class="modal info-modal">
      <div class="row" style="margin-bottom: 10px; flex-wrap: nowrap">
        <h2 style="margin: 0">{{ t('chat.infoTitle') }}</h2>
        <span class="spacer"></span>
        <button class="ghost" @click="info = null">{{ t('common.close') }}</button>
      </div>
      <p v-if="info.loading" class="muted">{{ t('common.loading') }}</p>
      <template v-else>
        <dl class="info-grid">
          <dt>{{ t('chat.infoName') }}</dt><dd class="ellipsis" :title="info.title">{{ info.title || t('chat.untitled') }}</dd>
          <dt>{{ t('chat.infoId') }}</dt><dd class="mono ellipsis">{{ info.id }}</dd>
          <dt>{{ t('chat.infoCreated') }}</dt><dd>{{ fmtTime(info.created_at) }}</dd>
          <dt>{{ t('chat.infoUpdated') }}</dt><dd>{{ fmtTime(info.updated_at) }}</dd>
          <dt>{{ t('chat.infoTurns') }}</dt><dd>{{ info.turns }}</dd>
          <dt>{{ t('chat.infoRounds') }}</dt><dd>{{ info.rounds }}</dd>
          <dt>{{ t('chat.infoToolCalls') }}</dt><dd>{{ info.tool_calls }}</dd>
          <dt>{{ t('detail.tokens') }}</dt><dd>{{ info.prompt_tokens.toLocaleString() }} / {{ info.completion_tokens.toLocaleString() }}</dd>
          <template v-if="toolBreakdown">
            <dt>{{ t('chat.infoByTool') }}</dt><dd class="wide clamp mono small" :title="toolBreakdown">{{ toolBreakdown }}</dd>
          </template>
          <dt>{{ t('detail.cwd') }}</dt><dd class="wide mono ellipsis" :title="info.cwd">{{ info.cwd }}</dd>
          <dt>{{ t('chat.infoModels') }}</dt><dd class="wide clamp" :title="info.models.join(', ')">{{ info.models.length ? info.models.join(', ') : '—' }}</dd>
          <dt>{{ t('chat.infoTools') }}</dt><dd class="wide clamp mono small" :title="info.tools.join(', ')">{{ info.tools.join(', ') }}</dd>
        </dl>
        <div class="row" style="margin: 12px 0 6px; flex-wrap: nowrap">
          <h3 style="margin: 0; white-space: nowrap">{{ t('tasks.promptPreview') }}<span v-if="info.preview_tokens" class="muted small" style="font-weight: 400"> · {{ t('tasks.previewTokens', { n: info.preview_tokens.toLocaleString() }) }}</span></h3>
          <span class="hint ellipsis" style="margin: 0; flex: 1 1 0; min-width: 0" :title="t('chat.infoPromptHint')">{{ t('chat.infoPromptHint') }}</span>
          <button class="ghost" style="flex: none" @click="copyInfoPrompt">{{ infoCopied ? t('common.copied') : t('common.copy') }}</button>
        </div>
        <PromptSections :sections="infoSections" />
      </template>
    </div>
  </div>

  <TeamTraceModal :row="traceRow" :turn="traceTurn" :status="traceStatus" :error="traceError" :live="live"
                  :mentions="mentionMap" @close="closeTeamTrace" @retry="loadTeamTrace(traceRow?.task_id)" @diff="openDiff" />
  <DiffModal :call="diffCall" @close="closeDiff" />
  <!-- 共享文件预览层（票 11）：回复链接、上传胶囊与用户消息胶囊共用一份 -->
  <SharedFilePreview v-if="preview" :share-id="preview.shareId" :path="preview.path" :size="preview.size"
                     :public-url="publicUrl" @close="closeSharedPreview" />
</template>
