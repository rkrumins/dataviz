/**
 * ViewOverviewCard — "what am I looking at?": what the view is for, how things move through it
 * stage by stage, where it begins and what it produces, its busiest points, what describes it, and
 * how much of it is documented, owned, checked and timed. Every name is the graph's own: a data
 * lake's columns and jobs, a retail pipeline's syncs and dashboards, a process map's steps and KPIs.
 * What the graph does not record is said on the card, as gaps.
 */
import { ArrowRight, Compass, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { useEntityTypeLabel } from '@/hooks/useEntityVisual'
import { compact, exact } from '@/lib/formatMetric'
import type { OverviewData } from '../../api/types'
import { useAssistantActions, useMountedCanvasViewId } from '../../lib/useAssistantActions'
import { Caveats, CardShell, EntityList, SectionLabel, TypeGlyph, type Caveat } from './parts'

const COLUMNS = { 1: 'grid-cols-1', 2: 'grid-cols-2', 3: 'grid-cols-3' } as const

export function ViewOverviewCard({ data }: { data: OverviewData }) {
    const actions = useAssistantActions()
    const mounted = useMountedCanvasViewId()
    const starts = data.starts?.items ?? []
    const ends = data.ends?.items ?? []
    const where = [data.about.workspace, data.about.dataSource, data.about.semanticLayer].filter(Boolean).join(' · ')
    const stats = [
        { value: exact(data.entities), label: 'entities' },
        ...(data.starts ? [{ value: exact(data.starts.total ?? starts.length), label: 'where it begins' }] : []),
        ...(data.ends ? [{ value: exact(data.ends.total ?? ends.length), label: 'what it produces' }] : []),
    ]
    const caveats: Caveat[] = data.gaps.length
        ? data.gaps.map((text) => ({ tone: 'warning' as const, text }))
        : [{ tone: 'ok', text: 'Read from the whole view.' }]

    return (
        <CardShell
            icon={Compass}
            title={data.about.name || 'This view'}
            meta={where || undefined}
            footer={data.viewId && ends.length > 0 ? (
                <Button size="sm" variant="secondary" leftIcon={Sparkles}
                        onClick={() => actions.highlight(data.viewId!, ends.map((e) => e.urn), 'what this view produces')}>
                    {mounted === data.viewId ? 'Highlight what it produces' : 'Show what it produces'}
                </Button>
            ) : undefined}
        >
            {data.about.description && <p className="text-sm leading-relaxed text-ink">{data.about.description}</p>}

            <dl className={`grid gap-2 ${COLUMNS[stats.length as 1 | 2 | 3]}`}>
                {stats.map((s) => (
                    <div key={s.label} className="flex flex-col-reverse rounded-lg border border-glass-border bg-black/[0.02] px-2 py-1.5 dark:bg-white/[0.02]">
                        <dt className="text-xs text-ink-muted">{s.label}</dt>
                        <dd className="text-lg font-semibold leading-tight tabular-nums text-ink">{s.value}</dd>
                    </div>
                ))}
            </dl>

            {data.stages.length > 0 ? <Stages stages={data.stages} />
                : data.hierarchy.length > 0 && <Hierarchy chains={data.hierarchy} />}

            {starts.length > 0 && (
                <div>
                    <SectionLabel>Where it begins</SectionLabel>
                    <EntityList items={starts} viewId={data.viewId} total={data.starts?.total ?? undefined} />
                </div>
            )}
            {ends.length > 0 && (
                <div>
                    <SectionLabel>What it produces</SectionLabel>
                    <EntityList items={ends} viewId={data.viewId} total={data.ends?.total ?? undefined} />
                </div>
            )}
            {data.busiest.length > 0 && (
                <div>
                    <SectionLabel>Busiest points</SectionLabel>
                    <EntityList items={data.busiest} viewId={data.viewId} />
                </div>
            )}

            {data.describes.length > 0 && (
                <div>
                    <SectionLabel>What describes it</SectionLabel>
                    <ul className="divide-y divide-glass-border/60 rounded-lg border border-glass-border">
                        {data.describes.map((d) => (
                            <li key={`${d.relationship}:${d.from.join()}:${d.to.join()}`} className="flex items-start justify-between gap-2 px-2.5 py-1.5">
                                <span className="min-w-0 text-xs text-ink-secondary">
                                    <span className="font-semibold text-ink">{d.label}</span>
                                    <span className="text-ink-muted"> · {d.relationship}</span>
                                    <span className="block truncate text-ink-muted">
                                        <TypeNames types={d.from} /> → <TypeNames types={d.to} />
                                    </span>
                                </span>
                                {typeof d.count === 'number' && (
                                    <span className="shrink-0 text-xs font-semibold tabular-nums text-ink">{compact(d.count)}</span>
                                )}
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {data.coverage.length > 0 && (
                <div>
                    <SectionLabel>How complete it is</SectionLabel>
                    <ul className="space-y-2">
                        {data.coverage.map((c) => <Meter key={c.key} label={c.label} count={c.count} of={c.of} note={c.note} atLeast={c.atLeast} />)}
                    </ul>
                </div>
            )}

            <Caveats items={caveats} label={data.gaps.length ? 'Gaps' : 'Evidence'} />
        </CardShell>
    )
}

/** The types in the order things flow through them; a stage's types side by side. */
function Stages({ stages }: { stages: OverviewData['stages'] }) {
    const spoken = stages.map((s) => s.types.map((t) => `${t.label}${t.count != null ? ` (${t.count})` : ''}`).join(' and ')).join(', then ')
    return (
        <div>
            <SectionLabel>How things flow</SectionLabel>
            <ol aria-label={`How things flow: ${spoken}`} className="flex flex-wrap items-center gap-x-1 gap-y-1.5">
                {stages.map((stage, i) => (
                    <li key={i} className="flex items-center gap-1">
                        {i > 0 && <ArrowRight className="h-3 w-3 shrink-0 text-accent-lineage" aria-hidden />}
                        <span className="flex flex-wrap items-center gap-1">
                            {stage.types.map((t) => (
                                <span key={t.type} className="inline-flex items-center gap-1 rounded-md border border-glass-border bg-black/[0.03] px-1.5 py-0.5 text-xs dark:bg-white/[0.04]">
                                    <TypeGlyph type={t.type} />
                                    <span className="font-medium text-ink">{t.label}</span>
                                    {t.count != null && <span className="tabular-nums text-ink-muted">{compact(t.count)}</span>}
                                </span>
                            ))}
                        </span>
                    </li>
                ))}
            </ol>
        </div>
    )
}

/** With no flow, how things sit inside one another. */
function Hierarchy({ chains }: { chains: string[][] }) {
    return (
        <div>
            <SectionLabel>How it is organised</SectionLabel>
            <ul className="space-y-1">
                {chains.map((chain) => (
                    <li key={chain.join('>')} className="flex flex-wrap items-center gap-1 text-xs text-ink-secondary">
                        {chain.map((type, i) => <HierarchyStep key={type} type={type} first={i === 0} />)}
                    </li>
                ))}
            </ul>
        </div>
    )
}

/** Type ids as their names: "dataset, schemaField" → "Table, Column". */
function TypeNames({ types }: { types: string[] }) {
    if (types.length === 0) return <>…</>
    return <>{types.map((t, i) => <span key={t}>{i > 0 && ', '}<TypeName type={t} /></span>)}</>
}

function TypeName({ type }: { type: string }) {
    return <>{useEntityTypeLabel(type) ?? type}</>
}

function HierarchyStep({ type, first }: { type: string; first: boolean }) {
    const label = useEntityTypeLabel(type) ?? type
    return (
        <span className="inline-flex items-center gap-1">
            {!first && <span aria-hidden className="text-ink-muted">›</span>}
            <TypeGlyph type={type} />
            <span>{label}</span>
        </span>
    )
}

/** How many have something, of all: the numbers in words, the bar beside them. */
function Meter({ label, count, of, note, atLeast }: { label: string; count: number | null; of: number; note?: string; atLeast?: boolean }) {
    const share = count != null && of > 0 ? count / of : null
    return (
        <li>
            <div className="flex items-baseline justify-between gap-2 text-xs">
                <span className="text-ink-secondary">{label}{note && <span className="text-ink-muted"> · {note}</span>}</span>
                <span className="shrink-0 tabular-nums text-ink">
                    {count == null ? 'not counted' : (
                        <>{atLeast && 'at least '}<span className="font-semibold">{exact(count)}</span> of {exact(of)}{share != null && <span className="text-ink-muted"> ({Math.round(share * 100)}%)</span>}</>
                    )}
                </span>
            </div>
            <span aria-hidden className="mt-1 block h-1.5 overflow-hidden rounded-full bg-black/[0.05] dark:bg-white/[0.07]">
                <span className="block h-full rounded-full bg-accent-lineage" style={{ width: `${(share ?? 0) * 100}%` }} />
            </span>
        </li>
    )
}
