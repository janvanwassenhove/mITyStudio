import { onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api/client'

/** The singing voice: installed, installing, or not possible on this computer. */
export interface SingerStatus {
  installed: boolean
  supported: boolean
  installing: boolean
  step: '' | 'models' | 'packages' | 'test'
  progress: number
  error: string
  needed_gb: number
  min_vram_gb: number
  card: { name: string; vram_gb: number }
  rendering: { active: boolean; stage: string; value: number }
}

const status = ref<SingerStatus | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined
let users = 0

async function refresh() {
  clearTimeout(timer)
  try { status.value = await api.get<SingerStatus>('/voice/singer/status?log_lines=0') } catch { /* next time */ }
  clearTimeout(timer)
  if (users && status.value?.installing) timer = setTimeout(refresh, 2000)
}

async function install() {
  await api.post('/voice/singer/install')
  await refresh()
}

/** Shared by every screen that needs to know; polls only while installing. */
export function useSinger() {
  onMounted(() => { users++; void refresh() })
  onUnmounted(() => { users--; if (!users) clearTimeout(timer) })
  return { status, refresh, install }
}
