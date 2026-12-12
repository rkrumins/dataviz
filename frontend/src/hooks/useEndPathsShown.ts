/**
 * Whether this reader wants to see where each end of a relationship sits (Display › Relationships):
 * in lists and drawers, or — a second switch, under the first — in the tip on a hovered line.
 */
import { usePreferencesStore } from '@/store/preferences'

export function useEndPathsShown(where: 'lists' | 'hover' = 'lists'): boolean {
  return usePreferencesStore((s) => (s.showEndPaths ?? true) && (where === 'lists' || (s.showEndPathsOnHover ?? true)))
}
