/**
 * The board's motion and zoom bands: how long a moved box glides, when motion is off, and which
 * level of detail a zoom shows.
 */

/** How long a moved box takes to reach its new place. */
export const TWEEN_MS = 220
/** Past this many moved boxes, they jump: a tween that size costs more than it says. */
export const TWEEN_MAX = 150

export const reducedMotion = () =>
  typeof window !== 'undefined' && (
    document.documentElement.classList.contains('reduce-motion')
    || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
  )

export type LodBand = 'near' | 'mid' | 'far'

/** At and above NEAR a card says everything; at and below FAR the board reads like a map. */
export const LOD_NEAR = 0.7
export const LOD_FAR = 0.35
const HYSTERESIS = 0.03

/** The band a zoom shows, with a little hysteresis so a zoom resting on a boundary doesn't flicker. */
export function lodBand(zoom: number, current: LodBand | null): LodBand {
  const near = current === 'near' ? LOD_NEAR - HYSTERESIS : LOD_NEAR + HYSTERESIS
  const far = current === 'far' ? LOD_FAR + HYSTERESIS : LOD_FAR - HYSTERESIS
  if (zoom >= near) return 'near'
  if (zoom <= far) return 'far'
  return 'mid'
}

/** The inverse zoom in eighth-octave steps: what is sized from it (titles that keep a size that
 *  reads) changes a step at a time, not on every frame of a zoom. */
export const invZoomStep = (zoom: number) => Math.pow(2, Math.round(Math.log2(1 / zoom) * 8) / 8)
