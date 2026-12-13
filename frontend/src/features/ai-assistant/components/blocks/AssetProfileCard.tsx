/**
 * AssetProfileCard — "tell me about X" and "can I trust X?": what it means, who owns it, where it
 * comes from and what uses it, what checks it, when it runs, and the facts it records. Trust is
 * never one score: each signal is said in words with its evidence, and what is missing is listed.
 */
import { useMemo, useState, type ReactNode } from 'react'
import { BadgeCheck, CircleCheck, CircleHelp, CircleMinus, CircleX, GitBranch, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { useEntityTypeLabel } from '@/hooks/useEntityVisual'
import { exact } from '@/lib/formatMetric'
import { cn } from '@/lib/utils'
import type { LinkedEntity, ProfileCheck, ProfileData, SignalState } from '../../api/types'
import { useAssistantActions, useMountedCanvasViewId } from '../../lib/useAssistantActions'
import { Caveats, CardShell, EntityChip, EntityList, SectionLabel, TypeGlyph } from './parts'

const STATE = {
    yes: { icon: CircleCheck, word: 'Yes', tone: 'text-emerald-600 dark:text-emerald-400' },
    partly: { icon: CircleMinus, word: 'Partly', tone: 'text-amber-600 dark:text-amber-400' },
    no: { icon: CircleX, word: 'No', tone: 'text-rose-600 dark:text-rose-400' },
    unknown: { icon: CircleHelp, word: 'Unknown', tone: 'text-ink-muted' },
} as const satisfies Record<SignalState, unknown>

const VIA = { on: '', parent: 'on what holds it', inside: 'on what it holds' } as const

export function AssetProfileCard({ data }: { data: ProfileData }) {
    const actions = useAssistantActions()
    const mounted = useMountedCanvasViewId()
    const typeLabel = useEntityTypeLabel(data.target.type) ?? data.target.type
    const where = data.target.path?.length ? data.target.path.join(' › ') : null
    const certified = data.signals.some((s) => s.key === 'certified' && s.state === 'yes')
    const definitions = data.definitions ?? []
    const belongsToValues = data.belongsToValues ?? []
    const related = [...(data.upstream?.items ?? []), ...(data.downstream?.items ?? [])].map((e) => e.urn)
    const type = data.target.type
    const Glyph = useMemo(() => ({ className }: { className?: string }) => <TypeGlyph type={type} className={className} />, [type])

    return (
        <CardShell
            icon={Glyph}
            title={data.target.name}
            label={`${data.target.name}, ${typeLabel}`}
            meta={<>{typeLabel}{where && <> in {where}</>}</>}
            aside={certified ? (
                <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-2xs font-semibold text-emerald-700 dark:text-emerald-300">
                    <BadgeCheck className="h-3 w-3" aria-hidden />Certified
                </span>
            ) : undefined}
            footer={data.viewId ? (
                <>
                    {data.trace && (
                        <Button size="sm" variant="primary" leftIcon={GitBranch}
                                onClick={() => actions.openTrace({ viewId: data.viewId!, urn: data.trace!.urn, direction: 'downstream', depth: 6 })}>
                            Open the trace
                        </Button>
                    )}
                    <Button size="sm" variant="secondary" leftIcon={Sparkles}
                            onClick={() => actions.highlight(data.viewId!, [data.target.urn, ...related], `${data.target.name} and its flow`)}>
                        {mounted === data.viewId ? 'Highlight on the canvas' : 'Show it in its view'}
                    </Button>
                </>
            ) : undefined}
        >
            {data.description && <p className="text-sm leading-relaxed text-ink">{data.description}</p>}

            {data.signals.length > 0 && (
                <div>
                    <SectionLabel>Can it be trusted</SectionLabel>
                    <ul className="divide-y divide-glass-border/60 rounded-lg border border-glass-border">
                        {data.signals.map((s) => {
                            const st = STATE[s.state] ?? STATE.unknown
                            return (
                                <li key={s.key} className="flex items-start gap-2 px-2.5 py-1.5">
                                    <st.icon className={cn('mt-0.5 h-3.5 w-3.5 shrink-0', st.tone)} aria-hidden />
                                    <span className="min-w-0 flex-1 text-xs">
                                        <span className="font-medium text-ink">{s.label}</span>
                                        <span className={cn('ml-1.5 font-semibold', st.tone)}>{st.word}</span>
                                        {s.evidence && <span className="block text-ink-muted">{s.evidence}</span>}
                                    </span>
                                </li>
                            )
                        })}
                    </ul>
                </div>
            )}

            {(data.meaning.length > 0 || definitions.length > 0 || data.belongsTo.length > 0
                || belongsToValues.length > 0 || data.tags.length > 0) && (
                <div>
                    <SectionLabel>What it means</SectionLabel>
                    <div className="space-y-1.5">
                        {definitions.map((d) => (
                            <div key={d.key} className="rounded-lg border border-glass-border px-2.5 py-1.5">
                                <p className="text-xs text-ink-muted">{d.label ?? d.key}</p>
                                <p className="mt-0.5 text-xs leading-relaxed text-ink-secondary">{d.value}</p>
                            </div>
                        ))}
                        {data.meaning.map((m) => <Linked key={m.entity.urn} link={m} viewId={data.viewId} />)}
                        {(data.belongsTo.length > 0 || belongsToValues.length > 0) && (
                            <Row label="Belongs to">
                                {data.belongsTo.map((b) => <EntityChip key={b.entity.urn} entity={b.entity} viewId={data.viewId} />)}
                                {belongsToValues.map((b) => (
                                    <span key={b.key} title={b.on ? `${b.label ?? b.key}, on ${b.on}` : (b.label ?? b.key)}
                                          className="rounded-md bg-black/[0.04] px-1.5 py-0.5 text-xs text-ink-secondary dark:bg-white/[0.06]">
                                        {b.value}<span className="text-ink-muted"> · {b.label ?? b.key}{b.on && `, on ${b.on}`}</span>
                                    </span>
                                ))}
                            </Row>
                        )}
                        {data.tags.length > 0 && (
                            <Row label="Tags">
                                {data.tags.map((t) => (
                                    <span key={t} className="rounded-md bg-black/[0.04] px-1.5 py-0.5 text-xs text-ink-secondary dark:bg-white/[0.06]">{t}</span>
                                ))}
                            </Row>
                        )}
                    </div>
                </div>
            )}

            {data.owners.length > 0 && (
                <div>
                    <SectionLabel>Who owns it</SectionLabel>
                    <ul className="space-y-0.5 text-xs text-ink-secondary">
                        {data.owners.map((o) => (
                            <li key={`${o.owner}:${o.on ?? ''}`}>
                                <span className="font-medium text-ink">{o.owner}</span>
                                <span className="text-ink-muted"> · {o.label ?? o.property ?? o.relationship ?? 'owner'}{o.on && `, on ${o.on}`}</span>
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {data.upstream && data.upstream.total > 0 && (
                <div>
                    <SectionLabel aside={<Count n={data.upstream.total} exact={data.upstream.exact} />}>Where it comes from</SectionLabel>
                    <EntityList items={data.upstream.items} viewId={data.viewId} />
                </div>
            )}
            {data.downstream && data.downstream.total > 0 && (
                <div>
                    <SectionLabel aside={<Count n={data.downstream.total} exact={data.downstream.exact} />}>What uses it</SectionLabel>
                    <EntityList items={data.downstream.items} viewId={data.viewId} />
                </div>
            )}

            {(data.checks.onIt.length > 0 || data.checks.upstream > 0) && (
                <div>
                    <SectionLabel>What checks it</SectionLabel>
                    <ul className="space-y-1">
                        {data.checks.onIt.map((c) => <Check key={c.entity.urn} check={c} viewId={data.viewId} />)}
                        {data.checks.upstreamItems.map((c) => <Check key={c.entity.urn} check={c} viewId={data.viewId} upstream />)}
                    </ul>
                    {data.checks.upstream > data.checks.upstreamItems.length && (
                        <p className="mt-1 text-xs text-ink-muted">and {exact(data.checks.upstream - data.checks.upstreamItems.length)} more on what feeds it</p>
                    )}
                </div>
            )}

            {data.timing.length > 0 && (
                <div>
                    <SectionLabel>When it runs</SectionLabel>
                    <ul className="space-y-1 text-xs text-ink-secondary">
                        {data.timing.map((t, i) => (
                            <li key={i} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
                                {t.entity && <EntityChip entity={t.entity} viewId={data.viewId} />}
                                <span className="text-ink-muted">{t.label ?? t.key}</span>
                                <span className="font-medium text-ink">{t.human || t.value}</span>
                                {t.human && <code className="font-mono text-2xs text-ink-muted">{t.value}</code>}
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {(data.facts.length > 0 || data.properties.length > 0) && <Facts facts={data.facts} properties={data.properties} />}

            {(data.referencedBy.length > 0 || data.links.length > 0) && (
                <div>
                    <SectionLabel>Also linked</SectionLabel>
                    <div className="space-y-1.5">
                        {data.referencedBy.length > 0 && (
                            <Row label="Points here">
                                {data.referencedBy.map((r) => (
                                    <EntityChip key={`${r.relationship}:${r.entity.urn}`} entity={r.entity} viewId={data.viewId}
                                                trailing={<span className="text-ink-muted">· {r.relationship}</span>} />
                                ))}
                            </Row>
                        )}
                        {data.links.length > 0 && (
                            <Row label="Links to">
                                {data.links.map((r) => (
                                    <EntityChip key={`${r.relationship}:${r.entity.urn}`} entity={r.entity} viewId={data.viewId}
                                                trailing={<span className="text-ink-muted">· {r.relationship}</span>} />
                                ))}
                            </Row>
                        )}
                    </div>
                </div>
            )}

            <Caveats label="What's missing" items={data.missing.map((text) => ({ tone: 'warning' as const, text }))} />
        </CardShell>
    )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
    return (
        <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-xs text-ink-muted">{label}</span>
            {children}
        </div>
    )
}

function Count({ n, exact: isExact }: { n: number; exact: boolean }) {
    return <span className="text-xs tabular-nums text-ink-muted">{exact(n)}{isExact ? '' : '+'} in all</span>
}

/** A definition or other meaning link, with its description and where it is attached. */
function Linked({ link, viewId }: { link: LinkedEntity; viewId?: string }) {
    const where = link.via ? VIA[link.via] : ''
    return (
        <div className="rounded-lg border border-glass-border px-2.5 py-1.5">
            <div className="flex flex-wrap items-center gap-1.5">
                <EntityChip entity={link.entity} viewId={viewId} />
                <span className="text-xs text-ink-muted">{link.relationship}{where && `, ${where}`}</span>
            </div>
            {link.description && <p className="mt-1 text-xs leading-relaxed text-ink-secondary">{link.description}</p>}
        </div>
    )
}

function Check({ check, viewId, upstream }: { check: ProfileCheck; viewId?: string; upstream?: boolean }) {
    return (
        <li className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs">
            <EntityChip entity={check.entity} viewId={viewId} />
            {check.detail && <span className="text-ink-secondary">{check.detail}</span>}
            {upstream && <span className="text-ink-muted">· on what feeds it</span>}
        </li>
    )
}

/** What it records: business facts first, the rest folded. */
function Facts({ facts, properties }: { facts: ProfileData['facts']; properties: ProfileData['properties'] }) {
    const [open, setOpen] = useState(false)
    return (
        <div>
            <SectionLabel aside={properties.length > 0 ? (
                <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
                        className="text-xs font-medium text-accent-lineage hover:underline">
                    {open ? 'Fewer details' : `All ${exact(facts.length + properties.length)} details`}
                </button>
            ) : undefined}>What it records</SectionLabel>
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-xs">
                {[...facts, ...(open ? properties : [])].map((f) => (
                    <div key={f.key} className="contents">
                        <dt className="text-ink-muted">{f.label ?? f.key}</dt>
                        <dd className="break-words text-ink">{f.value}</dd>
                    </div>
                ))}
            </dl>
        </div>
    )
}
