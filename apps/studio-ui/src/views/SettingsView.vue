<script setup lang="ts">
/** One subject at a time, and beside it for every subject how things stand:
 *  most visits are to see whether something is right, not to change it. */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { AppWindow, Bot, CircleCheck, Palette } from 'lucide-vue-next'
import { api, ApiError } from '../api/client'
import AboutBox from '../components/AboutBox.vue'
import AiBadge from '../components/AiBadge.vue'
import AiChecks, { type AiCheck } from '../components/AiChecks.vue'
import ChatGptLogin from '../components/ChatGptLogin.vue'
import InstallClaude from '../components/InstallClaude.vue'
import { theme } from '../composables/uiPrefs'
import { currentLocale, LOCALES, setLocale, type LocaleCode } from '../i18n'
import { useAiStore } from '../stores/ai'

const { t } = useI18n()
const route = useRoute()
const ai = useAiStore()

interface LlmSettings {
  provider: string
  model: string
  base_url: string
  temperature: number
  max_tokens: number
  providers: string[]
  api_keys_set: Record<string, boolean>
  api_key_sources: Record<string, string | null>
}

// how each choice is paid for decides where it is listed
const GROUPS = [
  { id: 'plan', providers: ['chatgpt', 'claude_code'] },
  { id: 'api', providers: ['anthropic', 'openai', 'custom'] },
  { id: 'none', providers: ['mock'] },
] as const
const PLAN = ['chatgpt', 'claude_code']
const KEY_ENV: Record<string, string> = {
  anthropic: 'ANTHROPIC_API_KEY', openai: 'OPENAI_API_KEY', custom: 'MITY_LLM_API_KEY',
}

const settings = ref<LlmSettings | null>(null)
const apiKey = ref('')
const message = ref('')
const failed = ref(false)
const busy = ref(false)
const models = ref<string[]>([])
const typeModel = ref(false)       // the list lacks the model you want

/** Once an AI answers, the others only stand in the way. */
const all = ref(false)
const showAll = computed(() => all.value || !ai.active || ai.blocked)
const groups = computed(() => GROUPS
  .map((g) => ({ id: g.id, providers: g.providers.filter((p) => settings.value?.providers.includes(p)
    && (showAll.value || p === provider.value)) }))
  .filter((g) => g.providers.length))
const provider = computed(() => settings.value?.provider ?? 'mock')
const needsKey = computed(() => provider.value in KEY_ENV)
const keySource = computed(() => settings.value?.api_key_sources?.[provider.value] ?? null)
const keyStatus = computed(() => {
  if (!settings.value?.api_keys_set?.[provider.value]) return t('settings.noKey')
  return keySource.value === 'stored' ? t('settings.keyStored') : t('settings.keyFromEnv', { env: keySource.value })
})
/** Someone who pays for Claude looks for it here: say where it does work. */
const claudeElsewhere = computed(() => !!settings.value && !settings.value.providers.includes('claude_code'))

function say(text: string, bad = false) { message.value = text; failed.value = bad }

async function loadModels() {
  const s = settings.value
  models.value = []
  const asked = provider.value
  if (!s || s.provider === 'mock' || (s.provider === 'custom' && !s.base_url)) return
  try {
    const { models: list } = await api.get<{ models: string[] }>(
      `/settings/llm/models?provider=${asked}&base_url=${encodeURIComponent(s.base_url)}`)
    if (provider.value !== asked) return     // another AI was chosen meanwhile
    models.value = list
  } catch { if (provider.value !== asked) return /* typing the name still works */ }
  typeModel.value = !models.value.length || (!!s.model && !models.value.includes(s.model))
  if (!s.model && models.value.length) s.model = models.value[0]
}

async function save(quiet = false) {
  const s = settings.value
  if (!s) return
  busy.value = true
  try {
    const saved = await api.put<LlmSettings>('/settings/llm', {
      provider: s.provider, model: s.model, base_url: s.base_url,
      temperature: s.temperature, max_tokens: s.max_tokens,
      ...(apiKey.value ? { api_key: apiKey.value } : {}),
    })
    if (provider.value !== saved.provider) return
    settings.value = saved
    if (apiKey.value) { apiKey.value = ''; await loadModels() }
    if (!quiet) say(t('settings.saved'))
  } catch (e) { say(String(e), true) } finally {
    busy.value = false
    await ai.refresh()
  }
}

/** Choosing is using: there is no separate save to forget. */
async function choose(p: string) {
  const s = settings.value
  if (!s || s.provider === p) return
  all.value = true           // the list must not fold up under the mouse
  s.provider = p
  s.model = ''
  apiKey.value = ''
  say('')
  await loadModels()
  if (provider.value === p) await save(true)
}

async function onChatGptChange() {
  await loadModels()
  await save(true)
}

async function testConnection() {
  busy.value = true
  say(t('settings.testing'))
  try {
    const r = await api.post<{ ok: boolean; message: string }>('/settings/llm/test')
    say(r.ok ? t('settings.testOk') : r.message, !r.ok)
  } catch (e) { say(String(e), true) } finally { busy.value = false }
  void ai.refresh()
}
// back from installing something or signing in elsewhere: look again
const lookAgain = () => { void ai.refresh(); loadAiApps(); loadChecks() }
onMounted(() => window.addEventListener('focus', lookAgain))
onUnmounted(() => window.removeEventListener('focus', lookAgain))

// --- outside AI apps that may drive the studio over MCP ---
interface AiApp { id: string; name: string; installed: boolean; connected: boolean }
const aiApps = ref<AiApp[]>([])
const loadAiApps = () => {
  api.get<AiApp[]>('/settings/ai-apps').then((a) => { aiApps.value = a }).catch(() => {})
}
const checks = ref<AiCheck[]>([])
const checksError = ref('')
const loadChecks = () => {
  api.get<AiCheck[]>('/settings/ai-checks').then((c) => { checks.value = c; checksError.value = '' })
    .catch((e) => { checksError.value = String(e) })
}
const appBusy = ref('')
const appMessage = ref('')

async function toggleApp(app: AiApp) {
  const connect = !app.connected
  appBusy.value = app.id
  appMessage.value = ''
  try {
    aiApps.value = await api.put<AiApp[]>(`/settings/ai-apps/${app.id}`, { connected: connect })
    appMessage.value = t(connect ? 'settings.aiDone' : 'settings.aiRemoved', { name: app.name })
  } catch (e) {
    appMessage.value = e instanceof ApiError ? String(e.detail) : String(e)
  } finally { appBusy.value = '' }
  loadChecks()
}

const locale = ref<LocaleCode>(currentLocale())
const showAbout = ref(false)

// --- which subject is open, in the address: /settings#ai ---
interface Subject { id: string; icon: unknown; label: string; state: string; bad?: boolean }
const subjects = computed<Subject[]>(() => {
  const chat = ai.chat
  const wrong = checks.value.filter((c) => !c.ok && !c.optional).length
  const may = aiApps.value.filter((a) => a.connected).map((a) => a.name)
  return [
    { id: 'ai', icon: Bot, label: t('settings.nav.ai'), bad: ai.blocked,
      state: !chat ? '' : ai.blocked ? t('settings.notReady') : t(`settings.p.${chat.provider}.name`) },
    { id: 'apps', icon: AppWindow, label: t('settings.nav.apps'), state: may.join(', ') || t('settings.nobody') },
    { id: 'checks', icon: CircleCheck, label: t('settings.nav.checks'), bad: wrong > 0,
      state: !checks.value.length ? '' : wrong ? t('settings.attention', { n: wrong }, wrong) : t('checks.allGood') },
    { id: 'display', icon: Palette, label: t('settings.nav.display'),
      state: `${LOCALES.find((l) => l.code === locale.value)?.label} · ${t('settings.' + theme.value)}` },
  ]
})
const open = computed(() => {
  const id = route.hash.slice(1)
  return ['ai', 'apps', 'checks', 'display'].includes(id) ? id : 'ai'
})

onMounted(async () => {
  void ai.refresh()
  loadAiApps()
  loadChecks()
  try {
    settings.value = await api.get<LlmSettings>('/settings/llm')
    void loadModels()
  } catch (e) { say(String(e), true) }
})

// where each AI app comes from: the makers' own pages
const GET: Record<string, string> = {
  claude: 'https://claude.com/download',
  chatgpt: 'https://developers.openai.com/codex',
  antigravity: 'https://antigravity.google/download',
}
</script>

<template>
  <div class="settings">
    <div class="side">
      <h1>{{ t('nav.settings') }}</h1>
      <nav :aria-label="t('nav.settings')">
        <RouterLink v-for="x in subjects" :key="x.id" :to="{ hash: '#' + x.id }" replace :class="{ here: open === x.id }"
                    :aria-current="open === x.id ? 'true' : undefined">
          <component :is="x.icon" :size="18" aria-hidden="true" />
          <span class="txt"><strong>{{ x.label }}</strong><span class="note" :class="{ wrong: x.bad }">{{ x.state }}</span></span>
        </RouterLink>
      </nav>
    </div>

    <section v-if="open === 'ai'" class="panel">
      <h2>{{ t('settings.whoTitle') }}</h2>
      <p class="note">{{ t('settings.whoBlurb') }}</p>
      <AiBadge v-if="ai.active" no-link />
      <fieldset v-for="g in groups" :key="g.id" :disabled="busy">
        <legend v-if="showAll">{{ t(`settings.group.${g.id}`) }}</legend>
        <template v-for="p in g.providers" :key="p">
          <label v-if="showAll" class="choice" :class="{ on: provider === p }">
            <input type="radio" name="provider" :value="p" :checked="provider === p" @change="choose(p)" />
            <span class="txt"><strong>{{ t(`settings.p.${p}.name`) }}</strong>
              <span class="note">{{ t(`settings.p.${p}.note`) }}</span></span>
            <span v-if="provider === p" class="used" :class="{ not: ai.blocked }">
              {{ ai.blocked ? t('settings.notReady') : t('settings.inUse') }}</span>
          </label>
          <div v-if="provider === p && p !== 'mock' && settings" class="setup" :class="{ under: showAll }">
            <ChatGptLogin v-if="p === 'chatgpt'" @change="onChatGptChange" />
            <p v-if="p === 'chatgpt' && !ai.blocked" class="note">{{ t('settings.gptWhere') }}
              <a href="https://chatgpt.com/settings/usage" target="_blank" rel="noopener">{{ t('settings.gptUsage') }}</a></p>
            <details v-if="p === 'claude_code' && ai.blocked" open>
              <summary>{{ t('settings.howInstall') }}</summary>
              <InstallClaude :next="t('settings.installThenTest')" :note="t('settings.installClaudeOther')" />
            </details>
            <label v-if="p === 'custom'" class="field">{{ t('settings.baseUrl') }}
              <input v-model="settings.base_url" placeholder="http://localhost:11434/v1" @change="loadModels" />
              <span>{{ t('settings.urlExamples') }}</span></label>
            <label v-if="needsKey" class="field">{{ t('settings.apiKey') }}: {{ keyStatus }}
              <input v-model="apiKey" type="password" autocomplete="off" :placeholder="t('settings.keyPastePh')" />
              <span>{{ t('settings.keyPrivate', { env: KEY_ENV[p] }) }}</span></label>
            <label v-if="!PLAN.includes(p) || models.length" class="field">{{ t('settings.model') }}
              <select v-if="!typeModel && models.length" v-model="settings.model" @change="save()">
                <option v-for="m in models" :key="m" :value="m">{{ m }}</option></select>
              <input v-else v-model="settings.model" @change="save()" /></label>
            <button v-if="models.length && !PLAN.includes(p)" class="link" @click="typeModel = !typeModel">
              {{ typeModel ? t('settings.pickFromList') : t('settings.typeManually') }}</button>
            <details v-if="!PLAN.includes(p)">
              <summary>{{ t('settings.advanced') }}</summary>
              <div class="row">
                <label class="field">{{ t('settings.temperature') }}
                  <input v-model.number="settings.temperature" type="number" min="0" max="1" step="0.1" /></label>
                <label class="field">{{ t('settings.maxTokens') }}
                  <input v-model.number="settings.max_tokens" type="number" min="256" max="64000" /></label>
              </div>
            </details>
            <div class="row">
              <button v-if="!PLAN.includes(p)" class="primary" :disabled="busy" @click="save()">{{ t('common.save') }}</button>
              <button :disabled="busy || (ai.blocked && p !== 'claude_code')" @click="testConnection">{{ t('settings.testConnection') }}</button>
            </div>
          </div>
        </template>
        <p v-if="g.id === 'plan' && claudeElsewhere && showAll" class="note">{{ t('settings.claudeElsewhere') }}
          <RouterLink :to="{ hash: '#apps' }" replace>{{ t('settings.nav.apps') }}</RouterLink></p>
      </fieldset>
      <button v-if="settings && !showAll" class="other" @click="all = true">{{ t('settings.chooseOther') }}</button>
      <p v-if="message" :class="failed ? 'err-box' : 'note'" role="status">{{ message }}</p>
    </section>

    <section v-else-if="open === 'apps'" class="panel">
      <h2>{{ t('settings.outsideTitle') }}</h2>
      <p class="note">{{ t('settings.outsideBlurb') }}</p>
      <div v-for="a in aiApps" :key="a.id" class="app">
        <span class="txt"><strong>{{ a.name }}</strong><span class="note">
          {{ a.connected ? t('settings.aiConnected') : a.installed ? t('settings.aiNotConnected') : t('settings.aiMissing') }}</span>
          <details v-if="!a.installed && !a.connected && a.id === 'claude_code'">
            <summary>{{ t('settings.howInstall') }}</summary>
            <InstallClaude :next="t('settings.installBack')" :note="t('settings.installClaudeInApp')" />
          </details>
          <details v-else-if="!a.installed && !a.connected && GET[a.id]">
            <summary>{{ t('settings.howInstall') }}</summary>
            <ol>
              <li>{{ t('settings.installGet', { name: a.name }) }}</li>
              <li>{{ t('settings.installBack') }}</li>
            </ol>
            <a :href="GET[a.id]" target="_blank" rel="noopener">{{ t('settings.installPage', { name: a.name }) }}</a>
          </details></span>
        <button v-if="a.installed || a.connected" :disabled="appBusy !== ''" @click="toggleApp(a)">
          {{ appBusy === a.id ? t('settings.aiBusy') : a.connected ? t('settings.aiDisconnect') : t('settings.aiConnect') }}</button>
      </div>
      <p v-if="appMessage" class="note" role="status">{{ appMessage }}</p>
    </section>

    <section v-else-if="open === 'checks'" class="panel">
      <h2>{{ t('checks.title') }}</h2>
      <AiChecks :checks="checks" />
      <p v-if="checksError" class="err-box" role="alert">{{ checksError }}</p>
    </section>

    <section v-else class="panel">
      <h2>{{ t('settings.appTitle') }}</h2>
      <div class="row">
        <label class="field">{{ t('nav.language') }}
          <select v-model="locale" @change="setLocale(locale)">
            <option v-for="l in LOCALES" :key="l.code" :value="l.code">{{ l.label }}</option></select></label>
        <label class="field">{{ t('settings.theme') }}
          <select v-model="theme">
            <option value="dark">{{ t('settings.dark') }}</option>
            <option value="light">{{ t('settings.light') }}</option></select></label>
        <button class="about" @click="showAbout = true">{{ t('about.title') }}</button>
      </div>
    </section>
    <AboutBox v-if="showAbout" @close="showAbout = false" />
  </div>
</template>

<style scoped>
.settings { padding: 28px 24px 48px; max-width: 1020px; margin: 0 auto; display: grid; grid-template-columns: 260px minmax(0, 1fr); gap: 24px; align-items: start; }
h1 { margin: 0 0 14px; font-size: var(--font-xl); }
nav { display: flex; flex-direction: column; gap: 4px; }
nav a { display: flex; gap: 12px; align-items: center; padding: 10px 12px; border-radius: var(--radius-lg); color: var(--text); text-decoration: none; }
nav a:hover { background: var(--bg-panel); }
nav a.here { background: var(--bg-elevated); box-shadow: inset 3px 0 var(--accent); }
nav svg { flex: none; color: var(--text-dim); }
nav .here svg { color: var(--accent); }
nav strong { font-size: var(--font-md); font-weight: 600; }
.wrong { color: var(--err); }
.other { align-self: flex-start; }
h2 { margin: 0; font-size: var(--font-lg); }
section { padding: 20px 22px; display: flex; flex-direction: column; gap: 14px; }
fieldset { border: 0; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; min-width: 0; }
legend { padding: 0 0 6px; font-size: var(--font-sm); font-weight: 600; color: var(--text-dim); }
.choice { display: flex; align-items: center; gap: 12px; padding: 11px 14px; border: 1px solid var(--field-border); border-radius: var(--radius-lg); cursor: pointer; }
.choice:hover { background: var(--bg-elevated); }
.choice.on { border-color: var(--accent); background: var(--bg-elevated); }
.txt { flex: 1; display: flex; flex-direction: column; gap: 2px; }
.used { font-size: var(--font-xs); font-weight: 600; color: var(--ok); }
.used.not { color: var(--err); }
.setup.under { margin: 0 0 8px 20px; padding: 4px 0 4px 16px; border-left: 2px solid var(--accent); }
.setup { display: flex; flex-direction: column; gap: 12px; align-items: stretch; }
.setup .link { align-self: flex-start; }
.row { display: flex; gap: 12px; align-items: flex-end; flex-wrap: wrap; }
.app ol { margin: 6px 0; padding-left: 20px; display: flex; flex-direction: column; gap: 4px; }
.app code { user-select: all; overflow-wrap: anywhere; }
.app details { font-size: var(--font-sm); }
.app { display: flex; align-items: center; gap: 12px; padding: 8px 0; border-top: 1px solid var(--border); }
@media (max-width: 860px) {
  .settings { grid-template-columns: minmax(0, 1fr); gap: 16px; }
  nav { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); }
}
</style>
