/**
 * The change-list reads a person waits on — the Changes tab's tree, a review's summary, its
 * decisions and their list — keep asking while the server says it is still preparing the list
 * (503), within the three-minute budget each fetch has from its first try; and show at once a list
 * the server couldn't prepare (`change_list_failed`), which asked again would fail the same way.
 */
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getBranchDiffSummary: vi.fn(), getMergeRequestDiffSummary: vi.fn(),
  getReviewDecisionSummary: vi.fn(), listReviewChanges: vi.fn(),
}))
vi.mock('@/services/versioningApiService', async (orig) => ({
  ...(await orig<typeof import('@/services/versioningApiService')>()),
  ...api,
}))

import { useBranchDiffSummary, usePrDiffSummary } from '../useVersioning'
import { useReviewChanges, useReviewDecisionSummary } from '@/features/reviews/decisions/useReviewDecisions'

const refused = (type: string) => Object.assign(new Error(type), { status: 503, type })

function wrapper({ children }: { children: ReactNode }) {
  // Queries retry nothing by default here: what retries is what the hook itself asks for.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

type Read = () => { failureReason: unknown; isError: boolean }
const HOOKS: [string, (typeof api)[keyof typeof api], Read][] = [
  ['the Changes tab tree', api.getBranchDiffSummary, () => useBranchDiffSummary('ws1', 'g1', 'br_1', 1000)],
  ['a review summary', api.getMergeRequestDiffSummary, () => usePrDiffSummary('ws1', 'pr_1')],
  ['a review’s decisions', api.getReviewDecisionSummary, () => useReviewDecisionSummary('ws1', 'pr_1')],
  ['its decided changes', api.listReviewChanges, () => useReviewChanges('ws1', 'pr_1', {}, true)],
]

beforeEach(() => { for (const f of Object.values(api)) f.mockReset() })

describe('change-list reads a person waits on', () => {
  it.each(HOOKS)('%s asks again while the list is prepared, within the fetch’s budget', async (_n, call, hook) => {
    call.mockRejectedValue(refused('change_list_busy'))
    const { result } = renderHook(hook, { wrapper })
    await waitFor(() => expect(call).toHaveBeenCalledTimes(2), { timeout: 3000 })
    // The try said when the fetch began: the budget is kept however long each try took.
    expect(typeof (result.current.failureReason as { fetchBegan?: number } | null)?.fetchBegan).toBe('number')
  })

  it.each(HOOKS)('%s shows a list that couldn’t be prepared at once', async (_n, call, hook) => {
    call.mockRejectedValue(refused('change_list_failed'))
    const { result } = renderHook(hook, { wrapper })
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(call).toHaveBeenCalledTimes(1)
  })
})
