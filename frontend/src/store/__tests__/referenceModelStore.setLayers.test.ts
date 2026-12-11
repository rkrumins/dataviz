/**
 * setLayers takes the view's own `referenceLayout.layers` array — the same object the pending
 * layout save holds. It must never reorder that array: sorting it in place (by a stale `sequence`)
 * put a just-reordered layout back into its old array order before it was saved, while `order`
 * kept the new one, so every reader of the array's order (publish, the wizard, templates) undid
 * the reorder.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { useReferenceModelStore } from '../referenceModelStore'
import type { ViewLayerConfig } from '@/types/schema'

const layer = (id: string, order: number, sequence?: number): ViewLayerConfig =>
  ({ id, name: id, order, ...(sequence !== undefined ? { sequence } : {}) }) as ViewLayerConfig

beforeEach(() => {
  useReferenceModelStore.setState({ layers: [], layerSequence: [] } as never)
})

describe('referenceModelStore.setLayers', () => {
  it('leaves the array it is given in its own order', () => {
    // A reorder: C moved to the front, `order` renumbered, `sequence` still the old one.
    const layers = [layer('C', 0, 2), layer('A', 1, 0), layer('B', 2, 1)]
    useReferenceModelStore.getState().setLayers(layers)
    expect(layers.map((l) => l.id)).toEqual(['C', 'A', 'B'])
  })

  it('sequences the layers by `order`, as the canvas draws them', () => {
    useReferenceModelStore.getState().setLayers([layer('C', 0, 2), layer('A', 1, 0), layer('B', 2, 1)])
    expect(useReferenceModelStore.getState().layerSequence).toEqual(['C', 'A', 'B'])
  })

  it('sequences a stored array that is not in display order', () => {
    useReferenceModelStore.getState().setLayers([layer('B', 1), layer('A', 0)])
    expect(useReferenceModelStore.getState().layerSequence).toEqual(['A', 'B'])
  })
})
