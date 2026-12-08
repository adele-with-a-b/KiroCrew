/* MembersPage: a go to a Bot's thread made from elsewhere (`useStatusGo`, the
 * shell's status item and an app's session control in another chat), taken by
 * the real page: its roster, its thread open (answered when each case says),
 * its thread column's controls (`usePaneSessionControls`) and its side panel.
 * The chat page is its own `useStatusLinks` and the app's box in one chat.
 * The api mock and module stubs are MembersPage.openThread.test.tsx's, word for
 * word, but for the three api reads marked below, the ChatPane stub (it draws
 * the app's chips) and AppHost. Made-up apps, Bots and words only. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react'
import { Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { memberProjectionStore } from '../../state/memberProjectionStore'

/* ── api client mock ─────────────────────────────────────────────────────
 * The page reads exactly two endpoints; mocking them keeps every case
 * network-free. MemberRosterRow is a type-only import so the mock does not
 * need to provide it. */
vi.mock('../../api/client', () => ({
  api: {
    // This file's own: the installed apps (the made-up app's control and tab),
    // a control's status read, and the reopen probe a go to a closed chat makes.
    listApps: vi.fn(),
    appSessionStatus: vi.fn(),
    sessionMeta: vi.fn(() => Promise.resolve(null)),
    members: vi.fn(),
    // The owner check behind Import from file (`useViewerIsNotOwner`): the owner.
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    // The roster's team grouping reads the team list; "no teams" keeps the
    // list flat, which is the shape every case here was written against.
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })), create: vi.fn(), update: vi.fn(), remove: vi.fn() },
    // The warm greeting's read of the crewmate's work ledger. No ledger is the
    // state every case not about the greeting wants: the chat opens bare.
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    memberThread: vi.fn(),
    // Mate's first greeting: the server decides, so the page only asks.
    memberGreet: vi.fn(() => Promise.resolve({ outcome: 'started' })),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    // The open member's folded views. The roster list carries the `roster` view
    // alone, so the drawer's activity timeline and patrol state read their
    // baseline here. Resolved-and-empty is the state every case not about those
    // blocks wants, and the patrol tile waits for this read before it forms a
    // verdict — an unstubbed reject would leave every drawer case racing it.
    memberProjections: vi.fn(() => Promise.resolve({ asOfSeq: 0, values: {} })),
    // The Notes tab's read. "No notes yet" is the state every case not about
    // Notes wants: an empty state, not an alert.
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    // The Work log's session record (CrewLogTab) reads the thread's crew-log
    // folds; an empty, resolved read renders its own quiet empty state.
    sessionCrewLogProjections: vi.fn(() => Promise.resolve({ folds: {}, resolved: true, writesDrained: true })),
    // The team view's "Needs you" reads each bound crewmate's chat tail.
    chatSlotDetail: vi.fn(() => Promise.resolve({ messages: [] })),
    // The auto-patrol block and roster badge read the whole loop registry;
    // the default is "feature on, nothing armed" so every other case renders
    // the page without a loop in the way.
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    // The side panel's + menu gates its Summary row on this read; "disabled"
    // keeps the chat-style Summary row out of the menu, next to the Work log
    // chip it would be a second, unrelated summary of the same thread.
    sessionSummary: vi.fn(() => Promise.resolve({ enabled: false })),
    // The crew webview drawer. The Dashboard tab no longer reads it (the tab is
    // the crewmate's dynamic dashboard, mocked out below), but other surfaces on
    // this page still open it, and an unstubbed read rejects into a red alert.
    // The goal record behind the Profile card's About. "No goal yet" is the
    // state every case here wants: a failed read says so in an alert.
    memberGoals: {
      get: vi.fn(() => Promise.resolve({
        slug: '', member: '', goals: [],
        key_results: [], reports: [], removed_key_result: null, removed_goal: null,
        schedules: { time: '09:00', timezone: '', daily: false, weekly: false, weekday: 1, monthly: false, month_day: 1 },
        limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
      })),
    },
    // The panel's session-status frame reads the crewmate's automatic dashboard
    // card. "Waiting, nothing published" is the state every case here is about;
    // an unstubbed read rejects and the frame raises the same red alert, which
    // on the landing tab would read as an error on a page that is behaving.
    dashboardCard: vi.fn(() => Promise.resolve({ card: null, status: 'waiting', published_at: null, content_event_at: null, stale: false })),
    pendingQuestions: vi.fn(() => Promise.resolve([])),
    approvals: vi.fn(() => Promise.resolve([])),
    workflowRuns: vi.fn(() => Promise.resolve({ runs: [] })),
    sessionWorkProjection: vi.fn(() => Promise.resolve({ value: { items: [] } })),
    artifacts: vi.fn(() => Promise.resolve({ artifacts: [] })),
    // `dashboard.crewmate_threads` (reply threads) is read from the shared config
    // query; an empty config is the default -- the flag is OFF.
    kirocrewConfig: vi.fn(() => Promise.resolve({})),
    // The Schedules chip's count and its tab body read the whole cron list and
    // filter it per crewmate (`wakesCrew`). Resolved-and-empty is the state every
    // case not about schedules wants: the chip reads 0/0, which is an ANSWER of
    // none — an unstubbed reject would instead make it unknown and drop the badge,
    // and the strip assertions here would then pass for the wrong reason.
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    // `wakesCrew`'s default-crew fallback needs to know which crew is the default,
    // or every unbound job in the install would be attributed to whichever
    // crewmate happens to be open.
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: 'kirocrew' })),
    // The schedule row's own controls (pause / run now), reached through
    // `useCronActions` once the Schedules tab is open.
    toggleCron: vi.fn(() => Promise.resolve({})),
    runCron: vi.fn(() => Promise.resolve({})),
    cancelCron: vi.fn(() => Promise.resolve({})),
    cronToChat: vi.fn(() => Promise.resolve({})),
    // New crewmate dialog's option reads (installed agents, workspaces) and its
    // create write. Quiet defaults — one custom agent list item and one
    // workspace — so the dialog renders without its own options-failed notice
    // in every case that does not open it.
    agentCatalog: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    // The crew editor's roster read (KiroCrewAgent list), fired when the
    // thread-header pencil opens the in-place editor (CREW-18688).
    kirocrewAgents: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    workspaces: vi.fn(() => Promise.resolve({ workspaces: [{ name: 'default' }] })),
    createWorkspace: vi.fn(() => Promise.resolve({ name: 'staging' })),
    createKirocrewAgent: vi.fn(() => Promise.resolve({ ok: true })),
    // The guided (embedded Meet CrewMates) flow's reads and its schedule write.
    agentsInstalled: vi.fn(() => Promise.resolve([])),
    getSlackConfig: vi.fn(() => Promise.resolve({ connected: false })),
    createCron: vi.fn(() => Promise.resolve({ ok: true })),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    // sendTurn's transport call, for any turn sent into a freshly
    // created crewmate's chat.
    sendChat: vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ ok: true, delivered: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })),
    ),
  },
}))

// The reply-thread footer read. Spied so the flag cases below can pin that it
// is never issued while `dashboard.crewmate_threads` is off.
const threadsSummary = vi.fn(() => Promise.reject(new Error('threads unavailable')))
vi.mock('../../api/threads', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/threads')>()
  return {
    ...actual,
    threadsApi: { ...actual.threadsApi, summary: (...args: unknown[]) => threadsSummary(...args) },
  }
})

/* The page now hosts the chat page's SidePanel. Its strip and + menu are what
 * these cases drive; the heavy tab BODIES (editors, terminals, previews) are
 * not, so they are stubbed the way the panel's own suites stub them
 * (test/sidePanelPinnedAlwaysPresent.test.tsx). Terminal is reported ENABLED
 * so the + menu case below can assert the per-chat Terminal row is offered on
 * a member DM. */
vi.mock('../chat/ActivityViewer', () => ({ default: () => null }))
// The crew editor is exercised by its own suite. Here we only need to prove the
// thread-header pencil OPENS it in place (CREW-18688) — a route change no more —
// so a probe renders the crew it was pointed at.
vi.mock('../../components/crew/CrewEditorModal', () => ({
  default: ({ ctl }: { ctl: { editing: string } }) =>
    ctl.editing ? <div data-testid="crew-editor-dialog-open">{ctl.editing}</div> : null,
}))
// The editor hook runs inside MembersPage even when closed; its option/roster
// reads are gated on an open editor, but stub the module so the hook needs no
// live query wiring in this suite. Returns a minimal controller the probe reads.
vi.mock('../../components/crew/useCrewEditor', () => ({
  useCrewEditor: ({ editingName }: { editingName: string }) => ({ open: !!editingName, editing: editingName, dirtyPanes: new Set() }),
  INHERIT_MODEL: 'auto',
}))
// The Files body exposes the directory it was rooted in: one case below pins
// that it is the slot's RESOLVED project, never the crew's workspace NAME.
vi.mock('../chat/FilesHomePanel', () => ({
  default: ({ projectDir }: { projectDir?: string }) => (
    <div data-testid="files-home-stub" data-project-dir={projectDir ?? ''} />
  ),
}))
vi.mock('../chat/FolderPanel', () => ({ default: () => null }))
// The Dashboard tab's frame. Stubbed because its page pipeline is not this
// file's subject and its tail is asynchronous: the frame reads the dashboard,
// then mints a sandbox document for it, and a mint that settles after its own
// case has ended lands a state update on whichever case is running next --
// consuming a one-shot mock that case installed. It carries its own tests
// (CrewDynamicDashboard.test.tsx); here the stub reports the identity the tab
// passes it, which is all a page case can claim.
vi.mock('./CrewDynamicDashboard', () => ({
  default: ({ target, displayName, preview, onPreviewGone }: {
    target: { slug?: string; member?: string }
    displayName: string
    preview?: boolean
    onPreviewGone?: (gone: boolean) => void
  }) => (
    <div
      data-testid="crew-dashboard-stub"
      data-slug={target.slug}
      data-member={target.member}
      data-display-name={displayName}
      data-preview={preview ? 'true' : 'false'}
    >
      {onPreviewGone && (
        <button type="button" data-testid="crew-dashboard-stub-gone" onClick={() => onPreviewGone(true)}>gone</button>
      )}
    </div>
  ),
}))
vi.mock('../../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../../components/ArtifactPanel', () => ({ default: () => null }))
// The Browser body's IDENTITY is what one case below pins (the slot key the
// native WebContentsView is keyed by must not flip during a thread re-POST),
// so this stub exposes it instead of rendering nothing.
vi.mock('../../components/WebPreviewPanel', () => ({
  default: ({ sessionKey }: { sessionKey: string }) => (
    <div data-testid="web-preview-stub" data-session-key={sessionKey} />
  ),
}))
vi.mock('../../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../../components/LazyCliPanel', () => ({
  default: () => null,
}))
vi.mock('../../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => true,
  useTerminalTitle: () => 'Terminal',
}))

// The profile settings write the live slot; the stub shows which slot the page
// handed it, so a refused thread is proven to get none.
vi.mock('./CrewProfileSettings', () => ({
  default: ({ slotKey, waiting }: { slotKey?: string | null; waiting?: boolean }) => (
    <div data-testid="profile-settings-slot" data-waiting={waiting ? '1' : '0'}>{slotKey ?? ''}</div>
  ),
}))
/* ChatPane is the full chat stack. The stub echoes the thread's slot key and
 * draws the chip of each app control the page hands it (`appControls`), as the
 * real composer does: an app's box opens on its chip (`sessionControlChip`). */
vi.mock('../../components/ChatPane', () => ({
  default: ({ slotKey, appControls }: { slotKey: string; appControls?: { sessionControls?: Array<{ key: string }> } }) => (
    <div data-testid="chat-pane-stub">
      <span>{slotKey}</span>
      {appControls?.sessionControls?.map(sc => (
        <button key={sc.key} type="button" data-testid={`chip-${sc.key}`} data-session-control-key={sc.key}>{sc.key}</button>
      ))}
    </div>
  ),
}))
// An app tab's body mounts the app's own module; the strip's tab is what a case reads.
vi.mock('../../components/AppHost', () => ({ default: () => null }))
// The test DOM marks every event untrusted: the app box's click stands in the person's.
vi.mock('../../components/trustedClick', async (orig) => ({
  ...(await orig<typeof import('../../components/trustedClick')>()),
  isTrustedClick: () => true,
}))

/** Records every navigate() call AND performs it against the MemoryRouter, so
 *  the history tests below drive real entries (push/replace/pop) instead of
 *  asserting on a spy alone. */
const navigateSpy = vi.fn()
vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>()
  const { useCallback } = await import('react')
  return {
    ...actual,
    useNavigate: () => {
      const real = actual.useNavigate()
      // Stable identity, like the real hook's: consumers may list it in deps.
      return useCallback(
        ((...args: unknown[]) => {
          navigateSpy(...args)
          ;(real as (...a: unknown[]) => void)(...args)
        }) as typeof real,
        [real],
      )
    },
  }
})


import { api } from '../../api/client'
import { resetDashboardOnLoad } from './dashboardOnLoad'
import { resetFirstGreetingRequests } from './useFirstGreeting'
import { __resetPanelTabs } from '../../hooks/usePanelTabs'
import { NavigationLeaveGuardProvider } from '../../components/NavigationLeaveGuard'
import { createConnectedTestStore, renderWithProviders } from '../../test/helpers'
import { WIDE_WINDOW, setWindowWidth, row, PANE_READY, realCreateClock, resetApiMocks, rosterRow } from '../../test/MembersPageTestUtils'
import MembersPage from './MembersPage'
import { sseSlots } from '../../store/dashboardSlice'
import { setActiveSlot } from '../../store/chatSlice'
import { useAppSelector } from '../../store'
import { openStatusTarget, useStatusLinks } from '../chat/useStatusLinks'
import { SessionControlRequestScope, clearSessionControlRequest, peekSessionControlRequestForTest, useSessionControlGo, type SessionControlGoResult } from '../../app-sdk/sessionControlRequest'
import { clearPanelTabRequests, peekPanelTabRequestForTest } from '../../app-sdk/panelTabRequest'
import { getActiveStatusGo, setActiveStatusGo, useStatusGo, type StatusTarget } from '../../lib/statusGo'
import { _resetViewedThreadForTests } from '../../lib/viewedThread'
import { queryClient as dashboardQueryClient } from '../../api/queryClient'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { AppApiProvider } from '../../app-sdk/index'
import { putSessionControlRequest } from '../../app-sdk/sessionControlRequest'
import { onLinkPreviewNav } from '../../linkPreview/linkPreviewNav'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'

/** Two Bots' threads and the ordinary chat the app's box is in. */
const SCOUT = 'member-scout'
const PILOT = 'member-pilot'
const CHAT = 'chat-7'
const ORDINARY = 'chat-9'
const KEY = 'notes-app:questions'
const TAB = 'app:notes-app:board'
const notesApp = {
  name: 'notes-app',
  enabled: true,
  manifest: {
    displayName: 'Notes',
    contributes: {
      sessionControls: [{ id: 'questions', entryPoint: 'dist/questions.mjs', label: 'Questions', icon: 'Tag', width: 396 }],
      panelTabs: [{ id: 'board', title: 'Notes board', menuLabel: 'Notes board', icon: 'BookOpen', entry: 'dist/board.mjs' }],
    },
  },
}

/** A promise this case answers when it chooses: the real page's own wait. */
function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>(r => { resolve = r })
  return { promise, resolve }
}
/** Each Bot's thread open, answered by the case (`answer`), or at once (`open`). */
let threadOpens: Record<string, ReturnType<typeof deferred<Record<string, unknown>>>> = {}
const opened = (slug: string) => ({ slot_key: 'member-' + slug, slug, member: slug, created: false })
function holdThreadOpens() {
  threadOpens = {}
  ;(api.memberThread as ReturnType<typeof vi.fn>).mockImplementation((slug: string) => {
    threadOpens[slug] = deferred<Record<string, unknown>>()
    return threadOpens[slug].promise
  })
}
const answer = async (slug: string) => {
  await waitFor(() => expect(threadOpens[slug]).toBeDefined(), PANE_READY)
  await act(async () => { threadOpens[slug].resolve(opened(slug)) })
}
function openThreadsAtOnce() {
  ;(api.memberThread as ReturnType<typeof vi.fn>).mockImplementation((slug: string) => Promise.resolve(opened(slug)))
}

const botSlot = (key: string, name: string) => ({ key, title: name, messages: 1, running: false, mode: 'member', agent: name })
const chatSlot = (key: string) => ({ key, title: key, messages: 1, running: false, mode: '' })

/** The app's box in chat `CHAT`: a press goes to `sid` with a payload. */
const seen: SessionControlGoResult[] = []
function Box({ sid }: { sid: string }) {
  const go = useSessionControlGo()
  return <button type="button" onClick={() => seen.push(go!(sid, { label: 'Q4a' }))}>go from box</button>
}
/** The query client the app's box sees, read from inside it. */
let appClient: QueryClient | null = null
function AppClientProbe() {
  appClient = useQueryClient()
  return null
}
/** The chat page as it reads a go: its own `useStatusLinks`, and the app's box in its chat.
 *  `inApp` mounts the box under the real `AppApiProvider`, as an installed app's is.
 *  The ordinary chat `ORDINARY` takes its control's request the way the chat page's
 *  own listener does once its chip is drawn. */
function Chat({ sid, inApp = false }: { sid: string; inApp?: boolean }) {
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  useStatusLinks({ statusParam: null, activeSlot, open: openStatusTarget })
  useEffect(() => onLinkPreviewNav(req => {
    if (req.kind !== 'open' || req.target.kind !== 'sessionControl' || req.slot !== ORDINARY || activeSlot !== ORDINARY) return false
    putSessionControlRequest(`dashboard:${ORDINARY}`, KEY, req.payload, req.via)
    return true
  }), [activeSlot])
  const box = (
    <SessionControlRequestScope sessionKey={`dashboard:${CHAT}`} control={KEY}>
      <Box sid={sid} />
    </SessionControlRequestScope>
  )
  return (
    <div data-testid="chat-page">
      {inApp
        ? <AppApiProvider appName="notes-app" allowedApiPaths={[]} navigateFn={() => {}} sessionKey={`dashboard:${CHAT}`}><AppClientProbe />{box}</AppApiProvider>
        : box}
    </div>
  )
}
/** A status item's go, from the top bar on every page. */
function StatusGo({ targets }: { targets: Record<string, StatusTarget> }) {
  const go = useStatusGo()
  return <>{Object.entries(targets).map(([label, t]) => <button key={label} type="button" onClick={() => go('notes-app', t)}>{label}</button>)}</>
}
/** The browser's address, and its Back and Forward. */
function Where() {
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  return (
    <>
      <output data-testid="where">{pathname + search}</output>
      <button type="button" onClick={() => navigate('/chat')}>to chat</button>
      <button type="button" onClick={() => navigate(-1)}>back</button>
      <button type="button" onClick={() => navigate(1)}>forward</button>
    </>
  )
}

const goBox = (sid: string) => ({ 'status go': { sid, sessionControl: 'questions', arg: { label: 'Q7b' } } as StatusTarget })

/** The Members page and the chat page under one router, as the app routes them. */
async function renderGo(route: string, {
  sid = PILOT,
  targets = goBox(sid),
  slots = [botSlot(SCOUT, 'scout'), botSlot(PILOT, 'pilot'), chatSlot(CHAT)] as Record<string, unknown>[] | null,
  rows = [row({ name: 'scout', slug: 'scout', slot_key: SCOUT }), row({ name: 'pilot', slug: 'pilot', slot_key: PILOT })],
  rosterHeld = false,
  inApp = false,
}: { sid?: string; targets?: Record<string, StatusTarget>; slots?: Record<string, unknown>[] | null; rows?: Record<string, unknown>[]; rosterHeld?: boolean; inApp?: boolean } = {}) {
  ;(api.members as ReturnType<typeof vi.fn>).mockResolvedValue({ members: rows, default_agent: 'kirocrew' })
  // The dashboard's own client holds the roster once the nav rail's dock has read it.
  if (rosterHeld) dashboardQueryClient.setQueryData(MEMBERS_ROSTER_QUERY_KEY, rows)
  const store = createConnectedTestStore()
  // `null`: the slot list has not arrived yet.
  if (slots) store.dispatch(sseSlots(slots as never))
  store.dispatch(setActiveSlot(CHAT))
  const utils = renderWithProviders(
    <NavigationLeaveGuardProvider>
      <StatusGo targets={targets} />
      <Where />
      <Routes>
        <Route path="/members" element={<MembersPage />} />
        <Route path="/chat" element={<Chat sid={`dashboard:${sid}`} inApp={inApp} />} />
        <Route path="*" element={<div data-testid="elsewhere" />} />
      </Routes>
    </NavigationLeaveGuardProvider>,
    { store, route },
  )
  return utils
}

const requestIn = (slot: string) => peekSessionControlRequestForTest(`dashboard:${slot}`, KEY)
const where = () => screen.getByTestId('where').textContent
/** The thread on screen: the slot the page mounted its pane with. */
const threadOnScreen = () => screen.queryByTestId('chat-pane-stub')?.firstChild?.textContent ?? ''
/** A few rounds of the page's own work (its effects, its reads), with nothing answered. */
const settle = async () => { for (let i = 0; i < 5; i++) await act(async () => {}) }
/** The named thread is on screen with its app's chip, and has had time to take a request. */
async function onScreenWithChip(slot: string) {
  await waitFor(() => expect(threadOnScreen()).toBe(slot), PANE_READY)
  await waitFor(() => expect(screen.getByTestId(`chip-${KEY}`)).toBeTruthy(), PANE_READY)
  await settle()
}

beforeEach(() => {
  vi.clearAllMocks()
  resetApiMocks()
  vi.mocked(api.listApps).mockResolvedValue([notesApp] as never)
  vi.mocked(api.appSessionStatus).mockResolvedValue({ state: 'none' } as never)
  holdThreadOpens()
  localStorage.clear()
  sessionStorage.clear()
  memberProjectionStore.clear()
  __resetPanelTabs()
  resetDashboardOnLoad()
  resetFirstGreetingRequests()
  setWindowWidth(WIDE_WINDOW)
  _resetViewedThreadForTests()
  seen.length = 0
})
afterEach(() => {
  realCreateClock()
  cleanup()
  setActiveStatusGo(null)
  dashboardQueryClient.clear()
  appClient?.clear()
  appClient = null
  for (const slot of [SCOUT, PILOT, CHAT, ORDINARY]) {
    clearSessionControlRequest(`dashboard:${slot}`, KEY)
    clearPanelTabRequests(slot)
  }
})

describe("a go to a Bot's thread, on the real Members page", () => {
  it("an app's box in an ordinary chat: the Members page with that Bot, the request once the thread's open answers, nothing for the chat left", async () => {
    const { store } = await renderGo('/chat')
    fireEvent.click(screen.getByText('go from box'))
    expect(seen).toEqual([{ ok: true }])
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    // The thread's open has not answered: no thread ('' slot) for a few rounds.
    await waitFor(() => expect(threadOpens.pilot).toBeDefined(), PANE_READY)
    await settle()
    expect(threadOnScreen()).toBe('')
    expect(requestIn(PILOT)).toBeNull()
    expect(getActiveStatusGo()).toMatchObject({ to: PILOT, pending: { via: 'control' } })
    await answer('pilot')
    await waitFor(() => expect(requestIn(PILOT)).toMatchObject({ payload: { label: 'Q4a' }, via: 'control' }), PANE_READY)
    expect(getActiveStatusGo()?.pending).toBeNull()
    expect(requestIn(CHAT)).toBeNull()
    expect(store.getState().chat.activeSlot).toBe(CHAT)
  })

  it("a status item's go with a session control, from a page that is not a chat", async () => {
    await renderGo('/settings')
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await answer('pilot')
    await waitFor(() => expect(requestIn(PILOT)).toMatchObject({ payload: { label: 'Q7b' }, via: 'status' }), PANE_READY)
  })

  it("a status item's go with a side-panel tab: the thread's side panel opens that app's tab with its value", async () => {
    await renderGo('/settings', { targets: { 'tab go': { sid: PILOT, panelTab: 'board', arg: { card: 3 } } as StatusTarget } })
    fireEvent.click(screen.getByText('tab go'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await answer('pilot')
    await waitFor(() => expect(peekPanelTabRequestForTest(PILOT, TAB)).toMatchObject({ payload: { card: 3 } }), PANE_READY)
    const tab = await screen.findByRole('tab', { name: /Notes board/ }, PANE_READY)
    await waitFor(() => expect(tab).toHaveAttribute('aria-selected', 'true'))
    expect(getActiveStatusGo()?.pending).toBeNull()
  })

  it("a go made from another Bot's thread, with the page's real delay: the named thread gets the request, the first gets nothing", async () => {
    await renderGo('/members?member=scout')
    await answer('scout')
    await onScreenWithChip(SCOUT)
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    // Scout's thread, then none, while pilot's open is unanswered.
    await waitFor(() => expect(threadOpens.pilot).toBeDefined(), PANE_READY)
    await settle()
    expect(requestIn(SCOUT)).toBeNull()
    expect(getActiveStatusGo()).toMatchObject({ to: PILOT })
    await answer('pilot')
    await waitFor(() => expect(requestIn(PILOT)).toMatchObject({ payload: { label: 'Q7b' } }), PANE_READY)
    expect(requestIn(SCOUT)).toBeNull()
  })

  it('a go to a closed thread (in no open slot) opens it on the Members page and hands it the request', async () => {
    await renderGo('/chat', {
      slots: [botSlot(SCOUT, 'scout'), chatSlot(CHAT)],
      rows: [row({ name: 'scout', slug: 'scout', slot_key: SCOUT }), row({ name: 'pilot', slug: 'pilot', slot_key: '' })],
      rosterHeld: true,
    })
    fireEvent.click(screen.getByText('go from box'))
    expect(seen).toEqual([{ ok: true }])
    // At the press: the roster the dashboard holds names the Bot.
    expect(where()).toBe('/members?member=pilot')
    await answer('pilot')
    await waitFor(() => expect(requestIn(PILOT)).toMatchObject({ payload: { label: 'Q4a' }, via: 'control' }), PANE_READY)
    expect(api.sessionMeta).not.toHaveBeenCalled()
  })

  it('a go made before the slot list arrived opens the Bot the roster names, and hands it the request', async () => {
    await renderGo('/settings', { slots: null, rosterHeld: true })
    fireEvent.click(screen.getByText('status go'))
    expect(where()).toBe('/members?member=pilot')
    await answer('pilot')
    await waitFor(() => expect(requestIn(PILOT)).toMatchObject({ payload: { label: 'Q7b' } }), PANE_READY)
    expect(api.sessionMeta).not.toHaveBeenCalled()
  })

  it("a go to a closed thread when the dashboard holds no roster starts no members read and takes the reopen road at once", async () => {
    await renderGo('/chat', { slots: [botSlot(SCOUT, 'scout'), chatSlot(CHAT)] })
    const reads = vi.mocked(api.members).mock.calls.length
    fireEvent.click(screen.getByText('status go'))
    expect(api.sessionMeta).toHaveBeenCalledWith(PILOT)
    expect(getActiveStatusGo()).toMatchObject({ to: PILOT, opening: true })
    expect(getActiveStatusGo()).not.toHaveProperty('page')
    await settle()
    expect(vi.mocked(api.members).mock.calls.length).toBe(reads)
    expect(where()).toBe('/chat')
  })

  it("the app's own client holds no roster after a go from its box to a closed thread", async () => {
    await renderGo('/chat', { slots: [botSlot(SCOUT, 'scout'), chatSlot(CHAT)], inApp: true })
    expect(appClient).not.toBeNull()
    expect(appClient).not.toBe(dashboardQueryClient)
    fireEvent.click(screen.getByText('go from box'))
    expect(seen).toEqual([{ ok: true }])
    await settle()
    expect(appClient!.getQueryData(MEMBERS_ROSTER_QUERY_KEY)).toBeUndefined()
    expect(appClient!.getQueryCache().find({ queryKey: MEMBERS_ROSTER_QUERY_KEY })).toBeUndefined()
  })

  it('a go to a closed thread with no roster held, then a go to an ordinary chat: the second stands', async () => {
    let answerMembers: ((v: unknown) => void) | undefined
    const rows = [row({ name: 'scout', slug: 'scout', slot_key: SCOUT }), row({ name: 'pilot', slug: 'pilot', slot_key: '' })]
    await renderGo('/chat', {
      slots: [botSlot(SCOUT, 'scout'), chatSlot(CHAT), chatSlot(ORDINARY)],
      targets: {
        'go pilot': { sid: PILOT, sessionControl: 'questions', arg: { label: 'first' } } as StatusTarget,
        'go chat': { sid: ORDINARY, sessionControl: 'questions', arg: { label: 'second' } } as StatusTarget,
      },
    })
    vi.mocked(api.members).mockImplementation(() => new Promise(r => { answerMembers = r }) as never)
    fireEvent.click(screen.getByText('go pilot'))
    fireEvent.click(screen.getByText('go chat'))
    await settle()
    // Any members read still open answers now.
    await act(async () => { answerMembers?.({ members: rows, default_agent: 'kirocrew' }) })
    await settle()
    expect(getActiveStatusGo()).toMatchObject({ to: ORDINARY })
    expect(getActiveStatusGo()).not.toHaveProperty('page')
    expect(where()).toBe('/chat')
    await waitFor(() => expect(requestIn(ORDINARY)).toMatchObject({ payload: { label: 'second' } }), PANE_READY)
    expect(requestIn(PILOT)).toBeNull()
  })

  it('two gos in a row: only the second opens', async () => {
    await renderGo('/settings', {
      targets: {
        'go pilot': { sid: PILOT, sessionControl: 'questions', arg: { label: 'first' } } as StatusTarget,
        'go scout': { sid: SCOUT, sessionControl: 'questions', arg: { label: 'second' } } as StatusTarget,
      },
    })
    fireEvent.click(screen.getByText('go pilot'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    fireEvent.click(screen.getByText('go scout'))
    await waitFor(() => expect(where()).toBe('/members?member=scout'))
    // The page may have asked for pilot's thread before the second go moved it on.
    await settle()
    if (threadOpens.pilot) await act(async () => { threadOpens.pilot.resolve(opened('pilot')) })
    await answer('scout')
    await waitFor(() => expect(requestIn(SCOUT)).toMatchObject({ payload: { label: 'second' } }), PANE_READY)
    expect(requestIn(PILOT)).toBeNull()
    // Pilot opened later gets nothing either.
    openThreadsAtOnce()
    fireEvent.click(await rosterRow('pilot'))
    await onScreenWithChip(PILOT)
    expect(requestIn(PILOT)).toBeNull()
  })

  it('Back then Forward after the request was taken: nothing is handed again', async () => {
    openThreadsAtOnce()
    await renderGo('/chat')
    fireEvent.click(screen.getByText('go from box'))
    await waitFor(() => expect(requestIn(PILOT)).toMatchObject({ payload: { label: 'Q4a' } }), PANE_READY)
    // The box took it.
    clearSessionControlRequest(`dashboard:${PILOT}`, KEY)
    fireEvent.click(screen.getByText('back'))
    await waitFor(() => expect(where()).toBe('/chat'))
    fireEvent.click(screen.getByText('forward'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await onScreenWithChip(PILOT)
    expect(requestIn(PILOT)).toBeNull()
  })
})

describe("a thread go that has not landed ends, and that thread opened later opens nothing", () => {
  it('the operator leaves the Members page before the thread opens', async () => {
    await renderGo('/settings')
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await waitFor(() => expect(threadOpens.pilot).toBeDefined(), PANE_READY)
    fireEvent.click(screen.getByText('to chat'))
    await waitFor(() => expect(where()).toBe('/chat'))
    await settle()
    expect(getActiveStatusGo()).toBeNull()
    await act(async () => { threadOpens.pilot.resolve(opened('pilot')) })
    openThreadsAtOnce()
    fireEvent.click(screen.getByText('back'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await onScreenWithChip(PILOT)
    expect(requestIn(PILOT)).toBeNull()
  })

  it('the operator picks another Bot once the page shows the named one, before its thread opens', async () => {
    await renderGo('/settings')
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await waitFor(() => expect(threadOpens.pilot).toBeDefined(), PANE_READY)
    fireEvent.click(await rosterRow('scout'))
    await waitFor(() => expect(where()).toBe('/members?member=scout'))
    await settle()
    expect(getActiveStatusGo()).toBeNull()
    await act(async () => { threadOpens.pilot.resolve(opened('pilot')) })
    openThreadsAtOnce()
    fireEvent.click(await rosterRow('pilot'))
    await onScreenWithChip(PILOT)
    expect(requestIn(PILOT)).toBeNull()
  })

  it('the thread opened, could not take the request yet, and the operator picked another Bot: it ends there', async () => {
    // The app list is still loading when the thread opens: its control is not drawn yet.
    const apps = deferred<unknown>()
    vi.mocked(api.listApps).mockReturnValue(apps.promise as never)
    openThreadsAtOnce()
    await renderGo('/settings')
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(threadOnScreen()).toBe(PILOT), PANE_READY)
    await settle()
    expect(requestIn(PILOT)).toBeNull()
    fireEvent.click(await rosterRow('scout'))
    await waitFor(() => expect(threadOnScreen()).toBe(SCOUT), PANE_READY)
    await settle()
    expect(getActiveStatusGo()).toBeNull()
    await act(async () => { apps.resolve([notesApp]) })
    fireEvent.click(await rosterRow('pilot'))
    await onScreenWithChip(PILOT)
    expect(requestIn(PILOT)).toBeNull()
  })

  it("the go's time bound passes with the thread still unopened", async () => {
    await renderGo('/settings')
    // A clock this case can move on, that also runs on its own: the page's
    // reads and Testing Library's waits keep working.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true }) // flake-ok: afterEach puts the real clock back
    fireEvent.click(screen.getByText('status go'))
    await waitFor(() => expect(where()).toBe('/members?member=pilot'))
    await waitFor(() => expect(threadOpens.pilot).toBeDefined(), PANE_READY)
    expect(getActiveStatusGo()).toMatchObject({ to: PILOT })
    // Well past any wait the go may take (`THREAD_GO_GIVE_UP_MS`, from when it was made).
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(getActiveStatusGo()).toBeNull()
    realCreateClock()
    await act(async () => { threadOpens.pilot.resolve(opened('pilot')) })
    await onScreenWithChip(PILOT)
    expect(requestIn(PILOT)).toBeNull()
  })
})
