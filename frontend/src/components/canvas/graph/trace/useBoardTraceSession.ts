/**
 * The board's trace session — what outlives one trace on the Graph board:
 *  - the history of traces in this view (back, forward, pick one up again), each entry the trace
 *    as it was left: its starting points, the sides and depths read, and what was open;
 *  - a link that opens the trace on screen for someone else (`?trace=`), and opening one;
 *  - the trace as a file (CSV, JSON), and as a copy kept in this browser with what changed since;
 *  - what the trace dock shows of all of it (`BoardTraceDock` draws it).
 *
 * The board's own session (the Context View keeps its own), on the same pure modules: the history
 * stack, the share codec, the export and the saved traces. Nothing here writes
 * the canvas store or the explorer store: the history lives in this browser's storage, kept traces
 * in IndexedDB.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { GraphDataProvider } from '@/providers/GraphDataProvider'
import type { LensWalkModel } from '@/components/canvas/context-view/lens/closure-adapter'
import type { TraceHistoryPanelEntry } from '@/components/canvas/context-view/header/TraceHistoryPanel'
import type { TraceShareSummary } from '@/components/canvas/trace/TraceSharePopover'
import type { TraceKeepActions } from '@/components/canvas/trace/TraceKeepMenu'
import type { TraceSeed } from '@/components/canvas/trace/TraceSeedsPopover'
import type { SavedTraceItem, SavedTracesSectionProps } from '@/components/canvas/trace/SavedTracesSection'
import { useAppNotifications } from '@/components/ui/notifications'
import { MAX_TRACE_SEEDS } from '@/hooks/useCanvasTraceWalk'
import { FULL_WALK_INITIAL_DEPTH } from '@/hooks/useLensWalk'
import { useResolvedNames } from '@/hooks/useResolvedNames'
import { useSavedTraces } from '@/hooks/useSavedTraces'
import { diffSinceSaved, findSavedTrace, savedTraceKey, type SavedTrace } from '@/hooks/lib/savedTraces'
import { openingTraceDepth } from '@/hooks/lib/traceDepth'
import {
  countTraceRows, traceCsvLines, traceExportEdges, traceExportFilename, traceExportRows, traceJsonParts,
  traceMembershipSpec, type TraceExportEdge, type TraceExportMeta, type TraceExportRow,
} from '@/hooks/lib/traceExport'
import {
  currentTraceEntry, emptyTraceHistory, hydrateTraceHistory, pushTraceFocal, serializeTraceHistory,
  traceEntrySeeds, traceHistoryBack, traceHistoryForward, traceHistoryJump, traceSeedKey, updateCurrentTraceSeeds,
  updateCurrentTraceView, type TraceHistoryEntryRecord, type TraceHistoryStack, type TraceViewParams,
} from '@/hooks/lib/traceHistoryStack'
import { buildTraceShareLink, decodeTraceShare } from '@/hooks/lib/traceShareCodec'
import { csvLine, downloadCsv } from '@/lib/csv'
import { triggerBrowserDownload } from '@/services/importExportApiService'
import type { TraceSides } from './traceBoard'
import type { BoardTraceApi, TraceDirection } from './useBoardTrace'

/** What the reader opens is recorded on a trailing edge: where they ended up, not every level they
 *  passed through. */
const RECORD_MS = 250

type Mode = 'up' | 'down' | 'both'
const modeOf = (up: boolean, down: boolean): Mode => (up && down ? 'both' : up ? 'up' : 'down')
const tailOf = (urn: string) => urn.split(/[:/]/).pop() || urn
/** An entry's sides and depths — within the walk's own depth, whatever wrote it. */
const sidesOf = (v: Omit<TraceViewParams, 'traceExpansion'>): TraceSides => ({
  showUpstream: v.showUpstream,
  showDownstream: v.showDownstream,
  depthUp: Math.min(v.depthUp, FULL_WALK_INITIAL_DEPTH),
  depthDown: Math.min(v.depthDown, FULL_WALK_INITIAL_DEPTH),
})
const historyKeyOf = (userId: string, viewId: string | null) => `nx:trace-history:v1:${userId}:${viewId ?? 'no-view'}`
const readHistory = (key: string) => hydrateTraceHistory(typeof localStorage === 'undefined' ? null : localStorage.getItem(key))

export interface BoardTraceSessionOptions {
  provider: GraphDataProvider | null
  userId: string
  viewId: string | null
  viewName: string | null
  dataSourceId: string | null
  /** The graph is read at a past revision: a shared trace is not opened over it. */
  atRevision: boolean
  /** Every way into a trace goes through the board, which locks, closes the drawer and keeps its
   *  camera, then runs `then`. */
  enter: (then: () => void) => void
  /** Leave the trace: the board as it was. */
  leave: () => void
  /** The board's name for an entity it has loaded (a stable function: it reads the board as it is). */
  nameOf: (urn: string) => string | undefined
}

export function useBoardTraceSession(trace: BoardTraceApi, o: BoardTraceSessionOptions) {
  const { notify } = useAppNotifications()
  // Read from callbacks and timers: the trace on screen, as of the last render.
  const traceRef = useRef(trace)
  const optsRef = useRef(o)
  useLayoutEffect(() => {
    traceRef.current = trace
    optsRef.current = o
  })
  const seeds = trace.walk.tracedUrns
  const on = seeds.length > 0

  // ── A shared trace (`?trace=`), read once: the history starts with it, and it opens below ──
  const [initialShare] = useState(() => {
    if (o.atRevision || typeof window === 'undefined') return null
    const raw = new URLSearchParams(window.location.search).get('trace')
    return raw ? decodeTraceShare(raw) : null
  })

  // ── The history of traces in this view ──
  const historyKey = historyKeyOf(o.userId, o.viewId)
  const [history, setHistory] = useState<TraceHistoryStack>(() => {
    const stored = readHistory(historyKey)
    return initialShare
      ? pushTraceFocal(stored, {
        urn: initialShare.urn,
        ...(initialShare.v === 2 ? { urns: initialShare.urns } : {}),
        focusId: initialShare.urn,
        view: { ...sidesOf({ showUpstream: initialShare.up, showDownstream: initialShare.down, depthUp: initialShare.depthUp, depthDown: initialShare.depthDown }), traceExpansion: initialShare.open },
        timestamp: Date.now(),
      })
      : stored
  })
  const keyRef = useRef(historyKey)
  useEffect(() => {
    if (keyRef.current === historyKey) return
    keyRef.current = historyKey
    setHistory(readHistory(historyKey))
  }, [historyKey])
  // Kept on every change: last write wins across tabs — a convenience, never a source of truth.
  useEffect(() => {
    try { localStorage.setItem(keyRef.current, serializeTraceHistory(history)) } catch { /* full or blocked: kept for this visit */ }
  }, [history])

  /** Write the sides and depths read, and what is open, on the entry of the trace on screen. */
  const recordView = useCallback((partial: Partial<TraceSides>) => {
    setHistory((h) => {
      const t = traceRef.current
      const cur = currentTraceEntry(h)
      if (!cur || traceSeedKey(traceEntrySeeds(cur)) !== traceSeedKey(t.walk.tracedUrns)) return h
      return updateCurrentTraceView(h, { ...t.sides, ...partial, traceExpansion: [...t.expansion] })
    })
  }, [])
  const recording = useRef<{ timer: ReturnType<typeof setTimeout>; forSeeds: string } | null>(null)
  const cancelRecord = useCallback(() => {
    if (recording.current) clearTimeout(recording.current.timer)
    recording.current = null
  }, [])
  useEffect(() => cancelRecord, [cancelRecord])
  /** What is open, recorded once the reader stops opening and closing. */
  const recordSoon = useCallback(() => {
    const forSeeds = traceSeedKey(traceRef.current.walk.tracedUrns)
    if (!forSeeds) return
    cancelRecord()
    recording.current = {
      forSeeds,
      timer: setTimeout(() => {
        recording.current = null
        if (traceSeedKey(traceRef.current.walk.tracedUrns) === forSeeds) recordView({})
      }, RECORD_MS),
    }
  }, [cancelRecord, recordView])
  /** A pending record, written now — every move to another trace comes here first, so the entry
   *  being left keeps its picture. */
  const flush = useCallback(() => {
    const pending = recording.current
    cancelRecord()
    if (pending && traceSeedKey(traceRef.current.walk.tracedUrns) === pending.forSeeds) recordView({})
  }, [cancelRecord, recordView])

  /** Put a trace back as it was left. */
  const reopen = useCallback((entry: Pick<TraceHistoryEntryRecord, 'urn' | 'urns' | 'view'>) => {
    optsRef.current.enter(() => traceRef.current.restore(traceEntrySeeds(entry), sidesOf(entry.view), entry.view.traceExpansion))
  }, [])

  /** Trace these urns (already within the walk's cap), looking `direction`'s way: a new entry in the
   *  history. `entered` runs once the board has let the trace in. */
  const start = useCallback((urns: readonly string[], direction: TraceDirection = 'both', entered?: () => void) => {
    if (urns.length === 0) return
    optsRef.current.enter(() => {
      entered?.()
      const t = traceRef.current
      const depth = openingTraceDepth()
      const view: TraceViewParams = {
        showUpstream: direction !== 'down',
        showDownstream: direction !== 'up',
        depthUp: depth.up,
        depthDown: depth.down,
        // The same trace again keeps its picture; a new one opens as it opens.
        traceExpansion: traceSeedKey(t.walk.tracedUrns) === traceSeedKey(urns) ? [...t.expansion] : [],
      }
      flush()
      setHistory((h) => pushTraceFocal(h, { urn: urns[0], ...(urns.length > 1 ? { urns: [...urns] } : {}), focusId: urns[0], view, timestamp: Date.now() }))
      t.start(urns, direction)
    })
  }, [flush])

  const go = useCallback((next: TraceHistoryStack) => {
    if (next === history) return
    // Recorded while the cursor is still on the entry being left, then the cursor moves — riding
    // on the recorded stack, which `next` never saw.
    flush()
    setHistory((h) => traceHistoryJump(h, next.cursor))
    const entry = currentTraceEntry(next)
    if (entry) reopen(entry)
  }, [history, flush, reopen])
  const back = useCallback(() => go(traceHistoryBack(history)), [go, history])
  const forward = useCallback(() => go(traceHistoryForward(history)), [go, history])
  /** Pick a trace up again — whatever the cursor says, a row clicked is a trace asked for. */
  const resume = useCallback((index: number) => {
    const entry = history.entries[index]
    if (!entry) return
    flush()
    setHistory((h) => traceHistoryJump(h, index))
    reopen(entry)
  }, [history, flush, reopen])
  const clearHistory = useCallback(() => setHistory(emptyTraceHistory()), [])

  // ── The trace's own controls, recorded as they change it ──
  const setDepth = useCallback((dir: 'upstream' | 'downstream', depth: number) => {
    traceRef.current.setDepth(dir, depth)
    recordView(dir === 'upstream' ? { depthUp: depth } : { depthDown: depth })
  }, [recordView])
  const setSide = useCallback((side: 'up' | 'down', show: boolean) => {
    traceRef.current.setSide(side, show)
    recordView(side === 'up' ? { showUpstream: show } : { showDownstream: show })
  }, [recordView])
  const toggle = useCallback((id: string) => {
    traceRef.current.toggle(id)
    recordSoon()
  }, [recordSoon])
  const open = useCallback((id: string) => {
    const opened = traceRef.current.open(id)
    if (opened) recordSoon()
    return opened
  }, [recordSoon])
  /** Add entities to the trace on screen: its entry is rewritten in place, not pushed. */
  const addSeeds = useCallback((urns: readonly string[]) => {
    const t = traceRef.current
    const now = t.walk.tracedUrns
    const next = [...now, ...urns.filter((u) => !now.includes(u))].slice(0, MAX_TRACE_SEEDS)
    if (now.length === 0 || next.length === now.length) return
    flush()
    const onScreen = traceSeedKey(now)
    setHistory((h) => {
      const cur = currentTraceEntry(h)
      return cur && traceSeedKey(traceEntrySeeds(cur)) === onScreen ? updateCurrentTraceSeeds(h, next, (u) => u) : h
    })
    t.addSeeds(urns)
  }, [flush])
  /** Take a starting point out; the last one out is leaving the trace. */
  const removeSeed = useCallback((urn: string) => {
    const t = traceRef.current
    const now = t.walk.tracedUrns
    const remaining = now.filter((u) => u !== urn)
    if (remaining.length === now.length) return
    if (remaining.length === 0) { optsRef.current.leave(); return }
    flush()
    const onScreen = traceSeedKey(now)
    setHistory((h) => {
      const cur = currentTraceEntry(h)
      return cur && traceSeedKey(traceEntrySeeds(cur)) === onScreen ? updateCurrentTraceSeeds(h, remaining, (u) => u) : h
    })
    t.removeSeed(urn)
  }, [flush])

  // ── Opening a shared trace: once, as soon as the board can walk ──
  const sharedOpened = useRef(false)
  useEffect(() => {
    if (!initialShare || sharedOpened.current || !o.provider) return
    sharedOpened.current = true
    reopen({
      urn: initialShare.urn,
      ...(initialShare.v === 2 ? { urns: initialShare.urns } : {}),
      view: { showUpstream: initialShare.up, showDownstream: initialShare.down, depthUp: initialShare.depthUp, depthDown: initialShare.depthDown, traceExpansion: initialShare.open },
    })
    // Consumed: a reload or a copied address does not open it again.
    const params = new URLSearchParams(window.location.search)
    params.delete('trace')
    const qs = params.toString()
    window.history.replaceState(window.history.state, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`)
  }, [initialShare, o.provider, reopen])

  // ── Names: the board's, the walk's, then the data source's for what neither holds ──
  const entities = trace.entities
  const walkName = useCallback((urn: string) => {
    const label = entities.get(urn)?.data?.label
    return typeof label === 'string' && label ? label : undefined
  }, [entities])
  const { nameOf } = o
  const unnamed = useMemo(
    () => history.entries.map((e) => e.urn).filter((urn) => !nameOf(urn) && !walkName(urn)),
    [history, nameOf, walkName])
  const resolved = useResolvedNames(unnamed, o.provider)
  const labelOf = useCallback(
    (urn: string) => nameOf(urn) || walkName(urn) || resolved.get(urn) || (initialShare?.urn === urn ? initialShare.label : undefined) || tailOf(urn),
    [nameOf, walkName, resolved, initialShare])
  /** A trace of several is named by its first and how many ride with it. */
  const entryLabel = useCallback((e: Pick<TraceHistoryEntryRecord, 'urn' | 'urns'>) => {
    const n = traceEntrySeeds(e).length
    return n > 1 ? `${labelOf(e.urn)} + ${n - 1} more` : labelOf(e.urn)
  }, [labelOf])
  const traceSeeds = useMemo<TraceSeed[]>(() => seeds.map((urn) => {
    const type = entities.get(urn)?.data?.type
    return { urn, label: labelOf(urn), ...(typeof type === 'string' && type ? { typeId: type } : {}) }
  }), [seeds, entities, labelOf])
  const tracedLabel = traceSeeds.length > 1 ? `${traceSeeds.length} entities` : (traceSeeds[0]?.label ?? null)

  // ── The launcher under Trace (pick up where you left off) ──
  const launcher = useMemo<TraceHistoryPanelEntry[]>(() => history.entries.map((e, index) => ({
    index,
    label: entryLabel(e),
    mode: modeOf(e.view.showUpstream, e.view.showDownstream),
    timestamp: e.timestamp,
    shareable: true,
  })).reverse(), [history, entryLabel])
  const linkFor = useCallback((index: number): string | null => {
    const e = history.entries[index]
    if (!e) return null
    return buildTraceShareLink({
      urn: e.urn, urns: traceEntrySeeds(e), label: labelOf(e.urn), up: e.view.showUpstream, down: e.view.showDownstream,
      depthUp: Math.min(e.view.depthUp, FULL_WALK_INITIAL_DEPTH), depthDown: Math.min(e.view.depthDown, FULL_WALK_INITIAL_DEPTH),
      open: e.view.traceExpansion,
    }, window.location.href).url
  }, [history, labelOf])

  // ── Share the trace on screen: built on the click, from what is on screen then ──
  const { sides, expansion } = trace
  const share = useMemo<TraceShareSummary | undefined>(() => {
    const urn = seeds[0]
    if (!urn || !tracedLabel) return undefined
    const openIds = [...expansion]
    return {
      label: tracedLabel,
      direction: modeOf(sides.showUpstream, sides.showDownstream),
      depthUp: sides.depthUp,
      depthDown: sides.depthDown,
      openCards: openIds.length,
      buildLink: (includePicture: boolean) => buildTraceShareLink({
        urn, urns: seeds, label: traceSeeds[0]?.label, up: sides.showUpstream, down: sides.showDownstream,
        depthUp: sides.depthUp, depthDown: sides.depthDown, open: includePicture ? openIds : [],
      }, window.location.href),
    }
  }, [seeds, tracedLabel, traceSeeds, sides, expansion])

  // ── Keep it: a file, or a copy in this browser ──
  const savedTraces = useSavedTraces(o.userId, o.viewId ?? 'no-view')
  const walk = trace.walk
  const model: LensWalkModel | null = walk.walkEntry?.model ?? null
  const view = trace.view
  const phase = trace.walk.progress?.phase ?? null
  const walking = !model || phase === 'loading' || phase === 'seeding' || phase === 'walking'
  const partial = !!model && (model.truncated || phase === 'checkpoint' || phase === 'error')
  const buildFile = useCallback((): { rows: TraceExportRow[]; edges: TraceExportEdge[]; meta: TraceExportMeta } | null => {
    if (!view || !model) return null
    const seedModels = new Map<string, LensWalkModel>()
    for (const u of seeds) {
      const m = walk.seedModelOf(u)
      if (m) seedModels.set(u, m)
    }
    // The board has no layers: the file's layer column is left empty.
    const rows = traceExportRows({ view, model, seeds, showUpstream: sides.showUpstream, showDownstream: sides.showDownstream, layerName: () => '', seedModels })
    return {
      rows,
      edges: traceExportEdges(model, rows),
      meta: {
        view: { id: o.viewId, name: o.viewName },
        dataSourceId: o.dataSourceId,
        generatedAt: new Date().toISOString(),
        seeds: traceSeeds.map((s) => ({ urn: s.urn, label: s.label })),
        direction: modeOf(sides.showUpstream, sides.showDownstream),
        depthUp: sides.depthUp,
        depthDown: sides.depthDown,
        walkPhase: phase,
        truncated: partial,
        outsideView: view.outsideView,
      },
    }
  }, [view, model, walk, seeds, sides, o.viewId, o.viewName, o.dataSourceId, traceSeeds, phase, partial])
  const downloadJson = useCallback((label: string, meta: TraceExportMeta, rows: readonly TraceExportRow[], edges: readonly TraceExportEdge[]) => {
    const spec = traceMembershipSpec({
      urns: meta.seeds.map((s) => s.urn),
      showUpstream: meta.direction !== 'down', showDownstream: meta.direction !== 'up',
      depthUp: meta.depthUp, depthDown: meta.depthDown,
    })
    const url = URL.createObjectURL(new Blob(traceJsonParts(meta, spec, rows, edges), { type: 'application/json' }))
    triggerBrowserDownload(url, traceExportFilename(label, 'json'))
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }, [])
  /** The trace on screen as a history entry — what a kept trace runs again. */
  const recipe = useCallback((): TraceHistoryEntryRecord | null => {
    const urn = seeds[0]
    if (!urn) return null
    return {
      urn,
      ...(seeds.length > 1 ? { urns: [...seeds] } : {}),
      focusId: urn,
      view: { ...sides, traceExpansion: [...expansion].sort() },
      timestamp: Date.now(),
    }
  }, [seeds, sides, expansion])
  const savedForTrace = on ? findSavedTrace(savedTraces.list, seeds) : undefined
  // Opened from a kept copy: once the walk settles, what moved since it was kept.
  const [openedFromSaved, setOpenedFromSaved] = useState<{ id: string; key: string; urns: Set<string> | null } | null>(null)
  const openSaved = useCallback((t: SavedTrace) => {
    flush()
    setHistory((h) => pushTraceFocal(h, { ...t.recipe, timestamp: Date.now() }))
    reopen(t.recipe)
    setOpenedFromSaved({ id: t.id, key: savedTraceKey(t), urns: null })
    if (t.hasResults) {
      void savedTraces.results(t.id).then((r) => {
        if (r) setOpenedFromSaved((s) => (s?.id === t.id ? { ...s, urns: new Set(r.rows.map((row) => row.urn)) } : s))
      })
    }
  }, [flush, reopen, savedTraces])
  const seedKey = traceSeedKey(seeds)
  const sinceSaved = useMemo(() => {
    if (!openedFromSaved?.urns || openedFromSaved.key !== seedKey || walking || phase === 'error') return null
    const file = buildFile()
    if (!file) return null
    const { added, removed } = diffSinceSaved(openedFromSaved.urns, file.rows.map((r) => r.urn))
    const byUrn = new Map(file.rows.map((r) => [r.urn, r]))
    return {
      added: added.length,
      removed: removed.length,
      onExport: () => {
        const lines = [csvLine(['change', 'urn', 'name', 'type', 'role', 'hops'])]
        for (const u of added) { const r = byUrn.get(u); lines.push(csvLine(['new', u, r?.name, r?.type, r?.role, r?.hops])) }
        for (const u of removed) lines.push(csvLine(['gone', u]))
        downloadCsv(traceExportFilename(`${tracedLabel ?? 'trace'} changes`, 'csv'), lines)
      },
    }
  }, [openedFromSaved, seedKey, walking, phase, buildFile, tracedLabel])
  const savedList = useMemo<SavedTracesSectionProps>(() => {
    const byId = new Map(savedTraces.list.map((t) => [t.id, t]))
    const items: SavedTraceItem[] = savedTraces.list.map((t) => ({
      id: t.id,
      name: t.name,
      savedAt: t.savedAt,
      seeds: traceEntrySeeds(t.recipe).length,
      mode: modeOf(t.recipe.view.showUpstream, t.recipe.view.showDownstream),
      rows: t.counts.nodes,
      hasResults: t.hasResults,
      partial: t.partial,
      active: on && savedTraceKey(t) === seedKey,
    }))
    return {
      items,
      persistent: savedTraces.persistent,
      onOpen: (id) => { const t = byId.get(id); if (t) openSaved(t) },
      onExport: (id, format) => {
        const t = byId.get(id)
        if (!t) return
        void savedTraces.results(id).then((r) => {
          if (!r) { notify('warning', 'The saved results of this trace are no longer in this browser.'); return }
          if (format === 'csv') { downloadCsv(traceExportFilename(t.name, 'csv', new Date(t.savedAt)), traceCsvLines(r.rows)); return }
          downloadJson(t.name, {
            view: { id: o.viewId, name: o.viewName },
            dataSourceId: o.dataSourceId,
            generatedAt: new Date(t.savedAt).toISOString(),
            seeds: traceEntrySeeds(t.recipe).map((urn, n) => ({ urn, label: t.seedLabels[n] ?? urn })),
            direction: modeOf(t.recipe.view.showUpstream, t.recipe.view.showDownstream),
            depthUp: t.recipe.view.depthUp,
            depthDown: t.recipe.view.depthDown,
            walkPhase: t.partial ? 'checkpoint' : 'done',
            truncated: t.partial,
            outsideView: 0,
          }, r.rows, r.edges)
        })
      },
      onCopyLink: (id) => {
        const t = byId.get(id)
        if (!t) return null
        return buildTraceShareLink({
          urn: t.recipe.urn, urns: traceEntrySeeds(t.recipe), label: t.seedLabels[0],
          up: t.recipe.view.showUpstream, down: t.recipe.view.showDownstream,
          depthUp: Math.min(t.recipe.view.depthUp, FULL_WALK_INITIAL_DEPTH),
          depthDown: Math.min(t.recipe.view.depthDown, FULL_WALK_INITIAL_DEPTH),
          open: t.recipe.view.traceExpansion,
        }, window.location.href).url
      },
      onRename: savedTraces.rename,
      onRemove: savedTraces.remove,
    }
  }, [savedTraces, on, seedKey, openSaved, notify, downloadJson, o.viewId, o.viewName, o.dataSourceId])
  const keep = useMemo<TraceKeepActions | undefined>(() => {
    if (!on || !model) return undefined
    const label = tracedLabel ?? 'trace'
    return {
      rowCount: view ? countTraceRows(view, seeds, sides.showUpstream, sides.showDownstream) : 0,
      walking,
      partial,
      outsideView: view?.outsideView ?? 0,
      exportCsv: () => {
        const file = buildFile()
        if (file) downloadCsv(traceExportFilename(label, 'csv'), traceCsvLines(file.rows))
      },
      exportJson: () => {
        const file = buildFile()
        if (file) downloadJson(label, file.meta, file.rows, file.edges)
      },
      saved: !!savedForTrace,
      save: async () => {
        const file = buildFile()
        const r = recipe()
        if (!file || !r) return null
        const { note } = await savedTraces.save({
          name: savedForTrace?.name ?? label,
          recipe: r,
          seedLabels: traceSeeds.map((s) => s.label),
          rows: file.rows,
          edges: file.edges,
          counts: {
            nodes: file.rows.length,
            upstream: file.rows.filter((row) => row.role === 'upstream' || row.role === 'both').length,
            downstream: file.rows.filter((row) => row.role === 'downstream' || row.role === 'both').length,
            edges: file.edges.length,
          },
          partial,
        })
        return note
      },
      savedList,
    }
  }, [on, model, tracedLabel, view, seeds, sides, walking, partial, buildFile, downloadJson, savedForTrace, recipe, savedTraces, traceSeeds, savedList])

  // ── The dock's Recent list (newest first), and going back to one of it ──
  const recent = useMemo(() => [...history.entries].reverse().map((e) => ({
    focusId: e.focusId,
    urn: e.urn,
    label: entryLabel(e),
    timestamp: e.timestamp,
    depthUp: e.view.depthUp,
    depthDown: e.view.depthDown,
  })), [history, entryLabel])
  /** Go to the trace of the history run from `urn` at `timestamp`. */
  const jumpTo = useCallback((urn: string, timestamp: number) => {
    const index = history.entries.findIndex((e) => e.urn === urn && e.timestamp === timestamp)
    if (index >= 0) go(traceHistoryJump(history, index))
  }, [history, go])

  return {
    start,
    setDepth,
    setSide,
    toggle,
    open,
    addSeeds,
    removeSeed,
    /** Write what the reader has open before the trace is left. */
    flush,
    back,
    forward,
    canBack: history.cursor > 0,
    canForward: history.cursor < history.entries.length - 1,
    clearHistory,
    /** The launcher under Trace: past traces, newest first. */
    launcher: { entries: launcher, onResume: resume, onClear: clearHistory, linkFor },
    saved: savedList,
    /** What the trace dock shows (`BoardTraceDock`). */
    dock: {
      recent,
      jumpTo,
      seeds: traceSeeds,
      focusLabel: tracedLabel ?? undefined,
      share,
      keep,
      sinceSaved,
      outsideView: view?.outsideView ?? 0,
    },
  }
}

export type BoardTraceSession = ReturnType<typeof useBoardTraceSession>
