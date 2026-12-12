/** What a delete takes with it: a relationship is named by its ends — from the delete's own
 *  preview inside it, as the canvas has it outside — never by the tail of an id. */
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'

import { CascadeImpactList } from '../CascadeImpactList'
import { useCanvasStore, type LineageNode } from '@/store/canvas'

beforeEach(() => {
  useCanvasStore.setState({
    nodes: [{ id: 'urn:revenue', type: 'generic', position: { x: 0, y: 0 }, data: { label: 'Revenue', urn: 'urn:revenue' } } as unknown as LineageNode],
    edges: [],
  })
})

describe('CascadeImpactList — the relationships a delete removes', () => {
  it('names both ends of each, and says what it is', () => {
    render(<CascadeImpactList rootUrn="urn:sales" impact={{
      nodes: [{ urn: 'urn:sales', displayName: 'Sales' }, { entityId: 'urn:orders', urn: 'urn:orders', displayName: 'Orders' }],
      edges: [{ entityId: 'e1', edgeType: 'FEEDS', sourceEntityId: 'urn:orders', targetEntityId: 'urn:revenue' }],
      nodeTotal: 2, edgeTotal: 1,
    }} />)
    const row = screen.getByText('Feeds', { exact: false }).closest('li')!
    expect(row).toHaveTextContent(/Orders.*Revenue.*Feeds/)
    expect(row).not.toHaveTextContent('urn:')
  })
})
