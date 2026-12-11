import { beforeEach, describe, expect, it } from 'vitest'

import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { __resetUrnLabels } from '@/lib/urnLabels'
import { endLabelOf } from '../endLabel'

const node = (id: string, label: string, urn = id): LineageNode =>
  ({ id, type: 'generic', position: { x: 0, y: 0 }, data: { label, type: 'dataset', urn } }) as unknown as LineageNode

beforeEach(() => {
  __resetUrnLabels()
  useCanvasStore.setState({ nodes: [node('n1', 'Orders', 'urn:li:dataset:orders')] })
})

describe('endLabelOf — an edge end, named for a summary a person reads', () => {
  it('names an end the canvas holds, by its id or its urn', () => {
    expect(endLabelOf('n1')).toBe('Orders')
    expect(endLabelOf('urn:li:dataset:orders')).toBe('Orders')
  })

  it('falls back to the distinguishing part of an urn the canvas does not hold', () => {
    expect(endLabelOf('urn:li:dataset:revenue')).toBe('revenue')
  })
})
