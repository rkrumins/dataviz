/**
 * Layer — which overlay is on top: one opened from inside another stacks above it.
 *
 * WHY: every overlay picked its own z-index, and the numbers drifted. The shared Drawer and Dialog
 * sat at 60 and a data source's panel at 61, so the graph settings drawer it opened slid in BEHIND
 * it, and being modal it left the panel on top inert too: nothing on either could be used.
 *
 * HOW: an overlay's z-index is its own (`floor`) or one above the overlay it was opened from,
 * whichever is higher, and it hands its own down to what opens inside it. React context crosses
 * portals, so this follows who opened whom, not where the node lands in the DOM; and it is worked
 * out in render, so nothing depends on which overlay mounted first.
 *
 * USE: the shared Drawer and Dialog take part already. A hand-rolled overlay that can open another
 * wraps what it renders in `<Layer value={its z-index}>`.
 */
import { createContext, useContext } from 'react'

const LayerContext = createContext(0)

/** The z-index for an overlay whose own is `floor`: above the overlay it was opened from. */
export function useLayer(floor: number): number {
    return Math.max(floor, useContext(LayerContext) + 1)
}

/** What opens inside it stacks above its `value`, a z-index. */
export const Layer = LayerContext.Provider
