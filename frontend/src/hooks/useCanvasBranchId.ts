import { useEffectiveBranchId } from '@/store/branchStore'
import { useWorkspacesStore } from '@/store/workspaces'
import { canvasScopeWorkspaceId } from '@/lib/canvasScope'
import type { ViewConfiguration } from '@/types/schema'

/** The draft a view's canvas reads (null on Published), scoped as the canvas scopes versioning:
 *  the view's own workspace (`canvasScopeWorkspaceId`), its data source and its id. The canvas
 *  and its load both ask this, so the branch whose layout the canvas reads (`layoutBranchId`) is
 *  the one the load waits for. */
export function useCanvasBranchId(
  view: Pick<ViewConfiguration, 'id' | 'workspaceId' | 'dataSourceId'> | null | undefined,
): string | null {
  const activeWorkspaceId = useWorkspacesStore((s) => s.activeWorkspaceId)
  const scopeWsId = canvasScopeWorkspaceId(view?.workspaceId, activeWorkspaceId)
  return useEffectiveBranchId(scopeWsId ?? '', view?.dataSourceId ?? null, view?.id ?? null)
}
