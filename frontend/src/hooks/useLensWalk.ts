/**
 * useLensWalk — the accumulated walk-model per focal, completed HANDS-FREE.
 *
 * ONE fetch (`provider.traceClosure`) returns the focal's initial-depth
 * closure; from then on the hook grows the SAME model by fetching further
 * pages and merging them via the closure-adapter (`mergeClosures`) — the
 * client-side union that turns a sequence of server responses into the
 * whole picture the lens renders. The model itself is never refetched
 * wholesale: every focal visited this lens session is cached (keyed by
 * provider scope + focal), so stepping back to a focal already walked is
 * instant.
 *
 * THE DRIVER (2026-08-21). The server walk is degree-exact: every anchor a
 * page ships is complete, and everything it could not afford is OWED —
 * named by a `seedCursor` (the focus's or a card's remaining contents), a
 * CUT frontier entry (re-rooted via `seedUrns`, up to `WALK_BATCH_SIZE` per
 * request), or a paged hub's real `e:<n>` cursor. The driver drains what is
 * owed in BOTH modes, by itself, with no click and no budget:
 *
 *   one hop   — the focus's immediate lineage, complete: seed pages, cuts,
 *               hub pages. DEPTH entries (the next hop) stay ⊕ pills.
 *   full flow — the same, plus DEPTH entries drained in bulk, hop after
 *               hop, until nothing is owed and nothing is offered.
 *
 * No node budget, no "Keep walking". Two valves only: a one-time MEMORY
 * CHECKPOINT (`TRACE_CHECKPOINT_NODES`) that asks once and never again for
 * that focal, and a request failsafe that surfaces as an ERROR — a server
 * bug must not become a request loop, and must not become silence either.
 * A failed step is never auto-retried; `retryWalk` gives it one more go.
 * Closing the lens (or re-anchoring) aborts in-flight requests.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { GraphDataProvider, TraceClosureRequest } from '@/providers/GraphDataProvider'
import { RELEASE_MEMORY_EVENT } from '@/lib/memoryEvents'
import {
    toLensClosure,
    mergeClosures,
    emptyWalkModel,
    type LensWalkModel,
} from '@/components/canvas/context-view/lens/closure-adapter'

export type LensWalkStatus = 'loading' | 'done' | 'error' | 'unsupported'
export type LensWalkDir = 'up' | 'down'

/** Full-flow initial fetch depth — the closure contract's max, so the first
 *  response already carries as much of the flow as one call can. */
export const FULL_WALK_INITIAL_DEPTH = 25
/** Requests the driver holds in flight at once. */
export const FULL_WALK_CONCURRENCY = 4
/** Cursor-less frontier anchors re-seeded per request — the wire cap, so a
 *  big page (`WALK_PAGE_NODES`) has enough anchors to fill from. */
export const WALK_BATCH_SIZE = 500
/** The page every CONTINUATION asks for — the server's hard ceiling
 *  (`TRACE_MAX_NODES_HARD`). The first request keeps the default (2,000) so
 *  the focus paints fast; everything the driver fires to complete the
 *  picture takes the biggest page it can: measured on the wide table's one
 *  hop, 10 pages of 2k in 4.6 s against 2 pages of 10k in 2.5 s, and every
 *  page skipped is a merge, a layout and a render of the board skipped too. */
export const WALK_PAGE_NODES = 10_000
/** The page the FIRST request asks for. Small on purpose: the first paint
 *  is gated on the client laying out and rendering whatever page 1 holds —
 *  measured on the wide table, a 3,261-node default page took ~2 s to reach
 *  the board, a 600-node one lands in well under a second — and the
 *  hands-free continuations above take the big pages from there. */
export const WALK_FIRST_PAGE_NODES = 600
/** The one-time memory checkpoint: past this many nodes the walk parks ONCE
 *  and asks; `continuePastCheckpoint` lifts it for the focal for good.
 *
 *  20,000, not 50,000. On a dense graph a full-flow walk reaches the old
 *  ceiling in under a minute while the board still shows ~100 cards — every
 *  page past a few thousand nodes lands in bundles the reader cannot see,
 *  and each one re-derived the board over the whole model (measured
 *  2026-09-21: ~7 GB allocated per twenty seconds at 50k, a 3–5 GB tab). The
 *  reader who wants the rest still gets it, one click away. */
export const TRACE_CHECKPOINT_NODES = 20_000
/** Walked focals kept besides the ones being driven. A focal's model can
 *  hold the checkpoint's worth of nodes, and every focal the reader visited
 *  used to stay for the whole session; the least-recently visited beyond
 *  this many are released — stepping back to one walks it again, answered
 *  from the server's cache. */
export const KEEP_WALKED_FOCALS = 4
/** Failsafe against a frontier that never converges (every request either
 *  drains what it named or advances a cursor, so this should be
 *  unreachable). Reached, it is reported as an ERROR, never as silence. */
export const WALK_REQUEST_FAILSAFE = 2_000
/** Consecutive failed bulk re-seeds a direction tolerates while it isolates
 *  the anchor that fails them (halving the batch each time — two passes of a
 *  full bisection). Past it the direction stops as a failed step: an outage,
 *  where everything fails, must stop, not bisect forever. */
export const WALK_ISOLATION_ATTEMPTS = 2 * Math.ceil(Math.log2(WALK_BATCH_SIZE))
/** `truncationReason`s that mean the server could not read part of the page
 *  (as opposed to `max_nodes`, a budget cut that a continuation completes). */
const FAILED_PAGE_REASONS: ReadonlySet<string> = new Set(['timeout', 'seed_failed', 'nodes_failed', 'ancestors_failed'])
/** Known urns shipped as `excludeUrns` (wire cap). Budget steering, not
 *  correctness — an edge into an un-excluded known node simply re-arrives
 *  and `mergeClosures` dedupes it. */
const EXCLUDE_CAP = 2000

export type WalkPhase = 'loading' | 'seeding' | 'walking' | 'done' | 'checkpoint' | 'error'

/** Where the walk stands for one focal — what the strip and the capsule
 *  narrate. `pending` = frontier entries still to drain in THIS mode (cut
 *  entries and paged hubs always; depth entries in full flow). */
export interface WalkProgress {
    phase: WalkPhase
    nodes: number
    flows: number
    requests: number
    pending: number
    /** The reader lifted the memory checkpoint for this focal. */
    unbounded: boolean
    /** The failure reason the latest page reported, when the phase is error. */
    error: string | null
}

export interface WalkEntry {
    model: LensWalkModel
    status: LensWalkStatus
    error: string | null
    /** Key `${dir}:${urn}` (or `seed:<urn>` / `bulk:<dir>:<urn>`) — per-op
     *  spinners; absent = idle. */
    extendStatus: ReadonlyMap<string, 'loading' | 'error'>
    /** The upstream/downstream depth THIS entry's own model was fetched at
     *  (the hook's own `initialDepth` param, escalated to
     *  `FULL_WALK_INITIAL_DEPTH` when full flow is on). Stepping Back to an
     *  already-walked focal reads its OWN depth here. */
    depth: number
}

export interface LensWalkData {
    /** This session's entry for `urn`'s walk, or null if never touched. */
    walkFor: (urn: string) => WalkEntry | null
    /** Re-kick a failed (or unsupported, harmlessly) initial fetch. */
    retry: (focusUrn: string) => void
    /** Fetch one further hop from `cardUrn` (up or down), seeded from the
     *  lineage-participating leaves the view found under it. PRECONDITION:
     *  the focal's own entry must already be status 'done' — the pill this
     *  fires from only exists once the model has rendered. A call before
     *  that is a caller bug and is silently ignored, by design (see
     *  `runFrontierOp`). A response that still owes contents (a seed
     *  cursor) is followed by the hook until it drains. */
    extend: (cardUrn: string, dir: LensWalkDir, seedLeaves: string[]) => void
    /** Page a specific node's already-partial adjacency further, given its
     *  frontier entry's `nextCursor`. The hook never interprets cursors —
     *  it forwards them verbatim. Same 'done'-entry precondition as
     *  `extend`. */
    page: (cardUrn: string, dir: LensWalkDir, cursor: string) => void
    /** Re-kick a failed extend (same request shape and precondition as
     *  `extend`). */
    retryExtend: (cardUrn: string, dir: LensWalkDir, seedLeaves: string[]) => void
    /** Page the FOCUS's own contents further (the model's `seedCursor`).
     *  The driver does this by itself; exposed for callers that want to
     *  nudge it. */
    pageSeeds: (focusUrn: string) => void
    /** Where the walk stands for `urn`'s entry, or null when never touched. */
    walkProgressFor: (urn: string) => WalkProgress | null
    /** Lift the one-time memory checkpoint for `urn`'s walk. */
    continuePastCheckpoint: (urn: string) => void
    /** Give every failed step of `urn`'s walk one more attempt. */
    retryWalk: (urn: string) => void
}

const EMPTY_EXTEND_STATUS: ReadonlyMap<string, 'loading' | 'error'> = new Map()

interface WalkMeta {
    requests: number
    unbounded: boolean
}
const EMPTY_META: WalkMeta = { requests: 0, unbounded: false }

/** One direction's bulk re-seed size, and how many in a row have failed. */
interface BulkIsolation {
    cap: number
    failures: number
}
const FULL_BATCH: BulkIsolation = { cap: WALK_BATCH_SIZE, failures: 0 }

/** A page the server failed (`FAILED_PAGE_REASONS`) that brought nothing the
 *  model did not already hold: re-firing it as-is would get the same answer. */
function stalledPage(before: LensWalkModel, after: LensWalkModel, reason: string | null | undefined): boolean {
    return FAILED_PAGE_REASONS.has(reason ?? '')
        && after.nodes.length === before.nodes.length
        && after.lineageEdges.length === before.lineageEdges.length
}

/** Client-side caches keyed by urn must fold in provider identity, or the
 *  same urn across two graphs/data sources collides (GraphDataProvider's
 *  `scopeKey` contract). */
/** Shared empty focal list — a stable identity for the closed case. */
const EMPTY_FOCUS: readonly string[] = []

function cacheKeyFor(provider: GraphDataProvider | null, focusUrn: string): string {
    return `${provider?.scopeKey ?? ''} ${focusUrn}`
}

function setEntry(
    prev: Map<string, WalkEntry>,
    key: string,
    entry: WalkEntry,
): Map<string, WalkEntry> {
    const next = new Map(prev)
    next.set(key, entry)
    return next
}

function withExtendStatus(
    entry: WalkEntry,
    statusKey: string,
    value: 'loading' | 'error' | null,
): WalkEntry {
    const next = new Map(entry.extendStatus)
    if (value === null) next.delete(statusKey)
    else next.set(statusKey, value)
    return { ...entry, extendStatus: next }
}

/** The model's currently-known participant urns, for `excludeUrns`. */
function knownUrns(model: LensWalkModel): string[] {
    return model.nodes.map(n => n.urn).slice(0, EXCLUDE_CAP)
}

/** `extend`/`page` both walk ONE direction one hop; the other direction's
 *  depth is explicitly 0 (not omitted) per the closure request contract. */
function depthFields(dir: LensWalkDir, value: number): Pick<TraceClosureRequest, 'upstreamDepth' | 'downstreamDepth'> {
    return dir === 'up' ? { upstreamDepth: value, downstreamDepth: 0 } : { upstreamDepth: 0, downstreamDepth: value }
}

/** The frontier entries this mode still has to drain, per direction. */
function owedEntries(model: LensWalkModel, dir: LensWalkDir, fullWalk: boolean) {
    const list = dir === 'up' ? model.frontierUp : model.frontierDown
    return list.filter(f => f.kind === 'cut' || f.nextCursor !== null || fullWalk)
}

export function useLensWalk(
    /**
     * The focal(s) to drive, or null when the lens is closed (clears the
     * session). A single urn is the Lens's case. An ARRAY is the canvas's
     * bulk trace: every seed is walked and each keeps its own model, which
     * the caller unions — the walks stay independent so one seed's
     * checkpoint, failure or truncation is never attributed to another.
     */
    focus: string | readonly string[] | null,
    /** Null = no provider reachable; every focal degrades to 'unsupported'. */
    provider: GraphDataProvider | null,
    /** Persisted upstream/downstream depth for the initial fetch. */
    initialDepth = 1,
    /** Full flow: fetch the initial closure DEEP and drain every frontier
     *  entry, depth ones included, until the flow is complete. */
    fullWalk = false,
    /** Where the walk parks and asks (`continuePastCheckpoint`). The Lens
     *  keeps the memory checkpoint; a caller that only COUNTS — the entity
     *  drawer, opened on every selection — parks sooner, so selecting a
     *  giant container never starts a walk of it unasked. */
    checkpointNodes = TRACE_CHECKPOINT_NODES,
): LensWalkData {
    // One shape internally. `focusKey` keeps the memo (and every effect that
    // depends on the list) stable across the fresh array a caller re-creates
    // on each render.
    const focusKey = typeof focus === 'string' ? focus : (focus ?? []).join('\u0000')
    const focusUrns = useMemo<readonly string[]>(
        () => (focus === null ? EMPTY_FOCUS : typeof focus === 'string' ? [focus] : [...focus]),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [focusKey],
    )
    /** The focal the PUBLIC ops act on. With one focal — every existing
     *  caller — this is exactly the old `focusUrn`. */
    const primaryFocusUrn = focusUrns[0] ?? null

    const [state, setState] = useState<Map<string, WalkEntry>>(() => new Map())
    // Per-cacheKey walk bookkeeping: requests issued (for the failsafe and
    // the narration) and whether the checkpoint was lifted. Render state,
    // not a ref — the phase must be derivable at render time.
    const [walkMeta, setWalkMeta] = useState<Map<string, WalkMeta>>(() => new Map())
    // Permanent per-cacheKey guard: added before the fetch, removed only on
    // error (so an explicit retry can re-enter). A 'done' or 'unsupported'
    // entry stays marked forever — cache hit, never refetched.
    const startedRef = useRef<Set<string>>(new Set())
    // Transient per-(cacheKey, statusKey) guard: single-flight only, removed
    // once the request settles either way.
    const inFlightRef = useRef<Set<string>>(new Set())
    const sessionRef = useRef(0)
    // Every request of the session hangs off this controller: closing the
    // lens aborts them all (and the server stops working on them).
    const abortRef = useRef<AbortController>(new AbortController())
    // extend/page need the LATEST model synchronously (to compute
    // excludeUrns, and to merge into) without retriggering on every
    // keystroke-adjacent render; committed mirror, current by the time a
    // callback reads it.
    const stateRef = useRef(state)
    useEffect(() => { stateRef.current = state }, [state])
    // Requests issued per cacheKey, counted SYNCHRONOUSLY beside `walkMeta`:
    // a seed-cursor follow-up chain reads it to stop at the failsafe like the
    // driver does. Not the state's mirror — a chain whose pages resolve with
    // no render in between would never see that mirror move.
    const requestsRef = useRef<Map<string, number>>(new Map())
    // Bulk isolation, per `${cacheKey}|${dir}` (see `settleStatus`). A ref:
    // it only sizes the NEXT batch the driver slices, which runs off the
    // state change the settling response causes anyway.
    const isolationRef = useRef<Map<string, BulkIsolation>>(new Map())

    // Recency of walked focals (cache keys, oldest first), and the ones being
    // driven now — never evicted.
    const recentRef = useRef<string[]>([])
    const drivenKeysRef = useRef<ReadonlySet<string>>(new Set())
    /** Release the least-recently visited walked focals beyond `keep` (never
     *  one being driven): their models, their bookkeeping, and their
     *  started-mark — so a return walks afresh. */
    const releaseStaleFocals = useCallback((visited: string | null, keep: number = KEEP_WALKED_FOCALS) => {
        if (visited !== null) recentRef.current = [...recentRef.current.filter(k => k !== visited), visited]
        const driven = drivenKeysRef.current
        const idle = recentRef.current.filter(k => !driven.has(k) && k !== visited)
        if (idle.length <= keep) return
        const release = new Set(idle.slice(0, idle.length - keep))
        recentRef.current = recentRef.current.filter(k => !release.has(k))
        for (const k of release) {
            startedRef.current.delete(k)
            requestsRef.current.delete(k)
            isolationRef.current.delete(`${k}|up`)
            isolationRef.current.delete(`${k}|down`)
        }
        const without = <V,>(prev: Map<string, V>): Map<string, V> => {
            if (![...release].some(k => prev.has(k))) return prev
            const next = new Map(prev)
            for (const k of release) next.delete(k)
            return next
        }
        setState(without)
        setWalkMeta(without)
    }, [])

    const bumpRequests = useCallback((cacheKey: string, n: number) => {
        requestsRef.current.set(cacheKey, (requestsRef.current.get(cacheKey) ?? 0) + n)
        setWalkMeta(prev => {
            const meta = prev.get(cacheKey) ?? EMPTY_META
            const next = new Map(prev)
            next.set(cacheKey, { ...meta, requests: meta.requests + n })
            return next
        })
    }, [])

    const runFetch = useCallback(async (urn: string) => {
        // Full flow wants the whole flow, so the opening fetch goes out at
        // the contract's max depth no matter what the one-hop pref says.
        const effectiveDepth = fullWalk ? Math.max(initialDepth, FULL_WALK_INITIAL_DEPTH) : initialDepth
        const cacheKey = cacheKeyFor(provider, urn)
        if (startedRef.current.has(cacheKey)) return
        // A new focal is about to hold a model: release the stalest ones.
        releaseStaleFocals(cacheKey)

        if (typeof provider?.traceClosure !== 'function') {
            startedRef.current.add(cacheKey)
            setState(prev => setEntry(prev, cacheKey, {
                model: emptyWalkModel(urn), status: 'unsupported', error: null, extendStatus: EMPTY_EXTEND_STATUS,
                depth: effectiveDepth,
            }))
            return
        }

        startedRef.current.add(cacheKey)
        const session = sessionRef.current
        const signal = abortRef.current.signal
        // THE COARSE FIRST PAINT (Part G, 2026-08-21). Two legs leave at once:
        // the fine first page, and `grain: 'coarse'` — the rollup cells
        // incident to the focus, milliseconds on the server (partner
        // containers and how many flows). Whichever lands first draws; the
        // other merges into it; the picture is the same either way. The
        // FINE leg is the one that owes: it is registered in `extendStatus`
        // so the phase stays `seeding` until it lands, even while a coarse-
        // only model (no frontier, no cursor) is already on the board. The
        // coarse leg is an accelerator only: a failure is ignored, and a
        // server without a rollup lane answers with the fine page labelled
        // `grain: 'fine'` — the same page the fine leg brings — so it is
        // skipped rather than merged twice.
        const fineKey = `fine:${urn}`
        const fineLoading = new Map<string, 'loading' | 'error'>([[fineKey, 'loading']])
        setState(prev => setEntry(prev, cacheKey, {
            model: emptyWalkModel(urn), status: 'loading', error: null, extendStatus: fineLoading,
            depth: initialDepth,
        }))
        bumpRequests(cacheKey, 2)
        const coarseLeg = provider.traceClosure({
            urn, direction: 'both', upstreamDepth: 1, downstreamDepth: 1, grain: 'coarse',
        }, { signal }).then(res => {
            if (session !== sessionRef.current || res.grain !== 'coarse') return
            setState(prev => {
                const entry = prev.get(cacheKey)
                if (!entry || entry.status === 'error') return prev
                if (entry.status === 'loading') {
                    // First to land: the board draws from the cells; the fine
                    // leg is still owed, and says so.
                    return setEntry(prev, cacheKey, {
                        ...entry, model: toLensClosure(res, urn), status: 'done', extendStatus: fineLoading,
                    })
                }
                return setEntry(prev, cacheKey, {
                    ...entry,
                    model: mergeClosures(entry.model, res, { rootUrn: urn, direction: 'both', authoritative: false }),
                })
            })
        }, () => undefined)
        try {
            const res = await provider.traceClosure({
                urn, direction: 'both', upstreamDepth: effectiveDepth, downstreamDepth: effectiveDepth,
                maxNodes: WALK_FIRST_PAGE_NODES,
            }, { signal })
            if (session !== sessionRef.current) return   // lens closed mid-flight
            setState(prev => {
                const entry = prev.get(cacheKey)
                // The coarse leg may have drawn already: merge onto it,
                // authoritatively — this page's cursor and frontier are the
                // walk's own.
                const model = entry && entry.status === 'done'
                    ? mergeClosures(entry.model, res, { rootUrn: urn, direction: 'both' })
                    : toLensClosure(res, urn)
                return setEntry(prev, cacheKey, {
                    model, status: 'done', error: null, extendStatus: EMPTY_EXTEND_STATUS,
                    depth: effectiveDepth,
                })
            })
        } catch (e) {
            if (session !== sessionRef.current) return
            startedRef.current.delete(cacheKey)   // allow retry
            setState(prev => setEntry(prev, cacheKey, {
                model: emptyWalkModel(urn), status: 'error',
                error: e instanceof Error ? e.message : String(e), extendStatus: EMPTY_EXTEND_STATUS,
                depth: effectiveDepth,
            }))
        }
        await coarseLeg
    }, [provider, initialDepth, fullWalk, bumpRequests, releaseStaleFocals])

    /** How a settled op leaves its status key — and, for a BULK re-seed, the
     *  next batch's size. One anchor the server cannot answer used to fail
     *  the whole batch of up to `WALK_BATCH_SIZE`, and the batch's single
     *  status key then stopped every other cut/depth entry in that direction
     *  for good (a retry re-sent the same batch, and failed the same way). So
     *  a failed bulk is ISOLATED instead: it clears and the driver re-sends
     *  half of it, down to the one anchor that fails alone — which becomes
     *  its own failed step (`${dir}:${urn}`, which the driver already skips
     *  and `retryWalk` re-arms) while everything else drains. A clean bulk
     *  doubles the size back. Bounded by `WALK_ISOLATION_ATTEMPTS` failures in
     *  a row. A seed-cursor CONTINUATION is not isolated: its anchors already
     *  left the frontier with its first page, so re-sending them would not
     *  resume it — it fails as a step, as every other op does. Mutates the
     *  isolation ref HERE, once, and returns the pure update to apply. */
    const settleStatus = useCallback((
        cacheKey: string,
        dir: LensWalkDir | 'both',
        statusKey: string,
        request: TraceClosureRequest,
        failed: boolean,
    ): ((entry: WalkEntry) => WalkEntry) => {
        const plain = (entry: WalkEntry) => withExtendStatus(entry, statusKey, failed ? 'error' : null)
        if (!statusKey.startsWith('bulk:') || dir === 'both' || request.seedCursor) return plain
        const isoKey = `${cacheKey}|${dir}`
        const iso = isolationRef.current.get(isoKey) ?? FULL_BATCH
        if (!failed) {
            isolationRef.current.set(isoKey, { cap: Math.min(WALK_BATCH_SIZE, iso.cap * 2), failures: 0 })
            return plain
        }
        const failures = iso.failures + 1
        const sent = request.seedUrns ?? []
        if (failures > WALK_ISOLATION_ATTEMPTS || sent.length === 0) {
            isolationRef.current.set(isoKey, { ...iso, failures })
            return plain
        }
        if (sent.length === 1) {
            // Found it. The rest of the direction goes back to full batches.
            isolationRef.current.set(isoKey, { cap: WALK_BATCH_SIZE, failures })
            return entry => withExtendStatus(withExtendStatus(entry, statusKey, null), `${dir}:${sent[0]}`, 'error')
        }
        isolationRef.current.set(isoKey, { cap: Math.ceil(sent.length / 2), failures })
        return entry => withExtendStatus(entry, statusKey, null)
    }, [])

    /** Shared by every continuation op: fetch one further page and merge it
     *  into the CURRENT focal's model — `focusUrn` is captured here at call
     *  time, so a response landing after a re-center still lands on the
     *  focal it was actually requested for.
     *
     *  PRECONDITION, enforced below: the focal's entry must already be
     *  status 'done'. A call before that is a caller bug, not a state to
     *  recover from — silently ignored, by design (fabricating a base model
     *  from `emptyWalkModel` let a merge land while the initial fetch was
     *  still in flight, and that fetch's success handler REPLACES the whole
     *  entry wholesale).
     *
     *  A response that still OWES contents (a `seedCursor` on a request that
     *  named seeds) is followed: the same request goes out again with the
     *  cursor, until it drains. */
    const runFrontierOp = useCallback(async (
        /** WHICH focal's model this continuation merges into. Passed rather
         *  than captured: with several focals being driven at once, a
         *  continuation has to name its own. */
        focusUrn: string | null,
        cardUrn: string,
        dir: LensWalkDir | 'both',
        buildRequest: (baseModel: LensWalkModel) => TraceClosureRequest,
        statusKey: string,
        mergeCtx: { rootUrn: string; direction: 'up' | 'down' | 'both'; clearFrontierRoots?: string[] },
        /** A seed-cursor follow-up of this same op: the cursor, and the model
         *  (this page merged in) its excludes are built from. An argument, not
         *  a builder wrapping `buildRequest`: one wrapper per follow-up nested
         *  N deep and overflowed the stack on a long chain, leaving the op
         *  'loading' for good. */
        follow?: { cursor: string; base: LensWalkModel | null },
    ) => {
        if (!focusUrn) return
        if (typeof provider?.traceClosure !== 'function') return   // unsupported: nothing to extend/page
        const cacheKey = cacheKeyFor(provider, focusUrn)
        const startEntry = stateRef.current.get(cacheKey)
        if (startEntry?.status !== 'done') return
        const flightKey = `${cacheKey}|${statusKey}`
        if (inFlightRef.current.has(flightKey)) return
        inFlightRef.current.add(flightKey)
        const session = sessionRef.current
        const signal = abortRef.current.signal
        const baseModel = startEntry.model
        const request: TraceClosureRequest = follow
            ? { ...buildRequest(follow.base ?? baseModel), seedCursor: follow.cursor, maxNodes: WALK_PAGE_NODES }
            : buildRequest(baseModel)

        // Seeded from `prev`, NEVER from the entry read out of the ref
        // above: that mirror is a render behind, so a second op fired in
        // the same tick would write the pre-op entry back.
        setState(prev => setEntry(
            prev, cacheKey, withExtendStatus(prev.get(cacheKey) ?? startEntry, statusKey, 'loading'),
        ))
        bumpRequests(cacheKey, 1)

        let followUp: string | null = null
        // The model the follow-up builds its excludes from. React applies
        // the functional update below lazily, so the committed state is not
        // readable here yet; the merge is pure and idempotent, so merging
        // the response onto the latest mirror gives the same nodes (an
        // op that landed between is at worst missing from the EXCLUDES,
        // which only steers the budget — its re-arrival dedupes).
        let mergedModel: LensWalkModel | null = null
        try {
            const res = await provider.traceClosure(request, { signal })
            if (session !== sessionRef.current) return   // lens closed mid-flight
            const latest = stateRef.current.get(cacheKey)?.model ?? baseModel
            // A page the server failed (it hands the same anchors or cursor
            // back) that brought nothing would be re-fired by the driver
            // as-is, up to the failsafe. It is a failed step instead: the
            // walk stops honestly and `retryWalk` re-arms it. Decided here,
            // once, not inside the state updater (which may run twice).
            const stalled = FAILED_PAGE_REASONS.has(res.truncationReason ?? '')
                && stalledPage(latest, mergeClosures(latest, res, mergeCtx), res.truncationReason)
            // A seeded request that still owes contents is followed, with
            // the same shape plus the cursor — unless this page stalled (the
            // cursor would only loop on the same failure) or the focal is at
            // the request failsafe the driver stops at too, where what is
            // still owed is a FAILED step, never silence. The focus's own
            // cursor rides in the model instead (the driver pages it).
            const owesMore = !stalled && !!res.seedCursor && !!request.seedUrns && mergeCtx.rootUrn !== focusUrn
            const atFailsafe = (requestsRef.current.get(cacheKey) ?? 0) >= WALK_REQUEST_FAILSAFE
            if (owesMore && !atFailsafe) {
                followUp = res.seedCursor!
                mergedModel = mergeClosures(latest, res, mergeCtx)
            }
            const settle = owesMore && atFailsafe
                ? (entry: WalkEntry) => withExtendStatus(entry, statusKey, 'error')
                : settleStatus(cacheKey, dir, statusKey, request, stalled)
            setState(prev => {
                const entry = prev.get(cacheKey)
                if (!entry) return prev   // session cleared/re-created before this landed
                return setEntry(prev, cacheKey, settle({ ...entry, model: mergeClosures(entry.model, res, mergeCtx) }))
            })
        } catch {
            if (session !== sessionRef.current) return
            const settle = settleStatus(cacheKey, dir, statusKey, request, true)
            setState(prev => {
                const entry = prev.get(cacheKey)
                if (!entry) return prev
                return setEntry(prev, cacheKey, settle(entry))
            })
        } finally {
            inFlightRef.current.delete(flightKey)
        }
        if (followUp !== null) {
            void runFrontierOp(focusUrn, cardUrn, dir, buildRequest, statusKey, mergeCtx, { cursor: followUp, base: mergedModel })
        }
    }, [provider, bumpRequests, settleStatus])

    const extend = useCallback((cardUrn: string, dir: LensWalkDir, seedLeaves: string[]) => {
        void runFrontierOp(primaryFocusUrn, cardUrn, dir, (baseModel) => ({
            urn: cardUrn,
            direction: dir === 'up' ? 'upstream' : 'downstream',
            ...depthFields(dir, 1),
            seedUrns: seedLeaves,
            excludeUrns: knownUrns(baseModel),
        }), `${dir}:${cardUrn}`, { rootUrn: cardUrn, direction: dir })
    }, [runFrontierOp, primaryFocusUrn])

    const pageFor = useCallback((focusUrn: string | null, cardUrn: string, dir: LensWalkDir, cursor: string) => {
        void runFrontierOp(focusUrn, cardUrn, dir, () => ({
            urn: cardUrn,
            direction: dir === 'up' ? 'upstream' : 'downstream',
            ...depthFields(dir, 1),
            afterCursor: cursor,
            maxNodes: WALK_PAGE_NODES,
        }), `${dir}:${cardUrn}`, { rootUrn: cardUrn, direction: dir })
    }, [runFrontierOp])

    const page = useCallback(
        (cardUrn: string, dir: LensWalkDir, cursor: string) => pageFor(primaryFocusUrn, cardUrn, dir, cursor),
        [pageFor, primaryFocusUrn],
    )

    // The focus's own contents page: focus-anchored, both directions at the
    // entry's fetched depth, resuming the model's seedCursor. Own status key
    // ('seed:<focus>') so it never collides with a real `up:` op on the
    // focus (either would block the other).
    const pageSeeds = useCallback((walkFocusUrn: string) => {
        const cacheKey = cacheKeyFor(provider, walkFocusUrn)
        const entry = stateRef.current.get(cacheKey)
        const cursor = entry?.model.seedCursor
        if (!cursor || !entry) return
        void runFrontierOp(walkFocusUrn, walkFocusUrn, 'both', (baseModel) => ({
            urn: walkFocusUrn,
            direction: 'both',
            upstreamDepth: entry.depth,
            downstreamDepth: entry.depth,
            seedCursor: cursor,
            excludeUrns: knownUrns(baseModel),
            maxNodes: WALK_PAGE_NODES,
        }), `seed:${walkFocusUrn}`, { rootUrn: walkFocusUrn, direction: 'both' })
    }, [provider, runFrontierOp])

    // A bulk re-seed: one request for up to WALK_BATCH_SIZE cursor-less
    // anchors in one direction. The response is authoritative for every
    // anchor it named (clearFrontierRoots), and rootUrn is the first anchor
    // — NOT the focus — so the focus's seed cursor is never touched.
    const bulk = useCallback((anchors: string[], dir: LensWalkDir, walkFocusUrn: string) => {
        void runFrontierOp(walkFocusUrn, anchors[0]!, dir, (baseModel) => ({
            urn: anchors[0]!,
            direction: dir === 'up' ? 'upstream' : 'downstream',
            ...depthFields(dir, 1),
            seedUrns: anchors,
            excludeUrns: knownUrns(baseModel),
            maxNodes: WALK_PAGE_NODES,
        }), `bulk:${dir}:${walkFocusUrn}`, { rootUrn: anchors[0]!, direction: dir, clearFrontierRoots: anchors })
    }, [runFrontierOp])

    // ── The driver ───────────────────────────────────────────────────────
    // Reactive loop: each merged response updates `state`, which re-runs
    // this effect, which fires the next wave. Terminates because every
    // request either drains what it named or advances a cursor; the
    // checkpoint and the failsafe bound it besides. A step that FAILED keeps
    // its 'error' marker and is never auto-retried — the walk stops
    // honestly instead of looping on a broken hop.
    useEffect(() => {
        if (focusUrns.length === 0) return

        // The concurrency budget is SHARED across focals, not per focal:
        // it bounds requests in flight, and driving five seeds must not put
        // five times the load on the server. Spent in focal order, so the
        // first seed completes first rather than all of them creeping.
        let slots = FULL_WALK_CONCURRENCY
        for (const focal of focusUrns) {
            const key = cacheKeyFor(provider, focal)
            const e = state.get(key)
            if (!e) continue
            for (const v of e.extendStatus.values()) if (v === 'loading') slots--
        }
        if (slots <= 0) return

        for (const focusUrn of focusUrns) {
            if (slots <= 0) return
            const cacheKey = cacheKeyFor(provider, focusUrn)
            const entry = state.get(cacheKey)
            if (entry?.status !== 'done') continue
            const meta = walkMeta.get(cacheKey) ?? EMPTY_META
            // The failsafe and the checkpoint are PER FOCAL: one seed hitting
            // its ceiling must not stop the others being walked.
            if (meta.requests >= WALK_REQUEST_FAILSAFE) continue
            if (!meta.unbounded && entry.model.nodes.length >= checkpointNodes) continue

            // 1. The focus's own owed contents FIRST — nothing else can
            //    complete the picture of the thing the user asked about.
            if (entry.model.seedCursor && !entry.extendStatus.has(`seed:${focusUrn}`)) {
                pageSeeds(focusUrn)
                slots--
                continue
            }
            // 2. Paged hubs, per anchor (a cursor is per adjacency by contract).
            for (const dir of ['up', 'down'] as const) {
                for (const fr of owedEntries(entry.model, dir, fullWalk)) {
                    if (slots <= 0) return
                    if (fr.nextCursor === null || entry.extendStatus.has(`${dir}:${fr.urn}`)) continue
                    pageFor(focusUrn, fr.urn, dir, fr.nextCursor)
                    slots--
                }
            }
            // 3. Cursor-less entries, in BULK per direction: cut entries in
            //    every mode, depth entries only in full flow.
            for (const dir of ['up', 'down'] as const) {
                if (slots <= 0) return
                if (entry.extendStatus.has(`bulk:${dir}:${focusUrn}`)) continue
                const anchors = owedEntries(entry.model, dir, fullWalk)
                    .filter(fr => fr.nextCursor === null && !entry.extendStatus.has(`${dir}:${fr.urn}`))
                    .map(fr => fr.urn)
                    .slice(0, (isolationRef.current.get(`${cacheKey}|${dir}`) ?? FULL_BATCH).cap)
                if (anchors.length === 0) continue
                bulk(anchors, dir, focusUrn)
                slots--
            }
        }
    }, [fullWalk, checkpointNodes, focusUrns, provider, state, walkMeta, pageFor, pageSeeds, bulk])

    const computeWalkProgress = useCallback((urn: string): WalkProgress | null => {
        const cacheKey = cacheKeyFor(provider, urn)
        const entry = state.get(cacheKey)
        if (!entry) return null
        const meta = walkMeta.get(cacheKey) ?? EMPTY_META
        const base = {
            nodes: entry.model.nodes.length,
            flows: entry.model.lineageEdges.length,
            requests: meta.requests,
            unbounded: meta.unbounded,
            error: null as string | null,
        }
        if (entry.status === 'loading') return { ...base, phase: 'loading', pending: 0 }
        if (entry.status === 'error') return { ...base, phase: 'error', pending: 0, error: entry.error }
        if (entry.status === 'unsupported') return { ...base, phase: 'done', pending: 0 }
        const owed = owedEntries(entry.model, 'up', fullWalk).length + owedEntries(entry.model, 'down', fullWalk).length
            + (entry.model.seedCursor ? 1 : 0)
        let anyLoading = false
        let anyError = false
        for (const v of entry.extendStatus.values()) {
            if (v === 'loading') anyLoading = true
            if (v === 'error') anyError = true
        }
        if (anyLoading) return { ...base, phase: fullWalk ? 'walking' : 'seeding', pending: owed }
        if (owed === 0) return { ...base, phase: 'done', pending: 0 }
        if (meta.requests >= WALK_REQUEST_FAILSAFE) {
            return { ...base, phase: 'error', pending: owed, error: 'the walk did not converge' }
        }
        if (!meta.unbounded && entry.model.nodes.length >= checkpointNodes) {
            return { ...base, phase: 'checkpoint', pending: owed }
        }
        if (anyError) {
            // In error, `pending` is the steps that FAILED — what the banners
            // say ("N steps failed at the data source") — not every entry
            // still owed, most of which nothing has even asked for yet.
            let failed = 0
            for (const v of entry.extendStatus.values()) if (v === 'error') failed++
            return { ...base, phase: 'error', pending: failed, error: entry.model.truncationReason ?? 'a step failed' }
        }
        // Candidates remain and nothing is in flight: the driver is about to
        // fire (it runs after this render).
        return { ...base, phase: fullWalk ? 'walking' : 'seeding', pending: owed }
    }, [provider, state, walkMeta, fullWalk, checkpointNodes])

    /**
     * `walkProgressFor`, but stable per (provider, urn) for as long as the walk
     * inputs are unchanged.
     *
     * This is called DURING RENDER — `ContextViewCanvas` passes the result straight
     * to the lens as a prop — and it minted a brand-new object on every call, so a
     * value that had not actually changed re-rendered the lens on every render of
     * its parent. The cache is thrown away whenever `provider`/`state`/`walkMeta`/
     * `fullWalk` move, so it can never serve a stale phase; within one generation
     * the same urn gets the same object.
     */
    const progressCache = useMemo(
        () => new Map<string, WalkProgress | null>(),
        // These deps ARE the cache key — a new Map per generation of walk inputs —
        // so the rule's "unnecessary dependencies" reading is backwards here:
        // dropping them makes the cache permanent and it starts serving stale phases.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [provider, state, walkMeta, fullWalk, checkpointNodes],
    )

    const walkProgressFor = useCallback((urn: string): WalkProgress | null => {
        const cacheKey = cacheKeyFor(provider, urn)
        const cache = progressCache
        const hit = cache.get(cacheKey)
        if (hit !== undefined) return hit
        const value = computeWalkProgress(urn)
        cache.set(cacheKey, value)
        return value
    }, [provider, progressCache, computeWalkProgress])

    const retryWalk = useCallback((urn: string) => {
        const cacheKey = cacheKeyFor(provider, urn)
        // Failed steps get one more attempt: clearing the 'error' markers
        // makes them candidates for the driver again.
        // …each direction back to full batches, with its failure count reset.
        isolationRef.current.delete(`${cacheKey}|up`)
        isolationRef.current.delete(`${cacheKey}|down`)
        setState(prev => {
            const entry = prev.get(cacheKey)
            if (!entry) return prev
            const nextStatus = new Map(entry.extendStatus)
            let cleared = false
            for (const [k, v] of entry.extendStatus) {
                if (v === 'error') { nextStatus.delete(k); cleared = true }
            }
            if (!cleared) return prev
            return setEntry(prev, cacheKey, { ...entry, extendStatus: nextStatus })
        })
    }, [provider])

    const continuePastCheckpoint = useCallback((urn: string) => {
        const cacheKey = cacheKeyFor(provider, urn)
        setWalkMeta(prev => {
            const meta = prev.get(cacheKey) ?? EMPTY_META
            const next = new Map(prev)
            next.set(cacheKey, { ...meta, unbounded: true })
            return next
        })
    }, [provider])

    // "Free memory" (the memory gauge): every walked focal not being driven
    // goes; a return walks it again.
    useEffect(() => {
        const onRelease = () => releaseStaleFocals(null, 0)
        window.addEventListener(RELEASE_MEMORY_EVENT, onRelease)
        return () => window.removeEventListener(RELEASE_MEMORY_EVENT, onRelease)
    }, [releaseStaleFocals])

    // Initial fetch on focal change — one per focal. `runFetch` is guarded
    // by `startedRef`, so a focal already walked this session is a cache hit
    // and never refetched (which is what makes adding a seed to a selection
    // cost only the new seed).
    useEffect(() => {
        drivenKeysRef.current = new Set(focusUrns.map(u => cacheKeyFor(provider, u)))
        for (const urn of focusUrns) void runFetch(urn)
    }, [focusUrns, runFetch, provider])

    // Session lifecycle: clear everything when the lens closes so a new
    // session starts from the data source, not from a stale picture — and
    // abort whatever is still in flight.
    useEffect(() => {
        if (focusUrns.length > 0) return
        if (startedRef.current.size === 0 && inFlightRef.current.size === 0) return
        abortRef.current.abort()
        abortRef.current = new AbortController()
        sessionRef.current += 1
        startedRef.current.clear()
        inFlightRef.current.clear()
        isolationRef.current.clear()
        requestsRef.current.clear()
        setState(new Map())
        setWalkMeta(new Map())
    }, [focusUrns])

    const walkFor = useCallback(
        (urn: string): WalkEntry | null => state.get(cacheKeyFor(provider, urn)) ?? null,
        [state, provider],
    )

    const retry = useCallback((urn: string) => { void runFetch(urn) }, [runFetch])

    return {
        walkFor, retry, extend, page, retryExtend: extend, pageSeeds,
        walkProgressFor, continuePastCheckpoint, retryWalk,
    }
}
