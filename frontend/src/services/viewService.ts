/**
 * View Service — thin wrapper over viewApiService.
 *
 * Delegates all persistence to the View API (de-coupled from Context Models).
 * Updates the local schema store as a cache after each operation.
 */

import type { ViewVisibility } from '@/lib/viewVisibility'
import type { ViewConfiguration, ViewLayerConfig, FieldFilter } from '@/types/schema'
import { useSchemaStore } from '@/store/schema'
import * as viewApi from './viewApiService'

// ============================================
// Types
// ============================================

export interface CreateViewRequest {
    name: string
    description?: string
    icon?: string
    layoutType: 'graph' | 'hierarchy' | 'reference'
    layers?: ViewLayerConfig[]
    visibleEntityTypes?: string[]
    visibleRelationshipTypes?: string[]
    fieldFilters?: FieldFilter[]
    workspaceId: string
    dataSourceId?: string
    contextModelId?: string
    contextModelVersion?: number
    visibility?: ViewVisibility
    tags?: string[]
    /** A Context View's `config.coverage`: whether it is meant to show everything in its source. */
    coverage?: 'complete' | 'specialised'
}

export interface UpdateViewRequest {
    name?: string
    description?: string
    icon?: string
    layoutType?: 'graph' | 'hierarchy' | 'reference'
    layers?: ViewLayerConfig[]
    visibleEntityTypes?: string[]
    visibleRelationshipTypes?: string[]
    fieldFilters?: FieldFilter[]
    contextModelId?: string
    contextModelVersion?: number
    visibility?: ViewVisibility
    tags?: string[]
    /** Sent on its own, beside the config (the server writes it over whatever the config says).
     *  Left out, the view keeps its own. */
    coverage?: 'complete' | 'specialised'
}

export interface ViewServiceResult<T> {
    success: boolean
    data?: T
    error?: string
}

// ============================================
// Helpers
// ============================================

/**
 * Build the view config blob from the local request format.
 *
 * `base` — the view's CURRENT full config, passed only on update. When
 * present, `layout.referenceLayout` is preserved VERBATIM rather than
 * rebuilt from `request.layers` — layout goes exclusively through
 * `updateViewLayout` now, so this is the single writer invariant: a plain
 * `updateView` call must never clobber layers/assignments the layout
 * endpoint owns. On create there is no prior layout to preserve, so the
 * request's layers seed it directly (the wizard's immediate follow-up
 * `updateViewLayout` call writes the full layout anyway).
 */
function buildViewConfig(
    request: CreateViewRequest | UpdateViewRequest,
    base?: Record<string, unknown>,
): Record<string, unknown> {
    const baseReferenceLayout = (base?.layout as { referenceLayout?: unknown } | undefined)?.referenceLayout
    // Preserve the base's existing entityScope: this builder rebuilds `content`
    // wholesale, and `content.entityScope` is owned by the layout write (branch
    // overlay when a draft is open). Dropping it here would wipe the published
    // scope on a plain metadata save — a leak when the layout write is going to
    // the overlay rather than the base. Absent on create (no base).
    const baseEntityScope = (base?.content as { entityScope?: unknown } | undefined)?.entityScope
    return {
        // Keys this builder doesn't own — a view's `membership` (what a view made
        // from a query is made of), and whatever comes next — ride along unchanged.
        ...(base ?? {}),
        icon: request.icon ?? 'Layout',
        content: {
            visibleEntityTypes: request.visibleEntityTypes ?? [],
            visibleRelationshipTypes: request.visibleRelationshipTypes ?? [],
            defaultDepth: 5,
            maxDepth: 10,
            ...(baseEntityScope !== undefined ? { entityScope: baseEntityScope } : {}),
        },
        layout: {
            type: request.layoutType,
            graphLayout: request.layoutType === 'graph' ? {
                algorithm: 'dagre',
                direction: 'LR',
                nodeSpacing: 60,
                levelSpacing: 120,
            } : undefined,
            referenceLayout: request.layoutType === 'reference'
                ? (base ? baseReferenceLayout : { layers: request.layers ?? [], assignments: {} })
                : undefined,
            lod: { enabled: false, levels: [] },
        },
        filters: {
            entityTypeFilters: [],
            fieldFilters: request.fieldFilters ?? [],
            searchableFields: [],
            quickFilters: [],
        },
        entityOverrides: {},
    }
}

/**
 * The view to cache after a settings save. PUT /views/{id} writes the
 * Published row but not the layout or scope, so its response carries the
 * base layout. On a draft the store holds the draft's layout, and the canvas
 * saves the store into the draft on its next gesture, so the store's own
 * layout and scope are kept, with the draft they're from (`layoutBranchId`).
 */
function withStoredLayout(viewConfig: ViewConfiguration): ViewConfiguration {
    const existing = useSchemaStore.getState().schema?.views.find((v) => v.id === viewConfig.id)
    if (!existing) return viewConfig
    return {
        ...viewConfig,
        layout: { ...viewConfig.layout, referenceLayout: existing.layout?.referenceLayout },
        content: { ...viewConfig.content, entityScope: existing.content?.entityScope },
        layoutBranchId: existing.layoutBranchId,
    }
}

// ============================================
// View Service Implementation
// ============================================

class ViewServiceImpl {
    /**
     * Create a new view via the View API, then sync to local store.
     */
    async createView(request: CreateViewRequest): Promise<ViewServiceResult<ViewConfiguration>> {
        try {
            const result = await viewApi.createView({
                name: request.name,
                description: request.description,
                contextModelId: request.contextModelId,
                contextModelVersion: request.contextModelVersion,
                workspaceId: request.workspaceId,
                dataSourceId: request.dataSourceId,
                viewType: request.layoutType,
                config: { ...buildViewConfig(request), ...(request.coverage && { coverage: request.coverage }) },
                visibility: request.visibility ?? 'private',
                tags: request.tags,
            })

            const viewConfig = viewApi.viewToViewConfig(result)
            useSchemaStore.getState().addView(viewConfig)

            return { success: true, data: viewConfig }
        } catch (error) {
            return { success: false, error: (error as Error).message }
        }
    }

    /**
     * Update an existing view, then sync to local store.
     *
     * `base` — the view's current full config (e.g. `View.config` from a prior
     * fetch), so `buildViewConfig` can preserve `layout.referenceLayout`
     * verbatim instead of rebuilding it from `request.layers`. Omit only for
     * callers that never touch a reference-layout view.
     */
    async updateView(
        id: string,
        request: UpdateViewRequest,
        base?: Record<string, unknown>,
    ): Promise<ViewServiceResult<ViewConfiguration>> {
        try {
            // The generic PUT rejects `visibility` (it has its own
            // authorization — the publish gate), so the save is split:
            // settings first, then the tier through its endpoint, and
            // only when it actually differs.
            let result = await viewApi.updateView(id, {
                name: request.name,
                description: request.description,
                contextModelId: request.contextModelId,
                contextModelVersion: request.contextModelVersion,
                ...(request.layoutType && { viewType: request.layoutType }),
                config: buildViewConfig(request, base),
                tags: request.tags,
                coverage: request.coverage,
            })

            if (request.visibility && request.visibility !== result.visibility) {
                try {
                    result = await viewApi.updateViewVisibility(id, request.visibility)
                } catch (visError) {
                    // Settings saved; the tier didn't. Cache the saved
                    // half and report precisely.
                    const viewConfig = withStoredLayout(viewApi.viewToViewConfig(result))
                    useSchemaStore.getState().addOrUpdateView(viewConfig)
                    return {
                        success: false,
                        data: viewConfig,
                        error:
                            'Details saved, but visibility could not be ' +
                            `changed: ${(visError as Error).message}`,
                    }
                }
            }

            const viewConfig = withStoredLayout(viewApi.viewToViewConfig(result))
            useSchemaStore.getState().addOrUpdateView(viewConfig)

            return { success: true, data: viewConfig }
        } catch (error) {
            return { success: false, error: (error as Error).message }
        }
    }

    /**
     * Delete a view, then remove from local store.
     */
    async deleteView(id: string): Promise<ViewServiceResult<void>> {
        try {
            await viewApi.deleteView(id)
            useSchemaStore.getState().removeView(id)
            return { success: true }
        } catch (error) {
            return { success: false, error: (error as Error).message }
        }
    }

    /**
     * Get a single view by ID from the API.
     */
    async getView(id: string): Promise<ViewServiceResult<ViewConfiguration>> {
        try {
            const result = await viewApi.getView(id)
            const viewConfig = viewApi.viewToViewConfig(result)
            return { success: true, data: viewConfig }
        } catch (error) {
            return { success: false, error: (error as Error).message }
        }
    }

    /**
     * List all views from the API.
     */
    async listViews(params?: viewApi.ViewListParams): Promise<ViewServiceResult<ViewConfiguration[]>> {
        try {
            const { items } = await viewApi.listViews(params)
            return { success: true, data: items.map(viewApi.viewToViewConfig) }
        } catch (error) {
            return { success: false, error: (error as Error).message }
        }
    }

    /**
     * Duplicate a view.
     */
    async duplicateView(id: string, workspaceId: string, dataSourceId?: string): Promise<ViewServiceResult<ViewConfiguration>> {
        try {
            const getResult = await this.getView(id)
            if (!getResult.success || !getResult.data) {
                return { success: false, error: 'View not found' }
            }

            const sourceView = getResult.data
            return this.createView({
                name: `${sourceView.name} (Copy)`,
                description: sourceView.description,
                icon: sourceView.icon,
                layoutType: sourceView.layout.type as 'graph' | 'hierarchy' | 'reference',
                layers: sourceView.layout.referenceLayout?.layers,
                visibleEntityTypes: sourceView.content.visibleEntityTypes,
                visibleRelationshipTypes: sourceView.content.visibleRelationshipTypes,
                workspaceId,
                dataSourceId,
            })
        } catch (error) {
            return { success: false, error: (error as Error).message }
        }
    }
}

// Export singleton instance
export const viewService = new ViewServiceImpl()

// Export class for testing
export { ViewServiceImpl }
