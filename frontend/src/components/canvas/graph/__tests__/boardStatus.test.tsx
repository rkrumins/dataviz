/**
 * The board's status chrome, R4.3 — the Context View's one status stack at the top of the board,
 * and its bottom-right dock. The data banners show from their sources (a roll-up that came back
 * short, an edge read that failed, a capped read, a subset view that can't list its matches), with
 * their Retry and their admin link; the provider pill CanvasRouter hands over sits in the stack's
 * notices; the connect pill and the selection trail share its activity lane, the pill first, and
 * the trail still takes its clicks; the dock holds the memory gauge and what this view has loaded.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { invalidateAggregatedEdges } from '@/hooks/useAggregatedLineage'
import { useAuthStore } from '@/store/auth'
import { useCanvasStore } from '@/store/canvas'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { usePreferencesStore } from '@/store/preferences'
import { useSchemaStore } from '@/store/schema'
import { useNotificationStore } from '@/components/ui/notifications'
import { calls, mount, openDomain, press, resetBoard, settled, type Answers } from './boardEditKit'

const stack = () => document.querySelector<HTMLElement>('[data-canvas-status-stack]')!
const notices = () => document.querySelector<HTMLElement>('[data-canvas-status-notices]')!
const activity = () => document.querySelector<HTMLElement>('[data-canvas-status-activity]')!
const dock = () => document.querySelector<HTMLElement>('[data-board-dock]')!
const connectPill = () => document.querySelector<HTMLElement>('[data-connect-ui]')
const trail = () => screen.queryByRole('navigation', { name: 'Where the selection is' })

/** The roll-ups come back cut short under the graph store's per-query memory limit. */
const underPressure: Answers = (estate) => {
  const asked = estate.getAggregatedEdges.bind(estate)
  return {
    getAggregatedEdges: async (q: Parameters<typeof asked>[0]) => ({
      ...(await asked(q)),
      staleReason: 'query_memory',
      degradedDetail: { kind: 'query_memory', endpoint: 'falkordb-0:6379' },
    }),
  }
}

const MB = 1024 ** 2
const admin = (yes: boolean) => useAuthStore.setState({
  permissions: { sid: 't', global: yes ? ['system:admin'] : [], ws: {} }, permissionsStatus: 'ready',
} as never)

/** Relationships the ontology declares between systems, so a connection can be armed. */
function declare(...ids: string[]) {
  const schema = useSchemaStore.getState().schema!
  useSchemaStore.setState({
    schema: {
      ...schema,
      relationshipTypes: [
        ...schema.relationshipTypes,
        ...ids.map((id) => ({
          id, name: id.charAt(0) + id.slice(1).toLowerCase(), sourceTypes: ['system'], targetTypes: ['system'],
          visual: { strokeColor: '#64748b', strokeWidth: 1, strokeStyle: 'solid', animated: false, curveType: 'bezier' },
        })),
      ],
    } as never,
  })
}

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  invalidateAggregatedEdges()
  admin(false)
  useNotificationStore.setState({ notifications: [], history: [] } as never)
  usePreferencesStore.setState({ showMemoryUsage: false })
})
afterEach(() => {
  delete (performance as unknown as { memory?: unknown }).memory
  resetBoard()
})

describe('the top of the board is the Context View’s status stack', () => {
  it('sits above the board, and shows the pill CanvasRouter hands it among its notices', async () => {
    await mount({ draft: false, pill: <span data-testid="provider-pill">Showing what loaded</span> })
    const board = document.querySelector('[data-testid="graph-board"]')!
    expect(stack().compareDocumentPosition(board) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(notices()).getByTestId('provider-pill')).toBeInTheDocument()
  })

  it('says when the roll-ups came back short under the store’s memory limit — with the limits link for admins only', async () => {
    await mount({ draft: false, answer: underPressure })
    const banner = await screen.findByTestId('canvas-read-pressure-banner', {}, { timeout: 8000 })
    expect(stack().contains(banner)).toBe(true)
    expect(banner.textContent).toContain('per-query memory limit')
    expect(screen.queryByTestId('canvas-read-pressure-link')).toBeNull()
    act(() => admin(true))
    expect(await screen.findByTestId('canvas-read-pressure-link')).toHaveAttribute('href', expect.stringContaining('falkordb-0'))
    // An answer short for that reason is not one narrowing helps: no "largest relationships" advice.
    expect(screen.queryByText(/Showing the largest relationships/)).toBeNull()
  }, 30000)

  it('says when relationships could not be loaded, and its Retry asks for the edges again', async () => {
    await mount({ draft: false })
    await settled()
    expect(screen.queryByText(/Some relationships could not be loaded/)).toBeNull()
    act(() => useCanvasStore.getState().noteEdgeFetchFailure('boom'))
    const banner = screen.getByText(/Some relationships could not be loaded/).parentElement!
    expect(stack().contains(banner)).toBe(true)
    const before = calls.filter((c) => c.method === 'getEdgesBetween').length
    await act(async () => { fireEvent.click(within(banner).getByRole('button', { name: 'Retry' })) })
    expect(calls.filter((c) => c.method === 'getEdgesBetween').length).toBe(before + 1)
    await waitFor(() => expect(screen.queryByText(/Some relationships could not be loaded/)).toBeNull())
  }, 30000)

  it('says when a read came back at its cap', async () => {
    await mount({ draft: false })
    act(() => useCanvasStore.getState().setEdgesTruncated(true))
    expect(within(stack()).getByText(/Showing the largest relationships — narrow the selection to see more/)).toBeInTheDocument()
  }, 30000)

  it('a subset view says why its matches can’t be listed', async () => {
    await mount({ draft: false })
    expect(screen.queryByText('Subset views are turned off')).toBeNull()
    act(() => {
      const schema = useSchemaStore.getState().schema!
      useSchemaStore.setState({ schema: { ...schema, views: schema.views.map((v) => ({ ...v, search: { layout: 'own' } })) } as never })
    })
    expect(within(stack()).getByText('Subset views are turned off')).toBeInTheDocument()
    act(() => {
      useFeaturesStore.setState({ values: { ...useFeaturesStore.getState().values, searchViewsEnabled: true } } as never)
      useCanvasStore.setState({ subsetIssue: 'unsupported' })
    })
    expect(within(stack()).getByText('This data source can’t list a subset view’s matches')).toBeInTheDocument()
    useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, graphExplorerEnabled: true, editModeEnabled: true } } as never)
    useCanvasStore.setState({ subsetIssue: null })
  }, 30000)

  it('the connect pill and the selection trail share the activity lane — the pill first, the trail still clickable', async () => {
    await mount({ draft: true })
    declare('FEEDS')
    await openDomain('d:0')
    await act(async () => { useCanvasStore.getState().setSelection(['d:0/s:1']) })
    await waitFor(() => expect(trail()).not.toBeNull())
    expect(activity().contains(trail())).toBe(true)

    await press('c')
    await act(async () => { await new Promise((done) => setTimeout(done, 0)) })
    const pill = connectPill()!
    expect(pill).not.toBeNull()
    expect(activity().contains(pill)).toBe(true)
    expect(pill.compareDocumentPosition(trail()!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()

    // The lane takes no pointer events; the trail takes its own, and a step goes there.
    expect(trail()!.className).toContain('pointer-events-auto')
    await press('Escape')
    await act(async () => { fireEvent.click(within(trail()!).getByTitle(/^Go to /)) })
    expect(useCanvasStore.getState().selectedNodeIds).toEqual(['d:0'])
  }, 30000)
})

describe('the board’s bottom-right dock', () => {
  it('shows the tab’s memory when the reader pins it, above the map', async () => {
    Object.defineProperty(performance, 'memory', {
      configurable: true,
      value: { usedJSHeapSize: 300 * MB, totalJSHeapSize: 300 * MB, jsHeapSizeLimit: 4096 * MB },
    })
    await mount({ draft: false })
    expect(within(dock()).queryByText('Memory')).toBeNull()
    act(() => usePreferencesStore.setState({ showMemoryUsage: true }))
    const gauge = within(dock()).getByText('Memory')
    const map = within(dock()).getByRole('region', { name: 'Map of the board' })
    expect(gauge.compareDocumentPosition(map) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  }, 30000)

  it('lists what this view has loaded — a saved draft’s notice among it', async () => {
    await mount({ draft: true })
    expect(within(dock()).queryByText('Data loads')).toBeNull()
    act(() => { useNotificationStore.getState().add({ type: 'success', message: 'Saved to draft.' }) })
    fireEvent.click(within(dock()).getByRole('button', { name: /Data loads/ }))
    expect(within(dock()).getByText('Saved to draft.')).toBeInTheDocument()
  }, 30000)
})
