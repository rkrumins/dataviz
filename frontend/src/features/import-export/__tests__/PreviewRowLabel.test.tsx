/**
 * An import preview names an applied relationship by its two ends and its type, as a reader knows
 * it — not by the file's keys; one it couldn't name, and any other row, by the row's own label.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { PreviewRowLabel } from '../PreviewRowLabel'
import type { ImportPreviewRow } from '@/services/importExportApiService'

const row = (over: Partial<ImportPreviewRow>): ImportPreviewRow => ({ rowIndex: 4, kind: 'edge', status: 'new', ...over })

describe('PreviewRowLabel', () => {
  it('a relationship the server named reads as its ends and its type', () => {
    const { container } = render(<PreviewRowLabel row={row({
      label: 'FLOWS_TO urn:acme:orders → urn:acme:refunds', edgeType: 'FLOWS_TO', sourceName: 'orders', targetName: 'refunds',
    })} />)
    expect(container).toHaveTextContent(/orders\s*to\s*refunds\s*Flows to/)
    expect(container).not.toHaveTextContent('urn:acme')
    // The file's own keys stay a hover away.
    expect(container.firstElementChild).toHaveAttribute('title', 'FLOWS_TO urn:acme:orders → urn:acme:refunds')
  })

  it('one it could not name keeps its label; a row with none says where it is', () => {
    render(<PreviewRowLabel row={row({ label: 'FLOWS_TO urn:a → urn:b', sourceName: 'orders' })} />)
    expect(screen.getByText('FLOWS_TO urn:a → urn:b')).toBeInTheDocument()
    render(<PreviewRowLabel row={row({ kind: 'node', label: '' })} />)
    expect(screen.getByText('Row 5')).toBeInTheDocument()
  })
})
