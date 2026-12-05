/**
 * What is on the board, and what each mark means — a key the reader opens beside the zoom. Its
 * rows are the relationships drawn: lineage (as one), then each other relationship type of the
 * view, with how many the board holds; each can be hidden, or shown alone. Below them, what the
 * lineage colours and the ports on a card's sides mean.
 */
import { useState } from 'react'
import { Eye, EyeOff, Info, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { AnchoredPanel } from '@/components/ui/AnchoredPanel'
import { PortLegend } from '../../context-view/LineageGuide'
import { formatCount } from '../lines/geometry'

/** One kind of line on the board: lineage, or one relationship type. */
export interface LegendRow {
  /** Its filter key: `LINEAGE_KEY`, or the type. */
  key: string
  label: string
  color: string
  dash: string
  arrow: boolean
  /** How many relationships of it the board holds. */
  count: number
}

function LineSwatch({ color, dash, arrow = true }: { color: string; dash?: string; arrow?: boolean }) {
  return (
    <svg width="30" height="10" viewBox="0 0 30 10" className="flex-shrink-0" aria-hidden>
      <path d={arrow ? 'M1 5 H23' : 'M1 5 H29'} stroke={color} strokeWidth="2" strokeLinecap="round" strokeDasharray={dash && dash !== 'none' ? dash : undefined} fill="none" />
      {arrow && <path d="M23 1.5 L29 5 L23 8.5 Z" fill={color} />}
    </svg>
  )
}

const MEANING: { color: string; dash?: string; says: string }[] = [
  { color: 'rgb(var(--nx-lineage-in-rgb))', says: 'Flows in — upstream of what you point at' },
  { color: 'rgb(var(--nx-lineage-out-rgb))', says: 'Flows out — downstream of it' },
  { color: 'var(--nx-text-muted)', dash: '4 4', says: 'Rolled up from what a card holds' },
]

const ROW_TOOL = 'nodrag nopan h-6 rounded-md flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08] transition-colors'

export function BoardLegend({ rows, hidden, onToggle, onSolo, onShowAll }: {
  rows: readonly LegendRow[]
  /** The keys hidden. */
  hidden: ReadonlySet<string>
  onToggle: (key: string) => void
  /** Show only this kind of line. */
  onSolo: (key: string) => void
  onShowAll: () => void
}) {
  const [open, setOpen] = useState(false)
  const hiddenCount = rows.filter((r) => hidden.has(r.key)).length
  return (
    <div className="relative">
      {open && (
        <AnchoredPanel
          side="top"
          offset={8}
          role="region"
          aria-label="Legend"
          className="w-[304px] glass-panel-subtle rounded-xl shadow-lg p-3 flex flex-col gap-2.5 animate-in fade-in slide-in-from-bottom-1 duration-150"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-muted">On the board</span>
            <span className="flex items-center gap-1">
              {hiddenCount > 0 && (
                <button type="button" className={cn(ROW_TOOL, 'px-1.5 text-[11px] font-medium text-accent-lineage')} onClick={onShowAll}>
                  Show all
                </button>
              )}
              <button type="button" className={cn(ROW_TOOL, 'w-6')} aria-label="Close the legend" onClick={() => setOpen(false)}>
                <X className="w-3.5 h-3.5" />
              </button>
            </span>
          </div>
          {rows.length === 0 ? (
            <p className="text-[11.5px] text-ink-muted">No relationships drawn yet — open something to see what it holds and what it is joined to.</p>
          ) : (
            <ul className="flex flex-col gap-0.5" aria-label="Relationships on the board">
              {rows.map((row) => {
                const off = hidden.has(row.key)
                return (
                  <li key={row.key} className={cn('group/row flex items-center gap-2 h-7 pl-1 pr-0.5 rounded-lg hover:bg-black/[0.03] dark:hover:bg-white/[0.04]', off && 'opacity-50')}>
                    <button
                      type="button"
                      className={cn(ROW_TOOL, 'w-6')}
                      aria-label={off ? `Show ${row.label}` : `Hide ${row.label}`}
                      aria-pressed={!off}
                      onClick={() => onToggle(row.key)}
                    >
                      {off ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                    </button>
                    <LineSwatch color={row.color} dash={row.dash} arrow={row.arrow} />
                    <span className="flex-1 min-w-0 truncate text-[12px] text-ink" title={row.label}>{row.label}</span>
                    {!off && <span className="text-[11px] tabular-nums text-ink-muted">{formatCount(row.count)}</span>}
                    <button
                      type="button"
                      className={cn(ROW_TOOL, 'px-1.5 text-[10.5px] font-medium opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100')}
                      onClick={() => onSolo(row.key)}
                    >
                      Only
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
          <div className="h-px bg-black/[0.06] dark:bg-white/[0.08]" />
          <ul className="flex flex-col gap-1.5">
            {MEANING.map((l) => (
              <li key={l.says} className="flex items-center gap-2 text-[11.5px] text-ink-secondary">
                <LineSwatch color={l.color} dash={l.dash} />
                {l.says}
              </li>
            ))}
          </ul>
          <div className="flex flex-col gap-1">
            <span className="text-[11px] text-ink-muted">Ports on a card’s sides</span>
            <PortLegend />
          </div>
          <p className="text-[10.5px] leading-snug text-ink-muted">
            Thicker lines carry more. Point at a card to light everything it is joined to; a hollow port has lineage off this board.
          </p>
        </AnchoredPanel>
      )}
      <button
        type="button"
        className="nodrag nopan glass-panel-subtle rounded-xl h-9 px-3 flex items-center gap-1.5 shadow-lg text-[12px] font-medium text-ink-secondary hover:text-ink transition-colors"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <Info className="w-4 h-4" /> Legend
        {hiddenCount > 0 && <span className="text-accent-lineage">· {hiddenCount} hidden</span>}
      </button>
    </div>
  )
}
