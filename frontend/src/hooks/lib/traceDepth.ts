/**
 * How far a new trace looks, each way — shared by every canvas that traces.
 */
import { usePreferencesStore } from '@/store/preferences'
import { FULL_WALK_INITIAL_DEPTH } from '../useLensWalk'

/** The hops a new trace opens on: the reader's default (preferences), within the hops the walk
 *  holds. */
export function openingTraceDepth(): { up: number; down: number } {
  const depth = usePreferencesStore.getState().defaultTraceDepth
    ?? usePreferencesStore.getInitialState().defaultTraceDepth
  const within = (n: number) => (Number.isFinite(n) ? Math.max(0, Math.min(FULL_WALK_INITIAL_DEPTH, Math.round(n))) : 1)
  return { up: within(depth.up), down: within(depth.down) }
}
