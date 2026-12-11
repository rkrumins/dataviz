/**
 * ImportingChip — on the canvas's bar, the imports writing into the graph the canvas shows.
 *
 * On a draft an import is writing into, it says how far that import has got ("Importing into this
 * draft… 42%") and how many more are running into the graph's other drafts; on Published, how many
 * are running into the graph (each into a draft of its own). Clicking it opens the import in the
 * Import dialog, or, with several, lists them to choose from (Esc or a click elsewhere closes the
 * list). Says nothing while none runs. When one into this draft ends, the canvas reads the draft
 * again (`backgroundImports`).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, Loader2 } from 'lucide-react'
import { AnchoredPanel } from '@/components/ui/AnchoredPanel'
import { importProgress, showImport, startedByMe, useBackgroundImports, useFollowImports } from './backgroundImports'

export function ImportingChip({ workspaceId, graphId, branchId }: {
  workspaceId: string
  graphId: string | null
  /** The draft the canvas is on; null on Published. */
  branchId: string | null
}) {
  useFollowImports(graphId ? workspaceId : null)
  const running = useBackgroundImports((s) => s.running)
  const rows = useMemo(
    () => (graphId ? running.filter((r) => r.wsId === workspaceId && r.graphId === graphId) : []),
    [running, workspaceId, graphId],
  )
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', away)
    return () => document.removeEventListener('mousedown', away)
  }, [open])

  if (!rows.length) return null
  const here = branchId ? rows.find((r) => r.branchId === branchId) ?? null : null
  const others = rows.length - (here ? 1 : 0)
  const pct = here ? importProgress(here).pct : null
  const label = here
    ? `Importing into this draft…${pct != null ? ` ${pct}%` : ''}`
    : `${rows.length === 1 ? 'An import is' : `${rows.length} imports are`} running into this graph`
  const several = rows.length > 1

  return (
    <span ref={root} className="relative inline-flex"
      onKeyDown={(e) => { if (e.key === 'Escape' && open) { e.stopPropagation(); setOpen(false) } }}>
      <button type="button" aria-haspopup={several ? 'menu' : undefined} aria-expanded={several ? open : undefined}
        onClick={() => (several ? setOpen((v) => !v) : showImport(rows[0]))}
        className="inline-flex items-center gap-1.5 pl-2 pr-2.5 py-0.5 rounded-full text-[11px] font-medium bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 border border-indigo-500/20 hover:bg-indigo-500/15 transition-colors tabular-nums">
        <Loader2 className="w-3 h-3 animate-spin" aria-hidden />
        {label}
        {here && others > 0 && <span className="opacity-75">· +{others} more into this graph</span>}
        {several && <ChevronDown className="w-3 h-3 opacity-70" aria-hidden />}
      </button>
      {open && several && (
        <AnchoredPanel role="menu" aria-label="Imports running into this graph"
          className="w-72 p-1 rounded-xl bg-canvas-elevated border border-glass-border shadow-glass-lg">
          {rows.map((r) => (
            <button key={r.jobId} type="button" role="menuitem"
              onClick={() => { setOpen(false); showImport(r) }}
              className="w-full text-left px-2.5 py-2 rounded-lg hover:bg-black/[0.04] dark:hover:bg-white/[0.06] focus:outline-none focus-visible:bg-accent-lineage/10">
              <span className="block text-[12.5px] font-semibold text-ink truncate">
                {r.branchId === branchId ? 'This draft' : r.branchName || 'A draft'}
              </span>
              <span className="block text-[11px] text-ink-muted truncate">
                {importProgress(r).label} · started by {startedByMe(r) ? 'you' : r.startedByName ?? 'someone else'}
              </span>
            </button>
          ))}
        </AnchoredPanel>
      )}
    </span>
  )
}
