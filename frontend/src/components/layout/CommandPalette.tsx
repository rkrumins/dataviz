import { useContext, useEffect, useState, useCallback } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { Command } from 'cmdk'
import {
  Search,
  Layers,
  Settings,
  Moon,
  Sun,
  Zap,
  Eye,
  LayoutDashboard,
  History,
  Clock,
  Globe,
  Database,
  FileText,
  LayoutTemplate,
  BookOpen,
  Loader2,
  Upload,
  Bot,
  Plus,
  UserPlus,
  Building2,
  FlaskConical,
} from 'lucide-react'
import { usePersonaStore } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { useBrand } from '@/store/branding'
import { useSchemaStore } from '@/store/schema'
import { useWorkspacesStore } from '@/store/workspaces'
import { useLayoutTemplatesEnabled } from '@/hooks/useLayoutTemplates'
import { useFeature } from '@/store/features'
import { useAnyWorkspacePermission, useNavPermission, usePermission } from '@/store/auth'
import { useSidebarSpec } from '@/store/navCatalogue'
import { usePlayground } from '@/hooks/usePlayground'
import {
  WORKSPACE_REQUESTS_FEATURE, useCanAnswerWorkspaceRequests, useRequestWorkspaceWizard,
} from '@/hooks/useWorkspaceRequests'
import { ViewEditorContext } from './viewEditorContext'
import { useRecentViews } from '@/hooks/useRecentViews'
import { useRecentSearches } from '@/hooks/useRecentSearches'
import { useGlobalSearch, CATEGORY_ORDER, type SearchHit, type SearchCategory } from '@/hooks/useGlobalSearch'
import { CATEGORY_COLORS } from '@/components/dashboard/dashboard-constants'
import { HighlightedText } from '@/components/ui/HighlightedText'
import { Backdrop } from '@/components/ui/Backdrop'
import { wsGradient } from '@/lib/viewUtils'
import { timeAgo } from '@/lib/timeAgo'
import { cn } from '@/lib/utils'
import { formatShortcut } from '@/lib/platform'
import { useAssistantStore } from '@/features/ai-assistant/store/assistantStore'
import { ASSISTANT_SHORTCUT } from '@/features/ai-assistant/lib/useAssistantShortcut'

interface CommandPaletteProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

const CATEGORY_ICONS: Record<SearchCategory, React.ComponentType<{ className?: string }>> = {
  Page: FileText,
  Workspace: Globe,
  'Data Source': Database,
  View: Eye,
  Template: LayoutTemplate,
  'Semantic Layer': BookOpen,
  Setting: Settings,
  Doc: BookOpen,
}

const CATEGORY_HEADINGS: Record<SearchCategory, string> = {
  Page: 'Pages',
  Workspace: 'Workspaces',
  'Data Source': 'Data Sources',
  View: 'Views',
  Template: 'Templates',
  'Semantic Layer': 'Semantic Layers',
  Setting: 'Settings & Admin',
  Doc: 'Docs & Guides',
}

/** The palette's own query history — the Explorer box keeps its own list. */
const PALETTE_RECENTS_KEY = 'nexus.palette.recentSearches'

/**
 * The ⌘K shell. It is mounted for the whole session, so it holds nothing
 * but the shortcut: every hook the palette needs lives in the dialog
 * below and starts only when the dialog does.
 */
export function CommandPalette({ open, onOpenChange }: CommandPaletteProps) {
  // Keyboard shortcut to open / close
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        // A closed palette must not take the chord out of a field
        // somebody is typing in. Once open, focus is the palette's own
        // input, so the same chord still closes it.
        if (!open && isTypingTarget(e.target)) return
        e.preventDefault()
        onOpenChange(!open)
      }
      if (e.key === 'Escape' && open) {
        onOpenChange(false)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [open, onOpenChange])

  const close = useCallback(() => onOpenChange(false), [onOpenChange])

  return open ? <CommandPaletteDialog onClose={close} /> : null
}

/** Same guard as AppLayout's "?" shortcut: never steal a keystroke. */
function isTypingTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null
  const tag = el?.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || !!el?.isContentEditable
}

function CommandPaletteDialog({ onClose }: { onClose: () => void }) {
  const brand = useBrand()
  const [search, setSearch] = useState('')
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const { toggleMode, mode } = usePersonaStore()
  const { setTheme, theme, toggleSidebar } = usePreferencesStore()
  const templatesOn = useLayoutTemplatesEnabled()
  const assistantOn = useFeature('aiAssistantEnabled')

  // Actions, each offered only to someone it would work for. On a workspace's own
  // page, the ones that act on a workspace act on that one.
  const wsHere = pathname.match(/^\/workspaces\/([^/]+)/)?.[1] ?? null
  const viewEditor = useContext(ViewEditorContext)
  const canCreateViewHere = usePermission('workspace:view:create', wsHere)
  const canCreateViews = useAnyWorkspacePermission('workspace:view:create')
  const createViewHere = !!wsHere && canCreateViewHere
  const canInviteHere = usePermission('workspace:members:add', wsHere)
  const requestsOn = useFeature(WORKSPACE_REQUESTS_FEATURE)
  const canCreateWorkspace = useCanAnswerWorkspaceRequests()
  const openRequestWizard = useRequestWorkspaceWizard((s) => s.openWizard)
  const playgroundAllowed = useNavPermission(useSidebarSpec('playground'))
  const playground = usePlayground().data
  const playgroundOpen = playgroundAllowed && !!playground?.enabled && !!playground.exists

  // Workspaces (for the zero-search "Switch Workspace" group)
  const workspaces = useWorkspacesStore((s) => s.workspaces)
  const activeWorkspaceId = useWorkspacesStore((s) => s.activeWorkspaceId)
  const wsSetActive = useWorkspacesStore((s) => s.setActiveWorkspace)
  const setActiveDataSource = useWorkspacesStore((s) => s.setActiveDataSource)
  const setActiveView = useSchemaStore((s) => s.setActiveView)

  // Recent views (zero-search state)
  const { recent } = useRecentViews()
  const { recents: recentSearches, record: recordRecentSearch, clear: clearRecentSearches } =
    useRecentSearches(PALETTE_RECENTS_KEY)

  // Unified ranked search across all top-level entities, including views
  // from the API — fixes the bug where the palette only saw views loaded
  // into `schemaStore.schema?.views` for the active scope. `appWide` adds
  // the product itself: its pages, its settings, its documentation.
  const searchResult = useGlobalSearch(search, { appWide: true })
  const isZeroSearch = search.trim() === ''
  const hasEntityHits = !isZeroSearch && CATEGORY_ORDER.some(c => searchResult.byCategory[c].length > 0)

  const handleSelectHit = useCallback((hit: SearchHit) => {
    if (search.trim()) recordRecentSearch(search)
    switch (hit.category) {
      case 'Page':
      case 'Setting':
        navigate(hit.path)
        break
      case 'Doc':
        navigate(hit.href)
        break
      case 'Workspace':
        wsSetActive(hit.workspace.id)
        navigate(`/workspaces/${hit.workspace.id}`)
        break
      case 'Data Source':
        // A catalogued source has a page of its own; anything else is
        // only reachable through the workspace that holds it.
        if (hit.dataSource.catalogItemId) {
          navigate(`/datasources/${hit.dataSource.catalogItemId}`)
          break
        }
        wsSetActive(hit.workspace.id)
        setActiveDataSource(hit.dataSource.id)
        navigate(`/workspaces/${hit.workspace.id}`)
        break
      case 'View':
        setActiveView(hit.view.id)
        navigate(`/views/${hit.view.id}`)
        break
      case 'Semantic Layer':
        navigate(`/schema/${hit.ontology.id}`)
        break
      case 'Template':
        navigate(`/templates/${hit.template.id}`)
        break
    }
    onClose()
  }, [search, recordRecentSearch, navigate, wsSetActive, setActiveDataSource, setActiveView, onClose])

  const handleAction = useCallback((action: string) => {
    if (action.startsWith('navigate:')) {
      navigate(action.replace('navigate:', ''))
      onClose()
      return
    }
    if (action.startsWith('go-to-view:')) {
      const viewId = action.replace('go-to-view:', '').split('|')[0]
      navigate(`/views/${viewId}`)
      onClose()
      return
    }
    if (action.startsWith('switch-workspace:')) {
      const wsId = action.replace('switch-workspace:', '')
      wsSetActive(wsId)
      navigate(`/explorer?workspace=${encodeURIComponent(wsId)}`)
      onClose()
      return
    }
    switch (action) {
      case 'create-view': viewEditor?.openViewEditor(undefined, createViewHere && wsHere ? { workspaceId: wsHere } : undefined); break
      case 'request-workspace': openRequestWizard(); break
      case 'toggle-persona': toggleMode(); break
      case 'theme-light': setTheme('light'); break
      case 'theme-dark': setTheme('dark'); break
      case 'theme-system': setTheme('system'); break
      case 'toggle-sidebar': toggleSidebar(); break
    }
    onClose()
  }, [toggleMode, setTheme, toggleSidebar, navigate, wsSetActive, onClose, viewEditor, createViewHere, wsHere, openRequestWizard])

  return (
    <>
    <Backdrop open={true} onClick={onClose} zClassName="z-[100]" className="bg-black/50" />
    <div className="fixed inset-0 z-[100] pointer-events-none">
      {/* Command Dialog */}
      <div className="absolute inset-x-0 top-[15%] flex justify-center px-4">
        <div className="relative w-full max-w-2xl pointer-events-auto">
          {/* Soft gradient halo to echo the Hero search aesthetic */}
          <div className="absolute -inset-1 rounded-3xl blur-md bg-gradient-to-r from-accent-business/30 via-accent-explore/20 to-accent-lineage/30 opacity-80 pointer-events-none" />
          <Command
            className={cn(
              "relative w-full rounded-2xl overflow-hidden",
              "glass-panel shadow-2xl border border-accent-business/40",
              "animate-slide-up"
            )}
            loop
            shouldFilter={false}
          >
            {/* Search Input */}
            <div className="flex items-center gap-3 px-4 py-3 border-b border-glass-border">
              <Search className="w-5 h-5 text-accent-business" />
              <Command.Input
                value={search}
                onValueChange={setSearch}
                placeholder="Search pages, views, workspaces, docs…"
                className={cn(
                  "flex-1 bg-transparent text-base",
                  "placeholder:text-ink-muted",
                  "focus:outline-none"
                )}
                autoFocus
              />
              {searchResult.isLoading && (
                <Loader2 className="w-4 h-4 text-ink-muted/60 animate-spin" />
              )}
              <kbd className="kbd">ESC</kbd>
            </div>

            {/* Command List */}
            <Command.List className="max-h-[460px] overflow-y-auto custom-scrollbar p-2">
              <Command.Empty className="py-8 text-center text-ink-muted text-sm">
                No results for "{search}".
              </Command.Empty>

              {/* Inline hint when query yields no entities but commands remain available */}
              {!isZeroSearch && !hasEntityHits && !searchResult.isLoading && (
                <div className="px-3 py-3 mb-1 text-xs text-ink-muted border border-glass-border rounded-lg bg-black/[0.02] dark:bg-white/[0.02]">
                  No matching pages, views, workspaces, data sources, or docs. Try a different keyword, or use a command below.
                </div>
              )}

              {/* Entity hits — Views, Workspaces, Data Sources, Templates, Semantic Layers */}
              {hasEntityHits && CATEGORY_ORDER.map(category => {
                const hits = searchResult.byCategory[category]
                if (hits.length === 0) return null
                const total = searchResult.totalByCategory[category]
                const heading = total > hits.length
                  ? `${CATEGORY_HEADINGS[category]} (${total})`
                  : CATEGORY_HEADINGS[category]
                return (
                  <Command.Group key={category} heading={heading}>
                    {hits.map(hit => (
                      <EntityHitRow
                        key={hit.id}
                        hit={hit}
                        query={searchResult.query}
                        onSelect={() => handleSelectHit(hit)}
                      />
                    ))}
                    {category === 'View' && (searchResult.viewsHasMore || total > hits.length) && (
                      <CommandItem
                        icon={Eye}
                        label={`Show all ${total} in Explorer →`}
                        onSelect={() => handleAction(
                          `navigate:/explorer?q=${encodeURIComponent(searchResult.query)}`
                        )}
                      />
                    )}
                  </Command.Group>
                )
              })}

              {/* Recent Searches — zero-search state only. Lets users re-run a prior query. */}
              {isZeroSearch && recentSearches.length > 0 && (
                <Command.Group
                  heading={
                    <span className="flex items-center justify-between w-full">
                      <span>Recent Searches</span>
                      <button
                        type="button"
                        onMouseDown={e => { e.preventDefault(); clearRecentSearches() }}
                        className="text-[10px] font-medium text-ink-muted hover:text-accent-business transition-colors"
                      >
                        Clear
                      </button>
                    </span>
                  }
                >
                  {recentSearches.map(q => (
                    <Command.Item
                      key={`recent-search-${q}`}
                      value={`search-history ${q}`}
                      onSelect={() => setSearch(q)}
                      className={cn(
                        "flex items-center gap-3 px-3 py-2.5 rounded-lg cursor-pointer",
                        "data-[selected=true]:bg-accent-business/10",
                        "transition-colors duration-100"
                      )}
                    >
                      <div className="w-8 h-8 rounded-xl border border-glass-border bg-black/5 dark:bg-white/5 flex items-center justify-center">
                        <Clock className="w-4 h-4 text-ink-muted" />
                      </div>
                      <div className="flex-1 min-w-0">
                        <p className="text-sm text-ink truncate">{q}</p>
                      </div>
                    </Command.Item>
                  ))}
                </Command.Group>
              )}

              {/* Recent Views — zero-search state only */}
              {isZeroSearch && recent.length > 0 && (
                <Command.Group heading="Recent Views">
                  {recent.map((entry) => (
                    <Command.Item
                      key={`recent-${entry.viewId}`}
                      value={`recent ${entry.viewName}`}
                      onSelect={() => handleAction(`go-to-view:${entry.viewId}`)}
                      className={cn(
                        "flex items-center gap-3 px-3 py-2.5 rounded-lg cursor-pointer",
                        "data-[selected=true]:bg-accent-business/10",
                        "transition-colors duration-100"
                      )}
                    >
                      <div className="w-8 h-8 rounded-lg flex items-center justify-center bg-black/5 dark:bg-white/5">
                        <History className="w-4 h-4 text-ink-secondary" />
                      </div>
                      <div className="flex-1 min-w-0">
                        <p className="text-sm font-medium text-ink truncate">{entry.viewName}</p>
                        <p className="text-xs text-ink-muted truncate">
                          {timeAgo(entry.visitedAt)}
                          {entry.workspaceName && ` · ${entry.workspaceName}`}
                        </p>
                      </div>
                    </Command.Item>
                  ))}
                </Command.Group>
              )}

              {/* Switch Workspace — zero-search state only, when >1 workspace */}
              {isZeroSearch && workspaces.length > 1 && (
                <Command.Group heading="Switch Workspace">
                  {workspaces.map((ws, i) => {
                    const isActive = ws.id === activeWorkspaceId
                    const dsCount = ws.dataSources?.length ?? 0
                    return (
                      <Command.Item
                        key={`ws-${ws.id}`}
                        value={`workspace ${ws.name}`}
                        onSelect={() => handleAction(`switch-workspace:${ws.id}`)}
                        className={cn(
                          "flex items-center gap-3 px-3 py-2.5 rounded-lg cursor-pointer",
                          "data-[selected=true]:bg-accent-business/10",
                          "transition-colors duration-100"
                        )}
                      >
                        <div className={cn(
                          "w-8 h-8 rounded-lg flex items-center justify-center text-xs font-bold text-white",
                          `bg-gradient-to-br ${wsGradient(i)}`
                        )}>
                          {ws.name.charAt(0).toUpperCase()}
                        </div>
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium text-ink">
                            {ws.name}
                            {isActive && (
                              <span className="ml-2 text-2xs text-accent-business font-normal">(active)</span>
                            )}
                          </p>
                          <p className="text-xs text-ink-muted">
                            {dsCount} data source{dsCount !== 1 ? 's' : ''}
                          </p>
                        </div>
                      </Command.Item>
                    )
                  })}
                </Command.Group>
              )}

              {/* Quick Actions — always shown */}
              <Command.Group heading="Quick Actions">
                {assistantOn && (
                  <CommandItem
                    icon={Bot}
                    label={isZeroSearch ? 'Ask the assistant' : `Ask the assistant “${search.trim()}”`}
                    description="Questions about your data or how to use the product, answered with their evidence"
                    shortcut={ASSISTANT_SHORTCUT}
                    onSelect={() => {
                      useAssistantStore.getState().openAssistant(isZeroSearch ? undefined : { context: { prompt: search.trim() } })
                      onClose()
                    }}
                  />
                )}
                <CommandItem
                  icon={mode === 'business' ? Zap : Layers}
                  label={`Switch to ${mode === 'business' ? 'Technical' : 'Business'} View`}
                  description={mode === 'business'
                    ? 'Every tool on every row, with each entity’s identifier (its data source’s identifier property, or its URN) under its name'
                    : 'The essentials: fewer tools on screen, and names only'}
                  shortcut="mod+/"
                  onSelect={() => handleAction('toggle-persona')}
                />
                {viewEditor && (createViewHere || canCreateViews) && (
                  <CommandItem
                    icon={Plus}
                    label="Create a view"
                    description={createViewHere
                      ? 'A map, a hierarchy or a table — in this workspace'
                      : 'A map, a hierarchy or a table of your data'}
                    onSelect={() => handleAction('create-view')}
                  />
                )}
                {wsHere && canInviteHere && (
                  <CommandItem
                    icon={UserPlus}
                    label="Invite people to this workspace"
                    description="Add teammates as viewers or editors"
                    onSelect={() => handleAction(`navigate:/workspaces/${wsHere}?tab=members`)}
                  />
                )}
                {requestsOn && !canCreateWorkspace && (
                  <CommandItem
                    icon={Building2}
                    label="Request a workspace"
                    description="Ask the platform team for a workspace of your own"
                    onSelect={() => handleAction('request-workspace')}
                  />
                )}
                {playgroundOpen && (
                  <CommandItem
                    icon={FlaskConical}
                    label="Open the Playground"
                    description="Build graphs and try ideas, apart from production"
                    onSelect={() => handleAction('navigate:/playground')}
                  />
                )}
                {templatesOn && (
                  <>
                    <CommandItem
                      icon={LayoutTemplate}
                      label="New layout template"
                      description="Shape layers to start Context Views from"
                      onSelect={() => handleAction('navigate:/templates?new=1')}
                    />
                    <CommandItem
                      icon={Upload}
                      label="Import a layout template"
                      description="From a .layout-template.json file"
                      onSelect={() => handleAction('navigate:/templates?import=1')}
                    />
                  </>
                )}
              </Command.Group>

              {/* Navigation — always shown */}
              <Command.Group heading="Navigation">
                <CommandItem
                  icon={LayoutDashboard}
                  label="Go to Dashboard"
                  description="Open the dashboard"
                  onSelect={() => handleAction('navigate:/dashboard')}
                />
                <CommandItem
                  icon={Eye}
                  label="Browse Views"
                  description="Discover and explore all views"
                  onSelect={() => handleAction('navigate:/explorer')}
                />
                {templatesOn && (
                  <CommandItem
                    icon={LayoutTemplate}
                    label="Browse templates"
                    description="Every layer layout you can start a view from"
                    onSelect={() => handleAction('navigate:/templates')}
                  />
                )}
              </Command.Group>

              {/* Help & Docs — the User Guide, searchable from anywhere */}
              <Command.Group heading="Help & Docs">
                <CommandItem
                  icon={BookOpen}
                  label="Open the User Guide"
                  description="Browse every guide article"
                  onSelect={() => handleAction('navigate:/guide')}
                />
              </Command.Group>

              {/* Settings — always shown */}
              <Command.Group heading="Settings">
                <CommandItem
                  icon={theme === 'dark' ? Moon : Sun}
                  label="Toggle Theme"
                  description={`Current: ${theme}`}
                  onSelect={() => handleAction(theme === 'dark' ? 'theme-light' : 'theme-dark')}
                />
                <CommandItem
                  icon={Settings}
                  label="Open Settings"
                  description="Customize your experience"
                  onSelect={() => handleAction('navigate:/me/account')}
                />
              </Command.Group>
            </Command.List>

            {/* Footer */}
            <div className="px-4 py-2 border-t border-glass-border flex items-center justify-between gap-4 text-2xs text-ink-muted">
              <div className="flex items-center gap-4">
                <span className="flex items-center gap-1">
                  <kbd className="kbd">↑↓</kbd> Navigate
                </span>
                <span className="flex items-center gap-1">
                  <kbd className="kbd">↵</kbd> Select
                </span>
                <span className="flex items-center gap-1">
                  <kbd className="kbd">ESC</kbd> Close
                </span>
              </div>
              {pathname.startsWith('/views/') && (
                <span className="min-w-0 truncate">Looking for data in this view? Press / on the canvas.</span>
              )}
              <span className="shrink-0">Powered by {brand.shortName}</span>
            </div>
          </Command>
        </div>
      </div>
    </div>
    </>
  )
}

interface EntityHitRowProps {
  hit: SearchHit
  query: string
  onSelect: () => void
}

function EntityHitRow({ hit, query, onSelect }: EntityHitRowProps) {
  const Icon = CATEGORY_ICONS[hit.category]
  return (
    <Command.Item
      value={`${hit.category} ${hit.id} ${hit.name} ${hit.description ?? ''}`}
      onSelect={onSelect}
      className={cn(
        "flex items-center gap-3 px-3 py-2.5 rounded-lg cursor-pointer",
        "data-[selected=true]:bg-accent-business/10",
        "transition-colors duration-100 group/hit"
      )}
    >
      <div className={cn(
        'w-8 h-8 rounded-xl border flex items-center justify-center shrink-0',
        CATEGORY_COLORS[hit.category]
      )}>
        <Icon className="w-4 h-4" />
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium text-ink truncate">
          <HighlightedText text={hit.name} query={query} />
        </p>
        {hit.description && (
          <p className="text-xs text-ink-muted truncate">
            <HighlightedText text={hit.description} query={query} />
          </p>
        )}
      </div>
      <span className={cn(
        'text-[9px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded-full border shrink-0',
        CATEGORY_COLORS[hit.category]
      )}>
        {hit.category}
      </span>
    </Command.Item>
  )
}

interface CommandItemProps {
  icon: React.ComponentType<{ className?: string }>
  label: string
  description?: string
  /** `"mod+/"`-style: one key cap per key, written the way this platform writes it (⌘ / Ctrl). */
  shortcut?: string
  onSelect: () => void
}

function CommandItem({ icon: Icon, label, description, shortcut, onSelect }: CommandItemProps) {
  return (
    <Command.Item
      onSelect={onSelect}
      className={cn(
        "flex items-center gap-3 px-3 py-2.5 rounded-lg cursor-pointer",
        "data-[selected=true]:bg-accent-business/10",
        "transition-colors duration-100"
      )}
    >
      <div className={cn(
        "w-8 h-8 rounded-lg flex items-center justify-center",
        "bg-black/5 dark:bg-white/5"
      )}>
        <Icon className="w-4 h-4 text-ink-secondary" />
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium text-ink">{label}</p>
        {description && (
          <p className="text-xs text-ink-muted truncate">{description}</p>
        )}
      </div>
      {shortcut && (
        <div className="flex items-center gap-1">
          {shortcut.split('+').map((key, i) => (
            <kbd key={i} className="kbd">{formatShortcut(key)}</kbd>
          ))}
        </div>
      )}
    </Command.Item>
  )
}
