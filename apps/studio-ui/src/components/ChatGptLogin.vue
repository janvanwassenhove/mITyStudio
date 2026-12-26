<script setup lang="ts">
// Sign in with ChatGPT: the built-in chat then uses the user's own plan.
import { onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api/client'

defineProps<{ compact?: boolean }>()
const emit = defineEmits<{ change: [] }>()
const { t } = useI18n()

interface LoginState {
  signed_in: boolean; email: string; known_email: string
  pending: boolean; error: string; revoked?: boolean
}
const USAGE_URL = 'https://chatgpt.com/settings/usage'
const state = ref<LoginState | null>(null)
const message = ref('')
const welcome = ref(false)
let timer = 0

function markWelcomeSeen() {
  welcome.value = false
  try { localStorage.setItem('mity-gpt-welcome', '1') } catch { /* private mode */ }
}

async function refresh() {
  const wasPending = state.value?.pending
  try { state.value = await api.get<LoginState>('/settings/chatgpt') } catch { return }
  if (state.value.pending) return
  window.clearInterval(timer)
  if (!wasPending) return
  if (state.value.signed_in && !state.value.error) {
    try { welcome.value = !localStorage.getItem('mity-gpt-welcome') } catch { /* skip */ }
    emit('change')
  } else {
    message.value = '✗ ' + state.value.error
  }
}

function poll() {
  window.clearInterval(timer)
  timer = window.setInterval(() => void refresh(), 1500)
}

async function signIn(newAccount: boolean) {
  message.value = ''
  try {
    state.value = await api.post<LoginState>('/settings/chatgpt/login', { new_account: newAccount })
    poll()
  } catch (e) { message.value = '✗ ' + String(e) }
}

async function signOut() {
  try {
    state.value = await api.post<LoginState>('/settings/chatgpt/logout')
    message.value = state.value.revoked === false ? t('settings.gptUnconfirmed') : ''
    emit('change')
  } catch (e) { message.value = '✗ ' + String(e) }
}

onMounted(async () => {
  await refresh()
  if (state.value?.pending) poll()   // sign-in started on another screen
})
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <div v-if="state" class="gpt">
    <div class="line">
      <template v-if="state.signed_in">
        <span class="on">● {{ t('settings.gptUsing') }}</span>
        <span v-if="!compact" class="dim">{{ state.email }}</span>
        <a :href="USAGE_URL" target="_blank" rel="noopener">{{ t('settings.gptManage') }}</a>
        <button v-if="!compact" @click="signOut">{{ t('settings.gptSignOut') }}</button>
      </template>
      <template v-else>
        <button class="primary" @click="signIn(false)">{{ t('settings.gptContinue') }}</button>
        <button v-if="!compact && state.known_email" @click="signIn(true)">{{ t('settings.gptOther') }}</button>
      </template>
    </div>
    <span v-if="state.pending" class="dim" role="status">{{ t('settings.gptWaiting') }}</span>
    <span v-if="message" role="status">{{ message }}</span>
    <span v-if="!compact && !state.signed_in" class="dim">{{ t('settings.gptPlanInfo') }}</span>
    <div v-if="welcome" class="welcome">
      <strong>{{ t('settings.gptPlanTitle') }}</strong>
      <span>{{ t('settings.gptPlanInfo') }}</span>
      <button @click="markWelcomeSeen">OK</button>
    </div>
  </div>
</template>

<style scoped>
.gpt { display: flex; flex-direction: column; gap: 6px; font-size: 12px; }
.line { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.on { color: var(--ok); }
a { color: var(--accent); }
.welcome { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; padding: 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg-elevated); }
</style>
