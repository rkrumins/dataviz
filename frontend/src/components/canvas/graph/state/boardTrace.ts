/**
 * A trace on the board, as its cards read it — kept outside the node data, so a trace landing,
 * widening or narrowing re-renders only the cards whose mark changed:
 *  - each drawn card's mark: its part in the lineage (the focus, upstream, downstream, both, or a
 *    container holding what is), its hop, and how much inside it is on the lineage;
 *  - the entities the trace walked: a trace reaches entities the board never loaded, and never
 *    writes them into the canvas store (leaving a trace leaves the board as it was), so a card
 *    finds its entity here when the store has none.
 */
import { createContext, useCallback, useContext, useSyncExternalStore } from 'react'
import { nodeIndexOf } from '@/lib/storeIndex'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import type { TraceCard } from '@/hooks/lib/traceViewModel'

export interface TraceMark {
  role: TraceCard['role']
  /** Its column: upstream negative, the focus 0, downstream positive. */
  hop: number
  /** What inside it is on the lineage (itself excluded). */
  onLineage: number
  /** Known only from a roll-up so far: about this many flows. */
  approx?: number
}

const NO_MARKS: ReadonlyMap<string, TraceMark> = new Map()
const NO_ENTITIES: ReadonlyMap<string, LineageNode> = new Map()

const same = (a: TraceMark, b: TraceMark) =>
  a.role === b.role && a.hop === b.hop && a.onLineage === b.onLineage && a.approx === b.approx

export class BoardTrace {
  private on = false
  private marks: ReadonlyMap<string, TraceMark> = NO_MARKS
  private entities: ReadonlyMap<string, LineageNode> = NO_ENTITIES
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  isOn = () => this.on
  mark = (id: string): TraceMark | undefined => this.marks.get(id)
  entity = (id: string): LineageNode | undefined => this.entities.get(id)

  /** The trace on the board now. A card whose mark did not change keeps the same object, so it
   *  does not re-render. */
  set(on: boolean, marks: ReadonlyMap<string, TraceMark>, entities: ReadonlyMap<string, LineageNode>) {
    let changed = on !== this.on || entities !== this.entities || marks.size !== this.marks.size
    const merged = new Map<string, TraceMark>()
    for (const [id, m] of marks) {
      const known = this.marks.get(id)
      const kept = known && same(known, m) ? known : m
      if (kept !== known) changed = true
      merged.set(id, kept)
    }
    if (!changed) return
    this.on = on
    this.marks = merged.size > 0 ? merged : NO_MARKS
    this.entities = entities
    for (const l of this.listeners) l()
  }
}

export const BoardTraceContext = createContext<BoardTrace | null>(null)

const NO_TRACE = new BoardTrace()
const useTraceStore = () => useContext(BoardTraceContext) ?? NO_TRACE

/** A trace holds the board. */
export function useTracing(): boolean {
  const trace = useTraceStore()
  return useSyncExternalStore(trace.subscribe, trace.isOn, () => false)
}

/** A drawn card's part in the trace on the board (none outside a trace). */
export function useTraceMark(id: string): TraceMark | undefined {
  const trace = useTraceStore()
  return useSyncExternalStore(trace.subscribe, () => trace.mark(id), () => undefined)
}

/** An entity the board draws: as loaded, else as the trace on the board walked it. */
export function useBoardEntity(id: string | null | undefined): LineageNode | undefined {
  const trace = useTraceStore()
  const loaded = useCanvasStore((s) => (id ? nodeIndexOf(s.nodes).get(id) : undefined))
  const traced = useSyncExternalStore(trace.subscribe, () => (id ? trace.entity(id) : undefined), () => undefined)
  return loaded ?? traced
}

/** Looks up the entities the board draws, as useBoardEntity does, when called — for what is read
 *  only on demand (a folded chain's names), so nothing re-renders as the stores change. */
export function useBoardEntityReader(): (id: string) => LineageNode | undefined {
  const trace = useTraceStore()
  return useCallback((id: string) => nodeIndexOf(useCanvasStore.getState().nodes).get(id) ?? trace.entity(id), [trace])
}
