<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { lang, setLang, t } from './i18n'
import { api, auth, assistantOn, login, loginBlocked, logout, restoreLogin } from './api'
import { normalizeHash } from './agentRoutes'
import { THEME_MODES, setTheme, theme } from './theme'
import brandIcon from './assets/mrouteagent.png'
import Chat from './views/Chat.vue'
import Stats from './views/Stats.vue'
import Models from './views/Models.vue'
import Agents from './views/Agents.vue'
import Settings from './views/Settings.vue'
import Memory from './views/Memory.vue'
import Integrations from './views/Integrations.vue'
import Assistants from './views/Assistants.vue'
import ImageLightbox from './components/ImageLightbox.vue'
import ConfirmDialog from './components/ConfirmDialog.vue'
import UiIcon from './components/UiIcon.vue'

const THEME_ICONS = { auto: 'monitor', light: 'sun', dark: 'moon' }

// The integration page is a tab only while some token is ticked for "API
// access" (meta.api_enabled, ADR 0145), the assistant page while the
// sentinel is on (ADR 0073); the /meta read here covers page load/login.
// 任务与 MCP 服务并入「智能体」页（ADR 0144）：顶栏不再有这两个入口。
// 顶栏顺序（ADR 0145 修订，2027-01-02 校正）：「智能体」紧挨在「模型设置」前面：
// 对话 / 接入* / 值守* / 记忆 / 统计 / 智能体 / 模型设置 / 系统设置
const apiOn = ref(false)
const tabs = computed(() => ['chat', ...(apiOn.value ? ['integrations'] : []),
                             ...(assistantOn.value ? ['assistants'] : []),
                             'memory', 'stats', 'agents', 'models', 'settings'])
const views = { integrations: Integrations, assistants: Assistants, memory: Memory, stats: Stats, models: Models, settings: Settings }
watch(auth, async (state) => {
  if (state !== 'in') return
  try {
    const meta = await api.get('/meta')
    apiOn.value = meta.api_enabled === undefined ? !!meta.integrations_enabled : !!meta.api_enabled
    assistantOn.value = !!meta.assistant_enabled
  } catch {}
}, { immediate: true })

// Nothing of the panel is rendered until a valid access token has been entered.
const tokenInput = ref('')
const loginError = ref('')
const loggingIn = ref(false)
async function submitLogin() {
  const token = tokenInput.value.trim()
  if (!token || loggingIn.value) return
  loggingIn.value = true
  loginError.value = ''
  try {
    if (await login(token)) tokenInput.value = ''
    else loginError.value = loginBlocked.value ? t('login.panelOnly') : t('login.invalid')
  } catch (e) {
    loginError.value = t('login.unreachable', { error: e.message })
  } finally {
    loggingIn.value = false
  }
}

const hash = ref(location.hash)
// 旧地址（#/tasks、#/mcp、#/settings/agents、#/settings/task、#/settings/a2a）
// 与 #/agents/servers、未知页签就地改写（ADR 0144 §6）：replaceState 让后退
// 不回到旧地址，改写后同步取新 hash，首帧即渲染新页。
const onHash = () => {
  const to = normalizeHash(location.hash)
  if (to) history.replaceState(null, '', to)
  hash.value = location.hash
}
onMounted(() => {
  onHash()
  window.addEventListener('hashchange', onHash)
  setLang(lang.value)
  restoreLogin()
})
onUnmounted(() => window.removeEventListener('hashchange', onHash))

// Routes: #/chat, #/chat/<session id>, #/agents/<tab>, #/agents/tasks/<receipt>,
// #/memory, #/models, #/settings, #/settings/<section>, …
const route = computed(() => {
  const parts = hash.value.replace(/^#\/?/, '').split('/').filter(Boolean)
  const tab = tabs.value.includes(parts[0]) ? parts[0] : 'chat'
  return { tab,
           id: tab === 'chat' ? parts[1] : tab === 'agents' && parts[1] === 'tasks' ? parts[2] : undefined,
           sub: tab === 'settings' || tab === 'memory' ? parts[1] : undefined,
           agentsTab: tab === 'agents' ? (parts[1] || 'custom') : undefined }
})
</script>

<template>
  <div v-if="auth !== 'in'" class="login">
    <form v-if="auth === 'out'" class="card login-card" @submit.prevent="submitLogin">
      <div class="brand">
        <img class="brand-logo" :src="brandIcon" alt="" />
        <span>MRouteAgent</span>
      </div>
      <p class="hint">{{ t('login.prompt') }}</p>
      <input v-model="tokenInput" type="password" class="mono" placeholder="nat_…" autocomplete="current-password" autofocus />
      <p v-if="loginError || loginBlocked" class="login-error">{{ loginError || t('login.panelOnly') }}</p>
      <div class="login-actions">
        <span class="row">
          <button type="button" class="ghost" @click="setLang(lang === 'zh' ? 'en' : 'zh')">{{ lang === 'zh' ? 'English' : '中文' }}</button>
          <span class="theme-switch" role="group" :aria-label="t('theme.' + theme)">
            <button v-for="m in THEME_MODES" :key="m" type="button" class="theme-opt" :class="{ on: theme === m }"
                    :title="t('theme.' + m)" :aria-label="t('theme.' + m)" :aria-pressed="theme === m" @click="setTheme(m)">
              <UiIcon :name="THEME_ICONS[m]" :size="14" />
            </button>
          </span>
        </span>
        <button type="submit" :disabled="!tokenInput.trim() || loggingIn">{{ t('login.enter') }}</button>
      </div>
    </form>
  </div>
  <template v-else>
    <header class="topbar">
      <div class="brand">
        <img class="brand-logo" :src="brandIcon" alt="" />
        <span>MRouteAgent</span>
      </div>
      <nav>
        <a v-for="tab in tabs" :key="tab" :href="'#/' + tab" :class="{ active: route.tab === tab }">{{ t('nav.' + tab) }}</a>
      </nav>
      <span class="row topbar-actions">
        <span class="theme-switch" role="group" :aria-label="t('theme.' + theme)">
          <button v-for="m in THEME_MODES" :key="m" type="button" class="theme-opt" :class="{ on: theme === m }"
                  :title="t('theme.' + m)" :aria-label="t('theme.' + m)" :aria-pressed="theme === m" @click="setTheme(m)">
            <UiIcon :name="THEME_ICONS[m]" :size="14" />
          </button>
        </span>
        <button class="ghost lang" @click="setLang(lang === 'zh' ? 'en' : 'zh')">{{ lang === 'zh' ? 'English' : '中文' }}</button>
        <button class="ghost logout" @click="logout(); loginBlocked = false">{{ t('login.logout') }}</button>
      </span>
    </header>
    <main :class="{ wide: route.tab === 'chat' || route.tab === 'assistants' }">
      <Chat v-if="route.tab === 'chat'" :id="route.id" />
      <Agents v-else-if="route.tab === 'agents'" :tab="route.agentsTab" :id="route.id" />
      <component :is="views[route.tab]" v-else :sub="route.sub" />
    </main>
    <ImageLightbox />
  </template>
  <!-- The panel's one confirmation dialog (ADR 0089): every page asks through it. -->
  <ConfirmDialog />
</template>
