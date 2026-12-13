/** How an impact watch is spoken of: the question that shows it again, and what changed. */
import { exact } from '@/lib/formatMetric'
import type { ImpactWatch } from '../api/types'

/** What changed, in a few words: "new: X, Y · gone: Z · 14 → 15 in all". */
export function changeWords(w: ImpactWatch): string {
    const c = w.changes
    if (!c) return 'Changed since you looked'
    const parts: string[] = []
    const names = (xs: Array<{ name: string }>) => xs.slice(0, 2).map((x) => x.name).join(', ') + (xs.length > 2 ? ` and ${xs.length - 2} more` : '')
    if (c.added.length) parts.push(`new: ${names(c.added)}`)
    if (c.removed.length) parts.push(`gone: ${names(c.removed)}`)
    if (c.totalBefore != null && c.totalAfter != null && c.totalBefore !== c.totalAfter) {
        parts.push(`${exact(c.totalBefore)} → ${exact(c.totalAfter)} in all`)
    }
    return parts.length ? parts.join(' · ') : 'Changed since you looked'
}

/** The question that shows a watch's lineage again. */
export const watchQuestion = (w: ImpactWatch) =>
    w.direction === 'upstream' ? `Where does ${w.name} come from?` : `What depends on ${w.name}?`
