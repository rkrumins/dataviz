/**
 * Root layout component for the app. Wraps all routes with:
 * - Auth guard
 * - ReactFlowProvider
 * - Schema/graph initialization
 * - TopBar, SidebarNav, and React Router Outlet
 *
 * Refactored from AppShell + App.tsx to support route-based navigation.
 */
import { useEffect, useState } from 'react'
import { Outlet, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { AlertTriangle, Home } from 'lucide-react'
import { TopBar } from './TopBar'
import { GlobalAnnouncementBanner } from './GlobalAnnouncementBanner'
import { SidebarNav } from './SidebarNav'
import { CommandPalette } from './CommandPalette'
import { HelpPanel } from '@/components/help/HelpPanel'
import { RequestWorkspaceWizardHost } from '@/components/workspace-requests/RequestWorkspaceWizard'
import { AskForDataWizardHost } from '@/components/data-requests/AskForDataWizard'
import { DiscussionsDrawerHost } from '@/features/discussions/DiscussionsDrawer'
import { useHelpPanelStore } from '@/store/helpPanel'
import { usePersonaStore } from '@/store/persona'
import { hasPrimaryModifier } from '@/lib/platform'
import { ViewWizard } from '@/components/views/ViewWizard'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { useAuthStore } from '@/store/auth'
import { usePreferencesStore } from '@/store/preferences'
import { useSchemaStore } from '@/store/schema'
import { listViews, viewToViewConfig } from '@/services/viewApiService'
import { useWorkspacesStore } from '@/store/workspaces'
import { useBackendRecovery } from '@/hooks/useBackendRecovery'
import { useAppliedTheme } from '@/hooks/useAppliedTheme'
import { useApplyLineageDirectionColors } from '@/hooks/useLineageDirectionColors'
import { useSectionTelemetry } from '@/hooks/useSectionTelemetry'
import { ViewEditorContext, useViewEditorModal, type ViewEditorOpenOptions } from './viewEditorContext'
import { NotificationStack } from '@/components/ui/notifications'
import { ExportTray } from '@/features/import-export/ExportTray'
import { ImportTray } from '@/features/import-export/ImportTray'
import { AccessDeniedModal } from '@/components/auth/AccessDeniedModal'
import { useFeature } from '@/store/features'
import { TourOverlay } from '@/features/tour/TourOverlay'
import { TourLauncher } from '@/features/tour/TourLauncher'
import { useTourDeepLink } from '@/features/tour/useTourDeepLink'
import { useInviteWelcome } from '@/hooks/useInviteWelcome'
import { AssistantLauncher } from '@/features/ai-assistant/components/AssistantLauncher'
import { AssistantRail } from '@/features/ai-assistant/components/AssistantRail'
import { useAssistantShortcut } from '@/features/ai-assistant/lib/useAssistantShortcut'

export { useViewEditorModal }

export function AppLayout() {
  const status = useAuthStore((s) => s.status)
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const passwordChangeRequired = useAuthStore((s) => s.user?.passwordChangeRequired ?? false)
  const location = useLocation()
  // Selector subscriptions (not whole-store) so this always-mounted shell
  // only re-renders when these specific fields change, not on every
  // unrelated preference write (sidebar collapse, pinned views, …).
  const reducedMotion = usePreferencesStore((s) => s.reducedMotion)
  const toursEnabled = useFeature('toursEnabled')
  const aiAssistantEnabled = useFeature('aiAssistantEnabled')

  // Launch a tour from ?tour=<id> (deep-links from docs / announcements).
  useTourDeepLink()

  // An invited user arrives already signed in and with no idea what any of
  // this is. Open the Getting Started hub once, on that first landing.
  useInviteWelcome()

  // View editor state
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false)
  const [viewEditorOpen, setViewEditorOpen] = useState(false)
  const [editingViewId, setEditingViewId] = useState<string | undefined>()
  const [initialScope, setInitialScope] = useState<ViewEditorOpenOptions>({})

  const openViewEditor = (viewId?: string, options?: ViewEditorOpenOptions) => {
    setEditingViewId(viewId)
    setInitialScope(options ?? {})
    setViewEditorOpen(true)
  }
  const closeViewEditor = () => {
    setViewEditorOpen(false)
    setEditingViewId(undefined)
    setInitialScope({})
  }

  // Auto-recover data when backend comes back from an outage
  useBackendRecovery()

  // Load views from the API into the schema store cache: the newest page of the
  // views the reader can open (no workspace filter), so cross-workspace links
  // resolve without a request. Not every view: a deep link to an older one
  // fetches it (useViewNavigation), and no count may come from it.
  const activeWorkspaceId = useWorkspacesStore(s => s.activeWorkspaceId)
  useEffect(() => {
    // Not while a password change is pending: the API refuses the read,
    // and the refusal would reload the page on its way to the change
    // screen this layout is already redirecting to.
    if (!isAuthenticated || passwordChangeRequired) return

    const loadViews = async () => {
      try {
        const { items } = await listViews()
        // Single set() call — avoids N sequential Zustand updates that can
        // overwhelm useSyncExternalStore subscribers during mount.
        useSchemaStore.getState().upsertViews(items.map(viewToViewConfig))
      } catch (err) {
        console.error('[AppLayout] Failed to load views from API:', err)
      }
    }
    loadViews()
  }, [isAuthenticated, passwordChangeRequired])

  // Applies the theme preference to <html class="dark">. See
  // useAppliedTheme for the anti-jank details — routes outside this layout
  // (e.g. /docs, /guide) call the same hook directly since this effect only
  // runs where AppLayout is mounted.
  useAppliedTheme()

  // Mirror the reduced-motion preference onto <html> so the CSS calm-mode
  // block (globals.css) can quiet always-on keyframes. Framer animations are
  // gated separately by <MotionConfig> in main.tsx.
  useEffect(() => {
    document.documentElement.classList.toggle('reduce-motion', reducedMotion)
  }, [reducedMotion])

  // The reader's lineage direction colours onto <html> — every surface that
  // colours incoming / outgoing lineage reads them from there.
  useApplyLineageDirectionColors()

  // Where in the app people go, for People analytics: one signal per section
  // change. Signed-in only — the endpoint records who did it.
  useSectionTelemetry(isAuthenticated && !passwordChangeRequired)

  // Global "?" shortcut toggles the Help drawer — ignored while typing in a
  // field so it never steals a literal question mark.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '?') return
      const el = e.target as HTMLElement | null
      const tag = el?.tagName
      if (
        tag === 'INPUT' ||
        tag === 'TEXTAREA' ||
        tag === 'SELECT' ||
        el?.isContentEditable
      ) {
        return
      }
      e.preventDefault()
      useHelpPanelStore.getState().toggleHelp()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  // Global ⌘J (Ctrl-J elsewhere) opens and closes the AI assistant, while it is switched on.
  useAssistantShortcut(aiAssistantEnabled)

  // Global ⌘/ (Ctrl-/ elsewhere) switches Business / Technical names: the shortcut the command
  // palette and the top bar's toggle advertise. Not from inside a field either, where a code
  // editor's ⌘/ is its own "comment line". A held key switches once, not back and forth.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '/' || !hasPrimaryModifier(e) || e.altKey || e.repeat) return
      const el = e.target as HTMLElement | null
      const tag = el?.tagName
      if (
        tag === 'INPUT' ||
        tag === 'TEXTAREA' ||
        tag === 'SELECT' ||
        el?.isContentEditable
      ) {
        return
      }
      e.preventDefault()
      usePersonaStore.getState().toggleMode()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  // While the cookie is being validated against the server, render a
  // neutral loader. This prevents a flash of /login on cold reload when
  // the user is in fact authenticated.
  if (status === 'idle' || status === 'loading') {
    return <BootLoader />
  }

  if (!isAuthenticated) {
    // With the way back: a session that ended mid-task signs in again
    // onto the same page, not the home screen.
    const here = location.pathname + location.search
    return <Navigate to={here === '/' ? '/login' : `/login?next=${encodeURIComponent(here)}`} replace />
  }

  // A password somebody else chose — at install, or an administrator —
  // has to be replaced before anything else. The API holds every other
  // request regardless; going straight to the change screen spares the
  // person a page that loads only to be refused.
  if (passwordChangeRequired) {
    return <Navigate to="/password-change-required" replace />
  }

  return (
    <ViewEditorContext.Provider value={{ openViewEditor, closeViewEditor }}>
      <div className="h-full w-full flex flex-col overflow-hidden bg-canvas">
        <GlobalAnnouncementBanner />
        <TopBar onOpenCommandPalette={() => setCommandPaletteOpen(true)} />

        <div className="flex-1 flex overflow-hidden">
          <SidebarNav />

          <main
            className="flex-1 relative overflow-hidden"
          >
            <ErrorBoundary
              resetKeys={[activeWorkspaceId]}
              fallback={(error, reset) => (
                <PageError error={error} onReset={reset} />
              )}
            >
              <Outlet />
            </ErrorBoundary>
          </main>

          {/* The AI assistant: a rail in the row, so it pushes the page rather than covering it. */}
          {aiAssistantEnabled && <AssistantRail />}
        </div>

        <CommandPalette
          open={commandPaletteOpen}
          onOpenChange={setCommandPaletteOpen}
        />

        <ViewWizard
          mode={editingViewId ? 'edit' : 'create'}
          viewId={editingViewId}
          isOpen={viewEditorOpen}
          onClose={closeViewEditor}
          onComplete={() => closeViewEditor()}
          initialWorkspaceId={initialScope.workspaceId}
          initialDataSourceId={initialScope.dataSourceId}
          journey={initialScope.journey}
          initialProviderId={initialScope.providerId}
          importFile={initialScope.importFile}
          importIntoViewId={initialScope.importIntoViewId}
          importUploadId={initialScope.importUploadId}
          initialTemplateId={initialScope.templateId}
        />

        <HelpPanel />
        {/* Asking for a workspace of your own: opened from the Playground, the Dashboard, Workspaces. */}
        <RequestWorkspaceWizardHost />
        {/* Asking for data to be connected to a workspace: from its Data → Sources and Overview. */}
        <AskForDataWizardHost />
        {/* Questions about a view or a data source: its Questions button, the canvas, the Inbox. */}
        <DiscussionsDrawerHost />
        {/* The assistant's bubble, bottom right — under the export tray, which starts above it. */}
        {aiAssistantEnabled && <AssistantLauncher />}
        {/* The exports the server prepares, followed and downloaded wherever the person goes. */}
        <ExportTray />
        {/* The imports running on the server, wherever the person goes; above the exports. */}
        <ImportTray />
        <NotificationStack />
        <AccessDeniedModal />

        {/* Guided tours — experimental, gated by the toursEnabled feature flag */}
        {toursEnabled && <TourOverlay />}
        {toursEnabled && <TourLauncher />}
      </div>
    </ViewEditorContext.Provider>
  )
}

function BootLoader() {
  return (
    <div className="h-full w-full flex items-center justify-center bg-canvas">
      <div className="w-8 h-8 border-2 border-ink-muted/30 border-t-accent-lineage rounded-full animate-spin" />
    </div>
  )
}

function PageError({ error, onReset }: { error: Error; onReset: () => void }) {
  const navigate = useNavigate()
  return (
    <div className="w-full h-full flex overflow-y-auto bg-canvas p-6">
      <div className="m-auto flex flex-col items-center gap-4 max-w-lg text-center">
        <div className="w-14 h-14 rounded-full bg-red-100 dark:bg-red-950/40 flex items-center justify-center">
          <AlertTriangle className="w-7 h-7 text-red-500" />
        </div>
        <h2 className="text-xl font-semibold text-ink">Something went wrong</h2>
        <p className="text-sm text-ink-muted">{error.message}</p>
        <div className="flex items-center gap-3">
          <button
            onClick={onReset}
            className="px-4 py-2 rounded-lg bg-surface-elevated border border-border text-sm font-medium text-ink hover:bg-surface-hover transition-colors"
          >
            Try again
          </button>
          <button
            onClick={() => { onReset(); navigate('/dashboard') }}
            className="flex items-center gap-2 px-4 py-2 rounded-lg bg-accent-lineage text-white text-sm font-medium hover:bg-accent-lineage/90 transition-colors"
          >
            <Home className="w-4 h-4" />
            Dashboard
          </button>
        </div>
      </div>
    </div>
  )
}
