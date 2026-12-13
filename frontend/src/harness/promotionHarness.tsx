/**
 * Visual harness for promoting a View with its data (dev → UAT): the import's Data step
 * (`PackageDataStep`), which says what the data will do in the target before it starts, with
 * **Also remove what was deleted in dev**. The REAL step and its forecast, against an in-memory API. No backend,
 * no auth.
 *
 *   npm run harness
 *   open http://localhost:5199/promotion-harness.html?lens=technical&theme=dark
 *
 *   lens   business | technical (Technical shows each removal's ID, with a copy button)
 *   theme  `dark` for the dark palette
 *   show   `history`: an entity's history in UAT after two promotions, each published step
 *          saying which draft it came from and where its data came from
 *
 * Turn on Also remove what was deleted in dev to see what it removes; at 25 or more it asks to
 * confirm.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionGlobalConfig } from 'framer-motion'
import { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'

import '../styles/globals.css'
import { PackageDataStep } from '../components/views/ViewWizard/import/PackageDataStep'
import { ImportSessionProvider, type ImportSession } from '../components/views/ViewWizard/import/importSession'
import { EntityHistory } from '../features/versioning/components/EntityHistory'
import type { ImportForecast } from '../services/importExportApiService'
import { useAuthStore } from '../store/auth'
import { DEFAULT_FEATURES, useFeaturesStore } from '../store/features'
import { usePersonaStore } from '../store/persona'
import { usePreferencesStore } from '../store/preferences'

const params = new URLSearchParams(window.location.search)
const dark = params.get('theme') === 'dark'

MotionGlobalConfig.skipAnimations = true
const still = document.createElement('style')
still.textContent = '*, *::before, *::after { transition: none !important; animation-duration: 0s !important; }'
document.head.appendChild(still)

const WS = 'ws_uat'
const DS = 'ds_finance'

const UPDATING: ImportForecast = { summary: { new: 9, updated: 18, unchanged: 412, deleted: 0, invalid: 0 } }
const REMOVING: ImportForecast = {
  summary: { new: 9, updated: 18, unchanged: 412, deleted: 3, invalid: 1 },
  removedWith: { nodes: 4, edges: 7 },
  removals: [
    { kind: 'node', entityId: 'urn:uuid:5f1c2a9e-legacy-orders', urn: 'urn:li:dataset:legacy_orders',
      name: 'Legacy orders', entityType: 'dataset' },
    { kind: 'node', entityId: 'urn:uuid:9b0e71d4-crm-stage', urn: 'urn:li:schema:crm_stage',
      name: 'CRM staging', entityType: 'schema' },
    { kind: 'edge', entityId: 'urn:uuid:44a1c0f2-feeds', edgeType: 'FEEDS',
      source: 'urn:uuid:orders', target: 'urn:uuid:revenue',
      sourceName: 'Orders', sourceType: 'dataset', targetName: 'Revenue dashboard', targetType: 'dashboard' },
  ],
  rows: [{
    rowIndex: 441, kind: 'node', op: 'invalid', label: 'Customers 2019', code: 'changed_since_export',
    reasons: ['changed here since it arrived from where this file was made, so it’s kept — delete it here if it should go'],
  } as never],
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

/** Orders in UAT: promoted twice from dev, and edited in UAT in between. */
const promoted = (seq: number, at: string, version: number, changes: unknown[], op = 'update') => ({
  id: `r${seq}`, commit_id: `c${seq}`, commit_seq: seq, branch_id: 'b_main', op, content_hash: `h${seq}`,
  actor: 'usr_bo', created_at: at, commit_kind: 'squash_publish', commit_message: `Bring Finance lineage v${version} to UAT`,
  changes, on_draft: false, after_branch_point: false,
  source_draft_name: `Promote: Finance lineage v${version} from dev`,
  source_draft_note: `Promoted from dev: Finance lineage v${version}. Package finance-lineage.v${version}.view-package.zip. `
    + `Exported by Alice Kim on 2026-12-0${version - 4}. Carried 3 removals of what dev deleted.`,
})
const HISTORY = {
  entityId: 'urn:uuid:orders', kind: 'node', hasMore: false, userNames: { usr_bo: 'Bo Chen', usr_ana: 'Ana Lee' },
  versions: [
    promoted(96, '2026-12-11T15:20:00Z', 7, [
      { path: ['properties', 'tier'], kind: 'changed', before: 'gold', after: 'silver' }]),
    { id: 'r90', commit_id: 'c90', commit_seq: 90, branch_id: 'b_main', op: 'update', content_hash: 'h90', actor: 'usr_ana',
      created_at: '2026-12-08T10:05:00Z', commit_kind: 'edit', commit_message: 'Owner moved to the UAT data team',
      changes: [{ path: ['properties', 'owner'], kind: 'changed', before: 'alice', after: 'uat-data' }],
      on_draft: false, after_branch_point: false, source_draft_name: null, source_draft_note: null },
    promoted(71, '2026-12-02T09:00:00Z', 6, [], 'create'),
  ],
}

window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, window.location.origin)
  if (url.pathname.endsWith('/history')) return json(HISTORY)
  if (url.pathname.endsWith('/versioning/resolve')) {
    return json({ graphId: 'g_uat', mainBranchId: 'b_main', mainHeadCommitSeq: 88, kind: 'bootstrap' })
  }
  if (url.pathname.endsWith('/data/preview')) {
    const body = JSON.parse(String(init?.body ?? '{}'))
    await new Promise((r) => setTimeout(r, 150))
    return json({ ...(body.carryRemovals ? REMOVING : UPDATING), tooLarge: false, carryRemovals: !!body.carryRemovals })
  }
  return json({}, 404)
}

useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, versioningEnabled: true } } as never)
useAuthStore.setState({
  user: { id: 'usr_ana', email: 'ana@example.com', firstName: 'Ana', lastName: 'Lee' },
  permissions: { sid: 'harness', global: ['system:admin'], ws: {} }, permissionsStatus: 'ready',
} as never)
usePersonaStore.setState({ mode: params.get('lens') === 'technical' ? 'technical' : 'business' })

/** Only what the Data step reads of the session: a checked package from dev, not started yet. */
const SESSION = {
  inspect: { bundle: { generator: { environment: 'dev' } } },
  view: { metadata: { name: 'Finance lineage' }, version: 7 },
  pkg: {
    uploadId: 'up_finance',
    info: { data: { nodes: 1240, edges: 3310, removals: { nodes: 2, edges: 1 } } },
  },
  data: { target: null, started: null, job: null, preview: null, running: false, error: null, expired: false },
  startData: async () => {},
} as unknown as ImportSession

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })

export function Harness() {
  const setTheme = usePreferencesStore((s) => s.setTheme)
  useEffect(() => {
    setTheme(dark ? 'dark' : 'light')
    document.documentElement.classList.toggle('dark', dark)
  }, [setTheme])
  return (
    <div className="min-h-screen bg-canvas p-6 text-ink">
      <MemoryRouter>
        {params.get('show') === 'history' ? (
          <div className="mx-auto max-w-md rounded-2xl border border-glass-border bg-canvas-elevated p-5 shadow-sm">
            <EntityHistory wsId={WS} graphId="g_uat" entityId="urn:uuid:orders" mainBranchId="b_main" branchId="b_main" />
          </div>
        ) : (
          <div className="mx-auto max-w-3xl rounded-2xl border border-glass-border bg-canvas-elevated p-6 shadow-sm">
            <ImportSessionProvider value={SESSION}>
              <PackageDataStep
                target={{ kind: 'existing', workspaceId: WS, dataSourceId: DS, viewId: 'view_finance' }}
                targetLabel="UAT · Finance" onChooseFileAgain={() => {}} />
            </ImportSessionProvider>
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
