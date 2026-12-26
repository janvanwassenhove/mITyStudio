import { ref } from 'vue'

/** In-app "are you sure?". The browser's confirm() is unreliable in Electron. */
export interface ConfirmRequest {
  title: string
  body?: string
  action: string
  resolve: (ok: boolean) => void
}
export const confirmRequest = ref<ConfirmRequest | null>(null)

export function confirmAction(r: Omit<ConfirmRequest, 'resolve'>): Promise<boolean> {
  confirmRequest.value?.resolve(false)
  return new Promise((resolve) => { confirmRequest.value = { ...r, resolve } })
}

export function answerConfirm(ok: boolean) {
  confirmRequest.value?.resolve(ok)
  confirmRequest.value = null
}
