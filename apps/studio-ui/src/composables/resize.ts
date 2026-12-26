import { type Ref } from 'vue'

/** Makes a divider work with the mouse and with the arrow keys. `sign` is +1
 *  when moving right/down makes the panel bigger. */
export function resizer(size: Ref<number>, axis: 'x' | 'y', sign: 1 | -1,
                        min: number, max: () => number) {
  const set = (v: number) => { size.value = Math.round(Math.min(Math.max(v, min), max())) }
  function onPointerdown(e: PointerEvent) {
    const at = (ev: PointerEvent) => (axis === 'x' ? ev.clientX : ev.clientY)
    const p0 = at(e)
    const s0 = size.value
    const move = (ev: PointerEvent) => set(s0 + (at(ev) - p0) * sign)
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup',
      () => window.removeEventListener('pointermove', move), { once: true })
  }
  function onKeydown(e: KeyboardEvent) {
    const [less, more] = axis === 'x' ? ['ArrowLeft', 'ArrowRight'] : ['ArrowUp', 'ArrowDown']
    const d = e.key === more ? 1 : e.key === less ? -1 : 0
    if (!d) return
    e.preventDefault()
    set(size.value + d * sign * 24)
  }
  return { onPointerdown, onKeydown }
}
