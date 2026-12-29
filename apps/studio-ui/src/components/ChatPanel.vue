<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Mic, Sparkles } from 'lucide-vue-next'
import { api, ApiError } from '../api/client'
import type { ChatResponse } from '../api/types'
import { currentLocale } from '../i18n'
import { isDesktop } from '../composables/uiPrefs'
import { useAiStore, type Billing } from '../stores/ai'
import { useGenerationStore } from '../stores/generation'
import { useStudioStore } from '../stores/studio'
import AiBadge from './AiBadge.vue'
import GenerateSongDialog from './GenerateSongDialog.vue'

const { t, te } = useI18n()
const studio = useStudioStore()
const ai = useAiStore()
const generation = useGenerationStore()
const showGenerate = ref(false)

// --- speech-to-text via the Web Speech API ----------------------------------
const STT_LANGS: Record<string, string> = { en: 'en-US', nl: 'nl-NL', fr: 'fr-FR', de: 'de-DE' }
const listening = ref(false)
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const SR = isDesktop ? null   // the desktop app has no speech service behind this API
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  : (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition
const sttError = ref('')
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let recognizer: any = null

function toggleDictation() {
  if (!SR) return
  if (listening.value) { recognizer?.stop(); return }
  sttError.value = ''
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
  recognizer.onerror = (ev: { error?: string }) => {
    listening.value = false
    if (ev.error === 'aborted') return
    sttError.value = t(ev.error === 'no-speech' ? 'chat.sttNothing'
      : ev.error === 'not-allowed' ? 'chat.sttDenied' : 'chat.sttFailed')
  }
  recognizer.start()
  listening.value = true
}
onUnmounted(() => recognizer?.stop())

interface LlmUsage { model: string; input_tokens: number; output_tokens: number; error_kind?: string; via?: string; billing?: Billing }
interface ChatMsg {
  role: 'user' | 'assistant'
  text: string
  operations?: ChatResponse['operations']
  usage?: LlmUsage
  failed?: boolean
}

// Chat history belongs to the SONG, not the app: switching projects used to
// leave the previous song's conversation on screen. Keyed by project id and
// persisted, so reopening a song brings its own chat back.
const messages = ref<ChatMsg[]>([])
const input = ref('')
const busy = ref(false)
const scrollEl = ref<HTMLElement | null>(null)

const CHAT_KEY = (id: string) => `mity-chat-${id}`
const MAX_STORED = 60

function loadChat(projectId: string | undefined) {
  messages.value = []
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

/** Add to the song it belongs to, even if another one is open by now. */
function append(projectId: string, msg: ChatMsg) {
  if (studio.project?.id === projectId) { messages.value.push(msg); return }
  try {
    const old = JSON.parse(localStorage.getItem(CHAT_KEY(projectId)) ?? '[]') as ChatMsg[]
    localStorage.setItem(CHAT_KEY(projectId), JSON.stringify([...old, msg].slice(-MAX_STORED)))
  } catch { /* history is a convenience */ }
}

/** Which AI wrote this answer, and over which bill it went. */
function source(u: LlmUsage): string {
  if (!u.via || !u.billing || u.billing === 'none') return ''   // the badge says so
  const who = t('ai.via.' + u.billing, { name: u.via })
  const n = u.input_tokens + u.output_tokens
  return [who, u.model, n ? t('chat.tokens', { n: fmtTok(n) }) : '']
    .filter(Boolean).join(' · ')
}
/** A known failure in plain words; '' when there is only the raw message. */
function errText(u?: LlmUsage): string {
  if (!u?.error_kind) return ''
  const key = 'chat.err.' + (u.error_kind === 'offline' && u.billing === 'local' ? 'offline_local' : u.error_kind)
  return te(key) ? t(key, { name: u.via ?? '' }) : ''
}
const applied = (m: ChatMsg) => m.operations?.filter((o) => o.applied) ?? []
/** The AI answered as if it worked, but none of it was accepted. */
const nothingDone = (m: ChatMsg) => !!rejected(m).length && !applied(m).length
const rejected = (m: ChatMsg) => m.operations?.filter((o) => !o.applied) ?? []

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
const EXAMPLE_KEYS = ['addChorus', 'lyrics', 'faster'] as const

function sendExample(key: string) {
  input.value = t('chat.ex.' + key)
  void send()
}

/** What was said before, so that "a bit louder" means something to the AI. */
function earlier() {
  return messages.value.filter((m) => !m.failed && !m.usage?.error_kind).slice(-8).map((m) => {
    const done = applied(m).map((o) => o.summary).join('; ')
    return { role: m.role, text: (done ? `${m.text} [${done}]` : m.text).slice(0, 600) }
  })
}

async function send() {
  const text = input.value.trim()
  if (!text || busy.value) return
  const projectId = studio.project?.id
  if (!projectId) return
  input.value = ''
  const history = earlier()
  messages.value.push({ role: 'user', text })
  busy.value = true
  startThinking()
  await nextTick()
  scrollEl.value?.scrollTo({ top: scrollEl.value.scrollHeight })
  try {
    const res = await api.post<ChatResponse>(`/projects/${projectId}/chat`,
      { message: text, language: currentLocale(), history })
    const usage = (res as ChatResponse & { usage?: LlmUsage }).usage
    append(projectId, { role: 'assistant', text: res.reply,
                        operations: res.operations, usage })
    if (res.job?.kind === 'generate_song') {
      generation.track(projectId, res.job.job_id)   // progress above the timeline
    }
    if (usage?.error_kind) void ai.refresh()
    if (studio.project?.id === projectId) await studio.reloadCurrent()
  } catch (e) {
    const why = e instanceof ApiError && typeof e.detail === 'string' ? e.detail : String(e)
    append(projectId, { role: 'assistant', failed: true, text: t('chat.failed', { why }) })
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
    <div class="top">
      <AiBadge />
      <p v-if="ai.blocked" class="note">{{ t('chat.blocked') }}
        <RouterLink to="/settings#ai">{{ t('ai.fix') }}</RouterLink></p>
    </div>
    <div ref="scrollEl" class="messages" role="log" tabindex="0" :aria-label="t('studio.chat')">
      <div v-if="!messages.length" class="hint-block">
        <div class="note">{{ t('chat.tryOne') }}</div>
        <button v-for="k in EXAMPLE_KEYS" :key="k" class="example"
                :disabled="busy" @click="sendExample(k)">
          {{ t('chat.ex.' + k) }}
        </button>
      </div>
      <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
        <span class="sr-only">{{ m.role === 'user' ? t('chat.you') : t('chat.studio') }}</span>
        <div class="bubble" :class="{ 'err-bubble': m.failed || m.usage?.error_kind || nothingDone(m) }">
          <template v-if="errText(m.usage)">{{ errText(m.usage) }}
            <RouterLink to="/settings#ai">{{ t('ai.fix') }}</RouterLink></template>
          <template v-else-if="nothingDone(m)">{{ t('chat.nothingDone') }}</template>
          <template v-else>{{ m.text }}</template>
        </div>
        <div v-if="m.usage && source(m.usage)" class="usage dim">{{ source(m.usage) }}</div>
        <details v-if="errText(m.usage) || nothingDone(m)"><summary>{{ t('common.details') }}</summary>
          <p class="note">{{ m.text }}</p>
          <p v-for="(op, j) in errText(m.usage) ? [] : rejected(m)" :key="j" class="note">{{ op.error }}</p></details>
        <ul v-else-if="rejected(m).length" class="ops failed">
          <li v-for="(op, j) in rejected(m)" :key="j">{{ op.summary }} {{ op.error }}</li>
        </ul>
        <details v-if="applied(m).length">
          <summary>{{ t('chat.changes', { n: applied(m).length }, applied(m).length) }}</summary>
          <ul class="ops"><li v-for="(op, j) in applied(m)" :key="j">{{ op.summary }}</li></ul>
        </details>
      </div>
      <div v-if="busy" class="thinking">
        <span class="eq" aria-hidden="true"><i /><i /><i /><i /><i /></span>
        <span class="think-text">{{ thinkingText }}</span>
        <span v-if="elapsed >= 3" class="think-time dim" aria-hidden="true">· {{ t('chat.elapsedS', { s: elapsed }) }}</span>
      </div>
    </div>
    <p v-if="sttError" class="err-hint pad" role="alert">{{ sttError }}</p>
    <div class="input-row">
      <textarea
        v-model="input" rows="3" :placeholder="t('chat.placeholder')" :aria-label="t('chat.placeholder')"
        @keydown.enter.exact.prevent="send"
      />
      <div class="send-col">
        <button class="primary" :disabled="busy || !input.trim()" @click="send">{{ t('chat.send') }}</button>
        <button v-if="SR" class="mic" :class="{ live: listening }" :aria-pressed="listening"
                :title="listening ? t('chat.sttStop') : t('chat.sttStart')"
                :aria-label="listening ? t('chat.sttStop') : t('chat.sttStart')"
                @click="toggleDictation"><Mic class="icon" :size="16" aria-hidden="true" /></button>
      </div>
    </div>
    <button class="whole" @click="showGenerate = true">
      <Sparkles class="icon" :size="15" aria-hidden="true" /> {{ t('genSong.button') }}</button>
    <GenerateSongDialog v-if="showGenerate" @close="showGenerate = false" />
  </div>
</template>

<style scoped>
.chat { display: flex; flex-direction: column; flex: 1; min-height: 0; }
.messages { flex: 1; overflow-y: auto; padding: 10px; display: flex; flex-direction: column; gap: 8px; }
.hint-block { display: flex; flex-direction: column; gap: 6px; align-items: flex-start; }
.example {
  text-align: left; font-size: var(--font-sm); padding: 8px 12px; border-radius: 8px;
  background: var(--bg-elevated); border: 1px dashed var(--border); color: var(--text-dim);
}
.example:hover { border-color: var(--accent); color: var(--text); }
.msg.user { align-self: flex-end; max-width: 90%; }
.msg.assistant { align-self: flex-start; max-width: 95%; }
.bubble { padding: 8px 10px; border-radius: 8px; font-size: var(--font-sm); white-space: pre-line; }
.msg.user .bubble { background: var(--accent-fill); color: #fff; }
.msg.assistant .bubble { background: var(--bg-elevated); }
.ops { margin: 4px 0 0; padding-left: 18px; font-size: var(--font-xs); color: var(--text-dim); }
.ops.failed { color: var(--err); }
.err-bubble { border: 1px solid var(--err); }
.err-hint { font-size: var(--font-xs); color: var(--warn); margin-top: 3px; }
.usage { font-size: var(--font-xs); margin-top: 2px; }
.input-row { display: flex; gap: 6px; padding: 8px; border-top: 1px solid var(--border); flex: none; }
textarea { flex: 1; resize: none; }
.top { padding: 8px 8px 0; display: flex; flex-direction: column; gap: 6px; flex: none; }
.send-col { display: flex; flex-direction: column; gap: 6px; }
.pad { margin: 0; padding: 4px 10px; }
.whole { margin: 0 8px 8px; flex: none; }
.mic { padding: 4px 9px; }
.mic.live { background: var(--err-fill); border-color: var(--err); color: #fff; animation: mic-pulse 1.2s ease-in-out infinite; }
@keyframes mic-pulse { 50% { opacity: 0.6; } }

/* animated "thinking" indicator */
.thinking {
  align-self: flex-start; display: flex; align-items: center; gap: 8px;
  background: var(--bg-elevated); border-radius: 8px; padding: 7px 12px;
  font-size: var(--font-sm); max-width: 95%;
}
.think-text {
  background: linear-gradient(90deg, var(--text-dim) 0%, var(--text) 50%, var(--text-dim) 100%);
  background-size: 200% 100%;
  -webkit-background-clip: text; background-clip: text; color: transparent;
  animation: think-shimmer 2s linear infinite;
}
.think-time { font-size: var(--font-xs); }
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
