/**
 * DerivationCard — "how is X calculated?": its recorded formula and definition, then the chains
 * from its sources to it, each step with the logic it records. When it has no flow of its own (a
 * measure kept on a dashboard), the chain is of what shows it, and the card says so. When nothing
 * records how it is calculated, the card says that too, and still shows what it is built from.
 */
import { useState } from 'react'
import { ArrowDown, Calculator, GitBranch, MoreVertical, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { useEntityTypeLabel } from '@/hooks/useEntityVisual'
import type { DerivationData, DerivationStep, PropertyValue } from '../../api/types'
import { useAssistantActions, useMountedCanvasViewId } from '../../lib/useAssistantActions'
import { Caveats, CardShell, EntityChip, SectionLabel } from './parts'

export function DerivationCard({ data }: { data: DerivationData }) {
    const actions = useAssistantActions()
    const mounted = useMountedCanvasViewId()
    const typeLabel = useEntityTypeLabel(data.target.type) ?? data.target.type
    const [all, setAll] = useState(false)
    const paths = all ? data.paths : data.paths.slice(0, 1)
    const onPath = data.paths[0]?.steps.flatMap((s) => ('entity' in s ? [s.entity.urn] : [])) ?? []

    return (
        <CardShell
            icon={Calculator}
            tone="violet"
            title={`How ${data.target.name} is calculated`}
            meta={<>{typeLabel}{data.shownOn && <> · shown on {data.shownOn.name}</>}</>}
            footer={data.viewId ? (
                <>
                    <Button size="sm" variant="primary" leftIcon={GitBranch}
                            onClick={() => actions.openTrace({ viewId: data.viewId!, urn: data.trace.urn, direction: 'upstream', depth: data.trace.depth })}>
                        Open the trace
                    </Button>
                    {onPath.length > 0 && (
                        <Button size="sm" variant="secondary" leftIcon={Sparkles}
                                onClick={() => actions.highlight(data.viewId!, onPath, `how ${data.target.name} is calculated`)}>
                            {mounted === data.viewId ? 'Highlight the path' : 'Show the path'}
                        </Button>
                    )}
                </>
            ) : undefined}
        >
            {data.formula.length > 0 && (
                <div>
                    <SectionLabel>Recorded calculation</SectionLabel>
                    <Logic rows={data.formula} />
                </div>
            )}

            {data.definition.length > 0 && (
                <div>
                    <SectionLabel>Definition</SectionLabel>
                    <ul className="space-y-1.5">
                        {data.definition.map((d) => (
                            <li key={d.entity.urn} className="rounded-lg border border-glass-border px-2.5 py-1.5">
                                <EntityChip entity={d.entity} viewId={data.viewId} />
                                {d.description && <p className="mt-1 text-xs leading-relaxed text-ink-secondary">{d.description}</p>}
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {data.paths.length > 0 && (
                <div>
                    <SectionLabel aside={data.paths.length > 1 ? (
                        <button type="button" onClick={() => setAll(!all)} aria-expanded={all}
                                className="text-xs font-medium text-accent-lineage hover:underline">
                            {all ? 'Show one path' : `Show all ${data.paths.length} paths`}
                        </button>
                    ) : undefined}>
                        {data.shownOn ? `How ${data.shownOn.name} is built` : 'How it is built'}
                    </SectionLabel>
                    <div className="space-y-3">
                        {paths.map((p, i) => (
                            <ol key={i} aria-label={`Path ${i + 1}, from its source`} className="space-y-0.5">
                                {p.steps.map((s, j) => 'gap' in s
                                    ? <Gap key={j} n={s.gap} />
                                    : <Step key={j} step={s} first={j === 0} viewId={data.viewId} />)}
                            </ol>
                        ))}
                    </div>
                </div>
            )}

            <Caveats items={data.notes.length
                ? data.notes.map((text) => ({ tone: data.hasLogic ? 'info' as const : 'warning' as const, text }))
                : [{ tone: 'ok', text: 'Each step is read from what the graph records.' }]} />
        </CardShell>
    )
}

function Step({ step, first, viewId }: { step: DerivationStep; first: boolean; viewId?: string }) {
    return (
        <li>
            {!first && (
                <div className="flex items-center gap-1.5 py-0.5 pl-2 text-2xs text-ink-muted">
                    <ArrowDown className="h-3 w-3 text-accent-lineage" aria-hidden />
                    <span>{step.via?.type ?? 'feeds'}</span>
                    {step.via?.detail && <code className="truncate font-mono text-ink-secondary">{step.via.detail}</code>}
                </div>
            )}
            <div className="rounded-lg border border-glass-border px-2.5 py-1.5">
                <EntityChip entity={step.entity} viewId={viewId} />
                {step.description && <p className="mt-1 text-xs text-ink-secondary">{step.description}</p>}
                {step.logic.length > 0 && <div className="mt-1.5"><Logic rows={step.logic} /></div>}
            </div>
        </li>
    )
}

function Gap({ n }: { n: number }) {
    return (
        <li className="flex items-center gap-1.5 py-1 pl-2 text-xs text-ink-muted">
            <MoreVertical className="h-3 w-3" aria-hidden />
            {n} more {n === 1 ? 'step' : 'steps'}
        </li>
    )
}

function Logic({ rows }: { rows: PropertyValue[] }) {
    return (
        <dl className="space-y-1">
            {rows.map((r) => (
                <div key={r.key}>
                    <dt className="text-2xs text-ink-muted">{r.label ?? r.key}</dt>
                    <dd>
                        <code className="block whitespace-pre-wrap break-words rounded-md bg-black/[0.04] px-2 py-1 font-mono text-[11px] leading-relaxed text-ink dark:bg-white/[0.06]">
                            {r.value}
                        </code>
                    </dd>
                </div>
            ))}
        </dl>
    )
}
