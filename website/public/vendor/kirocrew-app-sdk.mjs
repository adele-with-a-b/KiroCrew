// Vendor stub: re-exports @kirocrew/app-sdk from the host.
const m = window.__kirocrew_modules?.['@kirocrew/app-sdk']
if (!m) throw new Error('[vendor/kirocrew-app-sdk] Host modules not initialized.')
export const {
  useAppApi, useAppEvents, useTheme, useAppInfo, useNavigate, useNotify,
  useNavBadge, useAppNotifications, useChatLauncher, AppApiProvider,
  useImeGuard, useLanguageGeneration, activeLocale,
  fmtNumber, fmtCurrency, fmtDate, fmtTime, fmtDateTime, fmtRelative, compareText,
  // The App Kit seam level, so an app can feature-detect what this host provides.
  APP_SDK_LEVEL,
  // An app's own origin on the dashboard's port (level 8), and why it has one or not (level 11).
  appWebOrigin, appWebOriginStatus,
  // Marker protocol. Naming an export the host does not provide is a load-time failure for the
  // whole app, so this list is checked against the protocol barrel by chatProtocolBoundary.test.ts.
  parseOptions, deriveFollowUpOptions, extractSteeringAcks, isStatusRow, stripPartialOptionMarker,
  // Chat surfaces and the transcript row registry.
  useChatSession, ChatPanel, ChatEmbed, ChatMessageList,
  // The dashboard's pull-request panel, behind the app's declared source paths (level 2).
  PullRequestPanel,
  // The dashboard's diff viewer, and a session's changed files with their diffs behind the
  // app's declared session-file paths (level 12).
  DiffView, SessionChanges,
  // Issue lists behind the app's declared `/api/source/issues` (level 6).
  useIssues, IssueList, IssueCard,
  // The dashboard's project picker behind the app's declared listing paths (level 7).
  ProjectPicker,
  // The dashboard's live session list and session acts behind the app's declared chat paths (level 8).
  useHostSessions,
  // Media buttons on the tab the app's own agent browses (level 10).
  useBrowserMedia, BROWSER_MEDIA_PATH,
  // The app's browsing list; adding a site asks the owner in the dashboard's dialog (level 13).
  useBrowserSites,
  // Keep the routed page running, hidden, while the app is busy (level 16).
  useKeepAlive,
  // The live view of the app's own slot, take over and hand back, coordinates (level 11).
  BrowserView, useBrowserView, useBrowserCoords,
  // The dashboard's project file tree, behind the app's declared tree read (level 19).
  FileTree,
  // What this app's side-panel tab was opened with by its own link-preview card.
  usePanelTabRequest,
  // The way back after a status item's go sent the operator to this tab's chat.
  useStatusGoBack,
  // An app re-reads its own status in every owner window (level 21).
  useAppStatusRefresh,
  // What this app's session control was opened with by its own card or a status go (level 22).
  useSessionControlRequest,
  // An app opens a local file in the default app, on a click (level 23).
  useOpenFile,
  // A session control scrolls its own chat to one of its messages (level 24).
  useSessionControlJump,
  // A session control opens its own box in another chat, on a click in it (level 28).
  useSessionControlGo,
  // A docked session control puts text in its chat's message box (level 29).
  useInsertIntoComposer,
  // A session control shows its own app's card at one of its labels (level 35).
  useSessionControlShowCard,
  defaultMessageRenderers, mergeRenderers, resolveRenderer, ToolCallPill, GROUPED_ROLES,
  // WS event scope prediction, so a subscription that will never be delivered warns at
  // development time instead of silently receiving nothing.
  checkSubscribeAllowed,
} = m
