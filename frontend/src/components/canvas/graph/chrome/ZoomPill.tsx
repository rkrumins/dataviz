/**
 * The board's zoom, bottom left: out, how far in (press it for 100%), in — and fit the board.
 * The percentage is written straight into its label (and its name) from React Flow's store, so
 * zooming re-renders nothing. Whatever it is given (the legend) sits beside it.
 */
import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { Panel, useReactFlow, useStoreApi } from '@xyflow/react'
import { Maximize, Minus, Plus } from 'lucide-react'
import { fitBoard, reducedMotion } from '../motion'

const BTN = 'nodrag nopan w-7 h-7 rounded-lg flex items-center justify-center text-ink-secondary hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/[0.08] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40'

export function ZoomPill({ children }: { children?: ReactNode }) {
  const rf = useReactFlow()
  const store = useStoreApi()
  const label = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    let last = ''
    const write = () => {
      const text = `${Math.round(store.getState().transform[2] * 100)}%`
      if (text === last || !label.current) return
      last = text
      label.current.textContent = text
      // Its name holds what it shows, so saying what it shows reaches it.
      label.current.setAttribute('aria-label', `${text} — zoom to 100%`)
    }
    write()
    return store.subscribe(write)
  }, [store])
  const ms = (duration: number) => (reducedMotion() ? 0 : duration)
  return (
    <Panel position="bottom-left" className="!m-3 nopan nodrag flex items-end gap-2" style={{ bottom: 'var(--trace-dock-height, 0px)' }}>
      <div role="group" aria-label="Zoom" className="glass-panel-subtle rounded-xl flex items-center gap-0.5 p-1 shadow-lg">
        <button type="button" className={BTN} aria-label="Zoom out" title="Zoom out" onClick={() => void rf.zoomOut({ duration: ms(200) })}>
          <Minus className="w-4 h-4" />
        </button>
        <button
          ref={label}
          type="button"
          className="nodrag nopan h-7 min-w-[48px] px-1 rounded-lg text-[12px] font-medium tabular-nums text-ink-secondary hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/[0.08] transition-colors"
          title="Zoom to 100%"
          onClick={() => void rf.zoomTo(1, { duration: ms(250) })}
        />
        <button type="button" className={BTN} aria-label="Zoom in" title="Zoom in" onClick={() => void rf.zoomIn({ duration: ms(200) })}>
          <Plus className="w-4 h-4" />
        </button>
        <span className="w-px h-4 mx-0.5 bg-black/10 dark:bg-white/10" aria-hidden />
        <button type="button" className={BTN} aria-label="Fit the board" title="Fit the board" onClick={() => void fitBoard(rf)}>
          <Maximize className="w-4 h-4" />
        </button>
      </div>
      {children}
    </Panel>
  )
}
