/**
 * Flow: a header over each column, as the Context View heads its layers — where the lineage starts
 * (Sources), each stage after it, and where it ends (Consumers), with how many cards each holds —
 * and over the grid below them, the cards no lineage links. In the board's own coordinates (a
 * viewport portal), so they pan and zoom with the columns; zoomed out, their type keeps a size that
 * reads (board.css).
 */
import { memo } from 'react'
import { ViewportPortal } from '@xyflow/react'
import { ArrowRightFromLine, ArrowRightToLine, CircleDashed, Workflow } from 'lucide-react'
import type { FlowColumnBox } from '../layout/flow'

/** How far above its column a header sits. */
const ABOVE = 56

function label(i: number, n: number): { says: string; icon: typeof Workflow; tone: string } {
  if (n === 1) return { says: 'Lineage', icon: Workflow, tone: 'var(--nx-accent-lineage-rgb)' }
  if (i === 0) return { says: 'Sources', icon: ArrowRightFromLine, tone: 'var(--nx-lineage-in-rgb)' }
  if (i === n - 1) return { says: 'Consumers', icon: ArrowRightToLine, tone: 'var(--nx-lineage-out-rgb)' }
  return { says: `Stage ${i + 1}`, icon: Workflow, tone: 'var(--nx-accent-lineage-rgb)' }
}

export const FlowHeaders = memo(function FlowHeaders({ columns, grid }: {
  columns: readonly FlowColumnBox[]
  /** The grid of cards no lineage links, below the columns. */
  grid?: FlowColumnBox & { y: number }
}) {
  return (
    <ViewportPortal>
      {columns.map((c, i) => {
        const { says, icon: Icon, tone } = label(i, columns.length)
        return (
          <div
            key={`${c.x}`}
            className="gx-flow-head absolute flex items-center gap-2 px-3 h-9 rounded-xl"
            style={{ transform: `translate(${c.x}px, ${-ABOVE}px)`, width: c.w, '--gx-head': `rgb(${tone})` } as React.CSSProperties}
            data-flow-column={i}
          >
            <span className="w-6 h-6 rounded-lg flex items-center justify-center flex-shrink-0" style={{ background: `rgb(${tone} / 0.14)`, color: `rgb(${tone})` }}>
              <Icon className="w-3.5 h-3.5" />
            </span>
            <span className="gx-flow-head__label truncate text-[12.5px] font-semibold text-ink">{says}</span>
            <span className="gx-flow-head__count ml-auto text-[11px] tabular-nums text-ink-muted">{c.count.toLocaleString()}</span>
          </div>
        )
      })}
      {grid && (
        <div
          className="gx-flow-head absolute flex items-center gap-2 px-3 h-9 rounded-xl"
          style={{ transform: `translate(${grid.x}px, ${grid.y - ABOVE}px)`, width: grid.w, '--gx-head': 'rgb(148 163 184)' } as React.CSSProperties}
          data-flow-column="unlinked"
        >
          <span className="w-6 h-6 rounded-lg flex items-center justify-center flex-shrink-0 bg-black/[0.05] dark:bg-white/[0.08] text-ink-muted">
            <CircleDashed className="w-3.5 h-3.5" />
          </span>
          <span className="gx-flow-head__label truncate text-[12.5px] font-semibold text-ink">No lineage on the board</span>
          <span className="gx-flow-head__count ml-auto text-[11px] tabular-nums text-ink-muted">{grid.count.toLocaleString()}</span>
        </div>
      )}
    </ViewportPortal>
  )
})
