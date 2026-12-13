/**
 * Visual harness for a draft too large to draw whole (515,800 changes): the overview under the
 * canvas's versioning bar (`DraftOverview`) counted, while it counts, and when counting failed; and
 * the Publish dialog offering Publish now and Submit for review on the draft's total alone. The REAL
 * components, against an in-memory API. No backend, no auth.
 *
 *   npm run harness
 *   open http://localhost:5199/large-draft-harness.html?theme=dark
 *
 *   theme  `dark` for the dark palette
 *   show   `publish`: the Publish dialog, its breakdown still being counted
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionGlobalConfig } from 'framer-motion'
import { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'

import '../styles/globals.css'
import { CommitDialog } from '../features/versioning/components/CommitDialog'
import { DraftOverview } from '../features/versioning/components/DraftOverview'
import { EMPTY_CHANGE_SET } from '../features/versioning/model/changeModel'
import type { ChangeListSummary } from '../services/versioningApiService'
import { useAuthStore } from '../store/auth'
import { DEFAULT_FEATURES, useFeaturesStore } from '../store/features'
import { usePreferencesStore } from '../store/preferences'

const params = new URLSearchParams(window.location.search)
const dark = params.get('theme') === 'dark'

MotionGlobalConfig.skipAnimations = true
const still = document.createElement('style')
still.textContent = '*, *::before, *::after { transition: none !important; animation-duration: 0s !important; }'
document.head.appendChild(still)

const SUMMARY: ChangeListSummary = {
  origin: { branchId: 'br_import' },
  counts: { added: 410_000, modified: 100_000, removed: 5_800 },
  entityCounts: { added: 210_000, modified: 100_000, removed: 5_800 },
  edgeCounts: { added: 200_000, modified: 0, removed: 0 },
  structureCounts: { added: 210_000, modified: 0, removed: 0 },
  impact: { Table: 286_000, Column: 21_400, Schema: 6_200, Dashboard: 1_900, Pipeline: 300 },
  byType: [], total: 515_800, listed: 0, approximate: false, tooLarge: { changed: 515_800, limit: 250_000 },
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

// The Publish dialog's own reads: the draft (its owner is you), and a breakdown never ready.
window.fetch = async (input: RequestInfo | URL) => {
  const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, window.location.origin)
  if (url.pathname.endsWith('/diff/summary')) return new Promise<Response>(() => {})
  if (/\/branches\/br_import$/.test(url.pathname)) {
    return json({ branchId: 'br_import', kind: 'draft', status: 'open', name: 'Import of orders.csv', owner: 'usr_ana' })
  }
  return json({}, 404)
}

useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, versioningEnabled: true } } as never)
useAuthStore.setState({
  user: { id: 'usr_ana', email: 'ana@example.com', firstName: 'Ana', lastName: 'Lee' },
  permissions: { sid: 'harness', global: ['system:admin'], ws: {} }, permissionsStatus: 'ready',
} as never)

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })
const noop = () => {}

function Band({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted/70 px-1">{title}</p>
      <div className="rounded-xl border border-glass-border overflow-hidden bg-canvas">
        <div className="flex items-center gap-3 px-3 py-1.5 border-b text-sm bg-amber-500/10 border-amber-500/20">
          <span className="text-xs font-semibold text-ink">Import of orders.csv</span>
          <span className="text-xs font-semibold text-ink tabular-nums">515,800 changes</span>
          <span className="text-[11px] text-ink-muted/80">in branch</span>
        </div>
        {children}
        <div className="h-24 bg-[radial-gradient(circle,rgba(127,127,127,0.18)_1px,transparent_1px)] [background-size:16px_16px]" />
      </div>
    </div>
  )
}

export function Harness() {
  const setTheme = usePreferencesStore((s) => s.setTheme)
  useEffect(() => {
    setTheme(dark ? 'dark' : 'light')
    document.documentElement.classList.toggle('dark', dark)
  }, [setTheme])
  return (
    <div className="min-h-screen bg-canvas p-6 text-ink">
      <MemoryRouter>
        {params.get('show') === 'publish' ? (
          <CommitDialog workspaceId="ws1" graphId="g1" branchId="br_import" changeSet={EMPTY_CHANGE_SET}
            changedTotal={515_800} onClose={noop} canPublishDraft canPublish />
        ) : (
          <div className="mx-auto max-w-4xl space-y-6">
            <Band title="Counted">
              <DraftOverview total={515_800} summary={SUMMARY} failed={false} onRetry={noop} onOpen={noop} onHide={noop} />
            </Band>
            <Band title="Counting">
              <DraftOverview total={515_800} failed={false} onRetry={noop} onOpen={noop} onHide={noop} />
            </Band>
            <Band title="Couldn’t count">
              <DraftOverview total={515_800} failed onRetry={noop} onOpen={noop} onHide={noop} />
            </Band>
          </div>
        )}
      </MemoryRouter>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <Harness />
    </QueryClientProvider>
  </StrictMode>,
)
