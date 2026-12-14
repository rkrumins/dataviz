/**
 * ImportForecast pins:
 *   - it says what the import does in one sentence, with a tile per count;
 *   - what it removes is listed by name, a relationship by its ends, with what goes with them,
 *     and how many more there are past the first;
 *   - IDs, with a copy button, only for a reader in the Technical view with Show entity IDs on;
 *   - rows that won't apply are listed with why;
 *   - updates that share no earlier version with the file are counted: their values are set;
 *   - too large to preview, an error with Try again, and loading each say so.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { usePersonaStore } from '@/store/persona'
import type { ImportForecast as Forecast } from '@/services/importExportApiService'
import { ImportForecast } from '../ImportForecast'

const ready = (result: Forecast) => ({ status: 'ready' as const, result })

const removing: Forecast = {
  summary: { new: 2, updated: 1, unchanged: 40, deleted: 12, invalid: 1 },
  removedWith: { nodes: 3, edges: 5 },
  removals: [
    { kind: 'node', entityId: 'urn:uuid:orders', urn: 'urn:li:dataset:orders', name: 'Orders', entityType: 'dataset' },
    { kind: 'edge', entityId: 'urn:uuid:feeds-1', edgeType: 'FEEDS', source: 'urn:uuid:orders', target: 'urn:uuid:revenue',
      sourceName: 'Orders', sourceType: 'dataset', targetName: 'Revenue', targetType: 'dashboard' },
  ],
  removalsTruncated: true,
  rows: [{ rowIndex: 6, kind: 'node', op: 'invalid', label: 'Customers', reasons: ['Its type, widget, is not in the data model.'] } as never],
}

beforeEach(() => usePersonaStore.setState({ mode: 'business' }))

describe('ImportForecast', () => {
  it('says what it does, lists what it removes by name, and the rows that won’t apply', () => {
    render(<ImportForecast state={ready(removing)} where="UAT · Sales" />)
    expect(screen.getByText('In UAT · Sales, this adds 2, updates 1 and removes 12. It leaves 40 as they are.'))
      .toBeInTheDocument()

    const removes = screen.getByText(/What it removes/).closest('div')!
    expect(within(removes).getByText(/with them go 5 relationships and 3 entities inside them/)).toBeInTheDocument()
    expect(within(removes).getAllByText('Orders').length).toBeGreaterThan(0)
    expect(within(removes).getByText('Revenue')).toBeInTheDocument()
    expect(within(removes).getByText('And 10 more: the draft’s review lists them all.')).toBeInTheDocument()
    expect(within(removes).queryByText('urn:uuid:orders')).not.toBeInTheDocument()

    expect(screen.getByText('Customers')).toBeInTheDocument()
    expect(screen.getByText('Its type, widget, is not in the data model.')).toBeInTheDocument()
  })

  it('shows each removal’s ID, with a copy button, in the Technical view', () => {
    usePersonaStore.setState({ mode: 'technical' })
    render(<ImportForecast state={ready(removing)} where="UAT · Sales" />)
    expect(screen.getAllByText('urn:uuid:orders').length).toBeGreaterThan(0)
    expect(screen.getAllByRole('button', { name: /Copy/ }).length).toBeGreaterThan(0)
  })

  it('says how many entities share no earlier version with the file, and only when some do', () => {
    const { rerender } = render(<ImportForecast state={ready({ ...removing, unshared: 3 })} where="dev" />)
    expect(screen.getByText('3 entities share no earlier version with this file')).toBeInTheDocument()
    expect(screen.getByText(/the file’s values replace what’s here for them/)).toBeInTheDocument()

    rerender(<ImportForecast state={ready({ ...removing, unshared: 1 })} where="dev" />)
    expect(screen.getByText('1 entity shares no earlier version with this file')).toBeInTheDocument()

    rerender(<ImportForecast state={ready({ ...removing, unshared: 0 })} where="dev" />)
    expect(screen.queryByText(/no earlier version with this file/)).not.toBeInTheDocument()
  })

  it('says when nothing changes', () => {
    render(<ImportForecast state={ready({ summary: { new: 0, updated: 0, unchanged: 9, deleted: 0, invalid: 0 } })} where="prod" />)
    expect(screen.getByText('Everything here already matches prod: nothing changes.')).toBeInTheDocument()
  })

  it('says a file too large to preview goes into a draft to review', () => {
    render(<ImportForecast state={ready({ summary: { new: 0, updated: 0, unchanged: 0, deleted: 0, invalid: 0 }, tooLarge: true })} where="prod" />)
    expect(screen.getByText(/Too large to preview here\./)).toBeInTheDocument()
    expect(screen.queryByText('New')).not.toBeInTheDocument()
  })

  it('says why it couldn’t tell, and tries again when asked', async () => {
    const onRetry = vi.fn()
    render(<ImportForecast state={{ status: 'error', message: 'The server is busy.' }} where="prod" onRetry={onRetry} />)
    expect(screen.getByRole('alert')).toHaveTextContent('Couldn’t work out what it will do')
    expect(screen.getByRole('alert')).toHaveTextContent('The server is busy.')
    await userEvent.click(screen.getByRole('button', { name: /Try again/ }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('reads as busy while it works it out', () => {
    render(<ImportForecast state={{ status: 'loading' }} where="prod" />)
    expect(screen.getByLabelText('Working out what the import will do')).toHaveAttribute('aria-busy', 'true')
  })
})
