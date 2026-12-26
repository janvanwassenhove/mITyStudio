<script setup lang="ts">
/** Every dialog in the app. Uses the browser's own modal dialog, which keeps
 *  the keyboard inside, closes on Escape and returns focus afterwards. */
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { X } from 'lucide-vue-next'

const props = defineProps<{
  title: string
  width?: number
  /** Only the buttons close it: for work that a stray click would lose. */
  persistent?: boolean
}>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const el = ref<HTMLDialogElement | null>(null)
const id = useId()
let pressedOutside = false

onMounted(() => el.value?.showModal())
let leaving = false
onBeforeUnmount(() => { leaving = true; el.value?.close() })

// browsers let a page refuse Escape only once; the second press closes anyway
function onNativeClose(e: Event) {
  if (leaving || e.target !== el.value) return
  if (props.persistent) el.value?.showModal()
  else emit('close')
}
function onKeydown(e: KeyboardEvent) {
  e.stopPropagation()
  if (e.key === 'Escape' && props.persistent) e.preventDefault()
}

function onCancel(e: Event) {
  if (e.target !== el.value) return     // a file picker inside also sends this
  e.preventDefault()
  if (!props.persistent) emit('close')
}
// a drag that starts inside and ends outside is not a click outside
function onDown(e: PointerEvent) { pressedOutside = e.target === el.value }
function onClick(e: MouseEvent) {
  if (pressedOutside && e.target === el.value && !props.persistent) emit('close')
}
</script>

<template>
  <dialog ref="el" class="dlg" :aria-labelledby="id" :style="{ width: (width ?? 520) + 'px' }"
          @cancel="onCancel" @pointerdown="onDown" @click="onClick" @keydown="onKeydown" @close="onNativeClose">
    <div class="dlg-in">
      <header>
        <h2 :id="id"><slot name="icon" />{{ title }}</h2>
        <button class="icon-btn" :aria-label="t('common.close')" :title="t('common.close')"
                @click="emit('close')"><X :size="18" aria-hidden="true" /></button>
      </header>
      <slot />
    </div>
  </dialog>
</template>

<style scoped>
.dlg {
  max-width: 94vw; max-height: 90vh; padding: 0; overflow-y: auto;
  background: var(--bg-panel); color: var(--text);
  border: 1px solid var(--border); border-radius: var(--radius-xl);
}
.dlg::backdrop { background: rgba(0, 0, 0, 0.6); }
.dlg-in { padding: 18px 22px 20px; display: flex; flex-direction: column; gap: 14px; }
header { display: flex; align-items: center; gap: 10px; }
h2 { margin: 0; flex: 1; font-size: var(--font-lg); display: flex; align-items: center; gap: 8px; }
</style>
