/**
 * The board in miniature, bottom right — a way across it, not a picture: drag to pan, scroll to
 * zoom, click a card to fly to it. It folds away to its header. Open containers paint as a faint
 * wash so the cards they hold stand out.
 */
import { useState } from 'react'
import { MiniMap, Panel, useReactFlow } from '@xyflow/react'
import { ChevronDown, Map as MapIcon } from 'lucide-react'
import { cn } from '@/lib/utils'
import { reducedMotion } from '../motion'
import type { BoardNode } from '../toFlow'

const isFrame = (n: BoardNode) => n.data.kind === 'entity' && n.data.entity.display === 'frame' && n.data.arrangement === 'nested'

/** A colour at 15%: hex gets an alpha byte; anything else is mixed with transparent. */
const faint = (color: string) => (/^#[0-9a-f]{6}$/i.test(color) ? `${color}26` : `color-mix(in srgb, ${color} 15%, transparent)`)

export function BoardMap({ colorOf }: { colorOf: (node: BoardNode) => string }) {
  const [open, setOpen] = useState(true)
  const rf = useReactFlow<BoardNode>()
  return (
    <Panel position="bottom-right" className="!m-3 nopan nodrag" style={{ bottom: 'var(--trace-dock-height, 0px)' }}>
      <section aria-label="Map of the board" className="glass-panel-subtle rounded-xl overflow-hidden shadow-lg">
        <div className="flex items-center gap-2 px-2.5 h-7 border-b border-black/[0.06] dark:border-white/[0.08]">
          <MapIcon className="w-3 h-3 flex-shrink-0 text-accent-lineage" aria-hidden />
          <span className="text-[9.5px] font-semibold uppercase tracking-[0.1em] text-ink-muted/70">Map</span>
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-label={open ? 'Hide the map' : 'Show the map'}
            className="-mr-1 ml-auto w-5 h-5 flex items-center justify-center rounded text-ink-muted/70 hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
          >
            <ChevronDown className={cn('w-3 h-3 transition-transform', !open && 'rotate-180')} />
          </button>
        </div>
        {open && (
          <MiniMap<BoardNode>
            ariaLabel="Map of the board"
            pannable
            zoomable
            offsetScale={2}
            nodeBorderRadius={3}
            nodeStrokeWidth={0}
            className="nx-lens-minimap"
            nodeColor={(n) => (isFrame(n) ? faint(colorOf(n)) : colorOf(n))}
            maskColor="rgba(15,23,42,0.08)"
            maskStrokeColor="rgb(var(--nx-accent-lineage-rgb))"
            maskStrokeWidth={2}
            onNodeClick={(_, node) => void rf.fitView({ nodes: [{ id: node.id }], padding: 0.6, maxZoom: 1.1, duration: reducedMotion() ? 0 : 320 })}
          />
        )}
      </section>
    </Panel>
  )
}
