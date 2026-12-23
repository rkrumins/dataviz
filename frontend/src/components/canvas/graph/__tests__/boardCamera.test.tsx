/**
 * Moving the camera, R5.5: a drag across the bare board keeps the pointer for the board until it
 * lets go (the cards sliding under it are neither hit-tested nor pointed at), and the layers drawn
 * in the viewport look nothing up as it moves — React Flow's own portal searched the board's DOM for
 * its target on every change to the flow's store (ViewportPortal.tsx).
 */
import { useEffect } from 'react'
import { act, fireEvent, render } from '@testing-library/react'
import { ReactFlow, ReactFlowProvider, useStoreApi } from '@xyflow/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { GraphBoard } from '../GraphBoard'
import type { BoardNode } from '../toFlow'
import { ViewportPortal } from '../ViewportPortal'

const flow: { store?: ReturnType<typeof useStoreApi> } = {}
function Grab() {
  const store = useStoreApi()
  useEffect(() => { flow.store = store }, [store])
  return null
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('moving the camera', () => {
  it('keeps the pointer through a drag across the bare board, and not one begun on a card', () => {
    // jsdom has no pointer capture.
    const capture = vi.fn()
    Object.defineProperty(Element.prototype, 'setPointerCapture', { configurable: true, value: capture })
    try {
      const card = { id: 'a', type: 'default', position: { x: 0, y: 0 }, width: 200, height: 60, data: { label: 'A' } } as unknown as BoardNode
      render(
        <ReactFlowProvider>
          <div style={{ width: 800, height: 600 }}><GraphBoard nodes={[card]} cull={false} /></div>
        </ReactFlowProvider>,
      )
      const pane = document.querySelector('.react-flow__pane')!
      fireEvent.pointerDown(pane, { button: 0, pointerId: 7 })
      expect(capture).toHaveBeenCalledWith(7)
      capture.mockClear()
      // A card pressed: it is dragged, or clicked, as React Flow has it.
      fireEvent.pointerDown(document.querySelector('.react-flow__node')!, { button: 0, pointerId: 8 })
      // The right button opens the board's menu.
      fireEvent.pointerDown(pane, { button: 2, pointerId: 9 })
      expect(capture).not.toHaveBeenCalled()
    } finally {
      delete (Element.prototype as { setPointerCapture?: unknown }).setPointerCapture
    }
  })

  it('draws the viewport’s layers there, and looks nothing up as the camera moves', () => {
    render(
      <ReactFlowProvider>
        <div style={{ width: 800, height: 600 }}>
          <ReactFlow nodes={[]} edges={[]}>
            <ViewportPortal><svg data-testid="layer" /></ViewportPortal>
            <Grab />
          </ReactFlow>
        </div>
      </ReactFlowProvider>,
    )
    const layer = document.querySelector('[data-testid="layer"]')
    expect(layer?.parentElement?.classList.contains('react-flow__viewport-portal')).toBe(true)
    const looks = vi.spyOn(Element.prototype, 'querySelector')
    act(() => { flow.store!.setState({ transform: [-100, -50, 0.5] }) })
    act(() => { flow.store!.setState({ transform: [-300, -50, 0.5] }) })
    expect(looks.mock.calls.filter(([selector]) => String(selector).includes('viewport-portal'))).toHaveLength(0)
    // Still drawn where it was.
    expect(document.querySelector('[data-testid="layer"]')).toBe(layer)
  })
})
