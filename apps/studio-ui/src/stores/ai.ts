import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '../api/client'

export type Billing = 'plan' | 'api' | 'local' | 'none'
export interface AiRoute {
  provider?: string
  name: string
  model?: string
  billing: Billing
  ready: boolean
  problem: string
}

/** Who answers the built-in chat, and how that is paid for. */
export const useAiStore = defineStore('ai', () => {
  const chat = ref<AiRoute | null>(null)
  const photo = ref<AiRoute | null>(null)
  const active = computed(() => !!chat.value && chat.value.billing !== 'none')
  /** An AI was chosen but it cannot answer yet. */
  const blocked = computed(() => active.value && !chat.value!.ready)

  async function refresh() {
    try {
      const s = await api.get<{ chat: AiRoute; photo: AiRoute }>('/settings/ai-status')
      chat.value = s.chat
      photo.value = s.photo
    } catch { /* offline: the banner says so */ }
  }
  return { chat, photo, active, blocked, refresh }
})
