/**
 * How the reader last acted on the page — a key or a pointer — so the board can tell focus the
 * keyboard moved from focus a click moved: a card clicked takes focus too (it is focusable), but
 * only the keyboard's focus shows a card's tools or hands focus on from the board.
 */
import { useEffect } from 'react'

let last: 'key' | 'pointer' = 'pointer'
let users = 0
const onKey = () => { last = 'key' }
const onPointer = () => { last = 'pointer' }

/** Listened for while a board is mounted (capturing, so nothing stopped sooner hides it). */
export function useInputModality(): void {
  useEffect(() => {
    if (users++ === 0) {
      document.addEventListener('keydown', onKey, true)
      document.addEventListener('pointerdown', onPointer, true)
      document.addEventListener('mousedown', onPointer, true)
    }
    return () => {
      if (--users > 0) return
      document.removeEventListener('keydown', onKey, true)
      document.removeEventListener('pointerdown', onPointer, true)
      document.removeEventListener('mousedown', onPointer, true)
    }
  }, [])
}

/** Whether the last thing the reader did was a key. */
export const byKeyboard = () => last === 'key'
