import { ref, watch } from 'vue'
import { api } from '../api/client'
import type { Effect } from '../api/types'
import { useStudioStore } from '../stores/studio'

/** Ways of singing and ready-made vocal sounds, for the song that is open. */
export interface VocalOptions {
  styles: string[]
  suggested_style: string
  sound_for_style: Record<string, string>
  loud_styles?: string[]
  sounds: Record<string, Omit<Effect, 'id'>[]>
}

export function useVocalOptions() {
  const studio = useStudioStore()
  const options = ref<VocalOptions | null>(null)
  watch(() => [studio.project?.style, studio.project?.bpm], async ([style, bpm]) => {
    if (!studio.project) return
    options.value = await api.get<VocalOptions>(
      `/settings/vocal-options?style=${encodeURIComponent(style ?? '')}&bpm=${bpm}`)
  }, { immediate: true })
  return options
}
