/**
 * What an import's preview calls a row: a relationship by its two ends and its type, as the import
 * left them (the server names them from the draft); anything else, or a relationship it couldn't
 * name, by the row's own label.
 */
import { ArrowRight } from 'lucide-react'
import { RelationshipIcon, RelationshipTypeChip } from '@/components/panels/shell/RelationshipEnds'
import type { ImportPreviewRow } from '@/services/importExportApiService'

export function PreviewRowLabel({ row }: { row: ImportPreviewRow }) {
  if (row.kind === 'edge' && row.sourceName && row.targetName) {
    return (
      <span className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-ink" title={row.label || undefined}>
        <RelationshipIcon type={row.edgeType} />
        <span className="truncate">{row.sourceName}</span>
        <ArrowRight aria-hidden className="w-3 h-3 shrink-0 text-ink-muted" />
        <span className="sr-only"> to </span>
        <span className="truncate">{row.targetName}</span>
        {row.edgeType && <RelationshipTypeChip type={row.edgeType} />}
      </span>
    )
  }
  return <span className="text-xs font-medium text-ink truncate">{row.label || `Row ${row.rowIndex + 1}`}</span>
}
