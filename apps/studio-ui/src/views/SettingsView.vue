<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api, ApiError } from '../api/client'
import ChatGptLogin from '../components/ChatGptLogin.vue'

const { t } = useI18n()

interface LlmSettings {
  provider: string
  model: string
  base_url: string
  temperature: number
  max_tokens: number
  providers: string[]
  api_keys_set: Record<string, boolean>
  api_key_sources: Record<string, string | null>
  api_key_set: boolean
}

const PROVIDER_INFO: Record<string, { label: string; modelHint: string; urlHint?: string; keyEnv?: string }> = {
  mock: { label: 'Mock (no API key needed)', modelHint: 'keyword planner — no model' },
  chatgpt: { label: 'ChatGPT (your own plan)', modelHint: '' },
  claude_code: { label: 'Claude Code (your own plan, private)', modelHint: '' },
  anthropic: { label: 'Anthropic API (Claude)', modelHint: 'e.g. claude-sonnet-5', keyEnv: 'ANTHROPIC_API_KEY' },
  openai: { label: 'OpenAI API (GPT)', modelHint: 'e.g. gpt-5.2', keyEnv: 'OPENAI_API_KEY' },
  custom: {
    label: 'Custom — any OpenAI-compatible API',
    modelHint: 'model id as your provider names it',
    urlHint: 'e.g. https://openrouter.ai/api/v1, https://api.groq.com/openai/v1, http://localhost:11434/v1 (Ollama)',
    keyEnv: 'MITY_LLM_API_KEY',
  },
}

const settings = ref<LlmSettings | null>(null)
const apiKey = ref('')
const testResult = ref('')
const saving = ref(false)
const models = ref<string[]>([])
const modelsSource = ref('')
const loadingModels = ref(false)
const customModel = ref(false)  // manual entry when the list lacks the model

async function loadModels() {
  const s = settings.value
  if (!s || s.provider === 'mock') { models.value = []; return }
  loadingModels.value = true
  try {
    const r = await api.get<{ models: string[]; source: string }>(
      `/settings/llm/models?provider=${s.provider}&base_url=${encodeURIComponent(s.base_url)}`)
    models.value = r.models
    modelsSource.value = r.source
    customModel.value = models.value.length === 0 ||
      (!!s.model && !models.value.includes(s.model))
    if (!s.model && models.value.length) s.model = models.value[0]
  } catch {
    models.value = []
    customModel.value = true
  } finally {
    loadingModels.value = false
  }
}

const info = computed(() => PROVIDER_INFO[settings.value?.provider ?? 'mock'] ?? PROVIDER_INFO.mock)
const needsKey = computed(() => settings.value != null &&
  ['anthropic', 'openai', 'custom'].includes(settings.value.provider))
const usesPlan = computed(() =>
  ['chatgpt', 'claude_code'].includes(settings.value?.provider ?? ''))
const needsUrl = computed(() => settings.value?.provider === 'custom')
const keySet = computed(() =>
  settings.value?.api_keys_set?.[settings.value.provider] ?? false)
const keySource = computed(() =>
  settings.value?.api_key_sources?.[settings.value.provider] ?? null)
const keyStatusText = computed(() => {
  if (!keySet.value) return '○ ' + t('settings.noKey')
  if (keySource.value === 'stored') return '● ' + t('settings.keyStored')
  return '● ' + t('settings.keyFromEnv', { env: keySource.value })
})

async function load() {
  settings.value = await api.get<LlmSettings>('/settings/llm')
  await loadModels()
}

async function save() {
  if (!settings.value) return
  saving.value = true
  try {
    settings.value = await api.put<LlmSettings>('/settings/llm', {
      provider: settings.value.provider,
      model: settings.value.model,
      base_url: settings.value.base_url,
      temperature: settings.value.temperature,
      max_tokens: settings.value.max_tokens,
      ...(apiKey.value ? { api_key: apiKey.value } : {}),
    })
    apiKey.value = ''
    testResult.value = t('settings.saved')
  } catch (e) {
    testResult.value = String(e)
  } finally {
    saving.value = false
  }
}

/** After signing in, the plan's own models are known: pick one and save. */
async function onChatGptChange() {
  await loadModels()
  if (settings.value?.provider === 'chatgpt' && models.value.length) await save()
}

async function testConnection() {
  testResult.value = t('settings.testing')
  try {
    const r = await api.post<{ ok: boolean; message: string }>('/settings/llm/test')
    testResult.value = (r.ok ? '✓ ' : '✗ ') + r.message
  } catch (e) {
    testResult.value = '✗ ' + String(e)
  }
}

function onProviderChange() {
  if (!settings.value) return
  settings.value.model = ''
  testResult.value = ''
  customModel.value = false
  void loadModels()
}

// --- the user's own AI apps, connected over MCP ---
interface AiApp { id: string; name: string; installed: boolean; connected: boolean }
const aiApps = ref<AiApp[]>([])
const aiBusy = ref('')
const aiMessage = ref('')

async function toggleAiApp(app: AiApp) {
  const connect = !app.connected
  aiBusy.value = app.id
  aiMessage.value = ''
  try {
    aiApps.value = await api.put<AiApp[]>(`/settings/ai-apps/${app.id}`, { connected: connect })
    aiMessage.value = t(connect ? 'settings.aiDone' : 'settings.aiRemoved', { name: app.name })
  } catch (e) {
    aiMessage.value = '✗ ' + (e instanceof ApiError ? String(e.detail) : String(e))
  } finally {
    aiBusy.value = ''
  }
}

onMounted(async () => {
  void load()
  try { aiApps.value = await api.get<AiApp[]>('/settings/ai-apps') } catch { /* section stays hidden */ }
})
</script>

<template>
  <div class="settings">
    <h2>{{ t('nav.settings') }}</h2>
    <div v-if="aiApps.length" class="panel form">
      <h3>{{ t('settings.aiTitle') }}</h3>
      <p class="dim small">{{ t('settings.aiBlurb') }}</p>
      <div v-for="a in aiApps" :key="a.id" class="ai-row">
        <span class="ai-name">{{ a.name }}</span>
        <span class="small" :class="a.connected ? 'ai-on' : 'dim'">
          {{ a.connected ? '● ' + t('settings.aiConnected') : a.installed ? '' : t('settings.aiMissing') }}
        </span>
        <button v-if="a.installed" :class="{ primary: !a.connected }"
                :disabled="aiBusy !== ''" @click="toggleAiApp(a)">
          {{ aiBusy === a.id ? t('settings.aiBusy')
            : a.connected ? t('settings.aiDisconnect') : t('settings.aiConnect') }}
        </button>
      </div>
      <p v-if="aiMessage" class="ai-message" role="status">{{ aiMessage }}</p>
    </div>
    <div v-if="settings" class="panel form">
      <h3>{{ t('settings.builtInChat') }}</h3>
      <p class="dim small">
        {{ t('settings.llmBlurb') }}
      </p>
      <label>{{ t('settings.provider') }}
        <select v-model="settings.provider" @change="onProviderChange">
          <option v-for="p in settings.providers" :key="p" :value="p">
            {{ PROVIDER_INFO[p]?.label ?? p }}
          </option>
        </select>
      </label>
      <ChatGptLogin v-if="settings.provider === 'chatgpt'" @change="onChatGptChange" />
      <p v-if="settings.provider === 'claude_code'" class="dim small">{{ t('settings.claudeCodeInfo') }}</p>
      <label v-if="needsUrl">{{ t('settings.baseUrl') }}
        <input v-model="settings.base_url" :placeholder="info.urlHint" @change="loadModels" />
        <span class="dim tiny">{{ info.urlHint }}</span>
      </label>
      <label v-if="usesPlan ? models.length : settings.provider !== 'mock'">
        {{ t('settings.model') }}
        <span class="dim tiny">
          <template v-if="loadingModels">{{ t('settings.loadingModels') }}</template>
          <template v-else-if="modelsSource === 'live'">{{ t('settings.modelsFetched', { n: models.length }) }}</template>
          <template v-else-if="models.length">{{ t('settings.knownModels') }}</template>
        </span>
        <div class="model-row">
          <select v-if="!customModel && models.length" v-model="settings.model" style="flex: 1">
            <option v-for="m in models" :key="m" :value="m">{{ m }}</option>
          </select>
          <input v-else v-model="settings.model" :placeholder="info.modelHint" style="flex: 1" />
          <button v-if="models.length && !usesPlan" class="tiny-toggle" type="button"
                  @click="customModel = !customModel">
            {{ customModel ? t('settings.pickFromList') : t('settings.typeManually') }}
          </button>
          <button class="tiny-toggle" type="button" :disabled="loadingModels" @click="loadModels">↻</button>
        </div>
      </label>
      <label v-if="needsKey">
        {{ t('settings.apiKey') }}
        <span class="key-status" :class="{ set: keySet }">
          {{ keyStatusText }}
          <template v-if="!keySet && info.keyEnv"> · {{ t('settings.alsoChecksEnv', { env: info.keyEnv }) }}</template>
        </span>
        <input v-model="apiKey" type="password"
               :placeholder="keySet ? t('settings.keyReplacePh') : settings.provider === 'custom' ? t('settings.keyOptionalPh') : t('settings.keyPastePh')" />
      </label>
      <div v-if="!usesPlan" class="row2">
        <label>{{ t('settings.temperature') }}
          <input v-model.number="settings.temperature" type="number" min="0" max="1" step="0.1" style="width: 90px" />
        </label>
        <label>{{ t('settings.maxTokens') }}
          <input v-model.number="settings.max_tokens" type="number" min="256" max="64000" style="width: 110px" />
        </label>
      </div>
      <div class="row-btns">
        <button class="primary" :disabled="saving" @click="save">{{ t('common.save') }}</button>
        <button @click="testConnection">{{ t('settings.testConnection') }}</button>
        <span class="dim small">{{ testResult }}</span>
      </div>
      <div class="dim tiny keys-overview">
        {{ t('settings.keysFound') }}
        <span v-for="(set, p) in settings.api_keys_set" :key="p" class="key-chip" :class="{ set }"
              :title="settings.api_key_sources[p] ? `source: ${settings.api_key_sources[p]}` : t('settings.noKeyAnywhere')">
          {{ p }} {{ set ? (settings.api_key_sources[p] === 'stored' ? '✓ file' : '✓ env') : '—' }}
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.settings { padding: 24px; max-width: 620px; }
.form { padding: 18px; display: flex; flex-direction: column; gap: 12px; margin-top: 12px; }
h3 { margin: 0; }
.ai-row { display: flex; align-items: center; gap: 10px; min-height: 30px; }
.ai-name { flex: 1; }
.ai-on { color: var(--ok); }
.ai-message { margin: 0; font-size: 12px; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--text-dim); }
.row2 { display: flex; gap: 16px; }
.row-btns { display: flex; gap: 8px; align-items: center; }
.small { font-size: 11px; }
.tiny { font-size: 10px; }
.key-status { font-size: 11px; }
.key-status.set { color: var(--ok); }
.keys-overview { display: flex; gap: 8px; align-items: center; border-top: 1px solid var(--border); padding-top: 10px; }
.key-chip { background: var(--bg-elevated); border-radius: 4px; padding: 1px 7px; }
.key-chip.set { color: var(--ok); }
.model-row { display: flex; gap: 6px; }
.tiny-toggle { padding: 2px 8px; font-size: 11px; }
</style>
