/**
 * ChartBlock — counts by type, container or a property's value, as ranked horizontal bars.
 *
 * Horizontal because the categories are names (schemas, owners, `customer_marts`) that a column
 * chart would have to rotate or cut. One series, so one hue and no legend; each bar's value sits
 * at its end in text ink, and hovering or focusing a bar says its share of the whole. What the
 * twelve largest don't cover is one "Everything else" bar in the neutral mark — it is not a
 * category. The same rows are a table a click away, for screen readers and for copying.
 */
import { useId, useState } from 'react'
import { BarChart3, Check, Copy, Search, Table2 } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { ChartTable } from '@/components/analytics/charts/ChartTable'
import { MARK, useChartTheme } from '@/components/analytics/charts/chartTheme'
import { exact, percent } from '@/lib/formatMetric'
import { cn } from '@/lib/utils'
import type { ChartData } from '../../api/types'
import { useAssistantActions } from '../../lib/useAssistantActions'
import { useCopy } from '../../lib/useCopy'
import { Caveats, CardShell, type Caveat } from './parts'

const BY: Record<ChartData['groupBy'], string> = { type: 'Type', container: 'Where they are', property: 'Value' }

export function ChartBlock({ data }: { data: ChartData }) {
    const theme = useChartTheme()
    const actions = useAssistantActions()
    const [copied, copy] = useCopy()
    const [asTable, setAsTable] = useState(false)
    const [active, setActive] = useState<number | null>(null)
    const listId = useId()

    const rows = [...data.series].sort((a, b) => b.count - a.count)
    const bars = data.other ? [...rows, { key: '__other', label: 'Everything else', count: data.other }] : rows
    const max = Math.max(1, ...bars.map((b) => b.count))
    const whole = data.total || bars.reduce((n, b) => n + b.count, 0)
    const rowName = data.groupBy === 'property' && data.propertyKey ? data.propertyKey : BY[data.groupBy]
    const predicate = data.query?.predicate
    const total = `${exact(data.total)}${data.totalExact ? '' : '+'}`

    const caveats: Caveat[] = [
        data.totalExact
            ? { tone: 'ok', text: 'Counted exactly.' }
            : { tone: 'warning', text: `At least ${exact(data.total)} — the count stopped before it reached the end, so the bars are lower bounds.` },
        ...(data.query ? [{
            tone: 'info' as const,
            text: data.query.scopeMode === 'view' ? 'Counted in this view only.' : 'Counted across the whole data source.',
        }] : []),
    ]

    return (
        <CardShell
            icon={BarChart3}
            title={data.title}
            label={`Chart: ${data.title}`}
            meta={<><span className="font-semibold tabular-nums text-ink">{total}</span> in all</>}
            aside={(
                <Button size="sm" variant="ghost" leftIcon={asTable ? BarChart3 : Table2} aria-pressed={asTable}
                        onClick={() => setAsTable(!asTable)}>
                    {asTable ? 'Chart' : 'Table'}
                </Button>
            )}
            footer={(
                <>
                    {predicate && data.viewId && (
                        <Button size="sm" variant="secondary" leftIcon={Search} onClick={() => actions.openSearch(data.viewId!, predicate)}>
                            Open in Advanced Search
                        </Button>
                    )}
                    <Button size="sm" variant="ghost" leftIcon={copied ? Check : Copy}
                            onClick={() => copy([`${rowName}\tCount`, ...bars.map((b) => `${b.label}\t${b.count}`)].join('\n'))}>
                        {copied ? 'Copied' : 'Copy'}
                    </Button>
                </>
            )}
        >
            {bars.length === 0 ? (
                <p className="text-xs text-ink-muted">Nothing matched.</p>
            ) : asTable ? (
                <ChartTable rowLabel={rowName} rows={bars.map((b) => b.label)} caption={data.title} columns={[
                    { key: 'count', label: 'Count', values: bars.map((b) => b.count) },
                    { key: 'share', label: 'Share', values: bars.map((b) => percent(b.count / whole, 1)) },
                ]} />
            ) : (
                <ul id={listId} aria-label={`${data.title}, by ${rowName.toLowerCase()}`} className="space-y-1">
                    {bars.map((b, i) => {
                        const other = b.key === '__other'
                        return (
                            <li
                                key={b.key || b.label}
                                tabIndex={0}
                                onMouseEnter={() => setActive(i)}
                                onMouseLeave={() => setActive(null)}
                                onFocus={() => setActive(i)}
                                onBlur={() => setActive(null)}
                                aria-label={`${b.label}: ${exact(b.count)}, ${percent(b.count / whole, 1)} of all`}
                                className={cn('rounded-md px-1 py-1 outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                                    active === i && 'bg-black/[0.03] dark:bg-white/[0.04]')}
                            >
                                <div className="flex items-baseline justify-between gap-2 text-xs">
                                    <span className={cn('min-w-0 truncate', other ? 'text-ink-muted' : 'text-ink-secondary')} title={b.label}>
                                        {b.label}
                                    </span>
                                    <span className="shrink-0 tabular-nums text-ink">
                                        {active === i && <span className="mr-1.5 text-ink-muted">{percent(b.count / whole, 1)}</span>}
                                        {exact(b.count)}
                                    </span>
                                </div>
                                <div aria-hidden className="mt-1 h-2">
                                    <div
                                        className="h-full transition-[width] duration-300 motion-reduce:transition-none"
                                        style={{
                                            width: `${Math.max(1, (b.count / max) * 100)}%`,
                                            background: other ? theme.neutralMark : theme.series[0],
                                            borderRadius: `0 ${MARK.barRadius}px ${MARK.barRadius}px 0`,
                                        }}
                                    />
                                </div>
                            </li>
                        )
                    })}
                </ul>
            )}
            <Caveats items={caveats} />
        </CardShell>
    )
}
