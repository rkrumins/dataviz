/**
 * The board's bottom-right corner, as the Context View's: one column above the trace dock — the
 * tab's memory (once it is heavy, or always when the reader pins it), what this view has loaded,
 * then the map. Siblings in a bottom-anchored column cannot cover each other, whichever one opens.
 *
 * The column takes no pointer events itself, so the board still pans between and beside what it
 * holds; each panel takes its own. Its width is published as `--board-dock-width` on the canvas
 * body, so the selection bar keeps clear of it.
 */
import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { Panel } from '@xyflow/react'
import { DataLoadsPanel } from '../../context-view/DataLoadsPanel'
import { MemoryGauge } from '../../context-view/MemoryGauge'

export function BoardDock({ dataSourceId, children }: {
  dataSourceId: string | null
  /** Below the rest: a blank model's first steps (in its draft), then the map. */
  children?: ReactNode
}) {
  const column = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = column.current
    const body = el?.closest<HTMLElement>('[data-canvas-body]')
    if (!el || !body) return
    const write = () => body.style.setProperty('--board-dock-width', `${el.childElementCount > 0 ? el.offsetWidth : 0}px`)
    write()
    const observer = new ResizeObserver(write)
    observer.observe(el)
    return () => {
      observer.disconnect()
      body.style.removeProperty('--board-dock-width')
    }
  }, [])
  return (
    <Panel
      ref={column}
      position="bottom-right"
      data-board-dock
      // Its padding is room for the panels' shadows inside the scroller; with the margin it keeps
      // them where the map always sat.
      className="!m-1 p-2 nopan nodrag pointer-events-none flex flex-col items-end gap-1.5 overflow-y-auto overscroll-contain"
      style={{ bottom: 'var(--trace-dock-height, 0px)', maxHeight: 'calc(100% - 0.5rem - var(--trace-dock-height, 0px))' }}
    >
      <MemoryGauge className="pointer-events-auto" />
      <DataLoadsPanel className="w-80 pointer-events-auto" dataSourceId={dataSourceId} />
      {children}
    </Panel>
  )
}
