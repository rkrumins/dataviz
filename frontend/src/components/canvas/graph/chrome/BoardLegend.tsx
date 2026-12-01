/**
 * What the board's marks mean — a key the reader opens beside the zoom: the lines between cards
 * (in the colours a pointed card's lineage takes) and the ports on a card's sides.
 */
import { useState } from 'react'
import { Info, X } from 'lucide-react'
import { PortLegend } from '../../context-view/LineageGuide'

function LineSwatch({ color, dash }: { color: string; dash?: string }) {
  return (
    <svg width="30" height="10" viewBox="0 0 30 10" className="flex-shrink-0" aria-hidden>
      <path d="M1 5 H23" stroke={color} strokeWidth="2" strokeLinecap="round" strokeDasharray={dash} fill="none" />
      <path d="M23 1.5 L29 5 L23 8.5 Z" fill={color} />
    </svg>
  )
}

const LINES: { color: string; dash?: string; says: string }[] = [
  { color: 'rgb(var(--nx-lineage-in-rgb))', says: 'Flows in — upstream of what you point at' },
  { color: 'rgb(var(--nx-lineage-out-rgb))', says: 'Flows out — downstream of it' },
  { color: 'var(--nx-text-muted)', says: 'Lineage, in its relationship’s colour' },
  { color: 'var(--nx-text-muted)', dash: '4 4', says: 'Rolled up from what a card holds' },
]

export function BoardLegend() {
  const [open, setOpen] = useState(false)
  return (
    <div className="relative">
      {open && (
        <section
          aria-label="Legend"
          className="absolute bottom-full left-0 mb-2 w-[272px] glass-panel-subtle rounded-xl shadow-lg p-3 flex flex-col gap-2.5 animate-in fade-in slide-in-from-bottom-1 duration-150"
        >
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-muted">Legend</span>
            <button
              type="button"
              className="w-5 h-5 rounded flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08]"
              aria-label="Close the legend"
              onClick={() => setOpen(false)}
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
          <ul className="flex flex-col gap-1.5">
            {LINES.map((l) => (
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
            Thicker lines carry more flows. Point at a card to light its lineage; a hollow port has lineage off this board.
          </p>
        </section>
      )}
      <button
        type="button"
        className="nodrag nopan glass-panel-subtle rounded-xl h-9 px-3 flex items-center gap-1.5 shadow-lg text-[12px] font-medium text-ink-secondary hover:text-ink transition-colors"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <Info className="w-4 h-4" /> Legend
      </button>
    </div>
  )
}
