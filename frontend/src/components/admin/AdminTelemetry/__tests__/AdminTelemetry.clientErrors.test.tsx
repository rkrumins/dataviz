/**
 * Admin → Telemetry lists the errors parts of the app reported (R8.3): the total, where they
 * broke, and each kind with how often — and still renders for a server that predates them.
 */
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { TelemetrySummary } from '@/services/telemetryAdminService'

const { summary } = vi.hoisted(() => ({ summary: { current: null as TelemetrySummary | null } }))
vi.mock('@/hooks/useAdminTelemetry', () => ({
  useAdminTelemetry: () => ({ data: summary.current, isLoading: false, isFetching: false, error: null }),
}))

import { AdminTelemetry } from '../index'

const base: TelemetrySummary = {
  helpful: { yes: 0, no: 0, total: 0, score: 0, byPage: [] },
  contentGaps: [],
  tours: { completed: 0, skipped: 0, funnel: [] },
  totalEvents: 0,
  windowDays: 30,
}

function show() {
  render(<MemoryRouter><AdminTelemetry /></MemoryRouter>)
}

describe('Admin telemetry: errors', () => {
  beforeEach(() => { summary.current = null })

  it('lists each kind of error with where it broke and how often', () => {
    summary.current = {
      ...base,
      clientErrors: {
        total: 5,
        bySurface: [{ surface: 'graph-board', count: 4 }, { surface: 'elsewhere', count: 1 }],
        top: [
          { surface: 'graph-board', name: 'TypeError', message: 'x is undefined', count: 3 },
          { surface: 'elsewhere', name: 'Error', message: 'boom', count: 1 },
        ],
      },
    }
    show()
    const section = screen.getByRole('region', { name: 'Errors — what broke, and how often' })
    expect(within(section).getByText('5 reported · New Graph canvas 4 · elsewhere 1')).toBeInTheDocument()
    const rows = within(section).getAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('New Graph canvas')
    expect(rows[0]).toHaveTextContent('TypeError: x is undefined')
    expect(rows[0]).toHaveTextContent('3times')
    expect(rows[1]).toHaveTextContent('Error: boom')
  })

  it('says when none were reported', () => {
    summary.current = { ...base, clientErrors: { total: 0, bySurface: [], top: [] } }
    show()
    expect(screen.getByText('No errors reported in this window.')).toBeInTheDocument()
  })

  it('renders without them for a server that predates them', () => {
    summary.current = { ...base }
    show()
    expect(screen.queryByRole('region', { name: 'Errors — what broke, and how often' })).toBeNull()
    expect(screen.getByRole('heading', { name: 'Content gaps — searches that found nothing' })).toBeInTheDocument()
  })
})
