/**
 * ViewWizard — RTL tests for the Task 4 rewire: the wizard reads and writes the
 * SAME canonical view-config store as the canvas (layers + flattened assignments
 * in layout.referenceLayout, persisted via updateViewLayout).
 *
 * Every step component is stubbed — this test exercises ViewWizard's OWN wiring
 * (edit-mode hydrate + submit), not the step UIs (covered by their own tests).
 */
import { useEffect, useRef } from 'react'
import { render, screen, fireEvent, waitFor, act, renderHook } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import type { View } from '@/services/viewApiService'
import type { LayerAssignmentEntry, ViewLayerConfig } from '@/types/schema'
import { useAutoOpenCountdown } from '../CreationPhase'

const getViewMock = vi.fn()
const createViewMock = vi.fn()
const updateViewMock = vi.fn()
const updateViewLayoutMock = vi.fn()
const navigateMock = vi.fn()
const provisionMock = vi.fn()
const openDraftMock = vi.fn()
const graphChangesMock = vi.fn()
// The layout template new views in ws1 start from, when a case gives it one.
const wizardWs = vi.hoisted(() => ({ defaultLayoutTemplateId: null as string | null }))

// The redirect to the new view is the whole point of the success step — assert it
// directly rather than trusting the router.
vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigateMock }
})

vi.mock('@/services/viewApiService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/viewApiService')>()
  return {
    ...actual,
    getView: (...args: unknown[]) => getViewMock(...args),
    createView: (...args: unknown[]) => createViewMock(...args),
    updateView: (...args: unknown[]) => updateViewMock(...args),
    updateViewLayout: (...args: unknown[]) => updateViewLayoutMock(...args),
  }
})

// A brand-new model: provisioned, then its top-level entities made in its draft.
vi.mock('@/services/versioningApiService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/versioningApiService')>()
  return {
    ...actual,
    provisionBlankGraph: (...args: unknown[]) => provisionMock(...args),
    resolveAndOpenDraft: (...args: unknown[]) => openDraftMock(...args),
    applyGraphChanges: (...args: unknown[]) => graphChangesMock(...args),
  }
})
vi.mock('../useBlankScopeOptions', () => ({
  useBlankScopeOptions: () => ({
    providers: [{ provider: { id: 'p1', name: 'Graph store' }, graphCount: 0, inUseCount: 0, blankSupported: true }],
    ontologies: [{ id: 'onto1', name: 'Lineage', schemaId: 'onto1', version: 1, entityTypeDefinitions: {}, relationshipTypeDefinitions: {}, rootEntityTypes: ['Domain'] }],
    isLoading: false,
    isError: false,
  }),
}))

vi.mock('@/components/schema/SchemaScope', () => ({
  SchemaScope: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

vi.mock('@/store/workspaces', () => {
  const state = {
    activeWorkspaceId: null,
    activeDataSourceId: null,
    workspaces: [
      {
        id: 'ws1', name: 'Workspace 1', dataSources: [{ id: 'ds1', label: 'DS1', isPrimary: true, ontologyId: 'onto1' }],
        get defaultLayoutTemplateId() { return wizardWs.defaultLayoutTemplateId },
      },
    ],
    loadWorkspaces: vi.fn().mockResolvedValue(undefined),
  }
  const useWorkspacesStore = Object.assign((selector: (s: typeof state) => unknown) => selector(state), {
    getState: () => state,
  })
  return { useWorkspacesStore }
})

// Every step is a black box for this test — only ViewWizard's own hydrate/submit
// wiring is under test. BasicsStep seeds name/visibleEntityTypes ONLY if still
// blank (create-mode's fresh formData) once the initial render settles — the
// seed is deferred a tick because ViewWizardBody's own "reset on open" effect
// (mode==='create' -> setFormData(makeCreateFormData())) also fires on mount
// and would otherwise stomp a same-tick seed. Reads formData via a ref (kept
// current every render) rather than the effect's closure, so a slower edit-mode
// hydrate that resolves before this fires is never clobbered.
vi.mock('../steps/BasicsStep', () => ({
  BasicsStep: ({ formData, updateFormData }: {
    formData: { name: string; tags: string[] }
    updateFormData: (updates: Record<string, unknown>) => void
  }) => {
    const formDataRef = useRef(formData)
    formDataRef.current = formData
    useEffect(() => {
      const t = setTimeout(() => {
        if (!formDataRef.current.name) {
          updateFormData({ name: 'New View', visibleEntityTypes: ['domain'] })
        }
      }, 0)
      return () => clearTimeout(t)
    }, [])
    return (
      <div data-testid="basics-step">
        <span data-testid="basics-tags">{formData.tags.join(',')}</span>
        <button onClick={() => updateFormData({ tags: [] })}>stub-clear-tags</button>
        <button onClick={() => updateFormData({ tags: [...formData.tags, 'added'] })}>stub-add-tag</button>
      </div>
    )
  },
}))
// The real step pins entityScope when a rule-driven Quick Start is applied; the
// stub exposes that one gesture so the pin can be traced to the layout write.
vi.mock('../steps/LayoutStep', async () => {
  const { toEntity } = await import('../layerSource')
  return {
    LayoutStep: ({ formData, updateFormData, initialTemplateId, onInitialTemplateApplied, workspaceDefault }: {
      formData: { layers: ViewLayerConfig[]; assignments: Record<string, LayerAssignmentEntry> }
      updateFormData: (u: Record<string, unknown>) => void
      initialTemplateId?: string
      onInitialTemplateApplied?: () => void
      workspaceDefault?: { templateId: string; workspaceName: string }
    }) => (
      <div data-testid="layout-step">
        <span data-testid="layout-initial-template">{initialTemplateId ?? ''}</span>
        <span data-testid="layout-workspace-default">
          {workspaceDefault ? `${workspaceDefault.templateId} in ${workspaceDefault.workspaceName}` : ''}
        </span>
        <button onClick={() => onInitialTemplateApplied?.()}>stub-initial-template-applied</button>
        <button onClick={() => updateFormData({ entityScope: 'all' })}>stub-pin-open-scope</button>
        <button onClick={() => updateFormData({
          contextModelId: 'tpl_1', contextModelVersion: 3, layoutTemplateId: 'tpl_1',
          layers: [{ id: 'fresh', name: 'Bronze', entityTypes: [], order: 0 }],
        })}>stub-apply-library-template</button>
        {/* The Source control's "Mapped to an entity", picking Marketing for the first layer. */}
        <button onClick={() => updateFormData({ ...toEntity(formData, formData.layers[0].id, 'urn:dom:mkt', 'Marketing') })}>
          stub-map-first-layer-to-marketing
        </button>
        {/* A brand-new model: two columns mapped to new Domains, named on the Layout step. */}
        <button onClick={() => updateFormData({
          layoutTemplateId: 'per-root-type',
          layers: [
            { id: 'fin', name: 'Finance', entityTypes: [], order: 0, nameFromAnchor: true },
            { id: 'mkt', name: 'Layer 2', entityTypes: [], order: 1 },
            { id: 'teams', name: 'Teams', entityTypes: ['Team'], order: 2 },
          ],
          newRoots: { fin: { type: 'Domain', name: 'Finance' }, mkt: { type: 'Domain', name: 'Marketing ' } },
        })}>stub-name-two-roots</button>
        <button onClick={() => updateFormData({ newRoots: { fin: { type: 'Domain', name: 'Marketing' }, mkt: { type: 'Domain', name: 'marketing' } } })}>
          stub-name-a-root-twice
        </button>
      </div>
    ),
  }
})
vi.mock('../steps/EntitiesStep', () => ({ EntitiesStep: () => <div data-testid="entities-step" /> }))
// The real step shows whether the view is meant to show everything as a switch; the stub shows
// the form's value and flips it.
vi.mock('../steps/PreviewStep', () => ({
  PreviewStep: ({ formData, updateFormData }: {
    formData: { coverage?: string }
    updateFormData?: (u: Record<string, unknown>) => void
  }) => (
    <div data-testid="preview-step">
      <span data-testid="preview-coverage">{formData.coverage ?? ''}</span>
      {updateFormData && (
        <button onClick={() => updateFormData({ coverage: formData.coverage === 'complete' ? 'specialised' : 'complete' })}>
          stub-flip-coverage
        </button>
      )}
    </div>
  ),
}))
vi.mock('../steps/AssignmentStep', () => ({ AssignmentStep: () => <div data-testid="assignment-step" /> }))
vi.mock('../steps/ScopeStep', () => ({
  ScopeStep: ({ onSelectOntology }: { onSelectOntology?: (id: string) => void }) => (
    <div data-testid="scope-step">
      <button onClick={() => onSelectOntology?.('onto1')}>stub-pick-ontology</button>
    </div>
  ),
}))

import { ViewWizard } from '../ViewWizard'
import { registerLayoutSaveFlusher } from '@/lib/pendingLayoutSave'

function baseConfig(referenceLayout: Record<string, unknown>) {
  return {
    icon: 'Layout',
    content: {
      visibleEntityTypes: ['domain', 'dataset'],
      visibleRelationshipTypes: ['contains'],
      defaultDepth: 5,
      maxDepth: 10,
      rootEntityTypes: ['domain'],
    },
    layout: {
      type: 'reference',
      referenceLayout,
      lod: { enabled: false, levels: [] },
    },
    filters: { entityTypeFilters: [], fieldFilters: [], searchableFields: [], quickFilters: [] },
    entityOverrides: {},
  }
}

function makeView(config: Record<string, unknown>): View {
  return {
    id: 'v1',
    name: 'My View',
    workspaceId: 'ws1',
    dataSourceId: 'ds1',
    viewType: 'reference',
    layoutType: 'reference',
    config,
    visibility: 'private',
    isPinned: false,
    favouriteCount: 0,
    isFavourited: false,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
  } as View
}

function renderWizard(view: View) {
  getViewMock.mockResolvedValue(view)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ViewWizard mode="edit" viewId="v1" isOpen onClose={vi.fn()} />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

/** Click "Next" through every stubbed step to reach Preview (the last step).
 *  Waits for the button to be enabled first — canProceed may lag a render
 *  behind an async hydrate (edit mode) or a mount effect (create mode's
 *  BasicsStep seed). */
async function goToPreview() {
  for (const step of ['layout-step', 'assignment-step', 'entities-step', 'preview-step']) {
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId(step)
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  updateViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
  updateViewLayoutMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
})

describe('ViewWizard — edit-mode hydrate', () => {
  it('maps a canonical view config (top-level assignments) into formData, visible at Submit', async () => {
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: { 'urn:canonical': { layerId: 'l1', inheritsChildren: true } },
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalled())
    const [, body] = updateViewLayoutMock.mock.calls[0]
    expect(body.referenceLayout.assignments).toMatchObject({ 'urn:canonical': { layerId: 'l1' } })
  })

  it('up-converts a legacy view config (per-layer entityAssignments) into formData.assignments', async () => {
    renderWizard(makeView(baseConfig({
      layers: [{
        id: 'l1',
        name: 'Layer 1',
        entityTypes: [],
        order: 0,
        entityAssignments: [
          { entityId: 'urn:legacy', layerId: 'l1', inheritsChildren: true, priority: 1000, assignedBy: 'user' },
        ],
      }],
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalled())
    const [, body] = updateViewLayoutMock.mock.calls[0]
    expect(body.referenceLayout.assignments).toMatchObject({ 'urn:legacy': { layerId: 'l1' } })
    // entityAssignments must be stripped from the layer, never re-embedded
    expect(body.referenceLayout.layers[0].entityAssignments).toBeUndefined()
  })

  it('fills the layers in the order the canvas shows them (`order`), not their array order', async () => {
    // A canvas reorder saves `order`; the array may still be in the old order.
    renderWizard(makeView(baseConfig({
      layers: [
        { id: 'a', name: 'A', entityTypes: [], order: 1 },
        { id: 'b', name: 'B', entityTypes: [], order: 2 },
        { id: 'c', name: 'C', entityTypes: [], order: 0 },
      ],
      assignments: {},
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalled())
    const [, body] = updateViewLayoutMock.mock.calls[0]
    expect(body.referenceLayout.layers.map((l: { id: string }) => l.id)).toEqual(['c', 'a', 'b'])
  })

  it('reads the view only after the canvas has sent a layout edit still waiting on its debounce', async () => {
    const stale = makeView(baseConfig({ layers: [{ id: 'old', name: 'Old', entityTypes: [], order: 0 }], assignments: {} }))
    const fresh = makeView(baseConfig({ layers: [{ id: 'new', name: 'New', entityTypes: [], order: 0 }], assignments: {} }))
    let saved = false
    // The canvas's pending save: the server holds the new layout once it has gone out.
    const unregister = registerLayoutSaveFlusher(async () => { saved = true })
    getViewMock.mockImplementation(async () => (saved ? fresh : stale))
    try {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      render(
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <ViewWizard mode="edit" viewId="v1" isOpen onClose={vi.fn()} />
          </MemoryRouter>
        </QueryClientProvider>
      )
      await screen.findByTestId('basics-step')
      await goToPreview()
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

      await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalled())
      const [, body] = updateViewLayoutMock.mock.calls[0]
      expect(body.referenceLayout.layers.map((l: { id: string }) => l.id)).toEqual(['new'])
    } finally {
      unregister()
    }
  })
})

describe('ViewWizard — submit (edit path)', () => {
  it('calls updateViewLayout with the submitted layers+assignments and a derived entityScope', async () => {
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: { 'urn:a': { layerId: 'l1', inheritsChildren: true } },
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))

    // updateView (the plain config PUT) must not have raced/lost the layout —
    // it's called with the base config so buildViewConfig preserves referenceLayout
    // verbatim; the layout endpoint is the one that actually writes layers/assignments.
    const [viewId, body] = updateViewLayoutMock.mock.calls[0]
    expect(viewId).toBe('v1')
    expect(body.referenceLayout.layers).toEqual([{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }])
    expect(body.referenceLayout.assignments).toEqual({ 'urn:a': { layerId: 'l1', inheritsChildren: true } })
    expect(body.entityScope).toBe('curated')
  })

  it('a column mapped on the canvas is mapped to another entity here, and saved by the layout write', async () => {
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Finance', entityTypes: [], order: 0, anchorUrn: 'urn:dom:fin', nameFromAnchor: true }],
      assignments: { 'urn:dom:fin': { layerId: 'l1', inheritsChildren: true } },
    })))
    await screen.findByTestId('basics-step')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.click(await screen.findByRole('button', { name: 'stub-map-first-layer-to-marketing' }))
    for (const step of ['assignment-step', 'entities-step', 'preview-step']) {
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      await screen.findByTestId(step)
    }
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    const { referenceLayout } = updateViewLayoutMock.mock.calls[0][1]
    expect(referenceLayout.layers[0]).toMatchObject({ id: 'l1', name: 'Marketing', anchorUrn: 'urn:dom:mkt', nameFromAnchor: true })
    expect(referenceLayout.assignments['urn:dom:mkt']).toMatchObject({ layerId: 'l1', inheritsChildren: true })
    // The entity it was mapped to stays in it, as a row.
    expect(referenceLayout.assignments['urn:dom:fin']).toEqual({ layerId: 'l1', inheritsChildren: true })
  })

  it('keeps the display rules and anything else the reference layout carries', async () => {
    // The layout write replaces referenceLayout wholesale; a save from the wizard, which edits
    // only layers and placements, used to delete the view's display rules with it.
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: { 'urn:a': { layerId: 'l1', inheritsChildren: true } },
      displayRules: [{ id: 'hot', op: 'color', value: '#f00' }],
      futureField: { kept: true },
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    const [, body] = updateViewLayoutMock.mock.calls[0]
    expect(body.referenceLayout.displayRules).toEqual([{ id: 'hot', op: 'color', value: '#f00' }])
    expect(body.referenceLayout.futureField).toEqual({ kept: true })
    expect(body.referenceLayout.assignments).toEqual({ 'urn:a': { layerId: 'l1', inheritsChildren: true } })
  })

  it('preserves an explicit editingView.content.entityScope rather than deriving it', async () => {
    const config = baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: {},
    })
    ;(config.content as Record<string, unknown>).entityScope = 'curated'
    renderWizard(makeView(config))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    const [, body] = updateViewLayoutMock.mock.calls[0]
    // No assignments were submitted, but the explicit prior 'curated' scope wins
    // over the "no assignments -> all" derivation.
    expect(body.entityScope).toBe('curated')
  })

  it('leaves the modal open (no onClose/onComplete) when updateViewLayout fails', async () => {
    updateViewLayoutMock.mockRejectedValue(new Error('layout save failed'))
    const onComplete = vi.fn()
    const onClose = vi.fn()
    const view = makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: {},
    }))
    getViewMock.mockResolvedValue(view)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard mode="edit" viewId="v1" isOpen onClose={onClose} onComplete={onComplete} />
        </MemoryRouter>
      </QueryClientProvider>
    )

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    // The view's own fields were saved (updateView succeeded); only the layout
    // write failed — the modal must stay open rather than silently discarding
    // the user's layer/assignment edits.
    expect(updateViewMock).toHaveBeenCalledTimes(1)
    expect(onComplete).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /save changes/i })).toBeInTheDocument()
  })
})

describe('ViewWizard — tags and description (edit path)', () => {
  // The wizard read a view's tags off a converted copy that had none, so it opened every view
  // with no tags; saved only a non-empty list, so a cleared one stayed and an added tag
  // replaced the rest; and never sent the description at all.
  const tagged = () => ({
    ...makeView(baseConfig({ layers: [], assignments: {} })),
    description: 'Quarterly numbers',
    tags: ['finance', 'pii'],
  })

  it('opens with the view\'s tags, and leaves them alone when they weren\'t changed', async () => {
    // Left out, the view keeps its own: tags set elsewhere since, or a draft's staged
    // import's (which a draft's read shows), are never written over.
    renderWizard(tagged())

    await waitFor(() => expect(screen.getByTestId('basics-tags').textContent).toBe('finance,pii'))
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    const body = updateViewMock.mock.calls[0][1]
    expect(body.tags).toBeUndefined()
    expect(body.description).toBe('Quarterly numbers')
  })

  it('saves an added tag with the ones already there', async () => {
    renderWizard(tagged())

    await waitFor(() => expect(screen.getByTestId('basics-tags').textContent).toBe('finance,pii'))
    fireEvent.click(screen.getByRole('button', { name: 'stub-add-tag' }))
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    expect(updateViewMock.mock.calls[0][1].tags).toEqual(['finance', 'pii', 'added'])
  })

  it('saves a cleared list as empty, not as no change', async () => {
    renderWizard(tagged())

    await waitFor(() => expect(screen.getByTestId('basics-tags').textContent).toBe('finance,pii'))
    fireEvent.click(screen.getByRole('button', { name: 'stub-clear-tags' }))
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    expect(updateViewMock.mock.calls[0][1].tags).toEqual([])
  })

  it('keeps an edit when a refetch of the view lands after it', async () => {
    // A save refreshes every copy of the view, the wizard's own included, before the
    // wizard has closed: that refetch must not put back what the user just changed.
    getViewMock.mockResolvedValue(tagged())
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard mode="edit" viewId="v1" isOpen onClose={vi.fn()} />
        </MemoryRouter>
      </QueryClientProvider>
    )

    await waitFor(() => expect(screen.getByTestId('basics-tags').textContent).toBe('finance,pii'))
    fireEvent.click(screen.getByRole('button', { name: 'stub-clear-tags' }))
    getViewMock.mockResolvedValue({ ...tagged(), tags: ['refetched'] })
    await act(async () => {
      await qc.invalidateQueries({ queryKey: ['view', 'v1'] })
      // The query tells its observers a tick after the fetch settles.
      await new Promise(resolve => setTimeout(resolve, 20))
    })

    expect(qc.getQueryData<View>(['view', 'v1'])?.tags).toEqual(['refetched'])
    expect(screen.getByTestId('basics-tags').textContent).toBe('')
  })
})

describe('ViewWizard — no hardcoded root types in the saved config', () => {
  // Root types come from the data source's ontology at runtime. Older saves
  // stamped a hardcoded ['domain'] into content.rootEntityTypes (baseConfig
  // still carries it, as a stored view would).
  it('drops a stale rootEntityTypes on an edit save, still sending the visible types', async () => {
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: {},
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    const content = updateViewMock.mock.calls[0][1].config.content
    expect(content).not.toHaveProperty('rootEntityTypes')
    expect(content.visibleEntityTypes).toEqual(['domain', 'dataset'])
  })

  it('writes no rootEntityTypes when creating a view', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={vi.fn()}
            onComplete={vi.fn()}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
          />
        </MemoryRouter>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    await waitFor(() => expect(createViewMock).toHaveBeenCalledTimes(1))
    expect(createViewMock.mock.calls[0][0].config.content).not.toHaveProperty('rootEntityTypes')
  })
})

describe('ViewWizard — started from a layout template', () => {
  it('hands the template to the Layout step and records it on the new view', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={vi.fn()}
            onComplete={vi.fn()}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
            initialTemplateId="tpl_1"
          />
        </MemoryRouter>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('basics-step')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('layout-step')
    expect(screen.getByTestId('layout-initial-template')).toHaveTextContent('tpl_1')
    fireEvent.click(screen.getByRole('button', { name: 'stub-apply-library-template' }))
    for (const step of ['assignment-step', 'entities-step', 'preview-step']) {
      await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      await screen.findByTestId(step)
    }
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    await waitFor(() => expect(createViewMock).toHaveBeenCalledTimes(1))
    expect(createViewMock.mock.calls[0][0].contextModelId).toBe('tpl_1')
    expect(createViewMock.mock.calls[0][0].contextModelVersion).toBe(3)
  })

  it("starts a new view from its workspace's default, once — \"Use template\" wins over it", async () => {
    wizardWs.defaultLayoutTemplateId = 'tpl_default'
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = (initialTemplateId?: string) => (
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={vi.fn()}
            onComplete={vi.fn()}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
            initialTemplateId={initialTemplateId}
          />
        </MemoryRouter>
      </QueryClientProvider>
    )
    const toLayout = async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      await screen.findByTestId('basics-step')
      await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      await screen.findByTestId('layout-step')
    }

    const { unmount } = render(view())
    await toLayout()
    expect(screen.getByTestId('layout-initial-template')).toHaveTextContent('tpl_default')
    expect(screen.getByTestId('layout-workspace-default')).toHaveTextContent('tpl_default in Workspace 1')
    fireEvent.click(screen.getByRole('button', { name: 'stub-initial-template-applied' }))
    expect(screen.getByTestId('layout-initial-template')).toBeEmptyDOMElement()
    unmount()

    render(view('tpl_1'))
    await toLayout()
    expect(screen.getByTestId('layout-initial-template')).toHaveTextContent('tpl_1')
    expect(screen.getByTestId('layout-workspace-default')).toBeEmptyDOMElement()
    wizardWs.defaultLayoutTemplateId = null
  })
})

describe('ViewWizard — submit (create path) retry', () => {
  it('a retry after updateViewLayout fails re-drives ONLY the layout write, never createView again', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    updateViewLayoutMock.mockRejectedValueOnce(new Error('layout save failed'))
    const onComplete = vi.fn()
    const onClose = vi.fn()

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={onClose}
            onComplete={onComplete}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
          />
        </MemoryRouter>
      </QueryClientProvider>
    )

    // Phase A: confirm scope (initialWorkspaceId/initialDataSourceId pre-fill the picker).
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('basics-step')
    await goToPreview()

    // First submit: createView succeeds, updateViewLayout fails.
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))
    await waitFor(() => expect(createViewMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    expect(onComplete).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()

    // The failure is now shown as a stalled stage with a Retry, instead of a
    // silent no-op behind the footer button.
    const retry = await screen.findByRole('button', { name: /^retry$/i })

    // Retry: must NOT call createView again (would mint a second view); must
    // re-drive updateViewLayout against the SAME id captured from the first call.
    updateViewLayoutMock.mockResolvedValueOnce(makeView(baseConfig({ layers: [], assignments: {} })))
    fireEvent.click(retry)

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(2))
    expect(createViewMock).toHaveBeenCalledTimes(1)
    const [firstCallId] = updateViewLayoutMock.mock.calls[0]
    const [secondCallId] = updateViewLayoutMock.mock.calls[1]
    expect(secondCallId).toBe(firstCallId)

    // The view is saved, so the wizard hands over rather than vanishing: the
    // success step offers to open it.
    const openNow = await screen.findByRole('button', { name: /open view now/i })

    // CRITICAL: onComplete is what CLOSES the wizard (AppLayout wires it to
    // closeViewEditor). Firing it on save would unmount the success step and kill
    // the redirect with it — which is exactly the bug this pins. Nothing leaves
    // until the user does.
    expect(onComplete).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(navigateMock).not.toHaveBeenCalled()

    fireEvent.click(openNow)

    expect(navigateMock).toHaveBeenCalledWith('/views/v1')
    expect(onComplete).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('offers to open the view itself, counting down', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    updateViewLayoutMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={vi.fn()}
            onComplete={vi.fn()}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
          />
        </MemoryRouter>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    await screen.findByRole('button', { name: /open view now/i })
    // The auto-open is advertised, not silent (the firing itself is pinned by the
    // useAutoOpenCountdown tests at the bottom of this file). The seconds sit in
    // their own element, so match on the whole line rather than a single text node.
    expect(
      screen.getByText(
        (_content, el) =>
          el?.tagName === 'P' && /opening automatically in \d+s/i.test(el.textContent ?? ''),
      ),
    ).toBeInTheDocument()
  })

  it('stays put (no redirect) when the user chooses to stay here', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    updateViewLayoutMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    const onComplete = vi.fn()
    const onClose = vi.fn()

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={onClose}
            onComplete={onComplete}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
          />
        </MemoryRouter>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    fireEvent.click(await screen.findByRole('button', { name: /stay here/i }))

    expect(navigateMock).not.toHaveBeenCalled()
    expect(onComplete).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('clears the autosaved draft once the view is fully saved', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    updateViewLayoutMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    const removeItem = vi.spyOn(Storage.prototype, 'removeItem')

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard
            mode="create"
            isOpen
            onClose={vi.fn()}
            onComplete={vi.fn()}
            initialWorkspaceId="ws1"
            initialDataSourceId="ds1"
          />
        </MemoryRouter>
      </QueryClientProvider>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    await screen.findByRole('button', { name: /open view now/i })
    expect(removeItem).toHaveBeenCalledWith(
      expect.stringContaining('viz-view-wizard-draft:ws1:ds1'),
    )
    removeItem.mockRestore()
  })
})

/**
 * The auto-open itself, unit-tested. Deliberately NOT exercised through the full
 * wizard: installing fake timers around a React tree wedges React's own scheduler
 * and silently breaks every test that follows it in the file.
 */
describe('ViewWizard — a brand-new model with its top-level entities named', () => {
  const URNS = ['urn:dom:finance', 'urn:dom:marketing']
  /** The save's answer: each create's ref, the urn it was given. */
  const made = (_ws: string, _ds: string, _branch: string, ops: Array<{ ref: string }>) =>
    Promise.resolve({ commitId: 'c1', assigned: Object.fromEntries(ops.map((op, i) => [op.ref, URNS[i]])) })

  function renderBlank() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ViewWizard mode="create" journey="blank" initialProviderId="p1" initialWorkspaceId="ws1" isOpen onClose={vi.fn()} onComplete={vi.fn()} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  const next = async () => {
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  }

  /** Scope → Basics → Layout, the roots named there. */
  async function nameRoots() {
    renderBlank()
    fireEvent.click(screen.getByRole('button', { name: 'stub-pick-ontology' }))
    await next()
    await screen.findByTestId('basics-step')
    await next()
    fireEvent.click(await screen.findByRole('button', { name: 'stub-name-two-roots' }))
  }

  beforeEach(() => {
    provisionMock.mockResolvedValue({ dataSourceId: 'ds_new', graphId: 'g1', mainBranchId: 'main', graphName: 'new_view', label: 'New View' })
    openDraftMock.mockResolvedValue({ graphId: 'g1', mainBranchId: 'main', mainHeadCommitSeq: 1, myDraft: { branchId: 'br_1' } })
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
  })

  it('makes them in the new model’s draft in one save, then maps each column to the one made for it', async () => {
    graphChangesMock.mockImplementation(made)
    await nameRoots()
    await next()
    await screen.findByTestId('preview-step')
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    await screen.findByText('Finance and Marketing are in your draft, each with its column mapped to it — ready to fill.')
    expect(provisionMock).toHaveBeenCalledTimes(1)
    expect(openDraftMock).toHaveBeenCalledWith('ws1', { dataSourceId: 'ds_new', originatingViewId: 'v1' })
    expect(graphChangesMock).toHaveBeenCalledTimes(1)
    const [ws, ds, branch, ops, , key] = graphChangesMock.mock.calls[0]
    expect([ws, ds, branch]).toEqual(['ws1', 'ds_new', 'br_1'])
    expect(ops).toEqual([
      { op: 'create', kind: 'node', ref: expect.any(String), payload: { entityType: 'Domain', displayName: 'Finance' } },
      { op: 'create', kind: 'node', ref: expect.any(String), payload: { entityType: 'Domain', displayName: 'Marketing' } },
    ])
    expect(key).toEqual(expect.any(String))

    // The view's own layout: its columns hand-picked, until their entities exist.
    expect(updateViewLayoutMock).toHaveBeenCalledTimes(2)
    const [, live, liveBranch] = updateViewLayoutMock.mock.calls[0]
    expect(liveBranch).toBeUndefined()
    expect(live.referenceLayout.layers.map((l: ViewLayerConfig) => l.anchorUrn)).toEqual([undefined, undefined, undefined])
    // The draft's: each column mapped to the entity made for it, the others as they were.
    const [viewId, draft, draftBranch] = updateViewLayoutMock.mock.calls[1]
    expect([viewId, draftBranch]).toEqual(['v1', 'br_1'])
    const { layers, assignments } = draft.referenceLayout
    expect(layers.map((l: ViewLayerConfig) => l.anchorUrn)).toEqual([...URNS, undefined])
    expect(layers.map((l: ViewLayerConfig) => l.name)).toEqual(['Finance', 'Marketing', 'Teams'])
    expect(layers[1].nameFromAnchor).toBe(true)
    expect(layers[2].entityTypes).toEqual(['Team'])
    expect(assignments['urn:dom:finance']).toMatchObject({ layerId: 'fin', inheritsChildren: true })
    expect(assignments['urn:dom:marketing']).toMatchObject({ layerId: 'mkt', inheritsChildren: true })

    // The person lands in that draft, ready to fill the columns.
    fireEvent.click(screen.getByRole('button', { name: /open view now/i }))
    expect(navigateMock).toHaveBeenCalledWith('/views/v1?branch=br_1')
  })

  it('will not go on while a new entity is unnamed, or its name is another of its type’s', async () => {
    await nameRoots()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'stub-name-a-root-twice' }))
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()
  })

  it('an entity that cannot be made leaves its column hand-picked, and the landing says so, with a retry', async () => {
    graphChangesMock.mockRejectedValueOnce(new Error('The semantic layer refused it.'))
    await nameRoots()
    await next()
    await screen.findByTestId('preview-step')
    fireEvent.click(screen.getByRole('button', { name: /create view/i }))

    expect(await screen.findByText('Couldn’t make Finance and Marketing yet')).toBeInTheDocument()
    expect(screen.getByText(/The view is saved\. Their columns stay hand-picked until they’re made\./)).toBeInTheDocument()
    expect(screen.getByText('The semantic layer refused it.')).toBeInTheDocument()
    // Only the view's own layout was written: hand-picked columns. Nothing opens by itself.
    expect(updateViewLayoutMock).toHaveBeenCalledTimes(1)
    expect(screen.getByText('Open it whenever you’re ready')).toBeInTheDocument()

    graphChangesMock.mockImplementation(made)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await screen.findByText('Finance and Marketing are in your draft, each with its column mapped to it — ready to fill.')
    // The same save, under the same key, in the same draft.
    expect(graphChangesMock).toHaveBeenCalledTimes(2)
    expect(graphChangesMock.mock.calls[1][3]).toEqual(graphChangesMock.mock.calls[0][3])
    expect(graphChangesMock.mock.calls[1][5]).toBe(graphChangesMock.mock.calls[0][5])
    expect(openDraftMock).toHaveBeenCalledTimes(1)
    expect(createViewMock).toHaveBeenCalledTimes(1)
    expect(updateViewLayoutMock.mock.calls[1][2]).toBe('br_1')
    expect(updateViewLayoutMock.mock.calls[1][1].referenceLayout.layers.map((l: ViewLayerConfig) => l.anchorUrn)).toEqual([...URNS, undefined])
  })
})

describe('useAutoOpenCountdown', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  /** Each tick must be its own act(): the next timeout is only scheduled once
   *  React has re-rendered with the decremented value. */
  const tick = (seconds: number) => {
    for (let i = 0; i < seconds; i++) {
      act(() => { vi.advanceTimersByTime(1000) })
    }
  }

  it('opens the view once the countdown runs out — and only once', () => {
    const onFire = vi.fn()
    renderHook(() => useAutoOpenCountdown({ enabled: true, seconds: 3, onFire }))

    tick(2)
    expect(onFire).not.toHaveBeenCalled()

    tick(1)
    expect(onFire).toHaveBeenCalledTimes(1)

    // A stray tick must never fire a second navigation.
    tick(5)
    expect(onFire).toHaveBeenCalledTimes(1)
  })

  it('runs on its own — there is no hover-pause to stall it', () => {
    // The pause used to make this hook useless in practice: after clicking
    // "Create" the pointer is already over the modal, so the countdown started
    // paused and the auto-open never happened. Cancelling is now an explicit act.
    const onFire = vi.fn()
    const { result } = renderHook(() => useAutoOpenCountdown({ enabled: true, seconds: 3, onFire }))

    expect(result.current).not.toHaveProperty('setPaused')
    tick(3)

    expect(onFire).toHaveBeenCalledTimes(1)
  })

  it('never fires after the user takes over (cancel)', () => {
    const onFire = vi.fn()
    const { result } = renderHook(() => useAutoOpenCountdown({ enabled: true, seconds: 3, onFire }))

    act(() => { result.current.cancel() })
    tick(10)

    expect(onFire).not.toHaveBeenCalled()
  })

  it('does nothing until the wizard actually reaches the success step', () => {
    const onFire = vi.fn()
    renderHook(() => useAutoOpenCountdown({ enabled: false, seconds: 3, onFire }))

    tick(10)
    expect(onFire).not.toHaveBeenCalled()
  })
})

describe('ViewWizard — node-ordering side-fields survive an edit-mode save', () => {
  it('round-trips defaultNodeSortMode and assignment orderKeys through submit', async () => {
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0, nodeSortMode: 'custom' }],
      assignments: { 'urn:a': { layerId: 'l1', inheritsChildren: true, orderKey: 'a1' } },
      defaultNodeSortMode: 'alpha-desc',
    })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalled())
    const [, body] = updateViewLayoutMock.mock.calls[0]
    // The wizard rebuilds the layout from form state — the scalar view default
    // and per-assignment orderKeys must ride through, not be wiped.
    expect(body.referenceLayout.defaultNodeSortMode).toBe('alpha-desc')
    expect(body.referenceLayout.assignments['urn:a'].orderKey).toBe('a1')
    expect(body.referenceLayout.layers[0].nodeSortMode).toBe('custom')
  })
})

describe('ViewWizard — a pinned entityScope reaches the layout write', () => {
  /** Walk to the Layout step, pin open scope there, then carry on to Preview. */
  async function pinOpenScopeThenPreview() {
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByTestId('layout-step')
    fireEvent.click(screen.getByRole('button', { name: 'stub-pin-open-scope' }))
    for (const step of ['assignment-step', 'entities-step', 'preview-step']) {
      await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).not.toBeDisabled())
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      await screen.findByTestId(step)
    }
  }

  it('keeps a rule-driven layout OPEN even though an assignment exists', async () => {
    // Without the pin this derives 'curated' — and every root the type rule
    // placed would stop rendering, leaving only the one dragged entity.
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Domains', entityTypes: ['domain'], order: 0 }],
      assignments: { 'urn:dragged': { layerId: 'l1', inheritsChildren: true } },
    })))

    await screen.findByTestId('basics-step')
    await pinOpenScopeThenPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    const [, body] = updateViewLayoutMock.mock.calls[0]
    expect(body.entityScope).toBe('all')
  })

  it('ignores a pin once no layer carries a type rule', async () => {
    // Self-healing: undo the gesture (or delete the layer) and the pin lapses
    // rather than holding a view open that resolves nothing by rule.
    renderWizard(makeView(baseConfig({
      layers: [{ id: 'l1', name: 'Layer 1', entityTypes: [], order: 0 }],
      assignments: { 'urn:a': { layerId: 'l1', inheritsChildren: true } },
    })))

    await screen.findByTestId('basics-step')
    await pinOpenScopeThenPreview()
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewLayoutMock).toHaveBeenCalledTimes(1))
    const [, body] = updateViewLayoutMock.mock.calls[0]
    expect(body.entityScope).toBe('curated')
  })
})

describe('ViewWizard — whether a Context View is meant to show everything', () => {
  it('an edit opens on the view’s own, and saves a change through `coverage`', async () => {
    renderWizard(makeView({ ...baseConfig({ layers: [], assignments: {} }), coverage: 'complete' }))

    await screen.findByTestId('basics-step')
    await goToPreview()
    expect(screen.getByTestId('preview-coverage')).toHaveTextContent('complete')
    fireEvent.click(screen.getByRole('button', { name: 'stub-flip-coverage' }))
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    expect(updateViewMock.mock.calls[0][1].coverage).toBe('specialised')
  })

  it('an edit of a view that never said sends none unless one is chosen', async () => {
    renderWizard(makeView(baseConfig({ layers: [], assignments: {} })))

    await screen.findByTestId('basics-step')
    await goToPreview()
    expect(screen.getByTestId('preview-coverage')).toHaveTextContent('')
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }))

    await waitFor(() => expect(updateViewMock).toHaveBeenCalledTimes(1))
    expect(updateViewMock.mock.calls[0][1].coverage).toBeUndefined()
  })

  it('a new Context View says it in its config: specialised unless chosen otherwise', async () => {
    createViewMock.mockResolvedValue(makeView(baseConfig({ layers: [], assignments: {} })))
    const create = async (flip: boolean) => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const view = render(
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <ViewWizard mode="create" isOpen onClose={vi.fn()} onComplete={vi.fn()} initialWorkspaceId="ws1" initialDataSourceId="ds1" />
          </MemoryRouter>
        </QueryClientProvider>
      )
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      await screen.findByTestId('basics-step')
      await goToPreview()
      if (flip) fireEvent.click(screen.getByRole('button', { name: 'stub-flip-coverage' }))
      fireEvent.click(screen.getByRole('button', { name: /create view/i }))
      await waitFor(() => expect(createViewMock).toHaveBeenCalled())
      const sent = createViewMock.mock.calls.at(-1)![0].config.coverage
      view.unmount()
      return sent
    }
    expect(await create(false)).toBe('specialised')
    expect(await create(true)).toBe('complete')
  })
})
