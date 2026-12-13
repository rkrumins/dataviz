/**
 * The view's default sort rides every layout save. The canvas writes the layout wholesale, so a
 * gesture that rebuilt the layout without the side field wiped it: resetting a column's width
 * (a double-click on its edge) saved the view with no default sort at all.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'

const updateViewLayoutMock = vi.fn()
const getViewMock = vi.fn()
vi.mock('@/services/viewApiService', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/services/viewApiService')>()),
  updateViewLayout: (...args: unknown[]) => updateViewLayoutMock(...args),
  getView: (...args: unknown[]) => getViewMock(...args),
}))

import { act, fireEvent, screen, within } from '@testing-library/react'
import { renderCanvasWithTrace } from '@/test/canvasHarness'
import { cfoEstate } from '@/test/fixtures/traceEstates'
import { useAuthStore } from '@/store/auth'
import { useSchemaStore } from '@/store/schema'
import { useNotificationStore } from '@/components/ui/notifications'

/** Longer than the canvas's 1500ms autosave debounce. */
const PAST_THE_DEBOUNCE = 1800
const pastTheDebounce = async () => {
  await act(async () => { await new Promise(r => setTimeout(r, PAST_THE_DEBOUNCE)) })
}

async function openCanvas() {
  useAuthStore.setState({ permissions: { global: ['system:admin'], ws: {} } } as never)
  useNotificationStore.setState({ notifications: [], history: [] } as never)
  const estate = cfoEstate()
  const referenceLayout = { layers: estate.layers, assignments: estate.assignments, defaultNodeSortMode: 'count-desc' }
  getViewMock.mockImplementation(async () => ({
    id: 'harness-view',
    config: { layout: { type: 'reference', referenceLayout }, content: { entityScope: 'curated' } },
  }))
  const h = await renderCanvasWithTrace(estate, { focus: 'cfo', draft: true })
  // The view as the canvas holds it carries the default, as one read from the server does.
  const view = useSchemaStore.getState().getActiveView()!
  act(() => {
    useSchemaStore.getState().updateView(view.id, {
      layout: { ...(view.layout ?? {}), referenceLayout: { ...view.layout!.referenceLayout!, defaultNodeSortMode: 'count-desc' } },
    })
  })
  await h.settle()
  return h
}

const savedLayout = () => {
  const call = updateViewLayoutMock.mock.calls.at(-1)
  expect(call).toBeDefined()
  return (call![1] as { referenceLayout: Record<string, unknown> }).referenceLayout
}

describe('the view default sort survives a layout save', () => {
  beforeEach(() => {
    updateViewLayoutMock.mockReset().mockResolvedValue({})
    getViewMock.mockReset()
  })

  it('keeps it when a column width is reset', async () => {
    await openCanvas()
    act(() => { fireEvent.doubleClick(screen.getAllByTitle(/Drag to resize this layer/)[0]) })
    await pastTheDebounce()
    expect(savedLayout().defaultNodeSortMode).toBe('count-desc')
  }, 30000)

  it('keeps it when a column is renamed', async () => {
    await openCanvas()
    act(() => { fireEvent.click(within(screen.getAllByRole('group', { name: /: actions$/ })[0]).getByRole('button', { name: /^Rename / })) })
    const input = document.activeElement as HTMLInputElement
    act(() => {
      fireEvent.change(input, { target: { value: 'Renamed' } })
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    await pastTheDebounce()
    expect(savedLayout().defaultNodeSortMode).toBe('count-desc')
  }, 30000)
})
