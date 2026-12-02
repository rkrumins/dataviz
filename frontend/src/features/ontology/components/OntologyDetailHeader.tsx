/**
 * OntologyDetailHeader — extracted header component for the detail pane.
 *
 * Two-tier layout:
 *   Tier 1 (always visible): Name + version selector + primary actions
 *   Tier 2 (expandable): Description + metadata dates
 *
 * Toolbar states:
 *   - Draft, no changes: [... menu] [Publish]
 *   - Draft, has changes: [Discard] [Review Changes] [Save All] [Publish]
 *   - Immutable: [... menu] [New Version]
 *
 * Version selector dropdown next to the version badge shows all versions
 * within the same schema lineage.
 */
import { useState, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Lock, PenLine, Loader2, Save, X, ShieldCheck,
  Copy, Download, Upload, Settings, MoreHorizontal,
  CircleDot, Trash2, ChevronDown, ChevronUp, Eye,
  GitBranch, Plus, Database,
  AlertTriangle, BarChart3,
} from 'lucide-react'
import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import * as Popover from '@radix-ui/react-popover'
import { cn } from '@/lib/utils'
import { DateTime } from '@/components/ui/DateTime'
import { HoverTip } from '@/components/ui/HoverTip'
import { PersonChip } from '@/components/ui/PersonChip'
import type { OntologyDefinitionResponse } from '@/services/ontologyDefinitionService'
import type { WorkspaceResponse } from '@/services/workspaceService'
import { OntologyStatusBadge } from './OntologyStatusBadge'
import { useOntologyVersions } from '../hooks/useOntologies'
import { PageContainer } from '@/components/layout/PageContainer'
import { OwnLayerActions } from './OwnLayerActions'
import { ApproveForEveryone } from './ApproveForEveryone'

import { BLOCKED_REASON, type SemanticLayerAccess } from '@/features/ontology/lib/useSemanticLayerAccess'

/** One "who, when" on the layer: the instant (relative, exact on hover) and the person, by name. */
function AuditStamp({ label, at, by, className }: { label: string; at: string | null | undefined; by?: string | null; className?: string }) {
  return (
    <span className={cn('inline-flex items-center gap-1.5 min-w-0', className)}>
      {label} <DateTime at={at} className="font-medium" />
      {by && <>by <PersonChip id={by} size="xs" /></>}
    </span>
  )
}

interface OntologyDetailHeaderProps {
  ontology: OntologyDefinitionResponse
  isImmutable: boolean
  /** Phase 18: when ``false`` (workspace reader), hide every
   *  write-action affordance — Edit / Delete / Publish / Import /
   *  Clone / New Version. Read actions (Export, Find data sources,
   *  Assignments) remain available. */
  /** What this deployment + this user actually allow, for this layer. Mirrors the server's gate
   *  stack — see features/ontology/lib/useSemanticLayerAccess.ts. */
  access: SemanticLayerAccess
  hasPendingChanges: boolean
  isSaving: boolean
  workspaces: WorkspaceResponse[]
  ontologies?: OntologyDefinitionResponse[]
  isAssigning?: boolean
  // Actions
  onDiscard: () => void
  onSave: () => void
  onReviewChanges: () => void
  onValidate: () => void
  onPublish: () => void
  onClone: () => void
  onCreateNewVersion: () => void
  onExport: () => void
  onImport: () => void
  onEditDetails: () => void
  onDelete: () => void
  onFindDataSources?: () => void
  onOpenAssignments?: () => void
}

export function OntologyDetailHeader({
  ontology,
  isImmutable,
  access,
  hasPendingChanges,
  isSaving,
  workspaces,
  onDiscard,
  onSave,
  onReviewChanges,
  onValidate,
  onPublish,
  onClone,
  onCreateNewVersion,
  onExport,
  onImport,
  onEditDetails,
  onDelete,
  onFindDataSources,
  onOpenAssignments,
}: OntologyDetailHeaderProps) {
  const navigate = useNavigate()
  const [expanded, setExpanded] = useState(false)
  const [versionOpen, setVersionOpen] = useState(false)

  const { data: versions } = useOntologyVersions(ontology.id)

  const entityCount = Object.keys(ontology.entityTypeDefinitions ?? {}).length
  const relCount = Object.keys(ontology.relationshipTypeDefinitions ?? {}).length

  // Deployment count — how many data sources use this ontology
  const deployCount = useMemo(() => {
    let count = 0
    for (const ws of workspaces) {
      for (const ds of ws.dataSources ?? []) {
        if (ds.ontologyId === ontology.id) count++
      }
    }
    return count
  }, [workspaces, ontology.id])

  const hasMultipleVersions = versions && versions.length > 1

  return (
    <PageContainer gutter="shell" className="flex-shrink-0 w-full pt-6 pb-0">
      {/* Tier 1: Name + version + primary actions */}
      <div className="flex items-start justify-between mb-1">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-bold tracking-tight text-ink truncate">{ontology.name}</h1>

            {/* Version badge — clickable if multiple versions exist */}
            {hasMultipleVersions ? (
              <Popover.Root open={versionOpen} onOpenChange={setVersionOpen}>
                <Popover.Trigger asChild>
                  <button className={cn(
                    'inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-bold font-mono flex-shrink-0 border cursor-pointer transition-all hover:ring-2 hover:ring-indigo-500/20',
                    ontology.isPublished || ontology.isSystem
                      ? 'bg-emerald-50 dark:bg-emerald-950/20 text-emerald-600 dark:text-emerald-400 border-emerald-200/50 dark:border-emerald-800/40'
                      : 'bg-amber-50 dark:bg-amber-950/20 text-amber-600 dark:text-amber-400 border-amber-200/50 dark:border-amber-800/40',
                  )}>
                    {ontology.isPublished || ontology.isSystem
                      ? <Lock className="w-3 h-3" />
                      : <PenLine className="w-3 h-3" />}
                    v{ontology.version}
                    <ChevronDown className={cn('w-3 h-3 opacity-50 transition-transform', versionOpen && 'rotate-180')} />
                  </button>
                </Popover.Trigger>
                <Popover.Portal>
                  <Popover.Content
                    className="w-[280px] flex flex-col max-h-[var(--radix-popover-content-available-height)] bg-canvas-elevated border border-glass-border rounded-xl shadow-2xl overflow-hidden z-50 animate-in fade-in zoom-in-95"
                    sideOffset={6} collisionPadding={8} align="start"
                  >
                    <div className="px-3 py-2 border-b border-glass-border/50">
                      <div className="flex items-center gap-2">
                        <GitBranch className="w-3.5 h-3.5 text-ink-muted" />
                        <span className="text-xs font-bold text-ink">Version History</span>
                        <span className="text-[10px] text-ink-muted ml-auto">{versions.length} version{versions.length !== 1 ? 's' : ''}</span>
                      </div>
                    </div>
                    <div className="max-h-[300px] min-h-0 flex-1 overflow-y-auto p-1.5">
                      {versions.map(v => {
                        const isCurrent = v.id === ontology.id
                        return (
                          <button
                            key={v.id}
                            onClick={() => {
                              if (!isCurrent) navigate(`/schema/${v.id}`)
                              setVersionOpen(false)
                            }}
                            className={cn(
                              'w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-left transition-all',
                              isCurrent
                                ? 'bg-indigo-500/[0.08] text-indigo-600 dark:text-indigo-400'
                                : 'hover:bg-black/[0.03] dark:hover:bg-white/[0.03] text-ink-secondary',
                            )}
                          >
                            <span className={cn(
                              'inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-bold font-mono border flex-shrink-0',
                              v.isPublished || v.isSystem
                                ? 'bg-emerald-50 dark:bg-emerald-950/20 text-emerald-600 dark:text-emerald-400 border-emerald-200/50 dark:border-emerald-800/40'
                                : 'bg-amber-50 dark:bg-amber-950/20 text-amber-600 dark:text-amber-400 border-amber-200/50 dark:border-amber-800/40',
                            )}>
                              {v.isPublished || v.isSystem ? <Lock className="w-2.5 h-2.5" /> : <PenLine className="w-2.5 h-2.5" />}
                              v{v.version}
                            </span>
                            <div className="flex-1 min-w-0">
                              <span className="text-xs font-medium">
                                {v.isSystem ? 'System' : v.isPublished ? 'Published' : 'Draft'}
                              </span>
                              <p className="text-[10px] text-ink-muted truncate">
                                {v.isPublished && v.publishedAt
                                  ? new Date(v.publishedAt).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
                                  : new Date(v.updatedAt).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
                                }
                              </p>
                            </div>
                            {isCurrent && (
                              <span className="text-[9px] font-bold px-1.5 py-0.5 rounded-full bg-indigo-100 dark:bg-indigo-900/50 text-indigo-500 flex-shrink-0">VIEWING</span>
                            )}
                          </button>
                        )
                      })}
                    </div>
                  </Popover.Content>
                </Popover.Portal>
              </Popover.Root>
            ) : (
              /* Single version — static badge */
              <span className={cn(
                'inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-bold font-mono flex-shrink-0 border',
                ontology.isPublished || ontology.isSystem
                  ? 'bg-emerald-50 dark:bg-emerald-950/20 text-emerald-600 dark:text-emerald-400 border-emerald-200/50 dark:border-emerald-800/40'
                  : 'bg-amber-50 dark:bg-amber-950/20 text-amber-600 dark:text-amber-400 border-amber-200/50 dark:border-amber-800/40',
              )}>
                {ontology.isPublished || ontology.isSystem
                  ? <Lock className="w-3 h-3" />
                  : <PenLine className="w-3 h-3" />}
                v{ontology.version}
              </span>
            )}

            <OntologyStatusBadge ontology={ontology} />

            {/* Why the writes are missing, rather than leaving the reader to wonder. */}
            {access.editingBlockedBy && !ontology.deletedAt && (
              <HoverTip label="You can read this layer, not change it" detail={BLOCKED_REASON[access.editingBlockedBy]}>
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold flex-shrink-0 border border-glass-border text-ink-muted bg-black/[0.03] dark:bg-white/[0.04]">
                  <Eye className="w-3 h-3" />
                  View only
                </span>
              </HoverTip>
            )}

            {/* Deployment badge — opens AssignmentManagerDialog */}
            <button
              onClick={onOpenAssignments}
              className={cn(
                'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-semibold flex-shrink-0 border transition-all hover:shadow-sm',
                deployCount > 0
                  ? 'bg-emerald-50 dark:bg-emerald-950/20 text-emerald-600 dark:text-emerald-400 border-emerald-200/50 dark:border-emerald-800/40 hover:border-emerald-400/60'
                  : 'bg-red-50/50 dark:bg-red-950/10 text-red-600 dark:text-red-400 border-red-200/50 dark:border-red-800/40 hover:border-red-400/60',
              )}
            >
              {deployCount > 0 ? (
                <><Database className="w-3 h-3" />{deployCount} deployment{deployCount !== 1 ? 's' : ''}</>
              ) : (
                <><AlertTriangle className="w-3 h-3" />Not deployed</>
              )}
            </button>

            {hasPendingChanges && (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/10 text-[10px] font-bold text-amber-600 dark:text-amber-400 ring-1 ring-amber-500/20 animate-pulse">
                <CircleDot className="w-2.5 h-2.5" />
                Unsaved
              </span>
            )}
          </div>

          {/* Compact summary — always visible */}
          <div className="flex items-center gap-3 mt-1.5 min-w-0">
            <p className="text-sm text-ink-muted whitespace-nowrap">
              {entityCount} entity type{entityCount !== 1 ? 's' : ''} · {relCount} relationship{relCount !== 1 ? 's' : ''}
            </p>
            <AuditStamp label="Changed" at={ontology.updatedAt} by={ontology.updatedBy} className="text-xs text-ink-muted" />
            <button
              onClick={() => setExpanded(!expanded)}
              aria-expanded={expanded}
              className="flex items-center gap-0.5 text-[11px] text-ink-muted/60 hover:text-ink-muted transition-colors"
            >
              {expanded ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
              {expanded ? 'Less' : 'More'}
            </button>
          </div>

          {access.isOwn && <OwnLayerActions ontology={ontology} access={access} workspaces={workspaces} />}
          {!access.isOwn && <ApproveForEveryone ontology={ontology} />}

          {/* Tier 2: Expandable details */}
          {expanded && (
            <div className="mt-2 space-y-1.5 animate-in slide-in-from-top-1 fade-in duration-150">
              {ontology.description && (
                <p className="text-sm text-ink-secondary max-w-2xl">{ontology.description}</p>
              )}
              <div className="flex items-center gap-x-4 gap-y-1.5 flex-wrap text-[11px] text-ink-muted">
                <AuditStamp label="Created" at={ontology.createdAt} by={ontology.createdBy} />
                <span className="opacity-30">·</span>
                <AuditStamp label="Updated" at={ontology.updatedAt} by={ontology.updatedBy} />
                {ontology.publishedAt && (
                  <>
                    <span className="opacity-30">·</span>
                    <AuditStamp label="Published" at={ontology.publishedAt} by={ontology.publishedBy}
                      className="text-emerald-600 dark:text-emerald-400" />
                  </>
                )}
                <span className="opacity-30">·</span>
                <span>{ontology.scope}</span>
              </div>
            </div>
          )}
        </div>

        {/* Action toolbar */}
        <div className="flex items-center gap-1.5 flex-shrink-0 ml-4">
          {/* Overflow menu — always visible */}
          <DropdownMenu.Root>
            <DropdownMenu.Trigger asChild>
              <button className="flex items-center justify-center w-9 h-9 rounded-xl border border-glass-border hover:border-glass-border-hover hover:bg-black/[0.03] dark:hover:bg-white/[0.03] text-ink-muted hover:text-ink transition-all">
                <MoreHorizontal className="w-4 h-4" />
              </button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content
                className="min-w-[180px] max-h-[var(--radix-dropdown-menu-content-available-height)] overflow-y-auto bg-canvas-elevated border border-glass-border rounded-xl shadow-xl p-1.5 z-50 animate-in fade-in zoom-in-95 data-[side=bottom]:slide-in-from-top-2"
                sideOffset={6}
                collisionPadding={8}
                align="end"
              >
                {access.canEdit && !ontology.isSystem && (
                  <DropdownMenu.Item
                    onClick={onEditDetails}
                    className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-ink-secondary hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer outline-none transition-colors"
                  >
                    <Settings className="w-3.5 h-3.5" />
                    Edit Details
                  </DropdownMenu.Item>
                )}
                <DropdownMenu.Item
                  onClick={hasPendingChanges ? undefined : onValidate}
                  disabled={hasPendingChanges}
                  title={hasPendingChanges ? 'Save or discard your staged changes first — validation runs against the saved layer.' : undefined}
                  className={cn(
                    'flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium outline-none transition-colors',
                    hasPendingChanges
                      ? 'text-ink-muted opacity-50 cursor-not-allowed'
                      : 'text-ink-secondary hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer',
                  )}
                >
                  <ShieldCheck className="w-3.5 h-3.5" />
                  Validate{hasPendingChanges ? ' (save first)' : ''}
                </DropdownMenu.Item>
                {/* Clone creates a new draft ontology — creating answers to its own permission and
                    switch, or it is the maker's own. Off, it says why to those who look after layers. */}
                {access.canClone ? (
                  <DropdownMenu.Item
                    onClick={onClone}
                    className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-ink-secondary hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer outline-none transition-colors"
                  >
                    <Copy className="w-3.5 h-3.5" />
                    Clone (Independent Copy)
                  </DropdownMenu.Item>
                ) : access.cloneBlockedBy && access.cloneBlockedBy !== 'permission' && (
                  <DropdownMenu.Item
                    disabled
                    className="flex items-start gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-ink-muted outline-none cursor-not-allowed max-w-[260px]"
                  >
                    <Copy className="w-3.5 h-3.5 mt-px flex-shrink-0 opacity-60" />
                    <span className="min-w-0">
                      <span className="block opacity-70">Clone (Independent Copy)</span>
                      <span className="block mt-0.5 text-[10px] font-normal leading-snug text-amber-700 dark:text-amber-400">
                        {BLOCKED_REASON[access.cloneBlockedBy]}
                      </span>
                    </span>
                  </DropdownMenu.Item>
                )}
                {onFindDataSources && (
                  <DropdownMenu.Item
                    onClick={onFindDataSources}
                    className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-ink-secondary hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer outline-none transition-colors"
                  >
                    <BarChart3 className="w-3.5 h-3.5" />
                    Find Matching Data Sources
                  </DropdownMenu.Item>
                )}
                <DropdownMenu.Separator className="h-px bg-glass-border/60 my-1" />
                {access.canExport && (
                <DropdownMenu.Item
                    onClick={onExport}
                    className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-ink-secondary hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer outline-none transition-colors"
                  >
                    <Download className="w-3.5 h-3.5" />
                    Export JSON
                  </DropdownMenu.Item>
                )}
                {(access.canImport || access.canImportNew) && (
                  <DropdownMenu.Item
                    onClick={onImport}
                    className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-ink-secondary hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer outline-none transition-colors"
                  >
                    <Upload className="w-3.5 h-3.5" />
                    Import JSON
                  </DropdownMenu.Item>
                )}
                {access.canDelete && !ontology.isSystem && !ontology.isPublished && (
                  <>
                    <DropdownMenu.Separator className="h-px bg-glass-border/60 my-1" />
                    <DropdownMenu.Item
                      onClick={onDelete}
                      className="flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-red-500 hover:text-red-600 hover:bg-red-500/[0.06] cursor-pointer outline-none transition-colors"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                      Delete
                    </DropdownMenu.Item>
                  </>
                )}
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>

          {/* Contextual actions based on state — manage-only. */}
          {access.canEdit && hasPendingChanges && (
            <>
              <button
                onClick={onDiscard}
                className="flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-950/20 transition-all"
              >
                <X className="w-3.5 h-3.5" />
                Discard
              </button>
              <button
                onClick={onReviewChanges}
                className="flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold border border-glass-border hover:border-indigo-300 hover:bg-indigo-500/[0.06] text-ink-secondary hover:text-indigo-600 transition-all"
              >
                <Eye className="w-3.5 h-3.5" />
                Review
              </button>
              <button
                onClick={onSave}
                disabled={isSaving}
                className="flex items-center gap-2 px-5 py-2 rounded-xl text-sm font-bold bg-emerald-500 text-white hover:bg-emerald-600 shadow-md shadow-emerald-500/25 hover:shadow-lg hover:shadow-emerald-500/30 transition-all disabled:opacity-60"
              >
                {isSaving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
                {isSaving ? 'Saving...' : 'Save All'}
              </button>
            </>
          )}

          {/* Assign — prominent CTA next to Publish */}
          {onOpenAssignments && !ontology.deletedAt && (
            <button
              onClick={onOpenAssignments}
              className={cn(
                'flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold transition-all shadow-sm',
                deployCount > 0
                  ? 'bg-emerald-500 text-white hover:bg-emerald-600 shadow-emerald-500/20'
                  : 'bg-gradient-to-r from-emerald-500 to-cyan-500 text-white hover:from-emerald-600 hover:to-cyan-600 shadow-emerald-500/25',
              )}
            >
              <Database className="w-4 h-4" />
              {deployCount > 0 ? `${deployCount} Assigned` : 'Assign'}
            </button>
          )}

          {/* Publish — shown for drafts, manage-only. Disabled while dirty:
              publish runs against the SAVED layer, so publishing with staged
              edits would silently exclude them. The reason is stated inline —
              a title tooltip on a disabled button is undiscoverable. */}
          {access.canPublish && !isImmutable && (
            <div className="flex items-center gap-2">
              {hasPendingChanges && (
                <span className="text-[10px] font-semibold text-amber-600 dark:text-amber-400 whitespace-nowrap">
                  Save changes to publish
                </span>
              )}
              <button
                onClick={onPublish}
                disabled={hasPendingChanges}
                title={hasPendingChanges ? 'Save or discard your staged changes first — publish runs against the saved layer.' : undefined}
                className="flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-gradient-to-r from-indigo-500 to-purple-500 text-white hover:from-indigo-600 hover:to-purple-600 transition-all shadow-md shadow-indigo-500/25 disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:from-indigo-500 disabled:hover:to-purple-500"
              >
                <Upload className="w-4 h-4" />
                Publish
              </button>
            </div>
          )}

          {/* New Version — manage-only. */}
          {access.canEdit && isImmutable && !ontology.deletedAt && (
            <button
              onClick={onCreateNewVersion}
              className="flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-indigo-500 text-white hover:bg-indigo-600 transition-colors shadow-sm shadow-indigo-500/20"
            >
              <Plus className="w-4 h-4" />
              New Version
            </button>
          )}
        </div>
      </div>

    </PageContainer>
  )
}
