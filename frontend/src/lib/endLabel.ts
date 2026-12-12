/** An edge end's name as the canvas has it, for a summary a person reads — never a raw urn. */
import { useCanvasStore } from '@/store/canvas'
import { formatUrnLabel } from '@/lib/urnLabels'

export function endLabelOf(id: string): string {
  const node = useCanvasStore.getState().nodes.find((n) => n.id === id || n.data?.urn === id)
  return (node?.data?.label as string | undefined) ?? (node ? node.id : formatUrnLabel(id))
}
