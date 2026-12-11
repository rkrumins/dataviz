/**
 * A card's or row's change mark: `added`, `modified` or `removed`, `:staged` while it waits for
 * Review & Save, `:committed` once saved on the draft — one string, so a card re-renders only when
 * its own mark changes. Read from the canvases' shared decoration; an entity deleted with its
 * container is marked by its own node (`isPending: 'delete'`), which no staged change names.
 */
import { useEntityDecoration } from '@/features/versioning/canvas/useDiffDecoration'

export type ChangeMark = `${'added' | 'modified' | 'removed'}:${'staged' | 'committed'}`

export function useChangeMark(id: string | null | undefined, pending?: unknown): ChangeMark | undefined {
  const d = useEntityDecoration(id)
  if (d) return `${d.status}:${d.state}`
  return pending === 'delete' ? 'removed:staged' : undefined
}
