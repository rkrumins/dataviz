/**
 * The board's status region: an element its announcer writes (state/boardAnnouncer.ts), never
 * rendered again — visually hidden, read politely. Attached in a layout effect, so it is there
 * before anything the board's own effects say.
 */
import { useLayoutEffect, useRef } from 'react'

import type { BoardAnnouncer } from '../state/boardAnnouncer'

export function BoardStatus({ announcer }: { announcer: BoardAnnouncer }) {
  const region = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    announcer.attach(region.current)
    return () => announcer.attach(null)
  }, [announcer])
  return <div ref={region} role="status" aria-live="polite" className="sr-only" data-gx-status="" />
}
