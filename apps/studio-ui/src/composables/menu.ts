import { ref } from 'vue'
import type { MenuItem } from '../components/ContextMenu.vue'

/** One menu for right-click and for the visible "⋯" button. From the
 *  keyboard there is no pointer position, so it opens under the button. */
export function useMenu() {
  const menu = ref<{ x: number; y: number; items: MenuItem[] } | null>(null)
  function openMenu(e: MouseEvent, items: MenuItem[]) {
    e.preventDefault()
    e.stopPropagation()
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
    const byPointer = e.type === 'contextmenu' && (e.clientX || e.clientY)
    menu.value = { x: byPointer ? e.clientX : r.left, y: byPointer ? e.clientY : r.bottom + 4, items }
  }
  return { menu, openMenu }
}
