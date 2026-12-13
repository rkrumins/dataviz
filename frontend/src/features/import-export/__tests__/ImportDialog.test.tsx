/**
 * ImportDialog pins:
 *   - a file larger than one import can take is refused before any upload, saying how to split it:
 *     10 GB for a file read a row at a time, 100 MB for a JSON or Excel file (read whole);
 *   - while the file uploads, the dialog says how much of it is up;
 *   - an import job that failed or was cancelled on the server ends as a failure that says why,
 *     never as a finished import;
 *   - an import queued for the server's workers says it is waiting, and how many are ahead of it;
 *   - a running import says how far it has got, and that it resumed when a server took it over;
 *   - while the file uploads the dialog stays open, saying closing would stop the upload; once it
 *     is up the dialog may close, which stops following the import (it carries on on the server);
 *   - opened on a draft an import is running into, it shows that import instead of the form; on
 *     Published, it lists those running into the graph, each to follow; opened on one (from the
 *     imports tray), it follows it to its end and offers no other import; one followed to a good
 *     end is reported as imported;
 *   - the preview says why a row was refused, and shows a note on a row that applied;
 *   - it matches existing items by the graph's default (sending none: the server applies it) unless
 *     you choose another; a property must be named, and one no import matched by yet says it is
 *     indexed first; a fork whose parent's default is a property says it matches by Entity ID;
 *     choosing the chosen one again changes nothing, so a default of a property, then the urn,
 *     still finds rows without the property by their urn;
 *   - a replace the replace guard refused, or one stopped because its first rows found almost
 *     nothing, can be replaced anyway, into the draft its rows are on;
 *   - rows a property alone refused that their urn would find are offered "Find them by their urn",
 *     whether the import was held or completed, which imports again into its draft;
 *   - a replace that deletes only what holds its property says so, before and after;
 *   - before it runs, it says what the import will do (from a dry run, a moment after the last
 *     change), asking again with each option, and reading as loading, never as the last answer,
 *     until the new one comes; a file past what a dry run reads says it is too large to preview,
 *     without asking; a failed check says why and can be tried again.
 */
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Job } from '@/services/importExportApiService'

vi.mock('@/services/importExportApiService', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/services/importExportApiService')>(),
  importInParts: vi.fn(),
  getImport: vi.fn(),
  getImportSettings: vi.fn(),
  getImportPreview: vi.fn(),
  listRunningImports: vi.fn(),
  pollJob: vi.fn(),
  triggerBrowserDownload: vi.fn(),
  validateImport: vi.fn(),
}))

import {
  getImportPreview, getImportSettings, importInParts, listRunningImports, pollJob, triggerBrowserDownload,
  validateImport, type ImportForecast, type ImportSettings, type RunningImport,
} from '@/services/importExportApiService'
import { followImports, useBackgroundImports } from '../backgroundImports'
import { ImportDialog } from '../ImportDialog'

let unmount = () => {}

function open() {
  const view = render(<ImportDialog wsId="ws1" graphId="g1" onClose={() => {}} />)
  unmount = view.unmount
  return view.container.querySelector('input[type="file"]') as HTMLInputElement
}

function file(name: string, size: number, content = 'kind,urn\n'): File {
  const f = new File([content], name, { type: name.endsWith('.json') ? 'application/json' : 'text/csv' })
  Object.defineProperty(f, 'size', { value: size })
  return f
}

const values = { identifier: 'urn', replaceMinLive: 1000, replaceDeleteFraction: 0.5,
  replaceCreateFraction: 0.5, replaceMinMatchFraction: 0.05 }

const unchanged: ImportForecast = { summary: { new: 0, updated: 0, unchanged: 1, deleted: 0, invalid: 0 } }

beforeEach(() => {
  vi.mocked(validateImport).mockReset().mockResolvedValue(unchanged)
  vi.mocked(importInParts).mockReset()
  vi.mocked(pollJob).mockReset()
  vi.mocked(listRunningImports).mockReset().mockResolvedValue([])
  vi.mocked(getImportSettings).mockReset().mockResolvedValue({
    dataSourceId: 'ds1', overrides: { ...values, replaceMinLive: null, replaceDeleteFraction: null,
      replaceCreateFraction: null, replaceMinMatchFraction: null },
    platform: { ...values, identifier: 'entity_id' }, effective: { ...values, sources: {} },
    replaceGuard: true, followsParent: false, maxMatchingProperties: 10,
    matchingProperties: [{ name: 'external_id', status: 'ready', seq: 4, current: true, createdAt: 't' }],
  } as unknown as ImportSettings)
})

describe('ImportDialog', () => {
  it('downloads the starter template as Excel, or as CSV or NDJSON', async () => {
    open()
    await userEvent.click(screen.getByRole('button', { name: /Download a starter template/ }))
    await userEvent.click(screen.getByRole('button', { name: 'CSV' }))
    await userEvent.click(screen.getByRole('button', { name: 'NDJSON' }))
    expect(vi.mocked(triggerBrowserDownload).mock.calls).toEqual([
      [expect.stringMatching(/\/graphs\/g1\/imports\/template\?format=xlsx$/), 'import-template.xlsx'],
      [expect.stringMatching(/format=csv$/), 'import-template.csv'],
      [expect.stringMatching(/format=ndjson$/), 'import-template.ndjson'],
    ])
  })

  it('refuses a file over the upload limit before sending it', async () => {
    await userEvent.upload(open(), file('graph.csv', 10.5 * 1024 ** 3))

    expect(await screen.findByText(/This file is 10\.5 GB, and one import can be at most 10\.0 GB/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Import$/ })).toBeDisabled()
    expect(importInParts).not.toHaveBeenCalled()
  })

  it('takes a multi-GB CSV, but refuses a JSON file it would have to read whole', async () => {
    await userEvent.upload(open(), file('graph.csv', 4.2 * 1024 ** 3))
    expect(await screen.findByRole('button', { name: /^Import$/ })).toBeEnabled()

    await userEvent.upload(open(), file('graph.json', 150 * 1024 ** 2, '[{"kind":"node"}]'))
    expect(await screen.findByText(/A JSON file is read whole, so one import of it can be at most 100\.0 MB/))
      .toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /^Import$/ }).at(-1)).toBeDisabled()
  })

  it('says how much of the file is up while it uploads', async () => {
    vi.mocked(importInParts).mockImplementation(async (_ws, _g, _file, opts) => {
      opts?.onProgress?.(512 * 1024, 2 * 1024 * 1024)
      return new Promise(() => {})   // still uploading
    })
    await userEvent.upload(open(), file('graph.csv', 2 * 1024 * 1024))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText('Uploading… 512.0 KB of 2.0 MB')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '25')
  })

  it.each([
    ['failed', 'The job stopped before it finished. Start it again.', /The job stopped before it finished/],
    ['cancelled', null, /The import was cancelled/],
  ] as const)('ends a %s job as a failure that says why', async (status, message, shown) => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'running' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status, errorMessage: message } as Job)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText(shown)).toBeInTheDocument()
    expect(screen.queryByText('Import another')).not.toBeInTheDocument()
  })

  it('says when the import waits its turn, and how many are ahead of it', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockImplementation(async (_fetcher, opts) => {
      opts?.onTick?.({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'pending', queuedAhead: 2 } as Job)
      return new Promise<Job>(() => {})   // still waiting
    })
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText('Waiting to start…')).toBeInTheDocument()
    expect(screen.getByText('2 jobs are ahead of it.')).toBeInTheDocument()
  })

  it('says how far a running import has got, and that it resumed; closed, it stops following it', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockImplementation(async (_fetcher, opts) => {
      opts?.onTick?.({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'running', phase: 'nodes',
        processed: 4000, total: 10000, attempt: 2 } as Job)
      return new Promise<Job>(() => {})   // still running
    })
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText('Applying the changes… 4,000 of 10,000 rows')).toBeInTheDocument()
    expect(screen.getByText('Resumed where it left off (attempt 2).')).toBeInTheDocument()
    // Its file is up: it runs on the server without the dialog, which may close, and says so.
    expect(screen.getByText(/You can close this\. The import carries on on the server/)).toBeInTheDocument()
    for (const close of screen.getAllByRole('button', { name: 'Close' })) expect(close).toBeEnabled()
    const signal = vi.mocked(pollJob).mock.calls[0][1]!.signal!
    unmount()
    await waitFor(() => expect(signal.aborted).toBe(true))
  })

  it('says the staged changes show on the canvas once it closes, not that they already do', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      summary: { new: 3, updated: 1, deleted: 0, invalid: 0 } } as Job)
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [] } as never)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText('4 changes ready to review')).toBeInTheDocument()
    expect(screen.queryByText(/already visible/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Matched existing items by/)).not.toBeInTheDocument()   // an older server
    expect(screen.getByText(/when this closes/i)).toBeInTheDocument()
  })

  it('says which items moved to another parent, the duplicate relationships a replace deletes, and the rows that waited', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      reconcileMode: 'replace', summary: { new: 0, updated: 3, unchanged: 5, deleted: 2, invalid: 1,
        moved: 3, linksRemoved: 4, parallelCopies: 2, heldBack: 2, landedOnRetry: 1 } } as Job)
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [] } as never)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText(
      '3 items were moved under the parent your file gives them, and 4 links to another parent removed.')).toBeInTheDocument()
    expect(screen.getByText(
      '2 duplicate relationships, with the same ends and type as one your file matched, are among those deleted.')).toBeInTheDocument()
    expect(screen.getByText('2 containment rows waited for the rest of the file: on their own they would have closed '
      + 'a loop or given an item a second parent. 1 of them applied then.')).toBeInTheDocument()
  })

  it('says an add or update leaves the duplicate relationships it didn’t match, and says nothing of moves it didn’t make', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      reconcileMode: 'upsert', summary: { new: 1, updated: 0, unchanged: 5, deleted: 0, invalid: 0,
        parallelCopies: 1 } } as Job)
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [] } as never)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText(
      '1 duplicate relationship, with the same ends and type as one your file matched, was left as it was.')).toBeInTheDocument()
    expect(screen.queryByText(/moved under the parent/)).not.toBeInTheDocument()
    expect(screen.queryByText(/waited for the rest of the file/)).not.toBeInTheDocument()
  })

  it('says why a row was refused, and shows a note on a row that applied', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      identifier: 'prop.external_id', summary: { new: 0, updated: 1, deleted: 0, invalid: 1 } } as Job)
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [
      { rowIndex: 0, kind: 'node', status: 'updated', label: 'orders',
        reasons: ["urn 'urn:li:renamed' isn't stored: an import never changes a node's urn"] },
      { rowIndex: 1, kind: 'node', status: 'invalid', label: 'revenue',
        reasons: ['changed since you exported it: description'] },
    ] } as never)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText(/urn 'urn:li:renamed' isn't stored/)).toBeInTheDocument()
    expect(screen.getByText('changed since you exported it: description')).toBeInTheDocument()
    expect(screen.getByText(/Matched existing items by Property external_id/)).toBeInTheDocument()
  })

  it('matches existing items by the graph’s default unless you choose another', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    const urn = await screen.findByRole('radio', { name: /URN · default/ })
    expect(urn).toHaveAttribute('aria-checked', 'true')
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(vi.mocked(importInParts).mock.calls[0][3]).toMatchObject({ identifier: undefined, allowMassDelete: false })
  })

  it('on a fork whose parent matches by a property, matches by Entity ID and says why', async () => {
    const base = await vi.mocked(getImportSettings)('ws1', 'g1')
    vi.mocked(getImportSettings).mockResolvedValue({
      ...base, followsParent: true, overrides: { ...base.overrides, identifier: 'prop.external_id' },
      effective: { ...values, identifier: 'entity_id', sources: { identifier: 'fork' } },
    } as unknown as ImportSettings)
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    expect(await screen.findByRole('radio', { name: /Entity ID · default/ })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByText(/its parent’s default is a property, and a fork can’t match by one yet/))
      .toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(vi.mocked(importInParts).mock.calls[0][3]).toMatchObject({ identifier: undefined })
  })

  it('keeps a default of a property, then the urn, whole when “A property” is chosen again', async () => {
    const base = await vi.mocked(getImportSettings)('ws1', 'g1')
    vi.mocked(getImportSettings).mockResolvedValue({
      ...base, effective: { ...values, identifier: 'prop.external_id,urn', sources: {} },
    } as unknown as ImportSettings)
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    const prop = await screen.findByRole('radio', { name: /A property · default/ })
    const byUrn = screen.getByRole('checkbox', { name: /Rows without it: find them by their urn/ })
    expect(byUrn).toBeChecked()
    await userEvent.click(prop)
    expect(byUrn).toBeChecked()
    expect(screen.getByLabelText('Property name')).toHaveValue('external_id')
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    // Nothing else chosen: the graph's default, prop.external_id,urn, applies.
    expect(vi.mocked(importInParts).mock.calls[0][3]).toMatchObject({ identifier: undefined })
  })

  it('matches by a property once it is named, and says one no import matched by yet is indexed first', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(await screen.findByRole('radio', { name: /A property/ }))
    expect(screen.getByText('Name the property its rows are matched by.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Import$/ })).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Property name'), 'sap_id')
    expect(screen.getByText(/No import has matched by sap_id yet: this one indexes it first/)).toBeInTheDocument()
    await userEvent.clear(screen.getByLabelText('Property name'))
    await userEvent.type(screen.getByLabelText('Property name'), 'external_id')
    expect(screen.queryByText(/No import has matched by/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(vi.mocked(importInParts).mock.calls[0][3]).toMatchObject({ identifier: 'prop.external_id' })
  })

  it('finds rows without the property by their urn, and replaces only what holds it, when asked', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(await screen.findByRole('button', { name: /Replace \(authoritative\)/ }))
    await userEvent.click(screen.getByRole('radio', { name: /A property/ }))
    await userEvent.type(screen.getByLabelText('Property name'), 'external_id')
    await userEvent.click(screen.getByRole('checkbox', { name: /Rows without it: find them by their urn/ }))
    await userEvent.click(screen.getByRole('checkbox', { name: /Delete only items that have this property/ }))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(vi.mocked(importInParts).mock.calls[0][3]).toMatchObject({
      identifier: 'prop.external_id,urn', reconcileMode: 'replace', replaceScope: 'keyed' })
  })

  it('says a replace that deletes only what holds its property leaves the rest alone, before and after', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      branchId: 'br1', identifier: 'prop.external_id', summary: { new: 0, updated: 0, unchanged: 8, deleted: 2,
        invalid: 0, replaceGuard: { state: 'passed', live: 10, deletes: 2, creates: 0, scope: 'keyed',
          limits: { minLive: 1000, deleteFraction: 0.5, createFraction: 0.5 },
          sources: { minLive: 'platform', deleteFraction: 'platform', createFraction: 'platform' } } } } as Job)
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [] } as never)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(await screen.findByRole('button', { name: /Replace \(authoritative\)/ }))
    expect(screen.getByText(/items missing from it are deleted/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('radio', { name: /A property/ }))
    await userEvent.click(screen.getByRole('checkbox', { name: /Delete only items that have this property/ }))
    expect(screen.getByText(/Removes the items that have this property and aren't in your file/)).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Property name'), 'external_id')
    expect(screen.getByText("Removes the items that have external_id and aren't in your file; items without it are left alone."))
      .toBeInTheDocument()
    expect(screen.queryByText(/items missing from it are deleted/)).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText(/Replace removes the items that have external_id and aren't in your file; items without it are left alone\./))
      .toBeInTheDocument()
    expect(screen.queryByText(/Replace removes items not in your file/)).not.toBeInTheDocument()
  })

  it('replaces anyway, into the draft its rows are on, once the replace guard refused it', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br_9', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValueOnce({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'failed',
      branchId: 'br_9', errorMessage: 'Nothing was deleted: this replace would delete 900 of the 1,000 entities',
      summary: { new: 900, updated: 0, unchanged: 100, deleted: 0, invalid: 0,
        failure: { code: 'mass_delete_blocked', action: 'allow_mass_delete' } } } as Job)
      .mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByText('Replace (authoritative)'))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText(/would delete 900 of the 1,000/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Replace anyway/ }))
    expect(vi.mocked(importInParts).mock.calls[1][3]).toMatchObject({
      reconcileMode: 'replace', branchId: 'br_9', allowMassDelete: true })
  })

  it('offers to find the rows a property alone refused by their urn, and imports again into its draft', async () => {
    const refused = { total: 3, byCode: { no_key: 1, two_entities: 2 }, hints: { by_urn: 3 }, fixes: {}, rows: [] }
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br_9', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValueOnce({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'failed',
      branchId: 'br_9', identifier: 'prop.MY_UNIQUE_ID', errorMessage: 'Nothing was deleted: 3 node row(s) of the file were refused',
      summary: { new: 1, updated: 0, unchanged: 0, deleted: 0, invalid: 3, refused,
        failure: { code: 'rows_refused', action: 'fix_rows' } } } as unknown as Job)
      .mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByText('Replace (authoritative)'))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText(/3 of these rows\s+would be found by their urn/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Find them by their urn/ }))
    expect(vi.mocked(importInParts).mock.calls[1][3]).toMatchObject({
      reconcileMode: 'replace', branchId: 'br_9', identifier: 'prop.MY_UNIQUE_ID,urn', allowMassDelete: false })
    expect(vi.mocked(importInParts).mock.calls[1][3]?.maxRefusedRows).toBeUndefined()
  })

  it('offers the same once an import by a property alone completed without those rows', async () => {
    const refused = { total: 2, byCode: { no_key: 2 }, hints: { by_urn: 2 }, fixes: {}, rows: [] }
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br_9', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValueOnce({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      branchId: 'br_9', identifier: 'prop.MY_UNIQUE_ID',
      summary: { new: 5, updated: 0, unchanged: 0, deleted: 0, invalid: 2, refused } } as unknown as Job)
      .mockReturnValue(new Promise<Job>(() => {}))
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [] } as never)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText('5 changes ready to review')).toBeInTheDocument()
    expect(screen.getByText(/2 of these rows\s+would be found by their urn/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Find them by their urn/ }))
    expect(vi.mocked(importInParts).mock.calls[1][3]).toMatchObject({
      reconcileMode: 'upsert', branchId: 'br_9', identifier: 'prop.MY_UNIQUE_ID,urn', allowMassDelete: false })
    expect(vi.mocked(importInParts).mock.calls[1][3]?.maxRefusedRows).toBeUndefined()
  })

  it('says which rows a held replace refused and why, and imports the rest anyway into its draft', async () => {
    const refused = { total: 10, byCode: { no_key: 7, invalid_type: 3 },
      fixes: { no_key: 'Give the row a key its identifier finds it by.', invalid_type: 'Use a type the ontology defines.' }, rows: [
      { rowIndex: 4, kind: 'node', label: 'orders', code: 'no_key', reason: 'give it a urn' },
      { rowIndex: 9, kind: 'node', label: 'sales', code: 'invalid_type', reason: "Dashboard isn't a type here" }] }
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br_9', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValueOnce({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'failed',
      branchId: 'br_9', errorMessage: 'Nothing was deleted: 10 row(s) of the file were refused',
      summary: { new: 3, updated: 0, unchanged: 90, deleted: 0, invalid: 10, refused,
        failure: { code: 'rows_refused', action: 'fix_rows' } } } as Job)
      .mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByText('Replace (authoritative)'))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByRole('heading', { name: '10 rows refused' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /7 no_key/ })).toBeInTheDocument()
    expect(screen.getByText(/Dashboard isn't a type here/)).toBeInTheDocument()
    expect(screen.getByText(/Give the row a key its identifier finds it by/)).toBeInTheDocument()
    expect(screen.getByText(/Use a type the ontology defines/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Replace anyway/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Import the rest anyway/ }))
    expect(vi.mocked(importInParts).mock.calls[1][3]).toMatchObject({
      reconcileMode: 'replace', branchId: 'br_9', maxRefusedRows: '-1', allowMassDelete: false })
  })

  it('says which rows a completed import refused, and why', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'completed',
      branchId: 'br1', summary: { new: 2, updated: 0, unchanged: 0, deleted: 0, invalid: 1, refused: {
        total: 1, byCode: { no_key: 1 }, rows: [
          { rowIndex: 2, kind: 'node', label: '', code: 'no_key', reason: 'give it a urn' }] } } } as unknown as Job)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByRole('heading', { name: '1 row refused' })).toBeInTheDocument()
    expect(screen.getByText(/give it a urn/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Find them by their urn/ })).not.toBeInTheDocument()
  })

  it('says a file over the row ceiling plainly, with the ceiling', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'failed',
      errorMessage: 'too_many_rows: This file has more than 200,000 rows, the most one import here may hold.',
      summary: { failure: { code: 'too_many_rows', action: null, limit: 200000 } } } as unknown as Job)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(await screen.findByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText(/This file has more rows than an import here may carry \(200,000\)\./)).toBeInTheDocument()
    expect(screen.queryByText(/^too_many_rows/)).not.toBeInTheDocument()
  })

  it('says a replace whose first rows found almost nothing stopped, and replaces anyway into its draft', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br_9', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValueOnce({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'failed',
      branchId: 'br_9', identifier: 'prop.external_id', errorMessage: 'Stopped after the file’s first 10,000 rows',
      summary: { new: 9990, updated: 10, unchanged: 0, deleted: 0, invalid: 0,
        failure: { code: 'identifier_matched_nothing', action: 'identifier', phase: 'nodes' } } } as Job)
      .mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByText('Replace (authoritative)'))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText(/Stopped after the file’s first/)).toBeInTheDocument()
    expect(screen.getByText(/Its first rows found almost nothing by Property external_id\. Try again with another “Match existing items by”/))
      .toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Replace anyway/ }))
    expect(vi.mocked(importInParts).mock.calls[1][3]).toMatchObject({
      reconcileMode: 'replace', branchId: 'br_9', allowMassDelete: true })
  })

  it('offers no way past any other failure', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockResolvedValue({ jobId: 'j1', jobType: 'ingest', graphId: 'g1', status: 'failed',
      branchId: 'br1', errorMessage: 'The file changed while it was read. Start it again.',
      summary: { failure: { code: 'integrity', action: 'restart' } } } as unknown as Job)
    await userEvent.upload(open(), file('graph.csv', 2048))
    await userEvent.click(screen.getByText('Replace (authoritative)'))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
    expect(await screen.findByText(/The file changed while it was read/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Replace anyway/ })).not.toBeInTheDocument()
  })
})

describe('ImportDialog · an import already running', () => {
  const RUNNING: RunningImport = { jobId: 'j9', jobType: 'ingest', graphId: 'g1', branchId: 'br_draft', branchName: 'Import',
    status: 'running', phase: 'nodes', processed: 4000, total: 10000, startedBy: 'u2', startedByName: 'Grace' }
  const ticking = (job: Partial<Job>) => vi.mocked(pollJob).mockImplementation(async (_fetcher, opts) => {
    opts?.onTick?.({ ...RUNNING, ...job } as Job)
    return new Promise<Job>(() => {})   // still running
  })
  function openOn(props: { branchId?: string; jobId?: string; onImported?: () => void } = {}) {
    const view = render(<ImportDialog wsId="ws1" graphId="g1" onClose={() => {}} {...props} />)
    unmount = view.unmount
    return view
  }

  it('keeps the dialog open while the file uploads, saying closing would stop the upload', async () => {
    vi.mocked(importInParts).mockImplementation(async () => new Promise(() => {}))   // still uploading
    const view = openOn()
    await userEvent.upload(view.container.querySelector('input[type="file"]') as HTMLInputElement, file('graph.csv', 2048))
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    expect(await screen.findByText(/closing it stops the upload/)).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Close' })).toHaveLength(1)   // no ✕ while it uploads
    expect(screen.getByRole('button', { name: 'Close' })).toBeDisabled()
  })

  it('an import it starts is in the tray at once, not at the tray\'s next read a minute later', async () => {
    // The tray follows the workspace and read it before this import began: nothing was running then.
    let started = false
    vi.mocked(listRunningImports).mockImplementation(async (_ws, filter) =>
      (!filter && started ? [{ ...RUNNING, jobId: 'j1', branchId: 'br1' }] : []))
    vi.mocked(importInParts).mockImplementation(async () => {
      started = true
      return { jobId: 'j1', branchId: 'br1', sourceUri: 's', status: 'pending' }
    })
    ticking({ jobId: 'j1', branchId: 'br1' })
    useBackgroundImports.setState({ running: [], finished: [], shown: [], showing: null })
    const stop = followImports('ws1')
    try {
      await waitFor(() => expect(listRunningImports).toHaveBeenCalledWith('ws1'))
      const view = openOn()
      await userEvent.upload(view.container.querySelector('input[type="file"]') as HTMLInputElement, file('graph.csv', 2048))
      await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))
      expect(await screen.findByText(/You can close this/)).toBeInTheDocument()

      await waitFor(() => expect(useBackgroundImports.getState().running.map((r) => r.jobId)).toEqual(['j1']))
    } finally {
      stop()
    }
  })

  it('opened on a draft an import is running into, shows that import instead of the form', async () => {
    vi.mocked(listRunningImports).mockResolvedValue([RUNNING])
    ticking({})
    const view = openOn({ branchId: 'br_draft' })

    expect(await screen.findByText('Applying the changes… 4,000 of 10,000 rows')).toBeInTheDocument()
    expect(listRunningImports).toHaveBeenCalledWith('ws1', { graphId: 'g1', branchId: 'br_draft' })
    expect(view.container.querySelector('input[type="file"]')).toBeNull()
    expect(screen.getByText(/You can close this/)).toBeInTheDocument()
  })

  it('on Published, lists the imports running into the graph, and follows one on asking', async () => {
    vi.mocked(listRunningImports).mockResolvedValue([
      RUNNING,
      { ...RUNNING, jobId: 'j10', branchId: 'br_other', branchName: 'Q3 refresh', status: 'pending', queuedAhead: 1 },
    ])
    ticking({})
    openOn()

    const list = await screen.findByRole('region', { name: 'Imports running into this graph' })
    expect(list).toHaveTextContent('2 imports are running into this graph')
    expect(list).toHaveTextContent('Import · started by Grace')
    expect(list).toHaveTextContent('Q3 refresh')
    expect(list).toHaveTextContent('Waiting to start…')
    expect(screen.getByRole('button', { name: /Download a starter template/ })).toBeInTheDocument()   // or start another

    await userEvent.click(screen.getAllByRole('button', { name: 'View progress' })[0])
    expect(await screen.findByText('Applying the changes… 4,000 of 10,000 rows')).toBeInTheDocument()
  })

  it('opened on one import, follows it to its end and offers no other import; a good end is reported', async () => {
    vi.mocked(pollJob).mockResolvedValue({ ...RUNNING, status: 'completed',
      summary: { new: 3, updated: 1, deleted: 0, unchanged: 0, invalid: 0 } } as Job)
    vi.mocked(getImportPreview).mockResolvedValue({ sample: [] } as never)
    const onImported = vi.fn()
    openOn({ branchId: 'br_draft', jobId: 'j9', onImported })

    expect(await screen.findByText('4 changes ready to review')).toBeInTheDocument()
    expect(listRunningImports).not.toHaveBeenCalled()
    expect(screen.queryByText('Import another')).not.toBeInTheDocument()
    expect(onImported).toHaveBeenCalledTimes(1)
    expect(onImported).toHaveBeenCalledWith(expect.objectContaining({ new: 3, updated: 1 }))
  })
})

/**
 * The simple files, through the same door: a things CSV and a connections CSV together, read
 * here, what was recognised said before anything is sent — with the types the graph's data model
 * lacks — and sent as one NDJSON file of the standard's rows, their types the graph's ids.
 */
describe('ImportDialog · the simple files', () => {
  const THINGS = 'key,type,name\norders,table,Orders\ndaily,Table,Daily sales\ndash,Dashboard,Sales dashboard\n'
  const CONNECTIONS = 'from,type,to\norders,FEEDS,daily\ndaily,FEEDS,dash\n'
  const TYPES = {
    entity: [{ id: 'dataset', name: 'Table' }],
    relationship: [{ id: 'FEEDS', name: 'Feeds' }],
  }

  function openWithTypes() {
    const view = render(<ImportDialog wsId="ws1" graphId="g1" branchId="br_draft" types={TYPES} onClose={() => {}} />)
    unmount = view.unmount
    return view.container.querySelector('input[type="file"]') as HTMLInputElement
  }
  const csv = (name: string, body: string) => new File([body], name, { type: 'text/csv', lastModified: 1234 })

  it('takes two CSV files at once, says what they hold and the types the graph lacks', async () => {
    await userEvent.upload(openWithTypes(), [csv('things.csv', THINGS), csv('connections.csv', CONNECTIONS)])
    const note = await screen.findByRole('note', { name: 'What the import reads' })
    expect(note).toHaveTextContent('Things and connections files: 3 things, 2 connections')
    expect(note).toHaveTextContent('This graph’s data model has no Dashboard (things) type')
    expect(note).not.toHaveTextContent('Table (things)')
    expect(screen.getByRole('button', { name: 'Remove things.csv' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove connections.csv' })).toBeInTheDocument()
    // Converted here: there is no format to choose.
    expect(screen.queryByText('File format')).not.toBeInTheDocument()
  })

  it('sends them as the standard’s rows, their types matched to the graph’s by id, then by name', async () => {
    vi.mocked(importInParts).mockResolvedValue({ jobId: 'j1', branchId: 'br_draft', sourceUri: 's', status: 'pending' })
    vi.mocked(pollJob).mockReturnValue(new Promise<Job>(() => {}))
    await userEvent.upload(openWithTypes(), [csv('things.csv', THINGS), csv('connections.csv', CONNECTIONS)])
    await screen.findByRole('note', { name: 'What the import reads' })
    await userEvent.click(screen.getByRole('button', { name: /^Import$/ }))

    const [, , sent, opts] = vi.mocked(importInParts).mock.calls[0]
    expect(opts).toMatchObject({ format: 'ndjson', branchId: 'br_draft' })
    expect(sent.name).toBe('things+connections.ndjson')
    expect(sent.lastModified).toBe(1234)
    const rows = (await sent.text()).trim().split('\n').map((l) => JSON.parse(l))
    expect(rows.map((r) => r.entityType ?? r.edgeType)).toEqual(['dataset', 'dataset', 'Dashboard', 'FEEDS', 'FEEDS'])
    expect(rows[0]).toMatchObject({ kind: 'node', urn: 'urn:playground:orders', displayName: 'Orders' })
    expect(rows[3]).toEqual({ kind: 'edge', edgeType: 'FEEDS', sourceUrn: 'urn:playground:orders', targetUrn: 'urn:playground:daily' })
  })

  it('names rows that may be refused, without holding the import', async () => {
    await userEvent.upload(openWithTypes(), [csv('things.csv', THINGS), csv('connections.csv', `${CONNECTIONS}dash,FEEDS,elsewhere\n`)])
    expect(await screen.findByRole('note', { name: 'What the import reads' })).toHaveTextContent(
      '1 row may be refused:connections.csv, line 4 · to: No thing has the key “elsewhere”')
    expect(screen.getByRole('button', { name: /^Import$/ })).toBeEnabled()
  })

  it('offers the simple templates too', async () => {
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:things')
    globalThis.URL.revokeObjectURL = vi.fn()
    openWithTypes()
    await userEvent.click(screen.getByRole('button', { name: 'things.csv' }))
    expect(triggerBrowserDownload).toHaveBeenLastCalledWith('blob:things', 'things.csv')
  })
})

describe('ImportDialog: what it will do', () => {
  const upserting: ImportForecast = { summary: { new: 3, updated: 1, unchanged: 10, deleted: 0, invalid: 0 } }
  const replacing: ImportForecast = {
    summary: { new: 0, updated: 1, unchanged: 10, deleted: 2, invalid: 0 },
    removals: [
      { kind: 'node', entityId: 'urn:uuid:orders', name: 'Orders', entityType: 'dataset' },
      { kind: 'edge', entityId: 'urn:uuid:f1', edgeType: 'FEEDS', source: 'urn:uuid:orders', target: 'urn:uuid:rev',
        sourceName: 'Orders', targetName: 'Revenue' },
    ],
  }

  it('says what the import will do, and asks again, as a replace, when the mode changes', async () => {
    let answer: (f: ImportForecast) => void = () => {}
    vi.mocked(validateImport).mockResolvedValueOnce(upserting)
      .mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    await userEvent.upload(open(), file('graph.csv', 2048))

    const section = await screen.findByRole('region', { name: 'What the import will do' })
    expect(await within(section).findByText('In this data source, this adds 3 and updates 1. It leaves 10 as they are.'))
      .toBeInTheDocument()
    expect(vi.mocked(validateImport).mock.calls[0].slice(0, 2)).toEqual(['ws1', 'g1'])
    expect(vi.mocked(validateImport).mock.calls[0][3]).toMatchObject({ format: 'csv', reconcileMode: 'upsert' })

    await userEvent.click(screen.getByRole('button', { name: /Replace \(authoritative\)/ }))
    // Until the replace's answer comes, it reads as loading, never as the upsert's.
    expect(within(section).queryByText(/this adds 3 and updates 1/)).not.toBeInTheDocument()
    expect(within(section).getByLabelText('Working out what the import will do')).toBeInTheDocument()
    await waitFor(() => expect(validateImport).toHaveBeenCalledTimes(2))
    expect(vi.mocked(validateImport).mock.calls[1][3]).toMatchObject({ reconcileMode: 'replace' })
    answer(replacing)

    expect(await within(section).findByText('In this data source, this updates 1 and removes 2. It leaves 10 as they are.'))
      .toBeInTheDocument()
    expect(within(section).getByText('What it removes')).toBeInTheDocument()
    expect(within(section).getByText('Revenue')).toBeInTheDocument()
  })

  it('says a file past what a dry run reads is too large to preview, without asking', async () => {
    await userEvent.upload(open(), file('graph.csv', 9 * 1024 * 1024))
    expect(await screen.findByText(/Too large to preview here\./)).toBeInTheDocument()
    expect(validateImport).not.toHaveBeenCalled()
  })

  it('says why it couldn’t tell, and asks again when asked', async () => {
    vi.mocked(validateImport).mockRejectedValueOnce(new Error('The server is busy.')).mockResolvedValueOnce(upserting)
    await userEvent.upload(open(), file('graph.csv', 2048))
    expect(await screen.findByText(/The server is busy\./)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Try again/ }))
    expect(await screen.findByText(/this adds 3 and updates 1/)).toBeInTheDocument()
  })
})
