/**
 * EntityDrawer — an entity's details, and (in a draft) its editor.
 *
 * - **View**: its identifier and details, where it sits, its properties, classifications, lineage
 *   and history. **Edit** (in a draft only — the published graph offers to open one): name,
 *   business label, description, schema fields, placement and properties. **JSON**: read-only.
 * - Property values are plain JSON; friendly field types are inferred from the value on read
 *   (property/fieldTypes.ts), so nothing extra is persisted.
 * - Every edit is staged as it is committed — Enter, leaving a field, a toggle, a property added or
 *   removed — in place on the View tab's properties or on the Edit tab. It stages ONE change per
 *   node (`stageNodeEdit`), saved with the draft as a patch against the node as first read: changed
 *   fields, set properties, and each removed property named in `unsetProperties`. Where a field
 *   lives is decided by `lib/nodeFields`.
 * - Built on `DrawerShell`: while a field holds typing not staged yet, every move of the drawer — a
 *   canvas click, the trail, Esc, a trace — asks first.
 *
 * The drawer shows whichever entity it was last opened on (`drawerNodeId`), independent of the
 * canvas highlight; it stays open until closed. Opened on several (`drawerNodeIds`), it compares
 * them and edits them as one (`multi/MultiEntityDrawer`) — in the same frame, so moving between
 * one and several never re-mounts the rail.
 */
import { memo, useCallback, useId, useMemo, useState } from 'react'
import { useCanvasStore, isSelectableNode, type LineageNode } from '@/store/canvas'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { usePropertyJobsStore } from '@/store/propertyJobsStore'
import { stagedIndexOf } from '@/store/stagedIndex'
import { useSchemaStore } from '@/store/schema'
import { usePersonaStore } from '@/store/persona'
import { useFeature } from '@/store/features'
import { useAssistantStore } from '@/features/ai-assistant/store/assistantStore'
import { useEntityColorSet } from '@/hooks/useEntityVisual'
import { useEntitySummary } from '@/features/versioning/hooks/useVersioning'
import { useEntityBaseline } from '@/features/versioning/hooks/useEntityBaseline'
import { useRestoreGhost } from '@/features/versioning/canvas/useRestoreGhost'
import { NO_VERSION_CONTROL, useEntityEditing } from '@/features/versioning/hooks/useEntityEditing'
import { resolveEntityName, technicalIdentity } from '@/lib/entityDisplayName'
import {
  isIdentityOverridden, normalizeIdentity, useCanvasIdentityProperty, useCanvasNodeIdentity,
} from '@/components/dataSource/NodeIdentity'
import { userProperties } from '@/lib/nodeFields'
import { useWorkspacesStore } from '@/store/workspaces'
import { nodeIndexOf } from '@/lib/storeIndex'
import type { RevealSearchHit } from '@/hooks/useRevealSearchHit'
import { Layers } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Tabs, TabsContent } from '@/components/ui/Tabs'
import { DrawerBody, DrawerFrame, DrawerShell } from '../shell/DrawerShell'
import { JsonView } from '../shell/JsonView'
import { useDrawerHistoryScope } from '../useDrawerHistoryScope'
import { EntityWatchButton } from '@/features/versioning/components/WatchButtons'
import { useEntityEditSession } from './useEntityEditSession'
import { EntityHeader, type EntityTab } from './EntityHeader'
import { EntityViewTab } from './EntityViewTab'
import { EntityEditTab, withPropertyBag } from './EntityEditTab'
import { EntityFooter } from './EntityFooter'
import { EntityChangeDigest } from './EntityChangeDigest'
import { changedFieldCount, useStagedNodeEdit } from './EntityChangeStrip'
import { MultiEntityDrawer } from './multi/MultiEntityDrawer'

/** `bag` without `key` (none, or not in it: `bag` itself). */
const omitKey = (bag: Record<string, unknown>, key: string | null): Record<string, unknown> =>
  key && key in bag ? Object.fromEntries(Object.entries(bag).filter(([k]) => k !== key)) : bag

export interface EntityDrawerProps {
  /** The canvas owning this drawer accepts graph edits — a draft, in edit mode.
   *  Without it the drawer is read-only; the published graph is never edited in place. */
  canEdit?: boolean
  /** Offered on a read-only drawer over the published graph: start editing in a draft. */
  onStartEditing?: () => void
  /** Writes are refused by the surface that owns this drawer — currently a canvas trace, which is
   *  read-only for its whole life. Hides the Edit tab, so the drawer cannot offer what the canvas
   *  would reject. */
  writesLocked?: boolean
  /** Open the Lineage Lens (ego-graph overlay) on this node. */
  onFocusConnections?: (nodeId: string) => void
  onTraceUp?: (nodeId: string) => void
  onTraceDown?: (nodeId: string) => void
  onFullTrace?: (nodeId: string) => void
  /** Reveal on canvas — expands collapsed ancestors (lazy-loading if needed), then pans to it. May
   *  report a `RevealOutcome`: 'unavailable' means the walk finished and it is still not there. */
  onFocusNode?: (nodeId: string) => void | Promise<unknown>
  /** Reveal a set of neighbours at once and fit the canvas around them. */
  onLocateMany?: (nodeIds: string[]) => void | Promise<void>
  /** Open the canvas down a KNOWN containment path to an entity at any depth. */
  onRevealPath?: RevealSearchHit
  /** External link URL builder */
  getExternalUrl?: (urn: string) => string | null
  /** Entities the surface is DRAWING that the canvas store does not hold — a trace overlay's
   *  partner cards, which come from the walk model and are never written to the store. Consulted
   *  only when the store has no node with this id. */
  resolveNode?: (id: string) => LineageNode | null
}

/** Memoised: a canvas re-rendering (a pan, a hover, a pulse) never re-renders the drawer. */
export const EntityDrawer = memo(function EntityDrawer({ resolveNode, ...props }: EntityDrawerProps) {
  const drawerNodeIds = useCanvasStore((s) => s.drawerNodeIds)
  // Logical nodes ("logical:…") are virtual groupings, not entities — they have no drawer.
  const drawerNodeId = useCanvasStore((s) => (s.drawerNodeId && !s.drawerNodeId.startsWith('logical:') ? s.drawerNodeId : null))
  const storeNode = useCanvasStore((s) => (drawerNodeId ? nodeIndexOf(s.nodes).get(drawerNodeId) ?? null : null))
  // A trace draws its partners from the walk model and writes nothing to the store; the surface
  // drawing them can answer for them — asked only after the store has missed.
  const node = storeNode ?? (drawerNodeId ? resolveNode?.(drawerNodeId) ?? null : null)
  if (!drawerNodeIds && !node) return null
  return (
    <DrawerFrame panel="entity-drawer" label="Entity details" comparing={!!drawerNodeIds}>
      {drawerNodeIds ? (
        <MultiEntityDrawer ids={drawerNodeIds} canEdit={props.canEdit} onStartEditing={props.onStartEditing}
          writesLocked={props.writesLocked} onFocusNode={props.onFocusNode} onLocateMany={props.onLocateMany} />
      ) : <OpenEntityDrawer node={node!} {...props} />}
    </DrawerFrame>
  )
})

function OpenEntityDrawer({
  node, canEdit = false, onStartEditing, writesLocked = false, onFocusConnections, onTraceUp, onTraceDown,
  onFullTrace, onFocusNode, onLocateMany, onRevealPath, getExternalUrl,
}: Omit<EntityDrawerProps, 'resolveNode'> & { node: LineageNode }) {
  const data = node.data as Record<string, unknown>
  const typeId = (data.type as string | undefined) ?? ''
  const entityType = useSchemaStore((s) => s.schema?.entityTypes.find((t) => t.id === typeId) ?? null)
  const colors = useEntityColorSet(typeId)
  const personaMode = usePersonaStore((s) => s.mode)
  const versioningEnabled = useFeature('versioningEnabled')
  const assistantEnabled = useFeature('aiAssistantEnabled')

  // ── What is stored: the summary for the line being read (a draft sees main at its branch
  // point plus its own edits) — its last change, and its current value and token. ──
  const scope = useDrawerHistoryScope()
  const draftId = scope.branchId && scope.branchId !== scope.mainBranchId ? scope.branchId : null
  const unsavedCreate = data.isPending === 'create'
  const summaryQ = useEntitySummary(
    versioningEnabled ? scope.wsId : undefined,
    versioningEnabled ? scope.graphId : undefined,
    unsavedCreate ? undefined : ((data.urn as string | undefined) ?? node.id),
    { branchId: draftId, kind: 'node', includeValue: true },
  )

  // ── The edit ──
  const session = useEntityEditSession(node, summaryQ.data?.value)
  // The entity as first read — what a save's patch is judged against, kept by a staged edit — or
  // null for one not saved yet, whose name and identity properties the server derives afresh.
  const stagedBefore = useStagedChangesStore((s) => stagedIndexOf(s.changes).nodeEdit.get(node.id)?.before)
  const original = unsavedCreate ? null : ((stagedBefore as Record<string, unknown> | undefined) ?? data)
  const { form, dirty, justStaged, edit, commit, stage, discard } = session
  const isGhost = data.isGhost === true
  // An edit is kept only as a change in a draft (useEntityEditing). Where editing isn't offered at
  // all — switched off, a read-only view, a ghost, a locked surface — nothing is offered; where it
  // is but can't be kept here yet, the header says why (or offers a draft).
  const editing = useEntityEditing()
  const editOffered = !isGhost && !writesLocked && editing.offered
  const editable = canEdit && editOffered && !editing.blocked

  // A new entity opens on View; a drawer that cannot edit (a trace began) never shows Edit.
  const [tab, setTab] = useState<EntityTab>('view')
  const [tabFor, setTabFor] = useState(node.id)
  if (tabFor !== node.id) {
    setTabFor(node.id)
    setTab('view')
  }
  // The Business view has no JSON tab: a drawer left on it reads the View tab there.
  const technical = personaMode === 'technical'
  const shownTab: EntityTab = (tab === 'edit' && !editable) || (tab === 'json' && !technical) ? 'view' : tab
  // "See history": the View tab, its History shown (even where the layout hides it) and in view.
  const [historyFor, setHistoryFor] = useState<string | null>(null)
  const seeHistory = () => {
    setTab('view')
    setHistoryFor(node.id)
    requestAnimationFrame(() => document.getElementById(`history-${node.id}`)?.scrollIntoView({ block: 'start', behavior: 'smooth' }))
  }
  // Customize opens above the View tab's sections, and stays open as the drawer moves.
  const [customizing, setCustomizing] = useState(false)
  const toggleCustomize = useCallback(() => {
    setCustomizing((v) => !v)
    setTab('view')
  }, [])

  const urn = (form.urn as string | undefined) || node.id
  // In the Playground a thing's identifier (`id`) is its urn's own, kept equal to it by every save:
  // shown read-only, at a glance and under Identifier — so it isn't among the properties to edit,
  // and every edit of them keeps it as it is.
  const nodeIdentity = useCanvasNodeIdentity()
  const inPlayground = useWorkspacesStore((s) => s.workspaces.find((w) => w.id === nodeIdentity?.workspaceId)?.kind === 'playground')
  const heldKey = inPlayground && isIdentityOverridden(nodeIdentity?.identityProperty) ? normalizeIdentity(nodeIdentity?.identityProperty) : null
  const allProps = useMemo(() => userProperties(form.properties), [form.properties])
  const held = useMemo(() => (heldKey && heldKey in allProps ? { [heldKey]: allProps[heldKey] } : {}), [heldKey, allProps])
  const userProps = useMemo(() => omitKey(allProps, heldKey), [allProps, heldKey])
  // The properties as first read, for what each row says changed; none for an entity not saved yet.
  const originalProps = useMemo(
    () => (original ? omitKey(userProperties((original as Record<string, unknown>).properties), heldKey) : undefined),
    [original, heldKey],
  )
  // In a draft, the properties as published (main where the draft began): each row then says what
  // the draft changed — saved, or not yet — and Revert puts it back as published.
  const baseline = useEntityBaseline(versioningEnabled ? scope : {}, unsavedCreate ? null : ((data.urn as string | undefined) ?? node.id))
  const publishedProps = useMemo(
    () => (baseline ? omitKey(userProperties(baseline.published.properties), heldKey) : undefined),
    [baseline, heldKey],
  )
  const unsavedFields = changedFieldCount(useStagedNodeEdit(node.id))
  const commitProperties = useCallback(
    (bag: Record<string, unknown>) => commit((d) => withPropertyBag(d, { ...bag, ...held })),
    [commit, held],
  )
  const title = useMemo(() => resolveEntityName(node.data, personaMode, node.id), [node.data, personaMode, node.id])
  const identityProperty = useCanvasIdentityProperty()
  const technicalLine = useMemo(
    () => technicalIdentity(node.data, personaMode, { identityProperty, urn: node.id, name: title })?.value,
    [node.data, personaMode, identityProperty, node.id, title],
  )
  const externalUrl = useMemo(() => getExternalUrl?.(urn) ?? null, [getExternalUrl, urn])
  // The entity's ID for At a glance, in either view: its data source's identity property, or its URN.
  const identity = useMemo(
    () => technicalIdentity(node.data, 'technical', { identityProperty, urn: node.id, name: '' }),
    [node.data, identityProperty, node.id],
  )

  const [copiedUrn, setCopiedUrn] = useState(false)
  const copyUrn = useCallback(() => {
    void navigator.clipboard?.writeText(urn)
    setCopiedUrn(true)
    setTimeout(() => setCopiedUrn(false), 2000)
  }, [urn])

  const restoreGhost = useRestoreGhost()
  const close = useCallback(() => useCanvasStore.getState().requestDrawerMove(() => {
    const s = useCanvasStore.getState()
    s.closeNodeDrawer()
    s.clearSelection()
  }), [])

  const titleId = useId()
  return (
    <DrawerShell
      titleId={titleId}
      focusKey={node.id}
      dirty={dirty}
      dirtyWhat={<>your changes to <span className="font-semibold text-ink">{title}</span></>}
      onClose={close}
      onStage={stage}
      canStage={dirty}
      onDiscard={discard}
    >
      <Tabs value={shownTab} onValueChange={(v) => setTab(v as EntityTab)} className="flex flex-col flex-1 min-h-0">
        <EntityHeader
          nodeId={node.id}
          titleId={titleId}
          typeName={entityType?.name || typeId}
          colors={colors}
          confidence={typeof form.confidence === 'number' ? form.confidence : undefined}
          title={title}
          technicalLine={technicalLine}
          isGhost={isGhost}
          onRestore={() => restoreGhost((data.urn as string | undefined) || node.id)}
          onTraceUp={onTraceUp}
          onTraceDown={onTraceDown}
          onFullTrace={onFullTrace}
          onFocusConnections={onFocusConnections}
          copiedUrn={copiedUrn}
          onCopyUrn={copyUrn}
          externalUrl={externalUrl}
          editable={editable}
          dirty={dirty}
          editBlocked={editOffered && !editable ? editing.blocked : null}
          onStartEditing={editOffered && editing.blocked !== NO_VERSION_CONTROL ? onStartEditing : undefined}
          onClose={close}
          onFocusNode={onFocusNode}
          customizing={customizing}
          onCustomize={toggleCustomize}
          onAskAbout={assistantEnabled && !unsavedCreate
            ? () => useAssistantStore.getState().openAssistant({ persona: 'data', context: { focusUrn: urn, focusName: title } })
            : undefined}
          watch={versioningEnabled && scope.wsId && scope.graphId && !isGhost && !unsavedCreate
            ? <EntityWatchButton wsId={scope.wsId} graphId={scope.graphId} urn={urn} name={title} />
            : undefined}
        />

        <DrawerBody>
          <SelectionNudge />
          <TabsContent value="view">
            <EntityViewTab
              nodeId={node.id}
              form={form}
              original={unsavedCreate || stagedBefore !== undefined || dirty ? original : undefined}
              urn={urn}
              childCount={Number(form.childCount || form._collapsedChildCount || 0)}
              tagColors={colors}
              userProps={userProps}
              copiedUrn={copiedUrn}
              onCopyUrn={copyUrn}
              canEdit={editable}
              originalProps={originalProps}
              publishedProps={publishedProps}
              digest={<EntityChangeDigest baseline={baseline} unsavedFields={unsavedFields} />}
              onCommitProperties={commitProperties}
              onFocusNode={onFocusNode}
              onLocateMany={onLocateMany}
              onRevealPath={onRevealPath}
              history={scope}
              typeId={typeId}
              typeName={entityType?.name || typeId}
              fields={entityType?.fields}
              identity={identity}
              customizing={customizing}
              onDoneCustomizing={() => setCustomizing(false)}
              showHistory={historyFor === node.id}
              onRestoreDeleted={isGhost ? () => restoreGhost((data.urn as string | undefined) || node.id) : undefined}
              onEditInside={editable && Number(form.childCount || form._collapsedChildCount || 0) > 0
                ? () => usePropertyJobsStore.getState().requestOp({ target: { kind: 'children', urns: [urn], label: title } })
                : undefined}
            />
          </TabsContent>
          {editable && (
            <TabsContent value="edit">
              <EntityEditTab
                nodeId={node.id}
                form={form}
                original={original}
                entityType={entityType}
                urn={urn}
                userProps={userProps}
                keptProps={held}
                originalProps={originalProps}
                publishedProps={publishedProps}
                onEdit={edit}
                onCommit={commit}
                onCancel={discard}
                onCopyUrn={copyUrn}
              />
            </TabsContent>
          )}
          {technical && (
            <TabsContent value="json">
              <JsonView data={form} label="Entity data" />
            </TabsContent>
          )}
        </DrawerBody>

        <EntityFooter
          nodeId={node.id}
          editing={(editable && shownTab === 'edit') || dirty || justStaged}
          dirty={dirty}
          justStaged={justStaged}
          onCancel={discard}
          summary={summaryQ.data}
          summaryLoading={summaryQ.isLoading}
          wsId={scope.wsId}
          graphId={scope.graphId}
          inDraft={!!draftId}
          externalUrl={externalUrl}
          onSeeHistory={versioningEnabled && scope.wsId && scope.graphId ? seeHistory : undefined}
        />
      </Tabs>
    </DrawerShell>
  )
}

/** Several entities selected on the canvas while the drawer reads one: compare them instead. */
function SelectionNudge() {
  const count = useCanvasStore((s) => (s.selectedNodeIds.length < 2 ? 0 : s.selectedNodeIds.filter(isSelectableNode).length))
  if (count < 2) return null
  const compare = () => {
    const s = useCanvasStore.getState()
    s.openNodesDrawer(s.selectedNodeIds)
  }
  return (
    <div className="mx-5 mt-3 flex items-center gap-2 rounded-lg border border-accent-lineage/25 bg-accent-lineage/[0.05] px-2.5 py-1.5">
      <Layers aria-hidden className="h-3.5 w-3.5 shrink-0 text-accent-lineage" />
      <span className="flex-1 min-w-0 text-[11px] text-ink-secondary">{count.toLocaleString()} selected on the canvas</span>
      <Button size="sm" variant="ghost" className="h-6 px-2 text-2xs" onClick={compare}>Compare them</Button>
    </div>
  )
}
