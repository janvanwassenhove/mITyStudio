<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

export interface MenuItem {
  label: string
  danger?: boolean
  action: () => void
}

const props = defineProps<{ x: number; y: number; items: MenuItem[] }>()
const emit = defineEmits<{ close: [] }>()
const el = ref<HTMLElement | null>(null)
const opener = document.activeElement as HTMLElement | null

// keep the menu inside the viewport
const style = computed(() => ({
  left: Math.max(4, Math.min(props.x, window.innerWidth - 240)) + 'px',
  top: Math.max(4, Math.min(props.y, window.innerHeight - props.items.length * 38 - 12)) + 'px',
}))

function pick(item: MenuItem) {
  emit('close')
  item.action()
}
function onDown(e: PointerEvent) {
  if (!(e.target as HTMLElement).closest('.ctx-menu')) emit('close')
}
function onKey(e: KeyboardEvent) {
  const items = [...(el.value?.querySelectorAll('button') ?? [])] as HTMLElement[]
  const i = items.indexOf(document.activeElement as HTMLElement)
  const n = items.length
  if (e.key === 'Escape' || e.key === 'Tab') {
    e.preventDefault()
    e.stopPropagation()
    emit('close')
    opener?.focus()
  } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
    e.preventDefault()
    e.stopPropagation()
    const to = e.key === 'Home' ? 0 : e.key === 'End' ? n - 1
      : e.key === 'ArrowDown' ? (i + 1) % n : (i - 1 + n) % n
    items[to]?.focus()
  }
}
onMounted(() => {
  window.addEventListener('pointerdown', onDown, true)
  window.addEventListener('keydown', onKey, true)
  void nextTick(() => el.value?.querySelector('button')?.focus())
})
onBeforeUnmount(() => {
  window.removeEventListener('pointerdown', onDown, true)
  window.removeEventListener('keydown', onKey, true)
})
</script>

<template>
  <Teleport to="body">
    <div ref="el" class="ctx-menu panel" role="menu" :style="style">
      <button v-for="(it, i) in items" :key="i" role="menuitem" class="ctx-item"
              :class="{ danger: it.danger }" @click="pick(it)">
        {{ it.label }}
      </button>
    </div>
  </Teleport>
</template>

<style scoped>
.ctx-menu {
  position: fixed; z-index: 90; min-width: 200px; max-width: 300px; padding: 4px;
  display: flex; flex-direction: column; box-shadow: 0 8px 24px rgba(0,0,0,0.45);
}
.ctx-item {
  border: none; background: transparent; text-align: left;
  padding: 8px 12px; border-radius: 5px;
}
.ctx-item:hover, .ctx-item:focus-visible { background: var(--bg-elevated); }
.ctx-item.danger { color: var(--err); }
</style>
