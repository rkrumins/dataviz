import type { QueryClient } from '@tanstack/react-query'
import { invalidateAggregatedEdges } from '@/hooks/useAggregatedLineage'
import { queryClient as appQueryClient } from '@/lib/queryClient'
import { releaseProviderCaches } from '@/providers/providerPool'
import { useBranchStore } from '@/store/branchStore'
import { VERSIONING_KEYS } from '@/features/versioning/hooks/useVersioning'

/** An import wrote to a draft on the server: the canvas, its counts and its roll-ups read it again.
 *  The Import dialog calls it as it closes on an import that changed anything; the imports tray when
 *  an import into the draft the canvas is on ends while no dialog shows it. */
export function rereadImportedDraft(qc: QueryClient = appQueryClient): void {
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.all })
  invalidateAggregatedEdges()
  releaseProviderCaches()
  useBranchStore.getState().bumpDraftEpoch()
  useBranchStore.getState().setCommittedDiffHidden(false)
}
