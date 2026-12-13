/**
 * How much the assistant is used — questions and tokens per day over 30
 * days — how the answers went (how soon they started and finished, how many
 * failed, which connection answered), and what people thought of them, with
 * the latest answers marked unhelpful and why.
 */
import { useQuery } from '@tanstack/react-query'
import { Gauge, MessageSquareText, ThumbsDown, ThumbsUp } from 'lucide-react'
import { BarSeriesChart } from '@/components/analytics/charts/BarSeriesChart'
import { ChartFrame } from '@/components/analytics/charts/ChartFrame'
import { ChartTable } from '@/components/analytics/charts/ChartTable'
import { StackedShareBar } from '@/components/analytics/charts/StackedShareBar'
import { EmptyState, Skeleton } from '@/components/ui/primitives'
import { DateTime } from '@/components/ui/DateTime'
import { SsoCard } from '@/components/admin/sso/ui/SsoCard'
import { ErrorBanner } from '@/components/admin/sso/tabs/ErrorBanner'
import { percent, shortDate } from '@/lib/formatMetric'
import { aiAdminService, AI_ADMIN_KEYS, type UsageReport } from '@/services/aiAdminService'

export function UsageTab() {
    const usageQ = useQuery({ queryKey: AI_ADMIN_KEYS.usage, queryFn: () => aiAdminService.usage(30) })
    if (usageQ.isLoading) return <div className="space-y-3" aria-label="Loading usage"><Skeleton className="h-56 w-full" /><Skeleton className="h-56 w-full" /></div>
    if (!usageQ.data) return <ErrorBanner message={(usageQ.error as Error | null)?.message ?? 'Usage could not be read.'} />
    const { days, feedback, recentDown, performance, feedbackByDay } = usageQ.data
    const buckets = days.map(d => d.day)
    const rows = buckets.map(b => shortDate(b, true))
    const requests = days.map(d => d.requests)
    const tokens = days.map(d => d.inputTokens + d.outputTokens)
    const nothing = requests.every(v => v === 0)
    const ratedOn = new Map(feedbackByDay.map(f => [f.day, f]))
    const unhelpful = buckets.map(b => ratedOn.get(b)?.down ?? 0)

    return (
        <div className="space-y-5">
            <div className="grid gap-5 lg:grid-cols-2">
                <ChartFrame
                    title="Questions per day"
                    subtitle="Last 30 days, UTC"
                    isEmpty={nothing}
                    emptyLabel="No questions in the last 30 days."
                    table={<ChartTable rowLabel="Day" rows={rows} columns={[{ key: 'q', label: 'Questions', values: requests }]} />}
                >
                    <BarSeriesChart buckets={buckets} values={requests} label="questions" height={180} />
                </ChartFrame>
                <ChartFrame
                    title="Tokens per day"
                    subtitle="Sent and received together, last 30 days, UTC"
                    isEmpty={nothing}
                    emptyLabel="No tokens used in the last 30 days."
                    table={
                        <ChartTable rowLabel="Day" rows={rows} columns={[
                            { key: 'in', label: 'Sent', values: days.map(d => d.inputTokens) },
                            { key: 'out', label: 'Received', values: days.map(d => d.outputTokens) },
                        ]} />
                    }
                >
                    <BarSeriesChart buckets={buckets} values={tokens} label="tokens" slot={2} height={180} />
                </ChartFrame>
            </div>

            <Performance performance={performance} />

            <SsoCard
                icon={MessageSquareText}
                title="What people thought"
                blurb="People rate an answer with a thumb. Unhelpful answers with a comment are where the guide, the vocabulary or the data sharing most often need work."
            >
                <div className="flex items-center gap-6 mb-4">
                    <span className="flex items-center gap-2 text-sm">
                        <ThumbsUp className="w-4 h-4 text-emerald-500" aria-hidden />
                        <span className="font-bold tabular-nums text-ink">{feedback.up.toLocaleString()}</span>
                        <span className="text-xs text-ink-muted">helpful</span>
                    </span>
                    <span className="flex items-center gap-2 text-sm">
                        <ThumbsDown className="w-4 h-4 text-rose-500" aria-hidden />
                        <span className="font-bold tabular-nums text-ink">{feedback.down.toLocaleString()}</span>
                        <span className="text-xs text-ink-muted">not helpful</span>
                    </span>
                </div>
                {unhelpful.some(v => v > 0) && (
                    <ChartFrame
                        title="Answers marked unhelpful per day"
                        subtitle="Last 30 days, UTC, by the day the answer was given"
                        table={
                            <ChartTable rowLabel="Day" rows={rows} columns={[
                                { key: 'up', label: 'Helpful', values: buckets.map(b => ratedOn.get(b)?.up ?? 0) },
                                { key: 'down', label: 'Not helpful', values: unhelpful },
                            ]} />
                        }
                    >
                        <BarSeriesChart buckets={buckets} values={unhelpful} label="unhelpful answers" slot={3} height={140} />
                    </ChartFrame>
                )}
                {recentDown.length === 0 ? (
                    <EmptyState compact icon={ThumbsDown} title="No answers marked unhelpful" />
                ) : (
                    <ul className="divide-y divide-glass-border rounded-xl border border-glass-border" aria-label="Recent unhelpful answers">
                        {recentDown.map(r => (
                            <li key={r.messageId} className="px-4 py-3 text-xs">
                                <div className="flex items-start justify-between gap-3">
                                    <p className="font-semibold text-ink min-w-0">{r.question || 'A question'}</p>
                                    <DateTime at={r.createdAt} className="shrink-0 text-[10px] text-ink-muted" />
                                </div>
                                <p className="mt-1 text-ink-secondary">{r.comment || <span className="text-ink-muted">No comment</span>}</p>
                            </li>
                        ))}
                    </ul>
                )}
            </SsoCard>
        </div>
    )
}

/** 850 ms, 2.4 s, 14 s. */
function seconds(ms: number | null): string {
    if (ms === null) return '—'
    if (ms < 1000) return `${Math.round(ms)} ms`
    return ms < 10_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms / 1000)} s`
}

function Performance({ performance: p }: { performance: UsageReport['performance'] }) {
    const figures: { label: string; value: string; detail: string }[] = [
        { label: 'First words', value: seconds(p.firstWordMs.p50), detail: `typical · ${seconds(p.firstWordMs.p95)} for the slowest 1 in 20` },
        { label: 'Whole answer', value: seconds(p.totalMs.p50), detail: `typical · ${seconds(p.totalMs.p95)} for the slowest 1 in 20` },
        { label: 'Failed', value: percent(p.errorRate, 1), detail: 'errors and answers cut off' },
        { label: 'Stopped', value: percent(p.stoppedRate, 1), detail: 'by the person asking' },
        { label: 'From the prompt cache', value: percent(p.cachedInputShare, 0), detail: 'of the tokens sent' },
    ]
    return (
        <SsoCard
            icon={Gauge}
            title="How answers went"
            blurb="Last 30 days. Time to first words is what people feel; a high failure share or answers from the fallback connection mean the chat connection needs a look."
        >
            {p.answers === 0 ? (
                <EmptyState compact icon={Gauge} title="No answers in the last 30 days" />
            ) : (
                <div className="space-y-5">
                    <dl className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
                        {figures.map(f => (
                            <div key={f.label} className="min-w-0">
                                <dt className="text-xs text-ink-muted">{f.label}</dt>
                                <dd className="text-xl font-bold tabular-nums text-ink">{f.value}</dd>
                                <dd className="text-[11px] text-ink-muted">{f.detail}</dd>
                            </div>
                        ))}
                    </dl>
                    {p.byConnection.length > 0 && (
                        <div>
                            <h4 className="mb-2 text-xs font-semibold text-ink-secondary">
                                Answered by <span className="font-normal text-ink-muted">· {p.answers.toLocaleString()} answers</span>
                            </h4>
                            <StackedShareBar slices={p.byConnection.map(c => ({ key: c.name, count: c.answers }))} labelOf={k => k} />
                        </div>
                    )}
                </div>
            )}
        </SsoCard>
    )
}
