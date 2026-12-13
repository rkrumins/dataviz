/**
 * A knowledge source that answers questions about data is sent search words from them,
 * which can carry names and text from the graph: the drawer says so when that is ticked.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { KnowledgeSourceDrawer } from '../knowledge/KnowledgeSourceDrawer'

vi.mock('@/services/aiAdminService', async (importOriginal) => {
    const actual = await importOriginal<typeof import('@/services/aiAdminService')>()
    return { ...actual, aiAdminService: { ...actual.aiAdminService, authTypes: vi.fn().mockResolvedValue([]) } }
})
vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify: vi.fn() }) }))

const WARNING = /can send names and text from your graph to this source/

describe('the knowledge source drawer', () => {
    it('warns only when the source answers questions about data', async () => {
        render(
            <MemoryRouter>
                <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
                    <KnowledgeSourceDrawer source={null} onClose={() => {}} />
                </QueryClientProvider>
            </MemoryRouter>,
        )
        expect(screen.queryByText(WARNING)).toBeNull()
        await userEvent.click(screen.getByRole('checkbox', { name: 'Ask about data' }))
        expect(screen.getByText(WARNING)).toBeTruthy()
        await userEvent.click(screen.getByRole('checkbox', { name: 'Ask about data' }))
        expect(screen.queryByText(WARNING)).toBeNull()
    })
})
