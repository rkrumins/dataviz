/**
 * What an `@` in the question can name: entities of the data source the question is about (inside
 * its view, for someone who may only read the view) and views, by name. Asked a pause after each
 * keystroke; what was found for the last query stays up while the next is on its way.
 */
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { getOrCreateProvider } from '@/providers/providerPool'
import { listViews } from '@/services/viewApiService'
import type { Mention } from '../api/types'

const ENTITIES = 6
const VIEWS = 4

export interface MentionScope {
    workspaceId?: string
    dataSourceId?: string | null
    viewId?: string
}

export interface MentionSuggestion extends Mention {
    /** The entity's type, or "View". */
    hint: string
}

export function useMentionSuggestions(query: string | null, scope: MentionScope) {
    const settled = useDebouncedValue(query, 150)
    const q = (query === null ? '' : settled ?? '').trim()
    const on = query !== null && q.length > 0

    const entities = useQuery({
        queryKey: ['ai-assistant', 'mention-entities', scope.workspaceId, scope.dataSourceId ?? null, scope.viewId ?? null, q],
        queryFn: async (): Promise<MentionSuggestion[]> => {
            const provider = getOrCreateProvider(scope.workspaceId!, scope.dataSourceId ?? null, null, scope.viewId ?? null)
            const nodes = await provider.searchNodes(q, ENTITIES)
            return nodes.map((n) => ({ kind: 'entity', id: n.urn, name: n.displayName || n.urn, hint: n.entityType }))
        },
        enabled: on && !!scope.workspaceId,
        staleTime: 30_000,
        retry: false,
        placeholderData: keepPreviousData,
    })
    const views = useQuery({
        queryKey: ['ai-assistant', 'mention-views', q],
        queryFn: async ({ signal }): Promise<MentionSuggestion[]> => {
            const page = await listViews({ search: q, limit: VIEWS }, signal)
            return page.items.map((v) => ({ kind: 'view', id: v.id, name: v.name, hint: 'View' }))
        },
        enabled: on,
        staleTime: 30_000,
        retry: false,
        placeholderData: keepPreviousData,
    })

    return {
        items: on ? [...(entities.data ?? []), ...(views.data ?? [])] : [],
        loading: on && (entities.isFetching || views.isFetching),
    }
}
