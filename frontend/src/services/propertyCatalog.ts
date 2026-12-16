/**
 * propertyCatalog — every property a view's entities carry, exactly — or,
 * for the subject ``relationships``, every property the relationships
 * between them carry.
 *
 * The server reads every entity in the view's scope (``POST
 * /search/catalog``), a slice of the scan per request. This follows it to
 * the end, reporting each answer as it lands, so the Properties tab shows
 * what has been read so far and how far through the view it is. Once
 * complete, the server keeps the catalog and answers at once — until the
 * data changes, and for a while after (marked ``stale``, with ``asOf``).
 */
import type { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import type { CatalogSubject, SearchCatalogRequest, SearchCatalogResult } from '@/types/search'

import { rideOut, waitsOut } from './rideOut'


/** How long each request lets the server read before answering. */
const WAIT_MS = 800

/** A backstop, not a budget: at about a second a request, a quarter hour. */
const MAX_REQUESTS = 900


/**
 * Follow the catalog of ``viewId`` to completion, calling ``onUpdate`` with
 * every answer. ``subject`` ``relationships`` lists the properties of the
 * relationships between the view's entities instead of theirs (the
 * server's default, entities, is left unsaid). ``refresh`` reads the view
 * again rather than taking the catalog the server has at hand.
 * ``valuesFor`` lists every value the catalog keeps for that one key (up
 * to 1,000), not only the 20 most held. A graph that can't answer just
 * yet — still loading, as while FalkorDB catches up on it, or busy — is
 * asked again for up to three minutes (``rideOut``), ``onWaiting`` told
 * each time. Rejects when aborted, when a request fails otherwise, or when
 * that wait runs out.
 */
export async function followCatalog(
    provider: RemoteGraphProvider,
    viewId: string,
    opts: {
        signal?: AbortSignal
        subject?: CatalogSubject
        refresh?: boolean
        valuesFor?: string
        onUpdate?: (catalog: SearchCatalogResult) => void
        onWaiting?: () => void
    } = {},
): Promise<SearchCatalogResult> {
    let sessionId: string | undefined
    for (let request = 0; request < MAX_REQUESTS; request++) {
        const body: SearchCatalogRequest = {
            scope: { viewId, scopeMode: 'view' },
            ...(opts.subject === 'relationships' ? { subject: opts.subject } : {}),
            waitMs: WAIT_MS,
            ...(sessionId ? { sessionId } : {}),
            ...(opts.refresh && request === 0 ? { refresh: true } : {}),
            ...(opts.valuesFor ? { valuesFor: opts.valuesFor } : {}),
        }
        const answer = await rideOut(async () => {
            try {
                return await provider.searchCatalog(body, { signal: opts.signal })
            } catch (err) {
                if (waitsOut(err) && !opts.signal?.aborted) opts.onWaiting?.()
                throw err
            }
        }, opts.signal)
        opts.onUpdate?.(answer)
        if (answer.status === 'complete') return answer
        sessionId = answer.sessionId
    }
    throw new Error(`still reading the view after ${MAX_REQUESTS} requests`)
}
