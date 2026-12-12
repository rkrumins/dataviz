/**
 * A layout gesture is offered only when it will be saved — by the server's own rule: whoever may edit
 * the view (PUT /views/{id}/layout checks can_edit_view), in a draft they can write.
 *
 * The canvas used to save the layout only for holders of workspace:datasource:manage. A view editor
 * without it could rename or reorder columns in a draft, see the change, and lose it on reload.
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
import { useNotificationStore } from '@/components/ui/notifications'

/** Longer than the canvas's 1500ms autosave debounce. */
const PAST_THE_DEBOUNCE = 1800
const pastTheDebounce = async () => {
  await act(async () => { await new Promise(r => setTimeout(r, PAST_THE_DEBOUNCE)) })
}

async function openDraftAs(wsPermissions: string[], viewEditor = true) {
  useAuthStore.setState({ permissions: { global: [], ws: { 'harness-ws': wsPermissions } } } as never)
  useNotificationStore.setState({ notifications: [], history: [] } as never)
  const estate = cfoEstate()
  getViewMock.mockImplementation(async () => ({
    id: 'harness-view',
    config: { layout: { type: 'reference', referenceLayout: { layers: estate.layers, assignments: estate.assignments } }, content: { entityScope: 'curated' } },
  }))
  return renderCanvasWithTrace(estate, { focus: 'cfo', draft: true, viewEditor })
}

const columnActions = () => screen.getAllByRole('group', { name: /: actions$/ })[0]

describe('who may change a view\'s columns', () => {
  beforeEach(() => {
    updateViewLayoutMock.mockReset().mockResolvedValue({})
    getViewMock.mockReset()
  })

  it('saves a view editor\'s change, without the data-source manage permission', async () => {
    await openDraftAs(['workspace:view:read', 'workspace:view:edit'])
    act(() => { fireEvent.click(within(columnActions()).getByRole('button', { name: /^Rename / })) })
    const input = document.activeElement as HTMLInputElement
    act(() => {
      fireEvent.change(input, { target: { value: 'Renamed' } })
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    await pastTheDebounce()
    expect(updateViewLayoutMock).toHaveBeenCalledTimes(1)
    const [, body] = updateViewLayoutMock.mock.calls[0]!
    expect((body as { referenceLayout: { layers: { name: string }[] } }).referenceLayout.layers.map((l) => l.name)).toContain('Renamed')
  }, 30000)

  it('offers no column change to someone who can only read the view, and says why', async () => {
    await openDraftAs(['workspace:view:read'], false)
    expect(within(columnActions()).queryByRole('button', { name: /^Rename / })).toBeNull()
    expect(screen.queryAllByTitle(/Drag to resize this layer/).length).toBeGreaterThan(0)   // a width of their own, still
    // The column menu says why, instead of offering edits.
    act(() => { fireEvent.contextMenu(columnActions()) })   // bubbles to the column header
    expect(await screen.findByText('Only editors of this view can change its columns.')).toBeInTheDocument()
    await pastTheDebounce()
    expect(updateViewLayoutMock).not.toHaveBeenCalled()
  }, 30000)
})
