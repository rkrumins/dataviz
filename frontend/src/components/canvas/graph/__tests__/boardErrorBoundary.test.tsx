/**
 * The new Graph canvas falls over on its own (R8.3).
 *
 * Rendered through CanvasRouter, with the canvases stood in for: a board that throws shows its
 * own fallback and nothing around it changes (the versioning bar stays up); the error is
 * reported once; "Reload the canvas" mounts the board afresh; "Open on the current Graph canvas"
 * opens the view on the current canvas for the visit, and the notice over it brings the board
 * back. A chunk that can't be downloaded offers a page reload instead, and the chunk is asked
 * for again before that.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { recordEvent, board, hydration } = vi.hoisted(() => ({
  recordEvent: vi.fn(),
  board: { crash: false as boolean | Error, mounts: 0 },
  hydration: vi.fn(),
}))

vi.mock('@/services/telemetryService', () => ({ recordEvent }))
vi.mock('@/components/canvas/graph/GraphExplorerCanvas', () => ({
  default: function Board() {
    if (board.crash) throw board.crash === true ? new TypeError('x is undefined at urn:col:orders.id') : board.crash
    board.mounts++
    return <div data-testid="board">the board</div>
  },
}))
vi.mock('@/components/canvas/GraphCanvas', () => ({
  GraphCanvas: () => <div data-testid="current-canvas">the current canvas</div>,
}))
vi.mock('@/components/canvas/HierarchyCanvas', () => ({ HierarchyCanvas: () => null }))
vi.mock('@/components/canvas/ReferenceModelCanvas', () => ({ ReferenceModelCanvas: () => null }))
vi.mock('@/hooks/useGraphHydration', () => ({
  useGraphHydration: (opts: unknown) => {
    hydration(opts)
    return { hydrationStatus: 'ready', hydrationPhase: 'complete', retryHydration: vi.fn(), autoRetryStopped: false, isLoading: false }
  },
  isHydrationFailure: () => false,
}))
vi.mock('@/features/versioning/components/CanvasVersioningBar', () => ({
  CanvasVersioningBar: () => <div data-testid="versioning-bar" />,
}))
vi.mock('@/features/canvas-drafts/useStagedDraftPersistence', () => ({
  useStagedDraftPersistence: () => ({ restoredCount: 0, dismissRestored: vi.fn(), discardAllStaged: vi.fn() }),
}))
vi.mock('@/features/versioning/model/useAutoDraftForBlankModel', () => ({ useAutoDraftForBlankModel: () => {} }))
vi.mock('@/providers/GraphProviderContext', async (actual) => ({
  ...(await actual<typeof import('@/providers/GraphProviderContext')>()),
  useGraphProviderContext: () => ({ providerVersion: 1 }),
}))

import { CanvasRouter } from '@/components/canvas/CanvasRouter'
import { useFeaturesStore, DEFAULT_FEATURES } from '@/store/features'
import { useSchemaStore } from '@/store/schema'
import { useBoardOptOut } from '@/store/graphExplorer'
import { resetClientErrorReportsForTests } from '@/lib/reportClientError'

function seed() {
  useFeaturesStore.setState({
    values: { ...DEFAULT_FEATURES, graphExplorerEnabled: true, versioningEnabled: true },
  } as never)
  useSchemaStore.setState({
    activeViewId: 'v1',
    schema: {
      id: 's', name: 's', version: '1', entityTypes: [], relationshipTypes: [], globalVisuals: {},
      containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: ['FLOWS_TO'], rootEntityTypes: [], defaultViewId: 'v1',
      views: [{
        id: 'v1', name: 'Estate', workspaceId: 'ws', dataSourceId: 'ds',
        content: { visibleEntityTypes: [], visibleRelationshipTypes: [], defaultDepth: 3, maxDepth: 10, rootEntityTypes: [] },
        layout: { type: 'graph' }, filters: {}, entityOverrides: {}, isDefault: true,
      }],
    },
  } as never)
}

let consoleError: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  seed()
  board.crash = false
  board.mounts = 0
  recordEvent.mockClear()
  resetClientErrorReportsForTests()
  useBoardOptOut.setState({ views: new Set() })
  // A boundary that catches logs the error, and React logs it again: expected here.
  consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(() => {
  consoleError.mockRestore()
})

describe('the board falls over on its own', () => {
  it('shows its fallback under the bars that stay up, and reports the error once', async () => {
    board.crash = true
    render(<CanvasRouter />)
    const fallback = await screen.findByTestId('board-error')
    expect(fallback).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('heading', { name: 'The new Graph canvas ran into a problem' })).toBeInTheDocument()
    expect(screen.getByText(/Anything you’ve staged in a draft is kept/)).toBeInTheDocument()
    // Not the router's own boundary: the versioning bar is still there.
    expect(screen.queryByText('This view encountered an error')).toBeNull()
    expect(screen.getByTestId('versioning-bar')).toBeInTheDocument()
    // The raw message waits behind Details.
    expect(screen.getByText('TypeError: x is undefined at urn:col:orders.id')).not.toBeVisible()

    expect(recordEvent).toHaveBeenCalledTimes(1)
    expect(recordEvent).toHaveBeenCalledWith('client.error', expect.objectContaining({
      surface: 'graph-board', viewId: 'v1', name: 'TypeError', message: 'x is undefined at <urn>',
    }))
    const { components } = recordEvent.mock.calls[0][1] as { components: string[] }
    expect(components).toContain('Board')
  })

  it('takes focus once the board, which held it, is gone', async () => {
    board.crash = true
    render(<CanvasRouter />)
    const fallback = await screen.findByTestId('board-error')
    expect(document.activeElement).toBe(fallback)
  })

  it('mounts the board afresh on "Reload the canvas"', async () => {
    board.crash = true
    render(<CanvasRouter />)
    await screen.findByTestId('board-error')
    board.crash = false
    fireEvent.click(screen.getByRole('button', { name: 'Reload the canvas' }))
    expect(await screen.findByTestId('board')).toBeInTheDocument()
    expect(board.mounts).toBe(1)
    expect(screen.queryByTestId('board-error')).toBeNull()
  })

  it('opens the view on the current Graph canvas for the visit, and comes back', async () => {
    board.crash = true
    render(<CanvasRouter />)
    await screen.findByTestId('board-error')
    hydration.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Open on the current Graph canvas' }))

    expect(await screen.findByTestId('current-canvas')).toBeInTheDocument()
    expect(useBoardOptOut.getState().views.has('v1')).toBe(true)
    expect(screen.getByText(/This view is open on the current Graph canvas/)).toBeInTheDocument()
    expect(screen.queryByTestId('board-error')).toBeNull()

    board.crash = false
    fireEvent.click(screen.getByRole('button', { name: 'Back to the new Graph canvas' }))
    expect(await screen.findByTestId('board')).toBeInTheDocument()
    expect(useBoardOptOut.getState().views.has('v1')).toBe(false)
    expect(screen.queryByText(/This view is open on the current Graph canvas/)).toBeNull()
  })

  it('leaves other views on the board', async () => {
    useBoardOptOut.getState().optOut('another-view')
    render(<CanvasRouter />)
    expect(await screen.findByTestId('board')).toBeInTheDocument()
    expect(screen.queryByText(/This view is open on the current Graph canvas/)).toBeNull()
  })

  it('offers a page reload for a chunk that could not be downloaded', async () => {
    const reload = vi.fn()
    const location = window.location
    Object.defineProperty(window, 'location', { configurable: true, value: { ...location, reload } })
    try {
      board.crash = new TypeError('Failed to fetch dynamically imported module: /assets/GraphExplorerCanvas-1a2b.js')
      render(<CanvasRouter />)
      await screen.findByTestId('board-error')
      expect(screen.getByRole('heading', { name: 'The new Graph canvas couldn’t be loaded' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Reload the canvas' })).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: 'Reload the page' }))
      expect(reload).toHaveBeenCalledTimes(1)
      // Still a way to the current canvas meanwhile.
      expect(screen.getByRole('button', { name: 'Open on the current Graph canvas' })).toBeInTheDocument()
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: location })
    }
  })

  it('copies the details', async () => {
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    board.crash = true
    render(<CanvasRouter />)
    await screen.findByTestId('board-error')
    fireEvent.click(screen.getByText('Details'))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Copy details' }))
    })
    expect(writeText).toHaveBeenCalledWith('TypeError: x is undefined at urn:col:orders.id')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument())
  })
})
