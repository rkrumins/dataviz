/**
 * The tree's lanes, named at the board's left edge — "Domains", "Systems", … — each label riding
 * just above its lane, in the gap only the structure lines cross (never over a card), and holding
 * to the top of the screen while its lane is still in view. Positioned straight from React Flow's
 * store: panning re-renders nothing.
 */
import { useLayoutEffect, useRef } from 'react'
import { useStoreApi } from '@xyflow/react'

export interface NamedLane { depth: number; y: number; h: number; label: string }

/** Room for a label at the top of the screen, its own height, and its gap to its lane. */
const TOP = 8
const LABEL_H = 20
const ABOVE = 3

export function LaneLabels({ lanes }: { lanes: readonly NamedLane[] }) {
  const store = useStoreApi()
  const refs = useRef<(HTMLDivElement | null)[]>([])
  useLayoutEffect(() => {
    const place = () => {
      const [, ty, zoom] = store.getState().transform
      lanes.forEach((lane, i) => {
        const el = refs.current[i]
        if (!el) return
        const top = ty + lane.y * zoom - LABEL_H - ABOVE
        const bottom = ty + (lane.y + lane.h) * zoom
        const y = Math.min(Math.max(top, TOP), bottom - LABEL_H)
        el.style.transform = `translateY(${Math.round(y)}px)`
        el.style.opacity = bottom < TOP + LABEL_H ? '0' : '1'
      })
    }
    place()
    return store.subscribe(place)
  }, [store, lanes])
  return (
    // Over the cards, as React Flow's own panels are: a label is never hidden under the card it names.
    <div className="gx-lane-labels absolute inset-0 z-[5] pointer-events-none overflow-hidden" aria-hidden>
      {lanes.map((lane, i) => (
        <div
          key={lane.depth}
          ref={(el) => { refs.current[i] = el }}
          className="absolute left-3 top-0 h-5 px-2 rounded-full flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-ink-muted glass-panel-subtle shadow-sm"
        >
          <span className="tabular-nums text-ink-muted/60">{lane.depth + 1}</span>
          {lane.label}
        </div>
      ))}
    </div>
  )
}
