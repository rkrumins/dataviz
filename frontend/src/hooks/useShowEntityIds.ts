/**
 * Whether this reader sees entity IDs beside names: in the Technical view, while Show entity IDs is
 * on (the canvas's Display menu, and Preferences). The Business view never shows them.
 */
import { usePersonaMode } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'

export function useShowEntityIds(): boolean {
  const technical = usePersonaMode() === 'technical'
  const on = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  return technical && on
}
