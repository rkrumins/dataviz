/**
 * What a draft's save changes in what the reader holds — the selection and the drawer: an entity
 * the save created stays selected, and the drawer stays on it, under its real id.
 */
import type { DrawerEntry, useCanvasStore } from '@/store/canvas'

type CanvasState = ReturnType<typeof useCanvasStore.getState>
type Held = Pick<CanvasState, 'selectedNodeIds' | 'drawerNodeId' | 'drawerNodeIds' | 'drawerHistory'>

/** The parts holding a renamed entity (old → new id), renamed; nothing when none does. */
export function remapHeld(s: Held, ids: ReadonlyMap<string, string>): Partial<Held> {
  const to = (id: string) => ids.get(id) ?? id
  const out: Partial<Held> = {}
  if (s.selectedNodeIds.some((id) => ids.has(id))) out.selectedNodeIds = s.selectedNodeIds.map(to)
  if (s.drawerNodeId && ids.has(s.drawerNodeId)) out.drawerNodeId = to(s.drawerNodeId)
  if (s.drawerNodeIds?.some((id) => ids.has(id))) out.drawerNodeIds = s.drawerNodeIds.map(to)
  const entries = s.drawerHistory.entries.map((e): DrawerEntry =>
    e.kind === 'node' && ids.has(e.id) ? { ...e, id: to(e.id) }
      : e.kind === 'nodes' && e.ids.some((id) => ids.has(id)) ? { ...e, ids: e.ids.map(to) }
      : e)
  if (entries.some((e, i) => e !== s.drawerHistory.entries[i])) out.drawerHistory = { ...s.drawerHistory, entries }
  return out
}
