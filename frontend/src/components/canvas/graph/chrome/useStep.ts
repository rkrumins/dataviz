/**
 * A step of a path on the board's chrome (the breadcrumbs, the selection trail): its name for this
 * persona and its type's look.
 */
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { nodeIndexOf } from '@/lib/storeIndex'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { useCanvasStore } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'

export function useStep(id: string) {
  const node = useCanvasStore((s) => nodeIndexOf(s.nodes).get(id))
  const persona = usePersonaMode()
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  return {
    name: resolveEntityName(node?.data, persona, id),
    icon: type?.visual?.icon ?? generateIconFallback(typeId),
    color: type?.visual?.color ?? generateColorFromType(typeId),
  }
}
