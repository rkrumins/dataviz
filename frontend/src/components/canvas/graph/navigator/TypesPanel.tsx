/**
 * The structure panel's Types tab: every entity type of the view, with how many the graph holds
 * (counted live by the server, else its statistics), each one click from its entities — paged from the server
 * (`/nodes/page`, a page at a time), with a find box over them (the server's name search). A click
 * on one goes there on the board, however deep: what the board's tree would take many levels to
 * reach is one list away.
 */
import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ArrowLeft, ChevronRight, Loader2, Search, X } from 'lucide-react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { useViewEntityTypes } from '@/hooks/useViewSchema'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { cn } from '@/lib/utils'
import { useGraphProvider } from '@/providers/GraphProviderContext'
import type { GraphDataProvider, GraphNode } from '@/providers/GraphDataProvider'
import { useBoardActions } from '../boardContext'

const ROW_H = 32
/** Entities a page of a type brings. */
export const TYPE_PAGE = 50
/** A type this large is listed in the order the server keeps it (unless searched): each page of
 *  it by name would sort the whole type on the server. */
export const STORED_FROM = 25_000

function lookOf(type: { visual?: { icon?: string; color?: string } } | undefined, id: string) {
  return { icon: type?.visual?.icon ?? generateIconFallback(id), color: type?.visual?.color ?? generateColorFromType(id) }
}

function Glyph({ icon, color }: { icon: string; color: string }) {
  return (
    <span
      className="w-[18px] h-[18px] flex-shrink-0 rounded-[5px] flex items-center justify-center"
      style={{ background: `linear-gradient(140deg, ${color}36 0%, ${color}12 100%)`, boxShadow: `inset 0 0 0 1px ${color}26` }}
    >
      <DynamicIcon name={icon} className="w-3 h-3" style={{ color }} />
    </span>
  )
}

interface Counted { counts: Map<string, number>; approximate: boolean }

/**
 * How many of each type the graph holds: counted live where the provider can (`getTypeCounts`;
 * a draft's own changes on top, `approximate` where some can't be accounted exactly), else the
 * server's statistics, as before.
 */
async function countTypes(provider: GraphDataProvider): Promise<Counted> {
  const live = await provider.getTypeCounts?.().catch(() => null)
  if (live?.counts) return { counts: new Map(Object.entries(live.counts)), approximate: live.approximate }
  const stats = await provider.getSchemaStats()
  return { counts: new Map(stats.entityTypeStats.map((t) => [t.id, t.count])), approximate: false }
}

/** A count as the tab shows it: `≈` ahead of one that may be off. */
const shownCount = (n: number, approximate: boolean) => `${approximate ? '≈' : ''}${n.toLocaleString()}`

export const TypesPanel = memo(function TypesPanel() {
  const provider = useGraphProvider()
  const types = useViewEntityTypes()
  const [open, setOpen] = useState<string | null>(null)
  const stats = useQuery({
    queryKey: ['graph-board', 'type-counts', provider?.scopeKey ?? ''],
    queryFn: () => countTypes(provider!),
    enabled: !!provider,
    // Counted live: read again when the tab comes back after a while, so an edit shows.
    staleTime: 30_000,
  })
  const counts = stats.data?.counts
  const approximate = stats.data?.approximate ?? false
  const type = open ? types.find((t) => t.id === open) : undefined
  if (open) return <TypeEntities typeId={open} name={type?.pluralName || type?.name || open} total={counts?.get(open) ?? null} approximate={approximate} look={lookOf(type, open)} onBack={() => setOpen(null)} />
  return (
    <div role="list" aria-label="Entity types" className="flex-1 min-h-0 overflow-auto custom-scrollbar px-1.5 pb-3">
      {types.map((t) => {
        const look = lookOf(t, t.id)
        const count = counts?.get(t.id)
        return (
          <button
            key={t.id}
            type="button"
            role="listitem"
            data-type={t.id}
            className="w-full h-9 px-2 rounded-lg flex items-center gap-2 text-left hover:bg-black/[0.04] dark:hover:bg-white/[0.06]"
            onClick={() => setOpen(t.id)}
          >
            <Glyph {...look} />
            <span className="flex-1 min-w-0 truncate text-[12.5px] font-medium text-ink">{t.pluralName || t.name}</span>
            <span className="flex-shrink-0 text-[11px] tabular-nums text-ink-muted">
              {stats.isLoading ? <Loader2 className="w-3 h-3 animate-spin" aria-label="Counting" /> : count != null ? shownCount(count, approximate) : '—'}
            </span>
            <ChevronRight className="w-3.5 h-3.5 flex-shrink-0 text-ink-muted" aria-hidden />
          </button>
        )
      })}
      {stats.isError && <p className="px-2 py-2 text-[11px] text-ink-muted">Couldn’t count them just now.</p>}
    </div>
  )
})

interface Pages {
  nodes: GraphNode[]; nextOffset: number; nextCursor: string | null; hasMore: boolean; total: number | null
  order: 'name' | 'stored'
}

/** One type's entities, a page at a time from the server, and a find box over them. */
function TypeEntities({ typeId, name, total, approximate, look, onBack }: {
  typeId: string; name: string; total: number | null; approximate: boolean; look: { icon: string; color: string }; onBack: () => void
}) {
  const provider = useGraphProvider()
  const actions = useBoardActions()
  const [query, setQuery] = useState('')
  const asked = useDebouncedValue(query.trim(), 300)
  const [pages, setPages] = useState<Pages | null>(null)
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  // Each ask is numbered: an answer to an ask overtaken (a new word, the type left) is dropped.
  const ask = useRef(0)
  // How the list's pages are ordered, once its first page is in.
  const listOrder = useRef<Pages['order'] | null>(null)
  const stored = !asked && total != null && total >= STORED_FROM
  const load = useCallback(async (offset: number, cursor: string | null) => {
    if (!provider) return
    const n = ++ask.current
    setLoading(true)
    setFailed(false)
    try {
      const page = await provider.getNodesPage({
        entityTypes: [typeId], ...(asked ? { searchQuery: asked } : {}),
        ...(stored ? { order: 'stored' as const, ...(cursor ? { cursor } : {}) } : {}),
        offset, limit: TYPE_PAGE,
      })
      if (n !== ask.current) return
      const order = page.order ?? 'name'
      if (offset > 0 && order !== listOrder.current) {
        // A page in another order than the list's (a draft's first change since answers by
        // name): the list starts again, in that order.
        listOrder.current = null
        setPages(null)
        void load(0, null)
        return
      }
      listOrder.current = order
      setPages((cur) => ({
        nodes: offset === 0 || !cur ? page.nodes : [...cur.nodes, ...page.nodes],
        nextOffset: page.nextOffset,
        nextCursor: page.nextCursor ?? null,
        hasMore: page.hasMore,
        total: offset === 0 ? page.totalCount ?? null : cur?.total ?? null,
        order,
      }))
    } catch {
      if (n === ask.current) setFailed(true)
    } finally {
      if (n === ask.current) setLoading(false)
    }
  }, [provider, typeId, asked, stored])
  useEffect(() => { listOrder.current = null; setPages(null); void load(0, null) }, [load])

  const nodes = pages?.nodes ?? []
  const scrollRef = useRef<HTMLDivElement>(null)
  // eslint-disable-next-line react-hooks/incompatible-library -- the virtualizer's functions are read at render, by design
  const virtualizer = useVirtualizer({
    count: nodes.length + (pages?.hasMore ? 1 : 0),
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_H,
    overscan: 10,
    paddingEnd: 12,
  })
  const shownTotal = asked ? pages?.total : total ?? pages?.total
  return (
    <div className="flex-1 min-h-0 flex flex-col" data-type-open={typeId}>
      <div className="flex items-center gap-1.5 px-2 pb-2 flex-shrink-0">
        <button type="button" className="w-7 h-7 rounded-lg flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08]" aria-label="All types" title="All types" onClick={onBack}>
          <ArrowLeft className="w-4 h-4" />
        </button>
        <Glyph {...look} />
        <span className="flex-1 min-w-0 truncate text-[13px] font-semibold text-ink">{name}</span>
        {shownTotal != null && <span className="flex-shrink-0 text-[11px] tabular-nums text-ink-muted">{shownCount(shownTotal, approximate && !asked && total != null)}</span>}
      </div>
      <div className="px-3 pb-2 flex-shrink-0">
        <label className="relative flex items-center">
          <Search className="absolute left-2.5 w-3.5 h-3.5 text-ink-muted pointer-events-none" aria-hidden />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Escape' && query) { e.stopPropagation(); setQuery('') } }}
            placeholder={`Find in ${name.toLowerCase()}`}
            aria-label={`Find in ${name}`}
            className="w-full h-8 pl-8 pr-7 rounded-lg text-[12.5px] bg-black/[0.035] dark:bg-white/[0.06] border border-transparent focus:border-accent-lineage/40 focus:bg-transparent outline-none text-ink placeholder:text-ink-muted transition-colors [&::-webkit-search-cancel-button]:hidden"
          />
          {query && (
            <button type="button" className="absolute right-1.5 w-5 h-5 rounded-md flex items-center justify-center text-ink-muted hover:text-ink" aria-label="Clear" onClick={() => setQuery('')}>
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </label>
        {pages?.order === 'stored' && (
          <p className="mt-1.5 px-0.5 text-[11px] text-ink-muted" data-type-order="stored">
            Listed as stored, not by name: find one by its name above.
          </p>
        )}
      </div>
      <div ref={scrollRef} role="list" aria-label={name} className="relative flex-1 min-h-0 overflow-auto custom-scrollbar">
        <div className="relative" style={{ height: virtualizer.getTotalSize() }}>
          {virtualizer.getVirtualItems().map((item) => {
            const node = nodes[item.index]
            return (
              <div key={item.key} className="absolute left-0 top-0 w-full" style={{ height: ROW_H, transform: `translateY(${item.start}px)` }}>
                {node ? (
                  <button
                    type="button"
                    role="listitem"
                    data-entity={node.urn}
                    className="w-full h-full px-3 flex items-center gap-2 text-left rounded-lg hover:bg-black/[0.04] dark:hover:bg-white/[0.06]"
                    title={`Go to ${node.displayName ?? node.urn} on the board`}
                    onClick={() => actions.reveal(node.urn)}
                  >
                    <Glyph {...look} />
                    <span className="flex-1 min-w-0 truncate text-[12.5px] text-ink">{node.displayName || node.urn}</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    className={cn('ml-3 h-7 px-2 rounded-md text-[11.5px] font-medium text-accent-lineage hover:bg-accent-lineage/10', loading && 'opacity-60')}
                    disabled={loading}
                    onClick={() => void load(pages?.nextOffset ?? nodes.length, pages?.nextCursor ?? null)}
                  >
                    {loading ? 'Loading…' : 'Load more'}
                  </button>
                )}
              </div>
            )
          })}
        </div>
        {loading && nodes.length === 0 && (
          <p className="px-4 py-3 flex items-center gap-1.5 text-[12px] text-ink-muted"><Loader2 className="w-3 h-3 animate-spin" /> Loading…</p>
        )}
        {!loading && pages && nodes.length === 0 && (
          <p className="px-4 py-3 text-[12px] text-ink-muted">{asked ? `No ${name.toLowerCase()} match “${asked}”.` : `No ${name.toLowerCase()}.`}</p>
        )}
        {failed && (
          <button type="button" className="mx-4 my-2 text-[11.5px] text-accent-lineage hover:underline" onClick={() => void load(pages?.nextOffset ?? 0, pages?.nextCursor ?? null)}>
            Couldn’t load — retry
          </button>
        )}
      </div>
    </div>
  )
}
