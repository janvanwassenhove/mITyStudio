<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Mic } from 'lucide-vue-next'
import { api } from '../api/client'
import ChatGptLogin from './ChatGptLogin.vue'
import type { ChatResponse } from '../api/types'
import { currentLocale } from '../i18n'
import { useStudioStore } from '../stores/studio'

const { t, te } = useI18n()
const studio = useStudioStore()

// --- inline provider/model selection (mirrors Settings, saved on change) ----
interface LlmSettings { provider: string; model: string; base_url: string; providers: string[]; temperature: number; max_tokens: number }
const llm = ref<LlmSettings | null>(null)
const models = ref<string[]>([])

async function loadLlm() {
  llm.value = await api.get<LlmSettings>('/settings/llm')
  await loadModels()
}
async function loadModels() {
  const s = llm.value
  if (!s || s.provider === 'mock') { models.value = []; return }
  try {
    const r = await api.get<{ models: string[] }>(
      `/settings/llm/models?provider=${s.provider}&base_url=${encodeURIComponent(s.base_url)}`)
    models.value = r.models
  } catch { models.value = [] }
}
async function saveLlm() {
  const s = llm.value
  if (!s) return
  if (!models.value.includes(s.model) && models.value.length) s.model = models.value[0]
  llm.value = await api.put<LlmSettings>('/settings/llm', {
    provider: s.provider, model: s.model, base_url: s.base_url,
    temperature: s.temperature, max_tokens: s.max_tokens,
  })
}
async function onProviderChange() {
  if (!llm.value) return
  llm.value.model = ''
  await loadModels()
  await saveLlm()
}
async function onChatGptChange() {
  await loadModels()
  if (models.value.length) await saveLlm()
}
const PROVIDER_LABELS: Record<string, string> = {
  chatgpt: 'ChatGPT', claude_code: 'Claude Code', anthropic: 'Claude API',
  openai: 'OpenAI API',
}
onMounted(loadLlm)

// --- speech-to-text via the Web Speech API ----------------------------------
const STT_LANGS: Record<string, string> = { en: 'en-US', nl: 'nl-NL', fr: 'fr-FR', de: 'de-DE' }
const listening = ref(false)
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const SR = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let recognizer: any = null

function toggleDictation() {
  if (!SR) return
  if (listening.value) { recognizer?.stop(); return }
  recognizer = new SR()
  recognizer.lang = STT_LANGS[currentLocale()] ?? 'en-US'
  recognizer.interimResults = true
  recognizer.continuous = true
  const base = input.value
  recognizer.onresult = (ev: { results: ArrayLike<{ 0: { transcript: string } }> }) => {
    input.value = (base + ' ' + [...Array(ev.results.length).keys()]
      .map((i) => ev.results[i][0].transcript).join('')).trimStart()
  }
  recognizer.onend = () => { listening.value = false }
  recognizer.onerror = () => { listening.value = false }
  recognizer.start()
  listening.value = true
}
onUnmounted(() => recognizer?.stop())

interface LlmUsage { model: string; input_tokens: number; output_tokens: number; error_kind?: string }
interface ChatMsg {
  role: 'user' | 'assistant'
  text: string
  operations?: ChatResponse['operations']
  usage?: LlmUsage
}

// Chat history belongs to the SONG, not the app: switching projects used to
// leave the previous song's conversation on screen. Keyed by project id and
// persisted, so reopening a song brings its own chat back.
const messages = ref<ChatMsg[]>([])
const input = ref('')
const busy = ref(false)
const scrollEl = ref<HTMLElement | null>(null)
const sessionTokens = ref(0)

const CHAT_KEY = (id: string) => `mity-chat-${id}`
const MAX_STORED = 60

function loadChat(projectId: string | undefined) {
  messages.value = []
  sessionTokens.value = 0
  if (!projectId) return
  try {
    const raw = localStorage.getItem(CHAT_KEY(projectId))
    if (raw) messages.value = JSON.parse(raw) as ChatMsg[]
  } catch { /* corrupt entry — start clean */ }
}

function saveChat() {
  const id = studio.project?.id
  if (!id) return
  try {
    localStorage.setItem(CHAT_KEY(id),
      JSON.stringify(messages.value.slice(-MAX_STORED)))
  } catch { /* quota — history is a convenience, never break the chat */ }
}

watch(() => studio.project?.id, (id) => loadChat(id), { immediate: true })
watch(messages, saveChat, { deep: true })

const fmtTok = (n: number) => (n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n))

// --- playful "thinking" indicator while the LLM works -----------------------
// Cycling music-themed status phrases so long reasoning waits feel alive.
const THINK_PHASES = ['reading', 'composing', 'harmony', 'instruments',
                      'melody', 'mixing', 'almost'] as const
const thinkTick = ref(0)
const elapsed = ref(0)
let phaseTimer: ReturnType<typeof setInterval> | null = null
let elapsedTimer: ReturnType<typeof setInterval> | null = null

const thinkingText = computed(() => {
  const n = THINK_PHASES.length
  const i = thinkTick.value < n
    ? thinkTick.value
    : 1 + ((thinkTick.value - n) % (n - 1))   // loop the "working" phases
  return t('chat.think.' + THINK_PHASES[i])
})

function startThinking() {
  thinkTick.value = 0
  elapsed.value = 0
  phaseTimer = setInterval(() => { thinkTick.value++ }, 2600)
  elapsedTimer = setInterval(() => { elapsed.value++ }, 1000)
}
function stopThinking() {
  if (phaseTimer) { clearInterval(phaseTimer); phaseTimer = null }
  if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null }
}
onUnmounted(stopThinking)

// launchable example prompts shown while the chat is empty
const EXAMPLE_KEYS = ['fullSong', 'addChorus', 'lyrics', 'faster'] as const

function sendExample(key: string) {
  input.value = t('chat.ex.' + key)
  void send()
}

// --- full-song pipeline progress: one assistant message that live-updates --
interface GenJob {
  status: 'running' | 'done' | 'error'
  stage: string
  progress: number
  summary?: string
  error?: string
}
let genTimer: ReturnType<typeof setInterval> | null = null

function trackGenerateJob(projectId: string, jobId: string) {
  // reactive(): the interval mutates msg.text later — a raw object pushed
  // into the array would update silently without re-rendering
  const msg = reactive<ChatMsg>({ role: 'assistant', text: '♪ …' })
  messages.value.push(msg)
  if (genTimer) clearInterval(genTimer)
  genTimer = setInterval(async () => {
    try {
      const j = await api.get<GenJob>(
        `/projects/${projectId}/generate-song/${jobId}`)
      const key = `genSong.stage.${j.stage}`
      const stage = te(key) ? t(key) : j.stage
      msg.text = `♪ ${stage} ${Math.round((j.progress ?? 0) * 100)}%`
      if (j.status === 'done') {
        if (genTimer) clearInterval(genTimer)
        genTimer = null
        msg.text = t('genSong.done') + (j.summary ? ` (${j.summary})` : '')
        await studio.reloadCurrent()
      } else if (j.status === 'error') {
        if (genTimer) clearInterval(genTimer)
        genTimer = null
        msg.text = t('genSong.failed') + (j.error ? `: ${j.error}` : '')
      }
    } catch { /* transient — keep polling */ }
  }, 1200)
}
onUnmounted(() => { if (genTimer) clearInterval(genTimer) })

async function send() {
  const text = input.value.trim()
  if (!text || busy.value) return
  if (!studio.project) {
    messages.value.push({ role: 'assistant', text: t('chat.noProject') })
    return
  }
  input.value = ''
  messages.value.push({ role: 'user', text })
  busy.value = true
  startThinking()
  await nextTick()
  scrollEl.value?.scrollTo({ top: scrollEl.value.scrollHeight })
  try {
    const res = await api.post<ChatResponse>(`/projects/${studio.project.id}/chat`,
      { message: text, language: currentLocale() })
    const usage = (res as ChatResponse & { usage?: LlmUsage }).usage
    messages.value.push({ role: 'assistant', text: res.reply,
                          operations: res.operations, usage })
    if (usage) sessionTokens.value += (usage.input_tokens + usage.output_tokens)
    if (res.job?.kind === 'generate_song') {
      // full-song pipeline started in the background: live progress here
      trackGenerateJob(studio.project.id, res.job.job_id)
    }
    await studio.reloadCurrent()
  } catch (e) {
    messages.value.push({ role: 'assistant', text: `Error: ${String(e)}` })
  } finally {
    busy.value = false
    stopThinking()
    await nextTick()
    scrollEl.value?.scrollTo({ top: scrollEl.value.scrollHeight })
  }
}
</script>

<template>
  <div class="chat">
    <div v-if="llm" class="llm-bar">
      <select v-model="llm.provider" class="llm-sel" :title="t('settings.provider')" @change="onProviderChange">
        <option v-for="p in llm.providers" :key="p" :value="p">{{ PROVIDER_LABELS[p] ?? p }}</option>
      </select>
      <select v-if="models.length" v-model="llm.model" class="llm-sel model" :title="t('settings.model')" @change="saveLlm">
        <option v-for="m in models" :key="m" :value="m">{{ m }}</option>
      </select>
      <span v-else-if="llm.provider !== 'mock'" class="dim tiny">{{ llm.model }}</span>
    </div>
    <ChatGptLogin v-if="llm?.provider === 'chatgpt'" compact class="gpt-bar" @change="onChatGptChange" />
    <div ref="scrollEl" class="messages">
      <div v-if="!messages.length" class="hint-block">
        <div class="dim hint">{{ t('chat.tryOne') }}</div>
        <button v-for="k in EXAMPLE_KEYS" :key="k" class="example"
                :disabled="busy" @click="sendExample(k)">
          {{ t('chat.ex.' + k) }}
        </button>
      </div>
      <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
        <div class="bubble" :class="{ 'err-bubble': m.usage?.error_kind }">{{ m.text }}</div>
        <div v-if="m.usage?.error_kind && m.usage.error_kind !== 'error'" class="err-hint">
          {{ t('chat.err.' + m.usage.error_kind) }}
        </div>
        <div v-else-if="m.usage && (m.usage.input_tokens || m.usage.output_tokens)" class="usage dim">
          {{ m.usage.model }} · {{ fmtTok(m.usage.input_tokens) }} → {{ fmtTok(m.usage.output_tokens) }} tokens
        </div>
        <ul v-if="m.operations?.length" class="ops">
          <li v-for="(op, j) in m.operations" :key="j" :class="{ failed: !op.applied }">
            <span class="op-type">{{ op.op_type }}</span> — {{ op.summary }}
            <span v-if="op.error" class="err-text">({{ op.error }})</span>
          </li>
        </ul>
      </div>
      <div v-if="busy" class="thinking">
        <span class="eq" aria-hidden="true"><i /><i /><i /><i /><i /></span>
        <span class="think-text">{{ thinkingText }}</span>
        <span v-if="elapsed >= 3" class="think-time dim">· {{ t('chat.elapsedS', { s: elapsed }) }}</span>
      </div>
    </div>
    <div v-if="sessionTokens" class="session-usage dim">
      {{ t('chat.sessionTokens', { n: fmtTok(sessionTokens) }) }}
    </div>
    <div class="input-row">
      <textarea
        v-model="input" rows="2" :placeholder="t('chat.placeholder')"
        @keydown.enter.exact.prevent="send"
      />
      <button v-if="SR" class="mic" :class="{ live: listening }"
              :title="listening ? t('chat.sttStop') : t('chat.sttStart')"
              @click="toggleDictation"><Mic class="icon" :size="14" /></button>
      <button class="primary" :disabled="busy || !input.trim()" @click="send">{{ t('chat.send') }}</button>
    </div>
  </div>
</template>

<style scoped>
.chat { display: flex; flex-direction: column; flex: 1; min-height: 0; }
.messages { flex: 1; overflow-y: auto; padding: 10px; display: flex; flex-direction: column; gap: 8px; }
.hint { font-size: 12px; }
.hint-block { display: flex; flex-direction: column; gap: 6px; align-items: flex-start; }
.example {
  text-align: left; font-size: 12px; padding: 6px 10px; border-radius: 8px;
  background: var(--bg-elevated); border: 1px dashed var(--border); color: var(--text-dim);
}
.example:hover { border-color: var(--accent); color: var(--text); }
.msg.user { align-self: flex-end; max-width: 90%; }
.msg.assistant { align-self: flex-start; max-width: 95%; }
.bubble { padding: 8px 10px; border-radius: 8px; font-size: 13px; white-space: pre-wrap; }
.msg.user .bubble { background: var(--accent); color: #fff; }
.msg.assistant .bubble { background: var(--bg-elevated); }
.ops { margin: 4px 0 0; padding-left: 18px; font-size: 11px; color: var(--text-dim); }
.ops .op-type { color: var(--accent); font-family: monospace; }
.ops .failed { color: var(--err); }
.err-text { color: var(--err); }
.err-bubble { border: 1px solid var(--err); }
.err-hint { font-size: 11px; color: var(--warn); margin-top: 3px; }
.gpt-bar { padding: 6px 10px; flex: none; }
.usage { font-size: 10px; margin-top: 2px; }
.session-usage { font-size: 10px; padding: 2px 10px; text-align: right; flex: none; }
.input-row { display: flex; gap: 6px; padding: 8px; border-top: 1px solid var(--border); flex: none; }
textarea { flex: 1; resize: none; }
.llm-bar { display: flex; gap: 6px; align-items: center; padding: 6px 8px 0; flex: none; }
.llm-sel { font-size: 11px; padding: 2px 4px; max-width: 96px; }
.llm-sel.model { max-width: 170px; flex: 1; }
.tiny { font-size: 10px; }
.mic { padding: 4px 9px; }
.mic.live { background: var(--err); border-color: var(--err); color: #fff; animation: mic-pulse 1.2s ease-in-out infinite; }
@keyframes mic-pulse { 50% { opacity: 0.6; } }

/* animated "thinking" indicator */
.thinking {
  align-self: flex-start; display: flex; align-items: center; gap: 8px;
  background: var(--bg-elevated); border-radius: 8px; padding: 7px 12px;
  font-size: 13px; max-width: 95%;
}
.think-text {
  background: linear-gradient(90deg, var(--text-dim) 0%, var(--text) 50%, var(--text-dim) 100%);
  background-size: 200% 100%;
  -webkit-background-clip: text; background-clip: text; color: transparent;
  animation: think-shimmer 2s linear infinite;
}
.think-time { font-size: 11px; }
@keyframes think-shimmer { to { background-position: -200% 0; } }
.eq { display: inline-flex; align-items: flex-end; gap: 2px; height: 15px; }
.eq i {
  width: 3px; height: 4px; border-radius: 1px;
  background: linear-gradient(var(--accent), var(--accent-2));
  animation: eq-bounce 0.9s ease-in-out infinite;
}
.eq i:nth-child(1) { animation-delay: 0s; }
.eq i:nth-child(2) { animation-delay: 0.15s; }
.eq i:nth-child(3) { animation-delay: 0.3s; }
.eq i:nth-child(4) { animation-delay: 0.45s; }
.eq i:nth-child(5) { animation-delay: 0.6s; }
@keyframes eq-bounce { 0%, 100% { height: 4px; } 50% { height: 15px; } }
@media (prefers-reduced-motion: reduce) {
  .think-text, .eq i { animation: none; }
  .think-text { color: var(--text-dim); }
}
</style>
