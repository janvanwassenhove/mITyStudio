import { ref } from 'vue'

/** Moves a cursor through a grid of cells with the arrow keys, so a drum
 *  pattern can be made without a mouse. Enter presses the cell. */
export function useGridCursor(o: {
  rows: () => number
  cols: () => number
  press: (row: number, col: number, shift: boolean) => void
  /** what a screen reader says about the cell */
  describe: (row: number, col: number) => string
}) {
  const row = ref(0)
  const col = ref(0)
  const active = ref(false)      // shown only while the grid has the keyboard
  const spoken = ref('')

  function onKeydown(e: KeyboardEvent) {
    if (e.ctrlKey || e.metaKey || e.altKey) return
    const jump = e.shiftKey ? 4 : 1
    if (e.key === 'ArrowRight') col.value = Math.min(o.cols() - 1, col.value + jump)
    else if (e.key === 'ArrowLeft') col.value = Math.max(0, col.value - jump)
    else if (e.key === 'ArrowDown') row.value = Math.min(o.rows() - 1, row.value + 1)
    else if (e.key === 'ArrowUp') row.value = Math.max(0, row.value - 1)
    else if (e.key === 'Home') col.value = 0
    else if (e.key === 'End') col.value = o.cols() - 1
    else if (e.key === 'Enter') o.press(row.value, col.value, e.shiftKey)
    else return
    e.preventDefault()
    e.stopPropagation()
    active.value = true
    spoken.value = o.describe(row.value, col.value)
    const grid = e.currentTarget as HTMLElement
    requestAnimationFrame(() => grid.querySelector('.cursor')
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' }))
  }
  const onFocus = (e: FocusEvent) => {
    active.value = (e.target as HTMLElement).matches(':focus-visible')
  }
  const onBlur = () => { active.value = false }
  const isCursor = (r: number, c: number) => active.value && r === row.value && c === col.value
  return { onKeydown, onFocus, onBlur, isCursor, spoken }
}
