/**
 * The card's chevron on the Graph canvas. It is clicked, not dragged: React
 * Flow reads a press that moves a pixel as a node drag unless the button opts
 * out (`nodrag`), and the click never arrives. And a card whose child count the
 * server didn't give (null) still offers it when its type holds others —
 * unknown is not zero.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { ReactFlow, ReactFlowProvider, type Node } from '@xyflow/react'
import { beforeAll, describe, expect, it, vi } from 'vitest'

import { GenericNode } from '../GenericNode'
import { StaticViewSchemaProvider, type ResolvedViewSchema } from '@/providers/ViewExecutionContext'
import type { EntityTypeSchema } from '@/types/schema'

beforeAll(() => {
  class RO { observe() {} unobserve() {} disconnect() {} }
  ;(globalThis as { ResizeObserver?: unknown }).ResizeObserver = RO
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 900 })
  HTMLElement.prototype.getBoundingClientRect = function () {
    return { width: 600, height: 900, top: 0, left: 0, right: 600, bottom: 900, x: 0, y: 0, toJSON() {} } as DOMRect
  }
})

function entityType(id: string, canContain: string[]): EntityTypeSchema {
  return {
    id,
    name: id,
    pluralName: `${id}s`,
    description: '',
    visual: { icon: 'Box', color: '#6366f1', shape: 'rounded', size: 'md', borderStyle: 'solid', showInMinimap: true },
    fields: [],
    hierarchy: { level: 0, canContain, canBeContainedBy: [], defaultExpanded: false, rollUpFields: [] },
    behavior: { selectable: true, draggable: true, expandable: true, traceable: true, clickAction: 'select', doubleClickAction: 'expand' },
  }
}

const nodeTypes = { generic: GenericNode }

function renderCard(typeId: 'schema' | 'column', data: Record<string, unknown>) {
  const schema: ResolvedViewSchema = {
    entityTypes: [entityType('schema', ['table']), entityType('column', [])],
    relationshipTypes: [],
    containmentEdgeTypes: [],
    lineageEdgeTypes: [],
    rootEntityTypes: [],
  }
  const nodes: Node[] = [{
    id: 'n1',
    type: 'generic',
    position: { x: 0, y: 0 },
    data: { id: 'n1', typeId, name: 'Sales', urn: 'urn:li:schema:sales', ...data },
  }]
  render(
    <StaticViewSchemaProvider schema={schema}>
      <ReactFlowProvider>
        <ReactFlow nodes={nodes} edges={[]} nodeTypes={nodeTypes} proOptions={{ hideAttribution: true }} />
      </ReactFlowProvider>
    </StaticViewSchemaProvider>,
  )
}

const chevron = () => screen.queryByTitle('Expand on canvas')

describe('GenericNode — the chevron', () => {
  it('opts out of React Flow’s drag, so a press that moves a pixel is still a click', () => {
    const onToggleExpanded = vi.fn()
    renderCard('schema', { childCount: 3, onToggleExpanded })
    const button = chevron()!
    expect(button).toHaveClass('nodrag')
    expect(button).toHaveClass('nopan')
    fireEvent.click(button)
    expect(onToggleExpanded).toHaveBeenCalledWith('n1')
  })

  it('is offered when the count is unknown and the type holds others', () => {
    renderCard('schema', { childCount: null, onToggleExpanded: vi.fn() })
    expect(chevron()).toBeInTheDocument()
  })

  it('is not offered when the server says there is nothing inside', () => {
    renderCard('schema', { childCount: 0, onToggleExpanded: vi.fn() })
    expect(chevron()).toBeNull()
  })

  it('is not offered for an unknown count on a type that holds nothing', () => {
    renderCard('column', { childCount: null, onToggleExpanded: vi.fn() })
    expect(chevron()).toBeNull()
  })

  it('keeps the load-more button clear of React Flow’s drag too', () => {
    renderCard('schema', { childCount: 30, _hiddenCount: 10, onToggleExpanded: vi.fn() })
    const button = screen.getByTitle('Load 10 more items')
    expect(button).toHaveClass('nodrag')
    expect(button).toHaveClass('nopan')
  })
})
